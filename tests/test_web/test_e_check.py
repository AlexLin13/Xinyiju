"""成品核对拦得住。合格的网页零错处，每次只弄坏一处都说得出是哪里。"""

from __future__ import annotations

import copy
import hashlib
import re
import shutil
import unittest

from tests import d_book_scripts as scripts
from tests.e_check_pages import SMALL, TITLE, SmallBook, write_page
from tests.e_web_books import save_translation
from tests.helpers import book_template, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG
from xinyiju.d_flow import read_book
from xinyiju.e_check import WebCheckError, check_web, web_problems
from xinyiju.e_web import WebBuildError, build_web
from xinyiju.storage import BookStore


def digests(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


def block(html: str, segment_id: str) -> str:
    """一段的整个外框，连末尾换行。"""
    tag = "figure" if f'data-role="图"' in html.split(f'data-seg="{segment_id}"')[1].split(">")[0] else "section"
    found = re.search(rf'<{tag} class="[^"]*" id="s-\d+" data-seg="{segment_id}".*?</{tag}>\n', html, re.S)
    return found.group(0)


class WebCase(unittest.TestCase):
    """整个类共用一本小书和一份合格网页；每条测试各自复制一份来弄坏。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.book = SmallBook.open_copy(cls.addClassCleanup)
        cls.good = cls.book.store.book_dir.parent / "good"

    def setUp(self) -> None:
        cache_page_rendering(self)  # 考的是网页对不对；图仍从原件裁、和文件里的字节逐张比，只是同一页不重画两百遍
        self.tmp = make_temp_dir("echeck_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.folder = self.tmp / "v0001"
        shutil.copytree(self.good, self.folder)
        self.snapshot = copy.deepcopy(self.book.snapshot)
        self.states = copy.deepcopy(self.book.states)
        self.figure_modes = dict(self.book.figure_modes)
        self.html = (self.folder / "index.html").read_bytes().decode("utf-8")

    def problems(self) -> list[str]:
        """核一遍；核对前后文件夹逐文件不变。"""
        before = digests(self.folder)
        out = web_problems(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                           figure_modes=self.figure_modes, page_config=SMALL, recheck_pages=False)
        self.assertEqual(digests(self.folder), before)
        return out

    def save(self, html: str) -> None:
        self.assertNotEqual(html, self.html, "没有弄坏")
        (self.folder / "index.html").write_bytes(html.encode("utf-8"))

    def swap(self, old: str, new: str, *, inside: str | None = None) -> None:
        """只换一处；inside 给段号就只在这一段里换。"""
        whole = block(self.html, inside) if inside else self.html
        self.assertEqual(whole.count(old), 1, old)
        self.save(self.html.replace(whole, whole.replace(old, new)))

    def assert_said(self, code: str, *words: str) -> None:
        """有一条这一项的错处，点名了全部 words。"""
        found = self.problems()
        self.assertTrue(any(p.startswith(code + " ") and all(w in p for w in words) for p in found),
                        f"没有哪一条 {code} 点名了 {words}：\n" + "\n".join(found))


class TestGoodPage(WebCase):
    def test_the_small_book_is_laid_out_as_written_down(self) -> None:
        roles = {s["segment_id"]: (s["role"], s["note_no"], s["pages"]) for s in self.snapshot["segments"]}
        self.assertEqual(roles["U0004"], ("正文", "", ["p1", "p2"]))
        self.assertEqual((roles["U0007"], roles["U0010"]), (("原注", "*", ["p1"]), ("原注", "*", ["p2"])))
        self.assertEqual((roles["U0009"][0], roles["U0012"][0], roles["U0014"][1]), ("图", "表", "9"))
        self.assertEqual([g["page_id"] for g in self.snapshot["gaps"]], ["p1", "p2", "p2"])
        self.assertEqual(self.snapshot["pending_pages"], ["p3"])

    def test_good_page_has_no_problems(self) -> None:
        self.assertEqual(self.problems(), [])
        self.assertIsNone(check_web(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                                    figure_modes=self.figure_modes, page_config=SMALL, recheck_pages=False))

    def test_whole_page_figure_must_link_the_page_image(self) -> None:
        self.figure_modes["U0003"] = "整页"
        self.assert_said("K3", "多出文件 figures/figure-0001.png")
        self.assert_said("K5", "U0003", "第 1 页", "应当连 pages/page-0001.png", "figures/figure-0001.png")
        shutil.rmtree(self.folder)
        write_page(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                   figure_modes=self.figure_modes, config=SMALL)
        self.assertEqual(self.problems(), [])
        self.assertTrue((self.folder / "figures" / "figure-0002.png").is_file())  # 另一张图不换名

    def test_empty_segments_and_a_note_without_number(self) -> None:
        """字删空的段照留外框，没有印刷注号的原注显示“注”。"""
        for seg in self.snapshot["segments"]:
            if seg["segment_id"] in ("U0012", "U0014"):
                seg["text"] = ""
                self.states[seg["segment_id"]] = {"state": "无文字", "translation_version_id": None}
            if seg["segment_id"] == "U0011":
                seg["note_no"] = ""
        shutil.rmtree(self.folder)
        write_page(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                   figure_modes=self.figure_modes, config=SMALL)
        self.assertEqual(self.problems(), [])

    def test_lost_pages_at_both_ends_and_in_a_row(self) -> None:
        """开头缺页放在最前，挂账页上有段的放在那一段前面，末尾缺页放在最后；一页一个占位。"""
        self.snapshot["pending_pages"] = ["p1", "p3", "p4", "p5"]
        shutil.rmtree(self.folder)
        write_page(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                   figure_modes=self.figure_modes, config=SMALL)
        self.assertEqual(self.problems(), [])
        html = (self.folder / "index.html").read_text(encoding="utf-8")
        shown = re.findall(r'data-seg="(U\d+)" data-role="(?!原注)|<p class="lost">原书第 (\d) 页', html)
        self.assertEqual(["".join(x) for x in shown],
                         ["1", "U0001", "U0002", "U0003", "U0004", "U0008", "U0009", "3", "4", "U0012", "U0013", "5"])


class TestLeftUntranslated(WebCase):
    """照委托不译的部分收在书末放原文；没委托的页写明。预期手写，两头都对着它。"""

    ASIDE = ("U0009", "U0012", "U0013", "U0014")  # 图、表、正文、它的注

    def setUp(self) -> None:
        super().setUp()
        for sid in self.ASIDE[1:]:  # 那张图没有说明文字，照旧是无文字，只是跟着收在书末
            self.states[sid] = {"state": "不译", "translation_version_id": None}
        progress = self.snapshot["page_progress"]
        self.snapshot["pending_pages"] = self.snapshot["unchecked_boundaries"] = []
        progress["p3"] = {**progress["p3"], **dict.fromkeys(("transcribe_state", "page_content_kind", "proofread_state"), "没委托")}
        self.given = {"title": TITLE, "figure_modes": self.figure_modes, "page_config": SMALL, "aside": frozenset(self.ASIDE)}
        shutil.rmtree(self.folder)
        for name, data in build_web(self.book.store, self.snapshot, self.states, **self.given, **self.book.laid()).items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.html = (self.folder / "index.html").read_text(encoding="utf-8")

    def problems(self) -> list[str]:
        return web_problems(self.book.store, self.folder, self.snapshot, self.states, recheck_pages=False, **self.given)

    def test_source_is_shown_at_the_end_and_the_page_is_named(self) -> None:
        self.assertEqual(self.problems(), [])
        body, rest = self.html.split('<section class="aside">')
        aside, rest = rest.split("</section>\n<section class=\"notes\">")
        self.assertEqual(re.findall(r'data-seg="(U\d+)"', aside), list(self.ASIDE))
        self.assertTrue(aside.startswith("\n<h2>没有译的部分</h2>"))
        source = {s["segment_id"]: s["text"] for s in self.snapshot["segments"]}
        self.assertIn(source["U0012"].split("\n")[0], aside)
        self.assertNotIn("〔假译〕", aside)
        no = next(s["note_no"] for s in self.snapshot["segments"] if s["segment_id"] == "U0014")
        self.assertIn(f'<h3 class="note-head">原注 <span class="note-no">{no}</span></h3>', aside)  # 印的注号不丢
        self.assertNotIn("<details", aside)
        for sid in self.ASIDE:
            self.assertNotIn(f'data-seg="{sid}"', body + rest)
        self.assertIn("原书第 3 页没有委托办。", self.html)
        self.assertRegex(self.html, r'data-item="原件">共 \d+ 页，其中 1 页没有委托办<')
        self.assertNotIn("原书第 3 页", re.search(r'data-item="没对校">(.*?)</dd>', self.html).group(1))

    def test_a_segment_moved_lost_or_mislabelled_is_caught(self) -> None:
        one = block(self.html, "U0012")
        for name, broken, code in (
                ("丢了", self.html.replace(one, ""), "K12"),
                ("混进正文", self.html.replace(one, "").replace("</main>", one + "</main>"), "K7"),
                ("标成译成", self.html.replace(one, one.replace('data-state="不译"', 'data-state="译成"')), "K8"),
                ("字改了", self.html.replace(one, one.replace("\t", " ", 1)), "K9"),
                ("整块不见", re.sub(r'(?s)<section class="aside">.*?</section>\n(?=<section class="notes">)', "", self.html), "K6"),
                ("页没写明", self.html.replace("原书第 3 页没有委托办", "原书第 3 页是空白页"), "K14")):
            with self.subTest(name=name):
                (self.folder / "index.html").write_bytes(broken.encode("utf-8"))
                self.assertNotEqual(broken, self.html)
                self.assertTrue(any(p.startswith(code + " ") for p in self.problems()), self.problems())

    def test_left_out_without_being_listed_is_refused_by_both(self) -> None:
        self.given["aside"] = frozenset(self.ASIDE[:-1])
        self.assertTrue(any("U0014" in p and p.startswith("K2 ") for p in self.problems()))
        with self.assertRaisesRegex(WebBuildError, "U0014"):
            build_web(self.book.store, self.snapshot, self.states, **self.given, **self.book.laid())


class TestTheGeneratorAgrees(WebCase):
    """真生成的网页交给核对。两边口径差一点，这本书的网页就永远出不来，制作请求也卡住。"""

    def check_generated(self, *, title: str = TITLE) -> str:
        shutil.rmtree(self.folder)
        given = {"title": title, "figure_modes": self.figure_modes, "page_config": SMALL}
        for name, data in build_web(self.book.store, self.snapshot, self.states, **given, **self.book.laid()).items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.assertEqual(web_problems(self.book.store, self.folder, self.snapshot, self.states,
                                      recheck_pages=False, **given), [])
        return (self.folder / "index.html").read_bytes().decode("utf-8")

    def test_blanks_around_a_printed_note_number_are_kept(self) -> None:
        """U0005、U0006 互相引用（跳回那一行），U0006 又没校完（书末清单）：注号首尾的空白照原样写。"""
        self.states["U0006"]["state"] = "没校完"
        for blank in (" ", "\t", "\n", "\u3000", "\u00a0"):
            for number in (f"2{blank}", f"{blank}2", blank):
                with self.subTest(number=number):
                    for seg in self.snapshot["segments"]:
                        if seg["segment_id"] == "U0006":
                            seg["note_no"] = number
                    html = self.check_generated()
                    self.assertIn(f">原注 {number}</a>", block(html, "U0005"))
                    self.assertIn(f"，原注 {number}</a></li>", html)

    def test_a_blank_dropped_from_a_note_number_is_caught(self) -> None:
        for seg in self.snapshot["segments"]:
            if seg["segment_id"] == "U0006":
                seg["note_no"] = "2 "
        self.html = self.check_generated()
        self.swap(">原注 2 </a>", ">原注 2</a>", inside="U0005")
        self.assert_said("K13", "U0005")

    def test_a_title_that_looks_like_an_inner_mark(self) -> None:
        """书名是读者填的，照字显示，不当成露了内部记号。"""
        for title in ("薄线[[注:1]]", "[[缺:G0001]] U0001", " G0002 "):
            with self.subTest(title=title):
                self.check_generated(title=title)


class TestThirteenBreaks(WebCase):
    """十三种破坏，一种一条。"""

    def test_01_a_segment_is_missing(self) -> None:
        self.save(self.html.replace(block(self.html, "U0004"), ""))
        self.assert_said("K7", "少了段 U0004", "第 1、2 页", "应当在段 U0003", "后面")
        self.assert_said("K13", "U0010", "落空")

    def test_02_a_segment_appears_twice(self) -> None:
        self.save(self.html.replace(block(self.html, "U0012"), block(self.html, "U0012") * 2))
        self.assert_said("K7", "段 U0012", "第 4 页", "出现 2 次")
        self.assert_said("K6", "id", "重复")

    def test_03_two_segments_swap_places(self) -> None:
        one, two = block(self.html, "U0012"), block(self.html, "U0013")
        self.save(self.html.replace(one + two, two + one))
        self.assert_said("K7", "从第 8 个位置起次序不同", "U0012", "U0013")

    def test_03_two_segments_swap_only_their_words(self) -> None:
        one, two = "〔假译〕第一页的星。", "〔假译〕第二页的星。"
        self.save(self.html.replace(one, "@").replace(two, one).replace("@", two))
        self.assert_said("K9", "U0007", "第 6 个字起不同", "一页", "二页")
        self.assert_said("K9", "U0010", "第 6 个字起不同")

    def test_04_an_old_draft_of_the_same_length(self) -> None:
        self.swap("&lt;b&gt;粗体", "&lt;b&gt;细体", inside="U0013")
        self.assert_said("K9", "U0013", "第 4 页", "第 2 版译文", "第 8 个字起不同", "粗体", "细体", "实际放的是第 1 版")

    def test_05_a_note_is_missing(self) -> None:
        self.save(self.html.replace(block(self.html, "U0010"), ""))
        self.assert_said("K12", "少了段 U0010", "第 2 页", "原注 *")
        self.assert_said("K9", "U0004", "应通到段 U0010", "落空")

    def test_05_a_note_nobody_cites_is_missing(self) -> None:
        self.save(self.html.replace(block(self.html, "U0014"), ""))
        self.assert_said("K12", "少了段 U0014", "第 4 页", "原注 9")

    def test_06_a_note_mark_points_to_another_note(self) -> None:
        self.swap('href="#s-6"', 'href="#s-11"', inside="U0005")
        self.assert_said("K9", "U0005", "“2”", "应通到段 U0006", "实际通到段 U0011")
        self.assert_said("K13", "U0006", "段 U0011")

    def test_06_two_stars_are_swapped(self) -> None:
        one, two = block(self.html, "U0002"), block(self.html, "U0004")
        self.save(self.html.replace(one, one.replace('href="#s-7"', 'href="#s-10"'))
                  .replace(two, two.replace('href="#s-10"', 'href="#s-7"')))
        self.assert_said("K9", "段 U0002", "“*”", "应通到段 U0007", "实际通到段 U0010")
        self.assert_said("K9", "段 U0004", "“*”", "应通到段 U0010", "实际通到段 U0007")

    def test_07_a_figure_file_is_missing(self) -> None:
        (self.folder / "figures" / "figure-0002.png").unlink()
        self.assert_said("K3", "缺文件 figures/figure-0002.png", "U0009", "第 2 页")
        self.assert_said("K5", "U0009", "第 2 页", "figures/figure-0002.png")

    def test_07_an_img_is_missing(self) -> None:
        self.swap('<img class="figure" src="figures/figure-0001.png" alt="原书第 1 页的图">\n', "")
        self.assert_said("K5", "U0003", "第 1 页", "figures/figure-0001.png", "实际 0 张")

    def test_07_a_whole_figure_is_missing(self) -> None:
        self.save(self.html.replace(block(self.html, "U0009"), ""))
        self.assert_said("K7", "少了段 U0009", "第 2 页", "图")

    def test_08_a_figure_file_holds_another_picture(self) -> None:
        figures = self.folder / "figures"
        (figures / "figure-0001.png").write_bytes((figures / "figure-0002.png").read_bytes())
        self.assert_said("K5", "U0003", "figures/figure-0001.png", "和从原件重裁的不一样")

    def test_08_a_figure_links_another_file(self) -> None:
        self.swap('src="figures/figure-0001.png"', 'src="pages/page-0001.png"')
        self.assert_said("K5", "U0003", "应当连 figures/figure-0001.png", "实际连 pages/page-0001.png",
                         "和从原件重裁的不一样")

    def test_09_a_page_image_is_missing(self) -> None:
        (self.folder / "pages" / "page-0003.png").unlink()
        self.assert_said("K3", "pages/page-0003.png", "第 3 页")
        self.assert_said("K4", "pages/page-0003.png", "第 3 页")

    def test_10_a_gap_points_to_the_wrong_page(self) -> None:
        whole = block(self.html, "U0004")
        shown, source = whole.split("<details", 1)
        gap = 'class="gap" href="pages/page-000{}.png"'
        self.save(self.html.replace(whole, shown.replace(gap.format(2), gap.format(1)) + "<details" + source))
        self.assert_said("K9", "U0004", "第 1 处缺口应在第 2 页", "实际指第 1 页")
        self.save(self.html.replace(whole, shown + "<details" + source.replace(gap.format(2), gap.format(1))))
        self.assert_said("K10", "U0004", "第 1 处缺口应在第 2 页", "实际指第 1 页")

    def test_11_two_figures_swap_links(self) -> None:
        one, two = 'src="figures/figure-0001.png"', 'src="figures/figure-0002.png"'
        self.save(self.html.replace(one, "@").replace(two, one).replace("@", two))
        self.assert_said("K5", "U0003", "应当连 figures/figure-0001.png", "实际连 figures/figure-0002.png")
        self.assert_said("K5", "U0009", "应当连 figures/figure-0002.png", "实际连 figures/figure-0001.png")

    def test_12_an_outside_link(self) -> None:
        url = "https:" + "//outside.example/x"
        self.swap("</h2>\n", f'</h2>\n<a href="{url}">看</a>\n', inside="U0001")
        self.assert_said("K17", url, "<a>", "U0001")

    def test_12_an_outside_picture(self) -> None:
        url = "//outside.example/x.png"
        self.swap('<p class="page-links">', f'<img class="figure" src="{url}" alt=""><p class="page-links">',
                  inside="U0009")
        self.assert_said("K17", url, "<img.figure>", "U0009")

    def test_12_an_outside_address_in_style_script_or_other_attributes(self) -> None:
        url = "https:" + "//outside.example/x"
        for old, new, where in (
            ("[hidden]", f"@import '{url}';[hidden]", "<style>"),
            ("[hidden]", f"body{{background:URL({url})}}[hidden]", "<style>"),
            ("var opened", f"fetch('{url}');var opened", "<script>"),
            ('<html lang="zh-CN">', f'<html lang="zh-CN" data-from="{url}">', "<html>"),
        ):
            with self.subTest(new=new):
                self.swap(old, new)
                self.assert_said("K17", url, where)

    def test_13_the_untranslated_mark_is_removed(self) -> None:
        mark = '<p class="untranslated">这一段没有译成</p>\n'
        self.swap(mark, "", inside="U0008")
        self.assert_said("K8", "U0008", "第 2 页", "这一段没有译成", "实际 0 次")
        whole = block(self.html, "U0008")
        self.save(self.html.replace(whole, whole.replace(mark, "").replace('data-state="没译成"', 'data-state="译成"')))
        self.assert_said("K8", "U0008", "应当标“没译成”", "实际标“译成”")


class TestOtherBreaks(WebCase):
    def test_extra_file(self) -> None:
        (self.folder / "pages" / "note.txt").write_bytes(b"x")
        self.assert_said("K3", "多出文件 pages/note.txt")

    def test_missing_folder_and_missing_index(self) -> None:
        (self.folder / "index.html").unlink()
        self.assert_said("K3", "缺文件 index.html")
        shutil.rmtree(self.folder)
        self.assert_said("K6", "index.html 读不到")

    def test_page_image_content_changed(self) -> None:
        (self.folder / "pages" / "page-0002.png").write_bytes(b"x")
        self.assert_said("K4", "第 2 页", "pages/page-0002.png", "不一样")

    def test_not_utf8(self) -> None:
        (self.folder / "index.html").write_bytes(self.html.encode("gb18030"))
        self.assert_said("K6", "不是 UTF-8")

    def test_bytes_rules(self) -> None:
        for data, words in ((self.html.replace("\n", "\r\n"), "CR"), ("\ufeff" + self.html, "BOM"),
                            (self.html + "\n", "末尾")):
            with self.subTest(words=words):
                self.save(data)
                self.assert_said("K6", words)

    def test_unbalanced_tags(self) -> None:
        self.swap("</h2>\n", "\n", inside="U0001")
        self.assert_said("K6", "标签没配平")

    def test_raw_markup_and_unescaped_ampersand(self) -> None:
        self.swap('<div class="text">〔假译〕&lt;b&gt;粗体&lt;/b&gt;', '<div class="text">〔假译〕<b>粗体</b>')
        self.assert_said("K6", "<b>", "U0013")
        self.assert_said("K9", "U0013")
        self.swap("粗体&lt;/b&gt; &amp; 其他", "粗体&lt;/b&gt; & 其他")
        self.assert_said("K6", "没有照约定转义")

    def test_a_state_is_missing(self) -> None:
        del self.states["U0004"]
        self.assert_said("K2", "U0004", "没有交代")

    def test_translated_without_a_version(self) -> None:
        self.states["U0004"]["translation_version_id"] = None
        self.assert_said("K2", "U0004", "没写用哪一版")

    def test_version_of_another_segment_or_kind_or_nowhere(self) -> None:
        self.states["U0004"]["translation_version_id"] = self.states["U0002"]["translation_version_id"]
        self.assert_said("K2", "U0004", "不是这一段的译文", "U0002")
        self.states["U0004"]["translation_version_id"] = self.snapshot["segments"][3]["version_id"]
        self.assert_said("K2", "U0004", "不是这一段的译文", "segment")
        self.states["U0004"]["translation_version_id"] = 999_999
        self.assert_said("K2", "U0004", "取不出来")

    def test_figure_without_a_mode(self) -> None:
        del self.figure_modes["U0009"]
        self.assert_said("K2", "U0009", "没写明")

    def test_state_in_the_page_differs(self) -> None:
        self.swap('data-state="没校完"', 'data-state="译成"', inside="U0013")
        self.assert_said("K8", "U0013", "应当标“没校完”", "实际标“译成”")

    def test_inner_marks_shown_to_the_reader(self) -> None:
        self.swap("没有做通读，", "没有做通读（U0004），")
        self.assert_said("K18", "U0004")
        self.swap('alt="原书第 1 页的图"', 'alt="[[缺:G0001]]"')
        self.assert_said("K18", "alt", "[[缺:")
        self.swap("〔假译〕见注", "〔假译〕见注[[注:U0006]]")
        self.assert_said("K18", "[[注:", "U0005")

    def test_repeated_id(self) -> None:
        self.swap('id="s-12"', 'id="s-13"')
        self.assert_said("K6", "id “s-13”重复", "U0012", "U0013")

    def test_page_buttons_do_not_match(self) -> None:
        button = '<a class="page-link" href="pages/page-0002.png">看原书第 2 页</a>'
        self.swap(button, "", inside="U0004")
        self.assert_said("K11", "U0004", "应有 2 项，实有 1 项", "第 2 页")
        self.swap(button, button * 2, inside="U0004")
        self.assert_said("K11", "U0004", "应有 2 项，实有 3 项")

    def test_a_page_button_opens_another_page(self) -> None:
        """按钮上的字没错、个数也没错，只是点开的是别的页。"""
        self.swap('href="pages/page-0002.png">看原书第 2 页', 'href="pages/page-0001.png">看原书第 2 页', inside="U0004")
        self.assert_said("K11", "U0004", "少了 “看原书第 2 页→第 2 页”", "多出 “看原书第 2 页→第 1 页”")

    def test_about_items(self) -> None:
        item = re.search(r"<dt>没校完的段</dt>\n<dd.*?</dd>\n", self.html).group(0)
        self.swap(item, "")
        self.assert_said("K16", "少了", "没校完")
        self.swap("共 3 处", "共 4 处")
        self.assert_said("K16", "看不清的地方", "共 3 处", "共 4 处")
        self.swap("，2 处", "，1 处")
        self.assert_said("K16", "看不清的地方", "2 处")

    def test_unpaired_note_mark_made_into_a_link(self) -> None:
        self.swap('<sup class="ref-dead">7</sup>', '<a class="ref" id="ref-99" href="#s-14"><sup>7</sup></a>')
        self.assert_said("K9", "U0002", "点不动的注号“7”", "U0014")

    def test_back_links(self) -> None:
        self.swap('、<a class="back-link" href="#ref-7">原注 2</a>', "", inside="U0005")
        self.assert_said("K13", "U0005", "应有 3 项，实有 2 项", "U0006")
        self.swap('href="#ref-1"', 'href="#ref-2"', inside="U0005")
        self.assert_said("K13", "U0005", "少了", "U0001")

    def test_lost_page_moves_and_blank_page_has_no_link(self) -> None:
        lost = re.search(r'<section class="lost-page">.*?</section>\n', self.html, re.S).group(0)
        self.save(self.html.replace(lost, "").replace("</main>\n", lost + "</main>\n"))
        self.assert_said("K7", "原书第 3 页没有抄出来的占位", "次序不同")
        blank = re.search(r'<section class="empty-pages">.*?</section>\n', self.html, re.S).group(0)
        self.swap(blank, "")
        self.assert_said("K14", "原书第 5 页没有地方打得开")

    def test_toc_title_and_opened_source(self) -> None:
        self.swap('class="toc-link" href="#s-1"', 'class="toc-link" href="#s-2"')
        self.assert_said("K15", "目录", "段 U0001", "段 U0002")
        self.swap("<h1>", "<h1>新")
        self.assert_said("K15", "<h1>")
        self.swap('<details class="src">', '<details class="src" open>', inside="U0012")
        self.assert_said("K10", "U0012", "收起")

    def test_source_text_changed(self) -> None:
        self.swap("Ape\t12", "Ape 12", inside="U0012")
        self.assert_said("K10", "U0012", "展开的应当是原文")

    def test_check_web_lists_everything_at_once(self) -> None:
        self.save(self.html.replace("共 5 页", "共 6 页").replace("<h1>", "<h1>新"))
        (self.folder / "pages" / "page-0003.png").unlink()
        with self.assertRaises(WebCheckError) as caught:
            check_web(self.book.store, self.folder, self.snapshot, self.states, title=TITLE,
                      figure_modes=self.figure_modes, page_config=SMALL, recheck_pages=False)
        self.assertEqual({p.split(" ")[0] for p in caught.exception.problems}, {"K3", "K4", "K15", "K16"})
        for problem in caught.exception.problems:
            self.assertIn(problem, str(caught.exception))


class TestCopiesStaySeparate(unittest.TestCase):
    def test_a_copy_spoiled_before_an_error_touches_nothing_else(self) -> None:
        """一份副本改了嵌套值、网页和书库以后出错：模板和另一份不变，临时目录删得掉，还能再开一份好的。"""
        def seen(book):
            return copy.deepcopy((book.snapshot, book.states, book.figure_modes, digests(book.store.book_dir.parent / "good"),
                                  book.store.get_adopted_artifact("U0001", artifact_kind="translation").content))

        other = SmallBook.open_copy(self.addCleanup)
        template = book_template("成品核对小书", SmallBook.build)
        before, files = seen(other), digests(template)
        spoiled = unittest.TestCase()  # 只借它登记清理
        with self.assertRaisesRegex(RuntimeError, "改到一半"):
            try:
                book = SmallBook.open_copy(spoiled.addCleanup)
                folder = book.store.book_dir.parent
                book.snapshot["segments"][0]["text"] = "弄坏"
                book.states["U0001"]["state"] = "没译成"
                book.figure_modes["U0003"] = "整页"
                (folder / "good" / "index.html").write_bytes(b"x")
                save_translation(book.store, "U0001", "弄坏")
                raise RuntimeError("改到一半")
            finally:
                cleaned = spoiled.doCleanups()
        self.assertTrue(cleaned and not folder.exists(), "临时目录没删掉")
        self.assertEqual(digests(template), files)
        self.assertEqual(seen(other), before)
        self.assertEqual(seen(SmallBook.open_copy(self.addCleanup)), before)


class TestFivePages(unittest.TestCase):
    """五页真 PDF、真页图：底本和图都从原文件重核一遍（K1）。"""

    def test_real_pages_pass_and_a_bad_stored_page_image_is_caught(self) -> None:
        cache_page_rendering(self)
        tmp = make_temp_dir("echeck5_")
        self.addCleanup(rmtree_safe, tmp)
        store = BookStore.create_book(tmp / "book", book_id="b", title="薄线", selected_connector_name="fake_main",
                                      selected_model="fake-m1", budget_limit_micros=10_000_000)
        fake, disp = scripts.open_dispatcher(store)
        for resource in (store, fake, disp):
            self.addCleanup(resource.close)
        fake.enqueue(*scripts.happy_steps(False))
        snapshot = read_book(store, disp, pdf_bytes=scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
        states = {s["segment_id"]: {"state": "译成", "translation_version_id": store.save_and_adopt_artifact(
            artifact_id=s["segment_id"], artifact_kind="translation",
            content={"segment_id": s["segment_id"], "translation": "〔假译〕" + s["text"], "new_names": []})}
            for s in snapshot["segments"]}
        given = {"title": "薄线", "figure_modes": {s["segment_id"]: "裁图" for s in snapshot["segments"]
                                                 if s["role"] == "图"}}
        folder = tmp / "v0001"
        write_page(store, folder, snapshot, states, config=DEFAULT_PAGE_IMAGE_CONFIG, **given)
        self.assertEqual(web_problems(store, folder, snapshot, states, **given), [])
        # 存下的第 3 页图被换掉：网页没动，也要拦住
        path = next(store.originals_dir.glob("page_img_p3*"))
        path.chmod(0o600)
        path.write_bytes(store.read_original_bytes("page_img_p2"))
        found = web_problems(store, folder, snapshot, states, **given)
        self.assertTrue(any(p.startswith("K1 ") and "p3" in p for p in found), found)


if __name__ == "__main__":
    unittest.main()
