"""装不装得下，书走到哪一步都问得出：先收着、识书试读中、等看开工单、读完等报价、译完等作注。只读，不发，不抛。

海港小书走假连接办到那一步，再当成真连接、照 Opus 预置的大小算。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.n_books import NoteBook
from tests.n_long_book import preset
from xinyiju import app_connect, capacity, front_desk, plan, workbench
from xinyiju import commission as cm
from xinyiju import d_draft as d

PLAN = {"default": "c/o", "processes": {}, "second": "", "services": {"c/o": preset()}}


class TestEveryMoment(NoteBook):
    def real(self) -> None:
        self.store.conn.execute("UPDATE book_meta SET selected_connector_name = 'api'")

    def told(self, chosen: dict | None = PLAN, **more) -> dict:
        before = self.tables()
        got = capacity.forecast(self.store, chosen, **more)
        self.assertEqual(self.tables(), before)
        self.assertEqual(set(got) >= {"ok_until", "blocked", "largest", "rows", "short_of_money", "words"}, True)
        return got

    def held(self) -> None:
        self.quick_book("held", "海港小书")
        with d.writing(self.store) as w:
            cm.grant(w, front_desk.held_commission(d.page_ids(self.store), "海港", {}))
        self.real()

    def test_put_aside_without_a_draft(self) -> None:
        """先收着的：没有委托、没有底本、上限是零。照按页估，不说授权不够；型号都没选过的也给得出话。"""
        self.held()
        got = self.told()
        self.assertIn("现在按页估算", got["words"])
        self.assertEqual((got["rows"][0]["what"], got["rows"][0]["basis"], got["ok_until"], got["short_of_money"]), ("识书", "按每页大约多少字估算", "成书", []))
        self.assertEqual((self.told(pages=3)["rows"][5]["where"], got["rows"][5]["where"]), ("整本 3 页", "整本 8 页"))
        self.assertIn("还没有选择服务和模型", self.told(None)["words"])

    def test_the_desk_asks_about_a_book_put_aside(self) -> None:
        """工作台问的就是这一句：带着派单和页，交回能写成网页的内容；页写过头照样拒。"""
        self.held()
        folder = self.store.book_dir
        desk = SimpleNamespace(picked=None, shelf=None)
        with mock.patch.object(plan, "make", lambda given, store=None: PLAN), mock.patch.object(app_connect, "asked_plan", lambda ask: {"default": "c/o"}):
            got = capacity.fit(desk, folder, {"book": "held", "pages": "1-2", "plan": {"default": "c/o"}})
            self.assertEqual((got["rows"][5]["where"], got["space"]["ok"]), ("整本 2 页", True))
            with self.assertRaisesRegex(workbench.Refused, "只有 8 页"):
                capacity.fit(desk, folder, {"book": "held", "pages": "9", "plan": {"default": "c/o"}})

    def test_from_the_first_look_to_the_notes(self) -> None:
        self.staged(sample="海港小书")
        self.real()
        self.assertEqual((self.told()["rows"][0]["what"], self.told()["rows"][0]["basis"]), ("识书", "按每页大约多少字估算"))

        self.setUp()
        self.staged(sample="海港小书")
        self.to_start_offer()
        self.real()
        self.assertEqual(self.told()["rows"][0]["basis"], "照试读页的疏密估的")

        self.setUp()
        self.at_quote(gaps="照做")
        self.real()
        got = self.told()
        self.assertEqual((got["rows"][0]["what"], got["rows"][0]["basis"], got["ok_until"]), ("翻译", "照实有的材料算的", "成书"))
        self.assertEqual(got["rows"][0]["where"][:3], "从 U")
        less = self.told({**PLAN, "services": {"c/o": preset(max_output_tokens=9_000)}})  # 翻译一批少说留 16384
        self.assertEqual((less["ok_until"], less["blocked"][0]["what"], less["blocked"][0]["kind"], less["blocked"][0]["stops"]), ("定名", "翻译", "输出", True))
        self.assertIn("底本、译名表和译好的段都保留", less["words"])

        self.setUp()
        self.open_noted()
        self.real()
        got = self.told()
        self.assertEqual([r["what"] for r in got["rows"]], ["注释统筹", "写注", "写导读", "注释导读复审"])
        self.assertEqual((got["rows"][0]["where"], got["ok_until"]), ("下一件", "成书"))
        less = self.told({**PLAN, "services": {"c/o": preset(max_output_tokens=4_000)}})
        self.assertEqual({x["stops"] for x in less["blocked"]}, {False})  # 都是附项，正文照出
        self.assertEqual(less["ok_until"], "成书")

    def test_too_little_left_is_not_too_long(self) -> None:
        self.at_quote(gaps="照做")
        self.real()
        self.store.conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (cm.committed_micros(self.store) + 1_000,))
        got = self.told()
        self.assertEqual((got["blocked"], bool(got["short_of_money"])), ([], True))
        self.assertIn("上限不够预留", got["words"])


if __name__ == "__main__":
    unittest.main()
