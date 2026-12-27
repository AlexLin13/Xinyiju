"""账怎么说：历史没价的补算、授权用完停下再续、几种币、装不下。数是照两册读者实测的样子自造的，不是真回执。

一本：前 13 件发出时没有填价，合起来约 0.6038 美元。另一本：160 万授权用到 1,574,622 停下，加到 268 万接着办。
"""

from __future__ import annotations

import json
import unittest

from tests import api_wires as w
from tests import money_by_hand as hand
from tests.money_books import HOLD, PRICE, SONNET, Guarded, ok
from tests.test_dispatch.test_token_gate import ANTHROPIC, GOOD, OPENAI
from xinyiju import app_ledger, commission as cm, connections, money_guard as mg, tokens
from xinyiju import d_draft as d
from xinyiju import plan as plans
from xinyiju.registry import WorkUnit

LONG = [WorkUnit("U0001", {"source_text": "a" * 6000}), WorkUnit("U0002", {"source_text": "b" * 6000})]  # 输入上界放得下近一万个 Token 的实报


class Accounts(Guarded):
    def money(self, store) -> dict:
        return app_ledger.account(store, each=False)["money"]

    def test_thirteen_sent_before_any_price(self) -> None:
        connections.set_rates(ANTHROPIC, None)
        sizes = [(9_688, 384)] * 12 + [(9_694, 392)]  # 合计输入 125,950、输出 5,000：×4 ＋ ×20 ＝ 0.6038
        store = self.book(default=ANTHROPIC)
        wire = w.ApiWire(*(ok(input_tokens=i, output_tokens=o) for i, o in sizes), answer=lambda body: ok())
        disp = self.dispatcher(store, wire)
        for n in range(15):
            self.order(disp, f"tl_{n:02}", units=LONG)
        for _ in sizes:
            self.one(disp)
        seen = self.money(store)
        self.assertEqual((seen["known"], seen["unpriced"], seen["currencies"]), (False, 13, {}))  # 不知道就是不知道，不写成零
        before = [tuple(r) for r in store.conn.execute("SELECT * FROM send_attempts ORDER BY rowid")]
        connections.set_rates(ANTHROPIC, PRICE)
        usd = self.money(store)["currencies"]["USD"]
        self.assertEqual((usd["recorded"], usd["backfilled"], usd["held"]), ("0", "0.6038", "0"))
        self.assertEqual([tuple(r) for r in store.conn.execute("SELECT * FROM send_attempts ORDER BY rowid")], before)
        self.one(disp)
        self.one(disp)
        seen = self.money(store)
        self.assertEqual((seen["known"], seen["currencies"]["USD"]["recorded"], seen["currencies"]["USD"]["backfilled"]), (True, "0.016", "0.6038"))
        self.assertIn("不是账单实扣", seen["words"])
        self.assertIn("13 件没填费率", app_ledger.account(store)["words"][-1])  # 逐件明细仍照发出时记的说
        connections.set_rates(ANTHROPIC, {**PRICE, "input": "8", "output": "40"})
        usd = self.money(store)["currencies"]["USD"]
        self.assertEqual((usd["recorded"], usd["backfilled"]), ("0.016", "1.2076"))  # 换价只动补算的那一栏

    def test_stopped_at_the_token_cap_and_gone_on(self) -> None:
        store = self.book(default=ANTHROPIC, cap=1_600_000)
        wire = w.ApiWire(ok(), answer=lambda body: ok())
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        self.one(disp)
        raw = json.loads(store.conn.execute("SELECT raw_response_json FROM send_attempts").fetchone()[0])  # 合成：这一件当成先前办掉的全部
        put, out = 1_514_622, 60_000
        raw["usage"].update(input=put, output=out, total=put + out)
        raw["usage"]["原始"].update(input_tokens=put, output_tokens=out)
        store.conn.execute("UPDATE send_attempts SET raw_response_json = ?, actual_cost_micros = ?, reserved_max_cost_micros = ?", (json.dumps(raw), put + out, put + out))
        self.order(disp, "tl_2")
        self.assertIsNone(self.one(disp))
        seen = app_ledger.account(store, each=False)
        self.assertEqual((seen["committed"], seen["next"]["tokens"], seen["stop"]["kind"], seen["stop"]["short_tokens"]), (1_574_622, 36_903, "token", 1_574_622 + 36_903 - 1_600_000))
        self.assertEqual((seen["stop"]["can_continue"], seen["stop"]["resign"], "1,611,525" in seen["stop"]["needs"][0]), (False, True, True))
        self.assertIn("翻译 1", seen["stop"]["done"])
        self.assertEqual(seen["money"]["currencies"]["USD"]["recorded"], "7.258488")
        self.grant(store, plans.current(store), 2_680_000)
        disp.resume_book()
        self.one(disp)
        self.assertEqual([r[0] for r in store.conn.execute("SELECT order_id FROM send_attempts ORDER BY rowid")], ["tl_1", "tl_2"])  # 办过的不重发
        self.assertEqual((len(wire.sent), app_ledger.account(store)["stop"]["kind"]), (2, ""))

    def test_two_currencies_and_a_missing_price(self) -> None:
        connections.set_rates(OPENAI, {"input": "7", "output": "0", "cache_read": "1", "currency": "CNY", "source": "合成：写明输出不收钱"})
        gemini = "gemini/gemini-3-flash-preview"
        store = self.book(default=ANTHROPIC, processes={"copyedit": OPENAI, "naming": gemini})
        wire = w.ApiWire(ok(), w.openai('{"doubts": []}'), TimeoutError())
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        self.one(disp)
        self.order(disp, "ce_1", "copyedit", 12, [WorkUnit("U0001", {"source_text": "a", "translation": "甲"})])
        self.one(disp)
        seen = self.money(store)["currencies"]
        self.assertEqual((seen["USD"]["recorded"], seen["CNY"]["recorded"]), ("0.008", "0.00064"))  # 90×7 ＋ 10×1；写成零的价是零，不是没填
        self.order(disp, "tl_2", round_no=13)
        self.one(disp)
        seen = self.money(store)
        self.assertEqual((seen["no_split"], seen["currencies"]["USD"]["held"]), (1, hand_text(hand.up(sum(hand.bounds(wire.sent[2])), "20", "1.1"))))
        self.assertEqual(tokens.dollars([])["words"], "约 $0")

    def signed_for(self, store, *refs: str) -> None:
        """点过头的单子：往下每个型号一件，各一百万输入。"""
        rows = [{"工序": "translate" if n == 0 else "copyedit", "型号引用": r, "件数": 1, **{side + k: 10**6 * (k == "输入") for side in ("低", "高", "预计") for k in ("输入", "输出")}} for n, r in enumerate(refs)]
        with d.writing(store) as writer:
            cm.grant(writer, {**cm.current(store), "basis": {"单子": "正式报价", "已花": cm.committed_micros(store), "预计": {
                "件数": {"翻译": len(refs)}, "低": 10**6 * len(refs), "高": 10**6 * len(refs), "预计": 10**6 * len(refs), "分项": rows, "单件最大": 40_000}}})

    def test_what_is_still_to_come(self) -> None:
        """往下的钱照现在的派单和价；要用的币没花过也摆；有没定价的件，累计写明不含它们；算不出就给空和原因。"""
        connections.set_rates(SONNET, {**PRICE, "input": "2", "output": "10"})
        connections.set_rates(OPENAI, {"input": "7", "output": "70", "currency": "CNY"})
        store = self.book(default=ANTHROPIC)
        self.signed_for(store, ANTHROPIC, OPENAI)
        self.grant_plan(store, {"default": SONNET, "processes": {"copyedit": OPENAI}})  # 换过服务：预计的件不变，价照新派的
        seen = self.money(store)["currencies"]
        self.assertEqual({k: (v["expect"], v["total_partial"]) for k, v in seen.items()}, {"USD": (["2", "2"], False), "CNY": (["7", "7"], False)})
        connections.set_rates(OPENAI, None)
        seen = self.money(store)
        self.assertEqual((seen["currencies"]["USD"]["expect"], "没填 " + OPENAI in seen["expect_why"]), (None, True))

        connections.set_rates(OPENAI, None)
        store = self.book("有一件没价", default=OPENAI)
        disp = self.dispatcher(store, w.ApiWire(w.openai(GOOD)))
        self.order(disp)
        self.one(disp)
        self.grant(store, plans.make({"default": ANTHROPIC, "processes": {}}))
        self.signed_for(store, ANTHROPIC)
        seen = self.money(store)
        self.assertEqual((seen["currencies"]["USD"]["total"], seen["currencies"]["USD"]["total_partial"], seen["partial_words"]), (["4", "4"], True, "不含没有费率的 1 件，实际会更多"))
        self.assertIn(seen["partial_words"], seen["words"])

    def grant_plan(self, store, plan: dict) -> None:
        now = cm.current(store)
        with d.writing(store) as writer:
            cm.grant(writer, {**now, "choices": {**now["choices"], cm.SERVICE: plans.make(plan)}})

    def test_both_places_say_the_same(self) -> None:
        """计费方式不一样的、没写推理地点的：费用区、保护那一格、逐件折算是一个数，说不准的写明几件。"""
        for name, over, want, odd in (("服务档", {"service_tier": "priority"}, HOLD, 1), ("没写地点", {"inference_geo": ...}, 8_800_000, 0), ("在美国", {"inference_geo": "us"}, 8_800_000, 0)):
            with self.subTest(name):
                store, wire, disp = self.open(name, cap=9 * HOLD, script=(ok(**over),))
                self.one(disp)
                seen, guard = app_ledger.account(store), mg.offer(store)["view"]
                self.assertEqual((seen["money"]["currencies"]["USD"]["recorded"], guard["spent"]), (mg.text(want),) * 2)
                self.assertEqual((seen["money"]["odd"], guard["odd"], seen["money"]["known"], "按能确定的最高数" in seen["money"]["words"], "按能确定的最高数" in guard["words"]), (odd, odd, not odd, bool(odd), bool(odd)))
                self.assertEqual("不准确" in "".join(seen["words"]), bool(odd))  # 逐件折算那句也写明
                if not odd:
                    self.assertEqual(tokens.dollars(seen["items"])["usd"], "0.0088")

    def test_no_amount_of_money_makes_it_fit(self) -> None:
        store = self.book(default=ANTHROPIC)
        disp = self.dispatcher(store, w.ApiWire())
        self.keys.clear()
        self.order(disp)
        self.assertIsNone(self.one(disp))
        stop = app_ledger.account(store, each=False)["stop"]
        self.assertEqual((stop["kind"], stop["short_tokens"], stop["short_money"], "提高上限没有用" in "".join(stop["needs"])), ("capacity", None, None, True))


def hand_text(nano: int) -> str:
    return str(nano / 10**9)


if __name__ == "__main__":
    unittest.main()
