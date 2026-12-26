"""直接改书：记号来回换、一批一起落、拆并改挂以后全书对得上。

都用五页主例，一个进程搭一次；真出网页，出一版约四分之一秒。预期手写，看库里的成果和磁盘上的网页。预计 15 秒以内。
重放的坏件在 test_translate/test_r_state，出版、重做、退回在 test_r_versions。
"""

from __future__ import annotations

import re
import threading
import unittest
from unittest import mock

from tests.r_books import FiveCase
from tests.test_integration.test_e_publish import files_of, shown_text, version
from xinyiju import e_state, edition, r_edit, r_make, r_state
from xinyiju.d_draft import Draft, adopted
from xinyiju.e_publish import NeedsConfirmation
from xinyiju.storage import BookStore


class TestWords(FiveCase):
    def test_free_local_and_published(self) -> None:
        store = self.book()
        before, money, first = self.versions(store), store.recompute_summary(), files_of(version(store, "v0001"))
        text = "读者写的 <b>&\n第二行。\t末尾  "
        done = r_edit.edit(store, [self.look(store, "U0002", text), self.look(store, "U0021", "母猩猩。")])
        self.assertEqual((done.number, done.source_changed), (1, False))
        after = self.versions(store)
        self.assertEqual({k for k in before if after[k] != before[k]}, {("translation", "U0002"), ("translation", "U0021")})
        self.assertTrue(r_state.waiting(store))
        self.assertEqual(r_make.make(store).web_version, "v0002")
        self.assertFalse(r_state.waiting(store))
        self.assertIsNone(r_make.make(store))
        self.assertEqual((shown_text(self.html(store, "v0002"), "U0002"), shown_text(self.html(store, "v0002"), "U0021")), (text, "母猩猩。"))
        self.assertEqual(files_of(version(store, "v0001")), first)
        now = edition.current(store)
        self.assertEqual(now.protected, {"译文:U0002": "", "译文:U0021": ""})
        left = {k: v for k, v in store.recompute_summary().items() if "artifact" not in k}  # 一次没发，一分没花
        self.assertEqual(left, {k: v for k, v in money.items() if "artifact" not in k})
        self.assertIn("total_attempts", left)
        self.assertIsNone(r_edit.edit(store, [self.look(store, "U0002", text)]))  # 一样的不算改
        self.assertEqual(len(adopted(store, "revision")), 1)

    def test_a_batch_with_one_stale_item_changes_nothing(self) -> None:
        store = self.book()
        items = [self.look(store, sid, f"新的{sid}。") for sid in ("U0001", "U0002", "U0004")]
        r_edit.edit(store, [self.look(store, "U0002", "另一个窗口先改了。")])
        before = self.versions(store)
        with self.assertRaises(r_edit.Outdated) as caught:
            r_edit.edit(store, items)
        self.assertEqual(caught.exception.items, ["U0002"])
        for wrong in ([{**items[0], "seen": None}], [items[0], items[0]], [{**items[0], "do": "乱写"}], [{**items[0], "text": " "}], []):
            with self.subTest(wrong), self.assertRaises((ValueError, r_edit.Outdated)):
                r_edit.edit(store, wrong)
        self.assertEqual(self.versions(store), before)

    def test_two_windows_one_wins(self) -> None:
        store = self.book()
        item, said = self.look(store, "U0002"), []

        def window(n: int) -> None:
            with_own = BookStore.open_book(store.book_dir)
            try:
                said.append(r_edit.edit(with_own, [{**item, "text": f"窗口{n}。"}]).number)
            except r_edit.Outdated:
                said.append("过期")
            finally:
                with_own.close()

        threads = [threading.Thread(target=window, args=(n,)) for n in (1, 2, 3)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(map(str, said)), ["1", "过期", "过期"])
        self.assertEqual(len(edition.current(store).states["U0002"].versions), 2)

    def test_deleting_a_note_number_asks_first(self) -> None:
        store = self.book()
        words = self.words(store, "U0007")
        self.assertIn("[[注:U0009]]", words)
        item = self.look(store, "U0007", words.replace("[[注:U0009]]", ""))
        before = self.versions(store)
        with self.assertRaisesRegex(r_edit.NeedsYes, "〔注 20〕.*书末") as caught:
            r_edit.edit(store, [item])
        with self.assertRaises(r_edit.NeedsYes):
            r_edit.edit(store, [item], confirm="0" * 12)
        self.assertEqual(self.versions(store), before)
        r_edit.edit(store, [item], confirm=caught.exception.token)
        now = edition.current(store)
        self.assertEqual(now.snapshot["reader_marks"], {"U0007": []})
        r_make.make(store)
        html = self.html(store, "v0002")
        self.assertIn('data-seg="U0009"', html.split('<section class="notes">')[1])
        self.assertNotIn("20", re.findall(r'class="ref"[^>]*><sup>([^<]*)', html))
        # 再写回来，有效记号又和原文一样；多写一个不行
        shown = r_edit.to_reader(words, r_edit.labels([words], {"U0009": "20"}))
        r_edit.edit(store, [self.look(store, "U0007", shown)])
        self.assertEqual((self.words(store, "U0007"), edition.current(store).snapshot["reader_marks"]), (words, {}))
        with self.assertRaisesRegex(ValueError, "多写了"):
            r_edit.edit(store, [self.look(store, "U0007", shown + "〔注 20〕")])

    def test_closing_one_unreadable_spot(self) -> None:
        store = self.book()
        words = self.words(store, "U0012")
        gaps = r_edit.marks_in(words)
        self.assertEqual(gaps, ["[[缺:G0004]]"])
        r_edit.edit(store, [self.look(store, "U0012", words.replace(gaps[0], "九"))])
        now = edition.current(store)
        self.assertEqual(now.snapshot["closed_gaps"], ["G0004"])
        self.assertIn("G0004", [g["gap_id"] for g in now.snapshot["gaps"]])  # 原文里照样看得到这一处
        r_make.make(store)
        about = [self.html(store, v).split('data-item="看不清"')[1].split("</dd>")[0] for v in ("v0001", "v0002")]
        count = [int(re.search(r"共 (\d+) 处", x).group(1)) for x in about]
        self.assertEqual(count[0] - count[1], 1)

    def test_only_the_named_spot_is_swapped(self) -> None:
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0002", "老罗见了老罗，喊老罗。")])
        with self.assertRaisesRegex(ValueError, "3 处"):
            r_edit.edit(store, [self.look(store, "U0002", do="换字", old="老罗", new="罗伊")])
        r_edit.edit(store, [self.look(store, "U0002", do="换字", old="老罗", new="罗伊", at=2)])
        self.assertEqual(self.words(store, "U0002"), "老罗见了罗伊，喊老罗。")


class TestSource(FiveCase):
    def test_source_edit_pins_a_new_draft_and_keeps_every_other_letter(self) -> None:
        store = self.book()
        sealed = e_state.sealed_version(store)
        old = Draft(store)
        text = old.segments["U0003"]["text"]
        new = text.replace("they are only ignorant", "they are but ignorant").replace("beasts.", "beasts!") + " Added."
        r_edit.edit(store, [self.look(store, "U0003", new, "改原文")])
        now = edition.current(store)
        self.assertNotEqual(now.snapshot["snapshot_version_id"], sealed)
        self.assertEqual(e_state.sealed_version(store), sealed)
        seg = {s["segment_id"]: s for s in now.snapshot["segments"]}
        self.assertEqual((seg["U0003"]["text"], seg["U0003"]["pages"]), (new, ["p1", "p2"]))
        body = Draft(store).body("U0003")
        mine = [body.text[a:b] for a, b, src in body.spans() if src is not None and src.source_kind == "review_decision"]
        self.assertLess(sum(map(len, mine)), 20)  # 只有真改的那几个字算读者写的
        self.assertEqual({s: v for s, v in ((x["segment_id"], x["version_id"]) for x in now.snapshot["segments"]) if s != "U0003"},
                         {s: v.version_id for s, v in store.list_adopted_artifacts(artifact_kind="segment").items() if s != "U0003"})
        r_make.make(store)
        self.assertIn("they are but ignorant", self.html(store, "v0002"))
        self.assertIn("they are only ignorant", self.html(store, "v0001"))

    def test_split_then_join_to_the_third_keeps_what_the_reader_fixed(self) -> None:
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0003", "读者改定的前半。读者改定的后半。")])
        body = Draft(store).body("U0003")
        done = r_edit.edit(store, [self.look(store, "U0003", do="拆", source_from="But I think, again,", words_from="读者改定的后半")])
        self.assertTrue(done.source_changed)
        order = [s["segment_id"] for s in edition.current(store).snapshot["segments"]]
        self.assertEqual(order[:5], ["U0001", "U0002", "U0023", "U0024", "U0004"])
        front, back = Draft(store).body("U0023"), Draft(store).body("U0024")
        self.assertEqual(front.text + back.text, body.text)
        self.assertEqual(sorted(front.source_blocks + back.source_blocks, key=str), sorted(body.source_blocks, key=str))
        seen = self.seen(store)
        r_edit.edit(store, [{"do": "并", "id": "U0024", "next": "U0004", "seen": seen["U0024"], "seen_next": seen["U0004"]}])
        store = self.reopen(store)
        now = edition.current(store)
        order = [s["segment_id"] for s in now.snapshot["segments"]]
        self.assertEqual(order[:5], ["U0001", "U0002", "U0023", "U0025", "U0005"])
        self.assertEqual(self.words(store, "U0023"), "读者改定的前半。")
        self.assertTrue(self.words(store, "U0025").startswith("读者改定的后半。〔假译〕"))
        for sid in ("U0023", "U0025"):
            self.assertIn("整段都算你改定的", now.protected[f"译文:{sid}"])
        self.assertEqual(adopted(store, "segment")["U0025"]["derived_from"], ["U0024", "U0004"])
        self.assertTrue(all(adopted(store, "segment")[s]["retired"] for s in ("U0003", "U0004", "U0024")))
        r_make.make(store)
        html = self.html(store, "v0002")
        self.assertNotIn('data-seg="U0003"', html)
        self.assertEqual(shown_text(html, "U0023"), "读者改定的前半。")

    def test_split_without_words_leaves_the_second_half_untranslated(self) -> None:
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0004", do="拆", source_from="I am but too ready")])
        now = edition.current(store)
        self.assertEqual([(now.states[s].state, now.states[s].translation_version_id is None) for s in ("U0023", "U0024")],
                         [("译成", False), ("没译成", True)])
        with self.assertRaises(NeedsConfirmation) as asked:  # 新冒出来的缺项要问
            r_make.make(store)
        r_make.make(store, confirm=asked.exception.token)
        with self.assertRaisesRegex(ValueError, "只有一段有译文"):
            seen = self.seen(store)
            r_edit.edit(store, [{"do": "并", "id": "U0023", "next": "U0024", "seen": seen["U0023"], "seen_next": seen["U0024"]}])
        r_edit.edit(store, [self.look(store, "U0024", "补上的译文。")])
        self.assertEqual(edition.current(store).states["U0024"].state, "译成")
        r_make.make(store)
        r_edit.edit(store, [self.look(store, "U0024", "再改。")])

    def test_a_note_across_two_pages_moves_to_another_paragraph(self) -> None:
        """原注 24 印在第 3、4 页，注号从 U0008 挪到 U0007：两边原文译文、网页跳转、书末跳回都跟着走，注的正文不动。"""
        store = self.book()
        before, seen = self.versions(store), self.seen(store)
        item = {"do": "改挂", "id": "U0013", "seen": seen["U0013"], "from": "U0008", "seen_from": seen["U0008"],
                "to": "U0007", "seen_to": seen["U0007"], "after_source": "navigation of the Red Sea"}
        with self.assertRaises(r_edit.Outdated):
            r_edit.edit(store, [{**item, "seen_to": "0.1.1"}])
        r_edit.edit(store, [item])
        texts = {s: Draft(store).segments[s]["text"] for s in ("U0007", "U0008")}
        self.assertTrue(texts["U0007"].startswith("navigation of the Red Sea[[注:U0013]]"))
        self.assertNotIn("U0013", texts["U0008"] + self.words(store, "U0008"))
        self.assertTrue(self.words(store, "U0007").endswith("[[注:U0013]]"))
        self.assertEqual(edition.current(store).snapshot["reader_marks"], {})
        r_make.make(store)
        html = self.html(store, "v0002")
        refs = re.findall(r'id="(ref-\d+)" href="#(s-\d+)"', html.split('<section class="notes">')[0])
        self.assertEqual([t for _, t in refs][:3], ["s-9", "s-13", "s-10"])
        note = html.split('data-seg="U0013"')[1].split("</section>")[0]
        self.assertIn(f'href="#{refs[1][0]}"', note)
        after = self.versions(store)
        self.assertEqual({k for k in before if after[k] != before[k] and k[0] in ("segment", "translation")},
                         {(k, s) for k in ("segment", "translation") for s in ("U0007", "U0008")})

    def test_joined_notes_and_new_order(self) -> None:
        """两条原注并成一条：指着它们的注号、有效记号都换新号；调序只动次序。"""
        store = self.book()
        seen = self.seen(store)
        r_edit.edit(store, [{"do": "并", "id": "U0010", "next": "U0011", "seen": seen["U0010"], "seen_next": seen["U0011"]}])
        self.assertEqual(Draft(store).segments["U0008"]["text"].count("[[注:U0023]]"), 2)
        self.assertEqual(self.words(store, "U0008").count("[[注:U0023]]"), 2)
        r_edit.edit(store, [self.look(store, "U0002", do="调序", after="")])
        self.assertEqual([s["segment_id"] for s in edition.current(store).snapshot["segments"]][:2], ["U0002", "U0001"])
        r_make.make(store)
        for wrong in (dict(do="调序", after="U9999"), dict(do="拆", source_from="没有这几个字"), dict(do="改归属", belongs_to=["U0002"]),
                      dict(do="并", next="U0005", seen_next=self.seen(store)["U0005"])):
            with self.subTest(wrong), self.assertRaises(ValueError):
                r_edit.edit(store, [self.look(store, "U0002", **wrong)])

    def test_joining_where_a_seam_was_seen_but_never_sewn(self) -> None:
        """看出来过、当时没接上的骑缝：并段时用它的号和接法，断开的词接成一个；一头没记是哪一块的，看那几个字。"""
        store = self.book()
        order = Draft(store).body("U0007").source_blocks[0]
        seam = {"seam_id": "S009", "boundary_id": "p2_p3", "prev_page_id": "p2", "next_page_id": "p3", "prev_pos": "页底", "prev_role": "正文",
                "prev_tail": "within the insti-", "next_pos": "页顶", "next_role": "正文", "next_head": "navigation of", "join_mode": "去掉连字符直接接",
                "prev_block_ref": None, "next_block_ref": order.to_dict(), "applied": False, "unapplied_reason": "半章没落"}
        real = r_edit.d.adopted
        seen = self.seen(store)
        item = {"do": "并", "id": "U0006", "next": "U0007", "seen": seen["U0006"], "seen_next": seen["U0007"]}
        with mock.patch.object(r_edit.d, "adopted", lambda s, kind: {**real(s, kind), **({"S009": seam} if kind == "seam" else {})}):
            self.assertIn("instinavigation of", r_edit.preview(store, [item])["said"][0])
            other = r_edit.preview(store, [{**item, "join": "加一个空格接"}])
            self.assertIn("insti- navigation of", other["said"][0])
            r_edit.edit(store, [item])
        self.assertIn("within the instinavigation of the Red Sea", Draft(store).segments["U0023"]["text"])
        done = adopted(store, "seam")["S009"]
        self.assertEqual((done["applied"], done["unapplied_reason"], done["prev_block_ref"]["page_id"]), (True, None, "p2"))
        r_make.make(store)
        # 对不上的照老办法加空格，断在连字符上的提醒一句
        store = self.book()
        done = r_edit.edit(store, [item])
        self.assertIn("insti- navigation", Draft(store).segments["U0023"]["text"])
        self.assertIn("去掉连字符直接接", done.hints[0])

    def test_preview_writes_nothing(self) -> None:
        store = self.book()
        words, before = self.words(store, "U0007"), self.versions(store)
        item = self.look(store, "U0007", words.replace("[[注:U0009]]", ""))
        seen = r_edit.preview(store, [item])
        self.assertEqual((len(seen["changes"]), seen["changes"][0]["id"], len(seen["asks"])), (1, "U0007", 1))
        self.assertIn("〔注 20〕", seen["changes"][0]["before"]["words"])
        self.assertNotIn("〔注 20〕", seen["changes"][0]["after"]["words"])
        self.assertEqual(self.versions(store), before)
        r_edit.edit(store, [item], confirm=seen["token"])


if __name__ == "__main__":
    unittest.main()
