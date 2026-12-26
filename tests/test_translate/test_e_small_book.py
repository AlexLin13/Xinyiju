"""小底本搭得对不对：段表、缺漏清单、真页图、裁图、模板副本。预期手写。"""

from __future__ import annotations

import hashlib
import unittest

from tests.e_seeded_book import SMALL_PAGES, make_pdf, open_small_book
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG
from xinyiju.d_deliver import check_draft, open_page, read_snapshot
from xinyiju.page_images import crop_figure, crop_page, open_pdf_info

# 段号、身份、文字、来自哪页、归属、印刷注号
SEGMENTS = [
    ("U0001", "标题", "Of the River", ["p2"], [], ""),
    ("U0002", "正文", "The river runs east.", ["p2"], [], ""),
    ("U0003", "正文", "The bank is high.", ["p2"], [], ""),
    ("U0004", "正文", "Both lines concern the water.", ["p2"], ["U0002", "U0003"], ""),
    ("U0005", "正文", "The prices were these.", ["p3"], [], ""),
    ("U0006", "表", "Corn\t2\nRye\t3", ["p3"], ["U0005"], ""),
    ("U0007", "正文", "He wrote <b>north</b> & left.", ["p3"], [], ""),
    ("U0008", "正文", "The old road turns south [[注:U0010]] by the mill.", ["p3", "p4"], [], ""),
    ("U0009", "正文", "The mill is old [[注:U0010]].", ["p4"], [], ""),
    ("U0010", "原注", "Built in spring.", ["p4"], [], "a"),
    ("U0011", "正文", "The ford is deep [[注:7]].", ["p6"], [], ""),
    ("U0012", "图", "", ["p6"], [], ""),
    ("U0013", "正文", "The ferry is slow.", ["p6"], [], ""),
    ("U0014", "图", "A view of the ferry.", ["p6"], ["U0013"], ""),
    ("U0015", "原注", "Some tell it otherwise.", ["p6"], [], "b"),
    ("U0016", "正文", "The inn stands here.", ["p9"], [], ""),
    ("U0017", "原注", "Compare the next note [[注:U0018]].", ["p9"], [], "*"),
    ("U0018", "原注", "Compare the former note [[注:U0017]].", ["p9"], [], "†"),
]
FIGURES = {"U0012": ("p6", [0.10, 0.20, 0.40, 0.40]), "U0014": ("p6", [0.50, 0.55, 0.90, 0.80])}
PAGE_KINDS = {"p1": "挂账", "p2": "有内容", "p3": "有内容", "p4": "有内容", "p5": "空白",
              "p6": "有内容", "p7": "挂账", "p8": "挂账", "p9": "有内容"}


class TestSmallPdf(unittest.TestCase):
    def test_same_bytes_and_nine_pages(self) -> None:
        pdf = make_pdf()
        self.assertEqual(pdf, make_pdf())
        self.assertEqual(open_pdf_info(pdf).page_count, 9)

    def test_page_count_follows_data(self) -> None:
        self.assertEqual(open_pdf_info(make_pdf({p: SMALL_PAGES[p] for p in ("p1", "p2")})).page_count, 2)


class TestSmallBook(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.fake, self.disp = open_small_book(self)
        self.snap = read_snapshot(self.store)

    def test_segments(self) -> None:
        actual = [(s["segment_id"], s["role"], s["text"], s["pages"], s["belongs_to"], s["note_no"])
                  for s in self.snap["segments"]]
        self.assertEqual(len(actual), len(SEGMENTS))
        for got, want in zip(actual, SEGMENTS):
            with self.subTest(want[0]):
                self.assertEqual(got, want)
        figures = {s["segment_id"]: (s["figure_page_id"], s["figure_box"])
                   for s in self.snap["segments"] if s["role"] == "图"}
        self.assertEqual(figures, FIGURES)

    def test_lists_of_what_is_missing(self) -> None:
        snap = self.snap
        self.assertEqual(snap["pending_pages"], ["p1", "p7", "p8"])
        self.assertEqual(snap["unpaired_notes"], [{"segment_id": "U0011", "printed_note_no": "7"}])
        self.assertEqual(snap["gaps"], [])
        self.assertEqual([(b["source_ref"]["page_id"], b["source_ref"]["label"], b["text"], b["pos"])
                          for b in snap["skipped_blocks"]], [("p2", "b1", "THE RIVER BOOK", "页顶")])
        self.assertEqual(snap["unchecked_boundaries"], ["p1_p2", "p6_p7", "p7_p8", "p8_p9"])
        for name in ("unclear_belongs", "failed_conclusions", "unsure", "unreviewed_doubts"):
            with self.subTest(name):
                self.assertEqual(snap[name], [])

    def test_page_progress(self) -> None:
        progress = self.snap["page_progress"]
        self.assertEqual({p: c["page_content_kind"] for p, c in progress.items()}, PAGE_KINDS)
        self.assertEqual({p: c["proofread_state"] for p, c in progress.items()},
                         {p: "挂账、没对校" if kind == "挂账" else "没发现疑问" for p, kind in PAGE_KINDS.items()})

    def test_draft_check_with_real_images(self) -> None:
        """不挂替身，从存下的原件重出九张页图逐张比。"""
        check_draft(self.store, DEFAULT_PAGE_IMAGE_CONFIG)
        pages = self.snap["pages"]
        self.assertEqual([p["page_id"] for p in pages], list(PAGE_KINDS))
        images = [self.store.read_original_bytes(p["page_image_original_id"]) for p in pages]
        self.assertEqual(len(set(images)), 9)
        for page, image in zip(pages, images):
            self.assertEqual(hashlib.sha256(image).hexdigest(), page["sha256"])
            self.assertEqual(open_page(self.store, page["page_id"]), image)

    def test_two_figures_crop_differently(self) -> None:
        pdf = self.store.read_original_bytes(self.snap["original_id"])
        self.assertEqual(pdf, make_pdf())
        crops = [crop_figure(pdf, 6, box).png_bytes for _, box in FIGURES.values()]
        self.assertNotEqual(crops[0], crops[1])
        # 同一个框比画面：两个图画得确实不同（不只是框大小不同），框里也不是空的
        box = FIGURES["U0014"][1]
        first_only = make_pdf({"p1": [b for b in SMALL_PAGES["p6"] if b["label"] == "b4"]})
        self.assertNotEqual(crop_page(pdf, 6, box).png_bytes, crop_page(first_only, 1, box).png_bytes)
        for _, box in FIGURES.values():
            self.assertNotEqual(crop_page(pdf, 6, box).png_bytes, crop_page(pdf, 5, box).png_bytes)

    def test_copies_are_equal_and_separate(self) -> None:
        other, other_fake, _ = open_small_book(self)
        self.assertNotEqual(other.book_dir, self.store.book_dir)
        self.assertEqual(read_snapshot(other), self.snap)
        self.assertEqual(self.fake.get_received_requests() + other_fake.get_received_requests(), [])
        self.store.save_program_artifact(artifact_kind="seam", artifact_id="S001",
                                         content={**self.snap["seams"]["S001"], "prev_tail": "改过"})
        self.assertEqual(other.get_adopted_artifact("S001", artifact_kind="seam").content, self.snap["seams"]["S001"])


if __name__ == "__main__":
    unittest.main()
