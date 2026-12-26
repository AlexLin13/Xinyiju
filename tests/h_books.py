"""分阶段办书的测试共用：五页样书的模拟回件、不出真图的快书。不含用例。

快书的页图是 1×1 的小图，只给不考出图的测试用；真出图、默认 2048 的走整线测试。
"""

from __future__ import annotations

import hashlib
import shutil
import unittest
from pathlib import Path
from typing import Any

from tests.d_seeded_book import SeededCase
from tests.helpers import REPO_ROOT, book_template
from xinyiju import d_draft as d
from xinyiju import commission as cm
from xinyiju import d_phase, front_desk, quote
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.d_flow import ReadDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.fake_answers import AnsweringConnector, load_answers
from xinyiju.page_images import encode_png_rgb
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

ANSWERS_DIR = REPO_ROOT / "tests" / "fixtures" / "work_order_huben"
ANSWERS = load_answers(ANSWERS_DIR)
SMALL_PAGES = [f"p{i}" for i in range(1, 9)]
PAGES = [f"p{i}" for i in range(1, 6)]
CONFIG = FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10)


def orders(connector: AnsweringConnector) -> list[str]:
    """假模型实收了哪几张单，照先后；两步的单出现两次。"""
    return [r["order_id"] for r in connector.get_received_requests()]


class QuickBook(SeededCase):
    """五页真内容、小页图的书；派工、收件、缝书、复看都走产品自己的路。"""

    def quick_book(self, name: str = "book", sample: str = "薄线五页") -> None:
        """sample 是样书名：五页样书，或者海港小书（八页，有章名、版权页、空白页、抄不出来的第 7 页）。"""
        book = next(b for b in ANSWERS.values() if b.name == sample)
        pages = [f"p{i}" for i in range(1, len(book.data["照录"]) + 1)]
        store = BookStore.create_book(
            self.tmp / name, book_id=name, title="快书", selected_connector_name="fake_front",
            selected_model="fake-m1", budget_limit_micros=10_000_000)
        pdf = book.pdf
        store.add_original("orig_pdf", "book.pdf", pdf)
        png, entries = encode_png_rgb(bytes(3), 1, 1), []
        for i, pid in enumerate(pages, start=1):
            store.add_original(f"page_img_{pid}", f"{pid}.png", png)
            entries.append({"page_id": pid, "source_page_no": i, "page_image_original_id": f"page_img_{pid}",
                            "width_px": 1, "height_px": 1, "sha256": hashlib.sha256(png).hexdigest(), "rotation_deg": 0})
        store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content={
            "original_id": "orig_pdf", "original_sha256": hashlib.sha256(pdf).hexdigest(), "page_count": len(pages),
            "images_complete": True, "pages": entries})
        self.addCleanup(store.close)
        self.connect(store)

    def connect(self, store: BookStore, ledger: Path | None = None) -> None:
        """接上（或者重开以后再接上）假连接。"""
        self.store = store
        self.fake = AnsweringConnector("fake_front", catalog=ANSWERS,
                                       ledger_db_path=ledger or Path(store.book_dir).parent / f"{Path(store.book_dir).name}.账")
        self.fake.bind_book(store)
        self.disp = BookDispatcher(store, ConnectorRegistry({"fake_front": self.fake}), config=CONFIG)
        self.addCleanup(self.fake.close)
        self.addCleanup(self.disp.close)

    def reopen(self) -> None:
        """关干净再开，内存里什么都不留。"""
        folder = self.store.book_dir
        self.disp.close()
        self.fake.close()
        self.store.close()
        store = BookStore.open_book(folder)
        self.addCleanup(store.close)
        self.connect(store)

    def open_phase(self, kind: str, pages: list[str]) -> None:
        with d.writing(self.store) as w:
            d_phase.open_phase(w, kind, pages)

    def read(self, *, steps: int = 60) -> dict[str, Any]:
        """把现在这一趟办到头，交回它钉下的底本。"""
        driver, runner = ReadDriver(self.store, self.disp), BookRunner(self.disp)
        for _ in range(steps):
            runner.run_until_idle()
            supplied = driver.process_results()
            actions = driver.plan()
            if actions:
                driver.dispatch(actions)
            if actions or supplied:
                continue
            phase = d_phase.current(self.store)
            self.assertIsNotNone(phase.result_version_id, self.store.get_book_meta()["stop_reason"])
            from xinyiju.d_deliver import read_snapshot

            return read_snapshot(self.store, phase.result_version_id)
        self.fail("调度没有收敛")


class StagedBook(QuickBook):
    """只有前期授权的新书，照业务入口一步步办。"""

    def staged(self, name: str = "staged", *, pages=None, trial: int = 1, cap: int | None = None, sample: str = "薄线五页") -> None:
        self.quick_book(name, sample)
        with d.writing(self.store) as w:
            cm.grant(w, front_desk.early_commission(list(pages or d.page_ids(self.store)), trial, "fake-m1", cap))

    def to_start_offer(self) -> dict:
        """识书、试读办完，交回默认的开工单。"""
        self.assertTrue(front_desk.scout(self.store, self.disp))
        front_desk.open_trial(self.store)
        self.read()
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_START)
        return front_desk.start_offer(self.store)

    def to_quote(self, **asked: Any) -> dict:
        """照默认确认开工，读完页、定了名，交回正式报价。"""
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.read()
        self.assertTrue(quote.name_book(self.store, self.disp))
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_QUOTE)
        return quote.make_quote(self.store, **asked)

    def at_quote(self, **asked: Any) -> dict:
        """海港小书办到默认的正式报价（第 7 页没抄出来）。一个进程搭一次，各用各的副本；还在考前面几步的不要用它。"""
        name = "quote"
        shutil.copytree(book_template("海港小书到报价", _build_to_quote), self.tmp, dirs_exist_ok=True)
        store = BookStore.open_book(self.tmp / name)
        self.addCleanup(store.close)
        self.connect(store)
        return quote.make_quote(store, **asked)

    def tables(self) -> tuple:
        """库里的成果、书的总况、书外实收；动没动过就比这三样。"""
        return (self.store.conn.execute("SELECT COUNT(*), MAX(version_id) FROM artifact_versions").fetchone()[:],
                self.store.get_book_meta(), orders(self.fake))


def _build_to_quote(root: Path) -> None:
    maker = StagedBook()
    try:
        maker.setUp()
        maker.tmp = root
        maker.staged("quote", sample="海港小书")
        maker.to_quote()
        maker.disp.close()
        maker.fake.close()
        maker.store.prepare_for_backup()
    finally:
        maker.doCleanups()


def plain(snapshot: dict[str, Any]) -> list[tuple]:
    """底本的内容，不带号：身份、文字（注号换成指到第几段）、印在哪几页、归属、注号。"""
    at = {s["segment_id"]: f"第{i}段" for i, s in enumerate(snapshot["segments"], start=1)}
    gaps: dict[str, str] = {}

    def swap(text: str) -> str:
        for sid, name in at.items():
            text = text.replace(f"[[注:{sid}]]", f"[[注:{name}]]")
        for gap in d.GAP_MARKER_RE.findall(text):
            text = text.replace(f"[[缺:{gap}]]", f"[[缺:{gaps.setdefault(gap, str(len(gaps) + 1))}]]")
        return text

    return [(s["role"], swap(s["text"]), tuple(s["pages"]), tuple(at[x] for x in s["belongs_to"]), s["note_no"])
            for s in snapshot["segments"]]


__all__ = ["QuickBook", "StagedBook", "unittest"]
