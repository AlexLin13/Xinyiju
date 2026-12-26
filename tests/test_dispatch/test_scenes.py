"""两种情景的估算、照价算钱、试译挑哪几段。预期是手算的，不从被测代码取。"""

from __future__ import annotations

import unittest

from tests.h_books import StagedBook
from xinyiju import d_phase, scenes, tokens, tryout

SEES = {"label": "甲", "host": "a", "image_tokens": 4784, "max_output_tokens": 128_000}
PLAN = {"default": "c/big", "processes": {}, "second": "", "services": {"c/big": SEES}}
MIXED = {"default": "c/big", "processes": {"translate": "c/small"}, "second": "", "services": {"c/big": SEES, "c/small": {**SEES, "label": "乙"}}}


def whole(pages: int, scene: scenes.Scene, notes: bool = True, guide: bool = True, **more) -> list[dict]:
    book = scenes.Book(pages, **more)
    return scenes.lines(book, scene, {**scenes.reading_counts(book, scene), **scenes.making_counts(book, scene, notes, guide)}, notes, guide)


class TestScenes(unittest.TestCase):
    def test_the_audited_table(self) -> None:
        for scene, pages, asked in ((scenes.LOW, 20, (1093325, 70380)), (scenes.LOW, 600, (43566089, 1827344)),
                                    (scenes.HIGH, 300, (28870296, 1092039)), (scenes.HIGH, 600, (74787986, 2166219))):
            rows = whole(pages, scene)
            self.assertEqual(scenes.total(rows), asked)
            self.assertEqual(sum(sum(r["分列"].values()) for r in rows), sum(asked))  # 五列互斥，加起来就是总数
        # 四种附项，普通 300 页，入 4 出 20：94.39／94.29／84.81／84.64
        money = [round((4 * i + 20 * o) / 1e6, 2) for i, o in (scenes.total(whole(300, scenes.LOW, n, g)) for n, g in ((True, True), (True, False), (False, True), (False, False)))]
        self.assertEqual(money, [94.39, 94.29, 84.81, 84.64])
        self.assertEqual(sum(r["分列"]["附项"] for r in whole(300, scenes.LOW, False, False)), 0)

    def test_this_book_replaces_the_sample(self) -> None:
        plain, dense = whole(20, scenes.LOW), whole(20, scenes.LOW, density=2.0)
        by = lambda rows, label: next(r for r in rows if r["件"] == label)  # noqa: E731
        self.assertEqual(by(dense, "翻译")["输入"] - by(plain, "翻译")["输入"], 620 * 20)
        self.assertEqual(by(dense, "看接缝"), by(plain, "看接缝"))
        # 试读实收过 2 件接缝，均 5000 入 100 出，最大 6000、200；全书 19 道
        seen = {"看接缝": {"件数": 2, "输入": 5000, "输出": 100, "输入最大": 6000, "输出最大": 200}}
        self.assertEqual([(by(whole(20, s, seen=seen), "看接缝")["输入"], by(whole(20, s, seen=seen), "看接缝")["输出"]) for s in (scenes.LOW, scenes.HIGH)],
                         [(95_000, 1_900), (114_000, 3_800)])
        # 译名表照真量的：10 批翻译，每批一份
        named = scenes.Book(20, names=5, names_size=(100, 120))
        self.assertEqual(by(scenes.lines(named, scenes.LOW, scenes.making_counts(named, scenes.LOW, True, True), True, True), "翻译")["分列"]["词表重复"], 1000)

    def test_first_sheet_covers_only_the_early_part(self) -> None:
        got = scenes.before_opening(PLAN, 300, 2)
        small = scenes.before_opening(PLAN, 20, 2)
        self.assertEqual(got["suggest_cap"], small["suggest_cap"])  # 整本多长都不进这一次的上限
        early, largest = got["estimates"]["early"], got["estimates"]["early"]["单件最大"]
        self.assertEqual(got["suggest_cap"], tokens.suggest_cap(0, early["预计"], largest))
        self.assertLess(got["suggest_cap"], got["whole"]["low"] // 10)
        self.assertIsNone(got["usd"])  # 没填价就不说美元
        self.assertEqual([scenes.before_opening(PLAN, 1, 2)["trial"], scenes.before_opening(PLAN, 1, 2)["estimates"]["early"]["各件"][1]["件"]], [1, "照录"])  # 单页没有接缝

    def test_words_for_each_way_of_paying(self) -> None:
        est = {"低": 2_200_000, "高": 4_400_000, "预计": 3_300_000, "words": [], "分项": [
            {"型号引用": "c/big", "低输入": 1_000_000, "低输出": 100_000, "高输入": 2_000_000, "高输出": 200_000},
            {"型号引用": "c/small", "低输入": 1_000_000, "低输出": 100_000, "高输入": 2_000_000, "高输出": 200_000}]}
        rates = {"c/big": {"input": "4", "output": "20"}, "c/small": {"input": "1", "output": "5"}}
        full = tokens.cost(est, rates.get)
        self.assertEqual((full["money"]["words"], full["money"]["complete"]), ("约 $7.50–$15.00", True))  # 4＋2＋1＋0.5
        lack = tokens.cost(est, {**rates, "c/small": {"input": "1"}}.get)["money"]
        self.assertEqual((lack["words"], lack["lacking"]), ("没填 c/small 的输出价，算不出总钱数；已知的小计约 $7.00–$14.00", [{"model": "c/small", "what": ["输出价"]}]))
        none = tokens.cost(est, None)
        self.assertEqual((none["money"]["known"], none["money"]["words"]), (False, "没填 c/big 的输入价和输出价、没填 c/small 的输入价和输出价，算不出总钱数"))
        self.assertEqual(none["example"]["words"], "约 $12.00–$24.00")
        self.assertIn("未核本服务价格", none["example"]["note"])
        two = tokens.cost(est, {**rates, "c/small": {"input": "7", "output": "35", "currency": "CNY"}}.get)["money"]  # 几种币不换算、不混加
        self.assertEqual(two["words"], "约 $6.00–$12.00，另加 ¥10.50–¥21.00")
        self.assertEqual({r["型号引用"] for r in scenes.before_opening(MIXED, 8, 2)["estimates"]["whole"]["分项"]}, {"c/big", "c/small"})


class TestWhichPieces(StagedBook):
    def pieces(self, name: str, pages: list[str], sample: str = "薄线五页") -> tuple[list[str], list[str]]:
        self.staged(name, sample=sample)
        self.open_phase(d_phase.TRIAL, pages)
        self.read()
        rows = tryout.pieces(self.store)[1]
        return [r["segment_id"] for r in rows if not r["why_not"]], [r["why_not"] for r in rows if r["why_not"]]

    def test_only_pieces_that_stand_alone(self) -> None:
        # 第 1、5 页隔开：头一页末段接到第 2 页，不送；第 5 页四段（带图说）都完整
        whole_ones, left = self.pieces("apart", ["p1", "p5"])
        self.assertEqual((whole_ones, left), (["U0001", "U0002", "U0004", "U0005", "U0006", "U0007"], ["这一段没有完，接到第 2 页，那一页这次只看不抄"]))
        # 单页：题名不送；仅有的一段接到下一页，它的原注也不单送，于是一段也没有
        whole_ones, left = self.pieces("one", ["p4"], "海港小书")
        self.assertEqual(whole_ones, [])
        self.assertEqual(left, ["题名留到读完全书再定", "这一段没有完，接到第 5 页，那一页这次只看不抄", "它的原注或者它跟着的那一段不完整"])


if __name__ == "__main__":
    unittest.main()
