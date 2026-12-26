"""读页容易出的几种缺口：放大、换型号、接续、表，一处一例。

都走产品自己的派工；除了考裁图的，页图用小图。
"""

from __future__ import annotations

from unittest import mock

from tests import d_seeded_book as b
from tests.h_books import StagedBook, unittest
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import book_app, front_desk, pricing, workbench
from xinyiju.d_deliver import open_questions
from xinyiju.fake_answers import AnswerBook
from xinyiju.registry import PROCESS_REGISTRY


class TestZoomAgain(StagedBook):
    def test_a_page_copied_again_may_ask_for_another_place(self) -> None:
        """试读那张单放大过、最后没办成；正式补办另起一张，看的是另一处：两张局部图各存各的，不撞。"""
        self.staged(pages=["p5"])
        real, asked = AnswerBook._transcribe, []

        def copy(book, request, context):
            if not request.order_id.endswith("p5"):
                return real(book, request, context)
            if request.step_no == 1:
                left = 0.1 if request.order_id == "tr_p5" else 0.5
                return {"blocks": [], "blank": False, "seam_doubts": [],
                        "zoom_request": {"x1": left, "y1": 0.1, "x2": left + 0.3, "y2": 0.4, "reason": "字小"}}
            asked.append((request.order_id, context["zoom_crop"]))
            return "抄不出来" if request.order_id == "tr_p5" else real(book, request, context)

        with mock.patch.object(AnswerBook, "_transcribe", copy):
            offer = self.to_start_offer()
            self.reopen()
            front_desk.accept_start(self.store, offer["token"])
            self.assertEqual(self.read()["pending_pages"], [])
        self.assertEqual(dict(asked), {"tr_p5": "zoom_p5", "tr2_p5": "zoom2_p5"})
        self.assertNotEqual(self.store.read_original_bytes("zoom_p5"), self.store.read_original_bytes("zoom2_p5"))
        self.assertEqual(cm._images({"zoom_crop": "zoom2_p5"}), {"p5"})  # 闸照样认得出这是哪一页的图


class TestScoutLooksAgain(StagedBook):
    """识书：看了头几页才知道有目录，翻到目录才知道要看哪一章。合计页数由程序管住，看完就交，不必用满。"""

    def look(self, second: list[str], third: list[str]) -> list[dict]:
        """第一次要 second，看过再要 third；交回每一步发出去的材料。"""
        sent, real = [], AnswerBook._scout

        def scout(book, request, context):
            sent.append({k: [p["page_id"] for p in v] if k in ("pages_shown", "more_pages", "last_pages") else v
                         for k, v in context.items() if k not in ("previous_steps", "all_pages")})
            if request.step_no == 1:
                return {"want_pages": second}
            made = real(book, request, context)
            return {**made, "want_pages": third} if request.step_no == 2 else made

        with mock.patch.object(AnswerBook, "_scout", scout):
            self.assertTrue(front_desk.scout(self.store, self.disp))
        return sent

    def test_looks_a_second_time_within_the_same_allowance(self) -> None:
        self.staged(sample="海港小书")
        with mock.patch.object(front_desk, "SCOUT_MORE_PAGES", 3):
            one, two, three = self.look(["p4", "p5"], ["p5", "p6", "p7", "p8"])
        self.assertEqual((one["pages_shown"], one["pages_left"]), (["p1", "p2"], 3))
        self.assertEqual((two["more_pages"], two["denied_pages"], two["still_left"]), (["p4", "p5"], [], 1))
        self.assertEqual((three["last_pages"], three["last_denied"]), (["p6"], ["p7", "p8"]))  # 看过的不重给，超出的说明没给
        got = front_desk.scouted(self.store)
        self.assertNotIn("want_pages", got)
        self.assertEqual(self.disp.get_work_order("sc_book")["status"], "completed")
        self.assertEqual(cm.committed_micros(self.store), 30_000)

    def test_scattered_grant_and_enough_after_one_look(self) -> None:
        """准的页不相连：头几页照准的取，要没准的页算坏件，带着毛病再问；一次看够就两步办完。"""
        self.staged(pages=["p3", "p5", "p8"], sample="海港小书")
        self.assertEqual([x.get("more_pages") for x in self.look(["p8"], [])], [None, ["p8"]])
        self.staged("other", pages=["p3", "p5", "p8"], sample="海港小书")
        self.assertEqual(len(self.look(["p1"], [])), 2)  # 两次都要没准的页：这一件记没办成，不看
        self.assertIsNone(front_desk.scouted(self.store))
        self.assertEqual({p for r in self.fake.get_received_requests() for p in cm._images(r["request_payload"])},
                         {"p3", "p5"})


class TestStrongerModel(StagedBook):
    """复看拿不准才换读者选的更强型号再看一次；没选就不换。选不选写进单子和委托，改了要重新确认。"""

    def seconds(self) -> dict[str, str]:
        return {r["order_id"]: r["model_name"] for r in self.fake.get_received_requests() if r["order_id"].startswith("rv") and "b_" in r["order_id"]}

    def test_chosen_on_the_start_sheet(self) -> None:
        self.staged(pages=["p3", "p4"])
        plain = self.to_start_offer()  # 试读第 3 页有四处缺口，复看都答拿不准；前期没选，没有换过
        self.assertEqual((plain["second_model"], self.seconds()), ("", {}))
        with self.assertRaisesRegex(ValueError, "一样"):
            front_desk.start_offer(self.store, second="fake-m1")
        asked = {"pages": ["p3", "p4"], "second": "fake-m2"}
        offer = front_desk.start_offer(self.store, **asked)
        self.assertNotEqual(offer["token"], front_desk.start_offer(self.store, pages=["p3", "p4"])["token"])
        self.assertGreater(offer["estimate"]["件数"]["更强型号再看"], 0)
        with self.assertRaises(cm.StaleConfirmation):
            front_desk.accept_start(self.store, offer["token"], pages=["p3", "p4"])
        self.assertIsNone(self.store.get_reading_review_second_model())
        front_desk.accept_start(self.store, offer["token"], **asked)
        self.reopen()
        snap = self.read()
        self.assertEqual(set(self.seconds().values()), {"fake-m2"})
        self.assertIn("p4", {o.split("_")[1] for o in self.seconds()})
        self.assertEqual({r["order_id"]: r["model_name"] for r in self.fake.get_received_requests()}["tr_p4"], "fake-m1")
        self.assertEqual(len(snap["gaps"]), 5)  # 再看还是认不出的，缺口原位留着
        # 提上限这类再记一版委托，不把选好的丢掉
        with d.writing(self.store) as w:
            cm.grant(w, {**cm.current(self.store), "cap_micros": offer["cap_micros"] + 1})
        self.assertEqual(self.store.get_reading_review_second_model(), "fake-m2")

    def test_chosen_when_the_book_is_opened_and_dropped_later(self) -> None:
        self.quick_book("early")
        with d.writing(self.store) as w:
            cm.grant(w, front_desk.early_commission(["p3", "p4"], 1, "fake-m1", None, second="fake-m2"))
        offer = self.to_start_offer()
        self.assertEqual(self.seconds(), {"rv1b_p3": "fake-m2"})
        self.assertEqual(offer["second_model"], "fake-m2")  # 不另说就接着用
        front_desk.accept_start(self.store, front_desk.start_offer(self.store, second="")["token"], second="")
        self.assertIsNone(self.store.get_reading_review_second_model())
        self.read()
        self.assertEqual(self.seconds(), {"rv1b_p3": "fake-m2"})

    def test_the_command_and_the_sheet_say_the_same(self) -> None:
        """命令、工作台选的是同一样东西；看过的单子能照抄着确认。"""
        read = lambda *more: book_app._asked(book_app._parse(["开工单", "x", *more]), pricing.FAKE)["second"]  # noqa: E731
        self.assertEqual((read(), read("--更强型号", "fake-m2"), read("--更强型号", "不用")), (None, "fake-m2", ""))
        self.assertEqual(workbench._start_asked({"second": "fake-m2"}, pricing.FAKE)["second"], "fake-m2")
        self.staged(pages=["p3", "p4"])
        self.to_start_offer()
        args = book_app._parse(["开工单", "x", "--更强型号", "fake-m2"])
        offer = front_desk.start_offer(self.store, **book_app._asked(args, pricing.FAKE))
        self.assertIn("复看仍拿不准时：换 fake-m2 再看一次", "\n".join(book_app._start_words(offer)))
        self.assertIn("--更强型号 fake-m2", book_app._confirm_words(args, offer)[-1])

    def test_a_changed_model_says_who_copied_what(self) -> None:
        self.staged(pages=["p3", "p4"])
        self.to_start_offer()
        asked = {"pages": ["p3", "p4"], "model": "fake-m2"}
        offer = front_desk.start_offer(self.store, **asked)
        self.assertEqual([(p["no"], p["read_by"]) for p in offer["trial"]], [(3, "fake-m1")])
        self.assertIn("第 3 页是 fake-m1 试读时抄的，照旧留用，不重抄", offer["model_advice"])
        self.assertIn("拿不准", offer["model_advice"])  # 试读里实际遇到的，照实说
        front_desk.accept_start(self.store, offer["token"], **asked)
        self.read()
        self.assertEqual(front_desk.read_by(self.store), {"p3": "fake-m1", "p4": "fake-m2"})


class TestSharedNotes(StagedBook):
    def test_what_the_scout_learned_reaches_those_who_read_page_by_page(self) -> None:
        """识书写的“分开读时要共同知道的事”，照录和复看拿得到，注明只供参考；对校要独立看，不给。"""
        self.staged(pages=["p3"])
        self.to_start_offer()
        note = front_desk.scouted(self.store)["notes"][0]["text"]
        contexts = {o: self.disp.get_work_order(o)["step_materials"]["step1"] for o in ("tr_p3", "rv1a_p3", "pf_p3")}
        self.assertIn(note, contexts["tr_p3"]["book_notes"])
        self.assertEqual(contexts["rv1a_p3"]["book_notes"], contexts["tr_p3"]["book_notes"])
        self.assertNotIn("book_notes", contexts["pf_p3"])

    def test_the_model_is_never_told_when_the_program_stops(self) -> None:
        """连着几件没办成就停、挂账、费用上限：一样都不写进读页这几道的说明，免得它为了不停而猜。"""
        for name in ("scout", "seam_observe", "transcribe", "proofread", "reading_review", "overview", "naming"):
            for step in range(1, PROCESS_REGISTRY.get(name).max_steps + 1):
                words = PROCESS_REGISTRY.build_format_instructions(name, step_no=step)
                self.assertNotRegex(words, "没办成|失手|停派|停止|挂账|费用|额度|连着|重试|作废", f"{name} 第 {step} 步")


def tables(join: str, **more):
    """一张两页的表：断在两行之间。"""
    pages = {"p1": [b.blk("b1", "Ship\tLost\nSwallow\t1831", "表", tail="S001_前")],
             "p2": [b.blk("b1", "Petrel\t1840\nTern\t1852", "表", head="S001_后"), b.blk("b2", "So ends the list.")],
             "p3": [b.blk("b1", "Three.")], "p4": [b.blk("b1", "Four.")], "p5": [b.blk("b1", "Five.")]}
    return pages, (b.seam("S001", "p1", join, prev_role="表"),)


class TestTableOverPages(b.SeededCase):
    """跨页的表：原来只有三种接法，断在两行之间的怎样接都会把两行粘成一行。"""

    def test_rows_stay_rows(self) -> None:
        self.book(*tables("换一行接"))
        self.run_book()
        (table,) = [s for s in self.snap()["segments"] if s["role"] == "表"]
        self.assertEqual(table["text"].split("\n"), ["Ship\tLost", "Swallow\t1831", "Petrel\t1840", "Tern\t1852"])
        self.assertEqual(table["pages"], ["p1", "p2"])
        self.assertEqual(self.records(), [])

    def test_glued_rows_are_put_back_by_the_review_or_taken_apart(self) -> None:
        """接续看错了接法：复看能改成换行接；拿不准该不该接的拆开，两半各在各页，缝上写明没接。"""
        for name, answer, texts in (
                ("改接", {"new_join_mode": "换一行接"}, ["Ship\tLost\nSwallow\t1831\nPetrel\t1840\nTern\t1852"]),
                ("拆开", {"new_join_mode": "不接"}, ["Ship\tLost\nSwallow\t1831", "Petrel\t1840\nTern\t1852"])):
            with self.subTest(name):
                self.tmp = self.tmp / name
                self.tmp.mkdir()
                self.book(*tables("照原样直接接"))
                self.run_book({"pf_p1": b.found(b.doubt("U0001", "1831Petrel", issue="两行粘在一起")),
                               "rv2a_p1": b.one("改接续", target_seam_id="S001", **answer)})
                snap = self.snap()
                self.assertEqual([s["text"] for s in snap["segments"] if s["role"] == "表"], texts)
                self.assertEqual(snap["seams"]["S001"]["applied"], name == "改接")

    def test_only_tables_break_the_line(self) -> None:
        """别的身份不许换行接：接续这样说的不接、起疑，复看这样说的不落。"""
        pages = {p: [b.blk("b1", f"{p} text.")] for p in ("p3", "p4", "p5")}
        pages["p1"] = [b.blk("b1", "It went", tail="S001_前")]
        pages["p2"] = [b.blk("b1", "on.", head="S001_后")]
        self.book(pages, (b.seam("S001", "p1", "换一行接"),))
        self.run_book({"rv1a_p1": b.one("改接续", new_join_mode="换一行接", target_unit_id="U0001", merge_next_unit_id="U0002")})
        snap = self.snap()
        self.assertEqual(self.texts()[:2], ["It went", "on."])
        self.assertIn("只有表", snap["seams"]["S001"]["unapplied_reason"])
        self.assertIn("只有表", snap["failed_conclusions"][0]["reason"])


class TestLooseNotes(b.SeededCase):
    def test_a_number_without_its_note_and_a_note_without_its_number(self) -> None:
        """两头配不上的都起疑交复看，程序不自己配；复看补进漏抄的注，注号随即配上，没动到的照旧列着。"""
        pages = {p: [b.blk("b1", f"{p} text.")] for p in ("p2", "p4", "p5")}
        pages["p1"] = [b.blk("b1", "He kept the light.[[注:1]]")]
        pages["p3"] = [b.blk("b1", "Nobody came."), b.blk("n1", "See the log.", "原注", note_no="4")]
        self.book(pages)
        self.run_book({"rv1a_p1": b.one("插入", **b.insert("U0001", "First lit in 1790.", role="原注", insert_note_no="1"))})
        doubts = d.adopted(self.store, "program_doubt").values()
        self.assertEqual({(x["source_kind"], x["page_id"]) for x in doubts}, {("note_ref", "p1"), ("note_orphan", "p3")})
        snap = self.snap()
        note = next(s for s in snap["segments"] if s["note_no"] == "1")
        self.assertEqual(snap["segments"][0]["text"], f"He kept the light.[[注:{note['segment_id']}]]")
        self.assertEqual((snap["unpaired_notes"], next(s for s in snap["segments"] if s["note_no"] == "4")["text"]), ([], "See the log."))

    def test_what_is_still_open_is_told_in_one_list(self) -> None:
        """原文里没有着落的几样归成一张单子，报价和成品照它写；认不出的字另有一栏，不重列；定过的不列。"""
        pages = {p: [b.blk("b1", f"{p} text.")] for p in ("p3", "p4", "p5")}
        pages["p1"] = [b.blk("b1", "He kept the light.[[注:1]] It was 【此处识别不清晰】 then.")]
        pages["p2"] = [b.blk("b1", "Ship\tLost", "表"), b.blk("b2", "A fine day.")]
        self.book(pages)
        self.run_book({
            "rv1a_p1": b.each({"action": "仍拿不准"}, {"action": "维持"}),
            "pf_p2": b.found(b.doubt("U0002", "Lost", issue="表好像还有一半"), b.doubt("U0003", "fine", issue="原书是 foul")),
            "pf_p3": b.found(b.doubt("U0004", "text", issue="多了一个词")),
            "rv2a_p2": b.each({"action": "仍拿不准"}, {"action": "改字", "target_unit_id": "U0003", "quote": "fine", "replacement": "foul"}),
            "rv2a_p3": b.one("改字", target_unit_id="U0004", quote="words", replacement="")})
        self.assertEqual(open_questions(self.snap()), [
            {"pages": ["p1"], "segment_id": "U0001", "what": "注号 1 没有配上原注", "why": "原书这一页没有找到它的注"},
            {"pages": ["p2"], "segment_id": "U0002", "what": "表好像还有一半", "why": "对着原图复看以后仍拿不准"},
            {"pages": ["p3"], "segment_id": "U0004", "what": "多了一个词", "why": "复看有了结论，却没能改上：引文在那一段里不是正好出现一次"}])


class TestAcrossAPlate(b.SeededCase):
    """正文隔着整页插图、空白页接下去：由模型继续往后翻，不另立制度。

    原来对校、复看只见本页和后一页，两半从没一起给过谁看，谁也合不上。
    """

    PLATE = [b.blk("f1", "The bar at low water.", "图", box=[0.1, 0.1, 0.9, 0.8])]

    def lay(self) -> None:
        self.book({"p1": [b.blk("b1", "Rowe took the small boat and went"), b.blk("n1", "See the log for", "原注", note_no="1")],
                   "p2": self.PLATE, "p3": [], "p4": [b.blk("b1", "out over the bar alone."), b.blk("b2", "He came back at noon.")],
                   "p5": self.PLATE})

    def test_two_halves_on_either_side_are_joined_by_the_review(self) -> None:
        self.lay()
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "boat and went", issue="这句没完，隔着插图和空白页接到后面 out over the bar")),
                       "rv2a_p1": b.one("改接续", new_join_mode="加一个空格接", target_unit_id="U0001", merge_next_unit_id="U0004")})
        step = self.disp.get_work_order("pf_p1")["step_materials"]
        later = [{"page_id": p, "image": f"page_img_{p}"} for p in ("p3", "p4")]
        self.assertEqual(step["step1"]["later_pages"], later)
        self.assertIn("U0004", [s["segment_id"] for s in step["step2"]["draft_segments"]])
        self.assertEqual(self.disp.get_work_order("rv2a_p1")["step_materials"]["step1"]["later_pages"], later)
        for page in ("p2", "p3", "p4", "p5"):  # 本页没有正文的，后一页有正文的，插图以后书就完了的：都不用往后翻
            self.assertNotIn("later_pages", self.disp.get_work_order(f"pf_{page}")["step_materials"]["step1"])
        segments = self.snap()["segments"]
        self.assertEqual([s["text"] for s in segments], [
            "Rowe took the small boat and went out over the bar alone.", "See the log for", "The bar at low water.",
            "He came back at noon.", "The bar at low water."])
        self.assertEqual((segments[0]["pages"], segments[0]["derived_from"]), (["p1", "p4"], ["U0001", "U0004"]))
        self.assertEqual(self.records("没落上"), [])

    def test_never_past_the_pages_this_round_may_look_at(self) -> None:
        """重读那一趟只准看重读的页和牵连的页：中间那张插图不归这一趟，就不往后翻，免得闸拦下、全书停住。"""
        self.lay()
        self.run_book()
        desk = d.Desk(self.store)
        self.assertEqual(desk.later("p1"), ["p3", "p4"])
        desk.duty = {"p1"}
        self.assertEqual(desk.later("p1"), [])
        desk.duty = {"p1", "p2", "p3"}
        self.assertEqual(desk.later("p1"), ["p3", "p4"])
        desk.progress["p4"]["page_content_kind"] = "挂账"  # 后面那页没抄出来：没有底本可接
        self.assertEqual(desk.later("p1"), [])


if __name__ == "__main__":
    unittest.main()
