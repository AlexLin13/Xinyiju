"""书架登记和历书：认书只凭书号，拷贝不合并，搬走的不悄悄消失，旧页面拿着别的书号办不了事。"""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import rmtree_safe
from tests.s_shelf_books import TITLE, PutShelf
from xinyiju import app_library, bookshelf, e_store, edition, pick, unanswered, workbench
from xinyiju.storage import BookStore


class TestTrialExit(unittest.TestCase):
    def test_pending_choice_does_not_discard_the_live_copy(self) -> None:
        from tests.bonfire_trial import 模拟 as trial

        with mock.patch.object(trial, "opened", return_value=Path("本次模拟")), \
                mock.patch.object(trial, "choosing", return_value=True), \
                mock.patch.object(trial, "quit_shell") as quit_shell, mock.patch.object(trial, "drop_program") as drop:
            with self.assertRaisesRegex(trial.Stop, "先选好或取消"):
                trial.finish(None)
            quit_shell.assert_not_called()
            drop.assert_not_called()


class ShelfCase(unittest.TestCase):
    def setUp(self) -> None:
        self.shelf = PutShelf(self)
        self.desk = self.shelf.desk

    def refused(self, says: str, call, *args, **kwargs) -> None:
        with self.assertRaises(workbench.Refused) as caught:
            call(*args, **kwargs)
        self.assertIn(says, str(caught.exception))

    def choosing(self, folder):
        return mock.patch.object(app_library, "pick", return_value=folder)

    def add(self, folder: Path) -> str:
        with self.choosing(folder):
            return self.desk.do({"action": "shelf_add"})["name"]

    def move_out(self, name: str) -> Path:
        place = self.shelf.tmp / "别的地方" / name
        place.parent.mkdir(exist_ok=True)
        (self.shelf.root / name).rename(place)
        return place


class TestWhichBook(ShelfCase):
    def test_same_title_and_copies_are_told_apart(self) -> None:
        shutil.copytree(self.shelf.root / "甲", self.shelf.root / "甲的拷贝")
        rows = self.shelf.rows()
        self.assertEqual({r["title"] for r in rows.values()}, {TITLE})
        self.assertEqual((rows["甲"]["same_book"], rows["甲"]["same_title"]), (["甲的拷贝"], ["乙"]))
        self.assertIn("不要在两处办理，否则会各自计费", " ".join(rows["甲的拷贝"]["notes"]))
        self.assertEqual((rows["乙"]["same_book"], sorted(rows["乙"]["same_title"])), ([], ["甲", "甲的拷贝"]))
        row = rows["甲"]["book"]
        self.assertEqual((row["stage"], row["webs"], row["entry_exists"], row["commissions"]), ("办完了", ["v0001"], True, 0))

    def test_an_old_page_holding_another_books_number_is_refused(self) -> None:
        """旧页面还拿着甲的号，文件夹里已经换成乙：看、办、翻页都不行。"""
        for call, ask in ((self.desk.ask, {"what": "search", "words": "客栈"}), (self.desk.ask, {"what": "history"}),
                          (self.desk.do, {"action": "stop"}), (self.desk.do, {"action": "shelf_open"}),
                          (self.desk.do, {"action": "case_grant", "cases": []})):
            with self.subTest(ask=ask):
                self.refused("不是你刚才看的那本书", call, {**ask, "book": "乙", "book_id": "book-jia"})
        self.refused("不是你刚才看的那本书", self.desk.page_image, "乙", 1, "book-jia")
        self.refused("不是你刚才看的那本书", self.desk.sheet, "乙", {"book_id": "book-jia"})
        self.refused("不是你刚才看的那本书", self.desk.look, "乙", "book-jia")
        self.refused("要说清是哪一本书", self.desk.ask, {"what": "search", "book": "乙", "words": "客栈"})
        self.assertEqual(self.desk.look("乙", "book-yi")["book_id"], "book-yi")

    def test_results_survive_switching_renaming_moving_and_losing_derived_folders(self) -> None:
        asked = ("琉璃", "鹦鹉", "mill", "100%_x")
        before = {w: self.shelf.found("甲", w) for w in asked}
        self.assertEqual([len(x) for x in before.values()], [1, 1, 2, 2])
        self.shelf.do("shelf_open", "乙")
        self.assertEqual({w: self.shelf.found("甲", w) for w in asked}, before)
        name = self.add(self.move_out("甲"))
        self.assertEqual(name, "别处/甲")
        rmtree_safe(self.shelf.tmp / "别的地方" / "甲" / "web")  # 派生的网页丢了，记录还在书库里
        self.shelf.reopen()
        self.assertEqual({w: self.shelf.found(name, w) for w in asked}, before)
        self.assertEqual({w: self.shelf.found(name, w, version="v0001") for w in asked}, before)
        (self.shelf.root / bookshelf.FILE).unlink()  # 登记也丢了：别处的重新选一次就回来
        self.assertEqual(self.desk.shelf.names(), ["乙"])
        self.assertEqual({w: self.shelf.found(self.add(self.shelf.tmp / "别的地方" / "甲"), w) for w in asked}, before)


class TestWhatTheCardMayPromise(ShelfCase):
    """书卡给不给读：只认此刻打得开的入口。没有的，说清是丢了、停在半路、有缺项没看过，还是要先做一份。"""

    def test_files_gone_is_not_readable(self) -> None:
        self.assertEqual(self.shelf.rows()["甲"]["book"]["web_state"], "ready")
        rmtree_safe(self.shelf.root / "甲" / "web" / "v0001")
        book = self.shelf.rows()["甲"]["book"]
        self.assertEqual((book["web_state"], book["entry_exists"], book["current"]), ("lost", False, "v0001"))
        self.assertEqual(self.shelf.rows()["乙"]["book"]["web_state"], "ready")
        with mock.patch.object(e_store, "being_made", return_value=True):  # 正在补的时候不催着修
            self.assertEqual(self.shelf.rows()["甲"]["book"]["web_state"], "making")

    def test_before_the_first_edition(self) -> None:
        """一版也没有出过：正文没好、停在半路、有缺项、只差做一份，四样分开。"""
        store = BookStore.open_book(self.shelf.root / "甲")
        self.addCleanup(store.close)
        now, real = edition.current(store), bookshelf.d.adopted
        clean = {"没抄出来": [], "没对校": [], "没译成": [], "没校完": []}
        gap = {**clean, "没抄出来": [{"page_id": "p2", "pages": [2]}]}

        def state() -> str:
            return bookshelf.brief(store)["web_state"]

        with mock.patch.object(bookshelf.d, "adopted", side_effect=lambda s, kind: {} if kind == "web_version" else real(s, kind)):
            self.assertEqual(state(), "half")  # 请求留着，网页记录一份也没有
            with mock.patch.object(e_store, "current_web_request", return_value=None):
                self.assertEqual(state(), "none")
                with mock.patch.object(edition.e_state, "missing_items", return_value=gap):
                    edition.settle(store, now)
                self.assertEqual(state(), "gaps")
                with mock.patch.object(edition.e_state, "missing_items", return_value=clean):
                    edition.settle(store, now)
                self.assertEqual(state(), "make")

    def test_only_the_undecided_wait_for_the_reader(self) -> None:
        """暂留、批准过的不再催：书卡数的是还等读者定的，不是全部没有回音的。"""
        with mock.patch.object(unanswered, "prompts", return_value=["a"]):
            self.assertEqual(self.shelf.rows()["甲"]["book"]["to_decide"], 1)
        self.assertEqual(self.shelf.rows()["甲"]["book"]["to_decide"], 0)


class TestTheList(ShelfCase):
    def test_a_book_moved_away_is_listed_and_found_again_by_number(self) -> None:
        self.shelf.do("shelf_open", "甲")
        opened = self.shelf.rows()["甲"]["last_opened"]
        self.assertTrue(opened)
        place = self.move_out("甲")
        row = self.shelf.rows()["甲"]
        self.assertIsNone(row["book"])
        self.assertIn("重新定位", row["problem"])
        self.assertNotIn("甲", self.desk.shelf.names())
        where = {"action": "shelf_relocate", "row": "甲", "book_id": "book-jia"}
        with self.choosing(self.shelf.root / "乙"):
            self.refused("不是同一本书", self.desk.do, where)
        with self.choosing(self.shelf.tmp):
            self.refused("没有新译局的书", self.desk.do, where)
        with self.choosing(None):  # 取消
            self.assertEqual(self.desk.do(where), {"name": None})
        with self.choosing(place):
            self.assertEqual(self.desk.do(where), {"name": "别处/甲"})
        rows = self.shelf.rows()
        self.assertEqual((sorted(rows), rows["别处/甲"]["last_opened"], rows["别处/甲"]["problem"]), (["乙", "别处/甲"], opened, ""))

    def test_renamed_inside_the_shelf_is_recognised(self) -> None:
        self.shelf.rows()
        (self.shelf.root / "甲").rename(self.shelf.root / "改过名")
        rows = self.shelf.rows()
        self.assertEqual(sorted(rows), ["乙", "改过名"])
        self.assertIn("原来叫“甲”", rows["改过名"]["notes"][0])

    def test_a_copy_is_not_a_move(self) -> None:
        copy = self.shelf.tmp / "拷贝"
        shutil.copytree(self.shelf.root / "甲", copy)
        self.shelf.rows()
        with self.choosing(copy):
            self.refused("是一份拷贝", self.desk.do, {"action": "shelf_relocate", "row": "甲", "book_id": "book-jia"})
        self.assertEqual(self.add(copy), "别处/拷贝")
        self.assertEqual(self.shelf.rows()["别处/拷贝"]["same_book"], ["甲"])

    def test_removing_never_deletes_and_can_be_undone(self) -> None:
        self.shelf.rows()
        self.refused("别的书", self.desk.do, {"action": "shelf_remove", "row": "甲", "book_id": "book-yi"})
        self.desk.do({"action": "shelf_remove", "row": "甲", "book_id": "book-jia"})
        self.assertEqual(self.desk.overview()["books"], ["乙"])
        self.assertTrue((self.shelf.root / "甲" / "book.sqlite3").is_file())
        self.refused("没有这本书", self.desk.look, "甲")
        self.assertEqual(self.add(self.shelf.root / "甲"), "甲")
        self.assertEqual(sorted(self.shelf.rows()), ["乙", "甲"])

    def test_a_registered_place_swapped_for_another_book_is_not_opened(self) -> None:
        place = self.shelf.tmp / "外面"
        shutil.copytree(self.shelf.root / "甲", place)
        name = self.add(place)
        rmtree_safe(place)
        shutil.copytree(self.shelf.root / "乙", place)
        self.assertIn("现在是另一本书", self.shelf.rows()[name]["problem"])
        self.refused("不是你刚才看的那本书", self.desk.look, name)  # 不带书号的旧请求也不放行

    def test_broken_register_and_broken_book_are_said_not_hidden(self) -> None:
        (self.shelf.root / bookshelf.FILE).write_text("{坏的", encoding="utf-8")
        (self.shelf.root / "乙" / "book.sqlite3").write_bytes(b"not a book")
        rows = self.shelf.rows()
        self.assertIn("打不开", rows["乙"]["problem"])
        self.assertEqual(rows["甲"]["problem"], "")
        self.assertEqual(len(list(self.shelf.root.glob(f"{bookshelf.FILE}.读不懂-*"))), 1)
        self.assertEqual(json.loads((self.shelf.root / bookshelf.FILE).read_text(encoding="utf-8"))["格式"], bookshelf.FORMAT)
        got = self.desk.ask({"what": "find_everywhere", "words": "客栈"})
        self.assertEqual([b["name"] for b in got["books"]], ["甲"])
        self.assertEqual([m["name"] for m in got["not_searched"]], ["乙"])  # 没查成的明说

    def test_the_web_page_cannot_smuggle_a_path(self) -> None:
        """只有本机窗口给得了路径；请求里塞路径没有用，登记里的位置变成联接也不跟过去。"""
        with self.choosing(None):
            self.assertEqual(self.desk.do({"action": "shelf_add", "folder": str(self.shelf.root / "甲"), "path": "x"}), {"name": None})
        place = self.move_out("甲")
        name = self.add(place)
        for bad in (str(place), "别处/../甲", "../别的地方/甲", "别处", ["甲"], None):
            self.refused("没有这本书", self.desk.shelf.book, bad)
        real = place.with_name("真的")
        place.rename(real)
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(real), str(place))
            self.addCleanup(os.rmdir, place)
        else:
            place.symlink_to(real, target_is_directory=True)
            self.addCleanup(place.unlink)
        self.refused("没有这本书", self.desk.shelf.book, name)
        for name in bookshelf.RESERVED:
            self.refused("书架保留的名称", self.desk.shelf.place_for, name)


class TestHistory(ShelfCase):
    def test_versions_money_and_stops(self) -> None:
        with self.shelf.reading("甲") as store:
            got = bookshelf.history(store)
        self.assertEqual([(w["version"], w["state"], w["can_open"]) for w in got["web_versions"]], [("v0001", "已发布", True)])
        self.assertAlmostEqual(sum(x["cost"] for x in got["spent_on"]), got["spent"])
        self.assertIn("翻译", [x["name"] for x in got["spent_on"]])
        self.assertIn("书情", got["profile"])
        store = bookshelf.BookStore.open_book(self.shelf.root / "甲")
        try:
            from xinyiju.connector import ConnectorRegistry
            from xinyiju.dispatch import BookDispatcher

            disp = BookDispatcher(store, ConnectorRegistry())
            disp.stop_book("user_stop")
            disp.stop_book("user_stop_after:user_stop")  # 已经停着，不算第二次
            disp.resume_book()
            disp.pause_book("budget_exhausted")
            disp.close()
        finally:
            store.close()
        got = self.shelf.ask("history", "甲")
        self.assertEqual([s["why"] for s in got["stops"]], ["你停止了发送", "额度不够再发下一件"])
        self.assertIn("额度不够", got["state"])

    def test_isolation_never_calls_system_browser(self) -> None:
        with mock.patch.dict(workbench.os.environ, {"BONFIRE_ROOT": str(self.shelf.root)}), mock.patch.object(workbench.webbrowser, "open") as opened:
            with self.assertRaisesRegex(workbench.Refused, "系统浏览器"):
                self.shelf.do("web_open", "甲", version="v0001", anchor="s-6")
            with self.assertRaisesRegex(workbench.Refused, "系统浏览器"):
                self.shelf.do("read", "甲")
            opened.assert_not_called()

    def test_open_an_old_version_at_a_place(self) -> None:
        with mock.patch.dict(workbench.os.environ, {"BONFIRE_ROOT": ""}), mock.patch.object(workbench.webbrowser, "open") as opened:
            self.shelf.do("web_open", "甲", version="v0001", anchor="s-6")
        self.assertTrue(opened.call_args.args[0].endswith("/web/v0001/index.html#s-6"))
        for bad in ({"version": "v0002"}, {"version": "../v0001"}, {"version": "v0001", "anchor": "x"}, {}):
            with mock.patch.object(workbench.webbrowser, "open") as opened, self.assertRaises(workbench.Refused):
                self.shelf.do("web_open", "甲", **bad)
            opened.assert_not_called()


class TestPicker(unittest.TestCase):
    def test_answers_cancel_timeout_and_one_at_a_time(self) -> None:
        done = mock.Mock(returncode=0, stdout=json.dumps("某处/书").encode())
        with mock.patch.object(pick.subprocess, "run", return_value=done) as run:
            self.assertEqual(pick.pick("folder", "选"), Path("某处/书"))
            self.assertEqual(json.loads(run.call_args.args[0][-1]), ["folder", "选", ""])
            done.stdout = b'""'
            self.assertIsNone(pick.pick())
        with mock.patch.object(pick.subprocess, "run", side_effect=pick.subprocess.TimeoutExpired("x", 1)):
            self.assertIsNone(pick.pick())
        with pick._one, self.assertRaises(pick.PickerBusy):
            pick.pick()


if __name__ == "__main__":
    unittest.main()
