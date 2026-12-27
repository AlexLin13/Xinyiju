"""批处理的测试共用：一本只有几张翻译单的小书，接三家里的一家（默认 Gemini 写法），发到本机回环上的假服务。不含用例。

对方收了几件，一律看假服务自己记的（received 是即时的，batch.items() 是批里的），不看产品的账。
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from tests.offline_service import OfflineService, default_answer, take_apart
from xinyiju import batches, plan as plans
from xinyiju.api_connector import ApiConnector, ApiTransport
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

PRICE = {"input": "2", "output": "12", "cache_read": "0.2", "cache_write": "2", "cache_write_1h": "2", "currency": "USD",
         "batch": {"input": "1", "output": "6", "cache_read": "0.1", "cache_write": "1", "cache_write_1h": "1"}}
CONFIG = FoundationConfig(uncertain_wait_seconds=0.3, consecutive_failure_limit=50, batch_look_seconds=0.0, batch_look_most_seconds=0.0)


def fact_for(url: str, which: str = "gemini", *, official: bool = False, **batch: Any) -> dict[str, Any]:
    """official 是照官方地址写的那一份，发的时候由 Elsewhere 改接本机。"""
    more = {} if official else {"base": url + ("/v1beta" if which == "gemini" else "/v1"), "host": url.removeprefix("http://")}
    return w.fact(which, rates=PRICE, batch={**w.fact(which)["batch"], **batch}, **more)


class Elsewhere(ApiTransport):
    """官方地址一律改接本机。"""

    def __init__(self, url: str) -> None:
        self.url = url

    def open(self, fact: dict[str, Any]) -> Any:
        return super().open({**fact, "base": self.url + "/v1"})


def plan_for(fact: dict[str, Any], chosen: list[str]) -> dict[str, Any]:
    return {"default": w.ref(fact), "processes": {}, "second": "", "services": {w.ref(fact): fact}, batches.FIELD: chosen}


def new_book(folder: Path, fact: dict[str, Any], cap: int = 50_000_000) -> BookStore:
    store = BookStore.create_book(folder, book_id="b", title="t", selected_connector_name="api", selected_model=w.ref(fact), budget_limit_micros=cap)
    store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content={
        "original_id": "orig_pdf", "original_sha256": "0" * 64, "page_count": 1, "images_complete": True, "pages": [
            {"page_id": "p1", "source_page_no": 1, "page_image_original_id": "page_img_p1", "width_px": 1, "height_px": 1, "sha256": "0" * 64, "rotation_deg": 0}]})
    return store


def link_to(store: BookStore, fact: dict[str, Any], elsewhere: str = "") -> ApiConnector:
    link = ApiConnector(key=lambda _: Secret(w.FAKE_KEY), services=lambda _: {w.ref(fact): fact}, rates=lambda _: PRICE, known=lambda _: fact, sleep=lambda _: None,
                        transport=Elsewhere(elsewhere) if elsewhere else None)
    link.bind_book(store)
    return link


def add_orders(disp: BookDispatcher, count: int, *, first: int = 1, round_no: int = 11) -> None:
    for i in range(first, first + count):
        disp.create_work_order(order_id=f"tl_{i}", round_no=round_no, process_name="translate", max_cost_micros=100_000,
                               units=[WorkUnit(f"U{i:04d}", {"source_text": f"Line number {i}."})])


class BatchCase(unittest.TestCase):
    which, official = "gemini", False
    chosen = ["翻译"]
    config = CONFIG
    rules: dict[str, Any] = {}

    def setUp(self) -> None:
        self.root = make_temp_dir("batch_")
        self.addCleanup(rmtree_safe, self.root)
        self.bad: Any = lambda process, material: None  # 哪一件即时的要答坏：交回要说的字，空的是照常
        self.service = OfflineService(lambda process, material: self.bad(process, material) or default_answer(process, material)).start()
        self.addCleanup(self.service.close)
        self.far = self.service.batch_of[self.which]
        self.fact = fact_for(self.service.url, self.which, official=self.official, **self.rules)
        self.plan = plan_for(self.fact, list(self.chosen))
        for patcher in (mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")}), mock.patch.object(plans, "current", lambda store: self.plan),
                        mock.patch.object(plans, "services", lambda store: self.plan["services"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = new_book(self.root / "书", self.fact)
        self.addCleanup(lambda: self.store.close())
        self.open()

    def open(self, fault: FaultInjectionConfig | None = None) -> None:
        self.disp = BookDispatcher(self.store, ConnectorRegistry({"api": link_to(self.store, self.fact, self.service.url if self.official else "")}), config=self.config, fault_injector=fault)
        self.addCleanup(self.disp.close)

    def reopen(self) -> None:
        """关干净再开，内存里什么都不留。"""
        self.disp.close()
        self.store.close()
        self.store = BookStore.open_book(self.root / "书")
        self.open()

    def use(self, **rules: Any) -> None:
        """换一份资料接着办（还没有发过件的时候）。"""
        self.disp.close()
        self.fact = fact_for(self.service.url, self.which, official=self.official, **rules)
        self.plan = plan_for(self.fact, list(self.chosen))
        self.open()

    def run_on(self, times: int = 1) -> None:
        for _ in range(times):
            BookRunner(self.disp).run_until_idle()

    # --- 对方实收 ---

    def now_units(self) -> list[str]:
        """即时收到的，逐件的单位。"""
        return [u["unit_id"] for r in self.service.received for u in take_apart(r["path"], json.loads(r["body"]))["units"]]

    def batch_units(self) -> list[str]:
        return [u["unit_id"] for x in self.far.items() for u in take_apart(self.far._path_of("m"), x["request"])["units"]]

    # --- 书里 ---

    def rows(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self.store.conn.execute(sql, params)]

    def statuses(self) -> dict[str, str]:
        return dict(self.rows("SELECT order_id, status FROM work_orders ORDER BY rowid"))

    def account(self) -> list[tuple[Any, ...]]:
        return self.rows("SELECT order_id, attempt_reason, outcome, accounting_state, batch_id IS NOT NULL FROM send_attempts ORDER BY rowid")

    def state(self) -> tuple[str, str | None]:
        meta = self.store.get_book_meta()
        return meta["run_state"], meta["stop_reason"]
