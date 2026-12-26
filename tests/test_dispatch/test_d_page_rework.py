"""派活判定与漏派的测试。"""

from __future__ import annotations

import json
import os
import stat
import unittest
from unittest import mock

from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.d_page import PageDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.page_images import build_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore, OriginalIntegrityError

PDF = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
GOOD = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "good"
# 三页中间一页空白的 PDF（PyMuPDF 造好 base64 贴进来）
_BLANK_PDF_B64 = (
    "JVBERi0xLjcKJcK1wrYKJSBXcml0dGVuIGJ5IE11UERGIDEuMjguNwoKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFIvSW5mbzw8"
    "L1Byb2R1Y2VyKE11UERGIDEuMjguNyk+Pj4+CmVuZG9iagoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0NvdW50IDMvS2lkc1s0IDAgUiA4IDAgUiAx"
    "MCAwIFJdPj4KZW5kb2JqCgozIDAgb2JqCjw8L0ZvbnQ8PC9oZWx2IDUgMCBSPj4+PgplbmRvYmoKCjQgMCBvYmoKPDwvVHlwZS9QYWdlL01lZGlh"
    "Qm94WzAgMCAzMDAgNDAwXS9Sb3RhdGUgMC9SZXNvdXJjZXMgMyAwIFIvUGFyZW50IDIgMCBSL0NvbnRlbnRzWzYgMCBSXT4+CmVuZG9iagoKNSAw"
    "IG9iago8PC9UeXBlL0ZvbnQvU3VidHlwZS9UeXBlMS9CYXNlRm9udC9IZWx2ZXRpY2EvRW5jb2RpbmcvV2luQW5zaUVuY29kaW5nPj4KZW5kb2Jq"
    "Cgo2IDAgb2JqCjw8L0xlbmd0aCA3ND4+CnN0cmVhbQoKcQpCVAoxIDAgMCAxIDUwIDIwMCBUbQovaGVsdiAxMSBUZiBbPDcwNjE2NzY1MjA2ZjZl"
    "NjUyMDc0NjU3ODc0Pl1USgpFVApRCgplbmRzdHJlYW0KZW5kb2JqCgo3IDAgb2JqCjw8Pj4KZW5kb2JqCgo4IDAgb2JqCjw8L1R5cGUvUGFnZS9N"
    "ZWRpYUJveFswIDAgMzAwIDQwMF0vUm90YXRlIDAvUmVzb3VyY2VzIDcgMCBSL1BhcmVudCAyIDAgUj4+CmVuZG9iagoKOSAwIG9iago8PC9Gb250"
    "PDwvaGVsdiA1IDAgUj4+Pj4KZW5kb2JqCgoxMCAwIG9iago8PC9UeXBlL1BhZ2UvTWVkaWFCb3hbMCAwIDMwMCA0MDBdL1JvdGF0ZSAwL1Jlc291"
    "cmNlcyA5IDAgUi9QYXJlbnQgMiAwIFIvQ29udGVudHNbMTEgMCBSXT4+CmVuZG9iagoKMTEgMCBvYmoKPDwvTGVuZ3RoIDc4Pj4Kc3RyZWFtCgpx"
    "CkJUCjEgMCAwIDEgNTAgMjAwIFRtCi9oZWx2IDExIFRmIFs8NzA2MTY3NjUyMDc0Njg3MjY1NjUyMDc0NjU3ODc0Pl1USgpFVApRCgplbmRzdHJl"
    "YW0KZW5kb2JqCgp4cmVmCjAgMTIKMDAwMDAwMDAwMCA2NTUzNSBmIAowMDAwMDAwMDQyIDAwMDAwIG4gCjAwMDAwMDAxMjAgMDAwMDAgbiAKMDAw"
    "MDAwMDE4NSAwMDAwMCBuIAowMDAwMDAwMjI2IDAwMDAwIG4gCjAwMDAwMDAzMzMgMDAwMDAgbiAKMDAwMDAwMDQyMiAwMDAwMCBuIAowMDAwMDAw"
    "NTQ1IDAwMDAwIG4gCjAwMDAwMDA1NjYgMDAwMDAgbiAKMDAwMDAwMDY1NyAwMDAwMCBuIAowMDAwMDAwNjk4IDAwMDAwIG4gCjAwMDAwMDA4MDcg"
    "MDAwMDAgbiAKCnRyYWlsZXIKPDwvU2l6ZSAxMi9Sb290IDEgMCBSL0lEWzw0QTQ5QzI5REMzQTkyNUMzOERDMkIwNkQ3MUMyODE2Mz48RTM3QjA3"
    "NkVCNjU5NEI5MkMyMDJEMUMzNjNDQkFGNkI+XT4+CnN0YXJ0eHJlZgo5MzUKJSVFT0YK"
)


def _seam_scripts() -> list[FakeScriptStep]:
    return [
        FakeScriptStep(match_order_id="seam_p1_p2", status="ok", raw_text=(GOOD / "seam_observe_p1_p2.json").read_text(encoding="utf-8"), actual_cost_micros=1_000),
        FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
        FakeScriptStep(match_order_id="seam_p3_p4", status="ok", raw_text=(GOOD / "seam_observe_p3_p4.json").read_text(encoding="utf-8"), actual_cost_micros=1_000),
        FakeScriptStep(match_order_id="seam_p4_p5", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
    ]


class TestPageRework(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        self.tmp_root = make_temp_dir("dpage_rework_")
        self.pdf_bytes = PDF.read_bytes()

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _env(self, name: str, clock=None):
        store = BookStore.create_book(
            self.tmp_root / name, book_id=name, title=name,
            selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        fake = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}), config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10), **({"clock": clock} if clock else {}))
        build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
        return store, fake, disp, BookRunner(disp), PageDriver(store, disp)

    def test_pending_seam_does_not_dispatch_transcribe(self) -> None:
        """观察单还没办完（待派/在办），不派照录，不给空半章清单。"""
        store, fake, disp, runner, driver = self._env("pending")
        try:
            driver.dispatch(driver.plan())  # 派四道观察，还没办
            actions = driver.plan()
            self.assertEqual([a for a in actions if a[0] == "transcribe"], [])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_missing_seam_dispatches_only_that_seam(self) -> None:
        """漏派一道页界，这一轮只补那一道，不同时派照录。"""
        store, fake, disp, runner, driver = self._env("miss_seam")
        try:
            driver.dispatch([("seam_observe", "p1_p2"), ("seam_observe", "p2_p3"), ("seam_observe", "p3_p4")])
            actions = driver.plan()
            self.assertEqual(actions, [("seam_observe", "p4_p5")])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_missing_transcribe_dispatches_only_that_page(self) -> None:
        """漏派一页照录，补上以后只派那一页。"""
        store, fake, disp, runner, driver = self._env("miss_tr")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            actions = driver.plan()
            self.assertEqual(len(actions), 5)
            # 故意漏掉 p5
            driver.dispatch([a for a in actions if a[1] != "p5"])
            actions2 = driver.plan()
            self.assertEqual(actions2, [("transcribe", "p5")])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_failed_seam_adjacent_pages_still_transcribe(self) -> None:
        """一道页界没办成（真坏回件），两边的页照常照录。"""
        store, fake, disp, runner, driver = self._env("failed_seam")
        try:
            good_p1p2 = (GOOD / "seam_observe_p1_p2.json").read_text(encoding="utf-8")
            good_p3p4 = (GOOD / "seam_observe_p3_p4.json").read_text(encoding="utf-8")
            fake.enqueue(
                FakeScriptStep(match_order_id="seam_p1_p2", status="ok", raw_text=good_p1p2, actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":"bad"}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":"bad"}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p3_p4", status="ok", raw_text=good_p3p4, actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p4_p5", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
            )
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            self.assertEqual(disp.get_work_order("seam_p2_p3")["status"], "failed")
            # 全部页界有交代（没办成也是交代），五页照录都获准
            actions = driver.plan()
            self.assertEqual(len([a for a in actions if a[0] == "transcribe"]), 5)
            # p2_p3 没办成，p2/p3 靠它那半边没半章，但 p1/p4 的半章在
            driver.dispatch([a for a in actions if a[0] == "transcribe"])
            self.assertEqual(disp.get_work_order("tr_p2")["step_materials"]["step1"]["expected_stamps"], [{
                "seam_id": "S001", "stamp_id": "S001_后", "position": "head",
                "role": "正文", "pos": "页顶正文首行", "words": "tations of what", "join_mode": "去掉连字符直接接"}])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zero_page_pdf_rejected(self) -> None:
        """没有页的 PDF：说成「一页也没有」，不留半本书。"""
        import io
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument.new()
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()
        store = BookStore.create_book(
            self.tmp_root / "zeropage", book_id="zeropage", title="zeropage",
            selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        try:
            from xinyiju.page_images import PdfRenderError
            with self.assertRaises(PdfRenderError) as ctx:
                build_page_images(store, original_id="orig_pdf", pdf_bytes=buf.getvalue(), filename="empty.pdf")
            self.assertIn("一页也没有", str(ctx.exception))
        finally:
            store.close()

    def test_failed_transcribe_other_pages_done(self) -> None:
        """第 3 页照录连交两次坏 JSON 走到没办成，另四页好件。"""
        store, fake, disp, runner, driver = self._env("fail_tr")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            for i in (1, 2, 4, 5):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            # p3 连交两次坏件
            fake.enqueue(
                FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text='{"blocks":"bad"}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text='{"blocks":"bad"}', actual_cost_micros=1_000),
            )
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "failed")
            # 四页办完
            for i in (1, 2, 4, 5):
                self.assertIsNotNone(store.get_adopted_artifact(f"p{i}", artifact_kind="transcribe"))
            # 第 3 页写成挂账
            prog = store.get_adopted_artifact("p3", artifact_kind="page_progress")
            self.assertEqual(prog.content["transcribe_state"], "没办成")
        finally:
            disp.close()
            fake.close()
            store.close()
        # 重开以后 plan() 是空的，不重派第 3 页
        store2 = BookStore.open_book(self.tmp_root / "fail_tr")
        fake2 = FakeConnector("fake_main")
        disp2 = BookDispatcher(store2, ConnectorRegistry({"fake_main": fake2}), config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
        driver2 = PageDriver(store2, disp2)
        try:
            self.assertEqual(driver2.plan(), [])
        finally:
            disp2.close()
            fake2.close()
            store2.close()

    def test_zoom_request_carries_crop_and_stamps(self) -> None:
        """第 3 页先要求放大，第二步实收带 S002_前、S003_前、整页图和局部图。"""
        store, fake, disp, runner, driver = self._env("zoom")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
            for i in (1, 2, 4, 5):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            # 第二步材料已补：半章 S002_前、S003_前
            tr3 = disp.get_work_order("tr_p3")
            step1 = tr3["step_materials"]["step1"]
            self.assertEqual([(s["seam_id"], s["stamp_id"], s["position"], s["role"]) for s in step1["expected_stamps"]],
                             [("S002", "S002_前", "tail", "正文"), ("S003", "S003_前", "tail", "原注")])
            step2 = tr3["step_materials"]["step2"]
            self.assertIn("zoom_crop", step2)
            # 库里那张局部图和照请求的框独立裁的逐字节相同
            from xinyiju.page_images import crop_page
            stored = store.read_original_bytes(step2["zoom_crop"])
            expected = crop_page(self.pdf_bytes, 3, [0.1, 0.1, 0.5, 0.5])
            self.assertEqual(stored, expected.png_bytes)
        finally:
            disp.close()
            fake.close()
            store.close()


    def test_blank_page_pdf(self) -> None:
        """三页中间一页空白，出三图、两件观察三件照录、空白页交 blank:true。"""
        import base64

        blank_pdf = base64.b64decode(_BLANK_PDF_B64)
        store = BookStore.create_book(
            self.tmp_root / "blank", book_id="blank", title="blank",
            selected_connector_name="fake_main", selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        fake = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}), config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10))
        runner = BookRunner(disp)
        driver = PageDriver(store, disp)
        try:
            build_page_images(store, original_id="orig_blank", pdf_bytes=blank_pdf, filename="blank3.pdf")
            fake.enqueue(
                FakeScriptStep(match_order_id="seam_p1_p2", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p2_p3", status="ok", raw_text='{"seams":[]}', actual_cost_micros=1_000),
            )
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            actions = driver.plan()
            self.assertEqual(len([a for a in actions if a[0] == "seam_observe"]), 0)
            self.assertEqual(len([a for a in actions if a[0] == "transcribe"]), 3)
            driver.dispatch(actions)
            blk = '{"label":"b1","role":"正文","text":"x","pos":"上部","note_no":"","head_stamp":"","tail_stamp":"","belongs_to":[],"box":null}'
            fake.enqueue(
                FakeScriptStep(match_order_id="tr_p1", status="ok", raw_text='{"blocks":[' + blk + '],"blank":false,"zoom_request":null,"seam_doubts":[]}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="tr_p2", status="ok", raw_text='{"blocks":[],"blank":true,"zoom_request":null,"seam_doubts":[]}', actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text='{"blocks":[' + blk + '],"blank":false,"zoom_request":null,"seam_doubts":[]}', actual_cost_micros=1_000),
            )
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("tr_p2")["status"], "completed")
            self.assertTrue(store.get_adopted_artifact("p2", artifact_kind="transcribe").content["blank"])
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zoom_step2_second_request_has_full_page_and_stamps(self) -> None:
        """第 3 页放大：真的跑到第二步，核第二次实收请求里有整页图、两枚半章、局部图。"""
        store, fake, disp, runner, driver = self._env("zoom2")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
            for i in (1, 2, 4, 5):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=(GOOD / "transcribe_p3.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            runner.run_until_idle()  # 第二步发出并办完
            reqs = [r for r in fake.get_received_requests() if r["order_id"] == "tr_p3"]
            self.assertEqual(len(reqs), 2)
            step2_req = reqs[1]
            self.assertEqual(step2_req["step_no"], 2)
            ctx = step2_req["step_context"]
            self.assertIn("full_page", ctx)
            self.assertIn("zoom_crop", ctx)
            stamps = json.dumps(ctx.get("expected_stamps") or [], ensure_ascii=False)
            self.assertIn("S002_前", stamps)
            self.assertIn("S003_前", stamps)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_transcribe_uses_next_round(self) -> None:
        """照录用下一个轮号（观察第 1 轮，照录第 2 轮）。"""
        store, fake, disp, runner, driver = self._env("round")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            driver.dispatch(driver.plan())
            for i in range(1, 6):
                self.assertEqual(disp.get_work_order(f"tr_p{i}")["round_no"], 2)
            for b in ("p1_p2", "p2_p3", "p3_p4", "p4_p5"):
                self.assertEqual(disp.get_work_order(f"seam_{b}")["round_no"], 1)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_page_progress_idempotent(self) -> None:
        """page_progress 没变就不存；handling_count 写 0。"""
        store, fake, disp, runner, driver = self._env("prog")
        try:
            for _ in range(5):
                driver.process_results()
            vers = store.list_artifact_versions("p1", artifact_kind="page_progress")
            self.assertEqual(len(vers), 1)
            self.assertEqual(vers[0].content["handling_count"], 0)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_dispatch_verifies_images_again(self) -> None:
        """派活以前再核一次：列计划时核过，列完到派之间图坏了也要停。"""
        store, fake, disp, runner, driver = self._env("verify2")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            actions = driver.plan()  # 列计划时图是好的
            for f in store.originals_dir.glob("page_img_p2__*"):
                os.chmod(f, stat.S_IWRITE)
                f.write_bytes(b"corrupted")
            from xinyiju.page_images import PdfRenderError
            with self.assertRaises(PdfRenderError):
                driver.dispatch(actions)
        finally:
            disp.close()
            fake.close()
            store.close()


    def test_zoom_crop_content_mismatch_rejected(self) -> None:
        """同名局部图不比内容是坏件：预先存一张不同内容的，补给时要报错。"""
        store, fake, disp, runner, driver = self._env("zoom_cont")
        try:
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            store.add_original("zoom_p3", "p3_zoom.png", b"different content")
            zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
            for i in (1, 2, 4, 5):
                fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
            fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            from xinyiju.page_images import PdfRenderError
            with self.assertRaises(PdfRenderError):
                driver.process_results()
        finally:
            disp.close()
            fake.close()
            store.close()

    def _to_zoom_step2(self, name: str, clock=None):
        """办到第 3 页照录要求放大、局部图已经补给第二步、还没发第二步。"""
        store, fake, disp, runner, driver = self._env(name, clock=clock)
        fake.enqueue(*_seam_scripts())
        self._round(driver, runner)
        zoom_req = '{"blocks":[],"blank":false,"zoom_request":{"x1":0.1,"y1":0.1,"x2":0.5,"y2":0.5,"reason":"小字"},"seam_doubts":[]}'
        for i in (1, 2, 4, 5):
            fake.enqueue(FakeScriptStep(match_order_id=f"tr_p{i}", status="ok", raw_text=(GOOD / f"transcribe_p{i}.json").read_text(encoding="utf-8"), actual_cost_micros=1_000))
        fake.enqueue(FakeScriptStep(match_order_id="tr_p3", status="ok", raw_text=zoom_req, actual_cost_micros=1_000))
        self._round(driver, runner)
        order = disp.get_work_order("tr_p3")
        self.assertEqual((order["status"], order["current_step"]), ("pending", 2))
        self.assertIn("zoom_crop", order["step_materials"]["step2"])
        return store, fake, disp, runner, driver

    @staticmethod
    def _round(driver, runner) -> None:
        """真实次序走一轮：列计划、派活、办到没活、处理收件。"""
        driver.dispatch(driver.plan())
        runner.run_until_idle()
        driver.process_results()

    @staticmethod
    def _spoil_crop(store, how: str) -> None:
        files = list(store.originals_dir.glob("zoom_p3__*"))
        assert len(files) == 1
        os.chmod(files[0], stat.S_IWRITE)
        if how == "lost":
            files[0].unlink()
        else:
            files[0].write_bytes(b"corrupted")

    @staticmethod
    def _good_p3(**kw) -> FakeScriptStep:
        kw.setdefault("status", "ok")
        kw.setdefault("raw_text", (GOOD / "transcribe_p3.json").read_text(encoding="utf-8") if kw["status"] == "ok" else "")
        return FakeScriptStep(match_order_id="tr_p3", actual_cost_micros=1_000, **kw)

    def _assert_stops_before_send(self, fake, disp, driver, runner) -> None:
        from xinyiju.page_images import PdfRenderError

        before = fake.count_received_requests()
        with self.assertRaisesRegex(PdfRenderError, "p3"):
            self._round(driver, runner)
        self.assertEqual(fake.count_received_requests(), before)  # 坏图一次也没发出去
        self.assertNotEqual(disp.get_work_order("tr_p3")["status"], "completed")

    def _check_reverify_after_supply(self, how: str) -> None:
        """局部图补过以后坏了或丢了：照真实次序再走一轮，发出以前就停，实收不增加。"""
        store, fake, disp, runner, driver = self._to_zoom_step2(f"zoom_rever_{how}")
        try:
            self._spoil_crop(store, how)
            fake.enqueue(self._good_p3())
            self._assert_stops_before_send(fake, disp, driver, runner)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zoom_crop_reverify_after_supply_bad(self) -> None:
        self._check_reverify_after_supply("bad")

    def test_zoom_crop_reverify_after_supply_lost(self) -> None:
        self._check_reverify_after_supply("lost")

    def test_read_book_rechecks_zoom_material_after_restart_before_sending(self) -> None:
        from xinyiju.d_flow import read_book
        from xinyiju.page_images import PdfRenderError

        store, fake, disp, _, _ = self._to_zoom_step2("read_zoom_recheck")
        try:
            # 保留校验值正确的原件，只把已存的材料指针换成另一页。
            materials = disp.get_work_order("tr_p3")["step_materials"]
            materials["step2"]["zoom_crop"] = "page_img_p2"
            with store.immediate_transaction() as conn:
                conn.execute("UPDATE work_orders SET step_materials_json = ? WHERE order_id = ?",
                             (json.dumps(materials), "tr_p3"))
            disp.close()
            store.close()
            store = BookStore.open_book(self.tmp_root / "read_zoom_recheck")
            disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake}))
            fake.enqueue(self._good_p3())
            before = fake.count_received_requests()
            with self.assertRaisesRegex(PdfRenderError, "p3"):
                read_book(store, disp, pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
            self.assertEqual(fake.count_received_requests(), before)
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "pending")
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zoom_crop_spoiled_between_plan_and_dispatch(self) -> None:
        """列完计划才坏的，派活以前也要核出来。"""
        from xinyiju.page_images import PdfRenderError

        store, fake, disp, runner, driver = self._to_zoom_step2("zoom_gap")
        try:
            actions = driver.plan()
            self._spoil_crop(store, "bad")
            with self.assertRaisesRegex(PdfRenderError, "p3"):
                driver.dispatch(actions)
        finally:
            disp.close()
            fake.close()
            store.close()

    def _check_waiting_to_resend(self, status: str, spoil: bool) -> None:
        """第二步没有回音、没有受理，等着再发的时候图坏了：到点也不许发；图是好的照常办完。"""
        now = [1000.0]
        store, fake, disp, runner, driver = self._to_zoom_step2(f"zoom_{status}_{spoil}", clock=lambda: now[0])
        try:
            fake.enqueue(self._good_p3(status=status), self._good_p3())
            self._round(driver, runner)
            self.assertIn(disp.get_work_order("tr_p3")["status"], ("uncertain", "pending"))
            now[0] += 60
            if spoil:
                self._spoil_crop(store, "bad")
                self._assert_stops_before_send(fake, disp, driver, runner)
            else:
                for _ in range(3):
                    self._round(driver, runner)
                    now[0] += 60
                self.assertEqual(disp.get_work_order("tr_p3")["status"], "completed")
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_zoom_crop_reverify_while_waiting_to_resend_no_response_spoiled(self) -> None:
        self._check_waiting_to_resend("no_response", True)

    def test_zoom_crop_reverify_while_waiting_to_resend_no_response_good(self) -> None:
        self._check_waiting_to_resend("no_response", False)

    def test_zoom_crop_reverify_while_waiting_to_resend_not_accepted_spoiled(self) -> None:
        self._check_waiting_to_resend("not_accepted", True)

    def test_zoom_crop_reverify_while_waiting_to_resend_not_accepted_good(self) -> None:
        self._check_waiting_to_resend("not_accepted", False)

    @staticmethod
    def _damage(store, original_id: str, how: str) -> None:
        """把登记过的原件弄坏：坏字节、丢文件、换成另一张有效 PNG。"""
        (path,) = store.originals_dir.glob(f"{original_id}__*")
        other = store.read_original_bytes("page_img_p1")
        os.chmod(path, stat.S_IWRITE)
        if how == "lost":
            path.unlink()
        else:
            path.write_bytes(other if how == "swapped" else b"corrupted")

    @staticmethod
    def _repair(store, original_id: str, rel_path, data: bytes) -> None:
        path = store.book_dir / rel_path
        if path.exists():
            os.chmod(path, stat.S_IWRITE)
        path.write_bytes(data)

    @staticmethod
    def _snapshot(store, original_id: str):
        rec = next(r for r in store.list_originals() if r.original_id == original_id)
        return rec.rel_path, store.read_original_bytes(original_id)

    def _assert_not_sent(self, store, fake, disp, runner, order_id: str, original_id: str, status: str) -> None:
        before = fake.count_received_requests()
        failures = store.get_book_meta()["consecutive_failures"]
        with self.assertRaises(OriginalIntegrityError) as ctx:
            runner.run_until_idle()
        self.assertIn(order_id, str(ctx.exception))
        self.assertIn(original_id, str(ctx.exception))
        self.assertEqual(fake.count_received_requests(), before)
        self.assertEqual(disp.get_work_order(order_id)["status"], status)
        last = disp.list_attempts(order_id)[-1]
        self.assertEqual(
            (last["outcome"], last["accounting_state"], last["actual_cost_micros"]),
            ("not_accepted", "released", 0),
        )
        self.assertEqual(store.get_book_meta()["consecutive_failures"], failures)

    def _check_damaged_after_dispatch(self, how: str) -> None:
        """派完活以后、真正发出以前局部图坏了：不发；修好以后照常办完。"""
        store, fake, disp, runner, driver = self._to_zoom_step2(f"send_{how}")
        try:
            rel_path, data = self._snapshot(store, "zoom_p3")
            driver.dispatch(driver.plan())
            self._damage(store, "zoom_p3", how)
            fake.enqueue(self._good_p3())
            self._assert_not_sent(store, fake, disp, runner, "tr_p3", "zoom_p3", "pending")
            self._repair(store, "zoom_p3", rel_path, data)
            before = fake.count_received_requests()
            self._round(driver, runner)
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "completed")
            self.assertEqual(fake.count_received_requests(), before + 1)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_damaged_after_dispatch_is_not_sent_bad(self) -> None:
        self._check_damaged_after_dispatch("bad")

    def test_damaged_after_dispatch_is_not_sent_lost(self) -> None:
        self._check_damaged_after_dispatch("lost")

    def test_damaged_after_dispatch_is_not_sent_swapped(self) -> None:
        self._check_damaged_after_dispatch("swapped")

    def test_unreadable_after_dispatch_is_not_sent(self) -> None:
        """局部图读不出来（没有权限一类）：同样发前取消，单子不卡在在办。"""
        store, fake, disp, runner, driver = self._to_zoom_step2("send_unreadable")
        try:
            driver.dispatch(driver.plan())
            fake.enqueue(self._good_p3())
            real = store.read_original_bytes

            def read(original_id: str) -> bytes:
                if original_id == "zoom_p3":
                    raise PermissionError("拒绝访问")
                return real(original_id)

            with mock.patch.object(store, "read_original_bytes", side_effect=read):
                self._assert_not_sent(store, fake, disp, runner, "tr_p3", "zoom_p3", "pending")
            self._round(driver, runner)
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "completed")
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_damaged_before_reissue_is_not_sent(self) -> None:
        """没有回音、到点补发时局部图坏了：不发，单子回到结果不明；修好以后能办完。"""
        now = [1000.0]
        store, fake, disp, runner, driver = self._to_zoom_step2("send_reissue", clock=lambda: now[0])
        try:
            rel_path, data = self._snapshot(store, "zoom_p3")
            fake.enqueue(self._good_p3(status="no_response"), self._good_p3())
            self._round(driver, runner)
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "uncertain")
            now[0] += 60
            driver.dispatch(driver.plan())
            self._damage(store, "zoom_p3", "swapped")
            self._assert_not_sent(store, fake, disp, runner, "tr_p3", "zoom_p3", "uncertain")
            previous = disp.list_attempts("tr_p3")[-2]
            self.assertEqual((previous["outcome"], previous["is_superseded"]), ("uncertain", 0))
            self._repair(store, "zoom_p3", rel_path, data)
            before = fake.count_received_requests()
            self._round(driver, runner)
            self.assertEqual(disp.get_work_order("tr_p3")["status"], "completed")
            self.assertEqual(fake.count_received_requests(), before + 1)
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_damaged_page_image_after_dispatch_is_not_sent(self) -> None:
        """普通整页图在观察单派完以后坏了，也不发。"""
        store, fake, disp, runner, driver = self._env("send_page")
        try:
            rel_path, data = self._snapshot(store, "page_img_p2")
            fake.enqueue(*_seam_scripts())
            driver.dispatch(driver.plan())
            self._damage(store, "page_img_p2", "bad")
            self._assert_not_sent(store, fake, disp, runner, "seam_p1_p2", "page_img_p2", "pending")
            self.assertEqual(fake.count_received_requests(), 0)
            self._repair(store, "page_img_p2", rel_path, data)
            runner.run_until_idle()
            self.assertEqual(disp.get_work_order("seam_p1_p2")["status"], "completed")
        finally:
            disp.close()
            fake.close()
            store.close()

    def test_seam_ids_wait_for_all_boundaries(self) -> None:
        """骑缝号不等齐就发是坏件：只办成一道页界，其余还没办，不发骑缝号也不派照录。"""
        store, fake, disp, runner, driver = self._env("seam_wait")
        try:
            good_p3p4 = (GOOD / "seam_observe_p3_p4.json").read_text(encoding="utf-8")
            fake.enqueue(
                FakeScriptStep(match_order_id="seam_p1_p2", status="no_response", query_state="unknown", actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p2_p3", status="no_response", query_state="unknown", actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p3_p4", status="ok", raw_text=good_p3p4, actual_cost_micros=1_000),
                FakeScriptStep(match_order_id="seam_p4_p5", status="no_response", query_state="unknown", actual_cost_micros=1_000),
            )
            driver.dispatch(driver.plan())
            runner.run_until_idle()
            driver.process_results()
            seams = store.list_adopted_artifacts(artifact_kind="seam")
            self.assertEqual(seams, {})
            # 也没派照录（其余页界还没交代）
            actions = driver.plan()
            self.assertEqual([a for a in actions if a[0] == "transcribe"], [])
        finally:
            disp.close()
            fake.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
