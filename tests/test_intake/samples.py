"""原件接收测试用的小夹具：内容全是手写已知的，用标准库现造，仓库里不放二进制。"""

from __future__ import annotations

import io
import struct
import zlib
from zipfile import ZIP_DEFLATED, ZipFile

RED, GREEN, BLUE, WHITE, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 0, 0)


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(width: int, height: int, colour, *, alpha: bool = False, dpi: int = 0, extra: bytes = b"") -> bytes:
    """colour(x, y) 给 (r,g,b)；alpha 时给 (r,g,b,a)。"""
    raw = b"".join(b"\0" + bytes(v for x in range(width) for v in colour(x, y)) for y in range(height))
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0))
    if dpi:
        per_metre = round(dpi / 0.0254)
        out += _chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1))
    return out + extra + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def jpeg(columns: int, rows: int, value, *, orientation: int = 0) -> bytes:
    """灰度基线 JPEG：每个 8×8 方块一个深浅，value(列, 行) 给 0..255。orientation 非零就带 EXIF 方向。"""
    bits: list[str] = []
    last = 0
    for row in range(rows):
        for column in range(columns):
            dc = 8 * (value(column, row) - 128)
            diff, last = dc - last, dc
            size = abs(diff).bit_length()
            bits.append(format(size, "04b"))
            if size:
                bits.append(format(diff if diff > 0 else diff + (1 << size) - 1, f"0{size}b"))
            bits.append("0")  # 交流系数全零
    text = "".join(bits)
    text += "1" * (-len(text) % 8)
    scan = int(text, 2).to_bytes(len(text) // 8, "big").replace(b"\xff", b"\xff\0")

    def marker(code: int, body: bytes) -> bytes:
        return bytes((0xFF, code)) + struct.pack(">H", len(body) + 2) + body

    out = b"\xff\xd8"
    if orientation:
        exif = b"MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, orientation, 0, 0)
        out += marker(0xE1, b"Exif\0\0" + exif)
    out += marker(0xDB, b"\0" + bytes([1]) * 64)
    out += marker(0xC0, struct.pack(">BHHB", 8, rows * 8, columns * 8, 1) + bytes((1, 0x11, 0)))
    out += marker(0xC4, b"\x00" + bytes((0, 0, 0, 12)) + bytes(12) + bytes(range(12)))
    out += marker(0xC4, b"\x10" + bytes((1,)) + bytes(15) + b"\0")
    return out + marker(0xDA, bytes((1, 1, 0, 0, 63, 0))) + scan + b"\xff\xd9"


def tiff(frames) -> bytes:
    """frames: [(宽, 高, RGB 或灰度字节, {另加的标签})]，不压缩、小端、多帧。"""
    out = bytearray(b"II*\0\0\0\0\0")
    link = 4
    for width, height, pixels, extra in frames:
        samples = len(pixels) // (width * height)
        data_at = len(out)
        out += pixels
        out += b"\0" * (len(out) & 1)
        bits_at = len(out)
        out += struct.pack("<3H", 8, 8, 8)
        tags = {256: (4, 1, width), 257: (4, 1, height), 258: (3, 3, bits_at) if samples == 3 else (3, 1, 8), 259: (3, 1, 1),
                262: (3, 1, 2 if samples == 3 else 1), 273: (4, 1, data_at), 277: (3, 1, samples), 278: (4, 1, height),
                279: (4, 1, len(pixels))}
        tags.update({tag: (3, 1, value) for tag, value in extra.items()})
        at = len(out)
        struct.pack_into("<I", out, link, at)
        out += struct.pack("<H", len(tags))
        for tag, (kind, count, value) in sorted(tags.items()):
            out += struct.pack("<HHI", tag, kind, count) + (struct.pack("<HH", value, 0) if kind == 3 and count == 1 else struct.pack("<I", value))
        link = len(out)
        out += b"\0\0\0\0"
    return bytes(out)


def webp(width: int, height: int, first, second, pick) -> bytes:
    """无损 WebP（VP8L），只用两种颜色；pick(x, y) 为假取 first。"""
    bits: list[int] = []

    def put(value: int, count: int) -> None:
        bits.extend((value >> i) & 1 for i in range(count))

    put(width - 1, 14), put(height - 1, 14), put(0, 4), put(0, 3)
    for channel in (1, 0, 2):  # 绿、红、蓝
        low, high = sorted((first[channel], second[channel]))
        put(1, 1)
        if low == high:
            put(0, 1), put(1, 1), put(low, 8)
        else:
            put(1, 1), put(1, 1), put(low, 8), put(high, 8)
    put(1, 1), put(0, 1), put(1, 1), put(255, 8)  # 不透明
    put(1, 1), put(0, 3)  # 距离码用不到
    for y in range(height):
        for x in range(width):
            colour = second if pick(x, y) else first
            for channel in (1, 0, 2):
                if first[channel] != second[channel]:
                    put(int(colour[channel] == max(first[channel], second[channel])), 1)
    data = bytes(sum(b << i for i, b in enumerate(bits[n:n + 8])) for n in range(0, len(bits), 8))
    body = b"\x2f" + data
    chunk = b"VP8L" + struct.pack("<I", len(body)) + body + b"\0" * (len(body) & 1)
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def pack(files: dict[str, str | bytes]) -> bytes:
    out = io.BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" ' \
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
_KIND = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def p(text: str, props: str = "", run: str = "") -> str:
    return f'<w:p><w:pPr>{props}</w:pPr><w:r><w:rPr>{run}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def rels(*entries: tuple[str, str, str]) -> str:
    return '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{i}" Type="{_KIND}{kind}" Target="{target}"/>' for i, kind, target in entries) + "</Relationships>"


def docx(body: str, *, more: dict[str, str | bytes] | None = None) -> bytes:
    """body 是 w:body 里的内容。样式 h1、两级列表、一条脚注（号 2）、一条尾注（号 3）、一张红图（rId9）都备好。"""
    note = lambda kind, number, text: (f'<w:{kind} w:id="{number}"><w:p><w:r><w:{kind}Ref/></w:r>'
                                       f'<w:r><w:t xml:space="preserve"> {text}</w:t></w:r></w:p></w:{kind}>')
    level = lambda n, fmt, text: f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/>' \
                                 f'<w:pPr><w:ind w:left="{720 * (n + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
    files: dict[str, str | bytes] = {
        "_rels/.rels": rels(("rId1", "officeDocument", "word/document.xml")),
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
        "word/_rels/document.xml.rels": rels(("s", "styles", "styles.xml"), ("n", "numbering", "numbering.xml"),
                                             ("f", "footnotes", "footnotes.xml"), ("e", "endnotes", "endnotes.xml"),
                                             ("rId9", "image", "media/red.png")),
        "word/styles.xml": f'<w:styles {W}><w:style w:type="paragraph" w:styleId="h1"><w:name w:val="heading 1"/>'
                           '<w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style></w:styles>',
        "word/numbering.xml": f'<w:numbering {W}><w:abstractNum w:abstractNumId="0">{level(0, "decimal", "%1.")}'
                              f'{level(1, "russianLower", "%1.%2)")}</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>',
        "word/footnotes.xml": f'<w:footnotes {W}>{note("footnote", 2, "Подстрочное примечание о ѣ.")}</w:footnotes>',
        "word/endnotes.xml": f'<w:endnotes {W}>{note("endnote", 3, "Концевое примечание.")}</w:endnotes>',
        "word/media/red.png": png(60, 30, lambda x, y: RED),
    }
    files.update(more or {})
    return pack(files)


def xhtml(body: str, head: str = "") -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" '
            f'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title>{head}</head><body>{body}</body></html>')


def epub(documents: list[tuple[str, str, bool]], *, extra: dict[str, str | bytes] | None = None, metadata: str = "") -> bytes:
    """documents: [(文件名, XHTML, 进不进书脊)]，都放在 OPS/ 下。"""
    items = "".join(f'<item id="d{i}" href="{name}" media-type="application/xhtml+xml"/>' for i, (name, _, _) in enumerate(documents))
    spine = "".join(f'<itemref idref="d{i}"/>' for i, (_, _, listed) in enumerate(documents) if listed)
    files: dict[str, str | bytes] = {
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                                  '<rootfiles><rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        "OPS/book.opf": f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata>{metadata}</metadata>'
                        f"<manifest>{items}</manifest><spine>{spine}</spine></package>",
    }
    files.update({"OPS/" + name: text for name, text, _ in documents})
    files.update(extra or {})
    return pack(files)
