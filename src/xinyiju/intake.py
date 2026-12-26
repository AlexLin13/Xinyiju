"""把读者交来的原件变成一份 PDF。之后的读页、整页图、高清重裁都走现成的 PDF 那一条路。

- PDF 原字节交回。
- 图片一张（帧）一页，不缩像素：JPEG 原样嵌进 PDF，别的格式解成无损图；方向在页面上摆正，不重新压缩。
- TXT、DOCX、EPUB 先变成 XHTML（intake_docs.py），再由 排版.exe 印成页。
- 办不了的一律在任何外发之前拒绝，话说给读者听。
页面首次排出来就固定：调用方存下这份 PDF，以后只读它，不重排。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from .intake_docs import ENCODING_NAMES, GB18030, UTF8, CannotTake, Item, NeedsEncoding, TextLook, docx_items, epub_items, look_text, stem_of, text_items
from .page_images import PdfRenderError, _render_lock, open_pdf_info

__all__ = ["CannotTake", "NeedsEncoding", "RenderFault", "Prepared", "prepare", "renderer", "build_renderer", "natural_order"]

ENCODINGS = (UTF8, GB18030)  # 读者能选、命令里能写的两种；开头写明是 UTF-16 的不用选

# 单张图最多多少像素：A3 按 600dpi 扫描约 7000 万。再大，解开和出图要吃几个 G 内存。
MAX_IMAGE_PIXELS = 80_000_000
MAX_FILE_BYTES = 1024 * 1024 * 1024
RENDER_SECONDS = 900  # 一次排版或解图最多等这么久
PAPER_INCHES = (5.83, 8.27)  # 程序排版用 A5：整页图长边固定，纸小一点字就大一点
MARGIN_INCHES = 0.6

_ROOT = Path(__file__).resolve().parents[2]
_WEBVIEW_FILES = ("Microsoft.Web.WebView2.Core.dll", "WebView2Loader.dll")


@dataclass(frozen=True)
class Prepared:
    pdf: bytes
    name: str
    format: str
    generated: bool  # 版面是不是程序排的
    origins: list[dict[str, Any]]  # [{"page": n, "from": 说得清的来处}]
    sources: list[tuple[str, bytes]]  # 原件原样
    notes: list[str]
    encoding: str = ""  # TXT 照哪种编码读的，别的格式没有
    other_reading: bool = False  # 另一种编码也读得通，读出来不一样


class RenderFault(CannotTake):
    """排版组件停下了。stage 是停在哪一步，code 是它报的代号，hresult、runtime 是系统给的错误码和网页组件版本。"""

    def __init__(self, words: str, *, stage: str = "启动排版组件", code: str = "", hresult: str = "", runtime: str = "") -> None:
        super().__init__(words)
        self.stage, self.code, self.hresult, self.runtime = stage, code, hresult, runtime
        self.about_book = code in _ABOUT_BOOK


def natural_order(names: Iterable[str]) -> list[str]:
    """点选的几张图按读者理解的顺序排：page2 在 page10 前。"""
    def key(name: str):
        text = os.path.basename(str(name)).casefold()
        return [(0, int(p), p) if p.isdigit() else (1, 0, p) for p in re.split(r"([0-9]+)", text) if p], str(name)

    return sorted(names, key=key)


# ---------- 排版.exe ----------


def renderer() -> Path:
    """打包后在程序夹的“排版”里；开发树在 desktop/render/build。"""
    for found in (_ROOT.parent / "排版" / "排版.exe", _ROOT / "排版" / "排版.exe", _ROOT / "desktop" / "render" / "build" / "排版.exe"):
        if found.is_file():
            return found
    raise CannotTake("缺少排版组件（排版.exe），这种格式现在打不开。PDF 和 JPEG 照常能用；请用完整的程序包。")


def build_renderer(out_dir: Path | str) -> Path:
    """用系统自带的 C# 编译器现编一个排版.exe（开发和测试用）。"""
    framework = Path(os.environ.get("WINDIR", "Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    source = _ROOT / "desktop" / "render" / "排版.cs"
    vendor = _ROOT / "desktop" / "vendor" / "webview2"
    if not (framework / "csc.exe").is_file():
        raise CannotTake("这台电脑没有系统自带的 C# 编译器（.NET Framework 4），编不出排版组件。")
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for name in _WEBVIEW_FILES:
        shutil.copyfile(vendor / name, out / name)
    exe = out / "排版.exe"
    wpf = framework / "WPF"
    command = [str(framework / "csc.exe"), "/nologo", "/target:exe", "/platform:x64", "/codepage:65001", "/optimize+", f"/out:{exe}",
               "/r:System.dll", "/r:System.Core.dll", "/r:System.Drawing.dll", "/r:System.Windows.Forms.dll",
               "/r:System.Web.Extensions.dll", f"/r:{framework / 'System.Xaml.dll'}", f"/r:{wpf / 'WindowsBase.dll'}",
               f"/r:{wpf / 'PresentationCore.dll'}", f"/r:{vendor / _WEBVIEW_FILES[0]}", str(source)]
    done = subprocess.run(command, capture_output=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode or not exe.is_file():
        raise CannotTake("排版组件编译失败：" + done.stdout.decode("mbcs" if sys.platform == "win32" else "utf-8", "replace")[-800:])
    return exe


_SAID = {
    "noruntime": "这台电脑缺少 Microsoft Edge WebView2 运行时，排不了版。装上它以后再开这本书（PDF 和 JPEG 不需要它）。",
    "nocodec": "系统里没有解这种图片的部件（常见于 WebP）。请把图片另存为 PNG 或 JPEG 再交来。",
    "decode": "有一张图片解不开，文件坏了或者不全。",
    "huge": "有一张图片太大了。请缩到八千万像素以内再交来。",
    "cmyk": "有一张图片是印刷用的 CMYK 色彩，屏幕上颜色会走样。请另存为 RGB 再交来。",
    "image": "书里有图片显示不出来（文件坏了或格式不支持），硬排会少一幅。请换一份完好的文件。",
    "wide": "有一页的版面比纸宽，照印会被切掉一截。请另存为 PDF 后再交来。",
    "load": "有一页排不出来，文件内容可能有问题。",
    "print": "排版没有印出页面。请再试一次；还不行就另存为 PDF 再交来。",
    "taken": "排版要用的网页组件没能单独打开：它的数据目录正被别的程序占着。请再试一次；还不行就退出新译局，在平常的桌面上重新打开。",
}
_ABOUT_BOOK = ("nocodec", "decode", "huge", "cmyk", "image", "wide", "load")  # 这几样是原件的事，换个桌面、重开程序都没用
_TAKEN = "0x8007139F"  # 同一个数据目录被两种开法的网页组件同时用


def _run(command: str, job: dict[str, Any], work: Path) -> None:
    path = work / "作业.json"
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    try:
        done = subprocess.run([str(renderer()), command, str(path)], capture_output=True, timeout=RENDER_SECONDS,
                              env={**os.environ, "TEMP": str(work), "TMP": str(work)},  # 页面部件的零碎也留在作业夹里，用完一起清
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RenderFault("排版太久没有做完，已经停下。请分册后再交来。", stage=f"等了 {RENDER_SECONDS // 60} 分钟没有做完", code="timeout") from None
    except OSError as exc:
        raise RenderFault("排版组件启动不了，请用完整的程序包。", code="start", hresult=f"系统错误 {getattr(exc, 'winerror', None) or exc.errno}") from None
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").splitlines()
        code, _, detail = next((x[4:] for x in lines if x.startswith("ERR ")), "").partition(" ")
        stage, hresult, runtime = (next((x[3:] for x in lines if x.startswith("AT ")), "").split("|") + ["", "", ""])[:3]
        if hresult.upper() == _TAKEN.upper():
            code = "taken"
        # 书里哪张图、哪一页有毛病，当场说；组件自己的英文报错只进诊断，不甩给读者
        said = _SAID.get(code, "排版组件出了意外，没有排出页面。请再试一次。") + (f"（{detail[:200]}）" if detail and code in _ABOUT_BOOK else "")
        raise RenderFault(said, stage=stage or "启动排版组件", code=code or f"退出码 {done.returncode}", hresult=hresult, runtime=runtime)


# ---------- 图片 ----------


@dataclass
class _Picture:
    data: bytes  # 可直接放进 PDF 的压缩流
    width: int
    height: int
    colours: int  # 1 灰，3 彩
    jpeg: bool
    orientation: int = 1
    dpi: float = 0.0


def image_kind(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"II*\0", b"MM\0*"):
        return "tiff"
    return ""


def _ifd(data: bytes, at: int, order: str) -> tuple[dict[int, int], int]:
    """读一张 TIFF 目录里的短整数/长整数标签；交回（标签, 下一张的位置）。"""
    count = struct.unpack_from(order + "H", data, at)[0]
    tags = {}
    for i in range(count):
        tag, kind, number = struct.unpack_from(order + "HHI", data, at + 2 + 12 * i)
        if number == 1 and kind in (3, 4):
            tags[tag] = struct.unpack_from(order + ("H" if kind == 3 else "I"), data, at + 10 + 12 * i)[0]
    return tags, struct.unpack_from(order + "I", data, at + 2 + 12 * count)[0]


def _tiff_pages(data: bytes) -> list[dict[int, int]]:
    if data[:2] not in (b"II", b"MM"):
        return []
    order = "<" if data[:2] == b"II" else ">"
    pages, seen = [], set()
    try:
        at = struct.unpack_from(order + "I", data, 4)[0]
        while at and at not in seen and len(seen) < 5000:
            seen.add(at)
            tags, at = _ifd(data, at, order)
            pages.append(tags)
    except struct.error:
        raise CannotTake("这个 TIFF 不完整或坏了。") from None
    return pages


def _orientation(exif: bytes) -> int:
    pages = _tiff_pages(exif) if len(exif) > 8 else []
    value = pages[0].get(274, 1) if pages else 1
    return value if 1 <= value <= 8 else 1


def _jpeg(data: bytes, name: str) -> _Picture:
    """只读标记段，不解像素：尺寸、颜色数、EXIF 方向、DPI，并确认文件是完整的。"""
    broken = CannotTake(f"图片“{name}”不完整或坏了。")
    at, orientation, dpi, frame = 2, 1, 0.0, None
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            raise broken
        marker = data[at + 1]
        if marker == 0xFF:
            at += 1
            continue
        size = int.from_bytes(data[at + 2:at + 4], "big")
        body = data[at + 4:at + 2 + size]
        if marker == 0xE0 and body.startswith(b"JFIF\0") and len(body) >= 12:
            unit, x = body[7], int.from_bytes(body[8:10], "big")
            dpi = float(x) if unit == 1 else x * 2.54 if unit == 2 else 0.0
        elif marker == 0xE1 and body.startswith(b"Exif\0\0"):
            orientation = _orientation(body[6:])
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if marker > 0xC2 or len(body) < 6 or body[0] != 8:
                raise CannotTake(f"图片“{name}”是少见的 JPEG 编码（无损、算术或 12 位），请另存为普通 JPEG 或 PNG。")
            frame = (int.from_bytes(body[3:5], "big"), int.from_bytes(body[1:3], "big"), body[5])
        elif marker == 0xDA:
            if frame is None or data.find(b"\xff\xd9", at + 2 + size) < 0:
                raise broken
            width, height, colours = frame
            if colours == 4:
                raise CannotTake(f"图片“{name}”是印刷用的 CMYK 色彩，屏幕上颜色会走样。请另存为 RGB 再交来。")
            if colours not in (1, 3) or not width or not height:
                raise broken
            return _Picture(data, width, height, colours, True, orientation, dpi)
        at += 2 + size
    raise broken


def _png_chunks(data: bytes):
    at = 8
    while at + 12 <= len(data):
        size = int.from_bytes(data[at:at + 4], "big")
        kind = data[at + 4:at + 8]
        yield kind, data[at + 8:at + 8 + size]
        if kind == b"IEND":
            return
        at += 12 + size


def _inspect(data: bytes, kind: str, name: str) -> list[int]:
    """解之前先从文件头看清：太大、动图。交回各页的方向，页数也由此定。"""
    sizes: list[tuple[int, int]] = []
    turns = [1]
    moving = CannotTake(f"“{name}”是动图，书页不会动。请挑出要读的那一帧存成静态图片。")
    if kind == "png":
        chunks = dict()
        for chunk, body in _png_chunks(data):
            chunks.setdefault(chunk, body)
        if b"acTL" in chunks:
            raise moving
        if b"IEND" not in chunks or len(chunks.get(b"IHDR", b"")) != 13:
            raise CannotTake(f"图片“{name}”不完整或坏了。")
        sizes.append(struct.unpack(">II", chunks[b"IHDR"][:8]))
        turns = [_orientation(chunks.get(b"eXIf", b""))]
    elif kind == "webp":
        at = 12
        if int.from_bytes(data[4:8], "little") + 8 > len(data):
            raise CannotTake(f"图片“{name}”不完整或坏了。")
        while at + 8 <= len(data):
            chunk, size = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
            body = data[at + 8:at + 8 + size]
            if chunk in (b"ANIM", b"ANMF"):
                raise moving
            if chunk == b"EXIF":
                turns = [_orientation(body.removeprefix(b"Exif\0\0"))]
            at += 8 + size + (size & 1)
    else:
        pages = _tiff_pages(data)
        # 带“缩小版”记号的是缩略图，不是书页（系统解码部件也不把它算作一帧）
        pages = [tags for tags in pages if not tags.get(254, 0) & 1]
        if not pages:
            raise CannotTake(f"这个 TIFF“{name}”里一页也没有。")
        sizes = [(tags.get(256, 0), tags.get(257, 0)) for tags in pages]
        turns = [tags.get(274, 1) if 1 <= tags.get(274, 1) <= 8 else 1 for tags in pages]
    if any(w * h > MAX_IMAGE_PIXELS for w, h in sizes):
        raise CannotTake(f"图片“{name}”太大了。请缩到八千万像素以内再交来。")
    return turns


def _decoded(data: bytes, kind: str, name: str, work: Path) -> list[_Picture]:
    """PNG、WebP、TIFF 交给系统解码部件，取回无损图，原样把压缩数据放进 PDF。"""
    turns = _inspect(data, kind, name)
    job_dir = Path(tempfile.mkdtemp(dir=work))
    source = job_dir / ("in." + kind)
    source.write_bytes(data)
    _run("解图", {"input": str(source), "outdir": str(job_dir), "max_pixels": MAX_IMAGE_PIXELS}, job_dir)
    result = []
    entries = json.loads((job_dir / "解图.json").read_text(encoding="utf-8"))
    if len(entries) != len(turns):
        raise CannotTake(f"图片“{name}”解出来的页数和文件里写的对不上，硬排会漏页。请把各页分别存成图片再交来。")
    for entry, turn in zip(entries, turns):
        png = (job_dir / entry["file"]).read_bytes()
        stream, colours = b"", 3
        for chunk, body in _png_chunks(png):
            if chunk == b"IHDR":
                if body[8] != 8 or body[9] not in (0, 2) or body[12]:
                    raise CannotTake(f"图片“{name}”解出来的样子认不得。")
                colours = 1 if body[9] == 0 else 3
            elif chunk == b"IDAT":
                stream += body
        result.append(_Picture(stream, entry["width"], entry["height"], colours, False, turn, float(entry["dpi_x"])))
    shutil.rmtree(job_dir, ignore_errors=True)
    return result


def _page_size(picture: _Picture) -> tuple[float, float]:
    """页面尺寸（点）。DPI 说得通就照它；手机照片之类的假 DPI，长边按 A4 算。像素一个不少，只影响纸面大小。"""
    width, height = picture.width, picture.height
    scale = 72 / picture.dpi if 70 <= picture.dpi <= 2400 else 0
    if not scale or not 200 <= max(width, height) * scale <= 1600:
        scale = 842 / max(width, height)
    return width * scale, height * scale


def images_pdf(pictures: Sequence[_Picture]) -> bytes:
    """每张图铺满一页的最小 PDF。不写时间和随机号，同样的图每次字节相同。"""
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids = []
    for p in pictures:
        w, h = _page_size(p)
        if p.orientation >= 5:
            page_w, page_h = h, w
        else:
            page_w, page_h = w, h
        W, H = page_w, page_h
        # 把单位方块里的图按 EXIF 的八种方向铺到纸上
        matrix = {1: (W, 0, 0, H, 0, 0), 2: (-W, 0, 0, H, W, 0), 3: (-W, 0, 0, -H, W, H), 4: (W, 0, 0, -H, 0, H),
                  5: (0, -H, -W, 0, W, H), 6: (0, -H, W, 0, 0, H), 7: (0, H, W, 0, 0, 0), 8: (0, H, -W, 0, W, 0)}[p.orientation]
        number = len(objects) + 1
        kids.append(f"{number} 0 R")
        draw = ("q " + " ".join(f"{v:.4f}" for v in matrix) + " cm /Im Do Q").encode()
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W:.4f} {H:.4f}] /Contents {number + 1} 0 R "
                       f"/Resources << /XObject << /Im {number + 2} 0 R >> >> >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(draw), draw))
        space = "DeviceGray" if p.colours == 1 else "DeviceRGB"
        how = "/DCTDecode" if p.jpeg else (f"/FlateDecode /DecodeParms << /Predictor 15 /Colors {p.colours} "
                                           f"/BitsPerComponent 8 /Columns {p.width} >>")
        head = (f"<< /Type /XObject /Subtype /Image /Width {p.width} /Height {p.height} /ColorSpace /{space} "
                f"/BitsPerComponent 8 /Filter {how} /Length {len(p.data)} >>\nstream\n").encode()
        objects.append(head + p.data + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()
    out = [b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"]
    at, offsets = len(out[0]), []
    for number, body in enumerate(objects, start=1):
        offsets.append(at)
        block = b"%d 0 obj\n%s\nendobj\n" % (number, body)
        out.append(block)
        at += len(block)
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out.append(b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
               % (len(objects) + 1, table, len(objects) + 1, at))
    return b"".join(out)


# ---------- 程序排版 ----------


def _typeset(items: list[Item], root: Path) -> tuple[bytes, list[dict[str, Any]], list[str]]:
    import pypdfium2 as pdfium

    outputs = [root / f"out{i}.pdf" for i in range(len(items))]
    missing = root / "缺.txt"
    _run("打印", {"root": str(root / "site"), "profile": str(root / "profile"), "missing": str(missing),
                "width": PAPER_INCHES[0], "height": PAPER_INCHES[1], "margin": MARGIN_INCHES,
                "items": [{"page": item.page, "out": str(out)} for item, out in zip(items, outputs)]}, root)
    notes = []
    if missing.is_file() and any(not line.startswith("外部 ") for line in missing.read_text(encoding="utf-8").splitlines()):
        notes.append("书里样式指到的个别装饰图或字体不在书内，用系统的代替了。")
    parts = [out.read_bytes() for out in outputs]
    origins: list[dict[str, Any]] = []
    page = 0
    for item, part in zip(items, parts):
        for index in range(open_pdf_info(part).page_count):
            page += 1
            said = f"{item.origin}的第 {index + 1} 页（程序排的第 {page} 页）" if item.origin else f"程序排的第 {page} 页"
            origins.append({"page": page, "from": said})
    if len(parts) == 1:
        return parts[0], origins, notes
    target = root / "book.pdf"
    with _render_lock:
        book = pdfium.PdfDocument.new()
        try:
            for part in parts:
                piece = pdfium.PdfDocument(part)
                try:
                    book.import_pages(piece)
                finally:
                    piece.close()
            book.save(str(target))
        finally:
            book.close()
    return target.read_bytes(), origins, notes


# ---------- 入口 ----------


def seal(sources: list[tuple[str, bytes]]) -> list[str]:
    """原件内容的记号：两次读到的是不是同一份。"""
    return [hashlib.sha256(data).hexdigest() for _, data in sources]


def choice_words(look: TextLook) -> str:
    """两种读法写给命令行看，和怎样把选的写进命令。"""
    lines = [f"两种读法有 {look.total} 处{'以上' if look.more else ''}不同，先列 {len(look.pieces)} 处："]
    for piece in look.pieces:
        lines += [f"  {ENCODING_NAMES[e]}：{piece.before}【{word}】{piece.after}" for e, word in zip(look.options, piece.readings)]
    return "\n".join([*lines, f"看准以后照样再敲一遍，末尾加上 {' 或者 '.join(f'--编码 {e}' for e in look.options)}"])


def prepare(paths: Sequence[str | os.PathLike[str]] | str | os.PathLike[str], workdir: str | os.PathLike[str], encoding: str = "") -> Prepared:
    """paths：一本书的一个文件，或按页序排好的一组图片。workdir：放临时件的夹（用完即清）。encoding 是读者给 TXT 选定的编码，空串＝没选。

    办不了抛 CannotTake；TXT 两种编码都读得通、说不准的抛 NeedsEncoding，上面的 seal 是这一份原件的记号。"""
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    files = [Path(p) for p in paths]
    if not files:
        raise CannotTake("没有选中任何文件。")
    sources: list[tuple[str, bytes]] = []
    total = 0
    for path in files:
        try:
            total += path.stat().st_size
            if total > MAX_FILE_BYTES:
                raise CannotTake("原件超过 1 GB，请分册后再交来。")
            sources.append((path.name, path.read_bytes()))
        except OSError:
            raise CannotTake(f"读不到文件“{path.name}”：它被移走了、被别的程序占着，或者没有权限。") from None
        if not sources[-1][1]:
            raise CannotTake(f"“{path.name}”是个空文件。")
    Path(workdir).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="intake-", dir=workdir)).resolve()
    try:
        return _prepare(sources, work, encoding)
    except NeedsEncoding as exc:
        exc.seal = seal(sources)  # type: ignore[attr-defined]
        raise
    finally:
        # 排版子进程退出时，WebView2 可能还短暂持有作业夹里的临时件。
        # 只重试这一轮的目录，持续占用时保留现场，不盖过原来的导入结果。
        for delay in (0, 0.05, 0.15, 0.3, 0.5):
            if delay:
                time.sleep(delay)
            try:
                shutil.rmtree(work)
                break
            except FileNotFoundError:
                if not work.exists():
                    break
            except OSError:
                continue
        else:
            shutil.rmtree(work, ignore_errors=True)  # 能删的先删，书的材料不留下；只剩网页组件自己还占着的


def _prepare(sources: list[tuple[str, bytes]], work: Path, encoding: str = "") -> Prepared:
    first, data = sources[0]
    suffix = Path(first).suffix.lower().lstrip(".")
    if encoding and suffix != "txt":
        raise CannotTake("只有 TXT 才要选编码，这一份不用写。")
    name = stem_of(first)
    kinds = [image_kind(d) for _, d in sources]
    if all(kinds):
        return _pictures(sources, kinds, name, work)
    if len(sources) > 1:
        raise CannotTake("一次只能交一本书：一个文件，或者同一本书按页拍扫的一组图片。")
    if data.startswith(b"%PDF") or suffix == "pdf":
        try:
            count = open_pdf_info(data).page_count
        except PdfRenderError as error:
            raise CannotTake(str(error) + "。") from None
        origins = [{"page": n, "from": f"{first} 第 {n} 页"} for n in range(1, count + 1)]
        return Prepared(data, name, "pdf", False, origins, sources, [])
    if suffix == "doc":
        raise CannotTake("旧版 Word 文档（.doc）读不了。请在 Word 里另存为 DOCX 再交来。")
    if suffix in ("docm", "dotm"):
        raise CannotTake("带宏的 Word 文档不收。请在 Word 里另存为不含宏的 .docx（程序从不运行宏）。")
    if suffix not in ("txt", "docx", "epub"):
        raise CannotTake("能接的是 PDF、图片（PNG、JPEG、WebP、TIFF）、TXT、DOCX 和 EPUB。这个文件不在其中，或内容和扩展名对不上。")
    site = work / "site"
    site.mkdir()
    make = {"txt": lambda raw, root: text_items(raw, root, encoding), "docx": docx_items, "epub": epub_items}[suffix]
    try:
        look = look_text(data, encoding) if suffix == "txt" else None
        items, notes = make(data, site)
    except CannotTake:
        raise
    except RecursionError:
        raise CannotTake("文件里的结构嵌套得太深，读不下来。") from None
    except (KeyError, IndexError, ValueError, OSError):
        # 结构不合规矩的文件：宁可整本不收，不交半本
        raise CannotTake(f"这个 {suffix.upper()} 的内部结构不合规矩，读不准。请用原软件打开后另存一份再交来。") from None
    pdf, origins, more = _typeset(items, work)
    notes = ["这种文件本身没有固定页面，页是程序按 A5 纸排的，和你在别的软件里看到的分页不同。"] + notes + more
    return Prepared(pdf, name, suffix, True, origins, sources, notes, *((look.encoding, look.total > 0) if look else ()))


def _pictures(sources: list[tuple[str, bytes]], kinds: list[str], name: str, work: Path) -> Prepared:
    pictures: list[_Picture] = []
    origins: list[dict[str, Any]] = []
    for (file, data), kind in zip(sources, kinds):
        found = [_jpeg(data, file)] if kind == "jpeg" else _decoded(data, kind, file, work)
        if kind == "jpeg" and found[0].width * found[0].height > MAX_IMAGE_PIXELS:
            raise CannotTake(f"图片“{file}”太大了。请缩到八千万像素以内再交来。")
        for index, picture in enumerate(found, start=1):
            pictures.append(picture)
            origins.append({"page": len(pictures), "from": file if len(found) == 1 else f"{file} 第 {index} 帧"})
    notes = [f"共 {len(sources)} 张图片，按 {sources[0][0]} 到 {sources[-1][0]} 的次序排页。"] if len(sources) > 1 else []
    kind = kinds[0] if len(set(kinds)) == 1 else "images"
    return Prepared(images_pdf(pictures), name, kind, False, origins, sources, notes)
