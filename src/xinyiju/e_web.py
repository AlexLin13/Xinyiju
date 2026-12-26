"""拼出一版网页的全部文件。

只读书库，交回“相对路径 → 字节”，不写盘、不发布。网页的结构在这里定，e_check 照同一套约定另写一遍来核：
一个 index.html，样式和脚本都写在里面；旁边放原页图和裁图。同样的输入逐字节相同，
所以不取时间、随机数、机器路径、书号和制作号。

输入不齐、对不上就抛 WebBuildError，点名哪一段、原书第几页，不硬拼。

AI 注和导读由调用的人给（edition.Edition 的 notes、guide），said 是书末“AI 注”“导读”两项照实写的话。
三样都不给的是没做这道工艺的老书，拼出来和从前逐字节相同；样式只在用得着时另添。

web_format 是网页的格式号，见 e_publish：LAYERED 起目录照层级排、卷首有两处捷径、先读的正文写明缺什么；
TITLED 起目录不另编号、章号和章名并成一条，卷首写原书名和作者，有导读、AI 注的另给入口，书末说明换了次序。
从前各号的拼法一字不许动，旧版丢了要照它逐字节重做。
"""
# 依 GNU AGPLv3 第 7 条，这里写进网页书的样式、脚本和说明文字另有附加许可，见 docs/许可/附加许可.txt。

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from . import sources
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .d_deliver import open_questions
from .models import (
    GAP_MARKER_RE,
    MALFORMED_MARKER_RE,
    NOTE_MARKER_RE,
    UNNUMBERED_GAP_TEXT,
    check_translation_markers,
)
from .page_images import PdfRenderError, crop_figure
from .registry import FIGURE_MODES, WEB_ENTRY_FILE, WEB_SEGMENT_STATES, WEB_SEGMENT_STATES_WITHOUT_TRANSLATION
from .storage import StorageError

_ROLES = ("正文", "标题", "原注", "表", "图")
_PROOFREAD_DONE = ("没发现疑问", "有疑问", "复看后仍拿不准")
_MARKER_RE = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
LAYERED = 5  # 从这一号起，目录照层级套，卷首有捷径，先读的正文写明缺什么
TITLED = 6   # 从这一号起，章号章名并成一条，卷首写原书名和作者，书末说明换了次序


class WebBuildError(RuntimeError):
    """给的底本、译文、各段状态或图的放法不齐、对不上；文字里点名是哪一段、原书第几页。"""


# --- 转义 ---


def _esc(text: str) -> str:
    """文字照字显示。回车写成字符引用，裸写会被浏览器当成换行。"""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\r", "&#13;")


def _attr(text: str) -> str:
    return _esc(text).replace('"', "&quot;")


def _require_storable(text: str, where: str) -> None:
    if "\x00" in text:
        raise WebBuildError(f"{where}含有 U+0000，浏览器存不住这个字")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise WebBuildError(f"{where}含有写不成 UTF-8 的字：{exc}") from exc


def _page_file(page_no: int) -> str:
    return f"pages/page-{page_no:04d}.png"


def _page_link(page_no: int, words: str) -> str:
    return f'<a class="page-link" href="{_page_file(page_no)}">{words}</a>'


# --- 核对输入 ---


@dataclass
class _Book:
    """核过的输入，各处查同一份。"""

    pages: list[dict[str, Any]]
    page_no: dict[str, int]  # 页号 → 原书第几页
    segments: list[dict[str, Any]]
    by_id: dict[str, dict[str, Any]]
    anchor: dict[str, str]  # 段号 → 段外框的 id
    gap_page: dict[str, int]  # 缺口号 → 原书第几页
    states: dict[str, str]
    shown: dict[str, str]  # 段号 → 就位文字（还带记号）
    aside: frozenset[str] = frozenset()  # 照委托不译、收在书末的段
    images: dict[str, str] = field(default_factory=dict)  # 图的段号 → 图片文件
    by_reader: dict[str, list[str]] = field(default_factory=dict)  # 段号 → 读者改定的是译文、原文，还是都是
    run_in: frozenset[str] = frozenset()  # 段首兼着题名的段：整段照正文排，只有目录取那几个字
    loose: frozenset[str] = frozenset()  # 挂不住、等着重新定位的 AI 注
    refs: list[tuple[str, str]] = field(default_factory=list)  # 就位文字里的可点注号，依次为（所在段, 指到的原注）
    ai_notes: list[Any] = field(default_factory=list)  # AI 注，照记号在书里出现的先后；第几条就写几
    ai_at: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # 段号 → （记号插在就位文字的第几个字以后, 第几条）

    def page_nos(self, segment: dict[str, Any]) -> list[int]:
        return [self.page_no[p] for p in segment["pages"]]

    def where(self, segment: dict[str, Any]) -> str:
        nos = "、".join(str(self.page_no.get(p, p)) for p in segment["pages"])
        return f"段 {segment['segment_id']}（原书第 {nos} 页）"


def _check_text(book: _Book, segment: dict[str, Any], text: str, what: str) -> None:
    """文字里的每个记号都得有着落。"""
    where = f"{book.where(segment)}的{what}"
    _require_storable(text, where)
    malformed = [m.group(0) for m in MALFORMED_MARKER_RE.finditer(text)]
    if malformed:
        raise WebBuildError(f"{where}里有坏记号：{malformed}")
    if UNNUMBERED_GAP_TEXT in text:
        raise WebBuildError(f"{where}里有没编号的{UNNUMBERED_GAP_TEXT}")
    for gap_id in GAP_MARKER_RE.findall(text):
        if gap_id not in book.gap_page:
            raise WebBuildError(f"{where}里的缺口号 {gap_id} 在底本的缺口里找不到")
    for target in NOTE_MARKER_RE.findall(text):
        if target in book.by_id and book.by_id[target]["role"] != "原注":
            raise WebBuildError(f"{where}里的注号指到 {target}，它的身份是{book.by_id[target]['role']}，不是原注")


_NOT_ASKED, EMPTIED = "没委托", "读者删去"


def _translation(store: Any, book: _Book, segment: dict[str, Any], version_id: Any, confirmed: list[str] | None) -> str:
    """confirmed：读者改过注号、点过头的，以他确认后的有效记号为准，不再和原文比。"""
    where = book.where(segment)
    if not isinstance(version_id, int) or isinstance(version_id, bool):
        raise WebBuildError(f"{where}记着有译文，却没写明用哪一版")
    record = store.get_artifact_by_version_id(version_id)
    if record is None:
        raise WebBuildError(f"{where}的译文版本 {version_id} 取不出来")
    if (record.artifact_kind, record.artifact_id) != ("translation", segment["segment_id"]):
        raise WebBuildError(f"{where}：版本 {version_id} 是 {record.artifact_id} 的 {record.artifact_kind}，不是这一段的译文")
    text = record.content.get("translation")
    if not isinstance(text, str) or not text.strip():
        raise WebBuildError(f"{where}的译文版本 {version_id} 是空的")
    _check_text(book, segment, text, "译文")
    markers = check_translation_markers(segment["text"] if confirmed is None else "".join(confirmed), text)
    if not markers.ok:
        raise WebBuildError(f"{where}的译文和原文记号对不上：{'；'.join(markers.errors)}")
    return text


def _check_input(store: Any, snapshot: dict[str, Any], states: dict[str, dict], figure_modes: dict[str, str]) -> _Book:
    pages, segments = snapshot["pages"], snapshot["segments"]
    book = _Book(
        pages=pages,
        page_no={p["page_id"]: p["source_page_no"] for p in pages},
        segments=segments,
        by_id={s["segment_id"]: s for s in segments},
        anchor={s["segment_id"]: f"s-{n}" for n, s in enumerate(segments, start=1)},
        gap_page={},
        states={},
        shown={},
    )
    if not pages:
        raise WebBuildError("底本里一页也没有")
    if len(book.page_no) != len(pages) or len(set(book.page_no.values())) != len(pages):
        raise WebBuildError("底本的应办页单里有重复的页")
    if len(book.by_id) != len(segments):
        raise WebBuildError("底本的全书次序里有重复的段")
    for page in pages:
        if page["page_id"] not in snapshot["page_progress"]:
            raise WebBuildError(f"原书第 {page['source_page_no']} 页没有办理记录")
    for page_id in snapshot["pending_pages"]:
        if page_id not in book.page_no:
            raise WebBuildError(f"没抄出来的页 {page_id} 不在应办页单里")
    for gap in snapshot["gaps"]:
        if gap["page_id"] not in book.page_no:
            raise WebBuildError(f"缺口 {gap['gap_id']} 所在的页 {gap['page_id']} 不在应办页单里")
        book.gap_page[gap["gap_id"]] = book.page_no[gap["page_id"]]

    extra = sorted(set(states) - set(book.by_id))
    if extra:
        raise WebBuildError(f"各段状态里有底本没有的段：{extra}")
    figures = {s["segment_id"] for s in segments if s["role"] == "图"}
    extra = sorted(set(figure_modes) - figures)
    if extra:
        raise WebBuildError(f"图的放法里有不是图的段：{extra}")

    for segment in segments:
        sid, where = segment["segment_id"], book.where(segment)
        if not segment["pages"] or any(p not in book.page_no for p in segment["pages"]):
            raise WebBuildError(f"{where}说不清在哪一页")
        if segment["role"] not in _ROLES:
            raise WebBuildError(f"{where}的身份不认识：{segment['role']!r}")
        _require_storable(segment["note_no"], f"{where}的印刷注号")
        _check_text(book, segment, segment["text"], "原文")
        if sid in figures:
            if figure_modes.get(sid) not in FIGURE_MODES:
                raise WebBuildError(f"{where}是图，放法没写明是{'还是'.join(FIGURE_MODES)}：{figure_modes.get(sid)!r}")
            if segment.get("figure_page_id") not in book.page_no:
                raise WebBuildError(f"{where}是图，图所在的页 {segment.get('figure_page_id')!r} 不在应办页单里")

        item = states.get(sid)
        if item is None:
            raise WebBuildError(f"{where}没有写明办到哪一步")
        state, version_id = item.get("state"), item.get("translation_version_id")
        if state not in WEB_SEGMENT_STATES:
            raise WebBuildError(f"{where}的状态不认识：{state!r}")
        if (state == "无文字") != (not segment["text"].strip()):
            raise WebBuildError(f"{where}的状态是{state}，和原文有没有字对不上")
        if state not in WEB_SEGMENT_STATES_WITHOUT_TRANSLATION:
            shown = _translation(store, book, segment, version_id, snapshot.get("reader_marks", {}).get(sid))
        elif version_id is not None:
            raise WebBuildError(f"{where}{state}，却带着译文版本 {version_id}")
        else:
            shown = segment["text"] if state in ("没译成", "不译") else ""
        book.states[sid], book.shown[sid] = state, shown
    return book


# --- 图片 ---


def _read_original(store: Any, original_id: Any, what: str) -> bytes:
    try:
        return store.read_original_bytes(original_id)
    except (StorageError, OSError, KeyError) as exc:
        raise WebBuildError(f"{what}读不出来：{exc}") from exc


def _image_files(
    store: Any, snapshot: dict[str, Any], book: _Book, figure_modes: dict[str, str], config: PageImageConfig,
    copy_pages: bool = True,
) -> dict[str, bytes]:
    """每页一张原页图；放法是裁图的，从原件另裁一张。顺手记下每张图用哪个文件。先读版不抄整页的，copy_pages 为假。"""
    files: dict[str, bytes] = {}
    for page in book.pages if copy_pages else ():
        no = page["source_page_no"]
        data = _read_original(store, page["page_image_original_id"], f"原书第 {no} 页的原页图")
        if hashlib.sha256(data).hexdigest() != page["sha256"]:
            raise WebBuildError(f"原书第 {no} 页的原页图和应办页单记的不一样")
        files[_page_file(no)] = data
    pdf: bytes | None = None
    # 改放整页的也占号，这样改一张图的放法，别的图不换名
    for n, segment in enumerate((s for s in book.segments if s["role"] == "图"), start=1):
        sid, no = segment["segment_id"], book.page_no[segment["figure_page_id"]]
        if figure_modes[sid] == "整页":
            book.images[sid] = _page_file(no)
            continue
        if pdf is None:
            pdf = _read_original(store, snapshot["original_id"], "原件")
        try:
            image = crop_figure(pdf, no, segment["figure_box"], config)
        except (PdfRenderError, ValueError, KeyError) as exc:
            raise WebBuildError(f"{book.where(segment)}的图裁不出来：{exc}") from exc
        book.images[sid] = f"figures/figure-{n:04d}.png"
        files[book.images[sid]] = image.png_bytes
    return files


# --- 文字和段 ---


def _inline(book: _Book, text: str, note: Callable[[str, bool], str], gap: Callable[[int], str]) -> str:
    """先切记号再转义：别的字照原样，注号和缺口交给 note、gap 写。"""
    out, pos = [], 0
    for m in _MARKER_RE.finditer(text):
        out.append(_esc(text[pos : m.start()]))
        out.append(note(m.group(1), m.group(1) in book.by_id) if m.group(1) is not None else gap(book.gap_page[m.group(2)]))
        pos = m.end()
    return "".join(out) + _esc(text[pos:])


def _printed(book: _Book, target: str, paired: bool) -> str:
    """书上印的注号；原注自己没有印刷注号的，写“注”。"""
    return _esc((book.by_id[target]["note_no"] or "注") if paired else target)


def _gap_link(page_no: int) -> str:
    return f'<a class="gap" href="{_page_file(page_no)}">{UNNUMBERED_GAP_TEXT}</a>'


def _place_ai_notes(book: _Book, notes: Any) -> None:
    """每条 AI 注的记号挂在哪个字后面，和全书怎样编号：照读者从上到下看到的先后。

    落点引文在译文里正好出现一次的，挂在它后面；找不到、不唯一、切断了记号的，这一段没有译文或者是表的，挂在段末。
    """
    main = [s["segment_id"] for s in book.segments if s["role"] != "原注" and s["segment_id"] not in book.aside]
    rest = [s["segment_id"] for s in book.segments if s["segment_id"] in book.aside]
    order = {sid: i for i, sid in enumerate(dict.fromkeys([*main, *rest, *book.by_id]))}
    placed = []
    for note in notes:
        sid = note.segment_id
        if sid not in order or not book.shown[sid]:
            raise WebBuildError(f"AI 注 {note.note_id} 要挂的段 {sid} 在书里没有，或者没有字")
        if not note.text.strip():
            raise WebBuildError(f"AI 注 {note.note_id} 是空的")
        _require_storable(note.text, f"AI 注 {note.note_id} ")
        text = book.shown[sid]
        end = len(text)
        first = text.find(note.quote) if note.quote else -1
        if first >= 0 and text.find(note.quote, first + 1) < 0 and book.by_id[sid]["role"] != "表" and book.states[sid] not in ("没译成", "不译"):
            at = first + len(note.quote)
            if not any(m.start() < at < m.end() for m in _MARKER_RE.finditer(text)):
                end = at
        placed.append((order[sid], end, note.note_id, note))
    for n, (_, end, _, note) in enumerate(sorted(placed, key=lambda x: x[:3]), start=1):
        book.ai_notes.append(note)
        book.ai_at.setdefault(note.segment_id, []).append((end, n))


def _shown_html(book: _Book, segment_id: str) -> str:
    """就位文字。配好的注号照先后编号记下来，书末跳回要用。AI 注的记号在自己的位置上，和原注的写法不同。"""

    def note(target: str, paired: bool) -> str:
        words = _printed(book, target, paired)
        if not paired:
            return f'<sup class="ref-dead">{words}</sup>'
        book.refs.append((segment_id, target))
        return f'<a class="ref" id="ref-{len(book.refs)}" href="#{book.anchor[target]}"><sup>{words}</sup></a>'

    text, out, pos = book.shown[segment_id], [], 0
    for end, n in book.ai_at.get(segment_id, []):
        out.append(_inline(book, text[pos:end], note, _gap_link))
        left = "（待定位）" if book.ai_notes[n - 1].note_id in book.loose else ""
        out.append(f'<a class="ref ai" id="ai-ref-{n}" href="#ai-{n}"><sup>AI注{n}{left}</sup></a>')
        pos = end
    return "".join(out) + _inline(book, text[pos:], note, _gap_link)


def _source_html(book: _Book, segment: dict[str, Any]) -> str:
    return _inline(
        book, segment["text"], lambda t, paired: f'<sup class="src-ref">{_printed(book, t, paired)}</sup>', _gap_link
    )


def _page_links(book: _Book, segment: dict[str, Any]) -> str:
    links = "".join(_page_link(no, f"看原书第 {no} 页") for no in book.page_nos(segment))
    fixed = book.by_reader.get(segment["segment_id"])
    mark = f'<p class="by-reader">{"和".join(fixed)}{"都" if len(fixed) > 1 else ""}是读者改定的</p>\n' if fixed else ""
    return f'{mark}<p class="page-links">{links}</p>'


def _segment_lines(book: _Book, segment: dict[str, Any]) -> list[str]:
    """段外框里除图和注号标题以外的几行：没译成的标记、就位文字、可展开的原文和翻原页。"""
    sid, role = segment["segment_id"], segment["role"]
    table = " table" if role == "表" else ""
    tag = "h2" if role == "标题" and sid not in book.run_in else "div"
    lines = ['<p class="untranslated">这一段没有译成</p>'] if book.states[sid] == "没译成" else []
    lines.append(f'<{tag} class="text{table}">{_shown_html(book, sid)}</{tag}>')
    if book.states[sid] in ("无文字", "不译"):  # 不译的放的就是原文，不用再展开一份
        return [*lines, _page_links(book, segment)]
    return [
        *lines,
        '<details class="src"><summary>原文</summary>',
        f'<div class="src-text{table}">{_source_html(book, segment)}</div>',
        _page_links(book, segment),
        "</details>",
    ]


def _open_tag(book: _Book, segment: dict[str, Any], tag: str, css: str = "seg") -> str:
    sid = segment["segment_id"]
    return (f'<{tag} class="{css}" id="{book.anchor[sid]}" data-seg="{_attr(sid)}"'
            f' data-role="{segment["role"]}" data-state="{book.states[sid]}">')


def _main_segment(book: _Book, segment: dict[str, Any]) -> Iterator[str]:
    if segment["role"] != "图":
        yield _open_tag(book, segment, "section")
        yield from _segment_lines(book, segment)
        yield "</section>"
        return
    sid = segment["segment_id"]
    yield _open_tag(book, segment, "figure")
    yield f'<img class="figure" src="{book.images[sid]}" alt="原书第 {book.page_no[segment["figure_page_id"]]} 页的图">'
    if book.states[sid] == "无文字":
        yield _page_links(book, segment)
    else:
        yield "<figcaption>"
        yield from _segment_lines(book, segment)
        yield "</figcaption>"
    yield "</figure>"


def _lost_page(page_no: int) -> Iterator[str]:
    yield '<section class="lost-page">'
    yield f'<p class="lost">原书第 {page_no} 页没有抄出来</p>'
    yield f'<p class="page-links">{_page_link(page_no, f"看原书第 {page_no} 页")}</p>'
    yield "</section>"


def _main(book: _Book, pending: list[int], ident: str = "") -> Iterator[str]:
    """没抄出来的页，放在第一个开头落在它那一页或以后的段前面；没有这样的段就放最后。"""
    left = list(pending)
    slots: dict[int, list[int]] = {}
    body = [s for s in book.segments if s["role"] != "原注" and s["segment_id"] not in book.aside]
    for i, segment in enumerate(body):
        first = book.page_nos(segment)[0]
        slots[i] = [no for no in left if no <= first]
        left = [no for no in left if no > first]
    yield f'<main class="book"{ident}>'
    for i, segment in enumerate(body):
        for no in slots[i]:
            yield from _lost_page(no)
        yield from _main_segment(book, segment)
    for no in left:
        yield from _lost_page(no)
    yield "</main>"


def _aside(book: _Book) -> Iterator[str]:
    """照委托不译的部分：放原文，照原书次序，题名用定好的译名。排在正文后、原注前，注号才接得上。"""
    if not book.aside:
        return
    yield '<section class="aside">'
    yield "<h2>没有译的部分</h2>"
    for segment in book.segments:
        if segment["segment_id"] not in book.aside:
            continue
        if segment["role"] == "原注":
            yield _open_tag(book, segment, "section", "seg note")
            yield _note_head(segment)
            yield from _segment_lines(book, segment)
            yield "</section>"
        else:
            yield from _main_segment(book, segment)
    yield "</section>"


def _note_name(segment: dict[str, Any]) -> str:
    return f"原注 {_esc(segment['note_no'])}" if segment["note_no"] else "原注"


def _note_head(segment: dict[str, Any]) -> str:
    number = f' <span class="note-no">{_esc(segment["note_no"])}</span>' if segment["note_no"] else ""
    return f'<h3 class="note-head">原注{number}</h3>'


def _notes(book: _Book) -> Iterator[str]:
    notes = [s for s in book.segments if s["role"] == "原注" and s["segment_id"] not in book.aside]
    if not notes:
        return
    bodies = [_segment_lines(book, s) for s in notes]  # 注里也有注号，全部编完号才知道谁引用了谁
    yield '<section class="notes">'
    yield "<h2>原注</h2>"
    for segment, lines in zip(notes, bodies):
        yield _open_tag(book, segment, "section", "seg note")
        yield _note_head(segment)
        yield from lines
        back = []
        for n, (source, target) in enumerate(book.refs, start=1):
            if target == segment["segment_id"]:
                origin = book.by_id[source]
                words = _note_name(origin) if origin["role"] == "原注" else "正文"
                back.append(f'<a class="back-link" href="#ref-{n}">{words}</a>')
        if back:
            yield f'<p class="back">跳回引用处：{"、".join(back)}</p>'
        yield "</section>"
    yield "</section>"


# --- AI 注和导读 ---


def _ai_notes(book: _Book, ident: str = "") -> Iterator[str]:
    """书末把 AI 注列在一起，和原注分开；每条能跳回正文里的记号。"""
    if not book.ai_notes:
        return
    yield f'<section class="ai-notes"{ident}>'
    yield "<h2>AI 注</h2>"
    for n, note in enumerate(book.ai_notes, start=1):
        source = book.by_id[note.segment_id]
        words = _note_name(source) if source["role"] == "原注" else "正文"
        by = "，读者改定" if note.by == "读者" else ""
        yield f'<section class="ai-note" id="ai-{n}" data-note="{_attr(note.note_id)}">'
        yield f'<h3 class="note-head">AI 注 <span class="note-no">{n}</span>{by}</h3>'
        yield f'<div class="note-text">{_esc(note.text)}</div>'
        if note.note_id in book.loose:
            yield '<p class="loose">待定位：这一段的译文后来改过，原来挂的地方定不准了，暂放在段末。</p>'
        yield f'<p class="back">跳回引用处：<a class="back-link" href="#ai-ref-{n}">{words}</a></p>'
        yield "</section>"
    yield "</section>"


def _guide(guide: Any, ident: str = "") -> Iterator[str]:
    """卷首导读：默认收着，标明是 AI 写的，读者不点开就直接看目录和正文。

    ident 记在头一段上：从卷首点过来，落处在收着的里头，浏览器自己会把它展开，不靠脚本。
    """
    if guide is None:
        return
    yield '<section class="guide">'
    yield f'<details class="guide-fold"><summary class="guide-head">导读（AI 写的{"，读者改定" if guide.by == "读者" else ""}，可以跳过）</summary>'
    for n, words in enumerate(guide.paragraphs, start=1):
        if not words.strip():
            raise WebBuildError(f"导读第 {n} 段是空的")
        _require_storable(words, f"导读第 {n} 段")
        yield f'<div class="guide-text"{ident if n == 1 else ""}>{_esc(words)}</div>'
    yield "</details>"
    yield "</section>"


# --- 目录和书末 ---


def _toc(book: _Book) -> Iterator[str]:
    titles = [s for s in book.segments if s["role"] == "标题" and book.states[s["segment_id"]] != "无文字"
              and s["segment_id"] not in book.aside]
    if not titles:
        return
    yield '<nav class="toc">'
    yield "<h2>目录</h2>"
    yield "<ol>"
    for segment in titles:
        sid = segment["segment_id"]
        words = _inline(book, book.shown[sid], lambda t, paired: "", lambda no: UNNUMBERED_GAP_TEXT)
        yield f'<li><a class="toc-link" href="#{book.anchor[sid]}">{words}</a></li>'
    yield "</ol>"
    yield "</nav>"


def _layers_of(book: _Book, outline: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    """进目录的各项：（第几层, 段号, 展示的字）。文字删空了的、收在书末的不进；上一级没进的，挂到再上一级。

    整段是题名的写就位的那几个字，段首兼着题名的只写题名那一截。
    """
    parents = {n["segment_id"]: n["parent"] for n in outline}
    path: list[str] = []  # 眼下一层套一层的那几个题名
    out = []
    for node in outline:
        sid = node["segment_id"]
        if sid not in book.by_id:
            raise WebBuildError(f"目录里的 {sid} 底本里没有")
        if book.states[sid] == "无文字" or sid in book.aside:
            continue
        up, seen = node["parent"], set()
        while up and up not in path and up not in seen:
            seen.add(up)
            up = parents.get(up, "")
        path = [*path[:path.index(up) + 1], sid] if up in path else [sid]
        words = _title_words(book, sid) if node["text"] is None else _esc(node["text"])
        if title := node.get("连着"):  # 章号那一条连着章名一起写，点了到章号那里
            words += f"　{_title_words(book, title)}"
        out.append((len(path), sid, words))
    return out


def _title_words(book: _Book, sid: str) -> str:
    return _inline(book, book.shown[sid], lambda t, paired: "", lambda no: UNNUMBERED_GAP_TEXT)


def _layered_toc(book: _Book, outline: list[dict[str, Any]]) -> Iterator[str]:
    """照卷、章、小标题一层套一层；每一项自己就能点。"""
    rows = _layers_of(book, outline)
    if not rows:
        return
    yield '<nav class="toc">'
    yield "<h2>目录</h2>"
    at = 0
    for level, sid, words in rows:
        if level > at:
            yield "<ol>"
        else:
            yield "</li>"
            for _ in range(at - level):
                yield "</ol>"
                yield "</li>"
        yield f'<li><a class="toc-link" href="#{book.anchor[sid]}">{words}</a>'
        at = level
    for _ in range(at):
        yield "</li>"
        yield "</ol>"
    yield "</nav>"


def _byline(front: dict[str, Any]) -> Iterator[str]:
    """书名底下：原书名和作者。书档里没有定下来的不写。"""
    if original := front.get("原书名"):
        yield f'<p class="origin">原书名：{_esc(original)}</p>'
    if author := front.get("作者"):
        yield f'<p class="author">作者：{_esc(author)}{_esc(f"（{front["作者原名"]}）") if front.get("作者原名") else ""}</p>'


def _ways_in(missing: tuple[str, ...], extras: str = "") -> Iterator[str]:
    """卷首：先读的正文写明缺哪几样；导读可以跳过，所以正文、书末说明各给一处捷径。extras 是另给的入口，没有那一样就没有。"""
    if missing:
        yield (f'<p class="scope">这一份先给你读正文。选了的{_esc("、".join(missing))}还没有办齐，不在这一份里；'
               "办齐以后另出完整的一版，这一份照旧留着。</p>")
    yield f'<p class="ways"><a href="#text">直接读正文</a>{extras}<a href="#about">关于这个中文版</a></p>'


def _pages_of_kind(snapshot: dict[str, Any], book: _Book, kind: str) -> list[int]:
    return [p["source_page_no"] for p in book.pages
            if snapshot["page_progress"][p["page_id"]]["page_content_kind"] == kind]


def _empty_pages(snapshot: dict[str, Any], book: _Book) -> Iterator[str]:
    words = {no: "是空白页" for no in _pages_of_kind(snapshot, book, "空白")}
    words.update({no: "只有略过的内容" for no in _pages_of_kind(snapshot, book, "只有略过内容")})
    words.update({no: "没有委托办" for no in _pages_of_kind(snapshot, book, _NOT_ASKED)})
    words.update({no: "的内容由读者删去了" for no in _pages_of_kind(snapshot, book, EMPTIED)})
    if not words:
        return
    yield '<section class="empty-pages">'
    yield "<h2>没有正文的页</h2>"
    yield "<ul>"
    for no in (p["source_page_no"] for p in book.pages):
        if no in words:
            yield f'<li>原书第 {no} 页{words[no]}。{_page_link(no, f"看原书第 {no} 页")}</li>'
    yield "</ul>"
    yield "</section>"


def _list(items: list[str]) -> str:
    return f"<ul>{''.join(items)}</ul>" if items else "没有"


def _plain(book: _Book, words: str) -> str:
    """办事时记下的话里夹着程序的号，换成读者看得懂的说法。"""
    def note(m: re.Match[str]) -> str:
        return "注号" if m.group(1) in book.by_id and not book.by_id[m.group(1)]["note_no"] else \
            f"注号 {book.by_id[m.group(1)]['note_no'] if m.group(1) in book.by_id else m.group(1)}"

    def segment(m: re.Match[str]) -> str:
        return f"原书第 {book.page_nos(book.by_id[m.group(0)])[0]} 页的一段" if m.group(0) in book.by_id else "另一段"

    words = GAP_MARKER_RE.sub(UNNUMBERED_GAP_TEXT, NOTE_MARKER_RE.sub(note, words))
    return re.sub(r"U\d{4,}", segment, words)


def _open_items(snapshot: dict[str, Any], book: _Book) -> list[str]:
    """底本里没有着落的地方，一处一条：在哪几页、是什么、为什么还没有着落，点得到那一段。"""
    out = []
    for q in open_questions(snapshot):
        nos = [book.page_no[p] for p in q["pages"] if p in book.page_no]
        pages = "、".join(_page_link(no, f"原书第 {no} 页") for no in nos)
        sid = q["segment_id"]
        seg = f'<a class="seg-link" href="#{book.anchor[sid]}">看这一段</a>' if sid else ""
        out.append(f"<li>{pages}：{_esc(_plain(book, q['what']))}（{_esc(_plain(book, q['why']))}）{seg}</li>")
    return out


def _fixed_by_reader(book: _Book) -> tuple[tuple[str, str, str], ...]:
    """交付以后读者改定了多少；没有改过的不写。AI 注和导读改没改，在它们自己那一项里说。"""
    counts = [(what, sum(what in fixed for fixed in book.by_reader.values())) for what in ("译文", "原文")]
    words = "，".join(f"{what} {n} 段" for what, n in counts if n)
    return (("读者改定", "读者改定的地方", words),) if words else ()


def _work_done(snapshot: dict[str, Any], book: _Book, said: dict[str, str] | None) -> tuple[tuple[str, str, str], ...]:
    """做了哪些、没做哪些。没有做通读、AI 注、导读这几道的老书，照旧只有一句。"""
    if said is None:
        return (("没做的", "没做的事", "没有做通读，没有 AI 注，没有导读"),)
    nos = sorted({no for s in book.segments if s["segment_id"] in book.aside for no in book.page_nos(s)})
    return (
        ("没有着落", "原文里没有着落的地方", _list(_open_items(snapshot, book))),
        ("译了哪些", "译了哪些部分", f"原书第 {'、'.join(map(str, nos))} 页里有定了不译的部分，放的是原文，收在书末；别的都译"
         if nos else "没有定了不译的部分"),
        ("校对和通读", "校对和通读", "译文逐段校对过，译完以后又从头到尾通读过一遍；没有办成的列在“没校完的段”里"),
        ("AI 注", "AI 注", _esc(said["AI 注"])),
        ("导读", "导读", _esc(said["导读"])),
        ("没做的", "没做的事", "没有联网查证，没有请人核对"),
    )


def _came_from(source: dict[str, Any] | None) -> tuple[str, str]:
    """不是 PDF 的原书：交来的是哪几个文件，每一页从哪里来。只说“程序排的第几页”的那种不逐页列。"""
    if source is None:
        return "", ""
    names = [f["name"] for f in source["files"]]
    words = f"。原件是 {_esc(names[0])}" + (f" 等 {len(names)} 个文件" if len(names) > 1 else "") + (
        "，它没有固定的页，页面是程序排的" if source["generated"] else "")
    rows = [o for o in source["origins"] if o["from"] != f"程序排的第 {o['page']} 页"]
    return words, _list([f"<li>第 {o['page']} 页：{_esc(o['from'])}</li>" for o in rows]) if rows else ""


# TITLED 起书末说明的次序：先说这是什么书、哪一版、译了多少，再说缺在哪里，再说附带的和声明；逐页的来处最长，放最后
_ABOUT_ORDER = ("书名和作者", "版次", "原件", "译了哪些", "没译成", "没抄出来", "没对校", "没校完", "看不清", "没有着落", "空白和略过",
                "读者改定", "校对和通读", "AI 注", "导读", "没做的", "来处")


def _titled_about(book: _Book, items: list[tuple[str, str, str]], title: str, front: dict[str, Any], not_yet: tuple[str, ...], origins: str) \
        -> list[tuple[str, str, str]]:
    """TITLED 起另添的几项，和全部各项的次序。"""
    decided = {"读者": "读者定的", "定名": "定名时拟的"}.get(front.get("书名谁定", ""), "开书时写的，没有另外定名")
    page = book.page_no.get(front.get("原书名页", ""))
    original = f"原书名 {front['原书名']}{f'，印在原书第 {page} 页' if page else ''}" if front.get("原书名") else "原书名没有认出来"
    author = f"作者 {front['作者']}" if front.get("作者") else "作者没有认出来"
    scope = f"先读的一版，只有正文，选了的{'、'.join(not_yet)}还没有办齐" if not_yet else "完整的一版"
    items = [(key, "AI 翻译声明", f"本书由 AI 翻译{'并加注' if book.ai_notes else ''}，建议联网查证。办的时候{words}") if key == "没做的" else (key, name, words)
             for key, name, words in items]
    items += [("书名和作者", "书名和作者", _esc(f"中文书名《{title}》，{decided}；{original}；{author}")),
              ("版次", "版次", _esc(f"{scope}。第几版写在文件夹或者文件的名字里"))]
    items += [("来处", "每一页从哪里来", origins)] if origins else []
    return sorted(items, key=lambda x: _ABOUT_ORDER.index(x[0]))


def _about(snapshot: dict[str, Any], book: _Book, pending: list[int], said: dict[str, str] | None,
           source: dict[str, Any] | None = None, ident: str = "", titled: Callable[[list[tuple[str, str, str]], str], list[tuple[str, str, str]]] | None = None) \
        -> Iterator[str]:
    def page_item(no: int, tail: str = "") -> str:
        return f"<li>{_page_link(no, f'原书第 {no} 页')}{tail}</li>"

    def segments_in(state: str) -> str:
        items = []
        for s in book.segments:
            sid = s["segment_id"]
            if book.states[sid] == state:
                nos = "、".join(str(no) for no in book.page_nos(s))
                name = _note_name(s) if s["role"] == "原注" else s["role"]
                items.append(f'<li data-seg="{_attr(sid)}"><a class="seg-link" href="#{book.anchor[sid]}">'
                             f"原书第 {nos} 页，{name}</a></li>")
        return _list(items)

    unchecked = [page_item(p["source_page_no"]) for p in book.pages
                 if snapshot["page_progress"][p["page_id"]]["proofread_state"] not in (*_PROOFREAD_DONE, _NOT_ASKED)]
    listed = set(snapshot["unchecked_boundaries"])
    for prev, nxt in zip(book.pages, book.pages[1:]):
        if f"{prev['page_id']}_{nxt['page_id']}" in listed:
            unchecked.append(f"<li>原书第 {prev['source_page_no']} 页和第 {nxt['source_page_no']} 页之间的接缝</li>")
    counts = {p["source_page_no"]: 0 for p in book.pages}
    closed = snapshot.get("closed_gaps", [])  # 读者改字时销掉的
    open_gaps = [no for gap, no in book.gap_page.items() if gap not in closed]
    for no in open_gaps:
        counts[no] += 1
    unclear = _list([page_item(no, f"，{n} 处") for no, n in counts.items() if n])
    if open_gaps:
        unclear = f"<p>共 {len(open_gaps)} 处</p>{unclear}"
    blank, skipped = (len(_pages_of_kind(snapshot, book, k)) for k in ("空白", "只有略过内容"))

    came_from, origins = _came_from(source)
    items = [
        ("原件", "原件", f"共 {len(book.pages)} 页" + (
            f"，其中 {unasked} 页没有委托办" if (unasked := len(_pages_of_kind(snapshot, book, _NOT_ASKED))) else "") + came_from + ("" if titled else origins)),
        ("没抄出来", "没抄出来的页", _list([page_item(no) for no in pending])),
        ("没对校", "没对校的页和接缝", _list(unchecked)),
        ("没译成", "没译成的段", segments_in("没译成")),
        ("没校完", "没校完的段", segments_in("没校完")),
        ("看不清", "看不清的地方", unclear),
        ("空白和略过", "空白页和略过的内容",
         f"空白页 {blank} 页；只有略过内容的页 {skipped} 页；略过的内容 {len(snapshot['skipped_blocks'])} 处"),
        *_fixed_by_reader(book),
        *_work_done(snapshot, book, said),
    ]
    yield f'<section class="about"{ident}>'
    yield "<h2>关于这个中文版</h2>"
    yield "<dl>"
    for item, name, words in titled(items, origins) if titled else items:
        yield f"<dt>{name}</dt>"
        yield f'<dd data-item="{item}">{words}</dd>'
    yield "</dl>"
    yield "</section>"


def _layers(book: _Book) -> Iterator[str]:
    """原注浮层和原页查看层的空壳，内容由脚本现填。"""
    yield f'<div class="note-panel" role="dialog" aria-label="{"注释" if book.ai_notes else "原注"}" hidden></div>'
    yield '<div class="viewer" role="dialog" aria-modal="true" aria-label="原书页" hidden>'
    yield '<div class="viewer-bar">'
    yield '<span class="viewer-title"></span>'
    yield '<button type="button" class="viewer-prev">上一页</button>'
    yield '<button type="button" class="viewer-next">下一页</button>'
    yield '<button type="button" class="viewer-close">关闭</button>'
    yield "</div>"
    yield '<div class="viewer-body"></div>'
    yield '<ol class="page-index" hidden>'
    for page in book.pages:
        no = page["source_page_no"]
        yield f'<li><a href="{_page_file(no)}">第 {no} 页</a></li>'
    yield "</ol>"
    yield "</div>"


def _table_stops(book: _Book) -> Iterator[str]:
    """每张表单独定制表位，给最宽的非末列再留一个全角字。保留原有制表符和换行。"""
    for segment in book.segments:
        if segment["role"] != "表":
            continue
        sid = segment["segment_id"]
        for field, text in (("text", book.shown[sid]), ("src-text", segment["text"])):
            cells = [cell for row in text.splitlines() for cell in row.split("\t")[:-1]]
            if cells:
                # 选择器只用程序编的段序，样式里不拼书中文字。
                yield f"#{book.anchor[sid]} .{field}.table {{ tab-size: {max(map(len, cells)) + 1}em; }}"


def _night_style(book: _Book, noted: bool) -> str:
    base = _LAYERED_STYLE if noted else _LAYERED_STYLE.replace(", .ai-notes, .guide", "")
    return base + (_LAYERED_NOTE_STYLE if noted else "") + (_LAYERED_READER_STYLE if book.by_reader else "")


def build_web(
    store: Any, snapshot: dict[str, Any], states: dict[str, dict], *,
    title: str, figure_modes: dict[str, str],
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG, aside: frozenset[str] = frozenset(),
    notes: Any = (), guide: Any = None, said: dict[str, str] | None = None,
    web_format: float = 0, outline: list[dict[str, Any]] | None = None, not_yet: tuple[str, ...] = (), loose: frozenset[str] = frozenset(),
    copy_pages: bool = True, front: dict[str, Any] | None = None,
) -> dict[str, bytes]:
    """拼出一版网页的全部文件：相对路径 → 字节。只读书库，不写任何东西。aside 是照委托不译、收在书末的段。

    notes、guide 是现在在用的 AI 注和导读，said 是“关于这个中文版”里写这两样的话；没做这道工艺的老书三样都不给。
    LAYERED 起的格式另要 outline：目录各项（segment_id、parent、text，text 为空的写整段的字；TITLED 起还有“连着”哪一段）。
    front 是 TITLED 起卷首写的原书名、作者（contents.front）。not_yet 是先读的正文里
    还没办齐的附项。loose 是读者改过译文以后挂不住的注，标明“待定位”。copy_pages 为假时，结果里不带整页原图，网页里的链接照旧。
    """
    if not isinstance(title, str) or not title.strip():
        raise WebBuildError("没有书名")
    _require_storable(title, "书名")
    book = _check_input(store, snapshot, states, figure_modes)
    if strange := sorted(aside - set(book.by_id)):
        raise WebBuildError(f"收在书末的段底本里没有：{strange}")
    if unlisted := [s for s, state in book.states.items() if state == "不译" and s not in aside]:
        raise WebBuildError(f"段 {'、'.join(unlisted)} 记着不译，却没有写明收在书末")
    book.aside = aside
    book.by_reader = snapshot.get("by_reader", {})
    _place_ai_notes(book, notes)
    layered, titled = web_format >= LAYERED, web_format >= TITLED
    if (not_yet or loose) and not layered:
        raise WebBuildError("从前的网页格式写不下“先读”和“待定位”这回事")
    book.loose = loose
    book.run_in = frozenset(n["segment_id"] for n in outline or () if n["text"] is not None) if layered else frozenset()
    images = _image_files(store, snapshot, book, figure_modes, page_config, copy_pages)
    pending = sorted(book.page_no[p] for p in snapshot["pending_pages"])
    front = front or {}
    for name, words in front.items():
        _require_storable(words, name)
    extras = "" if not titled else ('<a href="#guide">导读（AI 写的）</a>' if guide else "") + (
        f'<a href="#ai-notes">AI 注（{len(book.ai_notes)} 条）</a>' if book.ai_notes else "")
    lines = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_esc(title)}</title>",
        f"<style>{_STYLE}{_ASIDE_STYLE if aside else ''}{_NOTE_STYLE if notes or guide else ''}{_READER_STYLE if book.by_reader else ''}{_SOURCE_STYLE if store.get_book_meta()["selected_connector_name"] == "api" else ''}{_night_style(book, bool(notes or guide)) if layered else ''}{_TITLED_STYLE if titled else ''}{_TITLED_GUIDE_STYLE if titled and guide else ''}{''.join(_table_stops(book))}</style>",
        "</head>",
        "<body>",
        '<header class="front">',
        f"<h1>{_esc(title)}</h1>",
        *(_byline(front) if titled else ()),
        f'<p class="notice">本书由 AI 翻译{"并加注" if notes else ""}，建议联网查证{f"。{_esc(said['样书'])}" if said and "样书" in said else ""}</p>',
        *(_ways_in(not_yet, extras) if layered else ()),
        "</header>",
        *_guide(guide, ' id="guide"' if titled else ""),
        *(_layered_toc(book, outline or []) if layered else _toc(book)),
        *_main(book, pending, ' id="text"' if layered else ""),  # 正文在前、原注在后，注号照这个次序编
        *_aside(book),
        *_notes(book),
        *_ai_notes(book, ' id="ai-notes"' if titled else ""),
        *_empty_pages(snapshot, book),
        *_about(snapshot, book, pending, said, sources.of(store), ' id="about"' if layered else "",
                (lambda items, origins: _titled_about(book, items, title, front, not_yet, origins)) if titled else None),
        *_layers(book),
        f"<script>{_SCRIPT}</script>",
        "</body>",
        "</html>",
    ]
    return {WEB_ENTRY_FILE: ("\n".join(lines) + "\n").encode("utf-8"), **images}


# --- 样式和脚本：固定字串，不按书拼装 ---

_STYLE = """
[hidden] { display: none !important; }
* { box-sizing: border-box; }
html { background: #fff; }
body {
  margin: 0; padding: 24px 0 64px; background: #fff; color: #1a1a1a;
  font-family: "Songti SC", "SimSun", "NSimSun", "Noto Serif CJK SC", serif;
  font-size: 18px; line-height: 1.8; overflow-wrap: anywhere;
  -webkit-text-size-adjust: 100%; text-size-adjust: 100%;
}
/* 栏宽 700，左右各 16 的内边距另算 */
.front, .toc, .book, .notes, .empty-pages, .about { max-width: 732px; margin: 0 auto; padding: 0 16px; }
h1 { margin: 32px 0 8px; font-size: 1.6em; line-height: 1.4; text-align: center; }
h2 { margin: 1.6em 0 .8em; font-size: 1.25em; line-height: 1.5; text-align: center; }
a { color: #2a5d8f; }
.notice { margin: 0 0 32px; font-size: .8em; color: #666; text-align: center; }
.toc ol { padding-left: 1.6em; }
.toc-link { text-decoration: none; }
.notes, .empty-pages, .about { margin-top: 48px; border-top: 1px solid #ddd; }

/* 段：就位文字和“原文”按钮排在同一行，展开以后另起一行占整栏 */
.seg { margin: 0 0 .9em; }
.text, .src-text { white-space: pre-wrap; overflow-wrap: anywhere; tab-size: 8; }
.text, .src { display: inline; }
.seg[data-role="正文"] { text-indent: 2em; }
.seg[data-role="正文"] > .untranslated + .text::before { content: ""; display: inline-block; width: 2em; }
.seg[data-role="标题"] { margin: 2em 0 1.2em; text-align: center; }
h2.text { margin: 0; font-weight: bold; }
.untranslated { margin: 0; font-size: .75em; color: #666; text-indent: 0; }
summary {
  display: inline-block; margin-left: .4em; padding: 0 .5em; border: 1px solid #ddd; border-radius: 3px;
  font-size: .65em; line-height: 1.7; color: #888; text-indent: 0; font-weight: normal;
  list-style: none; cursor: pointer; vertical-align: .15em; user-select: none;
}
summary::-webkit-details-marker { display: none; }
summary:hover, details[open] > summary { color: #333; border-color: #999; }
.src-text {
  margin: .5em 0; padding-left: .8em; border-left: 3px solid #ddd;
  font-size: .9em; line-height: 1.7; color: #444; text-align: left; text-indent: 0;
}
.page-links { margin: .3em 0 .8em; font-size: .8em; text-align: left; text-indent: 0; }
.page-links .page-link { display: inline-block; margin-right: 1em; }
.lost-page { margin: 1.5em 0; padding: .8em; border: 1px dashed #aaa; text-align: center; color: #555; }
.lost-page p { margin: 0; text-align: center; }

/* 注号和看不清的地方 */
sup { font-size: .65em; line-height: 0; vertical-align: super; }
.ref { padding: .5em .15em; text-decoration: none; }
.ref-dead, .src-ref { margin: 0 .15em; color: inherit; }
.gap { color: inherit; text-decoration: underline dotted; text-underline-offset: .25em; }

/* 表照字原样排，太宽就在自己的框里横着滚 */
.text.table, .src-text.table {
  display: block; max-width: 100%; margin: .5em 0; overflow-x: auto; white-space: pre; overflow-wrap: normal;
  font-family: "NSimSun", "SimSun", "Noto Sans Mono CJK SC", monospace; line-height: 1.6; text-indent: 0;
}

figure.seg { margin: 1.8em 0; text-align: center; }
.figure { display: block; max-width: 100%; height: auto; margin: 0 auto .6em; }
figcaption { font-size: .85em; line-height: 1.6; color: #444; }
figure.seg > .page-links { text-align: center; }
figure.seg > .page-links .page-link { margin: 0 .5em; }

.note { font-size: .9em; padding-top: .4em; }
.note-head { margin: 0; font-size: .9em; color: #666; }
.back { margin: .2em 0 0; font-size: .8em; color: #666; }
.about, .empty-pages { font-size: .85em; }
.about dt { margin-top: .8em; font-weight: bold; }
.about dd { margin: 0; }
.about dd p { margin: 0; }
.about ul, .empty-pages ul { margin: 0; padding-left: 1.4em; }

button {
  padding: .2em .9em; border: 1px solid #bbb; border-radius: 3px; background: #fff; color: #222;
  font: inherit; font-size: 14px; cursor: pointer;
}
button:disabled { color: #bbb; border-color: #ddd; cursor: default; }

/* 原注浮层：从窗口下边出来，最高占一半，长了在里面滚 */
.note-panel {
  position: fixed; z-index: 10; left: 0; right: 0; bottom: 0; max-width: 732px; max-height: 50vh;
  margin: 0 auto; padding: 0 16px 16px; overflow-y: auto; overscroll-behavior: contain;
  background: #fff; border: 1px solid #bbb; border-bottom: 0; border-radius: 8px 8px 0 0;
  box-shadow: 0 -4px 20px rgba(0, 0, 0, .18);
}
.panel-bar {
  position: sticky; top: 0; display: flex; justify-content: flex-end; gap: 8px; padding: 8px 0; background: #fff;
}

/* 原页层：盖住整个窗口 */
.viewer { position: fixed; z-index: 20; inset: 0; display: flex; flex-direction: column; background: #444; }
.viewer-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 12px; background: #fff; }
.viewer-title { flex: 1 1 auto; font-size: 14px; }
.viewer-body { flex: 1 1 auto; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.viewer-body img { display: block; width: 100%; height: auto; cursor: zoom-in; }
.viewer-body.actual img { width: auto; max-width: none; margin: 0 auto; cursor: zoom-out; }
.locked { overflow: hidden; }
"""

# 宋体里的俄文、希腊文字母是全宽的，原文读着散。只给按 Token 办的新书加：先前的书网页丢了要能逐字节重做
_SOURCE_STYLE = """
.src-text { font-family: Georgia, "Times New Roman", "Songti SC", "SimSun", serif; }"""

_ASIDE_STYLE = """
.aside { max-width: 732px; margin: 48px auto 0; padding: 0 16px; border-top: 1px solid #ddd; font-size: .9em; }
"""

_READER_STYLE = """
.by-reader { margin: .3em 0 0; font-size: .75em; color: #7a4a00; text-align: left; text-indent: 0; }
"""

_NOTE_STYLE = """
.guide, .ai-notes { max-width: 732px; margin: 0 auto; padding: 0 16px; }
.guide { margin-bottom: 32px; }
.ai-notes { margin-top: 48px; border-top: 1px solid #ddd; }
.guide-head { display: block; margin: 0 auto; width: fit-content; font-size: .8em; color: #555; }
.guide-text { margin: .8em 0; white-space: pre-wrap; overflow-wrap: anywhere; text-indent: 2em; }
.ai-note { margin: 0 0 .9em; padding-top: .4em; font-size: .9em; }
.note-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.ref.ai { color: #7a4a00; white-space: nowrap; }
"""

# LAYERED 起的版面：暖纸墨字，暗处换夜色；字大一些、行宽约三十四个汉字。只盖在上面几段样式后面，从前各号不带
_LAYERED_STYLE = """
html, body { background: #faf7f0; color: #252822; }
body { font-family: "Noto Serif SC", "Source Han Serif SC", "Songti SC", "SimSun", serif; font-size: 20px; line-height: 1.85; }
.front, .toc, .book, .notes, .ai-notes, .guide, .aside, .empty-pages, .about, .note-panel { max-width: 712px; }
a { color: #294764; }
.notice, .untranslated, .note-head, .back { color: #5b5f55; }
.scope { margin: 0 0 16px; padding: 10px 14px; border: 1px solid #963d2f; border-radius: 4px; font-size: .8em; color: #963d2f; }
.loose { margin: .3em 0 0; font-size: .8em; color: #963d2f; }
.ways { margin: 0 0 32px; font-size: .8em; text-align: center; }
.ways a { display: inline-block; padding: 10px 12px; }
.seg[data-role="标题"]:not(:has(> h2)) { margin: 0 0 .9em; text-align: left; text-indent: 2em; }
.toc ol { margin: 0; padding-left: 1.4em; }
.toc > ol { padding-left: 1.6em; }
.toc-link { display: inline-block; padding: 4px 0; }
.toc ol ol { font-size: .95em; }
summary { color: #5b5f55; border-color: #c9c3b4; }
.page-links .page-link { padding: 6px 0; }
.note-panel, .panel-bar, .viewer-bar { background: #faf7f0; }
:focus-visible { outline: 2px solid #294764; outline-offset: 2px; }
@media (prefers-color-scheme: dark) {
  html, body, .note-panel, .panel-bar, .viewer-bar { background: #1c2229; color: #e8e4dd; }
  a { color: #a9cff4; }
  .notice, .untranslated, .note-head, .back, summary, .lost-page, figcaption, .src-text { color: #bdb8ae; }
  summary:hover, details[open] > summary { color: #e8e4dd; }
  .scope, .loose { color: #ffb19f; border-color: #ffb19f; }
  button { background: #2a323b; color: #e8e4dd; }
  .figure { background: #fff; }
  :focus-visible { outline-color: #a9cff4; }
}
"""

# TITLED 起：目录里写着章号，列表就不再自己编号；层级还是一层套一层的列表
_TITLED_STYLE = """
.origin, .author { margin: 0 0 4px; font-size: .85em; color: #5b5f55; text-align: center; }
.origin { font-family: Georgia, "Noto Serif SC", "Source Han Serif SC", "Songti SC", "SimSun", serif; }
.author { margin-bottom: 20px; }
.toc ol { list-style: none; }
.toc > ol { padding-left: 0; }
@media (prefers-color-scheme: dark) { .origin, .author { color: #bdb8ae; } }
"""
# 有导读的才带：从卷首点过来，要看得见它的开头
_TITLED_GUIDE_STYLE = """
.guide-text { scroll-margin-top: 4em; }
"""

# 上面夜色里，只有带注、带读者改定的书才用得着的两样
_LAYERED_NOTE_STYLE = """
@media (prefers-color-scheme: dark) { .ref.ai { color: #a9cff4; } .guide-head { color: #bdb8ae; } }
"""
_LAYERED_READER_STYLE = """
@media (prefers-color-scheme: dark) { .by-reader { color: #ffb19f; } }
"""

_SCRIPT = """
(() => {
"use strict";
const root = document.documentElement;
const panel = document.querySelector(".note-panel");
const viewer = document.querySelector(".viewer");
const sheet = viewer.querySelector(".viewer-body");
const prev = viewer.querySelector(".viewer-prev");
const next = viewer.querySelector(".viewer-next");
const pages = Array.from(viewer.querySelectorAll(".page-index a"));

/* 原页层 */
let at = 0;
let viewerFrom = null;
let kept = [0, 0];

const showPage = (n) => {
  if (n < 0 || n >= pages.length) return;
  at = n;
  const words = "原书" + pages[n].textContent;
  viewer.querySelector(".viewer-title").textContent = words + "，共 " + pages.length + " 页";
  const image = document.createElement("img");
  image.src = pages[n].getAttribute("href");
  image.alt = words;
  sheet.classList.remove("actual");
  sheet.replaceChildren(image);
  sheet.scrollTo(0, 0);
  prev.disabled = n === 0;
  next.disabled = n === pages.length - 1;
};

/* 层开着的时候，底下的正文不滚动、点不到；关掉以后回到原处 */
const holdPage = (on) => {
  for (const part of document.body.children) {
    if (part !== viewer) part.inert = on;
  }
  root.classList.toggle("locked", on);
};

const openViewer = (n, from) => {
  viewerFrom = from;
  kept = [window.scrollX, window.scrollY];
  holdPage(true);
  viewer.hidden = false;
  showPage(n);
  viewer.querySelector(".viewer-close").focus({ preventScroll: true });
};

const closeViewer = () => {
  viewer.hidden = true;
  sheet.replaceChildren();
  holdPage(false);
  window.scrollTo(kept[0], kept[1]);
  if (viewerFrom) viewerFrom.focus({ preventScroll: true });
};

/* 点一下换成图片原来大小，点的那一处留在眼前；再点一下换回窗口宽 */
const switchSize = (image, event) => {
  const before = image.getBoundingClientRect();
  const x = (event.clientX - before.left) / before.width;
  const y = (event.clientY - before.top) / before.height;
  sheet.classList.toggle("actual");
  const after = image.getBoundingClientRect();
  sheet.scrollBy(after.left + x * after.width - event.clientX, after.top + y * after.height - event.clientY);
};

/* 原注浮层：stack 里是退得回去的几条，连同各自滚到哪里 */
let stack = [];
let noteFrom = null;

const button = (name, words) => {
  const made = document.createElement("button");
  made.type = "button";
  made.className = name;
  made.textContent = words;
  return made;
};

const fillPanel = (note, scroll) => {
  const bar = document.createElement("div");
  bar.className = "panel-bar";
  if (stack.length) bar.append(button("panel-back", "退回"));
  bar.append(button("panel-close", "关闭"));
  panel.replaceChildren(bar, note);
  panel.scrollTop = scroll;
  bar.lastChild.focus({ preventScroll: true });
};

const openNote = (note, from) => {
  const copy = note.cloneNode(true);
  copy.removeAttribute("id");
  for (const part of copy.querySelectorAll("[id]")) part.removeAttribute("id");
  for (const part of copy.querySelectorAll(".back")) part.remove();
  for (const part of copy.querySelectorAll("details")) part.open = false;
  if (panel.contains(from)) {
    stack.push([panel.lastChild, panel.scrollTop]);
  } else {
    stack = [];
    noteFrom = from;
  }
  panel.hidden = false;
  fillPanel(copy, 0);
};

const closeNote = () => {
  panel.hidden = true;
  panel.replaceChildren();
  stack = [];
  if (noteFrom) noteFrom.focus({ preventScroll: true });
};

document.addEventListener("click", (event) => {
  const path = event.composedPath();
  if (path.includes(viewer)) {
    if (path.includes(prev)) showPage(at - 1);
    else if (path.includes(next)) showPage(at + 1);
    else if (event.target.matches(".viewer-close")) closeViewer();
    else if (event.target.matches(".viewer-body img")) switchSize(event.target, event);
    return;
  }
  if (event.button || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
  if (event.target.matches(".panel-close")) return closeNote();
  if (event.target.matches(".panel-back")) return fillPanel(...stack.pop());
  const link = event.target.closest("a");
  if (link && link.matches(".page-link, .gap")) {
    const n = pages.findIndex((page) => page.getAttribute("href") === link.getAttribute("href"));
    if (n < 0) return;
    event.preventDefault();
    openViewer(n, link);
  } else if (link && link.matches(".ref")) {
    const note = document.getElementById(link.getAttribute("href").slice(1));
    if (!note) return;
    event.preventDefault();
    openNote(note, link);
  } else if (!panel.hidden && !path.includes(panel)) {
    closeNote();
  }
});

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
  if (!viewer.hidden) {
    if (event.key === "Escape") closeViewer();
    else if (event.key === "ArrowLeft") showPage(at - 1);
    else if (event.key === "ArrowRight") showPage(at + 1);
    else return;
    event.preventDefault();
  } else if (!panel.hidden && event.key === "Escape") {
    closeNote();
  }
});
})();
"""
