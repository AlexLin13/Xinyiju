"""测试运行器。

支持：
- --module <模块名>：只跑这一个模块的测试；
- --tier fast（快检）、gate（关口）；过不过只看对错，总用时超过报警线只报警，并和本机上一次比；
- 一条测试超过防卡死上限（--hang-seconds）就中止它和它起的进程，判败并点名；
- --test <完整测试ID>：单独运行任意一条测试；
- --order sequential|random --seed <整数>：支持随机次序执行；
- --workers <N>：默认多进程并行执行，各测试隔离环境变量与临时文件夹；
- 计时，列出最慢 10 项和用例净增数，可选输出 Markdown 报告；本机记录放在仓库和产品设置夹之外；
- --journal <仓库外的新文件>：开跑前写计划，每收到一项结果追加一行，断了也能查到哪几项有结果。
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import multiprocessing.connection
import os
import random
import re
import signal
import subprocess
import sys
import threading
import time
import unittest
import uuid
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for p in (str(REPO_ROOT), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from xinyiju.repo_checks import check_repository


MODULE_DIRS: dict[str, str] = {
    "registry": "tests/test_registry",
    "storage": "tests/test_storage",
    "connector": "tests/test_connector",
    "dispatch": "tests/test_dispatch",
    "resume": "tests/test_resume",
    "page_images": "tests/test_page_images",
    "repo_checks": "tests/test_repo_checks",
    "translate": "tests/test_translate",
    "web": "tests/test_web",
    "intake": "tests/test_intake",
    "desktop": "tests/test_desktop",
    "integration": "tests/test_integration",
}

FAST_MODULES: tuple[str, ...] = (
    "registry",
    "storage",
    "connector",
    "dispatch",
    "resume",
    "page_images",
    "repo_checks",
    "translate",
    "web",
    "intake",
    "desktop",
)
GATE_MODULES: tuple[str, ...] = FAST_MODULES + ("integration",)

# 总用时的报警线：超了只说一声，不判败
TIER_ALARM_SECONDS: dict[str, float] = {
    "fast": 120.0,
    "gate": 600.0,
}
# 单条测试的防卡死上限。开发机上最慢的一条约 105 秒，这里留足给慢机器，只拦真卡死的
HANG_SECONDS = 900.0

REPO_RULE_TEST_ID = "__repo_checks__.rule3_and_rule4_scan"


@dataclass(frozen=True)
class SingleTestOutcome:
    test_id: str
    passed: bool
    duration_seconds: float
    detail: str = ""
    hung: bool = False


def _flatten_suite(suite: unittest.TestSuite) -> list[str]:
    ids: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(_flatten_suite(item))
        else:
            ids.append(item.id())
    return ids


def discover_test_ids(modules: tuple[str, ...]) -> list[str]:
    loader = unittest.TestLoader()
    found: list[str] = []
    for mod in modules:
        mod_path = REPO_ROOT / MODULE_DIRS[mod]
        if not mod_path.exists():
            continue
        suite = loader.discover(start_dir=str(mod_path), top_level_dir=str(REPO_ROOT))
        found.extend(_flatten_suite(suite))
    return sorted(found)


def _run_one_test_worker(test_id: str) -> SingleTestOutcome:
    """在独立进程中执行单条测试并精确计时。"""
    t0 = time.perf_counter()
    if test_id == REPO_RULE_TEST_ID:
        violations = check_repository(REPO_ROOT)
        dt = time.perf_counter() - t0
        if not violations:
            return SingleTestOutcome(test_id=test_id, passed=True, duration_seconds=dt)
        lines = [f"[{v.rule}] {v.rel_path}:{v.line_no} {v.message}" for v in violations]
        return SingleTestOutcome(
            test_id=test_id,
            passed=False,
            duration_seconds=dt,
            detail="\n".join(lines),
        )

    loader = unittest.TestLoader()
    try:
        suite = loader.loadTestsFromName(test_id)
    except Exception as exc:
        dt = time.perf_counter() - t0
        return SingleTestOutcome(test_id=test_id, passed=False, duration_seconds=dt, detail=f"加载测试失败：{exc}")

    result = unittest.TestResult()
    suite.run(result)
    dt = time.perf_counter() - t0
    if result.wasSuccessful() and result.testsRun == 1 and not result.skipped:
        return SingleTestOutcome(test_id=test_id, passed=True, duration_seconds=dt)

    details: list[str] = []
    for _, tb in result.failures + result.errors:
        details.append(tb)
    if result.testsRun != 1 and not details:
        details.append(f"预期运行 1 条测试，实际运行 {result.testsRun} 条")
    return SingleTestOutcome(
        test_id=test_id,
        passed=False,
        duration_seconds=dt,
        detail="\n".join(details),
    )


class _Job:
    """Windows 作业对象：装进来的进程和它们以后起的进程，一次收掉；本进程退出时系统也照收。"""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                        ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("processes", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.GetCurrentProcess.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateJobObjectW(None, None)
        info = Extended()
        info.basic.flags = 0x2000  # 句柄一关就杀光
        if not self.handle or not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "建不了作业对象")

    def add(self, process_handle: int) -> bool:
        return bool(self.api.AssignProcessToJobObject(self.handle, process_handle))


_self_job: _Job | None = None


def _contain_self() -> None:
    """命令行真跑时把自己装进一个作业：不论怎样退出，起过的进程都不留下。句柄要一直拿着。"""
    global _self_job
    if os.name != "nt":
        return
    try:
        job = _Job()
        if job.add(job.api.GetCurrentProcess()):
            _self_job = job
    except OSError:
        pass  # 装不进去照常跑，逐个工作进程的作业还在


def _worker_main(conn: Any) -> None:
    if os.name != "nt":
        os.setsid()
    try:
        while (test_id := conn.recv()) is not None:
            conn.send(_run_one_test_worker(test_id))
    except (EOFError, KeyboardInterrupt):
        pass


class _Worker:
    """一个工作进程，一次交给它一条。单独装一个作业，卡住时连它起的进程一起收。"""

    def __init__(self) -> None:
        self.conn, theirs = multiprocessing.Pipe()
        self.process = multiprocessing.Process(target=_worker_main, args=(theirs,))
        self.process.start()
        theirs.close()
        self.job = None
        if os.name == "nt":
            job = _Job()
            if job.add(self.process.sentinel):
                self.job = job
        self.test_id, self.since = "", 0.0

    def give(self, queue: deque[str]) -> None:
        self.test_id = queue.popleft() if queue else ""
        if self.test_id:
            self.since = time.monotonic()
            self.conn.send(self.test_id)

    def kill(self) -> None:
        if self.job:
            self.job.api.TerminateJobObject(self.job.handle, 1)
            self.job.api.CloseHandle(self.job.handle)
            self.job = None
        elif self.process.is_alive():
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.process.pid)], capture_output=True)
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    self.process.kill()  # 还没来得及自立一组
        self.process.join(10)
        self.conn.close()


def _hung_outcome(test_id: str, seconds: float, limit: float) -> SingleTestOutcome:
    return SingleTestOutcome(test_id, False, seconds,
                             f"TimeoutError: 超过防卡死上限 {limit:g} 秒还没完，已中止", hung=True)


def _run_pool(test_ids: list[str], workers: int, hang_seconds: float,
              collect: Callable[[SingleTestOutcome], None]) -> None:
    queue = deque(test_ids)
    pool: list[_Worker] = []
    clean = False
    try:
        for _ in range(workers):
            pool.append(_Worker())
            pool[-1].give(queue)
        while busy := [w for w in pool if w.test_id]:
            wait = max(0.0, min(w.since + hang_seconds for w in busy) - time.monotonic())
            multiprocessing.connection.wait([x for w in busy for x in (w.conn, w.process.sentinel)], wait)
            for worker in busy:
                alive = worker.process.is_alive()  # 先看死活再看回话，免得刚交完就退的被当成中途退出
                try:
                    outcome = worker.conn.recv() if worker.conn.poll() else None
                except (EOFError, OSError):
                    outcome, alive = None, False
                    worker.process.join(10)
                if outcome is not None:
                    collect(outcome)
                    worker.give(queue)
                elif not alive:
                    raise RuntimeError(f"工作进程中途退出（退出码 {worker.process.exitcode}），当时在跑 {worker.test_id}")
                elif time.monotonic() - worker.since >= hang_seconds:
                    worker.kill()
                    collect(_hung_outcome(worker.test_id, time.monotonic() - worker.since, hang_seconds))
                    pool.remove(worker)
                    if queue:
                        pool.append(_Worker())
                        pool[-1].give(queue)
        clean = True
    finally:
        if clean:
            for worker in pool:
                try:
                    worker.conn.send(None)
                except OSError:
                    pass  # 已经自己退了
            end = time.monotonic() + 60  # 给收尾的清理留时间；到时还不走的照杀
            for worker in pool:
                worker.process.join(max(0.0, end - time.monotonic()))
        for worker in pool:
            worker.kill()


def _run_here(test_ids: list[str], hang_seconds: float, collect: Callable[[SingleTestOutcome], None]) -> None:
    """单进程就在本进程里跑。卡死的那条没法单独中止，记下名字以后整趟结束，后面的算没跑。"""
    for test_id in test_ids:
        def give_up(name: str = test_id) -> None:
            collect(_hung_outcome(name, hang_seconds, hang_seconds))
            _print_report(f"未通过：卡死 {name}，超过防卡死上限 {hang_seconds:g} 秒，本趟到此中止")
            sys.stdout.flush()
            os._exit(1)

        watch = threading.Timer(hang_seconds, give_up)
        watch.daemon = True
        watch.start()
        try:
            collect(_run_one_test_worker(test_id))
        finally:
            watch.cancel()


def history_path() -> Path:
    """本机上各档上一次的用时和条数。不在仓库里，也不在产品的设置夹和书架里。"""
    chosen = os.environ.get("XINYIJU_TEST_HISTORY")
    if chosen:
        return Path(chosen)
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / ".cache") / "xinyiju-run-tests" / "last.json"


def swap_history(tier: str, now: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """交回（上一次，记不下时的说明），并把这一次记上。记录读不懂就当没有。"""
    path = history_path()
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(kept, dict)
    except (OSError, ValueError, AssertionError):
        kept = {}
    before = kept.get(tier)
    if not (isinstance(before, dict) and type(before.get("seconds")) in (int, float) and type(before.get("cases")) is int):
        before = None
    try:
        if path.resolve().is_relative_to(REPO_ROOT):
            raise OSError("记录要放在仓库外面")
        path.parent.mkdir(parents=True, exist_ok=True)
        half = path.with_name(path.name + ".new")
        half.write_text(json.dumps({**kept, tier: now}, ensure_ascii=False), encoding="utf-8")
        os.replace(half, path)
    except OSError as exc:
        return before, f"这一次的用时没记下来：{exc}"
    return before, ""


def format_report_markdown(
    *,
    label: str,
    order_mode: str,
    seed: int | None,
    workers: int,
    limit_seconds: float | None,
    total_wall_seconds: float,
    outcomes: list[SingleTestOutcome],
    notes: list[str] | None = None,
    cases: int | None = None,
    previous: dict[str, Any] | None = None,
) -> str:
    passed_count = sum(1 for o in outcomes if o.passed)
    failed_list = [o for o in outcomes if not o.passed]
    over_limit = limit_seconds is not None and total_wall_seconds > limit_seconds
    slowest = sorted(outcomes, key=lambda o: o.duration_seconds, reverse=True)[:10]

    lines: list[str] = [
        f"## 测试报告：{label}",
        "",
        f"- 结果：**{'未通过' if failed_list else '通过'}**（只看对错）",
        f"- 次序模式：`{order_mode}`" + (f"（seed=`{seed}`）" if seed is not None else ""),
        f"- 并行度：`{workers}` 进程",
        f"- 实测总用时：`{total_wall_seconds:.3f}s`",
        f"- 条数统计：共 `{len(outcomes)}` 条，通过 `{passed_count}` 条，失败 `{len(failed_list)}` 条",
    ]
    if limit_seconds is not None:
        lines.append(f"- 超时：" + (f"**超过报警线 `{limit_seconds:.1f}s`**（只报警，不判败）" if over_limit
                                   else f"没有超过报警线 `{limit_seconds:.1f}s`"))
    if cases is not None:
        if previous is None:
            lines.append(f"- 与本机上一次相比：没有上一次记录（本次发现 `{cases}` 条）")
        else:
            gap = total_wall_seconds - previous["seconds"]
            percent = f"，{gap / previous['seconds']:+.0%}" if previous["seconds"] else ""
            lines.append(f"- 与本机上一次相比：{'慢' if gap >= 0 else '快'}了 `{abs(gap):.1f}s`{percent}"
                         f"（上次 `{previous['seconds']:.1f}s`，{previous.get('workers', '?')} 进程，{previous.get('when', '时间不详')}）")
            lines.append(f"- 用例净增：`{cases - previous['cases']:+d}`（上次 `{previous['cases']}` 条，本次 `{cases}` 条）")
    lines += [f"- 卡死：`{o.test_id}`" for o in outcomes if o.hung]
    if notes:
        for n in notes:
            lines.append(f"- 说明：{n}")
    lines.append("")
    lines.append("### 最慢 10 项")
    lines.append("")
    lines.append("| 排名 | 测试项 | 用时 (s) | 状态 |")
    lines.append("|---:|---|---:|---|")
    for rank, item in enumerate(slowest, start=1):
        lines.append(
            f"| {rank} | `{item.test_id}` | {item.duration_seconds:.3f} | {'PASS' if item.passed else 'FAIL'} |"
        )
    if failed_list:
        lines.append("")
        lines.append("### 失败明细")
        lines.append("")
        for item in failed_list:
            lines.append(f"#### `{item.test_id}` ({item.duration_seconds:.3f}s)")
            lines.append("```text")
            lines.append(item.detail.strip())
            lines.append("```")
    lines.append("")
    return "\n".join(lines)


class RunJournal:
    """逐项记录，一行一条 JSON：plan 一条，每收到一项结果 result 一条，正常收尾 end 一条。只由父进程写。

    写失败就停记，测试照跑；没有 end 的记录不算数。
    """

    def __init__(self, path: Path, report: Path | None) -> None:
        if path.resolve().is_relative_to(REPO_ROOT):
            raise OSError(f"记录要放在仓库外面：{path}")
        self.path, self.error = path.resolve(), ""
        self.file = open(path, "xb", buffering=0)  # 已有的文件一律不碰
        if report is not None and report.exists() and os.path.samefile(report, path):
            self.file.close()
            path.unlink()  # 刚由自己建的空文件
            raise OSError(f"记录和报告不能是同一个文件：{path}")

    def write(self, event: str, **fields: Any) -> None:
        if self.error:
            return
        line = json.dumps({"event": event, **fields}, ensure_ascii=False) + "\n"
        data = line.encode("utf-8", errors="backslashreplace")
        try:
            if self.file.write(data) != len(data):
                raise OSError("只写进去一部分")
        except OSError as exc:
            self.error = f"记录写不进去，从这里起没有记：{exc}"

    def result(self, outcome: SingleTestOutcome) -> None:
        self.write("result", test_id=outcome.test_id, passed=outcome.passed,
                   seconds=round(outcome.duration_seconds, 3), detail=outcome.detail)


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("同一个字段写了两遍")  # 前一个说失败、后一个说通过，不能只信后一个
    return dict(pairs)


def _journal_fault(event: Any) -> str:
    """一行记录照写端的格式核一遍：合格交回空串，不合格说清哪里不对。"""
    def seconds(x: Any) -> bool:
        return type(x) in (int, float) and 0 <= x < float("inf")  # 布尔值、NaN 都不算数

    def texts(x: Any) -> bool:
        return isinstance(x, list) and all(isinstance(i, str) for i in x)

    def flag(x: Any) -> bool:
        return isinstance(x, bool)

    fields: dict[str, dict[str, Any]] = {
        "plan": {"order": lambda x: texts(x) and x, "limit_seconds": lambda x: x is None or seconds(x),
                 "merged": lambda x: isinstance(x, dict) and all(texts(v) for v in x.values())},
        "result": {"test_id": lambda x: isinstance(x, str), "passed": flag, "seconds": seconds,
                   "detail": lambda x: isinstance(x, str)},
        "end": {"seconds": seconds, "failed": lambda x: type(x) is int, "over_limit": flag, "passed": flag},
    }
    if not isinstance(event, dict) or "event" not in event:
        return "读不懂"
    kind = event["event"]
    if not isinstance(kind, str) or kind not in fields:
        return f"不认识这种事件：{kind!r}"
    bad = [name for name, fits in fields[kind].items() if name not in event or not fits(event[name])]
    if kind == "plan" and "alarm_only" in event and not flag(event["alarm_only"]):
        bad.append("alarm_only")  # 旧记录没有这一项
    which = f"（{event['test_id']}）" if isinstance(event.get("test_id"), str) else ""
    return f"不算数，{kind}{which} 的 {'、'.join(bad)} 不对" if bad else ""


def read_journal(path: str | Path) -> tuple[bool, list[str]]:
    """读一份记录，交回（能不能算通过，逐行说明）。只认记录里写着的，没写的一律算未知。

    功能、预算、记录分开说。计划里写了 alarm_only 的，超时只报警，功能和记录过了就算通过；
    没写的是旧记录，照旧超时不算通过。前后一致证明不了原件没被换过。
    """
    events: list[dict[str, Any]] = []
    problems: list[str] = []
    lines = Path(path).read_bytes().split(b"\n")
    torn, last = lines.pop(), 0
    if torn:
        problems.append("最后一行没写完")
    for no, line in enumerate(lines, start=1):
        try:
            event = json.loads(line, object_pairs_hook=_no_repeated_keys)
        except (ValueError, RecursionError):
            event = None
        fault = _journal_fault(event)
        if fault:
            problems.append(f"第 {no} 行{fault}")
        else:
            events.append(event)
            last = no
    kinds = [e["event"] for e in events]
    results = [e for e in events if e["event"] == "result"]
    failed = [e for e in results if not e["passed"]]
    got = Counter(e["test_id"] for e in results)
    problems += [f"结果重复：{i}" for i, n in got.items() if n > 1]
    passed = set(got) - {e["test_id"] for e in failed}
    # 没有可用的计划就推不出缺了哪几项，只报已经收到的
    plan = events[0] if kinds[:1] == ["plan"] and kinds.count("plan") == 1 else None
    order, merged = (plan["order"], plan["merged"]) if plan else ([], {})
    alarm = bool(plan and plan.get("alarm_only"))
    missing = [i for i in order if i not in got]
    over, budget, notes = False, "未知", []
    if plan:
        problems += [f"计划里重复：{i}" for i, n in Counter(order).items() if n > 1]
        problems += [f"计划里没有这一项：{i}" for i in got if i not in order]
        problems += [f"合办的主项不在计划里：{i}" for i in merged if i not in order]
        problems += [f"合办的主项没有子项：{i}" for i, parts in merged.items() if not parts]
        children = Counter(i for parts in merged.values() for i in parts)
        problems += [f"合办的子项重复：{i}" for i, n in children.items() if n > 1]
        problems += [f"合办的子项也在独立计划里：{i}" for i in children if i in order]
        if any(not i.strip() for i in children):
            problems.append("合办的子项名称为空")
        passed &= set(order)
        limit = plan["limit_seconds"]
        if limit is None:
            budget = "不适用，没有设上限"
        if kinds.count("end") != 1 or kinds[-1] != "end" or last != len(lines) or torn:
            problems.append("没有正常收尾")
        else:
            end = events[-1]
            over, used, wrong = end["over_limit"], end["seconds"], []
            # 写端先拿原值和上限比，再舍入到三位：正好等于上限时超没超只有标志知道
            clash = over if limit is None else used != round(limit, 3) and over is not (used > round(limit, 3))
            if clash:
                wrong.append(f"收尾的用时和超限标志对不上：上限 {limit}，用时 {used}，标志是{'超了' if over else '没超'}")
            if end["failed"] != len(failed):
                wrong.append("收尾和逐项结果对不上")
            if end["passed"] is not (not failed and (alarm or not over)):
                wrong.append("收尾的判定和失败、超限对不上")
            problems += wrong
            if wrong:
                budget = "未知"
            elif limit is not None:
                word = ("超过（只报警）" if alarm else "超过") if over else "合格"
                budget = f"{word}，用时 {used} 秒，{'报警线' if alarm else '上限'} {limit} 秒"
            if over and (limit is None or not clash):
                if limit is None:
                    notes.append("计划没有上限，下一行只是错误的收尾声明，不能据此认定超限。")
                notes.append("超过用时报警线，不影响对错" if alarm and limit is not None else "超过用时上限")
    sound = plan is not None and not (problems or missing)
    ok = sound and not failed and (alarm or not over)
    verdict = "通过" if ok else "不能算通过"
    said = "全对" if sound and not failed else "有失败" if failed else "不能说全对"
    out = [f"{verdict}：计划 {len(order)} 项，有结果 {len(got)} 项，失败 {len(failed)} 项，无结果 {len(missing)} 项"
           if plan else f"{verdict}：开头没有唯一的一份计划",
           f"功能：{said}，收到成功 {len(passed)} 项，失败 {len(failed)} 项",
           f"预算：{budget}",
           f"记录：{'完整，前后一致' if sound else '有问题，或者不完整'}", *problems, *notes]
    if failed:
        lines = failed[0]["detail"].strip().splitlines() or ["没有留下错误信息"]
        named = [x for x in lines if re.match(r"[\w.]*(Error|Exception)\b", x)]
        out += [f"最先收到的失败：{failed[0]['test_id']}", f"  {(named or lines)[-1]}"]
    out += [f"失败，可点跑：--test {e['test_id']}" for e in failed]
    out += [f"无结果，启动情况未知：--test {i}" for i in missing]
    for main_id, parts in merged.items():
        if main_id not in passed:
            out += [f"合办没过，这一段验到没有未知：--test {i}" for i in parts]
    return ok, out


def _print_report(text: str) -> None:
    """控制台可能只支持 GBK。仅转义它显示不了的字符，文件保留原文。"""
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding:
        text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    print(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="新译局测试运行器")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tier", choices=["fast", "gate", "full"], help="测试档位：fast / gate（full 已并入 gate）")
    group.add_argument("--module", choices=sorted(MODULE_DIRS.keys()), help="只跑一个模块的测试")
    group.add_argument("--test", help="单独运行指定一条测试的完整 ID")

    parser.add_argument("--order", choices=["sequential", "random"], default="sequential")
    parser.add_argument("--seed", type=int, default=None, help="随机次序种子")
    parser.add_argument(
        "--workers",
        type=int,
        default=min(max(os.cpu_count() or 2, 2), 6),
        help="并行 worker 进程数（默认自动并行）",
    )
    parser.add_argument("--hang-seconds", type=float, default=HANG_SECONDS, help="单条测试的防卡死上限（秒）")
    parser.add_argument("--report", default=None, help="将格式化 Markdown 报告写入指定文件")
    parser.add_argument("--journal", default=None, help="逐项记录写入仓外的新文件（JSON Lines），已有的文件不覆盖")
    args = parser.parse_args()
    if args.tier == "full":
        parser.error("“全量”（full）已并入“关口”，请改用 --tier gate；这次什么也没有跑")
    if not args.hang_seconds > 0:
        parser.error("--hang-seconds 要大于 0")

    journal_path = Path(args.journal).absolute() if args.journal else None
    report_path = Path(args.report) if args.report else None
    if journal_path is not None and report_path is not None:
        report_path = report_path.absolute()

    notes: list[str] = []
    merged: dict[str, list[str]] = {}
    limit_seconds: float | None = None
    if args.test:
        test_ids = [args.test]
        label = f"单条测试 {args.test}"
        workers = 1
    elif args.module:
        test_ids = discover_test_ids((args.module,))
        if args.module == "repo_checks":
            test_ids.append(REPO_RULE_TEST_ID)
        label = f"模块测试 {args.module}"
        workers = max(1, min(args.workers, len(test_ids) or 1))
    else:
        limit_seconds = TIER_ALARM_SECONDS[args.tier]
        if args.tier == "fast":
            test_ids = discover_test_ids(FAST_MODULES) + [REPO_RULE_TEST_ID]
            label = "快检（fast）"
        else:
            test_ids = discover_test_ids(GATE_MODULES) + [REPO_RULE_TEST_ID]
            label = "关口（gate）"
        workers = max(1, min(args.workers, len(test_ids) or 1))

    # 点名单跑时各用各的剧本。批量跑时共用两本隔离的假书，
    # 重入、重出、停办搬家这几项检查在合办项里直接做，报告里写明并到了哪里。
    cases = len(test_ids)  # 合办以前数，增减才对得上
    if not args.test and (args.module == "integration" or args.tier == "gate"):
        prefix = "tests.test_integration."
        combined = prefix + "test_d_book.TestWholeBook.test_without_the_stronger_model_22_requests_and_bad_page_image_blocks_delivery"
        parts = [
            prefix + "test_e_book.TestPdfToWeb.test_default_chain_35_requests",
            prefix + "test_f_commands.TestOneCommand.test_pdf_to_web_then_continue_then_new_version",
            prefix + "test_f_commands.TestTwoWindows.test_kill_stop_move_and_continue",
        ]
        for name in [combined, *parts]:
            if test_ids.count(name) != 1:
                raise RuntimeError(f"合办前必须恰好发现一次：{name}")
        notes.append(f"五页合办 {combined} 同时核对以下三项的断言，按一条计时，原名可单跑。")
        for name in parts:
            notes.append(f"合入五页正常与第一关：{name}")
            test_ids.remove(name)
        merged[combined] = parts

    if not test_ids:
        print("FAIL: 未发现任何测试项")
        return 1

    seed_used = args.seed
    if args.order == "random":
        if seed_used is None:
            seed_used = int(time.time() * 1000) % 100_000
        rng = random.Random(seed_used)
        rng.shuffle(test_ids)

    journal: RunJournal | None = None
    if journal_path is not None:
        try:
            journal = RunJournal(journal_path, report_path)
        except OSError as exc:
            parser.error(f"没有开跑，--journal 用不了：{exc}")
        journal.write("plan", run_id=uuid.uuid4().hex, started=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                      command=sys.argv, label=label, order_mode=args.order, seed=seed_used, workers=workers,
                      limit_seconds=limit_seconds, alarm_only=True, merged=merged, order=test_ids)

    wall_start = time.perf_counter()
    outcomes: list[SingleTestOutcome] = []

    def collect(outcome: SingleTestOutcome) -> None:
        outcomes.append(outcome)
        if journal:
            journal.result(outcome)

    if workers == 1:
        _run_here(test_ids, args.hang_seconds, collect)
    else:
        _run_pool(test_ids, workers, args.hang_seconds, collect)
    total_wall = time.perf_counter() - wall_start

    previous = None
    if args.tier:
        previous, trouble = swap_history(args.tier, {"seconds": round(total_wall, 3), "cases": cases, "workers": workers,
                                                     "when": time.strftime("%Y-%m-%d %H:%M")})
        if trouble:
            notes.append(trouble)

    report_md = format_report_markdown(
        label=label,
        order_mode=args.order,
        seed=seed_used,
        workers=workers,
        limit_seconds=limit_seconds,
        total_wall_seconds=total_wall,
        outcomes=outcomes,
        notes=notes,
        cases=cases if args.tier else None,
        previous=previous,
    )

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report_md, encoding="utf-8")

    failed = [o for o in outcomes if not o.passed]
    over_limit = limit_seconds is not None and total_wall > limit_seconds
    code = 1 if failed else 0
    messages = [report_md]
    if journal:
        journal.write("end", seconds=round(total_wall, 3), failed=len(failed), over_limit=over_limit, passed=code == 0)
        journal.file.close()
        ok, said = read_journal(journal.path)
        messages.append("\n".join([f"逐项记录：{args.journal}", *([journal.error] if journal.error else []), said[0]]))
        code = 0 if ok and code == 0 and not journal.error else 1
    for message in messages:
        _print_report(message)
    return code


if __name__ == "__main__":
    _contain_self()
    raise SystemExit(main())
