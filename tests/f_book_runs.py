"""命令层测试共用：装注入口、在本进程或子进程里敲命令、读收件记录、给整本书算摘要。不含用例。

run、Window 默认用现成的 FakeConnector，剧本照 d_book_scripts、e_book_scripts，预先排进收件记录那个文件。
从头走到尾的那几条用真的回件册：command 什么都不注入，catalog_seams 只改个别几件的样子。
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from tests import d_book_scripts as d_scripts
from tests import e_book_scripts as e_scripts
from tests.helpers import REPO_ROOT
from xinyiju import book_app
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorQueryResult, ConnectorRequest, ConnectorResponse, FakeConnector, FakeScriptStep
from xinyiju.fake_book import CatalogFakeConnector
from xinyiju.storage import BookStore

EXIT_KILLED = 99
REPLY_COST, MAX_COST = 10_000, 100_000  # 模拟 10 和 100：每件实收、每次最高
PDF = d_scripts.PDF
PDF_SHA256 = hashlib.sha256(PDF.read_bytes()).hexdigest()
WORKER = REPO_ROOT / "tests" / "test_integration" / "f_book_worker.py"


def fake_connector(name: str, *, catalog: Any, ledger_db_path: Path, slow_seconds: float = 0.0) -> FakeConnector:
    return FakeConnector(name, ledger_db_path=ledger_db_path)


def make_seams(*, fault_hook: Callable[[str], None] | None = None, wait_seconds: float = 10.0,
               accepted: frozenset[str] = frozenset({PDF_SHA256}), **more: Any) -> book_app.Seams:
    return book_app.Seams(
        fault_hook=fault_hook, catalog=SimpleNamespace(accepted_pdfs=accepted),
        foundation_config=FoundationConfig(uncertain_wait_seconds=wait_seconds, consecutive_failure_limit=10,
                                           not_accepted_retry_interval_seconds=0.1),
        connector_factory=more.pop("connector_factory", fake_connector), **more)


class ChangedCatalogConnector(CatalogFakeConnector):
    """照回件册取件，只把点名的几次发送改个样子。

    changed 按“单号#第几次发送”给要换的字段（交坏件、不回音、压住、收下就强关）。
    late 按同样的写法给一段正文：收下这一次以后，同一张单第 1 次的原件才到。
    """

    def __init__(self, name: str, *, changed: dict[str, dict[str, Any]], late: dict[str, str] | None = None,
                 kill_in_query: bool = False, **given: Any) -> None:
        super().__init__(name, **given)
        self.changed, self.late, self.kill_in_query = changed, late or {}, kill_in_query
        self._key = ""

    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        self._key = f"{request.order_id}#{self._send_no(request)}"
        response = super().send(request)
        if self._key in self.late:
            first = next(r["attempt_id"] for r in self.get_received_requests() if r["order_id"] == request.order_id)
            text = self.late[self._key]
            self.update_query_result(first, query_state="unknown", final_cost_micros=REPLY_COST)  # 查仍查不到，只等它送到
            self.enqueue_late_response(ConnectorResponse(
                attempt_id=first, status="ok", raw_text=text, actual_cost_micros=REPLY_COST))
        return response

    def _pop_next_step(self, order_id: str) -> FakeScriptStep | None:
        step = super()._pop_next_step(order_id)
        assert step is not None  # 缺件的在 send 里已经退回，到不了这里
        return dataclasses.replace(step, **self.changed.get(self._key, {}))

    def query(self, attempt_id: str, provider_request_id: str | None = None) -> ConnectorQueryResult:
        result = super().query(attempt_id, provider_request_id)
        if self.kill_in_query:
            os._exit(EXIT_KILLED)  # 查询已经记下，结果还没交回：恢复正在半途
        return result


def catalog_seams(*, fault_hook: Callable[[str], None] | None = None, wait_seconds: float | None = None,
                  **changes: Any) -> book_app.Seams:
    """用真的回件册和默认配置；changes 照 ChangedCatalogConnector。"""
    return book_app.Seams(
        fault_hook=fault_hook, connector_factory=functools.partial(ChangedCatalogConnector, **{"changed": {}, **changes}),
        foundation_config=None if wait_seconds is None else FoundationConfig(uncertain_wait_seconds=wait_seconds))


def whole_book_steps(**changed: dict[str, Any]) -> list[FakeScriptStep]:
    """从 PDF 到译文落定的 35 件；changed 按单号给这一件添字段（两步的单只添在第一步上）。"""
    out, left = [], dict(changed)
    for step in d_scripts.happy_steps(strong=False) + e_scripts.happy_steps():
        out.append(FakeScriptStep(**{**step.to_dict(), **left.pop(step.match_order_id, {})}))
    assert not left, f"没有这几张单：{sorted(left)}"
    return out


def put_scripts(ledger: Path, *steps: FakeScriptStep) -> Path:
    fake = FakeConnector("fake_main", ledger_db_path=ledger)
    fake.enqueue(*steps)
    fake.close()
    return ledger


def received(ledger: Path, connector: str = "fake_main") -> list[dict[str, Any]]:
    """分阶段办的书用的是 fake_front，查它要写明。"""
    fake = FakeConnector(connector, ledger_db_path=ledger)
    try:
        return fake.get_received_requests()
    finally:
        fake.close()


def queries(ledger: Path) -> list[str]:
    """查过哪几个发送号，照先后。"""
    conn = sqlite3.connect(ledger)
    try:
        return [r[0] for r in conn.execute("SELECT attempt_id FROM fake_query_log ORDER BY qseq")]
    finally:
        conn.close()


def run(*argv: Any, **seams: Any) -> tuple[int, str]:
    """在本进程里敲一条命令，交回退出码和说的话。"""
    return command(*argv, seams=make_seams(**seams))


def command(*argv: Any, seams: book_app.Seams | None = None) -> tuple[int, str]:
    """照读者那样敲；不给 seams 就什么都不注入。"""
    out = io.StringIO()
    code = book_app.main([str(a) for a in argv], seams=seams, out=out)
    return code, out.getvalue()


class Window:
    """另一个窗口：子进程里敲的一条命令。"""

    def __init__(self, *argv: Any, kill_at: str = "", wait_seconds: float = 10.0,
                 catalog: dict[str, Any] | None = None) -> None:
        """catalog 不为空就用真的回件册和默认配置，里面写 ChangedCatalogConnector 的参数。"""
        self.process = subprocess.Popen(
            [sys.executable, str(WORKER), "--kill-at", kill_at, "--wait-seconds", str(wait_seconds),
             "--catalog", "" if catalog is None else json.dumps(catalog, ensure_ascii=False), "--", *map(str, argv)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def wait_line(self, words: str) -> str:
        """读到有这几个字的一行为止。"""
        for line in self.process.stdout:
            if words in line:
                return line
        raise AssertionError(f"没等到“{words}”；{self.process.stderr.read()}")

    def finish(self, timeout: float = 90) -> tuple[int, str, str]:
        out, err = self.process.communicate(timeout=timeout)
        return self.process.returncode, out, err

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate()


def wait_for(path: Path, seconds: float = 60) -> None:
    until = time.time() + seconds
    while not path.exists():
        if time.time() > until:
            raise AssertionError(f"等不到 {path.name}")
        time.sleep(0.02)


def book_digest(folder: Path) -> dict[str, str]:
    """书库逐表的内容摘要，加书文件夹里别的文件的校验值（库文件和锁除外）。"""
    out = {}
    conn = sqlite3.connect(folder / "book.sqlite3")
    try:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
            rows = sorted(map(repr, conn.execute(f'SELECT * FROM "{table}"')))
            out[f"表 {table}"] = hashlib.sha256("\n".join(rows).encode("utf-8", "backslashreplace")).hexdigest()
    finally:
        conn.close()
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_file() and not name.startswith(("book.sqlite3", ".locks/")):
            out[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def rows(folder: Path, sql: str, *params: Any) -> list[tuple]:
    conn = sqlite3.connect(folder / "book.sqlite3")
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


# --- 逐笔核账、核进度 ---


def attempts(folder: Path) -> dict[str, tuple]:
    """书里每一次发送：发送号 → （单号，第几步，结局，账的状态，占多少或实收多少）。"""
    return {r[0]: r[1:] for r in rows(
        folder, "SELECT attempt_id, order_id, step_no, outcome, accounting_state, "
                "COALESCE(actual_cost_micros, reserved_max_cost_micros) FROM send_attempts ORDER BY sent_at")}


def committed(folder: Path) -> int:
    store = BookStore(folder)
    store.open()
    try:
        return int(store.recompute_summary()["committed_micros"])
    finally:
        store.close(do_checkpoint=False)


def peak(folder: Path) -> int:
    """每次过闸时已经占的加这次最高的，取最大。"""
    return max(json.loads(d)["committed_before_micros"] + json.loads(d)["reserved_max_cost_micros"] for (d,) in rows(
        folder, "SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved'"))


def assert_all_settled(case: unittest.TestCase, folder: Path, ledger: Path, count: int, connector: str = "fake_main") -> None:
    """正好 count 次发送，和假连接实收一次对一次；每笔都结清、各 10，总账就是它们的和。"""
    got = attempts(folder)
    case.assertEqual(list(got), [r["attempt_id"] for r in received(ledger, connector)])
    case.assertEqual(len(got), count)
    for attempt_id, (order_id, _, *money) in got.items():
        case.assertEqual(money, ["processed", "settled", REPLY_COST], (order_id, attempt_id))
    case.assertEqual({r["final_cost_micros"] for r in received(ledger, connector)}, {REPLY_COST})
    case.assertEqual(committed(folder), count * REPLY_COST)


def assert_progress(case: unittest.TestCase, folder: Path, ledger: Path, *says: str, out: int = 0) -> None:
    """连看两次进度：该说的都说了，次数、账和假连接收到的对得上；不派活、不发请求、不查询、不写库。"""
    def facts() -> tuple:
        return book_digest(folder), received(ledger), queries(ledger)

    before = facts()
    count = len(before[1])
    money = f"账上：{(count - out) * 10 + out * 100}（已结清 {(count - out) * 10}{f'，占着 {out * 100}' if out else ''}；"
    sent = f"收发：发出 {count} 次，" + (f"其中在途 {out} 件" if out else "都收清了")
    for _ in range(2):
        code, said = command("进度", folder, "--收件记录", ledger)
        case.assertEqual(code, 0, said)
        for words in (sent, money, *says):
            case.assertIn(words, said)
        case.assertEqual(facts(), before)


def spoken_args(line: str) -> list[str]:
    """照抄一行印出来的命令，读成 PowerShell 会交给程序的那几个参数（脚本名以后的）。"""
    words = re.findall(r'(?:"(?:`.|[^"`])*"|[^\s"])+', line)
    out = []
    for word in words[2:]:
        if word.startswith('"'):
            word = re.sub(r"`(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), word[1:-1])
            word = re.sub(r'(\\*)"', lambda m: m.group(1)[: len(m.group(1)) // 2] + '"', word)
            word = re.sub(r"(\\+)$", lambda m: m.group(1)[: len(m.group(1)) // 2], word)
        out.append(word)
    return out
