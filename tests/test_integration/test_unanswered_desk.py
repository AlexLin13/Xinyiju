"""工作台的入口连着真命令：看清单、准许、先留着、不补发，和离线服务实收的逐件对。预计 15 秒。"""

from __future__ import annotations

import json
import time
from unittest import mock

from tests import f_book_runs as f
from tests.test_dispatch.test_stop_and_redo import state_of, stop_elsewhere
from tests.test_integration import test_api_book as base
from xinyiju import app_ledger, book_app, unanswered, workbench
from xinyiju.storage import BookStore

REAL_JOB = workbench.Job  # 用例里起命令的都是替身；要看真命令怎样报的用这一个


class TestDeskAndCommand(base.ApiBookCase):
    def setUp(self) -> None:
        super().setUp()
        self.book_dir = self.shelf / "混"
        self.trouble = lambda r: "503" if r.process_name in ("seam_observe", "transcribe") else None
        self.tell("委托", self.pdf, self.book_dir, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 2, "--批处理", "都即时", code=3)
        self.trouble = lambda r: None
        self.desk = workbench.Desk(workbench.Shelf(self.shelf))
        self.started: list[list[str]] = []
        self.enterContext(mock.patch.object(workbench, "Job", self.job))
        real = time.time
        self.enterContext(mock.patch("time.time", lambda: real() + 300))  # 工作台照产品的两分钟算等到了头

    def job(self, action, argv, secret=None, **_):
        self.started.append(argv)
        return mock.Mock(action=action, running=False, facts=lambda: {"action": action, "running": False, "code": 0, "said": ""})

    def ask(self, what: str, **more):
        return self.desk.ask({"what": what, "book": "混", **more})

    def do(self, action: str, **more):
        return self.desk.do({"action": action, "book": "混", **more})

    def test_the_desk_and_the_command_agree(self) -> None:
        got = self.ask("unknown")
        self.assertGreaterEqual(len(got["items"]), 3)
        self.assertEqual((got["prompts"], got["kept"], got["closed"]), ([i["attempt"] for i in got["items"]], [], []))
        first, second, *rest = got["items"]
        sent, held = len(self.service.received), self.ask("account")["uncertain"]
        self.assertEqual(self.desk.look("混")["reissue_asked"], len(got["items"]))

        # 先留着：要码；只收起这一件；没发、没放额
        with self.assertRaisesRegex(workbench.Refused, "确认码不对"):
            self.do("keep_waiting", attempt=first["attempt"])
        with self.assertRaises(workbench.Refused):
            self.do("keep_waiting", attempt=first["attempt"], token=second["token"])
        self.assertEqual(self.do("keep_waiting", attempt=first["attempt"], token=first["token"])["item"]["choice"], "kept")
        got, seen = self.ask("unknown"), self.desk.look("混")
        self.assertEqual((first["attempt"] in got["prompts"], got["kept"]), (False, [first["attempt"]]))
        self.assertEqual((seen["reissue_asked"], seen["reissue_kept"], len(seen["unknown"])), (len(got["items"]) - 1, 1, len(got["items"])))
        # 不补发：只结这一件，历史里可查
        self.do("decline_reissue", attempt=rest[0]["attempt"], token=rest[0]["token"])
        self.assertEqual([(c["attempt"], c["choice"]) for c in self.ask("unknown")["closed"]], [(rest[0]["attempt"], "declined")])
        self.assertEqual((len(self.service.received), self.ask("account")["uncertain"]), (sent, held))

        # 读者自己停着的时候准许：只记，不起窗口
        self.tell("停止", self.book_dir, code=3)  # 停了；还有没收清的，照实说
        before = len(self.started)
        fresh = next(i for i in self.ask("unknown")["items"] if i["attempt"] == second["attempt"])
        told = self.do("reissue", attempt=fresh["attempt"], token=fresh["token"])
        self.assertEqual((told["started"], told["sends"], len(self.started), told["going"]["counts"]["reissue"]), (False, "on_go_on", before, 1))
        going = self.ask("go_on_list")
        self.assertEqual([x["attempt"] for x in going["reissue"]], [second["attempt"]])
        self.assertEqual(len(self.service.received), sent)

        # 照清单继续：码传给命令；旧清单不开工
        self.assertEqual(self.do("go_on", list=going["token"])["job"], self.desk.look("混")["jobs"][-1]["id"])
        self.assertIn("--清单", self.started[-1])
        self.assertIn(going["token"], self.started[-1])
        self.assertIn("清单已经变化", self.tell("继续", self.book_dir, "--清单", "0" * 12, code=5))
        self.assertEqual(len(self.service.received), sent)
        self.tell("继续", self.book_dir, "--清单", going["token"], code=3)
        gone = [json.loads(json.loads(r["body"])["messages"][0]["content"][0]["text"].split("\n")[1])["units"][0]["unit_id"] for r in self.service.received[sent:]]
        self.assertEqual(sorted(gone), sorted(x["units"][0] for x in (*going["reissue"], *going["ordinary"])))  # 几件同时在外，谁先到不一定

        # 逐件详情：服务方编号是对方给的，本地号不冒充
        used = next(c for c in self.ask("unknown")["closed"] if c["attempt"] == second["attempt"])
        with book_app.reading(self.book_dir) as store:
            facts, first_facts = (unanswered.told(store, x)["facts"] for x in (used["successor"], second["attempt"]))
            with self.assertRaises(ValueError):
                unanswered.told(store, "att_没有")
        self.assertRegex(facts["service_id"], r"^msg_off_\d+$")
        self.assertEqual((facts["account"], facts["kind"], used["choice"], used["account"]), ("settled", "ok", "used", "uncertain_charged"))
        self.assertEqual((first_facts["kind"], used["facts"]), ("http_error", first_facts))

    def test_a_stop_while_changing_the_service_is_heard(self) -> None:
        """换服务核过码、正在建连接时，另一个窗口点了停止：听停的，一件不发。"""
        self.tell("停止", self.book_dir, code=3)
        typed = f.spoken_args([x for x in self.tell("换服务", self.book_dir, "--上限", "4M", code=0).splitlines() if "--码" in x][-1])
        real, sent = book_app._App.connect, len(self.service.received)

        def late(app, *args, **more):
            made = real(app, *args, **more)
            stop_elsewhere(self.book_dir)
            return made

        with mock.patch.object(book_app._App, "connect", late):
            self.assertIn(f.command(*typed)[0], (3, 5))
        self.assertEqual((state_of(self.book_dir), len(self.service.received)), ("stopped", sent))

    def test_record_only_is_refused_once_it_is_going(self) -> None:
        """确认框里写的是“现在不会发送”，点下去时书已经开工：不记，请他重看。"""
        item = self.ask("unknown")["items"][0]
        self.state("running")
        self.desk.jobs["混"] = [mock.Mock(action="继续", running=True, facts=lambda: {"action": "继续", "running": True, "code": None, "said": ""})]
        with self.assertRaises(workbench.Refused) as caught:
            self.do("reissue", attempt=item["attempt"], token=item["token"], now=False)
        self.assertEqual((caught.exception.status, f.rows(self.book_dir, "SELECT COUNT(*) FROM decisions WHERE kind = '补发'")), (409, [(0,)]))

    def state(self, run_state: str) -> None:
        store = BookStore.open_book(self.book_dir)
        with store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET run_state = ?, stop_reason = ?", (run_state, None if run_state == "running" else "user_pause"))
        store.close(do_checkpoint=False)

    def test_a_yes_never_opens_the_book(self) -> None:
        """准许一件只记准许：没停、没窗口在办的也不开工，一件不发；书哪种样子都留着“继续”的门。正在办的照实说会随即发。"""
        sent, items = len(self.service.received), self.ask("unknown")["items"]
        for run_state, item in zip(("paused", "running", "stopped"), items):
            self.state(run_state)
            told = self.do("reissue", attempt=item["attempt"], token=item["token"])
            self.assertEqual((told["started"], told["sends"], self.started), (False, "on_go_on", []), run_state)
            self.assertIn("尚未发送", told["words"])
            seen = self.desk.look("混")
            self.assertEqual((seen["can"]["go_on"], [c["choice"] for c in seen["unknown"]].count("approved")), (True, items.index(item) + 1))
            self.assertIn("decline_reissue", next(i for i in seen["unknown"] if i["attempt"] == item["attempt"])["actions"])
        self.assertEqual(len(self.service.received), sent)

        real = book_app.book_status  # 有准许过、没发的：等不等看单子、停没停，都要能继续；正在办的不用
        for run_state in ("running", "paused", "stopped"):
            for waiting, working in ((False, False), (True, False), (True, True)):
                shown = {"run_state": run_state, "your_turn": waiting, "working": working}
                with self.subTest(shown), mock.patch.object(book_app, "book_status", lambda *a: {**real(*a), **shown}):
                    self.assertEqual(self.desk.look("混")["can"]["go_on"], not working)

    def test_a_yes_while_the_book_is_going_says_so(self) -> None:
        item = self.ask("unknown")["items"][0]
        self.state("running")
        self.desk.jobs["混"] = [mock.Mock(action="继续", running=True, facts=lambda: {"action": "继续", "running": True, "code": None, "said": ""})]
        told = self.do("reissue", attempt=item["attempt"], token=item["token"])
        self.assertEqual((told["started"], told["sends"], self.started), (False, "now", []))
        self.assertIn("随即补发", told["words"])

    def test_an_old_list_is_reported_as_a_list(self) -> None:
        """真起一条命令：清单对不上，报的是 list，不是缺项；上限不动，一件不发。"""
        self.tell("停止", self.book_dir, code=3)
        cap = f.rows(self.book_dir, "SELECT budget_limit_micros FROM book_meta")
        sent = len(self.service.received)
        job = REAL_JOB("继续", ["继续", str(self.book_dir), "--上限", "4M", "--清单", "0" * 12])
        job.process.wait(60)
        seen = job.facts()
        self.assertEqual((seen["code"], seen["why"]), (5, "list"), seen["said"])
        self.assertIn("清单", seen["said"])
        self.assertNotIn(book_app.WHY_LINE, seen["said"])
        self.assertEqual((f.rows(self.book_dir, "SELECT budget_limit_micros FROM book_meta"), len(self.service.received)), (cap, sent))

    def test_the_command_line_sees_the_list_first(self) -> None:
        """命令行批准以后指去看清单；看不写、不发；照印出来的那一句办得成，中间多批准一件就不认。"""
        self.tell("停止", self.book_dir, code=3)
        one, two, *_ = self.ask("unknown")["items"]
        said = self.tell("补发", self.book_dir, "--件", one["attempt"], "--码", one["token"], code=0)
        look = f.spoken_args(said.splitlines()[-1])
        self.assertEqual((look[0], look[2:]), ("继续", ["--看"]))
        traces = "SELECT (SELECT COUNT(*) FROM order_events), (SELECT COUNT(*) FROM decisions), (SELECT run_state FROM book_meta), (SELECT budget_limit_micros FROM book_meta)"
        before, sent = f.rows(self.book_dir, traces), len(self.service.received)
        shown = self.tell(*look, code=0)
        self.assertEqual((f.rows(self.book_dir, traces), len(self.service.received)), (before, sent))
        self.assertIn("已批准的补发 1 件", shown)
        self.assertIn(one["attempt"], shown)
        old = f.spoken_args(shown.splitlines()[-1])
        self.do("reissue", attempt=two["attempt"], token=two["token"])
        self.tell(*old, code=5)
        self.assertEqual(len(self.service.received), sent)
        more = f.spoken_args(self.tell(*look, "--上限", "4M", code=0).splitlines()[-1])  # 连上限一起看的，带码的那一句也带着上限
        self.assertEqual(more[more.index("--上限") + 1], "4000000")
        self.assertIn("一起写", self.tell(*look, "--清单", "0" * 12, code=2))
        self.tell(*f.spoken_args(self.tell(*look, code=0).splitlines()[-1]), code=3)
        self.assertGreaterEqual(len(self.service.received), sent + 2)

    def test_the_page_must_show_the_list_before_paying(self) -> None:
        for ask in ({}, {"cap": "4M"}, {"no_reissue": True}):
            with self.subTest(ask), self.assertRaisesRegex(workbench.Refused, "继续清单") as caught:
                self.do("go_on", **ask)
            self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.started, [])
        self.do("go_on", list=self.ask("go_on_list")["token"])
        self.assertEqual(len(self.started), 1)

    def test_a_stop_just_before_it_goes_on_is_heard(self) -> None:
        """书停着，继续已经拿到书锁、还没解开，另一窗口点停止：那边的清单对不上，一件不发，原来的原因不改。没人在办时再点停止，什么也不写。"""
        self.tell("停止", self.book_dir, code=3)
        facts = "SELECT run_state, stop_reason, (SELECT COUNT(*) FROM order_events WHERE event_type = 'book_stopped') FROM book_meta"
        ((state, reason, stops),) = f.rows(self.book_dir, facts)
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(f.rows(self.book_dir, facts), [(state, reason, stops)])

        real, sent = book_app._App.dispatcher, len(self.service.received)

        def leave(seconds: float) -> None:
            raise KeyboardInterrupt  # 另一窗口不等这边收完

        def late(app, store, connector):
            self.assertEqual(f.command("停止", self.book_dir, seams=book_app.Seams(sleep=leave))[0], book_app.HALTED)
            return real(app, store, connector)

        for n, (listed, code) in enumerate(((True, 5), (False, 3)), start=1):
            more = ("--清单", self.ask("go_on_list")["token"]) if listed else ()
            with self.subTest(listed), mock.patch.object(book_app._App, "dispatcher", late):
                self.tell("继续", self.book_dir, *more, code=code)
            self.assertEqual((f.rows(self.book_dir, facts), len(self.service.received)), ([(state, reason, stops + n)], sent))

    def test_what_is_said_after_a_yes(self) -> None:
        """准许记下以后的回话：清单取不出来也说记下了；另外有几件，照清单数。"""
        self.tell("停止", self.book_dir, code=3)
        one, two, *_ = self.ask("unknown")["items"]
        with mock.patch.object(app_ledger, "_going", side_effect=ValueError("读不出")):
            told = self.do("reissue", attempt=one["attempt"], token=one["token"])
        self.assertEqual((told["going"], told["words"][:4]), (None, "已批准，"))
        self.assertEqual(f.rows(self.book_dir, "SELECT subject FROM decisions WHERE kind = '补发'"), [(one["attempt"],)])
        told = self.do("reissue", attempt=two["attempt"], token=two["token"])
        self.assertEqual(told["going"]["counts"]["reissue"], 2)
        self.assertIn(f"另外 {told['going']['counts']['ordinary'] + 1} 件", told["words"])

    def test_raising_the_cap_with_a_list(self) -> None:
        """提上限和清单一起用：清单照提了以后列；旧码对不上时上限也不动。"""
        self.tell("停止", self.book_dir, code=3)
        cap = lambda: f.rows(self.book_dir, "SELECT budget_limit_micros FROM book_meta")[0][0]
        was, plain = cap(), self.ask("go_on_list")
        for wrong in ("1", "3M"):
            with self.assertRaises(workbench.Refused):
                self.ask("go_on_list", cap=wrong)
        shown = self.ask("go_on_list", cap="4M")
        self.assertEqual((shown["cap"], shown["left"] - plain["left"], cap()), (4_000_000, 1_000_000, was))
        self.assertNotEqual(shown["token"], plain["token"])
        sent = len(self.service.received)
        self.tell("继续", self.book_dir, "--上限", "4M", "--清单", plain["token"], code=5)  # 没提上限时看的那张
        self.assertEqual((cap(), len(self.service.received)), (was, sent))
        self.tell("继续", self.book_dir, "--上限", "4M", "--清单", shown["token"], code=3)
        self.assertEqual(cap(), 4_000_000)

    def test_a_stop_after_the_cap_was_read_leaves_the_cap_alone(self) -> None:
        """清单头一遍核过了，解开停办以前又有人叫停：清单作废，上限一起不动，一件不发。带不带清单都一样。"""
        self.tell("停止", self.book_dir, code=3)
        one = self.ask("unknown")["items"][0]
        cap, real, sent = "SELECT budget_limit_micros FROM book_meta", book_app._App.connect, len(self.service.received)
        was = f.rows(self.book_dir, cap)

        def late(app, *args, **more):
            made = real(app, *args, **more)
            stop_elsewhere(self.book_dir)
            return made

        for listed, code in ((True, 5), (False, 3)):
            one = next(i for i in self.ask("unknown")["items"] if i["attempt"] == one["attempt"])
            self.do("reissue", attempt=one["attempt"], token=one["token"])  # 只要开了工，对面就一定会多收到一件
            more = ("--清单", self.ask("go_on_list", cap="4M")["token"]) if listed else ()
            with self.subTest(listed), mock.patch.object(book_app._App, "connect", late):
                got, said = f.command("继续", self.book_dir, "--上限", "4M", *more)
                self.assertEqual((got, f.rows(self.book_dir, cap), len(self.service.received)), (code, was, sent), said)
                self.assertNotIn("上限提高到", said)
                self.assertEqual(state_of(self.book_dir), "stopped")

    def test_strict_mode_does_not_go_without_a_list(self) -> None:
        """严格模式：继续不带清单，不办，一件不发，账和书一个字不动；照它说的先看、再带上清单，就办得成。"""
        self.tell("停止", self.book_dir, code=3)
        one = self.ask("unknown")["items"][0]
        self.do("reissue", attempt=one["attempt"], token=one["token"])  # 有一件等着：放过去就一定会多收到
        everything = lambda: [f.rows(self.book_dir, f"SELECT * FROM {t}") for t in ("order_events", "send_attempts", "work_orders", "decisions", "book_meta")]
        before, sent = everything(), len(self.service.received)
        with mock.patch.dict("os.environ", {"XINYIJU_STRICT": "1"}):
            for more in ((), ("--上限", "4M"), ("--同时", 2), ("--不补发", one["attempt"])):
                with self.subTest(more):
                    code, said = f.command("继续", self.book_dir, *more)
                    self.assertEqual((code, len(self.service.received), everything()), (2, sent, before), said)
                    self.assertIn("--看", said)
            look = f.spoken_args(said.splitlines()[-1])
            self.tell(*f.spoken_args(self.tell(*look, code=0).splitlines()[-1]), code=3)
        self.assertGreater(len(self.service.received), sent)

    def test_nothing_private_goes_out_with_the_details(self) -> None:
        shown = json.dumps([self.ask("unknown"), self.ask("go_on_list"), self.desk.look("混")["unknown"]], ensure_ascii=False)
        for secret in (*base.KEYS.values(), "x-api-key", "authorization", "upstream"):
            self.assertNotIn(secret, shown)
        for row in f.rows(self.book_dir, "SELECT detail_json FROM order_events WHERE event_type = 'wire_facts'"):
            self.assertEqual(set(json.loads(row[0])) - {"stage", "kind", "elapsed_ms", "status", "declared", "received", "service_id", "service_id_from", "write_failed"}, set())


if __name__ == "__main__":
    import unittest

    unittest.main()
