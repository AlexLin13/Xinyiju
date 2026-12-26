"""读页底本的接口登记、数据模型、注号配对与同版快照。"""

from __future__ import annotations

import json
import unittest
from collections import Counter

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.models import (
    BlockSourceRef,
    GapRecord,
    are_inserts_equivalent,
    assign_gap_ids,
    build_canonical_insert_key,
    check_reading_review_insert_note_markers,
    check_reading_review_replacement_note_markers,
    pair_page_note_refs_strict,
    resolve_insert_page_id,
    resolve_review_note_markers,
)
from xinyiju.registry import (
    INSERT_PAGE_CHOICES,
    PROCESS_MODEL_SLOTS,
    PROCESS_REGISTRY,
    PROGRAM_ARTIFACT_REGISTRY,
    READING_REVIEW_SECOND_MODEL_KEY,
    WorkUnit,
    resolve_process_model,
    validate_process_models,
)
from xinyiju.segment_body import SegmentBody, TextSource
from xinyiju.storage import BookStore


class TestWorkOrderDInterfacesRegistryAndModels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("wod_reg_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    # --- 程序自己做的东西怎样存 ---

    def test_item1_program_artifacts_single_registry_and_doubt_rules(self) -> None:
        """程序成果种类和字段在登记处一处定义；程序起疑无段时指页或页界、不硬填段号；归并只引用不抄第二份。"""
        required_kinds = {
            "page_manifest",
            "boundary_status",
            "seam",
            "segment",
            "segment_order",
            "skipped_block",
            "gap",
            "program_doubt",
            "doubt_group",
            "apply_record",
            "page_progress",
            "draft_snapshot",
        }
        self.assertTrue(required_kinds.issubset(set(PROGRAM_ARTIFACT_REGISTRY.list_kinds())))

        # 程序起的疑：指到段、指到页、指到页界均合法
        PROGRAM_ARTIFACT_REGISTRY.validate(
            "program_doubt",
            {
                "doubt_id": "PD0001",
                "source_kind": "note_unmatched_ref",
                "target_kind": "segment",
                "segment_id": "U0003",
                "page_id": "p2",
                "quote": "harbor[[注:9]]",
                "position": "这段之内",
                "issue": "注号在本页找不到对应原注",
                "evidence": "第 2 页无 9 号原注",
            },
        )
        PROGRAM_ARTIFACT_REGISTRY.validate(
            "program_doubt",
            {
                "doubt_id": "PD0002",
                "source_kind": "transcribe_seam_doubt",
                "target_kind": "boundary",
                "boundary_id": "p1_p2",
                "seam_id": "S0001",
                "quote": "",
                "position": "页界",
                "issue": "半章未落到任何块",
                "evidence": "p1/p2 骑缝 S0001 缺失落印",
            },
        )
        PROGRAM_ARTIFACT_REGISTRY.validate(
            "program_doubt",
            {
                "doubt_id": "PD0003",
                "source_kind": "belongs_to_skipped",
                "target_kind": "page",
                "page_id": "p3",
                "quote": "",
                "position": "整页",
                "issue": "本页存在指向略过块的归属关系",
                "evidence": "p3 块 b2 归属指向略过块 b1",
            },
        )

        # 坏件：无段可指却硬填 segment_id -> 必拒
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "program_doubt",
                {
                    "doubt_id": "PD_BAD",
                    "source_kind": "seam_unapplied",
                    "target_kind": "boundary",
                    "boundary_id": "p1_p2",
                    "segment_id": "U0001",
                    "quote": "",
                    "position": "页界",
                    "issue": "不应硬填段号",
                    "evidence": "无段可指",
                },
            )

        # 归并疑问组：只引用模型原疑问（findings_records）和程序疑问，不抄第二份
        PROGRAM_ARTIFACT_REGISTRY.validate(
            "doubt_group",
            {
                "doubt_group_id": "DG0001",
                "assigned_page_id": "p1",
                "source_refs": [
                    {
                        "ref_kind": "finding_record",
                        "finding_id": 1,
                        "order_id": "pr_p1",
                        "attempt_id": "att_1",
                        "doubt_id": "DG0001_F",
                    },
                    {
                        "ref_kind": "program_doubt",
                        "doubt_id": "PD0001",
                        "version_id": 3,
                    },
                ],
                "status": "open",
            },
        )

        # 坏件：归并时把模型疑问原文抄第二份 -> 必拒
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "doubt_group",
                {
                    "doubt_group_id": "DG_BAD",
                    "assigned_page_id": "p1",
                    "source_refs": [
                        {
                            "ref_kind": "finding_record",
                            "finding_id": 1,
                            "order_id": "pr_p1",
                            "attempt_id": "att_1",
                            "doubt_id": "DG_BAD_F",
                            "issue": "禁止抄写模型原话第二份",
                        }
                    ],
                    "status": "open",
                },
            )

    # --- 缺口双来源（段文字的字源、接缝、改字换号在 test_segment_body.py） ---

    def test_item2_dual_gap_sources(self) -> None:
        """缺口出处分照录块与复看结论两种，不假造照录块。"""
        # 缺口两种来源：照录块 & 复看结论（不假造照录块）
        g_tr = GapRecord(gap_id="G0001", page_id="p3", transcribe_version_id=1, block_label="b5")
        self.assertEqual(g_tr.source_kind, "transcribe_block")
        g_rv_text, g_rv_list, next_i = assign_gap_ids(
            "Inserted with 【此处识别不清晰】 gap.",
            page_id="p4",
            source_kind="review_decision",
            decision_id="dec_009",
            decision_version_id=12,
            start_index=6,
        )
        self.assertEqual(g_rv_text, "Inserted with [[缺:G0006]] gap.")
        self.assertEqual(next_i, 7)
        self.assertEqual(len(g_rv_list), 1)
        self.assertEqual(g_rv_list[0].source_kind, "review_decision")
        self.assertIsNone(g_rv_list[0].transcribe_version_id)
        self.assertIsNone(g_rv_list[0].block_label)
        self.assertEqual(g_rv_list[0].decision_id, "dec_009")

        # 坏件：复看缺口假造照录块 -> 必拒
        with self.assertRaises(ValueError):
            GapRecord(
                gap_id="G0099",
                page_id="p4",
                source_kind="review_decision",
                transcribe_version_id=1,
                block_label="b1",
                decision_id="dec_009",
                decision_version_id=12,
            )

    # --- 更强的型号 ---

    def test_item4_reading_review_second_model_slot_no_fallback_no_new_process(self) -> None:
        """登记读页复看第二次名目，可为空，未选绝不兜底默认型号，不另立工序。"""
        self.assertIn(READING_REVIEW_SECOND_MODEL_KEY, PROCESS_MODEL_SLOTS)
        slot = PROCESS_MODEL_SLOTS[READING_REVIEW_SECOND_MODEL_KEY]
        self.assertEqual(slot["display_name"], "读页复看第二次")
        self.assertEqual(slot["process_name"], "reading_review")
        self.assertFalse(slot["fallback_to_default"])
        self.assertNotIn(READING_REVIEW_SECOND_MODEL_KEY, PROCESS_REGISTRY.list_names())

        cleaned = validate_process_models({"reading_review": "m1", "reading_review_second": ""})
        self.assertIsNone(cleaned["reading_review_second"])
        self.assertIsNone(
            resolve_process_model(
                cleaned,
                "reading_review",
                selected_model="default-m0",
                model_slot=READING_REVIEW_SECOND_MODEL_KEY,
            )
        )
        cleaned2 = validate_process_models({"reading_review_second": "strong-m2"})
        self.assertEqual(
            resolve_process_model(
                cleaned2,
                "reading_review",
                selected_model="default-m0",
                model_slot=READING_REVIEW_SECOND_MODEL_KEY,
            ),
            "strong-m2",
        )
        with self.assertRaises(ValueError):
            validate_process_models({"unknown_slot": "m9"})
        with self.assertRaises(ValueError):
            resolve_process_model(
                cleaned2,
                "transcribe",
                selected_model="default-m0",
                model_slot=READING_REVIEW_SECOND_MODEL_KEY,
            )

    # --- 插入时写明印在哪一页 ---

    def test_item5_insert_page_resolution_equivalence_and_last_page_rejection(self) -> None:
        """insert_page 单点定义于 ActionFieldRule；换固定页号后 p1 后一页与 p2 本页判为同一条；末页填后一页判坏。"""
        self.assertEqual(INSERT_PAGE_CHOICES, ("本页", "后一页"))
        rr_step = PROCESS_REGISTRY.get("reading_review").get_step_spec(1)
        assert rr_step is not None
        ins_rule = rr_step.get_action_rule("插入")
        assert ins_rule is not None
        self.assertIn("insert_page", ins_rule.required_fields)

        p_from_1 = resolve_insert_page_id("后一页", current_page_id="p1", next_page_id="p2")
        p_from_2 = resolve_insert_page_id("本页", current_page_id="p2", next_page_id="p3")
        self.assertEqual(p_from_1, "p2")
        self.assertEqual(p_from_2, "p2")

        k1 = build_canonical_insert_key(
            after_anchor="U0003",
            resolved_page_id=p_from_1,
            insert_role="正文",
            insert_text="Missing harbor sentence.",
            insert_belongs_to=[],
        )
        k2 = build_canonical_insert_key(
            after_anchor="U0003",
            resolved_page_id=p_from_2,
            insert_role="正文",
            insert_text="Missing harbor sentence.",
            insert_belongs_to=[],
        )
        k_diff_page = build_canonical_insert_key(
            after_anchor="U0003",
            resolved_page_id="p1",
            insert_role="正文",
            insert_text="Missing harbor sentence.",
            insert_belongs_to=[],
        )
        self.assertTrue(are_inserts_equivalent(k1, k2))
        self.assertFalse(are_inserts_equivalent(k1, k_diff_page))

        with self.assertRaises(ValueError):
            resolve_insert_page_id("后一页", current_page_id="p5", next_page_id=None)

    # --- 复看里的注号 ---

    def test_item6_review_note_markers_validation_and_ambiguous_or_duplicate_pairing(self) -> None:
        """原有 [[注:段号]] 照抄照认；新添印刷注号按唯一来源页配；自造段号/全角/空注号判坏；同页重号或不明页不配起疑原样留着。"""
        known = {"U0001", "U0009", "U0010"}
        self.assertEqual(
            check_reading_review_replacement_note_markers(
                "text [[注:U0009]] old",
                "text [[注:U0009]] new [[注:3]] [[注:*]]",
                known_segment_ids=known,
            ),
            [],
        )
        self.assertTrue(
            check_reading_review_replacement_note_markers(
                "text [[注:U0009]] old",
                "text [[注:U0009]] [[注:U0010]]",
                known_segment_ids=known,
            )
        )
        self.assertTrue(
            check_reading_review_replacement_note_markers(
                "plain", "invented [[注:U9999]]", known_segment_ids=known
            )
        )
        self.assertTrue(
            check_reading_review_replacement_note_markers(
                "plain", "bad [[注：3]]", known_segment_ids=known
            )
        )
        self.assertTrue(
            check_reading_review_replacement_note_markers(
                "plain", "bad [[注:]]", known_segment_ids=known
            )
        )
        self.assertEqual(
            check_reading_review_insert_note_markers("line [[注:4]] [[注:*]]", known_segment_ids=known),
            [],
        )
        self.assertTrue(
            check_reading_review_insert_note_markers("line [[注:U0009]]", known_segment_ids=known)
        )
        self.assertTrue(
            check_reading_review_insert_note_markers("line [[注：4]]", known_segment_ids=known)
        )
        self.assertTrue(
            check_reading_review_insert_note_markers("line [[注:]]", known_segment_ids=known)
        )

        candidates = {
            ("p3", "20"): ["U0009"],
            ("p3", "*"): ["U0014", "U0099"],
            ("p4", "*"): ["U0017"],
        }
        res_ok = resolve_review_note_markers(
            "keep [[注:U0009]] and add [[注:20]]",
            preserved_segment_note_markers=Counter({"[[注:U0009]]": 1}),
            candidate_page_ids=["p3"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(res_ok.rewritten_text, "keep [[注:U0009]] and add [[注:U0009]]")
        self.assertEqual(res_ok.doubts, [])

        res_dup = resolve_review_note_markers(
            "ambiguous [[注:*]] here",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p3"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(res_dup.rewritten_text, "ambiguous [[注:*]] here")
        self.assertEqual(len(res_dup.doubts), 1)
        self.assertEqual(res_dup.doubts[0]["source_kind"], "note_duplicate_printed_no")
        self.assertEqual(res_dup.doubts[0]["candidate_segment_ids"], ["U0014", "U0099"])

        res_cross = resolve_review_note_markers(
            "cross [[注:*]] here",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p3", "p4"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(res_cross.rewritten_text, "cross [[注:*]] here")
        self.assertEqual(len(res_cross.doubts), 1)
        self.assertEqual(res_cross.doubts[0]["source_kind"], "note_ambiguous_page")

        strict_res = pair_page_note_refs_strict(
            [{"page_id": "p3", "label": "b1", "role": "正文", "text": "ref [[注:*]]", "note_no": ""}],
            [("p3", "*", "U0014"), ("p3", "*", "U0099")],
        )
        self.assertEqual(strict_res.rewritten_blocks[("p3", "b1")], "ref [[注:*]]")
        self.assertEqual(len(strict_res.unmatched_refs), 1)
        self.assertEqual(strict_res.unmatched_refs[0]["source_kind"], "note_duplicate_printed_no")

    # --- 与翻译取底本衔接：全书次序另存 + 同版快照不混版 ---

    def test_e_handoff_segment_order_separate_and_snapshot_pinned_versions(self) -> None:
        """前面插段后面的段不换版；按 draft_snapshot 精确 version_id 读取，即使后来出了新版也不混版。"""
        store = BookStore.create_book(
            self.tmp_root / "snap_book",
            book_id="snap_book",
            title="同版快照测试书",
            selected_connector_name="fake_main",
            selected_model="m1",
            budget_limit_micros=1_000_000,
        )
        try:
            u1_block = BlockSourceRef("p1", 1, "b1")
            v_u1 = store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0001",
                content={
                    "segment_id": "U0001",
                    "role": "正文",
                    **SegmentBody.from_block(u1_block, "First paragraph.").to_content(),
                    "belongs_to": [],
                    "note_no": "",
                    "retired": False,
                    "derived_from": [],
                },
            )
            v_ord1 = store.save_program_artifact(
                artifact_kind="segment_order",
                artifact_id="book",
                content={"segment_ids": ["U0001"]},
            )
            v_manifest = store.save_program_artifact(
                artifact_kind="page_manifest",
                artifact_id="book",
                content={
                    "original_id": "orig_pdf",
                    "original_sha256": "a" * 64,
                    "page_count": 1,
                    "images_complete": True,
                    "pages": [
                        {
                            "page_id": "p1",
                            "source_page_no": 1,
                            "page_image_original_id": "page_img_p1",
                            "width_px": 1400,
                            "height_px": 2048,
                            "sha256": "b" * 64,
                            "rotation_deg": 0,
                        }
                    ],
                },
            )
            snap_v1 = store.save_program_artifact(
                artifact_kind="draft_snapshot",
                artifact_id="snap_0001",
                content={
                    "snapshot_id": "snap_0001",
                    "manifest_version_id": v_manifest,
                    "segment_order_version_id": v_ord1,
                    "segment_versions": {"U0001": v_u1},
                    "skipped_block_versions": {},
                    "gap_versions": {},
                    "seam_versions": {},
                    "boundary_status_versions": {},
                    "page_progress_versions": {},
                    "apply_record_versions": {},
                    "doubt_group_versions": {},
                    "program_doubt_versions": {},
                },
            )

            store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0002",
                content={
                    "segment_id": "U0002",
                    "role": "正文",
                    **SegmentBody.from_review("Inserted head.", TextSource.from_decision("p1", "dec_ins", 1)).to_content(),
                    "belongs_to": [],
                    "note_no": "",
                    "retired": False,
                    "derived_from": [],
                },
            )
            store.save_program_artifact(
                artifact_kind="segment_order",
                artifact_id="book",
                content={"segment_ids": ["U0002", "U0001"]},
            )
            self.assertEqual(len(store.list_artifact_versions("U0001", artifact_kind="segment")), 1)
            snap_rec = store.get_artifact_by_version_id(snap_v1)
            assert snap_rec is not None
            ord_rec = store.get_artifact_by_version_id(snap_rec.content["segment_order_version_id"])
            assert ord_rec is not None
            self.assertEqual(ord_rec.content["segment_ids"], ["U0001"])
            store.save_program_artifact(
                artifact_kind="segment",
                artifact_id="U0001",
                content={
                    "segment_id": "U0001",
                    "role": "正文",
                    **SegmentBody.from_block(u1_block, "First paragraph.").replace(
                        0, 5, "Updated", TextSource.from_decision("p1", "dec_edit", 2)
                    ).to_content(),
                    "belongs_to": [],
                    "note_no": "",
                    "retired": False,
                    "derived_from": [],
                },
            )
            u1_from_snap = store.get_artifact_by_version_id(snap_rec.content["segment_versions"]["U0001"])
            assert u1_from_snap is not None
            self.assertEqual(u1_from_snap.content["text"], "First paragraph.")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
