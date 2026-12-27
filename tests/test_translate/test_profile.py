"""书情：每条观察写明哪一步看出来的、依据哪页、管到哪里；读者后来定的、改的另列，现算，不当成照录的命令。

海港小书，已经出过头一版。预期照样书的底本和回件手列。
"""

from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

from tests.r_books import ReviseBook
from xinyiju import bookshelf, casebook, front_desk, quote, r_edit, r_make, search
from xinyiju import d_draft as d

WRECK, THIRTY, BELL = "On the night of the fourth of March", "He kept it for thirty years", "The bell was heard at two"


class ProfileCase(ReviseBook):
    def setUp(self) -> None:
        super().setUp()
        self.opened()
        self.file = Path(self.store.profile_path)

    def fixes(self, kind: str) -> dict[str, tuple[str, list[str]]]:
        return {f["key"]: (f["text"], f["pages"]) for f in front_desk.corrections(self.store) if f["kind"] == kind}

    def do(self, *items: dict) -> None:
        try:
            done = r_edit.edit(self.store, list(items))
        except r_edit.NeedsYes as asked:
            done = r_edit.edit(self.store, list(items), confirm=asked.token)
        self.assertIsNotNone(done)

    def rename(self, do: str, text: str, **more) -> None:
        self.do({"do": do, "text": text, "seen": r_edit._Work(self.store, self.now, 1).table_stamp, **more})


class TestObservations(ProfileCase):
    def test_every_line_says_which_step_which_page_and_how_far(self) -> None:
        text = front_desk.profile_text(self.store)
        for line in ("识书翻过原书第 1、2、5、8 页。",
                     "- 书末有书商的书单，不是正文。（识书；依据：原书第 8 页；适用：识书翻过的页，别处没有看过）",
                     "- 底本作 thirteen，原页印的是 thirty：改成“for thirty years”（试读；依据：原书第 5 页；适用：试读的页）",
                     "- 第二章讲燕子号失事，表里另有一条没有讲到的船。（通书；依据：原书第 6 页；适用：全书）"):
            self.assertIn(line, text)
        self.assertEqual(front_desk.corrections(self.store), [])
        self.assertNotIn("后来的纠正", text)

    def test_a_file_that_differs_is_left_alone_until_the_book_changes(self) -> None:
        """书情文件和现算的不一样：打开、看历书、检索都不碰它，看到的却是现算的；真改了书才重写。"""
        self.file.write_text("# 书情：旧写法\n", encoding="utf-8")
        self.reopen()
        self.assertIn("## 识书", bookshelf.history(self.store)["profile"])
        search.search(self.store, "书单")
        self.assertEqual(self.file.read_text(encoding="utf-8"), "# 书情：旧写法\n")
        self.change(self.sid(WRECK), "换一句译文。")
        self.assertEqual(self.file.read_text(encoding="utf-8"), front_desk.profile_text(self.store))

    def test_a_file_that_cannot_be_written_does_not_undo_the_edit(self) -> None:
        with mock.patch.object(type(self.store), "write_book_profile", side_effect=PermissionError("占着")):
            self.rename("改书名", "新书名")
        self.assertEqual(self.now.title, "新书名")
        self.assertIn("新书名", bookshelf.history(self.store)["profile"])


class TestCorrections(ProfileCase):
    def test_what_the_reader_settled(self) -> None:
        old = self.now.title
        self.rename("改书名", "守灯人")
        self.rename("改作者", "艾伦·马什改")
        self.rename("改译名", "燕子船", source="Swallow")
        chosen = self.fixes(front_desk.CHOSEN)
        self.assertEqual(chosen["书名"], (f"中文书名：守灯人；原来写的是“{old}”", []))
        self.assertEqual(chosen["译名:Swallow|船"], ("Swallow（船）：燕子船；原来写的是“燕子号”", []))
        self.assertEqual(set(chosen), {"书名", "作者", "译名:Swallow|船"})  # 没动过的不列
        text = self.file.read_text(encoding="utf-8")  # 落笔以后文件已经跟上
        self.assertTrue(text.startswith("# 书情：守灯人\n"))
        self.assertIn("### 读者定的", text)
        self.assertIn("- 作者：Ellen Marsh", text)  # 识书当时的话照留
        self.assertEqual(bookshelf.brief(self.store)["title"], "守灯人")
        # 改回原名仍是读者定的，只是不再说“原来写的是”
        self.rename("改书名", old)
        self.assertEqual(self.fixes(front_desk.CHOSEN)["书名"], (f"中文书名：{old}", []))

    def test_source_changes_and_the_observations_they_unsettle(self) -> None:
        thirty, wreck, bell = self.sid(THIRTY), self.sid(WRECK), self.sid(BELL)
        self.change(thirty, self.text(thirty).replace("thirty years", "thirty-one years"), "改原文")
        self.do({"do": "删", "id": bell, "seen": self.seen(bell)})
        self.do({"do": "拆", "id": wreck, "seen": self.seen(wreck), "source_from": "the Swallow struck"})
        changed = self.fixes(front_desk.REWORDED)
        self.assertEqual(set(changed), {f"原文:{x}" for x in (thirty, wreck, bell)})
        self.assertEqual(changed[f"原文:{thirty}"][1], ["p5"])
        self.assertRegex(changed[f"原文:{thirty}"][0], "“.*thirty.*”改成“.*thirty-one.*”")
        self.assertIn("整段删去了：“The bell was heard", changed[f"原文:{bell}"][0])
        self.assertRegex(changed[f"原文:{wreck}"][0], r"现在是段 U\d+、U\d+")
        doubtful = self.fixes(front_desk.DOUBTFUL)
        self.assertEqual({k: v[1] for k, v in doubtful.items()}, {
            "识书:notes/0": ["p5"], "识书:troubles/0": ["p5"], "通书:notes/0": ["p6"], "通书:links/0": []})  # 第 8 页那条没有牵到
        self.assertIn("拆并过", doubtful["通书:links/0"][0])
        # 照录、对校拿的仍是识书原话，纠正不进去
        self.assertNotIn("thirty-one", str(d.shared_notes(self.store)))
        self.assertIn("不是照录时要照着写的字", self.file.read_text(encoding="utf-8"))
        # 检索查得到，出处说得清；旧网页那一版没有这些
        hit = search.search(self.store, "thirty-one", kinds=["书情"])["hits"][0]
        self.assertEqual((hit["object"]["kind"], hit["pages"], hit["place"]), ("book_profile", [5], "书情·后来的纠正，读者改过的原文；原书第 5 页"))
        self.assertEqual(search.item_now(self.store, "book_profile", "book", hit["object"]["part"]).text, changed[f"原文:{thirty}"][0])
        self.assertEqual(search.search(self.store, "thirty-one", kinds=["书情"], version="v0001")["total"], 0)
        # 整版退回去，这些就都不在了，文件也跟着
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        self.assertEqual(front_desk.corrections(self.store), [])
        self.assertNotIn("后来的纠正", self.file.read_text(encoding="utf-8"))

    def text(self, sid: str) -> str:
        segments = {s["segment_id"]: s for s in self.now.snapshot["segments"]}
        return front_desk.readable(segments[sid]["text"], segments)

    def test_observations_the_facts_contradict(self) -> None:
        """识书说空白的页抄出了字；通书的头尾段没有了；通书疑心的地方复看说原样不错。"""
        scout = self.store.get_adopted_artifact("book", artifact_kind="scout").content
        self.store.save_and_adopt_artifact(artifact_id="book", artifact_kind="scout", content={**scout, "blank_pages": ["p2", "p4"]})
        last = self.now.snapshot["segments"][-1]["segment_id"]
        self.do({"do": "删", "id": last, "seen": self.seen(last)})
        real = self.store.get_artifact_by_version_id

        def kept(version_id):
            rec = real(version_id)
            return dataclasses.replace(rec, content={**rec.content, "action": "维持"}) if rec.content.get("action") == "插入" else rec

        with mock.patch.object(self.store, "get_artifact_by_version_id", side_effect=kept):
            got = self.fixes(front_desk.DOUBTFUL)
        self.assertEqual({k: v[1] for k, v in got.items()}, {
            "识书空白:p4": ["p4"], "识书:notes/1": ["p8"], "通书:parts/3": [], "通书:doubts/0": ["p6"]})
        self.assertIn("复看过原页，原样不错，不作数", got["通书:doubts/0"][0])

    def test_the_library_shows_what_the_book_is_called_now(self) -> None:
        library = self.tmp / "图书馆"
        old = self.now.title
        case = casebook.add(library, self.store, obj={"kind": "segment", "id": self.sid(WRECK), "part": ""}, quote="fourth of March",
                            problem="题", practice="做", lesson="训", conditions="条")
        self.rename("改书名", "守灯人")

        class Same:  # 测试里书一直开着，直接借用
            def __enter__(_): return self.store
            def __exit__(_, *exc): return False

        (row,) = casebook.look(library, copies=lambda book_id: [Path(self.store.book_dir)], reading=lambda place: Same())
        self.assertEqual((row["case_id"], row["source"]["title"], row["source_title_now"], row["usable"]), (case.case_id, old, "守灯人", True))


class TestBeforeDelivery(ReviseBook):
    def test_names_given_before_translation_reach_the_file(self) -> None:
        self.at_quote()
        self.assertTrue(quote.set_names(self.store, title="守灯人", names=[("Swallow", "燕子船", None)]))
        text = self.store.read_book_profile()
        self.assertIn("- 中文书名：守灯人；原来写的是", text)
        self.assertIn("- Swallow（船）：燕子船；原来写的是“燕子号”", text)


if __name__ == "__main__":
    unittest.main()
