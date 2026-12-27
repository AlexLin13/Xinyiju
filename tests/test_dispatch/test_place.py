"""整夹搬走、拷走：委托跟着书夹去了，花钱的准许没有。模拟的和真的一个规矩；不花钱的事照做。"""

from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from tests.h_books import StagedBook
from xinyiju import book_app, place, quote
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


class TestACopiedBook(StagedBook):
    def setUp(self) -> None:
        super().setUp()
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.tmp / "设置")})
        home.start()
        self.addCleanup(home.stop)
        self.offer = self.at_quote(gaps="照做")
        self.assertTrue(place.remember(self.store))
        self.home = Path(self.store.book_dir)

    def move(self, name: str = "别处", *, keep: bool = True) -> Path:
        """关干净，拷一份（或者搬走）再在新地方打开。"""
        self.disp.close()
        self.fake.close()
        self.store.close()
        new = self.tmp / name
        shutil.copytree(self.home, new) if keep else shutil.move(self.home, new)
        store = BookStore.open_book(new)
        self.addCleanup(store.close)
        self.connect(store, self.tmp / "quote.账")
        return new

    def refused(self, says: str) -> None:
        before = self.tables()
        for spend in (lambda: quote.accept_quote(self.store, self.offer["token"], gaps="照做"), self.raise_cap):
            with self.assertRaisesRegex(ValueError, says):
                spend()
        self.assertEqual(self.tables(), before)

    def raise_cap(self) -> None:
        with d.writing(self.store) as w:
            c = cm.current(self.store)
            cm.grant(w, {**c, "cap_micros": c["cap_micros"] + 1})

    def test_the_copy_must_be_agreed_before_the_same_code_works(self) -> None:
        self.move()
        self.refused("这是一份拷贝：原位置 .*quote 还在，书号相同。两处不能都办")
        self.assertIn(f"原位置 {self.home.resolve()} 还在", place.words(self.store))  # 路径照原样写，大小写不变
        self.assertEqual(quote.make_quote(self.store, gaps="照做")["token"], self.offer["token"])  # 看单子照旧
        self.assertTrue(quote.set_names(self.store, author="甲"))  # 改名不花钱
        self.assertTrue(place.remember(self.store, agreed=True))
        self.assertEqual(place.words(self.store), "")
        self.assertTrue(quote.accept_quote(self.store, quote.make_quote(self.store, gaps="照做")["token"], gaps="照做"))
        home = BookStore.open_book(self.home)
        self.addCleanup(home.close)
        # 一处接过去，代次加一；旧处那一份代次低了，花钱、改书都要先明说接回来
        self.assertEqual([s.get_book_meta()["activation"] for s in (home, self.store)], [1, 2])
        self.assertIn(f"已经改在 {self.store.book_dir.resolve()} 办理", place.words(home))
        self.assertTrue(place.not_here(home))
        self.assertTrue(place.remember(home, agreed=True))
        self.assertEqual((place.words(home), home.get_book_meta()["activation"]), ("", 3))
        self.assertIn("这本书已经改在", place.words(self.store))  # 接回去以后，这一份又停下

    def test_a_lost_or_broken_note_of_who_has_the_book(self) -> None:
        """本机那份登记坏了，分不清哪一份算数，就先不花钱；挪走以后照书里记的原处认。"""
        note = self.tmp / "设置" / place.SEATS
        note.parent.mkdir()
        note.write_text("{坏的", encoding="utf-8")
        self.refused("登记读不出来")
        self.assertEqual(note.read_text(encoding="utf-8"), "{坏的")
        note.unlink()
        self.assertEqual(place.words(self.store), "")

    def test_moved_away_or_from_another_computer(self) -> None:
        self.move(keep=False)
        self.refused("可能是移动过来的")
        with mock.patch.object(place, "_machine", lambda: "0" * 16):
            self.refused("来自别的电脑")
        self.assertFalse(place.remember(self.store))  # 没点头的不许顺手改记
        self.assertTrue(place.moved(self.store))

    def test_orders_already_waiting_are_not_sent_from_the_copy(self) -> None:
        self.assertTrue(quote.accept_quote(self.store, self.offer["token"], gaps="照做"))
        self.disp.create_work_order(order_id="tl_x", round_no=11, process_name="translate", max_cost_micros=100_000,
                                    units=[WorkUnit("U0001", {"source_text": "x"})])
        self.move()
        sent = len(self.fake.get_received_requests())
        for _ in range(2):  # 点继续不等于点头
            self.disp.resume_book()
            BookRunner(self.disp).run_until_idle()
            meta = self.store.get_book_meta()
            self.assertEqual((meta["run_state"], len(self.fake.get_received_requests())), ("paused", sent))
            self.assertIn("两处不能都办", book_app._stop_words(meta["stop_reason"]))
        self.assertEqual(self.store.recompute_summary()["reserved_micros"], 0)
        status = book_app.book_status(self.store, self.tmp / "quote.账", book_app.DEFAULT_CONFIG)  # 看进度不拦
        self.assertIn("这是一份拷贝", status["moved"])

    def test_books_from_before_are_at_home_where_they_are_first_used(self) -> None:
        self.store.conn.execute("DELETE FROM adopted_versions WHERE artifact_kind = ?", (place.KIND,))
        self.move()
        self.assertEqual((place.moved(self.store), place.words(self.store)), (False, ""))
        self.assertTrue(quote.accept_quote(self.store, self.offer["token"], gaps="照做"))
        self.assertTrue(place.remember(self.store))
        self.assertFalse(place.remember(self.store))


if __name__ == "__main__":
    unittest.main()
