"""五页样书从 PDF 走三个产品入口到网页，核次数、版数和成品。"""

from __future__ import annotations

import unittest
from pathlib import Path

from tests import d_book_scripts as d_scripts
from tests import e_book_runs as runs
from tests import e_book_scripts as e_scripts
from tests.helpers import cache_page_rendering, make_temp_dir, rmtree_safe
from tests.test_integration.test_e_publish import files_of
from xinyiju.connector import FakeConnector


class TestPdfToWeb(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        tmp = make_temp_dir("ebook_")
        self.addCleanup(rmtree_safe, tmp)
        self.book, self.ledger = tmp / "book", tmp / "ledger.sqlite3"

    def make_book(self, *, strong: bool) -> None:
        e_scripts.create_five_page_book(self.book, strong=strong).close()
        fake = FakeConnector("fake_main", ledger_db_path=self.ledger)
        fake.enqueue(*d_scripts.happy_steps(strong), *e_scripts.happy_steps())
        fake.close()
        made = runs.run_whole_book(self.book, self.ledger, new=True)
        self.assertEqual((made.web_version, made.made_now), ("v0001", True))
        self.assertEqual(made.index_path, self.book / "web" / "v0001" / "index.html")

    def assert_nothing_more(self) -> None:
        """办完以后三个入口各再走一次：不再派，实收不变，交回同一版。"""
        def now() -> tuple[list, dict[str, bytes]]:
            return runs.received(self.ledger), files_of(Path(self.book) / "web")

        before = now()
        again = runs.run_whole_book(self.book, self.ledger, new=False)
        self.assertEqual((again.web_version, again.made_now), ("v0001", False))
        self.assertEqual(now(), before)

    def test_default_chain_35_requests(self) -> None:
        self.make_book(strong=False)
        runs.assert_default_chain(self, self.book, self.ledger)
        self.assert_nothing_more()

    def test_stronger_model_37_requests(self) -> None:
        self.make_book(strong=True)
        runs.assert_requests(self, self.ledger, strong=True)
        runs.assert_book_and_web(self, self.book)
        self.assert_nothing_more()


if __name__ == "__main__":
    unittest.main()
