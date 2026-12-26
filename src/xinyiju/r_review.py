"""交付以后要花钱的两样：读者指错请译局看看（查错），原文、译名改过以后请译局看牵连（牵连）。

- 一次一张单子：先报看哪几处、最多花多少、用哪条连接哪个型号，读者照码点头才发。只准这一张单子里的这几件。
- 交回来的都是建议，一个字不落笔。读者逐条采纳、不采纳、另改，或者一次点好几条；处置记在读者动作里，重开不会忘。
- 每条建议记着看的是哪一版。书在这以后又改过的，算过期，不落笔；账照结，和采不采纳无关。
- 单子问过什么、看的是哪一版，都在那一次的委托里；办到哪一步从派工单现算，不另存进度。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from . import commission as cm
from . import d_draft as d
from . import decisions, e_apply, edition, money_guard, plan, pricing, quote, r_edit, r_ripple, r_state, unanswered
from .front_desk import MAX_COST_MICROS
from .models import NOTE_MARKER_RE
from .r_formats import DROP_NOTE, FIX_NOTE, FIX_SOURCE, LEAVE, REDO, REWORD, STAY
from .r_state import FILL, FIX, GUIDE, LEFT_ALONE, NOTE, PROCESSES, REWRITTEN, RIPPLE, ROUNDS, SOURCE, TAKEN, WORDS
from .registry import PROCESS_REGISTRY, WorkUnit
from .resume import BookRunner
from .storage import TERMINAL_ORDER_STATUSES

LOOK, FOLLOW = "查错", "牵连"
PER_SHEET = 8  # 牵连复看一张单放几段（待试验）
WAITING, OUTDATED = "待定", "过期"
GIVEN_UP = "放弃"  # 记在那张单子的委托里
NOT_AGAIN = "书在点头以后又改过，准许过的补发没有发；先前发出去的那一次，费用照账上的记"


class Guarded(RuntimeError):
    """一次点好几条，里面有读者改定过的地方；不暗改，列出来请他单独点。"""

    def __init__(self, items: list[str]) -> None:
        self.items = items
        super().__init__("这几处是你先前改定的，不和别的一起改，整批都没有动；要改请单独点：" + "、".join(items))


# --- 报价 ---


def offer(store: Any, ask: dict[str, Any], *, cap_micros: int | None = None, money: Any = None) -> dict[str, Any]:
    """拼一张单子，只看不写。ask 是读者要什么：

    {"kind": "查错", "id": 段号, "seen": 看的是哪一版, "question": 哪里不对, "quote": 指着的那几个字（可空）}
    {"kind": "牵连", "ids": 送哪几段（不给就送挨得近的那些）}

    cap_micros 是读者定的累计上限；不给就用现在的总上限；模拟的书不够这张单子的最高时补到够，真花钱的书不替读者往上提。
    装不下、型号不能看图的，当场说明，不收这张单子。
    """
    r_edit._check_ready(store)
    if waiting := stuck(store):
        raise ValueError(f"上一张单子 {waiting[-1]} 还没有收清，先接着办完它；不想再问的，可以放弃那一张")
    now = edition.current(store)
    if ask.get("kind") == LOOK:
        made = _look(store, now, ask)
    elif ask.get("kind") == FOLLOW:
        made = _follow(store, now, ask)
    else:
        raise ValueError("要写明是查错还是牵连")
    meta, spent = store.get_book_meta(), cm.committed_micros(store)
    counts = made.pop("counts")
    est = pricing.estimate(store, counts)
    # 每种件各量一件，取最大的：读者先看这一下最多占多少，再看整张
    single = max(est.get("单件最大", 0), *(pricing.estimate(store, {k: 1})["最高"] // pricing.SENDS_EACH for k, n in counts.items() if n))
    most = spent + est["最高"]
    if cap_micros is None:
        # 总上限是读者定过的，够用就不动它：问一次小的不该把它降下来，也绝不替他往上提真花钱的
        cap_micros = max(meta["budget_limit_micros"], min(most, pricing.default_cap(store, spent, est)))
    elif cap_micros <= spent:
        raise ValueError(f"上限要写得比已经花掉和占着的 {pricing.money(store).words(spent)} 多")
    case = f"C{len(_grants(store)) + 1:04d}"
    units = [case] if ask["kind"] == LOOK else [f"{case}.{n}" for n, _ in enumerate(made["ripple"], start=1)] + made["fill"]
    basis = {"单子": ask["kind"], "号": case, "书号": meta["book_id"], "连接": meta["selected_connector_name"], "型号": meta["selected_model"],
             "问": made.pop("asked"), "看的是": made["seen"], "取材": made["materials_basis"], "工序": made["processes"], "办哪几件": units, "页": made["pages"],
             "已花": spent, "预计": est, "上限": cap_micros, "计价": pricing.price_of(store), "接在第几个动作后面": now.edits.number,
             "每张几段": PER_SHEET}
    guard = money_guard.propose(store, plan.current(store), money, largest={"total": single}, est=est if plan.current(store) else None)
    basis.update({**cm.stops(store), **guard["basis"]})
    if meta["budget_limit_micros"] > basis["上限"]:  # 照这张点头会把现在的上限往下改：看单子以后加过上限的，旧码要认不得
        basis["现上限"] = meta["budget_limit_micros"]
    if routes := _routes(store, made["processes"]):
        basis["派单"] = routes  # 进确认码：换了型号、换了接收地址，要看过新单子再点头
    for sheet in _sheets(store, now, basis):
        images = len(sheet.materials.get("page_images", []))
        if why := pricing.capacity_problem(store, PROCESSES[sheet.what], sheet.units, sheet.materials, images=images):
            raise ValueError(f"{why}。不想换型号的，你可以自己动手改，不花钱")
    return {"token": cm.token_of(basis), "basis": basis, "money": guard["view"], "why_not": guard["why"], "can_sign": not guard["why"], "case": case, "kind": ask["kind"], "estimate": est, "spent": spent,
            "single": {"most": single, "words": f"其中发一次最多占 {pricing.money_of(basis['计价']).words(single)}"}, "sends": made["sends"],
            "impact": r_ripple.foresee(store, now, **made["touches"]), "may_miss": r_ripple.MAY_MISS,
            "most": most, "cap_micros": basis["上限"], "price": basis["计价"], "connector": basis["连接"], "model": basis["型号"], "pages": made["pages"], "scope": made["scope"],
            "routes": routes}


def _routes(store: Any, processes: list[str]) -> list[dict[str, str]]:
    """按 Token 办的书：这张单子的每道工序交给哪个型号、发到哪一处，照书里现在的派单。别的书没有派单。"""
    chosen = plan.current(store)
    if chosen is None:
        return []
    out = []
    for name in processes:
        ref = plan.model_for(chosen, name)
        fact = chosen["services"][ref]
        out.append({"process": name, "label": PROCESS_REGISTRY.get(name).display_name, "model": ref,
                    "service": fact["label"], "host": fact["host"]})
    return out


def _pages_of(now: edition.Edition, segment_ids: list[str]) -> list[str]:
    used = {p for s in now.snapshot["segments"] if s["segment_id"] in segment_ids for p in s["pages"]}
    return [p["page_id"] for p in now.snapshot["pages"] if p["page_id"] in used]


def _look(store: Any, now: edition.Edition, ask: dict[str, Any]) -> dict[str, Any]:
    by_id = {s["segment_id"]: s for s in now.snapshot["segments"]}
    sid, stamps = ask.get("id"), r_state.stamps(now)
    if sid not in by_id:
        raise ValueError(f"书里现在没有 {sid!r} 这一段")
    if ask.get("seen") != stamps[sid]:
        raise r_edit.Outdated([sid])
    question = ask.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > 1000:
        raise ValueError("要写一句哪里不对，别超过一千字")
    around = _together(now, sid)
    texts = [by_id[sid]["text"], _words(store, now, sid)]
    quote_ = r_edit.from_reader(ask.get("quote") or "", r_edit.labels(texts, _numbers(now)), "\n".join(texts))
    if quote_ and not any(quote_ in t for t in texts):
        raise ValueError("指着的那几个字，在这一段里找不到")
    pages = _pages_of(now, [sid])
    numbers = {p["page_id"]: p["source_page_no"] for p in now.snapshot["pages"]}
    ai_notes = _notes_on(store, around)
    uses_naming = bool(_naming(store))
    seen_map = {
        **{s: stamps[s] for s in around},
        **{n: r_state.stamp_of(store, now.edits, "ai_note", n) for n in ai_notes},
        **({"name_table": r_state.stamp_of(store, now.edits, "name_table")} if uses_naming else {}),
    }
    look_dep = _capture_dep(
        store, now, sid,
        stamps_keys=list(seen_map),
        together=around,
        ai_notes=ai_notes,
        marks=now.snapshot.get("reader_marks", {}).get(sid),
    )
    items_basis = {k: look_dep for k in (*around, *ai_notes)}
    here = "这一段" if len(around) == 1 else f"这一段，连同和它相互引用的共 {len(around)} 段"  # 说给读者听的不带内部段号
    return {"asked": {"id": sid, "question": question.strip(), "quote": quote_, "segments": around},
            "seen": seen_map,
            "materials_basis": {"items": items_basis, "all_targets": list(items_basis)},
            "processes": [PROCESSES[FIX]], "ripple": [], "fill": [], "pages": pages, "counts": {FIX: 1},
            "scope": [f"原书第 {'、'.join(str(numbers[p]) for p in pages)} 页的原页图，{here}的原文和译文，和有关的注"],
            "sends": [f"原书第 {'、'.join(str(numbers[p]) for p in pages)} 页的整页图", f"{here}的原文和译文" + (f"，连同挂在上面的 {len(ai_notes)} 条 AI 注" if ai_notes else ""),
                      "你写的问题和指着的那几个字", *(["译名表和文风"] if uses_naming else [])],
            "touches": {"source": [sid], "words": [sid]}}


def _together(now: edition.Edition, sid: str) -> list[str]:
    """查这一段要一起看的：它引的原注，或者引着它的正文。"""
    by_id = {s["segment_id"]: s for s in now.snapshot["segments"]}
    wanted = {sid, *(n for n in NOTE_MARKER_RE.findall(by_id[sid]["text"]) if n in by_id)}
    if by_id[sid]["role"] == "原注":
        wanted |= {s for s, seg in by_id.items() if sid in NOTE_MARKER_RE.findall(seg["text"])}
    return [s for s in by_id if s in wanted]


def _follow(store: Any, now: edition.Edition, ask: dict[str, Any]) -> dict[str, Any]:
    found = r_ripple.find(store, now)
    items = {i.segment_id: i for i in found.items}
    ids = ask.get("ids")
    if ids is None:
        ids = [s for s, i in items.items() if i.near]
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) or any(s not in items for s in ids):
        raise ValueError("现在没有受牵连、要看的段" if not items else "点的几段里有不在牵连单子上的")
    ids = [s for s in items if s in ids]
    fill = [s for s in ids if items[s].kind == r_ripple.NO_WORDS]
    ripple = [s for s in ids if s not in fill]
    sheets = -(-len(ripple) // PER_SHEET)
    homes = [d.adopted(store, "ai_note")[s]["segment_id"] for s in ids if s.startswith("A")]
    uses_naming = bool(_naming(store))
    seen_map = stamps_of(store, now, ids)
    if uses_naming:
        seen_map["name_table"] = r_state.stamp_of(store, now.edits, "name_table")
    changed_ids = list(found.changed)
    then = r_ripple._Then(store, now.snapshot["snapshot_version_id"]) if fill else None
    items_basis: dict[str, dict[str, Any]] = {}
    for sid in ripple:
        keys = [sid, *(["name_table"] if uses_naming else [])]
        dep = _capture_dep(
            store, now, sid,
            stamps_keys=keys,
            together=_together(now, sid) if sid in now.states else None,
            marks=now.snapshot.get("reader_marks", {}).get(sid) if sid in now.states else None,
            changed_ids=changed_ids,
        )
        items_basis[sid] = dep
    for sid in fill:
        before, after = then.draft.context(sid, sid, (sid,), 1)
        keys = [sid, *(["name_table"] if uses_naming else [])]
        items_basis[sid] = _capture_dep(
            store, now, sid,
            stamps_keys=keys,
            prev_context=list(before),
            next_context=list(after),
        )
    return {"asked": {"ripple": ripple, "fill": fill}, "seen": seen_map,
            "materials_basis": {"items": items_basis, "all_targets": list(ids)},
            "processes": [PROCESSES[k] for k, some in ((RIPPLE, ripple), (FILL, fill)) if some], "ripple": ripple, "fill": fill,
            "pages": _pages_of(now, [*ids, *homes]) or [now.snapshot["pages"][0]["page_id"]], "counts": {RIPPLE: sheets, FILL: len(fill)},
            "scope": [f"{s}：{'；'.join(items[s].why)}" for s in ids],
            "sends": [*([f"{len(ripple)} 处现在的原文、译文和改以前的原文，分 {sheets} 件发", f"改过的 {len(changed_ids)} 段前后两种原文"] if ripple else []),
                      *([f"{len(fill)} 段还没有译的原文，和各自挨着的前后一段，每段一件"] if fill else []), *(["译名表和文风"] if uses_naming else [])],
            "touches": {"words": [s for s in ids if s in now.states]}}


# --- 点头、发出 ---


def accept(store: Any, ask: dict[str, Any], token: str, *, cap_micros: int | None = None, money: Any = None) -> str:
    """照码记下这一张单子的授权，交回单子的号。早就点过头的同一张，不重复记。"""
    if (old := next((g["basis"]["号"] for g in _grants(store).values() if g["token"] == token), None)) is not None:
        return old
    with d.writing(store) as w:
        made = offer(store, ask, cap_micros=cap_micros, money=money)
        if made["token"] != token:
            raise cm.StaleConfirmation("给的码对不上现在这张单子：书、范围、型号或者账变过。请看过新的一张再确认")
        cm.grant(w, {"stage": cm.EDITING, "token": token, "pages": made["pages"], "model": made["model"],
                     "cap_micros": made["cap_micros"], "basis": made["basis"], "choices": {}}, money_guard.take(store, plan.current(store), money, token))
    return made["case"]


def _grants(store: Any) -> dict[str, dict[str, Any]]:
    """历次点过头的单子，照号。加授权会给同一张添版，后来的算数。"""
    return {v.content["basis"]["号"]: v.content for v in store.list_artifact_versions(cm.EDIT_GRANT, artifact_kind="commission")}


@dataclass
class _Sheet:
    order_id: str
    what: str
    units: list[WorkUnit]
    materials: dict[str, Any] = field(default_factory=dict)


def send(store: Any, dispatcher: Any, case: str) -> bool:
    """把这张单子的件派出去、收回来；断在哪里都能再调，已经派了的不重派。都有了交代交回真。

    点头以后书又改过的，看的已经不是这一版：没开的不开，开了还没发的作废，不花这个冤枉钱；已经发出去的照收照记账。
    """
    grant = _grants(store)[case]
    basis = grant["basis"]
    if GIVEN_UP in grant["choices"]:
        return True
    drop_outdated(store, dispatcher)
    if missing := [] if (stale := _changed_since(store, basis)) else [i for i in _order_ids(basis) if i not in _orders(store)]:
        now = edition.current(store)
        for sheet in _sheets(store, now, basis):
            if sheet.order_id in missing:
                dispatcher.create_work_order(
                    order_id=sheet.order_id, round_no=ROUNDS[sheet.what], process_name=PROCESSES[sheet.what], units=sheet.units,
                    max_cost_micros=MAX_COST_MICROS, step_materials={"step1": sheet.materials},
                    **d.basis(sheet.materials.get("page_images", []), segment=(shown := [k for k in basis["看的是"] if k in now.states]),
                              translation=shown, ai_note=[k for k in basis["看的是"] if k.startswith("A")],
                              guide_text=[d.BOOK_ID] if GUIDE in basis["看的是"] else []))
    BookRunner(dispatcher).run_until_idle()
    made = _orders(store)
    return all(made.get(i, "voided" if stale else None) in TERMINAL_ORDER_STATUSES for i in _order_ids(basis))


def drop_outdated(store: Any, dispatcher: Any) -> None:
    """开了单、等着发，可是点头以后书又改过的：作废，不发。运行器见单就发，所以每次接着办以前都先过这一下。

    没有回音、读者准许过再付一次的也一样会发，一起作废：先前那一次的占额不放也不结，回件晚到了照收照结账。没有准许过的不动。
    """
    waiting = {i: "书在点头以后又改过" for i, status in _orders(store).items() if status == "pending"} | dict.fromkeys(_to_pay_again(store), NOT_AGAIN)
    for g in _grants(store).values() if waiting else ():
        mine = [i for i in _order_ids(g["basis"]) if i in waiting]
        if mine and _changed_since(store, g["basis"]):
            for order_id in mine:
                dispatcher.void_work_order(order_id, waiting[order_id])


def outdated(store: Any, orders: set[str]) -> set[str]:
    """这几张查错、牵连的单子里，点头以后书又改过的。再付一次，交回来的建议也是过期的。"""
    return {i for g in _grants(store).values() if (mine := orders & set(_order_ids(g["basis"]))) and _changed_since(store, g["basis"]) for i in mine}


def _to_pay_again(store: Any) -> list[str]:
    """没有回音、准许过补发、还没有发的单子；准许以后又说先留着的不算。"""
    kept = set(unanswered.kept(store.conn))
    return [r["order_id"] for r in store.conn.execute(
        "SELECT o.order_id, a.attempt_id FROM work_orders o JOIN send_attempts a ON a.order_id = o.order_id "
        "WHERE o.status = 'uncertain' AND a.outcome = 'uncertain' AND a.is_superseded = 0")
        if r["attempt_id"] not in kept and decisions.unused(store.conn, decisions.REISSUE, r["attempt_id"]) is not None]


def give_up(store: Any, dispatcher: Any, case: str) -> dict[str, Any]:
    """放弃一张单子：没发出去的不发，不花钱；发出去还没回音的不再等、不再补发，钱照最高的记着，以后回件到了照收、照实更正。

    交回这张单子放弃以后的样子，和 cases 里的一行一样。
    """
    grant = _grants(store).get(case)
    row = next((c for c in cases(store) if c["case"] == case), None)
    if grant is None or row is None:
        raise ValueError(f"没有 {case} 这张单子")
    if row["state"] != "在办":
        raise ValueError(f"{case} 已经有了交代（{row['state']}），不用放弃")
    dispatcher.mark_dead_in_flight_as_uncertain()
    with d.writing(store) as w:
        w.save("commission", cm.EDIT_GRANT, {**grant, "choices": {GIVEN_UP: True}}, "give_up")
    orders = _orders(store)
    for order_id in _order_ids(grant["basis"]):
        if order_id in orders and orders[order_id] not in TERMINAL_ORDER_STATUSES:
            dispatcher.void_work_order(order_id, "读者放弃")
    return next(c for c in cases(store) if c["case"] == case)


def _orders(store: Any) -> dict[str, str]:
    return {r[0]: r[1] for r in store.conn.execute(
        f"SELECT order_id, status FROM work_orders WHERE round_no IN ({','.join('?' * len(ROUNDS))})", tuple(ROUNDS.values()))}


def _order_ids(basis: dict[str, Any]) -> list[str]:
    case, asked = basis["号"], basis["问"]
    if basis["单子"] == LOOK:
        return [f"fx_{case}"]
    sheets = -(-len(asked["ripple"]) // basis.get("每张几段", 8))  # 开单时每张放几段，单子里记着；以后调了也不影响老单子
    return [f"rp_{case}_{n}" for n in range(1, sheets + 1)] + [f"fl_{case}_{sid}" for sid in asked["fill"]]


def stamps_of(store: Any, now: edition.Edition, wanted: Any) -> dict[str, str | None]:
    have = r_state.stamps(now)
    out: dict[str, str | None] = {}
    for k in wanted:
        if k == "name_table":
            out[k] = r_state.stamp_of(store, now.edits, "name_table")
        elif k == GUIDE:
            out[k] = r_state.stamp_of(store, now.edits, "guide_text")
        elif k.startswith("U"):
            out[k] = have.get(k)
        else:
            out[k] = r_state.stamp_of(store, now.edits, "ai_note", k)
    return out


def _dep_stamp(store: Any, now: edition.Edition, key: str, *, have: dict[str, str] | None = None) -> str | None:
    if key == "name_table":
        return r_state.stamp_of(store, now.edits, "name_table")
    if key == GUIDE:
        return r_state.stamp_of(store, now.edits, "guide_text")
    if key.startswith("A"):
        return r_state.stamp_of(store, now.edits, "ai_note", key)
    if key.startswith("U"):
        stamps = r_state.stamps(now) if have is None else have
        if key in stamps:
            return stamps[key]
        # 段已退役（如拆并/删除）：用 segment 表的动作号与版本号钉住退役态，若后续回退复活会变为现存戳
        return f"gone:{r_state.stamp_of(store, now.edits, 'segment', key)}"
    return None


def _source_stamp(store: Any, now: edition.Edition, sid: str) -> str:
    """只钉住某段的原文（segment）版本与存在状态；仅改该段译文时不变，改原文/回改同字/拆并/删/退回必变。"""
    present = "in" if sid in now.states else "gone"
    return f"{present}:{r_state.stamp_of(store, now.edits, 'segment', sid)}"


def _family_members(store: Any, now: edition.Edition, sid: str, *, roots: dict[str, str] | None = None) -> list[str]:
    """与 sid 同根（拆并谱系）且当前仍在底本中的段号，照全书次序。"""
    if roots is None:
        segments = d.adopted(store, "segment")
        if sid not in segments:
            return []
        roots = r_ripple._roots(segments)
    elif sid not in roots:
        return []
    mine = roots[sid]
    return [s["segment_id"] for s in now.snapshot["segments"] if roots.get(s["segment_id"]) == mine]


def _capture_dep(
    store: Any,
    now: edition.Edition,
    target: str,
    *,
    stamps_keys: list[str],
    together: list[str] | None = None,
    ai_notes: list[str] | None = None,
    marks: list[str] | None = None,
    changed_ids: list[str] | None = None,
    prev_context: list[str] | None = None,
    next_context: list[str] | None = None,
) -> dict[str, Any]:
    dep: dict[str, Any] = {
        "target": target,
        "stamps": {k: _dep_stamp(store, now, k) for k in dict.fromkeys(stamps_keys)},
    }
    if together is not None:
        dep["together"] = list(together)
    if ai_notes is not None:
        dep["ai_notes"] = list(ai_notes)
    if marks is not None:
        dep["marks"] = list(marks)
    elif target in now.states:
        dep["marks"] = None
    if changed_ids:
        changed_stamps: dict[str, str] = {}
        changed_families: dict[str, list[str]] = {}
        for cid in dict.fromkeys(changed_ids):
            changed_stamps[cid] = _source_stamp(store, now, cid)
            fam = _family_members(store, now, cid)
            changed_families[cid] = fam
            for member in fam:
                changed_stamps[member] = _source_stamp(store, now, member)
        dep["changed_stamps"] = changed_stamps
        dep["changed_families"] = changed_families
    if prev_context is not None or next_context is not None:
        prev_list, next_list = list(prev_context or []), list(next_context or [])
        dep["prev_context"] = prev_list
        dep["next_context"] = next_list
        dep["context_stamps"] = {cid: _source_stamp(store, now, cid) for cid in dict.fromkeys((*prev_list, *next_list))}
    return dep


def _dep_stale(store: Any, now: edition.Edition, dep: dict[str, Any], *, cache: dict[str, Any] | None = None) -> tuple[bool, str]:
    """统一判断一条取材依赖是否已经过期。派发、恢复、展示、事务内落笔共用此函数。"""
    c = {} if cache is None else cache
    if "have" not in c:
        c["have"] = r_state.stamps(now)
    target = dep["target"]
    for k, old_stamp in dep.get("stamps", {}).items():
        if _dep_stamp(store, now, k, have=c["have"]) != old_stamp:
            return True, f"所依据的 {k} 已变化"
    if "together" in dep:
        if target not in now.states or _together(now, target) != dep["together"]:
            return True, "相关原注或引用关系已变化"
    if "ai_notes" in dep:
        around = dep.get("together") or ([target] if target in now.states else [])
        if _notes_on(store, around) != dep["ai_notes"]:
            return True, "相关 AI 注清单已变化"
    if "marks" in dep and target in now.states:
        if now.snapshot.get("reader_marks", {}).get(target) != dep["marks"]:
            return True, "段内有效注号记号已变化"
    if "changed_families" in dep:
        if "roots" not in c:
            c["roots"] = r_ripple._roots(d.adopted(store, "segment"))
        for cid, old_fam in dep["changed_families"].items():
            if _family_members(store, now, cid, roots=c["roots"]) != old_fam:
                return True, f"牵连起因段 {cid} 发生拆并或回退"
    if "changed_stamps" in dep:
        for cid, old_stamp in dep["changed_stamps"].items():
            if _source_stamp(store, now, cid) != old_stamp:
                return True, f"牵连起因段 {cid} 原文已变化"
    if "prev_context" in dep or "next_context" in dep:
        if target not in now.states:
            return True, "目标段已不存在"
        if "then" not in c:
            c["then"] = r_ripple._Then(store, now.snapshot["snapshot_version_id"])
        before, after = c["then"].draft.context(target, target, (target,), 1)
        if list(before) != dep.get("prev_context", []) or list(after) != dep.get("next_context", []):
            return True, "补译前后邻段已变化"
        for cid, old_stamp in dep.get("context_stamps", {}).items():
            if _source_stamp(store, now, cid) != old_stamp:
                return True, f"补译邻段 {cid} 原文已变化"
    return False, ""


def _item_stale(store: Any, now: edition.Edition, basis: dict[str, Any], target: str, *, cache: dict[str, Any] | None = None) -> tuple[bool, str]:
    """判断一条建议（或某目标）相对 basis 是否过期；旧记录缺少完整依据时明示并阻止自动采用。"""
    mat = basis.get("取材")
    if isinstance(mat, dict) and isinstance(mat.get("items"), dict):
        dep = mat["items"].get(target)
        if dep is not None:
            return _dep_stale(store, now, dep, cache=cache)
        # 未列入取材的目标（异常/损坏）保守判过期
        return True, "单据缺少该目标的取材依据"
    return True, "单据缺少完整取材依据，无法自动采纳"


def _numbers(now: edition.Edition) -> dict[str, str]:
    return {s["segment_id"]: s["note_no"] for s in now.snapshot["segments"]}


def _words(store: Any, now: edition.Edition, sid: str) -> str:
    version = now.states[sid].translation_version_id
    return store.get_artifact_by_version_id(version).content["translation"] if version else ""


def _chinese(store: Any, now: edition.Edition, target: str) -> tuple[str, str]:
    """受牵连的这一处是什么，现在的中文是什么。"""
    if target == GUIDE:
        return "导读", "\n\n".join(store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text").content["paragraphs"])
    if target.startswith("A"):
        return "AI 注", d.adopted(store, "ai_note")[target]["text"]
    return "译文", _words(store, now, target)


def _notes_on(store: Any, segment_ids: list[str]) -> list[str]:
    return [nid for nid, n in sorted(d.adopted(store, "ai_note").items())
            if n["segment_id"] in segment_ids and n["state"] == r_state.NOTE_IN_USE]


def _naming(store: Any) -> dict[str, Any]:
    table = quote.table(store)
    return {"glossary": [dict(n) for n in table["names"]], "style": table["style"]} if table and cm.current(store) is not None else {}


def _sheets(store: Any, now: edition.Edition, basis: dict[str, Any]) -> list[_Sheet]:
    case, asked, naming = basis["号"], basis["问"], _naming(store)
    by_id = {s["segment_id"]: s for s in now.snapshot["segments"]}
    if basis["单子"] == LOOK:
        images = {p["page_id"]: p["page_image_original_id"] for p in now.snapshot["pages"]}
        notes, told = d.adopted(store, "ai_note"), {"segment_id": asked["id"], "issue": asked["question"]}
        return [_Sheet(f"fx_{case}", FIX, [WorkUnit(case, {**told, **({"quote": asked["quote"]} if asked["quote"] else {})})], {
            "page_images": [images[p] for p in basis["页"]],
            "segments": [{"segment_id": s, "source_text": by_id[s]["text"], "translation": _words(store, now, s)} for s in asked["segments"]],
            "printed_notes": [{"segment_id": s, "note_no": by_id[s]["note_no"]} for s in asked["segments"] if by_id[s]["role"] == "原注"],
            "ai_notes": [{"note_id": n, **{k: notes[n][k] for k in ("segment_id", "quote", "text")}} for n in _notes_on(store, asked["segments"])],
            **naming})]
    found = r_ripple.find(store, now)
    items = {i.segment_id: i for i in found.items}
    units = []
    for n, sid in enumerate(asked["ripple"], start=1):
        item, (kind, text) = items[sid], _chinese(store, now, sid)
        source = by_id[sid]["text"] if sid in by_id else ""
        marks = now.snapshot.get("reader_marks", {}).get(sid)
        units.append(WorkUnit(f"{case}.{n}", {
            "kind": kind, "id": sid, "why": "；".join(item.why), "old_source": item.old_source or source, "new_source": source, "text": text,
            "marks": sorted(r_edit.marks_in(source)) if marks is None else marks,
            "renamed": [{"old": old, "new": new} for old, new in item.names]}))
    changed = [{"segment_id": s, "old_source": a, "new_source": b} for s, (a, b) in found.changed.items()]
    each = basis.get("每张几段", 8)
    out = [_Sheet(f"rp_{case}_{i // each + 1}", RIPPLE, units[i:i + each], {"changed": changed, **naming})
           for i in range(0, len(units), each)]
    then = r_ripple._Then(store, now.snapshot["snapshot_version_id"]) if asked["fill"] else None
    for sid in asked["fill"]:
        before, after = then.draft.context(sid, sid, (sid,), 1)
        out.append(_Sheet(f"fl_{case}_{sid}", FILL, [WorkUnit(sid, {
            "source_text": by_id[sid]["text"], **{k: by_id[sid][k] for k in ("role", "note_no", "belongs_to")}})], {
            **{k: [{"segment_id": s, "source_text": by_id[s]["text"]} for s in some]
               for k, some in (("prev_context", before), ("next_context", after))}, **naming}))
    return out


# --- 交回来的建议 ---


def cases(store: Any) -> list[dict[str, Any]]:
    """历次单子各办到哪一步：在办、交回了、没办成、没有发（点头以后书又改过）、放弃了。

    why 是没办成的原因，spent_micros 是这张单子花掉和占着的，again 是能不能照样再问一次。
    """
    orders, out = _orders(store), []
    spent = {r[0]: int(r[1]) for r in store.conn.execute(
        "SELECT order_id, SUM(CASE accounting_state WHEN 'settled' THEN actual_cost_micros WHEN 'released' THEN 0 "
        "ELSE reserved_max_cost_micros END) FROM send_attempts GROUP BY order_id")}
    reasons = {r[0]: r[1] or "" for r in store.conn.execute("SELECT order_id, failure_reason FROM work_orders WHERE status = 'failed' OR failure_reason = ?", (NOT_AGAIN,))}
    for case, g in _grants(store).items():
        mine = _order_ids(g["basis"])
        states = [orders.get(i) for i in mine]
        never = not any(i in spent for i in mine)  # 一次也没发过
        if GIVEN_UP in g["choices"]:
            state = "放弃了"
        elif any(s is not None and s not in TERMINAL_ORDER_STATUSES for s in states) or (None in states and not _changed_since(store, g["basis"])):
            state = "在办"
        else:
            state = "交回了" if "completed" in states else "没有发" if never else "没办成"
        out.append({"case": case, "kind": g["basis"]["单子"], "state": state, "asked": g["basis"]["问"], "token": g["token"],
                    "failed": sum(s in ("failed", "voided", None) for s in states),
                    "why": "、".join(dict.fromkeys(_why(reasons[i]) for i in mine if i in reasons)) or (
                        "点头以后、发出以前，书又改过，所以没有发" if state == "没有发" else
                        ("还没有发出去就放弃了" if never else "放弃了，没有花钱" if not any(spent.get(i) for i in mine) else "发出去以后放弃的，已经发的钱照记") if state == "放弃了" else ""),
                    "spent_micros": sum(spent.get(i, 0) for i in mine), "again": state in ("没办成", "没有发", "放弃了")})
    return out


def stuck(store: Any) -> list[str]:
    """点过头、还没有收清的单子。"""
    return [c["case"] for c in cases(store) if c["state"] == "在办"]


def _why(reason: str) -> str:
    """派工单上记的没办成原因，说成读者看得懂的。"""
    if reason == NOT_AGAIN:
        return reason
    for part, words in (("format_error", "交回来的东西不合要求，退回去重交一次还是不行"), ("truncated", "回件太长，没有交完"),
                        ("refused", "模型不肯办这一件"), ("uncertain", "发出以后未收到有效响应，查不到结果，按最高费用记着")):
        if part in reason:
            return words
    return "没有收到能用的回件"


def _changed_since(store: Any, basis: dict[str, Any], now: edition.Edition | None = None) -> bool:
    now = now or edition.current(store)
    mat = basis.get("取材")
    if isinstance(mat, dict) and isinstance(mat.get("items"), dict):
        cache: dict[str, Any] = {}
        targets = mat.get("all_targets") or list(mat["items"])
        return any(_item_stale(store, now, basis, t, cache=cache)[0] for t in targets)
    fresh = stamps_of(store, now, basis["看的是"])
    if any(fresh[k] != v for k, v in basis["看的是"].items()):
        return True
    return now.edits.last_change > int(basis.get("接在第几个动作后面", 0))


def advice(store: Any, now: edition.Edition | None = None) -> list[dict[str, Any]]:
    """全部建议，照单子先后。state：待定、采纳、不采纳、另改，或者过期（实际取材、起因或版本已变化）。"""
    now = now or edition.current(store)
    decided = {c["id"]: c["choice"] for a in now.edits.actions for c in a["choices"]}
    segments = {s["segment_id"]: s for s in now.snapshot["segments"]}
    cache: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    for case, g in _grants(store).items():
        basis, asked = g["basis"], g["basis"]["问"]
        rows: list[tuple[str, str, str, dict[str, Any], str]] = []  # 号、动作、动哪一个、怎么改、理由
        for i in _order_ids(basis):
            for uid, content in _received(store, i):
                if i.startswith("fx_"):
                    rows += [(f"{uid}.{n}", a["action"], a["target_id"] or asked["id"],
                              {"edits": [{"quote": a["quote"], "replacement": a["replacement"]}]} if a["quote"] else {"text": a["replacement"]},
                              a["reason"]) for n, a in enumerate(content["advice"], start=1)]
                elif i.startswith("rp_"):
                    rows.append((uid, content["action"], asked["ripple"][int(uid.split(".")[1]) - 1],
                                 {"edits": content["edits"]} if content["action"] == REWORD else {"text": content["new_text"]}, content["reason"]))
                else:
                    rows.append((f"{case}.{uid}", REDO, uid, {"text": content["translation"]}, "拆出来的这一段，照翻译的办法译了一遍"))
        for aid, action, target, how, reason in rows:
            stale, stale_why = _item_stale(store, now, basis, target, cache=cache)
            side = SOURCE if action == FIX_SOURCE else GUIDE if target == GUIDE else NOTE if target.startswith("A") else WORDS
            row = {"id": aid, "case": case, "kind": basis["单子"], "action": action, "target": target, "side": side, "reason": reason,
                   "state": decided.get(aid, OUTDATED if stale else WAITING), "protected": f"{side}:{d.BOOK_ID if side == GUIDE else target}" in now.protected,
                   "seen": basis["看的是"].get(target), "before": None, "after": None,
                   **({"stale_reason": stale_why} if stale and aid not in decided else {})}
            if not stale and target in segments:
                texts = [segments[target]["text"], _words(store, now, target)]
                names = r_edit.labels([*texts, how.get("text", "")], _numbers(now))
                old = texts[0] if side == SOURCE else texts[1]
                new = old if action in (LEAVE, STAY) else _applied(old, how)
                row.update(before=r_edit.to_reader(old, names), after=r_edit.to_reader(new, names), how=how)
            elif not stale:
                old = _chinese(store, now, target)[1]
                row.update(before=old, after=old if action == STAY else "" if action == DROP_NOTE else _applied(old, how), how=how)
            out.append(row)
    return out


def _received(store: Any, order_id: str) -> list[tuple[str, dict[str, Any]]]:
    """这张单收下的：单位号 → 内容。照来源单号取，不看现在采用的是哪一版。"""
    rows = store.conn.execute(
        "SELECT artifact_id, content_json FROM artifact_versions WHERE source_order_id = ? ORDER BY version_id", (order_id,)).fetchall()
    return list({r["artifact_id"]: json.loads(r["content_json"]) for r in rows}.items())


def _applied(text: str, how: dict[str, Any]) -> str:
    if "text" in how:
        return how["text"]
    changes = []
    for e in how["edits"]:
        span, why = e_apply.locate(text, e["quote"])
        if span is None:
            raise ValueError(why)
        changes.append(e_apply.Change(*span, e["replacement"]))
    return e_apply.apply_changes(text, changes)


# --- 读者处置 ---


def decide(store: Any, picks: list[dict[str, Any]], *, confirm: str | None = None) -> r_edit.Done | None:
    """逐条或者一批处置，算一个动作。picks 每条是 {"id": 建议号, "choice": 采纳|不采纳|另改, "text": 另改成的整段}。

    在书锁与同一写事务内重核全部依据与保护：有一条过期、有一条处置过了，整批不动；一批里碰到读者改定过的，也整批不动。
    """
    def prepare(now: edition.Edition) -> tuple[list[dict[str, Any]], list[dict[str, str]], str]:
        rows = {a["id"]: a for a in advice(store, now)}
        if not picks or any(not isinstance(p, dict) or p.get("id") not in rows or p.get("choice") not in (TAKEN, LEFT_ALONE, REWRITTEN) for p in picks):
            raise ValueError("没有点哪一条，或者点的建议不认得")
        if len({p["id"] for p in picks}) != len(picks):
            raise ValueError("同一条建议点了两次")
        if done := [p["id"] for p in picks if rows[p["id"]]["state"] in (TAKEN, LEFT_ALONE, REWRITTEN)]:
            raise ValueError(f"{'、'.join(done)} 已经处置过了，没有重复办")
        taking = [p for p in picks if p["choice"] != LEFT_ALONE]
        if late := [p["id"] for p in taking if rows[p["id"]]["state"] == OUTDATED]:
            raise r_edit.Outdated(late)
        writes = [p for p in taking if p["choice"] == REWRITTEN or rows[p["id"]]["action"] not in (LEAVE, STAY)]
        if len(picks) > 1 and (held := [p["id"] for p in writes if rows[p["id"]]["protected"]]):
            raise Guarded(held)

        items: list[dict[str, Any]] = []
        together: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for p in writes:
            together.setdefault((rows[p["id"]]["side"], rows[p["id"]]["target"]), []).append(p)
        for (side, target), mine in together.items():
            first = rows[mine[0]["id"]]
            own = [p for p in mine if p["choice"] == REWRITTEN]
            whole = [p for p in mine if "text" in rows[p["id"]]["how"]]
            if len(mine) > 1 and (own or whole):
                raise ValueError(f"{target} 有几条建议动同一处，请分开点")
            item = {"id": target, "seen": first["seen"]}
            if side == NOTE:
                drop = not own and first["action"] == DROP_NOTE
                items.append({**item, "do": "删注" if drop else "改注", **({} if drop else {"text": own[0].get("text") if own else first["after"]})})
                continue
            if side == GUIDE:
                items.append({**item, "do": "改导读", "text": own[0].get("text") if own else first["after"]})
                continue
            if own:
                text = own[0].get("text")
            else:  # 几处一起落：都照原来那一版的位置算
                seg = next(s for s in now.snapshot["segments"] if s["segment_id"] == target)
                texts = [seg["text"], _words(store, now, target)]
                how = {"edits": [e for p in mine for e in rows[p["id"]]["how"]["edits"]]} if not whole else rows[whole[0]["id"]]["how"]
                text = r_edit.to_reader(_applied(texts[side == WORDS], how), r_edit.labels(texts, _numbers(now)))
            items.append({**item, "do": "改原文" if side == SOURCE else "改译文", "text": text})
        written = {i["id"] for i in items}
        for p in picks:  # 牵连里说不动的、读者不采纳的，都算看过了
            row = rows[p["id"]]
            if row["kind"] == FOLLOW and p not in writes and row["target"] not in written and row["state"] != OUTDATED:
                items.append({"do": "不用动", "id": row["target"], "seen": row["seen"]})
                written.add(row["target"])
        return items, [{"id": p["id"], "choice": p["choice"]} for p in picks], "、".join(dict.fromkeys(f"{p['choice']}建议" for p in picks))

    return r_edit.edit(store, [], confirm=confirm, prepare=prepare)
