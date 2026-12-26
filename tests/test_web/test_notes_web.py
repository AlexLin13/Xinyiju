"""AI 注、导读在网页上的样子和核对。

网页走产品的出版入口，预期手写；核对逐样弄坏一处，说得出是哪一条才算拦住。
"""

from __future__ import annotations

import hashlib
import re
import unittest
from html import unescape
from unittest import mock

from tests.helpers import cache_page_rendering
from tests.n_books import NoteBook
from xinyiju import commission as cm
from xinyiju import contents, e_check, e_publish, e_state, e_web, edition, n_state
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_check import WebCheckError, web_problems
from xinyiju.page_images import crop_figure

SAMPLE = "。这是样书，译文是模拟的，不是真译稿"
WITH_NOTES, PLAIN = f"本书由 AI 翻译并加注，建议联网查证{SAMPLE}", f"本书由 AI 翻译，建议联网查证{SAMPLE}"
LAMP_TEXT = "那时的灯烧油，要有人整夜添油、剪芯 & 擦玻璃，人一打盹灯就灭。众人不信的是灯，不是人。<script>alert(\"灯\")</script>"


def about(html: str) -> dict[str, str]:
    return {k: re.sub("<[^>]+>", "", v) for k, v in re.findall(r'(?s)<dd data-item="([^"]+)">(.*?)</dd>', html)}


def line_of(html: str, words: str) -> str:
    found = [x for x in html.splitlines() if words in re.sub("<[^>]+>", "", x) and 'class="text' in x]
    assert len(found) == 1, found
    return found[0]


_cropped: dict[tuple, object] = {}


def _crop_once(pdf: bytes, page: int, box: list, config: object) -> object:
    key = (hashlib.sha256(pdf).digest(), page, tuple(box), config)
    if key not in _cropped:
        _cropped[key] = crop_figure(pdf, page, box, config)
    return _cropped[key]


class WebCase(NoteBook):
    def setUp(self) -> None:
        super().setUp()
        cache_page_rendering(self)
        for where in (e_web, e_check):  # 裁图准不准由 test_e_web、test_e_check 考；这里同一张只裁一次
            self.patch(where, "crop_figure", _crop_once)

    def page(self) -> str:
        """出一版，交回网页全文；没有核对过的出不来。"""
        self.result = self.publish()
        return self.result.index_path.read_text(encoding="utf-8")

    def noted_page(self, sample: str = "海港小书", **asked) -> str:
        self.open_noted(sample, **asked, done=not asked)
        self.assertTrue(self.annotate())
        return self.page()


class TestThePage(WebCase):
    def test_marks_lists_guide_plain_words_and_the_parts_left_out(self) -> None:
        html = self.noted_page()
        self.assertIn(f'<p class="notice">{WITH_NOTES}</p>', html)
        # 记号挂在落点后面；和原注落在同一处时，两个记号各写各的
        self.assertIn('能一直点着<a class="ref ai" id="ai-ref-1" href="#ai-1"><sup>AI注1</sup></a>。', line_of(html, "一直点着"))
        self.assertRegex(line_of(html, "都记下来"), r'记下来。<a class="ref ai" id="ai-ref-2" href="#ai-2"><sup>AI注2</sup></a>'
                                                r'<a class="ref" id="ref-2" href="#s-10"><sup>2</sup></a></div>$')
        self.assertRegex(html, r'一八四〇年<a class="ref ai" id="ai-ref-3" href="#ai-3"><sup>AI注3</sup></a></div>')  # 表里不插，挂在表末
        # 书末两列分开，各写明是哪一种，都能跳回
        self.assertLess(html.index("<h2>原注</h2>"), html.index("<h2>AI 注</h2>"))
        listed = html.split('<section class="ai-notes" id="ai-notes">')[1].split('<section class="empty-pages">')[0]
        self.assertEqual(re.findall(r'<h3 class="note-head">(.*?)</h3>', listed),
                         [f'AI 注 <span class="note-no">{n}</span>' for n in (1, 2, 3)])
        self.assertEqual(re.findall(r'class="back-link" href="#(.*?)">(.*?)<', listed), [(f"ai-ref-{n}", "正文") for n in (1, 2, 3)])
        self.assertEqual(unescape(re.search(r'<div class="note-text">(.*?)</div>', listed).group(1)), LAMP_TEXT)
        self.assertEqual(html.count("<script>"), 1)  # 只有网页自己的那一段
        # 导读在卷首、默认收着、标明 AI 写的；复审删掉的那一段不在
        guide = html.split('<section class="guide">')[1].split("</section>")[0]
        self.assertLess(html.index('<section class="guide">'), html.index('<nav class="toc">'))
        self.assertIn('<details class="guide-fold"><summary class="guide-head">导读（AI 写的，可以跳过）</summary>', guide)
        self.assertEqual(guide.count('class="guide-text"'), 2)
        self.assertIn("&lt;b&gt;不必&lt;/b&gt;", guide)
        self.assertNotIn("一个也没有找到", html)
        said = about(html)
        self.assertEqual(said["AI 注"], "3 条，都标明是 AI 注，书末列在一起")
        self.assertEqual(said["导读"], "有，放在卷首，是 AI 写的，可以跳过")
        self.assertIn("原书第 3、8 页里有定了不译的部分", said["译了哪些"])
        self.assertEqual(said["没做的"], "本书由 AI 翻译并加注，建议联网查证。办的时候没有联网查证，没有请人核对")
        self.assertNotIn("没有做通读", html)

        # 不译的部分能回到自己那一页；目录里只有采用的题名，扉页上的书名不列
        aside = html.split('<section class="aside">')[1].split('<section class="notes">')[0]
        for block, page in (("Printed for T. Vale", 3), ("All rights reserved.", 3), ("Tides and Tide-Tables", 8)):
            tail = aside.split(block, 1)[1].split("</section>")[0]
            self.assertIn(f'<a class="page-link" href="pages/page-{page:04d}.png">看原书第 {page} 页</a>', tail)
        self.assertEqual(re.findall(r'class="toc-link"[^>]*>([^<]*)<', html), ["第一章　守灯人", "第二章　沉船"])
        self.assertIn('<h2 class="text">海港书</h2>', html)

    def test_the_notice_changes_when_the_audit_drops_everything(self) -> None:
        self.open_noted()
        self.answer("note_audit", lambda request, made: {"find_words": [], "read_segments": [], "decisions": [
            {"id": u.unit_id, "verdict": "删", "why": "没有损失"} for u in request.units]})
        self.assertTrue(self.annotate())
        html = self.page()
        self.assertIn(f'<p class="notice">{PLAIN}</p>', html)
        self.assertNotIn("AI注", html)
        self.assertIn('<p class="ways"><a href="#text">直接读正文</a><a href="#about">关于这个中文版</a></p>', html)  # 没有注和导读，就没有它们的入口
        self.assertEqual(about(html)["AI 注"], "没有。写好的复审以后一条也没有留下")
        self.assertEqual(about(html)["导读"], "没有。写好的导读，复审以后整篇删去了")

    def test_what_the_source_leaves_open_is_told_and_checked(self) -> None:
        """没有着落的地方一处一条，链到原页和那一段；程序的号换成读者看得懂的话。漏一条、错一条都拦下。"""
        self.open_noted(notes=False, guide=False)
        self.leave_open()
        html = self.page()  # 出得来，就是两边各算各的、对上了
        cell = re.search(r'(?s)<dd data-item="没有着落">(.*?)</dd>', html).group(1)
        rows = re.findall(r"<li>(.*?)</li>", cell)
        self.assertEqual([re.sub("<[^>]+>", "", x) for x in rows], [
            "原书第 4 页、原书第 5 页：第 4 页末“when the harbour was”和第 5 页的原注开头“still full of ice”看来是接着的，没有接上"
            "（看过原图，说该接，却没能接上）",
            "原书第 4 页、原书第 5 页：“Captain Rowe came to…”那一段里的 &lt;spring&gt;，好像和 注号 说的不是一年（对着原图复看以后仍拿不准）看这一段",
            "原书第 6 页：多了一个词（复看有了结论，却没能改上：引文出现了两次）看这一段",
            "原书第 6 页：印错了（说有错的那几个字，底本里并没有，多半是看错了，所以没有改）看这一段"])
        self.assertEqual(re.findall(r'href="([^"]+)"', rows[0])[:2], ["pages/page-0004.png", "pages/page-0005.png"])
        self.assertEqual(re.search(r'class="seg-link" href="#([^"]+)"', rows[1]).group(1),
                         re.search(rf'id="([^"]+)" data-seg="{self.sid("Captain Rowe")}"', html).group(1))
        now = edition.current(self.store)
        states = {k: {"state": v.state, "translation_version_id": v.translation_version_id} for k, v in now.states.items()}
        for name, broken in (("少列一道缝", html.replace(f"<li>{rows[0]}</li>", "")), ("漏一条", html.replace(f"<li>{rows[1]}</li>", "")), ("错一条", html.replace("多了一个词", "少了一个词")),
                             ("指错段", html.replace(rows[2], rows[2].replace('href="#s-', 'href="#s-1')))):
            with self.subTest(name=name):
                self.assertNotEqual(broken, html)
                self.result.index_path.write_bytes(broken.encode("utf-8"))
                found = web_problems(self.store, self.result.index_path.parent, now.snapshot, states, recheck_pages=False, title=now.title,
                                     figure_modes=e_publish.figure_modes(self.store, now.snapshot), aside=now.aside,
                                     web_format=e_publish.WEB_FORMAT)
                self.assertTrue(any(p.startswith("K16 ") and "没有着落" in p for p in found), found)
        # 拼网页的那一方自己归漏了一道缝：网页前后一致，核对从底本另归一遍，照样不让出
        real = e_web.open_questions
        self.patch(e_web, "open_questions", lambda snapshot: [q for q in real(snapshot) if "没有接上" not in q["what"]])
        with self.assertRaisesRegex(WebCheckError, "没有着落的地方”：应有 4 项，实有 3 项；少了.*harbour was"):
            self.publish()

    def test_a_quote_that_cannot_be_placed_goes_to_the_end_of_the_segment(self) -> None:
        """找不到、不唯一、空的都落段末；挂在原注里的，编号排在正文后面。读者改过的写明。"""
        self.open_noted(done=True)
        note = self.sid("The light was first lit")
        self.change_note("A0001", quote="一")  # 这一段里不止一个
        self.change_note("A0002", quote="没有这句话")
        self.change_note("A0005", segment_id=note, quote="奉镇上之命", text="换过的 <注>")
        html = self.page()
        self.assertRegex(line_of(html, "一直点着"), r'能一直点着。<a class="ref ai" id="ai-ref-1"')
        self.assertRegex(line_of(html, "都记下来"), r'<sup>2</sup></a><a class="ref ai" id="ai-ref-2"[^>]*><sup>AI注2</sup></a></div>$')
        self.assertIn('奉镇上之命<a class="ref ai" id="ai-ref-3" href="#ai-3">', html)
        self.assertIn('AI 注 <span class="note-no">3</span>，读者改定</h3>\n<div class="note-text">换过的 &lt;注&gt;</div>\n'
                      '<p class="back">跳回引用处：<a class="back-link" href="#ai-ref-3">原注 1</a>', html)
        self.assertIn("其中 3 条由读者改定", about(html)["AI 注"])


class TestTheLayeredToc(WebCase):
    def test_chapters_nest_and_a_heading_inside_a_paragraph_is_listed_by_its_own_words(self) -> None:
        """卷套章、章套段首兼着的小题；上级收在书末没进目录的，挂到再上一级。挪一层、改一个字都拦下。"""
        self.open_noted(done=True)
        titles = [n["segment_id"] for n in e_state.outline(self.store, self.snapshot)]
        book, first, second = titles[:3]
        rowe, aside = self.sid("Captain Rowe"), sorted(cm.set_aside(self.store))[0]

        def node(sid: str, parent: str, text: str = "", whole: bool = True) -> dict:
            return {"segment_id": sid, "parent": parent, "level": 0, "text": text, "source_text": "Rowe <1>", "whole": whole, "kind": "题名"}

        made = [node(book, ""), node(aside, book), node(first, aside), node(rowe, first, "罗船长 <一>", False), node(second, "")]
        self.patch(e_state, "outline", lambda store, snapshot: made)
        html = self.page()
        nav = html.split('<nav class="toc">')[1].split("</nav>")[0]
        self.assertEqual(re.sub(r'<a class="toc-link" href="#s-\d+">', "<a>", nav).replace("\n", ""),
                         "<h2>目录</h2><ol><li><a>海港书</a><ol><li><a>第一章　守灯人</a><ol><li><a>罗船长 &lt;一&gt;</a></li></ol></li>"
                         "</ol></li><li><a>第二章　沉船</a></li></ol>")
        self.assertIn('<p class="ways"><a href="#text">直接读正文</a><a href="#guide">导读（AI 写的）</a><a href="#ai-notes">AI 注（3 条）</a>'
                      '<a href="#about">关于这个中文版</a></p>', html)
        now = edition.current(self.store)
        states = {k: {"state": v.state, "translation_version_id": v.translation_version_id} for k, v in now.states.items()}
        deeper = html.replace("</a>\n</li>\n</ol>\n</li>\n</ol>\n</li>\n<li>", "</a>\n</li>\n</ol>\n</li>\n<li>", 1).replace(
            "</a>\n</li>\n</ol>\n</nav>", "</a>\n</li>\n</ol>\n</li>\n</ol>\n</nav>", 1)
        for name, broken in (("第二章挪进书名底下", deeper), ("小题少一个字", html.replace("罗船长 &lt;", "罗船 &lt;")),
                             ("捷径指错", html.replace('href="#about"', 'href="#text"'))):
            with self.subTest(name):
                self.assertNotEqual(broken, html)
                self.result.index_path.write_bytes(broken.encode("utf-8"))
                found = web_problems(self.store, self.result.index_path.parent, now.snapshot, states, recheck_pages=False, title=now.title,
                                     figure_modes=e_publish.figure_modes(self.store, now.snapshot), aside=now.aside, web_format=e_publish.WEB_FORMAT)
                self.assertTrue(found and all(p.startswith("K15 ") for p in found), found)


class TestAHeadingInsideAParagraph(WebCase):
    def test_the_paragraph_is_set_as_text_and_only_the_toc_takes_the_heading(self) -> None:
        """身份记作标题、其实段首兼着题名的一段：整段排成正文，目录只取那几个字；哪一头判错都拦下。整段是题名的照旧排成标题。"""
        self.open_noted(done=True)
        rows = e_state.outline(self.store, self.snapshot)
        sid = rows[1]["segment_id"]  # 第一章　守灯人
        right = [{**n, "whole": False, "text": "守灯人"} if n["segment_id"] == sid else n for n in rows]
        self.patch(e_state, "outline", lambda store, snapshot: right)
        html = self.page()
        frame = re.search(rf'(?s)<section class="seg" id="[^"]*" data-seg="{sid}".*?</section>', html).group(0)
        line = re.search(r'<div class="text">(第一章　守灯人<a class="ref".*?</a>)</div>', frame)
        self.assertIsNotNone(line, frame)
        self.assertNotIn("<h2", frame)
        self.assertEqual(re.findall(r'class="toc-link"[^>]*>([^<]*)<', html), ["守灯人", "第二章　沉船"])
        self.assertEqual(html.count('<h2 class="text">'), 3)  # 书名、第二章，和书末的一个
        now = edition.current(self.store)
        states = {k: {"state": v.state, "translation_version_id": v.translation_version_id} for k, v in now.states.items()}
        self.result.index_path.write_bytes(html.replace(frame, frame.replace(line.group(0), f'<h2 class="text">{line.group(1)}</h2>')).encode("utf-8"))
        found = web_problems(self.store, self.result.index_path.parent, now.snapshot, states, recheck_pages=False, title=now.title,
                             figure_modes=e_publish.figure_modes(self.store, now.snapshot), aside=now.aside, web_format=e_publish.WEB_FORMAT)
        self.assertTrue(any(p.startswith("K8 ") and sid in p and "<div.text>" in p for p in found), found)
        # 拼网页的一方把它当成整段题名：前后一致，核对的一方照目录的事实另判，不让出
        self.patch(contents, "rows_of", lambda *given: [{"segment_id": n["segment_id"], "parent": n["parent"], "text": None} for n in rows])
        with self.assertRaisesRegex(WebCheckError, rf"K8 段 {sid}.*<div.text>"):
            self.publish()


class TestBasis(WebCase):
    def basis(self) -> dict:
        now = edition.current(self.store)
        return e_publish._basis(self.store, now.snapshot, now.states, now.missing, e_publish.figure_modes(self.store, now.snapshot),
                                e_publish.DEFAULT_PAGE_IMAGE_CONFIG)

    def test_a_book_from_before_keeps_its_basis_and_its_page(self) -> None:
        self.open_noted(old=True)
        before = self.tables()
        self.assertTrue(self.annotate())
        self.assertEqual(self.tables(), before)  # 一道也不办，一个字不写
        self.assertEqual((edition.current(self.store).guide, edition.current(self.store).notes), (None, ()))
        basis = self.basis()
        self.assertEqual(set(basis), {"收在书末", "书名", "底本版本", "段", "图的放法", "输出配置", "没办成的", "确认的范围", "目录", "题名区"})
        self.assertEqual(basis["输出配置"]["网页格式"], 6)
        self.assertIsInstance(basis["目录"], list)
        html = self.page()
        self.assertEqual(about(html)["没做的"], "本书由 AI 翻译，建议联网查证。办的时候没有做通读，没有 AI 注，没有导读")
        self.assertNotIn(e_web._NOTE_STYLE, html)
        self.assertNotRegex(html, "AI注|ai-note|guide|校对和通读")
        self.assertIn('aria-label="原注"', html)
        self.assertFalse(self.publish(new=False).made_now)  # 旧版照样认得出，不逼着重出

    def test_a_page_begun_by_an_older_version_of_the_program_is_finished(self) -> None:
        """网页做到一半中断，书没变：接着出得来。真改过东西的，照旧停下说明。"""
        self.open_noted(done=True)

        def cut(point: str) -> None:
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.publish(fault_hook=cut)
        self.change_note("A0002", text="改过的字")
        with self.assertRaises(e_publish.BasisChanged):
            self.publish(new=False)
        self.store.conn.execute("DELETE FROM adopted_versions WHERE artifact_kind = 'revision'")
        self.store.rollback_adopted_version("A0002", self.store.list_artifact_versions("A0002", artifact_kind="ai_note")[0].version_id,
                                            artifact_kind="ai_note")
        made = self.publish(new=False)
        self.assertEqual((made.web_version, made.made_now), ("v0001", True))
        self.assertFalse(self.publish(new=False).made_now)

    def test_a_changed_note_changes_the_basis(self) -> None:
        self.open_noted(done=True)
        first = self.basis()
        self.assertEqual((first["输出配置"]["网页格式"], [x[0] for x in first["注"]]), (6, ["A0001", "A0002", "A0005"]))
        self.change_note("A0002", text="守灯人除了点灯，还要留一本日志，出了事可以查对。")  # 改回同样的字
        self.assertNotEqual(self.basis(), first)



class TestTheFactsAreReadOnce(WebCase):
    """办理页、改书页每看一眼都要拿“现在这份书”：附项的事实只重放一遍，底本只读一遍。数次数，不数秒。"""

    def read_through(self) -> tuple[edition.Edition, int, int]:
        built, sheets, facts = [], [], n_state.NoteFacts.__init__

        def build(this, *args, **more) -> None:
            built.append(1)
            facts(this, *args, **more)

        def sheet(*args):
            sheets.append(1)
            return read_snapshot(*args)

        with mock.patch.object(n_state.NoteFacts, "__init__", build), mock.patch.object(edition, "read_snapshot", sheet), \
                mock.patch.object(n_state, "read_snapshot", sheet):
            return edition.current(self.store), len(built), len(sheets)

    def test_while_the_extras_are_owed_and_after_they_are_done(self) -> None:
        self.open_noted()
        now, built, sheets = self.read_through()
        self.assertEqual((now.scope, [x["what"] for x in now.lacking]), ("正文", ["AI 注", "导读"]))
        self.assertEqual((built, sheets), (1, 1))
        self.assertTrue(self.annotate())
        now, built, sheets = self.read_through()
        self.assertEqual((now.scope, now.lacking), ("完整", ()))
        self.assertEqual((built, sheets), (1, 1))


class TestTheCheckCatches(WebCase):
    """每次只弄坏一处；说得出是哪一项、哪一条。"""

    def setUp(self) -> None:
        super().setUp()
        self.html = self.noted_page()
        self.folder = self.result.index_path.parent
        now = edition.current(self.store)
        self.now, self.states = now, {k: {"state": v.state, "translation_version_id": v.translation_version_id} for k, v in now.states.items()}
        self.given = {"title": now.title, "figure_modes": e_publish.figure_modes(self.store, now.snapshot), "aside": cm.set_aside(self.store),
                      "web_format": e_publish.WEB_FORMAT}

    def problems(self) -> list[str]:
        return web_problems(self.store, self.folder, self.now.snapshot, self.states, recheck_pages=False, **self.given)

    def put(self, **given) -> None:
        """换上另拼的一版正文；页图和裁图没有变，还是原来那几张。"""
        files = e_web.build_web(self.store, self.now.snapshot, self.states, **self.given, **given,
                                outline=contents.rows_of(self.store, self.now.snapshot, self.states, self.given["aside"], self.now.title),
                                front=contents.front(self.store))
        (self.folder / "index.html").write_bytes(files["index.html"])

    def test_one_thing_wrong_at_a_time(self) -> None:
        html = self.html
        second = re.search(r'(?s)<section class="ai-note" id="ai-2".*?</section>\n', html).group(0)
        paragraph = re.search(r'<div class="guide-text">原书的注.*?</div>\n', html).group(0)
        mark = re.search(r'<a class="ref ai" id="ai-ref-1".*?</a>', html).group(0)
        table = {
            "书末漏一条": (second, "", "K19", "A0002"),
            "书末多一条": (second, second + second.replace("ai-2", "ai-9").replace("ai-ref-2", "ai-ref-1").replace("A0002", "A0004"), "K19", "A0004"),
            "正文漏了记号": (mark, "", "K9", "A0001"),
            "记号挪了地方": (f"能一直点着{mark}。", f"能一直点着。{mark}", "K9", "A0001"),
            "记号指到别的注": (mark, mark.replace("#ai-1", "#ai-2"), "K9", "A0002"),
            "AI 注标成原注": ('id="ai-2" data-note="A0002">\n<h3 class="note-head">AI 注', 'id="ai-2" data-note="A0002">\n<h3 class="note-head">原注', "K19", "A0002"),
            "记号写成原注的样子": (mark, mark.replace('class="ref ai"', 'class="ref"'), "K9", "A0001"),
            "原注标成 AI 注": ('<h3 class="note-head">原注 <span class="note-no">1</span>', '<h3 class="note-head">AI 注 <span class="note-no">1</span>', "K12", "原注 1"),
            "注文改了字": ("整夜添油", "整天添油", "K19", "A0001"),
            "跳回别处": ('class="back-link" href="#ai-ref-2"', 'class="back-link" href="#ai-ref-1"', "K19", "A0002"),
            "漏一段导读": (paragraph, "", "K20", "第 2 段"),
            "多一段导读": (paragraph, paragraph + '<div class="guide-text">船上的人都没有找到。</div>\n', "K20", "没有找到"),
            "没标明 AI 写的": ("导读（AI 写的，可以跳过）", "导读", "K20", "AI 写的"),
            "导读一打开就展开": ('<details class="guide-fold">', '<details class="guide-fold" open="">', "K6", "open"),
            "顶部提示不符": (WITH_NOTES, PLAIN, "K15", "并加注"),
            "没写明是样书": (SAMPLE, "", "K15", "不是真译稿"),
            "书末说错条数": ("3 条，都标明", "2 条，都标明", "K16", "2 条"),
            "注文没有转义": ("&lt;script&gt;alert", "<script>alert", "K6", "script"),
        }
        self.assertEqual(self.problems(), [])
        for name, (old, new, code, words) in table.items():
            with self.subTest(name=name):
                self.assertEqual(html.count(old), 1, name)
                (self.folder / "index.html").write_bytes(html.replace(old, new).encode("utf-8"))
                found = self.problems()
                self.assertTrue(any(p.startswith(code + " ") and words in p for p in found), found)

    def test_what_the_program_dropped_or_added_is_seen_from_the_store(self) -> None:
        """拼网页的那一方少给、多给、没给，网页自己前后一致，也得对着库里拦下。"""
        now, notes, said = self.now, self.now.notes, self.now.annotations.said
        dropped = {**said, "AI 注": said["AI 注"].replace("3 条", "2 条")}
        for name, given, code in (
                ("少一条", {"notes": notes[:-1], "guide": now.guide, "said": dropped}, "K19"),
                ("一条不剩", {"notes": (), "guide": now.guide, "said": {**said, "AI 注": "没有。写好的后来都撤去了"}}, "K15"),
                ("没有导读", {"notes": notes, "guide": None, "said": {**said, "导读": "没有。报价时选了不要"}}, "K6"),
                ("当成老书", {}, "K16")):
            with self.subTest(name=name):
                self.put(**given)
                self.assertTrue(any(p.startswith(code + " ") for p in self.problems()), self.problems())
        self.change_note("A0005", state="不用", why="读者删去")
        self.put(notes=notes, guide=now.guide, said=said)
        self.assertTrue(any(p.startswith("K19 ") and "多出" in p and "A0005" in p for p in self.problems()))


if __name__ == "__main__":
    unittest.main()
