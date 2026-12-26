"""读者的一次性决定：用一次就没了，改不了，删不掉，双击只算一条。"""

from __future__ import annotations

import sqlite3
import unittest

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import decisions
from xinyiju.storage import BookStore


class TestDecisions(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("decisions_")
        self.addCleanup(rmtree_safe, self.root)
        self.store = self.book("一")

    def book(self, name: str) -> BookStore:
        store = BookStore.create_book(self.root / name, book_id="same", title="同名书", selected_connector_name="fake_main",
                                      selected_model="fake-m1", budget_limit_micros=1000)
        self.addCleanup(store.close)
        return store

    def test_a_yes_is_spent_once_and_a_double_click_is_the_same_yes(self) -> None:
        with self.store.immediate_transaction() as conn:
            first, fresh = decisions.record(conn, decisions.REISSUE, "att_1", "abc", {"再占": 7})
            again, second = decisions.record(conn, decisions.REISSUE, "att_1", "abc", {"再占": 7})
        self.assertEqual((fresh, second, first.number), (True, False, again.number))
        with self.store.immediate_transaction() as conn:
            self.assertIsNone(decisions.unused(conn, decisions.REISSUE, "att_2"))
            decisions.use(conn, decisions.unused(conn, decisions.REISSUE, "att_1"), "att_9")
        with self.assertRaises(RuntimeError), self.store.immediate_transaction() as conn:
            decisions.use(conn, first, "att_10")
        with self.store.immediate_transaction() as conn:
            back, fresh = decisions.record(conn, decisions.REISSUE, "att_1", "abc", {"再占": 7})
            self.assertEqual((fresh, back.used_for), (False, "att_9"))  # 旧标签页再点，不会又多出一次
            self.assertIsNone(decisions.unused(conn, decisions.REISSUE, "att_1"))

    def test_the_book_refuses_to_rewrite_or_forget_a_decision(self) -> None:
        with self.store.immediate_transaction() as conn:
            decisions.record(conn, decisions.SIGN, "开工单", "abc", {"上限": 5})
        for words in ("UPDATE decisions SET detail_json = '{}'", "UPDATE decisions SET used_at = 1.0, token = 'x'", "DELETE FROM decisions"):
            with self.subTest(words), self.assertRaises(sqlite3.IntegrityError):
                self.store.conn.execute(words)

    def test_two_books_with_the_same_name_and_number_are_told_apart(self) -> None:
        self.assertNotEqual(decisions.identity(self.store), decisions.identity(self.book("二")))


if __name__ == "__main__":
    unittest.main()
