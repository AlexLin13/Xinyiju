"""八页自制书《潮磨札记》和模拟服务：书造得对不对、剧本照不照办、整本真走一遍两端对不对得上。

预期全在 tests/fixtures/bonfire_book/答案.json 里手写；这里不从产品的结果反抄。整线那条约 15 秒。
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import unittest
from pathlib import Path

import pypdfium2

from tests import bonfire_ledger, bonfire_pdf
from tests.bonfire_answers import BOOK, HOME, tide_mill
from tests.helpers import make_temp_dir, rmtree_safe
from tests.offline_service import OfflineService, Play, PlayError
from tests.test_integration.test_api_book import ApiBookCase
from xinyiju.d_deliver import read_snapshot
from xinyiju.storage import BookStore

WANT = BOOK.data["期望"]


def _plain(text: str) -> str:
    return "".join(re.sub(r"\[\[注:([^\]]+)\]\]", r"\1", text).split())


class TheBookItself(unittest.TestCase):
    def test_pdf_is_the_same_every_time_and_prints_what_the_answers_say(self) -> None:
        """两处各写各的：PDF 脚本印的字，和答案里的逐页照录，用现成的 PDF 库读出字来比，不经产品。"""
        self.assertEqual(bonfire_pdf.make(), BOOK.pdf)
        doc = pypdfium2.PdfDocument(BOOK.pdf)
        self.addCleanup(doc.close)
        self.assertEqual(len(doc), WANT["页数"])
        for n, page in enumerate(doc, start=1):
            printed = "".join(page.get_textpage().get_text_range().split())
            for block in BOOK.data["照录"][f"p{n}"]:
                text = _plain(block["text"])
                if block["role"] == "原注":
                    text = block["note_no"] + text
                self.assertEqual(printed.count(text) >= 1, True, (n, block["text"][:40]))
                printed = printed.replace(text, "", 1)
            self.assertEqual(printed, "", n)  # 印了的也没有漏抄

    def test_plays_on_disk_all_read(self) -> None:
        plays = sorted((HOME / "剧本").glob("*.json"))
        self.assertGreaterEqual(len(plays), 12)
        for path in plays:
            told = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(Play(told).name, path.stem)
        with self.assertRaisesRegex(PlayError, "第 1 条"):
            Play({"名称": "错的", "条目": [{"做": "乱来"}]})


class ThePlays(unittest.TestCase):
    """直接照 openai 写法往服务里发，不经产品：剧本说做什么就做什么，收件簿照实记。"""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("play_")
        self.addCleanup(rmtree_safe, self.tmp)

    def ask(self, service: OfflineService, *units: str, method: str = "POST", path: str = "/v1/chat/completions", body: object = None):
        text = "这次要办的单位（units）和材料（materials）：\n" + json.dumps({"units": [
            {"unit_id": f"U{n:04d}", "payload": {"source_text": words}} for n, words in enumerate(units, start=1)], "materials": {"style": "平实。"}}, ensure_ascii=False)
        told = body if body is not None else {"model": "m", "messages": [
            {"role": "system", "content": "工序：翻译（translate，第 1/1 步：按段交回译文与新名字）。"}, {"role": "user", "content": text}]}
        link = http.client.HTTPConnection("127.0.0.1", service.port, timeout=10)
        try:
            link.request(method, path, json.dumps(told, ensure_ascii=False).encode() if method == "POST" else None)
            got = link.getresponse()
            return got.status, json.loads(got.read() or b"null")
        finally:
            link.close()

    def test_every_act(self) -> None:
        two = ("The key is on the same nail.", "By Hannah Corrie")
        acts = [{"做": "未受理", "状态": 402}, {"做": "已计费失败"}, {"做": "已计费失败", "样子": "503"}, {"做": "矛盾回件"},
                {"做": "矛盾回件", "样子": "用量对不上"}, {"做": "漏一件"}, {"做": "坏件"}, {"做": "失联", "秒": 0.05}]
        play = {"名称": "全套", "条目": [{"工序": "translate", "第几件": 1, **a} for a in acts]}
        # 每条只管“合得上的第一件”：前一条用掉以后，下一件才轮到下一条
        with OfflineService(tide_mill, log=self.tmp / "实收", play=play) as service:
            got = [self.ask(service, *two) for _ in acts[:-1]]
            with self.assertRaises((http.client.RemoteDisconnected, ConnectionError)):
                self.ask(service, *two)
            good = self.ask(service, *two)
        self.assertEqual([s for s, _ in got], [402, 200, 503, 400, 200, 200, 200])
        self.assertNotIn("usage", got[0][1])
        self.assertEqual((got[1][1]["choices"][0]["finish_reason"], got[1][1]["usage"]["prompt_tokens"]), ("content_filter", 3600))
        self.assertEqual((got[2][1]["usage"]["input_tokens"], got[3][1]["usage"]["input_tokens"]), (3600, 3600))
        self.assertEqual(got[4][1]["usage"]["total_tokens"], 3600 + 700 + 7)
        self.assertEqual([len(json.loads(r[1]["choices"][0]["message"]["content"])["segments"]) for r in (got[5], good)], [1, 2])
        self.assertEqual([s["translation"] for s in json.loads(good[1]["choices"][0]["message"]["content"])["segments"]], ["钥匙还挂在那颗钉子上。", "汉娜·科里著"])
        self.assertEqual(good[1]["usage"], {"prompt_tokens": 3600, "completion_tokens": 700, "total_tokens": 4300})
        kept = bonfire_ledger.heard(self.tmp / "实收")
        self.assertEqual([k["做"] for k in kept.values()], [a["做"] for a in acts] + ["正常"])
        self.assertEqual({k["回了"] for k in kept.values()}, {True})
        self.assertEqual(kept[8]["状态"], None)
        with OfflineService(tide_mill, log=self.tmp / "实收") as again:  # 重开以后接着数，回件号不重
            self.assertEqual(self.ask(again, *two)[1]["id"], "chatcmpl-off-10")

    def test_order_is_ours_and_the_play_can_change(self) -> None:
        path = self.tmp / "剧本.json"
        path.write_text(json.dumps({"名称": "扣着", "条目": [{"做": "等放行"}]}, ensure_ascii=False), encoding="utf-8")
        done: list[str] = []
        with OfflineService(tide_mill, play=path) as service:
            def one(words: str) -> None:
                self.ask(service, words)
                done.append(words)

            words = ("The key is on the same nail.", "By Hannah Corrie")
            threads = []
            for n, w in enumerate(words, start=1):
                threads.append(threading.Thread(target=one, args=(w,)))
                threads[-1].start()
                until = time.monotonic() + 5
                while len(service.held) < n and time.monotonic() < until:
                    time.sleep(0.01)
            self.assertEqual(self.ask(service, method="GET", path="/_play")[1]["等放行"], [1, 2])
            for number in (2, 1):  # 后来的先放
                self.assertEqual(self.ask(service, path="/_play/release", body={"号": number})[1], {"放行": [number]})
                threads[number - 1].join(5)
            self.assertEqual(done, [words[1], words[0]])
            path.write_text(json.dumps({"名称": "退回来", "条目": [{"做": "未受理"}]}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(self.ask(service, words[0])[0], 400)
            self.assertEqual(self.ask(service, path="/_play", body={"名称": "正常", "条目": []})[1], {"剧本": "正常"})
            self.assertEqual(self.ask(service, words[0])[0], 200)
            path.write_text("{坏的", encoding="utf-8")  # 读不通的剧本不照旧办
            with self.assertRaises((http.client.RemoteDisconnected, ConnectionError)):
                self.ask(service, words[0])


class TheWholeWay(ApiBookCase):
    """自选 PDF 从委托办到网页，命令是真的、报文是真的，只有对面那家是模拟的。"""

    book = BOOK  # type: ignore[assignment]

    def setUp(self) -> None:
        super().setUp()
        self.log = self.root / "实收"
        self.service.log = self.log
        self.log.mkdir()

    def finish(self, name: str) -> Path:
        book = self.shelf / name
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 2, "--批处理", "都即时", code=7)
        self.confirm(book, "开工单", "--上限", "3M", code=7)
        self.confirm(book, "报价", code=0)
        return book

    def test_eight_pages_to_a_page(self) -> None:
        book = self.finish("潮磨")
        told = bonfire_ledger.compare(book, self.log)
        self.assertEqual((told["problems"], told["占着没放的"], told["账上没有回件号的"]), ([], 0, []))
        self.assertEqual(told["服务报的用量合计"], told["账上实记合计"])
        fees = sum(sum(BOOK.data["费用"][k]) * n for k, n in told["各工序收了几件"].items())
        self.assertEqual(told["账上实记合计"], fees)

        store = BookStore.open_book(book)
        self.addCleanup(store.close)
        segments = read_snapshot(store)["segments"]
        self.assertEqual(len(segments), WANT["底本段数"])
        joined = next(s for s in segments if s["text"].startswith(WANT["跨页的段"]["开头"]))
        self.assertEqual((joined["pages"], WANT["跨页的段"]["接处"] in joined["text"]), (WANT["跨页的段"]["页"], True))
        self.assertEqual([(s["pages"], s["text"], s["belongs_to"]) for s in segments if s["role"] == "图"],
                         [([p["页"]], p["图说"], []) for p in WANT["没有归属的图"]])
        whole = "\n".join(s["text"] for s in segments)
        self.assertIn(WANT["否定和数字"]["原文"], whole)
        self.assertNotIn("forty-seven", whole)

        page = re.sub(r"<[^>]+>", "", (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8"))
        for words in (WANT["否定和数字"]["中文"], "租子在圣母领报节交", *(p["中文"] for p in WANT["没有归属的图"]), *(t["中文"] for t in WANT["目录"]),
                      WANT["作者"], "从前不会写字的人签名", "米迦勒节在九月二十九日", *BOOK.data["导读"]["paragraphs"]):
            self.assertIn(words, page)
        for words in ("坏了一袋", "报喜节", "叫作转头", "捕鳗人历书", "模拟"):
            self.assertNotIn(words, page)


if __name__ == "__main__":
    unittest.main()
