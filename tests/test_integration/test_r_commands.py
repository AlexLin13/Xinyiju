"""改书的命令和工作台：从看到落笔、看单子、点头、处置、退回、重制，两头用的是同一份业务。

命令在本进程里敲，页图是小图；工作台那两条真起子进程。预计 25 秒以内。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.e_publish_books import FIVE, open_translated
from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import ReviseBook
from tests.test_integration.test_e_publish import break_at
from xinyiju import book_app, r_review, workbench
from xinyiju.fake_answers import AnswerBook


class TestCommands(ReviseBook):
    def setUp(self) -> None:
        super().setUp()
        self.opened()
        self.folder, self.ledger = Path(self.store.book_dir), self.tmp / "revise.账"
        self.wreck = self.sid("On the night of the fourth of March")
        self.stamp = self.seen(self.wreck)
        self.disp.close()
        self.fake.close()
        self.store.close()

    def tell(self, *argv, code: int = 0) -> str:
        got, said = f.command(*argv)
        if code is None and got == 5:  # 有缺项要点头的，照它印的那条再敲
            got, said = f.command(*self.again(said))
        self.assertEqual(got, code or 0, said)
        return said

    def again(self, said: str) -> list[str]:
        """照它印出来的那一行敲。"""
        line = [x for x in said.splitlines() if "book.py" in x][-1]
        return f.spoken_args(line)

    def test_from_a_free_edit_to_a_paid_look_and_back(self) -> None:
        said = self.tell("看段", self.folder, self.wreck)
        self.assertIn(f"版：{self.stamp}", said)
        self.assertIn("撞上了沙洲", said)
        self.tell("改译文", self.folder, self.wreck, "--版", "9.9.9", "--字", "x", code=5)
        said = self.tell("改译文", self.folder, self.wreck, "--版", self.stamp, "--换", "夜里=深夜")
        self.assertIn("v0002", said)
        # 只看单子不花钱；照印出来的那条点头，发一次
        said = self.tell("查错", self.folder, self.wreck, "--版", self.version(), "--问", "“沙洲”是哪里的？", "--收件记录", self.ledger)
        self.assertIn("最多 300", said)
        before = len(f.received(self.ledger, "fake_front"))
        confirm = self.again(said)
        said = self.tell(*confirm)
        self.assertIn("C0001.1 改译文", said)
        self.assertIn("你改定过的", said)
        self.tell(*confirm)
        self.assertEqual(len(f.received(self.ledger, "fake_front")), before + 1)
        self.assertIn("v0003", self.tell("处置", self.folder, "--采纳", "C0001.1"))
        self.tell("处置", self.folder, "--采纳", "C0001.1", code=2)
        self.assertIn("第 2 个动作：采纳建议", self.tell("版本", self.folder))
        said = self.tell("回退", self.folder, "v0001")
        self.assertIn(f"{self.wreck}（译文）", said)
        self.assertIn("v0004", self.tell(*self.again(said)))
        first, last = ((self.folder / "web" / v / "index.html").read_bytes() for v in ("v0001", "v0004"))
        self.assertEqual(first, last)
        self.assertNotIn("你改定的", self.tell("看段", self.folder, self.wreck))  # 退回模型稿以后，和网页一样不再说是他改定的
        shutil.rmtree(self.folder / "web" / "v0002")
        self.assertIn("一个字节也不差", self.tell("重制", self.folder, "v0002"))
        self.assertIn("已经是最新的", self.tell("重制", self.folder))

    def test_a_lost_edited_version_comes_back_when_numbers_and_order_differ(self) -> None:
        """段号和书里的先后对不上的段：改定过的那一版丢了，重做的“读者改定”仍标在原来那一段。"""
        store = book_app.BookStore.open_book(self.folder)
        now = book_app.edition.current(store)
        order = [s["segment_id"] for s in now.snapshot["segments"]]
        moved = next(a for a, b in zip(order, sorted(order)) if a != b and now.states[a].state == "译成")
        store.close()
        seen = re.search(r"版：(\S+)", self.tell("看段", self.folder, moved)).group(1)
        self.tell("改译文", self.folder, moved, "--版", seen, "--字", "读者写的一句。", code=None)
        made = self.folder / "web" / "v0002"
        was = {p.relative_to(made): p.read_bytes() for p in made.rglob("*") if p.is_file()}
        shutil.rmtree(made)
        said = self.tell("重制", self.folder, "v0002")
        self.assertIn("另号恢复为 v0003", said)
        self.assertIn("一个字节也不差", said)
        self.assertFalse(made.exists())
        restored = self.folder / "web" / "v0003"
        self.assertEqual({p.relative_to(restored): p.read_bytes() for p in restored.rglob("*") if p.is_file()}, was)

    def version(self) -> str:
        return re.search(r"版：(\S+)", self.tell("看段", self.folder, self.wreck)).group(1)

    def test_deleting_a_note_and_going_on_after_a_break(self) -> None:
        thirty = next(x.split("〔")[0] for x in self.tell("看段", self.folder).splitlines() if "正文" in x and "第 5 页" in x and "第 4" not in x)
        view = self.tell("看段", self.folder, thirty)
        words, stamp = re.search(r"译文：(.*)", view).group(1), re.search(r"版：(\S+)", view).group(1)
        self.assertIn("〔注 2〕", words)
        said = self.tell("改译文", self.folder, thirty, "--版", stamp, "--字", words.replace("〔注 2〕", ""), code=5)
        self.assertIn("照样留在书末", said)
        # 改好以后、出网页以前断了：书是改好的，继续只补网页
        self.assertEqual(f.command(*self.again(said), seams=book_app.Seams(fault_hook=break_at("revised")))[0], 6)
        self.assertIn("还是改以前的", self.tell("进度", self.folder, "--收件记录", self.ledger))
        self.assertIn("v0002", self.tell("继续", self.folder, "--收件记录", self.ledger))
        self.assertNotIn("还是改以前的", self.tell("进度", self.folder, "--收件记录", self.ledger))

    def test_printed_commands_survive_powershell(self) -> None:
        """印出来的命令贴进 Windows PowerShell，程序收到的一个字也不差：弯引号、英文引号、$、反引号、换行、逗号、横线开头、空的。"""
        told = ["--问", "“老罗”说：he said \"no\" and 'x' $HOME `t", "--字", "头一行\n第二行 $1.5 100% \\", "--范围", "1-3,5", "--版", "0.98.148"]
        said = book_app._command("查错", Path("书 架/$甲"), *told, "--指", "", "--换", "-甲=乙")
        want = ["查错", str(Path("书 架/$甲")), *told, "--指=", "--换=-甲=乙"]
        self.assertEqual(f.spoken_args(said), want)
        if (shell := shutil.which("powershell")) is None:
            self.skipTest("这台机器没有 Windows PowerShell")
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; & '{}' -X utf8 -c 'import sys,json;print(json.dumps(sys.argv[1:]))' {}"
        got = subprocess.run([shell, "-NoProfile", "-Command", script.format(sys.executable, said[said.index("查错"):])], capture_output=True)
        self.assertEqual(json.loads(got.stdout), want, got.stderr)

    def test_a_look_that_failed_says_why_and_what_it_cost(self) -> None:
        with mock.patch.object(AnswerBook, "_fix_review", lambda *_: "看不懂。"):
            said = self.tell("查错", self.folder, self.wreck, "--版", self.stamp, "--问", "“沙洲” $在哪", "--收件记录", self.ledger)
            said = self.tell(*self.again(said))
        for part in ("没办成", "“沙洲” $在哪", "花了 20", "退回去重交一次还是不行", "可以再问一次"):
            self.assertIn(part, said)
        self.assertIn("C0002", self.tell("查错", self.folder, self.wreck, "--版", self.stamp, "--问", "沙洲在哪", "--收件记录", self.ledger))

    def test_a_stuck_sheet_never_blocks_free_edits(self) -> None:
        """没备回件的问题把全书停住：话里给得出“放弃”；免费改的照样出网页，放弃以后写明没花钱，再问别的照办。"""
        said = self.tell("查错", self.folder, self.wreck, "--版", self.stamp, "--问", "没有备过的问题", "--收件记录", self.ledger)
        said = self.tell(*self.again(said), code=3)
        self.assertIn("没发出去的不花钱", said)
        give_up = self.again(said)
        self.assertEqual(give_up[0], "放弃")
        self.assertIn("v0002", self.tell("改译文", self.folder, self.wreck, "--版", self.stamp, "--字", "自己改好了。"))
        self.assertIn("还没有收清", self.tell("查错", self.folder, self.wreck, "--版", self.version(), "--问", "沙洲", code=2))
        self.assertIn("没有花钱", self.tell(*give_up))
        self.assertIn("放弃了", self.tell("建议", self.folder))
        self.assertIn("v0002 和现在这份书一样", self.tell("网页", self.folder, code=None))  # 没再改过，不另出
        self.tell("继续", self.folder, "--收件记录", self.ledger)
        said = self.tell("查错", self.folder, self.wreck, "--版", self.version(), "--问", "沙洲在哪", "--收件记录", self.ledger)
        self.assertIn("C0002", said)

    def test_rename_after_delivery(self) -> None:
        self.assertIn("v0002", self.tell("改名", self.folder, "--书名", "海港旧事", "--名", "Aldenbrook=老溪镇"))
        said = self.tell("牵连", self.folder)
        self.assertIn("还写着旧译名“奥尔登布鲁克”", said)
        self.assertIn("--码", said)
        self.assertIn("导读：还写着旧书名“海港书”，现在定的是“海港旧事”", said)
        some = re.findall(r"^  (U\d+|导读)：", said, re.M)
        self.tell("牵连", self.folder, "--不用动", *dict.fromkeys(some))
        self.assertIn("没有找到受牵连的地方", self.tell("牵连", self.folder))


class TestDesk(ReviseBook):
    def wait(self, desk: workbench.Desk, name: str) -> dict:
        end = time.time() + 60
        while desk.still_working():
            self.assertLess(time.time(), end)
            time.sleep(0.1)
        return desk.look(name)["jobs"][-1]

    def test_a_sheet_cut_off_halfway_is_finished_by_going_on_or_given_up(self) -> None:
        """点过头还没发就断了的：接着办就把它收完，不想问了可以放弃。放在别处的书叫法和文件夹名不同，也认得对。"""
        self.opened()
        ask = self.question("On the night of the fourth of March", "“沙洲”是哪里的？")
        r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.disp.close()
        self.fake.close()
        self.store.close()
        desk = workbench.Desk(workbench.Shelf(self.tmp / "书架"))
        name = desk.shelf.register.add(self.tmp / "revise")
        self.assertEqual(name, "别处/revise")
        desk.ledgers[name] = self.tmp / "revise.账"
        seen = desk.look(name)
        self.assertEqual(([c["case"] for c in seen["stuck"]], seen["can"]["go_on"]), (["C0001"], True))
        code, said = f.command("继续", self.tmp / "revise", "--收件记录", self.tmp / "revise.账")  # 这本的页图是替身，只能在本进程里办
        self.assertEqual(code, 0, said)
        self.assertEqual((desk.look(name)["stuck"], desk.look(name)["can"]["go_on"]), ([], False))
        self.assertEqual([a["id"] for a in desk.ask({"what": "revise_advice", "book": name})["advice"]], ["C0001.1"])
        # 又一张断了的，放弃它，后面的才问得了
        with book_app._writing(self.tmp / "revise") as store:
            r_review.accept(store, ask, r_review.offer(store, ask)["token"])
        self.assertIn("没有花钱", desk.do({"action": "revise_give_up", "book": name, "case": "C0002"})["said"])
        self.assertEqual([c["state"] for c in desk.ask({"what": "revise_advice", "book": name})["cases"]], ["交回了", "放弃了"])
        self.assertEqual(desk.ask({"what": "revise_offer", "book": name, "look": ask})["case"], "C0003")
        # 牵连单子上每一处都带着现在的字和看的是哪一版，照着点“不用动”就收得下；注还说清落在哪一段
        seen = desk.ask({"what": "revise_names", "book": name})["names_seen"]
        desk.do({"action": "revise", "book": name, "make": False, "items": [{"do": "改译名", "seen": seen, "source": "Aldenbrook", "scope": None, "text": "老溪镇"}]})
        items = desk.ask({"what": "revise_ripple", "book": name})["items"]
        self.assertTrue(items)
        for i in items:
            self.assertTrue("奥尔登布鲁克" in i["text"] and i["seen"], i)
            self.assertEqual(bool(i["home"]), i["id"].startswith("A"))
        done = desk.do({"action": "revise", "book": name, "make": False, "items": [{"do": "不用动", "id": i["id"], "seen": i["seen"]} for i in items]})
        self.assertEqual(done["ripple"], 0, done)

    def test_paid_look_through_the_desk(self) -> None:
        self.opened()
        ask = self.question("On the night of the fourth of March", "“沙洲”是哪里的？")
        self.disp.close()
        self.fake.close()
        self.store.close()
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        desk.ledgers["revise"] = self.tmp / "revise.账"
        look = lambda what, **more: desk.ask({"what": what, "book": "revise", **more})  # noqa: E731
        offer = look("revise_offer", look=ask)
        self.assertEqual((offer["case"], offer["kind"], (offer["most"] - offer["spent"]) / offer["per"]), ("C0001", "查错", 300))
        with self.assertRaises(workbench.Refused):
            desk.do({"action": "revise_ask", "book": "revise", "look": ask, "token": "0" * 12})
        desk.do({"action": "revise_ask", "book": "revise", "look": ask, "token": offer["token"]})
        job = self.wait(desk, "revise")
        self.assertEqual(job["code"], 0, job["said"])
        (one,) = look("revise_advice")["advice"]
        self.assertEqual((one["state"], look("revise_segment", id=ask["id"])["advice"][0]["id"]), ("待定", one["id"]))
        done = desk.do({"action": "revise_decide", "book": "revise", "picks": [{"id": one["id"], "choice": "采纳"}], "make": False})
        self.assertEqual((done["done"]["number"], done["behind"], done["making"]), (1, True, False))
        self.assertTrue(desk.look("revise")["web"]["behind"])

    def test_edit_preview_make_and_go_back(self) -> None:
        store = open_translated(self, FIVE, published=True)
        root = make_temp_dir("desk_")
        self.addCleanup(rmtree_safe, root)
        store.close()
        shutil.copytree(store.book_dir, root / "五页")
        desk = workbench.Desk(workbench.Shelf(root))
        look = lambda what, **more: desk.ask({"what": what, "book": "五页", **more})  # noqa: E731
        rows = {r["id"]: r for r in look("revise_book", page=1)["segments"]}
        self.assertEqual(list(rows), ["U0001", "U0002", "U0003"])
        item = {"do": "改译文", "id": "U0002", "seen": rows["U0002"]["seen"], "text": "工作台改的。"}
        self.assertEqual(look("revise_preview", items=[item])["changes"][0]["after"]["words"], "工作台改的。")
        made = desk.do({"action": "revise", "book": "五页", "items": [item]})
        self.assertTrue(made["making"])
        self.assertEqual(self.wait(desk, "五页")["code"], 0)
        self.assertEqual(desk.look("五页")["web"]["versions"], ["v0001", "v0002"])
        again = desk.do({"action": "revise", "book": "五页", "items": [item]})
        self.assertEqual((again["done"], again["outdated"]), (None, ["U0002"]))
        seven = look("revise_segment", id="U0007")
        cut = {"do": "改译文", "id": "U0007", "seen": seven["seen"], "text": seven["words"].replace("〔注 20〕", "")}
        asked = desk.do({"action": "revise", "book": "五页", "items": [cut], "make": False})
        self.assertEqual((asked["done"], len(asked["asks"])), (None, 1))
        self.assertEqual(desk.do({"action": "revise", "book": "五页", "items": [cut], "confirm": asked["confirm"], "make": False})["done"]["number"], 2)
        offer = look("revise_back", version="v0001")
        desk.do({"action": "revise_back", "book": "五页", "version": "v0001", "token": offer["token"]})
        self.assertEqual(self.wait(desk, "五页")["code"], 0)
        self.assertEqual([(v["version"], v["back_to"]) for v in look("revise_versions")["versions"]],
                         [("v0001", ""), ("v0002", ""), ("v0003", "v0001")])
        with self.assertRaises(workbench.Refused):  # 一路办的快捷样书没有备查错的回件
            look("revise_offer", look={"kind": "查错", "id": "U0002", "seen": look("revise_segment", id="U0002")["seen"], "question": "?"})
        for what in ("revise_ripple", "revise_uses"):
            look(what, old="税")


if __name__ == "__main__":
    unittest.main()
