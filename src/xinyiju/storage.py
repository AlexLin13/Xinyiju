"""存书稿模块。

书文件夹布局（不存任何本机绝对路径）：
  <book_dir>/
    originals/        原件区：原样存放、只读、记 SHA-256 校验值，进来后不可改
    book_profile.md   预留的人可读纯文本书情文件
    book.sqlite3      SQLite WAL 数据库（暂停或关闭时 checkpoint）
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import struct
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .registry import (
    PROGRAM_ARTIFACT_REGISTRY,
    READING_REVIEW_SECOND_MODEL_KEY,
    validate_process_models,
)


VALID_ORDER_STATUSES = frozenset(
    {"pending", "in_progress", "completed", "failed", "uncertain", "voided"}
)
TERMINAL_ORDER_STATUSES = frozenset({"completed", "failed", "voided"})
VALID_RUN_STATES = frozenset({"running", "stopped", "paused"})
CURRENT_SCHEMA_VERSION = 6
GUARDED_SCHEMA_VERSION = 7  # 表一样，只是开着金额保护，见 money_guard
KEEP_FREE_BYTES = 1024 ** 3  # 大批写盘前仍须保留至少 1 GiB


class StorageError(Exception):
    """存书稿通用异常。"""


class UnsupportedSchemaError(StorageError):
    """打开不认识结构号的书库时抛出（只认上面两个号，不做转换）。"""


class StoredSegmentError(StorageError, ValueError):
    """库里存着的段成果不合规定；写明对象和版本，不自动修、不改库。"""


def _check_segment(artifact_id: str, content: Any) -> None:
    """段成果进库、出库共用的检查：登记处那一套，外加段号和对象号一致。"""
    PROGRAM_ARTIFACT_REGISTRY.validate("segment", content)
    if content["segment_id"] != artifact_id:
        raise ValueError(f"段号 {content['segment_id']!r} 和对象号 {artifact_id!r} 不一致")


def _adopted_rows(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> list[sqlite3.Row]:
    """当前采用的版本行。指针写的种类、对象号要和目标版本一致且版本存在，否则报错，不过滤掉。"""
    rows = conn.execute(
        f"""
        SELECT a.artifact_kind AS adopted_kind, a.artifact_id AS adopted_id, a.version_id AS adopted_version,
               v.version_id, v.artifact_id, v.artifact_kind, v.version_no,
               v.content_json, v.source_order_id, v.source_attempt_id,
               v.basis_versions_json, v.created_at
        FROM adopted_versions a
        LEFT JOIN artifact_versions v ON v.version_id = a.version_id
        {where}
        ORDER BY a.artifact_kind ASC, a.artifact_id ASC
        """,
        params,
    ).fetchall()
    for r in rows:
        if (r["artifact_kind"], r["artifact_id"]) != (r["adopted_kind"], r["adopted_id"]):
            found = "不存在" if r["version_id"] is None else f"是 {r['artifact_kind']}/{r['artifact_id']!r} 的"
            raise AdoptedPointerError(
                f"{r['adopted_kind']}/{r['adopted_id']!r} 当前采用的版本号 {r['adopted_version']} {found}"
            )
    return rows


# 对不上版本的采用指针有几根。+ 号让它只走 (种类, 对象号, 版本号) 那个索引，不去翻带内容的正表：长书快十倍
_BAD_POINTERS = (
    "SELECT (SELECT COUNT(*) FROM adopted_versions) - (SELECT COUNT(*) FROM adopted_versions a CROSS JOIN artifact_versions v "
    "ON v.artifact_kind = a.artifact_kind AND v.artifact_id = a.artifact_id AND +v.version_id = a.version_id)")


def _adopted_numbers(conn: sqlite3.Connection, keys: set[tuple[str, str]] | None, ids: set[str] | None) -> list[sqlite3.Row]:
    """记依据只要版本号：只查点到的那几行（不点名就是全部），不读内容。次序和 _adopted_rows 一样。

    指针错配照旧查全书：别处坏了一根指针，这里同样报那个错。
    """
    if conn.execute(_BAD_POINTERS).fetchone()[0]:
        _adopted_rows(conn)
    where, params = [], []
    if keys is not None:
        if not keys:
            return []
        where.append(f"(a.artifact_kind, a.artifact_id) IN (VALUES {','.join(['(?, ?)'] * len(keys))})")
        params += [x for key in keys for x in key]
    if ids is not None:
        where.append(f"a.artifact_id IN ({','.join('?' * len(ids))})")
        params += ids
    return conn.execute(
        "SELECT a.artifact_kind, a.artifact_id, v.version_id, v.version_no FROM adopted_versions a "
        "JOIN artifact_versions v ON v.version_id = a.version_id "
        f"{'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY a.artifact_kind ASC, a.artifact_id ASC", params).fetchall()


def _load_content(row: sqlite3.Row) -> Any:
    """解出一行成果的内容；段成果照同一套检查核过才交出去，别的种类照旧。"""
    if row["artifact_kind"] != "segment":
        return json.loads(row["content_json"])
    try:
        content = json.loads(row["content_json"])
        _check_segment(row["artifact_id"], content)
    except ValueError as exc:
        raise StoredSegmentError(
            f"段 {row['artifact_id']!r} 版本号 {row['version_id']}（第 {row['version_no']} 版）读不出来：{exc}"
        ) from exc
    return content


class AdoptedPointerError(StorageError):
    """采用指针指到了不存在的版本，或指到别的成果头上；不自动修、不改库。"""


class OriginalImmutableError(StorageError):
    """试图改写或重复覆盖原件时抛出。"""


class OriginalIntegrityError(StorageError):
    """外部原件文件丢失或校验值不匹配时抛出。"""


class BookBusyError(StorageError):
    """书仍在办理中不允许直接备份或关闭校验时抛出。"""


@dataclass(frozen=True)
class OriginalRecord:
    original_id: str
    rel_path: str
    filename: str
    size_bytes: int
    sha256: str
    created_at: float


@dataclass(frozen=True)
class ArtifactVersionRecord:
    version_id: int
    artifact_id: str
    artifact_kind: str
    version_no: int
    content: dict[str, Any]
    source_order_id: str | None
    source_attempt_id: str | None
    basis_versions: dict[str, Any]
    created_at: float


_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_safe_id(value: str, label: str) -> str:
    if not value or not _SAFE_ID_RE.match(value) or ".." in value:
        raise ValueError(f"非法的 {label}：{value!r}")
    return value


def _sanitize_filename(filename: str) -> str:
    base = Path(filename).name
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", base).strip("._")
    return cleaned or "original.bin"


def _extract_tmp_pid(filename: str) -> int | None:
    """从 `.{original_id}.{pid}.tmp` 临时文件名中解析写入进程 PID。"""
    if not (filename.startswith(".") and filename.endswith(".tmp")):
        return None
    body = filename[1:-4]
    parts = body.rsplit(".", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    return int(parts[1])


def _is_pid_alive(pid: int) -> bool:
    """跨平台判断指定 PID 的进程是否仍在运行。"""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_uint32(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return int(exit_code.value) == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


_NOTE_AT = 32  # 锁文件开头写着进程号，记的数从这里起


class ProcessSessionLock:
    """跨进程存活探针：用操作系统文件锁判断在途发送的所属进程是否仍然存活。

    进程被强制终止（SIGKILL / TerminateProcess / os._exit）时，操作系统内核自动释放文件锁，
    从而可靠区分“另一个存活进程正在等回件”与“崩溃遗留的孤立在办记录”。
    """

    def __init__(self, locks_dir: Path, session_token: str) -> None:
        self._locks_dir = locks_dir
        self._locks_dir.mkdir(parents=True, exist_ok=True)
        self.session_token = _validate_safe_id(session_token, "session_token")
        self.lock_path = self._locks_dir / f"session_{self.session_token}.lock"
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.lseek(fd, 0, os.SEEK_SET)
            _try_lock_fd(fd)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            _unlock_fd(self._fd)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None
        try:
            self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass

    def note(self, number: int) -> None:
        """拿着锁时在文件里记一个数。锁只压着头一个字节，数写在后面，别的进程照样读得到。"""
        assert self._fd is not None
        os.lseek(self._fd, _NOTE_AT, os.SEEK_SET)
        os.write(self._fd, f"{number};".encode("ascii"))
        os.fsync(self._fd)

    @staticmethod
    def noted(lock_path: Path) -> int | None:
        """note 记的那个数；还没记上、读不出的是空。"""
        try:
            fd = os.open(str(lock_path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except OSError:
            return None
        try:
            os.lseek(fd, _NOTE_AT, os.SEEK_SET)
            said = os.read(fd, 32)
        except OSError:
            return None
        finally:
            os.close(fd)
        return int(said[:-1]) if re.fullmatch(rb"[0-9]{1,18};", said) else None

    @staticmethod
    def is_held(lock_path: Path) -> bool:
        """这个锁文件有没有活着的进程拿着。只探一下，文件留着不动。"""
        try:
            fd = os.open(str(lock_path), os.O_RDWR)
        except OSError:
            return False
        try:
            _try_lock_fd(fd)
            _unlock_fd(fd)
            return False
        except OSError:
            return True
        finally:
            os.close(fd)

    @classmethod
    def is_token_alive(cls, locks_dir: Path, token: str, own_token: str | None = None) -> bool:
        if own_token is not None and token == own_token:
            return True
        lock_path = locks_dir / f"session_{token}.lock"
        if not lock_path.exists():
            return False
        if cls.is_held(lock_path):
            return True
        try:  # 没人拿着，说明原持有进程已死亡；清理死锁文件
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _try_lock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS book_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    selected_connector_name TEXT NOT NULL,
    selected_model TEXT NOT NULL,
    process_models_json TEXT NOT NULL DEFAULT '{}',
    budget_limit_micros INTEGER NOT NULL CHECK (budget_limit_micros >= 0),
    run_state TEXT NOT NULL CHECK (run_state IN ('running', 'stopped', 'paused')),
    stop_reason TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    consecutive_epoch INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_epoch >= 0),
    finalized_seq_counter INTEGER NOT NULL DEFAULT 0 CHECK (finalized_seq_counter >= 0),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    copy_id TEXT NOT NULL DEFAULT '',
    activation INTEGER NOT NULL DEFAULT 1 CHECK (activation >= 1)
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    token TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    decided_at REAL NOT NULL,
    used_at REAL,
    used_for TEXT,
    UNIQUE (kind, subject, token)
);

CREATE TRIGGER IF NOT EXISTS prevent_decisions_rewrite
BEFORE UPDATE ON decisions
WHEN OLD.used_at IS NOT NULL OR NEW.used_at IS NULL OR NEW.kind IS NOT OLD.kind OR NEW.subject IS NOT OLD.subject
     OR NEW.token IS NOT OLD.token OR NEW.detail_json IS NOT OLD.detail_json OR NEW.decided_at IS NOT OLD.decided_at
     OR NEW.decision_id IS NOT OLD.decision_id
BEGIN
    SELECT RAISE(ABORT, 'a decision can only be used once');
END;

CREATE TRIGGER IF NOT EXISTS prevent_decisions_delete
BEFORE DELETE ON decisions
BEGIN
    SELECT RAISE(ABORT, 'decisions cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS originals (
    original_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TRIGGER IF NOT EXISTS prevent_originals_update
BEFORE UPDATE ON originals
BEGIN
    SELECT RAISE(ABORT, 'originals are immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_originals_delete
BEFORE DELETE ON originals
BEGIN
    SELECT RAISE(ABORT, 'originals cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS artifact_versions (
    version_id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id TEXT NOT NULL,
    artifact_kind TEXT NOT NULL,
    version_no INTEGER NOT NULL CHECK (version_no >= 1),
    content_json TEXT NOT NULL,
    source_order_id TEXT,
    source_attempt_id TEXT,
    basis_versions_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    UNIQUE (artifact_kind, artifact_id, version_no)
);

CREATE TRIGGER IF NOT EXISTS prevent_artifact_versions_update
BEFORE UPDATE ON artifact_versions
BEGIN
    SELECT RAISE(ABORT, 'artifact_versions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_artifact_versions_delete
BEFORE DELETE ON artifact_versions
BEGIN
    SELECT RAISE(ABORT, 'artifact_versions cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS adopted_versions (
    artifact_kind TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    version_id INTEGER NOT NULL REFERENCES artifact_versions(version_id),
    updated_at REAL NOT NULL,
    updated_reason TEXT NOT NULL,
    PRIMARY KEY (artifact_kind, artifact_id)
);

CREATE TABLE IF NOT EXISTS work_orders (
    order_id TEXT PRIMARY KEY,
    round_no INTEGER NOT NULL CHECK (round_no >= 1),
    process_name TEXT NOT NULL,
    connector_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    target_units_json TEXT NOT NULL,
    remaining_units_json TEXT NOT NULL,
    basis_versions_json TEXT NOT NULL DEFAULT '{}',
    max_cost_micros INTEGER NOT NULL CHECK (max_cost_micros >= 0),
    current_step INTEGER NOT NULL DEFAULT 1 CHECK (current_step >= 1),
    step_max_costs_json TEXT,
    step_history_json TEXT NOT NULL DEFAULT '[]',
    step_materials_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'completed', 'failed', 'uncertain', 'voided')),
    next_attempt_reason TEXT NOT NULL DEFAULT 'initial',
    retry_with_feedback_used INTEGER NOT NULL DEFAULT 0 CHECK (retry_with_feedback_used IN (0, 1)),
    split_used INTEGER NOT NULL DEFAULT 0 CHECK (split_used IN (0, 1)),
    reissue_used INTEGER NOT NULL DEFAULT 0 CHECK (reissue_used IN (0, 1)),
    pending_feedback TEXT,
    split_parts_json TEXT,
    active_part_index INTEGER,
    not_accepted_wait_started_at REAL,
    not_accepted_next_retry_at REAL,
    finalized_at REAL,
    finalized_seq INTEGER,
    finalized_epoch INTEGER,
    failure_reason TEXT,
    completion_note TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    single_send INTEGER NOT NULL DEFAULT 0 CHECK (single_send IN (0, 1)),
    reused_json TEXT,
    later_round INTEGER,
    batch_hold TEXT,
    way TEXT CHECK (way IS NULL OR way IN ('now', 'batch'))
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    round_no INTEGER NOT NULL,
    connector_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('building', 'submitting', 'submitted', 'unsure', 'lost', 'fetched', 'dropped')),
    item_count INTEGER NOT NULL,
    queue_tokens INTEGER NOT NULL DEFAULT 0,
    owner_token TEXT,
    remote_id TEXT,
    remote_state TEXT,
    remote_counts_json TEXT,
    words TEXT,
    created_at REAL NOT NULL,
    submitted_at REAL,
    checked_at REAL,
    next_check_at REAL NOT NULL DEFAULT 0,
    cancel_asked_at REAL,
    cancel_sent_at REAL,
    ended_at REAL
);

CREATE TABLE IF NOT EXISTS send_attempts (
    attempt_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    part_index INTEGER,
    step_no INTEGER NOT NULL DEFAULT 1 CHECK (step_no >= 1),
    attempt_reason TEXT NOT NULL CHECK (attempt_reason IN ('initial', 'retry_with_feedback', 'split', 'reissue', 'refill')),
    sent_units_json TEXT NOT NULL,
    request_payload_json TEXT NOT NULL,
    connector_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    reserved_max_cost_micros INTEGER NOT NULL CHECK (reserved_max_cost_micros >= 0),
    actual_cost_micros INTEGER CHECK (actual_cost_micros IS NULL OR actual_cost_micros >= 0),
    cost_estimated INTEGER NOT NULL DEFAULT 0 CHECK (cost_estimated IN (0, 1)),
    accounting_state TEXT NOT NULL CHECK (accounting_state IN ('reserved', 'uncertain_charged', 'settled', 'released')),
    outcome TEXT NOT NULL CHECK (outcome IN (
        'in_flight',
        'received_unprocessed',
        'processed',
        'not_accepted',
        'connector_unavailable',
        'uncertain',
        'late_archived',
        'awaiting_batch',
        'failed_in_batch'
    )),
    round_no INTEGER,
    batch_id TEXT REFERENCES batches(batch_id),
    batch_key TEXT UNIQUE,
    refill_of TEXT,
    awaiting_receipt_for TEXT,
    is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0, 1)),
    owner_pid INTEGER,
    owner_token TEXT,
    provider_request_id TEXT,
    sent_at REAL NOT NULL,
    received_at REAL,
    settled_at REAL,
    raw_response_json TEXT,
    response_processed INTEGER NOT NULL DEFAULT 0 CHECK (response_processed IN (0, 1)),
    error_detail TEXT
);

CREATE TABLE IF NOT EXISTS findings_records (
    finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    attempt_id TEXT NOT NULL REFERENCES send_attempts(attempt_id),
    process_name TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL,
    issue_text TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    is_salvaged INTEGER NOT NULL DEFAULT 0 CHECK (is_salvaged IN (0, 1)),
    adopted INTEGER NOT NULL DEFAULT 0 CHECK (adopted IN (0, 1)),
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS salvaged_drafts (
    draft_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    attempt_id TEXT NOT NULL REFERENCES send_attempts(attempt_id),
    raw_partial_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS order_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT,
    attempt_id TEXT,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_orders_round_status ON work_orders(round_no, status);
CREATE INDEX IF NOT EXISTS idx_send_attempts_order ON send_attempts(order_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_send_attempts_outcome ON send_attempts(outcome, response_processed);
CREATE INDEX IF NOT EXISTS idx_send_attempts_batch ON send_attempts(batch_id);
CREATE INDEX IF NOT EXISTS idx_findings_order ON findings_records(order_id);
"""

# --- 只看一眼书库，不留痕迹 ---


def log_files(db_path: Path) -> list[Path]:
    """还没并回主库的日志；没有就是空的。"""
    return [p for p in (Path(f"{db_path}-wal"), Path(f"{db_path}-journal")) if p.exists() and p.stat().st_size > 0]


@contextlib.contextmanager
def peeking(db_path: Path) -> Iterator[sqlite3.Connection]:
    """不经产品的开书路子看一眼书库：原处的文件清单和字节都不变。

    没有未并的日志就当成不会变的文件只读打开；有日志的，主库和日志一起拷到临时夹里再看，不漏掉日志里的内容。
    """
    logs = log_files(db_path)
    with tempfile.TemporaryDirectory(prefix="xinyiju_peek_") if logs else contextlib.nullcontext() as room:
        seen = db_path
        if room is not None:
            seen = Path(room) / db_path.name
            for path in (db_path, *logs):
                shutil.copyfile(path, seen.with_name(path.name))
        conn = sqlite3.connect(str(seen), timeout=5.0) if logs else sqlite3.connect(seen.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def schema_version(db_path: Path) -> int:
    """书库自己写的结构版本，不留痕迹。不是 SQLite 的、坏了的报 UnsupportedSchemaError。"""
    if not log_files(db_path):
        try:
            with db_path.open("rb") as fh:
                header = fh.read(100)
        except OSError as exc:
            raise UnsupportedSchemaError(f"无法读取书库文件头：{exc}") from exc
        if len(header) < 100 or header[:16] != b"SQLite format 3\x00":
            raise UnsupportedSchemaError("不支持的书库文件格式（非有效 SQLite 3 文件头）")
        return int(struct.unpack(">i", header[60:64])[0])
    try:
        with peeking(db_path) as conn:
            return int(conn.execute("PRAGMA user_version;").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        raise UnsupportedSchemaError(f"不支持或损坏的书库文件：{exc}") from exc


def _once_free(work: Callable[[], Any]) -> Any:
    """本机的小登记正被别的进程换上、读着，隔一会儿再试。"""
    for left in range(50, -1, -1):
        try:
            return work()
        except PermissionError:
            if not left:
                raise
            time.sleep(0.01)


def read_json(path: Path) -> dict[str, Any]:
    """读一份本机小登记；没有的是空的，坏的抛 ValueError。"""
    try:
        told = json.loads(_once_free(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    if not isinstance(told, dict):
        raise ValueError(f"{path.name} 的样子不对")
    return told


@contextlib.contextmanager
def changing_json(path: Path, read: Callable[[], dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """几个进程一起改一份本机小登记也不丢：拿着锁读、改、写临时文件、整个换上去。拿不到锁的抛 OSError。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f"{path}.lock", os.O_CREAT | os.O_RDWR)
    try:
        for left in range(200, -1, -1):
            try:
                _try_lock_fd(fd)
                break
            except OSError:
                if not left:
                    raise
                time.sleep(0.02)
        try:
            told = read()
            yield told
            temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            temp.write_text(json.dumps(told, ensure_ascii=False, indent=1), encoding="utf-8")
            _once_free(lambda: os.replace(temp, path))
        finally:
            _unlock_fd(fd)
    finally:
        os.close(fd)


def space_for(folder: Path, adds: int) -> dict[str, Any]:
    """在 folder 所在的盘上再写 adds 字节够不够：除了要写的，还留出 1 GiB 和一成里大的那个。只问，不写。"""
    keep = max(KEEP_FREE_BYTES, adds // 10)
    free = shutil.disk_usage(folder).free
    return {"adds": adds, "keep": keep, "needs": adds + keep, "free": free, "ok": free >= adds + keep}


class BookStore:
    """单本书的持久化仓储。"""

    DB_FILENAME = "book.sqlite3"
    ORIGINALS_DIRNAME = "originals"
    PROFILE_FILENAME = "book_profile.md"
    LOCKS_DIRNAME = ".locks"

    def __init__(self, book_dir: Path | str) -> None:
        self.book_dir = Path(book_dir)
        self.db_path = self.book_dir / self.DB_FILENAME
        self.originals_dir = self.book_dir / self.ORIGINALS_DIRNAME
        self.profile_path = self.book_dir / self.PROFILE_FILENAME
        self.locks_dir = self.book_dir / self.LOCKS_DIRNAME
        self._conn: sqlite3.Connection | None = None
        self._tx_fault_hook: Callable[[str], None] | None = None

    def set_tx_fault_hook(self, hook: Callable[[str], None] | None) -> None:
        """强杀测试用：每个事务提交前/后回调（参数 before_commit / after_commit）。"""
        self._tx_fault_hook = hook

    @classmethod
    def create_book(
        cls,
        book_dir: Path | str,
        *,
        book_id: str,
        title: str,
        selected_connector_name: str,
        selected_model: str,
        budget_limit_micros: int,
        process_models: dict[str, str] | None = None,
    ) -> "BookStore":
        """为一本书新建文件夹、原件区、纯文本书情与 SQLite 事务库。"""
        _validate_safe_id(book_id, "book_id")
        if budget_limit_micros < 0:
            raise ValueError("budget_limit_micros 不能为负")
        normalized_process_models = validate_process_models(process_models)
        store = cls(book_dir)
        if store.db_path.exists():
            raise StorageError(f"书库已存在：{store.db_path}")

        store.book_dir.mkdir(parents=True, exist_ok=True)
        store.originals_dir.mkdir(parents=True, exist_ok=True)
        store._write_profile_atomic(
            f"# 书情：{title}\n\n> 状态：现行。本书纯文本书情预留文件，供后续识书与通书写入。\n"
        )
        store._open_new_db()
        now = time.time()
        with store.immediate_transaction() as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION};")
            conn.execute(
                """
                INSERT INTO book_meta (
                    id, book_id, title, selected_connector_name, selected_model,
                    process_models_json, budget_limit_micros, run_state, stop_reason,
                    consecutive_failures, consecutive_epoch, finalized_seq_counter,
                    created_at, updated_at, copy_id
                ) VALUES (1, ?, ?, ?, ?, ?, ?, 'running', NULL, 0, 0, 0, ?, ?, ?)
                """,
                (
                    book_id,
                    title,
                    selected_connector_name,
                    selected_model,
                    json.dumps(normalized_process_models, ensure_ascii=False, sort_keys=True),
                    budget_limit_micros,
                    now,
                    now,
                    uuid.uuid4().hex,
                ),
            )
        return store

    @classmethod
    def _verify_existing_db_schema(cls, db_path: Path) -> None:
        """在 SQLite 打开既有书库之前无副作用地核查结构版本。

        - 没有未合并日志（-wal/-journal 不存在或为空）时，直接读文件头偏移 60 处的
          user_version（4 字节大端整数），完全不经 SQLite 打开，绝不生成 -wal/-shm；
        - 存在未合并日志时，把主库与日志文件复制到系统临时目录再经 SQLite 核查，
          既不忽略日志中的版本号更新，也不触碰原目录中任何一个文件的字节或文件列表。
        """
        schema_ver = schema_version(db_path)
        if schema_ver not in (CURRENT_SCHEMA_VERSION, GUARDED_SCHEMA_VERSION):
            raise UnsupportedSchemaError(
                f"不支持的书库结构版本：{schema_ver}（当前仅支持版本 {CURRENT_SCHEMA_VERSION}、{GUARDED_SCHEMA_VERSION}；"
                f"不认得的结构一律不写）"
            )

    @classmethod
    def open_book(cls, book_dir: Path | str) -> "BookStore":
        store = cls(book_dir)
        if not store.db_path.exists():
            raise StorageError(f"找不到书库：{store.db_path}")
        store.open()
        store.reconcile_originals_dir()
        return store

    def _open_new_db(self) -> None:
        """仅供 create_book 新建空白书库时调用，不走既有库版本预检。"""
        if self._conn is not None:
            return
        self._connect_sqlite()

    def _connect_sqlite(self) -> None:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,  # 手动 BEGIN IMMEDIATE 控制原子事务
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        self._conn = conn

    def open(self) -> None:
        if self._conn is not None:
            return
        if not self.db_path.exists():
            raise StorageError(f"找不到书库：{self.db_path}")
        self._verify_existing_db_schema(self.db_path)
        self._connect_sqlite()

    def another(self) -> "BookStore":
        """同一本已经打开的书，另一条线用的另一个连接。版本开书时核过了，不再核一遍；要在用它的那条线里调。"""
        made = BookStore(self.book_dir)
        made._connect_sqlite()
        return made

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.open()
        assert self._conn is not None
        return self._conn

    @contextlib.contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """跨进程安全的 SQLite BEGIN IMMEDIATE 原子事务。"""
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE;")
        try:
            yield conn
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        else:
            if conn.in_transaction:
                hook = self._tx_fault_hook
                if hook is not None:
                    hook("before_commit")
                conn.execute("COMMIT;")
                if hook is not None:
                    hook("after_commit")

    def checkpoint(self, *, busy_timeout_ms: int | None = None) -> tuple[int, int, int]:
        """执行 WAL checkpoint（TRUNCATE），返回 (busy, log_frames, checkpointed_frames)。"""
        if busy_timeout_ms is not None:
            self.conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
        try:
            row = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            if row is None:
                return (0, 0, 0)
            return (int(row[0]), int(row[1]), int(row[2]))
        finally:
            if busy_timeout_ms is not None:
                self.conn.execute("PRAGMA busy_timeout = 10000;")

    def close(self, *, do_checkpoint: bool = True) -> None:
        if self._conn is None:
            return
        try:
            if do_checkpoint:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            self._conn.close()
            self._conn = None

    def prepare_for_backup(self) -> None:
        """备份前确认书未在办、做 WAL checkpoint 并核实合并完整后关闭连接。"""
        busy_attempt = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM send_attempts WHERE outcome IN ('in_flight', 'received_unprocessed')"
        ).fetchone()
        if busy_attempt and int(busy_attempt["cnt"]) > 0:
            raise BookBusyError("书尚有在途发送或未处理回件，不能直接打包备份")
        if self.conn.execute("SELECT 1 FROM batches WHERE state IN ('building', 'submitting', 'submitted', 'unsure') LIMIT 1").fetchone():
            raise BookBusyError("书还有交出去、没有取回的批，此时整夹拷走不是完整备份，请先取回再备份")
        busy_order = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM work_orders WHERE status = 'in_progress'"
        ).fetchone()
        if busy_order and int(busy_order["cnt"]) > 0:
            raise BookBusyError("书尚有在办派工单，不能直接打包备份")
        uncertain_order = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM work_orders WHERE status = 'uncertain'"
        ).fetchone()
        if uncertain_order and int(uncertain_order["cnt"]) > 0:
            raise BookBusyError("书尚有结果不明的派工单，此时整夹拷走不是完整备份，请先查明或收场后再备份")
        uncertain_attempt = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM send_attempts WHERE outcome = 'uncertain' AND is_superseded = 0"
        ).fetchone()
        if uncertain_attempt and int(uncertain_attempt["cnt"]) > 0:
            raise BookBusyError("书尚有未收场的结果不明发送，此时整夹拷走不是完整备份，请先查明或收场后再备份")

        busy, log_frames, checkpointed = self.checkpoint(busy_timeout_ms=200)
        if busy != 0 or log_frames != checkpointed:
            raise BookBusyError(
                f"WAL checkpoint 未能完整合并（busy={busy}, log={log_frames}, checkpointed={checkpointed}），请关闭其他连接后重试"
            )
        self.close(do_checkpoint=False)
        # 清理空的锁目录，保持备份文件夹干净
        if self.locks_dir.exists():
            for child in self.locks_dir.iterdir():
                try:
                    child.unlink()
                except OSError:
                    pass
            try:
                self.locks_dir.rmdir()
            except OSError:
                pass

    # --- 纯文本书情（人能直接读，别的程序也能用） ---

    def _write_profile_atomic(self, text: str) -> None:
        tmp_path = self.book_dir / f".{self.PROFILE_FILENAME}.{os.getpid()}.tmp"
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, self.profile_path)

    def read_book_profile(self) -> str:
        return self.profile_path.read_text(encoding="utf-8")

    def write_book_profile(self, text: str) -> None:
        self._write_profile_atomic(text)

    # --- 原件区（只存原样和校验值，绝不修改） ---

    def _safe_unlink_file(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        try:
            path.unlink()
        except OSError:
            pass

    def reconcile_originals_dir(self) -> int:
        """重启或打开书库时清理原件区已失效进程的未登记孤立/临时文件，并补齐已提交未改名的原件。"""
        if not self.originals_dir.exists():
            return 0
        rows = self.conn.execute(
            "SELECT original_id, rel_path, sha256 FROM originals"
        ).fetchall()
        registered_names: set[str] = set()
        for row in rows:
            abs_path = self.book_dir / row["rel_path"]
            registered_names.add(abs_path.name)
            if not abs_path.exists():
                # 若上次在数据库提交后、改名前强杀（写入进程已不在），且临时文件校验值完全一致，则补完改名
                prefix = f".{row['original_id']}."
                for candidate in self.originals_dir.iterdir():
                    if (
                        candidate.is_file()
                        and candidate.name.startswith(prefix)
                        and candidate.name.endswith(".tmp")
                    ):
                        candidate_pid = _extract_tmp_pid(candidate.name)
                        if candidate_pid is not None and _is_pid_alive(candidate_pid):
                            # 写入进程仍存活，交由原进程自行改名，避免抢占其临时文件
                            continue
                        if compute_sha256_file(candidate) == row["sha256"]:
                            os.replace(candidate, abs_path)
                            os.chmod(abs_path, stat.S_IREAD)
                            break

        cleaned = 0
        for child in list(self.originals_dir.iterdir()):
            if child.is_dir():
                continue
            if child.name not in registered_names:
                tmp_pid = _extract_tmp_pid(child.name)
                if tmp_pid is not None and _is_pid_alive(tmp_pid):
                    # 写入进程仍在运行，绝不删除其他进程正在写的临时文件
                    continue
                self._safe_unlink_file(child)
                cleaned += 1
        return cleaned

    def add_original(
        self,
        original_id: str,
        filename: str,
        data: bytes,
        *,
        _before_commit_hook: Callable[[], None] | None = None,
        _after_commit_before_rename_hook: Callable[[], None] | None = None,
    ) -> OriginalRecord:
        _validate_safe_id(original_id, "original_id")
        safe_name = _sanitize_filename(filename)
        rel_path = f"{self.ORIGINALS_DIRNAME}/{original_id}__{safe_name}"
        abs_path = self.book_dir / rel_path
        sha = compute_sha256_bytes(data)
        now = time.time()

        self.originals_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.originals_dir / f".{original_id}.{os.getpid()}.tmp"
        tmp_path.write_bytes(data)

        try:
            with self.immediate_transaction() as conn:
                existing = conn.execute(
                    "SELECT 1 FROM originals WHERE original_id = ?",
                    (original_id,),
                ).fetchone()
                if existing is not None:
                    raise OriginalImmutableError(f"原件 {original_id!r} 已存在，禁止覆盖或修改")
                if abs_path.exists():
                    # 数据库未登记但磁盘残留同名孤立文件，先清理再登记
                    self._safe_unlink_file(abs_path)

                conn.execute(
                    """
                    INSERT INTO originals (original_id, rel_path, filename, size_bytes, sha256, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (original_id, rel_path, safe_name, len(data), sha, now),
                )
                self._append_event(
                    conn,
                    event_type="original_added",
                    detail={"original_id": original_id, "rel_path": rel_path, "sha256": sha},
                    created_at=now,
                )
                if _before_commit_hook is not None:
                    _before_commit_hook()
        except BaseException:
            self._safe_unlink_file(tmp_path)
            raise

        if _after_commit_before_rename_hook is not None:
            _after_commit_before_rename_hook()

        try:
            os.replace(tmp_path, abs_path)
        except FileNotFoundError:
            # 兜底：若改名时临时文件缺失，用手上的原件数据直接落成正式文件
            if not abs_path.exists():
                abs_path.write_bytes(data)
            elif compute_sha256_file(abs_path) != sha:
                raise OriginalIntegrityError(f"原件 {original_id!r} 正式文件已存在但校验值不符")
        # 设为只读，防误改
        os.chmod(abs_path, stat.S_IREAD)

        return OriginalRecord(
            original_id=original_id,
            rel_path=rel_path,
            filename=safe_name,
            size_bytes=len(data),
            sha256=sha,
            created_at=now,
        )

    def list_originals(self) -> list[OriginalRecord]:
        rows = self.conn.execute(
            "SELECT original_id, rel_path, filename, size_bytes, sha256, created_at "
            "FROM originals ORDER BY original_id ASC"
        ).fetchall()
        return [
            OriginalRecord(
                original_id=r["original_id"],
                rel_path=r["rel_path"],
                filename=r["filename"],
                size_bytes=int(r["size_bytes"]),
                sha256=r["sha256"],
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def read_original_bytes(self, original_id: str) -> bytes:
        row = self.conn.execute(
            "SELECT rel_path, sha256 FROM originals WHERE original_id = ?",
            (original_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"原件不存在：{original_id!r}")
        abs_path = self.book_dir / row["rel_path"]
        if not abs_path.exists():
            raise OriginalIntegrityError(f"原件文件缺失：{row['rel_path']}")
        data = abs_path.read_bytes()
        if compute_sha256_bytes(data) != row["sha256"]:
            raise OriginalIntegrityError(f"原件 {original_id!r} 校验值已改变，疑似被外部篡改")
        return data

    def verify_originals(self) -> dict[str, str]:
        """重算全部外部原件文件的 SHA-256 并与数据库记录比对；若有任何不一致即抛出异常。"""
        verified: dict[str, str] = {}
        for rec in self.list_originals():
            abs_path = self.book_dir / rec.rel_path
            if not abs_path.exists():
                raise OriginalIntegrityError(f"原件缺失：{rec.original_id} ({rec.rel_path})")
            actual_sha = compute_sha256_file(abs_path)
            if actual_sha != rec.sha256:
                raise OriginalIntegrityError(
                    f"原件 {rec.original_id} 校验值不符：记录 {rec.sha256}，实际 {actual_sha}"
                )
            verified[rec.original_id] = actual_sha
        return verified

    # --- 成果版本与当前采用指针（只添新版，采用版本单独记） ---

    def append_artifact_version_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        artifact_id: str,
        artifact_kind: str,
        content: dict[str, Any],
        source_order_id: str | None = None,
        source_attempt_id: str | None = None,
        basis_versions: dict[str, Any] | None = None,
        created_at: float | None = None,
    ) -> int:
        """在已有事务中向 artifact_versions 追加一个不可变新版本，返回 version_id。"""
        if artifact_kind == "segment":
            _check_segment(artifact_id, content)
        now = created_at if created_at is not None else time.time()
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) AS max_ver FROM artifact_versions "
            "WHERE artifact_kind = ? AND artifact_id = ?",
            (artifact_kind, artifact_id),
        ).fetchone()
        next_ver = int(row["max_ver"]) + 1
        cursor = conn.execute(
            """
            INSERT INTO artifact_versions (
                artifact_id, artifact_kind, version_no, content_json,
                source_order_id, source_attempt_id, basis_versions_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                artifact_kind,
                next_ver,
                json.dumps(content, ensure_ascii=False, sort_keys=True),
                source_order_id,
                source_attempt_id,
                json.dumps(basis_versions or {}, ensure_ascii=False, sort_keys=True),
                now,
            ),
        )
        return int(cursor.lastrowid)

    def set_adopted_version_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        artifact_id: str,
        version_id: int,
        reason: str,
        artifact_kind: str | None = None,
        updated_at: float | None = None,
    ) -> None:
        """在已有事务中按（种类＋对象号）只改 adopted_versions 里的采用指针。"""
        now = updated_at if updated_at is not None else time.time()
        owner = conn.execute(
            "SELECT version_id, artifact_id, artifact_kind, version_no, content_json "
            "FROM artifact_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
        if owner is None or owner["artifact_id"] != artifact_id:
            raise StorageError(f"版本 {version_id} 不属于成果身份 {artifact_id!r}")
        resolved_kind = artifact_kind if artifact_kind is not None else str(owner["artifact_kind"])
        if str(owner["artifact_kind"]) != resolved_kind:
            raise StorageError(
                f"版本 {version_id} 属于种类 {owner['artifact_kind']!r}，与请求的 {resolved_kind!r} 不符"
            )
        _load_content(owner)  # 坏段版不许设为当前
        conn.execute(
            """
            INSERT INTO adopted_versions (artifact_kind, artifact_id, version_id, updated_at, updated_reason)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(artifact_kind, artifact_id) DO UPDATE SET
                version_id = excluded.version_id,
                updated_at = excluded.updated_at,
                updated_reason = excluded.updated_reason
            """,
            (resolved_kind, artifact_id, version_id, now, reason),
        )

    def save_and_adopt_artifact(
        self,
        *,
        artifact_id: str,
        artifact_kind: str,
        content: dict[str, Any],
        source_order_id: str | None = None,
        source_attempt_id: str | None = None,
        basis_versions: dict[str, Any] | None = None,
        reason: str = "direct_save",
    ) -> int:
        with self.immediate_transaction() as conn:
            vid = self.append_artifact_version_in_tx(
                conn,
                artifact_id=artifact_id,
                artifact_kind=artifact_kind,
                content=content,
                source_order_id=source_order_id,
                source_attempt_id=source_attempt_id,
                basis_versions=basis_versions,
            )
            self.set_adopted_version_in_tx(
                conn,
                artifact_kind=artifact_kind,
                artifact_id=artifact_id,
                version_id=vid,
                reason=reason,
            )
            return vid

    def save_program_artifact(
        self,
        *,
        artifact_id: str,
        artifact_kind: str,
        content: dict[str, Any],
        reason: str = "program_save",
    ) -> int:
        """程序自己做出来的成果（应办页单、骑缝、段、缺口、疑问、落笔、进度等）按登记处校验后，用现成“种类＋对象号”存取并采用。"""
        PROGRAM_ARTIFACT_REGISTRY.validate(artifact_kind, content)
        return self.save_and_adopt_artifact(
            artifact_id=artifact_id,
            artifact_kind=artifact_kind,
            content=content,
            reason=reason,
        )

    def get_reading_review_second_model(self) -> str | None:
        """读页复看第二次的更强型号；未选返回 None（绝不拿默认型号兜底）。"""
        meta = self.get_book_meta()
        return meta["process_models"].get(READING_REVIEW_SECOND_MODEL_KEY) or None

    def get_artifact_by_version_id(self, version_id: int) -> ArtifactVersionRecord | None:
        """按精确 version_id 读取某一版成果（同版快照读取，绝不混入后来出的新版）。"""
        row = self.conn.execute(
            """
            SELECT version_id, artifact_id, artifact_kind, version_no,
                   content_json, source_order_id, source_attempt_id,
                   basis_versions_json, created_at
            FROM artifact_versions WHERE version_id = ?
            """,
            (version_id,),
        ).fetchone()
        return self._row_to_artifact(row) if row is not None else None

    def get_artifacts_by_version_ids(self, version_ids: Iterable[int]) -> dict[int, ArtifactVersionRecord]:
        """一次取很多版，少跑几趟库；没有的不在里面。取底本这种一要就是全书的用它。"""
        wanted, out = list(dict.fromkeys(version_ids)), {}
        for start in range(0, len(wanted), 500):
            some = wanted[start:start + 500]
            for row in self.conn.execute(
                f"""
                SELECT version_id, artifact_id, artifact_kind, version_no,
                       content_json, source_order_id, source_attempt_id,
                       basis_versions_json, created_at
                FROM artifact_versions WHERE version_id IN ({",".join("?" * len(some))})
                """,
                some,
            ):
                out[int(row["version_id"])] = self._row_to_artifact(row)
        return out

    def rollback_adopted_version(
        self,
        artifact_id: str,
        target_version_id: int,
        reason: str = "rollback",
        *,
        artifact_kind: str | None = None,
    ) -> None:
        """退回旧版：按（种类＋对象号）只改采用的那一处，旧版新版都在，已花费用不动。"""
        now = time.time()
        with self.immediate_transaction() as conn:
            owner = conn.execute(
                "SELECT artifact_kind FROM artifact_versions WHERE version_id = ?",
                (target_version_id,),
            ).fetchone()
            resolved_kind = (
                artifact_kind
                if artifact_kind is not None
                else (str(owner["artifact_kind"]) if owner is not None else None)
            )
            self.set_adopted_version_in_tx(
                conn,
                artifact_kind=resolved_kind,
                artifact_id=artifact_id,
                version_id=target_version_id,
                reason=reason,
                updated_at=now,
            )
            self._append_event(
                conn,
                event_type="adopted_version_rolled_back",
                detail={
                    "artifact_kind": resolved_kind,
                    "artifact_id": artifact_id,
                    "target_version_id": target_version_id,
                    "reason": reason,
                },
                created_at=now,
            )

    def get_adopted_artifact(
        self,
        artifact_id: str,
        *,
        artifact_kind: str | None = None,
    ) -> ArtifactVersionRecord | None:
        if artifact_kind is not None:
            rows = _adopted_rows(self.conn, "WHERE a.artifact_kind = ? AND a.artifact_id = ?", (artifact_kind, artifact_id))
        else:
            rows = _adopted_rows(self.conn, "WHERE a.artifact_id = ?", (artifact_id,))
        if not rows:
            return None
        if len(rows) > 1:
            kinds = [str(r["artifact_kind"]) for r in rows]
            raise StorageError(
                f"对象号 {artifact_id!r} 下存在多种成果（{kinds}），必须指明 artifact_kind"
            )
        return self._row_to_artifact(rows[0])

    def list_adopted_artifacts(
        self,
        *,
        artifact_kind: str | None = None,
    ) -> dict[str, ArtifactVersionRecord]:
        if artifact_kind is not None:
            rows = _adopted_rows(self.conn, "WHERE a.artifact_kind = ?", (artifact_kind,))
            return {r["artifact_id"]: self._row_to_artifact(r) for r in rows}

        result: dict[str, ArtifactVersionRecord] = {}
        seen_ids: set[str] = set()
        for r in _adopted_rows(self.conn):
            aid = str(r["artifact_id"])
            if aid in seen_ids:
                # 存在同对象号多种类时，改用 list_adopted_artifacts_by_key() 或传入 artifact_kind
                raise StorageError(
                    f"存在同对象号多种类成果（{aid!r}），请传入 artifact_kind 或调用 list_adopted_artifacts_by_key()"
                )
            seen_ids.add(aid)
            result[aid] = self._row_to_artifact(r)
        return result

    def list_adopted_artifacts_by_key(self) -> dict[tuple[str, str], ArtifactVersionRecord]:
        """按 (artifact_kind, artifact_id) 返回全部当前采用的成果，绝不互相顶掉。"""
        return {
            (str(r["artifact_kind"]), str(r["artifact_id"])): self._row_to_artifact(r)
            for r in _adopted_rows(self.conn)
        }

    def list_artifact_versions(
        self,
        artifact_id: str,
        *,
        artifact_kind: str | None = None,
    ) -> list[ArtifactVersionRecord]:
        if artifact_kind is not None:
            rows = self.conn.execute(
                """
                SELECT version_id, artifact_id, artifact_kind, version_no,
                       content_json, source_order_id, source_attempt_id,
                       basis_versions_json, created_at
                FROM artifact_versions
                WHERE artifact_kind = ? AND artifact_id = ?
                ORDER BY version_no ASC
                """,
                (artifact_kind, artifact_id),
            ).fetchall()
            return [self._row_to_artifact(r) for r in rows]

        rows = self.conn.execute(
            """
            SELECT version_id, artifact_id, artifact_kind, version_no,
                   content_json, source_order_id, source_attempt_id,
                   basis_versions_json, created_at
            FROM artifact_versions
            WHERE artifact_id = ?
            ORDER BY artifact_kind ASC, version_no ASC
            """,
            (artifact_id,),
        ).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    def list_versions_of(self, artifact_ids: Iterable[str], *, artifact_kind: str) -> dict[str, list[ArtifactVersionRecord]]:
        """一次取好些对象的历次版本，各照先后；没有的交回空列表。要全书各段的历次译文时用它，不一段一段地问。"""
        out: dict[str, list[ArtifactVersionRecord]] = {aid: [] for aid in artifact_ids}
        wanted = list(out)
        for start in range(0, len(wanted), 500):
            some = wanted[start:start + 500]
            for row in self.conn.execute(
                f"""
                SELECT version_id, artifact_id, artifact_kind, version_no,
                       content_json, source_order_id, source_attempt_id,
                       basis_versions_json, created_at
                FROM artifact_versions WHERE artifact_kind = ? AND artifact_id IN ({",".join("?" * len(some))})
                ORDER BY version_no ASC
                """,
                (artifact_kind, *some),
            ):
                out[row["artifact_id"]].append(self._row_to_artifact(row))
        return out

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> ArtifactVersionRecord:
        return ArtifactVersionRecord(
            version_id=int(row["version_id"]),
            artifact_id=row["artifact_id"],
            artifact_kind=row["artifact_kind"],
            version_no=int(row["version_no"]),
            content=_load_content(row),
            source_order_id=row["source_order_id"],
            source_attempt_id=row["source_attempt_id"],
            basis_versions={} if row["basis_versions_json"] == "{}" else json.loads(row["basis_versions_json"]),
            created_at=float(row["created_at"]),
        )

    # --- 依据快照、总账重算与规范快照导出 ---

    def snapshot_basis_versions(
        self,
        conn: sqlite3.Connection,
        *,
        original_ids: list[str] | None = None,
        artifact_ids: list[str] | None = None,
        artifact_keys: list[tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """派活时由程序自动记录所依据的原件校验值与成果采用版本（按种类＋对象号认）。"""
        wanted = None if original_ids is None else list(set(original_ids))
        orig_rows = conn.execute(
            "SELECT original_id, sha256 FROM originals "
            f"{'' if wanted is None else 'WHERE original_id IN (' + ','.join('?' * len(wanted)) + ')'} ORDER BY original_id ASC",
            wanted or [],
        ).fetchall()
        originals_map = {r["original_id"]: r["sha256"] for r in orig_rows}

        # 依据按 artifact_kind 与 artifact_id 分两栏保存为有序列表，绝不用冒号拼串
        artifacts_list = [
            {
                "artifact_kind": str(r["artifact_kind"]),
                "artifact_id": str(r["artifact_id"]),
                "version_id": int(r["version_id"]),
                "version_no": int(r["version_no"]),
            }
            for r in _adopted_numbers(
                conn, None if artifact_keys is None else set(artifact_keys),
                None if artifact_ids is None else set(artifact_ids))
        ]
        return {"originals": originals_map, "adopted_artifacts": artifacts_list}

    def get_book_meta(self) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM book_meta WHERE id = 1").fetchone()
        if row is None:
            raise StorageError("book_meta 缺失")
        return {
            "book_id": row["book_id"],
            "title": row["title"],
            "selected_connector_name": row["selected_connector_name"],
            "selected_model": row["selected_model"],
            "process_models": json.loads(row["process_models_json"]),
            "budget_limit_micros": int(row["budget_limit_micros"]),
            "run_state": row["run_state"],
            "stop_reason": row["stop_reason"],
            "consecutive_failures": int(row["consecutive_failures"]),
            "consecutive_epoch": int(row["consecutive_epoch"]),
            "finalized_seq_counter": int(row["finalized_seq_counter"]),
            "copy_id": row["copy_id"],
            "activation": int(row["activation"]),
        }

    def recompute_summary(self) -> dict[str, Any]:
        """完全从原件、成果、事务记录三样重新计算账目和统计数字。"""
        meta = self.get_book_meta()
        orig_count = int(self.conn.execute("SELECT COUNT(*) FROM originals").fetchone()[0])
        ver_count = int(self.conn.execute("SELECT COUNT(*) FROM artifact_versions").fetchone()[0])
        adopted_count = int(self.conn.execute("SELECT COUNT(*) FROM adopted_versions").fetchone()[0])
        findings_count = int(self.conn.execute("SELECT COUNT(*) FROM findings_records").fetchone()[0])

        status_counts = {s: 0 for s in sorted(VALID_ORDER_STATUSES)}
        for row in self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM work_orders GROUP BY status"
        ).fetchall():
            status_counts[row["status"]] = int(row["cnt"])

        attempt_rows = self.conn.execute(
            """
            SELECT accounting_state, reserved_max_cost_micros, actual_cost_micros, cost_estimated
            FROM send_attempts
            """
        ).fetchall()
        reserved_micros = 0
        uncertain_micros = 0
        settled_micros = 0
        estimated_settled_micros = 0
        released_count = 0
        for r in attempt_rows:
            state = r["accounting_state"]
            if state == "reserved":
                reserved_micros += int(r["reserved_max_cost_micros"])
            elif state == "uncertain_charged":
                uncertain_micros += int(r["reserved_max_cost_micros"])
            elif state == "settled":
                actual = int(r["actual_cost_micros"])
                settled_micros += actual
                if int(r["cost_estimated"]) == 1:
                    estimated_settled_micros += actual
            elif state == "released":
                released_count += 1

        committed_micros = reserved_micros + uncertain_micros + settled_micros
        remaining_micros = meta["budget_limit_micros"] - committed_micros

        return {
            "book_id": meta["book_id"],
            "title": meta["title"],
            "run_state": meta["run_state"],
            "stop_reason": meta["stop_reason"],
            "originals_count": orig_count,
            "artifact_versions_count": ver_count,
            "adopted_artifacts_count": adopted_count,
            "findings_records_count": findings_count,
            "order_status_counts": status_counts,
            "total_attempts": len(attempt_rows),
            "released_attempts": released_count,
            "budget_limit_micros": meta["budget_limit_micros"],
            "reserved_micros": reserved_micros,
            "uncertain_charged_micros": uncertain_micros,
            "settled_micros": settled_micros,
            "estimated_settled_micros": estimated_settled_micros,
            "committed_micros": committed_micros,
            "remaining_micros": remaining_micros,
        }

    def export_canonical_snapshot(self) -> bytes:
        """导出与本机路径无关的规范化书稿与总账字节串，用于迁移备份逐字节核对。"""
        self.verify_originals()
        meta = self.get_book_meta()
        originals = [
            {
                "original_id": r.original_id,
                "rel_path": r.rel_path,
                "filename": r.filename,
                "size_bytes": r.size_bytes,
                "sha256": r.sha256,
            }
            for r in self.list_originals()
        ]
        artifact_versions = [
            {
                "version_id": int(r["version_id"]),
                "artifact_id": r["artifact_id"],
                "artifact_kind": r["artifact_kind"],
                "version_no": int(r["version_no"]),
                "content": _load_content(r),
                "source_order_id": r["source_order_id"],
                "source_attempt_id": r["source_attempt_id"],
                "basis_versions": json.loads(r["basis_versions_json"]),
            }
            for r in self.conn.execute(
                "SELECT * FROM artifact_versions ORDER BY version_id ASC"
            ).fetchall()
        ]
        _adopted_rows(self.conn)  # 指针错配时不导出
        adopted_versions = [
            {
                "artifact_kind": r["artifact_kind"],
                "artifact_id": r["artifact_id"],
                "version_id": int(r["version_id"]),
                "updated_reason": r["updated_reason"],
            }
            for r in self.conn.execute(
                "SELECT artifact_kind, artifact_id, version_id, updated_reason "
                "FROM adopted_versions ORDER BY artifact_kind ASC, artifact_id ASC"
            ).fetchall()
        ]
        work_orders = [
            {
                "order_id": r["order_id"],
                "round_no": int(r["round_no"]),
                "process_name": r["process_name"],
                "connector_name": r["connector_name"],
                "model_name": r["model_name"],
                "target_units": json.loads(r["target_units_json"]),
                "remaining_units": json.loads(r["remaining_units_json"]),
                "basis_versions": json.loads(r["basis_versions_json"]),
                "max_cost_micros": int(r["max_cost_micros"]),
                "current_step": int(r["current_step"]),
                "step_max_costs_micros": (
                    json.loads(r["step_max_costs_json"]) if r["step_max_costs_json"] else None
                ),
                "step_history": json.loads(r["step_history_json"]),
                "step_materials": json.loads(r["step_materials_json"] or "{}"),
                "status": r["status"],
                "retry_with_feedback_used": int(r["retry_with_feedback_used"]),
                "split_used": int(r["split_used"]),
                "reissue_used": int(r["reissue_used"]),
                "split_parts": json.loads(r["split_parts_json"]) if r["split_parts_json"] else None,
                "failure_reason": r["failure_reason"],
                "completion_note": r["completion_note"],
            }
            for r in self.conn.execute(
                "SELECT * FROM work_orders ORDER BY order_id ASC"
            ).fetchall()
        ]
        send_attempts = [
            {
                "attempt_id": r["attempt_id"],
                "order_id": r["order_id"],
                "part_index": r["part_index"],
                "step_no": int(r["step_no"]),
                "attempt_reason": r["attempt_reason"],
                "sent_units": json.loads(r["sent_units_json"]),
                "connector_name": r["connector_name"],
                "model_name": r["model_name"],
                "reserved_max_cost_micros": int(r["reserved_max_cost_micros"]),
                "actual_cost_micros": r["actual_cost_micros"],
                "cost_estimated": int(r["cost_estimated"]),
                "accounting_state": r["accounting_state"],
                "outcome": r["outcome"],
                "is_superseded": int(r["is_superseded"]),
                "response_processed": int(r["response_processed"]),
                "raw_response": json.loads(r["raw_response_json"]) if r["raw_response_json"] else None,
            }
            for r in self.conn.execute(
                "SELECT * FROM send_attempts ORDER BY attempt_id ASC"
            ).fetchall()
        ]
        findings = [
            {
                "order_id": r["order_id"],
                "attempt_id": r["attempt_id"],
                "process_name": r["process_name"],
                "target_id": r["target_id"],
                "issue_text": r["issue_text"],
                "payload": json.loads(r["payload_json"]),
                "is_salvaged": int(r["is_salvaged"]),
                "adopted": int(r["adopted"]),
            }
            for r in self.conn.execute(
                "SELECT * FROM findings_records ORDER BY finding_id ASC"
            ).fetchall()
        ]
        salvaged = [
            {
                "order_id": r["order_id"],
                "attempt_id": r["attempt_id"],
                "raw_partial": json.loads(r["raw_partial_json"]),
            }
            for r in self.conn.execute(
                "SELECT * FROM salvaged_drafts ORDER BY draft_id ASC"
            ).fetchall()
        ]

        payload = {
            "meta": meta,
            "profile_text": self.read_book_profile(),
            "originals": originals,
            "artifact_versions": artifact_versions,
            "adopted_versions": adopted_versions,
            "work_orders": work_orders,
            "send_attempts": send_attempts,
            "findings_records": findings,
            "salvaged_drafts": salvaged,
            "recomputed_summary": self.recompute_summary(),
        }
        dumped = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        try:
            return dumped.encode("utf-8")
        except UnicodeEncodeError:
            # 历史 raw_response 曾收过含孤立代理项的坏件时，回退 ASCII 转义避免导出崩溃
            return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )

    @staticmethod
    def _append_event(
        conn: sqlite3.Connection,
        *,
        event_type: str,
        detail: dict[str, Any],
        order_id: str | None = None,
        attempt_id: str | None = None,
        created_at: float | None = None,
    ) -> None:
        detail_json = json.dumps(detail, ensure_ascii=False, sort_keys=True)
        try:
            detail_json.encode("utf-8")
        except UnicodeEncodeError:
            detail_json = json.dumps(detail, ensure_ascii=True, sort_keys=True)
        conn.execute(
            """
            INSERT INTO order_events (order_id, attempt_id, event_type, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                order_id,
                attempt_id,
                event_type,
                detail_json,
                created_at if created_at is not None else time.time(),
            ),
        )
