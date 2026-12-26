"""读者动作的重放：改出去又改回来认得出，绕开记录改指针的照样报错，记录缺一份也查得出。

用海港小书，不出新网页，搭书以外单进程两秒左右。记号来回换是纯计算。
"""

from __future__ import annotations

import unittest

from tests.r_books import ReviseBook
from xinyiju import e_state, r_edit, r_state
from xinyiju.d_draft import adopted

WRECK, BELL = "On the night of the fourth of March", "The bell was heard at two"


class TestThereAndBack(ReviseBook):
    def test_changed_and_changed_back_is_a_third_version(self) -> None:
        self.opened()
        sid = self.sid(WRECK)
        first, original, untouched, money = self.seen(sid), self.words(sid), r_state.stamps(self.now), self.store.recompute_summary()
        self.assertEqual(self.change(sid, "读者改的。").number, 1)
        self.assertEqual(self.change(sid, original).number, 2)
        self.reopen()
        state = self.now.states[sid]
        self.assertEqual((self.words(sid), len(state.versions), state.translation_version_id), (original, 3, state.versions[-1]))
        # 照第一版写的改动，字对得上也不认
        with self.assertRaisesRegex(r_edit.Outdated, sid):
            r_edit.edit(self.store, [{"do": "改译文", "id": sid, "seen": first, "text": "照旧稿写的。"}])
        self.assertEqual(len(adopted(self.store, "revision")), 2)
        self.assertEqual({s: v for s, v in r_state.stamps(self.now).items() if s != sid}, {s: v for s, v in untouched.items() if s != sid})
        after = self.store.recompute_summary()
        self.assertEqual({k: v for k, v in after.items() if "artifact" not in k}, {k: v for k, v in money.items() if "artifact" not in k})
        self.assertEqual(self.sent_since(), [])

    def there_and_back(self) -> str:
        self.opened()
        sid = self.sid(WRECK)
        original = self.words(sid)
        self.change(sid, "读者改的。")
        self.change(sid, original)
        return sid

    def test_pointer_moved_to_the_first_version_is_caught(self) -> None:
        sid = self.there_and_back()
        first = self.store.list_artifact_versions(sid, artifact_kind="translation")[0]
        self.assertEqual(first.content["translation"], self.words(sid))  # 字一模一样，指针不对
        self.store.rollback_adopted_version(sid, first.version_id, artifact_kind="translation")
        with self.assertRaisesRegex(e_state.FactsBroken, f"translation {sid}"):
            self.now

    def test_pointer_of_an_untouched_segment_is_still_checked(self) -> None:
        self.there_and_back()
        sid = self.sid(BELL)
        self.store.save_and_adopt_artifact(artifact_id=sid, artifact_kind="translation", content={
            "segment_id": sid, "translation": self.words(sid), "new_names": []})  # 旁人绕开记录添了一版
        with self.assertRaisesRegex(e_state.FactsBroken, sid):
            self.now

    def test_a_lost_record_is_caught(self) -> None:
        self.opened()
        for text in ("一。", "二。"):
            self.change(self.sid(WRECK), text)
        with self.store.immediate_transaction() as conn:
            conn.execute("DELETE FROM adopted_versions WHERE artifact_kind = 'revision' AND artifact_id = 'V0001'")
        with self.assertRaisesRegex(e_state.FactsBroken, "记录缺了"):
            self.now


class TestReaderMarks(unittest.TestCase):
    def test_round_trip_and_nothing_else_changes(self) -> None:
        numbers = {"U0009": "1", "U0010": "1", "U0011": ""}
        text = "甲[[注:U0009]]乙[[注:U0010]]丙[[注:U0011]]丁[[注:7]]戊[[缺:G0001]]己[[缺:G0002]]〔注 9〕\t<b>&"
        names = r_edit.labels([text], numbers)
        shown = r_edit.to_reader(text, names)
        self.assertEqual(shown, "甲〔注 1〕乙〔注 1·2〕丙〔注〕丁〔注 7〕戊【此处识别不清晰】己【此处识别不清晰·2】〔注 9〕\t<b>&")
        self.assertEqual(r_edit.from_reader(shown, names, text), text)
        # 原文里本来就印着这个样子的字，记号让开它
        clash = "见〔注 1〕[[注:U0009]]"
        names = r_edit.labels([clash], numbers)
        self.assertEqual(r_edit.to_reader(clash, names), "见〔注 1〕〔注 1·2〕")
        self.assertEqual(r_edit.from_reader("见〔注 1〕〔注 1·2〕", names, clash), clash)

    def test_what_the_reader_must_not_write(self) -> None:
        names = r_edit.labels(["甲[[注:U0009]]"], {"U0009": "1"})
        for bad in ("[[注:U0009]]", "[[缺：1]]", "〔注 2〕", "【此处识别不清晰】", "a\0b", "\ud800"):
            with self.subTest(bad), self.assertRaises(ValueError):
                r_edit.from_reader(bad, names, "甲[[注:U0009]]")


if __name__ == "__main__":
    unittest.main()
