"""强杀测试子进程：走产品主入口 read_book，到指定处 os._exit 真实强杀。

假连接的收件账和剧本都落在盘上，重开后接着用，实收次数跨进程累计。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]

from tests import d_book_scripts as scripts
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector
from xinyiju.d_flow import read_book
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig
from xinyiju.storage import BookStore

EXIT_KILLED = 99


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-dir", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--kill-at", default="")  # 点名:第几次
    args = ap.parse_args()
    point, _, nth = args.kill_at.partition(":")
    seen = [0]

    def fault(name: str) -> None:
        if name == point:
            seen[0] += 1
            if seen[0] == int(nth or 1):
                os._exit(EXIT_KILLED)

    store = BookStore.open_book(args.book_dir)
    fake = FakeConnector("fake_main", ledger_db_path=args.ledger)

    def after_send(_: str) -> None:
        # 骑缝开了、只照录了一页
        try:
            done = disp.get_work_order("tr_p1")["status"] == "completed"
        except KeyError:
            return
        if done:
            os._exit(EXIT_KILLED)

    disp = BookDispatcher(
        store,
        ConnectorRegistry({"fake_main": fake}),
        config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
        fault_injector=FaultInjectionConfig(point="after_one_send_completed", on_trigger=after_send)
        if point == "one_transcribe" else None,
    )
    snap = read_book(store, disp, pdf_bytes=scripts.PDF.read_bytes(), filename="薄线_五页.pdf", fault_hook=fault)
    disp.close()
    fake.close()
    store.close()
    sys.exit(0 if snap else 3)


if __name__ == "__main__":
    main()
