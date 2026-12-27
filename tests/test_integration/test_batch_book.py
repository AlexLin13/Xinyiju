"""同一本书全部即时办一遍、全部走批处理办一遍，三家写法各来一回：真命令、真报文，发到本机回环上的假服务。

成书逐字节相同，发给模型的每一件请求逐字相同，账上批处理价只用在走批的件上；等取回的时候退出、关机、停止各办一回。
单子上不选办理方式签不了，签字前说的上限和次数对得上真办的时候；取回、取消、整批去留用命令和工作台各走一遍。预计三分钟左右，不开窗口。
OpenAI 式的假服务照官方文档编，没有经真实服务验证。
没有批处理的旧程序不认 --批处理，头一条命令就红。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import ANSWERS
from tests.offline_service import take_apart
from tests.test_integration.test_api_book import KEYS, ApiBookCase
from xinyiju import batches, book_app, capacity, commission as cm, connections, credentials, desk_host, e_state, n_state, tokens, workbench
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.dispatch import BookDispatcher
from xinyiju.storage import BookStore

THIN = next(b for b in ANSWERS.values() if b.name == "薄线五页")
PRICE = {"input": "2", "output": "12", "currency": "USD", "batch": {"input": "1", "output": "6"}}
QUICK = FoundationConfig(uncertain_wait_seconds=0.5, batch_look_seconds=0.05, batch_look_most_seconds=0.05)
CAP = "60M"


class BatchBookCase(ApiBookCase):
    trial: tuple[Any, ...] = ("--试读", 1)
    protocol = "gemini"
    batch_facts: dict[str, Any] = {"can": True, "wait_hours": 48, "max_batches": 100, "queue_tokens": 50_000_000}

    def setUp(self) -> None:
        super().setUp()
        base = self.service.url + ("/v1beta" if self.protocol == "gemini" else "/v1")
        cid = connections.save("丙家", self.protocol, base, [{"name": "g-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000,
                                                       "image_tokens": 1600, "batch": self.batch_facts}])
        slot = credentials.slot(cid, base)
        credentials.hold(slot, credentials.check(KEYS["甲家"], slot))
        self.addCleanup(credentials.hold, slot, None)
        self.model = f"{cid}/g-1"
        connections.set_rates(self.model, PRICE)
        self.far = self.service.batch_of[self.protocol]

    def tell(self, *argv: Any, code: int | None, hook: Any = None) -> str:
        got, said = f.command(*argv, seams=book_app.Seams(foundation_config=QUICK, fault_hook=hook))
        if code is not None:
            self.assertEqual(got, code, said + "\n".join(self.far.trouble))
        return said

    def open_book(self, name: str, way: str) -> Path:
        """委托到试读办完，再确认开工，停在正式读页以前的那条命令由调用的人敲。"""
        book = self.shelf / name
        self.tell("委托", self.pdf, book, "--型号", self.model, "--上限", CAP, *self.trial, "--批处理", way, code=7)
        return book

    def start(self, book: Path) -> list[str]:
        said = self.tell("开工单", book, "--上限", CAP, "--办到", "成书", "--缺口照做", code=0)
        return f.spoken_args([x for x in said.splitlines() if "--码" in x][-1])

    def finish(self, book: Path) -> None:
        said = self.tell("报价", book, "--缺页", "照做", code=0)
        self.tell(*f.spoken_args([x for x in said.splitlines() if "--码" in x][-1]), code=0)

    def asked(self, start: int = 0, first: int = 0) -> list[tuple[str, str, bool]]:
        """对方实收的每一件：（工序，整个请求，走没走批）。"""
        out = []
        for r in self.service.received[start:]:
            body = json.loads(r["body"])
            out.append((take_apart(r["path"], body)["process"], json.dumps(body, sort_keys=True), False))
        for x in self.far.items()[first:]:
            out.append((take_apart(self.far._path_of("g-1"), x["request"])["process"], json.dumps(x["request"], sort_keys=True), True))
        return out

    def store(self, book: Path) -> BookStore:
        store = BookStore.open_book(book)
        self.addCleanup(store.close)
        return store


class TheSameBookBothWays(BatchBookCase):
    def make(self, name: str, way: str) -> tuple[Path, list[tuple[str, str, bool]]]:
        start, first = len(self.service.received), len(self.far.items())
        book = self.open_book(name, way)
        said = self.tell(*self.start(book), code=None)
        if "办完了" not in said:  # 没有照签的接着开译的，照常看报价
            self.finish(book)
        self.assertEqual(self.far.trouble, [])
        return book, self.asked(start, first)

    def test_same_words_same_book_half_the_price(self) -> None:
        plain, at_once = self.make("即时", book_app.NO_BATCH)
        self.assertEqual(self.far.batches, [])
        with mock.patch.object(batches, "FEW", 1):  # 样书小，两件以上就整批交，好让每一轮都走到
            batched, both = self.make("批", book_app.ALL_BATCH)
        self.assertEqual(Counter(x[1] for x in at_once), Counter(x[1] for x in both))  # 件数和每一件的字、图、次序都一样
        by_batch = {x[0] for x in both if x[2]}
        self.assertLessEqual({"seam_observe", "proofread", "transcribe", "translate", "copyedit", "note_write"}, by_batch)
        self.assertLessEqual(by_batch, {process for steps in batches.STEPS.values() for process, _ in steps})  # 识书、通书、定名、通读、复审都没有混进去
        pages = [(b / "web" / "v0001" / "index.html").read_bytes() for b in (plain, batched)]
        self.assertEqual(*(hashlib.sha256(p).hexdigest() for p in pages))

        # 探路的那一件不在它那一批里重复出现
        self.assertEqual(max(Counter(x[1] for x in both).values()), max(Counter(x[1] for x in at_once).values()))
        for book in (plain, batched):
            store, owed = self.store(book), Decimal(0)
            for batch, raw, charged, state in store.conn.execute("SELECT batch_id, raw_response_json, actual_cost_micros, accounting_state FROM send_attempts"):
                self.assertEqual(state, "settled")
                told = json.loads(raw)["usage"]["原始"]
                put, back = (told[k] for k in {"gemini": ("promptTokenCount", "candidatesTokenCount"), "anthropic": ("input_tokens", "output_tokens"),
                                               "openai": ("prompt_tokens", "completion_tokens")}[self.protocol])
                self.assertEqual(charged, put + back)
                owed += Decimal(put * (1 if batch else 2) + back * (6 if batch else 12)) / 1_000_000
            self.assertEqual(Decimal(tokens.dollars(tokens.listed(store))["totals"]["USD"]), owed)
            self.assertFalse(store.conn.execute("SELECT 1 FROM order_events WHERE event_type IN ('gate_blocked_budget', 'gate_blocked_batch')").fetchone())  # 照这个上限签的，全程没有因上限停下
        self.assertEqual({r["state"] for r in batches.rows(self.store(batched))}, {"fetched"})
        print(f"\n批处理 {len(self.far.batches)} 批 {len(self.far.items())} 件，走批的工序：{'、'.join(sorted(by_batch))}")


class TheSameBookAnthropic(TheSameBookBothWays):
    protocol = "anthropic"


class TheSameBookOpenAi(TheSameBookBothWays):
    protocol = "openai"


class ThreeMixtures(BatchBookCase):
    def test_only_what_was_chosen_goes_by_batch(self) -> None:
        """挑几道走批、别的即时：走批的正好是挑的那几道，成书和都即时的那一本逐字节相同。"""
        plain = self.open_book("即时", book_app.NO_BATCH)
        self.tell(*self.start(plain), code=0)
        page = (plain / "web" / "v0001" / "index.html").read_bytes()
        for name, picked, want in (("甲", ("照录", "翻译"), {"transcribe", "translate"}), ("乙", ("接续", "对校", "校对"), {"seam_observe", "proofread", "copyedit"}),
                                   ("丙", ("对校", "写注", "导读"), {"proofread", "note_write", "guide"})):
            with self.subTest(picked), mock.patch.object(batches, "FEW", 1):
                first = len(self.far.items())
                book = self.shelf / name
                self.tell("委托", self.pdf, book, "--型号", self.model, "--上限", CAP, *self.trial, "--批处理", *picked, code=7)
                self.tell(*self.start(book), code=0)
                self.assertEqual({take_apart(self.far._path_of("g-1"), x["request"])["process"] for x in self.far.items()[first:]}, want)
                self.assertEqual((book / "web" / "v0001" / "index.html").read_bytes(), page)


class TheSheets(BatchBookCase):
    def test_nothing_chosen_nothing_signed(self) -> None:
        """没有点选办理方式的开工单签不了，照码硬签也不行；说清怎样补上，选了哪一种都写在单子上。"""
        from xinyiju import front_desk

        book = self.shelf / "没选"
        self.tell("委托", self.pdf, book, "--型号", self.model, "--上限", CAP, *self.trial, code=7)
        said, sent = self.tell("开工单", book, "--上限", CAP, code=0), len(self.service.received)
        for words in ("办理方式：还没有选", "还不能确认：还没有选办理方式", "--批处理 都即时", "--批处理 全部"):
            self.assertIn(words, said)
        self.assertNotIn("确认开工", said)
        with book_app.reading(book) as store:
            offer = front_desk.start_offer(store, cap_micros=60_000_000)
        self.assertEqual(offer["batch"]["chosen"], None)
        self.assertIn("还没有选办理方式", self.tell("确认开工", book, "--码", offer["token"], "--上限", CAP, code=2))
        self.assertEqual((len(self.service.received), self.far.batches), (sent, []))
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        shown = desk.ask({"what": "deal", "book": book.name})
        self.assertEqual((shown["can_sign"], [x["can_sign"] for x in shown["stops"].values()], shown["why_not"]), (False, [False] * 2, ["还没有选办理方式：即时办理，还是批处理办理"]))
        for picked, told in (([], "办理方式：都即时办理"), (["照录", "翻译"], "办理方式：照录、翻译走批处理")):
            shown = desk.ask({"what": "deal", "book": book.name, "plan": {"default": self.model, "processes": {}, "second": "", "批处理": picked}})
            self.assertEqual((shown["can_sign"], shown["batch"]["chosen"], shown["plan"]["批处理"]), (True, picked, picked))
            said = self.tell("开工单", book, "--上限", CAP, "--批处理", *(picked or [book_app.NO_BATCH]), code=0)
            self.assertIn(told, said)
            self.assertIn("确认开工", said)

    def test_no_quota_is_said_where_it_is_chosen(self) -> None:
        """有批处理、没填排队额度的型号：选的那一刻拦下，说缺什么、去哪里填；填上就能选。"""
        cid, facts = connections.split_ref(self.model)[0], {k: v for k, v in self.batch_facts.items() if k != "queue_tokens"}
        entry = {"name": "g-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1600}

        def fill(batch: dict[str, Any]) -> None:
            connections.save("丙家", self.protocol, self.service.url + "/v1beta", [{**entry, "batch": batch}], id=cid)

        fill(facts)
        ask = ("委托", self.pdf, self.shelf / "缺额度", "--型号", self.model, "--上限", CAP, *self.trial)
        for way in (book_app.ALL_BATCH, "照录"):
            said = self.tell(*ask, "--批处理", way, code=2)
            for words in ("没有填排队额度", "模型服务", "排队中的输入 Token 额度"):
                self.assertIn(words, said)
        self.assertEqual(self.service.received, [])
        fill(self.batch_facts)
        self.tell(*ask, "--批处理", book_app.ALL_BATCH, code=7)

    def test_what_is_said_before_signing(self) -> None:
        """选了批处理的单子要说清：所需和建议的上限、上限不够会停、要等几次、个别失败原价补发、取消以后照收照取、留存几天；都即时的一句也不摆。"""
        book = self.open_book("说清", book_app.ALL_BATCH)
        said = self.tell("开工单", book, "--上限", CAP, "--办到", "成书", code=0)
        for words in ("累计上限至少要", "才放得下最大的一轮", "建议", "预计等待", "可能多一次或少一次", "照录 1 次", "翻译 1 次", "按即时原价补发一次", "可以取消；已经办完的照样收费", "留存：丙家的 g-1 天数未知"):
            self.assertIn(words, said)
        self.assertNotIn("放不下最大的一轮", said)
        self.assertIn("放不下最大的一轮", self.tell("开工单", book, "--上限", "120K", "--办到", "成书", code=0))
        said = self.tell("开工单", book, "--上限", CAP, "--办到", "成书", "--批处理", book_app.NO_BATCH, code=0)
        self.assertNotIn("最大的一轮", said)
        guarded = self.tell("开工单", book, "--上限", CAP, "--办到", "成书", "--金额", "60", code=0)
        self.assertIn("金额保护", guarded)

    def test_the_waits_told_are_the_waits_there_are(self) -> None:
        """排队额度只放得下两件：每一轮分几次交、几次取，中间没有等人；签字前说的次数对得上对方实收的。"""
        cid = connections.split_ref(self.model)[0]
        connections.save("丙家", self.protocol, self.service.url + "/v1beta", [{"name": "g-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1600,
                                                                               "batch": {"can": True, "queue_items": 2}}], id=cid)
        connections.set_rates(self.model, PRICE)
        with mock.patch.object(batches, "FEW", 1):
            book = self.open_book("接力", book_app.ALL_BATCH)
            confirm = self.start(book)
            with book_app.reading(book) as store:
                from xinyiju import front_desk

                told = {r["round"]: r["waits"] for r in front_desk.start_offer(store, stop=cm.TO_BOOK)["batch"]["outlook"]["rounds"]}
            self.tell(*confirm, code=0)
        self.assertLessEqual(self.far.most["items"], 2)
        rounds = [r["round_no"] for r in batches.rows(self.store(book))]
        done, waves, last = Counter(), Counter(), None  # 对方那里：交上来一拨、办完一拨，算等一次
        for line in self.far.log:
            what, number = line.split()
            if what == "建批" and last != "建批":
                waves[rounds[int(number) - 1]] += 1
            last = what
            done[what] += 1
        self.assertEqual(done["建批"], done["办完"])
        real = {STAGE[n % 100]: count for n, count in waves.items() if n % 100 in STAGE}
        self.assertEqual({k: v for k, v in told.items() if k in ("照录", "翻译", "译文校对")}, {k: v for k, v in real.items() if k in ("照录", "翻译", "译文校对")})
        self.assertGreaterEqual(told["看接缝和先看原页"], real["看接缝和先看原页"])  # 有几页要不要重看，读了才知道，说的是估计，往多里算

    def test_the_words_of_a_sheet_refuse_what_cannot_be_done(self) -> None:
        """资料里没有写明有批处理的，命令行也拒绝；没有这道工序的也拒绝。"""
        for way, model, words in ((book_app.ALL_BATCH, self.ref["甲家"], "资料里没有写"), ("识书", self.model, "批处理只能选这几道")):
            said = self.tell("委托", self.pdf, self.shelf / "不成", "--型号", model, "--上限", CAP, "--批处理", way, code=2)
            self.assertIn(words, said)
        self.assertEqual(self.service.received, [])

    def test_the_cap_asked_for_holds_the_widest_round(self) -> None:
        """单子上算的所需上限，够最大的一轮同时在外。"""
        book = self.open_book("上限", book_app.ALL_BATCH)
        with book_app.reading(book) as store:
            from xinyiju import front_desk

            offer = front_desk.start_offer(store, stop=cm.TO_BOOK)
            need = tokens.needed_cap(offer["spent"], offer["estimate"])
        self.assertGreaterEqual(offer["suggest_cap"], need)
        said = self.tell("开工单", book, "--上限", offer["suggest_cap"], "--办到", "成书", "--缺口照做", code=0)
        self.assertIn("办完了", self.tell(*f.spoken_args([x for x in said.splitlines() if "--码" in x][-1]), code=0))
        store = self.store(book)
        self.assertFalse(store.conn.execute("SELECT 1 FROM order_events WHERE event_type = 'gate_blocked_budget'").fetchone())
        most = max(x["committed_before_micros"] + x["reserved_max_cost_micros"] for x in (json.loads(r[0]) for r in store.conn.execute(
            "SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved'")))
        self.assertGreater(len(self.far.batches), 0)
        print(f"\n所需上限 {need:,}，建议 {offer['suggest_cap']:,}，实际最多同时记着 {most:,}")


STAGE = {1: "看接缝和先看原页", 2: "照录", 5: "对着底本核", **{e_state.ROUNDS[k]: name for k, name in ((e_state.TRANSLATE, "翻译"), (e_state.COPYEDIT, "译文校对"), (e_state.REVIEW, "译文复看"))},
         n_state.ROUNDS[n_state.WRITE]: "写注和导读"}


class LeavingWhileItIsAway(BatchBookCase):
    """签了“办到成书”，等取回的时候离开。用每一页都抄得出来的那一本。"""

    book, trial = THIN, ("--试读", 2, "--试读页", "1-2")

    def setUp(self) -> None:
        super().setUp()
        fits = mock.patch.object(capacity, "forecast", lambda store, plan=None: {"blocked": [], "short_of_money": []})
        fits.start()
        self.addCleanup(fits.stop)

    def leave(self, how: Any) -> tuple[Path, list[str], str]:
        book = self.open_book("离开", book_app.ALL_BATCH)
        confirm = self.start(book)
        self.far.looks, self.left = None, False
        real = book_app._App.wait_for_batches

        def wait(app: Any, store: Any, go_on: str, until: float) -> None:
            if not self.left:
                self.left = True
                how(book)
            real(app, store, go_on, until)

        with mock.patch.object(book_app._App, "wait_for_batches", wait):
            said = self.tell(*confirm, code=3)
        self.assertTrue(self.left)
        self.far.finish()
        return book, confirm, said

    def put_down(self, book: Path) -> None:
        """退出、关机时外壳问的就是这一口。"""
        desk = workbench.Desk(workbench.Shelf(self.shelf))
        with mock.patch.object(desk, "do", side_effect=AssertionError("只剩等取回的批，不该照平常停止")):
            self.assertEqual(desk_host.stop(desk, [book.name]), {"stopped": [book.name], "failed": []})

    def test_leaving_is_not_a_stop(self) -> None:
        book, _, said = self.leave(self.put_down)
        self.assertIn("已确认的授权不变", said)
        with book_app.reading(book) as store:
            self.assertEqual((cm.stops(store), store.get_book_meta()["run_state"]), ({}, "running"))
            self.assertEqual({r["state"] for r in batches.outside(store)}, {"submitted"})
        sent = len(self.far.batches)
        said = self.tell("继续", book, code=None)  # 重开以后读者点一次继续：先取回，再照签的一路办到成书
        self.assertIn("办完了", said)
        self.assertGreater(len(self.far.batches), sent)
        self.assertEqual(len({x["key"] for x in self.far.items()}), len(self.far.items()))
        self.assertTrue((book / "web" / "v0001" / "index.html").is_file())

    @staticmethod
    def stop_it(book: Path) -> None:
        store = BookStore.open_book(book)
        try:
            disp = BookDispatcher(store, ConnectorRegistry())
            disp.stop_book()
            disp.close()
        finally:
            store.close(do_checkpoint=False)

    def test_a_reader_who_stops_has_stopped(self) -> None:
        book, _, said = self.leave(self.stop_it)
        self.assertIn("你停止了发送", said)
        with book_app.reading(book) as store:
            self.assertEqual(cm.stops(store), {"停过": 1})
        # 停着也能取回：对方一件新的也没有收到，成果和账收下，书还停着
        self.assertIn("等待办完", self.tell("进度", book, code=None))
        sent = len(self.service.received), len(self.far.items())
        said = self.tell("取回", book, code=0)
        self.assertIn("已经取回", said)
        self.assertIn("书还停着", said)
        self.assertEqual((len(self.service.received), len(self.far.items())), sent)
        with book_app.reading(book) as store:
            self.assertEqual((store.get_book_meta()["run_state"], {r["state"] for r in batches.rows(store)}), ("stopped", {"fetched"}))
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM send_attempts WHERE outcome = 'awaiting_batch'").fetchone()[0], 0)
        said = self.tell("继续", book, code=None)
        self.assertNotIn("办完了", said)  # 停过以后，签到成书的授权不再自动接着开译，停在报价等读者
        self.assertIn("请看正式报价", said)
        self.assertIn("停", said)

    def test_cancelled_and_settled_from_the_command_line(self) -> None:
        """停着的书：看得到每一批，叫对方取消，没办的整批定一次改即时；接着办不再为它们等一批，账上看得出哪几件是即时补的。"""
        book, _, _ = self.leave(self.stop_it)
        self.far.looks = None
        self.far.batches[-1]["looks"] = None
        with book_app.reading(book) as store:
            (away,) = [b for b in batches.facts(store) if b["state"] == "submitted"]
        said = self.tell("批处理", book, code=0)
        for words in (f"{away['items']} 项", self.model, away["batch"], "已提交，等待办完", "天数未知", "取消批", "取回"):
            self.assertIn(words, said)
        self.assertIn("什么都没有动", self.tell("取消批", book, "--批", "没有这一批", code=2))
        said = self.tell("取消批", book, "--批", away["batch"], code=0)
        self.assertEqual(self.far.cancels, 1)
        self.assertIn("这一批已取消", said)
        self.assertIn("再交一批", said)
        self.assertIn("什么都没有动", self.tell("取消批", book, "--批", away["batch"], code=2))
        line = f.spoken_args([x for x in said.splitlines() if "--选" in x and "即时办理" in x][-1])
        self.tell(*[*line[:-3], "0" * 12, *line[-2:]], code=book_app.UNCONFIRMED)  # 码不对的不认
        self.assertIn(f"这 {away['items']} 项改成即时办理", self.tell(*line, code=0))
        before = len(self.far.batches)
        self.far.looks, self.far.ending = 1, "SUCCEEDED"
        self.tell("继续", book, code=None)
        with book_app.reading(book) as store:
            same = [r["round_no"] for r in batches.rows(store)]
            self.assertEqual(same.count(away["round"]), 1)  # 这一轮没有再交第二批
        self.assertGreaterEqual(len(self.far.batches), before)
        said = self.tell("账", book, "--逐件", code=0)
        self.assertIn("批处理", said)
        self.assertIn("即时", said)

    def test_from_the_workbench(self) -> None:
        """工作台看得到批的样子；查一次、取消，没在办的起一条“取回”，正在办的只记下；整批去留照码定。"""
        book, _, _ = self.leave(self.stop_it)
        self.far.looks = None
        self.far.batches[-1]["looks"] = None
        desk, ran = workbench.Desk(workbench.Shelf(self.shelf)), []

        def start(name: str, action: str, argv: list[str], **_: Any) -> dict[str, Any]:
            ran.append(action)
            self.tell(action, *argv, code=0)
            return {"book": name, "job": len(ran)}

        shown = desk.look(book.name)
        (away,) = [b for b in shown["batches"]["batches"] if b["state"] == "submitted"]
        self.assertEqual((away["said"], away["keep_until"], away["model"], shown["batches"]["undone"], shown["batches"]["lost"]), ("已提交，等待办完", None, self.model, [], []))
        ask = {"book": book.name, "book_id": shown["book_id"], "batch": away["batch"]}
        with mock.patch.object(desk, "_start", start):
            self.assertIn("不发送新请求", desk.do({"action": "batch_ask", **ask})["said"])
            with mock.patch.object(book_app, "run_facts", lambda store: {"working": True}):
                self.assertIn("已让正在办理的窗口查询", desk.do({"action": "batch_ask", **ask})["said"])
            self.assertEqual((ran, self.far.cancels), (["取回"], 0))
            desk.do({"action": "batch_cancel", **ask})
            with self.assertRaisesRegex(workbench.Refused, "不能取消"):
                desk.do({"action": "batch_cancel", **ask})
        self.assertEqual((ran, self.far.cancels), (["取回"] * 2, 1))
        (sheet,) = desk.look(book.name)["batches"]["undone"]
        self.assertEqual((sheet["items"], sheet["choices"]), (away["items"], [batches.AGAIN, batches.NOW_INSTEAD, batches.LEAVE]))
        settle = {"action": "batch_settle", **ask, "token": sheet["token"]}
        with self.assertRaises(workbench.Refused):
            desk.do({**settle, "token": "0" * 12, "choice": batches.AGAIN})
        with self.assertRaises(workbench.Refused):
            desk.do({**settle, "choice": "没有这种"})
        self.assertIn("没有改动", desk.do({**settle, "choice": batches.LEAVE})["said"])
        self.assertIn("再交一批", desk.do({**settle, "choice": batches.AGAIN})["said"])
        self.assertEqual(desk.look(book.name)["batches"]["undone"], [])
        items = desk.ask({"what": "account", "book": book.name})["items"]
        self.assertEqual({x["way"] for x in items if x["batch"]}, {"批处理"})
        self.assertEqual({x["way"] for x in items if not x["batch"]}, {"即时"})

    def test_asking_now_wakes_the_window_that_waits(self) -> None:
        """等下一次去问还有很久的时候读者点了查一次：那个窗口马上去问，不等到点。"""
        def nudge(book: Path) -> None:
            store = BookStore.open_book(book)
            try:
                store.conn.execute("UPDATE batches SET next_check_at = next_check_at + 3600")
                threading.Timer(0.5, lambda: self.tell("取回", book, code=0)).start()  # 书锁由办着的窗口拿着，这一条只记下
            finally:
                store.close(do_checkpoint=False)

        real, seen = book_app._App.wait_for_batches, []

        def wait(app: Any, store: Any, go_on: str, until: float) -> None:
            if not seen:
                seen.append(1)
                self.far.finish()
                nudge(Path(store.book_dir))
            real(app, store, go_on, until)

        book = self.open_book("催一催", book_app.ALL_BATCH)
        self.far.looks, began = None, time.monotonic()
        with mock.patch.object(book_app._App, "wait_for_batches", wait):
            self.assertIn("办完了", self.tell(*self.start(book), code=0))
        self.assertLess(time.monotonic() - began, 600)


if __name__ == "__main__":
    unittest.main()
