"""段正文的对照模型和随机经历（给 test_segment_body.py 和 scripts/explore_segment_body.py 用）。

模型只有三张平铺的单子：原始单元的名字、相邻单元之间的缝（开着或合上）、每个开截的字。
接、拆、改都是对单子切片拼接，预期不从被测对象的任何属性反推。
"""

from __future__ import annotations

import json
import random

from xinyiju.models import BlockSourceRef
from xinyiju.registry import PROGRAM_ARTIFACT_REGISTRY
from xinyiju.segment_body import (
    JOIN_ADD_SPACE,
    JOIN_AS_IS,
    JOIN_NEW_LINE,
    JOIN_REMOVE_HYPHEN,
    SEAM_JOIN_MODES,
    InsertUnit,
    SegmentBody,
    SegmentRefused,
    TextSource,
    narrow_change,
)

HYPHENS = "-\u2010\u2011\u00ad\u2e17"
MARKERS = ("[[注:3]]", "[[注:U0009]]", "[[缺:G1]]", "【此处识别不清晰】")


GAP_TEXT = "【此处识别不清晰】"


def marker_at(text: str, at: int) -> str | None:
    """从 at 起是不是一个完整记号：逐字扫，不借被测程序的写法。"""
    if text.startswith(GAP_TEXT, at):
        return GAP_TEXT
    if not (text.startswith("[[注:", at) or text.startswith("[[缺:", at)):
        return None
    end = at + 4
    while end < len(text) and text[end] not in "[]":
        end += 1
    return text[at : end + 2] if end > at + 4 and text.startswith("]]", end) else None


def marker_kind(text: str) -> str | None:
    """完整且不空白的记号分三类：note 注号、gap 已发号缺口、unnumbered 未发号缺口。"""
    if text == GAP_TEXT:
        return "unnumbered"
    if marker_at(text, 0) != text or not text[4:-2].strip():
        return None
    return "note" if text.startswith("[[注:") else "gap"


def block(name: str, page: str) -> BlockSourceRef:
    return BlockSourceRef(page, 1, name)


def rev(page: str, decision: str) -> TextSource:
    return TextSource.from_decision(page, decision, 1)


def segment_content(body: SegmentBody, segment_id: str = "U1", **extra) -> dict:
    return {
        "segment_id": segment_id,
        "role": "正文",
        **body.to_content(),
        "belongs_to": [],
        "note_no": "",
        "retired": False,
        "derived_from": [],
        **extra,
    }


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class World:
    """名字到原始单元、字源、页号的对照。名字以 b 开头的是照录块，i 是复看插入，d 是改字结论。"""

    def __init__(self) -> None:
        self.page: dict[str, str] = {}
        self.count = 0

    def name(self, kind: str, page: str) -> str:
        self.count += 1
        name = f"{kind}{self.count}"
        self.page[name] = page
        return name

    def unit(self, name: str):
        if name.startswith("b"):
            return block(name, self.page[name])
        return InsertUnit(self.page[name], name, 1)

    def source(self, name: str) -> TextSource:
        if name.startswith("b"):
            return TextSource.from_block(block(name, self.page[name]))
        return rev(self.page[name], name)

    def fresh(self, kind: str, page: str, text: str) -> tuple[SegmentBody, "Model"]:
        name = self.name(kind, page)
        model = Model([name], [], [[(c, name) for c in text]])
        if kind == "b":
            return SegmentBody.from_block(block(name, page), text), model
        return SegmentBody.from_review(text, rev(page, name)), model


class Model:
    def __init__(self, units: list, gaps: list, chars: list) -> None:
        self.units, self.gaps, self.chars = units, gaps, chars

    # --- 看 ---

    def opens(self) -> list[int]:
        return [i for i, g in enumerate(self.gaps) if g["open"]]

    def glue(self, k: int) -> str:
        return {JOIN_ADD_SPACE: " ", JOIN_NEW_LINE: "\n"}.get(self.gaps[self.opens()[k]]["mode"], "")

    def cells(self) -> list:
        out: list = []
        for k, piece in enumerate(self.chars):
            if k:
                out += [(c, None) for c in self.glue(k - 1)]
            out += piece
        return out

    def text(self) -> str:
        return "".join(c for c, _ in self.cells())

    def ranges(self) -> list:
        out, pos = [], 0
        for k, piece in enumerate(self.chars):
            if k:
                pos += len(self.glue(k - 1))
            out.append((pos, pos + len(piece)))
            pos += len(piece)
        return out

    def marker_spans(self) -> list:
        text = self.text()
        return [(at, at + len(m)) for at in range(len(text)) if (m := marker_at(text, at))]

    def _check_range(self, start: int, end: int) -> None:
        if not 0 <= start < end <= len(self.text()):
            raise Refused("bad_range")
        if any(a < start < b or a < end < b for a, b in self.marker_spans()):
            raise Refused("cuts_marker")

    # --- 做 ---

    def join(self, right: "Model", seam_id: str, mode: str) -> "Model":
        chars = [list(p) for p in self.chars]
        removed = None
        if mode == JOIN_REMOVE_HYPHEN:
            if not chars[-1] or chars[-1][-1][0] not in HYPHENS:
                raise Refused("no_hyphen")
            removed = chars[-1].pop()
        gap = {"id": seam_id, "open": True, "mode": mode, "first": mode, "lo": self.text(), "ro": right.text(), "hy": removed}
        gaps = self.gaps + [gap] + right.gaps
        if len({g["id"] for g in gaps}) != len(gaps):
            raise Refused("duplicate_seam")
        units = self.units + right.units
        if len(set(units)) != len(units):
            raise Refused("duplicate_source")
        return Model(units, gaps, chars + [list(p) for p in right.chars])

    def _open(self, seam_id: str) -> tuple[int, int]:
        for k, i in enumerate(self.opens()):
            if self.gaps[i]["id"] == seam_id:
                return k, i
        raise Refused("closed_seam" if any(g["id"] == seam_id for g in self.gaps) else "unknown_seam")

    def split(self, seam_id: str) -> tuple["Model", "Model"]:
        k, i = self._open(seam_id)
        removed = self.gaps[i]["hy"]
        left = self.chars[:k] + [self.chars[k] + ([removed] if removed else [])]
        return (
            Model(self.units[: i + 1], self.gaps[:i], left),
            Model(self.units[i + 1 :], self.gaps[i + 1 :], self.chars[k + 1 :]),
        )

    def rejoin(self, seam_id: str, mode: str) -> "Model":
        k, i = self._open(seam_id)
        gap = self.gaps[i]
        if mode == gap["mode"]:
            return self
        piece = self.chars[k] + ([gap["hy"]] if gap["hy"] else [])
        removed = None
        if mode == JOIN_REMOVE_HYPHEN:
            if not piece or piece[-1][0] not in HYPHENS:
                raise Refused("no_hyphen")
            removed = piece.pop()
        gaps = self.gaps[:i] + [{**gap, "mode": mode, "hy": removed}] + self.gaps[i + 1 :]
        return Model(self.units, gaps, self.chars[:k] + [piece] + self.chars[k + 1 :])

    def replace(self, start: int, end: int, new: str, source: str) -> "Model":
        self._check_range(start, end)
        ranges, opens = self.ranges(), self.opens()
        hit = [k for k in range(len(opens)) if start < ranges[k + 1][0] and end > ranges[k][1]]
        first = hit[0] if hit else next(k for k, (a, b) in enumerate(ranges) if a <= start and end <= b)
        last = hit[-1] + 1 if hit else first
        before = [cell for k in range(first, last + 1) for j, cell in enumerate(self.chars[k]) if ranges[k][0] + j < start]
        after = [cell for k in range(first, last + 1) for j, cell in enumerate(self.chars[k]) if ranges[k][0] + j >= end]
        merged = before + [(c, source) for c in new] + after
        closed = {opens[k] for k in hit}
        gaps = [{**g, "open": False} if i in closed else g for i, g in enumerate(self.gaps)]
        return Model(self.units, gaps, self.chars[:first] + [merged] + self.chars[last + 1 :])

    def insert(self, k: int, offset: int, new: str, source: str) -> "Model":
        piece = self.chars[k]
        piece = piece[:offset] + [(c, source) for c in new] + piece[offset:]
        return Model(self.units, self.gaps, self.chars[:k] + [piece] + self.chars[k + 1 :])

    def revise(self, start: int, end: int, replacement: str, source: str) -> "Model":
        self._check_range(start, end)
        change = brute_narrow(self.text()[start:end], replacement)
        if change is None:
            return self
        left, right, new = start + change[0], start + change[1], change[2]
        if left < right:
            return self.replace(left, right, new, source)
        ranges = self.ranges()
        here = [k for k, (a, b) in enumerate(ranges) if a <= left <= b]
        if len(here) != 1:
            here = [k for k, (a, b) in enumerate(ranges) if a <= start and end <= b]
            if not here:
                return self.replace(start, end, replacement, source)
        return self.insert(here[0], left - ranges[here[0]][0], new, source)

    def renumber(self, start: int, end: int, marker: str) -> "Model":
        self._check_range(start, end)
        old, new = marker_kind(self.text()[start:end]), marker_kind(marker)
        if old is None:
            raise Refused("not_a_marker")
        if new is None:
            raise Refused("bad_argument")
        if (old, new) not in (("note", "note"), ("unnumbered", "gap")):
            raise Refused("marker_kind")
        for k, (a, b) in enumerate(self.ranges()):
            if a <= start and end <= b:
                piece = self.chars[k]
                sources = {s for _, s in piece[start - a : end - a]}
                if len(sources) != 1:
                    raise Refused("mixed_source")
                (source,) = sources
                piece = piece[: start - a] + [(c, source) for c in marker] + piece[end - a :]
                return Model(self.units, self.gaps, self.chars[:k] + [piece] + self.chars[k + 1 :])
        raise Refused("crosses_seam")


def brute_narrow(old: str, new: str):
    """把所有“保留多长的前文和后文”都试一遍，取保留最多的那些落点的并集。"""
    if old == new:
        return None

    def units(text: str) -> list:
        out, at = [], 0
        while at < len(text):
            marker = marker_at(text, at) or text[at]
            out.append(marker)
            at += len(marker)
        return out

    a, b = units(old), units(new)
    shorter = min(len(a), len(b))
    fits = [
        (p, s)
        for p in range(shorter + 1)
        for s in range(shorter - p + 1)
        if a[:p] == b[:p] and a[len(a) - s :] == b[len(b) - s :]
    ]
    best = max(p + s for p, s in fits)
    cands = [(p, s) for p, s in fits if p + s == best]
    first = min(p for p, _ in cands)
    last = max(len(a) - s for _, s in cands)
    return len("".join(a[:first])), len("".join(a[:last])), "".join(b[first : len(b) - (len(a) - last)])


def check(case, world: World, body: SegmentBody, model: Model, *, stored: bool = True) -> None:
    """逐项按次序比：字、逐字字源、单元、开缝和合缝、每道缝记着的东西、页序；再存取一遍。"""
    eq = case.assertEqual
    eq(body.text, model.text())
    at, sources = 0, []
    for start, end, src in body.spans():  # 区间首尾相接、非空、末端等于字数，逐字展开才能代表位置
        eq((start, end > start), (at, True))
        at, sources = end, sources + [src] * (end - start)
    eq(at, len(model.text()))
    eq(sources, [None if n is None else world.source(n) for _, n in model.cells()])
    eq(list(body.units), [world.unit(n) for n in model.units])
    eq(["".join(c for c, _ in p) for p in model.chars], [p.text for p in body.pieces])
    seams, shape = [], []
    for k, piece in enumerate(body.pieces):
        shape += [False] * len(piece.closed_seams)
        seams += list(piece.closed_seams)
        if k < len(body.seams):
            shape.append(True)
            seams.append(body.seams[k])
    eq(shape, [g["open"] for g in model.gaps])
    for seam, gap in zip(seams, model.gaps, strict=True):
        removed = None if seam.removed is None else (seam.removed.text, seam.removed.source)
        want = None if gap["hy"] is None else (gap["hy"][0], world.source(gap["hy"][1]))
        eq(
            (seam.seam_id, seam.join_mode, seam.first_join_mode or seam.join_mode, seam.left_original_text, seam.right_original_text, removed),
            (gap["id"], gap["mode"], gap["first"], gap["lo"], gap["ro"], want),
        )
    unit_pages = list(dict.fromkeys(world.page[n] for n in model.units))
    extra = {world.page[n] for p in model.chars for _, n in p} - set(unit_pages)
    if extra:
        with case.assertRaises(SegmentRefused):
            body.pages()
    else:
        eq(list(body.pages()), unit_pages)
    order = sorted(set(world.page.values()))
    eq(list(body.pages(order)), [p for p in order if p in set(unit_pages) | extra])
    if stored:
        content = json.loads(json.dumps(segment_content(body), ensure_ascii=False))
        PROGRAM_ARTIFACT_REGISTRY.validate("segment", content)
        eq(SegmentBody.from_content(content), body)


def split_all(body: SegmentBody, order) -> list:
    parts = [body]
    for seam_id in order:
        i = next(i for i, p in enumerate(parts) if any(s.seam_id == seam_id for s in p.seams))
        parts[i : i + 1] = parts[i].split(seam_id)
    return parts


def model_split_all(model: Model, order) -> list:
    parts = [model]
    for seam_id in order:
        i = next(i for i, p in enumerate(parts) if any(g["open"] and g["id"] == seam_id for g in p.gaps))
        parts[i : i + 1] = parts[i].split(seam_id)
    return parts


# --- 随机经历 ---


def _random_text(rng: random.Random, low: int) -> str:
    parts = [rng.choice(["a", "a", "b", "c", " ", *MARKERS]) for _ in range(rng.randint(low, 3))]
    return "".join(parts) + rng.choice(["", "", *HYPHENS[:2]])


OPS = ("join", "join", "replace", "revise", "renumber", "rejoin", "split")


def run_history(case, seed: int, index: int, tally: dict) -> None:
    """一条随机经历。每一步核结果或拒绝原因和原段不变；失败时报种子、第几条和到出错为止的操作。"""
    rng = random.Random(f"{seed}-{index}")
    world, trail = World(), []
    try:
        pool = []
        for _ in range(rng.randint(2, 5)):
            kind, page = rng.choice("bbi"), f"p{rng.randint(1, 4)}"
            text = _random_text(rng, 0)
            trail.append(("fresh", kind, page, text))
            pool.append(world.fresh(kind, page, text))
        everything = sorted(n for _, m in pool for n in m.units)
        for _ in range(rng.randint(4, 14)):
            _step(case, rng, world, pool, trail, tally)
        # 不论经过什么，全部段合起来每个单元正好一次
        case.assertEqual(sorted(u for b, _ in pool for u in map(str, b.units)), sorted(str(world.unit(n)) for n in everything))
        for body, model in pool:
            ids = [s.seam_id for s in body.seams]
            shuffled = rng.sample(ids, len(ids))
            got = split_all(body, ids)
            case.assertEqual(got, split_all(body, shuffled))
            for part, want in zip(got, model_split_all(model, ids), strict=True):
                check(case, world, part, want, stored=False)
    except Exception as exc:
        raise AssertionError(f"seed={seed} index={index} 操作前缀={trail!r}") from exc


def _step(case, rng: random.Random, world: World, pool: list, trail: list, tally: dict) -> None:
    op = rng.choice(OPS)
    i = rng.randrange(len(pool))
    body, model = pool[i]
    seam_ids = [g["id"] for g in model.gaps]
    length = len(model.text())
    start = rng.randrange(length) if length else 0
    end = rng.randint(start + 1, length) if length else 0
    other = None

    if op == "join":
        if len(pool) < 2:
            return
        other = rng.choice([x for x in range(len(pool)) if x != i])
        seam_id, mode = f"S{len(trail)}", rng.choice(SEAM_JOIN_MODES)
        args = (i, other, seam_id, mode)
        do_model = lambda: model.join(pool[other][1], seam_id, mode)
        do_body = lambda: body.join(pool[other][0], seam_id, mode)
    elif op in ("replace", "revise"):
        page = f"p{rng.randint(1, 4)}"
        name = world.name("d", page)
        new = _random_text(rng, 0)
        if op == "revise" and rng.random() < 0.6:  # 在引文上小改，逼出各种缩范围
            old = model.text()[start:end]
            at = rng.randint(0, len(old))
            new = old[:at] + rng.choice(["", "a", "b"]) + old[at + rng.choice([0, 1]) :]
        args = (i, start, end, new, name)
        do_model = lambda: getattr(model, op)(start, end, new, name)
        do_body = lambda: getattr(body, op)(start, end, new, world.source(name))
    elif op == "renumber":
        marks = model.marker_spans()
        if marks and rng.random() < 0.85:
            start, end = rng.choice(marks)
        kind = marker_kind(model.text()[start:end])
        fitting = {"note": MARKERS[:2], "unnumbered": MARKERS[2:3]}.get(kind)
        marker = rng.choice(fitting if fitting and rng.random() < 0.8 else [*MARKERS, "[[注: ]]"])
        args = (i, start, end, marker)
        do_model = lambda: model.renumber(start, end, marker)
        do_body = lambda: body.renumber(start, end, marker)
    else:
        seam_id = rng.choice(seam_ids) if seam_ids and rng.random() < 0.95 else "S_none"
        mode = rng.choice(SEAM_JOIN_MODES)
        args = (i, seam_id) if op == "split" else (i, seam_id, mode)
        do_model = (lambda: model.split(seam_id)) if op == "split" else (lambda: model.rejoin(seam_id, mode))
        do_body = (lambda: body.split(seam_id)) if op == "split" else (lambda: body.rejoin(seam_id, mode))

    trail.append((op, *args))
    before = body.to_content()
    try:
        want = do_model()
    except Refused as refused:
        with case.assertRaises(SegmentRefused) as caught:
            do_body()
        case.assertEqual(caught.exception.code, refused.code)
        case.assertEqual(body.to_content(), before)
        tally[f"{op}:拒"] = tally.get(f"{op}:拒", 0) + 1
        return
    got = do_body()
    case.assertEqual(body.to_content(), before)
    tally[op] = tally.get(op, 0) + 1
    if op == "split":
        pool[i : i + 1] = list(zip(got, want))
        for pair in pool[i : i + 2]:
            check(case, world, *pair)
        return
    pool[i] = (got, want)
    check(case, world, got, want)
    if op == "join":
        del pool[other]
