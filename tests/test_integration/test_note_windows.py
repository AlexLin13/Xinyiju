"""统筹一件装不下、分几窗办：同一本书和一件办成的对得上，第三窗出事只办第三窗，前面改过要看新价，欠着的只欠自己。

海港小书的候选是通读真交来的七个，限成一窗三个，一定分三窗；1860 个候选的那本照真预置型号的大小算，一直办到复审、重开。
"""

from __future__ import annotations

import json
import unittest
from collections import Counter
from dataclasses import replace
from unittest import mock

from tests.n_books import NoteBook
from tests.n_long_book import CrowdedCase, label
from tests.test_translate.test_notes import LAMP, LOG, PETREL
from xinyiju import commission as cm
from xinyiju import app_annex, decisions, n_flow, n_state, n_windows, quote
from xinyiju.connector import ConnectorQueryResult, ConnectorResponse
from xinyiju.e_flow import translate_book

WINDOWS = ["np_w01", "np_w02", "np_w03"]


class WindowCase(NoteBook):
    def open_windowed(self, **kwargs) -> None:
        self.open_noted(**kwargs)
        self.windows_of(3)

    def went(self, prefix: str = "") -> list[str]:
        return [r["order_id"] for r in self.requests() if r["order_id"].startswith(prefix)]

    def item(self, what: str = "AI 注") -> dict:
        return next(x for x in n_state.standing(self.store) if x["what"] == what)

    def rename(self, *translations: str) -> None:
        """停着的时候读者改船名（可以接连改几回），回到翻译那一步把正文里的旧译法复看掉，再往下办。"""
        for words in translations:
            self.assertTrue(quote.set_names(self.store, names=[("Swallow", words, None)]))
            self.assertIsNotNone(translate_book(self.store, self.disp, snapshot=self.snapshot))

    def spoil(self, uid: str, reply, *, times: int) -> None:
        """这一窗的头几次回件换成 reply(原来备的)。"""
        left = [times]

        def answer(request, made):
            if request.units[0].unit_id == uid and left[0]:
                left[0] -= 1
                return reply(made())
            return made()

        self.answer("note_window", answer)


class TestSameBookBothWays(WindowCase):
    def test_windows_settle_what_one_piece_settles(self) -> None:
        """同一本书、同样的回件册，一件办和分三窗办：题目、候选的去处、留下的注都一样；K0004 在第二窗，并进第一窗定的那道题。"""
        def places(plan) -> dict[str, str]:
            return {**{cid: t["question"] for t in plan["topics"] for cid in t["candidate_ids"]}, **{s["candidate_id"]: s["why"] for s in plan["skipped"]}}

        self.open_noted()
        self.assertTrue(self.annotate())
        one = places(n_state.NoteFacts(self.store).plan), self.in_use()
        self.setUp()
        self.open_windowed()
        self.assertTrue(self.annotate())
        facts = n_state.NoteFacts(self.store)
        self.assertEqual((places(facts.plan), self.in_use()), one)
        self.assertEqual(self.went("np_"), WINDOWS)
        self.assertEqual({t["topic_id"]: t["candidate_ids"] for t in facts.plan["topics"]}["J0001"], ["K0001", "K0004"])
        self.assertEqual(facts.plan["topics"][0]["sources"][1], {
            "candidate_id": "K0004", "segment_id": self.sid("On the night"), "part": "T01", "no": 4,
            "translation_version_id": facts.candidates[3]["translation_version_id"]})
        first, second, third = (r["step_context"] for r in self.requests("note_window"))
        self.assertEqual([[c["candidate_id"] for c in x["candidates"]] for x in (first, second, third)],
                         [["K0001", "K0002", "K0003"], ["K0004", "K0005", "K0006"], ["K0007"]])
        # 首窗就带全书目录和译名依据，后窗另带前面全部的题和不注的理由
        for x in (first, second, third):
            self.assertEqual(len(x["chapters"]), 4)
            self.assertTrue(x["glossary"])
        self.assertEqual((first["old_topics"], first["old_skipped"], first["may_touch"], first["last_window"]), ([], [], 0, False))
        self.assertEqual([t["topic_id"] for t in third["old_topics"]], ["J0001", "J0002", "J0003", "J0004"])
        self.assertEqual([s["candidate_id"] for s in second["old_skipped"]], ["K0002"])
        self.assertEqual((third["first_new_topic"], third["last_window"], third["may_touch"]), ("J0005", True, 1))
        self.assertNotIn("sources", json.dumps(self.requests("note_window"), ensure_ascii=False))  # 从哪一份来只供程序核对
        self.assertEqual(self.publish().web_version, "v0001")
        self.assertEqual((self.item()["state"], self.item()["done"], self.item()["total"]), ("已留", 5, 5))

    def test_presets_across_windows(self) -> None:
        """独立写死的几样：两种叫法是同一样东西、同一个名字是两样东西、后一章讲明了、有意留到后面的、并错了又拆开。"""
        self.open_windowed(guide=False)
        rowe, kept, night = (self.sid(x) for x in ("Captain Rowe", "He kept it", "On the night of the fourth"))
        petrel = self.candidates[6]["segment_id"]

        def topic(tid, cids, sid, quote, question, **more):
            return {"topic_id": tid, "candidate_ids": cids, "segment_id": sid, "quote": quote, "question": question, "misread": "", "avoid": "",
                    "needs": [], "names": [], "covers": "", **more}

        nothing = {k: [] for k in n_windows.FIELDS if k != "whole_checked"}
        told = {
            # 灯、三十年、日志各成一题
            "w01": {**nothing, "topics": [topic("J0001", ["K0001"], rowe, LAMP, "灯为什么难点着？", names=["那盏灯"]),
                                          topic("J0002", ["K0002"], kept, "三十年", "是哪三十年？"), topic("J0003", ["K0003"], kept, LOG, "为什么记船？")]},
            # K0004 换了叫法说的还是灯；看了后文，灯那道题不许提沉船；K0006 的钟是另一样，单立一题
            "w02": {**nothing, "joined": [{"candidate_id": "K0004", "topic_id": "J0001"}],
                    "topics": [topic("J0004", ["K0005", "K0006"], night, "沙洲", "撞上的是哪里？")],
                    "changed": [{**{k: v for k, v in topic("J0001", [], rowe, LAMP, "灯为什么难点着？", avoid="不提有船触礁", names=["那盏灯", "岸上的火"]).items()
                                    if k != "candidate_ids"}, "why": "这一窗才知道后来有船触礁"}]},
            # 三十年那道原注讲过，撤；K0006 归错了，拿出来归到日志那一题；K0002 原来归的题撤了，跟着不注
            "w03": {**nothing, "topics": [topic("J0005", ["K0007"], petrel, "海燕号", "又是哪条船？")],
                    "dropped": [{"topic_id": "J0002", "why": "原注已经说了"}]}}
        self.answer("note_window", lambda request, made: {"find_words": [], "read_segments": [], "look_back": [], **told[request.units[0].unit_id],
                                                          "whole_checked": request.units[0].unit_id == "w03"})
        self.answer("note_write", lambda request, made: {"notes": [{"topic_id": u.unit_id, "text": "一句话。", "why_not": ""} for u in request.units]})
        self.assertTrue(self.annotate())
        plan = n_state.NoteFacts(self.store).plan
        self.assertEqual({t["topic_id"]: t["candidate_ids"] for t in plan["topics"]},
                         {"J0001": ["K0001", "K0004"], "J0003": ["K0003"], "J0004": ["K0005", "K0006"], "J0005": ["K0007"]})
        self.assertEqual(plan["skipped"], [{"candidate_id": "K0002", "why": "原注已经说了"}])
        self.assertEqual(self.requests("note_window")[2]["step_context"]["old_topics"][0]["names"], ["那盏灯", "岸上的火"])
        written = {u["payload"]["question"]: u["payload"]["avoid"] for r in self.requests("note_write") for u in r["units"]}
        self.assertEqual(written, {"灯为什么难点着？": "不提有船触礁", "为什么记船？": "", "撞上的是哪里？": "", "又是哪条船？": ""})


class TestThirdWindow(WindowCase):
    def test_a_bad_third_window_costs_only_its_own_tries(self) -> None:
        self.open_windowed()
        bad = [True]
        self.answer("note_window", lambda request, made: "我想不出来。" if bad and request.units[0].unit_id == "w03" else made())
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("np_"), [*WINDOWS, "np_w03"])  # 首发一次、带毛病再派一次，就此没办成
        self.assertEqual((self.item()["state"], self.item("导读")["state"]), ("失败", "已留"))
        self.assertIn("第 3 窗", self.item()["words"])
        before = self.tables()
        self.windows_of(1)  # 换个装法也不能把没办成的那一窗重置
        self.reopen()
        self.assertTrue(self.annotate())
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.publish().web_version, "v0001")
        self.assertIn("没有办成", n_state.annotations(self.store).said["AI 注"])
        # 看过单子点了头，只重办第三窗；前两窗、写好的导读都不重买，补回来的注落进书里，另出一版
        bad.clear()
        offer = app_annex.offer(self.store, "AI 注")
        self.assertEqual([(x["order"], x["units"]) for x in offer["items"]], [("np_w03", ["w03"])])
        self.assertTrue(app_annex.accept(self.store, "AI 注", offer["token"]))
        sent = len(self.went())
        self.assertTrue(self.annotate())
        self.assertEqual([o for o in self.went()[sent:] if o.startswith(("np_", "gd_"))], ["np_w03_2"])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})
        self.assertEqual(self.publish().web_version, "v0002")

    def test_broken_off_in_the_third_window_goes_on_with_the_same_sheet(self) -> None:
        """第三窗头一次交回半截就关掉：重开以后还是那一张，用剩下的那一次；前两窗一次也不重发。"""
        self.open_windowed(guide=False)
        self.spoil("w03", lambda made: json.dumps(made, ensure_ascii=False)[:60], times=1)

        class Cut(Exception):
            pass

        real = self.disp.execute_claimed_attempt

        def once(claimed):
            got = real(claimed)
            if claimed.order_id == "np_w03":
                raise Cut
            return got

        self.disp.execute_claimed_attempt = once
        with self.assertRaises(Cut):
            self.annotate()
        self.assertEqual(self.went(), WINDOWS)
        self.assertEqual(self.item()["state"], "在办")
        self.reopen()
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("np_"), [*WINDOWS, "np_w03"])
        self.assertTrue(self.requests()[3]["feedback"])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})
        self.assertEqual(self.item()["state"], "已留")

    def test_a_late_reply_changes_nothing(self) -> None:
        self.open_windowed(guide=False)
        self.assertTrue(self.annotate())
        attempt = self.disp.list_attempts("np_w02")[0]["attempt_id"]
        before = n_state.NoteFacts(self.store).plan, self.in_use()
        self.disp.deliver_external_response(ConnectorResponse(attempt, "ok", raw_text="{}", actual_cost_micros=10_000))
        self.assertTrue(self.annotate())
        self.assertEqual((n_state.NoteFacts(self.store).plan, self.in_use(), len(self.went("np_"))), (*before, 3))

    def test_no_answer_on_the_third_window_is_unknown_not_failed(self) -> None:
        """第三窗发出去没有回音：先前两窗照算，这一项记“未知”，不当成没办成，也不另开新窗。"""
        self.open_windowed(guide=False)
        real = self.fake.send

        def send(request):
            got = real(request)
            return replace(got, status="no_response", raw_text=None, actual_cost_micros=None) if request.order_id == "np_w03" else got

        self.fake.send = send
        self.fake.send_guarded = lambda request, gate: send(request)
        self.fake.query = lambda *_: ConnectorQueryResult("x", "unknown")
        self.assertFalse(self.annotate())
        self.assertEqual((self.item()["state"], self.went("np_")), ("未知", WINDOWS))
        self.assertFalse(self.annotate())
        self.assertEqual(self.went("np_"), WINDOWS)

    def test_mistakes_are_sent_back_with_what_is_wrong(self) -> None:
        """漏一个、重一个、并成一圈：不收，不往下走；带着毛病说明再派一次。"""
        wrong = {
            "没有去处": lambda made: {**made, "topics": made["topics"][:-1]},
            "两个去处": lambda made: {**made, "skipped": [{"candidate_id": "K0007", "why": "重"}]},
            "并成了一圈": lambda made: {**made, "merged": [{"topic_id": "J0001", "into": "J0001", "why": "自己并自己"}]}}
        for words, reply in wrong.items():
            with self.subTest(words):
                self.setUp()
                self.open_windowed(guide=False)
                self.spoil("w03", reply, times=1)
                self.assertTrue(self.annotate())
                self.assertEqual(self.went("np_"), [*WINDOWS, "np_w03"])
                self.assertIn(words, self.requests()[3]["feedback"])
                self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})

    def test_unsettled_at_the_end_is_not_frozen(self) -> None:
        self.open_windowed(guide=False)
        self.spoil("w03", lambda made: {**made, "unsettled": [{"ids": ["J0003", "J0004"], "why": "钟声和沙洲像是一件事，差前一章的原文"}]}, times=1)
        self.assertTrue(self.annotate())
        self.assertEqual((self.went(), n_state.NoteFacts(self.store).plan), (WINDOWS, None))
        self.assertEqual(self.item()["state"], "失败")
        self.assertIn("像是一件事", self.item()["words"])
        offer = app_annex.offer(self.store, "AI 注")  # 要再定一回也得点头，只办最后那一窗
        self.assertEqual([x["order"] for x in offer["items"]], ["np_w03"])
        self.assertTrue(app_annex.accept(self.store, "AI 注", offer["token"]))
        self.assertTrue(self.annotate())
        self.assertEqual((self.went("np_"), self.item()["state"]), ([*WINDOWS, "np_w03_2"], "已留"))

    def test_looking_back_by_number(self) -> None:
        """照号回查：题号给它名下的候选，没有的号写明；查了一次就要交。"""
        self.open_windowed(guide=False)
        asked = {"find_words": [], "read_segments": [], "look_back": ["J0001", "K0002", "K0099"], **{k: [] for k in n_windows.FIELDS}, "whole_checked": False}
        self.answer("note_window", lambda request, made: asked if (request.units[0].unit_id, request.step_no) == ("w03", 1) else made())
        self.assertTrue(self.annotate())
        given = self.requests("note_window")[-1]["step_context"]
        self.assertEqual([x["candidate_id"] for x in given["looked_back"]], ["K0001", "K0004", "K0002"])
        self.assertIn(self.sid("Captain Rowe"), [x["segment_id"] for x in given["looked_up"]])
        self.assertTrue(any("K0099" in x for x in given["not_given"]))
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})


class TestFrontWindowChanged(WindowCase):
    def until_two(self) -> None:
        """办完两窗停下。"""
        self.open_windowed(guide=False)
        real = self.disp.execute_claimed_attempt

        def send(claimed):
            got = real(claimed)
            if claimed.order_id == "np_w02":
                self.disp.stop_book()
            return got

        self.disp.execute_claimed_attempt = send
        self.assertFalse(self.annotate())
        self.reopen()
        self.disp.resume_book()

    def test_the_same_words_in_a_new_version_are_kept(self) -> None:
        """改过名又改回来：译文换了两版，字和先前一样，办过的窗照用。"""
        self.until_two()
        shown = self.requests("note_window")[1]["step_context"]["segments"]
        before = {m["segment_id"]: cm.adopted_version(self.store, "translation", m["segment_id"]) for m in shown}
        self.rename("飞燕号", "燕子号")
        self.assertNotEqual({sid: cm.adopted_version(self.store, "translation", sid) for sid in before}, before)
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("np_"), WINDOWS)

    def test_changed_words_wait_for_the_new_price(self) -> None:
        """第二窗才看到的段改了：第一窗照用，从第二窗起停下等人看过新价；点一次头，两窗各重办一次。"""
        self.until_two()
        self.rename("飞燕号")
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("n")[2:], [o for o in self.went() if o.startswith("nr_")])  # 改名只多出复看旧译法的那几件；没点头以前统筹、写注一件也不发
        self.assertEqual(self.item()["state"], "未到")
        offer = app_annex.offer(self.store, "AI 注")
        self.assertEqual([(x["step"], x["order"], x["units"]) for x in offer["items"]], [("分窗统筹", "np_w02", ["w02"])])
        for words in ("第 2 窗起要重办", "译文后来改过", "前面的几窗沿用，不重复计费", "最多再预留"):
            self.assertIn(words, offer["words"])
        with self.assertRaises(cm.StaleConfirmation):
            app_annex.accept(self.store, "AI 注", "000000000000")
        self.assertTrue(app_annex.accept(self.store, "AI 注", offer["token"]))
        self.assertFalse(app_annex.accept(self.store, "AI 注", offer["token"]))  # 双击不添第二条
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("np_"), ["np_w01", "np_w02", "np_w02_2", "np_w03"])
        self.assertIn("飞燕号", json.dumps(self.requests("note_window")[2], ensure_ascii=False))
        self.assertEqual([(x.subject, x.used_for) for x in decisions.listed(self.store, decisions.REDO_ANNEX)], [("AI 注", "np_w02")])
        self.assertIsNone(app_annex.offer(self.store, "AI 注")["token"])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})
        self.assertEqual(self.item()["state"], "已留")

    def test_one_agreement_covers_one_change(self) -> None:
        """点头以后又改了一回：重办过的那一窗又不算数，旧的准许不能再用，要看新的一张。"""
        self.until_two()
        self.rename("飞燕号")
        first = app_annex.offer(self.store, "AI 注")["token"]
        self.rename("老燕号")
        with self.assertRaises(cm.StaleConfirmation):
            app_annex.accept(self.store, "AI 注", first)
        self.assertTrue(app_annex.accept(self.store, "AI 注", app_annex.offer(self.store, "AI 注")["token"]))
        real = self.disp.execute_claimed_attempt

        def send(claimed):
            got = real(claimed)
            if claimed.order_id == "np_w02_2":
                self.disp.stop_book()
            return got

        self.disp.execute_claimed_attempt = send
        self.assertFalse(self.annotate())
        self.reopen()
        self.disp.resume_book()
        self.rename("飞燕号")
        self.assertTrue(self.annotate())
        self.assertEqual(self.went("np_"), ["np_w01", "np_w02", "np_w02_2"])
        self.assertIsNotNone(app_annex.offer(self.store, "AI 注")["token"])


class TestOnlyItself(WindowCase):
    """发不出去的附项只欠自己：不撞派工的闸，不停整本书，别的附项和成品照出。"""

    def only(self, *too_big: tuple[str, str]) -> None:
        """工序、材料或单位里含着哪几个字的装不下。"""
        self.room(lambda process, units, materials, step: next(
            ("总长" for p, words in too_big if p == process and words in json.dumps([[u.payload for u in units], materials], ensure_ascii=False)), ""))

    def test_each_one_blocks_only_itself(self) -> None:
        lamp = "那时候灯塔的灯为什么难一直点着"
        cases = {
            "统筹": ((("note_plan", ""), ("note_window", "")), "容量堵", "已留", []),
            "一道题": ((("note_write", lamp),), "容量堵", "已留", [LOG, PETREL]),
            "导读": ((("guide", ""),), "已留", "容量堵", [LAMP, LOG, PETREL]),
            "一条复审": ((("note_audit", lamp),), "容量堵", "已留", [LOG, PETREL])}
        for name, (too_big, notes, guide, kept) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.open_noted()
                self.only(*too_big)
                self.assertTrue(self.annotate())
                self.assertEqual((self.item()["state"], self.item("导读")["state"]), (notes, guide))
                self.assertEqual(set(self.in_use()), set(kept))
                self.assertEqual(self.store.get_book_meta()["run_state"], "running")
                self.assertFalse([r for r in self.requests() if any(p == r["process_name"] and w in json.dumps([r["units"], r["step_context"]], ensure_ascii=False)
                                                                    for p, w in too_big)])  # 装不下的一件也没有发
                page = self.publish().index_path.read_text(encoding="utf-8")
                self.assertEqual(page.count('class="ai-note"'), len(kept))
                if name == "统筹":
                    self.assertIn("材料太长，选定的型号一次装不下", page)
                before = self.tables()
                self.assertTrue(self.annotate())  # 还是装不下，不重算出新花样，也不添版
                self.assertEqual(self.tables(), before)

    def test_a_bigger_model_picks_up_what_was_owed(self) -> None:
        self.open_noted()
        self.only(("note_plan", ""), ("note_window", ""))
        self.assertTrue(self.annotate())
        self.assertEqual(self.went(), ["gd_book", "gd_book", "na_1"])
        self.assertEqual(self.publish().web_version, "v0001")  # 完整的已经出过，后来补上的也还要落进书里
        self.assertIsNone(app_annex.offer(self.store, "AI 注")["token"])  # 换型号就接着办，不走补办
        with mock.patch.object(n_flow._Fit, "stamp", lambda this, kind: "换了型号"):
            self.windows_of(3)
            self.assertTrue(self.annotate())
        self.assertEqual(self.went()[3:], [*WINDOWS, "nw_A0001", "nw_A0003", "na_2"])
        self.assertEqual((self.item()["state"], n_state.NoteFacts(self.store).blocked), ("已留", {}))
        self.assertEqual(self.requests("note_audit")[-1]["units"][0]["unit_id"], "guide")  # 先前独自审过的导读，和补回来的注放在一起再审一回
        page = self.publish()
        self.assertEqual((page.web_version, page.index_path.read_text(encoding="utf-8").count('class="ai-note"')), ("v0002", 3))

    def test_too_little_left_is_said_apart_and_comes_back_with_more(self) -> None:
        """授权占不住和型号装不下分开说；加了授权接着办，先前办好的不重发。"""
        self.open_noted(guide=False)
        spent = cm.committed_micros(self.store)
        self.store.conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (spent + 99_999,))
        self.assertTrue(self.annotate())
        self.assertEqual((self.went(), self.store.get_book_meta()["run_state"]), ([], "running"))
        self.assertIn("授权只剩", self.item()["words"])
        self.assertIn("剩下的授权不够占住这一件", self.publish().index_path.read_text(encoding="utf-8"))
        self.setUp()
        self.open_noted(guide=False)
        spent = cm.committed_micros(self.store)
        self.store.conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (spent + 120_000,))  # 两步统筹各实花一万，写注就占不住了
        self.assertTrue(self.annotate())
        self.assertEqual(self.went(), ["np_book", "np_book", "nw_A0001"])
        self.assertEqual((self.item()["state"], self.item()["done"]), ("容量堵", 0))
        self.store.conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (spent + 10_000_000,))
        self.assertTrue(self.annotate())
        self.assertEqual(self.went(), ["np_book", "np_book", "nw_A0001", "nw_A0003", "na_1"])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})

    def test_what_was_looked_up_does_not_fit(self) -> None:
        """第一步查了，带上查到的装不下：这张单作罢，付过的照记，欠在统筹名下；导读照办。"""
        self.open_noted()
        self.room(lambda process, units, materials, step: "总长" if process == "note_plan" and step == 2 else "")
        self.assertTrue(self.annotate())
        self.assertEqual(self.went(), ["np_book", "gd_book", "gd_book", "na_1"])
        self.assertEqual((self.disp.get_work_order("np_book")["status"], self.item()["state"]), ("voided", "容量堵"))
        self.assertTrue(self.annotate())
        self.assertEqual(len(self.went()), 4)

    def test_fewer_at_a_time_until_it_fits(self) -> None:
        """写注一次只装得下一题、复审只装得下两条决定：件数减下来，每次仍给全部的清单和整章。"""
        self.open_noted()
        self.room(lambda process, units, materials, step: "输出" if len(units) > {"note_write": 1, "note_audit": 2}.get(process, 99) else "")
        self.assertTrue(self.annotate())
        self.assertEqual([[u["unit_id"] for u in r["units"]] for r in self.requests("note_write")], [["A0001"], ["A0002"], ["A0003"], ["A0004"], ["A0005"]])
        audits = self.requests("note_audit")
        self.assertEqual([[u["unit_id"] for u in r["units"]] for r in audits], [["guide", "A0001"], ["A0002", "A0004"], ["A0005"]])
        for r in audits:
            self.assertEqual([n["note_id"] for n in r["step_context"]["all_notes"]], ["A0001", "A0002", "A0004", "A0005"])
            self.assertTrue(r["step_context"]["guide_text"])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})


class TestEighteenHundredAndSixty(CrowdedCase):
    def test_every_candidate_gets_the_place_it_was_given(self) -> None:
        """1860 个候选，照 Opus 预置的真大小：一件装不下，八窗以上办完，写注、复审，半路关两回；逐号对去处，超件一件没发。"""
        self.crowded(20)
        self.assertEqual(len(n_state.NoteFacts(self.store).candidates), 1860)

        class Cut(Exception):
            pass

        for order_id in ("np_w05", "na_2"):
            real = self.disp.execute_claimed_attempt

            def cut(claimed, order_id=order_id):
                got = real(claimed)
                if claimed.order_id == order_id:
                    raise Cut
                return got

            self.disp.execute_claimed_attempt = cut
            with self.assertRaises(Cut):
                self.annotate()
            self.reopen()
        self.assertTrue(self.annotate())
        sent = Counter(r["order_id"] for r in self.requests())
        self.assertEqual(set(sent.values()), {1})
        windows = [r["step_context"]["candidates"] for r in self.requests("note_window")]
        self.assertGreaterEqual(len(windows), 8)
        self.assertLessEqual(max(map(len, windows)), 256)
        self.assertEqual([c["candidate_id"] for w in windows for c in w], [f"K{k:04d}" for k in range(1, 1861)])
        self.assertEqual(self.destinations(), {k: label(k) for k in range(1, 1861)})
        # 90 种困难各一条，困难号是 5 的倍数的复审删了；第 k 个候选头一回碰到第 k 种，都注在那里
        notes = n_state.annotations(self.store).notes
        self.assertEqual((len(notes), {n.quote for n in notes} <= {"甲乙丙"[(k - 1) % 3] + str((k + 2) // 3) for k in range(1, 190)}), (72, True))
        self.assertTrue(all(not g["kind"] for o, g in self.gated if o.startswith(("np_", "nw_", "gd_", "na_"))))
        row = next(x for x in n_state.standing(self.store) if x["what"] == "AI 注")
        self.assertEqual((row["state"], row["done"], row["total"], row["words"]), ("已留", 90, 90, "AI 注 72 条"))


if __name__ == "__main__":
    unittest.main()
