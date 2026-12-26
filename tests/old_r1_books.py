"""五本结构 2 的合成旧书，解到临时夹里用。不含用例。

书是当时的旧程序真造的，造法和每本的状态见 tests/fixtures/old_books/README.md；
读数.json 是旧程序造完那一刻自己读出来的总账、单位、行数和每个文件的散列。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "old_books" / "r1"
TOLD = json.loads((FIXTURES / "读数.json").read_text(encoding="utf-8"))["书"]


def files(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


class OldBooks(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("r1_")
        self.addCleanup(rmtree_safe, self.root)
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        home.start()
        self.addCleanup(home.stop)
        self.shelf = self.root / "书架"
        self.shelf.mkdir()

    def old(self, name: str) -> Path:
        with zipfile.ZipFile(FIXTURES / f"{name}.zip") as packed:
            packed.extractall(self.shelf)
        return self.shelf / name

    def peek(self, database: Path, *, with_log: bool = True) -> sqlite3.Connection:
        """只读地看一份拷贝，原书不碰。with_log=False 时不带日志，看没并进库的那部分在不在日志里。"""
        room = make_temp_dir("look_")
        self.addCleanup(rmtree_safe, room)
        for path in (database, database.with_name(database.name + "-wal")):
            if path.is_file() and (with_log or path == database):
                shutil.copyfile(path, room / path.name)
        conn = sqlite3.connect(room / database.name)
        self.addCleanup(conn.close)
        conn.execute("PRAGMA query_only = 1")
        conn.row_factory = sqlite3.Row
        return conn
