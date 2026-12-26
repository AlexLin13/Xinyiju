"""坏件和材料的回归：字段类型、每步材料、身份拼接、复看冲突、记号、坏字符，和一张坏件总表。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from tests.helpers import REPO_ROOT, make_temp_dir, plain_segment, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "work_order_c"


class MutableClock:
    def __init__(self, start: float = 3000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _good_transcribe_blk(label: str = "b1", **overrides: Any) -> dict[str, Any]:
    blk: dict[str, Any] = {
        "label": label,
        "role": "正文",
        "text": "Sample text",
        "pos": "上部",
        "note_no": "",
        "head_stamp": "",
        "tail_stamp": "",
        "belongs_to": [],
        "box": None,
    }
    blk.update(overrides)
    return blk


class TestWorkOrderCReworkDispatch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("woc_rework_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _make_env(
        self,
        name: str,
        *,
        budget_limit_micros: int = 10_000_000,
        config: FoundationConfig | None = None,
        clock: MutableClock | None = None,
    ) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner]:
        book_dir = self.tmp_root / name
        store = BookStore.create_book(
            book_dir,
            book_id=name,
            title=f"坏件测试-{name}",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=budget_limit_micros,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=config or FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
            clock=clock,
        )
        runner = BookRunner(disp)
        return store, fake_conn, disp, runner

    # --- 字段类型交错不卡死整本书 ---

    def test_item1_field_type_mismatch_and_huge_int_do_not_hang_book(self) -> None:
        """role/prev_role/next_role/join_mode/position 传非字符串，及 box/zoom_request 超大整数，均照形式坏件办，首笔结清、再派收好件、邻单正常办完。"""
        cases: list[dict[str, Any]] = [
            {
                "tag": "transcribe_role_list",
                "process": "transcribe",
                "units": [WorkUnit("p1")],
                "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": []}},
                "bad_raw": json.dumps(
                    {
                        "blocks": [_good_transcribe_blk(role=["正文"])],
                        "blank": False,
                        "zoom_request": None,
                        "seam_doubts": [],
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps(
                    {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                    ensure_ascii=False,
                ),
            },
            {
                "tag": "seam_prev_role_list",
                "process": "seam_observe",
                "units": [WorkUnit("p1_p2")],
                "step_materials": {"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                "bad_raw": json.dumps(
                    {
                        "seams": [
                            {
                                "prev_pos": "页底",
                                "prev_role": ["正文"],
                                "prev_tail": "end",
                                "next_pos": "页顶",
                                "next_role": "正文",
                                "next_head": "start",
                                "join_mode": "加一个空格接",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps({"seams": []}, ensure_ascii=False),
            },
            {
                "tag": "seam_next_role_dict",
                "process": "seam_observe",
                "units": [WorkUnit("p1_p2")],
                "step_materials": {"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                "bad_raw": json.dumps(
                    {
                        "seams": [
                            {
                                "prev_pos": "页底",
                                "prev_role": "正文",
                                "prev_tail": "end",
                                "next_pos": "页顶",
                                "next_role": {"k": "正文"},
                                "next_head": "start",
                                "join_mode": "加一个空格接",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps({"seams": []}, ensure_ascii=False),
            },
            {
                "tag": "seam_join_mode_list",
                "process": "seam_observe",
                "units": [WorkUnit("p1_p2")],
                "step_materials": {"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                "bad_raw": json.dumps(
                    {
                        "seams": [
                            {
                                "prev_pos": "页底",
                                "prev_role": "正文",
                                "prev_tail": "end",
                                "next_pos": "页顶",
                                "next_role": "正文",
                                "next_head": "start",
                                "join_mode": ["加一个空格接"],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps({"seams": []}, ensure_ascii=False),
            },
            {
                "tag": "proofread_position_list",
                "process": "proofread",
                "units": [WorkUnit("p1")],
                "step_materials": {
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {
                        "draft_segments": [{"segment_id": "U0001", "text": "hello"}],
                        "skipped_blocks": [],
                    },
                },
                "step1_raw": json.dumps({"status": "已看完", "notes": ""}, ensure_ascii=False),
                "bad_raw": json.dumps(
                    {
                        "doubts": [
                            {
                                "segment_id": "U0001",
                                "quote": "hello",
                                "position": ["这段之内"],
                                "issue": "疑有误",
                                "evidence": "原页第 1 行",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps({"doubts": []}, ensure_ascii=False),
            },
            {
                "tag": "transcribe_box_huge_int",
                "process": "transcribe",
                "units": [WorkUnit("p5")],
                "step_materials": {"step1": {"full_page": "p5.png", "expected_stamps": []}},
                "bad_raw": json.dumps(
                    {
                        "blocks": [_good_transcribe_blk(role="图", box=[0, 0, 10**400, 1])],
                        "blank": False,
                        "zoom_request": None,
                        "seam_doubts": [],
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps(
                    {"blocks": [_good_transcribe_blk(role="图", box=[0.1, 0.2, 0.8, 0.9])], "blank": False, "zoom_request": None, "seam_doubts": []},
                    ensure_ascii=False,
                ),
            },
            {
                "tag": "transcribe_zoom_huge_int",
                "process": "transcribe",
                "units": [WorkUnit("p1")],
                "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": []}},
                "bad_raw": json.dumps(
                    {
                        "blocks": [],
                        "blank": False,
                        "zoom_request": {"x1": 0, "y1": 0, "x2": 10**400, "y2": 1, "reason": "看不清"},
                        "seam_doubts": [],
                    },
                    ensure_ascii=False,
                ),
                "good_raw": json.dumps(
                    {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                    ensure_ascii=False,
                ),
            },
            {
                "tag": "transcribe_5000_digit_int",
                "process": "transcribe",
                "units": [WorkUnit("p1")],
                "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": []}},
                "bad_raw": '{"blocks":[{"label":"b1","role":"图","text":"","pos":"中部","note_no":"","head_stamp":"","tail_stamp":"","belongs_to":[],"box":[0,0,' + ("9" * 5000) + ',1]}],"blank":false,"zoom_request":null,"seam_doubts":[]}',
                "good_raw": json.dumps(
                    {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                    ensure_ascii=False,
                ),
            },
            {
                "tag": "seam_deep_nested_json",
                "process": "seam_observe",
                "units": [WorkUnit("p1_p2")],
                "step_materials": {"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                "bad_raw": '{"seams":' + ("[" * 3000) + ("]" * 3000) + "}",
                "good_raw": json.dumps({"seams": []}, ensure_ascii=False),
            },
        ]

        for case in cases:
            with self.subTest(case=case["tag"]):
                store, fake_conn, disp, runner = self._make_env(f"i1_{case['tag']}")
                try:
                    disp.create_work_order(
                        order_id="target_ord",
                        round_no=1,
                        process_name=case["process"],
                        units=case["units"],
                        max_cost_micros=100_000,
                        step_materials=case["step_materials"],
                    )
                    # 旁边另一张正常单
                    disp.create_work_order(
                        order_id="neighbor_ord",
                        round_no=1,
                        process_name="seam_observe",
                        units=[WorkUnit("p9_p10")],
                        max_cost_micros=100_000,
                        step_materials={"step1": {"prev_page_image": "p9.png", "next_page_image": "p10.png"}},
                    )

                    if "step1_raw" in case:
                        fake_conn.enqueue(
                            FakeScriptStep(
                                match_order_id="target_ord",
                                status="ok",
                                raw_text=case["step1_raw"],
                                actual_cost_micros=10_000,
                            )
                        )
                    fake_conn.enqueue(
                        FakeScriptStep(
                            match_order_id="target_ord",
                            status="ok",
                            raw_text=case["bad_raw"],
                            actual_cost_micros=15_000,
                        ),
                        FakeScriptStep(
                            match_order_id="target_ord",
                            status="ok",
                            raw_text=case["good_raw"],
                            actual_cost_micros=20_000,
                        ),
                        FakeScriptStep(
                            match_order_id="neighbor_ord",
                            status="ok",
                            raw_text=json.dumps({"seams": []}, ensure_ascii=False),
                            actual_cost_micros=12_000,
                        ),
                    )
                    runner.run_until_idle()

                    self.assertEqual(disp.get_work_order("target_ord")["status"], "completed")
                    self.assertEqual(disp.get_work_order("neighbor_ord")["status"], "completed")

                    atts = disp.list_attempts("target_ord")
                    self.assertTrue(all(a["accounting_state"] == "settled" for a in atts))
                    expected_settled = (10_000 if "step1_raw" in case else 0) + 15_000 + 20_000 + 12_000
                    summary = store.recompute_summary()
                    self.assertEqual(summary["reserved_micros"], 0)
                    self.assertEqual(summary["settled_micros"], expected_settled)

                    reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "target_ord"]
                    self.assertEqual(reqs[-1]["attempt_reason"], "retry_with_feedback")
                    self.assertTrue(reqs[-1]["feedback"])
                finally:
                    disp.close()
                    fake_conn.close()
                    store.close()

    # --- 每步材料严格管住 + 补局部图 ---

    def test_item2_step_materials_missing_smuggling_overwrite_and_deferred_zoom(self) -> None:
        """漏给开单即报错；未登记字段不发不夹带；第二步不能顶掉第一步与 previous_steps；照录放大按“收一步->补局部图->发二步”顺序。"""
        store, fake_conn, disp, runner = self._make_env("i2_mat")
        try:
            # 1. 漏给必需材料 -> 开单当场报错
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_pr_no_mat",
                    round_no=1,
                    process_name="proofread",
                    units=[WorkUnit("p1")],
                    max_cost_micros=100_000,
                )
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_pr_no_step2",
                    round_no=1,
                    process_name="proofread",
                    units=[WorkUnit("p1")],
                    max_cost_micros=100_000,
                    step_materials={"step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False}},
                )
            with self.assertRaises(ValueError):
                # 非末页只给 1 张图，必须明写 is_last_page=True 才允许 1 张图
                disp.create_work_order(
                    order_id="bad_pr_one_img_not_last",
                    round_no=1,
                    process_name="proofread",
                    units=[WorkUnit("p1")],
                    max_cost_micros=100_000,
                    step_materials={
                        "step1": {"page_images": ["p1.png"], "is_last_page": False},
                        "step2": {"draft_segments": [], "skipped_blocks": []},
                    },
                )
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_tr_no_stamps",
                    round_no=1,
                    process_name="transcribe",
                    units=[WorkUnit("p1")],
                    max_cost_micros=100_000,
                    step_materials={"step1": {"full_page": "p1.png"}},
                )
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_tl_no_source",
                    round_no=1,
                    process_name="translate",
                    units=[WorkUnit("U0001")],
                    max_cost_micros=100_000,
                )

            # 2. 第二步企图覆盖第一步材料或 previous_steps -> 当场报错
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_pr_overwrite",
                    round_no=1,
                    process_name="proofread",
                    units=[WorkUnit("p1")],
                    max_cost_micros=100_000,
                    step_materials={
                        "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                        "step2": {
                            "page_images": [],
                            "previous_steps": [],
                            "draft_segments": [{"segment_id": "U1", "text": "t"}],
                            "skipped_blocks": [],
                        },
                    },
                )

            # 3. 第一步夹带防御：把 draft_segments/doubts/allowed_segment_ids 塞进 WorkUnit.payload，
            #    第一步实收的整个 request_payload（含 units 与 step_context）里一律不许出现；
            #    且对校认哪些段号从 step2 的 draft_segments 里取，不靠 payload 的 allowed_segment_ids。
            disp.create_work_order(
                order_id="pr_clean",
                round_no=1,
                process_name="proofread",
                units=[
                    WorkUnit(
                        "p1",
                        payload={
                            "draft_segments": [{"segment_id": "LEAK", "text": "leak"}],
                            "doubts": [{"issue": "leak"}],
                            "allowed_segment_ids": ["LEAK"],
                        },
                    )
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {
                        "draft_segments": [{"segment_id": "U_REAL", "text": "real text"}],
                        "skipped_blocks": [],
                    },
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="pr_clean",
                    status="ok",
                    raw_text=json.dumps({"status": "已看完", "notes": "原图清晰"}, ensure_ascii=False),
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(
                    match_order_id="pr_clean",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "doubts": [
                                {
                                    "segment_id": "LEAK",
                                    "quote": "leak",
                                    "position": "这段之内",
                                    "issue": "越界段号",
                                    "evidence": "不应收",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(
                    match_order_id="pr_clean",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "doubts": [
                                {
                                    "segment_id": "U_REAL",
                                    "quote": "real",
                                    "position": "这段之内",
                                    "issue": "真疑问",
                                    "evidence": "原页第 1 行",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
            )
            runner.run_until_idle()
            pr_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "pr_clean"]
            self.assertEqual([r["step_no"] for r in pr_reqs], [1, 2, 2])
            step1_payload_str = json.dumps(pr_reqs[0]["request_payload"], ensure_ascii=False)
            self.assertNotIn("draft_segments", step1_payload_str)
            self.assertNotIn("LEAK", step1_payload_str)
            self.assertNotIn("doubts", step1_payload_str)
            self.assertNotIn("allowed_segment_ids", step1_payload_str)
            # 第二步既有第一步原页，又有程序放入的 previous_steps，又有底本
            self.assertEqual(pr_reqs[1]["step_context"]["page_images"], ["p1.png", "p2.png"])
            self.assertEqual(pr_reqs[1]["step_context"]["previous_steps"][0]["payload"]["notes"], "原图清晰")
            self.assertEqual(pr_reqs[1]["step_context"]["draft_segments"][0]["segment_id"], "U_REAL")

            # 4. 照录放大真实先后：开单只给 step1 -> 收放大请求 -> 局部图未到时不发不占额 -> 补局部图 -> 发第二步办完
            zoom_req = json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.2, "x2": 0.7, "y2": 0.5, "reason": "字迹模糊"},
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            )
            good_tr = json.dumps(
                {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                ensure_ascii=False,
            )
            disp.create_work_order(
                order_id="tr_deferred",
                round_no=2,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": []}},
            )
            fake_conn.enqueue(
                FakeScriptStep(match_order_id="tr_deferred", status="ok", raw_text=zoom_req, actual_cost_micros=10_000),
                FakeScriptStep(match_order_id="tr_deferred", status="ok", raw_text=good_tr, actual_cost_micros=15_000),
            )
            runner.step()  # 完成第 1 步，进入 current_step=2
            self.assertEqual(disp.get_work_order("tr_deferred")["current_step"], 2)
            self.assertEqual(disp.get_work_order("tr_deferred")["status"], "pending")

            # 局部图未到：再次推进不得发出、不得占额
            rep_wait = runner.step()
            self.assertEqual(rep_wait.sent_count, 0)
            self.assertEqual(store.recompute_summary()["reserved_micros"], 0)
            self.assertEqual(
                len([r for r in fake_conn.get_received_requests() if r["order_id"] == "tr_deferred"]),
                1,
            )

            # 补局部图（先验证企图篡改已完成步骤、传布尔 step_no、覆盖 full_page 或 previous_steps 均被拒绝）
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_deferred", 1, {"full_page": "hack.png"})
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_deferred", True, {"zoom_crop": "crop.png"})  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_deferred", 2, {"full_page": "hack.png", "zoom_crop": "crop.png"})
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_deferred", 2, {"previous_steps": [], "zoom_crop": "crop.png"})

            disp.supply_step_materials("tr_deferred", 2, {"zoom_crop": "p1_crop.png"})
            # 已补过的键不能再覆盖
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_deferred", 2, {"zoom_crop": "other.png"})
            runner.step()
            self.assertEqual(disp.get_work_order("tr_deferred")["status"], "completed")
            tr_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "tr_deferred"]
            self.assertEqual([r["step_no"] for r in tr_reqs], [1, 2])
            self.assertEqual(tr_reqs[1]["step_context"]["full_page"], "p1.png")
            self.assertEqual(tr_reqs[1]["step_context"]["expected_stamps"], [])
            self.assertEqual(tr_reqs[1]["step_context"]["zoom_crop"], "p1_crop.png")
            self.assertEqual(
                tr_reqs[1]["step_context"]["previous_steps"][0]["payload"]["zoom_request"]["reason"],
                "字迹模糊",
            )
            # 规范快照导出包含各步材料 step_materials
            snap = json.loads(store.export_canonical_snapshot().decode("utf-8"))
            snap_tr = next(o for o in snap["work_orders"] if o["order_id"] == "tr_deferred")
            self.assertEqual(snap_tr["step_materials"]["step1"]["full_page"], "p1.png")
            self.assertEqual(snap_tr["step_materials"]["step2"]["zoom_crop"], "p1_crop.png")
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 身份拼接不相撞 ---

    def test_item3_collision_free_decision_ids_and_two_column_basis(self) -> None:
        """疑问号 A、B、A+B 同在一件中不互相顶掉；依据 (a:b, c) 与 (a, b:c) 分两栏存不碰撞。"""
        store, fake_conn, disp, runner = self._make_env("i3_collide")
        try:
            # 1. 读页复看与译文复看均测 A、B、A+B
            disp.create_work_order(
                order_id="rr_plus",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("A", payload={"issue": "ia"}),
                    WorkUnit("B", payload={"issue": "ib"}),
                    WorkUnit("A+B", payload={"issue": "iab"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "src"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_plus",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["A", "B"], "action": "维持"},
                                {"doubt_ids": ["A+B"], "action": "仍拿不准"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                )
            )
            disp.create_work_order(
                order_id="trv_plus",
                round_no=1,
                process_name="translation_review",
                units=[
                    WorkUnit("A", payload={"segment_id": "U1", "issue": "ia"}),
                    WorkUnit("B", payload={"segment_id": "U1", "issue": "ib"}),
                    WorkUnit("A+B", payload={"segment_id": "U1", "issue": "iab"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "segments": [{"segment_id": "U1", "source_text": "s", "translation": "t"}]
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="trv_plus",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["A", "B"], "action": "维持"},
                                {"doubt_ids": ["A+B"], "action": "仍拿不准"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                )
            )
            runner.run_until_idle()

            for kind in ("reading_review", "translation_review"):
                arts = store.list_adopted_artifacts(artifact_kind=kind)
                self.assertEqual(len(arts), 2, f"{kind} 应存 2 条独立结论，不得被 A+B 碰撞顶掉")
                by_dids = {tuple(a.content["doubt_ids"]): a for a in arts.values()}
                self.assertIn(("A", "B"), by_dids)
                self.assertIn(("A+B",), by_dids)
                self.assertEqual(by_dids[("A", "B")].content["action"], "维持")
                self.assertEqual(by_dids[("A+B",)].content["action"], "仍拿不准")
                # 每条结论各自仅 1 版历史，绝不是第 2 版顶掉第 1 版
                for aid in arts:
                    vers = store.list_artifact_versions(aid, artifact_kind=kind)
                    self.assertEqual(len(vers), 1)

            # 2. 依据分两栏存：(a:b, c) 与 (a, b:c) 不相撞
            store.save_and_adopt_artifact(artifact_id="c", artifact_kind="a:b", content={"v": 1})
            store.save_and_adopt_artifact(artifact_id="b:c", artifact_kind="a", content={"v": 2})
            with store.immediate_transaction() as conn:
                basis = store.snapshot_basis_versions(conn)
            adopted_list = basis["adopted_artifacts"]
            self.assertIsInstance(adopted_list, list)
            pairs = {(item["artifact_kind"], item["artifact_id"]) for item in adopted_list}
            self.assertIn(("a:b", "c"), pairs)
            self.assertIn(("a", "b:c"), pairs)
            self.assertEqual(len(adopted_list), len(store.list_adopted_artifacts_by_key()))
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 复看混型冲突不漏判 + 段号/骑缝号核对 + 整段重译归属段核对 ---

    def test_item4_review_null_conflict_and_ghost_scope_and_retranslate_segment_match(self) -> None:
        """[A,B]+[B,null]+[C] 触发 B 冲突；GHOST 段号/骑缝号拒收；__START__ 照收；整段重译疑问必须全属该段。"""
        store, fake_conn, disp, runner = self._make_env("i4_review")
        try:
            # 1. 读页复看：[A,B], [B,null], [C] -> 收 C，作废 [A,B]，重问 A,B
            disp.create_work_order(
                order_id="rr_null_conf",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("A", payload={"issue": "ia"}),
                    WorkUnit("B", payload={"issue": "ib"}),
                    WorkUnit("C", payload={"issue": "ic"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "x"}],
                        "seams": [{"seam_id": "S1"}],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_null_conf",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["A", "B"], "action": "维持"},
                                {"doubt_ids": ["B", None], "action": "维持"},
                                {"doubt_ids": ["C"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_null_conf",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["A"], "action": "维持"},
                                {"doubt_ids": ["B"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
            )

            # 2. 读页复看：GHOST 段号/骑缝号拒收，__START__ 照收，只补坏结论管的疑问号
            disp.create_work_order(
                order_id="rr_ghost",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                    WorkUnit("Q4", payload={"issue": "i4"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "x"}],
                        "seams": [{"seam_id": "S1"}],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_ghost",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "改字",
                                    "target_unit_id": "GHOST",
                                    "quote": "x",
                                    "replacement": "y",
                                },
                                {
                                    "doubt_ids": ["Q2"],
                                    "action": "改接续",
                                    "target_seam_id": "GHOST",
                                    "new_join_mode": "不接",
                                },
                                {
                                    "doubt_ids": ["Q3"],
                                    "action": "插入",
                                    "insert_after_unit_id": "__START__",
                                    "insert_page": "本页",
                                    "insert_role": "正文",
                                    "insert_text": "首段",
                                    "insert_belongs_to": [],
                                },
                                {
                                    "doubt_ids": ["Q4"],
                                    "action": "改归属",
                                    "target_unit_id": "U1",
                                    "new_belongs_to": ["GHOST"],
                                },
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_ghost",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["Q1"], "action": "维持"},
                                {"doubt_ids": ["Q2"], "action": "维持"},
                                {"doubt_ids": ["Q4"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
            )

            # 3. 译文复看：[A,B]+[B,null]+[C] 以及 整段重译跨段合并 / GHOST 段号
            disp.create_work_order(
                order_id="trv_checks",
                round_no=1,
                process_name="translation_review",
                units=[
                    WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"}),
                    WorkUnit("TQ2", payload={"segment_id": "U2", "issue": "i2"}),
                    WorkUnit("TQ3", payload={"segment_id": "U1", "issue": "i3"}),
                    WorkUnit("TQ4", payload={"segment_id": "U2", "issue": "i4"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "segments": [
                            {"segment_id": "U1", "source_text": "s1", "translation": "t1"},
                            {"segment_id": "U2", "source_text": "s2", "translation": "t2"},
                        ]
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="trv_checks",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                # TQ1(U1) 和 TQ2(U2) 跨段合交整段重译 U1 -> 拒收
                                {"doubt_ids": ["TQ1", "TQ2"], "action": "整段重译", "segment_id": "U1"},
                                # TQ3 改字指向 GHOST -> 拒收
                                {
                                    "doubt_ids": ["TQ3"],
                                    "action": "改字",
                                    "segment_id": "GHOST",
                                    "quote": "a",
                                    "replacement": "b",
                                },
                                # TQ4 合法 -> 照收
                                {"doubt_ids": ["TQ4"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
                FakeScriptStep(
                    match_order_id="trv_checks",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["TQ1", "TQ3"], "action": "整段重译", "segment_id": "U1"},
                                {"doubt_ids": ["TQ2"], "action": "整段重译", "segment_id": "U2"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=10_000,
                ),
            )

            runner.run_until_idle()

            # 核对 rr_null_conf：第 2 次只补 A、B
            r1 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_null_conf"]
            self.assertEqual(len(r1), 2)
            self.assertEqual([u["unit_id"] for u in r1[1]["sent_units"]], ["A", "B"])

            # 核对 rr_ghost：Q3 (__START__) 第 1 次照收，第 2 次只补 Q1、Q2、Q4
            r2 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_ghost"]
            self.assertEqual(len(r2), 2)
            self.assertEqual([u["unit_id"] for u in r2[1]["sent_units"]], ["Q1", "Q2", "Q4"])

            # 核对 trv_checks：TQ4 第 1 次照收，第 2 次只补 TQ1、TQ2、TQ3
            r3 = [r for r in fake_conn.get_received_requests() if r["order_id"] == "trv_checks"]
            self.assertEqual(len(r3), 2)
            self.assertEqual([u["unit_id"] for u in r3[1]["sent_units"]], ["TQ1", "TQ2", "TQ3"])
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 记号和手续漏洞 ---

    def test_item5_markers_and_formal_holes(self) -> None:
        """禁止模型自编缺口号；放大步校验 seam_doubts 骑缝号；对校“这段之后”quote必须空；插原注note_no不能为空；译文禁全角/空注号。"""
        # 1. 照录自编缺口号 -> 坏件
        r_tr_gap = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [_good_transcribe_blk(text="hello [[缺:G0001]]")],
                    "blank": False,
                    "zoom_request": None,
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            ),
            [WorkUnit("p1")],
            step_context={"full_page": "p1.png", "expected_stamps": []},
        )
        self.assertFalse(r_tr_gap.is_complete_format)

        # 2. 读页复看 insert_text 自编缺口号、replacement 新增缺口号 -> 坏件；replacement 保留 quote 原有号 -> 照收
        rr_ctx = {
            "page_images": ["p1.png"],
            "is_last_page": True,
            "draft_segments": [{"segment_id": "U1", "text": "x [[缺:G0001]]"}],
            "seams": [],
        }
        r_rr_ins_gap = PROCESS_REGISTRY.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "插入",
                            "insert_after_unit_id": "U1",
                            "insert_page": "本页",
                            "insert_role": "正文",
                            "insert_text": "new [[缺:G0002]]",
                            "insert_belongs_to": [],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i"})],
            step_context=rr_ctx,
        )
        self.assertFalse(r_rr_ins_gap.is_complete_format)

        r_rr_rep_new_gap = PROCESS_REGISTRY.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "改字",
                            "target_unit_id": "U1",
                            "quote": "old text",
                            "replacement": "new [[缺:G0009]]",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i"})],
            step_context=rr_ctx,
        )
        self.assertFalse(r_rr_rep_new_gap.is_complete_format)

        r_rr_rep_keep_gap = PROCESS_REGISTRY.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "改字",
                            "target_unit_id": "U1",
                            "quote": "x [[缺:G0001]]",
                            "replacement": "y [[缺:G0001]]",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i"})],
            step_context=rr_ctx,
        )
        self.assertTrue(r_rr_rep_keep_gap.is_complete_format)

        # 3. 放大请求步 seam_doubts 捏造骑缝号 -> 坏件
        r_zoom_ghost = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.1, "x2": 0.5, "y2": 0.5, "reason": "小字"},
                    "seam_doubts": [{"seam_id": "GHOST", "note": "fake"}],
                },
                ensure_ascii=False,
            ),
            [WorkUnit("p1")],
            step_no=1,
            step_context={
                "full_page": "p1.png",
                "expected_stamps": [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail"}],
            },
        )
        self.assertFalse(r_zoom_ghost.is_complete_format)
        self.assertFalse(r_zoom_ghost.is_intermediate_step)

        # 4. 对校 position="这段之后" 时 quote 非空 -> 坏件
        r_pr_after_quote = PROCESS_REGISTRY.validate_response(
            "proofread",
            json.dumps(
                {
                    "doubts": [
                        {
                            "segment_id": "__START__",
                            "quote": "不应有引文",
                            "position": "这段之后",
                            "issue": "漏段",
                            "evidence": "原页首部",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("p1")],
            step_no=2,
            step_context={
                "page_images": ["p1.png"],
                "is_last_page": True,
                "draft_segments": [{"segment_id": "U1", "text": "abc"}],
                "skipped_blocks": [],
            },
        )
        self.assertFalse(r_pr_after_quote.is_complete_format)

        # 5. 插入原注时 insert_note_no 为空串 -> 坏件
        r_rr_empty_note_no = PROCESS_REGISTRY.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "插入",
                            "insert_after_unit_id": "U1",
                            "insert_page": "本页",
                            "insert_role": "原注",
                            "insert_text": "Footnote text",
                            "insert_belongs_to": [],
                            "insert_note_no": "",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i"})],
            step_context=rr_ctx,
        )
        self.assertFalse(r_rr_empty_note_no.is_complete_format)

        # 6. 译文凭空添全角冒号 [[注：3]] 或空 [[注:]] -> 坏件
        for bad_zh in ("译文添[[注：3]]", "译文添[[注:]]", "译文添[[缺：G0001]]", "译文添[[缺:]]"):
            r_tl = PROCESS_REGISTRY.validate_response(
                "translate",
                json.dumps(
                    {"segments": [{"segment_id": "U1", "translation": bad_zh, "new_names": []}]},
                    ensure_ascii=False,
                ),
                [WorkUnit("U1", payload={"source_text": "plain text"})],
            )
            self.assertFalse(r_tl.is_complete_format, f"应当拒收：{bad_zh}")

        # 7. 译文复看改字同用记号规则：不许添未编号【此处识别不清晰】或新增原注记号 [[注:N99]]
        for bad_rep in ("普通【此处识别不清晰】译文", "普通译文[[注:N99]]", "普通译文[[缺:G9999]]"):
            r_trv_bad = PROCESS_REGISTRY.validate_response(
                "translation_review",
                json.dumps(
                    {
                        "decisions": [
                            {
                                "doubt_ids": ["TQ1"],
                                "action": "改字",
                                "segment_id": "U1",
                                "quote": "普通译文",
                                "replacement": bad_rep,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
                step_context={"segments": [{"segment_id": "U1", "source_text": "s", "translation": "普通译文"}]},
            )
            self.assertFalse(r_trv_bad.is_complete_format, f"译文复看改字应当拒收：{bad_rep}")

    # --- 坏字符（孤立代理项 \ud800）不卡死整本书 ---

    def test_item9_bad_surrogate_chars_do_not_hang_book(self) -> None:
        """回件含 \\ud800（JSON 转义与原样字符）均按形式坏件办，首笔结清、再派收好件、邻单正常办完。"""
        for tag, bad_raw in (
            ("escaped_surrogate", '{"blocks":[{"label":"b1","role":"正文","text":"bad \\ud800","pos":"上部","note_no":"","head_stamp":"","tail_stamp":"","belongs_to":[],"box":null}],"blank":false,"zoom_request":null,"seam_doubts":[]}'),
            ("raw_surrogate", '{"blocks":[{"label":"b1","role":"正文","text":"bad \ud800","pos":"上部","note_no":"","head_stamp":"","tail_stamp":"","belongs_to":[],"box":null}],"blank":false,"zoom_request":null,"seam_doubts":[]}'),
        ):
            with self.subTest(tag=tag):
                store, fake_conn, disp, runner = self._make_env(f"i9_{tag}")
                try:
                    disp.create_work_order(
                        order_id="bad_char_ord",
                        round_no=1,
                        process_name="transcribe",
                        units=[WorkUnit("p1")],
                        max_cost_micros=100_000,
                        step_materials={"step1": {"full_page": "p1.png", "expected_stamps": []}},
                    )
                    disp.create_work_order(
                        order_id="neighbor_ord",
                        round_no=1,
                        process_name="seam_observe",
                        units=[WorkUnit("p1_p2")],
                        max_cost_micros=100_000,
                        step_materials={"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                    )
                    good_tr = json.dumps(
                        {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ensure_ascii=False,
                    )
                    fake_conn.enqueue(
                        FakeScriptStep(match_order_id="bad_char_ord", status="ok", raw_text=bad_raw, actual_cost_micros=10_000),
                        FakeScriptStep(match_order_id="bad_char_ord", status="ok", raw_text=good_tr, actual_cost_micros=15_000),
                        FakeScriptStep(match_order_id="neighbor_ord", status="ok", raw_text='{"seams":[]}', actual_cost_micros=12_000),
                    )
                    runner.run_until_idle()

                    self.assertEqual(disp.get_work_order("bad_char_ord")["status"], "completed")
                    self.assertEqual(disp.get_work_order("neighbor_ord")["status"], "completed")
                    summary = store.recompute_summary()
                    self.assertEqual(summary["reserved_micros"], 0)
                    self.assertEqual(summary["settled_micros"], 37_000)
                    # 收过含原始坏字符的回件后，规范快照导出必须仍能成功（不抛 UnicodeEncodeError）
                    snap_bytes = store.export_canonical_snapshot()
                    self.assertTrue(len(snap_bytes) > 0)
                finally:
                    disp.close()
                    fake_conn.close()
                    store.close()

        # 外部错误消息含孤立代理项也不得抛错卡死
        store_err, fake_err, disp_err, runner_err = self._make_env("i9_err_msg")
        try:
            disp_err.create_work_order(
                order_id="err_msg_ord",
                round_no=1,
                process_name="seam_observe",
                units=[WorkUnit("p1_p2")],
                max_cost_micros=100_000,
                step_materials={"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
            )
            fake_err.enqueue(
                FakeScriptStep(status="not_accepted", error_message="gateway bad \ud800 char"),
                FakeScriptStep(status="ok", raw_text='{"seams":[]}', actual_cost_micros=10_000),
            )
            runner_err.step()
            self.assertEqual(disp_err.get_work_order("err_msg_ord")["status"], "pending")
            self.assertTrue(len(store_err.export_canonical_snapshot()) > 0)
        finally:
            disp_err.close()
            fake_err.close()
            store_err.close()

    # --- 坏件表全量端到端共用表 + 单独考“只漏一个疑问号” ---

    def test_item8_isolated_review_missing_single_doubt(self) -> None:
        """单独考“只漏一个疑问号，只补这一个”，不与任何动作字段错误混在一起（两种复看各考一次）。"""
        configs = [
            (
                "reading_review",
                [
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                ],
                {
                    "step1": {
                        "page_images": ["p1.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "x"}],
                        "seams": [],
                    }
                },
            ),
            (
                "translation_review",
                [
                    WorkUnit("Q1", payload={"segment_id": "U1", "issue": "i1"}),
                    WorkUnit("Q2", payload={"segment_id": "U1", "issue": "i2"}),
                    WorkUnit("Q3", payload={"segment_id": "U1", "issue": "i3"}),
                ],
                {
                    "step1": {
                        "segments": [{"segment_id": "U1", "source_text": "s", "translation": "t"}]
                    }
                },
            ),
        ]
        for proc, units, step_mat in configs:
            with self.subTest(process=proc):
                store, fake_conn, disp, runner = self._make_env(f"i8_miss1_{proc}")
                try:
                    disp.create_work_order(
                        order_id="ord_miss1",
                        round_no=1,
                        process_name=proc,
                        units=units,
                        max_cost_micros=80_000,
                        step_materials=step_mat,
                    )
                    # 首件仅交 Q1 与 Q3（纯漏 Q2，无任何其他坏法）
                    first_raw = json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["Q1"], "action": "维持"},
                                {"doubt_ids": ["Q3"], "action": "仍拿不准"},
                            ]
                        },
                        ensure_ascii=False,
                    )
                    second_raw = json.dumps(
                        {"decisions": [{"doubt_ids": ["Q2"], "action": "维持"}]},
                        ensure_ascii=False,
                    )
                    fake_conn.enqueue(
                        FakeScriptStep(status="ok", raw_text=first_raw, actual_cost_micros=11_000),
                        FakeScriptStep(status="ok", raw_text=second_raw, actual_cost_micros=9_000),
                    )
                    runner.run_until_idle()

                    ord_end = disp.get_work_order("ord_miss1")
                    self.assertEqual(ord_end["status"], "completed")
                    self.assertEqual(ord_end["remaining_units"], [])

                    reqs = fake_conn.get_received_requests()
                    self.assertEqual(len(reqs), 2)
                    self.assertEqual([r["step_no"] for r in reqs], [1, 1])
                    self.assertEqual([u["unit_id"] for u in reqs[0]["sent_units"]], ["Q1", "Q2", "Q3"])
                    self.assertEqual([u["unit_id"] for u in reqs[1]["sent_units"]], ["Q2"])
                    self.assertEqual(reqs[1]["attempt_reason"], "retry_with_feedback")
                    self.assertIn("Q2", reqs[1]["feedback"])

                    spec = PROCESS_REGISTRY.get(proc)
                    arts = store.list_adopted_artifacts(artifact_kind=spec.artifact_kind)
                    self.assertEqual(len(arts), 3)
                    self.assertEqual(
                        {tuple(a.content["doubt_ids"]) for a in arts.values()},
                        {("Q1",), ("Q2",), ("Q3",)},
                    )
                    atts = disp.list_attempts("ord_miss1")
                    self.assertEqual([a["reserved_max_cost_micros"] for a in atts], [80_000, 80_000])
                    self.assertEqual([a["actual_cost_micros"] for a in atts], [11_000, 9_000])
                    summary = store.recompute_summary()
                    self.assertEqual(summary["reserved_micros"], 0)
                    self.assertEqual(summary["settled_micros"], 20_000)
                finally:
                    disp.close()
                    fake_conn.close()
                    store.close()

    def test_item8_shared_bad_cases_table_end_to_end(self) -> None:
        """坏件表全部 33 种情形共用一张表走完整派工：逐笔严格核对账态、金额、发送单位、具体毛病、收下内容与来源笔，且坏件绝不进入历史版本。"""
        p1_good = (FIXTURE_ROOT / "good" / "transcribe_p1.json").read_text(encoding="utf-8")
        p1_good_obj = json.loads(p1_good)
        p3_doc = json.loads((FIXTURE_ROOT / "good" / "transcribe_p3.json").read_text(encoding="utf-8"))
        p3_missing_note_obj = {**p3_doc, "blocks": [b for b in p3_doc["blocks"] if b["label"] != "b10"]}
        p3_missing_note = json.dumps(p3_missing_note_obj, ensure_ascii=False)
        bad_escape_raw = (FIXTURE_ROOT / "bad" / "real_invalid_escape_run01_S00320.txt").read_text(
            encoding="utf-8"
        )
        http520 = json.loads(
            (FIXTURE_ROOT / "bad" / "real_http_520_run01_S00334.json").read_text(encoding="utf-8")
        )
        real_empty_seam = (
            FIXTURE_ROOT / "good" / "seam_observe_empty_real_run01_S00002.json"
        ).read_text(encoding="utf-8")

        base_blk = _good_transcribe_blk()
        good_tr_no_stamp_obj = {"blocks": [base_blk], "blank": False, "zoom_request": None, "seam_doubts": []}
        good_tr_no_stamp = json.dumps(good_tr_no_stamp_obj, ensure_ascii=False)
        two_stamps = [
            {"seam_id": "S002", "stamp_id": "S002_前", "position": "tail"},
            {"seam_id": "S003", "stamp_id": "S003_前", "position": "tail"},
        ]
        blk_s2 = _good_transcribe_blk(label="b1", tail_stamp="S002_前")
        blk_s3 = _good_transcribe_blk(label="b2", tail_stamp="S003_前")
        good_tr_two_stamps_obj = {
            "blocks": [blk_s2, blk_s3],
            "blank": False,
            "zoom_request": None,
            "seam_doubts": [],
        }
        good_tr_two_stamps = json.dumps(good_tr_two_stamps_obj, ensure_ascii=False)
        p1_stamp = [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail"}]

        rr_spec = PROCESS_REGISTRY.get("reading_review")
        trv_spec = PROCESS_REGISTRY.get("translation_review")

        def _att(
            step_no: int,
            reason: str,
            sent_ids: list[str],
            state: str,
            cost: int | None,
            feedback_kws: list[str] | None,
        ) -> dict[str, Any]:
            return {
                "step_no": step_no,
                "attempt_reason": reason,
                "sent_unit_ids": sent_ids,
                "accounting_state": state,
                "actual_cost_micros": cost,
                "feedback_must_contain": feedback_kws,
            }

        # 共用参数化坏件表：每一行都走完整的 FakeConnector + BookRunner 派工闭环，逐笔、逐项严格比对
        table: list[dict[str, Any]] = [
            # 1. 真回件非法转义 run01_S00320
            {
                "name": "real_invalid_escape",
                "process": "transcribe",
                "units": [WorkUnit("p1")],
                "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": p1_stamp}},
                "steps": [
                    FakeScriptStep(status="ok", raw_text=bad_escape_raw, actual_cost_micros=10_000),
                    FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=15_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p1"], "settled", 10_000, None),
                    _att(1, "retry_with_feedback", ["p1"], "settled", 15_000, ["语法错误"]),
                ],
                "expect_settled": 25_000,
                "expect_salvaged_count": 1,
                "expect_adopted": {("transcribe", "p1"): (1, p1_good_obj)},
                "expect_absent_in_history": ["\\u"],
            },
            # 2. HTTP 520 没有回音（等上限前不补，等上限后补发一次）
            {
                "name": "http_520_no_response",
                "process": "seam_observe",
                "units": [WorkUnit("p2_p3")],
                "step_materials": {"step1": {"prev_page_image": "p2.png", "next_page_image": "p3.png"}},
                "max_cost": 120_000,
                "steps": [
                    FakeScriptStep(
                        status=http520["connector_status"],
                        error_code=http520["error_code"],
                        error_message=http520["error_message"],
                        query_state="unknown",
                    ),
                    FakeScriptStep(status="ok", raw_text=real_empty_seam, actual_cost_micros=11_000),
                ],
                "advance_clock_after_step1": 15.0,
                "expect_attempts": [
                    _att(1, "initial", ["p2_p3"], "uncertain_charged", None, None),
                    _att(1, "reissue", ["p2_p3"], "settled", 11_000, None),
                ],
                "expect_settled": 11_000,
                "expect_uncertain_charged": 120_000,
                "expect_adopted": {("seam_observe", "p2_p3"): (1, {"seams": []})},
            },
            # 3. 回件为空（坏件）-> 再派正常空列表（办完）
            {
                "name": "empty_response_then_empty_list",
                "process": "seam_observe",
                "units": [WorkUnit("p4_p5")],
                "step_materials": {"step1": {"prev_page_image": "p4.png", "next_page_image": "p5.png"}},
                "steps": [
                    FakeScriptStep(status="ok", raw_text="   ", actual_cost_micros=5_000),
                    FakeScriptStep(status="ok", raw_text=real_empty_seam, actual_cost_micros=6_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p4_p5"], "settled", 5_000, None),
                    _att(1, "retry_with_feedback", ["p4_p5"], "settled", 6_000, ["回件为空"]),
                ],
                "expect_settled": 11_000,
                "expect_adopted": {("seam_observe", "p4_p5"): (1, {"seams": []})},
            },
            # 4. 照录写到一半截断 -> 留底、整页再派、不拼
            {
                "name": "transcribe_truncated_halfway",
                "process": "transcribe",
                "units": [WorkUnit("p1")],
                "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": p1_stamp}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text='{"blocks":[{"label":"b1","role":"正文","text":"截断半截',
                        truncated=True,
                        actual_cost_micros=10_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=p1_good, actual_cost_micros=20_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p1"], "settled", 10_000, None),
                    _att(1, "retry_with_feedback", ["p1"], "settled", 20_000, ["截断"]),
                ],
                "expect_settled": 30_000,
                "expect_salvaged_count": 1,
                "expect_adopted": {("transcribe", "p1"): (1, p1_good_obj)},
                "expect_absent_in_history": ["截断半截"],
            },
            # 5. 照录结构各种错（label重复、belongs_to指空、图缺box、框左右/上下颠倒、框零宽/零高、非法形态、放大框颠倒）
            *[
                {
                    "name": f"transcribe_struct_{tag}",
                    "process": "transcribe",
                    "units": [WorkUnit("p1")],
                    "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": []}},
                    "steps": [
                        FakeScriptStep(
                            status="ok",
                            raw_text=json.dumps(payload, ensure_ascii=False),
                            actual_cost_micros=9_000,
                        ),
                        FakeScriptStep(status="ok", raw_text=good_tr_no_stamp, actual_cost_micros=11_000),
                    ],
                    "expect_attempts": [
                        _att(1, "initial", ["p1"], "settled", 9_000, None),
                        _att(1, "retry_with_feedback", ["p1"], "settled", 11_000, kws),
                    ],
                    "expect_settled": 20_000,
                    "expect_adopted": {("transcribe", "p1"): (1, good_tr_no_stamp_obj)},
                    "expect_absent_in_history": absent_tokens,
                }
                for tag, kws, payload, absent_tokens in (
                    (
                        "dup_label",
                        ["重复", "b1"],
                        {"blocks": [base_blk, {**base_blk, "text": "BAD_DUP_BLK"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_DUP_BLK"],
                    ),
                    (
                        "bad_belongs",
                        ["不存在的块号", "b99"],
                        {"blocks": [{**base_blk, "belongs_to": ["b99"], "text": "BAD_BELONGS_BLK"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_BELONGS_BLK", "b99"],
                    ),
                    (
                        "fig_no_box",
                        ["box", "长度 4"],
                        {"blocks": [{**base_blk, "role": "图", "box": None, "text": "BAD_NOBOX_FIG"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_NOBOX_FIG"],
                    ),
                    (
                        "box_flip_x",
                        ["0 <= 左 < 右 <= 1", "box"],
                        {"blocks": [{**base_blk, "role": "图", "box": [0.8, 0.2, 0.3, 0.6], "text": "BAD_FLIPX_FIG"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_FLIPX_FIG"],
                    ),
                    (
                        "box_flip_y",
                        ["0 <= 上 < 下 <= 1", "box"],
                        {"blocks": [{**base_blk, "role": "图", "box": [0.1, 0.7, 0.8, 0.2], "text": "BAD_FLIPY_FIG"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_FLIPY_FIG"],
                    ),
                    (
                        "box_zero_w",
                        ["0 <= 左 < 右 <= 1", "box"],
                        {"blocks": [{**base_blk, "role": "图", "box": [0.5, 0.2, 0.5, 0.6], "text": "BAD_ZEROW_FIG"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_ZEROW_FIG"],
                    ),
                    (
                        "box_zero_h",
                        ["0 <= 上 < 下 <= 1", "box"],
                        {"blocks": [{**base_blk, "role": "图", "box": [0.1, 0.4, 0.8, 0.4], "text": "BAD_ZEROH_FIG"}], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ["BAD_ZEROH_FIG"],
                    ),
                    (
                        "bad_shape_empty_false",
                        ["三种合法形态"],
                        {"blocks": [], "blank": False, "zoom_request": None, "seam_doubts": []},
                        [],
                    ),
                    (
                        "bad_shape_blocks_true",
                        ["三种合法形态"],
                        {"blocks": [{**base_blk, "text": "BAD_BLANK_TRUE_BLK"}], "blank": True, "zoom_request": None, "seam_doubts": []},
                        ["BAD_BLANK_TRUE_BLK"],
                    ),
                    (
                        "zoom_flip_x",
                        ["zoom_request", "x1 < x2"],
                        {"blocks": [], "blank": False, "zoom_request": {"x1": 0.9, "y1": 0.1, "x2": 0.2, "y2": 0.5, "reason": "BAD_ZOOM_FLIP"}, "seam_doubts": []},
                        ["BAD_ZOOM_FLIP"],
                    ),
                )
            ],
            # 6. 半章全部情形与例外
            {
                "name": "stamp_missing_no_doubt",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps({"blocks": [{**blk_s2, "text": "BAD_MISS_STAMP"}], "blank": False, "zoom_request": None, "seam_doubts": []}, ensure_ascii=False),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["p3"], "settled", 11_000, ["S003_前", "S003", "未落印"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
                "expect_absent_in_history": ["BAD_MISS_STAMP"],
            },
            {
                "name": "stamp_missing_with_matching_doubt_accepted",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [blk_s2], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S003", "note": "xyz"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=11_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 11_000, None),
                ],
                "expect_settled": 11_000,
                "expect_adopted": {
                    ("transcribe", "p3"): (
                        0,
                        {"blocks": [blk_s2], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S003", "note": "xyz"}]},
                    )
                },
            },
            {
                "name": "stamp_wrong_seam_doubt_cannot_excuse",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [{**blk_s2, "text": "BAD_WRONG_SEAM_DOUBT"}], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S002", "note": "wrong"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["p3"], "settled", 11_000, ["S003_前", "S003", "未落印"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
                "expect_absent_in_history": ["BAD_WRONG_SEAM_DOUBT"],
            },
            {
                "name": "stamp_duplicate_placed",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [blk_s2, {**blk_s3, "text": "BAD_DUP_STAMP", "tail_stamp": "S002_前"}], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S003", "note": "x"}, {"seam_id": "S002", "note": "y"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["p3"], "settled", 11_000, ["S002_前", "重复落印"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
                "expect_absent_in_history": ["BAD_DUP_STAMP"],
            },
            {
                "name": "stamp_fabricated_id",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [blk_s2, blk_s3, _good_transcribe_blk(label="b3", text="BAD_FAB_STAMP", head_stamp="S999_后")], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S999", "note": "fake"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["p3"], "settled", 11_000, ["S999", "S999_后", "捏造"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
                "expect_absent_in_history": ["BAD_FAB_STAMP", "S999_后"],
            },
            {
                "name": "stamp_fabricated_seam_doubt_only",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [{**blk_s2, "text": "BAD_FAB_SEAM_ONLY"}, blk_s3], "blank": False, "zoom_request": None, "seam_doubts": [{"seam_id": "S999", "note": "invented"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["p3"], "settled", 11_000, ["S999", "捏造"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
                "expect_absent_in_history": ["BAD_FAB_SEAM_ONLY", "invented"],
            },
            {
                "name": "stamp_zoom_step_exempt_then_supply_crop",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "blocks": [],
                                "blank": False,
                                "zoom_request": {"x1": 0.1, "y1": 0.1, "x2": 0.6, "y2": 0.6, "reason": "不清"},
                                "seam_doubts": [],
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=10_000,
                    ),
                    FakeScriptStep(status="ok", raw_text=good_tr_two_stamps, actual_cost_micros=15_000),
                ],
                "supply_step2_after_step1": {"zoom_crop": "p3_crop.png"},
                "expect_attempts": [
                    _att(1, "initial", ["p3"], "settled", 10_000, None),
                    _att(2, "initial", ["p3"], "settled", 15_000, None),
                ],
                "expect_settled": 25_000,
                "expect_adopted": {("transcribe", "p3"): (1, good_tr_two_stamps_obj)},
            },
            # 7b. 复看合交冲突（沾边全作废重问、不沾边照收）
            {
                "name": "review_merged_conflict_only_retries_conflicted",
                "process": "reading_review",
                "units": [
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                ],
                "step_materials": {
                    "step1": {
                        "page_images": ["p1.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "t1"}],
                        "seams": [],
                    }
                },
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {
                                        "doubt_ids": ["Q1", "Q2"],
                                        "action": "插入",
                                        "insert_after_unit_id": "U1",
                                        "insert_page": "本页",
                                        "insert_role": "正文",
                                        "insert_text": "BAD_CONFLICT_INSERT",
                                        "insert_belongs_to": [],
                                    },
                                    {"doubt_ids": ["Q2"], "action": "维持"},
                                    {"doubt_ids": ["Q3"], "action": "维持"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=12_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"decisions": [{"doubt_ids": ["Q1", "Q2"], "action": "维持"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=8_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["Q1", "Q2", "Q3"], "settled", 12_000, None),
                    _att(1, "retry_with_feedback", ["Q1", "Q2"], "settled", 8_000, ["Q1", "Q2", "冲突"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {
                    ("reading_review", rr_spec.build_decision_artifact_id("ord", ["Q3"])): (
                        0,
                        {"doubt_ids": ["Q3"], "action": "维持", "decision_id": rr_spec.build_decision_artifact_id("ord", ["Q3"])},
                    ),
                    ("reading_review", rr_spec.build_decision_artifact_id("ord", ["Q1", "Q2"])): (
                        1,
                        {"doubt_ids": ["Q1", "Q2"], "action": "维持", "decision_id": rr_spec.build_decision_artifact_id("ord", ["Q1", "Q2"])},
                    ),
                },
                "expect_absent_in_history": ["BAD_CONFLICT_INSERT"],
            },
            # 7c. 复看动作缺必填（改字无 quote、插图无 insert_box；译文复看整段重译无 segment_id）
            {
                "name": "reading_review_action_missing_fields",
                "process": "reading_review",
                "units": [
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                ],
                "step_materials": {
                    "step1": {
                        "page_images": ["p1.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                        "draft_segments": [{"segment_id": "U1", "text": "t1"}],
                        "seams": [],
                    }
                },
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {"doubt_ids": ["Q1"], "action": "维持"},
                                    {"doubt_ids": ["Q2"], "action": "改字", "target_unit_id": "U1", "replacement": "BAD_NO_QUOTE"},
                                    {
                                        "doubt_ids": ["Q3"],
                                        "action": "插入",
                                        "insert_after_unit_id": "U1",
                                        "insert_page": "本页",
                                        "insert_role": "图",
                                        "insert_text": "BAD_NO_BOX_CAP",
                                        "insert_belongs_to": [],
                                    },
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=13_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {"doubt_ids": ["Q2"], "action": "维持"},
                                    {"doubt_ids": ["Q3"], "action": "仍拿不准"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=7_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["Q1", "Q2", "Q3"], "settled", 13_000, None),
                    _att(1, "retry_with_feedback", ["Q2", "Q3"], "settled", 7_000, ["Q2", "改字", "quote", "Q3", "插入", "insert_box"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {
                    ("reading_review", rr_spec.build_decision_artifact_id("ord", ["Q1"])): (
                        0,
                        {"doubt_ids": ["Q1"], "action": "维持", "decision_id": rr_spec.build_decision_artifact_id("ord", ["Q1"])},
                    ),
                    ("reading_review", rr_spec.build_decision_artifact_id("ord", ["Q2"])): (
                        1,
                        {"doubt_ids": ["Q2"], "action": "维持", "decision_id": rr_spec.build_decision_artifact_id("ord", ["Q2"])},
                    ),
                    ("reading_review", rr_spec.build_decision_artifact_id("ord", ["Q3"])): (
                        1,
                        {"doubt_ids": ["Q3"], "action": "仍拿不准", "decision_id": rr_spec.build_decision_artifact_id("ord", ["Q3"])},
                    ),
                },
                "expect_absent_in_history": ["BAD_NO_QUOTE", "BAD_NO_BOX_CAP"],
            },
            {
                "name": "translation_review_retranslate_missing_segment_id",
                "process": "translation_review",
                "units": [
                    WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"}),
                    WorkUnit("TQ2", payload={"segment_id": "U2", "issue": "i2"}),
                ],
                "step_materials": {
                    "step1": {
                        "segments": [
                            {"segment_id": "U1", "source_text": "s1", "translation": "t1"},
                            {"segment_id": "U2", "source_text": "s2", "translation": "t2"},
                        ]
                    }
                },
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {"doubt_ids": ["TQ1"], "action": "维持"},
                                    {"doubt_ids": ["TQ2"], "action": "整段重译"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=11_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"decisions": [{"doubt_ids": ["TQ2"], "action": "整段重译", "segment_id": "U2"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["TQ1", "TQ2"], "settled", 11_000, None),
                    _att(1, "retry_with_feedback", ["TQ2"], "settled", 9_000, ["TQ2", "整段重译", "segment_id"]),
                ],
                "expect_settled": 20_000,
                "expect_adopted": {
                    ("translation_review", trv_spec.build_decision_artifact_id("ord", ["TQ1"])): (
                        0,
                        {"doubt_ids": ["TQ1"], "action": "维持", "decision_id": trv_spec.build_decision_artifact_id("ord", ["TQ1"])},
                    ),
                    ("translation_review", trv_spec.build_decision_artifact_id("ord", ["TQ2"])): (
                        1,
                        {"doubt_ids": ["TQ2"], "action": "整段重译", "segment_id": "U2", "decision_id": trv_spec.build_decision_artifact_id("ord", ["TQ2"])},
                    ),
                },
            },
            # 8b. 翻译各类记号坏件与漏 new_names（分独立段考：少注、多注、零记号凭空添、缺口补字、缺口换号、漏 new_names；合法空 new_names 一次收）
            {
                "name": "translate_all_marker_errors_and_missing_new_names",
                "process": "translate",
                "units": [
                    WorkUnit("U1", payload={"source_text": "Plain 1"}),
                    WorkUnit("U2", payload={"source_text": "Missing [[注:N1]]"}),
                    WorkUnit("U3", payload={"source_text": "Extra [[注:N2]]"}),
                    WorkUnit("U4", payload={"source_text": "Zero markers"}),
                    WorkUnit("U5", payload={"source_text": "Gap [[缺:G0001]]"}),
                    WorkUnit("U6", payload={"source_text": "Gap [[缺:G0002]]"}),
                    WorkUnit("U7", payload={"source_text": "Plain 7"}),
                ],
                "step_materials": {},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "segments": [
                                    {"segment_id": "U1", "translation": "第一段合格", "new_names": []},
                                    {"segment_id": "U2", "translation": "少了注号", "new_names": []},
                                    {"segment_id": "U3", "translation": "多了[[注:N2]][[注:N2]]", "new_names": []},
                                    {"segment_id": "U4", "translation": "凭空添[[注:N9]]", "new_names": []},
                                    {"segment_id": "U5", "translation": "缺口补成了字", "new_names": []},
                                    {"segment_id": "U6", "translation": "换了号[[缺:G9999]]", "new_names": []},
                                    {"segment_id": "U7", "translation": "漏交 new_names"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=15_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "segments": [
                                    {"segment_id": "U2", "translation": "补齐[[注:N1]]", "new_names": []},
                                    {"segment_id": "U3", "translation": "正常[[注:N2]]", "new_names": []},
                                    {"segment_id": "U4", "translation": "无多余记号", "new_names": []},
                                    {"segment_id": "U5", "translation": "保留[[缺:G0001]]", "new_names": []},
                                    {"segment_id": "U6", "translation": "保留[[缺:G0002]]", "new_names": []},
                                    {"segment_id": "U7", "translation": "第七段合格", "new_names": []},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=10_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["U1", "U2", "U3", "U4", "U5", "U6", "U7"], "settled", 15_000, None),
                    _att(
                        1,
                        "retry_with_feedback",
                        ["U2", "U3", "U4", "U5", "U6", "U7"],
                        "settled",
                        10_000,
                        [
                            "段 'U2' 记号核对失败：原注记号 [[注:N1]] 次数不符：原文 1 次，译文 0 次",
                            "段 'U3' 记号核对失败：原注记号 [[注:N2]] 次数不符：原文 1 次，译文 2 次",
                            "段 'U4' 记号核对失败：原注记号 [[注:N9]] 次数不符：原文 0 次，译文 1 次",
                            "段 'U5' 记号核对失败：缺口记号 [[缺:G0001]] 次数不符：原文 1 次，译文 0 次",
                            "段 'U6' 记号核对失败：缺口记号 [[缺:G0002]] 次数不符：原文 1 次，译文 0 次；缺口记号 [[缺:G9999]] 次数不符：原文 0 次，译文 1 次",
                            "段 'U7' 字段不合规定：期望 ['new_names', 'segment_id', 'translation']，实际 ['segment_id', 'translation']",
                        ],
                    ),
                ],
                "expect_settled": 25_000,
                "expect_adopted": {
                    ("translation", "U1"): (0, {"segment_id": "U1", "translation": "第一段合格", "new_names": []}),
                    ("translation", "U2"): (1, {"segment_id": "U2", "translation": "补齐[[注:N1]]", "new_names": []}),
                    ("translation", "U3"): (1, {"segment_id": "U3", "translation": "正常[[注:N2]]", "new_names": []}),
                    ("translation", "U4"): (1, {"segment_id": "U4", "translation": "无多余记号", "new_names": []}),
                    ("translation", "U5"): (1, {"segment_id": "U5", "translation": "保留[[缺:G0001]]", "new_names": []}),
                    ("translation", "U6"): (1, {"segment_id": "U6", "translation": "保留[[缺:G0002]]", "new_names": []}),
                    ("translation", "U7"): (1, {"segment_id": "U7", "translation": "第七段合格", "new_names": []}),
                },
                "expect_absent_in_history": [
                    "少了注号",
                    "多了[[注:N2]][[注:N2]]",
                    "凭空添[[注:N9]]",
                    "缺口补成了字",
                    "换了号[[缺:G9999]]",
                    "漏交 new_names",
                ],
            },
            # 9b. 校对带规定外 translation 字段 -> 形式坏件；再派 issue 带改法 -> 照收只当疑问
            {
                "name": "copyedit_extra_field_then_issue_with_suggestion",
                "process": "copyedit",
                "units": [WorkUnit("U1", payload={"source_text": "s1", "translation": "原译文"})],
                "step_materials": {},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"doubts": [{"segment_id": "U1", "quote": "原译文", "issue": "措辞生硬", "translation": "BAD_REWRITE_IN_COPYEDIT"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"doubts": [{"segment_id": "U1", "quote": "原译文", "issue": "建议改为更自然的译法"}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=11_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["U1"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["U1"], "settled", 11_000, ["字段不合规定", "translation"]),
                ],
                "expect_settled": 20_000,
                "expect_not_adopted": ("translation", "U1"),
                "expect_findings_payloads": [
                    {"segment_id": "U1", "quote": "原译文", "issue": "建议改为更自然的译法"}
                ],
                "expect_absent_in_history": ["BAD_REWRITE_IN_COPYEDIT", "措辞生硬"],
            },
            # 7. 对校交错步骤（第 1 步交疑问 -> 只再派第 1 步；第 2 步回已看完 -> 只再派第 2 步）
            {
                "name": "proofread_step1_returns_doubts",
                "process": "proofread",
                "units": [WorkUnit("p1")],
                "step_materials": {
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {"draft_segments": [{"segment_id": "U1", "text": "x"}], "skipped_blocks": []},
                },
                "steps": [
                    FakeScriptStep(status="ok", raw_text='{"doubts":[]}', actual_cost_micros=8_000),
                    FakeScriptStep(status="ok", raw_text='{"status":"已看完","notes":""}', actual_cost_micros=10_000),
                    FakeScriptStep(status="ok", raw_text='{"doubts":[]}', actual_cost_micros=12_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p1"], "settled", 8_000, None),
                    _att(1, "retry_with_feedback", ["p1"], "settled", 10_000, ["对校第一步", "顶层字段"]),
                    _att(2, "initial", ["p1"], "settled", 12_000, None),
                ],
                "expect_settled": 30_000,
                "expect_findings_payloads": [],
            },
            {
                "name": "proofread_step2_returns_viewed",
                "process": "proofread",
                "units": [WorkUnit("p1")],
                "step_materials": {
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {"draft_segments": [{"segment_id": "U1", "text": "x"}], "skipped_blocks": []},
                },
                "steps": [
                    FakeScriptStep(status="ok", raw_text='{"status":"已看完","notes":""}', actual_cost_micros=8_000),
                    FakeScriptStep(status="ok", raw_text='{"status":"已看完","notes":"BAD_STEP2_VIEWED"}', actual_cost_micros=10_000),
                    FakeScriptStep(status="ok", raw_text='{"doubts":[]}', actual_cost_micros=12_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["p1"], "settled", 8_000, None),
                    _att(2, "initial", ["p1"], "settled", 10_000, None),
                    _att(2, "retry_with_feedback", ["p1"], "settled", 12_000, ["对校第二步", "顶层字段"]),
                ],
                "expect_settled": 30_000,
                "expect_findings_payloads": [],
                "expect_absent_in_history": ["BAD_STEP2_VIEWED"],
            },
            # 8. 翻译 new_names 类型不对 + 缺口补字 + 前后文 -> 只补坏段、好的照收、前后文不入库
            {
                "name": "translate_new_names_wrong_type_and_gap_replaced_and_context",
                "process": "translate",
                "units": [
                    WorkUnit("U1", payload={"source_text": "Plain 1"}),
                    WorkUnit("U2", payload={"source_text": "Plain 2"}),
                    WorkUnit("U3", payload={"source_text": "Gap [[缺:G0001]]"}),
                ],
                "step_materials": {},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "segments": [
                                    {"segment_id": "U0", "translation": "前后文", "new_names": []},
                                    {"segment_id": "U1", "translation": "第一段", "new_names": []},
                                    {"segment_id": "U2", "translation": "第二段坏类型", "new_names": "not_a_list"},
                                    {"segment_id": "U3", "translation": "把缺口补成了字", "new_names": []},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=12_000,
                    ),
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "segments": [
                                    {"segment_id": "U2", "translation": "第二段重交", "new_names": []},
                                    {"segment_id": "U3", "translation": "保留[[缺:G0001]]", "new_names": []},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=8_000,
                    ),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["U1", "U2", "U3"], "settled", 12_000, None),
                    _att(
                        1,
                        "retry_with_feedback",
                        ["U2", "U3"],
                        "settled",
                        8_000,
                        [
                            "段号 'U0' 不属于本批翻译范围",
                            "段 'U2' 的 new_names 类型不对",
                            "段 'U3' 记号核对失败：缺口记号 [[缺:G0001]] 次数不符",
                        ],
                    ),
                ],
                "expect_settled": 20_000,
                "expect_not_adopted": ("translation", "U0"),
                "expect_adopted": {
                    ("translation", "U1"): (0, {"segment_id": "U1", "translation": "第一段", "new_names": []}),
                    ("translation", "U2"): (1, {"segment_id": "U2", "translation": "第二段重交", "new_names": []}),
                    ("translation", "U3"): (1, {"segment_id": "U3", "translation": "保留[[缺:G0001]]", "new_names": []}),
                },
                "expect_absent_in_history": ["前后文", "第二段坏类型", "not_a_list", "把缺口补成了字"],
            },
            # 9. 校对拿改稿代替疑问清单 -> 形式坏件，再派正常空列表办完
            {
                "name": "copyedit_replaced_list_with_rewrite",
                "process": "copyedit",
                "units": [WorkUnit("U1", payload={"source_text": "s1", "translation": "t1"})],
                "step_materials": {},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps({"segments": [{"segment_id": "U1", "translation": "BAD_REWRITE_ALT"}]}, ensure_ascii=False),
                        actual_cost_micros=9_000,
                    ),
                    FakeScriptStep(status="ok", raw_text='{"doubts":[]}', actual_cost_micros=11_000),
                ],
                "expect_attempts": [
                    _att(1, "initial", ["U1"], "settled", 9_000, None),
                    _att(1, "retry_with_feedback", ["U1"], "settled", 11_000, ["顶层字段", "doubts"]),
                ],
                "expect_settled": 20_000,
                "expect_findings_payloads": [],
                "expect_absent_in_history": ["BAD_REWRITE_ALT"],
            },
            # 10. 手续全对、内容错：漏一条原注 / 接续判错 / 否定说反（I do not agree. -> 我同意。）-> 一次照收！
            {
                "name": "content_err_missing_footnote_accepted",
                "process": "transcribe",
                "units": [WorkUnit("p3")],
                "step_materials": {"step1": {"full_page": "p3.png", "expected_stamps": two_stamps}},
                "steps": [FakeScriptStep(status="ok", raw_text=p3_missing_note, actual_cost_micros=11_000)],
                "expect_attempts": [_att(1, "initial", ["p3"], "settled", 11_000, None)],
                "expect_settled": 11_000,
                "expect_adopted": {("transcribe", "p3"): (0, p3_missing_note_obj)},
            },
            {
                "name": "content_err_wrong_seam_accepted",
                "process": "seam_observe",
                "units": [WorkUnit("p2_p3")],
                "step_materials": {"step1": {"prev_page_image": "p2.png", "next_page_image": "p3.png"}},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "seams": [
                                    {
                                        "prev_pos": "页底",
                                        "prev_role": "正文",
                                        "prev_tail": "End.",
                                        "next_pos": "页顶",
                                        "next_role": "正文",
                                        "next_head": "New Chapter.",
                                        "join_mode": "去掉连字符直接接",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=11_000,
                    )
                ],
                "expect_attempts": [_att(1, "initial", ["p2_p3"], "settled", 11_000, None)],
                "expect_settled": 11_000,
                "expect_adopted": {
                    ("seam_observe", "p2_p3"): (
                        0,
                        {
                            "seams": [
                                {
                                    "prev_pos": "页底",
                                    "prev_role": "正文",
                                    "prev_tail": "End.",
                                    "next_pos": "页顶",
                                    "next_role": "正文",
                                    "next_head": "New Chapter.",
                                    "join_mode": "去掉连字符直接接",
                                }
                            ]
                        },
                    )
                },
            },
            {
                "name": "content_err_negation_reversed_accepted",
                "process": "translate",
                "units": [WorkUnit("U1", payload={"source_text": "I do not agree."})],
                "step_materials": {},
                "steps": [
                    FakeScriptStep(
                        status="ok",
                        raw_text=json.dumps(
                            {"segments": [{"segment_id": "U1", "translation": "我同意。", "new_names": []}]},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=11_000,
                    )
                ],
                "expect_attempts": [_att(1, "initial", ["U1"], "settled", 11_000, None)],
                "expect_settled": 11_000,
                "expect_adopted": {
                    ("translation", "U1"): (0, {"segment_id": "U1", "translation": "我同意。", "new_names": []})
                },
            },
        ]

        for row in table:
            with self.subTest(case=row["name"]):
                clock = MutableClock(4000.0)
                store, fake_conn, disp, runner = self._make_env(f"tbl_{row['name']}", clock=clock)
                try:
                    max_cost = row.get("max_cost", 100_000)
                    disp.create_work_order(
                        order_id="ord",
                        round_no=1,
                        process_name=row["process"],
                        units=row["units"],
                        max_cost_micros=max_cost,
                        step_materials=row["step_materials"],
                    )
                    fake_conn.enqueue(*row["steps"])

                    if "advance_clock_after_step1" in row:
                        runner.step()
                        self.assertEqual(disp.get_work_order("ord")["status"], "uncertain")
                        # 到期前不补发
                        clock.advance(5.0)
                        rep_mid = runner.step()
                        self.assertEqual(rep_mid.sent_count, 0)
                        self.assertEqual(fake_conn.count_received_requests(), 1)
                        # 到期后补发一次完成
                        clock.advance(row["advance_clock_after_step1"])
                        runner.run_until_idle()
                    elif "supply_step2_after_step1" in row:
                        runner.step()
                        self.assertEqual(disp.get_work_order("ord")["current_step"], 2)
                        disp.supply_step_materials("ord", 2, row["supply_step2_after_step1"])
                        runner.run_until_idle()
                    else:
                        runner.run_until_idle()

                    ord_end = disp.get_work_order("ord")
                    self.assertEqual(ord_end["status"], "completed")
                    self.assertEqual(ord_end["remaining_units"], [])

                    reqs = fake_conn.get_received_requests()
                    atts = disp.list_attempts("ord")
                    exp_atts = row["expect_attempts"]
                    self.assertEqual(len(reqs), len(exp_atts), f"{row['name']} 假连接实收次数不符")
                    self.assertEqual(len(atts), len(exp_atts), f"{row['name']} 派工发送记录笔数不符")

                    # 按实收次序逐笔比对：步号、原因、问了哪几个号、账态、占额、实结金额、具体毛病说明
                    for idx, (req, att, exp_a) in enumerate(zip(reqs, atts, exp_atts)):
                        self.assertEqual(req["attempt_id"], att["attempt_id"], f"{row['name']} 第 {idx} 笔 attempt_id 不一致")
                        self.assertEqual(req["step_no"], exp_a["step_no"], f"{row['name']} 第 {idx} 笔实收 step_no 不符")
                        self.assertEqual(att["step_no"], exp_a["step_no"], f"{row['name']} 第 {idx} 笔库记 step_no 不符")
                        self.assertEqual(req["attempt_reason"], exp_a["attempt_reason"], f"{row['name']} 第 {idx} 笔实收原因不符")
                        self.assertEqual(att["attempt_reason"], exp_a["attempt_reason"], f"{row['name']} 第 {idx} 笔库记原因不符")
                        self.assertEqual(
                            [u["unit_id"] for u in req["sent_units"]],
                            exp_a["sent_unit_ids"],
                            f"{row['name']} 第 {idx} 笔实收单位号不符",
                        )
                        self.assertEqual(
                            [u["unit_id"] for u in att["sent_units"]],
                            exp_a["sent_unit_ids"],
                            f"{row['name']} 第 {idx} 笔库记单位号不符",
                        )
                        self.assertEqual(
                            att["accounting_state"],
                            exp_a["accounting_state"],
                            f"{row['name']} 第 {idx} 笔账态不符",
                        )
                        self.assertEqual(
                            att["reserved_max_cost_micros"],
                            max_cost,
                            f"{row['name']} 第 {idx} 笔占额不符",
                        )
                        self.assertEqual(
                            att["actual_cost_micros"],
                            exp_a["actual_cost_micros"],
                            f"{row['name']} 第 {idx} 笔单笔金额不符",
                        )
                        if exp_a["feedback_must_contain"] is None:
                            self.assertIsNone(req["feedback"], f"{row['name']} 第 {idx} 笔不应带毛病说明")
                        else:
                            fb = req["feedback"] or ""
                            self.assertTrue(fb, f"{row['name']} 第 {idx} 笔必须带毛病说明")
                            for kw in exp_a["feedback_must_contain"]:
                                self.assertIn(
                                    kw,
                                    fb,
                                    f"{row['name']} 第 {idx} 笔毛病说明缺少 {kw!r}，实际：{fb!r}",
                                )

                    # 总账复核
                    summary = store.recompute_summary()
                    self.assertEqual(summary["reserved_micros"], 0)
                    self.assertEqual(summary["settled_micros"], row["expect_settled"])
                    self.assertEqual(
                        summary["uncertain_charged_micros"],
                        row.get("expect_uncertain_charged", 0),
                    )

                    # 严格核对“收下的内容和预期一样，来源笔与版本号正确，坏的一份在历史里也找不到”
                    proc_spec = PROCESS_REGISTRY.get(row["process"])
                    adopted_rows = store.conn.execute(
                        """
                        SELECT a.artifact_kind, a.artifact_id
                        FROM adopted_versions a
                        ORDER BY a.artifact_kind ASC, a.artifact_id ASC
                        """
                    ).fetchall()
                    all_adopted = {
                        (str(r["artifact_kind"]), str(r["artifact_id"])): store.get_adopted_artifact(
                            str(r["artifact_id"]), artifact_kind=str(r["artifact_kind"])
                        )
                        for r in adopted_rows
                    }
                    all_versions_rows = store.conn.execute(
                        "SELECT artifact_kind, artifact_id, version_no, content_json, source_attempt_id "
                        "FROM artifact_versions ORDER BY version_id ASC"
                    ).fetchall()

                    if "expect_adopted" in row:
                        exp_adopted: dict[tuple[str, str], tuple[int, dict[str, Any]]] = row["expect_adopted"]
                        self.assertEqual(
                            set(all_adopted.keys()),
                            set(exp_adopted.keys()),
                            f"{row['name']} 采用成果集合不符",
                        )
                        self.assertEqual(
                            len(all_versions_rows),
                            len(exp_adopted),
                            f"{row['name']} artifact_versions 历史总数不符（坏件不得落入历史）",
                        )
                        for (akind, aid), (src_att_idx, exp_content) in exp_adopted.items():
                            got_art = all_adopted[(akind, aid)]
                            self.assertIsNotNone(got_art)
                            assert got_art is not None
                            self.assertEqual(
                                got_art.content,
                                exp_content,
                                f"{row['name']} 成果 ({akind}, {aid}) 内容与预期不符",
                            )
                            self.assertEqual(
                                got_art.version_no,
                                1,
                                f"{row['name']} 成果 ({akind}, {aid}) 应仅有 1 版",
                            )
                            self.assertEqual(
                                got_art.source_attempt_id,
                                atts[src_att_idx]["attempt_id"],
                                f"{row['name']} 成果 ({akind}, {aid}) 来源笔不符",
                            )
                            hist = store.list_artifact_versions(aid, artifact_kind=akind)
                            self.assertEqual(len(hist), 1)
                    elif "expect_findings_payloads" in row:
                        exp_f_payloads = row["expect_findings_payloads"]
                        self.assertEqual(
                            set(all_adopted.keys()),
                            {(proc_spec.artifact_kind, "ord")},
                            f"{row['name']} 采用成果集合不符",
                        )
                        f_rows = disp.list_findings("ord")
                        self.assertEqual([r["payload"] for r in f_rows], exp_f_payloads)
                        self.assertTrue(all(r["adopted"] for r in f_rows))
                        sum_art = store.get_adopted_artifact("ord", artifact_kind=proc_spec.artifact_kind)
                        self.assertIsNotNone(sum_art)
                        assert sum_art is not None
                        self.assertEqual(sum_art.version_no, 1)
                        self.assertEqual(sum_art.source_attempt_id, atts[-1]["attempt_id"])
                        self.assertEqual(len(all_versions_rows), 1)
                        self.assertEqual(len(sum_art.content["findings"]), len(exp_f_payloads))
                        for got_f, exp_f in zip(sum_art.content["findings"], exp_f_payloads):
                            self.assertEqual(
                                {k: got_f[k] for k in exp_f.keys()},
                                exp_f,
                                f"{row['name']} 汇总成果 findings 条目与预期不符",
                            )

                    for forbidden in row.get("expect_absent_in_history", []):
                        for vr in all_versions_rows:
                            self.assertNotIn(
                                forbidden,
                                vr["content_json"],
                                f"{row['name']} 坏件内容 {forbidden!r} 不得出现在历史版本 {vr['artifact_kind']}/{vr['artifact_id']} 中",
                            )

                    if "expect_salvaged_count" in row:
                        self.assertEqual(len(disp.list_salvaged_drafts("ord")), row["expect_salvaged_count"])
                    if "expect_not_adopted" in row:
                        nk, nid = row["expect_not_adopted"]
                        self.assertIsNone(store.get_adopted_artifact(nid, artifact_kind=nk))
                        self.assertEqual(store.list_artifact_versions(nid, artifact_kind=nk), [])
                finally:
                    disp.close()
                    fake_conn.close()
                    store.close()

    def test_round2_minor_fixes_materials_note_markers_string_doubt_ids_and_early_zoom(self) -> None:
        """翻译/校对/译文复看不许夹带没登记的材料，样子不对的译名表也拒（译名表要登记过的样子才收）；照录拦全角/空注号；doubt_ids 写字符串判坏且参与冲突核对；局部图提前补被拒。"""
        # 1. 翻译、校对、译文复看未登记 book_profile，传入即拒；译名表要逐条写全，下面那种随手一写的仍拒
        for pname in ("translate", "copyedit", "translation_review"):
            step = PROCESS_REGISTRY.get(pname).get_step_spec(1)
            assert step is not None
            self.assertNotIn("book_profile", step.allowed_context_fields)

        store, fake_conn, disp, runner = self._make_env("r2_minor_all")
        try:
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_tl_gloss",
                    round_no=1,
                    process_name="translate",
                    units=[WorkUnit("U1", payload={"source_text": "hi"})],
                    max_cost_micros=50_000,
                    step_materials={"step1": {"glossary": {"a": "b"}}},
                )
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="bad_trv_prof",
                    round_no=1,
                    process_name="translation_review",
                    units=[WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i"})],
                    max_cost_micros=50_000,
                    step_materials={
                        "step1": {
                            "segments": [{"segment_id": "U1", "source_text": "hi", "translation": "你好"}],
                            "book_profile": "unused",
                        }
                    },
                )

            # 2. 照录的 text 出现全角冒号或空注号（[[注：3]]、[[注:]]、[[注:  ]]、[[注：]]），照录时即判坏
            for bad_note_text in (
                "Sentence with [[注：3]] fullwidth colon.",
                "Sentence with [[注:]] empty note.",
                "Sentence with [[注:   ]] whitespace note.",
                "Sentence with [[注：]] fullwidth empty.",
            ):
                p_bad = PROCESS_REGISTRY.validate_response(
                    "transcribe",
                    json.dumps(
                        {
                            "blocks": [_good_transcribe_blk(text=bad_note_text)],
                            "blank": False,
                            "zoom_request": None,
                            "seam_doubts": [],
                        },
                        ensure_ascii=False,
                    ),
                    [WorkUnit("p1")],
                    step_context={"full_page": "p1.png", "expected_stamps": []},
                )
                self.assertFalse(p_bad.is_complete_format, f"照录应判坏：{bad_note_text}")
                self.assertTrue(any("原注记号" in e for e in p_bad.format_errors))

            # 照录合法半角注号仍照常通过
            p_good = PROCESS_REGISTRY.validate_response(
                "transcribe",
                json.dumps(
                    {
                        "blocks": [_good_transcribe_blk(text="Sentence with [[注:3]] and [[注:*]].")],
                        "blank": False,
                        "zoom_request": None,
                        "seam_doubts": [],
                    },
                    ensure_ascii=False,
                ),
                [WorkUnit("p1")],
                step_context={"full_page": "p1.png", "expected_stamps": []},
            )
            self.assertTrue(p_good.is_complete_format)

            # 照录全角注号走完整派工：首笔判坏、带毛病再派、二笔收好件
            disp.create_work_order(
                order_id="tr_bad_note",
                round_no=1,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=50_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": []}},
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="tr_bad_note",
                    status="ok",
                    raw_text=json.dumps(
                        {"blocks": [_good_transcribe_blk(text="Bad [[注：3]]")], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=8_000,
                ),
                FakeScriptStep(
                    match_order_id="tr_bad_note",
                    status="ok",
                    raw_text=json.dumps(
                        {"blocks": [_good_transcribe_blk(text="Good [[注:3]]")], "blank": False, "zoom_request": None, "seam_doubts": []},
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=9_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("tr_bad_note")["status"], "completed")
            tr_note_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "tr_bad_note"]
            self.assertEqual(len(tr_note_reqs), 2)
            self.assertIn("[[注：3]]", tr_note_reqs[1]["feedback"] or "")

            # 3. doubt_ids 写成字符串判坏，且若正好是在批疑问号，参与冲突核对（两种复看各考）
            for r_no, (pname, oid, units, smat) in enumerate(
                [
                    (
                        "reading_review",
                        "rr_str_did",
                        [
                            WorkUnit("A", payload={"issue": "ia"}),
                            WorkUnit("B", payload={"issue": "ib"}),
                            WorkUnit("C", payload={"issue": "ic"}),
                        ],
                        {
                            "step1": {
                                "page_images": ["p1.png"],
                                "is_last_page": True,
                                "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                                "draft_segments": [{"segment_id": "U1", "text": "t"}],
                                "seams": [],
                            }
                        },
                    ),
                    (
                        "translation_review",
                        "trv_str_did",
                        [
                            WorkUnit("A", payload={"segment_id": "U1", "issue": "ia"}),
                            WorkUnit("B", payload={"segment_id": "U1", "issue": "ib"}),
                            WorkUnit("C", payload={"segment_id": "U1", "issue": "ic"}),
                        ],
                        {
                            "step1": {
                                "segments": [{"segment_id": "U1", "source_text": "s", "translation": "t"}]
                            }
                        },
                    ),
                ],
                start=2,
            ):
                # 3a) 单条 doubt_ids="A" 判坏，不收 A、只收 B
                res_single = PROCESS_REGISTRY.validate_response(
                    pname,
                    json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": "A", "action": "维持"},
                                {"doubt_ids": ["B"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    units[:2],
                    step_context=smat["step1"],
                )
                self.assertFalse(res_single.is_complete_format)
                self.assertEqual(res_single.missing_unit_ids, ["A"])
                self.assertEqual(res_single.covered_unit_ids, ["B"])

                # 3b) [A, B] + "B" + [C] -> "B" 登记并触发 B 冲突，作废 [A, B]，仅收 [C]，重问 A、B
                disp.create_work_order(
                    order_id=oid,
                    round_no=r_no,
                    process_name=pname,
                    units=units,
                    max_cost_micros=50_000,
                    step_materials=smat,
                )
                fake_conn.enqueue(
                    FakeScriptStep(
                        match_order_id=oid,
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {"doubt_ids": ["A", "B"], "action": "维持"},
                                    {"doubt_ids": "B", "action": "仍拿不准"},
                                    {"doubt_ids": ["C"], "action": "维持"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=8_000,
                    ),
                    FakeScriptStep(
                        match_order_id=oid,
                        status="ok",
                        raw_text=json.dumps(
                            {
                                "decisions": [
                                    {"doubt_ids": ["A"], "action": "维持"},
                                    {"doubt_ids": ["B"], "action": "仍拿不准"},
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=9_000,
                    ),
                )
                runner.run_until_idle()
                self.assertEqual(disp.get_work_order(oid)["status"], "completed")
                reqs_s = [r for r in fake_conn.get_received_requests() if r["order_id"] == oid]
                self.assertEqual(len(reqs_s), 2)
                self.assertEqual([u["unit_id"] for u in reqs_s[0]["sent_units"]], ["A", "B", "C"])
                self.assertEqual([u["unit_id"] for u in reqs_s[1]["sent_units"]], ["A", "B"])
                self.assertIn("冲突", reqs_s[1]["feedback"] or "")
                self.assertIn("B", reqs_s[1]["feedback"] or "")

            # 4. 局部图只在这张单要求了放大以后才收，开单提前塞或第 1 步未要求放大前提前补一律拒绝
            with self.assertRaises(ValueError):
                disp.create_work_order(
                    order_id="tr_early_create",
                    round_no=4,
                    process_name="transcribe",
                    units=[WorkUnit("p1")],
                    max_cost_micros=50_000,
                    step_materials={
                        "step1": {"full_page": "p1.png", "expected_stamps": []},
                        "step2": {"zoom_crop": "early.png"},
                    },
                )

            disp.create_work_order(
                order_id="tr_early_supply",
                round_no=4,
                process_name="transcribe",
                units=[WorkUnit("p1")],
                max_cost_micros=50_000,
                step_materials={"step1": {"full_page": "p1.png", "expected_stamps": []}},
            )
            # 尚未发出第 1 步（未要求放大）：提前补 zoom_crop 必须拒绝
            with self.assertRaises(ValueError):
                disp.supply_step_materials("tr_early_supply", 2, {"zoom_crop": "too_early.png"})
            self.assertNotIn("step2", disp.get_work_order("tr_early_supply")["step_materials"])

            # 第 1 步发出后收到要求放大 -> 才允许补 zoom_crop 并完成第 2 步
            zoom_req = json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.1, "x2": 0.5, "y2": 0.5, "reason": "字小"},
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            )
            good_tr = json.dumps(
                {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                ensure_ascii=False,
            )
            fake_conn.enqueue(
                FakeScriptStep(match_order_id="tr_early_supply", status="ok", raw_text=zoom_req, actual_cost_micros=8_000),
                FakeScriptStep(match_order_id="tr_early_supply", status="ok", raw_text=good_tr, actual_cost_micros=9_000),
            )
            runner.step()
            self.assertEqual(disp.get_work_order("tr_early_supply")["current_step"], 2)
            disp.supply_step_materials("tr_early_supply", 2, {"zoom_crop": "on_time.png"})
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("tr_early_supply")["status"], "completed")
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 七道正式工序对外请求不含内部字段（basis_versions / required_markers / check_data / 未登记 payload） ---

    def test_round2_item1_no_internal_basis_or_markers_or_unregistered_leaked(self) -> None:
        """库内预存已采用底本与旧疑问，单位附带 required_markers/check_data/未登记 payload 独有哨兵；七道工序每步实收请求里一个也找不到；三假工序照旧带 required_markers 但不带 basis_versions。"""
        store, fake_conn, disp, runner = self._make_env("r2_i1_no_leak")
        try:
            # 库里先存一段已采用的底本和一份旧疑问（会在派工单 basis_versions 里自动登记）
            store.save_and_adopt_artifact(
                artifact_id="SEG_INTERNAL_SENTINEL_01",
                artifact_kind="segment",
                content=plain_segment("SEG_INTERNAL_SENTINEL_01", "adopted draft text"),
                reason="seed_draft",
            )
            store.save_and_adopt_artifact(
                artifact_id="DOUBT_INTERNAL_SENTINEL_02",
                artifact_kind="proofread_doubts",
                content={"findings": [{"segment_id": "SEG_INTERNAL_SENTINEL_01", "issue": "old doubt"}]},
                reason="seed_doubt",
            )

            zoom_req = json.dumps(
                {
                    "blocks": [],
                    "blank": False,
                    "zoom_request": {"x1": 0.1, "y1": 0.1, "x2": 0.5, "y2": 0.5, "reason": "不清"},
                    "seam_doubts": [],
                },
                ensure_ascii=False,
            )
            good_tr = json.dumps(
                {"blocks": [_good_transcribe_blk()], "blank": False, "zoom_request": None, "seam_doubts": []},
                ensure_ascii=False,
            )

            # 七道正式工序（含照录两步与对校两步，共 9 步）
            official_specs: list[dict[str, Any]] = [
                {
                    "order_id": "r2_seam",
                    "process": "seam_observe",
                    "units": [
                        WorkUnit(
                            "p1_p2",
                            payload={"unreg_k": "UNREG_SENTINEL_SEAM"},
                            required_markers={"REQ_MARKER_SENTINEL_SEAM": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_SEAM"},
                        )
                    ],
                    "step_materials": {"step1": {"prev_page_image": "p1.png", "next_page_image": "p2.png"}},
                    "steps": [FakeScriptStep(match_order_id="r2_seam", status="ok", raw_text='{"seams":[]}', actual_cost_micros=5_000)],
                    "expect_step_nos": [1],
                },
                {
                    "order_id": "r2_transcribe",
                    "process": "transcribe",
                    "units": [
                        WorkUnit(
                            "p1",
                            payload={"unreg_k": "UNREG_SENTINEL_TRANSCRIBE"},
                            required_markers={"REQ_MARKER_SENTINEL_TRANSCRIBE": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_TRANSCRIBE"},
                        )
                    ],
                    "step_materials": {"step1": {"full_page": "p1.png", "expected_stamps": []}},
                    "steps": [
                        FakeScriptStep(match_order_id="r2_transcribe", status="ok", raw_text=zoom_req, actual_cost_micros=5_000),
                        FakeScriptStep(match_order_id="r2_transcribe", status="ok", raw_text=good_tr, actual_cost_micros=5_000),
                    ],
                    "supply_step2": {"zoom_crop": "p1_crop.png"},
                    "expect_step_nos": [1, 2],
                },
                {
                    "order_id": "r2_proofread",
                    "process": "proofread",
                    "units": [
                        WorkUnit(
                            "p1",
                            payload={"unreg_k": "UNREG_SENTINEL_PROOFREAD"},
                            required_markers={"REQ_MARKER_SENTINEL_PROOFREAD": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_PROOFREAD"},
                        )
                    ],
                    "step_materials": {
                        "step1": {"page_images": ["p1.png"], "is_last_page": True},
                        "step2": {"draft_segments": [{"segment_id": "U1", "text": "alpha"}], "skipped_blocks": []},
                    },
                    "steps": [
                        FakeScriptStep(match_order_id="r2_proofread", status="ok", raw_text='{"status":"已看完","notes":""}', actual_cost_micros=5_000),
                        FakeScriptStep(match_order_id="r2_proofread", status="ok", raw_text='{"doubts":[]}', actual_cost_micros=5_000),
                    ],
                    "expect_step_nos": [1, 2],
                },
                {
                    "order_id": "r2_rrev",
                    "process": "reading_review",
                    "units": [
                        WorkUnit(
                            "Q1",
                            payload={"issue": "疑点", "unreg_k": "UNREG_SENTINEL_RREV"},
                            required_markers={"REQ_MARKER_SENTINEL_RREV": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_RREV"},
                        )
                    ],
                    "step_materials": {
                        "step1": {
                            "page_images": ["p1.png"],
                            "is_last_page": True,
                            "zoom_images": [{"page_id": "p1", "image": "p1_zoom.png", "box": [0.0, 0.0, 1.0, 0.5]}],
                            "draft_segments": [{"segment_id": "U1", "text": "alpha"}],
                            "seams": [],
                        }
                    },
                    "steps": [
                        FakeScriptStep(
                            match_order_id="r2_rrev",
                            status="ok",
                            raw_text='{"decisions":[{"doubt_ids":["Q1"],"action":"维持"}]}',
                            actual_cost_micros=5_000,
                        )
                    ],
                    "expect_step_nos": [1],
                },
                {
                    "order_id": "r2_translate",
                    "process": "translate",
                    "units": [
                        WorkUnit(
                            "U1",
                            payload={"source_text": "hello", "unreg_k": "UNREG_SENTINEL_TRANSLATE"},
                            required_markers={"REQ_MARKER_SENTINEL_TRANSLATE": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_TRANSLATE"},
                        )
                    ],
                    "step_materials": {},
                    "steps": [
                        FakeScriptStep(
                            match_order_id="r2_translate",
                            status="ok",
                            raw_text='{"segments":[{"segment_id":"U1","translation":"你好","new_names":[]}]}',
                            actual_cost_micros=5_000,
                        )
                    ],
                    "expect_step_nos": [1],
                },
                {
                    "order_id": "r2_copyedit",
                    "process": "copyedit",
                    "units": [
                        WorkUnit(
                            "U1",
                            payload={"source_text": "hello", "translation": "你好", "unreg_k": "UNREG_SENTINEL_COPYEDIT"},
                            required_markers={"REQ_MARKER_SENTINEL_COPYEDIT": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_COPYEDIT"},
                        )
                    ],
                    "step_materials": {},
                    "steps": [
                        FakeScriptStep(match_order_id="r2_copyedit", status="ok", raw_text='{"doubts":[]}', actual_cost_micros=5_000)
                    ],
                    "expect_step_nos": [1],
                },
                {
                    "order_id": "r2_trev",
                    "process": "translation_review",
                    "units": [
                        WorkUnit(
                            "TQ1",
                            payload={"segment_id": "U1", "issue": "疑点", "unreg_k": "UNREG_SENTINEL_TREV"},
                            required_markers={"REQ_MARKER_SENTINEL_TREV": 1},
                            check_data={"chk": "CHECK_DATA_SENTINEL_TREV"},
                        )
                    ],
                    "step_materials": {
                        "step1": {"segments": [{"segment_id": "U1", "source_text": "hello", "translation": "你好"}]}
                    },
                    "steps": [
                        FakeScriptStep(
                            match_order_id="r2_trev",
                            status="ok",
                            raw_text='{"decisions":[{"doubt_ids":["TQ1"],"action":"维持"}]}',
                            actual_cost_micros=5_000,
                        )
                    ],
                    "expect_step_nos": [1],
                },
            ]

            for r_idx, item in enumerate(official_specs, start=1):
                disp.create_work_order(
                    order_id=item["order_id"],
                    round_no=r_idx,
                    process_name=item["process"],
                    units=item["units"],
                    max_cost_micros=50_000,
                    step_materials=item["step_materials"],
                )
                fake_conn.enqueue(*item["steps"])
                if "supply_step2" in item:
                    runner.step()
                    disp.supply_step_materials(item["order_id"], 2, item["supply_step2"])
                runner.run_until_idle()
                ord_info = disp.get_work_order(item["order_id"])
                self.assertEqual(ord_info["status"], "completed", f"{item['process']} 未办完")
                # 派工单本身仍完整保存 basis_versions
                basis_str = json.dumps(ord_info["basis_versions"], ensure_ascii=False)
                self.assertIn("SEG_INTERNAL_SENTINEL_01", basis_str)
                self.assertIn("DOUBT_INTERNAL_SENTINEL_02", basis_str)

                reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == item["order_id"]]
                self.assertEqual([r["step_no"] for r in reqs], item["expect_step_nos"])
                for req in reqs:
                    full_req_str = json.dumps(req["request_payload"], ensure_ascii=False)
                    sent_units_str = json.dumps(req["sent_units"], ensure_ascii=False)
                    for blob_name, blob in (("request_payload", full_req_str), ("sent_units", sent_units_str)):
                        self.assertNotIn("SEG_INTERNAL_SENTINEL_01", blob, f"{item['process']} step {req['step_no']} {blob_name} 泄露底本段号")
                        self.assertNotIn("DOUBT_INTERNAL_SENTINEL_02", blob, f"{item['process']} step {req['step_no']} {blob_name} 泄露旧疑问号")
                        self.assertNotIn("REQ_MARKER_SENTINEL_", blob, f"{item['process']} step {req['step_no']} {blob_name} 泄露 required_markers")
                        self.assertNotIn("CHECK_DATA_SENTINEL_", blob, f"{item['process']} step {req['step_no']} {blob_name} 泄露 check_data")
                        self.assertNotIn("UNREG_SENTINEL_", blob, f"{item['process']} step {req['step_no']} {blob_name} 泄露未登记 payload")
                    self.assertNotIn("basis_versions", req["request_payload"])
                    for u_dict in req["request_payload"]["units"]:
                        self.assertNotIn("required_markers", u_dict)
                        self.assertNotIn("check_data", u_dict)
                    for u_dict in req["sent_units"]:
                        self.assertNotIn("required_markers", u_dict)
                        self.assertNotIn("check_data", u_dict)

            # 三种假工序：basis_versions 不进请求，但 required_markers 照旧发
            fake_specs = [
                ("r2_fake_itemized", "itemized", [WorkUnit("fu1", required_markers={"[M1]": 1}, check_data={"c": "CHK_F1"})], '{"kind":"itemized","items":[{"id":"fu1","content":"ok [M1]"}]}'),
                ("r2_fake_findings", "findings", [WorkUnit("fu2", required_markers={"[M2]": 1}, check_data={"c": "CHK_F2"})], '{"kind":"findings","findings":[]}'),
                ("r2_fake_whole", "whole", [WorkUnit("fu3", required_markers={"[M3]": 1}, check_data={"c": "CHK_F3"})], '{"kind":"whole","target_id":"fu3","content":"ok [M3]"}'),
            ]
            for offset, (oid, pname, units, raw_ok) in enumerate(fake_specs, start=20):
                disp.create_work_order(
                    order_id=oid,
                    round_no=offset,
                    process_name=pname,
                    units=units,
                    max_cost_micros=50_000,
                )
                fake_conn.enqueue(FakeScriptStep(match_order_id=oid, status="ok", raw_text=raw_ok, actual_cost_micros=5_000))
                runner.run_until_idle()
                self.assertEqual(disp.get_work_order(oid)["status"], "completed")
                reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == oid]
                self.assertEqual(len(reqs), 1)
                self.assertNotIn("basis_versions", reqs[0]["request_payload"])
                full_str = json.dumps(reqs[0]["request_payload"], ensure_ascii=False)
                self.assertNotIn("SEG_INTERNAL_SENTINEL_01", full_str)
                self.assertNotIn("DOUBT_INTERNAL_SENTINEL_02", full_str)
                self.assertNotIn("CHK_F", full_str)
                self.assertEqual(reqs[0]["request_payload"]["units"][0]["required_markers"], units[0].required_markers)
        finally:
            disp.close()
            fake_conn.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
