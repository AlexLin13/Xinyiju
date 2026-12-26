"""从缝书到交底本的好坏情形。"""

from __future__ import annotations

import unittest

from tests import d_seeded_book as b
from tests.d_seeded_book import blk, seam
from xinyiju import d_draft
from xinyiju.connector import FakeScriptStep
from xinyiju.d_deliver import check_draft, open_page, read_snapshot
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG

LONG = "The quick brovn fox jumps over the lazy dog near the old stone bridge."


class TestSewing(b.SeededCase):
    """缝书：接不上就起疑，两半都在、文字没动。"""

    def _unjoined(self, left_block, right_block, content, **book):
        self.book({"p1": [left_block], "p2": [right_block]}, [content], **book)
        self.run_book()
        self.assertEqual(self.texts(), [left_block["text"], right_block["text"]])
        doubts = list(d_draft.adopted(self.store, "program_doubt").values())
        self.assertIn("seam_unjoined", [x["source_kind"] for x in doubts])
        self.assertFalse(d_draft.adopted(self.store, "seam")["S001"]["applied"])

    def test_half_not_placed_but_questioned(self) -> None:
        self._unjoined(
            blk("a", "left part", tail="S001_前"), blk("a", "right part"), seam("S001", "p1"),
            seam_doubts={"p2": [{"seam_id": "S001", "note": "对不上"}]},
        )
        # 质疑的原话和接不上的疑问进同一件
        units = self.disp.get_work_order("rv1a_p1")["target_units"]
        self.assertEqual([u["payload"]["issue"] == "对不上" for u in units].count(True), 1)
        self.assertEqual(len(units), 2)

    def test_hyphen_missing(self) -> None:
        self._unjoined(
            blk("a", "expec", tail="S001_前"), blk("a", "tations", head="S001_后"),
            seam("S001", "p1", "去掉连字符直接接"),
        )

    def test_declared_body_lands_on_note(self) -> None:
        self._unjoined(
            blk("a", "note half", "原注", note_no="1", tail="S001_前"), blk("a", "rest", "原注", head="S001_后"),
            seam("S001", "p1", prev_role="正文"),
        )

    def test_chain_over_three_pages(self) -> None:
        self.book(
            {"p1": [blk("a", "one", tail="S001_前")],
             "p2": [blk("a", "two", head="S001_后", tail="S002_前")],
             "p3": [blk("a", "three", head="S002_后")]},
            [seam("S001", "p1"), seam("S002", "p2")],
        )
        self.run_book()
        self.assertEqual(self.texts(), ["one two three"])
        self.assertEqual(self.snap()["segments"][0]["pages"], ["p1", "p2", "p3"])
        self.assertEqual(d_draft.adopted(self.store, "program_doubt"), {})


class TestTwoPagesSamePlace(b.SeededCase):
    """两页都提出要补同一处：只补一次，补在真印着它的那一页。"""

    def test_same_insert_from_two_pages_lands_once_on_the_printed_page(self) -> None:
        self.book({"p1": [blk("a", "first paragraph")], "p2": [blk("a", "third paragraph")]})
        gap = b.doubt("U0001", "", "这段之后", "漏了一段")
        self.run_book({
            "pf_p1": b.found(gap), "pf_p2": b.found(gap),
            "rv2a_p1": b.one("插入", **b.insert("U0001", "second paragraph", page="后一页")),
        })
        self.assertEqual(self.texts(), ["first paragraph", "second paragraph", "third paragraph"])
        self.assertEqual(self.snap()["segments"][1]["pages"], ["p2"])
        self.assertEqual(self.ids(), ["U0001", "U0003", "U0002"])
        self.assertEqual(self.versions("U0001") + self.versions("U0002"), 2)

    def test_identical_inserts_from_two_orders_land_once(self) -> None:
        self.book({"p1": [blk("a", "first")], "p2": [blk("a", "third")], "p3": [blk("a", "fourth")]})
        self.run_book({
            "pf_p1": b.found(b.doubt("U0001", "", "这段之后", "漏了一段")),
            "pf_p2": b.found(b.doubt("U0002", "third")),
            "rv2a_p1": b.one("插入", **b.insert("U0001", "second", page="后一页")),
            "rv2a_p2": b.one("插入", **b.insert("U0001", "second", page="本页")),
        })
        self.assertEqual(self.texts(), ["first", "second", "third", "fourth"])

    def test_overlapping_quotes_keep_both_errors(self) -> None:
        self.book({"p1": [blk("a", LONG)]})
        self.run_book({
            "pf_p1": b.found(b.doubt("U0001", "quick brovn fox jumps"), b.doubt("U0001", "fox jumps over")),
            "rv2a_p1": b.each(
                {"action": "改字", "target_unit_id": "U0001", "quote": "brovn", "replacement": "brown"},
                {"action": "改字", "target_unit_id": "U0001", "quote": "jumps", "replacement": "leaps"},
            ),
        })
        self.assertEqual(len(self.disp.get_work_order("rv2a_p1")["target_units"]), 2)
        self.assertEqual(self.texts(), [LONG.replace("brovn", "brown").replace("jumps", "leaps")])
        self.assertEqual(self.versions("U0001"), 2)


class TestApply(b.SeededCase):
    """落笔：改字、插入、改归属、改接续，每种动作各考。"""

    def apply(self, blocks, *entries, seams=(), page="p1", **pages):
        """p1 页摆 blocks，对校提几条疑问，复看把 entries 一条条交回。跨页段后面的遗漏归后一页。"""
        self.book({"p1": blocks, **pages}, seams)
        doubts = [b.doubt("U0001", "", "这段之后", f"疑问{i}") for i in range(len(entries))]
        self.run_book({"pf_p1": b.found(*doubts), f"rv2a_{page}": b.each(*entries)})

    @staticmethod
    def edit(quote, replacement, target="U0001"):
        return {"action": "改字", "target_unit_id": target, "quote": quote, "replacement": replacement}

    def assert_refused(self, expected_texts, count=1):
        self.assertEqual(self.texts(), expected_texts)
        refused = self.records("没落上")
        self.assertEqual(len(refused), count)
        self.assertTrue(all(r["reason"] for r in refused))

    def test_quote_missing_or_twice_others_still_land(self) -> None:
        self.apply([blk("a", "aa bb aa"), blk("b", "cc dd")],
                   self.edit("zz", "y"), self.edit("aa", "x"), self.edit("cc", "CC", "U0002"))
        self.assert_refused(["aa bb aa", "CC dd"], count=2)
        self.assertEqual(self.versions("U0001"), 1)
        self.assertEqual(self.versions("U0002"), 2)

    def test_two_overlapping_changes_neither_lands(self) -> None:
        self.apply([blk("a", "alpha beta"), blk("b", "gamma")],
                   self.edit("beta", "BETA"), self.edit("a beta", "a bet"), self.edit("gamma", "g", "U0002"))
        self.assert_refused(["alpha beta", "g"], count=2)

    def test_cutting_a_note_marker(self) -> None:
        self.apply([blk("a", "word[[注:1]] end"), blk("n", "the note", "原注", note_no="1")],
                   self.edit("word[[注:", "word"))
        self.assert_refused(["word[[注:U0002]] end", "the note"])

    def test_inserted_note_with_new_gap_is_numbered_and_paired(self) -> None:
        self.apply([blk("a", "body[[注:1]] text")],
                   {"action": "插入", **b.insert("U0001", "note with 【此处识别不清晰】", role="原注",
                                                 insert_note_no="1")})
        snap = self.snap()
        self.assertEqual(snap["segments"][0]["text"], "body[[注:U0002]] text")
        self.assertEqual(snap["segments"][1]["text"], "note with [[缺:G0001]]")
        self.assertEqual([(g["gap_id"], g["source_kind"]) for g in snap["gaps"]], [("G0001", "review_decision")])
        self.assertEqual(snap["unpaired_notes"], [])

    def test_split_keeps_the_hyphen_and_retires_the_old_number(self) -> None:
        self.apply([blk("a", "expec-", tail="S001_前")],
                   {"action": "改接续", "new_join_mode": "不接", "target_seam_id": "S001"},
                   seams=[seam("S001", "p1", "去掉连字符直接接")], page="p2",
                   p2=[blk("a", "tations", head="S001_后")])
        self.assertEqual(self.texts(), ["expec-", "tations"])
        self.assertEqual(self.ids(), ["U0002", "U0003"])
        self.assertTrue(self.segment("U0001")["retired"])
        self.assertEqual(self.segment("U0001")["text"], "expectations")
        self.assertEqual(self.segment("U0002")["derived_from"], ["U0001"])

    def test_text_rewritten_across_the_seam_cannot_be_split(self) -> None:
        self.book({"p1": [blk("a", "one", tail="S001_前")], "p2": [blk("a", "two", head="S001_后")]},
                  [seam("S001", "p1")])
        self.run_book({
            "pf_p1": b.found(b.doubt("U0001", "one two")),
            "rv2a_p1": b.one("改字", target_unit_id="U0001", quote="one two", replacement="onetwo"),
            "pf_p2": b.found(b.doubt("U0001", "", "这段之后", "该拆开")),
            "rv2a_p2": b.one("改接续", new_join_mode="不接", target_seam_id="S001"),
        })
        # 改字跨过缝（归 p1 那件）和拆这道缝（归 p2 那件）在同一轮：撞在同一段上，都不落
        self.assertEqual(self.texts(), ["one two"])
        self.assertEqual(len(self.records("没落上")), 2)

    def test_edit_and_split_in_one_item_clash(self) -> None:
        self.apply([blk("a", "one", tail="S001_前")], self.edit("one two", "onetwo"),
                   {"action": "改接续", "new_join_mode": "不接", "target_seam_id": "S001"},
                   seams=[seam("S001", "p1")], page="p2", p2=[blk("a", "two", head="S001_后")])
        # 同一件里拆段和改字撞在一起，两条都不落
        self.assert_refused(["one two"], count=2)

    def test_split_in_a_later_round_after_text_was_changed(self) -> None:
        """第一轮改过字，下一轮再拆：没跨缝的照拆、改过的字带走；跨过缝的分不出两边，不猜。"""
        for quote, fixed, expected in (("on", "0n", ["0ne", "two"]), ("one two", "onetwo", ["onetwo"])):
            with self.subTest(quote):
                self.setUp()
                self.book({"p1": [blk("a", "one", tail="S001_前")], "p2": [blk("a", "two", head="S001_后")]},
                          [seam("S001", "p1")], seam_doubts={"p2": [{"seam_id": "S001", "note": "存疑"}]})
                self.run_book({
                    "rv1a_p1": b.one("改字", target_unit_id="U0001", quote=quote, replacement=fixed),
                    "pf_p1": b.found(b.doubt("U0001", "two")),
                    "rv2a_p2": b.one("改接续", new_join_mode="不接", target_seam_id="S001"),
                    "rv2a_p1": b.one("改接续", new_join_mode="不接", target_seam_id="S001"),
                })
                self.assertEqual(self.texts(), expected)

    def test_merge_two_segments_across_a_note(self) -> None:
        self.apply(
            [blk("a", "a sen-"), blk("n", "note", "原注", note_no="1"), blk("c", "tence[[注:1]]")],
            {"action": "改接续", "new_join_mode": "去掉连字符直接接",
             "target_unit_id": "U0001", "merge_next_unit_id": "U0003"},
        )
        self.assertEqual(self.ids(), ["U0004", "U0002"])
        self.assertEqual(self.texts(), ["a sentence[[注:U0002]]", "note"])
        self.assertEqual(self.segment("U0004")["derived_from"], ["U0001", "U0003"])
        for old in ("U0001", "U0003"):
            self.assertTrue(self.segment(old)["retired"])

    def test_split_note_that_is_referenced_elsewhere(self) -> None:
        self.book(
            {"p1": [blk("a", "body[[注:7]]"), blk("n", "first half", "原注", note_no="7", tail="S001_前"),
                    blk("m", "margin", belongs=["n"])],
             "p2": [blk("a", "another note", "原注", head="S001_后")]},
            [seam("S001", "p1", prev_role="原注")],
        )
        self.run_book({
            "pf_p1": b.found(b.doubt("U0002", "first half")),
            "rv2a_p1": b.one("改接续", new_join_mode="不接", target_seam_id="S001"),
        })
        segments = {s["segment_id"]: s for s in self.snap()["segments"]}
        self.assertEqual(segments["U0001"]["text"], "body[[注:U0004]]")  # 带原注号的那一半接手引用
        for s in segments.values():
            self.assertNotIn("U0002", s["belongs_to"])
            self.assertNotIn("[[注:U0002]]", s["text"])
        # 旁注原来管整条注，拆开后分不出管哪半：不留旧号链接，算疑问
        self.assertEqual(segments["U0003"]["belongs_to"], [])
        self.assertTrue(any("U0002" in x["issue"] for x in self.snap()["unreviewed_doubts"]
                            + self._unit_issues()))

    def _unit_issues(self):
        out = []
        for order_id in ("rv3a_p1", "rv3a_p2"):
            if order_id in self.sent:
                out += [u["payload"] for u in self.disp.get_work_order(order_id)["target_units"]]
        return out

    def test_reassigning_keeps_the_number(self) -> None:
        self.apply(
            [blk("a", "group one"), blk("b", "group two"), blk("m", "margin", belongs=["a"])],
            {"action": "改归属", "target_unit_id": "U0003", "new_belongs_to": ["U0002"]},
        )
        self.assertEqual(self.ids(), ["U0001", "U0002", "U0003"])
        self.assertEqual(self.segment("U0003")["belongs_to"], ["U0002"])
        self.assertIn("rc_p1", self.sent)  # 归属改成管另一组内容，补查

    def test_insert_at_start_and_on_blank_last_page(self) -> None:
        self.book({"p1": [blk("a", "one")], "p4": [blk("a", "four")]})
        self.run_book({
            "pf_p4": b.found(b.doubt("__START__", "", "这段之后", "末页当成空白了")),
            "rv2a_p4": b.one("插入", **b.insert("__START__", "zero of p4")),
            "pf_p5": b.found(b.doubt("__START__", "", "这段之后", "末页当成空白了")),
            "rv2a_p5": b.one("插入", **b.insert("__START__", "five")),
        })
        self.assertEqual(self.texts(), ["one", "zero of p4", "four", "five"])


class TestRecheckAndLimits(b.SeededCase):
    """补查和再复看：什么时候再看一次，看到第几次为止，不会没完没了地发。"""

    def test_six_handlings_eight_sends_and_no_seventh(self) -> None:
        self.book({"p1": [blk("a", "alpha"), blk("b", "beta")]}, strong=True)
        unsure = lambda units: b.one("仍拿不准")(units)

        def first_then_unsure(entry):
            return b.each(entry, {"action": "仍拿不准"})

        self.run_book({
            "pf_p1": b.found(b.doubt("U0001", "", "这段之后", "漏了"), b.doubt("U0002", "beta")),
            "rv2a_p1": first_then_unsure({"action": "插入", **b.insert("U0001", "added one")}),
            "rv2b_p1": unsure,
            "rc_p1": b.found(b.doubt("U0003", "added one"), b.doubt("U0001", "alpha")),
            "rv3a_p1": first_then_unsure(
                {"action": "插入", **b.insert("U0002", "【此处识别不清晰】 more")}),
            "rv3b_p1": unsure,
        })
        mine = [o for o in self.sent if o.endswith("_p1")]
        self.assertEqual(mine, ["pf_p1", "rv2a_p1", "rv2b_p1", "rc_p1", "rv3a_p1", "rv3b_p1"])
        sends = [r for r in self.fake.get_received_requests() if r["order_id"] in mine]
        self.assertEqual(len(sends), 8)
        self.assertEqual(self.snap()["page_progress"]["p1"]["handling_count"], 6)
        self.assertEqual(self.snap()["page_progress"]["p1"]["proofread_state"], "复看后仍拿不准")
        # 插入又带出新缺口，也不会一直看下去；仍照实带到底本
        self.assertIn("added one", self.texts())
        self.assertEqual(len(self.snap()["gaps"]), 1)

    def test_only_text_fixes_are_not_rechecked(self) -> None:
        self.book({"p1": [blk("a", "tle cat")]})
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "tle")),
                       "rv2a_p1": b.one("改字", target_unit_id="U0001", quote="tle", replacement="the")})
        self.assertEqual([o for o in self.sent if o.startswith("rc_")], [])

    def test_inserted_paragraph_rechecks_that_page_once_then_stops(self) -> None:
        self.book({"p1": [blk("a", "one")], "p2": [blk("a", "three")]})
        self.run_book({
            "pf_p1": b.found(b.doubt("U0001", "", "这段之后", "漏了")),
            "rv2a_p1": b.one("插入", **b.insert("U0001", "two")),
            "rc_p1": b.found(b.doubt("U0003", "two")),
        })
        self.assertEqual([o for o in self.sent if o.startswith(("rc_", "rv3"))], ["rc_p1", "rv3a_p1"])

    def test_decided_place_is_not_reviewed_again_unless_it_changed(self) -> None:
        def run(second_entry):
            self.book({"p1": [blk("a", "one"), blk("b", "keep me"), blk("m", "margin", belongs=["b"])]})
            self.run_book({
                "pf_p1": b.found(b.doubt("U0003", "margin"), b.doubt("U0001", "", "这段之后", "漏了")),
                "rv2a_p1": b.each({"action": "维持"}, second_entry),
                "rc_p1": b.found(b.doubt("U0003", "margin")),
            })

        run({"action": "插入", **b.insert("U0001", "new")})
        self.assertNotIn("rv3a_p1", self.sent)  # 文字、来源、归属都没变：只记下
        self.assertIn("已决记下", [g["status"] for g in d_draft.adopted(self.store, "doubt_group").values()])

    def test_decided_place_with_changed_ownership_is_reviewed_again(self) -> None:
        self.book({"p1": [blk("a", "one"), blk("b", "two"), blk("m", "margin", belongs=["b"])]})
        self.run_book({
            "pf_p1": b.found(b.doubt("U0003", "margin"), b.doubt("U0001", "", "这段之后", "归属")),
            "rv2a_p1": b.each({"action": "维持"},
                              {"action": "改归属", "target_unit_id": "U0003", "new_belongs_to": ["U0001"]}),
            "rc_p1": b.found(b.doubt("U0003", "margin")),
        })
        self.assertIn("rv3a_p1", self.sent)


class TestNotDoneAndDelivery(b.SeededCase):
    """没办成的分开列明，和交底本。"""

    def test_three_kinds_of_not_done_are_listed_separately(self) -> None:
        self.book({"p1": [blk("a", "one")], "p3": [blk("a", "three")]}, failed=("p2",),
                  unobserved=("p3_p4",))
        self.run_book({"pf_p3": ["not json", "not json"]})
        snap = self.snap()
        self.assertEqual(snap["pending_pages"], ["p2"])
        self.assertEqual(snap["boundaries"]["p3_p4"]["state"], "unobserved")
        self.assertEqual(snap["page_progress"]["p3"]["proofread_state"], "没能办完")
        self.assertEqual(snap["page_progress"]["p2"]["proofread_state"], "挂账、没对校")
        self.assertNotIn("pf_p2", self.sent)
        self.assertEqual(open_page(self.store, "p2")[:4], b"\x89PNG")
        # 前一页的对校里写明后一页没抄出来
        skipped = self.disp.get_work_order("pf_p1")["step_materials"]["step2"]["skipped_blocks"]
        self.assertIn("p2", [x.get("page_id") for x in skipped])

    def test_unknown_outcome_holds_the_draft_back(self) -> None:
        """对校或复看结果不明：停在那里，不当成没疑问、不落笔、不交底本。"""
        for held, later in (("pf_p1", "rv2a_p1"), ("rv2a_p1", "rc_p1")):
            with self.subTest(held):
                self.setUp()
                self.book({"p1": [blk("a", "tle cat")]})
                self.fake.enqueue(FakeScriptStep(match_order_id=held, status="no_response"))
                self.run_book({"pf_p1": b.found(b.doubt("U0001", "tle"))})
                self.assertIn(held, self.sent)
                self.assertNotIn(later, self.sent)
                self.assertEqual(self.disp.get_work_order(held)["status"], "uncertain")
                self.assertIsNone(self.store.get_adopted_artifact("book", artifact_kind="draft_snapshot"))
                self.assertEqual(d_draft.adopted(self.store, "apply_record"), {})

    def test_no_reinsert_onto_a_page_that_was_not_transcribed(self) -> None:
        self.book({"p1": [blk("a", "one")]}, failed=("p2",))
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "", "这段之后", "后一页空着")),
                       "rv2a_p1": b.one("插入", **b.insert("U0001", "copied", page="后一页"))})
        self.assertEqual(self.texts(), ["one"])
        self.assertIn("不借插入", self.records("没落上")[0]["reason"])

    def test_unreturned_conclusion_is_listed_and_the_rest_lands(self) -> None:
        self.book({"p1": [blk("a", "tle cat")]})
        first = lambda units: b.scripts.decisions(
            {"doubt_ids": [units[0]["unit_id"]], "action": "改字", "target_unit_id": "U0001",
             "quote": "tle", "replacement": "the"})
        partial = [first, '{"decisions":[]}']
        self.run_book({"pf_p1": b.found(b.doubt("U0001", "tle"), b.doubt("U0001", "cat")),
                       "rv2a_p1": partial})
        self.assertEqual(self.texts(), ["the cat"])
        self.assertTrue(self.records("没收到结论"))

    def test_delivery_refuses_pages_without_a_place_and_names_them(self) -> None:
        self.book({"p1": [blk("a", "one")], "p2": [blk("a", "two")], "p3": [blk("a", "three")]})
        self.run_book()
        order = d_draft.adopted(self.store, "segment_order")["book"]["segment_ids"]
        self.store.save_program_artifact(artifact_kind="segment_order", artifact_id="book",
                                         content={"segment_ids": [order[0], order[2]]})
        with self.assertRaisesRegex(d_draft.DraftCheckError, "p2"):
            check_draft(self.store, CONFIG)

    def test_delivery_refuses_a_page_without_any_trace(self) -> None:
        self.book({"p1": [blk("a", "one")]})
        self.run_book()
        rec = self.store.get_adopted_artifact("p4", artifact_kind="page_progress")
        self.store.save_program_artifact(artifact_kind="page_progress", artifact_id="p4",
                                         content={**rec.content, "page_content_kind": "有内容"})
        with self.assertRaisesRegex(d_draft.DraftCheckError, "p4"):
            check_draft(self.store, CONFIG)

    def test_snapshot_does_not_follow_later_versions(self) -> None:
        self.book({"p1": [blk("a", "one")]})
        self.run_book()
        first = self.snap()
        changed = {**self.segment("U0001"), "note_no": "later"}
        self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0001", content=changed)
        again = read_snapshot(self.store, first["snapshot_version_id"])
        self.assertEqual(again["segments"], first["segments"])
        self.assertEqual(again["segments"][0]["version_no"], 1)


if __name__ == "__main__":
    unittest.main()
