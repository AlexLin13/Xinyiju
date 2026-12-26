"""估算和真实供料对一对：通读、导读按字数取全文的分界，和同页数疏密两本书实际发出的材料。量的是偏差，不改规则。"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from tests import h_long_book
from tests.h_long_book import LongBook
from xinyiju import deepseek, front_desk, n_flow, quote, tokens
from xinyiju.config import DEFAULT_CONFIG
from xinyiju.e_batch import plan_reading

PLAN = {"default": "c/a", "services": {}}


class TestTokensAgainstRealMaterial(LongBook):
    def material(self, mult: int) -> tuple[int, int]:
        """30 页的合成书办到正式报价前：(原文字数, 通书那一次实际发的材料约几个 Token)。"""
        self.setUp()
        with mock.patch.object(h_long_book, "_WORDS", h_long_book._WORDS * mult):
            self.long_book(30)
            front_desk.accept_start(self.store, self.to_start_offer()["token"])
            self.read()
            self.assertTrue(quote.name_book(self.store, self.disp))
        sent = self.store.conn.execute(
            "SELECT a.request_payload_json FROM send_attempts a JOIN work_orders o USING(order_id) "
            "WHERE o.process_name = 'overview'").fetchone()[0]
        payload = json.loads(sent)
        chars = sum(len(s["text"]) for s in quote.read_snapshot(self.store)["segments"])
        self.density = tokens.density(self.store)  # 从抄出来的页现算的每页 (Token, 字数)
        return chars, deepseek.fit_tokens(json.dumps([payload.get("units"), payload.get("step_context")], ensure_ascii=False))

    def test_boundaries_and_density(self) -> None:
        # 按译文字数：59999、60000 给全书、读一份；60001 不给、分两份
        for chars, whole, parts in ((59_999, True, 1), (60_000, True, 1), (60_001, False, 2)):
            text = SimpleNamespace(segments={"a": {"role": "正文"}, "b": {"role": "正文"}},
                                   words={"a": "字" * 30_000, "b": "字" * (chars - 30_000)}, aside=set())
            self.assertEqual(bool(n_flow._Text.whole(text, DEFAULT_CONFIG.whole_text_chars)), whole, chars)
            self.assertEqual(len(plan_reading([["a"], ["b"]], {"a": 30_000, "b": chars - 30_000},
                                              DEFAULT_CONFIG.read_through_chars)), parts, chars)
        # 估算按每页 900 个 Token 比同一个数，67 页起就不带全书；按每页约 450 字算，实际到 133 页还带
        self.assertEqual([tokens.estimate({"写导读": 1}, PLAN, n)["预计"] > 60_000 for n in (66, 67, 133)], [True, False, False])
        # 同样 30 页，估的一样，实际发的材料差出两倍多
        (sparse_chars, sparse), (dense_chars, dense) = self.material(1), self.material(4)
        estimated = tokens.estimate({"通书": 1}, PLAN, 30)["分项"][0]["预计输入"]
        self.assertEqual(estimated, 2000 + 900 * 30)
        self.assertGreater(dense_chars, 3 * sparse_chars)
        self.assertLess(sparse, estimated)
        self.assertGreater(dense, 2 * estimated)
        # 把抄出来的实际疏密传进去以后，密书通书的估数和实际相差不到两成
        per_token, per_char = self.density
        self.assertGreater(per_char, 4000)
        fixed = tokens.estimate({"通书": 1}, PLAN, 30, whole=per_token * 30, whole_chars=per_char * 30)["分项"][0]["预计输入"]
        self.assertLess(abs(dense - fixed), dense // 5)


if __name__ == "__main__":
    unittest.main()
