"""真连接办一整本书：真命令、真出图、真序列化，只有传输和钥匙是假的。和模拟连接办的同一本比正文、次数。

回件借样书的回件册现答，所以用的 PDF 就是海港小书；命令走的是“任意 PDF ＋ --型号 deepseek/deepseek-flash”那条路，不认样书。
独有的检错是真连接从委托一路到网页的接线，和钥匙不落进书夹、网页、子进程命令行。预计 25 秒左右。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import ANSWERS
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from tests import api_wires as w
from xinyiju import book_app, connections, credentials, plan as plans, workbench
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.credentials import Secret

BOOK = next(b for b in ANSWERS.values() if b.name == "海港小书")
REF = "deepseek/deepseek-flash"


def frames(html: str) -> list[str]:
    """正文和原注，一段一段的原样：锚点、段号、字、原文、原页都在里面。"""
    return re.findall(r'(?s)<(?:section|figure) class="seg[^"]*" id="s-\d+".*?\n</(?:section|figure)>', html)


class Answering(ApiConnector):
    """照样书的回件册答；答以前先核发出去的正文确实是这一件。"""

    asking = threading.local()  # 几个帮手同时发，各答各的

    def send_guarded(self, request, gate):
        self.asking.request, self._transport.answer = request, self.answer
        return super().send_guarded(request, gate)

    @classmethod
    def answer(cls, body: bytes) -> bytes:
        request = cls.asking.request
        assert json.loads(body)["messages"][0]["content"].startswith(request.format_instructions)
        return w.ds(BOOK.reply(request), prompt=2000, output=500)


class TestRealBook(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("real_book_")
        self.addCleanup(rmtree_safe, self.root)
        patcher = mock.patch.dict(os.environ, {"USERPROFILE": str(self.root / "家"), "HOME": str(self.root / "家"), "XINYIJU_HOME": str(self.root / "设置")})
        patcher.start()
        self.addCleanup(patcher.stop)
        cache_page_rendering(self)
        self.pdf = self.root / "我自己的书.pdf"
        self.pdf.write_bytes(BOOK.pdf)
        self.wire = w.ApiWire()
        self.key: str | None = w.FAKE_KEY
        self.shelf = self.root / "书架"
        self.shelf.mkdir()

    def tell(self, *argv, code: int, real: bool = True) -> str:
        def link():
            return Answering(key=lambda fact: Secret(self.key) if self.key else None, services=plans.services, rates=connections.rates,
                             transport=self.wire)

        seams = book_app.Seams(api_connector=link, foundation_config=FoundationConfig(uncertain_wait_seconds=10.0)) if real else None
        got, said = f.command(*argv, seams=seams)
        self.assertEqual(got, code, said)
        return said

    def confirm(self, book: Path, *asked: str, code: int, real: bool = True) -> str:
        said = self.tell(*asked[:1], book, *asked[1:], code=0, real=real)
        line = [x for x in said.splitlines() if "--码" in x][-1]
        self.tell(*f.spoken_args(line), code=code, real=real)
        return said

    def finish(self, book: Path, source: object, *how: str, real: bool) -> str:
        self.tell("委托", source, book, "--试读", 1, *how, *(["--批处理", "都即时"] if real else []), code=7, real=real)
        self.confirm(book, "开工单", code=7, real=real)
        self.confirm(book, "报价", "--缺页", "照做", code=0, real=real)
        return (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")

    def test_any_pdf_to_the_web_like_the_fake_one(self) -> None:
        book = self.shelf / "真的"
        self.assertIn("最多准用多少 Token", self.tell("委托", self.pdf, book, "--型号", REF, code=2))
        self.assertIn("不能看图", self.tell("委托", self.pdf, book, "--型号", "deepseek/deepseek-v4-pro", "--上限", "2M", code=2))
        other = self.root / "别的.pdf"
        other.write_bytes(b"%PDF-")
        self.assertIn("只能用模拟服务", self.tell("委托", other, book, code=2))
        self.tell("委托", other, book, "--型号", REF, "--上限", "2M", code=2)  # 打不开的也不建书
        self.assertFalse(book.exists())

        # 没有钥匙：停在发送以前，一个 Token 没占；看进度不受影响；填上再继续就往下办
        self.key = None
        said = self.tell("委托", self.pdf, book, "--型号", REF, "--上限", "2M", "--试读", 1, "--批处理", "都即时", code=3)
        self.assertIn("现在没有 API 密钥", said)
        self.assertEqual((self.wire.opened, f.attempts(book)), (0, {}))
        said = self.tell("进度", book, code=0)
        self.assertIn("账上：0 Token（已结清 0 Token，上限 2,000,000 Token，还能用 2,000,000 Token；按各家响应报告的用量记录，费用以各家账单为准）", said)
        self.key = w.FAKE_KEY
        self.tell("继续", book, code=7)

        # 单子上全是 Token，上限还是读者写的那个，不替他往上提
        said = self.confirm(book, "开工单", "--上限", "3M", code=7)
        for words in ("累计上限（含已用）：3,000,000 Token", "费用以各家账单为准", "--上限 "):
            self.assertIn(words, said)
        said = self.confirm(book, "报价", "--缺页", "照做", code=0)
        self.assertIn("3,000,000 Token", said)
        self.assertNotIn("模拟", said)
        html = (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")

        fake = self.shelf / "样书"
        fake_html = self.finish(fake, "海港小书", real=False)
        sample = "。这是样书，译文是模拟的，不是真译稿"
        self.assertEqual((html.count(sample), fake_html.count(sample)), (0, 1))
        self.assertTrue(frames(html))
        self.assertEqual(frames(html), frames(fake_html))
        ours, theirs = f.attempts(book), f.attempts(fake)
        # 真连接几件同时发、模拟的一件件发：先后不同，办了哪些、各怎样结账一样
        self.assertEqual(sorted(v[:4] for v in ours.values()), sorted(v[:4] for v in theirs.values()))
        self.assertEqual(len(self.wire.sent), len(ours))
        self.assertEqual({v[4] for v in ours.values()}, {2000 + 500})
        said = self.tell("进度", book, code=0)
        self.assertIn(f"账上：{len(ours) * 2500:,} Token", said)
        self.assertNotIn("收件记录", said)
        self.assertIn("账都在书里", self.tell("停止", book, code=0))

        for path in (p for p in book.rglob("*") if p.is_file()):
            self.assertFalse(w.FAKE_KEY.encode() in path.read_bytes(), path.name)
        for s in self.wire.sent:
            for inner in (str(self.root), self.root.name, "originals", "att_", "check_data", w.FAKE_KEY):
                self.assertNotIn(json.dumps(inner)[1:-1], s["body"].decode("ascii"))

    def test_the_bench_hands_the_key_through_a_pipe_only(self) -> None:
        """工作台内存里的钥匙：真起子进程，命令行和环境里都没有，子进程收得到。"""
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        other = connections.OFFICIAL["anthropic"]
        slots = {"deepseek": w.FAKE_KEY, credentials.slot("anthropic", other["base"]): w.FAKE_KEY + "two"}
        unused = credentials.slot("openai", connections.OFFICIAL["openai"]["base"])
        for name, key in (*slots.items(), (unused, w.FAKE_KEY + "three")):
            self.addCleanup(credentials.hold, name, None)
            credentials.hold(name, credentials.check(key, name))
        started: list = []
        real_popen = subprocess.Popen

        def popen(argv, **how):
            started.append((argv, how))
            probe = ("import sys, json; sys.path.insert(0, 'src'); from xinyiju import book_app, credentials;"
                     "book_app._App.engage = lambda app, args: app.say(json.dumps({k: v.reveal()[::-1] for k, v in credentials._held.items()})) or 0;"
                     "raise SystemExit(book_app.main(sys.argv[1:]))")
            return real_popen([sys.executable, "-c", probe, *argv[2:]], **how)

        desk.picked = {"id": "p", "paths": [self.pdf], "name": "x.pdf", "pages": 8, "format": "pdf", "pdf": BOOK.pdf}
        plan = {"default": "anthropic/claude-sonnet-5-6", "processes": {"translate": "deepseek/deepseek-v4-pro"}, "second": ""}
        with mock.patch.object(workbench.subprocess, "Popen", popen):
            asked = {"pdf": "p", "cap": "1.5M", "trial": 1, "plan": plan}
            desk.do({"action": "sign", "sheet": "opening", "token": desk.ask({"what": "opening_deal", "title": "书", "folder": "新书", **asked})["token"], "title": "书", "folder": "新书", **asked})
        ((argv, how),) = started
        self.assertEqual(argv[2:], ["委托", str(self.pdf), str(self.shelf / "新书"), "--试读", "1", "--书名=书", "--上限=1.5M", "--型号=anthropic/claude-sonnet-5-6",
                                    "--更强型号=不用", "--工序型号", "translate=deepseek/deepseek-v4-pro", credentials.PIPE_FLAG])
        self.assertFalse(any(w.FAKE_KEY in str(x) for x in (*argv, *how["env"].items())))
        job = desk.jobs["新书"][0]
        job.process.wait(60)
        # 派单用得着的两把都到了，用不着的那一把没有递
        self.assertEqual((json.loads(job.facts()["said"]), job.facts()["code"]), ({k: v[::-1] for k, v in slots.items()}, 0))
        with self.assertRaisesRegex(workbench.Refused, "请填写累计最多准用多少 Token"):
            bare = {"pdf": "p", "trial": 1, "plan": plan}
            desk.do({"action": "sign", "sheet": "opening", "token": desk.ask({"what": "opening_deal", "folder": "又一本", **bare})["token"], "title": "", "folder": "又一本", **bare})
        with self.assertRaisesRegex(workbench.Refused, "先点选"):
            desk.do({"action": "sign", "sheet": "opening", "token": "0" * 12, "pdf": "猜的", "title": "", "folder": "又一本", "cap": "1", "plan": plan})


if __name__ == "__main__":
    unittest.main()
