"""连接：选哪条连接、哪个型号，本机钥匙的填、换、删。命令行和工作台都从这里进，两头用同一份业务。

- USAGE：动作 → 写法；add_arguments 给这个动作添参数；ACTIONS：动作 → 办它的函数（app, args），交回退出码。
- DO、LOOK：工作台的动作和要看的东西 → 函数（desk, 书文件夹或空, 网页交来的请求），交回能写成 JSON 的内容。

网页既不经手钥匙，也不经手本机路径：都由本机小窗问读者，工作台自己记在内存里，网页只拿到名字和一个号。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
import tempfile
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Iterable

from . import api_protocols, batches, book_app, connections, credentials, intake, intake_fault, model_list, money_guard, native_windows, place, pricing, tokens
from . import plan as plans
from .credentials import KeyProblem
from .intake_docs import ENCODING_NAMES
from .page_images import PdfRenderError, open_pdf_info

USAGE: dict[str, str] = {"连接": "连接 [--填钥匙 <连接号> | --换钥匙 <连接号> | --删钥匙 <连接号> | --更新资料 <文件> [--确认 <码>]]",
                         "认这里": "认这里 <书文件夹>"}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    if action == "认这里":
        parser.add_argument("folder", type=book_app._folder)
        return
    one = parser.add_mutually_exclusive_group()
    one.add_argument("--填钥匙", "--换钥匙", dest="fill")
    one.add_argument("--删钥匙", dest="remove")
    one.add_argument("--更新资料", dest="renew", type=Path)
    parser.add_argument("--确认", dest="token")
    one.add_argument(native_windows.CHILD_FLAG, dest="window", choices=("key", *native_windows.FILES))
    parser.add_argument("--给", dest="who", nargs=2)  # 小窗替哪条连接填：钥匙名、叫法


# --- 有哪些连接 ---

_FACTS = {"sees_images": "能不能看图", "context_tokens": "一次能装多少 Token", "max_output_tokens": "一次最多写多少 Token",
          "image_tokens": "每张图最多记几个 Token"}


def _need(cid: str) -> dict[str, Any]:
    found = next((c for c in connections.listed() if c["id"] == cid), None)
    if found is None:
        raise book_app.Halt(book_app.REFUSED, f"没有“{cid}”这条连接；现有的有：{'、'.join(c['id'] for c in connections.listed())}。")
    return found


def slot_of(c: dict[str, Any]) -> str:
    return credentials.slot(c["id"], c["base"])


CHECK, FILL, REFILL, CHOOSE = ({"do": "check_key", "words": "仅在本机检查", "note": "只在本机查找这条连接的 API 密钥，不联系服务商"},
                               {"do": "fill_key", "words": "在桌面窗口填写", "note": "默认仅本次使用，也可以在窗口里选择存到这台电脑"},
                               {"do": "fill_key", "words": "重新填写", "note": "填好也不会自动重发"},
                               {"do": "choose", "words": "改选连接", "note": "改选以后也不会自动重发"})


def _when(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def standing(c: dict[str, Any]) -> dict[str, Any]:
    """这条连接现在说得准到哪一步。只看记着的，不读凭据，也不问服务商。

    key_state：unchecked 没查过、none 没填、memory 仅内存、manager 已存、unreadable 本机读不出、refused 对方不认、no_model 对方说没有这个型号的权限。
    expired 只在 refused 时说得出是不是过期。ready 只表示本机有钥匙可用，不表示服务商认它；last_ok 是这把钥匙、这个地址上次办成的时间。
    """
    where, label = credentials.status(slot_of(c))
    told = credentials.answers(slot_of(c))
    out = {"key_state": where, "ready": where in ("memory", "manager"), "expired": False, "last_ok": None, "last_ok_model": None}
    if good := [(v["at"], k) for k, v in told.items() if v["verdict"] == "ok"]:
        out.update(last_ok=_when(max(good)[0]), last_ok_model=max(good)[1])
    since = f"；上次成功是 {out['last_ok']}，用的 {out['last_ok_model']}" if out["last_ok"] else "，尚未向服务商验证"
    words, steps = {
        "unchecked": ("尚未检查这条连接", [CHECK, FILL]),
        "none": ("没有填写 API 密钥", [FILL]),
        "memory": (f"本机已有 API 密钥，仅本次使用，关闭工作台后需要重新填写{since}", []),
        "manager": (f"本机已有 API 密钥{since}", []),
        "unreadable": (f"这台电脑上的 API 密钥读不到：{label}。是本机读不出来，不是对方拒绝", [REFILL, CHOOSE]),
    }[where]
    if told:
        model, last = max(told.items(), key=lambda x: x[1]["at"])
        if last["verdict"] in ("refused", "expired"):
            out.update(key_state="refused", ready=False, expired=last["verdict"] == "expired")
            why = "API 密钥已过期" if out["expired"] else "不接受这个 API 密钥：填错了，或者已经作废"
            words, steps = f"{c['label']}说{why}（{_when(last['at'])}，对方拒绝，不是这台电脑读不到）", [REFILL, CHOOSE]
        elif last["verdict"] == "no_access":  # 只是这个型号用不了，别的型号照样能试，所以 ready 不动
            out["key_state"] = "no_model"
            words, steps = f"{c['label']}说这个 API 密钥没有权限使用 {model}，或者没有这个模型（{_when(last['at'])}）", [CHOOSE, REFILL]
    return {**out, "key_status": words, "words": words, "next": steps}


def need_ready(refs: Iterable[str]) -> None:
    """签单、换服务以前：用到的每条连接都要确知本机有钥匙。没查过的不当成有。"""
    used = {connections.split_ref(ref)[0] for ref in refs if ref}
    for c in connections.listed():
        if c["id"] in used and not (now := standing(c))["ready"]:
            steps = "、".join(f"“{x['words']}”" for x in now["next"])
            raise _refused(f"{c['label']}：{now['words']}。请先在“模型服务”里点{steps}。没有发送。")


def rows() -> list[dict[str, Any]]:
    """现有的连接、型号和各自缺的说明、费率，和钥匙状态。只看状态不读 Windows 凭据管理器，也不含钥匙内容。"""
    out = []
    for c in connections.listed():
        told = credentials.answers(slot_of(c))
        out.append({**{k: c[k] for k in ("id", "label", "protocol", "base", "host", "official")}, **standing(c),
                    "models": [{"ref": (ref := f"{c['id']}/{m['name']}"), **m, "rates": (own := connections.rates(ref)), "price_gaps": price_gaps(m, own),
                                "last_ok": _when(told[m["name"]]["at"]) if told.get(m["name"], {}).get("verdict") == "ok" else None,
                                "refused": f"{c['label']}说这个 API 密钥没有权限使用它，或者没有这个模型" if told.get(m["name"], {}).get("verdict") == "no_access" else "",
                                "missing": [words for k, words in _FACTS.items() if m[k] is None and not (k == "image_tokens" and m["sees_images"] is False)]}
                               for m in c["models"]]})
    return out


def price_gaps(model: dict[str, Any], rates: dict[str, Any] | None) -> list[str]:
    """照这个型号的缓存方式，要算得出一件多少钱还缺哪几档价；对方自己缓存的、不知道会不会的，读写价也要。"""
    return [money_guard.PRICE_WORDS[k] for k in connections.price_gaps({"cache": model.get("cache"), "rates": rates}, False)]


def _words(row: dict[str, Any]) -> list[str]:
    lines = [f"{row['label']}，连接号 {row['id']}，发到 {row['host']}", f"  密钥：{row['key_status']}"]
    for m in row["models"]:
        seen = {True: "能看图", False: "不能看图，读不了原书页", None: "能不能看图不知道"}[m["sees_images"]]
        lines.append(f"  型号 {m['ref']}：{seen}" + (f"；还缺：{'、'.join(m['missing'])}" if m["missing"] else "") + f"（{m['basis']}）")
    return lines


def show(app: Any, args: argparse.Namespace) -> int:
    """`连接`：看有哪些连接；填、换、删钥匙。"""
    if args.window:
        if sys.stdout is None or sys.stdout.isatty():  # 结果里可能有钥匙，只许交给起它的工作台
            raise book_app.Halt(book_app.REFUSED, "这个写法只给工作台自己用。")
        sys.stdout.write(json.dumps(native_windows.child(args.window, *(args.who or ()))))
        sys.stdout.flush()
        return book_app.OK
    if args.renew:
        return _renew(app, args.renew, args.token)
    try:
        if args.remove:
            app.say("密钥已删除。" if credentials.delete(slot_of(_need(args.remove))) else "没有保存过密钥。")
        elif args.fill:
            c = _need(args.fill)
            app.say("请在打开的窗口里填写。从命令行填写的密钥只能存进 Windows 凭据管理器；只想本次使用的，请从工作台填写。")
            secret, _ = native_windows.ask_key(may_keep_in_memory=False, name=slot_of(c), label=c["label"])
            app.say("已保存。" if secret else "没有填写，没有改动。")
    except KeyProblem as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}。") from None
    app.say("\n".join(["样书的模拟连接：不需要密钥，不产生费用，只能办备好回件的样书", *(x for row in rows() for x in _words(row))]))
    return book_app.OK


def _plainly(value: Any) -> str:
    return "没有" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _update_text(path: Path) -> str:
    """读一份资料文件；读不了的抛 ValueError，话是给读者的。"""
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("资料文件太大了（超过 4 兆），没有读")
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise ValueError("资料文件读不出来，要是一份 UTF-8 的 JSON") from None


def _renew(app: Any, path: Path, token: str | None) -> int:
    """`连接 --更新资料`：先看一份本地资料文件会改什么，再照码收下。只改这台电脑的连接表，不联网，不碰书。"""
    try:
        given = _update_text(path)
    except ValueError as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}。") from None
    try:
        seen = connections.apply_update(given, token) if token else connections.preview_update(given)
    except connections.ConnectionProblem as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}。") from None
    lines = [f"  {r['ref']}　{r['field']}：{_plainly(r['was'])} → {_plainly(r['now'])}" for r in seen["rows"]]
    lines += [f"  {r['ref']}　{r['field']}：你填的是 {_plainly(r['was'])}，留着没改（文件里是 {_plainly(r['now'])}；要照文件的，在文件里写 mine 为 true）" for r in seen["kept"]]
    if token:
        app.say("\n".join(["资料已保存。" if seen["rows"] else "没有要改的。", *lines, "在办的书沿用签字时保存的资料；能力变少、限制变紧或者调了价的，下一件发出前会停下，请重新确认。"]))
        return book_app.OK
    app.say("\n".join([f"来源：{seen['source']}，{seen['checked']} 核，可信程度 {seen['trust']}。", *(lines or ["没有要改的，和现在一样。"]),
                       *([f"还没有改动。要保存，请再敲一遍，末尾加 --确认 {seen['token']}"] if seen["rows"] else [])]))
    return book_app.OK


def _agree(folder: Path) -> bool:
    """读者说了旧处不再办、就在这里接着办。只记地方，不发请求，也不解除停止。"""
    with book_app._writing(folder, taking_over=True) as store:
        return place.remember(store, agreed=True)


def agree_here(app: Any, args: argparse.Namespace) -> int:
    """`认这里`：书夹搬过、拷过、换了电脑以后，确认旧处不再办，就在这里接着花钱。"""
    app.say(("已记录，以后在这里办理。原位置如果还留有一份，请不要在那边继续，否则两处会各自计费。" if _agree(args.folder) else "已经在这里办理，不用再确认。")
            + f"接着办请敲：\n{book_app._command('继续', args.folder)}")
    return book_app.OK


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"连接": show, "认这里": agree_here}


# --- 工作台 ---


def _refused(words: str, status: HTTPStatus = HTTPStatus.CONFLICT) -> Exception:
    from .workbench import Refused

    return Refused(words, status)


def _open_window(desk: Any, kind: str, done: Callable[[dict[str, Any]], str], *extra: str) -> dict[str, Any]:
    if desk.window is not None and desk.window.facts()["open"]:
        raise _refused("已经打开了一个窗口，请先在那里填完或者关闭。看不到时，请查看任务栏。")
    desk.window = native_windows.Window(kind, done, (lambda k: native_windows.ask_child(k, *extra)) if extra else None)
    return {"window": desk.window.facts()}


def _one(ask: dict[str, Any], name: str = "connection") -> dict[str, Any]:
    found = next((c for c in connections.listed() if c["id"] == ask.get(name)), None)
    if found is None:
        raise _refused("没有这条连接，可能已经删除。", HTTPStatus.NOT_FOUND)
    return found


def fill_key(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """弹出填钥匙的小窗，马上返回；填没填好看 LOOK 的 connections。填和换是一回事。"""
    c = _one(ask)
    name = slot_of(c)

    def done(told: dict[str, Any]) -> str:
        if told.get("kept") in ("memory", "manager"):
            credentials.forget_answers(name)
        if told.get("kept") == "memory":
            credentials.hold(name, credentials.check(told.get("key"), name))
            return f"{c['label']}的 API 密钥已收下，只在工作台开着时使用，没有保存。"
        if told.get("kept") == "manager":
            credentials.hold(name, None)  # 刚存的那一把说了算
            credentials.note_saved(name)
            return f"{c['label']}的 API 密钥已存进 Windows 凭据管理器。"
        return "没有填写，没有改动。"

    return _open_window(desk, "key", done, "--给", name, c["label"])


def check_key(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """读者点中这一条连接：只在本机看它有没有钥匙，不看别的连接，不联网。"""
    c = _one(ask)
    if credentials.held(slot_of(c)) is None:
        credentials.look_here(slot_of(c))
    return {"connection": c["id"], **standing(c)}


def remove_key(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"removed": credentials.delete(slot_of(_one(ask)))}
    except KeyProblem as exc:
        raise _refused(f"{exc}。") from None


def _kept(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except ValueError as exc:  # ConnectionProblem 也是它
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None


def save_connection(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    return {"id": _kept(lambda: connections.save(ask.get("label"), ask.get("protocol"), ask.get("base"), ask.get("models"), ask.get("id") or None))}


def remove_connection(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """连接和它的钥匙一起删。在办的书认自己存着的说明，没有钥匙就停下，不会改发到别处。"""
    c = _one(ask, "id")
    if c["official"]:  # 官方的删不掉，只是改回预置的样子，钥匙不动
        _kept(lambda: connections.remove(c["id"]))
        return {"removed": False}
    try:
        credentials.delete(slot_of(c))
    except KeyProblem as exc:
        raise _refused(f"{exc}。连接没有删。") from None
    _kept(lambda: connections.remove(c["id"]))
    return {"removed": True}


def set_rates(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(ref := ask.get("ref"), str) or not isinstance(rates := ask.get("rates"), (dict, type(None))):
        raise _refused("费率写得不对。", HTTPStatus.BAD_REQUEST)
    _kept(lambda: connections.set_rates(ref, rates))
    return {"rates": connections.rates(ref)}


# --- 测试连接 ---

_AGAIN = {"do": "test_models", "words": "再测一次"}
_EDIT = {"do": "edit_model", "words": "核对型号名"}
_STEPS = {"ok": [], "missing": [_EDIT], "key": [{"do": "fill_key", "words": "重新填写密钥"}], "network": [_AGAIN], "busy": [_AGAIN],
          "unsupported": [_EDIT], "odd": [_AGAIN], "no_key": [{"do": "fill_key", "words": "在桌面窗口填写密钥"}]}


def test_models(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """读者点“测试连接”：只向这条连接的地址要型号清单，只带它自己的密钥。结论不写进书，也不动“上次发件对方认不认”。"""
    c = _one(ask)
    name = slot_of(c)
    try:
        if credentials.held(name) is None:
            credentials.look_here(name)
        secret = credentials.find(name)
    except KeyProblem as exc:
        secret, why = None, f"这台电脑上的密钥读不出来：{exc}。没有发送。"
    else:
        why = "这条连接还没有填密钥，没有发送。"
    if secret is None:
        got = {"state": "no_key", "words": why, "found": [], "absent": []}
    else:
        got = model_list.check(c, secret, [m["name"] for m in c["models"]])
    return {"connection": c["id"], **got, "at": time.strftime("%H:%M"), "next": _STEPS[got["state"]]}


# --- 更新资料 ---

_FIELD_WORDS = {"sees_images": "能不能看图", "context_tokens": "上下文", "max_output_tokens": "最多输出", "image_tokens": "每张图最多记",
                "thinking": "思考做法", "aliases": "回报别名", "images": "图像限制", "cache": "缓存", "batch": "批处理", "params": "可选参数",
                "rates": "费率", "connection": "新添连接，接收地址", "protocol_version": "协议版本", "model": "新添型号"}
_KEY_WORDS = {"can": "有没有", "max_items": "一批最多几条", "max_bytes": "一批最多字节", "wait_hours": "过期小时数", "with_cache": "能叠缓存",
              "max_batches": "同时最多几批", "queue_tokens": "排队 Token 额度", "queue_items": "排队条数额度", "keep_days": "留存天数",
              "mode": "方式", "min_tokens": "最短前缀", "marks": "断点数", "ttls": "期限", "formats": "格式", "max_count": "最多几张",
              "max_edge": "边长上限", "rule": "计量公式", "input": "输入价", "output": "输出价", "cache_read": "缓存读价",
              "cache_write": "缓存写价（五分钟）", "cache_write_1h": "缓存写价（一小时）", "currency": "币种", "conditions": "条件",
              "checked": "核对日期", "source": "来源", "effective": "起", "expires": "止", "tiers": "阶梯价", "above": "超过 Token"}


def _said(value: Any) -> str:
    if isinstance(value, dict):
        return "，".join(f"{_KEY_WORDS.get(k, k)} {_said(v)}" for k, v in value.items() if v is not None) or "未知"
    if isinstance(value, list):
        return "；".join(map(_said, value)) or "没有"
    return "未知" if value is None else "是" if value is True else "否" if value is False else str(value)


def pick_update(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """弹窗点选一份资料文件。这里只读进内存，改什么给读者看过、确认了才收。"""

    def done(told: dict[str, Any]) -> str:
        if not told.get("path"):
            return "没有选择，没有改动。"
        try:
            given = _update_text(Path(told["path"]))
            connections.preview_update(given)
        except ValueError as exc:
            desk.update = None
            return f"{exc}。没有改动。"
        desk.update = given
        return "资料文件已读取。请在“模型服务”页核对改动，再确认。"

    return _open_window(desk, "renew", done)


def _update_view(desk: Any) -> dict[str, Any] | None:
    if (given := getattr(desk, "update", None)) is None:
        return None
    try:
        seen = connections.preview_update(given)  # 照现在的连接表重算，确认码也是现在的
    except ValueError as exc:
        return {"problem": f"{exc}。"}
    rows = [f"{r['ref']}　{_FIELD_WORDS.get(r['field'], r['field'])}：{_said(r['was'])} → {_said(r['now'])}" for r in seen["rows"]]
    kept = [f"{r['ref']}　{_FIELD_WORDS.get(r['field'], r['field'])}：保留你填的 {_said(r['was'])}（文件里是 {_said(r['now'])}）" for r in seen["kept"]]
    return {**{k: seen[k] for k in ("source", "checked", "effective", "mine", "token")}, "rows": rows, "kept": kept}


def apply_update(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    if (given := getattr(desk, "update", None)) is None:
        raise _refused("没有等着确认的资料文件，请重新选。")
    done = _kept(lambda: connections.apply_update(given, ask.get("token")))
    desk.update = None
    return {"changed": len(done["rows"]), "kept": len(done["kept"])}


def drop_update(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    desk.update = None
    return {}


def pick_source(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """弹窗点选原书：一份，或者一组页图。当场排成能看图读的样子，网页只拿到一个号、名字、页数和几句说明。"""
    many = ask.get("many") is True

    def done(told: dict[str, Any]) -> str:
        paths = [Path(p) for p in (told.get("paths") if many else [told.get("path")]) or () if p]
        if not paths:
            return "没有选择，没有改动。"
        if many:
            order = intake.natural_order([p.name for p in paths])
            paths.sort(key=lambda p: order.index(p.name))
        return _take(desk, paths)

    return _open_window(desk, "images" if many else "source", done)


def _take(desk: Any, paths: list[Path], encoding: str = "", seal: list[str] | None = None) -> str:
    """把点选的排成能看图读的样子，记在工作台内存里；交回说给读者的一句话。

    TXT 两种编码都读得通、说不准的，先不排：路径和对照资料留在内存里，等读者选（choose_encoding）。encoding 是他选定的；
    seal 是他对照着选的那一份原件，读到的不是同一份就不算。
    """
    try:
        with tempfile.TemporaryDirectory(prefix="xinyiju-", ignore_cleanup_errors=True) as work:
            taken = intake.prepare(paths, Path(work), *([encoding] if encoding else []))
        info = open_pdf_info(taken.pdf)
    except intake.NeedsEncoding as exc:
        with desk._lock:
            intake_fault.clear(desk)
            desk.picked = None
            desk.unread = {"id": secrets.token_hex(8), "paths": paths, "name": paths[0].name, "look": exc.look, "seal": exc.seal}
        return "这个 TXT 有两种读法，读出来的字不一样。请在“翻译新书”页对照选择。没有发送任何请求。"
    except (intake.CannotTake, PdfRenderError, OSError) as exc:
        return f"这份原书现在办不了：{intake_fault.note(desk, paths, exc, encoding)}没有发送任何请求。处理办法列在“翻译新书”页上。"
    if seal is not None and seal != intake.seal(taken.sources):
        return "选择以后这份原书变过，先前的对照作废。请重新选择。"
    with desk._lock:
        intake_fault.clear(desk)
        desk.unread = None
        desk.picked = {"id": secrets.token_hex(8), "paths": paths, "pdf": taken.pdf, "name": taken.name, "pages": info.page_count, "format": taken.format,
                       "generated": taken.generated, "notes": list(taken.notes), "names": [p.name for p in paths],
                       "lying": [x.page_no for x in info.pages if x.width_pts > x.height_pts],
                       "encoding": taken.encoding or None, "other_reading": taken.other_reading, "seal": intake.seal(taken.sources)}
    return f"已选择：{taken.name}，共 {info.page_count} 页。"


def reorder_source(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """图片组重排页序：照读者排的次序再排一遍，得一个新号，先前看的单子就作废。"""
    picked, order = desk.picked, ask.get("order")
    if not picked or ask.get("pdf") != picked["id"]:
        raise _refused("请先点选一份原书。")
    if not isinstance(order, list) or sorted(x for x in order if type(x) is int) != list(range(len(picked["paths"]))) or len(order) != len(picked["paths"]):
        raise _refused("页序写得不对。", HTTPStatus.BAD_REQUEST)
    said = _take(desk, [picked["paths"][k] for k in order], told_encoding(picked))
    if desk.picked is picked:
        raise _refused(said)
    return {"said": "页序已更新。", "picked": desk.picked["id"]}


def told_encoding(picked: dict[str, Any]) -> str:
    """点选好的这份 TXT 照哪种编码读的，写进命令、另起的进程照它再读一遍；不是 TXT、开头自己写明了的是空串。"""
    return picked["encoding"] if picked.get("encoding") in intake.ENCODINGS else ""


def _read_as(desk: Any, held: dict[str, Any], ask: dict[str, Any]) -> dict[str, Any]:
    """照读者选的编码把那一份排一次，得一个新号。没排成的，原来那一份和对照都还在。"""
    if (encoding := ask.get("encoding")) not in intake.ENCODINGS:
        raise _refused("要选 UTF-8 或者 GB18030。", HTTPStatus.BAD_REQUEST)
    before = desk.picked
    said = _take(desk, held["paths"], encoding, held.get("seal"))
    if desk.picked is before or desk.picked is None:
        raise _refused(said)
    return {"said": f"已按 {ENCODING_NAMES[encoding]} 读取，共 {desk.picked['pages']} 页。", "picked": desk.picked["id"]}


def choose_encoding(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """两种读法里选一种。只认正摆着的那一份对照。"""
    held = desk.unread
    if not held or ask.get("id") != held["id"]:
        raise _refused("这份对照已经不是最新的，请按现在显示的选择，或者重新选择原件。")
    return _read_as(desk, held, ask)


def reread_source(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """读错了，换另一种读法：换一个新号，先前排的页和看过的单子都作废。书建好以后不能再改，要改就重新导入。"""
    picked = desk.picked
    if not picked or ask.get("pdf") != picked["id"]:
        raise _refused("请先点选一份原书。")
    if not picked.get("other_reading"):
        raise _refused("这一份没有第二种读法。")
    return _read_as(desk, picked, ask)


def _encoding_view(held: dict[str, Any] | None) -> dict[str, Any] | None:
    """等读者选读法的那一份：两种读法和不同的地方。不替他先勾一个，也不交路径。"""
    if held is None:
        return None
    look = held["look"]
    return {"id": held["id"], "name": held["name"], "options": [{"value": e, "label": ENCODING_NAMES[e]} for e in look.options],
            "pieces": [{"before": p.before, "readings": list(p.readings), "after": p.after} for p in look.pieces], "total": look.total, "more": look.more}


def _trial(ask: dict[str, Any]) -> int:
    trial = ask.get("trial", book_app.front_desk.DEFAULT_TRIAL_PAGES)
    if type(trial) is not int or not 1 <= trial <= 1000:
        raise _refused("试读几页要写一个正整数。", HTTPStatus.BAD_REQUEST)
    return trial


def asked_plan(ask: dict[str, Any]) -> dict[str, Any] | None:
    """网页交来的派单，只核样子；有没有这个型号、看不看得了图由 plan.make 核。"""
    given = ask.get("plan")
    if given is None:
        return None
    if not isinstance(given, dict) or not all(isinstance(given.get(k) or "", str) for k in ("default", "second")) \
            or not isinstance(per := given.get("processes") or {}, dict) or not all(isinstance(x, str) for kv in per.items() for x in kv):
        raise _refused("选用哪个型号写得不对。", HTTPStatus.BAD_REQUEST)
    if (cache := given.get("cache")) not in (None, "on", "off"):
        raise _refused("用不用缓存写得不对。", HTTPStatus.BAD_REQUEST)
    if (batch := given.get(batches.FIELD)) is not None and (not isinstance(batch, list) or not set(map(str, batch)) <= set(batches.names())):
        raise _refused("哪几道走批处理写得不对。", HTTPStatus.BAD_REQUEST)
    return {"default": given.get("default") or "", "processes": per, "second": given.get("second") or "", **({"cache": cache} if cache else {}),
            **({batches.FIELD: batch} if batch is not None else {})}


def plan_argv(plan: dict[str, Any] | None) -> list[str]:
    """派单写成命令的样子，三样都写全，不靠默认。"""
    if plan is None:
        return []
    per = [f"{k}={v}" for k, v in sorted(plan["processes"].items()) if v]
    return [f"--型号={plan['default']}", f"--更强型号={plan['second'] or book_app.NO_SECOND}", "--工序型号", *(per or [book_app.NO_PER]),
            *([f"--缓存={book_app.CACHE_WORDS[plan['cache']]}"] if plan.get("cache") else []),
            *(["--批处理", *(plan[batches.FIELD] or [book_app.NO_BATCH])] if batches.FIELD in plan else [])]


def usd_words(est: dict[str, Any]) -> str | None:
    """这么多 Token 照读者现在填的费率约合多少钱；一项费率都没填的交回空。"""
    made = tokens.dollars(est["分项"], rates=connections.rates)
    return made["words"] if made["known"] else None


def confirm_place(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """书换了地方，读者点头在这里接着花钱。点完再按“接着办”。"""
    if folder is None:
        raise _refused("要先说是哪一本书。", HTTPStatus.BAD_REQUEST)
    return {"changed": _agree(folder)}


def _unchanged(picked: dict[str, Any]) -> bool:
    """点选时看过的就是现在要开的这一份：页数、估算都是照那时的内容说给读者的。"""
    try:
        return "seal" not in picked or picked["seal"] == [hashlib.sha256(p.read_bytes()).hexdigest() for p in picked["paths"]]
    except OSError:
        return False


def accept_replan(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """照码换服务、换型号，换好就接着办。"""
    from . import workbench as w

    if folder is None:
        raise _refused("要先说是哪一本书。", HTTPStatus.BAD_REQUEST)
    plan, cap = asked_plan(ask), w._text(ask, "cap")
    if plan is not None:
        need_ready((plan["default"], *plan["processes"].values(), plan["second"]))
    return desk._start(ask["book"], "确认换服务", [str(folder), "--码", w._token(ask), *([f"--上限={cap}"] if cap else []), *_kept(lambda: money_guard.argv(ask.get("money"))), *w._at_once(ask), *plan_argv(plan)], plan=plan)


def pick_ledger(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """样书开办时把收件记录放到了别处的，让读者指出那一份；核对书号对得上才接，绝不另建一份空的。

    只记在工作台内存里，不写进书夹也不另设登记：路径是这台电脑的事，书搬走就不对了；重开工作台要再指一次。
    """
    if folder is None:
        raise _refused("要先说是哪一本书。", HTTPStatus.BAD_REQUEST)

    def done(told: dict[str, Any]) -> str:
        if not told.get("path"):
            return "没有选择，没有改动。"
        path = Path(told["path"])
        try:
            with book_app.reading(folder) as store:
                book_app.check_ledger(store, path)
        except book_app.Halt as exc:
            return str(exc)
        desk.ledgers[ask["book"]] = path  # 照列表里的叫法记；别处的书叫法和文件夹名不一样
        return "对得上，这本书的收件记录已接上。"

    return _open_window(desk, "ledger", done)


def _last_plan(desk: Any, refs: set[str]) -> dict[str, Any] | None:
    """书架上最近动过的那本自己的书用的派单；里面的型号电脑上都还有才算。"""
    books = [p for p in desk.shelf.register.places().values() if (p / book_app.BookStore.DB_FILENAME).is_file()]
    for folder in sorted(books, key=lambda p: (p / book_app.BookStore.DB_FILENAME).stat().st_mtime, reverse=True)[:5]:
        try:
            with book_app.reading(folder) as store:
                plan = plans.current(store)
        except Exception:  # noqa: BLE001 - 打不开的那本不拿来参考
            continue
        if plan and {plan["default"], *plan["processes"].values(), *([plan["second"]] if plan["second"] else [])} <= refs:
            return {k: plan[k] for k in ("default", "processes", "second")}
    return None


def _default_plan(desk: Any, found: list[dict[str, Any]]) -> dict[str, Any]:
    """先替读者填上的：照上一本明确选过的；没有的，取读者填过钥匙、说明齐、能看图的头一个。没查过钥匙的不替他选，空着等他挑。

    填上只是省得再挑一遍，不是说它现在能用；能不能用看各条连接自己的 ready。
    """
    if last := _last_plan(desk, {m["ref"] for c in found if c["key_state"] != "none" for m in c["models"]}):
        return last
    usable = [m["ref"] for c in found if c["ready"] for m in c["models"] if m["sees_images"] and not m["missing"] and not m["refused"]]
    return {"default": usable[0] if usable else "", "processes": {}, "second": ""}


def look_connections(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    found = rows()
    return {"connections": found, "default_plan": _default_plan(desk, found), "processes": plans.processes(), "window": desk.window and desk.window.facts(),
            "protocols": [{"id": k, "label": v, "base": connections.OFFICIAL[k]["base"], "thinking": list(api_protocols.THINKING[k])}
                          for k, v in connections.PROTOCOLS.items()],
            "update": _update_view(desk),
            "encoding": _encoding_view(desk.unread), "picked": desk.picked and {k: v for k, v in desk.picked.items() if k not in ("paths", "pdf", "seal")}}


def look_ledger(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """这本书的账：总数和按工序、型号分的明细。按模拟单位办的样书只有总数和各道工序的数，不拆 Token。"""
    from . import bookshelf

    if folder is None:
        raise _refused("要先说是哪一本书。", HTTPStatus.BAD_REQUEST)
    with book_app.reading(folder) as store:
        if pricing.by_token(store):
            labels = {ref: f["label"] for ref, f in plans.services(store).items()}
            made = tokens.detail(store)
            made.pop("items")
            for row in made["rows"]:
                row["service"] = labels.get(row["model"], "")
            return {**tokens.usage(store), **made}
        money, summary = pricing.money(store), store.recompute_summary()
        return {"unit": money.unit, "rows": [{"label": r["name"], "calls": r["sent"], "total": r["cost"]} for r in bookshelf.history(store)["spent_on"]],
                **{name: summary[key] / money.per for name, key in (("used", "settled_micros"), ("in_flight", "reserved_micros"),
                                                                    ("uncertain", "uncertain_charged_micros"), ("cap", "budget_limit_micros"))}}


DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "check_key": check_key, "fill_key": fill_key, "remove_key": remove_key, "save_connection": save_connection, "remove_connection": remove_connection,
    "set_rates": set_rates, "pick_source": pick_source, "reorder_source": reorder_source, "choose_encoding": choose_encoding, "reread_source": reread_source, "accept_replan": accept_replan, "pick_ledger": pick_ledger,
    "confirm_place": confirm_place, "test_models": test_models, "pick_update": pick_update, "apply_update": apply_update,
    "drop_update": drop_update}
LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "connections": look_connections, "ledger": look_ledger}
