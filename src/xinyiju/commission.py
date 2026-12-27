"""委托：读者准办到哪一步、哪几页、最多花多少，和守着它的那道闸。

- 一本书一份委托（对象号 book），每确认一次添一版，旧的都留着。没有委托的书是“开办”一路办到底的那种，不受这里管。
- 确认要带报价单上的码。码由那张单子的全部依据算出，依据里记的是版本号，所以改过再改回同样的字，旧码也不认。
- 闸设在派工领活的那一个事务里，和费用那道闸是同一处，谁也绕不过去；这里只答“准不准”，不发请求、不记账。
- 办到哪里为止写在选项“停点”里：试读、定名、成书。点到成书的另有“贯通”一条：当时签下的选项和条件，报价出来以后逐条对过，
  全符合才自动接着开译，见 quote.through；不符合就停在报价。条件只有钱、授权还算不算数、办不办得动三类；内容上的缺口不拦，写进成书。
- 开译以后译名表还会添版（归并、读者改名）。每添一版都有一条 name_change 写明前版后版，一条接一条；接不上的表不认。
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import d_draft as d
from . import d_phase, decisions, place
from .e_store import production_digest
from .registry import READING_REVIEW_SECOND_MODEL_KEY, SAME_MODEL_AS, validate_process_models

HELD = "收着"  # 只存了原件，还没有委托：准许是零，什么都不许发
EARLY, READING, REREADING, TRANSLATING, EDITING = "前期", "读页", "重读", "开译", "改书"
STAGES = (HELD, EARLY, READING, REREADING, TRANSLATING, EDITING)
EDIT_GRANT = "edit"  # 交付以后改书的单子另存一份（对象号 edit），开译那一份原样留着，译什么、不译什么仍照它
EDIT_PROCESSES = frozenset({"fix_review", "ripple_review", "fill_translate"})
SERVICE = "服务"  # 委托选项：派单和用到的服务说明，见 plan；只有连接名是 api 的书有
STOP_AT, TO_TRIAL, TO_NAMES, TO_BOOK = "停点", "试读", "定名", "成书"  # 委托选项：办到哪里就停下
THROUGH = "贯通"  # 委托选项：点到成书的，签下的选项、预计累计界、硬上限和条件
NAMES_THEN = "签字时的译名表"  # 委托选项：照看试读时签的接着开译的，签字那时译名表是第几版（还没有表的是空的）；后来改过哪些名字照它比
CLASHES = "定名冲突"  # 委托选项：开译时读者定的名字有哪几处打架、怎样了结，见 quote.clashes；没有的不写
TRIAL_TRANSLATE = "试译"  # 委托选项：开书时勾了“再试译”；也是那一件的工序叫法
SECOND_MODEL = "更强型号"  # 委托选项：读页复看仍拿不准时换哪个型号再看一次，空着就是不换

# 照新报价办的书，译完以后还有的几步；旧委托没有确认过这些，不做
LATE_PROCESSES = {"name_merge", "read_through", "note_plan", "note_window", "note_write", "guide", "note_audit"}
_READ = {"seam_observe", "transcribe", "proofread", "reading_review"}
_ALLOWED = {
    HELD: frozenset(),
    EARLY: _READ | {"scout", "trial_translate"},
    READING: _READ | {"overview", "naming"},
    REREADING: _READ | {"naming"},
    TRANSLATING: {"translate", "copyedit", "translation_review"} | LATE_PROCESSES,
}
_IMAGE_ID = re.compile(r"(?:page_img|zoom\d*|rz)_(p\d+)(?:_[ab])?")
BLOCKED = "commission:"  # 停下原因的开头，后面是说给读者听的话
# 发送记录里的一行，其实一个字也没有发：过了闸、写请求头以前书停了，派工当场取消放额。只认派工自己写的这个开头；
# 没连上、对方明说没受理的，都算发过一次
NEVER_LEFT = "(outcome = 'not_accepted' AND accounting_state = 'released' AND COALESCE(error_detail, '') LIKE 'aborted_before_send:%')"


class StaleConfirmation(RuntimeError):
    """确认的不是现在这张单子。"""


class StoppedSince(RuntimeError):
    """命令起步以后又有人叫过停：不解开停办，一件不发。"""


def current(store: Any, which: str = d.BOOK_ID) -> dict[str, Any] | None:
    rec = store.get_adopted_artifact(which, artifact_kind="commission")
    return None if rec is None else rec.content


def token_of(basis: dict[str, Any]) -> str:
    """报价单、开工单上的码。"""
    return production_digest(basis)[:12]


def adopted_version(store: Any, kind: str, artifact_id: str = d.BOOK_ID) -> int | None:
    rec = store.get_adopted_artifact(artifact_id, artifact_kind=kind)
    return None if rec is None else rec.version_id


def stops(store: Any) -> dict[str, int]:
    """进确认码的“停过几次”：叫停以前看过的单子，解开以后也要重看一张再点头。没停过的书不添这一项，原来的码不变。"""
    count = int(store.conn.execute("SELECT COUNT(*) FROM order_events WHERE event_type IN ('book_stopped','book_paused')").fetchone()[0])
    return {"停过": count} if count else {}


def halts(store: Any) -> int:
    """停过、暂停过、被闸拦停过几次。解开停一定要读者点继续，所以数“继续”和现在是不是停着就够。"""
    resumed = int(store.conn.execute("SELECT COUNT(*) FROM order_events WHERE event_type = 'book_resumed'").fetchone()[0])
    return resumed + (store.get_book_meta()["run_state"] != "running")


def margin(chosen: dict[str, Any], other: dict[str, Any], on: bool) -> dict[str, Any]:
    """一样附项单要多少：别的照现在选的，有它和没有它差多少。共用的复审跟着另一样走，所以两样不能相加。"""
    have, without = (chosen, other) if on else (other, chosen)
    rows: dict[str, dict[str, Any]] = {}
    for sign, est in ((1, have), (-1, without)):
        for r in est.get("各件", ()):
            row = rows.setdefault(r["件"], {"件": r["件"], "输入": [0, 0], "输出": [0, 0]})
            for k in ("输入", "输出"):
                row[k] = [a + sign * b for a, b in zip(row[k], r[k])]
    return {"on": on, **{k: have[k] - without[k] for k in ("低", "高", "预计", "最高")}, **({"各件": list(rows.values())} if rows else {})}


def committed_micros(store: Any) -> int:
    return int(store.recompute_summary()["committed_micros"])


def grant(w: d.Writer, content: dict[str, Any], guard: dict[str, Any] | None = None) -> None:
    """在调用者的事务里记下一份委托，费用上限和型号一起生效。guard 是这次点头同时签下的金额保护；不给就不动它。

    上限是读者当次定的总数，不许低于已经花掉和占着的；它和总账用的是同一个数，不另设一本。
    """
    if why := place.words(w.store):
        raise ValueError(why)
    cap = content["cap_micros"]
    spent = committed_micros(w.store)
    if cap < spent:
        raise ValueError(f"上限不能低于已经花掉和占着的（{spent}）")
    w.save("commission", EDIT_GRANT if content["stage"] == EDITING else d.BOOK_ID, content, "grant")
    w.conn.execute("UPDATE book_meta SET budget_limit_micros = ?, selected_model = ? WHERE id = 1", (cap, content["model"]))
    before, chosen = w.store.get_book_meta()["process_models"], None
    if service := content["choices"].get(SERVICE):
        chosen = {**service["processes"], READING_REVIEW_SECOND_MODEL_KEY: service["second"]}
    elif SECOND_MODEL in content["choices"]:  # 没提这一样的委托（报价、提上限）不动它
        chosen = {**before, READING_REVIEW_SECOND_MODEL_KEY: content["choices"][SECOND_MODEL]}
    if chosen is not None:
        chosen = validate_process_models(chosen)
        w.conn.execute("UPDATE book_meta SET process_models_json = ? WHERE id = 1", (json.dumps(chosen, ensure_ascii=False, sort_keys=True),))
    if service:
        _hand_over(w, before, chosen, content["model"])
    w.store._append_event(w.conn, event_type="commission_granted", detail={
        "stage": content["stage"], "token": content["token"], "budget_limit_micros": cap, "model": content["model"]},
        created_at=_now(w.conn))
    if guard is not None:
        from . import money_guard  # 它也要用本模块

        money_guard.write(w, guard)


def raise_cap(w: d.Writer, cap: int) -> None:
    """读者加授权：只提上限，准办到哪一步、哪几页都不变。没有委托的书只有书上那一个数。"""
    if (c := current(w.store)) is not None:
        grant(w, {**c, "cap_micros": cap})
    else:
        w.conn.execute("UPDATE book_meta SET budget_limit_micros = ? WHERE id = 1", (cap,))


def _hand_over(w: d.Writer, before: dict[str, Any], chosen: dict[str, Any], default: str) -> None:
    """换了派单，还没有交代的单子跟着换：待派的、结果不明等补发的，再发时用新型号。已经发出的那几次照原样记着，不改。

    账上还写着“在办”的（上次办到一半被强关）也换：它收清以后要转成结果不明再补发，留着旧型号就过不了派单那道闸。
    """
    old_second = before.get(READING_REVIEW_SECOND_MODEL_KEY)
    for r in w.conn.execute("SELECT order_id, process_name, model_name FROM work_orders WHERE status IN ('pending', 'in_progress', 'uncertain')").fetchall():
        second = r["process_name"] == "reading_review" and old_second and r["model_name"] == old_second
        to = (chosen.get(READING_REVIEW_SECOND_MODEL_KEY) if second else None) or chosen.get(SAME_MODEL_AS.get(r["process_name"], r["process_name"])) or default
        if to != r["model_name"]:
            w.conn.execute("UPDATE work_orders SET model_name = ? WHERE order_id = ?", (to, r["order_id"]))
            w.store._append_event(w.conn, order_id=r["order_id"], event_type="order_model_changed",
                                  detail={"from": r["model_name"], "to": to}, created_at=_now(w.conn))


AT_ONCE, MOST_AT_ONCE = "at_once", 16


def check_at_once(content: dict[str, Any]) -> None:
    if type(content["count"]) is not int or not 1 <= content["count"] <= MOST_AT_ONCE:
        raise ValueError(f"同时发几件要写 1 到 {MOST_AT_ONCE}")


def at_once(store: Any) -> int | None:
    """读者给这本书定的同时发几件；没定过是空的，由连接自己的默认定。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind=AT_ONCE)
    return None if rec is None else rec.content["count"]


def set_at_once(store: Any, count: int) -> None:
    with d.writing(store) as w:
        if at_once(store) != count:
            w.save(AT_ONCE, d.BOOK_ID, {"count": count}, "reader")


def _now(conn: Any) -> float:
    return float(conn.execute("SELECT (julianday('now') - 2440587.5) * 86400.0").fetchone()[0])


# --- 闸 ---


def refusal(store: Any, process_name: str, unit_ids: list[str], step_context: dict[str, Any]) -> str | None:
    """这一次发送准不准。准就交回空，不准交回为什么。在领活的事务里调，看到的就是这一刻的事实。"""
    if process_name in EDIT_PROCESSES:  # 只准读者刚点过头的那一张单子
        c = current(store, EDIT_GRANT)
        if c is None or process_name not in c["basis"]["工序"] or not set(unit_ids) <= set(c["basis"]["办哪几件"]):
            return "这一件不在你确认过的那张单子里"
        if over := sorted(_images(step_context) - set(c["pages"])):
            return f"要看的{_pages(over)}没有准许看"
        return None
    c = current(store)
    if c is None:
        return None
    if c["stage"] == HELD:
        return "这本书只是先收着，还没有委托"
    if process_name == "trial_translate" and c["stage"] == EARLY:
        return _trial_refusal(store, c, unit_ids, step_context)
    if process_name not in _ALLOWED[c["stage"]]:
        return f"现在的委托只到“{c['stage']}”，还没有准许办这一步"
    if c["stage"] == TRANSLATING:
        if process_name in LATE_PROCESSES and late_choices(store) is None:
            return "这本书的报价里没有这一步，要照原来的办法办完"
        from . import r_state  # 它也要用本模块

        # 先读着正文就改了译名的，是改书的一个动作，逐条有记录；附项照开译时的授权接着办。绕开记录换表的照旧不认
        now = translation_basis(r_state.before(store))
        if now != {"底本": c["basis"].get("底本"), "译名表": name_chain(store)[-1]}:
            return "底本或者译名在确认以后变了，要照新的报价单再确认一次"
        return None
    granted = set(c["pages"])
    if process_name == "scout":
        seen_ok = granted
    else:
        phase, order = d_phase.current(store), d.page_ids(store)
        if phase.kind == d_phase.WHOLE:  # 有委托的书一定分趟；还没开趟就谈不上责任页
            return "还没有挑好这一趟办哪几页"
        duty = set(phase.pages) & granted
        if process_name == "transcribe" and not set(unit_ids) <= duty:
            return f"{_pages(unit_ids)}不在准许抄的页里"
        if process_name == "seam_observe" and not duty & set(unit_ids[0].split("_")):
            return f"页界 {unit_ids[0]} 两头都不在准许办的页里"
        if phase.kind == d_phase.REREAD:
            # 重读补回一页，前一页的后缝要跟着补看，落笔牵到的页要补查；都是先前准过、抄过的页
            touched = {p for p, s in d.adopted(store, "page_progress").items() if s.get("recheck_needed") == phase.number}
            duty |= (set(phase.proof_pages or ()) | touched) & granted
        if process_name == "proofread" and not set(unit_ids) <= duty:
            return f"{_pages(unit_ids)}不在准许对校的页里"
        seen_ok = duty | set(d_phase.neighbours(order, duty))
        if process_name == "reading_review":
            if phase.kind == d_phase.REREAD:
                seen_ok |= _reread_evidence(store, phase, order, set(unit_ids), seen_ok, granted)
            else:
                copied = {p for p, s in d.adopted(store, "page_progress").items() if s["transcribe_state"] == "办完"}
                seen_ok |= copied | set(d_phase.neighbours(order, copied))
    if over := sorted(_images(step_context) - seen_ok):
        return f"要看的{_pages(over)}没有准许看"
    return None


def _trial_refusal(store: Any, c: dict[str, Any], unit_ids: list[str], step_context: dict[str, Any]) -> str | None:
    """试译：只准读者同意过的那一张，段、材料、型号和那时一样；同意只管一次发送。"""
    said = [x for x in decisions.listed(store, decisions.TRY_TRANSLATE) if x.used_for and not _sent(store, x.used_for)]
    if not said:
        return "这次试译没有你的同意，或者已经发过一次"
    asked = said[-1].detail
    if unit_ids != [u["unit_id"] for u in asked["units"]] or step_context != asked["materials"]:
        return "试译要发的和你同意时看到的不一样"
    service = c["choices"].get(SERVICE) or {"processes": {}, "default": c["model"], "services": {}}
    if (ref := service["processes"].get("translate") or service["default"]) != asked["model"] or service["services"].get(ref) != asked["service"]:
        return "同意试译以后换过服务或者型号，这一件没有发"
    return None


def _sent(store: Any, order_id: str) -> bool:
    return store.conn.execute(f"SELECT 1 FROM send_attempts WHERE order_id = ? AND NOT {NEVER_LEFT} LIMIT 1", (order_id,)).fetchone() is not None


def model_refusal(store: Any, model: str) -> str | None:
    """派单之外的型号一律不发。没有派单的书（旧连接、样书）不归这里管。"""
    c = current(store)
    service = None if c is None else c["choices"].get(SERVICE)
    if service is None or model in service["services"]:
        return None
    return f"这一件要用的 {model} 不在你确认过的派单里"


def _reread_evidence(store: Any, phase: d_phase.Phase, order: list[str], units: set[str],
                     seen: set[str], granted: set[str]) -> set[str]:
    """复看只可加本趟疑问的实际字源，以及负责复看页的后一页图。"""
    extra: set[str] = set()
    for group in d.adopted(store, "doubt_group").values():
        page = group["assigned_page_id"]
        if group["cycle"] not in phase.cycles or page not in seen:
            continue
        refs = [ref for ref in group["source_refs"] if ref["doubt_id"] in units]
        if refs:
            extra.update(d.pair_of(order, page))
            extra.update(p for ref in refs for p in ref["pages"] if p in granted)
    return extra


def translation_basis(store: Any) -> dict[str, Any]:
    """开译认的两样东西：交出的底本、译名表。"""
    return {"底本": adopted_version(store, "draft_snapshot"), "译名表": adopted_version(store, "name_table")}


def settled_titles(store: Any) -> dict[str, str]:
    """确认开译以后，题名用译名表里的译法，不再派翻译。段号 → 译法；没有委托的书是空的。"""
    c = current(store)
    if c is None or c["stage"] != TRANSLATING:
        return {}
    return {t["segment_id"]: t["text"] for t in store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table").content["titles"]}


def _choice(store: Any, name: str) -> Any:
    c = current(store)
    return None if c is None or c["stage"] != TRANSLATING else c["choices"][name]


def late_choices(store: Any) -> dict[str, bool] | None:
    """读者要不要 AI 注、要不要导读。照旧报价办的、没有委托的书交回空：归并、通读、注释、导读都不做。"""
    c = current(store)
    if c is None or c["stage"] != TRANSLATING or not {"AI 注", "导读"} <= set(c["choices"]):
        return None
    return {k: c["choices"][k] for k in ("AI 注", "导读")}


# --- 译名表开译以后一版接一版 ---


def name_changes(store: Any) -> list[dict[str, Any]]:
    """译名表历次添版的记录，照先后。"""
    found = store.list_adopted_artifacts(artifact_kind="name_change")
    return [found[k].content for k in sorted(found, key=lambda k: int(k[1:]))]


def names_at_start(store: Any) -> int | None:
    """确认开译时的那一版译名表。以后加授权、改书的委托另有自己的依据，不看那些。"""
    opened = [r.content for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="commission") if r.content["stage"] == TRANSLATING]
    return opened[-1]["basis"].get("译名表") if opened else None


def name_chain(store: Any) -> list[int]:
    """确认报价时的那一版译名表，和以后照记录一版接一版换成的各版。没有记录、接不上的不在里面。

    只管出网页以前；交付以后读者改的译名在 r_state 那条链上，两条互不相认。
    """
    chain = [names_at_start(store)]
    for change in name_changes(store):
        if change["before_version_id"] == chain[-1]:
            chain.append(change["after_version_id"])
    return chain


def left_out(store: Any) -> frozenset[str]:
    """读者定了不译的段。"""
    return frozenset(_choice(store, "不译的段") or ())


def set_aside(store: Any) -> frozenset[str]:
    """不译的部分连题名、图一起收在书末的段。"""
    return frozenset(_choice(store, "收在书末") or ())


def naming_materials(store: Any) -> dict[str, Any]:
    """翻译、校对、复看都照同一张译名表：名字、适用范围、是不是读者定的，和全书文风。没有委托的书不带。"""
    if _choice(store, "不译的段") is None:
        return {}
    return naming_of(store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table").content)


def naming_of(table: dict[str, Any]) -> dict[str, Any]:
    return {"glossary": [dict(n) for n in table["names"]], "style": table["style"]}


def book_title(store: Any) -> str:
    """成品封面上的书名：定过名的用译名表里的，没有的用开书时写的。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    return (rec.content["book_title"]["text"] if rec is not None else "") or store.get_book_meta()["title"]


def still_to_ask(store: Any, missing: dict[str, list[dict[str, Any]]]) -> bool:
    """出网页以前还有没有要读者点头的缺项。选了“缺口照做”的（单子上默认）四种都不问，成品里逐处写明。

    选了交书前问的、没有委托的照旧问；报价时明说过照做的那几页，和因为它们才查不成的页界，不再问第二遍。
    """
    c = current(store)
    choices = c["choices"] if c is not None and c["stage"] == TRANSLATING else {}
    if choices.get("缺口照做"):
        return False
    if not choices.get("缺页照做"):
        return any(missing.values())
    known = {x["page_id"] for x in missing["没抄出来"]}
    left = [x for x in missing["没对校"] if x.get("page_id") not in known and not known & set(x.get("boundary_id", "").split("_"))]
    return bool(left or missing["没校完"] or missing["没译成"])


def _images(value: Any) -> set[str]:
    """材料里点到的原页图、放大图各是哪一页的。"""
    if isinstance(value, dict):
        return set().union(*map(_images, value.values())) if value else set()
    if isinstance(value, (list, tuple)):
        return set().union(*map(_images, value)) if value else set()
    found = _IMAGE_ID.fullmatch(value) if isinstance(value, str) else None
    return {found.group(1)} if found else set()


def _pages(ids: Any) -> str:
    return f"第 {'、'.join(str(x).lstrip('p') for x in ids)} 页"
