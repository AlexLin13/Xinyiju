"""统筹、写注、导读、复审怎样派、怎样收、怎样落。

看的是书外实收的请求和库里落下来的成果，不看程序自己的说法。候选用回件册里手写的那几条。
"""

from __future__ import annotations

import json
import unittest

from tests.helpers import REPO_ROOT
from tests.n_books import NoteBook
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import e_state, edition, n_flow, n_state
from xinyiju.config import FoundationConfig
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

LAMP, LOG, BELL, PETREL = "谁也不信那盏灯能一直点着", "凡有船经过都记下来。", "有人听见了钟声", "海燕号"


def outcome(raw, unit_ids, process="note_write", step=1, context=None):
    return PROCESS_REGISTRY.validate_response(
        process, raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False), [WorkUnit(u) for u in unit_ids],
        step_no=step, step_context=context or {})


class TestWholeRun(NoteBook):
    def test_harbour_book_lands_what_the_audit_kept(self) -> None:
        self.open_noted()
        self.assertTrue(self.annotate())
        got = n_state.annotations(self.store)
        # 两处是同一个困难，只出一条，注在第一次卡住的地方；原注讲过的不注；一条明说不写；一条复审删了
        self.assertEqual([(n.note_id, n.quote, n.by) for n in got.notes],
                         [("A0001", LAMP, "AI"), ("A0002", LOG, "AI"), ("A0005", PETREL, "AI")])
        self.assertEqual(got.notes[0].segment_id, self.sid("Captain Rowe"))
        self.assertEqual(len(got.guide.paragraphs), 2)  # 复审一次删掉第 2 段，余下的照原样、原次序
        self.assertNotIn("一个也没有找到", "".join(got.guide.paragraphs))
        self.assertEqual((got.why_no_guide, got.has_any), ("", True))
        # 看全书的只查了一次译文；没有第二道题漏交，所以各单各发一次
        self.assertEqual([r["order_id"] for r in self.requests()],
                         ["np_book", "np_book", "nw_A0001", "nw_A0003", "gd_book", "gd_book", "na_1"])
        looked = self.requests("note_plan")[1]["step_context"]
        self.assertTrue(all("灯" in x["text"] for x in looked["looked_up"]))
        # 办完再调一次，什么都不动
        before = self.tables()
        self.assertTrue(self.annotate())
        self.assertEqual(self.tables(), before)
        self.assertEqual(edition.current(self.store).notes, got.notes)
        # 统筹看的是现在采用的译文，不是通读时的旧稿；程序自己记的版本号不外发
        sent = self.requests("note_plan")[0]["step_context"]
        shown = {s["segment_id"]: s["translation"] for s in sent["segments"]}
        self.assertIn("能一直点着", shown[self.sid("Captain Rowe")])  # 校对以前是“守得住”
        self.assertIn(self.sid("He kept it"), shown)
        self.assertEqual({n["note_no"] for n in sent["original_notes"]}, {"1", "2"})
        self.assertEqual([c["title"] for c in sent["chapters"]], ["海港书", "第一章　守灯人", "第二章　沉船", "T. 韦尔印行书目"])
        self.assertNotIn("translation_version_ids", json.dumps(self.requests(), ensure_ascii=False))



class TestSwitches(NoteBook):
    def sent_kinds(self) -> list[str]:
        return list(dict.fromkeys(r["process_name"] for r in self.requests()))

    def test_no_candidates_and_a_failed_plan_are_two_things(self) -> None:
        self.open_noted(guide=False)
        self.candidates = []
        self.assertTrue(self.annotate())
        self.assertEqual(self.requests(), [])
        none = n_state.annotations(self.store).said["AI 注"]
        self.setUp()
        self.open_noted()
        self.answer("note_plan", lambda request, made: "我想不出来。")
        self.assertTrue(self.annotate())
        self.assertEqual(self.sent_kinds(), ["note_plan", "guide", "note_audit"])  # 没统筹成，导读照写
        failed = n_state.annotations(self.store)
        self.assertEqual(failed.notes, ())
        self.assertIn("没有提出要注的地方", none)
        self.assertIn("没有办成", failed.said["AI 注"])



class TestSecrets(NoteBook):
    def test_a_secret_told_only_in_the_last_chapter_never_reaches_an_earlier_writer(self) -> None:
        """统筹点了末章一段给第二题；第一题同在第一章，也不许看到。没点的，谁都看不到。"""
        self.open_noted(guide=False)
        secret, other = "撞上了沙洲", "有人听见了钟声"
        last = self.sid("On the night of the fourth")

        def plan(request, made):
            reply = made()
            for topic in reply["topics"]:
                if topic["quote"] == LOG:
                    topic["needs"] = [last]
            return reply

        self.answer("note_plan", plan)
        self.assertTrue(self.annotate())
        sheets = {r["order_id"]: json.dumps(r["step_context"], ensure_ascii=False) + json.dumps(r["units"], ensure_ascii=False)
                  for r in self.requests("note_write")}
        self.assertEqual(list(sheets), ["nw_A0001", "nw_A0002", "nw_A0003"])
        self.assertNotIn(secret, sheets["nw_A0001"])
        self.assertNotIn("燕子号", sheets["nw_A0001"])  # 后文才出场的名字，译名表里也不露
        self.assertIn(secret, sheets["nw_A0002"])
        self.assertNotIn(other, sheets["nw_A0001"] + sheets["nw_A0002"])

    def test_homonym_scope_and_later_character_never_leak_into_earlier_note_write(self) -> None:
        """同名异人的备注（含后文秘密）绝不进入前章写注材料，即使前章原文出现同一原名。"""
        self.open_noted(guide=False)
        secret_scope = "末章揭晓为凶手"
        real_naming = cm.naming_materials
        homonyms = [
            {"source": "Rowe", "translation": "罗船长", "scope": "第一章守灯人", "by": "定名"},
            {"source": "Rowe", "translation": "罗密探", "scope": secret_scope, "by": "定名"},
            {"source": "Aldenbrook", "translation": "奥尔登布鲁克", "scope": "末章沉没之地", "by": "定名"},
        ]
        self.patch(cm, "naming_materials", lambda store: {**real_naming(store), "glossary": homonyms})
        self.assertTrue(self.annotate())
        for sent in self.requests("note_write"):
            payload_text = json.dumps(sent["step_context"], ensure_ascii=False)
            self.assertNotIn(secret_scope, payload_text)
            self.assertNotIn("末章沉没之地", payload_text)
            self.assertNotIn("罗密探", payload_text)
            for g in sent["step_context"].get("glossary", []):
                self.assertNotIn("scope", g)

    def test_end_notes_belong_to_the_chapter_that_cites_them(self) -> None:
        """注在原注上的题，跟引用它的那一章走，不因为原注印在书末就给末章的正文。"""
        self.open_noted(guide=False)
        note = self.sid("The light was first lit")
        self.candidates = [{"candidate_id": "K0001", "segment_id": note, "quote": "奉镇上之命", "stuck": "谁下的命令",
                            "misread": "", "covered": "", "part": ""}]
        chapters = e_state.chapters(self.store, self.snapshot)
        for c in chapters:
            c["segment_ids"] = [x for x in c["segment_ids"] if x != note]
        chapters[-1]["segment_ids"].append(note)
        self.patch(e_state, "chapters", lambda store, snapshot: chapters)
        self.answer("note_plan", lambda request, made: {"find_words": [], "read_segments": [], "skipped": [], "topics": [{
            "candidate_ids": ["K0001"], "segment_id": note, "quote": "奉镇上之命", "question": "谁下的命令？", "misread": "", "avoid": "", "needs": []}]})
        self.answer("note_write", lambda request, made: {"notes": [{"topic_id": "A0001", "text": "镇公所。", "why_not": ""}]})
        self.assertTrue(self.annotate())
        shown = [x["segment_id"] for x in self.requests("note_write")[0]["step_context"]["chapter_text"]]
        self.assertEqual(shown, [self.sid("CHAPTER I."), self.sid("Captain Rowe"), note, self.sid("He kept it"), self.sid("That winter")])


class TestRealGuide(NoteBook):
    """真模型写的导读把第 4 页才揭开的兄妹关系说破了：来源是译名表的备注，写的和审的又都没看过正文。"""

    SECRET = "兄弟"

    def setUp(self) -> None:
        super().setUp()
        real = REPO_ROOT / "tests" / "fixtures" / "sample_books" / "real"
        naming, guide, self.audit = (json.loads((real / f"{name}.json").read_text(encoding="utf-8")) for name in (
            "naming_scope_knows_the_ending", "guide_tells_a_kinship_kept_for_the_end", "note_audit_lets_it_through"))
        self.assertIn(self.SECRET, "".join(guide["paragraphs"]))
        self.assertIn("未说破后文", self.audit["decisions"][0]["why"])
        self.names = [{**n, "by": "定名"} for n in naming["names"]]
        self.assertTrue(any(self.SECRET in n["scope"] for n in self.names))
        twins = [{"source": "Vane", "translation": t, "scope": where, "by": "定名"} for t, where in (("韦恩", "姓"), ("风向标", "塔顶上的"))]
        self.open_noted()
        real_naming = cm.naming_materials
        self.patch(cm, "naming_materials", lambda store: {**real_naming(store), "glossary": [*self.names, *twins]})

    def test_the_remarks_stay_with_the_planner_and_the_book_goes_to_the_guide(self) -> None:
        self.disp.config = FoundationConfig(uncertain_wait_seconds=10.0, audit_notes_per_order=2)
        self.assertTrue(self.annotate())
        self.assertIn(self.SECRET, json.dumps(self.requests("note_plan")[0]["step_context"], ensure_ascii=False))
        for process in ("note_write", "guide", "note_audit"):
            for sent in self.requests(process):
                self.assertNotIn(self.SECRET, json.dumps(sent["step_context"], ensure_ascii=False), process)
        table = {(g["source"], g["translation"]): g.get("scope") for g in self.requests("guide")[0]["step_context"]["glossary"]}
        self.assertIsNone(table["Tobias Vane", "托拜厄斯·韦恩"])
        self.assertEqual(table["Vane", "风向标"], "塔顶上的")  # 同名两条，没有备注分不开
        # 全书译文直接给写的人和审的人，照读者看到的次序；不译的部分不在里面
        words = [x["text"] for x in self.requests("guide")[0]["step_context"]["book_text"]]
        self.assertEqual((words[0], words[-1]), ("海港书", "头一个赶到海滩的，是他当引水员的堂弟。"))
        self.assertIn("三月四日夜里，燕子号撞上了沙洲。", words)
        self.assertNotIn("T. 韦尔印行书目", words)
        first, second = self.requests("note_audit")
        for sent in (first, second):  # 每一批都给：审注的人也要知道什么是后文
            self.assertEqual([x["text"] for x in sent["step_context"]["book_text"]], words)
        # 书太长就不给，说明里讲明先查；写的和审的都一样
        size = sum(map(len, words))
        self.assertEqual((n_flow._Text(self.store).whole(size - 1), len(n_flow._Text(self.store).whole(size)["book_text"])), ({}, len(words)))
        for sent in (self.requests("guide")[0], first):
            self.assertRegex(sent["format_instructions"], "没有给.*先查译文")



class TestOnlyWhatIsMissing(NoteBook):
    def test_a_topic_left_out_is_asked_again_alone(self) -> None:
        self.open_noted(guide=False)
        self.answer("note_write", lambda request, made: {"notes": made()["notes"][:max(1, len(request.units) - 1)]})
        self.assertTrue(self.annotate())
        sent = [[u["unit_id"] for u in r["units"]] for r in self.requests("note_write")]
        self.assertEqual(sent, [["A0001", "A0002"], ["A0002"], ["A0003", "A0004", "A0005"], ["A0005"]])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})

    def test_never_answered_is_not_the_same_as_declined(self) -> None:
        self.open_noted(guide=False)
        self.answer("note_write", lambda request, made: {"notes": [n for n in made()["notes"] if n["topic_id"] != "A0002"]})
        self.assertTrue(self.annotate())
        got = n_state.annotations(self.store)
        self.assertNotIn(LOG, [n.quote for n in got.notes])
        self.assertIn("另有 1 处打算注的没有写成", got.said["AI 注"])  # 明说不写的那一条不算在里面

    def test_one_verdict_left_out(self) -> None:
        self.open_noted()
        left = []

        def audit(request, made):
            reply = made()
            if not left:
                left.append(reply["decisions"].pop())
            return reply

        self.answer("note_audit", audit)
        self.assertTrue(self.annotate())
        self.assertEqual([[u["unit_id"] for u in r["units"]] for r in self.requests("note_audit")],
                         [["guide", "A0001", "A0002", "A0004", "A0005"], ["A0005"]])
        self.assertIn(PETREL, self.in_use())

    def test_a_note_without_a_verdict_stays_out_and_is_not_a_gap(self) -> None:
        self.open_noted()
        self.answer("note_audit", lambda request, made: {**made(), "decisions": [
            x for x in made()["decisions"] if x["id"] not in ("A0005", "guide")]})
        self.assertTrue(self.annotate())
        now = edition.current(self.store)
        self.assertEqual([n.quote for n in now.notes], [LAMP, LOG])
        self.assertIsNone(now.guide)
        self.assertIn("没有取得复审的结论", now.annotations.why_no_guide)
        self.assertEqual(now.missing["没校完"], [])


class TestAudit(NoteBook):
    def small(self) -> None:
        self.disp.config = FoundationConfig(uncertain_wait_seconds=10.0, audit_notes_per_order=2)

    def test_a_later_batch_cannot_decide_the_guide(self) -> None:
        self.open_noted()
        self.small()

        def audit(request, made):
            reply = made()
            if request.order_id == "na_2":
                reply["decisions"].append({"id": "guide", "verdict": "删", "why": "越权"})
                reply["decisions"].append({"id": "A0001", "verdict": "删", "why": "越权"})
            return reply

        self.answer("note_audit", audit)
        self.assertTrue(self.annotate())
        first, second = self.requests("note_audit")  # 越权的不收，本批的照收，不为它再花一次钱
        self.assertEqual([u["unit_id"] for u in first["units"]], ["guide", "A0001", "A0002"])
        self.assertEqual([u["unit_id"] for u in second["units"]], ["A0004", "A0005"])
        for r in (first, second):  # 每批都看得到全部的注和导读
            self.assertEqual([n["note_id"] for n in r["step_context"]["all_notes"]], ["A0001", "A0002", "A0004", "A0005"])
            self.assertEqual(len(r["step_context"]["guide_text"]), 3)
        self.assertNotIn("toc", second["step_context"])
        self.assertEqual(len(n_state.annotations(self.store).guide.paragraphs), 2)
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})

    def test_repeats_and_contradictions_are_left_to_the_audit(self) -> None:
        """两条一字不差、一条正好相反，程序都不动手：复审说留的，一字不差也留着；说删的才删。"""
        self.open_noted()
        same = {"A0001": "灯要人整夜看着。", "A0002": "灯要人整夜看着。", "A0005": "灯不用人看着。"}
        self.answer("note_write", lambda request, made: {"notes": [
            {**n, "text": same.get(n["topic_id"], n["text"])} for n in made()["notes"]]})
        self.answer("note_audit", lambda request, made: {**made(), "decisions": [
            {"id": x["id"], "verdict": "删", "why": "和头一条说反了"} if x["id"] == "A0005" else x for x in made()["decisions"]]})
        self.assertTrue(self.annotate())
        self.assertEqual(self.in_use(), {LAMP: "灯要人整夜看着。", LOG: "灯要人整夜看着。"})



class TestStopAndResume(NoteBook):
    def test_stopping_sends_nothing_more_and_looks_nothing_up(self) -> None:
        self.open_noted()

        def stop_then_ask(request, made):
            self.fake.after = True
            return made()

        self.answer("note_plan", stop_then_ask)
        real = self.disp.execute_claimed_attempt

        def send(claimed):
            got = real(claimed)
            self.disp.stop_book()
            return got

        self.disp.execute_claimed_attempt = send
        self.assertFalse(self.annotate())
        self.assertFalse(self.annotate())
        self.assertEqual(len(self.requests()), 1)
        self.assertNotIn("step2", self.disp.get_work_order("np_book")["step_materials"])
        self.disp.execute_claimed_attempt = real
        self.disp.resume_book()
        self.assertTrue(self.annotate())
        self.assertEqual(len(self.requests()), 7)

    def test_an_order_not_sent_yet_follows_the_book_as_it_is_now(self) -> None:
        self.open_noted(guide=False)
        self.stop_at("np_book", sent=False)
        self.candidates[0]["stuck"] = "别的话"
        self.assertTrue(self.annotate())
        first = self.requests("note_plan")[0]
        self.assertEqual((first["order_id"], first["step_context"]["candidates"][0]["stuck"]), ("np_book_2", "别的话"))
        self.assertEqual(cm.committed_micros(self.store) % 10_000, 0)


class TestStaleAndTampered(NoteBook):
    def save_translation(self, sid: str, text: str) -> None:
        self.store.save_and_adopt_artifact(artifact_id=sid, artifact_kind="translation",
                                           content={"segment_id": sid, "translation": text, "new_names": []})

    def test_a_note_on_words_changed_since_does_not_land(self) -> None:
        self.open_noted()
        sid = self.sid("He kept it")
        text = self.store.get_adopted_artifact(sid, artifact_kind="translation").content["translation"]
        self.assertTrue(self.annotate(fault_hook=lambda name: self.save_translation(sid, text) if name == "n_land" else None))
        got = n_state.annotations(self.store)  # 改回同样的字也是新的一版
        self.assertEqual([n.quote for n in got.notes], [LAMP, PETREL])
        self.assertEqual(d.adopted(self.store, "ai_note")["A0002"]["state"], "不用")

    def test_what_landed_must_match_the_drafts_and_the_verdicts(self) -> None:
        self.open_noted(done=True)
        note = d.adopted(self.store, "ai_note")["A0001"]
        first = self.store.get_adopted_artifact("A0001", artifact_kind="ai_note").version_id
        for text in ("换过的字", note["text"]):  # 绕开改书的记录动它，字一样也不认
            with d.writing(self.store) as w:
                w.save("ai_note", "A0001", {**note, "text": text, "by": "读者"}, "test")
            with self.assertRaisesRegex(e_state.FactsBroken, "A0001"):
                n_state.annotations(self.store)
        self.store.rollback_adopted_version("A0001", first, artifact_kind="ai_note")
        self.change_note("A0001", text="读者的话")
        self.change_note("A0005", state="不用", why="读者删去")
        before = self.tables()
        self.assertTrue(self.annotate())  # 读者改过以后再继续，不重办，也不把它盖回去
        self.assertEqual(self.tables(), before)
        got = n_state.annotations(self.store)
        self.assertEqual([(n.text, n.by) for n in got.notes][0], ("读者的话", "读者"))
        self.assertEqual(len(got.notes), 2)
        self.assertIn("其中 1 条由读者改定", got.said["AI 注"])
        with d.writing(self.store) as w:
            w.save("ai_note", "A0004", {**note, "note_id": "A0004"}, "test")  # 复审删掉的又冒出来
        with self.assertRaisesRegex(e_state.FactsBroken, "没有取得复审的“留”"):
            n_state.annotations(self.store)


class TestReplies(unittest.TestCase):
    """收件：格式和说明同在登记处，坏的各说得出坏在哪里。"""

    PLAN = {"candidates": [{"candidate_id": "K1"}, {"candidate_id": "K2"}],
            "segments": [{"segment_id": "U1", "translation": "灯"}, {"segment_id": "U2", "translation": ""}]}

    def plan(self, topics, skipped, **asked):
        return outcome({"find_words": [], "read_segments": [], **asked, "topics": topics, "skipped": skipped}, ["book"], "note_plan",
                       context=self.PLAN)

    @staticmethod
    def topic(*ids, **changes):
        return {"candidate_ids": list(ids), "segment_id": "U1", "quote": "灯", "question": "什么灯？", "misread": "", "avoid": "",
                "needs": [], **changes}

    def test_every_candidate_has_exactly_one_place(self) -> None:
        skip = {"candidate_id": "K2", "why": "讲过了"}
        self.assertTrue(self.plan([self.topic("K1")], [skip]).is_complete_format)
        for topics, skipped, words in (
                ([self.topic("K1")], [], "没有去处"), ([self.topic("K1", "K2")], [skip], "两个去处"), ([self.topic("K1", "K3")], [skip], "K3"),
                ([self.topic("K1", segment_id="U9")], [skip], "U9"), ([self.topic("K1", segment_id="U2")], [skip], "U2"),
                ([self.topic("K1", needs=["U9"])], [skip], "U9"), ([self.topic("K1")], [{**skip, "why": " "}], "why"),
                ([self.topic(segment_id="U1")], [skip], "哪几个候选"), ([self.topic("K1", segment_id=["U1"])], [skip], "segment_id")):
            with self.subTest(words=words):
                got = self.plan(topics, skipped)
                self.assertFalse(got.is_complete_format or got.valid_items)
                self.assertIn(words, "；".join(got.format_errors))

    def test_asking_and_answering_do_not_mix(self) -> None:
        self.assertTrue(self.plan([], [], find_words=["灯"]).is_intermediate_step)
        mixed = self.plan([self.topic("K1", "K2")], [], find_words=["灯"])
        self.assertFalse(mixed.is_intermediate_step or mixed.is_complete_format)
        second = outcome({"find_words": ["灯"], "topics": [], "skipped": []}, ["book"], "note_plan", step=2, context=self.PLAN)
        self.assertFalse(second.is_complete_format or second.is_intermediate_step)

    def test_a_cut_reply_keeps_the_finished_notes(self) -> None:
        whole = json.dumps({"notes": [{"topic_id": "A1", "text": "甲", "why_not": ""}, {"topic_id": "A2", "text": "乙", "why_not": ""}]},
                           ensure_ascii=False)
        got = outcome(whole[:whole.index("乙")], ["A1", "A2"])
        self.assertEqual((list(got.valid_items), got.missing_unit_ids), (["A1"], ["A2"]))
        for bad, words in (({"text": "", "why_not": ""}, "正好填一样"), ({"text": "甲", "why_not": "不写"}, "正好填一样"),
                           ({"text": "见[[注:U1]]", "why_not": ""}, "程序记号"), ({"text": "空\x00", "why_not": ""}, "空字符")):
            got = outcome({"notes": [{"topic_id": "A1", **bad}]}, ["A1"])
            self.assertEqual(got.valid_items, {})
            self.assertIn(words, "；".join(got.format_errors))
        twice = outcome({"notes": [{"topic_id": "A1", "text": t, "why_not": ""} for t in "甲乙"]}, ["A1"])
        self.assertEqual((twice.valid_items, twice.conflicting_ids), ({}, ["A1"]))

    def test_verdicts_on_the_guide(self) -> None:
        context = {"guide_text": [{"no": 1, "text": "一"}, {"no": 2, "text": "二"}]}

        def verdict(**entry):
            return outcome({"find_words": [], "read_segments": [], "decisions": [{"id": "guide", "why": "", **entry}]}, ["guide"],
                           "note_audit", context=context)

        self.assertTrue(verdict(verdict="留").is_complete_format)
        self.assertTrue(verdict(verdict="删段", why="说破了", drop_paragraphs=[2], still_coherent=True).is_complete_format)
        for entry in ({"verdict": "删"}, {"verdict": "删段", "why": "x"}, {"verdict": "改写", "why": "x"},
                      {"verdict": "删段", "why": "x", "drop_paragraphs": [1, 2], "still_coherent": True},
                      {"verdict": "删段", "why": "x", "drop_paragraphs": [3], "still_coherent": True},
                      {"verdict": "删段", "why": "x", "drop_paragraphs": [2], "still_coherent": False},
                      {"verdict": "留", "drop_paragraphs": [2], "still_coherent": True}):
            with self.subTest(entry=entry):
                self.assertFalse(verdict(**entry).valid_items)

    def test_what_can_be_split_and_what_shows_it_is_done(self) -> None:
        table = {"note_plan": (False, False), "note_write": (True, True), "guide": (False, False), "note_audit": (True, True)}
        for name, said in table.items():
            spec = PROCESS_REGISTRY.get(name)
            self.assertEqual((spec.can_verify_completeness, spec.splittable), said, name)
            for step in spec.step_specs:
                self.assertIn("【待试验】", step.prompt_text)
                # 没见过这个程序的人照着说明就办得了：发出去的、要交回来的，每个字段都得讲到
                given = {k for x in spec.step_specs[:step.step_no] for k in (*x.allowed_context_fields, *x.allowed_unit_fields)}
                asked = {*step.top_level_fields, *step.required_entry_fields, *step.optional_entry_fields,
                         *(k for _, fields in step.nested_field_specs for k in fields)}
                self.assertEqual([k for k in sorted(given | asked) if k not in step.prompt_text], [], (name, step.step_no))
                if name != "guide":  # 导读的材料里没有带记号的字
                    for words in ("段号", "[[注:", "读者看不到"):
                        self.assertIn(words, step.prompt_text)


if __name__ == "__main__":
    unittest.main()
