"""程序不该查出来的错边界测试。

内容上的错（漏注、归属挂错、段落对调、否定译反之类），都用假工序摆出来。
全部明确验证：只要手续合格，程序照办、收下、采用、落笔与模型明确决定一致，绝不报错、绝不拦截。
"""

from __future__ import annotations

import unittest

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.connector import (
    ConnectorRegistry,
    FakeConnector,
    FakeScriptStep,
    HandwrittenSamples,
)
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


class TestContentErrorsBoundary(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("content_boundary_")
        self.addCleanup(rmtree_safe, self.tmp_root)

    def _run_single_order(
        self,
        *,
        process_name: str,
        units: list[WorkUnit],
        raw_text: str,
    ) -> tuple[BookStore, FakeConnector, BookDispatcher]:
        book_dir = self.tmp_root / f"book_{process_name}_{len(units)}_{abs(hash(raw_text)) % 100000}"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_cb",
            title="职责边界测试书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        disp.create_work_order(
            order_id="o_cb",
            round_no=1,
            process_name=process_name,
            units=units,
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(FakeScriptStep(status="ok", raw_text=raw_text, actual_cost_micros=100_000))
        runner.run_until_idle()
        return store, fake_conn, disp

    def test_whole_omits_marginal_note_program_accepts_without_error(self) -> None:
        """整件交漏掉原图旁注但格式合格：程序照办、不报错。"""
        # 原文含旁注，但模型交回的整件漏掉了旁注，形式完全合格
        raw = HandwrittenSamples.whole_good("page-1", "仅含正文，悄悄漏掉了一整条页边旁注")
        store, fake_conn, disp = self._run_single_order(
            process_name="whole",
            units=[WorkUnit("page-1", payload={"source_hint": "正文+页边旁注"})],
            raw_text=raw,
        )
        self.assertEqual(disp.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(
            store.get_adopted_artifact("page-1").content["content"],
            "仅含正文，悄悄漏掉了一整条页边旁注",
        )

    def test_whole_wrong_attribution_and_wrong_seam_decision_program_follows(self) -> None:
        """归属挂错一组或接续判断错误但手续合格：程序照办、不报错。"""
        wrong_relations = [
            {"from": "person_ivanov", "to": "wrong_marginal_group_B", "relation": "belongs_to"},
            {"from": "page1_block_end", "to": "page2_unrelated_heading", "relation": "seam_join"},
        ]
        raw = HandwrittenSamples.whole_good(
            "page-2",
            "全部人名逐字抄对，但归属挂错一组且骑缝决定接错",
            relations=wrong_relations,
        )
        store, fake_conn, disp = self._run_single_order(
            process_name="whole",
            units=[WorkUnit("page-2")],
            raw_text=raw,
        )
        self.assertEqual(disp.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        adopted = store.get_adopted_artifact("page-2")
        self.assertEqual(adopted.content["relations"], wrong_relations)

        # 本来有接续，却明确交回没有接续（relations=[]）同样手续合格、照办不报错
        raw_no_seam = HandwrittenSamples.whole_good(
            "page-3",
            "本页实际跨页接续，但模型明确交回没有接续",
            relations=[],
        )
        store2, fake_conn2, disp2 = self._run_single_order(
            process_name="whole",
            units=[WorkUnit("page-3")],
            raw_text=raw_no_seam,
        )
        self.assertEqual(disp2.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn2.count_received_requests(), 1)
        self.assertEqual(store2.get_adopted_artifact("page-3").content["relations"], [])

    def test_itemized_swapped_adjacent_segments_program_accepts_without_error(self) -> None:
        """逐项交身份一个不少、相邻两段内容对调：程序照办、不报错。"""
        raw = HandwrittenSamples.itemized_good(
            [
                ("seg-1", "这其实是第二段的译文"),
                ("seg-2", "这其实是第一段的译文"),
            ]
        )
        store, fake_conn, disp = self._run_single_order(
            process_name="itemized",
            units=[
                WorkUnit("seg-1", payload={"source": "First paragraph."}),
                WorkUnit("seg-2", payload={"source": "Second paragraph."}),
            ],
            raw_text=raw,
        )
        self.assertEqual(disp.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(store.get_adopted_artifact("seg-1").content["content"], "这其实是第二段的译文")
        self.assertEqual(store.get_adopted_artifact("seg-2").content["content"], "这其实是第一段的译文")

    def test_itemized_negation_flipped_and_wrong_number_program_accepts_without_error(self) -> None:
        """把“不允许”译成“允许”、两万译成十二万：程序不添数字或语义判断，照办不报错。"""
        raw = HandwrittenSamples.itemized_good(
            [
                ("seg-neg", "法律明确允许此项行为，共拨款十二万金币。"),
            ]
        )
        store, fake_conn, disp = self._run_single_order(
            process_name="itemized",
            units=[
                WorkUnit("seg-neg", payload={"source": "The law forbids this; 20,000 gold coins."})
            ],
            raw_text=raw,
        )
        self.assertEqual(disp.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        self.assertEqual(
            store.get_adopted_artifact("seg-neg").content["content"],
            "法律明确允许此项行为，共拨款十二万金币。",
        )

    def test_explicit_decision_flips_meaning_program_executes_without_blocking(self) -> None:
        """已有旧稿，手续合格的明确决定把否定改成肯定：程序照决定换版落笔、不报错。"""
        book_dir = self.tmp_root / "book_flip_decision"
        store = BookStore.create_book(
            book_dir,
            book_id="bk_flip",
            title="改反意思边界书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=5_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        self.addCleanup(store.close)
        self.addCleanup(fake_conn.close)
        self.addCleanup(disp.close)

        v1 = store.save_and_adopt_artifact(
            artifact_id="seg-rev",
            artifact_kind="itemized",
            content={"id": "seg-rev", "content": "他未曾出席会议。"},
            reason="initial_version",
        )
        raw = HandwrittenSamples.itemized_good(
            [("seg-rev", "经定稿确认：他确实出席了会议。")]
        )
        disp.create_work_order(
            order_id="o_cb",
            round_no=1,
            process_name="itemized",
            units=[WorkUnit("seg-rev", payload={"old_text": "他未曾出席会议。"})],
            max_cost_micros=300_000,
        )
        fake_conn.enqueue(FakeScriptStep(status="ok", raw_text=raw, actual_cost_micros=100_000))
        runner.run_until_idle()

        self.assertEqual(disp.get_work_order("o_cb")["status"], "completed")
        self.assertEqual(fake_conn.count_received_requests(), 1)
        adopted = store.get_adopted_artifact("seg-rev")
        self.assertNotEqual(adopted.version_id, v1)
        self.assertEqual(adopted.content["content"], "经定稿确认：他确实出席了会议。")


if __name__ == "__main__":
    unittest.main()
