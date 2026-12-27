"""摆两本带底本和译文的书，供网页测试用：五页样书，和装满少见情形的小书。

译文都是手写的假译文，只用来看版面，不评译得对不对。书一个进程各搭一次，每次打开的是一份副本。
"""

from __future__ import annotations

import json
import shutil
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from tests import d_book_scripts as scripts
from tests.d_seeded_book import SeededCase, blk
from tests.helpers import book_template, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju import contents
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_flow import read_book
from xinyiju.page_images import build_page_images
from xinyiju.storage import BookStore

AddCleanup = Callable[..., Any]  # 测试类的 addClassCleanup，或一条测试的 addCleanup


@dataclass
class WebBook:
    """build_web 要的全部输入。"""

    store: BookStore
    snapshot: dict[str, Any]
    states: dict[str, dict[str, Any]]
    figure_modes: dict[str, str]
    title: str
    page_config: PageImageConfig
    outline: list[dict[str, Any]]  # 照产品那样排好的目录和卷首题名区
    front: dict[str, Any]

    def laid(self, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        """交给 build_web 的目录和题名区；改过底本的，目录里只留还在的段。"""
        kept = {s["segment_id"] for s in (snapshot or self.snapshot)["segments"]}
        return {"outline": [row for row in self.outline if row["segment_id"] in kept], "front": self.front}


def open_web_book(add_cleanup: AddCleanup, template: Path, figure_modes: dict[str, str],
                  config: PageImageConfig) -> WebBook:
    """开模板（book 书夹和 states.json）的一份副本；底本和状态都从副本里现读，改了碰不到别的测试。"""
    tmp = make_temp_dir("eweb_")
    add_cleanup(rmtree_safe, tmp)
    shutil.copytree(template, tmp, dirs_exist_ok=True)
    store = BookStore.open_book(tmp / "book")
    add_cleanup(store.close)
    states = json.loads((tmp / "states.json").read_text(encoding="utf-8"))
    snapshot, title = read_snapshot(store), store.get_book_meta()["title"]
    return WebBook(store, snapshot, states, figure_modes, title, config,
                   contents.rows_of(store, snapshot, states, frozenset(), title), contents.front(store))


# --- 五页书 ---

FIVE_PAGE_TRANSLATIONS: dict[str, str] = {
    "U0001": "〔假译〕别人出于对国家的同情，替我缴了那笔税，那不过是把他们自己已经做过的事再做一遍，助长的不公比国家要求的还多。"
             "如果他们是错看了被征税者的利益，想保住他的财产，或者免得他坐牢，那是因为他们没有想清楚，自己的私情妨害了公益。",
    "U0002": "〔假译〕这就是我眼下的立场。不过遇到这种事，人再小心也不为过，免得固执己见，或者太在乎别人的看法。让他只做分内的事、眼前的事。",
    "U0003": "〔假译〕我有时想，这些人本意是好的，只是不明白；要是知道该怎么做，他们会做得更好。何必让邻人为难，逼他们违心地对待你？"
             "可我又想，这不成其为我也照做的理由。你并不顽抗寒冷和饥饿、风和浪，你安静地顺从了千百种这样的必然。"
             "可是我把这股力量看作不全是蛮力，也有一部分是人的力量，就看出申诉是可能的。我可以有所成效地抵抗它，"
             "却不能指望像俄耳甫斯那样，改变岩石、树木和野兽的本性。",
    "U0004": "〔假译〕我不想和任何人、任何国家争吵，不想咬文嚼字，也不想自命比邻人高明。我倒是在找一个借口，好遵从这片土地的法律。"
             "从低一点的地方看，宪法虽有种种毛病，还是很好的；从更高的地方看，谁又说得清它们是什么呢？",
    "U0005": "〔假译〕不过政府和我关系不大，我会尽量少去想它。就算在这个世界上，我活在政府之下的时刻也不多。",
    "U0006": "〔假译〕我知道大多数人想的和我不同；但那些以研究这类题目为业的人，也同样不能让我满意。政治家和立法者完全站在制度里面，",
    "U0007": "〔假译〕红海的航行。在萨那和马里卜的集市，在阿曼和亚丁的港口，古来什人的骆驼驮着贵重的香料；"
             "这桩有利的交换让麦加的街道富足起来，她最高贵的儿子们既爱武艺，也做买卖。[[注:U0009]]",
    "U0008": "〔假译〕阿拉伯人长久的独立，一向受外人和本地人称颂；论辩的技艺把这件特别的事说成预言和奇迹。[[注:U0010]]"
             "也有几处例外：也门王国先后被阿比西尼亚人、波斯人、埃及的苏丹们[[注:U0011]]和土耳其人[[注:U0012]]征服；"
             "罗马的阿拉伯行省[[注:U0013]]也包括了以实玛利和他的儿子们搭帐篷的那片旷野。"
             "土耳其人如今的君主[[注:U0015]]也许还有一点管辖的影子。早在穆罕默德以前许多代，[[注:U0016]]他们的邻人就领教过他们的勇猛。"
             "他们上阵时，前面是取胜的希望，后面是退路的保证。他们的",
    "U0009": "〔假译〕说来奇怪[[缺:G0001]]，无数部族里，一半做买卖，一半做强盗（普林尼《自然史》vi. 32）。"
             "见塞尔《古兰经》第 cvi 章，第 50 页[[缺:G0002]]。另见波科克、戴尔贝洛、普里多、加尼耶各书。",
    "U0010": "〔假译〕一位无名的博士用阿拉伯人的独立，郑重证明了基督教的真实。"
             "批评者除了事实上的例外，还可以争论经文的意思、适用的范围和谱系的根据。[[注:U0014]]",
    "U0011": "〔假译〕公元 1173 年，它被大萨拉丁的一个兄弟征服，他建立了库尔德人或阿[[缺:G0003]]布王朝（德经《匈奴史》卷一，第 425 页）。",
    "U0012": "〔假译〕由苏莱曼一世的副将（公元 153[[缺:G0004]] 年）和塞利姆二世（1568 年）所为。见坎特米尔《奥斯曼帝国史》。"
             "驻萨那的帕夏统领二十一位贝伊，可是从来没有税款交到朝廷，土耳其人在 1630 年前后被赶走。",
    "U0013": "〔假译〕罗马行省名为阿拉伯和第三巴勒斯坦，主要城市是布斯拉和佩特拉，两城从 105 年起纪年。"
             "佩特拉是纳巴泰人的都城，他们的名字来自以实玛利的长子（《创世记》xxv. 12，&c.）。[[注:U0017]]"
             "查士丁尼放弃了艾拉以南十天路程的棕榈地；罗马人在一个叫（[[缺:G0005]] κώμη，即白村）的地方设了百夫长和关卡。",
    "U0014": "〔假译〕见第 xlvi 章注 3。三点里，后一点大概最没有争议。——M.",
    "U0015": "〔假译〕尼布尔《阿拉伯记述》对土耳其人在阿拉伯的统治，说得最新，也最可信。[[注:U0018]]",
    "U0016": "〔假译〕西西里的狄奥多罗斯清楚写出了纳巴泰阿拉伯人的自由，他们抵抗过安提柯和他儿子的军队。",
    "U0017": "〔假译〕关于佩特拉的遗迹，见厄比和曼格尔斯两位先生，以及莱昂·德·拉博德的游记。——M.",
    "U0018": "〔假译〕尼布尔的书，虽然后来的旅行者很多，仍站得住脚，是讲阿拉伯的经典。——M.",
    "U0019": "〔假译〕任凭他们怎样使劲，还是朝它嘴边去，他们只好又松手，不然就要被狠狠咬上。它又开始往树上爬，为了省事，我一枪打穿了它的心脏。",
    "U0020": "〔假译〕五月二日，我又在一棵很高的树上发现一只，那时手边只有一支 80 口径的小枪。我还是开了枪，它看见我，"
             "就用咳嗽似的怪声吼叫起来，像是大怒，用手折断树枝往下扔，随后很快从树顶上走了。我不想去追，那里是沼泽，有些地方很危险。",
    "U0021": "〔假译〕雌性猩猩。（据照片绘制。）",
    "U0022": "〔假译〕五月十二日我又发现一只，举动很相像，愤怒地吼叫，往下扔树枝。我朝它开了五枪，它死在树顶上，"
             "卡在树杈里，看样子掉不下来。我就回家去，幸好找到几个达雅克人，他们跟我回来，爬上树去取它。这是",
}


def _build_five_pages(root: Path) -> None:
    """五页 PDF 从头办到交底本（没有更强型号的那条路），再存进各段译文；全部译成。"""
    store = BookStore.create_book(
        root / "book", book_id="b", title="五页样书", selected_connector_name="fake_main",
        selected_model="fake-m1", budget_limit_micros=10_000_000,
    )
    building = unittest.TestCase()  # 只借它挂、摘补丁和关连接，摆完就摘
    building.addCleanup(store.close)
    try:
        cache_page_rendering(building)
        fake, disp = scripts.open_dispatcher(store)
        building.addCleanup(fake.close)
        building.addCleanup(disp.close)
        fake.enqueue(*scripts.happy_steps(False))
        read_book(store, disp, pdf_bytes=scripts.PDF.read_bytes(), filename="薄线_五页.pdf")
    finally:
        building.doCleanups()
    _settle(root, FIVE_PAGE_TRANSLATIONS, {})


def five_page_book(add_cleanup: AddCleanup) -> WebBook:
    return open_web_book(add_cleanup, book_template("网页五页书", _build_five_pages), {"U0021": "裁图"},
                         DEFAULT_PAGE_IMAGE_CONFIG)


# --- 小书 ---

# 第 1、3、4、10 页没抄出来，第 7 页空白，第 8 页只有略过的内容，第 9 页只有一张没说明的图
SMALL_BOOK_CONFIG = PageImageConfig(page_image_long_side_px=600)  # 出图快些，清晰度够看
SMALL_BOOK_FAILED = ("p1", "p3", "p4", "p10")
SMALL_BOOK_UNTRANSLATED = "U0014"
SMALL_BOOK_UNPROOFED = "U0013"
SMALL_BOOK_PAGES: dict[str, list[dict[str, Any]]] = {
    "p2": [
        blk("b1", "Chapter One[[注:*]]", "标题"),
        blk("b2", "Salt & <b>bread</b>, &c.[[注:1]] The sailors[[注:7]] kept both."),
        blk("b3", "They kept them dry,[[注:1]] always."),
        blk("b4", "On the title.", "原注", note_no="*"),
        blk("b5", "Salt first; see also [[注:2]].", "原注", note_no="1"),
        blk("b6", "Bread second; compare [[注:1]].", "原注", note_no="2"),
        blk("b7", "Nobody points here.", "原注", note_no="9"),
    ],
    "p5": [
        blk("b1", "Item\tPrice\nSalt\t2 & up", "表"),
        blk("b2", "The harbour at dawn.", "图", box=[0.2, 0.3, 0.8, 0.6]),
        blk("b3", "The ship was called 【此处识别不清晰】 by her crew."),
        blk("b4", "She sailed in the month of", tail="S001_前"),
    ],
    "p6": [
        blk("b1", "【此处识别不清晰】, and came back in June.", head="S001_后"),
        blk("b2", "The mate wrote it all down."),
        blk("b3", "Nobody read his <book>[[注:†]] afterwards."),
        blk("b4", "A plain note.", "原注", note_no="†"),
    ],
    "p7": [],
    "p8": [blk("b1", "THE END OF PART ONE", "略过"), blk("b2", "8", "略过")],
    "p9": [blk("b1", "", "图", box=[0.1, 0.1, 0.5, 0.5])],
}
SMALL_BOOK_TRANSLATIONS: dict[str, str] = {
    "U0001": "〔假译〕第一章[[注:U0004]]",
    "U0002": "〔假译〕盐 & <b>面包</b>，&c.[[注:U0005]] 水手们[[注:7]]两样都留着。",
    "U0003": "〔假译〕他们总是[[注:U0005]]把它们放在干处。",
    "U0004": "〔假译〕注的是标题。",
    "U0005": "〔假译〕先说盐；另见[[注:U0006]]。",
    "U0006": "〔假译〕再说面包；比较[[注:U0005]]。",
    "U0007": "〔假译〕没有人指到这里。",
    "U0008": "〔假译〕品名\t价钱\n盐\t2 & 以上",
    "U0009": "〔假译〕黎明的港口。",
    "U0010": "〔假译〕船员们管这条船叫[[缺:G0001]]。",
    "U0011": "〔假译〕她出海是在[[缺:G0002]]月，六月才回来。",
    "U0012": "〔假译〕大副全都记了下来。",
    "U0013": "〔假译〕没有人读过他的 <书>[[注:U0014]]。",
    "U0014": "〔假译〕这一条旧译不该在网页上出现。",
}


def _small_pdf(page_count: int) -> bytes:
    """现造的 PDF：每页写着第几页，中间一块颜色各不相同。"""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for n in range(1, page_count + 1):
        draw = (f"{n / page_count:.2f} 0.5 {1 - n / page_count:.2f} rg 80 140 240 120 re f "
                f"0 g BT /F1 28 Tf 140 340 Td (Page {n}) Tj ET").encode("ascii")
        kids.append(f"{len(objects) + 1} 0 R")
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] /Resources << /Font << /F1 3 0 R >> >> "
                       b"/Contents %d 0 R >>" % (len(objects) + 2))
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(draw), draw))
    objects[1] = f"<< /Type /Pages /Count {page_count} /Kids [{' '.join(kids)}] >>".encode("ascii")
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    table = b"".join(b"%010d 00000 n \n" % x for x in offsets)
    return out + (b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                  % (len(objects) + 1, table, len(objects) + 1, len(out)))


class _SmallBookMaker(SeededCase):
    """借 SeededCase 走照录以后的步骤；页数、原件和页图换成小书自己的。"""

    def make(self, folder: Path) -> None:
        store = self.store = BookStore.create_book(
            folder, book_id="b", title="小书", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        self.addCleanup(store.close)
        manifest = build_page_images(store, original_id="orig_pdf", pdf_bytes=_small_pdf(10), filename="small.pdf",
                                     config=SMALL_BOOK_CONFIG)
        pages = [p["page_id"] for p in manifest["pages"]]
        for pid in pages:
            if pid not in SMALL_BOOK_FAILED:
                blocks = SMALL_BOOK_PAGES[pid]
                store.save_and_adopt_artifact(artifact_id=pid, artifact_kind="transcribe", content={
                    "blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []})
        store.save_program_artifact(artifact_kind="seam", artifact_id="S001", content={
            "seam_id": "S001", "boundary_id": "p5_p6", "prev_page_id": "p5", "next_page_id": "p6",
            "prev_pos": "页底", "prev_role": "正文", "prev_tail": "前", "next_pos": "页顶",
            "next_role": "正文", "next_head": "后", "join_mode": "加一个空格接"})
        for prev, nxt in zip(pages, pages[1:]):
            seams = ["S001"] if prev == "p5" else []
            store.save_program_artifact(artifact_kind="boundary_status", artifact_id=f"{prev}_{nxt}", content={
                "boundary_id": f"{prev}_{nxt}", "prev_page_id": prev, "next_page_id": nxt,
                "state": "observed_with_seams" if seams else "observed_no_seams", "seam_ids": seams})
        self.fake, self.disp = scripts.open_dispatcher(store)
        self.addCleanup(self.fake.close)
        self.addCleanup(self.disp.close)
        self.run_book({"pf_p6": ["not json", "not json"]})  # 第 6 页没对校成


def _build_small_book(root: Path) -> None:
    maker = _SmallBookMaker()
    try:
        maker.setUp()
        maker.make(root / "book")
    finally:
        maker.doCleanups()
    _settle(root, SMALL_BOOK_TRANSLATIONS, {SMALL_BOOK_UNPROOFED: "没校完", SMALL_BOOK_UNTRANSLATED: "没译成"})


def small_book(add_cleanup: AddCleanup) -> WebBook:
    """十页小书。U0013 没校完；U0014 没译成，库里留着一版旧译。"""
    return open_web_book(add_cleanup, book_template("网页小书", _build_small_book),
                         {"U0009": "裁图", "U0015": "裁图"}, SMALL_BOOK_CONFIG)


# --- 共用 ---


def save_translation(store: BookStore, segment_id: str, text: str) -> int:
    """存一版译文并采用，交回版本号。"""
    return store.save_and_adopt_artifact(
        artifact_id=segment_id, artifact_kind="translation",
        content={"segment_id": segment_id, "translation": text, "new_names": []},
    )


def _settle(root: Path, translations: dict[str, str], special: dict[str, str]) -> None:
    """存进各段译文，写下各段状态，把书关干净。"""
    store = BookStore.open_book(root / "book")
    try:
        states = {}
        for segment in read_snapshot(store)["segments"]:
            sid = segment["segment_id"]
            if not segment["text"]:
                states[sid] = {"state": "无文字", "translation_version_id": None}
                continue
            version_id = save_translation(store, sid, translations[sid])
            state = special.get(sid, "译成")
            states[sid] = {"state": state, "translation_version_id": None if state == "没译成" else version_id}
        (root / "states.json").write_text(json.dumps(states), encoding="utf-8")
        store.prepare_for_backup()
    finally:
        store.close()
