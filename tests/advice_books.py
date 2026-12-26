"""三本自造的书，给选型建议用：清晰文本、复杂扫描、混合注释页。不含用例。

扫描页是一张铺满的灰图，没有文字层；有字的页用自带的标准字体写。每次造出来的样子一样。
"""

from __future__ import annotations

import functools
import io
from typing import Any

WIDE, HIGH = 432, 648  # 点；六英寸宽
_LINE = "The harbour pilot kept a careful record of every ship that passed the bar. "


def _prose(lines: int = 34) -> list[str]:
    return [(_LINE * 2)[n % 7:n % 7 + 72] + ("." if n % 6 == 5 else "") for n in range(lines)]


def noted() -> list[str]:
    """下半页压着六条脚注的一页。"""
    return _prose(18) + [f"{n}. See the letter of the {n}th, now in the county archive, folio {n}2." for n in range(1, 7)]


def verse() -> list[str]:
    return ["The tide", "is out", "and we", "are home"] * 9


@functools.lru_cache(maxsize=None)
def pdf(pages: tuple[Any, ...]) -> bytes:
    """每页是几行字，或者一个数：铺满的扫描图每英寸几个点。"""
    import pypdfium2 as p
    import pypdfium2.raw as raw

    doc = p.PdfDocument.new()
    for spec in pages:
        page = doc.new_page(WIDE, HIGH)
        if isinstance(spec, int):
            bitmap = p.PdfBitmap.new_native(spec * 6, spec * 9, raw.FPDFBitmap_Gray)
            bitmap.fill_rect((221, 221, 221, 255), 0, 0, spec * 6, spec * 9)
            image = p.PdfImage.new(doc)
            image.set_bitmap(bitmap)
            image.set_matrix(p.PdfMatrix().scale(WIDE, HIGH))
            page.insert_obj(image)
        else:
            for n, words in enumerate(spec):
                made = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", 9.0)
                text = (words + "\0").encode("utf-16-le")
                raw.FPDFText_SetText(made, _wide(text))
                raw.FPDFPageObj_Transform(made, 1, 0, 0, 1, 40, HIGH - 40 - 16 * n)
                raw.FPDFPage_InsertObject(page, made)
        page.gen_content()
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


def _wide(text: bytes) -> Any:
    import ctypes

    import pypdfium2.raw as raw

    return ctypes.cast(ctypes.create_string_buffer(text), raw.FPDF_WIDESTRING)


CLEAR = tuple(tuple(_prose()) for _ in range(6))
SCANNED = (110, 110, 300, 120, 300, 110)
MIXED = (tuple(_prose()), tuple(_prose()), tuple(noted()), 110, tuple(verse()), tuple(_prose()))
