"""两份自拟样书：PDF 每次造得一样，人写的答案经得起产品自己的装订。"""

from __future__ import annotations

from unittest import mock

from tests import h_books
from tests.h_books import QuickBook, plain, unittest
from tests.h_sample_books import FOUR_PAGES, HARD_PAGES, answers, expected, sample
from xinyiju.fake_answers import AnswerBook, _starting
from xinyiju.page_images import open_pdf_info
from xinyiju.sample_pdf import make_book


class TestSampleBooks(QuickBook):
    def read_sample(self, book: dict, **more) -> dict:
        made = answers(book, **more)
        patcher = mock.patch.dict(h_books.ANSWERS, {made.pdf_sha256: made})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.quick_book("sample", made.name)
        return self.read()

    def test_the_files_come_out_the_same_every_time(self) -> None:
        for name, sizes in ((FOUR_PAGES, [(600, 560)] * 4), (HARD_PAGES, [(600, 560)] * 5 + [(800, 560)])):
            book = sample(name)
            pdf = make_book(book)  # 里面核校验值
            self.assertEqual(pdf, make_book(book))
            self.assertEqual([(p.width_pts, p.height_pts) for p in open_pdf_info(pdf).pages], sizes)
            with self.assertRaisesRegex(ValueError, "校验值不符"):
                make_book({**book, "PDF校验值": "0" * 64})

    def test_four_pages(self) -> None:
        book = sample(FOUR_PAGES)
        snap = self.read_sample(book)
        self.assertEqual(plain(snap), expected(book))
        self.assertEqual((snap["unpaired_notes"], snap["unreviewed_doubts"], snap["pending_pages"]), ([], [], []))

    def test_hard_pages(self) -> None:
        """三页的长注、断在两行之间的表照骑缝接；隔着整页插图的那一段靠对校提出、复看合并；墨渍原位留着。"""
        book = sample(HARD_PAGES)
        real = AnswerBook._reading_review

        def review(made, request, context):
            units = [u for u in request.units if "插图" in u.payload["issue"]]
            if not units:
                return real(made, request, context)
            shown = context["draft_segments"]
            return {"decisions": [{"doubt_ids": [u.unit_id for u in units], "action": "改接续", "new_join_mode": "加一个空格接",
                                   "target_unit_id": _starting(shown, "I have left"), "merge_next_unit_id": _starting(shown, "Race,")}]}

        with mock.patch.object(AnswerBook, "_reading_review", review):
            snap = self.read_sample(book, 对校=[{
                "page_id": "p3", "quote": "the boat out beyond the", "position": "这段之内", "除非已有": "beyond the Race",
                "issue": "这句没完，隔着插图接到第 5 页", "evidence": "第 5 页首行顶格"}],
                读页复看=[{"issue含": "识别不清晰", "action": "仍拿不准", "填": {"reason": "墨渍盖住了"}}])
        self.assertEqual(plain(snap), expected(book))
        self.assertEqual([g["page_id"] for g in snap["gaps"]], ["p5"])
        self.assertEqual(snap["page_progress"]["p4"]["page_content_kind"], "只有图")


if __name__ == "__main__":
    unittest.main()
