"""书库：书架登记、本书检索、旧案摘记。命令行和工作台都从这里进，两头用同一份业务。

- USAGE：动作 → 写法；add_arguments 给这个动作添参数；ACTIONS：动作 → 办它的函数（app, args），交回退出码。
- DO、LOOK：工作台的动作和要看的东西 → 函数（desk, 书文件夹或空, 网页交来的请求），交回能写成 JSON 的内容。

业务在 search（检索）、bookshelf（书架、历书）、casebook（旧案）；这里只接参数、开书、把话说给读者听。
点名一本书的请求一律要带书号 book_id；网页不交路径，选文件夹由本机弹窗口（pick）。
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import book_app, bookshelf, casebook, e_store, search, workbench
from . import commission as cm
from . import d_draft as d
from .find import check_words
from .pick import PickerBusy, pick
from .storage import BookStore, StorageError

_FLAGS = {"problem": "问题", "practice": "做法", "lesson": "教训", "conditions": "适用"}

USAGE: dict[str, str] = {
    "找": f"找 <书文件夹> <要找的字> [--版 <v0001>] [--类 <{'|'.join(search.KINDS)}> …] [--条数 <几条>] [--接着 <码>]",
    "书架": "书架 [--书架 <文件夹> [--新建]] [--添加 <书文件夹>] [--移除 <列表里的叫法>] [--定位 <列表里的叫法> <书文件夹>]",
    "书情": "书情 <书文件夹>",
    "到处找": "到处找 <要找的字> [--书架 <文件夹>]",
    "旧案": "旧案 [--书架 <文件夹>] [--找 <字>]",
    "摘记": "摘记 <书文件夹> --依据 <找到的那一条写的依据> --原话 <摘一句> --问题 <…> --做法 <…> --教训 <…> --适用 <…> [--版 <v0001>] [--书架 <文件夹>]",
    "更正旧案": "更正旧案 <案号> --缘由 <…> [--问题 <…>] [--做法 <…>] [--教训 <…>] [--适用 <…>] [--重核 <来源的书文件夹> [--原话 <…>]] [--书架 <文件夹>]",
    "撤案": "撤案 <案号> --缘由 <…> [--书架 <文件夹>]",
    "准用旧案": "准用旧案 <书文件夹> [<案号> …] [--都不准] [--书架 <文件夹>]",
}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    folder, words = book_app._folder, str
    if action in ("找", "书情", "摘记", "准用旧案"):
        parser.add_argument("folder", type=folder)
    if action in ("找", "到处找"):
        parser.add_argument("words", type=words)
    if action in ("更正旧案", "撤案"):
        parser.add_argument("case_id")
        parser.add_argument("--缘由", dest="reason", required=True)
    if action not in ("找", "书情"):
        parser.add_argument("--书架", dest="shelf", type=folder)
    if action in ("找", "摘记"):
        parser.add_argument("--版", dest="version")
    if action == "找":
        parser.add_argument("--类", dest="kinds", nargs="+", choices=search.KINDS)
        parser.add_argument("--条数", dest="limit", type=book_app._whole, default=20)
        parser.add_argument("--接着", dest="after")
    if action == "书架":
        parser.add_argument("--新建", dest="make", action="store_true")
        one = parser.add_mutually_exclusive_group()
        one.add_argument("--添加", dest="add", type=folder)
        one.add_argument("--移除", dest="remove")
        one.add_argument("--定位", dest="move", nargs=2)
    if action == "旧案":
        parser.add_argument("--找", dest="words")
    if action == "摘记":
        parser.add_argument("--依据", dest="object", type=_object, required=True)
        parser.add_argument("--原话", dest="quote", required=True)
    if action == "更正旧案":
        parser.add_argument("--重核", dest="folder", type=folder)
        parser.add_argument("--原话", dest="quote")
    if action in ("摘记", "更正旧案"):
        for key, flag in _FLAGS.items():
            parser.add_argument(f"--{flag}", dest=key, required=action == "摘记")
    if action == "准用旧案":
        parser.add_argument("cases", nargs="*")
        parser.add_argument("--都不准", dest="none", action="store_true")


def _object(text: str) -> dict[str, str]:
    """检索结果里“依据”那一串：种类:对象号，细目跟在第二个冒号后面。"""
    kind, first, rest = text.partition(":")
    object_id, _, part = rest.partition(":")
    if not first or not object_id:
        raise argparse.ArgumentTypeError("依据的写法不对")
    return {"kind": kind, "id": object_id, "part": part}


# --- 共用 ---

_SAID = (ValueError, PickerBusy)  # 业务里专门说给读者听的


@contextmanager
def _told(code: type[Exception] | None = None) -> Iterator[None]:
    """业务里说给读者的话，换成命令行或工作台各自的说法。"""
    try:
        yield
    except _SAID as exc:
        words = book_app._plain(exc)
        raise (workbench.Refused(words) if code is workbench.Refused else book_app.Halt(book_app.REFUSED, words)) from exc


@contextmanager
def _marking(folder: Path) -> Iterator[BookStore]:
    """往书里记一笔读者的决定。不抢书锁：正在办的书也要收得回准许，一个事务写完，发出前那一核就看得见。"""
    book_app._need_book(folder)
    store = book_app._open(folder, holding_lock=False)
    try:
        yield store
    finally:
        store.close(do_checkpoint=False)


def everywhere(register: bookshelf.Register, library: Path, words: str, *, limit: int = 5) -> dict[str, Any]:
    """在登记的每一本和图书馆里找。只给读者在本机看，不进任何派工单。没查成的写明，不当成没有。"""
    words = check_words(words)
    books, missed = [], []
    for row in register.rows():
        if row["book"] is None:
            missed.append({"name": row["name"], "title": row["title"], "why": row["problem"]})
            continue
        try:
            with book_app.reading(Path(row["place"])) as store:
                got = search.search(store, words, limit=limit)
        except (book_app.Halt, StorageError, sqlite3.Error, OSError, ValueError, KeyError, d.DraftCheckError) as exc:
            missed.append({"name": row["name"], "title": row["title"], "why": f"这本书没有查成：{book_app._plain(exc)}"})
            continue
        if got["total"]:
            books.append({**{k: row[k] for k in ("name", "book_id", "title", "place", "same_book")},
                          **{k: got[k] for k in ("total", "counts", "hits", "next", "notes")}})
    return {"words": words, "books": books, "not_searched": missed, "cases": _cases(register, library, words)}


def _cases(register: bookshelf.Register, library: Path, words: str | None = None) -> list[dict[str, Any]]:
    return casebook.look(library, words, copies=register.copies, reading=book_app.reading)


def _grant(register: bookshelf.Register, library: Path, folder: Path, ids: list[str]) -> dict[str, Any]:
    known = _cases(register, library) if ids else []
    with _marking(folder) as store:
        changed = casebook.grant(store, library, ids, known)
        return {"changed": changed, **_case_state(store)}


def _case_state(store: BookStore) -> dict[str, Any]:
    """这本书准了哪几案、通书真带过哪几案，和现在还用不用得上。"""
    given = casebook.granted(store)
    sent = store.conn.execute("SELECT 1 FROM send_attempts a JOIN work_orders o USING (order_id) "
                              "WHERE o.process_name = 'overview' LIMIT 1").fetchone() is not None
    notes = ["翻译案例只在通书那一步给模型参考。"]
    if cm.current(store) is None:
        notes = ["这本书是一路办到底的，没有通书这一步，准了也用不上。"]
    elif sent:
        notes = ["这本书的通书已经办过，现在再准也用不上了；已经带出去过的收不回。"]
    if outside := casebook.goes_outside(store.get_book_meta()["selected_connector_name"]):
        notes = [f"{casebook.OUTSIDE_WORDS}。"]
    return {"granted": [r["case_id"] for r in given["cases"]] if given else [], "outside": outside, "notes": notes,
            "used": list(d.adopted(store, "case_use").values())}


def _library(shelf: Path | None, *, make: bool = False) -> tuple[bookshelf.Register, Path]:
    """命令行要用的书架。点了名却打不开的明说，不当成空架，也不在写错的地方建一个；要新建得读者写 --新建。"""
    try:
        if make and not shelf.exists():
            workbench._make(shelf)
        if shelf is not None and (shut := bookshelf.why_shut(shelf)):
            new = "" if shelf.exists() else f"\n没有另建。确实要在这里新建书架，请敲：\n{book_app._command('书架 --书架', shelf, '--新建')}"
            raise workbench.Refused(f"书架打不开：{shut}\n{shelf}{new}")
        found = workbench.Shelf(shelf or workbench.default_shelf())
    except workbench.Refused as exc:
        raise book_app.Halt(book_app.REFUSED, str(exc)) from exc
    return found.register, found.library


# --- 命令行 ---


def _hit_words(hit: dict[str, Any]) -> list[str]:
    where = hit["place"] + (f"；网页 {hit['web_version']} 的 #{hit['anchor']}" if hit["anchor"] else "")
    label = hit["kind"] + (f"·{hit['side']}" if hit["side"] and hit["side"] != hit["kind"] else "")
    line = " ".join(f"{hit['before']}【{hit['hit']}】{hit['after']}".split())
    return [f"  {label}（{where}）：{line}", f"    依据 {':'.join(x for x in hit['object'].values() if x)}"]


def _say_find(app: Any, args: argparse.Namespace) -> int:
    with book_app.reading(args.folder) as store, _told():
        got = search.search(store, args.words, version=args.version, kinds=args.kinds, limit=args.limit, after=args.after)
    counts = "，".join(f"{k} {n}" for k, n in got["counts"].items() if n)
    lines = [f"“{args.words}”共 {got['total']} 处" + (f"（{counts}）。" if counts else "。"), *got["notes"]]
    lines += [x for hit in got["hits"] for x in _hit_words(hit)]
    if got["next"]:
        lines.append(f"后面还有。接着看请在同一条命令后面加：--接着 {got['next']}")
    app.say("\n".join(lines))
    return book_app.OK


def _row_words(row: dict[str, Any]) -> list[str]:
    head, book = f"{row['name']}　《{row['title'] or '？'}》", row["book"]
    lines = [head + (f"　{book['author']}" if book and book["author"] else ""), f"  位置：{row['place']}"]
    if book:
        lines.append(f"  {book['stage']}，{book['state']}；委托 {book['commissions']} 次，花了 {book['spent']:g}（上限 {book['cap']:g}，{book['unit']}）；"
                     f"网页：{'、'.join(book['webs']) or '还没有'}")
    else:
        lines.append(f"  {row['problem']}")
    return lines + [f"  {x}" for x in row["notes"]]


def _say_shelf(app: Any, args: argparse.Namespace) -> int:
    if args.make and args.shelf is None:
        raise book_app.Halt(book_app.REFUSED, f"要写明在哪里新建。写法是：\n{USAGE['书架']}")
    register, _ = _library(args.shelf, make=args.make)

    def id_of(name: str) -> str:
        return next((r["book_id"] for r in register.rows() if r["name"] == name), "")

    with _told():
        if args.add:
            app.say(f"列上了：{register.add(args.add)}")
        elif args.remove:
            register.remove(args.remove, id_of(args.remove))
            app.say("从列表里拿掉了，书和文件都没有动。")
        elif args.move:
            app.say(f"找到了：{register.relocate(args.move[0], id_of(args.move[0]), book_app._folder(args.move[1]))}")
        rows = register.rows()
    app.say("\n".join([f"书架在：{register.root}", *(x for row in rows for x in _row_words(row))] if rows else [f"书架上还没有书：{register.root}"]))
    return book_app.OK


def _say_history(app: Any, args: argparse.Namespace) -> int:
    with book_app.reading(args.folder) as store:
        got = bookshelf.history(store)
    lines = [f"《{got['title']}》　{got['author'] or '作者还没有认出来'}：{got['stage']}，{got['state']}", "", "历次委托："]
    lines += [f"  {g['when']}　{g['stage']}，{g['pages']} 页，型号 {g['model']}，上限 {g['cap']:g}" for g in got["granted"]] or ["  没有（一路办到底的）"]
    lines += [f"  {g['when']}　{g['words']}" for g in got["guards"]]
    lines += ["历次网页："]
    lines += [f"  {w['version']}　{w['made']}　{w['state']}　{w['entry'] if w['can_open'] else '打不开'}" for w in got["web_versions"]] or ["  还没有出"]
    lines += [f"停过 {len(got['stops'])} 次" + ("：" if got["stops"] else "。"), *(f"  {s['when']}　{s['why']}" for s in got["stops"])]
    lines += [f"花了 {got['spent']:g}（{got['unit']}）：" + ("，".join(f"{x['name']} {x['sent']} 次 {x['cost']:g}" for x in got["spent_on"]) or "还没有发过")]
    app.say("\n".join([*lines, "", got["profile"].strip()]))
    return book_app.OK


def _say_everywhere(app: Any, args: argparse.Namespace) -> int:
    register, library = _library(args.shelf)
    with _told():
        got = everywhere(register, library, args.words)
    lines = [f"“{args.words}”：{len(got['books'])} 本书里有，{len(got['cases'])} 条旧案提到。只在这台电脑上看，不会发出去。"]
    for book in got["books"]:
        lines += [f"《{book['title']}》（{book['name']}）共 {book['total']} 处" + ("，先列几处：" if book["next"] else "："),
                  *(x for hit in book["hits"] for x in _hit_words(hit))]
    lines += [x for case in got["cases"] for x in _case_words(case)]
    lines += [f"没有查到这本：{m['name']}《{m['title']}》，{m['why']}" for m in got["not_searched"]]
    app.say("\n".join(lines))
    return book_app.OK


def _case_words(case: dict[str, Any]) -> list[str]:
    if "source" not in case:
        return [f"{case['case_id']}（{case['why_not']}）"]
    lines = [f"{case['case_id']}（{case['status']}，第 {case['revision']} 版）" + ("" if case["usable"] else f"　不推荐：{case['why_not']}")]
    lines += [f"  {casebook.FIELDS[k]}：{' '.join(case[k].split())}" for k in casebook.FIELDS]
    now = case["source_title_now"]
    renamed = f"（现在叫《{now}》）" if now not in ("", case["source"]["title"]) else ""
    lines.append(f"  来源：《{case['source']['title']}》{renamed}{case['source']['web_version']}，{case['source']['place']}，“{case['quote']}”")
    return lines + ([f"  和 {'、'.join(case['same_source'])} 依据的是同一处，只算一个来源"] if case["same_source"] else [])


def _say_cases(app: Any, args: argparse.Namespace) -> int:
    register, library = _library(args.shelf)
    with _told():
        rows = _cases(register, library, args.words)
    app.say("\n".join([f"图书馆在：{library}", *(x for case in rows for x in _case_words(case))] if rows else [f"没有这样的旧案：{library}"]))
    return book_app.OK


def _say_add_case(app: Any, args: argparse.Namespace) -> int:
    _, library = _library(args.shelf)
    with book_app.reading(args.folder) as store, _told():
        case = casebook.add(library, store, obj=args.object, quote=args.quote, version=args.version, **{k: getattr(args, k) for k in _FLAGS})
    app.say(f"记下了 {case.case_id}：{library / (case.case_id + '.md')}\n别的书的模型看不到它；要给哪本书参考，请用“准用旧案”。")
    return book_app.OK


def _say_change_case(app: Any, args: argparse.Namespace) -> int:
    _, library = _library(args.shelf)
    with _told():
        if args.action == "撤案":
            case = casebook.withdraw(library, args.case_id, reason=args.reason)
        else:
            case = _correct(library, args.folder, args.case_id, args.reason, {k: getattr(args, k) for k in _FLAGS}, quote=args.quote)
    app.say(f"{case.case_id} 现在是“{case.status}”，第 {case.revision} 版；旧话留在更正史里。先前准带给别的书的，从下一次发送起不再带。")
    return book_app.OK


def _correct(library: Path, folder: Path | None, case_id: Any, reason: Any, told: dict[str, Any], **evidence: Any) -> casebook.Case:
    told = {k: v for k, v in told.items() if v is not None}
    if folder is None:
        return casebook.correct(library, case_id, reason=reason, **told)
    with book_app.reading(folder) as store:
        return casebook.correct(library, case_id, reason=reason, store=store, **evidence, **told)


def _say_grant(app: Any, args: argparse.Namespace) -> int:
    if bool(args.cases) == args.none:
        raise book_app.Halt(book_app.REFUSED, f"要么写明准哪几案，要么写 --都不准。写法是：\n{USAGE['准用旧案']}")
    register, library = _library(args.shelf)
    with _told():
        got = _grant(register, library, args.folder, args.cases)
    said = f"这本书的模型可以参考：{'、'.join(got['granted'])}。" if got["granted"] else "这本书的模型一条旧案也看不到。"
    app.say("\n".join([said, *got["notes"]]))
    return book_app.OK


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {
    "找": _say_find, "书架": _say_shelf, "书情": _say_history, "到处找": _say_everywhere, "旧案": _say_cases,
    "摘记": _say_add_case, "更正旧案": _say_change_case, "撤案": _say_change_case, "准用旧案": _say_grant,
}


# --- 工作台 ---

_Act = Callable[[Any, Any, dict[str, Any]], dict[str, Any]]


def _on_a_book(work: _Act) -> _Act:
    """点名一本书的：书和书号都要有。号对不对由 Desk 在交到这里以前核。"""
    def checked(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        if folder is None or not isinstance(ask.get("book_id"), str):
            raise workbench.Refused("要说清是哪一本书，请回书架重新打开。")
        return _plainly(work)(desk, folder, ask)
    return checked


def _plainly(work: _Act) -> _Act:
    def told(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        with _told(workbench.Refused):
            return work(desk, folder, ask)
    return told


def _look_search(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    kinds = ask.get("kinds")
    if kinds is not None and (not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds)):
        raise ValueError("要查哪几类写得不对")
    with book_app.reading(folder) as store:
        return search.search(store, ask.get("words"), version=ask.get("version"), kinds=kinds,
                             limit=ask.get("limit", 20), after=ask.get("after"))


def _look_history(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(folder) as store:
        return bookshelf.history(store)


def _look_case_use(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(folder) as store:
        return _case_state(store)


def _look_shelf(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    return {"shelf": str(desk.shelf.root), "library": str(desk.shelf.library), "rows": desk.shelf.register.rows()}


def _do_open(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """点开一本书：记下最近打开，交回这一本的头几样。"""
    desk.shelf.register.opened(ask["book"])
    with book_app.reading(folder) as store:
        return {"name": ask["book"], **bookshelf.brief(store)}


def _chosen(title: str, start: Path) -> Path | None:
    return pick("folder", title, start if start.is_dir() else None)


def _do_add(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    chosen = _chosen("选书自己的那个文件夹", desk.shelf.root)
    return {"name": None if chosen is None else desk.shelf.register.add(chosen)}


def _do_relocate(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    chosen = _chosen("这本书现在在哪个文件夹", desk.shelf.root)
    return {"name": None if chosen is None else desk.shelf.register.relocate(ask.get("row"), ask.get("book_id"), chosen)}


def _do_remove(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    desk.shelf.register.remove(ask.get("row"), ask.get("book_id"))
    return {"removed": ask["row"]}


def _do_web_open(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """打开这本书的某一版旧网页；anchor 给检索结果里的，就停在那一处。"""
    with book_app.reading(folder) as store:
        version, anchor = ask.get("version"), ask.get("anchor")
        search.web_record(store, version)
        entry = next(Path(w["entry"]) for w in bookshelf.history(store)["web_versions"] if w["version"] == version)
        if entry.is_file():
            e_store.fill_pages(store, version)
    if not entry.is_file():
        raise ValueError(f"网页 {version} 的文件夹不见了，打不开。")
    if anchor is not None and not (isinstance(anchor, str) and anchor[:2] == "s-" and anchor[2:].isdecimal()):
        raise ValueError("没有这一处")
    workbench.open_external(entry.as_uri() + (f"#{anchor}" if anchor else ""))
    return {"opened": str(entry)}


def _case_reply(case: casebook.Case, desk: Any) -> dict[str, Any]:
    return {"case_id": case.case_id, "status": case.status, "revision": case.revision, "file": str(desk.shelf.library / f"{case.case_id}.md")}


def _given(ask: dict[str, Any]) -> dict[str, Any]:
    return {k: ask[k] for k in casebook.FIELDS if ask.get(k) is not None}


def _do_case_add(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(folder) as store:
        return _case_reply(casebook.add(desk.shelf.library, store, obj=ask.get("object"), quote=ask.get("quote"),
                                        version=ask.get("version"), **_given(ask)), desk)


def _do_case_correct(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """带着来源那本书的，照它重新核一遍依据；只改说法的不用带书。"""
    if folder is not None and not isinstance(ask.get("book_id"), str):
        raise ValueError("要说清是哪一本书，请回书架重新打开")
    evidence = {"obj": ask.get("object"), "quote": ask.get("quote"), "version": ask.get("version")} if folder is not None else {}
    return _case_reply(_correct(desk.shelf.library, folder, ask.get("case_id"), ask.get("reason"), _given(ask), **evidence), desk)


def _do_case_withdraw(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    return _case_reply(casebook.withdraw(desk.shelf.library, ask.get("case_id"), reason=ask.get("reason")), desk)


def _do_case_grant(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    ids = ask.get("cases")
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise ValueError("准哪几案写得不对")
    return _grant(desk.shelf.register, desk.shelf.library, folder, ids)


DO: dict[str, _Act] = {
    "shelf_open": _on_a_book(_do_open), "shelf_add": _plainly(_do_add), "shelf_relocate": _plainly(_do_relocate),
    "shelf_remove": _plainly(_do_remove), "web_open": _on_a_book(_do_web_open),
    "case_add": _on_a_book(_do_case_add), "case_correct": _plainly(_do_case_correct), "case_withdraw": _plainly(_do_case_withdraw),
    "case_grant": _on_a_book(_do_case_grant),
}
LOOK: dict[str, _Act] = {
    "shelf": _plainly(_look_shelf), "search": _on_a_book(_look_search), "history": _on_a_book(_look_history),
    "find_everywhere": _plainly(lambda desk, folder, ask: everywhere(desk.shelf.register, desk.shelf.library, ask.get("words"))),
    "cases": _plainly(lambda desk, folder, ask: {"library": str(desk.shelf.library),
                                                 "cases": _cases(desk.shelf.register, desk.shelf.library, ask.get("words") or None)}),
    "case_use": _on_a_book(_look_case_use),
}
