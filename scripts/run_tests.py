"""测试运行器。

支持：
- --module <模块名>：只跑这一个模块的测试；
- --tier fast（快检，上限 60s）、gate（关口，上限 600s）、full（全量入口，上限 3600s）；
- --test <完整测试ID>：单独运行任意一条测试；
- --order sequential|random --seed <整数>：支持随机次序执行；
- --workers <N>：默认多进程并行执行，各测试隔离环境变量与临时文件夹；
- 计时并强制校验用时上限，列出最慢 5 项，可选输出 Markdown 报告；
- --journal <仓库外的新文件>：开跑前写计划，每收到一项结果追加一行，断了也能查到哪几项有结果。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import sys
import time
import unittest
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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

TIER_LIMIT_SECONDS: dict[str, float] = {
    "fast": 60.0,
    "gate": 600.0,
    "full": 3600.0,
}

REPO_RULE_TEST_ID = "__repo_checks__.rule3_and_rule4_scan"


@dataclass(frozen=True)
class SingleTestOutcome:
    test_id: str
    passed: bool
    duration_seconds: float
    detail: str = ""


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
) -> str:
    passed_count = sum(1 for o in outcomes if o.passed)
    failed_list = [o for o in outcomes if not o.passed]
    over_limit = limit_seconds is not None and total_wall_seconds > limit_seconds
    overall_ok = (not failed_list) and (not over_limit)
    slowest_5 = sorted(outcomes, key=lambda o: o.duration_seconds, reverse=True)[:5]

    lines: list[str] = [
        f"## 测试报告：{label}",
        "",
        f"- 结果：**{'通过' if overall_ok else '未通过'}**",
        f"- 次序模式：`{order_mode}`" + (f"（seed=`{seed}`）" if seed is not None else ""),
        f"- 并行度：`{workers}` 进程",
        f"- 实测总用时：`{total_wall_seconds:.3f}s`"
        + (f"（上限 `{limit_seconds:.1f}s`，{'超时未过' if over_limit else '在上限内'}）" if limit_seconds else ""),
        f"- 条数统计：共 `{len(outcomes)}` 条，通过 `{passed_count}` 条，失败 `{len(failed_list)}` 条",
    ]
    if notes:
        for n in notes:
            lines.append(f"- 说明：{n}")
    lines.append("")
    lines.append("### 最慢 5 项")
    lines.append("")
    lines.append("| 排名 | 测试项 | 用时 (s) | 状态 |")
    lines.append("|---:|---|---:|---|")
    for rank, item in enumerate(slowest_5, start=1):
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
    which = f"（{event['test_id']}）" if isinstance(event.get("test_id"), str) else ""
    return f"不算数，{kind}{which} 的 {'、'.join(bad)} 不对" if bad else ""


def read_journal(path: str | Path) -> tuple[bool, list[str]]:
    """读一份记录，交回（能不能算通过，逐行说明）。只认记录里写着的，没写的一律算未知。

    功能、预算、记录分开说，三样都过才算通过。前后一致证明不了原件没被换过。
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
            if end["passed"] is not (not failed and not over):
                wrong.append("收尾的判定和失败、超限对不上")
            problems += wrong
            if wrong:
                budget = "未知"
            elif limit is not None:
                budget = f"{'超过' if over else '合格'}，用时 {used} 秒，上限 {limit} 秒"
            if over and (limit is None or not clash):
                if limit is None:
                    notes.append("计划没有上限，下一行只是错误的收尾声明，不能据此认定超限。")
                notes.append("超过用时上限")
    sound = plan is not None and not (problems or missing)
    ok = sound and not failed and not over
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
    group.add_argument("--tier", choices=["fast", "gate", "full"], help="测试档位：fast / gate / full")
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
    parser.add_argument("--report", default=None, help="将格式化 Markdown 报告写入指定文件")
    parser.add_argument("--journal", default=None, help="逐项记录写入仓外的新文件（JSON Lines），已有的文件不覆盖")
    args = parser.parse_args()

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
        limit_seconds = TIER_LIMIT_SECONDS[args.tier]
        if args.tier == "fast":
            test_ids = discover_test_ids(FAST_MODULES) + [REPO_RULE_TEST_ID]
            label = "快检（fast）"
        elif args.tier == "gate":
            test_ids = discover_test_ids(GATE_MODULES) + [REPO_RULE_TEST_ID]
            label = "关口（gate）"
        else:
            # 全量入口：现在和 gate 跑的是同一批，另给一个更宽的用时上限
            notes.append("全量入口现在和 gate 跑同一批测试，只是用时上限放宽。")
            test_ids = discover_test_ids(GATE_MODULES) + [REPO_RULE_TEST_ID]
            label = "全量入口（full）"
        workers = max(1, min(args.workers, len(test_ids) or 1))

    # 点名单跑时各用各的剧本。批量跑时共用两本隔离的假书，
    # 重入、重出、停办搬家这几项检查在合办项里直接做，报告里写明并到了哪里。
    if not args.test and (args.module == "integration" or args.tier in ("gate", "full") and not args.module):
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
                      limit_seconds=limit_seconds, merged=merged, order=test_ids)

    wall_start = time.perf_counter()
    outcomes: list[SingleTestOutcome] = []

    def collect(outcome: SingleTestOutcome) -> None:
        outcomes.append(outcome)
        if journal:
            journal.result(outcome)

    if workers == 1:
        for tid in test_ids:
            collect(_run_one_test_worker(tid))
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as executor:
            future_map = {executor.submit(_run_one_test_worker, tid): tid for tid in test_ids}
            for fut in concurrent.futures.as_completed(future_map):
                collect(fut.result())
    total_wall = time.perf_counter() - wall_start

    report_md = format_report_markdown(
        label=label,
        order_mode=args.order,
        seed=seed_used,
        workers=workers,
        limit_seconds=limit_seconds,
        total_wall_seconds=total_wall,
        outcomes=outcomes,
        notes=notes,
    )

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report_md, encoding="utf-8")

    failed = [o for o in outcomes if not o.passed]
    over_limit = limit_seconds is not None and total_wall > limit_seconds
    code = 0 if (not failed and not over_limit) else 1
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
    raise SystemExit(main())
