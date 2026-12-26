"""一本账一道闸、双进程并发、只用点名连接，和新增工序的口子。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import (
    ConnectorRegistry,
    FakeConnector,
    FakeScriptStep,
    HandwrittenSamples,
)
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import PROCESS_REGISTRY, ParsedResponse, ProcessSpec, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


WORKER_CLI = REPO_ROOT / "tests" / "worker_cli.py"


def _wait_for_file(path: Path, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.01)
    return False


class TestGateAndConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("gate_")
        self.addCleanup(rmtree_safe, self.tmp_root)

    def test_two_processes_compete_for_last_budget_while_first_held(self) -> None:
        """剩额只够一次，假连接压住第一份回件时第二个进程申请，实收仅一次。"""
        book_dir = self.tmp_root / "book_budget_race"
        ledger_db = self.tmp_root / "fake_budget_race.sqlite3"
        entered_sig = self.tmp_root / "p1_entered.sig"
        release_sig = self.tmp_root / "p1_release.sig"

        store = BookStore.create_book(
            book_dir,
            book_id="bk_race1",
            title="抢最后一笔额度",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,  # 只够发一次（每单最高 1_000_000）
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        disp.create_work_order(order_id="o_a", round_no=1, process_name="whole", units=[WorkUnit("pa")], max_cost_micros=1_000_000)
        disp.create_work_order(order_id="o_b", round_no=1, process_name="whole", units=[WorkUnit("pb")], max_cost_micros=1_000_000)
        disp.close()
        store.close()

        # 假连接压着第一份回件不交，直到释放信号出现
        fake_conn.enqueue(
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.whole_good("pa", "先抢到额度的成果"),
                actual_cost_micros=900_000,
                entered_signal_path=str(entered_sig),
                release_signal_path=str(release_sig),
                hold_timeout_seconds=10.0,
                label="held_first",
            ),
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.whole_good("pb", "绝不该发出"),
                actual_cost_micros=900_000,
                label="must_not_send",
            ),
        )
        fake_conn.close()

        # 启动进程 1：领活占额并进入假连接被压住
        p1 = subprocess.Popen(
            [
                sys.executable,
                str(WORKER_CLI),
                "--book-dir",
                str(book_dir),
                "--ledger-db",
                str(ledger_db),
                "--mode",
                "claim_and_send",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertTrue(_wait_for_file(entered_sig, timeout=8.0), "进程 1 未在预期时间内到达假连接")

            # 在进程 1 的回件正被压着不交时，启动第二个独立进程申请发送
            p2 = subprocess.run(
                [
                    sys.executable,
                    str(WORKER_CLI),
                    "--book-dir",
                    str(book_dir),
                    "--ledger-db",
                    str(ledger_db),
                    "--mode",
                    "claim_and_send",
                ],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=True,
            )
            p2_out = json.loads(p2.stdout.strip())
            self.assertFalse(p2_out["claimed"])
        finally:
            release_sig.write_text("go", encoding="utf-8")
            try:
                stdout1, stderr1 = p1.communicate(timeout=10.0)
            except subprocess.TimeoutExpired:
                p1.kill()
                p1.wait(timeout=5.0)
                self.fail("进程 1 超时未退出，已按进程号回收")
            self.assertEqual(p1.returncode, 0, f"进程 1 异常：{stderr1}")

        # 独立核对假连接账本：正好只收到 1 次！
        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        reopened = BookStore.open_book(book_dir)
        try:
            reqs = reader.get_received_requests()
            self.assertEqual(len(reqs), 1)
            self.assertEqual(reqs[0]["order_id"], "o_a")
            self.assertEqual(reopened.recompute_summary()["settled_micros"], 900_000)
            self.assertEqual(reopened.get_adopted_artifact("pa").content["content"], "先抢到额度的成果")
            self.assertIsNone(reopened.get_adopted_artifact("pb"))
        finally:
            reader.close()
            reopened.close()

    def test_two_processes_claim_same_order_with_plenty_budget_sends_once(self) -> None:
        """两个进程同时领同一件活，额度充裕也只实际发送一次。"""
        book_dir = self.tmp_root / "book_same_order"
        ledger_db = self.tmp_root / "fake_same_order.sqlite3"
        entered_sig = self.tmp_root / "same_entered.sig"
        release_sig = self.tmp_root / "same_release.sig"

        store = BookStore.create_book(
            book_dir,
            book_id="bk_same",
            title="同活并发",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=50_000_000,  # 额度非常充裕
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        disp.create_work_order(order_id="o_only", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=500_000)
        disp.close()
        store.close()

        fake_conn.enqueue(
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p1", "只发一次的成果"),
                actual_cost_micros=220_000,
                entered_signal_path=str(entered_sig),
                release_signal_path=str(release_sig),
                hold_timeout_seconds=10.0,
            ),
        )
        fake_conn.close()

        p1 = subprocess.Popen(
            [
                sys.executable,
                str(WORKER_CLI),
                "--book-dir",
                str(book_dir),
                "--ledger-db",
                str(ledger_db),
                "--mode",
                "claim_and_send",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertTrue(_wait_for_file(entered_sig, timeout=8.0))
            # 使用统一续办入口 --mode step，同时验证存活并发进程不会被 mark_dead_in_flight 误杀
            p2 = subprocess.run(
                [
                    sys.executable,
                    str(WORKER_CLI),
                    "--book-dir",
                    str(book_dir),
                    "--ledger-db",
                    str(ledger_db),
                    "--mode",
                    "step",
                ],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=True,
            )
            self.assertEqual(json.loads(p2.stdout.strip())["sent_count"], 0)
        finally:
            release_sig.write_text("go", encoding="utf-8")
            try:
                _, stderr1 = p1.communicate(timeout=10.0)
            except subprocess.TimeoutExpired:
                p1.kill()
                p1.wait(timeout=5.0)
                self.fail("进程 1 超时未退出，已按进程号回收")
            self.assertEqual(p1.returncode, 0, stderr1)

        reader = FakeConnector("fake_main", ledger_db_path=ledger_db)
        try:
            self.assertEqual(reader.count_received_requests(), 1)
        finally:
            reader.close()

    def test_uncertain_budget_blocked_reissue_and_missing_cost_corrected_in_place(self) -> None:
        """不偷腾不明占额；缺用量先按最高费，查明原地更正不另开笔。"""
        now_box = [1000.0]
        book_dir = self.tmp_root / "book_cost"
        ledger_db = self.tmp_root / "fake_cost.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_cost",
            title="账目精度书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_200_000,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_db)
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=FoundationConfig(uncertain_wait_seconds=10.0),
            clock=lambda: now_box[0],
        )
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        # (a) 场景一：已受理但回件缺少用量/收费 -> 按最高 500_000 保守落账，查明实花 180_000 后原地更正不另开笔
        disp.create_work_order(order_id="o_est", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=500_000)
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_est",
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p1", "无用量回件"),
                actual_cost_micros=None,
                usage=None,
                delayed_resolved_cost_micros=None,  # 先查不到
            )
        )
        runner.run_until_idle()
        summary1 = store.recompute_summary()
        self.assertEqual(summary1["settled_micros"], 500_000)
        self.assertEqual(summary1["estimated_settled_micros"], 500_000)
        self.assertEqual(len(disp.list_attempts("o_est")), 1)

        # 后来查明实际收费 180_000 -> 更正原来那一笔，不另开新笔
        att_est = disp.list_attempts("o_est")[0]["attempt_id"]
        fake_conn.update_query_result(att_est, query_state="cost_resolved", final_cost_micros=180_000)
        runner.step()
        summary2 = store.recompute_summary()
        self.assertEqual(summary2["settled_micros"], 180_000)
        self.assertEqual(summary2["estimated_settled_micros"], 0)
        self.assertEqual(len(disp.list_attempts("o_est")), 1)  # 仍然只有原来那一笔！

        # (b) 场景二：当前剩余 1_020_000，开单最高 700_000，进入结果不明后剩 320_000 不够补发 700_000
        disp.create_work_order(order_id="o_un", round_no=2, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=700_000)
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o_un", status="no_response", query_state="unknown")
        )
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_un")["status"], "uncertain")
        self.assertEqual(store.recompute_summary()["uncertain_charged_micros"], 700_000)

        # 等到结果不明上限：绝不能把第一次的 700_000 偷偷腾给补发！补发被闸拦下，假连接对 o_un 仍只收到 1 次
        now_box[0] += 15.0
        runner.run_until_idle()
        self.assertEqual(len([r for r in fake_conn.get_received_requests() if r["order_id"] == "o_un"]), 1)
        self.assertEqual(store.get_book_meta()["run_state"], "paused")
        self.assertEqual(store.get_book_meta()["stop_reason"], "budget_exhausted")

    def test_only_selected_connector_used_no_failover_and_no_env_keys(self) -> None:
        """两条假连接只点名一条，不可用时停下说明绝不切另一条，不带环境变量假钥匙。"""
        book_dir = self.tmp_root / "book_two_conns"
        c_primary = FakeConnector("fake_primary", ledger_db_path=self.tmp_root / "c1.sqlite3")
        c_backup = FakeConnector("fake_backup", ledger_db_path=self.tmp_root / "c2.sqlite3")
        store = BookStore.create_book(
            book_dir,
            book_id="bk_conn",
            title="连接专一书",
            selected_connector_name="fake_primary",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        disp = BookDispatcher(
            store, ConnectorRegistry({"fake_primary": c_primary, "fake_backup": c_backup})
        )
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(c_primary.close)
        self.addCleanup(c_backup.close)
        self.addCleanup(disp.close)

        env_vars = {
            "OPENAI_API_KEY": "fake-env-value-openai-001",
            "DEEPSEEK_API_KEY": "fake-env-value-deepseek-002",
            "ANTHROPIC_API_KEY": "fake-env-value-anthropic-003",
            "DUMMY_EXTRA_KEY_FOR_TEST": "fake-env-value-extra-004",
        }
        saved_env = {k: os.environ.get(k) for k in env_vars}
        os.environ.update(env_vars)
        try:
            disp.create_work_order(order_id="o1", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=300_000)
            disp.create_work_order(order_id="o2", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=300_000)
            c_primary.enqueue(
                FakeScriptStep(match_order_id="o1", raw_text=HandwrittenSamples.whole_good("p1", "主连接成功"), actual_cost_micros=100_000),
                FakeScriptStep(
                    match_order_id="o2",
                    status="connector_unavailable",
                    error_code="invalid_key",
                    error_message="点名连接钥匙无效",
                ),
            )
            runner.run_until_idle()

            self.assertEqual(c_primary.count_received_requests(), 2)
            self.assertEqual(c_backup.count_received_requests(), 0)
            self.assertEqual(store.get_book_meta()["run_state"], "stopped")
            self.assertIn("connector_unavailable", store.get_book_meta()["stop_reason"])
            # 不可用放掉占额，o2 回到 pending 不扣钱
            self.assertEqual(disp.get_work_order("o2")["status"], "pending")
            self.assertEqual(store.recompute_summary()["committed_micros"], 100_000)
            # 核对实收请求绝不带任何假环境变量钥匙
            for req in c_primary.get_received_requests():
                serialized = json.dumps(req["request_payload"], ensure_ascii=False)
                for secret in env_vars.values():
                    self.assertNotIn(secret, serialized)
        finally:
            for k, old in saved_env.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old

    def test_thin_line_extensibility_new_process_reuses_gate_and_settlement(self) -> None:
        """新增带自定义字段/可选字段或新 response_kind 工序只需登记，不改闸和收场表。"""
        book_dir = self.tmp_root / "book_thin_ext"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_ext",
            title="口子验证书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        custom_registry = PROCESS_REGISTRY.clone()
        # 1. 带自定义字段名和 optional_entry_fields（如翻译报新名字）的工序
        custom_registry.register(
            ProcessSpec(
                name="thin_line_translate_v1",
                display_name="翻译扩展演示",
                response_kind="itemized",
                can_verify_completeness=True,
                splittable=True,
                top_level_fields=("kind", "items"),
                envelope_field="items",
                required_entry_fields=("seg_id", "zh_text"),
                optional_entry_fields=("new_names",),
                id_field="seg_id",
                content_field="zh_text",
            )
        )

        # 2. 使用 custom_validator 与全新 response_kind 的工序（验证 dispatch 通用落盘兜底不静默丢弃）
        def _seam_validator(raw_text: str, expected_units: list[WorkUnit], truncated: bool) -> ParsedResponse:
            data = json.loads(raw_text)
            uid = expected_units[0].unit_id
            return ParsedResponse(
                process_name="thin_line_seam_v1",
                is_complete_format=not truncated and data.get("seam_id") == uid,
                valid_items={uid: data} if data.get("seam_id") == uid else {},
            )

        custom_registry.register(
            ProcessSpec(
                name="thin_line_seam_v1",
                display_name="骑缝观察演示",
                response_kind="seam_decision",
                can_verify_completeness=False,
                splittable=False,
                top_level_fields=("seam_id", "joins"),
                envelope_field="joins",
                required_entry_fields=("seam_id", "joins"),
                custom_validator=_seam_validator,
            )
        )

        fake_conn = FakeConnector("fake_main", registry=custom_registry)
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            registry=custom_registry,
        )
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_ext",
            round_no=1,
            process_name="thin_line_translate_v1",
            units=[WorkUnit("t1"), WorkUnit("t2")],
            max_cost_micros=400_000,
        )
        disp.create_work_order(
            order_id="o_seam",
            round_no=1,
            process_name="thin_line_seam_v1",
            units=[WorkUnit("seam-1-2")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_ext",
                raw_text='{"kind":"itemized","items":[{"seg_id":"t1","wrong":"错字段"}]}',
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_ext",
                raw_text=custom_registry.build_valid_response_json(
                    "thin_line_translate_v1",
                    items=[
                        custom_registry.build_entry(
                            "thin_line_translate_v1",
                            unit_id="t1",
                            text="扩展译1",
                            extras={"new_names": ["梭罗"]},
                        ),
                        custom_registry.build_entry(
                            "thin_line_translate_v1",
                            unit_id="t2",
                            text="扩展译2",
                            extras={"new_names": []},
                        ),
                    ],
                ),
                actual_cost_micros=120_000,
            ),
            FakeScriptStep(
                match_order_id="o_seam",
                raw_text=json.dumps({"seam_id": "seam-1-2", "joins": [{"mode": "drop_hyphen"}]}, ensure_ascii=False),
                actual_cost_micros=80_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_ext")["status"], "completed")
        self.assertEqual(disp.get_work_order("o_seam")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 3)
        self.assertEqual(store.get_adopted_artifact("t1").content["zh_text"], "扩展译1")
        self.assertEqual(store.get_adopted_artifact("t1").content["new_names"], ["梭罗"])
        self.assertEqual(store.get_adopted_artifact("t2").content["zh_text"], "扩展译2")
        self.assertEqual(
            store.get_adopted_artifact("seam-1-2").content["joins"],
            [{"mode": "drop_hyphen"}],
        )

    def test_max_in_flight_orders_limit_enforced_across_processes(self) -> None:
        """同时在外派工单上限全工序共用：达到上限后拒绝新领活，交代一张后放行下一张。"""
        book_dir = self.tmp_root / "book_inflight"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_if",
            title="在外上限书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=FoundationConfig(max_in_flight_orders=2),
        )
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(order_id="o1", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=200_000)
        disp.create_work_order(order_id="o2", round_no=1, process_name="itemized", units=[WorkUnit("s1")], max_cost_micros=200_000)
        disp.create_work_order(order_id="o3", round_no=1, process_name="findings", units=[WorkUnit("s1")], max_cost_micros=200_000)

        c1 = disp.claim_next_attempt()
        c2 = disp.claim_next_attempt()
        c3_blocked = disp.claim_next_attempt()
        self.assertIsNotNone(c1)
        self.assertIsNotNone(c2)
        self.assertIsNone(c3_blocked)

        # 完成 c1 后，释放 1 个名额，第 3 张单立刻可以领出
        assert c1 is not None
        disp.execute_claimed_attempt(c1)
        c3_allowed = disp.claim_next_attempt()
        self.assertIsNotNone(c3_allowed)
        assert c3_allowed is not None
        self.assertEqual(c3_allowed.order_id, "o3")

    def test_stop_between_claim_and_execute_aborts_send_and_releases_budget(self) -> None:
        """领活后、真正发出前书被停止：放掉占额、单子回待派、假连接 0 次收到请求。"""
        book_dir = self.tmp_root / "book_stop_race"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_sr",
            title="发前停止测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_stop",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=400_000,
        )
        claimed = disp.claim_next_attempt()
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(disp.get_work_order("o_stop")["status"], "in_progress")
        self.assertEqual(store.recompute_summary()["committed_micros"], 400_000)

        # 领活之后、执行发送之前按下停止
        disp.stop_book("user_clicked_stop_midway")
        resp = disp.execute_claimed_attempt(claimed)

        self.assertEqual(resp.status, "not_accepted")
        self.assertEqual(fake_conn.count_received_requests(), 0)
        self.assertEqual(disp.get_work_order("o_stop")["status"], "pending")
        self.assertEqual(store.recompute_summary()["committed_micros"], 0)
        att = disp.list_attempts("o_stop")[0]
        self.assertEqual(att["accounting_state"], "released")

    def test_second_window_stops_between_request_construction_and_receipt(self) -> None:
        """连接已经拿到待发材料，但尚未实收。另窗停止生效必须取消、释放、不消耗假件。"""
        folder = self.tmp_root / "book_receipt_race"
        store = BookStore.create_book(folder, book_id="b", title="发前停",
                                      selected_connector_name="fake_main", selected_model="m",
                                      budget_limit_micros=500_000)
        other = BookStore.open_book(folder)
        stopper = BookDispatcher(other, ConnectorRegistry())
        self.addCleanup(store.close)
        self.addCleanup(other.close)
        self.addCleanup(stopper.close)

        class StopBeforeReceipt(FakeConnector):
            once = True

            def send(self, request):
                if self.once:
                    self.once = False
                    stopper.stop_book()
                return super().send(request)

        fake = StopBeforeReceipt("fake_main")
        fake.enqueue(FakeScriptStep(raw_text=HandwrittenSamples.whole_good("p", "原来的回件")))
        dispatcher = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}))
        self.addCleanup(fake.close)
        self.addCleanup(dispatcher.close)
        dispatcher.create_work_order(order_id="o", round_no=1, process_name="whole",
                                     units=[WorkUnit("p")], max_cost_micros=400_000)
        response = dispatcher.execute_claimed_attempt(dispatcher.claim_next_attempt())
        self.assertEqual(response.status, "not_accepted")
        self.assertEqual(response.error_code, "book_stopped")
        self.assertEqual(fake.count_received_requests(), 0)
        self.assertEqual(dispatcher.get_work_order("o")["status"], "pending")
        self.assertEqual(store.recompute_summary()["committed_micros"], 0)
        self.assertEqual(dispatcher.list_attempts("o")[0]["accounting_state"], "released")
        dispatcher.resume_book()
        dispatcher.execute_claimed_attempt(dispatcher.claim_next_attempt())
        self.assertEqual(fake.count_received_requests(), 1)
        self.assertEqual(store.get_adopted_artifact("p").content["content"], "原来的回件")

    def test_send_exception_strips_local_paths_from_sqlite_file(self) -> None:
        """发送抛含本机路径的异常时，库文件里只存异常类别与去路径说明。"""
        from xinyiju.connector import ConnectorQueryResult, ConnectorRequest, ConnectorResponse, ModelConnector

        bs = chr(92)
        secret_win_path = chr(68) + ":" + bs + "SecretUserDir" + bs + "local_book.sqlite3"
        secret_unc_path = bs + bs + "MyNasHost" + bs + "PrivateShare" + bs + "key.txt"
        secret_tilde_path = "~" + "/" + "secret_cfg" + "/" + "token.json"

        class _BoomConnector(ModelConnector):
            @property
            def name(self) -> str:
                return "boom_conn"

            def send(self, request: ConnectorRequest) -> ConnectorResponse:
                raise RuntimeError(
                    f"读取失败 {secret_win_path} 与 {secret_unc_path} 及 {secret_tilde_path}"
                )

            def query(self, attempt_id: str, provider_request_id: str | None = None) -> ConnectorQueryResult:
                return ConnectorQueryResult(attempt_id=attempt_id, state="unknown")

        book_dir = self.tmp_root / "book_err_path"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_ep",
            title="异常去路径书",
            selected_connector_name="boom_conn",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,
        )
        disp = BookDispatcher(store, ConnectorRegistry({"boom_conn": _BoomConnector()}))
        self.addCleanup(store.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_boom",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=200_000,
        )
        claimed = disp.claim_next_attempt()
        assert claimed is not None
        disp.execute_claimed_attempt(claimed)

        row = store.conn.execute(
            "SELECT error_detail FROM send_attempts WHERE order_id = 'o_boom'"
        ).fetchone()
        assert row is not None
        err_detail = row["error_detail"]
        self.assertIn("RuntimeError", err_detail)
        self.assertNotIn(secret_win_path, err_detail)
        self.assertNotIn(secret_unc_path, err_detail)
        self.assertNotIn(secret_tilde_path, err_detail)

        # checkpoint 后直接查 book.sqlite3 库文件原始字节
        store.checkpoint()
        db_bytes = (book_dir / "book.sqlite3").read_bytes()
        self.assertNotIn(secret_win_path.encode("utf-8"), db_bytes)
        self.assertNotIn(secret_unc_path.encode("utf-8"), db_bytes)
        self.assertNotIn(secret_tilde_path.encode("utf-8"), db_bytes)

    def test_stopped_book_does_not_query_connector_until_resumed(self) -> None:
        """全书停着时续办连查询也不发；读者继续后才查连接并完成对账。"""
        book_dir = self.tmp_root / "book_stop_no_query"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_snq",
            title="停着不查询书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=2_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_q",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                status="no_response",
                query_state="completed",
                query_raw_text=HandwrittenSamples.whole_good("p1", "继续后查明办结"),
                query_cost_micros=120_000,
            )
        )
        # 发出进入结果不明
        runner.step()
        self.assertEqual(disp.get_work_order("o_q")["status"], "uncertain")
        self.assertEqual(fake_conn.count_queries(), 0)

        # 按停止后多次续办：绝不向连接发 query
        disp.stop_book("user_stop")
        runner.step()
        runner.run_until_idle()
        self.assertEqual(fake_conn.count_queries(), 0)
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(disp.get_work_order("o_q")["status"], "uncertain")

        # 读者继续后才发出查询并完成
        disp.resume_book()
        runner.run_until_idle()
        self.assertGreaterEqual(fake_conn.count_queries(), 1)
        self.assertEqual(disp.get_work_order("o_q")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p1").content["content"], "继续后查明办结")

    def test_reissue_aborted_before_send_restores_uncertain_and_adopts_original_reply(self) -> None:
        """补发领活后发前按停止取消时，恢复原结果不明发送的未替代标记并回到结果不明，继续后正常采用原回件不另花钱补发。"""
        now_box = [1_700_000_000.0]

        def clock() -> float:
            return now_box[0]

        book_dir = self.tmp_root / "book_reissue_abort"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_ra",
            title="补发发前取消恢复书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=2_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=FoundationConfig(uncertain_wait_seconds=60.0),
            clock=clock,
        )
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_ra",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                status="no_response",
                query_state="completed",
                query_raw_text=HandwrittenSamples.whole_good("p1", "原发送真回件正常采用"),
                query_cost_micros=110_000,
            )
        )

        # 1. 首次发出进入结果不明
        first_claim = disp.claim_next_attempt()
        self.assertIsNotNone(first_claim)
        assert first_claim is not None
        disp.execute_claimed_attempt(first_claim)
        self.assertEqual(disp.get_work_order("o_ra")["status"], "uncertain")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        orig_att = disp.list_attempts("o_ra")[0]
        self.assertEqual(orig_att["is_superseded"], 0)

        # 2. 推进时间到补发窗口，领出补发（此时原发送被暂标为 is_superseded=1）
        now_box[0] += 120.0
        reissue_claim = disp.claim_next_attempt()
        self.assertIsNotNone(reissue_claim)
        assert reissue_claim is not None
        self.assertEqual(reissue_claim.attempt_reason, "reissue")
        self.assertEqual(reissue_claim.superseded_attempt_id, orig_att["attempt_id"])
        self.assertEqual(disp.list_attempts("o_ra")[0]["is_superseded"], 1)
        self.assertEqual(disp.get_work_order("o_ra")["status"], "in_progress")

        # 3. 补发真正发出前按停止并执行取消：原发送恢复 is_superseded=0，单子回到 uncertain，补发未发出且占额释放
        disp.stop_book("user_stop_before_reissue_send")
        resp = disp.execute_claimed_attempt(reissue_claim)
        self.assertEqual(resp.status, "not_accepted")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(disp.get_work_order("o_ra")["status"], "uncertain")
        attempts_after_abort = disp.list_attempts("o_ra")
        self.assertEqual(attempts_after_abort[0]["is_superseded"], 0)
        self.assertEqual(attempts_after_abort[1]["accounting_state"], "released")
        self.assertEqual(store.recompute_summary()["committed_micros"], 300_000)

        # 4. 读者继续后，原发送的真回件被直接采用并结账，不再另花钱补发一次
        disp.resume_book()
        runner.run_until_idle()
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(disp.get_work_order("o_ra")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p1").content["content"], "原发送真回件正常采用")
        self.assertEqual(store.recompute_summary()["committed_micros"], 110_000)


if __name__ == "__main__":
    unittest.main()
