"""一章太长的通读：照完整的段拆开，前后各带一段只看；单独一段还装不下的，照没校完明说，别的照读。

海港小书第一章 161 个字、第二章 90 个字；限成一份 60 个字，两章都要拆。
"""

from __future__ import annotations

import json
import unittest
from collections import Counter
from dataclasses import replace
from unittest import mock

from tests.h_books import CONFIG
from tests.test_translate.test_read_through import ReadCase
from xinyiju import e_state, pricing
from xinyiju.d_deliver import read_snapshot


class TestLongChapter(ReadCase):
    def opened_long(self) -> None:
        self.opened()
        self.disp.config = replace(CONFIG, read_through_chars=60)

    def parts(self) -> dict[str, dict]:
        return {r["units"][0]["unit_id"]: r["step_context"] for r in self.requests("read_through")}

    def test_every_paragraph_is_read_once_and_neighbours_are_only_shown(self) -> None:
        self.opened_long()
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        parts = self.parts()
        self.assertGreater(len(parts), 3)
        own = {k: [m["segment_id"] for m in v["reading_segments"]] for k, v in parts.items()}
        self.assertEqual(set(Counter(sid for ids in own.values() for sid in ids).values()), {1})
        order = [sid for k in sorted(own) for sid in own[k]]
        chapter_one, note = self.seg("CHAPTER I."), self.seg("The light was first lit")
        self.assertEqual(order[order.index(chapter_one) + 1], note)
        self.assertTrue(any({chapter_one, note} <= set(ids) for ids in own.values()))  # 原注不和它所注的分开
        for key, ids in own.items():
            shown = parts[key]
            if "before_segments" not in shown:
                continue
            before, after = ([m["segment_id"] for m in shown[k]] for k in ("before_segments", "after_segments"))
            at, end = order.index(ids[0]), order.index(ids[-1]) + 1
            self.assertEqual((before, after), (order[at - len(before):at], order[end:end + len(after)]))
            self.assertFalse(set(before + after) & set(ids))
            self.assertIn("不是整章，更不是全书", shown["part_note"])
        cut = [k for k in own if "before_segments" in parts[k]]
        self.assertGreater(len(cut), 2)
        self.assertNotIn("before_segments", parts["T01"])  # 整章一份的和从前一样
        # 候选的来处写明是哪一份第几条，号照书序，不照份
        found = e_state.note_candidates(self.store, read_snapshot(self.store))
        self.assertEqual([c["candidate_id"] for c in found], [f"K{n:04d}" for n in range(1, len(found) + 1)])
        self.assertTrue(all(c["segment_id"] in own[c["part"]] for c in found))

    def test_a_doubt_about_a_neighbour_is_not_taken(self) -> None:
        """给只看的那一段提问题：不收，带着说明再派一次；再犯就是这一份没校完。"""
        self.opened_long()
        real = type(self.fake.book)._read_through
        crossed = []

        def cross(book, request, ctx):
            if ctx.get("after_segments") and (not crossed or request.units[0].unit_id == crossed[0]):
                crossed[:] = [request.units[0].unit_id]
                return {"find_words": [], "read_segments": [], "candidates": [], "doubts": [
                    {"segment_id": ctx["after_segments"][0]["segment_id"], "quote": "", "issue": "后一段不通"}]}
            return real(book, request, ctx)

        with mock.patch.object(type(self.fake.book), "_read_through", cross):
            states = self.translate()
        mine = {m["segment_id"] for m in self.parts()[crossed[0]]["reading_segments"]}
        self.assertEqual({sid for sid, s in states.items() if s.state == "没校完"}, mine)
        self.assertEqual(self.sent_now().count(f"rd_{crossed[0]}"), 2)

    def test_one_paragraph_too_long_is_said_and_not_sent(self) -> None:
        self.opened_long()
        giant = self.seg("That winter")

        def too_big(store, process, units, materials, **_):
            words = json.dumps([[m["segment_id"] for m in materials.get(k, [])] for k in ("reading_segments", "before_segments", "after_segments")])
            return "装不下" if process == "read_through" and giant in words else None

        with mock.patch.object(pricing, "capacity_problem", too_big):
            states = self.translate()
        self.assertEqual({sid: s.reasons for sid, s in states.items() if s.state == "没校完"}, {giant: ("通读没有办成：太长，选定的型号一次装不下",)})
        for shown in self.parts().values():
            self.assertNotIn(giant, json.dumps(shown["reading_segments"]) + json.dumps(shown.get("before_segments")) + json.dumps(shown.get("after_segments")))
        self.assertEqual(self.store.get_book_meta()["run_state"], "running")
        before = self.sent_now()
        self.reopen()
        self.translate()  # 重开不重派，也不重算
        self.assertEqual(self.sent_now(), before)

    def test_what_was_looked_up_does_not_fit(self) -> None:
        """说要查、查到的带上就装不下：付过的那一步照记，这一份照没校完，不截短给它。"""
        self.opened()
        self.disp.config = replace(CONFIG, read_through_chars=170)
        with mock.patch.object(pricing, "capacity_problem", lambda store, process, units, materials, step_no=1, **_: "装不下" if step_no == 2 else None):
            states = self.translate()
        self.assertEqual(self.sent_now().count("rd_T03"), 1)
        unread = {m["segment_id"] for m in self.parts()["T03"]["reading_segments"]}
        self.assertEqual({sid for sid, s in states.items() if s.state == "没校完"}, unread)


if __name__ == "__main__":
    unittest.main()
