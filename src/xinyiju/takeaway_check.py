"""导出的那一份打开重核。应当有什么从书库自己算，不听排的那一方说；不导入 takeaway、export_book、export_files、e_web。

从磁盘上的字节重新解析，照那一版的制作依据逐项对：各段的先后和字、表格的格子、原文对照、原注和 AI 注的标记与来回跳转、导读、
目录的层级和次序、卷首、书末说明里的几份清单、插图和整页扫描是哪一张。图按像素比：和书库里那一张只许差每个颜色最低两位。
再查有没有外链、不该有的脚本和样式、书号和本机路径。约定的记号（类名、data- 属性）两边各写一遍。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import posixpath
import re
import struct
import zipfile
import zlib
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterator
from xml.etree import ElementTree

from . import r_state
from .d_deliver import read_snapshot
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT

_MARKS = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
_BAD = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_ALLOWED = frozenset("html head meta title link style body header main section nav div p h1 h2 h3 h4 h5 h6 a ol ul li dl dt dd figure figcaption "
                     "img sup sub span table tbody tr td script details summary b strong em i br".split())
_VOID = {"meta", "img", "br", "link"}
_SHOWS_SOURCE = ("没译成", "不译")


class CopyWrong(ValueError):
    """导出的这一份核不过，没有交出去。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"导出的文件没有通过核对，没有保存，原有文件没有改动：{'；'.join(problems[:5])}{'……' if len(problems) > 5 else ''}")


# --- 解析 ---


class _Node:
    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None", file: str) -> None:
        self.tag, self.attrs, self.parent, self.file = tag, attrs, parent, file
        self.kids: list[Any] = []
        self.classes = set(attrs.get("class", "").split())

    def walk(self) -> Iterator["_Node"]:
        yield self
        for kid in self.kids:
            if isinstance(kid, _Node):
                yield from kid.walk()

    def text(self, skip: Any = lambda n: False) -> str:
        return "".join(k if isinstance(k, str) else "" if skip(k) else k.text(skip) for k in self.kids)

    def up(self) -> Iterator["_Node"]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


class _Tree(HTMLParser):
    def __init__(self, text: str, file: str) -> None:
        super().__init__(convert_charrefs=True)
        self.file, self.problems = file, []
        self.root = self.at = _Node("", {}, None, file)
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: v or "" for k, v in attrs}, self.at, self.file)
        self.at.kids.append(node)
        if tag not in _VOID:
            self.at = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.at.kids.append(_Node(tag, {k: v or "" for k, v in attrs}, self.at, self.file))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        if self.at.tag != tag:
            self.problems.append(f"{self.file} 里 </{tag}> 没有配平")
        elif self.at.parent is not None:
            self.at = self.at.parent

    def handle_data(self, data: str) -> None:
        self.at.kids.append(data)


# --- 打开 ---


class _Copy:
    """打开的一份：各篇文档照阅读先后，各张图的字节按引用的写法取。"""

    def __init__(self, path: Path, fmt: str, problems: list[str]) -> None:
        self.problems = problems
        self.documents: list[tuple[str, str]] = []
        self.listing: tuple[list[str], list[str]] | None = None  # EPUB 书目信息里的书名和作者
        self.extra: list[str] = []                   # 别的文字文件，只查漏了什么、带没带外面的东西
        self.files: dict[str, bytes] = {}
        if fmt == "epub":
            self._epub(path)
        elif path.is_dir():
            self.files = {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}
            self.documents = [("index.html", self.files.pop("index.html", b"").decode("utf-8"))]
        else:
            self.documents = [("index.html", path.read_text(encoding="utf-8"))]

    def _epub(self, path: Path) -> None:
        with zipfile.ZipFile(path) as pack:
            names = [i.filename for i in pack.infolist()]
            first = pack.infolist()[0]
            if first.filename != "mimetype" or first.compress_type != zipfile.ZIP_STORED or first.extra or pack.read(first) != b"application/epub+zip":
                self.problems.append("EPUB 的 mimetype 不对")
            raw = {n: pack.read(n) for n in names}
        if len(names) != len(set(names)):
            self.problems.append("EPUB 里有重名的文件")
        for name, data in raw.items():
            if name.endswith((".xhtml", ".opf", ".xml")):
                try:
                    ElementTree.fromstring(data)
                except ElementTree.ParseError as exc:
                    self.problems.append(f"{name} 不是合格的 XML：{exc}")
        ns = "{http://www.idpf.org/2007/opf}"
        try:
            rootfile = ElementTree.fromstring(raw["META-INF/container.xml"]).find(".//{*}rootfile").get("full-path")
            package = ElementTree.fromstring(raw[rootfile])
            items = {i.get("id"): i for i in package.iter(f"{ns}item")}
            spine = [items[r.get("idref")].get("href") for r in package.iter(f"{ns}itemref")]
        except (KeyError, AttributeError, ElementTree.ParseError):
            self.problems.append("EPUB 的目录文件读不通")
            return
        dc = "{http://purl.org/dc/elements/1.1/}"
        self.listing = ([x.text or "" for x in package.iter(f"{dc}title")], [x.text or "" for x in package.iter(f"{dc}creator")])
        base = posixpath.dirname(rootfile)
        listed = {posixpath.join(base, i.get("href")) for i in items.values()}
        if listed != set(names) - {"mimetype", "META-INF/container.xml", rootfile}:
            self.problems.append("清单和包里的文件对不上")
            return
        if sum("nav" in (i.get("properties") or "").split() for i in items.values()) != 1:
            self.problems.append("没有正好一份目录")
        self.cover_item = [i.get("href") for i in items.values() if "cover-image" in (i.get("properties") or "").split()]
        self.documents = [(href, raw[posixpath.join(base, href)].decode("utf-8")) for href in spine]
        self.files = {i.get("href"): raw[posixpath.join(base, i.get("href"))] for i in items.values() if i.get("href") not in spine}
        self.extra = [raw[rootfile].decode("utf-8")] + [v.decode("utf-8") for k, v in self.files.items() if k.endswith(".css")]

    def image(self, src: str) -> bytes | None:
        if src.startswith("data:image/png;base64,"):
            try:
                return base64.b64decode(src.partition(",")[2], validate=True)
            except binascii.Error:
                return None
        return self.files.get(src)


# --- 图 ---


def _planes(png: bytes) -> tuple[int, int, int, bytes]:
    """8 位灰度或 RGB、每行不过滤的 PNG → 宽、高、颜色种类、像素。"""
    width, height, depth, colour = struct.unpack(">IIBB", png[16:26])
    data, at = [], 8
    while at + 8 <= len(png):
        size = int.from_bytes(png[at:at + 4], "big")
        if png[at + 4:at + 8] == b"IDAT":
            data.append(png[at + 8:at + 8 + size])
        at += 12 + size
    raw = zlib.decompress(b"".join(data))
    row = width * {0: 1, 2: 3}[colour] + 1
    if depth != 8 or len(raw) != row * height or any(raw[::row]):
        raise ValueError("认不得的 PNG")
    return width, height, colour, b"".join(raw[y * row + 1:(y + 1) * row] for y in range(height))


_TOP = bytes(v & 0xFC for v in range(256))


def _same_picture(want: bytes, got: bytes) -> bool:
    if want == got:
        return True
    try:
        w, h, kind, a = _planes(want)
        w2, h2, kind2, b = _planes(got)
    except (ValueError, KeyError, struct.error, zlib.error):
        return False
    if (w, h) != (w2, h2):
        return False
    a, b = a.translate(_TOP), b.translate(_TOP)
    if kind == kind2:
        return a == b
    return kind == 2 and kind2 == 0 and a[0::3] == b and a[1::3] == b and a[2::3] == b


# --- 应当有什么 ---


class _Due:
    def __init__(self, store: Any, version: str) -> None:
        record = store.get_adopted_artifact(version, artifact_kind="web_version").content
        full = r_state.basis_of(store, record["production_id"])
        if full is None:
            raise ValueError("缺少制作依据，无法核对导出内容")
        self.store, self.record, self.full, self.basis = store, record, full, full["basis"]
        draft = read_snapshot(store, full["draft_version_id"])
        self.pages = draft["pages"]
        self.number = {p["page_id"]: p["source_page_no"] for p in self.pages}
        self.segments = {s["segment_id"]: s for s in draft["segments"]}
        self.aside = set(full["aside"])
        self.pending = sorted(self.number[p] for p in draft["pending_pages"])
        self.states = {sid: full["states"][sid]["state"] for sid in self.segments}
        words = store.get_artifacts_by_version_ids(s["translation_version_id"] for s in full["states"].values() if s["translation_version_id"])
        self.shown = {}
        for sid, seg in self.segments.items():
            version_id = full["states"][sid]["translation_version_id"]
            self.shown[sid] = words[version_id].content["translation"] if version_id else seg["text"] if self.states[sid] in _SHOWS_SOURCE else ""
        ids = list(self.segments)
        self.main = [s for s in ids if self.segments[s]["role"] != "原注" and s not in self.aside]
        self.order = self.main + [s for s in ids if s in self.aside] + [s for s in ids if self.segments[s]["role"] == "原注" and s not in self.aside]
        self.notes = [store.get_artifact_by_version_id(v).content for _, v in self.basis.get("注", ())]
        guide = store.get_artifact_by_version_id(self.basis["导读"]) if self.basis.get("导读") else None
        self.guide = list(guide.content["paragraphs"]) if guide else []

    def page_image(self, page: dict[str, Any]) -> bytes:
        return self.store.read_original_bytes(page["page_image_original_id"])

    def figure(self, sid: str) -> bytes:
        if self.full["figures"][sid] == "整页":
            return self.page_image(next(p for p in self.pages if p["page_id"] == self.segments[sid]["figure_page_id"]))
        figures = [s for s in self.segments if self.segments[s]["role"] == "图"]
        name = f"figures/figure-{figures.index(sid) + 1:04d}.png"
        data = (Path(self.store.book_dir) / "web" / self.record["web_version"] / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != self.record["files"][name]:
            raise ValueError("那一版的裁图和发布时记下的不一样，没有可比的")
        return data

    def toc(self) -> list[tuple[int, str, str]]:
        """（第几层, 段号, 字）。没有字的、收在书末的不进；上一级没进的挂到再上一级。"""
        rows = {r["segment_id"]: r for r in self.basis["目录"]}
        listed = {s for s in rows if self.states[s] != "无文字" and s not in self.aside}
        out, depth = [], {}
        for row in self.basis["目录"]:
            sid = row["segment_id"]
            if sid not in listed:
                continue
            up, seen = row["parent"], set()
            while up and up not in depth and up not in seen:
                seen.add(up)
                up = rows.get(up, {}).get("parent", "")
            depth[sid] = depth.get(up, 0) + 1
            words = _plain(self.shown[sid]) if row["text"] is None else row["text"]
            if other := row.get("连着"):
                words += f"　{_plain(self.shown[other])}"
            out.append((depth[sid], sid, _safe(words) or "（无题）"))
        return out


def _safe(text: str) -> str:
    return _BAD.sub("\ufffd", text)


def _plain(text: str) -> str:
    """记号里缺口写成字，注号不写。"""
    return _safe(GAP_MARKER_RE.sub(UNNUMBERED_GAP_TEXT, NOTE_MARKER_RE.sub("", text)))


def _words(text: str) -> str:
    return _safe(_MARKS.sub("", text))


def _cells(text: str) -> list[list[str]]:
    rows = [[_words(c) for c in line.split("\t")] for line in text.split("\n")]
    while len(rows) > 1 and not any(rows[-1]):
        rows.pop()
    width = max(map(len, rows))
    return [row + [""] * (width - len(row)) for row in rows]


def _mark(node: _Node) -> bool:
    return node.tag == "sup" or "gap" in node.classes


def _read_text(node: _Node) -> str | list[list[str]]:
    if node.tag == "table":
        return [[cell.text(_mark) for cell in row.kids if isinstance(cell, _Node)] for row in node.walk() if row.tag == "tr"]
    return node.text(_mark)


# --- 核 ---


def check(store: Any, version: str, content: str, fmt: str, path: Path, *, script: str) -> list[str]:
    """content 是 zh、scan、source；fmt 是 epub、html；script 是 HTML 里那一段固定的脚本。对得上交回几句“核过什么”，对不上抛 CopyWrong。"""
    problems: list[str] = []
    copy = _Copy(path, fmt, problems)
    if problems:
        raise CopyWrong(problems)
    due = _Due(store, version)
    trees = [_Tree(text, name) for name, text in copy.documents]
    for tree in trees:
        problems += tree.problems
    nodes = [n for tree in trees for n in tree.root.walk() if n.tag]

    _nothing_outside(store, copy, nodes, fmt, script, problems)
    anchors: dict[tuple[str, str], _Node] = {}
    for node in nodes:
        if ident := node.attrs.get("id"):
            if (node.file, ident) in anchors:
                problems.append(f"有重复的位置 {ident}")
            anchors[node.file, ident] = node
    targets: dict[int, _Node] = {}
    for node in nodes:
        if node.tag == "a":
            file, _, ident = node.attrs.get("href", "").partition("#")
            found = anchors.get((file or node.file, ident))
            if found is None:
                problems.append(f"有链接没有落处：{node.attrs.get('href', '')[:60]}")
            else:
                targets[id(node)] = found
    if problems:
        raise CopyWrong(problems)

    segments = [n for n in nodes if "data-seg" in n.attrs and "data-role" in n.attrs]
    have = [n.attrs["data-seg"] for n in segments]
    if have != due.order:
        missing, extra = [s for s in due.order if s not in have], [s for s in have if s not in due.order]
        problems.append(f"段的数目或者先后对不上：应有 {len(due.order)} 段，实有 {len(have)} 段" + (
            f"，少了 {'、'.join(missing[:3])}" if missing else "") + (f"，多了 {'、'.join(extra[:3])}" if extra else ""))
    by_id = {n.attrs["data-seg"]: n for n in segments}
    _check_segments(due, content, by_id, targets, problems)
    _check_ai_notes(due, nodes, by_id, targets, problems)
    _check_guide_and_front(due, nodes, problems)
    _check_listing(due, copy, problems)
    _check_toc(due, nodes, by_id, targets, problems)
    _check_pictures(due, content, copy, nodes, by_id, problems)
    _check_about(due, nodes, problems)
    if problems:
        raise CopyWrong(problems)

    printed = sum(due.segments[s]["role"] == "原注" for s in due.order)
    out = [f"正文 {len(due.order)} 段和书稿一字不差", f"原注 {printed} 条", f"AI 注 {len(due.notes)} 条", f"导读 {len(due.guide)} 段",
           f"目录 {len(due.toc())} 条", f"图 {sum(s['role'] == '图' for s in due.segments.values())} 处"]
    if content == "scan":
        out.append(f"整页扫描 {len(due.pages)} 页")
    return [*out, "没有外链，断网也能看"]


def _nothing_outside(store: Any, copy: _Copy, nodes: list[_Node], fmt: str, script: str, problems: list[str]) -> None:
    styles = [n.text() for n in nodes if n.tag == "style"] + copy.extra[1:]
    for node in nodes:
        if node.tag not in _ALLOWED:
            problems.append(f"有不该有的 <{node.tag}>")
        if any(k.startswith("on") or k == "style" for k in node.attrs):
            problems.append(f"<{node.tag}> 带着事件或者内嵌样式")
        for key in ("href", "src"):
            value = node.attrs.get(key)
            if value is None:
                continue
            if key == "src" and (node.tag != "img" or copy.image(value) is None):
                problems.append("有图不是写在这一份里的")
            if key == "href" and node.tag == "a" and (":" in value or value.startswith("/")):
                problems.append(f"有链接通到外面：{value[:60]}")
            if key == "href" and node.tag == "link" and value != "style.css":
                problems.append("引用了外面的样式")
    if any(x in style for style in styles for x in ("url(", "@import", "//")):
        problems.append("样式里有外面的东西")
    scripts = [n.text() for n in nodes if n.tag == "script"]
    if scripts != ([script] if fmt == "html" else []):
        problems.append("脚本和定好的不一样")
    if fmt == "html":
        policies = [n.attrs.get("content", "") for n in nodes if n.tag == "meta" and n.attrs.get("http-equiv") == "Content-Security-Policy"]
        if len(policies) != 1 or "default-src 'none'" not in policies[0] or "http" in policies[0]:
            problems.append("没有写明不许联网")
    text = "".join([t for _, t in copy.documents] + copy.extra).replace("\\", "/")
    book = str(Path(store.book_dir).resolve()).replace("\\", "/")
    private = [book, str(Path(store.book_dir)).replace("\\", "/"), str(Path.home()).replace("\\", "/"), store.get_book_meta()["book_id"]]
    if any(len(x) >= 6 and x in text for x in private):
        problems.append("里面写着书号或者这台电脑上的路径")


def _check_segments(due: _Due, content: str, by_id: dict[str, _Node], targets: dict[int, _Node], problems: list[str]) -> None:
    wrong: list[str] = []
    back = {sid: {a.attrs.get("href", "").partition("#")[2] for a in node.walk() if "back-link" in a.classes} for sid, node in by_id.items()}
    for sid, node in by_id.items():
        if sid not in due.segments:
            continue
        seg, state, shown = due.segments[sid], due.states[sid], due.shown[sid]
        table = seg["role"] == "表"
        texts = [n for n in node.walk() if "text" in n.classes]
        sources = [n for n in node.walk() if "src-text" in n.classes]
        silent = seg["role"] == "图" and state == "无文字"
        if (node.attrs["data-role"], node.attrs.get("data-state"), len(texts)) != (seg["role"], state, 0 if silent else 1):
            wrong.append(sid)
            continue
        if texts and _read_text(texts[0]) != (_cells(shown) if table else _words(shown)):
            wrong.append(sid)
        paired = content == "source" and state not in ("无文字", "没译成", "不译")
        if [_read_text(n) for n in sources] != ([_cells(seg["text"]) if table else _words(seg["text"])] if paired else []):
            problems.append(f"段 {sid} 的原文对照对不上")
        plain = _words(seg["text"]).strip()
        if content != "source" and state not in _SHOWS_SOURCE and len(plain) >= 20 and plain not in _words(shown) and plain in node.text():
            problems.append(f"段 {sid} 把原文也带进来了")
        refs = [a for t in texts for a in t.walk() if a.tag == "a" and "ref" in a.classes and "ai" not in a.classes]
        want = [t for t in NOTE_MARKER_RE.findall(shown) if t in due.segments]
        if [targets[id(a)].attrs.get("data-seg") for a in refs] != want:
            problems.append(f"段 {sid} 的注号指得不对")
        elif any(a.attrs.get("id") not in back.get(t, ()) for a, t in zip(refs, want)):
            problems.append(f"段 {sid} 的注跳不回来")
    if wrong:
        problems.append(f"有 {len(wrong)} 段的字和这一版书稿不一样：{'、'.join(wrong[:5])}")


def _check_ai_notes(due: _Due, nodes: list[_Node], by_id: dict[str, _Node], targets: dict[int, _Node], problems: list[str]) -> None:
    made = [n for n in nodes if "ai-note" in n.classes]
    got = {n.attrs.get("data-note", ""): "".join(x.text() for x in n.walk() if "note-text" in x.classes) for n in made}
    want = {n["note_id"]: _safe(n["text"]) for n in due.notes}
    if len(made) != len(want) or got != want:
        problems.append(f"AI 注对不上：应有 {len(want)} 条，实有 {len(made)} 条")
        return
    refs = [a for a in nodes if a.tag == "a" and {"ref", "ai"} <= a.classes]
    for note in due.notes:
        mine = [a for a in refs if targets[id(a)].attrs.get("data-note") == note["note_id"]]
        holder = by_id.get(note["segment_id"])
        box = next(n for n in made if n.attrs.get("data-note") == note["note_id"])
        if len(mine) != 1 or holder is None or holder not in mine[0].up() or not any(
                "back-link" in a.classes and targets[id(a)] is mine[0] for a in box.walk() if a.tag == "a"):
            problems.append(f"AI 注 {note['note_id']} 的标记或者跳转不对")
    if len(refs) != len(want):
        problems.append("AI 注的标记和注的条数对不上")


def _check_guide_and_front(due: _Due, nodes: list[_Node], problems: list[str]) -> None:
    if [n.text() for n in nodes if "guide-text" in n.classes] != [_safe(x) for x in due.guide]:
        problems.append(f"导读对不上：应有 {len(due.guide)} 段")
    front, title = due.basis.get("题名区", {}), _safe(due.full["title"])
    heading = [n.text() for n in nodes if "book-title" in n.classes]
    lines = {css: "".join(n.text() for n in nodes if n.tag == "p" and css in n.classes) for css in ("origin", "author", "notice")}
    if heading != [title] or _safe(front.get("原书名", "")) not in lines["origin"] or _safe(front.get("作者", "")) not in lines["author"] \
            or "本书由 AI 翻译" not in lines["notice"]:
        problems.append("卷首的书名、原书名、作者或声明对不上")


def _check_listing(due: _Due, copy: _Copy, problems: list[str]) -> None:
    """阅读软件书架上看到的书名、作者。"""
    if copy.listing is None:
        return
    titles, creators = copy.listing
    author = _safe(due.basis.get("题名区", {}).get("作者", ""))
    if titles != [_safe(due.full["title"])] or (author and creators != [author]):
        problems.append("书目信息里的书名或作者对不上")


def _check_toc(due: _Due, nodes: list[_Node], by_id: dict[str, _Node], targets: dict[int, _Node], problems: list[str]) -> None:
    want, got = due.toc(), []
    for a in nodes:
        if "toc-link" in a.classes:
            depth = sum(n.tag == "ol" for n in a.up())
            got.append((depth, targets[id(a)].attrs.get("data-seg"), a.text(lambda n: n.tag == "sup")))
    if got != want:
        n = next((i for i, (x, y) in enumerate(zip(want, got)) if x != y), min(len(want), len(got)))
        problems.append(f"目录对不上：应有 {len(want)} 条，实有 {len(got)} 条，从第 {n + 1} 条起不一样")
    merged = {r["segment_id"]: r.get("连着") for r in due.basis["目录"]}
    run_in = {r["segment_id"] for r in due.basis["目录"] if r["text"] is not None}
    for depth, sid, _ in want:
        for each in filter(None, (sid, merged.get(sid))):
            if each in by_id and due.segments[each]["role"] == "标题" and each not in run_in:
                if not any("text" in n.classes and n.tag == f"h{min(depth + 1, 6)}" for n in by_id[each].walk()):
                    problems.append(f"段 {each} 的题名层级不对")


def _check_pictures(due: _Due, content: str, copy: _Copy, nodes: list[_Node], by_id: dict[str, _Node], problems: list[str]) -> None:
    def shows(node: _Node, want: bytes) -> bool:
        data = copy.image(node.attrs.get("src", ""))
        return data is not None and _same_picture(want, data)

    first = min(due.pages, key=lambda p: p["source_page_no"])
    covers = [n for n in nodes if n.tag == "img" and "cover" in n.classes]
    if len(covers) != 1 or not shows(covers[0], due.page_image(first)):
        problems.append("封面不是原书首页")
    elif (item := getattr(copy, "cover_item", None)) is not None and item != [covers[0].attrs["src"]]:
        problems.append("封面没有登记")

    figures = [s for s in due.order if due.segments[s]["role"] == "图"]
    images = [n for n in nodes if n.tag == "img" and "figure" in n.classes]
    owners = [next((a.attrs["data-seg"] for a in n.up() if "data-seg" in a.attrs), "") for n in images]
    if owners != figures:
        problems.append(f"图的处数对不上：应有 {len(figures)}，实有 {len(images)}")
    elif wrong := [sid for sid, n in zip(owners, images) if not shows(n, due.figure(sid))]:
        problems.append(f"图放错了：{'、'.join(wrong[:5])}")

    lost = [int(n.attrs.get("data-page", 0)) for n in nodes if "lost-page" in n.classes]
    if lost != due.pending:
        problems.append(f"没抄出来的页对不上：应有 {due.pending}，实有 {lost}")

    scans = [n for n in nodes if n.tag == "figure" and "scan" in n.classes]
    numbers = sorted(p["source_page_no"] for p in due.pages) if content == "scan" else []
    if [int(n.attrs.get("data-page", 0)) for n in scans] != numbers:
        problems.append(f"整页扫描对不上：应有 {len(numbers)} 页照原书次序各一张，实有 {len(scans)} 张")
        return
    if content != "scan":
        return
    pages = {p["source_page_no"]: p for p in due.pages}
    for node in scans:
        number = int(node.attrs["data-page"])
        if not any(n.tag == "img" and shows(n, due.page_image(pages[number])) for n in node.walk()):
            problems.append(f"原书第 {number} 页的扫描图不对")
    # 每一段正文排在它开始那一页的扫描图之后；接着上一页的那几页要标出来
    reached, last, carried = 0, 0, set()
    for node in nodes:
        if node in scans:
            last = int(node.attrs["data-page"])
        elif "data-role" in node.attrs and node.attrs.get("data-seg") in due.main:
            sid = node.attrs["data-seg"]
            mine = [due.number[p] for p in due.segments[sid]["pages"]]
            reached = max(reached, mine[0])
            carried.update(p for p in mine if p > mine[0] and p > reached)
            if last != reached:
                problems.append(f"段 {sid} 和它开始那一页的扫描图没有排在一起")
                return
    marked = {int(scans[i - 1].attrs["data-page"]) for i in range(1, len(scans) + 1) if _followed_by_carried(scans[i - 1])}
    if marked != carried:
        problems.append("从上一页接来的地方没有标全")


def _followed_by_carried(node: _Node) -> bool:
    kids = [k for k in node.parent.kids if isinstance(k, _Node)]
    at = kids.index(node)
    return at + 1 < len(kids) and "carried" in kids[at + 1].classes


def _check_about(due: _Due, nodes: list[_Node], problems: list[str]) -> None:
    items = {n.attrs["data-item"]: n for n in nodes if n.tag == "dd" and "data-item" in n.attrs}
    if missing := [x for x in ("书名和作者", "版次", "原件", "没抄出来", "没对校", "没译成", "没校完", "没做的") if x not in items]:
        problems.append(f"书末说明少了 {'、'.join(missing)}")
        return
    for state in ("没译成", "没校完"):
        listed = Counter(n.attrs["data-seg"] for n in items[state].walk() if "data-seg" in n.attrs)
        if listed != Counter(s for s in due.segments if due.states[s] == state):
            problems.append(f"书末说明里{state}的段对不上")
