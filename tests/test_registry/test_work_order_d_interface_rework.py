"""读页底本接口的回归：归并引用、插入判重、复看注号和几处边界。"""

from __future__ import annotations

import unittest
from collections import Counter

from xinyiju.models import (
    are_inserts_equivalent,
    build_canonical_insert_key,
    pair_page_note_refs_strict,
    resolve_review_note_markers,
)
from xinyiju.registry import (
    PROCESS_MODEL_SLOTS,
    PROGRAM_ARTIFACT_REGISTRY,
    validate_process_models,
)


class TestWorkOrderDInterfaceRework(unittest.TestCase):
    # --- 归并引用（照录质疑 + 疑问号必填） ---

    def test_doubt_group_transcribe_seam_doubt_and_required_doubt_id(self) -> None:
        PROGRAM_ARTIFACT_REGISTRY.validate(
            "doubt_group",
            {
                "doubt_group_id": "DG1",
                "assigned_page_id": "p1",
                "source_refs": [
                    {
                        "ref_kind": "transcribe_seam_doubt",
                        "doubt_id": "Q1",
                        "transcribe_version_id": 1,
                        "seam_doubt_index": 0,
                    }
                ],
                "status": "open",
            },
        )
        # 缺疑问号必拒
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "doubt_group",
                {
                    "doubt_group_id": "DG2",
                    "assigned_page_id": "p1",
                    "source_refs": [
                        {"ref_kind": "transcribe_seam_doubt", "transcribe_version_id": 1, "seam_doubt_index": 0}
                    ],
                    "status": "open",
                },
            )
        # 抄写照录质疑原话必拒
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "doubt_group",
                {
                    "doubt_group_id": "DG3",
                    "assigned_page_id": "p1",
                    "source_refs": [
                        {
                            "ref_kind": "transcribe_seam_doubt",
                            "doubt_id": "Q1",
                            "transcribe_version_id": 1,
                            "seam_doubt_index": 0,
                            "note": "not here",
                        }
                    ],
                    "status": "open",
                },
            )

    # --- 插入判重不吞不同的注或图 ---

    def test_insert_key_includes_note_no_and_box(self) -> None:
        base = dict(
            after_anchor="U1",
            resolved_page_id="p1",
            insert_role="原注",
            insert_text="Ibid.",
            insert_belongs_to=[],
        )
        k3 = build_canonical_insert_key(**base, insert_note_no="3")
        k4 = build_canonical_insert_key(**base, insert_note_no="4")
        self.assertFalse(are_inserts_equivalent(k3, k4))
        self.assertTrue(are_inserts_equivalent(k3, build_canonical_insert_key(**base, insert_note_no="3")))

        fig_base = dict(
            after_anchor="U1",
            resolved_page_id="p1",
            insert_role="图",
            insert_text="",
            insert_belongs_to=[],
        )
        f1 = build_canonical_insert_key(**fig_base, insert_box=[0.0, 0.0, 1.0, 0.4])
        f2 = build_canonical_insert_key(**fig_base, insert_box=[0.0, 0.6, 1.0, 1.0])
        self.assertFalse(are_inserts_equivalent(f1, f2))
        self.assertTrue(are_inserts_equivalent(f1, build_canonical_insert_key(**fig_base, insert_box=[0.0, 0.0, 1.0, 0.4])))

    # --- 复看注号（不明页不配、反向漏查） ---

    def test_resolve_note_markers_ambiguous_page_not_auto_matched(self) -> None:
        candidates = {("p1", "*"): ["U0002"]}  # 只有 p1 有星号注
        r = resolve_review_note_markers(
            "abc[[注:*]]",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p1", "p2"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(r.rewritten_text, "abc[[注:*]]")
        self.assertEqual(r.doubts[0]["source_kind"], "note_ambiguous_page")

    def test_strict_pairing_reports_unmatched_notes(self) -> None:
        r = pair_page_note_refs_strict(
            [{"page_id": "p3", "label": "b1", "role": "正文", "text": "plain", "note_no": ""}],
            [("p3", "7", "U0007")],
        )
        self.assertEqual(r.unmatched_refs, [])
        self.assertEqual(len(r.unmatched_notes), 1)
        self.assertEqual(r.unmatched_notes[0]["printed_note_no"], "7")

    # --- 边界状态/块身份/张数 + 假工序型号 ---

    def test_boundary_seam_manifest_validation_uses_c_values(self) -> None:
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "boundary_status",
                {"boundary_id": "b1", "prev_page_id": "p1", "next_page_id": "p2", "state": "坏", "seam_ids": []},
            )
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "seam",
                {
                    "seam_id": "S1",
                    "boundary_id": "b1",
                    "prev_page_id": "p1",
                    "next_page_id": "p2",
                    "prev_pos": "页底",
                    "prev_role": "坏",
                    "prev_tail": "x",
                    "next_pos": "页顶",
                    "next_role": "正文",
                    "next_head": "y",
                    "join_mode": "去掉连字符直接接",
                },
            )
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate(
                "page_manifest",
                {
                    "original_id": "o1",
                    "original_sha256": "a" * 64,
                    "page_count": 5,
                    "images_complete": True,
                    "pages": [],
                },
            )

    def test_process_models_recognizes_foundation_processes(self) -> None:
        cleaned = validate_process_models({"itemized": "m1", "findings": "m2", "whole": "m3"})
        self.assertEqual(cleaned, {"itemized": "m1", "findings": "m2", "whole": "m3"})
        self.assertIn("itemized", PROCESS_MODEL_SLOTS)


if __name__ == "__main__":
    unittest.main()
