"""改书：交付以后查错、改定、牵连、旧版。命令行和工作台都从这里进，两头用同一份业务。

- USAGE：动作 → 写法；add_arguments 给这个动作添参数；ACTIONS：动作 → 办它的函数（app, args），交回退出码。
- DO、LOOK：工作台的动作和要看的东西 → 函数（desk, 书文件夹或空, 网页交来的请求），交回能写成 JSON 的内容。

改字、拆并这些很快，工作台直接办；要请模型的、要出网页的，工作台替读者敲命令，关了工作台也照样办完。
"""

from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import book_app as b
from . import commission as cm
from . import d_draft as d
from . import e_publish, e_state, edition, money_guard, pricing, quote, r_desk, r_edit, r_make, r_review, r_ripple, r_state, search
from .dispatch import BookDispatcher
from .find import find_text
from .connector import ConnectorRegistry
from .models import NOTE_MARKER_RE
from .r_state import LEFT_ALONE, REWRITTEN, TAKEN

_AFTER = "[--确认 <码>] [--先不出]"
USAGE: dict[str, str] = {
    "看段": "看段 <书文件夹> [<段号> | --页 <原书第几页>]",
    "改译文": f"改译文 <书文件夹> <段号> --版 <版> (--字 <整段新译文> | --换 <旧字>=<新字> [--第几处 <n>] | --用第几版 <n>) {_AFTER}",
    "改原文": f"改原文 <书文件夹> <段号> --版 <版> --字 <整段原文> {_AFTER}",
    "改注": f"改注 <书文件夹> <AI 注的号，或者 导读> --版 <版> (--字 <新的注> | --删 | --挂在 <译文里的几个字>) {_AFTER}",
    "改挂": f"改挂 <书文件夹> <原注的段号> [--从 <段号>] --到 <段号> --版 <段号>=<版> … [--原文后 <几个字>] [--译文后 <几个字>] {_AFTER}",
    "归属": f"归属 <书文件夹> <段号> --版 <版> --归到 <段号> … {_AFTER}",
    "拆": f"拆 <书文件夹> <段号> --版 <版> --原文从 <几个字> [--译文从 <几个字>] {_AFTER}",
    "并": f"并 <书文件夹> <段号> <后一段的段号> --版 <段号>=<版> <段号>=<版> [--字 <并好的整段译文>] {_AFTER}",
    "调序": f"调序 <书文件夹> <段号> --版 <版> --排在 <段号，或者 最前> {_AFTER}",
    "插": f"插 <书文件夹> --排在 <段号，或者 最前> [--版 <那一段的版>] --页 <印在原书第几页> --字 <原文> [--译文 <译文>] "
          f"[--身份 正文|标题|原注|表] [--注号 <书上印的>] {_AFTER}",
    "删": f"删 <书文件夹> <段号> --版 <版> {_AFTER}",
    "批改": f"批改 <书文件夹> <一份 JSON，几条改动写在一起> {_AFTER}",
    "撤销": "撤销 <书文件夹> [--第几个 <动作号>] [--先不出]",
    "重做": "重做 <书文件夹> [--第几个 <动作号>] [--先不出]",
    "攒批": "攒批 <书文件夹> [--开 | --关 | --更新]",
    "查错": "查错 <书文件夹> <段号> --版 <版> --问 <哪里不对> [--指 <那几个字>] [--上限 <累计>] [--金额 <累计最多花多少，或者 不用>] [--码 <码>]",
    "牵连": "牵连 <书文件夹> [--段 <段号> …] [--上限 <累计>] [--金额 <累计最多花多少，或者 不用>] [--码 <码>] | 牵连 <书文件夹> --不用动 <段号、AI 注的号、导读，或者 整体> …",
    "建议": "建议 <书文件夹>",
    "放弃": "放弃 <书文件夹> [<单子号，如 C0001>]",
    "处置": f"处置 <书文件夹> [--采纳 <建议号> …] [--不采纳 <建议号> …] [--另改 <建议号> --字 <改成什么>] {_AFTER}",
    "版本": "版本 <书文件夹>",
    "回退": "回退 <书文件夹> <版号> [--码 <码>]",
    "重制": "重制 <书文件夹> [<丢了的版号>] [--确认缺项 <码>]",
}
_EDITS = ("改译文", "改原文", "改注", "改挂", "归属", "拆", "并", "调序", "插", "删", "批改")


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("folder", type=b._folder)
    if action == "看段":
        parser.add_argument("id", nargs="?")
        parser.add_argument("--页", dest="page", type=b._whole)
    elif action in ("回退", "重制"):
        parser.add_argument("version", nargs="?" if action == "重制" else None)
    elif action == "放弃":
        parser.add_argument("case", nargs="?")
    elif action == "批改":
        parser.add_argument("file", type=b._folder)
    elif action in (*_EDITS, "查错") and action != "插":
        parser.add_argument("id")
    if action == "并":
        parser.add_argument("next")
        parser.add_argument("--接法", dest="join")
    if action in _EDITS and action != "批改" or action == "查错":
        parser.add_argument("--版", dest="seen", nargs="+", required=action != "插", default=[])
    if action in ("改译文", "改原文", "改注", "并", "处置", "插"):
        parser.add_argument("--字", dest="text", required=action == "插")
    if action == "插":
        parser.add_argument("--页", dest="page", type=b._whole, required=True)
        parser.add_argument("--译文", dest="words")
        parser.add_argument("--身份", dest="role", choices=("正文", "标题", "原注", "表"), default="正文")
        parser.add_argument("--注号", dest="note_no")
    if action == "改译文":
        parser.add_argument("--换", dest="swap", type=b._pair)
        parser.add_argument("--第几处", dest="at", type=b._whole)
        parser.add_argument("--用第几版", dest="old", type=b._whole)
    if action == "改注":
        parser.add_argument("--删", dest="drop", action="store_true")
        parser.add_argument("--挂在", dest="hang")
    if action in ("撤销", "重做"):
        parser.add_argument("--第几个", dest="number", type=b._whole)
        parser.add_argument("--先不出", dest="later", action="store_true")
    if action == "攒批":
        one = parser.add_mutually_exclusive_group()
        for flag, name in (("--开", "on"), ("--关", "off"), ("--更新", "make")):
            one.add_argument(flag, dest=name, action="store_true")
    if action == "改挂":
        for flag, name in (("--从", "origin"), ("--到", "to"), ("--原文后", "after_source"), ("--译文后", "after_words")):
            parser.add_argument(flag, dest=name, required=flag == "--到")
    if action == "归属":
        parser.add_argument("--归到", dest="belongs", nargs="*", required=True)
    if action == "拆":
        parser.add_argument("--原文从", dest="source_from", required=True)
        parser.add_argument("--译文从", dest="words_from")
    if action in ("调序", "插"):
        parser.add_argument("--排在", dest="after", required=True)
    if action == "查错":
        parser.add_argument("--问", dest="question", required=True)
        parser.add_argument("--指", dest="quote", default="")
    if action == "牵连":
        parser.add_argument("--段", dest="ids", nargs="+")
        parser.add_argument("--不用动", dest="fine", nargs="+")
    if action in ("查错", "牵连"):
        parser.add_argument("--上限", dest="cap", type=b._amount)
        parser.add_argument("--金额", dest="money", type=money_guard.typed)
        parser.add_argument("--收件记录", dest="ledger", type=b._folder)
        parser.add_argument("--假模型慢回", dest="slow", type=b._seconds, default=0.0)
    if action in ("查错", "牵连", "回退"):
        parser.add_argument("--码", dest="token")
    if action == "处置":
        for flag, name in (("--采纳", "take"), ("--不采纳", "leave")):
            parser.add_argument(flag, dest=name, nargs="+", default=[])
        parser.add_argument("--另改", dest="rewrite")
    if action in (*_EDITS, "处置"):
        parser.add_argument("--确认", dest="confirm")
        parser.add_argument("--先不出", dest="later", action="store_true")
    if action == "重制":
        parser.add_argument("--确认缺项", dest="confirm")


# --- 把各种停法换成人话 ---


@contextmanager
def _plainly(again: str = "") -> Iterator[None]:
    """again 是要读者点头时，后面接上码就能照抄的那条命令。"""
    try:
        yield
    except r_edit.NeedsYes as exc:
        raise b.Halt(b.UNCONFIRMED, "\n".join(["先等一下，还没有写：", *(f"  - {w}" for w in exc.words), "看过以后就这样改，请敲：", f"{again} --确认 {exc.token}"])) from exc
    except (r_edit.Outdated, r_review.Guarded, cm.StaleConfirmation, e_publish.WebPending) as exc:
        raise b.Halt(b.UNCONFIRMED, f"{exc}") from exc
    except (ValueError, r_make.NoBasis) as exc:
        raise b.Halt(b.REFUSED, f"{b._plain(exc)}什么都没有动。") from exc


def _again(args: argparse.Namespace, *parts: Any) -> str:
    """把这次敲的原样写出来。"""
    return b._command(args.action, args.folder, *(p for p in parts if p is not None))


def _produce(app: Any, store: Any, folder: Path, confirm: str | None = None) -> None:
    """改完接着出一版。断在这里的，书已经改好，重制只补网页。"""
    if store.get_book_meta()["run_state"] != "running" and not b.may_make_while_halted(store):
        raise b.Halt(b.HALTED, "书改好了；还有发出去没收清的件，先不出网页。收清了再重制：\n" + b._command("继续", folder) + waiting_words(store))
    try:
        with _plainly():
            made = r_make.make(store, confirm=confirm, fault_hook=app.seams.fault_hook)
    except e_publish.NeedsConfirmation as exc:
        raise b.Halt(b.UNCONFIRMED, "书改好了，网页还没有出。" + b._asking(exc, b._command("重制", folder, "--确认缺项", exc.token))) from exc
    app.say("网页已经是最新的，没有另出。" if made is None else (f"出了新的一版 {made.web_version}，旧版还在。" if made.made_now
            else f"改来改去又和 {made.web_version} 一样了，就用原来那一版，没有另出。") + f"双击打开：\n{made.index_path}")


def _tell(app: Any, store: Any, done: r_edit.Done | None) -> None:
    if done is None:
        app.say("和现在的一样，没有动。")
        return
    app.say("\n".join([f"改好了（第 {done.number} 个动作，没有花钱）：", *(f"  - {x}" for x in done.said + done.hints)]))
    if items := r_ripple.find(store).items:
        near, regrouped = sum(i.near for i in items), sum(i.regrouped and not i.near for i in items)
        far = len(items) - near - regrouped
        app.say(f"可能要跟着看一眼的有 {near} 段" + (f"，另有 {far} 段隔得远些" if far else "") + (f"，{regrouped} 段只是分组变了" if regrouped else "")
                + f"。不看也行，提示会一直在。要看是哪几段请敲：\n{b._command('牵连', Path(store.book_dir))}")


# --- 直接改 ---


def _items(args: argparse.Namespace) -> list[dict[str, Any]]:
    """一条命令写的改成一条改动。--版 可以写成 段号=版，几段都要看版的时候用。"""
    if args.action == "批改":
        try:
            items = json.loads(args.file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"这份 JSON 读不出来：{args.file}") from exc
        return items if isinstance(items, list) else [items]
    if args.action == "插":
        return [{"do": "插", "after": "" if args.after == "最前" else args.after, "seen": args.seen[0] if args.seen else None, "role": args.role,
                 "page": args.page, "text": args.text, "words": args.words, "note_no": args.note_no}]
    seen = dict(x.split("=", 1) if "=" in x else (args.id, x) for x in args.seen)
    item: dict[str, Any] = {"do": args.action, "id": args.id, "seen": seen.get(args.id)}
    if args.action in ("改译文", "改原文"):
        swap, old = getattr(args, "swap", None), getattr(args, "old", None)
        if sum(x is not None for x in (args.text, swap, old)) != 1:
            raise ValueError("要写明改成什么：--字 写整段" + ("，--换 只换几个字，或者 --用第几版 照旧稿" if args.action == "改译文" else ""))
        if args.text is not None:
            return [{**item, "text": args.text}]
        if old is not None:
            return [{**item, "do": "用旧稿", "no": old}]
        return [{**item, "do": "换字", "old": args.swap[0], "new": args.swap[1], "at": args.at}]
    if args.action == "改注":
        if (args.text is not None) + args.drop + (args.hang is not None) != 1:
            raise ValueError("要写 --字 改成什么、--删，或者 --挂在 哪几个字后面")
        if args.hang is not None:
            return [{**item, "do": "挂注", "quote": args.hang}]
        if args.id == "导读":
            return [{"do": "改导读", "seen": seen.get(args.id), "text": args.text or ""}]
        return [{**item, "do": "删注"} if args.drop else {**item, "text": args.text}]
    if args.action == "改挂":
        return [{**item, "from": args.origin, "seen_from": seen.get(args.origin), "to": args.to, "seen_to": seen.get(args.to),
                 "after_source": args.after_source, "after_words": args.after_words}]
    if args.action == "归属":
        return [{**item, "do": "改归属", "belongs_to": args.belongs}]
    if args.action == "拆":
        return [{**item, "source_from": args.source_from, "words_from": args.words_from}]
    if args.action == "并":
        return [{**item, "next": args.next, "seen_next": seen.get(args.next), "join": args.join, "text": args.text}]
    if args.action == "删":
        return [item]
    return [{**item, "after": "" if args.after == "最前" else args.after}]


def _typed(args: argparse.Namespace) -> list[Any]:
    """这次敲的参数，提示确认时原样带上。"""
    flags = {"seen": "--版", "text": "--字", "at": "--第几处", "origin": "--从", "to": "--到", "after_source": "--原文后", "after_words": "--译文后",
             "belongs": "--归到", "source_from": "--原文从", "words_from": "--译文从", "after": "--排在", "join": "--接法", "take": "--采纳",
             "leave": "--不采纳", "rewrite": "--另改", "page": "--页", "words": "--译文", "role": "--身份", "note_no": "--注号", "old": "--用第几版",
             "hang": "--挂在"}
    given = vars(args)
    out: list[Any] = [given[k] for k in ("id", "next", "file") if given.get(k)]
    for name, flag in flags.items():
        if given.get(name) not in (None, []):
            out += [flag, *(given[name] if isinstance(given[name], list) else [given[name]])]
    if given.get("swap"):
        out += ["--换", "=".join(given["swap"])]
    return out + [f for f, name in (("--删", "drop"), ("--先不出", "later")) if given.get(name)]


def _then_make(app: Any, store: Any, folder: Path, later: bool) -> None:
    """改完接着更新阅读版；读者说先不出、攒批开着的，只说清还差几处。"""
    if later or r_desk.batching(store):
        app.say(f"{behind_words(store)}。要更新请敲：\n{b._command('攒批', folder, '--更新')}")
    else:
        _produce(app, store, folder)


def edit(app: Any, args: argparse.Namespace) -> int:
    with b._writing(args.folder) as store:
        with _plainly(_again(args, *_typed(args))):
            done = r_edit.edit(store, _items(args), confirm=args.confirm)
        app.hook("revised")
        _tell(app, store, done)
        _then_make(app, store, args.folder, args.later)
    return b.OK


def step(app: Any, args: argparse.Namespace) -> int:
    """撤销、重做：不写第几个的，就是现在轮到的那一个。书锁在手里，不会看走眼。"""
    redo = args.action == r_state.REDO
    with b._writing(args.folder) as store:
        with _plainly():
            row = r_state.line_of(r_state.read(store).actions)[redo]
            done = r_make.undo(store, args.number or (row[-1] if row else 0), redo=redo)
        app.hook("revised")
        _tell(app, store, done)
        _then_make(app, store, args.folder, args.later)
    return b.OK


def batch(app: Any, args: argparse.Namespace) -> int:
    """攒批的开关和更新；什么都不带的，只说攒着哪几处。"""
    if args.make:
        with b._writing(args.folder) as store:
            _produce(app, store, args.folder)
        return b.OK
    with b.reading(args.folder) as store, _plainly():
        if args.on or args.off:
            r_desk.set_batching(store, args.on)
        rows = r_state.behind(store)
        app.say("\n".join(["攒批开着：改完先不更新阅读版。" if r_desk.batching(store) else "攒批没有开：每改一次就更新阅读版。",
                           f"{behind_words(store)}。", *(f"  - {x['what']}" for x in rows)]))
    return b.OK


def behind_words(store: Any) -> str:
    rows = r_state.behind(store)
    return f"已存 {len(rows)} 处，阅读版还未更新" if rows else "阅读版是最新的" if r_state.published(store) else "还没有阅读版"


def rename(app: Any, store: Any, folder: Path, *, title: str | None, author: str | None, names: list[tuple[str, str, str | None]],
           titles: dict[str, str]) -> int:
    """交付以后的“改名”。命令里没有写看的是哪一版，书锁在手里，就照现在这一版。"""
    with _plainly():
        done = r_edit.edit(store, rename_items(store, title, author, names, titles))
    _tell(app, store, done)
    _produce(app, store, folder)
    return b.OK


def rename_items(store: Any, title: str | None, author: str | None, names: Any, titles: dict[str, str]) -> list[dict[str, Any]]:
    """titles 是 段号 → 新题名。段首兼着题名的那种只改译名表里那一条，整段译文不动，用着旧译法的地方进牵连。"""
    now = edition.current(store)
    table, stamps = r_state.stamp_of(store, now.edits, "name_table"), r_state.stamps(now)
    partly = r_edit.part_titles(store, now.snapshot["segments"]) if titles else {}
    return [*({"do": do, "seen": table, "text": text} for do, text in (("改书名", title), ("改作者", author)) if text),
            *({"do": "改译名", "seen": table, "source": s, "scope": scope, "text": t} for s, t, scope in names),
            *({"do": "改译名", "seen": table, "source": partly[sid], "scope": e_state.HEADING, "text": text} if sid in partly else
              {"do": "改译文", "id": sid, "seen": stamps.get(sid), "text": text} for sid, text in titles.items())]


# --- 要花钱的 ---


def paid(app: Any, args: argparse.Namespace) -> int:
    """查错、牵连：不带码的只报单子；带码的照那一张发，断了再敲同一条接着办。"""
    if args.action == "牵连" and args.fine:
        return _fine(app, args)
    ask = {"kind": "牵连", "ids": args.ids} if args.action == "牵连" else {
        "kind": "查错", "id": args.id, "seen": args.seen[0], "question": args.question, "quote": args.quote}
    typed = [args.id, "--版", args.seen[0], "--问", args.question, *(["--指", args.quote] if args.quote else [])] if args.action == "查错" \
        else (["--段", *args.ids] if args.ids else [])
    typed += ["--收件记录", args.ledger] if args.ledger else []
    if args.token is None:
        with b.reading(args.folder) as store, _plainly():
            if args.action == "牵连":
                app.say("\n".join(_ripple_words(store, r_ripple.find(store))))
                if not any(i.near for i in r_ripple.find(store).items) and not args.ids:
                    return b.OK
            _need_connector(store)
            offer = r_review.offer(store, ask, cap_micros=b._micros(args.cap, pricing.money(store)), money=args.money)
        if offer["why_not"]:
            app.say("\n".join([*_offer_words(offer), *b._cannot_words(offer["why_not"])]))
            return b.OK
        app.say("\n".join([*_offer_words(offer), "照这一张办，请敲：",
                           _again(args, *typed, "--上限", pricing.money_of(offer["price"]).number(offer["cap_micros"]), *money_guard.argv(args.money), "--码", offer["token"])]))
        return b.OK
    with b._writing(args.folder) as store:
        go_on = _again(args, *typed, *(["--上限", args.cap] if args.cap else []), *money_guard.argv(args.money), "--码", args.token)
        app.check_running(store, b._command("继续", args.folder))
        with _plainly():
            _need_connector(store)
            case = r_review.accept(store, ask, args.token, cap_micros=b._micros(args.cap, pricing.money(store)), money=args.money)
        app.hook("accepted")
        catalog, ledger = app.outside(store, args)
        connector = app.connect(store, catalog, ledger, args.slow)
        try:
            dispatcher = app.dispatcher(store, connector)
            try:
                while not r_review.send(store, dispatcher, case):
                    app.wait(store, go_on)
            finally:
                dispatcher.close()
        finally:
            b._close(connector)
        app.say("\n".join(_advice_words(store, case)))
    return b.OK


def _need_connector(store: Any) -> None:
    if cm.current(store) is None:
        raise ValueError("这本是一路办到底的快捷样书，没有备查错和牵连的回件。你可以自己动手改，不花钱")


def _fine(app: Any, args: argparse.Namespace) -> int:
    with b._writing(args.folder) as store:
        stamps = r_review.stamps_of(store, edition.current(store), args.fine)
        with _plainly():
            done = r_edit.edit(store, [{"do": "不用动", "id": x, "seen": stamps.get(x)} for x in args.fine])
        _tell(app, store, done)
    return b.OK


def _ripple_words(store: Any, found: r_ripple.Ripple) -> list[str]:
    if not found.items and not found.hints and not found.unknown:
        return ["没有找到受牵连的地方。意思上隔得很远的关联找不全，这里不保证。"]
    out = []
    for column, head in (("要看", "可能要跟着动的："), ("远", "同一张单里见过旧原文、隔得远些的（默认不送，要看用 --段 点名）："),
                         ("分组", "只是分组变了，字没有变的（默认不送，要看用 --段 点名）：")):
        rows = [i for i in found.items if ("要看" if i.near else "分组" if i.regrouped else "远") == column]
        out += [head, *(f"  {i.segment_id}：{'；'.join(i.why)}" for i in rows)] if rows else []
    if found.unknown:
        out.append(f"查不到当时照着什么译的，说不清受不受影响：{'、'.join(found.unknown)}")
    return out + [f"提示：{x}" for x in found.hints]


def _offer_words(offer: dict[str, Any]) -> list[str]:
    est, words = offer["estimate"], pricing.money_of(offer["price"]).words
    return [f"{offer['kind']}这一张（{offer['case']}）：", *(f"  {x}" for x in offer["scope"]),
            *([f"{r['label']}：交给 {r['model']}，发到 {r['host']}（{r['service']}）" for r in offer["routes"]]
              or [f"连接：{offer['connector']}　型号：{offer['model']}"]),
            f"会送出去：{'；'.join(offer['sends'])}",
            f"一次发送最多占 {offer['single']['words']}；整张预计约 {words(est['预计'])}，最多 {words(est['最高'])}；已经花掉和占着 {words(offer['spent'])}，累计上限 {words(offer['cap_micros'])}",
            *([f"采纳以后可能牵连：{'、'.join(x['id'] + ('（你改定过）' if x['locked'] else '') for x in offer['impact'])}。{offer['may_miss']}"]
              if offer["impact"] else []),
            f"计价：{offer['price']['说明']}", "只交建议，不会替你改；点了头才发。"]


def _advice_words(store: Any, case: str | None = None) -> list[str]:
    out = []
    for c in r_review.cases(store):
        if case in (None, c["case"]):
            words = pricing.money(store).words
            out.append(f"{c['case']}（{c['kind']}{'，问的是：' + c['asked']['question'] if c['kind'] == r_review.LOOK else ''}）：{c['state']}"
                       + (f"，有 {c['failed']} 件没有办成" if c["failed"] and c["state"] == "交回了" else "") + f"；花了 {words(c['spent_micros'])}")
            if c["why"]:
                out.append(f"  为什么：{c['why']}。" + ("可以再问一次，会另开一张单子、另报价" if c["again"] else ""))
            for a in (a for a in r_review.advice(store) if a["case"] == c["case"]):
                out.append(f"  {a['id']} {a['action']} {a['target']}〔{a['state']}〕{'　你改定过的' if a['protected'] else ''}：{a['reason']}")
                if a["before"] != a["after"]:
                    out += [f"    现在：{a['before']}", f"    建议：{a['after'] or '（删去）'}"]
    return out or ["还没有问过。"]


def advice(app: Any, args: argparse.Namespace) -> int:
    with b.reading(args.folder) as store:
        app.say("\n".join(_advice_words(store)))
    return b.OK


def waiting_words(store: Any) -> str:
    """有查错、牵连的单子卡着没收清时，告诉读者还有一条出路。"""
    stuck = r_review.stuck(store) if r_state.published(store) else []
    return "".join(f"\n{c} 这张单子还没有收清。不想再问的可以放弃它，没发出去的不花钱，请敲：\n{b._command('放弃', Path(store.book_dir), c)}" for c in stuck)


def _give_up(store: Any, case: str | None) -> str:
    """放弃一张单子，交回说给读者的话。不给号的，就是卡着的那一张。"""
    if case is None:
        stuck = r_review.stuck(store)
        if not stuck:
            raise ValueError("现在没有卡着的查错或者牵连单子")
        case = stuck[-1]
    dispatcher = BookDispatcher(store, ConnectorRegistry())  # 只作废，不发也不问，用不着连接
    try:
        row = r_review.give_up(store, dispatcher, case)
    finally:
        dispatcher.close()
    words = pricing.money(store).words(row["spent_micros"])
    return f"{case} 放弃了，不会再发。" + (
        f"这张单子已经发过，记着 {words}；没有回音的照最高的记，以后回件到了照实更正。" if row["spent_micros"] else "这张单子没有花钱。") + (
        "先前交回来的建议都还在。" if any(a["case"] == case for a in r_review.advice(store)) else "")


def give_up(app: Any, args: argparse.Namespace) -> int:
    with b._writing(args.folder) as store, _plainly():
        app.say(_give_up(store, args.case))
    return b.OK


def decide(app: Any, args: argparse.Namespace) -> int:
    if args.rewrite and args.text is None:
        raise b.Halt(b.REFUSED, "另改要用 --字 写明改成什么。什么都没有动。")
    picks = [*({"id": x, "choice": TAKEN} for x in args.take), *({"id": x, "choice": LEFT_ALONE} for x in args.leave),
             *([{"id": args.rewrite, "choice": REWRITTEN, "text": args.text}] if args.rewrite else [])]
    with b._writing(args.folder) as store:
        with _plainly(_again(args, *_typed(args))):
            done = r_review.decide(store, picks, confirm=args.confirm)
        app.hook("revised")
        app.say(f"记下了（第 {done.number} 个动作）。" + ("" if not done.said else "\n" + "\n".join(f"  - {x}" for x in done.said)))
        if r_state.waiting(store):
            _then_make(app, store, args.folder, args.later)
    return b.OK


# --- 各版 ---


def versions(app: Any, args: argparse.Namespace) -> int:
    with b.reading(args.folder) as store:
        lines = []
        for v in r_make.history(store):
            note = ""
            if not v["exists"]:
                if v["can_restore"]:
                    note = "（目录已丢失，可按原依据另号恢复）"
                else:
                    note = f"（目录已丢失，依据不完整，无法恢复：{v['basis_error']}）"
                if v["restored_as"]:
                    note += f"，已另号恢复为 {'、'.join(v['restored_as'])}"
            elif v["restored_from"]:
                note = f"（照 {v['restored_from']} 原依据另号恢复）"
            lines.append(f"{v['version']}{note}" + (f"，退回到 {v['back_to']}" if v["back_to"] else ""))
            lines += [f"  {x}" for x in v["changes"]]
        if r_state.waiting(store):
            lines.append("后来又改过，还没有出网页，敲重制")
    app.say("\n".join(lines or ["还没有出过网页。"]))
    return b.OK


def go_back(app: Any, args: argparse.Namespace) -> int:
    if args.token is None:
        with b.reading(args.folder) as store, _plainly():
            app.say("\n".join([*_back_words(offer := r_make.back_offer(store, args.version)), "看过以后要退回去，请敲：",
                               _again(args, args.version, "--码", offer["token"])]))
        return b.OK
    with b._writing(args.folder) as store:
        with _plainly():
            done = r_make.go_back(store, args.version, args.token)
        app.hook("revised")
        app.say("\n".join([*done.said, *done.hints, "后来的各版、花过的钱都还在。"]))
        _produce(app, store, args.folder)
    return b.OK


def _back_words(offer: dict[str, Any]) -> list[str]:
    def pair(row: dict[str, Any]) -> list[str]:
        lines = [f"  {row['id']}：" + ("后来才有的，退掉" if row["after"] is None else "换回来的旧段" if row["before"] is None else "")]
        if row["before"] and row["after"]:
            for key, name in (("source", "原文"), ("words", "译文")):
                if row["before"][key] != row["after"][key]:
                    lines += [f"    {name}现在：{row['before'][key]}", f"    {name}退回：{row['after'][key]}"]
        return lines

    return [f"整本退回到 {offer['to']}，会变这些：", *(x for row in offer["changes"] for x in pair(row)), *(f"  {x}" for x in offer["others"]),
            *(["其中你改定过的：", *(f"  {p['id']}（{'、'.join(p['what'])}）" for p in offer["protected"])] if offer["protected"] else [])]


def remake(app: Any, args: argparse.Namespace) -> int:
    with b._writing(args.folder) as store:
        if args.version is None:
            with _plainly():
                r_state.check_open(store)
            web = b._web_facts(store)
            if web["behind"] or web["unfinished"] or web["entry_exists"]:
                _produce(app, store, args.folder, args.confirm)
                return b.OK
            args.version = web["current"]  # 没有要出的新版，只是现在这一版的文件不见了：照它自己的依据恢复
        with _plainly():
            made = r_make.restore(store, args.version, fault_hook=app.seams.fault_hook)
    if made is None:
        app.say(f"{args.version} 的文件夹还在，核过没有变，不用恢复。")
    else:
        app.say(f"已按 {args.version} 的原依据另号恢复为 {made.web_version}（制作号 {made.production_id}），和原版一个字节也不差。双击打开：\n{made.index_path}")
    return b.OK


# --- 看一段的全貌 ---


def segment_view(store: Any, sid: str, now: edition.Edition | None = None) -> dict[str, Any]:
    """一段的全部：原页、原文、译文、注、历次版本、是不是读者改定的、还没处置的建议和牵连。"""
    now = now or edition.current(store)
    at = {s["segment_id"]: i for i, s in enumerate(now.snapshot["segments"])}
    if sid not in at:
        raise ValueError(f"书里现在没有 {sid!r} 这一段")
    segments = now.snapshot["segments"]
    seg, state = segments[at[sid]], now.states[sid]
    numbers = {p["page_id"]: p["source_page_no"] for p in now.snapshot["pages"]}
    notes = {s["segment_id"]: s["note_no"] for s in segments}
    history = [r for r in store.list_artifact_versions(sid, artifact_kind="translation")]
    words = next((r.content["translation"] for r in history if r.version_id == state.translation_version_id), "")
    names = r_edit.labels([seg["text"], words], notes)
    actions = {x["after"]: a for a in now.edits.actions for x in a["changes"] if x["kind"] == "translation"}

    def how(r: Any) -> str:
        if r.version_id in actions:
            return f"第 {actions[r.version_id]['number']} 个动作：{actions[r.version_id]['what']}"
        return "译局译的" if r.source_order_id else "译局复看后改的，或者定名时定的"

    ripple = next((i for i in r_ripple.find(store, now).items if i.segment_id == sid), None)
    return {
        "id": sid, "role": seg["role"], "note_no": seg["note_no"], "pages": [numbers[p] for p in seg["pages"]], "belongs_to": seg["belongs_to"],
        "seen": r_state.stamps(now)[sid], "state": state.state, "reasons": list(state.reasons),
        "source": r_edit.to_reader(seg["text"], names), "words": r_edit.to_reader(words, names),
        "protected": {k: now.protected.get(f"{k}:{sid}") or "你改定的" for k in _his(now, sid)},
        "original_notes": [{"id": n, "note_no": notes[n]} for n in dict.fromkeys(NOTE_MARKER_RE.findall(seg["text"] + words)) if n in notes],
        "cited_by": [s["segment_id"] for s in segments if f"[[注:{sid}]]" in s["text"]],
        "ai_notes": [{"id": nid, "quote": n["quote"], "text": n["text"], "by": n["by"], "seen": r_state.stamp_of(store, now.edits, "ai_note", nid)}
                     for nid, n in sorted(d.adopted(store, "ai_note").items()) if n["segment_id"] == sid and n["state"] == r_state.NOTE_IN_USE],
        "versions": [{"no": r.version_no, "how": how(r), "words": r_edit.to_reader(r.content["translation"], r_edit.labels(
            [seg["text"], r.content["translation"]], notes)), "now": r.version_id == state.translation_version_id} for r in history],
        "advice": [a for a in r_review.advice(store, now) if a["target"] == sid and a["state"] == r_review.WAITING],
        "ripple": ripple.why if ripple else [], "prev": segments[at[sid] - 1]["segment_id"] if at[sid] else None,
        "next": segments[at[sid] + 1]["segment_id"] if at[sid] + 1 < len(segments) else None}


def _his(now: edition.Edition, sid: str) -> list[str]:
    """这一段现在的译文、原文，哪几样是读者写下的。和网页上“读者改定”那句认的是同一份；整版退回到模型稿的不算。"""
    return now.snapshot.get("by_reader", {}).get(sid, [])


def _rows(store: Any, now: edition.Edition, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """几段各一行。只取这几段的译文，全书多长都一样快。"""
    numbers = {p["page_id"]: p["source_page_no"] for p in now.snapshot["pages"]}
    texts = store.get_artifacts_by_version_ids(v for s in segments if (v := now.states[s["segment_id"]].translation_version_id))
    stamps, notes = r_state.stamps(now), {s["segment_id"]: s["note_no"] for s in now.snapshot["segments"]}
    rows = []
    for s in segments:
        sid, version = s["segment_id"], now.states[s["segment_id"]].translation_version_id
        pair = [s["text"], texts[version].content["translation"] if version else ""]
        names = r_edit.labels(pair, notes)
        rows.append({"id": sid, "role": s["role"], "pages": [numbers[p] for p in s["pages"]], "state": now.states[sid].state, "seen": stamps[sid],
                     "source": r_edit.to_reader(pair[0], names), "words": r_edit.to_reader(pair[1], names),
                     "protected": bool(_his(now, sid))})
    return rows


def _on_page(now: edition.Edition, *pages: int) -> list[dict[str, Any]]:
    ids = {p["page_id"] for p in now.snapshot["pages"] if p["source_page_no"] in pages}
    return [s for s in now.snapshot["segments"] if ids & set(s["pages"])]


def book_view(store: Any, page: int | None = None) -> dict[str, Any]:
    """全书各段一行一条，给读者挑要改哪一段；page 只要原书第几页的。"""
    now = edition.current(store)
    return {**_names_view(store, now), "segments": _rows(store, now, now.snapshot["segments"] if page is None else _on_page(now, page))}


def _names_view(store: Any, now: edition.Edition) -> dict[str, Any]:
    """书名、译名、导读，和改它们时要带回的版。"""
    table, guide = quote.table(store), store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
    return {"title": now.title, "author": table["author"]["text"] if table else "", "names": table["names"] if table else [],
            "names_seen": r_state.stamp_of(store, now.edits, "name_table"), "behind": r_state.waiting(store),
            "guide": None if guide is None else {"paragraphs": guide.content["paragraphs"], "seen": r_state.stamp_of(store, now.edits, "guide_text")}}


def show(app: Any, args: argparse.Namespace) -> int:
    with b.reading(args.folder) as store, _plainly():
        r_state.check_open(store)
        if args.id is None:
            view = book_view(store, args.page)
            app.say("\n".join([f"《{view['title']}》", *(f"{r['id']}〔{r['role']}，第 {'、'.join(map(str, r['pages']))} 页，版 {r['seen']}〕"
                                                        f"{'　你改定的' if r['protected'] else ''}\n  {_short(r['words'] or r['source'])}" for r in view["segments"])]))
            return b.OK
        v = segment_view(store, args.id)
    app.say("\n".join([
        f"{v['id']}〔{v['role']}{' ' + v['note_no'] if v['note_no'] else ''}，原书第 {'、'.join(map(str, v['pages']))} 页，{v['state']}〕　版：{v['seen']}",
        f"原文：{v['source']}", f"译文：{v['words'] or '（没有）'}", *(f"{k}是{w}" for k, w in v["protected"].items()),
        *(f"原注 {n['note_no'] or '（没有印号）'}：{n['id']}" for n in v["original_notes"]),
        *(f"AI 注 {n['id']}（版 {n['seen']}）：{n['text']}" for n in v["ai_notes"]),
        "历次译文：", *(f"  第 {x['no']} 版{'（现在用的）' if x['now'] else ''}，{x['how']}：{_short(x['words'])}" for x in v["versions"]),
        *(f"还没处置的建议 {a['id']}：{a['reason']}" for a in v["advice"]), *(f"牵连：{x}" for x in v["ripple"])]))
    return b.OK


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:60] + "……"


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {
    **dict.fromkeys(_EDITS, edit), "撤销": step, "重做": step, "攒批": batch, "看段": show, "查错": paid, "牵连": paid, "建议": advice, "放弃": give_up, "处置": decide, "版本": versions,
    "回退": go_back, "重制": remake}


# --- 工作台 ---


def _guarded(work: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """读者还要再看一眼的几种，交回写明哪几处的内容，网页好标出来；别的错照说。"""
    from .workbench import Refused

    try:
        return work(None)
    except r_edit.NeedsYes as exc:
        return {"done": None, "asks": exc.words, "confirm": exc.token}
    except r_edit.Outdated as exc:
        return {"done": None, "outdated": exc.items, "said": str(exc)}
    except r_review.Guarded as exc:
        return {"done": None, "guarded": exc.items, "said": str(exc)}
    except (ValueError, r_make.NoBasis, cm.StaleConfirmation, e_publish.WebPending, e_state.NotSettled) as exc:
        raise Refused(b._plain(exc)) from exc


def _book(folder: Path | None) -> Path:
    from .workbench import Refused

    if folder is None:
        raise Refused("要先说是哪一本书。")
    return folder


def _do(desk: Any, folder: Path | None, ask: dict[str, Any], work: Callable[[Any], r_edit.Done | None]) -> dict[str, Any]:
    """拿着书锁改完；读者说接着出的，另起命令去出网页。"""
    from .workbench import Refused

    folder = _book(folder)

    def go(_: Any) -> dict[str, Any]:
        with b._writing(folder) as store:
            done = work(store)
            if done is not None and ask.get("draft") is not None:
                r_desk.drop(store, ask["draft"])
            saved, ripple = len(r_state.behind(store)), sum(i.near for i in r_ripple.find(store).items)
            now = bool(ask["make"]) if isinstance(ask.get("make"), bool) else not r_desk.batching(store)
        behind = bool(saved)
        started = behind and now
        try:
            if started:
                desk._start(ask["book"], "重制", [str(folder)])
        except Refused:  # 别的命令正在收尾；书已经改好，页面上标着待重制
            started = False
        return {"done": None if done is None else {"number": done.number, "said": done.said, "hints": done.hints}, "same": done is None,
                "behind": behind, "saved": saved, "ripple": ripple, "making": started}

    return _guarded(go)


def do_revise(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    return _do(desk, folder, ask, lambda store: r_edit.edit(store, ask.get("items"), confirm=ask.get("confirm")))


def do_decide(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    return _do(desk, folder, ask, lambda store: r_review.decide(store, ask.get("picks"), confirm=ask.get("confirm")))


def do_back(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    return _do(desk, folder, ask, lambda store: r_make.go_back(store, ask.get("version"), ask.get("token")))


def do_undo(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    return _do(desk, folder, ask, lambda store: r_make.undo(store, ask.get("number"), redo=ask.get("redo") is True))


def do_batch(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """开关攒批；make 是“更新阅读版”，关掉时有攒着的也一起更新。"""
    folder, on = _book(folder), ask.get("on")

    def go(_: Any) -> dict[str, Any]:
        if on not in (True, False, None):
            raise ValueError("攒批开还是关写得不对")
        with b.reading(folder) as store:
            if on is not None:
                r_desk.set_batching(store, on)
            batching, saved = r_desk.batching(store), len(r_state.behind(store))
            words = behind_words(store)
        making = saved > 0 and ask.get("make") is True
        if making:
            desk._start(ask["book"], "重制", [str(folder)])
        return {"batch": batching, "saved": saved, "making": making, "words": words}

    return _guarded(go)


def do_draft(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """存、丢一份草稿。只写这台电脑上的小账，不拿书锁：书正在办也存得下。"""
    def go(_: Any) -> dict[str, Any]:
        with b.reading(_book(folder)) as store:
            if ask.get("drop") is True:
                said = "草稿丢掉了。" if r_desk.drop(store, ask.get("draft")) else "这份草稿早就不在了。"
            else:
                r_desk.keep(store, ask.get("do"), ask.get("id"), ask.get("text"), ask.get("seen"))
                said = "存成草稿了，只在这台电脑上；书和正在办的都没有动。"
            return {"drafts": _drafts_view(store, edition.current(store)), "said": said}

    return _guarded(go)


def do_give_up(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    folder = _book(folder)

    def go(_: Any) -> dict[str, Any]:
        with b._writing(folder) as store:
            return {"said": _give_up(store, ask.get("case"))}

    return _guarded(go)


def do_remake(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    from .workbench import _code

    folder, version = _book(folder), ask.get("version")
    if version is not None:
        with b.reading(folder) as store:
            _guarded(lambda _: r_make._record(store, version))
    return desk._start(ask["book"], "重制", [str(folder), *([version] if version else []), *_code(ask)])


def do_ask(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """点了头，另起命令去发。ask 里的 look 和看单子时一样，cap、token 照单子上的。"""
    from .workbench import Refused, _missing_ledger, _slow, _text, _EXTERNAL_LEDGER

    folder, look, token = _book(folder), ask.get("look"), ask.get("token")
    if not isinstance(look, dict) or not isinstance(token, str) or len(token) != 12 or not token.isalnum():
        raise Refused("确认码不对。")
    with b.reading(folder) as store:
        if _missing_ledger(store, desk._ledger(ask["book"], store)):
            raise Refused(_EXTERNAL_LEDGER)
        if _guarded(lambda _: r_review.offer(store, look, cap_micros=_cap(store, ask), money=ask.get("money"))).get("token") != token:
            raise Refused("书、范围、型号或者账在你看单子以后变过。请看过新的一张再确认。")
    argv = [str(folder), f"--码={token}", *([f"--上限={cap}"] if (cap := _text(ask, "cap")) else []), *money_guard.argv(ask.get("money")), *_slow(ask), *desk._ledger_argv(ask["book"])]
    if look["kind"] == r_review.LOOK:
        argv = [argv[0], look["id"], f"--版={look['seen']}", f"--问={look['question']}", f"--指={look.get('quote') or ''}", *argv[1:]]
    elif look.get("ids") is not None:
        argv += ["--段", *look["ids"]]
    return desk._start(ask["book"], look["kind"], argv)


def _cap(store: Any, ask: dict[str, Any]) -> int | None:
    from .workbench import Refused, _text

    try:
        return pricing.money(store).micros(b._amount(cap)) if (cap := _text(ask, "cap")) else None
    except argparse.ArgumentTypeError as exc:
        raise Refused("上限写得不对。") from exc


def _look(work: Callable[[Any, dict[str, Any]], dict[str, Any]]) -> Callable[[Any, Any, dict[str, Any]], dict[str, Any]]:
    def look(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        with b.reading(_book(folder)) as store:
            def go(_: Any) -> dict[str, Any]:
                r_state.check_open(store)
                return work(store, ask)

            return _guarded(go)

    return look


def _offer_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    _need_connector(store)
    made, money = r_review.offer(store, ask.get("look") or {}, cap_micros=_cap(store, ask), money=ask.get("money")), pricing.money(store)
    shown = {k: made[k] for k in ("token", "money", "can_sign", "why_not", "case", "kind", "connector", "model", "scope", "estimate", "spent", "most", "cap_micros", "routes", "single", "sends", "impact", "may_miss")}
    if routes := made["routes"]:  # 页面上写“连接…型号…”的那一句，照派单说清发到哪一处、哪道工序用哪个
        shown.update(connector="、".join(dict.fromkeys(f"{r['service']}（{r['host']}）" for r in routes)),
                     model="；".join(f"{r['label']}用 {r['model']}" for r in routes))
    return {**shown,
            "per": money.per, "currency": money.unit, "real": money.real, "price_note": made["price"]["说明"], "words": _offer_words(made)}


def _ripple_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """text、seen 是这一处现在的字和看的是哪一版；home 是 AI 注落在哪一段，点了好过去改。
    near 为假的默认不送：regrouped 为真是只有分组变了、字没有变，为假是隔得远些。"""
    now = edition.current(store)
    found = r_ripple.find(store, now)
    touched = {i.segment_id for i in found.items}
    rows = {r["id"]: r for r in _rows(store, now, [s for s in now.snapshot["segments"] if s["segment_id"] in touched])}
    notes = d.adopted(store, "ai_note")
    stamps = r_review.stamps_of(store, now, [i.segment_id for i in found.items])

    def text(sid: str) -> str:
        if sid == r_state.GUIDE:
            return " ".join(d.adopted(store, "guide_text")[d.BOOK_ID]["paragraphs"])
        return notes[sid]["text"] if sid in notes else rows[sid]["words"] or rows[sid]["source"]

    def locked(sid: str) -> bool:
        sides = [f"{r_state.GUIDE}:{d.BOOK_ID}"] if sid == r_state.GUIDE else [f"{r_state.NOTE}:{sid}"] if sid in notes else [
            f"{r_state.WORDS}:{sid}", f"{r_state.SOURCE}:{sid}"]
        return any(x in now.protected for x in sides)

    return {"may_miss": r_ripple.MAY_MISS, "items": [{"id": i.segment_id, "kind": i.kind, "near": i.near, "regrouped": i.regrouped and not i.near, "why": i.why,
                       "locked": locked(i.segment_id),
                       "names": i.names, "seen": stamps[i.segment_id],
                       "text": text(i.segment_id), "home": notes[i.segment_id]["segment_id"] if i.segment_id in notes else None} for i in found.items],
            "unknown": found.unknown, "hints": found.hints}


BATCH = 40  # 找出来的段一次给几段


def _segments_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """挑一段：一次只给一页的，或者找出来的一批，大书也一样快。

    page 是原书第几页，不给就是头一个有字的页；写了 words（文里有这几个字）或 only（没办成、改定过）的，在全书里找，从 start 起给一批。
    """
    now, words, only = edition.current(store), ask.get("words") or "", ask.get("only") or ""
    page, start = ask.get("page"), ask.get("start") or 0
    if not isinstance(words, str) or len(words) > 200 or only not in ("", "没办成", "改定过") \
            or any(type(x) is not int or x < 0 for x in (start, page or 0)):
        raise ValueError("要看哪几段写得不对")
    numbers = {p["page_id"]: p["source_page_no"] for p in now.snapshot["pages"]}
    pages = sorted({numbers[p] for s in now.snapshot["segments"] for p in s["pages"]})
    if not words and not only:
        page = page or (pages[0] if pages else 0)
        return {"page": page, "pages": pages, "segments": _rows(store, now, found := _on_page(now, page)), "total": len(found), "next": None}
    found = [s for s in now.snapshot["segments"] if (
        only != "没办成" or now.states[s["segment_id"]].state in ("没译成", "没校完")) and (
        only != "改定过" or _his(now, s["segment_id"]))]
    if words:
        texts = store.get_artifacts_by_version_ids(v for s in found if (v := now.states[s["segment_id"]].translation_version_id))
        found = [s for s in found if find_text(s["text"], words) or (
            (v := now.states[s["segment_id"]].translation_version_id) and find_text(texts[v].content["translation"], words))]
    return {"page": None, "pages": pages, "segments": _rows(store, now, found[start:start + BATCH]), "total": len(found),
            "next": start + BATCH if len(found) > start + BATCH else None}


def _segment_page(store: Any, sid: Any) -> dict[str, Any]:
    """一段的全貌，连同改它时用得上的：前后一页里的各段、后面同一种身份的那一段；是图的，现在怎样放。"""
    now = edition.current(store)
    view, segments = segment_view(store, sid, now), now.snapshot["segments"]
    at = next(i for i, s in enumerate(segments) if s["segment_id"] == sid)
    near = _on_page(now, *(n + k for n in view["pages"] for k in (-1, 0, 1)))
    beside = [s for s in segments if s["segment_id"] in (view["prev"], *view["cited_by"]) and s not in near]
    twin = next((s for s in segments[at + 1:] if s["role"] == view["role"]), None) if view["role"] != "图" else None
    return {**view, "nearby": [r for r in _rows(store, now, near + beside) if r["id"] != sid], "twin": None if twin is None else _rows(store, now, [twin])[0],
            "figure_mode": e_publish.figure_modes(store, now.snapshot).get(sid)}


def _figures_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """书里的图各怎样放。modes（段号 → 整页、裁图）是想改成的；改了要先看缺项的，confirm 交回照那样出要带的码，missing 是哪几处。"""
    now, wanted = edition.current(store), ask.get("modes") or {}
    modes = e_publish.figure_modes(store, now.snapshot)
    if not isinstance(wanted, dict) or set(wanted) - set(modes) or set(wanted.values()) - set(e_publish.FIGURE_MODES):
        raise ValueError("要改哪张图、怎样放，写得不对")
    rows = _rows(store, now, [s for s in now.snapshot["segments"] if s["segment_id"] in modes])
    asking = cm.still_to_ask(store, now.missing)
    return {"figures": [{"id": r["id"], "pages": r["pages"], "words": r["words"] or r["source"], "mode": modes[r["id"]]} for r in rows],
            "confirm": e_publish.confirm_token(store, now.snapshot, now.states, now.missing, {**modes, **wanted}) if asking else None,
            "missing": [f"{name}：{'；'.join(e_publish._missing_words(got))}" for name, got in now.missing.items() if got] if asking else []}


def _drafts_view(store: Any, now: edition.Edition) -> list[dict[str, Any]]:
    """各份草稿，照存的先后；fresh 是写它的时候看的那一版到现在变过没有。"""
    rows = r_desk.drafts(store)
    seen = r_review.stamps_of(store, now, [x["id"] for x in rows])
    return [{**x, "fresh": seen.get(x["id"]) == x["seen"], "words": f"{x['do']} {x['id']}"} for x in rows]


def _pending_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """阅读版落后几处、能撤销哪一个、存着几份草稿、现在准不准改。"""
    now, rows = edition.current(store), r_state.behind(store)
    live, off = r_state.line_of(now.edits.actions)

    def step_(row: list[int]) -> dict[str, Any] | None:
        if not row:
            return None
        action = now.edits.actions[row[-1] - 1]
        return {"number": row[-1], "what": action["what"], "places": r_state.places(action)}

    return {"batch": r_desk.batching(store), "saved": len(rows), "places": rows, "reading": b._web_facts(store)["current"],
            "undo": step_(live), "redo": step_(off), "drafts": _drafts_view(store, now), "loose_notes": r_state.loose_notes(store, now),
            "gate": r_edit.gate(store), "words": behind_words(store)}


def _waiting_view(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """页签上的两个数：几条建议没处置，几处可能受牵连。"""
    now = edition.current(store)
    return {"advice": sum(a["state"] == r_review.WAITING for a in r_review.advice(store, now)), "ripple": sum(i.near for i in r_ripple.find(store, now).items)}


DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "revise": do_revise, "revise_decide": do_decide, "revise_back": do_back, "revise_remake": do_remake, "revise_ask": do_ask,
    "revise_give_up": do_give_up, "revise_undo": do_undo, "revise_batch": do_batch, "revise_draft": do_draft}
LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "revise_book": _look(_segments_view),
    "revise_names": _look(lambda store, ask: _names_view(store, edition.current(store))),
    "revise_segment": _look(lambda store, ask: _segment_page(store, ask.get("id"))),
    "revise_figures": _look(_figures_view),
    "revise_waiting": _look(_waiting_view),
    "revise_pending": _look(_pending_view),
    "revise_preview": _look(lambda store, ask: r_edit.preview(store, ask.get("items"))),
    "revise_offer": _look(_offer_view),
    "revise_ripple": _look(_ripple_view),
    "revise_advice": _look(lambda store, ask: {"cases": r_review.cases(store), "advice": r_review.advice(store)}),
    "revise_uses": _look(lambda store, ask: {"uses": r_ripple.uses(store, edition.current(store), str(ask.get("old") or "\0"), str(ask.get("new") or ""))}),
    "revise_versions": _look(lambda store, ask: {"versions": r_make.history(store), "behind": r_state.waiting(store)}),
    "revise_back": _look(lambda store, ask: r_make.back_offer(store, ask.get("version"))),
}
