"""开着金额保护，真命令、真报文走一整本：开书、试译、办到成书、查错、换服务。数的是离线服务实收了几件。

把“官方地址”换成本机回环上的离线服务，别的都是真路子。钱照离线服务报的用量手算，不调被测的算法。预计 25 秒左右。
"""

from __future__ import annotations

import json
import re
import unittest
from unittest import mock

from tests import f_book_runs as f
from tests import money_by_hand as hand
from tests.offline_answers import block
from tests.test_integration.test_trial_sample import WHOLE, Sample
from tests.test_integration.test_two_signatures import TwoSignatures
from xinyiju import book_app, connections, credentials, edition, r_state, workbench

OPUS = "anthropic/claude-opus-5-6"


class MoneyBook(TwoSignatures):
    def setUp(self) -> None:
        super().setUp()
        base = self.service.url + "/v1"
        there = mock.patch.dict(connections.OFFICIAL["anthropic"], {"base": base})
        there.start()
        self.addCleanup(there.stop)
        slot = credentials.slot("anthropic", base)
        credentials.hold(slot, credentials.check("sk" + "-fakeTHREENOTREAL0123456789abcdef", slot))
        self.addCleanup(credentials.hold, slot, None)
        self.other, self.ref["甲家"] = self.ref["甲家"], OPUS
        connections.set_rates(OPUS, hand.PRICE)

    def by_hand(self) -> int:
        """离线服务收到几件、各报了多少，照价手算；它不报推理地点，所以都按 1.1。"""
        rows = f.rows(self.shelf / "书", "SELECT raw_response_json FROM send_attempts WHERE accounting_state = 'settled'")
        self.assertEqual(len(rows), len(self.service.received))
        return sum(hand.settled(json.loads(r[0])["usage"]["原始"]) for r in rows)

    def account(self) -> dict:
        return self.look("account")

    def resign(self, cap: str | None) -> dict:
        ask = {"on": cap is not None, "cap": cap or ""}
        token = self.look("money_guard", money=ask)["token"]
        self.assertIsNotNone(token)
        return self.do("set_money_guard", token=token, **ask)["money"]


class TestTheWholeWay(MoneyBook):
    def test_every_signature_is_held_to_the_same_line(self) -> None:
        on = lambda cap: {"money": {"on": True, "cap": cap}}  # noqa: E731
        ask = {**self.pick(), "folder": "书", "cap": "9M", "trial_pages": "1-2"}
        plain, sheet = (self.desk.ask({"what": "opening_deal", **ask, **more}) for more in ({}, on("0.5")))
        self.assertEqual((plain["money"]["on"], plain["money"]["can"], sheet["money"]["will_be"], sheet["money"]["spent"]), (False, True, "0.5", "0"))
        with self.assertRaises(workbench.Refused):  # 看的是没开保护的那一张，不能拿来签开着的
            self.desk.do({"action": "sign", "sheet": "opening", "token": plain["token"], **ask, **on("0.5")})
        self.desk.do({"action": "sign", "sheet": "opening", "token": sheet["token"], **ask, **on("0.5")})
        self.id = self.facts(lambda s: s.get_book_meta()["book_id"])
        # 五角只够前几件：停在钱上，不是停在 Token 上
        self.assertEqual(self.code, 3, self.said)
        self.assertIn("金额保护", self.said)
        stopped, seen = len(self.service.received), self.account()
        self.assertGreater(stopped, 0)
        self.assertEqual((seen["stop"]["kind"], seen["money"]["currencies"]["USD"]["recorded"]), ("money", str(self.by_hand() / 10**9)))
        self.assertLessEqual(self.by_hand(), 5 * 10**8)
        for more in ([], ["--上限", "90M"]):  # 点继续、加 Token 上限，都绕不过去
            self.start("书", "继续", [str(self.shelf / "书"), *more])
            self.assertEqual((self.code, len(self.service.received)), (3, stopped), self.said)
        stop = self.account()["stop"]  # 照着填的数进到分；至少要多少、建议多少，两个都说
        self.assertRegex(stop["least_money"], r"^\d+(\.\d{1,2})?$")
        self.assertIn(f"至少加到 {stop['least_money']} USD，只够发送下一件", "".join(stop["needs"]))
        past = self.look("history")
        self.assertEqual((len(past["stops"]), {s["why"] for s in past["stops"]}), (3, {"金额保护的剩余金额不够再发下一件"}))
        self.assertEqual([g["words"] for g in past["guards"]], ["金额保护：开，0.5 USD"])
        self.assertEqual(self.resign("20")["granted"], "20")
        self.go_on(7)
        self.assertGreater(len(self.service.received), stopped)

        # 试译：剩的钱放不下这一件，不给点
        early = len(self.service.received)
        self.resign(str(self.by_hand() / 10**9 + 0.001))
        offer = self.look("trial")["offer"]
        self.assertEqual((offer["can"], offer["money"]["on"]), (False, True))
        self.assertIn("金额保护还剩", "".join(offer["why_not"]))
        offer = self.look("trial", **on("20"))["offer"]
        self.assertTrue(offer["can"], offer["why_not"])
        with mock.patch.object(connections, "rates", lambda ref: {**hand.PRICE, "output": "21"}):  # 点的时候价变了
            self.do("try_translate", token=offer["token"], **on("20"))
        self.assertEqual((self.code, len(self.service.received)), (5, early), self.said)
        self.do("try_translate", token=offer["token"], **on("20"))
        self.assertEqual((self.code, self.sent("translate"), self.account()["guard"]["cap"]), (7, 1, "20"), self.said)

        # 三段各约多少钱，加起来就是整张的预计；两样附项的差额照自己的低高算
        shown, dear = self.look("deal"), lambda x: [float(n) for n in re.findall(r"[\d.]+", x["words"])]
        whole = [sum(both) for both in zip(*(ends[:1] + ends[-1:] for x in shown["parts"] for ends in [dear(x["money"])]))]
        for got, want in zip(whole, dear(shown["stops"]["成书"]["cost"]["money"])):
            self.assertAlmostEqual(got, want, delta=0.02)  # 各自四舍五入到分
        self.assertTrue(all(x["money"]["complete"] for x in (*shown["parts"], *shown["options"].values())))

        # 换成别家的服务：开着保护就签不下去；不带金额也不会悄悄放掉
        refused = self.look("deal", plan={"default": self.other, "processes": {}, "second": ""})["stops"]["成书"]
        self.assertEqual((refused["money"]["resign"], refused["can_sign"], refused["why_not"] != []), (True, False, True))
        self.do("sign", sheet="deal", stop="成书", token=refused["token"], plan={"default": OPUS, "processes": {"translate": self.other}, "second": ""})
        self.assertNotEqual(self.code, 0)
        before = len(self.service.received)
        self.trouble = lambda r: "refuse" if r.process_name == "guide" else None  # 导读写不成，留着后面补办
        self.deal("成书", cap="90M")
        self.assertIn(self.code, (0, 5, 7), self.said)
        self.assertGreater(len(self.service.received), before)
        if self.code == 7:  # 报价要读者看一眼的，照同样的选择接着办
            quoted = self.look("deal")
            self.do("sign", sheet="quote", token=quoted["token"])
        self.assertEqual(self.code, 0, self.said)
        self.assertGreater(self.sent("copyedit"), 0)
        self.redo_the_guide()
        done = self.desk.look("书")
        self.assertEqual(done["stage"], "办完了")
        total = self.by_hand()
        self.assertEqual(self.look("money_guard")["spent"], str(total / 10**9))
        shares = [json.loads(r[0]).get("money") for r in f.rows(self.shelf / "书", "SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved'")]
        self.assertTrue(all(shares))  # 从头到尾每一件都先占了钱
        self.assertEqual(len(shares), len(self.service.received))

        # 估价只和同一段范围的实际去比：整本粗估不比；试读那一段、读完到成书那一段加试译，合起来就是全部
        told = {x["stage"]: x for x in self.look("deals")["compared"]}
        self.assertEqual((told["整本从头到尾"]["comparable"], told["识书和试读"]["comparable"], told["读完到成书"]["comparable"]), (False, True, True), told)
        trial = f.rows(self.shelf / "书", "SELECT SUM(a.actual_cost_micros) FROM send_attempts a JOIN work_orders o USING (order_id) WHERE o.process_name = 'trial_translate'")[0][0]
        later = sum(x["actual"] for k, x in told.items() if k in ("识书和试读", "读完到成书"))
        self.assertEqual(later + trial, self.account()["committed"])

        # 改书查错：钱不够就不发；加钱照看过的码再来才发
        self.ask_about_it(total)

    def redo_the_guide(self) -> None:
        """补办附项：点了补办也过不了钱这一道；看过单子以后改了保护，旧码不认；价变了先去重签，这里没有码可点。"""
        self.trouble = lambda r: None
        with mock.patch.object(connections, "rates", lambda ref: {**hand.PRICE, "output": "21"}):
            sheet = self.look("redo_annex", annex="导读")
            self.assertEqual((sheet["token"], sheet["can_sign"], "重新确认金额" in sheet["words"]), (None, False, True))
        self.resign(str(self.by_hand() / 10**9))
        stale = self.look("redo_annex", annex="导读")["token"]
        count = len(self.service.received)
        self.resign("20")
        self.do("redo_annex", annex="导读", token=stale)
        self.assertEqual((self.code, len(self.service.received)), (5, count), self.said)
        self.resign(str(self.by_hand() / 10**9))
        self.do("redo_annex", annex="导读", token=self.look("redo_annex", annex="导读")["token"])
        self.assertEqual((self.code, len(self.service.received), self.account()["stop"]["kind"]), (3, count, "money"), self.said)
        self.resign("20")
        self.go_on(0)
        self.assertGreater(len(self.service.received), count)

    def ask_about_it(self, total: int) -> None:
        with book_app.reading(self.shelf / "书") as store:
            now = edition.current(store)
            sid = next(s["segment_id"] for s in now.snapshot["segments"] if s["role"] == "正文")
            look = {"kind": "查错", "id": sid, "seen": r_state.stamps(now)[sid], "question": "这里对不对？"}
        self.resign(str(total / 10**9))
        count = len(self.service.received)
        sheet = self.look("revise_offer", look=look)
        self.assertEqual((sheet["money"]["on"], sheet["money"]["left"]), (True, "0"))
        self.do("revise_ask", look=look, token=sheet["token"])
        self.assertEqual((self.code, len(self.service.received)), (3, count), self.said)
        self.assertEqual(self.account()["stop"]["kind"], "money")
        self.resign("20")
        self.trouble = lambda r: "drop" if r.process_name == "fix_review" else None  # 这一件收下就断
        with mock.patch.object(type(self.book), "reply", lambda _, request: "{}"):
            self.start("书", "继续", [str(self.shelf / "书")])
        self.assertEqual((self.code, len(self.service.received)), (3, count + 1), self.said)
        after, guard = self.account(), self.look("money_guard")
        self.assertEqual((after["stop"]["kind"], after["in_flight"], guard["spent"]), ("unanswered", 0, str(total / 10**9)))
        (held,) = [json.loads(r[0])["money"]["hold_nano"] for r in f.rows(self.shelf / "书", "SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved' ORDER BY event_id DESC LIMIT 1")]
        self.assertEqual(guard["held"], str(held / 10**9))  # 说不清的那一件，钱照最坏的占着


class TestReadingAgain(Sample):
    def test_the_quote_names_the_pages_sent_again(self) -> None:
        """报价选“重读”会再发页图：单子上写出来的页，就是离线服务实收的页。"""
        self.book_of(*([block("b1", WHOLE)] for _ in range(5)))
        self.opened(trial_pages="1")
        self.spoil("p4")
        self.deal("定名")
        self.assertEqual(self.code, 7, self.said)
        self.assertEqual({k: v["money"] is not None for k, v in self.look("deal")["options"].items()}, {"notes": True, "guide": True})
        plain, again = self.look("deal"), self.look("deal", gaps="重读")
        self.assertIsNone(plain["goes_out"])
        self.assertEqual(self.look("account")["expect_unsent"], plain["cost"]["likely"])  # 同一屏上只有一个预计
        self.assertFalse([x for x in plain["estimate_words"] if x.endswith("。")])  # 句号由摆的人添，不叠两个
        said = again["goes_out"]
        self.assertEqual((said["transcribe"], said["seam"], again["can_sign"]), ([4], [3, 5], True))
        self.assertIn("后面一页也会发", said["words"])
        self.anew_answers()
        self.do("sign", sheet="quote", token=again["token"], gaps="重读")
        self.assertEqual(self.code, 7, self.said)
        self.assertLessEqual(self.pictures(), {*said["transcribe"], *said["seam"]})
        self.assertIn(4, self.pictures())

    def anew_answers(self) -> None:
        self.heard.clear()
        self.book_of(*([block("b1", WHOLE)] for _ in range(5)))


if __name__ == "__main__":
    unittest.main()
