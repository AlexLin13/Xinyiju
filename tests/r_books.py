"""改书测试共用：出过头一版网页的书。不含用例。

ReviseBook：海港小书，查错、牵连都有备好的回件；页图是 1×1 的小图，不从原件重核，别的都照产品的路走。
FiveCase：五页主例，一路办的书，只能手改；真页图，搭一次五秒上下，只给整线测试用。
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.e_publish_books import FIVE, open_translated
from tests.h_books import StagedBook, orders
from tests.helpers import book_template
from xinyiju import e_check, e_publish, e_state, edition, n_flow, quote, r_edit, r_make, r_review, r_state
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.fake_answers import _starting
from xinyiju.storage import BookStore


class ReviseBook(StagedBook):
    """opened() 打开一本出过 v0001 的书；连接是接好的假连接，实收从头数。"""

    def opened(self, sample: str = "海港小书") -> BookStore:
        shutil.copytree(book_template(f"{sample}出过一版", lambda root: _build(root, sample)), self.tmp, dirs_exist_ok=True)
        self.no_real_pages(self)
        store = BookStore.open_book(self.tmp / "revise")
        self.addCleanup(store.close)
        self.connect(store)
        self.before = len(orders(self.fake))
        return store

    @staticmethod
    def no_real_pages(case: Any) -> None:
        for where in (e_state, e_check):
            patcher = mock.patch.object(where, "check_draft", lambda store, config, pages=None: None)
            patcher.start()
            case.addCleanup(patcher.stop)

    @property
    def now(self) -> edition.Edition:
        return edition.current(self.store)

    def sent_since(self) -> list[str]:
        """出过头一版以后，书外实收了哪几张单。"""
        return orders(self.fake)[self.before:]

    def sid(self, starts: str) -> str:
        found = _starting(self.now.snapshot["segments"], starts)
        self.assertIsNotNone(found, starts)
        return found

    def words(self, sid: str) -> str:
        return self.store.get_artifact_by_version_id(self.now.states[sid].translation_version_id).content["translation"]

    def seen(self, sid: str) -> str:
        return r_state.stamps(self.now)[sid]

    def change(self, sid: str, text: str, do: str = "改译文", **more: Any) -> r_edit.Done | None:
        return r_edit.edit(self.store, [{"do": do, "id": sid, "seen": self.seen(sid), "text": text, **more}])

    def question(self, starts: str, words: str) -> dict[str, Any]:
        sid = self.sid(starts)
        return {"kind": "查错", "id": sid, "seen": self.seen(sid), "question": words}

    def ask(self, ask: dict[str, Any]) -> str:
        """看单子、照码点头、发出去、收回来；交回单子的号。"""
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.assertTrue(r_review.send(self.store, self.disp, case))
        return case

    def advice(self, **like: Any) -> list[dict[str, Any]]:
        return [a for a in r_review.advice(self.store) if all(a[k] == v for k, v in like.items())]

    def make(self) -> e_publish.WebResult | None:
        try:
            return r_make.make(self.store)
        except e_publish.NeedsConfirmation as asked:
            return r_make.make(self.store, confirm=asked.token)


def _build(root: Path, sample: str) -> None:
    maker = ReviseBook()
    try:
        maker.setUp()
        maker.tmp = root
        maker.no_real_pages(maker)
        maker.staged("revise", sample=sample)
        asked = {"gaps": "照做"} if maker.to_quote()["pending"] else {}
        quote.accept_quote(maker.store, quote.make_quote(maker.store, **asked)["token"], **asked)
        maker.assertIsNotNone(translate_book(maker.store, maker.disp, snapshot=read_snapshot(maker.store)))
        edition.settle(maker.store, edition.current(maker.store))
        maker.assertTrue(n_flow.annotate_book(maker.store, maker.disp))
        try:
            e_publish.make_web(maker.store, new=True)
        except e_publish.NeedsConfirmation as exc:
            e_publish.make_web(maker.store, new=True, confirm=exc.token)
        maker.disp.close()
        maker.fake.close()
        maker.store.prepare_for_backup()
    finally:
        maker.doCleanups()


class FiveCase(unittest.TestCase):
    """五页主例上直接改书用的小件。"""

    def reopen(self, store: BookStore) -> BookStore:
        store.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        return again

    @staticmethod
    def words(store, sid: str) -> str:
        return store.get_adopted_artifact(sid, artifact_kind="translation").content["translation"]

    @staticmethod
    def versions(store) -> dict:
        """各样成果现在采用哪一版。"""
        return {(r[0], r[1]): r[2] for r in store.conn.execute("SELECT artifact_kind, artifact_id, version_id FROM adopted_versions")}

    @staticmethod
    def look(store, sid: str, text: str | None = None, do: str = "改译文", **more) -> dict:
        """照现在这一版写一条改动。"""
        return {"do": do, "id": sid, "seen": r_state.stamps(edition.current(store))[sid], **({} if text is None else {"text": text}), **more}

    def book(self, name: str = FIVE) -> BookStore:
        return open_translated(self, name, published=True)

    def html(self, store, name: str) -> str:
        return (Path(store.book_dir) / "web" / name / "index.html").read_text(encoding="utf-8")

    def seen(self, store) -> dict[str, str]:
        return r_state.stamps(edition.current(store))
