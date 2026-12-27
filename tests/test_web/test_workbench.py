"""工作台的门：谁能看、谁能按，收什么、不收什么。不开浏览器，不办书；整本书的走法在整线测试里。"""

from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import apart, book_app, credentials, reader, workbench
from xinyiju.storage import BookStore


class WorkbenchCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("bench_")
        self.addCleanup(rmtree_safe, self.root)
        self.shelf = self.root / "我的 书架"
        self.desk = workbench.Desk(workbench.Shelf(self.shelf))
        self.started: list[tuple] = []
        patcher = mock.patch.object(workbench, "Job", self.fake_job)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_job(self, action, argv, **_):
        self.started.append((action, argv))
        return mock.Mock(action=action, running=True, facts=lambda: {
            "action": action, "running": True, "code": None, "said": ""})

    def put_book(self, name: str) -> Path:
        store = BookStore.create_book(self.shelf / name, book_id=f"book-{len(name)}", title=name, selected_connector_name="fake_main",
                                      selected_model="fake-m1", budget_limit_micros=10_000_000)
        store.close()
        return self.shelf / name


class TestTheDoor(WorkbenchCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = workbench.Server(self.desk)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.good = {"Host": self.server.host, "Cookie": f"{self.server.cookie}={self.server.pass_key}"}

    def ask(self, method: str, path: str, headers: dict, body: bytes = b""):
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            link.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers.items():
                link.putheader(name, value)
            if method == "POST":
                link.putheader("Content-Length", str(len(body)))
            link.endheaders(body or None)
            reply = link.getresponse()
            return reply.status, dict(reply.getheaders()), reply.read()
        finally:
            link.close()

    def test_a_shelf_that_goes_away_mid_read_is_not_a_program_fault(self) -> None:
        self.shelf.mkdir(exist_ok=True)

        def gone(*_: object) -> bytes:
            self.shelf.rename(self.root / "拔掉了")
            raise FileNotFoundError("book.sqlite3")

        with mock.patch.object(workbench.Desk, "overview", side_effect=gone):
            status, _, body = self.ask("GET", "/shelf", self.good)
        self.assertEqual(status, 404)
        self.assertIn("书架现在打不开", json.loads(body)["error"])
        (self.root / "拔掉了").rename(self.shelf)
        with mock.patch.object(workbench.Desk, "overview", side_effect=FileNotFoundError("x")):
            self.assertEqual(self.ask("GET", "/shelf", self.good)[0], 500)  # 书架还在，那就真是程序出错

    def test_only_loopback_and_the_ticket_works_once(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        ticket = self.server.url.split(self.server.host, 1)[1]
        host = {"Host": self.server.host}
        self.assertEqual(self.ask("GET", "/", host)[0], 403)
        self.assertEqual(self.ask("GET", "/?k=wrong", host)[0], 403)
        self.assertEqual(self.ask("GET", ticket, {"Host": "evil.example"})[0], 403)
        status, headers, _ = self.ask("GET", ticket, host)
        self.assertEqual((status, headers["Location"]), (303, "/"))
        self.assertIn("HttpOnly; SameSite=Strict", headers["Set-Cookie"])
        self.assertEqual(self.ask("GET", ticket, host)[0], 403)  # 留在浏览器历史里的网址不能再用
        cookie = headers["Set-Cookie"].split(";")[0]
        status, headers, page = self.ask("GET", "/", {**host, "Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("新译局工作台", page.decode("utf-8"))
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        for path, kind in (("/look.css", "text/css"), ("/workbench.css", "text/css"), ("/workbench.js", "text/javascript"), ("/workbench_base.js", "text/javascript")):  # 网页另外几个文件，走同一道门
            self.assertEqual(self.ask("GET", path, host)[0], 403)
            status, headers, _ = self.ask("GET", path, {**host, "Cookie": cookie})
            self.assertEqual((status, headers["Content-Type"]), (200, f"{kind}; charset=utf-8"))
        self.assertEqual(self.ask("GET", "/workbench.py", {**host, "Cookie": cookie})[0], 404)

    def test_other_pages_can_neither_read_nor_press(self) -> None:
        self.put_book("甲")
        body = json.dumps({"action": "stop", "book": "甲"}).encode()
        right = {**self.good, "Origin": f"http://{self.server.host}", "X-Workbench": "1", "Content-Type": "application/json"}
        for name, value in (("Origin", "http://evil.example"), ("Origin", "null"), ("Origin", None), ("Cookie", None),
                            ("Cookie", f"{self.server.cookie}=x"), ("Host", "evil.example"), ("X-Workbench", None),
                            ("Content-Type", "text/plain")):
            with self.subTest(name=name, value=value):
                headers = {k: v for k, v in {**right, name: value}.items() if v is not None}
                self.assertEqual(self.ask("POST", "/do", headers, body)[0], 403)
        for path in ("/shelf", "/book?name=x", "/page?name=x&no=1"):
            self.assertEqual(self.ask("GET", path, {"Host": self.server.host})[0], 403)
        self.assertEqual(self.started, [])
        self.assertEqual(self.ask("GET", "/do", self.good)[0], 404)  # 看的请求不改任何东西
        self.assertEqual(self.ask("POST", "/do", right, body)[0], 200)  # 邻近的正常例：真从本页按的办得成
        self.assertEqual(self.started, [("停止", ["停止", str(self.shelf / "甲")])])

    def test_no_paths_no_foreign_books(self) -> None:
        outside = self.root / "别处"
        BookStore.create_book(outside, book_id="o", title="别处", selected_connector_name="fake_main",
                              selected_model="fake-m1", budget_limit_micros=1).close()
        for name in ("..%2F%E5%88%AB%E5%A4%84", "%2E%2E", "", "%E5%88%AB%E5%A4%84"):
            self.assertEqual(self.ask("GET", f"/book?name={name}", self.good)[0], 404, name)
        self.assertEqual(self.ask("GET", "/page?name=x&no=../1", self.good)[0], 404)
        self.assertEqual(self.ask("GET", "/../README.md", self.good)[0], 404)
        self.assertEqual(self.ask("GET", "/page?name=" + "x" * 10 + "&no=1", self.good)[0], 404)

    def test_a_page_holding_another_book_is_told_so(self) -> None:
        """号对不上的单说一声，页面好把手上那本清掉；别的拒绝不带这个记号。"""
        self.put_book("jia")
        status, _, said = self.ask("GET", "/book?name=jia&id=another", self.good)
        self.assertEqual((status, json.loads(said)["other_book"]), (409, True))
        self.assertFalse(json.loads(self.ask("GET", "/book?name=yi", self.good)[2])["other_book"])


class TestThePageItself(unittest.TestCase):
    """页面几个文件只核结构和关键字样；好不好用在 test_workbench_browser。"""

    def setUp(self) -> None:
        folder = Path(workbench.__file__).parent
        self.html, self.css = ((folder / f"workbench.{x}").read_text(encoding="utf-8") for x in ("html", "css"))
        self.js = "\n".join((folder / x).read_text(encoding="utf-8") for x in workbench.SCRIPTS)

    def test_words_are_never_taken_as_markup_and_no_key_box(self) -> None:
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "srcdoc"):
            self.assertNotIn(bad, self.js)
        self.assertNotRegex(self.html + self.js, r"(?i)type[\"'=: ]+password")
        self.assertNotRegex(self.html, r"(?i)<style|<script>| style=| on[a-z]+=")
        self.assertNotRegex(self.html + self.css + self.js, r"https?://\S|@import")  # 说“从 https:// 开始填写”的不是网址

    def test_usd_estimate_identifies_the_source_of_actual_charges(self) -> None:
        self.assertIn("按所填费率估算：${usd}。不是实际扣费，实际扣费以服务商账单为准", self.js)
        self.assertIn("hint(usdWords(a.usd))", self.js)
        self.assertIn("p(offer.usd ? usdWords(offer.usd) : \"费用未知", self.js)

    def test_money_is_named_by_what_the_book_says(self) -> None:
        for words in ("离线样书", "接收", "会产生费用", "不是实际扣费", "请查看任务栏", "不再补发", "两次可能都收费"):
            self.assertIn(words, self.js)

    def test_every_registered_action_is_wired_and_nothing_else_is_called(self) -> None:
        reading = {*reader.DO, *reader.LOOK}  # 阅读页自己的几样由它自己的脚本叫
        page = (Path(reader.__file__).parent / "reader.js").read_text(encoding="utf-8")
        self.assertEqual({x for x in reading if f'"{x}"' not in page}, set())
        known = {name for m in workbench.book_app.more() for name in (*m.DO, *m.LOOK)} - reading
        own = {"open", "read", "stop", "go_on", "accept_start", "accept_quote", "rename", "new_web", "drop_half_web", "names", "switch_shelf", "spots", "last_read"}
        self.assertEqual({x for x in known | own if f'"{x}"' not in self.js}, set())
        called = set(re.findall(r'(?:action: |look\(|lookAll\(|doHere\()"([a-z_]+)"', self.js))
        self.assertEqual(called - known - own, set())

    def test_the_page_never_names_a_book_without_its_number(self) -> None:
        naming = re.findall(r"\bbook: (?!null)[^{}]*", self.js)
        self.assertTrue(naming)
        for one in naming:
            self.assertRegex(one, r"^book: [^,]+, book_id: ")
        self.assertRegex(self.js, r"pageUrl = .*&id=")


class TestTheDesk(WorkbenchCase):
    def test_remember_only_this_user(self):
        other = self.root / "乙"
        other.mkdir()
        with mock.patch.object(workbench.connections, "home", return_value=self.root / "家"), mock.patch.object(workbench, "pick", return_value=other):
            desk = workbench.Desk(workbench.Shelf(self.shelf), remember=True)
            desk.do({"action": "switch_shelf"})
            self.assertEqual(workbench.default_shelf(), other)
            with mock.patch.object(workbench.connections, "home", return_value=self.root / "另一个家"):
                self.assertNotEqual(workbench.default_shelf(), other)
            other.rename(self.root / "迁走")
            lost = workbench.open_desk()
            self.assertTrue(lost.overview()["reselect"])
            with self.assertRaisesRegex(workbench.Refused, "切换书架"):
                lost.do({"action": "open"})
            with self.assertRaisesRegex(workbench.Refused, "上次的书架打不开"):  # 命令行也不拿别处的、空的顶替
                workbench.default_shelf()
            self.assertFalse(other.exists())

    def refused(self, says: str, **ask) -> None:
        with self.assertRaises(workbench.Refused) as caught:
            self.desk.do(ask)
        self.assertIn(says, str(caught.exception))
        self.assertEqual(self.started, [])

    def test_opening_takes_a_sample_and_a_plain_folder_name(self) -> None:
        sample = self.desk.overview()["samples"][0]["id"]
        good = {"action": "open", "staged": False, "sample": sample, "title": "--书", "folder": "新书"}
        self.refused("只能办内置的示例书", **{**good, "sample": "../别的.pdf"})
        self.refused("书名", **{**good, "title": "  "})
        for bad in ("", "..", "a/b", "a\\b", "c:x", ".藏", "尾点.", "NUL", "com1.txt", None, 3):
            with self.subTest(bad=bad):
                self.refused("文件夹名", **{**good, "folder": bad})
        self.refused("秒数", **{**good, "slow": 99})
        self.put_book("有了")
        self.refused("已经有", **{**good, "folder": "有了"})
        self.refused("没有这个动作", action="rm", book="有了")

        self.desk.do(good)
        ((action, argv),) = self.started
        self.assertEqual(action, "开办")
        self.assertEqual(argv[2:], [str(self.shelf / "新书"), "--书名=--书"])
        self.assertEqual(Path(argv[1]).name, "薄线_五页.pdf")
        self.assertEqual(self.desk.overview()["opening"], ["新书"])
        self.desk.do({"action": "stop", "book": "有了"})
        (self.shelf / "有了").rename(self.root / "搬走了")
        self.assertEqual(self.desk.overview()["opening"], ["新书"])  # 办过事又不见了的书，不能说成正在建

    def test_the_staged_steps_become_the_same_commands(self) -> None:
        self.desk.do({"action": "open", "sample": self.desk.overview()["samples"][1]["id"], "title": "", "folder": "新", "trial": 3, "pages": "1-3"})
        self.assertEqual(self.started.pop(), ("委托", ["委托", "海港小书", str(self.shelf / "新"), "--试读", "3", "--范围=1-3"]))
        self.put_book("甲")
        good = {"action": "accept_quote", "book": "甲", "token": "0123456789ab"}
        for bad in ({"token": "--作废半份"}, {"token": None}, {"choices": {"--上限": True}}, {"choices": {"U0001": "yes"}}, {"cap": ["1"]}):
            with self.subTest(bad=bad), self.assertRaises(workbench.Refused):
                self.desk.do({**good, **bad})
        self.assertEqual(self.started, [])
        self.desk.do({**good, "cap": "500", "gaps": "照做", "choices": {"U0001": True, "U0009": False}})
        self.assertEqual(self.started.pop()[1][2:], [
            "--码", "0123456789ab", "--上限=500", "--缺页=照做", "--译", "U0001", "--不译", "U0009"])
        self.desk.jobs.clear()
        self.desk.do({"action": "new_web", "book": "甲", "modes": {"U0003": "整页", "U0007": "裁图"}, "confirm": "0123456789ab"})
        self.assertEqual(self.started.pop()[1][2:], ["--确认缺项", "0123456789ab", "--整页", "U0003", "--裁图", "U0007"])
        self.desk.jobs.clear()
        for bad in ({"action": "new_web", "modes": {"--上限": "整页"}}, {"action": "new_web", "modes": {"U0003": "半页"}},
                    {"action": "drop_half_web"}, {"action": "drop_half_web", "version": "../v0001"}):
            with self.subTest(bad=bad), self.assertRaises(workbench.Refused):
                self.desk.do({"book": "甲", **bad})
        self.desk.do({"action": "drop_half_web", "book": "甲", "version": "v0002"})
        self.assertEqual(self.started.pop()[1][2:], ["--作废半份", "v0002"])
        self.desk.jobs.clear()
        self.desk.do({**good, "gaps": "", "notes": False, "guide": False, "keep_missing": False})
        self.assertEqual(self.started.pop()[1][4:], ["--不要注", "--不要导读", "--交书前问我"])
        self.desk.jobs.clear()
        self.desk.do({**good, "keep_missing": True})  # 缺口照实标出是默认的，没抄出来的页不选也行
        self.assertEqual(self.started.pop()[1][4:], [])
        with self.assertRaisesRegex(workbench.Refused, "写得不对"):
            self.desk.do({**good, "notes": "no"})
        for action in ("rename",):  # 一路办到底的书没有单子，也没有译名表
            with self.assertRaisesRegex(workbench.Refused, "没有译名表"):
                self.desk.do({"action": action, "book": "甲", "title": "x"})
        with self.assertRaisesRegex(workbench.Refused, "没有等待确认的报价"):
            self.desk.sheet("甲", {})
        with self.assertRaisesRegex(workbench.Refused, "还没有译名表"):
            self.desk.ask({"what": "names", "book": "甲"})

    def test_every_request_naming_a_book_checks_its_number(self) -> None:
        """切书以后旧页面还拿着先前那本的号：看也好、做也好，每一样都要当场拒绝。新登记的动作自动算在内。"""
        self.put_book("jia")
        stale = {"book": "jia", "book_id": "another"}
        ways = {f"看 {w}": lambda w=w: self.desk.ask({"what": w, **stale}) for w in {"names", *(n for m in workbench.book_app.more() for n in m.LOOK)}}
        ways |= {f"做 {a}": lambda a=a: self.desk.do({"action": a, **stale}) for a in {
            "read", "stop", "go_on", "accept_start", "accept_quote", "rename", "new_web", "drop_half_web", *(n for m in workbench.book_app.more() for n in m.DO)}}
        ways |= {"单子": lambda: self.desk.sheet("jia", stale), "书": lambda: self.desk.look("jia", "another"), "原页": lambda: self.desk.page_image("jia", 1, "another")}
        with mock.patch.object(workbench.bookshelf, "book_id_of", return_value="book-3"):  # 不用几十次开库
            for name, go in ways.items():
                with self.subTest(name), self.assertRaises(workbench.OtherBook):
                    go()
        self.assertEqual(self.started, [])

    def test_one_worker_per_book_but_stop_always_gets_through(self) -> None:
        self.put_book("甲")
        self.desk.do({"action": "go_on", "book": "甲", "slow": 1})
        for action in ("go_on", "new_web"):
            with self.assertRaises(workbench.Refused):
                self.desk.do({"action": action, "book": "甲"})
        self.desk.do({"action": "stop", "book": "甲"})
        self.assertEqual([a for a, _ in self.started], ["继续", "停止"])
        with self.assertRaises(workbench.Refused):  # 连点两次停止只提一次
            self.desk.do({"action": "stop", "book": "甲"})
        self.put_book("乙")
        self.desk.do({"action": "go_on", "book": "乙"})  # 别的书不受影响
        self.assertEqual(self.desk.still_working(), ["甲", "乙"])

    def test_each_command_has_its_own_number(self) -> None:
        """起一条命令交回它的号，进度里也是这个号；“做好就打开”只认它，别的动作做好的不算。"""
        self.put_book("甲")
        first = self.desk.do({"action": "new_web", "book": "甲"})["job"]
        self.assertEqual([(j["id"], j["why"]) for j in self.desk.look("甲")["jobs"]], [(first, "")])
        self.desk.jobs.clear()
        self.assertGreater(self.desk.do({"action": "go_on", "book": "甲"})["job"], first)

    def test_why_a_command_stopped_is_told_apart_without_guessing(self) -> None:
        """清单对不上和有缺项都是退出码 5：命令另写一行说是哪一种，页面拿到的话里没有这一行。读者自己敲的不写。"""
        def halted(why: str, cause: Exception | None = None) -> tuple[int, str]:
            def work(*_: object) -> None:
                raise book_app.Halt(book_app.UNCONFIRMED, "先停下。", why) from cause

            out = io.StringIO()
            with mock.patch.object(book_app._App, "progress", work):
                return book_app.main(["进度", str(self.root)], out=out), out.getvalue()

        gaps = book_app.e_publish.NeedsConfirmation({}, "0123456789ab")
        for why, cause, want in (("list", None, "list"), ("", gaps, "gaps"), ("", ValueError("别的"), "")):
            with self.subTest(want), mock.patch.dict(os.environ, {book_app.FOR_DESK: "1"}):
                code, said = halted(why, cause)
                self.assertEqual((code, workbench._split_why(said)[1], workbench._split_why(said)[0].strip()), (5, want, "先停下。"))
        self.assertEqual(halted("list"), (5, "先停下。\n"))
        self.assertEqual(workbench._split_why("书里写着 #停在：list 这几个字。"), ("书里写着 #停在：list 这几个字。", ""))

    def test_amounts_are_typed_the_way_the_page_takes_them(self) -> None:
        self.assertEqual([book_app._amount(x) for x in ("800K", "2.5M", "1,000,000", "1，000", "80万", "1.2345万", " 85317 Token ")], ["800K", "2.5M", "1000000", "1000", "800000", "12345", "85317"])
        for bad in ("", "10,00", "1,0000", "1,000,00", "0", "0万", "万", "-5", "1.5元", "1e6", "1K万", "12345678901234", "Token"):
            with self.subTest(bad), self.assertRaises(argparse.ArgumentTypeError):
                book_app._amount(bad)

    def test_shelf_does_not_follow_directory_links(self) -> None:
        outside = self.put_book("原书")
        external = self.root / "别处"
        outside.rename(external)
        link = self.shelf / "联接"
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(external), str(link))
        else:
            link.symlink_to(external, target_is_directory=True)
        self.assertEqual(self.desk.overview()["books"], [])
        self.refused("没有这本书", action="stop", book=link.name)
        self.refused("必须直接放在书架里", action="open", sample=self.desk.overview()["samples"][0]["id"],
                     folder=link.name, title="新书")

    def test_changing_the_shelf_moves_nothing_and_never_leaves_a_working_book(self) -> None:
        """切换书架只换看哪一处；还有书在办不换；路径只由本机窗口来，网页只能点这一回用过的第几处。"""
        self.put_book("甲")
        other = self.root / "另一个 书库"
        BookStore.create_book(other / "乙", book_id="b", title="乙", selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=1).close()
        with mock.patch.object(workbench, "pick", return_value=other) as asked:
            self.desk.jobs["甲"] = [self.fake_job("继续", [])]
            self.refused_once("还有书正在办理：甲", action="switch_shelf")
            asked.assert_not_called()
            self.desk.jobs.clear()
            self.assertEqual(self.desk.do({"action": "switch_shelf"}), {"shelf": str(other.resolve()), "from": str(self.shelf.resolve()), "left": [], "said": ""})
            asked.return_value = other / "乙"
            self.refused_once("不是书架", action="switch_shelf")
        seen = self.desk.overview()
        self.assertEqual((seen["books"], [r["place"] for r in seen["recent"]]), (["乙"], [str(self.shelf.resolve())]))
        for bad in (1, -1, True, "0", str(self.shelf)):
            self.refused_once("没有这个书架", action="switch_shelf", number=bad)
        self.desk.do({"action": "switch_shelf", "number": 0})
        self.assertEqual((self.desk.overview()["books"], (other / "乙" / BookStore.DB_FILENAME).is_file()), (["甲"], True))

    def refused_once(self, says: str, **ask) -> None:
        with self.assertRaisesRegex(workbench.Refused, says):
            self.desk.do(ask)

    def test_missing_default_ledger_points_to_original_command(self) -> None:
        self.put_book("甲")
        with mock.patch.object(workbench, "_missing_ledger", return_value=True):
            seen = self.desk.look("甲")
            self.assertIn("--收件记录", seen["ledger_notice"])
            self.assertFalse(seen["can"]["go_on"])
            self.refused("--收件记录", action="go_on", book="甲")
            self.refused("--收件记录", action="accept_quote", book="甲", token="0123456789ab")

    def test_what_a_command_said_loses_the_command_and_nothing_else(self) -> None:
        said = "接着办。想看进度或停下来，另开一个窗口敲：\npython scripts/book.py 进度 x\n网页 v0004 只发布了一半，没有动它。要放弃这半份（只挪开，不删），请敲：\npython scripts/book.py 网页 x --作废半份 v0004"
        self.assertEqual(workbench._without_commands(said), "接着办。\n网页 v0004 只发布了一半，没有动它。")
        self.assertEqual(workbench._without_commands("试读已完成。看报价请敲：\npython scripts/book.py 开工单 x"), "试读已完成。")
        there = Path("试 用").resolve()
        for python in ("..\\运行环境\\python.exe scripts/book.py", f'& "{there / "运行环境" / "python.exe"}" "{there / "程序" / "scripts" / "book.py"}"'):  # 程序包里的写法
            self.assertEqual(workbench._without_commands(f"停住了。接着办请敲：\n{python} 继续 x"), "停住了。")
        self.assertEqual(workbench._without_commands("原书里写着 python 和 book.py，照译。"), "原书里写着 python 和 book.py，照译。")

    def test_printed_commands_name_the_python_that_came_with_the_package(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            root, own = Path(home) / "程序", Path(home) / "运行环境" / "python.exe"
            root.mkdir()
            own.parent.mkdir()
            with mock.patch.object(book_app, "REPO_ROOT", root):
                self.assertEqual(book_app._python(), "python")  # 没有自带的
                own.touch()
                self.assertEqual(book_app._python(), "python")  # 有，但是现在用的不是它
                with mock.patch.object(sys, "executable", str(own)):
                    self.assertEqual(book_app._python(), f'& "{own}"')
                    self.assertTrue(book_app._command("继续", Path("书 夹")).startswith(f'& "{own}" "{root}'))
                    with mock.patch.object(Path, "cwd", return_value=root):
                        self.assertEqual(book_app._command("继续", Path("书 夹")), '..\\运行环境\\python.exe scripts/book.py 继续 "书 夹"')

    def test_confirm_code_is_checked_for_shape_only_here(self) -> None:
        """码对不对由命令层照当前依据核；这里只拦明显不是码的。"""
        self.put_book("甲")
        self.refused("确认码", action="go_on", book="甲", confirm="--作废半份")
        self.desk.do({"action": "go_on", "book": "甲", "confirm": "0123456789ab"})
        self.assertEqual(self.started[0][1][2:], ["--确认缺项", "0123456789ab"])


class TestWhichShelf(WorkbenchCase):
    """进哪个书架：头一次说清楚，上次的打不开就说打不开，绝不拿空架顶替；换走以前交代手上的事。"""

    def setUp(self) -> None:
        super().setUp()
        self.home, self.user = self.root / "设置", self.root / "用户"
        for patcher in (mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.home)}), mock.patch.object(Path, "home", return_value=self.user)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def switch(self, desk: workbench.Desk, to: Path | None = None, **more) -> dict:
        with mock.patch.object(workbench, "pick", return_value=to):
            return desk.do({"action": "switch_shelf", **more})

    def test_the_first_time_says_where_and_makes_nothing(self) -> None:
        usual = self.user / "新译局书架"
        seen = workbench.open_desk().overview()
        self.assertEqual((seen["first"], seen["shelf"], seen["shelf_name"], seen["made"], seen["reselect"]), (True, str(usual), "新译局书架", False, False))
        self.assertFalse(usual.exists())
        self.assertFalse(self.home.exists())
        desk = workbench.open_desk()
        self.assertEqual(self.switch(desk, keep=True)["shelf"], str(usual))
        self.assertFalse(desk.overview()["first"])
        again = workbench.open_desk().overview()
        self.assertEqual((again["first"], again["shelf"], again["made"]), (False, str(usual), True))

    def test_putting_the_first_book_in_counts_as_choosing(self) -> None:
        desk = workbench.open_desk()
        self.assertEqual(desk.new_place("新书"), self.user / "新译局书架" / "新书")
        self.assertFalse(workbench.open_desk().first)

    def test_a_shelf_that_goes_away_is_never_shown_as_an_empty_one(self) -> None:
        self.put_book("甲")
        desk = workbench.open_desk()
        self.switch(desk, self.shelf)
        away = self.shelf.rename(self.root / "拔掉了")
        for one in (desk, workbench.open_desk()):  # 开着的时候没了，和下次打开时不在
            seen = one.overview()
            self.assertEqual((seen["reselect"], seen["shelf"], seen["books"], seen["first"]), (True, str(self.shelf), [], False))
            self.assertIn("文件夹不见了", seen["why_shut"])
            self.assertEqual(one.ask({"what": "shelf"})["rows"], [])
            for act in (lambda: one.new_place("新书"), lambda: one.do({"action": "open"}), lambda: self.switch(one, keep=True)):
                with self.assertRaisesRegex(workbench.Refused, "打不开"):
                    act()
            self.assertFalse(self.shelf.exists())
        away.rename(self.shelf)  # 插回来就接着用，不用重选
        self.assertEqual((desk.overview()["books"], desk.overview()["reselect"]), (["甲"], False))

    def test_why_it_will_not_open(self) -> None:
        why = workbench.bookshelf.why_shut
        self.root.joinpath("文件").write_bytes(b"")
        self.assertIn("是一个文件", why(self.root / "文件"))
        self.assertIn("一本书自己的文件夹", why(self.put_book("甲")))
        with mock.patch.object(workbench.bookshelf.os.path, "exists", return_value=False), \
                mock.patch.object(workbench.bookshelf.os, "scandir", side_effect=FileNotFoundError):  # 不真去网上找那台电脑
            self.assertIn("没有 Q: 盘", why(Path("Q:" + "/书架")))
            self.assertIn("连不上", why(Path("//nas/书/书架")))
        with mock.patch.object(workbench.bookshelf.os, "scandir", side_effect=PermissionError):
            self.assertIn("没有权限", why(self.shelf))
            seen = workbench.open_desk(self.shelf).overview()
            self.assertEqual((seen["reselect"], seen["books"]), (True, []))

    def test_a_record_nobody_can_read_is_set_aside_only_when_a_new_one_is_chosen(self) -> None:
        self.home.mkdir()
        for bad in ("{坏的", '{"path": 3}', '{"path": "相对/的"}', '{"path": null, "others": [1]}'):
            (self.home / "上次书库.json").write_text(bad, encoding="utf-8")
            seen = workbench.open_desk().overview()
            self.assertEqual((seen["reselect"], seen["shelf"]), (True, ""), bad)
            self.assertIn("书没有改动", seen["why_shut"])
            self.assertEqual((self.home / "上次书库.json").read_text(encoding="utf-8"), bad)
        (self.home / "上次书库.json").write_text("{坏的", encoding="utf-8")
        self.put_book("甲")
        self.switch(workbench.open_desk(), self.shelf)
        self.assertEqual(len(list(self.home.glob("上次书库.json.读不懂-*"))), 1)
        self.assertEqual(workbench.open_desk().overview()["books"], ["甲"])

    def test_leaving_says_which_books_still_have_something_out(self) -> None:
        for name, outcome in (("没事的", None), ("等回件的", "in_flight"), ("不明的", "uncertain")):
            self.put_book(name)
        other = self.root / "另一处" / "我的 书架"  # 名字一样，不是一个书架
        other.mkdir(parents=True)
        desk = workbench.open_desk(self.shelf)
        desk.remember_shelf = True
        left = {"等回件的": {"in_flight": 2}, "不明的": {"uncertain": 1}}
        with mock.patch.object(workbench.book_app, "_unsettled", lambda store: left.get(store.get_book_meta()["title"], {})):
            got = self.switch(desk, other)
        words = {b["name"]: b["words"] for b in got["left"]}
        self.assertEqual(sorted(words), ["不明的", "等回件的"])
        self.assertIn("2 件在途，等待响应", words["等回件的"])
        self.assertIn("1 件未收到有效响应，结果不明", words["不明的"])
        self.assertEqual((got["from"], self.started), (str(self.shelf), []))  # 哪一边都没有替他续办
        seen = workbench.open_desk().overview()  # 关了重开，去向还在
        (back,) = seen["recent"]
        self.assertEqual((seen["shelf"], seen["shelf_name"], back["place"], back["name"]), (str(other), "我的 书架", str(self.shelf), "我的 书架"))
        self.assertEqual([b["name"] for b in back["left"]], sorted(words, key=[b["name"] for b in got["left"]].index))
        self.assertEqual(self.switch(workbench.open_desk(), number=0)["shelf"], str(self.shelf))
        self.assertEqual([r["place"] for r in workbench.open_desk().overview()["recent"]], [str(other)])

    def test_a_shelf_that_cannot_be_written_can_still_be_read(self) -> None:
        self.put_book("甲")
        with mock.patch.object(workbench.bookshelf, "can_write", return_value=False), \
                mock.patch.object(workbench.bookshelf.Register, "_save", side_effect=PermissionError):
            desk = workbench.open_desk(self.shelf)
            self.assertTrue(desk.overview()["read_only"])
            (row,) = desk.ask({"what": "shelf"})["rows"]
            self.assertEqual((row["title"], desk.do({"action": "shelf_open", "book": "甲", "book_id": "book-1"})["title"]), ("甲", "甲"))
            with self.assertRaisesRegex(workbench.Refused, "不能加入新书"):
                desk.new_place("新书")

    def test_when_the_choice_cannot_be_kept_it_says_so(self) -> None:
        self.put_book("甲")
        desk = workbench.open_desk()
        with mock.patch("xinyiju.storage.changing_json", side_effect=PermissionError):
            got = self.switch(desk, self.shelf)
        self.assertIn("没有记住", got["said"])
        self.assertEqual(desk.overview()["books"], ["甲"])


class TestApart(WorkbenchCase):
    """独立环境：说明放在设置目录里，书架照它说的，钥匙另起名字；没有说明的照旧。"""

    def at(self, home: Path):
        return mock.patch.dict(os.environ, {"XINYIJU_HOME": str(home)})

    def make(self, name: str, shelf: str = "../书架") -> Path:
        home = self.root / name / "设置"
        home.mkdir(parents=True)
        (home.parent / "书架").mkdir()
        (home / apart.FILE).write_text(json.dumps({"格式": apart.FORMAT, "书架": shelf}, ensure_ascii=False), encoding="utf-8")
        return home

    def test_two_of_them_share_nothing(self) -> None:
        one, two, plain = self.make("甲套"), self.make("乙套"), self.root / "平常"
        shelves, names = {}, {}
        for home in (one, two, plain):
            with self.at(home), mock.patch.object(Path, "home", return_value=self.root / "用户"):
                desk = workbench.open_desk()
                shelves[home], names[home] = desk.shelf.root, credentials._target("deepseek")
                self.assertEqual((desk.first, bool(desk.overview()["apart"])), (home == plain, home != plain))
        self.assertEqual(shelves, {one: one.parent / "书架", two: two.parent / "书架", plain: self.root / "用户" / "新译局书架"})
        self.assertEqual(names[plain], "新译局第二代/DeepSeek 钥匙")  # 平常那一套存过的照样找得到
        self.assertEqual(len(set(names.values())), 3)

    def test_what_is_chosen_there_stays_there(self) -> None:
        home, other = self.make("甲套"), self.root / "别的架"
        other.mkdir()
        with self.at(home):
            with mock.patch.object(workbench, "pick", return_value=other):
                workbench.open_desk(home.parent / "书架").do({"action": "switch_shelf"})  # 点了名起的，在独立环境里换书架也记得住
            self.assertEqual(workbench.default_shelf(), other)
        self.assertEqual([p.name for p in self.root.rglob("上次书库.json")], ["上次书库.json"])

    def test_a_broken_note_never_falls_back_to_the_everyday_shelf(self) -> None:
        home = self.make("甲套")
        (home / apart.FILE).write_text("{坏的", encoding="utf-8")
        with self.at(home):
            seen = workbench.open_desk().overview()
            self.assertEqual((seen["reselect"], seen["shelf"], seen["usual"], seen["first"]), (True, "", None, False))
            self.assertIn("独立环境", seen["why_shut"])
            self.assertIn("独立环境", credentials._target("deepseek"))
        shutil.rmtree(self.make("乙套").parent / "书架")
        with self.at(self.root / "乙套" / "设置"):
            self.assertIn("文件夹不见了", workbench.open_desk().overview()["why_shut"])


if __name__ == "__main__":
    unittest.main()
