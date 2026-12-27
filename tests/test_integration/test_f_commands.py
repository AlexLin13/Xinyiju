"""五个命令。书由现成的假连接和现有剧本办，不碰回件册。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import e_book_scripts as e_scripts
from tests import e_publish_books as books
from tests import f_book_runs as f
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, own_settings, rmtree_safe
from xinyiju import book_app
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.dispatch import BookDispatcher
from xinyiju.fake_book import CatalogFakeConnector
from xinyiju.storage import BookStore, ProcessSessionLock


class CommandCase(unittest.TestCase):
    def setUp(self) -> None:
        self.home = own_settings(self)
        self.root = make_temp_dir("fcmd_")
        self.addCleanup(rmtree_safe, self.root)
        self.ledger = self.root / "收件.sqlite3"

    def window(self, *argv, **kwargs) -> f.Window:
        window = f.Window(*argv, **kwargs)
        self.addCleanup(window.kill)
        return window

    def translated_book(self, name: str) -> Path:
        """译文已经落定、还没出过网页的一本书；收件记录给一份空的。"""
        store = books.open_translated(self, name)
        store.close()
        f.put_scripts(self.ledger)
        return Path(store.book_dir)

    def go_on(self, book: Path, *more, **seams) -> tuple[int, str]:
        return f.run("继续", book, "--收件记录", self.ledger, *more, **seams)

    def halt_at(self, point: str):
        """走到这一处就出错停下。"""
        def fault(name: str) -> None:
            if name == point:
                raise RuntimeError(point)
        return fault

    def assert_plain(self, words: str) -> None:
        """说的是中文，没有英文堆栈。"""
        self.assertRegex(words, r"[\u4e00-\u9fff]")
        for bad in ("Traceback", 'File "', ", line "):
            self.assertNotIn(bad, words)


class TestOneCommand(CommandCase):
    def test_pdf_to_web_then_continue_then_new_version(self) -> None:
        """一条命令从 PDF 办到网页；路径带中文和空格；再敲继续给原版；另出一版；改放整页。"""
        cache_page_rendering(self)
        shelf = self.root / "我的 书架"
        shelf.mkdir()
        book = shelf / "薄线 五页"
        book.mkdir()  # 空文件夹也收
        f.put_scripts(self.ledger, *f.whole_book_steps())
        points: list[str] = []
        code, said = f.run("开办", f.PDF, book, "--书名", "薄线 集", "--收件记录", self.ledger, fault_hook=points.append)
        self.assertEqual(code, 0, said)
        self.check_normal(book, said, points, 35)

    def check_normal(self, book, said, points, total):
        shelf = book.parent
        index = book / "web" / "v0001" / "index.html"
        self.assertIn(str(index), said)
        self.assertIn("薄线 集", index.read_text(encoding="utf-8"))
        self.assertEqual(len(f.received(self.ledger)), 35)
        self.assertEqual([p for p in points if p in ("original_saved", "draft_ready", "before_web")],
                         ["original_saved", "draft_ready", "before_web"])
        self.assertEqual([p.name for p in shelf.iterdir()], [book.name])

        before = f.book_digest(book)
        for _ in range(2):
            code, said = f.run("进度", book)
            self.assertEqual(code, 0, said)
            self.assertIn("办到哪一步：办完了", said)
            self.assertIn("发出 35 次，都收清了", said)
            self.assertIn(f"账上：{total}（", said)
            self.assertIn("没办成的：没有", said)
            self.assertIn(str(index), said)
            self.assertEqual(f.book_digest(book), before)

        code, said = f.run("继续", book, "--收件记录", self.ledger)
        self.assertEqual(code, 0, said)
        self.assertIn("早已办完", said)
        self.assertIn(str(index), said)
        self.assertEqual(f.book_digest(book), before)

        for _ in range(2):  # 同一份书、文件好好的：交回原来那一版，库和网页一个字节不动
            code, said = f.run("网页", book)
            self.assertEqual(code, 0, said)
            self.assertIn("没有另出", said)
            self.assertIn(str(index), said)
            self.assertEqual(f.book_digest(book), before)

        now = f.book_digest(book)
        code, said = f.run("网页", book, "--整页", "U0001")
        self.assertEqual(code, 2, said)
        self.assertIn("U0021", said)
        self.assertEqual(f.book_digest(book), now)
        code, said = f.run("网页", book, "--整页", "U0021")
        self.assertEqual(code, 0, said)
        self.assertEqual(f.rows(book, "SELECT content_json FROM artifact_versions WHERE artifact_kind = 'figure_choice'"),
                         [('{"mode": "整页", "segment_id": "U0021"}',)])
        self.assertTrue((book / "web" / "v0002" / "index.html").is_file())
        self.assertTrue(index.is_file())
        good = index.read_bytes()
        index.write_text("改过", encoding="utf-8")
        for mode, name in (("--裁图", "v0003"), ("--整页", "v0002")):  # 裁图那一版坏了，另号做；整页那一版还好，指回去
            code, said = f.run("网页", book, mode, "U0021")
            self.assertEqual(code, 0, said)
            self.assertIn(str(book / "web" / name / "index.html"), said)
            self.assertIn(f"最新一版 {name}，", f.run("进度", book)[1])
        self.assertEqual(index.read_text(encoding="utf-8"), "改过")
        index.write_bytes(good)
        self.assertEqual(len(f.received(self.ledger)), 35)


class TestTwoWindows(CommandCase):
    def test_kill_stop_move_and_continue(self) -> None:
        """强关一次；停止说先别拷；接着办、第二个窗口、停止、拷走、在新地方办完。收件一直是同一份。"""
        book = self.root / "书 一"
        entered, release = self.root / "进来了", self.root / "放行"
        f.put_scripts(self.ledger, *f.whole_book_steps(
            tr_p3={"crash_before_returning": True, "query_state": "completed"},
            tl_U0007={"entered_signal_path": str(entered), "release_signal_path": str(release),
                      "hold_timeout_seconds": 60.0}))
        with_ledger = ("--收件记录", self.ledger)

        # 照录第 3 页时被强关：对方已经受理，回件没存下
        code, _, err = self.window("开办", f.PDF, book, "--书名", "薄线集", *with_ledger).finish()
        self.assertEqual(code, f.EXIT_KILLED, err)
        self.check_interrupted(book)

        # 接着办到第二批翻译在外
        working = self.window("继续", book, *with_ledger)
        moved = self.check_move(book, working, entered, release)
        cache_page_rendering(self)
        # 搬了地方，先由读者认过才接着花钱；没认以前一件也不发
        sent = len(f.received(self.ledger))
        code, said = f.run("继续", moved, *with_ledger)
        self.assertEqual((code, len(f.received(self.ledger))), (3, sent), said)
        self.assertIn(book_app._command("认这里", moved), said)
        self.assertEqual(f.run("认这里", moved)[0], 0)
        self.assertTrue((self.home / "办理处.json").is_file())  # 登记落在隔开的设置夹里
        code, said = f.run("继续", moved, *with_ledger)
        self.assertEqual(code, 0, said)
        self.assertIn(str(moved / "web" / "v0001" / "index.html"), said)
        requests = f.received(self.ledger)
        self.assertEqual(len(requests), 35)
        self.assertEqual(len({r["attempt_id"] for r in requests}), 35)


    def check_interrupted(self, book):
        with_ledger = ("--收件记录", self.ledger)
        code, said = f.run("进度", book, *with_ledger)
        self.assertEqual(code, 0, said)
        self.assertIn("现在没有在办理", said)
        self.assertIn(f"发出 {len(f.received(self.ledger))} 次，其中在途 1 件", said)
        self.assertIn("照录：办了 2 件，共 5 件", said)
        self.assertNotIn("对校", said)  # 照录没办完，还不知道对校共几页
        self.assertIn("开办时用 --收件记录 指过别处的，继续时照样带上", said)
        code, said = f.run("停止", book)
        self.assertEqual(code, 3, said)
        self.assertIn("还有 1 件没有收尾", said)
        self.assertIn("请先不要拷贝", said)

    def check_move(self, book, working, entered, release, *, catalog=False):
        with_ledger = ("--收件记录", self.ledger)
        f.wait_for(entered)
        count = len(f.received(self.ledger))
        self.assertEqual(f.queries(self.ledger), [r["attempt_id"] for r in f.received(self.ledger) if r["order_id"] == "tr_p3"] * (2 if catalog else 1))
        for action in ("继续", "网页"):
            code, said = (f.command if catalog else f.run)(action, book)
            self.assertEqual(code, 4, said)
            self.assertIn("另一个窗口正在办", said)
        code, said = f.run("进度", book, *with_ledger)
        self.assertEqual(code, 0, said)
        self.assertIn("正在办", said)
        self.assertIn(f"发出 {count} 次，其中在途 1 件", said)
        if catalog:
            f.assert_progress(self, book, self.ledger, "：正在办", "办到哪一步：翻译", out=1)
        stopping = self.window("停止", book, catalog={} if catalog else None)
        self.assertIn("在途的还有 1 件", stopping.wait_line("请先不要拷贝"))
        self.assertIn("还在收尾", f.run("进度", book)[1])
        self.assertIsNone(stopping.process.poll())
        release.write_text("", encoding="utf-8")
        code, said, err = working.finish()
        self.assertEqual(code, 3, err)
        self.assertIn("已停", said)
        code, said, err = stopping.finish()
        self.assertEqual(code, 0, err)
        self.assertIn("可以拷走整个文件夹", said)

        # 停止以后没有新发送；在外那件收下、结了账
        self.assertEqual(len(f.received(self.ledger)), count)
        stopped = f.rows(book, "SELECT MAX(event_id) FROM order_events WHERE event_type = 'book_stopped'")[0][0]
        self.assertEqual(f.rows(book, "SELECT event_id FROM order_events WHERE event_type = 'gate_passed_and_reserved' "
                                      "AND event_id > ?", stopped), [])
        self.assertEqual(f.rows(book, "SELECT outcome, accounting_state, actual_cost_micros FROM send_attempts "
                                      "WHERE order_id = 'tl_U0007'"), [("processed", "settled", 10_000 if catalog else 1_000)])
        if catalog:
            f.assert_all_settled(self, book, self.ledger, 24)
            f.assert_progress(self, book, self.ledger, "停着，原因：你停止了发送", "办到哪一步：翻译")
        before = f.book_digest(book)
        for _ in range(2):
            code, said = f.run("进度", book)
            self.assertEqual(code, 0, said)
            self.assertIn("停着，原因：你停止了发送", said)
            self.assertIn(f"发出 {count} 次，都收清了", said)
            self.assertEqual(f.book_digest(book), before)
        code, said = f.run("网页", book)
        self.assertEqual(code, 3, said)
        self.assertEqual(f.book_digest(book), before)

        # 拷走，原处改名，在新地方接着办
        moved = self.root / "新家" / "书 一"
        moved.parent.mkdir()
        shutil.copytree(book, moved)
        book.rename(self.root / "旧的不用")
        self.assertIn("停着", f.run("进度", moved)[1])
        self.assertEqual(f.book_digest(moved), before)
        return moved


class TestRefusals(CommandCase):
    """敲错了、拿错了：各用一两句话说清，磁盘上什么都没多。"""

    def refused(self, *argv, says: str, code: int = 2, **seams) -> str:
        before = f.tree(self.root)
        got, said = f.run(*argv, **seams)
        self.assertEqual(got, code, said)
        self.assertIn(says, said)
        self.assert_plain(said)
        self.assertEqual(f.tree(self.root), before)
        return said

    def test_start_refuses_before_touching_the_disk(self) -> None:
        shelf = self.root / "书 架"
        shelf.mkdir()
        (shelf / "别的 书.pdf").write_bytes(b"%PDF-1.4 other")
        (shelf / "不空").mkdir()
        (shelf / "不空" / "笔记.txt").write_text("在" * 200, encoding="utf-8")
        (shelf / "有书").mkdir()
        (shelf / "有书" / "book.sqlite3").write_bytes(b"")
        named = ("--书名", "名")
        new = shelf / "新 书"
        self.refused("开办", shelf / "别的 书.pdf", new, *named, says="它只能办这一份")
        self.refused("开办", shelf / "没有.pdf", new, *named, says="找不到这份 PDF")
        self.refused("开办", shelf, new, *named, says="找不到这份 PDF")
        self.refused("开办", f.PDF, shelf / "不空", *named, says="要是空的")
        self.assertIn("继续", self.refused("开办", f.PDF, shelf / "有书", *named, says="已经有一本书"))
        self.refused("开办", f.PDF, shelf / "有书" / "里面", *named, says="另一本书的文件夹里面")
        self.refused("开办", f.PDF, shelf / "没有这层" / "书", *named, says="上一级文件夹要先有")
        self.refused("开办", f.PDF, shelf / "别的 书.pdf", *named, says="路径不对")
        self.refused("开办", f.PDF, shelf / "什么?书", *named, says="路径不对")
        self.refused("开办", f.PDF, new, "--书名", "  ", says="书名不能空")
        self.refused("开办", f.PDF, new, *named, "--收件记录", new / "收件.sqlite3", says="上一级文件夹要先有")
        (shelf / "空的").mkdir()
        self.refused("开办", f.PDF, shelf / "空的", *named, "--收件记录", shelf / "空的" / "收件.sqlite3", says="书文件夹外面")

        def broken(*_, **__):
            raise OSError("no")

        self.refused("开办", f.PDF, shelf / "空的", *named, "--收件记录", self.ledger, says="收件记录打不开",
                     connector_factory=broken)
        notes = shelf / "不空" / "笔记.txt"
        self.refused("开办", f.PDF, new, *named, "--收件记录", notes, says="不是收件记录", connector_factory=CatalogFakeConnector)
        self.assertEqual(notes.read_text(encoding="utf-8"), "在" * 200)
        # 建到一半出错，临时夹和空的收件记录都收拾掉
        with mock.patch.object(BookStore, "add_original", side_effect=RuntimeError("boom")):
            self.refused("开办", f.PDF, new, *named, "--收件记录", self.ledger, says="程序出错（RuntimeError）", code=6)

    def test_wrong_words_and_no_book(self) -> None:
        for argv in ((), ("办书",), ("开办", f.PDF), ("继续",), ("停止", self.root, "--快"), ("进度", self.root, "多了"),
                     ("继续", self.root, "--假模型慢回", "很久"), ("继续", self.root, "--假模型慢回", "nan"), ("停止", "")):
            with self.subTest(argv=argv):
                self.refused(*argv, says="写法是")
        for action in ("停止", "继续", "进度", "网页"):
            with self.subTest(action=action):
                self.refused(action, self.root / "没有 书", says="这里没有书")
        self.refused("网页", self.root, "--整页", "U0021", "--裁图", "U0021", says="同一张图")
        self.refused("网页", self.root, "--作废半份", "v0001", "--整页", "U0021", says="单独用")
        (self.root / "book.sqlite3").write_bytes(b"not a book" * 20)
        self.refused("进度", self.root, says="打不开")
        self.refused("停止", self.root, says="打不开")

    def test_the_script_itself_from_elsewhere(self) -> None:
        """真敲 scripts/book.py：在别的目录里敲也行，说中文，退出码照给。"""
        done = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "book.py"), "进度", str(self.root / "没有 书")],
            cwd=self.root, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual((done.returncode, done.stderr), (2, ""))
        self.assertIn("这里没有书", done.stdout)


class TestStart(CommandCase):
    def test_import_only_and_dead_staging_is_cleared(self) -> None:
        """只导入到应办页单。相似名字和已退出的 PID 都不能证明目录归本程序。"""
        cache_page_rendering(self)
        book = self.root / "书"
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        dead, alive = self.root / f".书.开办中-{gone.pid}-aa", self.root / f".书.开办中-{os.getpid()}-bb"
        for path in (dead, alive):
            path.mkdir()
        (dead / "只读").write_text("别人的资料", encoding="utf-8")
        os.chmod(dead / "只读", 0o400)
        manifest = book_app.import_pdf(f.PDF, book, title="名", ledger=self.ledger, seams=f.make_seams())
        self.assertEqual([p["page_id"] for p in manifest["pages"]], ["p1", "p2", "p3", "p4", "p5"])
        self.assertEqual(f.rows(book, "SELECT * FROM work_orders"), [])
        self.assertEqual(f.received(self.ledger), [])
        self.assertEqual((dead / "只读").read_text(encoding="utf-8"), "别人的资料")
        self.assertTrue(alive.exists())
        self.assertIn("读页", f.run("进度", book)[1])

    def test_start_does_not_remove_foreign_files_or_race_for_new_ledger(self) -> None:
        book = self.root / "书"
        argv = ("开办", f.PDF, book, "--书名", "名", "--收件记录", self.ledger)
        for suffix in ("-wal", "-shm", "-journal"):
            other = Path(str(self.ledger) + suffix)
            other.write_bytes(b"preserve")
            self.assertEqual(f.command(*argv)[0], 2)
            self.assertEqual(other.read_bytes(), b"preserve")
            self.assertFalse(book.exists())
            other.unlink()

        def raced(point):
            if point == "book_ready":
                for folder, ledger in ((book, self.ledger), (self.root / "另一本", self.ledger),
                                       (book, self.root / "另一个账")):
                    self.assertEqual(f.command("开办", f.PDF, folder, "--书名", "名", "--收件记录", ledger)[0], 4)
            elif point == "original_saved":
                raise RuntimeError(point)

        self.assertEqual(f.command(*argv, seams=f.catalog_seams(fault_hook=raced))[0], 6)
        self.assertTrue(self.ledger.is_file())
        self.assertFalse((self.root / "另一本").exists())
        self.assertFalse((self.root / "另一个账").exists())
        self.assertEqual(f.rows(book, "SELECT title FROM book_meta"), [("名",)])

    def test_default_branch_uses_the_catalog_connector(self) -> None:
        """不注入时照接口用回件册、按书号的收件记录和 CatalogFakeConnector；对不上的收件记录、不对的回件册都不建书。"""
        ledgers = self.root / "收件"
        calls: list = []

        class CatalogError(Exception):
            pass

        class LedgerMismatch(Exception):
            pass

        class CatalogFakeConnector(FakeConnector):
            def __init__(self, name, *, catalog, ledger_db_path, slow_seconds=0.0):
                super().__init__(name, ledger_db_path=ledger_db_path)
                calls.append(("连", name, catalog, ledger_db_path, slow_seconds))

            def bind_book(self, store, *, record=True):
                if mismatch:
                    raise LedgerMismatch("记的是另一本书")
                calls.append(("认" if record else "核", store.get_book_meta()["book_id"]))

        def load_catalog(folder):
            calls.append(("册", folder))
            if bad_catalog:
                raise CatalogError("少了一件")
            return catalog

        catalog = SimpleNamespace(accepted_pdfs=frozenset({f.PDF_SHA256}))
        stand_in = types.ModuleType("xinyiju.fake_book")
        for thing in (CatalogError, LedgerMismatch, CatalogFakeConnector, load_catalog):
            setattr(stand_in, thing.__name__, thing)
        stand_in.default_ledger_path = lambda book_id: ledgers / f"{book_id}.sqlite3"
        seams = book_app.Seams(fault_hook=self.halt_at("original_saved"))
        argv = ["开办", str(f.PDF), str(self.root / "书"), "--书名", "名", "--假模型慢回", "1.5"]
        with mock.patch.dict(sys.modules, {"xinyiju.fake_book": stand_in}):
            for bad_catalog, mismatch, says in ((True, False, "回件册不对"), (False, True, "对不上")):
                out = mock.Mock(write=(said := []).append)
                self.assertEqual(book_app.main(argv, seams=seams, out=out), 2)
                self.assertIn(says, "".join(said))
                self.assertEqual([p.name for p in self.root.iterdir() if p != ledgers], [])
                self.assertEqual(list(ledgers.glob("*")) if ledgers.exists() else [], [])
            bad_catalog = mismatch = False
            calls.clear()
            self.assertEqual(book_app.main(argv, seams=seams, out=mock.Mock()), 6)  # 停在 original_saved
        (book_id,), = f.rows(self.root / "书", "SELECT book_id FROM book_meta")
        connected = ("连", "fake_main", catalog, ledgers / f"{book_id}.sqlite3", 1.5)
        self.assertEqual(calls, [("册", REPO_ROOT / "tests" / "fixtures" / "work_order_f"),
                                 connected, ("核", book_id), connected, ("认", book_id)])

    def test_killed_just_before_the_book_is_in_place(self) -> None:
        """建好还没改名就被强关：书文件夹没有出来，同一条命令、同一份收件记录再敲照样办得成。"""
        cache_page_rendering(self)
        book = self.root / "书"
        argv = ("开办", f.PDF, book, "--书名", "名", "--收件记录", self.ledger)
        code, said, err = self.window(*argv, kill_at="book_ready", catalog={}).finish()
        self.assertEqual(code, f.EXIT_KILLED, said + err)
        self.assertEqual([p.name.startswith(".书.开办中-") for p in self.root.iterdir() if p.is_dir()], [True])
        code, said = f.command(*argv, seams=f.catalog_seams(fault_hook=self.halt_at("original_saved")))
        self.assertEqual(code, 6, said)  # 建好了，停在读页以前
        self.assertIn("书建好了", said)
        self.assertEqual([p.name for p in self.root.iterdir() if p.is_dir()], ["书"])
        # 认了书以后，别的书不能再用这一份
        code, said = f.command("开办", f.PDF, self.root / "另一本", *argv[3:], seams=f.catalog_seams())
        self.assertEqual(code, 2, said)
        self.assertIn("另一本书的", said)
        self.assertFalse((self.root / "另一本").exists())


class TestContinue(CommandCase):
    def test_locks_and_ledger_are_checked_before_anything(self) -> None:
        """锁被占、收件记录不见了、放在书里面：都不动书。锁一放就能办。"""
        book = self.translated_book(books.FIVE)
        before = f.book_digest(book)
        lock = ProcessSessionLock(book / ".locks", book_app.WRITER_LOCK)
        lock.acquire()
        try:
            for action in ("继续", "网页"):
                self.assertEqual(f.run(action, book)[0], 4)
        finally:
            lock.release()
        code, said = f.run("继续", book, "--收件记录", self.root / "没有.sqlite3")
        self.assertEqual(code, 2, said)
        self.assertIn("找不到这本书的收件记录", said)
        self.assertFalse((self.root / "没有.sqlite3").exists())
        code, said = f.run("继续", book, "--收件记录", book / "收件.sqlite3")
        self.assertEqual(code, 2, said)
        self.assertEqual(f.book_digest(book), before)

        # 底本交出以后不再调 read_book（它会绕过同版核对替翻译发单）
        with mock.patch.object(book_app, "read_book", side_effect=AssertionError("不该再读页")):
            self.assertEqual(self.go_on(book)[0], 0)
        # 没停过、没有连败也没有等待的书不重复记空的恢复事件。
        self.assertEqual(f.rows(book, "SELECT 1 FROM order_events WHERE event_type = 'book_resumed'"), [])

    def test_explicit_continue_restarts_the_failure_streak_after_interruption(self) -> None:
        book = self.translated_book(books.FIVE)
        store = BookStore.open_book(book)
        try:
            store.conn.execute("UPDATE book_meta SET consecutive_failures=1")
        finally:
            store.close()
        before = f.rows(book, "SELECT * FROM send_attempts")
        self.assertEqual(self.go_on(book)[0], 0)
        self.assertEqual(f.rows(book, "SELECT consecutive_failures FROM book_meta"), [(0,)])
        self.assertEqual(f.rows(book, "SELECT * FROM send_attempts"), before)

    def test_stopped_reasons_and_waiting(self) -> None:
        """缺回件：停下说缺什么。结果不明：等着的时候敲停止就退；停止说先别拷；再继续能补发办下去。"""
        root = make_temp_dir("fcmd5_")
        self.addCleanup(rmtree_safe, root)
        cache_page_rendering(self)
        book = Path(shutil.copytree(e_scripts.five_page_template(), root / "书"))
        f.put_scripts(self.ledger, FakeScriptStep(match_order_id="tl_U0001", status="connector_unavailable",
                                                  error_code="缺回件：第 1 步 U0001"))
        code, said = self.go_on(book)
        self.assertEqual(code, 3, said)
        self.assertIn("缺回件：第 1 步 U0001", said)
        self.assertIn(f'--收件记录 "{self.ledger}"', said)
        self.assertIn("缺回件：第 1 步 U0001", f.run("进度", book)[1])
        # 已经停着的再敲停止，不盖掉原来的原因
        self.assertEqual(f.run("停止", book)[0], 0)
        self.assertIn("缺回件：第 1 步 U0001", f.run("进度", book)[1])

        steps = [FakeScriptStep(match_order_id="tl_U0001", status="no_response"), *e_scripts.happy_steps()]
        f.put_scripts(self.ledger, *steps)
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) == 3:
                code, said = f.run("停止", book, sleep=mock.Mock(side_effect=KeyboardInterrupt))
                self.assertEqual(code, 3, said)
                self.assertIn("请先不要拷贝", said)

        code, said = self.go_on(book, sleep=sleep, wait_seconds=60.0)
        self.assertEqual(code, 3, said)
        self.assertIn("未收到有效响应", said)
        self.assertIn("你停止了发送", said)
        code, said = f.run("停止", book)
        self.assertEqual(code, 3, said)
        self.assertIn("还有 1 件未收到有效响应", said)
        self.assertIn("结果不明 1 件", f.run("进度", book)[1])
        code, said = self.go_on(book, wait_seconds=0.2)
        self.assertEqual(code, 0, said)
        self.assertEqual([r["attempt_reason"] for r in f.received(self.ledger) if r["order_id"] == "tl_U0001"][-2:],
                         ["initial", "reissue"])

    def test_stopping_a_paused_book_keeps_both_reasons(self) -> None:
        """额度不够暂停着，又敲停止：真的停下，两样原因都说得出；继续以后办得完。"""
        book = self.translated_book(books.FIVE)
        store = BookStore.open_book(book)
        dispatcher = BookDispatcher(store, ConnectorRegistry())
        dispatcher.pause_book("budget_exhausted")
        dispatcher.close()
        store.close()
        self.assertIn("暂停着，原因：额度不够再发下一件", f.run("进度", book)[1])
        for _ in range(2):
            self.assertEqual(f.run("停止", book)[0], 0)
            self.assertIn("停着，原因：你停止了发送；此前已经暂停，因为额度不够再发下一件", f.run("进度", book)[1])
        self.assertEqual(f.rows(book, "SELECT run_state FROM book_meta"), [("stopped",)])
        code, said = self.go_on(book)
        self.assertEqual(code, 0, said)
        self.assertIn("接着办。", said)

    def test_stopped_before_the_web_writes_nothing_more(self) -> None:
        """译文已经落定、网页还没做时被另一个窗口停下：不再做网页；继续以后才做。"""
        book = self.translated_book(books.FIVE)

        def stop_now(point: str) -> None:
            if point == "draft_ready":
                f.run("停止", book, sleep=mock.Mock(side_effect=KeyboardInterrupt))

        code, said = self.go_on(book, fault_hook=stop_now)
        self.assertEqual(code, 3, said)
        self.assertFalse((book / "web").exists())
        self.assertEqual(f.rows(book, "SELECT 1 FROM artifact_versions WHERE artifact_kind = 'web_request'"), [])
        self.assertEqual(f.run("停止", book)[0], 0)
        self.assertEqual(self.go_on(book)[0], 0)

    def test_damaged_original_and_unknown_error_are_told_plainly(self) -> None:
        book = self.translated_book(books.FIVE)
        with mock.patch.object(book_app, "take_draft", side_effect=KeyError("segments")):
            code, said = self.go_on(book)
        self.assertEqual(code, 6, said)
        self.assertIn("程序出错（KeyError）", said)
        self.assert_plain(said)
        with mock.patch.object(book_app, "take_draft", side_effect=KeyboardInterrupt):
            code, said = self.go_on(book)
        self.assertEqual(code, 3, said)
        self.assertIn("已中断", said)
        page = next((book / "originals").glob("page_img_p4*"))
        os.chmod(page, 0o600)
        page.write_bytes(b"x")
        code, said = self.go_on(book)
        self.assertEqual(code, 6, said)
        self.assert_plain(said)
        self.assertIn("4", said)
        self.assertFalse((book / "web").exists())


class TestWeb(CommandCase):
    def test_missing_items_wait_for_the_code(self) -> None:
        """有没办成的：先列出、退 5、给整条命令；错码不出；带码才出；网页也一样，确认以前不改图的放法。"""
        book = self.translated_book(books.UNFINISHED)
        code, said = self.go_on(book)
        self.assertEqual(code, 5, said)
        self.assertRegex(said, r"没校完：原书第 5 页的段 U0020（补查没有办成）")
        self.assertIn(f'继续 "{book}" --收件记录 "{self.ledger}" --确认缺项 ', said)
        token = re.search(r"--确认缺项 (\w+)", said)[1]
        self.assertFalse((book / "web").exists())
        self.assertIn("U0020", f.run("进度", book)[1])
        before = f.book_digest(book)
        code, said = self.go_on(book, "--确认缺项", "000000000000")
        self.assertEqual(code, 5, said)
        self.assertIn("确认码不对，没有生成阅读版", said)
        code, said = f.run("网页", book, "--整页", "U0021")
        self.assertEqual(code, 5, said)
        full_token = re.search(r"--确认缺项 (\w+) --整页 U0021", said)[1]
        self.assertNotEqual(full_token, token)
        self.assertEqual(f.run("网页", book, "--确认缺项", token, "--整页", "U0021")[0], 5)
        self.assertEqual(f.book_digest(book), before)
        code, said = self.go_on(book, "--确认缺项", token)
        self.assertEqual(code, 0, said)
        code, said = f.run("网页", book, "--确认缺项", full_token, "--整页", "U0021")
        self.assertEqual(code, 0, said)
        self.assertTrue((book / "web" / "v0002" / "index.html").is_file())
        self.assertIn("早已办完", self.go_on(book)[1])

    def stop_at(self, book: Path, point: str) -> None:
        self.assertEqual(self.go_on(book, fault_hook=self.halt_at(point))[0], 6)

    def test_unfinished_web_is_continued_not_restarted(self) -> None:
        book = self.translated_book(books.FIVE)
        self.stop_at(book, "web_checked")
        before = f.book_digest(book)
        code, said = f.run("网页", book, "--整页", "U0021")
        self.assertEqual(code, 3, said)
        self.assertIn("还没有制完", said)
        self.assertIn("继续", said)
        self.assertIn("做到一半", f.run("进度", book)[1])
        self.assertEqual(f.book_digest(book), before)
        half = Path(shutil.copytree(book, self.root / "另一份"))
        for name, go in (("继续", lambda: self.go_on(book)), ("网页", lambda: f.run("网页", half))):  # 依据没变，两个入口都续原号
            with self.subTest(name):
                code, said = go()
                self.assertEqual(code, 0, said)
                self.assertIn("v0001", said)
                self.assertEqual(f.rows(book if name == "继续" else half, "SELECT COUNT(*) FROM artifact_versions WHERE artifact_kind = 'web_request'"), [(1,)])

    def test_damaged_half_is_put_aside_then_made_again(self) -> None:
        book = self.translated_book(books.FIVE)
        self.stop_at(book, "web_prepared")
        staged = next((book / "web").glob(".staging-*"))
        (staged / "index.html").write_text("坏了", encoding="utf-8")
        code, said = self.go_on(book)
        self.assertEqual(code, 6, said)
        self.assertIn("--作废半份 v0001", said)
        self.assertEqual(f.run("网页", book, "--作废半份", "v0009")[0], 2)
        code, said = f.run("网页", book, "--作废半份", "v0001")
        self.assertEqual(code, 0, said)
        aside = next((book / "web").glob(".quarantine-*"))
        self.assertIn(str(aside), said)
        self.assertEqual((aside / "index.html").read_text(encoding="utf-8"), "坏了")
        self.assertEqual(f.run("网页", book, "--作废半份", "v0001")[0], 2)
        code, said = self.go_on(book)
        self.assertEqual(code, 3, said)
        self.assertIn("网页", said)
        code, said = f.run("网页", book)
        self.assertEqual(code, 0, said)
        self.assertIn("v0002", said)
        before = f.book_digest(book)
        code, said = f.run("网页", book, "--作废半份", "v0002")  # 已经发布的不是半份
        self.assertEqual(code, 2, said)
        self.assertEqual(f.book_digest(book), before)

    def test_not_ready_and_changed_files(self) -> None:
        """书没办完不出网页；出过的文件被改了，继续不动它，引导另出一版。"""
        root = make_temp_dir("fcmd5_")
        self.addCleanup(rmtree_safe, root)
        half = Path(shutil.copytree(e_scripts.five_page_template(), root / "书"))
        before = f.book_digest(half)
        code, said = f.run("网页", half, "--确认缺项", "abc")
        self.assertEqual(code, 3, said)
        self.assertIn("还没有办完", said)
        self.assertEqual(f.book_digest(half), before)

        store = books.open_translated(self, books.FIVE, published=True)
        store.close()
        f.put_scripts(self.ledger)
        book = Path(store.book_dir)
        (book / "web" / "v0001" / "index.html").write_text("改过", encoding="utf-8")
        code, said = self.go_on(book)
        self.assertEqual(code, 6, said)
        self.assertIn(book_app._command("网页", book), said)
        self.assertEqual((book / "web" / "v0001" / "index.html").read_text(encoding="utf-8"), "改过")


if __name__ == "__main__":
    unittest.main()
