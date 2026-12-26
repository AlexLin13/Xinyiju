"""重读、补定名和断在半路的几处险。

都用八页小书、小页图，从业务入口走；书外实收作账。
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import StagedBook, orders, unittest
from xinyiju import book_app
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import d_phase, front_desk, quote
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG
from xinyiju.d_deliver import deliver, read_snapshot


class RereadCase(StagedBook):
    def reread(self) -> dict:
        """第 7 页没抄出来，确认重读，办到这一趟的头。"""
        offer = quote.make_quote(self.store, gaps="重读")
        quote.accept_quote(self.store, offer["token"], gaps="重读")
        return self.read()

    def change_answers(self) -> dict:
        """这条测试自己改一份回件册，不碰别的测试共用的。"""
        self.fake.book = copy.deepcopy(self.fake.book)
        return self.fake.book.data

    def chapter(self) -> str:
        return next(s["segment_id"] for s in read_snapshot(self.store)["segments"] if s["text"].startswith("CHAPTER I."))


class TestReread(RereadCase):
    def test_a_change_reaching_the_next_page_is_rechecked_not_blocked(self) -> None:
        """重读第 7 页时发现第 8 页开头漏了一段：补进去以后第 8 页要补查，闸得放行，不能停在没有单子可确认的地方。"""
        self.at_quote()
        data = self.change_answers()
        data["对校"].append({"page_id": "p7", "段": "The light burned", "quote": "", "position": "这段之后", "除非已有": "Also sold here",
                            "issue": "后一页开头漏了一行", "evidence": "第 8 页顶上"})
        data["读页复看"].append({"issue含": "后一页开头漏了一行", "action": "插入", "插在": "The light burned", "印在": "p8", "填": {
            "insert_role": "正文", "insert_text": "Also sold here.", "insert_belongs_to": [], "reason": "原页有"}})
        full = self.reread()
        self.assertIn("Also sold here.", [s["text"] for s in full["segments"]])
        self.assertEqual(orders(self.fake)[-2:], ["rc3_p8", "rc3_p8"])
        # 没被牵到的页照旧不准
        self.assertIn("第 1 页不在准许对校的页里", cm.refusal(self.store, "proofread", ["p1"], {"page_images": ["page_img_p1"]}))

    def test_a_page_never_finished_checking_elsewhere_is_not_redone(self) -> None:
        """第 1 页正式读页时没对校成。只授权重读第 7 页，就不许顺手再办第 1 页。"""
        self.staged(sample="海港小书")
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        real = type(self.fake.book)._proofread

        def broken(book, request, ctx):
            return "看不成" if request.units[0].unit_id == "p1" else real(book, request, ctx)

        with mock.patch.object(type(self.fake.book), "_proofread", broken):
            self.assertEqual(self.read()["page_progress"]["p1"]["proofread_state"], "没能办完")
        quote.name_book(self.store, self.disp)
        sent = len(orders(self.fake))
        full = self.reread()
        self.assertEqual({o for o in orders(self.fake)[sent:]}, {"tr3_p7", "pf3_p6", "pf3_p7"})
        self.assertEqual(full["page_progress"]["p1"]["proofread_state"], "没能办完")

    def test_reread_refuses_a_leftover_review_outside_the_affected_pages(self) -> None:
        """重读第 2 页只允许它的有关页图，不能拿旧委托读第 4 页疑问及第 5 页。"""
        self.staged()
        self.to_start_offer()
        asked = {"pages": ["p2", "p3", "p4"]}
        front_desk.accept_start(self.store, front_desk.start_offer(self.store, **asked)["token"], **asked)
        self.read()
        quote.name_book(self.store, self.disp)
        look = {"page_images": ["page_img_p4", "page_img_p5"]}
        c = cm.current(self.store)
        with d.writing(self.store) as w:
            w.save("commission", "book", {**c, "stage": cm.REREADING}, "test")
            d_phase.open_phase(w, d_phase.REREAD, ["p2"])
        self.assertIn("没有准许看", cm.refusal(self.store, "reading_review", ["Q1"], look))
        self.assertIsNone(cm.refusal(self.store, "reading_review", ["Q2"], {
            "page_images": ["page_img_p2", "page_img_p3"],
        }))
        self.assertIn("不在准许抄的页里", cm.refusal(self.store, "transcribe", ["p5"], {"full_page": "page_img_p5"}))

    def test_reread_leaves_an_unrelated_old_doubt_on_the_book(self) -> None:
        self.at_quote()
        page = "p1"
        segment = next(s for s in read_snapshot(self.store)["segments"] if page in s["pages"])
        doubt_id = f"Q{d.next_doubt_number(self.store)}"
        with d.writing(self.store) as w:
            w.save("program_doubt", doubt_id, {
                "doubt_id": doubt_id, "source_kind": "apply", "target_kind": "segment",
                "segment_id": segment["segment_id"], "page_id": page, "pages": [page],
                "cycle": d_phase.current(self.store).cycle(d_phase.LEFT), "position": "这段之内",
                "quote": "", "issue": "补查新留下的疑问", "evidence": "第 1 页",
            }, "test")
        full = self.reread()
        self.assertIn(doubt_id, {d["doubt_id"] for d in full["unreviewed_doubts"]})
        self.assertNotIn("rv21a_p1", orders(self.fake))

    def test_still_unsure_is_not_washed_away_by_a_second_reading(self) -> None:
        """试读时复看仍拿不准的页，正式读页再对校没有再提，不能改口说没发现疑问。"""
        self.staged(sample="海港小书")
        data = self.change_answers()
        rule = next(r for r in data["读页复看"] if r.get("quote含") == "for thirteen years")
        rule.update(action="仍拿不准", 填={"reason": "看不清"})
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        data["对校"].clear()
        full = self.read()
        self.assertIn("pf2_p5", orders(self.fake))
        self.assertEqual(full["page_progress"]["p5"]["proofread_state"], "复看后仍拿不准")


class TestReaderTitles(RereadCase):
    def replace(self, old: str, new: str | None) -> None:
        """题名段换一版；给了新号就照并段那样旧号退役、新号写明来源。然后重新交底本。"""
        seg = d.adopted(self.store, "segment")[old]
        with d.writing(self.store) as w:
            if new is None:
                w.save("segment", old, seg, "test")
            else:
                w.save("segment", old, {**seg, "retired": True}, "test")
                w.save("segment", new, {**seg, "segment_id": new, "derived_from": [old]}, "test")
                ids = d.adopted(self.store, "segment_order")["book"]["segment_ids"]
                w.save("segment_order", "book", {"segment_ids": [new if x == old else x for x in ids]}, "test")
        deliver(self.store, DEFAULT_PAGE_IMAGE_CONFIG)
        self.assertEqual(front_desk.step(self.store), front_desk.NAMING)
        quote.name_book(self.store, self.disp)

    def test_naming_again_never_overrides_the_reader(self) -> None:
        self.at_quote()
        sid = self.chapter()
        quote.set_names(self.store, titles={sid: "头一章"})

        def row(which: str) -> dict:
            return next(t for t in quote.table(self.store)["titles"] if t["segment_id"] == which)

        kept = row(sid)["text"]
        self.replace(sid, None)
        self.assertEqual((row(sid)["text"], row(sid)["by"]), (kept, "读者"))
        self.replace(sid, "U0091")
        self.replace("U0091", "U0092")  # 换过两次号，还认得是读者定的那一条
        self.assertEqual((row("U0092")["text"], row("U0092")["by"]), (kept, "读者"))
        self.assertNotIn(sid, [t["segment_id"] for t in quote.table(self.store)["titles"]])


class TestPartsFollowTheirSegments(unittest.TestCase):
    """通书认定各部分以后，头一段被拆开或者并了又并，这一部分照旧从那里起。"""

    def split(self, order: list[str], parents: dict[str, list[str]]) -> list[tuple]:
        said = {"parts": [{"first": "U1", "last": "U4", "use": "出版事务", "name": "版权页"},
                          {"first": "U5", "last": "U9", "use": "阅读内容", "name": "正文"}]}
        store = SimpleNamespace(get_adopted_artifact=lambda *_, **__: SimpleNamespace(content=said))
        every = {s: {"derived_from": parents.get(s, []), "retired": s not in order} for s in {*order, *parents, "U1", "U5"}}
        snapshot = {"pages": [{"page_id": "p1", "source_page_no": 1}], "segments": [{"segment_id": s, "pages": ["p1"]} for s in order]}
        with mock.patch.object(quote.d, "adopted", return_value=every):
            return [(p["name"], p["segment_ids"], p["translate"]) for p in quote.parts(store, snapshot)]

    def test_split_and_merged_twice(self) -> None:
        self.assertEqual(self.split(["U1", "U20", "U21", "U6"], {"U20": ["U5"], "U21": ["U5"]}),
                         [("版权页", ["U1"], False), ("正文", ["U20", "U21", "U6"], True)])
        self.assertEqual(self.split(["U1", "U30", "U7"], {"U20": ["U5", "U6"], "U30": ["U20", "U8"]}),
                         [("版权页", ["U1"], False), ("正文", ["U30", "U7"], True)])
        self.assertEqual(self.split(["U1", "U5"], {}), [("版权页", ["U1"], False), ("正文", ["U5"], True)])


class TestBrokenOff(StagedBook):
    def test_naming_received_but_not_yet_written_is_not_sent_again(self) -> None:
        self.staged(sample="海港小书")
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.read()
        with mock.patch.object(quote, "_settle", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            quote.name_book(self.store, self.disp)
        self.reopen()
        self.assertTrue(quote.name_book(self.store, self.disp))
        self.assertEqual([o for o in orders(self.fake) if o.startswith("nm")], ["nm1_book"])
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_QUOTE)

    def test_the_title_is_saved_with_the_book(self) -> None:
        """书夹就位以后马上断掉，读者给的书名也已经在译名表里；写不进表的书名在建书以前就拒。"""
        book, ledger = self.tmp / "书", self.tmp / "账.sqlite3"
        code, said = f.command("委托", "海港小书", book, "--书名", "名" * 201, "--收件记录", ledger)
        self.assertEqual((code, book.exists()), (2, False), said)
        with mock.patch.object(book_app, "_writing", side_effect=KeyboardInterrupt):
            f.command("委托", "海港小书", book, "--书名", "灯塔", "--收件记录", ledger)
        with book_app.reading(book) as store:
            self.assertEqual(front_desk.reader_title(store), "灯塔")

    def test_mistakes_are_refused_not_reported_as_a_breakdown(self) -> None:
        self.at_quote()
        folder = self.store.book_dir
        self.disp.close(), self.fake.close(), self.store.close()
        for argv in (("报价", folder, "--不译", "U9999"), ("改名", folder, "--题名", "U9999=x")):
            code, said = f.command(*argv)
            self.assertEqual(code, 2, said)
            self.assertIn("U9999", said)

    def test_large_amounts_are_printed_in_full(self) -> None:
        self.assertEqual([book_app._units(n) for n in (1_234_567_000, 10_000, 1_500, 0)], ["1234567", "10", "1.5", "0"])


if __name__ == "__main__":
    unittest.main()
