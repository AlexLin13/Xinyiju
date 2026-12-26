"""强行关掉能续全强杀点测试。

全部强杀点均通过真实子进程 os._exit(99) 强杀并重开进程续办；
每个强杀点事前写明预期：假连接实收次数、逐笔费用与总账核对、恢复结果与手写允许的改前/改后一致、零半份。
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep, HandwrittenSamples
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore


WORKER_CLI = REPO_ROOT / "tests" / "worker_cli.py"


class TestCrashRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("crash_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _run_worker(
        self,
        book_dir: Path,
        ledger_db: Path,
        *,
        mode: str = "run",
        fault_point: str | None = None,
        now: float | None = None,
        config_kwargs: dict[str, Any] | None = None,
        expect_crash: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [
            sys.executable,
            str(WORKER_CLI),
            "--book-dir",
            str(book_dir),
            "--ledger-db",
            str(ledger_db),
            "--mode",
            mode,
            "--config-json",
            json.dumps(config_kwargs or {}),
        ]
        if fault_point:
            cmd.extend(["--fault-point", fault_point])
        if now is not None:
            cmd.extend(["--now", str(now)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15.0)
        if expect_crash:
            self.assertEqual(proc.returncode, 99, f"预期触发强杀退出码 99，实际 {proc.returncode}，stderr={proc.stderr}")
        else:
            self.assertEqual(proc.returncode, 0, f"预期正常退出 0，实际 {proc.returncode}，stderr={proc.stderr}")
        return proc

    def _assert_accounts_match_fake(self, book_dir: Path, ledger_db: Path, expected_fake_sends: int) -> None:
        store = BookStore.open_book(book_dir)
        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        try:
            fake_reqs = reader.get_received_requests()
            self.assertEqual(len(fake_reqs), expected_fake_sends)
            fake_by_id = {r["attempt_id"]: r for r in fake_reqs}
            attempts = store.conn.execute("SELECT * FROM send_attempts").fetchall()

            sum_committed = 0
            for a in attempts:
                state = a["accounting_state"]
                if state == "uncertain_charged":
                    sum_committed += int(a["reserved_max_cost_micros"])
                elif state == "settled":
                    sum_committed += int(a["actual_cost_micros"])
                    fr = fake_by_id[a["attempt_id"]]
                    if int(a["cost_estimated"]) == 0 and fr["final_cost_micros"] is not None:
                        self.assertEqual(int(a["actual_cost_micros"]), int(fr["final_cost_micros"]))
                elif state == "reserved":
                    sum_committed += int(a["reserved_max_cost_micros"])
            summary = store.recompute_summary()
            self.assertEqual(summary["committed_micros"], sum_committed)
        finally:
            store.close()
            reader.close()

    def _init_single_itemized_book(
        self,
        name: str,
        *,
        units: list[WorkUnit] | None = None,
        steps: list[FakeScriptStep] | None = None,
        budget_micros: int = 5_000_000,
    ) -> tuple[Path, Path]:
        book_dir = self.tmp_root / name
        ledger_db = self.tmp_root / f"{name}_fake.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id=f"bk_{name}",
            title=name,
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=budget_micros,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        disp.create_work_order(
            order_id="o1",
            round_no=1,
            process_name="itemized",
            units=units or [WorkUnit("s1"), WorkUnit("s2")],
            max_cost_micros=500_000,
        )
        if steps:
            fake_conn.enqueue(*steps)
        disp.close()
        fake_conn.close()
        store.close()
        return book_dir, ledger_db

    def test_crash_after_reserve_before_send_treated_as_uncertain(self) -> None:
        """占额和在办落盘后、发出前强杀：一律按结果不明办，不凭猜测立即重发。"""
        book_dir, ledger_db = self._init_single_itemized_book(
            "reserve_before_send",
            steps=[
                FakeScriptStep(
                    raw_text=HandwrittenSamples.itemized_good([("s1", "补发译1"), ("s2", "补发译2")]),
                    actual_cost_micros=180_000,
                )
            ],
        )
        cfg = {"uncertain_wait_seconds": 10.0}

        # 第 1 次运行：占额+在办落盘后、未发请求前强杀
        self._run_worker(book_dir, ledger_db, fault_point="after_reserve_before_send", now=1000.0, config_kwargs=cfg, expect_crash=True)

        # 重启 t=1002（未到等待上限）：转结果不明、按最高费用 500_000 落账，绝不凭猜测立即再发！
        self._run_worker(book_dir, ledger_db, now=1002.0, config_kwargs=cfg)
        store = BookStore.open_book(book_dir)
        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        try:
            self.assertEqual(reader.count_received_requests(), 0)
            row = store.conn.execute("SELECT status FROM work_orders WHERE order_id = 'o1'").fetchone()
            self.assertEqual(row["status"], "uncertain")
            self.assertEqual(store.recompute_summary()["uncertain_charged_micros"], 500_000)
        finally:
            store.close()
            reader.close()

        # t=1015 到上限后准予补发 1 次 -> 假连接实收 1 次（合乎补发条件）
        self._run_worker(book_dir, ledger_db, now=1015.0, config_kwargs=cfg)
        store = BookStore.open_book(book_dir)
        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        try:
            self.assertEqual(store.get_adopted_artifact("s1").content["content"], "补发译1")
            self.assertEqual(store.get_adopted_artifact("s2").content["content"], "补发译2")
            # 原结果不明按最高 500_000 + 补发实花 180_000 = 680_000
            self.assertEqual(store.recompute_summary()["committed_micros"], 680_000)
            # 逐次核对发给了谁、为什么发
            reqs = reader.get_received_requests()
            self.assertEqual(len(reqs), 1)
            self.assertEqual(reqs[0]["order_id"], "o1")
            self.assertEqual([u["unit_id"] for u in reqs[0]["sent_units"]], ["s1", "s2"])
            self.assertEqual(reqs[0]["attempt_reason"], "reissue")
        finally:
            store.close()
            reader.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)

    def test_crash_after_send_before_response_persist_queried_completed(self) -> None:
        """对方已受理、本地未落盘前强杀：重启查明对方已办，直接收件不补发（实收1）。"""
        book_a, ledger_a = self._init_single_itemized_book(
            "sent_crash_queried",
            steps=[
                FakeScriptStep(
                    status="ok",
                    raw_text=HandwrittenSamples.itemized_good([("s1", "查明译1"), ("s2", "查明译2")]),
                    actual_cost_micros=220_000,
                    crash_before_returning=True,
                    query_state="completed",
                    query_raw_text=HandwrittenSamples.itemized_good([("s1", "查明译1"), ("s2", "查明译2")]),
                    query_cost_micros=220_000,
                )
            ],
        )
        self._run_worker(book_a, ledger_a, now=2000.0, expect_crash=True)
        self._run_worker(book_a, ledger_a, now=2002.0)
        store_a = BookStore.open_book(book_a)
        reader_a = FakeConnector("fake_main", ledger_db_path=ledger_a)
        try:
            self.assertEqual(store_a.get_adopted_artifact("s1").content["content"], "查明译1")
            self.assertEqual(store_a.get_adopted_artifact("s2").content["content"], "查明译2")
            self.assertEqual(store_a.recompute_summary()["settled_micros"], 220_000)
            reqs = reader_a.get_received_requests()
            self.assertEqual(len(reqs), 1)
            self.assertEqual(reqs[0]["order_id"], "o1")
            self.assertEqual([u["unit_id"] for u in reqs[0]["sent_units"]], ["s1", "s2"])
            self.assertEqual(reqs[0]["attempt_reason"], "initial")
        finally:
            store_a.close()
            reader_a.close()
        self._assert_accounts_match_fake(book_a, ledger_a, expected_fake_sends=1)

    def test_crash_after_send_before_response_persist_unknown_then_reissue(self) -> None:
        """对方已受理未落盘强杀且查不到：未到上限不补发，到上限补发1次并逐次核对。"""
        book_b, ledger_b = self._init_single_itemized_book(
            "sent_crash_reissue",
            steps=[
                FakeScriptStep(
                    status="ok",
                    raw_text="ignored",
                    actual_cost_micros=200_000,
                    crash_before_returning=True,
                    query_state="unknown",
                ),
                FakeScriptStep(
                    status="ok",
                    raw_text=HandwrittenSamples.itemized_good([("s1", "补后译1"), ("s2", "补后译2")]),
                    actual_cost_micros=210_000,
                ),
            ],
        )
        cfg = {"uncertain_wait_seconds": 10.0}
        self._run_worker(book_b, ledger_b, now=3000.0, config_kwargs=cfg, expect_crash=True)

        # 未到等待上限重启（t=3002）：绝不提前补发，假连接实收仍为 1
        self._run_worker(book_b, ledger_b, now=3002.0, config_kwargs=cfg)
        self._assert_accounts_match_fake(book_b, ledger_b, expected_fake_sends=1)

        # 到上限后重启（t=3012）：准予补发 1 次，逐次核对发给了谁、为什么发
        self._run_worker(book_b, ledger_b, now=3012.0, config_kwargs=cfg)
        store_b = BookStore.open_book(book_b)
        reader_b = FakeConnector("fake_main", ledger_db_path=ledger_b)
        try:
            self.assertEqual(store_b.get_adopted_artifact("s1").content["content"], "补后译1")
            self.assertEqual(store_b.get_adopted_artifact("s2").content["content"], "补后译2")
            self.assertEqual(store_b.recompute_summary()["committed_micros"], 500_000 + 210_000)
            reqs = reader_b.get_received_requests()
            self.assertEqual(len(reqs), 2)
            self.assertEqual([r["order_id"] for r in reqs], ["o1", "o1"])
            self.assertEqual([r["attempt_reason"] for r in reqs], ["initial", "reissue"])
            self.assertEqual([[u["unit_id"] for u in r["sent_units"]] for r in reqs], [["s1", "s2"], ["s1", "s2"]])
        finally:
            store_b.close()
            reader_b.close()
        self._assert_accounts_match_fake(book_b, ledger_b, expected_fake_sends=2)

    def test_crash_after_response_persist_before_apply_reuses_saved_response(self) -> None:
        """回件已落盘未处理时强杀：重启直接从已存回件处理，不重新发请求（实收1）。"""
        book_dir, ledger_db = self._init_single_itemized_book(
            "persist_before_apply",
            steps=[
                FakeScriptStep(
                    raw_text=HandwrittenSamples.itemized_good([("s1", "落盘译1"), ("s2", "落盘译2")]),
                    actual_cost_micros=190_000,
                )
            ],
        )
        self._run_worker(book_dir, ledger_db, fault_point="after_response_persist_before_apply", expect_crash=True)

        # 重启前：尚无采用成果（改前），但回件已落盘
        store = BookStore.open_book(book_dir)
        try:
            self.assertEqual(store.list_adopted_artifacts(), {})
        finally:
            store.close()

        # 重启续办：直接采用已落盘回件，绝不多发一次
        self._run_worker(book_dir, ledger_db)
        store = BookStore.open_book(book_dir)
        try:
            self.assertEqual(store.get_adopted_artifact("s1").content["content"], "落盘译1")
            self.assertEqual(store.get_adopted_artifact("s2").content["content"], "落盘译2")
            self.assertEqual(store.recompute_summary()["settled_micros"], 190_000)
        finally:
            store.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)

    def _run_commit_boundary_crash_test(self, name: str, fault_point: str) -> None:
        book_dir, ledger_db = self._init_single_itemized_book(
            name,
            steps=[
                FakeScriptStep(
                    raw_text=HandwrittenSamples.itemized_good([("s1", "新译1"), ("s2", "新译2")]),
                    actual_cost_micros=160_000,
                )
            ],
        )
        # 先预置旧版成果（考“改前或改后，绝无半份”）
        store0 = BookStore.open_book(book_dir)
        store0.save_and_adopt_artifact(artifact_id="s1", artifact_kind="itemized", content={"id": "s1", "content": "旧译1"}, reason="init")
        store0.save_and_adopt_artifact(artifact_id="s2", artifact_kind="itemized", content={"id": "s2", "content": "旧译2"}, reason="init")
        store0.close()

        self._run_worker(book_dir, ledger_db, fault_point=fault_point, expect_crash=True)

        # 崩溃后重启前检查：SQLite 事务完整回滚，成果、采用版本、派工单、结账 100% 是干净的“改前”，无半份！
        mid = BookStore.open_book(book_dir)
        try:
            self.assertEqual(mid.get_adopted_artifact("s1").content["content"], "旧译1")
            self.assertEqual(mid.get_adopted_artifact("s2").content["content"], "旧译2")
            self.assertEqual(len(mid.list_artifact_versions("s1")), 1)
            self.assertEqual(len(mid.list_artifact_versions("s2")), 1)
            row = mid.conn.execute("SELECT status FROM work_orders WHERE order_id = 'o1'").fetchone()
            self.assertEqual(row["status"], "in_progress")
            self.assertEqual(mid.recompute_summary()["settled_micros"], 0)
        finally:
            mid.close()

        # 重启续办：从已存回件一次性落到干净的“改后”，假连接实收严格 == 1
        self._run_worker(book_dir, ledger_db)
        after = BookStore.open_book(book_dir)
        try:
            self.assertEqual(after.get_adopted_artifact("s1").content["content"], "新译1")
            self.assertEqual(after.get_adopted_artifact("s2").content["content"], "新译2")
            row = after.conn.execute("SELECT status FROM work_orders WHERE order_id = 'o1'").fetchone()
            self.assertEqual(row["status"], "completed")
            self.assertEqual(after.recompute_summary()["settled_micros"], 160_000)
        finally:
            after.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)

    def test_crash_during_apply_multi_artifacts_halfway_no_half_commit(self) -> None:
        """同一项改动写多份成果写到一半强杀：零半份，重启补齐不重发。"""
        self._run_commit_boundary_crash_test("multi_halfway", "during_apply_after_partial_artifacts")

    def test_crash_between_write_artifacts_and_switch_adopted(self) -> None:
        """写新成果与换采用版本之间强杀：无半份，不重发。"""
        self._run_commit_boundary_crash_test("write_to_adopt", "during_apply_after_write_artifacts")

    def test_crash_between_switch_adopted_and_update_order(self) -> None:
        """换采用版本与派工单改状态之间强杀：无半份，不重发。"""
        self._run_commit_boundary_crash_test("adopt_to_order", "during_apply_after_switch_adopted")

    def test_crash_between_update_order_and_settle_cost(self) -> None:
        """派工单改状态与结账放额度之间强杀：不重复扣钱也不漏记。"""
        self._run_commit_boundary_crash_test("order_to_settle", "during_apply_after_update_order")

    def test_crash_between_settle_cost_and_commit(self) -> None:
        """结账放额度与最终提交之间强杀：无半份，不重发不重扣。"""
        self._run_commit_boundary_crash_test("settle_to_commit", "during_apply_after_settle_before_commit")

    def test_crash_after_partial_itemized_8_of_10_only_sends_missing_2(self) -> None:
        """十段收下八段尚未补派两段时强杀：八段不丢，重启只补两段。"""
        units = [WorkUnit(f"p{i}") for i in range(1, 11)]
        first_8 = [(f"p{i}", f"译{i}") for i in range(1, 9)]
        last_2 = [("p9", "译9"), ("p10", "译10")]
        book_dir, ledger_db = self._init_single_itemized_book(
            "partial_8_of_10",
            units=units,
            steps=[
                FakeScriptStep(raw_text=HandwrittenSamples.itemized_good(first_8), actual_cost_micros=250_000),
                FakeScriptStep(raw_text=HandwrittenSamples.itemized_good(last_2), actual_cost_micros=70_000),
            ],
        )
        # 发完第一次（收下 8 段）后立刻强杀，尚未补派 2 段
        self._run_worker(book_dir, ledger_db, fault_point="after_one_send_completed", expect_crash=True)
        # 重启续办：8 段都在，只补派 p9, p10
        self._run_worker(book_dir, ledger_db)

        store = BookStore.open_book(book_dir)
        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        try:
            reqs = reader.get_received_requests()
            self.assertEqual(len(reqs), 2)
            self.assertEqual([u["unit_id"] for u in reqs[1]["sent_units"]], ["p9", "p10"])
            for i in range(1, 11):
                self.assertEqual(store.get_adopted_artifact(f"p{i}").content["content"], f"译{i}")
            self.assertEqual(store.recompute_summary()["settled_micros"], 320_000)
        finally:
            store.close()
            reader.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=2)

    def test_crash_halfway_through_round_only_runs_remaining_orders(self) -> None:
        """同一轮 4 单办完一半时强杀：重启只派剩余，已交绝不重派。"""
        book_dir = self.tmp_root / "half_round"
        ledger_db = self.tmp_root / "half_round_fake.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_hr",
            title="半轮强杀",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        for i in range(1, 5):
            disp.create_work_order(order_id=f"o{i}", round_no=1, process_name="whole", units=[WorkUnit(f"pg{i}")], max_cost_micros=300_000)
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id=f"o{i}",
                    raw_text=HandwrittenSamples.whole_good(f"pg{i}", f"第{i}页"),
                    actual_cost_micros=100_000,
                )
            )
        disp.close()
        fake_conn.close()
        store.close()

        # 先正常走完 1 单，再在走完第 2 单时强杀
        self._run_worker(book_dir, ledger_db, mode="step")
        self._run_worker(book_dir, ledger_db, fault_point="after_one_send_completed", expect_crash=True)
        # 重启走完剩余 2 单
        self._run_worker(book_dir, ledger_db)

        store2 = BookStore.open_book(book_dir)
        try:
            for i in range(1, 5):
                self.assertEqual(store2.get_adopted_artifact(f"pg{i}").content["content"], f"第{i}页")
            self.assertEqual(store2.recompute_summary()["settled_micros"], 400_000)
        finally:
            store2.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=4)

    def test_crash_again_during_recovery_no_duplicate_send_or_charge(self) -> None:
        """恢复过程中再次强杀：第三次重启仍能接着完成，不多派不多算钱（实收1）。"""
        book_dir, ledger_db = self._init_single_itemized_book(
            "double_crash",
            steps=[
                FakeScriptStep(
                    raw_text=HandwrittenSamples.itemized_good([("s1", "双杀译1"), ("s2", "双杀译2")]),
                    actual_cost_micros=175_000,
                )
            ],
        )
        # 第一次：回件落盘后强杀
        self._run_worker(book_dir, ledger_db, fault_point="after_response_persist_before_apply", expect_crash=True)
        # 第二次（恢复途中）：在写成果后换采用前再次强杀
        self._run_worker(book_dir, ledger_db, fault_point="during_apply_after_write_artifacts", expect_crash=True)
        # 第三次：正常恢复完成
        self._run_worker(book_dir, ledger_db)

        store = BookStore.open_book(book_dir)
        try:
            self.assertEqual(store.get_adopted_artifact("s1").content["content"], "双杀译1")
            self.assertEqual(store.get_adopted_artifact("s2").content["content"], "双杀译2")
            self.assertEqual(store.recompute_summary()["settled_micros"], 175_000)
        finally:
            store.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)

    def test_stopped_book_remains_stopped_after_crash_and_restart(self) -> None:
        """已有旧账/失败单/待补发单，按停止后强杀重启仍停着，不发任何请求，继续后断点续跑不丢旧账。"""
        book_dir = self.tmp_root / "stopped_crash_restart"
        ledger_db = self.tmp_root / "stopped_crash_fake.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_stop_crash",
            title="停止强杀重启书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        # o_done 办成产生旧账；o_fail 拒答产生失败记录；o_wait 停在结果不明准备补发；o_new 待派
        disp.create_work_order(order_id="o1_done", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o2_fail", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o3_wait", round_no=1, process_name="whole", units=[WorkUnit("p3")], max_cost_micros=400_000)
        disp.create_work_order(order_id="o4_new", round_no=1, process_name="whole", units=[WorkUnit("p4")], max_cost_micros=300_000)
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o1_done", raw_text=HandwrittenSamples.whole_good("p1", "停前已交"), actual_cost_micros=110_000),
            FakeScriptStep(match_order_id="o2_fail", refused=True, raw_text="refused", actual_cost_micros=90_000),
            FakeScriptStep(match_order_id="o3_wait", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o3_wait", raw_text=HandwrittenSamples.whole_good("p3", "继续后补发"), actual_cost_micros=120_000),
            FakeScriptStep(match_order_id="o4_new", raw_text=HandwrittenSamples.whole_good("p4", "继续后发出"), actual_cost_micros=100_000),
        )
        disp.close()
        fake_conn.close()
        store.close()

        cfg = {"uncertain_wait_seconds": 10.0, "consecutive_failure_limit": 5}
        # 先跑完 o1_done、o2_fail，以及在跑完 o3_wait 进入结果不明后真实子进程强杀！
        self._run_worker(book_dir, ledger_db, mode="step", now=1000.0, config_kwargs=cfg)
        self._run_worker(book_dir, ledger_db, mode="step", now=1001.0, config_kwargs=cfg)
        self._run_worker(
            book_dir,
            ledger_db,
            mode="step",
            fault_point="after_one_send_completed",
            now=1002.0,
            config_kwargs=cfg,
            expect_crash=True,
        )

        # 读者按停止
        store_s = BookStore.open_book(book_dir)
        fc_s = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp_s = BookDispatcher(store_s, ConnectorRegistry({"fake_main": fc_s}))
        disp_s.stop_book("user_clicked_stop")
        disp_s.close()
        fc_s.close()
        store_s.close()

        # 跨过结果不明等待上限重启运行（t=1020）：仍然停着，o3_wait 待补发与 o4_new 新单一个都不发！
        # 且原有授权 5_000_000、已花/不明总占用、历史失败记录全部完好
        self._run_worker(book_dir, ledger_db, now=1020.0, config_kwargs=cfg)
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=3)
        store2 = BookStore.open_book(book_dir)
        self.assertEqual(store2.get_book_meta()["run_state"], "stopped")
        self.assertEqual(store2.get_book_meta()["budget_limit_micros"], 5_000_000)
        self.assertEqual(store2.get_book_meta()["consecutive_failures"], 1)
        self.assertEqual(store2.recompute_summary()["settled_micros"], 200_000)
        self.assertEqual(store2.recompute_summary()["uncertain_charged_micros"], 400_000)

        # 读者点继续后，从断点接着办，且历史失败记录与已花费用一分不丢
        fc2 = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp2 = BookDispatcher(store2, ConnectorRegistry({"fake_main": fc2}))
        disp2.resume_book()
        disp2.close()
        fc2.close()
        store2.close()

        self._run_worker(book_dir, ledger_db, now=1025.0, config_kwargs=cfg)
        store3 = BookStore.open_book(book_dir)
        try:
            self.assertEqual(store3.get_adopted_artifact("p1").content["content"], "停前已交")
            self.assertEqual(store3.get_adopted_artifact("p3").content["content"], "继续后补发")
            self.assertEqual(store3.get_adopted_artifact("p4").content["content"], "继续后发出")
            row_fail = store3.conn.execute("SELECT status FROM work_orders WHERE order_id = 'o2_fail'").fetchone()
            self.assertEqual(row_fail["status"], "failed")
            self.assertEqual(store3.recompute_summary()["settled_micros"], 420_000)
            self.assertEqual(store3.recompute_summary()["uncertain_charged_micros"], 400_000)
        finally:
            store3.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=5)

    def test_budget_exhausted_pause_survives_restart_and_resumes_after_topup(self) -> None:
        """撞额度闸暂停后重启仍停、不发新请求；加额继续后从断点跑完且不丢旧账。"""
        book_dir = self.tmp_root / "budget_pause_restart"
        ledger_db = self.tmp_root / "budget_pause_fake.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_bp",
            title="撞闸暂停续跑书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=500_000,  # 只够跑第 1 单
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        disp.create_work_order(order_id="o1", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=500_000)
        disp.create_work_order(order_id="o2", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=500_000)
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o1", raw_text=HandwrittenSamples.whole_good("p1", "第一单"), actual_cost_micros=300_000),
            FakeScriptStep(match_order_id="o2", raw_text=HandwrittenSamples.whole_good("p2", "加额后第二单"), actual_cost_micros=250_000),
        )
        disp.close()
        fake_conn.close()
        store.close()

        # 跑第 1 单成功，第 2 单撞额度闸暂停
        self._run_worker(book_dir, ledger_db)
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)

        # 未加额直接重启：仍暂停，不发出第 2 单
        self._run_worker(book_dir, ledger_db)
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=1)
        store2 = BookStore.open_book(book_dir)
        self.assertEqual(store2.get_book_meta()["run_state"], "paused")
        self.assertEqual(store2.get_book_meta()["stop_reason"], "budget_exhausted")

        # 读者加额到 1_000_000 并点击继续
        fc2 = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp2 = BookDispatcher(store2, ConnectorRegistry({"fake_main": fc2}))
        disp2.resume_book(increase_budget_to_micros=1_000_000)
        disp2.close()
        fc2.close()
        store2.close()

        self._run_worker(book_dir, ledger_db)
        store3 = BookStore.open_book(book_dir)
        try:
            self.assertEqual(store3.get_adopted_artifact("p1").content["content"], "第一单")
            self.assertEqual(store3.get_adopted_artifact("p2").content["content"], "加额后第二单")
            self.assertEqual(store3.recompute_summary()["settled_micros"], 550_000)
        finally:
            store3.close()
        self._assert_accounts_match_fake(book_dir, ledger_db, expected_fake_sends=2)


if __name__ == "__main__":
    unittest.main()
