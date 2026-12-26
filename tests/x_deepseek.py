"""真连接的测试共用：假钥匙、不联网的假传输、照 DeepSeek 文档写的假回件。不含用例。"""

from __future__ import annotations

import json
import threading
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Callable

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from tests import old_link
from xinyiju import deepseek
from xinyiju.credentials import Secret

FAKE_KEY = "sk" + "-" + "fakemark0123456789abcdefFAKE"  # 虚构的；各处一找到它就是泄了钥匙
MONDAY_PEAK = datetime(2026, 12, 28, 10, 0, tzinfo=old_link.BEIJING).timestamp()
SUNDAY = datetime(2026, 12, 27, 10, 0, tzinfo=old_link.BEIJING).timestamp()


def reply(content: Any = "{}", *, prompt: int = 100, hit: int = 0, output: int = 50, finish: str = "stop", **over: Any) -> bytes:
    """一份样子齐全的回件；over 换掉顶层的哪几项，给 None 就去掉那一项。"""
    body = {
        "id": "ds-1", "object": "chat.completion", "created": 1, "model": "deepseek-flash", "system_fingerprint": "fp",
        "choices": [{"index": 0, "finish_reason": finish, "logprobs": None, "message": {
            "role": "assistant", "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output,
                  "prompt_tokens_details": {"cached_tokens": hit, "prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": prompt - hit}},
        **over}
    return json.dumps({k: v for k, v in body.items() if v is not None}, ensure_ascii=False).encode("utf-8")


_DEFAULT_ERROR_TYPE = {
    408: "request_timeout_before_accept",
    429: "rate_limit_error",
    503: "server_overloaded",
}


def refusal(status: int, *, error_type: str | None = None, message: str | None = None) -> tuple[int, bytes]:
    kind = error_type if error_type is not None else _DEFAULT_ERROR_TYPE.get(status, "x")
    msg = message if message is not None else f"原话里带着 {FAKE_KEY}"
    return status, json.dumps({"error": {"message": msg, "type": kind}}).encode()


class FakeWire:
    """假传输：记下每次写出去的头和正文，照剧本交回。

    script 每项是（状态，正文）、要抛的异常，或者收到请求内容再现答的函数；用完了就用 answer。
    """

    def __init__(self, *script: Any, answer: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self.script, self.answer = list(script), answer
        self.sent: list[dict[str, Any]] = []  # 真正写出去的：headers、body
        self.opened = 0
        self.before_begin: Callable[[], None] = lambda: None  # 连好了、还没进闸写头
        self.before_read: Callable[[], None] = lambda: None  # 写完了、还在等回件
        self.fail_open: Exception | None = None
        self.lock = threading.Lock()

    def open(self) -> "_FakeLink":
        self.opened += 1
        if self.fail_open is not None:
            raise self.fail_open
        self.before_begin()
        return _FakeLink(self)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(s["body"]) for s in self.sent]


class _FakeLink:
    def __init__(self, wire: FakeWire) -> None:
        self.wire, self.now = wire, {"headers": None, "body": b""}

    def begin(self, headers: dict[str, str]) -> None:
        self.now["headers"] = headers
        self.wire.sent.append(self.now)

    def write(self, body: bytes) -> None:
        self.now["body"] = body

    def read(self, seconds: float) -> tuple[int, bytes]:
        self.wire.before_read()
        step = self.wire.script.pop(0) if self.wire.script else self.wire.answer
        if callable(step):
            step = step(json.loads(self.now["body"]))
        if isinstance(step, Exception):
            raise step
        return (200, step) if isinstance(step, bytes) else step

    def close(self) -> None:
        pass


def connector(wire: FakeWire, *, key: str | None = FAKE_KEY, at: float = SUNDAY) -> old_link.DeepSeekConnector:
    return old_link.DeepSeekConnector(key=lambda: Secret(key) if key else None, transport=wire, clock=lambda: at)


def asked(body: dict[str, Any]) -> dict[str, Any]:
    """从请求正文里取回这次要办的单位和材料。"""
    content = body["messages"][1]["content"]
    text = content if isinstance(content, str) else content[0]["text"]
    return json.loads(text.split("\n", 1)[1].split("\n\n上一次交回的", 1)[0])


__all__ = ["FAKE_KEY", "FakeWire", "asked", "connector", "nullcontext", "refusal", "reply"]
