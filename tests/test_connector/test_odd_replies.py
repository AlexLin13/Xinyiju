"""对方交回怪东西：大得离谱的用量、换了写法抄回来的钥匙、写坏了或者断在半路的拒绝。全用假钥匙、假传输和本机回环。

预期手写：回件里的数和字都是手填的，占额照实收的请求字节手算。
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from tests import api_wires as w
from tests.test_connector import test_transport as t  # 只借假服务和真收发那一段，不引入用例类
from tests.test_dispatch.test_token_gate import GOOD, OPENAI, Ledger, on_the_wire
from xinyiju import api_connector, connections
from xinyiju import api_protocols as protocols
from xinyiju.connector import ConnectorResponse
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

HUGE = "1" + "0" * 30
KEY = "fk/" + "Ab9-0123456789" + "/xyz"  # 虚构的；带斜杠，JSON 里就有好几种写法


class TooBigToBeTrue(Ledger):
    def test_every_protocol_every_part_and_the_sum(self) -> None:
        """每一份都写得前后对得上，只是大得不像真的：译文照收，用量当作不可信。"""
        cases = {
            "anthropic": ('{"input_tokens":N,"output_tokens":5}', '{"input_tokens":5,"output_tokens":N}',
                          '{"input_tokens":5,"cache_read_input_tokens":N,"output_tokens":5}',
                          '{"input_tokens":5,"cache_creation_input_tokens":N,"output_tokens":5}',
                          '{"input_tokens":300000000000,"cache_read_input_tokens":300000000000,"cache_creation_input_tokens":300000000000,"output_tokens":300000000000}'),
            "openai": ('{"prompt_tokens":N,"completion_tokens":5}', '{"prompt_tokens":5,"completion_tokens":N}',
                       '{"prompt_tokens":600000000000,"completion_tokens":600000000000,"total_tokens":1200000000000}',
                       '{"prompt_tokens":1000000000000,"completion_tokens":1}'),
            "deepseek": ('{"prompt_tokens":N,"prompt_cache_hit_tokens":N,"prompt_cache_miss_tokens":0,"completion_tokens":5}',),
            "other": ('{"prompt_tokens":5,"completion_tokens":N,"completion_tokens_details":{"reasoning_tokens":N}}',),
            "gemini": ('{"promptTokenCount":5,"candidatesTokenCount":N,"totalTokenCount":M}', '{"promptTokenCount":N,"candidatesTokenCount":5,"totalTokenCount":M}',
                       '{"promptTokenCount":600000000000,"candidatesTokenCount":300000000000,"thoughtsTokenCount":300000000000,"totalTokenCount":1200000000000}'),
        }
        for which, rows in cases.items():
            for used in rows:
                with self.subTest(which, used=used):
                    got = protocols.decode(w.fact(which), w.REPLY[which]("译文", usage=used.replace("N", HUGE).replace("M", HUGE[:-1] + "5")))
                    self.assertEqual((got.problem, got.text, got.counts), (None, "译文", None))
                    self.assertTrue(got.why)
        fits = protocols.decode(w.fact("openai"), w.openai("译文", usage='{"prompt_tokens":999999999995,"completion_tokens":5}'))
        self.assertEqual((fits.counts["input"], fits.counts["output"]), (999_999_999_995, 5))  # 正好到顶的照认

    def test_the_book_takes_the_words_and_goes_on(self) -> None:
        store = self.book()
        wire = w.ApiWire(w.openai(GOOD, usage='{"prompt_tokens":%s,"completion_tokens":5}' % HUGE), w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        BookRunner(disp).run_until_idle()
        need = on_the_wire(wire.sent[0])
        self.assertEqual((disp.get_work_order("tl_1")["status"], len(store.list_adopted_artifacts(artifact_kind="translation"))), ("completed", 2))
        self.assertEqual(self.attempts(store), [(OPENAI, "settled", need, need, 1, False)])  # 照占额最高的暂记
        disp.close()
        store.close()
        again = BookStore.open_book(self.root / "书")
        self.addCleanup(again.close)
        disp = self.dispatcher(again, wire)
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(again)), (1, (need, 0, 0)))
        self.order(disp, "tl_2")
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(again)), (2, (need + 150, 0, 0)))


    def test_a_number_an_older_version_already_kept_does_not_lock_the_book(self) -> None:
        """先前版本把荒唐数原样存进了书里、还没结账：接手以后译文照收，照占额最高的暂记。"""
        store = self.book()
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed = disp.claim_next_attempt()
        disp.persist_raw_response(ConnectorResponse(claimed.attempt_id, "ok", raw_text=GOOD, actual_cost_micros=int(HUGE)))
        BookRunner(disp).run_until_idle()
        ((_, state, reserved, actual, guessed, _),) = self.attempts(store)
        self.assertEqual((disp.get_work_order("tl_1")["status"], state, actual, guessed), ("completed", "settled", reserved, 1))


class TheKeyComesBack(Ledger):
    SPELLED = {"原样": KEY, "斜杠转义": KEY.replace("/", "\\/"), "斜杠写成编码": KEY.replace("/", "\\u002f"),
               "整把写成编码": "".join(f"\\u{ord(c):04X}" for c in KEY), "叠了两层": KEY.replace("/", "\\\\/")}

    def back(self, name: str, reply: bytes, spelled: str) -> tuple[BookStore, str]:
        """回件里写着 @@ 的地方换成钥匙的这一种写法，走一趟派工和账。交回书和库里记下的全部字。"""
        self.keys[("openai", connections.OFFICIAL["openai"]["base"])] = KEY
        store = self.book(name)
        disp = self.dispatcher(store, w.ApiWire(reply.replace(b"@@", spelled.encode())))
        self.order(disp)
        self.one(disp)
        rows = [dict(r) for table in ("send_attempts", "order_events", "work_orders") for r in store.conn.execute(f"SELECT * FROM {table}")]
        return store, json.dumps(rows, ensure_ascii=False)

    def clean(self, folder: Any) -> None:
        """书库文件和它的日志里都找不到钥匙，换了写法的也找不到。"""
        self.assertTrue((folder / BookStore.DB_FILENAME).is_file())
        for name in (BookStore.DB_FILENAME, BookStore.DB_FILENAME + "-wal"):
            data = path.read_bytes() if (path := folder / name).is_file() else b""
            for shape in (KEY, KEY.replace("/", "\\/"), KEY.replace("/", "\\\\/")):
                self.assertNotIn(shape.encode(), data, name)

    def test_in_the_words(self) -> None:
        reply = w.openai(GOOD.replace("第一段。", "钥匙是 @@，完。"))
        for name, spelled in self.SPELLED.items():
            with self.subTest(name):
                store, told = self.back(f"正文{name}", reply, spelled)
                self.assertNotIn(KEY, told)
                self.assertEqual([store.get_adopted_artifact(u, artifact_kind="translation").content["translation"] for u in ("U0001", "U0002")],
                                 ["钥匙是 [key]，完。", "第二段。"])
                self.clean(self.root / f"正文{name}")

    def test_in_the_usage_the_number_and_the_model(self) -> None:
        for name, spelled in self.SPELLED.items():
            if name == "叠了两层":
                continue
            with self.subTest(name):
                used = '{"prompt_tokens":100,"completion_tokens":50,"note":"@@","@@":3}'
                store, told = self.back(f"用量{name}", w.openai(GOOD, usage=used).replace(b"chatcmpl-9x", b"req-@@"), spelled)
                self.assertNotIn(KEY, told)
                self.assertEqual(self.money(store), (150, 0, 0))  # 认得的几项照记
                self.assertIsNone(store.conn.execute("SELECT provider_request_id FROM send_attempts").fetchone()[0])
                self.clean(self.root / f"用量{name}")
                store, told = self.back(f"型号{name}", w.openai(GOOD, model="@@"), spelled)
                self.assertNotIn(KEY, told)
                self.assertEqual(store.conn.execute("SELECT accounting_state FROM send_attempts").fetchone()[0], "uncertain_charged")
                self.clean(self.root / f"型号{name}")

    def test_ordinary_words_are_left_alone(self) -> None:
        """像、但不是整把钥匙的，一个字不动。"""
        plain = json.dumps({"translation": "路径 a/b，写成 a\\/b 或 \\u002f，再加 x\\y；fk/Ab9- 只有半把，0123456789/xyz 是另半把"}, ensure_ascii=False)
        said = ConnectorResponse("a", "ok", raw_text=plain, usage={"input": 3, "原始": {"tier": "a/b", "list": [1, "x"]}, "费率": None}, actual_cost_micros=3,
                                 provider_request_id="req_1")
        self.assertEqual(api_connector._without(said, api_connector._spelled(KEY)), said)


class ARefusalCutShort(Ledger):
    def test_no_length_and_half_a_json_is_not_a_plain_no(self) -> None:
        """像 JSON 却读不懂的拒绝，收没收齐都照占着；读得懂的、空的、普通网页的照放。"""
        kept, freed = ("uncertain_charged", "uncertain"), ("released", "pending")
        half, odd = b'{"error":{"message":"bad', b"{error: bad}"

        def full(status: int, body: bytes) -> bytes:
            return b"HTTP/1.1 %d No\r\nContent-Length: %d\r\n\r\n" % (status, len(body)) + body

        for name, raw, want in (
                ("没说长度，断在半路", b"HTTP/1.1 400 Bad\r\n\r\n" + half, kept),
                ("没说长度，数组断在半路", b"HTTP/1.1 403 No\r\n\r\n[" + half, kept),
                ("没说长度，整份", b'HTTP/1.1 400 Bad\r\n\r\n{"error":{"message":"bad field"}}', freed),
                ("没说长度，钥匙不对", b'HTTP/1.1 401 No\r\n\r\n{"error":{"message":"bad key"}}', freed),
                ("没说长度，网页", b"HTTP/1.1 403 No\r\n\r\n<html><body>Forbidden", freed),
                ("没说长度，空的", b"HTTP/1.1 404 No\r\n\r\n", freed),
                ("说了长度也收齐了，本来就写坏", b"HTTP/1.1 400 Bad\r\nContent-Length: 12\r\n\r\n" + odd, kept),
                ("分块收齐了，本来就写坏", b"HTTP/1.1 400 Bad\r\nTransfer-Encoding: chunked\r\n\r\nc\r\n" + odd + b"\r\n0\r\n\r\n", kept),
                ("收齐了，坏的里头写着用量", full(400, b'{"usage":{"input_tokens":9000},,}'), kept),
                ("收齐了，钥匙不对的话少了一半", full(401, b' \r\n{"error":{"message":"bad key"'), kept),
                ("收齐了，一串里有两样", full(400, b'[{"usage":{"input_tokens":9000}},{"error":{}}]'), kept),
                ("收齐了，读得懂的拒绝", full(400, b'{"error":{"message":"bad field"}}'), freed),
                ("收齐了，外头套一层的拒绝", full(400, b'[{"error":{"message":"bad field"}}]'), freed),
                ("收齐了，读得懂的钥匙不对", full(401, b'{"error":{"message":"bad key"}}'), freed),
                ("收齐了，网页", full(403, b"<html><body>Forbidden</body></html>"), freed),
                ("收齐了，一句平常话", full(404, b"not found"), freed),
                ("收齐了，空的", full(401, b""), freed),
                ("限流，照旧说不清", b"HTTP/1.1 429 Slow\r\n\r\n{}", kept)):
            with self.subTest(name):
                server = t.Server(self, raw)
                store = self.book(name)
                disp = self.dispatcher(store, t.Wire(server.port))
                self.order(disp)
                self.one(disp)
                found = tuple(store.conn.execute("SELECT a.accounting_state, o.status FROM send_attempts a JOIN work_orders o USING (order_id)").fetchone())
                self.assertEqual((server.got, found), (1, want))
                reserved = store.conn.execute("SELECT reserved_max_cost_micros FROM send_attempts").fetchone()[0]
                self.assertEqual(self.money(store), (0, 0, reserved if want == kept else 0))


if __name__ == "__main__":
    unittest.main()
