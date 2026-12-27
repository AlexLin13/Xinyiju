"""命令用的假模型取件：键、缺件、慢回、查回、收件记录、回件册。

强关的两条起真子进程：本文件用 -m 运行就是那个子进程。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import d_book_scripts as d_scripts
from tests import e_book_scripts as e_scripts
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, ConnectorRequest, FakeScriptStep
from xinyiju.dispatch import BookDispatcher
from xinyiju.fake_book import (
    MISSING_REPLY,
    CatalogError,
    CatalogFakeConnector,
    LedgerMismatch,
    default_ledger_path,
    load_catalog,
)
from xinyiju.registry import ProcessRegistry, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

CATALOG_DIR = REPO_ROOT / "tests" / "fixtures" / "work_order_f"
FIRST_BATCH = e_scripts.BATCHES["U0001"]
EXIT_KILLED = 99
PATIENCE = 30.0  # 等子进程、等线程的上限；正常一到就走


def wait_until(ready, what: str) -> None:
    deadline = time.monotonic() + PATIENCE
    while not ready():
        if time.monotonic() > deadline:
            raise AssertionError(f"等不到：{what}")
        time.sleep(0.01)


def request(attempt: str, order: str = "tl_U0001", units=FIRST_BATCH, process: str = "translate", step: int = 1):
    return ConnectorRequest(
        attempt_id=attempt, order_id=order, connector_name="fake_main", model_name="fake-m1", process_name=process,
        attempt_reason="initial", units=[WorkUnit(u) for u in units], format_instructions="", step_no=step,
        round_no={("proofread", 1): 1, ("proofread", 2): 5}.get((process, step), {"translate": 11, "copyedit": 12, "translation_review": 13}.get(process)),
    )


def segments_of(raw: str) -> list[str]:
    return [s["segment_id"] for s in json.loads(raw)["segments"]]


def open_dispatcher(store: BookStore, fake: CatalogFakeConnector) -> BookDispatcher:
    return BookDispatcher(store, ConnectorRegistry({"fake_main": fake}),
                          config=FoundationConfig(not_accepted_retry_interval_seconds=0.0))


class FakeBookCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_catalog(CATALOG_DIR)

    def setUp(self) -> None:
        self.tmp = make_temp_dir("fbook_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.ledger = self.tmp / "收件 记录" / "b.sqlite3"

    def connect(self, ledger: Path | None = None, **kwargs) -> CatalogFakeConnector:
        fake = CatalogFakeConnector(
            "fake_main", **{"catalog": self.catalog, "ledger_db_path": ledger or self.ledger, **kwargs})
        self.addCleanup(fake.close)
        return fake

    def create_book(self, name: str = "book", book_id: str = "b") -> BookStore:
        store = BookStore.create_book(
            self.tmp / name, book_id=book_id, title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        self.addCleanup(store.close)
        return store

    def dispatcher(self, store: BookStore, fake: CatalogFakeConnector) -> BookDispatcher:
        disp = open_dispatcher(store, fake)
        self.addCleanup(disp.close)
        return disp

    def translate_order(self, disp: BookDispatcher, order: str = "tl_U0001", units=FIRST_BATCH) -> None:
        disp.create_work_order(
            order_id=order, round_no=11, process_name="translate",
            units=[WorkUnit(u, payload={"source_text": "原文"}) for u in units],
            max_cost_micros=100_000, step_materials={"step1": {"prev_context": [], "next_context": []}},
        )

    def attempts(self, store: BookStore) -> list[dict]:
        return [dict(r) for r in store.conn.execute("SELECT * FROM send_attempts ORDER BY sent_at, rowid")]

    def assert_missing(self, response, *words: str) -> None:
        self.assertEqual(response.status, "connector_unavailable")
        self.assertTrue(response.error_code.startswith(MISSING_REPLY), response.error_code)
        for word in words:
            self.assertIn(word, response.error_code)


class TestCatalogContent(FakeBookCase):
    def test_every_reply_equals_the_existing_test_scripts(self) -> None:
        """35 件逐件比：内容和现有测试的排法一样，单位号照预期，不多一件不少一件。"""
        expected: dict[tuple[str, int], str] = {}
        seen: Counter[str] = Counter()
        for s in d_scripts.happy_steps(strong=False) + e_scripts.happy_steps():
            seen[s.match_order_id] += 1
            expected[(s.match_order_id, seen[s.match_order_id])] = s.raw_text
        self.assertEqual(len(expected), 35)
        self.assertEqual({(i.order_id, i.step_no) for i in self.catalog.items}, set(expected))
        self.assertEqual(len(self.catalog.items), 35)

        e_orders = {o["order"]: o for o in e_scripts.EXPECTED["orders"]}
        d_process = {"seam": "seam_observe", "tr": "transcribe", "pf": "proofread",
                     "rv1a": "reading_review", "rv2a": "reading_review"}
        for item in self.catalog.items:
            with self.subTest(order=item.order_id, step=item.step_no):
                raw = expected[(item.order_id, item.step_no)]
                if item.order_id in e_orders:
                    order = e_orders[item.order_id]
                    process, units = e_scripts.PROCESS_NAMES[order["process"]], order["units"]
                else:
                    prefix, _, target = item.order_id.partition("_")
                    process, units = d_process[prefix], [target]
                    if process == "reading_review":  # 复看的单位是疑问号，回件里答了哪几个就是哪几个
                        units = [q for one in json.loads(raw)["decisions"] for q in one["doubt_ids"]]
                self.assertEqual((item.process_name, item.units), (process, frozenset(units)))
                self.assertEqual(item.reply(units), raw)
                self.assertEqual((item.sends, item.query_state), ({1, 2}, "completed"))

    def test_only_the_five_page_pdf_is_accepted(self) -> None:
        self.assertEqual(self.catalog.accepted_pdfs, {hashlib.sha256(d_scripts.PDF.read_bytes()).hexdigest()})


class TestCatalogChecks(unittest.TestCase):
    """回件册有一处不对，读的时候就报；开办先读它再建书，所以不会留下半本。"""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("fcat_")
        self.addCleanup(rmtree_safe, self.tmp)
        (self.tmp / "材料").mkdir()
        self.index = {"认可的PDF": [self.material("书.pdf", b"%PDF")],
                      "文件": {"照录": self.material("a.json", b'{\n"blocks":[]}')},
                      "回件": [{"工序": "transcribe", "单号": "tr_p1", "轮次": 2, "步": 1, "单位": ["p1"], "可用次数": [1, 2],
                              "查回": "completed", "内容": {"拼法": "原文件", "文件": "照录"}}]}

    def material(self, name: str, data: bytes) -> dict[str, str]:
        (self.tmp / "材料" / name).write_bytes(data)
        return {"路径": f"../材料/{name}", "sha256": hashlib.sha256(data).hexdigest()}

    def load(self):
        base = self.tmp / "册"
        base.mkdir(exist_ok=True)
        (base / "index.json").write_text(json.dumps(self.index, ensure_ascii=False), encoding="utf-8")
        return load_catalog(base)

    def test_missing_or_changed_files_are_reported_by_name(self) -> None:
        self.assertEqual(self.load().items[0].reply(["p1"]), '{\n"blocks":[]}')
        for name in ("a.json", "书.pdf"):
            path = self.tmp / "材料" / name
            good = path.read_bytes()
            with self.subTest(name=name):
                path.write_bytes(good + b" ")
                with self.assertRaisesRegex(CatalogError, f"校验值不符.*{name}"):
                    self.load()
                path.unlink()
                with self.assertRaisesRegex(CatalogError, f"缺文件.*{name}"):
                    self.load()
            path.write_bytes(good)
        with self.assertRaisesRegex(CatalogError, "缺索引"):
            load_catalog(self.tmp / "没有这个夹")

    def test_line_endings_changed_by_checkout_do_not_matter(self) -> None:
        (self.tmp / "材料" / "a.json").write_bytes(b'{\r\n"blocks":[]}')
        self.assertEqual(self.load().items[0].reply(["p1"]), '{\n"blocks":[]}')

    def test_bad_entries_are_rejected(self) -> None:
        for change, message in (
            ({"工序": "没有这道"}, "工序不认得"), ({"步": 0}, "步不对"), ({"单位": []}, "单位不对"),
            ({"可用次数": []}, "可用次数不对"), ({"查回": "unknown"}, "查得回"),
            ({"内容": {"拼法": "随便"}}, "拼法不认得"), ({"内容": {"拼法": "原文件", "文件": "没登记"}}, "没有登记"),
            ({"内容": {"拼法": "短原文", "原文": "__AUTO_GOOD__"}}, "内容是空的"),
            ({"内容": {"拼法": "填空", "样板": {"取": ["照录", "没有"]}}}, "不在材料里"),
        ):
            with self.subTest(change=change):
                entry = self.index["回件"][0]
                self.index["回件"][0] = {**entry, **change}
                with self.assertRaisesRegex(CatalogError, message):
                    self.load()
                self.index["回件"][0] = entry
        self.index["回件"] *= 2
        with self.assertRaisesRegex(CatalogError, "备重了"):
            self.load()
        (self.tmp / "册" / "index.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(CatalogError, "读不懂"):
            load_catalog(self.tmp / "册")


class TestPicking(FakeBookCase):
    def test_every_part_of_the_key_must_match(self) -> None:
        fake = self.connect()
        for name, bad in {
            "工序": request("a", process="copyedit"),
            "单号": request("a", order="tl_U0002"),
            "轮次": dataclasses.replace(request("a"), round_no=90),
            "缺轮次": dataclasses.replace(request("a"), round_no=None),
            "重复单位": request("a", units=["U0001", "U0001"]),
            "步": request("a", step=2),
            "多一个单位": request("a", units=[*FIRST_BATCH, "U0007"]),
            "没有单位": request("a", units=[]),
            "校对少一个单位": request("a", order="ce_U0001", process="copyedit", units=FIRST_BATCH[:-1]),
            "疑问号不同": request("a", order="tv1_U0019", process="translation_review", units=["Q9"]),
        }.items():
            with self.subTest(name):
                self.assert_missing(fake.send(bad), bad.order_id, bad.process_name, f"第{bad.step_no}步", "第1次")
        self.assertEqual(fake.count_received_requests(), 0)

    def test_steps_of_one_order_are_picked_and_counted_apart(self) -> None:
        fake = self.connect()
        first = fake.send(request("a1", "pf_p1", ["p1"], "proofread", 1))
        second = fake.send(request("a2", "pf_p1", ["p1"], "proofread", 2))
        self.assertEqual(json.loads(first.raw_text)["status"], "已看完")
        self.assertIn("doubts", json.loads(second.raw_text))
        self.assertEqual(fake.send(request("a3", "pf_p1", ["p1"], "proofread", 2)).status, "ok")
        self.assert_missing(fake.send(request("a4", "pf_p1", ["p1"], "proofread", 2)), "第2步", "第3次")

    def test_translation_carries_only_the_segments_asked_for(self) -> None:
        fake = self.connect()
        self.assertEqual(segments_of(fake.send(request("a1")).raw_text), FIRST_BATCH)
        only = json.loads(fake.send(request("a2", units=["U0006"])).raw_text)["segments"]
        self.assertEqual(only, [{"segment_id": "U0006", "translation": e_scripts.INITIAL["U0006"], "new_names": []}])

    def test_second_send_is_ready_and_third_is_missing(self) -> None:
        fake = self.connect()
        first, second = fake.send(request("a1")), fake.send(request("a2"))
        self.assertEqual((second.status, second.raw_text), ("ok", first.raw_text))
        self.assertEqual((first.actual_cost_micros, second.actual_cost_micros), (10_000, 10_000))
        self.assert_missing(fake.send(request("a3")), "tl_U0001", "第3次", "U0006")
        self.assertEqual(fake.count_received_requests(), 2)

    def test_it_never_makes_up_a_reply(self) -> None:
        fake = self.connect()
        with mock.patch.object(ProcessRegistry, "build_default_good_response", side_effect=AssertionError("造了一份")):
            self.assertEqual(fake.send(request("a1")).status, "ok")
            self.assert_missing(fake.send(request("a2", order="没备")))
        with self.assertRaises(RuntimeError):
            fake._build_default_good_text(request("a3"))
        with self.assertRaises(RuntimeError):
            fake.enqueue(FakeScriptStep())

    def test_query_uses_the_original_number_and_is_not_a_send(self) -> None:
        fake = self.connect()
        sent = fake.send(request("a1"))
        found = fake.query("a1", sent.provider_request_id)
        self.assertEqual((found.state, found.response.raw_text, found.response.actual_cost_micros),
                         ("completed", sent.raw_text, 10_000))
        self.assertEqual(fake.query("没发过").state, "not_accepted")
        self.assertEqual((fake.count_received_requests(), fake.count_queries()), (1, 2))

    def test_slow_reply_really_waits_after_booking_the_request(self) -> None:
        """等回件期间实收已经登记。仅在测试内以事件控制等待。"""
        done: list = []
        release = threading.Event()

        def send() -> None:
            slow = CatalogFakeConnector("fake_main", catalog=self.catalog, ledger_db_path=self.ledger, slow_seconds=PATIENCE)
            try:
                with mock.patch("xinyiju.fake_book.time", SimpleNamespace(sleep=release.wait)):
                    done.append(slow.send(request("a1")))
            finally:
                slow.close()

        watcher = self.connect()
        thread = threading.Thread(target=send)
        thread.start()
        try:
            wait_until(watcher.count_received_requests, "请求记下")
            thread.join(0.2)
            self.assertTrue(thread.is_alive())
            self.assertEqual(done, [])
        finally:
            release.set()
            thread.join(PATIENCE)
        self.assertEqual([r.status for r in done], ["ok"])

    def test_slow_reply_ends_by_itself(self) -> None:
        fake = self.connect(slow_seconds=0.05)
        Path(f"{self.ledger}.放行").touch()
        began = time.monotonic()
        self.assertEqual(fake.send(request("a1")).status, "ok")
        self.assertGreaterEqual(time.monotonic() - began, 0.04)
        for bad in (-1.0, float("nan"), float("inf")):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.connect(slow_seconds=bad)


class TestLedger(FakeBookCase):
    def test_default_path_goes_by_book_number(self) -> None:
        path = default_ledger_path("b-1")
        self.assertEqual(path, default_ledger_path("b-1"))
        self.assertNotEqual(path, default_ledger_path("b-2"))
        self.assertTrue(path.is_relative_to(Path.home()))
        for bad in ("", "..", "a/b", "a\\b", "c:x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                default_ledger_path(bad)

    def test_a_ledger_belongs_to_one_book(self) -> None:
        fake = self.connect()
        one = self.create_book()
        fake.bind_book(one)
        fake.bind_book(one)
        with self.assertRaisesRegex(LedgerMismatch, "另一本书"):
            self.connect().bind_book(self.create_book("另一本", "c"))

    def test_requests_the_book_never_sent_are_refused(self) -> None:
        """拷出两份各办各的：另一份发过的，这一份没有。"""
        store, fake = self.create_book(), self.connect()
        fake.bind_book(store)
        fake.send(request("别处发的"))
        with self.assertRaisesRegex(LedgerMismatch, "没发过的请求"):
            fake.bind_book(store)

    def test_a_lost_ledger_is_refused_and_not_replaced(self) -> None:
        store, fake = self.create_book(), self.connect()
        fake.bind_book(store)
        disp = self.dispatcher(store, fake)
        self.translate_order(disp)
        BookRunner(disp).run_until_idle()
        fake.bind_book(store)
        blank = self.connect(self.tmp / "新的.sqlite3")
        for _ in range(2):  # 第一次拒绝时什么都没记，第二次照样拒绝
            with self.assertRaisesRegex(LedgerMismatch, "回件在收件记录里找不到"):
                blank.bind_book(store)

    def test_a_new_ledger_is_refused_when_a_request_is_still_out(self) -> None:
        """只有一件在外、还没有回件：空记录会把它答成没受理，也要拒绝。"""
        store, fake = self.create_book(), self.connect()
        fake.bind_book(store)
        disp = self.dispatcher(store, fake)
        self.translate_order(disp)
        self.assertIsNotNone(disp.claim_next_attempt())
        fake.bind_book(store)
        with self.assertRaisesRegex(LedgerMismatch, "收件记录却是新的"):
            self.connect(self.tmp / "新的.sqlite3").bind_book(store)

    def test_a_file_that_is_not_a_ledger_is_refused(self) -> None:
        junk = self.tmp / "不是.sqlite3"
        junk.write_bytes(b"not a database, just text" * 50)
        with self.assertRaisesRegex(LedgerMismatch, "打不开"):
            self.connect(junk)
        store = self.create_book()
        store.close()
        database = next((self.tmp / "book").glob("*.sqlite3"))
        before = database.read_bytes()
        with self.assertRaisesRegex(LedgerMismatch, "不是假模型的收件记录"):
            self.connect(database)
        self.assertEqual(database.read_bytes(), before)

    def test_counting_goes_on_after_the_book_moves(self) -> None:
        store, fake = self.create_book(), self.connect()
        fake.bind_book(store)
        fake.close()
        store.close()
        shutil.move(self.tmp / "book", self.tmp / "搬到 这里")
        moved = BookStore.open_book(self.tmp / "搬到 这里")
        self.addCleanup(moved.close)
        self.assertEqual(default_ledger_path(moved.get_book_meta()["book_id"]), default_ledger_path("b"))
        disp = self.dispatcher(moved, again := self.connect())
        again.bind_book(moved)
        self.translate_order(disp)
        BookRunner(disp).run_until_idle()
        self.assertEqual(disp.get_work_order("tl_U0001")["status"], "completed")
        again.send(request("第二次"))
        self.assert_missing(self.connect().send(request("第三次")), "第3次")


class TestThroughDispatcher(FakeBookCase):
    def book(self, catalog=None, **kwargs):
        store = self.create_book()
        fake = self.connect(**({"catalog": catalog} if catalog else {}), **kwargs)
        fake.bind_book(store)
        return store, fake, self.dispatcher(store, fake)

    def test_only_the_missing_segment_is_fetched_again(self) -> None:
        """第一次少交 U0006，真派工只补 U0006，回件册也只交 U0006。"""
        items = []
        for item in self.catalog.items:
            if item.order_id == "tl_U0001":
                short = json.loads(item.reply(FIRST_BATCH[:-1]))
                items.append(dataclasses.replace(item, sends=frozenset({1}), translations=None,
                                                 text=json.dumps(short, ensure_ascii=False)))
                item = dataclasses.replace(item, sends=frozenset({2}))
            items.append(item)
        store, fake, disp = self.book(dataclasses.replace(self.catalog, items=tuple(items)))
        self.translate_order(disp)
        BookRunner(disp).run_until_idle()
        self.assertEqual(disp.get_work_order("tl_U0001")["status"], "completed")
        first, second = fake.get_received_requests()
        self.assertEqual([u["unit_id"] for u in first["sent_units"]], FIRST_BATCH)
        self.assertEqual([u["unit_id"] for u in second["sent_units"]], ["U0006"])
        self.assertEqual(segments_of(second["raw_text"]), ["U0006"])
        for sid in FIRST_BATCH:
            self.assertEqual(store.get_adopted_artifact(sid, artifact_kind="translation").content["translation"],
                             e_scripts.INITIAL[sid])
        self.assertEqual(sum(a["actual_cost_micros"] for a in self.attempts(store)), 20_000)

    def test_missing_reply_stops_the_book_before_it_is_received(self) -> None:
        store, fake, disp = self.book()
        self.translate_order(disp, "tl_U0099", ["U0099"])
        BookRunner(disp).run_until_idle()
        meta = store.get_book_meta()
        self.assertEqual(meta["run_state"], "stopped")
        self.assertIn(f"{MISSING_REPLY}：translate 单 tl_U0099 第11轮 第1步 第1次 U0099", meta["stop_reason"])
        (attempt,) = self.attempts(store)
        self.assertEqual((attempt["actual_cost_micros"], attempt["accounting_state"]), (0, "released"))
        self.assertEqual(disp.get_work_order("tl_U0099")["status"], "pending")
        self.assertEqual(fake.count_received_requests(), 0)
        fake.bind_book(store)  # 缺件不进收件记录，也不妨碍以后接着办

    # --- 强关 ---

    def kill_while(self, when: str) -> tuple[BookStore, CatalogFakeConnector, BookDispatcher]:
        """子进程办到指定处被强关，本进程重开同一本书、同一份收件记录。"""
        store, fake, disp = self.book()
        self.translate_order(disp)
        disp.close()
        store.close()
        child = subprocess.Popen(
            [sys.executable, "-m", "tests.test_connector.test_fake_book", when, str(self.tmp / "book"), str(self.ledger)],
            cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")},
        )
        try:
            if when == "慢回":
                wait_until(lambda: fake.count_received_requests() or child.poll() is not None, "子进程发出")
                self.assertIsNone(child.poll())
                child.kill()
                child.wait(PATIENCE)
            else:
                self.assertEqual(child.wait(PATIENCE), EXIT_KILLED)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(PATIENCE)
        store = BookStore.open_book(self.tmp / "book")
        self.addCleanup(store.close)
        self.assertEqual([a["outcome"] for a in self.attempts(store)], ["in_flight"])
        again = self.connect()
        again.bind_book(store)
        return store, again, self.dispatcher(store, again)

    def test_killed_during_a_slow_reply_is_recovered_by_query(self) -> None:
        store, fake, disp = self.kill_while("慢回")
        BookRunner(disp).run_until_idle()
        self.assertEqual(disp.get_work_order("tl_U0001")["status"], "completed")
        self.assertEqual((fake.count_received_requests(), fake.count_queries()), (1, 1))
        (attempt,) = self.attempts(store)
        self.assertEqual((attempt["actual_cost_micros"], attempt["accounting_state"]), (10_000, "settled"))
        # 跨进程接着数：子进程那次算第 1 次
        self.assertEqual(fake.send(request("第二次")).status, "ok")
        self.assert_missing(fake.send(request("第三次")), "第3次")

    def test_killed_before_delivery_is_answered_not_accepted(self) -> None:
        store, fake, disp = self.kill_while("没送到")
        self.assertEqual(fake.count_received_requests(), 0)
        BookRunner(disp).run_until_idle()
        self.assertEqual(disp.get_work_order("tl_U0001")["status"], "completed")
        self.assertEqual((fake.count_received_requests(), fake.count_queries()), (1, 1))
        lost, sent = self.attempts(store)
        self.assertEqual((lost["actual_cost_micros"], lost["accounting_state"]), (0, "released"))
        self.assertEqual(sent["actual_cost_micros"], 10_000)


def child_main(when: str, book_dir: str, ledger: str) -> None:
    """派一张已经开好的单；“没送到”在交给假连接以前退出，“慢回”等着被强关。"""
    store = BookStore.open_book(book_dir)
    fake = CatalogFakeConnector("fake_main", catalog=load_catalog(CATALOG_DIR), ledger_db_path=Path(ledger),
                                slow_seconds=2 * PATIENCE)
    if when == "没送到":
        fake.send = lambda _: os._exit(EXIT_KILLED)
    BookRunner(open_dispatcher(store, fake)).run_until_idle()


if __name__ == "__main__":
    child_main(*sys.argv[1:])
