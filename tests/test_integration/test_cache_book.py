"""同一本书原样办一遍、用缓存办一遍：真命令、真报文，发到本机回环；命中由假服务照官方写明的规矩演，不是真命中。

核对只认假服务实收的原始请求和它自己报的用量：除了那一处标记，请求一字不差；成书一字不差；钱和手算逐纳元相等。预计 40 秒左右。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import unittest
from collections import Counter
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests import money_by_hand as hand
from tests import offline_service
from tests.test_integration.test_api_book import KEYS, ApiBookCase
from xinyiju import api_connector, book_app, cache_policy, connections, credentials, money_guard as mg, workbench
from xinyiju.storage import BookStore

REF = "anthropic/claude-opus-5-6"
OFFICIAL = connections.OFFICIAL["anthropic"]["base"]


class Arrivals(list):
    """记下每一件是什么时候到的。"""

    def __init__(self) -> None:
        super().__init__()
        self.at: list[float] = []

    def append(self, item: Any) -> None:
        self.at.append(time.monotonic())
        super().append(item)


class Keeps:
    """会缓存的假服务：标记正好在说明末尾、够 512、前缀逐字相同、那一件在这一件到达以前已经开始回话、隔不到五分钟，才算读到。"""

    def __init__(self, received: Arrivals) -> None:
        self.received, self.kept, self.lock, self.told = received, {}, threading.Lock(), {}
        self.real = offline_service.reply_of

    def __call__(self, material: dict[str, Any], text: str, do: str, number: int, fee: Any = None) -> bytes:
        reply = json.loads(self.real(material, text, do, number, fee))
        body = json.loads(self.received[number - 1]["body"])
        words, system = hand.system_of(body), body["system"]
        size = sum(ord(c) > 127 for c in words) + -(-sum(ord(c) < 128 for c in words) // 2)
        rest = len(body["messages"][0]["content"] if isinstance(body["messages"][0]["content"], str) else body["messages"][0]["content"][0]["text"]) // 3 + 3330 * len(material["images"])
        read = write = 0
        if isinstance(system, list) and system[-1].get("cache_control") == {"type": "ephemeral", "ttl": "5m"} and size >= 512:
            key = hashlib.sha256(json.dumps([body["model"], body.get("output_config"), words]).encode()).hexdigest()
            with self.lock:
                ready = self.kept.get(key)
                if ready is not None and ready <= self.received.at[number - 1] < ready + 300:
                    read = size
                else:
                    write = size
                self.kept[key] = min(ready or 10**12, time.monotonic())
        reply["usage"] = {"input_tokens": rest + (0 if read or write else size), "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
                          "cache_creation": {"ephemeral_5m_input_tokens": write, "ephemeral_1h_input_tokens": 0}, "output_tokens": len(text) // 2 + 1,
                          "service_tier": "standard", "inference_geo": "global"}
        self.told[number] = reply["usage"]
        return json.dumps(reply).encode()


def bare(raw: dict[str, Any]) -> str:
    """去掉那一处标记以后的整个请求。"""
    body = json.loads(raw["body"])
    return json.dumps({**body, "system": hand.system_of(body)}, sort_keys=True)


class TheSameBookTwice(ApiBookCase):
    def setUp(self) -> None:
        super().setUp()
        connections.set_rates(REF, hand.PRICE)
        slot = credentials.slot("anthropic", OFFICIAL)
        credentials.hold(slot, credentials.check(KEYS["甲家"], slot))
        self.addCleanup(credentials.hold, slot, None)
        real = api_connector.ApiTransport.open
        turn = mock.patch.object(api_connector.ApiTransport, "open", lambda link, fact: real(link, {**fact, "base": self.service.url + "/v1"}))  # 官方地址一律改接本机
        turn.start()
        self.addCleanup(turn.stop)

    def make(self, name: str, *cache: str) -> tuple[Any, Arrivals, Keeps]:
        self.service.received = seen = Arrivals()
        self.service._numbers = iter(range(1, 10**6))
        keeps, book = Keeps(seen), self.shelf / name
        with mock.patch.object(offline_service, "reply_of", keeps):
            said = self.tell("委托", self.pdf, book, "--型号", REF, "--上限", "9M", "--金额", "60", "--试读", 1, *cache, "--批处理", "都即时", code=7)
            self.assertIn("各道工序交给谁", said)
            self.after_trial(name)
            self.confirm(book, "开工单", "--上限", "9M", code=7)
            self.confirm(book, "报价", "--缺页", "照做", code=0)
        return book, seen, keeps

    def after_trial(self, name: str) -> None:
        """试读以后的单子：建议照试读的结果重看过，变了哪几道说得出；看单子不发，也不改派单。"""
        sent = len(self.service.received)
        deal = workbench.Desk(workbench.Shelf(self.shelf)).ask({"what": "deal", "book": name})
        json.dumps(deal, ensure_ascii=False)
        rows = {r["process"]: r for r in deal["advice"]["rows"]}
        self.assertEqual([p["model"] for p in deal["advice"]["traits"]["trial"]["pages"]], [REF])
        self.assertEqual({r["current"] for r in rows.values()}, {REF})
        for x in deal["advice"]["changed"]:
            self.assertNotEqual(x["before"], x["after"])
        self.assertTrue(deal["cache"]["can"])
        self.assertEqual(len(self.service.received), sent)

    def account(self, book: Any, seen: Arrivals, keeps: Keeps) -> int:
        """产品的账和手算的账；手算只看假服务自己报的用量。"""
        store = BookStore.open_book(book)
        self.addCleanup(store.close)
        found = mg.tally(mg.ledger(store), [], "USD")
        by_hand = sum(hand.settled(u) for u in keeps.told.values())
        self.assertEqual((found.spent, found.held, len(keeps.told)), (by_hand, 0, len(seen)))
        self.happened = cache_policy.happened(store)
        return by_hand

    def test_same_words_same_book_less_money(self) -> None:
        plain, seen, keeps = self.make("原样", "--缓存", "不用")
        cost = self.account(plain, seen, keeps)
        self.assertEqual((self.happened, sum(b'"cache_control":' in s["body"] for s in seen)), ([], 0))
        cached, seen2, keeps2 = self.make("缓存")  # 不提就是用
        cost2 = self.account(cached, seen2, keeps2)

        self.assertEqual(Counter(map(bare, seen)), Counter(map(bare, seen2)))  # 件数、说明、材料、图、次序、输出封顶都一样
        marked = [s for s in seen2 if b'"cache_control":' in s["body"]]
        self.assertTrue(marked)
        self.assertEqual([n for n in Counter(hand.system_of(json.loads(s["body"])) for s in marked).values() if n < 2], [])  # 带了断点的说明，后面都确有一件照着问
        for s in marked:
            body = json.loads(s["body"])
            self.assertEqual((len(body["system"]), body["system"][0]["cache_control"], s["body"].count(b'"cache_control":')), (1, {"type": "ephemeral", "ttl": "5m"}, 1))
        pages = [(b / "web" / "v0001" / "index.html").read_bytes() for b in (plain, cached)]
        self.assertEqual(*(hashlib.sha256(p).hexdigest() for p in pages))

        read, write = (sum(u[k] for u in keeps2.told.values()) for k in ("cache_read_input_tokens", "cache_creation_input_tokens"))
        self.assertGreater(read, 0)
        self.assertEqual(cost - cost2, read * 3800 - write * 1000)  # 读一个省 4−0.2，写一个多 5−4，每百万
        self.assertEqual((sum(r["read"] for r in self.happened), sum(r["written"] for r in self.happened), sum(r["marked"] for r in self.happened)), (read, write, len(marked)))
        print(f"\n原样 {mg.text(cost)}，缓存 {mg.text(cost2)}，差 {mg.text(cost - cost2)}；{len(seen2)} 件里带标记 {len(marked)} 件，写 {write}，读 {read}")

    def test_the_sheets_tell_it_before_anything_is_sent(self) -> None:
        """头一张单子就摆出建议和缓存；看多少次、改选、不点，都一件不发；另一本书不受影响。"""
        self.service.received = seen = Arrivals()
        said = self.tell("先收着", self.pdf, self.shelf / "先看", code=0)
        self.assertIn("只存在本机，没有发送", said)
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        sonnet = "anthropic/claude-sonnet-5-6"
        connections.set_rates(sonnet, {k: str(float(v) / 2) for k, v in hand.PRICE.items()})
        ask = {"what": "opening_deal", "book": "先看", "trial": 1, "cap": "3M", "plan": {"default": REF}}
        first = desk.ask(ask)
        json.dumps(first, ensure_ascii=False)
        self.assertEqual((first["cache"]["on"], first["cache"]["can"], first["cache"]["choice"]), (True, True, "on"))
        self.assertTrue(all(float(s["worst"]) < 0 < float(s["best"]) for s in first["cache"]["saving"]) and first["cache"]["saving"])  # 两头的估计照写
        self.assertEqual(desk.ask({**ask, "plan": {"default": REF, "cache": "on"}})["token"], first["token"])
        self.assertTrue(first["advice"]["sends_nothing"])
        self.assertEqual({r["current"] for r in first["advice"]["rows"]}, {REF})
        other = desk.ask({**ask, "plan": {"default": REF, "processes": {"translate": sonnet}, "cache": "on"}})
        rows = {r["process"]: r["current"] for r in other["advice"]["rows"]}
        self.assertEqual((rows["translate"], rows["transcribe"], other["cache"]["choice"]), (sonnet, REF, "on"))
        off = desk.ask({**ask, "plan": {"default": REF, "cache": "off"}})
        self.assertEqual(off["cache"]["choice"], "off")
        self.assertEqual(len({x["token"] for x in (first, other, off)}), 3)  # 选得不一样，码就不一样
        self.assertEqual(desk.ask(ask)["token"], first["token"])
        with self.assertRaises(workbench.Refused):
            desk.ask({**ask, "plan": {"default": REF, "cache": "1h"}})
        self.assertEqual(len(seen), 0)


if __name__ == "__main__":
    unittest.main()
