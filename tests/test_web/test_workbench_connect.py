"""工作台上的连接：点选 PDF、指出样书另放的收件记录，和真连接的书怎样显示。小窗一律用替身，不真弹。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tests.h_books import StagedBook
from tests.helpers import make_temp_dir, own_settings, rmtree_safe
from tests import old_price
from tests.x_deepseek import FakeWire, connector
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import app_connect, connections, credentials, deepseek, desk_host, front_desk, intake, native_windows, page_images, pick, pricing, workbench
from xinyiju.connector import ConnectorRegistry
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


class DeskCase(unittest.TestCase):
    def bench(self, shelf: Path) -> None:
        self.desk = workbench.Desk(workbench.Shelf(shelf))
        self.started: list[list[str]] = []
        for target, name, stand_in in ((workbench, "Job", self.job), (native_windows, "ask_child", lambda kind, *more: {"path": self.path, "paths": self.path.split("|")})):
            patcher = mock.patch.object(target, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def job(self, action, argv, secret=None, **_):
        self.started.append(argv)
        return mock.Mock(action=action, running=False, facts=lambda: {"action": action, "running": False, "code": 0, "said": ""})

    def point(self, path: object, **ask) -> str:
        self.path = str(path) if path else ""
        self.desk.do(ask)
        self.desk.window.join(20)
        return self.desk.window.facts()["said"]


class TestLedgerElsewhere(DeskCase, StagedBook):
    def test_only_the_very_same_ledger_is_taken(self) -> None:
        own_settings(self)
        self.at_quote(gaps="照做")
        self.disp.close()
        self.fake.close()
        self.store.close()
        shelf, right = self.tmp, self.tmp / "quote.账"
        self.bench(shelf)
        seen = self.desk.look("quote")
        self.assertIn("指定收件记录", seen["ledger_notice"])
        self.assertFalse(seen["can"]["go_on"])
        self.assertIsNone(seen["sheet"])

        other = self.tmp / "别的书.账"
        shutil.copyfile(right, other)
        with closing(sqlite3.connect(other)) as conn, conn:
            conn.execute("UPDATE fake_bound_book SET book_id = 'x'")
        blank, before = self.tmp / "空.账", right.read_bytes()
        blank.touch()
        for path, words in ((None, "没有选"), (other, "另一本书"), (blank, "不是一份收件记录"), (shelf / "quote" / BookStore.DB_FILENAME, "书文件夹外面"),
                            (self.tmp / "没有这个", "不是一份收件记录")):
            with self.subTest(words):
                self.assertIn(words, self.point(path, action="pick_ledger", book="quote"))
                with self.assertRaisesRegex(workbench.Refused, "不会另建一份空的"):
                    self.desk.do({"action": "go_on", "book": "quote"})
        self.assertIn("对得上", self.point(right, action="pick_ledger", book="quote"))
        self.assertEqual(right.read_bytes(), before)  # 只看，不写
        seen = self.desk.look("quote")
        self.assertEqual((seen["ledger_notice"], seen["sheet"]), ("", "quote"))
        self.desk.do({"action": "accept_quote", "book": "quote", "token": self.desk.sheet("quote", {"gaps": "照做"})["token"], "gaps": "照做"})
        self.assertEqual(self.started[-1][-2:], ["--收件记录", str(right)])
        self.assertNotIn(str(self.tmp / "quote.账"), json.dumps(self.desk.ask({"what": "connections"}), ensure_ascii=False))


class TestRealBookOnTheDesk(DeskCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("bench_real_")
        self.addCleanup(rmtree_safe, self.root)
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        home.start()
        self.addCleanup(home.stop)
        self.bench(self.root)

    def test_pick_a_pdf(self) -> None:
        """点选原书、估用量、开书：网页拿不到路径；上限按 Token 写，派单三样写全，外发到哪里说清楚。"""
        from tests.h_books import ANSWERS

        good, bad = self.root / "我的书.pdf", self.root / "坏.pdf"
        good.write_bytes(next(b.pdf for b in ANSWERS.values() if b.name == "海港小书"))
        bad.write_bytes(b"%PDF-")
        self.assertIn("办不了", self.point(bad, action="pick_source"))
        self.assertIsNone(self.desk.ask({"what": "connections"})["picked"])
        self.assertIn("共 8 页", self.point(good, action="pick_source"))
        seen = self.desk.ask({"what": "connections"})
        self.assertEqual({k: seen["picked"][k] for k in ("name", "pages", "format", "generated")},
                         {"name": "我的书", "pages": 8, "format": "pdf", "generated": False})
        self.assertNotIn(self.root.name, json.dumps(seen, ensure_ascii=False))
        # 开书以前只在本机看原件：点名别的号、没有的页都看不到
        page = self.desk.picked_page({"id": seen["picked"]["id"], "no": "8", "small": "1"})
        self.assertEqual((page[:4], max(page_images.png_dimensions(page))), (b"\x89PNG", 360))
        for asked in ({"id": "别的", "no": "1"}, {"id": seen["picked"]["id"], "no": "9"}, {"id": seen["picked"]["id"], "no": "../1"}):
            with self.assertRaisesRegex(workbench.Refused, "没有这一页"):
                self.desk.picked_page(asked)
        # 没查过钥匙的不当成能用，不替他选；填过钥匙的那家才先填上
        self.assertEqual(seen["default_plan"]["default"], "")
        self.addCleanup(credentials.hold, "deepseek", None)
        credentials.hold("deepseek", credentials.check("sk" + "-fakemark0123456789abcdef"))
        self.assertEqual(self.desk.ask({"what": "connections"})["default_plan"]["default"], "deepseek/deepseek-flash")
        plan = {"default": "anthropic/claude-sonnet-5-6", "processes": {"translate": "deepseek/deepseek-v4-pro"}, "second": ""}
        ask = {"what": "opening_deal", "pdf": seen["picked"]["id"], "trial": 1, "pages": "1-3", "cap": "2M", "plan": plan}
        told = self.desk.ask(ask)
        self.assertEqual((told["allowed"], told["trial"]["count"], told["can_sign"], told["early"]["money"]["known"]), ([1, 2, 3], 1, True, False))
        self.assertEqual([s["host"].split(".")[1] for s in told["sends_to"]], ["anthropic", "deepseek"])
        blind = {**plan, "default": "deepseek/deepseek-v4-pro", "processes": {}}
        for bad, words in (({"pages": "1-9"}, "只有 8 页"), ({"pages": "甲"}, "页的写法"), ({"trial": 0}, "正整数"), ({"cap": "2元"}, "几个 Token"),
                           ({"cap": "1.5"}, "几个 Token"), ({"plan": blind}, "不能看图"), ({"plan": {**plan, "default": "没有/这个"}}, "先在“模型服务”里添上"),
                           ({"plan": None}, "还没有选用"), ({"pdf": "x"}, "先点选")):
            with self.assertRaisesRegex(workbench.Refused, words):
                self.desk.ask({**ask, **bad})

        def opening(**more) -> dict:
            asked = {"folder": "新", "title": "", "pdf": seen["picked"]["id"], "pages": "1-3", "trial_pages": "1-2", "plan": plan, **more}
            return {"action": "sign", "sheet": "opening", "token": self.desk.ask({"what": "opening_deal", **asked})["token"], "folder": "新", "title": "", **asked}

        with self.assertRaisesRegex(workbench.Refused, "Anthropic 官方：尚未检查这条连接.*仅在本机检查.*没有发送"):
            self.desk.do(opening(cap="2M"))
        slot = credentials.slot("anthropic", connections.OFFICIAL["anthropic"]["base"])
        credentials.hold(slot, credentials.check("fake-anthropic-key-0123456789", slot))
        self.addCleanup(credentials.hold, slot, None)
        with self.assertRaisesRegex(workbench.Refused, "最多准用多少 Token"):
            self.desk.do(opening())
        with self.assertRaisesRegex(workbench.Refused, "和你看的时候不一样"):  # 看过的是一张，交来的是另一张
            self.desk.do({**opening(cap="2M"), "pages": "1-4"})
        self.assertEqual(self.started, [])
        self.assertEqual(self.desk.do(opening(cap="2M"))["book"], "新")
        self.assertEqual(self.started[-1][1:], [
            str(good), str(self.root / "新"), "--试读", "2", "--范围=1-3", "--试读页=1-2", "--上限=2M", "--型号=anthropic/claude-sonnet-5-6", "--更强型号=不用",
            "--工序型号", "translate=deepseek/deepseek-v4-pro"])

    def test_pictures_are_put_in_the_order_the_reader_says(self) -> None:
        """图片组重排：换一个号，先前那张单子就作废；次序写得不全、重了的不认。"""
        from tests.h_books import ANSWERS

        pdf, seen = next(b.pdf for b in ANSWERS.values() if b.name == "海港小书"), []

        def prepare(paths, work):  # 解图要系统部件，这里只看交进去的次序
            seen.append([p.name for p in paths])
            return intake.Prepared(pdf, "一组图", "images", False, [], [(p.name, b"x") for p in paths], [])

        patcher = mock.patch.object(app_connect.intake, "prepare", prepare)
        patcher.start()
        self.addCleanup(patcher.stop)
        app_connect._take(self.desk, [self.root / f"p{n}.png" for n in (1, 2, 3)])
        first = self.desk.picked["id"]
        for bad in ([0, 1], [0, 1, 1], [2, 1, 0, 3], "210", [2, 1, "0"]):
            with self.assertRaisesRegex(workbench.Refused, "页序写得不对"):
                self.desk.do({"action": "reorder_source", "pdf": first, "order": bad})
        self.desk.do({"action": "reorder_source", "pdf": first, "order": [2, 0, 1]})
        self.assertEqual(self.desk.picked["names"], ["p3.png", "p1.png", "p2.png"])
        self.assertEqual(seen, [["p1.png", "p2.png", "p3.png"], ["p3.png", "p1.png", "p2.png"]])
        with self.assertRaisesRegex(workbench.Refused, "先点选"):
            self.desk.do({"action": "reorder_source", "pdf": first, "order": [0, 1, 2]})

    def test_a_source_that_did_not_go_in_leaves_a_card(self) -> None:
        """没放进来的留一张卡：停在哪一步、没有发送、诊断里没有书名和路径；重试不用再选，办成了卡就没有。"""
        from tests.h_books import ANSWERS

        pdf, broken = next(b.pdf for b in ANSWERS.values() if b.name == "海港小书"), intake.RenderFault("排版组件出了意外。", stage="开排版页", code="fail", hresult="0x80004005", runtime="159.0.1")
        book = self.root / "私密书名.epub"
        book.write_bytes(b"x" * 1234)
        with mock.patch.object(app_connect.intake, "prepare", side_effect=[broken, intake.CannotTake("这一份坏了。"), intake.Prepared(pdf, "书", "epub", True, [], [("a", b"x")], [])]) as prepare:
            self.assertIn("没有发送任何请求", self.point(book, action="pick_source"))
            card = self.desk.ask({"what": "source_fault"})["fault"]
            self.assertEqual((card["name"], card["stage"], len(card["advice"])), ("私密书名.epub", "本机排版：开排版页", 3))
            self.assertIn("分页、目录、注释的跳转", card["advice"][2])
            for words in ("停在：开排版页", "代号：fail 0x80004005", "网页组件：159.0.1", "epub，1 份，共 1,234 字节", "第几次：1", "发出的请求：0"):
                self.assertIn(words, card["diagnosis"])
            for words in ("私密书名", str(self.root), self.root.name, os.environ.get("USERNAME") or "没有用户名"):
                self.assertNotIn(words, card["diagnosis"])
            self.assertIn("没有选", self.point(None, action="pick_source"))  # 再开窗又取消，卡还在
            self.assertEqual(self.desk.ask({"what": "source_fault"})["fault"], card)
            self.assertFalse(self.desk.do({"action": "retry_source", "id": card["id"]})["ok"])
            again = self.desk.ask({"what": "source_fault"})["fault"]
            self.assertEqual((again["stage"], len(again["advice"])), ("本机查看原件", 2))  # 是书的事，不劝人重开程序
            self.assertIn("第几次：2", again["diagnosis"])
            with self.assertRaisesRegex(workbench.Refused, "不是最新"):
                self.desk.do({"action": "retry_source", "id": card["id"]})
            self.assertTrue(self.desk.do({"action": "retry_source", "id": again["id"]})["ok"])
            self.assertEqual([c.args[0] for c in prepare.call_args_list], [[book]] * 3)
        self.assertIsNone(self.desk.ask({"what": "source_fault"})["fault"])
        self.assertEqual((self.desk.picked["name"], self.started), ("书", []))

    def test_a_written_folder_is_held_to_the_same_rules(self) -> None:
        good = self.root / "有 空格的 中文夹"
        good.mkdir()
        for text, words in ((str(good), ""), ("", "还没有写"), ("书", "从盘符写起"), ("//server/share", "网络位置不收"), ("\\\\" + "server", "网络位置不收"), ("\\\\?\\" + str(good), "网络位置不收"),
                            ("/tmp", "从盘符写起"), (str(good / "没有"), "没有这个文件夹")):
            with self.subTest(text):
                (self.assertIn if words else self.assertEqual)(words, pick.folder_fault(text))

    def test_yuan_and_the_question_about_resending(self) -> None:
        old_price.install(self)
        store = BookStore.create_book(self.root / "真", book_id="b", title="真", selected_connector_name="deepseek",
                                      selected_model="deepseek-flash", budget_limit_micros=2_500_000)
        self.addCleanup(store.close)
        with d.writing(store) as w:
            cm.grant(w, front_desk.early_commission(["p1"], 1, "deepseek-flash", 2_500_000))
        now = [1_800_000_000.0]
        link = connector(FakeWire(TimeoutError()))
        link.bind_book(store)
        disp = BookDispatcher(store, ConnectorRegistry({"deepseek": link}), clock=lambda: now[0])
        self.addCleanup(disp.close)
        disp.create_work_order(order_id="sc_book", round_no=31, process_name="scout", units=[WorkUnit("book")], max_cost_micros=1,
                               step_materials={"step1": {"pages_shown": [{"page_id": "p1", "image": "图"}], "all_pages": ["p1"], "reader_title": ""}})
        runner = BookRunner(disp)
        runner.run_until_idle()
        now[0] += 1000
        runner.run_until_idle()
        seen = self.desk.look("真")
        self.assertEqual((seen["currency"], seen["real"], seen["connector"], seen["ledger_notice"], seen["reissue_asked"]), ("元", True, "deepseek", "", 1))
        self.assertEqual(seen["money"]["budget_limit_micros"], 2.5)
        self.assertRegex(seen["state"], "没有自动重发；钱先按最高的 0\\.\\d+ 元记着.*不补发")
        self.assertTrue(seen["can"]["go_on"])
        self.desk.do({"action": "go_on", "book": "真", "no_reissue": True})
        self.assertEqual(self.started[-1][2:], ["--不补发"])

        # 外壳上算“等你决定”；工作台看得到逐件和账，点头只记这一件，再点一次不添第二条
        self.assertEqual([(b["kind"], b["state"]) for b in desk_host.status(self.desk)], [("your_turn", "有 1 件未收到有效响应，等你逐件决定")])
        with mock.patch("time.time", lambda: now[0]):  # 钟拨到发出一千秒以后
            (item,) = self.desk.ask({"what": "unknown", "book": "真"})["items"]
            self.assertEqual((item["order"], item["can_reissue"], item["again"] == item["reserved"]), ("sc_book", True, True), item["why_not"])
            seen = self.desk.ask({"what": "account", "book": "真"})
            self.assertEqual((seen["unit"], seen["used"], seen["uncertain"], seen["committed"], len(seen["items"])),
                             ("元", 0, item["reserved"], item["reserved"], 1))
            self.assertEqual(self.desk.do({"action": "keep_waiting", "book": "真", "attempt": item["attempt"], "token": item["token"]})["words"][:3], "先留着")
            for token, words in (("000000000000", "对不上"), (None, "确认码不对")):
                with self.assertRaisesRegex(workbench.Refused, words):
                    self.desk.do({"action": "reissue", "book": "真", "attempt": item["attempt"], "token": token})
            before = len(self.started)
            for _ in range(2):
                told = self.desk.do({"action": "reissue", "book": "真", "attempt": item["attempt"], "token": item["token"]})
            self.assertTrue(self.desk.look("真")["can"]["go_on"])
        self.assertEqual((told["started"], told["sends"], len(self.started)), (False, "on_go_on", before))  # 准许只记准许，没有起命令
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 1)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0], 1)  # 这里只记，不发


    def test_which_prices_are_missing_depends_on_how_the_model_caches(self) -> None:
        """要写标记才缓存的、没有缓存的，只要输入、输出两档；对方自动缓存的、不知道会不会的，读写价也要。"""
        for mode, rates, gaps in (("marker", {"input": "2"}, ["输出"]), ("none", {"input": "2", "output": "8"}, []), ("auto", {"input": "2", "output": "8"}, ["缓存读", "缓存写（五分钟）"]),
                                  (None, None, ["输入", "输出", "缓存读", "缓存写（五分钟）"])):
            with self.subTest(mode):
                self.assertEqual(app_connect.price_gaps({"cache": {"mode": mode, "ttls": ["5m"]}}, rates), gaps)
        rows = self.desk.ask({"what": "connections"})["connections"]
        self.assertTrue(all(isinstance(m["price_gaps"], list) for c in rows for m in c["models"]))


class TestPricing(unittest.TestCase):
    def setUp(self) -> None:
        old_price.install(self)

    def test_numbers_and_capacity(self) -> None:
        self.assertEqual([pricing.FAKE.words(n) for n in (0, 1500, 10_000_000)], ["0", "1.5", "10000"])
        self.assertEqual([old_price.YUAN.words(n) for n in (0, 1, 3_250_000, 10_000_000)], ["0 元", "0.000001 元", "3.25 元", "10 元"])
        self.assertEqual(old_price.YUAN.micros("0.1"), 100_000)
        with self.assertRaises(ValueError):
            pricing.FAKE.micros("1.5")
        store = mock.Mock()
        store.get_book_meta.return_value = {"selected_connector_name": "deepseek", "selected_model": "deepseek-flash"}
        self.assertIsNone(pricing.capacity_problem(store, "overview", [], {"draft_segments": ["x" * 1000]}))
        self.assertIn("多了约", pricing.capacity_problem(store, "overview", [], {"draft_segments": ["长" * 1_000_000]}))
        self.assertIn("不能看图", pricing.capacity_problem(store, "transcribe", [], {}, images=1, model="deepseek-v4-pro"))
        # 材料本身装得下，加上照题数要留给回件的就装不下：预先核用的是发的时候那一个数
        many = {"candidates": ["长" * 550] * 1500}
        self.assertLess(deepseek.fit_tokens(json.dumps(many, ensure_ascii=False)) + 8192, 1_000_000)
        self.assertIn("多了约", pricing.capacity_problem(store, "note_plan", [], many))
        self.assertIn("写不下", pricing.capacity_problem(store, "note_plan", [], {"candidates": [{}] * 9000}))
        store.get_book_meta.return_value["selected_connector_name"] = "fake_front"
        self.assertIsNone(pricing.capacity_problem(store, "overview", [], many))

    def test_what_a_book_may_cost_before_it_is_opened(self) -> None:
        small, big = (old_price.before_opening("deepseek-flash", n, 2, 100_000) for n in (4, 300))
        # 四页真书从头办到网页，55 件，空闲价实花 0.156 元；高峰价约一倍。粗估要落在那附近，不能差出几倍
        self.assertTrue(0.156 < small["whole"]["likely"] < 0.9, small["whole"])
        self.assertTrue(small["early"]["likely"] < small["early"]["most"])
        self.assertGreater(big["whole"]["likely"], 30 * small["whole"]["likely"])
        self.assertAlmostEqual(big["early"]["likely"], small["early"]["likely"], delta=0.02)  # 前期只看试读几页，不跟着全书长
        said = "\n".join(big["words"])
        for words in ("试读 2 页", "300 页全书", "很粗", "只知道页数", "估算，不是厂家实扣", "你写的上限是 0.1 元，比前期最坏的数低"):
            self.assertIn(words, said)


if __name__ == "__main__":
    unittest.main()
