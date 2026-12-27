"""旧确认不得开工：停过、加过上限、点选以后换过原书，先前看过的那一张一律重看。核离线服务实收。预计 10 秒。"""

from __future__ import annotations

import re
import unittest
from unittest import mock

from tests import f_book_runs as f
from tests.offline_answers import answering, open_book
from tests.test_integration.test_api_book import BOOK, ApiBookCase
from xinyiju import app_connect, workbench
from xinyiju.sample_pdf import make_pdf


class OldConfirmsTest(ApiBookCase):
    def line(self, *asked: object) -> list[str]:
        said = self.tell(asked[0], *asked[1:], code=0)
        return f.spoken_args([x for x in said.splitlines() if "--码" in x][-1])

    def refused(self, line: list[str], *codes: int) -> None:
        before = len(self.service.received)
        got, said = f.command(*line)
        self.assertIn(got, codes, said)
        self.assertEqual(len(self.service.received), before, said)

    def test_a_sheet_seen_before_a_stop_or_a_raise_is_dead(self) -> None:
        book = self.shelf / "书"
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 1, "--批处理", "都即时", code=7)
        start = self.line("开工单", book)
        self.tell("停止", book, code=0)
        self.tell("继续", book, code=7)
        self.refused(start, 5)  # 停以前看的开工单
        self.tell(*self.line("开工单", book), code=7)
        self.tell(*self.line("报价", book, "--缺页", "照做", "--不要注", "--不要导读"), code=0)

        sid = f.rows(book, "SELECT artifact_id FROM adopted_versions WHERE artifact_kind='translation' ORDER BY artifact_id LIMIT 1")[0][0]
        seen = re.search(r"版：(\S+)", self.tell("看段", book, sid, code=0))[1]
        sheet = self.line("查错", book, sid, "--版", seen, "--问", "这里对不对")
        cap = f.rows(book, "SELECT budget_limit_micros FROM book_meta")[0][0]
        self.tell("继续", book, "--上限", cap + 1000, code=0)
        self.refused(sheet, 5)  # 照它点头会把刚加的上限改回去
        self.assertEqual(f.rows(book, "SELECT budget_limit_micros FROM book_meta"), [(cap + 1000,)])

    def test_a_source_swapped_after_picking_is_not_opened(self) -> None:
        desk = workbench.Desk(workbench.Shelf(self.shelf))

        class Window:
            def __init__(window, kind, done, ask=None):  # noqa: N805 - 替掉点选文件的小窗
                done({"path": str(self.pdf)})

            def facts(window):  # noqa: N805
                return {"open": False}

        with mock.patch.object(app_connect.native_windows, "Window", Window):
            desk.do({"action": "pick_source"})
        self.pdf.write_bytes(BOOK.pdf + b"\n% changed\n")
        with mock.patch.object(desk, "_start", side_effect=AssertionError("不该开书")), self.assertRaisesRegex(workbench.Refused, "请重新选择"):
            asked = {"pdf": desk.picked["id"], "cap": "3M", "trial_pages": "1", "plan": {"default": self.ref["甲家"], "processes": {}, "second": ""}}
            seen = desk.ask({"what": "opening_deal", **asked})
            desk.do({"action": "sign", "sheet": "opening", "token": seen["token"], "title": "", "folder": "新书", **asked})


class EdgesOfTheCommission(ApiBookCase):
    def test_the_range_written_at_opening_stays_and_a_blank_book_is_not_a_dead_end(self) -> None:
        """开书时只写了第 3 到 6 页：开工单默认照它，不悄悄变回全书。识书说全是空白的，照样试读，不卡死。"""
        book = self.shelf / "几页"
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 1, "--范围", "3-6", "--批处理", "都即时", code=7)
        self.assertIn("第 3-6 页，共 4 页", self.tell("开工单", book, code=0))
        self.assertIn("第 1-8 页，共 8 页", self.tell("开工单", book, "--范围", "1-8", code=0))
        self.tell(*f.spoken_args([x for x in self.tell("开工单", book, code=0).splitlines() if "--码" in x][-1]), code=7)
        self.assertEqual({r.units[0].unit_id for r in self.heard if r.process_name == "transcribe"}, {"p3", "p4", "p5", "p6"})

        blank = self.shelf / "空白"
        self.service.answer = answering(open_book("空白", [[]]), self.hear)
        page = self.root / "空.pdf"
        page.write_bytes(make_pdf([[]]))
        self.tell("委托", page, blank, "--型号", self.ref["甲家"], "--上限", "3M", "--批处理", "都即时", code=7)
        self.assertIn("照样抄了来看", self.tell("开工单", blank, code=0))


if __name__ == "__main__":
    unittest.main()
