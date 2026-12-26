"""注释导读整线测试的子进程入口：第一个参数是在哪里真强杀（“-”不杀），后面照抄给 main 的命令。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]

from tests.f_book_runs import EXIT_KILLED
from xinyiju import book_app


def run() -> int:
    point = sys.argv[1]

    def fault(name: str) -> None:
        if name == point:
            os._exit(EXIT_KILLED)

    return book_app.main(sys.argv[2:], seams=book_app.Seams(fault_hook=fault))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(run())
