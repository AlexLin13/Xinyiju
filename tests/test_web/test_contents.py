"""给读者看的目录：书名移不移出去、章号和章名并不并。只考排法，用手写的题名和正文，不搭书。

每一例写明通书说的起章、上下级和印在哪一页；凭据不够的要原样留着。排出来的每一份都交给 e_check 自己核一遍：
对的要放行，手工并错的要拦下。
"""

from __future__ import annotations

import unittest

from xinyiju import contents, e_check

BODY = "……"


def laid(*rows, title="柏林的野蛮", original="Barbarism", author=("G. K. 某", "G. K. Writer")) -> list[str]:
    """rows 每条是（段号, 中文, 原文, 第几页, 更多）；中文是 BODY 的是一段正文。交回目录各行，前面空几格就是第几层。"""
    outline, body, words = [], [], {}
    for sid, chinese, source, page, *more in rows:
        said = more[0] if more else {}
        plain = chinese == BODY
        body.append({"segment_id": sid, "role": "正文" if plain else said.get("role", "标题"), "text": source, "page_nos": [page]})
        if not plain and said.get("role") != "图":
            words[sid] = chinese
            outline.append({"segment_id": sid, "parent": said.get("up", ""), "text": chinese, "source_text": source,
                            "whole": said.get("whole", True), "kind": "起章" if said.get("starts") else "题名"})
    names, pairs = contents.arrange(outline, body, words, titles=(title, original), author=author)
    assert allowed(outline, body, words, names, pairs, title, original), "排目录的一方并了，核对的一方不认"
    up, out = {r["segment_id"]: r["parent"] for r in outline}, []
    for r in outline:
        sid, deep = r["segment_id"], 0
        if sid in names or sid in pairs.values():
            continue
        above = r["parent"]
        while above:
            deep, above = deep + (above not in names and above not in pairs.values()), up[above]
        out.append("  " * deep + words[sid] + (f"＋{words[pairs[sid]]}" if sid in pairs else ""))
    return out


def allowed(outline, body, words, names, pairs, title, original) -> bool:
    """网页上照这样列，核对的一方认不认。"""
    check = object.__new__(e_check._Check)
    check.titled, check.title, check._outlined = True, title, outline
    check.mains = [{**s, "pages": s["page_nos"]} for s in body]
    check.segs, check.page_no = {s["segment_id"]: s for s in check.mains}, {n: n for s in body for n in s["page_nos"]}
    check._toc_segs, check._toc_words = lambda: [s for s in check.mains if s["segment_id"] in words], words.get
    check._kept = lambda kind: {"book": {"title": original}}
    on_page = [r["segment_id"] for r in outline if r["segment_id"] in words and r["segment_id"] not in {*names, *pairs.values()}]
    return check._toc_joined(on_page) == (frozenset(names), {name: number for number, name in pairs.items()})


CH = {"starts": True}


def flat(numbers, name="题", start=1, page=10):
    """一册平列的书：每章一个号、一个名、一段正文。numbers 是（中文号, 原文号）。"""
    out = []
    for n, (chinese, source) in enumerate(numbers, start=start):
        out += [(f"N{n}", chinese, source, page + n, CH), (f"T{n}", f"{name}{n}", f"Title {n}", page + n), (f"B{n}", BODY, "Body.", page + n)]
    return out


class TestTheBookName(unittest.TestCase):
    FIRST = ("U1", "柏林的野蛮", "BARBARISM.", 5)

    def test_the_name_printed_over_the_text_is_not_an_entry(self) -> None:
        """题名平列的一种：书名、引言和它的章名印在一处；引言留着，四组并起来。"""
        rows = [self.FIRST, ("U2", "引言", "INTRODUCTION.", 5, CH), ("U3", "事实真相", "THE FACTS.", 5), ("U4", BODY, "Body.", 5),
                *flat([("一", "I"), ("二", "II"), ("三", "III"), ("四", "IV")])]
        self.assertEqual(laid(*rows), ["引言", "事实真相", "一＋题1", "二＋题2", "三＋题3", "四＋题4"])

    def test_nested_the_way_the_second_book_came_back(self) -> None:
        """题名分层的一种：章名归在章号下面。末了的附信有自己的题名，另列。"""
        rows = [("U1", "靴子", "BOOTS", 7)]
        for n, (words, source) in enumerate((("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")), start=1):
            rows += [(f"N{n}", words, source, 7 + n, CH), (f"T{n}", f"题{n}", f"Title {n}", 7 + n, {"up": f"N{n}"}), (f"B{n}", BODY, "Body.", 7 + n)]
        rows += [("U9", "附信", "A LETTER", 20, CH), ("B9", BODY, "Dear Sir.", 20)]
        self.assertEqual(laid(*rows, title="靴子", original="Boots"), ["第一章＋题1", "第二章＋题2", "附信"])

    def test_a_title_page_with_the_author_on_it_counts(self) -> None:
        page = [("U1", "柏林的野蛮", "BARBARISM", 3), ("B0", BODY, "By G. K. WRITER", 3), ("B1", BODY, "London", 3)]
        chapters = [("U2", "引言", "INTRODUCTION", 5, CH), ("B2", BODY, "Body.", 5)]
        self.assertEqual(laid(*page, *chapters), ["引言"])
        self.assertEqual(laid(*page, *chapters, author=()), ["柏林的野蛮", "引言"])  # 认不出作者：可能是同名的短诗

    def test_the_same_words_elsewhere_stay(self) -> None:
        after = [("U2", "海港", "HARBOUR", 9, CH), ("B2", BODY, "Body.", 9)]
        cases = {
            "同名的一篇，底下有正文": [self.FIRST, ("B1", BODY, "Once upon a time.", 5), *after],
            "同名的一章，通书说它起章": [("U1", "柏林的野蛮", "BARBARISM", 5, CH), *after],
            "同名的一卷，只罩着一部分": [self.FIRST, ("U3", "雾", "FOG", 5, {"up": "U1", "starts": True}), ("B3", BODY, "Body.", 5), *after],
            "前面已经有正文": [("B0", BODY, "Body.", 2), self.FIRST, *after],
            "段首兼着的": [("U1", "柏林的野蛮", "BARBARISM", 5, {"whole": False}), *after],
        }
        for name, rows in cases.items():
            with self.subTest(name):
                self.assertIn("柏林的野蛮", laid(*rows))
        self.assertEqual(laid(self.FIRST, *after, title="海港书", original=""), ["柏林的野蛮", "海港"])  # 不是这本书的名字
        self.assertEqual(laid(self.FIRST, ("B1", BODY, "Body.", 5)), ["柏林的野蛮"])  # 全书只有这一条，去掉就没有目录了
        self.assertEqual(laid(self.FIRST, *after, ("U4", "柏林的野蛮", "BARBARISM", 12, CH), ("B4", BODY, "Body.", 12)), ["海港", "柏林的野蛮"])

    def test_printed_two_or_three_times_all_go_or_all_stay(self) -> None:
        half, page = ("U0", "柏林的野蛮", "BARBARISM", 1), [("U1", "柏林的野蛮", "BARBARISM", 3), ("B0", BODY, "By G. K. WRITER", 3)]
        chapters = [("U3", "引言", "INTRODUCTION", 5, CH), ("B2", BODY, "Body.", 5)]
        self.assertEqual(laid(half, *page, ("U2", "柏林的野蛮", "BARBARISM", 5), *chapters), ["引言"])
        self.assertEqual(laid(half, page[0], ("B0", BODY, "Once upon a time.", 3), *chapters), ["柏林的野蛮", "柏林的野蛮", "引言"])  # 第二遍底下像正文：两遍都留

    def test_a_first_story_nobody_marked_stays(self) -> None:
        """同名的头一篇，通书没说它起章，里面还分节：后面接着的不起章，或者节号又从头数，都不敢当书名。"""
        for more in ({}, CH):
            rows = [self.FIRST, ("N1", "一", "I", 5, more), ("B1", BODY, "Body.", 5), ("N2", "二", "II", 6, more), ("B2", BODY, "Body.", 6),
                    ("Q", "海港", "HARBOUR", 8, more), ("N3", "一", "I", 8, more), ("B3", BODY, "Body.", 8)]
            self.assertIn("柏林的野蛮", laid(*rows))

    def test_a_name_over_everything_goes_and_the_rest_move_up(self) -> None:
        rows = [("U1", "柏林的野蛮", "BARBARISM", 5, CH), ("U2", "第一卷", "BOOK I", 5, {"up": "U1", "starts": True}), ("U3", "第一章", "CHAPTER I", 5, {"up": "U2", "starts": True}),
                ("U4", "雾", "FOG", 5, {"up": "U3"}), ("B4", BODY, "Body.", 5)]
        self.assertEqual(laid(*rows), ["第一卷", "  第一章＋雾"])


class TestNumbersAndNames(unittest.TestCase):
    def kept_apart(self, rows) -> None:
        self.assertNotIn("＋", "".join(laid(*rows)))

    def test_headings_that_are_only_a_number_stay_alone(self) -> None:
        body = [("B1", BODY, "Body.", 11), ("B2", BODY, "Body.", 12)]
        self.kept_apart([("N1", "一", "I", 11, CH), body[0], ("N2", "二", "II", 12, CH), body[1]])
        self.kept_apart(flat([("一九一四", "1914"), ("一九一五", "1915")]))      # 年份
        self.kept_apart(flat([("七", "VII")], start=7))                          # 孤零零一个数，没有别处作证
        self.kept_apart(flat([("三", "III"), ("九", "IX")]))                     # 数不下去
        self.kept_apart(flat([("十四", "14"), ("十五", "15")]))                  # 两位数的年份：不从一数起
        self.kept_apart(flat([("一", "I"), ("二", "II"), ("三", "III")])[:7] + [("B3", BODY, "Body.", 13)])  # 有一处没有名字
        self.kept_apart(flat([("一", "II"), ("二", "III")]))                     # 两种字对不上
        self.kept_apart([("N1", "第一章", "CHAPTER I", 11, CH), body[0], ("T1", "雾", "FOG", 11), body[1]])  # 中间隔着正文

    def test_small_headings_are_not_taken_for_the_chapter_name(self) -> None:
        """有号没名的章，一开头就是小标题：分不清的那一种，一条也不并。"""
        one = [("N1", "第一章", "CHAPTER I", 11, CH), ("T1", "甲", "A", 11), ("B1", BODY, "Body.", 11), ("T2", "乙", "B", 12), ("B2", BODY, "Body.", 12)]
        two = [("N2", "第二章", "CHAPTER II", 13, CH), ("T3", "丙", "C", 13), ("B3", BODY, "Body.", 13)]
        self.kept_apart([*one, *two])
        self.kept_apart([(a, b, c, p, {"up": "N1"}) if a in ("T1", "T2") else (a, b, c, p, *more) for a, b, c, p, *more in one])

        three = [("N1", "第一章", "CHAPTER I", 11, CH), ("T1", "清晨", "MORNING", 11), ("B1", BODY, "Body.", 11), ("N2", "第二章", "CHAPTER II", 12, CH),
                 ("B2", BODY, "Body.", 12), ("T2", "黄昏", "DUSK", 12), ("B3", BODY, "Body.", 12), ("N3", "第三章", "CHAPTER III", 13, CH), ("T3", "夜", "NIGHT", 13), ("B4", BODY, "Body.", 13)]
        self.kept_apart(three)  # 第二章的题名在正文中间：这本书里那一级是小标题
        self.kept_apart([(a, "提要" if a[0] == "T" else b, "ARGUMENT" if a[0] == "T" else c, p, *more) for a, b, c, p, *more in flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")])])

    def test_a_volume_does_not_swallow_what_follows_it(self) -> None:
        rows = [("V1", "第一卷", "BOOK ONE", 9, CH), ("U1", "引言", "INTRODUCTION", 9), ("B0", BODY, "Body.", 9), *flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")])]
        self.assertEqual(laid(*rows), ["第一卷", "引言", "第一章＋题1", "第二章＋题2"])
        named = [("V1", "第一卷", "BOOK ONE", 9, CH), ("U1", "风起", "THE WIND", 9), *flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")])]
        self.assertEqual(laid(*named), ["第一卷＋风起", "第一章＋题1", "第二章＋题2"])
        for words in ("致读者", "风物志"):  # 卷首的一篇，叫什么都一样：它底下有自己的正文
            self.assertEqual(laid(rows[0], ("U1", words, "WORDS", 9), *rows[2:])[:2], ["第一卷", words])
        parts = [("P1", "第一部", "PART I", 5, CH), ("S1", "雾", "FOG", 5), ("B1", BODY, "Body.", 5), ("P2", "第二部", "PART II", 8, CH), ("S2", "船", "SHIP", 8),
                 ("B2", BODY, "Body.", 8), ("S3", "风", "WIND", 9), ("B3", BODY, "Body.", 9)]
        self.kept_apart(parts)
        self.kept_apart([("A1", "第一幕", "ACT I", 5, CH), ("S1", "第一场", "SCENE I", 5), ("B1", BODY, "Body.", 5), ("A2", "第二幕", "ACT II", 8, CH), ("S2", "第一场", "SCENE I", 8), ("B2", BODY, "Body.", 8)])

    def test_what_stands_on_its_own_is_never_a_chapter_name(self) -> None:
        for words, source in (("附录", "APPENDIX"), ("跋", "AFTERWORD"), ("第二章", "CHAPTER II"), ("第〇章", "CHAPTER 0"), ("附录一", "APPENDIX I"),
                              ("译者后记", "TRANSLATOR'S AFTERWORD"), ("第二版序", "PREFACE TO THE SECOND EDITION"), ("致读者", "TO THE READER"), ("内容提要", "SYNOPSIS")):
            with self.subTest(words):
                self.kept_apart([("N1", "第一章", "CHAPTER I", 11, CH), ("U1", words, source, 11), ("B1", BODY, "Body.", 11)])

    def test_without_word_of_where_chapters_start_nothing_is_joined(self) -> None:
        """没有通书、逢标题就断的旧书：每条都算起章，说不出谁是谁的名字。"""
        self.kept_apart([(a, b, c, p, *([CH] if b != BODY else [])) for a, b, c, p, *_ in flat([("一", "I"), ("二", "II")])])

    def test_an_untitled_chapter_among_titled_ones_and_a_letter_at_the_end(self) -> None:
        rows = flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II"), ("第三章", "CHAPTER III"), ("第四章", "CHAPTER IV")])
        del rows[4]  # 第二章有号没名
        rows += [("U9", "附信", "A LETTER", 20), ("B9", BODY, "Dear Sir.", 20)]
        self.assertEqual(laid(*rows), ["第一章＋题1", "第二章", "第三章＋题3", "第四章＋题4", "附信"])

    def test_a_chapter_may_be_called_order(self) -> None:
        rows = flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")])
        rows[1], rows[4] = ("T1", "秩序", "ORDER", 11), ("T2", "引言", "INTRODUCTION", 12)
        self.assertEqual(laid(*rows), ["第一章＋秩序", "第二章＋引言"])

    def test_the_check_refuses_wrong_joins_on_its_own(self) -> None:
        """不经排目录的一方，直接把并错的目录交给核对的一方。"""
        def joined(*rows, pairs, names=()) -> bool:
            outline = [{"segment_id": s, "parent": "", "text": w, "source_text": t, "whole": True, "kind": "起章" if more else "题名"} for s, w, t, _, *more in rows if w != BODY]
            body = [{"segment_id": s, "role": "正文" if w == BODY else "标题", "text": t, "page_nos": [p]} for s, w, t, p, *_ in rows]
            return allowed(outline, body, {o["segment_id"]: o["text"] for o in outline}, names, pairs, "海港", "Harbour")
        chapters = flat([("第一章", "CHAPTER I"), ("第二章", "CHAPTER II")])
        both = {"N1": "T1", "N2": "T2"}
        self.assertTrue(joined(*chapters, pairs=both))
        volume = [("V", "第一卷", "BOOK ONE", 9, CH), ("P", "随便什么", "ANYTHING", 9), ("B0", BODY, "Body.", 9)]
        self.assertFalse(joined(*volume, *chapters, pairs={"V": "P", **both}))
        self.assertFalse(joined(*chapters[:2], *chapters[2:4], *chapters[5:], pairs={"N1": "T1"}))  # 两章只有一章有名字
        self.assertFalse(joined(*flat([("十四", "14"), ("十五", "15")]), pairs=both))
        self.assertFalse(joined(*chapters[:3], ("X", "其一", "ONE MORE", 11), ("BX", BODY, "Body.", 11), *chapters[3:], pairs=both))
        self.assertFalse(joined(("H", "海港", "HARBOUR", 5), ("Q", "船", "SHIP", 5), ("B", BODY, "Body.", 5), pairs={}, names=("H",)))  # 后面不起章

    def test_numbers_in_other_scripts(self) -> None:
        for chinese, source, value in (("第十二章", "Kapitel XII", 12), ("第二十一章", "CHAPTER TWENTY-ONE", None), ("第三部", "Troisième partie", None),
                                       ("（四）", "4.", 4), ("卷五", "Vol. 5", 5), ("第 6 回", "第六回", 6), ("第一百零二章", "102", 102)):
            with self.subTest(chinese):
                self.assertIsNotNone(contents._number(chinese))
                self.assertEqual(getattr(contents._number(source), "value", None), value)
        for words in ("I am", "CIVIL", "一个人", "第一章　守灯人", "1914", "", "MIX"):
            self.assertIsNone(contents._number(words), words)


if __name__ == "__main__":
    unittest.main()
