"""读页底本接口的回归，续。"""

from __future__ import annotations

import unittest
from collections import Counter

from xinyiju.models import (
    pair_page_note_refs_strict,
    resolve_review_note_markers,
)


class TestWorkOrderDInterfaceRework2(unittest.TestCase):
    # --- 二 5：候选页先去重，0 页起疑不抛错 ---

    def test_resolve_note_markers_dedup_and_zero_pages(self) -> None:
        candidates = {("p1", "*"): ["U0002"]}
        # 重复同页去重后只有一页，能配上
        r = resolve_review_note_markers(
            "abc[[注:*]]",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p1", "p1"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(r.rewritten_text, "abc[[注:U0002]]")
        self.assertEqual(r.doubts, [])
        # 零页起疑，不抛错
        r0 = resolve_review_note_markers(
            "abc[[注:*]]",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=[],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(r0.rewritten_text, "abc[[注:*]]")
        self.assertTrue(r0.doubts)

    # --- 二 6：已换成段号的按段号核对，不误报 ---

    def test_resolve_and_strict_recognize_segment_id_markers(self) -> None:
        candidates = {("p1", "*"): ["U0002"]}
        r = resolve_review_note_markers(
            "abc[[注:U0002]]",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p1"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(r.rewritten_text, "abc[[注:U0002]]")
        self.assertEqual(r.doubts, [])
        # 指向不存在的段报得出
        r_bad = resolve_review_note_markers(
            "abc[[注:U9999]]",
            preserved_segment_note_markers=Counter(),
            candidate_page_ids=["p1"],
            note_candidates_by_page_and_no=candidates,
        )
        self.assertEqual(r_bad.rewritten_text, "abc[[注:U9999]]")
        self.assertEqual(r_bad.doubts[0]["source_kind"], "note_unknown_segment")

        # strict 入口：正文已是 [[注:U0007]]，不误报无注和孤注
        s = pair_page_note_refs_strict(
            [{"page_id": "p1", "label": "b1", "role": "正文", "text": "ref [[注:U0007]]", "note_no": ""}],
            [("p1", "7", "U0007")],
        )
        self.assertEqual(s.unmatched_refs, [])
        self.assertEqual(s.unmatched_notes, [])


if __name__ == "__main__":
    unittest.main()
