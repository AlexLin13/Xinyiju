"""派生副本里的“磁盘写满”：只在模拟启动件派生的副本里装，由运行夹里有没有 磁盘写满.txt 这一个文件开关。

不真去填满磁盘。书架、设置、临时夹里，添新文件、整份重写一律报 28 号错（没有空间）；问还剩多少空间答零；
这时打开的书库不许再长大，SQLite 自己就报“database or disk is full”。
真写满时，已有的文件照样打得开，锁文件那种几个字节的也还建得出来，所以这几样不拦。写满以前已经开着的书库连接管不到。
"""

import os
import shutil
import sqlite3
import sys

_RUN = os.environ.get("BONFIRE_ROOT", "")
_FLAG = os.path.join(_RUN, "磁盘写满.txt")
_HERE = tuple(os.path.normcase(os.path.join(_RUN, name)) + os.sep for name in ("家", "Local", "临时"))


def _full(path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(os.fsdecode(path))).startswith(_HERE) and os.path.exists(_FLAG)
    except (TypeError, ValueError):
        return False


def _hook(event, args):
    if event != "open" or isinstance(args[0], int):
        return
    path, mode, flags = args
    if isinstance(mode, str):
        writing, fresh = any(c in mode for c in "wax+"), "w" in mode or "x" in mode
    else:
        writing, fresh = bool((flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)), bool((flags or 0) & os.O_TRUNC)
    if writing and _full(path) and os.sep + ".locks" + os.sep not in os.fsdecode(path) and (fresh or not os.path.exists(path)):
        raise OSError(28, "No space left on device", path)


def _install():
    connect, usage = sqlite3.connect, shutil.disk_usage

    def limited(database, *more, **named):
        made = connect(database, *more, **named)
        if _full(str(database).removeprefix("file:///")):
            made.execute("PRAGMA max_page_count = 1").fetchall()  # 不会小于现在的大小，等于一页也不许添
        return made

    sqlite3.connect = limited
    shutil.disk_usage = lambda path: usage(path)._replace(free=0) if _full(os.path.join(os.fspath(path), "x")) else usage(path)
    sys.addaudithook(_hook)


if _RUN:
    _install()
