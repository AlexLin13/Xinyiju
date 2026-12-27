"""定名、正式报价和按它开译。

用八页海港小书，从业务入口走；派出去什么以书外实收的请求为准，不看程序自己的说法。
"""

from __future__ import annotations

import json
from unittest import mock

from tests.h_books import StagedBook, orders, unittest
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import app_annex, d_phase, e_state, front_desk, quote
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.resume import BookRunner


class QuoteCase(StagedBook):
    def requests(self, *processes: str) -> list[dict]:
        return [json.loads(r["request_payload_json"]) if "request_payload_json" in r else r["request_payload"]
                for r in self.fake.get_received_requests() if r["process_name"] in processes]

    def translate(self) -> dict:
        """确认以后办到译文落定。"""
        for _ in range(5):
            states = translate_book(self.store, self.disp, snapshot=read_snapshot(self.store))
            if states is not None:
                return states
        self.fail(self.store.get_book_meta()["stop_reason"])

    def seg(self, starts: str) -> str:
        found = [s["segment_id"] for s in read_snapshot(self.store)["segments"] if s["text"].startswith(starts)]
        self.assertEqual(len(found), 1, starts)
        return found[0]


class TestStaleQuotes(QuoteCase):
    def test_start_and_quote_codes_belong_to_one_book_and_one_action(self) -> None:
        self.staged("first", sample="海港小书")
        first_start = self.to_start_offer()
        front_desk.accept_start(self.store, first_start["token"])
        self.read()
        self.assertTrue(quote.name_book(self.store, self.disp))
        first_quote = quote.make_quote(self.store, gaps="照做")

        self.staged("second", sample="海港小书")
        second_start = self.to_start_offer()
        before = self.tables()
        with self.assertRaises(ValueError):
            front_desk.start_offer(self.store, pages=["p1", "p99"])
        with self.assertRaises(cm.StaleConfirmation):
            front_desk.accept_start(self.store, first_start["token"])
        self.assertEqual(self.tables(), before)
        self.assertTrue(front_desk.accept_start(self.store, second_start["token"]))
        with self.assertRaises(cm.StaleConfirmation):
            quote.accept_quote(self.store, second_start["token"])
        self.read()
        self.assertTrue(quote.name_book(self.store, self.disp))
        second_quote = quote.make_quote(self.store, gaps="照做")
        before = self.tables()
        with self.assertRaises(cm.StaleConfirmation):
            quote.accept_quote(self.store, first_quote["token"], gaps="照做")
        self.assertEqual(self.tables(), before)
        self.assertTrue(quote.accept_quote(self.store, second_quote["token"], gaps="照做"))
        with self.assertRaises(cm.StaleConfirmation):
            front_desk.accept_start(self.store, second_quote["token"])

    def test_same_words_again_do_not_revive_the_old_quote(self) -> None:
        first = self.at_quote(gaps="照做")
        self.assertTrue(quote.set_names(self.store, names=[("Rowe", "罗老船长", None)]))
        self.assertTrue(quote.set_names(self.store, names=[("Rowe", "罗船长", None)]))
        table = quote.table(self.store)["names"]
        self.assertEqual([(n["translation"], n["scope"], n["by"]) for n in table if n["source"] == "Rowe"], [("罗船长", "守灯人", "读者")])
        before = self.tables()
        with self.assertRaises(cm.StaleConfirmation):
            quote.accept_quote(self.store, first["token"], gaps="照做")
        self.assertEqual(self.tables(), before)
        # 没有真改动的不添新版，看过的那张还算数
        now = quote.make_quote(self.store, gaps="照做")
        self.assertFalse(quote.set_names(self.store, names=[("Rowe", "罗船长", None)]))
        self.assertTrue(quote.accept_quote(self.store, now["token"], gaps="照做"))

    def test_every_choice_is_part_of_the_quote(self) -> None:
        base = self.at_quote(gaps="照做")
        ad = self.seg("BOOKS PRINTED")
        for asked in ({"gaps": "照做", "choices": {ad: True}}, {"gaps": "照做", "cap_micros": base["cap_micros"] + 1}, {"gaps": "重读"}, {}):
            with self.subTest(asked=asked), self.assertRaises(cm.StaleConfirmation):
                quote.accept_quote(self.store, base["token"], **asked)
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_QUOTE)

    def test_two_clicks_open_one_translation(self) -> None:
        offer = self.at_quote(gaps="照做")
        self.assertTrue(quote.accept_quote(self.store, offer["token"], gaps="照做"))
        before = self.tables()
        self.assertFalse(quote.accept_quote(self.store, offer["token"], gaps="照做"))
        self.assertEqual(self.tables(), before)

    def test_a_table_changed_behind_the_quote_stops_the_gate(self) -> None:
        """确认以后绕过入口改了译名表：已经派好、还没发的翻译也发不出去。"""
        offer = self.at_quote(gaps="照做")
        quote.accept_quote(self.store, offer["token"], gaps="照做")
        with mock.patch.object(BookRunner, "run_until_idle", return_value={"run_state": "running"}):
            self.assertIsNone(translate_book(self.store, self.disp, snapshot=read_snapshot(self.store)))
        table = quote.table(self.store)
        self.store.save_program_artifact(artifact_kind="name_table", artifact_id="book", content={**table, "style": "换了"})
        before = orders(self.fake)
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(orders(self.fake), before)
        self.assertIn("要照新的报价单再确认一次", self.store.get_book_meta()["stop_reason"])


class TestNaming(QuoteCase):
    def test_a_missing_title_is_not_a_finished_naming(self) -> None:
        self.staged(sample="海港小书")
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.read()
        real = self.fake.book._naming
        with mock.patch.object(type(self.fake.book), "_naming", autospec=True, side_effect=lambda book, req, ctx: {
                **real(req, ctx), "titles": real(req, ctx)["titles"][1:]}):
            with self.assertRaises(quote.NamingFailed):
                quote.name_book(self.store, self.disp)
        self.assertEqual([o for o in orders(self.fake) if o.startswith("nm")], ["nm1_book"] * 2)  # 带毛病再派一次，再不行就停
        self.assertIsNone(quote.table(self.store))
        self.assertEqual(front_desk.step(self.store), front_desk.NAMING)
        self.assertTrue(quote.name_book(self.store, self.disp))  # 明说继续，另开一张
        self.assertEqual(orders(self.fake)[-1], "nm2_book")
        self.assertEqual(front_desk.step(self.store), front_desk.WAIT_QUOTE)

    def test_what_the_reader_fixed_beforehand_is_kept(self) -> None:
        self.staged(sample="海港小书")
        quote.set_names(self.store, title="灯塔", names=[("Rowe", "老罗", None), ("Vale & Co", "韦尔行", "书商")])
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.assertIn("可以再想想", front_desk.scouted(self.store)["title_opinion"])
        self.read()
        quote.name_book(self.store, self.disp)
        table = quote.table(self.store)
        self.assertEqual(table["book_title"], {"text": "灯塔", "by": "读者"})
        self.assertEqual({(n["source"], n["translation"], n["by"]) for n in table["names"]}, {
            ("Rowe", "老罗", "读者"), ("Vale & Co", "韦尔行", "读者"), ("Aldenbrook", "奥尔登布鲁克", "定名"),
            ("Swallow", "燕子号", "定名"), ("T. Vale", "T. 韦尔", "定名")})
        sent, = self.requests("naming")
        self.assertEqual([n["source"] for n in sent["step_context"]["fixed_names"]], ["Rowe", "Vale & Co"])

    def test_a_name_split_in_two_must_say_which(self) -> None:
        self.staged()
        quote.set_names(self.store, names=[("Rowe", "罗甲", "父亲"), ("Rowe", "罗乙", "儿子")])
        with self.assertRaisesRegex(ValueError, "父亲、儿子"):
            quote.set_names(self.store, names=[("Rowe", "罗", None)])
        quote.set_names(self.store, names=[("Rowe", "小罗", "儿子")])
        self.assertEqual([n["translation"] for n in quote.table(self.store)["names"]], ["罗甲", "小罗"])

    def test_a_title_keeps_its_note(self) -> None:
        self.at_quote()
        sid = self.seg("CHAPTER I.")
        note = self.seg("The light was first lit")
        for written, kept in (("守灯〔注 1〕的人", f"守灯[[注:{note}]]的人"), ("灯", f"灯[[注:{note}]]")):
            quote.set_names(self.store, titles={sid: written})
            self.assertEqual(next(t for t in quote.table(self.store)["titles"] if t["segment_id"] == sid)["text"], kept)


class TestLostPages(QuoteCase):
    def test_the_quote_lists_scope_and_known_proofreading_gaps(self) -> None:
        offer = self.at_quote()
        self.assertEqual(offer["numbers"], list(range(1, 9)))
        self.assertIn(7, offer["unproofread"])
        self.assertIn([6, 7], offer["unchecked_boundaries"])

    def test_a_lost_page_is_marked_without_a_choice(self) -> None:
        """没抄出来的页不必选也能签，照实标缺；四种缺口默认都不再问。"""
        offer = self.at_quote()
        self.assertEqual((offer["pending"], offer["gaps"]), ([7], None))
        self.assertTrue(quote.accept_quote(self.store, offer["token"]))
        chosen = cm.current(self.store)["choices"]
        self.assertEqual((front_desk.step(self.store), chosen["缺页照做"], chosen["缺口照做"]), (front_desk.TRANSLATE, False, True))
        missing = e_state.missing_items(self.store, read_snapshot(self.store), self.translate())
        self.assertEqual([x["page_id"] for x in missing["没抄出来"]], ["p7"])
        self.assertFalse(cm.still_to_ask(self.store, missing))

    def test_the_reader_may_reread_only_that_page(self) -> None:
        offer = self.at_quote()
        self.assertEqual(offer["pending"], [7])

        again = quote.make_quote(self.store, gaps="重读")
        quote.accept_quote(self.store, again["token"], gaps="重读")
        self.assertEqual((d_phase.current(self.store).kind, d_phase.current(self.store).pages), (d_phase.REREAD, ("p7",)))
        sent = len(orders(self.fake))
        old_ids = {s["segment_id"]: s["text"] for s in read_snapshot(self.store)["segments"]}
        full = self.read()
        # 只重抄那一页，补看它的前缝；别的页、别的缝、通书都不再发
        # 补抄的那一页和看缝同一轮先看原页，抄完、缝好才对着底本核；先开的单子先办
        self.assertEqual(orders(self.fake)[sent:], ["pf3_p7", "tr3_p7", "pf3_p7", "pf3_p6"])
        # 第 6 页看图的那一步：单位、说明、型号、第 6、7 页两张图和上次发的一字不差，沿用上次的观察；对着新底本查的那一步照发
        got = {(r["order_id"], r["request_payload"]["step_no"]): r["request_payload"] for r in self.fake.get_received_requests()}
        then, now = got["pf2_p6", 1], self.disp.get_work_order("pf3_p6")
        self.assertEqual(now["step_materials"]["step1"], then["step_context"])
        self.assertEqual(then["step_context"], {"page_images": ["page_img_p6", "page_img_p7"], "is_last_page": False})
        self.assertEqual(([u["unit_id"] for u in now["target_units"]], now["model_name"]), ([u["unit_id"] for u in then["units"]], then["model_name"]))
        source, = self.store.conn.execute("SELECT reused_json FROM work_orders WHERE order_id = 'pf3_p6'").fetchone()
        source = json.loads(source)
        self.assertEqual((source["source_order_id"], source["source_attempt_id"], [i for i, _ in source["images"]]),
                         ("pf2_p6", then["attempt_id"], ["page_img_p6", "page_img_p7"]))
        shown = [s["pages"] for s in got["pf3_p6", 2]["step_context"]["draft_segments"]]
        self.assertIn(["p7"], shown)  # 第二步拿到的底本里已经有补抄出来的第 7 页
        self.assertNotIn(["p7"], [s["pages"] for s in got["pf2_p6", 2]["step_context"]["draft_segments"]])
        new = [s for s in full["segments"] if s["segment_id"] not in old_ids]
        self.assertEqual([s["pages"] for s in new], [["p7"], ["p7"]])
        self.assertEqual({k: v for k, v in ((s["segment_id"], s["text"]) for s in full["segments"]) if k in old_ids}, old_ids)
        order = [s["pages"][0] for s in full["segments"] if s["role"] != "原注"]
        self.assertEqual(order, sorted(order))
        self.assertEqual((full["pending_pages"], full["unchecked_boundaries"]), ([], []))

        # 重读只准到重读和补定名：没再确认以前翻译一件也发不出去，旧单子也不认
        self.assertEqual(front_desk.step(self.store), front_desk.NAMING)
        self.assertEqual(cm.refusal(self.store, "translate", ["x"], {}), "现在的委托只到“重读”，还没有准许办这一步")
        quote.name_book(self.store, self.disp)
        self.assertEqual(self.requests("naming")[-1]["step_context"]["titles"], [])  # 没有新题名，旧的不重定
        with self.assertRaises(cm.StaleConfirmation):
            quote.accept_quote(self.store, offer["token"])
        before = self.tables()
        self.assertFalse(quote.accept_quote(self.store, again["token"], gaps="重读"))  # 重读那张再点一次，不会再读一遍，也不开译
        self.assertEqual((self.tables(), front_desk.step(self.store)), (before, front_desk.WAIT_QUOTE))
        last = quote.make_quote(self.store)
        self.assertEqual((last["pending"], last["gaps"]), ([], None))
        self.assertTrue(quote.accept_quote(self.store, last["token"]))

    def test_going_ahead_is_not_asked_twice_but_other_gaps_are(self) -> None:
        asked = {"gaps": "照做", "keep_missing": False}  # 选了交书前问的
        offer = self.at_quote(**asked)
        quote.accept_quote(self.store, offer["token"], **asked)
        states = self.translate()
        snapshot = read_snapshot(self.store)
        missing = e_state.missing_items(self.store, snapshot, states)
        self.assertEqual([x["page_id"] for x in missing["没抄出来"]], ["p7"])
        self.assertTrue(missing["没对校"])  # 因为第 7 页才没查成的，跟着它一起说过了
        self.assertFalse(cm.still_to_ask(self.store, missing))
        for kind, item in (("没校完", {"segment_id": "U1"}), ("没译成", {"segment_id": "U1"}), ("没对校", {"page_id": "p1"}),
                           ("没对校", {"boundary_id": "p1_p2"})):
            self.assertTrue(cm.still_to_ask(self.store, {**missing, kind: [*missing[kind], item]}), kind)


class TestTranslatingByTheQuote(QuoteCase):
    def test_titles_names_and_left_out_parts(self) -> None:
        self.at_quote()
        chapter, notice, shop = self.seg("CHAPTER I."), self.seg("Printed for"), self.seg("BOOKS PRINTED")
        quote.set_names(self.store, names=[("Rowe", "老罗", None)], titles={chapter: "头一章"})
        parts = quote.make_quote(self.store, gaps="照做")["parts"]
        self.assertEqual([(p["first"] in (notice, shop), p["translate"]) for p in parts], [(False, True), (True, False), (False, True), (True, False)])
        asked = {"gaps": "照做", "choices": {notice: True}}  # 版权页改成要译，书单照默认不译
        offer = quote.make_quote(self.store, **asked)
        quote.accept_quote(self.store, offer["token"], **asked)
        self.assertEqual([kind for kind, _ in app_annex.untranslated(self.store)], ["留着原文"])  # 书单是程序默认不译的，不写成读者选的
        with mock.patch.object(quote, "left_by_default", lambda store: frozenset()):
            self.assertEqual([kind for kind, _ in app_annex.untranslated(self.store)], ["你选了不办"])
        states = self.translate()

        segments = {s["segment_id"]: s for s in read_snapshot(self.store)["segments"]}
        # 一批不跨章：每张初译单里的正文都在同一个题名底下，也不和收在书末的混
        order, under = list(segments), {}
        for sid in order:
            under[sid] = sid if segments[sid]["role"] == "标题" else under.get(order[max(order.index(sid) - 1, 0)], "")
        for r in self.requests("translate"):
            bodies = {under[u["unit_id"]] for u in r["units"] if segments[u["unit_id"]]["role"] == "正文"}
            self.assertLessEqual(len(bodies), 1)

        # 派出去的：题名一个不派，不译的一段不派，要译的正好一次
        sent = [u["unit_id"] for r in self.requests("translate") for u in r["units"] if "previous_translation" not in u["payload"]]
        tides = [self.seg("Tides and"), self.seg("The Pilot")]
        want = {s for s, x in segments.items() if x["role"] != "标题"} - set(tides)
        self.assertEqual((sorted(sent), len(sent)), (sorted(want), len(set(sent))))
        # 翻译带的是确认时那张表，校对、复看带的是归并以后同一张；读者定的写明
        tables = [r["step_context"]["glossary"] for r in self.requests("translate")]
        later = [r["step_context"]["glossary"] for r in self.requests("copyedit", "translation_review")]
        self.assertTrue(all(t == tables[0] for t in tables))
        self.assertTrue(all(t == quote.table(self.store)["names"] for t in later))
        self.assertEqual(later[0][:len(tables[0])], tables[0])
        self.assertIn({"source": "Rowe", "translation": "老罗", "scope": "守灯人", "by": "读者"}, tables[0])
        # 题名用定好的译法，状态是译成；译文里的名字照表
        self.assertEqual({states[s].state for s in tides}, {"不译"})
        words = {s: self.store.get_adopted_artifact(s, artifact_kind="translation").content["translation"] for s in (chapter, self.seg("Captain Rowe"))}
        self.assertTrue(words[chapter].startswith("头一章[[注:"))
        self.assertEqual(states[chapter].state, "译成")
        self.assertIn("老罗来到奥尔登布鲁克", words[self.seg("Captain Rowe")])
        self.assertEqual(cm.set_aside(self.store), frozenset([shop, *tides]))


if __name__ == "__main__":
    unittest.main()
