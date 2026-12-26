"""命令用的假模型取件：只从备好的回件册里取回件，没备的当场说缺什么，绝不自己造一份。

键是（工序，单号，轮次，第几步，这次实际单位号的集合，第几次发送）。第几次发送从收件记录现数，
收件记录放在书文件夹以外，所以强关、重开、搬家以后都接得上。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .connector import ConnectorQueryResult, ConnectorRequest, ConnectorResponse, FakeConnector, FakeScriptStep
from .registry import PROCESS_REGISTRY

MISSING_REPLY = "缺回件"
INDEX_NAME = "index.json"
REPLY_COST_MICROS = 10_000  # 每件实收，模拟 10

_BOUND_BOOK_SCHEMA = """
CREATE TABLE IF NOT EXISTS fake_bound_book (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    book_id TEXT NOT NULL
)
"""


class CatalogError(Exception):
    """回件册不对：缺文件、校验值不符、格式不对。"""


class LedgerMismatch(Exception):
    """收件记录和这本书对不上。"""


# --- 回件册 ---


@dataclass(frozen=True)
class CatalogItem:
    """一件备好的回件。translations 不为空的按段拼，来了哪几段只拼哪几段；其余的单位要一个不差。"""

    process_name: str
    order_id: str
    round_no: int
    step_no: int
    units: frozenset[str]
    sends: frozenset[int]
    text: str = ""
    translations: dict[str, str] | None = None
    query_state: str = "completed"

    def fits(self, unit_ids: list[str]) -> bool:
        asked = set(unit_ids)
        return (bool(asked) and len(asked) == len(unit_ids)
                and (asked <= self.units if self.translations is not None else asked == self.units))

    def reply(self, unit_ids: list[str]) -> str:
        if self.translations is None:
            return self.text
        return _dumps({"segments": [
            {"segment_id": u, "translation": self.translations[u], "new_names": []} for u in unit_ids
        ]})


@dataclass(frozen=True)
class Catalog:
    accepted_pdfs: frozenset[str]
    items: tuple[CatalogItem, ...]

    def find(self, process_name: str, order_id: str, round_no: int | None, step_no: int,
             unit_ids: list[str], send_no: int) -> CatalogItem | None:
        for item in self.items:
            if ((item.process_name, item.order_id, item.step_no) == (process_name, order_id, step_no)
                    and type(round_no) is int and item.round_no == round_no
                    and send_no in item.sends and item.fits(unit_ids)):
                return item
        return None


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _need(ok: bool, message: str) -> None:
    if not ok:
        raise CatalogError(message)


def _read_checked(base: Path, entry: Any, where: str) -> bytes:
    """按索引里的相对路径读一份材料，核校验值。文本材料的换行先归一，免得签出时换行变了就对不上。"""
    _need(isinstance(entry, dict) and isinstance(entry.get("路径"), str) and isinstance(entry.get("sha256"), str),
          f"回件册{where}要写明路径和 sha256")
    relative = entry["路径"]
    _need(bool(relative) and not Path(relative).is_absolute(), f"回件册{where}的路径必须是相对路径")
    try:
        data = (base / relative).read_bytes()
    except OSError as exc:
        raise CatalogError(f"回件册缺文件：{relative}") from exc
    if relative.endswith(".json"):
        data = data.replace(b"\r\n", b"\n")
    _need(hashlib.sha256(data).hexdigest() == entry["sha256"].lower(), f"回件册的文件校验值不符：{relative}")
    return data


def _pick(files: dict[str, Any], path: Any, where: str) -> Any:
    """按 [文件名, 键, 键…] 从材料里取一个值。"""
    _need(isinstance(path, list) and bool(path) and path[0] in files, f"{where}要取的材料没有登记：{path!r}")
    value = files[path[0]]
    for key in path[1:]:
        _need(isinstance(value, dict) and key in value, f"{where}要取的内容不在材料里：{path!r}")
        value = value[key]
    return value


def _fill(files: dict[str, Any], template: Any, where: str) -> Any:
    """样板里凡是 {"取": [...]} 的地方，换成材料里的那个值。"""
    if isinstance(template, dict):
        if set(template) == {"取"}:
            return _pick(files, template["取"], where)
        return {k: _fill(files, v, where) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(files, v, where) for v in template]
    return template


def _content(files: dict[str, Any], texts: dict[str, str], how: Any, units: list[str], where: str) -> dict[str, Any]:
    """照索引写明的拼法备好一件回件的内容。"""
    kind = how.get("拼法") if isinstance(how, dict) else None
    if kind == "原文件":
        _need(how.get("文件") in texts, f"{where}指的文件没有登记：{how.get('文件')!r}")
        return {"text": texts[how["文件"]]}
    if kind == "短原文":
        _need(isinstance(how.get("原文"), str), f"{where}没有写原文")
        return {"text": how["原文"]}
    if kind == "填空":
        _need("样板" in how, f"{where}没有写样板")
        return {"text": _dumps(_fill(files, how["样板"], where))}
    if kind == "换疑问号":
        data = json.loads(_dumps(_pick(files, [how.get("文件")], where)))
        found = data.get("decisions") if isinstance(data, dict) else None
        _need(isinstance(found, list) and len(found) == 1 and isinstance(found[0], dict),
              f"{where}要换疑问号的材料必须正好一条结论")
        found[0]["doubt_ids"] = list(units)
        return {"text": _dumps(data)}
    if kind == "按段":
        source = _pick(files, how.get("取"), where)
        _need(isinstance(source, dict) and all(isinstance(source.get(u), str) for u in units), f"{where}有的段没有译文")
        return {"translations": {u: source[u] for u in units}}
    raise CatalogError(f"{where}的拼法不认得：{kind!r}")


def _item(files: dict[str, Any], texts: dict[str, str], entry: Any, nth: int) -> CatalogItem:
    where = f"回件册第 {nth} 件"
    _need(isinstance(entry, dict), f"{where}不是一条记录")
    process, order_id, step, units, sends = (entry.get(k) for k in ("工序", "单号", "步", "单位", "可用次数"))
    _need(isinstance(process, str) and process in PROCESS_REGISTRY.list_names(), f"{where}的工序不认得：{process!r}")
    _need(isinstance(order_id, str) and bool(order_id), f"{where}没有单号")
    where += f"（{order_id}）"
    round_no = entry.get("轮次")
    _need(type(round_no) is int and round_no >= 1, f"{where}的轮次不对")
    _need(type(step) is int and step >= 1, f"{where}的步不对")
    _need(isinstance(units, list) and bool(units) and all(isinstance(u, str) and u for u in units)
          and len(set(units)) == len(units), f"{where}的单位不对")
    _need(isinstance(sends, list) and bool(sends) and all(type(n) is int and n >= 1 for n in sends),
          f"{where}的可用次数不对")
    _need(entry.get("查回") == "completed", f"{where}必须设成查得回（completed）")
    content = _content(files, texts, entry.get("内容"), units, where)
    # “__AUTO_GOOD__”在假连接里是“自己造一份”的暗号，回件册里不许有
    _need(content.get("text", "有") not in ("", "__AUTO_GOOD__"), f"{where}的内容是空的")
    return CatalogItem(process, order_id, round_no, step, frozenset(units), frozenset(sends), **content)


def load_catalog(catalog_dir: Path) -> Catalog:
    """读索引，核每个被引用的文件都在、校验值都对，把每件回件拼好。全部材料一次读进来，办书途中不再读盘。"""
    base = Path(catalog_dir)
    try:
        index = json.loads((base / INDEX_NAME).read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"回件册缺索引：{INDEX_NAME}") from exc
    except ValueError as exc:
        raise CatalogError(f"回件册的索引读不懂：{INDEX_NAME}") from exc
    _need(isinstance(index, dict) and isinstance(index.get("文件"), dict)
          and all(isinstance(index.get(k), list) and index[k] for k in ("认可的PDF", "回件")),
          "回件册的索引要有“认可的PDF”“文件”“回件”三项")

    pdfs = set()
    for entry in index["认可的PDF"]:
        pdfs.add(hashlib.sha256(_read_checked(base, entry, "认可的PDF")).hexdigest())
    texts: dict[str, str] = {}
    files: dict[str, Any] = {}
    for name, entry in index["文件"].items():
        data = _read_checked(base, entry, f"文件“{name}”")
        try:
            texts[name] = data.decode("utf-8")
            files[name] = json.loads(texts[name])
        except ValueError as exc:
            raise CatalogError(f"回件册的文件读不懂：{entry['路径']}") from exc

    items = tuple(_item(files, texts, entry, nth) for nth, entry in enumerate(index["回件"], start=1))
    taken: set[tuple[str, int, str, int]] = set()
    for item in items:
        keys = {(item.order_id, item.step_no, u, n) for u in item.units for n in item.sends}
        _need(not keys & taken, f"回件册里 {item.order_id} 第 {item.step_no} 步备重了")
        taken |= keys
    return Catalog(accepted_pdfs=frozenset(pdfs), items=items)


# --- 收件记录和取件 ---


def default_ledger_path(book_id: str) -> Path:
    """书文件夹以外的固定位置，按书号；书搬了家也找得到同一份。"""
    if not book_id or any(c in book_id for c in '/\\:*?"<>|') or book_id.strip(". ") != book_id:
        raise ValueError(f"书号不能当文件名用：{book_id!r}")
    return Path.home() / "新译局假模型收件" / f"{book_id}.sqlite3"


def _check_ledger_file(path: Path) -> None:
    """已有的文件必须真是假模型的收件记录。指错了（例如指到某本书的书库）就拒绝，不往里建表。"""
    if not path.exists() or path.stat().st_size == 0:
        return
    conn = None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=15.0)
        tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as exc:
        raise LedgerMismatch("收件记录打不开：不是收件记录，或者正被别的程序占着") from exc
    finally:
        if conn is not None:
            conn.close()
    if tables and "fake_received_requests" not in tables:
        raise LedgerMismatch("指的这个文件不是假模型的收件记录")


def _check_match(conn: Any, name: str, store: Any) -> bool:
    """收件记录和这本书对不对得上，有一条不过就抛。交回记没记过书号。"""
    book_id = store.get_book_meta()["book_id"]
    attempts = {
        r["attempt_id"]: bool(r["raw_response_json"])
        for r in store.conn.execute(
            "SELECT attempt_id, raw_response_json FROM send_attempts WHERE connector_name = ?", (name,)
        )
    }
    row = conn.execute("SELECT book_id FROM fake_bound_book WHERE id = 1").fetchone()
    received = {
        r[0] for r in conn.execute("SELECT attempt_id FROM fake_received_requests WHERE connector_name = ?", (name,))
    }
    if row is not None and row[0] != book_id:
        raise LedgerMismatch("这份收件记录是另一本书的，不能共用")
    if not received <= attempts.keys():
        raise LedgerMismatch("收件记录里有这本书没发过的请求，可能这本书的另一份拷贝用过它")
    if any(has_reply and a not in received for a, has_reply in attempts.items()):
        raise LedgerMismatch("书里有的回件在收件记录里找不到，可能拿错了收件记录，或者把它弄丢了")
    if row is None and attempts and not received:
        # 新建的空记录会把“没记”说成“没收”，在外的那几件就会重发
        raise LedgerMismatch("这本书已经发过请求，收件记录却是新的，可能拿错了收件记录，或者把它弄丢了")
    return row is not None


def check_bound_ledger(store: Any, path: Path) -> None:
    """读者指出来的收件记录：只读打开核一遍，要记着正是这本书的书号。"""
    if not path.is_file() or path.stat().st_size == 0:
        raise LedgerMismatch("这不是一份收件记录")
    _check_ledger_file(path)
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15.0)
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'fake_bound_book'").fetchone() is None \
                or not _check_match(conn, store.get_book_meta()["selected_connector_name"], store):
            raise LedgerMismatch("这份收件记录没有记着是哪一本书的")
    finally:
        conn.close()


class CatalogFakeConnector(FakeConnector):
    """照回件册取件的假连接。收件账、查询账、压件都用父类现成的。

    slow_seconds 大于 0 时，每件先记下实收，再等这么久才交回。
    """

    def __init__(self, name: str, *, catalog: Catalog, ledger_db_path: Path, slow_seconds: float = 0.0) -> None:
        if not math.isfinite(slow_seconds) or slow_seconds < 0:
            raise ValueError("慢回的秒数必须是不小于 0 的数")
        self.catalog = catalog
        self.slow_seconds = float(slow_seconds)
        self._picked: FakeScriptStep | None = None
        _check_ledger_file(Path(ledger_db_path))
        super().__init__(name, ledger_db_path=ledger_db_path, default_cost_micros=REPLY_COST_MICROS)
        self._conn.execute(_BOUND_BOOK_SCHEMA)

    def twin(self, store: Any) -> "CatalogFakeConnector":
        """书号先前核过了，这里不再核：别的线正在收发，两本账此刻本来就差着几件。"""
        return type(self)(self._name, catalog=self.catalog, ledger_db_path=self._ledger_db_path, slow_seconds=self.slow_seconds)

    # --- 认书 ---

    def bind_book(self, store: Any, *, record: bool = True) -> None:
        """第一次用记下书号；以后核三条，有一条不过就抛 LedgerMismatch，什么都不写。

        record 为假时只核不记：书还没改名到位，这时记了又被强关，收件记录就认了一本不存在的书。
        """
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            if not _check_match(self._conn, self._name, store) and record:
                self._conn.execute("INSERT INTO fake_bound_book (id, book_id) VALUES (1, ?)", (store.get_book_meta()["book_id"],))
            self._conn.execute("COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise

    # --- 取件 ---

    def _send_no(self, request: ConnectorRequest) -> int:
        """这是同一张单同一步的第几次发送：收件记录里已受理的条数加 1。"""
        (count,) = self._conn.execute(
            """
            SELECT COUNT(*) FROM fake_received_requests
            WHERE connector_name = ? AND order_id = ? AND accepted = 1
              AND json_extract(request_payload_json, '$.step_no') = ?
            """,
            (self._name, request.order_id, request.step_no),
        ).fetchone()
        return int(count) + 1

    def _find(self, request: ConnectorRequest, unit_ids: list[str], send_no: int) -> CatalogItem | str:
        """备好的那一件；没有就交回缺什么。"""
        return self.catalog.find(request.process_name, request.order_id, request.round_no,
                                 request.step_no, unit_ids, send_no) or "、".join(unit_ids)

    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        unit_ids = [u.unit_id for u in request.units]
        send_no = self._send_no(request)
        item = self._find(request, unit_ids, send_no)
        if isinstance(item, str):
            return ConnectorResponse(
                attempt_id=request.attempt_id,
                status="connector_unavailable",
                error_code=f"{MISSING_REPLY}：{request.process_name} 单 {request.order_id} "
                           f"第{request.round_no}轮 第{request.step_no}步 第{send_no}次 {item}",
            )
        self._picked = FakeScriptStep(
            raw_text=item.reply(unit_ids), actual_cost_micros=REPLY_COST_MICROS, query_state=item.query_state,
            label=f"回件册：{item.order_id} 第{item.step_no}步",
        )
        try:
            response = super().send(request)
            if self.slow_seconds and response.status == "ok":
                time.sleep(self.slow_seconds)
            return response
        finally:
            self._picked = None

    def _pop_next_step(self, order_id: str) -> FakeScriptStep | None:
        """只交回 send 刚选好的那一件，不看剧本队列。"""
        return self._picked

    def enqueue(self, *steps: FakeScriptStep) -> None:
        raise RuntimeError("命令用的假模型只从回件册取件，不收剧本")

    def _build_default_good_text(self, request: ConnectorRequest) -> str:
        raise RuntimeError("命令用的假模型不许自己造回件")

    def query(self, attempt_id: str, provider_request_id: str | None = None) -> ConnectorQueryResult:
        """收件记录是全的：没记过的发送号就是没受理。"""
        result = super().query(attempt_id, provider_request_id)
        if result.state == "unknown" and self._conn.execute(
            "SELECT 1 FROM fake_received_requests WHERE connector_name = ? AND attempt_id = ?", (self._name, attempt_id)
        ).fetchone() is None:
            return ConnectorQueryResult(attempt_id=attempt_id, state="not_accepted")
        return result
