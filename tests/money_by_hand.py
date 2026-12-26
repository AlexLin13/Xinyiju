"""金额保护测试共用：另写一份手算的账，和搭书的几样。不含用例。

手算只认两头的原件：假传输实收的请求字节、书库里存着的供应商原始用量。不调 money_guard 里任何算钱的函数，
也不看它记下的占额。口径：每一项向上取整到纳元；占额乘 1.1，写明 global 的结清按 1。
"""

from __future__ import annotations

import json
import math
from fractions import Fraction
from typing import Any

PRICE = {"input": "4", "output": "20", "cache_read": "0.20", "cache_write": "5", "cache_write_1h": "8"}


def up(tokens: int, price: str, times: str = "1") -> int:
    """几个 Token × 每百万几块 × 附加系数，向上取整到纳元。"""
    return math.ceil(Fraction(tokens) * Fraction(price) / 1_000_000 * Fraction(times) * 1_000_000_000)


def system_of(body: dict[str, Any]) -> str:
    """说明的字；带缓存断点的写成一块，字还是那些字。"""
    system = body["system"]
    return system if isinstance(system, str) else "".join(b["text"] for b in system)


def bounds(sent: dict[str, Any]) -> tuple[int, int]:
    """照实收的那一次 Anthropic 请求手算：文字每个字节一个 Token，另加 2048 和每段 64；写回来的照请求里的封顶。"""
    body = json.loads(sent["body"])
    texts = [system_of(body), *(m["content"] for m in body["messages"])]
    return sum(len(t.encode("utf-8")) for t in texts) + 2048 + 64, body["max_tokens"]


def held(sent: dict[str, Any], price: dict[str, str] = PRICE) -> int:
    """这一件最坏几纳元：输入全按四档里最贵的，输出按输出价，都乘 1.1。"""
    put, back = bounds(sent)
    dear = max((price[k] for k in ("input", "cache_read", "cache_write", "cache_write_1h")), key=Fraction)
    return up(put, dear, "1.1") + up(back, price["output"], "1.1")


def settled(usage: dict[str, Any], price: dict[str, str] = PRICE) -> int:
    """照供应商原样报的用量结：缓存写没写期限的按一小时那一档。"""
    times = "1" if usage.get("inference_geo") == "global" else "1.1"
    write, split = usage.get("cache_creation_input_tokens") or 0, usage.get("cache_creation")
    hour = split["ephemeral_1h_input_tokens"] if split else write
    return (up(usage["input_tokens"], price["input"], times) + up(usage.get("cache_read_input_tokens") or 0, price["cache_read"], times)
            + up(write - hour, price["cache_write"], times) + up(hour, price["cache_write_1h"], times) + up(usage["output_tokens"], price["output"], times))


def book(store: Any, wire: Any, price: dict[str, str] = PRICE) -> tuple[int, int]:
    """整本：（已结，占着的）。发送记录照先后和假传输实收的一件对一件；放掉的没有上过线，跳过。"""
    rows = store.conn.execute("SELECT accounting_state, cost_estimated, raw_response_json FROM send_attempts ORDER BY rowid").fetchall()
    rows = [r for r in rows if r[0] != "released"]
    assert len(rows) <= len(wire.sent), (len(rows), len(wire.sent))
    spent = kept = 0
    for (state, estimated, raw), sent in zip(rows, wire.sent):
        if state == "settled" and not estimated:
            spent += settled(json.loads(raw)["usage"]["原始"], price)
        else:
            kept += held(sent, price)
    return spent, kept


def usage(**over: Any) -> str:
    """官方回件里的用量，照真件的样子写。"""
    made = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 200,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}, "output_tokens_details": {"thinking_tokens": 40},
            "service_tier": "standard", "speed": "standard", "inference_geo": "global", **over}
    return json.dumps({k: v for k, v in made.items() if v is not ...})
