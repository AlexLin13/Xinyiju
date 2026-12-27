"""在程序里读成品：送出去的就是发布的那一版、哪些不送；读到哪里和排版；换了版次去哪一处。

不开浏览器，不起后台。页面本身在 tests/test_integration/test_reader_browser.py 里用真浏览器走一遍。
"""

from __future__ import annotations

import json
import os
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest import mock

from tests.e_web_books import WebBook, small_book
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import e_store, e_web, reader, workbench

NAME = "book"  # open_web_book 把书放在临时目录的 book 里，那个临时目录就当书架


def publish(book: WebBook, production: str = "M0001", edit: Any = None, extra: dict | None = None, **more: Any) -> str:
    """照产品的两步把小书出成一版网页。edit 改一改要发布的文件、extra 多记几段，只给摆大书用。"""
    files = e_web.build_web(book.store, book.snapshot, book.states, title=book.title, figure_modes=book.figure_modes,
                            page_config=book.page_config, **book.laid(), **more)
    if edit:
        files = edit(files)
    from dataclasses import asdict
    from xinyiju import r_state
    def save(kind, key, content):
        return book.store.save_and_adopt_artifact(artifact_id=key, artifact_kind=kind, content=content)

    def kept(kind, key, content):  # 过登记处的校验再存，字段和办出来的一样齐
        return book.store.save_program_artifact(artifact_id=key, artifact_kind=kind, content=content)

    draft = book.snapshot["snapshot_version_id"]
    notes = [[n.note_id, kept("ai_note", n.note_id, {
        "note_id": n.note_id, "segment_id": n.segment_id, "quote": n.quote, "text": n.text, "by": n.by, "state": "在用", "why": "",
        "translation_version_id": book.states[n.segment_id]["translation_version_id"], "draft_version_id": draft, "verdict_version_id": 0})]
        for n in more.get("notes", ())]  # 样书没有复审记录，verdict 记 0
    guide = kept("guide_text", "book", {
        "paragraphs": list(more["guide"].paragraphs), "why_not": "", "by": more["guide"].by, "name_table_version_id": None,
        "draft_version_id": draft, "verdict_version_id": None}) if more.get("guide") else None
    # 目录以外，题名区、书末那两句也和办出来的依据一样钉住
    pinned = {**({"题名区": book.front} if book.front else {}), **({"注和导读的交代": more["said"]} if more.get("said") else {})}
    save("web_basis", production, {"production_id": production, "draft_version_id": book.snapshot["snapshot_version_id"], "revision": 0,
        "title": book.title, "states": book.states, "figures": book.figure_modes, "marks": {}, "aside": sorted(more.get("aside", ())),
        "basis": {"注": notes, "导读": guide, "目录": book.outline, **pinned}, "pointers": r_state.pointers(book.store), "closed_gaps": [], "page_config": asdict(book.page_config)})
    return e_store.publish_web(
        book.store, e_store.stage_web(book.store, files), production_id=production,
        snapshot_version_id=book.snapshot["snapshot_version_id"], segments={**book.states, **(extra or {})}, figures=book.figure_modes)


def shelved(add_cleanup: Any) -> tuple[WebBook, workbench.Desk, dict[str, str]]:
    """一本出过 v0001 的小书和它所在的书架。"""
    book = small_book(add_cleanup)
    publish(book)
    desk = workbench.Desk(workbench.Shelf(Path(book.store.book_dir).parent))
    return book, desk, {"book": NAME, "id": book.store.get_book_meta()["book_id"], "v": "v0001"}


def own_home(add_cleanup: Any) -> None:
    """这条测试自己的程序数据目录。"""
    home = make_temp_dir("reader_home_")
    add_cleanup(rmtree_safe, home)
    patcher = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(home)})
    patcher.start()
    add_cleanup(patcher.stop)


class TestWhatIsServedAndKept(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:  # 出一版书要一会儿，几条共用；改坏过的文件当场改回
        cls.book, cls.desk, cls.query = shelved(cls.addClassCleanup)
        publish(cls.book, "M0002")

    def setUp(self) -> None:
        own_home(self.addCleanup)
        self.web = e_store.web_dir(self.book.store) / "v0001"

    def get(self, path: str, **change: str):
        return reader.route(self.desk, path, {**self.query, **change})

    def ask(self, table: dict, what: str, **more: Any) -> dict[str, Any]:
        folder = self.desk.shelf.book(NAME)
        return table[what](self.desk, folder, {"book": NAME, "book_id": self.query["id"], **more})

    def test_published_bytes_and_nothing_else(self) -> None:
        status, body, kind = self.get("/read/text")
        self.assertEqual((status, body, kind), (HTTPStatus.OK, (self.web / "index.html").read_bytes(), "text/html; charset=utf-8"))
        picture = "pages/page-0002.png"
        self.assertEqual(self.get("/read/file", f=picture)[1:], ((self.web / picture).read_bytes(), "image/png"))
        self.assertIn(b"/read/app.js", self.get("/read")[1])
        self.assertIn(b"--paper", self.get("/read/look.css")[1])  # 和工作台共用的那份颜色
        self.assertIsNone(self.get("/read/other"))
        self.assertIsNone(self.get("/shelf"))
        for f in ("", "index.html", "pages/page-0099.png", "pages/../index.html", "../../book.db", "..\\..\\book.db",
                  str(self.web / picture)):
            with self.subTest(f=f), self.assertRaises(workbench.Refused):
                self.get("/read/file", f=f)
        for change in ({"v": "v0003"}, {"v": "../v0001"}, {"v": ""}, {"id": ""}, {"book": "别的"}):
            with self.subTest(**change), self.assertRaises(workbench.Refused):
                self.get("/read/text", **change)
        with self.assertRaises(workbench.OtherBook):  # 页面拿着别的书的号
            self.get("/read/text", id="另一本")
        self.addCleanup((self.web / picture).write_bytes, (self.web / picture).read_bytes())
        (self.web / picture).write_bytes(b"changed")
        with self.assertRaisesRegex(workbench.Refused, "和发布时的记录不同"):
            self.get("/read/file", f=picture)

    def test_where_you_were_and_how_it_looks(self) -> None:
        state = self.ask(reader.LOOK, "reading_state")
        self.assertTrue(state["sham"])  # 样书的阅读页也标着“模拟服务”
        self.assertEqual((state["versions"], state["latest"], state["position"], state["notice"]), (["v0001", "v0002"], "v0002", None, ""))
        spot = {"v": "v0001", "segment": "U0002", "head": "〔假译〕盐", "ratio": 0.5}
        self.ask(reader.DO, "keep_reading", **spot)
        self.ask(reader.DO, "set_reading", prefs={"size": 24, "paper": "night", "width": 999, "columns": 0, "extra": 1})
        state = self.ask(reader.LOOK, "reading_state")
        self.assertEqual(state["position"], spot)
        self.assertEqual({k: state["prefs"][k] for k in ("size", "paper", "width", "columns")},
                         {"size": 24, "paper": "night", "width": 34, "columns": True})  # 不认得的值用默认
        stored = json.loads((Path(os.environ["XINYIJU_HOME"]) / "阅读.json").read_text(encoding="utf-8"))
        self.assertEqual((stored["prefs"]["size"], list(stored["books"]), list(stored["books"][self.query["id"]])),
                         (24, [self.query["id"]], ["position", "chapter", "when"]))  # 排版全局一份，读到哪按书号
        # 段里读到第几个字、所在的章也记；书架“接着上次”从 last_read 取，没读过的书没有
        exact = {**spot, "offset": 7, "near": "水手们", "dy": -12}
        self.ask(reader.DO, "keep_reading", **exact, chapter="第一章　盐")
        self.assertEqual(self.ask(reader.LOOK, "reading_state")["position"], exact)
        last = reader.last_read(self.query["id"])
        self.assertEqual((last["v"], last["segment"], last["chapter"]), ("v0001", "U0002", "第一章　盐"))
        self.assertGreater(last["when"], 1_700_000_000)
        self.assertIsNone(reader.last_read("没读过的书"))
        for wrong in ({"segment": "U9999"}, {"segment": "s-1"}, {"ratio": "x"}, {"v": "v0009"}):
            with self.subTest(**wrong), self.assertRaises(workbench.Refused):
                self.ask(reader.DO, "keep_reading", **{**spot, **wrong})
        # 记录坏了：照没记过读，说一声；再记时坏的那份改名留着
        path = Path(os.environ["XINYIJU_HOME"]) / "阅读.json"
        path.write_text("{坏", encoding="utf-8")
        state = self.ask(reader.LOOK, "reading_state")
        self.assertIsNone(state["position"])
        self.assertIn("读不出来", state["notice"])
        self.assertIn("读不出来", self.ask(reader.DO, "keep_reading", **spot)["notice"])
        self.assertEqual((path.parent / "坏的阅读.json").read_text(encoding="utf-8"), "{坏")
        self.assertEqual(list(json.loads(path.read_text(encoding="utf-8"))["books"]), [self.query["id"]])

    def test_find_place_between_published_versions(self) -> None:
        found = self.ask(reader.LOOK, "find_place", v="v0002", segment="U0002", from_v="v0001")
        self.assertEqual((found["kind"], found["segment"]), ("same", "U0002"))
        self.assertEqual(self.ask(reader.LOOK, "find_place", v="v0001", segment="U0002")["kind"], "same")
        self.assertIsNone(self.ask(reader.LOOK, "find_place", v="v0002", segment="U0999", from_v="v0001")["segment"])

    def test_where_a_segment_was_printed(self) -> None:
        """一段原文印在哪几页、那一页的哪里；没有坐标的只说大概，图有框的照框。"""
        got = self.ask(reader.LOOK, "reading_sources", v="v0001", segment="U0002")["parts"]
        self.assertEqual([(x["page"], x["text"]) for x in got], [(2, "Salt & <b>bread</b>, &c.〔注 1〕 The sailors〔注 7〕 kept both.")])
        self.assertIsNone(got[0]["marks"][0]["box"])
        top, bottom = got[0]["marks"][0]["band"]
        self.assertTrue(0 < top < bottom < 1)
        with self.assertRaises(workbench.Refused):
            self.ask(reader.LOOK, "reading_sources", v="v0001", segment="U0999")


def _version(name: str, order: str, **stamps: int) -> dict[str, Any]:
    ids = order.split()
    return {"version": name, "order": ids, "stamps": {s: stamps.get(s, 1) for s in ids}}


class TestFindingTheSamePlace(unittest.TestCase):
    """段号的来历：U2 拆成 U5、U6；U3 和 U4 并成 U7；U8 是后来插的。"""

    LINEAGE = {"U5": {"derived_from": ["U2"]}, "U6": {"derived_from": ["U2"]}, "U7": {"derived_from": ["U3", "U4"]}}
    OLD = _version("v0001", "U1 U2 U3 U4 U9")

    def test_each_kind_of_change(self) -> None:
        new = _version("v0002", "U1 U5 U6 U7 U8", U1=2)
        cases = {"U1": ("changed", "U1"), "U2": ("split", None), "U3": ("merged", "U7"), "U4": ("merged", "U7"),
                 "U9": ("removed", None),  # 删去的：不替他跳，另给前后最近的
                 "U8": ("missing", None)}
        for sid, expected in cases.items():
            got = reader.place(sid, self.OLD, new, self.LINEAGE)
            with self.subTest(sid):
                self.assertEqual((got["kind"], got["segment"]), expected)
                self.assertTrue(got["said"])
        self.assertEqual([x["segment"] for x in reader.place("U9", self.OLD, new, self.LINEAGE)["choices"]], ["U1"])
        # 拆成两段的，照读到的那几个字认；两边都有、都没有的，列出来让他挑
        for has, segment, listed in (({"U6"}, "U6", None), ({"U5", "U6"}, None, ["U5", "U6"]), (set(), None, ["U5", "U6"])):
            got = reader.place("U2", self.OLD, new, self.LINEAGE, has.__contains__)
            with self.subTest(has=has):
                self.assertEqual((got["segment"], [x["segment"] for x in got["choices"]] if "choices" in got else None), (segment, listed))

    def test_going_back_and_never_by_position(self) -> None:
        new = _version("v0002", "U1 U5 U6 U7")
        got = reader.place("U5", new, self.OLD, self.LINEAGE)
        self.assertEqual((got["kind"], got["segment"]), ("earlier", "U2"))
        got = reader.place("U7", new, self.OLD, self.LINEAGE)  # 并起来以前是两段，说不准是哪一段
        self.assertEqual((got["kind"], got["segment"], [x["segment"] for x in got["choices"]]), ("earlier", None, ["U3", "U4"]))
        # 同样排在第二个、但没有来历上牵连的段不能顶替
        got = reader.place("U2", self.OLD, _version("v0003", "X1 X2 X3"), self.LINEAGE)
        self.assertEqual((got["kind"], got["segment"]), ("missing", None))
        self.assertEqual(reader.place("U1", self.OLD, self.OLD, self.LINEAGE), {"kind": "same", "segment": "U1", "said": ""})


if __name__ == "__main__":
    unittest.main()
