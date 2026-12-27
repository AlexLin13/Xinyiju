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
from tests.w_desk import PLACE as SPOT, StandIn, lost, mixed, step, two_lost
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

    def click(self, key: str, seconds: float = 15) -> None:
        """按 data-k 认的那个钮，看得见、点得着才点。"""
        found = f"document.querySelector('main [data-k={json.dumps(key, ensure_ascii=False)}]')"
        self.page.wait(f"{found} && !{found}.disabled", seconds)
        self.page.run(f"{found}.click()")

    def asks(self, *says: str) -> str:
        """确认框开着，里面写着这几句；交回整段话。"""
        self.page.wait("document.querySelector('dialog.ask').open")
        said = self.page.run("document.querySelector('dialog.ask').innerText")
        for words in says:
            self.assertIn(words, said)
        return said

    def agree(self, *says: str) -> str:
        said = self.asks(*says)
        self.page.run("document.querySelector('dialog.ask .yes').click()")
        self.page.wait("!document.querySelector('dialog.ask').open")
        return said

    def block(self, key: str) -> str:
        return self.page.run(f"document.querySelector('[data-key={key}]')?.innerText || ''")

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
        """书正办着、数字每秒在变，“停止发送”按得中；停了以后标题下写明在途几项、不能撤回。"""
        page = self.page
        self.book("岛屿志")
        where = ("(() => { const e = document.querySelector('[data-k=stop]'); if (!e) return null; e.scrollIntoView({block: 'center'});"
                 " const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        page.wait(where)
        x, y = page.run(where)
        self.assertIn("停止以后不再开始新请求", self.block("now"))
        before = self.desk.used
        time.sleep(2.5)
        self.assertGreater(self.desk.used, before)  # 数字一直在换
        self.assertEqual(page.run(where), [x, y], "钮随数字挪了地方")
        page.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
        time.sleep(2.2)  # 按得很慢，中间该换过两回
        page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)
        page.wait("document.querySelector('.headline').innerText.includes('已停止发送')")
        self.assertEqual(page.run("document.querySelector('.headline').nextElementSibling.innerText"), "在途 2 项，不能撤回，可能仍会上传、返回并计费。")
        self.assertEqual(len(self.sent("stop")), 1)
        self.assertEqual(page.troubles, [])


class TestPayingAgainIsAskedOneByOne(PageCase):
    def test_nothing_is_chosen_and_going_on_is_not_a_yes(self) -> None:
        """两件没有回音：默认什么也没选；继续的清单里没有它们，不等于同意补发；批准的只是点中的那一件，还要再问一遍，问过也只是记下。没等满的不给选。"""
        page = self.page
        self.book("港口名录", "document.querySelector('[data-key=unknown]')")
        self.assertEqual(page.run("document.querySelectorAll('[data-key=unknown] input').length"), 0)
        self.assertEqual(page.run("[...document.querySelectorAll('[data-key=unknown] .acts button')].map((x) => x.dataset.k).filter((x) => !x.startsWith('copy'))"), ["keep-at-77", "no-at-77", "yes-at-77"])
        self.assertIn("满两分钟以后才能处理", self.block("unknown"))
        self.click("go-on")
        self.asks("将发送 12 项", "2 项未收到有效响应的请求（待处理 1）", "甲家中转（api.example-relay.test）", "数量未知", "未知，12 项缺少完整费率")
        self.assertEqual(page.run("document.activeElement.textContent"), "取消")  # 回车落在“取消”上
        page.enter()
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual(self.desk.asked, [])
        self.click("yes-at-77")
        self.asks("两次可能都收费", "新增预留：52K Token", "只这一项，只补发一次", "现在只记录批准，不会发送")
        self.assertEqual(page.run("[document.activeElement.textContent, document.querySelector('dialog.ask .yes').className]"), ["取消", "yes again"])
        page.enter()
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual(self.desk.asked, [])
        self.click("yes-at-77")
        self.agree()
        self.assertEqual([(x["attempt"], x["token"]) for x in self.sent("reissue")], [("at-77", "0123456789ab")])
        page.wait("document.querySelector('[data-k=approved] summary')?.innerText.includes('已批准 1 项')")
        self.assertIn("尚未发送", page.run("document.querySelector('.toast').innerText"))
        self.assertEqual((self.sent("go_on"), self.desk.wire), ([], []))
        self.assertEqual(page.troubles, [])

    def test_every_item_is_counted_once(self) -> None:
        """140 项各在一格：待处理只数还等读者定的，已批准、已暂留的不混进去，也不拿总数去减。每一组能点的照后台给的。"""
        page = self.page
        self.desk.put(mixed())
        self.book("混合")
        self.assertIn("已完成 135 / 140 项", page.run("document.querySelector('.headline').innerText"))
        cells = dict(x.rsplit(" ", 1) for x in page.run("[...document.querySelectorAll('.tally span')].map((x) => x.innerText)"))
        self.assertEqual(cells, {"在途": "0", "可继续": "2", "已批准补发": "1", "待处理": "1", "已暂留": "1"})
        self.assertEqual(135 + sum(map(int, cells.values())), 140)
        self.assertIn("待处理 1 项", self.block("unknown"))
        for key, buttons in (("item-at-2", ["keep-at-2", "no-at-2", "yes-at-2"]), ("item-at-3", ["no-at-3"]), ("item-at-4", ["no-at-4", "yes-at-4"])):
            self.assertEqual(page.run(f"[...document.querySelectorAll('[data-k={key}] > .acts button')].map((x) => x.dataset.k)"), buttons, key)
        page.wait("document.querySelector('[data-k=item-at-2]').innerText.includes('第 145 页')")  # 段号问到了是第几页，再画一次
        row = page.run("document.querySelector('[data-k=item-at-2]').innerText")
        for words in ("校对译文 · 第 145 页", "接收响应，响应不完整", "声明 9 B，收到 2 B", "约85.32K Token，不代表已扣费"):
            self.assertIn(words, row)
        old = page.run("document.querySelector('[data-k=item-at-4]').textContent")  # 旧发送没有留下经过：写未知，不写零
        self.assertRegex(old, r"中断于未知.*耗时未知.*已收数据未知")
        self.assertNotRegex(old, r"(?<!\d)0 (B|ms|秒)")
        self.assertIn("本地 at-2｜服务编号未知｜读正文截断｜320 ms", page.run("document.querySelector('[data-k=clue-at-2]').textContent"))
        self.assertEqual(page.run("[...document.querySelectorAll('.phases [aria-current]')].map((x) => x.innerText)"), ["当前阶段：译校"])
        self.assertNotRegex(self.block("now"), "办好了|还没到")
        self.assertEqual(self.desk.asked, [])

    def test_two_left_to_decide_and_nothing_to_go_on(self) -> None:
        """138 / 140，两件都等读者定：没有可继续的就不给继续；主钮把焦点带到头一件。逐件各办各的，都不发送。"""
        page = self.page
        self.desk.put(two_lost())
        self.book("两件待处理")
        self.assertIn("已完成 138 / 140 项", self.block("now"))
        self.assertFalse(page.run("Boolean(document.querySelector('[data-k=go-on]'))"))
        self.assertEqual(page.run("[...document.querySelectorAll('.stack button.go')].map((x) => x.dataset.k)"), ["handle"])  # 一屏一个实心的
        page.wait("document.querySelector('[data-k=item-at-1]').innerText.includes('第 143–144 页')")
        self.click("handle")
        self.assertEqual(page.run("document.activeElement.dataset.k"), "item-at-1")
        self.click("keep-at-1")
        page.wait("document.querySelector('[data-k=kept] summary')?.innerText.includes('已暂留 1 项')")
        self.assertIn("待处理 1 项", self.block("unknown"))
        self.click("no-at-2")
        self.asks("不再补发这一项？", "实际费用未知", "不会发送新请求")
        page.run("document.querySelector('dialog.ask .no').click()")
        self.assertEqual(self.sent("decline_reissue"), [])
        self.click("no-at-2")
        self.agree()
        self.assertEqual([x["attempt"] for x in self.sent("decline_reissue")], ["at-2"])
        page.wait("!document.querySelector('[data-k=item-at-2]')")
        self.assertIn("都已暂留", self.block("now"))  # 只剩暂留的：照实说点不动的原因，不给一个没有用的继续
        page.run("document.querySelector('[data-k=closed] > summary').click()")
        page.wait("document.querySelector('[data-k=closed]').innerText.includes('已选择不再补发。原请求的费用仍未知')")
        self.assertEqual(self.desk.wire, [])
        self.assertEqual(page.troubles, [])

    def test_what_is_said_is_what_is_sent(self) -> None:
        """确认框里写的件数、逐件，和真交出去的一样：普通的两件、批准过的一件，码是这一张清单的；没定的、暂留的不在里面。"""
        page = self.page
        self.desk.put(mixed())
        self.book("混合")
        self.click("go-on")
        said = self.asks("将发送 3 项，其中补发 1 项", "补发的原请求可能已经计费，两次可能都收费", "确认发送这 3 项", "2 项未收到有效响应的请求（待处理 1，已暂留 1）", "不能撤回")
        self.assertEqual(page.run("[...document.querySelectorAll('dialog.ask .sendlist li')].map((x) => x.innerText)"),
                         ["校对译文 · 第 146 页", "校对译文 · 第 147 页", "补发　校对译文 · 第 141 页"])
        self.assertIn("92K Token。原请求的 50K Token 仍预留", said)
        token = self.desk.going("混合")["token"]
        self.agree()
        self.assertEqual([x["list"] for x in self.sent("go_on")], [token])
        self.assertEqual(sorted(self.desk.wire), ["o-at-3", "o-r0", "o-r1"])
        page.wait("document.querySelector('.tally')?.innerText.includes('在途 3')")
        self.assertIn("待处理 1", self.block("now"))
        self.assertEqual(page.troubles, [])

    def test_a_changed_list_sends_nothing_and_says_so(self) -> None:
        """看过清单以后情形又变：一件不发，照实说清单变了。书里另有缺项等确认时，这句话也不能被吞掉。"""
        page = self.page
        self.desk.put({**mixed(), "halted": False, "state": "没有停止，但现在没有在办理", "confirm": "0123456789ab", "missing": ["没有译成：第 9 页"]})
        self.book("混合", "document.querySelector('[data-k=go-on]')")
        self.click("go-on")
        self.asks("将发送 3 项")
        self.desk.drift += 1
        self.agree()
        page.wait("document.querySelector('[data-key=ask]') && document.querySelector('[data-key=said]')?.innerText.includes('清单已变化，没有发送')")
        self.assertIn("重新查看继续清单", self.block("said"))
        self.assertEqual((len(self.sent("go_on")), self.desk.wire), (1, []))

    def test_a_yes_that_no_longer_holds_is_asked_again(self) -> None:
        """批准以后停过、换过型号：照待处理摆，写明要重新批准，三样都能点，不算已批准。"""
        self.desk.put({**two_lost(), "unknown": [lost("at-1", label="译文校对", units=["U0143"], choice="stale")], "steps": [step("译文校对", 139, 140)]})
        self.book("两件待处理")
        self.assertIn("先前的批准已经失效，没有发送。要补发，请重新批准", self.block("unknown"))
        self.assertEqual(self.page.run("document.querySelectorAll('[data-k=item-at-1] > .acts button').length"), 3)
        self.assertNotIn("已批准", self.block("now"))

    def test_a_yes_while_it_is_working_is_said_to_go_out_now(self) -> None:
        """书正办着，批准以后窗口会随即补发：确认框先写明，写全接收方、预留和费用；回话也照实说。"""
        b = self.desk.books["岛屿志"]
        self.desk.put({**b, "unknown": [lost("at-5", label="对校", units=["p0004"])]})
        self.book("岛屿志", "document.querySelector('[data-key=unknown]')")
        self.click("yes-at-5")
        said = self.agree("正在办理，批准后会随即补发这一项", "逐页核对 · 第 4 页", "甲家中转", "52K Token", "未知，实际扣费以服务商账单为准")
        self.assertNotIn("现在只记录批准", said)
        self.page.wait("document.querySelector('.toast').innerText.includes('会随即补发')")
        self.assertEqual([x["attempt"] for x in self.sent("reissue")], ["at-5"])

    def test_a_yes_shows_even_with_the_focus_on_a_button(self) -> None:
        """焦点停在那一件的钮上，别的窗口批准了它：不挡着换新，照样看得见已批准。"""
        page, b = self.page, self.desk.put(mixed())
        self.book("混合")
        page.run("document.querySelector('[data-k=yes-at-2]').focus()")
        b["unknown"] = [x if x["attempt"] != "at-2" else lost("at-2", label="译文校对", units=["U0145"], choice="approved") for x in b["unknown"]]
        page.wait("document.querySelector('[data-k=approved] summary')?.innerText.includes('已批准 2 项')")
        self.assertFalse(page.run("Boolean(document.querySelector('[data-k=yes-at-2]'))"))
        self.assertIn("已批准补发 2", self.block("now"))

    def test_only_this_task_counts_as_this_task_answering(self) -> None:
        """整书刚刚有过回音，正在办的这一项还没有：写还没有收到响应，不拿整书的充当。"""
        b = self.desk.books["岛屿志"]
        self.desk.put({**b, "pulse": {**b["pulse"], "heard_at": b["pulse"]["now"], "task": {**b["pulse"]["task"], "heard_at": None}}})
        self.book("岛屿志")
        self.assertIn("逐页核对：还没有收到响应", self.block("now"))
        self.assertNotIn("最近一次响应", self.block("now"))

    def test_a_changed_price_is_listed_beside_the_button(self) -> None:
        """签过的资料、价后来变了：在钮旁逐条列出，去处是更换服务或模型。"""
        self.desk.changed("港口名录")
        self.book("港口名录")
        for words in ("继续前要重新确认", "甲家中转：see-1", "输出价从每百万 20 改成 25", "一次最多写的从 128K 改成 64K"):
            self.assertIn(words, self.block("now"))
        self.click("changes-replan")
        self.page.wait("document.querySelector('[data-key=replan]')")
        self.assertEqual(self.desk.asked, [])

    def test_changing_the_model_is_confirmed_like_any_sending(self) -> None:
        """换型号会接着发送：改了选择先重算，确认框写明接收方、没有费率的费用未知；交上去的派单带着缓存的选择，码是看过的那一张。"""
        page = self.page
        self.book("钱不够")
        page.run("document.querySelector('[data-k=replan]').click()")
        page.wait("document.querySelector('[data-key=replan]')")
        self.assertIn("费用未知", self.block("replan"))
        self.assertTrue(page.run("document.querySelector('[data-k=replan-go]').disabled"))
        self.click("replan-cache-on")
        self.click("replan-again")
        self.click("replan-go")
        self.asks("确认更换服务或模型，并继续办理", "甲家中转（api.example-relay.test）", "未知，所选模型没有填写完整的费率", "不能撤回")
        page.enter()
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual(self.desk.asked, [])
        self.click("replan-go")
        self.agree()
        (asked,) = self.sent("accept_replan")
        self.assertEqual(asked["plan"], {"default": "jia/see-1", "processes": {}, "second": "", "cache": "on"})
        self.assertEqual(asked["token"], self.desk.sheet("钱不够", {"kind": "replan", "plan": asked["plan"], "cap": asked["cap"]})["token"])
        self.assertEqual(page.troubles, [])

    def test_a_yes_that_still_holds_is_listed_when_changing_the_model(self) -> None:
        """换型号以后仍然算数、会先发出去的补发，确认框里逐件列出，不说它失效；会失效的才那样说。"""
        self.desk.put(mixed())
        real = self.desk.sheet
        for agreed, says, never in ((["at-3"], "补发　校对译文 · 第 141 页", "会失效"), ([], "已批准的 1 项补发会失效", "两次可能都收费")):
            with self.subTest(agreed), mock.patch.object(self.desk, "sheet", lambda name, ask, given=agreed: {**real(name, ask), "agreed": given}):
                self.book("岛屿志")
                self.book("混合", "document.querySelector('.bookhead')?.dataset.book === '混合' && document.querySelector('[data-key=now]')")
                self.page.run("document.querySelector('[data-k=replan]').click()")
                self.click("replan-again")
                self.click("replan-go")
                self.assertNotIn(never, self.asks(says))
                self.page.run("document.querySelector('dialog.ask .no').click()")
                self.assertEqual(self.sent("accept_replan"), [])

    def test_going_on_with_the_extras_says_what_more_it_takes(self) -> None:
        """停下以后接着办附项，点以前就看得见办哪几样、大约还要多少；没停的不说。"""
        words = "继续会接着生成注释、导读，预计再用"
        self.book("补注中")
        self.assertNotIn(words, self.shown())
        now = self.desk.books["补注中"]
        with mock.patch.dict(self.desk.books["补注中"], halted=True, working=False, state="停着，原因：你停止了发送", waiting={}, can={**now["can"], "stop": False, "go_on": True},
                             account={**now["account"], "expect_unsent": 23_000}):
            self.page.wait("document.querySelector('[data-k=go-on]')")
            self.assertIn(f"{words} 23K Token，算在现有上限里", self.shown())
        self.assertEqual(self.desk.asked, [])

    def test_the_text_opens_as_soon_as_it_is_made_even_while_the_extras_go_on(self) -> None:
        """附项还在办、还在等回音，点了“生成并打开阅读版”，做着的时候不能再点，一做好就跳过去，不等办书的那条命令收场。"""
        going = {"action": "继续", "running": True, "code": None, "said": ""}
        was = self.desk.books["补注中"]
        draft = {**was, "web": {**was["web"], "versions": [], "current": None, "entry": None}, "can": {**was["can"], "read": False}, "jobs": [going]}
        with mock.patch.dict(self.desk.books, {"补注中": draft}):
            self.book("补注中")
            self.press("生成并打开阅读版")
            self.assertEqual([x["scope"] for x in self.sent("new_web")], ["正文"])
            self.page.wait("document.querySelector('[data-k=read]').disabled")
            self.assertFalse(self.page.run("location.pathname.startsWith('/read')"))
            (made,) = [j for j in self.desk.books["补注中"]["jobs"] if j["action"] == "网页"]  # 页面只认刚交出去的这一条，号要对得上
            time.sleep(1.5)
            self.assertFalse(self.page.run("location.pathname.startsWith('/read')"))
            self.desk.books["补注中"] = {**draft, "web": was["web"], "can": {**draft["can"], "read": True}, "jobs": [going, {**made, "running": False, "code": 0}]}
            self.page.wait("location.pathname.startsWith('/read')")

    def test_a_making_that_failed_never_jumps_later(self) -> None:
        """没做成就照实说，留在原处；日后别的动作做好了阅读版，也不自己跳走。正文能读以后，阅读和后台的事并排。"""
        b = self.desk.books["补注中"]
        self.desk.put({**b, "web": {**b["web"], "versions": [], "current": None, "entry": None}, "can": {**b["can"], "read": False}, "jobs": []})
        self.book("补注中")
        self.press("生成并打开阅读版")
        self.assertEqual(len(self.sent("new_web")), 1)
        self.page.wait("document.querySelector('[data-k=read]').disabled")  # 正在做，不能再交一次
        self.desk.finish("补注中", ok=False)
        self.page.wait("document.querySelector('[data-key=said]')?.innerText.includes('没有做出来')")
        self.desk.job("补注中", "网页")
        time.sleep(1.5)
        self.desk.finish("补注中")
        self.page.wait("document.querySelector('[data-k=read]')?.innerText === '阅读正文'")
        time.sleep(1.5)
        self.assertEqual(self.page.run("location.pathname"), "/")
        self.assertIn("正在生成注释、导读", self.block("now"))
        self.assertEqual(self.page.run("[...document.querySelectorAll('.nowdoing > .acts button')].map((x) => x.dataset.k).slice(0, 2)"), ["read", "stop"])

    def test_only_the_chosen_extras_are_named(self) -> None:
        """只选了导读的，标题和阶段都不提注释在办，写明没有选。"""
        b = self.desk.books["补注中"]
        self.desk.put({**b, "lacking": b["lacking"][1:], "left": [{"kind": "你选了不办", "what": "AI 注", "words": "签单的时候没有选", "annex": False}]})
        self.book("补注中")
        self.assertIn("正在生成导读，完成后补入阅读版", self.block("now"))
        self.assertIn("未选注释", self.block("now"))
        self.assertIn("当前阶段：导读", self.block("now"))

    def test_a_broken_edition_is_mended_before_it_is_read(self) -> None:
        """阅读版坏了、缺项还没有看过：修复和确认排在最前，是唯一的实心钮，不拿“阅读正文”当主钮；缺项没看过又打不开的，不给阅读钮。"""
        page = self.page
        first = "[...document.querySelectorAll('.stack button.go')].map((x) => x.dataset.k)"
        above = "Boolean(document.querySelector('[data-key={}]').compareDocumentPosition(document.querySelector('[data-key=now]')) & Node.DOCUMENT_POSITION_FOLLOWING)".format
        self.book("坏了的", "document.querySelector('[data-key=product]')")
        self.assertEqual(page.run(first), ["make-修复阅读版"])
        self.assertTrue(page.run(above("product")))
        ready = {"ready": True, "version": None, "scope": "正文", "entry_exists": False, "confirm": "0123456789ab"}
        b = self.desk.books["补注中"]
        self.desk.put({**b, "web": {**b["web"], "versions": [], "current": None, "entry": None}, "can": {**b["can"], "read": False}, "readable": ready, "missing": ["没有译成：第 9 页"]})
        self.book("补注中", "document.querySelector('[data-key=ask]')")
        self.assertFalse(page.run("Boolean(document.querySelector('[data-k=read]'))"))
        self.assertTrue(page.run(above("ask")))
        self.assertEqual(self.desk.asked, [])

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
            self.click("redo-go")
            self.asks("确认补办AI 注", "甲家中转（api.example-relay.test）", "未知，没有按费率给出金额", "不能撤回")
            self.page.enter()
            self.page.wait("!document.querySelector('dialog.ask').open")
            self.assertEqual(self.sent("redo_annex"), [])
            self.click("redo-go")
            self.agree()
            self.assertEqual([x["token"] for x in self.sent("redo_annex")], ["0123456789ab"])

    def test_a_suggested_cap_only_fills_the_box(self) -> None:
        """建议只填进格子；写得不对的当场说在格子下面；要提高也先看清单，确认的上限和清单一起交，取消就什么都没有动。"""
        page = self.page
        self.book("钱不够", "document.querySelector('[data-key=raise]')")
        self.assertEqual(page.run("document.querySelector('[data-k=cap]').value"), "")
        self.assertTrue(page.run("document.querySelector('[data-k=raise]').disabled"))
        self.press("采用建议")
        self.assertEqual(page.run("document.querySelector('[data-k=cap]').value"), "1300000")
        for value, says in (("85.3175K", "换算后不是整数 Token"), ("1,24", "格式不对"), ("0", "必须大于 0"), ("1240000", "要高于现在的 1.24M Token")):
            page.run(f"(() => {{ const e = document.querySelector('[data-k=cap]'); e.value = '{value}'; e.dispatchEvent(new Event('input')); }})()")
            self.assertIn(says, page.run("document.querySelector('[data-key=raise] .wrong')?.innerText || ''"))
            self.assertTrue(page.run("document.querySelector('[data-k=raise]').disabled"))
        self.press("采用建议")
        self.assertFalse(page.run("Boolean(document.querySelector('[data-key=raise] .wrong'))"))
        self.click("raise")
        self.asks("累计上限同时提高到 1.3M Token", "将发送 18 项")
        page.enter()
        page.wait("!document.querySelector('dialog.ask').open")
        self.assertEqual(self.desk.asked, [])
        token = self.desk.going("钱不够", "1300000")["token"]
        self.click("raise")
        self.agree()
        self.assertEqual([(x["cap"], x["list"]) for x in self.sent("go_on")], [("1300000", token)])


class TestTakingItAway(PageCase):
    PLACE = {"id": "处1", "folder": SPOT, "form": "一个文件", "file": "海湾里的灯 v0002（2）.html", "reserve": 4_194_304,
             "room": {"ok": True, "words": "磁盘还剩 9.0 GiB；这一份最多占 4.0 MiB，写完另要留出 1024.0 MiB"}, "left_over": []}

    def test_cancel_choose_again_and_then_keep_it(self) -> None:
        """取消和选错都留在原处能再来；写以前名字、地方、空间都看得见；写完显示实际大小，打得开所在位置。"""
        page, step = self.page, "document.querySelector('[data-k=take-step]').innerText"
        self.book("海湾里的灯")
        self.press("导出与版本")
        page.wait("document.querySelector('[data-k=take]')")
        self.assertIn("预计最多 4.0 MiB", self.shown())  # 选哪一样，先说最多多大
        page.run("document.querySelector('[data-k=take-content-scan]').click()")
        self.assertIn("预计最多 20.0 MiB", self.shown())
        page.run("document.querySelector('[data-k=take-content-zh]').click()")
        full = {**self.PLACE, "room": {"ok": False, "words": "磁盘放不下"}}
        self.desk.places = [None, "不要存进这本书自己的文件夹，请另选一个地方。", full, dict(self.PLACE), dict(self.PLACE)]
        self.click("take")
        page.wait(f"{step}.includes('没有写入')")
        self.click("take")
        page.wait(f"{step}.includes('自己的文件夹')")
        self.click("take-again")
        page.wait(f"{step}.includes('放不下')")
        self.assertTrue(page.run("document.querySelector('[data-k=take-go]').disabled"))
        self.click("take-other")
        page.wait(f"{step}.includes('9.0 GiB')")
        for words in ("一个文件", "海湾里的灯 v0002（2）.html", SPOT, "预计最多 4.0 MiB", "写完显示实际大小"):
            self.assertIn(words, page.run(step))
        page.run("document.querySelector('[data-k=take-content-source]').click()")  # 换一种，先前选的地方作废
        self.assertEqual(page.run(step), "")
        page.run("document.querySelector('[data-k=take-content-zh]').click()")
        page.run("document.querySelector('[data-k=take-format-html]').click()")
        self.click("take-type")
        page.wait(f"{step}.includes('9.0 GiB')")
        self.assertEqual(self.sent("take_away"), [])
        self.click("take-go")
        page.wait(f"{step}.includes('4,100,123 字节')")
        self.assertEqual([(x["content"], x["format"], x["place"], x["version"]) for x in self.sent("take_away")], [("zh", "html", "处1", "v0002")])
        self.assertEqual([x["how"] for x in self.sent("take_place")], ["folder"] * 4 + ["type"])
        self.click("take-reveal")
        self.assertEqual([x["id"] for x in self.sent("take_reveal")], ["成1"])
        for width in (360, 1366):
            page.size(width, 768)
            self.assertLessEqual(page.run("document.documentElement.scrollWidth"), width)
        self.assertEqual([x[-17:] for x in page.troubles], ["400 (Bad Request)"])  # 只有上面故意选错的那一回


class TestASourceThatDidNotGoIn(PageCase):
    def test_the_card_stays_until_it_works(self) -> None:
        page = self.page
        self.desk.picked = None
        self.desk.fault = {"id": "卡1", "name": "靴子.epub", "words": "排版组件出了意外。", "stage": "本机排版：开排版页", "not_sent": "还没有发送任何请求，也没有产生费用。",
                           "advice": ["点“重试导入”，在本机重新排版", "回到平常用的 Windows 桌面重新打开", "转成 PDF 不保证无损"], "diagnosis": "停在：开排版页"}
        for _ in range(2):  # 走开再回来，卡还在
            self.open("#/connect", "document.querySelector('main').innerText.includes('甲家中转')")
            self.open("#/new", "document.querySelector('[data-key=source-fault]')")
        for words in ("靴子.epub", "停在：本机排版：开排版页", "还没有发送任何请求", "平常用的 Windows 桌面", "不保证无损"):
            self.assertIn(words, self.shown())
        self.press("重试导入")
        page.wait("!document.querySelector('[data-key=source-fault]')")
        self.assertEqual([x["id"] for x in self.sent("retry_source")], ["卡1"])
        self.assertEqual(page.troubles, [])


class TestTheSheetsArePressedAsSeen(PageCase):
    def test_a_changed_choice_must_be_counted_again(self) -> None:
        """第二次点头：两个去处各有各的码；改了一项，重算回来以前按不下去；交上去的码就是看过的那一张。"""
        page = self.page
        self.book("等着看", "document.querySelector('[data-k=sign]:not(:disabled)')")
        self.assertIn("试读结果", self.shown())
        # 单子里的接收方，这台电脑的连接表里已经没有了，照样写得出由谁接收
        self.assertRegex(page.run("[...document.querySelectorAll('.sends')].map((x) => x.innerText).join()"), r"接收方\s*由 \S+ 接收")
        page.run("(() => { const e = document.querySelector('[data-k=deal-notes]'); e.click(); })()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        page.wait("!document.querySelector('[data-k=sign]').disabled")
        page.run("document.querySelector('.to.first [data-k=adopt]').click()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        page.wait("!document.querySelector('[data-k=sign]').disabled")
        self.assertEqual(self.desk.asked, [])
        self.click("sign")
        self.agree("接收方", "停止后")
        (asked,) = self.sent("sign")
        said = {k: v for k, v in asked.items() if k not in ("action", "sheet", "stop", "token", "draft_rev")}
        self.assertEqual((asked["sheet"], asked["stop"], asked["notes"], asked["caps"]), ("deal", "成书", False, {"成书": "460000", "定名": ""}))
        self.assertEqual(asked["token"], self.desk.ask({"what": "deal", **said})["stops"]["成书"]["token"])

    def test_the_first_screen_sends_nothing_until_it_is_agreed(self) -> None:
        """第一屏：试译默认不选；没写上限按不下去；看价、预览、重排，连确认框打开，都没有交出任何决定。"""
        page = self.page
        self.open("#/new", "document.querySelector('.priceline.total')")
        self.assertRegex(self.shown(), "原书仍在本机，确认以前不会发送。")
        self.assertFalse(page.run("document.querySelector('[data-k=try-translate]').checked"))
        self.assertTrue(page.run("document.querySelector('[data-k=start]').disabled"))
        self.assertLessEqual(page.run("document.querySelector('[data-k=start]').getBoundingClientRect().bottom"), page.run("innerHeight"))  # 首屏就看得见下一步
        page.wait("Array.from(document.querySelectorAll('.leaves img')).every((x) => x.complete && x.naturalWidth > 0)")
        self.press("采用建议")
        page.wait("!document.querySelector('[data-k=start]').disabled")
        self.assertEqual(self.desk.asked, [])
        self.click("start")
        self.asks("确认发送试读", "接收方", "不能撤回")
        self.assertEqual(self.desk.asked, [])
        self.agree()
        (asked,) = self.sent("sign")
        self.assertEqual((asked["sheet"], asked["trial_pages"], asked["try_translate"], asked["cap"], "hold" in asked), ("opening", "1-2", False, "250000", False))


class TestItFitsAndTheKeyboardReachesIt(PageCase):
    PLACES = {"#/": "document.querySelector('.books')", "#/new": "document.querySelector('.priceline.total')", "#/connect": "document.querySelector('.keyline')",
              **{f"#/book/{quote(n)}": "document.querySelector('[data-key=now]')" for n in ("岛屿志", "港口名录", "海湾里的灯", "补注中", "混合")},
              f"#/book/{quote('等着看')}": "document.querySelector('.tos')", f"#/book/{quote('等报价')}": "document.querySelector('[data-k=accept-quote]')",
              f"#/book/{quote('搬走的')}": "document.querySelector('[data-key=row]')", f"#/book/{quote('旧书')}": "document.querySelector('[data-k=unsupported]')"}

    def test_every_screen_at_every_width(self) -> None:
        """320、760、1100 宽都不横着溢出，能点的都不小于 44 高（行内小字链、勾选框连它的整行算）。"""
        small = ("Array.from(document.querySelectorAll('main button, main summary, main select, main input:not([type=checkbox], [type=radio]), .top button')).filter((x) => x.checkVisibility() && !x.matches('.link, .name')"
                 " && x.getBoundingClientRect().height < 43.5).map((x) => x.outerHTML.slice(0, 90))")
        self.desk.put(mixed())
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
        self.assertIn("逐页核对进行中", self.shown())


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

        def click(key: str, seconds: float = 60) -> None:
            found = f"document.querySelector('main [data-k={key}]')"
            page.wait(f"{found} && !{found}.disabled", seconds)
            page.run(f"{found}.click()")

        def agree(*says: str) -> None:
            page.wait("document.querySelector('dialog.ask').open", 60)
            for words in says:
                self.assertIn(words, page.run("document.querySelector('dialog.ask').innerText"))
            page.run("document.querySelector('dialog.ask .yes').click()")

        def put(selector: str, value: str) -> None:
            page.wait(f"document.querySelector('{selector}')", 60)
            page.run(f"(() => {{ const e = document.querySelector('{selector}'); e.value = '{value}'; for (const k of ['input', 'change']) e.dispatchEvent(new Event(k, {{bubbles: true}})); }})()")

        def shown() -> str:
            return page.run("document.querySelector('main').innerText")

        self.assertIn("书架上还没有书", shown())
        press("翻译新书")
        click("pick")
        put("[data-k=plan-default]", self.ref["甲家"])
        self.assertIn(f"由 127.0.0.1:{self.service.port} 接收", shown())  # 发出以前说清发到哪里
        put("[data-k=trial]", "1")  # 只试读一页，办得快
        put("[data-k=cap]", "3M")
        page.wait("document.querySelector('main').innerText.includes('按所填费率估算')")
        self.assertIn("不是实际扣费", shown())
        self.assertEqual(self.heard, [])
        click("start")
        page.wait("document.querySelector('dialog.ask').open", 60)
        self.assertEqual(self.heard, [])  # 确认框打开也还没有发送
        agree("确认发送试读", f"127.0.0.1:{self.service.port}")
        page.wait("document.querySelector('[data-k=sign]')", 60)
        self.assertIn("试读结果", shown())
        self.assertIn("不是实际扣费", page.run("document.querySelector('[data-key=account]').innerText"))
        self.assertNotIn(self.ref["甲家"], shown())  # 账上认的型号引用不露给读者
        self.assertIn("还没有选办理方式", shown())  # 两样都不预先选中，不点选签不了
        self.assertEqual(page.run("['sign', 'sign-names', 'deal-way-batch'].map((k) => document.querySelector(`[data-k=${k}]`).disabled)"), [True] * 3)
        self.assertEqual(page.run("['deal-way-now', 'deal-way-batch'].map((k) => document.querySelector(`[data-k=${k}]`).checked)"), [False] * 2)
        self.assertIn("资料里没有写", page.run("document.querySelector('[data-k=deal-way-panel]').innerText"))  # 这个型号不能走批处理，写明为什么
        click("deal-way-now")
        page.wait("!document.querySelector('[data-k=sign-names]').disabled")
        put("[data-k=sheet-cap-2]", "20K")
        self.assertTrue(page.run("document.querySelector('[data-k=sign-names]').disabled"))  # 改过的单子，先前的码不许再点
        page.wait("document.querySelector('main').innerText.includes('上限低于已用和预留') || document.querySelector('main').innerText.includes('可能中途停下')", 40)
        put("[data-k=sheet-cap-2]", "")
        page.wait("!document.querySelector('[data-k=sign-names]').disabled", 40)
        click("sign-names")
        agree("确认办到定名")
        page.wait("document.querySelector('[data-k=accept-quote]')", 90)
        self.assertIn("正式报价", shown())
        self.assertIn("不是实际扣费", shown())
        press("参考费用及依据")
        page.wait("document.querySelector('.ledger')")
        self.assertIn("甲家：see-1", shown())
        page.size(400)
        self.assertEqual(page.run("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
        self.assertEqual(page.troubles, [])
        page.call("Page.navigate", url="about:blank")  # 页面不再每秒来问


if __name__ == "__main__":
    unittest.main()
