"""带走：内容三选一、类型二选一。内容对不对直接打开写出来的文件核；写不成的几种都要原样不动。

十页小书装满了少见情形（没抄出来的页、空白页、跨页段、没译成、看不清、表、尖括号），预期是手写的；海港小书有真走完的 AI 注和导读。
末尾两类会占用本机：写路径的小窗（真开 tkinter 窗口，抢键盘焦点）、用 Edge 打开成品（真开浏览器进程和本机端口）。
"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.e_web_books import small_book
from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import ReviseBook
from tests.test_integration import test_reader_browser as browsing
from tests.test_integration.test_text_first import TextCase
from tests.test_web.test_reader import own_home, publish
from xinyiju import book_app, e_store, export_book, export_files, n_state, pick, takeaway, takeaway_check, workbench

NOTES_AI = (n_state.Note("A0001", "U0002", "面包", "这里的“面包”指船上的硬饼干。", 1, "AI"),)
GUIDE = n_state.Guide(("导读头一段 <script>alert(1)</script>。", "第二段。"), 1, "AI")
SAID = {"AI 注": "按委托加了 1 条", "导读": "有，放在卷首"}
SIX = [(c, t) for c in takeaway.CONTENTS for t in takeaway.FORMATS]


def digests(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def text_of(path: Path) -> str:
    """写出来的那一份里全部正文文件的字，EPUB 照目录的先后拼起来。"""
    if path.is_dir():
        return (path / "index.html").read_text(encoding="utf-8")
    if path.suffix != ".epub":
        return path.read_text(encoding="utf-8")
    with zipfile.ZipFile(path) as pack:
        package = pack.read("OEBPS/content.opf").decode()
        order = re.findall(r'<itemref idref="([^"]+)"/>', package)
        return "".join(pack.read(f"OEBPS/{name}.xhtml").decode() for name in order)


class TakeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.out = make_temp_dir("取走_")
        self.addCleanup(rmtree_safe, self.out)

    def small(self, title: str | None = None) -> Any:
        book = small_book(self.addCleanup)
        if title:
            book.title = title
        book.front = {"原书名": "Small Book", "作者": "埃伦·马什"}
        publish(book, notes=NOTES_AI, guide=GUIDE, said=SAID)
        self.record = book.store.get_adopted_artifact("v0001", artifact_kind="web_version").content
        return book.store

    def take(self, store: Any, content: str, fmt: str, **more: Any) -> tuple[Path, dict[str, Any]]:
        got = takeaway.take(store, self.out, content=content, fmt=fmt, **more)
        return Path(got["taken"]), got

    def web(self, store: Any) -> Path:
        return e_store.web_dir(store) / "v0001"


class TestSixWays(TakeCase):
    def test_all_six_are_made_checked_and_no_bigger_than_promised(self) -> None:
        store = self.small()
        before = (digests(self.web(store)), store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0])
        with book_app.reading(Path(store.book_dir)) as only_reading:  # 库开成只许读也做得成：带走不写书
            sheet = takeaway.look(only_reading)
            made = {(c, t): self.take(only_reading, c, t) for c, t in SIX}
        self.assertEqual((sheet["version"], [(x["content"], x["format"]) for x in sheet["choices"]]), ("v0001", SIX))
        for (content, fmt), (path, got) in made.items():
            with self.subTest(content=content, fmt=fmt):
                row = next(x for x in sheet["choices"] if (x["content"], x["format"]) == (content, fmt))
                self.assertLessEqual(got["bytes"], row["bytes"])
                self.assertEqual(path.is_dir(), content == "scan" and fmt == "html")
                self.assertEqual(path.suffix, {"epub": ".epub", "html": "" if content == "scan" else ".html"}[fmt])
                for said in ("正文 15 段和书稿一字不差", "原注 5 条", "AI 注 1 条", "导读 2 段", "目录 1 条", "图 2 处"):
                    self.assertIn(said, got["checked"])
                self.assertEqual("整页扫描 10 页" in got["checked"], content == "scan")
        self.assertEqual([p for p in self.out.iterdir() if p.name.startswith(takeaway.TEMP_PREFIX)], [])
        self.assertEqual(before, (digests(self.web(store)), store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0]))

    def test_words_notes_table_and_cover(self) -> None:
        store = self.small()
        for fmt in ("epub", "html"):
            with self.subTest(fmt):
                path, _ = self.take(store, "zh", fmt)
                html = text_of(path)
                for words in ("〔假译〕盐 &amp; &lt;b&gt;面包<a class=\"ref ai\"", "〔假译〕没有人指到这里。", "这一段没有译成", "A plain note.",
                              "这里的“面包”指船上的硬饼干。", "导读头一段 &lt;script&gt;alert(1)&lt;/script&gt;。", "原书第 3 页没有抄出来",
                              '<table class="text"><tbody><tr><td>〔假译〕品名</td><td>价钱</td></tr>', 'epub:type="noteref"', 'epub:type="footnote"',
                              '<img class="cover"', "不能当作匿名的"):
                    self.assertIn(words, html)
                for words in ("Nobody read his", "They kept them dry", "这一条旧译不该在网页上出现", "看原书第", "pages/", "http://example", "file:"):
                    self.assertNotIn(words, html)
                self.assertRegex(html, r'<h2 class="text">〔假译〕第一章<a class="ref"')  # 题名分了层级
                if fmt == "epub":  # 书架上看得到中文书名和作者
                    with zipfile.ZipFile(path) as pack:
                        package = pack.read("OEBPS/content.opf").decode()
                    for words in ("<dc:title>小书</dc:title>", "<dc:creator>埃伦·马什</dc:creator>", "<dc:language>zh-CN</dc:language>"):
                        self.assertIn(words, package)

    def test_the_original_words_sit_after_each_paragraph(self) -> None:
        store = self.small()
        path, _ = self.take(store, "source", "html")
        html = text_of(path)
        self.assertRegex(html, r'(?s)data-seg="U0012"[^>]*><div class="text">〔假译〕大副全都记了下来。</div><div class="src-text" lang="und" xml:lang="und">The mate')
        self.assertIn('<table class="src-text" lang="und" xml:lang="und"><tbody><tr><td>Item</td><td>Price</td></tr>', html)

    def test_every_page_scan_appears_once_in_order(self) -> None:
        store = self.small()
        path, _ = self.take(store, "scan", "html")
        html = text_of(path)
        self.assertEqual([int(n) for n in re.findall(r'<figure class="scan" id="page-(\d+)"', html)], list(range(1, 11)))
        self.assertEqual(sorted(p.name for p in (path / "images").glob("page-*.png")), [f"page-{n:04d}.png" for n in range(1, 11)])
        at = lambda words: html.index(words)  # noqa: E731
        self.assertTrue(at('id="page-5"') < at('data-seg="U0011"') < at('id="page-6"') < at('data-seg="U0012"'))  # 跨页段整段在开始那一页
        self.assertRegex(html, r'(?s)id="page-6".{0,300}?<p class="carried">')
        self.assertRegex(html, r'(?s)id="page-7".*id="page-8".*id="page-9"')  # 空白页、只有略过内容的页照放
        self.assertRegex(html, r'(?s)id="page-3".{0,300}?原书第 3 页没有抄出来，这里缺译')

    def test_left_untranslated_keeps_its_original_words_at_the_back(self) -> None:
        book = small_book(self.addCleanup)
        book.states["U0012"] = {"state": "不译", "translation_version_id": None}
        publish(book, aside=frozenset({"U0012"}))
        html = text_of(self.take(book.store, "zh", "html")[0])
        self.assertIn("The mate wrote it all down.", html.partition("<h2>没有译的部分</h2>")[2])
        self.assertNotIn("大副全都记了下来", html)

    def test_a_title_with_anything_in_it(self) -> None:
        store = self.small(title='CON<b>"]]&\x0b' + "长" * 200)
        for content, fmt in SIX:
            with self.subTest(content=content, fmt=fmt):
                path, _ = self.take(store, content, fmt)
                self.assertLessEqual(len(path.stem), 90)
                self.assertNotRegex(path.name, r'[<>:"|?*\x00-\x1f]')
                self.assertIn("CON&lt;b&gt;&quot;]]&amp;\ufffd" if fmt == "epub" else "CON&lt;b&gt;", text_of(path))

    def test_nothing_private_goes_out(self) -> None:
        store = self.small()
        for content, fmt in SIX:
            html = text_of(self.take(store, content, fmt)[0]).replace("\\", "/")
            for secret in (str(Path(store.book_dir)).replace("\\", "/"), str(Path.home()).replace("\\", "/"), "fake_main", "fake-m1", "att_"):
                self.assertNotIn(secret, html)


class TestTwoNotesSideBySide(unittest.TestCase):
    def test_the_second_is_set_apart(self) -> None:
        """AI 注 2 后面紧跟原注 2：隔开，不读成“AI注22”；中间有字的、挨着缺字记号的不动。"""
        book = SimpleNamespace(ai_at={"s": [(2, 2)]}, ai_notes=[None, SimpleNamespace(note_id="A2")], loose=(), by_id={"U1": {"note_no": "2"}}, anchor={"U1": "n1"}, gap_page={"1": 3})
        writer = export_book._Writer(SimpleNamespace(book=book), export_book.ZH, {})
        near = "".join(v for _, v in writer.tokens("s", "记下[[注:U1]]。又[[注:U1]]", source=False))
        self.assertEqual(re.findall(r'class="([^"]*)"', near), ["ref ai", "next ref", "ref"])
        self.assertIn(".next { margin-left", export_files.EPUB_STYLE)
        self.assertIn(".next { margin-left", export_files.STYLE)


class TestTheCheckerLooksForItself(TakeCase):
    def check(self, store: Any, content: str, fmt: str, path: Path) -> list[str]:
        return takeaway_check.check(store, "v0001", content, fmt, path, script=export_files.SCRIPT)

    def test_lost_changed_or_swapped_things_are_caught(self) -> None:
        store = self.small()
        path, _ = self.take(store, "zh", "html")
        good = path.read_text(encoding="utf-8")
        figures = re.findall(r'<img class="figure" src="(data:image/png;base64,[^"]+)"', good)
        cover = re.search(r'<img class="cover" src="(data:image/png;base64,[^"]+)"', good)[1]
        segment = re.search(r'<div class="seg" id="s-\d+" data-seg="U0012"[^>]*>.*?</div></div>', good)[0]
        for name, broken, why in (
                ("删一段", good.replace(segment, ""), "段的数目"),
                ("改字", good.replace("两样都留着", "两样都不留"), "和这一版书稿不一样"),
                ("换注", good.replace("硬饼干", "软饼干"), "AI 注对不上"),
                ("错图", good.replace(figures[0], cover), "图放错了"),
                ("封面", good.replace(cover, figures[0]), "封面"),
                ("导读", good.replace("第二段。", "第三段。"), "导读对不上"),
                ("目录换字", re.sub(r'(<a class="toc-link"[^>]*>)', r"\1改", good), "目录对不上"),
                ("注跳不回", good.replace('class="back-link"', 'class="gone"'), "跳不回来|跳转"),
                ("少声明", good.replace("本书由 AI 翻译", "本书", 1), "卷首"),
                ("外链", good.replace('href="#about"', 'href="https://example.invalid/"'), "通到外面"),
                ("脚本", good.replace("</body>", "<script>fetch('x')</script></body>"), "脚本和定好的不一样"),
                ("框", good.replace("</body>", "<iframe></iframe></body>"), "iframe"),
                ("断网", good.replace("default-src 'none'", "default-src *"), "不许联网")):
            with self.subTest(name):
                self.assertNotEqual(broken, good)
                path.write_text(broken, encoding="utf-8", newline="")
                with self.assertRaisesRegex(takeaway_check.CopyWrong, why):
                    self.check(store, "zh", "html", path)
        path.write_text(good, encoding="utf-8", newline="")
        self.assertTrue(self.check(store, "zh", "html", path))

    def test_a_broken_epub_and_a_missing_scan(self) -> None:
        store = self.small()
        path, _ = self.take(store, "scan", "epub")
        with zipfile.ZipFile(path) as pack:
            whole = [(i, pack.read(i)) for i in pack.infolist()]
        text_name = next(i.filename for i, data in whole if b'id="page-7"' in data)
        for name, change, why in (
                ("少一页扫描", lambda d: re.sub(rb'(?s)<figure class="scan" id="page-7".*?</figure>', b"", d), "整页扫描对不上|没有落处"),
                ("不是 XML", lambda d: d.replace(b"</body>", b"<p></body>"), "不是合格的 XML")):
            with self.subTest(name):
                broken = self.out / "坏.epub"
                with zipfile.ZipFile(broken, "w") as pack:
                    for info, data in whole:
                        pack.writestr(info, change(data) if info.filename == text_name else data)
                with self.assertRaisesRegex(takeaway_check.CopyWrong, why):
                    self.check(store, "scan", "epub", broken)

    def test_missing_basis_never_exports(self) -> None:
        store = self.small()
        store.conn.execute("DELETE FROM adopted_versions WHERE artifact_kind='web_basis'")
        for content, fmt in SIX:
            with self.assertRaisesRegex(ValueError, "制作依据"):
                self.take(store, content, fmt, version="v0001")
        self.assertEqual(list(self.out.iterdir()), [])


class TestNothingIsBroken(TakeCase):
    def test_same_name_low_room_and_writes_that_fail(self) -> None:
        store = self.small()
        first, _ = self.take(store, "zh", "html")
        first.write_bytes(b"mine")  # 读者自己的东西，占着这个名字
        self.assertEqual(self.take(store, "zh", "html")[0].name, "小书 v0001 纯中文（2）.html")
        self.assertEqual(first.read_bytes(), b"mine")
        kept = digests(self.out)
        usage = shutil.disk_usage(self.out)

        def half_then(error: BaseException) -> Any:
            def write(doc: Any, fmt: str, temp: Path) -> None:
                if export_files.is_folder(doc.content, fmt):
                    temp.mkdir()
                    (temp / "index.html").write_bytes(b"half")
                else:
                    temp.write_bytes(b"half")
                raise error

            return mock.patch.object(export_files, "write", write)

        for content, fmt in (("zh", "epub"), ("zh", "html"), ("scan", "html")):
            with self.subTest(content=content, fmt=fmt):
                with mock.patch.object(shutil, "disk_usage", return_value=usage._replace(free=takeaway.ROOM_LEAST)), \
                        self.assertRaisesRegex(ValueError, "放不下"):
                    self.take(store, content, fmt)
                with half_then(OSError(errno.ENOSPC, "No space left")), self.assertRaisesRegex(ValueError, "磁盘已满"):
                    self.take(store, content, fmt)
                with mock.patch.object(takeaway.os, "rename", side_effect=PermissionError()), self.assertRaisesRegex(ValueError, "占用"):
                    self.take(store, content, fmt)
                with half_then(KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
                    self.take(store, content, fmt)
                self.assertEqual(digests(self.out), kept)
        with self.assertRaisesRegex(ValueError, "自己的文件夹"):
            takeaway.take(store, Path(store.book_dir) / "web", content="zh", fmt="epub")

    def test_a_path_too_long_is_said_before_writing(self) -> None:
        store = self.small(title="很长的书名" * 8)
        base = len(str(self.out.resolve()))
        with mock.patch.object(takeaway, "LONGEST_PATH", base + 50):  # 书名缩短了还放得下
            path, _ = self.take(store, "zh", "epub")
            self.assertLessEqual(len(str(path)), base + 50)
            self.assertIn("v0001 纯中文", path.name)
        with mock.patch.object(takeaway, "LONGEST_PATH", base + 20), self.assertRaisesRegex(ValueError, "太长"):
            self.take(store, "scan", "html")
        self.assertEqual(len(list(self.out.iterdir())), 1)

    @unittest.skipUnless(os.name == "nt", "只读的文件夹照 Windows 的权限试")
    def test_a_folder_that_may_not_be_written(self) -> None:
        store = self.small()
        locked = self.out / "只读"
        locked.mkdir()
        (locked / "旧的.txt").write_text("原来就有", encoding="utf-8")
        user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["icacls", str(locked), "/deny", f"{user}:(WD,AD)"], capture_output=True, check=True)
        try:
            for content, fmt in (("zh", "epub"), ("scan", "html")):
                with self.subTest(content=content, fmt=fmt), self.assertRaisesRegex(ValueError, "不允许写入"):
                    takeaway.take(store, locked, content=content, fmt=fmt)
        finally:
            subprocess.run(["icacls", str(locked), "/remove:d", user], capture_output=True, check=True)
        self.assertEqual([p.name for p in locked.iterdir()], ["旧的.txt"])

    def test_a_damaged_version_is_never_taken(self) -> None:
        store = self.small()
        page = self.web(store) / "pages" / "page-0002.png"
        good = page.read_bytes()
        page.write_bytes(good + b"x")
        broken = digests(self.web(store))
        for content, fmt in SIX:
            with self.subTest(content=content, fmt=fmt), self.assertRaisesRegex(ValueError, "坏了.*page-0002"):
                self.take(store, content, fmt)
        self.assertEqual((list(self.out.iterdir()), digests(self.web(store))), ([], broken))
        page.write_bytes(good)
        self.assertEqual(takeaway.look(store)["problem"], "")

    def test_too_big_for_one_page(self) -> None:
        store = self.small()
        with mock.patch.object(takeaway, "TOO_BIG", 2000):
            why = {(x["content"], x["format"]): x["why_not"] for x in takeaway.look(store)["choices"]}
            self.assertEqual([k for k, v in why.items() if v], [("zh", "html"), ("source", "html")])
            with self.assertRaisesRegex(ValueError, "多数浏览器难以打开"):
                self.take(store, "zh", "html")


class TestTheTextFirst(TextCase):
    """先读的正文：照样带得走，写明缺什么；没有另抄整张原页也不要紧，扫描图取书内原件，那一版一个字节不动。"""

    def test_every_way_says_what_it_lacks(self) -> None:
        self.open_noted()
        from xinyiju import e_publish
        e_publish.settle_text(self.store)
        folder = self.web(copy_pages=False).index_path.parent
        out = self.tmp / "取"
        out.mkdir()
        before, had = self.ledger(), digests(folder)
        lacking = ["AI 注还没有办齐，不在这一份里", "导读还没有办齐，不在这一份里"]
        sheet = takeaway.look(self.store)
        self.assertEqual((sheet["scope"], sheet["problem"], sheet["lacking"]), ("正文", "", lacking))
        for content, fmt in SIX:
            with self.subTest(content=content, fmt=fmt):
                got = takeaway.take(self.store, out, content=content, fmt=fmt)
                self.assertIn("还没有办齐", got["said"])
                self.assertTrue({"AI 注 0 条", "导读 0 段"} <= set(got["checked"]), got["checked"])
                self.assertIn("选了的AI 注、导读还没有办齐", text_of(Path(got["taken"])))
        self.assertEqual((digests(folder), self.ledger()), (had, before))


class TestEditsAndTwoWaysIn(ReviseBook):
    def closed(self) -> tuple[Path, str]:
        folder, book_id = self.tmp / "revise", self.store.get_book_meta()["book_id"]
        self.disp.close()
        self.fake.close()
        self.store.close()
        own_home(self.addCleanup)
        return folder, book_id

    def test_each_version_is_what_it_was_then(self) -> None:
        """改过、退回过：导出的是点名的那一版，各版各对各的。"""
        self.opened()
        out = self.tmp / "取"
        out.mkdir()
        sid = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["role"] == "正文" and self.now.states[s["segment_id"]].translation_version_id)
        was = self.words(sid)
        self.change(sid, was + "天很冷。")
        changed = self.make().web_version
        read = lambda version: text_of(Path(takeaway.take(self.store, out, content="zh", fmt="epub", version=version)["taken"]))  # noqa: E731
        self.assertNotIn("天很冷。", read("v0001"))
        self.assertIn("天很冷。", read(changed))
        self.assertIn("天很冷。", read(None))
        from xinyiju import r_make
        r_make.undo(self.store, 1)
        undone = self.make().web_version
        self.assertNotIn("天很冷。", read(undone))
        self.assertIn("天很冷。", read(changed))

    def test_workbench_flow_remembers_the_place(self) -> None:
        self.opened()
        spot = self.tmp / "我的 书 带空格"
        spot.mkdir()
        sent = lambda s: [tuple(r) for r in s.conn.execute("SELECT * FROM send_attempts ORDER BY rowid")]  # noqa: E731
        before = sent(self.store)
        folder, book_id = self.closed()
        web = digests(folder / "web")
        desk, here = workbench.Desk(workbench.Shelf(self.tmp)), {"book": "revise", "book_id": book_id}
        wanted = {"content": "zh", "format": "html"}
        asked: list[tuple[Any, ...]] = []

        def window(*places: Any) -> Any:
            return mock.patch.object(takeaway, "pick", side_effect=lambda how, title, start: asked.append((how, title, start)) or places[len(asked) - 1])

        self.assertEqual(len(desk.ask({"what": "takeaway", **here})["choices"]), 6)
        with window(None, folder / "web", spot, spot):
            self.assertIsNone(desk.do({"action": "take_place", **here, **wanted})["place"])
            with self.assertRaisesRegex(workbench.Refused, "自己的文件夹"):
                desk.do({"action": "take_place", **here, **wanted})
            place = desk.do({"action": "take_place", **here, **wanted, "how": "type"})["place"]
            self.assertEqual((place["folder"], place["form"], place["room"]["ok"], list(spot.iterdir())), (str(spot), "一个文件", True, []))
            got = desk.do({"action": "take_away", **here, **wanted, "place": place["id"]})
            self.assertEqual((got["name"], got["folder"]), (place["file"], str(spot)))
            self.assertLessEqual(got["bytes"], place["reserve"])
            with mock.patch.object(takeaway.subprocess, "Popen") as opened:
                desk.do({"action": "take_reveal", **here, "id": got["id"]})
            if os.name == "nt":
                opened.assert_called_once_with(f'explorer /select,"{got["taken"]}"')
            again = workbench.Desk(workbench.Shelf(self.tmp))  # 关掉工作台重开，还从上回那里起
            again.do({"action": "take_place", **here, **wanted})
        self.assertEqual(asked[-1][2], spot)
        self.assertIn("选的是文件夹，不是文件", asked[0][1])
        for bad in ({"kind": "zip"}, {"content": "zh"}, {"content": "zh", "format": "pdf"}, {"content": [], "format": "epub"}):
            with self.subTest(bad=bad), self.assertRaises(workbench.Refused):
                desk.do({"action": "take_away", **here, **bad})
        with self.assertRaisesRegex(workbench.Refused, "已经失效"):
            desk.do({"action": "take_away", **here, **wanted, "place": str(spot)})
        self.assertEqual(digests(folder / "web"), web)
        with book_app.reading(folder) as store:
            self.assertEqual(sent(store), before)

    def test_command_line_and_the_old_wording(self) -> None:
        self.opened()
        out = self.tmp / "取"
        out.mkdir()
        folder, _ = self.closed()
        code, said = f.command("带走", folder)
        self.assertEqual(code, 0, said)
        for words in ("纯中文 · EPUB", "中文加整页扫描 · HTML", "中文加原文 · HTML", "不能接着翻译"):
            self.assertIn(words, said)
        for old in (("--样", "网页"), ("--样", "压缩包"), ("--带上图", "U0001")):
            code, said = f.command("带走", folder, "--到", out, *old)
            self.assertEqual(code, 2, said)
            self.assertIn("撤下", said)
        self.assertEqual(f.command("带走", folder, "--到", out)[0], 2)
        self.assertEqual(list(out.iterdir()), [])
        code, said = f.command("带走", folder, "--到", out, "--内容", "原文", "--类型", "html", "--名", "敲的")
        self.assertEqual((code, [p.name for p in out.iterdir()]), (0, ["敲的.html"]), said)
        self.assertEqual(f.command("带走", folder, "--到", out, "--内容", "纯中文", "--类型", "EPUB", "--版", "v0009")[0], 2)


@unittest.skipUnless(os.name == "nt", "本机小窗只在 Windows 上有")
class TestWritingTheFolderByHand(unittest.TestCase):
    def test_only_a_real_folder_closes_the_window(self) -> None:
        """真开写路径的小窗，用窗口自己的键盘事件：写错留在窗里说明，改对才关；取消交回空。带引号的照样认。"""
        import tkinter

        good = make_temp_dir("写的 地方_")
        self.addCleanup(rmtree_safe, good)
        said: list[str] = []

        def drive(*steps: Any) -> str:
            root = tkinter.Tk()
            find = lambda kind, at=None: [w for w in (at or root).winfo_children() for w in ([w] if w.winfo_class() == kind else find(kind, w))]

            def next_(left: tuple[Any, ...]) -> None:
                line = find("TEntry")[0]
                root.update()
                line.focus_force()  # 窗口显示出来以前，按键事件没有地方去
                root.update()
                if left[0] is None:
                    next(b for b in find("TButton") if b["text"] == "取消").invoke()
                    return
                line.delete(0, "end")
                line.insert(0, left[0])
                line.event_generate("<Return>")
                if len(left) > 1:  # 窗还在，说为什么
                    said.append(find("TLabel")[1]["text"])
                    root.after(20, next_, left[1:])

            root.after(50, next_, steps)
            return pick._typed(root, "写一个文件夹", str(good))

        self.assertEqual(drive("", str(good / "没有"), f'"{good}"'), str(good))
        self.assertEqual([("还没有写" in said[0]), ("没有这个文件夹" in said[1]), len(said)], [True, True, 2])
        self.assertEqual(drive(None), "")


class Watched(browsing.Page):
    """记下页面要过哪些地址。"""

    def __init__(self, port: int, path: str) -> None:
        self.asked: list[str] = []
        super().__init__(port, path)
        self.call("Network.enable")

    def _read(self) -> dict[str, Any]:
        got = super()._read()
        if got.get("method") == "Network.requestWillBeSent":
            self.asked.append(got["params"]["request"]["url"])
        return got


@unittest.skipIf(browsing.EDGE is None, "这台机器没有 Edge，导出的网页没有在浏览器里验")
class TestOpenedFarFromTheBook(TakeCase):
    """三种网页各放在空文件夹里，书整夹搬走、不起后台读它，打开点一遍。"""

    def test_all_three_open_without_the_book(self) -> None:
        store = self.small()
        places = {content: self.take(store, content, "html")[0] for content in takeaway.CONTENTS}
        store.close()
        folder = Path(store.book_dir)
        shutil.move(folder, folder.with_name("搬走的书"))
        shelf = self.out / "空架"
        shelf.mkdir()
        own_home(self.addCleanup)
        with mock.patch.object(browsing, "Page", Watched):
            page = browsing.Browser(self.addCleanup, workbench.Desk(workbench.Shelf(shelf))).page
        for content, made in places.items():
            entry = made / "index.html" if made.is_dir() else made
            with self.subTest(content):
                page.call("Page.navigate", url="about:blank")
                page.asked.clear()
                page.troubles.clear()
                page.size(1100, 800)
                page.call("Page.navigate", url=entry.as_uri())
                page.wait("document.readyState === 'complete' && location.href.startsWith('file:') && document.querySelector('.seg')")
                shown = json.loads(page.run("""JSON.stringify({
                    images: [...document.querySelectorAll('img')].map((i) => i.complete && i.naturalWidth > 0),
                    dead: [...document.querySelectorAll('a[href^="#"]')].filter((a) => !document.getElementById(a.getAttribute('href').slice(1))).length})"""))
                self.assertTrue(shown["images"] and all(shown["images"]) and shown["dead"] == 0, shown)
                page.run("document.querySelector('a.ref').click()")  # 点注号浮出
                self.assertTrue(page.run("!document.querySelector('.note-panel').hidden && Boolean(document.querySelector('.note-panel .note-head'))"))
                page.run("document.querySelector('.panel-go').click()")  # 到书末，再跳回来
                self.assertTrue(page.run("Boolean(document.querySelector(location.hash)?.matches('.note'))"))
                page.run("document.querySelector(location.hash).querySelector('.back-link').click()")
                self.assertTrue(page.run("location.hash.startsWith('#ref-')"))
                for width in (320, 1100):
                    page.size(width)
                    self.assertLessEqual(page.run("document.documentElement.scrollWidth"), width)
                outside = [u for u in page.asked if not u.startswith(("data:", entry.parent.as_uri(), "about:"))]
                self.assertEqual((outside, page.troubles), ([], []))


if __name__ == "__main__":
    unittest.main()
