"""拆页、应办页单、出页图与裁图测试。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import unittest
import zlib
from types import SimpleNamespace
from unittest import mock

from tests.h_sample_books import FOUR_PAGES, HARD_PAGES, sample
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from xinyiju.d_doubts import review_zoom_images
from xinyiju.page_images import (
    PdfRenderError,
    build_page_images,
    crop_figure,
    crop_page,
    crop_zoom,
    open_pdf_info,
    render_full_page,
    verify_page_images,
)
from xinyiju import page_images
from xinyiju.sample_pdf import make_book, make_pdf
from xinyiju.storage import BookStore, StorageError

PDF_PATH = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
# 第 5 页图块 b5 的框（照录 good/transcribe_p5.json，只有一家量过）
FIG_BOX = [0.21, 0.32, 0.87, 0.67]
# 加密 PDF（AES-256，用户口令 pw），最小固定字节，用 PyMuPDF 造好 base64 贴进来
_ENCRYPTED_PDF_B64 = (
    "JVBERi0xLjcKJcK1wrYKJSBXcml0dGVuIGJ5IE11UERGIDEuMjguNwoKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFIvSW5mbzw8"
    "L1Byb2R1Y2VyPDEyNzJCMDM5QTI0REVEQ0I2NDI1NTYxNDRFN0E2NzkzMTIwNTY5ODZCMTMwNkQxOTgxRjBGN0FGMTRBOUZEQTc+Pj4+PgplbmRv"
    "YmoKCjIgMCBvYmoKPDwvVHlwZS9QYWdlcy9Db3VudCAxL0tpZHNbNCAwIFJdPj4KZW5kb2JqCgozIDAgb2JqCjw8L0ZvbnQ8PC9oZWx2IDUgMCBS"
    "Pj4+PgplbmRvYmoKCjQgMCBvYmoKPDwvVHlwZS9QYWdlL01lZGlhQm94WzAgMCAxMDAgMTAwXS9Sb3RhdGUgMC9SZXNvdXJjZXMgMyAwIFIvUGFy"
    "ZW50IDIgMCBSL0NvbnRlbnRzWzYgMCBSXT4+CmVuZG9iagoKNSAwIG9iago8PC9UeXBlL0ZvbnQvU3VidHlwZS9UeXBlMS9CYXNlRm9udC9IZWx2"
    "ZXRpY2EvRW5jb2RpbmcvV2luQW5zaUVuY29kaW5nPj4KZW5kb2JqCgo2IDAgb2JqCjw8L0xlbmd0aCA4MD4+CnN0cmVhbQqUHEHuZnQw+/96e/"
    "J8T+w4IqYZmdxu5yCsjHnsZuYiC5TcspWG1m+VnfP15/9ol86UUpOzcUxwMZh6lT1AcPPDjiZjvEQpk4Ntf2GCKZzKuAplbmRzdHJlYW0KZW5k"
    "b2JqCgp4cmVmCjAgNwowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAwMDAwNDIgMDAwMDAgbiAKMDAwMDAwMDE3MiAwMDAwMCBuIAowMDAwMDAwMjI0"
    "IDAwMDAwIG4gCjAwMDAwMDAyNjUgMDAwMDAgbiAKMDAwMDAwMDM3MiAwMDAwMCBuIAowMDAwMDAwNDYxIDAwMDAwIG4gCgp0cmFpbGVyCjw8L1Np"
    "emUgNy9Sb290IDEgMCBSL0lEWzxDMzlENDFDMzk2MUM3NDEwQzNCMDZCNjUwN0MyQTJDMj48M0E4ODYwMEU1OEU0MUM4RDRFNzhENTQzOEU0MkM4"
    "QUE+XS9FbmNyeXB0PDwvRmlsdGVyL1N0YW5kYXJkL1IgNi9WIDUvTGVuZ3RoIDI1Ni9QIC00L0VuY3J5cHRNZXRhZGF0YSB0cnVlL1N0bUYvU3Rk"
    "Q0YvU3RyRi9TdGRDRi9DRjw8L1N0ZENGPDwvQXV0aEV2ZW50L0RvY09wZW4vQ0ZNL0FFU1YzL0xlbmd0aCAzMj4+Pj4vTzw4RkNCNTc0MkQ5QkYy"
    "NzY0N0VBOEEyRUJDQkY2QjFCRTMxNDJEMzRGN0VGNTNGRDg0QzBDNDU3MENCMTVCNTk5NDQ3NzQyMkI5MjJDMEUyRUQwMUMzMDEwMkU3QjlDMUI+"
    "L1U8OTQ3MTZDODgzMkQyMTk5Rjc4ODA3NzZEMUZFRkQwM0MxRjNDM0YxMDEwMDcwMzgzQTJDQTZDNkI0MEY4MUMzRkZDNjk5N0FDMkYzMTEwNjNF"
    "M0M5RDQ3NzYyQTRFQjNDPi9PRTw1QjUxNDhEMTU1MkRFNEY5NkQ2ODkxNDIyMEM3OTREM0YyOUNGRDk1RjQ4MzhBNTM1QjY2MzU5MTlFOTgzOUUz"
    "Pi9VRTxCMEIwMEIxQzNFOUIyQzhDODVBQUMyMzU5REJGNTk1QzY3RTVFNDgwNjUzODkyMUIyMUE1RjQ5MzdDRDNGNkMyPi9QZXJtczwzMzc0OTk1"
    "Mzc4N0RDNDQ1RjdBOTM1RTAwMjZFMjg4OD4+Pj4+CnN0YXJ0eHJlZgo1OTAKJSVFT0YK"
)

_RED = b"1 0 0 rg 0 700 100 100 re f"
_UPRIGHT = b"/MediaBox [0 0 600 800]"
# 名字、页上另写的、画什么、整页图多大、红块该在哪个角、绿蓝两色最多多少（半透明的淡一些）
ODD_PAGES = [
    ("横放", b"/MediaBox [0 0 800 600]", b"1 0 0 rg 0 500 100 100 re f", (2048, 1536), "左上", 10),
    ("转 90 度", _UPRIGHT + b" /Rotate 90", _RED, (2048, 1536), "右上", 10),
    ("转 270 度", _UPRIGHT + b" /Rotate 270", _RED, (2048, 1536), "左下", 10),
    ("只显示一块", _UPRIGHT + b" /CropBox [0 400 300 800]", _RED, (1536, 2048), "左上", 10),
    ("原点不在角上", b"/MediaBox [-100 -100 500 700]", b"1 0 0 rg -100 600 100 100 re f", (1536, 2048), "左上", 10),
    ("CMYK", _UPRIGHT, b"0 1 1 0 k 0 700 100 100 re f", (1536, 2048), "左上", 60),
    ("半透明", _UPRIGHT + b" /Resources << /ExtGState << /G << /ca 0.5 >> >> >>", b"/G gs " + _RED, (1536, 2048), "左上", 140),
    ("没写大小", b"", _RED, (1583, 2048), "左上", 10),
    ("特大", b"/MediaBox [0 0 14400 14400]", b"1 0 0 rg 0 12600 1800 1800 re f", (2048, 2048), "左上", 10),
]


def one_page_pdf(extra: bytes, draw: bytes, *, count: int = 1) -> bytes:
    """最小的 PDF：每页画同一样东西。"""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(count)), count)]
    for i in range(count):
        objects += [b"<< /Type /Page /Parent 2 0 R /Contents %d 0 R %s >>" % (4 + 2 * i, extra),
                    b"<< /Length %d >>\nstream\n%s\nendstream" % (len(draw), draw)]
    out, table = b"%PDF-1.4\n", b""
    for number, body in enumerate(objects, start=1):
        table += b"%010d 00000 n \n" % len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    return out + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, table, len(objects) + 1, len(out))


def pixel(image, across: float, down: float) -> tuple[int, ...]:
    data, pos = b"", 8
    while pos < len(image.png_bytes):
        size = int.from_bytes(image.png_bytes[pos:pos + 4], "big")
        if image.png_bytes[pos + 4:pos + 8] == b"IDAT":
            data += image.png_bytes[pos + 8:pos + 8 + size]
        pos += 12 + size
    row = image.width_px * 3 + 1
    at = int(down * (image.height_px - 1)) * row + 1 + int(across * (image.width_px - 1)) * 3
    return tuple(zlib.decompress(data)[at:at + 3])


def _drawn_with(**how):
    """换一种画法的出图库：同一页、同样大小，抹边的算法不同。"""
    import pypdfium2 as pdfium

    def draw(pdf: bytes, page_no: int, scale: float):
        doc = pdfium.PdfDocument(pdf)
        try:
            page = doc[page_no - 1]
            bitmap = page.render(scale=scale, rev_byteorder=True, **how)
            out = page_images._bitmap_to_rgb(bitmap), bitmap.width, bitmap.height
            bitmap.close(), page.close()
            return out
        finally:
            doc.close()
    return draw


_FOUR: list[bytes] = []


class TestPageImages(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("page_img_")
        self.addCleanup(rmtree_safe, self.tmp_root)
        self.pdf_bytes = PDF_PATH.read_bytes()

    def _new_store(self, name: str) -> BookStore:
        return BookStore.create_book(
            self.tmp_root / name,
            book_id=name,
            title=name,
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,
        )

    def _build(self, store: BookStore, name: str = "orig_pdf") -> dict:
        return build_page_images(
            store,
            original_id=name,
            pdf_bytes=self.pdf_bytes,
            filename="薄线_五页.pdf",
        )

    # --- 页图 5 页各一张、长边 2048、次序对 ---

    def test_page_images_five_pages_long_side_2048_and_order(self) -> None:
        store = self._new_store("five_pages")
        try:
            manifest = self._build(store)
            self.assertEqual(manifest["page_count"], 5)
            self.assertTrue(manifest["images_complete"])
            self.assertEqual(len(manifest["pages"]), 5)
            self.assertEqual(manifest["original_sha256"], hashlib.sha256(self.pdf_bytes).hexdigest())
            for i, p in enumerate(manifest["pages"], start=1):
                self.assertEqual(p["page_id"], f"p{i}")
                self.assertEqual(p["source_page_no"], i)
                self.assertEqual(max(p["width_px"], p["height_px"]), 2048)
                img = store.read_original_bytes(p["page_image_original_id"])
                self.assertEqual(hashlib.sha256(img).hexdigest(), p["sha256"])
        finally:
            store.close()

    # --- 少一页看得出（漏第 2 页 / 漏最后一页 / 画面标错） ---

    def test_missing_page_detected(self) -> None:
        cache_page_rendering(self)
        store = self._new_store("missing")
        try:
            manifest = self._build(store)
            # 漏第 2 页：第 2 项不再是第 2 页
            m2 = {**manifest, "pages": [p for p in manifest["pages"] if p["source_page_no"] != 2]}
            problems = verify_page_images(store, self.pdf_bytes, m2)
            self.assertTrue(any("第 2 项应是第 2 页" in x for x in problems), problems)
            # 漏最后一页：张数对不上
            m5 = {**manifest, "pages": [p for p in manifest["pages"] if p["source_page_no"] != 5]}
            problems = verify_page_images(store, self.pdf_bytes, m5)
            self.assertTrue(any("列表长度" in x for x in problems), problems)
            # 完好的应办页单零问题
            self.assertEqual(verify_page_images(store, self.pdf_bytes, manifest), [])
        finally:
            store.close()

    def test_wrong_page_content_detected_looks_at_image_not_filename(self) -> None:
        """第 2 页丢了、第 3 页的画面标成第 2 页：看画面，不只看文件名。"""
        store = self._new_store("wrong_content")
        try:
            manifest = self._build(store)
            # 造一个内容其实是第 3 页、但被标成第 2 页的图
            p3_img = render_full_page(self.pdf_bytes, 3)
            store.add_original("page_img_p2_fake", "fake_p2.png", p3_img.png_bytes)
            pages = [dict(p) for p in manifest["pages"]]
            for p in pages:
                if p["source_page_no"] == 2:
                    p["page_image_original_id"] = "page_img_p2_fake"
                    p["sha256"] = p3_img.sha256
            bad = {**manifest, "pages": pages}
            problems = verify_page_images(store, self.pdf_bytes, bad)
            self.assertTrue(any("第 2 页图内容不对" in x for x in problems), problems)
        finally:
            store.close()

    # --- 裁图（答案框、逐字节一致、贴页边不出界、插图放宽） ---

    def test_crop_page_five_from_answer_box_deterministic(self) -> None:
        c1 = crop_page(self.pdf_bytes, 5, FIG_BOX)
        c2 = crop_page(self.pdf_bytes, 5, FIG_BOX)
        self.assertEqual(c1.png_bytes, c2.png_bytes)
        self.assertEqual(c1.width_px, c2.width_px)
        self.assertGreater(c1.width_px, 0)
        self.assertGreater(c1.height_px, 0)

    def test_crop_full_page_box_stays_in_page(self) -> None:
        # 框贴页边（全页框）裁出的尺寸应 <= 全页 2 倍清晰度尺寸，绝不出界
        edge = crop_page(self.pdf_bytes, 5, [0.0, 0.0, 1.0, 1.0])
        full = render_full_page(self.pdf_bytes, 5)
        self.assertLessEqual(edge.width_px, full.width_px * 2)
        self.assertLessEqual(edge.height_px, full.height_px * 2)

    def test_crop_figure_padding_widens_box(self) -> None:
        fig = crop_figure(self.pdf_bytes, 5, FIG_BOX)
        base = crop_page(self.pdf_bytes, 5, FIG_BOX)
        self.assertGreaterEqual(fig.width_px, base.width_px)
        self.assertGreaterEqual(fig.height_px, base.height_px)

    def test_crop_size_and_padding_exact(self) -> None:
        """第 5 页框 [0.21,0.32,0.87,0.67]，不放宽 1629×1435，放宽 1777×1681。"""
        base = crop_page(self.pdf_bytes, 5, FIG_BOX)
        fig = crop_figure(self.pdf_bytes, 5, FIG_BOX)
        self.assertEqual((base.width_px, base.height_px), (1629, 1435))
        self.assertEqual((fig.width_px, fig.height_px), (1777, 1681))
        self.assertGreater(fig.width_px, base.width_px)
        self.assertGreater(fig.height_px, base.height_px)

    def test_crop_pixels_identical_to_full_page(self) -> None:
        """裁图和整页 2 倍高清图的同一位置，逐点相同。"""
        import math

        from xinyiju.page_images import _render_page_bitmap, encode_png_rgb

        cfg = DEFAULT_PAGE_IMAGE_CONFIG
        info = open_pdf_info(self.pdf_bytes)
        page_info = info.pages[4]  # 第 5 页（0-based）
        full_scale = cfg.page_image_long_side_px / max(page_info.width_pts, page_info.height_pts)
        crop_scale = full_scale * cfg.crop_scale_factor
        full_rgb, full_w, full_h = _render_page_bitmap(self.pdf_bytes, 5, crop_scale)
        # 自己独立算框的像素位置（不调 _crop_pixels，免得改坏也一起改）
        l, t, r, b = FIG_BOX
        px1 = math.floor(l * full_w)
        py1 = math.floor(t * full_h)
        px2 = math.ceil(r * full_w)
        py2 = math.ceil(b * full_h)
        px1 = max(0, min(px1, full_w))
        py1 = max(0, min(py1, full_h))
        px2 = max(0, min(px2, full_w))
        py2 = max(0, min(py2, full_h))
        row_bytes = full_w * 3
        region = bytearray()
        for y in range(py1, py2):
            region += full_rgb[y * row_bytes + px1 * 3 : y * row_bytes + px2 * 3]
        expected = encode_png_rgb(bytes(region), px2 - px1, py2 - py1)
        crop = crop_page(self.pdf_bytes, 5, FIG_BOX)
        self.assertEqual(crop.png_bytes, expected)

    def test_same_original_id_different_content_rejected(self) -> None:
        """同一编号、内容不同的原件也放行是坏件：要先比校验值，不同就报错。"""
        import io

        import pypdfium2 as pdfium

        # 5 页、内容不同（每页都写几个字），保证只有校验值不同
        doc = pdfium.PdfDocument.new()
        for _ in range(5):
            doc.new_page(width=300, height=400)
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()
        other_pdf = buf.getvalue()
        store = self._new_store("same_id_diff")
        try:
            build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="薄线_五页.pdf")
            with self.assertRaises(PdfRenderError):
                build_page_images(store, original_id="orig_pdf", pdf_bytes=other_pdf, filename="other.pdf")
        finally:
            store.close()

    def test_encrypted_pdf_rejected(self) -> None:
        """加密 PDF（固定字节）说清是有密码，库里什么也没留下。"""
        import base64

        enc = base64.b64decode(_ENCRYPTED_PDF_B64)
        store = self._new_store("enc_pdf")
        try:
            with self.assertRaises(PdfRenderError) as ctx:
                build_page_images(store, original_id="orig_enc", pdf_bytes=enc, filename="enc.pdf")
            self.assertIn("有密码", str(ctx.exception))
            self.assertEqual(store.list_originals(), [])
        finally:
            store.close()

    # --- 断点续传：出到一半被关掉，接着出 ---

    def test_render_resume_after_interruption(self) -> None:
        book_dir = self.tmp_root / "resume"
        store = BookStore.create_book(
            book_dir,
            book_id="resume",
            title="resume",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=1_000_000,
        )
        try:
            def hook(point: str) -> None:
                if point == "after_page_3":
                    raise RuntimeError("simulated interruption")

            try:
                build_page_images(
                    store,
                    original_id="orig_pdf",
                    pdf_bytes=self.pdf_bytes,
                    filename="薄线_五页.pdf",
                    fault_hook=hook,
                )
                self.fail("应模拟中断")
            except RuntimeError:
                pass
        finally:
            store.close()

        # 关掉重开，接着出：第 1-3 页已在，第 4-5 页接着出
        reopened = BookStore.open_book(book_dir)
        try:
            manifest = build_page_images(
                reopened,
                original_id="orig_pdf",
                pdf_bytes=self.pdf_bytes,
                filename="薄线_五页.pdf",
            )
            self.assertEqual(manifest["page_count"], 5)
            self.assertEqual(len(manifest["pages"]), 5)
            self.assertTrue(manifest["images_complete"])
        finally:
            reopened.close()

    # --- 坏 PDF：打不开明说原因 ---

    def test_bad_pdf_raises_clear_reason(self) -> None:
        with self.assertRaises(PdfRenderError):
            open_pdf_info(b"this is not a pdf")

    # --- 带旋转的页：不转两遍 ---

    def _rotated_pdf(self, rotation: int) -> bytes:
        import io

        import pypdfium2 as p

        doc = p.PdfDocument(self.pdf_bytes)
        doc[0].set_rotation(rotation)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def test_rotation_90_180_270_renders_correctly(self) -> None:
        # 第 1 页原 345x623（竖），旋转 90 应出 2048 宽（横），180 应仍竖且字颠倒，270 应横
        r90 = render_full_page(self._rotated_pdf(90), 1)
        self.assertEqual(r90.width_px, 2048)
        self.assertGreater(r90.width_px, r90.height_px)
        r180 = render_full_page(self._rotated_pdf(180), 1)
        self.assertEqual(r180.height_px, 2048)
        self.assertLess(r180.width_px, r180.height_px)
        r270 = render_full_page(self._rotated_pdf(270), 1)
        self.assertEqual(r270.width_px, 2048)
        self.assertGreater(r270.width_px, r270.height_px)
        # 180 度：画面应与未旋转的不一样（旧代码转两遍会变回正的，这里必须颠倒）
        unrot = render_full_page(self.pdf_bytes, 1)
        self.assertNotEqual(r180.png_bytes, unrot.png_bytes)

    # --- 各种少见的页：横放、旋转、裁剪框、CMYK、半透明、没写大小、特大 ---

    def test_odd_pages_come_out_the_right_way_up_and_in_colour(self) -> None:
        """每页左上角都画一个红块：不论怎样放，红块要落在读者看到的那个角，别的角是白底。"""
        for name, extra, draw, size, corner, colour in ODD_PAGES:
            with self.subTest(name):
                pdf = one_page_pdf(extra, draw)
                got = render_full_page(pdf, 1)
                self.assertEqual((got.width_px, got.height_px), size)
                corners = {k: pixel(got, *at) for k, at in {"左上": (0.03, 0.03), "右上": (0.97, 0.03), "左下": (0.03, 0.97)}.items()}
                red, green, blue = corners.pop(corner)
                self.assertTrue(red > 230 and max(green, blue) < colour, (red, green, blue))
                self.assertEqual(set(corners.values()), {(255, 255, 255)})
                # 裁图照显示方向裁，和整页图是同一个角
                cut = crop_page(pdf, 1, [0.0, 0.0, 0.05, 0.05])
                self.assertEqual(pixel(cut, 0.4, 0.4)[1] < colour, corner == "左上")

    def test_zoom_box_too_small_is_widened_inside_the_page(self) -> None:
        """模型给的框只有几个像素大：放宽到最小边长，贴边的往里推；够大的一点不动。"""
        least, pdf = DEFAULT_PAGE_IMAGE_CONFIG.zoom_min_side_ratio, one_page_pdf(_UPRIGHT, b"1 0 0 rg 500 700 60 60 re f")
        tiny = crop_zoom(pdf, 1, [0.999, 0.0, 1.0, 0.0005])
        same = crop_page(pdf, 1, [1.0 - least, 0.0, 1.0, least])
        self.assertEqual(tiny.png_bytes, same.png_bytes)
        self.assertGreater(min(tiny.width_px, tiny.height_px), 200)
        self.assertEqual(crop_zoom(pdf, 1, FIG_BOX).png_bytes, crop_page(pdf, 1, FIG_BOX).png_bytes)

    # --- 再打开不重出；坏了照样拦 ---

    def test_reopening_a_finished_book_does_not_render_it_again(self) -> None:
        store = self._new_store("again")
        self.pdf_bytes = one_page_pdf(_UPRIGHT, _RED, count=3)
        try:
            manifest = self._build(store)
            drawn = []
            real = page_images._render_page_bitmap
            with mock.patch.object(page_images, "_render_page_bitmap", side_effect=lambda *a: drawn.append(a[1]) or real(*a)):
                self.assertEqual(self._build(store), manifest)
                # 交底本前的核对还是照画面，本进程核过的答案接着用
                self.assertEqual(verify_page_images(store, b"", manifest), [])
                self.assertEqual(drawn, [])
                page_images._expected.clear()
                page_images._matched.clear()
                self.assertEqual(verify_page_images(store, b"", manifest, re_render=("p2",)), [])
            self.assertEqual(drawn, [2])
            path = next(p for p in (store.book_dir / "originals").iterdir() if "page_img_p2" in p.name)
            path.chmod(0o666)
            path.write_bytes(path.read_bytes()[:-1] + b"x")
            with self.assertRaises((PdfRenderError, StorageError)):
                self._build(store)
        finally:
            store.close()

    # --- 库升级、默认值改了：认画面，不认字节；拿错页、换了图照样拦 ---

    def _four(self) -> list[bytes]:
        """四页小书和照它出好的四张图，一个进程出一次。"""
        self.pdf_bytes = make_book(sample(FOUR_PAGES))
        if not _FOUR:
            _FOUR.extend(render_full_page(self.pdf_bytes, n).png_bytes for n in range(1, 5))
        return list(_FOUR)

    def _shelved(self, name: str, pictures: list[bytes]) -> tuple[BookStore, dict]:
        """一本登记好的书，图照给的摆：原件登记、尺寸、校验值、页单全对得上，只看画面认不认。"""
        store = self._new_store(name)
        self.addCleanup(store.close)
        store.add_original("orig_pdf", "x.pdf", self.pdf_bytes)
        pages = []
        for n, png in enumerate(pictures, start=1):
            store.add_original(f"page_img_p{n}", f"p{n}.png", png)
            width, height = page_images.png_dimensions(png)
            pages.append({"page_id": f"p{n}", "source_page_no": n, "page_image_original_id": f"page_img_p{n}", "width_px": width,
                          "height_px": height, "sha256": hashlib.sha256(png).hexdigest(), "rotation_deg": 0})
        manifest = {"original_id": "orig_pdf", "original_sha256": hashlib.sha256(self.pdf_bytes).hexdigest(),
                    "page_count": len(pages), "images_complete": True, "pages": pages}
        store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content=manifest)
        return store, manifest

    def _drawing(self, draw):
        """换一个出图库，先前算好的答案不留。"""
        patches = (mock.patch.object(page_images, "_render_page_bitmap", draw), mock.patch.dict(page_images._expected, clear=True),
                   mock.patch.dict(page_images._expected_cells, clear=True), mock.patch.dict(page_images._matched, clear=True))
        stack = contextlib.ExitStack()
        for patch in patches:
            stack.enter_context(patch)
        return stack

    def test_upgrades_do_not_turn_old_pictures_away(self) -> None:
        shown = self._four()
        rgb, width, height = page_images._decode_png_rgb(shown[1])
        self.assertEqual((rgb, width, height), page_images._render_page_bitmap(self.pdf_bytes, 2, 2048 / 600))
        with mock.patch.object(page_images, "zlib", SimpleNamespace(
                crc32=zlib.crc32, compress=lambda data, level: zlib.compress(data, 1))):
            packed = page_images.encode_png_rgb(rgb, width, height)
        self.assertNotEqual(packed, shown[1])
        store, manifest = self._shelved("old", [shown[0], packed, *shown[2:]])
        smaller = PageImageConfig(page_image_long_side_px=1500)
        self.assertEqual(verify_page_images(store, b"", manifest), [])  # 压缩库换了
        self.assertEqual(verify_page_images(store, b"", manifest, smaller), [])  # 默认清晰度改了：照登记的宽高核
        self.assertEqual(build_page_images(store, original_id="orig_pdf", pdf_bytes=self.pdf_bytes, filename="x.pdf", config=smaller), manifest)
        for name, how in (("抹边换了算法", {"optimize_mode": "lcd"}), ("图形不抹边", {"no_smoothpath": True, "no_smoothimage": True})):
            with self.subTest(name), self._drawing(_drawn_with(**how)):
                self.assertNotEqual(page_images._render_page_bitmap(self.pdf_bytes, 3, 2048 / 600)[0], page_images._decode_png_rgb(shown[2])[0])
                self.assertEqual(verify_page_images(store, b"", manifest), [])

    def test_a_zoom_already_kept_is_used_as_it_is(self) -> None:
        """放大图裁过就用存着的那张；清晰度、重叠多少改了默认值，框仍照那张图实际盖住的写。坏了的照样停。"""
        store, manifest = self._shelved("zooms", self._four())
        kept = review_zoom_images(store, DEFAULT_PAGE_IMAGE_CONFIG, "p2")
        self.assertEqual([z["box"] for z in kept], [[0.0, 0.0, 1.0, 0.55], [0.0, 0.45, 1.0, 1.0]])
        later = PageImageConfig(crop_scale_factor=1.5, review_zoom_overlap=0.3)
        with mock.patch.object(page_images, "_render_page_bitmap", side_effect=AssertionError("又裁了一遍")):
            again = review_zoom_images(store, later, "p2")
        self.assertEqual([z["image"] for z in again], [z["image"] for z in kept])
        for was, now in zip(kept, again):
            for x, y in zip(was["box"], now["box"]):
                self.assertAlmostEqual(x, y, places=2)
        (path,) = (store.book_dir / "originals").glob("rz_p2_a__*")
        path.chmod(0o666)
        path.write_bytes(self._four()[0])
        with self.assertRaisesRegex(PdfRenderError, "p2 页放大图丢了或坏了"):
            review_zoom_images(store, later, "p2")

    def test_another_machine_with_other_fonts_still_opens_the_book(self) -> None:
        """没嵌进 PDF 的字体换台机器就换一种顶上，字形全变：登记过的书照认；这时顶错页的仍拦得住，正在出的一批不放宽。"""
        shown, as_drawn = self._four(), page_images._render_page_bitmap

        def elsewhere(pdf: bytes, page_no: int, scale: float):
            for name in (b"Times-Roman", b"Times-Bold", b"Times-Italic"):
                pdf = pdf.replace(b"/BaseFont /" + name, b"/BaseFont /Helvetica")
            return as_drawn(pdf, page_no, scale)

        store, manifest = self._shelved("moved", shown)
        swapped, wrong = self._shelved("moved_wrong", [shown[0], shown[2], shown[2], shown[3]])
        with self._drawing(elsewhere):
            self.assertEqual(verify_page_images(store, b"", manifest), [])
            self.assertEqual(verify_page_images(swapped, b"", wrong), ["第 2 页图内容不对（画面不是源第 2 页）"])
            self.assertEqual(len(verify_page_images(store, b"", {**manifest, "说明": "还没登记"})), 4)

    def test_a_wrong_or_changed_picture_is_still_stopped(self) -> None:
        """登记、尺寸、校验值全对，只有画面不对：别的页、别的书、只差一个页码的页，都拦。"""
        shown = self._four()
        other = render_full_page(make_book(sample(HARD_PAGES)), 2).png_bytes  # 尺寸一样的另一本书
        for name, png in (("another_page", shown[3]), ("another_book", other)):
            with self.subTest(name):
                store, wrong = self._shelved(name, [shown[0], png, *shown[2:]])
                self.assertEqual(verify_page_images(store, b"", wrong), ["第 2 页图内容不对（画面不是源第 2 页）"])
        numbers = make_pdf([[{"label": "n", "role": "略过", "text": n, "pos": "页脚"}] for n in ("3", "8", "7", "2")])
        only_numbers = [render_full_page(numbers, k).png_bytes for k in range(1, 5)]
        for i, one in enumerate(only_numbers):
            for two in only_numbers[i + 1:]:
                self.assertFalse(page_images.same_picture(one, two))
        self.assertFalse(page_images.same_picture(shown[0], b"different content"))

    # --- 坏文件不留半本书 ---

    def test_unreadable_files_say_why_in_chinese(self) -> None:
        good = one_page_pdf(b"/MediaBox [0 0 600 800]", b"", count=3)
        for data, says in (
                (b"", "打不开"), (good[:300], "打不开"),
                (good.replace(b"/Count 3", b"/Count 9"), "第 4 页却读不出来"),
                (good.replace(b"5 0 R 7 0 R]", b"99 0 R 7 0 R]"), "第 2 页却读不出来"),
                (one_page_pdf(b"", b"", count=0), "一页也没有"), (base64.b64decode(_ENCRYPTED_PDF_B64), "有密码")):
            with self.subTest(says):
                with self.assertRaisesRegex(PdfRenderError, says) as caught:
                    open_pdf_info(data)
                self.assertNotRegex(str(caught.exception).replace("PDF", ""), "[A-Za-z]")

    def test_bad_pdf_leaves_nothing_in_store(self) -> None:
        store = self._new_store("bad_pdf")
        try:
            with self.assertRaises(PdfRenderError):
                build_page_images(
                    store,
                    original_id="orig_bad",
                    pdf_bytes=b"not a pdf",
                    filename="bad.pdf",
                )
            # 库里什么也没留下
            self.assertEqual(store.list_originals(), [])
        finally:
            store.close()


class TestFigureShare(unittest.TestCase):
    def test_share_follows_the_pixels_at_the_line(self) -> None:
        """裁图占整页几成，照扩边后实际裁的像素边界算，临界上下各一档分得开，换清晰度不变。"""
        for side in (1000, 2000):
            config = PageImageConfig(page_image_long_side_px=side, crop_scale_factor=1)
            page = page_images.PdfPageInfo(1, 500, 500, 0)
            for right, share in ((0.769, 0.799), (0.770, 0.8), (0.771, 0.801)):
                with self.subTest(side=side, right=right):
                    self.assertEqual(page_images.figure_share([0, 0, right, 1], page, config), share)


class TestSlimmer(unittest.TestCase):
    """嫌图大的服务：像素一个不少，字节减下来。"""

    def test_every_pixel_stays_and_grey_loses_nothing(self) -> None:
        import random
        import zlib

        noise, w, h = random.Random(7), 120, 160
        layer = bytes(noise.randrange(170, 230) for _ in range(w * h))
        grey = bytes(v for v in layer for _ in range(3))
        stored = page_images.encode_png_rgb(grey, w, h)
        made = page_images.slimmer_png(stored, len(stored) - 1)
        self.assertEqual((made[25], page_images.png_dimensions(made)), (0, (w, h)))  # 灰度，一样大
        at = made.index(b"IDAT")
        rows = zlib.decompress(made[at + 4:at + 4 + int.from_bytes(made[at - 4:at], "big")])
        self.assertEqual(b"".join(rows[y * (w + 1) + 1:(y + 1) * (w + 1)] for y in range(h)), layer)

        colour = bytes(noise.randrange(150, 250) for _ in range(w * h * 3))
        stored = page_images.encode_png_rgb(colour, w, h)
        some = page_images.slimmer_png(stored, len(stored) * 9 // 10)
        now, *size = page_images._decode_png_rgb(some)
        self.assertEqual(size, [w, h])
        self.assertLessEqual(max(abs(a - b) for a, b in zip(now, colour)), 3)
        self.assertEqual(page_images.slimmer_png(stored, len(stored) // 3)[25], 0)
        self.assertIsNone(page_images.slimmer_png(stored, 100))
        self.assertIsNone(page_images.slimmer_png(b"not a png", 100))


if __name__ == "__main__":
    unittest.main()
