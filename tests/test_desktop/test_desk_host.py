"""外壳要的后台口子：几本书各是什么样子、停哪几本、没变的书不重算。不起进程、不开窗。"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import desk_host, workbench
from xinyiju.storage import BookStore


def job(action: str, running: bool, code: int | None = None):
    return SimpleNamespace(action=action, running=running,
                           facts=lambda: {"action": action, "running": running, "code": code, "said": ""})


class TestDeskHost(unittest.TestCase):
    def setUp(self) -> None:
        root = make_temp_dir("host_")
        self.addCleanup(rmtree_safe, root)
        self.desk = workbench.Desk(workbench.Shelf(root / "书架"))
        BookStore.create_book(root / "书架" / "甲", book_id="book-a", title="甲书", selected_connector_name="fake_main",
                              selected_model="fake-m1", budget_limit_micros=10_000_000).close()

    def one(self) -> dict:
        return desk_host.status(self.desk)[0]

    def test_kinds_follow_the_book_and_the_command(self) -> None:
        self.assertEqual((self.one()["title"], self.one()["kind"], self.one()["in_flight"]), ("《甲书》（甲）", "idle", 0))
        self.desk.jobs["甲"] = [job("继续", True)]
        self.assertEqual(desk_host.busy(self.desk), [{"name": "甲", "title": "《甲书》（甲）", "in_flight": 0, "halted": False}])
        self.desk.jobs["甲"] = [job("继续", False, 6)]
        self.assertEqual((self.one()["kind"], self.one()["by_user"]), ("halted", False))
        self.desk.jobs["新"] = [job("委托", True)]  # 正在建、书架上还没有的
        self.assertEqual({b["name"]: b["kind"] for b in desk_host.status(self.desk)}, {"甲": "halted", "新": "working"})

    def test_stop_goes_through_the_same_door_as_the_page(self) -> None:
        self.desk.jobs["甲"] = [job("继续", True)]
        with mock.patch.object(workbench, "Job", lambda action, argv: job(action, True)):
            self.assertEqual(desk_host.route(self.desk, "POST", "/shell/stop", {})[1], {"stopped": ["甲"], "failed": []})
        self.assertEqual([j.action for j in self.desk.jobs["甲"]], ["继续", "停止"])
        self.assertEqual(desk_host.stop(self.desk, ["没有这本"])["failed"][0]["name"], "没有这本")
        # 叫过停不等于停了：书里真记下停发，外壳才说“已停”
        self.assertEqual([b["halted"] for b in desk_host.busy(self.desk)], [False])
        store = BookStore.open_book(self.desk.shelf.root / "甲")
        with store.conn:
            store.conn.execute("UPDATE book_meta SET run_state = 'stopped', stop_reason = 'user_stop'")
        store.close()
        self.assertEqual([b["halted"] for b in desk_host.busy(self.desk)], [True])

    def test_an_unchanged_book_is_not_read_again(self) -> None:
        first = desk_host.status(self.desk)
        with mock.patch.object(desk_host, "_one", side_effect=AssertionError("不该重读")):
            self.assertEqual(desk_host.status(self.desk), first)
        store = BookStore.open_book(self.desk.shelf.root / "甲")
        with store.conn:
            store.conn.execute("UPDATE book_meta SET run_state = 'stopped', stop_reason = 'user_stop'")
        store.close()
        self.assertEqual((self.one()["kind"], self.one()["by_user"]), ("halted", True))

    def test_announce_hands_out_a_key_and_a_way_to_close(self) -> None:
        server = SimpleNamespace(desk=self.desk, url="http://127.0.0.1:1/?k=x", ticket="x", shutdown=lambda: None)
        told = json.loads(desk_host.announce(server))
        self.assertEqual((told["url"], told["shell_key"]), (server.url, server.shell_key))
        self.assertIsNone(desk_host.route(self.desk, "GET", "/shell/other", None))


if __name__ == "__main__":
    unittest.main()
