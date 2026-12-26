"""读页头两道（开骑缝、照录）的派工与续办驱动测试。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.d_page import PageDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju import page_images
from xinyiju.page_images import build_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

PDF = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
GOOD = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "good"


class TestPageDriver(unittest.TestCase):
    # 这一条专看“局部图存下以后，从存下的原件重新出图再核”这条通路，不许吃出图缓存
    REAL_RENDER = {"test_zoom_then_final_transcribe"}

    def setUp(self) -> None:
        if self._testMethodName not in self.REAL_RENDER:
            cache_page_rendering(self)
        self.tmp_root = make_temp_dir("dpage_")
        self.pdf_bytes = PDF.read_bytes()

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _make_env(self, name: str) -> tuple[BookStore, FakeConnector, BookDispatcher, BookRunner, PageDriver]:
        store = BookStore.create_book(
            self.tmp_root / name,
            book_id=name,
            title=name,
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=10_000_000,
        )
        fake = FakeConnector("fake_main")
        disp = BookDispatcher(
            store,
            ConnectorRegistry({"fake_main": fake}),
            config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10),
        )
        runner = BookRunner(disp)
        driver = PageDriver(store, disp)
        return store, fake, disp, runner, driver

    def _seam_steps(self) -> list[FakeScriptStep]:
        return [
            FakeScriptStep(match_order_id="seam_p1_p2", status="ok", raw_text=(GOOD / "seam_observe_p1_p2.json").read_text(encoding="utf-8"), actual_cost_micros=1_000),
            FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
            FakeScriptStep(match_order_id="seam_p3_p4", status="ok", raw_text=(GOOD / "seam_observe_p3_p4.json").read_text(encoding="utf-8"), actual_cost_micros=1_000),
            FakeScriptStep(match_order_id="seam_p4_p5", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
        ]

    def _transcribe_steps(self, pages: tuple[int, ...] = (1, 2, 3, 4, 5)) -> list[FakeScriptStep]:
        return [
            FakeScriptStep(
                match_order_id=f"tr_p{i}",
                status="ok",
                raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"),
                actual_cost_micros=1_000,
            )
            for i in pages
        ]

    def _run(self, driver: PageDriver, runner: BookRunner, fake: FakeConnector, rounds: int = 10) -> None:
        for _ in range(rounds):
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()

    def test_happy_path_four_seams_five_transcribes(self) -> None:
        store, fake, disp, runner, driver = self._make_env("happy")
        try:
            build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
            fake.enqueue(*self._seam_steps(), *self._transcribe_steps())
            self._run(driver, runner, fake)
            # 4 道页界都有交代；3 条骑缝（1+0+2+0）
            seams = store.list_adopted_artifacts(artifact_kind="seam")
            self.assertEqual(len(seams), 3)
            boundaries = store.list_adopted_artifacts(artifact_kind="boundary_status")
            self.assertEqual(len(boundaries), 4)
            self.assertEqual(boundaries["p1_p2"].content["state"], "observed_with_seams")
            self.assertEqual(boundaries["p2_p3"].content["state"], "observed_no_seams")
            self.assertEqual(boundaries["p3_p4"].content["state"], "observed_with_seams")
            self.assertEqual(boundaries["p4_p5"].content["state"], "observed_no_seams")
            # 5 页都照录
            for i in range(1, 6):
                self.assertIsNotNone(store.get_adopted_artifact(f"p{i}", artifact_kind="transcribe"))
            # 9 次请求（4 观察 + 5 照录）
            self.assertEqual(fake.count_received_requests(), 9)
            # 下一轮无该派的了
            self.assertEqual(driver.plan(), [])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zoom_then_final_transcribe(self) -> None:
        """第 3 页先要求放大，裁局部图补给第二步，再交最终照录。"""
        store, fake, disp, runner, driver = self._make_env("zoom")
        try:
            build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
            zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
            steps = self._seam_steps()
            # 照录：p1、p2 直接交；p3 先放大再交；p4、p5 直接交
            for i in (1, 2):
                steps.append(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            steps.append(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))
            steps.append(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=(GOOD / "transcribe_p3.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            for i in (4, 5):
                steps.append(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            fake.enqueue(*steps)
            with patch.object(page_images, "_render_page_bitmap", wraps=page_images._render_page_bitmap) as render:
                self._run(driver, runner, fake)
            # 第 3 页高清图只出一次：存下并登记的照用，发第二步以前核校验值（坏了、丢了拦不拦得住见 test_d_page_rework）；
            # 存的那张和照当初的框独立裁的逐字节一样
            crop_renders = [c for c in render.call_args_list if c.args[1] == 3 and c.args[2] > 8]
            self.assertEqual(len(crop_renders), 1)
            self.assertEqual(store.read_original_bytes("zoom_p3"),
                             page_images.crop_page(self.pdf_bytes, 3, [0.1, 0.1, 0.5, 0.5]).png_bytes)
            self.assertIsNotNone(store.get_adopted_artifact("p3", artifact_kind="transcribe"))
            # 放大裁图存进原件区
            self.assertIsNotNone(store.list_originals())
            self.assertIn("zoom_p3", [o.original_id for o in store.list_originals()])
            self.assertEqual(driver.plan(), [])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_replan_from_stored_facts_dispatching_missing_only(self) -> None:
        """下一轮派什么从存下的事实算：手动只开两道骑缝后重开，plan 只补缺的，不重派已办的。"""
        store, fake, disp, runner, driver = self._make_env("replan")
        try:
            build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
            # 只派两道页界（p1_p2、p2_p3）
            driver.dispatch([("seam_observe", "p1_p2"), ("seam_observe", "p2_p3")])
            fake.enqueue(
                FakeScriptStep(match_order_id="seam_p1_p2", status="ok", raw_text=(GOOD / "seam_observe_p1_p2.json").read_text(encoding="utf-8"), actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
            )
            runner.run_until_idle()
            driver.process_results()
            # 重开：新 driver 从存下的事实算，只补缺的 p3_p4、p4_p5
            store.close()
            reopened = BookStore.open_book(self.tmp_root / "replan")
            fake2 = FakeConnector("fake_main")
            disp2 = BookDispatcher(reopened, ConnectorRegistry({"fake_main": fake2}), config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
            driver2 = PageDriver(reopened, disp2)
            plan = driver2.plan()
            self.assertIn(("seam_observe", "p3_p4"), plan)
            self.assertIn(("seam_observe", "p4_p5"), plan)
            self.assertNotIn(("seam_observe", "p1_p2"), plan)
            self.assertNotIn(("seam_observe", "p2_p3"), plan)
            disp2.close()
            fake2.close()
            reopened.close()
        finally:
            disp.close()
            fake.close()
            if store._conn is not None:
                store.close()


if __name__ == "__main__":
    unittest.main()
