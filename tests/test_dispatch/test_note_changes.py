"""签过单子以后资料变了：新件挡住、在途照旧、历史不动、旧确认不能用在变过的请求上。全用假钥匙和假传输。

占额照实收字节手算（test_token_gate.on_the_wire）；回件是手写的，用量就是 70＋10＋20 进、50 出。
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from tests import api_wires as w
from tests.test_connector.test_service_notes import BASES
from tests.test_dispatch.test_token_gate import DEEPSEEK, GOOD, Ledger, on_the_wire
from xinyiju import commission as cm
from xinyiju import connections, d_draft as d, quote
from xinyiju import plan as plans
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, ConnectorResponse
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


class WhoGetsIt(Changed):
    def test_a_strange_model_goes_out_by_data_alone_and_an_impostor_is_not_taken(self) -> None:
        """四种写法各一正一反：没见过的型号照资料发、照回件记；回的是别的型号，不收稿，占额留着，不补发。"""
        want = {"anthropic": ("/v1/messages", "x-api-key", w.FAKE_KEY), "openai": ("/v1/chat/completions", "Authorization", "Bearer " + w.FAKE_KEY),
                "gemini": (f"/v1beta/models/{NAME}:generateContent", "x-goog-api-key", w.FAKE_KEY), "deepseek": ("/chat/completions", "Authorization", "Bearer " + w.FAKE_KEY)}
        for protocol, (path, header, value) in want.items():
            with self.subTest(protocol):
                cid = connections.save(f"陌生 {protocol}", protocol, BASES[protocol], [FACTS])
                self.keys[cid, BASES[protocol]] = w.FAKE_KEY
                store = self.book(protocol, default=f"{cid}/{NAME}")
                wire = w.ApiWire(w.REPLY[protocol](GOOD, model=NAME), w.REPLY[protocol](GOOD, model="claude-opus-5-6"))
                disp = self.dispatcher(store, wire)
                self.order(disp, "tl_1")
                self.order(disp, "tl_2")
                self.one(disp)
                self.assertEqual((self.money(store), self.usages(store)[0]["回报型号"]), ((150, 0, 0), NAME))
                self.assertEqual([(s["base"], s["path"], s["headers"][header]) for s in wire.sent], [(BASES[protocol], path, value)])
                self.assertNotIn(w.FAKE_KEY.encode(), wire.sent[0]["body"])
                self.one(disp)
                self.assertEqual(self.money(store), (150, 0, on_the_wire(wire.sent[1])))
                self.assertIsNone(self.one(disp))
                self.assertEqual(([r[1] for r in self.attempts(store)], len(wire.sent)), (["settled", "uncertain_charged"], 2))

    def test_the_same_name_at_two_places_is_two_services(self) -> None:
        there = "https://jia-lookalike.example.invalid/v1"
        twin = f"{connections.save('合成甲', 'anthropic', there, [FACTS])}/{NAME}"
        one, other = connections.snapshot(self.ref), connections.snapshot(twin)
        self.assertEqual((one["facts_version"], other["rates"]), (other["facts_version"], None))  # 能力一样，价各是各的
        self.assertNotEqual(one["digest"], other["digest"])
        store = self.book(default=twin)  # 只有真的那一处填过钥匙
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.assertIsNone(self.one(disp))
        self.assertEqual((wire.opened, self.money(store)), (0, (0, 0, 0)))
        self.assertIn("没有 API 密钥", store.get_book_meta()["stop_reason"])

    def test_a_new_protocol_version_sends_nothing_before_or_after_signing(self) -> None:
        store = self.book(default=self.ref)
        wire = w.ApiWire(answer=lambda body: self.reply())
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        self.one(disp)
        doc = {"format": 2, "source": "合成公告", "checked": "2026-12-26", "connections": [{"id": self.cid, "protocol_version": "2031-01-01"}]}
        connections.apply_update(doc, connections.preview_update(doc)["token"])
        self.assertIsNone(self.one(disp))
        self.assertIn("协议版本从 2023-06-01 变成 2031-01-01", store.get_book_meta()["stop_reason"])
        self.grant(store, plans.make(None, store))  # 点过头也没有用：这一版的写法程序里没有
        disp.resume_book()
        self.assertIsNone(self.one(disp))
        self.assertIn("只适配过 2023-06-01", store.get_book_meta()["stop_reason"])
        self.assertEqual((wire.opened, self.money(store)), (1, (150, 0, 0)))


class NothingNewGoesOut(Changed):
    def test_a_change_while_queueing_is_seen_before_the_head_is_written(self) -> None:
        store = self.book(default=self.ref)
        wire = w.ApiWire(self.reply())
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed, link = disp.claim_next_attempt(), disp.connectors.get("api")
        real = link._wait_turn

        def waited(*told: Any) -> Any:
            got = real(*told)
            connections.set_rates(self.ref, {**RATES, "output": "50"})  # 排着队的时候调了价
            return got

        link._wait_turn = waited
        disp.execute_claimed_attempt(claimed)
        self.assertEqual((wire.opened, self.money(store), [r[1] for r in self.attempts(store)]), (0, (0, 0, 0), ["released"]))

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


    def test_a_new_sheet_between_the_reserve_and_the_wire_sends_nothing_either(self) -> None:
        """占额是照旧单子算的：这中间调了价又点过新单子，这一件也不能带着旧占额发出去。"""
        store = self.book(default=self.ref)
        wire = w.ApiWire(answer=lambda body: self.reply())
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed = disp.claim_next_attempt()
        connections.set_rates(self.ref, {**RATES, "input": "4"})
        self.grant(store, plans.make(None, store))
        disp.execute_claimed_attempt(claimed)
        self.assertEqual((wire.opened, self.money(store), [r[1] for r in self.attempts(store)]), (0, (0, 0, 0), ["released"]))
        disp.resume_book()
        self.one(disp)
        self.assertEqual((len(wire.sent), self.money(store), self.usages(store)[-1]["费率"]["input"]), (1, (150, 0, 0), "4"))

    def test_putting_the_old_table_back_touches_no_account_and_revives_no_consent(self) -> None:
        """调价、重签、有一件没回音，再把调价以前的连接表放回去：账一笔不动，也不照旧价接着发。"""
        path = connections.home() / connections.FILE
        old = path.read_bytes()
        store = self.book(default=self.ref)
        wire = w.ApiWire(self.reply(), TimeoutError(), answer=lambda body: self.reply())
        disp = self.dispatcher(store, wire)
        for n in (1, 2, 3):
            self.order(disp, f"tl_{n}")
        self.one(disp)
        self.one(disp)
        held = on_the_wire(wire.sent[1])
        connections.set_rates(self.ref, {**RATES, "input": "4"})
        self.grant(store, plans.make(None, store))
        rows = self.attempts(store)
        self.assertEqual(self.money(store), (150, 0, held))
        path.write_bytes(old)
        self.assertIsNone(self.one(disp))
        self.assertIn("输入价从 4 变成 2", store.get_book_meta()["stop_reason"])
        self.assertEqual((len(wire.sent), self.money(store), self.attempts(store)), (2, (150, 0, held), rows))


class WhatIsOutStaysAsItWas(Changed):
    def test_a_late_reply_told_twice_after_a_new_price_is_settled_once(self) -> None:
        store = self.book(default=self.ref)
        wire = w.ApiWire(TimeoutError())
        disp = self.dispatcher(store, wire)
        self.order(disp)
        sent = self.one(disp)
        connections.set_rates(self.ref, {**RATES, "input": "4"})
        late = ConnectorResponse(sent.attempt_id, "ok", raw_text=GOOD, actual_cost_micros=77)
        for _ in range(2):
            disp.deliver_external_response(late)
            self.assertEqual((self.money(store), len(self.attempts(store)), len(wire.sent)), ((77, 0, 0), 1, 1))

    def test_details_that_do_not_add_up_are_held_at_the_most(self) -> None:
        """期限明细 100＋201 对不上写总数 300：稿子照收，用量按占额的最高数暂记，不拿对不上的数结账。"""
        usage = ('{"input_tokens":500,"cache_read_input_tokens":200,"cache_creation_input_tokens":300,"output_tokens":100,'
                 '"cache_creation":{"ephemeral_5m_input_tokens":100,"ephemeral_1h_input_tokens":201}}')
        store = self.book(default=self.ref)
        wire = w.ApiWire(w.anthropic(GOOD, model=NAME, usage=usage))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        most = on_the_wire(wire.sent[0])
        self.assertEqual([r[1:5] for r in self.attempts(store)], [("settled", most, most, 1)])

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
        plan["services"][self.ref]["context_tokens"] = 150_000  # 比本机的小：资料没有变紧，只有摘要拦得住
        store = self.book(default=self.ref)
        self.grant(store, plan)
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.assertIsNone(self.one(disp))
        self.assertEqual((wire.opened, self.money(store)), (0, (0, 0, 0)))
        self.assertIn("校验值对不上", store.get_book_meta()["stop_reason"])


class OldBooks(Changed):
    def test_choices_from_the_first_release_come_through_the_new_format(self) -> None:
        """v1.0.0 的连接表、DeepSeek 引用和逐工序另选：重新配一份单子，选的、连到哪里、装多少都不变，也不算换了服务。"""
        told = ("connection", "label", "protocol", "base", "host", "model", "sees_images", *connections.CAPACITY, "basis")
        relay = f"openai-8/{NAME}"
        raw = json.dumps({"version": 1, "next": 9, "connections": {"openai-8": {"label": "中转", "protocol": "openai", "base": BASES["openai"], "models": [
            {**FACTS, "basis": "你填的"}]}}, "rates": {DEEPSEEK: {"input": "2"}, relay: {"input": "1.5", "output": "6"}}}, ensure_ascii=False).encode()
        path = connections.home() / connections.FILE
        path.write_bytes(raw)
        store = self.book(default=DEEPSEEK, processes={"translate": relay})
        old = {ref: {k: connections.fact(ref)[k] for k in told} for ref in (DEEPSEEK, relay)}
        self.grant(store, {"default": DEEPSEEK, "processes": {"translate": relay}, "second": "", "services": old})
        made = plans.make(None, store)
        self.assertEqual((made["default"], made["processes"]), (DEEPSEEK, {"translate": relay}))
        self.assertEqual({ref: {k: f[k] for k in told} for ref, f in made["services"].items()}, old)
        self.assertEqual([made["services"][r]["rates"]["input"] for r in (DEEPSEEK, relay)], ["2", "1.5"])
        self.assertTrue(quote._same_served(made, plans.current(store)))
        less = {**made, "services": {**made["services"], relay: {**made["services"][relay], "context_tokens": 5}}}
        self.assertFalse(quote._same_served(less, plans.current(store)))
        self.assertEqual(path.read_bytes(), raw)  # 只看不写，旧件一个字节没动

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
