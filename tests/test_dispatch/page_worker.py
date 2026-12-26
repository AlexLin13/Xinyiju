"""开骑缝/照录驱动的强杀测试 worker（子进程，os._exit 强杀）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.d_page import PageDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-dir", required=True)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--seam-scripts", required=True)  # json: [[order_id, raw_text], ...]
    ap.add_argument("--transcribe-scripts", required=True)  # json: [[order_id, raw_text], ...]
    ap.add_argument("--fault-point", required=True)  # after_run_before_process | after_seams_before_boundary | after_first_transcribe | count_tx | kill_tx_before:N | kill_tx_after:N
    ap.add_argument("--count-file", default="")  # 可选：强杀前把实收次数写进这个文件
    args = ap.parse_args()

    pdf_bytes = Path(args.pdf).read_bytes()
    seam_scripts = json.loads(args.seam_scripts)
    transcribe_scripts = json.loads(args.transcribe_scripts)

    store = BookStore.open_book(args.book_dir)
    fake = FakeConnector("fake_main")
    disp = BookDispatcher(
        store,
        ConnectorRegistry({"fake_main": fake}),
        config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
    )
    runner = BookRunner(disp)

    def fault(point: str) -> None:
        if point == args.fault_point:
            if args.count_file:
                with open(args.count_file, "w", encoding="utf-8") as f:
                    f.write(str(len(fake.get_received_requests())))
            os._exit(99)

    driver = PageDriver(store, disp, fault_hook=fault)

    for oid, raw in seam_scripts:
        fake.enqueue(FakeScriptStep(match_order_id=oid, status="ok", raw_text=raw, actual_cost_micros=1_000))
    for oid, raw in transcribe_scripts:
        fake.enqueue(FakeScriptStep(match_order_id=oid, status="ok", raw_text=raw, actual_cost_micros=1_000))

    if args.fault_point == "after_first_transcribe":
        # 骑缝发完，只收下一页照录就强杀
        driver.dispatch(driver.plan())
        runner.run_until_idle()
        driver.process_results()
        driver.dispatch(driver.plan())
        for _ in range(100):
            runner.step()
            for i in range(1, 6):
                try:
                    if disp.get_work_order(f"tr_p{i}")["status"] == "completed":
                        fault("after_first_transcribe")
                except KeyError:
                    pass
        os._exit(99)
        return

    if args.fault_point.startswith("kill_tx") or args.fault_point == "count_tx":
        # 事务提交前/后强杀（或只数事务）
        mode = args.fault_point  # count_tx | kill_tx_before:N | kill_tx_after:N
        target_n = 0
        if ":" in mode:
            target_n = int(mode.split(":")[1])
        counter = [0]

        def tx_hook(phase: str) -> None:
            if phase == "before_commit":
                counter[0] += 1
                if mode == "count_tx" and args.count_file:
                    with open(args.count_file, "a", encoding="utf-8") as f:
                        f.write(f"{counter[0]}\n")
                if mode.startswith("kill_tx_before") and counter[0] == target_n:
                    if args.count_file:
                        with open(args.count_file, "w", encoding="utf-8") as f:
                            f.write(str(len(fake.get_received_requests())))
                    os._exit(99)
            elif phase == "after_commit":
                if mode.startswith("kill_tx_after") and counter[0] == target_n:
                    if args.count_file:
                        with open(args.count_file, "w", encoding="utf-8") as f:
                            f.write(str(len(fake.get_received_requests())))
                    os._exit(99)

        store.set_tx_fault_hook(tx_hook)
        for _ in range(30):
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
        if mode == "count_tx" and args.count_file:
            with open(args.count_file, "w", encoding="utf-8") as f:
                f.write(str(counter[0]))
        os._exit(0)
        return

    for _ in range(30):
        driver.dispatch(driver.plan())
        runner.run_until_idle()
        fault("after_run_before_process")
        driver.process_results()

    store.close()
    fake.close()
    disp.close()


if __name__ == "__main__":
    main()
