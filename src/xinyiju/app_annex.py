"""补办附项：没办成的 AI 注、导读，列单子、照码准许、重办。命令和工作台走同一份业务。还有什么没到手（left）也在这里分清。

单子写明哪几件没办成、预计和最多再占多少、要不要跟着重审；读者照码点了头才算准许，点一次只管单子上的那几件。
没点头的，刷新、重开多少回都不重办。没选的、明说不写的、审完删去的不在单子上，也不重试。
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import book_app as b
from . import commission as cm
from . import d_draft as d
from . import decisions, money_guard, n_state, plan, pricing, quote, unanswered
from .d_deliver import NOT_ASKED
from .n_formats import GUIDE

ANNEXES = (n_state.NOTES, n_state.INTRODUCTION)
USAGE: dict[str, str] = {
    "补办": "补办 <书文件夹> --附项 <AI 注，或者 导读>；列出没有办成的，只看不办",
    "确认补办": "确认补办 <书文件夹> --附项 <同上> --码 <码> [--收件记录 <文件>] [--假模型慢回 <秒>]；确认重办列出的几件，然后继续",
}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("folder", type=b._folder)
    parser.add_argument("--附项", dest="annex", choices=ANNEXES, required=True)
    if action == "确认补办":
        parser.add_argument("--码", dest="token", required=True)
        parser.add_argument("--收件记录", dest="ledger", type=b._folder)
        parser.add_argument("--假模型慢回", dest="slow", type=b._seconds, default=0.0)


# --- 单子 ---


def _failed(store: Any, annex: str) -> list[dict[str, Any]]:
    """这一项附项里没办成的：哪一步、哪张单、哪几件。一张复审单里注和导读都没审成的，各归各的。"""
    found = next((x for x in n_state.standing(store) if x["what"] == annex), None) if cm.late_choices(store) is not None else None
    if found is None or not found["can_redo"]:
        return []
    mine = {n_state.NOTES: (n_state.PLAN, n_state.WINDOW, n_state.WRITE, n_state.AUDIT), n_state.INTRODUCTION: (n_state.INTRO, n_state.AUDIT)}[annex]
    out, facts = [], n_state.NoteFacts(store)
    again = n_state.to_redo(facts) if annex == n_state.NOTES else []  # 收下过、依据改了要重办的几窗统筹：先前付过的照记，不抵这一次
    for order in facts.orders.values():
        units = order.unit_ids if order in again else sorted(u for u in order.remaining if order.kind != n_state.AUDIT or (u == GUIDE) == (annex == n_state.INTRODUCTION))
        if order.settled and order.kind in mine and units:
            paid = store.conn.execute("SELECT COALESCE(MAX(reserved_max_cost_micros), 0), COALESCE(MAX(actual_cost_micros), 0) "
                                      "FROM send_attempts WHERE order_id = ?", (order.order_id,)).fetchone()
            out.append({"step": order.kind, "order": order.order_id, "units": units, "most": int(paid[0]), "estimate": int(paid[1]) or _typical(store, order.kind, len(units))})
    return out


def _typical(store: Any, step: str, count: int) -> int | None:
    """没有实收可照的，照签过的那张单子上这一步平均一件估；单子上没有的说不出，不拿占额顶。"""
    rows = [r for r in ((cm.current(store) or {"basis": {}})["basis"].get("预计") or {}).get("分项", ())
            if r["工序"] in (n_state.PROCESSES[step], n_state.PROCESSES[n_state.PLAN] if step == n_state.WINDOW else "")]
    pieces = sum(r["件数"] for r in rows)
    return sum(r["预计输入"] + r["预计输出"] for r in rows) * count // pieces if pieces else None


def _words_now(store: Any, annex: str) -> dict[str, int | None]:
    """要重办的几窗统筹看的那些段，此刻是哪一版译文：看过单子以后又改过的，旧码不认。"""
    again = n_state.to_redo(n_state.NoteFacts(store)) if annex == n_state.NOTES else []
    return {sid: cm.adopted_version(store, "translation", sid) for o in again for sid in o.units[0]["check_data"]["translation_version_ids"]}


def offer(store: Any, annex: Any) -> dict[str, Any]:
    """补办这一项的单子。数都是账面单位的整数。没有可补办的、眼下不能补办的，token 为空，words 写明为什么。"""
    if annex not in ANNEXES:
        raise ValueError(f"能补办的只有{'、'.join(ANNEXES)}")
    money, items = pricing.money(store), _failed(store, annex)
    cap, spent = store.get_book_meta()["budget_limit_micros"], cm.committed_micros(store)
    most, estimate = sum(x["most"] for x in items), None if any(x["estimate"] is None for x in items) else sum(x["estimate"] for x in items)
    guard = money_guard.propose(store, plan.current(store))
    given = {"annex": annex, "items": items, "estimate": estimate, "most": most, "cap": cap, "left": cap - spent, "unit": money.unit, "token": None,
             "money": guard["view"], "why_not": guard["why"], "can_sign": not guard["why"]}
    if not items:
        return {**given, "words": f"{annex}没有要补办的。没有选的、模型说明不写的、复审删去的都不重试。"}
    names = {n_state.PLAN: "决定哪些地方要注", n_state.WINDOW: "分窗决定哪些地方要注", n_state.WRITE: "写注", n_state.INTRO: "写导读", n_state.AUDIT: "复审"}
    counts = {step: sum(len(x["units"]) for x in items if x["step"] == step) for step in dict.fromkeys(x["step"] for x in items)}
    said = next(x for x in n_state.standing(store) if x["what"] == annex)
    words = (f"{said['words']}。前面的几窗沿用，不重复计费。" if any(x["step"] == n_state.WINDOW for x in items) else "") + "；".join(
        f"{names[step]}{'要重办' if said['state'] == n_state.WAITING else '没办成'} {n} 件" for step, n in counts.items()) + (
        f"。重办预计再用{'量未知' if estimate is None else ' ' + money.words(estimate)}，这几件最多再预留 {money.words(most)}；上限 {money.words(cap)}，剩余 {money.words(cap - spent)}。")
    if any(x["step"] != n_state.AUDIT for x in items):
        words += "补回来的还要再审" + ("，已经写好的导读跟着一起审、不重写" if annex == n_state.NOTES else "") + "；由它产生的几件另行预留，都算在上限里。"
    words += "正文和已完成的不重办；补齐以后另出完整的一版，现有的一版不变。"
    if ready := int(store.conn.execute("SELECT COUNT(*) FROM work_orders WHERE status = 'pending'").fetchone()[0]):
        words += f"另有 {ready} 件已经安排、还没有发送，确认以后会一起发送。"
    given["ready"] = ready
    if b._unsettled(store).get("uncertain"):
        return {**given, "words": words + "还有未收到有效响应的请求，请先处理，再补办。"}
    if guard["why"]:  # 这张单子不带金额，保护要重签的先去那边签
        return {**given, "words": words + "；".join(guard["why"]) + "。"}
    token = cm.token_of({"单子": "补办附项", **decisions.identity(store), **cm.stops(store), "附项": annex,
                         "哪几件": [[x["order"], x["units"]] for x in items], "依据": _words_now(store, annex), "委托": cm.adopted_version(store, "commission"), "已计": spent, **({"开好没发": ready} if ready else {}), **money_guard.mark(store)})
    return {**given, "token": token, "words": words}


def accept(store: Any, annex: Any, token: Any) -> bool:
    """照码准许重办单子上的那几件；同一张码再来一次不重复准许，交回假。"""
    with d.writing(store) as w:
        if any((x.subject, x.token) == (annex, token) for x in decisions.listed(store, decisions.REDO_ANNEX)):
            return False
        now = offer(store, annex)
        if now["why_not"]:
            raise ValueError("；".join(now["why_not"]))
        if now["token"] is None or now["token"] != token:
            raise cm.StaleConfirmation("要补办的几件已经变化，请重新核对报价再确认")
        units = [[x["order"], u] for x in now["items"] for u in x["units"]]
        made, _ = decisions.record(w.conn, decisions.REDO_ANNEX, annex, token, {"units": units, "most": now["most"]})
        decisions.use(w.conn, made, "、".join(x["order"] for x in now["items"]))  # 准许就是把这几件当没办过；再没办成要另点一次头
    return True


def show(app: Any, args: argparse.Namespace) -> int:
    with b.reading(args.folder) as store:
        got = offer(store, args.annex)
    app.say("\n".join([got["words"], *([f"照这样补办，请敲：\n{b._command('确认补办', args.folder, '--附项', args.annex, '--码', got['token'])}"]
                                       if got["token"] else [])]))
    return b.OK


def confirm(app: Any, args: argparse.Namespace) -> int:
    """照码准许，接着办。看过单子以后又停过的一律听停的：用过的码只接得回断电，解不开停办；准许以后、解开以前又叫停的，也不解开。"""
    with b._writing(args.folder) as store:
        go_on = b._command("继续", args.folder, *(["--收件记录", args.ledger] if args.ledger else []))
        stops = plan.stopped_times(store)
        try:
            fresh = accept(store, args.annex, args.token)
        except cm.StaleConfirmation as exc:
            raise b.Halt(b.UNCONFIRMED, f"{exc}：\n{b._command('补办', args.folder, '--附项', args.annex)}") from exc
        except ValueError as exc:
            raise b.Halt(b.REFUSED, f"{exc}。什么都没有动。") from exc
        if not fresh:
            app.check_running(store, go_on)
        # 清单的码里记着停过几次，解开停办的那个事务里会再核一遍：从这一行往后再有人叫停，也解不开
        args.listed = unanswered.go_on_list(store, wait_seconds=app.config.uncertain_wait_seconds,
                                            most_out=max(cm.at_once(store) or 0, app.config.max_in_flight_orders))["token"]
        if plan.stopped_times(store) != stops:
            raise b.Halt(b.HALTED, f"已确认；同时另一个窗口停止了发送，没有继续。要办请敲：\n{go_on}")
        app.say("准许了，接着补办。" if fresh else "先前已经确认过，没有重复办理，继续往下办。")
        return app.work(store, args, *app.outside(store, args))


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"补办": show, "确认补办": confirm}


# --- 还有什么没到手 ---

NOT_YET, PENDING, HALTED, FAILED, DECLINED, GAP, BROKEN = "还没办到", "在等", "停着", "没办成", "你选了不办", "成品里会缺", "记录对不上"
KEPT = "留着原文"  # 程序照规矩留的，不是读者选的
_ANNEX = {n_state.UNKNOWN: PENDING, n_state.DOING: PENDING, n_state.WAITING: NOT_YET, n_state.NO_ROOM: HALTED, n_state.FAILED: FAILED}


def left(store: Any, status: dict[str, Any]) -> list[dict[str, Any]]:
    """这本书还有什么没到手，一样一条：{"kind", "what", "words", "annex"}。正常还没办到的、停着的、没办成的、不办的、补不上的分得开。

    status 是 book_app.book_status 那一份。annex 为真的是正文已经能读、只差的附项，不挡着先读。没有的就不列，不凑条数。
    """
    rows: list[dict[str, Any]] = []

    def add(kind: str, what: str, words: str, annex: bool = False) -> None:
        rows.append({"kind": kind, "what": what, "words": words, "annex": annex})

    c, halted, stage = cm.current(store), status["run_state"] != "running", status["stage"]
    if status["code"] != b.OK:
        add(BROKEN, "办理记录", "；".join(x.strip().removeprefix("记录对不上：") for x in status["missing"] if "记录对不上" in x) or "先停在这里")
    ready = status["readable"]["ready"]
    if not (ready or status["settled"] or (c is not None and c["stage"] == cm.HELD)):
        if halted:
            add(HALTED, "正文", f"停在“{stage}”，点继续才往下办，已完成的都保留")
        elif status["your_turn"]:
            add(PENDING, "正文", "等待确认报价，确认以前不继续，也不产生费用")
        elif status["working"]:
            add(PENDING, "正文", f"正在办“{stage}”，后面的按次序办理，还没轮到的不算缺")
        else:
            add(NOT_YET, "正文", f"办到“{stage}”，现在没有在办理")
    if n := status["reissue_asked"]:
        add(PENDING, "没有回音的", f"{n} 件，等你逐件决定")
    _pages_left(store, c, status["gaps"] or {}, add)
    chosen = cm.late_choices(store)
    for name in (() if chosen is None else ANNEXES):
        if not chosen[name]:
            add(DECLINED, name, "签单的时候没有选")
    for kind, words in untranslated(store):
        add(kind, "不译的部分", words)
    for x in status["lacking"] if ready else ():
        kind = _ANNEX[x["state"]]
        add(HALTED if halted and kind in (PENDING, NOT_YET) and x["state"] != n_state.UNKNOWN else kind, x["what"], x["words"], annex=True)
    return rows


def untranslated(store: Any) -> list[tuple[str, str]]:
    """不译的段：程序默认留原文的，和读者自己挑的，分开说。"""
    skipped = cm.left_out(store)
    usual = skipped & quote.left_by_default(store) if skipped else skipped
    return [*([(KEPT, f"{len(usual)} 段是版权页一类的出版事务，默认不译，原文收在书末")] if usual else []),
            *([(DECLINED, f"{len(skipped - usual)} 段，原文收在书末")] if skipped - usual else [])]


def _pages_left(store: Any, c: dict[str, Any] | None, gaps: dict[str, list[dict[str, Any]]], add: Callable[..., None]) -> None:
    """页和段上的：没抄出来的，开译以前还能重读，开译以后就是成品里的缺口。"""
    numbers = {p["page_id"]: p["source_page_no"] for p in d.manifest_pages(store)} if store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest") else {}
    progress = d.adopted(store, "page_progress")

    def said(pages: Any) -> str:
        return "、".join(map(str, sorted(set(pages))))

    lost = [numbers[p] for p, x in progress.items() if x["page_content_kind"] == "挂账"]
    if lost and c is not None and c["stage"] in (cm.EARLY, cm.READING, cm.REREADING):
        add(FAILED, f"第 {said(lost)} 页", "没有抄出来。" + ("办理整本时会再照录一次" if c["stage"] == cm.EARLY else "办到成书的照实标缺；只办到定名的，看正式报价时可以选重读"))
    elif lost:
        add(GAP, f"第 {said(lost)} 页", "没有抄出来。成品里没有这几页的译文，写明缺页，可以查看原页")
    if pages := {n for x in gaps.get("没对校", ()) if x["kind"] == "页" for n in x["pages"]} - set(lost):
        add(FAILED, f"第 {said(pages)} 页", "抄出来了，没有核对，可能有未发现的错字、漏行")
    if bounds := [x["pages"] for x in gaps.get("没对校", ()) if x["kind"] == "页界" and not set(x["pages"]) & set(lost)]:
        add(FAILED, "接缝", "、".join("第 {} 页和第 {} 页之间".format(*x) for x in bounds) + "没有核对，段落可能断错")
    for name, words in (("没译成", "没有译成，成品里放原文；在阅读页点开那一段，用“改这一段”可以自己补"), ("没校完", "译出来了，没有校完")):
        if found := gaps.get(name):
            add(FAILED, f"{len(found)} 段译文", f"第 {said(n for x in found for n in x['pages'])} 页的，{words}")
    if skipped := [numbers[p] for p, x in progress.items() if x["page_content_kind"] == NOT_ASKED]:
        add(DECLINED, f"{len(skipped)} 页原书", "确认时没有选入范围，成品里写明")


# --- 工作台 ---


def _look(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    from .workbench import Refused

    if folder is None:
        raise Refused("要先说是哪一本书。")
    with b.reading(folder) as store:
        try:
            return offer(store, ask.get("annex"))
        except ValueError as exc:
            raise Refused(f"{exc}。") from exc


def _redo(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """准许和接着办是同一条命令：点头、认码、发出去都在那一个进程里。"""
    from .workbench import Refused, _slow, _token

    if folder is None or ask.get("annex") not in ANNEXES:
        raise Refused("没有指明是哪一本书、补办哪一项。")
    return desk._start(ask["book"], "确认补办", [str(folder), "--附项", ask["annex"], "--码", _token(ask), *_slow(ask), *desk._ledger_argv(ask["book"])])


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"redo_annex": _look}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"redo_annex": _redo}
