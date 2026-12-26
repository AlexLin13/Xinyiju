"""真浏览器里的工作台。页面怎样反应用替身后台喂（tests/w_desk），办一本自己的书走真后台、真命令、本机离线服务。

只连回环，独立的浏览器用户目录，无头。各类预计 8 到 15 秒，真办那一条约 25 秒。
"""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock
from urllib.parse import quote

from tests.h_books import ANSWERS
from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_integration.test_api_book import ApiBookCase
from tests.test_integration.test_reader_browser import EDGE, Browser
from tests.w_desk import PLACE as SPOT, StandIn
from xinyiju import connections, native_windows, workbench

SEEN = "Array.from(document.querySelectorAll('button, summary')).find((x) => x.checkVisibility() && !x.disabled && x.textContent.startsWith({}))"


class Busy(StandIn):
    """一本正在办的书：每次看，用量都比上次多。"""

    def __init__(self, *args, **more) -> None:
        super().__init__(*args, **more)
        self.used = 0

    def look(self, name, book_id=None):
        self.used += 1000
        got = super().look(name, book_id)
        return {**got, "account": {**got["account"], "used": self.used}}


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class PageCase(unittest.TestCase):
    kind = StandIn

    def setUp(self) -> None:
        root = make_temp_dir("bench_page_")
        self.addCleanup(rmtree_safe, root)
        self.desk = self.kind(workbench.Shelf(root), pdf=next(b.pdf for b in ANSWERS.values() if b.name == "海港小书"))
        self.page = Browser(self.addCleanup, self.desk).page
        self.page.size(1366, 768)

    def open(self, where: str, ready: str) -> None:
        self.page.run(f"location.hash = {json.dumps(where)}")
        self.page.wait(ready)

    def book(self, name: str, ready: str = "document.querySelector('[data-key=now]')") -> None:
        self.open(f"#/book/{quote(name)}", ready)

    def press(self, words: str, seconds: float = 15) -> None:
        found = SEEN.format(json.dumps(words, ensure_ascii=False))
        self.page.wait(found, seconds)
        self.page.run(f"{found}.click()")

    def shown(self) -> str:
        return self.page.run("document.querySelector('main').innerText")

    def sent(self, action: str) -> list[dict]:
        """页面交来的这一种决定；刚点下去的给它一会儿到。"""
        end = time.monotonic() + 1
        while not (got := [x for x in self.desk.asked if x["action"] == action]) and time.monotonic() < end:
            time.sleep(0.05)
        return got


class TestStopNeverSlipsAway(PageCase):
    kind = Busy

    def test_a_slow_press_still_lands(self) -> None:
        """书正办着、数字每秒在变，“暂停发送”按得中，停了以后说另有几件在外。"""
        page = self.page
        self.book("岛屿志")
        where = ("(() => { const e = document.querySelector('[data-k=stop]'); if (!e) return null; e.scrollIntoView({block: 'center'});"
                 " const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        page.wait(where)
        x, y = page.run(where)
        before = self.desk.used
        time.sleep(2.5)
        self.assertGreater(self.desk.used, before)  # 数字一直在换
        self.assertEqual(page.run(where), [x, y], "钮随数字挪了地方")
        page.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
        time.sleep(2.2)  # 按得很慢，中间该换过两回
        page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)
        page.wait("document.querySelector('.headline').innerText.includes('已停发，另有 2 件在外')")
        self.assertEqual(len(self.sent("stop")), 1)
        self.assertEqual(page.troubles, [])


class TestPayingAgainIsAskedOneByOne(PageCase):
    def test_nothing_is_chosen_and_going_on_is_not_a_yes(self) -> None:
        """两笔没有回音：默认一个也没选；“继续办理”只是继续；同意的只是选中的那一件，还要再问一遍。没等满的不给选。"""
        page = self.page
        self.book("港口名录", "document.querySelector('[data-key=unknown]')")
        self.assertEqual(page.run("document.querySelectorAll('[data-key=unknown] input:checked').length"), 0)
        self.assertEqual(page.run("document.querySelectorAll('[data-key=unknown] fieldset').length"), 1)
        self.assertTrue(page.run("document.querySelector('[data-k=\"u-at-77-ok\"]').disabled"))
        self.press("继续办理")
        self.assertEqual(self.sent("go_on"), [{"action": "go_on", "book": "港口名录", "book_id": "book-港口名录"}])
        page.run("document.querySelector('[data-k=\"u-at-77-check\"]').click()")
        self.assertTrue(page.run("document.querySelector('[data-k=\"u-at-77-ok\"]').disabled"))  # 查一查不等于同意
        self.assertIn("at-77", self.shown())
        page.run("document.querySelector('[data-k=\"u-at-77-again\"]').click()")
        self.press("就照选的办")
        self.assertIn("两份可能都要付", page.run("document.querySelector('dialog.ask').innerText"))
        self.assertEqual(page.run("document.activeElement.textContent"), "先不")  # 回车落在“先不”上
        page.enter()
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual(self.sent("reissue"), [])
        self.press("就照选的办")
        page.run("document.querySelector('dialog.ask .yes').click()")
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual([(x["attempt"], x["token"]) for x in self.sent("reissue")], [("at-77", "0123456789ab")])
        self.assertEqual(page.troubles, [])

    def test_going_on_with_the_extras_says_what_more_it_takes(self) -> None:
        """停下以后接着办附项，点以前就看得见办哪几样、大约还要多少；没停的不说。"""
        words = "继续办理会接着办AI 注、导读，预计还要用"
        self.book("补注中")
        self.assertNotIn(words, self.shown())
        now = self.desk.books["补注中"]
        with mock.patch.dict(self.desk.books["补注中"], halted=True, working=False, state="停着，原因：你敲过停止", waiting={}, can={**now["can"], "stop": False, "go_on": True},
                             account={**now["account"], "expect_unsent": 23_000}):
            self.page.wait("document.querySelector('[data-k=go-on]')")
            self.assertIn(f"{words} 23,000 Token，在你已经准的上限里扣", self.shown())
        self.assertEqual(self.desk.asked, [])

    def test_the_text_opens_as_soon_as_it_is_made_even_while_the_extras_go_on(self) -> None:
        """附项还在办、还在等回音，点了“读正文”，阅读版一做好就跳过去，不等办书的那条命令收场。"""
        going = {"action": "继续", "running": True, "code": None, "said": ""}
        draft = {**self.desk.books["补注中"], "can": {**self.desk.books["补注中"]["can"], "read": False}, "jobs": [going]}
        with mock.patch.dict(self.desk.books, {"补注中": draft}):
            self.book("补注中")
            self.press("读正文")
            self.assertEqual([x["scope"] for x in self.sent("new_web")], ["正文"])
            self.assertFalse(self.page.run("location.pathname.startsWith('/read')"))
            self.desk.books["补注中"] = {**draft, "jobs": [going, {**going, "action": "网页"}]}
            time.sleep(1.5)
            self.assertFalse(self.page.run("location.pathname.startsWith('/read')"))
            self.desk.books["补注中"] = {**draft, "can": {**draft["can"], "read": True}, "jobs": [going, {**going, "action": "网页", "running": False, "code": 0}]}
            self.page.wait("location.pathname.startsWith('/read')")

    def test_the_redo_sheet_stays_while_the_page_redraws(self) -> None:
        """补办附项的单子看着看着不会自己没了：页面重画，单子和它的码还在；点了头才交上去。"""
        row = {"what": "AI 注", "state": "失败", "done": 0, "total": 1, "words": "AI 注没有办成", "can_redo": True}
        look = self.desk.ask
        sheet = {"annex": "AI 注", "words": "重办预计再用 12K Token。", "token": "0123456789ab"}
        with mock.patch.dict(self.desk.books["补注中"], lacking=[row], working=False, waiting={}), \
                mock.patch.object(self.desk, "ask", lambda ask: sheet if ask.get("what") == "redo_annex" else look(ask)):
            self.book("补注中")
            self.press("重新补办AI 注")
            self.page.wait("document.querySelector('[data-key=redo-sheet]')")
            for n in (4, 5):  # 书动了两回，这一块重画两回
                self.desk.books["补注中"] = {**self.desk.books["补注中"], "lacking": [{**row, "words": f"AI 注没有办成（{n}）"}]}
                self.page.wait(f"document.querySelector('main').innerText.includes('没有办成（{n}）')")
                self.assertIn("重办预计再用 12K Token", self.shown())
            self.assertEqual(self.sent("redo_annex"), [])
            self.press("我同意再办一次AI 注")
            self.assertEqual([x["token"] for x in self.sent("redo_annex")], ["0123456789ab"])

    def test_a_suggested_cap_only_fills_the_box(self) -> None:
        page = self.page
        self.book("钱不够", "document.querySelector('[data-key=raise]')")
        self.assertEqual(page.run("document.querySelector('[data-k=cap]').value"), "")
        self.assertTrue(page.run("document.querySelector('[data-k=raise]').disabled"))
        self.press("采用建议")
        self.assertEqual(page.run("document.querySelector('[data-k=cap]').value"), "1.3M")
        self.assertEqual(self.desk.asked, [])
        self.press("同意加到这么多")
        self.assertEqual([x["cap"] for x in self.sent("go_on")], ["1300000"])


class TestTakingItAway(PageCase):
    PLACE = {"id": "处1", "folder": SPOT, "form": "一个文件", "file": "海湾里的灯 v0002（2）.html", "reserve": 4_200_000, "exact": False,
             "room": {"ok": True, "words": "这个盘还剩 9.0 GiB；这一份最多占 4.0 MiB，写完另要留出 1024.0 MiB"}, "left_over": []}

    def test_cancel_choose_again_and_then_keep_it(self) -> None:
        """取消和选错都留在原处能再来；写以前名字、地方、空间都看得见；写完报准数，打得开所在位置。"""
        page, step = self.page, "document.querySelector('[data-k=take-step]').innerText"
        self.book("海湾里的灯")
        self.press("带走和各版")
        page.wait("document.querySelector('[data-k=take]')")
        self.assertIn("最多预留 4.0 MiB", self.shown())
        self.assertIn("正好 20.0 MiB", self.shown())
        full = {**self.PLACE, "room": {"ok": False, "words": "那个盘放不下"}}
        self.desk.places = [None, "不要存进这本书自己的文件夹，请另选一个地方。", full, dict(self.PLACE), dict(self.PLACE)]
        self.press("选文件夹")
        page.wait(f"{step}.includes('什么都没有写')")
        self.press("选文件夹")
        page.wait(f"{step}.includes('自己的文件夹')")
        self.press("重新选文件夹")
        page.wait(f"{step}.includes('放不下')")
        self.assertTrue(page.run("document.querySelector('[data-k=take-go]').disabled"))
        self.press("换个文件夹")
        page.wait(f"{step}.includes('9.0 GiB')")
        for words in ("一个文件", "海湾里的灯 v0002（2）.html", SPOT, "最多预留 4.0 MiB，写完报准数"):
            self.assertIn(words, page.run(step))
        page.run("document.querySelector('[data-k=take-zip]').click()")  # 换一种，先前选的地方作废
        self.assertEqual(page.run(step), "")
        page.run("document.querySelector('[data-k=take-one_file]').click()")
        self.press("自己写文件夹路径")
        page.wait(f"{step}.includes('9.0 GiB')")
        self.assertEqual(self.sent("take_away"), [])
        self.press("存到这里")
        page.wait(f"{step}.includes('4,100,123 字节')")
        self.assertEqual([(x["kind"], x["place"], x["version"]) for x in self.sent("take_away")], [("one_file", "处1", "v0002")])
        self.assertEqual([x["how"] for x in self.sent("take_place")], ["folder"] * 4 + ["type"])
        self.press("打开所在的文件夹")
        self.assertEqual([x["id"] for x in self.sent("take_reveal")], ["成1"])
        for width in (360, 1366):
            page.size(width, 768)
            self.assertLessEqual(page.run("document.documentElement.scrollWidth"), width)
        self.assertEqual([x[-17:] for x in page.troubles], ["400 (Bad Request)"])  # 只有上面故意选错的那一回


class TestASourceThatDidNotGoIn(PageCase):
    def test_the_card_stays_until_it_works(self) -> None:
        page = self.page
        self.desk.picked = None
        self.desk.fault = {"id": "卡1", "name": "靴子.epub", "words": "排版组件出了意外。", "stage": "本机排版：开排版页", "not_sent": "还没有发送任何请求，也没有花钱。",
                           "advice": ["在这里再试一次", "回到平常用的 Windows 桌面重新打开", "转成 PDF 不保证无损"], "diagnosis": "停在：开排版页"}
        for _ in range(2):  # 走开再回来，卡还在
            self.open("#/connect", "document.querySelector('main').innerText.includes('甲家中转')")
            self.open("#/new", "document.querySelector('[data-key=source-fault]')")
        for words in ("靴子.epub", "停在：本机排版：开排版页", "还没有发送任何请求", "平常用的 Windows 桌面", "不保证无损"):
            self.assertIn(words, self.shown())
        self.press("在本机再试一次")
        page.wait("!document.querySelector('[data-key=source-fault]')")
        self.assertEqual([x["id"] for x in self.sent("retry_source")], ["卡1"])
        self.assertEqual(page.troubles, [])


class TestTheSheetsArePressedAsSeen(PageCase):
    def test_a_changed_choice_must_be_counted_again(self) -> None:
        """第二次点头：两个去处各有各的码；改了一项，重算回来以前按不下去；交上去的码就是看过的那一张。"""
        page = self.page
        self.book("等着看", "document.querySelector('[data-k=sign]:not(:disabled)')")
        self.assertIn("这本书值得接着办吗", self.shown())
        # 单子里的接收方，这台电脑的连接表里已经没有了，照样写得出由谁接收
        self.assertRegex(page.run("[...document.querySelectorAll('.sends')].map((x) => x.innerText).join()"), r"接下来会自动发送到\s*由 \S+ 接收")
        page.run("(() => { const e = document.querySelector('[data-k=deal-notes]'); e.click(); })()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        page.wait("!document.querySelector('[data-k=sign]').disabled")
        page.run("document.querySelector('.to.first [data-k=adopt]').click()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        page.wait("!document.querySelector('[data-k=sign]').disabled")
        self.assertEqual(self.desk.asked, [])
        self.press("同意按这张单办到成书")
        (asked,) = self.sent("sign")
        said = {k: v for k, v in asked.items() if k not in ("action", "sheet", "stop", "token", "draft_rev")}
        self.assertEqual((asked["sheet"], asked["stop"], asked["notes"], asked["caps"]), ("deal", "成书", False, {"成书": "460000", "定名": ""}))
        self.assertEqual(asked["token"], self.desk.ask({"what": "deal", **said})["stops"]["成书"]["token"])

    def test_the_first_screen_sends_nothing_until_it_is_agreed(self) -> None:
        """第一屏：试译默认不选；没写上限按不下去；看价、预览、重排都没有交出任何决定。"""
        page = self.page
        self.open("#/new", "document.querySelector('.priceline.total')")
        self.assertIn("原书仍在本机。按下同意发送以前，不会把书交出去。", self.shown())
        self.assertFalse(page.run("document.querySelector('[data-k=try-translate]').checked"))
        self.assertTrue(page.run("document.querySelector('[data-k=start]').disabled"))
        self.assertLessEqual(page.run("document.querySelector('[data-k=start]').getBoundingClientRect().bottom"), page.run("innerHeight"))  # 首屏就看得见下一步
        page.wait("Array.from(document.querySelectorAll('.leaves img')).every((x) => x.complete && x.naturalWidth > 0)")
        self.press("采用建议")
        page.wait("!document.querySelector('[data-k=start]').disabled")
        self.assertEqual(self.desk.asked, [])
        self.press("同意发送，办到试读为止")
        (asked,) = self.sent("sign")
        self.assertEqual((asked["sheet"], asked["trial_pages"], asked["try_translate"], asked["cap"], "hold" in asked), ("opening", "1-2", False, "250000", False))


class TestItFitsAndTheKeyboardReachesIt(PageCase):
    PLACES = {"#/": "document.querySelector('.books')", "#/new": "document.querySelector('.priceline.total')", "#/connect": "document.querySelector('.keyline')",
              **{f"#/book/{quote(n)}": "document.querySelector('[data-key=now]')" for n in ("岛屿志", "港口名录", "海湾里的灯", "补注中")},
              f"#/book/{quote('等着看')}": "document.querySelector('.tos')", f"#/book/{quote('等报价')}": "document.querySelector('[data-k=accept-quote]')",
              f"#/book/{quote('搬走的')}": "document.querySelector('[data-key=row]')", f"#/book/{quote('旧书')}": "document.querySelector('[data-k=unsupported]')"}

    def test_every_screen_at_every_width(self) -> None:
        """320、760、1100 宽都不横着溢出，能点的都不小于 44 高（行内小字链、勾选框连它的整行算）。"""
        small = ("Array.from(document.querySelectorAll('main button, main summary, main select, main input:not([type=checkbox], [type=radio]), .top button')).filter((x) => x.checkVisibility() && !x.matches('.link, .name')"
                 " && x.getBoundingClientRect().height < 43.5).map((x) => x.outerHTML.slice(0, 90))")
        for width in (320, 760, 1100):
            self.page.size(width, 720)
            for where, ready in self.PLACES.items():
                self.open(where, ready)
                with self.subTest(width=width, where=where):
                    self.assertEqual(self.page.run("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                    self.assertEqual(self.page.run(small), [])
        self.assertEqual(self.page.troubles, [])

    def test_keys(self) -> None:
        """只用键盘：Tab 走得到书名、动作、更多；Esc 先收起小单子再清别的，焦点回到唤起它的地方；原页窗口里翻页，关掉回到那张图。"""
        page = self.page
        page.tab_to("[data-k='open-等报价']")
        page.tab_to(".more > summary")
        page.enter()
        page.wait("document.querySelector('.more[open]')")
        page.key("Escape", 27)
        page.wait("!document.querySelector('.more[open]')")
        self.assertTrue(page.run("document.activeElement.matches('.more > summary')"))
        page.run("document.querySelector('.seek').focus()")
        page.call("Input.insertText", text="灯塔")
        page.wait("document.querySelectorAll('.books > li').length === 1")  # 长书名里有这两个字
        self.assertTrue(page.run("document.activeElement.matches('.seek')"))
        page.key("Escape", 27)
        page.wait("document.querySelectorAll('.books > li').length > 5")
        self.open("#/new", "document.querySelector('.leaves img')")
        page.run("document.querySelector('.leaves .scan').focus()")
        page.enter()
        page.wait("document.querySelector('.viewer').open")
        page.key("ArrowRight", 39)
        self.assertIn("第 2 页", page.run("document.querySelector('.viewer strong').textContent"))
        page.key("Escape", 27)
        page.wait("!document.querySelector('.viewer').open")
        self.assertTrue(page.run("document.activeElement.matches('.leaves .scan')"))
        self.assertEqual(page.troubles, [])

    def test_only_a_service_that_reaches_nobody_is_called_a_sham(self) -> None:
        """整窗那条“模拟服务”：叫法写着模拟、地址又到不了外面才标；光是叫法带这两个字的真服务不标。"""
        shown = "!document.querySelector('.band').hidden"
        self.book("岛屿志")
        self.assertFalse(self.page.run(shown))
        for host, sham in (("127.0.0.1:8931", True), ("moni.invalid", True), ("api.example-relay.test", False), ("127.0.0.1.example.test", False)):
            with self.subTest(host), mock.patch.dict(self.desk.books["岛屿志"], sends_to=[{"host": host, "label": "模拟服务", "models": ["m"]}]):
                self.page.wait(shown if sham else f"document.querySelector('.about').innerText.includes('由 {host} 接收')")
                self.assertEqual(self.page.run(shown), sham)

    def test_a_late_old_answer_never_covers_a_newer_one(self) -> None:
        """同一副本里，记过的事比手上还少的，是晚到的旧样子，不画。"""
        self.book("岛屿志")
        new = self.desk.books["岛屿志"]
        old = {**new, "pulse": {**new["pulse"], "seen": 0}, "halted": True, "state": "停着，原因：旧话"}
        with mock.patch.dict(self.desk.books, {"岛屿志": old}):
            time.sleep(2.2)
            self.assertNotIn("旧话", self.shown())
        self.assertIn("正在逐页核对", self.shown())


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestMyOwnBookFromThePage(ApiBookCase):
    def test_from_picking_the_file_to_the_second_nod(self) -> None:
        """照读者的手从页面上办一本自己的书：点选、看价、同意；看试读；改上限；签办到定名；看账。"""
        picked = mock.patch.object(native_windows, "ask_child", lambda kind, *extra: {"path": str(self.pdf)})
        picked.start()
        self.addCleanup(picked.stop)
        connections.set_rates(self.ref["甲家"], {"input": "2", "output": "6", "cache_read": "1", "cache_write": "3"})
        desk = workbench.Desk(workbench.Shelf(self.shelf))

        def quiet() -> None:  # 起的命令办完、手上的请求答完了，再删临时夹
            for job in (j for jobs in desk.jobs.values() for j in jobs):
                job.process.wait(60)
            time.sleep(0.5)

        self.addCleanup(quiet)
        page = Browser(self.addCleanup, desk).page
        page.size(1366, 768)

        def press(words: str) -> None:
            found = SEEN.format(json.dumps(words, ensure_ascii=False))
            page.wait(found, 60)
            page.run(f"{found}.click()")

        def put(selector: str, value: str) -> None:
            page.wait(f"document.querySelector('{selector}')", 60)
            page.run(f"(() => {{ const e = document.querySelector('{selector}'); e.value = '{value}'; for (const k of ['input', 'change']) e.dispatchEvent(new Event(k, {{bubbles: true}})); }})()")

        def shown() -> str:
            return page.run("document.querySelector('main').innerText")

        self.assertIn("书架上还没有书", shown())
        press("办一本新书")
        press("选一份文件")
        put("[data-k=plan-default]", self.ref["甲家"])
        self.assertIn(f"由 127.0.0.1:{self.service.port} 接收", shown())  # 发出以前说清发到哪里
        put("[data-k=trial]", "1")  # 只试读一页，办得快
        put("[data-k=cap]", "3M")
        page.wait("document.querySelector('main').innerText.includes('金额按你填的费率估算')")
        self.assertIn("不是厂家实扣", shown())
        self.assertEqual(self.heard, [])
        press("同意发送，办到试读为止")
        page.wait("document.querySelector('[data-k=sign]')", 60)
        self.assertIn("这本书值得接着办吗", shown())
        self.assertIn("不是厂家实扣", page.run("document.querySelector('[data-key=account]').innerText"))
        self.assertNotIn(self.ref["甲家"], shown())  # 账上认的型号引用不露给读者
        page.wait("!document.querySelector('[data-k=sign-names]').disabled")
        put("[data-k=sheet-cap-2]", "20K")
        self.assertTrue(page.run("document.querySelector('[data-k=sign-names]').disabled"))  # 改过的单子，先前的码不许再点
        page.wait("document.querySelector('main').innerText.includes('上限比已经占用的还少') || document.querySelector('main').innerText.includes('多半办到一半')", 40)
        put("[data-k=sheet-cap-2]", "")
        page.wait("!document.querySelector('[data-k=sign-names]').disabled", 40)
        press("只办到定名，开译前给我看")
        page.wait("document.querySelector('[data-k=accept-quote]')", 90)
        self.assertIn("正式报价", shown())
        self.assertIn("金额按你填的费率估算，不是厂家实扣", shown())
        press("参考费用及依据")
        page.wait("document.querySelector('.ledger')")
        self.assertIn("甲家：see-1", shown())
        page.size(400)
        self.assertEqual(page.run("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
        self.assertEqual(page.troubles, [])
        page.call("Page.navigate", url="about:blank")  # 页面不再每秒来问


if __name__ == "__main__":
    unittest.main()
