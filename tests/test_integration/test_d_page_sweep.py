"""读页头两轮的事务，隔几个挑一个，提交前后各强杀一次。只在关口档（gate）跑，快检不含它。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from tests.test_dispatch.test_d_page_crash import GOOD, PDF, WORKER, _seam_scripts, _transcribe_scripts
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.d_page import PageDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.page_images import build_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore


def _build_template(template: Path, pdf_bytes: bytes) -> None:
    store = BookStore.create_book(
        template, book_id="t", title="t",
        selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=10_000_000,
    )
    build_page_images(store, original_id="orig_pdf", pdf_bytes=pdf_bytes, filename="薄线_五页.pdf")
    store.close()


def _run_worker(book_dir: Path, fault_point: str, count_file: str = "") -> subprocess.CompletedProcess:
    cmd = [
        sys.executable, str(WORKER), "--book-dir", str(book_dir), "--pdf", str(PDF),
        "--seam-scripts", json.dumps(_seam_scripts(), ensure_ascii=False),
        "--transcribe-scripts", json.dumps(_transcribe_scripts(), ensure_ascii=False),
        "--fault-point", fault_point,
    ]
    if count_file:
        cmd += ["--count-file", count_file]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=90.0)


def _run_to_done(book_dir: Path) -> dict[str, object]:
    """把一份书从头办完，返回可比的最终状态。"""
    store = BookStore.open_book(book_dir)
    fake = FakeConnector("fake_main")
    disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}), config=FoundationConfig(uncertain_wait_seconds=0.0, consecutive_failure_limit=10))
    runner = BookRunner(disp)
    driver = PageDriver(store, disp)
    fake.enqueue(*[FakeScriptStep(match_order_id=o, status="ok", raw_text=r, actual_cost_micros=1_000) for o, r in _seam_scripts()])
    fake.enqueue(*[FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000) for i in range(1, 6)])
    for _ in range(20):
        # 每轮重补好件，让回件没存下就被杀、重开重派的单子也有件可收
        fake.enqueue(*[FakeScriptStep(match_order_id=o, status="ok", raw_text=r, actual_cost_micros=1_000) for o, r in _seam_scripts()])
        fake.enqueue(*[FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000) for i in range(1, 6)])
        driver.dispatch(driver.plan())
        runner.run_until_idle()
        driver.process_results()
    seams = {sid: art.content for sid, art in store.list_adopted_artifacts(artifact_kind="seam").items()}
    tr_texts = {}
    for i in range(1, 6):
        art = store.get_adopted_artifact(f"p{i}", artifact_kind="transcribe")
        tr_texts[f"p{i}"] = art.content["blocks"] if art else None
    stamps = {f"p{i}": disp.get_work_order(f"tr_p{i}")["step_materials"]["step1"]["expected_stamps"] for i in range(1, 6)}
    received = len(fake.get_received_requests())
    disp.close()
    fake.close()
    store.close()
    return {"seams": seams, "tr_texts": tr_texts, "stamps": stamps, "received": received}


class TestSweep(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("sweep_")
        self.pdf_bytes = PDF.read_bytes()

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_kill_sweep_first_two_rounds(self) -> None:
        """前两轮事务，隔几次选一处，提交前、提交后各杀一次；骑缝/半章/照录全文/累计实收都和没关过一样。"""
        template = self.tmp_root / "template"
        _build_template(template, self.pdf_bytes)

        # 数事务用另一份副本，办完两轮就停（不动模板）
        count_copy = self.tmp_root / "count_copy"
        shutil.copytree(template, count_copy)
        count_file = str(self.tmp_root / "count.txt")
        proc = _run_worker(count_copy, "count_tx", count_file)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        total_tx = int(Path(count_file).read_text(encoding="utf-8"))
        self.assertGreaterEqual(total_tx, 12)

        # 干净参照：从头办完一趟
        ref_dir = self.tmp_root / "ref"
        shutil.copytree(template, ref_dir)
        reference = _run_to_done(ref_dir)

        # 断点：隔几步选一处，提交前、提交后各杀一次
        step = max(1, total_tx // 14)
        spots = list(range(1, total_tx + 1, step))[:14]
        kills = 0
        for n in spots:
            for phase in ("kill_tx_before", "kill_tx_after"):
                book_dir = self.tmp_root / f"sweep_{phase}_{n}"
                shutil.copytree(template, book_dir)
                kc_file = str(self.tmp_root / f"kc_{phase}_{n}.txt")
                proc = _run_worker(book_dir, f"{phase}:{n}", kc_file)
                # 核子进程真的以 99 退出
                self.assertEqual(proc.returncode, 99, f"{phase}:{n} 应强杀 99，实为 {proc.returncode}：{proc.stderr}")
                kills += 1
                killed_received = int(Path(kc_file).read_text(encoding="utf-8")) if Path(kc_file).exists() else 0
                state = _run_to_done(book_dir)
                self.assertEqual(state["seams"], reference["seams"])
                self.assertEqual(state["tr_texts"], reference["tr_texts"])
                self.assertEqual(state["stamps"], reference["stamps"])
                # 累计实收：被杀趟 + 重开趟；只有回件还没存下就被杀的，准许多 1 次
                total_received = killed_received + state["received"]
                self.assertIn(total_received, (reference["received"], reference["received"] + 1))
        self.assertGreaterEqual(kills, 24)


if __name__ == "__main__":
    unittest.main()
