"""把某一版书稿排成导出用的内容：卷首、目录、导读、正文、原注、AI 注、书末说明和要带的图。

从书库和那一版的制作依据直接取，不解析已经发布的网页；只读，不写任何东西。HTML 和 EPUB 共用这一份内容，装法在 export_files。
认记号、编 AI 注、排目录和书末说明用的是网页生成那一方现成的办法；核对在 takeaway_check，另走一条路，不用这里的。
所有链接一律写成“#位置”，分不分文件由装法决定。
"""
# 依 GNU AGPLv3 第 7 条，这里写进导出书的说明文字另有附加许可，见 docs/许可/附加许可.txt。

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import e_store, e_web, front_desk, n_state, r_state, search
from .d_deliver import read_snapshot
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT

ZH, SCAN, SOURCE = "zh", "scan", "source"  # 纯中文、中文加整页扫描、中文加原文
_MARKS = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
_PART_BLOCKS = 200  # 一个文件里最多放几块，免得阅读软件翻不动
_PAGE_LINK = re.compile(r'<a class="page-link" href="pages/page-(\d+)\.png">([^<]*)</a>')


class CannotExport(ValueError):
    """这一版排不出来；话是说给读者听的。"""


@dataclass(frozen=True)
class Picture:
    """要带的一张图：多大先说清，字节到写的时候才读。"""

    size: int
    load: Callable[[], bytes]


@dataclass
class Part:
    name: str
    html: str


@dataclass
class Doc:
    title: str
    author: str
    version: str
    content: str
    cover: str            # 封面那一页的内容
    head: str             # 书名页
    nav: str              # 目录的列表
    parts: list[Part]     # 书名页和目录以后的各部分，照阅读先后
    pictures: dict[str, Picture] = field(default_factory=dict)


@dataclass
class _Source:
    record: dict[str, Any]
    full: dict[str, Any]
    snapshot: dict[str, Any]
    book: Any             # e_web 核过的输入
    noted: n_state.Annotations


def facts(store: Any, version: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """那一版的发布记录和制作依据；缺一样就不导。"""
    record = search.web_record(store, version)
    full = r_state.basis_of(store, record["production_id"])
    if full is None or not full.get("page_config") or "目录" not in full.get("basis", {}):
        raise CannotExport("缺少制作依据，不能核对这一版，未导出")
    return record, full


def _gather(store: Any, version: str) -> _Source:
    record, full = facts(store, version)
    states = {sid: {k: s[k] for k in ("state", "translation_version_id")} for sid, s in full["states"].items()}
    draft = read_snapshot(store, full["draft_version_id"])
    versions = [states[s["segment_id"]]["translation_version_id"] for s in draft["segments"]]
    snapshot = r_state.with_marks(store, draft, versions, full["marks"], full["closed_gaps"], full["revision"])
    basis = full["basis"]
    try:
        noted = n_state.annotations_of(store, basis)
        book = e_web._check_input(store, snapshot, states, full["figures"])
        book.aside, book.by_reader = frozenset(full["aside"]), snapshot.get("by_reader", {})
        e_web._place_ai_notes(book, noted.notes)
    except e_web.WebBuildError as exc:
        raise CannotExport(f"这一版书稿排不出来：{exc}") from exc
    book.loose = frozenset(basis.get("待定位", ()))
    book.run_in = frozenset(row["segment_id"] for row in basis["目录"] if row["text"] is not None)
    return _Source(record, full, snapshot, book, noted)


def _pictures(store: Any, src: _Source) -> tuple[dict[str, Picture], dict[str, str], dict[int, str]]:
    """原页图和裁图：（名字 → 图，图的段号 → 名字，原书第几页 → 名字）。原页图取书内原件，裁图取那一版核过散列的那一张。"""
    sizes = {r.original_id: r.size_bytes for r in store.list_originals()}
    pictures: dict[str, Picture] = {}
    pages: dict[int, str] = {}
    for page in src.book.pages:
        number, original, digest = page["source_page_no"], page["page_image_original_id"], page["sha256"]

        def load(original: str = original, digest: str = digest, number: int = number) -> bytes:
            data = store.read_original_bytes(original)
            if hashlib.sha256(data).hexdigest() != digest:
                raise CannotExport(f"原书第 {number} 页的原页图和当初记下的不一样，没有导出")
            return data

        pages[number] = f"images/page-{number:04d}.png"
        pictures[pages[number]] = Picture(sizes[original], load)

    figures: dict[str, str] = {}
    folder = e_store.web_dir(store) / src.record["web_version"]
    for n, segment in enumerate((s for s in src.book.segments if s["role"] == "图"), start=1):
        sid = segment["segment_id"]
        if src.full["figures"][sid] == "整页":
            figures[sid] = pages[src.book.page_no[segment["figure_page_id"]]]
            continue
        name = f"figures/figure-{n:04d}.png"

        def crop(name: str = name) -> bytes:
            data = (folder / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != src.record["files"][name]:
                raise CannotExport(f"阅读版 {src.record['web_version']} 的 {name} 和出的时候不一样，没有导出；请先修复这一版")
            return data

        figures[sid] = f"images/figure-{n:04d}.png"
        pictures[figures[sid]] = Picture((folder / name).stat().st_size, crop)
    return pictures, figures, pages


# --- 段里的字 ---


class _Writer:
    def __init__(self, src: _Source, content: str, figures: dict[str, str]) -> None:
        self.src, self.book, self.content, self.figures = src, src.book, content, figures
        self.refs: list[tuple[str, str]] = []  # 可点的原注号：（所在段, 指到的原注）

    def tokens(self, sid: str, text: str, *, source: bool) -> list[tuple[str, str]]:
        """切成（"t", 字）和（"h", 写好的记号）两样，表格分格时只切字。"""
        out: list[tuple[str, str]] = []

        def marked(piece: str) -> None:
            pos = 0
            for m in _MARKS.finditer(piece):
                out.append(("t", piece[pos:m.start()]))
                out.append(("h", self.note(sid, m[1], source) if m[1] is not None else self.gap(self.book.gap_page[m[2]])))
                pos = m.end()
            out.append(("t", piece[pos:]))

        pos = 0
        for end, n in [] if source else self.book.ai_at.get(sid, []):
            marked(text[pos:end])
            left = "（待定位）" if self.book.ai_notes[n - 1].note_id in self.book.loose else ""
            out.append(("h", f'<a class="ref ai" id="ai-ref-{n}" epub:type="noteref" href="#ai-{n}"><sup>AI注{n}{left}</sup></a>'))
            pos = end
        marked(text[pos:])
        # 两个注号紧挨着的，后一个隔开一点，不然“AI注2”和“2”连成一个数
        before = False
        for i, (kind, value) in enumerate(out):
            if value:
                ref = kind == "h" and re.match(r'<\w+ class="(src-)?ref\b', value) is not None
                if ref and before:
                    out[i] = (kind, value.replace('class="', 'class="next ', 1))
                before = ref
        return out

    def note(self, sid: str, target: str, source: bool) -> str:
        paired = target in self.book.by_id
        words = e_web._printed(self.book, target, paired)
        if source:
            return f'<sup class="src-ref">{words}</sup>'
        if not paired:
            return f'<sup class="ref-dead">{words}</sup>'
        self.refs.append((sid, target))
        return f'<a class="ref" id="ref-{len(self.refs)}" epub:type="noteref" href="#{self.book.anchor[target]}"><sup>{words}</sup></a>'

    def gap(self, page: int) -> str:
        if self.content == SCAN:
            return f'<a class="gap" href="#page-{page}">{UNNUMBERED_GAP_TEXT}</a>'
        return f'<span class="gap">{UNNUMBERED_GAP_TEXT}</span>'

    def block(self, sid: str, text: str, tag: str, css: str, *, table: bool, source: bool = False) -> str:
        tokens = self.tokens(sid, text, source=source)
        more = ' lang="und" xml:lang="und"' if source else ""
        if not table:
            body = "".join(e_web._esc(v) if k == "t" else v for k, v in tokens)
            return f'<{tag} class="{css}"{more}>{body}</{tag}>'
        rows: list[list[list[str]]] = [[[]]]
        for kind, value in tokens:
            if kind == "h":
                rows[-1][-1].append(value)
                continue
            for i, line in enumerate(value.split("\n")):
                if i:
                    rows.append([[]])
                for j, cell in enumerate(line.split("\t")):
                    if j:
                        rows[-1].append([])
                    rows[-1][-1].append(e_web._esc(cell))
        cells = [["".join(c) for c in row] for row in rows]
        while len(cells) > 1 and not any(cells[-1]):
            cells.pop()
        width = max(map(len, cells))
        body = "".join(f"<tr>{''.join(f'<td>{c}</td>' for c in row + [''] * (width - len(row)))}</tr>" for row in cells)
        return f'<table class="{css}"{more}><tbody>{body}</tbody></table>'

    def lines(self, segment: dict[str, Any], tag: str) -> str:
        """一段里除图和注号标题以外的：没译成的话、就位文字、对照的原文。"""
        sid, table = segment["segment_id"], segment["role"] == "表"
        state = self.book.states[sid]
        out = '<p class="untranslated">这一段没有译成</p>' if state == "没译成" else ""
        out += self.block(sid, self.book.shown[sid], tag, "text", table=table)
        if self.content == SOURCE and state not in ("无文字", "没译成", "不译"):
            out += self.block(sid, segment["text"], "div", "src-text", table=table, source=True)
        return out

    def open(self, segment: dict[str, Any], tag: str, css: str = "seg", more: str = "") -> str:
        sid = segment["segment_id"]
        return (f'<{tag} class="{css}" id="{self.book.anchor[sid]}" data-seg="{e_web._attr(sid)}"'
                f' data-role="{segment["role"]}" data-state="{self.book.states[sid]}"{more}>')

    def plain_segment(self, segment: dict[str, Any], heading: int) -> str:
        sid = segment["segment_id"]
        if segment["role"] == "图":
            caption = "" if self.book.states[sid] == "无文字" else f"<figcaption>{self.lines(segment, 'div')}</figcaption>"
            number = self.book.page_no[segment["figure_page_id"]]
            return (f'{self.open(segment, "figure")}<img class="figure" src="{self.figures[sid]}" alt="原书第 {number} 页的图"/>'
                    f"{caption}</figure>")
        tag = "div"
        if segment["role"] == "标题" and sid not in self.book.run_in:
            tag = f"h{heading}" if heading else "p"  # 不进目录的题名（书名页）不算一级标题
        return f'{self.open(segment, "div")}{self.lines(segment, tag)}</div>'


# --- 各部分 ---


def _nav(entries: list[tuple[int, str, str, str]]) -> str:
    """entries：（第几层，位置，字，类）。层层套 ol；跳级的挂在上一项底下。"""
    out, depth = [], 0
    for level, anchor, words, css in entries:
        level = min(level, depth + 1)
        if level > depth:
            out.append("<ol>")
        else:
            out.append("</li>" + "</ol></li>" * (depth - level))
        depth = level
        mark = f' class="{css}"' if css else ""
        out.append(f'<li><a{mark} href="#{anchor}">{words}</a>')
    out.append("</li></ol>" * depth)
    return "".join(out)


def _rewrite_page_links(html: str, content: str) -> str:
    """网页里翻原页的链接：带扫描的指到那一页的扫描图，不带的写成字；“看原书第几页”看不了的整句不留。"""
    def swap(m: re.Match[str]) -> str:
        if content == SCAN:
            return f'<a href="#page-{int(m[1])}">{m[2]}</a>'
        return "" if m[2].startswith("看") else f"<span>{m[2]}</span>"

    return _PAGE_LINK.sub(swap, html)


def compose(store: Any, version: str, content: str) -> Doc:
    """排出一版书要带的全部内容。content 是 ZH、SCAN、SOURCE 之一。"""
    src = _gather(store, version)
    book, full, noted = src.book, src.full, src.noted
    basis, title = full["basis"], full["title"]
    front, said_then = basis.get("题名区", {}), basis.get("注和导读的交代")  # 书末那两句照出这一版时钉下的；没做这道工艺的没有
    author = front.get("作者") or ((front_desk.scouted(store) or {}).get("author") or "").strip()
    not_yet = tuple(k for k in ("AI 注", "导读") if k in basis.get("欠着", ()))
    pictures, figures, page_names = _pictures(store, src)
    write = _Writer(src, content, figures)

    try:
        rows = e_web._layers_of(book, basis["目录"])
    except e_web.WebBuildError as exc:
        raise CannotExport(f"这一版目录排不出来：{exc}") from exc
    heading = {sid: min(level + 1, 6) for level, sid, _ in rows}
    for row in basis["目录"]:
        if row.get("连着") and row["segment_id"] in heading:
            heading[row["连着"]] = heading[row["segment_id"]]
    tops = {sid for level, sid, _ in rows if level == 1}

    main = [s for s in book.segments if s["role"] != "原注" and s["segment_id"] not in book.aside]
    aside = [s for s in book.segments if s["segment_id"] in book.aside]
    notes = [s for s in book.segments if s["role"] == "原注" and s["segment_id"] not in book.aside]

    # 先照阅读先后把各段的字写出来，注号才编得齐；回跳的链接要等全书编完号才知道
    numbers = [p["source_page_no"] for p in book.pages]
    pending = sorted(book.page_no[p] for p in src.snapshot["pending_pages"])
    body: list[Part] = []
    blocks: list[str] = []
    count = 0

    def cut() -> None:
        nonlocal count
        if blocks:
            mark = ' id="text"' if not body else ""
            body.append(Part(f"text-{len(body) + 1:03d}", f'<div class="book"{mark}>{"".join(blocks)}</div>'))
            blocks.clear()
            count = 0

    def lost(number: int) -> str:
        words = "没有抄出来，这里缺译" if content == SCAN else "没有抄出来"
        return f'<div class="lost-page" data-page="{number}"><p class="lost">原书第 {number} 页{words}</p></div>'

    waiting = sorted(numbers) if content == SCAN else list(pending)
    carried: set[int] = set()  # 前面开始、延续到这一页的译文

    def pages_before(limit: int | None) -> None:
        nonlocal count
        while waiting and (limit is None or waiting[0] <= limit):
            number = waiting.pop(0)
            if content != SCAN:
                blocks.append(lost(number))
                continue
            note = '<p class="carried">本页开头的内容接在前面开始的那一段译文里</p>' if number in carried else ""
            blocks.append(f'<figure class="scan" id="page-{number}" data-page="{number}"><img class="scan" src="{page_names[number]}" '
                          f'alt="原书第 {number} 页扫描"/><figcaption>原书第 {number} 页</figcaption></figure>{note}')
            if number in pending:
                blocks.append(lost(number))
            count += 1

    for segment in main:
        sid, first = segment["segment_id"], book.page_nos(segment)[0]
        if sid in tops or count >= _PART_BLOCKS:
            cut()
        carried.update(n for n in book.page_nos(segment) if n > first)
        pages_before(first)
        blocks.append(write.plain_segment(segment, heading.get(sid, 0)))
        count += 1
    pages_before(None)
    cut()

    def inner(segment: dict[str, Any]) -> str:
        if segment["role"] == "原注":
            return write.lines(segment, "div")
        return write.plain_segment(segment, heading.get(segment["segment_id"], 0))

    aside_made = [(s, inner(s)) for s in aside]
    notes_made = [(s, inner(s)) for s in notes]

    def note_block(segment: dict[str, Any], words: str) -> str:
        back = []
        for n, (source, target) in enumerate(write.refs, start=1):
            if target == segment["segment_id"]:
                origin = book.by_id[source]
                back.append(f'<a class="back-link" href="#ref-{n}">{e_web._note_name(origin) if origin["role"] == "原注" else "正文"}</a>')
        tail = f'<p class="back">跳回引用处：{"、".join(back)}</p>' if back else ""
        return (f'{write.open(segment, "div", "seg note", " epub:type=\"footnote\"")}{e_web._note_head(segment)}{words}{tail}</div>')

    parts: list[Part] = []
    if noted.guide is not None:
        by = "，读者改定" if noted.guide.by == "读者" else ""
        words = "".join(f'<div class="guide-text">{e_web._esc(x)}</div>' for x in noted.guide.paragraphs)
        parts.append(Part("guide", f'<div class="guide" id="guide"><h2>导读（AI 写的{by}，可以跳过）</h2>{words}</div>'))
    parts += body
    if aside:
        made = "".join(note_block(s, words) if s["role"] == "原注" else words for s, words in aside_made)
        parts.append(Part("aside", f'<div class="aside" id="aside"><h2>没有译的部分</h2>{made}</div>'))
    if notes:
        parts.append(Part("notes", f'<div class="notes" id="notes"><h2>原注</h2>{"".join(note_block(*x) for x in notes_made)}</div>'))
    if book.ai_notes:
        made = []
        for n, note in enumerate(book.ai_notes, start=1):
            source = book.by_id[note.segment_id]
            where = e_web._note_name(source) if source["role"] == "原注" else "正文"
            by = "，读者改定" if note.by == "读者" else ""
            loose = '<p class="loose">待定位：这一段的译文后来改过，原来挂的地方定不准了，暂放在段末。</p>' if note.note_id in book.loose else ""
            made.append(f'<div class="ai-note" id="ai-{n}" data-note="{e_web._attr(note.note_id)}" epub:type="footnote">'
                        f'<h3 class="note-head">AI 注 <span class="note-no">{n}</span>{by}</h3><div class="note-text">{e_web._esc(note.text)}</div>'
                        f'{loose}<p class="back">跳回引用处：<a class="back-link" href="#ai-ref-{n}">{where}</a></p></div>')
        parts.append(Part("ai-notes", f'<div class="ai-notes" id="ai-notes"><h2>AI 注</h2>{"".join(made)}</div>'))
    if empty := "".join(e_web._empty_pages(src.snapshot, book)):
        parts.append(Part("empty", f'<div id="empty">{_rewrite_page_links(empty, content)}</div>'))
    about = "".join(e_web._about(src.snapshot, book, pending, said_then, None,
                                 lambda items, origins: e_web._titled_about(book, items, title, front, not_yet, origins)))
    about = _rewrite_page_links(about, content).replace("<ul></ul>", "没有")
    this = (f'<div class="this-copy"><p>取自阅读版 {version}。图里可能有原书的字，不能当作匿名的。'
            f"这是供阅读的成品，不是书的备份，不能接着翻译、修订或者对账。</p></div>")
    parts.append(Part("about", about + this))

    cover = page_names[min(numbers)]
    esc = e_web._esc
    cover_html = (f'<img class="cover" src="{cover}" alt="原书首页"/><p class="cover-title">{esc(title)}</p>'
                  + (f'<p class="cover-author">{esc(author)}</p>' if author else ""))
    scope = (f'<p class="scope">这一份只有正文。选了的{esc("、".join(not_yet))}还没有办齐，不在这一份里。</p>' if not_yet else "")
    said = said_then or {}
    head = (f'<header class="front"><h1 class="book-title">{esc(title)}</h1>{"".join(e_web._byline(front))}'
            f'<p class="notice">本书由 AI 翻译{"并加注" if noted.notes else ""}，建议联网查证{f"。{esc(said["样书"])}" if "样书" in said else ""}</p>'
            f"{scope}</header>")

    entries: list[tuple[int, str, str, str]] = []
    if noted.guide is not None:
        entries.append((1, "guide", "导读", ""))
    entries += [(level, book.anchor[sid], words or "（无题）", "toc-link") for level, sid, words in rows]
    if not rows and body:
        entries.append((1, "text", "正文", ""))
    for part, anchor, words in (("aside", "aside", "没有译的部分"), ("notes", "notes", "原注"), ("ai-notes", "ai-notes", "AI 注"),
                                ("empty", "empty", "没有正文的页"), ("about", "about", "关于这个中文版")):
        if any(p.name == part for p in parts):
            entries.append((1, anchor, words, ""))
    return Doc(title, author, version, content, cover_html, head, _nav(entries), parts, pictures)
