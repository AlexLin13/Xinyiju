"""选进来的原件没办成：留一张看得见、说得清的卡，直到读者收起它或者办成了。

只在工作台内存里，不建书、不写书库。诊断是给人抄走的：不含书名、路径、正文和钥匙，只有停在哪一步、代号和环境的几样事实。
这一步全在本机，不会有任何请求发出去；卡上照实说这一句。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import shutil
import tempfile
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Sequence

from . import book_app, intake

USAGE: dict[str, str] = {}
ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {}

NOT_SENT = "这一步全在这台电脑上做，还没有发送任何请求，也没有花钱；书架上没有留下半本书。"
AGAIN = "在这里再试一次：还是这一份，只在本机重排，不联网，不花钱。"
RESTART = "还是不行，就退出新译局，回到平常用的 Windows 桌面，双击“新译局.exe”重新打开，再选一次。"
AS_PDF = ("手里只有这一份、又一直排不出来，可以用别的软件把它转成 PDF 再选进来。转换不保证无损："
          "分页、目录、注释的跳转、字体和排版都可能变，转好先从头翻一遍再办。")
_NO_PAGES = ("txt", "docx", "epub")  # 没有固定页面、要在本机排版的几种


def note(desk: Any, paths: Sequence[Path], exc: BaseException, encoding: str = "") -> str:
    """记下这一次没办成，交回说给读者的一句话。encoding 是读者给 TXT 选定的读法，重试时照旧。"""
    before = getattr(desk, "source_fault", None)
    times = before["times"] + 1 if before and before["paths"] == list(paths) else 1
    words = book_app._plain(exc)
    own = isinstance(exc, intake.RenderFault) and not exc.about_book  # 组件自己的事，不是书的毛病
    kind = Path(paths[0]).suffix.lower().lstrip(".")
    desk.source_fault = {
        "paths": list(paths), "times": times, "encoding": encoding,
        "card": {"id": secrets.token_hex(8), "name": paths[0].name if len(paths) == 1 else f"{paths[0].name} 等 {len(paths)} 张", "words": words,
                 "stage": f"本机排版：{exc.stage}" if isinstance(exc, intake.RenderFault) else "本机查看原件", "not_sent": NOT_SENT,
                 "advice": [AGAIN, *([RESTART] if own else []), *([AS_PDF] if kind in _NO_PAGES else [])], "diagnosis": diagnosis(paths, exc, times)}}
    return words


def clear(desk: Any) -> None:
    desk.source_fault = None


def diagnosis(paths: Sequence[Path], exc: BaseException, times: int) -> str:
    fault = exc if isinstance(exc, intake.RenderFault) else None
    temp = tempfile.gettempdir()
    yes = lambda x: "是" if x else "否"  # noqa: E731 - 就这几行用
    rows = [
        ("时间", time.strftime("%Y-%m-%d %H:%M:%S")), ("程序", _build()), ("原件", _what(paths)),
        ("停在", fault.stage if fault else "本机查看原件"), ("代号", " ".join(filter(None, (fault.code or "没有代号", fault.hresult))) if fault else type(exc).__name__),
        ("网页组件", fault.runtime or "没有问到" if fault else "没有用到"), ("系统", platform.platform()), ("开在哪块桌面", _desktop()),
        ("外面指定了网页数据目录", yes(os.environ.get("WEBVIEW2_USER_DATA_FOLDER"))), ("外面另加了网页参数", yes(os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"))),
        ("临时目录", f"{'有' if not temp.isascii() else '没有'}中文，{'有' if ' ' in temp else '没有'}空格，剩 {_free(temp)}"), ("第几次", str(times)), ("发出的请求", "0")]
    return "\n".join(["新译局本机导入诊断（不含书名、路径、正文和钥匙）", *(f"{k}：{v}" for k, v in rows)])


def _build() -> str:
    try:
        record = json.loads((book_app.REPO_ROOT.parent / "构建记录.json").read_text(encoding="utf-8"))
        return str(record["提交"])[:12] + ("（含未提交的改动）" if record.get("含未提交的改动") else "")
    except (OSError, ValueError, KeyError):
        return "开发目录，没有构建记录"


def _what(paths: Sequence[Path]) -> str:
    kinds = "、".join(sorted({p.suffix.lower().lstrip(".")[:8] or "没有扩展名" for p in paths}))
    try:
        return f"{kinds}，{len(paths)} 份，共 {sum(p.stat().st_size for p in paths):,} 字节"
    except OSError:
        return f"{kinds}，{len(paths)} 份，现在读不到大小"


def _free(folder: str) -> str:
    try:
        return f"{shutil.disk_usage(folder).free / 2**30:.1f} GiB"
    except OSError:
        return "多少问不到"


def _desktop() -> str:
    """工作台开在读者平常的桌面上，还是别的程序另开的一块上：后一种最容易出组件的怪事。"""
    if os.name != "nt":
        return "不是 Windows"
    import ctypes

    user, name = ctypes.WinDLL("user32"), ctypes.create_unicode_buffer(256)
    user.GetThreadDesktop.restype = ctypes.c_void_p
    user.GetUserObjectInformationW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p)
    if not user.GetUserObjectInformationW(user.GetThreadDesktop(ctypes.WinDLL("kernel32").GetCurrentThreadId()), 2, name, 512, None):
        return "问不到"
    return "平常的桌面" if name.value.lower() == "default" else "另开的一块桌面"


# --- 工作台 ---


def _mine(desk: Any, ask: dict[str, Any]) -> dict[str, Any]:
    from .workbench import Refused

    held = getattr(desk, "source_fault", None)
    if not held or ask.get("id") != held["card"]["id"]:
        raise Refused("这张错误卡已经不是最新的了，请重新选一次原件。", HTTPStatus.CONFLICT)
    return held


def _look(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    held = getattr(desk, "source_fault", None)
    return {"fault": held and held["card"]}


def _retry(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """还是那几份，在本机重排一次。网页只交卡号，不交路径。"""
    from . import app_connect
    from .workbench import Refused

    held = _mine(desk, ask)
    if desk.window is not None and desk.window.facts()["open"]:
        raise Refused("选文件的小窗还开着，请先在那边选好或者关掉。")
    said = app_connect._take(desk, held["paths"], held.get("encoding", ""))
    return {"ok": getattr(desk, "source_fault", None) is None, "said": said}


def _drop(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    _mine(desk, ask)
    clear(desk)
    return {"dropped": True}


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"source_fault": _look}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"retry_source": _retry, "drop_source_fault": _drop}
