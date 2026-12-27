"""没签字的草稿从真页面走：112 页的合成书，办 9-104、不要 AI 注、留导读、改书名，怎样走开都还在，签下的就是屏幕上的。

真工作台、真命令、本机离线服务、无头 Edge。上限压到不够发下一件，所以签了也只记委托、一件不多发。预计两条共 40 秒。
第一屏的改选、缓存、写错的上限、TXT 两种读法、模型服务和中文样稿用替身后台（tests/w_desk）：看页面交来的是什么，一件不发。
"""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock
from urllib.parse import quote

from tests import f_book_runs as f
from tests.h_long_book import make
from tests.test_integration.test_api_book import ApiBookCase
from tests.test_integration.test_reader_browser import EDGE, Browser
from tests.test_integration.test_workbench_browser import PageCase
from xinyiju import connections, native_windows, storage, workbench

MINE = {"deal-pages": "9-104", "deal-notes": False, "deal-guide": True, "deal-title": "柏林样书"}
READY = "document.querySelector('[data-k=sign]') && !document.querySelector('[data-k=sign]').disabled"


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class DraftBrowser(ApiBookCase):
    book = make(112)

    def setUp(self) -> None:
        super().setUp()
        picked = mock.patch.object(native_windows, "ask_child", lambda kind, *extra: {"path": str(self.pdf)})
        picked.start()
        self.addCleanup(picked.stop)
        self.desks: list[workbench.Desk] = []
        self.addCleanup(self.quiet)
        self.desk, self.page = self.window()

    def quiet(self) -> None:
        for job in (j for desk in self.desks for jobs in desk.jobs.values() for j in jobs):
            job.process.wait(60)
        time.sleep(0.3)

    def window(self) -> tuple[workbench.Desk, object]:
        """重新起一次工作台，开一个浏览器：和关掉程序再打开一样，内存里什么都不留。"""
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        self.desks.append(desk)
        page = Browser(self.addCleanup, desk).page
        page.size(1366, 900)
        return desk, page

    def put(self, name: str, value, page=None) -> None:
        page = page or self.page
        found = f"document.querySelector('[data-k=\"{name}\"]')"
        page.wait(found, 60)
        page.run(f"(() => {{ const e = {found}, v = {json.dumps(value)}; if (e.type === 'checkbox') {{ if (e.checked !== v) e.click(); return; }} e.value = v; for (const k of ['input', 'change']) e.dispatchEvent(new Event(k, {{bubbles: true}})); }})()")

    def click(self, name: str, page=None) -> None:
        page = page or self.page
        page.wait(f"document.querySelector('[data-k=\"{name}\"]') && !document.querySelector('[data-k=\"{name}\"]').disabled", 60)
        time.sleep(0.45)  # 刚换上来的钮，头四百毫秒不算数
        page.run(f"document.querySelector('[data-k=\"{name}\"]').click()")

    def agree(self, *says: str) -> None:
        """发送确认：框里写着这几句才点下去。"""
        self.page.wait("document.querySelector('dialog.ask').open")
        said = self.words("dialog.ask")
        for words in (*says, "接收方", "内容", "新增预留", "费用", "授权范围", "不能撤回"):
            self.assertIn(words, said)
        self.page.run("document.querySelector('dialog.ask .yes').click()")

    def shown(self, page=None, names=MINE) -> dict:
        return (page or self.page).run(f"Object.fromEntries({json.dumps(list(names))}.map((k) => {{ const e = document.querySelector(`[data-k=\"${{k}}\"]`); return [k, e.type === 'checkbox' ? e.checked : e.value]; }}))")

    def words(self, selector: str = "main", page=None) -> str:
        return (page or self.page).run(f"document.querySelector({json.dumps(selector)})?.innerText || ''")

    def state(self, wanted: str, page=None) -> None:
        (page or self.page).wait(f"document.querySelector('[data-k=draft-state]')?.dataset.mode === '{wanted}'", 20)

    def to(self, where: str, ready: str, page=None) -> None:
        page = page or self.page
        page.run(f"location.hash = {json.dumps(where)}")
        page.wait(ready, 60)

    def to_book(self, page=None, ready: str = READY) -> None:
        self.to(f"#/book/{quote(self.name)}", ready, page)

    def tried(self) -> None:
        """第一屏选好、签掉、试读办完，停在第二次点头。"""
        self.to("#/new", "document.querySelector('[data-k=pick]')")
        self.click("pick")
        self.put("plan-default", self.ref["甲家"])
        self.put("trial", "30-31")
        self.put("cap", "3M")
        self.click("start")
        self.assertEqual(self.heard, [])  # 只是打开确认框，还一件没发
        self.agree("确认发送试读", "照录、核对第 30、31 页", "只到试读结束", "累计上限 3M Token")
        self.page.wait("document.querySelector('[data-k=deal-way-now]')", 90)
        self.assertFalse(self.page.run(READY))  # 办理方式不预先选中，没选以前签不了
        self.click("deal-way-now")
        self.page.wait(READY, 60)
        self.name = next(iter(self.desk.jobs))
        self.sent = len(self.heard)


class TestTheDealIsWhatTheScreenSays(DraftBrowser):
    def test_every_way_of_leaving_and_the_signature(self) -> None:
        self.tried()
        page = self.page
        self.assertEqual(self.shown()["deal-pages"], "1-112")
        for name, value in MINE.items():
            self.put(name, value)
        self.state("clean")

        # 去服务页再回来；换书架再回来；刚改完立刻刷新
        self.to("#/connect", "document.querySelector('.keyline')")
        self.to_book()
        self.assertEqual(self.shown(), MINE)
        self.assertIn("接着上次没有确认的", self.words(".draft"))
        other = self.root / "另一架"
        other.mkdir()
        self.to("#/", "document.querySelector('.books')")
        for place in (other, self.shelf):
            with mock.patch.object(workbench, "pick", return_value=place):
                self.desk.do({"action": "switch_shelf"})
        self.to_book()
        self.assertEqual(self.shown(), MINE)
        self.put("deal-title", "柏林样书二")
        page.call("Page.reload")
        page.wait("document.querySelector('[data-k=deal-title]')?.value === '柏林样书二'", 60)
        self.put("deal-title", MINE["deal-title"])
        page.wait(READY, 60)
        self.state("clean")

        # 晚到的旧单子不盖新的：先问的那一次回得慢
        asked, real = [], workbench.Desk.ask

        def slow(desk, ask):
            got = real(desk, ask)
            if ask.get("what") == "deal":
                asked.append(ask["pages"])
                if ask["pages"] == "9-50":
                    time.sleep(1.5)
            return got

        with mock.patch.object(workbench.Desk, "ask", slow):
            self.put("deal-pages", "9-50")
            end = time.monotonic() + 20
            while "9-50" not in asked and time.monotonic() < end:
                time.sleep(0.02)
            self.put("deal-pages", "9-104")
            page.wait(READY, 30)
            time.sleep(1.6)
        self.assertEqual(asked[-2:], ["9-50", "9-104"])
        self.assertTrue(page.run(READY))
        self.assertNotIn("9-50", self.words(".draft"))

        # 写不进盘：明说，留着现场，签不了；要走开先问；能写了再存一次
        with mock.patch.object(storage.os, "replace", side_effect=OSError(28, "盘满了")):
            self.put("deal-title", "没存上的")
            self.state("failed")
            self.assertFalse(page.run(READY))
            self.assertIn("没有保存成功", self.words(".draft"))
            page.run("location.hash = '#/connect'")
            page.wait("document.querySelector('dialog.ask').open")
            page.run("document.querySelector('dialog.ask .no').click()")
            page.wait("location.hash.startsWith('#/book/')")
            self.assertEqual(self.shown()["deal-title"], "没存上的")
        self.click("draft-retry")
        self.state("clean")

        # 另一个窗口先改了：两边都摆出来，选了才算
        desk, second = self.window()
        self.to_book(second)
        self.put("deal-title", "那边改的", second)
        self.state("clean", second)
        self.put("deal-title", MINE["deal-title"])
        self.state("clash")
        self.assertIn("那边改的", self.words(".draft"))
        self.assertFalse(page.run(READY))
        self.click("draft-mine")
        page.wait(READY, 60)
        self.put("deal-pages", "1-20", second)
        self.state("clash", second)
        self.click("draft-theirs", second)
        second.wait(READY, 60)
        self.assertEqual(self.shown(second), MINE)

        # 恢复默认先列出来，可以不恢复；恢复了只动这一张
        self.click("draft-reset", second)
        self.assertIn("9-104", self.words(".draft .inset", second))
        self.click("draft-reset-no", second)
        self.assertEqual(self.shown(second), MINE)
        self.assertEqual(len(self.heard), self.sent)

        # 换型号的说明：先前选的照样摆着，要重新确认
        self.put("deal-pages", "9-104", second)
        cid, model = self.ref["甲家"].split("/")
        self.put("plan-default", f"{cid}/{model}", second)
        self.state("clean", second)
        base = next(c for c in connections.listed() if c["id"] == cid)
        connections.save("甲家", base["protocol"], base["base"], [{**{k: base["models"][0][k] for k in ("name", "sees_images", "context_tokens", "image_tokens")}, "max_output_tokens": 60_000}], cid)
        second.call("Page.navigate", url="about:blank")
        page.call("Page.navigate", url="about:blank")  # 窗口直接没了，不是从页面里走开

        # 重新起一次：接着最近存好的
        self.desk, self.page = self.window()
        page = self.page
        self.to_book(ready="document.querySelector('[data-k=draft-confirm]')")
        self.assertEqual(self.shown(), MINE)
        self.assertIn("资料在保存草稿以后改过", self.words(".draft"))
        self.assertFalse(page.run(READY))
        self.click("draft-confirm")
        page.wait(READY, 60)

        # 签以前改了价：旧码不认，草稿还在，回来看得见哪里变了
        spent = f.rows(self.shelf / self.name, "SELECT SUM(COALESCE(actual_cost_micros, reserved_max_cost_micros)) FROM send_attempts")[0][0]
        self.put("sheet-cap", str(spent + 2000))
        page.wait(READY, 60)
        self.state("clean")
        connections.set_rates(self.ref["甲家"], {"input": "4", "output": "20", "cache_read": "0.4", "cache_write": "5"})
        self.click("sign")
        self.agree("确认翻译整书")
        page.wait("document.querySelector('[data-key=said]')", 60)
        self.assertIn("报价已经变化", self.words("[data-key=said]"))
        page.call("Page.reload")
        page.wait(READY, 60)
        self.assertEqual(self.shown(), MINE)
        self.assertIn("变了：", self.words(".draft"))

        # 连点两下只办一次；屏幕、交上去的、书里记下的三者一致，一件不多发
        done, do = [], workbench.Desk.do
        with mock.patch.object(workbench.Desk, "do", lambda desk, ask: (ask.get("action") == "sign" and done.append(ask), do(desk, ask))[1]):
            time.sleep(0.45)
            page.run("(() => { const e = document.querySelector('[data-k=sign]'); e.click(); e.click(); })()")
            page.wait("document.querySelector('dialog.ask').open")
            self.assertEqual(done, [])  # 打开确认框不等于同意
            page.run("(() => { const e = document.querySelector('dialog.ask .yes'); e.click(); e.click(); })()")
            page.wait("document.querySelector('main').innerText.includes('已停止发送')", 60)
        (asked,) = done
        self.assertEqual((asked["pages"], asked["notes"], asked["guide"], asked["title"], asked["stop"], asked["caps"]["成书"]), ("9-104", False, True, "柏林样书", "成书", str(spent + 2000)))
        made = json.loads(f.rows(self.shelf / self.name, "SELECT content_json FROM artifact_versions WHERE artifact_kind = 'commission' ORDER BY version_id DESC LIMIT 1")[0][0])
        self.assertEqual(made["pages"], [f"p{n}" for n in range(9, 105)])
        self.assertEqual((made["token"], made["cap_micros"], made["basis"]["书名"]), (asked["token"], spent + 2000, "柏林样书"))
        self.assertEqual({k: made["choices"]["贯通"]["选项"][k] for k in ("AI 注", "导读")}, {"AI 注": False, "导读": True})
        self.assertEqual(len(self.heard), self.sent)
        left = self.desk.ask({"what": "draft", "stage": "deal", "book": self.name, "book_id": made["basis"]["书号"]})
        self.assertIsNone(left["fields"])  # 用掉的就是签的这一版
        self.assertIn("Token 上限至少加到", self.words("[data-key=stop]"))
        self.assertEqual([x for x in page.troubles if "409" not in x], [])


class TestTheFirstScreen(DraftBrowser):
    def test_what_was_filled_in_comes_back(self) -> None:
        """第一屏：走开、关掉重开、重新选同一份，填的都在；换一份不串；先收进书房再打开也接着摆。"""
        mine = {"pages": "9-104", "trial": "30-31", "title": "柏林样书", "cap": "3M", "try-translate": True}
        page = self.page
        self.to("#/new", "document.querySelector('[data-k=pick]')")
        self.click("pick")
        self.put("plan-default", self.ref["甲家"])
        for name, value in mine.items():
            self.put(name, value)
        self.assertFalse(page.run("Boolean(document.querySelector('[data-key=encoding], [data-k=reread]'))"))  # 平常的文件不问读法
        start = "document.querySelector('[data-k=start]') && !document.querySelector('[data-k=start]').disabled"
        page.wait(start, 60)
        said = self.words(".price")  # 点同意以前，屏幕上就写着会把哪几页发出去；手写的预期，不从后台抄
        for words in ("识书先看第 9、10 页", "翻 6 页", "照录、核对第 30、31 页", "另看第 29、32 页，只看，不抄不译"):
            self.assertIn(words, said)
        self.put("trial", "30-")  # 写到一半的照样存着，不替他改回去，也签不了
        self.state("clean")
        self.to("#/connect", "document.querySelector('.keyline')")
        self.to("#/new", "document.querySelector('[data-k=trial]')?.value === '30-'")
        self.assertFalse(page.run(start))
        self.assertIn("试读的页要写成", self.words(".payfoot"))
        self.assertIn("试读的页要写成", self.words("[data-key=one]"))  # 写错的那一格下面也说，不自己消失
        self.put("trial", "30-31")
        page.wait(start, 60)
        self.state("clean")

        same = self.pdf.read_bytes()
        self.pdf.write_bytes(make(20).pdf)
        self.click("pick")
        page.wait("document.querySelector('main').innerText.includes('共 20 页') || document.querySelector('.facts').innerText.includes('20 页')", 60)
        self.assertEqual(self.shown(names=("pages", "title", "cap")), {"pages": "", "title": "", "cap": ""})

        self.pdf.write_bytes(same)
        self.desk, self.page = self.window()
        page = self.page
        self.to("#/new", "document.querySelector('[data-k=pick]')")
        self.click("pick")
        page.wait("document.querySelector('[data-k=pages]')?.value === '9-104'", 60)
        page.wait("document.querySelector('.priceline.total')", 60)
        self.assertEqual(self.shown(names=mine), mine)
        self.assertEqual(page.run("document.querySelector('[data-k=plan-default]').value"), self.ref["甲家"])
        page.wait("!document.querySelector('[data-k=hold]').disabled", 20)
        page.wait("document.querySelector('.signline.whole')", 20)
        self.click("hold")
        page.wait("document.querySelector('[data-key=sheet] [data-k=try-translate]')", 60)
        self.assertEqual(self.shown(names=mine), mine)
        self.assertIn("先收进书房以前你在第一屏填的", self.words(".draft"))
        self.assertEqual(self.heard, [])


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class FirstPage(PageCase):
    """替身后台的第一屏。priced 记下每回问价带着什么。"""

    START = "document.querySelector('[data-k=start]:not(:disabled)')"

    def setUp(self) -> None:
        super().setUp()
        real, self.priced = self.desk.ask, []

        def ask(want: dict) -> dict:
            if want["what"] == "opening_deal":
                self.priced.append(want)
            return real(want)

        self.desk.ask = ask

    def at(self, name: str) -> str:
        return f"document.querySelector('[data-k=\"{name}\"]')"

    def value(self, name: str) -> str:
        return self.page.run(f"{self.at(name)}.value")

    def put(self, name: str, value: str) -> None:
        self.page.run(f"(() => {{ const e = {self.at(name)}; e.value = {json.dumps(value)}; for (const k of ['input', 'change']) e.dispatchEvent(new Event(k, {{ bubbles: true }})); }})()")

    def click(self, name: str) -> None:
        self.page.wait(self.at(name))
        self.page.run(f"{self.at(name)}.click()")

    def box(self) -> str:
        self.page.wait("document.querySelector('dialog.ask').open")
        return self.page.run("document.querySelector('dialog.ask').innerText")

    def answer(self, which: str) -> None:
        self.page.run(f"document.querySelector('dialog.ask .{which}').click()")
        self.page.wait("!document.querySelector('dialog.ask').open")

    def told_wrong(self, name: str) -> str:
        """这一格下面写着的错。"""
        return self.page.run(f"document.querySelector('.wrong[data-for=\"{name}\"]')?.innerText || ''")

    def kept(self) -> dict:
        """最近存下的第一屏草稿。"""
        self.page.wait("document.querySelector('[data-k=draft-state]')?.dataset.mode === 'clean'")
        return next(x["fields"] for (_, stage), x in self.desk.drafts.items() if stage == "opening" and x["fields"])

    def token(self, asked: dict) -> str:
        """照这几样重问一次，后台给的码。"""
        return self.desk.ask({**{k: v for k, v in asked.items() if k not in ("action", "sheet", "token", "draft_rev")}, "what": "opening_deal"})["token"]

    def new(self) -> None:
        self.open("#/new", "document.querySelector('.signline.whole')")
        self.put("cap", "800K")
        self.page.wait(self.START)


class TestChoosingBeforeTheFirstPayment(FirstPage):
    def test_nothing_is_chosen_for_the_reader(self) -> None:
        """建议摆着不改选；缓存默认勾着、写明是估计，读者没动过派单里就没有这一项，由后台照默认定；确认框写全，取消了一件不发，确认的正是看过的那一张。"""
        page = self.page
        self.new()
        two = page.run("document.querySelector('[data-key=two]').innerText")  # 建议和缓存都在确认以前
        for words in ("采用", "费用差", "缓存（估计）", "都是估计"):
            self.assertIn(words, two)
        self.assertTrue(page.run("document.querySelector('[data-k=open-cache-on]').checked"))
        self.assertIn("这张报价会用", two)
        self.assertEqual(self.priced[-1]["plan"], {"default": "jia/see-1", "processes": {}, "second": ""})
        self.click("start")
        said = self.box()
        for words in ("确认发送试读", "请求数", "甲家", "新增预留", "费用", "未知。", "没填", "只到试读结束", "累计上限 800K Token", "不会发送", "不能撤回"):
            self.assertIn(words, said)
        self.assertEqual(page.run("document.activeElement.textContent"), "取消")
        self.answer("no")
        self.assertEqual(self.sent("sign"), [])
        page.wait(self.START)
        self.click("start")
        self.box()
        self.answer("yes")
        (asked,) = self.sent("sign")
        self.assertNotIn("cache", asked["plan"])
        self.assertEqual((asked["sheet"], asked["cap"], asked["token"]), ("opening", "800000", self.token(asked)))
        self.assertEqual(page.troubles, [])

    def test_a_changed_choice_voids_the_old_sheet_and_the_draft_keeps_it(self) -> None:
        """点“采用”、改选、去掉缓存：旧数当场作废，算好以前按不下去；草稿存得回，交上去的是新码。"""
        page, off, cache = self.page, "document.querySelector('[data-k=start]').disabled", "document.querySelector('[data-k=open-cache-on]')"
        self.new()
        old = self.token(self.priced[-1])
        page.run("document.querySelector('[data-k=open-advice-take-transcribe]').click()")
        self.assertTrue(page.run(off))
        foot = page.run("document.querySelector('.payfoot').innerText")
        self.assertIn("计算完成前不能确认", foot)
        self.assertNotIn("整本粗估", foot)
        page.wait("document.querySelector('.signline.whole')")
        self.assertEqual(self.priced[-1]["plan"]["processes"], {"transcribe": "gemini/gemini-3"})
        self.assertEqual(self.value("plan-transcribe"), "gemini/gemini-3")  # 两处是同一个选择
        self.assertTrue(page.run(off))  # 换过去的那一家没有能用的密钥，先不许确认
        self.assertIn("API 密钥", page.run("document.querySelector('.payfoot').innerText"))
        self.put("open-advice-transcribe", "jia/see-2")
        self.assertTrue(page.run(off))
        page.wait(self.START)
        page.run(f"{cache}.click()")
        self.assertTrue(page.run(off))
        page.wait(self.START)
        plan = {"default": "jia/see-1", "processes": {"transcribe": "jia/see-2"}, "second": "", "cache": "off"}
        self.assertEqual(self.priced[-1]["plan"], plan)
        self.assertEqual(self.kept()["plan"], plan)

        self.open("#/connect", "document.querySelector('.keyline')")
        self.open("#/new", self.START)
        self.assertFalse(page.run(f"{cache}.checked"))  # 说过不用的，重开以后还是不用，不跟着默认变回去
        self.assertEqual(self.value("plan-transcribe"), "jia/see-2")
        page.run(f"{cache}.click()")  # 去掉又勾回来，是“用”，不是没选
        self.assertTrue(page.run(off))
        page.wait(self.START)
        self.assertEqual(self.kept()["plan"]["cache"], "on")
        self.click("start")
        self.box()
        self.answer("yes")
        (asked,) = self.sent("sign")
        self.assertEqual(asked["plan"], {**plan, "cache": "on"})
        self.assertEqual(asked["token"], self.token(asked))
        self.assertNotEqual(asked["token"], old)
        self.assertEqual(page.troubles, [])

    def test_a_limit_written_wrong_is_never_changed(self) -> None:
        """写错的上限：错写在那一格下面，格子里和草稿里都是原样的字，不猜成别的数，也按不下去。"""
        page = self.page
        self.new()
        for text, says in (("1,00", "格式不对"), ("1.23456K", "换算后不是整数"), ("0", "必须大于 0"), ("2000000M", "超出可用范围")):
            with self.subTest(text):
                self.put("cap", text)
                page.wait("document.querySelector('.signline.whole')")
                self.assertIn(says, self.told_wrong("cap"))
                self.assertEqual((self.value("cap"), self.kept()["cap"], self.priced[-1]["cap"]), (text, text, ""))
                self.assertTrue(page.run("document.querySelector('[data-k=start]').disabled"))
        self.put("cap", "80万")
        page.wait(self.START)
        self.assertEqual((self.told_wrong("cap"), self.value("cap"), self.priced[-1]["cap"]), ("", "80万", "800000"))
        self.assertIn("800,000 Token", page.run("document.querySelector('#cap-said').innerText"))
        self.assertEqual((self.desk.asked, page.troubles), ([], []))


class TestTwoWaysToReadOneText(FirstPage):
    def test_the_reader_chooses_and_may_change_his_mind(self) -> None:
        """两种编码都读得通：对照着选，不预选，没选哪里也去不了、一件不发；选了换新号；换一种读法，先前的单子作废。"""
        page = self.page
        self.desk.two_readings()
        self.desk.encoding["pieces"].append({"before": "灯", "readings": ["\u200b", "锟"], "after": "塔"})
        self.open("#/new", "document.querySelector('[data-key=encoding]')")
        for words in ("港口名册.txt", "UTF-8", "GB18030", "［U+200B］", "建书以后不能改"):
            self.assertIn(words, self.shown())
        self.assertEqual(page.run("[...document.querySelectorAll('[data-key=encoding] mark')].map((x) => x.textContent)")[:2], ["¡", "隆"])
        self.assertEqual(page.run("document.querySelectorAll('[data-key=encoding] input:checked').length"), 0)
        self.assertTrue(page.run("document.querySelector('[data-k=encoding-go]').disabled"))
        self.assertFalse(page.run("Boolean(document.querySelector('[data-k=start], [data-k=hold], .price'))"))
        self.click("encoding-go")
        self.assertEqual((self.desk.asked, self.priced), ([], []))

        self.click("encoding-gb18030")
        page.wait("!document.querySelector('[data-k=encoding-go]').disabled")
        self.click("encoding-go")
        page.wait("document.querySelector('.signline.whole')")
        (chose,) = self.sent("choose_encoding")
        self.assertEqual((chose["id"], chose["encoding"]), ("两读1", "gb18030"))  # 交的是值，不是界面上的名字
        self.assertEqual(self.priced[-1]["pdf"], "pp-gb18030")
        self.assertIn("按 GB18030", page.run("document.querySelector('[data-key=one]').innerText"))
        self.put("cap", "800K")
        page.wait(self.START)
        old = self.priced[-1]

        page.run(f"{self.at('reread')}.open = true")
        for words in ("重新排页", "作废"):
            self.assertIn(words, page.run(f"{self.at('reread')}.innerText"))
        self.click("reread-go")
        page.wait("document.querySelector('[data-key=own]')?.dataset.book === 'pp-utf-8' && document.querySelector('.signline.whole')")
        self.assertIn("按 UTF-8", page.run("document.querySelector('[data-key=one] .facts').innerText"))
        (again,) = self.sent("reread_source")
        self.assertEqual((again["pdf"], again["encoding"]), ("pp-gb18030", "utf-8"))
        self.assertEqual((old["pdf"], self.priced[-1]["pdf"]), ("pp-gb18030", "pp-utf-8"))
        self.assertEqual(self.value("cap"), "")  # 照上一种读法填的不带过来
        self.assertTrue(page.run("document.querySelector('[data-k=start]').disabled"))
        self.assertEqual(self.sent("sign"), [])
        self.assertEqual(page.troubles, [])

    def test_a_choice_that_came_too_late(self) -> None:
        """对照已经换过：写明没有照办，摆出来的是现在的那一份，不带着旧选择。"""
        page = self.page
        self.desk.two_readings()
        self.open("#/new", "document.querySelector('[data-key=encoding]')")
        self.click("encoding-utf-8")
        self.desk.encoding["id"], self.desk.encoding["name"] = "两读2", "另一份.txt"
        self.click("encoding-go")
        page.wait("document.querySelector('[data-key=encoding]')?.innerText.includes('另一份.txt')")
        self.assertIn("刚刚变了", self.told_wrong("encoding-go"))
        self.assertEqual(page.run("document.querySelectorAll('[data-key=encoding] input:checked').length"), 0)
        self.assertTrue(page.run("document.querySelector('[data-k=encoding-go]').disabled"))
        self.assertEqual([x for x in page.troubles if "409" not in x], [])


class TestWhatTheServiceIsSaidToBe(FirstPage):
    def test_a_cell_written_wrong_is_not_taken_as_empty(self) -> None:
        """容量、费率写错的，在那一格下面说错在哪，不交；空着的才是未知。存下以后写明在办的书会停下。"""
        page = self.page
        self.open("#/connect", "document.querySelector('.keyline')")
        page.run(f"{self.at('add-jia')}.open = true")
        for name, value in (("jia-name", "see-9"), ("jia-context", "20万个"), ("jia-most", "64K")):
            self.put(name, value)
        self.assertIn("格式不对", self.told_wrong("jia-context"))
        self.click("jia-save")
        self.assertEqual((self.desk.asked, page.run("document.activeElement.dataset.k"), self.value("jia-context")), ([], "jia-context", "20万个"))
        self.put("jia-context", "200K")
        self.assertEqual(self.told_wrong("jia-context"), "")
        self.click("jia-save")
        page.wait("document.querySelector('.toast').textContent.includes('会在下一件发送前停下')")
        (made,) = self.sent("save_connection")
        self.assertEqual(made["models"][-1], {"name": "see-9", "sees_images": None, "context_tokens": 200_000, "max_output_tokens": 64_000, "image_tokens": None})

        page.run(f"{self.at('rate-jia/see-1')}.open = true")
        self.put("jia/see-1-input", "$3")
        self.assertIn("不带符号的数字", self.told_wrong("jia/see-1-input"))
        self.click("jia/see-1-save")
        self.assertEqual(self.sent("set_rates"), [])
        self.put("jia/see-1-input", "3")
        self.click("jia/see-1-save")
        page.wait("document.querySelector('.toast').textContent.includes('按旧费率确认过的书')")
        self.assertEqual([(x["ref"], x["rates"]) for x in self.sent("set_rates")], [("jia/see-1", {"input": "3"})])
        self.assertNotIn("只影响以后", self.shown())
        self.assertEqual(page.troubles, [])

    def test_the_missing_prices_are_named_and_reached(self) -> None:
        """缺哪几档价逐个点名；点“补全费率”，焦点落在缺的那一格。"""
        page, real = self.page, self.desk.ask

        def ask(want: dict) -> dict:
            got = real(want)
            if want["what"] == "connections":
                got["connections"][0]["models"][0] |= {"rates": {"input": "3", "output": "15"}, "price_gaps": ["缓存写（一小时）"]}
            return got

        self.desk.ask = ask
        self.open("#/connect", self.at("fill-jia/see-1"))
        self.assertIn("see-1 还缺这几档费率：缓存写（一小时）", self.shown())
        self.click("fill-jia/see-1")
        self.assertEqual(page.run("document.activeElement.dataset.k"), "jia/see-1-cache_write_1h")
        self.assertTrue(page.run("document.activeElement.closest('details').open"))
        self.assertEqual(page.troubles, [])


class TestTheChineseSample(FirstPage):
    def test_opening_the_box_sends_nothing(self) -> None:
        """中文样稿是付费入口：写明最多一次、不自动重试；取消不发，确认才发一次。"""
        page, real = self.page, self.desk.ask

        def ask(want: dict) -> dict:
            got = real(want)
            if want["what"] == "trial" and got.get("offer"):
                got["offer"]["model"] = "jia/see-1"
            return got

        self.desk.ask = ask
        self.book("等着看", "document.querySelector('[data-k=try-go]:not(:disabled)')")
        self.click("try-go")
        said = self.box()
        for words in ("确认发送中文样稿", "最多 1 次，不自动重试", "甲家中转（api.example-relay.test），模型 see-1", "不发页图", "新增预留", "整本翻译另行确认", "不能撤回"):
            self.assertIn(words, said)
        self.answer("no")
        self.assertEqual(self.sent("try_translate"), [])
        self.click("try-go")
        self.box()
        self.answer("yes")
        self.assertEqual(len(self.sent("try_translate")), 1)
        self.assertEqual(page.troubles, [])


if __name__ == "__main__":
    unittest.main()
