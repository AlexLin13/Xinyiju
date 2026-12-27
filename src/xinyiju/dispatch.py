"""派工单、一本账一道闸与收场表的核心。收场表说的是每一种回件（合格、坏件、拒答、截断、没受理、没有回音、迟到）以后，这张单子怎么办。

核心不变量：
1. 派工单只有六种状态：pending、in_progress、completed、failed、uncertain、voided。
2. 每次实际发送单独占额，查额度、占额、发送记录与“在办”在同一 BEGIN IMMEDIATE 事务内原子落盘。
3. 全书只有一本账、一道闸；多进程同时操作同一书目录时由 SQLite 排他写事务串行化，不超额、不重复领活。
4. 同一张单只占一个同时在外名额，各次发送依次办理；一轮全部有了交代才开下一轮。
5. 次数账与收场表对所有登记工序通用，新增工序无需修改本模块。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Callable, Iterator

from .api_protocols import MOST_TOKENS
from .config import DEFAULT_CONFIG, FoundationConfig
from .connector import (
    BATCH,
    NOW,
    PROBE,
    CannotSend,
    ConnectorNotSelectedError,
    ConnectorRegistry,
    ConnectorRequest,
    ConnectorResponse,
    ModelConnector,
)
from . import batches, commission, decisions, money_guard, place, reuse, unanswered
from .registry import PROCESS_REGISTRY, ProcessRegistry, WorkUnit, resolve_process_model
from .reuse import ReuseMismatch
from .storage import BookStore, OriginalIntegrityError, ProcessSessionLock, TERMINAL_ORDER_STATUSES


class DispatchError(Exception):
    """派工与闸控制异常。"""


class _StoppedBeforeReceipt(Exception):
    """尚未送到连接时停办，已经释放占额，无需按连接异常结算。"""


# 剥离可能出现在异常或外部错误信息中的本机绝对路径
_ERR_WIN_ABS_RE = re.compile(r"(?<![A-Za-z0-9_/:])[A-Za-z]:(?:\\|/(?!/))[^\s\"'`<>|,;)\]]+")
_ERR_FILE_URL_RE = re.compile(r"file://" + r"/[^\s\"'`<>|,;)\]]+", re.IGNORECASE)
_ERR_UNC_PATH_RE = re.compile(
    r"(?<![\\A-Za-z0-9_])\\\\[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9._\u4e00-\u9fff-]*\\[^\s\"'`<>|,;)\]]+"
)
_ERR_POSIX_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9_:])/(?:"
    + "Users"
    + "|"
    + "home"
    + "|"
    + "root"
    + "|"
    + "tmp"
    + "|"
    + "var"
    + "|"
    + "etc"
    + "|"
    + "opt"
    + "|"
    + "mnt"
    + r")(?:/[^\s\"'`<>|,;)\]]*)+"
)
_ERR_TILDE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_./\\])~[/\\][^\s\"'`<>|,;)\]]+")


def _strip_local_paths(text: str) -> str:
    """去掉错误文本中的本机路径并净化孤立代理项字符，防止绝对路径或坏字符落入书库。"""
    cleaned = _ERR_FILE_URL_RE.sub("<path>", text)
    cleaned = _ERR_UNC_PATH_RE.sub("<path>", cleaned)
    cleaned = _ERR_WIN_ABS_RE.sub("<path>", cleaned)
    cleaned = _ERR_POSIX_ABS_RE.sub("<path>", cleaned)
    cleaned = _ERR_TILDE_PATH_RE.sub("<path>", cleaned)
    try:
        cleaned.encode("utf-8")
    except UnicodeEncodeError:
        cleaned = cleaned.encode("utf-8", errors="backslashreplace").decode("utf-8")
    return cleaned


def _sanitize_exception_detail(exc: BaseException) -> str:
    """只留异常的类别名。原话可能夹着请求头、书稿或者回件，不进书库，也不往外说。"""
    return type(exc).__name__


@dataclass(frozen=True)
class FaultInjectionConfig:
    """测试专用故障注入钩子：在指定关键点执行给定回调（例如 os._exit 真实强杀）。"""

    point: str | None = None
    on_trigger: Callable[[str], None] | None = None

    def maybe_trigger(self, current_point: str) -> None:
        if self.point is not None and self.point == current_point:
            if self.on_trigger is not None:
                self.on_trigger(current_point)
            else:
                os._exit(99)


@dataclass
class _Purse:
    """过闸时看的账。一口气领几件的，领一件往上加一件。"""

    committed: int
    active: int
    money: money_guard.Sum | None = None


@dataclass(frozen=True)
class ClaimedAttempt:
    """已过闸占额并落盘“在办”的待发出请求。"""

    attempt_id: str
    order_id: str
    part_index: int | None
    attempt_reason: str
    connector_name: str
    model_name: str
    process_name: str
    units: list[WorkUnit]
    feedback: str | None
    basis_versions: dict[str, Any]
    reserved_max_cost_micros: int
    step_no: int = 1
    step_context: dict[str, Any] = field(default_factory=dict)
    superseded_attempt_id: str | None = None
    round_no: int | None = None
    epoch: int | None = None  # 领活时书是第几次继续：发出以前停过又继续了的，不凭旧的那一次放行
    way: str = NOW
    batch_key: str | None = None  # 走批处理的，它在那一批里的编号


def reissue_asked(conn: sqlite3.Connection) -> list[str]:
    """正等读者逐件说要不要再付一次的那几件。照事件记录现算，不另记一笔。"""
    return unanswered.asked(conn)


uncertain_items = unanswered.items


def _believable(cost: Any) -> bool:
    """回件报的用量记不记得进账：非负整数，也没有大得离谱。先前版本存下的荒唐数再读出来，照没有可信用量办。"""
    return type(cost) is int and 0 <= cost <= MOST_TOKENS


class BookDispatcher:
    """单本书的派工、过闸、收件、收场与总账协调器。"""

    def __init__(
        self,
        store: BookStore,
        connectors: ConnectorRegistry,
        *,
        config: FoundationConfig = DEFAULT_CONFIG,
        registry: ProcessRegistry = PROCESS_REGISTRY,
        clock: Callable[[], float] | None = None,
        fault_injector: FaultInjectionConfig | None = None,
        session_token: str | None = None,
        at_once: int = 1,
    ) -> None:
        """at_once 是运行器同时发几件；闸认的在外上限仍是 config 里那一个。"""
        self.at_once = at_once
        self.store = store
        self.connectors = connectors
        self.config = config
        self.registry = registry
        self.clock = clock or time.time
        self.fault_injector = fault_injector or FaultInjectionConfig()
        self.session_token = session_token or f"sess_{os.getpid()}_{uuid.uuid4().hex[:10]}"
        self._session_lock = ProcessSessionLock(self.store.locks_dir, self.session_token)
        self._session_lock.acquire()
        self._since = int(store.conn.execute("SELECT COALESCE(MAX(event_id), 0) FROM order_events").fetchone()[0])  # 从这里起办的，见 put_down

    def put_down(self, conn: sqlite3.Connection | None = None) -> bool:
        """这一趟办起来以后，程序有没有因为退出、关机把书放下。放下不算停过，授权照旧；只是这个进程不再领活、不再交批，等读者下次点继续。"""
        return (conn or self.store.conn).execute("SELECT 1 FROM order_events WHERE event_type = ? AND event_id > ? LIMIT 1",
                                                 (batches.PUT_DOWN, self._since)).fetchone() is not None

    def close(self) -> None:
        self._session_lock.release()

    @contextmanager
    def helper(self, connector: ModelConnector) -> Iterator["BookDispatcher"]:
        """另一条线上的帮手：自己的书库连接、会话锁和连接，闸和账还是书库里那一份。在那条线里调；connector 是主线用的那一条。"""
        store = self.store.another()
        try:
            connector = connector.twin(store)
            try:
                made = BookDispatcher(store, ConnectorRegistry({connector.name: connector}), config=self.config, registry=self.registry,
                                      clock=self.clock, fault_injector=self.fault_injector)
                made._since = self._since
                try:
                    yield made
                finally:
                    made.close()
            finally:
                if (close := getattr(connector, "close", None)) is not None:
                    close()
        finally:
            store.close(do_checkpoint=False)

    @cached_property
    def batch_desk(self) -> batches.BatchDesk:
        return batches.BatchDesk(self)

    def ready_count(self) -> int:
        """这一轮里等着发的有几件。只用来定起几个帮手，准不准发仍由闸定。"""
        if (round_no := unanswered.active_round(self.store.conn)) is None:
            return 0
        sorting = batches.sort_out(self.store, round_no, self._now())
        waiting = {r["order_id"] for r in unanswered.pending_rows(self.store.conn, round_no, None)}
        return len(waiting - (sorting.hold if sorting else set()))

    def _now(self) -> float:
        return float(self.clock())

    def _get_selected_connector(self, requested_name: str | None = None) -> ModelConnector:
        meta = self.store.get_book_meta()
        selected = meta["selected_connector_name"]
        req_name = requested_name if requested_name is not None else selected
        return self.connectors.get_selected(selected, req_name)

    # --- 派工单创建、作废、停止、暂停、继续 ---

    def create_work_order(
        self,
        *,
        order_id: str,
        round_no: int,
        process_name: str,
        units: list[WorkUnit],
        max_cost_micros: int,
        basis_original_ids: list[str] | None = None,
        basis_artifact_ids: list[str] | None = None,
        basis_artifact_keys: list[tuple[str, str]] | None = None,
        step_max_costs_micros: list[int] | None = None,
        step_materials: dict[str, Any] | None = None,
        connector_name: str | None = None,
        model_name: str | None = None,
        model_slot: str | None = None,
        single_send: bool = False,
        reused_step1: dict[str, str] | None = None,
        later_round: int | None = None,
    ) -> str:
        """创建一张派工单，程序自动记录所依据的版本。

        single_send：这张单只准一次真实发送。回件坏、只交回一部分、没受理、说不清的，都不带毛病再派、不拆、不补发；收下的照收，其余记没办成。
        reused_step1（{"source_attempt_id", "source_order_id"}）：第一步沿用那一次已收的整份观察，从第二步起办。不逐项全等的抛 ReuseMismatch，
        单子不开，由调用的人改为照常全办。沿用不添发送记录，不占额。
        later_round：头一步先办，第二步归这一轮。第二步的材料开单时还没有，到时候由 finish_materials 补；头一步办完，单子就挪到那一轮等着。
        """
        with self.store.immediate_transaction() as conn:
            order = self._open_order_in_tx(
                conn, order_id=order_id, round_no=round_no, process_name=process_name, units=units, max_cost_micros=max_cost_micros,
                basis_original_ids=basis_original_ids, basis_artifact_ids=basis_artifact_ids, basis_artifact_keys=basis_artifact_keys,
                step_max_costs_micros=step_max_costs_micros, step_materials=step_materials, connector_name=connector_name,
                model_name=model_name, model_slot=model_slot, single_send=single_send, starts_at=2 if reused_step1 else 1, later_round=later_round)
            if reused_step1 is not None:
                source = self._source_in_tx(conn, order, units, reused_step1["source_attempt_id"], reused_step1["source_order_id"], whole=False)
                history = [{"step_no": 1, "attempt_id": source.attempt["attempt_id"], "payload": source.parsed.intermediate_payload}]
                conn.execute("UPDATE work_orders SET current_step = 2, step_history_json = ? WHERE order_id = ?",
                             (json.dumps(history, ensure_ascii=False), order_id))
                self._note_reuse_in_tx(conn, order_id, source.record("step1"), "step_reused")
        return order_id

    def complete_by_reuse(self, order_id: str, round_no: int, process_name: str, units: list[WorkUnit],
                          step_materials: dict[str, Any] | None, source_attempt_id: str, **basis: Any) -> str:
        """整件沿用一次已收的有效完整回件：照同一条收件路径核过落库，记已交。不添发送记录，不造零价回件，不占额。

        不全等的抛 ReuseMismatch，什么都不留。同一张单、同一个来源再来一次（重启、双击）照原样交回，不重复落库。
        basis 是 create_work_order 那几样依据和型号参数。
        """
        with self.store.immediate_transaction() as conn:
            had = conn.execute("SELECT status, reused_json FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
            if had is not None and had["status"] == "completed" and had["reused_json"] \
                    and json.loads(had["reused_json"])["source_attempt_id"] == source_attempt_id:
                return order_id
            order = self._open_order_in_tx(conn, order_id=order_id, round_no=round_no, process_name=process_name, units=units,
                                           max_cost_micros=0, step_materials=step_materials, **basis)
            source = self._source_in_tx(conn, order, units, source_attempt_id, None, whole=True)
            conn.execute("UPDATE work_orders SET current_step = ?, step_history_json = ? WHERE order_id = ?",
                         (int(source.attempt["step_no"]), json.dumps(source.history, ensure_ascii=False), order_id))
            order = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
            failures = conn.execute("SELECT consecutive_failures FROM book_meta WHERE id = 1").fetchone()[0]
            self._take_in_tx(conn, order, {"attempt_id": source_attempt_id, "part_index": None}, source.response, source.parsed,
                             source.units, self._now())
            if conn.execute("SELECT status FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()[0] != "completed":
                raise ReuseMismatch("来源那一次的回件没有把这张单子办齐")
            # 沿用没有发送，证明不了服务又好了：连着失手几件照原来的数
            conn.execute("UPDATE book_meta SET consecutive_failures = ? WHERE id = 1", (failures,))
            self._note_reuse_in_tx(conn, order_id, source.record("whole"), "order_reused")
        return order_id

    def _source_in_tx(self, conn: sqlite3.Connection, order: sqlite3.Row, units: list[WorkUnit], attempt_id: str,
                      source_order_id: str | None, *, whole: bool) -> reuse.Source:
        return reuse.check(self.store, conn, self.registry, self._get_selected_connector(order["connector_name"]),
                           process_name=order["process_name"], connector_name=order["connector_name"], model_name=order["model_name"],
                           units=units, materials=json.loads(order["step_materials_json"]), source_attempt_id=attempt_id,
                           source_order_id=source_order_id, whole=whole)

    def _note_reuse_in_tx(self, conn: sqlite3.Connection, order_id: str, record: dict[str, Any], event_type: str) -> None:
        conn.execute("UPDATE work_orders SET reused_json = ? WHERE order_id = ?",
                     (json.dumps(record, ensure_ascii=False, sort_keys=True), order_id))
        self.store._append_event(conn, order_id=order_id, event_type=event_type, detail=record, created_at=self._now())

    def _open_order_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order_id: str,
        round_no: int,
        process_name: str,
        units: list[WorkUnit],
        max_cost_micros: int,
        basis_original_ids: list[str] | None = None,
        basis_artifact_ids: list[str] | None = None,
        basis_artifact_keys: list[tuple[str, str]] | None = None,
        step_max_costs_micros: list[int] | None = None,
        step_materials: dict[str, Any] | None = None,
        connector_name: str | None = None,
        model_name: str | None = None,
        model_slot: str | None = None,
        single_send: bool = False,
        starts_at: int = 1,
        later_round: int | None = None,
    ) -> sqlite3.Row:
        """在调用者的事务里核过、开出一张待派的单子，交回那一行。"""
        if not isinstance(order_id, str) or not order_id.strip() or ":" in order_id:
            raise ValueError("order_id 必须为非空字符串且不能包含冒号 ':'")
        if round_no < 1:
            raise ValueError("round_no 必须 >= 1")
        if not units:
            raise ValueError("派工单必须至少包含 1 个办理单位")
        if max_cost_micros is None or max_cost_micros < 0:
            raise ValueError("必须给出明确的最高可能费用 max_cost_micros (>= 0)")
        spec = self.registry.get(process_name)
        if spec.single_unit_only and len(units) != 1:
            raise ValueError(f"工序 {process_name!r} 每张派工单只能包含 1 个目标单位")
        if step_max_costs_micros is not None:
            if not step_max_costs_micros or len(step_max_costs_micros) > spec.max_steps:
                raise ValueError(
                    f"step_max_costs_micros 长度必须在 1..{spec.max_steps} 之间"
                )
            if any(c < 0 for c in step_max_costs_micros):
                raise ValueError("step_max_costs_micros 中每步费用必须 >= 0")

        if single_send and spec.max_steps > starts_at:
            raise ValueError(f"工序 {process_name!r} 还要办 {spec.max_steps - starts_at + 1} 步，不能只准发一次")

        # 开单时校验必需材料、显式空声明与步骤隔离，缺了当场报错
        validated_step_materials = spec.validate_order_materials(units, step_materials, later_step=None if later_round is None else 2)

        now = self._now()
        meta_row = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
        assert meta_row is not None
        selected_conn = meta_row["selected_connector_name"]
        chosen_conn = connector_name or selected_conn
        if chosen_conn != selected_conn:
            raise ConnectorNotSelectedError(
                f"禁止为派工单指定未点名的连接：本书点名 {selected_conn!r}，传入 {chosen_conn!r}"
            )
        process_models = json.loads(meta_row["process_models_json"])
        if model_slot is not None:
            chosen_model = resolve_process_model(
                process_models,
                process_name,
                selected_model=meta_row["selected_model"],
                model_slot=model_slot,
            )
            if chosen_model is None:
                raise ValueError(
                    f"工序 {process_name!r} 的型号名目 {model_slot!r} 未配置型号，不能派工"
                )
        else:
            chosen_model = model_name or process_models.get(process_name) or meta_row["selected_model"]

        # 要对照库里事实的材料在同一事务里核，过不了整张单不开
        if spec.order_check is not None:
            spec.order_check(self.store, conn, units)

        # 派活时由程序自动记录依据哪些版本，不请模型说明
        basis = self.store.snapshot_basis_versions(
            conn,
            original_ids=basis_original_ids,
            artifact_ids=basis_artifact_ids,
            artifact_keys=basis_artifact_keys,
        )
        units_json = json.dumps([u.to_dict() for u in units], ensure_ascii=False)
        step_costs_json = (
            json.dumps([int(c) for c in step_max_costs_micros], ensure_ascii=False)
            if step_max_costs_micros is not None
            else None
        )
        step_materials_json = json.dumps(
            validated_step_materials, ensure_ascii=False, sort_keys=True
        )
        conn.execute(
            """
            INSERT INTO work_orders (
                order_id, round_no, process_name, connector_name, model_name,
                target_units_json, remaining_units_json, basis_versions_json,
                max_cost_micros, current_step, step_max_costs_json, step_history_json,
                step_materials_json, status, next_attempt_reason,
                created_at, updated_at, single_send, later_round
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, '[]', ?, 'pending', 'initial', ?, ?, ?, ?)
            """,
            (
                order_id,
                round_no,
                process_name,
                chosen_conn,
                chosen_model,
                units_json,
                units_json,
                json.dumps(basis, ensure_ascii=False, sort_keys=True),
                int(max_cost_micros),
                step_costs_json,
                step_materials_json,
                now,
                now,
                int(single_send),
                later_round,
            ),
        )
        self.store._append_event(
            conn,
            order_id=order_id,
            event_type="order_created",
            detail={
                "round_no": round_no,
                "process_name": process_name,
                "unit_ids": [u.unit_id for u in units],
                "max_cost_micros": int(max_cost_micros),
                "step_max_costs_micros": step_max_costs_micros,
                "basis_versions": basis,
            },
            created_at=now,
        )
        row = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
        assert row is not None
        return row

    def supply_step_materials(
        self,
        order_id: str,
        step_no: int,
        materials: dict[str, Any],
    ) -> None:
        """为派工单的指定步补充材料（如照录第 1 步请求放大后，为第 2 步补 zoom_crop）。"""
        if isinstance(step_no, bool) or not isinstance(step_no, int):
            raise ValueError("step_no 必须为整数")
        now = self._now()
        with self.store.immediate_transaction() as conn:
            row = conn.execute(
                "SELECT process_name, status, current_step, step_materials_json, step_history_json, target_units_json FROM work_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"派工单不存在：{order_id!r}")
            if row["status"] in TERMINAL_ORDER_STATUSES:
                raise DispatchError(f"派工单 {order_id!r} 已处于终态 {row['status']!r}，不能再补材料")
            cur_step = int(row["current_step"])
            if step_no < cur_step:
                raise ValueError(
                    f"派工单 {order_id!r} 已推进到第 {cur_step} 步，不允许修改已完成的第 {step_no} 步材料"
                )
            already_sent = conn.execute(
                "SELECT 1 FROM send_attempts WHERE order_id = ? AND step_no = ? LIMIT 1",
                (order_id, step_no),
            ).fetchone()
            if already_sent is not None:
                raise ValueError(f"派工单 {order_id!r} 第 {step_no} 步已发出过请求，不能修改或覆盖该步材料")
            spec = self.registry.get(row["process_name"])
            step_spec = spec.get_step_spec(step_no)
            if (
                step_spec is not None
                and step_spec.deferred_context_fields
                and isinstance(materials, dict)
            ):
                deferred_supplied = sorted(set(materials.keys()) & set(step_spec.deferred_context_fields))
                if deferred_supplied:
                    if cur_step < step_no:
                        raise ValueError(
                            f"派工单 {order_id!r} 当前仅在第 {cur_step} 步，尚未提出对应后补要求，不允许提前补充 {deferred_supplied}"
                        )
                    if spec.response_kind == "transcribe" and "zoom_crop" in deferred_supplied:
                        step_history = json.loads(row["step_history_json"] or "[]")
                        has_zoom_req = any(
                            isinstance(h, dict)
                            and h.get("step_no") == 1
                            and isinstance(h.get("payload"), dict)
                            and h["payload"].get("zoom_request") is not None
                            for h in step_history
                        )
                        if not has_zoom_req:
                            raise ValueError(
                                f"派工单 {order_id!r} 未要求放大，不允许补充局部图 zoom_crop"
                            )
            existing_sm = json.loads(row["step_materials_json"] or "{}")
            unit_ids = [u["unit_id"] for u in json.loads(row["target_units_json"])]
            updated_sm = spec.validate_supplied_step_materials(step_no, existing_sm, materials, unit_ids)
            conn.execute(
                """
                UPDATE work_orders
                SET step_materials_json = ?, updated_at = ?
                WHERE order_id = ?
                """,
                (json.dumps(updated_sm, ensure_ascii=False, sort_keys=True), now, order_id),
            )
            self.store._append_event(
                conn,
                order_id=order_id,
                event_type="step_materials_supplied",
                detail={"step_no": step_no, "keys": sorted(materials.keys())},
                created_at=now,
            )

    def finish_materials(self, order_id: str, step_materials: dict[str, Any], **basis: Any) -> bool:
        """头一步早办过的单子，到了第二步那一轮：补上第二步的材料，依据照现在的重记。交回头一步还算不算数。

        头一步当时给看的和现在要给的不是一回事（比如后来才知道后一页是空白，要接着往后看）：那一次不拿来充数，从头一步重办；
        发过的照原样记着，账不改。basis 是 create_work_order 那三样依据。
        """
        now = self._now()
        with self.store.immediate_transaction() as conn:
            row = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None or row["later_round"] is None or row["status"] != "pending" or int(row["current_step"]) != 2:
                raise DispatchError(f"派工单 {order_id!r} 不是等着补第二步材料的那一种")
            spec = self.registry.get(row["process_name"])
            made = spec.validate_order_materials([WorkUnit.from_dict(u) for u in json.loads(row["target_units_json"])], step_materials)
            same = json.loads(row["step_materials_json"])["step1"] == json.loads(json.dumps(made["step1"], ensure_ascii=False))
            versions = self.store.snapshot_basis_versions(
                conn, original_ids=basis.get("basis_original_ids"), artifact_ids=basis.get("basis_artifact_ids"), artifact_keys=basis.get("basis_artifact_keys"))
            conn.execute(
                "UPDATE work_orders SET step_materials_json = ?, basis_versions_json = ?, later_round = NULL, updated_at = ?"
                + ("" if same else ", current_step = 1, step_history_json = '[]', retry_with_feedback_used = 0, next_attempt_reason = 'initial', pending_feedback = NULL")
                + " WHERE order_id = ?",
                (json.dumps(made, ensure_ascii=False, sort_keys=True), json.dumps(versions, ensure_ascii=False, sort_keys=True), now, order_id))
            self.store._append_event(conn, order_id=order_id, event_type="step_materials_supplied" if same else "early_step_dropped",
                                     detail={"step_no": 2, "basis_versions": versions}, created_at=now)
        return same

    def void_work_order(self, order_id: str, reason: str = "voided") -> None:
        """作废一张派工单（作废不打断连续失手也不计入失手；旧回件后到只存档不覆盖）。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            row = conn.execute(
                "SELECT status FROM work_orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"派工单不存在：{order_id!r}")
            if row["status"] in TERMINAL_ORDER_STATUSES:
                return
            meta = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
            assert meta is not None
            next_seq = int(meta["finalized_seq_counter"]) + 1
            epoch = int(meta["consecutive_epoch"])
            conn.execute(
                "UPDATE book_meta SET finalized_seq_counter = ?, updated_at = ? WHERE id = 1",
                (next_seq, now),
            )
            # 原先在途或结果不明的发送标记为已失效，若将来回件到达只作迟件存档、照实结账
            conn.execute(
                "UPDATE send_attempts SET is_superseded = 1 WHERE order_id = ?",
                (order_id,),
            )
            conn.execute(
                """
                UPDATE work_orders
                SET status = 'voided',
                    finalized_at = ?,
                    finalized_seq = ?,
                    finalized_epoch = ?,
                    failure_reason = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (now, next_seq, epoch, reason, now, order_id),
            )
            self.store._append_event(
                conn,
                order_id=order_id,
                event_type="order_voided",
                detail={"reason": reason, "finalized_seq": next_seq},
                created_at=now,
            )

    def stop_book(self, reason: str = "user_stop") -> None:
        """停止发送：不再发出任何新请求，已在途的照收照记账。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            conn.execute(
                """
                UPDATE book_meta
                SET run_state = 'stopped', stop_reason = ?, updated_at = ?
                WHERE id = 1
                """,
                (reason, now),
            )
            self.store._append_event(
                conn,
                event_type="book_stopped",
                detail={"reason": reason},
                created_at=now,
            )

    def pause_book(self, reason: str = "user_pause") -> None:
        """暂停全书（不再发出新请求，不清除失败记录和已花费用）。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            conn.execute(
                """
                UPDATE book_meta
                SET run_state = 'paused', stop_reason = ?, updated_at = ?
                WHERE id = 1
                """,
                (reason, now),
            )
            self.store._append_event(
                conn,
                event_type="book_paused",
                detail={"reason": reason},
                created_at=now,
            )

    def go_on_list(self) -> dict[str, Any]:
        """点继续会发哪几件，照这个派工自己的钟、时限、名额和连接算。"""
        return unanswered.go_on_list(self.store, now=self._now(), wait_seconds=self.config.uncertain_wait_seconds, most_out=self.config.max_in_flight_orders,
                                     connector=self.connectors.get(self.store.get_book_meta()["selected_connector_name"]), registry=self.registry)

    def check_list(self, listed: str | None, *, increase_budget_to_micros: int | None = None, stops: int | None = None) -> None:
        """书没有停着、不用解开的：照 resume_book 一样提额、核清单，对不上就不往下走，上限也不动。"""
        with self.store.immediate_transaction() as conn:
            self._as_agreed_in_tx(conn, increase_budget_to_micros, listed, stops)

    def _as_agreed_in_tx(self, conn: sqlite3.Connection, cap: int | None, listed: str | None, stops: int | None) -> None:
        """先提上限，再照提了以后的样子核清单和停过几次。哪一样对不上都抛出去，整个事务退回，提的上限不留下。"""
        if cap is not None:
            if cap < int(conn.execute("SELECT budget_limit_micros FROM book_meta WHERE id = 1").fetchone()[0]):
                raise ValueError("继续时不得调低既有授权额度")
            commission.raise_cap(commission.d.Writer(self.store, conn), cap)
        if listed is not None:
            self._same_list(listed)
        if stops is not None and commission.stops(self.store).get("停过", 0) != stops:
            raise commission.StoppedSince

    def _same_list(self, listed: str) -> None:
        if self.go_on_list()["token"] != listed:
            raise unanswered.StaleList("接着要发的和你看过的那张清单不一样了：有件办完、定下来、换了型号，或者占额、上限变过。请重新看过再点。一件也没有发")

    def resume_book(self, *, increase_budget_to_micros: int | None = None, listed: str | None = None, stops: int | None = None) -> None:
        """读者点击继续；listed 是他看过的那张清单的码，stops 是命令起步时书停过几次。给了就在同一个事务里先核，对不上不解开，要提的上限也不提：

        - 不清除历史失败记录和已花费用；
        - 连着失手从继续以后新办结的单起重新数（consecutive_epoch + 1, consecutive_failures = 0）；
        - 没受理等待从头算（清空 not_accepted_wait_started_at）；
        - 结果不明的等待起点和补发记号不重来！
        """
        now = self._now()
        with self.store.immediate_transaction() as conn:
            self._as_agreed_in_tx(conn, increase_budget_to_micros, listed, stops)
            meta = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
            assert meta is not None
            new_epoch = int(meta["consecutive_epoch"]) + 1
            conn.execute(
                """
                UPDATE book_meta
                SET run_state = 'running',
                    stop_reason = NULL,
                    consecutive_failures = 0,
                    consecutive_epoch = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (new_epoch, now),
            )
            # 没受理等待从头算；结果不明等待与补发记号不动
            conn.execute(
                """
                UPDATE work_orders
                SET not_accepted_wait_started_at = NULL,
                    not_accepted_next_retry_at = NULL,
                    updated_at = ?
                WHERE status = 'pending' AND not_accepted_wait_started_at IS NOT NULL
                """,
                (now,),
            )
            self.store._append_event(
                conn,
                event_type="book_resumed",
                detail={"new_epoch": new_epoch, "budget_limit_micros": int(meta["budget_limit_micros"])},
                created_at=now,
            )

    # --- 崩溃孤立发送识别（与正常续办统一，绝不误伤存活并发进程） ---

    def mark_dead_in_flight_as_uncertain(self) -> int:
        """把已死亡进程遗留的 in_flight 发送一律转为结果不明（不设额外状态）。"""
        rows = self.store.conn.execute(
            """
            SELECT attempt_id, order_id, part_index, owner_token
            FROM send_attempts
            WHERE outcome = 'in_flight'
            """
        ).fetchall()
        dead_attempts: list[sqlite3.Row] = []
        for r in rows:
            token = r["owner_token"]
            if not token or not ProcessSessionLock.is_token_alive(
                self.store.locks_dir, token, own_token=self.session_token
            ):
                dead_attempts.append(r)
        if not dead_attempts:
            return 0

        now = self._now()
        converted = 0
        with self.store.immediate_transaction() as conn:
            for r in dead_attempts:
                # 事务内二次确认仍处于 in_flight，避免并发窗口竞争
                cur = conn.execute(
                    "SELECT outcome, order_id, part_index, attempt_reason, awaiting_receipt_for FROM send_attempts WHERE attempt_id = ?",
                    (r["attempt_id"],),
                ).fetchone()
                if cur is None or cur["outcome"] != "in_flight":
                    continue
                # 进程已死，无法证明服务是否已经接收，不能照“未出门”释放任何占额。
                if cur["awaiting_receipt_for"]:
                    conn.execute("UPDATE send_attempts SET awaiting_receipt_for=NULL WHERE attempt_id=?", (r["attempt_id"],))
                self._transition_attempt_to_uncertain_in_tx(
                    conn,
                    attempt_id=r["attempt_id"],
                    order_id=cur["order_id"],
                    part_index=cur["part_index"],
                    attempt_reason=cur["attempt_reason"],
                    error_detail="进程异常中断，回件未落盘，按结果不明办理",
                    now=now,
                )
                converted += 1
        return converted

    # --- 阶段 1 与阶段 2：回件落盘与原子收件提交 ---

    def _return_unsent_reissues_in_tx(self, conn: sqlite3.Connection, now: float) -> None:
        """补发确证没有办成：新占的已经放掉，原来那次重新算数，单子回到“结果不明”，再发要读者重新点头。

        不退的话单子会当成普通待派：停过、换过型号也照发，原来的回件晚到了还会再买一份。
        """
        for r in unanswered.unsent_reissues(conn):
            conn.execute("UPDATE send_attempts SET is_superseded = 0 WHERE attempt_id = ?", (r["original"],))
            conn.execute("UPDATE send_attempts SET awaiting_receipt_for = NULL WHERE attempt_id = ?", (r["attempt_id"],))
            parts = r["split_parts_json"]
            if parts and r["part_index"] is not None:
                saved = json.loads(parts)
                saved[int(r["part_index"])]["status"] = "uncertain"
                parts = json.dumps(saved, ensure_ascii=False)
            conn.execute(
                """
                UPDATE work_orders SET status = 'uncertain', split_parts_json = ?, not_accepted_wait_started_at = NULL,
                    not_accepted_next_retry_at = NULL, updated_at = ?
                WHERE order_id = ? AND status = 'pending'
                """, (parts, now, r["order_id"]))
            self.store._append_event(conn, order_id=r["order_id"], attempt_id=r["attempt_id"], event_type="reissue_not_sent",
                                     detail={"original": r["original"]}, created_at=now)

    def _cancel_unshipped(self, conn: sqlite3.Connection, original: str, now: float) -> bool:
        """只撤尚未经过实收门的补发。入库、释放预占和恢复原单必须在同一事务。"""
        row = conn.execute(
            "SELECT attempt_id, order_id, part_index FROM send_attempts WHERE awaiting_receipt_for=? AND outcome='in_flight'",
            (original,)).fetchone()
        if not row:
            return False
        conn.execute("""UPDATE send_attempts SET awaiting_receipt_for=NULL, outcome='not_accepted',
                     accounting_state='released', actual_cost_micros=0, cost_estimated=0, settled_at=?,
                     response_processed=1, error_detail='补发未出门，恢复原件' WHERE attempt_id=?""", (now, row["attempt_id"]))
        conn.execute("UPDATE send_attempts SET is_superseded=0 WHERE attempt_id=?", (original,))
        order = conn.execute("SELECT split_parts_json FROM work_orders WHERE order_id=?", (row["order_id"],)).fetchone()
        parts = order["split_parts_json"]
        if parts and row["part_index"] is not None:
            saved = json.loads(parts)
            saved[int(row["part_index"])]["status"] = "uncertain"
            parts = json.dumps(saved, ensure_ascii=False)
        conn.execute("""UPDATE work_orders SET status='uncertain', split_parts_json=?, updated_at=?
                        WHERE order_id=? AND status='in_progress'""", (parts, now, row["order_id"]))
        self.store._append_event(conn, order_id=row["order_id"], attempt_id=row["attempt_id"],
                                 event_type="reissue_not_sent", detail={"original": original}, created_at=now)
        return True

    def persist_raw_response(self, response: ConnectorResponse) -> str:
        """阶段 1：先把原始回件落盘（允许幂等重复调用），返回处理标记。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            row = conn.execute(
                "SELECT attempt_id, order_id, outcome, response_processed, cost_estimated, actual_cost_micros "
                "FROM send_attempts WHERE attempt_id = ?",
                (response.attempt_id,),
            ).fetchone()
            if row is None:
                raise DispatchError(f"找不到对应发送记录：{response.attempt_id!r}")

            if int(row["response_processed"]) == 1 and row["outcome"] in ("processed", "late_archived"):
                # 同一回件重复到达：不重复采用、不重复收费
                if (
                    int(row["cost_estimated"]) == 1
                    and _believable(response.actual_cost_micros)
                ):
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET actual_cost_micros = ?, cost_estimated = 0, settled_at = ?
                        WHERE attempt_id = ?
                        """,
                        (int(response.actual_cost_micros), now, response.attempt_id),
                    )
                    self.store._append_event(conn, order_id=row["order_id"], attempt_id=response.attempt_id, event_type="cost_corrected", detail={
                        "old_cost_micros": int(row["actual_cost_micros"]), "new_cost_micros": int(response.actual_cost_micros)}, created_at=now)
                self.store._append_event(
                    conn,
                    order_id=row["order_id"],
                    attempt_id=response.attempt_id,
                    event_type="duplicate_response_ignored",
                    detail={"status": response.status},
                    created_at=now,
                )
                return "duplicate"

            if row["outcome"] == "received_unprocessed":
                return "already_persisted"

            if row["outcome"] == "uncertain" and response.status != "no_response":
                self._cancel_unshipped(conn, response.attempt_id, now)
            raw_resp_json = json.dumps(response.to_dict(), ensure_ascii=False)
            try:
                raw_resp_json.encode("utf-8")
            except UnicodeEncodeError:
                # 回件含孤立代理项（如 \ud800）时用 ASCII 转义安全落盘，由收件阶段判形式坏件
                raw_resp_json = json.dumps(response.to_dict(), ensure_ascii=True)
            conn.execute(
                """
                UPDATE send_attempts
                SET outcome = 'received_unprocessed',
                    received_at = COALESCE(received_at, ?),
                    raw_response_json = ?,
                    provider_request_id = COALESCE(?, provider_request_id),
                    response_processed = 0
                WHERE attempt_id = ?
                """,
                (
                    now,
                    raw_resp_json,
                    response.provider_request_id,
                    response.attempt_id,
                ),
            )
            self.store._append_event(
                conn,
                order_id=row["order_id"],
                attempt_id=response.attempt_id,
                event_type="response_persisted",
                detail={"status": response.status, "truncated": response.truncated, "refused": response.refused},
                created_at=now,
            )
            return "persisted"

    def process_pending_responses(self) -> int:
        """阶段 2：按顺序把所有已落盘尚未处理的回件原子生效（写成果→换采用→改单→结账）。"""
        rows = self.store.conn.execute(
            """
            SELECT attempt_id FROM send_attempts
            WHERE outcome = 'received_unprocessed' AND response_processed = 0
            ORDER BY received_at ASC, attempt_id ASC
            """
        ).fetchall()
        processed = 0
        for row in rows:
            if self._apply_persisted_response(row["attempt_id"]):
                processed += 1
        return processed

    def deliver_external_response(self, response: ConnectorResponse) -> bool:
        """接收外部送达的迟件、在途回件或重复回件，立即完成落盘与结算。"""
        state = self.persist_raw_response(response)
        if state == "duplicate":
            return False
        return self._apply_persisted_response(response.attempt_id)

    def _apply_persisted_response(self, attempt_id: str) -> bool:
        """在单一 BEGIN IMMEDIATE 事务内原子完成：写新成果 → 换采用版本 → 派工单改状态 → 结账放额。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            att = conn.execute(
                "SELECT * FROM send_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if att is None or att["outcome"] != "received_unprocessed" or int(att["response_processed"]) == 1:
                return False

            order = conn.execute(
                "SELECT * FROM work_orders WHERE order_id = ?", (att["order_id"],)
            ).fetchone()
            assert order is not None
            response = ConnectorResponse.from_dict(json.loads(att["raw_response_json"]))

            # 1. 判断是不是迟件（单子已有交代，或者已经另发了新的一次，原来那次的回件才到）
            is_late = self._is_attempt_late_in_tx(conn, order, att)
            if is_late:
                if response.status in ("not_accepted", "connector_unavailable"):
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET actual_cost_micros = 0,
                            cost_estimated = 0,
                            accounting_state = 'released',
                            outcome = 'late_archived',
                            settled_at = ?,
                            response_processed = 1,
                            error_detail = COALESCE(?, error_detail)
                        WHERE attempt_id = ?
                        """,
                        (now, _strip_local_paths(response.error_message or response.error_code or "") or None, attempt_id),
                    )
                elif response.status == "no_response":
                    new_acct = (
                        "uncertain_charged"
                        if att["accounting_state"] == "reserved"
                        else att["accounting_state"]
                    )
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET accounting_state = ?,
                            outcome = 'late_archived',
                            response_processed = 1
                        WHERE attempt_id = ?
                        """,
                        (new_acct, attempt_id),
                    )
                else:
                    self._settle_attempt_cost_in_tx(conn, att, response, outcome="late_archived", now=now)
                settled = conn.execute("SELECT accounting_state, actual_cost_micros FROM send_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
                self.store._append_event(
                    conn,
                    order_id=order["order_id"],
                    attempt_id=attempt_id,
                    event_type="late_response_archived",
                    detail={"status": response.status, "actual_cost_micros": response.actual_cost_micros,
                            "old_cost_micros": 0 if att["accounting_state"] == "released" else int(att["reserved_max_cost_micros"]),
                            "new_cost_micros": int(settled["actual_cost_micros"]) if settled["accounting_state"] in ("settled", "released") else None},
                    created_at=now,
                )
                return True

            # 2. 对方明确没受理或连接不可用（理论上在 send 分支已处理，若从落盘路径进入也一致处理）
            if response.status == "not_accepted":
                self._handle_not_accepted_in_tx(conn, order, att, response, now=now)
                return True
            if response.status == "connector_unavailable":
                self._handle_connector_unavailable_in_tx(conn, order, att, response, now=now)
                return True
            if response.status == "no_response":
                self._transition_attempt_to_uncertain_in_tx(
                    conn,
                    attempt_id=attempt_id,
                    order_id=order["order_id"],
                    part_index=att["part_index"],
                    attempt_reason=att["attempt_reason"],
                    error_detail=response.error_message or "没有回音",
                    now=now,
                )
                return True

            # 3. 确认本次已受理：按发送原因记账次数，并清空先前的没受理等待起点（避免后续误触发没受理超时）
            self._consume_attempt_quota_in_tx(conn, order, att)
            conn.execute(
                """
                UPDATE work_orders
                SET not_accepted_wait_started_at = NULL,
                    not_accepted_next_retry_at = NULL
                WHERE order_id = ? AND not_accepted_wait_started_at IS NOT NULL
                """,
                (order["order_id"],),
            )
            # 重新读取更新后的派工单
            order = conn.execute(
                "SELECT * FROM work_orders WHERE order_id = ?", (att["order_id"],)
            ).fetchone()
            assert order is not None

            sent_units = [WorkUnit.from_dict(u) for u in json.loads(att["sent_units_json"])]
            sent_req_payload = json.loads(att["request_payload_json"])
            sent_step_context = dict(sent_req_payload.get("step_context") or {})
            spec = self.registry.get(order["process_name"])
            step_no = int(att["step_no"])

            # 4. 纯形式校验与成果准备（严禁任何语义判断；校验所需范围全部取自本次实际发给模型的材料）
            parsed = self.registry.validate_response(
                order["process_name"],
                response.raw_text,
                sent_units,
                truncated=response.truncated,
                step_no=step_no,
                step_context=sent_step_context,
            )

            # 4b. 合格的中间步回件（留底、结清本次发送、记下一步、单子回待派，几样一起生效）
            if (
                parsed.is_intermediate_step
                and not response.refused
                and not response.truncated
                and parsed.is_complete_format
                and step_no < spec.max_steps
            ):
                history = json.loads(order["step_history_json"] or "[]")
                history.append(
                    {
                        "step_no": step_no,
                        "attempt_id": attempt_id,
                        "payload": parsed.intermediate_payload,
                    }
                )
                next_step = step_no + 1
                conn.execute(
                    """
                    UPDATE work_orders
                    SET current_step = ?,
                        round_no = COALESCE(later_round, round_no),
                        step_history_json = ?,
                        status = 'pending',
                        next_attempt_reason = 'initial',
                        pending_feedback = NULL,
                        updated_at = ?
                    WHERE order_id = ?
                    """,
                    (
                        next_step,
                        json.dumps(history, ensure_ascii=False),
                        now,
                        order["order_id"],
                    ),
                )
                self._settle_attempt_cost_in_tx(conn, att, response, outcome="processed", now=now)
                self.store._append_event(
                    conn,
                    order_id=order["order_id"],
                    attempt_id=attempt_id,
                    event_type="intermediate_step_completed",
                    detail={
                        "completed_step": step_no,
                        "next_step": next_step,
                    },
                    created_at=now,
                )
                intermediate_committed = True
            else:
                intermediate_committed = False

            if intermediate_committed:
                self.fault_injector.maybe_trigger("during_apply_after_settle_before_commit")
                return True

            self._take_in_tx(conn, order, att, response, parsed, sent_units, now)

            # 8. Step D：结账放额度（若无用量则按最高可能费用落账，标记 cost_estimated=1）
            self._settle_attempt_cost_in_tx(conn, att, response, outcome="processed", now=now)

            self.fault_injector.maybe_trigger("during_apply_after_settle_before_commit")

            return True

    def _take_in_tx(self, conn: sqlite3.Connection, order: sqlite3.Row, att: Any, response: ConnectorResponse, parsed: Any,
                    sent_units: list[WorkUnit], now: float) -> None:
        """验过的回件怎样落库：写成果 → 换采用 → 照收场表改单。沿用旧回件也走这里；att 只取发送号和第几份。"""
        spec, basis = self.registry.get(order["process_name"]), json.loads(order["basis_versions_json"])
        attempt_id = att["attempt_id"]
        # 5. Step A：写新成果（以及合格疑问/半份留底），一律按（种类＋对象号）认
        adopted_updates: list[tuple[str, str, int, str]] = []  # (artifact_kind, artifact_id, vid, reason)
        saved_unit_ids: set[str] = set()

        if spec.storage_mode == "itemized":
            # 无论是正常、部分合格、截断还是拒答带部分合格项，都能单独确认并收下合格项
            valid_pairs = sorted(parsed.valid_items.items(), key=lambda kv: kv[0])
            for idx, (uid, item_content) in enumerate(valid_pairs):
                vid = self.store.append_artifact_version_in_tx(
                    conn,
                    artifact_id=uid,
                    artifact_kind=spec.artifact_kind,
                    content=item_content,
                    source_order_id=order["order_id"],
                    source_attempt_id=attempt_id,
                    basis_versions=basis,
                    created_at=now,
                )
                adopted_updates.append((spec.artifact_kind, uid, vid, f"order:{order['order_id']}"))
                saved_unit_ids.add(uid)
                # 故障注入点：同一项改动里写多份成果，写到一半强杀
                if idx == 0 and len(valid_pairs) >= 2:
                    self.fault_injector.maybe_trigger("during_apply_after_partial_artifacts")
        elif spec.storage_mode == "decisions":
            # 两种复看：按疑问号核对交齐，按结论保存（结论号由登记处无碰撞生成，疑问号列表单独保存）
            for idx, rec in enumerate(parsed.decision_records):
                dids = list(rec.get("doubt_ids") or rec["decision"].get("doubt_ids") or [])
                decision_art_id = spec.build_decision_artifact_id(order["order_id"], dids)
                decision_content = {
                    **rec["decision"],
                    "decision_id": decision_art_id,
                    "doubt_ids": dids,
                }
                vid = self.store.append_artifact_version_in_tx(
                    conn,
                    artifact_id=decision_art_id,
                    artifact_kind=spec.artifact_kind,
                    content=decision_content,
                    source_order_id=order["order_id"],
                    source_attempt_id=attempt_id,
                    basis_versions=basis,
                    created_at=now,
                )
                adopted_updates.append(
                    (spec.artifact_kind, decision_art_id, vid, f"order:{order['order_id']}")
                )
                if idx == 0 and len(parsed.decision_records) >= 2:
                    self.fault_injector.maybe_trigger("during_apply_after_partial_artifacts")
            saved_unit_ids.update(parsed.covered_unit_ids)
        elif spec.storage_mode == "whole":
            if not response.refused and not response.truncated and parsed.is_complete_format:
                for uid, whole_content in sorted(parsed.valid_items.items(), key=lambda kv: kv[0]):
                    vid = self.store.append_artifact_version_in_tx(
                        conn,
                        artifact_id=uid,
                        artifact_kind=spec.artifact_kind,
                        content=whole_content,
                        source_order_id=order["order_id"],
                        source_attempt_id=attempt_id,
                        basis_versions=basis,
                        created_at=now,
                    )
                    adopted_updates.append((spec.artifact_kind, uid, vid, f"order:{order['order_id']}"))
                    saved_unit_ids.add(uid)
            elif parsed.salvaged_draft is not None:
                # 认不出办完没有的活收到半份只留底，绝不采用、绝不拼接
                conn.execute(
                    """
                    INSERT INTO salvaged_drafts (order_id, attempt_id, raw_partial_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        order["order_id"],
                        attempt_id,
                        json.dumps(parsed.salvaged_draft, ensure_ascii=False),
                        now,
                    ),
                )
        elif spec.storage_mode == "findings":
            is_full_ok = not response.refused and not response.truncated and parsed.is_complete_format
            # 疑问全部登记字段完整存下，不覆盖同一段的多条疑问
            for finding in parsed.findings:
                conn.execute(
                    """
                    INSERT INTO findings_records (
                        order_id, attempt_id, process_name, target_id, issue_text,
                        payload_json, is_salvaged, adopted, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order["order_id"],
                        attempt_id,
                        spec.name,
                        finding[spec.id_field],
                        finding[spec.content_field],
                        json.dumps(finding, ensure_ascii=False, sort_keys=True),
                        0 if is_full_ok else 1,
                        1 if is_full_ok else 0,
                        now,
                    ),
                )
            if is_full_ok:
                # 前后两次的合格疑问一起留用汇总；拆分场景按本份负责范围归属，绝不跨份复制
                if att["part_index"] is not None:
                    part_unit_ids = [u.unit_id for u in sent_units]
                    placeholders = ",".join("?" for _ in part_unit_ids)
                    conn.execute(
                        f"UPDATE findings_records SET adopted = 1 WHERE order_id = ? AND target_id IN ({placeholders})",
                        (order["order_id"], *part_unit_ids),
                    )
                    all_rows = conn.execute(
                        f"""
                        SELECT target_id, issue_text, payload_json, is_salvaged, attempt_id
                        FROM findings_records
                        WHERE order_id = ? AND adopted = 1 AND target_id IN ({placeholders})
                        ORDER BY finding_id ASC
                        """,
                        (order["order_id"], *part_unit_ids),
                    ).fetchall()
                    art_id = spec.build_findings_artifact_id(order["order_id"], int(att["part_index"]))
                else:
                    conn.execute(
                        "UPDATE findings_records SET adopted = 1 WHERE order_id = ?",
                        (order["order_id"],),
                    )
                    all_rows = conn.execute(
                        """
                        SELECT target_id, issue_text, payload_json, is_salvaged, attempt_id
                        FROM findings_records
                        WHERE order_id = ? AND adopted = 1
                        ORDER BY finding_id ASC
                        """,
                        (order["order_id"],),
                    ).fetchall()
                    art_id = spec.build_findings_artifact_id(order["order_id"], None)
                merged_findings = []
                for r in all_rows:
                    raw_payload = json.loads(r["payload_json"]) if r["payload_json"] else {}
                    merged_findings.append(
                        spec.build_finding_summary_entry(
                            raw_payload,
                            target_id=r["target_id"],
                            issue_text=r["issue_text"],
                            from_salvaged=bool(r["is_salvaged"]),
                            attempt_id=r["attempt_id"],
                            order_id=order["order_id"],
                        )
                    )
                vid = self.store.append_artifact_version_in_tx(
                    conn,
                    artifact_id=art_id,
                    artifact_kind=spec.artifact_kind,
                    content={
                        "order_id": order["order_id"],
                        "process_name": spec.name,
                        "part_index": att["part_index"],
                        "findings": merged_findings,
                        "verified_correct": False,  # 绝不说“已证明正确”
                    },
                    source_order_id=order["order_id"],
                    source_attempt_id=attempt_id,
                    basis_versions=basis,
                    created_at=now,
                )
                adopted_updates.append((spec.artifact_kind, art_id, vid, f"order:{order['order_id']}"))
        else:
            # 用 custom_validator 扩展新 response_kind 时的通用兜底落盘（绝不静默跳过）
            if parsed.valid_items:
                if spec.can_verify_completeness or (
                    not response.refused and not response.truncated and parsed.is_complete_format
                ):
                    valid_pairs = sorted(parsed.valid_items.items(), key=lambda kv: kv[0])
                    for idx, (uid, custom_content) in enumerate(valid_pairs):
                        vid = self.store.append_artifact_version_in_tx(
                            conn,
                            artifact_id=uid,
                            artifact_kind=spec.artifact_kind,
                            content=custom_content,
                            source_order_id=order["order_id"],
                            source_attempt_id=attempt_id,
                            basis_versions=basis,
                            created_at=now,
                        )
                        adopted_updates.append(
                            (spec.artifact_kind, uid, vid, f"order:{order['order_id']}")
                        )
                        saved_unit_ids.add(uid)
                        if idx == 0 and len(valid_pairs) >= 2:
                            self.fault_injector.maybe_trigger("during_apply_after_partial_artifacts")
            elif not response.refused and not response.truncated and parsed.is_complete_format:
                raise DispatchError(
                    f"工序 {spec.name!r}（response_kind={spec.response_kind!r}）声明完成却未产生可保存成果"
                )

        # 故障注入点：写新成果后、换采用版本前
        if adopted_updates:
            self.fault_injector.maybe_trigger("during_apply_after_write_artifacts")

        # 6. Step B：换采用版本（按种类＋对象号）
        for art_kind, art_id, vid, reason in adopted_updates:
            self.store.set_adopted_version_in_tx(
                conn,
                artifact_kind=art_kind,
                artifact_id=art_id,
                version_id=vid,
                reason=reason,
                updated_at=now,
            )

        if adopted_updates:
            self.fault_injector.maybe_trigger("during_apply_after_switch_adopted")

        # 7. Step C：按收场表更新派工单状态、尚缺部分、拆分状态与连着失手
        self._apply_settlement_table_in_tx(
            conn,
            order=order,
            att=att,
            response=response,
            parsed=parsed,
            saved_unit_ids=saved_unit_ids,
            now=now,
        )

        self.fault_injector.maybe_trigger("during_apply_after_update_order")

    def _is_attempt_late_in_tx(
        self, conn: sqlite3.Connection, order: sqlite3.Row, att: sqlite3.Row
    ) -> bool:
        if int(att["is_superseded"]) == 1:
            return True
        if order["status"] in TERMINAL_ORDER_STATUSES:
            return True
        # 使用 SQLite 单调 rowid 判断本单（或同一拆分份）是否已有更新的发送发出，不受同时间戳影响
        cur_rowid_row = conn.execute(
            "SELECT rowid FROM send_attempts WHERE attempt_id = ?",
            (att["attempt_id"],),
        ).fetchone()
        if cur_rowid_row is None:
            return False
        cur_rowid = int(cur_rowid_row[0])
        part_index = att["part_index"]
        if part_index is None:
            newer = conn.execute(
                """
                SELECT 1 FROM send_attempts
                WHERE order_id = ? AND rowid > ?
                  AND outcome != 'not_accepted' AND outcome != 'connector_unavailable'
                LIMIT 1
                """,
                (order["order_id"], cur_rowid),
            ).fetchone()
        else:
            newer = conn.execute(
                """
                SELECT 1 FROM send_attempts
                WHERE order_id = ? AND part_index = ? AND rowid > ?
                  AND outcome != 'not_accepted' AND outcome != 'connector_unavailable'
                LIMIT 1
                """,
                (order["order_id"], part_index, cur_rowid),
            ).fetchone()
        return newer is not None

    def _consume_attempt_quota_in_tx(
        self, conn: sqlite3.Connection, order: sqlite3.Row, att: sqlite3.Row
    ) -> None:
        reason = att["attempt_reason"]
        if reason == "retry_with_feedback" and int(order["retry_with_feedback_used"]) == 0:
            conn.execute(
                "UPDATE work_orders SET retry_with_feedback_used = 1 WHERE order_id = ?",
                (order["order_id"],),
            )
        elif reason == "reissue" and int(order["reissue_used"]) == 0:
            conn.execute(
                "UPDATE work_orders SET reissue_used = 1 WHERE order_id = ?",
                (order["order_id"],),
            )

    def _settle_attempt_cost_in_tx(
        self,
        conn: sqlite3.Connection,
        att: sqlite3.Row,
        response: ConnectorResponse,
        *,
        outcome: str,
        now: float,
    ) -> None:
        if _believable(response.actual_cost_micros):
            actual_cost = int(response.actual_cost_micros)
            cost_estimated = 0
        else:
            # 已受理但没有可信用量/费用：按最高可能费用保守落账（不崩溃、不记 0 元），查明后再更正这一笔
            actual_cost = int(att["reserved_max_cost_micros"])
            cost_estimated = 1
        conn.execute(
            """
            UPDATE send_attempts
            SET actual_cost_micros = ?,
                cost_estimated = ?,
                accounting_state = 'settled',
                outcome = ?,
                settled_at = ?,
                response_processed = 1
            WHERE attempt_id = ?
            """,
            (actual_cost, cost_estimated, outcome, now, att["attempt_id"]),
        )

    def _apply_settlement_table_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order: sqlite3.Row,
        att: sqlite3.Row,
        response: ConnectorResponse,
        parsed: Any,
        saved_unit_ids: set[str],
        now: float,
    ) -> None:
        spec = self.registry.get(order["process_name"])
        remaining_units = [WorkUnit.from_dict(u) for u in json.loads(order["remaining_units_json"])]
        if saved_unit_ids:
            remaining_units = [u for u in remaining_units if u.unit_id not in saved_unit_ids]

        # 判断本份/本单是否已拆
        if int(order["split_used"]) == 1 and order["split_parts_json"]:
            self._settle_split_part_in_tx(
                conn,
                order=order,
                att=att,
                response=response,
                parsed=parsed,
                remaining_units=remaining_units,
                now=now,
            )
            return

        # --- 未拆分的派工单 ---
        if parsed.out_of_scope_ids:
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                attempt_id=att["attempt_id"],
                event_type="out_of_scope_items_rejected",
                detail={"out_of_scope_ids": list(parsed.out_of_scope_ids)},
                created_at=now,
            )

        if spec.can_verify_completeness:
            # 对认得出的活：范围外条目已被拒收不入库；只要本单所有应办单位均已拿到无冲突合格成果，
            # 绝不为了空 remaining_units=[] 再发一次付费请求。
            all_done = len(remaining_units) == 0 and not parsed.conflicting_ids
        else:
            all_done = not response.refused and not response.truncated and parsed.is_complete_format

        if all_done:
            note = self._build_completion_note_in_tx(conn, order["order_id"], spec.storage_mode)
            conn.execute(
                """
                UPDATE work_orders
                SET remaining_units_json = '[]',
                    pending_feedback = NULL,
                    completion_note = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (note, now, order["order_id"]),
            )
            self._finalize_order_in_tx(conn, order["order_id"], status="completed", reason=None, now=now)
            return

        # 未完成：严格照收场表分情形决定下一步
        # 更新已收下合格项后的 remaining_units
        remaining_json = json.dumps([u.to_dict() for u in remaining_units], ensure_ascii=False)
        scope_units = (
            remaining_units
            if spec.can_verify_completeness
            else [WorkUnit.from_dict(u) for u in json.loads(order["target_units_json"])]
        )

        if order["single_send"]:  # 只准发这一次：收下的照收，其余记没办成，再点头是另一张单
            conn.execute("UPDATE work_orders SET remaining_units_json = ?, updated_at = ? WHERE order_id = ?",
                         (remaining_json, now, order["order_id"]))
            self._finalize_order_in_tx(conn, order["order_id"], status="failed", now=now, reason="single_send_refused" if response.refused
                                       else "single_send_truncated" if response.truncated else "single_send_incomplete")
            return

        # 1. 拒答行：能拆就拆，不能拆就记没办成（不用带毛病再派）
        if response.refused:
            if spec.can_split_units(scope_units):
                self._split_order_in_tx(
                    conn,
                    order_id=order["order_id"],
                    scope_units=scope_units,
                    remaining_json=remaining_json,
                    reason_tag="refused_split",
                    now=now,
                )
            else:
                conn.execute(
                    "UPDATE work_orders SET remaining_units_json = ?, updated_at = ? WHERE order_id = ?",
                    (remaining_json, now, order["order_id"]),
                )
                self._finalize_order_in_tx(
                    conn, order["order_id"], status="failed", reason="refused_unsplittable", now=now
                )
            return

        # 2. 因太长截断行：能拆的直接拆（不按原样大小再派）；不能拆的照形式坏件办
        if response.truncated:
            if spec.can_split_units(scope_units):
                self._split_order_in_tx(
                    conn,
                    order_id=order["order_id"],
                    scope_units=scope_units,
                    remaining_json=remaining_json,
                    reason_tag="truncated_split",
                    now=now,
                )
                return
            # 不能拆：照形式坏件办（若还有带毛病再派机会，则带毛病再派；否则记没办成）
            feedback = "上次输出因过长被截断，请完整按规定格式输出未完成部分。"
            if parsed.format_errors:
                feedback += " 具体问题：" + "；".join(parsed.format_errors)
            self._retry_or_split_or_fail_in_tx(
                conn,
                order=order,
                spec_can_split=False,
                scope_units=scope_units,
                remaining_json=remaining_json,
                feedback=feedback,
                fail_reason="truncated_unsplittable_exhausted",
                now=now,
            )
            return

        # 3. 认得出的活只交回一部分 / 认不出的活回件不完整 / 形式坏件
        errors = parsed.format_errors or ["回件形式不符合规定格式"]
        feedback = "上次交回存在以下格式或范围毛病，请严格按格式修正：" + "；".join(errors)
        self._retry_or_split_or_fail_in_tx(
            conn,
            order=order,
            spec_can_split=spec.can_split_units(scope_units),
            scope_units=scope_units,
            remaining_json=remaining_json,
            feedback=feedback,
            fail_reason="format_error_exhausted",
            now=now,
        )

    def _retry_or_split_or_fail_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order: sqlite3.Row,
        spec_can_split: bool,
        scope_units: list[WorkUnit],
        remaining_json: str,
        feedback: str,
        fail_reason: str,
        now: float,
    ) -> None:
        # 优先使用“带毛病再派一次”（补缺也用这一次）；绝不原样重发，必须写入具体 feedback
        if int(order["retry_with_feedback_used"]) == 0:
            conn.execute(
                """
                UPDATE work_orders
                SET status = 'pending',
                    remaining_units_json = ?,
                    next_attempt_reason = 'retry_with_feedback',
                    pending_feedback = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (remaining_json, feedback, now, order["order_id"]),
            )
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                event_type="scheduled_retry_with_feedback",
                detail={"feedback": feedback},
                created_at=now,
            )
            return

        # 已用过“带毛病再派”：能拆就拆；不能拆就记没办成
        if spec_can_split and int(order["split_used"]) == 0:
            self._split_order_in_tx(
                conn,
                order_id=order["order_id"],
                scope_units=scope_units,
                remaining_json=remaining_json,
                reason_tag="retry_failed_split",
                now=now,
            )
            return

        conn.execute(
            "UPDATE work_orders SET remaining_units_json = ?, updated_at = ? WHERE order_id = ?",
            (remaining_json, now, order["order_id"]),
        )
        self._finalize_order_in_tx(conn, order["order_id"], status="failed", reason=fail_reason, now=now)

    def _split_order_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order_id: str,
        scope_units: list[WorkUnit],
        remaining_json: str,
        reason_tag: str,
        now: float,
    ) -> None:
        mid = len(scope_units) // 2
        part0_units = [u.to_dict() for u in scope_units[:mid]]
        part1_units = [u.to_dict() for u in scope_units[mid:]]
        parts = [
            {
                "part_index": 0,
                "units": part0_units,
                "status": "pending",
                "failure_reason": None,
            },
            {
                "part_index": 1,
                "units": part1_units,
                "status": "pending",
                "failure_reason": None,
            },
        ]
        conn.execute(
            """
            UPDATE work_orders
            SET status = 'pending',
                remaining_units_json = ?,
                split_used = 1,
                split_parts_json = ?,
                active_part_index = 0,
                next_attempt_reason = 'split',
                pending_feedback = NULL,
                updated_at = ?
            WHERE order_id = ?
            """,
            (remaining_json, json.dumps(parts, ensure_ascii=False), now, order_id),
        )
        self.store._append_event(
            conn,
            order_id=order_id,
            event_type="order_split",
            detail={
                "reason": reason_tag,
                "part0_units": [u["unit_id"] for u in part0_units],
                "part1_units": [u["unit_id"] for u in part1_units],
            },
            created_at=now,
        )

    def _settle_split_part_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order: sqlite3.Row,
        att: sqlite3.Row,
        response: ConnectorResponse,
        parsed: Any,
        remaining_units: list[WorkUnit],
        now: float,
    ) -> None:
        """拆成两份以后的收场：两份不再各自再派、再拆，一份失败另一份照常办。"""
        spec = self.registry.get(order["process_name"])
        parts = json.loads(order["split_parts_json"])
        part_idx = int(att["part_index"])
        part = parts[part_idx]
        part_unit_ids = {u["unit_id"] for u in part["units"]}
        remaining_in_part = [u for u in remaining_units if u.unit_id in part_unit_ids]

        if parsed.out_of_scope_ids:
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                attempt_id=att["attempt_id"],
                event_type="out_of_scope_items_rejected",
                detail={"out_of_scope_ids": list(parsed.out_of_scope_ids), "part_index": part_idx},
                created_at=now,
            )

        if spec.can_verify_completeness:
            part_ok = len(remaining_in_part) == 0 and not parsed.conflicting_ids
        else:
            part_ok = not response.refused and not response.truncated and parsed.is_complete_format

        if part_ok:
            part["status"] = "completed"
            part["failure_reason"] = None
        else:
            part["status"] = "failed"
            if response.refused:
                part["failure_reason"] = "split_part_refused"
            elif response.truncated:
                part["failure_reason"] = "split_part_truncated"
            else:
                part["failure_reason"] = "split_part_format_error"

        remaining_json = json.dumps([u.to_dict() for u in remaining_units], ensure_ascii=False)
        self._advance_split_order_in_tx(conn, order, parts, remaining_json, now=now)

    def _advance_split_order_in_tx(
        self,
        conn: sqlite3.Connection,
        order: sqlite3.Row,
        parts: list[dict[str, Any]],
        remaining_json: str,
        *,
        now: float,
    ) -> None:
        pending_parts = [p for p in parts if p["status"] == "pending"]
        if pending_parts:
            next_part = pending_parts[0]
            conn.execute(
                """
                UPDATE work_orders
                SET status = 'pending',
                    remaining_units_json = ?,
                    split_parts_json = ?,
                    active_part_index = ?,
                    next_attempt_reason = 'split',
                    updated_at = ?
                WHERE order_id = ?
                """,
                (
                    remaining_json,
                    json.dumps(parts, ensure_ascii=False),
                    int(next_part["part_index"]),
                    now,
                    order["order_id"],
                ),
            )
            return

        # 两份都已经有了交代（全部为 completed 或 failed）
        all_completed = all(p["status"] == "completed" for p in parts)
        spec = self.registry.get(order["process_name"])
        note = (
            self._build_completion_note_in_tx(conn, order["order_id"], spec.storage_mode)
            if all_completed
            else "拆分后部分或全部未办成，已收下的合格成果保留"
        )
        conn.execute(
            """
            UPDATE work_orders
            SET remaining_units_json = ?,
                split_parts_json = ?,
                active_part_index = NULL,
                completion_note = ?,
                updated_at = ?
            WHERE order_id = ?
            """,
            (remaining_json, json.dumps(parts, ensure_ascii=False), note, now, order["order_id"]),
        )
        if all_completed:
            self._finalize_order_in_tx(conn, order["order_id"], status="completed", reason=None, now=now)
        else:
            failed_reasons = [
                f"part{p['part_index']}:{p.get('failure_reason')}"
                for p in parts
                if p["status"] == "failed"
            ]
            self._finalize_order_in_tx(
                conn,
                order["order_id"],
                status="failed",
                reason=",".join(failed_reasons),
                now=now,
            )

    def _build_completion_note_in_tx(
        self, conn: sqlite3.Connection, order_id: str, storage_mode: str
    ) -> str:
        if storage_mode == "findings":
            cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM findings_records WHERE order_id = ? AND adopted = 1",
                    (order_id,),
                ).fetchone()[0]
            )
            if cnt == 0:
                return "本次查验办完，未发现疑问（不代表已证明正确）"
            return f"本次查验办完，共收下 {cnt} 条疑问"
        return "已交"

    def _finalize_order_in_tx(
        self,
        conn: sqlite3.Connection,
        order_id: str,
        *,
        status: str,
        reason: str | None,
        now: float,
    ) -> None:
        """写入派工单最终交代并统一计算连着失手：已交的清零，没办成的加一，数满就停办。"""
        assert status in ("completed", "failed")
        meta = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
        assert meta is not None
        next_seq = int(meta["finalized_seq_counter"]) + 1
        epoch = int(meta["consecutive_epoch"])

        conn.execute(
            """
            UPDATE work_orders
            SET status = ?,
                finalized_at = ?,
                finalized_seq = ?,
                finalized_epoch = ?,
                failure_reason = ?,
                updated_at = ?
            WHERE order_id = ?
            """,
            (status, now, next_seq, epoch, reason, now, order_id),
        )

        # 旧发送全部标为已失效（如果还有更早的迟件未来送达，只存档不盖新稿）
        conn.execute(
            "UPDATE send_attempts SET is_superseded = 1 WHERE order_id = ?",
            (order_id,),
        )

        cur_consec = int(meta["consecutive_failures"])
        run_state = meta["run_state"]
        stop_reason = meta["stop_reason"]

        if status == "completed":
            # 中间有一张已交就从头数；若此前已经停止，不自动重新开工
            new_consec = 0
        else:
            new_consec = cur_consec + 1
            if new_consec >= self.config.consecutive_failure_limit and run_state == "running":
                run_state = "stopped"
                stop_reason = "consecutive_failures"
                self.store._append_event(
                    conn,
                    order_id=order_id,
                    event_type="consecutive_failures_triggered_stop",
                    detail={
                        "consecutive_failures": new_consec,
                        "limit": self.config.consecutive_failure_limit,
                    },
                    created_at=now,
                )

        conn.execute(
            """
            UPDATE book_meta
            SET finalized_seq_counter = ?,
                consecutive_failures = ?,
                run_state = ?,
                stop_reason = ?,
                updated_at = ?
            WHERE id = 1
            """,
            (next_seq, new_consec, run_state, stop_reason, now),
        )
        self.store._append_event(
            conn,
            order_id=order_id,
            event_type=f"order_{status}",
            detail={
                "finalized_seq": next_seq,
                "finalized_epoch": epoch,
                "reason": reason,
                "consecutive_failures": new_consec,
            },
            created_at=now,
        )

    # --- 没受理、连接不可用、结果不明与查询 ---

    @staticmethod
    def _already_let_go_in_tx(conn: sqlite3.Connection, attempt_id: str) -> bool:
        """占额早已放掉的（补发还没出门，原件先到，撤回了）：收场已经办过，不再办第二次，不然会把办好的单子又改回待派。"""
        row = conn.execute("SELECT accounting_state FROM send_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
        if row is None or row[0] != "released":
            return False
        conn.execute("UPDATE send_attempts SET outcome = 'late_archived', response_processed = 1 WHERE attempt_id = ? AND outcome = 'received_unprocessed'", (attempt_id,))
        return True

    def _handle_not_accepted_in_tx(
        self,
        conn: sqlite3.Connection,
        order: sqlite3.Row,
        att: sqlite3.Row,
        response: ConnectorResponse,
        *,
        now: float,
    ) -> None:
        """对方明说没受理：不算次数、当即放掉占额、回到待派、超时则全书暂停。单子已经有了交代的，只放占额。"""
        if self._already_let_go_in_tx(conn, att["attempt_id"]):
            return
        safe_detail = _strip_local_paths(
            response.error_message or response.error_code or "not_accepted"
        )
        conn.execute(
            """
            UPDATE send_attempts
            SET actual_cost_micros = 0,
                cost_estimated = 0,
                accounting_state = 'released',
                outcome = 'not_accepted',
                received_at = COALESCE(received_at, ?),
                settled_at = ?,
                response_processed = 1,
                error_detail = ?
            WHERE attempt_id = ?
            """,
            (now, now, safe_detail, att["attempt_id"]),
        )
        if order["status"] in TERMINAL_ORDER_STATUSES:
            return
        if order["single_send"]:
            self._finalize_order_in_tx(conn, order["order_id"], status="failed", reason="single_send_not_accepted", now=now)
            return
        wait_start = (
            float(order["not_accepted_wait_started_at"])
            if order["not_accepted_wait_started_at"] is not None
            else now
        )
        next_retry = now + self.config.not_accepted_retry_interval_seconds

        # 若已拆分，把本份恢复为 pending
        split_parts_json = order["split_parts_json"]
        if split_parts_json and att["part_index"] is not None:
            parts = json.loads(split_parts_json)
            parts[int(att["part_index"])]["status"] = "pending"
            split_parts_json = json.dumps(parts, ensure_ascii=False)

        # 若本次发送此前因强杀/不明提前扣过 retry_with_feedback_used 或 reissue_used，
        # 且现已查明对方根本没受理、本单也无其他已受理的同原因发送，没受理不算次数，必须复位回 0。
        reason_used_col: str | None = None
        if att["attempt_reason"] == "retry_with_feedback" and int(order["retry_with_feedback_used"]) == 1:
            reason_used_col = "retry_with_feedback_used"
        elif att["attempt_reason"] == "reissue" and int(order["reissue_used"]) == 1:
            reason_used_col = "reissue_used"
        reset_quota_sql = ""
        if reason_used_col is not None:
            other_used = conn.execute(
                """
                SELECT 1 FROM send_attempts
                WHERE order_id = ? AND attempt_id != ? AND attempt_reason = ?
                  AND outcome NOT IN ('not_accepted', 'connector_unavailable')
                LIMIT 1
                """,
                (order["order_id"], att["attempt_id"], att["attempt_reason"]),
            ).fetchone()
            if other_used is None:
                reset_quota_sql = f", {reason_used_col} = 0"

        conn.execute(
            f"""
            UPDATE work_orders
            SET status = 'pending',
                split_parts_json = ?,
                not_accepted_wait_started_at = ?,
                not_accepted_next_retry_at = ?,
                updated_at = ?{reset_quota_sql}
            WHERE order_id = ?
            """,
            (split_parts_json, wait_start, next_retry, now, order["order_id"]),
        )

        # 若已到没受理等待上限：全书暂停，不记没办成，成果都在
        if now - wait_start >= self.config.not_accepted_wait_seconds:
            conn.execute(
                """
                UPDATE book_meta
                SET run_state = 'paused', stop_reason = 'not_accepted_timeout', updated_at = ?
                WHERE id = 1 AND run_state = 'running'
                """,
                (now,),
            )
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                attempt_id=att["attempt_id"],
                event_type="not_accepted_timeout_paused",
                detail={"wait_started_at": wait_start, "elapsed": now - wait_start},
                created_at=now,
            )
        else:
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                attempt_id=att["attempt_id"],
                event_type="not_accepted_released",
                detail={
                    "wait_started_at": wait_start,
                    "next_retry_at": next_retry,
                    "error_code": _strip_local_paths(response.error_code or "") or None,
                    "error_detail": safe_detail,
                },
                created_at=now,
            )
        self._return_unsent_reissues_in_tx(conn, now)

    def _handle_connector_unavailable_in_tx(
        self,
        conn: sqlite3.Connection,
        order: sqlite3.Row,
        att: sqlite3.Row,
        response: ConnectorResponse,
        *,
        now: float,
    ) -> None:
        """点名连接确认不可用：放掉占额、停下说明，绝不改用另一条连接。单子已经有了交代的，不动它。"""
        if self._already_let_go_in_tx(conn, att["attempt_id"]):
            return
        safe_detail = _strip_local_paths(
            response.error_message or response.error_code or "connector_unavailable"
        )
        conn.execute(
            """
            UPDATE send_attempts
            SET actual_cost_micros = 0,
                cost_estimated = 0,
                accounting_state = 'released',
                outcome = 'connector_unavailable',
                received_at = COALESCE(received_at, ?),
                settled_at = ?,
                response_processed = 1,
                error_detail = ?
            WHERE attempt_id = ?
            """,
            (
                now,
                now,
                safe_detail,
                att["attempt_id"],
            ),
        )
        split_parts_json = order["split_parts_json"]
        if split_parts_json and att["part_index"] is not None:
            parts = json.loads(split_parts_json)
            parts[int(att["part_index"])]["status"] = "pending"
            split_parts_json = json.dumps(parts, ensure_ascii=False)
        conn.execute(
            """
            UPDATE work_orders
            SET status = 'pending', split_parts_json = ?, updated_at = ?
            WHERE order_id = ? AND status NOT IN ('completed', 'failed', 'voided')
            """,
            (split_parts_json, now, order["order_id"]),
        )
        if order["single_send"] and order["status"] not in TERMINAL_ORDER_STATUSES:
            self._finalize_order_in_tx(conn, order["order_id"], status="failed", reason="single_send_unavailable", now=now)
        stop_msg = _strip_local_paths(
            f"connector_unavailable:{response.error_code or response.error_message or 'unavailable'}"
        )
        conn.execute(
            """
            UPDATE book_meta
            SET run_state = 'stopped', stop_reason = ?, updated_at = ?
            WHERE id = 1
            """,
            (stop_msg, now),
        )
        self.store._append_event(
            conn,
            order_id=order["order_id"],
            attempt_id=att["attempt_id"],
            event_type="connector_unavailable_stopped",
            detail={"reason": stop_msg},
            created_at=now,
        )
        self._return_unsent_reissues_in_tx(conn, now)

    def _transition_attempt_to_uncertain_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        attempt_id: str,
        order_id: str,
        part_index: int | None,
        attempt_reason: str,
        error_detail: str,
        now: float,
    ) -> None:
        """进入结果不明：按最高可能费用落账不退额；若本次为补发则补发机会已用。早已撤回、占额放掉的不再改成不明。"""
        if self._already_let_go_in_tx(conn, attempt_id):
            return
        safe_error_detail = _strip_local_paths(error_detail)
        conn.execute(
            """
            UPDATE send_attempts
            SET accounting_state = 'uncertain_charged',
                outcome = 'uncertain',
                error_detail = ?
            WHERE attempt_id = ?
            """,
            (safe_error_detail, attempt_id),
        )
        order = conn.execute(
            "SELECT * FROM work_orders WHERE order_id = ?", (order_id,)
        ).fetchone()
        assert order is not None
        if attempt_reason == "retry_with_feedback" and int(order["retry_with_feedback_used"]) == 0:
            conn.execute(
                "UPDATE work_orders SET retry_with_feedback_used = 1 WHERE order_id = ?",
                (order_id,),
            )
        elif attempt_reason == "reissue" and int(order["reissue_used"]) == 0:
            conn.execute(
                "UPDATE work_orders SET reissue_used = 1 WHERE order_id = ?",
                (order_id,),
            )

        split_parts_json = order["split_parts_json"]
        if split_parts_json and part_index is not None:
            parts = json.loads(split_parts_json)
            parts[int(part_index)]["status"] = "uncertain"
            split_parts_json = json.dumps(parts, ensure_ascii=False)

        conn.execute(
            """
            UPDATE work_orders
            SET status = 'uncertain',
                split_parts_json = ?,
                not_accepted_wait_started_at = NULL,
                not_accepted_next_retry_at = NULL,
                updated_at = ?
            WHERE order_id = ? AND status NOT IN ('completed', 'failed', 'voided')
            """,
            (split_parts_json, now, order_id),
        )
        self.store._append_event(
            conn,
            order_id=order_id,
            attempt_id=attempt_id,
            event_type="attempt_uncertain",
            detail={"error_detail": safe_error_detail, "part_index": part_index},
            created_at=now,
        )

    def reconcile_uncertain_and_estimated(self) -> dict[str, int]:
        """推进所有结果不明发送的查询/超时收场，并核对缺失用量的预估账更正。"""
        stats = {
            "queried_completed": 0,
            "queried_not_accepted": 0,
            "scheduled_reissue": 0,
            "uncertain_failed": 0,
            "costs_corrected": 0,
        }
        # 全书停着时什么都不发，连查询也不发，等读者继续以后再查
        meta = self.store.get_book_meta()
        if meta["run_state"] == "stopped":
            return stats

        now = self._now()
        connector = self._get_selected_connector()

        # 1. 先检查并更正所有按最高费用保守落账、后来查明实际收费的发送
        est_rows = self.store.conn.execute(
            """
            SELECT attempt_id, order_id, provider_request_id, actual_cost_micros
            FROM send_attempts
            WHERE accounting_state = 'settled' AND cost_estimated = 1
            """
        ).fetchall()
        for r in est_rows:
            qres = connector.query(r["attempt_id"], r["provider_request_id"])
            if qres.state == "cost_resolved" and qres.resolved_cost_micros is not None:
                with self.store.immediate_transaction() as conn:
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET actual_cost_micros = ?, cost_estimated = 0, settled_at = ?
                        WHERE attempt_id = ? AND cost_estimated = 1
                        """,
                        (int(qres.resolved_cost_micros), now, r["attempt_id"]),
                    )
                    self.store._append_event(
                        conn,
                        order_id=r["order_id"],
                        attempt_id=r["attempt_id"],
                        event_type="cost_corrected",
                        detail={
                            "old_cost_micros": int(r["actual_cost_micros"]),
                            "new_cost_micros": int(qres.resolved_cost_micros),
                        },
                        created_at=now,
                    )
                stats["costs_corrected"] += 1

        # 1b. 已替代或作废的结果不明发送也要继续查询查清费用并原地更正（不改动书稿和派工单状态，第 19/20 号）
        sup_uncertain_rows = self.store.conn.execute(
            """
            SELECT attempt_id, order_id, provider_request_id, reserved_max_cost_micros
            FROM send_attempts
            WHERE accounting_state = 'uncertain_charged' AND is_superseded = 1
            """
        ).fetchall()
        for r in sup_uncertain_rows:
            qres = connector.query(r["attempt_id"], r["provider_request_id"])
            if qres.state == "not_accepted":
                with self.store.immediate_transaction() as conn:
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET actual_cost_micros = 0,
                            cost_estimated = 0,
                            accounting_state = 'released',
                            outcome = 'late_archived',
                            settled_at = ?,
                            response_processed = 1
                        WHERE attempt_id = ? AND accounting_state = 'uncertain_charged'
                        """,
                        (now, r["attempt_id"]),
                    )
                    self.store._append_event(
                        conn,
                        order_id=r["order_id"],
                        attempt_id=r["attempt_id"],
                        event_type="superseded_uncertain_released",
                        detail={"old_reserved_micros": int(r["reserved_max_cost_micros"])},
                        created_at=now,
                    )
                stats["costs_corrected"] += 1
            elif qres.state == "cost_resolved" and qres.resolved_cost_micros is not None:
                with self.store.immediate_transaction() as conn:
                    conn.execute(
                        """
                        UPDATE send_attempts
                        SET actual_cost_micros = ?,
                            cost_estimated = 0,
                            accounting_state = 'settled',
                            outcome = 'late_archived',
                            settled_at = ?,
                            response_processed = 1
                        WHERE attempt_id = ? AND accounting_state = 'uncertain_charged'
                        """,
                        (int(qres.resolved_cost_micros), now, r["attempt_id"]),
                    )
                    self.store._append_event(
                        conn,
                        order_id=r["order_id"],
                        attempt_id=r["attempt_id"],
                        event_type="superseded_uncertain_cost_corrected",
                        detail={
                            "old_reserved_micros": int(r["reserved_max_cost_micros"]),
                            "new_cost_micros": int(qres.resolved_cost_micros),
                        },
                        created_at=now,
                    )
                stats["costs_corrected"] += 1
            elif qres.state == "completed" and qres.response is not None:
                # 查明对方实际办过但本发送已被替代：只存档并按实花结清，绝不覆盖新稿
                self.persist_raw_response(qres.response)
                self._apply_persisted_response(r["attempt_id"])
                stats["costs_corrected"] += 1

        # 2. 检查所有结果不明的发送（先查，能查清照结果办；查不到且到上限看能否补发）
        uncertain_rows = self.store.conn.execute(
            """
            SELECT a.*, o.status AS order_status, o.reissue_used, o.split_used, o.split_parts_json
            FROM send_attempts a
            JOIN work_orders o ON o.order_id = a.order_id
            WHERE a.outcome = 'uncertain' AND a.is_superseded = 0
            ORDER BY a.sent_at ASC
            """
        ).fetchall()
        for r in uncertain_rows:
            qres = connector.query(r["attempt_id"], r["provider_request_id"])
            if qres.state == "completed" and qres.response is not None:
                # 查明对方已经办理：不补发，直接落盘并按原回件处理
                self.persist_raw_response(qres.response)
                self._apply_persisted_response(r["attempt_id"])
                stats["queried_completed"] += 1
                continue
            if qres.state == "not_accepted":
                # 查明对方确定没受理：放掉占额，按没受理办
                with self.store.immediate_transaction() as conn:
                    order = conn.execute(
                        "SELECT * FROM work_orders WHERE order_id = ?", (r["order_id"],)
                    ).fetchone()
                    att = conn.execute(
                        "SELECT * FROM send_attempts WHERE attempt_id = ?", (r["attempt_id"],)
                    ).fetchone()
                    if order is not None and att is not None and att["outcome"] == "uncertain":
                        self._handle_not_accepted_in_tx(
                            conn,
                            order,
                            att,
                            ConnectorResponse(
                                attempt_id=r["attempt_id"],
                                status="not_accepted",
                                error_code="queried_not_accepted",
                            ),
                            now=now,
                        )
                        stats["queried_not_accepted"] += 1
                continue

            # 查不到：检查从发送起算是否到达结果不明等待上限（只等一段，重启不重来）
            elapsed = now - float(r["sent_at"])
            if elapsed < self.config.uncertain_wait_seconds:
                continue

            with self.store.immediate_transaction() as conn:
                att = conn.execute(
                    "SELECT * FROM send_attempts WHERE attempt_id = ?", (r["attempt_id"],)
                ).fetchone()
                order = conn.execute(
                    "SELECT * FROM work_orders WHERE order_id = ?", (r["order_id"],)
                ).fetchone()
                if (
                    att is None
                    or order is None
                    or att["outcome"] != "uncertain"
                    or int(att["is_superseded"]) == 1
                    or order["status"] in TERMINAL_ORDER_STATUSES
                ):
                    continue

                # 补发机会还在的：保持原发送有效（is_superseded=0）直到真正过闸另行发出补发
                if order["single_send"]:  # 只准发一次的，不问补发，等到头就算没办成
                    self._fail_uncertain_in_tx(conn, att, order, "single_send_uncertain", now)
                    stats["uncertain_failed"] += 1
                elif int(order["reissue_used"]) == 0:
                    stats["scheduled_reissue"] += 1
                else:
                    # 补发机会已用完或补发本身也没回音：这一份记没办成
                    self._fail_uncertain_in_tx(conn, att, order, "uncertain_reissue_exhausted", now)
                    stats["uncertain_failed"] += 1

        return stats

    def _fail_uncertain_in_tx(self, conn: sqlite3.Connection, att: sqlite3.Row, order: sqlite3.Row, reason: str, now: float) -> None:
        """结果不明的这一份不再等：记没办成。占着的最高费用照留，日后回件到了仍照实更正。"""
        conn.execute("UPDATE send_attempts SET is_superseded = 1 WHERE attempt_id = ?", (att["attempt_id"],))
        if int(order["split_used"]) == 1 and order["split_parts_json"] and att["part_index"] is not None:
            parts = json.loads(order["split_parts_json"])
            parts[int(att["part_index"])]["status"] = "failed"
            parts[int(att["part_index"])]["failure_reason"] = reason
            self._advance_split_order_in_tx(conn, order, parts, order["remaining_units_json"], now=now)
        else:
            self._finalize_order_in_tx(conn, order["order_id"], status="failed", reason=reason, now=now)

    def uncertain_items(self) -> list[dict[str, Any]]:
        """没有回音的每一件，照这个派工自己的钟、等待时限和连接算。"""
        return unanswered.items(self.store, now=self._now(), wait_seconds=self.config.uncertain_wait_seconds, registry=self.registry,
                                connector=self.connectors.get(self.store.get_book_meta()["selected_connector_name"]))

    def _answer(self, attempt: str, token: str) -> dict[str, Any]:
        """在事务里把这一件重新算一遍，码对得上才算读者看过的就是它。"""
        found = next((i for i in self.uncertain_items() if i["attempt"] == attempt), None)
        if found is None:
            raise commission.StaleConfirmation("这一件已经有了交代，不用再定。什么都没有动")
        if found["token"] != token:
            raise commission.StaleConfirmation("给的码对不上这一件现在的样子：占额、型号变过，或者停过。请重新看过再定。什么都没有动")
        return found

    def grant_reissue(self, attempt: str, token: str, *, going: Callable[[], bool] = lambda: False) -> dict[str, Any]:
        """读者同意这一次再付：只准补发这一个发送号，只准一次。这里不发，过闸时照同一个码再核；交回这一件。同一次点两下只算一条。

        going 是读者答应的只是“先记下”时给的：此刻书已经在办，记下就会马上发，那就不记，请他重看。"""
        with self.store.immediate_transaction() as conn:
            if self.store.get_book_meta()["run_state"] == "running" and going():
                raise commission.StaleConfirmation("书刚刚开始办理，现在批准会马上补发。没有记下，也没有发送，请重新看过再决定")
            found = self._answer(attempt, token)
            if not found["can_reissue"]:
                raise ValueError(f"现在不能补发这一件：{found['why_not']}")
            self.grant_in_tx(conn, found)
            self.question_answered_in_tx(conn)
        return {**found, "granted": True}

    def grant_in_tx(self, conn: sqlite3.Connection, found: dict[str, Any]) -> None:
        """记下准许补发这一件。found 是同一个事务里刚算过、核过码的那一件；整批定去留时逐件从这里记，和单件是同一笔。"""
        attempt, detail = found["attempt"], {k: found[k] for k in ("order", "model", "reserved", "again")}
        decision, new = decisions.record(conn, decisions.REISSUE, attempt, found["token"], detail)
        if decision.used_for is not None:
            raise commission.StaleConfirmation("这一条准许已经用过了。什么都没有动")
        if new or found["choice"] == "kept" or attempt in unanswered.asked(conn):  # 留着以后、重新问过以后又准许：最后说的算，哪怕码和先前那次一样
            self.store._append_event(conn, order_id=found["order"], attempt_id=attempt, event_type=unanswered.AGREED,
                                     detail={**detail, "decision": decision.number}, created_at=self._now())

    def keep_waiting(self, attempt: str, token: str) -> dict[str, Any]:
        """读者说先留着：记下来，不再为这一件提醒。不发，不放额，单子照旧不明、照旧挡着往下办；以后要补发、不补发都行。再点一次不添第二条。"""
        with self.store.immediate_transaction() as conn:
            found = self._answer(attempt, token)
            if found["choice"] == "approved":
                raise ValueError("这一件你已经准许再付一次了，不能又说先留着。要收回准许请先停止发送")
            if found["choice"] != "kept":
                if "keep_waiting" not in found["actions"]:
                    raise ValueError(f"现在还不能定这一件：{found['why_not']}")
                self.keep_in_tx(conn, found)
            return next(i for i in self.uncertain_items() if i["attempt"] == attempt)

    def keep_in_tx(self, conn: sqlite3.Connection, found: dict[str, Any]) -> None:
        if found["choice"] != "kept":
            self.store._append_event(conn, order_id=found["order"], attempt_id=found["attempt"], event_type=unanswered.KEPT,
                                     detail={"reserved": found["reserved"]}, created_at=self._now())

    def decline_reissue(self, attempt: str, token: str) -> dict[str, Any]:
        """读者不要补发这一件：记没办成，先前占着的照最高的留着。别的件不受牵连。"""
        with self.store.immediate_transaction() as conn:
            found = self._answer(attempt, token)
            if not found["can_decline"]:
                raise ValueError(f"现在还不能定这一件：{found['why_not']}")
            self.decline_in_tx(conn, found)
            self.question_answered_in_tx(conn)
        return found

    def decline_in_tx(self, conn: sqlite3.Connection, found: dict[str, Any]) -> None:
        decision, _ = decisions.record(conn, decisions.DECLINE, found["attempt"], found["token"], {k: found[k] for k in ("order", "reserved")})
        decisions.use(conn, decision, found["order"])
        att = conn.execute("SELECT * FROM send_attempts WHERE attempt_id = ?", (found["attempt"],)).fetchone()
        order = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (found["order"],)).fetchone()
        self._fail_uncertain_in_tx(conn, att, order, "uncertain_reissue_declined", self._now())

    def question_answered_in_tx(self, conn: sqlite3.Connection) -> None:
        """为这几件停下来问的，都定完了就换一句话：别让书一直挂着已经答过的问题。停还停着，开工要读者点继续。"""
        asked = conn.execute("SELECT detail_json FROM order_events WHERE event_type = 'gate_blocked_uncertain' ORDER BY event_id DESC LIMIT 1").fetchone()
        if asked is not None and not unanswered.asked(conn):
            conn.execute("UPDATE book_meta SET stop_reason = 'uncertain_answered' WHERE id = 1 AND run_state = 'paused' AND stop_reason = ?",
                         ("connector_unavailable:" + json.loads(asked[0])["reason"],))

    def check_not_accepted_timeouts(self) -> bool:
        """检查处于没受理等待中的单子是否到上限；到了上限全书暂停（不记没办成）。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            meta = conn.execute("SELECT run_state FROM book_meta WHERE id = 1").fetchone()
            if meta is None or meta["run_state"] != "running":
                return False
            rows = conn.execute(
                """
                SELECT order_id, not_accepted_wait_started_at
                FROM work_orders
                WHERE status = 'pending' AND not_accepted_wait_started_at IS NOT NULL
                """
            ).fetchall()
            for r in rows:
                if now - float(r["not_accepted_wait_started_at"]) >= self.config.not_accepted_wait_seconds:
                    conn.execute(
                        """
                        UPDATE book_meta
                        SET run_state = 'paused', stop_reason = 'not_accepted_timeout', updated_at = ?
                        WHERE id = 1
                        """,
                        (now,),
                    )
                    self.store._append_event(
                        conn,
                        order_id=r["order_id"],
                        event_type="not_accepted_timeout_paused",
                        detail={"wait_started_at": float(r["not_accepted_wait_started_at"])},
                        created_at=now,
                    )
                    return True
        return False

    # --- 一本账一道闸：跨进程原子占额、领活并发送 ---

    def claim_next_attempt(self) -> ClaimedAttempt | None:
        """在单一 BEGIN IMMEDIATE 事务内过闸（查停止、查轮次、查在外上限、查额度并占额、领活）。

        保证多进程并发调用时：
        - 同一件活只被一个进程领走一次；
        - 剩的额度只够发一次时，最多只放行一次；
        - 绝不突破同时在外上限；
        - 上一轮全部有了交代才开下一轮。
        """
        now = self._now()
        with self.store.immediate_transaction() as conn:
            meta = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
            assert meta is not None
            if meta["run_state"] != "running" or self.put_down(conn):
                return None

            self._return_unsent_reissues_in_tx(conn, now)  # 旧版办过的书里可能还留着退成普通待派的
            # 1. 一轮全部有了交代才开下一轮（交代包括已交、没办成、作废，不含在办、待派、不明）
            active_round = unanswered.active_round(conn)
            if active_round is None:
                return None

            # 2. 同时在外的派工单上限（一张单只占一个名额；含 in_progress 和 uncertain）
            in_flight_orders = int(conn.execute(f"SELECT COUNT(*) FROM work_orders WHERE status IN ('in_progress', 'uncertain') AND NOT {batches.IS_OUT}").fetchone()[0])

            # 3. 候选单：
            #    (a) 已处于 uncertain、等到上限且补发机会还在的单子：已占自身 1 个名额，不另占名额，免得名额只有 1 时自己把自己锁死
            #    (b) 处于 pending 且不在没受理冷却期的单子：须满足 in_flight_orders < max_in_flight_orders
            reissue_rows = unanswered.reissue_rows(conn, active_round, now, self.config.uncertain_wait_seconds)
            pending_rows = unanswered.pending_rows(conn, active_round, now) if in_flight_orders < self.config.max_in_flight_orders else []
            # 选了走批处理的，除了探路的那几件和零星一两件，都留给整批提交；整批没有结果、等读者定的也不自己发
            sorting = batches.sort_out(self.store, active_round, now) if reissue_rows or pending_rows else None
            if sorting is not None:
                pending_rows = [r for r in pending_rows if r["order_id"] not in sorting.hold]
                reissue_rows = [r for r in reissue_rows if r["order_id"] not in sorting.hold]

            selected_conn_name = meta["selected_connector_name"]
            connector = self._get_selected_connector() if reissue_rows or pending_rows else None
            # 查不到结果、又不许盲重发的连接：只有读者对这一个发送号点过“再付一次”的才补发。点继续不算。
            # 准许作废以后又说先留着的、又重新问过还没有再准许的（换走型号又换回来，码会碰巧一样），旧准许都不能再算数
            held = {*unanswered.kept(conn), *unanswered.asked(conn)} if reissue_rows else set()
            old = unanswered.outdated(self.store, reissue_rows)  # 准许以后书又改过的查错、牵连，补发回来也是过期的
            unasked = [r for r in reissue_rows if (r["uncertain_attempt_id"] in held or r["order_id"] in old or unanswered.consent(conn, r["uncertain_attempt_id"]) is None)
                       and connector.reissue_question(int(r["uncertain_reserved"]), "") is not None]
            waiting = {r["uncertain_attempt_id"] for r in unasked}
            candidates: list[tuple[sqlite3.Row, str | None, int | None]] = [
                (r, r["uncertain_attempt_id"], r["uncertain_part_index"]) for r in reissue_rows if r["uncertain_attempt_id"] not in waiting
            ] + [(r, None, None) for r in pending_rows]
            if not candidates:
                self._ask_reader_in_tx(conn, unasked, connector, active_round, now)
                return None

            # 整夹搬走、拷走以后，委托跟着书夹去了，准许没有：读者认过这个地方才接着花钱
            if why := place.words(self.store):
                first = candidates[0][0]
                self._pause_before_reserve_in_tx(
                    conn, first["order_id"], "gate_blocked_place", why, int(first["current_step"]), now)
                return None

            purse = self._purse_in_tx(conn)
            for order, uncertain_att_id, uncertain_part_idx in candidates:
                got = self._pass_gate_in_tx(conn, order, uncertain_att_id, uncertain_part_idx, meta=meta, connector=connector, purse=purse, now=now,
                                            way=PROBE if sorting is not None and order["order_id"] in sorting.probes else NOW)
                if got == "ask":
                    unasked.append(order)
                elif got == "stop":
                    return None
                elif got != "skip":
                    return got
            self._ask_reader_in_tx(conn, unasked, connector, active_round, now)
            return None

    def _pass_gate_in_tx(self, conn: sqlite3.Connection, order: sqlite3.Row, uncertain_att_id: str | None, uncertain_part_idx: int | None, *,
                         meta: sqlite3.Row, connector: ModelConnector, purse: _Purse, now: float, way: str = NOW, batch_id: str | None = None,
                         key: str | None = None) -> ClaimedAttempt | str:
        """一张单子过闸、占额、记下在办。即时一件件领、整批领走的都从这里过，没有第二道门。

        没过的交回为什么：skip 材料还没齐，看下一张；ask 那次点头不算了，要重新问；stop 已经停下或者要等钱，往下的也不看了。
        """
        if order["connector_name"] != meta["selected_connector_name"]:
            raise ConnectorNotSelectedError(
                f"派工单 {order['order_id']} 指向未点名连接 {order['connector_name']!r}"
            )
        budget_limit, committed_micros = int(meta["budget_limit_micros"]), purse.committed
        current_step = int(order["current_step"])
        spec = self.registry.get(order["process_name"])

        # 确定本次实际发送的单位、子份号与原因，并在占额前核验本步材料是否齐全
        is_reissue = uncertain_att_id is not None
        attempt_reason = "reissue" if is_reissue else order["next_attempt_reason"]
        feedback: str | None = None
        to_send = unanswered.parts_to_send(self.registry, order, uncertain_part_idx)
        if to_send is None:
            # 本步所需的后补材料（如放大局部图）尚未到达：不发、不占额，继续看下一张候选单
            return "skip"
        part_index, units, step_context, new_split_parts_json = to_send

        # 读者准办到哪一步、哪几页，和费用在同一个事务里过闸；不准就停下等读者，不占额
        refused = (commission.refusal(self.store, order["process_name"], [u.unit_id for u in units], step_context)
                   or commission.model_refusal(self.store, order["model_name"]))
        if refused is not None:
            self.store._append_event(
                conn, order_id=order["order_id"], event_type="gate_blocked_commission",
                detail={"reason": refused, "step_no": current_step}, created_at=now)
            conn.execute(
                "UPDATE book_meta SET run_state = 'paused', stop_reason = ?, updated_at = ? WHERE id = 1",
                (commission.BLOCKED + refused, now))
            return "stop"

        case_use = None
        if order["process_name"] == "overview":  # 准带的旧案，发出前这一刻再核一次；撤了的当场抽掉
            from . import casebook

            step_context, case_use = casebook.last_look(self.store, order["order_id"], step_context)

        # 凡是再派、补发、没受理后再试，都必须带上这张单还没解决的毛病说明（绝不原样重发）
        if is_reissue and uncertain_att_id is not None:
            feedback = json.loads(order["uncertain_request"]).get("feedback")
        if feedback is None and attempt_reason != "initial":
            feedback = order["pending_feedback"]

        if not units:
            raise DispatchError(f"派工单 {order['order_id']} 待发单位为空，禁止发出空请求")

        attempt_id = f"att_{order['order_id']}_{uuid.uuid4().hex[:10]}"
        req = replace(unanswered.request(self.registry, order, attempt_id, attempt_reason, units, step_context, feedback), way=way)

        # 连接算得出上界的照它占额；装不下、看不了图、没有钥匙的，全书暂停说明，不占额也不发
        try:
            bound = connector.bound(req)
        except CannotSend as exc:
            self._pause_before_reserve_in_tx(
                conn, order["order_id"], "gate_blocked_capacity", f"{spec.display_name}这一步没有发：{exc}", current_step, now)
            return "stop"

        step_costs = (
            json.loads(order["step_max_costs_json"])
            if order["step_max_costs_json"]
            else None
        )
        if bound is not None:
            max_cost = bound.cost_micros
        elif step_costs and 1 <= current_step <= len(step_costs):
            max_cost = int(step_costs[current_step - 1])
        else:
            max_cost = int(order["max_cost_micros"])
        consent = unanswered.consent(conn, uncertain_att_id) if is_reissue else None
        if consent is not None and consent.token != unanswered.token(
                self.store, uncertain_att_id, model=order["model_name"], reserved=int(order["uncertain_reserved"]), again=max_cost):
            return "ask"  # 点过以后停过、换过型号，或者要占的数变了：那一次点头不算，重新问
        if committed_micros + max_cost > budget_limit:
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                event_type="gate_blocked_budget",
                detail={
                    "budget_limit_micros": budget_limit,
                    "committed_micros": committed_micros,
                    "needed_max_cost_micros": max_cost,
                    "step_no": current_step,
                    "is_reissue": uncertain_att_id is not None,
                    "paused": purse.active == 0,  # 有在途的只是等它结清，书没有停
                },
                created_at=now,
            )
            # 绝不偷偷腾挪原占额或结果不明占额；若当前无在途请求等待释放余款，暂停等待读者加额
            if purse.active == 0:
                conn.execute(
                    """
                    UPDATE book_meta
                    SET run_state = 'paused', stop_reason = 'budget_exhausted', updated_at = ?
                    WHERE id = 1
                    """,
                    (now,),
                )
            return "stop"

        # Token 过了再过钱：同一个事务里看账、占额，两样取严的那一头
        dear = money_guard.gate(self.store, order["model_name"], connector, bound, batch=batch_id is not None, seen=purse.money)
        if dear.why:
            self._stop_for_money_in_tx(conn, order, dear, current_step, uncertain_att_id is not None, purse.active, now)
            return "stop"

        # 真正过闸补发时，才把原来那次结果不明发送标记为不再挡住补发（之后原回件才到算迟件）
        if is_reissue and uncertain_att_id is not None:
            conn.execute(
                "UPDATE send_attempts SET is_superseded = 1 WHERE attempt_id = ?",
                (uncertain_att_id,),
            )
            self.store._append_event(
                conn,
                order_id=order["order_id"],
                attempt_id=uncertain_att_id,
                event_type="uncertain_superseded_by_reissue",
                detail={"superseded_attempt_id": uncertain_att_id},
                created_at=now,
            )
            if consent is not None:  # 和占额同一个事务用掉；发前取消了也不还，要再点一次
                decisions.use(conn, consent, attempt_id)

        basis = json.loads(order["basis_versions_json"])
        refill_of = conn.execute("SELECT attempt_id FROM send_attempts WHERE order_id = ? AND outcome = 'failed_in_batch' ORDER BY rowid DESC LIMIT 1",
                                 (order["order_id"],)).fetchone()[0] if attempt_reason == "refill" else None

        if case_use is not None:
            casebook.note_use(self.store, conn, case_use)

        # 占额、发送记录与“在办”在同一事务内一起记下
        conn.execute(
            """
            INSERT INTO send_attempts (
                attempt_id, order_id, part_index, step_no, attempt_reason,
                sent_units_json, request_payload_json,
                connector_name, model_name,
                reserved_max_cost_micros, actual_cost_micros, cost_estimated,
                accounting_state, outcome, is_superseded,
                owner_pid, owner_token, sent_at, response_processed, round_no, batch_id, batch_key, refill_of
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, 'reserved', ?, 0, ?, ?, ?, 0, ?, ?, ?, ?)
            """,
            (
                attempt_id,
                order["order_id"],
                part_index,
                current_step,
                attempt_reason,
                json.dumps([u.to_dict() for u in units], ensure_ascii=False),
                json.dumps(req.to_payload_dict(), ensure_ascii=False, sort_keys=True),
                order["connector_name"],
                order["model_name"],
                max_cost,
                "in_flight" if batch_id is None else "awaiting_batch",
                os.getpid(),
                self.session_token,
                now,
                int(order["round_no"]),
                batch_id,
                key,
                refill_of,
            ),
        )
        conn.execute(
            """
            UPDATE work_orders
            SET status = 'in_progress',
                next_attempt_reason = ?,
                split_parts_json = ?,
                updated_at = ?
            WHERE order_id = ?
            """,
            (attempt_reason, new_split_parts_json, now, order["order_id"]),
        )
        self.store._append_event(
            conn,
            order_id=order["order_id"],
            attempt_id=attempt_id,
            event_type="gate_passed_and_reserved",
            detail={
                "budget_limit_micros": budget_limit,
                "committed_before_micros": committed_micros,
                "reserved_max_cost_micros": max_cost,
                "step_no": current_step,
                "attempt_reason": attempt_reason,
                "part_index": part_index,
                "service": connector.service(order["model_name"]),  # 这一件照哪份服务说明发的；以后沿用回件要拿它比
                **({"资料版": note} if (note := connector.version(order["model_name"])) else {}),  # 估算、占额、回执凭它追到同一份资料
                **({"money": dear.money} if dear.money else {}),  # 金额占额和锁定的价，和发送号一一对应
                **({"cache": bound.cache} if bound is not None and bound.cache else {}),  # 带缓存断点的，真发时照这一条核
                "way": way,
                **({"batch": batch_id, "key": key, "bound": [bound.input_tokens, bound.output_tokens]} if batch_id is not None and bound is not None else {}),
                **({"refill_of": refill_of} if refill_of else {}),
            },
            created_at=now,
        )
        purse.committed += max_cost
        if purse.money is not None and dear.money:
            purse.money.held += dear.money["hold_nano"]
        if is_reissue and batch_id is None:
            conn.execute("UPDATE send_attempts SET awaiting_receipt_for=? WHERE attempt_id=?", (uncertain_att_id, attempt_id))
        return ClaimedAttempt(
            attempt_id=attempt_id,
            order_id=order["order_id"],
            part_index=part_index,
            attempt_reason=attempt_reason,
            connector_name=order["connector_name"],
            model_name=order["model_name"],
            process_name=order["process_name"],
            units=units,
            feedback=feedback,
            basis_versions=basis,
            reserved_max_cost_micros=max_cost,
            step_no=current_step,
            step_context=step_context,
            superseded_attempt_id=uncertain_att_id if is_reissue else None,
            round_no=int(order["round_no"]),
            epoch=int(meta["consecutive_epoch"]),
            way=way,
            batch_key=key,
        )

    def _purse_in_tx(self, conn: sqlite3.Connection, *, money: bool = False) -> _Purse:
        """此刻的账：实际花费＋占住＋结果不明按最高算，同一次发送只算一份。money 为真的连金额保护的账一起算好，整批领活时只读一遍。"""
        committed = int(conn.execute(
            """
            SELECT COALESCE(SUM(
                CASE accounting_state
                    WHEN 'reserved' THEN reserved_max_cost_micros
                    WHEN 'uncertain_charged' THEN reserved_max_cost_micros
                    WHEN 'settled' THEN actual_cost_micros
                    ELSE 0
                END
            ), 0) FROM send_attempts
            """
        ).fetchone()[0])
        # 正在真正等待回件（in_progress）的数量，用于判断预算拦截时是否已经彻底无路可走；等取回的批也在内，取回来就有余款
        active = int(conn.execute("SELECT COUNT(*) FROM work_orders WHERE status = 'in_progress'").fetchone()[0])
        return _Purse(committed, active, money_guard.standing(self.store) if money else None)

    def _ask_reader_in_tx(self, conn: sqlite3.Connection, unasked: list[sqlite3.Row], connector: ModelConnector | None,
                          active_round: int, now: float) -> None:
        """有等读者逐件定的：各记一笔问过了。别的还能办就照办；再也没有能办的，才全书停下来等他。"""
        if not unasked:
            return
        assert connector is not None
        said = set(unanswered.asked(conn))
        for order in unasked:
            if order["uncertain_attempt_id"] not in said:
                self.store._append_event(conn, order_id=order["order_id"], attempt_id=order["uncertain_attempt_id"],
                                         event_type="uncertain_needs_reader", detail={"reserved": int(order["uncertain_reserved"])}, created_at=now)
        counts = {r[0]: int(r[1]) for r in conn.execute("SELECT status, COUNT(*) FROM work_orders WHERE status IN ('in_progress', 'uncertain') "
                                                        "OR (status = 'pending' AND round_no = ?) GROUP BY status", (active_round,))}
        room = counts.get("uncertain", 0) < self.config.max_in_flight_orders
        if counts.get("in_progress") or counts["uncertain"] > len(unasked) or (counts.get("pending") and room):
            return
        first = unasked[0]
        words = connector.reissue_question(int(first["uncertain_reserved"]), first["uncertain_detail"] or "没有回音")
        if len(unasked) > 1:
            lost = conn.execute(f"SELECT COUNT(*) FROM send_attempts WHERE batch_id IS NOT NULL AND attempt_id IN ({','.join('?' * len(unasked))})",
                                [r["uncertain_attempt_id"] for r in unasked]).fetchone()[0]
            words += f"。这样的一共有 {len(unasked)} 件，要逐件定" if not lost else f"。这样的一共有 {len(unasked)} 件，其中 {lost} 件是整批交的，可以对整批定一次"
        self._pause_before_reserve_in_tx(conn, first["order_id"], "gate_blocked_uncertain", words, int(first["current_step"]), now,
                                         first["uncertain_attempt_id"])

    def _stop_for_money_in_tx(self, conn: sqlite3.Connection, order: sqlite3.Row, dear: money_guard.Verdict, step_no: int, again: bool,
                              active: int, now: float) -> None:
        """金额保护不让发：没占额，也没发。只是钱不够而还有在外的，等它们结清再看；别的当场停下等读者。"""
        self.store._append_event(conn, order_id=order["order_id"], event_type="gate_blocked_money",
                                 detail={**dear.detail, "reason": dear.why, "short": dear.short, "step_no": step_no, "is_reissue": again,
                                         "paused": not (dear.short and active)}, created_at=now)
        if dear.short and active:
            return
        conn.execute("UPDATE book_meta SET run_state = 'paused', stop_reason = ?, updated_at = ? WHERE id = 1",
                     (money_guard.EXHAUSTED if dear.short else money_guard.BLOCKED + dear.why, now))

    def _pause_before_reserve_in_tx(self, conn: sqlite3.Connection, order_id: str, event_type: str, words: str,
                                    step_no: int, now: float, attempt_id: str | None = None) -> None:
        """还没占额就停下：记下为什么，全书暂停等读者。"""
        self.store._append_event(conn, order_id=order_id, attempt_id=attempt_id, event_type=event_type,
                                 detail={"reason": words, "step_no": step_no}, created_at=now)
        conn.execute("UPDATE book_meta SET run_state = 'paused', stop_reason = ?, updated_at = ? WHERE id = 1",
                     ("connector_unavailable:" + words, now))

    def _find_damaged_original(
        self, step_context: dict[str, Any]
    ) -> tuple[str, Exception] | None:
        """本步材料里点到的已登记原件逐个读一遍（读取自带校验值核对）；交回第一个坏的、丢的或读不出的。"""
        registered = {r["original_id"] for r in self.store.conn.execute("SELECT original_id FROM originals")}
        pending: list[Any] = [step_context]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(reversed(list(value.values())))
            elif isinstance(value, (list, tuple)):
                pending.extend(reversed(value))
            elif isinstance(value, str) and value in registered:
                try:
                    self.store.read_original_bytes(value)
                except (OriginalIntegrityError, OSError) as exc:
                    return value, exc
        return None

    def _abort_before_send_in_tx(
        self,
        conn: sqlite3.Connection,
        claimed: ClaimedAttempt,
        *,
        error_detail: str,
        event_type: str,
        event_detail: dict[str, Any],
    ) -> None:
        """发前取消：释放占额、实花记 0、本次记 not_accepted、单子退回原状态，并记一条事件。"""
        if event_detail.get("run_state") == "withdrawn":
            return
        now = self._now()
        conn.execute(
            """
            UPDATE send_attempts
            SET actual_cost_micros = 0,
                cost_estimated = 0,
                accounting_state = 'released',
                outcome = 'not_accepted',
                settled_at = ?,
                response_processed = 1,
                error_detail = ?
            WHERE attempt_id = ? AND outcome IN ('in_flight', 'awaiting_batch')
            """,
            (now, error_detail, claimed.attempt_id),
        )
        order = conn.execute(
            "SELECT * FROM work_orders WHERE order_id = ?",
            (claimed.order_id,),
        ).fetchone()
        restored_superseded_id: str | None = None
        if order is not None and order["status"] == "in_progress":
            # 若本次为补发领活，发前取消时把原结果不明发送的“已被替代”标记改回，单子回到“结果不明”
            if claimed.superseded_attempt_id is not None:
                sup_row = conn.execute(
                    "SELECT outcome, is_superseded FROM send_attempts WHERE attempt_id = ?",
                    (claimed.superseded_attempt_id,),
                ).fetchone()
                if (
                    sup_row is not None
                    and sup_row["outcome"] == "uncertain"
                    and int(sup_row["is_superseded"]) == 1
                ):
                    conn.execute(
                        "UPDATE send_attempts SET is_superseded = 0 WHERE attempt_id = ?",
                        (claimed.superseded_attempt_id,),
                    )
                    restored_superseded_id = claimed.superseded_attempt_id

            target_status = "uncertain" if restored_superseded_id is not None else "pending"
            split_parts_json = order["split_parts_json"]
            if split_parts_json and claimed.part_index is not None:
                parts = json.loads(split_parts_json)
                parts[int(claimed.part_index)]["status"] = target_status
                split_parts_json = json.dumps(parts, ensure_ascii=False)
            conn.execute(
                """
                UPDATE work_orders
                SET status = ?, split_parts_json = ?, updated_at = ?
                WHERE order_id = ? AND status = 'in_progress'
                """,
                (target_status, split_parts_json, now, claimed.order_id),
            )
        detail = dict(event_detail)
        if restored_superseded_id is not None:
            detail["restored_superseded_attempt_id"] = restored_superseded_id
        self.store._append_event(
            conn,
            order_id=claimed.order_id,
            attempt_id=claimed.attempt_id,
            event_type=event_type,
            detail=detail,
            created_at=now,
        )

    @staticmethod
    def _may_leave_in_tx(conn: sqlite3.Connection, claimed: ClaimedAttempt) -> str:
        """领了活、还没发出去的这一件现在准不准走：准是 running，不然交回书停成什么样；领活以后停过又继续的算 resumed。"""
        if claimed.superseded_attempt_id and not conn.execute(
                "SELECT 1 FROM send_attempts WHERE attempt_id=? AND outcome='in_flight' AND awaiting_receipt_for=?",
                (claimed.attempt_id, claimed.superseded_attempt_id)).fetchone():
            return "withdrawn"
        row = conn.execute("SELECT run_state, consecutive_epoch FROM book_meta WHERE id = 1").fetchone()
        if row is None:
            return "stopped"
        return "resumed" if row["run_state"] == "running" and claimed.epoch not in (None, int(row["consecutive_epoch"])) else row["run_state"]

    @contextmanager
    def _receipt_gate(self, claimed: ClaimedAttempt) -> Iterator[None]:
        """停办写入与假连接实收串行。实收提交后即放行停办，不等慢回。"""
        with self.store.immediate_transaction() as conn:
            state = self._may_leave_in_tx(conn, claimed)
            if state == "running":
                if claimed.superseded_attempt_id:
                    conn.execute("UPDATE send_attempts SET awaiting_receipt_for=NULL WHERE attempt_id=?", (claimed.attempt_id,))
                yield
                return
            self._abort_before_send_in_tx(
                conn, claimed, error_detail=f"aborted_before_send:{state}",
                event_type="send_aborted_book_not_running", event_detail={"run_state": state},
            )
        # 必须在取消事务提交以后跳出连接；不消耗假件，也不记成结果不明。
        raise _StoppedBeforeReceipt(state)

    def _request_of(self, claimed: ClaimedAttempt) -> ConnectorRequest:
        """领到的这一件真要发的请求。即时发的、写进批里的是同一份。"""
        return ConnectorRequest(
            attempt_id=claimed.attempt_id,
            round_no=claimed.round_no,
            way=claimed.way,
            order_id=claimed.order_id,
            connector_name=claimed.connector_name,
            model_name=claimed.model_name,
            process_name=claimed.process_name,
            attempt_reason=claimed.attempt_reason,
            units=claimed.units,
            format_instructions=self.registry.build_format_instructions(
                claimed.process_name, step_no=claimed.step_no
            ),
            feedback=claimed.feedback,
            step_no=claimed.step_no,
            step_context=claimed.step_context,
            include_required_markers=not self.registry.get(claimed.process_name).enforce_material_schema,
        )

    def execute_claimed_attempt(self, claimed: ClaimedAttempt) -> ConnectorResponse:
        """占额独立落盘，发前核停办，实收后释放写锁再等回件。"""
        # 故障注入点：占额和“在办”已落盘，尚未实际发出请求时强杀
        self.fault_injector.maybe_trigger("after_reserve_before_send")

        # 发出以前核这次要用的原件（列计划、派活时核过，之后仍可能坏掉或丢失）
        damaged = self._find_damaged_original(claimed.step_context)

        # 真正发出请求前在事务里再查一次书停没停（停止以后不再发出任何请求）
        with self.store.immediate_transaction() as conn:
            if (run_state := self._may_leave_in_tx(conn, claimed)) != "running":
                self._abort_before_send_in_tx(
                    conn,
                    claimed,
                    error_detail=f"aborted_before_send:{run_state}",
                    event_type="send_aborted_book_not_running",
                    event_detail={"run_state": run_state},
                )
                return ConnectorResponse(
                    attempt_id=claimed.attempt_id,
                    status="not_accepted",
                    error_code=f"book_{run_state}",
                    error_message="全书已停止或暂停，发前取消并释放占额",
                )
            if damaged is not None:
                self._abort_before_send_in_tx(
                    conn,
                    claimed,
                    error_detail="aborted_before_send:original_damaged",
                    event_type="send_aborted_original_damaged",
                    event_detail={"original_id": damaged[0]},
                )
        if damaged is not None:
            # 事务已提交再抛：只返回的话单子回到待派，会原地打转
            original_id, cause = damaged
            raise OriginalIntegrityError(
                f"派工单 {claimed.order_id} 要用的原件 {original_id!r} 坏了、丢了或读不出，发前取消：{cause}"
            ) from cause

        connector = self._get_selected_connector(claimed.connector_name)
        req = self._request_of(claimed)
        try:
            response = connector.send_guarded(req, self._receipt_gate(claimed))
        except _StoppedBeforeReceipt as stopped:
            return ConnectorResponse(
                attempt_id=claimed.attempt_id, status="not_accepted",
                error_code=f"book_{stopped}", error_message="全书已停止或暂停，发前取消并释放占额",
            )
        except Exception as exc:
            # 发出过程中出现未知异常，查不清对方是否受理 -> 一律按结果不明办理；库内只存异常类别
            now = self._now()
            safe_exc_detail = _sanitize_exception_detail(exc)
            with self.store.immediate_transaction() as conn:
                self._transition_attempt_to_uncertain_in_tx(
                    conn,
                    attempt_id=claimed.attempt_id,
                    order_id=claimed.order_id,
                    part_index=claimed.part_index,
                    attempt_reason=claimed.attempt_reason,
                    error_detail=f"发送异常查不清受理状态：{safe_exc_detail}",
                    now=now,
                )
            return ConnectorResponse(
                attempt_id=claimed.attempt_id,
                status="no_response",
                error_message=safe_exc_detail,
            )

        now = self._now()
        if response.status == "not_accepted":
            with self.store.immediate_transaction() as conn:
                order = conn.execute(
                    "SELECT * FROM work_orders WHERE order_id = ?", (claimed.order_id,)
                ).fetchone()
                att = conn.execute(
                    "SELECT * FROM send_attempts WHERE attempt_id = ?", (claimed.attempt_id,)
                ).fetchone()
                if order is not None and att is not None:
                    self._handle_not_accepted_in_tx(conn, order, att, response, now=now)
            return response

        if response.status == "connector_unavailable":
            with self.store.immediate_transaction() as conn:
                order = conn.execute(
                    "SELECT * FROM work_orders WHERE order_id = ?", (claimed.order_id,)
                ).fetchone()
                att = conn.execute(
                    "SELECT * FROM send_attempts WHERE attempt_id = ?", (claimed.attempt_id,)
                ).fetchone()
                if order is not None and att is not None:
                    self._handle_connector_unavailable_in_tx(conn, order, att, response, now=now)
            return response

        if response.status == "no_response":
            with self.store.immediate_transaction() as conn:
                if response.provider_request_id:
                    conn.execute(
                        "UPDATE send_attempts SET provider_request_id = ? WHERE attempt_id = ?",
                        (response.provider_request_id, claimed.attempt_id),
                    )
                self._transition_attempt_to_uncertain_in_tx(
                    conn,
                    attempt_id=claimed.attempt_id,
                    order_id=claimed.order_id,
                    part_index=claimed.part_index,
                    attempt_reason=claimed.attempt_reason,
                    error_detail=response.error_message or "无回音",
                    now=now,
                )
            return response

        # 阶段 1：原始回件落盘
        self.persist_raw_response(response)
        # 故障注入点：回件已落盘，尚未处理时强杀
        self.fault_injector.maybe_trigger("after_response_persist_before_apply")

        # 阶段 2：原子收件提交与结账
        self._apply_persisted_response(claimed.attempt_id)
        return response

    # --- 批处理：整批领活、放掉、逐条收场。什么时候交、交给谁、怎样取，都在 batches ---

    def claim_batch(self, batch_id: str, rows: list[tuple[str, str | None, int | None]], *, queue_tokens: int) -> list[ClaimedAttempt]:
        """一批的单子在一个事务里全部过闸、占额，和批的记录一起落盘。有一件过不去，前面领了的一起放掉，交回空。

        rows 是（单号，要补发的那一次或者空，第几份）。这时候什么也还没有交，进程没了、书停了都只是放掉占额。
        """
        now, claimed = self._now(), []
        with self.store.immediate_transaction() as conn:
            meta = conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
            if meta["run_state"] != "running" or self.put_down(conn):
                return []
            if why := place.words(self.store):
                self._pause_before_reserve_in_tx(conn, rows[0][0], "gate_blocked_place", why, 1, now)
                return []
            connector, purse = self._get_selected_connector(), self._purse_in_tx(conn, money=True)
            round_no, model = conn.execute("SELECT round_no, model_name FROM work_orders WHERE order_id = ?", (rows[0][0],)).fetchone()
            conn.execute("INSERT INTO batches (batch_id, round_no, connector_name, model_name, state, item_count, queue_tokens, owner_token, created_at) "
                         "VALUES (?, ?, ?, ?, 'building', ?, ?, ?, ?)", (batch_id, round_no, connector.name, model, len(rows), queue_tokens, self.session_token, now))
            for n, (order_id, old, part) in enumerate(rows, 1):
                order = next(iter(r for r in unanswered.reissue_rows(conn, round_no, now, self.config.uncertain_wait_seconds) if r["uncertain_attempt_id"] == old), None) \
                    if old else conn.execute("SELECT * FROM work_orders WHERE order_id = ? AND status = 'pending'", (order_id,)).fetchone()
                got = "stop" if order is None else self._pass_gate_in_tx(
                    conn, order, old, part, meta=meta, connector=connector, purse=purse, now=now, way=BATCH, batch_id=batch_id, key=f"{batch_id}-{n:05d}")
                if isinstance(got, str):
                    if got == "ask":  # 点过头的补发作了废：不再算走批的，照平常重新问读者
                        conn.execute("UPDATE work_orders SET way = NULL WHERE order_id = ?", (order_id,))
                    self._let_go_in_tx(conn, batch_id, claimed, "aborted_before_send:整批没有领齐")
                    return []
                claimed.append(got)
        return claimed

    def let_batch_go(self, batch_id: str, claimed: list[ClaimedAttempt] | None, why: str) -> None:
        """确证没有交出去的一批：占额全放，单子回到原来的样子，可以重交。claimed 是空的（进程没了、换了一个进程来收拾）照书库里的记录放。"""
        with self.store.immediate_transaction() as conn:
            self._let_go_in_tx(conn, batch_id, claimed, why)

    def _let_go_in_tx(self, conn: sqlite3.Connection, batch_id: str, claimed: list[ClaimedAttempt] | None, why: str) -> None:
        if claimed is None:
            for r in conn.execute("SELECT attempt_id, order_id FROM send_attempts WHERE batch_id = ? AND outcome = 'awaiting_batch'", (batch_id,)).fetchall():
                conn.execute("UPDATE send_attempts SET actual_cost_micros = 0, cost_estimated = 0, accounting_state = 'released', outcome = 'not_accepted', "
                             "settled_at = ?, response_processed = 1, error_detail = ? WHERE attempt_id = ?", (self._now(), why, r["attempt_id"]))
                conn.execute("UPDATE work_orders SET status = 'pending', updated_at = ? WHERE order_id = ? AND status = 'in_progress'", (self._now(), r["order_id"]))
        for one in claimed or ():
            self._abort_before_send_in_tx(conn, one, error_detail=why, event_type="send_aborted_batch", event_detail={"batch": batch_id})
        self._return_unsent_reissues_in_tx(conn, self._now())
        conn.execute("UPDATE batches SET state = 'dropped', words = ?, ended_at = ? WHERE batch_id = ?", (why, self._now(), batch_id))
        self.store._append_event(conn, event_type="batch_dropped", detail={"batch": batch_id, "why": why}, created_at=self._now())

    def lose_batch(self, batch_id: str, why: str) -> int:
        """交出去以后一直没有回音、在对方那里又查不到的一批：每一件转成结果不明，占额照留，不重交，等读者对整批定去留。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            rows = conn.execute("SELECT * FROM send_attempts WHERE batch_id = ? AND outcome = 'awaiting_batch'", (batch_id,)).fetchall()
            for r in rows:
                self._transition_attempt_to_uncertain_in_tx(conn, attempt_id=r["attempt_id"], order_id=r["order_id"], part_index=r["part_index"],
                                                            attempt_reason=r["attempt_reason"], error_detail=why, now=now)
            conn.execute("UPDATE batches SET state = 'lost', words = ? WHERE batch_id = ?", (why, batch_id))
            self.store._append_event(conn, event_type="batch_lost", detail={"batch": batch_id, "items": len(rows)}, created_at=now)
        return len(rows)

    def find_batch(self, batch_id: str) -> None:
        """当成没有回音的一批，后来在对方那里找到了：还没有定去留的几件回到等取回，不再问读者。定过的不动，回件到了照迟到的存档、照实更正。"""
        now = self._now()
        with self.store.immediate_transaction() as conn:
            for r in conn.execute("SELECT a.attempt_id, a.order_id FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id WHERE a.batch_id = ? "
                                  "AND a.outcome = 'uncertain' AND a.is_superseded = 0 AND o.status = 'uncertain'", (batch_id,)).fetchall():
                conn.execute("UPDATE send_attempts SET outcome = 'awaiting_batch', accounting_state = 'reserved' WHERE attempt_id = ?", (r["attempt_id"],))
                conn.execute("UPDATE work_orders SET status = 'in_progress', updated_at = ? WHERE order_id = ?", (now, r["order_id"]))
            self.store._append_event(conn, event_type="batch_found", detail={"batch": batch_id}, created_at=now)

    def fail_in_batch(self, attempt_id: str, why: str, *, free: bool, hold: str | None = None) -> bool:
        """批里没有办成的一件。对方明说出了错的，单子回到待派，即时原价补发一次；hold 给了批号的（整批没有结果、取消、过期）不自动重办，等读者定。

        free 是对方写明不收费：占额放掉。没有写明的，占额留在账上，原来那次标成已经替代，不妨碍补发。早有交代的交回假。
        """
        now = self._now()
        with self.store.immediate_transaction() as conn:
            att = conn.execute("SELECT * FROM send_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
            if att is None or att["outcome"] not in ("awaiting_batch", "uncertain") or att["accounting_state"] not in ("reserved", "uncertain_charged"):
                return False
            order = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (att["order_id"],)).fetchone()
            waiting = not int(att["is_superseded"]) and order["status"] not in TERMINAL_ORDER_STATUSES
            conn.execute("UPDATE send_attempts SET outcome = 'failed_in_batch', accounting_state = ?, actual_cost_micros = ?, cost_estimated = 0, is_superseded = 1, "
                         "received_at = ?, settled_at = ?, response_processed = 1, error_detail = ? WHERE attempt_id = ?",
                         ("released" if free else "uncertain_charged", 0 if free else None, now, now if free else None,
                          why + ("" if free else "；收没收费对方没有写明，占额先留着"), attempt_id))
            if waiting:
                parts = order["split_parts_json"]
                if parts and att["part_index"] is not None:
                    saved = json.loads(parts)
                    saved[int(att["part_index"])]["status"] = "pending"
                    parts = json.dumps(saved, ensure_ascii=False)
                conn.execute("UPDATE work_orders SET status = 'pending', split_parts_json = ?, next_attempt_reason = ?, batch_hold = ?, updated_at = ? WHERE order_id = ?",
                             (parts, "initial" if hold else "refill", hold, now, order["order_id"]))
            self.store._append_event(conn, order_id=order["order_id"], attempt_id=attempt_id, event_type="failed_in_batch",
                                     detail={"batch": att["batch_id"], "why": why, "free": free, "held": bool(hold)}, created_at=now)
        return waiting

    # --- 辅助读取 ---

    def get_work_order(self, order_id: str) -> dict[str, Any]:
        row = self.store.conn.execute(
            "SELECT * FROM work_orders WHERE order_id = ?", (order_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"派工单不存在：{order_id!r}")
        return {
            "order_id": row["order_id"],
            "round_no": int(row["round_no"]),
            "process_name": row["process_name"],
            "connector_name": row["connector_name"],
            "model_name": row["model_name"],
            "target_units": json.loads(row["target_units_json"]),
            "remaining_units": json.loads(row["remaining_units_json"]),
            "basis_versions": json.loads(row["basis_versions_json"]),
            "max_cost_micros": int(row["max_cost_micros"]),
            "current_step": int(row["current_step"]),
            "step_max_costs_micros": (
                json.loads(row["step_max_costs_json"]) if row["step_max_costs_json"] else None
            ),
            "step_history": json.loads(row["step_history_json"] or "[]"),
            "step_materials": json.loads(row["step_materials_json"] or "{}"),
            "status": row["status"],
            "next_attempt_reason": row["next_attempt_reason"],
            "retry_with_feedback_used": int(row["retry_with_feedback_used"]),
            "split_used": int(row["split_used"]),
            "reissue_used": int(row["reissue_used"]),
            "pending_feedback": row["pending_feedback"],
            "split_parts": json.loads(row["split_parts_json"]) if row["split_parts_json"] else None,
            "active_part_index": row["active_part_index"],
            "not_accepted_wait_started_at": row["not_accepted_wait_started_at"],
            "finalized_seq": row["finalized_seq"],
            "finalized_epoch": row["finalized_epoch"],
            "failure_reason": row["failure_reason"],
            "completion_note": row["completion_note"],
            "single_send": bool(row["single_send"]),
            "reused": json.loads(row["reused_json"]) if row["reused_json"] else None,
        }

    def list_attempts(self, order_id: str | None = None) -> list[dict[str, Any]]:
        if order_id is None:
            rows = self.store.conn.execute(
                "SELECT * FROM send_attempts ORDER BY rowid ASC"
            ).fetchall()
        else:
            rows = self.store.conn.execute(
                "SELECT * FROM send_attempts WHERE order_id = ? ORDER BY rowid ASC",
                (order_id,),
            ).fetchall()
        return [
            {
                "attempt_id": r["attempt_id"],
                "order_id": r["order_id"],
                "part_index": r["part_index"],
                "step_no": int(r["step_no"]),
                "attempt_reason": r["attempt_reason"],
                "sent_units": json.loads(r["sent_units_json"]),
                "reserved_max_cost_micros": int(r["reserved_max_cost_micros"]),
                "actual_cost_micros": r["actual_cost_micros"],
                "cost_estimated": int(r["cost_estimated"]),
                "accounting_state": r["accounting_state"],
                "outcome": r["outcome"],
                "is_superseded": int(r["is_superseded"]),
                "response_processed": int(r["response_processed"]),
                "sent_at": float(r["sent_at"]),
            }
            for r in rows
        ]

    def list_findings(self, order_id: str) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            """
            SELECT finding_id, order_id, attempt_id, process_name, target_id, issue_text,
                   payload_json, is_salvaged, adopted
            FROM findings_records
            WHERE order_id = ?
            ORDER BY finding_id ASC
            """,
            (order_id,),
        ).fetchall()
        return [
            {
                "finding_id": int(r["finding_id"]),
                "order_id": r["order_id"],
                "attempt_id": r["attempt_id"],
                "process_name": r["process_name"],
                "target_id": r["target_id"],
                "issue_text": r["issue_text"],
                "payload": json.loads(r["payload_json"]) if r["payload_json"] else {},
                "is_salvaged": bool(r["is_salvaged"]),
                "adopted": bool(r["adopted"]),
            }
            for r in rows
        ]

    def list_salvaged_drafts(self, order_id: str) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT draft_id, attempt_id, raw_partial_json FROM salvaged_drafts WHERE order_id = ? ORDER BY draft_id ASC",
            (order_id,),
        ).fetchall()
        return [
            {
                "draft_id": int(r["draft_id"]),
                "attempt_id": r["attempt_id"],
                "raw_partial": json.loads(r["raw_partial_json"]),
            }
            for r in rows
        ]
