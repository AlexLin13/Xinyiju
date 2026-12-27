"""主动缓存：断点放在哪里、哪几件带、价和占额怎样守、回件怎样认。全用假钥匙和假传输，命中是照官方写明的规矩在本机演的，不是真命中。

钱的预期另在 tests/money_by_hand 照实收的字节和原始用量手算；这里再写死一条施工单给的例子。
"""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests import money_by_hand as hand
from tests.money_books import HOLD, PRICE, SONNET, Guarded, ok
from tests.test_dispatch.test_token_gate import ANTHROPIC, GOOD, OPENAI, UNITS
from xinyiju import api_connector, api_protocols, cache_policy, commission as cm, connections, deepseek, money_guard as mg
from xinyiju import plan as plans
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore

MARK = {"type": "ephemeral", "ttl": "5m"}
SECONDS = 300


def marked(sent: dict[str, Any]) -> bool:
    return b'"cache_control":' in sent["body"]


class Served:
    """照官方写明的规矩演一个会缓存的服务：前缀逐字相同、隔不到五分钟、头一件已经开始回话，才读得到；不到 512 的不缓存也不报错。

    说明按一个汉字一个、别的两个字符一个数，和产品的估法各写各的。
    """

    def __init__(self, case: "Cached") -> None:
        self.case, self.kept, self.log = case, {}, []

    def __call__(self, body: bytes) -> bytes:
        told, now = json.loads(body), self.case.now
        system, content = told["system"], told["messages"][0]["content"]
        rest = len(content) // 3
        words = hand.system_of(told)
        size = sum(1 if ord(c) > 127 else 0 for c in words) + -(-sum(ord(c) < 128 for c in words) // 2)
        read = write = 0
        if isinstance(system, list) and "cache_control" in system[-1] and size >= 512:
            key = json.dumps([told["model"], told.get("output_config"), system], sort_keys=True)
            if now - self.kept.get(key, -10**9) < SECONDS:
                read = size
            else:
                write = size
            self.kept[key] = now
        fresh = rest + (0 if read or write else size)
        self.log.append((read, write, fresh))
        return ok(input_tokens=fresh, cache_read_input_tokens=read, cache_creation_input_tokens=write,
                  cache_creation={"ephemeral_5m_input_tokens": write, "ephemeral_1h_input_tokens": 0})


class Cached(Guarded):
    """领活和连接用同一只钟；书都是读者选过“用缓存”的。"""

    def book(self, name: str = "书", *, cap: int = 10_000_000, **more: Any) -> BookStore:
        store = super().book(name, cap=cap, **more)
        plan = plans.current(store)
        self.grant(store, plans.make({k: plan[k] for k in ("default", "processes", "second")} | {"cache": "on"}, store), cap)
        return store

    def dispatcher(self, store: BookStore, wire: w.ApiWire, **more: Any) -> BookDispatcher:
        link = api_connector.ApiConnector(key=lambda f: Secret(k) if (k := self.keys.get((f["connection"], f["base"]))) else None,
                                          services=plans.services, rates=connections.rates, transport=wire, clock=lambda: self.now)
        link.bind_book(store)
        made = BookDispatcher(store, ConnectorRegistry({"api": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0, max_in_flight_orders=8), **more)
        self.addCleanup(made.close)
        return made

    def served(self, name: str = "书", orders: int = 4, **book: Any) -> tuple[BookStore, w.ApiWire, BookDispatcher, Served]:
        store, wire, disp = self.open(name, cap=99 * HOLD, orders=orders, **book)
        wire.answer = Served(self)
        return store, wire, disp, wire.answer

    def hour(self, store: BookStore) -> None:
        """换成一小时那一档：单子上现在不签它，先照签过的样子摆好，看请求、核对、记账认不认得。"""
        plan = plans.current(store)
        self.grant(store, {**plan, "cache": {ref: {**terms, "ttl": "1h"} for ref, terms in plan["cache"].items()}})

    def off(self, store: BookStore) -> None:
        plan = plans.current(store)
        self.grant(store, {k: v for k, v in plan.items() if k != "cache"})


class TheMark(Cached):
    def test_written_once_then_read_and_nothing_else_changes(self) -> None:
        store, wire, disp, service = self.served()
        for _ in range(4):
            self.one(disp)
        self.assertEqual([marked(s) for s in wire.sent], [True] * 4)
        self.assertEqual([(r > 0, c > 0) for r, c, _ in service.log], [(False, True), (True, False), (True, False), (True, False)])
        self.tally(store, wire)  # 和手算逐纳元相等
        plain, wire2, disp2, _ = self.served("原样")
        self.off(plain)
        for _ in range(4):
            self.one(disp2)
        for with_mark, without in zip(wire.sent, wire2.sent):
            a, b = json.loads(with_mark["body"]), json.loads(without["body"])
            self.assertEqual(a["system"], [{"type": "text", "text": b["system"], "cache_control": MARK}])
            self.assertEqual({k: v for k, v in a.items() if k != "system"}, {k: v for k, v in b.items() if k != "system"})
        self.assertLess(sum(self.tally(store, wire)), sum(self.tally(plain, wire2)))
        (row,) = cache_policy.happened(store)
        self.assertEqual((row["marked"], row["hits"], row["neither"], row["unknown"]), (4, 3, 0, 0))

    def test_the_last_one_alone_is_not_marked(self) -> None:
        """写了没有下一件会读的，不白付写价。"""
        store, wire, disp, _ = self.served(orders=1)
        self.one(disp)
        self.assertFalse(marked(wire.sent[0]))
        self.assertIsInstance(json.loads(wire.sent[0]["body"])["system"], str)

    def test_the_next_one_asks_something_else(self) -> None:
        """后面还有同一道工序的，可是说明不一样（有表的另有话）：读不到这一份，也不白付写价。后面确有一样的才带。"""
        table = [WorkUnit("U0003", {"source_text": "a\t1", "role": "表"})]
        for name, more, want in (("后面那件不一样", (), False), ("再后面有一样的", (UNITS,), True)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=99 * HOLD, orders=1)
                for n, units in enumerate((table, *more), start=2):
                    self.order(disp, f"tl_{n}", units=units)
                self.one(disp)
                self.assertEqual(marked(wire.sent[0]), want)
                self.one(disp)  # 表那一件：后面没有一样的，总是不带
                self.assertFalse(marked(wire.sent[1]))
                self.assertNotEqual(*(hand.system_of(json.loads(s["body"])) for s in wire.sent))

    def test_expired_is_written_again_never_called_a_hit(self) -> None:
        store, wire, disp, service = self.served(orders=3)
        self.one(disp)
        self.now += SECONDS + 1
        self.one(disp)
        self.assertEqual([c > 0 for _, c, _ in service.log], [True, True])
        self.assertEqual(cache_policy.happened(store)[0]["hits"], 0)
        self.now += SECONDS + 1
        self.one(disp)  # 最后一件，前缀也过期了：不带
        self.assertEqual([marked(s) for s in wire.sent], [True, True, False])
        self.tally(store, wire)

    def test_short_instructions_are_left_alone(self) -> None:
        store, wire, disp, _ = self.served()
        with mock.patch.object(deepseek, "fit_tokens", lambda text: min(511, len(text))):
            self.one(disp)
        self.assertFalse(marked(wire.sent[0]))

    def test_a_different_question_is_a_different_prefix(self) -> None:
        fact = connections.fact(ANTHROPIC)
        one = cache_policy.prefix(fact, "说明")
        others = [cache_policy.prefix(fact, "说明。"), cache_policy.prefix({**fact, "model": "claude-sonnet-5-6"}, "说明"),
                  cache_policy.prefix({**fact, "base": "https://other.invalid/v1"}, "说明"), cache_policy.prefix({**fact, "connection": "anthropic-2"}, "说明"),
                  cache_policy.prefix(fact, "说明", "1h")]
        self.assertEqual(len({one, *others}), 6)

    def test_two_books_never_lean_on_each_other(self) -> None:
        first, wire, disp, _ = self.served("甲", orders=2)
        self.one(disp)
        other, wire2, disp2, _ = self.served("乙", orders=1, book_id="b2")
        self.one(disp2)
        self.assertEqual((marked(wire.sent[0]), marked(wire2.sent[0])), (True, False))


class WhoMayUseIt(Cached):
    def test_only_what_was_checked(self) -> None:
        connections.set_rates(OPENAI, PRICE)
        third = connections.save("代理", "anthropic", "https://proxy.example.invalid/v1", [{"name": "claude-opus-5-6", "sees_images": True, "context_tokens": 1_000_000,
                                                                                         "max_output_tokens": 128_000, "image_tokens": 4784}])
        connections.set_rates(f"{third}/claude-opus-5-6", PRICE)
        official = next(c for c in connections.listed() if c["id"] == "anthropic")
        connections.save(official["label"], "anthropic", official["base"], [{"name": "claude-made-up-9", "sees_images": True, "context_tokens": 1_000_000,
                                                                            "max_output_tokens": 128_000, "image_tokens": 4784}], id="anthropic")
        connections.set_rates("anthropic/claude-made-up-9", PRICE)
        for ref in (OPENAI, f"{third}/claude-opus-5-6", "anthropic/claude-made-up-9"):  # 别家、代理、没核过条件的型号
            with self.subTest(ref):
                self.assertNotIn("cache", plans.make({"default": ref, "cache": "on"}))
                self.assertTrue(cache_policy.why_not(ref, connections.fact(ref), connections.rates(ref)))

    def test_a_missing_price_turns_it_off_and_says_which(self) -> None:
        for key, words in (("cache_write", "缓存写（五分钟）"), ("cache_read", "缓存读"), ("cache_write_1h", "缓存写（一小时）")):
            with self.subTest(key):
                connections.set_rates(ANTHROPIC, {k: v for k, v in PRICE.items() if k != key})
                self.assertNotIn("cache", plans.make({"default": ANTHROPIC, "cache": "on"}))
                why = cache_policy.why_not(ANTHROPIC, connections.fact(ANTHROPIC), connections.rates(ANTHROPIC))
                self.assertIn(ANTHROPIC, why)
                self.assertIn(words, why)

    def test_prices_that_cannot_pay_back_turn_it_off(self) -> None:
        for over in ({"cache_read": "4"}, {"cache_write": "8"}):
            with self.subTest(over):
                connections.set_rates(ANTHROPIC, {**PRICE, **over})
                self.assertNotIn("cache", plans.make({"default": ANTHROPIC, "cache": "on"}))

    def test_what_the_service_note_says_decides(self) -> None:
        """服务说明写了缓存能力的，照它；写着未知、自动、没有五分钟这一档的都不带。只改资料，不认名字。"""
        base = {**connections.fact(ANTHROPIC), "model": "some-new-model"}
        good = {"mode": "marker", "min_tokens": 1024, "marks": 4, "ttls": ["5m", "1h"]}
        self.assertEqual(cache_policy.least({**base, "cache": good}), 1024)
        for bad in (None, {**good, "mode": "auto"}, {**good, "mode": None}, {**good, "ttls": ["1h"]}, {**good, "marks": 0}, {**good, "min_tokens": None}):
            with self.subTest(bad):
                self.assertTrue(cache_policy.unsupported({**base, "cache": bad}))
                self.assertTrue(cache_policy.unsupported({**connections.fact(ANTHROPIC), "cache": bad}))  # 名字对得上也没有用

    def test_prices_in_tiers_are_not_guessed(self) -> None:
        rates = {**PRICE, "currency": "USD", "tiers": [{"above": 100_000, "input": "8"}]}
        self.assertIn("阶梯价", cache_policy.why_not(ANTHROPIC, connections.fact(ANTHROPIC), rates))
        plan = plans.make({"default": ANTHROPIC})
        self.assertTrue(any("阶梯价" in x for x in mg.eligible(plan, rates=lambda ref: rates)["why_not"]))

    def test_a_new_sheet_uses_it_unless_the_reader_says_no(self) -> None:
        """新开的单子不提缓存就是用；读者说不用的，一处断点也没有。"""
        self.assertIn(ANTHROPIC, plans.make({"default": ANTHROPIC})["cache"])
        self.assertEqual(plans.make({"default": ANTHROPIC, "cache": "off"})["cache"], {})
        for name, said, want in (("没提", {}, [True] * 3), ("说不用", {"cache": "off"}, [False] * 3)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=99 * HOLD, orders=3)
                self.grant(store, plans.make({"default": ANTHROPIC, **said}))
                for _ in want:
                    self.one(disp)
                self.assertEqual([s["body"].count(b'"cache_control":') for s in wire.sent], [int(x) for x in want])
                self.tally(store, wire)

    def test_a_model_that_could_not_use_it_never_chose(self) -> None:
        """签的时候用的型号谈不上缓存，后来另选了能用的：照新开的单子算。只是照旧重拼的，不替读者改。"""
        store = self.book(default=OPENAI)
        self.assertNotIn("cache", plans.current(store))
        self.assertIn(ANTHROPIC, plans.make({"default": ANTHROPIC}, store)["cache"])
        self.assertNotIn("cache", plans.make(None, store))

    def test_an_old_book_stays_off_until_the_reader_asks(self) -> None:
        store, wire, disp, _ = self.served()
        self.off(store)
        self.one(disp)
        self.assertFalse(marked(wire.sent[0]))
        was = plans.current(store)
        again = {k: was[k] for k in ("default", "processes", "second")}
        self.assertNotIn("cache", plans.make(None, store))
        self.assertNotIn("cache", plans.make(again, store))
        self.assertIn(ANTHROPIC, plans.make({**again, "cache": "on"}, store)["cache"])
        self.assertEqual(plans.make({**again, "cache": "off"}, store)["cache"], {})

    def test_no_means_no_after_changing_the_model_too(self) -> None:
        store, _, _, _ = self.served()
        connections.set_rates(SONNET, PRICE)
        self.grant(store, plans.make({"default": ANTHROPIC, "cache": "off"}, store))
        self.assertEqual(plans.make({"default": SONNET}, store)["cache"], {})


class TheMoney(Cached):
    def test_the_example_on_the_sheet(self) -> None:
        """普通 100、五分钟写 200、一小时写 300、读 400、输出 50，每百万 4、5、8、0.4、20，合计 0.00496。"""
        usage = {"input_tokens": 100, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 400, "output_tokens": 50,
                 "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 300}, "inference_geo": "global"}
        price = {**PRICE, "cache_read": "0.4"}
        counts = api_protocols._counts("anthropic", usage)
        split = mg._split({**counts, "原始": usage}, sum(counts[k] for k in ("input", "cache_read", "cache_write", "output")), True)
        self.assertEqual(split, {"input": 100, "cache_write": 200, "cache_write_1h": 300, "cache_read": 400, "output": 50})
        self.assertEqual(sum(mg.cost(n, mg.cells(price[k])) for k, n in split.items()), 4_960_000)
        self.assertEqual(hand.settled(usage, price), 4_960_000)

    def test_the_hold_covers_a_cold_write_and_one_nano_short_stops(self) -> None:
        for name, cap, sends in (("正好", 2 * HOLD, 2), ("差一纳元", 2 * HOLD - 1, 1)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=cap, orders=2)
                a, b = disp.claim_next_attempt(), disp.claim_next_attempt()
                self.assertEqual((a is not None) + (b is not None), sends)
                for x in filter(None, (a, b)):
                    disp.execute_claimed_attempt(x)
                self.assertEqual(len(wire.sent), sends)
                self.assertTrue(marked(wire.sent[0]))
                self.assertEqual(hand.held(wire.sent[0]), HOLD)  # 带不带断点，占的一样多

    def test_the_very_worst_answer_still_fits_the_hold(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, orders=2)
        put, back = 4_135, 32_768  # HOLD 的上界
        wire.script = [ok(input_tokens=0, cache_creation_input_tokens=put, output_tokens=back, inference_geo="us",
                          cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": put})]
        self.one(disp)
        self.assertEqual(self.tally(store, wire), (HOLD, 0))

    def test_what_the_receipt_does_not_say_is_not_zero(self) -> None:
        zero = {"cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        for name, over, held in (("真零", zero, False), ("没报写", {**zero, "cache_creation_input_tokens": ...}, True), ("没报读", {**zero, "cache_read_input_tokens": ...}, True),
                                 ("分项对不上", {"cache_creation_input_tokens": 9, "cache_creation": {"ephemeral_5m_input_tokens": 8, "ephemeral_1h_input_tokens": 0}}, True),
                                 ("负数", {**zero, "cache_read_input_tokens": -1}, True)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=9 * HOLD, orders=2, script=(ok(**over),))
                self.one(disp)
                self.assertTrue(marked(wire.sent[0]))
                spent, kept = self.tally(store, wire)
                self.assertEqual((spent == 0, kept), (held, HOLD if held else 0))
                row = cache_policy.happened(store)[0]
                self.assertEqual((row["hits"], row["unknown"], row["neither"]), (0, int(held), int(not held)))

    def test_written_and_never_read_is_told_as_a_loss(self) -> None:
        """写了以后一直读不到：照实说多花了多少，不说命中。"""
        store, wire, disp = self.open(cap=99 * HOLD, orders=3)
        wire.answer = lambda body: ok(cache_creation_input_tokens=1000, cache_creation={"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 0})
        for _ in range(3):
            self.one(disp)
        (row,) = cache_policy.happened(store)
        self.assertEqual((row["marked"], row["hits"], row["written"], row["saved"]), (3, 0, 3000, "-0.003"))  # 3000 × (5 − 4)，每百万
        self.tally(store, wire)

    def test_an_hour_is_held_checked_and_settled_as_an_hour(self) -> None:
        """一小时那一档：标的是一小时，占额一个不少，一小时里的下一件读得到，写了多少照回件实报的档位记。"""
        store, wire, disp = self.open(cap=99 * HOLD, orders=3)
        self.hour(store)
        wire.script = [ok(cache_creation_input_tokens=1000, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1000}),
                       ok(cache_read_input_tokens=1000),
                       ok(cache_creation_input_tokens=1000, cache_creation={"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 0})]
        spent = []
        for _ in range(3):
            self.one(disp)
            spent.append(self.tally(store, wire)[0])
            self.now += 3000  # 过了五分钟，没过一小时
        for sent in wire.sent:
            self.assertEqual((json.loads(sent["body"])["system"][0]["cache_control"], sent["body"].count(b'"cache_control":')), ({"type": "ephemeral", "ttl": "1h"}, 1))
            self.assertEqual(hand.held(sent), HOLD)
        rows = [json.loads(r[0]) for r in store.conn.execute("SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved' ORDER BY event_id")]
        self.assertEqual([(r["cache"]["ttl"], r["cache"]["expect"], r["money"]["hold_nano"]) for r in rows], [("1h", "write", HOLD), ("1h", "read", HOLD), ("1h", "read", HOLD)])
        # 每件都有 1000×4 ＋ 200×20；另加一小时写 1000×8、读 1000×0.2、报的是五分钟就照五分钟 1000×5，每百万
        self.assertEqual(spent, [8_000_000 + 8_000_000, 24_000_000 + 200_000, 32_200_000 + 5_000_000])

    def test_an_hour_later_it_is_cold_again(self) -> None:
        store, wire, disp = self.open(cap=99 * HOLD, orders=2)
        self.hour(store)
        self.one(disp)
        self.now += 3601
        self.one(disp)  # 最后一件，一小时也过了：不带
        self.assertEqual([marked(s) for s in wire.sent], [True, False])

    def test_a_new_price_needs_a_new_yes(self) -> None:
        """开没开金额保护都一样：价变了不照旧办法发，也不悄悄改回普通办法。"""
        for name, guarded in (("开着", True), ("没开", False)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=9 * HOLD, orders=2)
                if not guarded:
                    self.sign(store, None)
                connections.set_rates(ANTHROPIC, {**PRICE, "cache_write": "6"})
                self.assertIsNone(disp.claim_next_attempt())
                self.assertEqual((wire.opened, store.get_book_meta()["run_state"]), (0, "paused"))
                old = cm.token_of({"服务": plans.current(store)})
                self.assertNotEqual(old, cm.token_of({"服务": plans.make(None, store)}))  # 重拼的单子换了码
                connections.set_rates(ANTHROPIC, PRICE)
                disp.resume_book()
                self.assertIsNotNone(disp.claim_next_attempt())


    def test_a_tighter_cache_rule_needs_a_new_yes(self) -> None:
        """签了以后本机资料说缓存条件变紧了：停下、零发送；放宽的照发。开没开金额保护都一样。"""
        real = connections.snapshot
        for n, (name, over, goes) in enumerate((("没有五分钟", {"ttls": ["1h"]}, False), ("要更长", {"min_tokens": 900_000}, False), ("没有断点", {"marks": 0}, False), ("更短也行", {"min_tokens": 1}, True))):
            for guarded in (True, False):
                with self.subTest(name, guarded=guarded):
                    store, wire, disp = self.open(f"{name}{guarded}", cap=9 * HOLD, orders=2, book_id=f"b{n}{int(guarded)}")
                    if not guarded:
                        self.sign(store, None)

                    def now(ref: str) -> Any:
                        fact = real(ref)
                        return fact and {**fact, "cache": {**(fact["cache"] or {}), **over}}

                    disp.connectors.get("api")._known = now
                    self.one(disp)
                    self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "running") if goes else (0, "paused"))


class Tampered(Cached):
    def test_every_other_mark_is_refused(self) -> None:
        real = api_protocols.encode
        block = {"type": "text", "text": "x"}

        def spoil(change: Any) -> Any:
            def made(*a: Any, **kw: Any) -> bytes:
                body = json.loads(real(*a, **kw))
                change(body)
                return json.dumps(body, separators=(",", ":")).encode()
            return made

        bad = {"另一档": lambda b: b["system"][0]["cache_control"].update(ttl="5m" if b["system"][0]["cache_control"]["ttl"] == "1h" else "1h"), "没见过的期限": lambda b: b["system"][0]["cache_control"].update(ttl="24h"),
               "挪了地方": lambda b: (b["system"][0].pop("cache_control"), b["messages"].__setitem__(0, {"role": "user", "content": [{**block, "cache_control": MARK}]})),
               "多一处": lambda b: b["system"].append({**block, "cache_control": MARK}), "嵌在里面": lambda b: b.update(messages=[{"role": "user", "content": [{**block, "x": {"cache_control": MARK}}]}]),
               "最外层": lambda b: b.update(cache_control=MARK), "拿掉了": lambda b: b["system"][0].pop("cache_control"), "另收费": lambda b: b.update(speed="fast")}
        for n, (guarded, ttl) in enumerate(((True, "5m"), (False, "5m"), (True, "1h"), (False, "1h"))):  # 断点开没开金额保护都核
            store, wire, disp = self.open(f"{ttl}{guarded}", cap=9 * HOLD, orders=2, book_id=f"b{n}")
            if ttl == "1h":
                self.hour(store)
            if not guarded:
                self.sign(store, None)
            for name, change in bad.items():
                if name == "另收费" and not guarded:
                    continue  # 这一项归金额保护管
                with self.subTest(name, guarded=guarded, ttl=ttl), mock.patch.object(api_protocols, "encode", spoil(change)):
                    disp.resume_book()
                    self.one(disp)
                    self.assertEqual((wire.opened, mg.tally(mg.ledger(store), [], "USD").total), (0, 0))
                    self.assertRegex(self.why(store), "缓存标记|计费项")  # 是那两道闸拦的，不是改坏的那一步自己出错
            disp.resume_book()
            self.assertIsNotNone(self.one(disp))
            self.assertEqual(len(wire.sent), 1)

    def test_words_in_the_book_are_not_marks(self) -> None:
        for ttl in ("5m", "1h"):
            body = api_protocols.encode(w.fact("anthropic"), '说明 "cache_control":', ['{"cache_control":{"type":"ephemeral"}}'], 9, cached=ttl)
            self.assertFalse(api_protocols.marks_wrong(body, ttl))
            self.assertEqual(api_protocols.unpriced(body, cached=ttl), [])

    def test_changed_after_the_hold_is_not_sent(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, orders=2)
        claimed = disp.claim_next_attempt()
        with mock.patch.object(deepseek, "_RULES", deepseek._RULES[::-1]):  # 一样长，占额那道闸看不出来
            disp.execute_claimed_attempt(claimed)
        self.assertEqual((wire.opened, mg.tally(mg.ledger(store), [], "USD").total), (0, 0))
        self.assertIn("对不上", self.why(store))

    def test_signed_but_no_longer_possible_stops_instead_of_switching(self) -> None:
        """签了用缓存，服务说明却说用不成了：停下来问，不悄悄改走普通办法。"""
        store, wire, disp = self.open(cap=9 * HOLD, orders=2)
        with mock.patch.object(cache_policy, "least", lambda fact, ttl: None):
            self.assertIsNone(disp.claim_next_attempt())
        self.assertEqual((wire.opened, store.get_book_meta()["run_state"]), (0, "paused"))
        self.assertIn("你确认过用缓存", self.why(store))

    def test_no_other_protocol_takes_a_mark(self) -> None:
        for which, ttl in (("openai", "5m"), ("gemini", "5m"), ("deepseek", "5m"), ("anthropic", "24h")):  # 没核过价的期限也不收
            with self.subTest(which), self.assertRaises(api_protocols.CannotSend):
                api_protocols.encode(w.fact(which), "说明", ["字"], 9, cached=ttl)


class Lost(Cached):
    def test_a_marked_one_without_an_answer_keeps_its_hold_over_a_restart(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, orders=2)
        wire.script = [TimeoutError("x")]
        self.one(disp)
        self.assertTrue(marked(wire.sent[0]))
        self.assertEqual(self.tally(store, wire), (0, HOLD))
        disp.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        self.assertEqual((self.tally(again, wire), len(wire.sent)), ((0, HOLD), 1))
        self.assertEqual(cache_policy.happened(again)[0]["unknown"], 1)

    def test_reserved_then_restarted_sends_nothing_by_itself(self) -> None:
        store, wire, disp = self.open(cap=9 * HOLD, orders=1)
        disp.claim_next_attempt()
        disp.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        self.assertEqual((mg.tally(mg.ledger(again), [], "USD").held, len(wire.sent)), (HOLD, 0))


if __name__ == "__main__":
    unittest.main()
