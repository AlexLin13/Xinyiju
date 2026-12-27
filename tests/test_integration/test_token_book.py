"""两个进程抢同一本书的最后一份余额：离线服务实收只能是一件。

子进程就是本文件带 worker 参数再起一个解释器：各自打开书库、等同一个发令文件、领一次、发一次。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests import api_wires as w
from tests import f_book_runs as f
from tests.helpers import make_temp_dir, rmtree_safe
from tests.offline_service import OfflineService
from tests.test_integration.test_api_book import ApiBookCase
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore

ROOT = Path(__file__).resolve().parents[2]
REF = "openai/gpt-5.4-2026-03-05"


def dispatcher(store: BookStore, fact: dict) -> BookDispatcher:
    link = ApiConnector(key=lambda _: Secret(w.FAKE_KEY), services=lambda _: {REF: fact}, rates=lambda _: None, known=lambda _: None)
    link.bind_book(store)
    return BookDispatcher(store, ConnectorRegistry({"api": link}), config=FoundationConfig(max_in_flight_orders=4))


def worker(folder: str, base: str, signals: str, name: str) -> None:
    fact = w.fact("openai", base=base, host=base.split("/")[2])
    store = BookStore.open_book(Path(folder))
    disp = dispatcher(store, fact)
    Path(signals, f"ready_{name}").write_text("")
    until = time.monotonic() + 30
    while not Path(signals, "go").exists() and time.monotonic() < until:
        time.sleep(0.005)
    claimed = disp.claim_next_attempt()
    if claimed is not None:
        disp.execute_claimed_attempt(claimed)
    print("claimed" if claimed is not None else "none")
    disp.close()
    store.close(do_checkpoint=False)


class TwoProcesses(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("tok2_")
        self.addCleanup(rmtree_safe, self.root)

    def book(self, name: str, service: OfflineService, cap: int, orders: int) -> Path:
        store = BookStore.create_book(self.root / name, book_id="b", title="t", selected_connector_name="api",
                                      selected_model=REF, budget_limit_micros=cap)
        disp = dispatcher(store, w.fact("openai", base=service.url + "/v1", host=f"127.0.0.1:{service.port}"))
        for n in range(orders):
            disp.create_work_order(order_id=f"tl_{n}", round_no=11, process_name="translate", max_cost_micros=1,
                                   units=[WorkUnit("U0001", {"source_text": "First line."})])
        disp.close()
        store.close()
        return self.root / name

    def test_two_processes_on_the_last_balance_send_once(self) -> None:
        def answer(process: str, material: dict) -> dict:
            text = {"segments": [{"segment_id": "U0001", "translation": "第一段。", "new_names": []}]}
            return {"text": json.dumps(text, ensure_ascii=False), "do": "slow", "seconds": 0.5}

        with OfflineService(answer) as service:
            # 量一件占多少：照离线服务实收的请求手算（字节数＋2048＋一段 64＋请求里写的输出封顶）
            probe = self.book("量", service, 10_000_000, 1)
            store = BookStore.open_book(probe)
            disp = dispatcher(store, w.fact("openai", base=service.url + "/v1", host=f"127.0.0.1:{service.port}"))
            disp.execute_claimed_attempt(disp.claim_next_attempt())
            disp.close()
            store.close()
            body = json.loads(service.received[0]["body"])
            need = sum(len(m["content"].encode()) for m in body["messages"]) + 2048 + 64 + body["max_tokens"]  # 回环地址算第三方兼容

            folder = self.book("抢", service, 2 * need - 1, 2)
            signals = self.root / "号"
            signals.mkdir()
            run = [sys.executable, "-c",
                   "import sys; sys.path[:0]=[r'%s', r'%s']; from tests.test_integration.test_token_book import worker; "
                   "worker(*sys.argv[1:])" % (ROOT, ROOT / "src")]
            processes = [subprocess.Popen([*run, str(folder), service.url + "/v1", str(signals), name],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for name in ("甲", "乙")]
            for p in processes:
                self.addCleanup(lambda p=p: p.poll() is None and p.kill())
            until = time.monotonic() + 30
            while len(list(signals.glob("ready_*"))) < 2 and time.monotonic() < until:
                time.sleep(0.01)
            (signals / "go").write_text("")
            said = [p.communicate(timeout=60) for p in processes]
            self.assertEqual([p.returncode for p in processes], [0, 0], said)
            self.assertEqual(sorted(out.strip() for out, _ in said), ["claimed", "none"])
            self.assertEqual(len(service.received), 2)  # 量的那一件，加抢到的这一件
        store = BookStore.open_book(folder)
        self.addCleanup(store.close)
        rows = [tuple(r) for r in store.conn.execute("SELECT accounting_state, reserved_max_cost_micros FROM send_attempts")]
        self.assertEqual(rows, [("settled", need)])


class StopThenConfirm(ApiBookCase):
    """停止以后，停以前看到的码不能让书自己重新开工。真命令。"""

    def last_command(self, said: str) -> tuple:
        return f.spoken_args([x for x in said.splitlines() if "--码" in x][-1])

    def test_codes_seen_before_the_stop(self) -> None:
        book = self.shelf / "停"
        said = self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 1, "--批处理", "都即时", code=7)
        start = self.last_command(self.tell("开工单", book, code=0))
        self.tell("停止", book, code=0)
        sent = len(self.service.received)
        self.tell(*start, code=3)  # 开工单的码
        self.assertEqual(len(self.service.received), sent)

        other = self.shelf / "换"
        self.trouble = lambda r: "503" if r.process_name == "transcribe" else None
        self.tell("委托", self.pdf, other, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 1, "--批处理", "都即时", code=3)
        swap = self.last_command(self.tell("换服务", other, "--型号", self.ref["甲家"], "--工序型号", f"translate={self.ref['乙家']}", code=0))
        self.tell("停止", other, code=3)  # 有一件结果不明的，停了但报“没收清”
        sent = len(self.service.received)
        self.tell(*swap, code=5)  # 换服务的码
        self.assertEqual(len(self.service.received), sent)


if __name__ == "__main__":
    unittest.main()
