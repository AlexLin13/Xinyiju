"""独立环境：和平时用的那一套分开的设置和书架。

桌面外壳用 `新译局.exe --独立 <文件夹>` 起的时候，在那个文件夹里建好“设置”和“书架”，并在“设置”里放一份说明
（独立环境.json）。凡是设置目录里有这份说明的，就是独立环境：

- 头一次进的书架照说明上写的，不去用户主目录里平时那一个；
- 存进 Windows 凭据管理器的钥匙另起名字，和平时那一套互相看不见。
只把 XINYIJU_HOME 指到别处、没有这份说明的，照旧只分开设置。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from . import connections
from .storage import read_json

FILE, FORMAT = "独立环境.json", "新译局独立环境 1"
BROKEN = f"独立环境的说明“{FILE}”读不出来，不知道这一套的书架在哪里"


def on() -> bool:
    return (connections.home() / FILE).is_file()


def place() -> str:
    """这一套放在哪个文件夹；平时是空的。"""
    home = connections.home()
    return "" if not on() else str(home.parent if home.name == "设置" else home)


def shelf() -> Path:
    """说明上写的书架。写的可以是相对设置目录的，整个文件夹搬走也找得到。读不懂抛 ValueError。"""
    told = read_json(connections.home() / FILE)
    if told.get("格式") != FORMAT or not isinstance(told.get("书架"), str) or not told["书架"]:
        raise ValueError(BROKEN)
    return Path(os.path.abspath(connections.home() / told["书架"]))


def mark() -> str:
    """凭据管理器里的名字要添的尾巴；平时那一套不添。"""
    if not on():
        return ""
    return "/独立环境 " + hashlib.sha256(os.path.normcase(os.path.realpath(connections.home())).encode("utf-8", "surrogatepass")).hexdigest()[:12]
