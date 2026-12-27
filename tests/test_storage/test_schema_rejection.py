"""只认现在的两个结构号：别的号一律拒开，书夹里一个字节不动。书现做、把号改掉，不留旧书样本。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, plain_segment, rmtree_safe
from xinyiju import book_app, bookshelf
from xinyiju.storage import BookStore, UnsupportedSchemaError

PLAIN, GUARDED = 6, 7  # 现在的号：平常的、开着金额保护的
OLD = (4, 5)  # v1.1.0 的号：平常的、开着金额保护的
# 子进程建书，再把一段话或者结构号只写进没有并库的日志里就强行结束
_CUT_OFF = (
    "import json, os, sys\n"
    "from xinyiju.storage import BookStore\n"
    "st = BookStore.create_book(sys.argv[1], book_id='cut', title='强杀', "
    "selected_connector_name='fake_main', selected_model='fake-m1', budget_limit_micros=500000)\n"
    "st.checkpoint()\n"
    "st.conn.execute('PRAGMA wal_autocheckpoint = 0;')\n"
    "st.save_and_adopt_artifact(artifact_id='U1', artifact_kind='segment', content=json.loads(sys.argv[2]), reason='wal_write')\n"
    "if sys.argv[3]:\n"
    "    st.conn.execute('PRAGMA user_version = ' + sys.argv[3])\n"
    "os._exit(0)\n"
)


def seen(folder: Path) -> dict[str, bytes | None]:
    """书夹里的每一样：文件记字节，文件夹只记名字。"""
    return {p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else None for p in sorted(folder.rglob("*"))}


class TestSchemaNumbers(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("schema_")
        self.addCleanup(rmtree_safe, self.root)

    def book(self, name: str, version: int | None = None) -> Path:
        folder = self.root / name
        store = BookStore.create_book(folder, book_id="b", title="书", selected_connector_name="fake_main",
                                      selected_model="fake-m1", budget_limit_micros=1_000_000)
        store.save_and_adopt_artifact(artifact_id="U0001", artifact_kind="segment", content=plain_segment("U0001", "原文"), reason="init")
        store.close()
        if version is not None:
            with closing(sqlite3.connect(folder / "book.sqlite3")) as conn:
                conn.execute(f"PRAGMA user_version = {version}")
        return folder

    def cut_off(self, name: str, version: str = "") -> Path:
        folder = self.root / name
        subprocess.run([sys.executable, "-c", _CUT_OFF, str(folder), json.dumps(plain_segment("U1", "from_wal")), version],
                       env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}, check=True, timeout=30.0)
        self.assertGreater((folder / "book.sqlite3-wal").stat().st_size, 0)
        return folder

    def refused_at_every_door(self, source: Path) -> None:
        for door in ("open_book", "open", "conn", "reading", "_writing", "_for_making", "bookshelf"):
            with self.subTest(source.name, door=door):
                folder = self.root / f"试_{source.name}_{door}"
                shutil.copytree(source, folder)
                before = seen(folder)
                store = None
                try:
                    if door == "bookshelf":
                        self.assertIn("不支持", bookshelf._look_at(folder)["problem"])
                    elif door in ("reading", "_writing", "_for_making"):
                        with self.assertRaisesRegex(book_app.Halt, "不支持"), getattr(book_app, door)(folder):
                            self.fail("不该打开")
                    else:
                        with self.assertRaisesRegex(UnsupportedSchemaError, "不支持"):
                            if door == "open_book":
                                store = BookStore.open_book(folder)
                            elif door == "open":
                                store = BookStore(folder)
                                store.open()
                            else:
                                store = BookStore(folder)
                                _ = store.conn
                finally:
                    if store is not None:
                        store.close(do_checkpoint=False)
                self.assertEqual(seen(folder), before)

    def test_books_with_the_old_numbers_are_refused_untouched(self) -> None:
        for version in OLD:
            self.refused_at_every_door(self.book(f"旧号{version}", version))

    def test_numbers_nobody_wrote_are_refused_even_if_the_shape_looks_right(self) -> None:
        for version in (0, 3, 8):
            self.refused_at_every_door(self.book(f"别的号{version}", version))

    def test_an_old_number_still_in_the_unmerged_log_is_seen(self) -> None:
        for version in OLD:
            self.refused_at_every_door(self.cut_off(f"日志里{version}", str(version)))

    def test_both_current_numbers_open(self) -> None:
        for version in (PLAIN, GUARDED):
            with self.subTest(version):
                folder = self.book(f"现号{version}", version)
                store = BookStore.open_book(folder)
                self.addCleanup(store.close)
                self.assertEqual(store.get_adopted_artifact("U0001", artifact_kind="segment").content["text"], "原文")
                self.assertEqual(bookshelf._look_at(folder)["problem"], "")

    def test_a_new_book_is_numbered_and_one_cut_off_reopens(self) -> None:
        with closing(sqlite3.connect(self.book("新建") / "book.sqlite3")) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], PLAIN)
        store = BookStore.open_book(self.cut_off("强杀"))
        self.addCleanup(store.close)
        self.assertEqual(store.get_adopted_artifact("U1", artifact_kind="segment").content["text"], "from_wal")


if __name__ == "__main__":
    unittest.main()
