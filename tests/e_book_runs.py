"""五页样书从 PDF 走到网页：怎样办（run_whole_book），办完该核什么（assert_default_chain 等）。

assert_default_chain 只凭书文件夹和假连接落盘的收件账来核，不管书是怎样办出来的，用一条命令办完的那几条也调它。
调用以前先把自己手上的书库和假连接关掉。
"""

from __future__ import annotations

import re
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

from tests import d_book_scripts as d_scripts
from tests import e_book_scripts as e_scripts
from tests.d_expected import assert_expected_draft
from tests.test_integration.test_e_publish import files_of, main_order, shown_text, web_names
from xinyiju import e_publish, e_state, e_store
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_draft import adopted
from xinyiju.d_flow import read_book
from xinyiju.dispatch import BookDispatcher
from xinyiju.e_check import check_web
from xinyiju.e_flow import translate_book
from xinyiju.e_publish import WebResult, make_web
from xinyiju.storage import BookStore

FINAL: dict[str, str] = e_scripts.EXPECTED["final_text"]
WEB_FILES = ["figures/figure-0001.png", "index.html", *[f"pages/page-000{n}.png" for n in range(1, 6)]]
# 读页时每张单各发几次；选了更强型号另有两张
READ_ORDERS = {**{f"seam_p{i}_p{i + 1}": 1 for i in range(1, 5)}, **{f"tr_p{i}": 1 for i in range(1, 6)},
               "rv1a_p3": 1, "rv1a_p4": 1, **{f"pf_p{i}": 2 for i in range(1, 6)}, "rv2a_p1": 1}
STRONG_ORDERS = {"rv1b_p3": 1, "rv1b_p4": 1}


# --- 办 ---


def open_book_and_dispatcher(book_dir: Path, ledger_path: Path) -> tuple[BookStore, FakeConnector, BookDispatcher]:
    """打开书、落盘记账的假连接和派工器，测试和强关子进程共用。"""
    store = BookStore.open_book(book_dir)
    fake = FakeConnector("fake_main", ledger_db_path=ledger_path)
    disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}),
                          config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
    return store, fake, disp


def run_whole_book(book_dir: Path, ledger_path: Path, *, new: bool) -> WebResult:
    """产品的三个入口依次走一遍。书已经建好，回件已经排进账本。"""
    store, fake, disp = open_book_and_dispatcher(book_dir, ledger_path)
    try:
        snapshot = read_book(store, disp, pdf_bytes=d_scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
        assert snapshot is not None
        assert translate_book(store, disp, snapshot=snapshot) is not None
        return make_web(store, new=new)
    finally:
        disp.close()
        fake.close()
        store.close()


# --- 核 ---


def received(ledger_path: Path) -> list[dict[str, Any]]:
    """假连接实收，照先后。"""
    fake = FakeConnector("fake_main", ledger_db_path=ledger_path)
    try:
        return fake.get_received_requests()
    finally:
        fake.close()


def translation_versions(store: Any) -> dict[str, int]:
    """每段译文一共存了几版。"""
    return {s: len(store.list_artifact_versions(s, artifact_kind="translation")) for s in FINAL}


def assert_requests(case: unittest.TestCase, ledger_path: Path, *, strong: bool = False) -> None:
    """默认实收 35 次：读页 22、翻译 13；选了更强型号 37 次。逐张单核。"""
    fake = FakeConnector("fake_main", ledger_db_path=ledger_path)
    try:
        requests = fake.get_received_requests()
        e_scripts.assert_thirteen_requests(case, fake)
    finally:
        fake.close()
    case.assertEqual(len(requests), 37 if strong else 35)
    reading = [r for r in requests if not r["order_id"].startswith(e_scripts.E_ORDER_PREFIXES)]
    case.assertEqual(Counter(r["order_id"] for r in reading), {**READ_ORDERS, **(STRONG_ORDERS if strong else {})})
    # 更强型号只用在那两张上；没选就从头到尾一个型号
    other = {r["order_id"] for r in requests if r["model_name"] != requests[0]["model_name"]}
    case.assertEqual(other, set(STRONG_ORDERS) if strong else set())


def assert_book_and_web(case: unittest.TestCase, book_dir: Path) -> None:
    """底本、25 版译文、制作请求和 v0001 这一版网页。"""
    store = BookStore.open_book(book_dir)
    try:
        snapshot = read_snapshot(store)
        assert_expected_draft(case, snapshot)
        case.assertEqual(e_state.sealed_version(store), snapshot["snapshot_version_id"])

        versions = translation_versions(store)
        case.assertEqual(versions, e_scripts.EXPECTED["versions"])
        case.assertEqual((versions["U0001"], versions["U0020"], sum(versions.values())), (2, 3, 25))
        translations = store.list_adopted_artifacts(artifact_kind="translation")
        case.assertEqual({s: r.content["translation"] for s, r in translations.items()}, FINAL)
        states = e_state.segment_states(store, snapshot)
        case.assertEqual({s: x.state for s, x in states.items()}, {s: "译成" for s in FINAL})
        case.assertFalse(any(e_state.missing_items(store, snapshot, states).values()))

        (request,) = e_store.web_requests(store)
        records = adopted(store, "web_version")
        case.assertEqual(list(records), ["v0001"])
        record = records["v0001"]
        case.assertEqual((record["state"], record["production_id"]), ("已发布", request["production_id"]))
        case.assertEqual(record["segments"], e_state.web_segments(states))
        case.assertEqual(record["figures"], {"U0021": "裁图"})

        case.assertEqual(web_names(store), ["v0001"])
        folder = e_store.web_dir(store) / "v0001"
        files = files_of(folder)
        case.assertEqual(sorted(files), WEB_FILES)  # 原页图 5 张
        check_web(store, folder, snapshot, record["segments"], web_format=e_publish.WEB_FORMAT,
                  title=store.get_book_meta()["title"], figure_modes=record["figures"])
        assert_shown(case, files["index.html"].decode("utf-8"), snapshot)
    finally:
        store.close()


def assert_shown(case: unittest.TestCase, html: str, snapshot: dict[str, Any]) -> None:
    """网页上 22 个译文对象逐个看：是最后一版，开头的标记对，正文次序对。"""
    case.assertEqual(sorted(re.findall(r'data-seg="(U\d+)"', html)), sorted(FINAL))
    note_no = {s["segment_id"]: s["note_no"] for s in snapshot["segments"]}
    for sid, text in FINAL.items():
        want = re.sub(r"\[\[注:([^\]]+)\]\]", lambda m: note_no[m.group(1)], text)
        want = re.sub(r"\[\[缺:[^\]]+\]\]", "【此处识别不清晰】", want)
        shown = shown_text(html, sid)
        case.assertEqual(shown, want, sid)
        case.assertTrue(shown.startswith("〔假译·重译〕" if sid == "U0020" else "〔假译〕"), sid)
    case.assertEqual(main_order(html), [s["segment_id"] for s in snapshot["segments"] if s["role"] != "原注"])


def assert_default_chain(case: unittest.TestCase, book_dir: Path, ledger_path: Path) -> None:
    """默认链路（没选更强型号、没有办不成的、第一版）该核的全部东西。"""
    assert_requests(case, ledger_path)
    assert_book_and_web(case, book_dir)
