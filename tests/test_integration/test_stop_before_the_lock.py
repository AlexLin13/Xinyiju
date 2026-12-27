"""点了头、命令还没拿到书锁，这时叫停：那条命令开不了工，旧清单作废，一件不发。M01-A 至 M01-F。

先后由用例自己排死：工作台起的命令先截下来不跑，或者停在拿书锁的门口，停止办完再放行；不靠睡几秒碰运气。
实收几件数离线服务收到的，不看书库自己的账。预计 50 秒。不开窗口：外壳那几个口子照真请求走，真窗口在 test_desktop_shell。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.test_dispatch.test_stop_and_redo import state_of
from tests.test_integration import test_unanswered_desk
from xinyiju import app_deal, book_app, credentials, desk_host, workbench
from xinyiju.storage import ProcessSessionLock

STOPS = "SELECT COUNT(*) FROM order_events WHERE event_type = 'book_stopped'"
MONEY = "SELECT attempt_id, outcome, accounting_state, reserved_max_cost_micros, actual_cost_micros FROM send_attempts ORDER BY rowid"
META = "SELECT run_state, stop_reason, budget_limit_micros, selected_model FROM book_meta"
REFUSED = (book_app.HALTED, book_app.UNCONFIRMED)
# 照字面写，不从产品里取：这样同一份文件能原样放到没修过的源码上跑，看它败在哪里
HANDED, LOCKS = "XINYIJU_START_STOPS", ".locks/session_start_*.lock"


class Held:
    """工作台起了、还没跑到拿书锁的一条命令。待启动锁由它拿着，跑完才放，和真的 Job 一样。"""

    def __init__(self, action: str, argv: list[str], secret=None, *, start: Any = None) -> None:
        self.action, self.argv, self.start, self.running, self.code, self.said = action, argv, start, True, None, ""

    def facts(self) -> dict:
        return {"id": 0, "action": self.action, "running": self.running, "code": self.code, "said": self.said, "why": ""}

    def handed(self) -> dict[str, str]:
        return {HANDED: "" if self.start is None else str(self.start.stops)}

    def let_go(self) -> int:
        with mock.patch.dict(os.environ, self.handed()):
            self.code, self.said = f.command(*self.argv)
        self.over()
        return self.code

    def over(self) -> None:
        self.running = False
        if self.start is not None:
            self.start.close()


class StoppedBook(test_unanswered_desk.TestDeskAndCommand):
    """书停着，有几件没回音的；工作台起的命令都截在手里。"""

    def setUp(self) -> None:
        super().setUp()
        self.tell("停止", self.book_dir, code=3)
        self.sent = len(self.service.received)
        self.addCleanup(lambda: [j.over() for j in self.desk.jobs.get("混", []) if isinstance(j, Held)])

    def job(self, action, argv, secret=None, **more):
        self.started.append(argv)
        return Held(action, argv, secret, **more)

    def go(self, **more) -> Held:
        """看过清单，点了继续；命令起了，还没拿到书锁。"""
        self.token = self.ask("go_on_list")["token"]
        self.do("go_on", list=self.token, **more)
        return self.desk.jobs["混"][-1]

    def approve(self) -> None:
        """准许补发一件：这以后只要开了工，对面就一定会多收到一件。"""
        item = self.ask("unknown")["items"][0]
        self.do("reissue", attempt=item["attempt"], token=item["token"])
        self.assertEqual(self.ask("go_on_list")["counts"]["reissue"], 1)

    def at_the_door(self, *argv, first=None) -> tuple[int, str]:
        """直接敲的命令，停在拿书锁的门口，first 办完再放它进去。"""
        real, inside = book_app._writing, []

        def door(folder, **more):
            if not inside:
                inside.append(folder)
                (first or (lambda: self.tell("停止", self.book_dir, code=3)))()
            return real(folder, **more)

        with mock.patch.object(book_app, "_writing", door):
            got = f.command(*argv)
        self.assertEqual(len(inside), 1)
        return got

    def nothing_went(self) -> None:
        self.assertEqual((state_of(self.book_dir), len(self.service.received)), ("stopped", self.sent))


class TestStopBeforeTheLock(StoppedBook):
    def test_a_with_a_list(self) -> None:
        self.approve()
        money, meta, ((stops,),) = f.rows(self.book_dir, MONEY), f.rows(self.book_dir, META), f.rows(self.book_dir, STOPS)
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        self.tell("停止", self.book_dir, code=3)  # 那条命令还停在门口：已经替它记过一笔，不再添
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        code = held.let_go()
        self.nothing_went()
        self.assertEqual(code, book_app.UNCONFIRMED, held.said)
        self.tell("继续", self.book_dir, "--清单", self.token, code=book_app.UNCONFIRMED)  # 那张旧清单，再点也不认
        self.nothing_went()
        self.assertEqual((f.rows(self.book_dir, MONEY), f.rows(self.book_dir, META)), (money, meta))

    def test_a_raising_the_cap_at_the_same_time(self) -> None:
        self.approve()
        meta, shown = f.rows(self.book_dir, META), self.ask("go_on_list", cap="4M")["token"]
        self.do("go_on", list=shown, cap="4M")
        held = self.desk.jobs["混"][-1]
        self.tell("停止", self.book_dir, code=3)
        code = held.let_go()
        self.nothing_went()
        self.assertEqual((code, f.rows(self.book_dir, META)), (book_app.UNCONFIRMED, meta), held.said)

    def test_a_without_a_list(self) -> None:
        """命令行不带清单直接继续的，也听拿锁以前叫的停；连着要加的上限一样不动。"""
        meta = f.rows(self.book_dir, META)
        for more in ((), ("--上限", "4M")):
            with self.subTest(more):
                self.approve()  # 上一轮停过，准许作废了，重新点一次
                code, said = self.at_the_door("继续", self.book_dir, *more)
                self.nothing_went()
                self.assertEqual((code, "发送就被停止" in said), (book_app.HALTED, True), said)
        self.assertEqual(f.rows(self.book_dir, META), meta)

    def test_a_in_real_processes(self) -> None:
        """两条都是真进程：继续停在等密钥那一处（已经起来，没拿锁），停止从头办到完，再放行。"""
        held = self.go()
        home, script = {**os.environ, "PYTHONIOENCODING": "utf-8"}, [sys.executable, str(book_app.REPO_ROOT / "scripts" / "book.py")]
        opts = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "cwd": book_app.REPO_ROOT}
        going = subprocess.Popen([*script, *held.argv, credentials.PIPE_FLAG], stdin=subprocess.PIPE,
                                 env={**home, **held.handed()}, **opts)
        self.addCleanup(going.stdout.close)
        self.addCleanup(going.kill)
        stopping = subprocess.run([*script, "停止", str(self.book_dir)], stdin=subprocess.DEVNULL, env=home, timeout=180, **opts)
        self.assertEqual(stopping.returncode, 3, stopping.stdout.decode("utf-8", "replace"))
        self.assertIsNone(going.poll())
        said, _ = going.communicate(b"{}\n", timeout=180)
        self.assertEqual(going.returncode, book_app.UNCONFIRMED, said.decode("utf-8", "replace"))
        self.nothing_went()

    def test_b_the_tray_does_not_say_stopped_too_early(self) -> None:
        held = self.go()
        halted = lambda: [b["halted"] for b in desk_host.route(self.desk, "GET", "/shell/busy", None)[1]["books"]]
        self.assertEqual((halted(), self.desk.look("混")["halted"]), ([False], False))  # 账本上写着停着，可有一条正要开工
        self.assertEqual(desk_host.route(self.desk, "POST", "/shell/stop", {})[1], {"stopped": ["混"], "failed": []})
        self.assertEqual((halted(), self.desk.look("混")["halted"]), ([False], False))  # 停止那条命令起了，还没记下
        noted, go = threading.Event(), threading.Event()
        real = book_app._App.wait_for_writer

        def later(app, store, folder):  # 停止刚记下、还没等完：这时已经算停妥，不必等它收尾
            noted.set()
            self.assertTrue(go.wait(120))
            return real(app, store, folder)

        with mock.patch.object(book_app._App, "wait_for_writer", later):
            stopping = threading.Thread(target=self.desk.jobs["混"][-1].let_go)
            stopping.start()
            try:
                self.assertTrue(noted.wait(120))
                self.assertEqual((halted(), self.desk.look("混")["halted"]), ([True], True))
            finally:
                go.set()
                stopping.join(120)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.assertEqual(halted(), [])
        self.nothing_went()

    def test_b_the_tray_asks_stops_and_quits_for_real(self) -> None:
        """照外壳退出那一段走真请求：问、停、一直问到停妥、退。停止记下以前不报停妥；退了后台真关门，那条还没开工的命令照样一件不发。"""
        server = workbench.Server(self.desk)
        key = json.loads(desk_host.announce(server))["shell_key"]
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        serving.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        link = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def shell(path: str, body: dict | None = None) -> dict:
            asked = urllib.request.Request(f"http://{server.host}{path}", None if body is None else json.dumps(body).encode(),
                                           {"X-Shell-Key": key, "Content-Type": "application/json"})
            with link.open(asked, timeout=60) as got:
                return json.load(got)

        halted = lambda: [(b["name"], b["halted"]) for b in shell("/shell/busy")["books"]]
        held = self.go()
        self.assertEqual(halted(), [("混", False)])
        self.assertEqual(shell("/shell/stop", {}), {"stopped": ["混"], "failed": []})
        self.assertEqual(halted(), [("混", False)])  # 停止那条命令起了，还没记下
        self.assertEqual(self.desk.jobs["混"][-1].let_go(), 3)
        self.assertEqual(halted(), [("混", True)])  # 记下了；没开工的那条还在，可它已经办不成了
        self.assertEqual(shell("/shell/quit", {}), {"quit": True})
        serving.join(30)
        self.assertFalse(serving.is_alive())
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.nothing_went()

    def test_b_a_second_stop_is_not_turned_away(self) -> None:
        """上一条停止还在等收尾，又点了继续：这时再叫停，工作台要收，不能说“正在办”。"""
        self.do("stop")
        with self.assertRaises(workbench.Refused):
            self.do("stop")
        held = self.go()
        self.do("stop")
        self.assertEqual(self.desk.jobs["混"][-1].let_go(), 3)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.nothing_went()

    def test_c_an_approved_one_is_not_paid_for(self) -> None:
        self.approve()
        money, account = f.rows(self.book_dir, MONEY), self.ask("account")["uncertain"]
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        code = held.let_go()
        self.nothing_went()
        self.assertEqual(code, book_app.UNCONFIRMED, held.said)
        self.assertEqual((f.rows(self.book_dir, MONEY), self.ask("account")["uncertain"]), (money, account))  # 占额不放也不结
        self.assertEqual(self.ask("go_on_list")["counts"]["reissue"], 0)  # 停过以后，那一次点头不算了

    def test_c_changing_the_service_is_held_to_the_same(self) -> None:
        typed = f.spoken_args([x for x in self.tell("换服务", self.book_dir, "--上限", "4M", code=0).splitlines() if "--码" in x][-1])
        meta = f.rows(self.book_dir, META)
        self.assertIn(self.at_the_door(*typed)[0], REFUSED)
        self.nothing_went()
        self.assertEqual(f.rows(self.book_dir, META), meta)

    def test_d_stopping_twice_with_nothing_going(self) -> None:
        everything = lambda: [f.rows(self.book_dir, f"SELECT * FROM {t}") for t in ("order_events", "send_attempts", "work_orders", "decisions", "book_meta")]
        before, token = everything(), self.ask("go_on_list")["token"]
        for _ in range(2):
            self.tell("停止", self.book_dir, code=3)
        app_deal.stop_here(self.desk, self.book_dir, {})
        self.assertEqual((everything(), self.ask("go_on_list")["token"]), (before, token))  # 看过的清单也还认
        self.assertEqual(list(self.book_dir.glob(LOCKS)), [])

    def test_d_an_empty_shell_is_swept_up(self) -> None:
        """进程没了、锁文件还在的：不当它要开工，顺手清掉，不添停止。"""
        shell = self.book_dir / LOCKS.replace("*", "1_dead")
        shell.write_bytes(b"1".ljust(32, b"\0") + b"0;")
        stops = f.rows(self.book_dir, STOPS)
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual((f.rows(self.book_dir, STOPS), shell.exists()), (stops, False))

    def test_e_looked_at_again_it_goes_on(self) -> None:
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED)
        self.approve()
        fresh = self.ask("go_on_list")
        self.assertNotEqual(fresh["token"], self.token)
        self.do("go_on", list=fresh["token"])
        again = self.desk.jobs["混"][-1]
        self.assertEqual(again.let_go(), 3, again.said)  # 还有别的没回音，办完这几件又停下
        self.assertEqual(len(self.service.received) - self.sent, len(fresh["reissue"]) + len(fresh["ordinary"]))
        self.assertGreater(len(self.service.received), self.sent)

    def test_f_one_already_on_its_way_is_let_finish(self) -> None:
        """第一件真发出去、对方正要回的时候叫停：这一件照收照记，后面一件不发。"""
        self.approve()
        ((stops,),), before = f.rows(self.book_dir, STOPS), {r[0] for r in f.rows(self.book_dir, MONEY)}
        on_the_way = []

        def leave(seconds: float) -> None:
            raise KeyboardInterrupt  # 停止记下就行，不在这里等收完：那一件正等着这边回话

        def trouble(request):
            if not on_the_way:  # 对方已经收到这一件，还没回话
                on_the_way.append(request)
                on_the_way.append(f.command("停止", self.book_dir, seams=book_app.Seams(sleep=leave)))
            return None

        self.trouble = trouble
        self.tell("继续", self.book_dir, "--同时", 1, "--清单", self.ask("go_on_list")["token"], code=3)
        self.assertEqual((on_the_way[1][0], state_of(self.book_dir), len(self.service.received)), (book_app.HALTED, "stopped", self.sent + 1), on_the_way[1])
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        new = [r for r in f.rows(self.book_dir, MONEY) if r[0] not in before]
        self.assertEqual([(r[1], r[2]) for r in new], [("processed", "settled")])
        self.assertIsNotNone(new[0][4])


class TestTheOneInHand(test_unanswered_desk.base.ApiBookCase):
    def test_f_the_next_one_in_hand_stays_in_hand(self) -> None:
        """两页照录一起开好、一件件发：头一页对方收到了、还没回话时叫停。第二页就在手上待发，没有发出去；再点继续，它才发出去。"""
        book, stopped = self.shelf / "待发", []

        def leave(seconds: float) -> None:
            raise KeyboardInterrupt  # 停止记下就行，不等收完：那一件正等着这边回话

        def trouble(request):
            if request.process_name == "transcribe" and not stopped:
                stopped.append(f.command("停止", book, seams=book_app.Seams(sleep=leave)))
            return None

        self.trouble = trouble
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读页", "1-2", "--同时", 1, "--批处理", "都即时", code=3)
        self.assertEqual([code for code, _ in stopped], [book_app.HALTED], stopped)
        copies = lambda: [r.units[0].unit_id for r in self.heard if r.process_name == "transcribe"]
        (first,), sent = copies(), len(self.service.received)
        orders = f.rows(book, "SELECT o.target_units_json, o.status, COUNT(a.attempt_id) FROM work_orders o LEFT JOIN send_attempts a USING (order_id) "
                              "WHERE o.process_name = 'transcribe' GROUP BY o.order_id")
        (left,) = [json.loads(units)[0]["unit_id"] for units, status, sends in orders if (status, sends) == ("pending", 0)]  # 手上真有一件，一次也没发过
        self.assertEqual((len(orders), left != first, state_of(book)), (2, True, "stopped"))
        self.assertEqual(sum(f.rows(book, "SELECT COUNT(*) FROM send_attempts")[0]), sent)  # 书里记的发送也没有多
        self.tell("继续", book, code=7)
        self.assertIn(left, copies())


class TestTheStartLock(StoppedBook):
    def test_what_it_tells_the_one_who_stops(self) -> None:
        ((stops,),) = f.rows(self.book_dir, "SELECT COUNT(*) FROM order_events WHERE event_type IN ('book_stopped', 'book_paused')")
        start = book_app.Start(self.book_dir)
        self.addCleanup(start.close)
        self.assertEqual(start.stops, stops)
        for now, there in ((stops - 1, True), (stops, True), (stops + 1, False)):
            self.assertEqual(book_app.starting(self.book_dir, now), there, now)
        with mock.patch.object(ProcessSessionLock, "noted", return_value=None):  # 数还没记上：当它在
            self.assertTrue(book_app.starting(self.book_dir, stops + 1))
        start.close()
        self.assertFalse(book_app.starting(self.book_dir, stops))

    def test_every_command_that_sends_carries_one(self) -> None:
        """会发的都拿，只看单子的、停止、网页都不拿；开不了工退出以后不留下。"""
        seen, real = [], book_app.Start

        def note(folder: Path, *args, **more):
            seen.append(folder)
            return real(folder, *args, **more)

        code = "0" * 12
        sends = [("继续", "--清单", code), ("确认换服务", "--码", code), ("确认补办", "--附项", "导读", "--码", code), ("首次委托", "--码", code),
                 ("确认开工", "--码", code), ("确认报价", "--码", code), ("试译", "--码", code), ("牵连", "--码", code), ("查错", "s1", "--版", "1", "--问", "对吗", "--码", code)]
        self.assertEqual({a for a, *_ in sends}, book_app.SENDING_ACTIONS)
        with mock.patch.object(book_app, "Start", note):
            for action, *more in sends:
                with self.subTest(action):
                    seen.clear()
                    got, said = f.command(action, self.book_dir, *more)
                    self.assertNotEqual(got, 0, said)
                    self.assertEqual(seen, [self.book_dir], said)
            seen.clear()
            for action, *more in (("继续", "--看"), ("停止",), ("进度",), ("补办", "--附项", "导读"), ("试译",)):
                f.command(action, self.book_dir, *more)
            self.assertEqual(seen, [])
        self.assertFalse(book_app.starting(self.book_dir, 0))
        self.nothing_went()

    def test_a_real_job_lets_go_when_it_is_done(self) -> None:
        """真的 Job：起进程以前就拿着，起步时停过几次交给了命令，命令完了自己放开。"""
        ((stops,),) = f.rows(self.book_dir, "SELECT COUNT(*) FROM order_events WHERE event_type IN ('book_stopped', 'book_paused')")
        with mock.patch.object(workbench, "Job", test_unanswered_desk.REAL_JOB):
            self.do("go_on", list="0" * 12)
            job = self.desk.jobs["混"][-1]
            self.assertEqual((job.stops_before, job.running and book_app.starting(self.book_dir, stops)), (stops, True))
            job.process.wait(180)
        (watch,) = [t for t in threading.enumerate() if t.name == f"start-{job.process.pid}"] or [None]
        if watch is not None:
            watch.join(60)
        self.assertEqual((job.facts()["code"], job.facts()["why"], book_app.starting(self.book_dir, stops)), (5, "list", False), job.facts()["said"])
        self.nothing_went()


# 借来的那一套在它自己的文件里跑，这里不重跑
for _name in [n for n in dir(test_unanswered_desk.TestDeskAndCommand) if n.startswith("test_")]:
    setattr(StoppedBook, _name, None)


if __name__ == "__main__":
    import unittest

    unittest.main()
