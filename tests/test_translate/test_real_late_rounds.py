"""2026-12-24 真模型第一次译四页小书，归并到通读收到的几份回件（tests/fixtures/sample_books/real）：守住当时查出的几处。

译得好不好、提得够不够要再真发才知道，这里只考程序拿到同样的回件怎样办。
"""

from __future__ import annotations

import json
import unittest

from tests.helpers import REPO_ROOT
from xinyiju import e_names
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

REAL = REPO_ROOT / "tests" / "fixtures" / "sample_books" / "real"
TOBIAS = {"source": "Tobias Vane", "translation": "托拜厄斯·韦恩", "by": "定名",
          "scope": "人名，赫丝特的兄弟，渡船船夫；与 Hester Vane 同姓但为另一人。"}


def raw(name: str) -> str:
    return (REAL / f"{name}.json").read_text(encoding="utf-8")


class TestShortNames(unittest.TestCase):
    UNITS = [WorkUnit("M11_001", {"source": "cutter", "translation": "快艇", "segment_id": "U0006", "context": "one of its own cutters"}),
             WorkUnit("M11_002", {"source": "Tobias", "translation": "托拜厄斯", "segment_id": "U0019", "context": "and twenty-two for Tobias."})]

    def test_a_short_name_filed_under_the_full_one_is_left_alone(self) -> None:
        """当时因为这一条，对白里的“托拜厄斯要走二十二分钟”改成了全名。"""
        got = PROCESS_REGISTRY.validate_response("name_merge", raw("name_merge_puts_the_short_name_under_the_full_one"), self.UNITS,
                                                 step_context={"glossary": [TOBIAS]})
        self.assertTrue(got.is_complete_format, got.format_errors)
        table, said = e_names.merged({"names": [TOBIAS]}, [TOBIAS], [u.to_dict() for u in self.UNITS], got.valid_items)
        self.assertEqual(said, {})
        self.assertEqual([n["source"] for n in table["names"]], ["Tobias Vane", "cutter"])

    def test_another_wording_is_still_an_old_one(self) -> None:
        other = [{"unit_id": "M1", "payload": {"source": "Tobias", "translation": "托比亚斯"}}]
        _, said = e_names.merged({"names": [TOBIAS]}, [TOBIAS], other, {"M1": {k: TOBIAS[k] for k in ("source", "translation", "scope")}})
        self.assertEqual(said, {("Tobias Vane", TOBIAS["scope"]): ["托比亚斯"]})

    def test_the_question_says_a_short_form_stays_short(self) -> None:
        text = "韦恩小姐说，“托拜厄斯要走二十二分钟。"
        place, = e_names.places("U0019", 1, text, {"托拜厄斯": [TOBIAS]})
        self.assertIn("只是长短不同的也维持", place.issue)
        said, = json.loads(raw("rename_review_lengthens_the_short_name"))["decisions"]
        self.assertTrue(e_names.on_place(text, said["quote"], said["replacement"], [(place.quote, place.start, place.end)]))  # 程序不拦，只靠把话问清楚


class TestCopiedAndInvented(unittest.TestCase):
    def test_a_doubt_number_copied_from_the_example_is_asked_again(self) -> None:
        unit = WorkUnit("Q14", {"segment_id": "U0012", "issue": "添了“钟”", "quote": "按塔上钟的时分"})
        got = PROCESS_REGISTRY.validate_response("translation_review", raw("translation_review_answers_the_example"), [unit],
                                                 step_context={"segments": [{"segment_id": "U0012"}]})
        self.assertEqual((got.out_of_scope_ids, got.missing_unit_ids, got.decision_records), (["TQ1"], ["Q14"], []))
        for name in PROCESS_REGISTRY.list_names():
            words = PROCESS_REGISTRY.build_format_instructions(name)
            self.assertNotIn("正常示例：", words, name)  # 有示例的都写明号和字是编的

    def test_an_invented_gap_is_refused_and_the_rule_is_spelt_out(self) -> None:
        unit = WorkUnit("U0004", {"source_text": "it had bought itself a new regulator, and lately it had learned from a chro-"})
        got = PROCESS_REGISTRY.validate_response("translate", raw("retranslate_u0004_invents_a_gap"), [unit])
        self.assertEqual((got.valid_items, got.missing_unit_ids), ({}, ["U0004"]))
        self.assertIn("记号只能照抄原文里已有的", PROCESS_REGISTRY.build_format_instructions("translate"))


class TestReading(unittest.TestCase):
    def test_two_doubts_without_candidates_are_a_finished_reading(self) -> None:
        context = {"notes_wanted": True, "reading_segments": [{"segment_id": s} for s in ("U0011", "U0020")]}
        got = PROCESS_REGISTRY.validate_response("read_through", raw("read_through_two_doubts_no_candidates"), [WorkUnit("T01")], step_context=context)
        self.assertTrue(got.is_complete_format, got.format_errors)
        self.assertEqual([(f["kind"], f["segment_id"]) for f in got.findings], [("译文疑问", "U0011"), ("译文疑问", "U0020")])


if __name__ == "__main__":
    unittest.main()
