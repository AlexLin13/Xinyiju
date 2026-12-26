"""翻译用的假回件排法，五页样书（测试与强关子进程共用）。译文、疑问、改字取自 five_pages 的手写件。

单号和疑问号照 five_pages/expected.json 写死：Q8（U0001）、Q9（U0003）、Q10（U0020）、Q11（U0020 补查）。
"""

from __future__ import annotations

import json
import shutil
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

from tests import d_book_scripts as d_scripts
from tests.d_book_scripts import decisions, step
from tests.d_seeded_book import SeededCase, blk
from tests.helpers import REPO_ROOT, book_template, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju import d_draft
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeScriptStep
from xinyiju.d_flow import read_book
from xinyiju.dispatch import BookDispatcher
from xinyiju.storage import BookStore

FIVE_PAGES = REPO_ROOT / "tests" / "fixtures" / "work_order_e" / "five_pages"
WORDS: dict[str, Any] = json.loads((FIVE_PAGES / "translations.json").read_text(encoding="utf-8"))
EXPECTED: dict[str, Any] = json.loads((FIVE_PAGES / "expected.json").read_text(encoding="utf-8"))
INITIAL: dict[str, str] = WORDS["initial"]
BATCHES: dict[str, list[str]] = {b["lead"]: b["segments"] for b in EXPECTED["batches"]}
# expected.json 里的中文叫法 → 发出去的工序名
PROCESS_NAMES = {"翻译": "translate", "校对": "copyedit", "复看": "translation_review", "重译": "translate",
                 "补查": "copyedit", "再复看": "translation_review"}
E_ORDER_PREFIXES = ("tl_", "ce_", "tv1_", "rt_", "ce2_", "tv2_")
BAD = "这不是规定的格式"


# --- 各种回件 ---


def translated(texts: dict[str, str]) -> str:
    return json.dumps({"segments": [{"segment_id": s, "translation": t, "new_names": []} for s, t in texts.items()]},
                      ensure_ascii=False)


def doubt(segment_id: str, quote: str, issue: str = "这一处请再看") -> dict[str, str]:
    return {"segment_id": segment_id, "quote": quote, "issue": issue}


def doubts(*items: dict[str, str]) -> str:
    return json.dumps({"doubts": list(items)}, ensure_ascii=False)


def broken_doubts(*items: dict[str, str]) -> str:
    """断件：前面几条疑问合格，末尾一条缺了字段。"""
    return json.dumps({"doubts": [*items, {"segment_id": "U0001"}]}, ensure_ascii=False)


def edit(segment_id: str, quote: str, replacement: str, *doubt_ids: str) -> dict[str, Any]:
    return {"doubt_ids": list(doubt_ids), "action": "改字", "segment_id": segment_id, "quote": quote,
            "replacement": replacement}


def keep(*doubt_ids: str) -> dict[str, Any]:
    return {"doubt_ids": list(doubt_ids), "action": "维持"}


def unsure(*doubt_ids: str) -> dict[str, Any]:
    return {"doubt_ids": list(doubt_ids), "action": "仍拿不准"}


def retranslate(segment_id: str, *doubt_ids: str) -> dict[str, Any]:
    return {"doubt_ids": list(doubt_ids), "action": "整段重译", "segment_id": segment_id}


# --- 五页主例 ---


def happy_answers() -> dict[str, list[str]]:
    """走通用的 13 件：单号 → 依次交回的回件。"""
    w1, w3, w20 = WORDS["u0001"], WORDS["u0003"], WORDS["u0020"]
    out = {f"tl_{lead}": [translated({s: INITIAL[s] for s in segments})] for lead, segments in BATCHES.items()}
    out.update({f"ce_{lead}": [doubts()] for lead in BATCHES})
    out["ce_U0001"] = [doubts(doubt("U0001", **w1["doubt"]), doubt("U0003", **w3["doubt"]))]
    out["ce_U0019"] = [doubts(doubt("U0020", **w20["doubt"]))]
    out["tv1_U0001"] = [decisions(edit("U0001", w1["fix"]["quote"], w1["fix"]["replacement"], "Q8"), keep("Q9"))]
    out["tv1_U0019"] = [decisions(retranslate("U0020", "Q10"))]
    out["rt_U0020"] = [translated({"U0020": w20["retranslation"]})]
    out["ce2_U0019"] = [doubts(doubt("U0020", **w20["recheck_doubt"]))]
    out["tv2_U0019"] = [decisions(edit("U0020", w20["fix"]["quote"], w20["fix"]["replacement"], "Q11"))]
    return out


def steps(answers: dict[str, list[str]]) -> list[FakeScriptStep]:
    return [step(order_id, raw) for order_id, raws in answers.items() for raw in raws]


def happy_steps(**changed: list[str]) -> list[FakeScriptStep]:
    """走通用的 13 件；changed 按单号换掉几件（空列表是这张单不该再有）。"""
    return steps({**happy_answers(), **changed})


# 五页主例上“办不成”的几种：名字 → 换掉哪几张单的回件
def failing_answers() -> dict[str, dict[str, list[str]]]:
    first = {s: INITIAL[s] for s in BATCHES["U0001"]}
    no_u0006 = translated({s: t for s, t in first.items() if s != "U0006"})
    w1, w20 = WORDS["u0001"], WORDS["u0020"]
    fix1 = edit("U0001", w1["fix"]["quote"], w1["fix"]["replacement"], "Q8")
    nothing: list[str] = []
    return {
        # 补问一次仍没有 U0006；只剩一段，拆不了
        "一段始终不合格": {"tl_U0001": [no_u0006, translated({"U0006": ""})]},
        # 断件、再派、拆成两份都坏，只留下第一次那条合格疑问（Q8）
        "校对没办成": {"ce_U0001": [broken_doubts(doubt("U0001", **w1["doubt"])), BAD, BAD, BAD],
                  "tv1_U0001": [decisions(fix1)],
                  "tv1_U0019": [decisions(retranslate("U0020", "Q9"))],
                  "tv2_U0019": [decisions(edit("U0020", w20["fix"]["quote"], w20["fix"]["replacement"], "Q10"))]},
        "复看漏了一个疑问号": {"tv1_U0001": [decisions(fix1), BAD]},
        "重译没办成": {"rt_U0020": [BAD, BAD], "ce2_U0019": nothing, "tv2_U0019": nothing},
        "补查没办成": {"ce2_U0019": [BAD, BAD], "tv2_U0019": nothing},
        "第二次复看又要重译": {"tv2_U0019": [decisions(retranslate("U0020", "Q11"))]},
        "复看仍拿不准": {"tv1_U0001": [decisions(fix1, unsure("Q9"))]},
    }


# --- 搭书 ---


def read_five_pages(store: BookStore, fake: Any, disp: Any, *, strong: bool = False) -> dict[str, Any]:
    """五页样书从 PDF 办到交底本，交回底本。"""
    fake.enqueue(*d_scripts.happy_steps(strong))
    snapshot = read_book(store, disp, pdf_bytes=d_scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
    assert snapshot is not None
    return snapshot


def create_five_page_book(book_dir: Path, *, strong: bool = False) -> BookStore:
    return BookStore.create_book(
        book_dir, book_id="b", title="b", selected_connector_name="fake_main", selected_model="fake-m1",
        budget_limit_micros=10_000_000,
        process_models={"reading_review_second": d_scripts.STRONG} if strong else None,
    )


def _build_five_pages(root: Path) -> None:
    store = create_five_page_book(root / "book")
    try:
        fake, disp = d_scripts.open_dispatcher(store)
        try:
            read_five_pages(store, fake, disp)
        finally:
            disp.close()
            fake.close()
        store.prepare_for_backup()
    finally:
        store.close()


def five_page_template() -> Path:
    """办到交底本、已经关好的五页书，一个进程只搭一次。只供复制，不要直接打开。"""
    return book_template("五页交底本", _build_five_pages) / "book"


def open_five_pages(case: unittest.TestCase, **config: Any):
    """交回 (store, fake, disp)：办到交底本的五页书的一份副本。假连接是空账，读页那几次不在里面。"""
    cache_page_rendering(case)
    root = make_temp_dir("efive_")
    case.addCleanup(rmtree_safe, root)
    store = BookStore.open_book(Path(shutil.copytree(five_page_template(), root / "book")))
    case.addCleanup(store.close)
    fake, disp = d_scripts.open_dispatcher(store, **config)
    case.addCleanup(fake.close)
    case.addCleanup(disp.close)
    return store, fake, disp


# --- 核实收 ---


def e_requests(fake: Any) -> list[dict[str, Any]]:
    """假连接实收里属于翻译的，照收到的先后。"""
    return [r for r in fake.get_received_requests() if r["order_id"].startswith(E_ORDER_PREFIXES)]


def assert_thirteen_requests(case: unittest.TestCase, fake: Any) -> None:
    """走通用的材料办完，翻译实收正好 13 次，逐张核单号、工序、单位；每轮先后也对。"""
    requests = e_requests(fake)
    case.assertEqual(len(requests), 13)
    got = {r["order_id"]: (r["process_name"], [u["unit_id"] for u in r["sent_units"]]) for r in requests}
    case.assertEqual(got, {o["order"]: (PROCESS_NAMES[o["process"]], o["units"]) for o in EXPECTED["orders"]})
    kinds = {o["order"]: o["process"] for o in EXPECTED["orders"]}
    sequence = [kinds[r["order_id"]] for r in requests]
    case.assertEqual(Counter(sequence), EXPECTED["requests_by_process"])
    case.assertEqual(sequence, sorted(sequence, key=list(PROCESS_NAMES).index))


def translate_five_pages(case: unittest.TestCase, store: Any, fake: Any, disp: Any, snapshot: dict[str, Any]):
    """从交出的底本办到译文落定，核这 13 次，交回各段办到哪一步。从 PDF 走到网页的整线测试也调它。"""
    from xinyiju.e_flow import translate_book

    fake.enqueue(*happy_steps())
    states = translate_book(store, disp, snapshot=snapshot)
    case.assertIsNotNone(states)
    assert_thirteen_requests(case, fake)
    return states


# --- 手写小书：第 1 页上几段正文，一批办完 ---


class HandBookCase(SeededCase):
    """self.hand_book(...) 摆一本办到交底本的小书，self.translate(...) 办到译文落定。"""

    def hand_book(self, *texts: str) -> None:
        self.book({"p1": [blk(f"b{i}", text) for i, text in enumerate(texts, start=1)]})
        self.run_book()
        self.snapshot = self.snap()
        self.first_doubt = d_draft.next_doubt_number(self.store)

    def q(self, n: int) -> str:
        """这本书翻译时的第 n 个疑问号。"""
        return f"Q{self.first_doubt + n - 1}"

    def translate(self, answers: dict[str, list[str]] | None = None, **kwargs: Any):
        self.fake.enqueue(*steps(answers or {}))
        return self.go(**kwargs)

    def go(self, **kwargs: Any):
        from xinyiju.e_flow import translate_book

        return translate_book(self.store, self.disp, snapshot=self.snapshot, **kwargs)

    def reopen(self) -> None:
        """关掉书和派工器再开，假连接（书外的收据）不动。"""
        self.disp.close()
        self.store.close()
        self.store = BookStore.open_book(self.tmp / "book")
        self.addCleanup(self.store.close)
        self.disp = reopened_dispatcher(self.store, self.fake)
        self.addCleanup(self.disp.close)

    def sent_orders(self) -> list[str]:
        return [r["order_id"] for r in e_requests(self.fake)]

    def text_of(self, segment_id: str) -> str:
        return self.store.get_adopted_artifact(segment_id, artifact_kind="translation").content["translation"]


def reopened_dispatcher(store: Any, fake: Any) -> BookDispatcher:
    return BookDispatcher(store, ConnectorRegistry({"fake_main": fake}),
                          config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
