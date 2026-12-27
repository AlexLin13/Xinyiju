"""跑手的判法：超时只报警、卡死点名中止、全量档已并入关口、和本机上一次比。只用临时目录里的假仓和假结果。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from scripts import run_tests
from tests.test_repo_checks import test_run_journal as base

# 卡住的那条自己还起了一个进程：中止时要一起收掉
STUCK = '''import subprocess, sys, time, unittest
class T(unittest.TestCase):
    def test_1_ok(self): pass
    def test_2_stuck(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        open("child.pid", "w").write(str(child.pid))
        time.sleep(300)
    def test_3_ok(self): pass
    def test_4_ok(self): pass
'''


def gone(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False
    import ctypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)  # 只要“等它结束”的权限
    if not handle:
        return True
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 10_000) == 0
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


class TestAlarmOnly(base.JournalCase):
    def test_slow_but_all_right_passes_with_a_warning(self) -> None:
        with mock.patch.dict(run_tests.TIER_ALARM_SECONDS, {"fast": 0.0}):
            code, out = self.run_main(["a", "b"], "--tier", "fast", "--journal", str(self.journal))
        self.assertEqual(code, 0, out)
        self.assertIn("结果：**通过**", out)
        self.assertIn("超过报警线", out)
        plan, *_, end = self.events()
        self.assertEqual((plan["alarm_only"], end["over_limit"], end["passed"]), (True, True, True))
        ok, said = run_tests.read_journal(self.journal)
        self.assertTrue(ok, said)
        self.assertTrue(any(x.startswith("预算：超过（只报警）") for x in said), said)

    def test_compares_with_the_last_run_on_this_machine(self) -> None:
        code, out = self.run_main(["a", "b"], "--tier", "fast")
        self.assertIn("没有上一次记录", out)
        code, out = self.run_main(["a", "b", "c"], "--tier", "fast")
        self.assertEqual(code, 0, out)
        self.assertIn("与本机上一次相比", out)
        self.assertIn("用例净增：`+1`", out)
        kept = json.loads((self.tmp / "上次.json").read_text(encoding="utf-8"))
        self.assertEqual(kept["fast"]["cases"], 4)  # 三条假的加仓库检查一条
        self.run_main(["a"], "--module", "storage")  # 只点一个模块不算一档，不冲掉记录
        self.assertEqual(json.loads((self.tmp / "上次.json").read_text(encoding="utf-8")), kept)

    def test_full_tier_says_where_it_went_and_runs_nothing(self) -> None:
        with mock.patch.object(run_tests, "_run_one_test_worker", side_effect=AssertionError("开跑了")), \
                mock.patch.object(run_tests.sys, "argv", ["run_tests.py", "--tier", "full"]), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            run_tests.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--tier gate", err.getvalue())


class TestStuck(base.JournalCase):
    def make_repo(self) -> Path:
        self.run_real("--help")  # 先搭好假仓
        repo = self.tmp / "repo"
        (repo / "tests" / "test_storage" / "test_fake.py").write_text(STUCK, encoding="utf-8")
        return repo

    def test_the_stuck_one_is_stopped_named_and_leaves_nobody_behind(self) -> None:
        repo = self.make_repo()
        ids = ["tests.test_storage.test_fake.T.test_" + x for x in ("1_ok", "2_stuck", "3_ok", "4_ok")]
        for workers in ("2", "1"):  # 5 秒：上限从起进程算起，再短，忙的机器上会把正常的也当成卡死
            with self.subTest(workers=workers):
                self.journal = self.tmp / f"卡{workers}.jsonl"
                ran = self.run_real("--module", "storage", "--workers", workers, "--hang-seconds", "5",
                                    "--journal", str(self.journal))
                self.assertEqual(ran.returncode, 1, ran.stderr)
                self.assertIn(ids[1], ran.stdout)
                self.assertIn("超过防卡死上限", ran.stdout)
                results = {e["test_id"]: e["passed"] for e in self.events() if e["event"] == "result"}
                # 小池换一个进程接着跑完；单进程只能到卡住那条为止
                expected = ids if workers == "2" else ids[:2]
                self.assertEqual(results, {i: i != ids[1] for i in expected})
                self.assertFalse(run_tests.read_journal(self.journal)[0])
                self.assertTrue(gone(int((repo / "child.pid").read_text())), "卡住那条起的进程还活着")


if __name__ == "__main__":
    unittest.main()
