"""新连接走真的回环网络：四种写法各走一件到落账，断线和 503 保留占额。假钥匙，只连本机。"""

from __future__ import annotations

import json
import unittest

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from tests.offline_service import OfflineService
from xinyiju.api_connector import ApiConnector
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


class Loopback(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("loop_")
        self.addCleanup(rmtree_safe, self.root)

    def run_one(self, which: str, service: OfflineService, name: str) -> list[tuple]:
        suffix = "/v1beta" if which == "gemini" else "/v1"
        f = w.fact(which, base=service.url + suffix, host=f"127.0.0.1:{service.port}")
        link = ApiConnector(key=lambda _: Secret(w.FAKE_KEY), services=lambda _: {w.ref(f): f}, rates=lambda _: None, known=lambda _: None)
        store = BookStore.create_book(self.root / name, book_id="b", title="t", selected_connector_name="api",
                                      selected_model=w.ref(f), budget_limit_micros=10_000_000)
        self.addCleanup(store.close)
        link.bind_book(store)
        disp = BookDispatcher(store, ConnectorRegistry({"api": link}))
        self.addCleanup(disp.close)
        disp.create_work_order(order_id="tl_1", round_no=11, process_name="translate", max_cost_micros=100_000,
                               units=[WorkUnit("U0001", {"source_text": "First line."})])
        BookRunner(disp).run_until_idle()
        return [tuple(r) for r in store.conn.execute(
            "SELECT accounting_state, cost_estimated, outcome FROM send_attempts ORDER BY rowid")]

    def test_every_protocol_over_real_sockets(self) -> None:
        with OfflineService(log=self.root / "收到") as service:
            for which in ("anthropic", "openai", "gemini", "deepseek"):
                with self.subTest(which):
                    self.assertEqual(self.run_one(which, service, which), [("settled", 0, "processed")])
        logged = b"".join(p.read_bytes() for p in (self.root / "收到").iterdir())
        self.assertNotIn(w.FAKE_KEY.encode(), logged)
        self.assertEqual(len(service.received), 4)

    def test_dropped_and_503_are_sent_once_and_keep_the_reserve(self) -> None:
        for n, do in enumerate(("drop", "503")):
            with self.subTest(do), OfflineService(script=[do]) as service:
                rows = self.run_one("anthropic", service, f"书{n}")
                self.assertEqual((rows[0][0], len(service.received)), ("uncertain_charged", 1))


if __name__ == "__main__":
    unittest.main()
