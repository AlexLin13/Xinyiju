"""发以前不去撞每分钟额度：标头怎样认、小闸什么时候让等、经真派工时停办与进度。假钟、假传输、手写标头。"""

from __future__ import annotations

import json
import unittest

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import api_pace as pace
from xinyiju import book_app
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore

NOW = 1_798_000_000.0  # 2026-12-23T04:26:40Z
AT_30S = "2026-12-23T04:27:10Z"
NEED = {"requests": 1, "tokens": 5000, "input_tokens": 4000, "output_tokens": 1000}
GOOD = json.dumps({"segments": [{"segment_id": "U0001", "translation": "第一段。", "new_names": []}]}, ensure_ascii=False)


class Clock:
    def __init__(self) -> None:
        self.now, self.slept, self.during = NOW, [], lambda: None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        self.during()


class Headers(unittest.TestCase):
    def test_both_spellings_and_nonsense(self) -> None:
        got, retry = pace.read_headers("anthropic", {
            "anthropic-ratelimit-requests-remaining": "3", "anthropic-ratelimit-requests-reset": AT_30S,
            "anthropic-ratelimit-input-tokens-remaining": "100", "anthropic-ratelimit-input-tokens-limit": "30000",
            "anthropic-ratelimit-input-tokens-reset": "2026-12-23T04:26:41.500Z", "Retry-After": "12"}, NOW)
        self.assertEqual((got, retry), ({"requests": (3, NOW + 30, None), "input_tokens": (100, NOW + 1.5, 30000)}, 12.0))
        for text, seconds in (("1s", 1), ("6m0s", 360), ("20ms", 0.02), ("1m30.5s", 90.5)):
            got, _ = pace.read_headers("openai", {"x-ratelimit-remaining-tokens": "7", "x-ratelimit-reset-tokens": text}, NOW)
            self.assertAlmostEqual(got["tokens"][1] - NOW, seconds, places=4, msg=text)
        # 对方报了自己的钟点的照它算
        got, _ = pace.read_headers("anthropic", {"date": "Wed, 23 Dec 2026 04:27:00 GMT",
                                                 "anthropic-ratelimit-tokens-remaining": "1", "anthropic-ratelimit-tokens-reset": AT_30S}, NOW + 999)
        self.assertEqual(got["tokens"][1], NOW + 999 + 10)
        for bad in ({}, {"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "11m0s"},
                    {"x-ratelimit-remaining-tokens": "-1", "x-ratelimit-reset-tokens": "1s"},
                    {"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "soon"},
                    {"x-ratelimit-remaining-tokens": "0"}, {"retry-after": "9999"}, {"retry-after": "Fri"}):
            self.assertEqual(pace.read_headers("openai", bad, NOW), ({}, None), bad)


class TheGate(unittest.TestCase):
    def setUp(self) -> None:
        self.clock, self.gate, self.told = Clock(), pace.Gate(), []

    def admit(self, **more) -> int:
        return self.gate.admit("m", NEED, clock=self.clock, sleep=self.clock.sleep, stopped=more.get("stopped", lambda: False),
                               waiting=self.told.append)

    def test_the_first_one_goes_alone_then_the_count_includes_those_outside(self) -> None:
        first = self.admit()
        self.clock.during = lambda: len(self.clock.slept) == 4 and self.gate.done(first, replied=True, limits={
            "tokens": (10_000, NOW + 40, 10_000)})
        self.admit()  # 等探路的回话，不算在等额度
        self.assertEqual((len(self.clock.slept), self.told), (4, []))
        third = self.admit()  # 余 10000，在外 5000：还装得下一件
        self.assertEqual(len(self.clock.slept), 4)
        done = []
        self.clock.during = lambda: self.clock.now >= NOW + 45 and not done and done.append(self.gate.done(third, replied=False))
        self.admit()  # 在外两件占满了：回满以后还得等在外的回来一件
        self.assertEqual((self.clock.now >= NOW + 45, self.clock.now < NOW + 47), (True, True))
        self.assertEqual(len(self.told), 1)

    def test_overlapping_replies_cannot_restore_spent_quota(self) -> None:
        # 服务的处理顺序、取票顺序和收到回件的顺序可以各不相同。
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.clock, self.gate = Clock(), pace.Gate()
                self.gate.done(self.admit(), replied=True, limits={"requests": (2, NOW + 2, 40)})
                a, b = self.admit(), self.admit()
                if reverse:
                    a, b = b, a
                self.gate.done(a, replied=True, limits={"requests": (0, NOW + 2, 40)})
                self.gate.done(b, replied=True, limits={"requests": (1, NOW + 1.98, 40)})
                next_ticket = self.admit()
                self.assertEqual(self.clock.now, NOW + 2)
                self.gate.done(next_ticket, replied=True, limits={"requests": (39, NOW + 4, 40)})
                self.admit()
                self.assertEqual(self.clock.now, NOW + 2)

    def test_overlapping_partial_reply_does_not_erase_a_limit(self) -> None:
        self.gate.done(self.admit(), replied=True)
        a, b = self.admit(), self.admit()
        self.gate.done(a, replied=True, limits={"tokens": (4000, NOW + 2, 120000)})
        self.gate.done(b, replied=True, limits={"requests": (30, NOW + 2, 40)})
        self.admit()
        self.assertEqual(self.clock.now, NOW + 2)

    def test_never_more_than_65_seconds_and_a_stopped_book_does_not_wait(self) -> None:
        self.gate.done(self.admit(), replied=True, limits={"requests": (0, NOW + 500, 50)})
        self.admit()
        self.assertEqual(self.clock.now, NOW + pace.LONGEST_WAIT)
        start = self.clock.now
        self.admit(stopped=lambda: True)
        self.assertEqual(self.clock.now, start)
        self.gate.done(self.admit(stopped=lambda: True), replied=True)  # 没有标头了：不拦
        self.admit()
        self.assertEqual(self.clock.now, start)


class ThroughDispatch(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("pace_")
        self.addCleanup(rmtree_safe, self.root)
        self.clock = Clock()
        fact = w.fact("anthropic")
        self.ref, self.facts = w.ref(fact), {w.ref(fact): fact}
        self.store = BookStore.create_book(self.root / "书", book_id="b", title="t", selected_connector_name="api",
                                           selected_model=self.ref, budget_limit_micros=10_000_000)
        self.addCleanup(self.store.close)

    def dispatcher(self, wire: w.ApiWire) -> BookDispatcher:
        link = w.connector(wire, self.facts)
        link._clock, link._sleep, link._gates = self.clock, self.clock.sleep, {}  # 一个新进程：小闸是空的
        link.bind_book(self.store)
        disp = BookDispatcher(self.store, ConnectorRegistry({"api": link}), config=FoundationConfig(uncertain_wait_seconds=10.0))
        self.addCleanup(disp.close)
        return disp

    def order(self, disp: BookDispatcher, order_id: str) -> None:
        disp.create_work_order(order_id=order_id, round_no=11, process_name="translate", max_cost_micros=1,
                               units=[WorkUnit("U0001", {"source_text": "First line."})])

    def one(self, disp: BookDispatcher):
        claimed = disp.claim_next_attempt()
        return disp.execute_claimed_attempt(claimed)

    def test_short_quota_waits_shows_and_a_stop_releases(self) -> None:
        spent = {"anthropic-ratelimit-input-tokens-remaining": "10", "anthropic-ratelimit-input-tokens-limit": "30000",
                 "anthropic-ratelimit-input-tokens-reset": AT_30S}
        wire = w.ApiWire((200, w.anthropic(GOOD), spent), w.anthropic(GOOD), w.anthropic(GOOD))
        disp = self.dispatcher(wire)
        for n in "123":
            self.order(disp, f"tl_{n}")
        self.one(disp)
        seen = []

        def look() -> None:
            if not seen:
                status = {**book_app.book_status(self.store, None, FoundationConfig()), "working": True}
                seen.append((len(wire.sent), book_app._sent_words(status)))

        self.clock.during = look
        self.one(disp)
        self.assertEqual(seen[0][0], 1)  # 等的时候还没写出去
        self.assertIn("1 件在等对方的每分钟额度", seen[0][1])
        self.assertEqual((len(wire.sent), self.clock.now >= NOW + 30), (2, True))
        self.assertEqual(pace.waiting_count(self.store), 0)

        # 再来一次用光的，等的时候叫停：一个字不写，占额放掉
        wire.script = [(200, w.anthropic(GOOD), {**spent, "anthropic-ratelimit-input-tokens-reset": "2026-12-23T04:29:00Z"})]
        self.clock.during = lambda: None
        self.clock.now = NOW + 40
        self.order(disp, "tl_4")
        self.one(disp)
        self.clock.during = disp.stop_book
        got = self.one(disp)
        self.assertEqual((got.status, len(wire.sent), self.store.recompute_summary()["reserved_micros"]), ("not_accepted", 3, 0))

    def test_after_a_429_the_next_window_waits_as_told(self) -> None:
        wire = w.ApiWire((429, b'{"type":"error","error":{"type":"rate_limit_error","message":"x"}}', {"retry-after": "40"}))
        disp = self.dispatcher(wire)
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        got = self.one(disp)
        self.assertEqual((got.status, self.clock.slept), ("no_response", []))
        self.assertIn("同时发几件调小", got.error_message)
        again = self.dispatcher(w.ApiWire(w.anthropic(GOOD)))  # 读者点继续是另一个进程
        self.one(again)
        self.assertEqual(self.clock.now, NOW + 40)

    def test_a_long_retry_after_is_only_followed_for_five_minutes(self) -> None:
        wire = w.ApiWire((429, b"{}", {"retry-after": "590"}), w.anthropic(GOOD))
        disp = self.dispatcher(wire)
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        self.one(disp)
        self.clock.during = lambda: self.clock.now >= NOW + 100 and disp.stop_book()  # 等到一半叫停：马上不等了，也不发
        self.one(disp)
        self.assertEqual((len(wire.sent), self.clock.now < NOW + 102), (1, True))
        self.clock.during = lambda: None
        disp.resume_book()
        self.one(disp)
        self.assertEqual((len(wire.sent), self.clock.now), (2, NOW + 300))


class Wrapping(ThroughDispatch):
    """Claude 常给正文裹围栏、带一句话、分成几块：只剥包装，照原规矩收件落库。"""

    test_short_quota_waits_shows_and_a_stop_releases = None
    test_after_a_429_the_next_window_waits_as_told = None
    test_a_long_retry_after_is_only_followed_for_five_minutes = None

    def test_fences_a_sentence_and_split_blocks(self) -> None:
        half = len(GOOD) // 2
        blocks = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": "好的，译文如下：\n\n```json\n" + GOOD[:half]},
                  {"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": GOOD[half:] + "\n```\n请查收。"}]
        body = json.loads(w.anthropic())
        data = json.dumps({**body, "content": blocks}, ensure_ascii=False).encode()
        disp = self.dispatcher(w.ApiWire(data))
        self.order(disp, "tl_1")
        self.one(disp)
        self.assertEqual(disp.get_work_order("tl_1")["status"], "completed")
        kept = self.store.list_adopted_artifacts(artifact_kind="translation")
        self.assertEqual([v.content for v in kept.values()][0]["translation"], "第一段。")

    def test_an_unknown_way_of_ending_is_not_taken_as_whole(self) -> None:
        for stop in ("schema_enforcement_failed", "pause_turn", "something_new"):
            disp = self.dispatcher(w.ApiWire(w.anthropic(GOOD, stop=stop)))
            self.order(disp, f"tl_{stop}")
            got = self.one(disp)
            self.assertEqual(got.status, "no_response")
            self.assertIn(stop, got.error_message)


if __name__ == "__main__":
    unittest.main()
