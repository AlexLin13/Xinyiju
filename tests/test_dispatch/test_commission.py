"""委托和闸：没准的不发，旧单子不认，确认只生效一次。

都从无界面的业务入口核，书外实收作账；页图用小图，不考出图。
"""

from __future__ import annotations

import io

from tests.h_books import PAGES, StagedBook, orders, unittest
from xinyiju import book_app
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import d_phase, front_desk
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner


class TestTheGate(StagedBook):
    def refused(self, order_id: str, process: str, unit: str, materials: dict, says: str) -> None:
        """直接开一张越界的单（绕过各处自己的检查），闸在占额以前拦下，书停下等读者。"""
        before = orders(self.fake), cm.committed_micros(self.store)
        self.disp.resume_book()
        self.disp.create_work_order(order_id=order_id, round_no=1, process_name=process, units=[WorkUnit(unit)],
                                    max_cost_micros=100_000, step_materials=materials)
        BookRunner(self.disp).run_until_idle()
        self.assertEqual((orders(self.fake), cm.committed_micros(self.store)), before)
        meta = self.store.get_book_meta()
        self.assertEqual(meta["run_state"], "paused")
        self.assertIn(says, meta["stop_reason"])
        self.assertEqual(self.disp.list_attempts(order_id), [])
        self.disp.void_work_order(order_id)

    def test_pages_outside_the_grant_are_never_sent(self) -> None:
        """只准前三页、试读第 3 页：第 4 页只许当邻页看，不许抄；第 5 页看都不许。"""
        self.staged(pages=PAGES[:3])
        self.to_start_offer()
        self.assertEqual(d_phase.current(self.store).pages, ("p3",))
        self.assertEqual([o for o in orders(self.fake) if o.startswith("tr_")], ["tr_p3"])
        copy = lambda p: {"step1": {"full_page": f"page_img_{p}", "expected_stamps": []}}  # noqa: E731
        self.refused("x1", "transcribe", "p4", copy("p4"), "第 4 页不在准许抄的页里")
        self.refused("x2", "transcribe", "p1", copy("p1"), "第 1 页不在准许抄的页里")  # 范围里有，这一趟没轮到
        self.refused("x3", "seam_observe", "p4_p5", {"step1": {
            "prev_page_image": "page_img_p4", "next_page_image": "page_img_p5"}}, "页界 p4_p5")
        # 单位写着准许的页，图却夹了别的页：照图认
        self.refused("x4", "transcribe", "p3", copy("p5"), "第 5 页没有准许看")

    def test_nothing_is_read_before_the_trial_pages_are_picked(self) -> None:
        """识书还没办完、试读页还没挑：准许范围里的页也不许先抄起来。"""
        self.staged()
        self.refused("x1", "transcribe", "p3", {"step1": {"full_page": "page_img_p3", "expected_stamps": []}}, "还没有挑好这一趟办哪几页")

    def test_later_steps_wait_for_their_own_grant(self) -> None:
        self.staged()
        self.to_start_offer()
        self.disp.create_work_order(order_id="x", round_no=11, process_name="translate", max_cost_micros=100_000,
                                    units=[WorkUnit("U0001", {"source_text": "x"})], step_materials={"step1": {}})
        before = orders(self.fake)
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(orders(self.fake), before)
        self.assertIn("还没有准许办这一步", self.store.get_book_meta()["stop_reason"])
        self.disp.resume_book()  # 光敲继续不能把没准的变成准的
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(orders(self.fake), before)

    def test_the_cap_stops_before_the_next_one(self) -> None:
        """上限 125：识书两件花了 20，第三件占 100 过得了；收下以后花到 30，再占 100 就超，第四件不发。"""
        self.staged(cap=125_000)
        front_desk.scout(self.store, self.disp)
        front_desk.open_trial(self.store)
        from xinyiju.d_flow import ReadDriver

        driver = ReadDriver(self.store, self.disp)
        driver.dispatch(driver.plan())
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(orders(self.fake), ["sc_book", "sc_book", "seam_p2_p3"])
        self.assertEqual(cm.committed_micros(self.store), 30_000)
        self.assertEqual(self.store.get_book_meta()["stop_reason"], "budget_exhausted")
        # 读者加授权：只提上限，准的页和步不变；不比现在多的不收
        app = book_app._App(book_app.Seams(), io.StringIO())
        before = cm.current(self.store)
        for less in (125_000, 1_000):
            with self.assertRaises(book_app.Halt):
                app.may_raise(self.store, less)
        app.may_raise(self.store, 900_000)
        self.assertEqual(cm.current(self.store), before)
        self.disp.resume_book(increase_budget_to_micros=900_000)
        self.assertEqual((cm.current(self.store), self.store.get_book_meta()["budget_limit_micros"]), ({**before, "cap_micros": 900_000}, 900_000))
        self.read()
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_START)

    def test_a_book_without_a_commission_is_untouched(self) -> None:
        self.quick_book()
        self.assertIsNone(cm.refusal(self.store, "translate", ["U1"], {"full_page": "page_img_p5"}))


class TestConfirming(StagedBook):
    def test_a_stale_sheet_changes_nothing(self) -> None:
        self.staged()
        offer = self.to_start_offer()
        before = self.tables()
        for asked in ({"pages": PAGES[1:]}, {"cap_micros": offer["cap_micros"] - 1}, {"model": "fake-m2"}):
            with self.subTest(asked=asked):  # 码是照全书、默认上限、原型号的那一张开的
                with self.assertRaises(cm.StaleConfirmation):
                    front_desk.accept_start(self.store, offer["token"], **asked)
        with self.assertRaises(cm.StaleConfirmation):
            front_desk.accept_start(self.store, "0" * 12)
        self.assertEqual(self.tables(), before)

    def test_two_clicks_take_effect_once(self) -> None:
        self.staged()
        offer = self.to_start_offer()
        self.assertTrue(front_desk.accept_start(self.store, offer["token"]))
        before = self.tables()
        self.assertFalse(front_desk.accept_start(self.store, offer["token"]))
        self.assertEqual(self.tables(), before)
        self.assertEqual([p.kind for p in d_phase.phases(self.store)], [d_phase.TRIAL, d_phase.FORMAL])
        self.assertEqual(self.store.get_book_meta()["budget_limit_micros"], offer["cap_micros"])

    def test_range_model_and_cap_are_what_was_confirmed(self) -> None:
        self.staged()
        self.to_start_offer()
        asked = {"pages": ["p3", "p4"], "cap_micros": 2_000_000, "model": "fake-m2"}
        offer = front_desk.start_offer(self.store, **asked)
        front_desk.accept_start(self.store, offer["token"], **asked)
        full = self.read()
        sent = {r["order_id"]: r["model_name"] for r in self.fake.get_received_requests()}
        self.assertEqual({k for k in sent if k.startswith("tr_")}, {"tr_p3", "tr_p4"})
        self.assertEqual((sent["tr_p3"], sent["tr_p4"]), ("fake-m1", "fake-m2"))  # 旧件照留原型号，不重抄
        self.assertEqual({p: s["page_content_kind"] for p, s in full["page_progress"].items()}, {
            "p1": "没委托", "p2": "没委托", "p3": "有内容", "p4": "有内容", "p5": "没委托"})
        self.assertEqual((full["pending_pages"], full["unchecked_boundaries"]), ([], []))
        with self.assertRaisesRegex(ValueError, "第 3 页试读时已经抄好"):
            self.staged("again")
            self.to_start_offer()
            front_desk.start_offer(self.store, pages=["p1", "p2"])


class TestPickingPages(unittest.TestCase):
    """读者定量；模型提的占一半，程序匀着取其余；空白不占名额，挑不满说为什么。"""

    def pick(self, count, quota, suggested=(), blank=()):
        got = front_desk.pick_trial([f"p{i}" for i in range(1, count + 1)], quota, list(suggested), list(blank))
        return got["pages"], got["notes"], got

    def test_choices(self) -> None:
        self.assertEqual(self.pick(5, 1, ["p3"])[0], ["p3"])
        pages, notes, got = self.pick(100, 4, ["p90", "p7", "p8"])
        self.assertEqual(len(pages), 4)
        self.assertLessEqual({"p90", "p7"}, set(pages))
        self.assertEqual(sorted(map(tuple, got["why"].values())), [("模型建议",)] * 2 + [("程序匀着取",)] * 2)
        own = sorted(int(p[1:]) for p, why in got["why"].items() if why == ["程序匀着取"])
        self.assertTrue(own[0] <= 50 < own[1], own)  # 前后半本各一页
        self.assertEqual(notes, [])
        # 程序取的正好撞上模型提的，只算一页，两个来处都写
        both = self.pick(3, 3, ["p1", "p2", "p3"])[2]["why"]
        self.assertEqual((len(both), both["p3"]), (3, ["程序匀着取", "模型建议"]))

    def test_trial_groups_include_neighbours_without_crossing_unapproved_pages(self) -> None:
        pages, _, _ = self.pick(100, 4, ["p90", "p7", "p8"])
        self.assertEqual([int(p[1:]) - int(q[1:]) for p, q in zip(pages[1::2], pages[::2])], [1, 1])
        pages, _, _ = self.pick(100, 4)
        self.assertEqual([int(p[1:]) - int(q[1:]) for p, q in zip(pages[1::2], pages[::2])], [1, 1])
        self.assertTrue(int(pages[1][1:]) <= 50 < int(pages[2][1:]))
        pick = front_desk.pick_trial(["p1", "p3", "p4", "p8"], 2, ["p3"], [])
        self.assertEqual(pick["pages"], ["p3", "p4"])

    def test_blank_outside_and_too_few_are_explained(self) -> None:
        pages, notes, _ = self.pick(4, 9, ["p2", "p77"], ["p2"])
        self.assertEqual(pages, ["p1", "p3", "p4"])
        self.assertEqual(len(notes), 3)
        for words in ("第 2 页看过是空白的", "第 77 页不在准许的范围", "就试这 3 页"):
            self.assertTrue(any(words in n for n in notes), (words, notes))


class TestBlankTrialPages(StagedBook):
    def test_a_page_that_turns_out_blank_is_replaced(self) -> None:
        """识书没看过的页抄出来是空白：不占名额，照备挑的次序补一页，补的写明。"""
        self.staged()
        front_desk.scout(self.store, self.disp)
        front_desk.open_trial(self.store)
        real, self.fake.book.data["照录"]["p3"] = self.fake.book.data["照录"]["p3"], {
            "blocks": [], "blank": True, "zoom_request": None, "seam_doubts": []}
        self.addCleanup(self.fake.book.data["照录"].__setitem__, "p3", real)
        seams, self.fake.book.data["观察"]["p3_p4"] = self.fake.book.data["观察"]["p3_p4"], {"seams": []}
        self.addCleanup(self.fake.book.data["观察"].__setitem__, "p3_p4", seams)
        snap = self.read()
        kept = d.adopted(self.store, "read_phase")["1"]
        self.assertEqual((kept["pages"], kept["why"]["p5"]), (["p3", "p5"], ["补空白页"]))
        self.assertEqual({p: s["page_content_kind"] for p, s in snap["page_progress"].items()}, {"p3": "空白", "p5": "有内容"})


if __name__ == "__main__":
    unittest.main()
