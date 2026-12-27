"""原始文件里有的页，在导入和以后任何一步丢了，都查得出是哪一页。

三处各丢一次，都从命令走，加了确认码也不放行。后两处用已经办到那一步的小存档，不从头跑。
"""

from __future__ import annotations

import hashlib
import shutil
import unittest
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium

from tests import e_book_scripts as e_scripts
from tests import e_publish_books as books
from tests import f_book_runs as f
from tests.helpers import cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju import book_app
from xinyiju.page_images import render_full_page
from xinyiju.storage import BookStore

ANY_CODE = ("--确认缺项", "0123456789ab")


class TestMissingPage(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        self.tmp = make_temp_dir("fgate3_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.ledger = self.tmp / "收件"

    def assert_no_web(self, book: Path) -> None:
        """没有正式版，也没有登记过。"""
        web = book / "web"
        self.assertEqual([p.name for p in web.iterdir() if p.name.startswith("v")] if web.exists() else [], [])
        self.assertEqual(f.rows(book, "SELECT 1 FROM artifact_versions WHERE artifact_kind = 'web_version'"), [])

    def test_third_page_picture_in_the_second_place(self) -> None:
        """出页图时丢了第 2 页，第 3 页的画面顶在它的位置上：说第 2 页，一次请求也没发。"""
        third = render_full_page(f.PDF.read_bytes(), 3).png_bytes
        real = BookStore.add_original

        def add(store, original_id, filename, data, *args, **kwargs):
            return real(store, original_id, filename, third if original_id == "page_img_p2" else data, *args, **kwargs)

        book = self.tmp / "书"
        with_ledger = ("--收件记录", self.ledger)
        with mock.patch.object(BookStore, "add_original", add):
            code, said = f.command("开办", f.PDF, book, "--书名", "薄线集", *with_ledger)
        self.assertEqual(code, 6, said)
        self.assertIn("第 2 页", said)
        self.assertNotRegex(said, r"第 [1345] 页")
        # 换错的图已经存下，不再动手脚也照样拦住；给了确认码也一样
        for more in ((), ANY_CODE):
            code, said = f.command("继续", book, *with_ledger, *more)
            self.assertEqual(code, 6, said)
            self.assertIn("第 2 页", said)
        self.assertEqual(f.command("网页", book, *ANY_CODE)[0], 3)
        self.assertEqual(f.rows(book, "SELECT 1 FROM artifact_versions WHERE artifact_kind = 'page_manifest'"), [])
        self.assertEqual(f.rows(book, "SELECT 1 FROM work_orders"), [])
        self.assertEqual(f.received(self.ledger), [])
        self.assert_no_web(book)

    def test_segments_of_page_five_lost_at_handover(self) -> None:
        """第 5 页的应办记录和照录的块都在，翻译取到的段少了 U0019 至 U0022：说第 5 页，翻译 0 次。"""
        book = Path(shutil.copytree(e_scripts.five_page_template(), self.tmp / "书"))
        f.put_scripts(self.ledger, *e_scripts.happy_steps())
        real, lost = book_app.take_draft, {"U0019", "U0020", "U0021", "U0022"}

        def short(store):
            draft = real(store)
            self.assertLessEqual(lost, {s["segment_id"] for s in draft["segments"]})
            return {**draft, "segments": [s for s in draft["segments"] if s["segment_id"] not in lost]}

        go_on = ("继续", book, "--收件记录", self.ledger)
        with mock.patch.object(book_app, "take_draft", short):
            for more in ((), ANY_CODE):
                code, said = f.run(*go_on, *more)
                self.assertEqual(code, 6, said)
                self.assertIn("第 5 页", said)
                self.assertNotRegex(said, r"第 [1-4] 页")
            self.assertEqual(f.run("网页", book, *ANY_CODE)[0], 3)
        self.assertEqual(f.received(self.ledger), [])
        self.assertEqual(f.rows(book, "SELECT 1 FROM work_orders WHERE order_id LIKE 'tl_%'"), [])
        self.assert_no_web(book)
        # 取到的是全的就接得下去
        self.assertEqual(f.run(*go_on)[0], 0)

    def test_fourth_page_picture_lost_before_the_final_check(self) -> None:
        """网页写好、核对以前，临时文件夹里少了第 4 页的原页图，书的原件不动：说第 4 页。"""
        store = books.open_translated(self, books.FIVE)
        store.close()
        book = Path(store.book_dir)
        f.put_scripts(self.ledger)
        originals = {p.name: p.read_bytes() for p in (book / "originals").iterdir()}
        taken: list[Path] = []

        def lose(point: str) -> None:
            if point == "web_staged":
                (page,) = (book / "web").glob(".staging-*/pages/page-0004.png")
                page.unlink()
                taken.append(page)

        go_on = ("继续", book, "--收件记录", self.ledger)
        for more in ((), ANY_CODE):
            code, said = f.run(*go_on, *more, fault_hook=lose)
            self.assertEqual(code, 6, said)
            self.assertIn("第 4 页", said)
            self.assertNotRegex(said, r"第 [1235] 页")
            self.assert_no_web(book)
        self.assertNotEqual(f.run("网页", book, *ANY_CODE, fault_hook=lose)[0], 0)
        self.assert_no_web(book)
        self.assertEqual(len(taken), 3)  # 依据没变，网页续的是同一次，照样核不过；不另起
        self.assertEqual(f.rows(book, "SELECT COUNT(*) FROM artifact_versions WHERE artifact_kind = 'web_request'"), [(1,)])
        self.assertEqual({p.name: p.read_bytes() for p in (book / "originals").iterdir()}, originals)
        self.assertEqual(f.run(*go_on)[0], 0)  # 图没再丢就出得来

    def test_a_pdf_of_four_pages_is_not_called_short(self) -> None:
        """本来就只有前 4 页的 PDF：导入到应办页单为止，正好第 1 至 4 页，不说缺页，0 次。正式命令照样不收。"""
        pdf = self.tmp / "前四页.pdf"
        source, short = pdfium.PdfDocument(f.PDF.read_bytes()), pdfium.PdfDocument.new()
        try:
            short.import_pages(source, [0, 1, 2, 3])
            short.save(pdf)
        finally:
            short.close()
            source.close()
        book = self.tmp / "书"
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        manifest = book_app.import_pdf(pdf, book, title="四页", ledger=self.ledger,
                                       seams=f.make_seams(accepted=frozenset({digest})))
        self.assertEqual([(p["source_page_no"], p["page_id"]) for p in manifest["pages"]],
                         [(1, "p1"), (2, "p2"), (3, "p3"), (4, "p4")])
        self.assertEqual(manifest["page_count"], 4)
        self.assertEqual(f.rows(book, "SELECT 1 FROM work_orders"), [])
        self.assertEqual(f.received(self.ledger), [])
        code, said = f.command("进度", book)
        self.assertEqual(code, 0, said)
        self.assertIn("页：共 4 页，原页图出了 4 张", said)
        self.assertNotRegex(said, "缺页|少了|第 5 页|没抄出来：")

        code, said = f.command("开办", pdf, self.tmp / "另一本", "--书名", "四页", "--收件记录", self.tmp / "另一份")
        self.assertEqual(code, 2, said)
        self.assertIn("它只能办这一份", said)
        self.assertFalse((self.tmp / "另一本").exists())
        self.assertFalse((self.tmp / "另一份").exists())


if __name__ == "__main__":
    unittest.main()
