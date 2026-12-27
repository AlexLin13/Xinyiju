"""真浏览器里的书架和搜索：头一次说清放在哪里、切换以前先存草稿、换走以后手上的事还摆着、盘拔了不装成空架；
筛书只在书房，书卡照真能办的给去处，搜索先发后到的不混、离开再回来还在。

书架那一条是真后台、真书夹，不办书、不发请求，选文件夹的窗口用替身，约 8 秒。别的用替身后台喂，每条几秒。
"""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_integration.test_reader_browser import EDGE, Browser
from tests.test_integration.test_workbench_browser import SEEN, PageCase
from tests.w_desk import WEB, StandIn, book
from xinyiju import workbench
from xinyiju.storage import BookStore


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestShelfOnTheScreen(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("shelf_page_")
        self.addCleanup(rmtree_safe, self.root)
        self.usual, self.other = self.root / "用户" / "新译局书架", self.root / "移动盘" / "很深的一层" / "第二个 书架"
        self.other.mkdir(parents=True)
        for patcher in (mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")}), mock.patch.object(Path, "home", return_value=self.root / "用户"),
                        mock.patch.object(workbench, "pick", side_effect=lambda *a, **k: self.other)):
            self.picking = patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, shelf: Path, name: str) -> None:
        BookStore.create_book(shelf / name, book_id=f"book-{ord(name[0]):x}", title=name, selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=1).close()

    def press(self, words: str) -> None:
        found = SEEN.format(json.dumps(words, ensure_ascii=False))
        self.page.wait(found)
        self.page.run(f"{found}.click()")

    def reads(self, words: str, seconds: float = 15) -> None:
        self.page.wait(f"document.querySelector('main').innerText.includes({json.dumps(words, ensure_ascii=False)})", seconds)

    def shown(self) -> str:
        return self.page.run("document.querySelector('main').innerText")

    def home(self) -> None:
        """再点一次“书房”，不等那几秒一回的自己刷新。"""
        self.page.run("document.querySelector('nav [data-go=home]').click()")

    def looks(self, name: str) -> None:
        """留给看图的人：摆好的一屏。平常什么都不做。"""

    def test_from_the_first_time_to_losing_the_drive(self) -> None:
        page = self.page = Browser(self.addCleanup, workbench.open_desk()).page
        page.size(1100, 800)
        self.reads("第一次打开，还没有选过书架")
        self.assertIn(str(self.usual), self.shown())
        self.assertIn("书架“新译局书架”", self.shown())
        self.assertFalse(self.usual.exists())
        self.assertFalse(page.run("document.querySelector('.seek').checkVisibility()"))  # 还没有书可筛
        self.looks("头一次")
        self.press("就用这里")
        page.wait("!document.querySelector('[data-k=shelf-keep]')")
        self.assertTrue(self.usual.is_dir())
        self.put(self.usual, "灯塔")
        self.home()
        self.reads("灯塔")
        self.assertTrue(page.run("document.querySelector('.seek').checkVisibility()"))

        # 草稿没存成：不走，连选文件夹的窗口都不开
        page.run("import('/workbench_base.js').then((m) => { m.hooks.beforeLeave = async () => { window.asked = (window.asked || 0) + 1; return window.saved === true; }; })")
        page.run("document.querySelector('details[data-k=switch] summary').click()")
        self.looks("展开完整位置")
        self.press("选另一个文件夹……")
        page.wait("window.asked === 1 && !document.querySelector('[data-k=switch-pick][aria-busy]')")
        self.picking.assert_not_called()
        self.assertIn("书架“新译局书架”", self.shown())

        # 存好了再走：手上有事没了的那本，写明在哪个书架、停在哪里、怎么回去
        page.run("window.saved = true")
        with mock.patch.object(workbench.book_app, "_unsettled", return_value={"uncertain": 1}):
            self.press("选另一个文件夹……")
            self.reads("书架“第二个 书架”")
        self.reads("1 件未收到有效响应，结果不明")
        for words in (str(self.usual), "《灯塔》", "在这个书架里不会续办，也不会补发", "换到“新译局书架”"):
            self.assertIn(words, self.shown())
        self.looks("换走以后")
        for width in (320, 760):
            page.size(width, 720)
            self.assertEqual(page.run("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
        page.size(1100, 800)

        # 开着的时候盘没了：说清楚，不装成空架；插回来自己接上
        self.put(self.other, "盐道")
        self.home()
        self.reads("盐道")
        for _ in range(100):  # 页面每秒看一眼书，正开着的那一下改不了名，等它放手
            try:
                away = self.other.rename(self.root / "拔掉了")
                break
            except PermissionError:
                time.sleep(0.1)
        self.reads("书架“第二个 书架”现在打不开", 20)  # 没人点，自己也看得出来
        self.assertNotIn("书架上还没有书", self.shown())
        self.looks("打不开")
        self.press("再找一次")
        page.wait("document.querySelector('[data-key=lost] .wrong')?.innerText.includes('文件夹不见了')")  # 写在钮下面，不是一会儿就没的提示条
        self.assertTrue(page.run("document.querySelector('.toast').hidden || !document.querySelector('.toast').innerText.includes('文件夹不见了')"))
        self.assertFalse(self.other.exists())
        away.rename(self.other)
        self.press("再找一次")
        self.reads("盐道")

        page.run("document.querySelector('.inset [data-k=switch-0]').click()")
        self.reads("书架“新译局书架”\u3000")
        self.assertNotIn("结果不明", self.shown())
        self.assertEqual([x for x in page.troubles if "404" not in x], [])  # 盘拔掉那一刻正在取的小封面，取不到是对的


def hit(words: str) -> dict[str, Any]:
    return {"kind": "译文", "side": "译文", "segment_id": "U0003", "version_id": 1, "object": {"kind": "translation", "id": "U0003", "part": ""}, "before": "灯下的", "hit": words, "after": "。",
            "at": [3, 3 + len(words)], "raw": [3, 3 + len(words)], "pages": [2], "printed_on": [], "place": "原书第 2 页", "web_version": None, "anchor": None}


class Searching(StandIn):
    """替身后台再加搜索、继续清单和书卡的 web_state。held 里的词先卡住不回，bad 里的说读不出来。"""

    def __init__(self, *args: Any, **more: Any) -> None:
        super().__init__(*args, **more)
        self.looked: list[tuple[str, str]] = []
        self.held: dict[str, threading.Event] = {}
        self.bad: set[str] = set()
        self.states: dict[str, str] = {}

    def rows(self) -> list[dict[str, Any]]:
        out = super().rows()
        for r in out:
            if r["book"] and r["name"] in self.states:
                r["book"] = {**r["book"], "web_state": self.states[r["name"]]}
        return out

    def ask(self, ask: dict[str, Any]) -> dict[str, Any]:
        what = ask["what"]
        if what == "go_on_list":
            line = {"order": "o-1", "process": "note_write", "label": "写注", "units": ["第 3 组"], "model": "jia/see-1", "hold": 9_000, "money": None, "currency": None}
            return {"unit": "Token", "per": 1, "working": False, "ordinary": [line], "reissue": [], "counts": {"ordinary": 1, "reissue": 0}, "waiting": [], "hold": 9_000, "left": 1, "cap": 1, "may_run_short": False, "money": {}, "money_unknown": 1,
                    "old_reserved": 0, "later": 0, "later_new": None, "blocked": "", "token": "0123456789ab", "words": ""}
        if what not in ("search", "find_everywhere"):
            return super().ask(ask)
        words = ask["words"].strip()
        self.looked.append((what, words))
        if words in self.held:
            self.held[words].wait(20)
        if words in self.bad:
            raise workbench.Refused("模拟：这本书读不出来。")
        one = {"total": 1, "counts": {"译文": 1}, "hits": [hit(words)], "next": None, "notes": []}
        if what == "search":
            return {"words": words, "version": ask["version"], "kinds": ["译文"], "settled": True, **one}
        return {"words": words, "books": [{"name": n, "book_id": f"book-{n}", "title": n, "place": "", "same_book": [], **one} for n in ("海湾里的灯", "雾港志")], "cases": [], "not_searched": []}


class DeskCase(PageCase):
    kind = Searching

    def put(self, css: str, words: str) -> None:
        self.page.run(f"(() => {{ const x = document.querySelector({json.dumps(css)}); x.focus(); x.select(); }})()")
        self.page.call("Input.insertText", text=words)

    def view(self) -> str:
        return self.page.run("document.body.dataset.view")

    def card(self, name: str) -> tuple[str, list[str]]:
        """书卡上那一句，和它给的几个钮。"""
        found = f"document.querySelector('[data-k=\"open-{name}\"]')?.closest('li')"
        self.page.wait(found)
        return tuple(self.page.run(f"(() => {{ const li = {found}; return [li.querySelector('.now-is').firstChild.textContent, Array.from(li.querySelectorAll('.now-is button, .do'), (x) => x.textContent)]; }})()"))

    def redraw(self) -> None:
        """不等那几秒一回的自己刷新。"""
        self.page.run("import('/workbench_base.js').then((m) => m.hooks.loadShelf().then(() => m.hooks.drawHome()))")


class TestTheFilterStaysHome(DeskCase):
    def test_typing_elsewhere_goes_nowhere(self) -> None:
        """在书房筛着书，到别的页：格子看不见、打不进字；就算有字进去也不把人带回书房。回来筛词还在。"""
        page = self.page
        page.wait("document.querySelector('.books')")
        self.put(".seek", "苔原")
        page.wait("document.querySelectorAll('.books > li').length === 1")
        for where, view in (("#/library", "library"), ("#/connect", "connect"), ("#/new", "new"), ("#/about", "about")):
            with self.subTest(where):
                self.open(where, f"document.body.dataset.view === '{view}'")
                self.assertFalse(page.run("document.querySelector('.seek').checkVisibility()"))
                page.run("document.querySelector('.seek').focus()")
                page.call("Input.insertText", text="岛")
                self.assertEqual(page.run("document.querySelector('.seek').value"), "苔原")
                page.run("document.querySelector('.seek').dispatchEvent(new InputEvent('input', { inputType: 'insertFromPaste', bubbles: true }))")
                self.assertEqual(self.view(), view)
        self.open("#/", "document.querySelector('.books')")
        self.assertEqual(page.run("[document.querySelector('.seek').value, document.querySelectorAll('.books > li').length]"), ["苔原", 1])
        self.assertEqual(page.troubles, [x for x in page.troubles if "404" in x])


class TestTheCardGoesWhereItSays(DeskCase):
    def more_books(self) -> None:
        ready = {"ready": True, "version": None, "scope": "正文", "entry_exists": False, "confirm": None}
        gone = {"state": "目录丢了", "same": True, "healthy": False, "version": "v0002", "changes": [], "half": None, "can": ["修复阅读版"], "others": ["v0001"], "words": "v0002 整个文件夹不见了，没有动它。"}
        half = {"production": "p3", "version": "v0003", "same": True, "broken": "", "can": ["继续制作"], "words": ""}
        self.desk.books.update({b["name"]: b for b in (
            book("丢了的", stage="办完了", state="办完了", web={**WEB, "entry": None}, settled=True, readable={**ready, "scope": "完整"}, publish=gone),
            book("缺项的", stage="作注和导读", state="等着你看缺项", readable={**ready, "confirm": "0123456789ab"}, missing=["没办成的：", "  没抄出来：原书第 5 页"], can={"go_on": True}),
            book("没做过", stage="作注和导读", working=True, readable=ready),
            book("接得上的", stage="办完了", state="办完了", web={**WEB, "half": "v0003", "unfinished": True}, settled=True, can={"go_on": True},
                 publish={"state": "半份", "same": True, "healthy": False, "version": "v0002", "changes": [], "half": half, "can": ["继续制作"], "words": "停在半路，依据没有变。"}))})
        self.desk.states.update({"丢了的": "lost", "缺项的": "gaps", "没做过": "make"})

    def test_what_cannot_be_read_is_not_called_readable(self) -> None:
        """文件丢了、缺项没看过：不说可读、不给读，去处是修复和看缺项，点进去就在眼前，没有替读者办任何事。要先做的写明先生成。"""
        page = self.page
        self.more_books()
        self.redraw()
        for name, fix in (("丢了的", "去修复"), ("缺项的", "查看缺项")):
            words, buttons = self.card(name)
            self.assertNotRegex(words, "可读|可以读")
            self.assertEqual(buttons, [fix])
        self.assertEqual(self.card("没做过")[1], ["查看进度", "生成并打开阅读版"])
        self.assertIn(self.card("海湾里的灯")[1], (["接着读"], ["阅读正文"]))
        page.run("import('/workbench_base.js').then((m) => { m.memory.tabs['book-丢了的'] = '找一找'; })")  # 上回停在别的页签，也要带到看得见修复的那一页
        page.run("document.querySelector('[data-k=\"open-丢了的\"]').click()")
        page.wait("document.querySelector('[data-key=product] [data-k=\"make-修复阅读版\"]')")
        self.assertIn("阅读旧版（第 1 版）", self.shown())
        self.open("#/", "document.querySelector('[data-k=\"open-缺项的\"]')")
        page.run("document.querySelector('[data-k=\"open-缺项的\"]').click()")
        page.wait("document.querySelector('[data-key=ask]')?.innerText.includes('原书第 5 页')")
        self.assertEqual(self.desk.asked, [])
        self.press("已看过缺项，生成并打开阅读版")
        self.assertEqual(self.sent("new_web"), [{"action": "new_web", "book": "缺项的", "book_id": "book-缺项的", "confirm": "0123456789ab", "scope": "正文"}])
        self.assertEqual(self.sent("go_on"), [])

    def test_the_same_looking_card_does_the_newest_thing(self) -> None:
        """书卡看着一样，后台换了要读的那一版：留着的旧钮点下去，去的是新的那一版。取不到封面的也不再每回整块重画。"""
        page = self.page
        page.wait("document.querySelector('[data-k=\"open-海湾里的灯\"]') && Array.from(document.querySelectorAll('.cover img')).every((x) => x.complete && x.naturalWidth)")
        time.sleep(0.5)
        self.redraw()
        page.run("window.kept = document.querySelector('[data-k=\"open-海湾里的灯\"]')")
        was = self.desk.books["海湾里的灯"]
        self.desk.books["海湾里的灯"] = {**was, "web": {**was["web"], "current": "v00002"}}  # 照样写作第 2 版
        self.redraw()
        self.assertTrue(page.run("window.kept.isConnected"))
        page.run("window.kept.click()")
        page.wait("location.pathname === '/read' && location.search.includes('v=v00002')")

    def test_the_whole_row_opens_the_book(self) -> None:
        """整行点得开，留着没换的旧块也一样；菜单里的字不算。"""
        page = self.page
        page.wait("document.querySelector('[data-k=\"open-等报价\"]')")
        self.redraw()
        page.run("document.querySelector('[data-k=\"more-等报价\"] .full').click()")
        time.sleep(0.3)
        self.assertEqual(self.view(), "home")
        self.redraw()
        page.run("document.querySelector('[data-k=\"open-等报价\"]').closest('li').querySelector('.about').click()")
        page.wait("document.querySelector('.bookhead')?.dataset.book === '等报价'")

    def test_finishing_a_half_edition_never_sends_unasked(self) -> None:
        """依据没变的半份只在本机接着做；变过的要先列清单，取消就什么都没有办，确认了照清单的码办。"""
        page = self.page
        self.more_books()
        self.book("接得上的", "document.querySelector('[data-key=product]')")
        self.press("继续制作")
        self.assertEqual(self.sent("new_web"), [{"action": "new_web", "book": "接得上的", "book_id": "book-接得上的"}])
        self.book("半份的", "document.querySelector('.bookhead')?.dataset.book === '半份的' && document.querySelector('[data-k=\"make-继续制作\"]')")
        inside = "document.querySelector('[data-k=\"make-继续制作\"]')"
        page.run(f"{inside}.click()")
        page.wait("document.querySelector('dialog.ask').open && document.querySelector('dialog.ask').innerText.includes('生成注释')")
        page.run("document.querySelector('dialog.ask .no').click()")
        time.sleep(0.6)
        self.assertEqual(self.sent("go_on"), [])
        page.run(f"{inside}.click()")
        page.wait("document.querySelector('dialog.ask').open")
        time.sleep(0.5)
        page.run("document.querySelector('dialog.ask .yes').click()")
        self.assertEqual(self.sent("go_on"), [{"action": "go_on", "book": "半份的", "book_id": "book-半份的", "list": "0123456789ab"}])


class TestSearching(DeskCase):
    BOX, OUT = "[data-k=everywhere]", "document.querySelector('[data-key=everywhere] [aria-live]').innerText"

    def seek(self, words: str) -> None:
        self.put(self.BOX, words)
        self.page.enter()

    def asks(self, words: str, what: str = "find_everywhere") -> int:
        return self.desk.looked.count((what, words))

    def arrive(self, words: str, times: int = 1) -> None:
        """这个词已经问到后台了。"""
        end = time.monotonic() + 10
        while self.asks(words) + self.asks(words, "search") < times:
            self.assertLess(time.monotonic(), end, words)
            time.sleep(0.02)

    def test_a_late_answer_is_dropped(self) -> None:
        """跨书：慢的旧词晚到，不盖新词；清空以后不冒出来；没等到就换屏的，回来重新搜。"""
        page, held = self.page, self.desk.held
        held.update({w: threading.Event() for w in ("旧词", "清掉的", "走开的")})
        self.addCleanup(lambda: [x.set() for x in held.values()])
        self.open("#/library", f"document.querySelector('{self.BOX}')")
        self.seek("旧词")
        self.arrive("旧词")
        self.seek("新词")
        page.wait(f"{self.OUT}.includes('“新词”')")
        held["旧词"].set()
        time.sleep(0.6)
        self.assertIn("“新词”", page.run(self.OUT))
        self.assertNotIn("旧词", page.run(self.OUT))
        self.seek("清掉的")
        self.arrive("清掉的")
        self.put(self.BOX, "")
        page.run(f"(() => {{ const x = document.querySelector('{self.BOX}'); x.value = ''; x.dispatchEvent(new InputEvent('input', {{ bubbles: true }})); }})()")
        held["清掉的"].set()
        time.sleep(0.6)
        self.assertEqual(page.run(self.OUT), "")
        self.seek("走开的")
        self.arrive("走开的")
        self.open("#/", "document.querySelector('.books')")
        held["走开的"].set()
        self.open("#/library", f"document.querySelector('{self.BOX}')")
        page.wait(f"{self.OUT}.includes('“走开的”')")
        self.assertEqual(self.asks("走开的"), 2)

    def test_coming_back_finds_the_words_and_the_results(self) -> None:
        """从结果进单书再返回：词、结果和焦点都在，没有重搜，也没有把词写进会话数据。"""
        page = self.page
        self.open("#/library", f"document.querySelector('{self.BOX}')")
        self.seek("潮水")
        page.wait("document.querySelectorAll('[data-key=everywhere] .hits > li').length === 2")
        page.run("document.querySelector('[data-k=\"into-雾港志\"]')?.click()")
        time.sleep(0.4)
        self.assertEqual(self.view(), "library")  # 书架上没有叫这个名字的书：说明白，不带到别的书里去
        self.assertIn("请重新搜索", page.run(self.OUT))
        page.run("document.querySelector('[data-k=\"into-海湾里的灯\"]').click()")
        page.wait("document.querySelector('[data-key=search] .hits mark')?.textContent === '潮水'")
        self.assertEqual(page.run("document.querySelector('[data-k=search-words]').value"), "潮水")
        self.assertNotIn("潮水", page.run("JSON.stringify([{ ...sessionStorage }, { ...localStorage }, location.href])"))
        page.run("history.back()")
        page.wait(f"document.body.dataset.view === 'library' && document.querySelector('{self.BOX}')")
        self.assertEqual(page.run(f"[document.querySelector('{self.BOX}').value, document.querySelectorAll('[data-key=everywhere] .hits > li').length]"), ["潮水", 2])
        page.wait("document.activeElement?.dataset?.k === 'into-海湾里的灯'")
        self.assertEqual(self.asks("潮水"), 1)

    def test_failing_empty_and_too_long_each_say_so_in_place(self) -> None:
        page = self.page
        self.open("#/library", f"document.querySelector('{self.BOX}')")
        wrong = "document.querySelector('[data-key=everywhere] .wrong')?.innerText || ''"
        page.run("document.querySelector('[data-k=everywhere-go]').click()")
        page.wait(f"({wrong}).includes('请输入关键词')")
        self.put(self.BOX, "客" * 201)
        page.wait(f"({wrong}).includes('最多 200 个字，现在是 201 个')")
        self.assertEqual(page.run(f"document.querySelector('{self.BOX}').value.length"), 201)  # 不替读者剪短
        page.enter()
        time.sleep(0.3)
        self.assertEqual(self.desk.looked, [])
        self.seek("  " + "\U00020000" * 200)
        page.wait(f"{self.OUT}.includes('2 本书里有')")
        self.assertEqual(page.run(wrong), "")
        self.desk.bad.add("坏的")
        self.seek("坏的")
        page.wait(f"{self.OUT}.includes('这本书读不出来')")
        self.desk.bad.clear()
        page.run("document.querySelector('[data-k=everywhere-again]').click()")
        page.wait(f"{self.OUT}.includes('“坏的”')")
        self.assertEqual(self.asks("坏的"), 2)
        self.assertEqual(page.run("Array.from(document.querySelectorAll('main h3'), (x) => x.textContent)"), ["跨书搜索", "翻译案例（0 个）"])

    def test_two_searches_in_one_book_never_mix(self) -> None:
        """单书：旧词慢、新词快，列出来的和说明写的都只有新词。出了新版，没提交的字和结果都还在。"""
        page, name = self.page, "海湾里的灯"
        self.desk.held["旧词"] = threading.Event()
        self.addCleanup(self.desk.held["旧词"].set)
        self.book(name)
        page.run("document.querySelector('[data-k=\"tabs-找一找\"]').click()")
        page.wait("document.querySelector('[data-k=search-words]')")
        for words in ("旧词", "新词"):
            self.put("[data-k=search-words]", words)
            page.enter()
            self.arrive(words)
        page.wait("document.querySelector('[data-key=search] .hits mark')")
        self.desk.held["旧词"].set()
        time.sleep(0.6)
        marks = "Array.from(document.querySelectorAll('[data-key=search] .hits mark'), (x) => x.textContent)"
        self.assertEqual(page.run(marks), ["新词"])
        self.assertIn("“新词”共 1 处", page.run("document.querySelector('[data-key=search] [aria-live]').innerText"))
        self.put("[data-k=search-words]", "还没提交")
        page.run("document.activeElement.blur()")
        was = self.desk.books[name]
        self.desk.books[name] = {**was, "web": {**was["web"], "versions": [*was["web"]["versions"], "v0003"], "current": "v0003"}, "pulse": {**was["pulse"], "seen": 9}}
        page.wait("document.querySelector('[data-k=search-version]').textContent.includes('第 3 版')")
        self.assertEqual(page.run(f"[document.querySelector('[data-k=search-words]').value, {marks}]"), ["还没提交", ["新词"]])


if __name__ == "__main__":
    unittest.main()
