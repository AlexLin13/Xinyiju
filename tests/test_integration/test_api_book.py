"""新书从委托到网页：真命令、真报文，发给本机回环上的离线服务，内容照海港小书的回件册答。

默认一家（anthropic 写法），翻译另选一家（openai 兼容写法）。核对只认离线服务实收的原始请求、它自己报的用量、读者看得到的单子和网页。
预计 25 秒左右。
"""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import ANSWERS
from tests.helpers import cache_page_rendering, make_temp_dir, rmtree_safe
from tests.offline_answers import answering
from tests.offline_service import OfflineService
from xinyiju import book_app, connections, credentials, takeaway, workbench
from xinyiju.config import FoundationConfig
from xinyiju.storage import BookStore

BOOK = next(b for b in ANSWERS.values() if b.name == "海港小书")
KEYS = {"甲家": "sk" + "-fakeONENOTREAL0123456789abcdef", "乙家": "sk" + "-fakeTWONOTREAL0123456789abcdef"}


class ApiBookCase(unittest.TestCase):
    """两条本机连接：甲家 anthropic 写法能看图，乙家 openai 写法只办文字。钥匙只在内存里。"""

    book = BOOK

    def setUp(self) -> None:
        self.root = make_temp_dir("api_book_")
        self.addCleanup(rmtree_safe, self.root)
        env = {k: str(self.root / "家") for k in ("USERPROFILE", "HOME", "LOCALAPPDATA")} | {"XINYIJU_HOME": str(self.root / "设置")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        cache_page_rendering(self)
        vault = mock.patch.object(credentials, "load", side_effect=AssertionError("不许碰凭据管理器"))
        vault.start()
        self.addCleanup(vault.stop)
        self.heard: list = []
        self.trouble = lambda request: None  # 哪一件要坏成什么样
        self.service = OfflineService(answering(self.book, self.hear)).start()
        self.addCleanup(self.service.close)
        self.ref = {}
        for label, protocol, path, model, sees in (("甲家", "anthropic", "/v1", "see-1", True), ("乙家", "openai", "/v1", "text-1", False)):
            base = self.service.url + path
            cid = connections.save(label, protocol, base, [{"name": model, "sees_images": sees, "context_tokens": 400_000, "max_output_tokens": 64_000,
                                                            "image_tokens": 1600 if sees else None}])
            slot = credentials.slot(cid, base)
            credentials.hold(slot, credentials.check(KEYS[label], slot))
            self.addCleanup(credentials.hold, slot, None)
            self.ref[label] = f"{cid}/{model}"
        self.pdf = self.root / "我自己的书.pdf"
        self.pdf.write_bytes(self.book.pdf)
        self.shelf = self.root / "书架"
        self.shelf.mkdir()

    def hear(self, request):
        self.heard.append(request)
        return self.trouble(request)

    def tell(self, *argv, code: int) -> str:
        got, said = f.command(*argv, seams=book_app.Seams(foundation_config=FoundationConfig(uncertain_wait_seconds=0.2)))
        self.assertEqual(got, code, said)
        return said

    def confirm(self, book: Path, *asked: str, code: int) -> str:
        said = self.tell(asked[0], book, *asked[1:], code=0)
        self.tell(*f.spoken_args([x for x in said.splitlines() if "--码" in x][-1]), code=code)
        return said


class TestFromCommissionToThePage(ApiBookCase):
    def test_two_services_one_ledger(self) -> None:
        book = self.shelf / "真的"
        plan = ("--型号", self.ref["甲家"], "--工序型号", f"translate={self.ref['乙家']}", f"copyedit={self.ref['乙家']}")
        said = self.tell("委托", self.pdf, book, *plan, code=2)
        self.assertIn("最多准用多少 Token", said)
        self.assertIn("不能看图", self.tell("委托", self.pdf, book, "--型号", self.ref["乙家"], "--上限", "2M", code=2))
        self.assertFalse(book.exists())
        said = self.tell("委托", self.pdf, book, *plan, "--上限", "2M", "--试读", 1, "--批处理", "都即时", code=7)
        self.assertIn(f"127.0.0.1:{self.service.port}", said)  # 发出以前先说清发到哪里

        said = self.confirm(book, "开工单", "--上限", "3M", code=7)
        for words in ("累计上限（含已用）：3,000,000 Token", "建议上限", "费用以各家账单为准"):
            self.assertIn(words, said)
        self.assertRegex(said, r"整本办到成书还要 ?约?[0-9.]+[KM] 到 约?[0-9.]+[KM] Token")  # 这一张只办到定名，整本另说，给低高两头
        self.assertNotIn(" 元", said)
        # 报价时另选：校对改回甲家
        said = self.confirm(book, "报价", "--缺页", "照做", "--型号", self.ref["甲家"], "--工序型号", f"translate={self.ref['乙家']}", code=0)
        self.assertNotIn(" 元", said)

        # 办完了就不再说“预计还要”
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        shown = desk.look(book.name)
        self.assertEqual((shown["stage"], shown["account"]["expect_unsent"]), ("办完了", None))

        # 带走：没选地方就照实说没有存；存了的核过、同名另取、书里那一版不动；不许存进书自己的文件夹
        ask = {"action": "take_away", "book": book.name, "book_id": shown["book_id"], "version": "v0001", "content": "zh", "format": "epub"}
        away, web = self.root / "别处", book / "web" / "v0001"
        away.mkdir()
        published = lambda: {p.relative_to(web).as_posix(): p.read_bytes() for p in web.rglob("*") if p.is_file()}  # noqa: E731
        kept = published()
        with mock.patch.object(takeaway, "_chosen", side_effect=[None, away, away, book]):
            got = desk.do(ask)
            self.assertEqual((got["taken"], "没有保存" in got["said"], list(away.iterdir())), (None, True, []))
            for name in ("海港书 v0001 纯中文.epub", "海港书 v0001 纯中文（2）.epub"):
                got = desk.do(ask)
                self.assertEqual(Path(got["taken"]), away / name)
                self.assertIn("没有外链，断网也能看", got["checked"])
            with self.assertRaisesRegex(workbench.Refused, "自己的文件夹"):
                desk.do(ask)
        self.assertEqual(published(), kept)

        html = (book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")
        self.assertIn("第七页", BOOK.data["通书"]["notes"][0]["text"] + "第七页")
        self.assertIn("原书第 7 页", html)  # 没抄出来的那一页，成品里照实写明
        self.assertNotIn("模拟", html)

        # 每一道工序真发到了哪家，照实收的说
        went = {(r.process_name, r.protocol) for r in self.heard}
        self.assertIn(("translate", "openai"), went)
        self.assertEqual({p for p, protocol in went if protocol == "openai"}, {"translate"})
        for raw in self.service.received:
            mine, other = (KEYS["乙家"], KEYS["甲家"]) if raw["path"].endswith("completions") else (KEYS["甲家"], KEYS["乙家"])
            for key in (mine, other):
                self.assertNotIn(key.encode(), raw["body"])
            for inner in (str(self.root), self.root.name, "originals", "att_", "check_data"):
                self.assertNotIn(json.dumps(inner, ensure_ascii=False)[1:-1].encode(), raw["body"])

        # 账：离线服务报的用量加起来，就是账上的数；一次发送一行
        rows = f.rows(book, "SELECT model_name, actual_cost_micros, raw_response_json FROM send_attempts ORDER BY sent_at")
        self.assertEqual(len(rows), len(self.service.received))
        self.assertEqual({r[0] for r in rows}, set(self.ref.values()))
        for _, actual, raw in rows:
            usage = json.loads(raw)["usage"]
            told = usage["原始"]
            self.assertEqual(actual, told["input_tokens"] + told["output_tokens"] if "input_tokens" in told else told["total_tokens"])
        self.assertIn(f"账上：{sum(r[1] for r in rows):,} Token", self.tell("进度", book, code=0))
        for path in (p for p in book.rglob("*") if p.is_file()):
            for key in KEYS.values():
                self.assertFalse(key.encode() in path.read_bytes(), path.name)

    def test_the_reader_turns_one_down_from_the_other_window(self) -> None:
        """不补发也逐件：两件不明时不点名不算；账上看得到各占多少。"""
        book = self.shelf / "不补"
        self.trouble = lambda r: "503" if r.process_name in ("seam_observe", "transcribe") else None
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 2, "--批处理", "都即时", code=3)
        lost = f.rows(book, "SELECT attempt_id, reserved_max_cost_micros FROM send_attempts WHERE outcome = 'uncertain' ORDER BY sent_at")
        self.assertGreater(len(lost), 1)
        self.assertIn(f"有 {len(lost)} 件未收到有效响应，请写明哪一件不补发", self.tell("继续", book, "--不补发", code=2))
        sent = len(self.heard)
        turned = [x for x in self.tell("没回音", book, code=0).splitlines() if " 不补发 " in x and lost[0][0] in x]
        self.tell(*f.spoken_args(turned[0]), code=0)
        self.tell(*f.spoken_args(turned[0]), code=5)  # 再点一次：已经有了交代
        self.assertEqual(f.rows(book, "SELECT COUNT(*) FROM send_attempts WHERE outcome = 'uncertain' AND is_superseded = 0"), [(len(lost) - 1,)])
        self.assertEqual(len(self.heard), sent)
        said = self.tell("账", book, "--逐件", code=0)
        self.assertEqual(said.count("结果不明，按最高用量预留"), len(lost))  # 不补发的那一件，占着的照留

    def test_change_service_halfway(self) -> None:
        """发出去没有下文的，停下来换一家再办：旧件照原样记着，新件用新型号，旧码不认。"""
        book = self.shelf / "换"
        self.trouble = lambda r: "503" if r.process_name == "transcribe" else None
        self.tell("委托", self.pdf, book, "--型号", self.ref["甲家"], "--上限", "3M", "--试读", 1, "--批处理", "都即时", code=3)
        held = f.rows(book, "SELECT reserved_max_cost_micros FROM send_attempts WHERE outcome = 'uncertain'")
        self.assertEqual(len(held), 1)
        other = connections.save("丙家", "gemini", self.service.url + "/v1beta", [{
            "name": "see-3", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1200}])
        slot = credentials.slot(other, self.service.url + "/v1beta")
        credentials.hold(slot, credentials.check(KEYS["甲家"], slot))
        self.addCleanup(credentials.hold, slot, None)
        said = self.tell("换服务", book, "--型号", f"{other}/see-3", code=0)
        line = [x for x in said.splitlines() if "--码" in x][-1]
        stale = re.sub(r"--码 [0-9a-f]{12}", "--码 000000000000", line)
        self.tell(*f.spoken_args(stale), code=5)
        self.trouble = lambda r: None
        self.tell(*f.spoken_args(line), code=3)  # 换服务、继续，都不算准许补发：不明的那一件照占着，停下来问
        self.tell("继续", book, code=3)
        self.assertEqual({r.protocol for r in self.heard if r.process_name == "transcribe"}, {"anthropic"})
        said = self.tell("没回音", book, code=0)
        (again,) = [x for x in said.splitlines() if " 补发 " in x]
        self.tell(*f.spoken_args(re.sub(r"--码 [0-9a-f]{12}", "--码 000000000000", again)), code=5)
        self.assertIn("批准“照录”这一件补发一次。现在没有发送", self.tell(*f.spoken_args(again), code=0))
        count = len(self.heard)
        self.assertIn("已批准补发", self.tell("没回音", book, code=0))
        self.assertEqual(len(self.heard), count)  # 点头那一下不发
        self.tell("继续", book, code=7)
        self.assertIn(("transcribe", "gemini"), {(r.process_name, r.protocol) for r in self.heard})
        rows = f.rows(book, "SELECT model_name, accounting_state, reserved_max_cost_micros FROM send_attempts WHERE outcome = 'uncertain'")
        self.assertEqual(rows, [(self.ref["甲家"], "uncertain_charged", held[0][0])])  # 说不清的那一次照最高占着，没有放掉
        self.tell(*f.spoken_args(line), code=2)  # 同一张再点一次：已经办到等看开工单，不再认


if __name__ == "__main__":
    unittest.main()
