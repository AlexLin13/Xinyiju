"""自制八页书《Notes from the Tide Mill》的 PDF。只用标准库，不引产品代码；不写时间和随机号，每次造出来逐字节相同。

字是为测试自己写的。版式照真书：六英寸宽的小开本、起章下沉、两端对齐、段首缩进、接上页的段顶格、注号上标、长注压在横线下、两张线描图。
书上印的字写在这里，照录的期望另写在 fixtures/bonfire_book/答案.json，两边各写各的，由用例对。
要一份文件：python tests/bonfire_pdf.py <存到哪里.pdf>
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

W, H, SIDE, HEAD, FOOT = 432, 560, 58, 516, 36
ROMAN, BOLD, ITALIC = "F1", "F2", "F3"
SHA256 = "bf0c82d6d49ab4981142ca30b2f344b0b4dbb9dc0be96c944d9b0682521af677"

# Adobe 公布的 Times-Roman 字宽（千分之一字号），两端对齐要用。别的字体只居中，照它估。
_WIDE = {**dict.fromkeys("0123456789$_", 500), **dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    722, 667, 667, 722, 611, 556, 722, 722, 333, 389, 722, 611, 889, 722, 722, 556, 722, 667, 556, 611, 722, 722, 944, 722, 722, 611))),
    **dict(zip("abcdefghijklmnopqrstuvwxyz", (
        444, 500, 444, 500, 444, 333, 500, 500, 278, 278, 500, 278, 778, 500, 500, 500, 500, 333, 389, 278, 500, 500, 722, 500, 500, 444))),
    " ": 250, ".": 250, ",": 250, ";": 278, ":": 278, "-": 333, "'": 180, "&": 778, "(": 333, ")": 333}


def width(words: str, size: float) -> float:
    return sum(_WIDE[c] for c in words) * size / 1000


def show(font: str, size: float, x: float, y: float, words: str, gap: float = 0.0) -> str:
    raw = words.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /{font} {size:g} Tf {gap:.3f} Tw {x:.2f} {y:.2f} Td ({raw}) Tj ET\n"


def centred(font: str, size: float, y: float, words: str) -> str:
    return show(font, size, (W - width(words, size)) / 2, y, words)


def paragraph(words: str, y: float, *, size: float = 11, leading: float = 15.5, indent: float = 18, mark: str = "", to_edge: bool = False) -> tuple[str, float]:
    """一段两端对齐的字。mark 是段末的上标注号；to_edge：最后一行也撑满（这一段到页底还没完）。交回画法和下一行的高度。"""
    lines, line, room = [], [], W - 2 * SIDE - indent
    for word in words.split():
        if line and width(" ".join([*line, word]), size) > room:
            lines.append(line)
            line, room = [], W - 2 * SIDE
        line.append(word)
    lines.append(line)
    out = ""
    for n, line in enumerate(lines):
        text, left = " ".join(line), indent if n == 0 else 0
        spare = W - 2 * SIDE - left - width(text, size)
        last = n == len(lines) - 1
        gap = spare / (len(line) - 1) if len(line) > 1 and (not last or to_edge) else 0
        out += show(ROMAN, size, SIDE + left, y, text, gap)
        if last and mark:
            out += show(ROMAN, size * .62, SIDE + left + width(text, size) + .8, y + size * .36, mark)
        y -= leading
    return out, y


def lines(points: list[tuple[float, float]], box: tuple[float, float, float, float]) -> str:
    x0, y0, x1, y1 = box
    at = [f"{x0 + x * (x1 - x0):.2f} {y0 + y * (y1 - y0):.2f}" for x, y in points]
    return f"{at[0]} m " + " ".join(f"{p} l" for p in at[1:]) + " S\n"


def frame(box: tuple[float, float, float, float]) -> str:
    return f"1.2 w {box[0]:.2f} {box[1]:.2f} {box[2] - box[0]:.2f} {box[3] - box[1]:.2f} re S .8 w\n"


def gates(box: tuple[float, float, float, float]) -> str:
    """水闸：两根柱、一道横梁、两扇门和低处的水。"""
    out = frame(box) + lines([(.2, .12), (.2, .86), (.8, .86), (.8, .12)], box) + lines([(.14, .92), (.86, .92)], box)
    for a, b in ((.24, .48), (.52, .76)):
        out += lines([(a, .16), (a, .8), (b, .8), (b, .16), (a, .16)], box) + lines([(a, .16), (b, .8)], box)
    return out + "".join(lines([(.04 + .02 * k, .05 + .035 * k), (.96 - .02 * k, .05 + .035 * k)], box) for k in range(3))


def mill(box: tuple[float, float, float, float]) -> str:
    """堤道上看的磨坊：山墙、屋顶、窗、水轮、堤道。"""
    out = frame(box) + lines([(.3, .24), (.3, .62), (.5, .88), (.7, .62), (.7, .24)], box) + lines([(.3, .62), (.7, .62)], box)
    for x in (.38, .56):
        out += lines([(x, .42), (x, .54), (x + .07, .54), (x + .07, .42), (x, .42)], box)
    wheel = [(.78, .24), (.84, .28), (.87, .37), (.84, .46), (.78, .5), (.72, .46), (.69, .37), (.72, .28), (.78, .24)]
    out += lines(wheel, box) + lines([(.78, .24), (.78, .5)], box) + lines([(.69, .37), (.87, .37)], box)
    return out + lines([(.02, .24), (.98, .24)], box) + lines([(.02, .14), (.98, .18)], box)


def running(number: int) -> str:
    return centred(ITALIC, 9, HEAD, "NOTES FROM THE TIDE MILL") + centred(ROMAN, 9, FOOT, str(number))


def body(parts: list[tuple]) -> str:
    """从版心顶往下排。("章"|"节"|"段"|"接段"|"半段"|"图", …)"""
    out, y = "", HEAD - 38.0
    for kind, words, *more in parts:
        if kind == "章":
            y -= 112  # 起章下沉
            out += centred(BOLD, 15, y, words)
            y -= 30
        elif kind == "节":
            y -= 6
            out += centred(ITALIC, 12, y, words)
            y -= 24
        elif kind == "图":
            draw, high = more
            y -= 4
            box = (W * .25, y - high, W * .75, y)
            out += draw(box) + centred(ITALIC, 9.5, y - high - 15, words)
            y -= high + 40
        else:
            drawn, y = paragraph(words, y, indent=0 if kind == "接段" else 18, to_edge=kind == "半段", mark=more[0] if more else "")
            out += drawn
    return out


NOTE = ("1  The gates were of oak, hung from above, and opened only inward. The rising tide pushed them apart, and the pond, once it stood "
        "higher than the creek, pressed them shut; no hand was needed if the hinges were clean. In the mill book for 1839 I find the same "
        "complaint eleven times over, that weed had caught in the sill and that the pond had run out before morning. Old Mr. Harrow, who sold "
        "us the iron, used to say that a tide mill is kept by three servants, the moon, the miller and a stiff broom, and that only the last of "
        "them can be hired. I have left the sentence as he spoke it, though my brother thinks it unkind to the miller.")


def pages() -> list[str]:
    title = (centred(BOLD, 21, 400, "NOTES FROM THE TIDE MILL") + centred(ROMAN, 12, 352, "By Hannah Corrie")
             + centred(ITALIC, 10.5, 326, "With two figures from the mill book"))
    two = body([
        ("章", "CHAPTER I. THE POND"),
        ("节", "1. The Gates"),
        ("段", "The mill at Saltreach took its water from the sea. Twice a day the tide came up the creek and filled the pond, and twice a day "
              "the miller let it out again through the wheel."),
        ("段", "There was no clock in the house. My mother baked by the tide, my brothers went to school by it, and when the packet boat was late "
              "she would say only that the moon had overslept. I was nine before I learned that other people divided the day into hours."),
        ("半段", "Elias Thorne had charge of the gates for twenty-six years. He could tell by the sound of the water, without leaving his bed, "
                "whether the gates had closed of themselves or must be drawn down by hand, and when the wind stood in the east he would light the lantern")])
    three = body([
        ("接段", "and sit up until the turn of the tide with it between his feet.", "1"),
        ("段", "Nobody paid him for these nights, and he did not ask."),
        ("图", "Fig. 1. The sluice gates at low water.", gates, 150),
        ("段", "The pond was never dry. Eels lived in it, and in hard winters the children of the village skated along its edge.")])
    note, _ = paragraph(NOTE, 142, size=8.5, leading=11.5, indent=0)
    three += f".6 w {SIDE} 158 m {SIDE + 90} 158 l S\n" + note
    four = body([
        ("节", "2. The Wheel"),
        ("段", "The wheel was eighteen feet across and stood in the dark under the floor."),
        ("段", "In the year of the great frost it did not turn for forty-one days, and not one of the ninety sacks left on the upper floor was spoiled."),
        ("段", "My father wrote the number on the beam in chalk. It is there still.")])
    five = body([
        ("章", "CHAPTER II. THE MILLER"),
        ("节", "1. A Name in the Book"),
        ("段", "The parish book spells him Elyas Thorn, and so does the stone by the north door. He was the same man. He signed with a cross and "
              "let others settle the letters."),
        ("段", "He was born at Michaelmas, paid his rent at Lady Day, and held that nothing good was ever begun in between.")])
    six = body([
        ("图", "Fig. 2. The mill from the causeway.", mill, 170),
        ("节", "2. The Last Grinding"),
        ("段", "The last grinding was on a Tuesday. Three farmers came with barley and stayed to talk."),
        ("段", "When the stones stopped, Elias put out the lamp himself and gave the key to my mother, who hung it behind the kitchen door.")])
    seven = body([
        ("段", "The pond has since been drained, and the creek goes past without turning in. On still evenings I have heard people say that the "
              "wheel is moving. It is not; the wheel was sold for firewood in 1871."),
        ("段", "The key is on the same nail.")])
    eight = (centred(BOLD, 13, 430, "BOOKS SOLD BY T. PELL") + centred(ROMAN, 10.5, 392, "The Eel Fisher's Almanack. One shilling.")
             + centred(ROMAN, 10.5, 370, "Sermons for Seafaring People. In two volumes.")
             + centred(ROMAN, 9, 90, "Printed for T. Pell, Bridge Lane, Saltreach, 1874."))
    return [title, *(running(n) + p for n, p in enumerate((two, three, four, five, six, seven), start=2)), eight]


def make(drawn_pages: list[str] | None = None) -> bytes:
    """不给就是那本八页书；给了就把这几页的画法装成一份 PDF，别的用例造页用。"""
    drawn = [p.encode("ascii") for p in (pages() if drawn_pages is None else drawn_pages)]
    kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(len(drawn)))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(drawn)} >>".encode(),
               *(f"<< /Type /Font /Subtype /Type1 /BaseFont /{n} /Encoding /WinAnsiEncoding >>".encode()
                 for n in ("Times-Roman", "Times-Bold", "Times-Italic"))]
    for i, page in enumerate(drawn):
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Contents {7 + 2 * i} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> >>".encode(),
                    b"<< /Length %d >>\nstream\n%s\nendstream" % (len(page), page)]
    out, at = b"%PDF-1.4\n", []
    for number, one in enumerate(objects, start=1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, one)
    table = b"".join(b"%010d 00000 n \n" % a for a in at)
    return out + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, table, len(objects) + 1, len(out))


if __name__ == "__main__":
    data = make()
    Path(sys.argv[1]).write_bytes(data)
    print(hashlib.sha256(data).hexdigest())
