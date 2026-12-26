"""读页时五处强行关掉，重开后底本和请求次数都和没关过一样。"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from tests import d_book_scripts as scripts
from tests.d_expected import assert_expected_draft
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.connector import FakeConnector
from xinyiju.d_deliver import read_snapshot
from xinyiju.storage import BookStore

WORKER = Path(__file__).with_name("book_worker.py")


class TestKillAndResume(unittest.TestCase):
    def kill_and_resume(self, kill_at: str) -> None:
        tmp = make_temp_dir("dkill_")
        self.addCleanup(rmtree_safe, tmp)
        book, ledger = tmp / "book", tmp / "ledger.sqlite3"
        BookStore.create_book(
            book, book_id="b", title="b", selected_connector_name="fake_main", selected_model="fake-m1",
            budget_limit_micros=10_000_000, process_models={"reading_review_second": scripts.STRONG},
        ).close()
        fake = FakeConnector("fake_main", ledger_db_path=ledger)
        fake.enqueue(*scripts.happy_steps())
        fake.close()

        def run(*extra: str) -> subprocess.CompletedProcess:
            cmd = [sys.executable, str(WORKER), "--book-dir", str(book), "--ledger", str(ledger), *extra]
            return subprocess.run(cmd, capture_output=True, timeout=120.0)

        killed = run("--kill-at", kill_at)
        self.assertEqual(killed.returncode, 99, killed.stderr.decode("utf-8", "replace"))
        store = BookStore.open_book(book)
        self.assertIsNone(store.get_adopted_artifact("book", artifact_kind="draft_snapshot"))
        store.close()
        resumed = run()
        self.assertEqual(resumed.returncode, 0, resumed.stderr.decode("utf-8", "replace"))

        store = BookStore.open_book(book)
        self.addCleanup(store.close)
        snap = read_snapshot(store)
        assert_expected_draft(self, snap)
        self.assertEqual({s["segment_id"]: s["version_no"] for s in snap["segments"] if s["version_no"] != 1},
                         {"U0003": 2})
        fake = FakeConnector("fake_main", ledger_db_path=ledger)
        self.addCleanup(fake.close)
        self.assertEqual(fake.count_received_requests(), 24)

    def test_killed_after_third_page_image(self) -> None:
        self.kill_and_resume("after_page_3")

    def test_killed_with_seams_open_and_one_page_transcribed(self) -> None:
        self.kill_and_resume("one_transcribe")

    def test_killed_halfway_through_saving_the_sewn_draft(self) -> None:
        self.kill_and_resume("sew_mid")

    def test_killed_with_review_received_but_not_applied(self) -> None:
        self.kill_and_resume("before_apply:2")

    def test_killed_halfway_through_saving_the_applied_draft(self) -> None:
        self.kill_and_resume("apply_mid:2")


if __name__ == "__main__":
    unittest.main()
