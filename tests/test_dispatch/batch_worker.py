"""强行结束的演练用的子进程：办同一本小书，到点名的地方真关掉（退出码 99）。由 test_batch_kill 起，不单独用。

python batch_worker.py <书夹> <假服务地址> <关在哪里，- 是不关>
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from tests.batch_books import CONFIG, fact_for, link_to, plan_for  # noqa: E402
from xinyiju import batches, plan as plans  # noqa: E402
from xinyiju.connector import ConnectorRegistry  # noqa: E402
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig  # noqa: E402
from xinyiju.resume import BookRunner  # noqa: E402
from xinyiju.storage import BookStore  # noqa: E402


def main(folder: str, url: str, kill_at: str) -> int:
    fact = fact_for(url)
    plan = plan_for(fact, ["翻译"])
    with mock.patch.object(plans, "current", lambda store: plan), mock.patch.object(plans, "services", lambda store: plan["services"]):
        store = BookStore.open_book(Path(folder))
        disp = BookDispatcher(store, ConnectorRegistry({"api": link_to(store, fact)}), config=CONFIG,
                              fault_injector=FaultInjectionConfig(point=None if kill_at == "-" else kill_at))
        for _ in range(60):
            BookRunner(disp).run_until_idle()
            if store.get_book_meta()["run_state"] != "running" or not batches.outside(store):
                break
            time.sleep(0.05)
        disp.close()
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
