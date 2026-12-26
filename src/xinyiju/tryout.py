"""试译：读者看定价钱以前，把试读页里独立读得完的几段译一次给他看。

- 默认不办。两条路点头：开书时勾上，或者看过原文再点。两条路用的是同一条准许，一条准许只管一次真实发送；
  坏了、缺了、没有回音都不自动再来（派工那边按 single_send 守着）。
- 只送完整的：段的各页都在试读页里，接续、原注、图说和它的主体都齐。读者没有自己挑的，送连着的两三段正文；只有一段就送一段，
  说明别的为什么不行；一段也没有，说明是哪一种没有。不截句，不自己多要页。
- 单件至多 LIMIT 个 Token，是拟单时的一条约束，不是另一本账；占额照真材料的上界算。放不下的不截字、不调低预留，请读者另选几段。
- 译出来的存成 trial_translation，不进正文，写明没有定过名、没有校对。开译时那一批如果和这里送的逐项全等，
  才收作待校稿，照样全校、通读，见 take。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from . import commission as cm
from . import api_connector, connections, d_draft as d
from . import d_phase, decisions, deepseek, money_guard, pricing, tokens, unanswered
from . import plan as plans
from .config import DEFAULT_CONFIG
from .connector import CannotSend
from .d_deliver import read_snapshot
from .e_batch import BatchPlanError, Rider, _Draft
from .models import NOTE_MARKER_RE
from .registry import PROCESS_REGISTRY, WorkUnit
from .resume import BookRunner
from .storage import TERMINAL_ORDER_STATUSES

PROCESS, KIND, LIMIT = "trial_translate", "trial_translation", 64_000
LABEL = "试译，还没有全书定名和校对"
MOST = 3  # 读者没有自己挑的，正文至多送连着的几段
_FIELDS = ("source_text", "role", "note_no", "belongs_to")
_MAIN = ("正文",)
_LONG_ENOUGH = 40  # 一段少于这么多 Token 的，多半是署名、题词，看不出译得怎样
_LISTING = re.compile(r"(?:[\s.…·,，]|^)(?:\d{1,4}|[ivxlc]{1,7})$", re.I)  # 收在页号上的一条，像目录


# --- 哪几段独立读得完 ---


def trial_phase(store: Any) -> d_phase.Phase | None:
    """办完了的试读那一趟；还没办完交回空。"""
    return next((p for p in d_phase.phases(store) if p.kind == d_phase.TRIAL and p.result_version_id is not None), None)


def cuts(store: Any, phase: d_phase.Phase, snapshot: dict[str, Any]) -> dict[str, list[str]]:
    """试读页里接到只看不抄的页去的段：段 → 几句话。"""
    numbers = {p["page_id"]: p["source_page_no"] for p in d.manifest_pages(store)}
    draft, found = d.Draft(store), {}
    home = {(b.page_id, b.label): s["segment_id"] for s in snapshot["segments"] if draft.active(s["segment_id"])
            for b in draft.body(s["segment_id"]).source_blocks}
    for seam in snapshot["seams"].values():
        for ref, other, words in ((seam["prev_block_ref"], seam["next_page_id"], "接到"), (seam["next_block_ref"], seam["prev_page_id"], "接自")):
            if not seam["applied"] and ref and (ref["page_id"], ref["label"]) in home:
                found.setdefault(home[ref["page_id"], ref["label"]], []).append(
                    f"{words}第 {numbers[other]} 页，那一页这次只看不抄" if other not in phase.pages else f"和第 {numbers[other]} 页接不接还拿不准")
    return found


CUT, NOTES, LOOSE, TITLE = "跨出去", "注不全", "孤注", "题名"  # 不能单独试译的几种


def pieces(store: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """试读底本里有字的每一段，能不能单独试译，不能的写明为什么。交回（底本，各段）。"""
    phase = trial_phase(store)
    snapshot = read_snapshot(store, phase.result_version_id)
    segments = {s["segment_id"]: s for s in snapshot["segments"]}
    why: dict[str, tuple[str, str]] = {sid: (CUT, f"这一段没有完，{words[0]}") for sid, words in cuts(store, phase, snapshot).items()}
    for mark in snapshot["unpaired_notes"]:
        why.setdefault(mark["segment_id"], (NOTES, f"注号 {mark['printed_note_no']} 还没有找到它的原注"))
    notes = {sid: [n for n in NOTE_MARKER_RE.findall(s["text"]) if n in segments] for sid, s in segments.items()}
    users: dict[str, list[str]] = {}
    for sid, targets in notes.items():
        for n in targets:
            users.setdefault(n, []).append(sid)
    for sid, s in segments.items():
        if s["role"] == "标题":
            why[sid] = TITLE, "题名留到读完全书再定"
        elif not set(s["pages"]) <= set(phase.pages):
            why.setdefault(sid, (CUT, "这一段有一截在没有抄的页上"))
        elif s["role"] == "原注" and not users.get(sid) and not s["belongs_to"]:
            why.setdefault(sid, (LOOSE, "这条原注还不知道是哪一处的"))
    # 注缺了，用它的那一段不算完整；主体不送的，注、图说也不单送
    while more := {sid: (NOTES, "它的原注或者它跟着的那一段不完整") for sid, s in segments.items() if sid not in why and (
            any(n in why for n in notes[sid]) or any(x in why or x not in segments for x in s["belongs_to"])
            or (users.get(sid) and all(u in why for u in users[sid])))}:
        why |= more
    return snapshot, [{"segment_id": sid, "role": s["role"], "pages": list(s["pages"]), "text": s["text"],
                       "kind": why.get(sid, ("", ""))[0], "why_not": why.get(sid, ("", ""))[1]}
                      for sid, s in segments.items() if s["text"].strip()]


def _with_followers(snapshot: dict[str, Any], picks: list[str], able: set[str]) -> list[str]:
    """挑了正文，它的原注、图说一起带上；挑了注，它的正文也带上。"""
    chosen, before = set(picks), None
    while chosen != before:
        before = set(chosen)
        for s in snapshot["segments"]:
            notes = {n for n in NOTE_MARKER_RE.findall(s["text"]) if n in able}
            if s["segment_id"] in chosen:
                chosen |= notes | (set(s["belongs_to"]) & able)
            elif s["segment_id"] in able and (notes & chosen or set(s["belongs_to"]) & chosen):
                chosen.add(s["segment_id"])
    return [s["segment_id"] for s in snapshot["segments"] if s["segment_id"] in chosen]


def _usual(snapshot: dict[str, Any], found: list[dict[str, Any]]) -> list[str]:
    """读者没有自己挑的时候送哪几段正文：像目录的不算；一共不过 MOST 段就都送；再多，挑连着的、都够长的，先前面的。

    连着：中间没有隔着题名、送不了的正文，也没有隔着页。
    """
    page_at = {p["page_id"]: n for n, p in enumerate(snapshot["pages"])}
    runs: list[list[dict[str, Any]]] = [[]]
    for p in (x for x in found if x["role"] in (*_MAIN, "标题")):
        if p["role"] not in _MAIN or p["why_not"] or _listing(p["text"]):
            runs.append([])
            continue
        if runs[-1] and page_at[p["pages"][0]] > page_at[runs[-1][-1]["pages"][-1]] + 1:
            runs.append([])
        runs[-1].append(p)
    every = [p["segment_id"] for run in runs for p in run]
    if len(every) <= MOST:
        return every
    windows = [run[k:k + size] for size in (MOST, 2, 1) for run in runs for k in range(len(run) - size + 1)]
    return [p["segment_id"] for p in max(windows, key=lambda w: sum(deepseek.fit_tokens(p["text"]) >= _LONG_ENOUGH for p in w))]


def _listing(text: str) -> bool:
    return deepseek.fit_tokens(text) < _LONG_ENOUGH and bool(_LISTING.search(text.strip())) and not re.search(r"[^\W\d_A-Z]{3}[.!?]\s|[。！？]", text)


def _choice(found: list[dict[str, Any]], ids: list[str]) -> dict[str, Any]:
    """这一次送哪几段、为什么是这几段；一段也送不了的，说是哪一种送不了。count 只数正文。"""
    mains = [p for p in found if p["role"] in _MAIN]
    count = sum(p["segment_id"] in ids for p in mains)
    left = Counter(p["kind"] for p in mains if p["kind"])
    others = "；".join(f"{n} 段{words}" for kind, words in ((CUT, "接到没有抄的页上去了，或者接不接还拿不准"), (NOTES, "的原注还不齐")) if (n := left[kind]))
    if count:
        spare = sum(p["segment_id"] not in ids and not p["kind"] for p in mains)
        return {"kind": "一段" if count == 1 else "几段", "count": count, "words": f"送 {count} 段正文" + (
            f"。这几页只有这一段从头到尾是完整的：另外 {others}" if count == 1 and not spare and others else
            "。这几页的正文只有这一段" if count == 1 and not spare else f"，另有 {spare} 段也能送，可以自己换" if spare else "")}
    if not found:
        return {"kind": "没有字", "count": 0, "words": "这几页没有抄出字来，是空白页，或者只有页眉页码"}
    if not mains:
        kinds = "、".join(dict.fromkeys(p["role"] for p in found))
        return {"kind": "没有正文", "count": 0, "words": f"这几页没有正文，只有{kinds}" + ("；原注没有找到它是哪一段的，不单独送" if any(p["kind"] == LOOSE for p in found) else "")}
    if others:
        return {"kind": "跨出去" if left[CUT] else "注不全", "count": 0, "words": f"这几页没有一段正文是完整的：{others}。不会截断了送，也不会自己多要几页"}
    return {"kind": "像目录", "count": 0, "words": "这几页像目录或者名单，没有连续的正文。要试也可以自己勾"}


def reader_naming(store: Any) -> dict[str, Any]:
    """试译带的译名表：只有读者自己定过的。临时的译法只作这几段里前后一致，不进全书那张表。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    names = [n for n in rec.content["names"] if n["by"] == "读者"] if rec is not None else []
    return cm.naming_of({"names": names, "style": ""})


def sheet(segments: dict[str, Any], ids: Any, before: Any, after: Any, naming: dict[str, Any], riders: Any = ()) -> tuple[list[WorkUnit], dict[str, Any]]:
    """翻译单的样子：这几段、前后只看的、搭车图说自己的前后文、译名表。和开译以后真拟的那一张同一个样子，才谈得上沿用。"""
    def near(side: Any) -> list[dict[str, str]]:
        return [{"segment_id": sid, "source_text": segments[sid]["text"]} for sid in side]

    units = [WorkUnit(sid, {**{f: list(segments[sid][f]) if f == "belongs_to" else segments[sid]["text" if f == "source_text" else f] for f in _FIELDS}},
                      check_data={"segment_version_id": segments[sid]["version_id"]}) for sid in ids]
    figures = [{"unit_id": r.segment_id, "prev": near(r.prev_context_ids), "next": near(r.next_context_ids)} for r in riders]
    return units, {"prev_context": near(before), "next_context": near(after), **({"figure_context": figures} if figures else {}), **naming}


# --- 单子 ---


def _orders(store: Any) -> list[Any]:
    """sent 是真发出去过几次；发出以前就取消的不算。"""
    return store.conn.execute(f"SELECT o.*, (SELECT COUNT(*) FROM send_attempts a WHERE a.order_id = o.order_id AND NOT {cm.NEVER_LEFT}) AS sent "
                              "FROM work_orders o WHERE process_name = ? ORDER BY o.created_at, o.rowid", (PROCESS,)).fetchall()


def agreed(store: Any) -> decisions.Decision | None:
    """最近一次点头。"""
    found = decisions.listed(store, decisions.TRY_TRANSLATE)
    return found[-1] if found else None


def closed(store: Any) -> str:
    """还能不能再点头试译；不能的说为什么。没发出去就作罢的那几张不算用掉。"""
    c = cm.current(store)
    if c is None or not pricing.by_token(store):
        return "这本书不是用你自己的连接办的，没有备试译"
    if any(o["sent"] for o in _orders(store)):
        return "这本书已经试译过一次，不再重做"
    if (last := agreed(store)) is not None and d.order_status(store, last.used_for) not in ("voided",):
        return "已经同意过一次试译，正等着发"
    if c["stage"] == cm.HELD:
        return "这本书还没有委托"
    if c["stage"] != cm.EARLY:
        return "已经定了往下怎么办，试译不再单办"
    return "" if trial_phase(store) is not None else "试读还没有办完"


def early_range(trial: int) -> dict[str, Any]:
    """还没读页时，照相似的两页推：入 5,500–11,000，出 1,000–2,000。至多送连着的几段，试读再多页也不跟着涨。"""
    trial = min(trial, 2)
    return {"低": [round(5500 * trial / 2), round(1000 * trial / 2)], "高": [round(11000 * trial / 2), round(2000 * trial / 2)]}


def estimate(ref: str, low: list[int], high: list[int]) -> dict[str, Any]:
    row = {"工序": PROCESS, "型号引用": ref, "件数": 1, "低输入": low[0], "低输出": low[1], "高输入": high[0], "高输出": high[1],
           "预计输入": -(-(low[0] + high[0]) // 2), "预计输出": -(-(low[1] + high[1]) // 2)}
    return {"件数": {"试译": 1}, "低": sum(low), "高": sum(high), "预计": row["预计输入"] + row["预计输出"], "分项": [row], "words": []}


def _likely(ref: str, instructions: str, units: list[WorkUnit], materials: dict[str, Any]) -> dict[str, Any]:
    """照真要送的字估。出多少照原文长短：平常约九成，另加交件的格式；带思考的约多一半。"""
    source = sum(deepseek.fit_tokens(u.payload["source_text"]) for u in units)
    put = deepseek.fit_tokens(instructions + deepseek._dumps({"units": [u.to_wire_dict() for u in units], "materials": materials}))
    out = round(source * 0.77) + 60 * len(units)
    return estimate(ref, [round(put * 0.83), out], [put, round(out * 1.5)])


def offer(store: Any, *, picks: list[str] | None = None, cap_micros: int | None = None, money: Any = None) -> dict[str, Any]:
    """试译那一格：哪几段能送、要占多少、约多少钱、现在能不能点。只看，不写、不发。"""
    limit = store.get_book_meta()["budget_limit_micros"]
    base = {"can": False, "why_not": [], "short": 0, "sample": None, "token": "", "objects": [], "picked": [], "bound": None, "estimate": None, "limit": LIMIT,
            "model": "", "cap_micros": cap_micros or limit, "spent": cm.committed_micros(store), "materials": None, "money": None}
    if why := closed(store):
        return {**base, "why_not": [why]}
    snapshot, found = pieces(store)
    able = {p["segment_id"] for p in found if not p["why_not"]}
    if picks is not None and (wrong := sorted(set(picks) - able)):
        raise ValueError(f"{'、'.join(wrong)} 不能单独试译")
    mains = [p["segment_id"] for p in found if p["segment_id"] in able and p["role"] in _MAIN]
    usual = _usual(snapshot, found) if picks is None else picks
    # 完整的正文本来就不多、全都送的，没有主体的图说也一起带上：开译时送的多半就是这一份，全等才沿用得上
    ids = [p["segment_id"] for p in found if p["segment_id"] in able] if picks is None and usual and usual == mains else _with_followers(snapshot, usual, able)
    base["sample"] = _choice(found, ids)
    base["objects"] = [{**p, "can": p["segment_id"] in able, "picked": p["segment_id"] in ids} for p in found]
    if not any(p["role"] in _MAIN for p in found if p["segment_id"] in ids):
        return {**base, "why_not": [base["sample"]["words"] if picks is None else "挑的里面没有正文"]}
    segments = {s["segment_id"]: s for s in snapshot["segments"]}
    body = [sid for sid in ids if segments[sid]["role"] in _MAIN]
    try:
        draft, count = _Draft(snapshot), DEFAULT_CONFIG.context_segments
        riders = [sid for sid in ids if segments[sid]["role"] == "图" and not segments[sid]["belongs_to"]]  # 没有主体的图说，照单独派时给它前后文
        before, after = draft.context(body[0], body[-1], [sid for sid in ids if sid not in riders], count)
        riders = [Rider(sid, *draft.context(sid, sid, [sid], count)) for sid in riders]
    except BatchPlanError as exc:
        return {**base, "why_not": [f"这几段前后的关系还没有理清：{exc}"]}
    units, materials = sheet(segments, ids, before, after, reader_naming(store), riders)
    plan = plans.current(store)
    ref = plans.model_for(plan, "translate")
    fact, words = plan["services"][ref], PROCESS_REGISTRY.build_format_instructions(PROCESS)
    made = {**base, "picked": ids, "model": ref, "estimate": _likely(ref, words, units, materials), "service": fact,
            "units": [u.to_dict() for u in units], "materials": materials}
    try:
        bound = api_connector.bound_before(fact, PROCESS, units, materials)
    except CannotSend as exc:
        return {**made, "why_not": [str(exc)]}
    made["bound"] = {"input": bound.input_tokens, "output": bound.output_tokens, "total": bound.cost_micros}
    guard = money_guard.propose(store, plan, money, largest={"model": ref, "input": bound.input_tokens, "output": bound.output_tokens}, est=made["estimate"])
    made["money"] = guard["view"]
    made["why_not"] = [*guard["why"], *money_guard.too_little(guard["view"]), *(
        f"{ref} 的资料或者费率在开书以后变过：{'；'.join(x['words'])}。请先看下面的单子，照现在的重新确认" for x in unanswered.changed(store) if x["model"] == ref)]
    over = bound.cost_micros > LIMIT
    if over:
        made["why_not"].append(f"这几段连同写回来的，最多要占 {bound.cost_micros:,} 个 Token，超过试译一件准许的 {LIMIT:,}。没有截短，也没有压低预留；"
                               + ("可以另选短一些的整段" if len(mains) > 1 and len(ids) > 1 else "只好先看照录"))
    made["cap_needed"] = made["spent"] + bound.cost_micros
    made["suggest_cap"] = max(limit, tokens.suggest_cap(made["spent"], 0, bound.cost_micros, 1))
    if not over and made["cap_needed"] > made["cap_micros"]:
        made["short"] = made["cap_needed"] - made["cap_micros"]
        made["why_not"].append(f"上限 {made['cap_micros']:,} 不够：已经用掉和占着 {made['spent']:,}，这一件最多还要占 {bound.cost_micros:,}")
    basis = {"单子": "试译", **decisions.identity(store), "委托": cm.adopted_version(store, "commission"), "试读": snapshot["snapshot_version_id"],
             "段": made["units"], "材料": materials, "型号": ref, "服务说明": fact, "占额": bound.cost_micros, "已花": made["spent"],
             "上限": made["cap_micros"], "价": connections.rates(ref), **cm.stops(store), **guard["basis"]}
    return {**made, "token": cm.token_of(basis), "can": not made["why_not"]}


def accept(store: Any, token: str, *, picks: list[str] | None = None, cap_micros: int | None = None, by: str = "看过原文再点", money: Any = None) -> bool:
    """照码点头，记下准许并当场用在这一件上。同一张点过了的交回假，不添第二件。"""
    with d.writing(store) as w:
        if (last := agreed(store)) is not None and last.token == token:
            return False
        if why := closed(store):
            raise cm.StaleConfirmation(why)
        made = offer(store, picks=picks, cap_micros=cap_micros, money=money)
        if made["token"] != token:
            raise cm.StaleConfirmation("给的码对不上现在这张试译单：要送的段、型号、上限或者账变过。请看过新的一张再点")
        if not made["can"]:
            raise ValueError("；".join(made["why_not"]))
        guard = money_guard.take(store, plans.current(store), money, token)
        _agree(w, made, token, by)
        if made["cap_micros"] != store.get_book_meta()["budget_limit_micros"]:
            cm.grant(w, {**cm.current(store), "cap_micros": made["cap_micros"]}, guard)
        elif guard is not None:
            money_guard.write(w, guard)
        return True


def _agree(w: d.Writer, made: dict[str, Any], token: str, by: str) -> None:
    said, _ = decisions.record(w.conn, decisions.TRY_TRANSLATE, f"tt{len(_orders(w.store)) + 1}_book", token, {
        "by": by, "units": made["units"], "materials": made["materials"], "model": made["model"], "service": made["service"],
        "bound": made["bound"], "estimate": {k: made["estimate"][k] for k in ("低", "高", "预计", "分项")}})
    decisions.use(w.conn, said, said.subject)


# --- 办 ---


def run(store: Any, dispatcher: Any) -> bool:
    """点过头的办到有交代为止，办到头或者没有要办的交回真。开书时勾了的，试读办完就照那一次的同意拟单；拟不成的不发。"""
    if not pricing.by_token(store):
        return True
    asked = agreed(store)
    if asked is None and cm.current(store)["choices"].get(cm.TRIAL_TRANSLATE) and not closed(store):
        with d.writing(store) as w:
            made = offer(store)
            if made["can"]:
                _agree(w, made, made["token"], "开书时勾选")
        asked = agreed(store)
    if asked is None:
        return True
    status = d.order_status(store, asked.used_for)
    if status in TERMINAL_ORDER_STATUSES:
        return True
    if status is None:
        _open(store, dispatcher, asked)
    link = dispatcher.connectors.get(store.get_book_meta()["selected_connector_name"])
    if not any(o["sent"] for o in _orders(store)) and (_outdated(store, asked) or link is not None and link.refuses(asked.detail["model"])):
        dispatcher.void_work_order(asked.used_for, "同意试译以后，要送的段、译名、服务或者费率变了")  # 没发过的作罢，单子留着交代为什么
        return True
    BookRunner(dispatcher).run_until_idle()
    return d.order_status(store, asked.used_for) in TERMINAL_ORDER_STATUSES


def _outdated(store: Any, asked: decisions.Decision) -> bool:
    units = asked.detail["units"]
    segments = store.list_adopted_artifacts(artifact_kind="segment")
    plan = plans.current(store)
    ref = plans.model_for(plan, "translate")
    return (cm.current(store)["stage"] != cm.EARLY or ref != asked.detail["model"] or not connections.same_service(plan["services"].get(ref), asked.detail["service"])
            or any(u["unit_id"] not in segments or segments[u["unit_id"]].version_id != u["check_data"]["segment_version_id"] for u in units)
            or any(asked.detail["materials"][k] != v for k, v in reader_naming(store).items()))


def _open(store: Any, dispatcher: Any, asked: decisions.Decision) -> None:
    detail = asked.detail
    given = detail["materials"]
    around = [m["segment_id"] for side in (given["prev_context"], given["next_context"], *(f[k] for f in given.get("figure_context", []) for k in ("prev", "next"))) for m in side]
    dispatcher.create_work_order(
        order_id=asked.used_for, round_no=d_phase.R_TRY, process_name=PROCESS, units=[WorkUnit.from_dict(u) for u in detail["units"]],
        max_cost_micros=max(1, detail["bound"]["total"]), step_materials={"step1": detail["materials"]}, model_name=detail["model"], basis_original_ids=[],
        basis_artifact_keys=[("segment", sid) for sid in dict.fromkeys([*(u["unit_id"] for u in detail["units"]), *around])], single_send=True)


# --- 看 ---


def result(store: Any) -> dict[str, Any] | None:
    """试译现在怎样、译出了什么；没有点过头的交回空。"""
    asked = agreed(store)
    if asked is None:
        return None
    order = next((o for o in _orders(store) if o["order_id"] == asked.used_for), None)
    status = None if order is None else order["status"]
    units = asked.detail["units"]
    got = {u["unit_id"]: rec for u in units if (rec := store.get_adopted_artifact(u["unit_id"], artifact_kind=KIND)) is not None}
    state = {None: "等着发", "pending": "等着发", "in_progress": "在外", "uncertain": "结果不明", "completed": "办妥", "voided": "作罢，没有发"}.get(
        status, "只收到一部分" if got else "没办成")
    attempt = store.conn.execute("SELECT attempt_id, accounting_state, reserved_max_cost_micros, actual_cost_micros, cost_estimated, error_detail "
                                 "FROM send_attempts WHERE order_id = ? ORDER BY rowid DESC LIMIT 1", (asked.used_for,)).fetchone()  # 前面有的都是发前取消的
    actual = None
    if attempt is not None:
        settled = attempt["accounting_state"] == "settled"
        actual = {"tokens": int(attempt["actual_cost_micros"] if settled else 0 if attempt["accounting_state"] == "released" else attempt["reserved_max_cost_micros"]),
                  "how": ("按最高暂记" if attempt["cost_estimated"] else "实报") if settled else {"released": "没有受理，没有占用"}.get(attempt["accounting_state"], "先按最高占着")}
    return {"order_id": asked.used_for, "by": asked.detail["by"], "state": state, "label": LABEL, "expected": asked.detail["estimate"], "bound": asked.detail["bound"],
            "actual": actual, "why": (order["failure_reason"] or "") if order is not None else "", "model": asked.detail["model"],
            "segments": [{"segment_id": u["unit_id"], "source": u["payload"]["source_text"], "role": u["payload"]["role"],
                          "text": got[u["unit_id"]].content["translation"] if u["unit_id"] in got else None} for u in units]}


NOT_CHOSEN, NOT_READY, NO_PIECE, NOT_SENT, WAITING, SOME, BACK, LOST, UNKNOWN = (
    "没选", "没有备", "没有整段", "没有发", "等着", "一部分", "译回", "没办成", "结果不明")


def state(store: Any) -> dict[str, Any] | None:
    """试读停下来的时候，手里到底有什么：照录了几页，中文到了哪一步。都从回件现算，不凭办到哪个阶段说。试读没办完交回空。

    chinese 是上面九种之一；headline 是一句话，copied、blank、lost 是原书页码。
    """
    if (phase := trial_phase(store)) is None:
        return None
    progress = read_snapshot(store, phase.result_version_id)["page_progress"]
    numbers = {p["page_id"]: p["source_page_no"] for p in d.manifest_pages(store)}
    copied = [numbers[p] for p in phase.pages if progress[p]["transcribe_state"] == "办完"]
    lost = [numbers[p] for p in phase.pages if numbers[p] not in copied]
    blank = [numbers[p] for p in phase.pages if progress[p]["page_content_kind"] in ("空白", "只有略过内容")]
    kind, words, sent, back = _chinese(store)
    first = f"原文照录了 {len(copied)} 页" + (f"（第 {'、'.join(map(str, blank))} 页没有正文）" if blank else "") if copied else "一页也没有照录成"
    if lost and copied:
        first += f"，第 {'、'.join(map(str, lost))} 页没有抄出来"
    return {"copied": copied, "blank": blank, "lost": lost, "chinese": kind, "words": words, "sent": sent, "back": back, "headline": f"{first}；{words}"}


def _chinese(store: Any) -> tuple[str, str, int, int]:
    """中文样稿到了哪一步：哪一种、一句话、送了几段、译回几段。"""
    if not pricing.by_token(store):
        return NOT_READY, "这本书没有备中文试译", 0, 0
    if (done := result(store)) is None:
        if not cm.current(store)["choices"].get(cm.TRIAL_TRANSLATE):
            return NOT_CHOSEN, "没有选中文试译，现在还没有中文", 0, 0
        made = offer(store)
        if made["can"]:
            return WAITING, "正在等中文试译", 0, 0
        if made["sample"] and not made["sample"]["count"]:
            return NO_PIECE, "没有适合试译的完整段落，中文试译没有发", 0, 0
        return NOT_SENT, "中文试译没有发，" + ("额度不够" if made["short"] else "金额保护剩的不够" if made["money"] and money_guard.too_little(made["money"]) else "原因见下面"), 0, 0
    sent, back = len(done["segments"]), sum(x["text"] is not None for x in done["segments"])
    if done["state"] in ("等着发", "在外"):
        return WAITING, "正在等中文试译", sent, back
    if back:
        return (BACK, f"中文试译译回 {back} 段", sent, back) if back == sent else (SOME, f"中文试译送了 {sent} 段，只译回 {back} 段", sent, back)
    if done["state"] == "作罢，没有发":
        return NOT_SENT, "中文试译作罢了，没有发", sent, 0
    unknown = done["state"] == "结果不明" or done["why"] == "single_send_uncertain"
    return (UNKNOWN, "中文样稿未收到有效响应，结果不明", sent, 0) if unknown else (LOST, "中文样稿没有办成", sent, 0)


# --- 开译时沿用 ---


def same_as(store: Any, units: list[WorkUnit], materials: dict[str, Any], model: str, service: dict[str, Any] | None) -> str | None:
    """这一张翻译单和试译发出去的逐项全等，交回试译那一次的发送号；差一样就交回空，照常重译。

    比的是：段和各自的版次、次序、页上的归属、原注、前后只看的、全份译名表和文风、型号和服务说明（连地址、协议）、
    发给模型的说明和交件格式，和那一次有没有整份收全。
    """
    asked = agreed(store)
    order = None if asked is None else next((o for o in _orders(store) if o["order_id"] == asked.used_for and o["status"] == "completed"), None)
    if order is None or model != asked.detail["model"] or not connections.same_service(service, asked.detail["service"]) \
            or json.loads(order["target_units_json"]) != [u.to_dict() for u in units] \
            or json.loads(order["step_materials_json"])["step1"] != materials:
        return None
    attempts = store.conn.execute("SELECT attempt_id, request_payload_json FROM send_attempts WHERE order_id = ? AND outcome = 'processed'",
                                  (order["order_id"],)).fetchall()
    said = PROCESS_REGISTRY.build_format_instructions("translate")
    return attempts[0]["attempt_id"] if len(attempts) == 1 and json.loads(attempts[0]["request_payload_json"])["format_instructions"] == said else None


def take(store: Any, dispatcher: Any, order_id: str, round_no: int, units: list[WorkUnit], materials: dict[str, Any],
         basis_artifact_keys: list[tuple[str, str]]) -> bool:
    """正式译单拟好以后：和试译全等的，把那一份收作待校稿，不再发。交回收没收。照样要校对、通读。"""
    from .dispatch import ReuseMismatch

    if not pricing.by_token(store) or (plan := plans.current(store)) is None:
        return False
    ref = plans.model_for(plan, "translate")
    if (attempt := same_as(store, units, materials, ref, plan["services"].get(ref))) is None:
        return False
    try:
        dispatcher.complete_by_reuse(order_id=order_id, round_no=round_no, process_name="translate", units=units, step_materials={"step1": materials},
                                     source_attempt_id=attempt, basis_original_ids=[], basis_artifact_keys=basis_artifact_keys)
    except ReuseMismatch:
        return False
    return True


def reused_tokens(store: Any) -> list[int]:
    """试译那一次实收的输入、输出：开译时能沿用，就从翻译那一行里据实扣掉。"""
    row = store.conn.execute("SELECT raw_response_json, actual_cost_micros FROM send_attempts WHERE order_id = ? AND outcome = 'processed'",
                             (agreed(store).used_for,)).fetchone()
    used = tokens._reported(row["raw_response_json"], int(row["actual_cost_micros"] or 0)) if row is not None else None
    return [0, 0] if used is None else [used["input"] + used["cache_read"] + used["cache_write"], used["output"]]


__all__ = ["KIND", "LABEL", "LIMIT", "PROCESS", "accept", "closed", "offer", "result", "run", "same_as", "state", "take"]
