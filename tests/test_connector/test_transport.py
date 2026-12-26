"""传输收没收齐、断在哪一步、账怎样记。真走标准库的收发，对面是本机回环上的假服务；等得久的用虚拟时钟，不真等。

服务实收几件由假服务自己数，不读书库的账。
"""

from __future__ import annotations

import http.client
import io
import json
import socket
import struct
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.test_dispatch.test_token_gate import GOOD, Ledger, on_the_wire
from xinyiju import api_pace, deepseek
from xinyiju.api_connector import ApiLink
from xinyiju.resume import BookRunner

OK_200 = b"HTTP/1.1 200 OK\r\n"
SENTINEL = "哨兵原文 SENTINEL"


def sized(body: bytes, declared: Any = None, *more: bytes) -> bytes:
    return OK_200 + b"Content-Length: %s\r\n" % str(len(body) if declared is None else declared).encode() + b"".join(more) + b"\r\n" + body


def chunked(body: bytes, tail: bytes = b"0\r\n\r\n") -> bytes:
    return OK_200 + b"Transfer-Encoding: chunked\r\n\r\n" + b"%x\r\n%s\r\n" % (len(body), body) + tail


class Server:
    """收齐一件请求就记一笔，再照 act 做：字节原样吐出后关线；函数自己拿着线做。"""

    def __init__(self, case: unittest.TestCase, act: Any) -> None:
        self.act, self.got = act, 0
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
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(65536)
            head, _, body = data.partition(b"\r\n\r\n")
            size = next(int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length"))
            while len(body) < size:
                body += conn.recv(65536)
            self.got += 1
            self.act(conn) if callable(self.act) else conn.sendall(self.act)


class Wire:
    """产品真用的 ApiLink，只把地址换成本机假服务。"""

    def __init__(self, port: int) -> None:
        self.port = port

    def open(self, fact: dict[str, Any]) -> ApiLink:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.connect()
        return ApiLink(connection)


def reset(conn: socket.socket) -> None:
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))


class Whole(unittest.TestCase):
    """只看传输这一层：收齐才交回。"""

    def read(self, raw: Any) -> Any:
        self.link = Wire(Server(self, raw).port).open({})
        self.link.begin("/x", {"Content-Length": "0", "Connection": "close"})
        try:
            return self.link.read(5)
        finally:
            self.link.close()

    def test_nine_promised_two_came(self) -> None:
        self.assertEqual(json.loads(b"{}"), {})  # 收到的那两个字节自己是能解析的
        with self.assertRaises(deepseek.CutShort):
            self.read(sized(b"{}", 9))
        self.assertEqual(self.link.seen, {"status": 200, "declared": 9, "received": 2})

    def test_whole_ones_come_back(self) -> None:
        for name, raw in (("等长就关", sized(b"{}")), ("说了两遍一样的", sized(b"{}", None, b"Content-Length: 2\r\n")), ("一行里写两遍", sized(b"{}", "2, 2")),
                          ("没说长度，关线为完", OK_200 + b"\r\n{}"), ("分块完整", chunked(b"{}")), ("分块只差最后那个空行", chunked(b"{}", b"0\r\n")),
                          ("分块送的不看长度", OK_200 + b"Content-Length: 9\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")):
            with self.subTest(name):
                self.assertEqual(self.read(raw), (200, b"{}"))

    def test_what_cannot_be_checked_or_is_not_all_there(self) -> None:
        for name, raw, sort in (("分块没有收尾", chunked(b"{}", b""), http.client.IncompleteRead),
                                ("一块送到一半", OK_200 + b"Transfer-Encoding: chunked\r\n\r\n9\r\n{}", http.client.IncompleteRead),
                                ("两个长度打架", sized(b"{}", 2, b"Content-Length: 9\r\n"), deepseek.OddLength),
                                ("一行里打架", sized(b"{}", "2, 9"), deepseek.OddLength),
                                *((f"长度写成 {x}", sized(b"{}", x), deepseek.OddLength) for x in ("abc", "-2", "+2", "2.0", "0x2", "", "9" * 30))):
            with self.subTest(name), self.assertRaises(sort):
                self.read(raw)

    def test_the_most_it_will_take(self) -> None:
        with mock.patch.object(deepseek, "MAX_REPLY_BYTES", 1000):
            for wrap in (sized, chunked, lambda b: OK_200 + b"\r\n" + b):
                self.assertEqual(len(self.read(wrap(b"x" * 1000))[1]), 1000)
                with self.assertRaises(deepseek.TooLong):
                    self.read(wrap(b"x" * 1001))

    def test_kinds_come_from_a_fixed_list(self) -> None:
        for exc, kind in ((TimeoutError(SENTINEL), "timeout"), (http.client.RemoteDisconnected(SENTINEL), "no_reply"), (ConnectionResetError(SENTINEL), "reset"),
                          (BrokenPipeError(SENTINEL), "aborted"), (socket.gaierror(1, SENTINEL), "name"), (OSError(SENTINEL), "network"), (ValueError(SENTINEL), "other")):
            self.assertEqual(deepseek.kind_of(exc), kind)
            self.assertIn(kind, deepseek.KINDS)


class Slow(io.RawIOBase):
    """每读一次先过掉 wait 秒虚拟时间；超过当时设的时限就报超时。"""

    def __init__(self, sock: Any, steps: list[tuple[float, bytes]]) -> None:
        self.sock, self.steps = sock, steps

    def readable(self) -> bool:
        return True

    def readinto(self, into: Any) -> int:
        if not self.steps:
            return 0
        wait, data = self.steps.pop(0)
        if wait > self.sock.limit:
            self.sock.clock.now += self.sock.limit
            raise TimeoutError(SENTINEL)
        self.sock.clock.now += wait
        into[:len(data)] = data
        return len(data)


class SlowWire:
    """虚拟时钟上的一条线：回话用标准库的 HTTPResponse 真解析，写坏在哪里照 fail。"""

    def __init__(self, clock: Any, *steps: tuple[float, bytes], fail: tuple[str, Exception] | None = None) -> None:
        self.clock, self.steps, self.fail, self.got, self.limits = clock, list(steps), fail, 0, []

    def open(self, fact: dict[str, Any]) -> ApiLink:
        if self.fail and self.fail[0] == "connect":
            raise self.fail[1]
        wire, sock = self, SimpleNamespace(clock=self.clock, limit=0.0)
        sock.settimeout = lambda s: (setattr(sock, "limit", s), wire.limits.append(s))
        sock.makefile = lambda mode: io.BufferedReader(Slow(sock, wire.steps))

        class Connection:
            def __init__(self) -> None:
                self.sock = sock

            putrequest = putheader = lambda self, *a: None

            def endheaders(self) -> None:
                if wire.fail and wire.fail[0] == "begin":
                    raise wire.fail[1]

            def send(self, body: bytes) -> None:
                wire.got += 1  # 头到了，正文到了多少说不清：对面算收到过
                if wire.fail and wire.fail[0] == "write":
                    raise wire.fail[1]

            def getresponse(self) -> http.client.HTTPResponse:
                reply = http.client.HTTPResponse(sock, method="POST")
                reply.begin()
                return reply

            def close(self) -> None:
                pass

        return ApiLink(Connection())


class ThroughTheBook(Ledger):
    """连着派工和账一起看。"""

    def setUp(self) -> None:
        super().setUp()
        self.clock = SimpleNamespace(now=1000.0)

    def go(self, wire: Any, name: str = "书", times: int = 1) -> tuple[Any, Any]:
        store = self.book(name)
        disp = self.dispatcher(store, wire)
        for n in range(times):
            self.order(disp, f"tl_{n}")
        self.one(disp)
        return store, disp

    def slow(self, *steps: tuple[float, bytes], fail: Any = None, name: str = "书") -> tuple[SlowWire, Any, Any]:
        wire = SlowWire(self.clock, *steps, fail=fail)
        with mock.patch.object(deepseek, "time", SimpleNamespace(monotonic=lambda: self.clock.now)):
            return wire, *self.go(wire, name)

    def facts(self, store: Any) -> dict[str, Any]:
        (row,) = store.conn.execute("SELECT detail_json FROM order_events WHERE event_type = ?", (api_pace.WIRE,)).fetchall()
        return json.loads(row[0])

    def state(self, store: Any) -> tuple[str, str]:
        return tuple(store.conn.execute("SELECT a.accounting_state, o.status FROM send_attempts a JOIN work_orders o USING (order_id)").fetchone())

    def test_a_good_reply_one_byte_short_is_not_taken(self) -> None:
        good = w.openai(GOOD)
        for name, raw, state, kind in (("短一字节", sized(good, len(good) + 1), ("uncertain_charged", "uncertain"), "truncated"),
                                       ("等长", sized(good), ("settled", "completed"), "ok"),
                                       ("半份拒绝", b"HTTP/1.1 400 Bad\r\nContent-Length: 90\r\n\r\n{\"error\":", ("uncertain_charged", "uncertain"), "truncated"),
                                       ("整份拒绝", b"HTTP/1.1 400 Bad\r\nContent-Length: 12\r\n\r\n{\"error\":{}}", ("released", "pending"), "http_error")):
            with self.subTest(name):
                server = Server(self, raw)
                store, _ = self.go(Wire(server.port), name)
                self.assertEqual((server.got, self.state(store), self.facts(store)["kind"]), (1, state, kind))
                self.assertEqual(len(store.list_adopted_artifacts(artifact_kind="translation")), 2 if kind == "ok" else 0)

    def test_each_way_it_can_break(self) -> None:
        good = w.openai(GOOD)
        head = OK_200 + b"Content-Length: %d\r\n\r\n" % len(good)
        need = self.price()
        kept, freed = (0, 0, need), (0, 0, 0)
        for name, fail, steps, got, money, stage, kind, received in (
                ("没连上", ("connect", ConnectionRefusedError(SENTINEL)), (), 0, freed, "connect", "refused", None),
                ("写头就断，未发可证", ("begin", ConnectionResetError(SENTINEL)), (), 0, freed, "begin", "reset", None),
                ("正文写到一半断，可能送达", ("write", ConnectionResetError(SENTINEL)), ((0, b""),), 1, kept, "write", "reset", None),
                ("等头超时", None, ((10_000, head),), 1, kept, "head", "timeout", None),
                ("正文停顿", None, ((1, head + good[:40]), (121, good[40:])), 1, kept, "body", "timeout", 40)):
            with self.subTest(name):
                wire, store, _ = self.slow(*steps, fail=fail, name=name)
                facts = self.facts(store)
                self.assertEqual((wire.got, self.money(store)), (got, money))
                self.assertEqual((facts["stage"], facts["kind"], facts.get("received")), (stage, kind, received))
                self.assertIsNone(facts["service_id"])
        for name, act, stage, kind in (("重置", lambda c: (c.sendall(head + good[:40]), threading.Event().wait(0.2), reset(c)), "body", "reset"),
                                       ("截断", head + good[:40], "body", "truncated"), ("没有回话", b"", "head", "no_reply"),
                                       ("超限", head + good, "body", "too_long")):
            with self.subTest(name), mock.patch.object(deepseek, "MAX_REPLY_BYTES", 100 if name == "超限" else 1 << 24):
                server = Server(self, act)
                store, _ = self.go(Wire(server.port), name)
                facts = self.facts(store)
                self.assertEqual((server.got, self.money(store), facts["stage"], facts["kind"]), (1, kept, stage, kind))

    def test_a_reply_after_a_broken_write_is_still_read(self) -> None:
        good, broken = w.openai(GOOD), ("write", BrokenPipeError(SENTINEL))
        other = w.openai(GOOD, model="gpt-别的型号")
        for name, raw, money in (("完整又对得上", good, (150, 0, 0)), ("对不上", other, (0, 0, self.price()))):
            with self.subTest(name):
                wire, store, disp = self.slow((0, sized(raw)), fail=broken, name=name)
                self.assertEqual((wire.got, self.money(store), self.facts(store)["write_failed"]), (1, money, "aborted"))
                BookRunner(disp).run_until_idle()
                self.assertEqual(self.money(store), money)  # 只结一次

    def test_slow_but_within_the_limits_is_one_good_send(self) -> None:
        good = w.openai(GOOD)
        wire, store, _ = self.slow((200, OK_200 + b"Content-Length: %d\r\n\r\n" % len(good)), (90, good[:40]), (90, good[40:]))
        self.assertEqual((wire.got, self.money(store), self.facts(store)["elapsed_ms"]), (1, (150, 0, 0), 380_000))
        whole = deepseek.TOTAL_SECONDS + 16384 / deepseek.WRITE_SPEED
        self.assertEqual(wire.limits, [deepseek.WRITE_SECONDS, whole, *[deepseek.IDLE_SECONDS] * 2])  # 原来的几道时限一道没少

    def test_three_cut_off_together_are_three_records(self) -> None:
        gate = threading.Barrier(3)
        server = Server(self, lambda conn: gate.wait(10) and None)  # 三件都收齐了，才一起断
        store = self.book()
        disp = self.dispatcher(store, Wire(server.port))
        for n in range(3):
            self.order(disp, f"tl_{n}")
        claims = [disp.claim_next_attempt() for _ in range(3)]
        link = disp.connectors.get("api")
        link._gates[("openai", w.fact("openai")["base"])] = heard = api_pace.Gate()
        heard._heard = True  # 已经探过路，三件可以一起出去

        def send(claimed: Any) -> None:
            with disp.helper(link) as mine:
                mine.execute_claimed_attempt(claimed)

        threads = [threading.Thread(target=send, args=(c,)) for c in claims]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual((server.got, self.money(store)), (3, (0, 0, sum(c.reserved_max_cost_micros for c in claims))))
        rows = store.conn.execute("SELECT attempt_id, json_extract(detail_json, '$.kind') FROM order_events WHERE event_type = ?", (api_pace.WIRE,)).fetchall()
        self.assertEqual({r[0] for r in rows}, {c.attempt_id for c in claims})
        self.assertEqual({r[1] for r in rows}, {"no_reply"})

    def test_the_service_number_is_theirs_or_unknown(self) -> None:
        good = w.openai(GOOD)
        for name, header, want in (("标头里有", b"x-request-id: req_7f\r\n", ("req_7f", "header")), ("只有回件里有", b"", ("chatcmpl-9x", "reply")),
                                   ("夹着钥匙的不收", b"x-request-id: " + w.FAKE_KEY.encode() + b"\r\n", ("chatcmpl-9x", "reply"))):
            store, _ = self.go(Wire(Server(self, sized(good, None, header)).port), name)
            facts = self.facts(store)
            self.assertEqual((facts["service_id"], facts["service_id_from"]), want, name)
        store, _ = self.go(Wire(Server(self, sized(good, len(good) + 1, b"x-request-id: req_8a\r\n")).port), "截断也认得标头")
        self.assertEqual(self.facts(store)["service_id"], "req_8a")

    def test_nothing_private_is_written_down(self) -> None:
        body = w.openai(SENTINEL)
        for name, wire in (("回件看不懂", Wire(Server(self, sized(body, None, b"X-Secret: " + w.FAKE_KEY.encode() + b"\r\n")).port)),
                           ("截断", Wire(Server(self, sized(body, len(body) + 5)).port)),
                           ("写坏", SlowWire(self.clock, fail=("write", OSError(SENTINEL + w.FAKE_KEY))))):
            store, _ = self.go(wire, name)
            told = json.dumps([dict(r) for r in store.conn.execute("SELECT * FROM order_events")], ensure_ascii=False)
            detail = store.conn.execute("SELECT error_detail FROM send_attempts").fetchone()[0] or ""
            for secret in (w.FAKE_KEY, "SENTINEL", "First line.", "Authorization", "X-Secret"):
                self.assertNotIn(secret, told + detail, name)

    def test_an_error_raised_by_the_link_leaves_only_its_kind(self) -> None:
        store = self.book()
        disp = self.dispatcher(store, w.ApiWire())
        self.order(disp)
        with mock.patch.object(type(disp.connectors.get("api")), "send_guarded", side_effect=RuntimeError(SENTINEL)):
            self.one(disp)
        detail = store.conn.execute("SELECT error_detail FROM send_attempts").fetchone()[0]
        self.assertIn("RuntimeError", detail)
        self.assertNotIn("SENTINEL", detail)

    def test_what_is_reserved_is_counted_from_the_wire(self) -> None:
        wire = w.ApiWire(TimeoutError(SENTINEL))
        store, _ = self.go(wire)
        self.assertEqual(self.money(store), (0, 0, on_the_wire(wire.sent[0])))


if __name__ == "__main__":
    unittest.main()
