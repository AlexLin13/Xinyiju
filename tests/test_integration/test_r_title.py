"""改书名：扉页题名跟着走，目录里不另列书名，别处还写着旧书名的进牵连；出网页以前改和以后改，结果一样。

海港小书、小页图，不多发一张单。合起来约二十秒。
"""

from __future__ import annotations

import re
import unittest
from typing import Any

from tests.r_books import ReviseBook
from tests.test_integration.test_outline_book import HEAD, HeadedBook
from tests.test_translate.test_names import NamesCase
from xinyiju import commission as cm
from xinyiju import app_revise, e_publish, e_state, edition, n_flow, quote, r_edit, r_make, r_ripple, r_state

OLD, NEW = "海港书", "灯塔纪事"


def shown(store: Any, version: str) -> dict[str, Any]:
    """成品上几处书名，和牵连单子上列了谁。"""
    html = (store.book_dir / "web" / version / "index.html").read_text(encoding="utf-8")
    now = edition.current(store)
    front = next(s["segment_id"] for s in now.snapshot["segments"] if s["text"].startswith("THE HARBOUR BOOK"))
    row = next(t for t in quote.table(store)["titles"] if t["segment_id"] == front)
    return {"封面": re.search(r"<title>(.*?)</title>", html)[1], "扉页上": re.search(rf'(?s)data-seg="{front}".*?<h2 class="text">(.*?)</h2>', html)[1],
            "目录里列着书名": now.title in re.findall(r'class="toc-link"[^>]*>(.*?)</a>', html),
            "扉页": store.get_adopted_artifact(front, artifact_kind="translation").content["translation"], "谁定的": row["by"],
            "牵连": {i.segment_id: i.why for i in r_ripple.find(store).items}}


FOLLOWED = {"封面": NEW, "扉页上": NEW, "目录里列着书名": False, "扉页": NEW, "谁定的": "定名", "牵连": {"导读": [f"还写着旧书名“{OLD}”，现在定的是“{NEW}”"]}}


class TestAHeadingWithTextBehindIt(HeadedBook):
    """底本里标成标题、题名后面接着正文的一段：题名只是段首那几个字，整段译文不能当题名记，改题名也不能把整段盖掉。"""

    role = "标题"

    def setUp(self) -> None:
        super().setUp()
        ReviseBook.no_real_pages(self)
        self.to_quote(gaps="照做")
        quote.accept_quote(self.store, quote.make_quote(self.store, gaps="照做")["token"], gaps="照做")
        self.translate()
        self.assertTrue(n_flow.annotate_book(self.store, self.disp))
        self.make()
        self.sid = next(s["segment_id"] for s in edition.current(self.store).snapshot["segments"] if s["text"].startswith(HEAD))

    def make(self) -> str:
        try:
            return e_publish.make_web(self.store, new=True).web_version
        except e_publish.NeedsConfirmation as asked:
            return e_publish.make_web(self.store, new=True, confirm=asked.token).web_version

    def words(self) -> str:
        return self.store.get_adopted_artifact(self.sid, artifact_kind="translation").content["translation"]

    def facts(self) -> tuple[Any, ...]:
        """题名那几行里有没有这一段、译名表里记的题名、目录上写的、是不是整段都是题名。"""
        table, now = quote.table(self.store), edition.current(self.store)
        node = next(n for n in e_state.outline(self.store, now.snapshot) if n["segment_id"] == self.sid)
        return (self.sid in {t["segment_id"] for t in table["titles"]},
                [n["translation"] for n in table["names"] if (n["source"], n["scope"]) == (HEAD, e_state.HEADING)], node["text"], node["whole"])

    def test_editing_the_paragraph_leaves_the_heading_alone(self) -> None:
        self.assertEqual(self.facts(), (False, ["航海日志"], "航海日志", False))
        view = app_revise.segment_view(self.store, self.sid)
        r_edit.edit(self.store, [{"do": "改译文", "id": self.sid, "seen": view["seen"], "text": view["words"].replace("三十年", "整整三十年")}])
        self.assertIn("整整三十年", self.words())
        self.assertEqual(self.facts(), (False, ["航海日志"], "航海日志", False))

    def test_renaming_the_heading_never_overwrites_the_paragraph(self) -> None:
        before = self.words()
        self.assertTrue(before.startswith("航海日志"))
        r_edit.edit(self.store, app_revise.rename_items(self.store, None, None, [], {self.sid: "守灯日志"}))
        self.assertEqual(self.words(), before)  # 一个字不动，等读者看牵连
        self.assertEqual(self.facts(), (False, ["守灯日志"], "守灯日志", False))
        item, = [i for i in r_ripple.find(self.store).items if i.segment_id == self.sid]
        self.assertEqual(item.names, [("航海日志", "守灯日志")])
        html = (self.store.book_dir / "web" / self.make() / "index.html").read_text(encoding="utf-8")
        self.assertIn("守灯日志", re.findall(r'class="toc-link"[^>]*>(.*?)</a>', html))
        r_make.undo(self.store, 1)
        self.assertEqual(self.facts(), (False, ["航海日志"], "航海日志", False))


class TestBeforeTheWeb(NamesCase):
    def finish(self) -> dict[str, Any]:
        ReviseBook.no_real_pages(self)
        self.assertIsNotNone(self.go())
        self.assertTrue(n_flow.annotate_book(self.store, self.disp))
        try:
            made = e_publish.make_web(self.store, new=True)
        except e_publish.NeedsConfirmation as asked:
            made = e_publish.make_web(self.store, new=True, confirm=asked.token)
        return shown(self.store, made.web_version)

    def test_retitled_before_the_web(self) -> None:
        self.opened()
        for title in ("中间叫过的名字", NEW):
            self.assertTrue(quote.set_names(self.store, title=title))
        got = self.finish()
        self.assertEqual({k: v for k, v in got.items() if k != "牵连"}, {k: v for k, v in FOLLOWED.items() if k != "牵连"})
        self.assertEqual(got["牵连"], FOLLOWED["牵连"])

    def test_there_and_back_and_a_title_of_his_own(self) -> None:
        self.opened()
        for title in (NEW, OLD):
            quote.set_names(self.store, title=title)
        front = self.seg("THE HARBOUR BOOK")
        self.assertEqual(self.text("THE HARBOUR BOOK"), OLD)
        quote.set_names(self.store, titles={front: "海港之书"})
        quote.set_names(self.store, titles={front: OLD})  # 读者说过这一处就写这几个字
        quote.set_names(self.store, title=NEW)
        self.assertEqual((self.text("THE HARBOUR BOOK"), cm.book_title(self.store)), (OLD, NEW))
        self.assertEqual(quote.own_titles(self.store, OLD), [front])
        self.assertEqual(self.finish()["牵连"].keys(), {front, "导读"})


class TestAfterTheWeb(ReviseBook):
    def retitle(self, title: str) -> r_edit.Done:
        return r_edit.edit(self.store, [{"do": "改书名", "text": title, "seen": r_state.stamp_of(self.store, self.now.edits, "name_table")}])

    def test_retitled_after_the_web(self) -> None:
        self.opened()
        self.retitle("中间叫过的名字")
        done = self.retitle(NEW)
        self.assertTrue(any("跟着换成" in x for x in done.said))
        self.assertEqual(shown(self.store, self.make().web_version), FOLLOWED)
        self.assertEqual(self.sent_since(), [])
        self.retitle(OLD)
        self.assertEqual((self.words(self.sid("THE HARBOUR BOOK")), r_ripple.find(self.store).items), (OLD, []))

    def test_a_title_page_the_reader_wrote_himself_stays(self) -> None:
        self.opened()
        front = self.sid("THE HARBOUR BOOK")
        self.change(front, "海港之书")
        self.change(front, OLD)
        done = self.retitle(NEW)
        self.assertEqual((self.words(front), self.now.title), (OLD, NEW))
        self.assertTrue(any(front in x and "没有跟着换" in x for x in done.hints))
        self.assertEqual({i.segment_id for i in r_ripple.find(self.store).items}, {front, "导读"})


if __name__ == "__main__":
    unittest.main()
