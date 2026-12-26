"""真连接办一整本书：真命令、真出图、真序列化，只有传输和钥匙是假的。和模拟连接办的同一本比成品、次数。

回件借样书的回件册现答，所以用的 PDF 就是海港小书；命令走的是“任意 PDF ＋ --连接 deepseek”那条路，不认样书。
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
from tests.x_deepseek import FAKE_KEY, FakeWire, connector, reply
from tests import old_link, old_price
from xinyiju import book_app, connections, credentials, deepseek, workbench
from xinyiju.config import FoundationConfig

BOOK = next(b for b in ANSWERS.values() if b.name == "海港小书")


class Answering(old_link.DeepSeekConnector):
    """照样书的回件册答；答以前先核发出去的正文确实是这一件。"""

    asking = threading.local()  # 几个帮手同时发，各答各的

    def send_guarded(self, request, gate):
        self.asking.request, self._transport.answer = request, self.answer
        return super().send_guarded(request, gate)

    @classmethod
    def answer(cls, body: dict) -> bytes:
        request = cls.asking.request
        assert body["messages"][0]["content"].startswith(request.format_instructions)
        return reply(BOOK.reply(request), prompt=2000, output=500)


class TestRealBook(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("real_book_")
        self.addCleanup(rmtree_safe, self.root)
        patcher = mock.patch.dict(os.environ, {"USERPROFILE": str(self.root / "家"), "HOME": str(self.root / "家"), "XINYIJU_HOME": str(self.root / "设置")})
        patcher.start()
        self.addCleanup(patcher.stop)
        cache_page_rendering(self)
        old_price.install(self)
        self.pdf = self.root / "我自己的书.pdf"
        self.pdf.write_bytes(BOOK.pdf)
        self.wire = FakeWire()
        self.key: str | None = FAKE_KEY
        self.shelf = self.root / "书架"
        self.shelf.mkdir()

    def tell(self, *argv, code: int, real: bool = True) -> str:
        def link():
            made = connector(self.wire, key=self.key)
            return Answering(key=made._key, transport=self.wire, clock=made._clock)

        seams = book_app.Seams(api_connector=link, foundation_config=FoundationConfig(uncertain_wait_seconds=10.0)) if real else None
        with mock.patch.object(book_app._App, "engage", old_price.engage if real else book_app._App.engage):
            got, said = f.command(*argv, seams=seams)
        self.assertEqual(got, code, said)
        return said

    def confirm(self, book: Path, *asked: str, code: int, real: bool = True) -> str:
        said = self.tell(*asked[:1], book, *asked[1:], code=0, real=real)
        line = [x for x in said.splitlines() if "--码" in x][-1]
        self.tell(*f.spoken_args(line), code=code, real=real)
        return said

    def finish(self, book: Path, source: object, *how: str, real: bool) -> str:
        self.tell("委托", source, book, "--试读", 1, *how, code=7, real=real)
        self.confirm(book, "开工单", code=7, real=real)
        self.confirm(book, "报价", "--缺页", "照做", code=0, real=real)
        return (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")

    def test_any_pdf_to_the_web_like_the_fake_one(self) -> None:
        book = self.shelf / "真的"
        self.assertIn("最多准花多少元", self.tell("委托", self.pdf, book, "--连接", "deepseek", code=2))
        self.assertIn("看不了原页图", self.tell("委托", self.pdf, book, "--连接", "deepseek", "--上限", 1, "--型号", "deepseek-v4-pro", code=2))
        other = self.root / "别的.pdf"
        other.write_bytes(b"%PDF-")
        self.assertIn("只有假模型", self.tell("委托", other, book, code=2))
        self.tell("委托", other, book, "--连接", "deepseek", "--上限", 1, code=2)  # 打不开的也不建书
        self.assertFalse(book.exists())

        # 没有钥匙：停在发送以前，一分没占；看进度不受影响；填上再继续就往下办
        self.key = None
        said = self.tell("委托", self.pdf, book, "--连接", "deepseek", "--上限", "0.5", "--试读", 1, code=3)
        self.assertIn("现在没有钥匙", said)
        self.assertEqual((self.wire.opened, f.attempts(book)), (0, {}))
        said = self.tell("进度", book, code=0)
        self.assertIn("账上：0 元（已结清 0 元，上限 0.5 元，还能用 0.5 元；真钱，按回件的用量推算，不是厂家实扣）", said)
        self.key = FAKE_KEY
        self.tell("继续", book, code=7)

        # 单子上全是元，上限还是读者先前写的那个，不替他往上提
        said = self.confirm(book, "开工单", "--上限", "3.25", code=7)
        for words in ("授权上限（连已经花掉的）：3.25 元", "这是估算，不是厂家实扣", "--上限 3.25"):
            self.assertIn(words, said)
        said = self.confirm(book, "报价", "--缺页", "照做", code=0)
        self.assertIn("：3.25 元", said)
        self.assertNotIn("模拟", said)
        html = (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")

        fake = self.shelf / "样书"
        fake_html = self.finish(fake, "海港小书", real=False)
        strip = lambda text: re.sub(r"<title>.*?</title>|<h1>.*?</h1>", "", text)  # noqa: E731
        sample = "。这是样书，译文是模拟的，不是真译稿"  # 真书和样书的网页只差这一句
        self.assertEqual((html.count(sample), fake_html.count(sample)), (0, 1))
        self.assertEqual(strip(html), strip(fake_html.replace(sample, "")))
        ours, theirs = f.attempts(book), f.attempts(fake)
        # 真连接几件同时发、模拟的一件件发：先后不同，办了哪些、各怎样结账一样
        self.assertEqual(sorted(v[:4] for v in ours.values()), sorted(v[:4] for v in theirs.values()))
        self.assertEqual(len(self.wire.sent), len(ours))
        self.assertEqual({v[4] for v in ours.values()}, {2000 * 1 + 500 * 4})  # 周日空闲价
        said = self.tell("进度", book, code=0)
        self.assertIn(f"账上：{len(ours) * 0.004:g} 元", said)
        self.assertNotIn("收件记录", said)
        self.assertIn("账都在书里", self.tell("停止", book, code=0))

        for path in (p for p in book.rglob("*") if p.is_file()):
            self.assertFalse(FAKE_KEY.encode() in path.read_bytes(), path.name)
        for s in self.wire.sent:
            for inner in (str(self.root), self.root.name, "originals", "att_", "check_data", FAKE_KEY):
                self.assertNotIn(json.dumps(inner)[1:-1], s["body"].decode("ascii"))

    def test_the_bench_hands_the_key_through_a_pipe_only(self) -> None:
        """工作台内存里的钥匙：真起子进程，命令行和环境里都没有，子进程收得到。"""
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        other = connections.OFFICIAL["anthropic"]
        slots = {"deepseek": FAKE_KEY, credentials.slot("anthropic", other["base"]): FAKE_KEY + "two"}
        unused = credentials.slot("openai", connections.OFFICIAL["openai"]["base"])
        for name, key in (*slots.items(), (unused, FAKE_KEY + "three")):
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
        self.assertFalse(any(FAKE_KEY in str(x) for x in (*argv, *how["env"].items())))
        job = desk.jobs["新书"][0]
        job.process.wait(60)
        # 派单用得着的两把都到了，用不着的那一把没有递
        self.assertEqual((json.loads(job.facts()["said"]), job.facts()["code"]), ({k: v[::-1] for k, v in slots.items()}, 0))
        with self.assertRaisesRegex(workbench.Refused, "先写这一次累计最多准用多少 Token"):
            bare = {"pdf": "p", "trial": 1, "plan": plan}
            desk.do({"action": "sign", "sheet": "opening", "token": desk.ask({"what": "opening_deal", "folder": "又一本", **bare})["token"], "title": "", "folder": "又一本", **bare})
        with self.assertRaisesRegex(workbench.Refused, "先点选"):
            desk.do({"action": "sign", "sheet": "opening", "token": "0" * 12, "pdf": "猜的", "title": "", "folder": "又一本", "cap": "1", "plan": plan})


if __name__ == "__main__":
    unittest.main()
