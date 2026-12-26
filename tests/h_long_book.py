"""合成长书：几十到几百页，不出真图，专看每一趟办理的花销随页数怎样涨。不含用例。

每页三段左右，最后一段断到下一页；每 12 页一章，每 3 页一条注，每 10 页一幅图，每 20 页一张空白页，每 5 页埋一处抄错等对校提。
"""

from __future__ import annotations

import hashlib
from typing import Any
from unittest import mock

from tests import h_books
from tests.d_seeded_book import blk
from tests.h_books import StagedBook
from xinyiju.fake_answers import AnswerBook
from xinyiju.sample_pdf import make_pdf

_WORDS = ("The keeper set down the hour and the weather in his book, and turned the lamp again before the tide "
          "came over the lower stones; nobody on the quay had seen a boat since noon, and the bell was quiet. ")


def _blank(n: int) -> bool:
    return n % 20 == 19


def _page(n: int, count: int) -> list[dict[str, Any]]:
    """第 n 页照录出来的块；半章号按次序假写，收件时照实发的换。"""
    if _blank(n):
        return []
    head = n > 1 and not _blank(n - 1) and n % 12 != 1
    tail = n < count and not _blank(n + 1) and (n + 1) % 12 != 1
    blocks = [blk("h", "THE LONG WATCH", "略过", pos="页眉")]
    if n % 12 == 1:
        blocks.append(blk("t", f"CHAPTER {n // 12 + 1}. THE WATCH", "标题"))
    blocks.append(blk("b1", f"on page {n} the count went on. " + _WORDS * 2, head="S_后" if head else ""))
    note = f"[[注:{n}]]" if n % 3 == 0 else ""
    wrong = "thirteen" if n % 5 == 0 else "thirty"
    blocks.append(blk("b2", f"Entry {n}: {wrong} ships of the year {1700 + n} were marked.{note} " + _WORDS * 2))
    blocks.append(blk("b3", f"Last on sheet {n}. " + _WORDS * 2 + "And so it went", tail="S_前" if tail else ""))
    if n % 10 == 5:
        blocks.append(blk("f", f"Plate {n}.", "图", box=[0.3, 0.4, 0.7, 0.6]))
    if note:
        blocks.append(blk("n", f"Note to entry {n}, from the town papers.", "原注", note_no=str(n)))
    return blocks


def make(count: int) -> AnswerBook:
    ids = [f"p{n}" for n in range(1, count + 1)]
    pages = {p: _page(n, count) for n, p in enumerate(ids, start=1)}
    seams = {}
    for a, b in zip(ids, ids[1:]):
        broken = any(x["tail_stamp"] for x in pages[a])
        seams[f"{a}_{b}"] = {"seams": [{
            "prev_pos": "页底", "prev_role": "正文", "prev_tail": "it went", "next_pos": "页顶", "next_role": "正文",
            "next_head": "on page", "join_mode": "加一个空格接"}] if broken else []}
    titles = {b["text"]: {"原文": "", "译文": f"第{b['text']}章"} for bs in pages.values() for b in bs if b["role"] == "标题"}
    data = {
        "识书": {"要翻": ["p5"], "交": {
            "title": "", "author": "", "title_page": "", "title_opinion": "", "notes": [], "troubles": [],
            "blank_pages": [], "try_pages": [{"page_id": "p6", "why": "有注"}]}},
        "观察": seams,
        "照录": {p: {"blocks": bs, "blank": not bs, "zoom_request": None, "seam_doubts": []} for p, bs in pages.items()},
        "通书": {"parts": [{"pages": ids, "use": "阅读内容", "name": "正文"}], "chapters": [], "links": [], "notes": [], "doubts": []},
        "对校": [{"page_id": f"p{n}", "quote": f"Entry {n}: thirteen ships", "position": "这段之内",
                "issue": "数字抄错", "evidence": "原页印作 thirty"} for n in range(5, count + 1, 5) if not _blank(n)],
        "读页复看": [{"quote含": f"Entry {n}: thirteen", "action": "改字", "填": {
            "quote": f"Entry {n}: thirteen ships", "replacement": f"Entry {n}: thirty ships"}} for n in range(5, count + 1, 5)],
        "定名": {"book_title": "长守", "author": "某", "titles": titles, "names": [], "style": "平实。"},
    }
    pdf = make_pdf([[blk("b", f"sheet {n}")] for n in range(1, count + 1)])
    return AnswerBook(f"合成长书{count}", pdf, hashlib.sha256(pdf).hexdigest(), data)


class LongBook(StagedBook):
    def long_book(self, count: int, *, trial: int = 2) -> None:
        book = make(count)
        patcher = mock.patch.dict(h_books.ANSWERS, {book.pdf_sha256: book})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.staged(f"long{count}", sample=book.name, trial=trial, cap=100_000_000_000)
