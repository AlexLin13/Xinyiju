"""本书检索：哪些写法差异不计较，命中落在哪一段哪几页哪个锚点，两本书和两版稿子绝不混着给。

预期都是照 s_shelf_books 里那两本三页的书手列的。独有的检错：同名同段号的两本书、同一本的旧网页和现稿。
"""

from __future__ import annotations

import re
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from tests.s_shelf_books import PutShelf
from xinyiju import d_draft as d
from xinyiju import edition, search
from xinyiju.find import lookup_for_model
from xinyiju.storage import BookStore
from xinyiju.workbench import Refused


class TestTwoBooks(unittest.TestCase):
    def setUp(self) -> None:
        self.shelf = PutShelf(self)

    def test_each_book_answers_only_for_itself(self) -> None:
        for mine, other in (("甲", "乙"), ("乙", "甲")):
            for words, segment in ({"甲": [("琉璃", "译文"), ("zephyr", "原文")], "乙": [("玳瑁", "译文"), ("quagga", "原文")]}[mine]):
                self.assertEqual(self.shelf.found(mine, words), [(segment, "U0006", words, [3], "s-6")])
                self.assertEqual(self.shelf.found(other, words), [])

    def test_the_revise_page_finds_segments_by_words(self) -> None:
        for words in ("琉璃", "zephyr"):  # 译文里的、原文里的
            got = self.shelf.ask("revise_book", "甲", words=words)
            self.assertEqual(([s["id"] for s in got["segments"]], got["total"]), (["U0006"], 1))

    def test_a_paragraph_over_two_pages_lists_both(self) -> None:
        got = self.shelf.ask("search", "甲", words="鹦鹉老路")["hits"][0]
        self.assertEqual((got["segment_id"], got["pages"], got["place"], got["printed_on"]), ("U0003", [1, 2], "原书第 1、2 页", []))
        self.assertEqual((got["before"], got["after"]), ("〔假译〕", "在磨坊旁边折向南去〔注 a〕。"))
        got = self.shelf.ask("search", "甲", words="mill", kinds=["原文"])["hits"][0]
        self.assertEqual((got["pages"], got["printed_on"]), ([1, 2], [2]))  # 段跨两页，这几个字印在第 2 页
        shown = "The old road turns south 〔注 a〕 by the mill."
        self.assertEqual(shown[slice(*got["at"])], "mill")
        with self.shelf.reading("甲") as store:
            raw = store.get_artifact_by_version_id(got["version_id"]).content["text"]
        self.assertEqual(raw[slice(*got["raw"])], "mill")
        self.assertEqual(self.shelf.ask("search", "甲", words="road turns")["hits"][0]["printed_on"], [1, 2])

    def test_wildcards_mean_only_themselves(self) -> None:
        for words in ("100%_x", "_", "*", "a?", "[sic]"):
            with self.subTest(words=words):
                self.assertEqual({h[1] for h in self.shelf.found("甲", words)}, {"U0006"})
                self.assertEqual(self.shelf.found("乙", words), [])

    def test_anchor_is_where_the_page_really_puts_it(self) -> None:
        hit = self.shelf.ask("search", "甲", words="琉璃", version="v0001")["hits"][0]
        html = (self.shelf.root / "甲" / "web" / hit["web_version"] / "index.html").read_text(encoding="utf-8")
        block = re.search(rf'<section class="seg" id="{hit["anchor"]}" data-seg="(U\d+)"[^>]*>(.*?)</section>', html, re.S)
        self.assertEqual(block[1], hit["segment_id"])
        self.assertIn("琉璃", block[2])

    def test_batches_add_up_and_refuse_a_changed_book(self) -> None:
        whole = self.shelf.found("甲", "假译", limit=100)
        self.assertEqual([h[:2] for h in whole], [("题名", "U0001"), ("译文", "U0002"), ("译文", "U0003"), ("译文", "U0004"),
                                                 ("原注", "U0005"), ("译文", "U0006")])
        got, after = [], None
        while True:
            batch = self.shelf.ask("search", "甲", words="假译", limit=4, after=after)
            self.assertEqual((batch["total"], batch["counts"]["译文"], batch["counts"]["题名"], batch["counts"]["原注"]), (6, 4, 1, 1))
            got += [(h["kind"], h["segment_id"], h["hit"], h["pages"], h["anchor"]) for h in batch["hits"]]
            if (after := batch["next"]) is None:
                break
            last = after
        self.assertEqual(got, whole)
        for bad in ({"words": "客栈"}, {"version": "v0001"}, {"kinds": ["译文"]}, {"book": "乙", "book_id": "book-yi"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "从头再查"):
                self.shelf.desk.ask({"what": "search", "book": "甲", "book_id": "book-jia", "words": "假译", "after": last, **bad})
        for bad in ({"words": ""}, {"words": "，" * 201}, {"words": None}, {"limit": 0}, {"limit": 10**6}, {"kinds": ["账目"]},
                    {"kinds": "译文"}, {"version": "v0009"}, {"version": "../v0001"}):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.shelf.desk.ask({"what": "search", "book": "甲", "book_id": "book-jia", "words": "假译", **bad})


class TestWhatCountsAsTooLong(unittest.TestCase):
    """空的和太长的各说各的；去掉前后空白再数，照 Unicode 的字数。单书、跨书、案例三处一样。"""

    def setUp(self) -> None:
        self.shelf = PutShelf(self)

    def ways(self):
        desk = self.shelf.desk
        return (("单书", lambda w: self.shelf.ask("search", "甲", words=w)), ("跨书", lambda w: desk.ask({"what": "find_everywhere", "words": w})),
                ("案例", lambda w: desk.ask({"what": "cases", "words": w})))

    def test_empty_and_too_long_are_two_things(self) -> None:
        for name, ask in self.ways():
            for words, says in ((" \u3000\n", "^请输入关键词"), ("客" * 201, "最多 200 个字，现在是 201 个"), ("  " + "\U00020000" * 201, "现在是 201 个")):
                with self.subTest(name, words=words[:4]), self.assertRaisesRegex(Refused, says):
                    ask(words)
        for name, ask in self.ways()[:2]:
            with self.subTest(name), self.assertRaisesRegex(Refused, "请输入关键词"):
                ask("")

    def test_spaces_around_do_not_count(self) -> None:
        for name, ask in self.ways():
            for words in ("  " + "客" * 199 + "\u3000 ", "\U00020000" * 200, " " + "\U00020000" * 200 + " "):
                with self.subTest(name, words=words[:4]):
                    ask(words)
        self.assertEqual([ask("  客栈\u3000")["words"] for _, ask in self.ways()[:2]], ["客栈", "客栈"])
        self.assertEqual(self.shelf.found("甲", " 琉璃 "), self.shelf.found("甲", "琉璃"))

    def test_what_the_model_is_told_never_changes(self) -> None:
        """模型那一路另有一句，会写进给它的调阅答复：原文、收哪些词都钉住，不跟着读者那一路改。"""
        got = lookup_for_model("guide", "译文", {"U0001": "灯塔守了三十年。"}, {"read_segments": [], "find_words": ["，" * 300, " ", " " + "灯" * 200, " 灯塔 "]}, most=12)
        self.assertEqual(got["looked_up"], [{"segment_id": "U0001", "text": "灯塔守了三十年。"}])
        self.assertEqual(got["not_given"], [f"“{'，' * 40}”：查不了，要写上找什么字，最多 200 个", "“ ”：查不了，要写上找什么字，最多 200 个",
                                            f"“ {'灯' * 39}”：查不了，要写上找什么字，最多 200 个"])


class TestVersions(unittest.TestCase):
    def test_an_old_page_is_searched_as_it_was(self) -> None:
        """出过第一版以后换了一段译文：旧版只查得到旧字，现稿只查得到新字。"""
        shelf = PutShelf(self)
        store = BookStore.open_book(shelf.root / "甲")
        self.addCleanup(store.close)
        old = edition.current(store)
        with d.writing(store) as w:
            new = store.append_artifact_version_in_tx(w.conn, artifact_id="U0006", artifact_kind="translation", content={
                "segment_id": "U0006", "translation": "〔假译〕酒家在这里。", "new_names": []})
        states = {**old.states, "U0006": replace(old.states["U0006"], translation_version_id=new)}
        with mock.patch.object(edition, "current", return_value=replace(old, states=states)):
            def count(words, version=None):
                return search.search(store, words, version=version)["total"]
            self.assertEqual((count("琉璃", "v0001"), count("酒家", "v0001")), (1, 0))
            self.assertEqual((count("琉璃"), count("酒家")), (0, 1))

    def test_kept_material_is_dropped_the_moment_the_book_changes(self) -> None:
        """取好的材料留在本进程里：没动过的不重取，添一版、退回旧版都要重取。"""
        store = BookStore.open_book(PutShelf(self).root / "甲")
        self.addCleanup(store.close)

        def seen():
            return [search.search(store, w)["total"] for w in ("琉璃", "酒家")]

        self.assertEqual(seen(), [1, 0])
        with mock.patch.object(search, "_collect", side_effect=AssertionError("没动过不该重取")):
            self.assertEqual(seen(), [1, 0])
        old = store.get_adopted_artifact("U0006", artifact_kind="translation").version_id
        store.save_and_adopt_artifact(artifact_id="U0006", artifact_kind="translation", content={
            "segment_id": "U0006", "translation": "〔假译〕酒家在这里。", "new_names": []})
        self.assertEqual(seen(), [0, 1])
        store.rollback_adopted_version(artifact_kind="translation", artifact_id="U0006", target_version_id=old)
        self.assertEqual(seen(), [1, 0])

    def test_notes_and_guide_of_the_very_version(self) -> None:
        """注和导读还没有别的路接上，这里照约定的形状摆：旧版照制作时存的指针取，不取后来的、也不取没留的。"""
        store = BookStore.open_book(PutShelf(self).root / "甲")
        self.addCleanup(store.close)

        def save(kind, object_id, content):
            return store.save_and_adopt_artifact(artifact_id=object_id, artifact_kind=kind, content=content)

        def note(text, state="在用"):
            return {"segment_id": "U0003", "quote": "磨坊", "text": text, "state": state}

        old = save("ai_note", "A0001", note("磨坊指水磨"))
        dropped = save("ai_note", "A0002", note("水磨没有留", "不用"))
        guide = save("guide_text", "book", {"paragraphs": ["头一段。", "先看水磨那一章。"]})
        save("ai_note", "A0001", note("风车才对"))
        production = search.web_record(store, "v0001")["production_id"]
        save("web_basis", production, {"pointers": {
            "ai_note": {"A0001": old, "A0002": dropped}, "guide_text": {"book": guide}, "name_table": {}, "scout": {}, "overview": {}}})
        got = search.search(store, "水磨", version="v0001")["hits"]
        self.assertEqual([(h["kind"], h["object"]["id"], h["object"]["part"], h["pages"], h["place"], h["anchor"]) for h in got], [
            ("AI 注", "A0001", "", [1, 2], "原书第 1、2 页", "s-3"), ("导读", "book", "第2段", [], "导读第 2 段；无对应页", None)])
        now = SimpleNamespace(**vars(edition.current(store)), notes=[SimpleNamespace(
            note_id="A0001", segment_id="U0003", quote="", text="风车才对", version_id=9, by="读者")],
            guide=SimpleNamespace(paragraphs=("只有一段。",), version_id=8, by="AI"))
        with mock.patch.object(edition, "current", return_value=now):
            self.assertEqual([h["kind"] for h in search.search(store, "风车")["hits"] + search.search(store, "只有一段")["hits"]], ["AI 注", "导读"])
            self.assertEqual(search.search(store, "水磨")["total"], 0)
        self.assertEqual(search.item_now(store, "ai_note", "A0001").text, "风车才对")
        self.assertIsNone(search.item_now(store, "ai_note", "A0002"))
        self.assertEqual(search.item_now(store, "guide_text", "book", "第2段").text, "先看水磨那一章。")


if __name__ == "__main__":
    unittest.main()
