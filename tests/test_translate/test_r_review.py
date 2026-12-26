"""查错和牵连：看了单子点头才发，交回来只是建议；采纳、不采纳、另改；过期的不落笔，账只结一次；三路找牵连。

海港小书，小页图，假连接只收备好的问题。一个进程搭一次书，单进程五秒左右。
"""

from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from tests.r_books import ReviseBook
from xinyiju import book_app, commission as cm
from xinyiju import pricing, r_edit, r_make, r_review, r_ripple, r_state
from xinyiju.connector import ConnectorResponse
from xinyiju.d_draft import Draft, adopted, skipped_refs, transcripts

WRECK, BELL, THIRTY = "On the night of the fourth of March", "The bell was heard at two", "He kept it for thirty years"


class TestLook(ReviseBook):
    def test_nothing_is_sent_before_the_reader_agrees(self) -> None:
        self.opened()
        before, ask = self.tables(), self.question(WRECK, "“沙洲”是哪里的沙洲？")
        made = r_review.offer(self.store, ask)
        self.assertEqual((made["case"], made["connector"], made["model"], made["pages"]), ("C0001", "fake_front", "fake-m1", ["p6"]))
        self.assertEqual((made["estimate"]["最高"], made["most"] - made["spent"]), (300_000, 300_000))
        self.assertGreaterEqual(made["cap_micros"], made["most"])
        with self.assertRaises(cm.StaleConfirmation):
            r_review.accept(self.store, ask, "0" * 12)
        self.assertEqual((self.tables(), self.sent_since()), (before, []))  # 拒付：什么都没有动
        for wrong in ({**ask, "question": " "}, {**ask, "id": "U9999"}, {**ask, "quote": "没有这几个字"}, {"kind": "别的"}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                r_review.offer(self.store, wrong)
        with self.assertRaises(r_edit.Outdated):
            r_review.offer(self.store, {**ask, "seen": "0.1.1"})

    def test_a_model_that_cannot_see(self) -> None:
        self.opened()
        with mock.patch.object(pricing, "capacity_problem", return_value="这一步要看 1 张原页图，选的型号不能看图"):
            with self.assertRaisesRegex(ValueError, "不能看图.*自己动手改"):
                r_review.offer(self.store, self.question(WRECK, "沙洲"))
        self.change(self.sid(WRECK), "手改照样行。")

    def test_advice_is_only_advice_until_taken(self) -> None:
        self.opened()
        sid = self.sid(WRECK)
        words, untouched = self.words(sid), r_state.stamps(self.now)
        ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
        case = self.ask(ask)
        self.assertEqual((self.sent_since(), self.words(sid)), (["fx_C0001"], words))
        request = self.fake.get_received_requests()[-1]
        self.assertIn("page_img_p6", str(request))
        (one,) = self.advice()
        self.assertEqual((one["id"], one["state"], one["action"], one["after"]), (f"{case}.1", "待定", "改译文", words.replace("撞上了沙洲", "撞上了港口的沙洲")))
        money = self.store.recompute_summary()["committed_micros"]
        # 同一张单子再点一次头：不重复记，不重复发
        token = cm.current(self.store, cm.EDIT_GRANT)["token"]
        self.assertEqual(r_review.accept(self.store, ask, token), case)
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual((self.sent_since(), self.store.recompute_summary()["committed_micros"]), (["fx_C0001"], money))

        r_review.decide(self.store, [{"id": one["id"], "choice": "采纳"}])
        self.assertEqual((self.words(sid), self.now.protected), (one["after"], {f"译文:{sid}": ""}))
        with self.assertRaisesRegex(ValueError, "已经处置过"):
            r_review.decide(self.store, [{"id": one["id"], "choice": "采纳"}])
        self.assertEqual(len(self.now.states[sid].versions), 2)
        self.assertEqual({s: v for s, v in r_state.stamps(self.now).items() if s != sid}, {s: v for s, v in untouched.items() if s != sid})
        self.assertEqual(self.make().web_version, "v0002")
        self.assertIsNone(self.make())

    def test_left_alone_stays_so_after_reopening(self) -> None:
        self.opened()
        self.ask(self.question(BELL, "“两点”是凌晨还是下午？"))
        first, second = self.advice()
        r_review.decide(self.store, [{"id": first["id"], "choice": "不采纳"}])
        self.assertFalse(r_state.waiting(self.store))  # 书没有动，不用另出一版
        self.reopen()
        self.assertEqual([a["state"] for a in self.advice()], ["不采纳", "待定"])
        r_review.decide(self.store, [{"id": second["id"], "choice": "另改", "text": "夜里两点，有人听见了钟。"}])
        self.reopen()
        self.assertEqual([a["state"] for a in self.advice()], ["不采纳", "另改"])
        self.assertEqual(self.words(self.sid(BELL)), "夜里两点，有人听见了钟。")

    def test_source_and_words_taken_together(self) -> None:
        self.opened()
        self.ask(self.question(BELL, "“两点”是凌晨还是下午？"))
        done = r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"} for a in self.advice()])
        self.assertTrue(done.source_changed)
        sid = self.sid(BELL)
        self.assertEqual(self.words(sid), "凌晨两点钟，有人听见了钟声。")
        self.assertEqual(self.now.protected, {f"原文:{sid}": "", f"译文:{sid}": ""})
        self.assertNotIn(sid, [i.segment_id for i in r_ripple.find(self.store).items])  # 原文译文一起改的，自己不算受牵连

    def test_late_advice_on_the_first_version(self) -> None:
        """单子发出去没有回音；读者改成别的字又改回原样；回件才到。账只结一次，建议认得出过期，不落笔。"""
        self.opened()
        ask, sid = self.question(WRECK, "“沙洲”是哪里的沙洲？"), self.sid(WRECK)
        words = self.words(sid)
        real, kept = self.fake._pop_next_step, []

        def silent(order_id):
            kept.append(real(order_id))
            return dataclasses.replace(kept[0], status="no_response", query_state="unknown")

        with mock.patch.object(self.fake, "_pop_next_step", silent):
            case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
            self.assertFalse(r_review.send(self.store, self.disp, case))
        self.assertEqual(r_review.cases(self.store)[-1]["state"], "在办")
        for text in ("读者改的。", words):
            self.change(sid, text)
        self.reopen()
        attempt = self.disp.list_attempts("fx_C0001")[0]["attempt_id"]
        self.disp.deliver_external_response(ConnectorResponse(
            attempt_id=attempt, status="ok", raw_text=kept[0].raw_text, actual_cost_micros=10_000))
        self.assertTrue(r_review.send(self.store, self.disp, case))
        (one,) = self.advice()
        self.assertEqual((one["state"], self.words(sid), len(self.now.states[sid].versions)), ("过期", words, 3))
        before = self.tables()[0]
        with self.assertRaises(r_edit.Outdated):
            r_review.decide(self.store, [{"id": one["id"], "choice": "采纳"}])
        self.assertEqual(self.tables()[0], before)
        summary = self.store.recompute_summary()
        self.assertEqual((summary["uncertain_charged_micros"], summary["reserved_micros"]), (0, 0))
        self.assertEqual(self.sent_since(), ["fx_C0001"])

    def test_a_batch_with_a_protected_or_stale_piece(self) -> None:
        self.opened()
        self.ask(self.question(WRECK, "“沙洲”是哪里的沙洲？"))
        self.ask(self.question(THIRTY, "真是三十年吗？"))
        wreck, thirty = self.advice()
        self.assertEqual((thirty["action"], thirty["before"]), ("维持", thirty["after"]))
        self.change(self.sid(WRECK), "读者先改定了。")
        with self.assertRaises(r_edit.Outdated) as caught:
            r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"} for a in (wreck, thirty)])
        self.assertEqual(caught.exception.items, [wreck["id"]])
        # 读者改定过以后再查出来的建议：单独点可以，混在一批里不暗改
        self.change(self.sid(WRECK), "夜里，它撞上了沙洲。")
        self.ask(self.question(WRECK, "“沙洲”是哪里的沙洲？"))
        fresh = self.advice()[-1]
        self.assertTrue(fresh["protected"])
        with self.assertRaises(r_review.Guarded):
            r_review.decide(self.store, [{"id": a, "choice": "采纳"} for a in (fresh["id"], thirty["id"])])
        r_review.decide(self.store, [{"id": fresh["id"], "choice": "采纳"}])
        self.assertEqual(self.words(self.sid(WRECK)), "夜里，它撞上了港口的沙洲。")

    def test_broken_off_between_agreeing_and_sending(self) -> None:
        """点了头还没派就断：重开接着发，只发一次；断的时候书又改过的，不发，也不扣。"""
        self.opened()
        ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.reopen()
        self.assertEqual(r_review.cases(self.store)[-1]["state"], "在办")
        with self.assertRaisesRegex(ValueError, "还没有收清"):
            r_review.offer(self.store, ask)
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual(self.sent_since(), ["fx_C0001"])
        ask = self.question(BELL, "“两点”是凌晨还是下午？")
        second = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.change(self.sid(BELL), "读者先改了。")
        self.reopen()
        self.assertTrue(r_review.send(self.store, self.disp, second))
        self.assertEqual((self.sent_since(), r_review.cases(self.store)[-1]["state"]), (["fx_C0001"], "没有发"))

    def test_a_sheet_that_cannot_be_answered_can_be_given_up(self) -> None:
        """没备回件的问题（真连接上是钥匙不对、余额不够）：全书暂停。放弃了，没花钱；改的字照样出得了网页，也能再问别的。"""
        self.opened()
        ask = self.question(WRECK, "没有备过的问题")
        money = self.store.recompute_summary()["committed_micros"]
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.assertFalse(r_review.send(self.store, self.disp, case))
        self.assertEqual((self.store.get_book_meta()["run_state"], r_review.cases(self.store)[-1]["state"]), ("stopped", "在办"))
        row = r_review.give_up(self.store, self.disp, case)
        self.assertEqual((row["state"], row["spent_micros"], row["again"]), ("放弃了", 0, True))
        self.assertEqual(self.store.recompute_summary()["committed_micros"], money)
        with self.assertRaisesRegex(ValueError, "已经有了交代"):
            r_review.give_up(self.store, self.disp, case)
        self.reopen()
        self.assertTrue(book_app.may_make_while_halted(self.store))
        self.disp.resume_book()
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual(self.sent_since(), [])
        self.ask(self.question(WRECK, "“沙洲”是哪里的沙洲？"))
        self.assertEqual(self.sent_since(), ["fx_C0002"])

    def test_given_up_after_it_was_sent(self) -> None:
        """点头以后还没开单就放弃的，不再开；发出去没有回音的放弃了，不再补发，钱照最高的记，迟到的回件照实更正。"""
        self.opened()
        ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
        first = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        self.assertEqual(r_review.give_up(self.store, self.disp, first)["spent_micros"], 0)
        self.assertTrue(r_review.send(self.store, self.disp, first))
        real, kept = self.fake._pop_next_step, []

        def silent(order_id):
            kept.append(real(order_id))
            return dataclasses.replace(kept[0], status="no_response", query_state="unknown")

        second = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        with mock.patch.object(self.fake, "_pop_next_step", silent):
            self.assertFalse(r_review.send(self.store, self.disp, second))
        self.assertEqual(r_review.give_up(self.store, self.disp, second)["spent_micros"], 100_000)
        attempt = self.disp.list_attempts("fx_C0002")[0]["attempt_id"]
        self.disp.deliver_external_response(ConnectorResponse(attempt_id=attempt, status="ok", raw_text=kept[0].raw_text, actual_cost_micros=10_000))
        self.assertTrue(r_review.send(self.store, self.disp, second))
        self.assertEqual(([c["spent_micros"] for c in r_review.cases(self.store)], self.advice(), self.sent_since()), ([0, 10_000], [], ["fx_C0002"]))

    def test_the_gate_only_opens_for_the_agreed_sheet(self) -> None:
        self.opened()
        self.ask(self.question(WRECK, "“沙洲”是哪里的沙洲？"))
        for name, units, context in (("fix_review", ["C0002"], {}), ("ripple_review", ["C0001.1"], {}),
                                     ("fix_review", ["C0001"], {"page_images": ["page_img_p5"]})):
            with self.subTest(name=name, units=units):
                self.assertIsNotNone(cm.refusal(self.store, name, units, context))
        self.assertIsNone(cm.refusal(self.store, "fix_review", ["C0001"], {"page_images": ["page_img_p6"]}))


class TestRipple(ReviseBook):
    def found(self) -> dict[str, r_ripple.Item]:
        return {i.segment_id: i for i in r_ripple.find(self.store).items}

    def test_nothing_changed_nothing_found(self) -> None:
        self.opened()
        self.change(self.sid(WRECK), "只改译文，不牵连别处。")
        found = r_ripple.find(self.store)
        self.assertEqual((found.items, found.unknown, found.hints), ([], [], []))

    def test_neighbours_context_and_itself(self) -> None:
        self.opened()
        wreck, bell = self.sid(WRECK), self.sid(BELL)
        text = next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == wreck)
        self.change(wreck, text.replace("the bar", "the outer bar"), "改原文")
        found = self.found()
        near = {s for s, i in found.items() if i.near}
        self.assertTrue({wreck, bell} <= near)
        self.assertEqual(found[wreck].why[:2], ["这一段的原文改过", "原文添了“outer”"])
        self.assertEqual(found[wreck].old_source, text)
        self.assertTrue(any("挨着的" in w for w in found[bell].why))
        self.assertNotIn(self.sid("Captain Rowe came"), near)
        self.assertNotIn(self.sid("Tides and Tide-Tables"), found)  # 不译的段没有译文可牵连
        # 拒付：提示一直在，重开也在；手改照出新版
        self.reopen()
        self.assertEqual(set(self.found()), set(found))
        self.assertEqual((self.sent_since(), self.make().web_version), ([], "v0002"))
        # 说过不用动的，不再提
        r_edit.edit(self.store, [{"do": "不用动", "id": bell, "seen": self.seen(bell)}])
        self.assertNotIn(bell, self.found())

    def test_several_changes_at_once_against_a_hand_written_list(self) -> None:
        """一批里拆一段、把注挪到另一段、改一个字、删一个注号：该动的、不该动的逐一核对，不该动的一版也不添。"""
        self.opened()
        rowe, thirty, wreck, bell = (self.sid(x) for x in ("Captain Rowe came", THIRTY, WRECK, BELL))
        note2, title1 = self.sid("The log is now"), self.sid("CHAPTER I. THE KEEPER")
        note1 = self.sid("The light was first lit")
        seen, before = r_state.stamps(self.now), self.versions_of()
        items = [
            {"do": "拆", "id": rowe, "seen": seen[rowe], "source_from": "when the harbour", "words_from": "那时港里"},
            {"do": "改挂", "id": note2, "seen": seen[note2], "from": thirty, "seen_from": seen[thirty], "to": wreck, "seen_to": seen[wreck]},
            {"do": "改译文", "id": title1, "seen": seen[title1], "text": "第一章　守灯人"}]
        with self.assertRaises(r_edit.NeedsYes) as asked:
            r_edit.edit(self.store, items)
        self.assertEqual(len(asked.exception.words), 1)
        r_edit.edit(self.store, items, confirm=asked.exception.token)
        front, back = self.sid("Captain Rowe came"), self.sid("when the harbour")
        after = self.versions_of()
        touched = {rowe, thirty, wreck, title1}
        self.assertEqual({s for s in before if after[s] != before[s]}, touched)
        self.assertEqual(set(after) - set(before), {front, back})
        # 一个字也没有变：默认都不送。拆出来的两半、注号挪走挪来的两段、改挂的那条注，另列一栏告诉读者，写明原因；挨着它们的不算。
        found, hints = self.found(), r_ripple.find(self.store).hints
        self.assertEqual({s for s, i in found.items() if i.near}, set())
        self.assertEqual({s: i.why for s, i in found.items() if i.regrouped}, {
            front: [f"是 {rowe} 拆出来的，字没有变"], back: [f"是 {rowe} 拆出来的，字没有变"], note2: ["挂到别的段去了，字没有变"],
            thirty: ["注号挪过，字没有变"], wreck: ["注号挪过，字没有变"]})
        self.assertEqual(set(found), {front, back, note2, thirty, wreck})
        self.assertFalse([h for h in hints if h.startswith("译名表")])
        # 点名还是送得了；真改了字，挨着它的才默认要看，拆过的那一段也认得出改的是哪几个字
        self.assertEqual(r_review.offer(self.store, {"kind": "牵连", "ids": [front]})["scope"], [f"{front}：是 {rowe} 拆出来的，字没有变"])
        self.change(back, self.source_of(back).replace("the harbour", "the old harbour", 1), "改原文")
        found = self.found()
        self.assertEqual(found[back].why, ["这一段的原文改过", "原文添了“old”"])
        self.assertTrue(found[thirty].near)
        self.assertFalse(found[wreck].near)
        self.assertEqual(self.now.snapshot["reader_marks"], {title1: []})
        self.make()

    def versions_of(self) -> dict[str, tuple]:
        rows = self.store.conn.execute("SELECT artifact_id, artifact_kind, version_id FROM adopted_versions WHERE artifact_kind IN ('segment', 'translation')")
        out: dict[str, dict] = {}
        for r in rows:
            out.setdefault(r[0], {})[r[1]] = r[2]
        return {s: tuple(sorted(v.items())) for s, v in out.items()}

    def test_joining_only_asks_about_words_put_together_by_the_program(self) -> None:
        """只并段：换了内部号、挨着并过的段，读者看到的字没有变，不算；译文是程序接的才默认送，读者当场给的不送。"""
        self.opened()
        wreck, bell, first, note = self.sid(WRECK), self.sid(BELL), self.sid("The light was first lit"), self.sid("The log is now")

        def join(a: str, b: str, **more) -> str:
            r_edit.edit(self.store, [{"do": "并", "id": a, "next": b, "seen": self.seen(a), "seen_next": self.seen(b), **more}])
            return self.now.snapshot["segments"][[s["segment_id"] for s in self.now.snapshot["segments"]].index(prev[a]) + 1]["segment_id"]

        order = [s["segment_id"] for s in self.now.snapshot["segments"]]
        prev = dict(zip(order[1:], order))
        join(first, note)  # 两条原注并成一条：引着它们的题名、正文只是换了内部号
        found = self.found()
        merged = next(s for s in self.now.states if "1790" in self.source_of(s))
        self.assertEqual({s for s, i in found.items() if i.near}, {merged})
        self.assertIn("直接接起来", found[merged].why[0])
        join(wreck, bell, text="读者当场给的整段译文。")
        self.assertEqual({s for s, i in self.found().items() if i.near}, {merged})
        self.assertEqual(r_ripple.find(self.store).changed, {})

    def source_of(self, sid: str) -> str:
        return next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == sid)

    def test_paid_look_gives_advice_only(self) -> None:
        self.opened()
        wreck, bell = self.sid(WRECK), self.sid(BELL)
        text = next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == wreck)
        self.change(wreck, text.replace("the bar", "the outer bar"), "改原文")
        words = {s: self.words(s) for s in (wreck, bell)}
        with self.assertRaisesRegex(ValueError, "不在牵连单子上"):
            r_review.offer(self.store, {"kind": "牵连", "ids": [self.sid("Tides and Tide-Tables")]})
        self.ask({"kind": "牵连", "ids": [wreck, bell]})
        self.assertEqual(self.sent_since(), ["rp_C0001_1"])
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual({s: (a["action"], a["state"]) for s, a in rows.items()}, {wreck: ("改字", "待定"), bell: ("不动", "待定")})
        self.assertEqual({s: self.words(s) for s in words}, words)
        r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"} for a in rows.values()])
        self.assertIn("外沙洲", self.words(wreck))
        self.assertEqual(self.words(bell), words[bell])
        self.assertFalse({wreck, bell} & set(self.found()))

    def test_bad_item_is_not_taken_and_the_good_one_is(self) -> None:
        """重译漏了注号的那一条不收，带着毛病再要也还是坏；另一条照收。"""
        self.opened()
        thirty = self.sid(THIRTY)
        text = next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == thirty)
        self.change(thirty, r_edit.to_reader(text, r_edit.labels([text, self.words(thirty)], r_review._numbers(self.now))).replace(
            "thirty years", "a hundred years"), "改原文")
        ids = [thirty, next(s for s, i in self.found().items() if any("挨着的" in w for w in i.why))]
        case = r_review.accept(self.store, ask := {"kind": "牵连", "ids": ids}, r_review.offer(self.store, ask)["token"])
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual([a["target"] for a in self.advice()], [ids[1]])
        self.assertEqual(r_review.cases(self.store)[-1]["failed"], 1)
        self.assertIn(thirty, self.found())

    def test_split_half_is_filled_by_translation(self) -> None:
        self.opened()
        rowe = self.sid("Captain Rowe came")
        r_edit.edit(self.store, [{"do": "拆", "id": rowe, "seen": self.seen(rowe), "source_from": "when the harbour"}])
        half = self.sid("when the harbour")
        self.assertEqual((self.found()[half].kind, self.now.states[half].state), ("补译", "没译成"))
        front = self.found()[self.sid("Captain Rowe came")]  # 整段译文都还在前一半里，要看
        self.assertTrue(front.near and "没有跟着断开" in front.why[0])
        self.ask({"kind": "牵连", "ids": [half]})
        self.assertEqual(self.sent_since(), [f"fl_C0001_{half}"])
        self.assertEqual(self.now.states[half].state, "没译成")  # 译好的也只是建议
        (one,) = self.advice()
        r_review.decide(self.store, [{"id": one["id"], "choice": "采纳"}])
        self.assertEqual((self.now.states[half].state, self.words(half)), ("译成", "那时港里还满是冰，谁也不信那盏灯能一直点着。"))
        self.make()

    def test_a_paragraph_put_in_goes_to_the_translator_as_advice(self) -> None:
        """补一段漏掉的：没给译文的记没译成、进牵连，译好了也只是建议；挨着的两段算受牵连。"""
        self.opened()
        before, wreck, bell = self.versions_of(), self.sid(WRECK), self.sid(BELL)
        item = {"do": "插", "after": wreck, "seen": self.seen(wreck), "page": 6, "role": "正文", "text": "No lamp was seen that night."}
        for wrong in ({"page": 9}, {"page": None}, {"role": "图"}, {"after": "U9999"}, {"text": "[[注:1]]"}, {"text": " "}, {"words": ""}):
            with self.subTest(wrong), self.assertRaises((ValueError, r_edit.Outdated)):
                r_edit.edit(self.store, [{**item, **wrong}])
        with self.assertRaises(r_edit.Outdated):
            r_edit.edit(self.store, [{**item, "seen": "0.0.0"}])
        r_edit.edit(self.store, [item])
        new = self.sid("No lamp was seen")
        self.assertEqual({s for s, v in self.versions_of().items() if before.get(s) != v}, {new})
        self.assertEqual((self.now.states[new].state, self.found()[new].kind), ("没译成", "补译"))
        self.assertTrue({wreck, bell} <= {s for s, i in self.found().items() if i.near})
        self.ask({"kind": "牵连", "ids": [new]})
        self.assertEqual((self.sent_since(), self.now.states[new].state), ([f"fl_C0001_{new}"], "没译成"))
        (one,) = self.advice()
        r_review.decide(self.store, [{"id": one["id"], "choice": "采纳"}])
        self.assertEqual(self.words(new), "那一夜没有看见灯光。")
        self.make()
        r_edit.edit(self.store, [{"do": "插", "after": "", "page": 2, "role": "标题", "text": "A HALF TITLE", "words": "半扉页"}])
        self.make()
        html = (self.tmp / "revise" / "web" / "v0003" / "index.html").read_text(encoding="utf-8")
        self.assertIn("半扉页</a>", html.split('<main')[0])  # 进了目录
        self.assertNotIn("原书第 2 页是空白页", html)

    def test_a_paragraph_taken_out_keeps_its_block_and_comes_back(self) -> None:
        """删引着注的一段、删一条原注：指着它的、落在它上面的先说明；照录块仍各有一个去处；退回去一字不差。"""
        self.opened()
        thirty, note = self.sid(THIRTY), self.sid("The light was first lit")
        title = self.sid("CHAPTER I. THE KEEPER")
        items = [{"do": "删", "id": s, "seen": self.seen(s)} for s in (thirty, note)]
        with self.assertRaises(r_edit.NeedsYes) as asked:
            r_edit.edit(self.store, items)
        said = "；".join(asked.exception.words)
        for part in (f"删去 原书第 5 页的正文 {thirty}", "AI 注 A0002", f"{title} 里指着它的注号", "〔注 2〕"):
            self.assertIn(part, said)
        r_edit.edit(self.store, items, confirm=asked.exception.token)
        self.reopen()
        self.assertFalse({thirty, note} & set(self.now.states))
        self.assertEqual(self.words(title), "第一章　守灯人")
        self.assertNotIn("A0002", [n.note_id for n in self.now.notes])
        Draft(self.store).check(transcripts(self.store), skipped_refs(self.store))
        self.assertEqual(len(skipped_refs(self.store)) - len(adopted(self.store, "skipped_block")), 2)
        self.make()
        first = self.sid("By Ellen Marsh"), self.sid("THE HARBOUR BOOK")  # 整页删空：网页写明是读者删的
        with self.assertRaises(r_edit.NeedsYes) as asked:
            r_edit.edit(self.store, items := [{"do": "删", "id": s, "seen": self.seen(s)} for s in first])
        r_edit.edit(self.store, items, confirm=asked.exception.token)
        self.make()
        web = self.tmp / "revise" / "web"
        self.assertIn("原书第 1 页的内容由读者删去了", (web / "v0003" / "index.html").read_text(encoding="utf-8"))
        r_make.go_back(self.store, "v0002", r_make.back_offer(self.store, "v0002")["token"])
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        self.make()
        self.assertEqual((web / "v0004" / "index.html").read_bytes(), (web / "v0001" / "index.html").read_bytes())

    def test_new_name_is_free_here_and_asked_about_elsewhere(self) -> None:
        """改译名：指明的那一处照写，别处只列出来；付了钱的只看这个名字。"""
        self.opened()
        rowe, table = self.sid("Captain Rowe came"), r_state.stamp_of(self.store, self.now.edits, "name_table")
        by, log = self.sid("By Ellen Marsh"), self.sid("The log is now")
        r_edit.edit(self.store, [
            {"do": "改译名", "source": "Aldenbrook", "seen": table, "text": "老溪镇"},
            {"do": "换字", "id": rowe, "seen": self.seen(rowe), "old": "奥尔登布鲁克", "new": "老溪镇"}])
        self.assertIn("老溪镇", self.words(rowe))
        self.assertEqual({s: (i.kind, i.names) for s, i in self.found().items()},
                         {s: ("译名", [("奥尔登布鲁克", "老溪镇")]) for s in (by, log)})
        self.assertEqual([n["translation"] for n in adopted(self.store, "name_table")["book"]["names"] if n["source"] == "Aldenbrook"], ["老溪镇"])
        self.assertEqual(self.sent_since(), [])
        words = {s: self.words(s) for s in (by, log)}
        self.ask({"kind": "牵连"})
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual({s: a["action"] for s, a in rows.items()}, {by: "改字", log: "不动"})
        r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"} for a in rows.values()])
        self.assertEqual((self.words(by), self.words(log)), (words[by].replace("奥尔登布鲁克", "老溪镇"), words[log]))
        self.assertEqual(self.found(), {})

    def test_renamed_more_than_once(self) -> None:
        """甲→乙→甲：没有要改的；甲→乙→丙：一律指着丙；退回旧版以后也没有。旧译法是新译法的一部分的是短称，不算。"""
        self.opened()

        def rename(text: str) -> set[tuple[str, str]]:
            r_edit.edit(self.store, [{"do": "改译名", "source": "Aldenbrook", "text": text,
                                      "seen": r_state.stamp_of(self.store, self.now.edits, "name_table")}])
            return {pair for i in r_ripple.find(self.store).items for pair in i.names}

        old = "奥尔登布鲁克"
        self.assertEqual(rename("乙译法"), {(old, "乙译法")})
        self.assertEqual(rename("丙译法"), {(old, "丙译法")})
        self.assertEqual(rename(old), set())
        self.assertEqual(rename(f"{old}港"), set())
        self.assertEqual(rename("丁译法"), {(old, "丁译法")})
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        self.assertEqual([i.names for i in r_ripple.find(self.store).items], [])

    def test_old_name_in_a_note_and_the_guide_goes_on_the_same_sheet(self) -> None:
        """AI 注、导读里的旧译名并进牵连那张单子，也只交建议；书名只提示，读者自己改。"""
        self.opened()
        old, new = "奥尔登布鲁克", "老溪镇"
        note = self.now.notes[0]
        seen = r_review.stamps_of(self.store, self.now, [note.note_id, "导读"])
        table = r_state.stamp_of(self.store, self.now.edits, "name_table")
        r_edit.edit(self.store, [
            {"do": "改注", "id": note.note_id, "seen": seen[note.note_id], "text": f"灯在{old}港口。"},
            {"do": "改导读", "seen": seen["导读"], "text": f"头一段讲{old}。\n\n第二段。"},
            {"do": "改书名", "seen": table, "text": f"{old}港书"}])
        r_edit.edit(self.store, [{"do": "改译名", "source": "Aldenbrook", "text": new, "seen": r_state.stamp_of(self.store, self.now.edits, "name_table")}])
        found = r_ripple.find(self.store)
        self.assertTrue({note.note_id, "导读"} <= {i.segment_id for i in found.items})
        self.assertTrue(any(h.startswith("书名") for h in found.hints))
        self.ask({"kind": "牵连", "ids": [note.note_id, "导读"]})
        self.assertEqual(self.sent_since(), ["rp_C0001_1"])
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual((rows["导读"]["side"], rows["导读"]["after"]), ("导读", f"头一段讲{new}。\n\n第二段。"))
        with self.assertRaises(r_review.Guarded):  # 都是读者刚改定的，不能一次全点
            r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"} for a in rows.values()])
        for a in rows.values():
            r_review.decide(self.store, [{"id": a["id"], "choice": "采纳"}])
        self.assertEqual(self.now.guide.paragraphs, (f"头一段讲{new}。", "第二段。"))
        self.assertEqual(next(n.text for n in self.now.notes if n.note_id == note.note_id), f"灯在{new}港口。")
        self.assertFalse({note.note_id, "导读"} & {i.segment_id for i in r_ripple.find(self.store).items})

    def test_title_words_follow_the_table(self) -> None:
        self.opened()
        title = self.sid("CHAPTER II. THE WRECK")
        self.change(title, "第二章　触礁")
        r_edit.edit(self.store, [{"do": "改书名", "seen": r_state.stamp_of(self.store, self.now.edits, "name_table"), "text": "海港旧事"}])
        self.assertEqual((self.now.title, cm.settled_titles(self.store)[title]), ("海港旧事", "第二章　触礁"))
        self.make()
        html = (self.tmp / "revise" / "web" / "v0002" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<title>海港旧事</title>", html)
        self.assertEqual(html.count("第二章　触礁"), 2)  # 正文和目录
        offer = r_make.back_offer(self.store, "v0001")
        self.assertIn("书名：海港旧事 → 海港书", offer["others"])
        # 扉页题名、目录头一条写的就是旧书名：跟着这一个动作换，不算读者单独改定的；退回去一起回
        front = self.sid("THE HARBOUR BOOK")
        self.assertEqual((self.words(front), html.count("海港书")), ("海港旧事", html.count("《海港书》")))
        self.assertNotIn(self.now.states[front].translation_version_id, r_state.by_reader(self.store))
        r_make.go_back(self.store, "v0001", offer["token"])
        self.assertEqual((self.words(front), self.now.title), ("海港书", "海港书"))
        self.assertEqual((self.now.title, self.words(title)), ("海港书", "第二章　沉船"))

    def test_reverted_rename_invalidates_old_advice_and_unsent_orders(self) -> None:
        """R4：改名→拿建议→改回同字原名，旧建议过期且事务内拒落笔；重开仍过期；未发单作废不派；迟到回件照结账但不可采纳。"""
        self.opened()
        by, log = self.sid("By Ellen Marsh"), self.sid("The log is now")
        orig_by, orig_log = self.words(by), self.words(log)

        def set_aldenbrook(name: str) -> None:
            r_edit.edit(self.store, [{"do": "改译名", "source": "Aldenbrook", "text": name,
                                      "seen": r_state.stamp_of(self.store, self.now.edits, "name_table")}])

        set_aldenbrook("老溪镇")
        self.ask({"kind": "牵连"})
        got = {a["target"]: a for a in self.advice()}
        self.assertEqual(got[by]["state"], "待定")
        # 改回原名：文字回到最初，新牵连已空，旧建议必须失效
        set_aldenbrook("奥尔登布鲁克")
        self.assertEqual(self.found(), {})
        after = {a["target"]: a for a in self.advice()}
        self.assertEqual((after[by]["state"], after[log]["state"]), ("过期", "过期"))
        self.assertIn("name_table", after[by].get("stale_reason", ""))
        before_tables = self.tables()[0]
        with self.assertRaises(r_edit.Outdated) as caught:
            r_review.decide(self.store, [{"id": after[by]["id"], "choice": "采纳"}])
        self.assertEqual(caught.exception.items, [after[by]["id"]])
        self.assertEqual((self.words(by), self.words(log), self.tables()[0]), (orig_by, orig_log, before_tables))
        # 重开后旧建议仍然过期，不得复活
        self.reopen()
        reopened = {a["target"]: a for a in self.advice()}
        self.assertEqual((reopened[by]["state"], reopened[log]["state"]), ("过期", "过期"))
        with self.assertRaises(r_edit.Outdated):
            r_review.decide(self.store, [{"id": reopened[by]["id"], "choice": "采纳"}])
        # 已批准未发送的单子：改回原名后 send() 直接作废，不发送也不花钱
        set_aldenbrook("老溪镇")
        sent_before = list(self.sent_since())
        case2 = r_review.accept(self.store, {"kind": "牵连"}, r_review.offer(self.store, {"kind": "牵连"})["token"])
        set_aldenbrook("奥尔登布鲁克")
        self.assertTrue(r_review.send(self.store, self.disp, case2))
        self.assertEqual((self.sent_since(), r_review.cases(self.store)[-1]["state"]), (sent_before, "没有发"))
        # 已发出后改回原名、迟到回件到达：账结一次，建议直接过期不可采纳
        set_aldenbrook("老溪镇")
        real, kept = self.fake._pop_next_step, []

        def silent(order_id):
            kept.append(real(order_id))
            return dataclasses.replace(kept[-1], status="no_response", query_state="unknown")

        with mock.patch.object(self.fake, "_pop_next_step", silent):
            case3 = r_review.accept(self.store, {"kind": "牵连"}, r_review.offer(self.store, {"kind": "牵连"})["token"])
            self.assertFalse(r_review.send(self.store, self.disp, case3))
        set_aldenbrook("奥尔登布鲁克")
        attempt = self.disp.list_attempts(f"rp_{case3}_1")[0]["attempt_id"]
        self.disp.deliver_external_response(ConnectorResponse(
            attempt_id=attempt, status="ok", raw_text=kept[-1].raw_text, actual_cost_micros=10_000))
        self.assertTrue(r_review.send(self.store, self.disp, case3))
        late_rows = [a for a in self.advice() if a["case"] == case3]
        self.assertTrue(late_rows and all(a["state"] == "过期" for a in late_rows))
        with self.assertRaises(r_edit.Outdated):
            r_review.decide(self.store, [{"id": late_rows[0]["id"], "choice": "采纳"}])

    def test_unrelated_edit_preserves_advice_while_origin_note_context_and_legacy_checks_block(self) -> None:
        """R4：无关段改动不误杀有效建议；单条先后采纳不互杀；起因段回改/原注改挂/补译邻段变/旧无取材单均精准失效。"""
        self.opened()
        wreck, bell, thirty = self.sid(WRECK), self.sid(BELL), self.sid(THIRTY)
        rowe = self.sid("Captain Rowe came")
        orig_wreck_src = self.source_of(wreck)
        self.change(wreck, orig_wreck_src.replace("the bar", "the outer bar"), "改原文")
        self.ask({"kind": "牵连", "ids": [wreck, bell]})
        # 改无关段译文：wreck 与 bell 的建议都保持待定
        self.change(rowe, "无关段改动。")
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual((rows[wreck]["state"], rows[bell]["state"]), ("待定", "待定"))
        # 先单独采纳 wreck 的译文建议：不改变 wreck 原文，bell 的邻段建议仍保持待定
        r_review.decide(self.store, [{"id": rows[wreck]["id"], "choice": "采纳"}])
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual((rows[wreck]["state"], rows[bell]["state"]), ("采纳", "待定"))
        # 再把起因段 wreck 原文改回最初同字：bell 的牵连起因段已变，必须失效
        self.change(wreck, orig_wreck_src, "改原文")
        rows = {a["target"]: a for a in self.advice()}
        self.assertEqual(rows[bell]["state"], "过期")
        with self.assertRaises(r_edit.Outdated):
            r_review.decide(self.store, [{"id": rows[bell]["id"], "choice": "采纳"}])
        # 原注改挂使针对挂注段的查错建议失效
        note2 = self.sid("The log is now")
        self.ask(self.question(THIRTY, "真是三十年吗？"))
        c_thirty = [a for a in self.advice() if a["target"] == thirty and a["state"] == "待定"][-1]
        move_items = [{"do": "改挂", "id": note2, "seen": self.seen(note2), "from": thirty, "seen_from": self.seen(thirty),
                       "to": wreck, "seen_to": self.seen(wreck)}]
        r_edit.edit(self.store, move_items)
        after_move = {a["id"]: a for a in self.advice()}[c_thirty["id"]]
        self.assertEqual(after_move["state"], "过期")
        # 补译邻段原文变动使补译建议失效，且与有效建议混合批量采纳时整批不动
        r_edit.edit(self.store, [{"do": "拆", "id": rowe, "seen": self.seen(rowe), "source_from": "when the harbour"}])
        front, half = self.sid("Captain Rowe came"), self.sid("when the harbour")
        self.ask({"kind": "牵连", "ids": [half]})
        fill_adv = [a for a in self.advice() if a["target"] == half][-1]
        self.assertEqual(fill_adv["state"], "待定")
        self.ask(self.question(BELL, "“两点”是凌晨还是下午？"))
        valid_adv = [a for a in self.advice() if a["target"] == bell and a["state"] == "待定"][-1]
        # 改补译前邻段 front 的原文 -> fill_adv 过期，valid_adv 仍有效
        self.change(front, self.source_of(front).replace("Captain Rowe", "Old Captain Rowe"), "改原文")
        cur = {a["id"]: a for a in self.advice()}
        self.assertEqual((cur[fill_adv["id"]]["state"], cur[valid_adv["id"]]["state"]), ("过期", "待定"))
        bell_before = self.words(bell)
        with self.assertRaises(r_edit.Outdated) as mixed:
            r_review.decide(self.store, [{"id": valid_adv["id"], "choice": "采纳"}, {"id": fill_adv["id"], "choice": "采纳"}])
        self.assertEqual(mixed.exception.items, [fill_adv["id"]])
        self.assertEqual(self.words(bell), bell_before)  # 整批未动
        # 历史旧单缺少“取材”字段且开单后书已改动：保守拦住自动采纳
        ver = self.store.list_artifact_versions(cm.EDIT_GRANT, artifact_kind="commission")[-1]
        legacy = {**ver.content, "basis": {k: v for k, v in ver.content["basis"].items() if k != "取材"}}
        self.store.save_and_adopt_artifact(artifact_id=cm.EDIT_GRANT, artifact_kind="commission", content=legacy)
        legacy_row = {a["id"]: a for a in self.advice()}[valid_adv["id"]]
        self.assertEqual(legacy_row["state"], "过期")
        self.assertIn("缺少完整取材依据", legacy_row.get("stale_reason", ""))


if __name__ == "__main__":
    unittest.main()
