"""真浏览器里的“免费开源 · 官方下载与源码”和“关于新译局”：三种书架都在、键盘走得通、只有点了链接才往外去。

无头，只连回环；外面的地址用 example.invalid，永远解析不出来。约 15 秒。
"""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest import mock

from tests.h_books import ANSWERS
from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_integration.test_reader_browser import EDGE, Browser
from tests.test_web.test_about import SITE, TOLD
from tests.w_desk import StandIn
from xinyiju import about, workbench

ENTRY = "document.querySelector('.free')"
OPENED = "document.activeElement?.matches('[data-key=story] h2')"
HERE = "http://127.0.0.1:"


class Lost(StandIn):
    """上次的书架打不开。"""

    def overview(self) -> dict[str, Any]:
        return {**super().overview(), "reselect": True, "why_shut": "找不到这个文件夹，可能是移动硬盘没有接上。", "books": []}

    def rows(self) -> list[dict[str, Any]]:
        return []


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestAbout(unittest.TestCase):
    def open(self, kind: type[StandIn] = StandIn, told: dict[str, str] | None = None, texts: bool = True, **more: Any) -> None:
        root = make_temp_dir("about_page_")
        self.addCleanup(rmtree_safe, root)
        (root / "about.json").write_text(json.dumps(told or TOLD, ensure_ascii=False), encoding="utf-8")
        if texts:
            (root / "docs" / "许可").mkdir(parents=True)
            (root / "LICENSE").write_text("GNU AFFERO GENERAL PUBLIC LICENSE\n" + "a line of the licence\n" * 300, encoding="utf-8")
            (root / "docs" / "许可" / "附加许可.txt").write_text("可以随书转给别人\n", encoding="utf-8")
            (root / "docs" / "许可" / "第三方清单.txt").write_text("CPython　PSF License\n", encoding="utf-8")
        for name, value in (("FILE", root / "about.json"), ("ROOT", root)):
            patch = mock.patch.object(about, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        desk = kind(workbench.Shelf(root / "书架"), pdf=next(b.pdf for b in ANSWERS.values() if b.name == "海港小书"), **more)
        self.browser = Browser(self.addCleanup, desk)
        self.page = self.browser.page
        self.asked: list[str] = []  # 页面发出的每一个请求，被拦下的也算
        read = self.page._read

        def listen() -> dict[str, Any]:
            got = read()
            if got.get("method") == "Network.requestWillBeSent":
                self.asked.append(got["params"]["request"]["url"])
            return got

        self.page._read = listen  # type: ignore[method-assign]
        self.page.call("Network.enable")
        self.page.size(1180, 780)

    def go_in(self) -> None:
        self.page.run(f"{ENTRY}.click()")
        self.page.wait(OPENED)

    def words(self) -> str:
        return self.page.run("document.querySelector('main').innerText")

    def links(self) -> list[list[str]]:
        return self.page.run("Array.from(document.querySelectorAll('main a')).map((x) => [x.textContent, x.href, x.target, x.rel])")

    def tabs(self) -> list[str]:
        return [x["url"] for x in self.browser._targets() if x["type"] == "page"]

    def outside(self) -> list[str]:
        return [x for x in self.asked if not x.startswith((HERE, "data:"))]

    def test_it_is_there_whatever_the_shelf_is_like(self) -> None:
        for name, kind, more, sign in (("有书", StandIn, {}, "岛屿志"), ("空的", StandIn, {"empty": True}, "书架上还没有书"), ("打不开", Lost, {}, "现在打不开")):
            with self.subTest(name):
                self.open(kind, **more)
                self.page.wait(f"document.querySelector('main').innerText.includes('{sign}')")
                self.assertEqual(self.page.run(f"{ENTRY}.innerText"), "免费开源 · 官方下载与源码")
                self.assertTrue(self.page.run(f"{ENTRY}.checkVisibility() && {ENTRY}.getBoundingClientRect().bottom < innerHeight"))
                self.go_in()
                self.assertIn("新译局 v1.0 · 免费开源", self.words())
                self.assertFalse(self.page.run("Boolean(document.querySelector('dialog[open]'))"))
                self.page.run("document.querySelector('[data-k=about-back]').click()")
                self.page.wait(f"document.querySelector('main').innerText.includes('{sign}') && document.activeElement === {ENTRY}")
                self.assertEqual((self.outside(), self.page.troubles), ([], []))

    def test_nothing_goes_out_until_a_link_is_pressed(self) -> None:
        self.open()
        self.go_in()
        self.assertEqual(self.links(), [["官方免费下载", f"{SITE}/releases", "_blank", "noopener noreferrer"],
                                        ["此版本对应源码", f"{SITE}/tree/v1.0.0", "_blank", "noopener noreferrer"]])
        for words in ("版权 © 2026 某人", "不附带任何担保", "仅第 3 版（AGPL-3.0-only）", "再分发", "只有点了上面的链接", "1.0.0"):
            self.assertIn(words, self.words())
        for which, sign in (("license", "GNU AFFERO"), ("extra", "可以随书转给别人"), ("third", "CPython")):
            self.page.run(f"document.querySelector('[data-k=about-{which}] summary').click()")
            self.page.wait(f"document.querySelector('[data-k=about-{which}] .fulltext')?.textContent.includes('{sign}')")
        nodes = self.page.call("Accessibility.getFullAXTree")["nodes"]
        named = {(n["role"]["value"], n.get("name", {}).get("value", "")) for n in nodes if not n.get("ignored")}
        for one in (("heading", "新译局 v1.0 · 免费开源"), ("link", f"官方免费下载，用浏览器打开 {SITE}/releases"), ("link", f"此版本对应源码，用浏览器打开 {SITE}/tree/v1.0.0"),
                    ("textbox", "官方仓库地址"), ("button", "复制地址"), ("button", "免费开源 · 官方下载与源码"), ("region", "许可全文")):
            self.assertIn(one, named)  # 读屏念的名字
        time.sleep(1.2)  # 每秒看一眼的那一拍也过了
        self.assertTrue(self.asked)  # 真听着，不是什么都没记
        self.assertEqual((self.outside(), self.page.troubles, len(self.tabs())), ([], [], 1))
        self.page.run("document.querySelector('[data-k=about-source]').focus()")
        self.page.enter()  # 要真按下去，脚本替按的会被浏览器当成弹窗拦掉
        end = time.monotonic() + 10
        while not (found := [x for x in self.tabs() if x.startswith("https://example.invalid/")]) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(found, [f"{SITE}/tree/v1.0.0"])
        self.assertTrue(self.page.run("location.pathname === '/' && location.hash === '#/about'"))  # 工作台自己这一页没有动

    def test_no_address_means_no_link_and_missing_texts_are_said(self) -> None:
        self.open(told={**TOLD, "official": "", "source": "", "copyright": ""}, texts=False)
        self.go_in()
        self.assertEqual(self.links(), [])
        for words in ("没有写官方仓库的地址", "没有写对应源码的地址", "没有写版权署名", "不附带任何担保"):
            self.assertIn(words, self.words())
        self.assertNotIn("http", self.words())
        self.assertFalse(self.page.run("Boolean(document.querySelector('[data-k=about-address], [data-k=about-copy]'))"))
        for which in about.TEXTS:
            self.page.run(f"document.querySelector('[data-k=about-{which}] summary').click()")
            self.page.wait(f"document.querySelector('[data-k=about-{which}]').innerText.includes('没有找到这份文件')")
        self.assertEqual((self.outside(), self.page.troubles), ([], []))

    def test_the_keyboard_alone(self) -> None:
        """进来焦点在题目上，一路 Tab 到链接、地址、复制、两份全文，回书房时焦点回到入口。抄不成就替读者选中地址。"""
        self.open()
        page = self.page
        page.wait("document.querySelector('.books')")
        page.tab_to(".free")
        page.enter()
        page.wait(OPENED)
        for stop in ("[data-k=about-download]", "[data-k=about-source]", "[data-k=about-address]", "[data-k=about-copy]"):
            page.tab_to(stop)
        put = "Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: %s}})"
        page.run(put % "async (x) => { window.kept = x; }")
        page.enter()
        page.wait(f"window.kept === {json.dumps(SITE)} && document.querySelector('.toast').textContent.includes('复制好了')")
        page.run(put % "async () => { throw new Error('no'); }")
        page.enter()
        page.wait("document.querySelector('.toast').textContent.includes('Ctrl+C')")
        self.assertEqual(page.run("[document.activeElement.dataset.k, getSelection().toString()]"), ["about-address", SITE])
        page.tab_to("[data-k=about-license] summary")
        page.enter()
        page.wait("document.querySelector('[data-k=about-license] .fulltext')")
        page.tab_to(".fulltext")
        page.key("End", 35)
        page.wait("document.activeElement.scrollTop > 0")
        page.tab_to("[data-k=about-back]")
        page.enter()
        page.wait(f"document.querySelector('.books') && document.activeElement === {ENTRY}")
        page.enter()
        page.wait(OPENED)
        page.run("history.back()")  # 浏览器自己的后退也一样
        page.wait(f"document.querySelector('.books') && document.activeElement === {ENTRY}")
        self.assertEqual(page.troubles, [])

    def test_it_fits_every_width(self) -> None:
        """从最窄的断点到最宽都不横着溢出，入口一直看得见，能点的不小于 44 高。颜色两套都够看清由 test_workbench_page 算。"""
        self.open(told={**TOLD, "official": SITE + "/" + "long" * 30})
        small = ("Array.from(document.querySelectorAll('.top button, main button, main a, main summary, main input')).filter((x) => x.checkVisibility() && !x.matches('.link, .name')"
                 " && x.getBoundingClientRect().height < 43.5).map((x) => x.outerHTML.slice(0, 90))")
        for width in (320, 420, 720, 760, 980, 1366):
            self.page.size(width, 720)
            self.page.run("document.querySelector('[data-go=home]').click()")
            self.page.wait("document.querySelector('.books')")
            for where in ("书房", "关于"):
                if where == "关于":
                    self.go_in()
                    self.page.run("document.querySelector('[data-k=about-license]').open = true")
                    self.page.wait("document.querySelector('.fulltext')")
                with self.subTest(width=width, where=where):
                    self.assertEqual(self.page.run("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                    self.assertEqual(self.page.run(small), [])
                    self.assertTrue(self.page.run(f"{ENTRY}.checkVisibility()"))
            self.page.run("location.hash = '#/book/' + encodeURIComponent('岛屿志')")  # 不在书房也看得见：别人改成能远程用的，每一屏都找得到源码
            self.page.wait("document.querySelector('[data-key=now]')")
            self.assertTrue(self.page.run(f"{ENTRY}.checkVisibility()"))
        self.assertEqual(self.page.troubles, [])


if __name__ == "__main__":
    unittest.main()
