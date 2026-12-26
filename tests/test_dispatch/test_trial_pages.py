"""试读推荐哪两页：只看本机的字和画面，避开封面、空白、版权页、目录；拿不准的不替读者定。预期手写，不从被测代码取。"""

from __future__ import annotations

import unittest
from unittest import mock

from tests import trial_books as t
from xinyiju import trial_pages


class TestWhichPages(unittest.TestCase):
    def test_front_matter_is_passed_over_and_each_page_says_why(self) -> None:
        got = trial_pages.suggest(t.book(t.COVER, t.EMPTY, t.RIGHTS, t.CONTENTS, t.prose(3), t.prose(3), t.VERSE))
        self.assertEqual((got["pages"], got["sure"]), ([5, 6], True))
        self.assertEqual([(x["page"], x["why"]) for x in got["skipped"]],
                         [(1, "字很少，像封面、扉页或者插图页"), (2, "是空白的"), (3, "像版权页"), (4, "多是条目和页号，像目录或者索引")])  # 找够了就停，后面的没有看，也就不说

    def test_when_unsure_the_reader_points(self) -> None:
        for name, pages, asked in (("封面", (t.COVER, t.COVER), []), ("目录", (t.CONTENTS, t.CONTENTS), []), ("空白", (t.EMPTY, t.EMPTY), []), ("诗", (t.VERSE, t.VERSE), []),
                                   ("看不出是什么的图", (t.STAIN, t.STAIN), []), ("扫描的满页字", (t.STAIN, t.EMPTY, t.SCANNED, t.SCANNED), [3, 4]),
                                   ("两页正文没挨着", (t.prose(3), t.EMPTY, t.prose(3)), [])):
            with self.subTest(name):
                got = trial_pages.suggest(t.book(*pages))
                self.assertEqual((got["pages"], got["sure"]), (asked, False))
                self.assertIn("请你", got["why"])

    def test_only_inside_what_the_reader_allowed(self) -> None:
        pdf = t.book(*[t.prose(3)] * 6)
        self.assertEqual(trial_pages.suggest(pdf, (5, 6))["pages"], [5, 6])
        self.assertEqual(trial_pages.suggest(pdf, (1, 3, 5))["pages"], [])  # 不为凑相邻把范围外的带进来
        self.assertEqual(trial_pages.suggest(pdf, (4,))["pages"], [4])

    def test_a_long_book_is_not_read_through(self) -> None:
        long = t.book(*[t.ENDLESS] * 120)
        looked = []
        real = trial_pages._Pages._look
        with mock.patch.object(trial_pages._Pages, "_look", lambda pages, n: looked.append(n) or real(pages, n)):
            self.assertTrue(trial_pages.suggest(long)["sure"])
        self.assertLessEqual(len(looked), 48)
        looked.clear()
        with mock.patch.object(trial_pages._Pages, "_look", lambda pages, n: looked.append(n) or real(pages, n)):
            trial_pages.suggest(t.book(*[t.STAIN] * 120))
        self.assertLessEqual(len(looked), 9)  # 没有字的只看几眼画面

    def test_which_page_pictures_go_out(self) -> None:
        got = trial_pages.goes_out(range(9, 105), 112, range(9, 105))
        self.assertEqual((got["transcribe"], got["seam"], got["outside"], "scout_may" in got), (list(range(9, 105)), [8, 105], [8, 105], False))
        self.assertIn("第 8、105 页不在你写的范围里", got["words"])
        got = trial_pages.goes_out([1, 4], 5, [1, 2, 3, 4], (2, 1))
        self.assertEqual((got["transcribe"], got["seam"], got["outside"], got["scout_may"]), ([1, 4], [2, 3, 5], [5], [1, 2, 3, 4]))


if __name__ == "__main__":
    unittest.main()
