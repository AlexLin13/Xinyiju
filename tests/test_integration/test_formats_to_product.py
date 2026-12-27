"""每种原书格式各走一遍：交来原件 → 排成页 → 真报文发给离线服务 → 成品网页，和从成品追回原件。

页上印着什么由这里手写；服务收到的图和存着的那一页比，网页里的字和手写的比。译文是仿的，只证明流程。
另有一份没有文字层、歪着的旧式俄文扫描页，查放大的地方取得准不准。预计 40 秒左右，几种格式接着办。
"""

from __future__ import annotations

import html
import json
import re
import unittest
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium

from tests import f_book_runs as f
from tests.offline_answers import answering, block, open_book, understand
from tests.test_intake import old_scan
from tests.test_intake import samples as S
from tests.test_integration.test_api_book import ApiBookCase
from xinyiju import intake
from xinyiju.d_flow import ORIGINAL_ID
from xinyiju.page_images import _decode_png_rgb, render_full_page, same_picture
from xinyiju.storage import BookStore


def image_block(label: str, box: list[float]) -> dict:
    return block(label, "", "图", box=box)


class TestEveryFormatReachesTheReader(ApiBookCase):
    def setUp(self) -> None:
        super().setUp()
        exe = intake.build_renderer(self.root / "排版")
        patcher = mock.patch.object(intake, "renderer", lambda: exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def through(self, name: str, files: dict[str, bytes], pages: list[list[dict]], came_from: list[str], *, layer: bool = True,
                seams: dict | None = None, **more) -> tuple[Path, str]:
        """办到成品。pages 是手写的每页印着什么；came_from 是手写的每页来处；layer 为真的核排出来那一页真印着这些字。"""
        book, folder, self.heard = open_book(name, pages, seams, **more), self.shelf / name, []
        self.service.answer = answering(book, self.hear)
        paths = [self.root / n for n in files]
        for path, data in zip(paths, files.values()):
            path.write_bytes(data)
        self.tell("委托", paths[0], folder, "--型号", self.ref["甲家"], "--上限", "9M", "--试读", 1, *(["--接着的图", *paths[1:]] if paths[1:] else []), "--批处理", "都即时", code=7)
        self.confirm(folder, "开工单", code=7)
        self.confirm(folder, "报价", "--不要注", "--不要导读", code=0)

        store = BookStore(folder)
        store.open()
        self.addCleanup(store.close)
        pdf = store.read_original_bytes(ORIGINAL_ID)
        given = {o.original_id: store.read_original_bytes(o.original_id) for o in store.list_originals() if o.original_id.startswith("given_")}
        self.assertEqual(list(given.values()), list(files.values()))  # 交来的原件一字不动地留着
        kept = store.get_adopted_artifact("book", artifact_kind="source_map").content
        self.assertEqual([o["from"] for o in kept["origins"]], came_from)

        document = pdfium.PdfDocument(pdf)
        self.addCleanup(document.close)
        self.assertEqual(len(document), len(pages))
        for number, blocks in enumerate(pages, start=1):
            if layer:
                seen = "".join(document[number - 1].get_textpage().get_text_bounded().split())
                for b in blocks:
                    self.assertIn("".join(re.sub(r"\[\[.*?\]\]", "", b["text"]).split()), seen, f"{name} 第 {number} 页")
            sent = next(r.pictures[f"page_img_p{number}"] for r in self.heard if r.process_name == "transcribe" and r.units[0].unit_id == f"p{number}")
            self.assertTrue(same_picture(sent, render_full_page(pdf, number).png_bytes), f"{name} 第 {number} 页发出去的图")
        page = (folder / "web" / "v0001" / "index.html").read_text(encoding="utf-8")
        for blocks in pages:
            for b in blocks:
                for piece in re.split(r"\[\[.*?\]\]", b["text"]):
                    self.assertTrue(html.escape(piece, quote=False) in page, f"网页里没有：{piece}")  # 原文对照里字字都在，尖括号按字显示
        self.assertEqual(len(list((folder / "web" / "v0001" / "pages").iterdir())), len(pages))
        self.assertFalse("<script>alert" in page)
        self.assertTrue(f"。原件是 {next(iter(files))}" in page)  # 拿走网页的人也查得到原件叫什么、哪一页从哪里来
        for number, where in enumerate(came_from, start=1):
            self.assertEqual(f"<li>第 {number} 页：{where}</li>" in page, not where.startswith("程序排的"), where)
        return folder, page

    def test_pictures_text_word_epub(self) -> None:
        with self.subTest("TXT"):
            text = "Глава первая\n\nНачало ѣ ё ſ αβγ <script>alert(1)</script>\n" + "\fПоследний лист & всё.\n"
            self.through("文本", {"t.txt": text.encode()}, [
                [block("a", "Глава первая", "标题"), block("b", "Начало ѣ ё ſ αβγ <script>alert(1)</script>")], [block("c", "Последний лист & всё.")]],
                ["程序排的第 1 页", "程序排的第 2 页"])
        with self.subTest("DOCX"):
            cell = lambda t: f"<w:tc><w:tcPr></w:tcPr>{S.p(t)}</w:tc>"  # noqa: E731
            body = ('<w:p><w:r><w:t>Слово</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
                    + "<w:tbl><w:tr>" + cell("лево") + cell("право") + "</w:tr></w:tbl>"
                    + '<w:p><w:r><w:br w:type="page"/><w:drawing><wp:inline><wp:extent cx="2540000" cy="1270000"/><a:blip r:embed="rId9"/>'
                      "</wp:inline></w:drawing></w:r></w:p>" + S.p("КОНЕЦ"))
            folder, page = self.through("文档", {"w.docx": S.docx(body)}, [
                [block("a", "Слово[[注:1]]"), block("n", "Подстрочное примечание о ѣ.", "原注", note_no="1"), block("t", "лево\tправо", "表")],
                [image_block("f", [0.1, 0.05, 0.9, 0.4]), block("z", "КОНЕЦ")]], ["程序排的第 1 页", "程序排的第 2 页"], layer=False)
            pictures = [p for p in (folder / "web" / "v0001").rglob("*.png") if p.parent.name != "pages"]
            self.assertEqual(len(pictures), 1)
            self.assertTrue(bytes(S.RED) * 50 in _decode_png_rgb(pictures[0].read_bytes())[0])  # 裁出来的插图里正是那块红
            self.assertTrue('<div class="src-text table">лево\tправо</div>' in page)
        with self.subTest("EPUB"):
            first = S.xhtml('<h1>Первая</h1><p>начало<a epub:type="noteref" href="n.xhtml#a">1</a></p>')
            data = S.epub([("a.xhtml", first, True), ("b.xhtml", S.xhtml("<h1>Вторая</h1><p>финал</p>"), True),
                           ("n.xhtml", S.xhtml('<aside epub:type="footnote" id="a"><p>1 Сноска.</p></aside>'), False)])
            self.through("电子书", {"e.epub": data}, [
                [block("a", "Первая", "标题"), block("b", "начало[[注:1]]")], [block("c", "Вторая", "标题"), block("d", "финал")],
                [block("n", "Сноска.", "原注", note_no="1")]],
                ["EPUB 里的 OPS/a.xhtml《Первая》的第 1 页（程序排的第 1 页）", "EPUB 里的 OPS/b.xhtml《Вторая》的第 1 页（程序排的第 2 页）",
                 "EPUB 里的 OPS/n.xhtml《t》的第 1 页（程序排的第 3 页）"])
        plain = lambda colour: S.png(80, 120, lambda x, y: colour if y < 60 else S.WHITE)  # noqa: E731
        with self.subTest("一组图片，照给的先后"):
            files = {"2.png": plain(S.RED), "10.webp": S.webp(80, 120, S.BLUE, S.WHITE, lambda x, y: y >= 60),
                     "11.jpg": S.jpeg(10, 15, lambda c, r: 0 if r < 5 else 255)}
            self.through("图片", files, [[block("a", "one")], [block("b", "two")], [block("c", "three")]], list(files), layer=False)
        with self.subTest("多帧 TIFF"):
            top = lambda colour: bytes(colour) * 80 * 60 + bytes(S.WHITE) * 80 * 60  # noqa: E731
            self.through("传真", {"f.tif": S.tiff([(80, 120, top(S.RED), {}), (80, 120, top(S.BLUE), {})])},
                         [[block("a", "one")], [block("b", "two")]], ["f.tif 第 1 帧", "f.tif 第 2 帧"], layer=False)

    def test_an_old_russian_scan(self) -> None:
        """没有文字层的旧书：要求放大旁注那一块，发回来的放大图里真有那几行小字；脚注跨页接得上。识读质量不在这里验。"""
        blocks = old_scan.expected()
        side = next(b for b in blocks if b["role"] == "旁注")
        roles = {"页眉": "略过", "页码": "略过", "标题": "标题", "正文": "正文", "旁注": "正文", "脚注": "原注", "脚注续": "原注"}
        pages = [[block(f"b{i}", b["text"], roles[b["role"]], pos={"页眉": "页眉", "页码": "页脚"}.get(b["role"], "中部"),
                        note_no="1" if b["role"].startswith("脚注") else "") for i, b in enumerate(blocks) if b["page"] == n] for n in (1, 2, 3)]
        # 注号换成程序认的记号
        for page in pages:
            for b in page:
                if b["role"] == "正文":
                    b["text"] = re.sub("¹\\)", "[[注:1]]", b["text"])
        book, folder = open_book("旧俄文", pages), self.shelf / "旧俄文"
        zoomed: list = []

        def answer(process, material):
            request = understand(material)
            self.heard.append(request)
            if process == "transcribe" and request.units[0].unit_id == "p1" and request.step_no == 1:
                x1, y1, x2, y2 = side["box"]
                return json.dumps({"blocks": [], "blank": False, "seam_doubts": [],
                                   "zoom_request": {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "reason": "旁注字小"}}, ensure_ascii=False)
            if process == "transcribe" and request.step_no == 2:
                zoomed.append(request.pictures)
            return book.reply(request)

        self.service.answer = answer
        path = self.root / "旧俄文.pdf"
        path.write_bytes(old_scan.scanned_pdf(self.root, dpi=150))
        self.tell("委托", path, folder, "--型号", self.ref["甲家"], "--上限", "9M", "--试读", 3, "--批处理", "都即时", code=7)
        (pictures,) = zoomed
        zoom = next(data for name, data in pictures.items() if name.startswith("zoom"))
        width, height = int.from_bytes(zoom[16:20], "big"), int.from_bytes(zoom[20:24], "big")
        raw = _decode_png_rgb(zoom)[0]
        dark = [sum(raw[(y * width + x) * 3] < 110 for x in range(0, width, 2)) for y in range(height)]
        lines = sum(1 for a, b in zip(dark, dark[1:]) if a <= 2 < b)
        self.assertGreaterEqual(lines, 2)  # 旁注印成两三行，放大图里数得出来
        self.assertGreater(width * height, 200 * 100)


if __name__ == "__main__":
    unittest.main()
