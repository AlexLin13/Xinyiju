"""测试连接：向服务要一次型号清单，说清网络通不通、密钥认不认、填的型号名在不在。

只走 readonly 的只读请求，不带书稿和书名，不计费。结论只给读者看：不记下、不影响发件，也不改型号。
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote, urlsplit

from . import readonly
from .credentials import Secret

MOST_PAGES, MOST_BYTES, SECONDS = 20, 4 * 1024 * 1024, 30.0
_NOT_WHOLE = ("too_long", "odd_length", "protocol")  # 连上了，可是回来的东西不成样子


def check(fact: dict[str, Any], key: Secret, names: list[str]) -> dict[str, Any]:
    """fact 只用 protocol 和 base。交回 state（ok、missing、key、network、busy、unsupported、odd）、words、found、absent。"""
    listed: set[str] = set()
    cursor, seen, ended = None, set(), False
    for _ in range(MOST_PAGES):
        try:
            answer = readonly.get(fact, key, _path(fact, cursor), max_bytes=MOST_BYTES, seconds=SECONDS)
        except ValueError:
            return _told("odd", "这个接口地址拼不出列型号的路径，没有发送。")
        if (bad := _trouble(fact["protocol"], answer)) is not None:
            return bad
        try:
            found, cursor = _page(fact["protocol"], json.loads(answer.body))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return _told("odd", "连上了，可是回来的不是型号清单。请核对接口地址和协议。")
        listed |= found
        if cursor is None:
            ended = True
            break
        if cursor in seen:
            break
        seen.add(cursor)
    have = [n for n in names if n in listed]
    absent = [n for n in names if n not in listed]
    if not absent:
        return _told("ok", "连得上，密钥认，填的型号名清单里都有。" if names else "连得上，密钥认。这条连接还没有型号。", have)
    short = "" if ended else "清单太长，只看了前面一部分。"
    return _told("missing", f"连得上，密钥认。清单里没有 {'、'.join(absent)}。{short}有的服务不列全，这只是提示；型号名照你填的发。", have, absent)


def _told(state: str, words: str, found: list[str] | None = None, absent: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "words": words, "found": found or [], "absent": absent or []}


def _path(fact: dict[str, Any], cursor: str | None) -> str:
    protocol, root = fact["protocol"], urlsplit(fact["base"]).path
    first, more = {"anthropic": ("?limit=1000", "&after_id="), "gemini": ("?pageSize=1000", "&pageToken=")}.get(protocol, ("", "?after="))
    return f"{root}/models{first}" + ("" if cursor is None else more + quote(cursor, safe=""))


def _page(protocol: str, told: Any) -> tuple[set[str], str | None]:
    """这一页的型号名，和下一页的记号（没有下一页是空）。样子不对的抛错。"""
    rows = told["models" if protocol == "gemini" else "data"]
    if not isinstance(rows, list):
        raise ValueError
    names = [row["name" if protocol == "gemini" else "id"] for row in rows]
    if not all(isinstance(n, str) for n in names):
        raise ValueError
    if protocol == "gemini":
        cursor = told.get("nextPageToken") or None
        names = [n.removeprefix("models/") for n in names]
    else:
        cursor = told["last_id"] if told.get("has_more") is True else None
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError
    return set(names), cursor


def _trouble(protocol: str, answer: readonly.Answer) -> dict[str, Any] | None:
    status = answer.status
    if status is None:
        if answer.kind in _NOT_WHOLE:
            return _told("odd", f"连上了，可是回话收不成样（{answer.words}）。请核对接口地址。")
        return _told("network", f"网络不通：{answer.words}。请检查网络和接口地址。")
    if status == 200:
        return None
    # Gemini 的密钥不对回的是 400
    if status in (401, 403) or (protocol == "gemini" and status == 400 and (b"API_KEY_INVALID" in answer.body or b"API key not valid" in answer.body)):
        return _told("key", f"服务商不认这个密钥，或者它没有权限（状态 {status}）。")
    if status in (404, 405, 501):
        return _told("unsupported", f"这个服务没有列型号的接口（状态 {status}），无法检测，不等于连接是坏的。接口地址写错了也会这样。")
    if status == 429 or status >= 500:
        return _told("busy", f"服务商现在忙或者出了故障（状态 {status}），这一次测不出来。")
    if 300 <= status < 400:
        return _told("odd", f"对方要求转到别的地址（状态 {status}），没有跟过去。请核对接口地址。")
    return _told("odd", f"回来的不是型号清单（状态 {status}）。请核对接口地址和协议。")
