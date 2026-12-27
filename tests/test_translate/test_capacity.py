"""装不装得下：四种发不出去分开说，不开书先估低高两档，通读长章照段拆，分窗的账一个也不丢。

大小的预期是手算的：统筹正文留 min(393216, max(8192, 2048＋200K))，思考关不掉的另加 16384、封在 128000。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests.helpers import make_temp_dir, rmtree_safe
from tests.n_long_book import preset
from xinyiju import api_connector, capacity, connections, n_windows, workbench
from xinyiju.e_batch import beside, plan_reading
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

BOOK = [WorkUnit("book")]


def plan(**changes) -> dict:
    return {"default": "c/o", "processes": {}, "second": "", "services": {"c/o": preset(**changes)}}


class TestFourWaysToBeRefused(unittest.TestCase):
    def test_each_is_told_apart(self) -> None:
        def got(count: int, words: str = "", **changes) -> dict:
            return api_connector.measure(preset(**changes), "note_plan", BOOK, {"candidates": [{}] * count, "segments": words})

        edge = got(629)
        self.assertEqual((edge["text_room"], edge["output"], edge["kind"]), (127_848, 128_000, ""))
        self.assertEqual((got(630)["output"], got(630)["kind"]), (128_048, "输出"))
        self.assertEqual(got(25, "长" * 1_000_000)["kind"], "总长")
        # 预留封在 393216 以后，只有写得下这么多的型号才轮得到“少说也要写多少”
        self.assertEqual(got(9000, max_output_tokens=393_216)["kind"], "最低写量")
        self.assertEqual(api_connector.measure(preset(sees_images=False), "seam_observe", BOOK, {}, images=2)["kind"], "图片")
        self.assertEqual(edge["input_bound"] + edge["output"] > edge["input"] + edge["output"], True)  # 占额照字节算，比估的大
        # 三个预置能装的一样，Haiku 不另留思考
        self.assertEqual([api_connector.measure(preset(m["name"]), "note_plan", BOOK, {"candidates": [{}] * 25})["output"]
                          for m in connections.OFFICIAL["anthropic"]["models"]], [24_576, 24_576, 8_192])

    def test_a_window_keeps_room_for_what_it_may_change(self) -> None:
        def room(count: int, touch: int) -> dict:
            return api_connector.measure(preset(), "note_window", BOOK, {"candidates": [{}] * count, "may_touch": touch})

        self.assertEqual([(room(*x)["text_room"], room(*x)["output"]) for x in ((256, 0), (256, 256), (100, 100))],
                         [(53_248, 69_632), (104_448, 120_832), (42_048, 58_432)])


class TestBeforeOpening(unittest.TestCase):
    def test_low_and_high_and_how_far_it_goes(self) -> None:
        small, big, huge = (capacity.by_pages(plan(), n) for n in (20, 600, 1500))
        self.assertEqual((small["ok_until"], small["blocked"], small["risky"]), ("成书", [], []))
        self.assertEqual((big["ok_until"], big["risky"]), ("成书", ["通书", "定名"]))  # 密一倍的那一档才装不下，不说死
        rows = {r["what"]: r for r in big["rows"]}
        self.assertIn("分", rows["注释统筹"]["where"])
        self.assertIn("份", rows["通读"]["where"])
        self.assertEqual(huge["ok_until"], "复看")  # 通书不能悄悄改成节选
        self.assertEqual([(x["what"], x["stops"]) for x in huge["blocked"]], [("通书", True), ("定名", True)])
        for word in ("只能办到“复看”", "已经抄好的页都留着", "提高上限没有用"):
            self.assertIn(word, huge["words"])

    def test_an_annex_that_does_not_fit_leaves_the_book_alone(self) -> None:
        told = capacity.by_pages(plan(max_output_tokens=16_384, context_tokens=60_000), 20, (600, 1200))
        self.assertEqual([x["what"] for x in told["blocked"] if x["stops"]], [])
        told = capacity.by_pages({**plan(), "processes": {"note_plan": "c/s"}, "services": {"c/o": preset(), "c/s": preset(max_output_tokens=2_000)}}, 20)
        self.assertEqual([(x["what"], x["only"], x["stops"]) for x in told["blocked"]], [("注释统筹", "AI 注", False)])
        self.assertEqual(told["ok_until"], "成书")
        self.assertIn("只缺AI 注，不影响正文", told["words"])

    def test_the_page_never_hands_over_a_path(self) -> None:
        root = make_temp_dir("fit_")
        self.addCleanup(rmtree_safe, root)
        desk = workbench.Desk(workbench.Shelf(root))
        sample = next(iter(workbench.samples()))
        told = capacity.fit(desk, None, {"pdf": sample, "pages": ""})
        self.assertEqual((told["blocked"], set(told["space"]) >= {"ok", "words"}), ([], True))
        for ask in ({"pdf": str(root / "x.pdf")}, {"pdf": "别人的号"}, {}):
            with self.assertRaisesRegex(workbench.Refused, "点选"):
                capacity.fit(desk, None, ask)

    def test_a_full_disk_is_said_before_writing(self) -> None:
        room = make_temp_dir("disk_")
        self.addCleanup(rmtree_safe, room)
        self.assertFalse(capacity.space(Path(room), 10 ** 18)["ok"])


class TestReadingParts(unittest.TestCase):
    def test_the_edges_of_one_piece(self) -> None:
        for chars, parts in ((59_999, 1), (60_000, 1), (60_001, 2)):
            one_chapter = {f"s{i}": 1_000 for i in range(59)} | {"end": chars - 59_000}
            self.assertEqual(len(plan_reading([list(one_chapter)], one_chapter, 60_000)), parts, chars)

    def test_a_long_chapter_is_cut_between_whole_paragraphs(self) -> None:
        """每段正好归一份；原注不和它所注的那一段分开；只剩一段还装不下的自成一份，不拖累左右。"""
        sizes = {"t": 1, "a": 40, "a注": 20, "b": 40, "c": 40, "大": 500, "d": 30, "e": 10}
        parts = plan_reading([["t"], ["a", "a注", "b", "c", "大", "d"], ["e"]], sizes, 100, glued=["a注"])
        self.assertEqual([x for p in parts for x in p], list(sizes))
        self.assertTrue(any({"a", "a注"} <= set(p) for p in parts))
        self.assertIn(["大"], parts)
        self.assertTrue(all(sum(sizes[x] for x in p) <= 100 for p in parts if p != ["大"]))
        # 字数没超、型号装不下，也照段减
        self.assertEqual(plan_reading([["x", "y", "z"]], dict.fromkeys("xyz", 1), 100, fits=lambda p: len(p) < 2), [["x"], ["y"], ["z"]])

    def test_neighbours_come_whole_with_their_notes(self) -> None:
        order = ["a", "a注", "b", "c", "d", "d注", "e"]
        self.assertEqual(beside(["b", "c"], order, ["a注", "d注"]), (["a", "a注"], ["d", "d注"]))
        self.assertEqual(beside(["a", "a注"], order, ["a注", "d注"]), ([], ["b"]))

    def test_neighbours_are_only_for_looking(self) -> None:
        shown = {"notes_wanted": True, "chapters": [{}], "reading_segments": [{"segment_id": "U1"}], "after_segments": [{"segment_id": "U2"}]}
        asked = {"find_words": [], "read_segments": [], "candidates": [], "doubts": [{"segment_id": "U2", "quote": "", "issue": "不通"}]}
        got = PROCESS_REGISTRY.validate_response("read_through", json.dumps(asked), [WorkUnit("T01")], step_context=shown)
        self.assertEqual((got.is_complete_format, got.findings, got.out_of_scope_ids), (False, [], ["U2"]))


class TestTheWindowLedger(unittest.TestCase):
    """分窗的账：合法的变动落得对，丢的、重的、悬空的、转圈的都说得出是哪一个。"""

    @staticmethod
    def topic(tid: str, *cids: str, **more) -> dict:
        return {"topic_id": tid, "candidate_ids": list(cids), "segment_id": "U1", "quote": "", "question": f"{tid}？", "misread": "", "avoid": "",
                "needs": [], "names": [], "covers": "", **more}

    @staticmethod
    def got(**changes) -> dict:
        return {**{k: [] for k in n_windows.FIELDS}, "whole_checked": False, **changes}

    def setUp(self) -> None:
        first = self.got(topics=[self.topic("J0001", "K1", "K2"), self.topic("J0002", "K3")], skipped=[{"candidate_id": "K4", "why": "讲过"}])
        self.index, bad = n_windows.fold(n_windows.Index(), first, ["K1", "K2", "K3", "K4"])
        self.assertEqual(bad, [])

    def fold(self, *mine: str, **changes) -> tuple[dict, list[str]]:
        index, bad = n_windows.fold(self.index, self.got(**changes), list(mine))
        return {**{tid: t["candidate_ids"] for tid, t in index.topics.items()}, "不注": sorted(index.skipped)}, bad

    def test_moves_that_hold(self) -> None:
        mine = {"skipped": [{"candidate_id": x, "why": "无"} for x in ("K6", "K7")]}
        cases = {
            "并进旧题": ({"joined": [{"candidate_id": "K5", "topic_id": "J0001"}]}, {"J0001": ["K1", "K2", "K5"], "J0002": ["K3"], "不注": ["K4", "K6", "K7"]}),
            "整题并掉": ({"joined": [{"candidate_id": "K5", "topic_id": "J0002"}], "merged": [{"topic_id": "J0001", "into": "J0002", "why": "一回事"}]},
                     {"J0002": ["K1", "K2", "K3", "K5"], "不注": ["K4", "K6", "K7"]}),
            "整题撤掉": ({"joined": [{"candidate_id": "K5", "topic_id": "J0002"}], "dropped": [{"topic_id": "J0001", "why": "讲过"}]},
                     {"J0002": ["K3", "K5"], "不注": ["K1", "K2", "K4", "K6", "K7"]}),
            "从不注改入新题": ({"topics": [self.topic("J0003", "K4", "K5")]}, {"J0001": ["K1", "K2"], "J0002": ["K3"], "J0003": ["K4", "K5"], "不注": ["K6", "K7"]}),
            "撤题并逐个改归": ({"topics": [self.topic("J0003", "K1", "K5")], "dropped": [{"topic_id": "J0001", "why": "两样混在一起"}]},
                       {"J0002": ["K3"], "J0003": ["K1", "K5"], "不注": ["K2", "K4", "K6", "K7"]})}
        for name, (changes, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.fold("K5", "K6", "K7", **{**mine, **changes}), (want, []))

    def test_moves_that_do_not(self) -> None:
        fine = {"skipped": [{"candidate_id": "K5", "why": "无"}, {"candidate_id": "K6", "why": "无"}, {"candidate_id": "K7", "why": "无"}]}
        cases = {
            "没有去处": {"skipped": fine["skipped"][:2]},
            "两个去处": {**fine, "joined": [{"candidate_id": "K5", "topic_id": "J0001"}]},
            "前面也没有": {"skipped": [*fine["skipped"], {"candidate_id": "K9", "why": "无"}]},
            "用过的号不能再用": {**fine, "topics": [self.topic("J0002", "K4")]},
            "并成了一圈": {**fine, "merged": [{"topic_id": "J0001", "into": "J0002", "why": "x"}, {"topic_id": "J0002", "into": "J0001", "why": "x"}]},
            "没有着落": {**fine, "merged": [{"topic_id": "J0001", "into": "J0002", "why": "x"}], "dropped": [{"topic_id": "J0002", "why": "x"}]},
            "动了两回": {**fine, "merged": [{"topic_id": "J0001", "into": "J0002", "why": "x"}], "dropped": [{"topic_id": "J0001", "why": "x"}]},
            "不是前面定下的题": {**fine, "dropped": [{"topic_id": "J0009", "why": "x"}]},
            "不在了": {"skipped": fine["skipped"][1:], "joined": [{"candidate_id": "K5", "topic_id": "J0001"}], "dropped": [{"topic_id": "J0001", "why": "x"}]},
            "一个候选也没有了": {"skipped": [*fine["skipped"], {"candidate_id": "K3", "why": "无"}]},
            "没见过的号": {**fine, "unsettled": [{"ids": ["J0077"], "why": "x"}]}}
        for words, changes in cases.items():
            with self.subTest(words):
                _, bad = self.fold("K5", "K6", "K7", **changes)
                self.assertTrue(any(words in x for x in bad), bad)

    def test_only_as_many_old_ones_as_were_given_room(self) -> None:
        changes = {"skipped": [{"candidate_id": "K5", "why": "无"}], "dropped": [{"topic_id": "J0001", "why": "x"}, {"topic_id": "J0002", "why": "x"}]}
        self.assertIn("至多动 1 处", self.fold("K5", **changes)[1][0])
        self.assertEqual(self.fold("K5", **{**changes, "dropped": changes["dropped"][:1]})[1], [])

    def test_what_is_sent_reads_back_the_same(self) -> None:
        rows = {k: {"segment_id": "U1", "quote": k} for k in ("K1", "K2", "K3", "K4")}
        self.assertEqual(n_windows.index_of(json.loads(json.dumps(self.index.material(rows)))), self.index)
        self.assertEqual(self.index.next_number, 3)

    def test_a_place_must_be_real(self) -> None:
        """落点在那一段里正好印一次；准看别的章就要写明不能讲什么。"""
        context = {"candidates": [{"candidate_id": "K1"}], "segments": [{"segment_id": "U1", "translation": "灯灭了，灯又亮了。"}, {"segment_id": "U2", "translation": "后来。"}]}

        def ok(**more) -> bool:
            answer = {**self.got(topics=[self.topic("J0001", "K1", **more)], whole_checked=True), "find_words": [], "read_segments": [], "look_back": []}
            return PROCESS_REGISTRY.validate_response("note_window", json.dumps(answer), [WorkUnit("w01")], step_context=context).is_complete_format

        self.assertEqual([ok(quote="灯灭了"), ok(quote="灯"), ok(quote="没有"), ok(needs=["U2"]), ok(needs=["U2"], avoid="不提后来"), ok(segment_id="U9")],
                         [True, False, False, False, True, False])


if __name__ == "__main__":
    unittest.main()
