"""从疑问归并到交底本的回归：专挑容易出错的地方造的反例，每条守住一条规矩。"""

from __future__ import annotations

import unittest

from tests import d_seeded_book as b
from tests.d_seeded_book import blk, seam
from xinyiju import d_draft
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG
from xinyiju.d_deliver import check_draft

START = b.doubt("__START__", "", "这段之后", "开头漏了")


def after(segment_id="U0001"):
    return b.doubt(segment_id, "", "这段之后", "后面漏了")


def edit(quote, replacement, target="U0001"):
    return {"action": "改字", "target_unit_id": target, "quote": quote, "replacement": replacement}


def put(anchor, text, **fields):
    return {"action": "插入", **b.insert(anchor, text, **fields)}


def rejoin(mode, **target):
    return {"action": "改接续", "new_join_mode": mode, **target}


def merge(first, second, mode="加一个空格接"):
    return rejoin(mode, target_unit_id=first, merge_next_unit_id=second)


SPLIT = rejoin("不接", target_seam_id="S001")


class AuditCase(b.SeededCase):
    def three_pages(self, left="left", middle="right", right="third"):
        self.book({"p1": [blk("a", left, tail="S001_前")],
                   "p2": [blk("a", middle, head="S001_后", tail="S002_前")],
                   "p3": [blk("a", right, head="S002_后")]}, [seam("S001", "p1"), seam("S002", "p2")])

    def review_materials(self, order_id):
        request, = [r for r in self.fake.get_received_requests() if r["order_id"] == order_id]
        context = request["step_context"]
        return context["page_images"], [z["page_id"] for z in context["zoom_images"]]

    def two_halves(self, left="one", right="two", mode="加一个空格接", role="正文", extra=(), **fields):
        """p1、p2 各一块，中间一道骑缝接成 U0001。"""
        self.book({"p1": [blk("a", left, role, tail="S001_前", **fields), *extra],
                   "p2": [blk("a", right, role, head="S001_后")]}, [seam("S001", "p1", mode, prev_role=role)])

    def review_p1(self, *entries, doubts=None, **more):
        """p1 对校提几条疑问，复看一条条交结论。"""
        doubts = doubts or [b.doubt("U0001", self.segment_text("U0001")) for _ in entries]
        self.run_book({"pf_p1": b.found(*doubts), "rv2a_p1": b.each(*entries), **more})

    def segment_text(self, segment_id):
        """缝书以后、对校以前的文字；先走一步让底本装好。"""
        from xinyiju.d_sew import sew
        sew(self.store)
        return self.segment(segment_id)["text"]

    def state(self, page):
        return self.snap()["page_progress"][page]["proofread_state"]


class TestInsertPlaces(AuditCase):
    """插入照全书里的位置和固定页号认，也照它们排。"""

    def test_two_paragraphs_missing_at_the_start_keep_their_order(self) -> None:
        self.book({"p1": [blk("a", "one")], "p2": [blk("a", "four"), blk("b", "five")]})
        self.run_book({"pf_p2": b.found(START, START),
                       "rv2a_p2": b.each(put("__START__", "two"), put("__START__", "three"))})
        self.assertEqual(self.texts(), ["one", "two", "three", "four", "five"])

    def test_two_paragraphs_on_a_page_taken_for_blank(self) -> None:
        self.book({"p1": [blk("a", "one")], "p5": [blk("a", "four"), blk("b", "five")]})
        self.run_book({"pf_p3": b.found(START, START),
                       "rv2a_p3": b.each(put("__START__", "two"), put("__START__", "three"))})
        self.assertEqual(self.texts(), ["one", "two", "three", "four", "five"])
        self.assertEqual(self.snap()["page_progress"]["p3"]["page_content_kind"], "有内容")

    def test_same_gap_is_ordered_by_printed_page(self) -> None:
        self.book({"p1": [blk("a", "one")], "p2": [blk("a", "four")]})
        self.run_book({"pf_p1": b.found(after(), after()),
                       "rv2a_p1": b.each(put("U0001", "three", page="后一页"), put("U0001", "two"))})
        self.assertEqual(self.texts(), ["one", "two", "three", "four"])

    def test_same_insert_named_by_different_anchors_lands_once(self) -> None:
        self.book({"p1": [blk("a", "one")], "p2": [blk("a", "three")]})
        self.run_book({"pf_p1": b.found(after()), "pf_p2": b.found(b.doubt("U0002", "three")),
                       "rv2a_p1": b.each(put("U0001", "two", page="后一页")),
                       "rv2a_p2": b.each(put("__START__", "two"))})
        self.assertEqual(self.texts(), ["one", "two", "three"])

    def test_skipped_role_is_refused_without_stopping_the_book(self) -> None:
        self.book({"p1": [blk("a", "one")]})
        self.review_p1(put("U0001", "page 7", role="略过"))
        self.assertEqual(self.texts(), ["one"])
        self.assertEqual(len(self.records("没落上")), 1)


class TestEditPlaces(AuditCase):
    """改字照整条引文定位、判撞车，照实际动到的字记来处。"""

    def pieces(self):
        return [p.text for p in d_draft.Draft(self.store).body("U0001").pieces]

    def test_adding_right_before_a_gap(self) -> None:
        self.book({"p1": [blk("a", "word【此处识别不清晰】 end")]})
        self.review_p1(edit("word[[缺:G0001]]", "word,[[缺:G0001]]"))
        self.assertEqual(self.texts(), ["word,[[缺:G0001]] end"])

    def test_adding_at_a_seam_follows_the_quoted_side(self) -> None:
        self.two_halves("expec", "tations", "照原样直接接")
        self.review_p1(edit("expec", "expecX"))
        self.assertEqual(self.pieces(), ["expecX", "tations"])

    def test_adding_at_a_seam_with_a_quote_across_it_closes_the_seam(self) -> None:
        self.two_halves("expec", "tations", "照原样直接接")
        self.review_p1(edit("ct", "cXt"))
        self.assertEqual(self.pieces(), ["expecXtations"])

    def test_new_note_number_in_a_cross_page_quote_is_not_guessed(self) -> None:
        notes = [blk("n", "n1", "原注", note_no="1"), blk("z", "z[[注:1]]")]
        self.two_halves(extra=notes)
        self.review_p1(edit("one two", "one two[[注:1]]"))
        self.assertEqual(self.texts()[0], "one two[[注:1]]")
        self.assertEqual(self.snap()["unpaired_notes"], [{"segment_id": "U0001", "printed_note_no": "1"}])
        self.assertEqual(self.review_materials("rv3a_p1"), (["page_img_p1", "page_img_p2"], ["p1", "p1", "p2", "p2"]))

    def test_new_unpaired_markers_follow_their_own_pages_even_when_numbers_repeat(self) -> None:
        self.three_pages(left="left[[注:34]]")
        self.run_book({
            "pf_p2": b.found(b.doubt("U0001", "right")),
            "pf_p3": b.found(b.doubt("U0001", "third")),
            "rv2a_p2": b.each(edit("right", "right[[注:34]]")),
            "rv2a_p3": b.each(edit("third", "third[[注:34]]")),
            "rv3a_p2": b.one("仍拿不准"),
            "rv3a_p3": b.one("仍拿不准"),
        })
        self.assertEqual(len(self.snap()["unpaired_notes"]), 3)
        for pid, images in (("p2", ["page_img_p2", "page_img_p3"]), ("p3", ["page_img_p3", "page_img_p4"])):
            self.assertEqual(self.review_materials(f"rv3a_{pid}"), (images, [pid, pid]))
            self.assertEqual(self.state(pid), "复看后仍拿不准")
        self.assertEqual(self.state("p1"), "没发现疑问")

    def test_conclusions_with_overlapping_quotes_both_wait(self) -> None:
        self.book({"p1": [blk("a", "quick brovn fox jumps")]})
        self.review_p1(edit("brovn fox", "brown fox"), edit("fox jumps", "fox leaps"))
        self.assertEqual(self.texts(), ["quick brovn fox jumps"])
        self.assertEqual(len(self.records("没落上")), 2)

    def test_conclusion_about_an_older_version_is_not_applied(self) -> None:
        self.book({"p1": [blk("a", "tle cat")]})

        def changed_meanwhile(units):
            self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0001",
                                             content={**self.segment("U0001"), "note_no": "x"})
            return b.each(edit("tle", "the"))(units)

        self.run_book({"pf_p1": b.found(b.doubt("U0001", "tle")), "rv2a_p1": changed_meanwhile})
        self.assertEqual(self.texts(), ["tle cat"])
        self.assertIn("换过版", self.records("没落上")[0]["reason"])


class TestStructure(AuditCase):
    """拆、并、改接法以后，骑缝单、注号和下一轮复看都跟得上。"""

    def test_distinct_figure_boxes_survive_a_review_merge(self) -> None:
        boxes = [[0.1, 0.1, 0.3, 0.3], [0.5, 0.5, 0.8, 0.8]]
        self.book({"p1": [blk("a", "", "图", box=boxes[0]), blk("b", "", "图", box=boxes[1])]})
        self.review_p1(merge("U0001", "U0002", "照原样直接接"), doubts=[after()])
        figures = self.snap()["segments"]
        self.assertEqual([(f["segment_id"], f["figure_page_id"], f["figure_box"], f["text"]) for f in figures],
                         [("U0001", "p1", boxes[0], ""), ("U0002", "p1", boxes[1], "")])
        self.assertIn("图框", self.records("没落上")[0]["reason"])

    def test_figure_seam_preserves_both_pages_and_boxes(self) -> None:
        box = [0.1, 0.1, 0.8, 0.8]
        self.book({"p1": [blk("a", "", "图", tail="S001_前", box=box)],
                   "p2": [blk("a", "", "图", head="S001_后", box=box)]},
                  [seam("S001", "p1", "照原样直接接", prev_role="图")])
        self.run_book({"rv1a_p1": b.each(merge("U0001", "U0002", "照原样直接接"))})
        figures = self.snap()["segments"]
        self.assertEqual([(f["figure_page_id"], f["figure_box"]) for f in figures], [("p1", box), ("p2", box)])
        self.assertIn("图框", d_draft.adopted(self.store, "seam")["S001"]["unapplied_reason"])
        self.assertIn("图框", self.records("没落上")[0]["reason"])

    def test_merge_refuses_different_roles_and_reversed_order(self) -> None:
        self.book({"p1": [blk("a", "one[[注:1]]"), blk("n", "note", "原注", note_no="1"), blk("b", "two")]})
        self.run_book({"pf_p1": b.found(after(), b.doubt("U0003", "two")),
                       "rv2a_p1": b.each(merge("U0001", "U0002"))})
        self.assertEqual(self.texts(), ["one[[注:U0002]]", "note", "two"])
        self.assertEqual(len(self.records("没落上")), 1)

    def test_merge_backwards_is_refused(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two")]})
        self.review_p1(merge("U0002", "U0001"))
        self.assertEqual(self.texts(), ["one", "two"])

    def test_seam_record_follows_split_and_rejoin(self) -> None:
        for entry, expected in ((SPLIT, (False, "加一个空格接")),
                                (rejoin("照原样直接接", target_seam_id="S001"), (True, "照原样直接接"))):
            with self.subTest(entry["new_join_mode"]):
                self.setUp()
                self.two_halves()
                self.review_p1(entry)
                record = self.snap()["seams"]["S001"]
                self.assertEqual((record["applied"], record["join_mode"]), expected)

    def test_merging_the_halves_of_an_unjoined_seam_uses_that_seam(self) -> None:
        self.two_halves("expec", "tations", "去掉连字符直接接")  # 没有连字符，缝书时接不上
        self.run_book({"rv1a_p1": b.each(merge("U0001", "U0002", "照原样直接接"))})
        self.assertEqual(self.texts(), ["expectations"])
        self.assertTrue(self.snap()["seams"]["S001"]["applied"])

    def test_two_seams_of_one_segment_split_together(self) -> None:
        self.book({"p1": [blk("a", "one", tail="S001_前")],
                   "p2": [blk("a", "two", head="S001_后", tail="S002_前")],
                   "p3": [blk("a", "three", head="S002_后")]}, [seam("S001", "p1"), seam("S002", "p2")])
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "one")), "pf_p2": b.found(b.doubt("U0001", "two")),
                       "rv2a_p1": b.each(SPLIT),
                       "rv2a_p2": b.each(rejoin("不接", target_seam_id="S002"))})
        self.assertEqual(self.texts(), ["one", "two", "three"])

    def test_a_merge_can_be_undone_in_the_next_round(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two")]})

        def undo(units):
            shown = self.disp.get_work_order("rv3a_p1")["step_materials"]["step1"]["seams"]
            return b.each(rejoin("不接", target_seam_id=shown[0]["seam_id"]))(units)

        self.review_p1(merge("U0001", "U0002"), rc_p1=b.found(b.doubt("U0003", "one two")), rv3a_p1=undo)
        self.assertEqual(self.texts(), ["one", "two"])

    def test_identical_conclusions_that_cannot_land_are_both_recorded(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two")]})
        entry = merge("U0001", "U0002", "去掉连字符直接接")
        self.review_p1(entry, entry)
        self.assertEqual(len(self.records("没落上")), 2)

    def test_note_repeated_in_one_segment_is_relinked_everywhere(self) -> None:
        self.book({"p1": [blk("a", "x[[注:1]] y[[注:1]]"), blk("n", "half", "原注", note_no="1", tail="S001_前")],
                   "p2": [blk("a", "rest", "原注", head="S001_后")]}, [seam("S001", "p1", prev_role="原注")])
        self.run_book({"pf_p1": b.found(b.doubt("U0002", "half")), "rv2a_p1": b.each(SPLIT)})
        self.assertEqual(self.texts()[0], "x[[注:U0003]] y[[注:U0003]]")

    def test_note_left_without_a_reference_raises_a_doubt(self) -> None:
        self.book({"p1": [blk("a", "one")]})
        self.review_p1(put("U0001", "nn", role="原注", insert_note_no="9"))
        doubts = d_draft.adopted(self.store, "program_doubt").values()
        self.assertEqual([x["segment_id"] for x in doubts if x["source_kind"] == "note_orphan"], ["U0002"])


class TestMergingDoubts(AuditCase):
    def test_overlapping_quotes_from_two_pages_go_in_one_item(self) -> None:
        self.two_halves("head", "the fatelist of all")
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "fatelist")),
                       "pf_p2": b.found(b.doubt("U0001", "fatelist"), b.doubt("U0001", "fatelist of"))})
        self.assertEqual([o for o in self.sent if o.startswith("rv")], ["rv2a_p1"])

    def test_overlapping_quotes_across_two_seams_stay_together_with_all_source_pages(self) -> None:
        self.three_pages()
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "left right")),
                       "pf_p2": b.found(b.doubt("U0001", "right third"))})
        self.assertEqual([o for o in self.sent if o.startswith("rv")], ["rv2a_p1"])
        self.assertEqual(self.review_materials("rv2a_p1"),
                         (["page_img_p1", "page_img_p2"], ["p1", "p1", "p2", "p2", "p3", "p3"]))
        group = d_draft.adopted(self.store, "doubt_group")["DG2_p1"]
        self.assertEqual([ref["pages"] for ref in group["source_refs"]], [["p1", "p2"], ["p2", "p3"]])

    def test_one_quote_across_two_seams_gets_every_source_page_in_high_definition(self) -> None:
        self.three_pages()
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "left right third"))})
        self.assertEqual(self.review_materials("rv2a_p1"),
                         (["page_img_p1", "page_img_p2"], ["p1", "p1", "p2", "p2", "p3", "p3"]))

    def test_decided_place_reopens_when_someone_else_now_points_at_it(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two"), blk("m", "margin", belongs=["a"])]})
        self.run_book({
            "pf_p1": b.found(b.doubt("U0002", "two"), b.doubt("U0003", "margin")),
            "rv2a_p1": b.each({"action": "维持"},
                              {"action": "改归属", "target_unit_id": "U0003", "new_belongs_to": ["U0002"]}),
            "rc_p1": b.found(b.doubt("U0002", "two")),
        })
        self.assertIn("rv3a_p1", self.sent)


class TestStatesAndDelivery(AuditCase):
    """五种情况分开记；交出去的写得清是哪一处、原话是什么。"""

    def test_unsure_does_not_turn_unfinished_pages_into_checked_ones(self) -> None:
        self.book({"p1": [blk("a", "one")]}, failed=("p2",))
        self.review_p1({"action": "仍拿不准"}, doubts=[after()])
        self.assertEqual((self.state("p1"), self.state("p2")), ("复看后仍拿不准", "挂账、没对校"))
        self.setUp()
        self.book({"p1": [blk("a", "one")]})
        cut = b.found(b.doubt("U0001", "one"))[:-2] + ',{"seg'
        self.run_book({"pf_p1": [cut, "not json"], "rv2a_p1": b.one("仍拿不准")})
        self.assertIn("rv2a_p1", self.sent)
        self.assertEqual(self.state("p1"), "没能办完")

    def test_clean_recheck_does_not_erase_what_is_still_unsure(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two")]})
        self.review_p1(put("U0001", "new"), {"action": "仍拿不准"}, doubts=[after(), b.doubt("U0002", "two")])
        self.assertIn("rc_p1", self.sent)
        self.assertEqual(self.state("p1"), "复看后仍拿不准")

    def test_second_look_that_settles_only_some(self) -> None:
        self.book({"p1": [blk("a", "tle cat")]}, strong=True)
        first = lambda units: b.scripts.decisions({"doubt_ids": [units[0]["unit_id"]], **edit("tle", "the")})
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "tle"), b.doubt("U0001", "cat")),
                       "rv2a_p1": b.one("仍拿不准"), "rv2b_p1": [first, '{"decisions":[]}']})
        self.assertEqual(self.texts(), ["the cat"])
        (left,) = self.snap()["unsure"]
        self.assertEqual([(x["segment_id"], x["quote"], x["pages"]) for x in left["doubts"]], [("U0001", "cat", ["p1"])])

    def test_boundaries_nobody_checked_are_listed(self) -> None:
        self.book({"p1": [blk("a", "one")], "p3": [blk("a", "three")]}, failed=("p2",))
        self.run_book()
        self.assertEqual(self.snap()["unchecked_boundaries"], ["p1_p2", "p2_p3"])

    def test_unclear_ownership_is_listed_until_settled(self) -> None:
        for answer, count in (("仍拿不准", 1), ("维持", 0)):
            with self.subTest(answer):
                self.setUp()
                self.book({"p1": [blk("a", "one", "略过"), blk("m", "margin", belongs=["a"])]})
                self.run_book({"rv1a_p1": b.one(answer)})
                self.assertEqual(len(self.snap()["unclear_belongs"]), count)

    def test_repeated_or_retired_links_stop_delivery(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two")]})
        self.review_p1(put("U0001", "new"))
        order = d_draft.adopted(self.store, "segment_order")["book"]["segment_ids"]
        self.store.save_program_artifact(artifact_kind="segment_order", artifact_id="book",
                                         content={"segment_ids": [*order, "U0003"]})
        with self.assertRaisesRegex(d_draft.DraftCheckError, "重复"):
            check_draft(self.store, CONFIG)
        self.store.save_program_artifact(artifact_kind="segment_order", artifact_id="book",
                                         content={"segment_ids": order})
        self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0002",
                                         content={**self.segment("U0002"), "belongs_to": ["U0099"]})
        with self.assertRaisesRegex(d_draft.DraftCheckError, "U0099"):
            check_draft(self.store, CONFIG)


if __name__ == "__main__":
    unittest.main()
