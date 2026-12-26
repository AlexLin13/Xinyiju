"""工作台每秒看的几样，和金额保护逐条的阻碍：只核事实对不对，不起窗口。传输是假的，回件手写。"""

from __future__ import annotations

import unittest
from unittest import mock

from tests import api_wires as w
from tests.money_books import ANTHROPIC, HOLD, PRICE, SONNET, Guarded
from tests.test_dispatch.test_token_gate import GOOD, OPENAI, Ledger
from xinyiju import app_ledger, connections, deepseek, workbench
from xinyiju import money_guard as mg
from xinyiju import plan as plans
from xinyiju import unanswered
from xinyiju.registry import WorkUnit


class WhatTheDeskPolls(Ledger):
    def test_another_rounds_reply_is_not_this_rounds_progress(self) -> None:
        """上一轮收到过响应，这一轮发出去还没有响应：这一轮的响应是空的，不拿整书最近那一次充数。"""
        store = self.book()
        disp = self.dispatcher(store, w.ApiWire(w.openai(GOOD), TimeoutError()))
        self.order(disp)
        self.one(disp)
        self.assertIsNone(workbench._pulse(store)["task"])  # 都交代完了，没有在办的轮
        heard = self.now
        self.now += 60
        self.order(disp, "ce_1", "copyedit", round_no=12, units=[WorkUnit("U0001", {"source_text": "a", "translation": "甲"})])
        task = workbench._pulse(store)["task"]
        self.assertEqual((task["round"], task["sent_at"], task["heard_at"]), (12, None, None))
        self.assertTrue(task["name"])
        self.one(disp)
        pulse = workbench._pulse(store)
        self.assertEqual((pulse["task"]["sent_at"], pulse["task"]["heard_at"], pulse["heard_at"]), (self.now, None, heard))

    def test_lost_and_guessed_items_are_counted_apart(self) -> None:
        """没有回件的一件，有回件却没报用量、按最高暂记的一件，报得清楚的一件：两个数各是一，不互相算进去。"""
        store = self.book()
        self.assertEqual([app_ledger.account(store, each=False)["money"][k] for k in ("uncertain_items", "estimated_items")], [0, 0])
        disp = self.dispatcher(store, w.ApiWire(TimeoutError(), w.openai(GOOD, usage="null"), w.openai(GOOD)))
        for n in range(3):
            self.order(disp, f"tl_{n}")
            self.one(disp)
        states = [tuple(r) for r in store.conn.execute("SELECT accounting_state, cost_estimated FROM send_attempts ORDER BY rowid")]
        self.assertEqual(states, [("uncertain_charged", 0), ("settled", 1), ("settled", 0)])
        self.assertEqual([app_ledger.account(store, each=False)["money"][k] for k in ("uncertain_items", "estimated_items")], [1, 1])

    def test_what_was_signed_and_no_longer_holds(self) -> None:
        """签过以后调价：照型号说出来；改回来就没有了。没变的时候每秒来问，不重核。"""
        connections.set_rates(OPENAI, {"input": "2", "output": "8"})
        store = self.book()
        self.assertEqual(unanswered.changed(store), [])
        desk = workbench.Desk(workbench.Shelf(self.root))
        with mock.patch.object(unanswered, "changed", wraps=unanswered.changed) as asked:
            self.assertEqual([desk._changes(store) for _ in range(3)], [[]] * 3)
            self.assertEqual(asked.call_count, 1)
            connections.set_rates(OPENAI, {"input": "3", "output": "8.125"})
            (row,) = desk._changes(store)
            self.assertEqual(row["model"], OPENAI)
            self.assertIn("输入价从 2 变成 3", "".join(row["words"]))
            connections.set_rates(OPENAI, {"input": "2", "output": "8"})
            self.assertEqual(desk._changes(store), [])


class WhyItCannotBeGuarded(Guarded):
    def blocks(self, made: dict) -> list[dict]:
        """每一条都要齐，次序、整句话和 why_not 一条对一条。"""
        for one in made["blocks"]:
            self.assertEqual(set(one), {"kind", "model", "lacking", "words", "fix"})
        self.assertEqual([one["words"] for one in made["blocks"]], made["why_not"])
        return [(one["kind"], one["model"], one["lacking"], one["fix"]) for one in made["blocks"]]

    def test_each_kind_says_which_model_and_where_to_mend_it(self) -> None:
        plan = plans.make({"default": ANTHROPIC})
        two = plans.make({"default": ANTHROPIC, "processes": {"translate": SONNET}})
        gap = {k: v for k, v in PRICE.items() if k not in ("cache_read", "cache_write_1h")}
        tier = {**PRICE, "tiers": [{"above": 200_000, **PRICE}]}
        for name, given, rates, want in (
                ("没选服务", None, lambda ref: PRICE, [("no_service", None, [], None)]),
                ("不支持", plans.make({"default": OPENAI}), lambda ref: PRICE, [("unsupported", OPENAI, [], "model")]),
                ("缺两档", plan, lambda ref: gap, [("missing_price", ANTHROPIC, ["cache_read", "cache_write_1h"], "price")]),
                ("一档都没填", plan, lambda ref: None, [("missing_price", ANTHROPIC, list(mg.PRICES), "price")]),
                ("过期", plan, lambda ref: {**PRICE, "expires": "2020-01-01"}, [("expired_price", ANTHROPIC, [], "price")]),
                ("分档", plan, lambda ref: tier, [("tiered", ANTHROPIC, [], "price")]),
                ("两种币", two, lambda ref: {**PRICE, "currency": "CNY" if ref == SONNET else "USD"}, [("currency", None, [], "price")]),
                ("没有阻碍", plan, lambda ref: PRICE, [])):
            with self.subTest(name):
                made = mg.eligible(given, rates=rates)
                self.assertEqual((self.blocks(made), made["can"]), (want, not want))

    def test_what_was_already_spent_can_block_too(self) -> None:
        store, plan = self.book("既往", default=ANTHROPIC), plans.make({"default": ANTHROPIC})
        fact, other = plan["services"][ANTHROPIC], plans.make({"default": SONNET})["services"][SONNET]
        lock = {"hold_nano": 1, "input_bound": 9, "output_bound": 9, "rates": mg.locked(PRICE)}
        used = {k: 0 for k in mg.PRICES} | {"input": 3}
        for name, item, want in (
                ("没填那个型号的价", mg.Item("a", SONNET, "uncertain_charged", 100, other, None, None, None), ("past", SONNET, list(mg.PRICES), "price")),
                ("说不清是哪家办的", mg.Item("a", ANTHROPIC, "uncertain_charged", 100, None, None, None, None), ("past", None, [], None)),
                ("计费方式不一样", mg.Item("a", ANTHROPIC, "settled", 3, fact, used, None, lock, odd=["服务档是 priority"]), ("odd", None, [], None)),
                ("数大得不像真的", mg.Item("a", ANTHROPIC, "uncertain_charged", 3, fact, None, None, {**lock, "hold_nano": mg.MOST + 1}), ("too_big", None, [], None))):
            with self.subTest(name):
                made = mg.eligible(plan, store, rates=lambda ref: PRICE if ref == ANTHROPIC else None, items=[item])
                self.assertEqual((self.blocks(made), made["can"]), ([want], False))
        with mock.patch.object(deepseek, "broken_ceiling", return_value=True):
            self.assertEqual(self.blocks(mg.eligible(plan, store, items=[])), [("ceiling", None, [], None)])

    def test_the_sheet_carries_the_same_list(self) -> None:
        """单子上的那一格也是一条对一条；要重签的并成一句，修复入口不丢。"""
        store, _, _ = self.open(cap=9 * HOLD)
        plan = plans.current(store)
        self.assertEqual(self.blocks(mg.propose(store, plan)["view"]), [])
        self.assertEqual(self.blocks(mg.propose(store, plan, {"on": True, "cap": ""})["view"]), [("amount", None, [], None)])
        self.assertEqual(self.blocks(mg.propose(store, plan, rates=lambda ref: {**PRICE, "input": "6"})["view"]), [("resign", None, [], None)])
        gap = {**PRICE, "cache_read": None}
        shown = mg.propose(store, plan, rates=lambda ref: gap)["view"]
        self.assertEqual((shown["resign"], self.blocks(shown)), (True, [("missing_price", ANTHROPIC, ["cache_read"], "price")]))
        off = mg.propose(self.book("没开过", default=ANTHROPIC), plan, rates=lambda ref: gap)["view"]  # 没开的也说得出为什么开不了
        self.assertEqual((off["on"], off["can"], self.blocks(off)), (False, False, [("missing_price", ANTHROPIC, ["cache_read"], "price")]))

    def test_a_new_price_under_the_guard_is_said_before_the_next_send(self) -> None:
        store, _, _ = self.open(cap=9 * HOLD)
        self.assertEqual(unanswered.changed(store), [])
        connections.set_rates(ANTHROPIC, {**PRICE, "input": "6"})
        ((model, words),) = [(x["model"], x["words"]) for x in unanswered.changed(store)]
        self.assertEqual(model, ANTHROPIC)
        self.assertIn("和你签金额保护时的不一样了", "".join(words))


if __name__ == "__main__":
    unittest.main()
