"""拆页、应办页单、出页图与裁图。

- 出图库（pypdfium2）不能几处同时调用：全模块一把锁排队。
- 存 PNG 用 Python 自带功能（zlib + struct），不装 Pillow。
- 从原文件直接出图，不从缩过的整页图裁。
- PDF 文字层这里不读，也不存、不给模型；只有 trial_pages 推荐试读页时在本机读一眼，用完就丢。
"""

from __future__ import annotations

import functools
import hashlib
import math
import struct
import threading
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Collection

from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# 出图库不能几处同时调用：全模块一把锁排队
_render_lock = threading.Lock()


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_png_rgb(rgb: bytes, width: int, height: int) -> bytes:
    """把紧排的 RGB 字节编码成 PNG（纯标准库，不装 Pillow）。"""
    row_bytes = width * 3
    raw = b"".join(b"\x00" + rgb[y * row_bytes : (y + 1) * row_bytes] for y in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 3))
        + _png_chunk(b"IEND", b"")
    )


def slimmer_png(png: bytes, most_bytes: int) -> bytes | None:
    """把一张整页图压到这么多字节以内，像素一个不少；存着的那一张不动，只用来发给嫌图大的服务。

    黑白灰的改存灰度，一点不丢。彩色的先抹掉每个颜色最低的一两位，那里多半是扫描的噪点；还装不下，才改成灰度。
    都装不下、不是本模块存的那种图，交回空。
    """
    try:
        rgb, width, height = _decode_png_rgb(png)
    except ValueError:
        return None

    def packed(raw: bytes, colour: int) -> bytes:
        row = width * (3 if colour == 2 else 1)
        lines = b"".join(b"\x00" + raw[y * row:(y + 1) * row] for y in range(height))
        head = struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0)
        return _PNG_SIGNATURE + _png_chunk(b"IHDR", head) + _png_chunk(b"IDAT", zlib.compress(lines, 6)) + _png_chunk(b"IEND", b"")

    green = rgb[1::3]  # 改灰度时取绿色那一层，它最接近眼睛看到的明暗
    grey = [(green, 0, bits) for bits in range(4)]
    for raw, colour, bits in grey if rgb[0::3] == green == rgb[2::3] else [*((rgb, 2, bits) for bits in range(3)), *grey]:
        table = bytes((v >> bits << bits) | (v >> bits << bits) >> (8 - bits) if bits else v for v in range(256))
        if len(made := packed(raw.translate(table), colour)) <= most_bytes:
            return made
    return None


def thumbnail(png: bytes, long_side: int) -> bytes | None:
    """把一张存着的整页图缩小了认书用：每个小格取九个点平均。不是本模块存的那种图，交回空。"""
    try:
        rgb, width, height = _decode_png_rgb(png)
    except ValueError:
        return None
    if (side := max(width, height)) <= long_side:
        return png
    across, down, line = max(1, width * long_side // side), max(1, height * long_side // side), width * 3
    spots = [(2 * k + 1) * width // (6 * across) * 3 for k in range(across * 3)]
    out = bytearray()
    for y in range(down):
        rows = [(2 * k + 1) * height // (6 * down) * line for k in range(3 * y, 3 * y + 3)]
        for x in range(across):
            nine = [r + s for r in rows for s in spots[3 * x:3 * x + 3]]
            out += bytes(sum(rgb[at + c] for at in nine) // 9 for c in range(3))
    return encode_png_rgb(bytes(out), across, down)


def draw_page(pdf_bytes: bytes, page_no: int, long_side: int) -> bytes:
    """还没开成书的原件，当场画一页看看；不存。"""
    return encode_png_rgb(*_draw(pdf_bytes, page_no, long_side))


class PdfRenderError(Exception):
    """PDF 打不开、有密码、一页也没有等，明说原因。"""


@dataclass(frozen=True)
class PdfPageInfo:
    page_no: int  # 1-based
    width_pts: float
    height_pts: float
    rotation_deg: int


@dataclass(frozen=True)
class PdfInfo:
    page_count: int
    pages: tuple[PdfPageInfo, ...]


@dataclass(frozen=True)
class RenderedImage:
    png_bytes: bytes
    width_px: int
    height_px: int
    sha256: str


def _safe_close(doc: Any) -> None:
    """关掉 PDF 文档（页已在锁里、关文档以前明确关掉，这里不再吞错）。"""
    doc.close()


@functools.lru_cache(maxsize=2)
def open_pdf_info(data: bytes) -> PdfInfo:
    """从 PDF 字节取页数、各页显示尺寸与旋转；打不开/有密码/一页也没有明说原因。

    只由这份字节决定，所以记住最近两份：出图、裁图、派活前核图每次都要问，不必每次把全书逐页打开一遍。
    """
    import pypdfium2 as pdfium

    with _render_lock:
        try:
            doc = pdfium.PdfDocument(data)
        except Exception as exc:  # noqa: BLE001 - 明说原因，不留半本书
            msg = str(exc)
            if "Success" in msg:
                # 空文档（没有页）会被 PDFium 报成 “Failed to load document (PDFium: Success)”
                raise PdfRenderError("PDF 一页也没有") from exc
            if "password" in msg.lower():
                raise PdfRenderError("PDF 有密码，要先去掉密码再交来") from exc
            raise PdfRenderError("PDF 打不开：文件坏了、不全、一页也没有，或者不是 PDF") from exc
        try:
            count = len(doc)
            if count == 0:
                raise PdfRenderError("PDF 一页也没有")
            pages: list[PdfPageInfo] = []
            for i in range(count):
                try:
                    page = doc[i]
                except pdfium.PdfiumError as exc:
                    raise PdfRenderError(f"PDF 写着有 {count} 页，第 {i + 1} 页却读不出来，文件坏了或者不全") from exc
                try:
                    w, h = page.get_size()
                    rotation = int(page.get_rotation() or 0)
                    pages.append(
                        PdfPageInfo(page_no=i + 1, width_pts=float(w), height_pts=float(h), rotation_deg=rotation)
                    )
                finally:
                    page.close()  # 在锁里、关文档以前明确关掉
            return PdfInfo(page_count=count, pages=tuple(pages))
        finally:
            _safe_close(doc)


def _bitmap_to_rgb(bmp: Any) -> bytes:
    """把 pypdfium2 位图（rev_byteorder=True 时按 RGB 存）取出紧排 RGB 字节，按 stride 剥掉行填充。"""
    width = int(bmp.width)
    height = int(bmp.height)
    stride = int(bmp.stride)
    raw = bytes(bmp.buffer)
    row_bytes = width * 3
    if stride == row_bytes:
        return raw
    return b"".join(raw[y * stride : y * stride + row_bytes] for y in range(height))


def _render_page_bitmap(pdf_bytes: bytes, page_no: int, scale: float) -> tuple[bytes, int, int]:
    """在锁里出图、取字节、释放，返回 (紧排 RGB 字节, 宽, 高)。"""
    import pypdfium2 as pdfium

    with _render_lock:
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            page = doc[page_no - 1]
            try:
                # get_size() 给的已经是转过以后的宽高，render() 自己也会照页面的旋转出，这里不再换宽高、不再传 rotation
                bmp = page.render(scale=scale, rev_byteorder=True)
                try:
                    rgb = _bitmap_to_rgb(bmp)
                    width, height = int(bmp.width), int(bmp.height)
                    return rgb, width, height
                finally:
                    bmp.close()
            finally:
                page.close()  # 在锁里、关文档以前明确关掉
        finally:
            _safe_close(doc)


def render_full_page(
    pdf_bytes: bytes,
    page_no: int,
    config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
) -> RenderedImage:
    """把第 page_no 页（1-based）出成长边 config.page_image_long_side_px 的整页 PNG；带旋转照显示方向出。"""
    info = open_pdf_info(pdf_bytes)
    if page_no < 1 or page_no > info.page_count:
        raise PdfRenderError(f"页号越界：{page_no}（全书 {info.page_count} 页）")
    page_info = info.pages[page_no - 1]
    long_side = max(page_info.width_pts, page_info.height_pts)
    scale = config.page_image_long_side_px / long_side
    rgb, width, height = _render_page_bitmap(pdf_bytes, page_no, scale)
    png = encode_png_rgb(rgb, width, height)
    return RenderedImage(png_bytes=png, width_px=width, height_px=height, sha256=hashlib.sha256(png).hexdigest())


def _validate_box(box: Any) -> tuple[float, float, float, float]:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError(f"框必须为 [左, 上, 右, 下] 四元组：{box!r}")
    l, t, r, b = (float(v) for v in box)
    if not (0.0 <= l < r <= 1.0 and 0.0 <= t < b <= 1.0):
        raise ValueError(f"框必须满足 0 <= 左 < 右 <= 1 且 0 <= 上 < 下 <= 1：{box!r}")
    return l, t, r, b


def _crop_pixels(
    box: tuple[float, float, float, float],
    full_w_px: int,
    full_h_px: int,
) -> tuple[int, int, int, int]:
    """框换成像素时向外取整，不出页边，至少留一个像素。"""
    l, t, r, b = box
    px1 = math.floor(l * full_w_px)
    py1 = math.floor(t * full_h_px)
    px2 = math.ceil(r * full_w_px)
    py2 = math.ceil(b * full_h_px)
    px1 = max(0, min(px1, full_w_px))
    py1 = max(0, min(py1, full_h_px))
    px2 = max(0, min(px2, full_w_px))
    py2 = max(0, min(py2, full_h_px))
    if px2 <= px1:
        px2 = min(full_w_px, px1 + 1)
    if py2 <= py1:
        py2 = min(full_h_px, py1 + 1)
    return px1, py1, px2, py2


def _render_crop_region(
    pdf_bytes: bytes,
    page_no: int,
    box: tuple[float, float, float, float],
    config: PageImageConfig,
    *,
    page_info: PdfPageInfo | None = None,
) -> RenderedImage:
    """从原文件直接按框出局部图：清晰度整页图 crop_scale_factor 倍，向外取整、不出页边、至少 1 像素。"""
    if page_info is None:
        info = open_pdf_info(pdf_bytes)
        if page_no < 1 or page_no > info.page_count:
            raise PdfRenderError(f"页号越界：{page_no}（全书 {info.page_count} 页）")
        page_info = info.pages[page_no - 1]
    full_scale = config.page_image_long_side_px / max(page_info.width_pts, page_info.height_pts)
    crop_scale = full_scale * config.crop_scale_factor
    rgb, full_w, full_h = _render_page_bitmap(pdf_bytes, page_no, crop_scale)
    px1, py1, px2, py2 = _crop_pixels(box, full_w, full_h)
    row_bytes = full_w * 3  # _render_page_bitmap 已把 stride 剥成紧排
    out = bytearray()
    for y in range(py1, py2):
        row_start = y * row_bytes + px1 * 3
        out += rgb[row_start : row_start + (px2 - px1) * 3]
    width, height = px2 - px1, py2 - py1
    png = encode_png_rgb(bytes(out), width, height)
    return RenderedImage(png_bytes=png, width_px=width, height_px=height, sha256=hashlib.sha256(png).hexdigest())


def crop_page(
    pdf_bytes: bytes,
    page_no: int,
    box: Any,
    config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
) -> RenderedImage:
    """照录放大、网页放插图共用的裁图：从原文件按框出局部图（同一页同一框裁两次逐字节相同）。"""
    l, t, r, b = _validate_box(box)
    return _render_crop_region(pdf_bytes, page_no, (l, t, r, b), config)


def crop_zoom(pdf_bytes: bytes, page_no: int, box: Any, config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG) -> RenderedImage:
    """照录要求放大的局部图。框是模型估的：哪一边太窄就从中间往两头放宽到最小边长，碰到页边往里推，不给只剩几个像素的图。"""
    sides = list(_validate_box(box))
    for low, high in ((0, 2), (1, 3)):
        short = config.zoom_min_side_ratio - (sides[high] - sides[low])
        if short > 0:
            start = min(max(sides[low] - short / 2, 0.0), 1.0 - config.zoom_min_side_ratio)
            sides[low], sides[high] = start, start + config.zoom_min_side_ratio
    return crop_page(pdf_bytes, page_no, [min(max(v, 0.0), 1.0) for v in sides], config)


def crop_figure(
    pdf_bytes: bytes,
    page_no: int,
    box: Any,
    config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
) -> RenderedImage:
    """放插图：四边先各放宽整页宽、高的 config.figure_padding_ratio，不出页边；只存原框，不拿放宽后的框盖掉它。"""
    return _render_crop_region(pdf_bytes, page_no, figure_bounds(box, config), config)


def figure_bounds(box: Any, config: PageImageConfig) -> tuple[float, float, float, float]:
    l, t, r, b = _validate_box(box)
    pad = config.figure_padding_ratio
    nl = max(0.0, l - pad)
    nt = max(0.0, t - pad)
    nr = min(1.0, r + pad)
    nb = min(1.0, b + pad)
    return nl, nt, nr, nb


def figure_share(box: Any, page: PdfPageInfo, config: PageImageConfig) -> float:
    """与 PDFium 渲染和实际裁图同一像素边界。"""
    scale = config.page_image_long_side_px / max(page.width_pts, page.height_pts) * config.crop_scale_factor
    width, height = math.ceil(page.width_pts * scale), math.ceil(page.height_pts * scale)
    l, t, r, b = _crop_pixels(figure_bounds(box, config), width, height)
    return (r - l) * (b - t) / (width * height)


def png_dimensions(png_bytes: bytes) -> tuple[int, int]:
    """从 PNG 字节头读出宽高（IHDR）。"""
    if len(png_bytes) < 24 or png_bytes[:8] != _PNG_SIGNATURE:
        raise ValueError("不是合法 PNG")
    width, height = struct.unpack(">II", png_bytes[16:24])
    return int(width), int(height)


def _original_map(store: Any) -> dict[str, Any]:
    return {rec.original_id: rec for rec in store.list_originals()}


def build_page_images(
    store: Any,
    *,
    original_id: str,
    pdf_bytes: bytes,
    filename: str,
    manifest_artifact_id: str = "book",
    page_id_prefix: str = "p",
    page_image_id_prefix: str = "page_img",
    config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    fault_hook: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """把原 PDF 原样存进原件区，逐页出整页图（断点续传：出到一半被关掉，接着出），核对后写应办页单。

    返回应办页单内容；每页图都是原件区里的一个原件（page_image_original_id），记下来源页、尺寸与校验值。
    """
    # 1. 先打开看过（页数和次序从存下的原文件里取）：打不开/有密码/一页也没有，当场报，不留下半本书
    info = open_pdf_info(pdf_bytes)
    page_count = info.page_count

    # 2. 原件已存在的先比校验值；存好以后一律读存下的原件，不收外面传进来的字节
    existing = _original_map(store)
    if original_id in existing:
        stored = store.read_original_bytes(original_id)
        if hashlib.sha256(stored).hexdigest() != hashlib.sha256(pdf_bytes).hexdigest():
            raise PdfRenderError("原件已存在但内容不同，拒绝覆盖")
        pdf_bytes = stored
    else:
        store.add_original(original_id, filename, pdf_bytes)
        existing = _original_map(store)
    original_sha = existing[original_id].sha256

    # 3. 逐页出整页图：已在原件区的页跳过（断点续传），缺的接着出
    pages: list[dict[str, Any]] = []
    for page_no in range(1, page_count + 1):
        page_id = f"{page_id_prefix}{page_no}"
        image_id = f"{page_image_id_prefix}_{page_id}"
        if image_id in existing:
            img_bytes = store.read_original_bytes(image_id)
            width_px, height_px = png_dimensions(img_bytes)
            sha = hashlib.sha256(img_bytes).hexdigest()
        else:
            try:
                rendered = render_full_page(pdf_bytes, page_no, config)
            except Exception as exc:  # noqa: BLE001 - 中间一页坏，明说第几页，附原错误
                raise PdfRenderError(f"第 {page_no} 页坏了，出不成图（{type(exc).__name__}）") from exc
            store.add_original(image_id, f"{page_id}.png", rendered.png_bytes)
            width_px, height_px = rendered.width_px, rendered.height_px
            sha = rendered.sha256
            if fault_hook is not None:
                fault_hook(f"after_page_{page_no}")
        pages.append(
            {
                "page_id": page_id,
                "source_page_no": page_no,
                "page_image_original_id": image_id,
                "width_px": width_px,
                "height_px": height_px,
                "sha256": sha,
                "rotation_deg": info.pages[page_no - 1].rotation_deg,
            }
        )

    manifest = {
        "original_id": original_id,
        "original_sha256": original_sha,
        "page_count": page_count,
        "images_complete": True,
        "pages": pages,
    }

    # 4. 出完核对：应办页单上每页正好一张图，出处对得上。登记过的页单当初就是照画面核过才存的，
    #    现在存着的图和它逐张同一校验值，画面不会变；再打开时不把几百页重出一遍，交底本前还要照画面核一次
    prev = store.get_adopted_artifact(manifest_artifact_id, artifact_kind="page_manifest")
    known = prev is not None and prev.content == manifest
    problems = verify_page_images(store, pdf_bytes, manifest, config, re_render=not known)
    if problems:
        raise PdfRenderError("出图核对不过：" + "；".join(problems))

    # 5. 已经出齐又没有变化的，不再存新版
    if known:
        return prev.content

    # 6. 写应办页单（种类＋对象号，只添新版）
    store.save_program_artifact(
        artifact_kind="page_manifest",
        artifact_id=manifest_artifact_id,
        content=manifest,
        reason="build_page_images",
    )
    return manifest


# --- 是不是同一幅画面 ---
#
# 存下的图以登记的校验值为准，核的是“画面是不是这一页”，不是“现在再压一次字节一不一样”：压缩库、出图库升级，
# 出图清晰度的默认值改了，老书的图都不会变，也不该因此不认。
#
# 画面先逐点比；不全一样的，切成 8×8 的小格，比每格平均深浅（0 至 255）。实测：抗锯齿的算法换了，最多的一格差不到 1，
# 图形全不抹边差 35 以内；同一本书里只差一个页码的两页，最少也差 38；内容不同的两页都在 120 以上。所以差得最多的一格不过 32 算同一幅。
_CELL, _SLIGHT, _NEAR = 8, 32.0, 4

Picture = tuple[bytes, int, int]  # 紧排 RGB、宽、高
_expected: dict[tuple[str, int, int], tuple[str, int, int]] = {}
_expected_cells: dict[tuple[str, int, int], tuple[list[float], int]] = {}
_matched: dict[tuple[str, str, int, int, bool], bool] = {}  # 核过对得上的：（图的校验值，原件的校验值，第几页，共几页，登记过没有）


def _decode_png_rgb(png: bytes) -> Picture:
    """解开本模块自己存的那种 PNG（8 位 RGB、每行不过滤）；别的写法不认。"""
    width, height = png_dimensions(png)
    if png[24:29] != b"\x08\x02\x00\x00\x00":
        raise ValueError("不是本程序存的那种 PNG")
    data, at = [], 8
    while at + 8 <= len(png):
        size = int.from_bytes(png[at:at + 4], "big")
        if png[at + 4:at + 8] == b"IDAT":
            data.append(png[at + 8:at + 8 + size])
        at += 12 + size
    try:
        raw = zlib.decompress(b"".join(data))
    except zlib.error as exc:
        raise ValueError("PNG 解不开") from exc
    row = width * 3 + 1
    if len(raw) != row * height or any(raw[::row]):
        raise ValueError("不是本程序存的那种 PNG")
    return b"".join(raw[y * row + 1:(y + 1) * row] for y in range(height)), width, height


def _cells(picture: Picture) -> tuple[list[float], int]:
    """每个小格的平均深浅，一行一行排；连同一行几格。边上不满一格的不要。"""
    rgb, width, height = picture
    across, line, step = max(width // _CELL, 1), width * 3, min(_CELL, width) * 3
    out: list[float] = []
    for top in range(0, max(height // _CELL, 1) * _CELL, _CELL):
        rows = [rgb[y * line:y * line + across * step] for y in range(top, min(top + _CELL, height))]
        # 一格至多 192 字节，逐行合并后求和；每列最多 8×255，用两个字节，不会串位。
        if across < 2:
            out.append(sum(b"".join(rows)) / (len(rows) * step))
            continue
        mask = int.from_bytes(b"\xff\x00" * (across * step // 2), "little")
        packed = [int.from_bytes(r, "little") for r in rows]
        lanes = sum((v & mask) + ((v >> 8) & mask) for v in packed)
        totals = memoryview(lanes.to_bytes(across * step, "little")).cast("H")
        width2, area = step // 2, len(rows) * step
        out.extend(sum(totals[k:k + width2]) / area for k in range(0, len(totals), width2))
    return out, across


def _apart(a: tuple[list[float], int], b: tuple[list[float], int]) -> float:
    """两幅差得最多的一格差多少；格数对不上的不是同一幅。"""
    return 255.0 if a[1] != b[1] or len(a[0]) != len(b[0]) else max((abs(x - y) for x, y in zip(a[0], b[0])), default=0.0)


def _broadly(a: tuple[list[float], int], b: tuple[list[float], int]) -> float:
    """粗看差多少：四格并一格，再取平均。看的是哪里有字、哪里空着，不看是什么字。"""
    if a[1] != b[1] or len(a[0]) != len(b[0]):
        return 255.0
    total: dict[tuple[int, int], float] = {}
    for i, (x, y) in enumerate(zip(a[0], b[0])):
        spot = (i // a[1] // 4, i % a[1] // 4)
        total[spot] = total.get(spot, 0.0) + x - y
    return sum(map(abs, total.values())) / 16 / len(total)


def same_picture(one: bytes, other: bytes) -> bool:
    """两张存下的图是不是同一幅画面：字节一样，或者解出来的画面一样、只差细微。"""
    if one == other:
        return True
    try:
        a, b = _decode_png_rgb(one), _decode_png_rgb(other)
    except ValueError:
        return False
    return a == b or a[1:] == b[1:] and _apart(_cells(a), _cells(b)) <= _SLIGHT


def _draw(pdf_bytes: bytes, page_no: int, long_side: int) -> Picture:
    page = open_pdf_info(pdf_bytes).pages[page_no - 1]
    return _render_page_bitmap(pdf_bytes, page_no, long_side / max(page.width_pts, page.height_pts))


def _page_as_drawn(pdf_bytes: bytes, pdf_sha256: str, page_no: int, long_side: int) -> tuple[str, int, int]:
    """这一页照这个长边该画成什么样：画面的校验值、宽、高。一个进程里每页只为核对重出一次；出图时出的那一次不拿来当答案。"""
    key = (pdf_sha256, page_no, long_side)
    if key not in _expected:
        rgb, width, height = _draw(pdf_bytes, page_no, long_side)
        _expected[key] = hashlib.sha256(rgb).hexdigest(), width, height
    return _expected[key]


def _page_cells(pdf_bytes: bytes, pdf_sha256: str, page_no: int, long_side: int) -> tuple[list[float], int]:
    """这一页的小格；画面不全一样时才用得上，所以另算。"""
    key = (pdf_sha256, page_no, long_side)
    if key not in _expected_cells:
        _expected_cells[key] = _cells(_draw(pdf_bytes, page_no, long_side))
    return _expected_cells[key]


def _is_that_page(stored: bytes, pdf_bytes: bytes, pdf_sha256: str, page_no: int, page_count: int, registered: bool) -> bool:
    """存着的图画的是不是原件这一页。尺寸照它自己的，不照现在的默认。

    登记过的，当初在出图的那台机器上已经照画面核过。换了机器，没有嵌进 PDF 的字体会用别的字体顶上，字形全变，差得不止细微；
    这时看它是不是仍旧最像这一页：字落在哪几行、哪里空着变不了。比前后几页更像这一页就认，更像别的页就是拿错了。

    一个进程里，同样的字节对同一页核对过一次就不再解开重比；图改了一个字节，校验值就不同，照旧重核。对不上的不记，每次都核。
    """
    key = (hashlib.sha256(stored).hexdigest(), pdf_sha256, page_no, page_count, registered)
    if key not in _matched and _looks_like_that_page(stored, pdf_bytes, pdf_sha256, page_no, page_count, registered):
        _matched[key] = True
    return key in _matched


def _looks_like_that_page(stored: bytes, pdf_bytes: bytes, pdf_sha256: str, page_no: int, page_count: int, registered: bool) -> bool:
    try:
        picture = _decode_png_rgb(stored)
    except ValueError:
        return False
    long_side = max(picture[1:])
    digest, *size = _page_as_drawn(pdf_bytes, pdf_sha256, page_no, long_side)
    if size != list(picture[1:]):
        return False
    if hashlib.sha256(picture[0]).hexdigest() == digest:
        return True
    mine, cells = _cells(picture), _page_cells(pdf_bytes, pdf_sha256, page_no, long_side)
    if _apart(mine, cells) <= _SLIGHT:
        return True
    near = [n for n in range(max(page_no - _NEAR, 1), min(page_no + _NEAR, page_count) + 1) if n != page_no]
    own = _broadly(mine, cells)
    return registered and bool(near) and own <= 8.0 and all(
        own < 0.95 * _broadly(mine, _page_cells(pdf_bytes, pdf_sha256, n, long_side)) for n in near)


def verify_page_images(
    store: Any,
    pdf_bytes: bytes,
    manifest: dict[str, Any],
    config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    *,
    re_render: bool | Collection[str] = True,
) -> list[str]:
    """出完核对：读存下的原件，核页数、次序、固定页号、图号、尺寸、画面。少一页、重一页、次序错、图对不上，都列出来，不往下派活。

    re_render=False 时只比校验值和尺寸，不必重出图（派活前核图用，比校验值就够）；给的是页号，就只重出这几页的画面。
    尺寸和画面都照页单登记的核；config 是现在的默认，只管新出的图，这里不看。
    """
    problems: list[str] = []
    pages = list(manifest.get("pages") or [])
    page_count = int(manifest.get("page_count") or 0)

    # 0. 页单齐不齐
    original_id = manifest.get("original_id")
    if not isinstance(original_id, str) or not original_id.strip():
        problems.append("页单没记原件编号")
    if not manifest.get("images_complete"):
        problems.append("页单没标出图齐")

    # 1. 原件摘要：页单里的校验值要和存下的原件一致
    try:
        stored_original = store.read_original_bytes(original_id) if isinstance(original_id, str) else b""
    except Exception:  # noqa: BLE001
        stored_original = b""
        problems.append("存下的原件读不出来")
    if stored_original:
        original_sha = hashlib.sha256(stored_original).hexdigest()
        if original_sha != manifest.get("original_sha256"):
            problems.append("页单的原件校验值和存下的原件不符")
        try:
            info = open_pdf_info(stored_original)
            if info.page_count != page_count:
                problems.append(f"页单张数 {page_count} 和原件张数 {info.page_count} 不符")
        except PdfRenderError as exc:
            problems.append(f"存下的原件打不开：{exc}")
            stored_original = b""

    if len(pages) != page_count:
        problems.append(f"页单张数 {page_count} 和列表长度 {len(pages)} 不符")

    known = store.get_adopted_artifact("book", artifact_kind="page_manifest") if re_render else None
    registered = known is not None and known.content == manifest  # 早就登记过，不是正在出的这一批

    # 2. 第 i 项必须正好是第 i 页：页号、固定页号、图号都对；按位置核，不看字典
    for i, p in enumerate(pages, start=1):
        no = p.get("source_page_no")
        if no != i:
            problems.append(f"第 {i} 项应是第 {i} 页，实际页号 {no}")
        if p.get("page_id") != f"p{i}":
            problems.append(f"第 {i} 项的固定页号是 {p.get('page_id')!r}，应为 p{i}")
        image_id = p.get("page_image_original_id")
        if image_id != f"page_img_p{i}":
            problems.append(f"第 {i} 项的图号是 {image_id!r}，应为 page_img_p{i}")
        if not isinstance(image_id, str) or not image_id.strip():
            problems.append(f"第 {i} 页没记图出处")
            continue
        try:
            stored = store.read_original_bytes(image_id)
        except Exception:  # noqa: BLE001
            problems.append(f"第 {i} 页图丢了或坏了：{image_id}")
            continue
        # 尺寸要和页单记的一致
        try:
            w, h = png_dimensions(stored)
        except ValueError:
            problems.append(f"第 {i} 页图不是合法 PNG")
            continue
        if int(p.get("width_px") or 0) != w or int(p.get("height_px") or 0) != h:
            problems.append(f"第 {i} 页图尺寸 {w}x{h} 和页单记的 {p.get('width_px')}x{p.get('height_px')} 不符")
        # 校验值：页单记的 sha256 要和存下的图一致（坏了、换了、丢了都拦下）
        if hashlib.sha256(stored).hexdigest() != p.get("sha256"):
            problems.append(f"第 {i} 页图校验值和页单记的不符")
        # 看画面：重新从存下的原件出这一页，比画面（出图、交底本时用，不必每次）
        if stored_original and (re_render is True or (re_render and p.get("page_id") in re_render)):
            if i > info.page_count or not _is_that_page(stored, stored_original, original_sha, i, info.page_count, registered):
                problems.append(f"第 {i} 页图内容不对（画面不是源第 {i} 页）")
    return problems
