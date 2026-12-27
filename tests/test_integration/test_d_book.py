"""五页样书从产品主入口 read_book 一路走到交底本。

不用更强型号的那条扩充成从命令走的正常一趟和强关一趟，读页这一段原来核的都还在。
"""

from __future__ import annotations

import collections
import json
import shutil
import unittest
from pathlib import Path

from tests.test_integration import test_e_book, test_f_commands
from xinyiju import book_app
from unittest.mock import patch
from tests import d_book_scripts as scripts
from tests import e_book_runs as runs
from tests import f_book_runs as f
from tests.d_expected import assert_expected_draft
from tests.helpers import cache_page_rendering, make_temp_dir, own_settings, rmtree_safe
from tests.test_integration.test_e_publish import files_of
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG
from xinyiju.d_deliver import check_draft, open_page, read_snapshot
from xinyiju.d_draft import DraftCheckError
from xinyiju.d_flow import read_book
from xinyiju.storage import BookStore


def hold(entered: Path, release: Path) -> dict:
    """压住这一件：收下以后写 entered，等 release 出现才交回。"""
    return {"entered_signal_path": str(entered), "release_signal_path": str(release), "hold_timeout_seconds": 60.0}


class TestWholeBook(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        self.home = own_settings(self)
        self.tmp = make_temp_dir("dbook_")
        self.addCleanup(rmtree_safe, self.tmp)

    def run_book(self, strong: bool, *, zoom: bool = False, budget: int = 10_000_000):
        store = BookStore.create_book(
            self.tmp / f"book_{strong}_{budget}", book_id="b", title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=budget,
            process_models={"reading_review_second": scripts.STRONG} if strong else None,
        )
        fake, disp = scripts.open_dispatcher(store)
        for resource in (store, fake, disp):
            self.addCleanup(resource.close)
        steps = scripts.happy_steps(strong)
        if zoom:
            req = {"blocks": [], "blank": False, "seam_doubts": [], "zoom_request": {
                "x1": 0.1, "y1": 0.1, "x2": 0.5, "y2": 0.5, "reason": "小字",
            }}
            steps.insert(6, scripts.step("tr_p3", json.dumps(req)))
        fake.enqueue(*steps)
        snap = read_book(store, disp, pdf_bytes=scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
        return store, fake, disp, snap

    def test_five_pages_to_the_draft_in_24_requests(self) -> None:
        store, fake, disp, snap = self.run_book(strong=True)
        assert_expected_draft(self, snap)
        requests = fake.get_received_requests()
        self.assertEqual(
            collections.Counter(r["order_id"] for r in requests),
            {**{f"seam_p{i}_p{i + 1}": 1 for i in range(1, 5)}, **{f"tr_p{i}": 1 for i in range(1, 6)},
             "rv1a_p3": 1, "rv1a_p4": 1, "rv1b_p3": 1, "rv1b_p4": 1,
             **{f"pf_p{i}": 2 for i in range(1, 6)}, "rv2a_p1": 1},
        )
        self.assertEqual(len(requests), 24)
        self.assert_materials(requests, disp)
        # 两页各提一次的抄错只改一次：只有那一段多一版，段号不变
        self.assertEqual({s["segment_id"]: s["version_no"] for s in snap["segments"] if s["version_no"] != 1},
                         {"U0003": 2})
        self.assertIn("fatalist", snap["segments"][2]["text"])
        self.assertEqual(snap["failed_conclusions"], [])
        self.assertEqual(sorted(sorted(r["doubt_ids"]) for r in snap["unsure"]),
                         [["Q1", "Q2", "Q3", "Q4"], ["Q5"]])
        self.assertEqual([snap["page_progress"][f"p{i}"]["handling_count"] for i in range(1, 6)], [2, 1, 1, 1, 1])
        self.assertEqual(snap["page_progress"]["p1"]["proofread_state"], "有疑问")
        self.assertEqual(snap["page_progress"]["p3"]["proofread_state"], "没发现疑问")
        # 办完以后再开一次，什么都不再派，交的还是同一份
        again = read_book(store, disp, pdf_bytes=scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
        self.assertEqual(again, snap)
        self.assertEqual(fake.count_received_requests(), 24)
        for page in snap["pages"]:
            self.assertEqual(open_page(store, page["page_id"])[:4], b"\x89PNG")

    def assert_materials(self, requests, disp) -> None:
        """看假连接实收的请求。"""
        def images(page):
            return f"page_img_{page}"

        sent = {}
        for r in requests:
            sent.setdefault(r["order_id"], []).append(r)
            self.assertNotIn("orig_pdf", json.dumps(r["step_context"]))  # 哪一步都没有原文件和文字层
        ctx = sent["seam_p1_p2"][0]["step_context"]
        self.assertEqual((ctx["prev_page_image"], ctx["next_page_image"]), (images("p1"), images("p2")))
        first, second = (r["step_context"] for r in sent["pf_p1"])
        self.assertEqual(set(first), {"page_images", "is_last_page"})
        self.assertEqual(set(second), {"page_images", "is_last_page", "draft_segments", "skipped_blocks",
                                       "previous_steps"})
        self.assertEqual(second["page_images"], [images("p1"), images("p2")])
        self.assertEqual([s["segment_id"] for s in second["draft_segments"]],
                         [f"U{i:04d}" for i in range(1, 7)])
        self.assertEqual({s["page_id"] for s in second["skipped_blocks"]}, {"p1", "p2"})
        self.assertEqual(sent["pf_p5"][0]["step_context"]["page_images"], [images("p5")])
        # 两页各提的 fatelist 并成一件，一次派两个疑问号
        self.assertEqual(len(sent["rv2a_p1"]), 1)
        self.assertEqual(len(disp.get_work_order("rv2a_p1")["target_units"]), 2)
        typo = sent["rv2a_p1"][0]["step_context"]
        self.assertEqual([(z["page_id"], z["box"][1]) for z in typo["zoom_images"]], [("p2", 0.0), ("p2", 0.45)])
        self.assertEqual(typo["page_images"], [images("p1"), images("p2")])
        self.assertEqual([z["page_id"] for z in sent["rv1a_p3"][0]["step_context"]["zoom_images"]], ["p3", "p3"])
        self.assertEqual(sent["rv1b_p3"][0]["model_name"], scripts.STRONG)
        self.assertEqual(sent["rv1a_p3"][0]["model_name"], "fake-m1")

    def test_without_the_stronger_model_22_requests_and_bad_page_image_blocks_delivery(self) -> None:
        """一条命令正常办完；同一份 PDF 另办一趟，强关六次、停一次、搬一次家。两趟的网页逐字节相同。"""
        normal, ledger = self.tmp / "我的 书架" / "薄线 五页", self.tmp / "正常.收件"
        normal.mkdir(parents=True)
        # 只观察原命令调用，仍由默认配置、回件册和三个真实入口办书。
        points, published = [], []
        hook = book_app._App.hook
        publish = book_app.e_publish.make_web

        def observe(app, point):
            points.append(point)
            return hook(app, point)

        def observe_web(*args, **kwargs):
            result = publish(*args, **kwargs)
            published.append(result)
            return result

        with patch.object(book_app._App, "hook", observe), patch.object(book_app.e_publish, "make_web", observe_web):
            code, said = f.command("开办", f.PDF, normal, "--书名", "薄线 集", "--收件记录", ledger)
        self.assertEqual(code, 0, said)
        self.assertIn(str(normal / "web" / "v0001" / "index.html"), said)
        runs.assert_default_chain(self, normal, ledger)
        f.assert_all_settled(self, normal, ledger, 35)
        self.assertEqual(f.peak(normal), 340_000 + f.MAX_COST)
        f.assert_progress(self, normal, ledger, "办到哪一步：办完了", "账上：350（", "没办成的：没有", "v0001")

        made, = published
        self.assertEqual((made.web_version, made.made_now), ("v0001", True))
        self.assertEqual(made.index_path, normal / "web" / "v0001" / "index.html")
        e = test_e_book.TestPdfToWeb()
        e.book, e.ledger = normal, ledger
        e.assert_nothing_more()
        command = test_f_commands.TestOneCommand()
        command.ledger = ledger
        command.check_normal(normal, said, points, 350)

        rough = self.first_gate()
        self.assertEqual(files_of(rough / "web" / "v0001"), files_of(normal / "web" / "v0001"))

    def first_gate(self) -> Path:
        """每次强关都真的结束进程，再用继续接上。交回搬家以后办完的那本书。"""
        book, ledger = self.tmp / "第一关" / "薄线 五页", self.tmp / "第一关.收件"
        book.parent.mkdir()
        go_on = ("继续", book, "--收件记录", ledger)

        def sent() -> list[str]:
            return [r["order_id"] for r in f.received(ledger)]

        def killed(*argv, kill_at: str = "", **catalog) -> None:
            code, said, err = self.window(*argv, kill_at=kill_at, catalog=catalog).finish()
            self.assertEqual(code, f.EXIT_KILLED, said + err)

        # 1 PDF 刚存好，应办页单还没写
        killed("开办", f.PDF, book, "--书名", "薄线 集", "--收件记录", ledger, kill_at="original_saved")
        self.assertEqual(f.rows(book, "SELECT original_id FROM originals"), [("orig_pdf",)])
        self.assertEqual(f.rows(book, "SELECT artifact_kind FROM artifact_versions"), [("book_place",)])  # 只记了书夹在哪里
        self.assertEqual(sent(), [])

        # 2 骑缝开了，只照录了一页
        killed(*go_on, kill_at="one_transcribe")
        looks = [f"pf_p{i}" for i in range(1, 6)]  # 先看原页和看接缝同一轮
        self.assertEqual(sent(), ["seam_p1_p2", "seam_p2_p3", "seam_p3_p4", "seam_p4_p5", *looks, "tr_p1"])

        # 3 第 3 页照录，对方已经受理，回件还没存下
        killed(*go_on, changed={"tr_p3#1": {"crash_before_returning": True}})
        self.assertEqual(sent()[10:], ["tr_p2", "tr_p3"])
        third = f.received(ledger)[-1]["attempt_id"]
        self.assertEqual(self.sending(book, third), ("in_flight", None))
        self.assertEqual(f.queries(ledger), [])

        # 同一本书先停再继续，保留强关、停止、查回连续发生的覆盖。
        windows = test_f_commands.TestTwoWindows()
        windows.ledger = ledger
        windows.check_interrupted(book)

        # 4 恢复已经开始，那件还没办完：查询已经问出去，结果还没拿到
        killed(*go_on, kill_in_query=True)
        self.assertEqual(self.sending(book, third), ("uncertain", None))  # 恢复的第一步已经存下
        self.assertEqual(f.rows(book, "SELECT status FROM work_orders WHERE order_id = 'tr_p3'"), [("uncertain",)])
        events = [e for (e,) in f.rows(book, "SELECT event_type FROM order_events WHERE attempt_id = ?", third)]
        self.assertIn("attempt_uncertain", events)
        self.assertNotIn("response_persisted", events)
        self.assertEqual(f.queries(ledger), [third])
        self.assertEqual(len(sent()), 12)

        # 5 底本已经交出，第一张翻译还没派。途中压住第 4 页照录，看一次进度
        entered, release = self.tmp / "第四页在外", self.tmp / "放行第四页"
        working = self.window(*go_on, kill_at="draft_ready", catalog={"changed": {"tr_p4#1": hold(entered, release)}})
        f.wait_for(entered)
        f.assert_progress(self, book, ledger, "：正在办", "办到哪一步：读页", "照录：办了 3 件，共 5 件", out=1)
        release.touch()
        code, said, err = working.finish()
        self.assertEqual(code, f.EXIT_KILLED, said + err)
        self.assertEqual(f.queries(ledger), [third, third])  # 再查一次就查到了，没有重发
        self.assertEqual(self.sending(book, third)[0], "processed")
        self.assert_draft_after_recovery(book)
        self.assertEqual(len(sent()), 22)
        self.assertEqual(f.rows(book, "SELECT order_id FROM work_orders WHERE order_id LIKE 'tl_%'"), [])

        self.assertEqual(f.rows(book, "SELECT COUNT(*) FROM order_events WHERE event_type = 'book_resumed'"), [(1,)])

        # 第二批翻译在外时停止，收完整夹拷走，原处改名
        moved = self.stop_and_move(book, ledger)
        old = self.tmp / "旧的不用"
        old_digest = f.book_digest(old)
        # 换了地方，先认过才接着花钱；没认以前点继续，一件也不发
        code, said = f.command("继续", moved, "--收件记录", ledger)
        self.assertEqual((code, len(sent())), (3, 24), said)
        self.assertIn("可能是移动过来的", said)
        self.assertEqual(f.command("认这里", moved)[0], 0)
        self.assertTrue((self.home / "办理处.json").is_file())  # 登记落在隔开的设置夹里
        go_on = ("继续", moved, "--收件记录", ledger)

        # 6 译文都落完，网页还没开始写
        killed(*go_on, kill_at="before_web")
        self.assertEqual(len(sent()), 35)
        self.assertFalse((moved / "web").exists())
        self.assertEqual(f.rows(moved, "SELECT 1 FROM artifact_versions WHERE artifact_kind = 'web_request'"), [])

        code, said = f.command(*go_on)
        self.assertEqual(code, 0, said)
        self.assertIn(str(moved / "web" / "v0001" / "index.html"), said)
        runs.assert_default_chain(self, moved, ledger)
        f.assert_all_settled(self, moved, ledger, 35)
        self.assertEqual(f.peak(moved), 340_000 + f.MAX_COST)
        self.assertEqual(f.queries(ledger), [third, third])
        self.assertEqual(f.rows(moved, "SELECT COUNT(*) FROM order_events WHERE event_type = 'book_resumed'"), [(3,)])  # 多的一次是没认地方以前白点的那次继续
        f.assert_progress(self, moved, ledger, "办到哪一步：办完了", "账上：350（", "没办成的：没有")
        self.assertEqual(f.book_digest(old), old_digest)
        self.assertEqual(len({r["attempt_id"] for r in f.received(ledger)}), 35)
        return moved

    def window(self, *argv, **kwargs) -> f.Window:
        window = f.Window(*argv, **kwargs)
        self.addCleanup(window.kill)
        return window

    def sending(self, book: Path, attempt_id: str) -> tuple:
        """这次发送的结局，和存下的原始回件。"""
        return f.rows(book, "SELECT outcome, raw_response_json FROM send_attempts WHERE attempt_id = ?", attempt_id)[0]

    def assert_draft_after_recovery(self, book: Path) -> None:
        """四次强关、恢复以后交出的底本照原样核；弄坏第 3 页的页图只在停写的副本上做，主本不动。"""
        copy = Path(shutil.copytree(book, self.tmp / "隔离副本"))
        store = BookStore.open_book(book)
        try:
            assert_expected_draft(self, read_snapshot(store))
        finally:
            store.close()
        before = f.book_digest(book)
        store = BookStore.open_book(copy)
        try:
            assert_expected_draft(self, read_snapshot(store))
            check_draft(store, CONFIG)  # 弄坏以前是好的
            path = next(store.originals_dir.glob("page_img_p3*"))
            path.chmod(0o600)
            path.write_bytes(store.read_original_bytes("page_img_p2"))
            with self.assertRaisesRegex(DraftCheckError, "p3"):
                check_draft(store, CONFIG)
        finally:
            store.close()
        self.assertEqual(f.book_digest(book), before)

    def stop_and_move(self, book: Path, ledger: Path) -> Path:
        """第二批翻译在外时从另一个窗口停止；收完说可以拷，才拷走、原处改名。交回新地方。"""
        entered, release = self.tmp / "第二批在外", self.tmp / "放行第二批"
        working = self.window("继续", book, "--收件记录", ledger,
                              catalog={"changed": {"tl_U0007#1": hold(entered, release)}})
        windows = test_f_commands.TestTwoWindows()
        windows.root, windows.ledger = self.tmp, ledger
        self.addCleanup(windows.doCleanups)
        moved = windows.check_move(book, working, entered, release, catalog=True)
        f.assert_progress(self, moved, ledger, "停着，原因：你停止了发送", "办到哪一步：翻译")
        return moved

    def test_transcribe_zoom_continues_in_the_same_read_book_call(self) -> None:
        for strong, count in ((True, 25), (False, 23)):
            with self.subTest(strong=strong):
                _, fake, _, snap = self.run_book(strong=strong, zoom=True)
                assert_expected_draft(self, snap)
                requests = fake.get_received_requests()
                self.assertEqual(len(requests), count)
                first, second = [r["step_context"] for r in requests if r["order_id"] == "tr_p3"]
                self.assertNotIn("zoom_crop", first)
                self.assertEqual(second["zoom_crop"], "zoom_p3")

    def test_transcribe_zoom_stops_if_the_second_step_cannot_get_budget(self) -> None:
        # 看接缝 4 件、先看原页 5 件、照录 5 件，各花一千、各占十万：第 14 件正好占得下，第 3 页的第二步差一千
        store, fake, disp, snap = self.run_book(strong=False, zoom=True, budget=113_000)
        self.assertIsNone(snap)
        self.assertEqual(fake.count_received_requests(), 14)
        self.assertEqual(store.get_book_meta()["stop_reason"], "budget_exhausted")
        order = disp.get_work_order("tr_p3")
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["step_materials"]["step2"]["zoom_crop"], "zoom_p3")


if __name__ == "__main__":
    unittest.main()
