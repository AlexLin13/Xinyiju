"""读页时强杀再重开的四种反例：接缝丢了、骑缝号发重了、局部图补过又停、没办成的页界重存。"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.d_page import PageDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.page_images import build_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

PDF = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
GOOD = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "good"
WORKER = REPO_ROOT / "tests" / "test_dispatch" / "page_worker.py"


def _seam_scripts() -> list[list[str]]:
    return [
        ["seam_p1_p2", (GOOD / "seam_observe_p1_p2.json").read_text(encoding="utf-8")],
        ["seam_p2_p3", '{"seams":[]}'],
        ["seam_p3_p4", (GOOD / "seam_observe_p3_p4.json").read_text(encoding="utf-8")],
        ["seam_p4_p5", '{"seams":[]}'],
    ]


def _transcribe_scripts() -> list[list[str]]:
    return [
        [f"tr_p{i}", (GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8")]
        for i in range(1, 6)
    ]


# 接续观察好件里第 1 页这一头：随半章一起告诉照录的人
FIRST_TAIL = {"role": "正文", "pos": "页底正文末行", "words": "and expec-", "join_mode": "去掉连字符直接接"}


class TestPageDriverCrash(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        self.tmp_root = make_temp_dir("dpage_crash_")
        self.pdf_bytes = PDF.read_bytes()

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _new_book(self, name: str) -> tuple[Path, BookStore]:
        book_dir = self.tmp_root / name
        store = BookStore.create_book(
            book_dir,
            book_id=name,
            title=name,
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=10_000_000,
        )
        build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
        store.close()
        return book_dir, store

    def _run_worker(self, book_dir: Path, fault_point: str, transcribe_scripts=None, count_file: str = "") -> None:
        cmd = [
            sys.executable,
            str(WORKER),
            "--book-dir",
            str(book_dir),
            "--pdf",
            str(PDF),
            "--seam-scripts",
            json.dumps(_seam_scripts(), ensure_ascii=False),
            "--transcribe-scripts",
            json.dumps(transcribe_scripts or _transcribe_scripts(), ensure_ascii=False),
            "--fault-point",
            fault_point,
        ]
        if count_file:
            cmd += ["--count-file", count_file]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60.0)
        self.assertEqual(proc.returncode, 99, f"预期强杀 99，实际 {proc.returncode}：{proc.stderr}")

    def _reopen_env(self, book_dir: Path) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner, PageDriver]:
        store = BookStore.open_book(book_dir)
        fake = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake}),
            config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
        )
        return store, fake, disp, BookRunner(disp), PageDriver(store, disp)

    # --- 接缝不声不响地丢了 ---

    def test_甲_resume_issues_seams_before_transcribe(self) -> None:
        book_dir, _ = self._new_book("jia")
        self._run_worker(book_dir, "after_run_before_process")
        store, fake, disp, runner, driver = self._reopen_env(book_dir)
        try:
            # plan 先处理收到没处理的骑缝，再派照录；照录应带上半章清单
            actions = driver.plan()
            self.assertNotIn(("seam_observe", "p1_p2"), actions)
            driver.dispatch(actions)
            p1 = disp.get_work_order("tr_p1")
            stamps = p1["step_materials"]["step1"]["expected_stamps"]
            self.assertEqual(stamps, [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail", **FIRST_TAIL}])
        finally:
            disp.close()
            fake.close()
            store.close()

    # --- 骑缝号发重了 ---

    def test_乙_atomic_seams_and_boundary_no_duplicate(self) -> None:
        book_dir, _ = self._new_book("yi")
        self._run_worker(book_dir, "after_seams_before_boundary")
        store, fake, disp, runner, driver = self._reopen_env(book_dir)
        try:
            # 重开后同一道缝不重复发号
            driver.dispatch(driver.plan())
            seams = store.list_adopted_artifacts(artifact_kind="seam")
            self.assertEqual(len(seams), 3)
            self.assertEqual(sorted(seams.keys()), ["S001", "S002", "S003"])
        finally:
            disp.close()
            fake.close()
            store.close()

    # --- 局部图补过以后停止，再处理不抛错 ---

    def test_丙_zoom_resupply_skipped(self) -> None:
        book_dir, _ = self._new_book("bing")
        store = BookStore.open_book(book_dir)
        fake = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}), config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
        runner = BookRunner(disp)
        driver = PageDriver(store, disp)
        try:
            fake.enqueue(*[FakeScriptStep(match_order_id=o, status="ok", raw_text=r, actual_cost_micros=1_000) for o, r in _seam_scripts()])
            # p3 先要求放大（第一步），其余页直接交
            zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
            for i in (1, 2, 4, 5):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))

            # 跑到放大补给完成（p3 第一步放大、局部图补进，第二步还没发）
            for _ in range(3):
                driver.dispatch(driver.plan())
                runner.run_until_idle()
                driver.process_results()
        finally:
            disp.close()
            fake.close()
            store.close()

        # 停止后重开：再处理一遍不抛错（已补过的跳过），第二步照常发出
        store, fake, disp, runner, driver = self._reopen_env(book_dir)
        try:
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=(GOOD / "transcribe_p3.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            self.assertIsNotNone(store.get_adopted_artifact("p3", artifact_kind="transcribe"))
        finally:
            disp.close()
            fake.close()
            store.close()

    # --- 没办成的页界，每处理一遍不重存 ---

    def test_丁_failed_boundary_not_resaved(self) -> None:
        book_dir, _ = self._new_book("ding")
        store, fake, disp, runner, driver = self._reopen_env(book_dir)
        try:
            # 只派一道页界并强改成没办成
            driver.dispatch([("seam_observe", "p1_p2")])
            store.conn.execute("UPDATE work_orders SET status='failed' WHERE order_id='seam_p1_p2'")
            store.conn.commit()
            driver.process_results()
            driver.process_results()
            vers = store.list_artifact_versions("p1_p2", artifact_kind="boundary_status")
            self.assertEqual(len(vers), 1)
            self.assertEqual(vers[0].content["state"], "unobserved")
        finally:
            disp.close()
            fake.close()
            store.close()


    def test_kill_after_one_transcribe(self) -> None:
        """骑缝发完、只收下一页照录就强杀，重开办完，实收 9 次，半章和没关过一样。"""
        book_dir, _ = self._new_book("kill_one_tr")
        count_file = str(self.tmp_root / "kill_one_tr_count.txt")
        self._run_worker(book_dir, "after_first_transcribe", count_file=count_file)
        worker_count = int(Path(count_file).read_text(encoding="utf-8"))
        store, fake, disp, runner, driver = self._reopen_env(book_dir)
        try:
            for i in range(1, 6):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            for i in range(1, 6):
                self.assertEqual(disp.get_work_order(f"tr_p{i}")["status"], "completed")
            # 实收总共 9 次：四道观察 + 五页照录（杀掉的那页不重派）
            self.assertEqual(worker_count + len(fake.get_received_requests()), 9)
            # p1 的半章和没关过一样
            self.assertEqual(disp.get_work_order("tr_p1")["step_materials"]["step1"]["expected_stamps"], [{"seam_id": "S001", "stamp_id": "S001_前", "position": "tail", **FIRST_TAIL}])
        finally:
            disp.close()
            fake.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
