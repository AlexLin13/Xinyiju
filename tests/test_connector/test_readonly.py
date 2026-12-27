"""只读请求：真走标准库的收发，对面是本机回环上的假服务。服务实收几件、收到什么由假服务自己记。"""

from __future__ import annotations

import socket
import threading
import unittest
from typing import Any

from xinyiju import readonly
from xinyiju.credentials import Secret

KEY = "sk" + "-" + "sentinelNOTREAL0123456789abcdef"  # 虚构的


def reply(body: bytes, status: str = "200 OK", *more: str, declared: Any = None) -> bytes:
    head = [f"HTTP/1.1 {status}", f"Content-Length: {len(body) if declared is None else declared}", *more]
    return "\r\n".join(head).encode() + b"\r\n\r\n" + body


class Server:
    """收齐请求头就记下，再照 act 做：字节原样吐出后关线；函数自己拿着线做。"""

    def __init__(self, case: unittest.TestCase, act: Any) -> None:
        self.act, self.got = act, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}/v1"
        case.addCleanup(self.sock.close)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                if not (piece := conn.recv(65536)):
                    return
                data += piece
            self.got.append(data)
            self.act(conn) if callable(self.act) else conn.sendall(self.act)


class Reading(unittest.TestCase):
    def ask(self, act: Any, path: str = "/v1/models", protocol: str = "openai", **more: Any) -> readonly.Answer:
        self.server = Server(self, act)
        return readonly.get({"protocol": protocol, "base": self.server.base}, Secret(KEY), path, **more)

    def test_a_reply_comes_back_and_the_key_is_only_in_a_header(self) -> None:
        for protocol, header in (("openai", b"Authorization: Bearer "), ("anthropic", b"x-api-key: "), ("gemini", b"x-goog-api-key: ")):
            with self.subTest(protocol):
                got = self.ask(reply(b'{"data":[]}', "200 OK", "Request-Id: r1"), "/v1/models?limit=5", protocol)
                self.assertEqual((got.status, got.body, got.whole, got.kind, got.headers["request-id"]), (200, b'{"data":[]}', True, "", "r1"))
                (sent,) = self.server.got
                line, _, head = sent.partition(b"\r\n")
                self.assertEqual(line, b"GET /v1/models?limit=5 HTTP/1.1")
                self.assertIn(header + KEY.encode(), head)
                self.assertEqual(sent.count(KEY.encode()), 1)
                self.assertNotIn(b"content-length", head.lower())

    def test_refusals_busy_and_redirects_are_told_as_they_are(self) -> None:
        elsewhere = Server(self, reply(b"{}"))
        for status, more in (("401 Unauthorized", ()), ("429 Too Many Requests", ("Retry-After: 3",)), ("529 Overloaded", ()),
                             ("302 Found", (f"Location: {elsewhere.base}/models",))):
            with self.subTest(status):
                got = self.ask(reply(b"{}", status, *more))
                self.assertEqual((got.status, got.body, len(self.server.got)), (int(status[:3]), b"{}", 1))
        self.assertEqual(elsewhere.got, [])

    def test_not_json_is_handed_over_untouched(self) -> None:
        self.assertEqual(self.ask(reply(b"<html>hi</html>")).body, b"<html>hi</html>")

    def test_an_echoed_key_is_wiped(self) -> None:
        got = self.ask(reply(f'{{"error":"{KEY}"}}'.encode(), "401 Unauthorized", f"X-Echo: {KEY}"))
        self.assertNotIn(KEY, got.body.decode() + repr(got))

    def test_nobody_listening(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        got = readonly.get({"protocol": "openai", "base": f"http://127.0.0.1:{port}/v1"}, Secret(KEY), "/v1/models")
        self.assertIsNone(got.status)
        self.assertIn(got.kind, ("refused", "timeout"))
        self.assertTrue(got.words)
        self.assertNotIn(KEY, repr(got))

    def test_waiting_too_long(self) -> None:
        done = threading.Event()
        self.addCleanup(done.set)
        got = self.ask(lambda conn: done.wait(10), seconds=0.5)
        self.assertEqual((got.status, got.kind), (None, "timeout"))

    def test_short_or_unreadable_lengths(self) -> None:
        for raw, kind in ((reply(b"{}", declared=9), "truncated"), (reply(b"{}", declared="two"), "odd_length"),
                          (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n", "truncated"), (b"", "no_reply")):
            with self.subTest(kind):
                got = self.ask(raw)
                self.assertEqual((got.status, got.body, got.kind), (None, b"", kind))

    def test_the_caller_sets_the_size_limit(self) -> None:
        for raw in (reply(b"x" * 11), b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 11):
            with self.subTest(raw[:40]):
                got = self.ask(raw, max_bytes=10)
                self.assertEqual((got.status, got.kind), (None, "too_long"))
        self.assertEqual(self.ask(reply(b"x" * 10), max_bytes=10).status, 200)

    def test_chunked_is_whole_and_closing_alone_is_not(self) -> None:
        chunked = self.ask(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
        bare = self.ask(b"HTTP/1.1 200 OK\r\n\r\n{}")
        self.assertEqual((chunked.body, chunked.whole, bare.body, bare.whole), (b"{}", True, b"{}", False))

    def test_a_path_cannot_leave_the_host_or_carry_the_key(self) -> None:
        server = Server(self, reply(b"{}"))
        fact = {"protocol": "openai", "base": server.base}
        for bad in ("https://other.example.invalid/v1", "//other.example.invalid/v1", "models", "/a b", "/a\r\nX: 1", "/a#b", f"/a?key={KEY}"):
            with self.subTest(bad), self.assertRaises(ValueError) as caught:
                readonly.get(fact, Secret(KEY), bad)
            self.assertNotIn(KEY, str(caught.exception))
        self.assertEqual(server.got, [])


if __name__ == "__main__":
    unittest.main()
