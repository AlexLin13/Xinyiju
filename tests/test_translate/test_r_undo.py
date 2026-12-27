"""撤销、重做、攒批、草稿和注的重新定位：都是新的一次改定，旧版一份不丢，账不动。

用海港小书，不出新网页；期待的字、版本号都是手写的。
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from tests.r_books import ReviseBook
from xinyiju import decisions, e_state, r_desk, r_edit, r_make, r_ripple, r_state
from xinyiju.d_draft import adopted

WRECK, BELL = "On the night of the fourth of March", "The bell was heard at two"


class TestUndo(ReviseBook):
    def test_all_the_way_back_and_again(self) -> None:
        store = self.opened()
        sid, money = self.sid(WRECK), self.store.recompute_summary()["committed_micros"]
        original, first = self.words(sid), self.now.states[sid].translation_version_id
        for n in range(1, 4):
            self.assertEqual(self.change(sid, f"第 {n} 稿。").number, n)
        self.assertEqual([x["what"] for x in r_state.behind(store)], [f"改译文 {sid}"])  # 同一处改三回，还是一处
        for n in range(3, 0, -1):
            r_make.undo(store, n)
            self.assertEqual(self.words(sid), f"第 {n - 1} 稿。" if n > 1 else original)
        # 全撤回去：用的正是原来那一版，阅读版不算落后，也不标读者改定
        self.assertEqual((self.now.states[sid].translation_version_id, r_state.waiting(store), self.now.edits.standing), (first, False, 0))
        self.assertNotIn(sid, self.now.snapshot["by_reader"])
        with self.assertRaisesRegex(ValueError, "没有可以撤销"):
            r_make.undo(store, 1)
        r_make.undo(store, 1, redo=True)
        self.reopen()
        self.assertEqual((self.words(sid), self.now.edits.standing, r_state.waiting(self.store)), ("第 1 稿。", 1, True))
        self.assertIn(sid, self.now.snapshot["by_reader"])
        # 模型稿和三次改定，一版不少；撤销重做不另抄一份；一次也没有发，账一分不动
        kept = [r.content["translation"] for r in self.store.list_artifact_versions(sid, artifact_kind="translation")]
        self.assertEqual(kept, [original, *(f"第 {n} 稿。" for n in range(1, 4))])
        self.assertEqual((len(adopted(self.store, "revision")), self.sent_since()), (7, []))
        self.assertEqual(self.store.recompute_summary()["committed_micros"], money)

    def test_structure_goes_back_and_a_new_edit_ends_redo(self) -> None:
        store = self.opened()
        wreck, bell = self.sid(WRECK), self.sid(BELL)
        order = [s["segment_id"] for s in self.now.snapshot["segments"]]
        was = {s["segment_id"]: s["text"] for s in self.now.snapshot["segments"]}
        self.change(wreck, "读者定的。")
        self.change(bell, None, "拆", source_from="heard at two")
        halves = [s["segment_id"] for s in self.now.snapshot["segments"] if s["segment_id"] not in order]
        self.assertEqual(len(halves), 2)
        with self.assertRaises(r_edit.Outdated):  # 看着第 1 个，其实轮到第 2 个
            r_make.undo(store, 1)
        r_make.undo(store, 2)
        now = self.now
        self.assertEqual({s["segment_id"]: s["text"] for s in now.snapshot["segments"]}, was)
        self.assertEqual(([s["segment_id"] for s in now.snapshot["segments"]], self.words(wreck)), (order, "读者定的。"))
        r_make.undo(store, 2, redo=True)
        self.assertEqual([s["segment_id"] for s in self.now.snapshot["segments"] if s["segment_id"] not in order], halves)
        r_make.undo(store, 2)
        self.change(bell, "另起一稿。")
        with self.assertRaisesRegex(ValueError, "没有可以重做"):
            r_make.undo(store, 2, redo=True)
        self.assertEqual(r_state.line_of(self.now.edits.actions)[0], [1, 6])
        # 撤掉的那一版要的旧看法不复活
        self.assertEqual([x["id"] for x in r_state.behind(store)], [wreck, bell])

    def test_an_old_draft_of_one_segment_is_taken_as_a_new_one(self) -> None:
        self.opened()
        sid = self.sid(WRECK)
        original = self.words(sid)
        self.change(sid, "头一回改。")
        done = r_edit.edit(self.store, [{"do": "用旧稿", "id": sid, "seen": self.seen(sid), "no": 1}])
        self.assertEqual((done.number, self.words(sid), len(self.now.states[sid].versions)), (2, original, 3))
        with self.assertRaisesRegex(ValueError, "没有第 9 版"):
            r_edit.edit(self.store, [{"do": "用旧稿", "id": sid, "seen": self.seen(sid), "no": 9}])


class TestLooseNotes(ReviseBook):
    def test_a_note_that_lost_its_place_waits_for_the_reader(self) -> None:
        store = self.opened()
        nid, note = next((k, n) for k, n in sorted(adopted(store, "ai_note").items()) if n["state"] == "在用" and n["quote"])
        sid, quote = note["segment_id"], note["quote"]
        self.assertEqual(self.words(sid).count(quote), 1)
        done = self.change(sid, self.words(sid).replace(quote, "换过的字"))
        self.assertTrue(any(nid in x and "待定位" in x for x in done.hints), done.hints)
        self.assertEqual([(x["id"], x["quote"]) for x in r_state.loose_notes(store, self.now)], [(nid, quote)])
        seen = r_state.loose_notes(store, self.now)[0]["seen"]
        with self.assertRaisesRegex(ValueError, "找不到"):
            r_edit.edit(store, [{"do": "挂注", "id": nid, "seen": seen, "quote": "这里没有的字"}])
        r_edit.edit(store, [{"do": "挂注", "id": nid, "seen": seen, "quote": "换过的字"}])
        self.assertEqual(r_state.loose_notes(store, self.now), [])
        self.assertEqual((adopted(store, "ai_note")[nid]["quote"], adopted(store, "ai_note")[nid]["text"]), ("换过的字", note["text"]))
        r_make.undo(store, 2)
        r_make.undo(store, 1)
        self.assertEqual((r_state.loose_notes(store, self.now), adopted(store, "ai_note")[nid]), ([], note))


class TestBeforeWriting(ReviseBook):
    def test_drafts_and_the_gate_while_late_work_is_out(self) -> None:
        store = self.opened()
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.tmp / "本机")})
        home.start()
        self.addCleanup(home.stop)
        sid, basis = self.sid(WRECK), store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0]
        self.assertTrue(r_edit.gate(store)["can"])
        seen = self.seen(sid)
        order, attempt = store.conn.execute(
            "SELECT order_id, attempt_id FROM send_attempts JOIN work_orders USING (order_id) WHERE work_orders.round_no = 72 LIMIT 1").fetchone()
        with store.immediate_transaction() as conn:
            conn.execute("UPDATE work_orders SET status = 'in_progress' WHERE order_id = ?", (order,))
            conn.execute("UPDATE send_attempts SET outcome = 'uncertain', is_superseded = 0 WHERE attempt_id = ?", (attempt,))
        self.assertEqual(r_edit.gate(store)["state"], "先停派")
        with store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET run_state = 'stopped'")
        self.assertEqual(r_edit.gate(store)["state"], "等在途")
        with self.assertRaisesRegex(ValueError, "还没有结果"):
            r_edit.edit(store, [{"do": "改译文", "id": sid, "seen": seen, "text": "抢着改。"}])
        # 这时能存草稿：书库一个字没动，同一处只留最后一份
        for text in ("草稿一", "草稿二"):
            r_desk.keep(store, "改译文", sid, text, seen)
        self.assertEqual([(x["draft"], x["text"]) for x in r_desk.drafts(store)], [(f"改译文:{sid}", "草稿二")])
        self.assertEqual(store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0], basis)
        with store.immediate_transaction() as conn:  # 读者说了不补发，就算有了交代
            decisions.record(conn, decisions.DECLINE, attempt, "0" * 12, {})
        self.assertTrue(r_edit.gate(store)["can"])
        self.assertTrue(r_desk.drop(store, f"改译文:{sid}"))
        self.assertEqual((r_desk.drafts(store), r_desk.batching(store)), ([], False))

    def test_impact_is_shown_before_anything_is_written(self) -> None:
        store = self.opened()
        sid = self.sid(WRECK)
        segments = {s["segment_id"]: s for s in self.now.snapshot["segments"]}
        got = r_edit.preview(store, [{"do": "改原文", "id": sid, "seen": self.seen(sid), "text": segments[sid]["text"].replace("March", "May")}])
        near = {i.segment_id for i in self.written(sid, segments) if i.near and i.segment_id != sid}
        self.assertTrue(near)
        self.assertLessEqual(near, {x["id"] for x in got["impact"]})
        self.assertIn("可能有漏", got["may_miss"])

    def written(self, sid, segments):
        self.change(sid, segments[sid]["text"].replace("March", "May"), "改原文")
        return r_ripple.find(self.store).items


if __name__ == "__main__":
    unittest.main()
