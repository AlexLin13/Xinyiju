"""把手写样书的版面排成一份真 PDF：标准字体，不写时间和随机号，同一份版面每次字节相同。

仓库里不放样书的 PDF 文件，用到时现造；造得对不对由回件册里登记的校验值核。
两种排法：原来的一种只求有字；“书页”照真书排，另起的段首行缩进，接上页的段不缩进，旁注排在页边，看不清的字盖一块墨。
要一份 PDF 文件（比如拿去给真模型读）：python -m xinyiju.sample_pdf <版面.json> <存到哪里.pdf>
"""

from __future__ import annotations

import hashlib
import json
import sys
import textwrap
from pathlib import Path
from typing import Any

from .models import NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT

WIDTH, HEIGHT, MARGIN = 600, 800, 80
_FONTS = {"正文": ("F1", 15, 62), "标题": ("F2", 19, 40), "原注": ("F1", 11, 84), "表": ("F1", 14, 60), "图": ("F3", 12, 70)}


def _line(font: str, size: int, x: float, y: float, words: str) -> bytes:
    raw = words.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"BT /%s %d Tf %.1f %.1f Td (%s) Tj ET\n" % (font.encode(), size, x, y, raw)


def _page(blocks: list[dict[str, Any]]) -> bytes:
    """页眉在顶、页码在底，正文从上往下，原注压在横线下面。"""
    out, y = b"", HEIGHT - 110.0
    notes = [b for b in blocks if b["role"] == "原注"]
    for block in blocks:
        role, text = block["role"], NOTE_MARKER_RE.sub(r" (\1)", block["text"])
        if role == "原注":
            continue
        if role == "略过":
            top = block["pos"] == "页眉"
            out += _line("F1", 11, WIDTH / 2 - len(text) * 3, HEIGHT - 50 if top else 40, text)
            continue
        if role == "图":
            left, up, right, down = block["box"]
            x0, x1, y0, y1 = left * WIDTH, right * WIDTH, (1 - down) * HEIGHT, (1 - up) * HEIGHT
            out += b"2 w %.1f %.1f %.1f %.1f re S\n" % (x0, y0, x1 - x0, y1 - y0)
            mid = (x0 + x1) / 2  # 一条两桅的小船
            for a, b, c, d in ((x0 + 30, y0 + 40, x1 - 30, y0 + 40), (x0 + 30, y0 + 40, x0 + 55, y0 + 18), (x0 + 55, y0 + 18, x1 - 55, y0 + 18),
                               (x1 - 55, y0 + 18, x1 - 30, y0 + 40), (mid, y0 + 40, mid, y1 - 15), (mid, y1 - 15, mid + 45, y0 + 50),
                               (mid + 45, y0 + 50, mid, y0 + 50), (mid - 40, y0 + 40, mid - 40, y1 - 35)):
                out += b"%.1f %.1f m %.1f %.1f l S\n" % (a, b, c, d)
            y = y0 - 18
        font, size, wide = _FONTS[role]
        for row in text.split("\n"):
            for part in textwrap.wrap(row, wide, expand_tabs=False, replace_whitespace=False) or [""]:
                if role == "表":
                    for k, cell in enumerate(part.split("\t")):
                        out += _line(font, size, MARGIN + 120 * k, y, cell)
                elif role in ("标题", "图"):
                    out += _line(font, size, max(MARGIN, WIDTH / 2 - len(part) * size * 0.25), y, part)
                else:
                    out += _line(font, size, MARGIN, y, part)
                y -= size * 1.45
        y -= size_gap(role)
    if notes:
        rows = [r for b in notes for r in textwrap.wrap(
            f"{b['note_no']}  {b['text']}" if b["note_no"] else b["text"], _FONTS["原注"][2])]
        base = 75 + 16 * len(rows)
        out += b"0.7 w %d %d m %d %d l S\n" % (MARGIN, base, MARGIN + 130, base)
        for k, row in enumerate(rows, start=1):
            out += _line("F1", 11, MARGIN, base - 16 * k, row)
    return out


def size_gap(role: str) -> float:
    return {"标题": 18.0, "图": 14.0}.get(role, 9.0)


# --- 照真书排 ---

_BOOK_FONTS = {"正文": ("F1", 13, 74), "标题": ("F2", 17, 44), "表": ("F1", 12, 70), "图": ("F3", 11, 76)}
SIDE = "页边"  # 位置写这个的正文块是旁注，排在它管的那一段旁边
_BLOT = b"/F2 40 Tf -9 Tc -9 Ts (\x95\x95\x95\x95\x95\x95) Tj 0 Tc 0 Ts"  # 几个大圆点叠成的墨渍，盖在看不清的字那里


def _words(font: str, size: float, x: float, y: float, words: str) -> bytes:
    """一行字；看不清的记号处印墨渍，注号印成上标。"""
    out = b"BT %.1f %.1f Td " % (x, y)
    for i, piece in enumerate(words.split(UNNUMBERED_GAP_TEXT)):
        out += (_BLOT if i else b"") + b"".join(
            b" /%s %.1f Tf %d Ts (%s) Tj" % (font.encode(), size * (0.65 if k % 2 else 1), 4 if k % 2 else 0, _raw(part))
            for k, part in enumerate(NOTE_MARKER_RE.split(piece)) if part)
    return out + b" ET\n"


def _raw(words: str) -> bytes:
    return words.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _book_page(blocks: list[dict[str, Any]], width: int, height: int) -> bytes:
    out, y, tops = b"", height - 100.0, {}
    room = (width - 2 * MARGIN) / (WIDTH - 2 * MARGIN)  # 横放的页一行多排些字
    for block in blocks:
        role, text = block["role"], block["text"]
        if role == "略过":
            out += _words("F1", 10, width / 2 - len(text) * 2.8, height - 50 if block["pos"] == "页眉" else 40, text)
        if role in ("略过", "原注") or block["pos"] == SIDE:
            continue
        tops[block["label"]] = y
        if role == "图":
            left, up, right, down = block["box"]
            out += _picture(left * width, right * width, (1 - down) * height, (1 - up) * height)
            y = (1 - down) * height - 18
        font, size, wide = _BOOK_FONTS[role]
        for row in text.split("\n"):
            if role == "表":
                for k, cell in enumerate(row.split("\t")):
                    out += _words(font, size, MARGIN + 140 * room * k, y, cell)
                y -= size * 1.5
                continue
            fresh = "    " if role == "正文" and not block["head_stamp"] else ""  # 另起的段缩进，接上页的顶格
            for k, part in enumerate(_wrap(fresh + text, int(wide * room))):
                x = max(MARGIN, width / 2 - len(part) * size * (0.33 if role == "标题" else 0.22)) if role in ("标题", "图") else MARGIN + (22 if fresh and not k else 0)
                out += _words(font, size, x, y, part.strip())
                y -= size * 1.42
        y -= size_gap(role) if role != "正文" else 2
    for block in blocks:
        if block["pos"] == SIDE:
            at = tops[block["belongs_to"][0]]
            for k, part in enumerate(textwrap.wrap(block["text"], 15)):
                out += _words("F3", 8.5, 10, at - 10 * k, part)
    notes = [f"{b['note_no']}  {b['text']}" if b["note_no"] else b["text"] for b in blocks if b["role"] == "原注"]
    rows = [r for text in notes for r in textwrap.wrap(text, int(92 * room))]
    if rows:
        base = 66 + 13 * len(rows)
        out += b"0.7 w %d %d m %d %d l S\n" % (MARGIN, base, MARGIN + 130, base)
        out += b"".join(_words("F1", 10, MARGIN, base - 14 - 13 * k, row) for k, row in enumerate(rows))
        if y < base:
            raise ValueError(f"这一页排不下：{blocks[0]['text'][:20]}")
    return out


def _wrap(text: str, wide: int) -> list[str]:
    """注号记号算一两个字宽，换行时不把它切开。"""
    marks = NOTE_MARKER_RE.findall(text)
    lines = textwrap.wrap(NOTE_MARKER_RE.sub("\u0001", text), wide, drop_whitespace=True) or [""]
    kept = iter(marks)
    return ["".join(f"[[注:{next(kept)}]]" if c == "\u0001" else c for c in line) for line in lines]


def _picture(x0: float, x1: float, y0: float, y1: float) -> bytes:
    """一个框，里面一条两桅的小船、一道水平线；照框的大小放大。"""
    def at(x: float, y: float) -> tuple[float, float]:
        return x0 + x * (x1 - x0), y0 + y * (y1 - y0)

    out = b"2 w %.1f %.1f %.1f %.1f re S\n" % (x0, y0, x1 - x0, y1 - y0)
    for line in (((.12, .3), (.88, .3), (.76, .14), (.24, .14), (.12, .3)), ((.5, .3), (.5, .9), (.74, .38), (.5, .38)),
                 ((.34, .3), (.34, .78), (.18, .38), (.34, .38)), ((.02, .1), (.98, .1))):
        points = [at(*p) for p in line]
        out += b"%.1f %.1f m " % points[0] + b"".join(b"%.1f %.1f l " % p for p in points[1:]) + b"S\n"
    return out


def make_book(sample: dict[str, Any]) -> bytes:
    """照版面册造一份“书页”排法的 PDF，和册里登记的校验值核过才交回。"""
    wide, flush = set(sample.get("横放的页", [])), {tuple(x) for x in sample.get("顶格的段", [])}
    blocks = [[{**b, "head_stamp": "顶格"} if (p["页"], b["label"]) in flush else b for b in p["块"]] for p in sample["页"]]
    pdf = make_pdf(blocks, wide={i for i, p in enumerate(sample["页"]) if p["页"] in wide}, book=True,
                   high=sample.get("页高", HEIGHT))
    if (got := hashlib.sha256(pdf).hexdigest()) != sample["PDF校验值"]:
        raise ValueError(f"现造的“{sample['名称']}”和登记的校验值不符：{got}")
    return pdf


def make_pdf(pages: list[list[dict[str, Any]]], *, book: bool = False, wide: Any = (), high: int = HEIGHT) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (6 + 2 * i) for i in range(len(pages))), len(pages)),
        *(b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding /WinAnsiEncoding >>" % n
          for n in (b"Times-Roman", b"Times-Bold", b"Times-Italic")),
    ]
    for i, blocks in enumerate(pages):
        width, height = (HEIGHT, min(WIDTH, high)) if i in wide else (WIDTH, high)
        content = _book_page(blocks, width, height) if book else _page(blocks)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> >>" % (width, height, 7 + 2 * i))
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + (b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                  % (len(objects) + 1, table, len(objects) + 1, len(out)))


if __name__ == "__main__":
    Path(sys.argv[2]).write_bytes(make_book(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))))
