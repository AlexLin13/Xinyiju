"""关口档整线测试。

只挑少数综合场景串联派工和存书稿的完整流水线：
建书 -> 存原件 -> 多轮三假工序混合 -> 坏件/截断/拒答/不回音/迟件/真强杀续办 -> 退回旧版 -> checkpoint 迁移备份逐字节核对。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import (
    ConnectorRegistry,
    ConnectorResponse,
    FakeConnector,
    FakeScriptStep,
    HandwrittenSamples,
)
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


WORKER_CLI = REPO_ROOT / "tests" / "worker_cli.py"


class TestEndToEndGate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("e2e_gate_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_full_foundation_pipeline_crash_late_rollback_and_backup_migration(self) -> None:
        """建书->原件->三轮三工序+坏件+强杀+迟件->退回旧版->迁移备份逐字节一致。"""
        book_dir = self.tmp_root / "book_full_e2e"
        backup_dir = self.tmp_root / "moved_target" / "book_full_copy"
        moved_away_dir = self.tmp_root / "book_full_orig_moved"
        ledger_primary = self.tmp_root / "fake_primary.sqlite3"
        ledger_unused = self.tmp_root / "fake_unused.sqlite3"

        # 1. 建书、存原件（原件不改，外部校验）
        store = BookStore.create_book(
            book_dir,
            book_id="bk_e2e_01",
            title="整线测试书",
            selected_connector_name="fake_primary",
            selected_model="fake-model-v1",
            budget_limit_micros=10_000_000,
        )
        orig_bytes = "第一页原文\n第二页原文\n".encode("utf-8")
        orig_rec = store.add_original("orig-01", "book_source.txt", orig_bytes)
        independent_sha = hashlib.sha256((book_dir / orig_rec.rel_path).read_bytes()).hexdigest()
        self.assertEqual(independent_sha, orig_rec.sha256)

        c_primary = FakeConnector("fake_primary", ledger_db_path=ledger_primary)
        c_unused = FakeConnector("fake_unused", ledger_db_path=ledger_unused)
        cfg = FoundationConfig(
            batch_size=2,
            max_in_flight_orders=2,
            uncertain_wait_seconds=10.0,
            not_accepted_wait_seconds=30.0,
            not_accepted_retry_interval_seconds=2.0,
            consecutive_failure_limit=3,
        )
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_primary": c_primary, "fake_unused": c_unused}),
            config=cfg,
        )

        # 第 1 轮：整件交（模拟照录），安排一次半份坏件后重派成功
        disp.create_work_order(
            order_id="r1_whole",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("page-1")],
            max_cost_micros=500_000,
            basis_original_ids=["orig-01"],
        )
        # 第 2 轮：逐项交（模拟翻译 4 段），安排一次截断后拆补 + 真实子进程强杀恢复
        disp.create_work_order(
            order_id="r2_item",
            round_no=2,
            process_name="itemized",
            units=[WorkUnit("s1", required_markers={"[1]": 1}), WorkUnit("s2"), WorkUnit("s3"), WorkUnit("s4")],
            max_cost_micros=600_000,
        )
        # 第 3 轮：交疑问（模拟校对），安排一次无回音 -> 补发成功 -> 旧迟件后到存档不覆新稿
        disp.create_work_order(
            order_id="r3_find",
            round_no=3,
            process_name="findings",
            units=[WorkUnit("s1"), WorkUnit("s2"), WorkUnit("s3"), WorkUnit("s4")],
            max_cost_micros=500_000,
        )

        c_primary.enqueue(
            # r1_whole: 首次半份留底，第二次完整成功
            FakeScriptStep(
                match_order_id="r1_whole",
                raw_text=HandwrittenSamples.whole_half_truncated("page-1", "旧半份"),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="r1_whole",
                raw_text=HandwrittenSamples.whole_good("page-1", "第一页完整原文"),
                actual_cost_micros=120_000,
            ),
            # r2_item: 首次截断（前 2 段合格 s1/s2），随后拆 s3 和 s4 两份分别成功
            FakeScriptStep(
                match_order_id="r2_item",
                truncated=True,
                raw_text=HandwrittenSamples.itemized_truncated_midway([("s1", "译1[1]"), ("s2", "译2")], "s3"),
                actual_cost_micros=150_000,
            ),
            FakeScriptStep(
                match_order_id="r2_item",
                raw_text=HandwrittenSamples.itemized_good([("s3", "译3")]),
                actual_cost_micros=60_000,
            ),
            FakeScriptStep(
                match_order_id="r2_item",
                raw_text=HandwrittenSamples.itemized_good([("s4", "译4")]),
                actual_cost_micros=60_000,
            ),
            # r3_find: 首次无回音 -> 补发成功交 1 条疑问
            FakeScriptStep(match_order_id="r3_find", status="no_response", query_state="unknown"),
            FakeScriptStep(
                match_order_id="r3_find",
                raw_text=HandwrittenSamples.findings_good([("s2", "校对发现一处疑问")]),
                actual_cost_micros=90_000,
            ),
        )
        disp.close()
        c_primary.close()
        c_unused.close()
        store.close()

        cfg_json = json.dumps(
            {
                "batch_size": 2,
                "max_in_flight_orders": 2,
                "uncertain_wait_seconds": 10.0,
                "not_accepted_wait_seconds": 30.0,
                "not_accepted_retry_interval_seconds": 2.0,
                "consecutive_failure_limit": 3,
            }
        )

        # 在子进程里运行，并在首次写成果后换采用版本前真实强杀一次！
        proc_crash = subprocess.run(
            [
                sys.executable,
                str(WORKER_CLI),
                "--book-dir",
                str(book_dir),
                "--ledger-db",
                str(ledger_primary),
                "--connector-name",
                "fake_primary",
                "--fault-point",
                "during_apply_after_write_artifacts",
                "--now",
                "5000.0",
                "--config-json",
                cfg_json,
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        self.assertEqual(proc_crash.returncode, 99)

        # 重启子进程推进到第 3 轮 r3_find 进入结果不明
        proc_mid = subprocess.run(
            [
                sys.executable,
                str(WORKER_CLI),
                "--book-dir",
                str(book_dir),
                "--ledger-db",
                str(ledger_primary),
                "--connector-name",
                "fake_primary",
                "--now",
                "5001.0",
                "--config-json",
                cfg_json,
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=True,
        )
        self.assertEqual(proc_mid.returncode, 0)

        # 推进时钟过等待上限 -> r3_find 补发完成
        proc_done = subprocess.run(
            [
                sys.executable,
                str(WORKER_CLI),
                "--book-dir",
                str(book_dir),
                "--ledger-db",
                str(ledger_primary),
                "--connector-name",
                "fake_primary",
                "--now",
                "5015.0",
                "--config-json",
                cfg_json,
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=True,
        )
        self.assertEqual(proc_done.returncode, 0)

        # 投递 r3_find 第一次的迟件：只存档、不覆盖新稿、费用照实更正为 85_000
        store2 = BookStore.open_book(book_dir)
        c_primary2 = FakeConnector("fake_primary", ledger_db_path=ledger_primary)
        c_unused2 = FakeConnector("fake_unused", ledger_db_path=ledger_unused)
        disp2 = BookDispatcher(
            store2,
            ConnectorRegistry({"fake_primary": c_primary2, "fake_unused": c_unused2}),
            config=cfg,
        )
        r3_first_att = disp2.list_attempts("r3_find")[0]["attempt_id"]
        c_primary2.enqueue_late_response(
            ConnectorResponse(
                attempt_id=r3_first_att,
                status="ok",
                raw_text=HandwrittenSamples.findings_good([("s1", "迟来旧疑问绝不应覆盖")]),
                actual_cost_micros=85_000,
            )
        )
        BookRunner(disp2).run_until_idle()

        # 核对成果、退回旧版只改采用指针、独立假连接账本与总账完全一致
        self.assertEqual(c_primary2.count_received_requests(), 7)
        self.assertEqual(c_unused2.count_received_requests(), 0)
        self.assertEqual(store2.get_adopted_artifact("page-1").content["content"], "第一页完整原文")
        for uid, expected in [("s1", "译1[1]"), ("s2", "译2"), ("s3", "译3"), ("s4", "译4")]:
            self.assertEqual(store2.get_adopted_artifact(uid).content["content"], expected)
        self.assertEqual(
            [f["issue"] for f in store2.get_adopted_artifact("findings:r3_find").content["findings"]],
            ["校对发现一处疑问"],
        )

        # 额外写入 s1 第二版并退回第一版，验证退回不影响账目且保留两版
        v1_id = store2.get_adopted_artifact("s1").version_id
        v2_id = store2.save_and_adopt_artifact(
            artifact_id="s1",
            artifact_kind="itemized",
            content={"id": "s1", "content": "译1修订版[1]"},
            reason="manual_edit",
        )
        self.assertEqual(store2.get_adopted_artifact("s1").version_id, v2_id)
        store2.rollback_adopted_version("s1", v1_id, reason="rollback_test")
        self.assertEqual(store2.get_adopted_artifact("s1").version_id, v1_id)

        expected_total_cost = 100_000 + 120_000 + 150_000 + 60_000 + 60_000 + 85_000 + 90_000
        self.assertEqual(store2.recompute_summary()["committed_micros"], expected_total_cost)
        self.assertEqual(store2.recompute_summary()["settled_micros"], expected_total_cost)

        # 导出快照，checkpoint 并关库，整夹拷走，先把原夹改名挪开，再打开拷贝验证逐字节相同
        expected_snapshot = store2.export_canonical_snapshot()
        disp2.close()
        c_primary2.close()
        c_unused2.close()
        store2.prepare_for_backup()
        wal_file = book_dir / "book.sqlite3-wal"
        self.assertTrue(not wal_file.exists() or wal_file.stat().st_size == 0)

        shutil.copytree(book_dir, backup_dir)
        book_dir.rename(moved_away_dir)

        reopened = BookStore.open_book(backup_dir)
        try:
            self.assertEqual(reopened.export_canonical_snapshot(), expected_snapshot)
            reopened.verify_originals()
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()
