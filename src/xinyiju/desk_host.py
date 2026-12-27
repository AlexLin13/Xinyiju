"""桌面外壳要的后台口子：书都办到哪了、停下、退出。

状态和工作台那一页认的是同一份事实（book_app），不另存；在办、停着、等看单子的几句查询就认得出，别的才整本现算。
只为轮询便宜，在内存里记着没变的书上次算出的结果。
凭 `X-Shell-Key` 放行由工作台那一头做，这里只管办事。
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable

from . import batches, book_app, bookshelf, commission, e_store, front_desk, unanswered
from . import plan as plans

_DONE = "办完了"  # book_status 里的步骤名
_BY_USER = ("user_stop", "user_pause")


def announce(server: Any) -> str:
    """给这台服务配上外壳用的钥匙和收尾的办法，交回打到标准输出的那一行 JSON。"""
    server.shell_key = secrets.token_urlsafe(32)

    def new_url() -> str:  # 外壳改用浏览器时，再开一次要一把新的一次性钥匙
        server.ticket = secrets.token_urlsafe(32)
        return server.url

    # 回话先送出去再关门
    server.desk.shell_quit = lambda: threading.Timer(0.3, server.shutdown).start()
    server.desk.shell_new_url = new_url
    return json.dumps({"url": server.url, "shell_key": server.shell_key, "pid": os.getpid()})


def watch_stdin(on_eof: Callable[[], None]) -> None:
    """外壳握着标准输入那一头；它没了（退出或者崩了）这根管子就断，工作台跟着收尾，不留孤零零的后台。"""
    mine = os.dup(0)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)  # 别让之后起的子进程接到这根管子上
    os.close(null)

    def wait() -> None:
        try:
            while os.read(mine, 1024):
                pass
        except OSError:
            pass
        on_eof()

    threading.Thread(target=wait, daemon=True).start()


def route(desk: Any, method: str, path: str, body: dict[str, Any] | None) -> tuple[HTTPStatus, dict[str, Any]] | None:
    if method == "GET" and path == "/shell/status":
        return HTTPStatus.OK, {"books": status(desk)}
    if method == "GET" and path == "/shell/busy":
        return HTTPStatus.OK, {"books": busy(desk)}
    if method == "POST" and path == "/shell/stop":
        return HTTPStatus.OK, stop(desk, (body or {}).get("books"))
    if method == "POST" and path == "/shell/ticket" and hasattr(desk, "shell_new_url"):
        return HTTPStatus.OK, {"url": desk.shell_new_url()}
    if method == "POST" and path == "/shell/quit" and hasattr(desk, "shell_quit"):
        desk.shell_quit()
        return HTTPStatus.OK, {"quit": True}
    return None


def busy(desk: Any) -> list[dict[str, Any]]:
    """还在办的几本。halted 是这本书自己记着已经停发：外壳只凭它说“已停”，不凭“叫过停了”。"""
    return [{k: b[k] for k in ("name", "title", "in_flight", "halted")} for b in status(desk) if b["kind"] == "working"]


def _put_down(desk: Any, name: str) -> bool:
    """外面只有等取回的批、没有别的在办的，记一笔放下就行，不算停过。记完再看一眼有没有刚起步的命令：有就不能这样了事。"""
    try:
        folder = desk.shelf.register.places()[name]
        store = book_app._open(folder, holding_lock=False)
        try:
            return batches.put_down(store) and not book_app.starting(folder, plans.stopped_times(store))
        finally:
            store.close(do_checkpoint=False)
    except Exception:  # noqa: BLE001 - 放不下的照平常停，停不了那一头会说
        return False


def stop(desk: Any, names: Any = None) -> dict[str, Any]:
    """外壳退出、关机以前叫停；不点名就是全部在办的。和页面上的“停止”走同一个入口；只剩等取回的批的那几本放下就行，授权照旧。"""
    if not isinstance(names, list):
        names = [b["name"] for b in busy(desk)]
    stopped, failed = [], []
    for name in names:
        try:
            if _put_down(desk, name):
                stopped.append(name)
                continue
            desk.do({"action": "stop", "book": name})
            stopped.append(name)
        except Exception as exc:  # noqa: BLE001 - 一本停不了不耽误别的
            failed.append({"name": name, "why": book_app._plain(exc)})
    return {"stopped": stopped, "failed": failed}


def status(desk: Any) -> list[dict[str, Any]]:
    cache: dict[str, tuple[Any, dict[str, Any]]] = desk.__dict__.setdefault("_shell_seen", {})
    overview = desk.overview()
    places = desk.shelf.register.places()
    names = list(dict.fromkeys([*overview["books"], *overview["opening"], *desk.still_working()]))
    out = []
    for name in names:
        with desk._lock:
            jobs = [(j.action, j.running) for j in desk.jobs.get(name, [])]
        stamp = (_stamp(places.get(name)), tuple(jobs))
        held = cache.get(name)
        # 在办的每次现看：办书进程没了也得看得出来
        if held and held[0] == stamp and held[1]["kind"] != "working" and not any(r for _, r in jobs):
            out.append(held[1])
            continue
        try:
            entry = _one(desk, name, places.get(name))
        except Exception as exc:  # noqa: BLE001 - 读不出的书照实说，下回再看；不拿它冒充状态变了
            out.append(held[1] if held else _entry(name, state=book_app._plain(exc)))
            continue
        cache[name] = (stamp, entry)
        out.append(entry)
    return out


def _stamp(folder: Path | None) -> tuple[Any, ...]:
    if folder is None:
        return ()
    marks = []
    for part in (book_app.BookStore.DB_FILENAME, book_app.BookStore.DB_FILENAME + "-wal", book_app.BookStore.LOCKS_DIRNAME):
        try:
            seen = os.stat(folder / part)
            marks.append((seen.st_size, seen.st_mtime_ns))
        except OSError:
            marks.append(None)
    return (str(folder), *marks)


def _entry(name: str, **facts: Any) -> dict[str, Any]:
    return {"name": name, "book_id": "", "title": f"《{name}》", "state": "", "kind": "idle", "in_flight": 0, "version": "",
            "by_user": False, "jobs": 0, "halted": False, **facts}


def _one(desk: Any, name: str, folder: Path | None) -> dict[str, Any]:
    with desk._lock:
        ran = list(desk.jobs.get(name, []))
        jobs = [j.facts() for j in ran]
    running = any(j["running"] for j in jobs)
    if folder is None:  # 正在建、还没建成的书
        failed = bool(jobs) and not running and jobs[-1]["code"] not in (0, 7)
        return _entry(name, kind="working" if running else "halted" if failed else "idle",
                      state="正在开书" if running else "没有开成" if failed else "", jobs=len(jobs))
    if name.startswith(bookshelf.OUTSIDE):
        desk.shelf.book(name)  # 登记的位置换成了别的书，照样报
    with book_app.reading(folder) as store:
        meta = store.get_book_meta()
        title = commission.book_title(store)  # 和书架上一个叫法：定过名的用中文书名
        web = book_app._web_facts(store)
        versions = web["published"]
        run = book_app.run_facts(store)
        kind, state = _kind(store, run, running, versions, jobs)
        in_flight = book_app._unsettled(store).get("in_flight", 0)
        halted = book_app.halted(run["run_state"], store, ran)
    return _entry(name, book_id=meta["book_id"], title=f"《{title}》" + ("" if title == name else f"（{name}）"), state=state,
                  kind=kind, in_flight=in_flight, version=web["current"] or "", jobs=len(jobs), halted=halted,
                  by_user=kind == "halted" and (meta["stop_reason"] or "").startswith((*_BY_USER, book_app._STOP_AFTER)))


def _kind(store: Any, run: dict[str, Any], running: bool, versions: list[str], jobs: list[dict[str, Any]]) -> tuple[str, str]:
    """这本书现在算哪一种、给读者看哪句话。先看便宜的；要知道译文落定没有、缺项认没认过，才整本现算。"""
    words = book_app._state_words(run)
    if run["working"] or running:
        return "working", words
    if (asked := unanswered.prompts(store.conn)) and not (run["stop_reason"] or "").startswith(_BY_USER):
        return "your_turn", f"有 {len(asked)} 件未收到有效响应，等你逐件决定"
    if run["run_state"] != "running":
        return "halted", words
    if run["your_turn"]:
        return "your_turn", "等你决定"
    # 还在读页的几段，没有缺项要认，也谈不上办完
    status = None if run["stage"] else book_app.book_status(store, None, book_app.DEFAULT_CONFIG)
    if status and status["confirm"]:
        return "your_turn", "等你决定"
    last = next((j for j in reversed(jobs) if j["action"] != "停止"), None)
    if last and last["code"] not in (0, None):
        if last["code"] in (book_app.UNCONFIRMED, book_app.YOUR_TURN):
            return "your_turn", "等你决定"
        return "halted", "停下出错了"
    if (status and versions and status["stage"] == _DONE and not status["stuck"]
            and book_app._request_state(store)[0] != e_store.REQUEST_PREPARED):  # 没有改书单子断在半路，也没有发布到一半的
        return "done", _DONE
    return "idle", words
