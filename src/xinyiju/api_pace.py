"""发以前不去撞对方的每分钟额度。撞上了（429）照旧占着额停下问读者，这里只是尽量不撞。

同一进程里同一条连接（连接号＋地址）共用一个小闸，主线和各帮手都走它。记的东西只在内存里，不跨进程：
对方每次回话带的限流标头、还在外面没回来的几件大约要用多少。没有标头的服务什么也不拦。

标头的名字和写法是凭记忆写的，没有逐条对过真实回话，都**待真验**：
- anthropic：anthropic-ratelimit-{requests,tokens,input-tokens,output-tokens}-{limit,remaining,reset}，reset 是 RFC3339 时刻；
- openai 及兼容：x-ratelimit-{limit,remaining,reset}-{requests,tokens}，reset 是 “1s”“6m0s”“20ms” 这种时长；
- 两家和别家：429 带的 retry-after（秒数）。
缺的、读不懂的、荒唐的（要等十分钟以上）一律当没有。额度按型号分开记（两家都是按型号算的，待真验）。
"""

from __future__ import annotations

import itertools
import re
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable

KINDS = ("requests", "tokens", "input_tokens", "output_tokens")
LONGEST_WAIT = 65.0  # 等额度至多这么久，过了照发
ABSURD = 600.0  # 说要等这么久以上的，当作没说
LONGEST_TOLD = 300.0  # 对方说几时以后再来，至多照等这么久：和没受理的等待上限是同一个数
STEP = 0.5  # 等的时候隔这么久看一次书停没停
WAITING, WAITED = "rate_wait", "rate_wait_over"  # 记在书里，让另一个进程看进度时说得出在等
WIRE = "wire_facts"  # 这一次发送断在哪一步、收了多少，和账分开记；看账的人用，不参与准不准发
LIMITED = "rate_limited"  # 吃到 429 时对方说了几时以后再来，记下：读者点继续是另一个进程

_DURATION = re.compile(r"(?:([0-9]+)h)?(?:([0-9]+)m(?!s))?(?:([0-9]+(?:\.[0-9]+)?)s)?(?:([0-9]+(?:\.[0-9]+)?)ms)?")
_NUMBER = re.compile(r"[0-9]{1,12}")


def _count(value: Any) -> int | None:
    return int(value) if isinstance(value, str) and _NUMBER.fullmatch(value.strip()) else None


def _duration(value: Any) -> float | None:
    found = _DURATION.fullmatch(value.strip()) if isinstance(value, str) else None
    if found is None or not any(found.groups()):
        return None
    hours, minutes, seconds, millis = (float(g or 0) for g in found.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _until(value: Any, server_now: float) -> float | None:
    """RFC3339 时刻离对方的“现在”还有几秒。"""
    try:
        at = datetime.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        return None
    return at.timestamp() - server_now if at.tzinfo else None


def _sane(seconds: float | None) -> float | None:
    return max(seconds, 0.0) if seconds is not None and -ABSURD <= seconds <= ABSURD else None


def read_headers(protocol: str, headers: dict[str, str], now: float) -> tuple[dict[str, tuple[int, float, int | None]], float | None]:
    """（各种额度：余量、几时回满、总量），对方要的 retry-after 秒数。"""
    low = {str(k).lower(): v for k, v in headers.items()}
    server_now = now
    try:  # 对方报了自己的钟点的照它算，本机钟不准也不误事
        server_now = parsedate_to_datetime(low["date"]).timestamp()
    except (KeyError, TypeError, ValueError):
        pass
    found: dict[str, tuple[int, float, int | None]] = {}
    for kind in KINDS:
        if protocol == "anthropic":
            name = f"anthropic-ratelimit-{kind.replace('_', '-')}-"
            left, limit, reset = low.get(name + "remaining"), low.get(name + "limit"), _sane(_until(low.get(name + "reset"), server_now))
        elif protocol == "openai":
            left, limit = low.get(f"x-ratelimit-remaining-{kind}"), low.get(f"x-ratelimit-limit-{kind}")
            reset = _sane(_duration(low.get(f"x-ratelimit-reset-{kind}")))
        else:
            continue
        if _count(left) is not None and reset is not None:
            found[kind] = (_count(left), now + reset, _count(limit))
    retry = None
    if re.fullmatch(r"[0-9]{1,4}(\.[0-9]+)?", str(low.get("retry-after", "")).strip()):
        retry = _sane(float(low["retry-after"]))
    return found, retry


class Gate:
    """一条连接的小闸。admit 放一件出去并记着它大约要用多少；done 在它回来（或者没回来）时调一次。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tickets = itertools.count(1)
        self._out: dict[int, tuple[str, dict[str, int], int]] = {}  # 型号、预计用量、发前已收到几件回话
        self._replies: dict[str, int] = {}
        self._left: dict[str, dict[str, tuple[int, float, int | None]]] = {}  # 型号 → 对方最近说的
        self._heard = False  # 收到过回话没有
        self._not_before = 0.0

    def hold_until(self, at: float) -> None:
        with self._lock:
            self._not_before = max(self._not_before, at)

    def _delay(self, model: str, need: dict[str, int], now: float) -> tuple[str, float] | None:
        """现在该不该等：交回（为什么，还要几秒）；能发交回空。拿着锁调。"""
        if self._not_before > now:
            return "told", self._not_before - now
        if not self._heard and self._out:
            return "probe", STEP  # 头一件还没回话：先让它探路
        ahead = [n for m, n, _ in self._out.values() if m == model]
        kept = self._left.get(model, {})
        for kind, (left, reset, limit) in list(kept.items()):
            if reset <= now:  # 回满了；对方没说总量的，这一种就不知道了
                if limit is None:
                    del kept[kind]
                    continue
                left, reset = limit, float("inf")
                kept[kind] = (left, reset, limit)
            if left - sum(n[kind] for n in ahead) < need[kind]:
                if reset != float("inf"):
                    return "quota", reset - now
                if ahead:  # 回满了也装不下在外的加这一件：等在外的回话
                    return "quota", STEP
        return None

    def admit(self, model: str, need: dict[str, int], *, clock: Callable[[], float], sleep: Callable[[float], None],
              stopped: Callable[[], bool], waiting: Callable[[float], None] = lambda _: None) -> int:
        """等到可以发为止，交回票号。书停了就不再等（发不发得出去由停办那道闸定）。"""
        since, told = None, False
        while True:
            halted = stopped()  # 要读书库，不拿着闸的锁读
            with self._lock:
                now = clock()
                delay = self._delay(model, need, now)
                late = since is not None and now - since >= LONGEST_WAIT
                if delay is None or (late and delay[0] == "quota") or halted:
                    ticket = next(self._tickets)
                    self._out[ticket] = (model, need, self._replies.get(model, 0))
                    return ticket
            why, seconds = delay
            if why != "probe":
                since = now if since is None else since
                if not told:
                    told = True
                    waiting(seconds)
            sleep(min(max(seconds, 0.01), STEP))

    def done(self, ticket: int, *, replied: bool, limits: dict[str, tuple[int, float, int | None]] | None = None) -> None:
        with self._lock:
            model, _, seen = self._out.pop(ticket)
            if not replied:
                return
            self._heard = True
            received = self._replies.get(model, 0)
            self._replies[model] = received + 1
            current = dict(limits or {})
            if seen != received:
                # 同型号有别件在本件出门后先回。取票顺序不能证明服务端处理顺序。
                # 重叠的回话只能收紧尚未重置的余量，不能拿迟到的高值多发一件。
                for kind, old in self._left[model].items():
                    left, reset, limit = old
                    if reset == float("inf"):  # 上一窗已过，等这一窗第一份标头
                        continue
                    n, at, cap = current.get(kind, old)
                    if limit is not None and cap is not None:
                        cap = min(limit, cap)
                    current[kind] = (min(left, n), max(reset, at), cap)
            self._left[model] = current


GATES: dict[tuple[str, str], Gate] = {}
_gates_lock = threading.Lock()


def gate_for(gates: dict[tuple[str, str], Gate], connection: str, base: str) -> Gate:
    with _gates_lock:
        return gates.setdefault((connection, base), Gate())


def waiting_count(store: Any) -> int:
    """账上在办、其实还在等对方每分钟额度的有几件。"""
    return int(store.conn.execute(
        """
        SELECT COUNT(*) FROM send_attempts a WHERE a.outcome = 'in_flight' AND (
            SELECT e.event_type FROM order_events e WHERE e.attempt_id = a.attempt_id AND e.event_type IN (?, ?)
            ORDER BY e.event_id DESC LIMIT 1) = ?
        """, (WAITING, WAITED, WAITING)).fetchone()[0])


def note(store: Any, order_id: str, attempt_id: str, event: str, detail: dict[str, Any]) -> None:
    """记一笔给别的进程看的话。记不下不耽误办事。"""
    if store is None:
        return
    try:
        with store.immediate_transaction() as conn:
            store._append_event(conn, order_id=order_id, attempt_id=attempt_id, event_type=event, detail=detail, created_at=time.time())
    except Exception:  # noqa: BLE001
        pass


_SERVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def service_id(headers: dict[str, str], in_reply: str | None, secret: str) -> tuple[str | None, str | None]:
    """对方给这一次请求的编号，和从哪里认来的；没有就是空的，绝不拿本地的发送号顶替。

    anthropic 写在 request-id，openai 及兼容写在 x-request-id；标头里没有的，认回件里带的那一个。样子怪的、夹着钥匙的不收。
    """
    low = {str(k).lower(): v for k, v in headers.items()}
    for value, source in ((low.get("request-id"), "header"), (low.get("x-request-id"), "header"), (in_reply, "reply")):
        if isinstance(value, str) and _SERVICE_ID.fullmatch(value) and not value.startswith("att_") and secret not in value:
            return value, source
    return None, None


def told_until(store: Any, connection: str, base: str) -> float:
    """书里记着的、这条连接吃 429 时对方说的“几时以后”。没有是 0。"""
    if store is None:
        return 0.0
    row = store.conn.execute(
        "SELECT MAX(json_extract(detail_json, '$.until')) FROM order_events WHERE event_type = ? "
        "AND json_extract(detail_json, '$.connection') = ? AND json_extract(detail_json, '$.base') = ?",
        (LIMITED, connection, base)).fetchone()
    return float(row[0] or 0.0)
