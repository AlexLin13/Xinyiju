"""合送：图说搭哪一批、复看两组一张、译名表省着写。都是纯计算，预期手写。

图说只是同送：不改归属、不改次序，前后文和单派时一样；译名表一条不少，逐项还原得出来。整本书走一遍的在 test_integration.test_together_book。
"""

from __future__ import annotations

import json
import unittest

from tests.test_translate.test_e_batch import Batch, book, five_pages, seg, small_book
from xinyiju import deepseek
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRequest
from xinyiju.e_batch import BatchPlanError, Rider, check_batches, context_for_segment, count_sheets, pair_up, plan_batches, reading_order
from xinyiju.e_formats import table_problems
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit


def plan(snapshot: dict, *, size: int = 2, **more) -> dict[str, tuple]:
    """领头段 → （派法，几段，搭车的图说）。"""
    got = plan_batches(snapshot, FoundationConfig(batch_size=size), ride=True, **more)
    return {b.lead_id: (b.kind, " ".join(b.segment_ids), " ".join(r.segment_id for r in b.riders)) for b in got}


class FiguresRideTest(unittest.TestCase):
    def test_five_pages_from_four_sheets_to_three(self) -> None:
        rode = plan_batches(five_pages(), FoundationConfig(), ride=True)
        self.assertEqual([b.lead_id for b in rode], ["U0001", "U0007", "U0019"])
        self.assertEqual(rode[2], Batch("U0019", "正文批", ("U0019", "U0020", "U0021", "U0022"), ("U0008",), (), (Rider("U0021", ("U0020",), ("U0022",)),)))
        self.assertEqual(count_sheets(five_pages(), FoundationConfig(), ride=True), {"翻译": 3, "译文校对": 3, "译文复看": 2})
        self.assertEqual(count_sheets(five_pages(), FoundationConfig()), {"翻译": 4, "译文校对": 4, "译文复看": 4})

    def test_same_objects_roles_context_and_order_as_sent_alone(self) -> None:
        """展开前后逐项比：每段照旧正好派一次，前后文一字不差，读下来的次序和归属没有动。"""
        for snapshot in (five_pages(), small_book()):
            before = json.dumps(snapshot, ensure_ascii=False)
            alone = {b.lead_id: b for b in plan_batches(snapshot, FoundationConfig())}
            rode = plan_batches(snapshot, FoundationConfig(), ride=True)
            self.assertEqual(sorted(s for b in rode for s in b.segment_ids), sorted(s for b in alone.values() for s in b.segment_ids))
            for b in rode:
                self.assertEqual((b.prev_context_ids, b.next_context_ids), (alone[b.lead_id].prev_context_ids, alone[b.lead_id].next_context_ids))
                for r in b.riders:
                    was = alone[r.segment_id]
                    self.assertEqual((r.prev_context_ids, r.next_context_ids), (was.prev_context_ids, was.next_context_ids))
                    self.assertEqual((r.prev_context_ids, r.next_context_ids), context_for_segment(snapshot, r.segment_id, FoundationConfig()))
            self.assertEqual((json.dumps(snapshot, ensure_ascii=False), reading_order(snapshot)), (before, reading_order(json.loads(before))))

    def test_two_figures_and_two_paragraphs_on_one_page(self) -> None:
        draft = book(1, [seg("A", "正文", "p1"), seg("F", "图", "p1"), seg("G", "图", "p1"), seg("B", "正文", "p1")])
        got, = plan_batches(draft, FoundationConfig(), ride=True)
        self.assertEqual((got.segment_ids, got.riders), (("A", "F", "G", "B"), (Rider("F", ("A",), ("B",)), Rider("G", ("A",), ("B",)))))

    def test_a_figure_printed_before_its_paragraph(self) -> None:
        self.assertEqual(plan(book(2, [seg("F", "图", "p1"), seg("A", "正文", "p1"), seg("B", "正文", "p2")])), {"A": ("正文批", "F A B", "F")})

    def test_the_batch_holding_the_paragraph_before_it_comes_first(self) -> None:
        """第 2 页两批都盖着：跟含前一段正文的那一批；前一段不在这两批里的，照书序跟头一批。"""
        long = [seg("A", "正文", "p1 p2"), seg("B", "正文", "p2")]
        self.assertEqual(plan(book(2, [*long, seg("F", "图", "p2")]), size=1), {"A": ("正文批", "A", ""), "B": ("正文批", "B F", "F")})
        self.assertEqual(plan(book(2, [long[0], seg("F", "图", "p2"), long[1]]), size=1), {"A": ("正文批", "A F", "F"), "B": ("正文批", "B", "")})
        self.assertEqual(plan(book(2, [seg("F", "图", "p2"), *long]), size=1), {"A": ("正文批", "F A", "F"), "B": ("正文批", "B", "")})

    def test_a_note_cited_by_the_caption_goes_along(self) -> None:
        self.assertEqual(plan(book(1, [seg("A", "正文", "p1"), seg("F", "图", "p1", "x [[注:N]]"), seg("N", "原注", "p1")])),
                         {"A": ("正文批", "A F N", "F")})

    def test_a_note_number_without_its_text_and_one_note_cited_twice(self) -> None:
        """有号没有文字的注不派，也不拖着图说；一条注两处引，只跟头一批译一次。"""
        draft = book(1, [seg("A", "正文", "p1", "x [[注:N]] [[注:M]]"), seg("F", "图", "p1", "y [[注:N]]"), seg("B", "正文", "p1", "z [[注:N]]"),
                         seg("N", "原注", "p1"), seg("M", "原注", "p1", "")])
        self.assertEqual(plan(draft), {"A": ("正文批", "A F B N", "F")})

    def test_what_still_goes_alone(self) -> None:
        a, f = seg("A", "正文", "p1"), seg("F", "图", "p1")
        cases = {
            "跨章": (book(1, [a, seg("T", "标题", "p1"), f]), {"leave_out": ["T"], "breaks": ["T"]}, {"A": ("正文批", "A", ""), "F": ("单独派", "F", "")}),
            "盖不到起头那一页": (book(3, [a, seg("F", "图", "p3")]), {}, {"A": ("正文批", "A", ""), "F": ("单独派", "F", "")}),
            "一批正文也没有": (book(1, [f]), {}, {"F": ("单独派", "F", "")}),
            "隔着挂账页": ({**book(3, [seg("A", "正文", "p1 p2 p3"), seg("F", "图", "p3")]), "pending_pages": ["p2"]}, {},
                          {"A": ("正文批", "A", ""), "F": ("单独派", "F", "")}),
            "放不下": (book(1, [a, f]), {"fits": lambda b: len(b.segment_ids) < 2}, {"A": ("正文批", "A", ""), "F": ("单独派", "F", "")}),
            "表和无主的注不搭": (book(1, [a, seg("T", "表", "p1"), seg("N", "原注", "p1")]), {},
                                {"A": ("正文批", "A", ""), "T": ("单独派", "T", ""), "N": ("单独派", "N", "")}),
        }
        for name, (draft, more, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(plan(draft, **more), want)

    def test_an_owned_figure_follows_its_owner(self) -> None:
        self.assertEqual(plan(book(1, [seg("A", "正文", "p1"), seg("F", "图", "p1", belongs_to="A")])), {"A": ("正文批", "A F", "")})

    def test_too_big_drops_the_figure_first_then_splits(self) -> None:
        draft = book(1, [seg("A", "正文", "p1", "x [[注:N]]"), seg("B", "正文", "p1"), seg("C", "正文", "p1"), seg("F", "图", "p1"), seg("N", "原注", "p1")])
        self.assertEqual(plan(draft, fits=lambda b: len(b.segment_ids) <= 4), {"A": ("正文批", "A B C N", ""), "F": ("单独派", "F", "")})
        self.assertEqual(plan(draft, fits=lambda b: len(b.segment_ids) <= 2),
                         {"A": ("正文批", "A N", ""), "B": ("正文批", "B C", ""), "F": ("单独派", "F", "")})
        self.assertEqual(plan(draft, fits=lambda b: False)["A"], ("正文批", "A N", ""))  # 一段正文带着它的注再不能拆，留给发前的闸

    def test_a_rider_not_on_the_sheet_is_caught(self) -> None:
        draft = book(1, [seg("A", "正文", "p1")])
        with self.assertRaisesRegex(BatchPlanError, "F"):
            check_batches(draft, [Batch("A", "正文批", ("A",), (), (), (Rider("F", (), ()),))])


class PairsTest(unittest.TestCase):
    def test_two_neighbours_of_one_chapter_and_no_more(self) -> None:
        chapter = {"a": 1, "b": 1, "c": 1, "d": 2, "e": 2}.__getitem__
        self.assertEqual(pair_up(list("abcde"), chapter), [["a", "b"], ["c"], ["d", "e"]])
        self.assertEqual(pair_up(list("abc"), chapter, lambda keys: "b" not in keys), [["a"], ["b"], ["c"]])
        self.assertEqual(pair_up([], chapter), [])


class NamesOnTheWireTest(unittest.TestCase):
    NAMES = [{"source": f"Name {i}", "translation": f"名字{i}", "scope": "", "by": "定名"} for i in range(8)] + [
        {"source": "Rowe", "translation": "罗船长", "scope": "守灯人", "by": "定名"}, {"source": "Rowe", "translation": "罗引水", "scope": "引水员，守灯人的堂弟", "by": "定名"},
        {"source": "Вѣра", "translation": "薇拉", "scope": "", "by": "读者"}, {"source": "Вѣры", "translation": "薇拉", "scope": "薇拉的变格", "by": "读者"}]

    def test_every_item_comes_back_the_same_and_in_order(self) -> None:
        for process in ("translate", "copyedit", "translation_review"):
            short = deepseek.names_on_wire(process, self.NAMES)
            self.assertEqual(short["columns"], ["source", "translation", "scope", "by"])
            self.assertEqual([short["rows"][i] for i in (0, 8, 10)], [["Name 0", "名字0"], ["Rowe", "罗船长", "守灯人"], ["Вѣра", "薇拉", "", "读者"]])
            self.assertEqual(deepseek.names_from_wire(json.loads(json.dumps(short))), self.NAMES)
            self.assertLess(deepseek.fit_tokens(deepseek._dumps(short)), deepseek.fit_tokens(deepseek._dumps(self.NAMES)))

    def test_a_short_table_and_other_processes_keep_the_plain_form(self) -> None:
        self.assertEqual(deepseek.names_on_wire("translate", self.NAMES[:1]), self.NAMES[:1])
        self.assertEqual(deepseek.names_on_wire("translate", []), [])
        self.assertIs(deepseek.names_on_wire("note_write", self.NAMES), self.NAMES)
        without = [{k: v for k, v in n.items() if k != "scope"} for n in self.NAMES]
        self.assertIs(deepseek.names_on_wire("translate", without), without)

    def test_the_request_text_and_the_stored_material(self) -> None:
        """真发出去的字里是省着写的那一份，存着的材料一字不动；一条没有少。"""
        context = {"prev_context": [], "next_context": [], "glossary": self.NAMES, "style": "平白"}
        kept = json.dumps(context, ensure_ascii=False)
        request = ConnectorRequest("a", "o", "api", "m", "translate", "initial", [WorkUnit("U1", {"source_text": "x"})], "说明", step_context=context)
        _, (text,) = deepseek.compose(request, set())
        sent = json.loads(text.split("\n", 1)[1])["materials"]
        self.assertEqual(deepseek.names_from_wire(sent["glossary"]), self.NAMES)
        self.assertEqual(json.dumps(context, ensure_ascii=False), kept)

    def test_a_caption_asked_for_again_gets_its_context_back(self) -> None:
        """同批已经给过的字不再抄一遍；漏了图说只补它那一条时，省掉的又写全。"""
        unit = lambda sid, text: {"unit_id": sid, "payload": {"source_text": text}}  # noqa: E731
        near = {"unit_id": "F", "prev": [{"segment_id": "A", "source_text": "aaa"}], "next": [{"segment_id": "Z", "source_text": "zzz"}]}
        context = {"figure_context": [near], "prev_context": [], "next_context": []}
        got = deepseek.wire_materials("translate", [unit("A", "aaa"), unit("F", "fff")], context)
        self.assertEqual(got["figure_context"], [{"unit_id": "F", "prev": [{"segment_id": "A"}], "next": [{"segment_id": "Z", "source_text": "zzz"}]}])
        self.assertEqual(deepseek.wire_materials("translate", [unit("F", "fff")], context)["figure_context"], [near])
        self.assertNotIn("figure_context", deepseek.wire_materials("translate", [unit("A", "aaa")], context))


    def test_words_for_tables_figures_and_groups_come_only_when_needed(self) -> None:
        """没有表、没有搭车的图说的单子，说明一字不多：先前开的单子续办，占的额也不变。"""
        def system(role: str, **context) -> str:
            unit = WorkUnit("F", {"source_text": "x", "role": role})
            return deepseek.compose(ConnectorRequest("a", "o", "api", "m", "translate", "initial", [unit], "说明", step_context=context), set())[0]

        self.assertEqual(system("正文"), f"说明\n{deepseek._RULES}")
        self.assertIn("不并行、不拆行", system("表"))
        self.assertIn("先照它自己的 prev、next 认", system("图", figure_context=[{"unit_id": "F", "prev": [], "next": []}]))


class TableTest(unittest.TestCase):
    SOURCE = "Ship\tTons\nSwallow\t120\nPetrel\t95\nHeron\tnone"

    def test_what_the_program_can_and_cannot_tell(self) -> None:
        said = table_problems(self.SOURCE, "船\t吨\n燕子号\t95\n海燕号\t120\n苍鹭号\t没有")
        self.assertIn("120 原文在第 2 行第 2 格，译文在第 3 行第 2 格。", said)
        self.assertIn("95 原文在第 3 行第 2 格，译文在第 2 行第 2 格。", said)
        self.assertIn("第 1、4 行没有对得上的数字或记号", said)
        # 行数、格数、字数都相等也不当作没有串行：没有数字的两行调了位置，程序说它认不出
        self.assertEqual(table_problems("Corn\tdear\nRye\tcheap", "黑麦\t便宜\n玉米\t昂贵"), "第 1、2 行没有对得上的数字或记号，程序认不出它们有没有串行。")
        self.assertIn("原文 4 行，译文 3 行。", table_problems(self.SOURCE, "船\t吨\n燕子号\t120\n海燕号\t95"))
        self.assertIn("第 2 行原文 2 格，译文 1 格。", table_problems("a\t1\nb\t2", "甲\t1\n乙 2"))
        self.assertIn("[[注:U0009]] 原文在第 1 行第 1 格，译文在第 2 行第 1 格。", table_problems("a[[注:U0009]]\t1\nb\t2", "甲\t1\n乙[[注:U0009]]\t2"))
        self.assertEqual(table_problems("Corn\t1,200\nRye\t3.5", "玉米\t1200\n黑麦\t3.5"), "")


class CopyeditAnswerTest(unittest.TestCase):
    NAME = {"segment_id": "U1", "source": "Swan", "scope": "", "source_quote": "the Swan", "quote": "天鹅", "why": "是船"}

    def check(self, reply: dict | str, wanted: bool = True):
        return PROCESS_REGISTRY.validate_response("copyedit", reply if isinstance(reply, str) else json.dumps(reply), [WorkUnit("U1", {})],
                                                  step_context={"name_doubts_wanted": True} if wanted else {})

    def test_two_lists_both_may_be_empty_and_neither_is_guessed(self) -> None:
        good = self.check({"doubts": [], "name_doubts": [self.NAME]})
        self.assertEqual((good.is_complete_format, good.findings), (True, [
            {"kind": "译名疑问", "issue": "是船", "segment_id": "U1", "source": "Swan", "scope": "", "source_quote": "the Swan", "quote": "天鹅"}]))
        self.assertTrue(self.check({"doubts": [], "name_doubts": []}).is_complete_format)
        self.assertTrue(self.check({"doubts": []}).is_complete_format)  # 先前收下的回件没有这一列
        for name, bad in {"空件": "", "半截": '{"doubts": [', "少了疑问那一列": {"name_doubts": []}, "多一列": {"doubts": [], "x": []}, "不是列表": {"doubts": [], "name_doubts": {}},
                          "没有原文作证": {"doubts": [], "name_doubts": [{**self.NAME, "source_quote": " "}]},
                          "别批的段": {"doubts": [], "name_doubts": [{**self.NAME, "segment_id": "U9"}]}}.items():
            with self.subTest(name):
                self.assertFalse(self.check(bad).is_complete_format)

    def test_not_asked_for_is_not_taken(self) -> None:
        got = self.check({"doubts": [], "name_doubts": [self.NAME]}, wanted=False)
        self.assertEqual((got.is_complete_format, got.findings), (True, []))


class GroupedReviewAnswerTest(unittest.TestCase):
    """两组合在一张上问：各组各答，跨组的、改到别组段上的不收，别的照收。"""

    GROUPS = [{"batch": "U1", "doubt_ids": ["Q1", "Q2"], "segment_ids": ["U1"]}, {"batch": "U5", "doubt_ids": ["Q3"], "segment_ids": ["U5"]}]

    def check(self, *decisions: dict) -> tuple[bool, list[str], list[str]]:
        units = [WorkUnit(q, {"segment_id": sid, "issue": "x"}) for q, sid in (("Q1", "U1"), ("Q2", "U1"), ("Q3", "U5"))]
        got = PROCESS_REGISTRY.validate_response("translation_review", json.dumps({"decisions": decisions}), units, step_context={
            "groups": self.GROUPS, "segments": [{"segment_id": s, "source_text": "s", "translation": "t"} for s in ("U1", "U5")]})
        return got.is_complete_format, got.covered_unit_ids, got.missing_unit_ids

    def test_answers(self) -> None:
        both = {"doubt_ids": ["Q1", "Q2"], "action": "维持"}
        third = {"doubt_ids": ["Q3"], "action": "改字", "segment_id": "U5", "quote": "t", "replacement": "u"}
        self.assertEqual(self.check(both, third), (True, ["Q1", "Q2", "Q3"], []))
        self.assertEqual(self.check(both), (False, ["Q1", "Q2"], ["Q3"]))
        self.assertEqual(self.check({"doubt_ids": ["Q1", "Q3"], "action": "维持"}, {"doubt_ids": ["Q2"], "action": "维持"}), (False, ["Q2"], ["Q1", "Q3"]))
        self.assertEqual(self.check(both, {**third, "segment_id": "U1"}), (False, ["Q1", "Q2"], ["Q3"]))
        self.assertEqual(self.check(both, third, {"doubt_ids": ["Q3"], "action": "维持"}), (False, ["Q1", "Q2"], ["Q3"]))  # 两说不以末件胜


if __name__ == "__main__":
    unittest.main()
