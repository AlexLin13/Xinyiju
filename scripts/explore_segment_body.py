"""段正文的专项探索：换很多种子跑随机经历，对照模型和快检里的是同一个。

不进日常关口。段结构、编辑算法改了，或者发现新反例时跑一次：

    python scripts/explore_segment_body.py --seeds 20 --cases 3000

失败时打印种子、第几条和到出错为止的操作；用 --first 种子 --seeds 1 复现。
"""

from __future__ import annotations

import argparse
import sys
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO_ROOT), str(REPO_ROOT / "src")]

from tests.test_registry.segment_model import run_history  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="段正文专项探索")
    parser.add_argument("--first", type=int, default=1, help="第一个种子")
    parser.add_argument("--seeds", type=int, default=20, help="种子个数")
    parser.add_argument("--cases", type=int, default=3000, help="每个种子跑几条经历")
    args = parser.parse_args()

    case, tally, started = unittest.TestCase(), {}, time.perf_counter()
    case.maxDiff = None
    for seed in range(args.first, args.first + args.seeds):
        for index in range(args.cases):
            run_history(case, seed, index, tally)
        print(f"seed {seed}: {args.cases} 条通过")
    done = sum(v for k, v in tally.items() if not k.endswith(":拒"))
    refused = sum(v for k, v in tally.items() if k.endswith(":拒"))
    print(f"有效操作 {done}，拒绝 {refused}，用时 {time.perf_counter() - started:.1f}s")
    print("分项：" + "，".join(f"{k}={v}" for k, v in sorted(tally.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
