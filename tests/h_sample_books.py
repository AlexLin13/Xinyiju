"""两份自拟样书的取用：四页小书（走完整流程用）、读页难例。原件现造，答案是人写的。不含用例。

真模型读出来的，和 sample(...)["底本"] 比；离线走流程的，用 answers(...) 把答案当回件。译文、注不备。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from tests.helpers import REPO_ROOT
from xinyiju.fake_answers import AnswerBook
from xinyiju.sample_pdf import make_book

FOLDER = REPO_ROOT / "tests" / "fixtures" / "sample_books"
FOUR_PAGES, HARD_PAGES = "四页小书", "读页难例"


def sample(name: str) -> dict[str, Any]:
    return json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))


def expected(book: dict[str, Any]) -> list[tuple]:
    """标准底本，写成 h_books.plain 那种不带号的样子，两边直接比。"""
    return [(s["身份"], s["文字"], tuple(s["页"]), tuple(s["归属"]), s["注号"]) for s in book["底本"]]


def answers(book: dict[str, Any], **more: Any) -> AnswerBook:
    """照答案交回件的假模型用的那一册；more 是考点另备的疑问和复看。"""
    pages = [p["页"] for p in book["页"]]
    pdf = make_book(book)
    return AnswerBook(book["名称"], pdf, hashlib.sha256(pdf).hexdigest(), {
        "识书": {"要翻": [], "交": {"title": "", "author": "", "title_page": "", "title_opinion": "", "notes": [],
                               "troubles": [], "blank_pages": [], "try_pages": []}},
        "观察": {k: {"seams": v} for k, v in book["骑缝"].items()},
        "照录": {p["页"]: {"blocks": p["块"], "blank": not p["块"], "zoom_request": None, "seam_doubts": []} for p in book["页"]},
        "通书": {"parts": [{"pages": pages, "use": "阅读内容", "name": "正文"}], "links": [], "notes": [], "doubts": []},
        "对校": [], "读页复看": [], **more})
