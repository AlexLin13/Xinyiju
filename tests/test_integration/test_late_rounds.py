"""翻译关往后延的几步办到底：断了再开只补缺、全办完才改名、通读要重译的了结得掉、旧报价的书照旧办完。

用海港小书、小页图，不独占什么；每条要整本办一两遍，合起来约十秒，所以不放快检。规则细处在 test_names、test_read_through。
"""

from __future__ import annotations

from dataclasses import replace
from unittest import mock

from tests.h_books import CONFIG, orders, unittest
from tests.test_translate.test_names import Broken, NamesCase
from tests.test_translate.test_read_through import PILOT, ReadCase
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import e_flow, e_names, e_state, quote, r_state
from xinyiju.d_deliver import read_snapshot


class TestBrokenOff(ReadCase):
    def test_killed_around_the_merge_only_the_rest_is_sent(self) -> None:
        self.opened()
        with mock.patch.object(e_flow, "settle_merge", side_effect=Broken), self.assertRaises(Broken):
            self.go()  # 归并的交代收下了，还没写进表
        self.reopen()

        def hook(point: str) -> None:
            if point == "e_names_settled":
                raise Broken

        with self.assertRaises(Broken):
            self.go(fault_hook=hook)  # 写进表了，复看还没派
        self.assertEqual(len(self.changes()), 1)
        self.reopen()
        self.translate()
        sent = self.sent_now()
        self.assertEqual(len(sent), len(set(sent)))
        self.assertEqual(sum(o.startswith(("mg_", "nr_")) for o in sent), 2)
        self.assertIn("把海燕号领进港来", self.text("That winter"))

    def test_killed_between_parts_and_a_changed_limit(self) -> None:
        self.opened()
        self.disp.config = replace(CONFIG, read_through_chars=170)
        real = self.disp.create_work_order

        def create(**kwargs):
            if kwargs["order_id"] == "rd_T02":
                raise Broken
            return real(**kwargs)

        with mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Broken):
            self.go()
        self.reopen()
        self.disp.config = replace(CONFIG, read_through_chars=60_000)  # 分份的阈值也变了：读过的一份照算，剩下的一份读完
        self.translate()
        sent = [o for o in self.sent_now() if not o.startswith("rd_")]
        self.assertEqual(len(sent), len(set(sent)))
        shown = {r["units"][0]["unit_id"]: [s["segment_id"] for s in r["step_context"]["reading_segments"]] for r in self.requests("read_through")}
        self.assertEqual((sorted(shown), shown["T02"][0], shown["T02"][-1]), (["T01", "T02"], self.seg("CHAPTER I."), self.seg(PILOT)))


class TestToTheEnd(ReadCase):
    def test_names_from_a_retranslation_are_merged_before_it_is_checked(self) -> None:
        """重译也会报新名字：先归并、改好那一处，再补查，补查看到的是改好的稿子。"""
        self.opened()
        data = self.read_answers(("他当引水员的表哥", "前后矛盾"), reviews={"他当引水员的表哥": {"action": "整段重译"}})
        data["译文复看"] = [r for r in data["译文复看"] if r.get("action") != "改字" or r["quote"] != "他当引水员的表哥"]
        entry = next(e for e in data["译文"] if e["开头"].startswith("The pilot, his"))
        data["重译"].append({**entry, "译文": "最先到海滩的，是引水的小罗。", "新名字": [{"source": "pilot", "translation": "引水的小罗"}]})
        data["归并"].append({"报": ["pilot", "引水的小罗"], "归到": {"source": "pilot", "translation": "引水人罗", "scope": "堂弟"}})
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        tail = [o.split("_U")[0] for o in self.sent_now()][-6:]
        self.assertEqual(tail, ["rd_T01", "tv3", "rt2", "mg_63", "nr_N0002", "ce3"])
        self.assertEqual(self.text(PILOT), "最先到海滩的，是引水人罗。")
        self.assertEqual(self.requests("copyedit")[-1]["units"][0]["payload"]["translation"], "最先到海滩的，是引水人罗。")

    def test_renaming_before_the_web_is_made_reviews_only_those_places(self) -> None:
        """全办完了、还没出网页，读者才改名：正文和题名都找，读者定的题名不动，别的一件不重办。"""
        self.opened()
        self.translate()
        ad, chapter = self.seg("BOOKS PRINTED"), self.seg("CHAPTER II.")
        before = len(self.sent_now())
        self.assertTrue(quote.set_names(self.store, names=[("T. Vale", "韦尔行", None), ("Swallow", "飞燕号", None)],
                                        titles={chapter: "燕子号沉没"}))
        with self.assertRaises(e_state.NotSettled):
            e_state.segment_states(self.store, read_snapshot(self.store))
        self.reopen()
        states = self.translate()
        self.assertTrue(all(o.startswith("nr_") for o in self.sent_now()[before:]))
        self.assertEqual(self.text("On the night"), "三月四日夜里，飞燕号撞上了沙洲。")
        self.assertEqual(self.text("The Swallow,"), "飞燕号，据作者的速写。")
        rows = {t["segment_id"]: (t["text"], t["by"]) for t in quote.table(self.store)["titles"]}
        self.assertEqual((rows[ad], rows[chapter]), (("韦尔行印行书目", "定名"), ("燕子号沉没", "读者")))
        self.assertEqual((self.text("BOOKS PRINTED"), self.text("CHAPTER II.")), ("韦尔行印行书目", "燕子号沉没"))
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertEqual([c[0] for c in self.changes()], ["归并", "读者", "复看"])
        self.assertEqual(self.go(), states)  # 再进来不重办

    def test_better_finding_never_reopens_a_book_already_on_the_web(self) -> None:
        """改名那时没认出的一处，后来的程序认得出了：还没出网页的接着问，出过网页的照旧是办完的。"""
        self.opened()
        self.translate()
        self.assertTrue(quote.set_names(self.store, names=[("Swallow", "飞燕号", None)]))
        snapshot = read_snapshot(self.store)
        with mock.patch.object(e_names, "places", return_value=[]):
            done = e_state.segment_states(self.store, snapshot)
        e_state._settled.clear()  # 换了新程序再打开：先前核过的不在手边
        with self.assertRaises(e_state.NotSettled):
            e_state.segment_states(self.store, snapshot)
        with mock.patch.object(r_state, "published", return_value=[{"web_version": "v0001"}]):
            self.assertEqual(e_state.segment_states(self.store, snapshot), done)

    def test_a_retranslation_is_checked_once_and_then_it_ends(self) -> None:
        """通读要整段重译：补查一次，再有疑问复看一次；还要重译就记没译成，不再转，也不重开通读。"""
        for again, state in ((None, "译成"), ({"action": "改字", "replacement": "堂弟"}, "译成"), ({"action": "整段重译"}, "没译成")):
            with self.subTest(again=again):
                self.setUp()
                self.opened()
                data = self.read_answers(("他当引水员的表哥", "前后矛盾"), reviews={"他当引水员的表哥": {"action": "整段重译"}})
                entry = next(e for e in data["译文"] if e["开头"].startswith("The pilot, his"))
                data["重译"].append({**entry, "译文": "最先到海滩的是那引水的表亲。"})
                if again:
                    data["校对"].append({"quote": "表亲", "issue": "还是含糊"})
                    data["译文复看"].append({"quote": "表亲", **again})
                data["译文复看"] = [r for r in data["译文复看"] if r.get("action") != "改字" or r["quote"] != "他当引水员的表哥"]
                states = self.translate()
                sid = self.seg(PILOT)
                self.assertEqual(self.late(), ["rd", "tv3", "rt2", "ce3"] + ["tv4"] * bool(again))
                self.assertEqual(states[sid].state, state)
                if state == "没译成":
                    self.assertEqual((states[sid].reasons, states[sid].translation_version_id), (("复看仍要求重译",), None))
                count = len(self.sent_now())
                self.assertEqual(self.go(), states)
                self.assertEqual(len(self.sent_now()), count)


class TestOldCommission(NamesCase):
    def test_a_book_confirmed_before_this_version_is_finished_the_old_way(self) -> None:
        """早先的版本确认的报价没有这几样：不归并、不通读，逢题名断批，开译以后也不能改名；办到一半的接着办完。"""
        self.at_quote()
        overview = self.store.get_adopted_artifact("book", artifact_kind="overview")
        with self.store.immediate_transaction() as conn:
            old = {k: v for k, v in overview.content.items() if k != "chapters"}
            version = self.store.append_artifact_version_in_tx(conn, artifact_id="book", artifact_kind="overview", content=old,
                                                               basis_versions=overview.basis_versions)
            self.store.set_adopted_version_in_tx(conn, artifact_kind="overview", artifact_id="book", version_id=version, reason="test")
        offer = quote.make_quote(self.store, gaps="照做")
        quote.accept_quote(self.store, offer["token"], gaps="照做")
        c = cm.current(self.store)
        with d.writing(self.store) as w:
            cm.grant(w, {**c, "choices": {k: v for k, v in c["choices"].items() if k not in ("AI 注", "导读", "缺口照做")}})
        self.before = len(orders(self.fake))
        self.stop_after("ce_")
        self.reopen()
        with self.assertRaisesRegex(ValueError, "已经确认开译"):
            quote.set_names(self.store, title="别的名")
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertEqual({o.split("_")[0] for o in self.sent_now()}, {"tl", "ce", "tv1"})
        self.assertIsNone(cm.late_choices(self.store))
        self.assertEqual(cm.refusal(self.store, "read_through", ["T01"], {}), "这本书的报价里没有这一步，要照原来的办法办完")
        self.assertEqual(e_state.note_candidates(self.store, read_snapshot(self.store)), [])
        self.assertEqual(len(e_state.chapters(self.store, read_snapshot(self.store))), 4)


if __name__ == "__main__":
    unittest.main()
