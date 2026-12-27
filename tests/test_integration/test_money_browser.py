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
from tests.w_desk import HOST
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


class MoneyPage(pages.PageCase):
    def block(self, key: str) -> str:
        return self.page.run(f"document.querySelector('[data-key={key}]')?.innerText || ''")

    def agree(self, *says: str) -> str:
        """发送确认：写着这几句才点得下去；交回框里的全文。"""
        self.page.wait("document.querySelector('dialog.ask').open")
        said = self.page.run("document.querySelector('dialog.ask').innerText")
        for words in says:
            self.assertIn(words, said)
        self.page.run("document.querySelector('dialog.ask .yes').click()")
        return said

    def fresh(self, name: str, ready: str) -> None:
        """丢掉草稿，从书房重新打开这一本。"""
        self.desk.asked.clear()
        self.desk.drafts.clear()
        self.open("#/", "document.querySelector('.books')")
        self.book(name, ready)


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
        self.assertIn("文字比估计更密时", self.fit(dense))
        self.assertEqual(page.run(points), ["通书", "定名"])
        short = {**poor(), "space": SPACE}
        self.assertGreater(len(short["short_of_money"]), 5)
        self.assertIn("上限不够的（提高上限就能继续）", self.fit(short))
        self.assertEqual(page.run(points), short["short_of_money"])
        shown = self.fit({**capacity.by_pages(PLAN, 1500), "space": {"ok": False, "words": "盘上不够。"}})
        self.assertIn("装不下的（提高上限没有用）", shown)
        self.assertIn("盘上不够。", shown)
        self.assertNotIn("", page.run(points))

    def test_what_cannot_be_read_stops_the_signature(self) -> None:
        """关键的缺了、样子不对：说哪一项读不出来，写了上限也签不了；不关键的只说，不挡。"""
        page, start, fine = self.page, "document.querySelector('[data-k=start]').disabled", self.desk.fit
        self.open("#/new", "document.querySelector('.priceline.total')")
        page.run("(() => { const e = document.querySelector('[data-k=cap]'); e.value = '250000'; e.dispatchEvent(new Event('input')); })()")
        page.wait(f"!{start}")
        for key, bad, name in (("blocked", ["通书"], "装不下的步"), ("short_of_money", [{"words": "x"}], "上限够不够"), ("space", {"words": "够"}, "磁盘空间"), ("blocked", None, "装不下的步")):
            with self.subTest(key=key, bad=bad):
                self.assertIn(f"“{name}”这一项读不出来，暂时不能确认", self.fit({**fine, key: bad}))
                time.sleep(0.2)
                self.assertTrue(page.run(start))
        self.assertIn("“文字更密时的风险”这一项读不出来。", self.fit({**fine, "risky": [{"words": "x"}], "largest": None}))
        page.wait(f"!{start}")
        self.assertEqual([x for x in self.desk.asked if x["action"] == "sign"], [])
        self.assertEqual(page.troubles, [])


class TestTheMoneyIsSaidAsItIs(MoneyPage):
    def test_what_is_known_and_what_is_not(self) -> None:
        """已记价和补算分开；不足一分照写；几种币不相加；没价的不写成零；停在哪里、差多少说清。"""
        name, page = "钱不够", self.page
        b = self.desk.books[name]
        money = {"known": False, "currencies": {"USD": {"recorded": "18.653076", "backfilled": "0.6038", "held": "0.004", "unknown_items": 2, "expect": ["8.69", "14.79"], "total": ["27.94", "34.05"]},
                                               "CNY": {"recorded": "3", "backfilled": "0", "held": "0", "unknown_items": 2, "expect": None, "total": None}}, "unpriced": 2, "no_split": 0, "words": "来处。"}
        account = {**b["account"], "uncertain": 50, "money": money, "next": {"tokens": 105_378, "input": 40_000, "output": 65_378, "label": "翻译", "model": "jia/see-1", "money": "2.036", "currency": "USD"},
                   "guard": {"on": True, "cap": "30", "currency": "USD"}, "tariffs": [{"model": "jia/see-1", "label": "甲家中转", "host": "h", "unit": "每百万 Token", "currency": "USD", "prices": {"input": "4", "output": "20"}, "names": NAMES, "conditions": "标准", "checked": "2026-12-25", "source": "价目页", "missing": ["缓存读"]}],
                   "stop": {"kind": "token", "words": "Token 上限不够再发下一件", "done": "已经办好 129 件：照录 38", "short_tokens": 79_999, "short_money": None, "can_continue": False, "needs": ["Token 上限至少加到 1,680,000"], "resign": True, "kept": "已完成的都沿用"}}
        real, now = self.desk.ask, {"m": guard(on=True, now=True, granted="30", will_be="30", left="10.7")}
        self.desk.ask = lambda want: copy.deepcopy({**now["m"], "token": None}) if want["what"] == "money_guard" else real(want)
        with mock.patch.dict(b, account=account):
            self.book(name, "document.querySelector('[data-key=cost]')")
            cost = self.block("cost")
            # 总额在前；缺价的写“至少”，不给上头那一端，免得当成封顶
            self.assertEqual(sorted(("预计总费用（含预留）", "已用费用估算", "未结清预留", "后续费用估算"), key=cost.index), ["预计总费用（含预留）", "已用费用估算", "未结清预留", "后续费用估算"])
            for words in ("2 项请求缺少费率", "不等于没有产生费用", "至少 $27.94", "至少 $19.26", "其中发送时有费率的 $18.65", "补算的 $0.60", "至少 ¥3.00", "至少 $0.004", "$8.69–$14.79", "无法给出", "$2.04", "约105.38K Token",
                          "实际扣费以服务商账单为准", "预留不代表已扣费", "不同币种分别列出，没有相加", "在途 0 Token，结果不明 50 Token"):
                self.assertIn(words, cost)
            for wrong in ("22.26", "$34.05"):
                self.assertNotIn(wrong, cost)
            self.assertIn("不含 2 项缺少费率的请求，实际会更多", cost)
            self.assertIn("105,378", page.run("document.querySelector('[data-k=cost-exact]').textContent"))  # 原整数在“精确数值”里
            self.assertIn("已启用 · $30.00", self.block("guard"))
            stop = self.block("stop")
            for words in ("停在 Token 上限", "已经办好 129 件", "约80K Token", "至少加到 1,680,000", "先前的确认不会延续"):
                self.assertIn(words, stop)
            self.assertIn("79,999", page.run("document.querySelector('[data-k=stop-exact]').textContent"))
        none = {**account, "money": {"known": False, "currencies": {}, "unpriced": 13, "no_split": 0, "words": ""}, "guard": None, "next": None, "stop": {**account["stop"], "kind": "money", "short_tokens": None, "short_money": "1.5"}}
        with mock.patch.dict(b, account=none, pulse={**b["pulse"], "seen": 9}):
            now["m"] = guard()
            page.wait("document.querySelector('[data-key=stop]')?.innerText.includes('停在金额保护')", 20)
            cost = self.block("cost")
            self.assertIn("13 项请求缺少费率，费用未知", cost)
            self.assertRegex(cost, r"已用费用估算[^$]*无法给出")
            self.assertRegex(cost, r"预计总费用（含预留）[^$]*无法给出")
            self.assertIn("未启用", self.block("guard"))
            self.assertNotRegex(cost, r"\$0(?!\.)")
        self.assertEqual(page.troubles, [])

    def test_every_obstacle_has_somewhere_to_go(self) -> None:
        """启用不了：一条原因一个去处。缺价的停在那个型号要填的那一格，换模型的停在更换的地方，没有就地办法的照实说；后台没有分条的，原因照样列出来。"""
        name, page, real = "钱不够", self.page, self.desk.ask
        b, says = self.desk.books[name], ("see-1 还没有填齐：缺缓存写（一小时）价", "see-2 不支持金额保护", "先前有一件的用量超过了发送前计算的最高数")
        blocks = [{"kind": "missing_price", "model": "jia/see-1", "lacking": ["cache_write_1h"], "words": says[0], "fix": "price"}, {"kind": "unsupported", "model": "jia/see-2", "lacking": [], "words": says[1], "fix": "model"},
                  {"kind": "ceiling", "model": None, "lacking": [], "words": says[2], "fix": None}]
        now = {"m": guard(can=False, why_not=list(says), blocks=blocks, prices=[])}
        self.desk.ask = lambda want: copy.deepcopy({**now["m"], "token": None}) if want["what"] == "money_guard" else real(want)
        money = {"known": True, "currencies": {"USD": {"recorded": "0.6", "backfilled": "0", "held": "0", "expect": None, "total": None}}, "unpriced": 0, "no_split": 0, "odd": 0, "expect_why": "", "words": "来处。"}
        rows = "[...document.querySelectorAll('[data-key=guard] .fix li')].map((x) => [x.innerText, x.querySelector('button')?.textContent || ''])"
        with mock.patch.dict(b, account={**b["account"], "money": money, "next": None, "stop": None, "guard": None, "tariffs": []}):
            self.book(name, "document.querySelector('[data-key=guard] .fix')")
            got = page.run(rows)
            self.assertEqual([x[1] for x in got], ["补全费率", "更换模型", ""])
            for (text, _), words in zip(got, says):
                self.assertIn(words, text)
            self.assertIn("不能在这里解决", got[2][0])
            self.assertIn("启用前需解决 3 项", self.block("guard"))
            self.assertTrue(page.run("document.querySelector('[data-k=guard-go]').disabled"))
            time.sleep(0.45)
            page.run("document.querySelectorAll('[data-key=guard] .fix button')[1].click()")
            page.wait("document.activeElement?.dataset.k === 'replan'")
            page.run("document.querySelectorAll('[data-key=guard] .fix button')[0].click()")
            page.wait("document.activeElement?.dataset.k === 'jia/see-1-cache_write_1h'")
            self.assertEqual(page.run("location.hash"), "#/connect")
            self.assertTrue(page.run("document.activeElement.closest('details').open"))
            now["m"] = guard(can=False, why_not=list(says), prices=[])
            self.open("#/", "document.querySelector('.books')")
            self.book(name, "document.querySelector('[data-key=guard]')?.innerText.includes('启用前需解决 3 项')")
            for words in says:
                self.assertIn(words, self.block("guard"))
        self.assertEqual(self.desk.asked, [])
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
            self.assertIn("不是服务商账单的上限", self.shown())
            page.run("document.querySelector('[data-k=deal-money-on]').click()")
            page.run("(() => { const e = document.querySelector('[data-k=deal-money-cap]'); e.value = '30'; e.dispatchEvent(new Event('input')); })()")
            page.wait("document.querySelector('[data-k=deal-money-read]')")
            for words in ("缓存写（五分钟）", "缓存写（一小时）", "先前有 13 件发送时费率不全"):
                self.assertIn(words, self.shown())
            time.sleep(0.8)
            self.assertTrue(page.run(sign))
            page.run("document.querySelector('[data-k=deal-money-read]').click()")
            page.wait(f"!{sign}")
            self.press("同意按这张报价办到成书")
            self.agree("确认翻译整书")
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
            self.press("同意按这张报价办到成书")
            page.wait("document.querySelector('dialog.ask').open")
            self.assertIn("解除金额保护", page.run("document.querySelector('dialog.ask').innerText"))
            self.assertTrue(page.run("document.querySelector('dialog.ask .yes').matches('.again')"))
            page.run("document.querySelector('dialog.ask .no').click()")
            self.assertEqual(self.sent("sign"), [])

            # 勾了没写金额、写得比已花的低、写了逗号：按不下去，屏幕说为什么
            self.desk.drafts.clear()
            now["m"] = guard()
            self.open("#/", "document.querySelector('.books')")
            self.book("等着看", f"document.querySelector('[data-k=sign]') && !{sign}")
            page.run("document.querySelector('[data-k=deal-money-on]').click()")
            for cap, says in (("", "请填写金额保护的累计金额"), ("0.5", "金额不能低于已用和预留合计的 $0.6038"), ("1,000", "不带逗号")):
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
            self.assertIn("不支持金额保护", self.shown())
        self.assertEqual(page.troubles, [])


class TestSignedWithEyesOpen(MoneyPage):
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
                self.assertRegex(said, r"金额保护\s*未启用")
        # 都填上、还差一勾，签字条最高的时候，矮窗口里保护的勾和金额仍露着
        page.size(1366, 699)
        page.run("(() => { document.querySelector('[data-k=open-money-on]').click(); document.querySelector('[data-k=try-translate]').click(); for (const [k, v] of [['open-money-cap', '15'], ['cap', '420K']]) { const e = document.querySelector(`[data-k=${k}]`); e.value = v; e.dispatchEvent(new Event('input')); } })()")
        page.wait("document.querySelector('.payfoot').innerText.includes('$15.00') && document.querySelector('.payfoot').innerText.includes('五档费率并勾选')")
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
                self.assertRegex(page.run(f"document.querySelector('[data-k={buttons[0]}]').closest('.to, section').innerText"), "还没有确认本机有“Anthropic 官方”的.{0,5}(钥匙|密钥)")
                self.assertIn("尚未检查这条连接", self.shown())
                page.run("[...document.querySelectorAll('[data-k=check_key-anthropic]')].pop().click()")
                if name == "等着看":
                    page.wait("!document.querySelector('[data-k=sign]').disabled")
                else:
                    page.wait("!document.querySelector('main').innerText.includes('还没有确认本机有')")
        self.assertEqual(page.troubles, [])

    def test_a_book_left_without_a_window_can_go_on(self) -> None:
        """办着的时候程序没了，重开：继续摆在前面，点得着，先看清单再发；加够钱以后的那张卡不再说钱不够。"""
        page, b, real = self.page, self.desk.books["岛屿志"], self.desk.ask
        going = {"ordinary": [{"order": "tl_5", "process": "translate", "label": "翻译", "units": ["U0005"], "model": "jia/see-1", "hold": 20_454, "money": None, "currency": None}], "reissue": [], "counts": {"ordinary": 1, "reissue": 0},
                 "waiting": [], "hold": 20_454, "left": 800_000, "cap": 1_240_000, "may_run_short": False, "money": {}, "money_unknown": 1, "old_reserved": 0, "later": 0, "later_new": None, "blocked": "", "token": "0123456789ab", "words": "这次会发普通任务 1 件。"}
        self.desk.ask = lambda want: copy.deepcopy(going) if want["what"] == "go_on_list" else {**guard(on=True, now=True, granted="10", will_be="10", left="9.22"), "token": None} if want["what"] == "money_guard" else real(want)
        left = {**b, "working": False, "waiting": {}, "jobs": [], "state": "没有窗口在办", "can": {**b["can"], "go_on": True, "stop": True}}
        with mock.patch.dict(self.desk.books, {"岛屿志": left}):
            self.book("岛屿志", "document.querySelector('[data-k=go-on]')")
            self.assertEqual(page.run("[...document.querySelectorAll('.nowdoing > .acts button')].map((x) => x.dataset.k)"), ["go-on", "stop"])
            self.assertNotIn("停发后继续", self.shown())
            self.press("查看继续清单")
            self.agree("将发送 1 项")
            self.assertEqual([x["list"] for x in self.sent("go_on")], ["0123456789ab"])
        stop = {"kind": "money", "words": "金额保护剩的钱不够再发下一件", "done": "已经办好 31 件", "short_tokens": None, "short_money": None, "can_continue": True, "needs": [], "resign": True, "kept": ""}
        halted = {**left, "halted": True, "state": "停着，原因：金额保护剩的钱不够再发下一件", "can": {"go_on": True, "stop": False, "read": False, "new_web": False}, "account": {
            **b["account"], "stop": stop, "guard": {"on": True, "cap": "10", "currency": "USD"}, "next": {"tokens": 20_454, "input": 18_000, "output": 2_454, "label": "翻译", "model": "jia/see-1", "money": "0.12", "currency": "USD"}, "money": {"known": True, "currencies": {"USD": {"recorded": "0.78", "backfilled": "0", "held": "0", "expect": None, "total": None}}, "unpriced": 0, "no_split": 0, "words": ""}}}
        with mock.patch.dict(self.desk.books, {"岛屿志": halted}):
            page.wait("document.querySelector('[data-key=stop]')")
            shown = self.shown()
            for words in ("额度已够，可以继续", "金额保护是 $10.00，够发送下一项", "$0.78", "确认以后才开译"):
                self.assertIn(words, shown)
            for words in ("剩的钱不够", "就接着开译", "才接着开译"):
                self.assertNotIn(words, shown)
        self.assertEqual(page.troubles, [])


PICKED = {"default": "jia/see-1", "processes": {}, "second": ""}
OUTLOOK = {"on": False, "can": True, "choice": None, "ttl": "5m", "off": [{"model": "jia/see-1", "why": "你还没有选用"}], "saving": [{"currency": "USD", "worst": "-1.975047", "best": "7.304001"}],
           "steps": [{"step": "照录", "process": "transcribe", "model": "jia/see-1", "count": [300, 300], "prefix_tokens": 1881, "able": True, "why": "", "worst": "-0.5643", "best": "2.1082248", "currency": "USD"}],
           "assume": ["同一步的说明逐字相同，五分钟内再次发送才能命中", "正常命中按同时发送 4 件计算，头几件各写入一次", "没有实际命中的记录，不计入预计，也不减少上限的占用"]}


def advised(process: str, label: str, images: bool, **more) -> dict:
    """一道工序的建议，照 model_advice 的样子。"""
    return {"process": process, "label": label, "images": images, "sends": "页图和文字" if images else "只有文字", "current": "jia/see-1", "host": HOST, "advice": "keep", "suggest": None, "words": "保留现选：没有凭据更硬的可换",
            "basis": ["逐字照录", "现选：别的真书跑过，这本没有试过"], "confidence": "低", "in_sheet": True, "cost": {"low": "0.27", "high": "0.30", "currency": "USD", "lacking": []}, "cache": False, "alternatives": [], "ruled_out": [], **more}


class TestWhatIsChosenIsWhatIsSent(MoneyPage):
    """选型和缓存都由读者点；改了就作废旧数，重算回来以前签不了；交上去的就是看过的那一张。"""

    def setUp(self) -> None:
        super().setUp()
        real, self.now = self.desk.ask, {"cost": {}}
        other = {"model": "openai/gpt-5.4", "host": "official-two.test", "evidence": "只有说明，没有真跑过", "cost": {"low": None, "high": None, "currency": None, "lacking": ["输出"]}, "against": None, "risk": ["只有说明，没有真跑过，这本书又有难的或者说不准的页", "书会多发到一家"]}
        rows = [advised("transcribe", "照录", True, advice="change", suggest="openai/gpt-5.4", words="可以换成 openai/gpt-5.4", alternatives=[other]), advised("translate", "翻译", False)]
        advice = {"rows": rows, "second": {"current": None, "unsure": 0, "words": "现在没有要用它的地方，空着就好"}, "words": [], "limits": ["质量没有打分"], "version": "v",
                  "traits": {"groups": {"清楚": [1, 2], "难": [3, 4, 7], "说不准": [], "字少": []}, "unknown": ["分不分栏，程序看不出"], "mixed": True, "trial": {}, "words": ""},
                  "changed": [{"process": "transcribe", "label": "照录", "before": {"advice": "keep", "suggest": None, "confidence": "低"}, "after": {"advice": "change", "suggest": "openai/gpt-5.4", "confidence": "低"}, "why": ["第 3、4 页漏注"], "against": None}]}

        def ask(want: dict) -> dict:
            got = real(want)
            if want["what"] == "deal":
                plan = want.get("plan") or PICKED
                use = plan.get("cache") or "on"
                now = {r["process"]: plan["processes"].get(r["process"], plan["default"]) for r in rows}
                got |= {"plan": {k: plan[k] for k in PICKED}, "cache": {**OUTLOOK, "on": use == "on", "choice": use}, "advice": {**copy.deepcopy(advice), "rows": [{**r, "current": now[r["process"]]} for r in copy.deepcopy(rows)]}}
                for stop in got["stops"].values():
                    stop["cost"] |= self.now["cost"]
            return got

        self.desk.ask = ask

    SIGN = "document.querySelector('[data-k=sign]:not(:disabled)')"

    def test_nothing_is_chosen_for_the_reader(self) -> None:
        """建议摆着不改选；缓存默认勾着，写明是估计；照原样签，派单里两样都没有，由后台照默认定。"""
        page = self.page
        self.book("等着看", self.SIGN)
        table = page.run("document.querySelector('.advice').innerText")
        for words in ("照录", "采用", "第 3、4 页漏注", "没有真跑过", "无法比较", "缺少输出费率", "页图和文字将改发给 official-two.test", "试读前的建议：保持当前选择"):
            self.assertIn(words, table)
        shown = self.shown()
        for words in ("试读后，1 道工序的建议有变化", "难页：第 3-4、7 页", "全部未命中", "约多花 $1.98", "约少花 $7.30", *OUTLOOK["assume"], "都是估计", "不减少 Token 上限的占用"):
            self.assertIn(words, shown)
        self.assertNotIn("已验证", shown)
        self.assertIn("资料不足，保持当前选择", page.run("document.querySelector('[data-k=deal-advice-rest]').textContent"))
        self.assertEqual(page.run("['deal-advice-transcribe', 'deal-advice-translate', 'plan-default'].map((k) => document.querySelector(`[data-k=${k}]`).value)"), ["jia/see-1"] * 3)
        self.assertTrue(page.run("document.querySelector('[data-k=deal-cache-on]').checked"))
        self.press("同意按这张报价办到成书")
        self.agree("请求数", "接收方", "占整本", "中间不再停下确认", "不能撤回")
        (asked,) = self.sent("sign")
        self.assertNotIn("plan", asked)
        self.assertEqual(page.troubles, [])

    def test_a_changed_choice_voids_the_old_sheet(self) -> None:
        """换了型号、去掉缓存：旧数当场换成“计算中”，签不了；重算回来交的是新码，派单里正是读者点的那几样。"""
        page = self.page
        self.book("等着看", self.SIGN)
        was = self.desk.ask({"what": "deal", "book": "等着看"})["stops"]["成书"]["token"]
        page.run("(() => { const e = document.querySelector('[data-k=deal-advice-transcribe]'); e.value = 'jia/see-2'; e.dispatchEvent(new Event('change', { bubbles: true })); })()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        card = page.run("document.querySelector('.to.first').innerText")
        self.assertIn("计算中", card)
        self.assertIn("计算完成前不能确认", card)
        self.assertNotIn("$", card)
        page.wait(self.SIGN)
        self.assertEqual(page.run("document.querySelector('[data-k=plan-transcribe]').value"), "jia/see-2")  # 两处是同一个选择
        page.run("document.querySelector('[data-k=deal-cache-on]').click()")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        page.wait(self.SIGN)
        self.press("同意按这张报价办到成书")
        self.agree("确认翻译整书")
        (asked,) = self.sent("sign")
        self.assertEqual(asked["plan"], {"default": "jia/see-1", "processes": {"transcribe": "jia/see-2"}, "second": "", "cache": "off"})
        said = {k: v for k, v in asked.items() if k not in ("action", "sheet", "stop", "token", "draft_rev")}
        self.assertEqual(asked["token"], self.desk.ask({"what": "deal", **said})["stops"]["成书"]["token"])
        self.assertNotEqual(asked["token"], was)
        self.assertEqual(page.troubles, [])

    def test_a_missing_price_is_said_before_sending(self) -> None:
        """没填费率也能只按 Token 同意，可是单子上和确认框里都写明费用未知、缺哪一样；取消就什么都不发。"""
        page = self.page
        self.now["cost"] = {"money": {"known": False, "complete": False, "words": "没填 jia/see-1 的输出价，算不出总钱数", "lacking": [], "by_model": [], "totals": {}}}
        self.book("等着看", self.SIGN)
        self.assertIn("费用未知：", page.run("document.querySelector('.to.first').innerText"))
        self.press("同意按这张报价办到成书")
        page.wait("document.querySelector('dialog.ask').open")
        self.assertEqual(page.run("document.activeElement.textContent"), "取消")
        said = page.run("document.querySelector('dialog.ask').innerText")
        self.assertRegex(said, r"费用\s*费用未知：没填 .*输出价")
        self.assertNotIn("$", said)
        page.run("document.querySelector('dialog.ask .no').click()")
        time.sleep(0.3)
        self.assertEqual(self.desk.asked, [])
        self.press("同意按这张报价办到成书")
        self.agree("费用未知")
        self.assertEqual(len(self.sent("sign")), 1)
        self.assertEqual(page.troubles, [])


class TestEverySheetAsksAgain(MoneyPage):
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
            self.assertIn("已超出 不到 $0.01（$0.007）", self.shown())
            self.assertIn("缓存写（一小时）", page.run("document.querySelector('[data-key=sample]').innerText"))
            page.run("document.querySelector('[data-k=try-money-read]').click()")
            page.wait(f"!{go}")
            page.run("document.querySelector('[data-k=try-go]').click()")
            self.agree("接收方", "停止后")
            self.assertEqual(self.sent("try_translate")[0]["money"], {"on": True, "cap": "30"})

            # 报价单上选重读：要再发哪几页图，点同意以前先说
            with mock.patch.object(self.desk, "ask", lambda want: {**ask(want), "goes_out": {"words": "会把页图发出去：照录、核对第 5 页"} if want.get("gaps") == "重读" else None} if want["what"] == "deal" else ask(want)):
                self.book("等报价", "document.querySelector('[data-k=gaps-重读]')")
                self.assertNotIn("会发送的页图", self.shown())
                page.run("document.querySelector('[data-k=gaps-重读]').click()")
                page.wait("document.querySelector('main').innerText.includes('会把页图发出去：照录、核对第 5 页')")

            # 办完的书：开着保护、停在钱上，改的那一块在，点了到得了
            done = self.desk.books["海湾里的灯"]
            stop = {"kind": "money", "words": "金额保护剩的不够再发下一件", "done": "", "short_tokens": None, "short_money": "0.8", "can_continue": False, "needs": ["金额保护至少加到 1.27 USD"], "resign": True, "kept": ""}
            money = {"known": True, "currencies": {}, "unpriced": 0, "no_split": 0, "odd": 1, "words": ""}
            with mock.patch.dict(done, halted=True, state="停着，原因：金额保护剩的不够", can={**done["can"], "go_on": True}, account={**done["account"], "money": money, "next": None, "stop": stop, "guard": {"on": True, "cap": "30", "currency": "USD"}},
                                 lacking=[{"what": "AI 注", "state": "失败", "done": 0, "total": 1, "words": "AI 注没有办成", "can_redo": True}]):
                self.book("海湾里的灯", "document.querySelector('[data-k=to-guard]')")
                self.assertIn("有 1 件的计费方式与标准不同", page.run("document.querySelector('[data-key=cost]').innerText"))
                page.wait("document.querySelector('[data-k=\"redo-AI 注\"]')")
                page.run("document.querySelector('[data-k=\"redo-AI 注\"]').click()")
                page.wait("document.querySelector('[data-key=redo-sheet]')")
                self.assertIn("先在“金额保护”里", self.shown())
                self.assertFalse(page.run("Boolean(document.querySelector('[data-k=redo-go]'))"))
                page.run("document.querySelector('[data-k=to-guard]').click()")
                page.wait("document.activeElement?.dataset.k === 'guard-panel' && document.querySelector('[data-k=guard-panel] [data-k=guard-money-read]')")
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
        for words in ("和确认 $0.50 时不同", "缓存写（五分钟）", "请核对金额保护要锁定的五档费率并勾选"):
            self.assertIn(words, shown)
        self.assertNotIn("[object", shown)
        self.assertTrue(page.run("document.querySelector('[data-k=replan-go]').disabled"))
        page.run("document.querySelector('[data-k=replan-money-read]').click()")
        page.wait("!document.querySelector('[data-k=replan-go]').disabled", 60)
        self.assertEqual(self.locked(), books.hand.PRICE["input"])
        with mock.patch.object(self.desk, "do", lambda want: (asked.append(want), do(want))[1]):
            time.sleep(0.45)
            page.run("document.querySelector('[data-k=replan-go]').click()")
            page.wait("document.querySelector('dialog.ask').open")
            self.assertEqual([x for x in asked if x["action"] == "accept_replan"], [])
            time.sleep(0.5)
            page.run("document.querySelector('dialog.ask .yes').click()")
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
            page.wait(f"document.querySelector('dialog.ask').open && document.querySelector('dialog.ask').innerText.includes('{says}')")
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
        yes("接收方")

        # 五角只够前几件：停在钱上，说清还差多少
        page.wait("document.querySelector('[data-key=stop]')", 90)
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        sent = len(self.service.received)
        self.assertGreater(sent, 0)
        self.assertEqual(signed(), (True, "0.5"))
        for said in ("停在金额保护", "金额还差", "金额保护至少加到"):
            self.assertIn(said, words("[data-key=stop]"))
        self.assertIn("已启用 · $0.50", words("[data-key=guard]"))

        # 改高：另问一遍；改完一件也不发，点继续才发
        click("to-guard")
        put("guard-money-cap", "20")
        page.wait(f"document.querySelector('{at('guard-money-read')}')", 30)
        click("guard-money-read")
        click("guard-go")
        yes("提高到 $20.00")
        page.wait("document.querySelector('[data-key=guard] .state')?.innerText.includes('$20.00')", 30)
        self.assertEqual((signed(), len(self.service.received)), ((True, "20"), sent))
        click("go-on")
        yes("确认发送")

        # 改低：在单子上改，同一张一起签
        ready("deal-way-now", 90)
        click("deal-way-now")
        ready("sign-names", 90)
        self.assertTrue(page.run(f"document.querySelector('{at('deal-money-on')}').checked"))
        self.assertEqual(page.run("[...document.querySelectorAll('.threesums b')].filter((x) => x.innerText.includes('$')).length"), 3)  # 填了价，三段都先写钱
        self.assertEqual(page.run("[...document.querySelectorAll('.opts .cost')].filter((x) => x.innerText.includes('多用约 $')).length"), 2)
        put("deal-money-cap", "15")
        page.wait(f"document.querySelector('{at('deal-money-read')}')", 30)
        click("deal-money-read")
        click("sign-names")
        yes("确认办到定名")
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
        yes("确认开译")
        # 往下办的时候保护那一块写着未启用；这本很薄，页面来看以前就整本办完了的，那一块按规矩不再摆
        page.wait("document.querySelector('[data-key=guard] .state')?.innerText.includes('未启用') || /^(已完成|正文已)/.test(document.querySelector('.headline')?.innerText || '')", 120)
        self.assertEqual(signed()[0], False)
        end = time.monotonic() + 60
        while len(self.service.received) <= sent and time.monotonic() < end:
            time.sleep(0.05)
        self.assertGreater(len(self.service.received), sent)
        page.run("[...document.querySelectorAll('.parts button')].find((x) => x.textContent === '书籍信息与历史').click()")
        page.wait("document.querySelector('[data-key=history] table')", 30)
        did = page.run("[...document.querySelectorAll('[data-key=history] table')].find((x) => x.innerText.includes('改高')).innerText")
        for one in ("开", "改高", "$20.00", "改低", "$15.00", "解除", "不再限制"):  # 办理史里签过几次都在
            self.assertIn(one, did)
        self.assertEqual([x for x in page.troubles if "409" not in x], [])
        page.call("Page.navigate", url="about:blank")


if __name__ == "__main__":
    unittest.main()
