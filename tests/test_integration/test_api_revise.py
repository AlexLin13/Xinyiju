"""按 Token 办的新书，交付以后请译局看：查错、牵连。

真命令、真报文，发给本机回环上的离线服务。考的是单子按 Token 写、各道工序用哪个型号、发到哪一处写得出来，
实际也照单子上写的发；账照离线服务报的用量记。预计 30 秒左右。
"""

from __future__ import annotations

import unittest

from tests import f_book_runs as f
from tests.test_integration.test_api_book import ApiBookCase
from tests.test_translate.test_r_review import WRECK
from xinyiju import book_app, bookshelf, edition, r_state, workbench
from xinyiju.fake_answers import _starting


class TestAskingAboutATokenBook(ApiBookCase):
    def segment(self, book, starts: str) -> tuple[str, str, str]:
        """段号、现在是哪一版、原文。"""
        with book_app.reading(book) as store:
            now = edition.current(store)
            sid = _starting(now.snapshot["segments"], starts)
            return sid, r_state.stamps(now)[sid], next(s["text"] for s in now.snapshot["segments"] if s["segment_id"] == sid)

    def offered(self, *argv) -> tuple[str, list]:
        """看单子：一个字不发，交回单子上的话和照办的那一行。"""
        before = len(self.service.received)
        said = self.tell(*argv, code=0)
        self.assertEqual(len(self.service.received), before)
        return said, f.spoken_args([x for x in said.splitlines() if "--码" in x][-1])

    def test_look_and_ripple(self) -> None:
        book = self.shelf / "改"
        seeing, text_only = self.ref["甲家"], self.ref["乙家"]
        plan = ("--型号", seeing, "--工序型号", f"translate={text_only}", f"ripple_review={text_only}")
        self.tell("委托", self.pdf, book, *plan, "--上限", "3M", "--试读", 1, "--批处理", "都即时", code=7)
        self.confirm(book, "开工单", code=7)
        self.confirm(book, "报价", "--缺页", "照做", code=0)

        sid, seen, _ = self.segment(book, WRECK)
        said, go = self.offered("查错", book, sid, "--版", seen, "--问", "“沙洲”是哪里的沙洲？")
        for words in ("Token", "查错复看", seeing, "127.0.0.1", "甲家"):
            self.assertIn(words, said)
        for words in (" 元", "模拟单位", "连接：api"):
            self.assertNotIn(words, said)
        self.assertNotIn("乙家", said)  # 这一张只发给看图的那一家
        # 工作台看的是同一张：页面上写的连接和型号也是这一处，不是内部的连接名
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        shown = desk.ask({"what": "revise_offer", "book": book.name, "book_id": bookshelf.book_id_of(book), "cap": "3000000",
                          "look": {"kind": "查错", "id": sid, "seen": seen, "question": "“沙洲”是哪里的沙洲？"}})
        self.assertEqual((shown["currency"], shown["routes"][0]["model"]), ("Token", seeing))
        self.assertIn("甲家（127.0.0.1", shown["connector"])
        self.assertEqual(shown["model"], f"查错复看用 {seeing}")
        self.heard.clear()
        self.tell(*go, code=0)
        self.assertEqual([(r.process_name, r.protocol) for r in self.heard], [("fix_review", "anthropic")])

        sid, seen, text = self.segment(book, WRECK)
        self.tell("改原文", book, sid, "--版", seen, "--字", text.replace("the bar", "the outer bar"), code=0)
        said, go = self.offered("牵连", book, "--段", sid)
        for words in ("Token", "牵连复看", text_only, "乙家", "127.0.0.1"):
            self.assertIn(words, said)
        self.assertNotIn("甲家", said.split("照这一张办")[0])
        # 看过单子以后换了这道工序的型号：旧码不认，一个字不发；重看一张才发
        changed = self.tell("换服务", book, "--型号", seeing, "--工序型号", f"translate={text_only}", code=0)
        self.tell(*f.spoken_args([x for x in changed.splitlines() if "--码" in x][-1]), code=0)
        before = len(self.service.received)
        self.tell(*go, code=5)
        self.assertEqual(len(self.service.received), before)
        said, go = self.offered("牵连", book, "--段", sid)
        self.assertIn(f"牵连复看：交给 {seeing}", said)
        self.heard.clear()
        self.tell(*go, code=0)
        self.assertEqual([(r.process_name, r.protocol) for r in self.heard], [("ripple_review", "anthropic")])

        # 账：逐次发送都记着型号引用，数是离线服务报的
        rows = f.rows(book, "SELECT o.process_name, a.model_name, a.actual_cost_micros FROM send_attempts a JOIN work_orders o USING (order_id) "
                            "WHERE o.process_name IN ('fix_review', 'ripple_review') ORDER BY a.sent_at")
        self.assertEqual([(p, m) for p, m, _ in rows], [("fix_review", seeing), ("ripple_review", seeing)])
        self.assertTrue(all(cost > 0 for *_, cost in rows))


if __name__ == "__main__":
    unittest.main()
