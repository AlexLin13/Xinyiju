"""改书碰到 AI 注和导读：改注、删注、改导读免费照写；拆段时注跟着它落的那几个字走；查错能建议改注；退回去原样回来。

用 n_books 搭好的注释书，小页图，整条照产品的路走。预计 15 秒以内。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest import mock

from tests.n_books import NoteBook
from xinyiju import e_check, e_publish, edition, r_edit, r_make, r_review, r_ripple, r_state


class TestNotes(NoteBook):
    def setUp(self) -> None:
        super().setUp()
        self.open_noted()
        self.assertTrue(self.annotate())
        self.assertEqual(self.publish().web_version, "v0001")
        self.spent = self.store.recompute_summary()["committed_micros"]

    @property
    def now(self) -> edition.Edition:
        return edition.current(self.store)

    def seen(self, kind: str, artifact_id: str) -> str:
        return r_state.stamp_of(self.store, self.now.edits, kind, artifact_id)

    def html(self, version: str) -> str:
        return (Path(self.store.book_dir) / "web" / version / "index.html").read_text(encoding="utf-8")

    def make(self) -> str:
        with mock.patch.multiple("xinyiju.e_state", check_draft=lambda *_: None), \
                mock.patch.multiple("xinyiju.e_check", check_draft=lambda *_: None):
            try:
                return r_make.make(self.store).web_version
            except e_publish.NeedsConfirmation as asked:
                return r_make.make(self.store, confirm=asked.token).web_version

    def test_change_drop_and_go_back(self) -> None:
        notes = self.now.notes
        self.assertGreaterEqual(len(notes), 1)
        one = notes[0]
        item = {"do": "改注", "id": one.note_id, "seen": self.seen("ai_note", one.note_id), "text": "读者写的 <注>。"}
        guide = {"do": "改导读", "seen": self.seen("guide_text", "book"), "text": "头一段。\n\n第二段。"}
        r_edit.edit(self.store, [item, guide] if self.now.guide else [item])
        with self.assertRaises(r_edit.Outdated):
            r_edit.edit(self.store, [item])
        self.assertEqual(self.make(), "v0002")
        self.assertIn("读者写的 &lt;注&gt;。", self.html("v0002"))
        self.assertEqual(self.now.guide.paragraphs, ("头一段。", "第二段。"))
        r_edit.edit(self.store, [{"do": "删注", "id": one.note_id, "seen": self.seen("ai_note", one.note_id)}])
        self.assertNotIn(one.note_id, [n.note_id for n in self.now.notes])
        with self.assertRaisesRegex(ValueError, "没有"):
            r_edit.edit(self.store, [{"do": "改注", "id": one.note_id, "seen": self.seen("ai_note", one.note_id), "text": "x"}])
        self.assertEqual(self.make(), "v0003")
        self.assertNotIn("读者写的", self.html("v0003"))
        offer = r_make.back_offer(self.store, "v0001")
        self.assertTrue(any(one.note_id in x for x in offer["others"]), offer["others"])
        self.assertTrue(any("导读" in x for x in offer["others"]))
        self.assertTrue({"注", "导读"} <= {w for p in offer["protected"] for w in p["what"]})
        r_make.go_back(self.store, "v0001", offer["token"])
        self.assertEqual(self.now.notes, notes)
        self.make()
        self.assertEqual(self.html("v0004"), self.html("v0001"))
        self.assertEqual(self.store.recompute_summary()["committed_micros"], self.spent)

    def test_open_places_go_once_the_reader_settles_them_and_come_back_with_the_old_version(self) -> None:
        """改了那一段的原文、把两页的段并起来，说它们没着落的就不再列；只改译文的不算。退回去又列出来。"""
        self.leave_open()

        def told(version: str) -> list[bool]:
            cell = re.search(r'(?s)<dd data-item="没有着落">(.*?)</dd>', self.html(version)).group(1)
            return [x in cell for x in ("说的不是一年", "没有接上", "多了一个词")]

        def item(do: str, starts: str, **more: object) -> dict:
            sid = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["text"].startswith(starts))
            return {"do": do, "id": sid, "seen": r_state.stamps(self.now)[sid], **more}

        wreck = "On the night of the fourth"
        r_edit.edit(self.store, [item("改译文", wreck, text="三月四日夜里，船撞上了沙洲。")])
        first = self.make()
        self.assertEqual(told(first), [True, True, True])
        r_edit.edit(self.store, [item("改原文", wreck, text="On the night of the fourth of March the Swallow struck the shoal.")])
        self.assertEqual(told(self.make()), [True, True, False])
        after = item("改译文", "He kept it")
        r_edit.edit(self.store, [item("并", "Captain Rowe", next=after["id"], seen_next=after["seen"])])
        self.assertEqual(told(self.make()), [False, False, False])
        r_make.go_back(self.store, first, r_make.back_offer(self.store, first)["token"])
        self.assertEqual(told(self.make()), [True, True, True])

    def test_what_the_reader_settled_is_marked_and_counted(self) -> None:
        """改了译文、原文的段各标一句，书末数清；没改过的书一个字也不多。退回模型那一版就不标，退回读者改过的那一版照标。"""
        def marked(version: str) -> tuple[dict[str, str], str | None]:
            html = self.html(version)
            marks = {sid: words for sid, inside in re.findall(r'(?s)data-seg="(U\d+)" data-role(.*?)</(?:section|figure)>', html)
                     for words in re.findall(r'<p class="by-reader">(.*?)</p>\n<p class="page-links">', inside)}
            self.assertEqual(len(marks), html.count('class="by-reader"'))
            count = re.search(r'<dd data-item="读者改定">(.*?)</dd>', html)
            return marks, count and count.group(1)

        def change(do: str, starts: str, text: str) -> str:
            sid = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["text"].startswith(starts))
            r_edit.edit(self.store, [{"do": do, "id": sid, "seen": r_state.stamps(self.now)[sid], "text": text}])
            return sid

        self.assertEqual(marked("v0001"), ({}, None))
        self.assertNotIn("by-reader", self.html("v0001"))
        bell = change("改译文", "The bell was heard", "凌晨两点，钟响了。")
        wreck = change("改原文", "On the night of the fourth", "On the night of the fourth of March the Swallow struck the shoal.")
        second = self.make()
        self.assertEqual(marked(second), ({bell: "译文是读者改定的", wreck: "原文是读者改定的"}, "译文 1 段，原文 1 段"))
        change("改译文", "On the night of the fourth", "三月四日夜里，燕子号撞上了浅滩。")
        self.assertEqual(marked(self.make()), ({bell: "译文是读者改定的", wreck: "译文和原文都是读者改定的"}, "译文 2 段，原文 1 段"))
        for back, want in (("v0001", ({}, None)), (second, marked(second))):
            r_make.go_back(self.store, back, r_make.back_offer(self.store, back)["token"])
            self.assertEqual(marked(self.make()), want)

        # 退回模型那一版以后，别处并段改号、程序带着换了记号的，不能算到读者头上
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        change("改译文", "He kept it for thirty", "他守了三十年，来往的船都记下来。〔注 2〕")
        self.make()
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        seen = r_state.stamps(self.now)
        one, two = self.sid("The light was first lit"), self.sid("The log is now")
        r_edit.edit(self.store, [{"do": "并", "id": one, "next": two, "seen": seen[one], "seen_next": seen[two]}])
        self.assertEqual(marked(self.make()), ({}, None))
        bell = change("改译文", "The bell was heard", "钟响了。")

        # 拼网页的那一方漏标、错标，核对照样拦下
        real = e_publish.e_web.build_web
        for new, wrong in ((True, {}), (False, {bell: ["原文"], wreck: ["原文"]})):
            with mock.patch.object(e_publish.e_web, "build_web", lambda store, snapshot, *a, **k: real(
                    store, {**snapshot, "by_reader": wrong}, *a, **k)), self.assertRaisesRegex(e_check.WebCheckError, "K21"):
                self.publish(new=new)

    def test_a_note_follows_its_words_when_the_paragraph_is_split(self) -> None:
        one = next(n for n in self.now.notes if n.quote and self.source(n.segment_id).count(" ") > 6)
        words = self.store.get_adopted_artifact(one.segment_id, artifact_kind="translation").content["translation"]
        start = words.index(one.quote)
        if start == 0:
            self.skipTest("这条注落在段头")
        r_edit.edit(self.store, [{
            "do": "拆", "id": one.segment_id, "seen": r_state.stamps(self.now)[one.segment_id],
            "source_from": self.source(one.segment_id).split(" ", 3)[3][:30], "words_from": words[start:start + len(one.quote)]}])
        moved = next(n for n in self.now.notes if n.note_id == one.note_id)
        order = [s["segment_id"] for s in self.now.snapshot["segments"]]
        self.assertEqual((moved.quote, moved.by), (one.quote, "AI"))
        self.assertNotIn(one.segment_id, order)
        self.assertTrue(self.store.get_adopted_artifact(moved.segment_id, artifact_kind="translation").content["translation"].startswith(one.quote))
        self.assertEqual(self.make(), "v0002")

    def source(self, sid: str) -> str:
        return next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == sid)

    def test_a_paid_look_can_suggest_changing_a_note(self) -> None:
        one = self.now.notes[0]
        self.answer("fix_review", lambda request, usual: {"advice": [
            {"action": "改注", "target_id": one.note_id, "quote": "", "replacement": "新的一条注。", "reason": "原来说得太满。"}]})
        ask = {"kind": "查错", "id": one.segment_id, "seen": r_state.stamps(self.now)[one.segment_id], "question": "这条注对吗？"}
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.assertTrue(r_review.send(self.store, self.disp, case))
        (row,) = r_review.advice(self.store)
        self.assertEqual((row["side"], row["before"], row["after"]), ("注", one.text, "新的一条注。"))
        self.assertEqual(self.now.notes[0].text, one.text)
        r_review.decide(self.store, [{"id": row["id"], "choice": "采纳"}])
        self.assertEqual((self.now.notes[0].text, self.now.notes[0].by), ("新的一条注。", "读者"))
        self.assertEqual(self.make(), "v0002")

    def test_source_change_only_hints_at_notes_and_guide(self) -> None:
        one = self.now.notes[0]
        text = self.source(one.segment_id)
        names = r_edit.labels([text, self.store.get_adopted_artifact(one.segment_id, artifact_kind="translation").content["translation"]],
                              {s["segment_id"]: s["note_no"] for s in self.now.snapshot["segments"]})
        r_edit.edit(self.store, [{"do": "改原文", "id": one.segment_id, "seen": r_state.stamps(self.now)[one.segment_id],
                                  "text": "Indeed, " + r_edit.to_reader(text, names)}])
        hints = r_ripple.find(self.store).hints
        self.assertTrue(any(x.startswith("AI 注") and one.note_id in x for x in hints), hints)
        self.assertTrue(any(x.startswith("导读") for x in hints), hints)
        r_edit.edit(self.store, [{"do": "不用动", "id": "整体"}])
        self.assertEqual(r_ripple.find(self.store).hints, [])


if __name__ == "__main__":
    unittest.main()
