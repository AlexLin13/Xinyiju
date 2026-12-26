"""没签字的草稿从真页面走：112 页的合成书，办 9-104、不要 AI 注、留导读、改书名，怎样走开都还在，签下的就是屏幕上的。

真工作台、真命令、本机离线服务、无头 Edge。上限压到不够发下一件，所以签了也只记委托、一件不多发。预计两条共 40 秒。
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
        self.page.wait(READY, 90)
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
        self.assertIn("接着上次没签完的", self.words(".draft"))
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
            self.assertIn("没有存上", self.words(".draft"))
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
        self.assertIn("说明在存草稿以后改过", self.words(".draft"))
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
        page.wait("document.querySelector('[data-key=said]')", 60)
        self.assertIn("对不上", self.words("[data-key=said]"))
        page.call("Page.reload")
        page.wait(READY, 60)
        self.assertEqual(self.shown(), MINE)
        self.assertIn("变了：", self.words(".draft"))

        # 连点两下只办一次；屏幕、交上去的、书里记下的三者一致，一件不多发
        done, do = [], workbench.Desk.do
        with mock.patch.object(workbench.Desk, "do", lambda desk, ask: (ask.get("action") == "sign" and done.append(ask), do(desk, ask))[1]):
            time.sleep(0.45)
            page.run("(() => { const e = document.querySelector('[data-k=sign]'); e.click(); e.click(); })()")
            page.wait("document.querySelector('main').innerText.includes('已停发')", 60)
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


if __name__ == "__main__":
    unittest.main()
