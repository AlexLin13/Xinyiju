"""两种编码都读得通的 TXT，从点选到建书：读者选定的那一种一路跟着走，改选以后先前看过的都不算。

排版组件换成替身：照交给它的那一页字数画一张大小不同的白纸，够看出两种读法排成的不是同一份。不联网，不碰凭据，不起进程。
"""

from __future__ import annotations

import json
import os
import re
import unittest
import zlib
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import app_connect, app_deal, connections, credentials, intake, sources, workbench
from xinyiju.registry import PROGRAM_ARTIFACT_REGISTRY
from xinyiju.storage import BookStore

RAW = b"Name=\xc2\xa1\nPort and lamp.\n"  # 按 UTF-8 是 ¡，按 GB18030 是 隆
OPUS = "anthropic/claude-opus-5-6"
PLAN = {"default": OPUS, "processes": {}, "second": ""}


class TwoReadings(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("two_ways_")
        self.addCleanup(rmtree_safe, self.root)
        self.shelf = self.root / "书架"
        self.shelf.mkdir()
        self.started: list[list[str]] = []
        self.laid: list[str] = []
        for patcher in (mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")}), mock.patch.object(intake, "_typeset", self.typeset),
                        mock.patch.object(credentials, "load", side_effect=AssertionError("不许碰凭据管理器")), mock.patch.object(workbench, "Job", self.job)):
            patcher.start()
            self.addCleanup(patcher.stop)
        slot = credentials.slot("anthropic", connections.OFFICIAL["anthropic"]["base"])
        credentials.hold(slot, credentials.check("fake-anthropic-key-0123456789", slot))
        self.addCleanup(credentials.hold, slot, None)
        self.desk = workbench.Desk(workbench.Shelf(self.shelf))
        self.book = self.root / "两种读法.txt"
        self.book.write_bytes(RAW)

    def typeset(self, items, root):
        words = re.findall("<p>([^<]*)</p>", (root / "site" / items[0].page).read_text(encoding="utf-8"))
        self.laid.append(words[0])
        wide = 40 + ord(words[0][-1]) % 97
        page = intake._Picture(zlib.compress(b"".join(b"\0" + b"\xff" * wide for _ in range(60))), wide, 60, 1, False)
        return intake.images_pdf([page]), [{"page": 1, "from": "程序排的第 1 页"}], []

    def job(self, action, argv, secret=None):
        self.started.append(argv)
        return mock.Mock(action=action, running=False, facts=lambda: {"action": action, "running": False, "code": 0, "said": ""})

    def seen(self) -> dict:
        return self.desk.ask({"what": "connections"})

    def sheet(self, **more) -> dict:
        return self.desk.ask({"what": "opening_deal", "pdf": self.seen()["picked"]["id"], "trial": 1, "cap": "2M", "plan": PLAN, "folder": "新", "title": "", **more})

    def sign(self, token: str, **more) -> dict:
        return self.desk.do({"action": "sign", "sheet": "opening", "token": token, "pdf": self.seen()["picked"]["id"], "trial": 1, "cap": "2M", "plan": PLAN, "folder": "新", "title": "", **more})


class FromPickToBook(TwoReadings):
    def test_nothing_goes_on_until_the_reader_has_chosen(self) -> None:
        self.assertIn("两种读法", app_connect._take(self.desk, [self.book]))
        seen = self.seen()
        self.assertIsNone(seen["picked"])
        told = seen["encoding"]
        self.assertEqual(([o["value"] for o in told["options"]], told["pieces"], told["total"], told["more"], told["name"]),
                         (["utf-8", "gb18030"], [{"before": "Name=", "readings": ["¡", "隆"], "after": ""}], 1, False, "两种读法.txt"))
        self.assertNotIn(self.root.name, json.dumps(seen, ensure_ascii=False))
        self.assertIsNone(self.desk.ask({"what": "source_fault"})["fault"])  # 不是错误，不留错误卡
        with self.assertRaisesRegex(workbench.Refused, "先点选"):
            self.desk.ask({"what": "opening_deal", "pdf": told["id"], "plan": PLAN})
        for bad, status in (({"id": "别的", "encoding": "utf-8"}, 409), ({"id": told["id"], "encoding": "big5"}, 400), ({"id": told["id"]}, 400)):
            with self.subTest(bad), self.assertRaises(workbench.Refused) as caught:
                self.desk.do({"action": "choose_encoding", **bad})
            self.assertEqual(caught.exception.status, status)
        self.assertEqual((self.laid, self.started, list(self.shelf.iterdir())), ([], [], []))
        got = self.desk.do({"action": "choose_encoding", "id": told["id"], "encoding": "gb18030"})
        seen = self.seen()
        self.assertEqual((seen["encoding"], seen["picked"]["id"], seen["picked"]["encoding"], seen["picked"]["other_reading"], self.laid),
                         (None, got["picked"], "gb18030", True, ["Name=隆"]))
        with self.assertRaises(workbench.Refused):  # 选过了，那份对照就收了
            self.desk.do({"action": "choose_encoding", "id": told["id"], "encoding": "utf-8"})

    def test_a_file_changed_while_choosing_is_not_taken(self) -> None:
        app_connect._take(self.desk, [self.book])
        told = self.seen()["encoding"]
        self.book.write_bytes(RAW + b"More.\n")
        with self.assertRaisesRegex(workbench.Refused, "变了"):
            self.desk.do({"action": "choose_encoding", "id": told["id"], "encoding": "utf-8"})
        self.assertIsNone(self.seen()["picked"])

    def test_choosing_again_voids_the_sheet_and_the_right_one_reaches_the_book(self) -> None:
        app_connect._take(self.desk, [self.book], "gb18030")
        old, shown = self.seen()["picked"]["id"], self.sheet()
        got = self.desk.do({"action": "reread_source", "pdf": old, "encoding": "utf-8"})
        self.assertNotEqual(got["picked"], old)
        for stale in (lambda: self.desk.ask({"what": "opening_deal", "pdf": old, "plan": PLAN}), lambda: self.desk.do({"action": "reread_source", "pdf": old, "encoding": "utf-8"}),
                      lambda: self.desk.picked_page({"id": old, "no": "1"}), lambda: self.sign(shown["token"])):
            with self.assertRaises(workbench.Refused):
                stale()
        self.assertEqual((self.started, list(self.shelf.iterdir())), ([], []))  # 旧码作废：零建书
        # 报价的依据里写着照哪种读的：别的都一样，编码不同，码就不同
        source = app_deal._picked_source(self.desk, {"pdf": got["picked"]})
        self.assertEqual(source["is"]["编码"], "utf-8")
        ask = {"trial": 1, "cap": "2M", "plan": PLAN}
        codes = {app_deal._opening({**source, "is": {**source["is"], "编码": e}}, ask)[0]["token"] for e in intake.ENCODINGS}
        self.assertEqual(len(codes), 2)

        # 委托、先收着：另起的进程照同一种读
        self.sign(self.sheet()["token"])
        self.assertEqual(self.started[-1][self.started[-1].index("--编码") + 1], "utf-8")
        self.sign("", folder="收着", hold=True)
        argv = self.started[-1]
        self.assertEqual((argv[0], argv[argv.index("--编码") + 1]), ("先收着", "utf-8"))
        self.laid.clear()
        code, said = f.command(*argv)
        self.assertEqual((code, self.laid), (0, ["Name=¡"]), said)
        store = BookStore.open_book(self.shelf / "收着")
        self.addCleanup(store.close)
        self.assertEqual((sources.encoding_of(store), store.read_original_bytes("given_1")), ("utf-8", RAW))
        self.assertEqual(store.read_original_bytes("orig_pdf"), self.desk.picked["pdf"])  # 读者看过的那几页，就是书里的那几页
        self.assertEqual(self.desk.ask({"what": "opening_deal", "book": "收着", "plan": PLAN})["encoding"], "utf-8")  # 收着的那本，付费以前也看得见照哪种读的

    def test_the_command_line_stops_and_says_how_to_write_it(self) -> None:
        folder = self.shelf / "命令"
        for argv in (("先收着", self.book, folder), ("委托", self.book, folder, "--型号", OPUS, "--上限", "2M")):
            with self.subTest(argv[0]):
                code, said = f.command(*argv)
                self.assertEqual((code, folder.exists(), self.laid), (2, False, []), said)
                for words in ("Name=【¡】", "Name=【隆】", "--编码 utf-8 或者 --编码 gb18030", "没有建书"):
                    self.assertIn(words, said)
        code, said = f.command("先收着", self.book, folder, "--编码", "gb18030")
        self.assertEqual((code, self.laid), (0, ["Name=隆"]), said)

    def test_other_files_are_as_before(self) -> None:
        """只有一种读法的不问；不是 TXT 的报价依据一个字不添，写了编码的说用不着。"""
        self.book.write_bytes("他在港口等船，天色已经晚了。".encode("gb18030"))
        app_connect._take(self.desk, [self.book])
        picked = self.seen()["picked"]
        self.assertEqual((picked["encoding"], picked["other_reading"]), ("gb18030", False))
        with self.assertRaisesRegex(workbench.Refused, "没有第二种读法"):
            self.desk.do({"action": "reread_source", "pdf": picked["id"], "encoding": "utf-8"})
        pdf = self.root / "书.pdf"
        pdf.write_bytes(self.desk.picked["pdf"])
        app_connect._take(self.desk, [pdf])
        picked = self.seen()["picked"]
        self.assertEqual((picked["encoding"], picked["other_reading"]), (None, False))
        self.assertEqual(set(app_deal._picked_source(self.desk, {"pdf": picked["id"]})["is"]), {"点选", "次", "书库", "目标", "书名", "原书"})
        with self.assertRaisesRegex(intake.CannotTake, "只有 TXT"):
            intake.prepare(pdf, self.root / "work", "utf-8")


class KeptWithTheBook(unittest.TestCase):
    CONTENT = {"format": "txt", "generated": True, "files": [{"original_id": "given_1", "name": "a.txt"}], "origins": [{"page": 1, "from": "第 1 页"}], "notes": []}

    def test_old_books_have_no_such_line_and_nothing_else_slips_in(self) -> None:
        for more in ({}, {"encoding": "gb18030"}):
            PROGRAM_ARTIFACT_REGISTRY.validate("source_map", {**self.CONTENT, **more})
            with mock.patch.object(sources, "of", return_value={**self.CONTENT, **more}):
                self.assertEqual(sources.encoding_of(None), more.get("encoding", ""))
        for bad in ({"encoding": ""}, {"encoding": 3}, {"路径": "x"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                PROGRAM_ARTIFACT_REGISTRY.validate("source_map", {**self.CONTENT, **bad})


if __name__ == "__main__":
    unittest.main()
