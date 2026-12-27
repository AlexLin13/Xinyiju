"""把 export_book 排好的内容装成 HTML 或 EPUB 3 写到盘上。样式和脚本是这里的固定字串，不拼书里的字。

HTML：不带扫描图的是一个文件，图写成 data:；带扫描图的是一个文件夹（index.html 和 images）。EPUB：一个文件。
图只在写的时候读，压得小就用压过的，压不小用原样；所以照原样大小算出的预计大小不会小于实际。
"""
# 依 GNU AGPLv3 第 7 条，这里写进导出书的样式、脚本和说明文字另有附加许可，见 docs/许可/附加许可.txt。

from __future__ import annotations

import base64
import datetime
import hashlib
import re
import struct
import uuid
import zipfile
import zlib
from pathlib import Path

from .export_book import SCAN, Doc, Picture
from .page_images import _decode_png_rgb

EPUB, HTML = "epub", "html"
# XML 里写不进去的控制字符照 � 显示
_BAD = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_IMG = re.compile(r'(<img\b[^<>]*?\ssrc=")(images/[^"]+)"')
_HREF = re.compile(r'(<a\b[^<>]*?\shref=")#([^"]+)"')
_ID = re.compile(r'<[a-z][^<>]*?\sid="([^"]+)"')


def is_folder(content: str, fmt: str) -> bool:
    return fmt == HTML and content == SCAN


def tail(content: str, fmt: str) -> str:
    return ".epub" if fmt == EPUB else "" if content == SCAN else ".html"


# --- 图 ---


def slim(png: bytes) -> bytes:
    """黑白灰的改存灰度，每个颜色抹掉最低两位（多半是扫描噪点）再压紧；像素一个不少。压不小的、不是本程序那种图的用原样。"""
    try:
        rgb, width, height = _decode_png_rgb(png)
    except ValueError:
        return png
    green = rgb[1::3]
    raw, colour = (green, 0) if rgb[0::3] == green == rgb[2::3] else (rgb, 2)
    raw = raw.translate(bytes((v & 0xFC) | (v >> 6) for v in range(256)))
    row = width * (3 if colour else 1)
    lines = b"".join(b"\x00" + raw[y * row:(y + 1) * row] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    made = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(lines, 6)) + chunk(b"IEND", b""))
    return made if len(made) < len(png) else png


# --- 拼文字 ---


def _clean(text: str) -> str:
    return _BAD.sub("\ufffd", text)


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _nav_block(doc: Doc, epub: bool) -> str:
    mark = ' epub:type="toc" id="toc"' if epub else ' id="toc"'
    return f'<nav class="toc"{mark}><h2>目录</h2>{doc.nav}</nav>'


def _used(doc: Doc) -> list[str]:
    """内容里实际引用到的图，照先后。"""
    text = doc.cover + doc.head + "".join(p.html for p in doc.parts)
    return list(dict.fromkeys(m[2] for m in _IMG.finditer(text)))


def _html_text(doc: Doc) -> str:
    """单页 HTML 的文字，图还是相对路径。"""
    img_src = "data: 'self' file:" if doc.content == SCAN else "data:"
    policy = (f"default-src 'none'; img-src {img_src}; style-src 'sha256-{_sha(STYLE)}'; script-src 'sha256-{_sha(SCRIPT)}'; "
              "base-uri 'none'; form-action 'none'")
    head = doc.head.replace('<header class="front">', f'<header class="front">{doc.cover.partition("<p")[0]}', 1)
    return _clean("\n".join([
        "<!DOCTYPE html>", '<html lang="zh-CN">', "<head>", '<meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">', '<meta name="referrer" content="no-referrer">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">', f"<title>{_esc(doc.title)}</title>",
        f"<style>{STYLE}</style>", "</head>", "<body>", head, _nav_block(doc, False), *(p.html for p in doc.parts),
        '<div class="note-panel" role="dialog" aria-label="注释" hidden></div>', f"<script>{SCRIPT}</script>", "</body>", "</html>", ""]))


def _sha(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


# --- EPUB ---


def _xhtml(title: str, body: str, kind: str = "") -> str:
    return _clean(
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" lang="zh-CN" xml:lang="zh-CN">\n<head>\n<meta charset="utf-8"/>\n'
        f'<title>{_esc(title)}</title>\n<link rel="stylesheet" type="text/css" href="style.css"/>\n</head>\n'
        f'<body{kind}>\n{body}\n</body>\n</html>\n')


def _epub_texts(doc: Doc) -> list[tuple[str, str]]:
    """EPUB 里除图以外的文件：（名字, 内容）。“#位置”换成指到哪个文件。"""
    documents = [("cover", f'<div class="cover-page" epub:type="cover">{doc.cover}</div>'),
                 ("front", doc.head), ("nav", _nav_block(doc, True)), *((p.name, p.html) for p in doc.parts)]
    where = {anchor: f"{name}.xhtml" for name, body in documents for anchor in _ID.findall(body)}

    def point(name: str, body: str) -> str:
        return _HREF.sub(lambda m: f'{m[1]}{"" if where[m[2]] == f"{name}.xhtml" else where[m[2]]}#{m[2]}"', body)

    pages = [(f"{name}.xhtml", _xhtml(doc.title, point(name, body))) for name, body in documents]
    pictures = _used(doc)
    cover = next(iter(pictures))
    nav, first = ' properties="nav"', ' properties="cover-image"'
    items = [f'<item id="{name}" href="{name}.xhtml" media-type="application/xhtml+xml"{nav if name == "nav" else ""}/>' for name, _ in documents]
    items += [f'<item id="img-{n}" href="{path}" media-type="image/png"{first if path == cover else ""}/>' for n, path in enumerate(pictures, start=1)]
    items.append('<item id="style" href="style.css" media-type="text/css"/>')
    ident = uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256("".join(t for _, t in pages).encode()).hexdigest())
    spine = "\n".join(f'<itemref idref="{name}"/>' for name, _ in documents)
    manifest = "\n".join(items)
    creator = f"<dc:creator>{_esc(doc.author)}</dc:creator>\n" if doc.author else ""
    package = _clean(
        '<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id" '
        'xml:lang="zh-CN">\n<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'<dc:identifier id="book-id">urn:uuid:{ident}</dc:identifier>\n<dc:title>{_esc(doc.title)}</dc:title>\n'
        f"<dc:language>zh-CN</dc:language>\n{creator}"
        f'<meta property="dcterms:modified">{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ}</meta>\n</metadata>\n'
        f"<manifest>\n{manifest}\n</manifest>\n<spine>\n{spine}\n</spine>\n</package>\n")
    container = ('<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>\n</container>\n')
    return [("mimetype", "application/epub+zip"), ("META-INF/container.xml", container), ("OEBPS/content.opf", package),
            ("OEBPS/style.css", EPUB_STYLE), *((f"OEBPS/{name}", text) for name, text in pages)]


# --- 预计和写 ---


def estimate(doc: Doc, fmt: str) -> int:
    """写出来最多多大：文字照实算，图照没压过的原样算。"""
    pictures = [doc.pictures[name] for name in _used(doc)]
    if fmt == EPUB:
        texts = _epub_texts(doc)
        return sum(len(t.encode()) + 2 * len(n.encode()) + 160 for n, t in texts) + sum(p.size + 200 for p in pictures) + 4096
    text = len(_html_text(doc).encode())
    if doc.content == SCAN:
        return text + sum(p.size for p in pictures)
    used = [m[2] for m in _IMG.finditer(_html_text(doc))]
    return text + sum(4 * -(-doc.pictures[name].size // 3) + 40 for name in used)


def names(doc: Doc, fmt: str) -> list[str]:
    """文件夹里的各个相对路径，量路径长度用；单个文件的是空的。"""
    return ["index.html", *_used(doc)] if is_folder(doc.content, fmt) else []


def _save(path: Path, parts: list[bytes]) -> None:
    with path.open("xb") as out:
        for part in parts:
            out.write(part)
        out.flush()


def write(doc: Doc, fmt: str, temp: Path) -> None:
    """写到 temp（文件或者文件夹，事先都没有）。"""
    if fmt == EPUB:
        with zipfile.ZipFile(temp, "x") as pack:
            for name, text in _epub_texts(doc):
                how = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
                pack.writestr(zipfile.ZipInfo(name), text.encode(), compress_type=how)
            for name in _used(doc):
                pack.writestr(zipfile.ZipInfo(f"OEBPS/{name}"), slim(doc.pictures[name].load()), compress_type=zipfile.ZIP_STORED)
        return
    text = _html_text(doc)
    if doc.content == SCAN:
        (temp / "images").mkdir(parents=True)
        for name in _used(doc):
            _save(temp / name, [slim(doc.pictures[name].load())])
        _save(temp / "index.html", [text.encode()])
        return
    made: dict[str, bytes] = {}
    with temp.open("xb") as out:
        pos = 0
        for m in _IMG.finditer(text):
            out.write(text[pos:m.start(2)].encode())
            if m[2] not in made:
                made[m[2]] = base64.b64encode(slim(doc.pictures[m[2]].load()))
            out.write(b"data:image/png;base64," + made[m[2]])
            pos = m.end(2)
        out.write(text[pos:].encode())
        out.flush()


# --- 样式和脚本 ---

_BASE = """
body { overflow-wrap: anywhere; line-height: 1.8; }
h1 { font-size: 1.6em; text-align: center; }
h2, h3, h4, h5, h6 { line-height: 1.5; }
h2 { font-size: 1.3em; text-align: center; }
h3 { font-size: 1.15em; }
h4, h5, h6 { font-size: 1em; }
.cover { display: block; max-width: 100%; max-height: 90vh; height: auto; margin: 0 auto; }
.cover-title { font-size: 1.6em; text-align: center; margin: .6em 0 .2em; }
.cover-author, .origin, .author, .notice, .scope { text-align: center; font-size: .85em; }
.toc ol { list-style: none; padding-left: 1.4em; }
.toc > ol { padding-left: 0; }
.seg { margin: 0 0 .9em; }
.text, .src-text, .note-text, .guide-text { white-space: pre-wrap; }
.seg[data-role="正文"] > div.text { text-indent: 2em; }
.src-text { font-size: .9em; opacity: .75; margin: .3em 0; }
table { border-collapse: collapse; max-width: 100%; margin: .5em 0; font-size: .9em; }
td { border: 1px solid #999; padding: .2em .5em; white-space: pre-wrap; vertical-align: top; }
figure { margin: 1.5em 0; text-align: center; }
img.figure, img.scan { display: block; max-width: 100%; height: auto; margin: 0 auto; }
figcaption { font-size: .85em; }
.carried, .untranslated, .loose, .lost, .back { font-size: .8em; }
.lost-page { border: 1px dashed #999; padding: .5em; text-align: center; }
sup { font-size: .65em; line-height: 0; vertical-align: super; }
.ref { text-decoration: none; }
.next { margin-left: .35em; }
.gap { text-decoration: underline dotted; }
.note-head { margin: .8em 0 .2em; font-size: 1em; }
"""

EPUB_STYLE = _BASE

STYLE = """
[hidden] { display: none !important; }
* { box-sizing: border-box; }
:root { color-scheme: light dark; --paper: #FAF7F0; --ink: #252822; --link: #294764; }
@media (prefers-color-scheme: dark) { :root { --paper: #1C2229; --ink: #E8E4DD; --link: #A9CFF4; } }
html { background: var(--paper); }
body { margin: 0; padding: 32px 20px 80px; background: var(--paper); color: var(--ink);
  font-family: Georgia, "Noto Serif SC", "Source Han Serif SC", "Songti SC", "SimSun", serif; font-size: 20px; }
body > * { max-width: 34em; margin-left: auto; margin-right: auto; }
a { color: var(--link); }
.table-wrap, table { overflow-x: auto; }
table.text, table.src-text { display: block; }
.about, .this-copy, .empty-pages { font-size: .85em; }
.about dt { margin-top: .8em; font-weight: bold; }
.about dd { margin: 0; }
.note-panel { position: fixed; left: 0; right: 0; bottom: 0; max-width: 34em; max-height: 50vh; margin: 0 auto; padding: 8px 16px 16px;
  overflow-y: auto; background: var(--paper); border: 1px solid var(--link); border-bottom: 0; border-radius: 8px 8px 0 0; }
.panel-bar { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 480px) { body { padding: 16px 14px 48px; } }
""" + _BASE

SCRIPT = """
(() => {
"use strict";
/* 点注号浮出这一条注；关掉、按 Esc、点别处都收起。没有脚本时链接照样跳过去。 */
const panel = document.querySelector(".note-panel");
let from = null;
const close = () => {
  if (panel.hidden) return;
  panel.hidden = true;
  panel.replaceChildren();
  if (from) from.focus({ preventScroll: true });
};
const open = (note, link) => {
  const copy = note.cloneNode(true);
  copy.removeAttribute("id");
  for (const part of copy.querySelectorAll("[id]")) part.removeAttribute("id");
  for (const part of copy.querySelectorAll(".back")) part.remove();
  const bar = document.createElement("div");
  bar.className = "panel-bar";
  const go = document.createElement("a");
  go.href = "#" + note.id;
  go.textContent = "到书末看";
  go.className = "panel-go";
  const shut = document.createElement("button");
  shut.type = "button";
  shut.className = "panel-close";
  shut.textContent = "关闭";
  bar.append(go, shut);
  if (!panel.contains(link)) from = link;
  panel.replaceChildren(bar, copy);
  panel.hidden = false;
  shut.focus({ preventScroll: true });
};
document.addEventListener("click", (event) => {
  if (event.button || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
  const link = event.target.closest("a");
  if (event.target.closest(".panel-close")) return close();
  if (link && link.matches(".panel-go")) return setTimeout(close);  // 当场拿掉链接，跳转就不发生了
  if (link && link.matches(".ref")) {
    const note = document.getElementById(link.getAttribute("href").slice(1));
    if (!note) return;
    event.preventDefault();
    open(note, link);
  } else if (!panel.contains(event.target)) {
    close();
  }
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
})();
"""
