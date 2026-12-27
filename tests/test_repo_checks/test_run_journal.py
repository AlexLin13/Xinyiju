"""运行器的逐项记录（--journal）：有结果的留得住，没结果的不冒充通过。只用临时目录里的假仓和假结果。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts import run_tests
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe

FAKE_TESTS = '''import os, unittest
class T(unittest.TestCase):
    def test_1_ok(self): pass
    def test_2_bad(self): self.assertEqual("应当", "实际")
    def test_3(self): {third}
    def test_4_ok(self): pass
'''
FAKE = "tests.test_{}.test_fake.T.test_"


class JournalCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("journal_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.journal = self.tmp / "首跑.jsonl"
        # 假跑的用时不记进本机的记录
        patcher = mock.patch.dict(os.environ, {"XINYIJU_TEST_HISTORY": str(self.tmp / "上次.json")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_real(self, *args: str) -> subprocess.CompletedProcess:
        """在假仓里用原入口真跑：storage 四条都跑得完，resume 的第三条让所在进程当场退出。"""
        repo = self.tmp / "repo"
        if not repo.exists():
            for name in ("scripts/run_tests.py", "src/xinyiju/repo_checks.py"):
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO_ROOT / name, repo / name)
            for module, third in (("storage", "pass"), ("resume", "os._exit(7)")):
                folder = repo / "tests" / f"test_{module}"
                folder.mkdir(parents=True)
                (folder / "__init__.py").write_bytes(b"")
                (folder / "test_fake.py").write_text(FAKE_TESTS.format(third=third), encoding="utf-8")
            for package in ("tests", "src/xinyiju"):
                (repo / package / "__init__.py").write_bytes(b"")
        return subprocess.run([sys.executable, "scripts/run_tests.py", *args], cwd=repo, capture_output=True,
                              encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60)

    def run_main(self, ids: list[str], *args: str, bad: tuple[str, ...] = ()) -> tuple[int, str]:
        """只把找测试和跑一条换成假的，其余走真的 main。"""
        def one(test_id: str) -> run_tests.SingleTestOutcome:
            return run_tests.SingleTestOutcome(test_id, test_id not in bad, 0.0, "断言不对" if test_id in bad else "")

        out = io.StringIO()
        with mock.patch.object(run_tests, "discover_test_ids", lambda modules: list(ids)), \
                mock.patch.object(run_tests, "_run_one_test_worker", one), \
                mock.patch.object(sys, "argv", ["run_tests.py", "--workers", "1", *args]), \
                contextlib.redirect_stdout(out):
            return run_tests.main(), out.getvalue()

    def events(self) -> list[dict]:
        return [json.loads(line) for line in self.journal.read_bytes().splitlines()]


class TestRunJournal(JournalCase):
    def test_gbk_console_keeps_failure_detail_and_end(self) -> None:
        report = self.tmp / "失败.md"
        raw = io.BytesIO()
        detail = "原文 › 后文"
        failed = run_tests.SingleTestOutcome("example", False, 0.0, detail)
        args = ["run_tests.py", "--test", "example", "--report", str(report), "--journal", str(self.journal)]
        with io.TextIOWrapper(raw, encoding="gbk", write_through=True) as out, \
                contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", args), \
                mock.patch.object(run_tests, "_run_one_test_worker", return_value=failed):
            self.assertEqual(run_tests.main(), 1)
            self.assertIn(r"原文 \u203a 后文", raw.getvalue().decode("gbk"))
        self.assertIn(detail, report.read_text(encoding="utf-8"))
        plan, result, end = self.events()
        self.assertEqual((plan["order"], result["detail"]), (["example"], detail))
        self.assertEqual((end["event"], end["failed"], end["passed"]), ("end", 1, False))
        self.assertFalse(run_tests.read_journal(self.journal)[0])

    def test_pool_failure_is_found_and_rerun_without_hiding_it(self) -> None:
        """小池里真跑：计划是洗过的次序，失败点得到名；补查另记一份，首跑那份一个字节不变，照样不算通过。"""
        order = ["--module", "storage", "--workers", "2", "--order", "random", "--seed", "7"]
        ran = self.run_real(*order, "--journal", str(self.journal), "--report", str(self.tmp / "r.md"))
        self.assertEqual(ran.returncode, 1, ran.stderr)
        plan, *results, end = self.events()
        ids = [FAKE.format("storage") + x for x in ("1_ok", "2_bad", "3", "4_ok")]
        shuffled = list(ids)
        run_tests.random.Random(7).shuffle(shuffled)
        self.assertEqual((plan["order"], plan["seed"], plan["workers"]), (shuffled, 7, 2))
        self.assertEqual(plan["command"][1:7], order[:6])
        self.assertEqual({r["test_id"]: r["passed"] for r in results}, {i: i != ids[1] for i in ids})
        self.assertEqual((end["event"], end["failed"], end["over_limit"], end["passed"]), ("end", 1, False, False))
        self.assertIn("失败 `1` 条", (self.tmp / "r.md").read_text(encoding="utf-8"))
        ok, said = run_tests.read_journal(self.journal)
        self.assertFalse(ok)
        self.assertIn("最先收到的失败：" + ids[1], said)
        self.assertIn("  AssertionError: '应当' != '实际'", said)

        first = self.journal.read_bytes()
        again = self.tmp / "首跑.补查1.jsonl"
        self.assertEqual(self.run_real("--test", ids[0], "--journal", str(again)).returncode, 0)
        self.assertTrue(run_tests.read_journal(again)[0])
        self.assertEqual(self.journal.read_bytes(), first)

    def test_killed_run_keeps_what_was_written_and_calls_the_rest_unknown(self) -> None:
        """真让进程退出。单进程时父进程一起没了；小池时死的是工作进程，父进程报错退出。"""
        ids = [FAKE.format("resume") + x for x in ("1_ok", "2_bad", "3", "4_ok")]
        for workers, code in (("1", 7), ("2", 1)):
            with self.subTest(workers=workers):
                self.journal = self.tmp / f"断{workers}.jsonl"
                ran = self.run_real("--module", "resume", "--workers", workers, "--journal", str(self.journal))
                self.assertEqual(ran.returncode, code, ran.stderr)
                plan, *results = self.events()
                self.assertEqual(plan["order"], ids)
                self.assertNotIn("end", [r["event"] for r in results])
                if workers == "1":
                    self.assertEqual([(r["test_id"], r["passed"]) for r in results], [(ids[0], True), (ids[1], False)])
                ok, said = run_tests.read_journal(self.journal)
                self.assertFalse(ok)
                self.assertIn("没有正常收尾", said)
                self.assertIn("无结果，启动情况未知：--test " + ids[2], said)

    def test_refuses_paths_that_are_taken_or_wrong_before_running(self) -> None:
        taken = self.tmp / "旧件.md"
        taken.write_text("旧", encoding="utf-8")
        inside = REPO_ROOT / "不该出现.jsonl"
        for journal, report in ((taken, None), (taken, taken), (self.tmp / "r.md", self.tmp / "R.MD"),
                                (inside, None), (self.tmp / "没有这个目录" / "a.jsonl", None), (self.tmp, None)):
            with self.subTest(journal=journal.name), contextlib.redirect_stderr(io.StringIO()) as err:
                with mock.patch.object(run_tests, "_run_one_test_worker", side_effect=AssertionError("开跑了")), \
                        mock.patch.object(sys, "argv", ["run_tests.py", "--test", "x", "--journal", str(journal),
                                                        *(["--report", str(report)] if report else [])]), \
                        self.assertRaises(SystemExit) as stopped:
                    run_tests.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn("没有开跑", err.getvalue())
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["旧件.md"])
        self.assertEqual(taken.read_text(encoding="utf-8"), "旧")
        self.assertFalse(inside.exists())

        sub = self.tmp / "sub"
        sub.mkdir()
        self.journal = sub / "log"

        def enter_sub(test_id: str) -> run_tests.SingleTestOutcome:
            os.chdir(sub)
            return run_tests.SingleTestOutcome(test_id, True, 0.0, "")

        original_dir = Path.cwd()
        try:
            os.chdir(self.tmp)
            with mock.patch.object(run_tests, "_run_one_test_worker", side_effect=enter_sub), \
                    mock.patch.object(sys, "argv", ["run_tests.py", "--workers", "1", "--test", "a",
                                                    "--journal", "sub/log", "--report", "log"]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                code = run_tests.main()
        finally:
            os.chdir(original_dir)

        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("通过 `1` 条", (self.tmp / "log").read_text(encoding="utf-8"))
        plan, result, end = self.events()
        self.assertEqual((plan["event"], plan["order"]), ("plan", ["a"]))
        self.assertEqual((result["event"], result["test_id"], result["passed"]), ("result", "a", True))
        self.assertEqual((end["event"], end["passed"]), ("end", True))

    def test_incomplete_or_doubtful_records_never_pass(self) -> None:
        code, out = self.run_main(["a", "b"], "--module", "storage", "--journal", str(self.journal))
        self.assertEqual((code, run_tests.read_journal(self.journal)[0]), (0, True), out)
        plan, a, b, end = self.journal.read_bytes().splitlines(keepends=True)
        stranger = b.replace(b'"test_id": "b"', b'"test_id": "c"')
        slow = end.replace(b'"over_limit": false, "passed": true', b'"over_limit": true, "passed": false')
        for what, lines, words in (
            ("缺一项", [plan, a, end], "无结果，启动情况未知：--test b"),
            ("重复", [plan, a, b, b, end], "结果重复：b"),
            ("不认识", [plan, a, b, stranger, end], "计划里没有这一项：c"),
            ("没收尾", [plan, a, b], "没有正常收尾"),
            ("收尾后又写", [plan, a, end, b], "没有正常收尾"),
            ("收尾截断", [plan, a, b, end[:-9]], "最后一行没写完"),
            ("中间坏一行", [plan, a, b"\x00\n", b, end], "第 3 行读不懂"),
            ("两份计划", [plan, a, b, plan, end], "不能算通过：开头没有唯一的一份计划"),
            ("空文件", [], "不能算通过：开头没有唯一的一份计划"),
            ("超时", [plan, a, b, slow], "超过用时上限"),
        ):
            with self.subTest(what):
                self.assertNotIn(b"".join(lines), (plan + a + b + end,))
                self.journal.write_bytes(b"".join(lines))
                ok, said = run_tests.read_journal(self.journal)
                self.assertFalse(ok)
                self.assertIn(words, said)

    def read_changed(self, rows: list[dict], at: int = 0, **new: object) -> tuple[bool, list[str]]:
        """在副本上只改一行里的几个字段，写成记录再读。"""
        rows = json.loads(json.dumps(rows))
        rows[at].update(new)
        self.journal.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return run_tests.read_journal(self.journal)

    def test_function_budget_and_record_are_told_apart(self) -> None:
        """旧记录（计划里没有 alarm_only，超时算不过）照旧读：功能对不对、用时超没超、记录可不可信，三句话各说各的。"""
        self.run_main(["a", "b"], "--tier", "fast", "--journal", str(self.journal))
        good = self.events()
        self.journal = self.tmp / "一败.jsonl"
        self.run_main(["a", "b"], "--tier", "fast", "--journal", str(self.journal), bad=("b",))
        bad = self.events()
        self.journal = self.tmp / "无限额.jsonl"
        self.run_main(["a", "b"], "--module", "storage", "--journal", str(self.journal))
        free = self.events()
        for rows in (good, bad, free):
            del rows[0]["alarm_only"]
        good[0]["limit_seconds"] = bad[0]["limit_seconds"] = 60.0
        self.journal = self.tmp / "副本.jsonl"
        slow = {"over_limit": True, "passed": False}
        whole, broken = "记录：完整，前后一致", "记录：有问题，或者不完整"
        for what, rows, end, ok, words in (
            ("刚好没超", good, {"seconds": 60.0}, True, ["功能：全对", "预算：合格", whole]),
            ("微超，舍入后同是 60", good, {"seconds": 60.0, **slow}, False, ["功能：全对", "预算：超过", whole]),
            ("零失败真超限", good, {"seconds": 64.625, **slow}, False, ["功能：全对", "预算：超过", whole]),
            ("失败又超限", bad, {"seconds": 64.625, **slow}, False,
             ["功能：有失败", "预算：超过", whole, "最先收到的失败：b", "失败，可点跑：--test b"]),
            ("没设上限", free, {"seconds": 9999.0}, True, ["功能：全对", "预算：不适用", whole]),
            ("记了 65 秒还说没超", good, {"seconds": 65}, False, ["功能：不能说全对", "预算：未知", broken, "收尾的用时和超限"]),
            ("记了 59 秒却说超了", good, {"seconds": 59, **slow}, False, ["预算：未知", broken, "收尾的用时和超限"]),
            ("没设上限却说超了", free, slow, False, ["预算：未知", broken, "收尾的用时和超限"]),
            ("超了还判通过", good, {"seconds": 65, "over_limit": True}, False, ["预算：未知", broken, "收尾的判定"]),
        ):
            with self.subTest(what):
                got, said = self.read_changed(rows, -1, **end)
                self.assertIs(got, ok, said)
                for word in words:
                    self.assertTrue(any(x.startswith(word) for x in said), (word, said))

    def test_rows_the_runner_never_writes_are_named_and_not_counted(self) -> None:
        """字段类型不对、事件不认识：不抛错，说出第几行，不拿它凑数；计划坏了就不推缺哪几项。"""
        self.run_main(["a", "b"], "--tier", "fast", "--journal", str(self.journal), bad=("b",))
        rows = self.events()
        for at, field, value in (
            (0, "event", "abort"), (0, "order", None), (0, "order", []), (0, "merged", []), (0, "merged", {"a": 3}),
            (0, "limit_seconds", True), (0, "limit_seconds", "60"),
            (1, "event", ["result"]), (1, "test_id", ["a"]), (1, "passed", 1), (1, "seconds", -0.1), (1, "seconds", True),
            (2, "detail", None), (4, "seconds", float("nan")), (4, "seconds", float("inf")), (4, "failed", True),
        ):
            with self.subTest(at=at, field=field, value=value):
                ok, said = self.read_changed(rows, at, **{field: value})
                self.assertFalse(ok)
                self.assertTrue(any(x.startswith(f"第 {at + 1} 行") for x in said), said)
                self.assertEqual("失败，可点跑：--test b" in said, at != 2)
                unknown = [x for x in said if x.startswith("无结果")]
                self.assertEqual(unknown, [f"无结果，启动情况未知：--test {'ab'[at - 1]}"] if at in (1, 2) else [])

        self.journal = self.tmp / "全过.jsonl"
        self.run_main(["a", "b"], "--tier", "fast", "--journal", str(self.journal))
        good = self.events()
        ok, said = self.read_changed([*good[:2], {"event": "abort"}, *good[2:]])
        self.assertFalse(ok)
        self.assertIn("第 3 行不认识这种事件：'abort'", said)
        self.assertIn("功能：不能说全对，收到成功 3 项，失败 0 项", said)
        twice = self.journal.read_bytes().replace(b'"passed": true, "seconds"', b'"passed": false, "passed": true, "seconds"', 1)
        self.journal.write_bytes(twice)
        ok, said = run_tests.read_journal(self.journal)
        self.assertFalse(ok)
        self.assertIn("第 2 行读不懂", said)
        ok, said = self.read_changed(good, merged={"没这条": ["x"]})
        self.assertFalse(ok)
        self.assertIn("合办的主项不在计划里：没这条", said)

    def test_combined_parts_and_unlimited_budget_cannot_contradict_the_plan(self) -> None:
        self.run_main(["a", "b"], "--module", "storage", "--journal", str(self.journal))
        good = self.events()
        self.journal = self.tmp / "副本.jsonl"
        self.assertTrue(self.read_changed(good, merged={"a": ["x"], "b": ["y", "z"]})[0])
        for merged in ({"a": ["a"]}, {"a": ["b"]}, {"a": []}, {"a": [" "]},
                       {"a": ["x", "x"]}, {"a": ["x"], "b": ["x"]}):
            with self.subTest(merged=merged):
                ok, said = self.read_changed(good, merged=merged)
                self.assertFalse(ok)
                self.assertTrue(any(line.startswith("合办") for line in said), said)

        ok, said = self.read_changed(good, -1, over_limit=True, passed=False)
        self.assertFalse(ok)
        self.assertIn("预算：未知", said)
        self.assertEqual(said[-2:], ["计划没有上限，下一行只是错误的收尾声明，不能据此认定超限。", "超过用时上限"])

    def test_failed_combined_item_leaves_its_parts_unknown(self) -> None:
        """五页合办那条没过，合进去的三段不知道验到哪里；过了才跟着算。"""
        prefix = "tests.test_integration."
        main_id = prefix + ("test_d_book.TestWholeBook."
                            "test_without_the_stronger_model_22_requests_and_bad_page_image_blocks_delivery")
        parts = [prefix + "test_e_book.TestPdfToWeb.test_default_chain_35_requests",
                 prefix + "test_f_commands.TestOneCommand.test_pdf_to_web_then_continue_then_new_version",
                 prefix + "test_f_commands.TestTwoWindows.test_kill_stop_move_and_continue"]
        for bad, code in (((main_id,), 1), ((), 0)):
            with self.subTest(bad=bad):
                self.journal = self.tmp / f"合办{code}.jsonl"
                self.assertEqual(self.run_main([main_id, *parts, "z"], "--module", "integration",
                                               "--journal", str(self.journal), bad=bad)[0], code)
                plan = self.events()[0]
                self.assertEqual((plan["order"], plan["merged"]), ([main_id, "z"], {main_id: parts}))
                said = run_tests.read_journal(self.journal)[1]
                self.assertEqual([x for x in said if x.startswith("合办没过")],
                                 [f"合办没过，这一段验到没有未知：--test {i}" for i in parts] if bad else [])

    def test_record_that_cannot_be_written_fails_the_run_but_not_the_report(self) -> None:
        """模拟盘写满：第二条结果写到一半失败。测试跑完，原报告照出，退出码不能是 0。"""
        real = run_tests.RunJournal.__init__

        def full_disk(journal, *args) -> None:
            real(journal, *args)
            raw, count = journal.file, iter(range(99))
            self.addCleanup(raw.close)
            journal.file = mock.Mock(close=raw.close)
            journal.file.write = lambda data: raw.write(data if next(count) < 2 else data[:5])

        report = self.tmp / "r.md"
        with mock.patch.object(run_tests.RunJournal, "__init__", full_disk):
            code, out = self.run_main(["a", "b", "c"], "--module", "storage", "--journal", str(self.journal),
                                      "--report", str(report))
        self.assertEqual(code, 1)
        self.assertIn("通过 `3` 条", report.read_text(encoding="utf-8"))
        self.assertIn("从这里起没有记", out)
        ok, said = run_tests.read_journal(self.journal)
        self.assertFalse(ok)
        self.assertIn("无结果，启动情况未知：--test c", said)


if __name__ == "__main__":
    unittest.main()
