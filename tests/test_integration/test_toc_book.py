"""章号和章名分成两段印的书，从照录走到成品：目录并成一条，正文、锚点、原页一样不少；出过的那一版原样留着、照旧能重做。

海港小书改出来的模拟书，不是真书：把两章的题名各拆成“章号”“章名”两段，一趟平列，一趟章名归在章号下面；两种真书里都见过。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import unittest
from html import unescape
from pathlib import Path
from unittest import mock

from tests.r_books import ReviseBook
from tests.test_integration.test_takeaway import text_of
from xinyiju import app_revise, contents, e_check, e_publish, e_state, edition, n_flow, quote, r_edit, r_make, r_state, reader, takeaway, takeaway_check
from xinyiju import export_files
from xinyiju.storage import BookStore

TAGS = re.compile("<[^>]+>")
SPLIT = {"p4": ("CHAPTER I.", "THE KEEPER OF THE LIGHT[[注:1]]"), "p6": ("CHAPTER II.", "THE WRECK")}
TITLES = {"CHAPTER I.": {"译文": "第一章"}, "THE KEEPER OF THE LIGHT[[注]]": {"译文": "守灯人[[注:1]]", "注": ["1"]},
          "CHAPTER II.": {"译文": "第二章"}, "THE WRECK": {"译文": "沉船"}}
WANTED = ["第一章　守灯人", "第二章　沉船"]


def digests(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


def rows(html: str) -> list[tuple[str, str]]:
    """目录各行：（写什么, 点过去是哪一段）。"""
    home = dict(re.findall(r'id="(s-\d+)" data-seg="(U\d+)"', html))
    return [(words, home[at]) for at, words in re.findall(r'class="toc-link" href="[^"#]*#([^"]+)">([^<]*)<', html)]


def frames(html: str) -> list[str]:
    """正文、书末不译的、原注，一段一段的原样：锚点、段号、字、原文、原页都在里面。"""
    return re.findall(r'(?s)<(?:section|figure) class="seg[^"]*" id="s-\d+".*?\n</(?:section|figure)>', html)


def said(html: str, css: str) -> list[str]:
    return [unescape(TAGS.sub("", x)) for x in re.findall(rf'(?s)<(?:h[2-6]|div|p) class="{css}">(.*?)</(?:h[2-6]|div|p)>', html)]


class SplitHeadings(ReviseBook):
    nested = False

    def setUp(self) -> None:
        super().setUp()
        self.no_real_pages(self)
        self.staged(sample="海港小书")
        data = json.loads(json.dumps(self.fake.book.data))
        for page, (number, name) in SPLIT.items():
            blocks = data["照录"][page]["blocks"]
            at = next(i for i, b in enumerate(blocks) if b["role"] == "标题")
            blocks[at:at + 1] = [{**blocks[at], "text": number}, {**blocks[at], "label": "b20", "text": name}]
        data["定名"]["titles"].update(TITLES)
        if self.nested:
            data["通书"]["outline"] = [{"段": name.split("[[")[0], "归": number, "依据": "题名分两行印"} for number, name in SPLIT.values()]
        patcher = mock.patch.dict(self.fake.book.data, data)
        patcher.start()
        self.addCleanup(patcher.stop)
        quote.accept_quote(self.store, self.to_quote(gaps="照做")["token"], gaps="照做")
        self.translate_all()
        self.assertTrue(n_flow.annotate_book(self.store, self.disp))
        self.sends_before = self.sent_count()

    def translate_all(self) -> None:
        from xinyiju.d_deliver import read_snapshot
        from xinyiju.e_flow import translate_book
        for _ in range(5):
            if translate_book(self.store, self.disp, snapshot=read_snapshot(self.store)) is not None:
                return
        self.fail(self.store.get_book_meta()["stop_reason"])

    def sent_count(self) -> int:
        return self.store.conn.execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0]

    def web(self) -> str:
        """照现在的样子出一版，交回版号。"""
        try:
            return e_publish.make_web(self.store, new=True).web_version
        except e_publish.NeedsConfirmation as asked:
            return e_publish.make_web(self.store, new=True, confirm=asked.token).web_version

    def folder(self, version: str) -> Path:
        return Path(self.store.book_dir) / "web" / version

    def html(self, version: str) -> str:
        return (self.folder(version) / "index.html").read_text(encoding="utf-8")

    def check_the_toc(self) -> None:
        version = self.web()
        new = self.html(version)
        self.assertEqual(rows(new), [(WANTED[0], self.sid("CHAPTER I.")), (WANTED[1], self.sid("CHAPTER II."))])
        self.assertEqual(len(frames(new)), len(edition.current(self.store).snapshot["segments"]))  # 并的只是目录里那一行，段一个不少
        self.assertIn(".toc ol { list-style: none; }", new)
        self.assertEqual([r["text"] for r in reader.outline(self.store, version)["rows"] if r["text"]], WANTED)
        self.assertEqual(self.sent_count(), self.sends_before)


class TestFlat(SplitHeadings):
    def test_the_toc_the_byline_and_what_the_check_refuses(self) -> None:
        self.check_the_toc()
        html = self.html("v0001")
        self.assertIn('<p class="origin">原书名：THE HARBOUR BOOK</p>\n<p class="author">作者：埃伦·马什（Ellen Marsh）</p>', html)
        self.assertRegex(TAGS.sub("", re.search(r'(?s)<dd data-item="书名和作者">.*?</dd>', html)[0]),
                         "^中文书名《海港书》，定名时拟的；原书名 THE HARBOUR BOOK，印在原书第 1 页；作者 埃伦·马什$")
        # 核对的一方自己看凭据：少一章、并错、把有正文的题名藏起来，都算少了
        now, folder = edition.current(self.store), self.folder("v0001")
        item = r'<li><a class="toc-link" href="#s-\d+">{}</a>\n</li>\n'
        chapter = re.search(item.format(WANTED[1]), html)[0]
        for name, broken in {
            "少了一章": html.replace(chapter, ""),
            "只写章号": html.replace(f">{WANTED[1]}</a>", ">第二章</a>"),
            "章名挂错": html.replace(f">{WANTED[1]}</a>", ">第二章　守灯人</a>"),
            "点到章名那一段": html.replace(chapter, re.sub(r"#s-(\d+)", lambda m: f"#s-{int(m[1]) + 1}", chapter)),
            "作者换了": html.replace("作者：埃伦", "作者：艾伦"),
            "没有导读的入口": html.replace('<a href="#guide">导读（AI 写的）</a>', ""),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(broken, html)
                (folder / "index.html").write_bytes(broken.encode("utf-8"))
                found = e_check.web_problems(self.store, folder, now.snapshot, e_state.web_segments(now.states), title=now.title, recheck_pages=False,
                                             figure_modes=e_publish.figure_modes(self.store, now.snapshot), aside=now.aside)
                self.assertTrue(any(p.startswith("K15 ") for p in found), found)

    def test_an_earlier_version_stays_and_can_be_made_again(self) -> None:
        old = self.web()
        before = digests(self.folder(old))
        look = e_publish.look(self.store)
        self.assertEqual((look["state"], look["same"], look["changes"]), ("最新", True, []))
        shutil.rmtree(self.folder(old))
        again = r_make.restore(self.store, old).web_version
        self.assertEqual(digests(self.folder(again)), before)
        # 改一处、撤销一处、关了再开：另出一版，旧的一个字节不动
        sid = self.sid("Captain Rowe came")
        was = self.words(sid)
        self.change(sid, was + "天很冷。")
        changed = self.make().web_version
        self.assertIn("天很冷。", self.html(changed))
        self.assertEqual([w for w, _ in rows(self.html(changed))], WANTED)
        r_make.undo(self.store, 1)
        self.store.close()
        self.store = BookStore.open_book(self.store.book_dir)
        self.addCleanup(self.store.close)
        undone = self.make().web_version
        self.assertEqual((self.words(sid), frames(self.html(undone))), (was, frames(self.html(again))))
        self.assertEqual(digests(self.folder(again)), before)
        self.assertEqual(self.sent_count(), self.sends_before)

    def test_a_new_author_is_a_change_and_the_misread_original_goes(self) -> None:
        self.web()
        with mock.patch.object(contents, "front", lambda store: {}):  # 一头什么都没有定下来，也说得出差在哪里
            self.assertIn("作者：埃伦·马什 → 没有", e_publish.look(self.store)["changes"])
        r_edit.edit(self.store, app_revise.rename_items(self.store, None, "埃伦·玛什", [], {}))
        self.assertIn("作者：埃伦·马什 → 埃伦·玛什", e_publish.look(self.store)["changes"])
        html = self.html(self.make().web_version)
        self.assertIn('<p class="author">作者：埃伦·玛什</p>', html)

    def test_both_exports_say_what_the_page_says(self) -> None:
        version = self.web()
        out = self.tmp / "带走"
        out.mkdir()
        made = {fmt: Path(takeaway.take(self.store, out, content="zh", fmt=fmt)["taken"]) for fmt in takeaway.FORMATS}
        page = self.html(version)
        for fmt, path in made.items():
            with self.subTest(fmt):
                got = text_of(path)
                self.assertEqual(rows(got), rows(page))
                for css in ("text", "note-text"):
                    self.assertEqual(said(got, css), said(page, css))
                for part in ("origin", "author", "notice"):
                    pick = rf'<p class="{part}">.*?</p>'
                    self.assertEqual(re.findall(pick, got), re.findall(pick, page))
                dd = r'(?s)<dd data-item="(版次|书名和作者|没做的|AI 注|导读)">(.*?)</dd>'
                self.assertEqual(re.findall(dd, got), re.findall(dd, page))
        self.the_check_reads_the_whole_copy(version, made["html"])
        self.assertEqual(self.sent_count(), self.sends_before)

    def the_check_reads_the_whole_copy(self, version: str, path: Path) -> None:
        """核导出的那一方自己从库里算：条数不变、只是弄错了的，也认得出。"""
        single = path.read_text(encoding="utf-8")
        first, second = re.findall(r'<a class="toc-link" href="#[^"]+">[^<]*</a>', single)
        one, two = re.findall(r'(?s)<div class="seg"[^>]*data-role="正文".*?</div></div>', single)[1:3]
        about = re.search(r'(?s)<dt>AI 翻译声明</dt>.*?</dd>', single)[0]

        def check() -> list[str]:
            return takeaway_check.check(self.store, version, "zh", "html", path, script=export_files.SCRIPT)

        for name, broken, why in (
                ("去处互换", single.replace(first, first.replace(re.search("#s-[0-9]+", first)[0], re.search("#s-[0-9]+", second)[0])), "目录对不上"),
                ("目录换字", single.replace(first, first.replace("守灯人", "点灯人")), "目录对不上"),
                ("没有作者", re.sub(r'<p class="author">.*?</p>', "", single), "卷首"),
                ("没有声明", re.sub(r'<p class="notice">.*?</p>', "", single), "卷首"),
                ("书末少一项", single.replace(about, ""), "书末说明"),
                ("两段对调", single.replace(one, "@@").replace(two, one).replace("@@", two), "先后")):
            with self.subTest(name):
                self.assertNotEqual(broken, single)
                path.write_text(broken, encoding="utf-8", newline="")
                with self.assertRaisesRegex(takeaway_check.CopyWrong, why):
                    check()
        path.write_text(single, encoding="utf-8", newline="")
        self.assertTrue(check())


class TestNested(SplitHeadings):
    nested = True

    def test_a_name_filed_under_its_number_is_joined_too(self) -> None:
        self.check_the_toc()


if __name__ == "__main__":
    unittest.main()
