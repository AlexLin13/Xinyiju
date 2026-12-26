"""书库测试共用：两本同名、同段号的小书，原文和译文里各埋不同的独有词，都出过第一版网页。不含用例。

    shelf = put_shelf(self)      # 临时书架，甲、乙两本；shelf.desk 是工作台，shelf.ask/do 带好书号
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import Any

from tests import e_book_scripts as b
from tests import e_publish_books as e
from tests.d_book_scripts import open_dispatcher
from tests.d_seeded_book import blk
from tests.e_seeded_book import build_small_book, seam
from tests.helpers import book_template, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju import book_app, workbench
from xinyiju.config import DEFAULT_CONFIG
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_batch import plan_batches
from xinyiju.e_flow import translate_book
from xinyiju.storage import BookStore

TITLE = "同名的书"
# U0001 标题、U0002 正文（第 1 页），U0003 正文（跨第 1、2 页），U0004 正文、U0005 原注（第 2 页），U0006 正文（第 3 页）
BOOKS = {
    "甲": {"book_id": "book-jia", "跨页": "鹦鹉", "末段": "The zephyr inn: 100%_x * a? [sic].", "末段译": "琉璃客栈：100%_x * a? [原文如此]。"},
    "乙": {"book_id": "book-yi", "跨页": "孔雀", "末段": "The quagga inn: 100 xx a b sic.", "末段译": "玳瑁客栈：100 xx a b 原文如此。"},
}


def _build(case: unittest.TestCase, folder: Path, told: dict[str, str]) -> None:
    build_small_book(folder, {
        "p1": [blk("b1", "Of the River", "标题"), blk("b2", "The river runs east."), blk("b3", "The old road", tail="S001_前")],
        "p2": [blk("b1", "turns south [[注:a]] by the mill.", head="S001_后"), blk("b2", "The mill is old [[注:a]]."),
               blk("b3", "Built in spring.", "原注", note_no="a")],
        "p3": [blk("b1", told["末段"])]}, (seam("S001", "p1"),))
    words = {"U0001": "说那条河", "U0002": "河水向东流。", "U0003": f"{told['跨页']}老路在磨坊旁边折向南去[[注:U0005]]。",
             "U0004": "那座磨坊年头很久了[[注:U0005]]。", "U0005": "建于春季。", "U0006": told["末段译"]}
    store = BookStore.open_book(folder)
    fake, disp = open_dispatcher(store)
    try:
        store.conn.execute("UPDATE book_meta SET book_id = ?, title = ?", (told["book_id"], TITLE))
        draft = read_snapshot(store)
        for sheet in plan_batches(draft, DEFAULT_CONFIG):
            fake.enqueue(*b.steps({f"tl_{sheet.lead_id}": [b.translated({s: f"〔假译〕{words[s]}" for s in sheet.segment_ids})]}),
                         *b.steps({f"ce_{sheet.lead_id}": [b.doubts()]}))
        case.assertIsNotNone(translate_book(store, disp, snapshot=draft))
        case.assertEqual(e.publish(store).web_version, "v0001")
    finally:
        disp.close()
        fake.close()
        store.prepare_for_backup()
        store.close()


def template(case: unittest.TestCase) -> Path:
    def build(root: Path) -> None:
        for name, told in BOOKS.items():
            _build(case, root / name, told)

    return book_template("书架上两本同名的书", build)


class PutShelf:
    def __init__(self, case: unittest.TestCase) -> None:
        cache_page_rendering(case)
        self.tmp = make_temp_dir("shelf_")
        case.addCleanup(rmtree_safe, self.tmp)
        self.root = self.tmp / "书 架"
        shutil.copytree(template(case), self.root)
        self.reopen()

    def reopen(self) -> None:
        self.desk = workbench.Desk(workbench.Shelf(self.root))
        self.register, self.library = self.desk.shelf.register, self.desk.shelf.library

    def rows(self) -> dict[str, dict[str, Any]]:
        return {r["name"]: r for r in self.desk.ask({"what": "shelf"})["rows"]}

    def ask(self, what: str, book: str, **more: Any) -> dict[str, Any]:
        return self.desk.ask({"what": what, "book": book, "book_id": self.id_of(book), **more})

    def do(self, action: str, book: str, **more: Any) -> dict[str, Any]:
        return self.desk.do({"action": action, "book": book, "book_id": self.id_of(book), **more})

    def id_of(self, book: str) -> str:
        with self.reading(book) as store:
            return store.get_book_meta()["book_id"]

    def reading(self, book: str):
        return book_app.reading(self.desk.shelf.register.places()[book])

    def found(self, book: str, words: str, **more: Any) -> list[tuple]:
        """检索结果里不随书夹位置变的几样。"""
        got = self.ask("search", book, words=words, **more)
        return [(h["kind"], h["segment_id"], h["hit"], h["pages"], h["anchor"]) for h in got["hits"]]
