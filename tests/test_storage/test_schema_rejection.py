"""旧结构书库拒绝测试。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest

from tests.helpers import make_temp_dir, plain_segment, rmtree_safe
from xinyiju.storage import BookStore, UnsupportedSchemaError


# 最早那种旧库的最小结构（user_version=0，adopted_versions 仅以 artifact_id 为主键，无 current_step 等新列）
_LEGACY_88FECD3_SCHEMA = """
CREATE TABLE book_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    selected_connector_name TEXT NOT NULL,
    selected_model TEXT NOT NULL,
    process_models_json TEXT NOT NULL DEFAULT '{}',
    budget_limit_micros INTEGER NOT NULL,
    run_state TEXT NOT NULL,
    stop_reason TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    consecutive_epoch INTEGER NOT NULL DEFAULT 0,
    finalized_seq_counter INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE adopted_versions (
    artifact_id TEXT PRIMARY KEY,
    version_id INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    updated_reason TEXT NOT NULL
);
"""


class TestLegacySchemaRejection(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("legacy_schema_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_open_legacy_88fecd3_db_rejected_without_touching_single_byte(self) -> None:
        """打开最早那种旧结构的库当场拒绝，且旧库文件一个字节不变。"""
        legacy_dir = self.tmp_root / "legacy_book"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "originals").mkdir(exist_ok=True)
        (legacy_dir / "book_profile.md").write_text("# 旧书\n\n> 状态：现行。\n", encoding="utf-8")
        db_path = legacy_dir / "book.sqlite3"

        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript(_LEGACY_88FECD3_SCHEMA)
            conn.execute(
                """
                INSERT INTO book_meta (
                    id, book_id, title, selected_connector_name, selected_model,
                    budget_limit_micros, run_state, created_at, updated_at
                ) VALUES (1, 'old_b', '旧结构书', 'fake_main', 'fake-m1', 1000, 'running', 1.0, 1.0)
                """
            )
            conn.commit()
        finally:
            conn.close()

        before_bytes = db_path.read_bytes()
        before_sha = hashlib.sha256(before_bytes).hexdigest()

        with self.assertRaises(UnsupportedSchemaError) as ctx:
            BookStore.open_book(legacy_dir)
        self.assertIn("不支持", str(ctx.exception))

        after_bytes = db_path.read_bytes()
        after_sha = hashlib.sha256(after_bytes).hexdigest()
        self.assertEqual(after_sha, before_sha)
        self.assertEqual(after_bytes, before_bytes)
        self.assertFalse((legacy_dir / "book.sqlite3-wal").exists())
        self.assertFalse((legacy_dir / "book.sqlite3-shm").exists())

    def test_new_schema_book_reopens_cleanly(self) -> None:
        """新结构的库正常创建、关闭并重开续办。"""
        book_dir = self.tmp_root / "new_book"
        store = BookStore.create_book(
            book_dir,
            book_id="new_b",
            title="新结构书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,
        )
        store.save_and_adopt_artifact(
            artifact_id="U0001",
            artifact_kind="segment",
            content=plain_segment("U0001", "原文"),
            reason="init",
        )
        store.close()

        reopened = BookStore.open_book(book_dir)
        try:
            rec = reopened.get_adopted_artifact("U0001", artifact_kind="segment")
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(rec.content["text"], "原文")
        finally:
            reopened.close()

    def test_item7_real_88fecd3_clean_and_wal_rejected_all_entries_zero_side_effects(self) -> None:
        """用最早那种旧结构原样完整的建库语句（含 9 表、4 触发器、4 索引）真建旧库，三个入口均拒绝且文件清单和字节完全不变；新库未合并 WAL 正常打开续办。"""
        import shutil
        import subprocess
        import sys
        from tests.helpers import REPO_ROOT

        schema_fixture = (
            REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "legacy_88fecd3_schema.sql"
        )
        full_88fecd3_schema = schema_fixture.read_text(encoding="utf-8")

        def _snapshot_dir(d):
            return {
                p.relative_to(d).as_posix(): p.read_bytes()
                for p in sorted(d.rglob("*"))
                if p.is_file()
            }

        # 1. 正常关闭的 WAL 旧库
        clean_src = self.tmp_root / "legacy_clean_src"
        clean_src.mkdir(parents=True)
        (clean_src / "originals").mkdir()
        (clean_src / "book_profile.md").write_text("# 旧书\n\n> 状态：现行。\n", encoding="utf-8")
        c1 = sqlite3.connect(str(clean_src / "book.sqlite3"), isolation_level=None)
        try:
            c1.execute("PRAGMA journal_mode = WAL;")
            c1.executescript(full_88fecd3_schema)
            # 确认建出的旧库包含那时全部 9 张业务表、4 个触发器与 4 个索引
            master_rows = c1.execute(
                "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
            objects_by_type: dict[str, set[str]] = {}
            for obj_type, obj_name in master_rows:
                objects_by_type.setdefault(obj_type, set()).add(obj_name)
            self.assertEqual(
                objects_by_type.get("table"),
                {
                    "book_meta",
                    "originals",
                    "artifact_versions",
                    "adopted_versions",
                    "work_orders",
                    "send_attempts",
                    "findings_records",
                    "salvaged_drafts",
                    "order_events",
                },
            )
            self.assertEqual(
                objects_by_type.get("trigger"),
                {
                    "prevent_originals_update",
                    "prevent_originals_delete",
                    "prevent_artifact_versions_update",
                    "prevent_artifact_versions_delete",
                },
            )
            self.assertEqual(
                objects_by_type.get("index"),
                {
                    "idx_work_orders_round_status",
                    "idx_send_attempts_order",
                    "idx_send_attempts_outcome",
                    "idx_findings_order",
                },
            )
            c1.execute("BEGIN IMMEDIATE;")
            c1.execute(
                "INSERT INTO book_meta (id, book_id, title, selected_connector_name, selected_model, "
                "budget_limit_micros, run_state, created_at, updated_at) "
                "VALUES (1, 'old_clean', '旧库正常关', 'fake_main', 'fake-m1', 1000, 'running', 1.0, 1.0)"
            )
            c1.execute(
                "INSERT INTO artifact_versions (artifact_id, artifact_kind, version_no, content_json, created_at) "
                "VALUES ('p1', 'whole', 1, '{\"content\":\"old\"}', 1.0)"
            )
            c1.execute(
                "INSERT INTO adopted_versions (artifact_id, version_id, updated_at, updated_reason) VALUES ('p1', 1, 1.0, 'init')"
            )
            c1.execute("COMMIT;")
            c1.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            c1.close()

        # 2. 强行关掉、留有未合并 WAL 日志的旧库（子进程写入后 os._exit）
        wal_src = self.tmp_root / "legacy_wal_src"
        shutil.copytree(clean_src, wal_src)
        crash_script = (
            "import os, sqlite3, sys\n"
            "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "conn.execute('PRAGMA journal_mode = WAL;')\n"
            "conn.execute('PRAGMA wal_autocheckpoint = 0;')\n"
            "conn.execute('BEGIN IMMEDIATE;')\n"
            "conn.execute(\"INSERT INTO artifact_versions (artifact_id, artifact_kind, version_no, content_json, created_at) VALUES ('p2', 'whole', 1, '{\\\"content\\\":\\\"in_wal\\\"}', 2.0)\")\n"
            "conn.execute('COMMIT;')\n"
            "os._exit(0)\n"
        )
        subprocess.run([sys.executable, "-c", crash_script, str(wal_src / "book.sqlite3")], check=True, timeout=10.0)
        self.assertTrue((wal_src / "book.sqlite3-wal").exists())
        self.assertGreater((wal_src / "book.sqlite3-wal").stat().st_size, 0)

        # 三个入口在两份旧库上逐一检验：均抛出 UnsupportedSchemaError，且目录文件清单和字节完全不变
        for kind_name, src_dir in (("clean", clean_src), ("unmerged_wal", wal_src)):
            for entry_name in ("open_book", "store_open", "store_conn"):
                with self.subTest(kind=kind_name, entry=entry_name):
                    target = self.tmp_root / f"try_{kind_name}_{entry_name}"
                    shutil.copytree(src_dir, target)
                    before = _snapshot_dir(target)
                    st = None
                    try:
                        with self.assertRaises(UnsupportedSchemaError):
                            if entry_name == "open_book":
                                st = BookStore.open_book(target)
                            elif entry_name == "store_open":
                                st = BookStore(target)
                                st.open()
                            else:
                                st = BookStore(target)
                                _ = st.conn
                    finally:
                        if st is not None:
                            st.close(do_checkpoint=False)
                    after = _snapshot_dir(target)
                    self.assertEqual(set(after.keys()), set(before.keys()))
                    self.assertEqual(after, before)

        # 3. 新库留有未合并 WAL（且连 user_version=2 都在 WAL 里时）仍照常打开续办
        new_wal_dir = self.tmp_root / "new_schema_wal"
        env = {"PYTHONPATH": str(REPO_ROOT / "src")}
        new_crash_script = (
            "import json, os, sys\n"
            "from xinyiju.storage import BookStore\n"
            "st = BookStore.create_book(sys.argv[1], book_id='new_wal', title='新库强杀', "
            "selected_connector_name='fake_main', selected_model='fake-m1', budget_limit_micros=500000)\n"
            "st.conn.execute('PRAGMA wal_autocheckpoint = 0;')\n"
            "st.save_and_adopt_artifact(artifact_id='U1', artifact_kind='segment', content=json.loads(sys.argv[2]), reason='wal_write')\n"
            "os._exit(0)\n"
        )
        subprocess.run(
            [sys.executable, "-c", new_crash_script, str(new_wal_dir), json.dumps(plain_segment("U1", "from_wal"))],
            env={**__import__("os").environ, **env},
            check=True,
            timeout=10.0,
        )
        self.assertTrue((new_wal_dir / "book.sqlite3-wal").exists())
        self.assertGreater((new_wal_dir / "book.sqlite3-wal").stat().st_size, 0)
        reopened_new = BookStore.open_book(new_wal_dir)
        try:
            got = reopened_new.get_adopted_artifact("U1", artifact_kind="segment")
            self.assertIsNotNone(got)
            assert got is not None
            self.assertEqual(got.content["text"], "from_wal")
        finally:
            reopened_new.close()


if __name__ == "__main__":
    unittest.main()
