"""手写小底本（9 页、18 段）：现造 PDF，直接摆照录结果和骑缝，其后走产品自己的调度办到交底本。

别的测试这样拿，开的是模板的一份副本，结束时自动关掉、删掉：

    from tests.e_seeded_book import open_small_book
    store, fake, disp = open_small_book(self)

书里没有接续观察和照录的派工单，接着办时不要再调 read_book 或 ReadDriver.plan，否则会补派这两步。
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import Any

from tests import d_book_scripts as scripts
from tests.d_seeded_book import blk, keep_all
from tests.helpers import book_template, make_temp_dir, rmtree_safe
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_flow import ORIGINAL_ID, ReadDriver
from xinyiju.models import NOTE_MARKER_RE
from xinyiju.page_images import build_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

# 页号 → 照录块。None 是没抄出来，空列表是空白页；页数由这里推出，页号须是 p1 起的连号。
SMALL_PAGES: dict[str, list[dict[str, Any]] | None] = {
    "p1": None,
    "p2": [
        blk("b1", "THE RIVER BOOK", "略过", pos="页顶"),
        blk("b2", "Of the River", "标题"),
        blk("b3", "The river runs east."),
        blk("b4", "The bank is high."),
        blk("b5", "Both lines concern the water.", belongs=("b3", "b4")),
    ],
    "p3": [
        blk("b1", "The prices were these."),
        blk("b2", "Corn\t2\nRye\t3", "表", belongs=("b1",)),
        blk("b3", "He wrote <b>north</b> & left."),
        blk("b4", "The old road", tail="S001_前"),
    ],
    "p4": [
        blk("b1", "turns south [[注:a]] by the mill.", head="S001_后"),
        blk("b2", "The mill is old [[注:a]]."),
        blk("b3", "Built in spring.", "原注", note_no="a"),
    ],
    "p5": [],
    "p6": [
        blk("b1", "The ford is deep [[注:7]]."),
        blk("b2", "", "图", box=[0.10, 0.20, 0.40, 0.40]),
        blk("b3", "The ferry is slow."),
        blk("b4", "A view of the ferry.", "图", belongs=("b3",), box=[0.50, 0.55, 0.90, 0.80]),
        blk("b5", "Some tell it otherwise.", "原注", note_no="b"),
    ],
    "p7": None,
    "p8": None,
    "p9": [
        blk("b1", "The inn stands here."),
        blk("b2", "Compare the next note [[注:†]].", "原注", note_no="*"),
        blk("b3", "Compare the former note [[注:*]].", "原注", note_no="†"),
    ],
}


def seam(seam_id: str, prev: str, *, role: str = "正文", join_mode: str = "加一个空格接") -> dict[str, Any]:
    """prev 页与下一页之间的一道骑缝，下一页由页号推出。"""
    nxt = f"p{int(prev[1:]) + 1}"
    return {
        "seam_id": seam_id, "boundary_id": f"{prev}_{nxt}", "prev_page_id": prev, "next_page_id": nxt,
        "prev_pos": "页底", "prev_role": role, "prev_tail": "前", "next_pos": "页顶",
        "next_role": role, "next_head": "后", "join_mode": join_mode,
    }


SMALL_SEAMS = (seam("S001", "p3"),)

# --- 现造 PDF ---

_WIDTH, _HEIGHT = 600, 800
_UNREAD_LINE = "This page was printed but never copied out."


def _text(x: float, top: float, size: int, words: str) -> bytes:
    """在离页顶 top（占页高的比例）处写一行字。"""
    raw = words.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"BT /F1 %d Tf %.2f %.2f Td (%s) Tj ET\n" % (size, x * _WIDTH, (1 - top) * _HEIGHT, raw)


def _figure(box: list[float], cross: bool) -> bytes:
    """方框里画一条对角线，或者画十字。框从页顶量起，PDF 从页底量起。"""
    left, right = box[0] * _WIDTH, box[2] * _WIDTH
    top, bottom = (1 - box[1]) * _HEIGHT, (1 - box[3]) * _HEIGHT
    mid_x, mid_y = (left + right) / 2, (top + bottom) / 2
    lines = [(left, mid_y, right, mid_y), (mid_x, bottom, mid_x, top)] if cross else [(left, bottom, right, top)]
    out = b"3 w %.2f %.2f %.2f %.2f re S\n" % (left, bottom, right - left, top - bottom)
    return out + b"".join(b"%.2f %.2f m %.2f %.2f l S\n" % line for line in lines)


def _page_content(page_no: int, blocks: list[dict[str, Any]] | None) -> bytes:
    if blocks == []:
        return b""
    out = _text(0.1, 0.07, 28, f"PAGE {page_no}")
    if blocks is None:
        return out + _text(0.1, 0.14, 14, _UNREAD_LINE)
    top, figures = 0.14, 0
    for block in blocks:
        if block["role"] == "图":
            out += _figure(block["box"], cross=figures % 2 == 1)
            figures += 1
            top = block["box"][3] + 0.06
        words = NOTE_MARKER_RE.sub(r"(\1)", block["text"])
        if block["note_no"]:
            words = f"{block['note_no']} {words}"
        for line in words.split("\n") if words else ():
            for column, cell in enumerate(line.split("\t")):
                out += _text(0.1 + 0.2 * column, top, 14, cell)
            top += 0.05
    return out


def make_pdf(pages: dict[str, list[dict[str, Any]] | None] = SMALL_PAGES) -> bytes:
    """照照录数据拼一份有真画面的 PDF；不写时间和随机号，同一输入每次字节相同。"""
    count = len(pages)
    kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, count),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for i, blocks in enumerate(pages.values()):
        content = _page_content(i + 1, blocks)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R >> >> >>" % (_WIDTH, _HEIGHT, 5 + 2 * i))
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + (b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                  % (len(objects) + 1, table, len(objects) + 1, len(out)))


# --- 搭书 ---


def build_small_book(book_dir: Path, pages=SMALL_PAGES, seams=SMALL_SEAMS) -> None:
    """在 book_dir 建书，办到交底本后关好，整夹可以直接复制。页图由产品自己出，不挂替身。"""
    store = BookStore.create_book(
        book_dir, book_id="small", title="小底本", selected_connector_name="fake_main",
        selected_model="fake-m1", budget_limit_micros=10_000_000,
    )
    try:
        build_page_images(store, original_id=ORIGINAL_ID, pdf_bytes=make_pdf(pages), filename="book.pdf")
        _seed_reading(store, pages, seams)
        fake, disp = scripts.open_dispatcher(store)
        try:
            _run_to_draft(store, fake, disp)
        finally:
            disp.close()
            fake.close()
        store.prepare_for_backup()  # 日志没合并干净会报错，不会留下半份模板
    finally:
        store.close()


def _seed_reading(store: BookStore, pages, seams) -> None:
    """摆照录成果、骑缝和页界情况；没抄出来的页不存照录成果。"""
    for pid, blocks in pages.items():
        if blocks is not None:
            store.save_and_adopt_artifact(artifact_id=pid, artifact_kind="transcribe", content={
                "blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []})
    for content in seams:
        store.save_program_artifact(artifact_kind="seam", artifact_id=content["seam_id"], content=content)
    page_ids = list(pages)
    for prev, nxt in zip(page_ids, page_ids[1:]):
        bid = f"{prev}_{nxt}"
        ids = [s["seam_id"] for s in seams if s["boundary_id"] == bid]
        store.save_program_artifact(artifact_kind="boundary_status", artifact_id=bid, content={
            "boundary_id": bid, "prev_page_id": prev, "next_page_id": nxt,
            "state": "observed_with_seams" if ids else "observed_no_seams", "seam_ids": ids})


def _run_to_draft(store: BookStore, fake, disp, *, rounds: int = 20) -> None:
    """缺省回件：复看一律维持，对校没疑问。"""
    driver, runner = ReadDriver(store, disp), BookRunner(disp)
    for _ in range(rounds):
        actions = driver.plan_draft()
        if not actions:
            read_snapshot(store)  # 没交出底本会报错
            return
        driver.dispatch(actions)
        for kind, page in actions:
            if kind.startswith("review"):
                order_id = f"rv{kind[-2:]}_{page}"
                fake.enqueue(scripts.step(order_id, keep_all(disp.get_work_order(order_id)["target_units"])))
            else:
                fake.enqueue(*scripts.proofread(f"{'pf' if kind == 'proofread' else 'rc'}_{page}"))
        runner.run_until_idle()
    raise AssertionError("调度没有收敛")


# --- 模板：一个进程只搭一次 ---


def small_book_template() -> Path:
    """办到交底本、已经关好的书目录，进程结束时删掉。只供复制，不要直接打开。"""
    return book_template("手写小底本", lambda root: build_small_book(root / "book")) / "book"


def copy_small_book(book_dir: Path) -> Path:
    """把模板复制到 book_dir（须还不存在），不打开。"""
    return Path(shutil.copytree(small_book_template(), book_dir))


def open_small_book(case: unittest.TestCase, **config):
    """交回 (store, fake, disp)，书目录是 store.book_dir；config 传给 FoundationConfig，如 batch_size=4。

    假连接是新开的空账，收件数从 0 数起，读页那几次不在里面；书库里的派工单、花费仍含读页那几次。
    """
    root = make_temp_dir("esmall_")
    case.addCleanup(rmtree_safe, root)
    store = BookStore.open_book(copy_small_book(root / "book"))
    case.addCleanup(store.close)
    fake, disp = scripts.open_dispatcher(store, **config)
    case.addCleanup(fake.close)
    case.addCleanup(disp.close)
    return store, fake, disp
