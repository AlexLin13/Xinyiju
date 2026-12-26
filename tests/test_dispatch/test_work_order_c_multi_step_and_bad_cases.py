"""坏件收场表、多步派工、成果分种类、疑问存全。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, plain_segment, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore, StorageError

FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "work_order_c"


class MutableClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class TestWorkOrderCMultiStepAndBadCases(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("woc_disp_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _make_env(
        self,
        name: str,
        *,
        budget_limit_micros: int = 10_000_000,
        config: FoundationConfig | None = None,
        clock: MutableClock | None = None,
        ledger_file: bool = False,
    ) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner, Path, Path | None]:
        book_dir = self.tmp_root / name
        ledger_path = (self.tmp_root / f"{name}_ledger.sqlite3") if ledger_file else None
        store = BookStore.create_book(
            book_dir,
            book_id=name,
            title=f"测试书-{name}",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=budget_limit_micros,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_path)
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=config or FoundationConfig(uncertain_wait_seconds=10.0),
            clock=clock,
        )
        runner = BookRunner(disp)
        return store, fake_conn, disp, runner, book_dir, ledger_path

    # --- 一张单分两步 ---

    def test_two_step_proofread_normal_materials_and_different_step_costs(self) -> None:
        """对校正常两步：假连接实收 2 次，第 1 次无底本，第 2 次含完整原页+第 1 步回件+底本；两步不同最高费用各按自己占额。"""
        store, fake_conn, disp, runner, _, _ = self._make_env("pr_two_step", budget_limit_micros=1_000_000)
        try:
            step1_raw = (FIXTURE_ROOT / "good" / "proofread_step1_real_run01_S00124.json").read_text(
                encoding="utf-8"
            )
            step2_raw = (FIXTURE_ROOT / "good" / "proofread_p1_typo_doubt.json").read_text(
                encoding="utf-8"
            )
            disp.create_work_order(
                order_id="pr_p1",
                round_no=1,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=300_000,
                step_max_costs_micros=[100_000, 300_000],
                step_materials={
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {
                        "draft_segments": [
                            {"segment_id": "U0001", "text": "seg 1"},
                            {"segment_id": "U0002", "text": "seg 2"},
                            {"segment_id": "U0003", "text": "like a good Mussulman and fatelist"},
                        ],
                        "skipped_blocks": ["p1:b1"],
                    },
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=step1_raw, actual_cost_micros=40_000),
                FakeScriptStep(status="ok", raw_text=step2_raw, actual_cost_micros=90_000),
            )

            # 走完第 1 步：中间回件留底、结清第 1 笔钱、单子回 pending 且 current_step=2，不算成果、不算办结
            runner.step()
            order_mid = disp.get_work_order("pr_p1")
            self.assertEqual(order_mid["status"], "pending")
            self.assertEqual(order_mid["current_step"], 2)
            self.assertEqual(len(order_mid["step_history"]), 1)
            self.assertEqual(order_mid["step_history"][0]["payload"]["status"], "已看完")
            self.assertIsNone(store.get_adopted_artifact("pr_p1", artifact_kind="proofread_doubts"))
            self.assertEqual(store.recompute_summary()["settled_micros"], 40_000)

            # 走完第 2 步
            runner.step()
            order_end = disp.get_work_order("pr_p1")
            self.assertEqual(order_end["status"], "completed")
            self.assertEqual(fake_conn.count_received_requests(), 2)

            reqs = fake_conn.get_received_requests()
            self.assertEqual(reqs[0]["step_no"], 1)
            self.assertEqual(reqs[0]["attempt_reason"], "initial")
            self.assertIn("page_images", reqs[0]["step_context"])
            self.assertNotIn("draft_segments", reqs[0]["step_context"])
            self.assertNotIn("previous_steps", reqs[0]["step_context"])

            self.assertEqual(reqs[1]["step_no"], 2)
            self.assertEqual(reqs[1]["attempt_reason"], "initial")
            self.assertEqual(reqs[1]["step_context"]["page_images"], ["p1.png", "p2.png"])
            self.assertEqual(
                [s["segment_id"] for s in reqs[1]["step_context"]["draft_segments"]],
                ["U0001", "U0002", "U0003"],
            )
            self.assertEqual(reqs[1]["step_context"]["previous_steps"][0]["payload"]["status"], "已看完")

            # 核对两步各自按不同最高费用占额、总账实花 130_000
            atts = disp.list_attempts("pr_p1")
            self.assertEqual([a["step_no"] for a in atts], [1, 2])
            self.assertEqual([a["reserved_max_cost_micros"] for a in atts], [100_000, 300_000])
            self.assertEqual(store.recompute_summary()["settled_micros"], 130_000)
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_two_step_transcribe_zoom_and_second_zoom_rejected_as_format_error(self) -> None:
        """照录要求放大正常 2 次完成，第 2 步含原整页+半章清单+局部图；第 2 步再要求放大按形式坏件办。"""
        store, fake_conn, disp, runner, _, _ = self._make_env("tr_zoom")
        try:
            p1_good = (FIXTURE_ROOT / "good" / "transcribe_p1.json").read_text(encoding="utf-8")
            zoom_req = json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.2, "x2": 0.8, "y2": 0.5, "reason": "小字不清"},
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            )
            stamps = [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail"}]
            disp.create_work_order(
                order_id="tr_p1",
                round_no=1,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=200_000,
                step_materials={
                    "step1": {"full_page": "p1.png", "expected_stamps": stamps},
                },
            )
            # 1. 第 1 步交放大请求（不查落印）-> 补局部图 -> 第 2 步又要求放大（形式坏件）-> 带毛病再派第 2 步交合格照录
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=zoom_req, actual_cost_micros=20_000),
                FakeScriptStep(status="ok", raw_text=zoom_req, actual_cost_micros=20_000),
                FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=30_000),
            )
            runner.step()
            self.assertEqual(disp.get_work_order("tr_p1")["current_step"], 2)
            disp.supply_step_materials("tr_p1", 2, {"zoom_crop": "p1_crop.png"})
            runner.run_until_idle()

            self.assertEqual(disp.get_work_order("tr_p1")["status"], "completed")
            reqs = fake_conn.get_received_requests()
            self.assertEqual(len(reqs), 3)
            self.assertEqual([(r["step_no"], r["attempt_reason"]) for r in reqs], [
                (1, "initial"),
                (2, "initial"),
                (2, "retry_with_feedback"),
            ])
            # 第 2 步上下文包含原整页、半章清单、第 1 步放大请求与局部图
            self.assertEqual(reqs[1]["step_context"]["full_page"], "p1.png")
            self.assertEqual(reqs[1]["step_context"]["expected_stamps"], stamps)
            self.assertEqual(reqs[1]["step_context"]["zoom_crop"], "p1_crop.png")
            self.assertIn("只许放大一次", reqs[2]["feedback"])

            # 正常 2 次走完对照（按先收回件 -> 再补局部图 -> 再发第二步真实先后）
            disp.create_work_order(
                order_id="tr_p1_clean",
                round_no=2,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=200_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": stamps}},
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=zoom_req, actual_cost_micros=20_000),
                FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=30_000),
            )
            runner.step()
            disp.supply_step_materials("tr_p1_clean", 2, {"zoom_crop": "p1_clean_crop.png"})
            runner.run_until_idle()
            clean_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "tr_p1_clean"]
            self.assertEqual(len(clean_reqs), 2)
            self.assertEqual(clean_reqs[0]["step_context"]["full_page"], "p1.png")
            self.assertEqual(clean_reqs[0]["step_context"]["expected_stamps"], stamps)
            self.assertNotIn("zoom_crop", clean_reqs[0]["step_context"])
            self.assertEqual(clean_reqs[1]["step_context"]["full_page"], "p1.png")
            self.assertEqual(clean_reqs[1]["step_context"]["zoom_crop"], "p1_clean_crop.png")
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_two_step_shared_retry_and_reissue_quotas_and_feedback_cleared(self) -> None:
        """第 1 步用掉再派/补发，第 2 步不再派/不再补发；进入第 2 步清掉第 1 步毛病说明。"""
        clock = MutableClock(1000.0)
        store, fake_conn, disp, runner, _, _ = self._make_env(
            "quota_shared",
            config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
            clock=clock,
        )
        try:
            step1_ok = json.dumps({"status": "已看完", "notes": "ok"}, ensure_ascii=False)
            step2_bad_step1 = json.dumps({"status": "已看完", "notes": "又回已看完"}, ensure_ascii=False)
            step1_bad_step2 = json.dumps({"doubts": []}, ensure_ascii=False)

            pr_mat = {
                "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                "step2": {"draft_segments": [{"segment_id": "U0001", "text": "t1"}], "skipped_blocks": []},
            }
            # 场景 A：第 1 步先坏件（交了第二步格式）-> 带毛病再派第 1 步成功 -> 第 2 步无毛病说明；第 2 步又坏件（回已看完）-> 再派机会已用完，直接 failed！
            disp.create_work_order(
                order_id="pr_retry_exhaust",
                round_no=1,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials=pr_mat,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=step1_bad_step2, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=step2_bad_step1, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("pr_retry_exhaust")["status"], "failed")
            reqs_a = [r for r in fake_conn.get_received_requests() if r["order_id"] == "pr_retry_exhaust"]
            self.assertEqual([(r["step_no"], r["attempt_reason"]) for r in reqs_a], [
                (1, "initial"),
                (1, "retry_with_feedback"),
                (2, "initial"),
            ])
            # 第 2 步首次发送绝不带第 1 步的毛病说明
            self.assertIsNotNone(reqs_a[1]["feedback"])
            self.assertIsNone(reqs_a[2]["feedback"])

            # 场景 B：第 1 步无回音 -> 等上限补发第 1 步成功（用掉整单补发机会）-> 第 2 步又无回音 -> 等上限不再补发，直接 failed！
            disp.create_work_order(
                order_id="pr_reissue_exhaust",
                round_no=2,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials=pr_mat,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="no_response", query_state="unknown"),
                FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=10_000),
                FakeScriptStep(status="no_response", query_state="unknown"),
            )
            runner.step()  # 第 1 步发 -> uncertain
            clock.advance(15.0)
            runner.step()  # 补发第 1 步 -> ok，进入第 2 步 pending
            self.assertEqual(disp.get_work_order("pr_reissue_exhaust")["current_step"], 2)
            self.assertEqual(disp.get_work_order("pr_reissue_exhaust")["reissue_used"], 1)

            runner.step()  # 第 2 步发 -> uncertain
            clock.advance(15.0)
            runner.step()  # 第 2 步等待超时，整单补发已用完 -> 直接 failed，不发第 4 次请求
            self.assertEqual(disp.get_work_order("pr_reissue_exhaust")["status"], "failed")
            reqs_b = [r for r in fake_conn.get_received_requests() if r["order_id"] == "pr_reissue_exhaust"]
            self.assertEqual([(r["step_no"], r["attempt_reason"]) for r in reqs_b], [
                (1, "initial"),
                (1, "reissue"),
                (2, "initial"),
            ])
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_two_step_budget_stop_and_crash_between_steps(self) -> None:
        """额度只够第 1 步拦第 2 步；两步之间按停止不发第 2 步；两步之间真实强杀重启不重发第 1 步。"""
        step1_ok = json.dumps({"status": "已看完", "notes": "ok"}, ensure_ascii=False)
        step2_ok = json.dumps({"doubts": []}, ensure_ascii=False)

        pr_mat = {
            "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
            "step2": {"draft_segments": [{"segment_id": "U0001", "text": "t1"}], "skipped_blocks": []},
        }
        # 1. 额度只够第 1 步（预算 150_000，第 1 步最高 100_000 实花 80_000，剩 70_000 不够第 2 步最高 100_000）
        store1, fake1, disp1, runner1, _, _ = self._make_env("budget_step2", budget_limit_micros=150_000)
        try:
            disp1.create_work_order(
                order_id="pr_b",
                round_no=1,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials=pr_mat,
            )
            fake1.enqueue(FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=80_000))
            runner1.run_until_idle()
            self.assertEqual(fake1.count_received_requests(), 1)
            self.assertEqual(disp1.get_work_order("pr_b")["current_step"], 2)
            self.assertEqual(store1.get_book_meta()["run_state"], "paused")
            self.assertEqual(store1.get_book_meta()["stop_reason"], "budget_exhausted")
        finally:
            disp1.close()
            fake1.close()
            store1.close()

        # 2. 两步之间按停止，第 2 步不发
        store2, fake2, disp2, runner2, _, _ = self._make_env("stop_between")
        try:
            disp2.create_work_order(
                order_id="pr_s",
                round_no=1,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials=pr_mat,
            )
            fake2.enqueue(
                FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=step2_ok, actual_cost_micros=10_000),
            )
            runner2.step()
            self.assertEqual(disp2.get_work_order("pr_s")["current_step"], 2)
            disp2.stop_book("user_stop_between_steps")
            runner2.run_until_idle()
            self.assertEqual(fake2.count_received_requests(), 1)
            self.assertEqual(disp2.get_work_order("pr_s")["status"], "pending")
        finally:
            disp2.close()
            fake2.close()
            store2.close()

        # 3. 第一步收下以后、第二步发出以前真实子进程强杀，重启接着办第 2 步，第 1 步不重发
        store3, fake3, disp3, _, book_dir3, ledger_path3 = self._make_env("crash_between", ledger_file=True)
        assert ledger_path3 is not None
        disp3.create_work_order(
            order_id="pr_crash",
            round_no=1,
            process_name="proofread",
            units=[WorkUnit("p1")],
            max_cost_micros=100_000,
            step_materials=pr_mat,
        )
        fake3.enqueue(
            FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=10_000),
            FakeScriptStep(status="ok", raw_text=step2_ok, actual_cost_micros=15_000),
        )
        disp3.close()
        fake3.close()
        store3.close()

        child_code = (
            "import os, sys\n"
            "from xinyiju.connector import ConnectorRegistry, FakeConnector\n"
            "from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig\n"
            "from xinyiju.resume import BookRunner\n"
            "from xinyiju.storage import BookStore\n"
            "store = BookStore.open_book(sys.argv[1])\n"
            "fc = FakeConnector('fake_main', ledger_db_path=sys.argv[2])\n"
            "disp = BookDispatcher(store, ConnectorRegistry({'fake_main': fc}), "
            "fault_injector=FaultInjectionConfig(point='after_one_send_completed', on_trigger=lambda _: os._exit(99)))\n"
            "BookRunner(disp).run_until_idle()\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-c", child_code, str(book_dir3), str(ledger_path3)],
            env=env,
            capture_output=True,
            timeout=15.0,
        )
        self.assertEqual(proc.returncode, 99)

        # 重启续办
        reopened = BookStore.open_book(book_dir3)
        fc_after = FakeConnector("fake_main", ledger_db_path=ledger_path3)
        disp_after = BookDispatcher(reopened, ConnectorRegistry({"fake_main": fc_after}))
        try:
            self.assertEqual(disp_after.get_work_order("pr_crash")["current_step"], 2)
            self.assertEqual(fc_after.count_received_requests(), 1)
            BookRunner(disp_after).run_until_idle()
            self.assertEqual(disp_after.get_work_order("pr_crash")["status"], "completed")
            reqs = fc_after.get_received_requests()
            self.assertEqual(len(reqs), 2)
            self.assertEqual([r["step_no"] for r in reqs], [1, 2])
            self.assertEqual(reopened.recompute_summary()["settled_micros"], 25_000)
        finally:
            disp_after.close()
            fc_after.close()
            reopened.close()

    # --- 成果不相顶 ---

    def test_artifacts_separated_by_kind_and_review_merged_decision_stored_once(self) -> None:
        """同段号原文与译文互不相顶，各自换版/退回/记依据/导出独立；尚缺清单照样扣减；复看合交只存一条决定。"""
        store, fake_conn, disp, runner, _, _ = self._make_env("art_kinds")
        try:
            orig_v1 = store.save_and_adopt_artifact(
                artifact_id="U0001",
                artifact_kind="segment",
                content=plain_segment("U0001", "原文第一版"),
                reason="orig_v1",
            )
            orig_v2 = store.save_and_adopt_artifact(
                artifact_id="U0001",
                artifact_kind="segment",
                content=plain_segment("U0001", "原文第二版"),
                reason="orig_v2",
            )

            # 翻译同一段号 U0001 和 U0002（先交 U0001，漏交 U0002，再补 U0002 验证尚缺清单按原对象号扣减）
            disp.create_work_order(
                order_id="tr_1",
                round_no=1,
                process_name="translate",
                units=[
                    WorkUnit("U0001", payload={"source_text": "原文第二版"}),
                    WorkUnit("U0002", payload={"source_text": "第二段原文"}),
                ],
                max_cost_micros=100_000,
                basis_artifact_keys=[("segment", "U0001")],
            )
            part1 = json.dumps(
                {"segments": [{"segment_id": "U0001", "translation": "译文第一版", "new_names": []}]},
                ensure_ascii=False,
            )
            part2 = json.dumps(
                {"segments": [{"segment_id": "U0002", "translation": "第二段译文", "new_names": []}]},
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=part1, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=part2, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("tr_1")["status"], "completed")
            # 第二次补发只派了尚缺的 U0002，没有重复派 U0001
            reqs = fake_conn.get_received_requests()
            self.assertEqual([u["unit_id"] for u in reqs[1]["sent_units"]], ["U0002"])

            # 原文与译文都在；给译文再添一版再退回，原文不受任何影响
            zh_v1 = store.get_adopted_artifact("U0001", artifact_kind="translation")
            self.assertIsNotNone(zh_v1)
            assert zh_v1 is not None
            zh_v2 = store.save_and_adopt_artifact(
                artifact_id="U0001",
                artifact_kind="translation",
                content={"segment_id": "U0001", "translation": "译文第二版", "new_names": []},
                reason="zh_v2",
            )
            store.rollback_adopted_version("U0001", zh_v1.version_id, artifact_kind="translation")
            self.assertEqual(
                store.get_adopted_artifact("U0001", artifact_kind="translation").content["translation"],
                "译文第一版",
            )
            self.assertEqual(
                store.get_adopted_artifact("U0001", artifact_kind="segment").content["text"],
                "原文第二版",
            )
            # 退回原文不影响译文
            store.rollback_adopted_version("U0001", orig_v1, artifact_kind="segment")
            self.assertEqual(
                store.get_adopted_artifact("U0001", artifact_kind="segment").content["text"],
                "原文第一版",
            )
            self.assertEqual(
                store.get_adopted_artifact("U0001", artifact_kind="translation").content["translation"],
                "译文第一版",
            )
            # 不指明种类查同号多种类应明确报错，不静默混淆
            with self.assertRaises(StorageError):
                store.get_adopted_artifact("U0001")

            # 记依据与导出均保留两种类（依据分两栏存成列表，不拼串）
            with store.immediate_transaction() as conn:
                snap_basis = store.snapshot_basis_versions(conn)
            basis_pairs = {
                (item["artifact_kind"], item["artifact_id"])
                for item in snap_basis["adopted_artifacts"]
            }
            self.assertIn(("segment", "U0001"), basis_pairs)
            self.assertIn(("translation", "U0001"), basis_pairs)
            exported = json.loads(store.export_canonical_snapshot().decode("utf-8"))
            adopted_keys = {(x["artifact_kind"], x["artifact_id"]) for x in exported["adopted_versions"]}
            self.assertIn(("segment", "U0001"), adopted_keys)
            self.assertIn(("translation", "U0001"), adopted_keys)

            # 一条复看结论管两个疑问号 ["Q1", "Q2"] -> 只存 1 条决定
            rr_raw = (FIXTURE_ROOT / "good" / "reading_review_fix_typo.json").read_text(encoding="utf-8")
            disp.create_work_order(
                order_id="rr_1",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "拼写疑误"}),
                    WorkUnit("Q2", payload={"issue": "拼写疑误"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U0003", "text": "like a good Mussulman and fatelist"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(FakeScriptStep(status="ok", raw_text=rr_raw, actual_cost_micros=10_000))
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_1")["status"], "completed")
            rr_arts = store.list_adopted_artifacts(artifact_kind="reading_review")
            self.assertEqual(len(rr_arts), 1)
            only_dec = next(iter(rr_arts.values()))
            self.assertEqual(only_dec.content["doubt_ids"], ["Q1", "Q2"])
            self.assertEqual(only_dec.content["action"], "改字")
            self.assertGreater(zh_v2, 0)
            self.assertGreater(orig_v2, 0)
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 疑问不丢字段 ---

    def test_findings_preserve_all_fields_across_reopen_salvage_summary_and_export(self) -> None:
        """对校、校对全部字段存下、关掉重开、汇总、导出都一致；断件留下的也完整；同段同文异引文两条都在。"""
        store, fake_conn, disp, runner, book_dir, _ = self._make_env("findings_full")
        step1_ok = json.dumps({"status": "已看完", "notes": "ok"}, ensure_ascii=False)
        # 对校第 2 步先截断留下一条疑问，再重派交出同段文字相同但引文不同的另一条疑问
        trunc_step2 = (
            '{"doubts":[{"segment_id":"U0003","quote":"alpha quote","position":"这段之内",'
            '"issue":"同文字疑问","evidence":"原页第 2 行"},{"segment_id":"U0003","quote":"半截'
        )
        full_step2 = json.dumps(
            {
                "doubts": [
                    {
                        "segment_id": "U0003",
                        "quote": "beta quote",
                        "position": "这段之内",
                        "issue": "同文字疑问",
                        "evidence": "原页第 5 行",
                    },
                    {
                        "segment_id": "__START__",
                        "quote": "",
                        "position": "这段之后",
                        "issue": "整页漏读首段",
                        "evidence": "原页顶部有一段",
                    },
                ]
            },
            ensure_ascii=False,
        )
        disp.create_work_order(
            order_id="pr_full",
            round_no=1,
            process_name="proofread",
            units=[WorkUnit("p1")],
            max_cost_micros=100_000,
            step_materials={
                "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                "step2": {
                    "draft_segments": [{"segment_id": "U0003", "text": "alpha quote ... beta quote"}],
                    "skipped_blocks": [],
                },
            },
        )
        fake_conn.enqueue(
            FakeScriptStep(status="ok", raw_text=step1_ok, actual_cost_micros=10_000),
            FakeScriptStep(status="ok", raw_text=trunc_step2, truncated=True, actual_cost_micros=10_000),
            FakeScriptStep(status="ok", raw_text=full_step2, actual_cost_micros=10_000),
        )
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("pr_full")["status"], "completed")

        # 校对整单两条疑问，重开后两条都在。断件拆分的另有一条单考
        ce_raw = (FIXTURE_ROOT / "good" / "copyedit_sample.json").read_text(encoding="utf-8")
        ce_expected_full = json.loads(ce_raw)["doubts"]
        disp.create_work_order(
            order_id="ce_full",
            round_no=2,
            process_name="copyedit",
            units=[
                WorkUnit("U0001", payload={"source_text": "s1", "translation": "重演自己曾做过的事"}),
                WorkUnit("U0002", payload={"source_text": "s2", "translation": "t2"}),
            ],
            max_cost_micros=100_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(status="ok", raw_text=ce_raw, actual_cost_micros=10_000),
        )
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("ce_full")["status"], "completed")
        self.assertEqual(
            len([r for r in fake_conn.get_received_requests() if r["order_id"] == "ce_full"]),
            1,
        )

        disp.close()
        fake_conn.close()
        store.close()

        expected_pr_payloads = [
            {
                "segment_id": "U0003",
                "quote": "alpha quote",
                "position": "这段之内",
                "issue": "同文字疑问",
                "evidence": "原页第 2 行",
            },
            {
                "segment_id": "U0003",
                "quote": "beta quote",
                "position": "这段之内",
                "issue": "同文字疑问",
                "evidence": "原页第 5 行",
            },
            {
                "segment_id": "__START__",
                "quote": "",
                "position": "这段之后",
                "issue": "整页漏读首段",
                "evidence": "原页顶部有一段",
            },
        ]

        # 关掉重开后，在 list_findings、汇总成果、规范快照导出每一处逐字段比对
        reopened = BookStore.open_book(book_dir)
        disp2 = BookDispatcher(reopened, ConnectorRegistry({"fake_main": FakeConnector("fake_main")}))
        try:
            pr_rows = disp2.list_findings("pr_full")
            self.assertEqual([r["payload"] for r in pr_rows], expected_pr_payloads)
            self.assertEqual([r["is_salvaged"] for r in pr_rows], [True, False, False])
            self.assertTrue(all(r["adopted"] for r in pr_rows))

            pr_art = reopened.get_adopted_artifact("pr_full", artifact_kind="proofread_doubts")
            self.assertIsNotNone(pr_art)
            assert pr_art is not None
            pr_fields = ("segment_id", "quote", "position", "issue", "evidence")
            self.assertEqual(
                [{k: f[k] for k in pr_fields} for f in pr_art.content["findings"]],
                expected_pr_payloads,
            )
            self.assertEqual(
                [f["from_salvaged"] for f in pr_art.content["findings"]],
                [True, False, False],
            )

            ce_rows = disp2.list_findings("ce_full")
            self.assertEqual([r["payload"] for r in ce_rows], ce_expected_full)
            self.assertEqual([r["is_salvaged"] for r in ce_rows], [False, False])
            self.assertTrue(all(r["adopted"] for r in ce_rows))

            ce_art = reopened.get_adopted_artifact("ce_full", artifact_kind="copyedit_doubts")
            self.assertIsNotNone(ce_art)
            assert ce_art is not None
            ce_fields = ("segment_id", "quote", "issue")
            self.assertEqual(
                [{k: f[k] for k in ce_fields} for f in ce_art.content["findings"]],
                ce_expected_full,
            )
            self.assertEqual(
                [f["from_salvaged"] for f in ce_art.content["findings"]],
                [False, False],
            )

            snap = json.loads(reopened.export_canonical_snapshot().decode("utf-8"))
            snap_pr = [f for f in snap["findings_records"] if f["order_id"] == "pr_full"]
            self.assertEqual([f["payload"] for f in snap_pr], expected_pr_payloads)
            self.assertEqual([f["is_salvaged"] for f in snap_pr], [1, 0, 0])

            snap_ce = [f for f in snap["findings_records"] if f["order_id"] == "ce_full"]
            self.assertEqual([f["payload"] for f in snap_ce], ce_expected_full)
            self.assertEqual([f["is_salvaged"] for f in snap_ce], [0, 0])
        finally:
            disp2.close()
            reopened.close()

    def test_copyedit_truncated_salvage_and_split_preserves_all_fields_after_reopen(self) -> None:
        """独立考校对断件留下一条 + 拆成两份各交一条，关掉重开后在 list_findings、分份汇总与快照导出逐字段比对。"""
        store, fake_conn, disp, runner, book_dir, _ = self._make_env("copyedit_split_fields")
        ce_trunc = (
            '{"doubts":[{"segment_id":"U0001","quote":"断件引文","issue":"断件留下的校对疑问"},'
            '{"segment_id":"U0002","quote":"截断到一半'
        )
        ce_raw = (FIXTURE_ROOT / "good" / "copyedit_sample.json").read_text(encoding="utf-8")
        ce_expected_full = json.loads(ce_raw)["doubts"]
        ce_part0 = json.dumps({"doubts": [ce_expected_full[0]]}, ensure_ascii=False)
        ce_part1 = json.dumps({"doubts": [ce_expected_full[1]]}, ensure_ascii=False)

        disp.create_work_order(
            order_id="ce_split",
            round_no=1,
            process_name="copyedit",
            units=[
                WorkUnit("U0001", payload={"source_text": "s1", "translation": "重演自己曾做过的事"}),
                WorkUnit("U0002", payload={"source_text": "s2", "translation": "t2"}),
            ],
            max_cost_micros=100_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(status="ok", raw_text=ce_trunc, truncated=True, actual_cost_micros=10_000),
            FakeScriptStep(status="ok", raw_text=ce_part0, actual_cost_micros=10_000),
            FakeScriptStep(status="ok", raw_text=ce_part1, actual_cost_micros=10_000),
        )
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("ce_split")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 3)

        disp.close()
        fake_conn.close()
        store.close()

        expected_ce_payloads = [
            {"segment_id": "U0001", "quote": "断件引文", "issue": "断件留下的校对疑问"},
            ce_expected_full[0],
            ce_expected_full[1],
        ]

        reopened = BookStore.open_book(book_dir)
        disp2 = BookDispatcher(reopened, ConnectorRegistry({"fake_main": FakeConnector("fake_main")}))
        try:
            ce_rows = disp2.list_findings("ce_split")
            self.assertEqual([r["payload"] for r in ce_rows], expected_ce_payloads)
            self.assertEqual([r["is_salvaged"] for r in ce_rows], [True, False, False])
            self.assertTrue(all(r["adopted"] for r in ce_rows))

            ce_p0 = reopened.get_adopted_artifact("ce_split:part0", artifact_kind="copyedit_doubts")
            ce_p1 = reopened.get_adopted_artifact("ce_split:part1", artifact_kind="copyedit_doubts")
            self.assertIsNotNone(ce_p0)
            self.assertIsNotNone(ce_p1)
            assert ce_p0 is not None and ce_p1 is not None
            ce_fields = ("segment_id", "quote", "issue")
            self.assertEqual(
                [{k: f[k] for k in ce_fields} for f in ce_p0.content["findings"]],
                expected_ce_payloads[:2],
            )
            self.assertEqual(
                [{k: f[k] for k in ce_fields} for f in ce_p1.content["findings"]],
                expected_ce_payloads[2:],
            )

            snap = json.loads(reopened.export_canonical_snapshot().decode("utf-8"))
            snap_ce = [f for f in snap["findings_records"] if f["order_id"] == "ce_split"]
            self.assertEqual([f["payload"] for f in snap_ce], expected_ce_payloads)
            self.assertEqual([f["is_salvaged"] for f in snap_ce], [1, 0, 0])
        finally:
            disp2.close()
            reopened.close()

    # --- 坏件表全覆盖 ---

    def test_bad_cases_real_invalid_escape_http520_empty_vs_empty_list_and_transcribe_truncation(self) -> None:
        """真回件非法转义、HTTP 520 没有回音、回件为空 vs 正常空列表、照录截断留底整页再派不拼。"""
        clock = MutableClock(2000.0)
        store, fake_conn, disp, runner, _, _ = self._make_env(
            "bad_group1",
            config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
            clock=clock,
        )
        try:
            # 1. 真回件非法转义 run01_S00320 -> 形式坏件，带毛病再派
            bad_escape = (FIXTURE_ROOT / "bad" / "real_invalid_escape_run01_S00320.txt").read_text(
                encoding="utf-8"
            )
            p1_good = (FIXTURE_ROOT / "good" / "transcribe_p1.json").read_text(encoding="utf-8")
            stamps = [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail"}]
            disp.create_work_order(
                order_id="o_esc",
                round_no=1,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": stamps}},
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=bad_escape, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=15_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("o_esc")["status"], "completed")
            esc_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_esc"]
            self.assertEqual(len(esc_reqs), 2)
            self.assertEqual(esc_reqs[1]["attempt_reason"], "retry_with_feedback")
            self.assertIsNotNone(esc_reqs[1]["feedback"])

            # 2. 网关出错 HTTP 520（run01_S00334 脱敏）-> 照“没有回音”：结果不明、按最高费用落账、等上限补发一次
            http520 = json.loads(
                (FIXTURE_ROOT / "bad" / "real_http_520_run01_S00334.json").read_text(encoding="utf-8")
            )
            real_empty_seam = (
                FIXTURE_ROOT / "good" / "seam_observe_empty_real_run01_S00002.json"
            ).read_text(encoding="utf-8")
            disp.create_work_order(
                order_id="o_520",
                round_no=2,
                process_name="seam_observe",
                units=[WorkUnit("p2_p3")],
                max_cost_micros=120_000,
                step_materials={"step1": {"prev_page_image": "p2.png", "next_page_image": "p3.png"}},
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    status=http520["connector_status"],
                    error_code=http520["error_code"],
                    error_message=http520["error_message"],
                    query_state="unknown",
                ),
                FakeScriptStep(status="ok", raw_text=real_empty_seam, actual_cost_micros=10_000),
            )
            runner.step()
            self.assertEqual(disp.get_work_order("o_520")["status"], "uncertain")
            self.assertEqual(store.recompute_summary()["uncertain_charged_micros"], 120_000)
            clock.advance(15.0)
            runner.step()
            self.assertEqual(disp.get_work_order("o_520")["status"], "completed")
            reqs_520 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_520"]
            self.assertEqual([r["attempt_reason"] for r in reqs_520], ["initial", "reissue"])

            # 3. 回件为空（坏件）vs 正常空列表（办完了且存办理记录）
            disp.create_work_order(
                order_id="o_empty_vs_list",
                round_no=3,
                process_name="seam_observe",
                units=[WorkUnit("p4_p5")],
                max_cost_micros=100_000,
                step_materials={"step1": {"prev_page_image": "p4.png", "next_page_image": "p5.png"}},
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text="   ", actual_cost_micros=5_000),
                FakeScriptStep(status="ok", raw_text=real_empty_seam, actual_cost_micros=5_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("o_empty_vs_list")["status"], "completed")
            art_empty = store.get_adopted_artifact("p4_p5", artifact_kind="seam_observe")
            self.assertIsNotNone(art_empty)
            assert art_empty is not None
            self.assertEqual(art_empty.content, {"seams": []})

            # 4. 照录写到一半截断 -> 留底、整页再派、两次不拼
            disp.create_work_order(
                order_id="o_tr_trunc",
                round_no=4,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": stamps}},
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    status="ok",
                    raw_text='{"blocks":[{"label":"b1","role":"正文","text":"写到一半断',
                    truncated=True,
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=20_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("o_tr_trunc")["status"], "completed")
            self.assertEqual(len(disp.list_salvaged_drafts("o_tr_trunc")), 1)
            tr_art = store.get_adopted_artifact("p1", artifact_kind="transcribe")
            self.assertEqual(len(tr_art.content["blocks"]), 5)  # 未把截断半份拼进来
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_bad_cases_transcribe_structure_and_stamps(self) -> None:
        """照录字段坏件（label重复、belongs_to越界、图无box、框颠倒/零宽高、非法形态）及半章全部情形与例外。"""
        base_blk = {
            "label": "b1",
            "role": "正文",
            "text": "hello",
            "pos": "上部",
            "note_no": "",
            "head_stamp": "",
            "tail_stamp": "",
            "belongs_to": [],
            "box": None,
        }
        unit_no_stamp = [WorkUnit("p1")]

        bad_payloads = [
            # label 重复
            {"blocks": [base_blk, {**base_blk}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # belongs_to 指向不存在的块
            {"blocks": [{**base_blk, "belongs_to": ["b99"]}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 图块没填 box
            {"blocks": [{**base_blk, "role": "图", "box": None}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 框左右颠倒
            {"blocks": [{**base_blk, "role": "图", "box": [0.8, 0.2, 0.3, 0.6]}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 框上下颠倒
            {"blocks": [{**base_blk, "role": "图", "box": [0.1, 0.7, 0.8, 0.2]}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 框宽为零
            {"blocks": [{**base_blk, "role": "图", "box": [0.5, 0.2, 0.5, 0.6]}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 框高为零
            {"blocks": [{**base_blk, "role": "图", "box": [0.1, 0.4, 0.8, 0.4]}], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 非三种正常交件：无块且 blank=false 且无放大
            {"blocks": [], "blank": False, "zoom_request": None, "seam_doubts": []},
            # 非三种正常交件：有块且 blank=true
            {"blocks": [base_blk], "blank": True, "zoom_request": None, "seam_doubts": []},
            # 放大框左右颠倒
            {"blocks": [], "blank": False, "zoom_request": {"x1": 0.9, "y1": 0.1, "x2": 0.2, "y2": 0.5, "reason": "bad"}, "seam_doubts": []},
        ]
        for idx, payload in enumerate(bad_payloads):
            res = PROCESS_REGISTRY.validate_response(
                "transcribe", json.dumps(payload, ensure_ascii=False), unit_no_stamp
            )
            self.assertFalse(res.is_complete_format, f"bad_payloads[{idx}] 应当判形式坏件")

        # 半章核对（两枚半章 S002_前、S003_前，从 step_context 传入）
        two_stamps_units = [WorkUnit("p3")]
        two_stamps_ctx = {
            "full_page": "p3.png",
            "expected_stamps": [
                {"seam_id": "S002", "stamp_id": "S002_前", "position": "tail"},
                {"seam_id": "S003", "stamp_id": "S003_前", "position": "tail"},
            ],
        }
        blk_a = {**base_blk, "label": "b1", "tail_stamp": "S002_前"}
        blk_b = {**base_blk, "label": "b2", "tail_stamp": "S003_前"}

        # 1. 没落且没质疑 -> 坏件
        r_miss = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps({"blocks": [blk_a], "blank": False, "zoom_request": None, "seam_doubts": []}, ensure_ascii=False),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertFalse(r_miss.is_complete_format)

        # 2. 某一枚没落，但 seam_doubts 写了它的骑缝号 -> 照收留疑（不读懂 note 文字）
        r_doubt_ok = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [blk_a],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [{"seam_id": "S003", "note": "arbitrary text"}],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertTrue(r_doubt_ok.is_complete_format)

        # 3. 对 S002 质疑，不能抵 S003 没落 -> 坏件
        r_wrong_doubt = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [blk_a],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [{"seam_id": "S002", "note": "unrelated"}],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertFalse(r_wrong_doubt.is_complete_format)

        # 4. 同一枚落两处（即便质疑也不抵）-> 坏件
        r_dup_stamp = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [blk_a, {**blk_b, "tail_stamp": "S002_前"}],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [{"seam_id": "S003", "note": "x"}, {"seam_id": "S002", "note": "y"}],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertFalse(r_dup_stamp.is_complete_format)

        # 5. 捏造骑缝号（即便质疑也不抵）-> 坏件
        r_fake_stamp = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [blk_a, blk_b, {**base_blk, "label": "b3", "head_stamp": "S999_后"}],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [{"seam_id": "S999", "note": "fake"}],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertFalse(r_fake_stamp.is_complete_format)

        # 5b. seam_doubts 捏造未发给本页的骑缝号 -> 形式坏件
        r_fake_doubt = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [blk_a, blk_b],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [{"seam_id": "S999", "note": "invented seam"}],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_context=two_stamps_ctx,
        )
        self.assertFalse(r_fake_doubt.is_complete_format)

        # 6. 放大请求那一步不查落印 -> 合法中间步
        r_zoom = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.1, "x2": 0.5, "y2": 0.5, "reason": "blur"},
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            ),
            two_stamps_units,
            step_no=1,
            step_context=two_stamps_ctx,
        )
        self.assertTrue(r_zoom.is_complete_format)
        self.assertTrue(r_zoom.is_intermediate_step)

    def test_bad_cases_review_missing_conflict_and_incomplete_actions(self) -> None:
        """复看漏号只补一个；合交冲突沾边全作废重问、不沾边照收；动作缺必填只补它管的疑问号。"""
        store, fake_conn, disp, runner, _, _ = self._make_env("bad_review")
        try:
            rr_mat = {
                "step1": {
                    "page_images": ["p1.png", "p2.png"],
                    "is_last_page": False,
                    "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                    "draft_segments": [
                        {"segment_id": "U0001", "text": "t1"},
                        {"segment_id": "U1", "text": "t1"},
                    ],
                    "seams": [],
                }
            }
            # 1. Q1、Q2 合交一条，又另交一条 Q2 维持，Q3 没问题 -> 收 Q3，作废前两条，只重问 Q1、Q2
            disp.create_work_order(
                order_id="rr_conflict",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                ],
                max_cost_micros=100_000,
                step_materials=rr_mat,
            )
            conflict_resp = json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1", "Q2"],
                            "action": "插入",
                            "insert_after_unit_id": "U0001",
                            "insert_page": "本页",
                            "insert_role": "正文",
                            "insert_text": "补段",
                            "insert_belongs_to": [],
                        },
                        {"doubt_ids": ["Q2"], "action": "维持"},
                        {"doubt_ids": ["Q3"], "action": "维持"},
                    ]
                },
                ensure_ascii=False,
            )
            retry_q1_q2 = json.dumps(
                {"decisions": [{"doubt_ids": ["Q1", "Q2"], "action": "维持"}]},
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=conflict_resp, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=retry_q1_q2, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_conflict")["status"], "completed")
            reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_conflict"]
            self.assertEqual(len(reqs), 2)
            # 第 2 次只补 Q1、Q2，Q3 已经收下不再补
            self.assertEqual([u["unit_id"] for u in reqs[1]["sent_units"]], ["Q1", "Q2"])
            arts = store.list_adopted_artifacts(artifact_kind="reading_review")
            rr_spec = PROCESS_REGISTRY.get("reading_review")
            aid_q3 = rr_spec.build_decision_artifact_id("rr_conflict", ["Q3"])
            aid_q12 = rr_spec.build_decision_artifact_id("rr_conflict", ["Q1", "Q2"])
            self.assertIn(aid_q3, arts)
            self.assertIn(aid_q12, arts)
            self.assertEqual(arts[aid_q3].content["doubt_ids"], ["Q3"])
            self.assertEqual(arts[aid_q12].content["doubt_ids"], ["Q1", "Q2"])

            # 2. 读页复看漏号 + 动作缺必填（改字无 quote、插入图无 insert_box）-> 其余照收，只补这几个
            disp.create_work_order(
                order_id="rr_missing_fields",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                    WorkUnit("Q4", payload={"issue": "i4"}),
                ],
                max_cost_micros=100_000,
                step_materials=rr_mat,
            )
            bad_actions = json.dumps(
                {
                    "decisions": [
                        {"doubt_ids": ["Q1"], "action": "维持"},
                        {"doubt_ids": ["Q2"], "action": "改字", "target_unit_id": "U1", "replacement": "x"},
                        {
                            "doubt_ids": ["Q3"],
                            "action": "插入",
                            "insert_after_unit_id": "U1",
                            "insert_page": "本页",
                            "insert_role": "图",
                            "insert_text": "",
                            "insert_belongs_to": [],
                        },
                        # Q4 漏交
                    ]
                },
                ensure_ascii=False,
            )
            fix_rest = json.dumps(
                {
                    "decisions": [
                        {"doubt_ids": ["Q2"], "action": "维持"},
                        {"doubt_ids": ["Q3"], "action": "维持"},
                        {"doubt_ids": ["Q4"], "action": "仍拿不准"},
                    ]
                },
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=bad_actions, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=fix_rest, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_missing_fields")["status"], "completed")
            reqs2 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_missing_fields"]
            self.assertEqual([u["unit_id"] for u in reqs2[1]["sent_units"]], ["Q2", "Q3", "Q4"])

            # 3b. decisions[0] 混入范围外疑问号 ["Q1", "Q_OOS"]，同时 decisions[1] 又交了 Q1 维持 -> 两条沾边都作废，Q1 不能被收下，Q2 照收
            r_oos_conflict = PROCESS_REGISTRY.validate_response(
                "reading_review",
                json.dumps(
                    {
                        "decisions": [
                            {"doubt_ids": ["Q1", "Q_OOS"], "action": "维持"},
                            {"doubt_ids": ["Q1"], "action": "维持"},
                            {"doubt_ids": ["Q2"], "action": "维持"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                [WorkUnit("Q1"), WorkUnit("Q2")],
            )
            self.assertFalse(r_oos_conflict.is_complete_format)
            self.assertEqual(r_oos_conflict.covered_unit_ids, ["Q2"])
            self.assertEqual(r_oos_conflict.missing_unit_ids, ["Q1"])
            self.assertIn("Q1", r_oos_conflict.conflicting_ids)

            # 3. 译文复看整段重译缺 segment_id -> 只补它管的疑问号
            disp.create_work_order(
                order_id="trv_missing_seg",
                round_no=3,
                process_name="translation_review",
                units=[
                    WorkUnit("TQ1", payload={"segment_id": "U0001", "issue": "i1"}),
                    WorkUnit("TQ2", payload={"segment_id": "U0002", "issue": "i2"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "segments": [
                            {"segment_id": "U0001", "source_text": "s1", "translation": "t1"},
                            {"segment_id": "U0002", "source_text": "s2", "translation": "t2"},
                        ]
                    }
                },
            )
            bad_trv = json.dumps(
                {
                    "decisions": [
                        {"doubt_ids": ["TQ1"], "action": "维持"},
                        {"doubt_ids": ["TQ2"], "action": "整段重译"},
                    ]
                },
                ensure_ascii=False,
            )
            fix_trv = json.dumps(
                {"decisions": [{"doubt_ids": ["TQ2"], "action": "整段重译", "segment_id": "U0002"}]},
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=bad_trv, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=fix_trv, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("trv_missing_seg")["status"], "completed")
            reqs3 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "trv_missing_seg"]
            self.assertEqual([u["unit_id"] for u in reqs3[1]["sent_units"]], ["TQ2"])
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_bad_cases_translate_and_copyedit(self) -> None:
        """翻译记号错、漏/错 new_names、带前后文；校对交改稿字段或改稿代替清单 vs issue带改法。"""
        store, fake_conn, disp, runner, _, _ = self._make_env("bad_tr_ce")
        try:
            # 1. 翻译：U0001 合法且空 new_names；U0002 漏交 new_names；U0003 少原注；U0004 原文零记号凭空添；U0005 多原注；U0006 缺口补字/换号；额外混入前后文 U0000
            disp.create_work_order(
                order_id="tr_bad",
                round_no=1,
                process_name="translate",
                units=[
                    WorkUnit("U0001", payload={"source_text": "plain 1"}),
                    WorkUnit("U0002", payload={"source_text": "plain 2"}),
                    WorkUnit("U0003", payload={"source_text": "with [[注:N1]] and [[缺:G0001]]"}),
                    WorkUnit("U0004", payload={"source_text": "plain 4"}),
                    WorkUnit("U0005", payload={"source_text": "one [[注:N2]]"}),
                    WorkUnit("U0006", payload={"source_text": "gap [[缺:G0002]]"}),
                ],
                max_cost_micros=100_000,
            )
            bad_tr = json.dumps(
                {
                    "segments": [
                        {"segment_id": "U0000", "translation": "前后文不应收", "new_names": []},
                        {"segment_id": "U0001", "translation": "第一段合格", "new_names": []},
                        {"segment_id": "U0002", "translation": "缺 new_names"},
                        {"segment_id": "U0003", "translation": "少了原注只有[[缺:G0001]]", "new_names": []},
                        {"segment_id": "U0004", "translation": "凭空添了[[注:N9]]", "new_names": []},
                        {"segment_id": "U0005", "translation": "多了原注[[注:N2]][[注:N2]]", "new_names": []},
                        {"segment_id": "U0006", "translation": "把缺口补成了字且换了[[缺:G9999]]", "new_names": []},
                    ]
                },
                ensure_ascii=False,
            )
            fix_tr = json.dumps(
                {
                    "segments": [
                        {"segment_id": "U0002", "translation": "第二段补齐", "new_names": []},
                        {"segment_id": "U0003", "translation": "补齐[[注:N1]]与[[缺:G0001]]", "new_names": []},
                        {"segment_id": "U0004", "translation": "第四段无多余记号", "new_names": []},
                        {"segment_id": "U0005", "translation": "第五段[[注:N2]]", "new_names": []},
                        {"segment_id": "U0006", "translation": "第六段[[缺:G0002]]", "new_names": []},
                    ]
                },
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=bad_tr, actual_cost_micros=10_000),
                FakeScriptStep(status="ok", raw_text=fix_tr, actual_cost_micros=10_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("tr_bad")["status"], "completed")
            # 前后文 U0000 绝不入库；U0001 一次收下不再补；第 2 次只补 U0002..U0006
            self.assertIsNone(store.get_adopted_artifact("U0000", artifact_kind="translation"))
            reqs_tr = [r for r in fake_conn.get_received_requests() if r["order_id"] == "tr_bad"]
            self.assertEqual(
                [u["unit_id"] for u in reqs_tr[1]["sent_units"]],
                ["U0002", "U0003", "U0004", "U0005", "U0006"],
            )

            # 2. 翻译 new_names 类型不对（字符串而非列表）-> 该段不收
            p_bad_names = PROCESS_REGISTRY.validate_response(
                "translate",
                json.dumps(
                    {"segments": [{"segment_id": "U0001", "translation": "译文", "new_names": "not_list"}]},
                    ensure_ascii=False,
                ),
                [WorkUnit("U0001", payload={"source_text": "src"})],
            )
            self.assertFalse(p_bad_names.is_complete_format)
            self.assertEqual(p_bad_names.missing_unit_ids, ["U0001"])

            # 3. 校对：带规定外 translation 字段 -> 形式坏件；用改稿对象代替疑问清单 -> 形式坏件；issue 文字里带改法 -> 照收只当疑问不当译文
            ce_bad_extra_field = json.dumps(
                {"doubts": [{"segment_id": "U0001", "quote": "a", "issue": "错", "translation": "我帮你改好了"}]},
                ensure_ascii=False,
            )
            ce_bad_replaced_list = json.dumps(
                {"segments": [{"segment_id": "U0001", "translation": "直接交改稿"}]},
                ensure_ascii=False,
            )
            ce_issue_with_suggestion = (FIXTURE_ROOT / "good" / "copyedit_sample.json").read_text(
                encoding="utf-8"
            )
            self.assertFalse(
                PROCESS_REGISTRY.validate_response("copyedit", ce_bad_extra_field, [WorkUnit("U0001")]).is_complete_format
            )
            self.assertFalse(
                PROCESS_REGISTRY.validate_response("copyedit", ce_bad_replaced_list, [WorkUnit("U0001")]).is_complete_format
            )

            disp.create_work_order(
                order_id="ce_ok_suggest",
                round_no=2,
                process_name="copyedit",
                units=[
                    WorkUnit("U0001", payload={"source_text": "plain 1", "translation": "第一段合格"}),
                    WorkUnit("U0002", payload={"source_text": "plain 2", "translation": "第二段补齐"}),
                ],
                max_cost_micros=100_000,
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text=ce_bad_extra_field, actual_cost_micros=5_000),
                FakeScriptStep(status="ok", raw_text=ce_issue_with_suggestion, actual_cost_micros=5_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("ce_ok_suggest")["status"], "completed")
            # 校对收下的是 copyedit_doubts，绝不改写 translation
            self.assertEqual(
                store.get_adopted_artifact("U0001", artifact_kind="translation").content["translation"],
                "第一段合格",
            )
            ce_art = store.get_adopted_artifact("ce_ok_suggest", artifact_kind="copyedit_doubts")
            self.assertEqual(len(ce_art.content["findings"]), 2)
        finally:
            disp.close()
            fake_conn.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
