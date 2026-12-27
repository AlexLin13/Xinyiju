"""两段委托和试译走真命令、真报文：发给本机回环上的离线服务，数的是它实收了什么。

第一次点头只管到试读；看过试读再点一次，办到定名或者办到成书。准不准一律看离线服务收没收到，不看库里怎么记。
"""

from __future__ import annotations

import hashlib
import json
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import ANSWERS
from tests.offline_answers import answering
from tests.test_integration.test_api_book import ApiBookCase
from xinyiju import book_app, capacity, connections, credentials, decisions, quote, tryout, workbench
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore

THIN = next(b for b in ANSWERS.values() if b.name == "薄线五页")


class TwoSignatures(ApiBookCase):
    book = THIN

    def setUp(self) -> None:
        super().setUp()
        self.blocked, self.short = [], []
        self.hook = None
        fits = mock.patch.object(capacity, "forecast", lambda store, plan=None: {"blocked": self.blocked, "short_of_money": self.short}, create=True)
        fits.start()
        self.addCleanup(fits.stop)
        self.desk = workbench.Desk(workbench.Shelf(self.shelf))
        starts = mock.patch.object(workbench.Desk, "_start", self.start)  # 工作台起的命令，就在这个进程里照跑
        starts.start()
        self.addCleanup(starts.stop)

    def start(self, name: str, action: str, argv: list[str], *, plan=None) -> dict:
        self.code, self.said = f.command(action, *argv, seams=book_app.Seams(foundation_config=FoundationConfig(uncertain_wait_seconds=0.2), fault_hook=self.hook))
        return {"book": name}

    def pick(self) -> dict:
        self.desk.picked = {"id": "x", "paths": [self.pdf], "name": self.pdf.name, "pages": len(self.book.data["照录"]), "format": "pdf", "generated": False, "notes": [], "pdf": self.pdf.read_bytes(),
                            "seal": [hashlib.sha256(self.pdf.read_bytes()).hexdigest()]}
        return {"pdf": "x", "plan": {"default": self.ref["甲家"], "processes": {}, "second": "", "批处理": []}}  # 都即时办理；没选办理方式的签不了，见 test_batch_book

    def look(self, what: str, **asked) -> dict:
        return self.desk.ask({"what": what, "book": "书", "book_id": self.id, **asked})

    def do(self, action: str, **asked) -> dict:
        return self.desk.do({"action": action, "book": "书", "book_id": self.id, **asked})

    def opened(self, cap: str = "3M", **asked) -> Path:
        """开书、识书、试读，停在第二次点头。"""
        ask = {**self.pick(), "folder": "书", "cap": cap, "trial_pages": "1-2", **asked}
        self.opening = self.desk.ask({"what": "opening_deal", **ask})
        self.desk.do({"action": "sign", "sheet": "opening", "token": self.opening["token"], **ask})
        self.assertEqual(self.code, 7, self.said)
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        return self.shelf / "书"

    def facts(self, read):
        store = BookStore.open_book(self.shelf / "书")
        try:
            return read(store)
        finally:
            store.close()

    def sent(self, process: str | None = None) -> int:
        return sum(1 for r in self.heard if process in (None, r.process_name))


    def deal(self, stop: str = "成书", **asked) -> dict:
        """看一张、照它的码点头。"""
        sheet = self.look("deal", **asked)
        self.do("sign", sheet="deal", stop=stop, token=sheet["stops"][stop]["token"], **asked)
        return sheet

    def edit(self, work) -> None:
        store = BookStore.open_book(self.shelf / "书")
        try:
            work(store)
        finally:
            store.close()

    def broken_at(self, point: str) -> None:
        """从这里起，命令办到 point 就断掉（像进程没了）；不是停止，也不是暂停。"""
        def hook(at: str) -> None:
            if at == point:
                raise KeyboardInterrupt

        self.hook = hook

    def go_on(self, code: int) -> None:
        self.hook = None
        self.start("书", "继续", [str(self.shelf / "书")])
        self.assertEqual(self.code, code, self.said)


class TestFirstSignature(TwoSignatures):
    def test_only_one_new_book(self) -> None:
        ask = {**self.pick(), "folder": "甲", "trial_pages": "1-2", "cap": "3M", "try_translate": True}
        sheet = self.desk.ask({"what": "opening_deal", **ask})
        signed = {"action": "sign", "sheet": "opening", "token": sheet["token"], **ask}
        with mock.patch.object(self.desk, "_start", return_value={}) as start:
            with self.assertRaises(workbench.Refused):
                self.desk.do({**signed, "folder": "乙"})
            self.desk.do(signed)
            with self.assertRaises(workbench.Refused):
                self.desk.do(signed)
            self.assertEqual(start.call_count, 1)

    def test_two_windows_and_failed_queue_use_one_decision(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        ask = {**self.pick(), "folder": "甲", "trial": 1, "cap": "3M"}
        signed = {"action": "sign", "sheet": "opening", "token": self.desk.ask({"what": "opening_deal", **ask})["token"], **ask}
        def press(_):
            try:
                self.desk.do(signed)
                return "started"
            except workbench.Refused:
                return "refused"
        with mock.patch.object(self.desk, "_start", return_value={}) as start, ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(press, range(2))), ["refused", "started"])
            self.assertEqual(start.call_count, 1)
        signed["token"] = self.desk.ask({"what": "opening_deal", **ask})["token"]
        with mock.patch.object(self.desk, "_start", side_effect=OSError("模拟启动中断")) as start:
            with self.assertRaises(OSError):
                self.desk.do(signed)
            self.assertEqual(press(1), "refused")
            self.assertEqual(start.call_count, 1)
        self.assertEqual(self.sent(), 0)

    def test_held_book_sends_nothing_until_signed(self) -> None:
        ask = {**self.pick(), "folder": "书"}
        self.desk.do({"action": "sign", "sheet": "opening", "hold": True, "trial_pages": "1-2", **ask})
        self.assertEqual(self.code, 0, self.said)
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        for action, *more in (("继续",), ("继续", "--上限", "5M"), ("开工单",), ("报价",), ("网页",)):
            self.start("书", action, [str(self.shelf / "书"), *more])
            self.assertNotEqual(self.code, 0, (action, self.said))
        # 绕过命令，直接开单派发：闸在领活的事务里拒
        def force(store: BookStore) -> None:
            link = ApiConnector(key=lambda _: Secret("sk" + "-fakeNOTREAL"), services=lambda _: {}, rates=lambda _: None)
            link.bind_book(store)
            disp = BookDispatcher(store, ConnectorRegistry({"api": link}))
            disp.create_work_order(order_id="tl_force", round_no=11, process_name="translate", units=[WorkUnit("U0001", {"source_text": "x"})], max_cost_micros=1)
            self.assertIsNone(disp.claim_next_attempt())
            self.assertIn("还没有委托", store.get_book_meta()["stop_reason"])
            disp.void_work_order("tl_force")
            disp.resume_book()
            disp.close()

        self.edit(force)
        self.assertEqual((len(self.service.received), self.facts(lambda s: s.get_book_meta()["budget_limit_micros"])), (0, 0))

        sheet = self.look("opening_deal")  # 当时选的照样摆着，还没写上限就不能点
        self.assertEqual((sheet["draft"]["trial_pages"], sheet["can_sign"], sheet["pages"]), ("1-2", False, 5))
        chosen = {"plan": ask["plan"], "trial_pages": "1-2", "cap": "400K"}
        sheet = self.look("opening_deal", **chosen)
        self.do("sign", sheet="opening", token="0" * 12, **chosen)
        self.assertEqual((self.code, len(self.service.received)), (5, 0), self.said)
        self.do("sign", sheet="opening", token=sheet["token"], **chosen)
        self.assertEqual(self.code, 7, self.said)
        self.assertEqual({r.process_name for r in self.heard}, {"scout", "seam_observe", "transcribe", "proofread", "reading_review"})
        count = len(self.service.received)
        self.do("sign", sheet="opening", token=sheet["token"], **chosen)  # 双击
        self.assertEqual((self.code, len(self.service.received)), (7, count), self.said)

    def test_first_signature_is_only_for_the_early_part(self) -> None:
        connections.set_rates(self.ref["甲家"], {"input": "4", "output": "20"})
        ask = {**self.pick(), "folder": "书", "trial_pages": "1-2"}
        look = lambda **more: self.desk.ask({"what": "opening_deal", **ask, **more})  # noqa: E731
        empty = look()
        self.assertFalse(empty["can_sign"])  # 建议只摆着，不替他填
        with self.assertRaisesRegex(workbench.Refused, "请填写累计最多"):
            self.desk.do({"action": "sign", "sheet": "opening", "token": empty["token"], **ask})
        with self.assertRaisesRegex(workbench.Refused, "不在准许翻看"):
            look(pages="2-4")
        seen = look(cap="400K")
        connections.set_rates(self.ref["甲家"], {"input": "5", "output": "20"})  # 看完以后改了价，旧码不认
        with self.assertRaisesRegex(workbench.Refused, "报价和你看的时候不一样"):
            self.desk.do({"action": "sign", "sheet": "opening", "token": seen["token"], **ask, "cap": "400K"})
        self.assertFalse((self.shelf / "书").exists())
        bare = connections.save("没填钥匙的", "anthropic", self.service.url + "/bare/v1", [{"name": "see-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1600}])
        other = {"plan": {"default": f"{bare}/see-1", "processes": {}, "second": ""}, "cap": "400K"}
        with self.assertRaisesRegex(workbench.Refused, "没有发送"):  # 没查过钥匙的不当成有
            self.desk.do({"action": "sign", "sheet": "opening", "token": look(**other)["token"], **ask, **other})
        self.assertEqual(len(self.service.received), 0)
        self.assertLess(seen["cap"]["suggest"], seen["whole"]["high"] * 2)
        self.opened(cap="400K")
        early = len(self.service.received)
        self.assertEqual(self.sent("translate"), 0)  # 没勾就一件也不送
        self.go_on(7)
        self.assertEqual(len(self.service.received), early)


class TestTryTranslate(TwoSignatures):
    def result(self) -> dict:
        return self.look("trial")["translation"]

    def test_ticked_at_the_start_sends_once_and_is_never_the_draft(self) -> None:
        self.opened(try_translate=True)
        self.assertEqual(self.sent("translate"), 1)
        done = self.result()
        self.assertEqual((done["state"], done["label"], done["covered"], done["by"]), ("办妥", "试译，还没有全书定名和校对", 3, "开书时勾选"))
        self.assertEqual(self.facts(lambda s: dict(s.list_adopted_artifacts(artifact_kind="translation"))), {})
        self.go_on(7)
        with self.assertRaises(workbench.Refused):
            self.do("try_translate", token="")
        self.do("try_translate", token="0" * 12)
        self.assertEqual((self.code, self.sent("translate")), (5, 1), self.said)
        sheet = self.deal("定名")  # 只办到定名：不开译
        self.assertEqual((self.code, self.sent("translate")), (7, 1), self.said)
        self.do("sign", sheet="deal", stop="定名", token=sheet["stops"]["定名"]["token"])  # 双击旧单：不重放
        self.assertEqual((self.code, self.sent("translate"), self.sent("naming")), (7, 1, 1), self.said)
        quoted = self.look("deal")
        self.assertIn("按重译计算", "".join(quoted["estimate_words"]))  # 定了名，和试译那时不一样
        self.assertIsNone(quoted["through"])

    def test_after_reading_once_whatever_comes_back(self) -> None:
        for name, trouble, state in (("坏", "badjson", "没办成"), ("断", "truncate", "只收到一部分"), ("没回音", "drop", "没办成"), ("没受理", "429", "没办成"), ("拒绝", "refuse", "没办成")):
            with self.subTest(name):
                self.trouble = lambda r: None
                if (self.shelf / "书").exists():
                    (self.shelf / "书").rename(self.shelf / f"旧{name}")
                self.opened(cap="400K")
                self.heard.clear()
                offer = self.look("trial")["offer"]
                self.assertTrue(offer["can"], offer["why_not"])
                self.trouble = lambda r, do=trouble: do if r.process_name == "translate" else None
                self.do("try_translate", token=offer["token"])
                self.assertEqual((self.code, self.sent()), (7, 1), self.said)
                self.assertEqual(self.result()["state"], state)
                self.assertEqual(self.desk.look("书")["tried"]["chinese"], {"断": "一部分", "拒绝": "没办成"}.get(name, "结果不明"))
                self.do("try_translate", token=offer["token"])
                self.go_on(7)
                self.assertEqual(self.sent(), 1)  # 不带毛病再派，不拆，不补发
                self.assertFalse(self.look("trial")["offer"]["can"])

    def test_part_of_it_back_is_kept_and_the_size_line_is_exact(self) -> None:
        self.opened()
        offer = self.look("trial")["offer"]
        need = offer["bound"]["total"]
        with mock.patch.object(tryout, "LIMIT", need - 1):  # 差一个也不行：不截字，请另选
            over = self.look("trial")["offer"]
            self.assertEqual((over["can"], over["token"]), (False, ""))
            self.assertIn("另选短一些的整段", "".join(over["why_not"]))
            one = [x["segment_id"] for x in over["objects"] if x["picked"]][:1]
            self.assertTrue(self.look("trial", segments=one)["offer"]["can"])
        with mock.patch.object(tryout, "LIMIT", need):
            self.assertTrue(self.look("trial")["offer"]["can"])
        spent = offer["cap"]["spent"]
        self.assertFalse(self.look("trial", cap=str(spent + need - 1))["offer"]["can"])
        self.heard.clear()
        real = self.book.reply
        def lose_one(request):
            text = real(request)
            if request.process_name != "translate":
                return text
            return json.dumps({"segments": json.loads(text)["segments"][:-1]}, ensure_ascii=False)

        exact = self.look("trial", cap=str(spent + need))["offer"]
        self.assertTrue(exact["can"])
        with mock.patch.object(type(self.book), "reply", lambda _, request: lose_one(request)):
            self.do("try_translate", token=exact["token"], cap=str(spent + need))
        self.assertEqual((self.code, self.sent()), (7, 1), self.said)
        done = self.result()
        self.assertEqual((done["state"], done["covered"], done["sent"], done["segments"][-1]["text"]), ("只收到一部分", 2, 3, None))
        # 真占的就是单子上说的那个数
        self.assertEqual(self.facts(lambda s: s.conn.execute("SELECT reserved_max_cost_micros FROM send_attempts WHERE order_id = 'tt1_book'").fetchone()[0]), need)

    def test_what_was_agreed_is_what_may_go_out(self) -> None:
        self.opened()
        offer = self.look("trial")["offer"]
        self.start("书", "改名", [str(self.shelf / "书"), "--名", "Mussulman=穆斯林"])
        self.do("try_translate", token=offer["token"])
        self.assertEqual((self.code, self.sent("translate")), (5, 0), self.said)  # 改了名，旧码不认
        offer = self.look("trial")["offer"]
        with mock.patch.object(tryout, "run", lambda store, dispatcher: True):  # 点过头、还没发就断了
            self.do("try_translate", token=offer["token"])
        self.start("书", "改名", [str(self.shelf / "书"), "--名", "Mussulman=回教徒"])
        self.go_on(7)
        self.assertEqual((self.sent("translate"), self.result()["state"]), (0, "作罢，没有发"))
        offer = self.look("trial")["offer"]  # 没发过的不算用掉，可以照新的再点
        two = [threading.Thread(target=self.do, args=("try_translate",), kwargs={"token": offer["token"]}) for _ in range(2)]
        for t in two:
            t.start()
        for t in two:
            t.join()
        self.go_on(7)
        self.assertEqual((self.sent("translate"), self.result()["state"]), (1, "办妥"))

    def test_the_very_same_order_is_taken_as_the_draft(self) -> None:
        """只准两页的小书，没有名字可定：开译要送的和试译的逐项全等，收作待校稿，照样校对和通读。"""
        self.book = replace(THIN, data={**THIN.data, "定名": {**THIN.data["定名"], "names": [], "style": ""}, "通书": {**THIN.data["通书"], "parts": THIN.data["通书"]["parts"][:1], "notes": []}})
        self.service.answer = answering(self.book, self.hear)
        self.opened(pages="1-2")
        every = [x["segment_id"] for x in self.look("trial")["offer"]["objects"] if x["can"]]  # 默认只送连着的三段；自己勾齐这两页的才和开译那一批全等
        offer = self.look("trial", segments=every)["offer"]
        self.do("try_translate", token=offer["token"], segments=every)
        self.assertEqual((len(every), self.sent("translate")), (6, 1), self.said)
        self.deal("定名")
        quoted = self.look("deal")
        self.assertGreater(sum(quoted["reused"]), 0)
        self.assertLess(quoted["split"]["试译沿用"][0], 0)
        self.do("sign", sheet="quote", token=quoted["token"])
        self.assertIn(self.code, (0, 5), self.said)
        retold = [r for r in self.heard if r.process_name == "translate" and "previous_translation" not in r.units[0].payload]
        self.assertEqual(len(retold), 1)
        self.assertGreater(self.sent("copyedit"), 0)
        self.assertGreater(self.sent("read_through"), 0)


class TestThrough(TwoSignatures):
    def quoted(self) -> list[str]:
        self.assertEqual((self.code, self.sent("translate")), (7, 0), self.said)
        seen = self.look("deal")
        self.assertEqual((seen["kind"], seen["through"]["ok"]), ("quote", False))
        return seen["through"]["why"]

    def test_one_signature_goes_through_to_the_book(self) -> None:
        self.opened()
        four = {(n, g): self.look("deal", cap="9M", notes=n, guide=g)["stops"] for n in (True, False) for g in (True, False)}
        self.assertEqual(len({s["成书"]["token"] for s in four.values()}), 4)
        self.assertEqual(len({tuple(s["定名"]["expected_total"]) for s in four.values()}), 1)  # 要不要附项，和办到定名那一段不相干
        low = {k: s["成书"]["cost"]["low"] for k, s in four.items()}
        self.assertTrue(low[True, True] > max(low[True, False], low[False, True]) and min(low[True, False], low[False, True]) > low[False, False])
        self.assertNotEqual(low[True, True] - low[False, False], low[True, True] - low[False, True] + low[True, True] - low[True, False])  # 共用复审，两个差额不能相加
        self.deal(cap="9M", notes=False, guide=False)
        self.assertEqual(self.code, 0, self.said)
        self.assertIn("按试读以后的确认继续开译", self.said)
        self.assertFalse({"note_plan", "note_write", "guide", "note_audit"} & {r.process_name for r in self.heard})
        history = self.look("deals")["history"]
        self.assertEqual([h["what"] for h in history], ["开书时估的前期", "开书时粗估的整本", "确认办到成书时的估算", "正式报价"])
        kept = self.look("deal", version=history[-1]["version"])
        self.assertEqual((kept["kind"], kept["through"]["为什么停下"]), ("record", []))
        said = self.facts(lambda s: [(x.kind, x.subject, bool(x.used_for)) for x in decisions.listed(s)])
        self.assertEqual(said, [("签单", "开工单", True), ("签单", "正式报价", True)])

    def test_every_broken_condition_stops_before_translating(self) -> None:
        self.opened()
        self.broken_at("quote")
        self.deal(cap="9M", title="海湾里的灯")
        self.assertEqual((self.code, self.sent("translate")), (3, 0), self.said)
        self.hook = None

        def why() -> str:
            return "；".join(self.facts(quote.through)["why"])

        self.assertEqual(why(), "")  # 断过又重开，不算停，签的还作数
        self.blocked = [{"words": "定名写回来的装不下", "stops": True, "only": ""}]
        self.assertIn("装不下", why())
        self.blocked, self.short = [], ["通读最大的一件发出以前最多要占 9M，授权只剩 8M"]
        self.assertIn("授权只剩 8M", why())
        self.blocked, self.short = [{"words": "统筹写回来的装不下", "stops": False, "only": "AI 注"}], []
        self.assertEqual((why(), self.facts(quote.through)["lacks"]), ("", ["AI 注不能办理，不影响正文：统筹写回来的装不下"]))  # 只欠附项，不挡正文
        self.blocked = []
        connections.set_rates(self.ref["甲家"], {"input": "1"})
        self.assertIn("费率改过", why())
        connections.set_rates(self.ref["甲家"], None)
        real = quote._making

        def dear(*args, **more):
            est = real(*args, **more)
            return {**est, "高": est["高"] + 10_000_000}

        with mock.patch.object(quote, "_making", dear):
            self.assertRegex(why(), "超过确认时的.*上限 9,000,000 不够")
        with mock.patch.object(decisions, "identity", lambda s: {"书号": "别的"}):
            self.assertIn("另一份副本", why())
        self.edit(lambda s: s.conn.execute("UPDATE book_meta SET budget_limit_micros = 100000 WHERE id = 1"))
        self.assertIn("上限 100,000 不够", why())
        self.edit(lambda s: s.conn.execute("UPDATE book_meta SET budget_limit_micros = 9000000 WHERE id = 1"))
        self.assertEqual(why(), "")
        self.start("书", "改名", [str(self.shelf / "书"), "--名", "Merab=米拉布"])
        self.assertEqual((why(), self.facts(quote.through)["carry"]), ("", ["确认以后你又定过：Merab → 米拉布"]))  # 改名不拦，带着往下办
        self.blocked = [{"words": "定名写回来的装不下", "stops": True, "only": ""}]
        self.go_on(7)
        self.assertEqual(self.quoted(), ["有一件装不下：定名写回来的装不下"])
        self.blocked = []
        old = self.look("deal", notes=False)
        self.start("书", "停止", [str(self.shelf / "书")])
        self.do("sign", sheet="quote", token=old["token"], notes=False)
        self.assertEqual((self.code, self.sent("translate")), (3, 0), self.said)
        self.go_on(7)
        self.assertIn("确认以后停止或暂停过", "".join(self.quoted()))
        self.do("sign", sheet="quote", token=old["token"], notes=False)  # 停过以前看的那张不认
        self.assertEqual((self.code, self.sent("translate")), (5, 0), self.said)

    def test_stop_here_keeps_everything_and_kills_old_codes(self) -> None:
        self.opened()
        sheet, offer, count = self.look("deal", cap="9M"), self.look("trial")["offer"], len(self.service.received)
        self.do("stop_here")
        for send in (lambda: self.do("sign", sheet="deal", stop="成书", token=sheet["stops"]["成书"]["token"], cap="9M"), lambda: self.do("try_translate", token=offer["token"])):
            send()
            self.assertEqual(self.code, 3, self.said)
        self.assertFalse(self.look("deal")["can_sign"])
        self.go_on(7)
        for send in (lambda: self.do("sign", sheet="deal", stop="成书", token=sheet["stops"]["成书"]["token"], cap="9M"), lambda: self.do("try_translate", token=offer["token"])):
            send()
            self.assertEqual(self.code, 5, self.said)
        self.assertEqual(len(self.service.received), count)

    def test_another_book_with_the_same_name_and_a_changed_address(self) -> None:
        self.opened()
        sheet = self.look("deal", cap="9M")
        (self.shelf / "书").rename(self.shelf / "原来那本")
        self.opened()  # 同名、同一份原书、同样的回件
        count = len(self.service.received)
        self.do("sign", sheet="deal", stop="成书", token=sheet["stops"]["成书"]["token"], cap="9M")
        self.assertEqual((self.code, len(self.service.received)), (5, count), self.said)
        mine = self.look("deal", cap="9M")
        cid = connections.save("甲家新处", "anthropic", self.service.url + "/other/v1", [{"name": "see-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1600}])
        moved = {"default": f"{cid}/see-1", "processes": {}, "second": ""}
        with self.assertRaisesRegex(workbench.Refused, "没有发送"):
            self.do("sign", sheet="deal", stop="成书", token=mine["stops"]["成书"]["token"], cap="9M", plan=moved)
        slot = credentials.slot(cid, self.service.url + "/other/v1")
        credentials.hold(slot, credentials.check("sk" + "-fakeNEWNOTREAL0123456789abcdef", slot))
        self.addCleanup(credentials.hold, slot, None)
        self.do("sign", sheet="deal", stop="成书", token=mine["stops"]["成书"]["token"], cap="9M", plan=moved)
        self.assertEqual((self.code, len(self.service.received)), (5, count), self.said)  # 换了地址，看过的那张不算


class TestMissingPage(TwoSignatures):
    book = next(b for b in ANSWERS.values() if b.name == "海港小书")

    def test_reread_is_signed_apart_and_never_opens_translation(self) -> None:
        self.opened()
        self.deal("定名")  # 只办到定名的停在报价，要不要重读在那里选
        self.assertEqual((self.code, self.sent("translate")), (7, 0), self.said)
        seen = self.look("deal")
        self.assertEqual((seen["pending"], seen["can_sign"], [w["gaps"] for w in seen["ways"]]), ([7], True, [None, "重读"]))
        again = self.look("deal", gaps="重读")
        before = {k: self.sent(k) for k in ("transcribe", "overview", "translate")}
        self.do("sign", sheet="quote", token=again["token"], gaps="重读")
        self.assertEqual(self.code, 7, self.said)
        self.assertEqual((self.sent("overview"), self.sent("translate")), (before["overview"], 0))
        self.assertGreater(self.sent("transcribe"), before["transcribe"])
        self.assertIsNone(self.look("deal")["through"])  # 重读只签重读，补回来另出报价另点头
        self.do("sign", sheet="quote", token=again["token"], gaps="重读")
        self.assertEqual(self.sent("translate"), 0)


if __name__ == "__main__":
    unittest.main()
