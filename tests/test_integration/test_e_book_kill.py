"""从翻译到出网页，七处强行关掉，重开后网页逐字节、请求次数都和没关过一样。

书先办到交底本、回件排进账本，做成模板；模板和没关过的那一趟一个进程各办一次，每处复制一份来关。
"""

from __future__ import annotations

import atexit
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from tests import e_book_scripts as e_scripts
from tests.e_book_runs import (
    assert_default_chain,
    open_book_and_dispatcher,
    received,
    translation_versions,
)
from tests.helpers import cache_page_rendering, make_temp_dir, rmtree_safe
from tests.test_integration.test_e_publish import current_state, files_of, web_names
from xinyiju.d_draft import adopted
from xinyiju.e_store import current_web_request, web_requests
from xinyiju.storage import BookStore

WORKER = Path(__file__).with_name("e_book_worker.py")
TRANSLATED, REVIEWED, RETRANSLATED, ALL = 26, 32, 33, 35  # 各步收完时的实收，读页那 22 次在内

_made: dict[str, Path] = {}


def copy_of(name: str) -> Path:
    root = make_temp_dir("ekill_")
    shutil.copytree(_made[name], root, dirs_exist_ok=True)
    return root


def run(root: Path, kill_at: str = "") -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(WORKER), "--book-dir", str(root / "book"), "--ledger", str(root / "ledger.sqlite3"),
           "--kill-at", kill_at]
    return subprocess.run(cmd, capture_output=True, timeout=120.0)


def outcome(root: Path) -> dict[str, Any]:
    """最后要和没关过的那一趟比的东西。"""
    store = BookStore.open_book(root / "book")
    try:
        return {
            "网页目录": files_of(root / "book" / "web"),
            "实收": sorted((r["order_id"], r["step_no"], r["attempt_reason"], json.dumps(r["sent_units"]))
                         for r in received(root / "ledger.sqlite3")),
            "译文版数": translation_versions(store),
            "落笔记录": len(adopted(store, "translation_apply")),
            "制作请求": web_requests(store),
            "网页版本": {name: r["state"] for name, r in adopted(store, "web_version").items()},
        }
    finally:
        store.close()


class TestKillAndResume(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        if "模板" not in _made:
            root = make_temp_dir("ekill_tpl_")
            atexit.register(rmtree_safe, root)
            e_scripts.create_five_page_book(root / "book").close()
            store, fake, disp = open_book_and_dispatcher(root / "book", root / "ledger.sqlite3")
            try:
                e_scripts.read_five_pages(store, fake, disp)
                fake.enqueue(*e_scripts.happy_steps())
            finally:
                disp.close()
                fake.close()
                store.close()
            _made["模板"] = root
        if "没关过" not in _made:
            root = copy_of("模板")
            atexit.register(rmtree_safe, root)
            done = run(root)
            self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
            assert_default_chain(self, root / "book", root / "ledger.sqlite3")
            _made["没关过"] = root

    def start(self) -> None:
        self.root = copy_of("模板")
        self.addCleanup(rmtree_safe, self.root)

    def kill(self, kill_at: str, *, requests: int, applied: int, versions: int) -> dict[str, int]:
        """关在这一处，核关掉以后留在盘上的；交回子进程关以前自己看到的数。"""
        killed = run(self.root, kill_at)
        self.assertEqual(killed.returncode, 99, killed.stderr.decode("utf-8", "replace"))
        self.assertEqual(len(received(self.root / "ledger.sqlite3")), requests)
        self.store = BookStore.open_book(self.root / "book")
        self.addCleanup(self.store.close)
        self.assertEqual(len(adopted(self.store, "translation_apply")), applied)
        self.assertEqual(sum(translation_versions(self.store).values()), versions)
        return json.loads(killed.stdout)

    def orders(self, *prefixes: str) -> dict[str, str]:
        rows = self.store.conn.execute("SELECT order_id, status FROM work_orders ORDER BY order_id")
        return {r["order_id"]: r["status"] for r in rows if r["order_id"].startswith(prefixes)}

    def assert_no_web_yet(self) -> None:
        self.assertIsNone(current_web_request(self.store))
        self.assertEqual(web_names(self.store), [])

    def staged_files(self) -> dict[str, bytes]:
        """只有一份暂存，没有正式版，也没有版本记录；交回暂存里的文件。"""
        self.assertEqual(current_state(self.store), ("M0001", "未制完"))
        self.assertEqual(adopted(self.store, "web_version"), {})
        (name,) = web_names(self.store)
        self.assertTrue(name.startswith(".staging-"), name)
        return files_of(self.root / "book" / "web" / name)

    def finished_files(self) -> dict[str, bytes]:
        return files_of(_made["没关过"] / "book" / "web" / "v0001")

    def resume(self) -> None:
        self.store.close()
        resumed = run(self.root)
        self.assertEqual(resumed.returncode, 0, resumed.stderr.decode("utf-8", "replace"))
        got, want = outcome(self.root), outcome(_made["没关过"])
        self.assertEqual(len(got["实收"]), ALL)
        self.assertEqual(len(got["制作请求"]), 1)
        self.assertEqual(sorted(p.name for p in (self.root / "book" / "web").iterdir()), ["v0001"])
        for key in want:
            self.assertTrue(got[key] == want[key], f"{key}和没关过的不一样")

    def test_killed_translated_but_no_copyedit_sent(self) -> None:
        self.start()
        self.kill("e_translated", requests=TRANSLATED, applied=0, versions=22)
        self.assertEqual(self.orders("tl_"), {f"tl_{lead}": "completed" for lead in e_scripts.BATCHES})
        self.assertEqual(self.orders("ce_", "tv1_"), {})
        self.assert_no_web_yet()
        self.resume()

    def assert_reviewed_not_applied(self) -> None:
        self.assertEqual(self.orders("tv1_"), {"tv1_U0001": "completed", "tv1_U0019": "completed"})
        self.assertEqual(self.orders("rt_"), {})
        self.assert_no_web_yet()

    def test_killed_with_review_received_but_not_applied(self) -> None:
        self.start()
        seen = self.kill("e_before_apply", requests=REVIEWED, applied=0, versions=22)
        self.assertEqual(seen, {"applied": 0, "versions": 22})
        self.assert_reviewed_not_applied()
        self.resume()

    def kill_halfway_through_applying(self) -> None:
        seen = self.kill("e_apply_mid", requests=REVIEWED, applied=0, versions=22)
        self.assertEqual(seen, {"applied": 1, "versions": 23})  # 关的时候已经写了一部分，关掉以后一点不留
        self.assert_reviewed_not_applied()

    def test_killed_halfway_through_applying(self) -> None:
        self.start()
        self.kill_halfway_through_applying()
        self.resume()

    def test_killed_retranslated_but_no_recheck_sent(self) -> None:
        self.start()
        self.kill("e_retranslated", requests=RETRANSLATED, applied=3, versions=24)
        self.assertEqual(self.orders("rt_"), {"rt_U0020": "completed"})
        self.assertEqual(self.orders("ce2_", "tv2_"), {})
        self.assert_no_web_yet()
        self.resume()

    def test_killed_halfway_through_writing_the_web(self) -> None:
        self.start()
        self.kill("web_writing:4", requests=ALL, applied=4, versions=25)
        whole, half = self.finished_files(), self.staged_files()
        self.assertEqual(len(half), 4)
        (cut,) = [name for name, data in half.items() if data != whole[name]]
        self.assertEqual(half[cut], whole[cut][:len(whole[cut]) // 2])
        self.resume()

    def kill_checked_but_not_published(self) -> None:
        self.kill("web_checked", requests=ALL, applied=4, versions=25)
        self.assertTrue(self.staged_files() == self.finished_files())

    def test_killed_checked_but_not_published(self) -> None:
        self.start()
        self.kill_checked_but_not_published()
        self.resume()

    def test_killed_renamed_but_not_recorded(self) -> None:
        self.start()
        self.kill("web_renamed", requests=ALL, applied=4, versions=25)
        self.assertEqual(current_state(self.store), ("M0001", "准备发布"))
        self.assertEqual(web_names(self.store), ["v0001"])
        self.assertTrue(files_of(self.root / "book" / "web" / "v0001") == self.finished_files())
        self.resume()

    def test_killed_twice(self) -> None:
        self.start()
        self.kill_halfway_through_applying()
        self.store.close()
        self.kill_checked_but_not_published()
        self.resume()


if __name__ == "__main__":
    unittest.main()
