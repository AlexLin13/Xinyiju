"""2026-12-24 真模型第一次读四页小书留下的回件（tests/fixtures/sample_books/real）：守住当时查出的几处。

第 1 页两枚半章模型都当成印在书上的记号去找，没有落；第 2 页一枚落到了旁注上；复看指着没接上的骑缝说要接，当时一处也没落上；
对校凭印象引了一句底本里没有的话。
"""

from __future__ import annotations

import json

from tests import d_seeded_book as b
from tests.helpers import REPO_ROOT
from tests.h_sample_books import FOUR_PAGES, sample
from tests import d_book_scripts as scripts
from xinyiju import d_draft as d
from xinyiju import d_phase
from xinyiju.d_deliver import open_questions
from xinyiju.d_doubts import open_seams, resolve_ref
from xinyiju.d_flow import ReadDriver
from xinyiju.d_page import PageDriver
from xinyiju.registry import PROCESS_REGISTRY, STAMP_FIELDS, WorkUnit
from xinyiju.resume import BookRunner

REAL = REPO_ROOT / "tests" / "fixtures" / "sample_books" / "real"


def raw(name: str) -> str:
    return (REAL / f"{name}.json").read_text(encoding="utf-8")


class RealCase(b.SeededCase):
    def lay(self, copied_now: tuple[str, ...] = tuple(b.PAGES)) -> None:
        """第 1、2 页和两道接续照真回件；第 3、4 页照标准答案，第 5 页补一张空白。只先抄几页的，其余留着以后存。"""
        answer = {p["页"]: p["块"] for p in sample(FOUR_PAGES)["页"]}
        copied = {"p1": json.loads(raw("transcribe_p1_stamps_not_placed")), "p2": json.loads(raw("transcribe_p2_stamp_on_side_note"))}
        pages = {p: c["blocks"] for p, c in copied.items()} | {"p3": answer["p3"], "p4": answer["p4"], "p5": []}
        for block in pages["p3"]:
            block["head_stamp"] = block["head_stamp"] and "S003_后"
        seams = []
        for name, prev in (("seam_observe_p1_p2", "p1"), ("seam_observe_p2_p3", "p2")):
            for seen in json.loads(raw(name))["seams"]:
                seams.append({**b.seam(f"S{len(seams) + 1:03d}", prev), **seen})
        self.later = {p: blocks for p, blocks in pages.items() if p not in copied_now}
        self.book(pages, seams, failed=list(self.later), seam_doubts={"p1": copied["p1"]["seam_doubts"]})

    def told(self, order_id: str) -> tuple[list[dict], dict]:
        order = self.disp.get_work_order(order_id)
        return [u["payload"] for u in order["target_units"]], order["step_materials"]["step1"]


class TestSeamsTheModelDidNotStamp(RealCase):
    def answer_as_then(self, units: list[dict]) -> str:
        """当时的四条疑问和现在同样四条，只有号不同，按次序换。"""
        said = json.loads(raw("reading_review_p1_points_at_open_seams"))
        ids = dict(zip(("Q2", "Q3", "Q4", "Q5"), [u["unit_id"] for u in units]))
        for decision in said["decisions"]:
            decision["doubt_ids"] = [ids[x] for x in decision["doubt_ids"]]
        return json.dumps(said, ensure_ascii=False)

    def test_the_same_real_answer_now_lands(self) -> None:
        self.lay()
        self.run_book({"rv1a_p1": self.answer_as_then})
        self.assertEqual(self.records("没落上"), [])
        snap = self.snap()
        whole = next(s for s in snap["segments"] if s["text"].startswith("This did for the town"))
        note = next(s for s in snap["segments"] if s["role"] == "原注" and "gale" in s["text"])
        self.assertIn("from a chronometer on board one of its own cutters", whole["text"])
        self.assertIn("which had not been asked, attached to it", note["text"])
        self.assertEqual((whole["pages"], note["pages"], note["note_no"]), (["p1", "p2"], ["p1", "p2"], "1"))
        self.assertEqual({k: s["applied"] for k, s in snap["seams"].items()}, {"S001": True, "S002": True, "S003": True})

    def test_the_review_is_told_which_two_segments_and_how_to_say_it(self) -> None:
        self.lay()
        self.run_book()
        payloads, material = self.told("rv1a_p1")
        by_text = {s["text"][:12]: s["segment_id"] for s in material["draft_segments"]}
        for payload in payloads:  # 程序起的和照录起的，说的都是这两道缝
            left, right = ("This did for", "nometer on b") if payload["seam_id"] == "S001" else ("1 The gale o", "asked, attac")
            self.assertIn(f"前一段是 {by_text[left]}，后一段是 {by_text[right]}", payload["note"])
            self.assertIn("merge_next_unit_id", payload["note"])
            self.assertNotRegex(payload["issue"], "半章|落印")
        first = next(s for s in material["seams"] if s["seam_id"] == "S001")
        self.assertEqual((first["prev_unit_id"], first["next_unit_id"]), (by_text["This did for"], by_text["nometer on b"]))
        joined = next(s for s in material["seams"] if s["seam_id"] == "S003")
        self.assertEqual((joined["applied"], joined["unit_id"]), (True, by_text["He asked to "]))

    def test_nothing_is_guessed_when_an_end_is_not_the_only_one(self) -> None:
        """两段都以同样几个字收尾：不给段号，指着骑缝说要接也不落；说不接的，本来就没接，算维持。"""
        self.lay()
        with d.writing(self.store) as w:
            for sid, words in (("S001", "of it."), ("S002", "nowhere on the page")):
                w.save("seam", sid, {**d.adopted(self.store, "seam")[sid], "prev_tail": words}, "test")
        twice = self.store.get_adopted_artifact("p1", artifact_kind="transcribe").content
        twice["blocks"][2]["text"] += " So much was wanted of it."
        self.store.save_and_adopt_artifact(artifact_id="p1", artifact_kind="transcribe", content=twice)
        self.run_book({"rv1a_p1": b.each(
            {"action": "改接续", "target_seam_id": "S001", "new_join_mode": "加一个空格接"},
            {"action": "改接续", "target_seam_id": "S002", "new_join_mode": "不接"})})
        payloads, material = self.told("rv1a_p1")
        self.assertIn("程序认不准", payloads[0]["note"])
        self.assertNotIn("prev_unit_id", material["seams"][0])
        self.assertIn("认不准", self.records("没落上")[0]["reason"])
        self.assertIn("本来就没有接着", next(r for r in self.records("维持") if r["action"] == "改接续")["reason"])

    def test_three_pages_in_one_chain_join_in_one_round(self) -> None:
        """一整页都在一段中间，两道缝都没落：两页的复看各说各的一道，接成一段，不算撞车。"""
        self.book({"p1": [b.blk("b1", "The tide went")], "p2": [b.blk("b1", "out and out")], "p3": [b.blk("b1", "for a month.")],
                   "p4": [b.blk("b1", "Four.")], "p5": [b.blk("b1", "Five.")]},
                  [{**b.seam("S001", "p1"), "prev_tail": "tide went", "next_head": "out and"},
                   {**b.seam("S002", "p2"), "prev_tail": "and out", "next_head": "for a month."}])
        self.run_book({f"rv1a_p{i}": b.one("改接续", new_join_mode="加一个空格接", target_seam_id=f"S00{i}") for i in (1, 2)})
        snap = self.snap()
        self.assertEqual([s["text"] for s in snap["segments"]], ["The tide went out and out for a month.", "Four.", "Five."])
        self.assertEqual((snap["segments"][0]["pages"], self.records("没落上")), (["p1", "p2", "p3"], []))
        self.assertTrue(all(s["applied"] for s in snap["seams"].values()))


class TestSeamsLeftOpenByTheTrial(RealCase):
    """试读时复看说要接、却没能落上的缝：页面后来没变，也要在正式读页、重读里再看一次，只一次。"""

    WRONG_WAY = {"action": "改接续", "new_join_mode": "去掉连字符直接接", "target_unit_id": "U0006", "merge_next_unit_id": "U0004"}

    def run_phase(self, answers: dict) -> list[str]:
        """这一趟办到头；没写的对校没疑问、复看维持、通书整本一部分。交回派过哪几张复看、对校单。"""
        driver, runner, sent = ReadDriver(self.store, self.disp), BookRunner(self.disp), []
        for _ in range(30):
            actions = driver.plan_draft()
            if not actions:
                return sent
            driver.dispatch(actions)
            for (order_id, name, step, units) in self.store.conn.execute(
                    "SELECT order_id, process_name, step_materials_json, target_units_json FROM work_orders WHERE status='pending'").fetchall():
                sent.append(order_id)
                if name == "overview":
                    ids = [s["segment_id"] for s in json.loads(step)["step1"]["draft_segments"]]
                    self.fake.enqueue(scripts.step(order_id, json.dumps({"links": [], "notes": [], "doubts": [], "chapters": [], "parts": [
                        {"first": ids[0], "last": ids[-1], "use": "阅读内容", "name": "正文"}]}, ensure_ascii=False)))
                elif name == "proofread":
                    self.fake.enqueue(*scripts.proofread(order_id))
                else:
                    self.fake.enqueue(scripts.step(order_id, answers.get(order_id, b.keep_all)(json.loads(units))))
            runner.run_until_idle()
        self.fail("调度没有收敛")

    def open(self, kind: str, pages: list[str]) -> None:
        with d.writing(self.store) as w:
            d_phase.open_phase(w, kind, pages)

    def after_the_trial(self) -> None:
        """第 1、2 页试读过，S001 的结论填反了没落上，S002 的疑问维持不接。"""
        self.lay(("p1", "p2"))
        self.open(d_phase.TRIAL, ["p1", "p2"])
        self.run_phase({"rv1a_p1": b.each(self.WRONG_WAY)})
        self.assertEqual([r["status"] for r in self.records() if r["action"] == "改接续"], ["没落上"])
        for page, blocks in self.later.items():
            self.store.save_and_adopt_artifact(artifact_id=page, artifact_kind="transcribe", content={
                "blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []})

    def test_the_formal_reading_looks_once_more_and_joins(self) -> None:
        self.after_the_trial()
        self.assertEqual([s["seam_id"] for s in open_seams(self.store)], ["S001"])  # 定过不接的不再问
        self.open(d_phase.FORMAL, b.PAGES)
        sent = self.run_phase({"rv11a_p1": b.one("改接续", new_join_mode="去掉连字符直接接", target_seam_id="S001")})
        self.assertIn("rv11a_p1", sent)
        self.assertIn("chronometer", " ".join(self.texts()))
        self.assertIn("pf2_p1", sent)  # 接上以后页面变了，照旧补对校
        self.assertEqual((open_seams(self.store), open_questions(self.snap())), ([], []))

    def test_only_once_in_each_round_and_then_told_to_the_reader(self) -> None:
        self.after_the_trial()
        self.open(d_phase.FORMAL, b.PAGES)
        sent = self.run_phase({"rv11a_p1": b.one(**self.WRONG_WAY)})
        self.assertEqual([o for o in sent if o.startswith("rv")], ["rv11a_p1"])
        self.assertEqual([(q["pages"], q["what"], q["why"]) for q in open_questions(self.snap())], [(
            ["p1", "p2"], "第 1 页末“from a chro-”和第 2 页首“nometer on board”看来是接着的，没有接上", "看过原图，说该接，却没能接上")])
        # 重读只管重读的那几页：不沾这道缝的不看，沾着的再得一次
        self.open(d_phase.REREAD, ["p4"])
        self.assertEqual([o for o in self.run_phase({}) if o.startswith("rv")], [])
        self.open(d_phase.REREAD, ["p2"])
        self.assertEqual([o for o in self.run_phase({}) if o.startswith("rv")], ["rv31a_p1"])
        self.assertEqual(open_questions(self.snap()), [])  # 这次看了说不该接，就是定了


class TestSideNoteTakenForAPageHeading(RealCase):
    """第二次真读：旁注被标成略过，对校提出来了，复看却说“存进 skipped_blocks 没有丢”，维持。旁注就此丢了。"""

    def lay_second(self) -> None:
        pages = {p["页"]: p["块"] for p in sample(FOUR_PAGES)["页"]}
        page = json.loads(raw("transcribe_p2_side_note_skipped"))["blocks"]
        for block in page:
            block["head_stamp"], block["tail_stamp"] = "", ""
        self.assertEqual([(x["role"], x["belongs_to"]) for x in page if "errand" in x["text"]], [("略过", ["b3"])])
        self.book({"p1": [b.blk("b1", "One.")], "p2": page, "p3": [b.blk("b1", "Three.")], "p4": pages["p4"], "p5": []})

    def test_it_is_asked_about_before_anyone_notices_and_can_be_put_back(self) -> None:
        self.lay_second()
        note, asked = "The Inspector's errand.", []

        def put_back(units):
            asked.extend(units)
            return b.one("插入", **b.insert("U0002", note, belongs=["U0003"]))(units)

        self.run_book({"rv1a_p2": put_back})
        self.assertFalse([u for u in asked if "THE CLOCK" in u["payload"]["issue"]])
        (unit,) = [u for u in asked if note in u["payload"]["issue"]]  # 照录自己说它管着一段，程序不等对校就问；真正的页眉页码不问
        self.assertEqual(unit["payload"]["segment_id"], "U0003")
        segments = self.snap()["segments"]
        at = next(i for i, s in enumerate(segments) if s["text"] == note)
        self.assertEqual((segments[at]["role"], segments[at]["belongs_to"], segments[at]["pages"]), ("正文", ["U0003"], ["p2"]))
        self.assertTrue(segments[at + 1]["text"].startswith("Its Inspector"))
        shown = self.disp.get_work_order("pf_p2")["step_materials"]["step2"]["skipped_blocks"]
        self.assertEqual([s["text"] for s in shown], ["THE CLOCK AT MARROW POINT", "2"])  # 放回来的不再当成略过的列着

    def test_the_words_that_misled_the_review_are_gone(self) -> None:
        """当时的复看引了说明里“另外存着，没有丢”那句作理由。"""
        self.assertIn("未丢", raw("reading_review_p2_leaves_the_side_note_out"))
        self.assertIn("旁注属正文内容", raw("proofread_p2_finds_the_side_note"))
        words = {name: PROCESS_REGISTRY.build_format_instructions(name, step_no=step)
                 for name, step in (("transcribe", 1), ("transcribe", 2), ("proofread", 2), ("reading_review", 1), ("overview", 1))}
        for name, said in words.items():
            self.assertNotIn("没有丢", said, name)
            self.assertIn("读者也看不到", said, name)
            self.assertIn("旁注", said, name)
        self.assertIn("绝不能标略过", words["transcribe"])
        self.assertIn("不要因为 skipped_blocks 里存着就选“维持”", words["reading_review"])


class TestToldInPlainWords(RealCase):
    def test_no_inside_numbers_reach_the_reader(self) -> None:
        """老书里存着的话带程序自己的号（骑缝 S001、段 U0010、p2），给读者看的时候都换掉。"""
        self.lay()
        with d.writing(self.store) as w:
            for n, seam_id in ((901, "S001"), (902, "S002")):
                w.save("program_doubt", f"Q{n}", {
                    "doubt_id": f"Q{n}", "cycle": 1, "source_kind": "seam_unjoined", "target_kind": "boundary", "boundary_id": "p1_p2",
                    "page_id": "p1", "pages": ["p1", "p2"], "position": "这段之内", "quote": "", "evidence": "",
                    "issue": f"骑缝 {seam_id} 接不上：半章没落"}, "test")
        doubt = {**b.doubt("U0010", "minuts apart, like", issue="U0010 末尾漏字母 e，见 p2 末行"), "evidence": "第 p2 页"}
        self.run_book({"rv1a_p1": b.one(**TestSeamsLeftOpenByTheTrial.WRONG_WAY), "pf_p2": b.found(doubt),
                       "rv2a_p2": b.one("改字", target_unit_id="U0010", quote="minuts", replacement="minutes")})
        told = open_questions(self.snap())
        self.assertEqual([q["what"] for q in told], [
            "第 1 页末“from a chro-”和第 2 页首“nometer on board”看来是接着的，没有接上",
            "第 1 页的原注末尾“which had not been”和第 2 页的原注开头“asked, attached to it”看来是接着的，没有接上",
            "“He asked to see her…”那一段末尾漏字母 e，见第 2 页末行"])
        self.assertIn("底本里并没有", told[2]["why"])
        for q in told:
            self.assertNotRegex(q["what"] + q["why"], r"[SUQ]\d{3,}|\bp\d|半章|骑缝|落印|draft_|__")


class TestWhatTheCopyistIsTold(RealCase):
    def test_every_stamp_says_which_printed_words_it_means(self) -> None:
        self.lay()
        stamps = PageDriver(self.store, self.disp).page_stamps("p2")
        self.assertEqual([(s["stamp_id"], s["position"], s["role"], s["words"]) for s in stamps], [
            ("S001_后", "head", "正文", "nometer on board"), ("S002_后", "head", "原注", "asked, attached to it"),
            ("S003_前", "tail", "正文", "minutes apart, like")])
        spec = PROCESS_REGISTRY.get("transcribe")
        self.assertEqual({tuple(s) for s in stamps}, {STAMP_FIELDS})
        page = {"full_page": "page_img_p2"}
        spec.validate_order_materials([WorkUnit("p2")], {"step1": {**page, "expected_stamps": stamps}})
        for bad in ({"words": ""}, {"role": "半章"}, {"hint": "x"}):
            with self.assertRaises(ValueError):
                spec.validate_order_materials([WorkUnit("p2")], {"step1": {**page, "expected_stamps": [{**stamps[0], **bad}]}})
        words = PROCESS_REGISTRY.build_format_instructions("transcribe")
        self.assertIn("原图上没有印", words)
        self.assertNotIn("半章", words)


class TestAQuoteThatIsNotThere(RealCase):
    def test_the_review_is_told_the_draft_does_not_say_that(self) -> None:
        """对校说底本把 minutes 抄成了 minuts，底本其实没抄错：疑问照送，写明这句话底本里没有。"""
        self.lay()
        doubt = json.loads(raw("proofread_p1_misquotes_the_draft"))["doubts"][1]
        sid = "U0010"  # He asked to see her book……
        fix = json.loads(raw("reading_review_p2_fixes_what_is_not_wrong"))["decisions"][0]
        self.run_book({"pf_p1": b.found({**doubt, "segment_id": sid}), "rv2a_p2": b.one(**{
            k: v for k, v in fix.items() if k != "doubt_ids"} | {"target_unit_id": sid})})
        self.assertTrue(self.segment(sid)["text"].startswith("He asked to see her book"))
        (payload,), material = self.told("rv2a_p2")
        self.assertIn(f"底本的 {sid} 里没有", payload["note"])
        self.assertIn("minutes apart, like", next(s["text"] for s in material["draft_segments"] if s["segment_id"] == sid))
        self.assertIn("minutes apart, like", self.segment(sid)["text"])  # 真回件照旧要改，照旧落不上，底本不坏
        ref = d.adopted(self.store, "doubt_group")["DG2_p2"]["source_refs"][0]
        self.assertEqual(resolve_ref(self.store, ref)["issue"], doubt["issue"])  # 原话一字不改

    def test_both_pages_skipped_blocks_are_shown(self) -> None:
        """对校说第 2 页的页眉漏了：那时只给了本页略过的内容。现在两页的都给，程序自己的来源号不给。"""
        self.lay()
        self.run_book()
        shown = self.disp.get_work_order("pf_p1")["step_materials"]["step2"]["skipped_blocks"]
        self.assertEqual({(s["page_id"], s["text"]) for s in shown},
                         {("p1", "THE CLOCK AT MARROW POINT"), ("p1", "1"), ("p2", "THE CLOCK AT MARROW POINT"), ("p2", "2")})
        self.assertEqual({tuple(s) for s in shown}, {("page_id", "pos", "text")})


if __name__ == "__main__":
    b.unittest.main()
