"""不转换开发期测试书。检查入口、临时文件和原账均不变。"""
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing

from tests.old_r1_books import OldBooks, TOLD, files
from xinyiju import book_app, bookshelf, storage


class TestCurrentBooks(OldBooks):
    def test_refuse_every_old_sample_without_writing(self):
        for kind, expected in TOLD.items():
            folder = self.old(kind)
            with self.subTest(kind=kind):
                self.assertEqual(files(folder), expected["文件"])
                self.reject(folder)
        self.assertFalse((self.shelf / "旧版封存").exists())

    def test_refuse_previous_and_future_even_if_shape_looks_right(self):
        for version in [3, 6]:
            path = self.root / f"版本{version}"
            storage.BookStore.create_book(path, book_id="b", title="测试", selected_connector_name="fake_main",
                                          selected_model="fake-m1", budget_limit_micros=1).close()
            with closing(sqlite3.connect(path / "book.sqlite3")) as conn:
                conn.execute(f"PRAGMA user_version={version}")
            self.reject(path)

    def reject(self, path):
        before = files(path)
        with self.assertRaises(storage.UnsupportedSchemaError):
            storage.BookStore.open_book(path)
        self.assertIn("不支持", bookshelf._look_at(path)["problem"])
        for action in (book_app.reading, book_app._writing, book_app._for_making):
            with self.assertRaisesRegex(book_app.Halt, "不支持"):
                with action(path):
                    self.fail("旧书不应被打开")
        self.assertEqual(files(path), before)


class TestWhatTheOldSamplesHold(OldBooks):
    """样本自己站得住：结构、单位、金额、未决和完结都直接从库里读，不经过现行程序。"""

    def test_ledgers_match_the_readings(self):
        self.assertEqual(set(TOLD), {"人民币", "令牌", "半办", "在途", "完整"})
        for kind, told in TOLD.items():
            with self.subTest(kind=kind):
                folder = self.old(kind)
                conn = self.peek(folder / "book.sqlite3")
                self.assertEqual((conn.execute("PRAGMA user_version").fetchone()[0], told["结构"]), (2, 2))
                for table, count in told["行数"].items():
                    self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], count, table)
                meta, ledger = conn.execute("SELECT * FROM book_meta").fetchone(), told["总账"]
                for name in ("book_id", "title", "run_state", "selected_connector_name", "selected_model", "budget_limit_micros"):
                    self.assertEqual(meta[name], told["meta"][name], name)
                self.assertEqual(Counter(r[0] for r in conn.execute("SELECT status FROM work_orders")),
                                 Counter({k: v for k, v in ledger["order_status_counts"].items() if v}))
                total = lambda column, state: conn.execute(  # noqa: E731
                    f"SELECT COALESCE(SUM({column}), 0) FROM send_attempts WHERE accounting_state = ?", (state,)).fetchone()[0]
                settled, doubtful = total("actual_cost_micros", "settled"), total("reserved_max_cost_micros", "uncertain_charged")
                held = total("reserved_max_cost_micros", "reserved")
                self.assertEqual((settled, doubtful, held), (ledger["settled_micros"], ledger["uncertain_charged_micros"], ledger["reserved_micros"]))
                self.assertEqual(settled + doubtful + held, ledger["committed_micros"])
                self.assertEqual(meta["budget_limit_micros"] - ledger["committed_micros"], ledger["remaining_micros"])
                self.assertEqual(files(folder), told["文件"], "核对样本不能碰原书")

    def test_place_and_machine_are_made_up(self):
        """旧书记着在哪台电脑、哪个文件夹办的；样本里只许有虚构的。"""
        made_up = hashlib.sha256(b"synthetic-demo-machine").hexdigest()[:16]
        for kind in TOLD:
            with self.subTest(kind=kind):
                rows = self.peek(self.old(kind) / "book.sqlite3").execute(
                    "SELECT content_json FROM artifact_versions WHERE artifact_kind = 'book_place'").fetchall()
                self.assertEqual([json.loads(r[0]) for r in rows], [{"machine": made_up, "folder": "\\".join(("X:", "demo", kind))}])

    def test_yuan_sample(self):
        """金额是百万分之一元：一件照价结清，一件没有回音按最高占着，一件没发就作废。"""
        conn = self.peek(self.old("人民币") / "book.sqlite3")
        self.assertEqual((TOLD["人民币"]["单位"], conn.execute("SELECT selected_connector_name FROM book_meta").fetchone()[0]), ("元", "deepseek"))
        self.assertEqual({r["order_id"]: r["status"] for r in conn.execute("SELECT * FROM work_orders")},
                         {"tl_1": "completed", "tl_2": "uncertain", "tl_3": "voided"})
        sent = {r["order_id"]: r for r in conn.execute("SELECT * FROM send_attempts")}
        self.assertEqual(set(sent), {"tl_1", "tl_2"})
        # 当时空闲时段的价：输入每百万 1 元、输出每百万 4 元
        self.assertEqual((sent["tl_1"]["accounting_state"], sent["tl_1"]["actual_cost_micros"]), ("settled", 2000 * 1 + 500 * 4))
        self.assertEqual((sent["tl_2"]["accounting_state"], sent["tl_2"]["outcome"], sent["tl_2"]["actual_cost_micros"],
                          sent["tl_2"]["reserved_max_cost_micros"], sent["tl_2"]["received_at"]), ("uncertain_charged", "uncertain", None, 139_324, None))

    def test_token_sample(self):
        """按 Token 记账：结清的每一件都等于回件自报的输入加输出，说不清的那一件按最高占着。"""
        conn = self.peek(self.old("令牌") / "book.sqlite3")
        self.assertEqual((TOLD["令牌"]["单位"], conn.execute("SELECT selected_connector_name FROM book_meta").fetchone()[0]), ("Token", "api"))
        counted = 0
        for row in conn.execute("SELECT * FROM send_attempts WHERE accounting_state = 'settled'"):
            usage = json.loads(row["raw_response_json"])["usage"]["原始"]
            self.assertEqual(row["actual_cost_micros"], usage["input_tokens"] + usage["output_tokens"])
            counted += row["actual_cost_micros"]
        self.assertEqual(counted, 4709)
        self.assertEqual([tuple(r) for r in conn.execute(
            "SELECT order_id, outcome, actual_cost_micros, reserved_max_cost_micros FROM send_attempts WHERE accounting_state = 'uncertain_charged'")],
            [("tr_p1", "uncertain", None, 41_878)])

    def test_halfway_sample(self):
        """读完页、定了名，停在报价：没有一件在发，也还没有译文和网页。"""
        folder = self.old("半办")
        conn = self.peek(folder / "book.sqlite3")
        self.assertEqual(TOLD["半办"]["单位"], "模拟单位")
        self.assertEqual([tuple(r) for r in conn.execute("SELECT order_id, failure_reason FROM work_orders WHERE status != 'completed'")],
                         [("tr_p7", "format_error_exhausted")])  # 第 7 页本来就抄不出来
        processes = {r[0] for r in conn.execute("SELECT process_name FROM work_orders")}
        self.assertIn("naming", processes)
        self.assertNotIn("translate", processes)
        self.assertFalse((folder / "web").exists())

    def test_cut_off_sample(self):
        """请求发出、对方收下，回件没读到就断电：日志没并进库，锁文件还在，占着的金额没有放。"""
        folder = self.old("在途")
        locks = [p.name for p in (folder / ".locks").iterdir()]
        self.assertEqual(len(locks), 1)
        self.assertRegex(locks[0], r"^session_sess_999999_[0-9a-f]{10}\.lock$")  # 进程号也是虚构的
        for name in ("book.sqlite3-wal", "book.sqlite3-shm"):
            self.assertGreater((folder / name).stat().st_size, 0, name)
        conn = self.peek(folder / "book.sqlite3")
        flying = conn.execute("SELECT * FROM send_attempts WHERE accounting_state = 'reserved'").fetchall()
        self.assertEqual([(r["order_id"], r["outcome"], r["received_at"], r["actual_cost_micros"], r["reserved_max_cost_micros"]) for r in flying],
                         [("pf_p5", "in_flight", None, None, 100_000)])
        self.assertEqual([r[0] for r in conn.execute("SELECT order_id FROM work_orders WHERE status = 'in_progress'")], ["pf_p5"])
        got = [r[0] for r in self.peek(self.shelf / "在途.账").execute("SELECT attempt_id FROM fake_received_requests ORDER BY seq")]
        self.assertEqual((len(got), got[-1]), (6, flying[0]["attempt_id"]))
        # 这一件只在日志里：不带日志看，库里没有它
        try:
            bare = self.peek(folder / "book.sqlite3", with_log=False).execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0]
        except sqlite3.OperationalError:
            bare = 0
        self.assertLess(bare, 6)

    def test_finished_sample(self):
        """全书办完，改过两次，出过三版网页；没有一件悬着。"""
        folder = self.old("完整")
        conn = self.peek(folder / "book.sqlite3")
        self.assertEqual(Counter(r[0] for r in conn.execute("SELECT status FROM work_orders")), {"completed": 49, "failed": 1})
        self.assertEqual({r[0] for r in conn.execute("SELECT accounting_state FROM send_attempts")}, {"settled"})
        self.assertEqual([p.name for p in sorted((folder / "web").iterdir())], ["v0001", "v0002", "v0003"])
        self.assertIn("读者亲手改的一句。", (folder / "web" / "v0003" / "index.html").read_text(encoding="utf-8"))
