"""同时发几件：几个帮手各开各的书库连接去领，闸和账还是一本。成果和一件件办的一样，停、断、出错都不漏。"""

from __future__ import annotations

import io
import threading
import unittest

from tests.h_books import QuickBook, orders, plain
from tests import api_wires as w
from tests.test_dispatch.test_real_connection import RealCase
from xinyiju import book_app
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju.connector import ConnectorRegistry
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig, reissue_asked
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


reply, asked = w.ds, w.asked


def good(body: bytes) -> bytes:
    """照发来的那几段交齐。"""
    return reply({"segments": [{"segment_id": u["unit_id"], "translation": f"译{u['unit_id']}", "new_names": []} for u in asked(body)["units"]]},
                 prompt=50, output=20)


class AtOnce(RealCase):
    COST = 50 + 20

    def many(self, wire: w.ApiWire, count: int = 8, helpers: int = 4, **more) -> BookDispatcher:
        self.store = self.book(more.pop("name", "书"), budget=more.pop("budget", 10_000_000))
        disp = self.dispatcher(self.store, wire, **more)
        disp.at_once = helpers
        for n in range(count):
            disp.create_work_order(order_id=f"tl_{n}", round_no=11, process_name="translate", max_cost_micros=1,
                                   units=[WorkUnit(f"U{n:04d}", {"source_text": f"Line {n}."})])
        return disp

    def statuses(self, disp: BookDispatcher, count: int = 8) -> list[str]:
        return [disp.get_work_order(f"tl_{n}")["status"] for n in range(count)]

    def no_helper_left(self) -> None:
        self.assertEqual([t.name for t in threading.enumerate() if t.name.startswith("发件")], [])

    def test_really_together_and_the_same_book_in_the_end(self) -> None:
        together, wire, seen = threading.Barrier(4), w.ApiWire(answer=good), {}
        wire.before_read = lambda: together.wait(20)  # 四件都写出去了才有一件回得来；一件件办的话在这里等到超时
        disp = self.many(wire)
        BookRunner(disp).run_until_idle()
        for name, helpers in (("一件", 1), ("四件", 4)):
            if helpers == 1:
                disp = self.many(w.ApiWire(answer=good), helpers=1, name=name)
                BookRunner(disp).run_until_idle()
            seen[name] = ({k: v.content for k, v in self.store.list_adopted_artifacts(artifact_kind="translation").items()},
                          self.statuses(disp), self.money(self.store), len(disp.list_attempts()))
            if helpers == 1:
                self.store = BookStore.open_book(self.root / "书")
                self.addCleanup(self.store.close)
                disp = self.dispatcher(self.store, wire)
        self.assertEqual(seen["一件"], seen["四件"])
        self.assertEqual(seen["四件"][2], (8 * self.COST, 0, 0))
        self.no_helper_left()

    def test_only_one_gets_the_last_of_the_money(self) -> None:
        disp = self.many(w.ApiWire(answer=good), count=1)
        need = disp.claim_next_attempt().reserved_max_cost_micros
        wire = w.ApiWire(answer=good)
        disp = self.many(wire, count=4, name="抢", budget=need)
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(self.store)), (1, (self.COST, 0, 0)))
        self.assertEqual(self.store.get_book_meta()["stop_reason"], "budget_exhausted")

    def test_stop_lets_what_is_out_come_back_and_takes_no_more(self) -> None:
        wire, together, stopped = w.ApiWire(answer=good), threading.Barrier(4), threading.Event()

        def stop_when_all_are_out() -> None:
            if together.wait(20) == 0:  # 四件都在外了，由另一个窗口敲停止
                other = BookStore(self.store.book_dir)
                other.open()
                stopper = BookDispatcher(other, ConnectorRegistry())
                stopper.stop_book()
                stopper.close()
                other.close(do_checkpoint=False)
                stopped.set()
            stopped.wait(20)

        wire.before_read = stop_when_all_are_out
        disp = self.many(wire)
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(self.store)), (4, (4 * self.COST, 0, 0)))
        self.assertEqual(sorted(self.statuses(disp)), ["completed"] * 4 + ["pending"] * 4)
        self.no_helper_left()

    def test_one_line_breaks_and_the_book_follows_the_usual_rules(self) -> None:
        def answer(body: bytes):
            return TimeoutError() if asked(body)["units"][0]["unit_id"] == "U0002" else good(body)

        wire = w.ApiWire(answer=answer)
        disp = self.many(wire)
        runner = BookRunner(disp)
        runner.run_until_idle()  # 别的照办完，断的那一件占着钱等
        self.assertEqual((len(wire.sent), self.statuses(disp).count("completed"), self.statuses(disp)[2]), (8, 7, "uncertain"))
        self.assertGreater(self.money(self.store)[2], 0)
        self.now += 11
        runner.run_until_idle()
        self.assertEqual((len(wire.sent), self.store.get_book_meta()["run_state"], len(reissue_asked(self.store.conn))), (8, "paused", 1))

    def test_a_helper_in_trouble_is_heard_and_nothing_is_lost(self) -> None:
        class Boom(BaseException):
            pass

        hits = []

        def boom(_: str) -> None:
            hits.append(1)
            if len(hits) == 2:
                raise Boom

        wire = w.ApiWire(answer=good)
        disp = self.many(wire, fault_injector=FaultInjectionConfig("after_reserve_before_send", boom))
        with self.assertRaises(Boom):
            BookRunner(disp).run_until_idle()
        self.no_helper_left()
        self.assertLess(len(wire.sent), 8)  # 别的帮手收完手上的就不再领
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM send_attempts WHERE outcome = 'in_flight'").fetchone()[0], 1)
        disp.fault_injector = FaultInjectionConfig()
        BookRunner(disp).run_until_idle()  # 占了额没发出去的那一件，照规矩按结果不明；其余办完
        self.assertEqual(sorted(self.statuses(disp)), ["completed"] * 7 + ["uncertain"])


class TheChoice(RealCase):
    def test_the_default_and_a_choice_that_stays_with_the_book(self) -> None:
        app = book_app._App(book_app.Seams(), io.StringIO())

        def made(store: BookStore) -> tuple[int, int]:
            disp = app.dispatcher(store, self.link(w.ApiWire(), store))
            disp.close()
            return disp.at_once, disp.config.max_in_flight_orders

        real = self.book("真")
        fake = BookStore.create_book(self.root / "假", book_id="b2", title="t", selected_connector_name="fake_front",
                                     selected_model="fake-m1", budget_limit_micros=10_000_000)
        self.addCleanup(fake.close)
        self.assertEqual((made(real), made(fake)), ((4, 4), (1, 4)))
        cm.set_at_once(real, 1)
        cm.set_at_once(fake, 6)
        self.assertEqual((made(real), made(fake)), ((1, 4), (6, 6)))
        args = book_app._parse(["继续", "x", "--同时", "1"])
        self.assertEqual(args.at_once, 1)
        for bad in ("0", "17", "多"):
            with self.assertRaises(book_app.Halt):
                book_app._parse(["继续", "x", "--同时", bad])
        with self.assertRaises(ValueError), d.writing(real) as writer:
            writer.save(cm.AT_ONCE, d.BOOK_ID, {"count": 0}, "reader")


class TheSampleBook(QuickBook):
    def test_reading_the_sample_together_gives_the_same_draft(self) -> None:
        """读页一路都走：放大、复看、落笔、重派。四件同时和一件件办，底本、实收的件和账一样。"""
        got = []
        for name, helpers in (("one", 1), ("four", 4)):
            self.quick_book(name)
            self.disp.at_once = helpers
            snap = self.read()
            got.append((plain(snap), sorted(orders(self.fake)), self.store.recompute_summary()["committed_micros"]))
        self.assertEqual(got[0], got[1])
        self.assertGreater(len(got[0][1]), 15)


if __name__ == "__main__":
    unittest.main()
