"""制作只问两件事：依据相同吗，成品还好吗。同时点、断在三处、坏了丢了、盘满，逐样看目录数、制作记录和字节。

书是海港小书，页图是 1×1 的小图，别的走产品自己的出版入口；预期手写。
"""

from __future__ import annotations

import errno
import shutil
import threading
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from tests.r_books import ReviseBook
from xinyiju import book_app, e_publish, e_store, r_make, r_state
from xinyiju import d_draft as d
from xinyiju.e_check import WebCheckError
from xinyiju.storage import BookStore


class Broken(Exception):
    """模拟断在这里。"""


def break_at(point: str):
    def hook(name: str) -> None:
        if name == point:
            raise Broken(name)
    return hook


class MakeCase(ReviseBook):
    def setUp(self) -> None:
        super().setUp()
        self.opened()

    @property
    def web(self) -> Path:
        return e_store.web_dir(self.store)

    def files(self) -> dict[str, bytes]:
        return {p.relative_to(self.web).as_posix(): p.read_bytes() for p in sorted(self.web.rglob("*")) if p.is_file()}

    def facts(self) -> tuple:
        """网页夹的全部字节、制作请求、发送次数、成果版本数。"""
        count = lambda table: self.store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: E731
        return self.files(), len(e_store.web_requests(self.store)), count("send_attempts"), count("artifact_versions")

    def new(self, **given) -> e_publish.WebResult:
        try:
            return e_publish.make_web(self.store, **{"new": True, **given})
        except e_publish.NeedsConfirmation as asked:
            return e_publish.make_web(self.store, **{"new": True, **given}, confirm=asked.token)

    def look(self) -> dict:
        return e_publish.look(self.store)

    def reworded(self) -> str:
        rowe = self.sid("Captain Rowe")
        self.change(rowe, self.words(rowe) + "完。")
        return rowe


class TestManyClicksOneMaking(MakeCase):
    def together(self, *ways) -> list:
        """几处同时点，各开各的书库连接，一起放行。"""
        gate, got = threading.Barrier(len(ways)), []

        def click(way) -> None:
            store = BookStore.open_book(self.store.book_dir)
            try:
                gate.wait()
                got.append(way(store))
            except Exception as exc:  # noqa: BLE001 - 交给用例去断言
                got.append(exc)
            finally:
                store.close(do_checkpoint=False)

        threads = [threading.Thread(target=click, args=(way,)) for way in ways]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return got

    def test_the_same_book_is_not_made_again(self) -> None:
        before = self.facts()
        got = self.together(lambda s: e_publish.make_web(s, new=True), lambda s: e_publish.make_web(s, new=False), lambda s: r_make.make(s))
        self.assertEqual(sorted(x.web_version for x in got if x is not None), ["v0001", "v0001"], got)
        self.assertEqual([x.made_now for x in got if x is not None], [False, False])
        self.assertEqual(self.facts(), before, "目录、制作记录、请求、字节都不许多")

    def test_a_changed_book_is_made_once(self) -> None:
        self.reworded()
        _, requests, sent, _ = self.facts()
        got = self.together(*[lambda s: e_publish.make_web(s, new=True)] * 2, lambda s: r_make.make(s))
        self.assertEqual({x.web_version for x in got if x is not None}, {"v0002"}, got)
        self.assertEqual(sum(x.made_now for x in got if x is not None), 1)
        self.assertEqual(sorted(p.name for p in self.web.iterdir()), ["v0001", "v0002"])
        after = self.facts()
        self.assertEqual((after[1], after[2]), (requests + 1, sent))

    def test_a_second_window_does_not_wait_for_ever(self) -> None:
        with e_store.making(self.store):
            self.assertTrue(e_store.being_made(self.store))
            other = BookStore.open_book(self.store.book_dir)
            self.addCleanup(other.close)
            with self.assertRaisesRegex(e_store.WebBusy, "什么都没有动"), e_store.making(other, wait=0.1):
                self.fail("制作权给了两处")
        self.assertFalse(e_store.being_made(self.store))


class TestWhatIsWrongAndWhatToDo(MakeCase):
    def test_each_kind_of_damage_is_named_and_repaired_beside(self) -> None:
        """目录丢、入口丢、资源改坏：说得出是哪一种，坏的一个字节不动，另号做出来和原来一样，那以后还是一份好的。"""
        good = {k.partition("/")[2]: v for k, v in self.files().items()}
        self.assertEqual((self.look()["state"], self.look()["can"]), ("最新", ["接着读", "带走一份"]))

        def lose_folder(folder: Path) -> None:
            shutil.rmtree(folder)

        def lose_entry(folder: Path) -> None:
            (folder / "index.html").unlink()

        def spoil(folder: Path) -> None:
            (folder / "pages" / "page-0002.png").write_bytes(b"x")

        for n, (state, harm) in enumerate({"目录丢了": lose_folder, "入口丢了": lose_entry, "资源坏了": spoil}.items(), start=1):
            with self.subTest(state):
                harm(self.web / f"v000{n}")
                damaged = self.files()
                seen = self.look()
                self.assertEqual((seen["state"], seen["healthy"], seen["same"], seen["can"]), (state, False, True, ["修复阅读版"]))
                made = self.new()
                self.assertEqual((made.web_version, made.made_now), (f"v000{n + 1}", True))
                self.assertEqual({p.relative_to(made.index_path.parent).as_posix(): p.read_bytes()
                                  for p in made.index_path.parent.rglob("*") if p.is_file()}, good)
                self.assertEqual({k: v for k, v in self.files().items() if not k.startswith(made.web_version)}, damaged)
                self.assertEqual((self.look()["state"], self.look()["version"]), ("最新", made.web_version))
                self.assertFalse(self.new().made_now)

    def test_a_revised_book_shows_the_difference_and_keeps_the_old(self) -> None:
        first = self.files()
        self.reworded()
        kept = self.sid("On the night of the fourth")
        self.change(kept, self.words(kept) + "完。")
        seen = self.look()
        self.assertEqual((seen["state"], seen["same"], seen["healthy"], seen["changes"]), ("有改动", False, True, ["正文改过 2 段"]))
        self.assertEqual(seen["can"], ["更新阅读版", "接着读", "带走一份"])
        self.assertEqual(self.new().web_version, "v0002")  # 攒了两处，只出一版
        self.assertEqual({k: v for k, v in self.files().items() if k.startswith("v0001")}, first)
        self.assertEqual((self.look()["state"], self.look()["others"]), ("最新", ["v0001"]))

    def test_changed_and_taken_back_uses_the_old_version_again(self) -> None:
        """改一处、出了版，再撤回去：依据和头一版一样，头一版还好好的，指回去用它，不另做；重做回来也一样。"""
        before = self.files()
        self.reworded()
        self.assertEqual(self.new().web_version, "v0002")
        for redo, name in ((False, "v0001"), (True, "v0002"), (False, "v0001")):
            with self.subTest(redo=redo):
                self.assertIsNotNone(r_make.undo(self.store, 1, redo=redo))
                self.assertTrue(r_state.waiting(self.store))
                made = r_make.make(self.store)
                self.assertEqual((made.web_version, made.made_now), (name, False))
                self.assertFalse(r_state.waiting(self.store))
                self.assertIsNone(r_make.make(self.store))
                self.assertEqual((self.look()["state"], self.look()["version"], book_app._web_facts(self.store)["current"]), ("最新", name, name))
        self.assertEqual({k: v for k, v in self.files().items() if k.startswith("v0001")}, before)
        self.assertEqual(len(e_store.web_requests(self.store)), 2)
        self.change(rowe := self.sid("Captain Rowe"), self.words(rowe) + "又改。")
        self.assertEqual(r_make.make(self.store).web_version, "v0003")

    def test_a_note_that_lost_its_place_is_marked(self) -> None:
        """挂注的那几个字改掉了：网页上记号、书末各写明待定位；核对的一方自己算，漏标、乱标都拦下；旧版照旧逐字节重做。"""
        first = {k.partition("/")[2]: v for k, v in self.files().items()}
        rowe = self.sid("Captain Rowe")
        self.change(rowe, self.words(rowe).replace("谁也不信那盏灯", "没人相信那盏灯"))
        html = self.new().index_path.read_text(encoding="utf-8")
        self.assertRegex(html, r'<a class="ref ai" id="ai-ref-1" href="#ai-1"><sup>AI注1（待定位）</sup></a></div>')
        self.assertEqual((html.count("（待定位）"), html.count('class="loose"')), (1, 1))
        real = e_publish._loose
        for name, wrong in (("漏标", lambda *a: []), ("标错一条", lambda *a: ["A0002"])):
            with self.subTest(name), mock.patch.object(e_publish, "_loose", wrong), self.assertRaisesRegex(WebCheckError, "K9.*AI注1"):
                self.new()
                self.assertEqual(self.look()["state"], "半份")
        self.assertEqual(e_publish._loose, real)
        self.assertEqual((self.new().web_version, self.look()["state"], self.look()["half"]), ("v0002", "最新", None))
        shutil.rmtree(self.web / "v0001")
        shutil.rmtree(self.web / "v0002")
        for name, want in (("v0001", first), ("v0002", html)):
            made = r_make.restore(self.store, name).index_path
            self.assertEqual(made.read_bytes(), want["index.html"] if name == "v0001" else html.encode("utf-8"))

    def test_a_spoiled_version_is_repaired_beside_and_left_as_it_is(self) -> None:
        """夹子还在、里面坏了一张图：点“修复”照原来的依据另号做一份好的，坏的那一份一个字节不动；好好的再点不另做。"""
        self.assertIsNone(r_make.restore(self.store, "v0001"))
        good = {k.partition("/")[2]: v for k, v in self.files().items()}
        picture = next(p for p in sorted((self.web / "v0001").rglob("*.png")))
        picture.chmod(0o666)
        picture.write_bytes(picture.read_bytes()[:-9])
        spoiled = {k: v for k, v in self.files().items() if k.startswith("v0001")}
        made = r_make.restore(self.store, "v0001")
        self.assertEqual(made.web_version, "v0002")
        self.assertEqual({k.partition("/")[2]: v for k, v in self.files().items() if k.startswith("v0002")}, good)
        self.assertEqual({k: v for k, v in self.files().items() if k.startswith("v0001")}, spoiled)

    def test_an_old_version_is_repaired_from_its_own_basis_only(self) -> None:
        first = {k.partition("/")[2]: v for k, v in self.files().items()}
        self.reworded()
        self.new()
        shutil.rmtree(self.web / "v0001")
        made = r_make.restore(self.store, "v0001")
        self.assertEqual(made.web_version, "v0003")
        self.assertEqual({k.partition("/")[2]: v for k, v in self.files().items() if k.startswith("v0003")}, first)
        self.assertEqual(self.look()["version"], "v0002", "修回来的旧版不冒充最新")
        # 缺了依据就停，什么都不写
        shutil.rmtree(self.web / "v0003")
        before, basis = self.files(), r_state.basis_of(self.store, "M0001")
        lost = next(s["translation_version_id"] for s in basis["states"].values() if s["translation_version_id"])
        real = type(self.store).get_artifacts_by_version_ids
        with mock.patch.object(type(self.store), "get_artifacts_by_version_ids",
                               lambda this, ids: {k: v for k, v in real(this, ids).items() if k != lost}), \
                self.assertRaisesRegex(r_make.NoBasis, "译文版本"):
            r_make.restore(self.store, "v0001")
        self.assertEqual(self.files(), before)


class TestCutOff(MakeCase):
    def test_repair_after_undo(self) -> None:
        self.reworded()
        self.new()
        r_make.undo(self.store, 1)
        self.assertEqual(r_make.make(self.store).web_version, "v0001")
        picture = next((self.web / "v0001").rglob("*.png"))
        picture.chmod(0o666)
        picture.write_bytes(b"broken")
        r_make.restore(self.store, "v0001")
        self.assertEqual(book_app._web_facts(self.store)["current"], "v0003")
        self.assertEqual(self.look()["state"], e_publish.FRESH)
        self.assertIsNone(r_make.make(self.store))
        self.assertEqual(picture.read_bytes(), b"broken")

    def cut(self, point: str) -> None:
        self.reworded()
        with self.assertRaises(Broken):
            self.new(fault_hook=break_at(point))
        self.reopen()

    def test_three_places(self) -> None:
        """登记以前、文件落了记录还没跟上、改完名还没认：重开都认得出，接着做还是原号，上一次的好版一直能开。"""
        for point in ("web_staged", "web_prepared", "web_renamed"):
            with self.subTest(point):
                self.setUp()
                first = self.files()
                self.cut(point)
                seen = self.look()
                self.assertEqual((seen["state"], seen["version"], seen["healthy"]), ("半份", "v0001", True))
                self.assertEqual((seen["half"]["production"], seen["half"]["same"], seen["can"]),
                                 ("M0002", True, ["继续制作", "接着读", "带走一份"]))
                self.assertEqual(book_app._web_facts(self.store)["current"], "v0001", "半份不许冒充可读")
                made = self.new()
                self.assertEqual((made.web_version, made.production_id, made.made_now), ("v0002", "M0002", True))
                self.assertEqual({k: v for k, v in self.files().items() if k.startswith("v0001")}, first)
                self.assertEqual(self.look()["state"], "最新")

    def test_a_spoiled_half_is_moved_aside_and_nothing_else_is(self) -> None:
        self.cut("web_prepared")
        other = self.web / ".staging-说不清是谁的"
        other.mkdir()
        half = next(p for p in self.web.glob(".staging-*") if p != other)
        (half / "index.html").write_text("坏了", encoding="utf-8")
        seen = self.look()
        self.assertEqual((seen["state"], seen["can"][0], seen["half"]["version"]), ("半份", "隔离这半份", "v0002"))
        self.assertIn("index.html", seen["words"])
        with self.assertRaises(e_store.WebStoreError):
            self.new()
        first = {k: v for k, v in self.files().items() if k.startswith("v0001")}
        (moved,) = e_store.discard_unfinished_web(self.store, "v0002")
        self.assertEqual((moved / "index.html").read_text(encoding="utf-8"), "坏了")
        self.assertTrue(other.is_dir())
        self.assertEqual({k: v for k, v in self.files().items() if k.startswith("v0001")}, first)
        made = self.new()
        self.assertEqual((made.web_version, made.production_id), ("v0003", "M0003"), "作废的号不再用")

    def test_a_half_whose_basis_moved_on_is_not_passed_off_as_new(self) -> None:
        """半份还好，书的依据却变了：不悄悄换掉；接着做出来的是当时那一份，再另出现在的。"""
        self.cut("web_prepared")
        self.store.save_program_artifact(artifact_kind="figure_choice", artifact_id=(fig := self.figure()), content={"segment_id": fig, "mode": "整页"})
        seen = self.look()
        self.assertEqual((seen["state"], seen["half"]["same"], seen["can"][:2]), ("半份", False, ["继续制作", "隔离这半份"]))
        with self.assertRaises(e_publish.WebPending):
            self.new()
        self.assertEqual(e_publish.make_web(self.store, new=False).web_version, "v0002")
        self.assertEqual(self.look()["changes"], [f"图 {fig}：裁图 → 整页"])
        self.assertEqual(self.new().web_version, "v0003")

    def figure(self) -> str:
        return next(s["segment_id"] for s in self.now.snapshot["segments"] if s["role"] == "图")


class TestNoRoom(MakeCase):
    def test_looked_at_before_and_caught_while_writing(self) -> None:
        self.reworded()
        before = self.files()
        usage = namedtuple("usage", "total used free")
        with mock.patch.object(e_store.shutil, "disk_usage", lambda path: usage(1, 1, 500_000_000)), \
                self.assertRaisesRegex(e_store.WebNoRoom, "0.5 GB.*旧版照样能看"):
            self.new()
        real, wrote = e_store._write, []

        def full(path: Path, data: bytes) -> None:
            if len(wrote) == 3:
                raise OSError(errno.ENOSPC, "No space left on device")
            wrote.append(path)
            real(path, data)

        with mock.patch.object(e_store, "_write", full), self.assertRaisesRegex(e_store.WebNoRoom, "写到一半盘满了"):
            self.new()
        self.assertEqual((len(wrote), self.files()), (3, before), "写了一半的清掉，旧版不动")
        self.assertEqual(self.new().web_version, "v0002")
        self.assertEqual(sorted(r["state"] for r in d.adopted(self.store, "web_version").values()), ["已发布", "已发布"])


if __name__ == "__main__":
    unittest.main()
