"""批处理的命令和工作台动作：交出去的每一批现在怎样，查一次，取消，和整批去留的两张单子。业务在 batches，这里只取来说给读者听、把点头换成决定。

停着的书也能取回：只收件、记账，不发新件，也不解开停办。书正在办的，查和取消只记下，由拿着书的那个进程去问、去说。
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import app_ledger, batches, book_app, commission, pricing
from .config import DEFAULT_CONFIG
from .dispatch import uncertain_items

UNDONE = (batches.AGAIN, batches.NOW_INSTEAD, batches.LEAVE)
CHOICES = (*UNDONE, batches.KEEP, batches.DECLINE, batches.REISSUE)
USAGE: dict[str, str] = {
    "批处理": "批处理 <书文件夹>；列出每一批的型号、项数、服务商状态、提交时间和最晚取回时间；整批没有结果或未收到有效响应的，另列处理命令",
    "取回": "取回 <书文件夹>；立即查询一次，取回办完的结果并记账。不发送新请求，停着的书也能用",
    "取消批": "取消批 <书文件夹> --批 <批号>；请求取消这一批。已经办完的照样收费，也照样取回",
    "定批": f"定批 <书文件夹> --批 <批号> --码 <码> --选 <{'|'.join(CHOICES)}> [--补发走即时]；对整批决定一次，不发送",
}
STATES = {"building": "正在准备，还没有提交", "submitting": "正在交", "submitted": "已提交，等待办完", "unsure": "未收到有效响应，正在查找",
          "lost": "未收到有效响应，也没有查到", "fetched": "已经取回"}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("folder", type=book_app._folder)
    if action in ("取消批", "定批"):
        parser.add_argument("--批", dest="batch", required=True)
    if action == "定批":
        parser.add_argument("--码", dest="token", required=True)
        parser.add_argument("--选", dest="choice", required=True, choices=CHOICES)
        parser.add_argument("--补发走即时", dest="now", action="store_true")


# --- 看 ---


def view(store: Any) -> dict[str, Any]:
    """这本书交出去过的批，和等读者对整批定去留的两种单子。没有走过批的书都是空的。"""
    out: dict[str, Any] = {"batches": [], "undone": [], "lost": []}
    if not batches.rows(store):
        return out
    out["batches"] = [{**b, "name": book_app._round_name(b["round"], {}), "said": STATES[b["state"]]} for b in batches.facts(store)]
    out["undone"] = batches.undone(store)
    out["lost"] = batches.lost(SimpleNamespace(store=store, uncertain_items=lambda: uncertain_items(store)))
    return out


def _when(at: float | None) -> str:
    return "时间未知" if at is None else time.strftime("%m-%d %H:%M", time.localtime(at))


def batch_words(b: dict[str, Any]) -> str:
    """一批一行。"""
    told = f"，服务商状态 {b['remote_state']}" if b["remote_state"] and b["state"] in batches.OUT else ""
    cancel = "" if not b["cancel_asked_at"] else "；已请求取消" if b["cancel_sent_at"] else "；取消请求尚未确认"
    keep = "" if b["state"] == "fetched" else f"；最晚 {_when(b['keep_until'])} 以前取回" if b["keep_until"] else "；结果留存天数未知"
    return (f"{b['name']}，{b['items']} 项，交给 {b['model']}，批号 {b['batch']}：{b['said']}{told}；{_when(b['submitted_at'])} 提交{keep}{cancel}"
            + (f"；{b['words']}" if b["words"] else ""))


def settle_lines(store: Any, folder: Path) -> list[str]:
    """等读者对整批定的，每张单子说什么、敲哪几条。暂不办就是什么也不敲。"""
    seen, out = view(store), []
    for sheet in (*seen["undone"], *seen["lost"]):
        out.append(sheet["words"])
        out += [f"{x}请敲：\n{book_app._command('定批', folder, '--批', sheet['batch'], '--码', sheet['token'], '--选', x)}" for x in sheet["choices"] if x != batches.LEAVE]
    return out


def say(app: Any, args: argparse.Namespace) -> int:
    with book_app.reading(args.folder) as store:
        found, sheets = view(store)["batches"], settle_lines(store, args.folder)
    if not found:
        app.say("这本书没有用过批处理。")
        return book_app.OK
    out = [b for b in found if b["state"] in (*batches.OUT, "lost")]
    app.say("\n".join([*map(batch_words, found), *([f"立即查询请敲：\n{book_app._command('取回', args.folder)}"] if out else []),
                       *(f"取消批 {b['batch']} 请敲（已经办完的照样收费，也照样取回）：\n{book_app._command('取消批', args.folder, '--批', b['batch'])}"
                         for b in out if b["state"] == "submitted" and not b["cancel_asked_at"]), *sheets]))
    return book_app.OK


# --- 做 ---


def _halt(folder: Path, exc: Exception) -> Exception:
    if isinstance(exc, commission.StaleConfirmation):
        return book_app.Halt(book_app.UNCONFIRMED, f"{exc}：\n{book_app._command('批处理', folder)}")
    return book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。")


def fetch(app: Any, args: argparse.Namespace) -> int:
    """`取回`：去问一次，办完的收回来。不领活、不发新件，停着的书还是停着。"""
    try:
        with book_app._writing(args.folder) as store:
            if not batches.rows(store):
                raise book_app.Halt(book_app.REFUSED, "这本书没有用过批处理。")
            connector = app.connect(store, None, None, 0.0)
            try:
                dispatcher = app.dispatcher(store, connector)
                try:
                    dispatcher.batch_desk.recover()
                    dispatcher.batch_desk.collect(force=True)
                finally:
                    dispatcher.close()
            finally:
                book_app._close(connector)
            halted = store.get_book_meta()["run_state"] != "running"
            app.say("\n".join([*map(batch_words, view(store)["batches"]), *settle_lines(store, args.folder),
                               f"已查询一次，没有发送新请求。{'书还停着。' if halted else ''}接着办请敲：\n{book_app._command('继续', args.folder)}"]))
    except book_app.Halt as exc:
        if exc.code != book_app.BUSY:
            raise
        with app_ledger._deciding(args.folder, DEFAULT_CONFIG) as dispatcher:
            count = batches.ask_now(dispatcher.store)
        app.say(f"书正在办理，已让那个窗口查询这 {count} 批。" if count else "书正在办理，没有等待取回的批。")
    return book_app.OK


def cancel(app: Any, args: argparse.Namespace) -> int:
    """`取消批`：记下，再当场去说。书正在办的由那个窗口去说。"""
    try:
        _ask_cancel(args.folder, args.batch)
    except ValueError as exc:
        raise _halt(args.folder, exc) from exc
    app.say("已记录：取消这一批。已经办完的照样收费，也照样取回。")
    return fetch(app, args)


def _ask_cancel(folder: Path, batch: str) -> None:
    with app_ledger._deciding(folder, DEFAULT_CONFIG) as dispatcher:
        batches.ask_cancel(dispatcher.store, batch)


def _settle(folder: Path, batch: str, token: str, choice: str, now: bool = False) -> int:
    with app_ledger._deciding(folder, DEFAULT_CONFIG) as dispatcher:
        if choice in UNDONE:
            return batches.settle_undone(dispatcher.store, batch, token, choice)
        return batches.settle_lost(dispatcher, batch, token, choice, way="now" if now else "batch")


def settled_words(choice: str, count: int, now: bool = False) -> str:
    return {batches.AGAIN: f"已记录：这 {count} 项再交一批。", batches.NOW_INSTEAD: f"已记录：这 {count} 项改成即时办理。", batches.LEAVE: "暂不办，没有改动。",
            batches.KEEP: f"已暂留：这 {count} 项不会自动重发，预留保留；以后找到结果照常取回。", batches.DECLINE: f"这 {count} 项不再补发，按未完成记下；原预留仍按最高用量保留。",
            batches.REISSUE: f"已记录：批准这 {count} 项各补发一次，{'即时办理' if now else '仍走批处理'}。"}[choice]


def settle(app: Any, args: argparse.Namespace) -> int:
    """`定批`：对整批定一次。这里不发，发是“继续”的事。"""
    try:
        count = _settle(args.folder, args.batch, args.token, args.choice, args.now)
    except (ValueError, commission.StaleConfirmation) as exc:
        raise _halt(args.folder, exc) from exc
    app.say(f"{settled_words(args.choice, count, args.now)}接着办请敲：\n{book_app._command('继续', args.folder)}")
    return book_app.OK


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"批处理": say, "取回": fetch, "取消批": cancel, "定批": settle}


# --- 工作台 ---


def _tried(work: Callable[[], Any]) -> Any:
    from .workbench import Refused

    try:
        return work()
    except (ValueError, commission.StaleConfirmation) as exc:
        raise Refused(f"{exc}。", HTTPStatus.CONFLICT) from exc


def _batch(ask: dict[str, Any]) -> str:
    from .workbench import Refused

    if not isinstance(value := ask.get("batch"), str) or not value:
        raise Refused("没有指明是哪一批。")
    return value


def do_ask(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """查一次：正在办的叫它马上去问；没在办的起一条“取回”。"""
    with app_ledger._deciding(folder := app_ledger._of_a_book(folder), DEFAULT_CONFIG) as dispatcher:
        batches.ask_now(dispatcher.store)
        working = book_app.run_facts(dispatcher.store)["working"]
    return {"said": "已让正在办理的窗口查询。"} if working else {**desk._start(ask["book"], "取回", [str(folder)]), "said": "正在查询，不发送新请求。"}


def do_cancel(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    folder, batch = app_ledger._of_a_book(folder), _batch(ask)
    _tried(lambda: _ask_cancel(folder, batch))
    return {**do_ask(desk, folder, ask), "said": "已记录，正在请求取消这一批。"}


def do_settle(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    from .workbench import Refused, _token

    folder, batch, token, choice, now = app_ledger._of_a_book(folder), _batch(ask), _token(ask), ask.get("choice"), ask.get("now") is True
    if choice not in CHOICES:
        raise Refused("没有这个选项。")
    count = _tried(lambda: _settle(folder, batch, token, choice, now))
    return {"said": settled_words(choice, count, now)}


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"batch_ask": do_ask, "batch_cancel": do_cancel, "batch_settle": do_settle}
