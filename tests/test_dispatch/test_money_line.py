"""金额保护最要紧的几条，每次快检都跑；整套在 tests/test_integration/test_money_guard.py。"""

from __future__ import annotations

import unittest

from tests import money_by_hand as hand
from tests.money_books import ANTHROPIC, HOLD, ONE, PRICE, Guarded
from xinyiju import app_ledger, connections


class AtTheLine(Guarded):
    def test_exactly_enough_goes_and_one_nano_short_does_not(self) -> None:
        for name, cap, sends in (("正好", HOLD, 1), ("差一纳元", HOLD - 1, 0)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap)
                self.one(disp)
                self.assertEqual(len(wire.sent), sends)
                self.assertEqual(self.tally(store, wire), (ONE * sends, 0))
                if sends:
                    self.assertEqual(hand.held(wire.sent[0]), HOLD)  # 写死的数和照字节手算的是一个
                else:
                    self.assertEqual((self.why(store), store.conn.execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0]), ("money_exhausted", 0))
                    stop = app_ledger.account(store, each=False)["stop"]
                    self.assertEqual((stop["kind"], stop["short_money"], stop["can_continue"], stop["short_tokens"]), ("money", "0.000000001", False, None))

    def test_changed_price_after_a_money_stop_needs_an_explanation(self) -> None:
        store, wire, disp = self.open(cap=HOLD - 1)
        self.one(disp)
        connections.set_rates(ANTHROPIC, {**PRICE, "input": "6"})
        stop = app_ledger.account(store, each=False)["stop"]
        self.assertIn("费率", "；".join(stop["needs"]))
        self.assertFalse(stop["can_continue"])
        self.assertEqual((self.why(store), len(wire.sent)), ("money_exhausted", 0))

    def test_silence_keeps_the_money(self) -> None:
        store, wire, disp = self.open(cap=2 * HOLD - 1, orders=2, script=(TimeoutError(),))
        self.one(disp)
        self.assertEqual(self.tally(store, wire), (0, HOLD))
        self.assertIsNone(self.one(disp))
        self.assertEqual((len(wire.sent), self.why(store)), (1, "money_exhausted"))


if __name__ == "__main__":
    unittest.main()
