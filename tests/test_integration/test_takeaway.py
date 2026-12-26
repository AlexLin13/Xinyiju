"""带走：一个网页、完整压缩包、现成整夹。真写盘，书搬走以后用真浏览器断网打开；写不成的几种都要原样不动。

十页小书装满了少见情形（没抄出来的页、空白页、没译成、看不清、表、尖括号），预期是手写的；海港小书有真走完的 AI 注和导读。
"""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.e_web_books import save_translation, small_book
from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import ReviseBook
from tests.test_integration import test_reader_browser as browsing
from tests.test_integration.test_text_first import TextCase
from tests.test_web.test_reader import own_home, publish
from xinyiju import book_app, e_publish, e_store, n_state, pick, takeaway, takeaway_check, workbench

NOTES = (n_state.Note("A0001", "U0002", "面包", "这里的“面包”指船上的硬饼干。", 1, "AI"),)
GUIDE = n_state.Guide(("导读头一段 <script>alert(1)</script>。", "第二段。"), 1, "AI")
SAID = {"AI 注": "按委托加了 1 条", "导读": "有，放在卷首"}


def digests(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


class TakeCase(unittest.TestCase):
    def expanded_page(self) -> None:
        from tests.e_web_books import SMALL_BOOK_PAGES, book_template
        with mock.patch("tests.e_web_books.book_template", side_effect=lambda _, build: book_template("扩边整页", build)), mock.patch.dict(SMALL_BOOK_PAGES["p5"][1], box=[0.01, 0.01, 0.99, 0.99]), mock.patch.dict(
                SMALL_BOOK_PAGES["p9"][0], box=[0, 0, 1, 1]):
            store = self.small()
            got = takeaway.take(store, self.out, with_figures=["U0015", "U0009"])
            self.assertIn("图 0 处", got["checked"])
            e_publish.set_figure_mode(store, "U0009", "整页")
            e_publish.set_figure_mode(store, "U0009", "裁图")
            self.assertIn("图 0 处", takeaway.take(store, self.out, version="v0001")["checked"])

    def setUp(self) -> None:
        self.out = make_temp_dir("取走_")
        self.addCleanup(rmtree_safe, self.out)

    def small(self, **modes: str) -> Any:
        book = small_book(self.addCleanup)
        book.figure_modes.update(modes)
        publish(book, notes=NOTES, guide=GUIDE, said=SAID)
        self.record = book.store.get_adopted_artifact("v0001", artifact_kind="web_version").content
        return book.store

    def web(self, store: Any) -> Path:
        return e_store.web_dir(store) / "v0001"


class TestWhatIsInside(TakeCase):
    def test_missing_basis_never_exports(self) -> None:
        store = self.small()
        store.conn.execute("DELETE FROM adopted_versions WHERE artifact_kind='web_basis'")
        for kind in ("one_file", "zip", "folder"):
            with self.assertRaisesRegex(takeaway.CannotTake, "制作依据"):
                takeaway.take(store, self.out, version="v0001", kind=kind)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_expanded_page(self) -> None:
        self.expanded_page()
        from xinyiju.page_images import PageImageConfig, PdfPageInfo, figure_share
        for side in (1000, 2000):
            config = PageImageConfig(page_image_long_side_px=side, crop_scale_factor=1)
            page = PdfPageInfo(1, 500, 500, 0)
            for right, share in ((0.769, 0.799), (0.770, 0.8), (0.771, 0.801)):
                self.assertEqual(figure_share([0, 0, right, 1], page, config), share)


    def test_one_page_has_all_the_words_and_no_original_page(self) -> None:
        store = self.small(U0009="整页")
        before = (digests(self.web(store)), store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0])
        with book_app.reading(Path(store.book_dir)) as only_reading:  # 库开成只许读也做得成：带走不写书
            sheet = takeaway.look(only_reading)
            got = takeaway.take(only_reading, self.out)
        one = sheet["kinds"][0]
        self.assertEqual((sheet["version"], one["kind"], one["recommended"], one["why_not"]), ("v0001", "one_file", True, ""))
        self.assertEqual([(x["what"], x["pages"], x["can_include"]) for x in one["left_out"]],
                         [("整页放的图", [5], False), ("没抄出来的页", [1, 3, 4, 10], False), ("书末原页", [7, 8], False),
                          ("整张原页", list(range(1, 11)), False)])
        path = Path(got["taken"])
        self.assertEqual((path.name, got["bytes"], [p.name for p in self.out.iterdir()]), ("小书 v0001.html", path.stat().st_size, ["小书 v0001.html"]))
        self.assertLessEqual(got["bytes"], one["bytes"])
        self.assertEqual(got["checked"], ["正文 15 段和书稿一字不差", "原注 5 条", "AI 注 1 条", "导读 2 段", "目录 1 条", "图 1 处", "没有外链，断网也能看"])
        html = path.read_text(encoding="utf-8")
        # 译文、原注、没译成那一段的原文、AI 注、导读都在；尖括号照字显示，不成了标签
        for words in ('〔假译〕盐 &amp; &lt;b&gt;面包<a class="ref ai"', "&lt;/b&gt;，&amp;c.", "〔假译〕没有人指到这里。", "这一段没有译成", "A plain note.", "这里的“面包”指船上的硬饼干。",
                      "导读头一段 &lt;script&gt;alert(1)&lt;/script&gt;。", "原书第 3 页没有抄出来", "这里原来放的是原书第 5 页的整页图，这一份没有带。",
                      "没抄出来的 4 页（原书第 1、3–4、10 页），原位写明，看不到原页", "不能当作匿名的", "拿它不能接着翻译"):
            self.assertIn(words, html)
        # 整张原页、别段的原文对照、库里的旧译、书外的地址都不在
        for words in ("pages/", "figures/", "Nobody read his", "They kept them dry", "这一条旧译不该在网页上出现", "看原书第", "http:", "https:", "file:"):
            self.assertNotIn(words, html)
        self.assertEqual((html.count("data:image/png;base64,"), html.count("<script>")), (1, 1))
        self.assertEqual(before, (digests(self.web(store)), store.conn.execute("SELECT MAX(version_id) FROM artifact_versions").fetchone()[0]))

    def test_what_was_left_untranslated_keeps_its_original_words(self) -> None:
        """出版页这类定了不译的，收在书末放原文；单文件里照样在，不当成混进来的原文对照。"""
        book = small_book(self.addCleanup)
        book.states["U0012"] = {"state": "不译", "translation_version_id": None}
        publish(book, aside=frozenset({"U0012"}))
        html = Path(takeaway.take(book.store, self.out)["taken"]).read_text(encoding="utf-8")
        tail = html.partition("没有译的部分")[2]
        self.assertIn("The mate wrote it all down.", tail)
        self.assertNotIn("大副全都记了下来", html)
        self.assertNotIn("Nobody read his", html)

    def test_pack_and_folder_hold_every_file_of_that_version(self) -> None:
        store = self.small()
        want = self.record["files"]
        packed = takeaway.take(store, self.out, kind="zip")
        with zipfile.ZipFile(packed["taken"]) as pack:
            pack.extractall(self.out / "解开")
        top = self.out / "解开" / "小书 v0001"
        had = digests(top)
        self.assertEqual(set(had) - set(want), {"说明.txt", "清单.json", "定位.json"})
        self.assertEqual({k: had[k] for k in want}, want)
        listed = json.loads((top / "清单.json").read_text(encoding="utf-8"))
        self.assertEqual(listed["文件"], {k: v for k, v in had.items() if k != "清单.json"})
        where = {x["段"]: x for x in json.loads((top / "定位.json").read_text(encoding="utf-8"))}
        self.assertEqual((where["U0011"]["位置"], where["U0011"]["原书第几页"]), ("index.html#s-11", [5, 6]))  # 跨页的那一段
        self.assertIn('id="s-11" data-seg="U0011"', (top / "index.html").read_text(encoding="utf-8"))
        self.assertIn("先把整个压缩包解压", (top / "说明.txt").read_text(encoding="utf-8"))
        copied = Path(takeaway.take(store, self.out, kind="folder")["taken"])
        self.assertEqual((copied.name, digests(copied)), ("小书 v0001", want))

    def test_a_crop_as_big_as_the_page_needs_a_yes(self) -> None:
        store = self.small()
        with mock.patch.object(takeaway, "NEARLY_WHOLE", 0.15):  # U0009 占 0.18，U0015 占 0.16
            rows = [x for x in takeaway.look(store)["kinds"][0]["left_out"] if x["can_include"]]
            self.assertEqual([(x["id"], x["pages"]) for x in rows], [("U0009", [5]), ("U0015", [9])])
            self.assertIn("图 0 处", takeaway.take(store, self.out, name="没点头")["checked"])
            got = takeaway.take(store, self.out, name="点了头", with_figures=["U0015"])
            self.assertIn("图 1 处", got["checked"])
            self.assertEqual([x["id"] for x in got["left_out"] if x["can_include"]], ["U0009"])
            with self.assertRaisesRegex(ValueError, "不是这一版里的图"):
                takeaway.look(store, with_figures=["U0002"])


class TestNothingIsBroken(TakeCase):
    def left(self) -> dict[str, str]:
        return digests(self.out)

    def test_same_name_low_room_read_only_and_a_write_cut_short(self) -> None:
        store = self.small()
        first = Path(takeaway.take(store, self.out)["taken"])
        first.write_bytes(b"mine")  # 读者自己的东西，占着这个名字
        self.assertEqual(Path(takeaway.take(store, self.out)["taken"]).name, "小书 v0001（2）.html")
        self.assertEqual(first.read_bytes(), b"mine")
        kept = self.left()
        usage = shutil.disk_usage(self.out)
        for kind in takeaway.KINDS:
            with self.subTest(kind):
                with mock.patch.object(shutil, "disk_usage", return_value=usage._replace(free=takeaway.ROOM_LEAST)), \
                        self.assertRaisesRegex(ValueError, "放不下"):
                    takeaway.take(store, self.out, kind=kind)
                full = OSError(errno.ENOSPC, "No space left on device")
                with mock.patch.object(takeaway, "_settle", side_effect=full), self.assertRaisesRegex(ValueError, "盘满了"):
                    takeaway.take(store, self.out, kind=kind)
                self.assertEqual(self.left(), kept)
        real, wrote = takeaway._read, []

        def cut(taking: Any, name: str) -> bytes:
            wrote.append(name)
            if len(wrote) > 2:
                raise OSError(errno.EIO, "写到一半")
            return real(taking, name)

        with mock.patch.object(takeaway, "_read", cut), self.assertRaisesRegex(ValueError, "收掉了"):
            takeaway.take(store, self.out, kind="folder")
        self.assertEqual(self.left(), kept)
        with self.assertRaisesRegex(ValueError, "自己的文件夹"):
            takeaway.take(store, Path(store.book_dir) / "web")

    @unittest.skipUnless(os.name == "nt", "只读的文件夹照 Windows 的权限试")
    def test_a_folder_that_may_not_be_written(self) -> None:
        store = self.small()
        locked = self.out / "只读"
        locked.mkdir()
        (locked / "旧的.txt").write_text("原来就有", encoding="utf-8")
        user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["icacls", str(locked), "/deny", f"{user}:(WD,AD)"], capture_output=True, check=True)
        try:
            for kind in takeaway.KINDS:
                with self.subTest(kind), self.assertRaisesRegex(ValueError, "不许写"):
                    takeaway.take(store, locked, kind=kind)
        finally:
            subprocess.run(["icacls", str(locked), "/remove:d", user], capture_output=True, check=True)
        self.assertEqual([p.name for p in locked.iterdir()], ["旧的.txt"])

    def test_a_damaged_version_is_never_taken(self) -> None:
        store = self.small()
        page = self.web(store) / "pages" / "page-0002.png"
        good = page.read_bytes()
        page.write_bytes(good + b"x")
        broken = digests(self.web(store))
        for kind in takeaway.KINDS:
            with self.subTest(kind), self.assertRaisesRegex(ValueError, "坏了.*page-0002"):
                takeaway.take(store, self.out, kind=kind)
        self.assertEqual((self.left(), digests(self.web(store))), ({}, broken))
        page.unlink()
        self.assertRegex(takeaway.look(store)["problem"], "坏了.*page-0002")
        page.write_bytes(good)
        self.assertEqual(takeaway.look(store)["problem"], "")

    def test_the_checker_catches_what_must_not_be_there(self) -> None:
        """核对的那一方自己看得出：夹带整页、外链、多出来的脚本、原文、改过的字、少的注。"""
        store = self.small()
        path = Path(takeaway.take(store, self.out)["taken"])
        good = path.read_text(encoding="utf-8")
        images = re.findall(r'src="data:image/png;base64,([^"]+)"', good)
        whole = base64.b64encode((self.web(store) / "pages" / "page-0005.png").read_bytes()).decode()
        for name, old, new, why in (
                ("整页", images[0], whole, "整张原页"),
                ("外链图", f'src="data:image/png;base64,{images[0]}"', 'src="https://example.invalid/a.png"', "不是写在这个文件里"),
                ("外链", 'href="#s-1"', 'href="https://example.invalid/"', "通到外面"),
                ("脚本", "</body>", "<script>fetch('x')</script></body>", "脚本和定好的不一样"),
                ("框", "</body>", "<iframe></iframe></body>", "iframe"),
                ("事件", '<section class="this-copy">', '<section class="this-copy" onclick="x()">', "onclick"),
                ("改字", "两样都留着", "两样都不留", "和这一版书稿不一样"),
                ("原文", "〔假译〕大副全都记了下来。</div>", "〔假译〕大副全都记了下来。</div><div>The mate wrote it all down.</div>", "原文也带进来"),
                ("断网", "default-src 'none'", "default-src *", "不许联网")):
            with self.subTest(name):
                self.assertIn(old, good)
                path.write_text(good.replace(old, new, 1), encoding="utf-8", newline="")
                with self.assertRaisesRegex(takeaway_check.CopyWrong, why):
                    takeaway_check.one_file(store, self.record, path, left=set(), script=takeaway.SCRIPT)

    def test_too_big_goes_to_the_pack(self) -> None:
        store = self.small()
        with mock.patch.object(takeaway, "BIG", 1000):
            kinds = {x["kind"]: x for x in takeaway.look(store)["kinds"]}
            self.assertEqual([k for k, x in kinds.items() if x["recommended"]], ["zip"])
            self.assertIn("建议改带完整压缩包", kinds["one_file"]["words"])
            self.assertEqual((kinds["one_file"]["why_not"], kinds["zip"]["bytes_open"]), ("", sum(p.stat().st_size for p in self.web(store).rglob("*") if p.is_file())))
            with mock.patch.object(takeaway, "TOO_BIG", 2000), self.assertRaisesRegex(ValueError, "多数浏览器打不动"):
                takeaway.take(store, self.out)


class TestTheTextFirst(TextCase):
    """先读的正文：照样带得走，写明缺什么；没有另抄的整张原页，整包、整夹以前先补齐，补不齐就不交。"""

    def setUp(self) -> None:
        super().setUp()
        self.open_noted()
        e_publish.settle_text(self.store)
        self.folder = self.web(copy_pages=False).index_path.parent
        self.out = self.tmp / "取"
        self.out.mkdir()

    def test_every_kind_says_what_it_lacks_and_packs_get_their_pages(self) -> None:
        before, page = self.ledger(), (self.folder / "index.html").read_bytes()
        self.assertFalse((self.folder / "pages").exists())
        sheet = takeaway.look(self.store)
        lacking = ["AI 注还没有办齐，不在这一份里", "导读还没有办齐，不在这一份里"]
        self.assertEqual((sheet["version"], sheet["scope"], sheet["problem"], sheet["lacking"]), ("v0001", "正文", "", lacking))
        kinds = {x["kind"]: x for x in sheet["kinds"]}
        for x in kinds.values():
            self.assertIn("AI 注还没有办齐", x["words"])
            self.assertNotIn("导读", "".join(x["contents"]))
        self.assertFalse((self.folder / "pages").exists(), "只看单子，不抄")

        one = takeaway.take(self.store, self.out)
        self.assertFalse((self.folder / "pages").exists(), "单文件用不着整张原页")
        html = Path(one["taken"]).read_text(encoding="utf-8")
        self.assertIn("选了的AI 注、导读还没有办齐，不在这一份里", html)
        self.assertTrue({"AI 注 0 条", "导读 0 段"} <= set(one["checked"]), one["checked"])
        self.assertIn("还没有办齐", one["said"])

        for kind in ("folder", "zip"):
            with self.subTest(kind):
                made = takeaway.take(self.store, self.out, kind=kind)
                self.assertIn("整张原页 8 张", made["checked"])
                self.assertEqual(made["bytes"] if kind == "folder" else 0, kinds["folder"]["bytes"] if kind == "folder" else 0)
        self.assertEqual(digests(self.out / "海港书 v0001"), digests(self.folder))
        self.assertEqual(((self.folder / "index.html").read_bytes(), self.ledger()), (page, before))

    def test_a_folder_without_its_pages_is_not_handed_over(self) -> None:
        record = self.store.get_adopted_artifact("v0001", artifact_kind="web_version").content
        for kind in ("folder", "zip"):
            with self.subTest(kind), mock.patch.object(e_store, "fill_pages", return_value=0), self.assertRaisesRegex(ValueError, "没有写成|没有带走"):
                takeaway.take(self.store, self.out, kind=kind)
        with mock.patch.object(e_store, "fill_pages", side_effect=e_store.WebNoRoom("盘满了，原页图没有抄齐")), \
                self.assertRaisesRegex(ValueError, "没有抄齐。没有带走"):
            takeaway.take(self.store, self.out, kind="folder")
        self.assertEqual(list(self.out.iterdir()), [])
        with self.assertRaisesRegex(takeaway_check.CopyWrong, "对不上清单.*pages/"):  # 核的那一方自己也认得出：先读版原样的夹子少八张原页
            takeaway_check.folder(record, self.folder)


class TestTwoWaysIn(ReviseBook):
    def test_workbench_and_command_do_the_same(self) -> None:
        self.opened()
        folder, out = self.tmp / "revise", self.tmp / "取"
        out.mkdir()
        book_id = self.store.get_book_meta()["book_id"]
        self.disp.close()
        self.fake.close()
        self.store.close()
        own_home(self.addCleanup)
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        here = {"book": "revise", "book_id": book_id}
        seen = desk.ask({"what": "takeaway", **here})
        self.assertEqual([x["kind"] for x in seen["kinds"]], ["one_file", "zip", "folder"])
        with mock.patch.object(takeaway, "_chosen", side_effect=[None, out]):
            self.assertIsNone(desk.do({"action": "take_away", **here})["taken"])
            got = desk.do({"action": "take_away", **here})
        with self.assertRaises(workbench.Refused):
            desk.do({"action": "take_away", **here, "kind": "epub"})
        code, said = f.command("带走", folder)
        self.assertEqual(code, 0, said)
        for words in ("一个网页（建议）", "完整压缩包", "现成整夹", "不能接着翻译"):
            self.assertIn(words, said)
        code, said = f.command("带走", folder, "--到", out, "--名", "敲的")
        self.assertEqual((code, (out / "敲的.html").read_bytes()), (0, Path(got["taken"]).read_bytes()), said)
        self.assertEqual(f.command("带走", folder, "--到", out, "--版", "v0009")[0], 2)

    def test_look_at_the_place_first_then_write(self) -> None:
        """选地方、看清楚、再写：说的名字就是写成的名字；取消、选错、手里的号不对都不写；全程没有新的发送。"""
        self.opened()
        folder, spot = self.tmp / "revise", self.tmp / "我的 书 带空格"
        spot.mkdir()
        sent = lambda s: [tuple(r) for r in s.conn.execute("SELECT * FROM send_attempts ORDER BY rowid")]
        book_id, before = self.store.get_book_meta()["book_id"], sent(self.store)
        self.assertTrue(before)
        self.disp.close()
        self.fake.close()
        self.store.close()
        own_home(self.addCleanup)
        whole = digests(folder / "web")
        desk, here = workbench.Desk(workbench.Shelf(self.tmp)), {"book": "revise", "book_id": book_id}
        other = self.tmp / "别的书"
        (other / "里面").mkdir(parents=True)
        (other / book_app.BookStore.DB_FILENAME).write_bytes(b"")
        (spot / f"{takeaway.TEMP_PREFIX}0123").write_bytes(b"half")
        asked: list[tuple[Any, ...]] = []

        def window(*places: Any) -> Any:
            return mock.patch.object(takeaway, "pick", side_effect=lambda how, title, start: asked.append((how, title, start)) or places[len(asked) - 1])

        with window(None, folder / "web", other / "里面", spot, spot, spot):
            self.assertIsNone(desk.do({"action": "take_place", **here})["place"])
            for words in ("自己的文件夹", "另一本书自己的文件夹"):
                with self.assertRaisesRegex(workbench.Refused, words):
                    desk.do({"action": "take_place", **here})
            for kind, how, form in (("one_file", "folder", "一个文件"), ("zip", "type", "一个文件"), ("folder", "folder", "一个文件夹")):
                with self.subTest(kind):
                    (spot / f"海港书 v0001{takeaway.TAILS[kind]}").write_bytes(b"mine")  # 名字早有人占着
                    place = desk.do({"action": "take_place", **here, "kind": kind, "how": how})["place"]
                    name = f"海港书 v0001（2）{takeaway.TAILS[kind]}"
                    self.assertEqual((place["file"], place["folder"], place["form"], place["exact"], place["room"]["ok"], place["left_over"]),
                                     (name, str(spot), form, kind == "folder", True, [f"{takeaway.TEMP_PREFIX}0123"]))
                    self.assertFalse((spot / name).exists(), "看清楚以前不写")
                    got = desk.do({"action": "take_away", **here, "kind": kind, "place": place["id"]})
                    made = spot / name
                    real = sum(p.stat().st_size for p in made.rglob("*") if p.is_file()) if kind == "folder" else made.stat().st_size
                    self.assertEqual((got["name"], got["folder"], got["bytes"]), (name, str(spot), real))
                    self.assertTrue(got["size"].startswith(f"{real:,} 字节（"))
                    self.assertLessEqual(real, place["reserve"])
                    self.assertEqual((spot / f"海港书 v0001{takeaway.TAILS[kind]}").read_bytes(), b"mine")
                    with mock.patch.object(takeaway.os, "startfile") as opened:
                        desk.do({"action": "take_reveal", **here, "id": got["id"]})
                    opened.assert_called_once_with(spot)
        self.assertEqual([how for how, _, _ in asked], ["folder", "folder", "folder", "folder", "type", "folder"])
        self.assertIn("选的是文件夹，不是文件", asked[0][1])
        self.assertEqual(asked[-1][2], spot, "重新选的时候从上回那里开始")
        files = digests(spot)
        for bad in ("没有这个号", str(spot), [], got["id"]):
            with self.subTest(bad), self.assertRaisesRegex(workbench.Refused, "不记得"):
                desk.do({"action": "take_away", **here, "place": bad})
        with self.assertRaisesRegex(workbench.Refused, "不记得"):
            desk.do({"action": "take_reveal", **here, "id": str(spot)})
        self.assertEqual((digests(spot), digests(folder / "web")), (files, whole))
        with book_app.reading(folder) as store:
            self.assertEqual(sent(store), before)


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


@unittest.skipIf(browsing.EDGE is None, "这台机器没有 Edge，带走的几样没有在浏览器里验")
class TestOpenedFarFromTheBook(ReviseBook):
    """每样各在一个空文件夹里，书整夹搬走、不起后台读它，断网打开。"""

    def test_all_three_open_without_the_book_or_the_net(self) -> None:
        self.opened()
        small = small_book(self.addCleanup)
        small.figure_modes["U0009"] = "整页"
        long_table = "\n".join("\t".join(f"第{r}行第{c}格" for c in range(1, 13)) for r in range(1, 61))  # 六十行、十二栏
        small.states["U0008"]["translation_version_id"] = save_translation(small.store, "U0008", long_table)
        publish(small, notes=NOTES, guide=GUIDE, said=SAID)
        places: dict[tuple[str, str], Path] = {}
        for name, store in (("海港", self.store), ("小书", small.store)):
            for kind in takeaway.KINDS:
                place = self.tmp / "别处" / f"{name}_{kind}"
                place.mkdir(parents=True)
                made = Path(takeaway.take(store, place, kind=kind)["taken"])
                if kind == "zip":
                    with zipfile.ZipFile(made) as pack:
                        pack.extractall(place)
                    made.unlink()
                    (made,) = place.iterdir()
                places[name, kind] = made if kind == "one_file" else made / "index.html"
        words = {s["segment_id"]: self.words(s["segment_id"]) for s in self.now.snapshot["segments"]
                 if self.now.states[s["segment_id"]].translation_version_id}
        self.disp.close()
        self.fake.close()
        self.store.close()
        small.store.close()
        for folder in (self.tmp / "revise", Path(small.store.book_dir)):
            shutil.move(folder, folder.with_name(f"搬走的{folder.name}"))
        shelf = self.tmp / "空架"
        shelf.mkdir()
        own_home(self.addCleanup)
        with mock.patch.object(browsing, "Page", Watched):
            page = browsing.Browser(self.addCleanup, workbench.Desk(workbench.Shelf(shelf))).page

        for (name, kind), entry in places.items():
            with self.subTest(name=name, kind=kind):
                page.call("Page.navigate", url="about:blank")
                page.asked.clear()
                page.troubles.clear()
                page.size(1100, 800)
                page.call("Page.navigate", url=entry.as_uri())
                page.wait("document.readyState === 'complete' && location.href.startsWith('file:') && document.querySelector('.seg')")
                shown = json.loads(page.run("""JSON.stringify({
                    text: Object.fromEntries([...document.querySelectorAll('.seg[data-seg]')].map((s) => {
                      const t = s.querySelector('.text')?.cloneNode(true);  // 没有说明文字的图没有这一层
                      if (!t) return [s.dataset.seg, null];
                      t.querySelectorAll('sup, .gap').forEach((x) => x.remove()); return [s.dataset.seg, t.textContent]; })),
                    toc: document.querySelectorAll('.toc-link').length, notes: document.querySelectorAll('.note.seg').length,
                    ai: document.querySelectorAll('.ai-note').length, guide: document.querySelectorAll('.guide-text').length,
                    lost: document.querySelectorAll('.lost').length,
                    figures: [...document.querySelectorAll('img.figure')].map((i) => i.complete && i.naturalWidth > 0),
                    dead: [...document.querySelectorAll('a[href^="#"]')].filter((a) => !document.getElementById(a.getAttribute('href').slice(1))).length,
                    pages: document.querySelectorAll('.page-index a').length})"""))
                if name == "海港":
                    marks = re.compile(r"\[\[[^\]]*\]\]")
                    self.assertEqual({k: v for k, v in shown["text"].items() if k in words}, {k: marks.sub("", v) for k, v in words.items()})
                    self.assertEqual([shown[k] for k in ("toc", "notes", "ai", "guide")], [2, 2, 3, 2])
                    self.ways_in_work(page)
                else:
                    self.assertEqual([shown[k] for k in ("toc", "notes", "ai", "guide", "lost")], [1, 5, 1, 2, 4])
                    self.assertEqual(shown["text"]["U0008"], long_table)
                    page.size(320)  # 宽表在自己的框里横着滚，页面不跟着宽
                    self.assertEqual(page.run("(() => { const t = document.querySelector('.text.table'); return "
                                              "[t.scrollWidth > t.clientWidth, document.documentElement.scrollWidth <= 320]; })()"), [True, True])
                    page.size(1100, 800)
                self.assertTrue(all(shown["figures"]) and shown["figures"] and shown["dead"] == 0, shown)
                self.assertEqual(shown["pages"], 0 if kind == "one_file" else 8 if name == "海港" else 10)  # 整张原页只在整包、整夹里
                if kind == "one_file":
                    self.one_file_works(page)
                else:  # 原页点得开、放得大
                    page.run("document.querySelector('a.page-link').closest('details')?.setAttribute('open', ''); document.querySelector('a.page-link').click()")
                    page.wait("document.querySelector('.viewer-body img')?.naturalWidth > 0")
                    page.run("document.querySelector('.viewer-body img').click()")
                    self.assertTrue(page.run("document.querySelector('.viewer-body').classList.contains('actual')"))
                outside = [u for u in page.asked if not u.startswith(("data:", places[name, kind].parent.as_uri(), "about:"))]
                self.assertEqual((outside, page.troubles), ([], []))

    def ways_in_work(self, page: Any) -> None:
        """卷首的导读、AI 注两处入口：点过去就看得见；导读收着的自己展开，三种带走的都一样，不靠脚本。"""
        self.assertFalse(page.run("document.querySelector('.guide-fold').open"))
        for target in ("guide", "ai-notes"):
            page.run(f"document.querySelector('.ways a[href=\"#{target}\"]').click()")
            page.wait(f"location.hash === '#{target}' && (() => {{ const r = document.getElementById('{target}').getBoundingClientRect(); "
                      "return r.height > 0 && r.top > -2 && r.top < innerHeight; })()")
        self.assertTrue(page.run("document.querySelector('.guide-fold').open"))
        page.run("document.querySelector('.ai-note .back-link').click()")
        self.assertTrue(page.run("Boolean(document.querySelector(location.hash)?.matches('.seg .ref.ai'))"))
        page.run("scrollTo(0, 0)")

    def one_file_works(self, page: Any) -> None:
        # 目录、注号点过去再跳回来；点图放大、键盘也行；窄窗不横着溢出
        page.run("document.querySelector('.toc-link').click()")
        self.assertTrue(page.run("location.hash.startsWith('#s-')"))
        page.run("document.querySelector('a.ref').click()")
        self.assertTrue(page.run("Boolean(document.querySelector(location.hash)?.matches('.note'))"))
        page.run("document.querySelector(location.hash).querySelector('.back-link').click()")
        self.assertTrue(page.run("location.hash.startsWith('#ref-')"))
        page.run("document.querySelector('img.figure').focus()")
        page.enter()
        self.assertTrue(page.run("document.querySelector('img.figure').classList.contains('actual')"))
        page.run("document.querySelector('img.figure').click()")
        self.assertFalse(page.run("document.querySelector('img.figure').classList.contains('actual')"))
        for width in (320, 760, 1100):
            page.size(width)
            self.assertLessEqual(page.run("document.documentElement.scrollWidth"), width)


if __name__ == "__main__":
    unittest.main()
