"""真浏览器里的书架：头一次说清放在哪里、切换以前先存草稿、换走以后手上的事还摆着、盘拔了不装成空架。

真后台、真书夹，不办书、不发请求；选文件夹的窗口用替身。约 8 秒。
"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_integration.test_reader_browser import EDGE, Browser
from tests.test_integration.test_workbench_browser import SEEN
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
        self.looks("头一次")
        self.press("就用这里")
        page.wait("!document.querySelector('[data-k=shelf-keep]')")
        self.assertTrue(self.usual.is_dir())
        self.put(self.usual, "灯塔")
        self.home()
        self.reads("灯塔")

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
        self.reads("1 件没有回音，结果不明")
        for words in (str(self.usual), "《灯塔》", "不会替它续办", "换到“新译局书架”"):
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
        page.wait("document.querySelector('.toast').innerText.includes('文件夹不见了')")
        self.assertFalse(self.other.exists())
        away.rename(self.other)
        self.press("再找一次")
        self.reads("盐道")

        page.run("document.querySelector('.inset [data-k=switch-0]').click()")
        self.reads("书架“新译局书架”\u3000")
        self.assertNotIn("结果不明", self.shown())
        self.assertEqual([x for x in page.troubles if "404" not in x], [])  # 盘拔掉那一刻正在取的小封面，取不到是对的


if __name__ == "__main__":
    unittest.main()
