"""点了头、命令还没拿到书锁，这时叫停：那条命令开不了工，旧清单作废，一件不发。M01-A 至 M01-F。

先后由用例自己排死：工作台起的命令先截下来不跑，或者停在拿书锁的门口，停止办完再放行；不靠睡几秒碰运气。
实收几件数离线服务收到的，不看书库自己的账。预计 40 秒。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.test_dispatch.test_stop_and_redo import state_of
from tests.test_integration import test_unanswered_desk
from xinyiju import app_deal, book_app, credentials, desk_host, workbench
from xinyiju.storage import BookStore, ProcessSessionLock

STOPS = "SELECT COUNT(*) FROM order_events WHERE event_type = 'book_stopped'"
MONEY = "SELECT attempt_id, outcome, accounting_state, reserved_max_cost_micros, actual_cost_micros FROM send_attempts ORDER BY rowid"
META = "SELECT run_state, stop_reason, budget_limit_micros, selected_model FROM book_meta"
REFUSED = (book_app.HALTED, book_app.UNCONFIRMED)


class Held:
    """工作台起了、还没跑到拿书锁的一条命令。待启动锁由它拿着，跑完才放，和真的 Job 一样。"""

    def __init__(self, action: str, argv: list[str], secret=None, *, start: book_app.Start | None = None) -> None:
        self.action, self.argv, self.start, self.running, self.code, self.said = action, argv, start, True, None, ""

    def facts(self) -> dict:
        return {"id": 0, "action": self.action, "running": self.running, "code": self.code, "said": self.said, "why": ""}

    def let_go(self) -> int:
        with mock.patch.dict(os.environ, {book_app.START_STOPS: "" if self.start is None else str(self.start.stops)}):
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
        money, meta, ((stops,),) = f.rows(self.book_dir, MONEY), f.rows(self.book_dir, META), f.rows(self.book_dir, STOPS)
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        self.tell("停止", self.book_dir, code=3)  # 那条命令还停在门口：已经替它记过一笔，不再添
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.nothing_went()
        self.tell("继续", self.book_dir, "--清单", self.token, code=book_app.UNCONFIRMED)  # 那张旧清单，再点也不认
        self.nothing_went()
        self.assertEqual((f.rows(self.book_dir, MONEY), f.rows(self.book_dir, META)), (money, meta))

    def test_a_raising_the_cap_at_the_same_time(self) -> None:
        meta, shown = f.rows(self.book_dir, META), self.ask("go_on_list", cap="4M")["token"]
        self.do("go_on", list=shown, cap="4M")
        held = self.desk.jobs["混"][-1]
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.nothing_went()
        self.assertEqual(f.rows(self.book_dir, META), meta)

    def test_a_without_a_list(self) -> None:
        """命令行不带清单直接继续的，也听拿锁以前叫的停；连着要加的上限一样不动。"""
        meta = f.rows(self.book_dir, META)
        for more in ((), ("--上限", "4M")):
            with self.subTest(more):
                code, said = self.at_the_door("继续", self.book_dir, *more)
                self.assertEqual((code, "点了停止" in said), (book_app.HALTED, True), said)
                self.nothing_went()
        self.assertEqual(f.rows(self.book_dir, META), meta)

    def test_a_in_real_processes(self) -> None:
        """两条都是真进程：继续停在等密钥那一处（已经起来，没拿锁），停止从头办到完，再放行。"""
        held = self.go()
        home, script = {**os.environ, "PYTHONIOENCODING": "utf-8"}, [sys.executable, str(book_app.REPO_ROOT / "scripts" / "book.py")]
        opts = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "cwd": book_app.REPO_ROOT}
        going = subprocess.Popen([*script, *held.argv, credentials.PIPE_FLAG], stdin=subprocess.PIPE,
                                 env={**home, book_app.START_STOPS: str(held.start.stops)}, **opts)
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
        item = self.ask("unknown")["items"][0]
        self.do("reissue", attempt=item["attempt"], token=item["token"])
        self.assertEqual(self.ask("go_on_list")["counts"]["reissue"], 1)
        money, account = f.rows(self.book_dir, MONEY), self.ask("account")["uncertain"]
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED, held.said)
        self.nothing_went()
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
        self.assertEqual(list((self.book_dir / BookStore.LOCKS_DIRNAME).glob(f"session_{book_app.START_LOCK}*")), [])

    def test_d_an_empty_shell_is_swept_up(self) -> None:
        """进程没了、锁文件还在的：不当它要开工，顺手清掉，不添停止。"""
        shell = self.book_dir / BookStore.LOCKS_DIRNAME / f"session_{book_app.START_LOCK}1_dead.lock"
        shell.write_bytes(b"1".ljust(32, b"\0") + b"0;")
        stops = f.rows(self.book_dir, STOPS)
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual((f.rows(self.book_dir, STOPS), shell.exists()), (stops, False))

    def test_e_looked_at_again_it_goes_on(self) -> None:
        held = self.go()
        self.tell("停止", self.book_dir, code=3)
        self.assertEqual(held.let_go(), book_app.UNCONFIRMED)
        item = self.ask("unknown")["items"][0]
        self.do("reissue", attempt=item["attempt"], token=item["token"])
        fresh = self.ask("go_on_list")
        self.assertNotEqual(fresh["token"], self.token)
        self.do("go_on", list=fresh["token"])
        again = self.desk.jobs["混"][-1]
        self.assertEqual(again.let_go(), 3, again.said)  # 还有别的没回音，办完这几件又停下
        self.assertEqual(len(self.service.received) - self.sent, len(fresh["reissue"]) + len(fresh["ordinary"]))
        self.assertGreater(len(self.service.received), self.sent)

    def test_f_one_already_on_its_way_is_let_finish(self) -> None:
        """第一件真发出去、对方正要回的时候叫停：这一件照收照记，后面一件不发。"""
        item = self.ask("unknown")["items"][0]
        self.do("reissue", attempt=item["attempt"], token=item["token"])
        ((stops,),), before = f.rows(self.book_dir, STOPS), {r[0] for r in f.rows(self.book_dir, MONEY)}
        real, on_the_way = book_app.BookDispatcher.stop_book, []

        def trouble(request):
            if not on_the_way:  # 对方已经收到这一件，还没回话
                on_the_way.append(request)
                store = book_app._open(self.book_dir, holding_lock=False)
                try:
                    other = book_app.BookDispatcher(store, book_app.ConnectorRegistry())
                    real(other)
                    other.close()
                finally:
                    store.close(do_checkpoint=False)
            return None

        self.trouble = trouble
        self.tell("继续", self.book_dir, "--同时", 1, "--清单", self.ask("go_on_list")["token"], code=3)
        self.assertEqual((len(on_the_way), state_of(self.book_dir), len(self.service.received)), (1, "stopped", self.sent + 1))
        self.assertEqual(f.rows(self.book_dir, STOPS), [(stops + 1,)])
        new = [r for r in f.rows(self.book_dir, MONEY) if r[0] not in before]
        self.assertEqual([(r[1], r[2]) for r in new], [("processed", "settled")])
        self.assertIsNotNone(new[0][4])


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
