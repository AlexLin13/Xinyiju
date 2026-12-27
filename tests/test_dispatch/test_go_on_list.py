"""点继续以前看的清单，和真发出去的逐件对。

真发了哪几件由假传输数：看实收的正文里是哪一段；书库自己的账不当答案。占额照实收的请求字节手算。
"""

from __future__ import annotations

import json
import threading
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.test_dispatch import test_pay_again as pay  # 只借它的办法；不直接引入用例类，免得在这里又跑一遍
from tests.test_dispatch.test_pay_again import one_unit
from tests.test_dispatch.test_token_gate import ANTHROPIC, OPENAI, Ledger, on_the_wire
from xinyiju import commission as cm
from xinyiju import connections, decisions, unanswered
from xinyiju import plan as plans
from xinyiju.connector import ConnectorResponse
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


def units_of(sent: dict[str, Any]) -> str:
    """这一次实收的是哪一段。"""
    (unit,) = json.loads(json.loads(sent["body"])["messages"][-1]["content"].split("\n")[1])["units"]
    return unit["unit_id"]


def late(attempt: str, unit: str, cost: int = 90) -> ConnectorResponse:
    return ConnectorResponse(attempt, "ok", raw_text=json.dumps({"segments": [{"segment_id": unit, "translation": "迟到。", "new_names": []}]}), actual_cost_micros=cost)


class Listed(Ledger):
    lost, go_on, item, agree = pay.PayAgain.lost, pay.PayAgain.go_on, pay.PayAgain.item, pay.PayAgain.agree

    def mixed(self, name: str = "混着") -> tuple[BookStore, BookDispatcher, w.ApiWire, dict[str, str]]:
        """停着的一本：甲准许过补发、乙没定、丁放弃了，另有两件普通的还没发。"""
        store, disp, wire, (a, u, x) = self.lost(1, 2, 4, name=name)
        disp.stop_book()
        disp.decline_reissue(x, self.item(disp, x)["token"])
        self.agree(disp, a)
        for n in (5, 6):
            self.order(disp, f"tl_{n}", units=one_unit(n))
        return store, disp, wire, {"A": a, "U": u, "D": x}

    def test_what_is_listed_is_what_goes(self) -> None:
        store, disp, wire, old = self.mixed()
        before = self.money(store)
        self.assertEqual(len(wire.sent), 3)  # 停着的时候准许：当场一件也不发
        got = disp.go_on_list()
        self.assertEqual((got["counts"], [x["attempt"] for x in got["reissue"]], [x["units"] for x in got["ordinary"]]),
                         ({"ordinary": 2, "reissue": 1}, [old["A"]], [["U0005"], ["U0006"]]))
        self.assertEqual((got["waiting"], got["later"], got["later_new"], got["blocked"]), ([old["U"]], 0, None, ""))
        self.assertEqual((len(wire.sent), self.money(store), len(decisions.listed(store))), (3, before, 2))  # 只看：没发、没占、没用掉准许
        disp.resume_book(listed=got["token"])
        BookRunner(disp).run_until_idle()
        gone = wire.sent[3:]
        self.assertEqual([units_of(s) for s in gone], ["U0001", "U0005", "U0006"])
        self.assertEqual(got["hold"], sum(map(on_the_wire, gone)))
        self.assertEqual(got["old_reserved"], on_the_wire(wire.sent[0]))
        self.assertEqual(self.money(store), (450, 0, before[2]))  # 三件各记 150；旧的三份占额一份没放

    def test_only_the_one_said_yes_to(self) -> None:
        store, disp, wire, (a,) = self.lost(1)
        disp.pause_book()
        self.agree(disp, a)
        got = disp.go_on_list()
        self.assertEqual((got["counts"], len(wire.sent)), ({"ordinary": 0, "reissue": 1}, 1))
        self.go_on(disp)
        self.assertEqual((len(wire.sent), units_of(wire.sent[1]), self.money(store)), (2, "U0001", (150, 0, on_the_wire(wire.sent[0]))))
        self.go_on(disp)
        self.assertEqual((len(wire.sent), disp.go_on_list()["counts"]), (2, {"ordinary": 0, "reissue": 0}))

    def test_an_old_list_does_not_open_the_book(self) -> None:
        def another(store: Any, disp: Any, old: Any) -> None:
            self.order(disp, "tl_7", units=one_unit(7))

        def reply(store: Any, disp: Any, old: Any) -> None:
            disp.deliver_external_response(late(old["A"], "U0001"))

        def model(store: Any, disp: Any, old: Any) -> None:
            offer = plans.change_offer(store, plan={"default": ANTHROPIC})
            plans.accept_change(store, offer["token"], plan={"default": ANTHROPIC})

        def cap(store: Any, disp: Any, old: Any) -> None:
            with store.immediate_transaction() as conn:
                conn.execute("UPDATE book_meta SET budget_limit_micros = budget_limit_micros + 1")

        for change in (another, reply, model, cap, lambda s, disp, o: self.agree(disp, o["U"]), lambda s, disp, o: disp.stop_book()):
            store, disp, wire, old = self.mixed(f"变 {id(change)}")
            shown = disp.go_on_list()["token"]
            disp.check_list(shown)
            change(store, disp, old)
            with self.assertRaises(cm.StaleConfirmation):
                disp.resume_book(listed=shown)
            BookRunner(disp).run_until_idle()
            self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (3, "stopped"))

    def test_an_old_list_does_not_raise_the_cap_either(self) -> None:
        """加授权和核清单在一个事务里：清单过时了，停着的、正开着的两条路都不提上限。"""
        store, disp, wire, _ = self.mixed()
        cap = store.get_book_meta()["budget_limit_micros"]
        shown = unanswered.go_on_list(store, cap=cap + 5, now=self.now, wait_seconds=10.0, most_out=8, connector=disp.connectors.get("api"))["token"]
        self.order(disp, "tl_7", units=one_unit(7))
        for way in (disp.check_list, disp.resume_book):
            with self.subTest(way.__name__), self.assertRaises(cm.StaleConfirmation):
                way(listed=shown, increase_budget_to_micros=cap + 5)
            self.assertEqual((store.get_book_meta()["budget_limit_micros"], cm.current(store)["cap_micros"], len(wire.sent)), (cap, cap, 3))

    def test_the_list_stops_where_the_gate_would(self) -> None:
        store, disp, wire, _ = self.mixed()
        spent = store.recompute_summary()["committed_micros"]
        with store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (spent + 5,))
        got = disp.go_on_list()
        self.assertEqual(got["counts"], {"ordinary": 0, "reissue": 0})
        self.assertIn("剩余额度 5 Token", got["blocked"])
        self.go_on(disp)
        self.assertEqual((len(wire.sent), store.get_book_meta()["stop_reason"]), (3, "budget_exhausted"))
        store, disp, wire, _ = self.mixed("名额满")
        disp.config = type(disp.config)(uncertain_wait_seconds=10.0, max_in_flight_orders=1)  # 乙占着唯一的名额：只有补发走得了
        self.assertEqual(disp.go_on_list()["counts"], {"ordinary": 0, "reissue": 1})
        self.go_on(disp)
        self.assertEqual([units_of(s) for s in wire.sent[3:]], ["U0001"])

    def test_a_new_price_is_said_on_the_list(self) -> None:
        """签单以后调过价：清单就写明会停在哪里，件数是零，旧清单不作数；价改回来，清单也回来。"""
        connections.set_rates(OPENAI, {"input": "2", "output": "8"})
        store, disp, wire, old = self.mixed()
        shown = disp.go_on_list()
        self.assertEqual((shown["counts"], shown["blocked"]), ({"ordinary": 2, "reissue": 1}, ""))
        connections.set_rates(OPENAI, {"input": "3", "output": "8"})
        now = disp.go_on_list()
        self.assertEqual(now["counts"], {"ordinary": 0, "reissue": 0})
        self.assertIn("输入价从 2 变成 3", now["blocked"])
        with self.assertRaises(cm.StaleConfirmation):
            disp.resume_book(listed=shown["token"])
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 3)
        connections.set_rates(OPENAI, {"input": "2", "output": "8"})
        self.assertEqual(disp.go_on_list()["blocked"], "")

    def test_a_yes_counts_after_a_yes_to_another_model(self) -> None:
        """甲上准许、换乙又准许、再换回甲重新准许：最后这一次算数，只发一件。"""
        store, disp, wire, (a,) = self.lost(1)
        disp.pause_book()

        def change(ref: str) -> None:
            plans.accept_change(store, plans.change_offer(store, plan={"default": ref})["token"], plan={"default": ref})

        self.agree(disp, a)
        for ref in (ANTHROPIC, OPENAI):
            change(ref)
            self.go_on(disp)
            self.assertEqual(len(wire.sent), 1)
            self.agree(disp, a)
        self.assertEqual(self.item(disp, a)["choice"], "approved")
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 2)

    def test_a_yes_does_not_carry_over_to_a_new_price(self) -> None:
        """准许补发以后照新价换过单子：原来的准许作废，要对着新的再准许，光点继续不发它。"""
        connections.set_rates(OPENAI, {"input": "2", "output": "8"})
        store, disp, wire, (a,) = self.lost(1)
        disp.pause_book()
        self.agree(disp, a)
        self.assertEqual(self.item(disp, a)["choice"], "approved")
        connections.set_rates(OPENAI, {"input": "3", "output": "8"})
        self.grant(store, plans.make(None, store))
        self.assertEqual((self.item(disp, a)["choice"], disp.go_on_list()["counts"]["reissue"]), ("stale", 0))
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 1)

    def test_a_yes_does_not_come_back_with_the_old_model(self) -> None:
        """甲型号上准许 → 换成乙、重新问过 → 又换回甲：码碰巧和先前一样，也要重新准许才发，准许了就发一件。"""
        store, disp, wire, (a,) = self.lost(1)
        disp.pause_book()
        code = self.agree(disp, a)["token"]

        def change(ref: str) -> None:
            offer = plans.change_offer(store, plan={"default": ref})
            plans.accept_change(store, offer["token"], plan={"default": ref})

        change(ANTHROPIC)
        self.go_on(disp)  # 码对不上：停下来重新问
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "paused"))
        change(OPENAI)
        again = self.item(disp, a)
        self.assertEqual((again["token"], again["choice"], again["prompt"], "reissue" in again["actions"]), (code, "stale", True, True))
        self.assertEqual(disp.go_on_list()["counts"]["reissue"], 0)
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 1)
        for _ in range(2):
            self.agree(disp, a)
        self.assertEqual((self.item(disp, a)["choice"], disp.go_on_list()["counts"]["reissue"]), ("approved", 1))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM order_events WHERE event_type = 'reissue_agreed'").fetchone()[0], 2)
        self.go_on(disp)
        self.assertEqual((len(wire.sent), units_of(wire.sent[1])), (2, "U0001"))

    def test_the_first_reply_arrives_while_the_second_is_leaving(self) -> None:
        """补发还没出门，原件先到、单子办好了：这时补发那一头报没受理、连不上、没有回音，都不许把单子又改回待派。"""
        for status in ("not_accepted", "connector_unavailable", "no_response"):
            with self.subTest(status):
                store, disp, wire, (a,) = self.lost(1, name=status)
                self.agree(disp, a)
                disp.resume_book()
                claim = disp.claim_next_attempt()

                def cross(request: Any, gate: Any) -> ConnectorResponse:
                    self.assertTrue(disp.deliver_external_response(late(a, "U0001")))
                    return ConnectorResponse(request.attempt_id, status)

                with mock.patch.object(disp.connectors.get("api"), "send_guarded", cross):
                    disp.execute_claimed_attempt(claim)
                seen = store.conn.execute("SELECT accounting_state FROM send_attempts WHERE attempt_id = ?", (claim.attempt_id,)).fetchone()[0]
                self.assertEqual((disp.get_work_order("tl_1")["status"], self.money(store), seen), ("completed", (90, 0, 0), "released"))
                self.now += 11
                self.go_on(disp)
                self.assertEqual((len(wire.sent), self.money(store)), (1, (90, 0, 0)))

    def test_a_voided_order_stays_voided(self) -> None:
        """单子在外的时候作废了，随后对方说没受理、连不上：占额照放，单子不活过来。"""
        for status in ("not_accepted", "connector_unavailable"):
            with self.subTest(status):
                store = self.book(f"作废 {status}")
                disp = self.dispatcher(store, w.ApiWire())
                self.order(disp)
                claim = disp.claim_next_attempt()

                def cross(request: Any, gate: Any) -> ConnectorResponse:
                    disp.void_work_order("tl_1")
                    return ConnectorResponse(request.attempt_id, status)

                with mock.patch.object(disp.connectors.get("api"), "send_guarded", cross):
                    disp.execute_claimed_attempt(claim)
                self.assertEqual((disp.get_work_order("tl_1")["status"], self.money(store)), ("voided", (0, 0, 0)))

    def test_two_windows_and_an_old_code_pay_once(self) -> None:
        store, disp, wire, (a,) = self.lost(1)
        code = self.item(disp, a)["token"]
        others = []
        for _ in range(2):
            mine = BookStore(store.book_dir)
            mine.open()
            self.addCleanup(mine.close)
            others.append(self.dispatcher(mine, wire))
        for window in others:
            window.grant_reissue(a, code)
        disp.resume_book()
        claims: list[Any] = []

        def claim() -> None:
            mine = BookStore(store.book_dir)
            mine.open()
            window = self.dispatcher(mine, wire)
            start.wait()
            if (got := window.claim_next_attempt()) is not None:
                claims.append(got)
                window.execute_claimed_attempt(got)
            window.close()
            mine.close(do_checkpoint=False)

        start = threading.Barrier(2)
        threads = [threading.Thread(target=claim) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual((len(claims), len(wire.sent), len(decisions.listed(store, decisions.REISSUE))), (1, 2, 1))
        with self.assertRaises(cm.StaleConfirmation):
            disp.grant_reissue(a, code)

    def refuse(self, wire: w.ApiWire, how: str) -> Any:
        """补发这一次确证没有办成：没连上，或者对方明说没办。交回复原的办法。"""
        real = wire.open
        if how == "没连上":
            def fail(fact: Any) -> Any:
                raise ConnectionRefusedError
            wire.open = fail
        else:
            wire.script = [(400, b'{"error":{"message":"bad request"}}')]
        return lambda: setattr(wire, "open", real)

    def test_a_reissue_that_never_went_goes_back_to_the_reader(self) -> None:
        for how, sent in (("没连上", 1), ("对方明说没办", 2)):
            with self.subTest(how):
                store, disp, wire, (a,) = self.lost(1, name=how)
                need, code = on_the_wire(wire.sent[0]), self.item(disp, a)["token"]
                self.agree(disp, a)
                mend = self.refuse(wire, how)
                self.go_on(disp)
                mend()
                self.assertEqual((len(wire.sent), self.money(store)), (sent, (0, 0, need)))  # 新占的放掉一次，旧的没动
                self.assertEqual((disp.get_work_order("tl_1")["status"], self.item(disp, a)["granted"]), ("uncertain", False))
                with self.assertRaises(cm.StaleConfirmation):  # 用过的那个码不能再用
                    disp.grant_reissue(a, code)
                self.now += 11
                self.go_on(disp)
                self.assertEqual((len(wire.sent), disp.go_on_list()["counts"]), (sent, {"ordinary": 0, "reissue": 0}))
                self.agree(disp, a)  # 重新点头才再发，也只发一次
                self.go_on(disp)
                self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (sent + 1, (150, 0, need), "completed"))
                self.go_on(disp)
                self.assertEqual(len(wire.sent), sent + 1)

    def test_a_late_reply_after_a_reissue_that_never_went(self) -> None:
        store, disp, wire, (a,) = self.lost(1)
        self.agree(disp, a)
        mend = self.refuse(wire, "没连上")
        self.go_on(disp)
        self.assertTrue(disp.deliver_external_response(late(a, "U0001")))
        self.assertFalse(disp.deliver_external_response(late(a, "U0001")))
        mend()  # 线修好了：要是还会发，就真发得出去
        self.now += 11
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (1, (90, 0, 0), "completed"))

    def test_a_bad_reply_after_a_second_yes_is_an_ordinary_retry(self) -> None:
        """头一次补发没连上、第二次发成了却交了坏件：带毛病再派是普通规矩，不能又被当成没发成的补发退回去。"""
        store, disp, wire, (a,) = self.lost(1)
        self.agree(disp, a)
        mend = self.refuse(wire, "没连上")
        self.go_on(disp)
        mend()
        self.agree(disp, a)
        wire.script = [w.openai("不是 JSON")]
        self.go_on(disp)
        self.assertEqual((len(wire.sent), disp.get_work_order("tl_1")["status"]), (3, "completed"))
        self.assertEqual(self.money(store), (300, 0, on_the_wire(wire.sent[0])))

    def test_books_left_by_the_old_version(self) -> None:
        """v1.0.0 把没连上的补发退成普通待派留在书里：接手以后照样要重新问，不在清单里充普通的。"""
        store, disp, wire, (a,) = self.lost(1)
        self.agree(disp, a)
        mend = self.refuse(wire, "没连上")
        disp._return_unsent_reissues_in_tx = lambda conn, now: None
        disp.resume_book()
        BookRunner(disp).step()
        self.assertEqual(disp.get_work_order("tl_1")["status"], "pending")  # 旧版留下的样子
        del disp._return_unsent_reissues_in_tx
        mend()  # 线修好了：要是还会发，就真发得出去
        self.assertEqual(disp.go_on_list()["counts"], {"ordinary": 0, "reissue": 0})
        self.now += 11
        self.go_on(disp)
        self.assertEqual((len(wire.sent), disp.get_work_order("tl_1")["status"]), (1, "uncertain"))

    def test_cut_off_around_a_reissue(self) -> None:
        class Cut(BaseException):
            pass

        def cut(point: str) -> None:
            raise Cut(point)

        need = self.price_of_one()
        # 断在哪里 → 重开再点继续以后：实收几次、已用、不明
        for point, sent, used, unsure in ((None, 2, 150, need), ("after_reserve_before_send", 1, 0, 2 * need),
                                          ("after_response_persist_before_apply", 2, 150, need), ("during_apply_after_settle_before_commit", 2, 150, need)):
            with self.subTest(point or "准许以后"):
                store, disp, wire, (a,) = self.lost(1, name=str(point))
                self.agree(disp, a)
                if point:
                    disp.fault_injector = FaultInjectionConfig(point, cut)
                    disp.resume_book()
                    with self.assertRaises(Cut):
                        BookRunner(disp).step()
                before = len(wire.sent)
                disp.close()
                store.close()
                store = BookStore.open_book(store.book_dir)
                self.addCleanup(store.close)
                disp = self.dispatcher(store, wire)
                self.assertEqual(len(wire.sent), before)  # 光打开，一件也不发
                self.go_on(disp)
                self.go_on(disp)
                self.assertEqual((len(wire.sent), self.money(store)), (sent, (used, 0, unsure)))
                self.assertEqual(sum(d.used_for is not None for d in decisions.listed(store, decisions.REISSUE)), 1)

    def test_written_then_cut_is_not_sent_again(self) -> None:
        """补发写出去以后进程没了：两份都占着，重开不自己再发，也不能再用那一次准许。"""
        class Gone(BaseException):
            pass

        store, disp, wire, (a,) = self.lost(1)
        need = on_the_wire(wire.sent[0])
        self.agree(disp, a)
        wire.script = [Gone()]
        disp.resume_book()
        with self.assertRaises(Gone):
            BookRunner(disp).step()
        disp.close()
        store.close()
        store = BookStore.open_book(store.book_dir)
        self.addCleanup(store.close)
        disp = self.dispatcher(store, wire)
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (2, (0, 0, 2 * need)))
        self.now += 11
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store), disp.go_on_list()["counts"]), (2, (0, 0, 2 * need), {"ordinary": 0, "reissue": 0}))

    def price_of_one(self) -> int:
        _, _, wire, _ = self.lost(1, name="量一件")
        return on_the_wire(wire.sent[0])


if __name__ == "__main__":
    import unittest

    unittest.main()
