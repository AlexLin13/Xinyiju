"""Token 的估和账。预期全是手算写死的数；账用手写 SQL 插进临时库，不办书。"""

from __future__ import annotations

import json
import unittest

from tests.helpers import make_temp_dir, own_settings, rmtree_safe
from types import SimpleNamespace
from unittest import mock

from xinyiju import app_ledger, plan, pricing, tokens
from xinyiju.storage import BookStore

PLAN = {"default": "c/big", "processes": {"translate": "c/tr"}, "second": "c/strong", "services": {
    "c/big": {"image_tokens": 4784, "max_output_tokens": 64000}, "c/tr": {}, "c/strong": {"image_tokens": 100}}}
RATES = {"input": "3", "output": "15", "cache_read": "0.3", "cache_write": "3.75"}


def used(i: int, r: int, w: int, o: int, reasoning: int = 0, rates: dict | None = None) -> dict:
    return {"input": i, "cache_read": r, "cache_write": w, "output": o, "reasoning": reasoning, "total": i + r + w + o,
            "来源": "供应商回件", "原始": {}, "费率": rates}


class TestShortAndEstimate(unittest.TestCase):
    def test_short(self) -> None:
        """常规读数和网页同一套：不是整整好的加“约”，舍入会跨到下一档的写 <1M，不写成 1M；空的是未知，不是零。"""
        cases = {0: "0", 999: "999", 1000: "1K", 1005: "约1.01K", 1240: "1.24K", 85_317: "约85.32K", 999_994: "约999.99K", 999_995: "<1M", 999_999: "<1M",
                 1_000_000: "1M", 1_000_001: "约1M", 1_234_567: "约1.23M", 1_500_000_000: "1,500M", None: "未知"}
        self.assertEqual({n: tokens.short(n) for n in cases}, cases)
        inside = {-1500: "-1.5K", -85_317: "约-85.32K", -999_999: "约-1M", 999.6: "1K", 0.4: "0", -0.4: "0", 85_316.7: "约85.32K"}  # 估算里会有小数，超出时会有负数：不许抛错
        self.assertEqual({n: tokens.short(n) for n in inside}, inside)
        for bad in (True, float("nan"), float("inf")):
            self.assertRaises(ValueError, tokens.short, bad)
        self.assertEqual([tokens.span(*x) for x in ((165_911, 183_246), (2000, 2000), (1000, 85_317), (85_317, 1_000_000))],
                         ["约165.91K–183.25K", "2K", "1K–约85.32K", "约85.32K–1M"])

    def test_the_words_and_the_caps_of_a_token_book(self) -> None:
        """要核对的写带千分位的原整数，估的写短写法；上限收的和网页一样，写错的、换算不成整数的一律不收，不替读者四舍五入。"""
        self.assertEqual([pricing.TOKEN.words(n) for n in (0, 999, 85_317, 999_999)], ["0 Token", "999 Token", "85,317 Token", "999,999 Token"])
        self.assertEqual([pricing.TOKEN.rough(n) for n in (999, 85_317, 999_999)], ["999 Token", "约85.32K Token", "<1M Token"])
        good = {"85317": 85_317, "1,000,000": 1_000_000, "1，000，000": 1_000_000, "800K": 800_000, "1.5m": 1_500_000, "80万": 800_000, "1.2345万": 12_345, "85.317K": 85_317, "1000000000000": 10**12, " 800K Token ": 800_000}
        self.assertEqual({x: pricing.TOKEN.micros(x) for x in good}, good)
        for bad in ("", "0", "0K", "1.5", "1.2345K", "10,00", "1,0000", "1,000,00", "-1", "1e6", "1K万", "٣", "1000000000001", "Token"):
            with self.subTest(bad), self.assertRaises(ValueError):
                pricing.TOKEN.micros(bad)
        self.assertEqual((pricing.FAKE.words(1500), pricing.FAKE.rough(1500), pricing.FAKE.micros("3")), ("1.5", "1.5", 3000))  # 样书的写法不变
        self.assertRaises(ValueError, pricing.FAKE.micros, "3K")

    def test_the_whole_book_rides_along_only_up_to_66_pages(self) -> None:
        """写导读：材料 8000、回件 2000。900×66＝59400 不超过 60000，带全书；67 页 60300，不带。最高：(4×材料＋2048＋8192)×3。"""
        at66, at67 = (tokens.estimate({"写导读": 1}, PLAN, n) for n in (66, 67))
        self.assertEqual((at66["预计"], at67["预计"]), (8000 + 59400 + 2000, 10000))
        self.assertEqual((at66["最高"], at67["最高"]), ((269600 + 2048 + 8192) * 3, (32000 + 2048 + 8192) * 3))

    def test_pictures_processes_and_second_model(self) -> None:
        got = tokens.estimate({"照录": 2, "翻译": 1, "更强型号再看": 1, "对校": 0}, PLAN, 10)
        self.assertEqual(got["分项"], [
            # (4784＋1500)×2 进，1500×2 出；最高每次 4784＋6000＋2048＋16384＝29216，×3 次×2 件
            {"工序": "transcribe", "型号引用": "c/big", "件数": 2, "预计输入": 12568, "预计输出": 3000, "最高": 175296},
            # 翻译 3500 字：输出封顶 max(16384, 2048＋10×150＋3500×2)＝16384；最高 (14000＋2048＋16384)×3
            {"工序": "translate", "型号引用": "c/tr", "件数": 1, "预计输入": 3500, "预计输出": 2500, "最高": 97296},
            # 四张图各 100；复看封顶 max(8192, 2048＋5000)＝8192；最高 (400＋12000＋2048＋8192)×3
            {"工序": "reading_review", "型号引用": "c/strong", "件数": 1, "预计输入": 3400, "预计输出": 600, "最高": 67920}])
        self.assertEqual((got["预计"], got["单件最大"], got["words"]), (25568, 32432, []))
        self.assertIn("暂按每张 4784", tokens.estimate({"照录": 1}, {"default": "x/y"}, 1)["words"][0])
        # 对校分两步，件数里都算着：封顶照第二步的 8192，不是第一步那句话的 1024。(9568＋8000＋2048＋8192)×3
        self.assertEqual(tokens.estimate({"对校": 1}, PLAN, 1)["最高"], 83424)
        # 通读两份合带一遍 10 页译稿：每份材料 1000＋900×5、回件 2500＋300×5
        read = tokens.estimate({"通读": 2}, PLAN, 10)["分项"][0]
        self.assertEqual((read["预计输入"], read["预计输出"]), (11000, 8000))

    def test_real_length_replaces_the_per_page_figure(self) -> None:
        """10 页、原文 24000 个 Token、48000 字：每页 2400。"""
        def row(counts: dict, **given) -> tuple[int, int]:
            got = tokens.estimate(counts, PLAN, 10, **given)["分项"][0]
            return got["预计输入"], got["预计输出"]

        given = {"whole": 24_000, "whole_chars": 48_000}
        self.assertEqual(row({"通书": 1}, **given), (2000 + 24_000 + 2400, 2000 + 300))
        self.assertEqual(row({"注释统筹": 1}, **given), (6000 + 13_333, 2500 + 1200))
        self.assertEqual(row({"通读": 2}, **given), (2 * (1000 + 13_200), 2 * (2500 + 1500)))
        # 10 批，每批 2400：翻译 3500－1200＋2400，回件照原文加倍；校对 5000 里两份字
        self.assertEqual(row({"翻译": 10}, **given), (10 * 4700, 10 * 5000))
        self.assertEqual(row({"译文校对": 10}, **given), (10 * 7400, 10 * 400))
        # 每页 2400 比 900 多 1500：对校材料加上；照录回件照比例
        self.assertEqual(row({"对校": 1}, **given), (4784 * 2 + 3500, 300))
        self.assertEqual(row({"照录": 1}, **given), (4784 + 1500, 4000))
        self.assertEqual(row({"照录": 1}, whole=1000), (4784 + 1500, 1500))  # 疏书按页的几件不往下调

    def test_guide_carries_the_book_by_translated_length(self) -> None:
        """译文约是原文字数的一半：119,998、120,000 字带全书，120,002 字（译文 60001）不带；和页数无关。"""
        got = [tokens.estimate({"写导读": 1}, PLAN, 300, whole=1, whole_chars=n)["预计"] - 10_000
               for n in (119_998, 120_000, 120_002)]
        self.assertEqual(got, [59_999, 60_000, 0])

    def test_the_largest_send(self) -> None:
        asked = []
        got = tokens.estimate({"照录": 1}, PLAN, 1, largest_bound=lambda fact, process: asked.append(process) or 999_999)
        self.assertEqual((got["单件最大"], asked, got["最高"]), (999_999, ["transcribe"], 87_648))

    def test_suggested_cap_holds_the_margin_and_the_orders_in_flight(self) -> None:
        self.assertEqual(tokens.suggest_cap(1000, {"预计": 1_000_000}, 50_000), 1_510_000)  # 1000＋150 万，凑到整万
        self.assertEqual(tokens.suggest_cap(1000, 100_000, 50_000), 310_000)  # 1000＋10 万＋4×5 万
        self.assertEqual(tokens.suggest_cap(0, 0, 0), 0)

    def test_money_already_spent_keeps_the_currency_it_was_priced_in(self) -> None:
        """价是人民币的不许写成美元；两种币各说各的，不加在一起。"""
        def item(rates: dict | None) -> dict:
            return {"input": 1_000_000, "cache_read": 0, "cache_write": 0, "output": 100_000, "rates": rates, "charged": 1_100_000}

        yuan, dollar = {"input": "28", "output": "140", "currency": "CNY"}, {"input": "4", "output": "20"}
        got = tokens.dollars([item(yuan)])
        self.assertEqual((got["words"], got["usd"], got["known"]), ("约 ¥42.00", None, True))
        self.assertEqual(tokens.dollars([item(yuan), item(dollar)])["words"], "约 ¥42.00，另加 $6.00")
        self.assertEqual(tokens.dollars([item(yuan), item(None)])["words"], "至少约 ¥42.00，另有 1 件没填费率")
        self.assertEqual(tokens.dollars([item(None)])["known"], False)

    def test_an_unanswered_piece_does_not_eat_up_what_is_still_to_do(self) -> None:
        """没有回音的占着最高的数，那不是会用掉的数：照平均一件减，不许把“还要多少”减成零。减没了的说不准，不写零。"""
        def more(used: int, held: int) -> int | None:
            store = SimpleNamespace(conn=mock.Mock(**{"execute.return_value.fetchone.return_value": (held,)}))
            signed = {"预计": 100_000, "件数": {"翻译": 6, "写注": 4}}, 1_000
            with mock.patch.object(plan, "standing_estimate", return_value=signed), \
                    mock.patch.object(tokens, "sums", return_value={"used": used, "estimated": 0, "in_flight": 0, "uncertain": held * 90_000}):
                return plan.expect_more(store)

        self.assertEqual(more(41_000, 0), 60_000)
        self.assertEqual(more(41_000, 1), 50_000)
        self.assertIsNone(more(101_000, 0))

    def test_expected_dollars_use_current_rates(self) -> None:
        parts = [{"型号引用": "a", "件数": 2, "预计输入": 1_000_000, "预计输出": 100_000},
                 {"型号引用": "b", "件数": 3, "预计输入": 5, "预计输出": 5}]
        got = tokens.dollars(parts, {"a": RATES}.get)
        self.assertEqual((got["usd"], got["unpriced"], got["words"]), ("4.5", 3, "至少约 $4.50，另有 3 件没填费率"))
        self.assertEqual(tokens.dollars(parts, None)["usd"], None)


class TestLedger(unittest.TestCase):
    def setUp(self) -> None:
        own_settings(self)
        root = make_temp_dir("tok_")
        self.addCleanup(rmtree_safe, root)
        self.store = BookStore.create_book(root / "b", book_id="b", title="账", selected_connector_name="api",
                                           selected_model="c/a", budget_limit_micros=100_000)
        self.addCleanup(self.store.close)
        self.n = 0

    def send(self, model: str, state: str, *, reserved: int = 5000, actual: int | None = None, usage: dict | None = None,
             estimated: int = 0, outcome: str = "processed", reason: str = "initial", process: str = "translate") -> None:
        self.n += 1
        order = f"o{self.n}"
        raw = None if usage is None else json.dumps({"usage": usage}, ensure_ascii=False)
        with self.store.immediate_transaction() as conn:
            conn.execute(
                "INSERT INTO work_orders (order_id, round_no, process_name, connector_name, model_name, target_units_json, "
                "remaining_units_json, max_cost_micros, status, created_at, updated_at) "
                "VALUES (?, 1, ?, 'api', ?, '[]', '[]', 0, 'completed', 0, 0)", (order, process, model))
            conn.execute(
                "INSERT INTO send_attempts (attempt_id, order_id, attempt_reason, sent_units_json, request_payload_json, "
                "connector_name, model_name, reserved_max_cost_micros, actual_cost_micros, cost_estimated, accounting_state, "
                "outcome, sent_at, raw_response_json) VALUES (?, ?, ?, '[]', '{}', 'api', ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"a{self.n}", order, reason, model, reserved, actual, estimated, state, outcome, self.n, raw))

    def test_true_zero_estimate_holds_and_parts_add_up_once(self) -> None:
        self.send("c/a", "settled", actual=1600, usage=used(1000, 200, 100, 300, reasoning=250, rates=RATES))
        self.send("c/a", "settled", actual=0, usage=used(0, 0, 0, 0))  # 真零
        self.send("c/a", "settled", actual=5000, estimated=1)  # 用量缺失，按最高暂记
        self.send("c/a", "uncertain_charged", outcome="uncertain", reserved=7000)  # 原来那次照占
        self.send("c/a", "reserved", outcome="in_flight", reserved=7000, reason="reissue")  # 补发另占一份
        self.send("c/b", "settled", actual=40, outcome="late_archived", usage=used(30, 0, 0, 10, rates={"input": "3"}))
        self.send("c/b", "settled", actual=900, reason="split")  # 结了却没有分项
        self.send("c/b", "released", outcome="not_accepted", actual=0)

        got = tokens.usage(self.store)
        self.assertEqual(got, {"unit": "Token", "used": 2540, "in_flight": 7000, "uncertain": 7000, "estimated": 5000,
                               "committed": 21540, "cap": 100_000, "left": 78_460})
        self.assertEqual(got["committed"], self.store.recompute_summary()["committed_micros"])

        view = tokens.detail(self.store)
        keys = ("calls", "input", "cache_read", "cache_write", "output", "reasoning", "total", "estimated",
                "estimated_tokens", "held", "unsplit")
        rows = {r["model"]: [r[k] for k in keys] for r in view["rows"]}
        self.assertEqual(rows, {"c/a": [5, 1000, 200, 100, 300, 250, 1600, 1, 5000, 14000, 0],
                                "c/b": [3, 30, 0, 0, 10, 0, 40, 0, 0, 0, 900]})
        self.assertEqual([view["total"][k] for k in keys], [8, 1030, 200, 100, 310, 250, 1640, 1, 5000, 14000, 900])
        self.assertEqual([view["rows"][0]["label"], view["rows"][0]["sources"]], ["翻译", ["供应商回件"]])
        self.assertIsNone(view["items"][2]["input"])  # 暂记的不拆成输入输出
        self.assertEqual([i["why"] for i in view["items"]][4], "补发")
        self.assertEqual(view["items"][5]["result"], "迟到的回件，已结")
        # 1000×3＋200×0.3＋100×3.75＋300×15＝7935，再加迟件的输入 30×3＝90（输出没费率），合 $0.008025；思考不另算
        money = tokens.dollars(view["items"])
        self.assertEqual((money["usd"], money["unpriced"], money["unknown"]), ("0.008025", 1, 4))
        self.assertEqual(view["usd"], "至少约 $0.0080，另有 1 件没填费率，4 件没有分项用量")
        # 现在的费率表怎么改，已经发生的件都照它自己记着的
        self.assertEqual(tokens.dollars(view["items"], lambda ref: {"input": "999", "output": "999"})["usd"], "0.008025")

    def test_the_reader_sees_four_piles_and_why_each_one_is_there(self) -> None:
        """320 万入、40 万出按每百万 4 和 20 美元是 20.80；同是 360 万，入出换个比例就是另一个数。"""
        rates = {"input": "4", "output": "20"}
        self.send("c/a", "settled", reserved=4_000_000, actual=3_600_000, usage=used(3_200_000, 0, 0, 400_000, rates=rates))
        self.assertEqual(app_ledger.account(self.store)["usd"], "约 $20.80")
        self.send("c/a", "settled", reserved=4_000_000, actual=3_600_000, usage=used(400_000, 0, 0, 3_200_000, rates=rates))
        self.assertEqual(tokens.dollars(tokens.listed(self.store))["usd"], "86.4")  # 20.80 + 65.60
        self.send("c/a", "settled", actual=5000, estimated=1, usage={"来源": "用量账据不可信（缺 output_tokens），先按最高记", "原始": {"input_tokens": 9}})
        self.send("c/a", "uncertain_charged", outcome="uncertain", reserved=7001)
        self.send("c/a", "reserved", outcome="in_flight", reserved=800)
        self.send("c/a", "settled", outcome="late_archived", reserved=6000, actual=77)
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET budget_limit_micros = 8000000")
            self.store._append_event(conn, order_id="o6", attempt_id="a6", event_type="late_response_archived",
                                     detail={"status": "ok", "old_cost_micros": 6000, "new_cost_micros": 77}, created_at=9.0)
        seen = app_ledger.account(self.store)
        self.assertEqual({k: seen[k] for k in ("unit", "cap", "used", "estimated", "in_flight", "uncertain", "committed", "left", "expect_unsent")},
                         {"unit": "Token", "cap": 8_000_000, "used": 7_200_077, "estimated": 5000, "in_flight": 800, "uncertain": 7001,
                          "committed": 7_212_878, "left": 787_122, "expect_unsent": None})
        self.assertEqual(sum(i["charged"] for i in seen["items"]), seen["committed"])  # 逐件加起来就是总数，不漏不重
        held, late = seen["items"][2], seen["items"][5]
        self.assertEqual((held["held_because"], held["raw_usage"], held["input"]), ("用量账据不可信（缺 output_tokens），先按最高记", {"input_tokens": 9}, None))
        self.assertEqual(late["corrections"], [{"at": 9.0, "from": 6000, "to": 77}])

    def test_empty_blank_and_wrong_books(self) -> None:
        self.assertEqual(tokens.usage(self.store)["committed"], 0)
        self.assertIsNone(tokens.density(self.store))  # 还没有应办页单、没抄出页
        self.assertEqual(tokens.detail(self.store)["usd"], "约 $0")
        self.send("c/a", "settled", actual=10, usage=used(4, 0, 0, 6, rates={"input": " ", "output": ""}))
        self.assertIsNone(tokens.detail(self.store)["usd"])
        self.send("c/a", "settled", actual=99, usage=used(1, 1, 1, 1))  # 分项对不上实记的数，不认
        self.assertEqual(tokens.detail(self.store)["total"]["unsplit"], 99)
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET selected_connector_name = 'fake_front'")
        self.assertRaises(ValueError, tokens.usage, self.store)


if __name__ == "__main__":
    unittest.main()
