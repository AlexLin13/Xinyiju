"""出网页的主入口：走通、改放整页、少见情形、成品核对、停下来问、制作请求的衔接、断了重来。

书都由 translate_book 办到译文落定；预期照手写的 expected.json，看磁盘上的网页文件。
"""

from __future__ import annotations

import dataclasses
import re
import shutil
import unittest
from html import unescape
from pathlib import Path
from unittest import mock

from tests import e_book_scripts as b
from tests import e_publish_books as books
from tests.e_publish_books import FIVE, SMALL, SMALL_ODD, UNFINISHED, UNTRANSLATED, open_translated, publish
from tests.helpers import REPO_ROOT, plain_segment
from tests.test_web.test_e_check import block
from xinyiju import e_publish, e_state, e_store, r_state
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_draft import adopted
from xinyiju.e_check import WebCheckError
from xinyiju.e_publish import (
    BasisChanged,
    NeedsConfirmation,
    WebPending,
    WebVoided,
    confirm_token,
    figure_modes,
    make_web,
    set_figure_mode,
)
from xinyiju.e_state import DraftChanged, FactsBroken, NotSettled, web_segments
from xinyiju.e_store import WebStoreError, current_web_request, web_request_state, web_requests
from xinyiju.e_web import WebBuildError
from xinyiju.segment_body import SegmentBody, TextSource
from xinyiju.storage import BookStore

FINAL = b.EXPECTED["final_text"]
NOTHING_MISSING = {"没抄出来": [], "没对校": [], "没译成": [], "没校完": []}


class Broken(Exception):
    """钩子抛出，模拟断在这里。"""


def break_at(point: str):
    def hook(name: str) -> None:
        if name == point:
            raise Broken(name)
    return hook


def files_of(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def web_names(store) -> list[str]:
    root = Path(store.book_dir) / "web"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def version(store, name: str) -> Path:
    return Path(store.book_dir) / "web" / name


def staging(store) -> Path:
    (found,) = [version(store, n) for n in web_names(store) if n.startswith(".staging-")]
    return found


def shown_text(html: str, segment_id: str) -> str:
    """网页上这一段的就位文字，注号、缺口的标签去掉。"""
    inner = re.search(r'<(div|h2) class="text[^"]*">(.*?)</\1>', block(html, segment_id), re.S).group(2)
    return unescape(re.sub(r"<[^>]+>", "", inner))


def main_order(html: str) -> list[str]:
    """正文里依次是哪些段、哪些没抄出来的页。"""
    main = html.split('<main class="book" id="text">')[1].split("</main>")[0]
    return ["".join(x) for x in re.findall(r'data-seg="(U\d+)"|<p class="lost">(原书第 \d+ 页没有抄出来)', main)]


def current_state(store) -> tuple[str, str]:
    request = current_web_request(store)
    return request["production_id"], web_request_state(store, request)[0]


def sql(store, *statements: str) -> None:
    with store.immediate_transaction() as conn:
        for statement in statements:
            conn.execute(statement)


def insert_in_front(store) -> None:
    """读页又照复看结论在最前面插了一段，别的段都不换版。底本自己是齐的，只是不再是封存的那一版。"""
    body = SegmentBody.from_review("A new line.", TextSource.from_decision("p1", "R9", 1))
    order = store.get_adopted_artifact("book", artifact_kind="segment_order").content["segment_ids"]
    store.save_program_artifact(artifact_kind="segment", artifact_id="U0099", content={
        **plain_segment("U0099", "x"), **body.to_content()})
    store.save_program_artifact(artifact_kind="segment_order", artifact_id="book", content={"segment_ids": ["U0099", *order]})


def damage(store, name: str) -> None:
    """往发布过的一版里塞一个清单以外的文件：同一份依据，成品坏了，再要就得另号做。原有的字节一个不碰。"""
    version(store, name).joinpath("多余.txt").write_text("不是这一版的", encoding="utf-8")


def choose_directly(store, segment_id: str, mode: str) -> None:
    """绕开 set_figure_mode 直接改库。"""
    store.save_program_artifact(artifact_kind="figure_choice", artifact_id=segment_id,
                                content={"segment_id": segment_id, "mode": mode})


class PublishCase(unittest.TestCase):
    def reopen(self, store) -> BookStore:
        store.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        return again

    def asked(self, store, **kwargs) -> NeedsConfirmation:
        with self.assertRaises(NeedsConfirmation) as caught:
            make_web(store, new=True, **kwargs)
        return caught.exception

    def assert_untouched(self, store) -> None:
        """没存请求，没写任何网页文件。"""
        self.assertIsNone(current_web_request(store))
        self.assertEqual(web_names(store), [])


class TestFivePages(PublishCase):
    def test_first_version(self) -> None:
        store = open_translated(self, FIVE)
        made = make_web(store, new=True)
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0001", "M0001", True))
        self.assertEqual(made.index_path, Path(store.book_dir) / "web" / "v0001" / "index.html")
        self.assertEqual(web_names(store), ["v0001"])
        files = files_of(version(store, "v0001"))
        self.assertEqual(sorted(files), ["figures/figure-0001.png", "index.html",
                                         *[f"pages/page-000{n}.png" for n in range(1, 6)]])
        html = files["index.html"].decode("utf-8")
        note_no = {s["segment_id"]: s["note_no"] for s in read_snapshot(store)["segments"]}
        self.assertEqual(len(FINAL), 22)
        for sid, text in FINAL.items():  # 最后一版：U0001 第二版，U0020 第三版
            want = re.sub(r"\[\[注:([^\]]+)\]\]", lambda m: note_no.get(m.group(1), m.group(1)), text)
            want = re.sub(r"\[\[缺:[^\]]+\]\]", "【此处识别不清晰】", want)
            self.assertEqual(shown_text(html, sid), want)
            self.assertTrue(want.startswith("〔假译·重译〕" if sid == "U0020" else "〔假译〕"), sid)
        for old in (b.INITIAL["U0001"], b.INITIAL["U0020"], b.WORDS["u0020"]["retranslation"]):
            self.assertNotIn(old, html)
        order = main_order(html)
        at = order.index("U0021")
        self.assertEqual((len(order), order[at - 1:at + 2]), (12, ["U0020", "U0021", "U0022"]))
        self.assert_record(store)

    def assert_record(self, store) -> None:
        record, request = adopted(store, "web_version")["v0001"], current_web_request(store)
        states = e_state.segment_states(store, read_snapshot(store))
        self.assertEqual({s: x["state"] for s, x in record["segments"].items()}, {s: "译成" for s in FINAL})
        self.assertEqual(record["segments"], web_segments(states))
        used = {s: store.get_artifact_by_version_id(x["translation_version_id"]) for s, x in record["segments"].items()}
        self.assertEqual({s: r.content["translation"] for s, r in used.items()}, FINAL)
        self.assertEqual((used["U0001"].version_no, used["U0020"].version_no), (2, 3))
        self.assertEqual((record["figures"], record["state"]), ({"U0021": "裁图"}, "已发布"))
        self.assertEqual((record["production_id"], record["snapshot_version_id"]),
                         (request["production_id"], request["snapshot_version_id"]))
        self.assertEqual(request["snapshot_version_id"], e_state.sealed_version(store))

    def test_whole_page_then_the_same_again(self) -> None:
        store = open_translated(self, FIVE, published=True)
        first = files_of(version(store, "v0001"))
        set_figure_mode(store, "U0021", "整页")
        self.assertEqual(make_web(store, new=True).web_version, "v0002")
        second = files_of(version(store, "v0002"))
        self.assertEqual(sorted(second), ["index.html", *[f"pages/page-000{n}.png" for n in range(1, 6)]])
        self.assertIn('src="pages/page-0005.png"', block(second["index.html"].decode("utf-8"), "U0021"))
        self.assertEqual(adopted(store, "web_version")["v0002"]["figures"], {"U0021": "整页"})
        self.assertEqual(files_of(version(store, "v0001")), first)
        again = make_web(store, new=True)  # 同一份依据、文件好好的：交回原号，不另做
        self.assertEqual((again.web_version, again.made_now, len(web_requests(store)), web_names(store)), ("v0002", False, 2, ["v0001", "v0002"]))
        set_figure_mode(store, "U0021", "裁图")  # 改回去了，从前那一版又还在：指回去用它
        back = make_web(store, new=True)
        self.assertEqual((back.web_version, back.production_id, back.made_now), ("v0001", "M0001", False))
        self.assertEqual((e_store.pointed(store), e_publish.in_use(store)["web_version"], len(web_requests(store))), ("v0001", "v0001", 2))
        self.assertEqual((files_of(version(store, "v0001")), files_of(version(store, "v0002"))), (first, second))
        set_figure_mode(store, "U0021", "整页")
        self.assertEqual((make_web(store, new=True).web_version, e_store.pointed(store)), ("v0002", None))
        damage(store, "v0002")  # 成品坏了才另号，做出来逐字节一样
        self.assertEqual((make_web(store, new=True).web_version, len(web_requests(store))), ("v0003", 3))
        self.assertEqual(files_of(version(store, "v0003")), second)

    def test_no_change_gives_the_same_bytes(self) -> None:
        store = open_translated(self, FIVE, published=True)
        first = files_of(version(store, "v0001"))
        for new in (True, True, False):  # 同据、健康：零制作、零请求、不写新目录
            made = make_web(store, new=new)
            self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0001", "M0001", False))
        self.assertEqual((web_names(store), files_of(version(store, "v0001")), len(web_requests(store))), (["v0001"], first, 1))
        damage(store, "v0001")
        broken = files_of(version(store, "v0001"))
        made = make_web(store, new=True)
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0002", "M0002", True))
        self.assertEqual(files_of(version(store, "v0002")), first)
        self.assertEqual(files_of(version(store, "v0001")), broken)  # 坏的那一份不覆盖，也不删
        html = first["index.html"].decode("utf-8")
        for word in (books.BOOK_ID, "M0001", "v0001", "staging", Path(store.book_dir).parent.name, ":\\"):
            self.assertNotIn(word, html)
        self.assertIsNone(re.search(r"20[0-9]{2}-[0-9]{2}|[0-9]{2}:[0-9]{2}", html))

    def test_figure_choice(self) -> None:
        store = open_translated(self, FIVE)
        snapshot = read_snapshot(store)
        self.assertEqual(figure_modes(store, snapshot), {"U0021": "裁图"})
        for sid, mode, said in (("U0001", "整页", "U0001"), ("U9999", "整页", "U9999"), ("U0021", "半页", "半页")):
            with self.subTest(sid=sid, mode=mode), self.assertRaisesRegex(ValueError, said):
                set_figure_mode(store, sid, mode)
        self.assertEqual(adopted(store, "figure_choice"), {})
        for mode, versions in (("整页", 1), ("整页", 1), ("裁图", 2)):
            set_figure_mode(store, "U0021", mode)
            self.assertEqual(figure_modes(store, snapshot), {"U0021": mode})
            self.assertEqual(len(store.list_artifact_versions("U0021", artifact_kind="figure_choice")), versions)


class TestSmallBook(PublishCase):
    def test_unusual_things(self) -> None:
        store = open_translated(self, SMALL)
        asked = self.asked(store)
        self.assertEqual([x["pages"] for x in asked.missing["没抄出来"]], [[1], [7], [8]])
        self.assertEqual([x["pages"] for x in asked.missing["没对校"]], [[1], [7], [8], [1, 2], [6, 7], [7, 8], [8, 9]])
        self.assertEqual((asked.missing["没译成"], asked.missing["没校完"]), ([], []))  # 没有说明的图不算没译成
        for said in ("没抄出来", "原书第 1、7、8 页", "第 8 页和第 9 页之间", asked.token):
            self.assertIn(said, str(asked))
        self.assert_untouched(store)
        self.assertEqual(make_web(store, new=True, confirm=asked.token).web_version, "v0001")
        html = version(store, "v0001").joinpath("index.html").read_bytes().decode("utf-8")
        self.assertEqual(main_order(html), [x.get("segment") or x["text"] for x in books.SMALL_EXPECTED["web"]["body"]])
        self.assertEqual(shown_text(html, "U0006"), "〔假译〕谷物\t2\n黑麦\t3")
        self.assertIn("&lt;b&gt;北&lt;/b&gt; &amp; 便离开了", block(html, "U0007"))
        self.assertNotIn("<b>", html)
        self.assertNotIn("figcaption", block(html, "U0012"))

    def test_swapped_or_negated_translations_are_published_as_they_are(self) -> None:
        """程序不判断译文好坏：两段译文对调、一段否定说反，照样出网页。"""
        store = open_translated(self, SMALL_ODD)
        self.assertEqual(publish(store).web_version, "v0001")
        html = version(store, "v0001").joinpath("index.html").read_bytes().decode("utf-8")
        self.assertEqual([shown_text(html, s) for s in ("U0002", "U0003", "U0016")],
                         ["〔假译〕河岸很高。", "〔假译〕河水向东流。", "〔假译〕客栈并不在这里。"])


# --- 十三种弄坏：名字 →（哪本书，怎样弄坏暂存，错里要点名的）---


def rewrite(change):
    def spoil(folder: Path) -> None:
        path = folder / "index.html"
        html = path.read_bytes().decode("utf-8")
        spoiled = change(html)
        assert spoiled != html, "没有弄坏"
        path.write_bytes(spoiled.encode("utf-8"))
    return spoil


def inside(segment_id: str, old: str, new: str):
    def change(html: str) -> str:
        whole = block(html, segment_id)
        assert old in whole, old
        return html.replace(whole, whole.replace(old, new, 1))
    return rewrite(change)


def swap(one, two):
    """两处对调；给函数就先从网页里取出那两处。"""
    def change(html: str) -> str:
        a, z = (x(html) if callable(x) else x for x in (one, two))
        return html.replace(a, "@@").replace(z, a).replace("@@", z)
    return rewrite(change)


def copy_over(source: str, target: str):
    return lambda folder: (folder / target).write_bytes((folder / source).read_bytes())


URL = "https:" + "//outside.example/x"
BREAKS = {
    "少一段": (FIVE, rewrite(lambda h: h.replace(block(h, "U0005"), "")), ("少了段 U0005", "第 2 页")),
    "一段出现两次": (FIVE, rewrite(lambda h: h.replace(block(h, "U0005"), block(h, "U0005") * 2)), ("段 U0005", "出现 2 次")),
    "两段对调": (FIVE, swap(lambda h: block(h, "U0001"), lambda h: block(h, "U0002")), ("次序不同", "U0001", "U0002")),
    "换成字数相同的旧译文": (FIVE, inside("U0001", b.WORDS["u0001"]["fix"]["replacement"], b.WORDS["u0001"]["fix"]["quote"]),
                   ("段 U0001", "第 2 版译文", "实际放的是第 1 版")),
    "少一条原注": (FIVE, rewrite(lambda h: h.replace(block(h, "U0014"), "")), ("书末原注少了段 U0014",)),
    "注号指到别的注": (FIVE, inside("U0007", 'href="#s-9"', 'href="#s-10"'), ("应通到段 U0009", "实际通到段 U0010")),
    "少一张图": (FIVE, lambda f: (f / "figures/figure-0001.png").unlink(), ("缺文件 figures/figure-0001.png", "U0021")),
    "图换成别的": (FIVE, copy_over("pages/page-0005.png", "figures/figure-0001.png"), ("图 U0021", "和从原件重裁的不一样")),
    "原页图少一张": (FIVE, lambda f: (f / "pages/page-0004.png").unlink(), ("缺文件 pages/page-0004.png", "第 4 页")),
    "缺口指错页": (FIVE, inside("U0009", 'class="gap" href="pages/page-0003.png"', 'class="gap" href="pages/page-0004.png"'),
              ("段 U0009", "缺口应在第 3 页", "实际指第 4 页")),
    "两张图的链接对调": (SMALL, swap('src="figures/figure-0001.png"', 'src="figures/figure-0002.png"'),
                 ("图 U0012", "图 U0014", "实际连 figures/figure-0001.png")),
    "加一个网外地址": (FIVE, inside("U0002", "</section>", f'<a href="{URL}">看</a></section>'), (URL, "U0002")),
    "拿掉没有译成的标记": (UNTRANSLATED, inside("U0006", '<p class="untranslated">这一段没有译成</p>\n', ""),
                  ("段 U0006", "这一段没有译成", "实际 0 次")),
}


class TestSpoiledPages(PublishCase):
    def test_thirteen_breaks(self) -> None:
        self.assertEqual(len(BREAKS), 13)
        for name, (book, spoil, words) in BREAKS.items():
            with self.subTest(name):
                self.one_break(book, spoil, words)

    def one_break(self, book: str, spoil, words) -> None:
        store = open_translated(self, book, published=True)
        good = files_of(version(store, "v0001"))
        damage(store, "v0001")  # 好好的一版不会另做；坏了要修，才走得到核对
        before = files_of(version(store, "v0001"))

        def hook(point: str) -> None:
            if point == "web_staged":
                spoil(staging(store))

        with self.assertRaises(WebCheckError) as caught:
            publish(store, fault_hook=hook)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual(web_names(store), ["v0001"])  # 没有新的一版，暂存也清掉了
        self.assertEqual(files_of(version(store, "v0001")), before)
        self.assertEqual(sorted(adopted(store, "web_version")), ["v0001"])
        self.assertEqual(current_state(store), ("M0002", "未制完"))
        made = publish(store, new=False)
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0002", "M0002", True))
        self.assertEqual(len(web_requests(store)), 2)
        self.assertEqual(files_of(version(store, "v0002")), good)


class TestAsking(PublishCase):
    def test_missing_items_confirmation_belongs_to_one_book(self) -> None:
        first = open_translated(self, UNFINISHED)
        second = open_translated(self, UNFINISHED)
        sql(second, "UPDATE book_meta SET book_id = 'another-book'")
        first_offer = self.asked(first)
        second_offer = self.asked(second, confirm=first_offer.token)
        self.assertEqual(first_offer.missing, second_offer.missing)
        self.assertNotEqual(first_offer.token, second_offer.token)
        self.assert_untouched(second)
        self.assertEqual(make_web(second, new=True, confirm=second_offer.token).web_version, "v0001")

    def test_not_translated(self) -> None:
        store = open_translated(self, UNTRANSLATED)
        want = {**NOTHING_MISSING, "没译成": [{"segment_id": "U0006", "pages": [2], "reasons": ["翻译没有办成"]}]}
        self.stops_then_goes(store, want, "没译成", "原书第 2 页的段 U0006", "翻译没有办成")
        html = version(store, "v0001").joinpath("index.html").read_bytes().decode("utf-8")
        self.assertIn('<p class="untranslated">这一段没有译成</p>', block(html, "U0006"))

    def test_not_finished_checking(self) -> None:
        store = open_translated(self, UNFINISHED)
        want = {**NOTHING_MISSING, "没校完": [{"segment_id": "U0020", "pages": [5], "reasons": ["补查没有办成"]}]}
        self.stops_then_goes(store, want, "没校完", "原书第 5 页的段 U0020", "补查没有办成")

    def stops_then_goes(self, store, missing: dict, *said: str) -> None:
        asked = self.asked(store)
        self.assertEqual(asked.missing, missing)
        for word in (*said, asked.token):
            self.assertIn(word, str(asked))
        self.assert_untouched(store)
        snap = read_snapshot(store)
        states = e_state.segment_states(store, snap)
        figures = figure_modes(store, snap)
        for wrong in ("", "好", confirm_token(store, snap, states, NOTHING_MISSING, figures),
                      confirm_token(store, {**snap, "snapshot_version_id": 1}, states, missing, figures)):
            self.assertEqual(self.asked(store, confirm=wrong).token, asked.token)
        self.assert_untouched(store)
        self.assertEqual(make_web(store, new=True, confirm=asked.token).web_version, "v0001")

    def test_same_list_requires_the_same_basis(self) -> None:
        store = open_translated(self, UNFINISHED)
        old = self.asked(store)
        snap = read_snapshot(store)
        states = e_state.segment_states(store, snap)
        figures = figure_modes(store, snap)
        self.assertEqual(confirm_token(store, snap, states, old.missing, figures), old.token)
        for change in (dict(translation_version_id=1), dict(state="没校完")):
            altered = {**states, "U0001": dataclasses.replace(states["U0001"], **change)}
            self.assertNotEqual(confirm_token(store, snap, altered, old.missing, figures), old.token)
        sharper = dataclasses.replace(CONFIG, crop_scale_factor=3.0)
        self.assertNotEqual(self.asked(store, confirm=old.token, page_config=sharper).token, old.token)
        sql(store, "UPDATE book_meta SET title = '另一个书名'")
        self.assertNotEqual(self.asked(store, confirm=old.token).token, old.token)
        sql(store, f"UPDATE book_meta SET title = '{books.TITLE}'")
        self.assertEqual(self.asked(store).token, old.token)
        anticipated = confirm_token(store, snap, states, old.missing, {"U0021": "整页"})
        set_figure_mode(store, "U0021", "整页")
        current = self.asked(store, confirm=old.token)
        self.assertEqual((current.missing, current.token), (old.missing, anticipated))
        self.assertNotEqual(current.token, old.token)
        self.assert_untouched(store)
        self.assertEqual(make_web(store, new=True, confirm=current.token).web_version, "v0001")

    def test_a_longer_list_needs_a_new_token(self) -> None:
        store = open_translated(self, UNFINISHED)
        old = self.asked(store).token
        real = e_state.missing_items

        def longer(*args):
            found = real(*args)
            return {**found, "没对校": [{"kind": "页", "page_id": "p4", "pages": [4]}]}

        with mock.patch.object(e_state, "missing_items", longer):
            asked = self.asked(store, confirm=old)
            self.assertNotEqual(asked.token, old)
            self.assertIn("原书第 4 页", str(asked))
            self.assert_untouched(store)
            self.assertEqual(make_web(store, new=True, confirm=asked.token).web_version, "v0001")

    def test_nothing_missing_never_asks(self) -> None:
        store = open_translated(self, FIVE)
        self.assertEqual(make_web(store, new=True, confirm="多给的").web_version, "v0001")
        self.assertEqual(make_web(store, new=False).web_version, "v0001")  # 多给的码不进依据

    def test_facts_that_no_token_lets_through(self) -> None:
        def lose(store):
            sql(store, "PRAGMA defer_foreign_keys = ON", "DROP TRIGGER prevent_artifact_versions_delete",
                "DELETE FROM adopted_versions WHERE artifact_kind = 'translation' AND artifact_id = 'U0002'",
                "DELETE FROM artifact_versions WHERE artifact_kind = 'translation' AND artifact_id = 'U0002'")

        def in_hand(store):
            sql(store, "UPDATE work_orders SET status = 'in_progress' WHERE order_id = 'ce_U0021'")

        for name, spoil, error, said in (("收下的译文丢了一份", lose, FactsBroken, "U0002"),
                                         ("有一张单还在办", in_hand, NotSettled, "ce_U0021"),
                                         ("底本前面插了一段", insert_in_front, DraftChanged, "第 1 个位置多了 U0099")):
            with self.subTest(name):
                store = open_translated(self, UNFINISHED)
                token = self.asked(store).token
                spoil(store)
                for confirm in (None, token):
                    with self.assertRaisesRegex(error, said):
                        make_web(store, new=True, confirm=confirm)
                self.assert_untouched(store)


class TestNotProofread(b.HandBookCase, PublishCase):
    def test_not_proofread(self) -> None:
        self.book({"p1": [b.blk("b1", "First line.")], "p2": [b.blk("b1", "Second line.")]})
        self.run_book({"pf_p2": ["坏", "坏"]})
        self.snapshot = self.snap()
        self.translate({"tl_U0001": [b.translated({"U0001": "〔假译〕甲。", "U0002": "〔假译〕乙。"})],
                        "ce_U0001": [b.doubts()]})
        asked = self.asked(self.store)
        self.assertEqual(asked.missing, {**NOTHING_MISSING, "没对校": [
            {"kind": "页", "page_id": "p2", "pages": [2]}, {"kind": "页界", "boundary_id": "p2_p3", "pages": [2, 3]}]})
        for said in ("没对校", "原书第 2 页", "第 2 页和第 3 页之间"):
            self.assertIn(said, str(asked))
        self.assert_untouched(self.store)
        self.assertEqual(make_web(self.store, new=True, confirm=asked.token).web_version, "v0001")


class TestRequests(PublishCase):
    def break_off(self, store, point: str = "web_staged", **kwargs) -> BookStore:
        with self.assertRaises(Broken):
            make_web(store, new=True, fault_hook=break_at(point), **kwargs)
        return self.reopen(store)

    def test_unfinished_one_is_continued_not_replaced(self) -> None:
        """没制完的，依据没变：明说另出也好、接着办也好，都续原号，不另起一次。"""
        for new in (True, False):
            store = self.break_off(open_translated(self, FIVE))
            made = make_web(store, new=new)
            self.assertEqual((made.web_version, made.production_id, made.made_now, len(web_requests(store))), ("v0001", "M0001", True, 1))
        again = make_web(store, new=False)
        self.assertEqual((again.web_version, again.production_id, again.index_path, again.made_now),
                         ("v0001", "M0001", made.index_path, False))
        self.assertEqual(len(web_requests(store)), 1)
        fresh = make_web(store, new=True)
        self.assertEqual((fresh.web_version, fresh.production_id, fresh.made_now), ("v0001", "M0001", False))
        damage(store, "v0001")
        fresh = make_web(store, new=True)  # 旧号不复用
        self.assertEqual((fresh.web_version, fresh.production_id, fresh.made_now), ("v0002", "M0002", True))

    def test_prepared_one_is_not_replaced_either(self) -> None:
        store = self.break_off(open_translated(self, FIVE), "web_prepared")
        choose_directly(store, "U0021", "整页")  # 依据变了：那半份还认得回来，不许悄悄换掉
        with self.assertRaisesRegex(WebPending, "M0001") as caught:
            make_web(store, new=True)
        self.assertEqual(caught.exception.production_id, "M0001")
        self.assertEqual((current_state(store), len(web_requests(store))), (("M0001", "准备发布"), 1))
        choose_directly(store, "U0021", "裁图")  # 依据又对上了：续原号
        made = make_web(store, new=True)
        self.assertEqual((made.web_version, made.production_id, len(web_requests(store))), ("v0001", "M0001", 1))

    def test_continue_without_any_request_starts_the_first(self) -> None:
        store = open_translated(self, FIVE)
        made = make_web(store, new=False)
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0001", "M0001", True))

    def test_figure_choice_waits_for_the_unfinished_one(self) -> None:
        store = self.break_off(open_translated(self, FIVE))
        with self.assertRaisesRegex(WebPending, "M0001"):
            set_figure_mode(store, "U0021", "整页")
        self.assertEqual(adopted(store, "figure_choice"), {})
        choose_directly(store, "U0021", "整页")
        before = files_of(Path(store.book_dir) / "web")
        with self.assertRaises(BasisChanged) as caught:
            make_web(store, new=False)
        self.assertEqual(caught.exception.production_id, "M0001")
        self.assertEqual(len(caught.exception.changes), 1)
        for said in ("图 U0021 的放法", "裁图", "整页", "第 5 页", "M0001"):
            self.assertIn(said, str(caught.exception))
        self.assertEqual(files_of(Path(store.book_dir) / "web"), before)
        choose_directly(store, "U0021", "裁图")
        self.assertEqual(make_web(store, new=False).production_id, "M0001")
        self.assertEqual(len(web_requests(store)), 1)
        set_figure_mode(store, "U0021", "整页")  # 出完就能改

    def test_only_the_original_choice_can_be_put_back(self) -> None:
        """开始时选的是整页；绕开命令改成裁图以后，命令只准改回整页。"""
        store = open_translated(self, FIVE)
        set_figure_mode(store, "U0021", "整页")
        store = self.break_off(store)

        def refused() -> None:
            before = adopted(store, "figure_choice")
            with self.assertRaisesRegex(WebPending, "M0001"):
                set_figure_mode(store, "U0021", "裁图")
            self.assertEqual(adopted(store, "figure_choice"), before)

        refused()
        choose_directly(store, "U0021", "裁图")
        with self.assertRaises(BasisChanged):
            make_web(store, new=False)
        refused()  # 维持改坏的样子，也不算恢复
        set_figure_mode(store, "U0021", "整页")
        self.assertEqual(figure_modes(store, read_snapshot(store)), {"U0021": "整页"})
        refused()
        made = make_web(store, new=False)
        self.assertEqual((made.web_version, made.production_id), ("v0001", "M0001"))
        self.assertEqual(adopted(store, "web_version")["v0001"]["figures"], {"U0021": "整页"})
        self.assertEqual(len(web_requests(store)), 1)

    def test_two_figures_are_put_back_one_by_one(self) -> None:
        """开始时一张整页、一张裁图；绕开命令全改掉以后，逐张改回，全改回了才能继续。"""
        store = open_translated(self, SMALL)
        set_figure_mode(store, "U0014", "整页")
        token = self.asked(store).token
        store = self.break_off(store, confirm=token)

        def still_changed(*figures: str) -> None:
            with self.assertRaises(BasisChanged) as caught:
                make_web(store, new=False, confirm=token)
            self.assertEqual([re.match(r"图 (U\d+) 的放法", x).group(1) for x in caught.exception.changes], list(figures))

        def others_refused() -> None:
            for sid, mode in (("U0012", "整页"), ("U0014", "裁图")):
                with self.assertRaisesRegex(WebPending, "M0001"):
                    set_figure_mode(store, sid, mode)

        choose_directly(store, "U0012", "整页")
        choose_directly(store, "U0014", "裁图")
        still_changed("U0012", "U0014")
        others_refused()
        set_figure_mode(store, "U0012", "裁图")
        still_changed("U0014")
        others_refused()
        set_figure_mode(store, "U0014", "整页")
        others_refused()
        made = make_web(store, new=False, confirm=token)
        self.assertEqual((made.web_version, made.production_id, len(web_requests(store))), ("v0001", "M0001", 1))
        self.assertEqual(adopted(store, "web_version")["v0001"]["figures"], {"U0012": "裁图", "U0014": "整页"})

    def test_putting_back_works_when_something_is_missing(self) -> None:
        store = open_translated(self, UNTRANSLATED)
        token = self.asked(store).token
        store = self.break_off(store, "web_prepared", confirm=token)
        choose_directly(store, "U0021", "整页")
        set_figure_mode(store, "U0021", "裁图")
        self.assertEqual(make_web(store, new=False, confirm=token).production_id, "M0001")

    def test_published_book_with_gaps_is_handed_back_without_asking(self) -> None:
        store = open_translated(self, UNTRANSLATED, published=True)
        before = files_of(Path(store.book_dir) / "web")
        for confirm in (None, "过期的"):
            made = make_web(store, new=False, confirm=confirm)
            self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0001", "M0001", False))
        self.assertEqual(files_of(Path(store.book_dir) / "web"), before)
        self.assertEqual((web_names(store), len(web_requests(store))), (["v0001"], 1))
        self.assertFalse(make_web(store, new=True).made_now)  # 同处同据点过头了，明说再要也不问、不另做
        set_figure_mode(store, "U0021", "整页")
        self.asked(store)  # 依据变了照旧先问
        set_figure_mode(store, "U0021", "裁图")

        shutil.rmtree(version(store, "v0001"))
        made = make_web(store, new=False)  # 丢了另号修：同一份依据，不问第二遍，旧号不复用
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0002", "M0002", True))
        self.assertEqual({k.replace("v0002/", "v0001/"): v for k, v in files_of(Path(store.book_dir) / "web").items()}, before)
        self.assertEqual(len(web_requests(store)), 2)

    def test_published_book_still_needs_sound_facts(self) -> None:
        for name, spoil, error in (
                ("还在办", lambda s: sql(s, "UPDATE work_orders SET status = 'in_progress' WHERE order_id = 'ce_U0021'"), NotSettled),
                ("译文没了", lambda s: sql(s, "DELETE FROM adopted_versions WHERE artifact_kind = 'translation' "
                                          "AND artifact_id = 'U0002'"), FactsBroken),
                ("插了一段", insert_in_front, DraftChanged)):
            with self.subTest(name):
                store = open_translated(self, UNTRANSLATED, published=True)
                spoil(store)
                with self.assertRaises(error):
                    make_web(store, new=False)

    def test_other_changes_of_the_basis_are_named(self) -> None:
        store = self.break_off(open_translated(self, FIVE))
        sharper = dataclasses.replace(CONFIG, crop_scale_factor=3.0)
        with self.assertRaises(BasisChanged) as caught:
            make_web(store, new=False, page_config=sharper)
        self.assertEqual(len(caught.exception.changes), 1)
        self.assertIn("输出配置", caught.exception.changes[0])
        sql(store, "UPDATE book_meta SET title = '另一个书名'")
        choose_directly(store, "U0021", "整页")
        with self.assertRaises(BasisChanged) as caught:
            make_web(store, new=False)
        self.assertEqual(len(caught.exception.changes), 2)
        self.assertIn("图 U0021 的放法", caught.exception.changes[0])
        self.assertIn("书名", caught.exception.changes[1])
        sql(store, f"UPDATE book_meta SET title = '{books.TITLE}'")
        choose_directly(store, "U0021", "裁图")
        self.assertEqual(make_web(store, new=False).web_version, "v0001")

    def test_confirmation_is_asked_again(self) -> None:
        store = open_translated(self, UNTRANSLATED)
        token = self.asked(store).token
        store = self.break_off(store, confirm=token)
        with self.assertRaises(NeedsConfirmation) as caught:
            make_web(store, new=False)
        self.assertEqual(caught.exception.token, token)
        self.assertNotIn("v0001", web_names(store))
        self.assertEqual(make_web(store, new=False, confirm=token).production_id, "M0001")
        self.assertEqual(len(web_requests(store)), 1)

    def test_voided_number_is_not_used_again(self) -> None:
        store = self.break_off(open_translated(self, FIVE), "web_prepared")
        shutil.rmtree(staging(store))
        for _ in range(2):  # 头一次发现丢了，第二次号已经作废
            with self.assertRaisesRegex(WebVoided, "M0001"):
                make_web(store, new=False)
            self.assertEqual(current_state(store), ("M0001", "作废"))
        made = make_web(store, new=True)
        self.assertEqual((made.web_version, made.production_id), ("v0002", "M0002"))

    def test_damaged_half_is_left_alone(self) -> None:
        store = self.break_off(open_translated(self, FIVE), "web_prepared")
        (staging(store) / "pages" / "page-0002.png").unlink()
        before = files_of(Path(store.book_dir) / "web")
        with self.assertRaisesRegex(Exception, "v0001.*M0001") as caught:
            make_web(store, new=False)
        self.assertNotIn("discard_unfinished_web", str(caught.exception))
        self.assertEqual(files_of(Path(store.book_dir) / "web"), before)

    def test_lost_published_folder_is_repaired_under_another_number(self) -> None:
        store = open_translated(self, FIVE, published=True)
        before = files_of(version(store, "v0001"))
        shutil.rmtree(version(store, "v0001"))
        set_figure_mode(store, "U0021", "整页")
        with self.assertRaisesRegex(BasisChanged, "U0021"):  # 照现在的依据做不出原来那一版
            make_web(store, new=False)
        self.assertEqual(web_names(store), [])
        set_figure_mode(store, "U0021", "裁图")
        made = make_web(store, new=False)
        self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0002", "M0002", True))
        self.assertEqual(files_of(version(store, "v0002")), before)
        self.assertEqual((web_names(store), len(web_requests(store))), (["v0002"], 2))
        self.assertEqual(r_state.basis_of(store, "M0002")["basis"]["修复自"], "v0001")

    def test_staging_changed_after_check(self) -> None:
        for case in ("少", "换", "多"):
            with self.subTest(case=case):
                store = open_translated(self, FIVE, published=True)
                good = files_of(version(store, "v0001"))
                damage(store, "v0001")
                before = files_of(version(store, "v0001"))
                target = "page-0004.png" if case != "多" else "extra.png"

                def hook(point: str) -> None:
                    if point == "web_checked":
                        path = staging(store) / "pages" / target
                        if case == "少":
                            path.unlink()
                        else:
                            path.write_bytes(before["pages/page-0005.png"])

                with self.assertRaisesRegex(WebStoreError, target):
                    make_web(store, new=True, fault_hook=hook)
                self.assertEqual(web_names(store), ["v0001"])
                self.assertEqual(files_of(version(store, "v0001")), before)
                self.assertEqual(current_state(store), ("M0002", "未制完"))
                self.assertEqual(make_web(store, new=False).web_version, "v0002")
                self.assertEqual(files_of(version(store, "v0002")), good)

    def test_draft_changed_just_before_publishing(self) -> None:
        store = open_translated(self, FIVE)

        def hook(point: str) -> None:
            if point == "web_checked":
                insert_in_front(store)

        with self.assertRaises(DraftChanged):
            make_web(store, new=True, fault_hook=hook)
        self.assertEqual((web_names(store), adopted(store, "web_version")), ([], {}))

    def test_what_cannot_be_built_leaves_no_request(self) -> None:
        """拼不出来的，在存请求以前就停，不会卡住这本书。"""
        store = open_translated(self, FIVE)
        with mock.patch.object(e_publish.e_web, "build_web", side_effect=WebBuildError("图裁不出来")):
            with self.assertRaises(WebBuildError):
                make_web(store, new=True)
        self.assert_untouched(store)
        set_figure_mode(store, "U0021", "整页")
        self.assertEqual(make_web(store, new=True).web_version, "v0001")


class TestInterrupted(PublishCase):
    def test_four_points_end_the_same(self) -> None:
        whole = files_of(version(open_translated(self, FIVE, published=True), "v0001"))
        for point in ("web_staged", "web_checked", "web_prepared", "web_renamed"):
            with self.subTest(point):
                store = open_translated(self, FIVE)
                with self.assertRaises(Broken):
                    make_web(store, new=True, fault_hook=break_at(point))
                store = self.reopen(store)
                made = make_web(store, new=False)
                self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0001", "M0001", True))
                self.assertEqual(files_of(version(store, "v0001")), whole)
                self.assertEqual(len(web_requests(store)), 1)
                self.assertEqual({k: r["state"] for k, r in adopted(store, "web_version").items()}, {"v0001": "已发布"})


class TestSource(unittest.TestCase):
    def test_only_the_entrances_that_carry_a_request(self) -> None:
        source = (REPO_ROOT / "src" / "xinyiju" / "e_publish.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b(stage_web|publish_web|recover_web|discard_unfinished_web)\b", source))
        for name in ("begin_web_request", "stage_requested_web", "publish_requested_web", "recover_requested_web"):
            self.assertIn(name, source)

    def test_no_outside_library_in_the_page(self) -> None:
        html = version(open_translated(self, FIVE, published=True), "v0001").joinpath("index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"<script[^>]*>|<link[^>]*>", html), ["<script>"])
        self.assertIsNone(re.search(r"https?:|@import|import\(|src=\"(?!pages/|figures/)", html))


if __name__ == "__main__":
    unittest.main()
