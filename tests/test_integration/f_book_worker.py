"""命令层测试的子进程入口：装好注入口，调 book_app.main，到指定处 os._exit 真实强杀。

假连接的收件记录（和剧本）都落在盘上那个文件里，跨进程接着用。"--" 后面是照抄给 main 的命令。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]

from tests.f_book_runs import EXIT_KILLED, catalog_seams, make_seams, rows
from xinyiju.book_app import main


def run() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kill-at", default="")  # 点名:第几次
    ap.add_argument("--wait-seconds", type=float, default=10.0)  # 结果不明等多久
    ap.add_argument("--catalog", default="")  # 用真的回件册和默认配置，个别几件怎样改（JSON）
    split = sys.argv.index("--")
    args = ap.parse_args(sys.argv[1:split])
    point, _, nth = args.kill_at.partition(":")
    seen = [0]

    def fault(name: str) -> None:
        if point == "one_transcribe":  # 骑缝开了、只照录了一页
            if name == "after_one_send_completed" and rows(
                    Path(sys.argv[split + 2]), "SELECT 1 FROM work_orders WHERE order_id = 'tr_p1' AND status = 'completed'"):
                os._exit(EXIT_KILLED)
        elif name == point:
            seen[0] += 1
            if seen[0] == int(nth or 1):
                os._exit(EXIT_KILLED)

    seams = catalog_seams(fault_hook=fault, **json.loads(args.catalog)) if args.catalog \
        else make_seams(fault_hook=fault, wait_seconds=args.wait_seconds)
    return main(sys.argv[split + 1:], seams=seams)


if __name__ == "__main__":
    raise SystemExit(run())
