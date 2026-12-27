"""分阶段办完一本八页小书：真命令、真出图，办到一半强关，命令行和工作台看同一张单子，成品对着手写的预期核。

独占的只有自己的临时书架和收件夹。独有的检错是跨进程强关以后的委托、分趟读页和报价还接得上；
规则细处都在 test_commission、test_quote、test_read_phases 里用小图考，这里不重复。预计 20 秒左右。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju import book_app, workbench
from xinyiju.fake_book import default_ledger_path

SCRIPT = REPO_ROOT / "scripts" / "book.py"
# 手写：正文区从上到下应当是什么字（第 7 页照做不重读，写明缺；版权页和书单收在书末放原文）
BODY = ["海港书", "奥尔登布鲁克的埃伦·马什著", "第一章　守灯人1", "一八二〇年春天，老罗来到奥尔登布鲁克，那时港里还满是冰，谁也不信那盏灯能一直点着AI注1。",
        "他守了三十年，凡有船经过都记下来。AI注22", "那年冬天，他的堂弟罗引水把海燕号领进港来，桅杆四周海鸥叫个不停。", "第二章　沉船", "三月四日夜里，燕子号撞上了沙洲。", "凌晨两点，有人听见了钟声。",
        "燕子号，据作者的速写。", "船名\t失事\n燕子号\t一八三一年\n海燕号\t一八四〇年AI注3", "头一个赶到海滩的，是他当引水员的堂弟。"]
ASIDE = ["Printed for T. Vale, Harbour Street, 1851.", "All rights reserved.", "T. 韦尔印行书目",
         "Tides and Tide-Tables. Two shillings.", "The Pilot of the Northern Coast. In two volumes."]
NOTES = ["这盏灯一七九〇年奉镇上之命初次点亮。", "这部灯塔日志现存奥尔登布鲁克镇公所，共十一卷。"]


def texts(html: str) -> list[str]:
    """各段就位的文字，去掉标签。"""
    return [re.sub(r"<[^>]+>", "", x) for x in re.findall(r'(?s)<(?:div|h2) class="text(?: table)?">(.*?)</(?:div|h2)>\n', html)]


class TestStagedBook(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("staged_")
        self.addCleanup(rmtree_safe, self.root)
        patcher = mock.patch.dict(os.environ, {"USERPROFILE": str(self.root / "家"), "HOME": str(self.root / "家")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.book = self.root / "书架" / "小书"
        self.book.parent.mkdir()
        self.desk = workbench.Desk(workbench.Shelf(self.book.parent))

    def tell(self, *argv, code: int) -> str:
        got, said = f.command(*argv)
        self.assertEqual(got, code, said)
        return said

    @staticmethod
    def received(ledger: Path) -> list[dict]:
        return f.received(ledger, "fake_front")

    def printed_command(self, said: str) -> list[str]:
        """单子末尾印的那条确认命令，照抄就能用。"""
        line = [x for x in said.splitlines() if "--码" in x][-1]
        return f.spoken_args(line)

    def test_a_full_disk_stops_cleanly_and_goes_on_after_making_room(self) -> None:
        """盘真的满了（书库定死还能长几页，由 SQLite 自己报满）：话说得明白，账不乱，腾出地方接着办，一件不重发。"""
        self.tell("委托", "海港小书", self.book, "--试读", 1, code=7)
        ledger = Path(default_ledger_path(f.rows(self.book, "SELECT book_id FROM book_meta")[0][0]))
        confirm = self.printed_command(self.tell("开工单", self.book, code=0))
        real = book_app.BookStore._connect_sqlite

        def tight(store) -> None:
            real(store)
            pages = store.conn.execute("PRAGMA page_count").fetchone()[0]
            store.conn.execute(f"PRAGMA max_page_count = {pages + room}")

        for room in (1, 3):
            with mock.patch.object(book_app.BookStore, "_connect_sqlite", tight):
                said = self.tell(*confirm, code=6)
            self.assertIn("书所在的磁盘已满", said)
            self.assertIn(book_app._command("继续", self.book), said)
        self.tell(*confirm, code=7)
        sent = [r["attempt_id"] for r in self.received(ledger)]
        self.assertEqual(len(sent), len(set(sent)))
        self.assertIn(f"账上：{len(sent) * 10}（已结清 {len(sent) * 10}；", self.tell("进度", self.book, code=0))

    def test_from_commission_to_the_web_with_a_hard_kill(self) -> None:
        self.tell("委托", "海港小书", self.book, "--试读", 1, code=7)
        ledger = Path(default_ledger_path(f.rows(self.book, "SELECT book_id FROM book_meta")[0][0]))
        self.assertTrue(ledger.is_relative_to(self.root))
        early = len(self.received(ledger))
        self.assertGreater(early, 5)
        # 没确认以前，继续、开办、网页都越不过去，也不多花一分
        self.tell("继续", self.book, code=7)
        self.tell("开办", f.PDF, self.book, "--书名", "x", code=2)
        self.tell("网页", self.book, code=3)
        self.assertEqual(len(self.received(ledger)), early)
        self.assertEqual({r["order_id"] for r in self.received(ledger) if r["order_id"].startswith("tr")}, {"tr_p5"})

        # 两个入口看的是同一张；照印出来的命令确认，慢回时真把进程杀掉
        sheet = self.tell("开工单", self.book, code=0)
        confirm = self.printed_command(sheet)
        self.assertEqual(self.desk.sheet("小书", {})["token"], confirm[confirm.index("--码") + 1])
        working = subprocess.Popen([sys.executable, str(SCRIPT), *confirm, "--假模型慢回", "1"], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.addCleanup(lambda: working.poll() is None and working.kill())
        end = time.time() + 60
        while sum(r["order_id"].startswith("tr_") for r in self.received(ledger)) < 3 and time.time() < end:
            time.sleep(0.05)
        working.kill()
        working.wait()
        self.assertIn("没有停止，但现在没有在办理", self.tell("进度", self.book, code=0))

        # 照原来那条命令再敲：认得早确认过，接着读完页、定名，停在报价
        said = self.tell(*confirm, code=7)
        self.assertIn("已经确认过，没有重复办理", said)
        sent = [r["order_id"] for r in self.received(ledger)]
        once = [o for o in sent if o.startswith(("seam_", "tr_", "ov", "nm")) and o != "tr_p7"]  # 第 7 页照规矩带毛病再派过一次
        self.assertEqual((len(once), sent.count("tr_p7")), (len(set(once)), 2))
        self.assertEqual(len(once), 7 + 7 + 1 + 1)

        # 重放刚才的确认不能撤销读者随后发出的停止。明确继续后仍在报价处。
        self.tell("停止", self.book, code=0)
        self.assertIn("已停", self.tell(*confirm, code=3))
        paused = self.desk.look("小书")
        self.assertTrue(paused["halted"] and paused["can"]["go_on"])
        self.assertIsNone(paused["sheet"])
        self.tell("继续", self.book, code=7)
        self.assertEqual([r["order_id"] for r in self.received(ledger)], sent)

        # 命令行看的单子，工作台改了译名，两边都不再认旧码
        # 有页没抄出来的不必先选：照印出来的那条就能确认；要重读的另有一条，看的是另一张单子
        said = self.tell("报价", self.book, code=0)
        self.assertIn("第 7 页。照实标缺，成品里写明缺这几页", said)
        again, = [f.spoken_args(x) for x in said.splitlines() if "--缺页" in x and "book.py" in x]
        self.assertEqual((again[0], again[again.index("--缺页") + 1]), ("报价", "重读"))
        self.assertIn("只重读这几页并补定名", self.tell(*again, code=0))
        old = self.printed_command(said)
        self.assertTrue(self.desk.do({"action": "rename", "book": "小书", "names": [
            {"source": "Rowe", "translation": "老罗", "scope": "守灯人"}]})["changed"])
        self.assertIn("报价已经变化", self.tell(*old, code=5))
        self.desk.do({"action": "accept_quote", "book": "小书", "token": old[old.index("--码") + 1]})
        while self.desk.still_working():
            time.sleep(0.05)
        self.assertEqual([j["code"] for j in self.desk.look("小书")["jobs"]], [5])
        self.assertEqual([r["order_id"] for r in self.received(ledger)], sent)

        offer = self.desk.sheet("小书", {})
        confirm = self.printed_command(self.tell("报价", self.book, code=0))
        self.assertEqual(offer["token"], confirm[confirm.index("--码") + 1])
        self.tell(*confirm, code=0)
        self.check_the_web((self.book / "web" / "v0001" / "index.html").read_text(encoding="utf-8"))

        # 每次发送和书外实收一对一，都结清；上限就是读者确认的那个数
        f.assert_all_settled(self, self.book, ledger, len(self.received(ledger)), "fake_front")
        self.assertEqual(f.rows(self.book, "SELECT budget_limit_micros FROM book_meta")[0][0], offer["cap_micros"])
        said = self.tell("进度", self.book, code=0)
        for words in ("办到哪一步：办完了", "正式读页·照录：办了 7 件，共 7 件（其中没办成 1 件）", "归并译名：办了 1 件，共 1 件", "通读：办了 1 件，共 1 件", "没抄出来：原书第 7 页"):
            self.assertIn(words, said)
        self.assertNotIn("译者新报的名字", said)  # 都归并进表了

    def check_the_web(self, html: str) -> None:
        body, rest = html.split('<section class="aside">')
        aside, notes = rest.split('<section class="notes">')
        self.assertEqual(texts(body), BODY)
        self.assertEqual(texts(aside), ASIDE)
        self.assertEqual(texts(notes), NOTES)
        self.assertEqual(re.findall(r'class="toc-link"[^>]*>([^<]*)<', body), ["第一章　守灯人", "第二章　沉船"])
        self.assertIn("原书第 7 页没有抄出来", body)
        self.assertIn("<h1>海港书</h1>", body)


if __name__ == "__main__":
    unittest.main()
