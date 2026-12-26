"""新连接的四种写法：发送边界上的原始请求、手写回件怎样认、占额和实记怎样走账。全用假钥匙和假传输，不联网。"""

from __future__ import annotations

import base64
import http.client
import json
import random
import unittest
from unittest import mock

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import api_connector, connections
from xinyiju.config import FoundationConfig
from xinyiju.connector import CannotSend, ConnectorRegistry, ConnectorRequest, ConnectorResponse
from xinyiju.dispatch import BookDispatcher
from xinyiju.page_images import encode_png_rgb, png_dimensions
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

EVERY = ("anthropic", "openai", "gemini", "deepseek", "other")
PNG = encode_png_rgb(b"\x01\x02\x03" * 60, 60, 1)
FACTS = {w.ref(f): f for f in map(w.fact, EVERY)}
GOOD = {"segments": [{"segment_id": "U0001", "translation": "第一段。", "new_names": []}]}
GOOD_TEXT = json.dumps(GOOD, ensure_ascii=False)


def request(which: str, process: str = "translate", units=None, **context) -> ConnectorRequest:
    return ConnectorRequest(
        attempt_id="att_内部单号_1", order_id="内部单号", connector_name="api", model_name=w.ref(w.fact(which)),
        process_name=process, attempt_reason="initial", units=units or [WorkUnit("U0001", {"source_text": "One line."})],
        format_instructions=PROCESS_REGISTRY.build_format_instructions(process, step_no=1), step_context=context,
        include_required_markers=False)


def picture_request(which: str) -> ConnectorRequest:
    return request(which, "seam_observe", [WorkUnit("p3_p4")], prev_page_image="page_img_p3", next_page_image="page_img_p4")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = make_temp_dir("api_")
        cls.store = BookStore.create_book(cls.root / "书", book_id="b", title="t", selected_connector_name="api",
                                          selected_model=w.ref(w.fact("anthropic")), budget_limit_micros=10_000_000)
        for image_id in ("page_img_p3", "page_img_p4"):
            cls.store.add_original(image_id, f"{image_id}.png", PNG)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()
        rmtree_safe(cls.root)

    def link(self, wire: w.ApiWire, facts=FACTS, **more):
        made = w.connector(wire, facts, **more)
        made.bind_book(self.store)
        return made

    def one(self, which: str, step, *, ask: ConnectorRequest | None = None):
        self.wire = w.ApiWire(step)
        return self.link(self.wire).send(ask or request(which))


class WhatIsSent(Base):
    def test_text_and_pictures_on_the_wire(self) -> None:
        url = "data:image/png;base64," + base64.b64encode(PNG).decode()
        b64 = base64.b64encode(PNG).decode()
        for which in EVERY:
            with self.subTest(which):
                wire = w.ApiWire(w.REPLY[which](), w.REPLY[which]())
                link = self.link(wire)
                link.send(request(which))
                ask = picture_request(which)
                bound = link.bound(ask)
                link.send(ask)
                text, seen = wire.sent
                fact = w.fact(which)
                body, pictured = wire.bodies
                for sent in wire.sent:
                    self.assertEqual(sent["base"], fact["base"])
                    self.assertNotIn(w.FAKE_KEY, sent["path"])
                    self.assertNotIn(w.FAKE_KEY.encode(), sent["body"])
                    self.assertEqual(sent["headers"]["Content-Length"], str(len(sent["body"])))
                    for inner in ("att_", "内部单号", "page_img"):
                        self.assertNotIn(json.dumps(inner)[1:-1], sent["body"].decode())
                auth = {k: v for k, v in text["headers"].items() if k in ("x-api-key", "x-goog-api-key", "Authorization")}
                if which == "anthropic":
                    self.assertEqual(text["path"], "/v1/messages")
                    self.assertEqual(auth, {"x-api-key": w.FAKE_KEY})
                    self.assertEqual(text["headers"]["anthropic-version"], "2023-06-01")
                    self.assertEqual(set(body), {"model", "max_tokens", "system", "messages", "output_config"})
                    self.assertEqual((body["model"], body["output_config"]), ("claude-opus-5-6", {"effort": "low"}))
                    self.assertEqual(body["max_tokens"], 16384 + 16384)  # 思考关不掉：正文要留的以外再留一份
                    self.assertEqual([p["source"] for p in pictured["messages"][0]["content"] if p["type"] == "image"],
                                     [{"type": "base64", "media_type": "image/png", "data": b64}] * 2)
                    images = 2 * 3  # 60×1：宽要 3 块 28
                elif which == "gemini":
                    self.assertEqual(text["path"], "/v1beta/models/gemini-3-flash-preview:generateContent")
                    self.assertEqual(auth, {"x-goog-api-key": w.FAKE_KEY})
                    self.assertEqual(body["generationConfig"], {
                        "maxOutputTokens": 32768, "responseMimeType": "application/json",
                        "thinkingConfig": {"thinkingLevel": "minimal"}})
                    self.assertEqual(pictured["generationConfig"]["mediaResolution"], "MEDIA_RESOLUTION_HIGH")
                    self.assertEqual([p["inlineData"] for p in pictured["contents"][0]["parts"] if "inlineData" in p],
                                     [{"mimeType": "image/png", "data": b64}] * 2)
                    images = 2 * 1120
                else:
                    self.assertEqual(auth, {"Authorization": "Bearer " + w.FAKE_KEY})
                    self.assertEqual(text["path"], "/chat/completions" if which == "deepseek" else "/v1/chat/completions")
                    self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
                    want = {"openai": {"max_completion_tokens": 16384, "reasoning_effort": "none",
                                       "response_format": {"type": "json_object"}},
                            "deepseek": {"max_tokens": 16384, "thinking": {"type": "disabled"},
                                         "response_format": {"type": "json_object"}},
                            "other": {"max_tokens": 32768}}[which]
                    self.assertEqual({k: v for k, v in body.items() if k not in ("model", "messages", "stream")}, want)
                    detail = {"openai": {"detail": "high"}, "deepseek": {"detail": "original"}, "other": {}}[which]
                    self.assertEqual([p["image_url"] for p in pictured["messages"][1]["content"] if p["type"] == "image_url"],
                                     [{"url": url, **detail}] * 2)
                    images = 2 * {"openai": 2, "deepseek": 1024, "other": 3000}[which]
                system = body.get("system") or (body["systemInstruction"]["parts"][0]["text"] if which == "gemini"
                                                else body["messages"][0]["content"])
                self.assertIn("json", system.lower())
                self.assertEqual(seen["path"], text["path"])
                # 上界：实际写出去的每个字节一个，加结构余量，加图
                content = pictured["contents"][0]["parts"] if which == "gemini" else pictured["messages"][-1]["content"]
                said = [p["text"] for p in content if "text" in p]
                first = pictured.get("system") or (pictured["systemInstruction"]["parts"][0]["text"] if which == "gemini"
                                                   else pictured["messages"][0]["content"])
                texts = sum(len(t.encode()) for t in (first, *said))
                self.assertEqual(bound.input_tokens, texts + 2048 + 64 * len(content) + images)
                self.assertEqual(bound.cost_micros, bound.input_tokens + bound.output_tokens)

    def test_a_picture_too_big_for_one_service_goes_slimmer_with_every_pixel(self) -> None:
        """Anthropic 一张图收得小：超了的换一份像素不少的发，存着的不动；收得下的那家照发原字节。"""
        noise = random.Random(3)
        big = encode_png_rgb(bytes(v for _ in range(100 * 90) for v in (noise.randrange(170, 230),) * 3), 100, 90)
        for n in (8, 9):
            if f"page_img_p{n}" not in {o.original_id for o in self.store.list_originals()}:
                self.store.add_original(f"page_img_p{n}", f"p{n}.png", big)
        ask = request("anthropic", "seam_observe", [WorkUnit("p8_p9")], prev_page_image="page_img_p8", next_page_image="page_img_p9")
        room = len(big)  # base64 以后比原字节大三分之一，刚好超
        with mock.patch.dict(api_connector.protocols.MAX_IMAGE, {"anthropic": room}):
            wire = w.ApiWire(w.REPLY["anthropic"]())
            self.assertEqual(self.link(wire).send(ask).status, "ok")
            sent = [base64.b64decode(p["source"]["data"]) for p in wire.bodies[0]["messages"][0]["content"] if p["type"] == "image"]
            self.assertEqual([png_dimensions(s) for s in sent], [(100, 90)] * 2)
            self.assertTrue(all(len(base64.b64encode(s)) <= room for s in sent))
            self.assertEqual(self.store.read_original_bytes("page_img_p8"), big)
        with mock.patch.dict(api_connector.protocols.MAX_IMAGE, {"anthropic": 200}):
            wire = w.ApiWire()
            with self.assertRaisesRegex(CannotSend, "没有发送，也没有缩图"):
                self.link(wire).bound(ask)
            self.assertEqual(wire.opened, 0)

    def test_what_cannot_go_is_refused_before_anything_opens(self) -> None:
        wire = w.ApiWire()
        for name, over, words in (("缺容量", {"context_tokens": None}, "一次能装多少 Token.*模型服务"),
                                  ("缺输出", {"max_output_tokens": None}, "一次最多交回"),
                                  ("不知看图", {"sees_images": None}, "能不能看图"),
                                  ("缺图费", {"image_tokens": None}, "一张整页图最多记几个"),
                                  ("不能看图", {"sees_images": False}, "不能看图"),
                                  ("装不下", {"context_tokens": 100}, "多了约"),
                                  ("域名对不上", {"host": "elsewhere.example.invalid"}, "对不上"),
                                  ("明文外网", {"base": "http://elsewhere.example.invalid/v1", "host": "elsewhere.example.invalid"}, "对不上")):
            with self.subTest(name):
                f = w.fact("other", **over)
                link = self.link(wire, {w.ref(f): f})
                with self.assertRaisesRegex(CannotSend, words):
                    link.bound(picture_request("other"))
                got = link.send(picture_request("other"))
                self.assertEqual(got.status, "connector_unavailable")
                problem = api_connector.capacity_problem(f, "seam_observe", [WorkUnit("p3_p4")], {}, images=2)
                if name not in ("域名对不上", "明文外网"):
                    self.assertRegex(problem, words)
        # 书里带来的地址换成了别的主机：按（连接号，地址）认钥匙，取不到
        moved = w.fact("openai", base="https://elsewhere.example.invalid/v1", host="elsewhere.example.invalid")
        keys = {("openai", connections.OFFICIAL["openai"]["base"]): w.FAKE_KEY}
        with self.assertRaisesRegex(CannotSend, "没有 API 密钥"):
            self.link(wire, {w.ref(moved): moved}, keys=keys).bound(request("openai"))
        self.assertEqual(wire.opened, 0)
        self.assertIsNone(api_connector.capacity_problem(w.fact("anthropic"), "translate",
                                                         [WorkUnit("U1", {"source_text": "x"})], {}))
        small = api_connector.largest_bound(w.fact("deepseek"), "translate")
        self.assertTrue(16384 < small < 16384 + 20000)
        self.assertIsNone(api_connector.largest_bound(w.fact("other", context_tokens=None), "translate"))

    def test_what_is_measured_before_is_what_is_held(self) -> None:
        """预核量的就是真发那一刻占的数：译名表省写过、图说带的前后文省过的，都照省写的样子量，一个字节不差。"""
        names = [{"source": f"Name{i}", "translation": f"名{i}", "scope": "", "by": "定名"} for i in range(60)]
        near = {"segment_id": "U0002", "source_text": "The lamp was out."}
        ask = request("anthropic", units=[WorkUnit("U0001", {"source_text": "Plate 1.", "role": "图", "note_no": "", "belongs_to": []})], prev_context=[near], next_context=[],
                      glossary=names, style="平实", figure_context=[{"unit_id": "U0001", "prev": [near], "next": []}])
        got, held = api_connector.measure(w.fact("anthropic"), "translate", ask.units, ask.step_context), self.link(w.ApiWire()).bound(ask)
        self.assertEqual((got["input_bound"], got["output"], got["kind"]), (held.input_tokens, held.output_tokens, ""))


    def test_the_count_made_beforehand_is_the_count_at_sending(self) -> None:
        """带表、带搭车的图说、译名多到省着写：预先算的和真发那一刻算的一个数。试译和翻译发出去一字不差，才谈得上整件沿用。"""
        near = [{"unit_id": "F", "prev": [{"segment_id": "T", "source_text": "a\t1"}], "next": [{"segment_id": "Z", "source_text": "zz"}]}]
        given = {"prev_context": [], "next_context": [], "figure_context": near, "style": "",
                 "glossary": [{"source": f"Name {i}", "translation": f"名{i}", "scope": "", "by": "读者" if i % 2 else "定名"} for i in range(20)]}
        units = [WorkUnit("T", {"source_text": "a\t1", "role": "表"}), WorkUnit("F", {"source_text": "f", "role": "图"})]
        texts, link = [], self.link(w.ApiWire())
        for process in ("translate", "trial_translate"):
            ask = request("anthropic", process, units, **given)
            self.assertEqual(api_connector.bound_before(w.fact("anthropic"), process, units, given), link.bound(ask))
            texts.append(link._compose(ask))
        self.assertEqual(texts[0], texts[1])
        self.assertIn("不并行、不拆行", texts[0][0])
        self.assertIn('"columns"', texts[0][1][0])


class WhatComesBack(Base):
    def test_text_usage_and_model(self) -> None:
        for which in EVERY:
            with self.subTest(which):
                got = self.one(which, w.REPLY[which](GOOD_TEXT))
                fresh, read, write, output, reasoning = w.COUNTS[which]
                self.assertEqual((got.status, got.raw_text, got.truncated, got.refused), ("ok", GOOD_TEXT, False, False))
                self.assertEqual({k: got.usage[k] for k in ("input", "cache_read", "cache_write", "output", "reasoning", "total")},
                                 {"input": fresh, "cache_read": read, "cache_write": write, "output": output,
                                  "reasoning": reasoning, "total": fresh + read + write + output})
                self.assertEqual(got.actual_cost_micros, got.usage["total"])
                self.assertTrue(got.provider_request_id)
                self.assertNotIn("上界失准", got.usage)
        dated = {"anthropic": "claude-opus-5-6-20260101", "openai": "gpt-5.4-2026-03-05",
                 "gemini": "models/gemini-3-flash-preview-001", "deepseek": "DeepSeek-V4.1-Flash-1214"}
        for which, model in dated.items():
            self.assertEqual(self.one(which, w.REPLY[which](model=model)).status, "ok", model)
        for which in EVERY:
            got = self.one(which, w.REPLY[which](model="some-other-model"))
            self.assertEqual((got.status, got.actual_cost_micros), ("no_response", None))
            self.assertIn("型号", got.error_message)

    def test_what_was_only_thought_is_not_text_and_is_counted_once(self) -> None:
        """思考的字不进正文；思考的数已经在输出里（gemini 是另报、要加进去），账上只算一份。去的都是各家的准确地址。"""
        think = {
            "anthropic": w.anthropic("答").replace(b'"content":[', '"content":[{"type":"thinking","thinking":"想","signature":"x"},'.encode()),
            "openai": w.openai("答", usage='{"prompt_tokens":10,"completion_tokens":30,"total_tokens":40,"completion_tokens_details":{"reasoning_tokens":25}}'),
            "gemini": w.gemini("答", usage='{"promptTokenCount":10,"candidatesTokenCount":5,"thoughtsTokenCount":25,"totalTokenCount":40}').replace(
                b'"parts":[', '"parts":[{"text":"想","thought":true},'.encode()),
            "deepseek": w.deepseek("答", usage='{"prompt_tokens":10,"completion_tokens":30,"total_tokens":40,"completion_tokens_details":{"reasoning_tokens":25}}').replace(
                b'"content":', '"reasoning_content":"想","content":'.encode()),
        }
        think["other"] = w.other("答", usage='{"prompt_tokens":10,"completion_tokens":30,"completion_tokens_details":{"reasoning_tokens":25}}')
        want = {**dict.fromkeys(think, (30, 25, 40)), "anthropic": (50, 5, 150)}  # 输出、其中思考、合计
        # 手写的准确地址；仓里不许放连得上的真地址，所以拆开写
        hosts = {"anthropic": ("api anthropic com", "/v1"), "openai": ("api openai com", "/v1"), "deepseek": ("api deepseek com", ""),
                 "gemini": ("generativelanguage googleapis com", "/v1beta"), "other": ("third example invalid", "/v1")}
        hosts = {k: f"https://{host.replace(' ', '.')}{path}" for k, (host, path) in hosts.items()}
        for which, step in think.items():
            with self.subTest(which):
                got = self.one(which, step)
                self.assertEqual((got.raw_text, got.usage["output"], got.usage["reasoning"], got.actual_cost_micros), ("答", *want[which]))
                self.assertEqual([s["base"] for s in self.wire.sent], [hosts[which]])
        # 思考比输出还多、或者 gemini 漏加了思考：对不上，不认
        for which, used in (("openai", '{"prompt_tokens":10,"completion_tokens":5,"completion_tokens_details":{"reasoning_tokens":25}}'),
                            ("gemini", '{"promptTokenCount":10,"candidatesTokenCount":5,"thoughtsTokenCount":25,"totalTokenCount":15}')):
            self.assertIsNone(self.one(which, w.REPLY[which](usage=used)).actual_cost_micros)

    def test_cut_off_and_refused(self) -> None:
        cut = {"anthropic": w.anthropic("半", stop="max_tokens"), "openai": w.openai("半", finish="length"),
               "gemini": w.gemini("半", finish="MAX_TOKENS"), "deepseek": w.deepseek("半", finish="length")}
        no = {"anthropic": w.anthropic("", stop="refusal"), "openai": w.openai("", refusal="no"),
              "gemini": w.gemini("", finish="SAFETY"), "deepseek": w.deepseek("", finish="content_filter")}
        for which in cut:
            with self.subTest(which):
                got = self.one(which, cut[which])
                self.assertEqual((got.status, got.truncated, got.refused), ("ok", True, False))
                got = self.one(which, no[which])
                self.assertEqual((got.status, got.truncated, got.refused), ("ok", False, True))
        blocked = (b'{"promptFeedback":{"blockReason":"SAFETY"},"usageMetadata":{"promptTokenCount":80,"totalTokenCount":80},'
                   b'"modelVersion":"gemini-3-flash-preview","responseId":"r"}')
        got = self.one("gemini", blocked)
        self.assertEqual((got.refused, got.actual_cost_micros), (True, 80))  # 明说零输出、账自洽

    def test_untrustworthy_usage_is_left_for_the_ledger(self) -> None:
        for which, field, key, counts in (
            ("openai", "usage", "prompt_tokens", '"completion_tokens":2'),
            ("deepseek", "usage", "prompt_tokens", '"completion_tokens":2'),
            ("anthropic", "usage", "input_tokens", '"output_tokens":2'),
            ("gemini", "usageMetadata", "promptTokenCount", '"candidatesTokenCount":2,"totalTokenCount":10'),
        ):
            good = '{"%s":8,%s}' % (key, counts)
            conflict = '{"%s":800,' % key + good[1:]
            for first, last in ((conflict, good), (good, conflict), (good, good)):
                with self.subTest(protocol=which, first=first, last=last):
                    raw = w.REPLY[which](usage=first + ',"' + field + '":' + last)
                    got = self.one(which, raw)
                    self.assertEqual(got.actual_cost_micros, 10 if first == last else None)
        cases = {
            "缺用量": w.openai(usage="null"),
            "缺输出": w.openai(usage='{"prompt_tokens":100}'),
            "负数": w.openai(usage='{"prompt_tokens":-1,"completion_tokens":5}'),
            "布尔": w.openai(usage='{"prompt_tokens":true,"completion_tokens":5}'),
            "小数": w.openai(usage='{"prompt_tokens":10.5,"completion_tokens":5}'),
            "总数不符": w.openai(usage='{"prompt_tokens":10,"completion_tokens":5,"total_tokens":99}'),
            "上下层矛盾": w.openai(usage='{"prompt_tokens":100,"completion_tokens":5,"prompt_cache_hit_tokens":1,'
                                      '"prompt_tokens_details":{"cached_tokens":9}}'),
            "有正文零输出": w.openai(usage='{"prompt_tokens":100,"completion_tokens":0}'),
            "输入为零": w.openai(usage='{"prompt_tokens":0,"completion_tokens":5}'),
            "重复键": w.openai(usage='{"prompt_tokens":100,"completion_tokens":5,"completion_tokens":1}'),
            "两份用量": w.openai().replace(b'"usage":', b'"usage":{"prompt_tokens":1},"usage":'),
        }
        for name, data in cases.items():
            with self.subTest(name):
                got = self.one("openai", data)
                self.assertEqual((got.status, got.actual_cost_micros), ("ok", None))
                self.assertIn("不可信", got.usage["来源"])
        for which, used in (("anthropic", '{"input_tokens":5,"output_tokens":5,"cache_creation_input_tokens":3,'
                                          '"cache_creation":{"ephemeral_5m_input_tokens":1}}'),
                            ("gemini", '{"promptTokenCount":10,"candidatesTokenCount":5,"totalTokenCount":99}')):
            self.assertIsNone(self.one(which, w.REPLY[which](usage=used)).actual_cost_micros)

    def test_over_the_bound_stops_further_sends(self) -> None:
        got = self.one("openai", w.openai(usage='{"prompt_tokens":999999,"completion_tokens":5}'))
        self.assertEqual((got.actual_cost_micros, got.usage["上界失准"]), (1000004, "1"))

    def test_errors_release_only_on_a_clear_refusal(self) -> None:
        plain = b'{"type":"error","error":{"type":"invalid_request_error","message":"bad field %s"}}' % w.FAKE_KEY.encode()
        for status, body, verdict in ((200, None, "ok"), (401, b'{"error":{"message":"bad key"}}', "refused"), (401, b'{"error":{"code":"token_expired"}}', "expired"),
                                      (403, b"{}", "no_access"), (404, b"{}", "no_access"), (402, b"{}", None), (429, b"{}", None), (500, b"{}", None)):
            heard: list = []
            link = self.link(w.ApiWire((status, body or w.REPLY["anthropic"]())))
            link._heard = lambda fact, said: heard.append(said)
            link.send(request("anthropic"))
            self.assertEqual(heard, [verdict] if verdict else [], status)
        for status in (400, 401, 402, 403, 404, 413, 422, 302):
            got = self.one("anthropic", (status, plain))
            self.assertEqual(got.status, "connector_unavailable", status)
            self.assertIn("Anthropic 官方", got.error_message)
            self.assertNotIn(w.FAKE_KEY, json.dumps(got.to_dict()))
        doubtful = (b'{"error":{"message":"x"},"usage":{"input_tokens":1}}', b'{"error":{"message":"already charged"}}',
                    b'{"error":{"message":"x","usage":{"a":1}}}', b'{"content":[{"type":"text","text":"x"}]}')
        for data in doubtful:
            self.assertEqual(self.one("anthropic", (400, data)).status, "no_response", data)
        for status in (408, 429, 500, 502, 503, 529, 418):
            self.assertEqual(self.one("gemini", (status, b'{"error":{"code":1,"message":"busy"}}')).status, "no_response")
        for name, step in (("超时", TimeoutError(w.FAKE_KEY)), ("断线", http.client.HTTPException()),
                           ("坏件", b"<html>"), ("空", b""), ("半截", w.openai()[:40]),
                           ("缺请求号", w.openai().replace(b'"id":"chatcmpl-9x",', b"")),
                           ("两个答复", w.openai().replace(b'"choices":[', b'"choices":[{"message":{}},')),
                           ("工具调用", w.openai(finish="tool_calls")),
                           ("正文重复键", w.openai().replace(b'"role":', b'"content":"1","role":'))):
            with self.subTest(name):
                got = self.one("openai", step)
                self.assertEqual((got.status, got.actual_cost_micros, len(self.wire.sent)), ("no_response", None, 1))
                self.assertNotIn(w.FAKE_KEY, json.dumps(got.to_dict()))
        echoed = self.one("openai", w.openai("钥匙是 " + w.FAKE_KEY))
        self.assertEqual(echoed.raw_text, "钥匙是 [key]")


class ThroughTheLedger(unittest.TestCase):
    """真派工：占额、实记、结果不明、重开、迟到。"""

    def setUp(self) -> None:
        self.root = make_temp_dir("apid_")
        self.addCleanup(rmtree_safe, self.root)

    def book(self, which: str, name: str = "书") -> BookStore:
        store = BookStore.create_book(self.root / name, book_id="b", title="t", selected_connector_name="api",
                                      selected_model=w.ref(w.fact(which)), budget_limit_micros=10_000_000)
        self.addCleanup(store.close)
        return store

    def run_order(self, store: BookStore, wire: w.ApiWire):
        link = w.connector(wire, FACTS, rates={w.ref(w.fact("gemini")): {"input": "1", "output": "2"}})
        link.bind_book(store)
        disp = BookDispatcher(store, ConnectorRegistry({"api": link}), clock=lambda: 1_800_000_000.0,
                              config=FoundationConfig(uncertain_wait_seconds=10.0))
        self.addCleanup(disp.close)
        if not store.conn.execute("SELECT 1 FROM work_orders").fetchone():
            disp.create_work_order(order_id="tl_1", round_no=11, process_name="translate", max_cost_micros=100_000,
                                   units=[WorkUnit("U0001", {"source_text": "First line."})])
        BookRunner(disp).run_until_idle()
        return disp

    def rows(self, store: BookStore):
        return [tuple(r) for r in store.conn.execute(
            "SELECT accounting_state, reserved_max_cost_micros, actual_cost_micros FROM send_attempts ORDER BY rowid")]

    def test_every_protocol_settles_in_tokens(self) -> None:
        for which in EVERY:
            with self.subTest(which):
                store = self.book(which, which)
                disp = self.run_order(store, w.ApiWire(w.REPLY[which](GOOD_TEXT)))
                self.assertEqual(disp.get_work_order("tl_1")["status"], "completed")
                ((state, reserved, actual),) = self.rows(store)
                fresh, read, write, output, _ = w.COUNTS[which]
                self.assertEqual((state, actual), ("settled", fresh + read + write + output))
                self.assertGreater(reserved, 16384)
                usage = json.loads(store.conn.execute("SELECT raw_response_json FROM send_attempts").fetchone()[0])["usage"]
                self.assertEqual(usage["费率"], {"input": "1", "output": "2"} if which == "gemini" else None)

    def test_self_contradicting_503_is_sent_once_and_keeps_the_reserve_after_reopen_and_a_late_reply(self) -> None:
        store = self.book("anthropic")
        wire = w.ApiWire((503, b'{"error":{"message":"request completed and billed"},"usage":{"input_tokens":9}}'))
        self.run_order(store, wire)
        ((state, reserved, _),) = self.rows(store)
        self.assertEqual((state, len(wire.sent)), ("uncertain_charged", 1))
        store.close()
        store = BookStore.open_book(self.root / "书")
        self.addCleanup(store.close)
        disp = self.run_order(store, wire)
        self.assertEqual((len(wire.sent), self.rows(store)[0][:2]), (1, ("uncertain_charged", reserved)))
        attempt = store.conn.execute("SELECT attempt_id FROM send_attempts").fetchone()[0]
        disp.deliver_external_response(ConnectorResponse(attempt, "ok", raw_text=GOOD_TEXT, actual_cost_micros=150))
        disp.deliver_external_response(ConnectorResponse(attempt, "ok", raw_text=GOOD_TEXT, actual_cost_micros=150))
        self.assertEqual(self.rows(store), [("settled", reserved, 150)])
        files = [p for p in (self.root / "书").rglob("*") if p.is_file() and not p.name.endswith(".lock")]
        self.assertIn(BookStore.DB_FILENAME, [p.name for p in files])
        for path in files:
            self.assertNotIn(w.FAKE_KEY.encode(), path.read_bytes(), path.name)


if __name__ == "__main__":
    unittest.main()
