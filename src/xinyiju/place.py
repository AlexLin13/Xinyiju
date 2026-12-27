"""书夹现在在哪台电脑、哪个位置；同一本书有好几份的，现在算哪一份。

准许不随书夹走。整夹拷一份，里面的委托、报价码也跟着拷了，两份各花各的，上限就等于翻倍；所以换了地方，
确认单子、加上限、发请求都先停下，等读者说旧处不再办。

- 书里记着（对象号 book）准许花钱的是哪台电脑（摘要）、哪个文件夹。以前办的书没有这一条，头一次接着办时把当时的地方当作原处。
- 读者每次明说“就在这里接着办”，书里的激活代次加一，本机也记下这个书号现在是第几代、在哪里。先前那一份的代次低了，就只能看。
  头一次办、没有接管过的书不记本机，丢了那份登记只是少一道提醒，不丢书。
- 防得住这台电脑上两份都办，防不住把旧备份带到别的电脑离线接着写。
"""

from __future__ import annotations

import functools
import hashlib
import os
import platform
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

KIND, BOOK = "book_place", "book"
SEATS = "办理处.json"  # 本机：书号 → 第几代、在哪个文件夹


def folder(store: Any) -> str:
    return str(Path(store.book_dir).resolve())


def folder_key(path: Any) -> str:
    """两个写法是不是同一处就比这个：绝对路径，大小写不算。"""
    return os.path.normcase(os.path.realpath(path))


def same_folder(one: Any, other: Any) -> bool:
    return folder_key(one) == folder_key(other)


def is_here(store: Any, path: str) -> bool:
    """path 是不是书夹现在的位置。"""
    return same_folder(path, folder(store))


@functools.lru_cache(maxsize=1)
def _machine() -> str:
    """这台电脑的摘要。换了电脑、盘符和路径却一样的，也要认得出。"""
    found = platform.node()
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, os.sep.join(("SOFTWARE", "Microsoft", "Cryptography"))) as key:
                found = str(winreg.QueryValueEx(key, "MachineGuid")[0])
        except OSError:
            pass
    return hashlib.sha256(found.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _here(store: Any) -> dict[str, str]:
    return {"machine": _machine(), "folder": folder(store)}


def check(content: dict[str, Any]) -> None:
    if not isinstance(content["machine"], str) or not re.fullmatch("[0-9a-f]{16}", content["machine"]) \
            or not isinstance(content["folder"], str) or not content["folder"]:
        raise ValueError("book_place 要写明哪台电脑、哪个文件夹")


def _agreed(store: Any) -> dict[str, str] | None:
    rec = store.get_adopted_artifact(BOOK, artifact_kind=KIND)
    return None if rec is None else rec.content


# --- 本机登记：每个书号现在是第几代、在哪里 ---


class SeatsBroken(ValueError):
    """登记读不出来：分不清哪一份算数，先不花钱。"""


def _seats() -> dict[str, dict[str, Any]]:
    from .connections import home
    from .storage import read_json

    path = home() / SEATS
    try:
        told = read_json(path)
        assert all(type(s["activation"]) is int and isinstance(s["folder"], str) for s in told.values())
    except (OSError, ValueError, TypeError, KeyError, AttributeError, AssertionError):
        raise SeatsBroken(f"本机记着各本书现在在哪里办的那份登记读不出来：{path}。没有动它。请把它改好，或者挪走以后重新确认就在这里办") from None
    return told


def seat(book_id: str) -> dict[str, Any] | None:
    """这个书号在本机最近一次接管：{"activation","folder"}；没有接管过的是空的。"""
    return _seats().get(book_id)


def take_seat(book_id: str, where: str, above: int) -> int:
    """记下这个书号现在在 where 办，交回新的代次：比 above 和以前哪一次都大。先记本机、后写书，断在中间也不会两份都算数。"""
    from .connections import home
    from .storage import changing_json

    with changing_json(home() / SEATS, _seats) as told:
        number = max(above, told.get(book_id, {}).get("activation", 0)) + 1
        told[book_id] = {"activation": number, "folder": where}
    return number


# --- 判断 ---


def _why(store: Any) -> tuple[str, dict[str, str]] | None:
    """这一份为什么要先接管才能花钱：（接管过｜换了地方，那一处）。不用接管的是空的。"""
    meta, was = store.get_book_meta(), _agreed(store)
    taken = seat(meta["book_id"])
    if taken is not None and (taken["activation"] > meta["activation"]
                              or taken["activation"] == meta["activation"] and not is_here(store, taken["folder"])):
        return "接管过", {"machine": _machine(), "folder": taken["folder"]}
    if was is not None and not (was["machine"] == _machine() and is_here(store, was["folder"])):
        return "换了地方", was
    return None


def moved(store: Any) -> bool:
    """不在读者准许花钱的那个地方，或者别处已经接过去办了。没记过的当作原处。"""
    return _why(store) is not None


def still_there(path: str, book_id: str) -> bool:
    """旧处还有没有同一本书。只读着看一眼；看不了的当作没看见，话里不说死。"""
    db = Path(path) / "book.sqlite3"
    for way in ("?mode=ro&immutable=1", "?mode=ro"):  # 先当不会变的文件看，不留日志文件；书号还只在日志里的再照平常只读打开
        try:
            if not db.is_file():
                return False
            with closing(sqlite3.connect(db.as_uri() + way, uri=True, timeout=1.0)) as conn:
                return conn.execute("SELECT book_id FROM book_meta").fetchone() == (book_id,)
        except (OSError, ValueError, sqlite3.Error):
            continue
    return False


def _said(store: Any) -> tuple[str, bool]:
    """（说给读者听的话，另一份现在看不看得见）；不用接管的是（空，假）。"""
    why = _why(store)
    if why is None:
        return "", False
    reason, was = why
    if was["machine"] != _machine():
        return "这本书来自别的电脑，看不到原位置，不能确定是移动还是拷贝", False
    there = still_there(was["folder"], store.get_book_meta()["book_id"])
    if reason == "接管过":
        return (f"这本书已经改在 {was['folder']} 办理，这里是先前的一份。两处不能都办，否则会各自计费，上限等于翻倍" if there else
                f"这本书改在 {was['folder']} 办理过，现在看不到那一份；这里是先前的一份，不含后来的进度。如果那一份还在别处，两处不能都办"), there
    return (f"这是一份拷贝：原位置 {was['folder']} 还在，书号相同。两处不能都办，否则会各自计费，上限等于翻倍" if there else
            f"这本书换了位置，可能是移动过来的：原位置 {was['folder']} 现在看不到它。如果另外还留有一份，两处不能都办"), there


def words(store: Any) -> str:
    """要先接管才能花钱时说给读者听的话；不用的是空的。"""
    try:
        said, there = _said(store)
    except SeatsBroken as exc:
        return str(exc)
    if not said:
        return ""
    free = "看进度、阅读不用确认；自己修改译文、生成阅读版也要先确认" if there else "看进度、自己修改译文、生成阅读版不用确认"
    return f"{said}。还没有发送，也没有产生费用。请先确认原位置不再办理、在这里继续；{free}"


def not_here(store: Any) -> str:
    """另一份看得见的时候，这一份连改都不许：两处各改各的，回头合不起来。能改的是空的。"""
    try:
        return words(store) if _said(store)[1] else ""
    except SeatsBroken as exc:
        return str(exc)


def remember(store: Any, *, agreed: bool = False) -> bool:
    """记下这里准许花钱。没记过的头一次办就记；要接管的得读者点过头（agreed）才改，并且代次加一。交回有没有写。"""
    from . import d_draft as d

    if _agreed(store) is not None and not (agreed and moved(store)):
        return False
    with d.writing(store) as w:
        meta, why = store.get_book_meta(), moved(store)
        if why and not agreed:
            return False
        if why:
            number = take_seat(meta["book_id"], folder(store), meta["activation"])
            w.conn.execute("UPDATE book_meta SET activation = ? WHERE id = 1", (number,))
        w.save(KIND, BOOK, _here(store), "reader" if agreed else "first_use")
        return True
