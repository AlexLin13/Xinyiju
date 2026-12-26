"""外壳轮询只挑要紧的算，结果要和原来“每本整套看一遍”一字不差：在办、等开工单、等报价、停着、出错、办完、缺项待认、单子断半路。

对照的那一份是改以前的算法照抄在这里，从工作台的 look 取数。预计 10 秒左右。
"""

from __future__ import annotations

import shutil
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests.h_books import StagedBook
from tests.r_books import ReviseBook
from xinyiju import book_app, commission, desk_host, front_desk, r_review, workbench
from xinyiju.storage import BookStore


def job(action: str, running: bool, code: int | None = None) -> Any:
    return SimpleNamespace(action=action, running=running,
                           facts=lambda: {"action": action, "running": running, "code": code, "said": ""})


def by_look(desk: Any, name: str) -> dict[str, Any]:
    """从整本现算的那一份推：和外壳轮询的便宜算法两头对。"""
    look = desk.look(name)
    with book_app.reading(desk.shelf.book(name)) as store:
        reason = store.get_book_meta()["stop_reason"] or ""
        title = commission.book_title(store)
        in_flight = book_app._unsettled(store).get("in_flight", 0)
    versions = look["web"]["versions"]
    last = next((j for j in reversed(look["jobs"]) if j["action"] != "停止"), None)
    state = look["state"]
    if look["working"]:
        kind = "working"
    elif look["reissue_asked"] and not reason.startswith("user_"):
        kind, state = "your_turn", f"有 {look['reissue_asked']} 件未收到有效响应，等你逐件决定"
    elif look["halted"]:
        kind = "halted"
    elif look["stage"] in (front_desk.WAIT_START, front_desk.WAIT_QUOTE) or look["confirm"]:
        kind, state = "your_turn", "等你决定"
    elif last and last["code"] not in (0, None):
        kind = "your_turn" if last["code"] in (book_app.UNCONFIRMED, book_app.YOUR_TURN) else "halted"
        state = "等你决定" if kind == "your_turn" else "停下出错了"
    elif versions and look["stage"] == "办完了" and not look["stuck"] and not look["web"]["half"]:
        kind, state = "done", "办完了"
    else:
        kind = "idle"
    return desk_host._entry(name, book_id=look["book_id"], title=f"《{title}》" + ("" if title == name else f"（{name}）"),
                            state=state, kind=kind, in_flight=in_flight, version=versions[-1] if versions else "",
                            jobs=len(look["jobs"]), halted=look["halted"],
                            by_user=kind == "halted" and reason.startswith((*desk_host._BY_USER, book_app._STOP_AFTER)))


class TestSameAsBefore(ReviseBook):
    def same(self, name: str) -> dict[str, Any]:
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        desk.jobs = self.jobs
        got = next(b for b in desk_host.status(desk) if b["name"] == name)
        self.assertEqual(got, by_look(desk, name))
        return got

    def check(self, name: str, kind: str) -> None:
        with self.subTest(name=name, kind=kind):
            self.assertEqual(self.same(name)["kind"], kind)

    def halt(self, store: BookStore, reason: str | None) -> None:
        with store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET run_state = ?, stop_reason = ?", ("stopped" if reason else "running", reason))

    def test_every_kind_of_book(self) -> None:
        self.jobs: dict[str, list] = {}
        store = self.opened()
        name = "revise"
        self.check(name, "done")
        for jobs, kind in (([job("继续", True)], "working"), ([job("继续", False, 6)], "halted"),
                           ([job("继续", False, book_app.YOUR_TURN)], "your_turn"), ([job("继续", False, 0), job("停止", False, 3)], "done")):
            self.jobs[name] = jobs
            self.check(name, kind)
        self.jobs.clear()
        for reason in ("user_stop", "budget_exhausted"):
            self.halt(store, reason)
            self.check(name, "halted")
        self.halt(store, None)
        with mock.patch.object(book_app.e_publish, "to_confirm", lambda *_: "0" * 12):  # 缺项还没认；照这样出过的不再问
            self.check(name, "your_turn")
        sid = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["role"] == "正文")
        asked = {"kind": "查错", "id": sid, "seen": self.seen(sid), "question": "这里对不对"}
        r_review.accept(store, asked, r_review.offer(store, asked)["token"])  # 点过头、还没发：单子断在半路
        self.assertTrue(r_review.stuck(store))
        self.check(name, "idle")

    def test_books_that_wait_for_a_sheet(self) -> None:
        self.jobs = {}
        self.staged("start")
        self.to_start_offer()
        self.check("start", "your_turn")
        self.halt(self.store, "user_pause")
        self.check("start", "halted")
        self.at_quote()
        self.check("quote", "your_turn")
        self.staged("fresh")
        self.check("fresh", "idle")


if __name__ == "__main__":
    unittest.main()
