"""合送走整本书：图说搭正文批、复看两组一张、有据的译名异议、表行互换，和它们办不成时怎样收。

用海港小书、小页图，不独占什么；每条要整本办一遍，合起来约二十秒，所以不放快检。规则细处在 test_translate.test_together。
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from unittest import mock

from tests.h_books import CONFIG, orders, unittest
from tests import f_book_runs as f
from tests.offline_answers import answering, block, open_book, understand
from tests.test_integration.test_api_book import ApiBookCase
from tests.test_integration.test_two_signatures import THIN, TwoSignatures
from tests.test_translate.test_names import Broken, NamesCase
from xinyiju import book_app
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import deepseek, e_flow, e_names, e_state, quote
from xinyiju.config import FoundationConfig
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_apply import records_of

CAPTION, TABLE, PILOT = "The Swallow, from", "Ship\tLost", "The pilot, his cousin"


class TogetherCase(NamesCase):
    def patched(self, **methods):
        return mock.patch.multiple(type(self.fake.book), **methods)

    def state(self, states: dict, starts: str) -> str:
        return states[self.seg(starts)].state

    def of(self, prefix: str) -> list[dict]:
        """书外实收的这一种单，照先后；发过两次的有两件。"""
        return [json.loads(json.dumps(r["request_payload"])) | {"order_id": r["order_id"]}
                for r in self.fake.get_received_requests() if r["order_id"].startswith(prefix)]


class TestFigureRides(TogetherCase):
    def test_the_caption_goes_with_its_page_and_nothing_else_moves(self) -> None:
        self.opened()
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        body, caption = self.seg("On the night"), self.seg(CAPTION)
        sent = self.sent_now()
        self.assertFalse([o for o in sent if o.endswith(caption)])
        near = [{"unit_id": caption, "prev": [{"segment_id": self.seg("The bell"), "source_text": "The bell was heard at two in the morning."}],
                 "next": [{"segment_id": self.seg(PILOT), "source_text": "The pilot, his cousin, was the first on the beach."}]}]
        for prefix in ("tl_", "ce_"):
            sheet, = self.of(prefix + body)
            self.assertIn(caption, [u["unit_id"] for u in sheet["units"]])
            self.assertEqual(sheet["step_context"]["figure_context"], near)
        seg = next(s for s in read_snapshot(self.store)["segments"] if s["segment_id"] == caption)
        self.assertEqual(seg["belongs_to"], [])
        self.assertEqual(self.text(CAPTION), "燕子号，据作者的速写。")
        # 没有主体的表、注仍各自一张
        self.assertTrue({f"tl_{self.seg(x)}" for x in (TABLE, "The light was first lit")} <= set(sent))

    def test_a_missing_caption_is_asked_for_alone_with_its_context(self) -> None:
        self.opened()
        caption, real = self.seg(CAPTION), type(self.fake.book)._translate
        seen: list[dict] = []

        def forgets(book, request, ctx):
            made = real(book, request, ctx)
            if any(u.unit_id == caption for u in request.units):
                seen.append(deepseek.wire_materials("translate", request.wire_units_dicts(), ctx))
                if len(request.units) > 1:
                    made["segments"] = [s for s in made["segments"] if s["segment_id"] != caption]
            return made

        with self.patched(_translate=forgets):
            states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        first, again = self.of("tl_" + self.seg("On the night"))
        self.assertEqual((len(first["units"]), [u["unit_id"] for u in again["units"]]), (4, [caption]))
        self.assertEqual([len(states[u["unit_id"]].versions) for u in first["units"]][:1], [1])  # 收下的不重译
        self.assertEqual(set(seen[0]["figure_context"][0]["prev"][0]), {"segment_id"})
        self.assertEqual(seen[1]["figure_context"][0]["prev"][0]["source_text"], "The bell was heard at two in the morning.")

    def test_a_book_begun_when_captions_went_alone_is_finished_that_way(self) -> None:
        """从前的分法：图说单派。开到一半（正文批开了、图说还没开）、全开了没发，两种都照存下来的办，不拿新分批去比。"""
        old = lambda: mock.patch.object(e_state, "chapters_known", return_value=False)  # noqa: E731
        for cut in ("tl_头几张", "tl_全开"):
            with self.subTest(cut):
                self.setUp()
                self.opened()
                caption = self.seg(CAPTION)
                real = self.disp.create_work_order

                def create(**kwargs):
                    if kwargs["order_id"] == f"tl_{caption}" and cut == "tl_头几张":
                        raise Broken
                    real(**kwargs)
                    if kwargs["order_id"].startswith("tl_") and cut == "tl_全开":
                        self.disp.stop_book()

                with old(), mock.patch.object(self.disp, "create_work_order", create):
                    try:
                        self.go()
                    except Broken:
                        pass
                if cut == "tl_全开":
                    self.disp.resume_book()
                self.reopen()
                self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})
                sent = self.sent_now()
                self.assertEqual((sent.count(f"tl_{caption}"), sent.count(f"ce_{caption}"), len(sent)), (1, 1, len(set(sent))))
                rules = e_state.batch_rules(self.store, read_snapshot(self.store))
                self.assertFalse(rules["ride"])  # 进度上的总数也照旧数


class TestTwoGroupsOneSheet(TogetherCase):
    """一页一批：第一章成两批，三条疑问；第二章另一批，一条。"""

    ISSUES = {"谁也不信那盏灯守得住": "读成守卫", "他守了三十年": "原文是十三年", "凡有船经过都记下来": "有没有漏", "头一个赶到海滩的": "看看"}

    def begin(self, **rules: dict) -> None:
        self.opened()
        self.disp.config = replace(CONFIG, batch_size=1)
        data = self.answers()
        data["校对"] = [{"quote": q, "issue": i} for q, i in self.ISSUES.items()]
        data["译文复看"] = [{"quote": q, "action": "维持"} for q in self.ISSUES if q not in rules] + [
            {"quote": q, **rule} for q, rule in rules.items()] + [r for r in data["译文复看"] if r["quote"] == "他当引水员的表哥"]
        self.a, self.b = self.seg("Captain Rowe"), self.seg("He kept it")

    def first_review(self) -> list[dict]:
        return self.of("tv1_")

    def test_three_doubts_of_two_batches_on_one_sheet_and_the_other_chapter_apart(self) -> None:
        self.begin(谁也不信那盏灯守得住={"action": "改字", "replacement": "谁也不信那盏灯能一直点着"})
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        one, other = self.first_review()
        self.assertEqual((one["order_id"], other["order_id"]), (f"tv1_{self.a}", f"tv1_{self.seg('On the night')}"))
        ids = [u["unit_id"] for u in one["units"]]
        self.assertEqual(one["step_context"]["groups"], [{"batch": self.a, "doubt_ids": ids[:1], "segment_ids": [self.a]},
                                                         {"batch": self.b, "doubt_ids": ids[1:], "segment_ids": [self.b]}])
        # 问的话、给的原文译文和各开各的时候一样，只多一张分组的单子；内部的号不外发
        self.assertEqual([(u["payload"]["segment_id"], u["payload"]["quote"], u["payload"]["issue"]) for u in one["units"]],
                         [(self.a, "谁也不信那盏灯守得住", "读成守卫"), (self.b, "他守了三十年", "原文是十三年"), (self.b, "凡有船经过都记下来", "有没有漏")])
        self.assertEqual([(m["segment_id"], m["translation"]) for m in one["step_context"]["segments"]],
                         [(self.a, "一八二〇年春天，罗船长来到奥尔登布鲁克，那时港里还满是冰，谁也不信那盏灯守得住。"), (self.b, f"他守了三十年，凡有船经过都记下来。[[注:{self.seg('The log')}]]")])
        self.assertNotIn("groups", other["step_context"])
        self.assertNotIn("check_data", json.dumps(one))
        self.assertIn("能一直点着", self.text("Captain Rowe"))
        rows = {tuple(r["doubt_ids"]): (r["segment_id"], r["status"], r["after_version_id"] is not None) for r in records_of(self.store, one["order_id"])}
        self.assertEqual(rows, {(ids[0],): (self.a, "已落", True), (ids[1],): (self.b, "维持", False), (ids[2],): (self.b, "维持", False)})
        self.assertEqual(self.go(), states)  # 再看一遍、重开再看一遍，都认得
        self.reopen()
        self.assertEqual(self.go(), states)

    def test_doubts_from_the_reading_are_paired_the_same_way(self) -> None:
        """通读的疑问也照批归组，同一章两组一张；出自分开读的两份的，看到的范围不一样，不合。"""
        real = e_flow._Rounds._parts

        def cut(rounds, segment_ids):  # 一章也从中间分成两份读
            segment_ids = list(segment_ids)
            at = segment_ids.index(self.b)
            return [segment_ids[:at], segment_ids[at:]]

        for name, parts, sheets in (("一份读完", real, 1), ("分开读的", cut, 2)):
            with self.subTest(name), mock.patch.object(e_flow._Rounds, "_parts", parts):
                self.setUp()
                self.begin()
                data = self.fake.book.data
                data["校对"], data["通读"] = [], {"doubts": [{"quote": q, "issue": "接不上"} for q in list(self.ISSUES)[:2]], "candidates": []}
                self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})
                self.assertEqual(len(self.of("tv3_")), sheets)

    def test_joint_answers_keep_every_number_and_strays_are_asked_again(self) -> None:
        """同一段两条疑问一次答，两个号都留着；头一次交的跨了组、串到别组的段、还漏了一条：收下对的，只追缺的。"""
        self.begin()
        real, asked = type(self.fake.book)._translation_review, []

        def review(book, request, ctx):
            if not request.order_id.startswith("tv1_") or "groups" not in ctx:
                return real(book, request, ctx)
            ids = [u.unit_id for u in request.units]
            asked.append((ids, deepseek.wire_materials("translation_review", request.wire_units_dicts(), ctx)["groups"]))
            edit = {"action": "改字", "quote": "他守了三十年", "replacement": "他守了十三年"}
            if len(asked) == 1:  # 第一条答对；第二、三条合答，却指到别组的段上
                return {"decisions": [{"doubt_ids": ids[:1], "action": "维持"}, {"doubt_ids": ids[1:], "segment_id": self.a, **edit}]}
            return {"decisions": [{"doubt_ids": ids, "segment_id": self.b, **edit}]}

        with self.patched(_translation_review=review):
            states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        (first, _), (again, left) = asked
        self.assertEqual((again, left), (first[1:], [{"batch": self.b, "doubt_ids": first[1:], "segment_ids": [self.b]}]))
        self.assertTrue(self.text("He kept it").startswith("他守了十三年"))
        landed, = [r for r in records_of(self.store, f"tv1_{self.a}") if r["status"] == "已落"]
        self.assertEqual(landed["doubt_ids"], first[1:])

    def test_never_answered_doubts_leave_the_segment_unfinished(self) -> None:
        self.begin()
        real = type(self.fake.book)._translation_review

        def review(book, request, ctx):
            made = real(book, request, ctx)
            return {"decisions": [x for x in made["decisions"] if x["doubt_ids"] != [request.units[-1].unit_id]]} if "groups" in ctx else made

        with self.patched(_translation_review=review):
            states = self.translate()
        self.assertEqual((self.state(states, "Captain Rowe"), self.state(states, "He kept it")), ("译成", "没校完"))
        self.assertIn("没有交回", states[self.b].reasons[0])

    def test_a_second_group_sent_back_for_retranslation(self) -> None:
        """第二组要整段重译：重译认得出是哪张合送的单子要的，补查一次、再复看一次；重译办不成的原位标没译成。"""
        self.begin(他守了三十年={"action": "整段重译"})
        key = next(e for e in self.fake.book.data["译文"] if e["开头"].startswith("He kept it"))
        self.fake.book.data["重译"].append({**key, "译文": "他一守十三年，有时记下过往的船。[[注:2]]"})
        self.fake.book.data["校对"].append({"quote": "有时记下", "issue": "原文是每一条船"})
        self.fake.book.data["译文复看"].append({"quote": "有时记下", "action": "改字", "replacement": "记下每一条"})
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        kinds = [o.split("_")[0] for o in self.sent_now() if o.endswith(self.b)]
        self.assertEqual(kinds, ["tl", "nr", "ce", "rt", "ce2", "tv2"])
        again, = self.of("rt_")
        self.assertEqual([x["quote"] for x in again["units"][0]["payload"]["retranslate_doubts"]], ["他守了三十年"])
        self.assertTrue(self.text("He kept it").startswith("他一守十三年，记下每一条过往的船。"))
        self.assertNotIn("name_doubts_wanted", self.of("ce2_")[0]["step_context"])  # 译名只收一次异议

    def test_a_failed_retranslation_and_a_failed_small_edit(self) -> None:
        self.begin(他守了三十年={"action": "整段重译"}, 谁也不信那盏灯守得住={"action": "改字", "replacement": ""})
        real = type(self.fake.book)._translation_review

        def review(book, request, ctx):
            made = real(book, request, ctx)
            for x in made["decisions"]:
                if x.get("quote") == "谁也不信那盏灯守得住":
                    x["quote"] = "译文里没有的话"
            return made

        def fails(book, request, ctx):
            return "写不出" if "previous_translation" in request.units[0].payload else translate(book, request, ctx)

        translate = type(self.fake.book)._translate
        with self.patched(_translation_review=review, _translate=fails):
            states = self.translate()
        broken, kept = states[self.b], states[self.a]
        self.assertEqual((broken.state, broken.translation_version_id, broken.reasons), ("没译成", None, ("整段重译没有办成",)))
        self.assertEqual((kept.state, kept.translation_version_id), ("没校完", kept.versions[0]))  # 小改没落上，原译照用
        self.assertIn("找不到", kept.reasons[0])

    def test_a_harmful_edit_can_be_traced_back_word_by_word(self) -> None:
        """复看把“有时”改没了，程序只核结构、拦不住；但改前、改后、哪条疑问、结论怎样写都留着，一条一条查得回来。"""
        self.begin(凡有船经过都记下来={"action": "改字", "replacement": "船都记下来"})
        entry = next(e for e in self.fake.book.data["译文"] if e["开头"].startswith("He kept it"))
        entry["译文"] = "他守了三十年，有时凡有船经过都记下来。[[注:2]]"
        self.fake.book.data["校对"][2]["quote"] = "有时凡有船经过都记下来"
        self.fake.book.data["译文复看"] = [{**r, "quote": "有时凡有船经过都记下来"} if "船经过" in r["quote"] else r for r in self.fake.book.data["译文复看"]]
        self.translate()
        order = f"tv1_{self.a}"
        r, = [r for r in records_of(self.store, order) if r["status"] == "已落"]
        text = lambda v: self.store.get_artifact_by_version_id(v).content["translation"]  # noqa: E731
        self.assertEqual(("有时" in text(r["before_version_id"]), "有时" in text(r["after_version_id"])), (True, False))
        asked = {u["unit_id"]: u["payload"] for u in self.disp.get_work_order(order)["target_units"]}
        self.assertEqual([asked[q]["issue"] for q in r["doubt_ids"]], ["有没有漏"])
        ruled = self.store.get_artifact_by_version_id(r["decision_version_id"]).content
        self.assertEqual((ruled["quote"], ruled["replacement"]), ("有时凡有船经过都记下来", "船都记下来"))
        self.assertIn("“有时”“大约”", self.of("tv1_")[0]["format_instructions"])

    def test_no_room_or_no_chapter_evidence_means_one_sheet_each(self) -> None:
        for name, patch in {"装不下": mock.patch.object(e_flow._Rounds, "_fits", lambda _, sheet: "groups" not in sheet.materials),
                            "章界没有依据": mock.patch.object(e_state, "chapters_known", return_value=False)}.items():
            with self.subTest(name), patch:
                self.setUp()
                self.begin()
                self.translate()
                self.assertEqual(len(self.first_review()), 3)
                self.assertFalse([r for r in self.first_review() if "groups" in r["step_context"]])

    def test_a_round_cut_off_after_its_first_sheet(self) -> None:
        """旧程序只开出头一组的单就断：换了新程序，那一张照原样发，剩下的不和它并，号不重。反过来合送的也认得。"""
        self.begin()
        real = self.disp.create_work_order

        def create(**kwargs):
            if kwargs["order_id"] == f"tv1_{self.b}":
                raise Broken
            return real(**kwargs)

        with mock.patch.object(e_state, "chapters_known", return_value=False), \
                mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Broken):
            self.go()
        book = self.fake.book
        self.reopen()
        self.fake.book, self.disp.config = book, replace(CONFIG, batch_size=1)
        self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})
        numbers = [u["unit_id"] for r in self.first_review() for u in r["units"]]
        self.assertEqual((len(self.first_review()), len(numbers), len(set(numbers))), (3, 4, 4))

    def test_a_forged_group_is_not_believed(self) -> None:
        self.begin()
        self.stop_after("tv1_")
        order_id, row = f"tv1_{self.a}", None
        for name, change in {"疑问挂到别组": lambda u: u["check_data"].update(group=self.b), "没有这一批": lambda u: u["check_data"].update(group="U0099")}.items():
            with self.subTest(name):
                row = row or self.store.conn.execute("SELECT target_units_json FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()[0]
                units = json.loads(row)
                change(units[0])
                self.write(order_id, units)
                with self.assertRaises(e_state.FactsBroken):
                    self.go()
        self.write(order_id, json.loads(row))
        self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})

    def write(self, order_id: str, units: list) -> None:
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE work_orders SET target_units_json = ?, remaining_units_json = ? WHERE order_id = ?",
                         (*[json.dumps(units, ensure_ascii=False)] * 2, order_id))


class TestNamesDoubted(TogetherCase):
    """校对拿着原文疑机器定的译名：只提，不改；归并时裁定一次，改了的照旧译法一处一处复看，连题名。"""

    def doubt(self, *rows: tuple, verdict: str | None = None) -> None:
        """rows：（哪一段里的话，表里哪个原名，范围，作证的原文）。verdict 是“T. Vale”裁定成什么，不给的维持。"""
        data = self.answers()
        data["译名疑问"] = [{"在": a, "source": b, "scope": c, "source_quote": q, "why": "和这句说的对不上"} for a, b, c, q in rows]
        data["译名裁定"] = [{"source": "T. Vale", "translation": verdict}] if verdict else []

    def opened_with_the_colophon(self) -> str:
        """版权页也译，好让题名里和正文里各有一处“T. 韦尔”。"""
        self.at_quote(gaps="照做")
        first = self.seg("Printed for T. Vale")
        asked = {"gaps": "照做", "choices": {first: True}}
        quote.accept_quote(self.store, quote.make_quote(self.store, **asked)["token"], **asked)
        self.before = len(orders(self.fake))
        return first

    def test_a_machine_name_is_ruled_once_and_reviewed_place_by_place(self) -> None:
        first = self.opened_with_the_colophon()
        self.doubt(("Printed for", "T. Vale", "书商", "Printed for T. Vale"), verdict="T. 维尔")
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        asked = next(u for r in self.of("mg_14") for u in r["units"])
        self.assertEqual(asked["payload"], {
            "source": "T. Vale", "translation": "T. 韦尔", "scope": "书商", "segment_id": first, "quote": "", "doubt": "和这句说的对不上",
            "context": "Printed for T. Vale, Harbour Street, 1851."})
        self.assertIn(("T. Vale", "T. 维尔", "书商", "定名"), self.names())
        self.assertEqual(self.changes()[-2], ("归并", [("T. Vale", ["T. 韦尔"], "T. 维尔")], 0))
        self.assertEqual(self.changes()[-1], ("复看", [], 1))  # 题名是复看改的，和译名表一起换
        # 正文那一处、既成的题名都经过复看才改，不是全文替换；全书只裁定这一次
        places = [u for u in self.renamed_units() if "T. 维尔" in u["issue"]]
        self.assertEqual({u["segment_id"] for u in places}, {first, self.seg("BOOKS PRINTED")})
        self.assertEqual((self.text("Printed for T. Vale"), self.text("BOOKS PRINTED")), ("T. 维尔印行，海港街，一八五一年。", "T. 维尔印行书目"))
        self.assertEqual([o for o in self.sent_now() if o.startswith("mg_")], ["mg_11", "mg_14"])
        said, = e_state.name_doubts(self.store, read_snapshot(self.store))
        self.assertEqual((said["source"], said["result"]), ("T. Vale", "裁定改作“T. 维尔”"))

    def test_locked_unproved_and_upheld_names_stay(self) -> None:
        """读者锁着的只提示；作证的话原文里没有的不交去裁定；裁定说证据不够的照旧。三样都不动稿子。"""
        self.opened_with_the_colophon()
        quote.set_names(self.store, names=[("Aldenbrook", "老溪镇", None)])
        self.doubt(("By Ellen", "Aldenbrook", "海港小镇", "of Aldenbrook"), ("On the night", "Swallow", "船", "no such words"),
                   ("Printed for", "T. Vale", "书商", "Printed for T. Vale"), ("On the night", "Nobody", "", "the Swallow"))
        self.translate()
        merge, = self.of("mg_14")
        self.assertEqual([u["payload"]["source"] for u in merge["units"]], ["T. Vale"])
        self.assertTrue({("Aldenbrook", "老溪镇", "海港小镇", "读者"), ("Swallow", "燕子号", "船", "定名"), ("T. Vale", "T. 韦尔", "书商", "定名")} <= set(self.names()))
        self.assertEqual({x["source"]: x["result"] for x in e_state.name_doubts(self.store, read_snapshot(self.store))}, {
            "Aldenbrook": "这是读者定的译法，只提示，不改", "Swallow": "作证的话在这一段原文里找不到，维持原定", "T. Vale": "维持原定",
            "Nobody": "译名表里没有这一行"})

    def test_the_reader_who_fixed_it_meanwhile_wins(self) -> None:
        self.opened_with_the_colophon()
        self.doubt(("Printed for", "T. Vale", "书商", "Printed for T. Vale"), verdict="T. 维尔")
        self.stop_after("mg_14")
        quote.set_names(self.store, names=[("T. Vale", "韦尔行", None)])
        self.translate()
        self.assertIn(("T. Vale", "韦尔行", "书商", "读者"), self.names())
        self.assertEqual((self.text("Printed for T. Vale"), self.text("BOOKS PRINTED")), ("韦尔行印行，海港街，一八五一年。", "韦尔行印行书目"))

    def test_a_forged_ruling_is_not_believed(self) -> None:
        """说是归并改的，单子里却没有人疑过那一行：不认。"""
        self.opened_with_the_colophon()
        self.doubt(("Printed for", "T. Vale", "书商", "Printed for T. Vale"), verdict="T. 维尔")
        with mock.patch.object(e_flow, "settle_merge", self.forged), self.assertRaisesRegex(e_state.FactsBroken, "不是照归并单"):
            self.go()

    @staticmethod
    def forged(store, snapshot, key: str) -> None:
        if key == "11":
            return REAL_SETTLE(store, snapshot, key)
        with d.writing(store) as w:
            table = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table").content
            names = [{**n, "translation": "乱改"} if n["source"] == "Swallow" else n for n in table["names"]]
            e_names.save_table(w, {**table, "names": names}, by="归并", order_id="mg_14")
        return None


class TestThroughToThePage(ApiBookCase):
    """真命令、真报文办到网页，路上碰三样坏的：漏了搭车的图说、一条结论跨着两组、同一处两条疑问改成两样。只看离线服务实收和成品。"""

    def setUp(self) -> None:
        super().setUp()
        self.book = replace(self.book, data=copy.deepcopy(self.book.data))
        self.book.data["校对"] = [{"quote": q, "issue": "看看"} for q in ("谁也不信那盏灯守得住", "他守了三十年", "守了三十年，凡有船")]
        self.reviews: list = []
        self.service.answer = self.answer

    def answer(self, process: str, material: dict) -> dict:
        request = understand(material)
        self.heard.append(request)
        units = [u.unit_id for u in request.units]
        if process == "translation_review" and any(u.payload["issue"] == "看看" for u in request.units):
            self.reviews.append((units, request.step_context.get("groups", [])))
            if len(self.reviews) == 1:  # 跨着两组合答一条，剩下一条没答
                return {"text": json.dumps({"decisions": [{"doubt_ids": units[:2], "action": "维持"}]}), "do": "ok"}
            sid = request.units[-1].payload["segment_id"]
            return {"text": json.dumps({"decisions": [{"doubt_ids": units[:1], "action": "维持"}, *(
                {"doubt_ids": [q], "action": "改字", "segment_id": sid, "quote": a, "replacement": b}
                for q, a, b in zip(units[1:], ("他守了三十年", "守了三十年，凡有船"), ("他守了十三年", "守灯三十年，每条船")))]}), "do": "ok"}
        if process != "translate" or len(units) == 1:
            return {"text": self.book.reply(request), "do": "ok"}
        made = json.loads(self.book.reply(request))
        made["segments"] = [s for s, u in zip(made["segments"], request.units) if u.payload["role"] != "图"]
        return {"text": json.dumps(made, ensure_ascii=False), "do": "ok"}

    def tell(self, *argv, code: int) -> str:
        got, said = f.command(*argv, seams=book_app.Seams(foundation_config=FoundationConfig(uncertain_wait_seconds=0.2, batch_size=1)))
        self.assertEqual(got, code, said)
        return said

    def test_three_bad_replies_on_the_way(self) -> None:
        book = self.shelf / "真的"
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "2M", "--试读", 1, "--批处理", "都即时", code=7)
        self.confirm(book, "开工单", "--上限", "4M", code=7)
        said = self.tell("报价", book, "--缺页", "照做", "--交书前问我", code=0)
        asked = self.tell(*f.spoken_args([x for x in said.splitlines() if "--码" in x][-1]), code=5)  # 选了交书前问的：有没校完的，先停下问读者

        captions = [r for r in self.heard if r.process_name == "translate" and any(u.payload["role"] == "图" for u in r.units)]
        self.assertEqual([len(r.units) > 1 for r in captions], [True, False])  # 漏了一只，只补那一只
        self.assertEqual({len(x) for x in captions[0].step_context["figure_context"][0]["prev"]}, {1})
        self.assertEqual({len(x) for x in captions[1].step_context["figure_context"][0]["prev"]}, {2})

        (first, groups), (again, _) = self.reviews
        self.assertEqual(([len(g["doubt_ids"]) for g in groups], again), ([1, 2], first))  # 跨组的不算答过，三条都再问
        with book_app.reading(book) as store:
            snapshot = read_snapshot(store)
            states = e_state.segment_states(store, snapshot)
            sid = next(s["segment_id"] for s in snapshot["segments"] if s["text"].startswith("He kept it"))
            said = store.get_artifact_by_version_id(states[sid].translation_version_id).content["translation"]
        self.assertEqual({k for k, s in states.items() if s.state == "没校完"}, {sid})
        self.assertTrue(said.startswith("他守了三十年，凡有船经过都记下来"))  # 两样改法撞在一起，一条也不落，不以后一条为准
        self.assertIn(f"没校完：原书第 5 页的段 {sid}（和另一条改法不同的结论动到了同一处）", asked)
        self.tell(*f.spoken_args([x for x in asked.splitlines() if "--确认缺项" in x][-1]), code=0)
        html = (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")
        self.assertIn("他守了三十年，凡有船经过都记下来", html)
        self.assertIn("燕子号，据作者的速写。", html)


class TestTrialThenTheRealBatch(TwoSignatures):
    """看试读时试译过的几段，和新的分批碰在一起：一字不差的沿用；图说搭了车、后文又多出一段的老实重译，报价也不先扣。"""

    def book_of(self, *second: dict, third: tuple = ()) -> None:
        pages = [[block("b1", "The river runs east past the mill."), block("b2", "The bank is high and dry.")], list(second), list(third), [], []]
        named = {"book_title": "两页书", "author": "", "titles": {}, "names": [], "style": ""}  # 没有名字可定，译名表和试译时一样是空的
        self.book = replace(open_book("两页书", pages, 定名=named), pdf=THIN.pdf, pdf_sha256=THIN.pdf_sha256)
        self.service.answer = answering(self.book, self.hear)

    def through(self, pages: str) -> tuple[dict, list]:
        self.opened(try_translate=True, pages=pages)
        self.assertEqual(self.sent("translate"), 1)
        self.deal("定名")
        quoted = self.look("deal")
        self.do("sign", sheet="quote", token=quoted["token"])
        self.assertIn(self.code, (0, 5), self.said)
        return quoted, [r for r in self.heard if r.process_name == "translate"]

    def test_the_same_paragraphs_are_not_bought_twice(self) -> None:
        self.book_of(block("b1", "The ferry is slow."))
        quoted, told = self.through("1-2")
        self.assertEqual((sum(quoted["reused"]) > 0, len(told)), (True, 1))
        self.assertGreater(self.sent("copyedit"), 0)

    def test_a_batch_that_sees_one_more_paragraph_is_translated_again(self) -> None:
        self.book_of(block("b1", "The ferry is slow."), block("b2", "A view of the ferry.", "图", box=[0.1, 0.2, 0.5, 0.6]),
                     third=(block("b1", "The road goes on."),))
        quoted, told = self.through("1-3")
        self.assertEqual((quoted["reused"], len(told)), ([], 3))
        trial, real = (r for r in told if len(r.units) == 4)  # 后一段自己一批，谁先到不一定
        self.assertEqual([u.unit_id for u in trial.units], [u.unit_id for u in real.units])  # 段一样，只差后面那一段给不给看
        self.assertEqual([[m["source_text"] for m in r.step_context["next_context"]] for r in (trial, real)], [[], ["The road goes on."]])
        self.assertEqual([m["segment_id"] for m in real.step_context["figure_context"][0]["prev"]], [real.units[-2].unit_id])
        self.assertEqual(self.facts(lambda s: s.conn.execute("SELECT COUNT(*) FROM work_orders WHERE order_id LIKE 'tl%' AND reused_json IS NOT NULL").fetchone()[0]), 0)


REAL_SETTLE = e_flow.settle_merge


class TestTableRows(TogetherCase):
    def test_two_rows_swapped_are_flagged_doubted_and_put_back(self) -> None:
        """译文把两行的年份对调：程序数得出，校对提，复看连行带制表符改回来，落得上。"""
        self.opened()
        self.answers()
        entry = next(e for e in self.fake.book.data["译文"] if e["开头"].startswith("Ship"))
        entry["译文"] = "船名\t失事\n{{Swallow}}\t1840\n{{Petrel}}\t1831"
        wrong, right = "燕子号\t1840\n海燕号\t1831", "燕子号\t1831\n海燕号\t1840"
        self.fake.book.data["校对"].append({"quote": wrong, "issue": "两行的年份对调了"})
        self.fake.book.data["译文复看"].append({"quote": wrong, "action": "改字", "replacement": right})
        states = self.translate()
        sheet, = self.of(f"ce_{self.seg(TABLE)}")
        self.assertEqual(sheet["units"][0]["payload"]["table_check"],
                         "1831 原文在第 2 行第 2 格，译文在第 3 行第 2 格。1840 原文在第 3 行第 2 格，译文在第 2 行第 2 格。"
                         "第 1 行没有对得上的数字或记号，程序认不出它们有没有串行。")
        self.assertEqual((self.state(states, TABLE), self.text(TABLE)), ("译成", f"船名\t失事\n{right}"))

    def test_a_negation_and_a_unit_the_program_cannot_see(self) -> None:
        """意思反了、单位换了，行、格、数字都对得上，程序不吭声；校对照样提得出，两处各改各的，都落得上。"""
        self.opened()
        self.answers()
        entry = next(e for e in self.fake.book.data["译文"] if e["开头"].startswith("Ship"))
        entry["译文"] = "船名\t未失事\n{{Swallow}}\t1831 月\n{{Petrel}}\t1840"
        for wrong, right in (("未失事", "失事"), ("1831 月", "1831 年")):
            self.fake.book.data["校对"].append({"quote": wrong, "issue": "和这一格的原文不符"})
            self.fake.book.data["译文复看"].append({"quote": wrong, "action": "改字", "replacement": right})
        states = self.translate()
        self.assertEqual(self.of(f"ce_{self.seg(TABLE)}")[0]["units"][0]["payload"]["table_check"], "第 1 行没有对得上的数字或记号，程序认不出它们有没有串行。")
        self.assertEqual((self.state(states, TABLE), self.text(TABLE)), ("译成", "船名\t失事\n燕子号\t1831 年\n海燕号\t1840"))


class TestOldAnswersStillRead(TogetherCase):
    def test_doubts_without_the_new_list_and_a_book_quoted_before_merging(self) -> None:
        """照旧报价办的书没有归并这一步，校对就不收译名异议；收下的疑问逐条对得上回件。"""
        self.opened()
        real = cm.late_choices
        with mock.patch.object(cm, "late_choices", lambda store: None if real(store) else real(store)):
            states = self.translate()
            self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertFalse([r for r in self.of("ce_") if "name_doubts_wanted" in r["step_context"]])


if __name__ == "__main__":
    unittest.main()
