"""开着金额保护的书怎样搭：共用，不含用例。钱的手算在 tests/money_by_hand。"""

from __future__ import annotations

from typing import Any

from tests import api_wires as w
from tests import money_by_hand as hand
from tests.test_dispatch.test_token_gate import ANTHROPIC, GOOD, Ledger
from xinyiju import connections, money_guard as mg
from xinyiju import plan as plans
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.storage import BookStore

PRICE = hand.PRICE
SONNET = "anthropic/claude-sonnet-5-6"
# 这一张翻译单子：输入上界 4,135、写回来封顶 32,768 → 4,135×8×1.1 ＋ 32,768×20×1.1（每百万）
HOLD = 36_388_000 + 720_896_000


def ok(**over: Any) -> bytes:
    return w.anthropic(GOOD, usage=hand.usage(**over))


ONE = 8_000_000  # 上面那份回件：1000×4 ＋ 200×20，每百万


class Guarded(Ledger):
    def setUp(self) -> None:
        super().setUp()
        connections.set_rates(ANTHROPIC, PRICE)

    def dispatcher(self, store: BookStore, wire: w.ApiWire, **more: Any) -> BookDispatcher:
        link = ApiConnector(key=lambda f: Secret(k) if (k := self.keys.get((f["connection"], f["base"]))) else None,
                            services=plans.services, rates=connections.rates, transport=wire)
        link.bind_book(store)
        made = BookDispatcher(store, ConnectorRegistry({"api": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0, max_in_flight_orders=8), **more)
        self.addCleanup(made.close)
        return made

    def sign(self, store: BookStore, cap: str | None) -> None:
        """看一张、照码点头；空的是解除。"""
        ask = {"on": cap is not None, "cap": cap or ""}
        made = mg.offer(store, ask)
        self.assertIsNotNone(made["token"], made["why"] or made["view"]["why_not"])
        self.assertTrue(mg.accept(store, made["token"], ask))

    def open(self, name: str = "书", cap: int = HOLD, orders: int = 1, script: tuple = (), **book: Any) -> tuple[BookStore, w.ApiWire, BookDispatcher]:
        store = self.book(name, **{"default": ANTHROPIC, **book})
        self.sign(store, mg.text(cap))
        wire = w.ApiWire(*script, answer=lambda body: ok())
        disp = self.dispatcher(store, wire)
        for n in range(orders):
            self.order(disp, f"tl_{n + 1}")
        return store, wire, disp

    def tally(self, store: BookStore, wire: w.ApiWire) -> tuple[int, int]:
        """产品算的，先和手算的对过再交回。"""
        guard = mg.current(store)
        found = mg.tally(mg.ledger(store), guard["accounts"], guard["currency"])
        self.assertEqual((found.spent, found.held), hand.book(store, wire))
        return found.spent, found.held

    def why(self, store: BookStore) -> str:
        return store.get_book_meta()["stop_reason"] or ""
