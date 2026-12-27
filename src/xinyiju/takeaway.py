"""带走一本书：内容三选一（纯中文、加整页扫描、加原文），类型二选一（EPUB、HTML）。只从健康的那一版取，不发请求，书库一个字不写。

- 内容从书稿数据和那一版的制作依据直接排出来（export_book），装成 HTML 或 EPUB（export_files），不解析发布过的网页。
- 都是先在目标旁边写一份临时的，核过才换成正式名字；同名的另取名，写不完就收掉自己那一份，原来的东西不碰。
- 核对在 takeaway_check，另走一条路，从库里算应当有什么。
- 上次导出放在哪里记在本机设置夹里。
"""
# 依 GNU AGPLv3 第 7 条，这里写进导出书的说明文字另有附加许可，见 docs/许可/附加许可.txt。

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import book_app, connections, e_store, export_book, export_files, takeaway_check
from . import commission as cm
from .pick import PickerBusy, pick

CONTENTS = {export_book.ZH: "纯中文", export_book.SCAN: "中文加整页扫描", export_book.SOURCE: "中文加原文"}
FORMATS = {export_files.EPUB: "EPUB", export_files.HTML: "HTML"}
TEMP_PREFIX = ".新译局没写完-"
REMEMBERED = "导出位置.json"
MIB = 1024 * 1024
TOO_BIG = 200 * MIB  # 单个网页超过这么大，多数浏览器打不动，不做
ROOM_LEAST, ROOM_SHARE = 1024 * MIB, 10  # 写完以后盘上至少还留 1 GiB，和新增量的十分之一，取大的
LONGEST_PATH = 259  # Windows 上更长的路径多数程序打不开

NOTES = ["图里可能有原书的字，不能当作匿名的。",
         "这是供阅读的成品，不是书的备份，不能接着翻译、修订或者对账。",
         "导出在本机完成，不联网，不发送。"]
OLD_WAYS = "原来的“一个网页、完整压缩包、现成整夹”三种形式已经撤下。请改选内容（纯中文、中文加整页扫描、中文加原文）和类型（EPUB、HTML）。"


class CannotTake(ValueError):
    """带不走；话是说给读者听的。"""


# --- 取哪一版 ---


@dataclass(frozen=True)
class _Taking:
    version: str
    title: str
    record: dict[str, Any]
    scope: str
    lacking: list[str]


def _choose(store: Any, version: Any) -> _Taking | None:
    """版不给就是现在这一版；一版也没有的交回空。"""
    version = version or book_app._web_facts(store)["current"]
    if version is None:
        return None
    record, full = export_book.facts(store, version)
    basis = full["basis"]
    lacking = [f"{x}还没有办齐，不在这一份里" for x in basis.get("欠着", [])]
    return _Taking(version, full["title"] or cm.book_title(store), record, basis.get("范围", e_store.WHOLE), lacking)


def _fault(store: Any, taking: _Taking, *, glance: bool = False) -> str:
    """这一版坏没坏，和制作、复用同一个判法；坏了的说哪里坏了。glance 只给看单子用，大小和时刻没变的不重读。"""
    if (fault := e_store.fault_of(store, taking.record, glance=glance)) is None:
        return ""
    kind, files = fault
    what = f"{kind}（{'、'.join(files[:3])}{f' 等 {len(files)} 个文件' if len(files) > 3 else ''}）" if files else kind
    return f"阅读版 {taking.version} 坏了：{what}。没有导出，文件没有改动；请先修复这一版，或者另选一版"


def _asked(content: Any, fmt: Any) -> None:
    if content not in CONTENTS or fmt not in FORMATS:
        raise CannotTake(f"要导出哪一样写得不对：内容是{'、'.join(CONTENTS.values())}之一，类型是{'、'.join(FORMATS.values())}之一")


def _size(count: int) -> str:
    """和页面上 mib 同一个写法：同一个数两处不许写得不一样。"""
    return f"{count / (1024 * MIB):.2f} GiB" if count >= 1024 * MIB else f"{count / MIB:.1f} MiB" if count >= MIB else f"{max(int(count / 1024 + 0.5), 1)} KiB"


def _form(content: str, fmt: str) -> str:
    return "一个文件夹" if export_files.is_folder(content, fmt) else "一个文件"


def _too_big(content: str, fmt: str, size: int) -> str:
    if fmt != export_files.HTML or export_files.is_folder(content, fmt) or size <= TOO_BIG:
        return ""
    return f"生成单个网页最多要 {_size(size)}，超过单网页 {TOO_BIG // MIB} MiB 的限制，多数浏览器难以打开，没有生成；请改选 EPUB"


# --- 看：六种组合各多大 ---


_HOW_READ = {(export_files.EPUB, False): "一个 .epub 文件，用电子书阅读软件打开。",
             (export_files.HTML, False): "只有一个文件，双击就能读，不联网也能看。",
             (export_files.HTML, True): "一个文件夹，双击里面的 index.html；要发给别人，把整个文件夹一起给。"}


def look(store: Any, *, version: Any = None) -> dict[str, Any]:
    empty = {"version": None, "title": cm.book_title(store), "scope": "", "lacking": [], "needs_make": True, "choices": [], "notes": NOTES,
             "problem": "还没有阅读版，请先生成再导出。"}
    taking = _choose(store, version)
    if taking is None:
        return empty
    out = {**empty, "version": taking.version, "title": taking.title, "scope": taking.scope, "lacking": taking.lacking, "needs_make": False,
           "problem": _fault(store, taking, glance=True)}
    if not out["problem"]:
        out["choices"] = [x for content in CONTENTS for x in _choices(store, taking, content)]
    return out


def _choices(store: Any, taking: _Taking, content: str) -> list[dict[str, Any]]:
    doc = export_book.compose(store, taking.version, content)
    out = []
    for fmt in FORMATS:
        size = export_files.estimate(doc, fmt)
        folder = export_files.is_folder(content, fmt)
        lack = f"这一份{'；'.join(taking.lacking)}。" if taking.lacking else ""
        out.append({"content": content, "format": fmt, "name": f"{CONTENTS[content]} · {FORMATS[fmt]}", "form": _form(content, fmt),
                    "bytes": size, "file": f"{_title_part(taking.title)} {taking.version} {CONTENTS[content]}{export_files.tail(content, fmt)}",
                    "words": f"预计最多 {_size(size)}，写完显示实际大小。{_HOW_READ[fmt, folder]}{lack}",
                    "why_not": _too_big(content, fmt, size)})
    return out


# --- 写到哪里 ---


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _title_part(title: str) -> str:
    """书名里能当文件名的那一段。"""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", title).strip(" .")[:60].strip(" .") or "成品"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = f"_{name}"
    return name


def _file_name(name: str) -> str:
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or not name.strip(" .") or len(name) > 100:
        raise CannotTake("这个名称不能用作文件名")
    return name.strip(" .")


def _stem(place: Path, taking: _Taking, content: str, fmt: str, inner: list[str], name: str | None) -> str:
    """不带扩展名的文件名；路径太长的先缩书名，缩到底还放不下就说。"""
    tail = export_files.tail(content, fmt)
    below = max((_units(x) + 1 for x in inner), default=0)
    base = _units(str(place.resolve())) + 1
    temp = base + _units(TEMP_PREFIX) + 12 + below

    def fits(stem: str) -> bool:
        return max(temp, base + _units(f"{stem}（99）{tail}") + below) <= LONGEST_PATH

    if name:
        stem = _file_name(name)
        if fits(stem):
            return stem
    else:
        title, rest = _title_part(taking.title), f" {taking.version} {CONTENTS[content]}"
        while title:
            if fits(f"{title.rstrip(' .')}{rest}"):
                return f"{title.rstrip(' .')}{rest}"
            title = title[:-1]
    raise CannotTake(f"保存位置加上文件名太长，Windows 上会打不开。请另选一个路径短一些的文件夹：{place}")


def _room(place: Path, fresh: int) -> dict[str, Any]:
    """只说磁盘：和单网页 200 MiB 的限制、模型一次能装多少、Token 和金额都不相干。"""
    keep = max(ROOM_LEAST, fresh // ROOM_SHARE)
    free = shutil.disk_usage(place).free
    ok = free >= fresh + keep
    return {"free": free, "keep": keep, "ok": ok, "words": f"磁盘还剩 {_size(free)}；这一份最多占 {_size(fresh)}，写完另要留出 {_size(keep)}" if ok else
            f"磁盘放不下：这一份最多要 {_size(fresh)}，写完还要留出 {_size(keep)}，现在只剩 {_size(free)}"}


def _need_room(place: Path, fresh: int) -> None:
    if not (room := _room(place, fresh))["ok"]:
        raise CannotTake(f"{room['words']}。没有写入")


def _may_hold(store: Any, place: Path) -> None:
    """这个地方能不能放：得是现成的文件夹，不在任何一本书自己的夹里。选的、写的、敲命令的都过这一道。"""
    if not place.is_dir():
        raise CannotTake(f"没有这个文件夹：{place}")
    real = place.resolve()
    if real.is_relative_to(Path(store.book_dir).resolve()):
        raise CannotTake("不要存进这本书自己的文件夹，请另选位置")
    if any((up / book_app.BookStore.DB_FILENAME).is_file() for up in (real, *real.parents)):
        raise CannotTake("这是另一本书自己的文件夹，请另选位置")


def _free_name(place: Path, name: str, tail: str) -> Path:
    names = (place / f"{name}{'' if n == 1 else f'（{n}）'}{tail}" for n in itertools.count(1))
    return next(x for x in names if not x.exists())


def _ready(store: Any, place: Path, content: str, fmt: str, version: Any, name: str | None = None) -> tuple[_Taking, Any, int, str]:
    """写以前的那几道：有没有版、地方能不能放、版坏没坏、多大、叫什么。交回（哪一版, 排好的内容, 最多多大, 不带扩展名的名字）。"""
    _asked(content, fmt)
    taking = _choose(store, version)
    if taking is None:
        raise CannotTake("还没有阅读版，请先生成再导出")
    _may_hold(store, place)
    if problem := _fault(store, taking):
        raise CannotTake(problem)
    doc = export_book.compose(store, taking.version, content)
    size = export_files.estimate(doc, fmt)
    if why := _too_big(content, fmt, size):
        raise CannotTake(why)
    return taking, doc, size, _stem(place, taking, content, fmt, export_files.names(doc, fmt), name)


def where(store: Any, place: Path, *, content: str, fmt: str, version: Any = None) -> dict[str, Any]:
    """写以前先说清：什么形式、会叫什么名字、放在哪里、最多占多少、盘上够不够。只看，不写。"""
    _, _, size, stem = _ready(store, place, content, fmt, version)
    return {"folder": str(place), "form": _form(content, fmt), "file": _free_name(place, stem, export_files.tail(content, fmt)).name,
            "reserve": size, "room": _room(place, size), "left_over": sorted(p.name for p in place.iterdir() if p.name.startswith(TEMP_PREFIX))}


def take(store: Any, place: Path, *, content: str, fmt: str, version: Any = None, name: str | None = None) -> dict[str, Any]:
    """做一份放到 place 里。先写临时的、核过，再换成正式名字；中途有一处不对，收掉临时的，别的一样不动。"""
    taking, doc, size, stem = _ready(store, place, content, fmt, version, name)
    _need_room(place, size)
    temp = place / f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}"
    try:
        export_files.write(doc, fmt, temp)
        for path in [temp] if temp.is_file() else [p for p in temp.rglob("*") if p.is_file()]:
            with path.open("r+b") as done:
                os.fsync(done.fileno())
        checked = takeaway_check.check(store, taking.version, content, fmt, temp, script=export_files.SCRIPT)
        target = _settle(temp, place, stem, export_files.tail(content, fmt))
    except OSError as exc:
        why = "那个文件夹不允许写入，或者文件正被其他程序占用" if isinstance(exc, PermissionError) else \
            "磁盘已满" if exc.errno == 28 or getattr(exc, "winerror", 0) == 112 else "写到一半出了错"
        raise CannotTake(f"{why}，没有写成：{place}。没有写完的文件已删除，原有文件没有改动") from exc
    finally:
        _clear(temp)
    real = sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) if target.is_dir() else target.stat().st_size
    how = _HOW_READ[fmt, target.is_dir()] + (f"这一份{'；'.join(taking.lacking)}。" if taking.lacking else "")
    exact = f"{real:,} 字节（{_size(real)}）"
    return {"taken": str(target), "content": content, "format": fmt, "name": target.name, "bytes": real, "version": taking.version,
            "checked": checked, "form": _form(content, fmt), "folder": str(target.parent), "reserve": size, "size": exact, "how": how,
            "said": f"已保存：{target}，{exact}。{how}"}


def _settle(temp: Path, place: Path, name: str, tail: str) -> Path:
    """换成正式名字。同名的一律另取名；挑好以后别人抢先放了一份的，再往下挑。"""
    while True:
        target = _free_name(place, name, tail)
        try:
            os.rename(temp, target)
            return target
        except FileExistsError:
            continue


def _clear(temp: Path) -> None:
    """只收自己刚写的那一份。"""
    if temp.is_dir():
        shutil.rmtree(temp, ignore_errors=True)
    else:
        temp.unlink(missing_ok=True)


# --- 上次放在哪里 ---


def remembered() -> Path | None:
    """上次导出放在哪个文件夹；没记过、读不出来、夹子不在了的交回空。"""
    try:
        folder = Path(json.loads((connections.home() / REMEMBERED).read_text(encoding="utf-8"))["folder"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return folder if folder.is_dir() else None


def _remember(folder: Path) -> None:
    """记不下来不碍着导出。"""
    try:
        connections.home().mkdir(parents=True, exist_ok=True)
        (connections.home() / REMEMBERED).write_text(json.dumps({"folder": str(folder)}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# --- 命令行 ---

_SAID_CONTENTS = {"纯中文": export_book.ZH, "扫描": export_book.SCAN, "原文": export_book.SOURCE}
USAGE: dict[str, str] = {
    "带走": "带走 <书文件夹> [--到 <文件夹> --内容 纯中文|扫描|原文 --类型 EPUB|HTML] [--版 <v0001>] [--名 <文件名>]",
}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("folder", type=book_app._folder)
    parser.add_argument("--到", dest="place", type=book_app._folder)
    parser.add_argument("--内容", dest="content", choices=tuple(_SAID_CONTENTS))
    parser.add_argument("--类型", dest="fmt", type=str.upper, choices=tuple(FORMATS.values()))
    parser.add_argument("--版", dest="version")
    parser.add_argument("--名", dest="name")
    parser.add_argument("--样", dest="old_kind", nargs="?", const="", help=argparse.SUPPRESS)  # 旧写法，只为说清楚
    parser.add_argument("--带上图", dest="old_figures", nargs="*", help=argparse.SUPPRESS)


def _say(app: Any, args: argparse.Namespace) -> int:
    """不写放到哪里的，只报六种各多大。"""
    if args.old_kind is not None or args.old_figures is not None:
        raise book_app.Halt(book_app.REFUSED, f"{OLD_WAYS}插图现在一律带上，不用另外点名。命令写成：{USAGE['带走']}。什么都没有写")
    with book_app.reading(args.folder) as store:
        try:
            if args.place is None:
                app.say("\n".join(_look_words(look(store, version=args.version), args.folder)))
                return book_app.OK
            if args.content is None or args.fmt is None:
                raise CannotTake(f"要说清带什么：{USAGE['带走']}。什么都没有写")
            got = take(store, args.place, content=_SAID_CONTENTS[args.content], fmt=args.fmt.lower(), version=args.version, name=args.name)
        except ValueError as exc:
            raise book_app.Halt(book_app.REFUSED, book_app._plain(exc)) from exc
    app.say("\n".join([got["said"], f"核过：{'，'.join(got['checked'])}。", *NOTES]))
    return book_app.OK


def _look_words(got: dict[str, Any], folder: Path) -> list[str]:
    if got["problem"]:
        return [got["problem"]]
    out = [f"《{got['title']}》阅读版 {got['version']}：", *(f"  还缺：{x}" for x in got["lacking"])]
    said = {v: k for k, v in _SAID_CONTENTS.items()}
    for x in got["choices"]:
        out += [f"{x['name']}：{x['why_not'] or x['words']}",
                "  " + book_app._command("带走", folder, "--内容", said[x["content"]], "--类型", FORMATS[x["format"]], "--版", got["version"], "--到", "放到哪个文件夹")]
    return [*out, *got["notes"]]


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"带走": _say}


# --- 工作台 ---


HOW = {"folder": "选一个文件夹：{}存进它里面（选的是文件夹，不是文件）", "type": "写一个文件夹：{}存进它里面"}


def _chosen(title: str, start: Path, how: str = "folder") -> Path | None:
    return pick(how, title, start if start.is_dir() else None)


def _plainly(work: Callable[[Any, Path, dict[str, Any]], dict[str, Any]]) -> Callable[[Any, Any, dict[str, Any]], dict[str, Any]]:
    def act(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        from .workbench import Refused

        if folder is None or not isinstance(ask.get("book_id"), str):
            raise Refused("要说清是哪一本书，请回书架重新打开。")
        try:
            return work(desk, folder, ask)
        except (ValueError, PickerBusy) as exc:
            raise Refused(book_app._plain(exc)) from exc
    return act


def _look(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(folder) as store:
        return look(store, version=ask.get("version"))


def _wanted(ask: dict[str, Any]) -> tuple[str, str]:
    """网页要哪一样。旧页面交来旧写法的，说清楚，不替它另挑一样。"""
    if "kind" in ask or "with_figures" in ask:
        raise CannotTake(f"{OLD_WAYS}请刷新页面后重选。")
    content, fmt = ask.get("content"), ask.get("format")
    if not isinstance(content, str) or not isinstance(fmt, str):
        content, fmt = None, None
    _asked(content, fmt)
    return content, fmt


def _start(desk: Any, book_id: str) -> Path:
    before = [path for whose, path in desk.__dict__.get("take_places", {}).values() if whose == book_id]
    return before[-1] if before else remembered() or Path.home()


def _take(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """目标由本机窗口选，网页不交路径：交来的 place 是 take_place 给的号；不带号的当场请读者选。选的时候书不开着。"""
    content, fmt = _wanted(ask)
    if ask.get("place") is None:
        place = _chosen(HOW["folder"].format(f"{CONTENTS[content]} {FORMATS[fmt]} "), _start(desk, ask["book_id"]))
        if place is None:
            return {"taken": None, "content": content, "format": fmt, "name": "", "bytes": 0, "checked": [], "said": "没有选择位置，没有保存。"}
    else:
        place = _held(desk, "take_places", ask["place"], ask["book_id"])
    with book_app.reading(folder) as store:
        got = take(store, place, content=content, fmt=fmt, version=ask.get("version"))
    _remember(place)
    return {**got, "id": _hold(desk, "taken_here", ask["book_id"], Path(got["taken"]))}


def _hold(desk: Any, what: str, book_id: str, path: Path) -> str:
    """路径只记在工作台内存里，网页拿到的是一个号；各记最近二十个。"""
    held = desk.__dict__.setdefault(what, {})
    number = uuid.uuid4().hex
    held[number] = (book_id, path)
    for old in list(held)[:-20]:
        del held[old]
    return number


def _held(desk: Any, what: str, number: Any, book_id: str) -> Path:
    whose, path = desk.__dict__.get(what, {}).get(number if isinstance(number, str) else "", (None, None))
    if whose != book_id:
        raise CannotTake("先前选择的位置已经失效，请重新选择")
    return path


def _place(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """请读者在本机窗口里选（或者写）放到哪个文件夹，交回写以前该看的几样。取消了什么都不变。"""
    content, fmt = _wanted(ask)
    how = ask.get("how") or "folder"
    if how not in HOW:
        raise CannotTake("选择位置的方式写得不对")
    seen = _look(desk, folder, ask)
    if why := seen["problem"] or next(x["why_not"] for x in seen["choices"] if (x["content"], x["format"]) == (content, fmt)):
        raise CannotTake(why)
    place = _chosen(HOW[how].format(f"{CONTENTS[content]} {FORMATS[fmt]} "), _start(desk, ask["book_id"]), how)
    if place is None:
        return {"place": None, "said": "没有选择位置，没有写入。"}
    with book_app.reading(folder) as store:
        told = where(store, place, content=content, fmt=fmt, version=seen["version"])
    return {"place": {"id": _hold(desk, "take_places", ask["book_id"], place), **told}, "said": ""}


def _reveal(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """打开放着成品的文件夹并选中它。只认这一回工作台自己写出来的那几份，不认路径。"""
    path = _held(desk, "taken_here", ask.get("id"), ask["book_id"])
    if not path.exists():
        raise CannotTake(f"那一份已经不在原处了：{path}")
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{path}"')  # 整句交过去：拆成几个参数，带空格的路径它认不出
    return {"revealed": str(path)}


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"takeaway": _plainly(_look)}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"take_place": _plainly(_place), "take_away": _plainly(_take), "take_reveal": _plainly(_reveal)}
