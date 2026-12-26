"""试读看过的图，扩书以后再对校时省不省得掉头一步。

全都一样才省：每次只改一样，就要恢复成两步都发。第二步永远照现在的底本重发。
发了几次、发的是什么，一律数假模型那一头实收的。
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.h_books import PAGES, QuickBook
from xinyiju import d_draft as d
from xinyiju import d_deliver, d_page, d_phase
from xinyiju.d_flow import ReadDriver
from xinyiju.registry import PROCESS_REGISTRY
from xinyiju.resume import BookRunner


class TestReuse(QuickBook):
    def trial(self, pages=("p3", "p4"), sample: str = "薄线五页") -> None:
        self.quick_book(sample=sample)
        self.open_phase(d_phase.TRIAL, list(pages))
        self.read()

    def formal(self, page: str = "p4", pages=PAGES) -> list[dict]:
        """接着办到头，交回扩书以后对校这一页的单子实发了哪几步。"""
        self.open_phase(d_phase.FORMAL, list(pages))
        self.read()
        return self.steps(f"pf2_{page}")

    def steps(self, order_id: str) -> list[dict]:
        return [r["request_payload"] for r in self.fake.get_received_requests() if r["order_id"] == order_id]

    def data(self, **changed) -> None:
        patcher = mock.patch.dict(self.fake.book.data, changed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_same_pictures_are_looked_at_once_and_the_new_draft_is_checked(self) -> None:
        self.trial()
        first, second = self.steps("pf_p4")
        # 派好、还没发就断电：重开以后不重开单，也不补看图
        self.open_phase(d_phase.FORMAL, PAGES)
        driver, runner = ReadDriver(self.store, self.disp), BookRunner(self.disp)
        while driver._order_status("pf2_p4") is None:
            runner.run_until_idle()
            driver.process_results()
            driver.dispatch(driver.plan())
        self.assertEqual(driver._order_status("pf2_p4"), "pending")
        self.reopen()
        full = self.read()
        sent, = self.steps("pf2_p4")
        self.assertEqual((sent["step_no"], [s["payload"] for s in sent["step_context"]["previous_steps"]]), (2, [{"status": "已看完", "notes": ""}]))
        self.assertEqual(sent["step_context"]["page_images"], first["step_context"]["page_images"])
        # 第二步拿到的是接上第 5 页以后的底本，不是试读那一版
        old, new = ({s["segment_id"]: s["text"] for s in x["step_context"]["draft_segments"]} for x in (second, sent))
        self.assertGreater(len(new), len(old))
        now = {s["segment_id"]: s["text"] for s in full["segments"]}
        self.assertEqual({k: v for k, v in new.items() if now.get(k) != v}, {})
        # 账上只有真发的那一次，没有零价的回件；来源写在单子上
        rows = self.store.conn.execute("SELECT step_no, actual_cost_micros FROM send_attempts WHERE order_id = 'pf2_p4'").fetchall()
        self.assertEqual([r[0] for r in rows], [2])
        self.assertGreater(rows[0][1], 0)
        source = json.loads(self.store.conn.execute("SELECT reused_json FROM work_orders WHERE order_id = 'pf2_p4'").fetchone()[0])
        self.assertEqual((source["source_order_id"], source["source_attempt_id"], [i for i, _ in source["images"]]),
                         ("pf_p4", self.disp.list_attempts("pf_p4")[0]["attempt_id"], ["page_img_p4", "page_img_p5"]))

    def assert_looked_again(self, sent: list[dict]) -> None:
        self.assertEqual([s["step_no"] for s in sent], [1, 2])

    def test_a_page_drawn_again(self) -> None:
        """现在的核图不许同一页换图号，会先停下；这里放过那一道，只考沿用这一道自己守不守得住。"""
        self.trial()
        manifest = self.store.get_adopted_artifact("book", artifact_kind="page_manifest").content
        page = manifest["pages"][3]
        self.store.add_original("page_img2_p4", "p4.png", self.store.read_original_bytes("page_img_p4"))
        page["page_image_original_id"] = "page_img2_p4"
        self.store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content=manifest)
        skip = lambda *_, **__: []  # noqa: E731
        with mock.patch.object(d_page, "verify_page_images", skip), mock.patch.object(d_deliver, "verify_page_images", skip):
            self.assert_looked_again(self.formal())

    def test_other_instructions(self) -> None:
        self.trial()
        real = PROCESS_REGISTRY.build_format_instructions
        with mock.patch.object(PROCESS_REGISTRY, "build_format_instructions",
                               lambda name, step_no=1: real(name, step_no=step_no) + ("再看一眼页边。" if (name, step_no) == ("proofread", 1) else "")):
            self.assert_looked_again(self.formal())

    def test_another_model(self) -> None:
        self.trial()
        self.store.conn.execute("UPDATE book_meta SET selected_model = 'fake-m2'")
        self.assert_looked_again(self.formal())

    def test_the_first_check_never_finished(self) -> None:
        self.trial_with_broken_second_step()
        self.assertEqual(d.adopted(self.store, "page_progress")["p4"]["proofread_state"], "没能办完")
        self.assert_looked_again(self.formal())

    def trial_with_broken_second_step(self) -> None:
        self.quick_book()
        self.open_phase(d_phase.TRIAL, ["p3", "p4"])
        book = type(self.fake.book)
        real = book._proofread
        with mock.patch.object(book, "_proofread", lambda b, req, ctx: "看不清。" if (req.order_id, req.step_no) == ("pf_p4", 2) else real(b, req, ctx)):
            self.read()

    def test_the_look_only_came_right_after_a_complaint(self) -> None:
        """头一次观察交坏了、带着毛病说明再问才交齐：那次发的话和现在要发的不一样。"""
        self.quick_book()
        self.open_phase(d_phase.TRIAL, ["p3", "p4"])
        book, bad = type(self.fake.book), ["看完了。"]
        real = book._proofread
        with mock.patch.object(book, "_proofread", lambda b, req, ctx: bad.pop() if bad and req.order_id == "pf_p4" else real(b, req, ctx)):
            self.read()
        self.assertEqual(len(self.steps("pf_p4")), 3)
        self.assert_looked_again(self.formal())

    def test_what_was_seen_then_turned_out_wrong(self) -> None:
        """上次对校说错了一处，复看对着原图说底本没错：那次看图信不过，重看。"""
        self.quick_book()
        page = [b["text"] for b in self.fake.book.data["照录"]["p4"]["blocks"] if b["role"] == "正文"][-1]
        self.data(对校=[*self.fake.book.data["对校"], {"page_id": "p4", "quote": page[-20:], "position": "这段之内", "issue": "误看成别的字", "evidence": "原页"}],
                  读页复看=[{"issue含": "误看成别的字", "action": "维持"}, *self.fake.book.data["读页复看"]])
        self.open_phase(d_phase.TRIAL, ["p3", "p4"])
        self.read()
        self.assertEqual(len(self.disp.list_findings("pf_p4")), 1)
        self.assert_looked_again(self.formal())

    def test_a_page_past_the_blank_one_is_there_now(self) -> None:
        """第 1 页后面是空白页，再后一页试读时还没抄：页上一个字没变，也要连着后面那一页重看。"""
        self.trial(("p1", "p2"), "海港小书")
        self.assertNotIn("later_pages", self.steps("pf_p1")[0]["step_context"])
        sent = self.formal("p1", [f"p{n}" for n in range(1, 6)])
        self.assert_looked_again(sent)
        self.assertEqual(sent[0]["step_context"]["later_pages"], [{"page_id": "p3", "image": "page_img_p3"}])

    def test_nothing_changed_keeps_the_old_conclusion(self) -> None:
        self.trial(("p5",))
        self.assertEqual(self.formal("p5"), [])
        self.assertEqual(len(self.steps("pf_p5")), 2)


if __name__ == "__main__":
    unittest.main()
