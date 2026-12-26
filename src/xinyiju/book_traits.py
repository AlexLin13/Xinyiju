"""这本书的页面长什么样：只看本机已有的东西，不联网、不识字、不建书、不发请求。

没花钱以前看 PDF 自己带的：有没有文字层、扫描图的精细程度、字行的样子、用哪几种文字、页脚像注的行、横页。
试读以后再添上照录里实有的：原注、表、复看仍拿不准的、没抄出来的。
每一页各说各的，难的页一页一页列出来，不拿平均数盖过去；看不出的写进“不知道”，不猜。读到的字当场用完，不存、不给模型。
"""

from __future__ import annotations

import functools
import re
from collections import Counter
from typing import Any

from . import d_draft as d
from . import d_phase, trial_pages
from .page_images import _render_lock, open_pdf_info

MOST_PAGES = 60  # 一次最多看几页，长书均匀抽（待试验）
COARSE, FINE = 150, 250  # 扫描图每英寸几个点：低于前一个算糊，到后一个算清楚（待试验）
MANY_NOTES = 4           # 一页有这么多条像注的算注多（待试验）
CLEAR, HARD, UNSURE, SPARSE = "清楚", "难", "说不准", "字少"
_NOTE = re.compile(r"^\s*(?:\d{1,3}[.)\]]?\s+\S|[*†‡§]\s*\S|[¹²³⁰⁴-⁹]+\s*\S|\[\d{1,3}\]\s*\S)")
_SCRIPTS = (("拉丁字母", re.compile(r"[A-Za-zÀ-ɏ]")), ("西里尔字母", re.compile(r"[Ѐ-ӿ]")), ("希腊字母", re.compile(r"[Ͱ-Ͽἀ-῿]")),
            ("假名", re.compile(r"[぀-ヿ]")), ("汉字", re.compile(r"[㐀-鿿]")), ("谚文", re.compile(r"[가-힯]")),
            ("阿拉伯字母", re.compile(r"[؀-ۿ]")), ("希伯来字母", re.compile(r"[֐-׿]")))


def _page(doc: Any, number: int) -> dict[str, Any]:
    """一页看得出的几样。"""
    import pypdfium2.raw as raw

    page = doc[number - 1]
    try:
        text = page.get_textpage()
        try:
            words = text.get_text_bounded()
        finally:
            text.close()
        wide, high = page.get_size()
        seen = trial_pages.read_text(words)
        dots = None
        if seen.kind == trial_pages.NO_TEXT:
            for x in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=2):
                left, bottom, right, top = x.get_bounds()
                if (right - left) * (top - bottom) * 2 >= wide * high:  # 盖住半页以上的才当是扫描的底图
                    dots = max(dots or 0, round(x.get_px_size()[0] * 72 / max(right - left, 1)))
    finally:
        page.close()
    lines = [x for x in words.splitlines() if x.strip()] if seen.kind != trial_pages.NO_TEXT else []
    foot = lines[len(lines) * 3 // 5:]
    letters = Counter({name: len(found) for name, mark in _SCRIPTS if (found := mark.findall("".join(lines)))})
    return {"page": number, "kind": seen.kind, "dots": dots, "wide": wide > high, "notes": sum(bool(_NOTE.match(x)) for x in foot), "letters": dict(letters)}


def _judge(p: dict[str, Any]) -> dict[str, Any]:
    """这一页归哪一类、为什么。难的理由有一条就算难。"""
    whole = sum(p["letters"].values())
    scripts = [k for k, n in p["letters"].items() if n * 10 >= whole]
    if {"假名", "汉字"} <= set(scripts):
        scripts.remove("汉字")  # 日文本来就两样混着写
    why = [*([f"扫描图约每英寸 {p['dots']} 点，偏糊"] if p["dots"] is not None and p["dots"] < COARSE else []),
           *(["短行多，像表、诗或者名单"] if p["kind"] == trial_pages.BROKEN_UP else []),
           *([f"页脚约有 {p['notes']} 条像注的"] if p["notes"] >= MANY_NOTES else []),
           *([f"{'、'.join(scripts)}混排"] if len(scripts) > 1 else []), *(["横着的页"] if p["wide"] else [])]
    if why:
        return {**p, "group": HARD, "why": why}
    if p["kind"] == trial_pages.NO_TEXT:
        said = "没有文字层，也找不到整页的扫描图" if p["dots"] is None else f"扫描图约每英寸 {p['dots']} 点{'，够清楚' if p['dots'] >= FINE else ''}；没有文字层，版式和注看不出"
        return {**p, "group": UNSURE, "why": [said]}
    if p["kind"] == trial_pages.PROSE:
        return {**p, "group": CLEAR, "why": ["有文字层，成段的正文"]}
    return {**p, "group": SPARSE, "why": [f"{p['kind']}，没有多少字"]}


@functools.lru_cache(maxsize=8)
def _look(pdf: bytes, allowed: tuple[int, ...]) -> tuple[dict[str, Any], ...]:
    import pypdfium2 as pdfium

    picked = allowed if len(allowed) <= MOST_PAGES else tuple(sorted({allowed[i * (len(allowed) - 1) // (MOST_PAGES - 1)] for i in range(MOST_PAGES)}))
    with _render_lock:
        doc = pdfium.PdfDocument(pdf)
        try:
            return tuple(_judge(_page(doc, n)) for n in picked)
        finally:
            doc.close()


def look(pdf: bytes, allowed: Any = ()) -> dict[str, Any]:
    """allowed 空着是全书。同一份书、同一个范围只看一次。"""
    every = range(1, open_pdf_info(pdf).page_count + 1)
    asked = tuple(sorted(set(allowed) & set(every) if allowed else every))
    return _told([dict(p) for p in _look(pdf, asked)], len(asked))


def _told(pages: list[dict[str, Any]], count: int, trial: dict[str, Any] | None = None) -> dict[str, Any]:
    groups = {g: [p["page"] for p in pages if p["group"] == g] for g in (CLEAR, HARD, UNSURE, SPARSE)}
    letters: Counter[str] = Counter()
    for p in pages:
        letters.update(p["letters"])
    layered = sum(p["kind"] != trial_pages.NO_TEXT for p in pages)
    unknown = [*([f"只抽看了 {len(pages)} 页，另外 {count - len(pages)} 页没有看"] if count > len(pages) else []),
               *([f"{len(pages) - layered} 页没有文字层，用的什么文字、注多不多、版式怎样，要试读以后才知道"] if layered < len(pages) and trial is None else []),
               *(["同一种字母分不出是哪国话"] if letters else []), "分不分栏、字有多小，程序看不出"]
    main = [k for k, n in letters.most_common() if n * 20 >= sum(letters.values())]
    words = f"看了 {len(pages)} 页：" + "，".join(f"{g} {len(n)} 页" for g, n in groups.items() if n) if pages else "还没有能看的页"
    if groups[HARD]:
        words += f"。难的是第 {trial_pages._spans(groups[HARD])} 页"
    return {"pages": pages, "count": count, "seen": len(pages), "groups": groups, "scripts": main, "note_lines": sum(p["notes"] for p in pages),
            "mixed": bool(groups[HARD]) and bool(groups[CLEAR]), "trial": trial, "unknown": unknown, "words": words + "。"}


def after_trial(store: Any, pdf: bytes, allowed: Any = ()) -> dict[str, Any]:
    """试读以后：把照录里实有的添进那几页。没有试读过的照原样。"""
    before = look(pdf, allowed)
    done = [p for p in d_phase.phases(store) if p.kind == d_phase.TRIAL and p.result_version_id is not None]
    if not done:
        return before
    from .d_deliver import open_questions, read_snapshot
    from .front_desk import read_by

    snap, wrote = read_snapshot(store, done[-1].result_version_id), read_by(store)
    left, lost = open_questions(snap), set(snap["pending_pages"])
    unsure = Counter(p for q in left for p in set(q["pages"]))
    found, pages = {}, {p["page"]: p for p in before["pages"]}
    copied = d.transcripts(store)
    for pid in done[-1].pages:
        blocks = copied[pid].content["blocks"] if pid in copied else []
        roles = Counter(b["role"] for b in blocks)
        why = [*(["没有抄出来"] if pid in lost or pid not in copied else []), *([f"有 {unsure[pid]} 处疑问没有着落"] if unsure[pid] else []),
               *([f"有 {roles['原注']} 条原注"] if roles["原注"] >= MANY_NOTES else []), *([f"有 {roles['表']} 张表"] if roles["表"] else [])]
        number = int(pid[1:])
        found[pid] = {"page": number, "model": wrote.get(pid), "notes": roles["原注"], "tables": roles["表"], "unsure": unsure[pid], "copied": bool(blocks), "why": why}
        was = pages.get(number) or {"page": number, "kind": trial_pages.NO_TEXT, "dots": None, "wide": False, "notes": 0, "letters": {}, "group": UNSURE, "why": []}
        if why:
            pages[number] = {**was, "group": HARD, "why": [*(was["why"] if was["group"] == HARD else []), *(f"试读：{x}" for x in why)]}
        elif was["group"] == UNSURE and blocks:
            pages[number] = {**was, "group": CLEAR, "why": ["试读抄出来了，没有留下拿不准的"]}
    did: dict[str, set[str]] = {}  # 哪道工序真由谁办成过；照录另有逐页的
    for name, ref in store.conn.execute("SELECT DISTINCT process_name, model_name FROM work_orders WHERE status = 'completed'"):
        did.setdefault(name, set()).add(ref)
    trial = {"did": {k: sorted(v) for k, v in did.items()}, "pages": list(found.values()), "unsure": len(left), "lost": sorted(int(p[1:]) for p in lost & set(done[-1].pages))}
    return _told([pages[n] for n in sorted(pages)], max(before["count"], len(pages)), trial)
