"""停在注释、导读中间，或者写好以后，读者改名。改名是准许的，改完要办得到网页，不多花钱，也不带着旧译名出去。

海港小书、小页图，每条从报价办起，合起来约五秒。
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.h_books import ANSWERS
from tests.n_books import NoteBook
from tests.r_books import ReviseBook
from tests.test_translate.test_names import NamesCase
from tests.test_translate.test_notes import LAMP, LOG, PETREL
from xinyiju import e_publish, n_flow, n_state, quote
from xinyiju.config import FoundationConfig


class TestRenamedInTheMiddleOfNotes(NamesCase):
    def finish(self) -> str | None:
        if self.go() is None or not n_flow.annotate_book(self.store, self.disp):
            return None
        try:
            return e_publish.make_web(self.store, new=True).web_version
        except e_publish.NeedsConfirmation as asked:
            return e_publish.make_web(self.store, new=True, confirm=asked.token).web_version

    def stopped_at(self, order_id: str) -> None:
        """这张单开出了还没发，书停下；关掉再开。"""
        ReviseBook.no_real_pages(self)
        self.opened()
        real = self.disp.create_work_order

        def create(**kwargs):
            real(**kwargs)
            if kwargs["order_id"] == order_id:
                self.disp.stop_book()

        with mock.patch.object(self.disp, "create_work_order", create):
            self.assertIsNone(self.finish())
        self.reopen()

    def test_renamed_while_the_plan_waits_to_be_sent(self) -> None:
        """统筹单开出没发就停了，读者改一个译名再继续：现在报“材料对不上，不能接着发”，改回去也没用，书再也办不完。"""
        self.stopped_at("np_book")
        self.assertTrue(quote.set_names(self.store, names=[("Aldenbrook", "老溪镇", None)]))
        self.disp.resume_book()
        self.assertEqual(self.finish(), "v0001")

    def test_retitled_while_the_guide_waits_to_be_sent(self) -> None:
        """导读单开出没发就停了，读者只改了书名：同样卡死。"""
        self.stopped_at("gd_book")
        self.assertTrue(quote.set_names(self.store, title="新书名"))
        self.disp.resume_book()
        self.assertEqual(self.finish(), "v0001")

    def told(self, orders: str) -> list[str]:
        """书外实收里，单号以这几个字开头的。"""
        return [r["order_id"] for r in self.fake.get_received_requests() if r["order_id"].startswith(orders)]

    def test_only_what_still_says_the_old_name_is_done_again(self) -> None:
        """写好、付过钱以后改名：字里写着旧译法的那一条注重写重审，别的注和导读都照用，不重派。"""
        book = type(self.answers())
        real = book._note_write

        def write(this, request, ctx):
            place = next((g["translation"] for g in ctx.get("glossary", []) if g["source"] == "Aldenbrook"), "")
            reply = real(this, request, ctx)
            for n in reply["notes"]:
                if n["topic_id"] == "A0002":
                    n["text"] = f"{place}的守灯人都要留一本日志。"
            return reply

        with mock.patch.object(book, "_note_write", write):
            self.stopped_at("na_1")
            guides, notes = self.told("gd_"), self.told("nw_")
            self.assertTrue(quote.set_names(self.store, names=[("Aldenbrook", "老溪镇", None)]))
            self.disp.resume_book()
            self.assertEqual(self.finish(), "v0001")
        self.assertEqual(self.told("gd_"), guides)
        self.assertEqual(self.told("nw_"), [*notes, "nw_A0002"])
        self.assertEqual(self.told("na_"), ["na_1_2"])  # 停着没发的那张作废，新的一张审的是新稿
        got = n_state.annotations(self.store)
        self.assertEqual({n.note_id: n.text for n in got.notes}["A0002"], "老溪镇的守灯人都要留一本日志。")
        self.assertTrue({"A0001", "A0002"} <= {n.note_id for n in got.notes})
        self.assertIsNotNone(got.guide)

    def test_a_new_title_and_back_again_does_not_throw_the_paid_guide_away(self) -> None:
        """导读里没有写书名：只改书名，或者改了又改回来，写好的导读都不作废。"""
        book = type(self.answers())
        real = book._guide

        def guide(this, request, ctx):
            reply = real(this, request, ctx)
            return {**reply, "paragraphs": [p.replace("《海港书》", "这本书") for p in reply["paragraphs"]]}

        with mock.patch.object(book, "_guide", guide):
            self.stopped_at("na_1")
            paid = self.told("gd_")
            for title in ("新书名", "海港书"):
                self.assertTrue(quote.set_names(self.store, title=title))
            self.disp.resume_book()
            self.assertEqual(self.finish(), "v0001")
        self.assertEqual(self.told("gd_"), paid)
        self.assertIsNotNone(n_state.annotations(self.store).guide)

    def test_renamed_after_everything_landed_but_before_the_web(self) -> None:
        """导读里写着旧书名，落下来以后、出网页以前改了：只重写重审导读，注不动，成品上没有旧书名。"""
        ReviseBook.no_real_pages(self)
        self.opened()
        self.assertIsNotNone(self.go())
        self.assertTrue(n_flow.annotate_book(self.store, self.disp))
        before = n_state.annotations(self.store)
        self.assertIn("《海港书》", before.guide.paragraphs[0])
        notes = self.told("nw_")
        self.assertTrue(quote.set_names(self.store, title="灯塔书"))
        book = type(self.answers())
        real = book._guide
        with mock.patch.object(book, "_guide", lambda this, request, ctx: json.loads(
                json.dumps(real(this, request, ctx), ensure_ascii=False).replace("海港书", ctx["book_info"]["title"]))):
            self.assertEqual(self.finish(), "v0001")
        now = n_state.annotations(self.store)
        self.assertIn("《灯塔书》", now.guide.paragraphs[0])
        self.assertEqual((now.notes, self.told("nw_")), (before.notes, notes))
        self.assertEqual(self.told("na_")[-1], "na_2")
        self.assertEqual([u["unit_id"] for u in self.disp.get_work_order("na_2")["target_units"]], ["guide"])

    def answers(self):
        """样书的回件册。"""
        return next(b for b in ANSWERS.values() if b.name == "海港小书")


class TestOldOrders(NoteBook):
    def test_an_order_from_an_older_version_of_the_program_is_finished(self) -> None:
        """旧版拟的单（译名带备注、没有全书译文、分组也不同）停在半路，换了新版接着办到底。

        没发过的作废另开，照新的拟法发；发过的照原来那张办完，不拿新的拟法去比，也不把书卡死。
        """
        kinds = {"nw_A0001": n_state.WRITE, "gd_book": n_state.INTRO, "na_1": n_state.AUDIT}
        for order_id, sent in (("nw_A0001", False), ("gd_book", False), ("na_1", True)):
            with self.subTest(order_id=order_id, sent=sent):
                self.setUp()
                self.open_noted()
                now = dict(n_flow._SHEETS)

                def old(kind):
                    def build(text, facts, config, fit):
                        made = now[kind](text, facts, FoundationConfig(notes_per_order=1), fit)
                        return {name: x._replace(materials={**{k: v for k, v in x.materials.items() if k != "book_text"}, "glossary": text.naming["glossary"]})
                                for name, x in made.items()}
                    return build

                # 导读和写注同一轮派，跟着写注那一步拟出来：旧拟法要换在拟它的地方，不然开出来的就是新拟法的单，没有什么可作废
                with mock.patch.dict(n_flow._SHEETS, {kinds[order_id]: old(kinds[order_id])}) if order_id != "gd_book" \
                        else mock.patch.object(n_flow, "_intro", old(n_state.INTRO)):
                    self.stop_at(order_id, sent=sent)
                self.assertTrue(self.annotate())
                self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})
                self.assertEqual(self.disp.get_work_order(order_id)["status"], "completed" if sent else "voided")
                remarks = [r["order_id"] for r in self.requests() if any(g["source"] == "Swallow" and "scope" in g for g in r["step_context"].get("glossary", []))
                           and r["process_name"] != "note_plan"]
                self.assertEqual(set(remarks), {order_id} if sent else set())
                self.assertEqual(self.publish().web_version, "v0001")


if __name__ == "__main__":
    unittest.main()
