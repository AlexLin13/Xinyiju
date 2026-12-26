"""挑刺：改书、牵连里坐实的错，各留一条最小的反例。"""

from __future__ import annotations

import unittest
from unittest import mock

from tests.r_books import ReviseBook
from xinyiju import pricing, quote, r_edit, r_review, r_ripple, r_state


class TestRenamedTwice(ReviseBook):
    def rename(self, source: str, text: str) -> None:
        r_edit.edit(self.store, [{"do": "改译名", "seen": r_state.stamp_of(self.store, self.now.edits, "name_table"), "source": source, "text": text}])

    def name(self) -> tuple[str, str]:
        """找一个译文里真用着的译名。"""
        names = quote.table(self.store)["names"]
        for n in names:
            if [x["source"] for x in names].count(n["source"]) == 1 and r_ripple.uses(self.store, self.now, n["translation"]):
                return n["source"], n["translation"]
        self.fail("样书里没有用着的译名")

    def test_back_to_the_old_name_leaves_nothing_to_fix(self) -> None:
        """改成乙又改回甲：译文里写的甲就是现在定的，不该再说“旧译名”，更不该拿去花钱改成乙。"""
        self.opened()
        source, first = self.name()
        self.rename(source, "别的译法")
        self.rename(source, first)
        self.assertEqual([i.names for i in r_ripple.find(self.store).items], [])

    def test_renamed_twice_points_at_the_name_in_use(self) -> None:
        """甲→乙→丙：还写着甲的地方，要说现在定的是丙，不是乙。"""
        self.opened()
        source, first = self.name()
        self.rename(source, "乙译法")
        self.rename(source, "丙译法")
        told = {new for i in r_ripple.find(self.store).items for old, new in i.names if old == first}
        self.assertEqual(told, {"丙译法"})

    def test_an_old_name_written_another_way_is_still_found(self) -> None:
        """和检索、轮间改名同一种认法：旧译名里夹了间隔号也找得出，新译名不算。"""
        self.opened()
        wreck = self.sid("On the night of the fourth of March")
        self.change(wreck, "三月四日夜里，燕子·号撞上了沙洲。飞燕号没有事。")
        self.rename("Swallow", "飞燕号")
        (hit,) = [u for u in r_ripple.uses(self.store, self.now, "燕子号", "飞燕号") if u["id"] == wreck]
        self.assertEqual((hit["where"], hit["count"], hit["text"]), ("译文", 1, "三月四日夜里，燕子·号撞上了沙洲。飞燕号没有事……"))
        self.assertIn(("燕子号", "飞燕号"), next(i.names for i in r_ripple.find(self.store).items if i.segment_id == wreck))


class TestSheetSizeTuned(ReviseBook):
    """牵连复看一张单放几段是待试验的数，以后要调；调之前问过、付过钱的单子不能因此变样。"""

    def asked_one_by_one(self) -> list[str]:
        self.opened()
        r_edit.edit(self.store, [{"do": "改译名", "seen": r_state.stamp_of(self.store, self.now.edits, "name_table"),
                                  "source": "Aldenbrook", "text": "老溪镇"}])
        ids = [i.segment_id for i in r_ripple.find(self.store).items]
        self.assertGreater(len(ids), 1)
        with mock.patch.object(r_review, "PER_SHEET", 1):
            self.ask({"kind": "牵连", "ids": ids})
            self.assertEqual([a["target"] for a in self.advice()], ids)
        return ids

    def test_paid_advice_is_still_there(self) -> None:
        ids = self.asked_one_by_one()
        with mock.patch.object(r_review, "PER_SHEET", 8):
            self.assertEqual([a["target"] for a in self.advice()], ids)

    def test_a_settled_case_stays_settled(self) -> None:
        """反过来调小：老单子会冒出没派过的单号，算成“在办”，以后的查错牵连全被挡住。"""
        self.opened()
        r_edit.edit(self.store, [{"do": "改译名", "seen": r_state.stamp_of(self.store, self.now.edits, "name_table"),
                                  "source": "Aldenbrook", "text": "老溪镇"}])
        ids = [i.segment_id for i in r_ripple.find(self.store).items]
        self.ask({"kind": "牵连", "ids": ids})
        with mock.patch.object(r_review, "PER_SHEET", 1):
            self.assertEqual([c["state"] for c in r_review.cases(self.store)], ["交回了"])


class TestJoinedWithNothingWritten(ReviseBook):
    def test_an_empty_translation_is_refused(self) -> None:
        """并两段没译的，整段译文写成空的：现在照收，记成“译成”，从此一版网页也出不来。应当和改译文一样当场不收。"""
        self.opened()
        now, stamps = self.now, r_state.stamps(self.now)
        rows = [s["segment_id"] for s in now.snapshot["segments"] if s["role"] == "正文"]
        a, b = next((a, b) for a, b in zip(rows, rows[1:]) if now.states[a].state == now.states[b].state == "不译")
        with self.assertRaises(ValueError):
            r_edit.edit(self.store, [{"do": "并", "id": a, "seen": stamps[a], "next": b, "seen_next": stamps[b], "text": ""}])


WRECK = "On the night of the fourth of March"


class Killed(BaseException):
    """模拟强关。"""


class TestEditedBeforeItWasSent(ReviseBook):
    """点过头、单子开出来还没发就停了；读者等不及，自己把那一处改好了。那张单子看的已经不是现在这一版。"""

    def test_an_unsent_question_is_not_paid_for_after_all(self) -> None:
        self.opened()
        ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
        case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])
        real = self.disp.create_work_order

        def create(**kwargs):
            real(**kwargs)
            self.disp.stop_book()

        with mock.patch.object(self.disp, "create_work_order", create):
            r_review.send(self.store, self.disp, case)
        self.assertEqual(self.sent_since(), [])
        self.change(self.sid(WRECK), "我自己改好了。")
        self.reopen()
        self.disp.resume_book()
        self.assertTrue(r_review.send(self.store, self.disp, case))
        self.assertEqual(self.sent_since(), [])  # 现在照发照收钱，交回来的一条是“过期”
        self.assertEqual([c["state"] for c in r_review.cases(self.store)], ["没有发"])

    def test_a_half_opened_case_does_not_block_the_next_one(self) -> None:
        """两张单只开出头一张就被强关，书又改过：老单子算“没有发”，那一张却一直挂着；以后每次问牵连都停在“不在你确认过的那张单子里”。"""
        self.opened()
        r_edit.edit(self.store, [{"do": "改译名", "seen": r_state.stamp_of(self.store, self.now.edits, "name_table"),
                                  "source": "Aldenbrook", "text": "老溪镇"}])
        ids = [i.segment_id for i in r_ripple.find(self.store).items]
        with mock.patch.object(r_review, "PER_SHEET", 1):
            ask, real, opened = {"kind": "牵连", "ids": ids}, self.disp.create_work_order, []
            case = r_review.accept(self.store, ask, r_review.offer(self.store, ask)["token"])

            def create(**kwargs):
                if opened:
                    raise Killed
                opened.append(real(**kwargs))

            with mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Killed):
                r_review.send(self.store, self.disp, case)
            self.reopen()
            self.change(ids[-1], "我自己改好了，老溪镇。")
            self.assertTrue(r_review.send(self.store, self.disp, case))
            self.ask({"kind": "牵连", "ids": ids[:1]})
        self.assertEqual(self.store.get_book_meta()["run_state"], "running")


class TestTheReadersCeiling(ReviseBook):
    def test_a_small_question_does_not_lower_the_ceiling_for_the_next(self) -> None:
        """真连接的默认上限是“现在这个上限”。问一次就把全书的上限降到这一次的最高，下一次照默认就不够它自己说的最高。"""
        self.opened()
        with mock.patch.object(pricing, "default_cap", lambda store, spent, est: max(spent, store.get_book_meta()["budget_limit_micros"])):
            first = self.store.get_book_meta()["budget_limit_micros"]
            ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
            made = r_review.offer(self.store, ask)
            self.assertLess(made["most"], first)
            self.assertTrue(r_review.send(self.store, self.disp, r_review.accept(self.store, ask, made["token"])))
            again = r_review.offer(self.store, self.question("The bell was heard at two", "“两点”是凌晨还是下午？"))
            self.assertLess(again["most"], first)
            self.assertGreaterEqual(again["cap_micros"], again["most"])
