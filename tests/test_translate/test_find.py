"""找词和给模型的调阅：哪些写法差异不计较，几个词一起找时认哪个，模型要翻译稿时给什么、不给什么、怎样说。

全是手写的小段落，不开书库。
"""

from __future__ import annotations

import unittest

from tests import helpers  # noqa: F401 - 把 src 放进导入路径
from xinyiju.find import FOR_MODEL, NotAllowed, find_any, find_text, lookup_for_model
from xinyiju.registry import PROCESS_REGISTRY


class TestFindText(unittest.TestCase):
    def test_written_differently_but_the_same_words(self) -> None:
        for text, words, hits in (
            ("ＡＢＣ salt,  and\nBREAD", "abc Salt and bread", ["ＡＢＣ salt,  and\nBREAD"]),
            ("读《红楼梦》时", "读红楼梦", ["读《红楼梦"]),
            ("亨利·詹姆斯和亨利-詹姆斯", "亨利詹姆斯", ["亨利·詹姆斯", "亨利-詹姆斯"]),
            ("他说：“好。”", '他说:"好."', ["他说：“好。”"]),
            ("第 3 章，第3章", "第3章", ["第 3 章", "第3章"]),
            ("从马里卜，在阿曼", "马里卜 在阿曼", ["马里卜，在阿曼"]),  # 空格可以抵标点
            ("他——走……了", "他—走...了", ["他——走……了"]),
            ("Stra\u00dfe caf\u0065\u0301", "STRASSE CAF\u00c9", ["Stra\u00dfe caf\u0065\u0301"]),
        ):
            with self.subTest(text=text, words=words):
                self.assertEqual([text[a:b] for a, b in find_text(text, words)], hits)

    def test_different_words_stay_different(self) -> None:
        for text, words in (("李。明天", "李明"), ("saltand", "salt and"), ("salt and", "saltand"), ("its", "it's"),
                            ("axb", "a_b"), ("a%b", "a_b"), ("ab", "a*b"), ("abc", "a?c"), ("a", "[a]"), ("1000", "100%"), ("文", " ")):
            with self.subTest(text=text, words=words):
                self.assertEqual(find_text(text, words), [])

    def test_marks_are_never_cut_and_never_in_the_way(self) -> None:
        text = "许多代，[[注:U0016]]他们的邻人[[缺:G0001]]就领教过。"
        for words, hit in (("代，他们", "代，[[注:U0016]]他们"), ("邻人【此处识别不清晰】就", "邻人[[缺:G0001]]就"), ("识别", "[[缺:G0001]]")):
            self.assertEqual([text[a:b] for a, b in find_text(text, words)], [hit])
        for words in ("U0016", "注", "G0001"):
            self.assertEqual(find_text(text, words), [])


class TestFindAny(unittest.TestCase):
    def test_the_longer_word_wins_and_nothing_is_counted_twice(self) -> None:
        text = "海燕号和海燕，还有“海·燕·号”。"
        self.assertEqual([(text[a:b], w) for a, b, w in find_any(text, ["海燕", "海燕号", "没有的"])],
                         [("海燕号", "海燕号"), ("海燕", "海燕"), ("海·燕·号", "海燕号")])
        self.assertEqual(find_any(text, []), [])
        self.assertEqual(find_any("甲乙丙丁", ["甲乙", "乙丙丁"]), [(0, 2, "甲乙")])  # 叠着的，先出现的先认


class TestLookup(unittest.TestCase):
    TEXTS = {"U0001": "灯塔守了三十年[[注:U0004]]。", "U0002": "港口的灯。", "U0003": "船。", "U0004": "灯是一七九〇年点的。"}

    def ask(self, process: str = "guide", *, words=(), segments=(), most: int = 12, own=(), kind: str = "译文") -> tuple[list[str], list[str]]:
        got = lookup_for_model(process, kind, self.TEXTS, {"find_words": list(words), "read_segments": list(segments)}, most=most, own=own)
        for row in got["looked_up"]:
            self.assertEqual(row["text"], self.TEXTS[row["segment_id"]])  # 整段给，照存的样子
        return [row["segment_id"] for row in got["looked_up"]], got["not_given"]

    def test_named_first_then_words_in_book_order(self) -> None:
        self.assertEqual(self.ask(words=["灯"], segments=["U0003"]), (["U0001", "U0002", "U0003", "U0004"], []))
        self.assertEqual(self.ask(words=["三十年。"]), (["U0001"], []))  # 注号不挡着
        # 装不下时先保点名的，再照次序保找到的，给的仍照全书次序
        self.assertEqual(self.ask(words=["灯"], segments=["U0004", "U0004"], most=2), (["U0001", "U0004"], ["找到 3 段，一次最多给 2 段"]))

    def test_says_why_not(self) -> None:
        self.assertEqual(self.ask(words=["鲸"], segments=["U0009"]), ([], ["段 U0009：这本书的译文里没有", "“鲸”：译文里没有这个词"]))
        given, told = self.ask("read_through", words=["灯塔", "，" * 300, " "], segments=["U0001"], own={"U0001"})
        self.assertEqual(given, [])
        self.assertEqual(told[:2], ["段 U0001：就在你手上这一份里", "“灯塔”：别的章的译文里没有这个词"])
        self.assertEqual(["查不了" in x for x in told[2:]], [True, True])

    def test_only_listed_processes_and_only_the_translation(self) -> None:
        for process, kind in (("translate", "译文"), ("overview", "译文"), ("note_write", "译文"), ("没有这道", "译文"),
                              ("guide", "原文"), ("read_through", "书情"), ("note_plan", "译名表")):
            with self.subTest(process=process, kind=kind), self.assertRaises(NotAllowed):
                self.ask(process, words=["灯"], kind=kind)
        # 登记里能说“要查什么”的工序，表里都有；表里的都真有这道工序
        asking = {name for name in PROCESS_REGISTRY.list_names() for step in PROCESS_REGISTRY.get(name).step_specs
                  if "looked_up" in step.deferred_context_fields}
        self.assertTrue(asking)
        self.assertLessEqual(asking, set(FOR_MODEL))
        for name in FOR_MODEL:
            PROCESS_REGISTRY.get(name)


if __name__ == "__main__":
    unittest.main()
