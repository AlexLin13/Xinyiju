"""读页底本的六样接口，各走一遍完整派工，好件坏件都考。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import (
    ConnectorNotSelectedError,
    ConnectorRegistry,
    FakeConnector,
    FakeScriptStep,
)
from xinyiju.dispatch import BookDispatcher
from xinyiju.models import (
    BlockSourceRef,
    are_inserts_equivalent,
    assign_gap_ids,
    build_canonical_insert_key,
    resolve_insert_page_id,
)
from xinyiju.registry import (
    PROCESS_REGISTRY,
    READING_REVIEW_SECOND_MODEL_KEY,
    WorkUnit,
)
from xinyiju.resume import BookRunner
from xinyiju.segment_body import SegmentBody, TextSource
from xinyiju.storage import BookStore

FIXTURE_D = REPO_ROOT / "tests" / "fixtures" / "work_order_d"


def _zoom_p1_two_halves() -> list[dict[str, Any]]:
    return [
        {"page_id": "p1", "image": "p1_top.png", "box": [0.0, 0.0, 1.0, 0.55]},
        {"page_id": "p1", "image": "p1_bot.png", "box": [0.0, 0.45, 1.0, 1.0]},
    ]


def _zoom_p1_p2_cross() -> list[dict[str, Any]]:
    return [
        {"page_id": "p1", "image": "p1_top.png", "box": [0.0, 0.0, 1.0, 0.55]},
        {"page_id": "p1", "image": "p1_bot.png", "box": [0.0, 0.45, 1.0, 1.0]},
        {"page_id": "p2", "image": "p2_top.png", "box": [0.0, 0.0, 1.0, 0.55]},
        {"page_id": "p2", "image": "p2_bot.png", "box": [0.0, 0.45, 1.0, 1.0]},
    ]


class TestWorkOrderDInterfacesEndToEndDispatch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("wod_disp_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _make_env(
        self,
        name: str,
        *,
        selected_model: str = "base-m1",
        process_models: dict[str, str | None] | None = None,
    ) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner, Path]:
        book_dir = self.tmp_root / name
        store = BookStore.create_book(
            book_dir,
            book_id=name,
            title=f"接口测试-{name}",
            selected_connector_name="fake_main",
            selected_model=selected_model,
            budget_limit_micros=10_000_000,
            process_models=process_models,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake_conn}),
            config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
        )
        runner = BookRunner(disp)
        return store, fake_conn, disp, runner, book_dir

    def _rr_materials(self, is_last: bool = False, zimgs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        mat: dict[str, Any] = {
            "page_images": ["p1.png", "p2.png"] if not is_last else ["p5.png"],
            "is_last_page": is_last,
            "draft_segments": [{"segment_id": "U0001", "text": "plain sample"}],
            "seams": [],
        }
        if zimgs is not None:
            mat["zoom_images"] = zimgs
        return mat

    # --- 一、程序成果用现成“种类+对象号”存，不加表；归并只引用；程序起疑指页/页界 ---

    def test_item1_program_artifacts_in_existing_table_with_full_dispatch_good_and_bad(self) -> None:
        """完整派工走对校+程序起疑+归并引用+读页复看+落笔记录；不加数据库表；坏件被拒。"""
        store, fake_conn, disp, runner, book_dir = self._make_env("d_item1")
        try:
            tables = {
                r[0]
                for r in store.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            self.assertEqual(
                tables,
                {
                    "book_meta",
                    "originals",
                    "artifact_versions",
                    "decisions",  # 读者的一次性决定，见 decisions.py
                    "adopted_versions",
                    "work_orders",
                    "batches",  # 交出去的批，见 batches.py
                    "send_attempts",
                    "findings_records",
                    "salvaged_drafts",
                    "order_events",
                },
            )

            # 1. 对校完整派工产出模型原始疑问（存于 findings_records）
            disp.create_work_order(
                order_id="pr_p1",
                round_no=1,
                process_name="proofread",
                units=[WorkUnit("p1")],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
                    "step2": {
                        "draft_segments": [{"segment_id": "U0001", "text": "harbor bridge"}],
                        "skipped_blocks": [],
                    },
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(status="ok", raw_text='{"status":"已看完","notes":""}', actual_cost_micros=5_000),
                FakeScriptStep(
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "doubts": [
                                {
                                    "segment_id": "U0001",
                                    "quote": "harbor bridge",
                                    "position": "这段之内",
                                    "issue": "疑漏字",
                                    "evidence": "原页印作 old harbor bridge",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=6_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("pr_p1")["status"], "completed")
            f_rows = disp.list_findings("pr_p1")
            self.assertEqual(len(f_rows), 1)
            f0 = f_rows[0]

            # 2. 程序起疑（无段可指 -> 指到页界 p1_p2，绝不硬填段号）
            pd_vid = store.save_program_artifact(
                artifact_kind="program_doubt",
                artifact_id="PD0001",
                content={
                    "doubt_id": "PD0001",
                    "source_kind": "seam_unapplied",
                    "target_kind": "boundary",
                    "boundary_id": "p1_p2",
                    "seam_id": "S001",
                    "quote": "",
                    "position": "页界",
                    "issue": "半章未落到任何块",
                    "evidence": "p1_p2 骑缝 S001 落印缺失",
                },
            )

            with self.assertRaises(ValueError):
                store.save_program_artifact(
                    artifact_kind="program_doubt",
                    artifact_id="PD_BAD",
                    content={
                        "doubt_id": "PD_BAD",
                        "source_kind": "seam_unapplied",
                        "target_kind": "boundary",
                        "boundary_id": "p1_p2",
                        "segment_id": "U0001",
                        "quote": "",
                        "position": "页界",
                        "issue": "坏件",
                        "evidence": "不应硬填段号",
                    },
                )
            with self.assertRaises(ValueError):
                store.save_program_artifact(
                    artifact_kind="doubt_group",
                    artifact_id="DG_BAD",
                    content={
                        "doubt_group_id": "DG_BAD",
                        "assigned_page_id": "p1",
                        "source_refs": [
                            {
                                "ref_kind": "finding_record",
                                "finding_id": f0["finding_id"],
                                "order_id": f0["order_id"],
                                "attempt_id": f0["attempt_id"],
                                "doubt_id": "DG_BAD_F",
                                "quote": "抄第二份",
                            }
                        ],
                        "status": "open",
                    },
                )

            # 3. 合法归并只引用模型原疑问与程序疑问，派读页复看走完整派工并存落笔记录/每页进度
            store.save_program_artifact(
                artifact_kind="doubt_group",
                artifact_id="DG0001",
                content={
                    "doubt_group_id": "DG0001",
                    "assigned_page_id": "p1",
                    "source_refs": [
                        {
                            "ref_kind": "finding_record",
                            "finding_id": f0["finding_id"],
                            "order_id": f0["order_id"],
                            "attempt_id": f0["attempt_id"],
                            "doubt_id": "DG0001_F",
                        },
                        {
                            "ref_kind": "program_doubt",
                            "doubt_id": "PD0001",
                            "version_id": pd_vid,
                        },
                    ],
                    "status": "open",
                },
            )
            disp.create_work_order(
                order_id="rr_p1",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("DG0001_F", payload={"segment_id": "U0001", "issue": f0["payload"]["issue"]}),
                    WorkUnit(
                        "PD0001",
                        payload={
                            "boundary_id": "p1_p2",
                            "seam_id": "S001",
                            "source_kind": "seam_unapplied",
                            "issue": "半章未落到任何块",
                        },
                    ),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": _zoom_p1_p2_cross(),
                        "draft_segments": [{"segment_id": "U0001", "text": "harbor bridge"}],
                        "seams": [{"seam_id": "S001"}],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_p1",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["DG0001_F"], "action": "维持"},
                                {"doubt_ids": ["PD0001"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=7_000,
                )
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_p1")["status"], "completed")

            rr_arts = store.list_adopted_artifacts(artifact_kind="reading_review")
            first_dec = next(iter(rr_arts.values()))
            store.save_program_artifact(
                artifact_kind="apply_record",
                artifact_id="AP0001",
                content={
                    "apply_id": "AP0001",
                    "round_no": 2,
                    "decision_id": first_dec.artifact_id,
                    "decision_version_id": first_dec.version_id,
                    "doubt_ids": first_dec.content["doubt_ids"],
                    "action": "维持",
                    "status": "applied",
                    "reason": "维持原稿",
                },
            )
            store.save_program_artifact(
                artifact_kind="page_progress",
                artifact_id="p1",
                content={
                    "page_id": "p1",
                    "transcribe_state": "completed",
                    "page_content_kind": "has_segments",
                    "proofread_state": "proofread_with_doubts",
                    "handling_count": 2,
                    "recheck_done": False,
                },
            )
            self.assertEqual(fake_conn.count_received_requests(), 3)
        finally:
            disp.close()
            fake_conn.close()
            store.close()

        reopened = BookStore.open_book(book_dir)
        try:
            pd_rec = reopened.get_adopted_artifact("PD0001", artifact_kind="program_doubt")
            dg_rec = reopened.get_adopted_artifact("DG0001", artifact_kind="doubt_group")
            pp_rec = reopened.get_adopted_artifact("p1", artifact_kind="page_progress")
            self.assertIsNotNone(pd_rec)
            self.assertIsNotNone(dg_rec)
            self.assertIsNotNone(pp_rec)
            assert pd_rec is not None and dg_rec is not None
            self.assertEqual(pd_rec.content["target_kind"], "boundary")
            self.assertNotIn("segment_id", pd_rec.content)
            self.assertEqual(len(dg_rec.content["source_refs"]), 2)
        finally:
            reopened.close()

    # --- 二、段里记文字来处、接缝原片、改字换号移位、复看缺口不假造照录块 ---

    def test_item2_provenance_and_review_gap_in_full_dispatch_good_and_bad(self) -> None:
        """完整派工走照录+复看改字/插入带缺口，落盘段来源区间与接缝原片；坏件被拒。"""
        store, fake_conn, disp, runner, _ = self._make_env("d_item2")
        try:
            for idx, (pid, text, stamp_field, stamp_val) in enumerate(
                [
                    ("p1", "silver lan-", "tail_stamp", "S001_前"),
                    ("p2", "terns glow", "head_stamp", "S001_后"),
                ],
                start=1,
            ):
                pos = "tail" if stamp_field == "tail_stamp" else "head"
                disp.create_work_order(
                    order_id=f"tr_{pid}",
                    round_no=1,
                    process_name="transcribe",
                    units=[WorkUnit(pid)],
                    max_cost_micros=50_000,
                    step_materials={
                        "step1": {
                            "full_page": f"{pid}.png",
                            "expected_stamps": [{"seam_id": "S001", "stamp_id": stamp_val, "position": pos}],
                        }
                    },
                )
                blk = {
                    "label": "b1",
                    "role": "正文",
                    "text": text,
                    "pos": "中部",
                    "note_no": "",
                    "head_stamp": stamp_val if pos == "head" else "",
                    "tail_stamp": stamp_val if pos == "tail" else "",
                    "belongs_to": [],
                    "box": None,
                }
                fake_conn.enqueue(
                    FakeScriptStep(
                        match_order_id=f"tr_{pid}",
                        status="ok",
                        raw_text=json.dumps(
                            {"blocks": [blk], "blank": False, "zoom_request": None, "seam_doubts": []},
                            ensure_ascii=False,
                        ),
                        actual_cost_micros=5_000,
                    )
                )
            runner.run_until_idle()
            p1_art = store.get_adopted_artifact("p1", artifact_kind="transcribe")
            p2_art = store.get_adopted_artifact("p2", artifact_kind="transcribe")
            assert p1_art is not None and p2_art is not None

            seg_text = "silver lanterns glow"
            body = SegmentBody.from_block(BlockSourceRef("p1", p1_art.version_id, "b1"), "silver lan-").join(
                SegmentBody.from_block(BlockSourceRef("p2", p2_art.version_id, "b1"), "terns glow"),
                "S001",
                "去掉连字符直接接",
            )
            self.assertEqual(body.text, seg_text)
            store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0001",
                content={
                    "segment_id": "U0001",
                    "role": "正文",
                    **body.to_content(),
                    "belongs_to": [],
                    "note_no": "",
                    "retired": False,
                    "derived_from": [],
                },
            )

            disp.create_work_order(
                order_id="rr_p1",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"segment_id": "U0001", "issue": "改词"}),
                    WorkUnit("Q2", payload={"page_id": "p2", "issue": "漏原注且有不清字"}),
                ],
                max_cost_micros=100_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": _zoom_p1_p2_cross(),
                        "draft_segments": [{"segment_id": "U0001", "text": seg_text}],
                        "seams": [{"seam_id": "S001"}],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_p1",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "改字",
                                    "target_unit_id": "U0001",
                                    "quote": "silver",
                                    "replacement": "bright silver",
                                },
                                {
                                    "doubt_ids": ["Q2"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0001",
                                    "insert_page": "后一页",
                                    "insert_role": "原注",
                                    "insert_text": "Note with 【此处识别不清晰】.",
                                    "insert_belongs_to": [],
                                    "insert_note_no": "7",
                                },
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=8_000,
                )
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_p1")["status"], "completed")

            rr_spec = PROCESS_REGISTRY.get("reading_review")
            dec_q1 = store.get_adopted_artifact(rr_spec.build_decision_artifact_id("rr_p1", ["Q1"]), artifact_kind="reading_review")
            dec_q2 = store.get_adopted_artifact(rr_spec.build_decision_artifact_id("rr_p1", ["Q2"]), artifact_kind="reading_review")
            assert dec_q1 is not None and dec_q2 is not None

            edited = body.replace(
                0, 6, "bright silver", TextSource.from_decision("p1", dec_q1.artifact_id, dec_q1.version_id)
            )
            store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0001",
                content={
                    "segment_id": "U0001",
                    "role": "正文",
                    **edited.to_content(),
                    "belongs_to": [],
                    "note_no": "",
                    "retired": False,
                    "derived_from": [],
                },
            )
            stored = SegmentBody.from_content(store.get_adopted_artifact("U0001", artifact_kind="segment").content)
            left, right = stored.split("S001")
            self.assertEqual(left.text, "bright silver lan-")
            self.assertEqual(right.text, "terns glow")

            ins_page = resolve_insert_page_id(dec_q2.content["insert_page"], current_page_id="p1", next_page_id="p2")
            numbered, gaps, _ = assign_gap_ids(
                dec_q2.content["insert_text"],
                page_id=ins_page,
                source_kind="review_decision",
                decision_id=dec_q2.artifact_id,
                decision_version_id=dec_q2.version_id,
                start_index=1,
            )
            store.save_program_artifact(
                artifact_kind="gap",
                artifact_id=gaps[0].gap_id,
                content=gaps[0].to_dict(),
            )
            store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0002",
                content={
                    "segment_id": "U0002",
                    "role": "原注",
                    **SegmentBody.from_review(
                        numbered, TextSource.from_decision(ins_page, dec_q2.artifact_id, dec_q2.version_id)
                    ).to_content(),
                    "belongs_to": [],
                    "note_no": "7",
                    "retired": False,
                    "derived_from": [],
                },
            )

            with self.assertRaises(ValueError):
                store.save_program_artifact(
                    artifact_kind="segment",
                    artifact_id="U_BAD",
                    content={
                        "segment_id": "U_BAD",
                        "role": "正文",
                        # 整段六个字，来处只盖到前三个
                        **{**SegmentBody.from_block(BlockSourceRef("p1", 1, "b1"), "abc").to_content(), "text": "abcdef"},
                        "belongs_to": [],
                        "note_no": "",
                        "retired": False,
                        "derived_from": [],
                    },
                )
            with self.assertRaises(ValueError):
                store.save_program_artifact(
                    artifact_kind="gap",
                    artifact_id="G_BAD",
                    content={
                        "gap_id": "G_BAD",
                        "source_kind": "review_decision",
                        "page_id": "p2",
                        "transcribe_version_id": 1,
                        "block_label": "b1",
                        "decision_id": dec_q2.artifact_id,
                        "decision_version_id": dec_q2.version_id,
                    },
                )
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 三、复看放大图 zoom_images 材料检查与透传 ---

    def test_item3_reading_review_zoom_images_full_dispatch_good_and_bad(self) -> None:
        """zoom_images（单页上下两张、跨缝两页四张、末页单页两张）完整派工透传；空列表/缺页号/框非法开单即拒且假连接 0 次。"""
        store, fake_conn, disp, runner, _ = self._make_env("d_item3")
        try:
            bad_materials_list = [
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False, "draft_segments": [{"segment_id": "U1", "text": "x"}], "seams": []},
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False, "zoom_images": [], "draft_segments": [{"segment_id": "U1", "text": "x"}], "seams": []},
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False, "zoom_images": [{"image": "p1_top.png", "box": [0.0, 0.0, 1.0, 0.55]}], "draft_segments": [{"segment_id": "U1", "text": "x"}], "seams": []},
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False, "zoom_images": [{"page_id": "p1", "image": "p1_top.png", "box": [0.8, 0.0, 0.2, 0.55]}], "draft_segments": [{"segment_id": "U1", "text": "x"}], "seams": []},
            ]
            for idx, bad_mat in enumerate(bad_materials_list):
                with self.assertRaises(ValueError, msg=f"bad_materials_list[{idx}] 应开单拒绝"):
                    disp.create_work_order(
                        order_id=f"rr_bad_{idx}",
                        round_no=1,
                        process_name="reading_review",
                        units=[WorkUnit("Q1", payload={"issue": "i1"})],
                        max_cost_micros=50_000,
                        step_materials={"step1": bad_mat},
                    )
            self.assertEqual(fake_conn.count_received_requests(), 0)

            good_cases = [
                ("rr_single_page", 1, ["p1.png", "p2.png"], False, _zoom_p1_two_halves()),
                ("rr_cross_seam", 2, ["p1.png", "p2.png"], False, _zoom_p1_p2_cross()),
                ("rr_last_page", 3, ["p5.png"], True, [{"page_id": "p5", "image": "p5_top.png", "box": [0.0, 0.0, 1.0, 0.55]}, {"page_id": "p5", "image": "p5_bot.png", "box": [0.0, 0.45, 1.0, 1.0]}]),
            ]
            for oid, rno, pimgs, is_last, zimgs in good_cases:
                disp.create_work_order(
                    order_id=oid,
                    round_no=rno,
                    process_name="reading_review",
                    units=[WorkUnit("Q1", payload={"issue": "i1"})],
                    max_cost_micros=50_000,
                    step_materials={
                        "step1": {
                            "page_images": pimgs,
                            "is_last_page": is_last,
                            "zoom_images": zimgs,
                            "draft_segments": [{"segment_id": "U1", "text": "x"}],
                            "seams": [],
                        }
                    },
                )
                fake_conn.enqueue(
                    FakeScriptStep(
                        match_order_id=oid,
                        status="ok",
                        raw_text='{"decisions":[{"doubt_ids":["Q1"],"action":"维持"}]}',
                        actual_cost_micros=5_000,
                    )
                )
            runner.run_until_idle()
            reqs = fake_conn.get_received_requests()
            self.assertEqual(len(reqs), 3)
            for req, (oid, _, _, _, zimgs) in zip(reqs, good_cases):
                self.assertEqual(req["order_id"], oid)
                self.assertEqual(req["step_context"]["zoom_images"], zimgs)
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 四、更强的型号（重启持久化、原连接同工序、未选不兜底、首次坏件走原单次数账） ---

    def test_item4_stronger_model_second_review_round_full_dispatch_and_restart(self) -> None:
        """第一次读页复看用普通型号、坏件走原单次数账；重启后第二次用 reading_review_second 只带拿不准子集；未选时拒开单不兜底。"""
        ledger_path = self.tmp_root / "strong_ledger.sqlite3"
        book_dir = self.tmp_root / "strong_book"
        store = BookStore.create_book(
            book_dir,
            book_id="strong_book",
            title="强型号复看测试书",
            selected_connector_name="fake_main",
            selected_model="default-m0",
            budget_limit_micros=10_000_000,
            process_models={
                "reading_review": "review-m1",
                READING_REVIEW_SECOND_MODEL_KEY: "review-strong-m2",
            },
        )
        fake_conn = FakeConnector("fake_main", ledger_db_path=ledger_path)
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        try:
            rr_mat = {
                "step1": {
                    "page_images": ["p1.png", "p2.png"],
                    "is_last_page": False,
                    "zoom_images": _zoom_p1_two_halves(),
                    "draft_segments": [{"segment_id": "U1", "text": "x"}],
                    "seams": [],
                }
            }
            disp.create_work_order(
                order_id="rr_round1",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                ],
                max_cost_micros=50_000,
                step_materials=rr_mat,
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_round1",
                    status="ok",
                    raw_text='{"decisions":[{"doubt_ids":["Q1"],"action":"维持"}]}',
                    actual_cost_micros=5_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_round1",
                    status="ok",
                    raw_text='{"decisions":[{"doubt_ids":["Q2"],"action":"仍拿不准"}]}',
                    actual_cost_micros=5_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_round1")["status"], "completed")
            self.assertEqual(disp.get_work_order("rr_round1")["retry_with_feedback_used"], 1)
        finally:
            disp.close()
            fake_conn.close()
            store.close()

        reopened = BookStore.open_book(book_dir)
        fake_conn2 = FakeConnector("fake_main", ledger_db_path=ledger_path)
        disp2 = BookDispatcher(reopened, ConnectorRegistry({"fake_main": fake_conn2}))
        runner2 = BookRunner(disp2)
        try:
            self.assertEqual(reopened.get_reading_review_second_model(), "review-strong-m2")
            with self.assertRaises(ConnectorNotSelectedError):
                disp2.create_work_order(
                    order_id="rr_bad_conn",
                    round_no=2,
                    process_name="reading_review",
                    model_slot=READING_REVIEW_SECOND_MODEL_KEY,
                    connector_name="other_conn",
                    units=[WorkUnit("Q2", payload={"issue": "i2"})],
                    max_cost_micros=80_000,
                    step_materials=rr_mat,
                )
            disp2.create_work_order(
                order_id="rr_round2",
                round_no=2,
                process_name="reading_review",
                model_slot=READING_REVIEW_SECOND_MODEL_KEY,
                units=[WorkUnit("Q2", payload={"issue": "i2"})],
                max_cost_micros=80_000,
                step_materials=rr_mat,
            )
            fake_conn2.enqueue(
                FakeScriptStep(
                    match_order_id="rr_round2",
                    status="ok",
                    raw_text='{"decisions":[{"doubt_ids":["Q2"],"action":"维持"}]}',
                    actual_cost_micros=12_000,
                )
            )
            runner2.run_until_idle()
            reqs = fake_conn2.get_received_requests()
            self.assertEqual(len(reqs), 3)
            self.assertEqual([r["model_name"] for r in reqs], ["review-m1", "review-m1", "review-strong-m2"])
            self.assertEqual([r["connector_name"] for r in reqs], ["fake_main", "fake_main", "fake_main"])
            self.assertEqual([r["process_name"] for r in reqs], ["reading_review", "reading_review", "reading_review"])
            self.assertEqual([u["unit_id"] for u in reqs[2]["sent_units"]], ["Q2"])
        finally:
            disp2.close()
            fake_conn2.close()
            reopened.close()

        store_no, fake_no, disp_no, _, _ = self._make_env(
            "no_strong_book",
            selected_model="default-m0",
            process_models={"reading_review": "review-m1"},
        )
        try:
            self.assertIsNone(store_no.get_reading_review_second_model())
            with self.assertRaises(ValueError):
                disp_no.create_work_order(
                    order_id="rr_second_denied",
                    round_no=1,
                    process_name="reading_review",
                    model_slot=READING_REVIEW_SECOND_MODEL_KEY,
                    units=[WorkUnit("Q1", payload={"issue": "i1"})],
                    max_cost_micros=50_000,
                    step_materials={
                        "step1": {
                            "page_images": ["p1.png"],
                            "is_last_page": True,
                            "zoom_images": _zoom_p1_two_halves(),
                            "draft_segments": [{"segment_id": "U1", "text": "x"}],
                            "seams": [],
                        }
                    },
                )
            self.assertEqual(fake_no.count_received_requests(), 0)
        finally:
            disp_no.close()
            fake_no.close()
            store_no.close()

    # --- 五、insert_page 必填、末页禁后一页、转固定页号去重 ---

    def test_item5_insert_page_full_dispatch_good_and_bad(self) -> None:
        """走完整派工：非末页填本页/后一页收下并按固定页号判重；漏 insert_page / 非法值 / 末页填后一页均拒收只补坏结论。"""
        store, fake_conn, disp, runner, _ = self._make_env("d_item5")
        try:
            disp.create_work_order(
                order_id="rr_p1",
                round_no=1,
                process_name="reading_review",
                units=[WorkUnit("Q1", payload={"issue": "漏段"})],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": _zoom_p1_p2_cross(),
                        "draft_segments": [{"segment_id": "U0003", "text": "seg3"}],
                        "seams": [],
                    }
                },
            )
            disp.create_work_order(
                order_id="rr_p2",
                round_no=1,
                process_name="reading_review",
                units=[WorkUnit("Q2", payload={"issue": "漏段"})],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p2.png", "p3.png"],
                        "is_last_page": False,
                        "zoom_images": [{"page_id": "p2", "image": "p2_top.png", "box": [0.0, 0.0, 1.0, 0.55]}],
                        "draft_segments": [{"segment_id": "U0003", "text": "seg3"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_p1",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0003",
                                    "insert_page": "后一页",
                                    "insert_role": "正文",
                                    "insert_text": "Restored sentence.",
                                    "insert_belongs_to": [],
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=5_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_p2",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q2"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0003",
                                    "insert_page": "本页",
                                    "insert_role": "正文",
                                    "insert_text": "Restored sentence.",
                                    "insert_belongs_to": [],
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=5_000,
                ),
            )
            runner.run_until_idle()
            rr_spec = PROCESS_REGISTRY.get("reading_review")
            d1 = store.get_adopted_artifact(rr_spec.build_decision_artifact_id("rr_p1", ["Q1"]), artifact_kind="reading_review")
            d2 = store.get_adopted_artifact(rr_spec.build_decision_artifact_id("rr_p2", ["Q2"]), artifact_kind="reading_review")
            assert d1 is not None and d2 is not None
            k1 = build_canonical_insert_key(
                after_anchor=d1.content["insert_after_unit_id"],
                resolved_page_id=resolve_insert_page_id(d1.content["insert_page"], current_page_id="p1", next_page_id="p2"),
                insert_role=d1.content["insert_role"],
                insert_text=d1.content["insert_text"],
                insert_belongs_to=d1.content["insert_belongs_to"],
            )
            k2 = build_canonical_insert_key(
                after_anchor=d2.content["insert_after_unit_id"],
                resolved_page_id=resolve_insert_page_id(d2.content["insert_page"], current_page_id="p2", next_page_id="p3"),
                insert_role=d2.content["insert_role"],
                insert_text=d2.content["insert_text"],
                insert_belongs_to=d2.content["insert_belongs_to"],
            )
            self.assertTrue(are_inserts_equivalent(k1, k2))

            disp.create_work_order(
                order_id="rr_last_bad",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                    WorkUnit("Q4", payload={"issue": "i4"}),
                ],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p5.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p5", "image": "p5_top.png", "box": [0.0, 0.0, 1.0, 0.55]}],
                        "draft_segments": [{"segment_id": "U0010", "text": "last seg"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_last_bad",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0010",
                                    "insert_page": "后一页",
                                    "insert_role": "正文",
                                    "insert_text": "bad last next",
                                    "insert_belongs_to": [],
                                },
                                {
                                    "doubt_ids": ["Q2"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0010",
                                    "insert_role": "正文",
                                    "insert_text": "missing page",
                                    "insert_belongs_to": [],
                                },
                                {
                                    "doubt_ids": ["Q3"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0010",
                                    "insert_page": "前一页",
                                    "insert_role": "正文",
                                    "insert_text": "invalid page choice",
                                    "insert_belongs_to": [],
                                },
                                {
                                    "doubt_ids": ["Q4"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0010",
                                    "insert_page": "本页",
                                    "insert_role": "正文",
                                    "insert_text": "valid last page insert",
                                    "insert_belongs_to": [],
                                },
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=6_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_last_bad",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {"doubt_ids": ["Q1"], "action": "维持"},
                                {"doubt_ids": ["Q2"], "action": "维持"},
                                {"doubt_ids": ["Q3"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=6_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_last_bad")["status"], "completed")
            bad_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_last_bad"]
            self.assertEqual(len(bad_reqs), 2)
            self.assertEqual([u["unit_id"] for u in bad_reqs[1]["sent_units"]], ["Q1", "Q2", "Q3"])
            self.assertIn("insert_page", bad_reqs[1]["feedback"] or "")
            self.assertIn("末页", bad_reqs[1]["feedback"] or "")
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    # --- 六、复看注号（好件与坏件夹具走完整派工） ---

    def test_item6_review_note_markers_full_dispatch_good_and_bad_fixtures(self) -> None:
        """复看注号好件与坏件夹具走完整派工：照抄原有段号+新添印刷注号收下；自造段号、全角冒号、空注号拒收并带毛病再派。"""
        store, fake_conn, disp, runner, _ = self._make_env("d_item6")
        try:
            good_raw = (FIXTURE_D / "good" / "reading_review_insert_and_notes.json").read_text(encoding="utf-8")
            bad_raw = (FIXTURE_D / "bad" / "reading_review_bad_insert_page_and_notes.json").read_text(encoding="utf-8")

            disp.create_work_order(
                order_id="rr_notes_good",
                round_no=1,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"segment_id": "U0003", "issue": "补注号"}),
                    WorkUnit("Q2", payload={"page_id": "p2", "issue": "漏段带注号"}),
                ],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p1.png", "p2.png"],
                        "is_last_page": False,
                        "zoom_images": _zoom_p1_p2_cross(),
                        "draft_segments": [
                            {"segment_id": "U0003", "text": "harbor note [[注:U0009]] old"},
                            {"segment_id": "U0009", "text": "Footnote nine."},
                        ],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(match_order_id="rr_notes_good", status="ok", raw_text=good_raw, actual_cost_micros=6_000)
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_notes_good")["status"], "completed")

            disp.create_work_order(
                order_id="rr_notes_bad",
                round_no=2,
                process_name="reading_review",
                units=[
                    WorkUnit("Q1", payload={"issue": "i1"}),
                    WorkUnit("Q2", payload={"issue": "i2"}),
                    WorkUnit("Q3", payload={"issue": "i3"}),
                    WorkUnit("Q4", payload={"issue": "i4"}),
                ],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p5.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p5", "image": "p5_top.png", "box": [0.0, 0.0, 1.0, 0.55]}],
                        "draft_segments": [{"segment_id": "U0001", "text": "plain sample"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(match_order_id="rr_notes_bad", status="ok", raw_text=bad_raw, actual_cost_micros=6_000),
                FakeScriptStep(
                    match_order_id="rr_notes_bad",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0001",
                                    "insert_page": "本页",
                                    "insert_role": "正文",
                                    "insert_text": "Valid last page [[注:3]]",
                                    "insert_belongs_to": [],
                                },
                                {"doubt_ids": ["Q2", "Q3", "Q4"], "action": "维持"},
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=6_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_notes_bad")["status"], "completed")
            bad_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_notes_bad"]
            self.assertEqual(len(bad_reqs), 2)
            self.assertEqual([u["unit_id"] for u in bad_reqs[1]["sent_units"]], ["Q1", "Q2", "Q3", "Q4"])
            fb = bad_reqs[1]["feedback"] or ""
            self.assertIn("末页", fb)
            self.assertIn("U9999", fb)
            self.assertIn("[[注：3]]", fb)
            self.assertIn("[[注:]]", fb)

            disp.create_work_order(
                order_id="rr_ins_fab_seg",
                round_no=3,
                process_name="reading_review",
                units=[WorkUnit("Q1", payload={"issue": "i1"})],
                max_cost_micros=50_000,
                step_materials={
                    "step1": {
                        "page_images": ["p5.png"],
                        "is_last_page": True,
                        "zoom_images": [{"page_id": "p5", "image": "p5_top.png", "box": [0.0, 0.0, 1.0, 0.55]}],
                        "draft_segments": [{"segment_id": "U0001", "text": "plain sample"}],
                        "seams": [],
                    }
                },
            )
            fake_conn.enqueue(
                FakeScriptStep(
                    match_order_id="rr_ins_fab_seg",
                    status="ok",
                    raw_text=json.dumps(
                        {
                            "decisions": [
                                {
                                    "doubt_ids": ["Q1"],
                                    "action": "插入",
                                    "insert_after_unit_id": "U0001",
                                    "insert_page": "本页",
                                    "insert_role": "正文",
                                    "insert_text": "bad [[注:U0001]]",
                                    "insert_belongs_to": [],
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    actual_cost_micros=5_000,
                ),
                FakeScriptStep(
                    match_order_id="rr_ins_fab_seg",
                    status="ok",
                    raw_text='{"decisions":[{"doubt_ids":["Q1"],"action":"维持"}]}',
                    actual_cost_micros=5_000,
                ),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("rr_ins_fab_seg")["status"], "completed")
            ins_reqs = [r for r in fake_conn.get_received_requests() if r["order_id"] == "rr_ins_fab_seg"]
            self.assertEqual(len(ins_reqs), 2)
            self.assertIn("U0001", ins_reqs[1]["feedback"] or "")
        finally:
            disp.close()
            fake_conn.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
