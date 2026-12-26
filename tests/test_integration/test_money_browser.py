"""费用、停下、能不能办完、金额保护在页面上摆成什么样。能不能办完用后台真算出来的非空结果喂；账和保护照 app_ledger、money_guard 的形状写死，数手算。

最后一条是真前后台：开、停在钱上、改高、改低、解除各走一遍，数离线服务实收几件。预计共 60 秒。
"""

from __future__ import annotations

import copy
import time
import unittest
from unittest import mock
from urllib.parse import quote

from tests.n_long_book import preset
from tests.test_integration import test_money_book as books
from tests.test_integration import test_workbench_browser as pages
from tests.test_integration.test_reader_browser import EDGE, Browser
from xinyiju import capacity, connections, money_guard, native_windows

SPACE = {"ok": True, "words": "往下办大约还要写 40 MB，盘上空着 212.0 GB，够。"}
PLAN = {"default": "c/o", "processes": {}, "second": "", "services": {"c/o": preset()}}
FORECAST = capacity.forecast  # 两段委托那组测试会换成替身，整线这一条要真的
NAMES = {"input": "输入", "output": "输出", "cache_read": "缓存读", "cache_write": "缓存写（五分钟）", "cache_write_1h": "缓存写（一小时）"}
PRICES = {"model": "jia/see-1", "input": "4", "output": "20", "cache_read": "0.4", "cache_write": "5", "cache_write_1h": "8", "currency": "USD", "names": NAMES}


def poor() -> dict:
    """授权只剩 1,000：真算出来每一步都占不住。"""
    return capacity._by_guess(capacity._by_fact(PLAN), 20, None, {"AI 注": True, "导读": True}, "识书", 1000, "已经抄好的页都留着", "还没开始")


def guard(**more) -> dict:
    return {"on": False, "can": True, "why_not": [], "currency": "USD", "granted": None, "asked": None, "will_be": None, "spent": "0.6038", "held": "0", "left": None, "next": "2.0361", "note": "", "words": "细账。",
            "now": False, "resign": False, "expected_total": ["20.58", "28.58"], "suggest": "31", "prices": [PRICES], "backfill": {"items": 13, "amount": "0.6038"}, **more}


class TestWhetherItCanBeFinished(pages.PageCase):
    def setUp(self) -> None:
        super().setUp()
        real = self.desk.ask
        self.desk.fit = {**capacity.by_pages(PLAN, 20), "space": SPACE}
        self.desk.ask = lambda ask: copy.deepcopy(self.desk.fit) if ask["what"] == "fit" else real(ask)

    def fit(self, got: dict) -> str:
        self.desk.fit = got
        self.open("#/connect", "document.querySelector('.keyline')")
        self.open("#/new", "document.querySelector('[data-key=three] p')")
        self.page.wait("document.querySelector('.priceline.total')")
        return self.page.run("document.querySelector('[data-key=three]').innerText")

    def test_every_point_has_words(self) -> None:
        """书更密时的风险、授权占不住、装不下、盘不够：各说各的，没有空白的圆点。"""
        page, points = self.page, "[...document.querySelectorAll('[data-key=three] li')].map((x) => x.innerText.trim())"
        dense = {**capacity.by_pages(PLAN, 600), "space": SPACE}
        self.assertEqual(dense["risky"], ["通书", "定名"])
        self.assertIn("书比估的更密时", self.fit(dense))
        self.assertEqual(page.run(points), ["通书", "定名"])
        short = {**poor(), "space": SPACE}
        self.assertGreater(len(short["short_of_money"]), 5)
        self.assertIn("授权占不住的（加授权就能接着办）", self.fit(short))
        self.assertEqual(page.run(points), short["short_of_money"])
        shown = self.fit({**capacity.by_pages(PLAN, 1500), "space": {"ok": False, "words": "盘上不够。"}})
        self.assertIn("装不下的（加授权没有用）", shown)
        self.assertIn("盘上不够。", shown)
        self.assertNotIn("", page.run(points))

    def test_what_cannot_be_read_stops_the_signature(self) -> None:
        """关键的缺了、样子不对：说哪一项读不出来，写了上限也签不了；不关键的只说，不挡。"""
        page, start, fine = self.page, "document.querySelector('[data-k=start]').disabled", self.desk.fit
        self.open("#/new", "document.querySelector('.priceline.total')")
        page.run("(() => { const e = document.querySelector('[data-k=cap]'); e.value = '250000'; e.dispatchEvent(new Event('input')); })()")
        page.wait(f"!{start}")
        for key, bad, name in (("blocked", ["通书"], "装不下的步"), ("short_of_money", [{"words": "x"}], "授权占不占得住"), ("space", {"words": "够"}, "盘上够不够"), ("blocked", None, "装不下的步")):
            with self.subTest(key=key, bad=bad):
                self.assertIn(f"“{name}”这一项读不出来，弄清以前不能签", self.fit({**fine, key: bad}))
                time.sleep(0.2)
                self.assertTrue(page.run(start))
        self.assertIn("“书更密时的风险”这一项读不出来。", self.fit({**fine, "risky": [{"words": "x"}], "largest": None}))
        page.wait(f"!{start}")
        self.assertEqual([x for x in self.desk.asked if x["action"] == "sign"], [])
        self.assertEqual(page.troubles, [])


class TestTheMoneyIsSaidAsItIs(pages.PageCase):
    def test_what_is_known_and_what_is_not(self) -> None:
        """已记价和补算分开；不足一分照写；几种币不相加；没价的不写成零；停在哪里、差多少说清。"""
        name, page = "钱不够", self.page
        b = self.desk.books[name]
        money = {"known": False, "currencies": {"USD": {"recorded": "18.653076", "backfilled": "0.6038", "held": "0.004", "unknown_items": 2, "expect": ["8.69", "14.79"], "total": ["27.94", "34.05"]},
                                               "CNY": {"recorded": "3", "backfilled": "0", "held": "0", "unknown_items": 2, "expect": None, "total": None}}, "unpriced": 2, "no_split": 0, "words": "来处。"}
        account = {**b["account"], "uncertain": 50, "money": money, "next": {"tokens": 105_378, "input": 40_000, "output": 65_378, "label": "翻译", "model": "jia/see-1", "money": "2.036", "currency": "USD"},
                   "guard": {"on": True, "cap": "30", "currency": "USD"}, "tariffs": [{"model": "jia/see-1", "label": "甲家中转", "host": "h", "unit": "每百万 Token", "currency": "USD", "prices": {"input": "4", "output": "20"}, "names": NAMES, "conditions": "标准", "checked": "2026-12-25", "source": "价目页", "missing": ["缓存读"]}],
                   "stop": {"kind": "token", "words": "Token 上限不够再发下一件", "done": "已经办好 129 件：照录 38", "short_tokens": 79_999, "short_money": None, "can_continue": False, "needs": ["Token 上限至少加到 1,680,000"], "resign": True, "kept": "已经办好的都留用"}}
        with mock.patch.dict(b, account=account):
            self.book(name, "document.querySelector('[data-key=cost]')")
            cost = page.run("document.querySelector('[data-key=cost]').innerText")
            for words in ("$19.26", "其中发出时就有价的 $18.65", "补算的 $0.60", "¥3.00", "不到 $0.01（$0.004）", "2 件", "不等于没花钱", "$8.69 到 $14.79", "$27.94 到 $34.05", "说不出", "$30.00", "$2.04", "105,378 Token", "不是平台账单，也不是实扣", "几种币各算各的，没有相加"):
                self.assertIn(words, cost)
            self.assertNotIn("22.26", cost)
            self.assertIn("不含没定价的 2 件，实际会更多", cost)
            stop = page.run("document.querySelector('[data-key=stop]').innerText")
            for words in ("停在 Token 上限", "已经办好 129 件", "79,999 Token", "至少加到 1,680,000", "先前的同意不会自动延续"):
                self.assertIn(words, stop)
        none = {**account, "money": {"known": False, "currencies": {}, "unpriced": 13, "no_split": 0, "words": ""}, "guard": None, "next": None, "stop": {**account["stop"], "kind": "money", "short_tokens": None, "short_money": "1.5"}}
        with mock.patch.dict(b, account=none, pulse={**b["pulse"], "seen": 9}):
            page.wait("document.querySelector('[data-key=stop]')?.innerText.includes('停在金额保护')", 20)
            cost = page.run("document.querySelector('[data-key=cost]').innerText")
            self.assertIn("金额说不出", cost)
            self.assertIn("没有开", cost)
            self.assertNotRegex(cost, r"\$0(?!\.)")
        self.assertEqual(page.troubles, [])

    def test_a_guard_is_read_price_by_price_and_asked_twice(self) -> None:
        """开保护：默认不开；五档价核过才签得了；解除再问一遍；开不了的写原因。"""
        page, real, now = self.page, self.desk.ask, {"m": guard()}

        def ask(want: dict) -> dict:
            got = real(want)
            if want["what"] == "deal":
                told = want.get("money")
                got["money"] = {**now["m"], **({"on": told["on"], "asked": told["cap"], "will_be": told["cap"] or None, "left": "10"} if told else {})}
                got["stops"]["成书"].update(now.get("book", {}))
            return got

        sign = "document.querySelector('[data-k=sign]').disabled"
        with mock.patch.object(self.desk, "ask", ask):
            self.book("等着看", "document.querySelector('[data-k=sign]:not(:disabled)')")
            self.assertFalse(page.run("document.querySelector('[data-k=deal-money-on]').checked"))
            self.assertIn("不是平台账单的硬上限", self.shown())
            page.run("document.querySelector('[data-k=deal-money-on]').click()")
            page.run("(() => { const e = document.querySelector('[data-k=deal-money-cap]'); e.value = '30'; e.dispatchEvent(new Event('input')); })()")
            page.wait("document.querySelector('[data-k=deal-money-read]')")
            for words in ("缓存写（五分钟）", "缓存写（一小时）", "先前有 13 件发出时没有记全价"):
                self.assertIn(words, self.shown())
            time.sleep(0.8)
            self.assertTrue(page.run(sign))
            page.run("document.querySelector('[data-k=deal-money-read]').click()")
            page.wait(f"!{sign}")
            self.press("同意按这张单办到成书")
            self.assertEqual(self.sent("sign")[0]["money"], {"on": True, "cap": "30"})
            kept = self.desk.drafts["等着看", "deal"]["fields"]
            self.assertEqual({k: v for k, v in kept.items() if k.startswith("money")}, {"money_on": True, "money_cap": "30"})  # 勾“核过了”不存

            self.desk.asked.clear()
            self.desk.drafts.clear()
            now["m"] = guard(on=True, now=True, granted="30", will_be="30")
            self.open("#/", "document.querySelector('.books')")
            self.book("等着看", f"document.querySelector('[data-k=sign]') && !{sign}")
            page.run("document.querySelector('[data-k=deal-money-on]').click()")
            page.wait(f"!{sign}")
            self.press("同意按这张单办到成书")
            page.wait("document.querySelector('dialog.ask').open")
            self.assertIn("解除金额保护", page.run("document.querySelector('dialog.ask').innerText"))
            page.run("document.querySelector('dialog.ask .no').click()")
            self.assertEqual(self.sent("sign"), [])

            # 勾了没写金额、写得比已花的低、写了逗号：按不下去，屏幕说为什么
            self.desk.drafts.clear()
            now["m"] = guard()
            self.open("#/", "document.querySelector('.books')")
            self.book("等着看", f"document.querySelector('[data-k=sign]') && !{sign}")
            page.run("document.querySelector('[data-k=deal-money-on]').click()")
            for cap, says in (("", "先写金额保护的累计金额"), ("0.5", "金额不能低于已经花掉和占着的 $0.6038"), ("1,000", "不带逗号")):
                with self.subTest(cap):
                    page.run(f"(() => {{ const e = document.querySelector('[data-k=deal-money-cap]'); e.value = '{cap}'; e.dispatchEvent(new Event('input')); }})()")
                    page.wait(f"document.querySelector('main').innerText.includes('{says}')")
                    time.sleep(0.8)
                    self.assertTrue(page.run(sign) and page.run("document.querySelector('[data-k=sign-names]').disabled"))

            # 只有一个停点不能签：那一只按不下去，另一只照样能点
            self.desk.drafts.clear()
            now["m"], now["book"] = guard(), {"can_sign": False, "why_not": ["这一段剩的钱放不下"]}
            self.open("#/", "document.querySelector('.books')")
            self.book("等着看", "document.querySelector('[data-k=sign-names]') && !document.querySelector('[data-k=sign-names]').disabled")
            self.assertTrue(page.run(sign))
            self.assertIn("这一段剩的钱放不下", page.run("document.querySelector('.to.first').innerText"))
            del now["book"]

            self.desk.drafts.clear()
            now["m"] = guard(can=False, why_not=["api.example-relay.test 的 see-1 暂不支持金额保护"], prices=[])
            self.open("#/", "document.querySelector('.books')")
            self.book("等着看", f"document.querySelector('[data-k=sign]') && !{sign}")
            self.assertTrue(page.run("document.querySelector('[data-k=deal-money-on]').disabled"))
            self.assertIn("暂不支持金额保护", self.shown())
        self.assertEqual(page.troubles, [])


class TestSignedWithEyesOpen(pages.PageCase):
    def test_the_strip_never_hides_what_it_costs(self) -> None:
        """第一屏的签字条写明这一步多少钱、上限、保护开没开；矮窗口里照录的价、中文样稿的勾和价、金额保护都露在它上面，签字钮也看得见。"""
        page, real = self.page, self.desk.ask
        self.desk.ask = lambda want: {**real(want), "money": guard(on=True, will_be="15") if want.get("money", {}).get("on") else guard()} if want["what"] == "opening_deal" else real(want)
        box = "((x) => { const r = x.getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom)]; })(document.querySelector('{}'))".replace
        spots = {name: box("{}", css) for name, css in {"照录的价": ".price .priceline:nth-of-type(1) .cost", "样稿的勾": "[data-k=try-translate]", "样稿的价": ".price .priceline:nth-of-type(2) .cost", "金额保护": "[data-k=open-money-on]"}.items()}
        for width, height in ((1366, 699), (1633, 945)):  # 1366×768 的真窗口，去掉边框剩 699
            page.size(width, height)
            self.open("#/", "document.querySelector('.books')")
            self.open("#/new", "document.querySelector('.signline.whole')")
            strip, start = (page.run(box("{}", css)) for css in (".payfoot", "[data-k=start]"))
            with self.subTest(size=(width, height)):
                for name, where in spots.items():
                    top, bottom = page.run(where)
                    self.assertTrue(0 <= top and bottom <= strip[0], (name, top, bottom, strip))
                self.assertLessEqual(start[1], height)
                said = page.run("document.querySelector('.payfoot').innerText")
                self.assertLess(said.index("这一步，到试读为止"), said.index("整本粗估"))
                self.assertRegex(said, r"金额保护\s*没有开")
        # 都填上、还差一勾，签字条最高的时候，矮窗口里保护的勾和金额仍露着
        page.size(1366, 699)
        page.run("(() => { document.querySelector('[data-k=open-money-on]').click(); document.querySelector('[data-k=try-translate]').click(); for (const [k, v] of [['open-money-cap', '15'], ['cap', '420K']]) { const e = document.querySelector(`[data-k=${k}]`); e.value = v; e.dispatchEvent(new Event('input')); } })()")
        page.wait("document.querySelector('.payfoot').innerText.includes('$15.00') && document.querySelector('.payfoot').innerText.includes('先核过再勾上')")
        time.sleep(0.8)
        strip = page.run(box("{}", ".payfoot"))
        for css in ("[data-k=try-translate]", "[data-k=open-money-on]", "[data-k=open-money-cap]"):
            self.assertLessEqual(page.run(box("{}", css))[1], strip[0], (css, strip))
        self.assertEqual(page.troubles, [])

    def test_a_key_not_looked_for_is_said_on_every_sheet(self) -> None:
        """重开程序以后没查过钥匙：第二张单子、试译、报价都事先写明，就地能查，查到以前按不下去，原因写在钮旁边。"""
        page, real, do, state = self.page, self.desk.ask, self.desk.do, {"held": False}
        plan = {"default": "anthropic/claude-opus-5-6", "processes": {}, "second": ""}

        def ask(want: dict) -> dict:
            got = real(want)
            if want["what"] == "connections" and state["held"]:
                got["connections"][1] |= {"key_state": "manager", "ready": True, "next": []}
            if want["what"] == "deal":
                got["plan"] = plan
            return got

        def press(want: dict) -> dict:
            if want["action"] == "check_key":
                state["held"] = want["connection"] == "anthropic"
                return {}
            return do(want)

        books_ = {name: {**self.desk.books[name], "plan": plan} for name in ("等着看", "等报价")}
        with mock.patch.object(self.desk, "ask", ask), mock.patch.object(self.desk, "do", press), mock.patch.dict(self.desk.books, books_):
            for name, buttons in (("等着看", ("sign", "sign-names", "try-go")), ("等报价", ("accept-quote",))):
                state["held"] = False
                self.book(name, "document.querySelector('.decide') && document.querySelector('[data-k=check_key-anthropic]')")
                time.sleep(0.5)
                for one in buttons:
                    self.assertTrue(page.run(f"document.querySelector('[data-k={one}]').disabled"), one)
                self.assertIn("还没有确认本机有“Anthropic 官方”的钥匙", page.run(f"document.querySelector('[data-k={buttons[0]}]').closest('.to, section').innerText"))
                self.assertIn("尚未检查这条连接", self.shown())
                page.run("[...document.querySelectorAll('[data-k=check_key-anthropic]')].pop().click()")
                if name == "等着看":
                    page.wait("!document.querySelector('[data-k=sign]').disabled")
                else:
                    page.wait("!document.querySelector('main').innerText.includes('还没有确认本机有')")
        self.assertEqual(page.troubles, [])

    def test_a_book_left_without_a_window_can_go_on(self) -> None:
        """办着的时候程序没了，重开：继续办理摆在前面，点得着；加够钱以后的那张卡不再说钱不够。"""
        page, b = self.page, self.desk.books["岛屿志"]
        left = {**b, "working": False, "waiting": {}, "jobs": [], "state": "没有窗口在办", "can": {**b["can"], "go_on": True, "stop": True}}
        with mock.patch.dict(self.desk.books, {"岛屿志": left}):
            self.book("岛屿志", "document.querySelector('[data-k=go-on]')")
            self.assertEqual(page.run("[...document.querySelectorAll('.nowdoing > .acts button')].map((x) => x.dataset.k)"), ["go-on", "stop"])
            self.assertNotIn("停发后继续", self.shown())
            self.press("继续办理")
            self.assertEqual(len(self.sent("go_on")), 1)
        stop = {"kind": "money", "words": "金额保护剩的钱不够再发下一件", "done": "已经办好 31 件", "short_tokens": None, "short_money": None, "can_continue": True, "needs": [], "resign": True, "kept": ""}
        halted = {**left, "halted": True, "state": "停着，原因：金额保护剩的钱不够再发下一件", "can": {"go_on": True, "stop": False, "read": False, "new_web": False}, "account": {
            **b["account"], "stop": stop, "guard": {"on": True, "cap": "10", "currency": "USD"}, "next": None, "money": {"known": True, "currencies": {"USD": {"recorded": "0.78", "backfilled": "0", "held": "0", "expect": None, "total": None}}, "unpriced": 0, "no_split": 0, "words": ""}}}
        with mock.patch.dict(self.desk.books, {"岛屿志": halted}):
            page.wait("document.querySelector('[data-key=stop]')")
            shown = self.shown()
            for words in ("加够了，可以接着办", "金额保护是 $10.00，够发下一件", "$0.78", "等你点头才开译"):
                self.assertIn(words, shown)
            for words in ("剩的钱不够", "就接着开译", "才接着开译"):
                self.assertNotIn(words, shown)
        self.assertEqual(page.troubles, [])


class TestEverySheetAsksAgain(pages.PageCase):
    """价变过以后，凡是会花钱的单子都要核过新价才点得下去，核过才把金额带上去。"""

    def test_trial_and_redo_and_a_finished_book(self) -> None:
        page, real = self.page, self.desk.ask
        stale = guard(on=True, now=True, resign=True, granted="30", will_be="30", left="-0.007", why_not=["价、型号或者要补算的件和签金额保护的时候不一样了"])

        def ask(want: dict) -> dict:
            if want["what"] == "redo_annex":
                return {"annex": "AI 注", "words": "重办预计再用 12K Token。", "token": None, "money": stale}
            if want["what"] == "money_guard":
                return {**stale, "token": None}
            got = real(want)
            if want["what"] == "trial":
                got["offer"] |= {"money": stale, "can": False} if not want.get("money") else {"money": {**stale, "resign": False, "why_not": []}}
            return got

        go = "document.querySelector('[data-k=try-go]').disabled"
        with mock.patch.object(self.desk, "ask", ask):
            self.book("等着看", "document.querySelector('[data-k=try-go]')")
            self.assertTrue(page.run(go))
            self.assertIn("已经超出 不到 $0.01（$0.007）", self.shown())
            self.assertIn("缓存写（一小时）", page.run("document.querySelector('[data-key=sample]').innerText"))
            page.run("document.querySelector('[data-k=try-money-read]').click()")
            page.wait(f"!{go}")
            page.run("document.querySelector('[data-k=try-go]').click()")
            self.assertEqual(self.sent("try_translate")[0]["money"], {"on": True, "cap": "30"})

            # 报价单上选重读：要再发哪几页图，点同意以前先说
            with mock.patch.object(self.desk, "ask", lambda want: {**ask(want), "goes_out": {"words": "会把页图发出去：照录、核对第 5 页"} if want.get("gaps") == "重读" else None} if want["what"] == "deal" else ask(want)):
                self.book("等报价", "document.querySelector('[data-k=gaps-重读]')")
                self.assertNotIn("会发出去的页图", self.shown())
                page.run("document.querySelector('[data-k=gaps-重读]').click()")
                page.wait("document.querySelector('main').innerText.includes('会把页图发出去：照录、核对第 5 页')")

            # 办完的书：开着保护、停在钱上，改的那一块在，点了到得了
            done = self.desk.books["海湾里的灯"]
            stop = {"kind": "money", "words": "金额保护剩的不够再发下一件", "done": "", "short_tokens": None, "short_money": "0.8", "can_continue": False, "needs": ["金额保护至少加到 1.27 USD"], "resign": True, "kept": ""}
            money = {"known": True, "currencies": {}, "unpriced": 0, "no_split": 0, "odd": 1, "words": ""}
            with mock.patch.dict(done, halted=True, state="停着，原因：金额保护剩的不够", can={**done["can"], "go_on": True}, account={**done["account"], "money": money, "next": None, "stop": stop, "guard": {"on": True, "cap": "30", "currency": "USD"}},
                                 lacking=[{"what": "AI 注", "state": "失败", "done": 0, "total": 1, "words": "AI 注没有办成", "can_redo": True}]):
                self.book("海湾里的灯", "document.querySelector('[data-k=to-guard]')")
                self.assertIn("有 1 件的计费方式和标准的不一样", page.run("document.querySelector('[data-key=cost]').innerText"))
                self.press("重新补办AI 注")
                page.wait("document.querySelector('[data-key=redo-sheet]')")
                self.assertIn("先在“开、改、解除金额保护”里", self.shown())
                self.assertFalse(page.run("Boolean(document.querySelector('[data-k=redo-go]'))"))
                page.run("document.querySelector('[data-k=to-guard]').click()")
                page.wait("document.querySelector('[data-k=guard-panel]').open && document.querySelector('[data-k=guard-money-read]')")
        self.assertEqual(page.troubles, [])


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestANewServiceIsPricedAgain(books.MoneyBook):
    def test_the_new_price_is_read_before_the_change(self) -> None:
        """开着保护停下，涨了价再去换服务：单子上摆着新的五档价，没核过按不下去；核过了带着金额去签，锁的是新价。"""
        ask = {**self.pick(), "folder": "书", "cap": "9M", "trial_pages": "1-2", "money": {"on": True, "cap": "0.5"}}
        self.desk.do({"action": "sign", "sheet": "opening", "token": self.desk.ask({"what": "opening_deal", **ask})["token"], **ask})
        self.assertEqual(self.code, 3, self.said)
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        connections.set_rates(books.OPUS, {**books.hand.PRICE, "input": "8"})
        page, asked, do = Browser(self.addCleanup, self.desk).page, [], self.desk.do
        page.size(1366, 900)
        page.run(f"location.hash = '#/book/{quote('书')}'")
        page.wait("document.querySelector('[data-k=replan]')", 60)
        time.sleep(0.45)
        page.run("document.querySelector('[data-k=replan]').click()")
        page.wait("document.querySelector('[data-k=replan-money-read]')", 60)
        shown = page.run("document.querySelector('[data-key=replan]').innerText")
        for words in ("和签 $0.50 那时不一样了", "缓存写（五分钟）", "金额保护要锁定的五档价，先核过再勾上"):
            self.assertIn(words, shown)
        self.assertNotIn("[object", shown)
        self.assertTrue(page.run("document.querySelector('[data-k=replan-go]').disabled"))
        page.run("document.querySelector('[data-k=replan-money-read]').click()")
        page.wait("!document.querySelector('[data-k=replan-go]').disabled", 60)
        self.assertEqual(self.locked(), books.hand.PRICE["input"])
        with mock.patch.object(self.desk, "do", lambda want: (asked.append(want), do(want))[1]):
            time.sleep(0.45)
            page.run("document.querySelector('[data-k=replan-go]').click()")
            page.wait("!document.querySelector('[data-key=replan]')", 90)
        (sent,) = [x for x in asked if x["action"] == "accept_replan"]
        self.assertEqual((sent["money"], self.locked()), ({"on": True, "cap": "0.5"}, "8"))
        page.call("Page.navigate", url="about:blank")

    def locked(self) -> str:
        return self.facts(lambda s: money_guard.current(s)["rates"][books.OPUS]["input"])


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestTheGuardFromThePage(books.MoneyBook):
    """官方地址换成本机离线服务，所以命令都在本进程里跑（TwoSignatures.start），不另起进程。"""

    def test_turned_on_raised_lowered_and_let_go(self) -> None:
        picked = mock.patch.object(native_windows, "ask_child", lambda kind, *extra: {"path": str(self.pdf)})
        fits = mock.patch.object(capacity, "forecast", FORECAST)
        for patcher in (picked, fits):
            patcher.start()
            self.addCleanup(patcher.stop)
        page = Browser(self.addCleanup, self.desk).page
        page.size(1366, 900)
        at = '[data-k="{}"]'.format

        def ready(name: str, seconds: float = 60) -> None:
            page.wait(f"document.querySelector('{at(name)}') && !document.querySelector('{at(name)}').disabled", seconds)

        def click(name: str) -> None:
            ready(name)
            time.sleep(0.45)
            page.run(f"document.querySelector('{at(name)}').click()")

        def put(name: str, value: str) -> None:
            ready(name)
            page.run(f"(() => {{ const e = document.querySelector('{at(name)}'); e.value = '{value}'; for (const k of ['input', 'change']) e.dispatchEvent(new Event(k, {{bubbles: true}})); }})()")

        def words(selector: str) -> str:
            return page.run(f"document.querySelector('{selector}')?.innerText || ''")

        def yes(says: str) -> None:
            page.wait("document.querySelector('dialog.ask').open")
            self.assertIn(says, words("dialog.ask"))
            page.run("document.querySelector('dialog.ask .yes').click()")

        def signed() -> tuple:
            return tuple((self.look("money_guard")[k]) for k in ("now", "granted"))

        # 开：默认不开；五档价没核过签不了
        page.run("location.hash = '#/new'")
        click("pick")
        for name, value in (("plan-default", books.OPUS), ("trial", "1-2"), ("cap", "9M"), ("folder", "书")):
            put(name, value)
        ready("start")
        self.assertFalse(page.run(f"document.querySelector('{at('open-money-on')}').checked"))
        click("open-money-on")
        put("open-money-cap", "0.5")
        page.wait(f"document.querySelector('{at('open-money-read')}')", 60)
        self.assertIn("缓存写（一小时）", words(".guard"))
        self.assertTrue(page.run(f"document.querySelector('{at('start')}').disabled"))
        click("open-money-read")
        click("start")

        # 五角只够前几件：停在钱上，说清还差多少
        page.wait("document.querySelector('[data-key=stop]')", 90)
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        sent = len(self.service.received)
        self.assertGreater(sent, 0)
        self.assertEqual(signed(), (True, "0.5"))
        for said in ("停在金额保护", "金额还差", "金额保护至少加到"):
            self.assertIn(said, words("[data-key=stop]"))
        self.assertIn("$0.50", words("[data-key=cost]"))

        # 改高：另问一遍；改完一件也不发，点继续才发
        click("to-guard")
        put("guard-money-cap", "20")
        page.wait(f"document.querySelector('{at('guard-money-read')}')", 30)
        click("guard-money-read")
        click("guard-go")
        yes("提高到 $20.00")
        page.wait("document.querySelector('[data-key=cost]').innerText.includes('$20.00')", 30)
        self.assertEqual((signed(), len(self.service.received)), ((True, "20"), sent))
        click("go-on")

        # 改低：在单子上改，同一张一起签
        ready("sign-names", 90)
        self.assertTrue(page.run(f"document.querySelector('{at('deal-money-on')}').checked"))
        self.assertEqual(page.run("[...document.querySelectorAll('.threesums b')].filter((x) => x.innerText.includes('$')).length"), 3)  # 填了价，三段都先写钱
        self.assertEqual(page.run("[...document.querySelectorAll('.opts .cost')].filter((x) => x.innerText.includes('多用约 $')).length"), 2)
        put("deal-money-cap", "15")
        page.wait(f"document.querySelector('{at('deal-money-read')}')", 30)
        click("deal-money-read")
        click("sign-names")
        ready("quote-money-on", 90)
        self.assertEqual(signed(), (True, "15"))

        # 解除：先不，就什么都没有动；点了才解除，接着只剩 Token 管着
        sent = len(self.service.received)
        click("quote-money-on")
        click("accept-quote")
        page.wait("document.querySelector('dialog.ask').open")
        page.run("document.querySelector('dialog.ask .no').click()")
        self.assertEqual((signed(), len(self.service.received)), ((True, "15"), sent))
        click("accept-quote")
        yes("解除金额保护")
        page.wait("document.querySelector('[data-key=cost]')?.innerText.includes('没有开')", 120)
        self.assertEqual(signed()[0], False)
        self.assertGreater(len(self.service.received), sent)
        page.run("[...document.querySelectorAll('.parts button')].find((x) => x.textContent === '书情和历史').click()")
        page.wait("document.querySelector('[data-key=history] table')", 30)
        did = page.run("[...document.querySelectorAll('[data-key=history] table')].find((x) => x.innerText.includes('累计最多花')).innerText")
        for one in ("开", "改高", "$20.00", "改低", "$15.00", "解除", "不再拦"):  # 办理史里签过几次都在
            self.assertIn(one, did)
        self.assertEqual([x for x in page.troubles if "409" not in x], [])
        page.call("Page.navigate", url="about:blank")


if __name__ == "__main__":
    unittest.main()
