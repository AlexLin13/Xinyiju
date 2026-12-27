"""全书通读和分章：短书一次读完、长书照章分份，两列分开交，疑问只办一趟就了结。

用海港小书从业务入口走；第二章把“堂弟”译成“表哥”，单看哪一章都看不出。派出去什么以书外实收为准。
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from tests.h_books import CONFIG, unittest
from tests.test_translate.test_names import Broken, NamesCase
from xinyiju import e_state, quote
from xinyiju.config import FoundationConfig
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_apply import records_of
from xinyiju.e_batch import plan_batches, plan_reading, reading_order
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

PILOT = "The pilot, his cousin"


class ReadCase(NamesCase):
    def read_answers(self, *doubts: tuple[str, str], reviews: dict[str, dict] | None = None, candidates: list | None = None) -> dict:
        """通读只交这几条疑问（引文，哪里不对）；复看照给的办，没给的维持。"""
        data = self.answers()
        data["通读"] = {"doubts": [{"quote": q, "issue": i} for q, i in doubts], "candidates": candidates or []}
        data["译文复看"] += [{"quote": q, **(reviews or {}).get(q, {"action": "维持"})} for q, _ in doubts]
        return data

    def late(self) -> list[str]:
        """通读起派出去的单，只留种类。"""
        return [o.split("_")[0] for o in self.sent_now() if o.split("_")[0] in ("rd", "tv3", "rt2", "ce3", "tv4")]


class TestReading(ReadCase):
    def test_two_lists_and_a_contradiction_across_chapters(self) -> None:
        self.opened()
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertEqual(self.late(), ["rd", "tv3"])  # 短书一份读完；改几个字的不再派人查
        self.assertEqual(self.text(PILOT), "头一个赶到海滩的，是他当引水员的堂弟。")

        # 只给排好的译文和说明：没有原文、书情、译名表，收在书末的也不在里面；原注跟在它那一段后面
        sheet, = self.requests("read_through")
        context = sheet["step_context"]
        self.assertEqual(set(context), {"reading_segments", "part_note", "notes_wanted"})
        self.assertIn("只有这一份", context["part_note"])
        whole = json.dumps(sheet, ensure_ascii=False)
        self.assertFalse([w for w in ("Rowe", "Aldenbrook", "韦尔", "glossary", "version") if w in whole])
        order = [s["segment_id"] for s in context["reading_segments"]]
        self.assertEqual(order[order.index(self.seg("CHAPTER I.")) + 1], self.seg("The light was first lit"))
        self.assertTrue(all(set(s) == {"segment_id", "role", "translation"} for s in context["reading_segments"]))

        # 注释候选照全书次序，一样困难两章各提一次的都留着
        found = e_state.note_candidates(self.store, read_snapshot(self.store))
        self.assertEqual([(c["candidate_id"], c["segment_id"], c["quote"], c["part"]) for c in found[:4]], [
            ("K0001", self.seg("Captain Rowe"), "谁也不信那盏灯能一直点着", "T01"), ("K0002", self.seg("He kept it"), "他守了三十年", "T01"),
            ("K0003", self.seg("He kept it"), "凡有船经过都记下来。", "T01"), ("K0004", self.seg("On the night"), "三月四日夜里", "T01")])
        self.assertEqual(len(found), 7)
        self.assertIn("原注", found[1]["covered"])
        self.assertEqual(set(found[0]), {"candidate_id", "segment_id", "quote", "stuck", "misread", "covered", "part", "no", "translation_version_id"})

    def test_without_notes_it_still_reads_but_asks_for_doubts_only(self) -> None:
        self.opened(notes=False)
        real = type(self.fake.book)._read_through

        def chatty(book, request, ctx):  # 说了不要还是交来的候选，不收
            return {**real(book, request, ctx), "candidates": [{
                "segment_id": ctx["reading_segments"][0]["segment_id"], "quote": "", "stuck": "多嘴", "misread": "", "covered": ""}]}

        with mock.patch.object(type(self.fake.book), "_read_through", chatty):
            self.translate()
        self.assertIs(self.requests("read_through")[0]["step_context"]["notes_wanted"], False)
        self.assertEqual(self.late(), ["rd", "tv3"])
        self.assertEqual(e_state.note_candidates(self.store, read_snapshot(self.store)), [])

    def test_same_place_is_asked_together_and_conflicting_advice_lands_nowhere(self) -> None:
        """断件和补交各提一次同一处，合成一组问；复看两条改法撞在一起，两条都不落，记没校完。"""
        self.opened()
        sid, answers = self.seg(PILOT), []

        def broken_then_good(book, request, ctx):
            row = {"segment_id": sid, "quote": "表哥", "issue": f"第 {len(answers) + 1} 次说"}
            answers.append(row)
            doubts = [row, {"segment_id": sid, "quote": "赶到海滩", "issue": "也看看"}] if len(answers) == 1 else [row]
            return {"doubts": doubts + ([{"segment_id": "U9999", "quote": "", "issue": "别处的"}] if len(answers) == 1 else []), "candidates": []}

        def review(book, request, ctx):
            if request.round_no != e_state.ROUNDS[e_state.READ_REVIEW]:
                return real(book, request, ctx)
            asked.extend(u.payload["quote"] for u in request.units)
            a, b, c = (u.unit_id for u in request.units)
            return {"decisions": [{"doubt_ids": [a], "action": "改字", "segment_id": sid, "quote": "表哥", "replacement": "堂弟"},
                                  {"doubt_ids": [b], "action": "改字", "segment_id": sid, "quote": "引水员的表哥", "replacement": "引水人"},
                                  {"doubt_ids": [c], "action": "维持"}]}

        asked: list[str] = []
        real = type(self.fake.book)._translation_review
        with mock.patch.multiple(type(self.fake.book), _read_through=broken_then_good, _translation_review=review):
            states = self.translate()
        self.assertEqual(asked, ["表哥", "表哥", "赶到海滩"])
        self.assertEqual(self.late(), ["rd", "rd", "tv3"])
        self.assertEqual((states[sid].state, self.text(PILOT)), ("没校完", "头一个赶到海滩的，是他当引水员的表哥。"))
        self.assertEqual([r["status"] for r in records_of(self.store, next(o for o in self.sent_now() if o.startswith("tv3")))],
                         ["没落上", "没落上", "维持"])


class TestTitles(ReadCase):
    def test_a_title_is_changed_together_with_the_name_table(self) -> None:
        self.opened()
        self.read_answers(("沉船", "这一章讲的是触礁"), reviews={"沉船": {"action": "改字", "replacement": "触礁"}})
        sid = self.seg("CHAPTER II.")
        states = self.translate()
        row = next(t for t in quote.table(self.store)["titles"] if t["segment_id"] == sid)
        self.assertEqual((row["text"], row["by"], self.text("CHAPTER II."), states[sid].state),
                         ("第二章　触礁", "定名", "第二章　触礁", "译成"))
        self.assertEqual(e_state.chapters(self.store, read_snapshot(self.store))[2]["title"], "第二章　触礁")

    def test_a_doubt_about_words_the_reader_has_replaced_is_void(self) -> None:
        """复看还在外面，读者自己改了那个题名：回来的改法对的是旧稿，只留记录，不落笔，也不算没校完。"""
        self.opened()
        self.read_answers(("沉船", "这一章讲的是触礁"), reviews={"沉船": {"action": "改字", "replacement": "触礁"}})
        sid = self.seg("CHAPTER II.")
        self.stop_after("tv3_")
        quote.set_names(self.store, titles={sid: "燕子号失事"})
        self.reopen()
        self.read_answers(("沉船", "这一章讲的是触礁"), reviews={"沉船": {"action": "改字", "replacement": "触礁"}})
        states = self.translate()
        record, = records_of(self.store, next(o for o in self.sent_now() if o.startswith("tv3")))
        self.assertEqual((record["status"], record["after_version_id"], record["segment_id"]), ("已失效", None, sid))
        self.assertEqual((self.text("CHAPTER II."), states[sid].state), ("燕子号失事", "译成"))


class TestLongBook(ReadCase):
    def split(self) -> None:
        """一份装得下任何一章、装不下两章：题名页、第一章、第二章各一份。"""
        self.disp.config = replace(CONFIG, read_through_chars=170)

    def test_parts_follow_chapters_and_one_failed_part_says_so(self) -> None:
        self.opened()
        self.split()
        real = type(self.fake.book)._read_through

        def fails(book, request, ctx):
            return "读不成" if request.units[0].unit_id == "T02" else real(book, request, ctx)

        with mock.patch.object(type(self.fake.book), "_read_through", fails):
            states = self.translate()
        sheets = {r["units"][0]["unit_id"]: r["step_context"] for r in self.requests("read_through")}
        self.assertEqual(sorted(sheets), ["T01", "T02", "T03"])
        leads = [sheets[t]["reading_segments"][0]["segment_id"] for t in sorted(sheets)]
        self.assertEqual(leads, [self.seg("THE HARBOUR"), self.seg("CHAPTER I."), self.seg("CHAPTER II.")])
        self.assertIn("第 2 份", sheets["T02"]["part_note"])
        self.assertIn("前面的和后面的没有给你", sheets["T02"]["part_note"])
        # 只看得到第二章，拿不准“表哥”，先在本书译文里查一次，第二步才交；查得到的只有译文，整段给，自己这一份里的不重给
        self.assertEqual([o for o in self.sent_now() if o.startswith("rd_")], ["rd_T01", "rd_T02", "rd_T02", "rd_T03", "rd_T03"])
        self.assertEqual([c["title"] for c in sheets["T01"]["chapters"]], ["海港书", "第一章　守灯人", "第二章　沉船"])
        looked = sheets["T03"]["looked_up"]
        self.assertEqual([m["segment_id"] for m in looked], [self.seg("That winter")])
        self.assertIn("堂弟罗引水", looked[0]["text"])
        self.assertFalse([w for w in ("Rowe", "pilot", "glossary") if w in json.dumps(sheets["T03"], ensure_ascii=False)])
        self.assertEqual((self.late().count("tv3"), self.text(PILOT)), (1, "头一个赶到海滩的，是他当引水员的堂弟。"))
        unread = {s["segment_id"] for s in sheets["T02"]["reading_segments"]}
        self.assertEqual({sid for sid, s in states.items() if s.state == "没校完"}, unread)
        self.assertEqual({r for sid in unread for r in states[sid].reasons}, {"通读没有办成"})
        self.assertEqual({c["part"] for c in e_state.note_candidates(self.store, read_snapshot(self.store))}, {"T03"})


class TestLookingElsewhere(ReadCase):
    def test_killed_after_asking_goes_on_with_what_was_asked(self) -> None:
        """说完要查什么、还没给就关掉：重开照原话查了接着办，不从头再读一遍。给不了的写明为什么。"""
        self.opened()
        self.disp.config = replace(CONFIG, read_through_chars=170)
        self.answers()["通读"]["先查"][0]["找"] = ["引水", "没有这个词", "罗" * 201]
        with mock.patch.object(self.disp, "supply_step_materials", side_effect=Broken), self.assertRaises(Broken):
            self.go()
        self.reopen()
        self.disp.config = replace(CONFIG, read_through_chars=170)
        self.translate()
        self.assertEqual(self.sent_now().count("rd_T03"), 2)
        last = [r for r in self.requests("read_through") if r["units"][0]["unit_id"] == "T03"][-1]["step_context"]
        self.assertEqual(len(last["looked_up"]), 1)
        self.assertEqual([("别的章的译文里没有这个词" in x, "查不了" in x) for x in last["not_given"]], [(True, False), (False, True)])
        self.assertIn("堂弟", self.text(PILOT))

    def test_what_may_be_asked(self) -> None:
        """短书没有可查的；要查和交件不能两样都填；第二步不能再查；先前只有两列的回件照样收。"""
        short = {"notes_wanted": True, "reading_segments": [{"segment_id": "U1"}]}
        long = {**short, "chapters": [{"lead": "U1", "last": "U9", "title": ""}]}
        doubt = {"segment_id": "U1", "quote": "", "issue": "不通"}

        def got(answer: dict, context: dict, step: int = 1):
            r = PROCESS_REGISTRY.validate_response("read_through", json.dumps({"doubts": [], "candidates": [], **answer}), [WorkUnit("T01")],
                                                   step_no=step, step_context=context)
            return r.is_complete_format, r.is_intermediate_step, len(r.findings)

        ask, nothing = {"find_words": ["罗"], "read_segments": []}, {"find_words": [], "read_segments": []}
        self.assertEqual(got(ask, long), (True, True, 0))
        self.assertEqual(got({**nothing, "doubts": [doubt]}, long), (True, False, 1))
        self.assertEqual(got({"doubts": [doubt]}, short), (True, False, 1))
        self.assertEqual(got(ask, short)[:2], (False, False))
        self.assertEqual(got({**ask, "doubts": [doubt]}, long)[:2], (False, False))
        self.assertEqual(got({"find_words": [""], "read_segments": []}, long)[:2], (False, False))
        self.assertEqual(got(ask, long, 2)[:2], (False, False))
        self.assertEqual(got({"doubts": [doubt]}, long, 2), (True, False, 1))


class TestQuoteOptions(NamesCase):
    def test_four_ways_to_ask_and_the_old_code_dies(self) -> None:
        both = self.at_quote(gaps="照做")
        costs = {}
        for notes in (True, False):
            for guide in (True, False):
                offer = quote.make_quote(self.store, gaps="照做", notes=notes, guide=guide)
                counts = offer["estimate"]["件数"]
                costs[notes, guide] = offer["estimate"]["预计"]
                self.assertEqual(("写注" in counts, "写导读" in counts, "注释导读复审" in counts), (notes, guide, notes or guide))
                self.assertGreater(counts["通读"], 0)
                self.assertEqual((offer["options"]["AI 注"]["on"], offer["options"]["导读"]["on"]), (notes, guide))
        self.assertEqual(both["options"]["AI 注"]["预计"], costs[True, True] - costs[False, True])
        self.assertEqual(both["options"]["导读"]["预计"], costs[True, True] - costs[True, False])
        for asked in ({"notes": False}, {"guide": False}, {"keep_missing": False}):
            with self.subTest(asked=asked), self.assertRaises(quote.cm.StaleConfirmation):
                quote.accept_quote(self.store, both["token"], gaps="照做", **asked)

    def test_what_is_chosen_is_kept_and_keep_missing_covers_all_four_kinds(self) -> None:
        missing = {k: [] for k in ("没抄出来", "没对校", "没译成", "没校完")}
        one = (("没抄出来", {"page_id": "p1"}), ("没译成", {"segment_id": "U1"}), ("没校完", {"segment_id": "U1"}), ("没对校", {"page_id": "p1"}))
        for asked, asks in (({}, False), ({"keep_missing": False, "gaps": None}, True)):  # 默认照实标出；选了交书前问的四种都问
            with self.subTest(asked=asked):
                self.setUp()
                self.opened(guide=False, **asked)
                self.assertEqual(quote.cm.late_choices(self.store), {"AI 注": True, "导读": False})
                self.assertFalse(quote.cm.still_to_ask(self.store, missing))
                for kind, item in one:
                    self.assertIs(quote.cm.still_to_ask(self.store, {**missing, kind: [item]}), asks, kind)


class TestChapters(unittest.TestCase):
    """章界照通书认定的题名，拆过并过的照来源认；报价和真分批用的是同一个函数。"""

    @staticmethod
    def book(roles: str, *, chapters: list[str] | None, seen: list[str] | None = None, parents: dict | None = None):
        ids = [f"U{i}" for i in range(1, len(roles) + 1)]
        names = {"题": "标题", "文": "正文", "注": "原注"}
        segments = [{"segment_id": s, "role": names[r], "text": "x", "note_no": "", "belongs_to": [], "pages": ["p1"]}
                    for s, r in zip(ids, roles)]
        content = {"parts": []} if chapters is None else {"parts": [], "chapters": chapters}
        overview = SimpleNamespace(content=content, basis_versions={"adopted_artifacts": [
            {"artifact_kind": "segment_order", "artifact_id": "book", "version_id": 9}]})
        store = SimpleNamespace(
            get_adopted_artifact=lambda *_, **__: overview,
            get_artifact_by_version_id=lambda _: SimpleNamespace(content={"segment_ids": seen or ids}),
            list_adopted_artifacts=lambda **_: {s: SimpleNamespace(content={"derived_from": (parents or {}).get(s, [])}) for s in [*ids, *(parents or {})]})
        return store, {"pages": [{"page_id": "p1"}], "pending_pages": [], "segments": segments}

    def starts(self, *args, **kwargs) -> list[str]:
        return e_state.chapter_starts(*self.book(*args, **kwargs))

    def test_only_chapter_titles_break(self) -> None:
        self.assertEqual(self.starts("题文题文题文", chapters=["U1", "U5"]), ["U1", "U5"])
        self.assertEqual(self.starts("题文题文题文", chapters=None), ["U1", "U3", "U5"])  # 旧通书没有这一项，照从前逢标题断
        self.assertEqual(self.starts("题文题文", chapters=["U9"], parents={"U3": ["U8"], "U8": ["U9"]}), ["U3"])  # 起章的题名并过两回
        self.assertEqual(self.starts("题文题文", chapters=["U1"], seen=["U1", "U2", "U4"]), ["U1", "U3"])  # 通书以后补抄来的题名
        self.assertEqual(self.starts("题文", chapters=[]), [])

    def test_a_small_heading_stays_in_the_batch(self) -> None:
        store, snapshot = self.book("题文题文题文", chapters=["U1", "U5"])
        batches = plan_batches(snapshot, FoundationConfig(), breaks=e_state.batch_breaks(store, snapshot, ()))
        self.assertEqual([b.segment_ids for b in batches], [("U1", "U2", "U3", "U4"), ("U5", "U6")])

    def test_notes_are_read_right_after_their_paragraph(self) -> None:
        _, snapshot = self.book("文文注注注", chapters=[])
        snapshot["segments"][0]["text"] = "甲[[注:U4]]"
        snapshot["segments"][3]["text"] = "注里还有注[[注:U3]]"
        self.assertEqual(reading_order(snapshot), ["U1", "U4", "U3", "U2", "U5"])  # U5 没有归属，留在原处

    def test_reading_parts_never_cut_a_chapter(self) -> None:
        sizes = {"a": 4, "b": 4, "c": 9, "d": 30, "e": 1}
        self.assertEqual(plan_reading([["a"], ["b"], ["c"], ["d"], ["e"]], sizes, 10), [["a", "b"], ["c"], ["d"], ["e"]])
        self.assertEqual(plan_reading([["a", "b"], ["c"]], sizes, 100), [["a", "b", "c"]])
        self.assertEqual(plan_reading([[]], sizes, 10), [])

    def test_chapters_must_be_titles_in_order(self) -> None:
        context = {"draft_segments": [{"segment_id": s, "role": r} for s, r in (("U1", "标题"), ("U2", "正文"), ("U3", "标题"))], "book_pages": []}

        def ok(chapters) -> bool:
            answer = {"parts": [{"first": "U1", "last": "U3", "use": "阅读内容", "name": "全书"}], "chapters": chapters, "links": [], "notes": [], "doubts": []}
            return PROCESS_REGISTRY.validate_response("overview", json.dumps(answer), [WorkUnit("book")], step_context=context).is_complete_format

        self.assertEqual([ok(x) for x in (["U1", "U3"], [], ["U2"], ["U3", "U1"], ["U1", "U1"], ["U9"], "U1")],
                         [True, True, False, False, False, False, False])


if __name__ == "__main__":
    unittest.main()
