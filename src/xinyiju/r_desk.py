"""改书时只留在这台电脑上的两样：攒不攒批，和还没有采用的草稿（改书草稿.json）。

草稿不进书库：书正在办、在途没有交代的时候也存得下，办理依据一个字不动；采用时照常走改书，看的是哪一版还要再核。
按书号加副本号分开记，拷出去的另一份不串。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any, Callable

from . import connections

_FILE = "改书草稿.json"
MOST, LONGEST = 200, 200_000  # 一本书最多存几份，一份最多几个字
KINDS = ("改译文", "改原文", "改注", "改导读")
_lock = threading.Lock()


def _key(store: Any) -> str:
    meta = store.get_book_meta()
    return f"{meta['book_id']}/{meta['copy_id']}"


def _load() -> dict[str, Any]:
    try:
        books = json.loads((connections.home() / _FILE).read_text(encoding="utf-8"))["books"]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"存草稿的那个文件（{_FILE}）读不出来，没有动它；书不受影响") from exc
    if not isinstance(books, dict):
        raise ValueError(f"存草稿的那个文件（{_FILE}）读不出来，没有动它；书不受影响")
    return books


def _change(store: Any, work: Callable[[dict[str, Any]], Any]) -> Any:
    with _lock:
        books = _load()
        done = work(books.setdefault(_key(store), {"batch": False, "drafts": []}))
        home = connections.home()
        try:
            home.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(prefix=_FILE, dir=home)
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump({"books": books}, out, ensure_ascii=False)
            os.replace(temp, home / _FILE)
        except OSError as exc:
            raise ValueError(f"没有存下来：{_FILE} 写不进") from exc
        return done


def _mine(store: Any) -> dict[str, Any]:
    return _load().get(_key(store), {"batch": False, "drafts": []})


def batching(store: Any) -> bool:
    """攒批开着没有。文件坏了当没有开：照默认立即更新。"""
    try:
        return bool(_mine(store)["batch"])
    except ValueError:
        return False


def set_batching(store: Any, on: bool) -> None:
    _change(store, lambda mine: mine.update(batch=on))


def drafts(store: Any) -> list[dict[str, Any]]:
    return _mine(store)["drafts"]


def keep(store: Any, do: Any, uid: Any, text: Any, seen: Any) -> str:
    """存一份；同一处同一种只留最后一份。交回草稿号。"""
    if do not in KINDS or not isinstance(uid, str) or not uid or len(uid) > 40 or not isinstance(seen, str) \
            or not isinstance(text, str) or len(text) > LONGEST:
        raise ValueError("草稿写得不对，没有存")

    def go(mine: dict[str, Any]) -> str:
        name = f"{do}:{uid}"
        rest = [x for x in mine["drafts"] if x["draft"] != name]
        if len(rest) >= MOST:
            raise ValueError(f"这本书已经存了 {MOST} 份草稿，先采用或者丢掉几份")
        mine["drafts"] = [*rest, {"draft": name, "do": do, "id": uid, "text": text, "seen": seen, "saved_at": time.time()}]
        return name

    return _change(store, go)


def drop(store: Any, name: Any) -> bool:
    """丢掉一份；没有这一份的交回假。"""
    if not any(x["draft"] == name for x in drafts(store)):
        return False
    _change(store, lambda mine: mine.update(drafts=[x for x in mine["drafts"] if x["draft"] != name]))
    return True
