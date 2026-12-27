"""连接表里的批处理资料：预置、先前的表、进书快照和比对。只写临时目录。"""

from __future__ import annotations

import json
import os
import unittest
from typing import Any
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import connections as c

BASE = "https://relay.example.invalid/v1"
FULL = {"can": True, "max_items": 100, "max_bytes": 1000, "wait_hours": 24, "with_cache": True,
        "max_batches": 10, "queue_tokens": 5000, "queue_items": 200, "keep_days": 29}
PRICE = {"input": "2", "output": "10", "batch": {"input": "1", "output": "5", "with_cache": True}}


class BatchFacts(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("conn_")
        self.addCleanup(rmtree_safe, self.root)
        patch = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        patch.start()
        self.addCleanup(patch.stop)

    def mine(self, batch: dict[str, Any] | None = None) -> str:
        cid = c.save("中转", "openai", BASE, [{"name": "m", "batch": FULL if batch is None else batch}])
        return f"{cid}/m"

    def test_presets_say_only_what_the_official_pages_say(self) -> None:
        blank = dict.fromkeys(c.BATCH_KEYS)
        for ref, told in (
            ("anthropic/claude-sonnet-5-6", {"can": True, "max_items": 100_000, "max_bytes": 256_000_000, "wait_hours": 24, "with_cache": True,
                                             "queue_items": 200_000, "keep_days": 29}),
            ("openai/gpt-5.4-2026-03-05", {"can": True, "max_items": 50_000, "max_bytes": 200_000_000, "wait_hours": 24, "keep_days": 30, "queue_tokens": 3_000_000}),
            ("openai/gpt-5.4-mini-2026-03-17", {"can": True, "max_items": 50_000, "max_bytes": 200_000_000, "wait_hours": 24, "keep_days": 30, "queue_tokens": 20_000_000}),
            ("gemini/gemini-3.1-pro-preview", {"can": True, "max_bytes": 2_000_000_000, "wait_hours": 48, "max_batches": 100, "queue_tokens": 5_000_000}),
            ("gemini/gemini-3-flash-preview", {"can": True, "max_bytes": 2_000_000_000, "wait_hours": 48, "max_batches": 100, "queue_tokens": 3_000_000}),
            ("deepseek/deepseek-flash", {}),
        ):
            with self.subTest(ref):
                note = c.snapshot(ref)
                self.assertEqual(note["batch"], {**blank, **told})
                self.assertEqual("2026-12-27" in note["basis"], bool(told))

    def test_a_table_written_before_the_new_items_still_reads(self) -> None:
        old = {k: FULL[k] for k in ("can", "max_items", "max_bytes", "wait_hours", "with_cache")}
        model = {"name": "m", "sees_images": None, "context_tokens": None, "max_output_tokens": None, "image_tokens": None,
                 "basis": "你填的", "batch": old, "from": {"batch": "reader"}}
        table = {"version": 2, "next": 2, "rates": {}, "connections": {"openai-1": {"label": "旧", "protocol": "openai", "base": BASE, "models": [model]}}}
        c.home().mkdir(parents=True)
        (c.home() / c.FILE).write_text(json.dumps(table), encoding="utf-8")
        self.assertEqual(c.snapshot("openai-1/m")["batch"], {**old, **dict.fromkeys(c.BATCH_ADDED)})

    def test_the_reader_can_change_the_queue_and_keeping_days(self) -> None:
        preset = c.OFFICIAL["anthropic"]
        first = preset["models"][0]
        batch = {**c.snapshot(f"anthropic/{first['name']}")["batch"], "queue_tokens": 9, "queue_items": 8, "keep_days": 7}
        c.save("A", "anthropic", preset["base"], [{**first, "batch": batch}], id="anthropic")
        self.assertEqual(c.snapshot(f"anthropic/{first['name']}")["batch"], batch)
        for bad in ({"keep_days": 0}, {"queue_tokens": "9"}, {"max_batches": True}, {"can": False, "keep_days": 1}):
            with self.subTest(bad), self.assertRaises(c.ConnectionProblem):
                self.mine(bad)

    def test_every_preset_that_can_go_by_batch_has_a_queue_quota(self) -> None:
        """标了可走批处理的，排队额度必须有数；还空着的每一项，依据里都写明是页上没写，不让人以为是没有限制。"""
        for preset in c.OFFICIAL.values():
            for model in preset["models"]:
                batch, blank = model["batch"], [k for k in c.BATCH_KEYS if model["batch"][k] is None]
                if batch["can"]:
                    with self.subTest(model["name"]):
                        self.assertTrue(batch["queue_tokens"] or batch["queue_items"])
                        told = model["basis"].partition("页上没写")[2].partition("；")[0]
                        self.assertEqual(told.split("、"), [c.BATCH_WORDS[k] for k in blank])
        flash = next(m for m in c.OFFICIAL["gemini"]["models"] if m["name"] == "gemini-3-flash-preview")
        self.assertIn("没有列这个型号", flash["basis"])

    def test_only_tighter_limits_stop_new_pieces(self) -> None:
        ref = self.mine()
        signed = c.snapshot(ref)

        def after(**change: Any) -> list[str]:
            c.save("中转", "openai", BASE, [{"name": "m", "batch": {**FULL, **change}}], id=c.split_ref(ref)[0])
            return [x["field"] for x in c.changes(signed, c.snapshot(ref))]

        for key in ("max_items", "max_bytes", "wait_hours", "max_batches"):
            with self.subTest(key):
                self.assertEqual(after(**{key: FULL[key] - 1}), [f"batch.{key}"])
                self.assertEqual(after(**{key: None}), [f"batch.{key}"])
                self.assertEqual(after(**{key: FULL[key] + 1}), [])
        self.assertEqual(after(with_cache=None), ["batch.with_cache"])
        self.assertEqual(after(can=None), ["batch.can"])
        self.assertEqual(after(keep_days=1, queue_tokens=1, queue_items=None), [])

    def test_filling_in_for_the_first_time_stops_nothing(self) -> None:
        ref = self.mine({})
        signed = c.snapshot(ref)
        for key in c.BATCH_ADDED:  # 先前签的书里连这几项都没有
            del signed["batch"][key]
        self.mine_again(ref, FULL)
        self.assertEqual(c.changes(signed, c.snapshot(ref)), [])

    def mine_again(self, ref: str, batch: dict[str, Any]) -> None:
        c.save("中转", "openai", BASE, [{"name": "m", "batch": batch}], id=c.split_ref(ref)[0])

    def test_a_changed_batch_price_stops_new_pieces(self) -> None:
        ref = self.mine()
        c.set_rates(ref, PRICE)
        signed = c.snapshot(ref)
        c.set_rates(ref, {**PRICE, "batch": {**PRICE["batch"], "input": "1.50"}})
        self.assertEqual([x["field"] for x in c.changes(signed, c.snapshot(ref))], ["batch.input"])
        c.set_rates(ref, {**PRICE, "batch": {**PRICE["batch"], "input": "1.0"}})
        self.assertEqual(c.changes(signed, c.snapshot(ref)), [])


if __name__ == "__main__":
    unittest.main()
