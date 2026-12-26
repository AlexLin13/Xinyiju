"""停过以后：没发出去的还能发、旧码开不了停着的书、书改过的不再补发、换服务的单子写明会先发哪几件。

实收几件一律数对面：离线服务、假模型的收件记录、假传输各自记的，不拿书库自己的账当答案。预期手写。
试译和补办那几条走真命令，合起来约四十秒。
"""

from __future__ import annotations

import dataclasses
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.n_books import NoteBook
from tests.r_books import ReviseBook
from tests.test_dispatch import test_pay_again as pay  # 只借它的办法，不引入用例类
from tests.test_dispatch.test_go_on_list import units_of
from tests.test_dispatch.test_token_gate import ANTHROPIC, OPENAI, Ledger
from tests.test_integration.test_two_signatures import TwoSignatures
from xinyiju import api_connector, app_annex, book_app, connections, e_check, e_state, r_review, tryout
from xinyiju import commission as cm
from xinyiju import plan as plans
from xinyiju.connector import ConnectorRegistry, ConnectorResponse
from xinyiju.dispatch import BookDispatcher


def stop_elsewhere(folder: Path) -> None:
    """另一个窗口点了停止：照停止命令那样另开一份书库记下，不等书锁。"""
    store = book_app._open(folder, holding_lock=False)
    try:
        disp = BookDispatcher(store, ConnectorRegistry())
        try:
            disp.stop_book()
        finally:
            disp.close()
    finally:
        store.close(do_checkpoint=False)


def state_of(folder: Path) -> str:
    with book_app.reading(folder) as store:
        return store.get_book_meta()["run_state"]


# --- 试译 ---


class WhatCountsAsSent(unittest.TestCase):
    def test_only_what_was_called_off_before_the_header(self) -> None:
        """只有派工自己记下的发前取消不算发过；写过请求头的、不明的、结了的、没连上的、对方不收的都算。"""
        for outcome, account, detail, sent in (
                ("not_accepted", "released", "aborted_before_send:stopped", False),
                ("not_accepted", "released", "aborted_before_send:paused", False),
                ("not_accepted", "released", "aborted_before_send:resumed", False),
                ("in_flight", "reserved", None, True),
                ("uncertain", "uncertain_charged", "无回音", True),
                ("uncertain", "uncertain_charged", "aborted_before_send:stopped", True),
                ("processed", "settled", None, True),
                ("received_unprocessed", "reserved", None, True),
                ("late_archived", "settled", None, True),
                ("not_accepted", "released", "没有连上 对方，这一件没有发出去", True),
                ("not_accepted", "released", None, True),
                ("connector_unavailable", "released", "对方 不认这把钥匙（状态 401）", True)):
            with self.subTest(outcome=outcome, detail=detail):
                conn = sqlite3.connect(":memory:")
                self.addCleanup(conn.close)
                conn.execute("CREATE TABLE send_attempts (order_id, outcome, accounting_state, error_detail)")
                conn.execute("INSERT INTO send_attempts VALUES ('tt1_book', ?, ?, ?)", (outcome, account, detail))
                self.assertEqual(cm._sent(SimpleNamespace(conn=conn), "tt1_book"), sent)


class ATrialCalledOff(TwoSignatures):
    def held(self) -> tuple[int, int]:
        got = self.facts(lambda s: s.recompute_summary())
        return got["reserved_micros"], got["uncertain_charged_micros"]

    def stop_before_sending(self) -> dict:
        """点头试译，占了额、还没有发就在另一个窗口点停止。交回那张单子。"""
        offer = self.look("trial")["offer"]
        self.assertTrue(offer["can"], offer["why_not"])
        self.hook = lambda at: stop_elsewhere(self.shelf / "书") if at == "after_reserve_before_send" else None
        self.do("try_translate", token=offer["token"])
        self.hook = None
        self.assertEqual((self.code, self.sent("translate"), self.held()), (3, 0, (0, 0)), self.said)
        return offer

    def test_stopped_twice_before_it_left_it_still_goes_exactly_once(self) -> None:
        self.opened()
        offer = self.stop_before_sending()
        real = api_connector.ApiTransport.open

        def stopped_while_connecting(this: Any, fact: dict[str, Any]) -> Any:
            stop_elsewhere(self.shelf / "书")
            return real(this, fact)

        with mock.patch.object(api_connector.ApiTransport, "open", stopped_while_connecting):  # 接着办，这回停在建连接的时候
            self.go_on(3)
        self.assertEqual((self.sent("translate"), self.held()), (0, (0, 0)))
        self.go_on(7)
        self.assertEqual((self.sent("translate"), self.facts(lambda s: tryout.result(s)["state"])), (1, "办妥"))
        self.assertEqual(self.facts(lambda s: tryout.result(s)["actual"]["how"]), "实报")  # 看的是真发的那一次，不是取消的那两次
        self.do("try_translate", token=offer["token"])
        self.go_on(7)
        self.assertEqual(self.sent("translate"), 1)  # 发过一次就到头

    def test_a_name_changed_meanwhile_drops_it_and_opens_a_new_nod(self) -> None:
        self.opened()
        self.stop_before_sending()
        self.start("书", "改名", [str(self.shelf / "书"), "--名", "Mussulman=穆斯林"])
        self.go_on(7)
        self.assertEqual((self.sent("translate"), self.facts(lambda s: tryout.result(s)["state"])), (0, "作罢，没有发"))
        offer = self.look("trial")["offer"]
        self.assertTrue(offer["can"], offer["why_not"])
        self.do("try_translate", token=offer["token"])
        self.assertEqual((self.code, self.sent("translate"), self.facts(lambda s: tryout.result(s)["state"])), (7, 1, "办妥"), self.said)

    def test_a_new_price_before_the_trial_leaves_a_way_out(self) -> None:
        """开书以后调过价：试译的单子写明不能点，开工单照新价摆得出来，书没有卡住。"""
        connections.set_rates(self.ref["甲家"], {"input": "4", "output": "20"})
        self.opened()
        connections.set_rates(self.ref["甲家"], {"input": "5", "output": "20"})
        offer = self.look("trial")["offer"]
        self.assertFalse(offer["can"])
        self.assertIn("输入价从 4 变成 5", "".join(offer["why_not"]))
        self.assertEqual(self.sent("translate"), 0)
        self.assertTrue(self.look("deal", cap="9M")["stops"]["定名"]["token"])

    def test_a_new_price_after_the_nod_drops_it_and_leaves_a_way_out(self) -> None:
        """点过头、发出以前停下，再调价：那一次作罢，不再停在同一处。"""
        connections.set_rates(self.ref["甲家"], {"input": "4", "output": "20"})
        self.opened()
        self.stop_before_sending()
        connections.set_rates(self.ref["甲家"], {"input": "5", "output": "20"})
        self.go_on(7)
        self.assertEqual((self.sent("translate"), self.facts(lambda s: tryout.result(s)["state"])), (0, "作罢，没有发"))
        self.assertTrue(self.look("deal", cap="9M")["stops"]["定名"]["token"])


# --- 补办 ---


class AnOldCodeOpensNothing(NoteBook):
    """导读头一回没写成，看过补办的单子、拿着码；往后的命令都照读者那样敲。"""

    def setUp(self) -> None:
        super().setUp()
        for where in (e_state, e_check):
            self.patch(where, "check_draft", lambda store, config, pages=None: None)
        self.open_noted(notes=False)
        self.bad = True
        self.answer("guide", lambda request, made: "写不出来。" if self.bad else made())
        self.assertTrue(self.annotate())
        self.folder, self.ledger = Path(self.store.book_dir), self.tmp / "quote.账"
        self.token = app_annex.offer(self.store, "导读")["token"]
        self.assertIsNotNone(self.token)
        self.disp.close()
        self.fake.close()
        self.store.close()
        self.bad, self.had = False, self.asked()

    def asked(self) -> int:
        """假模型实收了几件写导读的。"""
        return sum(r["process_name"] == "guide" for r in f.received(self.ledger, "fake_front"))

    def redo(self, hook: Any = None) -> int:
        code, self.said = f.command("确认补办", self.folder, "--附项", "导读", "--码", self.token, "--收件记录", self.ledger,
                                    seams=book_app.Seams(fault_hook=hook) if hook else None)
        return code

    def nothing_went(self) -> None:
        self.assertEqual((self.asked(), state_of(self.folder)), (self.had, "stopped"), self.said)

    def goes_on(self) -> None:
        """停了还有路：点继续照样把准许过的那一件办掉。"""
        _, said = f.command("继续", self.folder, "--收件记录", self.ledger)
        self.assertGreater(self.asked(), self.had, said)

    def test_the_same_code_again_does_not_undo_a_stop(self) -> None:
        code = self.redo(lambda at: stop_elsewhere(self.folder) if at == "after_reserve_before_send" else None)
        self.assertEqual(code, 3, self.said)
        self.nothing_went()
        self.assertEqual(self.redo(), 3, self.said)  # 旧标签页、命令行历史里的同一张码
        self.nothing_went()
        self.goes_on()

    def test_a_stop_right_after_the_nod_is_heard(self) -> None:
        real = app_annex.accept

        def nod_then_stop(store: Any, annex: Any, token: Any) -> bool:
            fresh = real(store, annex, token)
            stop_elsewhere(self.folder)
            return fresh

        with mock.patch.object(app_annex, "accept", nod_then_stop):
            self.assertEqual(self.redo(), 3, self.said)
        self.nothing_went()
        self.goes_on()

    def test_a_stop_while_the_line_is_being_set_up_is_heard(self) -> None:
        """核过停次数以后、解开停办以前的那一小会儿也算：解开的那个事务里再核一遍。"""
        real = book_app._App.connect

        def connect_then_stop(this: Any, *args: Any, **more: Any) -> Any:
            made = real(this, *args, **more)
            stop_elsewhere(self.folder)
            return made

        with mock.patch.object(book_app._App, "connect", connect_then_stop):
            self.assertEqual(self.redo(), 5, self.said)
        self.nothing_went()
        self.goes_on()

    def test_the_first_nod_and_a_power_cut_still_work(self) -> None:
        def cut(at: str) -> None:
            if at == "n_guide":
                raise KeyboardInterrupt

        self.assertEqual(self.redo(cut), 3, self.said)
        self.assertEqual((self.asked(), state_of(self.folder)), (self.had, "running"))
        self.redo()  # 断电以后照原来那一句再敲：不重复准许，接着办
        self.assertIn("没有重复办", self.said)
        self.assertGreater(self.asked(), self.had, self.said)


# --- 查错、牵连 ---


class NoLongerThatBook(ReviseBook):
    WRECK = "On the night of the fourth of March"

    def lost_and_agreed(self) -> str:
        """查错发出去没有回音，等到了头；读者停着书，准许再付一次。假连接在这里照真连接的规矩：查不到，不许自己重发。"""
        self.opened()
        asks = mock.patch.object(type(self.fake), "reissue_question", lambda this, reserved, why: "这一件要你定")
        asks.start()
        self.addCleanup(asks.stop)
        ask = self.question(self.WRECK, "“沙洲”是哪里的沙洲？")
        real, self.kept = self.fake._pop_next_step, []

        def silent(order_id: str) -> Any:
            self.kept.append(real(order_id))
            return dataclasses.replace(self.kept[0], status="no_response", query_state="unknown")

        with mock.patch.object(self.fake, "_pop_next_step", silent):
            case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
            self.assertFalse(r_review.send(self.store, self.disp, case))
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE send_attempts SET sent_at = sent_at - 60 WHERE order_id = 'fx_C0001'")
        self.disp.stop_book()
        (item,) = self.disp.uncertain_items()
        self.assertTrue(item["can_reissue"], item["why_not"])
        self.disp.grant_reissue(item["attempt"], item["token"])
        return case

    def rows(self) -> list[tuple]:
        return [tuple(r) for r in self.store.conn.execute(
            "SELECT accounting_state, reserved_max_cost_micros, actual_cost_micros FROM send_attempts WHERE order_id = 'fx_C0001' ORDER BY rowid")]

    def test_agreed_then_edited_is_not_paid_for_again(self) -> None:
        case = self.lost_and_agreed()
        committed = self.store.recompute_summary()["committed_micros"]
        self.change(self.sid(self.WRECK), "读者自己改好了。")
        self.disp.resume_book()
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual((self.sent_since(), self.disp.get_work_order("fx_C0001")["status"]), (["fx_C0001"], "voided"))
        self.assertEqual((self.rows(), self.store.recompute_summary()["committed_micros"]), ([("uncertain_charged", 100_000, None)], committed))  # 占额不放也不结
        row = r_review.cases(self.store)[-1]
        self.assertEqual((row["state"], row["spent_micros"], row["again"]), ("没办成", 100_000, True))
        self.assertIn("书在点头以后又改过", row["why"])
        self.assertEqual(self.disp.uncertain_items(), [])
        # 回件晚到：照实结一次，不落笔
        self.disp.deliver_external_response(ConnectorResponse(self.disp.list_attempts("fx_C0001")[0]["attempt_id"], "ok",
                                                              raw_text=self.kept[0].raw_text, actual_cost_micros=10_000))
        self.assertEqual((self.rows(), self.advice()), ([("settled", 100_000, 10_000)], []))
        self.assertEqual(r_review.offer(self.store, self.question(self.WRECK, "“沙洲”是哪里的沙洲？"))["case"], "C0002")

    def test_edited_while_the_book_is_going_is_not_picked_up_either(self) -> None:
        """准许以后书在办着时又改过：正在跑的那个窗口也不领它，清单里没有它，也不能再准许。"""
        self.lost_and_agreed()
        self.disp.resume_book()
        self.change(self.sid(self.WRECK), "读者自己改好了。")
        self.assertIsNone(self.disp.claim_next_attempt())
        (item,) = self.disp.uncertain_items()
        self.assertEqual((item["can_reissue"], item["granted"], "reissue" in item["actions"], self.sent_since()), (False, False, False, ["fx_C0001"]))
        self.assertIn("书又改过了", item["why_not"])
        self.assertEqual(self.disp.go_on_list()["counts"]["reissue"], 0)
        with self.assertRaises(ValueError):
            self.disp.grant_reissue(item["attempt"], item["token"])

    def test_an_outdated_one_not_yet_sent_is_not_listed(self) -> None:
        """点过头、还没发就停下的查错，书又改过：一开工就作废，清单里不能还写着要发。"""
        self.opened()
        ask = self.question(self.WRECK, "“沙洲”是哪里的沙洲？")
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.disp.stop_book()
        self.assertFalse(r_review.send(self.store, self.disp, case))
        self.assertEqual(self.disp.go_on_list()["counts"]["ordinary"], 1)
        self.change(self.sid(self.WRECK), "读者自己改好了。")
        got = self.disp.go_on_list()
        self.assertEqual((got["counts"]["ordinary"], got["later"]), (0, 0))

    def test_agreed_and_not_edited_goes_once(self) -> None:
        case = self.lost_and_agreed()
        self.disp.resume_book()
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual((self.sent_since(), r_review.cases(self.store)[-1]["state"]), (["fx_C0001", "fx_C0001"], "交回了"))

    def test_not_agreed_is_left_for_the_reader(self) -> None:
        """书改过、可是没有准许过补发的，不替读者作废。"""
        with mock.patch.object(BookDispatcher, "grant_reissue", lambda this, attempt, token: None):
            self.lost_and_agreed()
        self.change(self.sid(self.WRECK), "读者自己改好了。")
        r_review.drop_outdated(self.store, self.disp)
        self.assertEqual(self.disp.get_work_order("fx_C0001")["status"], "uncertain")


# --- 换服务 ---


class SaidOnTheSheet(Ledger):
    lost, go_on, item, agree = pay.PayAgain.lost, pay.PayAgain.go_on, pay.PayAgain.item, pay.PayAgain.agree

    def test_changing_the_service_names_what_goes_first(self) -> None:
        """只换校对那一道：翻译的准许仍算数，确认以后会先发，单子上逐件写明，也算进码里。"""
        store, disp, wire, (a, b) = self.lost(1, 2)
        disp.stop_book()
        asked = {"plan": {"default": OPENAI, "processes": {"copyedit": ANTHROPIC}}}
        words = lambda offer: "".join(offer["estimate"]["words"])  # noqa: E731
        plain = plans.change_offer(store, **asked)
        self.assertNotIn("补发", words(plain))
        self.assertNotIn("准许过的补发", plain["basis"])
        self.agree(disp, a)
        one = plans.change_offer(store, **asked)
        self.assertIn("先前准许过的补发 1 件会先发", words(one))
        self.assertEqual((plain["agreed"], one["agreed"], a in words(one)), ([], [a], False))  # 页面照这一项逐件列；本地编号不写进话里
        other = plans.change_offer(store, plan={"default": ANTHROPIC})  # 翻译也换了：那次准许随着作废，不会自己发
        self.assertNotIn("补发", words(other))
        self.assertEqual(other["agreed"], [])
        self.agree(disp, b)
        two = plans.change_offer(store, **asked)
        self.assertIn("先前准许过的补发 2 件会先发", words(two))
        self.assertEqual(len({plain["token"], one["token"], two["token"]}), 3)
        with self.assertRaises(cm.StaleConfirmation):
            plans.accept_change(store, one["token"], **asked)
        self.assertEqual(len(wire.sent), 2)
        plans.accept_change(store, two["token"], **asked)
        self.go_on(disp)
        self.assertEqual(sorted(units_of(s) for s in wire.sent[2:]), ["U0001", "U0002"])  # 写了哪几件，发的就是哪几件


if __name__ == "__main__":
    unittest.main()
