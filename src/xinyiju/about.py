"""“关于新译局”那一屏要的事实：这是哪一版、从哪里下载、源码在哪里、许可全文。只读本机的几个文件，不联网。

名字、版本和地址只写在旁边的 about.json，别处都从这里取：

- name、version、tag：名字、版本号、对应的 Git 标签。
- official：官方仓库的网址。下载页是它后面加 /releases，不另写。
- source：正在用的这一版的源码网址，要精确到版本，比如仓库里那个标签的页面。
- copyright：版权署名，页面在前面添上“版权 ©”。

改了程序再分发，或者改成能让别人通过网络来用的，要把 source 换成你自己那一版源码的网址：GNU AGPLv3 第 13 条要求
给每个通过网络用到改过的程序的人一个免费取得对应源码的机会，工作台每一屏顶上的入口就是凭它指路的。official 可以留着，
也可以换；name 和 version 换成你自己的，免得别人把改版当成官方版。
地址空着或者写得不对，页面就照实说没有，不摆链接。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FILE = Path(__file__).with_name("about.json")
ROOT = Path(__file__).resolve().parents[2]  # 从源码运行时是仓库根目录，程序包里是“程序”那个文件夹

# 能给网页看的只有这三份。号 → 叫什么、程序包里在哪、仓库里在哪；网页只报号，不报路径
TEXTS = {
    "license": ("许可全文", "LICENSE.txt", "LICENSE"),
    "extra": ("附加许可", "附加许可.txt", "docs/许可/附加许可.txt"),
    "third": ("第三方声明", "第三方许可/第三方清单.txt", "docs/许可/第三方清单.txt"),
}


def _place(which: str) -> tuple[Path, str]:
    """这一份在哪里，和怎样对读者说它在哪里。"""
    _, packed, kept = TEXTS[which]
    if (ROOT.parent / "运行环境" / "python.exe").is_file():
        return ROOT.parent / packed, f"程序文件夹最外层的 {packed}"
    return ROOT / kept, f"源码根目录下的 {kept}"


def _address(value: str) -> str:
    """只认完整的 https 网址，别的当没有写。"""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    return value if parts.scheme == "https" and parts.hostname and not any(x.isspace() for x in value) else ""


def facts() -> dict[str, Any]:
    """about.json 里的几样，和三份全文各在哪里。文件读不出来的说出来，别的照给。"""
    try:
        told = json.loads(FILE.read_text(encoding="utf-8"))
        if not isinstance(told, dict):
            raise ValueError
        problem = ""
    except (OSError, ValueError):
        told, problem = {}, "记着版本和地址的 about.json 读不出来，所以下面少了版本和下载地址。"
    said = {k: v.strip() if isinstance(v := told.get(k), str) else "" for k in ("name", "version", "tag", "official", "source", "copyright")}
    official, source = _address(said["official"]).rstrip("/"), _address(said["source"])
    return {**said, "name": said["name"] or "新译局", "official": official, "source": source,
            "download": f"{official}/releases" if official else "", "problem": problem,
            "texts": [{"id": which, "name": words[0], "where": _place(which)[1]} for which, words in TEXTS.items()]}


def text(which: Any) -> dict[str, str] | None:
    """登记过的一份全文；没登记的交回 None。文件缺了、读不了的照实说，text 空着。"""
    if not isinstance(which, str) or which not in TEXTS:
        return None
    path, where = _place(which)
    got = {"id": which, "name": TEXTS[which][0], "text": "", "why": ""}
    try:
        got["text"] = path.read_text(encoding="utf-8-sig", errors="replace")  # 程序包里的带 BOM，换行照 Windows
    except FileNotFoundError:
        got["why"] = f"没有找到这份文件。它本该是{where}，可能漏了拷，或者被删掉了。请重新取一份完整的程序。"
    except OSError:
        got["why"] = f"这份文件在，但是读不出来：{where}。"
    if not got["text"].strip() and not got["why"]:
        got["why"] = f"这份文件是空的：{where}。"
    return got
