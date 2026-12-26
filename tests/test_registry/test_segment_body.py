"""段正文（segment_body）：行为检查、坏件表、真实存取。预期手写，或来自 segment_model.py 的平铺模型。"""

from __future__ import annotations

import copy
import itertools
import json
import unittest

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from tests.test_registry.segment_model import (
    HYPHENS,
    World,
    block,
    brute_narrow,
    check,
    model_split_all,
    rev,
    run_history,
    segment_content,
    split_all,
)
from xinyiju.registry import PROGRAM_ARTIFACT_REGISTRY
from xinyiju.segment_body import (
    JOIN_ADD_SPACE,
    JOIN_AS_IS,
    JOIN_REMOVE_HYPHEN,
    SEAM_JOIN_MODES,
    Link,
    Piece,
    Seam,
    SegmentBody,
    SegmentRefused,
    TextRun,
    TextSource,
    narrow_change,
)
from xinyiju.storage import AdoptedPointerError, BookStore, StoredSegmentError

A, B, C = block("a", "p1"), block("b", "p2"), block("c", "p3")


def of(unit, text: str) -> SegmentBody:
    return SegmentBody.from_block(unit, text)


def edit(body: SegmentBody, old: str, new: str, source: TextSource) -> SegmentBody:
    assert body.text.count(old) == 1, (body.text, old)
    at = body.text.index(old)
    return body.replace(at, at + len(old), new, source)


def three(mode1: str = JOIN_REMOVE_HYPHEN, mode2: str = JOIN_REMOVE_HYPHEN) -> SegmentBody:
    return of(A, "ab-").join(of(B, "cd\u2010"), "S1", mode1).join(of(C, "ef"), "S2", mode2)


class Base(unittest.TestCase):
    def refused(self, code: str, action) -> None:
        with self.assertRaises(SegmentRefused) as caught:
            action()
        self.assertEqual(caught.exception.code, code)


class TestOperations(Base):
    def test_join_split_and_text_for_every_mode(self) -> None:
        for mode, text in ((JOIN_REMOVE_HYPHEN, "abcd"), (JOIN_AS_IS, "ab-cd"), (JOIN_ADD_SPACE, "ab- cd")):
            with self.subTest(mode):
                left, right = of(A, "ab-"), of(B, "cd")
                body = left.join(right, "S1", mode)
                self.assertEqual((body.text, body.units, body.pages()), (text, (A, B), ("p1", "p2")))
                self.assertEqual(body.split("S1"), (left, right))
        a, b = TextSource.from_block(A), TextSource.from_block(B)
        self.assertEqual(of(A, "ab").join(of(B, "cd"), "S1", JOIN_ADD_SPACE).spans(), ((0, 2, a), (2, 3, None), (3, 5, b)))
        for char in HYPHENS:
            with self.subTest(hex(ord(char))):
                body = of(A, "ab" + char).join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN)
                self.assertEqual((body.text, body.split("S1")[0].text), ("abcd", "ab" + char))

    def test_refusals_have_stable_codes_and_leave_input_alone(self) -> None:
        body = edit(three(), "bc", "Q", rev("p1", "d1"))
        before = body.to_content()
        spaced = of(A, "ab-").join(of(B, "cd"), "S1", JOIN_ADD_SPACE)
        cases = {
            "末尾没有连字符": ("no_hyphen", lambda: of(A, "ab").join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN)),
            "破折号不算": ("no_hyphen", lambda: of(A, "ab—").join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN)),
            "不越过空截借字": (
                "no_hyphen",
                lambda: of(A, "ab-").join(of(B, "cd"), "S1", JOIN_AS_IS).replace(3, 5, "", rev("p2", "d")).join(of(C, "e"), "S2", JOIN_REMOVE_HYPHEN),
            ),
            "接法不认识": ("bad_join_mode", lambda: of(A, "ab").join(of(B, "cd"), "S1", "不接")),
            "自并": ("duplicate_source", lambda: body.join(body.split("S2")[1], "S9", JOIN_AS_IS)),
            "重缝（已合上的号）": ("duplicate_seam", lambda: body.join(of(block("d", "p4"), "g"), "S1", JOIN_AS_IS)),
            "拆合缝": ("closed_seam", lambda: body.split("S1")),
            "改接合缝": ("closed_seam", lambda: body.rejoin("S1", JOIN_AS_IS)),
            "拆未知缝": ("unknown_seam", lambda: body.split("S9")),
            "改接出不存在的连字符": ("no_hyphen", lambda: of(A, "ab").join(of(B, "cd"), "S1", JOIN_AS_IS).rejoin("S1", JOIN_REMOVE_HYPHEN)),
            "空区间": ("bad_range", lambda: body.replace(2, 2, "x", rev("p1", "d"))),
            "越界": ("bad_range", lambda: body.revise(0, 99, "x", rev("p1", "d"))),
            "布尔区间和 None": ("bad_argument", lambda: of(A, "abc").replace(False, True, None, rev("p1", "d"))),
            "None 不当删除": ("bad_argument", lambda: body.replace(0, 1, None, rev("p1", "d"))),
            "改字冒充照录": ("bad_argument", lambda: body.replace(0, 1, "x", TextSource.from_block(A))),
            "改字不给字源": ("bad_argument", lambda: body.replace(0, 1, "x", None)),
            "切记号": ("cuts_marker", lambda: of(A, "x[[注:3]]").replace(0, 3, "y", rev("p1", "d"))),
            "换号不是记号": ("not_a_marker", lambda: spaced.renumber(0, 2, "[[注:U1]]")),
            "换号换成普通字": ("bad_argument", lambda: of(A, "[[注:3]]").renumber(0, 7, "3")),
            "空白注号": ("bad_argument", lambda: of(A, "[[注:3]]").renumber(0, 7, "[[注: ]]")),
            "换掉空白注号": ("not_a_marker", lambda: of(A, "[[注: ]]").renumber(0, 7, "[[注:U1]]")),
            "注换成缺口": ("marker_kind", lambda: of(A, "[[注:3]]").renumber(0, 7, "[[缺:G0001]]")),
            "缺口换成注": ("marker_kind", lambda: of(A, "【此处识别不清晰】").renumber(0, 9, "[[注:3]]")),
            "发过的缺号不改": ("marker_kind", lambda: of(A, "[[缺:G1]]").renumber(0, 8, "[[缺:G2]]")),
            "插入结论又当改字": (
                "misplaced_source",
                lambda: SegmentBody.from_review("cd", rev("p2", "ins")).replace(0, 1, "x", rev("p2", "ins")),
            ),
            "换号跨缝": ("crosses_seam", lambda: of(A, "[[注:").join(of(B, "3]]"), "S1", JOIN_AS_IS).renumber(0, 7, "[[注:U1]]")),
            "换号混源": (
                "mixed_source",
                lambda: of(A, "【此处识别").join(of(B, "不清晰】"), "S1", JOIN_ADD_SPACE)
                .replace(5, 6, "", rev("p1", "d"))
                .renumber(0, 9, "[[缺:G1]]"),
            ),
        }
        for name, (code, action) in cases.items():
            with self.subTest(name):
                self.refused(code, action)
        self.assertEqual(body.to_content(), before)

    def test_inserted_page_stays_in_order_after_everything_is_deleted(self) -> None:
        """第 1 页原块、第 2 页复看插入 cd-、第 3 页原块；去连字符再删 cd，页仍是三页，怎么拆都还得回来。"""
        inserted = SegmentBody.from_review("cd-", rev("p2", "ins"))
        body = of(A, "ab").join(inserted, "S1", JOIN_AS_IS).join(of(C, "ef"), "S2", JOIN_REMOVE_HYPHEN)
        body = edit(body, "cd", "", rev("p1", "d1"))
        self.assertEqual((body.text, body.pages(), body.source_blocks), ("abef", ("p1", "p2", "p3"), (A, C)))
        want = [of(A, "ab"), SegmentBody((Piece(inserted.pieces[0].origin, (TextRun("-", rev("p2", "ins")),)),)), of(C, "ef")]
        for order in (("S1", "S2"), ("S2", "S1")):
            with self.subTest(order):
                self.assertEqual(split_all(body, order), want)

    def test_insert_and_block_mirrored_across_a_crossing_edit(self) -> None:
        inserted = SegmentBody.from_review("ab", rev("p1", "ins"))
        for left, right in ((inserted, of(B, "cd")), (of(A, "ab"), SegmentBody.from_review("cd", rev("p2", "ins")))):
            with self.subTest(left.units):
                body = edit(left.join(right, "S1", JOIN_AS_IS), "bc", "X", rev("p2", "d1"))
                self.assertEqual((body.text, body.pages(), body.units), ("aXd", ("p1", "p2"), left.units + right.units))

    def test_extra_review_page_needs_the_page_order(self) -> None:
        body = edit(of(A, "ab").join(of(C, "cd"), "S1", JOIN_AS_IS), "bc", "X", rev("p2", "d1"))
        self.refused("need_page_order", body.pages)
        self.assertEqual(body.pages(["p1", "p2", "p3", "p4"]), ("p1", "p2", "p3"))
        # 按页单排，不按页号字样
        self.assertEqual(body.pages(["p3", "p2", "p1"]), ("p3", "p2", "p1"))
        self.refused("page_not_in_order", lambda: body.pages(["p1", "p3"]))

    def test_emptied_pieces_keep_units_and_can_be_split(self) -> None:
        emptied = of(A, "ab").replace(0, 2, "", rev("p1", "d"))
        self.assertEqual((emptied.text, emptied.units, emptied.pages()), ("", (A,), ("p1",)))
        inserted = SegmentBody.from_review("xy", rev("p2", "ins"))
        body = of(A, "ab").join(inserted, "S1", JOIN_AS_IS).replace(2, 4, "", rev("p1", "d1"))
        _, right = body.split("S1")
        self.assertEqual((right.text, right.units, right.pages()), ("", inserted.units, ("p2",)))
        # 中间删空，两道缝挤在一处：各归各的单元和连字符
        body = edit(three(), "cd", "", rev("p2", "d1"))
        for order in (("S1", "S2"), ("S2", "S1")):
            self.assertEqual(split_all(body, order), [of(A, "ab-"), of(B, "\u2010"), of(C, "ef")])
        # 图没有说明
        figure = SegmentBody.from_review("", rev("p1", "fig"))
        self.assertEqual((figure.text, figure.pages()), ("", ("p1",)))

    def test_consecutive_closures_keep_every_seam_in_place(self) -> None:
        body = edit(edit(three(), "bc", "Q", rev("p1", "d1")), "de", "R", rev("p2", "d2"))
        self.assertEqual((body.text, body.units, body.seams), ("aQRf", (A, B, C), ()))
        closed = body.pieces[0].closed_seams
        self.assertEqual([(s.seam_id, s.left_original_text, s.right_original_text) for s in closed], [("S1", "ab-", "cd\u2010"), ("S2", "abcd\u2010", "ef")])

    def test_rejoin_keeps_seam_identity_and_first_record(self) -> None:
        body = of(A, "ab-").join(of(B, "cd"), "S1", JOIN_AS_IS)
        self.assertIs(body.rejoin("S1", JOIN_AS_IS), body)
        spaced = body.rejoin("S1", JOIN_ADD_SPACE)
        (seam,) = spaced.seams
        self.assertEqual((spaced.text, seam.seam_id, seam.first_join_mode, seam.left_original_text), ("ab- cd", "S1", JOIN_AS_IS, "ab-"))
        self.assertEqual(spaced.rejoin("S1", JOIN_AS_IS), body)  # 改回去，写法和原先一样
        # 先改字再改接去连字符：摘的是现在的那个字和它的字源，原来的字不动
        changed = edit(body, "b-", "b\u2010", rev("p1", "d1")).rejoin("S1", JOIN_REMOVE_HYPHEN)
        (seam,) = changed.seams
        self.assertEqual((changed.text, seam.removed, seam.left_original_text), ("abcd", TextRun("\u2010", rev("p1", "d1")), "ab-"))
        self.assertEqual(changed.split("S1")[0].text, "ab\u2010")
        # 首次去连字符、改成别的接法、字换掉、再接回不去连字符的接法，原文记录不变
        joined = edit(of(A, "ab-").join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN).rejoin("S1", JOIN_AS_IS), "b-", "bZ", rev("p1", "d2"))
        self.assertEqual((joined.text, joined.seams[0].left_original_text), ("abZcd", "ab-"))
        self.refused("no_hyphen", lambda: joined.rejoin("S1", JOIN_REMOVE_HYPHEN))

    def test_renumber_changes_only_the_marker(self) -> None:
        body = of(A, "hi [[注:3]] lan-").join(of(B, "terns【此处识别不清晰】"), "S1", JOIN_REMOVE_HYPHEN)
        renumbered = body.renumber(3, 10, "[[注:U0009]]")
        self.assertEqual(renumbered.text, "hi [[注:U0009]] lanterns【此处识别不清晰】")
        start = renumbered.text.index("【")
        renumbered = renumbered.renumber(start, len(renumbered.text), "[[缺:G0001]]")
        self.assertEqual(
            renumbered.split("S1"),
            (of(A, "hi [[注:U0009]] lan-"), of(B, "terns[[缺:G0001]]")),
        )

    def test_insert_join_renumber_edit_store_rejoin_split(self) -> None:
        inserted = SegmentBody.from_review("see [[注:1]] lan-", rev("p2", "ins"))
        body = of(A, "A ").join(inserted, "S1", JOIN_AS_IS).join(of(C, "terns"), "S2", JOIN_REMOVE_HYPHEN)
        body = body.renumber(6, 13, "[[注:U0002]]")
        body = edit(body, "see", "Seen", rev("p2", "d1"))
        body = SegmentBody.from_content(json.loads(json.dumps(segment_content(body))))
        body = body.rejoin("S2", JOIN_ADD_SPACE).rejoin("S2", JOIN_REMOVE_HYPHEN)
        self.assertEqual(body.text, "A Seen [[注:U0002]] lanterns")
        first, second, third = split_all(body, ("S2", "S1"))
        self.assertEqual((first.text, second.text, third.text), ("A ", "Seen [[注:U0002]] lan-", "terns"))
        self.assertEqual(second.pages(), ("p2",))
        self.assertEqual(second.spans()[0], (0, 4, rev("p2", "d1")))


class TestReviseRange(Base):
    """引文整条换掉时，只动实际改了的地方。"""

    def test_narrow_change(self) -> None:
        cases = {
            ("abcd", "abcd"): None,
            ("abcd", "abXd"): (2, 3, "X"),
            ("aa", "a"): (0, 2, "a"),  # 删的是哪一个说不清
            ("abcd", "abXcd"): (2, 2, "X"),  # 唯一定位的纯添字
            ("aa", "aaa"): (0, 2, "aaa"),
            ("x[[注:3]]y", "x[[注:4]]y"): (1, 8, "[[注:4]]"),  # 记号是一个单位
        }
        for (quote, new), want in cases.items():
            with self.subTest((quote, new)):
                self.assertEqual(narrow_change(quote, new), want)
        # 穷举短串，和“全部落点取并集”的笨办法一样
        words = ["".join(w) for n in range(1, 5) for w in itertools.product("ab", repeat=n)]
        for quote in words:
            for new in ["", *words]:
                self.assertEqual(narrow_change(quote, new), brute_narrow(quote, new), (quote, new))

    def test_revise_closes_a_seam_only_when_the_change_needs_it(self) -> None:
        source = rev("p1", "d1")
        body = of(A, "ab").join(of(B, "cd"), "S1", JOIN_AS_IS)
        changed = body.revise(0, 4, "abXd", source)
        self.assertEqual((changed.text, [p.text for p in changed.pieces]), ("abXd", ["ab", "Xd"]))
        self.assertEqual(changed.spans()[0], (0, 2, TextSource.from_block(A)))
        self.assertIs(body.revise(0, 4, "abcd", source), body)
        # 重复字：删哪个说不清，按跨缝办
        twins = of(A, "a").join(of(B, "a"), "S1", JOIN_AS_IS).revise(0, 2, "a", source)
        self.assertEqual((twins.text, twins.seams), ("a", ()))
        # 纯添字恰落缝上：引文跨缝就整条改，引文在一侧就跟那一侧
        self.assertEqual(body.revise(1, 3, "bZc", source).seams, ())
        for start, end, new, want in ((0, 2, "abZ", ["abZ", "cd"]), (2, 4, "Zcd", ["ab", "Zcd"])):
            with self.subTest(new):
                self.assertEqual([p.text for p in body.revise(start, end, new, source).pieces], want)
        hollow = of(A, "ab").join(of(B, "x"), "S1", JOIN_AS_IS).join(of(C, "cd"), "S2", JOIN_AS_IS).replace(2, 3, "", source)
        self.assertEqual([p.text for p in hollow.revise(0, 2, "abZ", source).pieces], ["abZ", "", "cd"])
        self.assertEqual(hollow.revise(0, 4, "abZcd", source).seams, ())
        # 落在缝上但只有一截能定位的照添
        spaced = of(A, "ab").join(of(B, "cd"), "S1", JOIN_ADD_SPACE).revise(0, 5, "ab Zcd", source)
        self.assertEqual([p.text for p in spaced.pieces], ["ab", "Zcd"])


def _old_shape(world: World, mode: str, shape: str):
    """旧矩阵里的一截：i 复看插入；一块或两块照录，每块“留”或整块换掉“换”。两块的用真的跨缝历史造。"""

    def one(page: str):
        return world.fresh("b", page, f"w{world.count}-")

    def replaced(body, model, start, end):
        name = world.name("d", "p9")
        return body.replace(start, end, f"R{name}-", world.source(name)), model.replace(start, end, f"R{name}-", name)

    if shape == "i":
        return world.fresh("i", "p5", f"n{world.count}-")
    body, model = one("p1")
    if len(shape) == 1:
        return replaced(body, model, 0, len(body.text)) if shape == "换" else (body, model)
    right, right_model = one("p2")
    size, seam_id = len(body.text), f"X{world.count}"
    body, model = body.join(right, seam_id, JOIN_ADD_SPACE), model.join(right_model, seam_id, JOIN_ADD_SPACE)
    name = world.name("d", "p9")
    body = body.replace(size, size + 1, "", world.source(name))
    model = model.replace(size, size + 1, "", name)
    if shape[1] == "换":
        body, model = replaced(body, model, size, len(body.text))
    if shape[0] == "换":
        body, model = replaced(body, model, 0, size)
    return body, model


class TestMatrixAndHistories(unittest.TestCase):
    def test_every_old_shape_splits_at_every_seam(self) -> None:
        """两截、三截，每截七种旧形状（含全插入），每道缝、四种接法（一组里各缝同法）。"""
        shapes = ("i", "留", "换", "留留", "留换", "换留", "换换")
        splits = 0
        for count in (2, 3):
            for combo in itertools.product(shapes, repeat=count):
                for mode in SEAM_JOIN_MODES:
                    world = World()
                    body, model = _old_shape(world, mode, combo[0])
                    for k, shape in enumerate(combo[1:], start=1):
                        right, right_model = _old_shape(world, mode, shape)
                        body = body.join(right, f"S{k}", mode)
                        model = model.join(right_model, f"S{k}", mode)
                    for seam in body.seams:
                        for part, want in zip(body.split(seam.seam_id), model.split(seam.seam_id), strict=True):
                            check(self, world, part, want, stored=False)
                        splits += 1
                    check(self, world, body, model, stored=combo[0] == "换换")
        self.assertEqual(splits, 2940)

    def test_mixed_modes_split_in_any_order(self) -> None:
        for modes in itertools.product(SEAM_JOIN_MODES, repeat=3):
            world = World()
            parts = [world.fresh(kind, page, text) for kind, page, text in (("b", "p1", "a-"), ("i", "p2", "b\u2010"), ("b", "p3", "c-"), ("i", "p4", "d"))]
            body, model = parts[0]
            for k, mode in enumerate(modes, start=1):
                body, model = body.join(parts[k][0], f"S{k}", mode), model.join(parts[k][1], f"S{k}", mode)
            for order in itertools.permutations(("S1", "S2", "S3")):
                got = split_all(body, order)
                self.assertEqual(got, [b for b, _ in parts], (modes, order))
            for part, want in zip(got, model_split_all(model, order), strict=True):
                check(self, world, part, want, stored=False)

    def test_random_histories(self) -> None:
        """随机造、接、改、缩范围、换号、改接、拆；每步核结果或拒绝原因。更多种子见 scripts/explore_segment_body.py。"""
        tally: dict = {}
        for index in range(1200):
            run_history(self, 20261222, index, tally)
        for op in ("join", "replace", "revise", "renumber", "rejoin", "split"):
            self.assertGreater(tally.get(op, 0), 150, (op, tally))
            self.assertGreater(tally.get(f"{op}:拒", 0), 20, (op, tally))


class TestRealSeams(unittest.TestCase):
    def test_three_seams_of_the_five_pages(self) -> None:
        """五页材料里真有的三道缝：接起来读得通，拆开和照录一字不差。预期取自事先手写的底本预期。"""
        fixtures = REPO_ROOT / "tests" / "fixtures"
        draft = json.loads((fixtures / "work_order_d" / "draft_expectation.json").read_text(encoding="utf-8"))
        phrases = {"S001": "expectations of what", "S002": "wilderness in which Ismael", "S003": "Jerom, Le Clerc"}
        self.assertEqual([s["seam_id"] for s in draft["seams"]], list(phrases))
        for seam in draft["seams"]:
            with self.subTest(seam["seam_id"]):
                halves = []
                for side in ("prev", "next"):
                    page, label = seam[f"{side}_page"], seam[f"{side}_label"]
                    raw = json.loads((fixtures / "work_order_c" / "good" / f"transcribe_{page}.json").read_text(encoding="utf-8"))
                    (text,) = [b["text"] for b in raw["blocks"] if b["label"] == label]
                    halves.append(of(block(label, page), text))
                body = halves[0].join(halves[1], seam["seam_id"], seam["join_mode"])
                self.assertIn(phrases[seam["seam_id"]], body.text)
                self.assertEqual(body.split(seam["seam_id"]), tuple(halves))


def closed_hyphen_moved_right() -> dict:
    """A 的 ab- 去连字符接 B，跨缝改字合上 S1，另接 C；再把合缝摘下的连字符改记成右边 B 或第三块 C。"""
    body = of(A, "ab-").join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN)
    body = edit(body, "bc", "Q", rev("p1", "d1")).join(of(C, "ef"), "S2", JOIN_AS_IS)
    content = segment_content(body)
    bad = {}
    for name, unit in (("右侧块", B), ("第三块", C)):
        spoiled = copy.deepcopy(content)
        spoiled["pieces"][0]["origin"][1]["closed_seam"]["removed"].update(page_id=unit.page_id, block_label=unit.label)
        bad[name] = spoiled
    return bad


class TestBadContent(Base):
    def test_registry_rejects_every_contradiction(self) -> None:
        good = segment_content(edit(three(), "bc", "Q", rev("p1", "d1")).join(of(block("d", "p4"), "gh"), "S3", JOIN_ADD_SPACE))
        PROGRAM_ARTIFACT_REGISTRY.validate("segment", good)
        figure = segment_content(of(A, ""), role="图", figure_page_id="p1", figure_box=[0.1, 0.1, 0.5, 0.5])
        PROGRAM_ARTIFACT_REGISTRY.validate("segment", figure)
        origin = lambda c: c["pieces"][0]["origin"]
        run = lambda c: c["pieces"][0]["runs"][0]
        cases = {
            "整段文字对不上": lambda c: c.update(text="别的字"),
            "少一截": lambda c: c["pieces"].pop(),
            "少一道缝": lambda c: c["seam_joins"].pop(),
            "一截没有单元": lambda c: c["pieces"][1].update(origin=[]),
            "字源不在本截": lambda c: run(c).update(block_label="b9"),
            "字源是别截的单元": lambda c: run(c).update(page_id="p3", block_label="c"),
            "单元先后和字相反": lambda c: c["pieces"][0].update(
                origin=[{**origin(c)[1], "closed_seam": None}, {**origin(c)[0], "closed_seam": origin(c)[1]["closed_seam"]}]
            ),
            "单元重复": lambda c: c["pieces"][1]["origin"][0]["unit"].update(page_id="p1", label="a"),
            "链头带缝": lambda c: origin(c)[0].update(closed_seam=origin(c)[1]["closed_seam"]),
            "链中缺缝": lambda c: origin(c)[1].update(closed_seam=None),
            "空的一串字": lambda c: c["pieces"][0]["runs"].insert(0, {**run(c), "text": ""}),
            "摘下的连字符丢了": lambda c: c["seam_joins"][0].update(removed=None),
            "摘下的不是连字符": lambda c: c["seam_joins"][0]["removed"].update(text="x"),
            "开缝摘字记在右边": lambda c: c["seam_joins"][0]["removed"].update(page_id="p3", block_label="c"),
            "没去连字符却存着": lambda c: c["seam_joins"][0].update(join_mode=JOIN_AS_IS),
            "首次去连字符但原文没有": lambda c: c["seam_joins"][0].update(left_original_text="abcd"),
            "首次接法和现在相同还另写": lambda c: c["seam_joins"][0].update(first_join_mode=JOIN_REMOVE_HYPHEN),
            "首次接法不认识": lambda c: c["seam_joins"][0].update(first_join_mode="不接"),
            "接法不认识": lambda c: c["seam_joins"][0].update(join_mode="不接"),
            "缝号重了": lambda c: origin(c)[1]["closed_seam"].update(seam_id="S2"),
            "缝号为空": lambda c: c["seam_joins"][0].update(seam_id=" "),
            "缝多一个字段": lambda c: c["seam_joins"][0].update(note="x"),
            "缝少一个字段": lambda c: c["seam_joins"][0].pop("removed"),
            "旧格式的截": lambda c: c["pieces"].__setitem__(0, {"blocks": [], "runs": [], "closed_seams": []}),
            "截里带旧字段": lambda c: c["pieces"][0].update(blocks=[]),
            "单元种类不认识": lambda c: origin(c)[0]["unit"].update(unit_kind="block"),
            "照录单元混进插入字段": lambda c: origin(c)[0]["unit"].update(decision_id="x"),
            "照录版本不是整数": lambda c: origin(c)[0]["unit"].update(transcribe_version_id="1"),
            "版本是布尔值": lambda c: run(c).update(transcribe_version_id=True),
            "复看字源假造照录块": lambda c: next(r for r in c["pieces"][0]["runs"] if r["decision_id"]).update(block_label="a"),
            "另存来源块清单": lambda c: c.update(source_blocks=[]),
            "另存来源区间": lambda c: c.update(source_spans=[]),
            "另存页单": lambda c: c.update(pages=["p1"]),
            "段号为空": lambda c: c.update(segment_id=""),
            "略过的块作段": lambda c: c.update(role="略过"),
            "归属不是列表": lambda c: c.update(belongs_to="U2"),
            "归属指自己": lambda c: c.update(belongs_to=["U1"]),
            "来源段重复": lambda c: c.update(derived_from=["U2", "U2"]),
            "注号不是字符串": lambda c: c.update(note_no=None),
            "退役不是布尔值": lambda c: c.update(retired=0),
            "正文段带图框": lambda c: c.update(figure_page_id="p1", figure_box=[0.1, 0.1, 0.5, 0.5]),
        }
        for name, spoil in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(good)
                spoil(bad)
                with self.assertRaises(ValueError):
                    PROGRAM_ARTIFACT_REGISTRY.validate("segment", bad)
        for stale in ("source_blocks", "source_spans", "pages"):
            with self.subTest("直接解码也不丢旧字段 " + stale), self.assertRaises(SegmentRefused):
                SegmentBody.from_content({**good, stale: []})
        # 复看插入的字和摘字只能在它自己那一截；改字结论另说
        inserted = SegmentBody.from_review("b", rev("p2", "ins"))
        open_seam = segment_content(of(A, "a-").join(inserted, "S1", JOIN_REMOVE_HYPHEN))
        closed_seam = segment_content(
            edit(of(A, "a-").join(of(B, "cd"), "S1", JOIN_REMOVE_HYPHEN), "ac", "X", rev("p1", "d1")).join(inserted, "S2", JOIN_AS_IS)
        )
        fused = segment_content(edit(of(A, "a-").join(inserted, "S1", JOIN_REMOVE_HYPHEN), "ab", "X", rev("p1", "d1")))
        fused["pieces"][0]["origin"][1]["closed_seam"]["removed"].update(
            {k: v for k, v in inserted.pieces[0].runs[0].to_dict().items() if k != "text"}
        )
        with self.subTest("合缝右边同链的插入给摘字作证"), self.assertRaisesRegex(SegmentRefused, "右边"):
            SegmentBody.from_content(fused)
        as_text = copy.deepcopy(open_seam)
        as_text["pieces"][0]["runs"][0].update(open_seam["pieces"][1]["runs"][0], text="a")
        for name, content, seam in (
            ("开缝摘字记到右截的插入", open_seam, lambda c: c["seam_joins"][0]),
            ("合缝摘字记到右截的插入", closed_seam, lambda c: c["pieces"][0]["origin"][1]["closed_seam"]),
            ("现字记到右截的插入", as_text, None),
        ):
            with self.subTest(name), self.assertRaises(SegmentRefused):
                bad = copy.deepcopy(content)
                if seam:
                    seam(bad)["removed"].update({k: v for k, v in bad["pieces"][-1]["runs"][0].items() if k != "text"})
                SegmentBody.from_content(bad)
        for name, extra in {
            "缺图框": {"figure_box": None},
            "图框反了": {"figure_box": [0.8, 0.1, 0.2, 0.5]},
            "缺图页": {"figure_page_id": None},
            "图指到别页": {"figure_page_id": "p8"},
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                PROGRAM_ARTIFACT_REGISTRY.validate("segment", {**figure, **extra})
        for name, bad in closed_hyphen_moved_right().items():
            with self.subTest("合缝摘字指到" + name):
                with self.assertRaisesRegex(ValueError, "右边|没有它"):
                    SegmentBody.from_content(bad)
                with self.assertRaisesRegex(ValueError, "右边|没有它"):
                    PROGRAM_ARTIFACT_REGISTRY.validate("segment", bad)

    def test_direct_construction_is_held_to_the_same_rules(self) -> None:
        a = TextSource.from_block(A)
        hyphen = TextRun("-", TextSource.from_block(B))
        closed = Seam("S1", JOIN_REMOVE_HYPHEN, "ab-", "cd", hyphen)
        cases = {
            "字源不在本截": lambda: Piece((Link(B),), (TextRun("ab", a),)),
            "合缝摘字指右边": lambda: Piece((Link(A), Link(B, closed)), ()),
            "链头带缝": lambda: Piece((Link(A, closed),), ()),
            "链里不是单元": lambda: Piece((Link("p1"),), ()),
            "没有单元": lambda: Piece((), ()),
            "两截无缝": lambda: SegmentBody((Piece((Link(A),)), Piece((Link(B),)))),
            "截不是截": lambda: SegmentBody((None,)),
            "摘下的不是连字符": lambda: Seam("S1", JOIN_REMOVE_HYPHEN, "ab-", "cd", TextRun("x", a)),
            "字源两种混写": lambda: TextSource("review_decision", "p2", 1, "b1", "dec_1", 2),
            "字源版本是布尔值": lambda: TextSource.from_decision("p2", "d", True),
            "照录块版本不是整数": lambda: of(A.__class__("p1", "1", "a"), ""),
            "插入的字是 None": lambda: SegmentBody.from_review(None, rev("p1", "d")),
            "插入的字源是照录": lambda: SegmentBody.from_review("x", a),
        }
        for name, build in cases.items():
            with self.subTest(name), self.assertRaises(SegmentRefused):
                build()


class TestStoredForm(Base):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("segment_body_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def _book(self) -> BookStore:
        return BookStore.create_book(
            self.tmp_root / "book", book_id="body_book", title="段正文测试书", selected_connector_name="fake_main",
            selected_model="m1", budget_limit_micros=1_000_000,
        )

    def test_save_reopen_and_keep_splitting(self) -> None:
        body = edit(three(), "cd", "", rev("p2", "d1"))
        store = self._book()
        try:
            for seam_id, side in (("S2", 0), ("S1", 1)):
                store.save_program_artifact(artifact_kind="segment", artifact_id="U1", content=segment_content(body))
                store.close()
                store = BookStore.open_book(self.tmp_root / "book")
                read = SegmentBody.from_content(store.get_adopted_artifact("U1", artifact_kind="segment").content)
                self.assertEqual(read, body)
                body = read.split(seam_id)[side]
            self.assertEqual(body, of(B, "\u2010"))
        finally:
            store.close()

    def test_adopted_pointer_must_name_its_own_sound_version(self) -> None:
        """指针指到别的成果、指到不存在的版本：读当前、批取、导出、记依据都报错，不让段悄悄消失。坏版不许设为当前。"""
        store = self._book()
        try:
            store.save_program_artifact(artifact_kind="segment", artifact_id="U1", content=segment_content(of(A, "ab")))
            other = store.save_program_artifact(artifact_kind="segment_order", artifact_id="X", content={"segment_ids": ["U1"]})
            insert = (
                "INSERT INTO artifact_versions (artifact_id, artifact_kind, version_no, content_json, "
                "source_order_id, source_attempt_id, basis_versions_json, created_at) "
                "VALUES ('U1', 'segment', 2, '{}', NULL, NULL, '{}', 0)"
            )
            with self.assertRaises(StoredSegmentError), store.immediate_transaction() as conn:
                bad = conn.execute(insert).lastrowid
                store.set_adopted_version_in_tx(conn, artifact_id="U1", artifact_kind="segment", version_id=bad, reason="t")

            def basis():
                with store.immediate_transaction() as conn:
                    return store.snapshot_basis_versions(conn)

            reads = {
                "当前版": lambda: store.get_adopted_artifact("U1", artifact_kind="segment"),
                "不指种类": lambda: store.get_adopted_artifact("U1"),
                "批量当前": lambda: store.list_adopted_artifacts(artifact_kind="segment"),
                "全部种类": store.list_adopted_artifacts,
                "按键批量": store.list_adopted_artifacts_by_key,
                "导出": store.export_canonical_snapshot,
                "记依据": basis,
            }
            store.conn.execute("PRAGMA foreign_keys = OFF")
            for target in (other, 9999):
                with store.immediate_transaction() as conn:
                    conn.execute("UPDATE adopted_versions SET version_id = ? WHERE artifact_id = 'U1'", (target,))
                for name, read in reads.items():
                    with self.subTest((name, target)), self.assertRaisesRegex(AdoptedPointerError, f"'U1'.*版本号 {target}"):
                        read()
        finally:
            store.close()

    def test_every_read_entry_refuses_a_bad_stored_segment(self) -> None:
        """坏件只能绕过程序写进库；每个取段的入口都报对象和版本，不修、不改库。写的两个入口都拦。"""
        store = self._book()
        try:
            good = segment_content(of(A, "ab"))
            store.save_program_artifact(artifact_kind="segment", artifact_id="U1", content=good)
            bad = closed_hyphen_moved_right()["第三块"]
            for save in (store.save_program_artifact, store.save_and_adopt_artifact):
                for content in (bad, {**good, "segment_id": "U2"}, {"text": "ab"}):
                    with self.assertRaises(ValueError):
                        save(artifact_kind="segment", artifact_id="U1", content=content)
            with self.assertRaises(ValueError), store.immediate_transaction() as conn:
                store.append_artifact_version_in_tx(conn, artifact_id="U1", artifact_kind="segment", content=bad)
            with store.immediate_transaction() as conn:
                cursor = conn.execute(
                    "INSERT INTO artifact_versions (artifact_id, artifact_kind, version_no, content_json, "
                    "source_order_id, source_attempt_id, basis_versions_json, created_at) "
                    "VALUES ('U1', 'segment', 2, ?, NULL, NULL, '{}', 0)",
                    (json.dumps(bad),),
                )
                version = cursor.lastrowid
                conn.execute("UPDATE adopted_versions SET version_id = ? WHERE artifact_id = 'U1'", (version,))
            rows = lambda: [tuple(r) for r in store.conn.execute("SELECT * FROM artifact_versions")]
            before = rows()
            reads = {
                "当前版": lambda: store.get_adopted_artifact("U1", artifact_kind="segment"),
                "不指种类": lambda: store.get_adopted_artifact("U1"),
                "指定版": lambda: store.get_artifact_by_version_id(version),
                "批量当前": lambda: store.list_adopted_artifacts(artifact_kind="segment"),
                "按键批量": store.list_adopted_artifacts_by_key,
                "全部版本": lambda: store.list_artifact_versions("U1", artifact_kind="segment"),
                "导出": store.export_canonical_snapshot,
            }
            for name, read in reads.items():
                with self.subTest(name), self.assertRaisesRegex(StoredSegmentError, f"'U1' 版本号 {version}"):
                    read()
            self.assertEqual(rows(), before)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
