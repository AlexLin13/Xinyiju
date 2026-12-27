"""统一连接口子与假连接。

这里只有统一口子和假连接；真连接在 deepseek.py。都不读取任何环境变量里的钥匙。
假连接独立记录自己实收的每次请求、交回的每份回件、给定用量和收费，好拿来和程序自己的总账对账。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .registry import PROCESS_REGISTRY, ProcessRegistry, WorkUnit


def _safe_json_dumps(obj: Any, *, sort_keys: bool = False) -> str:
    """UTF-8 安全序列化：含孤立代理项字符时自动回退 ensure_ascii=True，避免 SQLite 抛 UnicodeEncodeError。"""
    text = json.dumps(obj, ensure_ascii=False, sort_keys=sort_keys)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return json.dumps(obj, ensure_ascii=True, sort_keys=sort_keys)


def _safe_sqlite_text(text: str) -> str:
    """将含孤立代理项的字符串转为可落入 SQLite TEXT 列的无损转义表示。"""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


NOW, PROBE, BATCH = "即时", "探路", "批处理"  # 探路的那一件也是即时办，只是缓存照批里的写法带，好让后面整批读得到


@dataclass(frozen=True)
class ConnectorRequest:
    """程序经由统一连接口子发出的请求（不含任何环境变量钥匙与内部依据快照）。"""

    attempt_id: str
    order_id: str
    connector_name: str
    model_name: str
    process_name: str
    attempt_reason: str
    units: list[WorkUnit]
    format_instructions: str
    feedback: str | None = None
    step_no: int = 1
    step_context: dict[str, Any] = field(default_factory=dict)
    # 仅三种基础测试用的假工序对外附带 required_markers；七道正式工序一律不发
    include_required_markers: bool | None = None
    # 本地派发信息，不进 to_payload_dict。收件闸只包住实收，等待回件时不占书库写锁。
    round_no: int | None = None
    way: str = NOW  # 怎样办，见下面三种；也是本地的事，不进 to_payload_dict
    _receipt_gate: AbstractContextManager[None] | None = field(default=None, repr=False, compare=False)

    def wire_units_dicts(self) -> list[dict[str, Any]]:
        include_rm = (
            self.include_required_markers
            if self.include_required_markers is not None
            else self.process_name in ("itemized", "findings", "whole")
        )
        return [u.to_wire_dict(include_required_markers=include_rm) for u in self.units]

    def to_payload_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "order_id": self.order_id,
            "connector_name": self.connector_name,
            "model_name": self.model_name,
            "process_name": self.process_name,
            "attempt_reason": self.attempt_reason,
            "step_no": self.step_no,
            "step_context": self.step_context,
            "units": self.wire_units_dicts(),
            "format_instructions": self.format_instructions,
            "feedback": self.feedback,
        }


@dataclass(frozen=True)
class ConnectorResponse:
    """连接返回的统一响应结构。

    status 取值：
      - "ok": 已受理并交回回件（可能正常、可能形式坏件、可能截断、可能拒答）
      - "not_accepted": 对方明说没受理（如限流太忙、临时断连）
      - "connector_unavailable": 确认这条连接不可用（如钥匙无效、无权限）
      - "no_response": 已发出但无回音 / 无法确认对方是否受理
    """

    attempt_id: str
    status: str
    raw_text: str = ""
    truncated: bool = False
    refused: bool = False
    usage: dict[str, Any] | None = None
    actual_cost_micros: int | None = None
    provider_request_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "status": self.status,
            "raw_text": self.raw_text,
            "truncated": self.truncated,
            "refused": self.refused,
            "usage": self.usage,
            "actual_cost_micros": self.actual_cost_micros,
            "provider_request_id": self.provider_request_id,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConnectorResponse":
        return cls(
            attempt_id=str(data["attempt_id"]),
            status=str(data["status"]),
            raw_text=str(data.get("raw_text") or ""),
            truncated=bool(data.get("truncated", False)),
            refused=bool(data.get("refused", False)),
            usage=data.get("usage"),
            actual_cost_micros=(
                int(data["actual_cost_micros"])
                if data.get("actual_cost_micros") is not None
                else None
            ),
            provider_request_id=data.get("provider_request_id"),
            error_code=data.get("error_code"),
            error_message=data.get("error_message"),
        )


@dataclass(frozen=True)
class ConnectorQueryResult:
    """针对结果不明发送或缺失费用发送的查询结果。

    state 取值：
      - "unknown": 查不到对方是否办理
      - "completed": 查明对方实际已经办理，附带回件（含用量收费）
      - "not_accepted": 查明对方确定没有受理
      - "cost_resolved": 查明先前缺失的实花费用（用于更正按最高费用落的账）
    """

    attempt_id: str
    state: str
    response: ConnectorResponse | None = None
    resolved_cost_micros: int | None = None
    resolved_usage: dict[str, Any] | None = None


@dataclass(frozen=True)
class ModelLimits:
    """一个型号装得下多少、最多交回多少、能不能看图。"""

    context_tokens: int
    max_output_tokens: int
    sees_images: bool


@dataclass(frozen=True)
class Bound:
    """这一次发送的上界：输入至多几个 token，输出封顶几个，最坏花多少（微元）。占额照它占。"""

    input_tokens: int
    output_tokens: int
    cost_micros: int
    cache: dict[str, Any] | None = None  # 这一件带缓存断点的话，过闸时要一起记下的，见 cache_policy
    body_bytes: int = field(default=0, compare=False)  # 请求正文至多几个字节：只拿来切批，不管占额，也不算同不同


class CannotSend(Exception):
    """这一件现在发不出去，还没有占额，也没有发。话是说给读者听的：差在哪里、怎么办；不带钥匙和本机路径。"""


def refusal(limits: ModelLimits, *, input_tokens: int, output_tokens: int, images: int, least_tokens: int = 0) -> tuple[str, str] | None:
    """装得下、看得了、写得完就交回空，不然交回（哪一种，差多少、怎么办）。纯计算，报价时预先算和领活时过闸用同一处。

    output_tokens 是给回件留多少（封顶到型号上限），least_tokens 是照件数少说也要写多少：它过了上限，发了也只能截断。
    """
    if images and not limits.sees_images:
        return "图片", f"这一步要看 {images} 张原页图，选的型号不能看图。请改用能看图的型号"
    if output_tokens > limits.max_output_tokens:
        return "输出", f"这一步要留 {output_tokens} 个 token 给回件，型号一次最多交回 {limits.max_output_tokens} 个。请换一个型号"
    over = input_tokens + output_tokens - limits.context_tokens
    if over > 0:
        return "总长", (f"这一步的材料约 {input_tokens} 个 token，加上回件要留的 {output_tokens} 个，"
                      f"超出型号一次能装的 {limits.context_tokens} 个，多了约 {over} 个。请缩小这次办的页的范围，或者换一个装得更多的型号")
    if least_tokens > limits.max_output_tokens:
        return "最低写量", (f"这一步照件数算，回件少说要写约 {least_tokens} 个 token，型号一次最多交回 {limits.max_output_tokens} 个，写不下，"
                        "发了也只会半截断掉、钱照付。请缩小这次办的页的范围，或者换一个写得更多的型号")
    return None


def capacity_problem(limits: ModelLimits, **sizes: int) -> str | None:
    """同上，只要说给读者听的那句话。"""
    found = refusal(limits, **sizes)
    return None if found is None else found[1]


class ModelConnector(ABC):
    """真连接与假连接共用的唯一抽象口子。"""

    @property
    @abstractmethod
    def name(self) -> str:
        """连接唯一名称。"""

    @abstractmethod
    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        """发出一次模型请求。"""

    def send_guarded(self, request: ConnectorRequest, gate: AbstractContextManager[None]) -> ConnectorResponse:
        """同步连接的保守默认值。能区分实收和慢回的连接应在实收后立即放开闸。"""
        with gate:
            return self.send(request)

    def version(self, model: str) -> dict[str, Any] | None:
        """这个型号照的是哪一版服务资料；没有这一说的交回空。"""
        return None

    def refuses(self, model: str) -> str:
        """不看是哪一件，这个型号签过的资料现在就不作数的，说为什么；能发是空的。只看，不要钥匙。"""
        return ""

    def batch(self, model: str) -> BatchLink | None:
        """这个型号的批处理；没有、资料没有写明有、这一版还没有适配的，都是空。"""
        return None

    def batch_why_not(self, model: str) -> str:
        """为什么不能走批处理；能是空的。"""
        return "这条连接没有批处理"

    def batch_rules(self, model: str) -> dict[str, int | None]:
        """一批最多几条、多少字节，同时最多几批，排队的 Token 和条数额度。空的是不知道。"""
        return {}

    def batch_line(self, request: ConnectorRequest, key: str) -> bytes:
        """请求文件里的一行，和即时发的是同一份正文。"""
        raise CannotSend(self.batch_why_not(request.model_name))

    def batch_reply(self, attempt_id: str, model: str, data: bytes) -> ConnectorResponse:
        """批里的一份原样回件，照即时回件同一套核法认；价照过闸时记下的提交记录。"""
        raise NotImplementedError

    @abstractmethod
    def query(
        self, attempt_id: str, provider_request_id: str | None = None
    ) -> ConnectorQueryResult:
        """查明某次结果不明或未出账发送的真实状态。"""

    def poll_late_responses(self) -> list[ConnectorResponse]:
        """提取已送达的迟件或重复回件（默认空列表）。"""
        return []

    can_twin = False  # 能不能同时发几件

    def twin(self, store: Any) -> "ModelConnector":
        """同时发几件时，另一条线用的同一条连接；store 是那条线自己打开的书库。在那条线里调。"""
        raise NotImplementedError

    def limits(self, model: str) -> ModelLimits | None:
        """型号的能力；不知道的（假连接）交回空。"""
        return None

    def service(self, model: str) -> dict[str, Any] | None:
        """这个型号此刻的服务说明（地址、协议、容量、怎样装信），过闸时一并记下；没有的（假连接）交回空。不带钥匙。"""
        return None

    def rates(self, model: str) -> dict[str, Any] | None:
        """此刻填着的价。金额保护过闸时拿它和签定的比；没有价的（假连接）交回空。"""
        return None

    def bound(self, request: ConnectorRequest) -> Bound | None:
        """这一次发送的上界。交回空的照单子上写的最高费用占额；发不出去、算不出上界的抛 CannotSend。"""
        return None

    def measure(self, request: ConnectorRequest) -> Bound | None:
        """同一次发送的上界，只算，不要钥匙：给读者看补发要另占多少。算法和 bound 是同一套。"""
        return None

    def reissue_question(self, reserved_micros: int, why: str) -> str | None:
        """结果不明又查不到，等到了上限能不能自动补发。能就交回空；要读者点头的，交回问他的话。"""
        return None


@dataclass(frozen=True)
class BatchLook:
    """问一批现在怎样。state：running 还没有结果；ended 有了结局；missing 完整查过、对方那里没有；unreachable 这一次没问到，什么也说明不了。

    how 是结局：done、failed、cancelled、expired；where 是到哪里取结果，只有转接自己看得懂；free 是没有结果的件，对方写明不收费。
    """

    state: str
    remote_id: str | None = None
    told: str = ""
    how: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    where: dict[str, Any] = field(default_factory=dict)
    free: bool = False
    words: str = ""


@dataclass(frozen=True)
class BatchLine:
    """结果里的一条，只认编号，次序不作数。kind：reply 有回件，data 是原样；failed 对方明说这一条出了错；undone 因取消、过期没有办。"""

    key: str
    kind: str
    data: bytes = b""
    words: str = ""
    free: bool = False


@dataclass(frozen=True)
class BatchSent:
    """交一批的结果。state：submitted 对方给了编号；refused 对方明说没收；unsent 建批的请求没有送出去；unsure 送出去以后说不清。"""

    state: str
    remote_id: str | None = None
    told: str = ""
    words: str = ""


class BatchHalted(Exception):
    """写请求、上传的半路上书停了。还没有建批，什么也没有交出去。"""


class BatchLink(ABC):
    """一家服务的批处理：交、查、取、取消四个动作。核心只认这四个，按编号入账，不知道对面是哪一家。note 是 batches 表里那一行。"""

    @abstractmethod
    def submit(self, batch_id: str, path: Path, count: int, *, go: Any, stopped: Any, wrote: Any) -> BatchSent:
        """path 是逐行写好的请求。要上传的先上传，断了可以重传；建批以前调 go()，它交回假就不建。请求写出去以后调 wrote()。

        batch_id 要让对方记着，回头找得到：查不到编号时凭它认。上传和建批都不许把停着的书再往下送，等的时候问 stopped()。
        """

    @abstractmethod
    def look(self, note: Any) -> BatchLook:
        """note 没有对方编号的，照本地编号去找；找全了都没有才能说 missing。"""

    @abstractmethod
    def results(self, note: Any, look: BatchLook) -> list[BatchLine] | None:
        """取回全部结果；没取全的交回空，下次再取。"""

    @abstractmethod
    def cancel(self, note: Any) -> str:
        """叫对方取消。交回空是对方收到了，不然是为什么没有取消成。"""


class ConnectorNotSelectedError(Exception):
    """请求了非本书点名连接或未注册连接时抛出。"""


class ConnectorRegistry:
    """连接容器：只返回本书明确点名的那一条连接，绝不擅自切换备用连接，不读环境变量钥匙。"""

    def __init__(self, connectors: dict[str, ModelConnector] | None = None) -> None:
        self._connectors: dict[str, ModelConnector] = {}
        if connectors:
            for conn in connectors.values():
                self.register(conn)

    def register(self, connector: ModelConnector) -> None:
        if connector.name in self._connectors:
            raise ValueError(f"连接 {connector.name!r} 已存在")
        self._connectors[connector.name] = connector

    def get_selected(self, expected_name: str, requested_name: str) -> ModelConnector:
        if requested_name != expected_name:
            raise ConnectorNotSelectedError(
                f"禁止改用未点名的连接：本书点名 {expected_name!r}，但请求了 {requested_name!r}"
            )
        if expected_name not in self._connectors:
            raise ConnectorNotSelectedError(f"找不到点名的连接：{expected_name!r}")
        return self._connectors[expected_name]

    def get(self, name: str) -> ModelConnector | None:
        return self._connectors.get(name)


@dataclass(frozen=True)
class FakeScriptStep:
    """假连接的一步可编排响应剧本（手写，用于单进程和跨进程测试）。"""

    status: str = "ok"  # ok | not_accepted | connector_unavailable | no_response
    raw_text: str = ""
    truncated: bool = False
    refused: bool = False
    usage: dict[str, Any] | None = None
    actual_cost_micros: int | None = 100_000
    error_code: str | None = None
    error_message: str | None = None
    # 查询结果编排：若本步进入 no_response（或强杀前已受理），query() 时的返回策略
    query_state: str = "unknown"  # unknown | completed | not_accepted
    query_raw_text: str = ""
    query_cost_micros: int | None = None
    query_usage: dict[str, Any] | None = None
    # 若发送返回 ok 但缺少费用数字，日后查明实际收费的数字
    delayed_resolved_cost_micros: int | None = None
    # 跨进程/并发测试压件门闩：收到请求后写入 entered_signal_path，阻塞直到 release_signal_path 出现
    entered_signal_path: str | None = None
    release_signal_path: str | None = None
    hold_timeout_seconds: float = 15.0
    # 故障注入：假连接已受理并记录到独立账本后，在返回给被考程序前立即强制退出进程
    crash_before_returning: bool = False
    # 若需把本次回件作为后续迟件送达，可给一个标签便于测试查找
    label: str = "handwritten_step"
    # 可选过滤条件：仅匹配指定 order_id 或 attempt_reason（None 表示匹配任意下一个请求）
    match_order_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "raw_text": self.raw_text,
            "truncated": self.truncated,
            "refused": self.refused,
            "usage": self.usage,
            "actual_cost_micros": self.actual_cost_micros,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "query_state": self.query_state,
            "query_raw_text": self.query_raw_text,
            "query_cost_micros": self.query_cost_micros,
            "query_usage": self.query_usage,
            "delayed_resolved_cost_micros": self.delayed_resolved_cost_micros,
            "entered_signal_path": self.entered_signal_path,
            "release_signal_path": self.release_signal_path,
            "hold_timeout_seconds": self.hold_timeout_seconds,
            "crash_before_returning": self.crash_before_returning,
            "label": self.label,
            "match_order_id": self.match_order_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FakeScriptStep":
        return cls(
            status=str(data.get("status", "ok")),
            raw_text=str(data.get("raw_text", "")),
            truncated=bool(data.get("truncated", False)),
            refused=bool(data.get("refused", False)),
            usage=data.get("usage"),
            actual_cost_micros=(
                int(data["actual_cost_micros"])
                if data.get("actual_cost_micros") is not None
                else None
            ),
            error_code=data.get("error_code"),
            error_message=data.get("error_message"),
            query_state=str(data.get("query_state", "unknown")),
            query_raw_text=str(data.get("query_raw_text", "")),
            query_cost_micros=(
                int(data["query_cost_micros"])
                if data.get("query_cost_micros") is not None
                else None
            ),
            query_usage=data.get("query_usage"),
            delayed_resolved_cost_micros=(
                int(data["delayed_resolved_cost_micros"])
                if data.get("delayed_resolved_cost_micros") is not None
                else None
            ),
            entered_signal_path=data.get("entered_signal_path"),
            release_signal_path=data.get("release_signal_path"),
            hold_timeout_seconds=float(data.get("hold_timeout_seconds", 15.0)),
            crash_before_returning=bool(data.get("crash_before_returning", False)),
            label=str(data.get("label", "handwritten_step")),
            match_order_id=data.get("match_order_id"),
        )


_FAKE_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS fake_received_requests (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_name TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    process_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    attempt_reason TEXT NOT NULL,
    sent_units_json TEXT NOT NULL,
    feedback TEXT,
    request_payload_json TEXT NOT NULL,
    received_at REAL NOT NULL,
    response_status TEXT NOT NULL,
    accepted INTEGER NOT NULL,
    raw_text TEXT NOT NULL,
    truncated INTEGER NOT NULL,
    refused INTEGER NOT NULL,
    usage_json TEXT,
    billed_cost_micros INTEGER,
    final_cost_micros INTEGER,
    provider_request_id TEXT NOT NULL,
    query_state TEXT NOT NULL,
    query_raw_text TEXT NOT NULL,
    query_cost_micros INTEGER,
    query_usage_json TEXT,
    script_label TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fake_script_queue (
    step_id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_name TEXT NOT NULL,
    match_order_id TEXT,
    step_json TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fake_late_queue (
    late_id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_name TEXT NOT NULL,
    response_json TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fake_query_log (
    qseq INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_name TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    provider_request_id TEXT,
    queried_at REAL NOT NULL
);
"""


class FakeConnector(ModelConnector):
    """独立记账的假连接（支持跨进程共享同一独立收件账本与剧本队列）。"""

    def __init__(
        self,
        name: str,
        *,
        ledger_db_path: Path | str | None = None,
        registry: ProcessRegistry = PROCESS_REGISTRY,
        default_cost_micros: int = 100_000,
    ) -> None:
        self._name = name
        self._registry = registry
        self._default_cost_micros = default_cost_micros
        self._ledger_db_path = Path(ledger_db_path) if ledger_db_path is not None else None
        if self._ledger_db_path is not None:
            self._ledger_db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._ledger_db_path), timeout=15.0, isolation_level=None)
        else:
            conn = sqlite3.connect(":memory:", timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        if self._ledger_db_path is not None:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.executescript(_FAKE_LEDGER_SCHEMA)
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        self._conn = conn

    @property
    def name(self) -> str:
        return self._name

    @property
    def can_twin(self) -> bool:
        """账本在盘上的，另一条线打开同一份；只在内存里的不行。"""
        return self._ledger_db_path is not None

    def twin(self, store: Any) -> "FakeConnector":
        return type(self)(self._name, ledger_db_path=self._ledger_db_path, registry=self._registry, default_cost_micros=self._default_cost_micros)

    def close(self) -> None:
        self._conn.close()

    def enqueue(self, *steps: FakeScriptStep) -> None:
        """按顺序添加假连接响应剧本。"""
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            for step in steps:
                self._conn.execute(
                    """
                    INSERT INTO fake_script_queue (connector_name, match_order_id, step_json, consumed)
                    VALUES (?, ?, ?, 0)
                    """,
                    (
                        self._name,
                        step.match_order_id,
                        _safe_json_dumps(step.to_dict()),
                    ),
                )
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def enqueue_late_response(self, response: ConnectorResponse) -> None:
        """投递一份迟件或重复回件，将在下次 poll_late_responses() 或显式送达时交付给程序。"""
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            self._conn.execute(
                """
                INSERT INTO fake_late_queue (connector_name, response_json, delivered)
                VALUES (?, ?, 0)
                """,
                (self._name, _safe_json_dumps(response.to_dict())),
            )
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def update_query_result(
        self,
        attempt_id: str,
        *,
        query_state: str,
        query_raw_text: str = "",
        query_cost_micros: int | None = None,
        query_usage: dict[str, Any] | None = None,
        final_cost_micros: int | None = None,
    ) -> None:
        """测试中动态更新某次已收请求的查询状态（如后来查明对方已办结或查明实际收费）。"""
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            self._conn.execute(
                """
                UPDATE fake_received_requests
                SET query_state = ?,
                    query_raw_text = ?,
                    query_cost_micros = ?,
                    query_usage_json = ?,
                    final_cost_micros = COALESCE(?, final_cost_micros)
                WHERE connector_name = ? AND attempt_id = ?
                """,
                (
                    query_state,
                    _safe_sqlite_text(query_raw_text),
                    query_cost_micros,
                    _safe_json_dumps(query_usage) if query_usage is not None else None,
                    final_cost_micros,
                    self._name,
                    attempt_id,
                ),
            )
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def _pop_next_step(self, order_id: str) -> FakeScriptStep | None:
        # 先找精确匹配 order_id 的未消费剧本，再找通用未消费剧本
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            row = self._conn.execute(
                """
                SELECT step_id, step_json FROM fake_script_queue
                WHERE connector_name = ? AND consumed = 0 AND match_order_id = ?
                ORDER BY step_id ASC LIMIT 1
                """,
                (self._name, order_id),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    """
                    SELECT step_id, step_json FROM fake_script_queue
                    WHERE connector_name = ? AND consumed = 0 AND match_order_id IS NULL
                    ORDER BY step_id ASC LIMIT 1
                    """,
                    (self._name,),
                ).fetchone()
            if row is None:
                self._conn.execute("COMMIT;")
                return None
            self._conn.execute(
                "UPDATE fake_script_queue SET consumed = 1 WHERE step_id = ?",
                (row["step_id"],),
            )
            self._conn.execute("COMMIT;")
            return FakeScriptStep.from_dict(json.loads(row["step_json"]))
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    def _build_default_good_text(self, request: ConnectorRequest) -> str:
        """从同一工序登记处生成默认手写合规回件（用于未排剧本的正常请求，不在本处硬编码字段名）。"""
        return self._registry.build_default_good_response(
            request.process_name,
            request.units,
            step_no=request.step_no,
            step_context=request.step_context,
        )

    def send_guarded(self, request: ConnectorRequest, gate: AbstractContextManager[None]) -> ConnectorResponse:
        return self.send(replace(request, _receipt_gate=gate))

    def _record_receipt(self, request: ConnectorRequest) -> tuple[FakeScriptStep, str]:
        step = self._pop_next_step(request.order_id)
        if step is None:
            raw_text = self._build_default_good_text(request)
            step = FakeScriptStep(
                status="ok",
                raw_text=raw_text,
                usage={"prompt_tokens": 100, "completion_tokens": 50},
                actual_cost_micros=self._default_cost_micros,
                label="default_handwritten_ok",
            )
        elif step.status == "ok" and step.raw_text == "__AUTO_GOOD__":
            step = FakeScriptStep(
                **{
                    **step.to_dict(),
                    "raw_text": self._build_default_good_text(request),
                }
            )

        provider_req_id = f"fake_{self._name}_{request.attempt_id}"
        accepted = 1 if step.status in ("ok", "no_response") else 0
        now = time.time()
        final_cost = (
            step.delayed_resolved_cost_micros
            if step.delayed_resolved_cost_micros is not None
            else step.actual_cost_micros
        )
        if step.status == "no_response" and step.query_cost_micros is not None:
            final_cost = step.query_cost_micros

        # 先把实收请求独立落盘到假连接自己的账本
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            self._conn.execute(
                """
                INSERT INTO fake_received_requests (
                    connector_name, attempt_id, order_id, process_name, model_name,
                    attempt_reason, sent_units_json, feedback, request_payload_json,
                    received_at, response_status, accepted, raw_text, truncated, refused,
                    usage_json, billed_cost_micros, final_cost_micros, provider_request_id,
                    query_state, query_raw_text, query_cost_micros, query_usage_json, script_label
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._name,
                    request.attempt_id,
                    request.order_id,
                    request.process_name,
                    request.model_name,
                    request.attempt_reason,
                    json.dumps(request.wire_units_dicts(), ensure_ascii=False),
                    request.feedback,
                    json.dumps(request.to_payload_dict(), ensure_ascii=False, sort_keys=True),
                    now,
                    step.status,
                    accepted,
                    _safe_sqlite_text(step.raw_text),
                    1 if step.truncated else 0,
                    1 if step.refused else 0,
                    _safe_json_dumps(step.usage) if step.usage is not None else None,
                    step.actual_cost_micros if accepted else 0,
                    final_cost if accepted else 0,
                    provider_req_id,
                    step.query_state,
                    _safe_sqlite_text(step.query_raw_text),
                    step.query_cost_micros,
                    (
                        json.dumps(step.query_usage, ensure_ascii=False)
                        if step.query_usage is not None
                        else None
                    ),
                    step.label,
                ),
            )
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

        return step, provider_req_id

    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        with request._receipt_gate or nullcontext():
            step, provider_req_id = self._record_receipt(request)
        # 如配置压件门闩，先通知已收到再阻塞等待释放信号（用于跨进程抢额度测试）
        if step.entered_signal_path:
            Path(step.entered_signal_path).write_text(request.attempt_id, encoding="utf-8")
        if step.release_signal_path:
            deadline = time.time() + step.hold_timeout_seconds
            release_p = Path(step.release_signal_path)
            while not release_p.exists():
                if time.time() >= deadline:
                    break
                time.sleep(0.01)

        if step.crash_before_returning:
            # 真实强杀进程：模拟对方已受理但本地尚未收到回件时程序突然崩溃
            os._exit(99)

        return ConnectorResponse(
            attempt_id=request.attempt_id,
            status=step.status,
            raw_text=step.raw_text,
            truncated=step.truncated,
            refused=step.refused,
            usage=step.usage,
            actual_cost_micros=step.actual_cost_micros if step.status == "ok" else None,
            provider_request_id=provider_req_id,
            error_code=step.error_code,
            error_message=step.error_message,
        )

    def query(
        self, attempt_id: str, provider_request_id: str | None = None
    ) -> ConnectorQueryResult:
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            self._conn.execute(
                """
                INSERT INTO fake_query_log (connector_name, attempt_id, provider_request_id, queried_at)
                VALUES (?, ?, ?, ?)
                """,
                (self._name, attempt_id, provider_request_id, time.time()),
            )
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

        row = self._conn.execute(
            """
            SELECT * FROM fake_received_requests
            WHERE connector_name = ? AND attempt_id = ?
            ORDER BY seq DESC LIMIT 1
            """,
            (self._name, attempt_id),
        ).fetchone()
        if row is None:
            return ConnectorQueryResult(attempt_id=attempt_id, state="unknown")

        qstate = row["query_state"]
        if qstate == "completed":
            resp = ConnectorResponse(
                attempt_id=attempt_id,
                status="ok",
                raw_text=row["query_raw_text"] or row["raw_text"],
                truncated=bool(row["truncated"]),
                refused=bool(row["refused"]),
                usage=json.loads(row["query_usage_json"]) if row["query_usage_json"] else None,
                actual_cost_micros=(
                    int(row["query_cost_micros"])
                    if row["query_cost_micros"] is not None
                    else row["final_cost_micros"]
                ),
                provider_request_id=row["provider_request_id"],
            )
            return ConnectorQueryResult(attempt_id=attempt_id, state="completed", response=resp)
        if qstate == "not_accepted":
            return ConnectorQueryResult(attempt_id=attempt_id, state="not_accepted")
        if qstate == "cost_resolved" or (
            row["response_status"] == "ok"
            and row["billed_cost_micros"] is None
            and row["final_cost_micros"] is not None
        ):
            return ConnectorQueryResult(
                attempt_id=attempt_id,
                state="cost_resolved",
                resolved_cost_micros=int(row["final_cost_micros"]),
                resolved_usage=json.loads(row["usage_json"]) if row["usage_json"] else None,
            )
        return ConnectorQueryResult(attempt_id=attempt_id, state="unknown")

    def poll_late_responses(self) -> list[ConnectorResponse]:
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            rows = self._conn.execute(
                """
                SELECT late_id, response_json FROM fake_late_queue
                WHERE connector_name = ? AND delivered = 0
                ORDER BY late_id ASC
                """,
                (self._name,),
            ).fetchall()
            result = [ConnectorResponse.from_dict(json.loads(r["response_json"])) for r in rows]
            if rows:
                ids = [(r["late_id"],) for r in rows]
                self._conn.executemany(
                    "UPDATE fake_late_queue SET delivered = 1 WHERE late_id = ?", ids
                )
            self._conn.execute("COMMIT;")
            return result
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    # --- 供测试读取的独立外部账本查询（不信任被考程序自己的账） ---

    def get_received_requests(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM fake_received_requests
            WHERE connector_name = ?
            ORDER BY seq ASC
            """,
            (self._name,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            req_payload = json.loads(r["request_payload_json"])
            results.append(
                {
                    "seq": int(r["seq"]),
                    "connector_name": r["connector_name"],
                    "attempt_id": r["attempt_id"],
                    "order_id": r["order_id"],
                    "process_name": r["process_name"],
                    "model_name": r["model_name"],
                    "attempt_reason": r["attempt_reason"],
                    "step_no": int(req_payload.get("step_no", 1)),
                    "step_context": dict(req_payload.get("step_context") or {}),
                    "sent_units": json.loads(r["sent_units_json"]),
                    "feedback": r["feedback"],
                    "request_payload": req_payload,
                    "received_at": float(r["received_at"]),
                    "response_status": r["response_status"],
                    "accepted": bool(r["accepted"]),
                    "raw_text": r["raw_text"],
                    "truncated": bool(r["truncated"]),
                    "refused": bool(r["refused"]),
                    "usage": json.loads(r["usage_json"]) if r["usage_json"] else None,
                    "billed_cost_micros": r["billed_cost_micros"],
                    "final_cost_micros": r["final_cost_micros"],
                    "provider_request_id": r["provider_request_id"],
                    "script_label": r["script_label"],
                }
            )
        return results

    def count_received_requests(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM fake_received_requests WHERE connector_name = ?",
            (self._name,),
        ).fetchone()
        return int(row[0]) if row else 0

    def count_queries(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM fake_query_log WHERE connector_name = ?",
            (self._name,),
        ).fetchone()
        return int(row[0]) if row else 0


class HandwrittenSamples:
    """手写回件样本工厂（标明“手写”，不冒充真模型回件；合规字段从 PROCESS_REGISTRY 取）。"""

    SOURCE_TAG = "手写（非真模型回件）"

    @staticmethod
    def itemized_good(
        pairs: list[tuple[str, str]],
        *,
        process_name: str = "itemized",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：逐项交正常完整回件（字段名取自工序登记处）。"""
        return registry.build_valid_response_json(
            process_name,
            items=[
                registry.build_entry(process_name, unit_id=uid, text=text)
                for uid, text in pairs
            ],
        )

    @staticmethod
    def itemized_wrapped_good(
        pairs: list[tuple[str, str]],
        *,
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：带空行、前后客套话和多层代码围栏的正常回件。"""
        body = HandwrittenSamples.itemized_good(pairs, registry=registry)
        return f"\n\n好的，下面按要求交回：\n```markdown\n```json\n{body}\n```\n```\n"

    @staticmethod
    def itemized_synonym_field(
        pairs: list[tuple[str, str]],
        *,
        process_name: str = "itemized",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：把规定内容字段名改写为近义词 text（其余合法字段名取自登记处）。"""
        spec = registry.get(process_name)
        wrong_field = "text" if spec.content_field != "text" else "alt_text"
        return json.dumps(
            {
                spec.kind_field: spec.response_kind,
                spec.envelope_field: [{spec.id_field: uid, wrong_field: text} for uid, text in pairs],
            },
            ensure_ascii=False,
        )

    @staticmethod
    def itemized_chatter_midway(
        complete_pairs: list[tuple[str, str]],
        *,
        process_name: str = "itemized",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：开头符合格式，后半段改成交谈解释（字段名取自登记处）。"""
        spec = registry.get(process_name)
        entries = ",".join(
            json.dumps(registry.build_entry(process_name, unit_id=uid, text=text), ensure_ascii=False)
            for uid, text in complete_pairs
        )
        prefix = (
            f'{{{json.dumps(spec.kind_field)}:{json.dumps(spec.response_kind)},'
            f'{json.dumps(spec.envelope_field)}:['
        )
        return (
            prefix
            + entries
            + ", 抱歉，后面几段语义较复杂，我先解释一下思路再继续。"
        )

    @staticmethod
    def itemized_truncated_midway(
        complete_pairs: list[tuple[str, str]],
        broken_id: str,
        *,
        process_name: str = "itemized",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：输出过长截断，前面完整闭合、最后一项写到一半断开（字段名取自登记处）。"""
        spec = registry.get(process_name)
        entries = ",".join(
            json.dumps(registry.build_entry(process_name, unit_id=uid, text=text), ensure_ascii=False)
            for uid, text in complete_pairs
        )
        comma = "," if entries else ""
        prefix = (
            f'{{{json.dumps(spec.kind_field)}:{json.dumps(spec.response_kind)},'
            f'{json.dumps(spec.envelope_field)}:['
        )
        broken_prefix = (
            f'{{{json.dumps(spec.id_field)}:{json.dumps(broken_id, ensure_ascii=False)},'
            f'{json.dumps(spec.content_field)}:"半截未写完'
        )
        return prefix + entries + comma + broken_prefix

    @staticmethod
    def itemized_truncated_after_record(
        complete_pairs: list[tuple[str, str]],
        *,
        process_name: str = "itemized",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：恰好在一条完整记录结束后中断，JSON 未闭合（字段名取自登记处）。"""
        spec = registry.get(process_name)
        entries = ",".join(
            json.dumps(registry.build_entry(process_name, unit_id=uid, text=text), ensure_ascii=False)
            for uid, text in complete_pairs
        )
        prefix = (
            f'{{{json.dumps(spec.kind_field)}:{json.dumps(spec.response_kind)},'
            f'{json.dumps(spec.envelope_field)}:['
        )
        return prefix + entries

    @staticmethod
    def findings_good(
        findings: list[tuple[str, str]],
        *,
        process_name: str = "findings",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：交疑问正常回件（支持空清单 []，字段名取自工序登记处）。"""
        return registry.build_valid_response_json(
            process_name,
            findings=[
                registry.build_entry(process_name, unit_id=tid, text=issue)
                for tid, issue in findings
            ],
        )

    @staticmethod
    def findings_truncated(
        complete_findings: list[tuple[str, str]],
        *,
        process_name: str = "findings",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：交疑问吐出几条后中断（字段名取自登记处）。"""
        spec = registry.get(process_name)
        entries = ",".join(
            json.dumps(registry.build_entry(process_name, unit_id=tid, text=issue), ensure_ascii=False)
            for tid, issue in complete_findings
        )
        comma = "," if entries else ""
        prefix = (
            f'{{{json.dumps(spec.kind_field)}:{json.dumps(spec.response_kind)},'
            f'{json.dumps(spec.envelope_field)}:['
        )
        broken = (
            f'{{{json.dumps(spec.id_field)}:"x",'
            f'{json.dumps(spec.content_field)}:"断'
        )
        return prefix + entries + comma + broken

    @staticmethod
    def whole_good(
        target_id: str,
        content: str,
        *,
        relations: list[dict[str, Any]] | None = None,
        process_name: str = "whole",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：整件交正常回件（支持附带归属/接续关系用于考“手续合格内容错”）。"""
        return registry.build_valid_response_json(
            process_name,
            target_id=target_id,
            content=content,
            relations=relations,
        )

    @staticmethod
    def whole_half_truncated(
        target_id: str,
        partial_content: str,
        *,
        process_name: str = "whole",
        registry: ProcessRegistry = PROCESS_REGISTRY,
    ) -> str:
        """手写：整件交到一半中断（旧半份只留底不拼接，字段名取自登记处）。"""
        spec = registry.get(process_name)
        return (
            f'{{{json.dumps(spec.kind_field)}:{json.dumps(spec.response_kind)},'
            f'{json.dumps(spec.id_field)}:{json.dumps(target_id, ensure_ascii=False)},'
            f'{json.dumps(spec.content_field)}:{json.dumps(partial_content, ensure_ascii=False)[:-1]}'
        )
