"""服务说明：协议做法和型号资料分开、连接表换版和本地更新、回件口径。只写临时目录，不联网。

预期的数和字都是手写的；钱照“用量 × 每百万几块”手算，不拿计价函数的结果当答案。
"""

from __future__ import annotations

import copy
import json
import os
import unittest
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_connector import test_api_connector as sending
from xinyiju import api_connector, api_protocols as p
from xinyiju import connections as c
from xinyiju import tokens
from xinyiju.connector import CannotSend

RATES = {"input": "2", "cache_write": "3", "cache_write_1h": "4", "cache_read": "1", "output": "5"}
SEEN = {"sees_images": True, "context_tokens": 200_000, "max_output_tokens": 64_000, "image_tokens": 3000}
BASES = {"anthropic": "https://jia.example.invalid/v1", "openai": "https://yi.example.invalid/v1",
         "gemini": "https://bing.example.invalid/v1beta", "deepseek": "https://ding.example.invalid"}
STRANGE = "zq-unheard-of-31"  # 哪张表里都没有的名字


class Home(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("notes_")
        self.addCleanup(rmtree_safe, self.root)
        patch = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        patch.start()
        self.addCleanup(patch.stop)

    @property
    def path(self) -> Any:
        return c.home() / c.FILE

    def add(self, protocol: str, name: str = STRANGE, label: str = "合成服务", **more: Any) -> str:
        return f"{c.save(label, protocol, BASES[protocol], [{'name': name, **SEEN, **more}])}/{name}"

    def put(self, data: Any) -> bytes:
        c.home().mkdir(parents=True, exist_ok=True)
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
        self.path.write_bytes(raw)
        return raw

    def update(self, **doc: Any) -> dict[str, Any]:
        made = {"format": 2, "source": "合成价目页", "checked": "2026-12-26", "trust": "doc", **doc}
        seen = c.preview_update(made)
        c.apply_update(made, seen["token"])
        return seen


class NamesDecideNothing(Home):
    def test_a_famous_name_elsewhere_is_asked_exactly_like_a_strange_one(self) -> None:
        """同一处地址、同一份资料，只换名字：请求除了型号名一字不差，输出封顶也一样。"""
        for protocol, famous in (("anthropic", "claude-opus-5-6"), ("anthropic", "claude-sonnet-4-5"), ("openai", "gpt-4o"),
                                 ("openai", "gpt-5.4"), ("gemini", "gemini-2.5-flash"), ("gemini", "gemini-3.1-pro-preview")):
            with self.subTest(famous):
                sent = []
                for name in (famous, STRANGE):
                    fact = c.fact(self.add(protocol, name))
                    bound = p.output_bound(fact, 1000)
                    sent.append((json.loads(p.encode(fact, "system", ["body"], bound)), bound))
                    sent[-1][0].pop("model", None)
                self.assertEqual(sent[0], sent[1])
                self.assertEqual(sent[1][1], 1000 + 16384)  # 不知道关不关得掉思考：不发开关，另留一截

    def test_a_new_model_needs_data_only(self) -> None:
        """四种写法各添一个陌生型号，连思考做法一起只靠资料说；路径、头、正文、回件逐项手写核。"""
        want = {
            "anthropic": ("effort_low", "/v1/messages", {"x-api-key": "K", "anthropic-version": "2023-06-01"},
                          {"model": STRANGE, "max_tokens": 17384, "system": "S", "messages": [{"role": "user", "content": "B"}], "output_config": {"effort": "low"}}),
            "openai": ("none", "/v1/chat/completions", {"Authorization": "Bearer K"},
                       {"model": STRANGE, "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "B"}], "stream": False, "max_tokens": 1000}),
            "gemini": ("budget_0", f"/v1beta/models/{STRANGE}:generateContent", {"x-goog-api-key": "K"},
                       {"systemInstruction": {"parts": [{"text": "S"}]}, "contents": [{"role": "user", "parts": [{"text": "B"}]}],
                        "generationConfig": {"maxOutputTokens": 1000, "responseMimeType": "application/json", "thinkingConfig": {"thinkingBudget": 0}}}),
            "deepseek": ("disabled", "/chat/completions", {"Authorization": "Bearer K"},
                         {"model": STRANGE, "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "B"}], "stream": False,
                          "max_tokens": 1000, "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}}),
        }
        for protocol, (thinking, path, auth, body) in want.items():
            with self.subTest(protocol):
                ref = self.add(protocol)
                self.update(models=[{"ref": ref, "thinking": thinking, "aliases": ["zq-31-build-9"]}])
                fact = c.snapshot(ref)
                self.assertEqual(p.path(fact), path)
                self.assertEqual(p.headers(fact, "K"), {**auth, "Content-Type": "application/json", "Accept": "application/json"})
                self.assertEqual(json.loads(p.encode(fact, "S", ["B"], p.output_bound(fact, 1000))), body)
                for told, taken in ((STRANGE, True), ("zq-31-build-9", True), ("zq-unheard-of-32", False), ("claude-opus-5-6", False)):
                    self.assertEqual(p.decode(fact, w.REPLY[protocol](model=told)).problem is None, taken, told)

    def test_the_way_of_thinking_must_be_one_the_protocol_knows(self) -> None:
        ref = self.add("anthropic")
        for bad in ("level_low", {"thinking": {"type": "disabled"}}, "x", 1):
            with self.subTest(bad=bad), self.assertRaises(c.ConnectionProblem):
                self.update(models=[{"ref": ref, "thinking": bad}])

    def test_a_look_alike_address_is_not_the_official_one(self) -> None:
        official = c.OFFICIAL["anthropic"]["base"]
        for base in (official.replace("https://", "https://x."), official.replace("/v1", ".evil.invalid/v1"), official + "/v2"):
            with self.subTest(base):
                ref = f"{c.save('像官方', 'anthropic', base, [{'name': 'claude-opus-5-6', **SEEN}])}/claude-opus-5-6"
                fact = c.fact(ref)
                self.assertFalse(p.official(fact))
                self.assertNotIn("output_config", json.loads(p.encode(fact, "S", ["B"], 10)))
                self.assertEqual(p.image_bound(fact, (28, 28)), 3000)  # 官方按像素算的公式不借给别处

    def test_a_note_this_program_cannot_read_sends_nothing(self) -> None:
        """协议换了版本、说明是更新的程序写的、摘要没了或者对不上：都在碰线以前停下。"""
        ref = self.add("anthropic")
        with self.assertRaisesRegex(CannotSend, "2031-01-01"):
            p.need({**c.fact(ref), "protocol_version": "2031-01-01"}, False)
        ask, note = sending.request("anthropic"), w.fact("anthropic")
        odd = w.fact("anthropic", protocol_version="2031-01-01")
        newer = w.fact("anthropic", format=3)
        bare = {k: v for k, v in note.items() if k != "digest"}
        for name, told, words in (("协议版本", odd, "只适配过 2023-06-01"), ("更新的说明", newer, "不是这个版本的程序写的"),
                                  ("没有版次", {k: v for k, v in bare.items() if k != "format"}, "校验值对不上"),
                                  ("没有摘要", bare, "校验值对不上"), ("摘要不对", {**note, "digest": "0" * 64}, "校验值对不上")):
            with self.subTest(name):
                wire = w.ApiWire()
                link = w.connector(wire, {ask.model_name: told})
                link.bind_book(object())  # 看说明这一步不碰书库
                with self.assertRaisesRegex(CannotSend, words):
                    link.bound(ask)
                self.assertEqual((link.send(ask).status, wire.opened, wire.sent), ("connector_unavailable", 0, []))


class WhatCountsAsTighter(Home):
    def test_one_thing_at_a_time(self) -> None:
        """一次只动一项：变紧的报出是哪一项，放宽的、只改说明的一声不响。"""
        was = c.snapshot(self.add("anthropic", aliases=["zq-31-build-9"], images={"max_count": 20, "max_edge": 8000, "formats": ["image/png", "image/jpeg"]},
                                  cache={"mode": "marker", "min_tokens": 1024, "marks": 4, "ttls": ["5m", "1h"]}))
        tight = (("base", "https://jia2.example.invalid/v1"), ("protocol_version", "2031-01-01"), ("sees_images", False), ("sees_images", None),
                 ("context_tokens", 199_999), ("context_tokens", None), ("max_output_tokens", 63_999), ("image_tokens", 3001), ("thinking", "disabled"),
                 ("aliases", []), ("images.max_count", 19), ("images.max_edge", 7999), ("images.formats", ["image/png"]),
                 ("cache.mode", None), ("cache.min_tokens", 1025), ("cache.marks", 3), ("cache.ttls", ["5m"]))
        loose = (("context_tokens", 200_001), ("max_output_tokens", 64_001), ("image_tokens", 2999), ("aliases", ["zq-31-build-9", "zq-31-build-10"]),
                 ("images.max_count", 21), ("images.max_edge", 8001), ("images.formats", ["image/png", "image/jpeg", "image/webp"]), ("cache.min_tokens", 1023),
                 ("cache.marks", 5), ("batch.can", True), ("label", "换个叫法"), ("basis", "换个依据"), ("trust", "doc"))
        for stops, cases in ((True, tight), (False, loose)):
            for field, value in cases:
                now = copy.deepcopy(was)
                box, _, inner = field.partition(".")
                if inner:
                    now[box][inner] = value
                else:
                    now[box] = value
                with self.subTest(field, value=value):
                    self.assertEqual([x["field"] for x in c.changes(was, now)], [field] if stops else [])


class PictureLimits(sending.Base):
    """两张 60×1 的页图：资料写的张数、边长、格式，恰好的发得出去，再严一格就停在碰线以前。"""

    def setUp(self) -> None:
        home = make_temp_dir("limits_")
        self.addCleanup(rmtree_safe, home)
        patch = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(home)})
        patch.start()
        self.addCleanup(patch.stop)

    def linked(self, wire: w.ApiWire, **over: Any) -> Any:
        note = w.fact("other", images={**dict.fromkeys(c.IMAGE_KEYS), **over})
        return self.link(wire, {w.ref(note): note})

    def test_full_to_the_brim_and_one_over(self) -> None:
        ask = sending.picture_request("other")
        for name, fits, over, words in (("张数", {"max_count": 2}, {"max_count": 1}, "一次最多收 1 张"), ("边长", {"max_edge": 60}, {"max_edge": 59}, "超过 59 像素"),
                                        ("格式", {"formats": ["image/png"]}, {"formats": ["image/jpeg"]}, "不是能发的图片格式")):
            with self.subTest(name):
                wire = w.ApiWire(w.other())
                self.assertEqual((self.linked(wire, **fits).send(ask).status, len(wire.sent)), ("ok", 1))
                wire = w.ApiWire()
                link = self.linked(wire, **over)
                with self.assertRaisesRegex(CannotSend, words):
                    link.bound(ask)
                self.assertEqual((link.send(ask).status, wire.opened), ("connector_unavailable", 0))

    def test_what_cannot_be_compared_is_not_sent(self) -> None:
        wire = w.ApiWire()
        link = self.linked(wire)
        for trouble, words in ((c.ConnectionProblem("表坏了"), "表坏了"), (KeyError("x"), "核不了")):
            link._known = mock.Mock(side_effect=trouble)
            with self.subTest(words), self.assertRaisesRegex(CannotSend, words):
                link.bound(sending.picture_request("other"))
        self.assertEqual(wire.opened, 0)


class Money(Home):
    ANTHROPIC = ('{"input_tokens":500,"cache_read_input_tokens":200,"cache_creation_input_tokens":300,"output_tokens":100,'
                 '"cache_creation":{"ephemeral_5m_input_tokens":100,"ephemeral_1h_input_tokens":200}}')
    OPENAI = ('{"prompt_tokens":1000,"completion_tokens":100,"total_tokens":1100,"prompt_tokens_details":{"cached_tokens":200,"cache_write_tokens":300,'
              '"cache_creation":{"ephemeral_5m_input_tokens":100,"ephemeral_1h_input_tokens":200}}}')

    def paid(self, protocol: str, usage: str, rates: dict[str, Any]) -> dict[str, Any]:
        fact = c.fact(self.add(protocol))
        reply = p.decode(fact, w.REPLY[protocol](model=STRANGE, usage=usage))
        self.assertIsNotNone(reply.counts, reply.why)
        charged = sum(reply.counts[k] for k in ("input", "cache_read", "cache_write", "output"))
        self.assertEqual(charged, 1100)
        raw = json.dumps({"usage": {**reply.counts, "原始": reply.raw_usage, "费率": rates}})
        return tokens.dollars([{**tokens._reported(raw, charged), "charged": charged}])

    def test_the_whole_thousand_and_the_split_out_five_hundred_cost_the_same(self) -> None:
        """500×2＋100×3＋200×4＋200×1＋100×5＝2800，每百万，就是 0.0028；普通价改成 4 是 0.0038。"""
        for protocol, usage in (("anthropic", self.ANTHROPIC), ("openai", self.OPENAI)):
            with self.subTest(protocol):
                self.assertEqual(self.paid(protocol, usage, RATES)["usd"].rstrip("0"), "0.0028")
                self.assertEqual(self.paid(protocol, usage, {**RATES, "input": "4"})["usd"].rstrip("0"), "0.0038")

    def test_a_batch_price_is_only_kept_never_used(self) -> None:
        """单发不套批价；能不能和缓存叠着打折不知道的，照样记成不知道。"""
        batch = {"input": "1", "output": "2.5", "with_cache": None}
        self.assertEqual(self.paid("anthropic", self.ANTHROPIC, {**RATES, "batch": batch})["usd"].rstrip("0"), "0.0028")
        ref = self.add("anthropic")
        c.set_rates(ref, {**RATES, "batch": batch})
        self.assertEqual(c.snapshot(ref)["rates"]["batch"], batch)

    def test_a_missing_long_write_price_is_not_zero(self) -> None:
        got = self.paid("anthropic", self.ANTHROPIC, {k: v for k, v in RATES.items() if k != "cache_write_1h"})
        self.assertEqual((got["usd"].rstrip("0"), got["unpriced"]), ("0.002", 1))
        self.assertIn("至少", got["words"])

    def test_contradicting_details_are_not_counted(self) -> None:
        for protocol, usage in (("anthropic", self.ANTHROPIC), ("openai", self.OPENAI)):
            fact = c.fact(self.add(protocol))
            reply = p.decode(fact, w.REPLY[protocol](model=STRANGE, usage=usage.replace('"ephemeral_1h_input_tokens":200', '"ephemeral_1h_input_tokens":201')))
            self.assertEqual((reply.problem, reply.counts, reply.text), (None, None, "{}"), protocol)

    def test_a_charge_nobody_has_seen_is_named(self) -> None:
        for protocol, usage in (("anthropic", self.ANTHROPIC[:-1] + ',"moon_tokens":7}'), ("openai", self.OPENAI[:-1] + ',"moon_tokens":7}'),
                                ("gemini", '{"promptTokenCount":10,"candidatesTokenCount":5,"totalTokenCount":15,"moonTokenCount":7}')):
            with self.subTest(protocol):
                reply = p.decode(c.fact(self.add(protocol)), w.REPLY[protocol](model=STRANGE, usage=usage))
                self.assertEqual(len(reply.extra), 1)
                self.assertIn("moon", reply.extra[0])
                quiet = p.decode(c.fact(self.add(protocol)), w.REPLY[protocol](model=STRANGE, usage=usage.replace(":7}", ":0}")))
                self.assertEqual((quiet.extra, quiet.counts), ([], reply.counts))

    def test_steps_take_the_whole_piece(self) -> None:
        """阶梯按整件总输入选档：恰到 1000 仍是头一档，多一个就整件换档。"""
        rates = {**RATES, "tiers": [{"above": 1000, **{k: str(int(v) * 2) for k, v in RATES.items()}}]}
        row = {"input": 700, "cache_read": 100, "cache_write": 200, "cache_write_1h": 0, "output": 100, "charged": 1100, "rates": rates}
        self.assertEqual(tokens.dollars([row])["usd"].rstrip("0"), "0.0026")  # 1400＋100＋600＋500
        self.assertEqual(tokens.dollars([{**row, "input": 701}])["usd"].rstrip("0"), "0.005204")  # 整件加倍：2804＋200＋1200＋1000

    def test_what_must_be_priced_follows_the_way_of_caching(self) -> None:
        note = {"cache": {"mode": None, "ttls": None}, "rates": {"input": "2", "output": "5"}}
        reads = ["cache_read", "cache_write", "cache_write_1h"]
        for mode, caching, lacks in ((None, False, reads), ("auto", False, reads), ("marker", False, []), ("marker", True, reads), ("none", False, [])):
            with self.subTest(mode=mode, caching=caching):
                self.assertEqual(c.price_gaps({**note, "cache": {"mode": mode, "ttls": None}}, caching), lacks)
        self.assertEqual(c.price_gaps({**note, "cache": {"mode": "auto", "ttls": ["5m"]}}, False), reads[:2])

    def test_zero_wants_a_reason_and_nonsense_is_refused_whole(self) -> None:
        ref = self.add("openai")
        c.set_rates(ref, RATES)
        good = self.path.read_bytes()
        for bad in ({"input": "0"}, {"input": "nan"}, {"input": "1", "effective": "2026-13-01"}, {"input": "1", "effective": "2026-02-02", "expires": "2026-02-01"},
                    {"input": "1", "tiers": [{"above": 0, "input": "2"}]}, {"input": "1", "tiers": [{"above": 5, "input": "-2"}]},
                    {"input": "1", "tiers": [{"above": 5, "input": "2"}, {"above": 5, "input": "3"}]}, {"input": "1", "batch": {"moon": "1"}}):
            with self.subTest(bad=bad), self.assertRaises(c.ConnectionProblem):
                c.set_rates(ref, bad)
        self.assertEqual(self.path.read_bytes(), good)
        c.set_rates(ref, {**RATES, "cache_read": "0", "source": "价目页写明读缓存不收钱"})
        self.assertEqual(c.rates(ref)["cache_read"], "0")


class Capacity(Home):
    def test_full_to_the_brim_and_one_over(self) -> None:
        """清晰文本、扫描页、图和字都有的：装满那一刻办得了，少一个 Token 就说装不下。"""
        fact = c.fact(self.add("anthropic", max_output_tokens=20_000))
        # 留给回件的：翻译 16384＋16384 封到型号上限；看页界 2048＋16384
        for name, process, unit, images, parts, back in (("文本", "translate", {"unit_id": "U1", "source_text": "One line."}, 0, 1, 20_000),
                                                         ("扫描", "seam_observe", {"unit_id": "p1_p2"}, 2, 5, 18_432),
                                                         ("混合", "seam_observe", {"unit_id": "p1_p2", "text": "a" * 900}, 1, 3, 18_432)):
            with self.subTest(name):
                ask = (process, [unit], {})
                got = api_connector.measure(fact, *ask, images=images)
                self.assertEqual((got["output"], got["occupied"] - got["input"]), (back, 2048 + 64 * parts))  # 角色记号、分段这些也占地方
                brim = got["occupied"] + back
                self.assertEqual(api_connector.measure({**fact, "context_tokens": brim}, *ask, images=images)["kind"], "")
                self.assertEqual(api_connector.measure({**fact, "context_tokens": brim - 1}, *ask, images=images)["kind"], "总长")

    def test_unknown_eyes_stop_scans_and_not_text(self) -> None:
        fact = c.fact(self.add("openai", sees_images=None, image_tokens=None))
        self.assertIsNone(api_connector.capacity_problem(fact, "translate", [{"unit_id": "U1"}], {}))
        self.assertIn("能不能看图", api_connector.capacity_problem(fact, "seam_observe", [{"unit_id": "p1_p2"}], {}, images=1))


class LocalUpdates(Home):
    def test_adding_a_model_and_changing_a_price_are_files_not_code(self) -> None:
        doc = {"connections": [{"label": "合成甲", "protocol": "anthropic", "base": BASES["anthropic"],
                                "models": [{"name": STRANGE, **SEEN, "cache": {"mode": "marker", "min_tokens": 1024, "marks": 4, "ttls": ["5m", "1h"]}, "rates": RATES}]}]}
        seen = self.update(**doc)
        self.assertTrue(seen["rows"])
        (ref,) = [f"{x['id']}/{STRANGE}" for x in c.listed() if x["label"] == "合成甲"]
        note = c.snapshot(ref)
        self.assertEqual((note["cache"]["min_tokens"], note["rates"]["cache_write_1h"], note["trust"], note["batch"]["can"]), (1024, "4", "doc", None))
        before = self.path.read_bytes()
        self.assertEqual(self.update(**doc)["rows"], [])  # 同一份再来一次：没有差异，也不另添一条
        self.assertEqual(self.path.read_bytes(), before)
        self.update(rates={ref: {**RATES, "input": "4"}})
        later = c.snapshot(ref)
        self.assertEqual((later["facts_version"] == note["facts_version"], later["rates_version"] == note["rates_version"], later["digest"] == note["digest"]),
                         (True, False, False))

    def test_what_the_reader_typed_stays_unless_he_says_so(self) -> None:
        ref = self.add("openai")
        c.set_rates(ref, RATES)
        doc = {"models": [{"ref": ref, "context_tokens": 100_000, "thinking": "none"}], "rates": {ref: {**RATES, "input": "9"}}}
        seen = self.update(**doc)
        self.assertEqual((c.fact(ref)["context_tokens"], c.fact(ref)["thinking"], c.rates(ref)["input"]), (200_000, "none", "2"))
        self.assertEqual({(k["ref"], k["field"]) for k in seen["kept"]}, {(ref, "context_tokens"), (ref, "rates")})
        self.update(**doc, mine=True)
        self.assertEqual((c.fact(ref)["context_tokens"], c.rates(ref)["input"]), (100_000, "9"))

    def test_nothing_is_taken_from_a_bad_file(self) -> None:
        ref = self.add("openai")
        good = self.path.read_bytes()
        model = {"ref": ref, "context_tokens": 300_000}
        secret = "sk" + "-NOTREAL" + "x9" * 14
        for name, bad in {
            "认不得的项": {"models": [{**model, "script": "print(1)"}]}, "钥匙": {"models": [{**model, "api_key": secret}]},
            "请求头": {"connections": [{"id": ref.split("/")[0], "headers": {"Authorization": secret}}]},
            "换地址": {"connections": [{"id": ref.split("/")[0], "base": "https://evil.example.invalid/v1"}]},
            "重复引用": {"models": [model, model]}, "没有的型号": {"models": [{**model, "ref": "openai-99/x"}]},
            "容量": {"models": [{**model, "context_tokens": 0}]}, "容量是小数": {"models": [{**model, "context_tokens": 1.5}]},
            "不看图却有图的数": {"models": [{**model, "sees_images": False, "image_tokens": 5}]},
            "不缓存却有断点": {"models": [{**model, "cache": {"mode": "none", "marks": 4}}]}, "期限": {"models": [{**model, "cache": {"mode": "marker", "ttls": ["7d"]}}]},
            "负价": {"rates": {ref: {"input": "-1"}}}, "价写成数": {"rates": {ref: {"input": 2.5}}}, "单位": {"unit": "每千", "rates": {ref: {"input": "1"}}},
            "币种": {"rates": {ref: {"input": "1", "currency": "人民币"}}}, "冒充真跑过": {"trust": "run", "models": [model]}, "未来格式": {"format": 9, "models": [model]},
        }.items():
            with self.subTest(name):
                with self.assertRaises(c.ConnectionProblem) as caught:
                    c.preview_update({"format": 2, "source": "x", "checked": "2026-12-26", "trust": "doc", **bad})
                self.assertNotIn(secret, str(caught.exception))
        for name, text in {"重复键": '{"format":2,"format":2,"source":"x"}', "非有限数": '{"format":2,"source":"x","models":[{"ref":"a/b","context_tokens":NaN}]}'}.items():
            with self.subTest(name), self.assertRaises(c.ConnectionProblem):
                c.preview_update(text)
        self.assertEqual(self.path.read_bytes(), good)

    def test_the_code_belongs_to_what_was_shown(self) -> None:
        ref = self.add("openai")
        doc = {"format": 2, "source": "x", "checked": "2026-12-26", "trust": "doc", "rates": {ref: RATES}}
        token = c.preview_update(doc)["token"]
        c.save("别人", "openai", BASES["openai"], [])
        with self.assertRaisesRegex(c.ConnectionProblem, "再看"):
            c.apply_update(doc, token)
        self.assertIsNone(c.rates(ref))


class SavedTables(Home):
    """存着的连接表：认不得的项留着、读者清掉的不填回去、写到一半断了不坏；别的格式一概不读不改。"""

    def saved(self) -> dict[str, Any]:
        preset = c.OFFICIAL["anthropic"]
        five = ("name", "sees_images", "context_tokens", "max_output_tokens", "image_tokens", "basis")
        models = [{**{k: m[k] for k in five}, "from": {}} for m in preset["models"]]
        models.append({"name": "claude-later", "sees_images": True, "context_tokens": 9, "max_output_tokens": 8, "image_tokens": 7,
                       "basis": "你填的", "from": {}})
        return {"version": 2, "next": 7, "店家扩展": {"留": 1}, "connections": {
            "anthropic": {"label": "官方", "protocol": "anthropic", "base": preset["base"], "models": models},
            "openai-3": {"label": "中转", "protocol": "openai", "base": BASES["openai"], "颜色": "蓝", "models": [
                {"name": "vendor/m", "sees_images": True, "context_tokens": 1000, "max_output_tokens": None, "image_tokens": 7,
                 "basis": "你填的", "from": {}, "批注": "别丢"}]}},
            "rates": {"openai-3/vendor/m": {"input": "1.5", "备注": "旧"}, "openai-1/gone": {"input": "3"}}}

    def test_reading_changes_nothing_and_writing_keeps_what_it_does_not_know(self) -> None:
        raw = self.put(self.saved())
        fact = c.fact("openai-3/vendor/m")
        self.assertEqual((fact["context_tokens"], fact["max_output_tokens"], fact["thinking"], fact["cache"]["mode"], c.rates("openai-3/vendor/m")["input"]),
                         (1000, None, None, None, "1.5"))
        self.assertEqual(c.fact("anthropic/claude-opus-5-6")["thinking"], "effort_low")  # 没动过的预置跟着程序走
        self.assertIsNone(c.fact("anthropic/claude-later")["thinking"])
        self.assertEqual(self.path.read_bytes(), raw)
        c.set_rates("anthropic/claude-later", RATES)
        now = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((now["version"], now["next"], now["店家扩展"]), (2, 7, {"留": 1}))
        self.assertEqual((now["connections"]["openai-3"]["颜色"], now["connections"]["openai-3"]["models"][0]["批注"]), ("蓝", "别丢"))
        self.assertEqual((now["rates"]["openai-3/vendor/m"], now["rates"]["openai-1/gone"]), ({"input": "1.5", "备注": "旧"}, {"input": "3"}))
        self.assertEqual(sorted(x.name for x in c.home().iterdir()), sorted([c.FILE, c.LOCK]))
        c.save("中转", "openai", BASES["openai"], [{"name": "vendor/m", "sees_images": True, "context_tokens": 2000, "image_tokens": 7}], id="openai-3")
        after = json.loads(self.path.read_text(encoding="utf-8"))["connections"]["openai-3"]
        self.assertEqual((after["颜色"], after["models"][0]["批注"], after["models"][0]["context_tokens"]), ("蓝", "别丢", 2000))

    def test_what_the_reader_cleared_stays_unknown(self) -> None:
        """他把官方型号的一格清成不知道：以后一直是不知道，不拿程序带的数填回去。"""
        saved = self.saved()
        saved["connections"]["anthropic"]["models"][0].update(context_tokens=500_000, image_tokens=None, basis="你填的",
                                                              **{"from": {"context_tokens": "reader", "image_tokens": "reader"}})
        self.put(saved)
        seen = lambda: [c.fact("anthropic/claude-opus-5-6")[k] for k in ("context_tokens", "max_output_tokens", "image_tokens", "thinking", "trust")]  # noqa: E731
        self.assertEqual(seen(), [500_000, 128_000, None, "effort_low", "reader"])
        c.set_rates("anthropic/claude-later", RATES)
        self.assertEqual(seen(), [500_000, 128_000, None, "effort_low", "reader"])

    def test_a_break_in_the_middle_leaves_the_file(self) -> None:
        raw = self.put(self.saved())
        for at in ("fsync", "replace"):
            with self.subTest(at), mock.patch.object(c.os, at, side_effect=OSError("断电")), self.assertRaises(OSError):
                c.set_rates("openai-3/vendor/m", {"input": "2"})
            self.assertEqual(self.path.read_bytes(), raw)
            self.assertEqual([x.name for x in c.home().iterdir() if x.suffix == ".tmp"], [])

    def test_another_format_a_broken_file_and_clashing_names_are_left_alone(self) -> None:
        """格式 1 是从前的样子：照实说读不了，原文件一个字节不动，不当成空表盖掉。"""
        saved = self.saved()
        saved["connections"]["openai-3"]["models"] *= 2
        lost, odd = self.saved(), self.saved()
        lost["connections"]["openai-3"]["models"][0]["from"] = {"thinking": "update"}  # 说改过这一项，又没有这一项
        odd["connections"]["openai-3"]["models"][0].update({"thinking": "level_low", "from": {"thinking": "update"}})  # 别家的做法
        first = {"version": 1, "next": 2, "connections": {"openai-1": {"label": "中转", "protocol": "openai", "base": BASES["openai"], "models": [
            {"name": "vendor/m", "sees_images": True, "context_tokens": 1000, "max_output_tokens": None, "image_tokens": 7, "basis": "你填的"}]}}, "rates": {}}
        for name, data, words in (("从前", first, "格式 1.*读不了"), ("未来", {**self.saved(), "version": 3}, "不是这个版本的程序写的"),
                                  ("半截", b'{"version": 2, "nex', "读不出来"), ("缺项", lost, "读不出来"), ("做法不对", odd, "读不出来"),
                                  ("重名", saved, "vendor/m"), ("重复键", b'{"version": 2, "version": 2, "next": 1, "connections": {}, "rates": {}}', "读不出来")):
            with self.subTest(name):
                raw = self.put(data)
                for act in (c.listed, lambda: c.save("x", "openai", BASES["openai"], []), lambda: c.fact("openai-3/vendor/m"),
                            lambda: c.set_rates("openai-1/vendor/m", {"input": "1"}), lambda: c.remove("openai-1")):
                    with self.assertRaisesRegex(c.ConnectionProblem, words):
                        act()
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertEqual(sorted(x.name for x in c.home().iterdir()), sorted([c.FILE, c.LOCK]))


if __name__ == "__main__":
    unittest.main()
