"""出网页测试用的几本书：都从交出的底本用 translate_book 办到译文落定，一个进程各搭一次，每条测试复制一份。

    store = open_translated(self, FIVE)          # 还没出过网页
    store = open_translated(self, FIVE, published=True)   # 已经出过 v0001
"""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from typing import Any

from tests import e_book_scripts as b
from tests.d_book_scripts import open_dispatcher
from tests.e_seeded_book import copy_small_book
from tests.helpers import REPO_ROOT, book_template, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.e_publish import NeedsConfirmation, make_web
from xinyiju.storage import BookStore

BOOK_ID = "shuhao-7731"  # 网页里不许出现，所以要认得出
TITLE = "薄线集"
SMALL_FILES = REPO_ROOT / "tests" / "fixtures" / "work_order_e" / "small_book"
SMALL_WORDS: dict[str, str] = json.loads((SMALL_FILES / "translations.json").read_text(encoding="utf-8"))["initial"]
SMALL_EXPECTED: dict[str, Any] = json.loads((SMALL_FILES / "expected.json").read_text(encoding="utf-8"))

FIVE, SMALL, SMALL_ODD = "五页主例", "小底本", "小底本，译文说反了"
# 另外几本是五页主例加一种办不成，名字照 e_book_scripts.failing_answers
_READ = "五页，只办到交底本"  # 几本五页书共用，读页只办一次
UNTRANSLATED, UNFINISHED = "一段始终不合格", "补查没办成"
# 两段都没有记号的译文对调，另一段否定说反
ODD_WORDS = {**SMALL_WORDS, "U0002": SMALL_WORDS["U0003"], "U0003": SMALL_WORDS["U0002"], "U0016": "〔假译〕客栈并不在这里。"}


def _build(case: unittest.TestCase, name: str, book_dir: Path) -> None:
    small = name in (SMALL, SMALL_ODD)
    if small:
        store = BookStore.open_book(copy_small_book(book_dir))
    elif name != _READ:
        store = BookStore.open_book(Path(shutil.copytree(_template(case, _READ, False), book_dir)))
    else:
        store = BookStore.create_book(book_dir, book_id=BOOK_ID, title=TITLE, selected_connector_name="fake_main",
                                      selected_model="fake-m1", budget_limit_micros=10_000_000)
    fake, disp = open_dispatcher(store)
    try:
        if name == _READ:
            b.read_five_pages(store, fake, disp)
            return
        snapshot = read_snapshot(store)
        if name == FIVE:
            b.translate_five_pages(case, store, fake, disp, snapshot)
        elif small:
            words = SMALL_WORDS if name == SMALL else ODD_WORDS
            sheets = SMALL_EXPECTED["batches_2"]["sheets"]
            fake.enqueue(*b.steps({f"tl_{x['lead']}": [b.translated({s: words[s] for s in x["segments"]})] for x in sheets}))
            fake.enqueue(*b.steps({f"ce_{x['lead']}": [b.doubts()] for x in sheets}))
            case.assertIsNotNone(translate_book(store, disp, snapshot=snapshot))
        else:
            fake.enqueue(*b.happy_steps(**b.failing_answers()[name]))
            case.assertIsNotNone(translate_book(store, disp, snapshot=snapshot))
    finally:
        disp.close()
        fake.close()
        try:
            store.prepare_for_backup()
        finally:
            store.close()


def _template(case: unittest.TestCase, name: str, published: bool) -> Path:
    def build(root: Path) -> None:
        if not published:
            _build(case, name, root / "book")
            return
        store = BookStore.open_book(Path(shutil.copytree(_template(case, name, False), root / "book")))
        try:
            case.assertEqual(publish(store).web_version, "v0001")
            store.prepare_for_backup()
        finally:
            store.close()

    return book_template(f"{name}，{'出过一版' if published else '没出过网页'}", build) / "book"


def open_translated(case: unittest.TestCase, name: str, *, published: bool = False) -> BookStore:
    """译文已经落定的书的一份副本，测试完自动关掉、删掉。"""
    cache_page_rendering(case)
    template = _template(case, name, published)
    root = make_temp_dir("epub_")
    case.addCleanup(rmtree_safe, root)
    store = BookStore.open_book(Path(shutil.copytree(template, root / "book")))
    case.addCleanup(store.close)
    return store


def publish(store: BookStore, *, new: bool = True, **kwargs: Any):
    """出一版；有没办成的，照列出来的确认码再来一次。"""
    try:
        return make_web(store, new=new, **kwargs)
    except NeedsConfirmation as asked:
        return make_web(store, new=new, confirm=asked.token, **kwargs)
