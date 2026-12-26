"""读着的时候接着办的几件事，在真浏览器里一件件走：先读的一版补齐了换过去、攒几处一起更新、撤回来认回原号、
还不能改时存草稿、改图的放法、带走、换版以后找不准的不替读者跳。

书都照产品的路办出来，页图是 1×1 的小图；后台命令在本进程里敲。没有装 Edge 的机器跳过。
"""

from __future__ import annotations

import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import ReviseBook
from tests.test_integration.test_reader_browser import EDGE, SEG, Browser, InProcess, Page
from tests.test_integration.test_text_first import TextCase
from tests.test_web.test_reader import own_home
from xinyiju import e_publish, r_edit, takeaway, workbench

CALM = "new Promise((done) => setTimeout(done, 900))"
TOPMOST = "document.querySelector('.bar').offsetHeight"


def on_the_desk(case: Any, name: str, ledger: str) -> tuple[workbench.Desk, Browser, dict[str, str]]:
    own_home(case.addCleanup)
    desk = workbench.Desk(workbench.Shelf(case.tmp))
    desk.ledgers[name] = case.tmp / ledger

    def start(book: str, action: str, argv: list[str], plan: Any = None) -> dict[str, str]:
        desk.jobs.setdefault(book, []).append(InProcess([action, *argv]))
        return {"book": book}

    desk._start = start
    return desk, Browser(case.addCleanup, desk), {"book": name, "id": case.store.get_book_meta()["book_id"]}


def text_of(sid: str) -> str:
    return SEG.format(sid) + ".querySelector('.text')"


def rewrite(page: Page, sid: str, old: str, new: str) -> None:
    """点那一段、改字、看差异；停在“就这样改”前面。"""
    page.run(f"{text_of(sid)}.scrollIntoView({{block: 'center'}}); {text_of(sid)}.click(); document.querySelector('#tab-edit').click()")
    page.wait(f"document.querySelector('#side textarea')?.value.includes('{old}')")
    page.run("(() => { const a = document.querySelector('#side textarea'); a.value = a.value.replace('%s', '%s'); "
             "a.dispatchEvent(new Event('input')); document.querySelector('#preview').click(); })()" % (old, new))
    page.wait("document.querySelector('#commit')")


@unittest.skipIf(EDGE is None, "这台机器没有 Edge，阅读页没有在浏览器里验")
class TestTextFirst(TextCase):
    def test_reading_goes_on_when_the_extras_arrive(self) -> None:
        self.open_noted()
        e_publish.settle_text(self.store)
        self.web(copy_pages=False)
        desk, browser, base = on_the_desk(self, Path(self.store.book_dir).name, "没有这份.账")
        page = browser.read(**base)
        page.size(1000, 420)
        page.wait("document.querySelector('.owed li')")
        owed = page.run("document.querySelector('.owed').textContent")
        for words in ("先读的一版", "AI 注还没开始", "导读还没写", "补齐以后会在顶上告诉你"):
            self.assertIn(words, owed)
        self.assertEqual(page.run("document.querySelectorAll('.ai-note, .guide, .ways, .scope').length"), 0)
        self.assertIn("本书由 AI 翻译，建议联网查证", page.run("document.querySelector('.notice').textContent"))
        # 整页原图没有另抄，照样翻得开
        self.assertEqual(list(Path(self.store.book_dir).glob("web/v0001/pages/*")), [])
        page.run("document.querySelector('.lost-page a').click()")
        page.wait("document.querySelector('#viewer img').naturalWidth > 0")
        page.key("Escape", 27)

        sid = self.sid("On the night of the fourth of March")
        page.run(f"window.scrollTo(0, 0); {SEG.format(sid)}.scrollIntoView()")
        page.run(CALM)
        where = page.run(f"{text_of(sid)}.getBoundingClientRect().top - {TOPMOST}")
        self.assertTrue(self.annotate())  # 注和导读在别处办齐了
        page.run("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait("document.querySelector('#update')")
        self.assertIn("附项办齐了", page.run("document.querySelector('#banner').textContent"))
        page.run("document.querySelector('#update').click()")
        page.wait("location.search.includes('v=v0002') && !document.querySelector('.owed') && document.querySelector('.ai-note')", 30)
        page.run(CALM)
        self.assertAlmostEqual(page.run(f"{text_of(sid)}.getBoundingClientRect().top - {TOPMOST}"), where, delta=3)
        self.assertIn("本书由 AI 翻译并加注", page.run("document.querySelector('.notice').textContent"))
        self.assertIn("AI 写的", page.run("document.querySelector('.guide summary').textContent"))
        # 回头看先读的那一版，说得清有完整的，点一下换回来
        page = browser.read(**base, v="v0001")
        page.wait("document.querySelector('#see-latest')?.textContent.includes('换到完整版')")
        page.run("document.querySelector('#see-latest').click()")
        page.wait("location.search.includes('v=v0002')")
        self.assertEqual(page.troubles, [])

    def test_a_draft_while_something_is_still_out(self) -> None:
        """有发出去没回音的，眼下改不了：说清为什么，字存成草稿；书、账、办理依据一样不动。"""
        self.open_noted()
        e_publish.settle_text(self.store)
        self.unanswered("note_plan", "no_response")
        self.assertFalse(self.annotate())
        self.web(copy_pages=False)
        desk, browser, base = on_the_desk(self, Path(self.store.book_dir).name, "没有这份.账")
        sid, before = self.sid("On the night of the fourth of March"), self.ledger()
        page = browser.read(**base)
        page.run(f"{text_of(sid)}.click(); document.querySelector('#tab-edit').click()")
        page.wait("document.querySelector('#side textarea')")
        self.assertIn("先存成草稿", page.run("document.querySelector('#side .box.risk').textContent"))
        self.assertFalse(page.run("Boolean(document.querySelector('#preview'))"))
        page.run("""(() => { const a = document.querySelector('#side textarea'); a.value += '草稿里的字'; a.dispatchEvent(new Event('input'));
            [...document.querySelectorAll('#side button')].find((b) => b.textContent === '先存成草稿').click(); })()""")
        page.wait("document.querySelector('#edit-said')?.textContent.includes('存成草稿了')")
        page = browser.read(**base)  # 关掉再开也在
        page.run(f"{text_of(sid)}.click(); document.querySelector('#tab-edit').click()")
        page.wait("document.querySelector('#side textarea')?.value.endsWith('草稿里的字')")
        page.run("[...document.querySelectorAll('#side button')].find((b) => b.textContent === '丢掉草稿').click()")
        page.wait("document.querySelector('#edit-said')?.textContent.includes('丢掉了') && !document.querySelector('#side textarea').value.includes('草稿里的字')")
        self.assertEqual(self.ledger(), before)
        self.assertEqual(page.troubles, [])


@unittest.skipIf(EDGE is None, "这台机器没有 Edge，阅读页没有在浏览器里验")
class TestWhileReading(ReviseBook):
    def setUp(self) -> None:
        super().setUp()
        self.store = self.opened()
        self.desk, self.browser, self.base = on_the_desk(self, "revise", "revise.账")

    def test_save_up_update_and_take_it_back(self) -> None:
        one, two = self.sid("On the night of the fourth of March"), self.sid("He kept it for thirty years")
        first, second = self.words(one), self.words(two)
        page = self.browser.read(**self.base)
        page.size(1366, 700)
        rewrite(page, one, "燕子号", "燕号")
        page.run("document.querySelector('#side .tick input').click(); document.querySelector('#commit').click()")
        page.wait("document.querySelector('#update')?.textContent === '更新阅读版（1 处）'")
        rewrite(page, two, "三十年", "整整三十年")
        self.assertTrue(page.run("document.querySelector('#side .tick input').checked"))  # 攒批记得住
        page.run("document.querySelector('#commit').click()")
        page.wait("document.querySelector('#update')?.textContent === '更新阅读版（2 处）'")
        self.assertIn("v=v0001", page.run("location.search"))
        page.run("document.querySelector('#update').click()")
        page.wait("location.search.includes('v=v0002')", 30)
        page.wait(f"{text_of(one)}.textContent.includes('燕号') && {text_of(two)}.textContent.includes('整整三十年')")
        # 两处都撤回来：书和头一版一样了，认回原号，不多出一版；中间那一版还在
        for sid, old, number in ((two, second, 2), (one, first, 1)):
            page.wait("document.querySelector('#undo')")
            page.run("document.querySelector('#undo').click()")
            page.wait(f"document.querySelector('#edit-said')?.textContent.includes('撤销了第 {number} 个动作')")
            self.assertEqual(self.words(sid), old)
        page.wait("document.querySelector('#update, #see-latest')")
        page.run("document.querySelector('#update, #see-latest').click()")
        page.wait("location.search.includes('v=v0001')", 30)
        self.assertEqual(sorted(p.name for p in (Path(self.store.book_dir) / "web").iterdir() if p.is_dir()), ["v0001", "v0002"])
        self.assertEqual(self.sent_since(), [])
        self.assertEqual(page.troubles, [])

    def test_the_ways_to_the_guide_and_the_notes_and_back(self) -> None:
        """卷首和目录里都找得到导读、AI 注；从读到一半的地方去看，回得来，键盘焦点跟着；书名不在目录里，章照数。"""
        page = self.browser.read(**self.base)
        page.size(1000, 420)
        page.wait("document.querySelector('#to-guide') && document.querySelector('#to-ai-notes')")
        self.assertEqual(page.run("[...document.querySelectorAll('.start button')].map((b) => b.textContent)"),
                         ["直接读正文", "导读（AI 写的）", "AI 注（3 条）", "关于这个中文版"])
        self.assertEqual(page.run("document.querySelector('.front .origin').textContent"), "原书名：THE HARBOUR BOOK")
        self.assertEqual(page.run("[...document.querySelectorAll('#toc-list .go-to')].map((b) => b.textContent)")[:3], ["第一章　守灯人", "第二章　沉船", "导读（AI 写的，可以跳过）"])
        page.run("document.querySelector('#to-guide').focus()")
        page.enter()
        page.wait("document.querySelector('.guide.flash details')?.open && document.activeElement.matches('.guide')")
        sid = self.sid("On the night of the fourth of March")
        page.run(f"{SEG.format(sid)}.scrollIntoView()")
        page.run(CALM)
        where = page.run(f"{text_of(sid)}.getBoundingClientRect().top - {TOPMOST}")
        page.run("document.querySelector('[data-open=toc]').click()")
        page.run("document.querySelector('#toc-list [data-part=\".ai-notes\"]').focus()")
        page.enter()
        page.wait("document.querySelector('.ai-notes.flash') && !document.querySelector('#return').hidden")
        page.run("document.querySelector('#return').focus()")
        page.enter()
        page.wait(f"document.activeElement.dataset.seg === '{sid}'")
        self.assertAlmostEqual(page.run(f"{text_of(sid)}.getBoundingClientRect().top - {TOPMOST}"), where, delta=3)
        # 从正文里的注号看注，关掉焦点还在注号上；从书末的注跳回正文
        page.run("document.querySelector('#text a.ref.ai').focus()")
        page.enter()
        page.wait("!document.querySelector('#note').hidden")
        page.key("Escape", 27)
        self.assertTrue(page.run("document.activeElement.matches('a.ref.ai')"))
        page.run("document.querySelector('.ai-note .back-link').click()")
        page.wait("document.activeElement.matches('.ref.ai') || document.activeElement.matches('.seg')")
        self.assertEqual((page.run("document.querySelector('#older').hidden"), page.troubles), (True, []))

    def test_an_older_layout_is_not_pushed_but_can_be_made_over(self) -> None:
        """程序换了排版：打开旧版不催；在目录里点一下，照现在的另出一版，还停在原处，旧的一版留着。"""
        with mock.patch.multiple(e_publish, WEB_FORMAT=7, _OLDER_FORMATS=(5, 6)):
            page = self.browser.read(**self.base)
            page.size(1000, 420)
            page.run(CALM)
            self.assertTrue(page.run("document.querySelector('#banner').hidden"))
            page.run("document.querySelector('[data-open=toc]').click()")
            page.wait("!document.querySelector('#older').hidden")
            page.run("document.querySelector('#restyle').click()")
            page.wait("location.search.includes('v=v0002')", 30)
            page.run(CALM)
            self.assertTrue(page.run("document.querySelector('#older').hidden"))
        self.assertEqual((page.troubles, self.sent_since()), ([], []))
        self.assertEqual(sorted(p.name for p in (Path(self.store.book_dir) / "web").iterdir() if p.is_dir()), ["v0001", "v0002"])

    def test_deleting_a_note_number_asks_first(self) -> None:
        sid = next(s["segment_id"] for s in self.now.snapshot["segments"] if "[[注:" in s["text"] and s["role"] == "正文")
        old = self.words(sid)
        page = self.browser.read(**self.base)
        page.run(f"{text_of(sid)}.click(); document.querySelector('#tab-edit').click()")
        page.wait("document.querySelector('#side textarea')")
        page.run("""(() => { const a = document.querySelector('#side textarea'); a.value = a.value.replace(/〔注[^〕]*〕/, '');
            a.dispatchEvent(new Event('input')); document.querySelector('#preview').click(); })()""")
        page.wait("document.querySelector('#commit') && document.querySelector('.result .box.risk')")
        self.assertIn("注", page.run("document.querySelector('.result .box.risk').textContent"))
        page.run("[...document.querySelectorAll('.result button')].find((b) => b.textContent === '取消').click()")
        page.wait("!document.querySelector('#commit')")
        self.assertEqual(self.words(sid), old)
        self.assertEqual(page.troubles, [])

    def test_a_figure_and_taking_the_book_away(self) -> None:
        page = self.browser.read(**self.base)
        figure = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["role"] == "图")
        page.run(f"{SEG.format(figure)}.querySelector('img').click()")
        page.wait("document.querySelector('#side .mark') && document.querySelector('#tab-edit').textContent === '改这张图'")
        self.assertIn("框出来的", page.run("document.querySelector('#side .leaf-note').textContent"))  # 图有坐标，照框标
        page.run("document.querySelector('#tab-edit').click()")
        page.wait("document.querySelector('#figure-mode button')")
        page.run("document.querySelector('#figure-mode button').click()")
        page.wait("document.querySelector('#ask').open || location.search.includes('v=v0002')", 30)
        if page.run("document.querySelector('#ask').open"):
            page.run("document.querySelector('#ask-yes').click()")
        page.wait("location.search.includes('v=v0002')", 30)
        page.wait(f"{SEG.format(figure)}.querySelector('img').src.includes('pages%2Fpage')")

        out = make_temp_dir("取走_")
        self.addCleanup(rmtree_safe, out)
        page.run("document.querySelector('[data-open=take]').click()")
        page.wait("document.querySelector('#take-it')")
        sheet = page.run("document.querySelector('#take-body').textContent")
        for words in ("一个网页（建议）", "完整压缩包", "现成整夹", "整张原页", "不能当作匿名的"):
            self.assertIn(words, sheet)
        with mock.patch.object(takeaway, "pick", lambda *a, **k: out):  # 选文件夹的窗口不真开
            page.run("document.querySelector('#take-it').click()")
            page.wait("document.querySelector('.taken')", 30)
        made = list(out.iterdir())
        self.assertEqual([p.suffix for p in made], [".html"])
        self.assertIn(made[0].name, page.run("document.querySelector('.taken').textContent"))
        self.assertEqual(self.sent_since(), [])
        self.assertEqual(page.troubles, [])

    def test_when_the_place_is_gone_the_reader_chooses(self) -> None:
        """读到的那一段在新版里删掉了：不跳、不改记着的位置，列出前后最近的几处和旧版那一处。"""
        sid = self.sid("On the night of the fourth of March")
        page = self.browser.read(**self.base)
        page.size(1000, 420)
        page.run(f"{SEG.format(sid)}.scrollIntoView()")
        page.run(CALM)
        kept = lambda: self.desk.ask({"what": "reading_state", "book": "revise", "book_id": self.base["id"]})["position"]  # noqa: E731
        end = time.monotonic() + 15
        while (spot := kept()) is None and time.monotonic() < end:  # 停稳以后才存，机器慢时会晚一些
            time.sleep(0.1)
        self.assertEqual(spot and spot["segment"], sid)
        page.call("Page.navigate", url="about:blank")
        item = [{"do": "删", "id": sid, "seen": self.seen(sid)}]
        try:
            r_edit.edit(self.store, item)
        except r_edit.NeedsYes as asked:
            r_edit.edit(self.store, item, confirm=asked.token)
        self.assertEqual(self.make().web_version, "v0002")
        page = self.browser.read(**self.base, v="v0002")
        page.wait("document.querySelector('#banner').textContent.includes('没有替你跳')")
        self.assertEqual(page.run("scrollY"), 0)
        self.assertEqual(kept(), spot)
        words = page.run("[...document.querySelectorAll('#banner button')].map((b) => b.textContent)")
        self.assertTrue(any("它前面最近的一段" in w for w in words) and any("它后面最近的一段" in w for w in words), words)
        page.run("[...document.querySelectorAll('#banner button')].find((b) => b.textContent.includes('v0001')).click()")
        page.wait(f"location.search.includes('v=v0001') && {SEG.format(sid)}")
        page.run(CALM)
        self.assertLess(abs(page.run(f"{SEG.format(sid)}.getBoundingClientRect().top - {TOPMOST}")), 60)
        self.assertEqual(page.troubles, [])


if __name__ == "__main__":
    unittest.main()
