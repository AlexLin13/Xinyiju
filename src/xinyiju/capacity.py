"""长书装不装得下：照连接的真实预核逐件算最大的那几件，只算不发，不要钥匙。

四个时机用同一套：点选了原书、还没开书，照每页大约多少字估低高两档（by_pages）；试读以后照这本书的疏密；开译以前照实有的底本、
译名表重排；译稿定了以后，注释导读照真要发的材料。算法只有一份，就是领活时那道闸用的 api_connector.measure（deepseek 旧书是 pricing.measure）；
装不下的办法也和真办时一样：通读、统筹、写注、复审能分的先分，分不了的才算装不下。不截材料，不少留回件的地方，不替读者换型号。

一件发不出去有四种，分开说：回件写不下（输出）、装不进（总长）、至少要写的就超了（最低写量）、授权占不住（余额）。
前三种加钱没有用；余额不够只是现在占不住，另列在 short_of_money，不算装不下。
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import commission as cm
from . import d_draft as d
from . import api_connector, deepseek, e_state, front_desk, n_flow, n_state, n_windows, pricing, quote, tokens
from . import api_protocols as protocols
from . import plan as plans
from .config import DEFAULT_CONFIG
from .connector import CannotSend
from .d_deliver import read_snapshot
from .e_batch import plan_batches
from .registry import WorkUnit
from .storage import space_for

# 每页（约几个 Token，几个字）。低的照八页样本量的，高的照它翻一倍；试读以后用这本书自己的（待试验）
TYPICAL, DENSE = (749, 1492), (1498, 2984)
DENSER = 1.5  # 只看过几页时，别的页可能更密
SEGMENTS, CHAPTER_PAGES = 3, 25  # 每页几段、一章几页（待试验）
SAMPLE_WORDS = "样书不连真服务，没有装不装得下的事。"
FROM_PAGES, FROM_TRIAL, FROM_BOOK = "照每页大约多少字估的", "照试读页的疏密估的", "照实有的材料算的"
ANNEX = ("AI 注", "导读")
PAGE_BYTES = 1_500_000  # 还没出图时，一页图按多大估

_FREE_WAYS = "换一个一次装得更多、写得更多的型号，要重出一张单子给你看过；或者只办其中几部分，重新报价。加授权没有用"


@dataclass(frozen=True)
class _Book:
    """一种情景：多少页、多密、大约有几条名字、几个候选。"""

    pages: int
    tokens: int
    chars: int
    names: int
    candidates: int
    basis: str

    @classmethod
    def of(cls, pages: int, density: tuple[int, int], basis: str, *, crowded: bool, names: int | None = None, candidates: int | None = None) -> "_Book":
        """没有给名字数、候选数的，照页数估，普通和高压各一档。"""
        return cls(pages, *density, names if names is not None else math.ceil(61 * (pages / 8) ** (0.75 if crowded else 0.60)),
                   candidates if candidates is not None else math.ceil(pages * (3.1 if crowded else 2)), basis)

    def source(self, pages: float) -> str:
        return _text(round(self.tokens * pages), round(self.chars * pages))

    @property
    def translated(self) -> int:
        """一页译出来几个字。"""
        return round(self.chars * tokens.TRANSLATED_PER_CHAR)

    @property
    def whole(self) -> int:
        return self.translated * self.pages

    @property
    def glossary(self) -> dict[str, Any]:
        return {"glossary": [{"source": "Aldenbrook", "translation": "奥尔登布鲁克", "scope": "镇名，在河口", "by": "定名"}] * self.names, "style": "平实。" * 20}

    def drafts(self, pages: int) -> list[dict[str, Any]]:
        one = {"segment_id": "U00001", "role": "正文", "text": self.source(1 / SEGMENTS), "note_no": "", "belongs_to": [], "pages": ["p100"]}
        return [one] * (SEGMENTS * pages)

    def pairs(self, count: int) -> list[dict[str, str]]:
        return [{"segment_id": "U00001", "source_text": self.source(1 / SEGMENTS), "translation": "译" * (self.translated // SEGMENTS)}] * count


def _text(size: int, chars: int) -> str:
    """一段造出来的字：照 fit_tokens 量正好约 size 个 Token、chars 个字。"""
    wide = min(max(2 * size - chars, 0), chars)
    return "港" * wide + "harbor "[:7] * ((chars - wide) // 7) + "h" * ((chars - wide) % 7)


@dataclass(frozen=True)
class _Piece:
    """一道工序里最大的那一件。"""

    step: str
    process: str
    where: str
    units: list[Any]
    materials: dict[str, Any]
    step_no: int = 1
    images: int = 0
    only: str = ""        # 装不下时只欠哪个附项；空的是正文非过不可的
    words: str = ""       # 分成几件一类的说明
    basis: str = ""


# --- 各道工序最大的一件长什么样 ---


def _early(b: _Book) -> Iterable[_Piece]:
    """看图的几道：图数照真派的最多几张算，跟着书长的只有底本的字。"""
    shown = [{"page_id": "p1", "image": "图1"}]
    yield _Piece("识书", "scout", "翻看得最多的那一次", [WorkUnit(d.BOOK_ID)], {"pages_shown": shown * 2, "more_pages": shown * front_desk.SCOUT_MORE_PAGES,
                 "all_pages": [f"p{n}" for n in range(1, b.pages + 1)]}, 2, front_desk.SCOUT_FIRST_PAGES + front_desk.SCOUT_MORE_PAGES)
    yield _Piece("看接缝", "seam_observe", "任何相邻两页", [WorkUnit("p1_p2")], {}, 1, 2)
    yield _Piece("照录", "transcribe", "任何一页连放大图", [WorkUnit("p1")], {"full_page": "图1", "zoom_crop": "图2", "expected_stamps": []}, 2, 2)
    yield _Piece("对校", "proofread", "任何一页连后一页", [WorkUnit("p1")], {"page_images": ["图1", "图2"], "draft_segments": b.drafts(2), "skipped_blocks": []}, 2, 2)
    yield _Piece("复看", "reading_review", "疑问最多的那一页", [WorkUnit(f"Q{n}", {"issue": "说不准" * 20}) for n in range(10)],
                 {"page_images": ["图1"] * 2, "zoom_images": ["图1"] * 4, "draft_segments": b.drafts(3)}, 1, 6)


def _whole_book(b: _Book) -> Iterable[_Piece]:
    yield _Piece("通书", "overview", f"整本 {b.pages} 页", [WorkUnit(d.BOOK_ID)], {
        "book_pages": [{"page_id": "p100", "kind": "正文"}] * b.pages, "draft_segments": b.drafts(b.pages), "skipped_blocks": [], "book_notes": "情况" * 500})


def _naming(b: _Book) -> _Piece:
    titles = [{"segment_id": "U00001", "text": "CHAPTER XII. THE WRECK"}] * math.ceil(b.pages / CHAPTER_PAGES)
    return _Piece("定名", "naming", f"整本 {b.pages} 页", [WorkUnit(d.BOOK_ID)], {
        "titles": titles, "draft_segments": b.drafts(b.pages), "book_notes": "情况" * 500, "fixed_names": [], "known_names": []})


def _translation(b: _Book) -> Iterable[_Piece]:
    batch, around = DEFAULT_CONFIG.batch_size * SEGMENTS, [{"segment_id": "U00001", "source_text": b.source(1 / SEGMENTS)}]
    units = [WorkUnit("U00001", {"source_text": p["source_text"], "role": "正文", "note_no": "", "belongs_to": []}) for p in b.pairs(batch)]
    yield _Piece("翻译", "translate", f"任何 {DEFAULT_CONFIG.batch_size} 页一批", units, {"prev_context": around, "next_context": around, **b.glossary})


def _after_translating(b: _Book, translate: _Piece) -> Iterable[_Piece]:
    """归并、校对、复看：原文照翻译那一件，译文按字数估。"""
    ratio = b.translated / max(b.chars, 1)
    new = max(1, b.names // 4)
    yield _Piece("归并译名", "name_merge", f"一轮报来约 {new} 个新名字", [WorkUnit(f"M11_{n:03d}", {
        "source": "Aldenbrook", "translation": "奥尔登布鲁克", "segment_id": "U00001", "context": "harbor " * 12}) for n in range(new)], {"glossary": b.glossary["glossary"]})
    both = [{"segment_id": u.unit_id, "source_text": u.payload["source_text"], "translation": "译" * round(len(u.payload["source_text"]) * ratio)} for u in translate.units]
    checked = [WorkUnit(x["segment_id"], {"source_text": x["source_text"], "translation": x["translation"], "role": "正文", "note_no": ""}) for x in both]
    naming = {k: v for k, v in translate.materials.items() if k in ("glossary", "style")}
    yield _Piece("译文校对", "copyedit", translate.where, checked, translate.materials, basis=translate.basis)
    yield _Piece("译文复看", "translation_review", translate.where, [WorkUnit(f"Q{n}", {"segment_id": "U00001", "issue": "说不准" * 10}) for n in range(10)],
                 {"segments": both, **naming}, basis=translate.basis)


def _reading(b: _Book) -> Iterable[Callable[[], _Piece]]:
    """通读：先照一份装满，装不下照完整的段减，减到一段。"""
    outline = [{"lead": "U00001", "last": "U00099", "title": "第十二章　沉船"}] * math.ceil(b.pages / CHAPTER_PAGES)
    each = max(b.translated // SEGMENTS, 1)
    full = max(1, min(b.whole, DEFAULT_CONFIG.read_through_chars) // each)

    def make(count: int) -> _Piece:
        parts = 1 if count == full and b.whole <= DEFAULT_CONFIG.read_through_chars else math.ceil(b.whole / (count * each))
        rows = [{"segment_id": "U00001", "role": "正文", "translation": "译" * each}] * count
        return _Piece("通读", "read_through", "整本一份" if parts == 1 else f"约 {parts} 份里最大的一份", [WorkUnit("T01")], {
            "part_note": "说明" * 100, "notes_wanted": True, "reading_segments": rows, **({"chapters": outline} if parts > 1 else {})},
            words="" if parts == 1 else f"要分约 {parts} 份读，每份看不到全书，跨份的问题靠查一次译文")

    return [lambda n=n: make(n) for n in _halving(full)]


def _planning(b: _Book) -> Iterable[Callable[[], _Piece]]:
    """统筹：先照一件；装不下照真分窗的办法，看最后带着全部索引的那一窗。"""
    if not b.candidates:
        return []
    row = {"candidate_id": "K0001", "segment_id": "U00001", "quote": "那盏灯", "stuck": "不知道这盏灯是做什么用的，看不出他为什么要守", "misread": "会以为是家里的灯", "covered": ""}
    chapters = [{"lead": "U00001", "last": "U00099", "title": "第十二章　沉船"}] * math.ceil(b.pages / CHAPTER_PAGES)

    def share(count: int) -> int:
        """几个候选一共带几段：各连前后一段，密的时候一段只给一次。"""
        return min(3 * count, max(1, round(SEGMENTS * b.pages * count / b.candidates)))

    def whole() -> _Piece:
        return _Piece("注释统筹", "note_plan", f"约 {b.candidates} 个候选一件办完", [WorkUnit(d.BOOK_ID)], {
            "candidates": [row] * b.candidates, "segments": b.pairs(share(b.candidates)), "original_notes": [], "chapters": chapters, **b.glossary}, only="AI 注")

    def window(count: int) -> _Piece:
        before = b.candidates - count
        topics = [{"topic_id": "J0001", "candidate_ids": ["K0001"] * 5, "segment_id": "U00001", "quote": "那盏灯", "question": "“守灯”在这里是什么差事？",
                   "misread": "会以为是守夜看门", "avoid": "不要提灯后来熄了", "needs": [], "names": ["守灯"], "covers": "守灯人夜里做什么"}] * math.ceil(before / 8)
        skipped = [{"candidate_id": "K0001", "segment_id": "U00001", "quote": "那盏灯", "why": "正文下一句就说明了"}] * (before * 3 // 8)
        windows = math.ceil(b.candidates / count)
        return _Piece("注释统筹", "note_window", f"约 {b.candidates} 个候选分 {windows} 窗，最后一窗", [WorkUnit("w01")], {
            "candidates": [row] * count, "segments": b.pairs(share(count)), "original_notes": [], "chapters": chapters, "old_topics": topics, "old_skipped": skipped,
            "old_unsettled": [], "first_new_topic": "J0001", "may_touch": min(count, len(topics) + len(skipped)), "last_window": True, "window_note": "说明" * 30,
            **b.glossary}, only="AI 注", words=f"一件装不下，要分约 {windows} 窗依次办，每窗带前面全部的题目")

    return [whole, *(lambda n=n: window(n) for n in _halving(min(b.candidates, n_windows.MOST)))]


def planning_count(plan: dict[str, Any], pages: int, density: float, names: int, candidates: int) -> tuple[int, str]:
    """候选未实收，按本次型号试装整件及带全索引的末窗；每次缩半，窄窗宁可多估。"""
    size = tuple(max(1, round(n * density)) for n in TYPICAL)
    book = _Book.of(pages, size, FROM_PAGES, crowded=False, names=names, candidates=candidates)
    measure = _by_fact(plan)
    for build in _planning(book):
        piece = build()
        try:
            result = measure(piece)
        except CannotSend as exc:
            return candidates, str(exc)
        if not result["kind"]:
            return math.ceil(candidates / len(piece.materials["candidates"])), ""
    return candidates, "按目前疏密估计，统筹单条也可能装不下。请检查型号容量"


def _writing(b: _Book) -> Iterable[Callable[[], _Piece]]:
    pages = min(b.pages, CHAPTER_PAGES)
    chapter = [{"segment_id": "U00001", "text": "译" * (b.translated // SEGMENTS)}] * (SEGMENTS * pages)
    pair = b.pairs(1)[0]
    unit = WorkUnit("A0001", {**pair, "quote": "那盏灯", "question": "“守灯”在这里是什么差事？", "misread": "", "avoid": ""})
    return [lambda n=n: _Piece("写注", "note_write", f"任何一章，一次 {n} 题", [unit] * n, {"chapter_text": chapter, "original_notes": [], **b.glossary}, only="AI 注")
            for n in _halving(DEFAULT_CONFIG.notes_per_order)]


def _shared(b: _Book) -> dict[str, Any]:
    text = {"book_text": [{"segment_id": "U00001", "role": "正文", "text": "译" * (b.translated // SEGMENTS)}] * (SEGMENTS * b.pages)}
    return {**b.glossary, **(text if b.whole <= DEFAULT_CONFIG.whole_text_chars else {})}


def _introducing(b: _Book) -> _Piece:
    return _Piece("写导读", "guide", "整篇一件", [WorkUnit(d.BOOK_ID)], {
        "book_info": {"title": "海港书", "author": ""}, "book_notes": "情况" * 500, "toc": ["第十二章　沉船"] * math.ceil(b.pages / CHAPTER_PAGES), **_shared(b)}, only="导读")


def _auditing(b: _Book, only: str) -> Iterable[Callable[[], _Piece]]:
    notes = math.ceil(b.candidates / 5) if only == "AI 注" else 0
    listed = [{"note_id": "A0001", "segment_id": "U00001", "quote": "那盏灯", "text": "守灯人要整夜添油剪芯，灯灭了要自己补点。" * 2}] * notes
    shared = {**_shared(b), "guide_text": [{"no": 1, "text": "这是一本灯塔看守人的札记。" * 10}] * 8, **({"all_notes": listed} if listed else {})}
    unit = WorkUnit("A0001", {"segment_id": "U00001", "quote": "那盏灯", "question": "“守灯”在这里是什么差事？", "avoid": "", "text": "守灯人要整夜添油剪芯。" * 3})
    return [lambda n=n: _Piece("注释导读复审", "note_audit", f"一次定 {n} 条，清单全带", [unit] * n, {**shared, "segments": b.pairs(n), "original_notes": []}, only=only)
            for n in _halving(min(max(notes, 1), DEFAULT_CONFIG.audit_notes_per_order))]


def _halving(count: int) -> list[int]:
    """从 count 起一半一半减到 1：真办时减到刚好装得下，这里只要知道减得到减不到。"""
    out = [max(count, 1)]
    while out[-1] > 1:
        out.append(out[-1] // 2)
    return out


def _pieces(b: _Book, start: str, choices: dict[str, bool], real: dict[str, _Piece]) -> list[list[Callable[[], _Piece]]]:
    """从 start 这一步起，每一步最大的那一件；一步给几种装法的，照先后试，装得下就用那一种。real：已经有实料的，用实料的。"""
    def one(piece: _Piece) -> list[Callable[[], _Piece]]:
        return [lambda: real.get(piece.step, piece)]

    steps: list[list[Callable[[], _Piece]]] = [one(p) for p in (*_early(b), *_whole_book(b), _naming(b))]
    translate = real.get("翻译") or next(iter(_translation(b)))
    steps += [[lambda: translate], *(one(p) for p in _after_translating(b, translate)), list(_reading(b))]
    if choices["AI 注"]:
        steps += [list(_planning(b)), list(_writing(b))]
    if choices["导读"]:
        steps.append(one(_introducing(b)))
    if any(choices.values()):
        steps.append(list(_auditing(b, "AI 注" if choices["AI 注"] else "导读")))
    steps = [s for s in steps if s]
    names = [s[0]().step for s in steps]
    return steps[names.index(start):] if start in names else steps


# --- 量 ---


Measure = Callable[[_Piece], "dict[str, Any]"]


def _by_fact(plan: dict[str, Any]) -> Measure:
    def measure(piece: _Piece) -> dict[str, Any]:
        fact = plan["services"][plans.model_for(plan, piece.process)]
        got = api_connector.measure(fact, piece.process, piece.units, piece.materials, step_no=piece.step_no, images=piece.images)
        return {**got, "cost": got["input_bound"] + got["output"], "image_limit": protocols.MAX_IMAGE[fact["protocol"]], "body_limit": protocols.MAX_BODY[fact["protocol"]]}
    return measure


def _by_store(store: Any) -> Measure:
    def measure(piece: _Piece) -> dict[str, Any]:
        got = pricing.measure(store, piece.process, piece.units, piece.materials, step_no=piece.step_no, images=piece.images)
        return {**(got or {}), "image_limit": deepseek.MAX_IMAGE_BYTES, "body_limit": deepseek.MAX_BODY_BYTES}
    return measure


def _row(ways: list[Callable[[], _Piece]], measure: Measure, basis: str, left: int | None) -> dict[str, Any]:
    """这一步最大的一件的几个数。几种装法都不行的，留最小的那一种说装不下。"""
    for way in ways:
        piece = way()
        try:
            got = measure(piece)
        except CannotSend as exc:
            got = {"input": 0, "output": 0, "least": 0, "images": piece.images, "input_bound": 0, "context": 0, "max_output": 0, "kind": "说明不齐", "why": str(exc),
                   "cost": 0, "image_limit": 0, "body_limit": 0}
        if not got["kind"]:
            break
    short = left is not None and got["cost"] > left
    return {
        "what": piece.step, "process": piece.process, "where": piece.where, "only": piece.only, "basis": piece.basis or basis,
        "input": got["input"], "output": got["output"], "least": got["least"], "images": got["images"], "image_limit": got["image_limit"], "body_limit": got["body_limit"],
        "context": got["context"], "max_output": got["max_output"], "bound": got["cost"], "left": left, "short_of_money": short,
        "need": got["input"] + got["output"], "room": got["context"], "ok": not got["kind"], "kind": got["kind"],
        "words": f"{piece.step}装不下（{piece.where}）：{got['why']}" if got["kind"] else piece.words or "装得下"}


def _told(rows: list[dict[str, Any]], keeps: str, last: str, high: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """拼成交回去的样子。last 是第一步以前已经到了哪里。"""
    blocked = [{**r, "stops": not r["only"], "keeps": keeps if not r["only"] else "正文照出，别的附项照办", "ways": _FREE_WAYS} for r in rows if not r["ok"]]
    risky = [r["what"] for r, h in zip(rows, high or ()) if r["ok"] and not h["ok"]]
    stop = next((i for i, r in enumerate(rows) if not r["ok"] and not r["only"]), None)
    until = "成书" if stop is None else rows[stop - 1]["what"] if stop else last
    money = [f"{r['what']}最大的一件发出以前最多要占 {tokens.short(r['bound'])}，授权只剩 {tokens.short(max(r['left'], 0))}" for r in rows if r["short_of_money"]]
    words = [("照现在知道的，每一步都装得下" if not blocked else "正文办得到头" if stop is None else f"照现在知道的，只能办到“{until}”")
             + f"（{rows[0]['basis']}）。" if rows else "没有要办的了。"]
    words += [x["words"] + "。" + (f"装不下只欠{x['only']}，不挡正文。" if x["only"] else f"到那时{keeps}。") for x in blocked]
    if blocked:
        words.append(_FREE_WAYS + "。")
    if risky:
        words.append(f"书要是比照着估的更密，{'、'.join(risky)}可能装不下，试读以后再算一次。")
    if money:
        words.append("另外，授权占不住和装不下是两回事：" + "；".join(money) + "。加授权就能接着办。")
    largest = max(rows, key=lambda r: r["need"], default=None)
    return {"ok_until": until, "blocked": blocked, "largest": {} if largest is None else {
        **largest, "words": f"最大的一件是{largest['what']}（{largest['where']}）：材料约 {tokens.short(largest['input'])}，给回件留 {tokens.short(largest['output'])}，"
                            f"型号一次能装 {tokens.short(largest['context'])}。发出以前最多占 {tokens.short(largest['bound'])}"},
        "rows": rows, "risky": risky, "short_of_money": money, "words": "".join(words)}


def by_pages(plan: dict[str, Any], pages: int, density: tuple[int, int] | None = None, *, choices: dict[str, bool] | None = None) -> dict[str, Any]:
    """没开书时用：低高两档都算，低的一档就装不下的才说装不下，只有高的一档装不下的说可能。plan 是配好服务说明的派单。"""
    chosen = {**dict.fromkeys(ANNEX, True), **(choices or {})}
    return _by_guess(_by_fact(plan), pages, density, chosen, "识书", None, "已经抄好的页都留着", "还没开始")


def _by_guess(measure: Measure, pages: int, density: tuple[int, int] | None, choices: dict[str, bool], start: str, left: int | None,
              keeps: str, before: str) -> dict[str, Any]:
    """没有底本可量的，照每页大约多少字造出低高两档来量。"""
    low, high = (density, _denser(density)) if density else (TYPICAL, DENSE)
    basis = FROM_TRIAL if density else FROM_PAGES
    rows, more = ([_row(s, measure, basis, left) for s in _pieces(_Book.of(pages, thick, basis, crowded=crowded), start, choices, {})]
                  for thick, crowded in ((low, False), (high, True)))
    for row, other in zip(rows, more):
        row["high"] = {k: other[k] for k in ("input", "output", "need", "bound", "ok", "kind")}
    return _told(rows, keeps, before, more)


def _denser(density: tuple[int, int]) -> tuple[int, int]:
    return round(density[0] * DENSER), round(density[1] * DENSER)


# --- 开了的书 ---


class _Caught(Exception):
    """拟好的那张单。"""

    def __init__(self, given: dict[str, Any]) -> None:
        super().__init__("只要拟好的单，不开")
        self.given = given


class _OnlyPlan:
    """只接住拟好的单，不开、不发：让真办的那一段代码自己拟，这里不另写一份。"""

    def create_work_order(self, **given: Any) -> None:
        raise _Caught(given)


def _real_naming(store: Any) -> dict[str, _Piece]:
    try:
        quote.name_book(store, _OnlyPlan())
    except _Caught as made:
        return {"定名": _Piece("定名", "naming", "整本", made.given["units"], made.given["step_materials"]["step1"], basis=FROM_BOOK)}
    except Exception:  # noqa: BLE001 - 单子早已开出去、正等着收的，不用再拟
        return {}
    return {}


def _real_translation(store: Any, snapshot: dict[str, Any], measure: Measure) -> dict[str, _Piece]:
    """照真分批、真译名表拟出每一批，挑材料最长的那一批。装不下的照真办的样子先拆小。"""
    from . import e_flow

    table = quote.table(store)
    rounds = object.__new__(e_flow._Rounds)
    rounds.facts = SimpleNamespace(segments={x["segment_id"]: x for x in snapshot["segments"]}, naming=cm.naming_of(table) if table else {})

    def piece(batch: Any) -> _Piece:
        sheet = rounds._translate(batch)
        return _Piece("翻译", "translate", f"从 {sheet.key} 起的那一批", sheet.units, sheet.materials, basis=FROM_BOOK)

    batches = plan_batches(snapshot, DEFAULT_CONFIG, leave_out=[t["segment_id"] for t in table["titles"]] if table else (),
                           breaks=e_state.batch_breaks(store, snapshot, cm.set_aside(store)), ride=e_state.chapters_known(store),
                           fits=lambda batch: not measure(piece(batch))["kind"])
    if not batches:
        return {}
    size = {x["segment_id"]: len(x["text"]) for x in snapshot["segments"]}
    return {"翻译": piece(max(batches, key=lambda b: sum(size[sid] for sid in (*b.segment_ids, *b.prev_context_ids, *b.next_context_ids))))}


def _stage(store: Any) -> tuple[str, str, str]:
    """（从哪一步起还没办，已经办到哪里，那时留得下什么）。"""
    c = cm.current(store)
    if c is not None and c["stage"] == cm.HELD:
        return "识书", "还没开始", "收着的原件一份不动"
    if c is None or c["stage"] == cm.EARLY:
        return "识书", "还没开始", "试读抄好的页都留着"
    where = front_desk.step(store)
    if where in (front_desk.READ, front_desk.REREAD):
        return "看接缝", "试读", "读好的页都留着"
    if where == front_desk.NAMING:
        return "定名", "复看", "读好、对校过的底本都留着，能看、能带走"
    return "翻译", "定名", "底本和译名表都留着，译好的段也留着"


def _drafted(store: Any) -> dict[str, Any] | None:
    """读完、交出来的底本；先收着的、识书试读中的、正读着的还没有。"""
    try:
        return read_snapshot(store, e_state.sealed_version(store))
    except d.DraftCheckError:
        return None


def _chosen_then(store: Any) -> dict[str, Any] | None:
    """先收着的书，第一屏上当时选的那份派单；没选过、或者那条连接已经没有了的是空的。"""
    c = cm.current(store)
    given = c["choices"].get("当时选的", {}).get("plan") if c is not None and c["stage"] == cm.HELD else None
    try:
        return plans.make(given) if given else None
    except ValueError:
        return None


NOTHING = {"ok_until": "成书", "blocked": [], "largest": {}, "rows": [], "risky": [], "short_of_money": []}


def forecast(store: Any, plan: dict[str, Any] | None = None, *, pages: int | None = None) -> dict[str, Any]:
    """这本书照现在的事实，往下办每一步最大的一件装不装得下。只读，哪一步都给得出话，不抛。

    交回 {"ok_until": 办得到哪一步, "blocked": [装不下的], "largest": 最大的一件, "rows": [每一步], "short_of_money": [占不住的], "words": 一段话}。
    blocked 每条有 stops（真的才挡住正文；假的只欠 only 写的那个附项）、words、keeps、ways。plan 不给就照书里现在的派单。
    底本还没有的（先收着、识书、试读、正在读），和没开书一样按页估：pages 是打算办几页，不给就照委托的范围；试读过的用本书的疏密。
    """
    if not pricing.is_real(store.get_book_meta()["selected_connector_name"]):
        return {**NOTHING, "words": SAMPLE_WORDS}
    plan = plans.make(plan, store) if plan is not None and "services" not in plan else plan or plans.current(store) or _chosen_then(store)
    if plan is None and pricing.by_token(store):
        return {**NOTHING, "ok_until": "还没开始", "words": "还没有选服务和型号。选好以后才量得出装不装得下，那时也只能先按页估。"}
    measure = _by_fact(plan) if plan else _by_store(store)
    c, start, before, keeps = cm.current(store), *_stage(store)
    choices = cm.late_choices(store) or dict.fromkeys(ANNEX, c is None or c["stage"] != cm.TRANSLATING)
    left = None if c is not None and c["stage"] == cm.HELD else store.get_book_meta()["budget_limit_micros"] - cm.committed_micros(store)
    snapshot = _drafted(store) if start in ("定名", "翻译") else None
    if snapshot is None:
        count = pages or (len(c["pages"]) if c else len(d.page_ids(store)))
        density = tokens.density(store)
        told = _by_guess(measure, count, density, choices, start if start not in ("定名", "翻译") else "识书", left, keeps, before)
        return {**told, "words": "底本还没有读出来，现在只能按页估。" + told["words"]}
    texts, count = [x["text"] for x in snapshot["segments"]], max(len(c["pages"]) if c else len(snapshot["pages"]), 1)
    density, names, real = (round(sum(map(deepseek.fit_tokens, texts)) / count), round(sum(map(len, texts)) / count)), None, {}
    if start == "定名":
        real = _real_naming(store)
    else:
        names = len((quote.table(store) or {"names": ()})["names"])
        if e_state.sealed_version(store) and e_state.next_step_of(store, snapshot).what == "办完":
            return _annexes(store, snapshot, measure, choices, left, plan)
        real = _real_translation(store, snapshot, measure)
    book = _Book.of(count, density, FROM_BOOK, crowded=False, names=names)
    return _told([_row(s, measure, FROM_BOOK, left) for s in _pieces(book, start, choices, real)], keeps, before)


def _annexes(store: Any, snapshot: dict[str, Any], measure: Measure, choices: dict[str, bool], left: int, plan: dict[str, Any] | None) -> dict[str, Any]:
    """译稿定了：眼下要派的照真材料拟，后面还看不见的照这本书译文的长短估；早先算过发不出去的照记录说。"""
    facts, states = n_state.NoteFacts(store), e_state.segment_states(store, snapshot)
    versions = store.get_artifacts_by_version_ids([x.translation_version_id for x in states.values() if x.translation_version_id is not None])
    chars = sum(len(r.content["translation"]) for r in versions.values())
    pages = max(len(snapshot["pages"]), 1)
    book = _Book(pages, round(chars / pages), round(chars / pages / tokens.TRANSLATED_PER_CHAR), len(facts.store.get_adopted_artifact(
        d.BOOK_ID, artifact_kind="name_table").content["names"]), len(facts.candidates) if choices["AI 注"] else 0, FROM_BOOK)
    planned = facts.plan is not None or facts.of(n_state.PLAN)
    done = {"注释统筹": planned, "写注": planned and not facts.unwritten(facts.topic_ids), "写导读": bool(facts.of(n_state.INTRO))}
    step, real, blocked = facts.next_step(), {}, []
    if step.what == "派":
        fit = n_flow._Fit(store, plan)
        for sheet in n_flow.sheets(store, facts, fit).values():
            name = {n_state.PLAN: "注释统筹", n_state.WINDOW: "注释统筹", n_state.WRITE: "写注", n_state.INTRO: "写导读", n_state.AUDIT: "注释导读复审"}[sheet.kind]
            real.setdefault(name, _Piece(name, n_state.PROCESSES[sheet.kind], "下一件", sheet.units, sheet.materials, basis=FROM_BOOK,
                                         only="导读" if sheet.kind == n_state.INTRO else "AI 注"))
        blocked = fit.found
    rows = []
    for ways in _pieces(book, "注释统筹" if choices["AI 注"] and book.candidates else "写导读", choices, {}) if any(choices.values()) else ():
        name = ways[0]().step
        if not done.get(name) and name not in ("翻译",):
            rows.append(_row([lambda name=name: real[name]] if name in real else ways, measure, FROM_BOOK, left))
    told = _told([r for r in rows if r["only"]], "正文已经定了，照出", "正文")
    for row in (*facts.blocked.values(), *blocked):
        if row["kind"] != n_state.MONEY and not any(x["kind"] == row["kind"] and x["words"].endswith(row["why"]) for x in told["blocked"]):
            told["blocked"].append({"what": row["step"], "kind": row["kind"], "only": "导读" if row["step"] == n_state.INTRO or row["id"] == "guide" else "AI 注", "stops": False,
                                    "ok": False, "words": f"{row['step']}装不下：{row['why']}", "keeps": "正文照出，别的附项照办", "ways": _FREE_WAYS})
    return told


# --- 盘够不够 ---


def space(folder: Path, adds: int) -> dict[str, Any]:
    """还要写 adds 字节，盘够不够：另留 1 GiB 和一成里大的那个。只问，不写。"""
    got = space_for(next(p for p in (folder, *folder.parents) if p.exists()), adds)

    def size(n: int) -> str:
        return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 / 10 else f"{n / 1024 ** 2:.0f} MB"

    return {**got, "words": f"往下办大约还要写 {size(adds)}，盘上空着 {size(got['free'])}" + (
        "，够。" if got["ok"] else f"，不够：另外还要留 {size(got['keep'])} 的余地。请先腾出地方，或者换一个盘。")}


def _still_to_write(store: Any) -> int:
    """成品自带一套页图，带走时单文件再多三分之一；图已经出好的照实有的算。"""
    row = store.conn.execute("SELECT COALESCE(SUM(size_bytes), 0), COUNT(*) FROM originals WHERE original_id LIKE 'page_img%'").fetchone()
    c = cm.current(store)
    images = int(row[0]) if row[1] else (len(c["pages"]) if c else 0) * PAGE_BYTES * 2  # 还没出图的，书里也要存一套
    return images + 4 * images // 3


# --- 工作台、命令 ---


def _refused(words: str, status: HTTPStatus = HTTPStatus.CONFLICT) -> Exception:
    from .workbench import Refused

    return Refused(words, status)


def _pages_asked(ask: dict[str, Any], count: int) -> int:
    """打算办几页；没写就是整本。"""
    from . import book_app, workbench

    text = workbench._text(ask, "pages")
    if not text:
        return count
    asked = book_app._page_list(text)
    if asked[-1] > count:
        raise _refused(f"这份原书只有 {count} 页，没有第 {asked[-1]} 页。", HTTPStatus.BAD_REQUEST)
    return len(asked)


def fit(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """能不能办完。没开书的照点选好的那一份（样书照样书号）和派单估；开了的书照它自己，底本还没有的也按页估。路径一律不收。"""
    from . import app_connect, book_app, workbench

    try:
        asked = app_connect.asked_plan(ask)
        if folder is not None:
            with book_app.reading(folder) as store:
                c = cm.current(store)
                plan = plans.make(asked, store) if asked and asked["default"] and pricing.by_token(store) else None
                told = forecast(store, plan, pages=_pages_asked(ask, len(c["pages"])) if c else None)
                return {**told, "space": space(folder, _still_to_write(store))}
        picked = desk.picked
        if picked and ask.get("pdf") == picked["id"]:
            return {**by_pages(plans.make(asked), _pages_asked(ask, picked["pages"])), "space": space(desk.shelf.library, picked["pages"] * PAGE_BYTES * 3)}
        if (sample := workbench.samples().get(ask.get("pdf"))) is not None:
            return {**NOTHING, "words": SAMPLE_WORDS, "space": space(desk.shelf.library, sample["pages"] * PAGE_BYTES * 2)}
    except argparse.ArgumentTypeError:
        raise _refused("页的写法不对，要像 1-3,5 这样。", HTTPStatus.BAD_REQUEST) from None
    except ValueError as exc:
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None
    raise _refused("请先点选一份原书。")


def _say(app: Any, args: argparse.Namespace) -> int:
    from . import book_app

    with book_app.reading(args.folder) as store:
        told = forecast(store)
    app.say("\n".join([told["words"], *([told["largest"]["words"] + "。"] if told["largest"] else []), *(
        f"  {r['what']}（{r['where']}）：约 {r['need']}，能装 {r['room']}；{r['words']}" for r in told["rows"])]))
    return book_app.OK


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    from . import book_app

    parser.add_argument("folder", type=book_app._folder)


USAGE: dict[str, str] = {"装得下吗": "装得下吗 <书文件夹>；照现在的型号算往下每一步最大的一件装不装得下，不发请求"}
ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"装得下吗": _say}
LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"fit": fit}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {}

__all__ = ["by_pages", "forecast", "space"]
