"""造一本没有文字层的旧式俄文“扫描书”（3 页），连同书外手写的预期。用来验取材和定位。

内容是自己编的。页面先按固定坐标排好（整页歪 0.7 度），再压成灰度图加噪点，装成纯图 PDF。
单独要一份文件：PYTHONPATH=src;. python -m tests.test_intake.old_scan <存到哪里.pdf>
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import zlib
from pathlib import Path

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from xinyiju import intake
from xinyiju.intake_docs import Item, page_of

HEAD = "ПУТЕВЫЯ ЗАМѢТКИ."
# 每块：(页, 种类, 左, 上, 宽, 高, 原文)。左上宽高是版心里的像素（版心 444×678，版心左上角离纸边 57.6）。
# 整页右移 INSET，歪过去的左下角才不会出版心。
INSET = 8
BLOCKS = [
    (1, "页眉", 0, 0, 330, 18, HEAD),
    (1, "页码", 300, 0, 30, 18, "7"),
    (1, "标题", 0, 40, 330, 22, "ГЛАВА ПЕРВАЯ."),
    (1, "正文", 0, 80, 330, 150,
     "Въ началѣ сентября мы выѣхали изъ уѣзднаго города по старой почтовой дорогѣ. Дни стояли ясные, но по утрамъ уже "
     "чувствовалась осенняя свѣжесть, и ямщикъ нашъ, человѣкъ пожилой и молчаливый, всю первую станцію не проронилъ ни слова."),
    (1, "旁注", 342, 84, 84, 40, "Отъѣздъ изъ города."),
    (1, "正文", 0, 236, 330, 170,
     "На второй станціи насъ встрѣтилъ смотритель, извѣстный всему тракту своею ученостью¹). Онъ тотчасъ объявилъ, что "
     "лошадей нѣтъ и не будетъ раньше вечера, а потому предложилъ намъ самоваръ и бесѣду о древнихъ курганахъ, коими, по "
     "его увѣренію, усѣяна вся окрест-"),
    (1, "脚注", 0, 560, 330, 80,
     "¹) Смотритель сей, Ѳедоръ Ильичъ, служилъ прежде въ семинаріи и сохранилъ привычку изъяснять всякій предметъ съ трехъ "
     "сторонъ: исторической, хозяйственной и нрав-"),
    (2, "页眉", 0, 0, 330, 18, HEAD),
    (2, "页码", 300, 0, 30, 18, "8"),
    (2, "正文", 0, 40, 330, 110,
     "ность. Мы слушали его съ терпѣніемъ, какое даетъ только безнадежное ожиданіе. Къ сумеркамъ самоваръ былъ выпитъ "
     "дважды, а курганы пересчитаны всѣ до единаго."),
    (2, "旁注", 342, 44, 84, 40, "Бесѣда о курганахъ."),
    (2, "正文", 0, 160, 330, 110,
     "Наконецъ привели лошадей. Прощаясь, смотритель подарилъ мнѣ тетрадь своихъ выписокъ и просилъ непремѣнно напечатать "
     "ихъ въ столицѣ, если представится случай."),
    (2, "脚注续", 0, 560, 330, 60,
     "ственной. Третья сторона обыкновенно занимала болѣе времени, нежели двѣ первыя вмѣстѣ."),
    (3, "页眉", 0, 0, 330, 18, HEAD),
    (3, "页码", 300, 0, 30, 18, "9"),
    (3, "标题", 0, 40, 330, 22, "ГЛАВА ВТОРАЯ."),
    (3, "正文", 0, 80, 330, 140,
     "Дорога пошла лѣсомъ. Мѵро и ѳиміамъ, о коихъ толковалъ нашъ смотритель, вспоминались мнѣ всякій разъ, когда изъ чащи "
     "тянуло смолою. Къ полуночи мы увидѣли огни города Ѳеодосіевска¹) и рѣшились тамъ заночевать."),
    (3, "脚注", 0, 590, 330, 50, "¹) Городъ сей на картахъ не значится; названіе записано со словъ ямщика."),
]


def expected() -> list[dict]:
    """书外的预期：每块原文和它在纸上的大概位置 [左, 上, 右, 下]（占整页的比例；页面歪 0.7 度，留了余量）。"""
    width, height = 5.83 * 96, 8.27 * 96
    return [{"page": page, "role": role, "text": text,
             "box": [round((57.6 + INSET + x) / width, 3), round((57.6 + y) / height, 3), round((57.6 + INSET + x + w) / width, 3),
                     round((57.6 + y + h) / height, 3)]}
            for page, role, x, y, w, h, text in BLOCKS]


def _page_html(number: int) -> str:
    style = {"页眉": "text-align:center;font-size:9.5pt;letter-spacing:2px", "页码": "text-align:right;font-size:10pt",
             "标题": "text-align:center;font-size:13pt;font-weight:bold", "正文": "text-align:justify;text-indent:2em",
             "旁注": "font-size:8.5pt;font-style:italic", "脚注": "font-size:9pt;border-top:1px solid #000;padding-top:3px;text-indent:1.5em",
             "脚注续": "font-size:9pt;border-top:1px solid #000;padding-top:3px"}
    out = ['<div style="position:relative;width:434px;height:670px;transform:rotate(0.7deg);'
           f'font:11pt/1.4 \'Times New Roman\',serif;{"break-before:page" if number > 1 else ""}">']
    for page, role, x, y, w, _, text in BLOCKS:
        if page == number:
            extra = ";text-indent:0" if text.startswith("ность.") else ""
            out.append(f'<div style="position:absolute;left:{x + INSET}px;top:{y}px;width:{w}px;{style[role]}{extra}">{text}</div>')
    return "".join(out) + "</div>"


def scanned_pdf(workdir: Path | str, *, dpi: int = 200, seed: int = 261225) -> bytes:
    """要先有排版组件（intake.renderer）。"""
    import pypdfium2 as pdfium

    with tempfile.TemporaryDirectory(dir=workdir, ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        (root / "site").mkdir()
        (root / "site" / "p.xhtml").write_text(page_of("".join(_page_html(n) for n in (1, 2, 3)), "body{margin:0}"), encoding="utf-8")
        text_pdf, _, _ = intake._typeset([Item("p.xhtml", "")], root)
    noise = random.Random(seed)
    # 纸色发灰、字迹不纯黑，加上细噪点和零星污点
    tone = bytes(35 + v * 190 // 255 for v in range(256))
    pictures = []
    document = pdfium.PdfDocument(text_pdf)
    try:
        for page in document:
            bitmap = page.render(scale=dpi / 72, grayscale=True)
            raw, width, height, stride = bytes(bitmap.buffer), bitmap.width, bitmap.height, bitmap.stride
            grain = noise.randbytes(width * height)
            rows = []
            for y in range(height):
                row = raw[y * stride:y * stride + width].translate(tone)
                rows.append(bytes(v + (g & 15) if g > 2 else v // 3 for v, g in zip(row, grain[y * width:(y + 1) * width])))
            data = zlib.compress(b"".join(b"\0" + row for row in rows), 6)
            pictures.append(intake._Picture(data, width, height, 1, False, 1, float(dpi)))
    finally:
        document.close()
    return intake.images_pdf(pictures)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.write_bytes(scanned_pdf(target.parent))
    target.with_suffix(".预期.json").write_text(json.dumps(expected(), ensure_ascii=False, indent=1), encoding="utf-8")
