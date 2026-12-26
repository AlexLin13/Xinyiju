"""通书交出的题名层级：哪些不收，收下以后目录怎样排，底本改过以后怎样跟。预期全部手写。

真题名一段只有题名；“段首兼题名”是正文段开头印着题名、后面接着话的，题名进目录，整段照译。
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from xinyiju import e_state
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

# 两卷各有一个同名的“CHAPTER I.”；U7 段首兼着题名；U9 是出版页的题名
SEGMENTS = [("U1", "标题", "THE SEA AND ITS ROADS"), ("U2", "标题", "VOLUME I."), ("U3", "标题", "CHAPTER I."), ("U4", "正文", "The tide turned."),
            ("U5", "标题", "VOLUME II."), ("U6", "标题", "CHAPTER I."), ("U7", "正文", "Of the Tides.—They were not high."),
            ("U8", "正文", "After."), ("U9", "标题", "BOOKS PRINTED FOR T. VALE")]
TREE = [("U3", "U2", ""), ("U6", "U5", ""), ("U7", "U6", "Of the Tides.—")]


def rows(*given: tuple[str, str, str]) -> list[dict[str, str]]:
    return [{"segment_id": s, "parent": p, "text": t, "evidence": "原书目录这样列"} for s, p, t in given]


def overview(**changed) -> dict:
    return {"parts": [{"first": "U1", "last": "U9", "use": "阅读内容", "name": "全书"}], "chapters": ["U3", "U6"],
            "outline": rows(*TREE), "links": [], "notes": [], "doubts": [], **changed}


def answer(**changed):
    context = {"draft_segments": [{"segment_id": s, "role": r, "text": t} for s, r, t in SEGMENTS], "book_pages": []}
    return PROCESS_REGISTRY.validate_response("overview", json.dumps(overview(**changed)), [WorkUnit("book")], step_context=context)


class TestWhatTheOverviewMaySay(unittest.TestCase):
    def test_a_tree_with_the_same_name_twice_is_taken(self) -> None:
        self.assertEqual(answer().format_errors, [])
        self.assertTrue(answer(chapters=["U3", "U6", "U7"]).is_complete_format)  # 段首兼着的题名也可以起一章
        self.assertTrue(answer(outline=[]).is_complete_format)

    def test_a_reply_without_the_field_says_nothing_about_levels(self) -> None:
        said = overview()
        del said["outline"]
        got = PROCESS_REGISTRY.validate_response("overview", json.dumps(said), [WorkUnit("book")], step_context={
            "draft_segments": [{"segment_id": s, "role": r, "text": t} for s, r, t in SEGMENTS], "book_pages": []})
        self.assertEqual((got.is_complete_format, got.valid_items["book"]["outline"]), (True, []))

    def test_what_cannot_be_a_table_of_contents_is_refused(self) -> None:
        for name, given, words in (
                ("绕成一圈", rows(("U2", "U3", ""), ("U3", "U2", "")), "绕成一圈"),
                ("自己是自己的上一级", rows(("U3", "U3", "")), "绕成一圈"),
                ("上一级排在后面", rows(("U3", "U5", "")), "绕成一圈"),
                ("上一级不是题名", rows(("U5", "U4", "")), "不是题名"),
                ("上一级这次没给", rows(("U5", "U99", "")), "不是题名"),
                ("中间另起了一卷", rows(("U5", "", ""), ("U6", "U2", "")), "已经另起"),
                ("次序颠倒", rows(("U6", "U5", ""), ("U3", "U2", "")), "次序"),
                ("一个题名两条", rows(("U3", "U2", ""), ("U3", "", "")), "只写一条"),
                ("段号这次没给", rows(("U99", "", "")), "没给的段号"),
                ("题名不是段首的原字", rows(("U7", "U6", "Of the Tides, —")), "原字"),
                ("题名取在段中间", rows(("U7", "U6", "They were")), "原字"),
                ("正文段没写题名是哪几个字", rows(("U7", "U6", "")), "照抄"),
                ("没有写凭什么", [{**rows(("U3", "U2", ""))[0], "evidence": " "}], "非空"),
                ("少一个字段", [{"segment_id": "U3", "parent": "U2", "text": ""}], "正好有字段")):
            with self.subTest(name):
                got = answer(outline=given, chapters=["U3"])
                self.assertFalse(got.is_complete_format)
                self.assertIn(words, "；".join(got.format_errors))
        self.assertFalse(answer(outline=[], chapters=["U3", "U7"]).is_complete_format)  # 没说兼着题名的正文段不能起章


def store_of(segments, *, said=None, names=(), titles=(), translated=None, seen=None, parents=None, old_text=None):
    """只有目录要读的那几样；段的旧字放在版本号 100 起。"""
    seen = seen or [s for s, *_ in SEGMENTS]
    old = {i + 100: SimpleNamespace(content={"text": t}) for i, (_, _, t) in enumerate(SEGMENTS)}
    old |= {9: SimpleNamespace(content={"segment_ids": seen})}
    basis = [{"artifact_kind": "segment_order", "artifact_id": "book", "version_id": 9},
             *({"artifact_kind": "segment", "artifact_id": s, "version_id": i + 100} for i, (s, *_) in enumerate(SEGMENTS))]
    adopted = {("overview", "book"): SimpleNamespace(content=overview() if said is None else said, basis_versions={"adopted_artifacts": basis}),
               ("name_table", "book"): SimpleNamespace(content={
                   "titles": [{"segment_id": s, "text": t} for s, t in titles],
                   "names": [{"source": s, "translation": t, "scope": scope} for s, t, scope in names]}),
               **{("translation", s): SimpleNamespace(content={"translation": t}) for s, t in (translated or {}).items()}}
    derived = {s: (parents or {}).get(s, []) for s in [*(s for s, *_ in segments), *(parents or {})]}
    store = SimpleNamespace(
        get_adopted_artifact=lambda i, *, artifact_kind: adopted.get((artifact_kind, i)),
        get_artifact_by_version_id=old.get,
        list_adopted_artifacts=lambda **_: {s: SimpleNamespace(content={"derived_from": x}) for s, x in derived.items()})
    return store, {"segments": [{"segment_id": s, "role": r, "text": t} for s, r, t in segments]}


def shape(store, snapshot) -> list[tuple]:
    return [(n["segment_id"], n["parent"], n["level"], n["whole"], n["kind"]) for n in e_state.outline(store, snapshot)]


FULL = [("U1", "", 0, True, "题名"), ("U2", "", 0, True, "起章"), ("U3", "U2", 1, True, "起章"), ("U5", "", 0, True, "起章"),
        ("U6", "U5", 1, True, "起章"), ("U7", "U6", 2, False, "题名"), ("U9", "", 0, True, "题名")]


class TestOneOutline(unittest.TestCase):
    def test_every_title_once_in_book_order(self) -> None:
        store, snapshot = store_of(SEGMENTS, titles=[("U1", "海与海路"), ("U5", "第二卷[[注:U8]]")], translated={"U3": "第一章　启航", "U6": "第一章　归航"},
                                   names=[("Of the Tides.—", "论潮汐", e_state.HEADING), ("Of the Tides.—", "潮汐", "别的意思")])
        self.assertEqual(shape(store, snapshot), FULL)
        self.assertEqual([(n["text"], n["source_text"]) for n in e_state.outline(store, snapshot)], [
            ("海与海路", "THE SEA AND ITS ROADS"), ("", "VOLUME I."), ("第一章　启航", "CHAPTER I."), ("第二卷", "VOLUME II."),
            ("第一章　归航", "CHAPTER I."), ("论潮汐", "Of the Tides.—"), ("", "BOOKS PRINTED FOR T. VALE")])

    def test_a_volume_title_starts_its_own_part(self) -> None:
        """通书只说两章各从题名起；卷的题名不能留在前一章的末尾。"""
        store, snapshot = store_of(SEGMENTS, translated={"U3": "启航", "U5": "第二卷", "U6": "归航"})
        self.assertEqual(e_state.chapter_starts(store, snapshot), ["U2", "U3", "U5", "U6"])
        self.assertEqual([(c["title"], c["segment_ids"]) for c in self.chapters(store, snapshot)], [
            ("", ["U1"]), ("", ["U2"]), ("启航", ["U3", "U4"]), ("第二卷", ["U5"]), ("第二卷 › 归航", ["U6", "U7", "U8", "U9"])])

    def chapters(self, store, snapshot):
        with mock.patch.object(e_state.commission, "set_aside", lambda _: frozenset()):
            return e_state.chapters(store, snapshot)

    def test_no_evidence_means_flat_and_old_books_stay_as_they_were(self) -> None:
        for said in (overview(outline=[]), {k: v for k, v in overview().items() if k != "outline"}):
            store, snapshot = store_of(SEGMENTS, said=said)
            self.assertEqual({(n["parent"], n["level"], n["whole"]) for n in e_state.outline(store, snapshot)}, {("", 0, True)})
            self.assertEqual([n["segment_id"] for n in e_state.outline(store, snapshot)], ["U1", "U2", "U3", "U5", "U6", "U9"])
            self.assertEqual(e_state.chapter_starts(store, snapshot), ["U3", "U6"])

    def test_the_draft_changed_after_the_overview(self) -> None:
        def swap(sid, *instead):
            return [x for s in SEGMENTS for x in (instead if s[0] == sid else (s,))]

        # 对校改了题名里的一个字、后面正文的一个字：题名照改过的取
        fixed = swap("U7", ("U7", "正文", "Of the Tydes.—They were not low."))
        self.assertEqual(e_state.outline(*store_of(fixed))[5]["source_text"], "Of the Tydes.—")
        # 题名和正文之间认不出界线了：不猜，那一项不列，正文一个字不少
        gone = swap("U7", ("U7", "正文", "Quite another beginning here."))
        self.assertEqual(shape(*store_of(gone)), [x for x in FULL if x[0] != "U7"])
        # 卷的题名并过一回，换了号：下一级照来源跟过去
        merged = swap("U5", ("U12", "标题", "VOLUME II. HOMEWARD."))
        self.assertEqual(shape(*store_of(merged, parents={"U12": ["U5", "U11"]}))[3:5], [("U12", "", 0, True, "起章"), ("U6", "U12", 1, True, "起章")])
        # 上一级删掉了：不留孤儿，平列
        lost = swap("U5")
        self.assertEqual(shape(*store_of(lost))[3:5], [("U6", "", 0, True, "起章"), ("U7", "U6", 1, False, "题名")])
        # 后补进来的题名夹在第一卷里头，当新的一章，仍在第一卷下面
        added = [*SEGMENTS[:2], ("U20", "标题", "CHAPTER Ia."), *SEGMENTS[2:]]
        self.assertEqual(shape(*store_of(added))[2:4], [("U20", "U2", 1, True, "起章"), ("U3", "U2", 1, True, "起章")])

    def test_a_title_segment_with_body_in_it_is_not_all_title(self) -> None:
        """标成标题的一段里连着正文：题名只取前面几个字，whole 为假，整段不当题名收掉。剩一个句点的仍是整段题名。"""
        mixed = [("U1", "标题", "CHAPTER I. The sea was calm."), ("U2", "标题", "CHAPTER II.")]
        store, snapshot = store_of(mixed, said=overview(chapters=["U1"], outline=rows(("U1", "", "CHAPTER I."), ("U2", "", "CHAPTER II"))))
        self.assertEqual(shape(store, snapshot), [("U1", "", 0, False, "起章"), ("U2", "", 0, True, "题名")])


if __name__ == "__main__":
    unittest.main()
