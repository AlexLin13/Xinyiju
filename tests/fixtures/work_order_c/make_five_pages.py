"""重做 originals/薄线_五页.pdf：把 good/ 里的五页照录重新排版，画成页图，再包成 PDF。

用法（在仓库根目录）：python tests/fixtures/work_order_c/make_five_pages.py <存到哪里.pdf>

- 文字只取自 good/transcribe_p1..p5.json，出处见 MANIFEST.md。第 5 页的插图是这里用线条画的，不照任何一幅旧图。
- 字用 Windows 自带的 Times New Roman（times.ttf、timesi.ttf）画成图片，PDF 里不带字体文件。
- 每页是一张四级灰度图，下面垫一层看不见的文字，好让“推荐试读页”有字可看。识读只用图。
- 照录里认不出的地方，页上印一块墨渍。
- 不写时间、随机号、用户名和路径。同一台机器每次逐字节相同；字体、pypdfium2 或 zlib 的版本不同，
  字节会变，那时要连同 MANIFEST.md 里列的几处校验值一起改。
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import random
import re
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as c

HERE = Path(__file__).resolve().parent
LONG_SIDE = 2400  # 页图长边像素
GAP = "【此处识别不清晰】"
MARK = re.compile(r"(\[\[注:[^\]]+\]\]|" + GAP + ")")


@dataclass(frozen=True)
class Sheet:
    """一页的版心。单位是点，上下都从页顶量。"""

    width: float
    height: float
    left: float
    right: float
    head: float  # 页眉那一行的基线
    top: float  # 正文第一行的基线
    body: float  # 正文字号
    lead: float
    small: float = 0.0  # 原注字号
    small_lead: float = 0.0
    head_italic: bool = False


# 字号挑到有零有整，是为了让没说完就到页底的那一行差不多排满，看得出它接到下一页
SHEETS = (
    Sheet(345, 623, 40, 305, 57, 79, 11.25, 12.6, head_italic=True),
    Sheet(345, 623, 40, 305, 57, 79, 10.6, 12.6, head_italic=True),
    Sheet(235.4, 393.4, 24, 215, 25, 41, 7.82, 8.1, 5.86, 6.6),
    Sheet(235.4, 393.4, 20, 211, 21, 37, 7.74, 8.3, 6.0, 6.7),
    Sheet(327.06, 543.06, 47, 300, 45, 63, 10.16, 11.2),
)


class Page:
    """一页的草稿：往上放字和线，最后画成灰度图。字同时记进看不见的文字层。"""

    def __init__(self, sheet: Sheet) -> None:
        self.sheet, self.doc = sheet, pdfium.PdfDocument.new()
        self.page = self.doc.new_page(sheet.width, sheet.height)
        self.fonts = {name: self._font(name) for name in ("times.ttf", "timesi.ttf")}
        self.hidden: list[tuple[float, float, float, float, str]] = []

    def _font(self, name: str):
        data = (Path(os.environ.get("WINDIR", "")) / "Fonts" / name).read_bytes()
        raw = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        return c.FPDFText_LoadFont(self.doc, raw, len(data), c.FPDF_FONT_TRUETYPE, True)

    def width(self, words: str, size: float, font: str = "times.ttf") -> float:
        total, one = 0.0, ctypes.c_float()
        for ch in words:
            c.FPDFFont_GetGlyphWidth(self.fonts[font], ord(ch), size, one)
            total += one.value
        return total

    def _insert(self, thing) -> None:
        c.FPDFPage_InsertObject(self.page, thing)

    def write(self, x: float, y: float, words: str, size: float, font: str = "times.ttf") -> None:
        thing = c.FPDFPageObj_CreateTextObj(self.doc, self.fonts[font], size)
        raw = (words + "\0").encode("utf-16-le")
        c.FPDFText_SetText(thing, ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.POINTER(ctypes.c_ushort)))
        c.FPDFPageObj_Transform(thing, 1, 0, 0, 1, x, self.sheet.height - y)
        self._insert(thing)

    def path(self, points: list[tuple[float, float]], *, line: float = 0.0, grey: int = 0, fill: int | None = None, closed: bool = False) -> None:
        """过这些点画一条圆滑的线；closed 是首尾相接。"""
        n, high = len(points), self.sheet.height
        thing = c.FPDFPageObj_CreateNewPath(points[0][0], high - points[0][1])
        at = (lambda i: points[i % n]) if closed else (lambda i: points[min(max(i, 0), n - 1)])
        for i in range(n if closed else n - 1):
            a, b, d, e = at(i - 1), at(i), at(i + 1), at(i + 2)
            c.FPDFPath_BezierTo(thing, b[0] + (d[0] - a[0]) / 6, high - b[1] - (d[1] - a[1]) / 6,
                                d[0] - (e[0] - b[0]) / 6, high - d[1] + (e[1] - b[1]) / 6, d[0], high - d[1])
        if closed:
            c.FPDFPath_Close(thing)
        if fill is not None:
            c.FPDFPageObj_SetFillColor(thing, fill, fill, fill, 255)
        c.FPDFPageObj_SetStrokeColor(thing, grey, grey, grey, 255)
        c.FPDFPageObj_SetStrokeWidth(thing, line)
        c.FPDFPageObj_SetLineCap(thing, c.FPDF_LINECAP_ROUND)
        c.FPDFPath_SetDrawMode(thing, c.FPDF_FILLMODE_NONE if fill is None else c.FPDF_FILLMODE_WINDING, line > 0)
        self._insert(thing)

    def rule(self, left: float, right: float, y: float, line: float) -> None:
        self.path([(left, y), (right, y)], line=line)

    def grey(self) -> tuple[bytes, int, int]:
        c.FPDFPage_GenerateContent(self.page)
        picture = self.page.render(scale=LONG_SIDE / max(self.sheet.width, self.sheet.height), grayscale=True)
        wide, high, stride, raw = picture.width, picture.height, picture.stride, bytes(picture.buffer)
        return b"".join(raw[y * stride:y * stride + wide] for y in range(high)), wide, high


# --- 排字 ---

BLOT = 1.35  # 墨渍占几个字号宽
Word = list[tuple[str, str]]  # 一个词由几截拼成：（字 / 注号 / 墨渍，内容）


def words_of(text: str) -> list[Word]:
    found = []
    for word in text.replace(" [[注:", "\u00a0[[注:").split(" "):
        parts = [("墨渍", "") if x == GAP else ("注号", x[4:-2]) if x.startswith("[[注:") else ("字", x) for x in MARK.split(word) if x]
        found.append(parts)
    return found


def word_width(page: Page, word: Word, size: float) -> float:
    return sum(size * BLOT if kind == "墨渍" else page.width(x, size * (0.65 if kind == "注号" and x not in "*†" else 1)) for kind, x in word)


def lines_of(page: Page, words: list[Word], size: float, room: float, indent: float) -> list[tuple[list[Word], float, float]]:
    """贪心断行。交回每行的词、起头缩进多少、照平常字距有多宽。"""
    space, lines, now, used = page.width(" ", size), [], [], indent
    for word in words:
        wide = word_width(page, word, size)
        if now and used + space * 0.85 * len(now) + wide > room:
            lines.append((now, indent))
            now, used, indent = [], 0.0, 0.0
        now, used = [*now, word], used + wide
    lines.append((now, indent))
    return [(ws, start, start + sum(word_width(page, w, size) for w in ws) + space * (len(ws) - 1)) for ws, start in lines]


def blot(page: Page, x: float, y: float, size: float, chance: random.Random) -> None:
    """认不出的几个字：一块墨渍。"""
    for k in range(7):
        cx, cy, r = x + size * (0.25 + 0.14 * k), y - size * chance.uniform(0.18, 0.42), size * chance.uniform(0.17, 0.25)
        ring = [(cx + r * chance.uniform(0.8, 1.3) * math.cos(k * math.pi / 4), cy + r * chance.uniform(0.7, 1.1) * math.sin(k * math.pi / 4))
                for k in range(8)]
        page.path(ring, fill=chance.choice((40, 60, 80)), closed=True)


def set_block(page: Page, words: list[Word], y: float, size: float, lead: float, *, indent: float, runs_on: bool,
              chance: random.Random, stop: int | None = None) -> tuple[float, list[Word]]:
    """排一块字，交回下一行的基线和没排的词。runs_on 是这块字接到下一页，末行也撑满；stop 是只排几行。"""
    s = page.sheet
    room, space = s.right - s.left, page.width(" ", size)
    lines = lines_of(page, words, size, room, indent)
    for k, (ws, start, natural) in enumerate(lines[:stop]):
        last = k == len(lines) - 1
        gap = space + (room - natural) / (len(ws) - 1) if len(ws) > 1 and (not last or (runs_on and natural > room * 0.75)) else space
        x, said = s.left + start, []
        for word in ws:
            here = ""
            for kind, piece in word:
                if kind == "墨渍":
                    blot(page, x, y, size, chance)
                    x += size * BLOT
                    continue
                part = size * (0.65 if kind == "注号" and piece not in "*†" else 1)
                page.write(x, y - (size * 0.33 if part < size else 0), piece, part)
                x, here = x + page.width(piece, part), here + piece
            said.append(here)
            x += gap
        page.hidden.append((s.left + start, y, size, x - gap - s.left - start, " ".join(said)))
        y += lead
    return y, [w for ws, _, _ in (lines[stop:] if stop else []) for w in ws]


def heading(page: Page, blocks: list[dict]) -> None:
    """页眉和页码：先照录的在左。"""
    s, y = page.sheet, page.sheet.head
    size = s.body if s.head_italic else s.body * 0.95
    title = next(b["text"] for b in blocks if not b["text"].isdigit())
    for k, text in enumerate(b["text"] for b in blocks):
        font = "timesi.ttf" if s.head_italic and text is title else "times.ttf"
        wide = page.width(text, size, font)
        x = (s.left + s.right - wide) / 2 if text is title else s.right - wide if k else s.left
        page.write(x, y, text, size, font)
        page.hidden.append((x, y, size, wide, text))


def compose(blocks: list[dict], sheet: Sheet, number: int) -> Page:
    page, chance = Page(sheet), random.Random(number)
    body, notes = [b for b in blocks if b["role"] == "正文"], [b for b in blocks if b["role"] == "原注"]
    figure = next((b for b in blocks if b["role"] == "图"), None)
    heading(page, [b for b in blocks if b["role"] == "略过"])
    y, size = sheet.top, sheet.body
    for block in body:
        first, final = block is body[0], block is body[-1]
        carried = first and (block["head_stamp"] or block["text"][0].islower())  # 接着上一页的，顶格起
        room_for, words = None, words_of(block["text"])
        if figure is not None and block is body[1]:  # 插图夹在这一段的句子中间
            room_for = int((figure["box"][1] * sheet.height - 16 - y) // sheet.lead) + 1
        y, rest = set_block(page, words, y, size, sheet.lead, indent=0 if carried else size * 1.1,
                            runs_on=final or room_for is not None, chance=chance, stop=room_for)
        if room_for is not None:
            left, up, right, down = figure["box"]
            draw_ape(page, left * sheet.width, up * sheet.height, right * sheet.width, down * sheet.height)
            small, base = size * 0.72, 0.695 * sheet.height
            wide = page.width(figure["text"], small)
            page.write((sheet.left + sheet.right - wide) / 2, base, figure["text"], small)
            page.hidden.append(((sheet.left + sheet.right - wide) / 2, base, small, wide, figure["text"]))
            y, _ = set_block(page, rest, base + 19, size, sheet.lead, indent=0, runs_on=False, chance=chance)
    if notes:
        page.rule(sheet.left, sheet.right, y - sheet.lead * 0.3, 0.5)  # 正文和原注之间的长线
        y += sheet.small_lead * 0.75
        marked = [(b, [[("注号", b["note_no"]), ("字", "\u00a0"), *words[0]], *words[1:]] if b["note_no"] else words)
                  for b in notes for words in [words_of(b["text"])]]
        for before, (block, words) in zip([None, *notes], marked):
            sign = block["note_no"]
            if sign in ("*", "†") and before is not None and before["note_no"] not in ("*", "†"):
                middle, half = (sheet.left + sheet.right) / 2, (sheet.right - sheet.left) / 8
                page.rule(middle - half, middle + half, y - sheet.small_lead * 0.25, 0.35)  # 两层注之间的短细线
                y += sheet.small_lead
            y, _ = set_block(page, words, y, sheet.small, sheet.small_lead, indent=sheet.small * 1.1 if sign else 0,
                             runs_on=bool(block["tail_stamp"]), chance=chance)
    return page


# --- 第 5 页的插图：树枝上坐着一只猩猩 ---


def draw_ape(page: Page, left: float, up: float, right: float, down: float) -> None:
    chance = random.Random(52)
    wide, high = right - left, down - up

    def at(x: float, y: float) -> tuple[float, float]:
        """画稿是 216×190 的一格，y 从下往上。"""
        return left + x / 216 * wide, down - y / 190 * high

    def curve(*points: tuple[float, float], line: float = 0.8, grey: int = 0, fill: int | None = None, closed: bool = False) -> None:
        page.path([at(*p) for p in points], line=line, grey=grey, fill=fill, closed=closed)

    def oval(x: float, y: float, rx: float, ry: float, **how) -> None:
        curve(*((x + rx * math.cos(k * math.pi / 5), y + ry * math.sin(k * math.pi / 5)) for k in range(10)), closed=True, **how)

    def limb(*joints: tuple[float, float, float], shade: int = 255, open_ends: bool = False) -> None:
        """一截手脚或树枝：沿着几个关节，各有粗细。open_ends 是两头不描线。"""
        sides: tuple[list, list] = ([], [])
        for i, (x, y, r) in enumerate(joints):
            (ax, ay, _), (bx, by, _) = joints[max(i - 1, 0)], joints[min(i + 1, len(joints) - 1)]
            far = math.hypot(bx - ax, by - ay)
            for side, sign in zip(sides, (1, -1)):
                side.append((x - sign * (by - ay) / far * r, y + sign * (bx - ax) / far * r))
        if not open_ends:
            curve(*sides[0], *reversed(sides[1]), closed=True, fill=shade, line=0.9)
            return
        one, two = sides
        page.path([at(*p) for p in (one[0], *one, one[-1], two[-1], *reversed(two), two[0])], fill=shade, closed=True)  # 角上的点写两遍，不变圆
        for side in sides:
            curve(*side, line=0.9)

    def fur(*joints: tuple[float, float, float], rows: int, droop: float = 5) -> None:
        """沿手脚排的毛：短线，朝下垂。"""
        for (ax, ay, ar), (bx, by, br) in zip(joints, joints[1:]):
            far = math.hypot(bx - ax, by - ay)
            for _ in range(int(far * rows / 6)):
                t, side = chance.random(), chance.uniform(-1, 1)
                r = (ar + (br - ar) * t) * side
                x, y = ax + (bx - ax) * t - (by - ay) / far * r, ay + (by - ay) * t + (bx - ax) / far * r
                lean, long = chance.uniform(-1.6, 1.6), droop * chance.uniform(0.7, 1.3)
                curve((x, y), (x + lean * 0.3, y - long * 0.55), (x + lean, y - long), line=0.45, grey=chance.choice((0, 40, 80)))

    def leaf(x: float, y: float, turn: float, long: float) -> None:
        dx, dy = math.cos(turn), math.sin(turn)
        tip, mid = (x + dx * long, y + dy * long), (x + dx * long * 0.45, y + dy * long * 0.45)
        curve((x, y), (mid[0] - dy * long * 0.2, mid[1] + dx * long * 0.2), tip, (mid[0] + dy * long * 0.2, mid[1] - dx * long * 0.2),
              closed=True, fill=235, line=0.6)
        curve((x, y), tip, line=0.35)

    # 树干、上下两根树枝
    for wood in (((196, 160, 7), (130, 172, 6), (70, 168, 5), (2, 178, 0.4)),
                 ((196, 26, 13), (130, 30, 11), (64, 26, 9), (2, 34, 0.4)),
                 ((196, 0, 18), (192, 60, 14), (197, 120, 13), (193, 190, 15))):
        limb(*wood, shade=255, open_ends=True)
        for (ax, ay, ar), (bx, by, br) in zip(wood, wood[1:]):
            for _ in range(9):  # 树皮的纹
                t, side, more = chance.uniform(0, 0.75), chance.uniform(-0.8, 0.8), chance.uniform(0.1, 0.25)
                ends = [(ax + (bx - ax) * u - (by - ay) / math.hypot(bx - ax, by - ay) * (ar + (br - ar) * u) * side,
                         ay + (by - ay) * u + (bx - ax) / math.hypot(bx - ax, by - ay) * (ar + (br - ar) * u) * side) for u in (t, t + more / 2, t + more)]
                curve(*ends, line=0.4, grey=70)
    for x, y in ((8, 178), (20, 172), (34, 176), (146, 170), (160, 166), (4, 36), (18, 30)):
        for _ in range(4):
            leaf(x, y, chance.uniform(0, 2 * math.pi), chance.uniform(13, 20))

    # 身子和手脚，从后往前
    raised = ((80, 112, 11), (58, 124, 8), (50, 146, 6.5), (60, 166, 5))
    resting = ((124, 108, 11), (148, 90, 8), (152, 66, 6.5), (138, 48, 5))
    legs = ((86, 58, 13), (62, 60, 10), (58, 42, 6), (70, 30, 5)), ((118, 58, 13), (142, 58, 10), (146, 42, 6), (130, 31, 5))
    trunk = ((101, 122, 22), (101, 90, 31), (101, 58, 31), (101, 40, 22))
    limb(*raised, shade=232)
    fur(*raised, rows=9, droop=9)
    limb(*trunk, shade=226)
    fur(*trunk, rows=26, droop=7)
    for leg in legs:
        limb(*leg, shade=232)
        fur(*leg, rows=11)
    limb(*resting, shade=232)
    fur(*resting, rows=9, droop=9)
    for x, y in ((58, 170), (71, 29), (129, 30), (137, 47)):  # 手和脚的指头
        for k in range(4):
            limb((x - 4.5 + 3 * k, y + 3, 1.7), (x - 4.5 + 3 * k, y - 2, 1.7), (x - 4.2 + 3 * k, y - 6, 1.2), shade=205)

    # 头和脸
    oval(101, 134, 23, 24, fill=226, line=0.9)
    for k in range(150):
        turn = chance.uniform(-0.35, math.pi + 0.35)
        r, long = chance.uniform(16, 23), chance.uniform(4, 8)
        x, y = 101 + r * math.cos(turn), 134 + r * math.sin(turn)
        curve((x, y), (x + math.cos(turn) * long * 0.5, y + math.sin(turn) * long * 0.5 - 0.6), (x + math.cos(turn) * long, y + math.sin(turn) * long - 2.4), line=0.45)
    oval(101, 131, 15.5, 18, fill=210, line=0.8)
    oval(101, 121, 11.5, 9.5, fill=238, line=0.7)
    for side in (-1, 1):
        oval(101 + side * 6.2, 137, 3.8, 3, fill=245, line=0.6)
        oval(101 + side * 6.0, 136.8, 1.8, 2, fill=0, line=0.2)
        curve((101 + side * 1.8, 141.6), (101 + side * 6, 142.8), (101 + side * 10.5, 141), line=0.9)
        curve((101 + side * 2.5, 132.6), (101 + side * 6, 131.8), (101 + side * 10, 133.4), line=0.4)
        oval(101 + side * 1.8, 126.6, 0.8, 1.1, fill=0, line=0.2)
    curve((92.5, 118.6), (97, 118), (101, 118.4), (105, 118), (109.5, 118.6), line=0.8)


# --- 包成 PDF ---

GREEK = "κώμη"  # 标准字体的常用码表里没有的几个字母，另排在 1 到 4 号


def hidden_text(page: Page) -> bytes:
    out = b"BT 3 Tr\n"
    for x, y, size, wide, words in page.hidden:
        raw = b"".join(bytes([GREEK.index(ch) + 1]) if ch in GREEK else ch.encode("cp1252") for ch in words.replace("\u00a0", " "))
        raw = raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        natural = page.width(words, size) or 1
        out += b"/F1 %.2f Tf %.1f Tz 1 0 0 1 %.2f %.2f Tm (%s) Tj\n" % (size, 100 * wide / natural, x, page.sheet.height - y, raw)
    return out + b"ET\n"


def pack(raw: bytes) -> bytes:
    return zlib.compress(raw, 9)


def make(folder: Path = HERE / "good") -> bytes:
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (4 + 3 * i) for i in range(len(SHEETS))), len(SHEETS)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding "
        b"/Differences [1 /kappa /omegatonos /uni03BC /eta] >> >>",
    ]
    for number, sheet in enumerate(SHEETS, start=1):
        blocks = json.loads((folder / f"transcribe_p{number}.json").read_text(encoding="utf-8"))["blocks"]
        page = compose(blocks, sheet, number)
        grey, wide, high = page.grey()
        level = bytes((v + 42) // 85 for v in range(256))
        rows = []
        for y in range(high):
            row = grey[y * wide:(y + 1) * wide].translate(level) + b"\x03" * (-wide % 4)
            rows.append(bytes(i << 6 | j << 4 | k << 2 | m for i, j, k, m in zip(row[0::4], row[1::4], row[2::4], row[3::4])))
        image, box = pack(b"".join(rows)), b"%g %g" % (sheet.width, sheet.height)
        draw = b"q %s cm /Im Do Q\n" % (b"%g 0 0 %g 0 0" % (sheet.width, sheet.height)) + hidden_text(page)
        text = pack(draw)
        at = 4 + 3 * (number - 1)
        objects += [
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %s] /Contents %d 0 R /Resources << /XObject << /Im %d 0 R >> /Font << /F1 3 0 R >> >> >>" % (box, at + 1, at + 2),
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(text), text),
            b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 2 /Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream"
            % (wide, high, len(image), image),
        ]
    out, table = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n", b""
    for number, body in enumerate(objects, start=1):
        table += b"%010d 00000 n \n" % len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    return out + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, table, len(objects) + 1, len(out))


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    made = make()
    Path(sys.argv[1]).write_bytes(made)
    print(f"{len(made)} 字节，SHA-256 {hashlib.sha256(made).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
