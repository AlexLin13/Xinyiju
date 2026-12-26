"""签过单子以后资料变了：新件挡住、在途照旧、历史不动、旧确认不能用在变过的请求上。全用假钥匙和假传输。

占额照实收字节手算（test_token_gate.on_the_wire）；回件是手写的，用量就是 70＋10＋20 进、50 出。
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from tests import api_wires as w
from tests.test_dispatch.test_token_gate import GOOD, Ledger, on_the_wire
from xinyiju import commission as cm
from xinyiju import connections, d_draft as d
from xinyiju import plan as plans
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.storage import BookStore

BASE, NAME = "https://jia.example.invalid/v1", "zq-unheard-of-31"
FACTS = {"name": NAME, "sees_images": True, "context_tokens": 200_000, "max_output_tokens": 64_000, "image_tokens": 3000}
RATES = {"input": "2", "cache_write": "3", "cache_write_1h": "4", "cache_read": "1", "output": "5"}


class Changed(Ledger):
    def setUp(self) -> None:
        super().setUp()
        self.cid = connections.save("合成甲", "anthropic", BASE, [FACTS])
        self.ref = f"{self.cid}/{NAME}"
        connections.set_rates(self.ref, RATES)
        self.keys[self.cid, BASE] = w.FAKE_KEY

    def dispatcher(self, store: BookStore, wire: Any, **more: Any) -> BookDispatcher:
        link = ApiConnector(key=lambda f: Secret(k) if (k := self.keys.get((f["connection"], f["base"]))) else None,
                            services=plans.services, rates=connections.rates, transport=wire)
        link.bind_book(store)
        made = BookDispatcher(store, ConnectorRegistry({"api": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0, max_in_flight_orders=8), **more)
        self.addCleanup(made.close)
        return made

    def reply(self) -> bytes:
        return w.anthropic(GOOD, model=NAME)

    def edit(self, **over: Any) -> None:
        connections.save("合成甲", "anthropic", BASE, [{**FACTS, **over}], id=self.cid)

    def usages(self, store: BookStore) -> list[dict[str, Any]]:
        return [json.loads(r[0])["usage"] for r in store.conn.execute("SELECT raw_response_json FROM send_attempts WHERE raw_response_json IS NOT NULL ORDER BY rowid")]


class NothingNewGoesOut(Changed):
    def test_tighter_facts_and_new_prices_stop_the_next_piece(self) -> None:
        for name, change, word in (
                ("普通价", lambda: connections.set_rates(self.ref, {**RATES, "input": "4"}), "输入"),
                ("币种", lambda: connections.set_rates(self.ref, {**RATES, "currency": "CNY"}), "CNY"),
                ("容量", lambda: self.edit(context_tokens=100_000), "100000"), ("不看图了", lambda: self.edit(sees_images=False, image_tokens=None), "看图"),
                ("一张图更贵", lambda: self.edit(image_tokens=4000), "4000")):
            with self.subTest(name):
                self.edit()
                connections.set_rates(self.ref, RATES)
                store = self.book(name, default=self.ref)
                wire = w.ApiWire(self.reply(), answer=lambda body: self.reply())
                disp = self.dispatcher(store, wire)
                self.order(disp, "tl_1")
                self.order(disp, "tl_2")
                self.one(disp)
                self.assertEqual((len(wire.sent), self.money(store)), (1, (150, 0, 0)))
                change()
                self.assertIsNone(self.one(disp))
                self.assertEqual((len(wire.sent), wire.opened, self.money(store)), (1, 1, (150, 0, 0)))
                self.assertIn(word, store.get_book_meta()["stop_reason"])
                self.assertEqual(self.usages(store)[0]["费率"]["input"], "2")
                # 重开也一样；照原来那份确认继续，还是不发
                store.close()
                again = BookStore.open_book(self.root / name)
                self.addCleanup(again.close)
                disp = self.dispatcher(again, wire)
                disp.resume_book()
                self.assertIsNone(self.one(disp))
                self.assertEqual(len(wire.sent), 1)
                # 换一次单子：新说明进书，才发
                if name == "不看图了":
                    with self.assertRaisesRegex(ValueError, "不能看图"):
                        plans.make(None, again)
                    continue
                self.grant(again, plans.make(None, again))
                disp.resume_book()
                self.one(disp)
                self.assertEqual((len(wire.sent), self.money(again)), (2, (300, 0, 0)))
                self.assertEqual([u["费率"]["input"] for u in self.usages(again)], ["2", "4" if name == "普通价" else "2"])

    def test_looser_facts_a_new_label_and_a_first_price_do_not(self) -> None:
        connections.set_rates(self.ref, None)
        store = self.book(default=self.ref)
        wire = w.ApiWire(answer=lambda body: self.reply())
        disp = self.dispatcher(store, wire)
        for n, change in enumerate((lambda: self.edit(context_tokens=900_000), lambda: connections.save("改叫法", "anthropic", BASE, [FACTS], id=self.cid),
                                    lambda: connections.set_rates(self.ref, RATES)), 1):
            change()
            self.order(disp, f"tl_{n}")
            self.one(disp)
            self.assertEqual(len(wire.sent), n)
        self.assertEqual(self.money(store), (450, 0, 0))

    def test_a_change_between_the_reserve_and_the_wire_gives_the_reserve_back(self) -> None:
        store = self.book(default=self.ref)
        wire = w.ApiWire(self.reply())
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed = disp.claim_next_attempt()
        self.assertGreater(self.money(store)[1], 0)
        connections.set_rates(self.ref, {**RATES, "output": "50"})
        disp.execute_claimed_attempt(claimed)
        self.assertEqual((wire.opened, wire.sent, self.money(store)), (0, [], (0, 0, 0)))
        self.assertEqual([r[1] for r in self.attempts(store)], ["released"])


class WhatIsOutStaysAsItWas(Changed):
    def test_a_price_changed_while_waiting_does_not_touch_the_piece_on_the_way(self) -> None:
        store = self.book(default=self.ref)

        def slow(body: bytes) -> bytes:
            connections.set_rates(self.ref, {**RATES, "input": "4"})
            return self.reply()

        wire = w.ApiWire(answer=slow)
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        self.assertEqual(self.money(store), (150, 0, 0))
        self.assertEqual(self.usages(store)[0]["费率"]["input"], "2")

    def test_silence_a_change_and_a_restart_keep_the_reserve_and_send_nothing(self) -> None:
        store = self.book(default=self.ref)
        wire = w.ApiWire(TimeoutError(), answer=lambda body: self.reply())
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        held = on_the_wire(wire.sent[0])
        self.assertEqual(self.money(store), (0, 0, held))
        self.now += 100
        self.assertIsNone(self.one(disp))
        self.yes(disp, held)  # 读者同意照原来的价再付一次
        connections.set_rates(self.ref, {**RATES, "input": "4"})
        store.close()
        again = BookStore.open_book(self.root / "书")
        self.addCleanup(again.close)
        disp = self.dispatcher(again, wire)
        disp.resume_book()
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.money(again)), (1, (0, 0, held)))

    def test_every_piece_can_be_traced_to_one_note(self) -> None:
        store = self.book(default=self.ref)
        note = plans.current(store)["services"][self.ref]
        disp = self.dispatcher(store, w.ApiWire(self.reply()))
        self.order(disp)
        self.one(disp)
        detail = json.loads(store.conn.execute("SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved'").fetchone()[0])
        self.assertEqual((detail["资料版"]["digest"], self.usages(store)[0]["资料版"]), (note["digest"], note["digest"]))
        self.assertEqual((note["rates"]["input"], len(note["digest"])), ("2", 64))

    def test_a_note_altered_in_the_book_sends_nothing(self) -> None:
        plan = plans.make({"default": self.ref})
        plan["services"][self.ref]["context_tokens"] = 900_000
        store = self.book(default=self.ref)
        self.grant(store, plan)
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.assertIsNone(self.one(disp))
        self.assertEqual((wire.opened, self.money(store)), (0, (0, 0, 0)))


class OldBooks(Changed):
    def test_a_note_from_the_first_release_goes_on_and_is_checked_too(self) -> None:
        """v1.0.0 的说明只有十样，没有版次：照旧能发，资料收紧或者签过的价变了照样挡。"""
        old = {"connection": self.cid, "label": "合成甲", "protocol": "anthropic", "base": BASE, "host": "jia.example.invalid", "model": NAME,
               **{k: v for k, v in FACTS.items() if k != "name"}, "basis": "你填的"}
        for name, change in (("容量", lambda: self.edit(max_output_tokens=50_000)), ("价", lambda: connections.set_rates(self.ref, {**RATES, "input": "4"}))):
            with self.subTest(name):
                self.edit()
                connections.set_rates(self.ref, RATES)
                store = self.book(name, default=self.ref)
                with d.writing(store) as writer:
                    cm.grant(writer, {**cm.current(store), "basis": {"单子": "正式报价", "价": {self.ref: RATES}},
                                      "choices": {**cm.current(store)["choices"], cm.SERVICE: {"default": self.ref, "processes": {}, "second": "", "services": {self.ref: old}}}})
                wire = w.ApiWire(answer=lambda body: self.reply())
                disp = self.dispatcher(store, wire)
                self.order(disp, "tl_1")
                self.order(disp, "tl_2")
                self.one(disp)
                self.assertEqual(len(wire.sent), 1)
                change()
                self.assertIsNone(self.one(disp))
                self.assertEqual((len(wire.sent), self.money(store)), (1, (150, 0, 0)))


if __name__ == "__main__":
    unittest.main()
