"""连接表：预置、手填型号、地址校验、费率、坏文件、同时改。只写临时目录。"""

from __future__ import annotations

import os
import threading
import unittest
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import connections as c


class Table(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("conn_")
        self.addCleanup(rmtree_safe, self.root)
        patch = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_presets_hand_filled_models_and_rates(self) -> None:
        self.assertEqual([x["id"] for x in c.listed()], ["anthropic", "openai", "gemini", "deepseek"])
        self.assertFalse(c.home().exists())  # 只看不建
        mine = c.save("中转", "openai", " HTTPS://Relay.Example.invalid:443/v1/ ",
                      [{"name": "vendor/m", "sees_images": None, "context_tokens": "1000"}])
        fact = c.fact(f"{mine}/vendor/m")
        self.assertEqual((fact["base"], fact["host"], fact["model"], fact["context_tokens"], fact["max_output_tokens"], fact["basis"]),
                         ("https://relay.example.invalid/v1", "relay.example.invalid", "vendor/m", 1000, None, "你填的"))
        self.assertIsNone(c.fact(f"{mine}/nope"))
        self.assertIsNone(c.fact("nobody/x"))
        c.set_rates(f"{mine}/vendor/m", {"input": "1.5", "output": "", "cache_read": None})
        self.assertEqual(c.rates(f"{mine}/vendor/m"), {"input": "1.5"})
        told = {"input": "28", "currency": " cny ", "conditions": "单次不超过 20 万", "checked": "2026-12-25", "source": "服务商价目页"}
        c.set_rates(f"{mine}/vendor/m", told)
        self.assertEqual(c.rates(f"{mine}/vendor/m"), {**told, "currency": "CNY"})
        for bad in ({"input": "-1"}, {"input": 3}, {"input": "nan"}, {"price": "1"}, {"currency": "CNY"}, {"input": "1", "currency": "人民币"},
                    {"input": "1", "source": "两\n行"}):
            with self.assertRaises(c.ConnectionProblem):
                c.set_rates(f"{mine}/vendor/m", bad)
        with self.assertRaisesRegex(c.ConnectionProblem, "不能改"):
            c.save("中转", "openai", "https://other.example.invalid/v1", [], id=mine)
        c.remove(mine)
        self.assertIsNone(c.rates(f"{mine}/vendor/m"))
        self.assertNotEqual(c.save("又一条", "openai", "http://127.0.0.1:9/v1", []), mine)  # 号不回收
        # 官方的改型号表可以，没动过的型号保留依据；删掉是改回预置
        preset = c.OFFICIAL["anthropic"]
        c.save("A", "anthropic", preset["base"], [*preset["models"], {"name": "new-one", "sees_images": True}], id="anthropic")
        self.assertEqual(c.fact("anthropic/claude-opus-5-6")["basis"], preset["models"][0]["basis"])
        self.assertEqual(c.fact("anthropic/new-one")["basis"], "你填的")
        c.remove("anthropic")
        self.assertIsNone(c.fact("anthropic/new-one"))

    def test_addresses(self) -> None:
        for good in ("https://a.example.invalid", "http://localhost:8/v1", "http://127.0.0.1/x", "http://[::1]:9/v1"):
            self.assertTrue(c.normalize_base(good))
        for bad in ("http://a.example.invalid/v1", "ftp://a.invalid", "https://u:p@a.invalid", "https://@a.invalid",
                    "https://a.invalid/v1?k=1", "https://a.invalid/v1#x", "https://a.invalid/ v1", "https://a.invalid:x",
                    "https://", "a.invalid", None, "http://127.0.0.1.evil.invalid/v1"):
            with self.subTest(bad), self.assertRaises(c.ConnectionProblem):
                c.normalize_base(bad)

    def test_broken_file_is_said_and_left_alone(self) -> None:
        c.home().mkdir(parents=True)
        path = c.home() / c.FILE
        path.write_text("{半截", encoding="utf-8")
        for act in (c.listed, lambda: c.save("x", "openai", "https://a.invalid", [])):
            with self.assertRaisesRegex(c.ConnectionProblem, "读不出来"):
                act()
        self.assertEqual(path.read_text(encoding="utf-8"), "{半截")

    def test_saving_at_the_same_time_loses_nothing(self) -> None:
        threads = [threading.Thread(target=c.save, args=(f"n{n}", "openai", "https://a.invalid", [])) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(c.listed()), 4 + 8)
        self.assertEqual(sorted(p.name for p in c.home().iterdir()), sorted([c.FILE, c.LOCK]))


if __name__ == "__main__":
    unittest.main()
