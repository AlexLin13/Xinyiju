"""整批交出去的前前后后，在七处真的强行结束进程，再起一个新进程接着办：都不重复提交，不丢成果，不重复入账。

对方收了几批、几件看假服务自己记的；它在测试这一头，不跟着子进程一起没。没有批处理的旧程序不认这些地方，子进程不会以 99 退出，全红。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from collections import Counter
from pathlib import Path

from tests.batch_books import BatchCase, add_orders

WORKER = Path(__file__).with_name("batch_worker.py")
ONE_EACH = {f"U{i:04d}": 1 for i in range(1, 6)}


class KilledAroundABatch(BatchCase):
    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 5)
        self.disp.close()
        self.store.close()

    def process(self, kill_at: str = "-") -> int:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, str(WORKER), str(self.root / "书"), self.service.url, kill_at], capture_output=True, encoding="utf-8", timeout=120, env=env)
        self.assertIn(done.returncode, (0, 99), done.stderr)
        return done.returncode

    def killed(self, at: str) -> None:
        self.assertEqual(self.process(at), 99)

    def look(self) -> None:
        self.store = type(self.store).open_book(self.root / "书")

    def assert_all_done_once(self) -> None:
        """五件都成，对方只收过一批四件、即时一件；每段一版译文；每次发送都照回件结清，没有占着的。"""
        self.look()
        self.assertEqual(set(self.statuses().values()), {"completed"})
        self.assertEqual((len(self.far.batches), sorted(self.batch_units()), self.now_units()), (1, ["U0002", "U0003", "U0004", "U0005"], ["U0001"]))
        self.assertEqual({k: len(self.store.list_artifact_versions(k, artifact_kind="translation")) for k in ONE_EACH}, ONE_EACH)
        summary = self.store.recompute_summary()
        self.assertEqual((summary["reserved_micros"], summary["uncertain_charged_micros"]), (0, 0))
        self.assertEqual(Counter(x[3] for x in self.account())["settled"], 5)
        self.assertEqual(list((self.root / "书" / "batch_tmp").iterdir()), [])

    def test_before_anything_was_said(self) -> None:
        self.killed("batch_claimed")
        self.assertEqual(self.far.batches, [])
        self.process()
        self.assert_all_done_once()
        self.assertEqual(Counter(x[3] for x in self.account())["released"], 4)  # 头一次占的放掉，没有当成结果不明

    def test_written_down_but_not_sent(self) -> None:
        """提交记录写下了，请求没有送出去：程序分不清，所以查过、等过以后整批占住，等读者定，绝不自己再交。"""
        self.killed("batch_recorded")
        self.process()
        self.assertEqual((self.far.batches, self.now_units()), ([], ["U0001"]))
        self.look()
        self.assertEqual((Counter(self.statuses().values()), self.rows("SELECT state FROM batches")), ({"completed": 1, "uncertain": 4}, [("lost",)]))

    def test_sent_without_waiting_for_the_answer(self) -> None:
        self.killed("batch_request_written")
        end = time.monotonic() + 10
        while not self.far.batches and time.monotonic() < end:
            time.sleep(0.05)
        self.process()
        self.assert_all_done_once()

    def test_the_number_came_but_was_not_kept(self) -> None:
        self.killed("batch_id_received")
        self.process()
        self.assert_all_done_once()

    def test_results_came_but_none_was_kept(self) -> None:
        self.killed("batch_results_received")
        self.process()
        self.assert_all_done_once()

    def test_kept_but_not_put_to_use(self) -> None:
        self.killed("batch_reply_persisted")
        self.process()
        self.assert_all_done_once()

    def test_killed_twice_in_a_row(self) -> None:
        self.killed("batch_id_received")
        self.killed("batch_results_received")
        self.process()
        self.assert_all_done_once()


if __name__ == "__main__":
    unittest.main()
