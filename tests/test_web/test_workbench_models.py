"""模型服务页：测试连接、批处理价和阶梯价、从资料文件更新。服务是本机回环上的假的；设置只写临时目录，小窗用替身。"""

from __future__ import annotations

import json
import os
import socket
import threading
import unittest
from typing import Any
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_web.test_workbench_connect import DeskCase
from xinyiju import connections, credentials, model_list, workbench

KEY = "sk-" + "sentinelNOTREAL-0123456789abcdef"
ROOTS = {"anthropic": "/v1", "openai": "/v1", "gemini": "/v1beta", "deepseek": ""}


def reply(body: Any, status: str = "200 OK", *more: str) -> bytes:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return "\r\n".join([f"HTTP/1.1 {status}", f"Content-Length: {len(raw)}", *more]).encode() + b"\r\n\r\n" + raw


def listing(protocol: str, names: list[str], cursor: str | None = None) -> bytes:
    if protocol == "gemini":
        return reply({"models": [{"name": f"models/{n}"} for n in names], **({"nextPageToken": cursor} if cursor else {})})
    return reply({"data": [{"id": n} for n in names], "has_more": bool(cursor), "last_id": cursor or (names[-1] if names else None)})


class Server:
    """收齐请求头就记下，照 act(请求行) 回。"""

    def __init__(self, case: unittest.TestCase, act: Any) -> None:
        self.act, self.got = act, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        case.addCleanup(self.sock.close)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data and (piece := conn.recv(65536)):
                    data += piece
                self.got.append(data)
                conn.sendall(self.act(data.partition(b"\r\n")[0].decode()))


class Home(DeskCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("bench_models_")
        self.addCleanup(rmtree_safe, self.root)
        for patcher in (mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")}),
                        mock.patch.object(credentials, "load", lambda name: None)):  # 绝不读本机的凭据管理器
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(credentials.clear_known)
        self.bench(self.root)

    def connect(self, protocol: str, port: int, *names: str, key: bool = True) -> str:
        base = f"http://127.0.0.1:{port}{ROOTS[protocol]}"
        cid = connections.save("假服务", protocol, base, [{"name": n} for n in names])
        if key:
            slot = credentials.slot(cid, base)
            credentials.hold(slot, credentials.check(KEY, slot))
            self.addCleanup(credentials.hold, slot, None)
        return cid

    def probe(self, cid: str) -> dict[str, Any]:
        return self.desk.do({"action": "test_models", "connection": cid})


class TestConnection(Home):
    def check_way_out(self, got: dict[str, Any]) -> None:
        if got["state"] == "ok":
            self.assertEqual(got["next"], [])
            return
        self.assertTrue(got["next"])
        for step in got["next"]:
            self.assertIn(step["do"], ("fill_key", "test_models", "edit_model"))
            self.assertTrue(step["words"])

    def test_six_outcomes_for_each_protocol_stay_apart(self) -> None:
        for protocol in ROOTS:
            answers = {"ok": listing(protocol, ["mine", "other"]), "key": reply({}, "401 Unauthorized"), "missing": listing(protocol, ["other"]),
                       "unsupported": reply({}, "404 Not Found"), "odd": reply(b"<html></html>")}
            with socket.create_server(("127.0.0.1", 0)) as gone:
                shut = gone.getsockname()[1]
            got = {"network": self.probe(self.connect(protocol, shut, "mine"))}
            for state, raw in answers.items():
                server = Server(self, lambda line, raw=raw: raw)
                got[state] = self.probe(self.connect(protocol, server.port, "mine"))
                self.assertEqual(server.got[0].split(b" ")[1].split(b"?")[0], f"{ROOTS[protocol]}/models".encode())
            for state, one in got.items():
                with self.subTest(protocol=protocol, state=state):
                    self.assertEqual(one["state"], state)
                    self.check_way_out(one)
            self.assertEqual(len({one["words"] for one in got.values()}), 6)
            self.assertEqual((got["ok"]["found"], got["missing"]["absent"]), (["mine"], ["mine"]))

    def test_the_name_is_looked_for_on_later_pages(self) -> None:
        for protocol, mark in (("anthropic", "after_id=a%2Fb"), ("openai", "after=a%2Fb"), ("gemini", "pageToken=a%2Fb")):
            with self.subTest(protocol):
                server = Server(self, lambda line, p=protocol, m=mark: listing(p, ["mine"]) if m in line else listing(p, ["other"], "a/b"))
                got = self.probe(self.connect(protocol, server.port, "mine"))
                self.assertEqual((got["state"], len(server.got)), ("ok", 2))

    def test_a_cursor_that_goes_round_stops(self) -> None:
        server = Server(self, lambda line: listing("openai", ["other"], "same"))
        got = self.probe(self.connect("openai", server.port, "mine"))
        self.assertEqual((got["state"], len(server.got)), ("missing", 2))
        self.assertIn("只看了前面一部分", got["words"])

    def test_other_refusals(self) -> None:
        for protocol, raw, state in (
            ("gemini", reply({"error": {"details": [{"reason": "API_KEY_INVALID"}]}}, "400 Bad Request"), "key"),
            ("openai", reply({}, "400 Bad Request"), "odd"),
            ("openai", reply({}, "403 Forbidden"), "key"),
            ("openai", reply({}, "429 Too Many Requests"), "busy"),
            ("openai", reply({}, "503 Service Unavailable"), "busy"),
            ("openai", reply({"data": "no"}), "odd"),
        ):
            with self.subTest(state=state, raw=raw[:30]):
                got = self.probe(self.connect(protocol, Server(self, lambda line, r=raw: r).port, "mine"))
                self.assertEqual(got["state"], state)
                self.check_way_out(got)

    def test_without_a_key_nothing_is_sent(self) -> None:
        server = Server(self, lambda line: listing("openai", ["mine"]))
        got = self.probe(self.connect("openai", server.port, "mine", key=False))
        self.assertEqual((got["state"], server.got), ("no_key", []))
        self.check_way_out(got)

    def test_the_key_stays_in_the_header_and_nothing_is_recorded(self) -> None:
        elsewhere = Server(self, lambda line: listing("openai", ["mine"]))
        for raw in (reply({}, "302 Found", f"Location: http://127.0.0.1:{elsewhere.port}/v1/models"),
                    reply({"error": KEY}, "401 Unauthorized"), listing("openai", [KEY])):
            server = Server(self, lambda line, r=raw: r)
            got = self.probe(self.connect("openai", server.port, "mine"))
            self.assertNotIn(KEY, json.dumps(got, ensure_ascii=False))
            self.assertEqual(server.got[0].count(KEY.encode()), 1)
            self.assertNotIn(KEY.encode(), server.got[0].partition(b"\r\n")[0])
        self.assertEqual(elsewhere.got, [])
        self.assertFalse((connections.home() / credentials.ANSWERS).exists())

    def test_more_pages_than_the_limit(self) -> None:
        count = iter(range(1000))
        server = Server(self, lambda line: listing("openai", ["other"], f"c{next(count)}"))
        got = self.probe(self.connect("openai", server.port, "mine"))
        self.assertEqual((got["state"], len(server.got)), ("missing", model_list.MOST_PAGES))


class TestPrices(Home):
    def setUp(self) -> None:
        super().setUp()
        self.ref = self.connect("openai", 9, "m", key=False) + "/m"

    def price(self, **rates: Any) -> dict[str, Any]:
        return self.desk.do({"action": "set_rates", "ref": self.ref, "rates": {"input": "2", "output": "10", **rates}})["rates"]

    def test_batch_price_filled_cleared_and_miswritten(self) -> None:
        self.assertNotIn("batch", self.price(batch=None, tiers=None))  # 没填就是没有，不照平时价打折
        filled = self.price(batch={"input": "1", "with_cache": None}, tiers=[{"above": 5, "input": "3"}])
        self.assertEqual((filled["batch"], filled["tiers"]), ({"input": "1", "with_cache": None}, [{"above": 5, "input": "3"}]))
        signed = connections.snapshot(self.ref)
        for bad in ({"batch": {"input": "一块"}}, {"batch": {"with_cache": True}}, {"tiers": [{"above": 0, "input": "1"}]}):
            with self.subTest(bad), self.assertRaises(workbench.Refused):
                self.price(**bad)
        self.assertEqual(connections.rates(self.ref), filled)
        self.price(batch={"input": "1.5", "with_cache": None}, tiers=filled["tiers"])
        self.assertEqual([x["field"] for x in connections.changes(signed, connections.snapshot(self.ref))], ["batch.input"])
        cleared = self.price(batch=None, tiers=None)
        self.assertEqual(("batch" in cleared, "tiers" in cleared), (False, False))


class TestUpdateFile(Home):
    def test_seen_first_then_confirmed_and_the_readers_own_stay(self) -> None:
        ref = self.connect("openai", 9, "m", key=False) + "/m"
        connections.save("假服务", "openai", "http://127.0.0.1:9/v1", [{"name": "m", "batch": {"can": True, "keep_days": 7}}],
                         id=connections.split_ref(ref)[0])
        path = self.root / "资料.json"
        path.write_text(json.dumps({"format": 2, "source": "价目页", "checked": "2026-12-27",
                                    "models": [{"ref": ref, "batch": {"keep_days": 30}, "context_tokens": 1000}]}), encoding="utf-8")
        before = (connections.home() / connections.FILE).read_bytes()
        self.assertIn("资料文件已读取", self.point(path, action="pick_update"))
        seen = self.desk.ask({"what": "connections"})["update"]
        self.assertEqual((len(seen["rows"]), len(seen["kept"]), seen["mine"]), (1, 1, False))
        self.assertIn("留存天数 7", seen["kept"][0])
        self.assertEqual((connections.home() / connections.FILE).read_bytes(), before)
        with self.assertRaisesRegex(workbench.Refused, "变了"):
            self.desk.do({"action": "apply_update", "token": "000000000000"})
        self.assertEqual(self.desk.do({"action": "apply_update", "token": seen["token"]}), {"changed": 1, "kept": 1})
        note = connections.snapshot(ref)
        self.assertEqual((note["context_tokens"], note["batch"]["keep_days"]), (1000, 7))
        self.assertIsNone(self.desk.ask({"what": "connections"})["update"])

    def test_a_bad_file_changes_nothing_and_can_be_dropped(self) -> None:
        path = self.root / "坏.json"
        path.write_text("{半截", encoding="utf-8")
        self.assertIn("没有改动", self.point(path, action="pick_update"))
        self.assertIsNone(self.desk.ask({"what": "connections"})["update"])
        path.write_text(json.dumps({"format": 2, "source": "x", "checked": "2026-12-27"}), encoding="utf-8")
        self.point(path, action="pick_update")
        self.desk.do({"action": "drop_update"})
        self.assertIsNone(self.desk.ask({"what": "connections"})["update"])


if __name__ == "__main__":
    unittest.main()
