"""收场表与次数账全覆盖测试。

每条测试均核对：
1. 假连接自己独立记下的实收请求（次数、发送范围、feedback 内容）；
2. 书稿中最终采用的成果版本（与手写预期逐项比对）；
3. 逐笔发送费用与假连接给定收费一致，且逐笔之和等于重算总账。
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.helpers import make_temp_dir, rmtree_safe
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


class _MutableClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestSettlementTable(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("settlement_")
        self.clock = _MutableClock()
        self._env_seq = 0
        self.addCleanup(rmtree_safe, self.tmp_root)

    def _make_env(
        self,
        *,
        budget_micros: int = 20_000_000,
        config: FoundationConfig | None = None,
    ) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner]:
        self._env_seq += 1
        book_dir = self.tmp_root / f"book_{self._env_seq}"
        ledger_path = self.tmp_root / f"fake_{book_dir.name}.sqlite3"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_t20",
            title="收场表测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=budget_micros,
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_path)
        reg = ConnectorRegistry({"fake_main": fake_conn})
        cfg = config or FoundationConfig(
            batch_size=3,
            max_in_flight_orders=4,
            uncertain_wait_seconds=10.0,
            not_accepted_wait_seconds=30.0,
            not_accepted_retry_interval_seconds=5.0,
            consecutive_failure_limit=2,
        )
        disp = BookDispatcher(store, reg, config=cfg, clock=self.clock)
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)
        return store, fake_conn, disp, runner

    def _assert_ledger_matches_fake(self, store: BookStore, fake_conn: FakeConnector) -> None:
        """独立对账：核对程序每一笔发送与假连接独立记录一致，且逐笔之和等于重算总账。"""
        fake_reqs = {r["attempt_id"]: r for r in fake_conn.get_received_requests()}
        prog_attempts = store.conn.execute("SELECT * FROM send_attempts").fetchall()
        self.assertEqual(len(prog_attempts), len(fake_reqs))

        expected_committed = 0
        for pa in prog_attempts:
            aid = pa["attempt_id"]
            self.assertIn(aid, fake_reqs)
            fr = fake_reqs[aid]
            state = pa["accounting_state"]
            if state == "released":
                self.assertFalse(fr["accepted"])
            elif state == "uncertain_charged":
                expected_committed += int(pa["reserved_max_cost_micros"])
            elif state == "settled":
                expected_committed += int(pa["actual_cost_micros"])
                if int(pa["cost_estimated"]) == 0 and fr["final_cost_micros"] is not None:
                    self.assertEqual(int(pa["actual_cost_micros"]), int(fr["final_cost_micros"]))
            elif state == "reserved":
                expected_committed += int(pa["reserved_max_cost_micros"])

        summary = store.recompute_summary()
        self.assertEqual(summary["committed_micros"], expected_committed)
        self.assertEqual(
            summary["committed_micros"],
            summary["reserved_micros"] + summary["uncertain_charged_micros"] + summary["settled_micros"],
        )

    def test_t20_row1_all_valid_wrapper_and_empty_findings(self) -> None:
        """全部合格、宽容外包装与正常空疑问。"""
        store, fake_conn, disp, runner = self._make_env()
        disp.create_work_order(
            order_id="o_item",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("s1"), WorkUnit("s2")],
            max_cost_micros=500_000,
        )
        disp.create_work_order(
            order_id="o_find",
            round_no=1,
            process_name="findings",
            units=[WorkUnit("s1"), WorkUnit("s2")],
            max_cost_micros=300_000,
        )
        disp.create_work_order(
            order_id="o_whole",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=400_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_item",
                status="ok",
                raw_text=HandwrittenSamples.itemized_wrapped_good([("s1", "甲"), ("s2", "乙")]),
                actual_cost_micros=210_000,
            ),
            FakeScriptStep(
                match_order_id="o_find",
                status="ok",
                raw_text=HandwrittenSamples.findings_good([]),
                actual_cost_micros=110_000,
            ),
            FakeScriptStep(
                match_order_id="o_whole",
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p1", "整页手写原文"),
                actual_cost_micros=180_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(fake_conn.count_received_requests(), 3)
        self.assertEqual(disp.get_work_order("o_item")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("s1").content["content"], "甲")
        self.assertEqual(store.get_adopted_artifact("s2").content["content"], "乙")

        # 正常空疑问算办完，且明确不宣称“已证明正确”
        find_order = disp.get_work_order("o_find")
        self.assertEqual(find_order["status"], "completed")
        self.assertIn("不代表已证明正确", find_order["completion_note"])
        self.assertFalse(store.get_adopted_artifact("findings:o_find").content["verified_correct"])

        self.assertEqual(disp.get_work_order("o_whole")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p1").content["content"], "整页手写原文")
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row2_itemized_partial_missing_conflict_out_of_scope_and_g04_reissue(self) -> None:
        """乱序缺项、串件、同段冲突、丢注号、补缺占再派不占补发。"""
        store, fake_conn, disp, runner = self._make_env()
        units = [
            WorkUnit("s1"),
            WorkUnit("s2", required_markers={"[1]": 1}),
            WorkUnit("s3"),
            WorkUnit("s4"),
            WorkUnit("s5"),
            WorkUnit("s6"),
        ]
        disp.create_work_order(
            order_id="o_g04",
            round_no=1,
            process_name="itemized",
            units=units,
            max_cost_micros=500_000,
        )
        # 首次：乱序交 s1、s5 合格；s2 丢注号；s3 交两份不同内容；s4 交空白；漏 s6；混入不属于本批的 s0
        first_bad = (
            '{"kind":"itemized","items":['
            '{"id":"s1","content":"译1"},'
            '{"id":"s5","content":"译5"},'
            '{"id":"s2","content":"丢了注号"},'
            '{"id":"s3","content":"冲突版A"},'
            '{"id":"s3","content":"冲突版B"},'
            '{"id":"s4","content":"   "},'
            '{"id":"s0","content":"串件前文"}'
            ']}'
        )
        # 第二次（补缺 = 带毛病再派）：发往 s2,s3,s4,s6，但这次没有回音（考：补缺用的是再派的机会，不占补发的）
        # 第三次（结果不明到上限后补发一次）：全部交齐！
        fake_conn.enqueue(
            FakeScriptStep(status="ok", raw_text=first_bad, actual_cost_micros=200_000),
            FakeScriptStep(status="no_response", query_state="unknown", label="missing_no_resp"),
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.itemized_good(
                    [("s2", "译2[1]"), ("s3", "译3"), ("s4", "译4"), ("s6", "译6")]
                ),
                actual_cost_micros=150_000,
            ),
        )

        # 第 1 步发首次，第 2 步发补缺遇到 no_response 进入 uncertain
        runner.run_until_idle()
        order = disp.get_work_order("o_g04")
        self.assertEqual(order["status"], "uncertain")
        self.assertEqual(order["retry_with_feedback_used"], 1)
        self.assertEqual(order["reissue_used"], 0)
        # s1、s5 已提前收下，s0 绝不入库
        self.assertIsNotNone(store.get_adopted_artifact("s1"))
        self.assertIsNotNone(store.get_adopted_artifact("s5"))
        self.assertIsNone(store.get_adopted_artifact("s0"))
        self.assertIsNone(store.get_adopted_artifact("s3"))

        # 推进时钟跨过结果不明等待上限 -> 准予补发一次
        self.clock.advance(11.0)
        runner.run_until_idle()

        order = disp.get_work_order("o_g04")
        self.assertEqual(order["status"], "completed")
        self.assertEqual(order["reissue_used"], 1)

        reqs = fake_conn.get_received_requests()
        self.assertEqual(len(reqs), 3)
        self.assertEqual(reqs[0]["attempt_reason"], "initial")
        self.assertEqual(reqs[1]["attempt_reason"], "retry_with_feedback")
        self.assertIsNotNone(reqs[1]["feedback"])  # 绝不原样重发
        self.assertEqual([u["unit_id"] for u in reqs[1]["sent_units"]], ["s2", "s3", "s4", "s6"])
        self.assertEqual(reqs[2]["attempt_reason"], "reissue")
        self.assertEqual([u["unit_id"] for u in reqs[2]["sent_units"]], ["s2", "s3", "s4", "s6"])

        for uid, expected_text in [
            ("s1", "译1"),
            ("s2", "译2[1]"),
            ("s3", "译3"),
            ("s4", "译4"),
            ("s5", "译5"),
            ("s6", "译6"),
        ]:
            self.assertEqual(store.get_adopted_artifact(uid).content["content"], expected_text)
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row2_itemized_split_two_plus_vs_single_unit_unsplittable(self) -> None:
        """剩>=2单位可拆、剩1单位不可拆，部分失败不丢已收成果且下一轮不永远等它。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(consecutive_failure_limit=5)
        )
        # 单 1：3 段，首轮收 1 段、剩 2 段，带毛病再派仍坏 -> 拆成 1+1，第一份成功、第二份失败
        disp.create_work_order(
            order_id="o_multi",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("a1"), WorkUnit("a2"), WorkUnit("a3")],
            max_cost_micros=300_000,
        )
        # 单 2：2 段，首轮收 1 段、剩 1 段，带毛病再派仍坏 -> 只剩 1 个单位不能拆，直接记没办成
        disp.create_work_order(
            order_id="o_single",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("b1"), WorkUnit("b2")],
            max_cost_micros=300_000,
        )
        # 第 2 轮单 3：验证第 1 轮两单虽部分失败但都有明确交代后，下一轮顺利开启不永远等待
        disp.create_work_order(
            order_id="o_round2",
            round_no=2,
            process_name="whole",
            units=[WorkUnit("r2_p1")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_multi",
                raw_text=HandwrittenSamples.itemized_good([("a1", "甲1")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_multi",
                raw_text=HandwrittenSamples.itemized_synonym_field([("a2", "x"), ("a3", "y")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_multi",
                raw_text=HandwrittenSamples.itemized_good([("a2", "甲2")]),
                actual_cost_micros=80_000,
            ),
            FakeScriptStep(
                match_order_id="o_multi",
                raw_text=HandwrittenSamples.itemized_synonym_field([("a3", "bad")]),
                actual_cost_micros=80_000,
            ),
            FakeScriptStep(
                match_order_id="o_single",
                raw_text=HandwrittenSamples.itemized_good([("b1", "乙1")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_single",
                raw_text=HandwrittenSamples.itemized_synonym_field([("b2", "bad")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_round2",
                raw_text=HandwrittenSamples.whole_good("r2_p1", "下一轮顺利开办"),
                actual_cost_micros=90_000,
            ),
        )
        runner.run_until_idle()

        o_multi = disp.get_work_order("o_multi")
        self.assertEqual(o_multi["status"], "failed")
        self.assertEqual(o_multi["split_used"], 1)
        # 已成功的 a1 和拆出成功份 a2 绝不丢
        self.assertEqual(store.get_adopted_artifact("a1").content["content"], "甲1")
        self.assertEqual(store.get_adopted_artifact("a2").content["content"], "甲2")
        self.assertIsNone(store.get_adopted_artifact("a3"))

        o_single = disp.get_work_order("o_single")
        self.assertEqual(o_single["status"], "failed")
        self.assertEqual(o_single["split_used"], 0)
        self.assertEqual(store.get_adopted_artifact("b1").content["content"], "乙1")
        self.assertIsNone(store.get_adopted_artifact("b2"))

        # 第 2 轮已顺利办完，未被第 1 轮部分失败的单子卡死
        self.assertEqual(disp.get_work_order("o_round2")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("r2_p1").content["content"], "下一轮顺利开办")

        multi_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_multi"]
        single_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_single"]
        self.assertEqual(len(multi_reqs), 4)  # initial + retry + split0 + split1
        self.assertEqual(len(single_reqs), 2)  # initial + retry（剩 1 个不可拆）
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row3_findings_incomplete_preserves_and_merges_findings(self) -> None:
        """交疑问中断保留合格疑问，重派后合并保留。"""
        store, fake_conn, disp, runner = self._make_env()
        disp.create_work_order(
            order_id="o_f_trunc",
            round_no=1,
            process_name="findings",
            units=[WorkUnit("s1"), WorkUnit("s2"), WorkUnit("s3")],
            max_cost_micros=400_000,
        )
        # 首次非截断标志但半截格式损坏，吐出 2 条合格疑问后中断
        fake_conn.enqueue(
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.findings_truncated([("s1", "疑1"), ("s2", "疑2")]),
                actual_cost_micros=120_000,
            ),
            FakeScriptStep(
                status="ok",
                raw_text=HandwrittenSamples.findings_good([("s3", "疑3")]),
                actual_cost_micros=130_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_f_trunc")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 2)
        reqs = fake_conn.get_received_requests()
        self.assertEqual(reqs[1]["attempt_reason"], "retry_with_feedback")
        self.assertIsNotNone(reqs[1]["feedback"])

        # 前后两次的 3 条合格疑问全部保留采用（不丢失旧半份的合格疑问）
        adopted = store.get_adopted_artifact("findings:o_f_trunc")
        issues = [(f["target_id"], f["issue"]) for f in adopted.content["findings"]]
        self.assertEqual(issues, [("s1", "疑1"), ("s2", "疑2"), ("s3", "疑3")])
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row3_whole_incomplete_salvaged_never_merged_and_unsplittable(self) -> None:
        """整件交半份只留底不拼接；再派仍坏不硬拆。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(consecutive_failure_limit=5)
        )
        disp.create_work_order(
            order_id="o_w_ok",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=400_000,
        )
        disp.create_work_order(
            order_id="o_w_fail",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p2")],
            max_cost_micros=400_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_w_ok",
                raw_text=HandwrittenSamples.whole_half_truncated("p1", "旧半份前半文字"),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_w_ok",
                raw_text=HandwrittenSamples.whole_good("p1", "新完整件全部文字"),
                actual_cost_micros=110_000,
            ),
            FakeScriptStep(
                match_order_id="o_w_fail",
                raw_text='{"kind":"whole","target_id":"p2","text":"错字段"}',
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_w_fail",
                raw_text='{"kind":"whole","target_id":"p2","content":""}',
                actual_cost_micros=100_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_w_ok")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p1").content["content"], "新完整件全部文字")
        self.assertNotIn("旧半份前半文字", store.get_adopted_artifact("p1").content["content"])
        self.assertEqual(len(disp.list_salvaged_drafts("o_w_ok")), 1)

        self.assertEqual(disp.get_work_order("o_w_fail")["status"], "failed")
        self.assertEqual(disp.get_work_order("o_w_fail")["split_used"], 0)
        self.assertIsNone(store.get_adopted_artifact("p2"))
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row4_failure_kind_change_does_not_reset_counters(self) -> None:
        """形式坏件->再派变拒答->拆分后某份又再坏，次数不重来且不再拆。"""
        store, fake_conn, disp, runner = self._make_env()
        disp.create_work_order(
            order_id="o_mix",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("u1"), WorkUnit("u2"), WorkUnit("u3"), WorkUnit("u4")],
            max_cost_micros=400_000,
        )
        # 1. 形式坏件 -> 2. 带毛病再派变成拒答 -> 拆成 (u1,u2) 与 (u3,u4) ->
        # 3. 前半份再坏（拆出后不再再派再拆，直接本份失败）-> 4. 后半份正常成功
        fake_conn.enqueue(
            FakeScriptStep(raw_text='{"kind":"itemized","items":[{"id":"u1","text":"错"}]}', actual_cost_micros=100_000),
            FakeScriptStep(status="ok", refused=True, raw_text="refused", actual_cost_micros=100_000),
            FakeScriptStep(raw_text='{"kind":"itemized","items":[]}', actual_cost_micros=100_000),
            FakeScriptStep(
                raw_text=HandwrittenSamples.itemized_good([("u3", "丙3"), ("u4", "丁4")]),
                actual_cost_micros=100_000,
            ),
        )
        runner.run_until_idle()

        order = disp.get_work_order("o_mix")
        self.assertEqual(order["status"], "failed")
        self.assertEqual(order["retry_with_feedback_used"], 1)
        self.assertEqual(order["split_used"], 1)
        self.assertEqual(fake_conn.count_received_requests(), 4)
        self.assertIsNone(store.get_adopted_artifact("u1"))
        self.assertEqual(store.get_adopted_artifact("u3").content["content"], "丙3")
        self.assertEqual(store.get_adopted_artifact("u4").content["content"], "丁4")
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row5_truncated_itemized_and_findings_and_whole(self) -> None:
        """截断（含恰在完整记录后中断）：认得出只拆尚缺，认不出整批直接拆且按份采用不串份，不可拆照形式坏件。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(consecutive_failure_limit=5)
        )
        # (a) 6 段逐项交半条截断，前 4 段合格，缺 5、6 -> 收下 1-4，直接拆 5 和 6 两份，绝不重译 1-4
        disp.create_work_order(
            order_id="o_m3",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit(f"s{i}") for i in range(1, 7)],
            max_cost_micros=400_000,
        )
        # (a2) 恰好在完整记录结束后中断（JSON 未闭合，且即便 truncated=False 也能认出未闭合）
        disp.create_work_order(
            order_id="o_clean_cut",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("c1"), WorkUnit("c2"), WorkUnit("c3")],
            max_cost_micros=300_000,
        )
        # (b) 认不出的交疑问截断，先保留已吐出疑问，整批直接拆两份，各份只采用本份范围疑问绝不重复
        disp.create_work_order(
            order_id="o_trunc_f",
            round_no=1,
            process_name="findings",
            units=[WorkUnit("f1"), WorkUnit("f2")],
            max_cost_micros=400_000,
        )
        # (c) 不可拆的整件交截断 -> 照形式坏件带毛病再派一次
        disp.create_work_order(
            order_id="o_trunc_w",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=400_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_m3",
                truncated=True,
                raw_text=HandwrittenSamples.itemized_truncated_midway(
                    [("s1", "译1"), ("s2", "译2"), ("s3", "译3"), ("s4", "译4")], "s5"
                ),
                actual_cost_micros=150_000,
            ),
            FakeScriptStep(
                match_order_id="o_m3",
                raw_text=HandwrittenSamples.itemized_good([("s5", "译5")]),
                actual_cost_micros=50_000,
            ),
            FakeScriptStep(
                match_order_id="o_m3",
                raw_text=HandwrittenSamples.itemized_good([("s6", "译6")]),
                actual_cost_micros=50_000,
            ),
            FakeScriptStep(
                match_order_id="o_clean_cut",
                truncated=True,
                raw_text=HandwrittenSamples.itemized_truncated_after_record([("c1", "清断1")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_clean_cut",
                raw_text=HandwrittenSamples.itemized_good([("c2", "清断2")]),
                actual_cost_micros=50_000,
            ),
            FakeScriptStep(
                match_order_id="o_clean_cut",
                raw_text=HandwrittenSamples.itemized_good([("c3", "清断3")]),
                actual_cost_micros=50_000,
            ),
            FakeScriptStep(
                match_order_id="o_trunc_f",
                truncated=True,
                raw_text=HandwrittenSamples.findings_truncated([("f1", "旧疑1")]),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_trunc_f",
                raw_text=HandwrittenSamples.findings_good([]),
                actual_cost_micros=60_000,
            ),
            FakeScriptStep(
                match_order_id="o_trunc_f",
                raw_text=HandwrittenSamples.findings_good([("f2", "新疑2")]),
                actual_cost_micros=60_000,
            ),
            FakeScriptStep(
                match_order_id="o_trunc_w",
                truncated=True,
                raw_text=HandwrittenSamples.whole_half_truncated("p1", "截断一半"),
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(
                match_order_id="o_trunc_w",
                raw_text=HandwrittenSamples.whole_good("p1", "完整重抄"),
                actual_cost_micros=100_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_m3")["status"], "completed")
        m3_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_m3"]
        self.assertEqual(len(m3_reqs), 3)
        self.assertEqual([u["unit_id"] for u in m3_reqs[1]["sent_units"]], ["s5"])
        self.assertEqual([u["unit_id"] for u in m3_reqs[2]["sent_units"]], ["s6"])
        for i in range(1, 7):
            self.assertEqual(store.get_adopted_artifact(f"s{i}").content["content"], f"译{i}")

        # 恰在完整记录后中断也正确收下 c1 并拆 c2、c3
        self.assertEqual(disp.get_work_order("o_clean_cut")["status"], "completed")
        for i in range(1, 4):
            self.assertEqual(store.get_adopted_artifact(f"c{i}").content["content"], f"清断{i}")

        self.assertEqual(disp.get_work_order("o_trunc_f")["status"], "completed")
        bf_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_trunc_f"]
        self.assertEqual(len(bf_reqs), 3)  # 直接拆，不按原样大小再派
        self.assertEqual([u["unit_id"] for u in bf_reqs[1]["sent_units"]], ["f1"])
        self.assertEqual([u["unit_id"] for u in bf_reqs[2]["sent_units"]], ["f2"])
        # 核实拆出两份的采用成果按本份范围归属，旧疑 1 只落入 part0，绝不重复落入 part1！
        part0_issues = [(f["target_id"], f["issue"]) for f in store.get_adopted_artifact("findings:o_trunc_f:part0").content["findings"]]
        part1_issues = [(f["target_id"], f["issue"]) for f in store.get_adopted_artifact("findings:o_trunc_f:part1").content["findings"]]
        self.assertEqual(part0_issues, [("f1", "旧疑1")])
        self.assertEqual(part1_issues, [("f2", "新疑2")])

        self.assertEqual(disp.get_work_order("o_trunc_w")["status"], "completed")
        bw_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_trunc_w"]
        self.assertEqual(len(bw_reqs), 2)
        self.assertEqual(bw_reqs[1]["attempt_reason"], "retry_with_feedback")
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row6_refusal_partial_accepted_and_whole_unsplittable_g16(self) -> None:
        """拒答带部分合格项先收下再拆；不可拆直接失败。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(consecutive_failure_limit=5)
        )
        disp.create_work_order(
            order_id="o_ref_part",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("r1"), WorkUnit("r2"), WorkUnit("r3")],
            max_cost_micros=300_000,
        )
        disp.create_work_order(
            order_id="o_ref_whole",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("pw1")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            # 拒答但同时带回能单独确认的合格 r1
            FakeScriptStep(
                match_order_id="o_ref_part",
                refused=True,
                raw_text=HandwrittenSamples.itemized_good([("r1", "安全译文1")]),
                actual_cost_micros=100_000,
            ),
            # 拆分尚缺 r2, r3：r2 成功，r3 仍拒答 -> r3 不再拆，r1/r2 保留
            FakeScriptStep(
                match_order_id="o_ref_part",
                raw_text=HandwrittenSamples.itemized_good([("r2", "安全译文2")]),
                actual_cost_micros=80_000,
            ),
            FakeScriptStep(
                match_order_id="o_ref_part",
                refused=True,
                raw_text="refused r3",
                actual_cost_micros=80_000,
            ),
            # 整件交不能拆，首次拒答立刻记没办成，不重发
            FakeScriptStep(
                match_order_id="o_ref_whole",
                refused=True,
                raw_text="refused whole",
                actual_cost_micros=90_000,
            ),
        )
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_ref_part")["status"], "failed")
        self.assertEqual(store.get_adopted_artifact("r1").content["content"], "安全译文1")
        self.assertEqual(store.get_adopted_artifact("r2").content["content"], "安全译文2")
        self.assertIsNone(store.get_adopted_artifact("r3"))

        self.assertEqual(disp.get_work_order("o_ref_whole")["status"], "failed")
        w_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_ref_whole"]
        self.assertEqual(len(w_reqs), 1)
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row7_not_accepted_wait_pause_and_resume_resets_wait(self) -> None:
        """没受理放额不算次，超时暂停不记败，继续后等待从头算。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(
                not_accepted_wait_seconds=20.0,
                not_accepted_retry_interval_seconds=5.0,
                consecutive_failure_limit=2,
            )
        )
        disp.create_work_order(
            order_id="o_na",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=500_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(status="not_accepted", error_code="429_busy"),
            FakeScriptStep(status="not_accepted", error_code="conn_reset"),
            FakeScriptStep(status="ok", raw_text=HandwrittenSamples.whole_good("p1", "恢复后成功"), actual_cost_micros=150_000),
        )

        # t=0 第 1 次没受理：当即放额，回 pending，不计失败次数
        runner.step()
        self.assertEqual(disp.get_work_order("o_na")["status"], "pending")
        self.assertEqual(store.recompute_summary()["committed_micros"], 0)
        self.assertEqual(store.get_book_meta()["run_state"], "running")

        # 冷却期内不重发
        self.clock.advance(2.0)
        rep = runner.step()
        self.assertEqual(rep.sent_count, 0)

        # t=21s 超过 20s 等待上限 -> 再次试或检查超时后全书暂停，不记 failed
        self.clock.advance(20.0)
        runner.step()
        self.assertEqual(store.get_book_meta()["run_state"], "paused")
        self.assertEqual(store.get_book_meta()["stop_reason"], "not_accepted_timeout")
        self.assertEqual(disp.get_work_order("o_na")["status"], "pending")
        self.assertEqual(store.get_book_meta()["consecutive_failures"], 0)

        # 1 小时后读者点继续 -> 没受理等待从头算，不会立刻死锁暂停！
        self.clock.advance(3600.0)
        disp.resume_book()
        # 第 2 次还是没受理，但因为等待从头算不会立刻超时暂停
        runner.step()
        self.assertEqual(store.get_book_meta()["run_state"], "running")
        self.clock.advance(6.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_na")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p1").content["content"], "恢复后成功")
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row8_no_response_query_round_barrier_and_shared_reissue_g01_g02(self) -> None:
        """不回音先查、不提前开下轮、拆后共用唯一补发。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(
                max_in_flight_orders=1,  # 故意设为 1 考名额只有 1 时，结果不明的单子不会自己把自己锁死
                uncertain_wait_seconds=10.0,
                consecutive_failure_limit=5,
            )
        )
        # 轮 1 单 A：无回音但查询查明对方已办理 -> 不补发
        disp.create_work_order(
            order_id="o1_q_ok",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("pq")],
            max_cost_micros=400_000,
        )
        # 轮 1 单 B：4 段拒答拆分 (2+2) -> 前半没回音+补发仍没回音(用掉唯一补发) -> 后半仍照常办，后半也没回音不再补发
        disp.create_work_order(
            order_id="o2_g02",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("m1"), WorkUnit("m2"), WorkUnit("m3"), WorkUnit("m4")],
            max_cost_micros=400_000,
        )
        # 轮 2 单 C：轮 1 有单 uncertain 时绝不提前开
        disp.create_work_order(
            order_id="o3_r2",
            round_no=2,
            process_name="whole",
            units=[WorkUnit("pr2")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o1_q_ok",
                status="no_response",
                query_state="completed",
                query_raw_text=HandwrittenSamples.whole_good("pq", "查询取回的成果"),
                query_cost_micros=170_000,
            ),
            FakeScriptStep(match_order_id="o2_g02", status="ok", refused=True, raw_text="refused", actual_cost_micros=50_000),
            FakeScriptStep(match_order_id="o2_g02", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o2_g02", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o2_g02", status="no_response", query_state="unknown"),
            FakeScriptStep(
                match_order_id="o3_r2",
                status="ok",
                raw_text=HandwrittenSamples.whole_good("pr2", "第二轮成果"),
                actual_cost_micros=120_000,
            ),
        )

        # 跑轮 1：o1_q_ok 发出无回音 -> 下一步 query 查明已办完成，不补发；然后 o2_g02 拒答拆两份，第一份无回音停在 uncertain
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o1_q_ok")["status"], "completed")
        self.assertEqual(len([r for r in fake_conn.get_received_requests() if r["order_id"] == "o1_q_ok"]), 1)
        self.assertEqual(disp.get_work_order("o2_g02")["status"], "uncertain")
        # 轮 1 还有 uncertain，轮 2 绝不提前开
        self.assertEqual(disp.get_work_order("o3_r2")["status"], "pending")
        self.assertEqual(len([r for r in fake_conn.get_received_requests() if r["order_id"] == "o3_r2"]), 0)

        # 推进到上限 -> 即使 max_in_flight_orders=1，原发送不再挡住补发，补发一次也没回音
        self.clock.advance(11.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o2_g02")["status"], "uncertain")
        self.assertEqual(disp.get_work_order("o2_g02")["reissue_used"], 1)

        # 再推进到上限 -> 第一份记没办成，第二份照常发出，第二份也没回音
        self.clock.advance(11.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o2_g02")["status"], "uncertain")
        g02_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o2_g02"]
        self.assertEqual(len(g02_reqs), 4)  # refused + part0 + part0_reissue + part1

        # 再推进到上限 -> 因整单唯一补发已用完，第二份直接记没办成，不补发！随后轮 1 全部交代，轮 2 开启并办完
        self.clock.advance(11.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o2_g02")["status"], "failed")
        self.assertEqual(len([r for r in fake_conn.get_received_requests() if r["order_id"] == "o2_g02"]), 4)
        self.assertEqual(disp.get_work_order("o3_r2")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("pr2").content["content"], "第二轮成果")
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row9_late_before_vs_after_reissue_duplicate_and_voided_g05(self) -> None:
        """迟件区分补发前后、重复幂等、作废不覆新稿。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(uncertain_wait_seconds=10.0)
        )
        # (a) 结果不明、还没补发前原回件到了 -> 照常收件省下补发
        disp.create_work_order(
            order_id="o_before_reissue",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p_early")],
            max_cost_micros=500_000,
        )
        # (b) 补发成功后原回件才到（即使跨重启）+ 同一回件重复送达
        disp.create_work_order(
            order_id="o_after_reissue",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p_late")],
            max_cost_micros=500_000,
        )
        # (c) 原单作废后旧回件才到
        disp.create_work_order(
            order_id="o_voided",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p_void")],
            max_cost_micros=500_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o_before_reissue", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_after_reissue", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_voided", status="no_response", query_state="unknown"),
            FakeScriptStep(
                match_order_id="o_after_reissue",
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p_late", "补发采用的新稿"),
                actual_cost_micros=200_000,
            ),
        )
        runner.run_until_idle()

        att_early = disp.list_attempts("o_before_reissue")[0]["attempt_id"]
        att_late_orig = disp.list_attempts("o_after_reissue")[0]["attempt_id"]
        att_void_orig = disp.list_attempts("o_voided")[0]["attempt_id"]

        # (a) 在尚未补发前（t=3s）原回件到了 -> 照常收，省下补发！
        self.clock.advance(3.0)
        early_resp = ConnectorResponse(
            attempt_id=att_early,
            status="ok",
            raw_text=HandwrittenSamples.whole_good("p_early", "未补发前送达的原件"),
            actual_cost_micros=180_000,
        )
        fake_conn.enqueue_late_response(early_resp)
        # 同一个回件重复到达
        fake_conn.enqueue_late_response(early_resp)
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_before_reissue")["status"], "completed")
        self.assertEqual(disp.get_work_order("o_before_reissue")["reissue_used"], 0)
        self.assertEqual(store.get_adopted_artifact("p_early").content["content"], "未补发前送达的原件")
        self.assertEqual(len(store.list_artifact_versions("p_early")), 1)  # 重复到达不重复落笔

        # (c) 先把 o_voided 作废，并存入一版新稿
        disp.void_work_order("o_voided", reason="replaced_by_new_version")
        store.save_and_adopt_artifact(
            artifact_id="p_void",
            artifact_kind="whole",
            content={"target_id": "p_void", "content": "已切换的新版本"},
            reason="manual_new",
        )

        # (b) 推进到上限，o_after_reissue 补发成功
        self.clock.advance(10.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_after_reissue")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p_late").content["content"], "补发采用的新稿")

        # 模拟重启后再收到第一次的迟件与作废单的旧回件
        disp.close()
        disp2 = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=FoundationConfig(uncertain_wait_seconds=10.0),
            clock=self.clock,
        )
        self.addCleanup(disp2.close)
        runner2 = BookRunner(disp2)
        fake_conn.enqueue_late_response(
            ConnectorResponse(
                attempt_id=att_late_orig,
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p_late", "迟来的旧稿绝不能覆盖"),
                actual_cost_micros=190_000,
            )
        )
        fake_conn.enqueue_late_response(
            ConnectorResponse(
                attempt_id=att_void_orig,
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p_void", "作废单旧稿绝不能覆盖"),
                actual_cost_micros=160_000,
            )
        )
        runner2.run_until_idle()

        # 均不覆盖新稿，且两次费用都照实结清！
        self.assertEqual(store.get_adopted_artifact("p_late").content["content"], "补发采用的新稿")
        self.assertEqual(store.get_adopted_artifact("p_void").content["content"], "已切换的新版本")
        # 更新假连接侧 final_cost_micros 以便独立核对（模拟对方实际出账与迟件收费一致）
        fake_conn.update_query_result(att_early, query_state="cost_resolved", final_cost_micros=180_000)
        fake_conn.update_query_result(att_late_orig, query_state="cost_resolved", final_cost_micros=190_000)
        fake_conn.update_query_result(att_void_orig, query_state="cost_resolved", final_cost_micros=160_000)
        self.assertEqual(store.recompute_summary()["settled_micros"], 180_000 + 200_000 + 190_000 + 160_000)
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row11_consecutive_failures_voided_skip_stop_in_flight_and_resume(self) -> None:
        """连着失手跳过作废，停止拦新单/再派，在途照收不提前记败。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(consecutive_failure_limit=2, max_in_flight_orders=4)
        )
        # 先构造：o1 失败 -> o_void 作废（跳过，不清零）-> o2 失败 => 触发停止！
        # 同时 o3 在外（模拟在途发回可再派坏件），o4 在外（发回好件，不自动重开），o5 待派绝不发
        disp.create_work_order(order_id="o1", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o_void", round_no=1, process_name="whole", units=[WorkUnit("pv")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o2", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o3", round_no=1, process_name="whole", units=[WorkUnit("p3")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o4", round_no=1, process_name="whole", units=[WorkUnit("p4")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o5", round_no=1, process_name="whole", units=[WorkUnit("p5")], max_cost_micros=300_000)

        # 先把 o3 和 o4 过闸领出（模拟它们在触发停止前已经发在外面了）
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o1", refused=True, raw_text="refused", actual_cost_micros=100_000),
            FakeScriptStep(match_order_id="o2", refused=True, raw_text="refused", actual_cost_micros=100_000),
            FakeScriptStep(match_order_id="o3", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o4", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o3", raw_text=HandwrittenSamples.whole_good("p3", "继续后再派成功"), actual_cost_micros=110_000),
            FakeScriptStep(match_order_id="o5", raw_text=HandwrittenSamples.whole_good("p5", "继续后发出"), actual_cost_micros=110_000),
        )
        # 发 o1（拒答失败 -> consecutive=1）
        c1 = disp.claim_next_attempt()
        assert c1 is not None and c1.order_id == "o1"
        disp.execute_claimed_attempt(c1)
        self.assertEqual(store.get_book_meta()["consecutive_failures"], 1)

        # 作废 o_void（跳过，consecutive 仍为 1）
        disp.void_work_order("o_void")
        self.assertEqual(store.get_book_meta()["consecutive_failures"], 1)

        # 发 o2 之前先让 o3、o4 也在途（用 claim_next_attempt 按序把 o2/o3/o4 领出）
        c2 = disp.claim_next_attempt()
        c3 = disp.claim_next_attempt()
        c4 = disp.claim_next_attempt()
        assert c2 and c3 and c4
        self.assertEqual([c2.order_id, c3.order_id, c4.order_id], ["o2", "o3", "o4"])

        # o3、o4 发出且尚未回件；o2 拒答失败 -> consecutive=2 触发全书停止！
        disp.execute_claimed_attempt(c3)
        disp.execute_claimed_attempt(c4)
        disp.execute_claimed_attempt(c2)
        self.assertEqual(store.get_book_meta()["run_state"], "stopped")
        self.assertEqual(store.get_book_meta()["stop_reason"], "consecutive_failures")

        # 停止后：o5 绝不发；在途的 o3 交回坏件（尚有再派机会）只拦住不发、不提前记没办成；
        # 在途的 o4 交回好件照收照记账、但不自动重新开工！
        att_o3 = disp.list_attempts("o3")[0]["attempt_id"]
        att_o4 = disp.list_attempts("o4")[0]["attempt_id"]
        fake_conn.enqueue_late_response(
            ConnectorResponse(
                attempt_id=att_o3,
                status="ok",
                raw_text='{"kind":"whole","target_id":"p3","text":"错字段"}',
                actual_cost_micros=90_000,
            )
        )
        fake_conn.enqueue_late_response(
            ConnectorResponse(
                attempt_id=att_o4,
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p4", "在途好件照收"),
                actual_cost_micros=95_000,
            )
        )
        runner.run_until_idle()

        self.assertEqual(store.get_book_meta()["run_state"], "stopped")  # 绝不因 o4 成功自动重开
        self.assertEqual(disp.get_work_order("o4")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p4").content["content"], "在途好件照收")
        self.assertEqual(disp.get_work_order("o3")["status"], "pending")  # 不提前记 failed！
        self.assertEqual(disp.get_work_order("o5")["status"], "pending")
        self.assertEqual(fake_conn.count_received_requests(), 4)  # 停止期间 0 次新发送

        # 读者点继续 -> 历史失败记录和已花钱全保留，连着失手从头数，o3 接着再派成功，o5 发出成功
        disp.resume_book()
        self.assertEqual(disp.get_work_order("o1")["status"], "failed")
        self.assertEqual(disp.get_work_order("o2")["status"], "failed")
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o3")["status"], "completed")
        self.assertEqual(disp.get_work_order("o5")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p3").content["content"], "继续后再派成功")
        self.assertEqual(store.get_adopted_artifact("p5").content["content"], "继续后发出")
        self.assertEqual(fake_conn.count_received_requests(), 6)

        fake_conn.update_query_result(att_o3, query_state="cost_resolved", final_cost_micros=90_000)
        fake_conn.update_query_result(att_o4, query_state="cost_resolved", final_cost_micros=95_000)
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_row11_user_stop_blocks_ready_reissue_while_receiving_in_flight(self) -> None:
        """读者按停止瞬间：另一张在途单交来回件照收照记账，正准备补发的原单必须被拦住。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(uncertain_wait_seconds=10.0)
        )
        disp.create_work_order(order_id="o_reissue", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=300_000)
        disp.create_work_order(order_id="o_inflight", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=300_000)
        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o_reissue", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_inflight", status="no_response", query_state="unknown"),
        )
        runner.run_until_idle()
        self.assertEqual(fake_conn.count_received_requests(), 2)

        # 时间跨过上限，o_reissue 已经满足补发条件；此时读者按停止，同时 o_inflight 的回件送达
        self.clock.advance(12.0)
        disp.stop_book("user_stop_during_receive")
        att_inflight = disp.list_attempts("o_inflight")[0]["attempt_id"]
        fake_conn.enqueue_late_response(
            ConnectorResponse(
                attempt_id=att_inflight,
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p2", "停止瞬间送达的在途回件"),
                actual_cost_micros=130_000,
            )
        )
        runner.run_until_idle()

        # 在途回件照收照采用照记账；待补发的 o_reissue 绝不发出（假连接仍只有 2 次）
        self.assertEqual(fake_conn.count_received_requests(), 2)
        self.assertEqual(disp.get_work_order("o_inflight")["status"], "completed")
        self.assertEqual(store.get_adopted_artifact("p2").content["content"], "停止瞬间送达的在途回件")
        self.assertEqual(disp.get_work_order("o_reissue")["status"], "uncertain")
        self.assertEqual(disp.get_work_order("o_reissue")["reissue_used"], 0)
        fake_conn.update_query_result(att_inflight, query_state="cost_resolved", final_cost_micros=130_000)
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_regression_out_of_scope_complete_not_accepted_clear_and_reissue_feedback(self) -> None:
        """越权项但应办全齐绝不发空请求；没受理后受理清零等待不误暂停；再派无回音补发保留毛病说明。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(
                uncertain_wait_seconds=10.0,
                not_accepted_wait_seconds=20.0,
                not_accepted_retry_interval_seconds=5.0,
                consecutive_failure_limit=5,
            )
        )
        # 1. 应办 s1、s2 全部交齐但混入范围外 s99：s99 拒收不入库，s1、s2 采纳，直接 completed 绝不发空 units=[]
        disp.create_work_order(
            order_id="o_oos_full",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("s1"), WorkUnit("s2")],
            max_cost_micros=300_000,
        )
        # 2. 首次没受理 -> t+6s 受理但返回形式坏件 -> t+25s（超过没受理 20s 上限）推进带毛病再派，不得误触发没受理超时暂停；
        #    带毛病再派遇无回音 -> t+36s 补发，核对补发仍带着具体 feedback 毛病说明！
        disp.create_work_order(
            order_id="o_na_then_reissue",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p_fb")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            FakeScriptStep(
                match_order_id="o_oos_full",
                raw_text=HandwrittenSamples.itemized_good([("s1", "齐1"), ("s2", "齐2"), ("s99", "越权串件")]),
                actual_cost_micros=120_000,
            ),
            FakeScriptStep(match_order_id="o_na_then_reissue", status="not_accepted", error_code="429"),
            FakeScriptStep(
                match_order_id="o_na_then_reissue",
                raw_text='{"kind":"whole","target_id":"p_fb","wrong_key":"坏字段"}',
                actual_cost_micros=100_000,
            ),
            FakeScriptStep(match_order_id="o_na_then_reissue", status="no_response", query_state="unknown"),
            FakeScriptStep(
                match_order_id="o_na_then_reissue",
                raw_text=HandwrittenSamples.whole_good("p_fb", "补发带毛病成功"),
                actual_cost_micros=110_000,
            ),
        )

        # 先跑完 o_oos_full 与 o_na_then_reissue 首次没受理
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_oos_full")["status"], "completed")
        self.assertIsNone(store.get_adopted_artifact("s99"))
        self.assertEqual(len([r for r in fake_conn.get_received_requests() if r["order_id"] == "o_oos_full"]), 1)

        # t+6s：o_na_then_reissue 重试被受理但回形式坏件（此时 not_accepted_wait_started_at 必须已清零！）
        self.clock.advance(6.0)
        runner.step()
        self.assertIsNone(disp.get_work_order("o_na_then_reissue")["not_accepted_wait_started_at"])

        # t+25s（距最初没受理已过 31s > 20s）：绝不误触发 not_accepted_timeout 暂停！发出带毛病再派并遇无回音
        self.clock.advance(25.0)
        runner.step()
        self.assertEqual(store.get_book_meta()["run_state"], "running")
        self.assertEqual(disp.get_work_order("o_na_then_reissue")["status"], "uncertain")

        # t+12s：等到结果不明上限后补发一次，核对补发保留了原毛病说明 feedback
        self.clock.advance(12.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_na_then_reissue")["status"], "completed")
        reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "o_na_then_reissue"]
        self.assertEqual([r["attempt_reason"] for r in reqs], ["initial", "initial", "retry_with_feedback", "reissue"])
        self.assertIsNotNone(reqs[2]["feedback"])
        self.assertEqual(reqs[3]["feedback"], reqs[2]["feedback"])
        self._assert_ledger_matches_fake(store, fake_conn)

    def test_t20_regression_superseded_uncertain_cost_query_late_not_accepted_and_quota_reset(self) -> None:
        """已替代不明发送查清更正费用；迟件没受理放额0元；不明查明没受理复位已扣次数。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(uncertain_wait_seconds=10.0, not_accepted_retry_interval_seconds=1.0)
        )
        # 1. o_sup_cost：首次无回音 -> 补发成功 -> 随后 query 查明首次实花 120_000 -> 原地更正总账
        disp.create_work_order(order_id="o_sup_cost", round_no=1, process_name="whole", units=[WorkUnit("p1")], max_cost_micros=500_000)
        # 2. o_late_na：首次无回音 -> 补发成功 -> 随后迟件返回 not_accepted -> 放额 0 元绝不按最高费结算
        disp.create_work_order(order_id="o_late_na", round_no=1, process_name="whole", units=[WorkUnit("p2")], max_cost_micros=500_000)
        # 3. o_reset_q：首次坏件 -> 带毛病再派无回音（暂时记 retry_with_feedback_used=1）-> query 查明对方没受理 -> 复位回 0，仍可带毛病再派
        disp.create_work_order(order_id="o_reset_q", round_no=1, process_name="whole", units=[WorkUnit("p3")], max_cost_micros=300_000)

        fake_conn.enqueue(
            FakeScriptStep(match_order_id="o_sup_cost", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_sup_cost", raw_text=HandwrittenSamples.whole_good("p1", "补发1"), actual_cost_micros=200_000),
            FakeScriptStep(match_order_id="o_late_na", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_late_na", raw_text=HandwrittenSamples.whole_good("p2", "补发2"), actual_cost_micros=200_000),
            FakeScriptStep(match_order_id="o_reset_q", raw_text='{"kind":"whole","target_id":"p3","bad":"x"}', actual_cost_micros=80_000),
            FakeScriptStep(match_order_id="o_reset_q", status="no_response", query_state="unknown"),
            FakeScriptStep(match_order_id="o_reset_q", raw_text=HandwrittenSamples.whole_good("p3", "复位后再派成功"), actual_cost_micros=90_000),
        )
        runner.run_until_idle()

        # 把 o_reset_q 第二次（retry_with_feedback 无回音）改为 query 查明 not_accepted -> 必须放额并复位 retry_with_feedback_used=0
        retry_atts = [a for a in disp.list_attempts("o_reset_q") if a["attempt_reason"] == "retry_with_feedback"]
        self.assertEqual(len(retry_atts), 1)
        att_reset_retry = retry_atts[0]["attempt_id"]
        self.assertEqual(disp.get_work_order("o_reset_q")["retry_with_feedback_used"], 1)
        fake_conn.update_query_result(att_reset_retry, query_state="not_accepted")
        runner.step()
        self.assertEqual(disp.get_work_order("o_reset_q")["retry_with_feedback_used"], 0)
        self.assertEqual(disp.get_work_order("o_reset_q")["status"], "pending")

        # 推进时钟让 o_sup_cost、o_late_na 补发成功，o_reset_q 也完成带毛病再派
        self.clock.advance(12.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_sup_cost")["status"], "completed")
        self.assertEqual(disp.get_work_order("o_late_na")["status"], "completed")
        self.assertEqual(disp.get_work_order("o_reset_q")["status"], "completed")

        # 此时 o_sup_cost 首次和 o_late_na 首次均已 is_superseded=1 且处于 uncertain_charged(各500_000)
        att_sup_first = disp.list_attempts("o_sup_cost")[0]["attempt_id"]
        att_late_na_first = disp.list_attempts("o_late_na")[0]["attempt_id"]
        fake_conn.update_query_result(att_sup_first, query_state="cost_resolved", final_cost_micros=120_000)
        fake_conn.enqueue_late_response(
            ConnectorResponse(attempt_id=att_late_na_first, status="not_accepted", error_code="late_429")
        )
        runner.run_until_idle()

        # 核对总账：o_sup_cost(120k + 200k) + o_late_na(0 + 200k) + o_reset_q(80k + 0 + 90k) = 690_000！
        summary = store.recompute_summary()
        self.assertEqual(summary["uncertain_charged_micros"], 0)
        self.assertEqual(summary["settled_micros"], 690_000)
        self.assertEqual(summary["committed_micros"], 690_000)

    def test_t20_reissue_after_not_accepted_preserves_pending_feedback(self) -> None:
        """带毛病再派->没回音->补发->对方没受理->再试，全程不丢毛病说明，绝不原样重发。"""
        store, fake_conn, disp, runner = self._make_env(
            config=FoundationConfig(
                uncertain_wait_seconds=10.0,
                not_accepted_retry_interval_seconds=2.0,
                not_accepted_wait_seconds=60.0,
            )
        )
        disp.create_work_order(
            order_id="o_fb_chain",
            round_no=1,
            process_name="whole",
            units=[WorkUnit("p1")],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(
            # 1. 首次发出：坏件 -> 触发带毛病再派
            FakeScriptStep(
                match_order_id="o_fb_chain",
                raw_text='{"kind":"whole","target_id":"p1","wrong_key":"坏件"}',
                actual_cost_micros=80_000,
            ),
            # 2. 带毛病再派：无回音 -> 结果不明
            FakeScriptStep(
                match_order_id="o_fb_chain",
                status="no_response",
                query_state="unknown",
            ),
            # 3. 补发：对方明说没受理 -> 放额回待派
            FakeScriptStep(
                match_order_id="o_fb_chain",
                status="not_accepted",
                error_code="429_busy",
            ),
            # 4. 没受理后再试：成功
            FakeScriptStep(
                match_order_id="o_fb_chain",
                raw_text=HandwrittenSamples.whole_good("p1", "最终成功"),
                actual_cost_micros=100_000,
            ),
        )

        # 第 1、2 次：坏件 -> 带毛病再派无回音
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_fb_chain")["status"], "uncertain")

        # 跨过结果不明等待上限 -> 第 3 次补发遇到 not_accepted
        self.clock.advance(12.0)
        runner.step()
        self.assertEqual(disp.get_work_order("o_fb_chain")["status"], "pending")

        # 跨过没受理冷却期 -> 第 4 次再次发送成功
        self.clock.advance(5.0)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("o_fb_chain")["status"], "completed")

        reqs = fake_conn.get_received_requests()
        self.assertEqual(len(reqs), 4)
        self.assertIsNone(reqs[0]["feedback"])
        self.assertIsNotNone(reqs[1]["feedback"])
        self.assertEqual(reqs[2]["feedback"], reqs[1]["feedback"])
        # 关键断言：补发遇没受理后再试，绝不能丢掉毛病说明！
        self.assertIsNotNone(reqs[3]["feedback"])
        self.assertEqual(reqs[3]["feedback"], reqs[1]["feedback"])
        self._assert_ledger_matches_fake(store, fake_conn)


if __name__ == "__main__":
    unittest.main()
