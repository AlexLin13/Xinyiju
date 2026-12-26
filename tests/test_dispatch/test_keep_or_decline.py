"""没有回音的件：先留着和不补发分开测。发了几次看假传输，占额照实收的请求字节手算。"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests import api_wires as w
from tests.test_dispatch import test_pay_again as pay
from tests.test_dispatch.test_go_on_list import late
from tests.test_dispatch.test_token_gate import ANTHROPIC, Ledger, on_the_wire
from xinyiju import api_pace, unanswered
from xinyiju import commission as cm
from xinyiju import plan as plans
from xinyiju.dispatch import reissue_asked
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


class KeepOrDecline(Ledger):
    lost, go_on, item, agree = pay.PayAgain.lost, pay.PayAgain.go_on, pay.PayAgain.item, pay.PayAgain.agree

    def two(self, name: str):
        store, disp, wire, (a, b) = self.lost(1, 2, name=name)
        BookRunner(disp).run_until_idle()  # 问过了，停着等读者
        return store, disp, wire, a, b, sum(map(on_the_wire, wire.sent))

    def look(self, disp) -> dict[str, tuple[str, bool]]:
        return {i["attempt"]: (i["choice"], i["prompt"]) for i in disp.uncertain_items()}

    def reopen(self, store, disp, wire):
        disp.close()
        store.close()
        store = BookStore.open_book(store.book_dir)
        self.addCleanup(store.close)
        return store, self.dispatcher(store, wire)

    def test_keeping_one_puts_only_that_reminder_away(self) -> None:
        store, disp, wire, a, b, held = self.two("留")
        before = store.get_book_meta()
        for _ in range(2):  # 双击
            disp.keep_waiting(a, self.item(disp, a)["token"])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM order_events WHERE event_type = ?", (unanswered.KEPT,)).fetchone()[0], 1)
        for _ in range(2):
            self.assertEqual(self.look(disp), {a: ("kept", False), b: ("none", True)})
            self.assertEqual((unanswered.prompts(store.conn), unanswered.kept(store.conn)), ([b], [a]))
            self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (2, (0, 0, held), "uncertain"))
            self.assertEqual((store.get_book_meta()["run_state"], store.get_book_meta()["stop_reason"]), (before["run_state"], before["stop_reason"]))
            store, disp = self.reopen(store, disp, wire)
        self.go_on(disp)  # 继续也不放行、不再为它提醒；挡还照旧挡着
        self.assertEqual((len(wire.sent), self.look(disp), store.get_book_meta()["run_state"], reissue_asked(store.conn)),
                         (2, {a: ("kept", False), b: ("none", True)}, "paused", [a, b]))

    def test_a_kept_one_can_be_settled_later(self) -> None:
        store, disp, wire, a, b, held = self.two("再定")
        for attempt in (a, b):
            disp.keep_waiting(attempt, self.item(disp, attempt)["token"])
        self.assertEqual((unanswered.prompts(store.conn), self.item(disp, a)["actions"]), ([], ["decline_reissue", "reissue"]))
        self.agree(disp, a)
        self.assertEqual(self.look(disp), {a: ("approved", False), b: ("kept", False)})
        with self.assertRaisesRegex(ValueError, "已经准许"):  # 准许了又说留着：不许糊涂过去
            disp.keep_waiting(a, self.item(disp, a)["token"])
        disp.decline_reissue(b, self.item(disp, b)["token"])
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (3, (150, 0, held)))
        self.assertEqual({c["attempt"]: c["choice"] for c in unanswered.closed(store)}, {a: "used", b: "declined"})

    def test_a_yes_that_lapsed_does_not_come_back_after_keeping(self) -> None:
        """准许以后换了型号，准许作废；说了先留着，再换回原来的型号，旧准许也不能活过来。"""
        store, disp, wire, (a,) = self.lost(1)
        model = self.item(disp, a)["model"]
        self.agree(disp, a)

        def change(to: str) -> None:
            offer = plans.change_offer(store, plan={"default": to})
            plans.accept_change(store, offer["token"], plan={"default": to})

        disp.pause_book()
        change(ANTHROPIC)
        self.assertEqual(self.look(disp), {a: ("stale", True)})
        disp.keep_waiting(a, self.item(disp, a)["token"])
        change(model)
        with mock.patch.object(cm, "stops", return_value={}):  # 连停过几次都抹平，旧码又对得上了
            self.assertEqual(self.look(disp), {a: ("kept", False)})
            self.go_on(disp)
            self.assertEqual(len(wire.sent), 1)
            self.agree(disp, a)
            self.go_on(disp)
        self.assertEqual(len(wire.sent), 2)

    def test_declining_one_settles_only_that_one(self) -> None:
        store, disp, wire, a, b, held = self.two("弃")
        code = self.item(disp, a)["token"]
        disp.decline_reissue(a, code)
        for _ in range(2):
            self.assertEqual((self.look(disp), unanswered.prompts(store.conn)), ({b: ("none", True)}, [b]))
            self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (2, (0, 0, held), "failed"))
            (gone,) = unanswered.closed(store)
            self.assertEqual((gone["attempt"], gone["choice"], gone["account"], gone["actions"], gone["facts"]["actual"]), (a, "declined", "uncertain_charged", [], None))
            store, disp = self.reopen(store, disp, wire)
        for act in (disp.decline_reissue, disp.grant_reissue, disp.keep_waiting):
            with self.assertRaises(cm.StaleConfirmation):
                act(a, code)
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 2)
        self.assertTrue(disp.deliver_external_response(late(a, "U0001")))  # 放弃以后回件才到：只更正这一笔
        self.assertEqual((self.money(store), disp.get_work_order("tl_1")["status"]), ((90, 0, held - on_the_wire(wire.sent[0])), "failed"))

    def test_every_order_is_in_one_place(self) -> None:
        store, disp, wire, (a, b, c, x) = self.lost(1, 2, 3, 4)
        disp.stop_book()
        disp.keep_waiting(b, self.item(disp, b)["token"])
        self.agree(disp, c)
        disp.decline_reissue(x, self.item(disp, x)["token"])
        for n in (5, 6):
            self.order(disp, f"tl_{n}", units=pay.one_unit(n))
        (row,) = unanswered.tally(store, disp.uncertain_items())
        self.assertEqual((row["round"], row["total"], row["counts"]),
                         (11, 6, {"done": 0, "out": 0, "ready": 2, "approved": 1, "to_decide": 1, "kept": 1, "waiting": 0, "failed": 1}))
        self.assertEqual(row["orders"], {"to_decide": ["tl_1"], "kept": ["tl_2"], "approved": ["tl_3"], "failed": ["tl_4"], "ready": ["tl_5", "tl_6"]})
        self.go_on(disp)
        (row,) = unanswered.tally(store, disp.uncertain_items())
        self.assertEqual((sum(row["counts"].values()), row["counts"]["done"], row["counts"]["to_decide"], row["counts"]["kept"]), (6, 3, 1, 1))

    def test_wrong_ones_change_nothing(self) -> None:
        store, disp, wire, a, b, _ = self.two("甲书")
        other_store, other, _, x, _, _ = self.two("乙书")
        code = self.item(disp, a)["token"]
        def marks() -> tuple:
            return tuple(s.conn.execute("SELECT COUNT(*), (SELECT COUNT(*) FROM decisions) FROM order_events").fetchone()[:] for s in (store, other_store))
        before = marks()
        for disp_, attempt, token in ((other, a, code), (disp, b, code), (disp, a, "0" * 12), (disp, "att_没有", code), (other, x, code)):
            for act in ("keep_waiting", "decline_reissue"):
                with self.assertRaises(cm.StaleConfirmation):
                    getattr(disp_, act)(attempt, token)
        with mock.patch.object(disp.store, "_append_event", side_effect=OSError("盘满了")), self.assertRaises(OSError):
            disp.keep_waiting(a, code)
        self.assertEqual((marks(), self.look(disp)), (before, {a: ("none", True), b: ("none", True)}))
        disp.stop_book()
        with self.assertRaises(cm.StaleConfirmation):  # 看过以后停过：过期
            disp.keep_waiting(a, code)
        self.assertEqual(self.look(disp)[a], ("none", True))

    def test_too_early_to_say(self) -> None:
        store = self.book()
        disp = self.dispatcher(store, w.ApiWire(TimeoutError()))
        self.order(disp)
        self.one(disp)
        (item,) = disp.uncertain_items()
        self.assertEqual((item["prompt"], item["actions"]), (False, []))
        with self.assertRaisesRegex(ValueError, "还在等"):
            disp.keep_waiting(item["attempt"], item["token"])

    def test_one_line_to_copy(self) -> None:
        store, disp, wire, (a,) = self.lost(1)
        need = on_the_wire(wire.sent[0])
        with store.immediate_transaction() as conn:
            conn.execute("INSERT INTO order_events (attempt_id, event_type, detail_json, created_at) VALUES (?, ?, ?, 0)", (a, api_pace.WIRE, json.dumps(
                {"stage": "body", "kind": "truncated", "elapsed_ms": 320, "status": 200, "declared": 9, "received": 2, "service_id": None, "service_id_from": None})))
        got = unanswered.told(store, a)
        self.assertEqual(got["copy"], f"本地 {a}｜服务编号未知｜读正文截断｜320 ms｜声明 9 B，收到 2 B｜预留 {need:,} Token｜实际费用未知")
        with store.immediate_transaction() as conn:
            conn.execute("DELETE FROM order_events WHERE event_type = ?", (api_pace.WIRE,))  # 旧版办的，没有记
        got = unanswered.told(store, a)
        self.assertEqual(got["copy"], f"本地 {a}｜服务编号未知｜断在哪里未知｜耗时未知｜收了多少未知｜预留 {need:,} Token｜实际费用未知")
        self.assertEqual([got["facts"][k] for k in ("service_id", "received", "declared", "actual", "elapsed_ms")], [None] * 5)
        with self.assertRaises(ValueError):
            unanswered.told(store, "att_没有")


if __name__ == "__main__":
    unittest.main()
