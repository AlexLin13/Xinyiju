"""金额保护真的拦得住发送，连同公共发送口上的几条旁路。

数的是假传输实收了几件；钱另用 tests/money_by_hand 手算一份来对，不调被测的算法。最要紧的三条另在快检里（test_dispatch/test_money_line）。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import unittest
from contextlib import closing
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests import money_by_hand as hand
from tests.helpers import REPO_ROOT
from tests.money_books import HOLD, ONE, PRICE, SONNET, Guarded, ok
from tests.test_dispatch.test_token_gate import ANTHROPIC, GOOD, OPENAI, UNITS
from xinyiju import api_protocols, app_ledger, bookshelf, commission as cm, connections, decisions, front_desk, money_guard as mg
from xinyiju import d_draft as d
from xinyiju import plan as plans
from xinyiju.connector import ConnectorRegistry, ConnectorRequest
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore, schema_version


def killed(folder: str) -> None:
    """子进程：领活、占额，发出以前没了。"""
    store = BookStore.open_book(folder)
    link = w.connector(None, plans.services(store), rates={ANTHROPIC: PRICE})
    link.bind_book(store)
    disp = BookDispatcher(store, ConnectorRegistry({"api": link}), fault_injector=FaultInjectionConfig("after_reserve_before_send"))
    disp.create_work_order(order_id="tl_1", round_no=11, process_name="translate", max_cost_micros=1, units=UNITS)
    disp.execute_claimed_attempt(disp.claim_next_attempt())


class AtTheLine(Guarded):
    def test_four_windows_on_the_last_share_send_once(self) -> None:  # 四件并发
        for name, cap, sends in (("一份", 2 * HOLD - 1, 1), ("三份", 4 * HOLD - 1, 3)):
            with self.subTest(name):
                store, _, setup = self.open(name, cap, orders=4)
                wire = w.ApiWire(answer=lambda body: ok())
                claimed, start, both = [], threading.Barrier(4), threading.Barrier(4)

                def window() -> None:
                    mine = BookStore.open_book(store.book_dir)
                    disp = self.dispatcher(mine, wire)
                    start.wait()
                    got = disp.claim_next_attempt()
                    both.wait()  # 都领过了才发：占着的还没有结
                    if got is not None:
                        claimed.append(got.attempt_id)
                        disp.execute_claimed_attempt(got)
                    disp.close()
                    mine.close(do_checkpoint=False)

                threads = [threading.Thread(target=window) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(20)
                self.assertEqual((len(claimed), len(set(claimed)), len(wire.sent)), (sends,) * 3)
                self.assertEqual(self.tally(store, wire), (ONE * sends, 0))
                self.assertEqual(store.get_book_meta()["run_state"], "running")  # 有在途的就等它结清，不当成钱用完了
                self.assertEqual(bookshelf._stops(store), [])  # 书没有停，历史里也不算停过

    def test_whichever_runs_out_first_stops_it(self) -> None:
        store, wire, disp = self.open("钱少", HOLD - 1)
        self.one(disp)
        self.assertEqual((len(wire.sent), self.why(store)), (0, "money_exhausted"))
        store = self.book("Token 少", default=ANTHROPIC, cap=4_135 + 32_768 - 1)
        self.sign(store, "30")
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        self.assertEqual((len(wire.sent), self.why(store)), (0, "budget_exhausted"))
        stop = app_ledger.account(store)["stop"]
        self.assertEqual((stop["kind"], stop["short_tokens"], stop["short_money"]), ("token", 1, None))


class Lost(Guarded):
    def test_a_crash_after_the_reserve_keeps_the_money(self) -> None:  # 重启
        store, wire, disp = self.open(cap=2 * HOLD - 1, orders=2)
        self.assertIsNotNone(disp.claim_next_attempt())
        disp.close()  # 占额提交以后、发出以前进程没了
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        fresh = self.dispatcher(again, wire)
        self.assertEqual(fresh.mark_dead_in_flight_as_uncertain(), 1)
        found = mg.tally(mg.ledger(again), [], "USD")
        self.assertEqual((found.spent, found.held), (0, HOLD))
        self.assertIsNone(self.one(fresh))
        self.assertEqual((len(wire.sent), self.why(again)), (0, "money_exhausted"))

    def test_killed_for_real_right_after_the_reserve(self) -> None:  # 真强杀
        """另一个进程领了活、占额提交以后当场被杀；重开以后占额还在，一件也没有多发。"""
        store = self.book(default=ANTHROPIC)
        self.sign(store, mg.text(2 * HOLD - 1))
        store.close()
        run = ("import sys, os; sys.path[:0] = sys.argv[1:3]; from tests.test_integration.test_money_guard import killed; killed(sys.argv[3])")
        done = subprocess.run([sys.executable, "-c", run, str(REPO_ROOT), str(REPO_ROOT / "src"), str(store.book_dir)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 99, done.stderr)
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        wire = w.ApiWire(answer=lambda body: ok())
        fresh = self.dispatcher(again, wire)
        self.assertEqual(fresh.mark_dead_in_flight_as_uncertain(), 1)
        self.assertEqual(mg.tally(mg.ledger(again), [], "USD").held, HOLD)
        self.order(fresh, "tl_2")
        self.assertIsNone(self.one(fresh))
        self.assertEqual((len(wire.sent), self.why(again)), (0, "money_exhausted"))

    def test_silence_keeps_it_and_a_late_reply_settles_once(self) -> None:
        store, wire, disp = self.open(cap=2 * HOLD - 1, orders=2, script=(TimeoutError(),))
        first = self.one(disp)
        self.assertEqual(self.tally(store, wire), (0, HOLD))
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store)), (1, "money_exhausted"))
        got = disp.connectors.get("api")._read(self._request(first).attempt_id, w.fact("anthropic"), mock.Mock(input_tokens=4135, output_tokens=32768), 200, ok(), PRICE)
        self.assertTrue(disp.deliver_external_response(got))
        self.assertEqual(self.tally(store, wire), (ONE, 0))
        for _ in range(3):
            self.assertFalse(disp.deliver_external_response(got))
        self.assertEqual(self.tally(store, wire), (ONE, 0))
        disp.resume_book()
        self.assertIsNotNone(self.one(disp))  # 结清放出来的正好够下一件
        self.assertEqual((len(wire.sent), self.tally(store, wire)), (2, (2 * ONE, 0)))

    @staticmethod
    def _request(claimed: Any) -> ConnectorRequest:
        return ConnectorRequest(attempt_id=claimed.attempt_id, round_no=11, order_id=claimed.order_id, connector_name="api", model_name=ANTHROPIC,
                                process_name="translate", attempt_reason="initial", units=UNITS, format_instructions="")

    def test_only_a_plain_no_gives_it_back(self) -> None:
        """没受理的放占额；没带用量的回件按最高暂记，不当成实报放掉。"""
        store, wire, disp = self.open(cap=3 * HOLD, orders=2, script=((401, b'{"type":"error","error":{"type":"authentication_error"}}'),))
        self.one(disp)
        self.assertEqual(hand.book(store, wire), (0, 0))
        self.assertEqual(mg.tally(mg.ledger(store), [], "USD").total, 0)
        store, wire, disp = self.open("没用量", cap=2 * HOLD - 1, orders=2, script=(w.anthropic(GOOD, usage="{}"),))
        self.one(disp)
        self.assertEqual(self.tally(store, wire), (0, HOLD))
        self.assertIsNone(self.one(disp))
        self.assertEqual(len(wire.sent), 1)

    def test_paying_again_holds_a_second_share(self) -> None:
        store, wire, disp = self.open(cap=2 * HOLD - 1, script=(TimeoutError(),))
        self.one(disp)
        self.now += 11
        self.assertIsNone(self.one(disp))  # 问读者，停下
        (item,) = disp.uncertain_items()
        self.assertEqual((item["can_reissue"], "金额" in item["why_not"]), (False, True))
        with self.assertRaises(ValueError):
            disp.grant_reissue(item["attempt"], item["token"])
        self.sign(store, mg.text(2 * HOLD))
        with self.assertRaises(cm.StaleConfirmation):  # 改过保护，先前看的码不认
            disp.grant_reissue(item["attempt"], item["token"])
        self.yes(disp)
        disp.resume_book()
        self.yes(disp)
        second = self.one(disp)
        self.assertNotEqual(second.attempt_id, item["attempt"])
        self.assertEqual((len(wire.sent), self.tally(store, wire)), (2, (ONE, HOLD)))  # 原来那一份照占，新号另结


class WhatCannotBePriced(Guarded):
    def refused(self, store: BookStore, part: str) -> None:
        made = mg.offer(store, {"on": True, "cap": "30"})
        self.assertEqual((made["token"], made["view"]["can"], made["view"]["on"]), (None, False, False))
        self.assertIn(part, "".join(made["why"]))
        with self.assertRaises(ValueError):
            mg.accept(store, "0" * 12, {"on": True, "cap": "30"})
        self.assertIsNone(mg.current(store))

    def test_every_price_must_be_there(self) -> None:
        for n, key in enumerate(PRICE):
            for value in ("", "0"):
                connections.set_rates(ANTHROPIC, {**PRICE, key: value, "source": "合成"})
                self.refused(self.book(f"缺{n}{value}", default=ANTHROPIC, book_id=f"b{n}{value}"), mg.PRICE_WORDS[key])
        connections.set_rates(OPENAI, PRICE)
        self.refused(self.book("别家", default=OPENAI), "不支持金额保护")
        connections.set_rates(SONNET, {**PRICE, "currency": "CNY"})
        connections.set_rates(ANTHROPIC, PRICE)
        self.refused(self.book("两种币", default=ANTHROPIC, processes={"translate": SONNET}), "币种不同")

    def test_unknown_charges_stop_the_next_one(self) -> None:
        odd = {"服务档": {"service_tier": "priority"}, "快档": {"speed": "fast"}, "工具": {"server_tool_use": {"web_search_requests": 1}}, "新项": {"audio_tokens": 3},
               "地点": {"inference_geo": "mars"}, "期限": {"cache_creation_input_tokens": 9, "cache_creation": {"ephemeral_24h_input_tokens": 9}}}
        for name, over in odd.items():
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=9 * HOLD, orders=2, script=(ok(**over),))
                self.one(disp)
                self.assertIsNone(self.one(disp))
                self.assertEqual((len(wire.sent), self.why(store).startswith("money_guard:")), (1, True), self.why(store))
                self.assertGreaterEqual(mg.tally(mg.ledger(store), [], "USD").total, HOLD)  # 照能证明的最高数留着
                made = mg.offer(store, {"on": True, "cap": "100"})
                self.assertIsNone(made["token"])  # 加钱解决不了
                disp.resume_book()
                self.assertIsNone(self.one(disp))
                self.assertEqual(len(wire.sent), 1)

    def test_cache_terms(self) -> None:
        for name, over, want in (
                ("写明的", {"cache_creation_input_tokens": 30, "cache_read_input_tokens": 7, "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 20}},
                 ONE + 10 * 5000 + 20 * 8000 + 7 * 200),
                ("没写期限", {"cache_creation_input_tokens": 30, "cache_creation": ...}, ONE + 30 * 8000),
                ("在美国", {"inference_geo": "us"}, 8_800_000), ("没写地点", {"inference_geo": ...}, 8_800_000)):
            with self.subTest(name):
                store, wire, disp = self.open(name, script=(ok(**over),))
                self.one(disp)
                self.assertEqual(self.tally(store, wire), (want, 0))

    def test_more_than_it_could_cost_stops_for_good(self) -> None:  # 超预留
        store, wire, disp = self.open(cap=9 * HOLD, orders=2, script=(ok(input_tokens=4_136, output_tokens=32_769),))
        self.one(disp)
        real = 4_136 * 4000 + 32_769 * 20_000
        self.assertEqual(self.tally(store, wire), (real, 0))  # 照实记，不截
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "paused"))

    def test_history_without_a_price(self) -> None:
        connections.set_rates(ANTHROPIC, None)
        store = self.book(default=ANTHROPIC)
        wire = w.ApiWire(ok(), TimeoutError(), answer=lambda body: ok())
        disp = self.dispatcher(store, wire)
        for n in range(3):
            self.order(disp, f"tl_{n + 1}")
        self.one(disp)
        self.one(disp)
        before = [tuple(r) for r in store.conn.execute("SELECT * FROM send_attempts")]
        self.refused(store, "还没有填齐")
        connections.set_rates(ANTHROPIC, PRICE)
        # 分不出输入输出的那一件，按占着的 Token 全照最贵的一档
        lost = hand.up(sum(hand.bounds(wire.sent[1])), "20", "1.1")
        made = mg.offer(store, {"on": True, "cap": mg.text(ONE + lost + HOLD)})
        self.assertEqual((made["view"]["spent"], made["view"]["held"], made["view"]["backfill"]["items"]), ("0.008", mg.text(lost), 2))
        self.assertIn("按现在所填的费率补算", made["view"]["words"])
        self.assertTrue(mg.accept(store, made["token"], {"on": True, "cap": mg.text(ONE + lost + HOLD)}))
        self.assertEqual([tuple(r) for r in store.conn.execute("SELECT * FROM send_attempts")], before)  # 原记录一个字不改
        self.assertIsNotNone(self.one(disp))  # 恰好够
        self.assertEqual(len(wire.sent), 3)
        # 既往件锁住当时签的那份价：以后换了价重签，它们不跟着变
        dear = {k: str(float(v) * 10) for k, v in PRICE.items()}
        connections.set_rates(ANTHROPIC, dear)
        self.assertEqual(mg.offer(store, {"on": True, "cap": "99"})["view"]["spent"], "0.016")
        self.assertIsNone(mg.offer(store)["token"])  # 不写明金额，没有码可点

        other = self.book("用过别家", default=OPENAI)
        gone = self.dispatcher(other, w.ApiWire(w.openai(GOOD)))
        self.order(gone)
        self.one(gone)
        self.grant(other, plans.make({"default": ANTHROPIC, "processes": {}}))
        self.refused(other, "既往的件算不出可靠的钱数")


class Changing(Guarded):
    def test_raise_lower_and_release(self) -> None:  # 旧码不认；结构号
        store, wire, disp = self.open(cap=HOLD - 1, orders=3)
        self.assertIsNone(self.one(disp))
        db = store.db_path
        self.assertEqual(schema_version(db), 7)
        seen = {cap: mg.offer(store, {"on": cap != "", "cap": cap}) for cap in ("2", "3", "")}
        self.assertEqual(len({x["token"] for x in seen.values()}), 3)
        self.assertTrue(mg.accept(store, seen["2"]["token"], {"on": True, "cap": "2"}))
        self.assertFalse(mg.accept(store, seen["2"]["token"], {"on": True, "cap": "2"}))  # 双击
        for cap in ("3", ""):  # 改过以后，先前看的都不认
            with self.assertRaises(cm.StaleConfirmation):
                mg.accept(store, seen[cap]["token"], {"on": cap != "", "cap": cap})
        with self.assertRaises(cm.StaleConfirmation):  # 码是 2 的，不能拿来签 9
            mg.accept(store, mg.offer(store, {"on": True, "cap": "3"})["token"], {"on": True, "cap": "9"})
        disp.resume_book()
        self.assertIsNotNone(self.one(disp))
        stale = mg.offer(store, {"on": True, "cap": "3"})["token"]
        self.assertIsNotNone(self.one(disp))  # 又花了一件，账变了
        with self.assertRaises(cm.StaleConfirmation):
            mg.accept(store, stale, {"on": True, "cap": "3"})
        self.assertIn("不能低于", "".join(mg.offer(store, {"on": True, "cap": "0.015"})["why"]))  # 已经花了 0.016
        self.sign(store, "0.016")
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store)), (2, "money_exhausted"))
        self.sign(store, None)
        self.assertEqual((schema_version(db), mg.current(store), app_ledger.account(store)["guard"]), (6, None, {"on": False, "cap": None, "currency": "USD"}))
        disp.resume_book()
        self.assertIsNotNone(self.one(disp))
        self.assertEqual(len(wire.sent), 3)
        self.assertEqual([v.content["on"] for v in store.list_artifact_versions("book", artifact_kind="money_guard")], [True, True, True, False])

    def test_the_history_tells_every_stop_and_every_signature(self) -> None:
        store, wire, disp = self.open(cap=HOLD - 1, orders=1)
        self.one(disp)
        for cap in ("3", "1", None, "2"):
            self.sign(store, cap)
        connections.set_rates(ANTHROPIC, {**PRICE, "output": "21"})
        self.sign(store, "2")
        self.assertEqual([(g["did"], g["cap"]) for g in bookshelf._guards(store)], [
            ("开", mg.text(HOLD - 1)), ("改高", "3"), ("改低", "1"), ("解除", None), ("开", "2"), ("金额不变，照现在的价重签", "2")])
        disp.resume_book()
        self.keys.clear()  # 没有钥匙：发不出去的那一种停
        self.one(disp)
        disp.resume_book()
        self.assertEqual([s["why"][:8] for s in bookshelf._stops(store)], ["金额保护的剩余金", "翻译这一步没有发"])

    def test_a_failed_signature_leaves_the_number_alone(self) -> None:
        store = self.book(default=ANTHROPIC)
        made = mg.offer(store, {"on": True, "cap": "30"})
        with mock.patch.object(decisions, "use", side_effect=RuntimeError("写完保护、换过结构号以后断了")), self.assertRaises(RuntimeError):
            mg.accept(store, made["token"], {"on": True, "cap": "30"})
        store.checkpoint()
        self.assertEqual((schema_version(store.db_path), mg.signed(store)), (6, (None, None)))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 0)

    def test_a_new_price_must_be_signed_again(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, orders=3)
        self.one(disp)
        connections.set_rates(ANTHROPIC, {**PRICE, "input": "4.00", "source": "换了个写法"})
        self.assertIsNotNone(self.one(disp))  # 写法变了，数没有变
        dear = {k: str(float(v) * 2) for k, v in PRICE.items()}
        connections.set_rates(ANTHROPIC, dear)
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store).startswith("money_guard:"), "请重新确认" in self.why(store)), (2, True, True))
        self.assertEqual(app_ledger.account(store)["stop"]["kind"], "money")
        self.sign(store, "30")
        disp.resume_book()
        self.assertIsNotNone(self.one(disp))
        found = mg.tally(mg.ledger(store), [], "USD")
        self.assertEqual(found.spent, 2 * ONE + 2 * ONE)  # 先前两件照旧价，新的一件贵一倍
        self.assertEqual(app_ledger.account(store)["money"]["currencies"]["USD"]["recorded"], "0.032")


class SignedOnPurpose(Guarded):
    """价、型号变了要重签：没有明确带着金额来签的，哪张单子都不许点；签不成的原因单子上要有。"""

    def test_changing_the_service_never_signs_for_the_reader(self) -> None:
        connections.set_rates(SONNET, {**PRICE, "input": "2", "output": "10"})
        store, wire, disp = self.open(cap=9 * HOLD, orders=2)
        self.one(disp)
        for name, ref, dear in (("换型号", SONNET, 1), ("只涨价", ANTHROPIC, 2)):
            with self.subTest(name), mock.patch.object(front_desk, "step", lambda s: "翻译"):
                connections.set_rates(ANTHROPIC, {k: str(float(v) * dear) for k, v in PRICE.items()})
                before, asked = mg.signed(store), {"plan": {"default": ref, "processes": {}, "second": ""}}
                sheet = plans.change_offer(store, **asked)
                self.assertEqual((sheet["can_sign"], sheet["money"]["resign"], sheet["why_not"] == sheet["money"]["why_not"]), (False, True, True))
                self.assertIn("逐档核对", "".join(sheet["why_not"]))
                self.assertEqual([p["model"] for p in sheet["money"]["prices"]], [ref])  # 要核的五档价摆得出来
                with self.assertRaisesRegex(ValueError, "重新确认金额"):
                    plans.accept_change(store, sheet["token"], **asked)
                disp.resume_book()
                self.assertEqual((mg.signed(store), plans.current(store)["default"]), (before, ANTHROPIC))
                said = {**asked, "money": {"on": True, "cap": mg.text(9 * HOLD)}}
                sheet = plans.change_offer(store, **said)
                self.assertTrue(sheet["can_sign"], sheet["why_not"])
                if ref == ANTHROPIC:
                    plans.accept_change(store, sheet["token"], **said)
                    self.assertEqual(mg.current(store)["rates"][ANTHROPIC]["input"], "8.0")
        self.assertIsNotNone(self.one(disp))

    def test_why_it_cannot_be_signed_is_on_the_sheet(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, script=(ok(),))
        self.one(disp)
        fresh = self.book("没开过", default=ANTHROPIC)
        for name, book, cap, words in (("没写金额", fresh, "", "请填写金额保护的累计金额"), ("清空了", store, "", "请填写金额保护的累计金额"), ("低于已花", store, "0.001", "不能低于已用和预留的 0.008 USD")):
            with self.subTest(name):
                made = mg.propose(book, plans.current(book), {"on": True, "cap": cap})
                self.assertIn(words, "".join(made["view"]["why_not"]))
                self.assertEqual((made["record"], made["view"]["why_not"]), (None, made["why"]))
        self.assertEqual(mg.propose(store, plans.current(store))["why"], [])  # 没动过保护、什么都没变的，照旧能点


class NoWayAround(Guarded):
    def test_split_and_retry_each_hold_their_own(self) -> None:
        store, wire, disp = self.open(cap=HOLD + 3 * ONE, script=(w.anthropic(GOOD[:40], usage=hand.usage(), stop="max_tokens"),))
        while self.one(disp) is not None:
            pass
        self.assertGreaterEqual(len(wire.sent), 3)  # 截断的那一次，拆成两份各一次
        self.assertEqual(self.tally(store, wire)[1], 0)
        shares = [json.loads(r[0])["money"]["hold_nano"] for r in store.conn.execute("SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved' ORDER BY event_id")]
        self.assertEqual(shares, [hand.held(s) for s in wire.sent])  # 每一次照自己真发的那一份占
        store, wire, disp = self.open("不够拆", cap=HOLD, script=(w.anthropic(GOOD[:40], usage=hand.usage(), stop="max_tokens"),))
        while self.one(disp) is not None:
            pass
        self.assertEqual((len(wire.sent), self.why(store)), (1, "money_exhausted"))

    def test_other_grants_do_not_lift_it(self) -> None:
        """加 Token 上限、换一份委托、改书查错、补办、继续时加上限：授权怎么变，钱这一道照拦。"""
        store, wire, disp = self.open(cap=1_000_000)
        self.grant(store, plans.current(store), 9 * 10**9)
        with d.writing(store) as writer:
            cm.grant(writer, {"stage": cm.EDITING, "token": "abc", "pages": ["p1"], "model": ANTHROPIC, "cap_micros": 9 * 10**9,
                              "basis": {"号": "C0001", "工序": ["fill_translate"], "办哪几件": ["U0001"]}, "choices": {}})
        self.assertIsNone(self.one(disp))
        disp.resume_book(increase_budget_to_micros=9 * 10**10)
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store)), (0, "money_exhausted"))
        disp.void_work_order("tl_1")
        disp.resume_book()
        self.order(disp, "fl_1", "fill_translate", 91, [WorkUnit("U0001", {"source_text": "a" * 40, "role": "正文", "note_no": None, "belongs_to": []})],
                   step_materials={"step1": {"prev_context": [], "next_context": []}})
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store)), (0, "money_exhausted"))

    def test_the_wire_refuses_what_was_never_reserved(self) -> None:
        """绕开领活、直接叫连接发的，和请求里多了没算过价的项的，一个字都不上线。"""
        store, wire, disp = self.open(cap=9 * HOLD, orders=1)
        link = disp.connectors.get("api")
        request = Lost._request(mock.Mock(attempt_id="att_x", order_id="tl_1"))
        self.assertEqual(link.send(request).status, "connector_unavailable")
        self.assertEqual(wire.opened, 0)
        real = api_protocols.encode
        for extra in ({"tools": []}, {"speed": "fast"}, {"service_tier": "auto"}, {"inference_geo": "us"}, {"cache_control": {"type": "ephemeral"}},
                      {"system": [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}]}):
            self.assertTrue(api_protocols.unpriced(json.dumps({"model": "m", "max_tokens": 1, "system": "s", "messages": [], **extra}).encode()))
            with self.subTest(extra), mock.patch.object(api_protocols, "encode", lambda *a: json.dumps({**json.loads(real(*a)), **extra}).encode()):
                disp.resume_book()
                self.one(disp)
                self.assertEqual((wire.opened, mg.tally(mg.ledger(store), [], "USD").total), (0, 0))
        disp.resume_book()
        self.assertIsNotNone(self.one(disp))
        self.assertEqual(len(wire.sent), 1)

    def test_an_unguarded_book_is_untouched(self) -> None:
        store = self.book(default=OPENAI)
        wire = w.ApiWire(w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        with mock.patch.object(mg, "worst", side_effect=AssertionError("没开保护，过闸不该算钱")):
            claimed = disp.claim_next_attempt()
        disp.execute_claimed_attempt(claimed)
        detail = json.loads(store.conn.execute("SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved'").fetchone()[0])
        self.assertEqual((len(wire.sent), "money" in detail, mg.mark(store)), (1, False, {}))
        store.checkpoint()
        with closing(sqlite3.connect(store.db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 6)


if __name__ == "__main__":
    unittest.main()
