"""成品核对的测试材料：一本手写小书，和照网页的结构约定手工拼出的合格网页。

拼网页的 write_page 只给测试用，是对约定的一份独立读法：一行一行拼，不求省事。
不是产品代码，也不导入产品里生成网页的那一方。
"""

from __future__ import annotations

import json
import re
import shutil
from html import escape
from pathlib import Path

from tests import d_seeded_book as b
from tests.d_seeded_book import blk, seam
from tests.e_web_books import WebBook, open_web_book
from tests.helpers import book_template
from xinyiju.config import PageImageConfig
from xinyiju.page_images import crop_figure

TITLE = "猿与<人> & 其他"
SMALL = PageImageConfig(page_image_long_side_px=60)  # 图出小一点，核对只看是不是同一张

# 照摆进去的样子，段号应当是这样排的（测试里先核一遍）：
# U0001 标题（引注 1）        U0002 正文（注 1、第 1 页的 *、没配上的 7、第 1 页的缺口）
# U0003 图，有说明，第 1 页    U0004 跨第 1、2 页的正文（第 2 页的缺口、第 2 页的 *）
# U0005 原注 1（引注 2）      U0006 原注 2（引注 1）      U0007 原注 *（第 1 页）
# U0008 正文，没译成（注 3、第 2 页的缺口）                U0009 图，没有说明，第 2 页
# U0010 原注 *（第 2 页）     U0011 原注 3    第 3 页没抄出来
# U0012 表                    U0013 正文，没校完，带 <b> 和 &     U0014 原注 9，没有人引用    第 5 页空白
PAGES = {
    "p1": [
        blk("t", "The <b>First</b> Chapter[[注:1]]", "标题"),
        blk("a", "Apes use tools[[注:1]] &c.[[注:*]] and [[注:7]]\nmumbled 【此处识别不清晰】 end."),
        blk("f", "Fig. 1 & a nest", "图", box=[0.1, 0.1, 0.6, 0.4]),
        blk("c", "A long paragraph starts", tail="S001_前"),
        blk("n1", "See note[[注:2]].", "原注", note_no="1"),
        blk("n2", "Compare note[[注:1]].", "原注", note_no="2"),
        blk("s", "Star on page one.", "原注", note_no="*"),
    ],
    "p2": [
        blk("c", "and ends with a 【此处识别不清晰】 word[[注:*]].", head="S001_后"),
        blk("d", "Not <translated>[[注:3]] at all 【此处识别不清晰】."),
        blk("g", "", "图", box=[0.2, 0.5, 0.8, 0.9]),
        blk("s", "Star on page two.", "原注", note_no="*"),
        blk("n3", "Third note.", "原注", note_no="3"),
    ],
    "p4": [
        blk("t", "Name\tAge\nApe\t12", "表"),
        blk("b", "<b>bold</b> & more"),
        blk("n9", "Nobody cites me.", "原注", note_no="9"),
        blk("k", "running head", "略过"),
    ],
}

FIGURE_MODES = {"U0003": "裁图", "U0009": "裁图"}
OLD_U0013 = "〔假译〕<b>细体</b> & 其他"  # 和现在采用的字数一样
TRANSLATIONS = {
    "U0001": "〔假译〕<b>第一</b>章[[注:U0005]]",
    "U0002": "〔假译〕猿会用工具[[注:U0005]] &c.[[注:U0007]]，又见[[注:7]]\n含糊[[缺:G0001]]完。",
    "U0003": "〔假译〕图一 & 巢",
    "U0004": "〔假译〕长段开头，结尾有[[缺:G0002]]一词[[注:U0010]]。",
    "U0005": "〔假译〕见注[[注:U0006]]。",
    "U0006": "〔假译〕参看注[[注:U0005]]。",
    "U0007": "〔假译〕第一页的星。",
    "U0010": "〔假译〕第二页的星。",
    "U0011": "〔假译〕第三条注。",
    "U0012": "〔假译〕名\t岁\n猿\t12",
    "U0013": "〔假译〕<b>粗体</b> & 其他",
    "U0014": "〔假译〕没人引用我。",
}


class SmallBook(b.SeededCase):
    """摆好小书、存好译文。只借 SeededCase 的搭法，不当测试跑。"""

    def runTest(self) -> None:
        """不考什么，只为能单独建出来。"""

    def make(self) -> None:
        self.book(PAGES, [seam("S001", "p1")], failed=("p3",))
        self.run_book()
        self.snapshot = self.snap()
        self.save("U0013", OLD_U0013)
        self.states = {"U0008": {"state": "没译成", "translation_version_id": None},
                       "U0009": {"state": "无文字", "translation_version_id": None}}
        for sid, text in TRANSLATIONS.items():
            self.states[sid] = {"state": "译成", "translation_version_id": self.save(sid, text)}
        self.states["U0013"]["state"] = "没校完"

    @classmethod
    def build(cls, root: Path) -> None:
        """小书、各段状态和一份合格网页（good），关干净放进 root。"""
        maker = cls()
        try:
            maker.setUp()
            maker.make()
            write_page(maker.store, maker.tmp / "good", maker.snapshot, maker.states,
                       title=TITLE, figure_modes=FIGURE_MODES, config=SMALL)
            (maker.tmp / "states.json").write_text(json.dumps(maker.states), encoding="utf-8")
            maker.disp.close()
            maker.fake.close()
            maker.store.prepare_for_backup()
            shutil.copytree(maker.tmp, root, dirs_exist_ok=True)
        finally:
            maker.doCleanups()

    @classmethod
    def open_copy(cls, add_cleanup) -> WebBook:
        """一个进程只搭一次，每次打开一份副本；合格网页在书夹旁边的 good。"""
        return open_web_book(add_cleanup, book_template("成品核对小书", cls.build), dict(FIGURE_MODES), SMALL)

    def save(self, segment_id: str, text: str) -> int:
        return self.store.save_and_adopt_artifact(
            artifact_id=segment_id, artifact_kind="translation",
            content={"segment_id": segment_id, "translation": text, "new_names": []})


# --- 照约定手工拼网页 ---


def write_page(store, folder: Path, snapshot, states, *, title, figure_modes, config) -> None:
    """把一版合格的网页写进 folder。"""
    page_no = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    segs = {s["segment_id"]: s for s in snapshot["segments"]}
    rank = {s["segment_id"]: i for i, s in enumerate(snapshot["segments"], start=1)}
    gap_page = {g["gap_id"]: page_no[g["page_id"]] for g in snapshot["gaps"]}
    notes = [s for s in snapshot["segments"] if s["role"] == "原注"]
    mains = [s for s in snapshot["segments"] if s["role"] != "原注"]
    figures = [s["segment_id"] for s in snapshot["segments"] if s["role"] == "图"]

    # 图片文件
    (folder / "pages").mkdir(parents=True)
    for p in snapshot["pages"]:
        name = f"page-{p['source_page_no']:04d}.png"
        (folder / "pages" / name).write_bytes(store.read_original_bytes(p["page_image_original_id"]))
    figure_src = {}
    for i, sid in enumerate(figures, start=1):
        page = page_no[segs[sid]["figure_page_id"]]
        if figure_modes[sid] == "整页":
            figure_src[sid] = f"pages/page-{page:04d}.png"
            continue
        figure_src[sid] = f"figures/figure-{i:04d}.png"
        (folder / "figures").mkdir(exist_ok=True)
        pdf = store.read_original_bytes(snapshot["original_id"])
        (folder / figure_src[sid]).write_bytes(crop_figure(pdf, page, segs[sid]["figure_box"], config).png_bytes)

    def words(sid):
        """读者不展开就看到的那份文字。"""
        if states[sid]["state"] == "无文字":
            return ""
        if states[sid]["state"] == "没译成":
            return segs[sid]["text"]
        return store.get_artifact_by_version_id(states[sid]["translation_version_id"]).content["translation"]

    def esc(text):
        return escape(text, quote=False).replace("\r", "&#13;")

    def note_words(seg):
        """印刷注号照原样，首尾空白也不去；没有的只写“原注”。"""
        return f"原注 {esc(seg['note_no'])}" if seg["note_no"] else "原注"

    def pages_link(n, text):
        return f'<a class="page-link" href="pages/page-{n:04d}.png">{text}</a>'

    ref_count = 0
    cited = {s["segment_id"]: [] for s in notes}  # 原注 → 引用它的（注号的 id，在哪一段）

    def inline(sid, text, in_place):
        """文字里的记号换成网页写法；in_place 为假是展开的原文。"""
        nonlocal ref_count
        html = ""
        for piece in re.split(r"(\[\[(?:注|缺):[^\[\]]+\]\])", text):
            if piece.startswith("[[缺:"):
                html += f'<a class="gap" href="pages/page-{gap_page[piece[4:-2]]:04d}.png">【此处识别不清晰】</a>'
            elif piece.startswith("[[注:"):
                target = piece[4:-2]
                paired = target in segs
                printed = esc((segs[target]["note_no"] or "注") if paired else target)
                if not in_place:
                    html += f'<sup class="src-ref">{printed}</sup>'
                elif not paired:
                    html += f'<sup class="ref-dead">{printed}</sup>'
                else:
                    ref_count += 1
                    cited[target].append((f"ref-{ref_count}", sid))
                    html += f'<a class="ref" id="ref-{ref_count}" href="#s-{rank[target]}"><sup>{printed}</sup></a>'
            else:
                html += esc(piece)
        return html

    def page_links(seg):
        links = "".join(pages_link(page_no[p], f"看原书第 {page_no[p]} 页") for p in seg["pages"])
        return f'<p class="page-links">{links}</p>\n'

    def text_and_source(seg):
        """标记、就位文字、原文按钮。"""
        sid, state, role = seg["segment_id"], states[seg["segment_id"]]["state"], seg["role"]
        html = '<p class="untranslated">这一段没有译成</p>\n' if state == "没译成" else ""
        text = inline(sid, words(sid), True)
        if role == "标题":
            html += f'<h2 class="text">{text}</h2>\n'
        elif role == "表":
            html += f'<div class="text table">{text}</div>\n'
        else:
            html += f'<div class="text">{text}</div>\n'
        if state == "无文字":
            return html + page_links(seg)
        table = " table" if role == "表" else ""
        html += '<details class="src"><summary>原文</summary>\n'
        html += f'<div class="src-text{table}">{inline(sid, seg["text"], False)}</div>\n'
        return html + page_links(seg) + "</details>\n"

    def head(seg, tag, cls):
        sid = seg["segment_id"]
        return (f'<{tag} class="{cls}" id="s-{rank[sid]}" data-seg="{sid}" data-role="{seg["role"]}"'
                f' data-state="{states[sid]["state"]}">\n')

    def lost_page(n):
        return (f'<section class="lost-page">\n<p class="lost">原书第 {n} 页没有抄出来</p>\n'
                f'<p class="page-links">{pages_link(n, f"看原书第 {n} 页")}</p>\n</section>\n')

    # 正文：没抄出来的页放在第一个首页不早于它的正文段前面
    waiting = [page_no[p] for p in snapshot["pending_pages"]]
    main = '<main class="book" id="text">\n'
    for seg in mains:
        while waiting and page_no[seg["pages"][0]] >= waiting[0]:
            main += lost_page(waiting.pop(0))
        sid = seg["segment_id"]
        if seg["role"] != "图":
            main += head(seg, "section", "seg") + text_and_source(seg) + "</section>\n"
            continue
        main += head(seg, "figure", "seg")
        main += f'<img class="figure" src="{figure_src[sid]}" alt="原书第 {page_no[seg["figure_page_id"]]} 页的图">\n'
        if states[sid]["state"] == "无文字":
            main += page_links(seg)
        else:
            main += "<figcaption>\n" + text_and_source(seg) + "</figcaption>\n"
        main += "</figure>\n"
    for n in waiting:
        main += lost_page(n)
    main += "</main>\n"

    # 书末原注：先把每条的文字拼出来（顺带数清引用），再补“跳回引用处”
    note_bodies = {s["segment_id"]: text_and_source(s) for s in notes}
    notes_html = '<section class="notes">\n<h2>原注</h2>\n' if notes else ""
    for seg in notes:
        sid = seg["segment_id"]
        number = f' <span class="note-no">{esc(seg["note_no"])}</span>' if seg["note_no"] else ""
        notes_html += head(seg, "section", "seg note") + f'<h3 class="note-head">原注{number}</h3>\n' + note_bodies[sid]
        if cited[sid]:
            links = []
            for ref_id, source in cited[sid]:
                where = "正文"
                if segs[source]["role"] == "原注":
                    where = note_words(segs[source])
                links.append(f'<a class="back-link" href="#{ref_id}">{where}</a>')
            notes_html += f'<p class="back">跳回引用处：{"、".join(links)}</p>\n'
        notes_html += "</section>\n"
    notes_html += "</section>\n" if notes else ""

    # 目录
    toc = ""
    for seg in mains:
        if seg["role"] == "标题" and words(seg["segment_id"]):
            text = re.sub(r"\[\[注:[^\[\]]+\]\]", "", words(seg["segment_id"]))
            text = re.sub(r"\[\[缺:[^\[\]]+\]\]", "【此处识别不清晰】", text)
            toc += f'<li><a class="toc-link" href="#s-{rank[seg["segment_id"]]}">{esc(text)}</a>\n</li>\n'
    if toc:
        toc = f'<nav class="toc">\n<h2>目录</h2>\n<ol>\n{toc}</ol>\n</nav>\n'

    # 没有正文的页
    empty = ""
    for page_id, n in page_no.items():
        kind = snapshot["page_progress"][page_id]["page_content_kind"]
        if kind == "空白":
            empty += f'<li>原书第 {n} 页是空白页。{pages_link(n, f"看原书第 {n} 页")}</li>\n'
        if kind == "只有略过内容":
            empty += f'<li>原书第 {n} 页只有略过的内容。{pages_link(n, f"看原书第 {n} 页")}</li>\n'
    if empty:
        empty = f'<section class="empty-pages">\n<h2>没有正文的页</h2>\n<ul>\n{empty}</ul>\n</section>\n'

    # 关于这个中文版
    def ul(items):
        return "<ul>" + "".join(items) + "</ul>" if items else "没有"

    def page_item(n, tail=""):
        return f'<li>{pages_link(n, f"原书第 {n} 页")}{tail}</li>'

    def seg_items(state):
        items = []
        for seg in snapshot["segments"]:
            sid = seg["segment_id"]
            if states[sid]["state"] == state:
                where = "、".join(str(page_no[p]) for p in seg["pages"])
                what = note_words(seg) if seg["role"] == "原注" else seg["role"]
                items.append(f'<li data-seg="{sid}"><a class="seg-link" href="#s-{rank[sid]}">'
                             f'原书第 {where} 页，{what}</a></li>')
        return items

    checked = ("没发现疑问", "有疑问", "复看后仍拿不准")
    unchecked = [page_item(n) for p, n in page_no.items()
                 if snapshot["page_progress"][p]["proofread_state"] not in checked]
    for border in snapshot["unchecked_boundaries"]:
        left, right = border.split("_")
        unchecked.append(f"<li>原书第 {page_no[left]} 页和第 {page_no[right]} 页之间的接缝</li>")
    gaps_on = {n: sum(g["page_id"] == p for g in snapshot["gaps"]) for p, n in page_no.items()}
    unclear = [page_item(n, f"，{count} 处") for n, count in gaps_on.items() if count]
    kinds = [snapshot["page_progress"][p]["page_content_kind"] for p in page_no]
    about = '<section class="about" id="about">\n<h2>关于这个中文版</h2>\n<dl>\n'
    for item, name, value in (
        ("书名和作者", "书名和作者", esc(f"中文书名《{title}》，开书时写的，没有另外定名；原书名没有认出来；作者没有认出来")),
        ("版次", "版次", "完整的一版。第几版写在文件夹或者文件的名字里"),
        ("原件", "原件", f"共 {len(page_no)} 页"),
        ("没译成", "没译成的段", ul(seg_items("没译成"))),
        ("没抄出来", "没抄出来的页", ul([page_item(page_no[p]) for p in snapshot["pending_pages"]])),
        ("没对校", "没对校的页和接缝", ul(unchecked)),
        ("没校完", "没校完的段", ul(seg_items("没校完"))),
        ("看不清", "看不清的地方", f"<p>共 {len(snapshot['gaps'])} 处</p>{ul(unclear)}" if unclear else "没有"),
        ("空白和略过", "空白页和略过的内容",
         f"空白页 {kinds.count('空白')} 页；只有略过内容的页 {kinds.count('只有略过内容')} 页；"
         f"略过的内容 {len(snapshot['skipped_blocks'])} 处"),
        ("没做的", "AI 翻译声明", "本书由 AI 翻译，建议联网查证。办的时候没有做通读，没有 AI 注，没有导读"),
    ):
        about += f'<dt>{name}</dt>\n<dd data-item="{item}">{value}</dd>\n'
    about += "</dl>\n</section>\n"

    index = "".join(f'<li><a href="pages/page-{n:04d}.png">第 {n} 页</a></li>\n' for n in page_no.values())
    html = (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n<style>\n[hidden]{{display:none!important}}\n</style>\n</head>\n<body>\n"
        f'<header class="front">\n<h1>{esc(title)}</h1>\n<p class="notice">本书由 AI 翻译，建议联网查证</p>\n'
        '<p class="ways"><a href="#text">直接读正文</a><a href="#about">关于这个中文版</a></p>\n</header>\n'
        + toc + main + notes_html + empty + about +
        '<div class="note-panel" role="dialog" aria-label="原注" hidden></div>\n'
        '<div class="viewer" role="dialog" aria-modal="true" aria-label="原书页" hidden>\n'
        '<div class="viewer-bar">\n<span class="viewer-title"></span>\n'
        '<button type="button" class="viewer-prev">上一页</button>\n'
        '<button type="button" class="viewer-next">下一页</button>\n'
        '<button type="button" class="viewer-close">关闭</button>\n</div>\n'
        f'<div class="viewer-body"></div>\n<ol class="page-index" hidden>\n{index}</ol>\n</div>\n'
        "<script>\nvar opened = 0 && 1;\n</script>\n</body>\n</html>\n"
    )
    (folder / "index.html").write_bytes(html.encode("utf-8"))
