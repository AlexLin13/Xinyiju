"""存书稿模块测试。"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import unittest

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.storage import (
    BookBusyError,
    BookStore,
    OriginalImmutableError,
    OriginalIntegrityError,
)


class TestBookStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("storage_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_original_immutable_and_checksum(self) -> None:
        """原件进来不改、外部重算校验值不变、禁止改写并能查出外部篡改。"""
        book_dir = self.tmp_root / "book_orig"
        store = BookStore.create_book(
            book_dir,
            book_id="b001",
            title="测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=10_000_000,
        )
        try:
            raw_bytes = b"PDF-like original bytes \x00\x01\xff hello"
            rec = store.add_original("orig-01", "source.pdf", raw_bytes)

            # 外部脚本使用标准库独立重算校验值，不依赖被考模块函数
            abs_orig = book_dir / rec.rel_path
            independent_sha = hashlib.sha256(abs_orig.read_bytes()).hexdigest()
            self.assertEqual(independent_sha, rec.sha256)
            self.assertEqual(store.read_original_bytes("orig-01"), raw_bytes)

            # 禁止同名/同身份覆盖原件
            with self.assertRaises(OriginalImmutableError):
                store.add_original("orig-01", "source.pdf", b"tampered")

            # 数据库触发器禁止直接 UPDATE / DELETE originals
            with self.assertRaises(sqlite3.DatabaseError):
                store.conn.execute("UPDATE originals SET sha256 = '0000' WHERE original_id = 'orig-01'")
            with self.assertRaises(sqlite3.DatabaseError):
                store.conn.execute("DELETE FROM originals WHERE original_id = 'orig-01'")

            # 故意在外部去掉只读位篡改原件字节：verify_originals 与 read_original_bytes 必须查出
            os.chmod(abs_orig, stat.S_IWRITE | stat.S_IREAD)
            abs_orig.write_bytes(b"corrupted bytes")
            with self.assertRaises(OriginalIntegrityError):
                store.verify_originals()
            with self.assertRaises(OriginalIntegrityError):
                store.read_original_bytes("orig-01")
        finally:
            store.close(do_checkpoint=False)

    def test_artifact_append_only_and_rollback_pointer_only(self) -> None:
        """成果只添新版，退回旧版只改采用指针，旧版新版都在且账不动。"""
        book_dir = self.tmp_root / "book_ver"
        store = BookStore.create_book(
            book_dir,
            book_id="b002",
            title="版本书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        try:
            v1 = store.save_and_adopt_artifact(
                artifact_id="seg-1",
                artifact_kind="itemized",
                content={"id": "seg-1", "content": "第一版译文"},
                reason="v1",
            )
            v2 = store.save_and_adopt_artifact(
                artifact_id="seg-1",
                artifact_kind="itemized",
                content={"id": "seg-1", "content": "第二版译文"},
                reason="v2",
            )
            self.assertEqual(store.get_adopted_artifact("seg-1").version_id, v2)
            self.assertEqual(len(store.list_artifact_versions("seg-1")), 2)

            # 禁止修改或删除已有版本
            with self.assertRaises(sqlite3.DatabaseError):
                store.conn.execute("UPDATE artifact_versions SET content_json = '{}' WHERE version_id = ?", (v1,))
            with self.assertRaises(sqlite3.DatabaseError):
                store.conn.execute("DELETE FROM artifact_versions WHERE version_id = ?", (v2,))

            # 退回旧版只改 adopted_versions，两个历史版本完好保留
            store.rollback_adopted_version("seg-1", v1, reason="user_rollback")
            self.assertEqual(store.get_adopted_artifact("seg-1").version_id, v1)
            self.assertEqual(store.get_adopted_artifact("seg-1").content["content"], "第一版译文")
            self.assertEqual(len(store.list_artifact_versions("seg-1")), 2)
        finally:
            store.close()

    def test_backup_copy_move_away_original_byte_for_byte_equal(self) -> None:
        """checkpoint 后整夹拷走，挪开原夹打开，账和成果逐字节一致且无绝对路径。"""
        orig_dir = self.tmp_root / "book_orig_loc"
        backup_dir = self.tmp_root / "relocated_place" / "book_copy"
        moved_away_dir = self.tmp_root / "book_orig_moved_away"

        store = BookStore.create_book(
            orig_dir,
            book_id="b003",
            title="备份书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=8_000_000,
        )
        store.add_original("doc-1", "sample.txt", "原书第一页".encode("utf-8"))
        store.write_book_profile("# 书情：备份书\n\n> 状态：现行。测试纯文本书情。\n")
        store.save_and_adopt_artifact(
            artifact_id="seg-1",
            artifact_kind="itemized",
            content={"id": "seg-1", "content": "译文第一段"},
            reason="init",
        )
        expected_snapshot = store.export_canonical_snapshot()
        # 确认导出与库文件本身均不含本机绝对路径
        self.assertNotIn(str(self.tmp_root).encode("utf-8"), expected_snapshot)
        self.assertNotIn(str(orig_dir).encode("utf-8"), expected_snapshot)

        # checkpoint 并关闭，显式核实 -wal 已清空或消失，再检查库文件本身并整文件夹拷走
        store.prepare_for_backup()
        wal_file = orig_dir / "book.sqlite3-wal"
        self.assertTrue(not wal_file.exists() or wal_file.stat().st_size == 0)
        db_raw_bytes = (orig_dir / "book.sqlite3").read_bytes()
        self.assertNotIn(str(self.tmp_root).encode("utf-8"), db_raw_bytes)
        self.assertNotIn(str(orig_dir).encode("utf-8"), db_raw_bytes)
        self.assertNotIn(str(orig_dir).replace("\\", "/").encode("utf-8"), db_raw_bytes)
        shutil.copytree(orig_dir, backup_dir)
        # 先把原文件夹改名挪开，再打开拷过去的
        orig_dir.rename(moved_away_dir)

        reopened = BookStore.open_book(backup_dir)
        try:
            reopened_snapshot = reopened.export_canonical_snapshot()
            self.assertEqual(reopened_snapshot, expected_snapshot)
            self.assertIn("测试纯文本书情", reopened.read_book_profile())
            summary = reopened.recompute_summary()
            self.assertEqual(summary["originals_count"], 1)
            self.assertEqual(summary["adopted_artifacts_count"], 1)
        finally:
            reopened.close()

    def test_prepare_for_backup_rejects_busy_wal_or_in_progress_order(self) -> None:
        """书仍在办或 WAL 存在未释放读锁导致无法 checkpoint 时，拒绝直接备份。"""
        book_dir = self.tmp_root / "book_busy"
        store = BookStore.create_book(
            book_dir,
            book_id="b004",
            title="忙碌检查书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        # 打开第二个只读连接并开启事务占住旧快照，阻止 WAL TRUNCATE checkpoint
        blocker = sqlite3.connect(str(store.db_path), isolation_level=None)
        try:
            blocker.execute("BEGIN DEFERRED;")
            blocker.execute("SELECT COUNT(*) FROM book_meta;").fetchone()
            store.save_and_adopt_artifact(
                artifact_id="seg-busy",
                artifact_kind="itemized",
                content={"id": "seg-busy", "content": "未合并WAL内容"},
                reason="wal_busy_test",
            )
            with self.assertRaises(BookBusyError):
                store.prepare_for_backup()
        finally:
            blocker.execute("ROLLBACK;")
            blocker.close()
        # 释放读锁后可正常完成 checkpoint 并关闭
        store.prepare_for_backup()
        wal_file = book_dir / "book.sqlite3-wal"
        self.assertTrue(not wal_file.exists() or wal_file.stat().st_size == 0)

    def test_prepare_for_backup_rejects_uncertain_orders(self) -> None:
        """仍有结果不明的单子时，备份必须拦下并明确提示。"""
        from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
        from xinyiju.dispatch import BookDispatcher
        from xinyiju.registry import WorkUnit
        from xinyiju.resume import BookRunner

        book_dir = self.tmp_root / "book_uncertain_backup"
        store = BookStore.create_book(
            book_dir,
            book_id="b005",
            title="结果不明禁备份书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        try:
            disp.create_work_order(
                order_id="o_unc",
                round_no=1,
                process_name="whole",
                units=[WorkUnit("p1")],
                max_cost_micros=300_000,
            )
            fake_conn.enqueue(FakeScriptStep(status="no_response", query_state="unknown"))
            runner.step()
            self.assertEqual(disp.get_work_order("o_unc")["status"], "uncertain")

            with self.assertRaises(BookBusyError) as ctx:
                store.prepare_for_backup()
            self.assertIn("结果不明", str(ctx.exception))
            self.assertIn("不是完整备份", str(ctx.exception))
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_add_original_crash_before_commit_leaves_no_orphan_and_allows_retry(self) -> None:
        """拷原件在提交前或提交后改名前强杀，重启均不留孤立文件且可正常补录/读取。"""
        import subprocess
        import sys
        import time
        from tests.helpers import REPO_ROOT

        book_dir = self.tmp_root / "book_orig_crash"
        store = BookStore.create_book(
            book_dir,
            book_id="b006",
            title="原件强杀测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        store.close()

        # 1. 在事务提交前真实子进程 os._exit(99) 强杀
        code_before = (
            "import os, sys; "
            "from xinyiju.storage import BookStore; "
            "s = BookStore.open_book(sys.argv[1]); "
            "s.add_original('doc-crash', 'page1.bin', b'ORIGINAL_PAYLOAD_V1', _before_commit_hook=lambda: os._exit(99))"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-c", code_before, str(book_dir)],
            env=env,
            capture_output=True,
            timeout=15.0,
        )
        self.assertEqual(proc.returncode, 99)

        # 重启打开：未提交的临时文件被清理，原件区零孤儿，同一个 original_id 可以正常重新加入
        reopened = BookStore.open_book(book_dir)
        try:
            self.assertEqual(reopened.list_originals(), [])
            self.assertEqual(list(reopened.originals_dir.iterdir()), [])
            rec = reopened.add_original("doc-crash", "page1.bin", b"ORIGINAL_PAYLOAD_V1")
            self.assertEqual(rec.original_id, "doc-crash")
            self.assertEqual(reopened.read_original_bytes("doc-crash"), b"ORIGINAL_PAYLOAD_V1")
        finally:
            reopened.close()

        # 2. 在数据库提交后、改名前真实子进程强杀：重启自动补完改名并校验通过、无 .tmp 残留
        code_after = (
            "import os, sys; "
            "from xinyiju.storage import BookStore; "
            "s = BookStore.open_book(sys.argv[1]); "
            "s.add_original('doc-commit', 'page2.bin', b'ORIGINAL_PAYLOAD_V2', _after_commit_before_rename_hook=lambda: os._exit(99))"
        )
        proc2 = subprocess.run(
            [sys.executable, "-c", code_after, str(book_dir)],
            env=env,
            capture_output=True,
            timeout=15.0,
        )
        self.assertEqual(proc2.returncode, 99)

        reopened2 = BookStore.open_book(book_dir)
        try:
            self.assertEqual(reopened2.read_original_bytes("doc-commit"), b"ORIGINAL_PAYLOAD_V2")
            verified = reopened2.verify_originals()
            self.assertIn("doc-crash", verified)
            self.assertIn("doc-commit", verified)
            leftovers = [p.name for p in reopened2.originals_dir.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])
        finally:
            reopened2.close()

    def test_open_book_does_not_delete_live_other_process_temp_original(self) -> None:
        """另一进程正在写原件临时文件时开书，绝不误删其临时文件，原件正常落盘并校验通过。"""
        import subprocess
        import sys
        import time
        from tests.helpers import REPO_ROOT

        book_dir = self.tmp_root / "book_orig_live_concurrent"
        store = BookStore.create_book(
            book_dir,
            book_id="b007",
            title="原件并发开书测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        store.close()

        ready_flag = self.tmp_root / "child_ready.flag"
        go_flag = self.tmp_root / "child_go.flag"
        payload = b"LIVE_OTHER_PROCESS_ORIGINAL_PAYLOAD_2026"

        # 真子进程在 add_original 写完临时文件后、提交前暂停，等待父进程开书后再继续提交改名
        child_code = (
            "import pathlib, sys, time\n"
            "from xinyiju.storage import BookStore\n"
            "book_dir, ready_p, go_p = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
            "s = BookStore.open_book(book_dir)\n"
            "def _wait():\n"
            "    ready_p.write_text('ready', encoding='utf-8')\n"
            "    deadline = time.monotonic() + 15.0\n"
            "    while not go_p.exists():\n"
            "        if time.monotonic() > deadline:\n"
            "            raise TimeoutError('wait go_flag timeout')\n"
            "        time.sleep(0.02)\n"
            "try:\n"
            "    s.add_original('doc-live', 'live.bin', b'LIVE_OTHER_PROCESS_ORIGINAL_PAYLOAD_2026', _before_commit_hook=_wait)\n"
            "finally:\n"
            "    s.close()\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code, str(book_dir), str(ready_flag), str(go_flag)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not ready_flag.exists():
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=5.0)
                    self.fail(f"子进程提前退出 rc={proc.returncode}: out={out!r} err={err!r}")
                if time.monotonic() > deadline:
                    self.fail("等待子进程写入原件临时文件超时")
                time.sleep(0.02)

            expected_tmp = book_dir / "originals" / f".doc-live.{proc.pid}.tmp"
            self.assertTrue(expected_tmp.exists(), "子进程写入的临时文件应当存在")

            # 此时另一进程（当前进程）打开同一本书：绝不能删掉存活子进程正在写的临时文件
            other = BookStore.open_book(book_dir)
            try:
                self.assertTrue(expected_tmp.exists(), "开书误删了其他存活进程正在写的临时文件")
            finally:
                # 子进程此时正持有写事务，关闭测试句柄时跳过 TRUNCATE checkpoint 避免无谓等待 busy_timeout
                other.close(do_checkpoint=False)

            # 放行子进程完成提交与改名
            go_flag.write_text("go", encoding="utf-8")
            out, err = proc.communicate(timeout=15.0)
            self.assertEqual(proc.returncode, 0, f"子进程失败: out={out!r} err={err!r}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()

        # 核实原件完整存在、校验通过，且原件区无 .tmp 残留
        reopened = BookStore.open_book(book_dir)
        try:
            self.assertEqual(reopened.read_original_bytes("doc-live"), payload)
            verified = reopened.verify_originals()
            self.assertIn("doc-live", verified)
            leftovers = [p.name for p in reopened.originals_dir.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()
