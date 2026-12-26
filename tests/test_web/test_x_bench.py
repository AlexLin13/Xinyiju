"""挑刺：工作台上点得到底、两个窗口同时点。不起子进程。"""

from __future__ import annotations

import shutil
import unittest

from tests.r_books import ReviseBook
from xinyiju import r_make, r_review, workbench


class TestAPaidQuestionCutShort(ReviseBook):
    def test_the_page_offers_a_way_to_finish_it(self) -> None:
        """点过头以后命令没跑完就断了（关机、强关）：书没停，单子“在办”。再看单子、照旧码点头都说“先接着办完它”，页面却没有“接着办”。"""
        self.opened()
        ask = self.question("On the night of the fourth of March", "“沙洲”是哪里的？")
        r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.disp.close()
        self.fake.close()
        self.store.close()
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        desk.ledgers["revise"] = self.tmp / "revise.账"
        (case,) = desk.ask({"what": "revise_advice", "book": "revise"})["cases"]
        self.assertEqual(case["state"], "在办")
        with self.assertRaisesRegex(workbench.Refused, "先接着办完它"):
            desk.ask({"what": "revise_offer", "book": "revise", "look": ask})
        self.assertTrue(desk.look("revise")["can"]["go_on"])

    def test_lost_historical_web_shows_restore_entry_and_restores_under_new_version(self) -> None:
        """R5 工作台入口：历史目录丢失后 revise_versions 显示可另号恢复，另号恢复后保留历史关联且不误指首页入口。"""
        self.opened()
        self.change(self.sid("On the night of the fourth of March"), "现稿新译。")
        self.make()
        v1_dir = self.tmp / "revise" / "web" / "v0001"
        v1_html = (v1_dir / "index.html").read_bytes()
        shutil.rmtree(v1_dir)
        self.disp.close()
        self.fake.close()
        self.store.close()
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        desk.ledgers["revise"] = self.tmp / "revise.账"
        vers = {v["version"]: v for v in desk.ask({"what": "revise_versions", "book": "revise"})["versions"]}
        self.assertEqual((vers["v0001"]["exists"], vers["v0001"]["can_restore"], vers["v0002"]["exists"]), (False, True, True))
        # 直接按原依据另号恢复
        from xinyiju.storage import BookStore
        reopened = BookStore.open_book(self.tmp / "revise")
        try:
            made = r_make.restore(reopened, "v0001")
            self.assertIsNotNone(made)
            self.assertEqual(made.web_version, "v0003")
            self.assertEqual(made.index_path.read_bytes(), v1_html)
        finally:
            reopened.close()
        vers2 = {v["version"]: v for v in desk.ask({"what": "revise_versions", "book": "revise"})["versions"]}
        self.assertEqual((vers2["v0001"]["restored_as"], vers2["v0003"]["restored_from"]), (["v0003"], "v0001"))
        # 工作台主网页入口仍指向最新现稿 v0002，且不标待重制
        looked = desk.look("revise")
        self.assertFalse(looked["web"]["behind"])
        self.assertTrue(looked["web"]["entry"].endswith("v0002\\index.html") or looked["web"]["entry"].endswith("v0002/index.html"))


if __name__ == "__main__":
    unittest.main()
