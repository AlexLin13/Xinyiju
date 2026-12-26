"""推荐试读哪两页，和说清办这几页要把哪几页的页图发出去。

推荐只看本机已有的东西：PDF 里现成的文字层，没有文字层的看几眼像素。不联网，不识字，不建书；
读到的字当场用完，不存、不给模型，更不当照录用。看得出两页都是连续正文才算有把握；扫描件和拿不准的只摆出来给读者自己点。
大书从正文该在的地方往后找，够用就停，不逐页看完。
"""

from __future__ import annotations

import argparse
import functools
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG
from .page_images import PdfRenderError, _render_lock, open_pdf_info

PROSE, BLANK, FEW, RIGHTS, LISTED, BROKEN_UP, NO_TEXT, FULL, UNCLEAR = (
    "正文", "空白", "字少", "版权页", "目录", "短行", "没有文字层", "像满页字", "认不出")
_WHY = {BLANK: "是空白的", FEW: "字很少，像封面、扉页或者插图页", RIGHTS: "像版权页", LISTED: "多是条目和页号，像目录或者索引",
        BROKEN_UP: "多是短行，像诗、表或者名单"}
MOST_PAGES, MOST_PICTURES, MOST_SECONDS = 48, 8, 1.2  # 一次最多看几页字、几页画面、多久
_ENOUGH = 2           # 两页里有这么多整段就不再往后找
_FRONT = 4            # 开头几页总看一眼：为什么没有推荐它们，要说得出来
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_ENDS = re.compile(r"[.!?。！？…][\"'”’»」』）)\]\d]*$")
_PAGE_NO = re.compile(r"(?:[\s.…·,，]|^)(?:\d{1,4}|[ivxlc]{1,7})$", re.I)
_CONTENTS = re.compile(r"(table of )?contents|index|inhalt(sverzeichnis)?|table des mati[eè]res|sommaire|[ií]ndice|sumario|sum[aá]rio|содержание|оглавление|目\s*[录錄次]", re.I)
_RIGHTS = (re.compile(r"©|\(c\)|copyright|版权|版權", re.I), re.compile(r"all rights reserved|alle rechte|tous droits|все права|侵权必究", re.I), re.compile(r"\bisbn\b", re.I),
           re.compile(r"\bprinted (in|by|for)\b|\bpublished by\b|first published|印刷|出版发行", re.I))


@dataclass(frozen=True)
class Seen:
    """一页看出了什么。ends 是看得出收了尾的段有几处。"""

    kind: str
    ends: int = 0


# --- 看一页 ---


def read_text(text: str) -> Seen:
    """照文字层说这一页像什么。只数行、数字号、看收尾，不看意思。"""
    lines = [x for x in (" ".join(raw.split()) for raw in text.splitlines()) if x]
    solid = "".join(lines)
    if sum(ch == "\ufffd" or "\ue000" <= ch <= "\uf8ff" for ch in solid) * 20 >= len(solid):
        return Seen(NO_TEXT)  # 一个字也没有；或者字体没有对照表，抽出来是乱码，等于没有
    size = [len(x) + 2 * len(_CJK.findall(x)) for x in lines]  # 一个汉字抵三个字母
    numbered = sum(bool(_PAGE_NO.search(x)) and not x.isdigit() for x in lines)
    if any(_CONTENTS.fullmatch(x) for x in lines[:3]) or (numbered >= 4 and numbered * 5 >= len(lines) * 2):
        return Seen(LISTED)
    if sum(size) < 1500 and sum(bool(mark.search(" ".join(lines))) for mark in _RIGHTS) >= 2:
        return Seen(RIGHTS)
    if sum(size) < 250:
        return Seen(FEW)
    wide = sorted(size)[len(size) // 2]  # 平常一行多长；抽出来的字偶尔几行粘成一行，所以取中间的，不取最长的
    if wide < 36 or sum(n for n in size if n * 5 >= wide * 3) * 4 < sum(size) * 3 or len(re.findall(r"[.!?。！？]", solid)) < 3:
        return Seen(BROKEN_UP)
    return Seen(PROSE, sum(n * 20 < wide * 17 and bool(_ENDS.search(x)) for x, n in zip(lines, size)))


def read_picture(grey: bytes, width: int, height: int) -> Seen:
    """没有文字层的一页，照画面说：空白，还是像满页的字。只数一行一行的墨，认不出是什么字。"""
    left, right, top, bottom = width // 16, width - width // 16, height // 16, height - height // 16  # 扫描的黑边不算
    paper = Counter(grey[::7]).most_common(1)[0][0]
    dark = bytes(v < paper - 60 for v in range(256))
    rows = [grey[y * width + left:y * width + right].translate(dark) for y in range(top, bottom)]
    ink, across = [r.count(1) for r in rows], right - left
    if sum(ink) * 1000 < across * len(rows):
        return Seen(BLANK)
    written = [n * 25 >= across for n in ink]
    bands = sum(now and not before for before, now in zip([False, *written], written))
    broad = sum(r.rfind(1) - r.find(1) for r, on in zip(rows, written) if on)
    full = bands >= 14 and broad * 2 >= across * sum(written) and sum(ink) * 100 <= 35 * across * len(rows)
    return Seen(FULL if full else UNCLEAR)


class _Pages:
    """开着的一份 PDF。看过的页记着；出图库一次只许一处用，看一页拿一次锁，不把别处一直挡住。"""

    def __init__(self, pdf: bytes) -> None:
        import pypdfium2 as pdfium

        with _render_lock:
            self.doc = pdfium.PdfDocument(pdf)
        self.seen: dict[int, Seen] = {}
        self.pictures, self.until = 0, time.monotonic() + MOST_SECONDS

    def close(self) -> None:
        with _render_lock:
            self.doc.close()

    @property
    def tired(self) -> bool:
        return len(self.seen) >= MOST_PAGES or self.pictures >= MOST_PICTURES or time.monotonic() > self.until

    def look(self, number: int) -> Seen:
        if number not in self.seen:
            self.seen[number] = self._look(number)
        return self.seen[number]

    def _look(self, number: int) -> Seen:
        with _render_lock:
            page = self.doc[number - 1]
            try:
                text = page.get_textpage()
                try:
                    found = read_text(text.get_text_bounded())
                finally:
                    text.close()
                if found.kind != NO_TEXT:
                    return found
                self.pictures += 1
                picture = page.render(scale=420 / max(page.get_size()), grayscale=True)
                try:
                    wide, high, stride, raw = int(picture.width), int(picture.height), int(picture.stride), bytes(picture.buffer)
                finally:
                    picture.close()
            finally:
                page.close()
        return read_picture(b"".join(raw[y * stride:y * stride + wide] for y in range(high)), wide, high)


# --- 推荐 ---


@functools.lru_cache(maxsize=8)
def _suggest(pdf: bytes, allowed: tuple[int, ...], count: int) -> dict[str, Any]:
    pages = _Pages(pdf)
    try:
        found = _search(pages, allowed, max(1, min(count, len(allowed))))
        near = {*allowed[:_FRONT], *(n + k for n in found["pages"] for k in (-2, -1, 1, 2))} - set(found["pages"])
        return {**found, "skipped": [{"page": n, "why": _WHY[seen.kind]} for n, seen in sorted(pages.seen.items()) if n in near and seen.kind in _WHY]}
    finally:
        pages.close()


def _search(pages: _Pages, allowed: tuple[int, ...], count: int) -> dict[str, Any]:
    if not allowed:
        return {"pages": [], "sure": False, "why": "没有能翻看的页"}
    for n in allowed[:_FRONT]:
        pages.look(n)
    have = set(allowed)
    runs = [tuple(range(n, n + count)) for n in allowed if set(range(n, n + count)) <= have]
    start = len(runs) // 5 if len(allowed) > 12 else 0  # 长书的头一截多是序、目录、献词
    best: tuple[int, tuple[int, ...]] | None = None
    scan: tuple[int, ...] | None = None
    for run in [*runs[start:], *reversed(runs[:start])]:
        if pages.tired and not all(n in pages.seen for n in run):
            break
        seen = [pages.look(n) for n in run]
        if all(x.kind == PROSE for x in seen):
            whole = max(0, sum(x.ends for x in seen) - 1)
            if best is None or whole > best[0]:
                best = whole, run
            if whole >= _ENOUGH:
                break
        elif scan is None and all(x.kind in (PROSE, FULL) for x in seen):
            scan = run
    if best is not None:
        whole, run = best
        return {"pages": list(run), "sure": True, "why": f"第 {_spans(run)} 页是连着的正文" + (
            f"，约有 {whole} 段从头到尾都在里面" if whole else "；段都很长，可能没有一段从头到尾都在里面")}
    if scan is not None:
        return {"pages": list(scan), "sure": False, "why": f"这份书没有现成的文字层。照画面看，第 {_spans(scan)} 页像是满页的字，是不是正文说不准，请你看一眼再定"}
    kinds = {x.kind for x in pages.seen.values()}
    return {"pages": [], "sure": False, "why": "看过的页都是空白的，请你点" if kinds == {BLANK} else "这份书没有现成的文字层，单看画面说不准哪几页是正文，请你点" if kinds <= {UNCLEAR, BLANK, FULL} else
            f"看过的页里没有找到{'挨着的两页' if count > 1 else '一页'}连续的正文，请你点"}


def _spans(numbers: Any) -> str:
    """9–104、106 这样写页码。"""
    out: list[list[int]] = []
    for n in sorted(numbers):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return "、".join(str(a) if a == z else f"{a}、{z}" if z == a + 1 else f"{a}–{z}" for a, z in out)


def suggest(pdf: bytes, allowed: Any = (), count: int = DEFAULT_CONFIG.default_trial_pages) -> dict[str, Any]:
    """{"pages", "sure", "why", "skipped": [{"page", "why"}]}。allowed 空着就是全书。同一份书、同一个范围只看一次。"""
    every = range(1, open_pdf_info(pdf).page_count + 1)
    found = _suggest(pdf, tuple(sorted(set(allowed) & set(every) if allowed else every)), count)
    return {**found, "pages": list(found["pages"]), "skipped": [dict(x) for x in found["skipped"]]}


# --- 哪几页的页图会发出去 ---


def goes_out(pages: Any, total: int, allowed: Any, scout: tuple[int, int] | None = None) -> dict[str, Any]:
    """办 pages 这几页，页图各发哪些。试读和正式办理两张单子都照它说。

    transcribe 是要抄、要核的；seam 是只送去看、不抄不译的：紧挨着的前后各一页，核对接缝和对校要用；outside 是 seam 里头在 allowed（读者写的范围）以外的。
    scout 是识书先看几页、至多再翻几页；它翻哪几页要看了才知道，所以 scout_may 列的是可能翻到的全部。
    对校碰上空白页会再往后带一页图，那一页一定是抄过的（见 d_draft.Desk.later），已经在 transcribe 里。
    pages 空着是识书以后再挑，那时说不出是哪几页。
    """
    mine, granted = set(pages), sorted(set(allowed))
    seam = sorted({n + k for n in mine for k in (-1, 1) if 1 <= n + k <= total} - mine)
    outside = [n for n in seam if n not in set(granted)]
    parts, may = [], []
    if scout:
        first, more = scout
        may = granted if more else granted[:first]
        parts.append(f"识书先看第 {_spans(granted[:first])} 页" + (f"，至多再从你写的范围里翻 {more} 页" if more else ""))
    if mine:
        parts.append(f"照录、核对第 {_spans(mine)} 页")
        if seam:
            parts.append(f"核对接缝和对校另看第 {_spans(seam)} 页，只看，不抄不译")
    else:
        parts.append("挑定以后照录、核对那几页，紧挨着的前后各一页也会发，核对接缝和对校要用，只看，不抄不译，可能落在你写的范围以外")
    words = "会把页图发出去：" + "；".join(parts)
    if outside:
        words += f"。第 {_spans(outside)} 页不在你写的范围里，因为紧挨着要办的页，也会发"
    return {"transcribe": sorted(mine), "seam": seam, "outside": outside, "words": words, **({"scout_may": may} if scout else {})}


# --- 工作台 ---


def look_suggest(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """点选好的那一份，或者先收着的那一本，试读推荐哪两页。pages 是读者写的可翻看范围，像 1-3,5；空着是全书。"""
    from . import app_connect, book_app

    try:
        allowed = book_app._page_list(ask["pages"]) if ask.get("pages") else ()
    except (argparse.ArgumentTypeError, TypeError):
        raise app_connect._refused("页的写法不对，要像 1-3,5 这样。", HTTPStatus.BAD_REQUEST) from None
    try:
        if folder is not None:
            with book_app.reading(folder) as store:
                return suggest(store.read_original_bytes(book_app.ORIGINAL_ID), allowed)
        picked = desk.picked
        if not picked or ask.get("pdf") != picked["id"]:
            raise app_connect._refused("请先点选一份原书。")
        return suggest(picked["pdf"], allowed)
    except PdfRenderError as exc:
        raise app_connect._refused(f"{exc}。") from exc


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"suggest_trial": look_suggest}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {}
USAGE: dict[str, str] = {}  # 没有命令行动作；book_app.more() 要的两张表给空的
ACTIONS: dict[str, Callable[..., int]] = {}
