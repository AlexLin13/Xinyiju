"""拼一版网页。只核生成这一方该保证的，读写好的文件字节，不看程序内部。"""

from __future__ import annotations

import copy
import re
import unittest
from html.parser import HTMLParser
from types import SimpleNamespace

from tests import e_web_books as books
from tests.helpers import cache_page_rendering
from xinyiju.e_web import WebBuildError, build_web
from xinyiju.page_images import crop_figure
from xinyiju.registry import is_safe_web_path

GAP = "【此处识别不清晰】"
VOID = ("meta", "img")


class Node:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children: list = []

    def __getitem__(self, name):
        return self.attrs[name]

    @property
    def kids(self):
        return [c for c in self.children if isinstance(c, Node)]

    @property
    def css(self):
        return (self.attrs.get("class") or "").split()

    @property
    def text(self):
        return "".join(c if isinstance(c, str) else c.text for c in self.children)

    def walk(self):
        yield self
        for kid in self.kids:
            yield from kid.walk()

    def all(self, css=None, tag=None):
        return [n for n in self.walk() if (css is None or css in n.css) and (tag is None or n.tag == tag)]

    def one(self, css=None, tag=None):
        found = self.all(css, tag)
        assert len(found) == 1, f"{css or tag} 有 {len(found)} 个"
        return found[0]


class Tree(HTMLParser):
    """标签没配平就报错。"""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self.root = self.at = Node("")
        self.feed(source)
        self.close()
        assert self.at is self.root, f"没关上：{self.at.tag}"

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_endtag(self, tag):
        assert self.at.tag == tag, f"关的是 {tag}，开着的是 {self.at.tag}"
        self.at = self.at.parent

    def handle_data(self, data):
        self.at.children.append(data)

    def handle_comment(self, data):
        raise AssertionError("不该有注释")


def build(book, **changes):
    args = {"snapshot": book.snapshot, "states": book.states, "figure_modes": book.figure_modes, "title": book.title}
    args.update(changes)
    args = {**book.laid(args["snapshot"]), **args}
    return build_web(book.store, args.pop("snapshot"), args.pop("states"), page_config=book.page_config, **args)


def page_of(files) -> Node:
    return Tree(files["index.html"].decode("utf-8")).root


def segments_of(root) -> dict[str, Node]:
    """段号 → 段外框；一段出现两次算错。"""
    found = root.all("seg")
    out = {n["data-seg"]: n for n in found}
    assert len(out) == len(found)
    return out


def printed(book, text: str) -> str:
    """把记号换成印刷写法以后的纯文字。"""
    numbers = {s["segment_id"]: s["note_no"] for s in book.snapshot["segments"]}
    text = re.sub(r"\[\[注:([^\]]+)\]\]", lambda m: numbers.get(m.group(1), m.group(1)), text)
    return re.sub(r"\[\[缺:[^\]]+\]\]", GAP, text)


def hrefs(nodes):
    return [n["href"] for n in nodes]


def page(n: int) -> str:
    return f"pages/page-{n:04d}.png"


class WebCase(unittest.TestCase):
    make = None  # 子类写明摆哪一本书

    @classmethod
    def setUpClass(cls) -> None:
        cache_page_rendering(SimpleNamespace(addCleanup=cls.addClassCleanup))
        cls.book = cls.make(cls.addClassCleanup)
        cls.files = build(cls.book)
        cls.html = cls.files["index.html"].decode("utf-8")
        cls.root = page_of(cls.files)
        cls.segs = segments_of(cls.root)

    def with_state(self, segment_id, state, version_id=None):
        states = copy.deepcopy(self.book.states)
        states[segment_id] = {"state": state, "translation_version_id": version_id}
        return states

    def target(self, link) -> Node:
        found = [n for n in self.root.walk() if n.attrs.get("id") == link["href"][1:]]
        self.assertEqual(len(found), 1, link["href"])
        return found[0]

    def frame(self, node) -> str:
        while "seg" not in node.css:
            node = node.parent
        return node["data-seg"]

    def ref_targets(self, segment_id):
        return [(a.text, self.target(a)["data-seg"]) for a in self.segs[segment_id].one("text").all("ref")]

    def back_sources(self, segment_id):
        """跳回的每一处：写的什么字、落在哪一段；落到的那个注号还得指着这条注。"""
        out = []
        for link in self.segs[segment_id].all("back-link"):
            ref = self.target(link)
            self.assertEqual(self.target(ref)["data-seg"], segment_id)
            out.append((link.text, self.frame(ref)))
        return out


class Common:
    """两本书都要过的。"""

    def test_files_are_the_listed_ones_and_page_images_are_the_stored_bytes(self) -> None:
        wanted = {"index.html"} | {page(p["source_page_no"]) for p in self.book.snapshot["pages"]}
        wanted |= {f"figures/figure-{i:04d}.png" for i in range(1, len(self.book.figure_modes) + 1)}
        self.assertEqual(set(self.files), wanted)
        self.assertTrue(all(map(is_safe_web_path, self.files)))
        for p in self.book.snapshot["pages"]:
            self.assertEqual(self.files[page(p["source_page_no"])],
                             self.book.store.read_original_bytes(p["page_image_original_id"]))
        pdf = self.book.store.read_original_bytes(self.book.snapshot["original_id"])
        figures = [s for s in self.book.snapshot["segments"] if s["role"] == "图"]
        for i, s in enumerate(figures, start=1):
            crop = crop_figure(pdf, int(s["figure_page_id"][1:]), s["figure_box"], self.book.page_config)
            self.assertEqual(self.files[f"figures/figure-{i:04d}.png"], crop.png_bytes)
            self.assertEqual(self.segs[s["segment_id"]].one(tag="img")["src"], f"figures/figure-{i:04d}.png")

    def test_every_segment_once_with_role_state_text_source_and_pages(self) -> None:
        segments = self.book.snapshot["segments"]
        main, notes = self.root.one("book"), self.root.one("notes")
        self.assertEqual([n["data-seg"] for n in main.kids if "seg" in n.css],
                         [s["segment_id"] for s in segments if s["role"] != "原注"])
        self.assertEqual([n["data-seg"] for n in notes.kids[1:]],
                         [s["segment_id"] for s in segments if s["role"] == "原注"])
        for s in segments:
            sid, node, item = s["segment_id"], self.segs[s["segment_id"]], self.book.states[s["segment_id"]]
            with self.subTest(sid):
                self.assertEqual((node["data-role"], node["data-state"]), (s["role"], item["state"]))
                self.assertEqual([(a.text, a["href"]) for a in node.all("page-link")],
                                 [(f"看原书第 {p[1:]} 页", page(int(p[1:]))) for p in s["pages"]])
                if item["state"] == "无文字":
                    self.assertEqual((node.all("text"), node.all("src")), ([], []))
                    continue
                shown = s["text"]
                if item["translation_version_id"]:
                    record = self.book.store.get_artifact_by_version_id(item["translation_version_id"])
                    shown = record.content["translation"]
                self.assertEqual(node.one("text").text, printed(self.book, shown))
                self.assertEqual(node.one("src-text").text, printed(self.book, s["text"]))
                self.assertNotIn("open", node.one("src").attrs)
                self.assertEqual(node.one("src").kids[0].text, "原文")
                # 展开的原文里注号点不动，缺口照样点得开
                self.assertEqual(node.one("src-text").all("ref"), [])
                self.assertEqual(hrefs(node.one("src-text").all("gap")), hrefs(node.one("text").all("gap")))

    def test_whole_page_choice_drops_only_that_crop(self) -> None:
        figures = list(self.book.figure_modes)
        files = build(self.book, figure_modes={**self.book.figure_modes, figures[0]: "整页"})
        changed = {k for k in set(files) | set(self.files) if files.get(k) != self.files.get(k)}
        self.assertEqual(changed, {"index.html", "figures/figure-0001.png"})
        self.assertNotIn("figures/figure-0001.png", files)
        old, new = self.segs, segments_of(page_of(files))
        no = int(next(s for s in self.book.snapshot["segments"] if s["segment_id"] == figures[0])["figure_page_id"][1:])
        self.assertEqual(new[figures[0]].one(tag="img")["src"], page(no))
        for sid in figures[1:]:
            self.assertEqual(new[sid].one(tag="img")["src"], old[sid].one(tag="img")["src"])

    def test_readers_see_no_inner_marks_and_nothing_points_outside(self) -> None:
        ids = {s["segment_id"] for s in self.book.snapshot["segments"]}
        ids |= {g["gap_id"] for g in self.book.snapshot["gaps"]}
        anchors = [n["id"] for n in self.root.walk() if "id" in n.attrs]
        self.assertEqual(len(anchors), len(set(anchors)))
        for node in self.root.walk():
            seen = [c for c in node.children if isinstance(c, str)]
            seen += [v or "" for k, v in node.attrs.items() if k != "data-seg"]
            for words in seen:
                self.assertNotIn("[[", words)
                self.assertFalse([i for i in ids if i in words], words[:80])
            for name in ("href", "src"):
                if name in node.attrs:
                    link = node[name]
                    self.assertTrue(link in self.files or (link[0] == "#" and link[1:] in anchors), link)
            self.assertFalse({"style", "title", "target", "srcset"} & set(node.attrs))
        style, script = self.root.one(tag="style").text, self.root.one(tag="script").text
        for word in ("url(", "@import", "//"):
            self.assertNotIn(word, style)
        for word in ("//", "http", "fetch", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import",
                     "eval", "Function(", "window.open", "localStorage"):
            self.assertNotIn(word, script)

    def test_skeleton_and_bytes(self) -> None:
        data = self.files["index.html"]
        self.assertTrue(data.startswith(b"<!DOCTYPE html>\n<html lang=\"zh-CN\">\n"))
        self.assertTrue(data.endswith(b"</html>\n"))
        self.assertNotIn(b"\r", data)
        self.assertEqual([n["href"] for n in self.root.one("page-index").all(tag="a")],
                         [page(p["source_page_no"]) for p in self.book.snapshot["pages"]])
        self.assertEqual(self.root.one(tag="title").text, self.book.title)
        self.assertEqual(self.root.one(tag="h1").text, self.book.title)
        self.assertEqual(self.root.one("notice").text, "本书由 AI 翻译，建议联网查证")
        for css in ("note-panel", "viewer"):
            self.assertIn("hidden", self.root.one(css).attrs)

    def test_same_input_same_bytes(self) -> None:
        self.assertEqual(build(self.book), self.files)

    def about(self):
        return [(n["data-item"], n) for n in self.root.one("about").all(tag="dd")]


class TestFivePages(Common, WebCase):
    make = staticmethod(books.five_page_book)

    def test_skeleton_order_without_titles_or_empty_pages(self) -> None:
        body = self.root.one(tag="body")
        self.assertEqual([(n.tag, *n.css) for n in body.kids],
                         [("header", "front"), ("main", "book"), ("section", "notes"), ("section", "about"),
                          ("div", "note-panel"), ("div", "viewer"), ("script",)])
        self.assertEqual([n["data-seg"] for n in self.root.one("book").kids],
                         ["U0001", "U0002", "U0003", "U0004", "U0005", "U0006", "U0007", "U0008",
                          "U0019", "U0020", "U0021", "U0022"])

    def test_ten_note_numbers_reach_their_own_notes_and_come_back(self) -> None:
        self.assertEqual(self.ref_targets("U0007"), [("20", "U0009")])
        self.assertEqual(self.ref_targets("U0008"), [("21", "U0010"), ("22", "U0011"), ("23", "U0012"),
                                                     ("24", "U0013"), ("25", "U0015"), ("26", "U0016")])
        # 两个 * 各到各的
        self.assertEqual(self.ref_targets("U0010"), [("*", "U0014")])
        self.assertEqual(self.ref_targets("U0013"), [("*", "U0017")])
        self.assertEqual(self.ref_targets("U0015"), [("†", "U0018")])
        self.assertEqual(len(self.root.all("ref")), 10)
        back = {sid: self.back_sources(sid) for sid in (f"U{i:04d}" for i in range(9, 19))}
        self.assertEqual(back, {
            "U0009": [("正文", "U0007")], "U0010": [("正文", "U0008")], "U0011": [("正文", "U0008")],
            "U0012": [("正文", "U0008")], "U0013": [("正文", "U0008")], "U0014": [("原注 21", "U0010")],
            "U0015": [("正文", "U0008")], "U0016": [("正文", "U0008")], "U0017": [("原注 24", "U0013")],
            "U0018": [("原注 25", "U0015")]})

    def test_gaps_open_the_page_they_are_on(self) -> None:
        gaps = {sid: hrefs(n.one("text").all("gap")) for sid, n in self.segs.items() if n.one("text").all("gap")}
        self.assertEqual(gaps, {"U0009": [page(3), page(3)], "U0011": [page(3)], "U0012": [page(3)],
                                "U0013": [page(4)]})  # U0013 从第 3 页起头，缺口在第 4 页

    def test_page_buttons_and_figure(self) -> None:
        counts = {sid: len(n.all("page-link")) for sid, n in self.segs.items()}
        self.assertEqual({k: v for k, v in counts.items() if v != 1}, {"U0003": 2, "U0008": 2, "U0013": 2})
        self.assertEqual(sum(counts.values()), 25)
        figure = self.segs["U0021"]
        self.assertEqual((figure.tag, figure.one(tag="img")["alt"]), ("figure", "原书第 5 页的图"))
        self.assertEqual([n.tag for n in figure.kids], ["img", "figcaption"])
        self.assertEqual(figure.one("text").text, "〔假译〕雌性猩猩。（据照片绘制。）")
        self.assertEqual(figure.one("src-text").text, "Female Orang-Utan. (From a Photograph.)")

    def test_about_this_version(self) -> None:
        self.assertEqual([(k, n.text) for k, n in self.about()], [
            ("书名和作者", "中文书名《五页样书》，开书时写的，没有另外定名；原书名没有认出来；作者没有认出来"),
            ("版次", "完整的一版。第几版写在文件夹或者文件的名字里"),
            ("原件", "共 5 页"), ("没译成", "没有"), ("没抄出来", "没有"), ("没对校", "没有"), ("没校完", "没有"),
            ("看不清", "共 5 处原书第 3 页，4 处原书第 4 页，1 处"),
            ("空白和略过", "空白页 0 页；只有略过内容的页 0 页；略过的内容 10 处"),
            ("没做的", "本书由 AI 翻译，建议联网查证。办的时候没有做通读，没有 AI 注，没有导读")])

    def test_changing_one_translation_changes_only_the_page(self) -> None:
        sid = "U0002"
        old = self.book.states[sid]["translation_version_id"]
        new = books.save_translation(self.book.store, sid, "〔假译〕换过的一稿。")
        # 库里采用的已经换了，状态没换就还是旧稿：只认明写的版本号
        self.assertEqual(build(self.book), self.files)
        files = build(self.book, states=self.with_state(sid, "译成", new))
        self.assertEqual({k for k in files if files[k] != self.files[k]}, {"index.html"})
        self.assertEqual(segments_of(page_of(files))[sid].one("text").text, "〔假译〕换过的一稿。")
        self.assertNotEqual(old, new)

    def test_untranslated_segment_shows_the_source_in_place(self) -> None:
        root = page_of(build(self.book, states=self.with_state("U0013", "没译成")))
        node = segments_of(root)["U0013"]
        self.assertEqual([(n.tag, *n.css) for n in node.kids],
                         [("h3", "note-head"), ("p", "untranslated"), ("div", "text"), ("details", "src"),
                          ("p", "back")])
        self.assertEqual(node.one("untranslated").text, "这一段没有译成")
        self.assertEqual(node.one("text").text, node.one("src-text").text)
        self.assertTrue(node.one("text").text.startswith("Of the Roman province"))
        # 原文里的注号、缺口照样点得动，跳回也还在
        self.assertEqual((len(node.one("text").all("ref")), hrefs(node.one("text").all("gap"))), (1, [page(4)]))
        self.assertEqual(len(segments_of(root)["U0017"].all("back-link")), 1)
        self.assertNotIn("佩特拉是纳巴泰人的都城", root.text)
        listed = next(n for n in root.one("about").all(tag="dd") if n["data-item"] == "没译成")
        self.assertEqual([(n["data-seg"], n.text, n.one("seg-link")["href"]) for n in listed.all(tag="li")],
                         [("U0013", "原书第 3、4 页，原注 24", f"#{node['id']}")])
        self.assertEqual(len(root.all("untranslated")), 1)


class TestSmallBook(Common, WebCase):
    make = staticmethod(books.small_book)

    def test_a_page_that_is_only_a_picture_is_kept_as_a_picture(self) -> None:
        """封面一类整页是图、没有抄字的：原位放图，能翻回原页，不替它编译文。"""
        files = build(self.book)
        frame = segments_of(page_of(files))["U0015"]
        self.assertEqual((frame.tag, frame["data-state"], frame.parent.tag), ("figure", "无文字", "main"))
        self.assertIn(frame.one("figure")["src"], files)
        self.assertEqual(hrefs(frame.all("page-link")), [page(9)])
        self.assertFalse(frame.all("text"))

    def test_main_order_with_lost_pages_in_their_places(self) -> None:
        order = [n["data-seg"] if "seg" in n.css else n.one("lost").text for n in self.root.one("book").kids]
        self.assertEqual(order, [
            "原书第 1 页没有抄出来", "U0001", "U0002", "U0003", "原书第 3 页没有抄出来", "原书第 4 页没有抄出来",
            "U0008", "U0009", "U0010", "U0011", "U0012", "U0013", "U0015", "原书第 10 页没有抄出来"])
        self.assertEqual([(n.one("page-link").text, n.one("page-link")["href"]) for n in self.root.all("lost-page")],
                         [(f"看原书第 {n} 页", page(n)) for n in (1, 3, 4, 10)])

    def test_lost_page_with_an_inserted_segment_comes_before_it(self) -> None:
        snapshot = copy.deepcopy(self.book.snapshot)
        next(s for s in snapshot["segments"] if s["segment_id"] == "U0008")["pages"] = ["p4"]
        order = [n.attrs.get("data-seg") or n.one("page-link")["href"]
                 for n in page_of(build(self.book, snapshot=snapshot)).one("book").kids]
        self.assertEqual(order[4:7], [page(3), page(4), "U0008"])

    def test_nothing_transcribed_leaves_only_lost_pages(self) -> None:
        snapshot = {**self.book.snapshot, "segments": [], "gaps": [], "unpaired_notes": [], "skipped_blocks": [],
                    "pending_pages": [p["page_id"] for p in self.book.snapshot["pages"]]}
        root = page_of(build(self.book, snapshot=snapshot, states={}, figure_modes={}))
        self.assertEqual([n.css for n in root.one("book").kids], [["lost-page"]] * 10)
        self.assertEqual((root.all("toc"), root.all("notes")), ([], []))

    def test_skeleton_order(self) -> None:
        self.assertEqual([n.css[0] for n in self.root.one(tag="body").kids[:-1]],
                         ["front", "toc", "book", "notes", "empty-pages", "about", "note-panel", "viewer"])

    def test_title_table_and_typed_letters(self) -> None:
        title = self.segs["U0001"]
        self.assertEqual((title.one("text").tag, title.one("text").text), ("h2", "〔假译〕第一章*"))
        toc = self.root.one("toc-link")
        self.assertEqual((toc.text, toc["href"]), ("〔假译〕第一章", f"#{title['id']}"))  # 目录里不带注号
        table = self.segs["U0008"]
        self.assertIn(f"#{table['id']} .text.table {{ tab-size: 7em; }}", self.html)
        self.assertIn(f"#{table['id']} .src-text.table {{ tab-size: 5em; }}", self.html)
        self.assertEqual([n.css for n in table.all("table")], [["text", "table"], ["src-text", "table"]])
        self.assertEqual(table.one("text").text, "〔假译〕品名\t价钱\n盐\t2 & 以上")
        self.assertEqual(table.one("src-text").text, "Item\tPrice\nSalt\t2 & up")
        self.assertEqual(self.segs["U0002"].one("text").text, "〔假译〕盐 & <b>面包</b>，&c.1 水手们7两样都留着。")
        self.assertIn("盐 &amp; &lt;b&gt;面包&lt;/b&gt;，&amp;c.", self.html)
        self.assertEqual(self.root.all(tag="b") + self.root.all(tag="book") + self.root.all(tag="table"), [])

    def test_notes_unpaired_uncited_twice_cited_and_citing_each_other(self) -> None:
        dead = self.segs["U0002"].one("ref-dead")
        self.assertEqual((dead.tag, dead.text, dead.all(tag="a"), dead.parent.tag), ("sup", "7", [], "div"))
        self.assertEqual(self.ref_targets("U0002"), [("1", "U0005")])
        self.assertEqual(self.ref_targets("U0005"), [("2", "U0006")])
        self.assertEqual(self.back_sources("U0005"), [("正文", "U0002"), ("正文", "U0003"), ("原注 2", "U0006")])
        self.assertEqual(self.segs["U0005"].one("back").text, "跳回引用处：正文、正文、原注 2")
        self.assertEqual(self.back_sources("U0006"), [("原注 1", "U0005")])
        self.assertEqual(self.back_sources("U0004"), [("正文", "U0001")])
        self.assertEqual(self.segs["U0007"].all("back"), [])
        self.assertEqual([n.one("note-head").text for n in self.root.one("notes").kids[1:]],
                         ["原注 *", "原注 1", "原注 2", "原注 9", "原注 †"])

    def test_the_same_note_twice_in_one_segment_gets_two_ways_back(self) -> None:
        snapshot = copy.deepcopy(self.book.snapshot)
        next(s for s in snapshot["segments"] if s["segment_id"] == "U0012")["text"] = "A[[注:U0014]] B[[注:U0014]]"
        root = page_of(build(self.book, snapshot=snapshot, states=self.with_state("U0012", "没译成")))
        self.assertEqual(segments_of(root)["U0014"].one("back").text, "跳回引用处：正文、正文、正文")

    def test_cross_page_gap_and_captionless_figure(self) -> None:
        self.assertEqual(hrefs(self.segs["U0010"].one("text").all("gap")), [page(5)])
        self.assertEqual(hrefs(self.segs["U0011"].one("text").all("gap")), [page(6)])
        self.assertEqual(hrefs(self.segs["U0011"].all("page-link")), [page(5), page(6)])
        self.assertEqual([(n.tag, *n.css) for n in self.segs["U0015"].kids], [("img", "figure"), ("p", "page-links")])

    def test_untranslated_and_unfinished(self) -> None:
        self.assertEqual(self.segs["U0014"].one("untranslated").text, "这一段没有译成")
        self.assertEqual(self.segs["U0014"].one("text").text, "A plain note.")
        self.assertEqual(len(self.root.all("untranslated")), 1)
        self.assertNotIn("旧译", self.html)
        self.assertEqual(self.segs["U0013"].one("text").text, "〔假译〕没有人读过他的 <书>†。")

    def test_empty_pages_and_about(self) -> None:
        self.assertEqual([(n.text, n.one("page-link")["href"]) for n in self.root.one("empty-pages").all(tag="li")],
                         [("原书第 7 页是空白页。看原书第 7 页", page(7)),
                          ("原书第 8 页只有略过的内容。看原书第 8 页", page(8))])
        about = dict(self.about())
        self.assertEqual({k: [li.text for li in n.all(tag="li")] or n.text for k, n in about.items()}, {
            "书名和作者": "中文书名《小书》，开书时写的，没有另外定名；原书名没有认出来；作者没有认出来",
            "版次": "完整的一版。第几版写在文件夹或者文件的名字里",
            "原件": "共 10 页",
            "没抄出来": [f"原书第 {n} 页" for n in (1, 3, 4, 10)],
            "没对校": [f"原书第 {n} 页" for n in (1, 3, 4, 6, 10)]
            + [f"原书第 {a} 页和第 {a + 1} 页之间的接缝" for a in (1, 2, 3, 4, 6, 9)],
            "没译成": ["原书第 6 页，原注 †"],
            "没校完": ["原书第 6 页，正文"],
            "看不清": ["原书第 5 页，1 处", "原书第 6 页，1 处"],
            "空白和略过": "空白页 1 页；只有略过内容的页 1 页；略过的内容 2 处",
            "没做的": "本书由 AI 翻译，建议联网查证。办的时候没有做通读，没有 AI 注，没有导读"})
        self.assertEqual([n.text for n in self.root.one("about").all(tag="dt")],
                         ["书名和作者", "版次", "原件", "没译成的段", "没抄出来的页", "没对校的页和接缝", "没校完的段", "看不清的地方",
                          "空白页和略过的内容", "AI 翻译声明"])

    def test_every_page_can_be_opened_from_the_body(self) -> None:
        opened = {a["href"] for css in ("book", "notes", "empty-pages") for a in self.root.one(css).all("page-link")}
        self.assertEqual(opened, {page(n) for n in range(1, 11)})

    def test_segments_emptied_by_review_keep_their_place(self) -> None:
        """复看删空的段：外框照留，没有“原文”按钮，直接给翻原页；空标题不进目录。"""
        snapshot = copy.deepcopy(self.book.snapshot)
        states = copy.deepcopy(self.book.states)
        for s in snapshot["segments"]:
            if s["segment_id"] in ("U0001", "U0007", "U0008"):
                s["text"] = ""
                states[s["segment_id"]] = {"state": "无文字", "translation_version_id": None}
        root = page_of(build(self.book, snapshot=snapshot, states=states))
        segs = segments_of(root)
        self.assertEqual([(n.tag, *n.css) for n in segs["U0001"].kids], [("h2", "text"), ("p", "page-links")])
        self.assertEqual([(n.tag, *n.css) for n in segs["U0008"].kids],
                         [("div", "text", "table"), ("p", "page-links")])
        self.assertEqual([(n.tag, *n.css) for n in segs["U0007"].kids],
                         [("h3", "note-head"), ("div", "text"), ("p", "page-links")])
        self.assertEqual((segs["U0001"].one("text").text, root.all("toc")), ("", []))

    def test_note_without_a_printed_number(self) -> None:
        snapshot = copy.deepcopy(self.book.snapshot)
        next(s for s in snapshot["segments"] if s["segment_id"] == "U0006")["note_no"] = ""
        root = page_of(build(self.book, snapshot=snapshot))
        segs = segments_of(root)
        self.assertEqual(segs["U0006"].one("note-head").text, "原注")
        self.assertEqual(segs["U0006"].all("note-no"), [])
        self.assertEqual(segs["U0005"].one("text").one("ref").text, "注")
        self.assertEqual(segs["U0005"].all("back-link")[-1].text, "原注")

    def test_letters_are_kept_as_they_are(self) -> None:
        """首尾空格、回车、不断行空格、引号都不动；书名同样转义。"""
        text = "  a\r\nb\u00a0\"c\" 'd' &amp; e  "
        snapshot = copy.deepcopy(self.book.snapshot)
        next(s for s in snapshot["segments"] if s["segment_id"] == "U0012")["text"] = text
        files = build(self.book, snapshot=snapshot, states=self.with_state("U0012", "没译成"),
                      title="A & B <i>\"C\"</i>")
        root = page_of(files)
        self.assertEqual(segments_of(root)["U0012"].one("text").text, text)
        self.assertEqual(root.one(tag="h1").text, "A & B <i>\"C\"</i>")
        self.assertIn("  a&#13;\nb", files["index.html"].decode("utf-8"))

    # --- 输入不齐、对不上 ---

    def refuse(self, pattern: str, **changes) -> None:
        with self.assertRaisesRegex(WebBuildError, pattern):
            build(self.book, **changes)

    def edited(self, segment_id, **fields):
        snapshot = copy.deepcopy(self.book.snapshot)
        next(s for s in snapshot["segments"] if s["segment_id"] == segment_id).update(fields)
        return snapshot

    def test_refuses_states_that_do_not_fit(self) -> None:
        version = {k: v["translation_version_id"] for k, v in self.book.states.items()}
        missing = {k: v for k, v in self.book.states.items() if k != "U0011"}
        segment_version = self.book.snapshot["segments"][1]["version_id"]
        for name, pattern, states in (
            ("缺一段", "U0011（原书第 5、6 页）", missing),
            ("多一段", "U0099", {**self.book.states, "U0099": self.book.states["U0002"]}),
            ("译成没有版本号", "U0002（原书第 2 页）", self.with_state("U0002", "译成")),
            ("没校完没有版本号", "U0002（原书第 2 页）", self.with_state("U0002", "没校完")),
            ("版本取不出来", "U0002（原书第 2 页）.*999999", self.with_state("U0002", "译成", 999999)),
            ("别段的译文", "U0002（原书第 2 页）.*U0003", self.with_state("U0002", "译成", version["U0003"])),
            ("不是译文", "U0002（原书第 2 页）.*segment", self.with_state("U0002", "译成", segment_version)),
            ("没译成却带版本", "U0002（原书第 2 页）", self.with_state("U0002", "没译成", version["U0002"])),
            ("有字却说无文字", "U0002（原书第 2 页）", self.with_state("U0002", "无文字")),
            ("无字却说没译成", "U0015（原书第 9 页）", self.with_state("U0015", "没译成")),
            ("不认识的状态", "U0002（原书第 2 页）.*办着", self.with_state("U0002", "办着")),
        ):
            with self.subTest(name):
                self.refuse(pattern, states=states)

    def test_refuses_translations_with_wrong_marks(self) -> None:
        for name, sid, text in (
            ("坏记号", "U0012", "译[[注：3]]"), ("未编号的缺口", "U0012", f"译{GAP}"), ("空译文", "U0012", " "),
            ("少一个注号", "U0003", "译"), ("缺口换了号", "U0010", "译[[缺:G0002]]"), ("U+0000", "U0012", "译\x00"),
        ):
            with self.subTest(name):
                version = books.save_translation(self.book.store, sid, text)
                self.refuse(f"{sid}（原书第 ", states=self.with_state(sid, "译成", version))

    def test_refuses_broken_source_text(self) -> None:
        for name, text in (("坏记号", "a[[缺:]]"), ("未编号的缺口", f"a{GAP}"), ("找不到的缺口", "a[[缺:G0077]]"),
                           ("注号指到正文", "a[[注:U0002]]"), ("U+0000", "a\x00")):
            with self.subTest(name):
                self.refuse("U0012（原书第 6 页）", snapshot=self.edited("U0012", text=text))

    def test_refuses_figures_without_a_choice_or_a_place(self) -> None:
        modes = self.book.figure_modes
        self.refuse("U0015（原书第 9 页）", figure_modes={"U0009": "裁图"})
        self.refuse("U0009（原书第 5 页）.*半页", figure_modes={**modes, "U0009": "半页"})
        self.refuse("U0002", figure_modes={**modes, "U0002": "整页"})
        self.refuse("U0009（原书第 5 页）", snapshot=self.edited("U0009", figure_page_id="p77"))
        self.refuse("U0009（原书第 5 页）", snapshot=self.edited("U0009", figure_box=[0.5, 0.5, 0.1, 0.9]))

    def test_refuses_pages_that_do_not_fit(self) -> None:
        self.refuse("U0012", snapshot=self.edited("U0012", pages=[]))
        snapshot = copy.deepcopy(self.book.snapshot)
        snapshot["pages"][2]["sha256"] = "0" * 64
        self.refuse("第 3 页", snapshot=snapshot)
        snapshot["pages"][2]["page_image_original_id"] = "no_such_image"
        self.refuse("第 3 页", snapshot=snapshot)
        self.refuse("书名", title=" ")


if __name__ == "__main__":
    unittest.main()
