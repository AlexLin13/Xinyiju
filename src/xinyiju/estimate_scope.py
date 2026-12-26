"""估的是哪一段、照什么估的，和办完以后拿哪一段实际去比。只留底、只对照，不改估价公式。

估价和实际要同范围、同阶段才能相减：开书时粗估的是整本连附项，后来缩了页、去了注，两个数就不是一回事。
范围口径存在单子旁边（报价留底里，开工单存进委托的选项），不进确认码。
"""

from __future__ import annotations

from typing import Any

from . import commission as cm
from . import d_draft as d
from . import pricing, r_state, tokens

KEY = "估价口径"
EARLY, WHOLE, TO_NAMES, TO_BOOK, MAKING, REREADING = "识书和试读", "整本从头到尾", "读完到定名", "读完到成书", "开译到成书", "补读缺页和补定名"


def scope(store: Any, stage: str, est: dict[str, Any], *, pages: list[str], options: dict[str, bool], spent: int, reused: list[int] = ()) -> dict[str, Any]:
    """这一张单子估的是什么。件数照单子上的工序；密度是本书实有的，没有抄出字来的是空。"""
    thick = tokens.density(store) if store is not None else None
    ready = set() if store is None else {p for p, s in d.adopted(store, "page_progress").items() if s["transcribe_state"] == "办完"}
    done = 0 if store is None else int(store.conn.execute("SELECT COUNT(*) FROM work_orders WHERE status = 'completed'").fetchone()[0])
    return {"阶段": stage, "页": list(pages), "已抄好的页": [p for p in pages if p in ready], "还没抄的页": [p for p in pages if p not in ready], "已办好几件": done,
            "还要几件": dict(est["件数"]), "附加": dict(options), "密度": thick and {"每页几个 Token": thick[0], "每页几个字": thick[1]},
            "沿用": {"试译的输入": reused[0], "试译的输出": reused[1]} if reused else {}, "已花": spent, "低": est["低"], "高": est["高"], "预计": est["预计"],
            "拿不准的": list(est.get("words", ())) + ([] if thick else ["字的疏密还不知道，照样本估"])}


def _spent_between(store: Any, begin: float, end: float | None, skip: set[str]) -> tuple[int, int, int]:
    """这一段时间里发出的：（记在账上的，几件，里面还说不准的几件）。"""
    rows = store.conn.execute(
        "SELECT a.accounting_state AS state, a.cost_estimated AS guessed, a.actual_cost_micros AS paid, a.reserved_max_cost_micros AS held, o.process_name AS process "
        "FROM send_attempts a JOIN work_orders o USING (order_id) WHERE a.sent_at >= ? AND a.sent_at < ? AND a.accounting_state != 'released'",
        (begin, end if end is not None else float("inf"))).fetchall()
    mine = [r for r in rows if r["process"] not in skip]
    return (sum(int(r["paid"] if r["state"] == "settled" else r["held"]) for r in mine), len(mine), sum(r["state"] != "settled" or bool(r["guessed"]) for r in mine))


def compare(store: Any) -> list[dict[str, Any]]:
    """点过头的每一张估价，和它管的那一段真用掉的。同范围、同阶段、都结清了才给差多少，不然写明为什么不能比。"""
    grants, signed, out = [r for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="commission") if r.content["basis"]], [], []
    for r in grants:  # 加上限、换服务会照同一张再存一版，从头一版算起
        if not signed or signed[-1].content["basis"] != r.content["basis"]:
            signed.append(r)
    published = r_state.published(store)
    for n, rec in enumerate(signed):
        c, basis = rec.content, rec.content["basis"]
        after = signed[n + 1] if n + 1 < len(signed) else None
        est, kind = basis.get("预计"), basis.get("单子")
        if "估计" in basis:
            est, stage, skip = basis["估计"]["early"], EARLY, {"trial_translate"}
            whole = basis["估计"]["whole"]
            out.append({"stage": WHOLE, "pages": len(c["pages"]), "low": whole["低"], "high": whole["高"], "actual": None, "calls": None, "comparable": False,
                        "why_not": f"那是照全部 {len(c['pages'])} 页、注和导读都要估的整本粗估，和后来分段签的不是同一段，不能相减"})
        elif kind == "开工单":
            stage, skip = TO_BOOK if basis[cm.STOP_AT] == cm.TO_BOOK else TO_NAMES, {"trial_translate"}
            if stage == TO_BOOK and after is not None and after.content["basis"].get("单子") == "正式报价" and after.content["stage"] == cm.TRANSLATING \
                    and after.content["pages"] == c["pages"] and all(after.content["choices"].get(k) == v for k, v in basis["选项"].items() if k in ("AI 注", "导读")):
                after = signed[n + 2] if n + 2 < len(signed) else None  # 贯通：报价是替读者接着办的，仍是这一段
        elif kind == "正式报价":
            stage, skip = REREADING if c["stage"] == cm.REREADING else MAKING, set()
        else:
            continue
        end = after.created_at if after is not None else None
        paid, calls, unsure = _spent_between(store, rec.created_at, end, skip | cm.EDIT_PROCESSES)
        finished = after is not None if stage in (EARLY, TO_NAMES, REREADING) else bool(published)
        changed = [r for r in grants if rec.created_at < r.created_at < (end or float("inf")) and r.content["choices"].get(cm.SERVICE) != c["choices"].get(cm.SERVICE)]
        why = "这一段还没有办完" if not finished else f"还有 {unsure} 件没有可信的实报" if unsure else "中途换过服务或者型号" if changed else ""
        out.append({"stage": stage, "pages": len(c["pages"]), "low": est["低"], "high": est["高"], "actual": paid, "calls": calls, "comparable": not why, "why_not": why,
                    "off": None if why else paid - est["高"] if paid > est["高"] else min(0, paid - est["低"])})
    return out if pricing.by_token(store) else []
