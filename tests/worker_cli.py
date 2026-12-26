"""供并发测试与真实子进程强杀测试调用的独立子进程脚本（通过命令行参数配置，不读任何环境变量钥匙）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-dir", required=True)
    parser.add_argument("--ledger-db", required=True)
    parser.add_argument("--connector-name", default="fake_main")
    parser.add_argument("--mode", choices=["run", "step", "claim_and_send"], default="run")
    parser.add_argument("--fault-point", default=None)
    parser.add_argument("--now", type=float, default=None)
    parser.add_argument("--config-json", default="{}")
    args = parser.parse_args()

    cfg_kwargs = json.loads(args.config_json)
    config = FoundationConfig(**cfg_kwargs)
    clock = (lambda: args.now) if args.now is not None else None
    fault = FaultInjectionConfig(point=args.fault_point) if args.fault_point else FaultInjectionConfig()

    store = BookStore.open_book(args.book_dir)
    fake_conn = FakeConnector(args.connector_name, ledger_db_path=args.ledger_db)
    registry = ConnectorRegistry({args.connector_name: fake_conn})
    dispatcher = BookDispatcher(
        store,
        registry,
        config=config,
        clock=clock,
        fault_injector=fault,
    )
    try:
        runner = BookRunner(dispatcher)
        if args.mode == "claim_and_send":
            claimed = dispatcher.claim_next_attempt()
            if claimed is not None:
                dispatcher.execute_claimed_attempt(claimed)
                print(json.dumps({"claimed": True, "attempt_id": claimed.attempt_id}))
            else:
                print(json.dumps({"claimed": False}))
        elif args.mode == "step":
            rep = runner.step(max_sends=1)
            print(json.dumps({"sent_count": rep.sent_count, "run_state": rep.run_state}))
        else:
            res = runner.run_until_idle()
            print(json.dumps(res))
        return 0
    finally:
        dispatcher.close()
        fake_conn.close()
        store.close(do_checkpoint=False)


if __name__ == "__main__":
    raise SystemExit(main())
