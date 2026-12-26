"""DeepSeek 连接：发出去的是什么、回来的怎样分、钱怎样算。全用假钥匙和假传输，不联网。"""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import random
import ssl
import threading
import unittest
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.x_deepseek import FAKE_KEY, MONDAY_PEAK, SUNDAY, FakeWire, asked, connector, refusal, reply
from tests import old_link
from xinyiju import deepseek
from xinyiju.connector import CannotSend, ConnectorRequest
from xinyiju.page_images import encode_png_rgb
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit
from xinyiju.storage import BookStore


def request(process: str = "translate", units=None, step_no: int = 1, model: str = "deepseek-flash", **context) -> ConnectorRequest:
    return ConnectorRequest(
        attempt_id="att_内部单号_1", order_id="内部单号", connector_name="deepseek", model_name=model, process_name=process,
        attempt_reason="initial", units=units or [WorkUnit("U0001", {"source_text": "One line."})], step_no=step_no,
        format_instructions=PROCESS_REGISTRY.build_format_instructions(process, step_no=step_no), step_context=context,
        include_required_markers=False)


class WhatIsSent(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("ds_")
        self.addCleanup(rmtree_safe, self.root)
        self.store = BookStore.create_book(self.root / "本机书夹", book_id="b", title="t", selected_connector_name="deepseek",
                                           selected_model="deepseek-flash", budget_limit_micros=10_000_000)
        self.addCleanup(self.store.close)
        self.pngs = {}
        for n, (image_id, color) in enumerate((("page_img_p3", b"\x01\x02\x03"), ("page_img_p4", b"\x04\x05\x06"),
                                               ("rz_p3_a", b"\x07\x08\x09"), ("zoom_p3", b"\x0a\x0b\x0c"))):
            self.pngs[image_id] = encode_png_rgb(color * (n + 1), n + 1, 1)
            self.store.add_original(image_id, f"{image_id}.png", self.pngs[image_id])
        self.wire = FakeWire(answer=lambda _: reply())
        self.link = connector(self.wire)
        self.link.bind_book(self.store)

    def images(self) -> list[bytes]:
        content = self.wire.bodies[-1]["messages"][1]["content"]
        return [base64.b64decode(p["image_url"]["url"].split(",", 1)[1]) for p in content if p["type"] == "image_url"]

    def test_images_go_as_original_bytes_in_the_order_the_material_names_them(self) -> None:
        self.link.send(request("seam_observe", [WorkUnit("p3_p4")], next_page_image="page_img_p4", prev_page_image="page_img_p3"))
        self.assertEqual(self.images(), [self.pngs["page_img_p3"], self.pngs["page_img_p4"]])  # 前页在前，不看键名的字母次序
        content = self.wire.bodies[-1]["messages"][1]["content"]
        self.assertEqual([p.get("text", "图") for p in content][1:], ["图1＝第 3 页（p3）整页图", "图", "图2＝第 4 页（p4）整页图", "图"])
        self.assertEqual(asked(self.wire.bodies[-1])["materials"], {"prev_page_image": "图1", "next_page_image": "图2"})
        self.assertEqual({p["image_url"]["detail"] for p in content if p["type"] == "image_url"}, {"original"})
        self.assertTrue(all(p["image_url"]["url"].startswith("data:image/png;base64,") for p in content if p["type"] == "image_url"))

        self.link.send(request("reading_review", [WorkUnit("Q1", {"issue": "x"})], page_images=["page_img_p3", "page_img_p4"], is_last_page=False,
                               zoom_images=[{"page_id": "p3", "image": "rz_p3_a", "box": [0, 0, 1, 0.5]}, {"page_id": "p3", "image": "page_img_p3", "box": []}],
                               draft_segments=[], seams=[]))
        self.assertEqual(self.images(), [self.pngs[x] for x in ("page_img_p3", "page_img_p4", "rz_p3_a")])  # 点了两次的只发一张
        self.assertEqual(asked(self.wire.bodies[-1])["materials"]["zoom_images"][1]["image"], "图1")

    def test_second_look_step_shows_the_pages_again_and_hides_inner_records(self) -> None:
        self.link.send(request("proofread", [WorkUnit("p3")], 2, page_images=["page_img_p3"], is_last_page=True, draft_segments=[], skipped_blocks=[],
                               previous_steps=[{"step_no": 1, "attempt_id": "att_密", "payload": {"status": "已看完", "notes": ""}}]))
        self.assertEqual(self.images(), [self.pngs["page_img_p3"]])
        text = self.wire.sent[-1]["body"].decode()
        self.assertEqual(asked(self.wire.bodies[-1])["materials"]["previous_steps"], [{"step_no": 1, "payload": {"status": "已看完", "notes": ""}}])
        for inner in ("att_", "内部单号", "本机书夹", "originals", "check_data", str(self.root.name)):
            self.assertNotIn(json.dumps(inner)[1:-1], text)

    def test_text_request_shape(self) -> None:
        unit = WorkUnit("U0001", {"source_text": "One “line”.\ud800"}, check_data={"答案": "绝密"})
        ask = request("translate", [unit], style="平实")
        ask = ConnectorRequest(**{**{f: getattr(ask, f) for f in ask.__dataclass_fields__}, "feedback": "缺了 U0001"})
        self.link.send(ask)
        body, sent = self.wire.bodies[-1], self.wire.sent[-1]
        self.assertEqual({k: body[k] for k in ("model", "thinking", "stream", "response_format", "max_tokens")}, {
            "model": "deepseek-flash", "thinking": {"type": "disabled"}, "stream": False, "response_format": {"type": "json_object"}, "max_tokens": 16384})
        self.assertNotIn("tools", body)
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertTrue(body["messages"][0]["content"].startswith(ask.format_instructions))
        self.assertIn("json", body["messages"][0]["content"].lower())
        self.assertIn("缺了 U0001", body["messages"][1]["content"])
        self.assertNotIn("绝密", body["messages"][1]["content"])
        self.assertEqual(sent["headers"]["Authorization"], "Bearer " + FAKE_KEY)
        self.assertNotIn(FAKE_KEY.encode(), sent["body"])

    def test_what_cannot_go_is_refused_before_anything_opens(self) -> None:
        big = "U" * 3_000_000
        self.store.add_original("page_img_p9", "p9.png", b"not an image")
        cases = {
            "不能看图": request("seam_observe", [WorkUnit("p3_p4")], model="deepseek-v4-pro", prev_page_image="page_img_p3", next_page_image="page_img_p4"),
            "多了约": request("translate", [WorkUnit("U1", {"source_text": big})]),
            "不认得型号": request(model="gpt"),
            "没有存在这本书里": request("transcribe", [WorkUnit("p8")], full_page="page_img_p8", expected_stamps=[]),
            "不是能发的图片格式": request("transcribe", [WorkUnit("p9")], full_page="page_img_p9", expected_stamps=[]),
        }
        for words, ask in cases.items():
            with self.subTest(words), self.assertRaisesRegex(CannotSend, words):
                self.link.bound(ask)
        with self.assertRaisesRegex(CannotSend, "没有钥匙"):
            connector(self.wire, key=None).bound(request())
        with self.assertRaisesRegex(CannotSend, "价表"):
            connector(self.wire, at=SUNDAY + 30 * 86400).bound(request())
        self.assertEqual(self.wire.opened, 0)

    def test_the_size_limit_counts_every_picture(self) -> None:
        noise = [encode_png_rgb(random.Random(n).randbytes(700 * 700 * 3), 700, 700) for n in (1, 2)]  # 压不动的，各约 1.4 兆
        for n, png in enumerate(noise, start=11):
            self.store.add_original(f"page_img_p{n}", f"p{n}.png", png)
        one = request("transcribe", [WorkUnit("p11")], full_page="page_img_p11", expected_stamps=[])
        two = request("seam_observe", [WorkUnit("p11_p12")], prev_page_image="page_img_p11", next_page_image="page_img_p12")
        with mock.patch.object(deepseek, "MAX_IMAGE_BYTES", 1024 * 1024), self.assertRaisesRegex(CannotSend, "第 11 页（p11）整页图.*没有缩图"):
            self.link.bound(one)
        with mock.patch.object(deepseek, "MAX_BODY_BYTES", 3 * 1024 * 1024):
            self.link.bound(one)  # 一张装得下
            with self.assertRaisesRegex(CannotSend, "图加起来有 3 兆"):
                self.link.bound(two)

    def test_the_bound_covers_every_byte_and_picture_at_the_dearest_price(self) -> None:
        ask = request("transcribe", [WorkUnit("p3")], full_page="page_img_p3", expected_stamps=[])
        bound = self.link.bound(ask)
        self.link.send(ask)
        body = self.wire.bodies[-1]
        texts = [body["messages"][0]["content"], *(p["text"] for p in body["messages"][1]["content"] if p["type"] == "text")]
        self.assertGreaterEqual(bound.input_tokens, sum(len(t.encode()) for t in texts) + 1024)
        self.assertEqual(bound.output_tokens, body["max_tokens"])
        self.assertEqual(bound.cost_micros, bound.input_tokens * 2 + bound.output_tokens * 8)  # 高峰、没命中：每 token 2 和 8 微元


class WhatComesBack(unittest.TestCase):
    def one(self, *script, at: float = SUNDAY, **over):
        self.wire = FakeWire(*script)
        self.link = connector(self.wire, at=at)
        return self.link.send(request(**over))

    def test_good_reply_and_money(self) -> None:
        got = self.one(reply("  {\"a\":1}\n", prompt=1000, hit=400, output=300), at=MONDAY_PEAK)
        self.assertEqual((got.status, got.raw_text, got.truncated, got.refused, got.provider_request_id), ("ok", "  {\"a\":1}\n", False, False, "ds-1"))
        self.assertEqual(got.actual_cost_micros, 16 + 1200 + 2400)
        self.assertEqual((got.usage["时段"], got.usage["怎么算的"]), ("高峰", "按用量推算，不是厂家实扣"))
        self.assertIn("2026-12-24", got.usage["价表"])
        self.assertEqual(self.one(reply(prompt=1000, hit=400, output=300)).actual_cost_micros, 8 + 600 + 1200)
        self.assertEqual(self.one(reply("", prompt=1, hit=1, output=0)).actual_cost_micros, 1)  # 无输出内容但有输入、不足一微元的进上去

    def test_crossing_into_peak_is_charged_at_the_dearer_price(self) -> None:
        times = iter([MONDAY_PEAK - 3601, MONDAY_PEAK - 3601, MONDAY_PEAK - 3500])
        wire = FakeWire(reply(prompt=100, output=100))
        link = old_link.DeepSeekConnector(key=connector(wire)._key, transport=wire, clock=lambda: next(times))
        self.assertEqual(link.send(request()).usage["时段"], "高峰")

    def test_missing_or_contradicting_usage_is_left_to_the_ledger(self) -> None:
        bad_usages = (
            None,
            {},
            {"prompt_tokens": 10},
            {"prompt_tokens": "10", "completion_tokens": 1},
            {"prompt_tokens": True, "completion_tokens": 1},
            {"prompt_tokens": -1, "completion_tokens": 1},
            {"prompt_tokens": 10, "completion_tokens": -1},
            {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 150},
            {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            {"prompt_tokens": 10, "completion_tokens": 0, "total_tokens": 10},
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99},
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": "15"},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": 6, "prompt_cache_miss_tokens": 6},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": -1},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": "2"},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_miss_tokens": 4},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_tokens_details": "bad"},
            {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}},
            {"prompt_tokens": 10, "completion_tokens": 1, "completion_tokens_details": {"reasoning_tokens": 5}},
        )
        for usage in bad_usages:
            with self.subTest(usage=usage):
                got = self.one(reply('{"ok":1}', usage=usage))
                self.assertEqual((got.status, got.actual_cost_micros), ("ok", None))
                self.assertIn("先按最高记", got.usage["怎么算的"])

    def test_how_it_ended(self) -> None:
        for finish, truncated, refused in (("length", True, False), ("insufficient_system_resource", True, False), ("aborted", True, False),
                                           ("content_filter", False, True)):
            with self.subTest(finish):
                got = self.one(reply("半截", finish=finish))
                self.assertEqual((got.status, got.truncated, got.refused, got.raw_text), ("ok", truncated, refused, "半截"))
        self.assertTrue(self.one(reply(choices=[{"index": 0, "finish_reason": "stop", "message": {"content": None, "refusal": "图1"}}])).refused)
        self.assertEqual(self.one(reply("   \n ")).raw_text.strip(), "")  # 全空白照样交上去，由收件判坏件

    def test_unreliable_replies_are_uncertain_and_quote_nothing(self) -> None:
        body = json.loads(reply("正文秘密"))
        cases = {
            "型号": reply(model="别家 模型"), "不是要的那一个，回的是 deepseek-v9": reply(model="deepseek-v9"), "请求号": reply(id=""),
            "样子不对": reply(choices=body["choices"] * 2), "怎么结束": reply(finish="tool_calls"),
            "没有交回东西": b"\n\n  \n", "看不懂": reply("正文秘密")[:-20], "断了线": TimeoutError(FAKE_KEY), "过了时限": http.client.IncompleteRead(b"x"),
            "状态 500": refusal(500), "状态 502": (502, b"<html>"), "状态 503": (503, b"<html>"),
            "503-空错误": (503, b'{"error":{}}'),
            "503-未证明": (503, b'{"error":{"type":"x","message":"busy"}}'),
            "503-过载仍已计费": refusal(503, message="Request completed and billed"),
            "503-本地化矛盾说明": refusal(503, message="La requête a été traitée et facturée."),
            "503-未证明的结构字段": (503, b'{"accepted":false,"error":{"type":"server_overloaded","message":"busy"}}'),
            "503-状态不明": (503, b'{"error":{"type":"server_overloaded","message":"upstream execution status unknown"}}'),
            "503-带choices矛盾": (503, b'{"error":{"type":"server_overloaded","message":"busy"},"choices":[{"message":{"content":"hi"}}]}'),
            "408-空正文": (408, b""),
            "408-未证明": (408, b'{"error":{"type":"timeout","message":"upstream timed out"}}'),
            "408-未证明的错误类型": refusal(408),
            "429-空正文": (429, b""),
            "429-空壳": (429, b'{"error":{}}'),
            "429-未证明的错误类型": refusal(429),
            "429-状态不明": (429, b'{"error":{"type":"rate_limit_error","message":"already accepted upstream"}}'),
            "402-矛盾": (402, b'{"error":{"type":"billing","message":"already charged"}}'),
        }
        for label, step in cases.items():
            with self.subTest(label):
                got = self.one(step)
                self.assertEqual((got.status, got.actual_cost_micros), ("no_response", None))
                if not any(label.startswith(p) for p in ("503-", "408-", "429-", "402-")):
                    self.assertIn(label, got.error_message)
                self.assertNotIn("正文秘密", got.error_message)
        self.assertEqual(self.link.query("a").state, "unknown")

    def test_plain_refusals_release_the_money(self) -> None:
        for status, state, words in ((400, "connector_unavailable", "写法"), (401, "connector_unavailable", "换一把钥匙"),
                                     (402, "connector_unavailable", "余额不够"), (413, "connector_unavailable", "太大"),
                                     (307, "connector_unavailable", "没有跟过去")):
            with self.subTest(status):
                got = self.one(refusal(status))
                self.assertEqual(got.status, state)
                self.assertIn(words, got.error_message)
                self.assertNotIn(FAKE_KEY, json.dumps(got.to_dict(), ensure_ascii=False))
        wire = FakeWire()
        for error, state in ((ConnectionRefusedError(), "not_accepted"), (TimeoutError(), "not_accepted"), (ssl.SSLCertVerificationError(), "connector_unavailable")):
            wire.fail_open = error
            self.assertEqual(connector(wire).send(request()).status, state)
        self.assertEqual(wire.sent, [])

    def test_usage_above_the_bound_is_paid_and_marked(self) -> None:
        """记号和回件一起进账；领活时照账停下，在 test_real_connection 里考。"""
        got = self.one(reply(prompt=100, output=20000))
        self.assertEqual((got.actual_cost_micros, got.usage[deepseek.BROKEN]), (100 + 80000, deepseek.BOUND_RULES))
        self.assertNotIn(deepseek.BROKEN, self.one(reply(prompt=100, output=16384)).usage)


class HowMuchRoom(unittest.TestCase):
    """回件留多少跟着这一件的大小走。期望照 2026-12-24 真书的回件手算：统筹每题约 77 个，通读每字约三分之一个。"""

    def sent(self, process: str, units=None, step_no: int = 1, **context) -> int:
        wire = FakeWire(reply())
        link, ask = connector(wire), request(process, units, step_no, **context)
        bound = link.bound(ask)
        link.send(ask)
        self.assertEqual(wire.bodies[0]["max_tokens"], bound.output_tokens)  # 占的和发的是同一个数
        self.assertGreaterEqual(bound.cost_micros, bound.output_tokens * 8)
        return bound.output_tokens

    def test_long_books_are_not_cut_in_half(self) -> None:
        topics = [{"candidate_id": f"K{n:04d}", "segment_id": "U0001", "quote": "灯"} for n in range(300)]
        self.assertGreater(self.sent("note_plan", [WorkUnit("book")], candidates=topics), 2 * 300 * 77)
        self.assertGreater(self.sent("note_plan", [WorkUnit("book")], 2, candidates=topics, looked_up=[]), 2 * 300 * 77)
        words = [{"segment_id": f"U{n:04d}", "translation": "字" * 200} for n in range(300)]  # 六万字
        self.assertGreater(self.sent("read_through", [WorkUnit("T01")], reading_segments=words), 2 * 20_000)
        many = [{"segment_id": f"U{n:04d}", "text": "A line."} for n in range(3000)]
        self.assertGreater(self.sent("overview", [WorkUnit("book")], draft_segments=many), 3000 * 15)
        self.assertGreater(self.sent("naming", [WorkUnit("book")], titles=many[:200], draft_segments=many), 200 * 40 + 5000)
        self.assertGreater(self.sent("name_merge", [WorkUnit(f"M{n}", {"source": "x"}) for n in range(200)]), 2 * 200 * 50)
        self.assertGreater(self.sent("translate", [WorkUnit("U1", {"source_text": "word " * 10_000})]), 2 * 13_000)

    def test_small_pieces_cost_no_more_than_before_and_the_model_has_a_top(self) -> None:
        before = {"translate": 16384, "overview": 16384, "naming": 16384, "name_merge": 16384, "read_through": 16384, "transcribe": 16384, "ripple_review": 16384,
                  "note_plan": 8192, "note_write": 8192, "guide": 8192, "note_audit": 8192, "copyedit": 8192, "seam_observe": 2048}
        for process, room in before.items():
            self.assertEqual(deepseek.max_tokens(process, load=deepseek.Load(units=5, items=20, text=2000)), room, process)
        self.assertEqual(deepseek.max_tokens("note_plan", load=deepseek.Load(items=100_000)), deepseek.MODELS["deepseek-flash"].limits.max_output_tokens)
        for process in PROCESS_REGISTRY.list_names():  # 照着量的字段都要真有，写错了名字就永远只按下限留
            room = deepseek.ROOMS.get(process, deepseek.Room(1))
            spec = PROCESS_REGISTRY.get(process)
            known = {f for s in spec.step_specs or () for f in s.allowed_context_fields} | {"", "units"}
            self.assertLessEqual({room.items, room.text}, known, process)

    def test_what_can_never_be_written_out_is_not_sent(self) -> None:
        """材料装得下，照件数算回件却写不完：发了只会截断两回、钱照付，所以发以前就说。"""
        few, many = ([{"candidate_id": f"K{n}"} for n in range(count)] for count in (4000, 9000))
        self.assertLess(deepseek.fit_tokens(json.dumps(many)) + deepseek.MAX_OUTPUT_TOKENS, 1_000_000)
        wire = FakeWire()
        connector(wire).bound(request("note_plan", [WorkUnit("book")], candidates=few))
        with self.assertRaisesRegex(CannotSend, "写不下.*钱照付"):
            connector(wire).bound(request("note_plan", [WorkUnit("book")], candidates=many))
        self.assertEqual(wire.opened, 0)

    def test_waiting_grows_with_the_reply(self) -> None:
        self.assertEqual(deepseek.total_seconds(0), deepseek.TOTAL_SECONDS)
        self.assertGreater(deepseek.total_seconds(60_000), deepseek.TOTAL_SECONDS + 600)


class OverARealSocket(unittest.TestCase):
    """真走一遍标准库的收发，只是对面是本机回环上的假服务。"""

    def serve(self, *chunks: bytes, status: int = 200, headers: dict | None = None, whole: bool = True) -> tuple[old_link.DeepSeekConnector, list]:
        got: list = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                got.append((self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                for name, value in {"Transfer-Encoding": "chunked", **(headers or {})}.items():
                    self.send_header(name, value)
                self.end_headers()
                for c in chunks:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(c), c))
                if whole:
                    self.wfile.write(b"0\r\n\r\n")
                self.close_connection = True

            def log_message(self, *_) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        class Plain(deepseek.Https):
            def _connection(self):
                return http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)

        return connector(Plain()), got

    def test_blank_lines_while_waiting_then_the_reply(self) -> None:
        good = reply({"segments": []})
        link, got = self.serve(b"\n", b"\n\n", good[:20], good[20:])
        self.assertEqual(link.send(request()).raw_text, '{"segments": []}')
        ((path, headers, body),) = got
        self.assertEqual((path, headers["Authorization"], json.loads(body)["model"]), ("/chat/completions", "Bearer " + FAKE_KEY, "deepseek-flash"))

    def test_cut_short_and_redirect(self) -> None:
        link, _ = self.serve(reply()[:30], whole=False)
        self.assertEqual(link.send(request()).status, "no_response")
        link, got = self.serve(status=302, headers={"Location": "/elsewhere"})
        self.assertEqual(link.send(request()).status, "connector_unavailable")
        self.assertEqual(len(got), 1)

    def test_the_real_line_checks_certificates_and_ignores_proxies(self) -> None:
        made = deepseek.Https()._connection()
        self.assertIsInstance(made, http.client.HTTPSConnection)
        self.assertEqual((made.host, made.port), (deepseek.HOST, 443))
        self.assertEqual((made._context.verify_mode, made._context.check_hostname, made._context.keylog_filename), (ssl.CERT_REQUIRED, True, None))
        self.assertIsNone(made._tunnel_host)


if __name__ == "__main__":
    unittest.main()
