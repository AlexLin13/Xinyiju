"""批处理的地基和三家的转接：探路、交、取、逐条失败、没有回音、过期、取消、停止以后取回、放下、接力、上限。

没有写明哪一家的，三家各办一遍（which）。OpenAI 式的假服务照官方文档编，没有经真实服务验证。

对方实收的件数看假服务，账和成果看书库；钱由回件的用量手算。每一条都在没有批处理的旧程序上红：那里没有 batches 这张表，也不认派单里的“批处理”。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unittest
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.batch_books import CONFIG, PRICE, BatchCase, add_orders
from xinyiju import api_batch, batches, cache_policy, commission, d_draft, d_phase, money_guard, plan as plans, storage, tokens
from xinyiju.api_batch import AnthropicBatch, GeminiBatch, OpenAiBatch
from xinyiju.api_connector import ApiLink


class ProbeFirst(BatchCase):
    def test_one_goes_first_and_is_not_in_the_batch(self) -> None:
        add_orders(self.disp, 5)
        self.run_on(3)
        self.assertEqual((self.now_units(), sorted(self.batch_units()), len(self.far.batches)), (["U0001"], ["U0002", "U0003", "U0004", "U0005"], 1))
        self.assertEqual(set(self.statuses().values()), {"completed"})
        self.assertEqual({k: len(self.store.list_artifact_versions(k, artifact_kind="translation")) for k in (f"U{i:04d}" for i in range(1, 6))},
                         dict.fromkeys((f"U{i:04d}" for i in range(1, 6)), 1))
        # 账：每件照自己走的那一种记价，数由假服务报的用量手算
        kinds = Counter()
        for batch, raw, charged in self.rows("SELECT batch_id, raw_response_json, actual_cost_micros FROM send_attempts"):
            used = json.loads(raw)["usage"]
            told = used["原始"]
            self.assertEqual(charged, told["promptTokenCount"] + told["candidatesTokenCount"])
            self.assertEqual((used["费率"]["input"], used["费率"]["output"], used.get("办理方式")), ("1", "6", "批处理") if batch else ("2", "12", None))
            kinds[bool(batch)] += told["promptTokenCount"] * (1 if batch else 2) + told["candidatesTokenCount"] * (6 if batch else 12)
        found = tokens.dollars(tokens.listed(self.store))
        self.assertEqual(Decimal(found["totals"]["USD"]), Decimal(kinds[True] + kinds[False]) / 1_000_000)
        self.assertEqual(self.store.recompute_summary()["reserved_micros"], 0)

    def test_a_bad_probe_keeps_the_rest_at_home(self) -> None:
        self.bad = lambda process, material: "说不出照格式的话" if material["units"][0]["unit_id"] == "U0001" else None
        add_orders(self.disp, 5)
        self.run_on(3)
        self.assertEqual((self.now_units(), self.far.batches), (["U0001", "U0001"], []))  # 带着毛病再问一次还不成，记没办成
        self.assertEqual(self.state()[0], "paused")
        self.assertIn("先即时办理的那一项没有办成", self.state()[1])
        self.disp.resume_book()  # 读者看过，点了继续：换下一件探路，合格了才交其余的
        self.reopen()
        self.run_on(3)
        self.assertEqual((self.now_units(), sorted(self.batch_units())), (["U0001", "U0001", "U0002"], ["U0003", "U0004", "U0005"]))
        self.assertEqual(self.statuses(), {"tl_1": "failed", **{f"tl_{i}": "completed" for i in range(2, 6)}})

    def test_one_or_two_are_not_worth_a_batch(self) -> None:
        add_orders(self.disp, 2)
        self.run_on()
        self.assertEqual((sorted(self.now_units()), self.far.batches), (["U0001", "U0002"], []))

    def test_not_chosen_goes_at_once(self) -> None:
        self.plan[batches.FIELD] = ["照录"]
        add_orders(self.disp, 5)
        self.run_on()
        self.assertEqual((len(self.now_units()), self.far.batches), (5, []))

    def test_the_words_are_the_same_either_way(self) -> None:
        add_orders(self.disp, 4)
        self.run_on(3)

        def said(request: dict[str, Any]) -> str:
            return re.sub(r"U000\d|Line number \d", "…", json.dumps(request, sort_keys=True))  # 只差是哪一段

        probe = said(json.loads(self.service.received[0]["body"]))
        self.assertEqual([said(x["request"]) for x in self.far.items()], [probe] * 3)


class ProbeFirstAnthropic(ProbeFirst):
    which = "anthropic"

    def test_one_goes_first_and_is_not_in_the_batch(self) -> None:
        """记价换个样子核，见 OfficialAnthropic。"""


class ProbeFirstOpenAi(ProbeFirst):
    which = "openai"

    def test_one_goes_first_and_is_not_in_the_batch(self) -> None:
        add_orders(self.disp, 5)
        self.run_on(3)
        self.assertEqual((self.now_units(), sorted(self.batch_units()), len(self.far.batches)), (["U0001"], ["U0002", "U0003", "U0004", "U0005"], 1))
        self.assertEqual(self.far.quiet, 0)  # 别家的地址不添它没有说过认得的字段
        owed = 0
        for batch, raw, charged in self.rows("SELECT batch_id, raw_response_json, actual_cost_micros FROM send_attempts"):
            told = json.loads(raw)["usage"]["原始"]
            self.assertEqual(charged, told["total_tokens"])
            owed += told["prompt_tokens"] * (1 if batch else 2) + told["completion_tokens"] * (6 if batch else 12)
        self.assertEqual(Decimal(tokens.dollars(tokens.listed(self.store))["totals"]["USD"]), Decimal(owed) / 1_000_000)


class SentAndNotHeard(BatchCase):
    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 5)

    def test_taken_but_no_word_back_is_found_by_its_name(self) -> None:
        self.far.on_create = ["swallow"]
        self.run_on(4)
        self.assertEqual((len(self.far.batches), len(self.far.items())), (1, 4))  # 没有重交
        self.assertEqual(set(self.statuses().values()), {"completed"})
        self.assertEqual(Counter(x[3] for x in self.account()), {"settled": 5})

    def test_found_on_the_second_page_of_the_list(self) -> None:
        self.far.on_create = ["swallow"]
        self.far.looks = 0
        with mock.patch.object(self.disp.batch_desk, "collect", lambda **_: 0):
            self.run_on()
        (mine,) = self.far.batches
        other = {"display": "别的程序交的", "metadata": {"local_id": "theirs"}, "rows": [("theirs-1", {})], "results": [], "ended": 1.0, "made": mine["made"] + 1}
        self.far.batches.append({**mine, "name": self.far.NAMES + "9999", **other})
        with mock.patch.object(api_batch.LINKS[self.which], "PAGE", 1):
            self.run_on(3)
        self.far.batches.pop()
        self.assertEqual(set(self.statuses().values()), {"completed"})

    def test_an_unanswered_question_changes_nothing(self) -> None:
        """网络不通：不改状态，不停书，不当成没有这一批。"""
        self.far.looks = 0
        with mock.patch.object(self.disp.batch_desk, "collect", lambda **_: 0):
            self.run_on()
        time.sleep(0.4)  # 早过了等待时限
        self.far.down = 2
        self.run_on(2)
        self.assertEqual((self.rows("SELECT state FROM batches"), self.state()[0]), ([("submitted",)], "running"))
        self.run_on()
        self.assertEqual(set(self.statuses().values()), {"completed"})

    def lose(self) -> dict[str, Any]:
        """交出去就断，对方那里查不到，过了等待时限：整批占住。"""
        self.far.on_create = ["drop"]
        self.run_on()
        self.assertEqual(self.rows("SELECT state FROM batches"), [("unsure",)])
        time.sleep(0.4)
        self.run_on()
        self.assertEqual((self.rows("SELECT state FROM batches"), self.far.batches, self.state()[0]), ([("lost",)], [], "paused"))
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "uncertain": 4})
        (sheet,) = batches.lost(self.disp)
        self.assertEqual((sheet["items"], sheet["choices"]), (4, [batches.KEEP, batches.DECLINE, batches.REISSUE]))
        self.assertIn("最多重复 4 项", sheet["words"])
        self.assertEqual(sheet["reserved"], self.store.recompute_summary()["uncertain_charged_micros"])
        return sheet

    def test_lost_and_kept(self) -> None:
        sheet, held = self.lose(), self.store.recompute_summary()["uncertain_charged_micros"]
        self.assertEqual(batches.settle_lost(self.disp, sheet["batch"], sheet["token"], batches.KEEP), 4)
        self.disp.resume_book()
        self.reopen()
        self.run_on(2)
        self.assertEqual((len(self.now_units()), self.far.batches), (1, []))
        self.assertEqual(self.store.recompute_summary()["uncertain_charged_micros"], held)
        self.assertEqual(batches.lost(self.disp)[0]["choice"], "kept")

    def test_lost_and_declined(self) -> None:
        sheet, held = self.lose(), self.store.recompute_summary()["uncertain_charged_micros"]
        batches.settle_lost(self.disp, sheet["batch"], sheet["token"], batches.DECLINE)
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "failed": 4})
        self.assertEqual((self.store.recompute_summary()["uncertain_charged_micros"], len(self.now_units())), (held, 1))
        self.assertEqual(batches.lost(self.disp), [])

    def test_lost_and_sent_again(self) -> None:
        sheet = self.lose()
        batches.settle_lost(self.disp, sheet["batch"], sheet["token"], batches.REISSUE)
        self.assertEqual(self.far.batches, [])  # 只是记下准许，没有发
        self.disp.resume_book()  # 点继续算停过以后的又一次，但准许以后没有再停过
        self.reopen()
        self.run_on(3)
        self.assertEqual((len(self.far.batches), len(self.far.items()), len(self.now_units())), (1, 4, 1))
        self.assertEqual(set(self.statuses().values()), {"completed"})
        self.assertEqual(Counter((x[1], x[3]) for x in self.account()), {("initial", "settled"): 1, ("initial", "uncertain_charged"): 4, ("reissue", "settled"): 4})

    def test_an_old_code_for_a_lost_batch_is_worth_nothing(self) -> None:
        sheet = self.lose()
        self.disp.stop_book()  # 停过一次，先前看过的不作数
        with self.assertRaises(commission.StaleConfirmation):
            batches.settle_lost(self.disp, sheet["batch"], sheet["token"], batches.REISSUE)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM decisions"), [(0,)])

    def test_lost_then_turns_up_after_all(self) -> None:
        """当成没有回音以后，对方那里又查得到了：照收，不另买。"""
        self.far.on_create, self.far.forget = ["swallow"], True
        self.run_on()
        time.sleep(0.4)
        self.run_on()
        self.assertEqual(self.rows("SELECT state FROM batches"), [("lost",)])
        self.far.forget = False
        self.disp.resume_book()
        self.reopen()
        self.run_on(3)
        self.assertEqual((len(self.far.batches), len(self.now_units()), set(self.statuses().values())), (1, 1, {"completed"}))
        self.assertEqual(self.store.recompute_summary()["uncertain_charged_micros"], 0)

    def test_a_plain_refusal_costs_nothing_and_can_be_sent_again(self) -> None:
        self.far.on_create = [400]
        self.run_on(2)
        self.assertEqual((self.state()[0], self.far.batches, Counter(self.statuses().values())), ("paused", [], {"completed": 1, "pending": 4}))
        self.assertIn("服务商没有接受这一批", self.state()[1])
        self.assertIn("服务商原话：fake refusal", self.state()[1])
        self.assertEqual(self.store.recompute_summary()["reserved_micros"], 0)
        self.disp.resume_book()
        self.reopen()
        self.run_on(3)
        self.assertEqual((len(self.far.batches), set(self.statuses().values())), (1, {"completed"}))


    def test_too_busy_is_held_and_the_reader_hears_the_words(self) -> None:
        """限流、额度满了、余额用完都可能是 429：看不出收没收，占住，不自动再交；对方说了什么照样摆给读者。"""
        self.far.on_create = [(429, "fake_code_for_tests", "Slow down, please.")]
        self.run_on()
        time.sleep(0.4)
        self.run_on(2)
        self.assertEqual((self.far.batches, Counter(self.statuses().values()), self.state()[0]), ([], {"completed": 1, "uncertain": 4}, "paused"))
        self.assertIn("Slow down, please.", self.state()[1])
        self.assertIn("Slow down, please.", batches.lost(self.disp)[0]["words"])


class SentAndNotHeardAnthropic(SentAndNotHeard):
    """批上没有名称：凭创建时刻和条数找候选，结束以后读编号来认。"""

    which = "anthropic"

    def test_a_twin_of_the_same_size_is_told_apart_by_the_numbers_inside(self) -> None:
        self.far.on_create = ["swallow"]
        self.far.other(4, ended=True, made=time.time() + 5)
        self.run_on(4)
        self.assertEqual((len(self.far.batches), set(self.statuses().values())), (1, {"completed"}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM order_events WHERE event_type IN ('attempt_uncertain', 'batch_lost')"), [(0,)])  # 没有惊动读者

    def test_not_settled_while_a_candidate_is_still_running(self) -> None:
        """有一批像是它、还没办完：既不认，也不说没有，更不重交；办完了一看不是，才算查全。"""
        self.far.on_create = ["drop"]
        twin = self.far.other(4, ended=False)
        self.run_on()
        time.sleep(0.4)
        self.run_on(2)
        self.assertEqual((self.rows("SELECT state FROM batches"), self.state()[0], self.far.batches), ([("unsure",)], "running", []))
        twin["ended"] = time.time()
        self.run_on(2)
        self.assertEqual((self.rows("SELECT state FROM batches"), self.state()[0]), ([("lost",)], "paused"))

    def test_older_batches_and_other_sizes_are_not_candidates(self) -> None:
        self.far.on_create = ["drop"]
        self.far.other(4, ended=False, made=time.time() - 7200)
        self.far.other(7, ended=False)
        self.run_on()
        time.sleep(0.4)
        self.run_on()
        self.assertEqual(self.rows("SELECT state FROM batches"), [("lost",)])

    def cut_off(self, meanwhile: Any = lambda: None) -> None:
        """整批就是建批那一件的正文，写到第二条就断线。干等的话要十一分钟，这里只许看一眼。"""
        self.far.on_create = ["cut"]
        began = time.monotonic()
        with mock.patch.object(ApiLink, "write", fail_after(3, meanwhile)), mock.patch.object(api_batch, "_BROKEN_SECONDS", 0.5):
            self.run_on()
        self.assertLess(time.monotonic() - began, 10)

    def test_cut_off_half_way_is_held_and_not_sent_again(self) -> None:
        """对方收到半件会怎样没有依据：占额留着，那边查不到就停下请读者定，不重交。"""
        self.cut_off()
        time.sleep(0.4)
        self.run_on(3)
        self.assertEqual((self.rows("SELECT state FROM batches"), self.state()[0], self.far.batches), ([("lost",)], "paused", []))
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "uncertain": 4})
        self.assertEqual(self.rows("SELECT SUM(reserved_max_cost_micros > 0), COUNT(*) FROM send_attempts WHERE batch_id IS NOT NULL"), [(4, 4)])

    def test_cut_off_half_way_but_taken_is_claimed(self) -> None:
        """断在半路，那边却真有这一批：认下来，不重交。"""
        def taken() -> None:
            (sheet,) = (self.root / "书" / batches.FOLDER).iterdir()
            rows = [(x["custom_id"], x["params"]) for x in map(json.loads, sheet.read_text(encoding="utf-8").splitlines())]
            self.far._took(rows, "", rows[0][1]["model"], by_file=False)

        self.cut_off(taken)
        self.run_on(4)
        self.assertEqual((len(self.far.batches), set(self.statuses().values())), (1, {"completed"}))
        self.assertEqual(Counter(x[3] for x in self.account()), {"settled": 5})

    def test_stopped_while_the_batch_is_being_written(self) -> None:
        """建批那一件送到一半点了停止：送到底，交成一批，停着也能取回；不掐断弄成说不清。"""
        real = api_batch._lines

        def lines(*given: Any) -> Any:
            for n, line in enumerate(real(*given)):
                if n == 1:
                    self.disp.stop_book()
                yield line

        with mock.patch.object(api_batch, "_lines", lines):
            self.run_on()
        self.assertEqual((self.rows("SELECT state FROM batches"), len(self.far.batches), self.state()), ([("submitted",)], 1, ("stopped", "user_stop")))


class SentAndNotHeardOpenAi(SentAndNotHeard):
    which = "openai"

    def test_out_of_credit_is_said_plainly(self) -> None:
        self.far.on_create = [(429, "credit_balance_exhausted", "You have run out of credits.")]
        self.run_on()
        time.sleep(0.4)
        self.run_on(2)
        for words in ("余额用完了", "You have run out of credits."):
            self.assertIn(words, self.state()[1])
        self.assertEqual((self.far.batches, Counter(self.statuses().values())), ([], {"completed": 1, "uncertain": 4}))


def fail_after(count: int, meanwhile: Any) -> Any:
    """写到第几截就断线；断的那一刻先办 meanwhile。"""
    real, seen = ApiLink.write, []

    def write(self: Any, body: bytes) -> None:
        if b'"requests"' in body or seen:
            seen.append(1)
        if len(seen) >= count:
            meanwhile()
            raise ConnectionResetError
        real(self, body)

    return write


class ByFile(BatchCase):
    """先传文件再建批；结果也从文件里取。Gemini 式的大批、OpenAI 式的每一批都这样。"""

    reader = "_pieces"  # 上传时一截一截读文件的那个函数

    def setUp(self) -> None:
        super().setUp()
        small = mock.patch.object(GeminiBatch, "INLINE", 0)
        small.start()
        self.addCleanup(small.stop)
        add_orders(self.disp, 5)

    def test_a_broken_upload_is_not_a_submission(self) -> None:
        self.far.on_upload = ["drop"]
        self.run_on(3)
        self.assertEqual((self.far.uploads, len(self.far.batches), set(self.statuses().values())), (2, 1, {"completed"}))
        self.assertTrue(self.far.batches[0]["by_file"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM order_events WHERE event_type = 'attempt_uncertain'"), [(0,)])
        self.assertEqual(list((self.root / "书" / batches.FOLDER).iterdir()), [])  # 请求文件交完就删

    def test_an_upload_that_never_gets_through(self) -> None:
        self.far.on_upload = ["drop"] * 3
        self.run_on(2)
        self.assertEqual((self.far.batches, self.state()[0], Counter(self.statuses().values())), ([], "paused", {"completed": 1, "pending": 4}))
        self.assertIn("没有产生费用", self.state()[1])
        self.assertEqual(Counter(x[3] for x in self.account()), {"settled": 1, "released": 4})
        self.disp.resume_book()
        self.reopen()
        self.run_on(3)
        self.assertEqual((len(self.far.batches), set(self.statuses().values())), (1, {"completed"}))

    def test_stopped_while_uploading(self) -> None:
        real = getattr(api_batch, self.reader)

        def pieces(*given: Any) -> Any:
            self.disp.stop_book()
            yield from real(*given)

        with mock.patch.object(api_batch, self.reader, pieces):
            self.run_on()
        self.assertEqual((self.far.batches, self.state(), Counter(self.statuses().values())), ([], ("stopped", "user_stop"), {"completed": 1, "pending": 4}))
        self.assertEqual(self.store.recompute_summary()["reserved_micros"], 0)

    def test_the_other_prefix_of_a_state(self) -> None:
        self.far.prefix = "JOB_STATE_"
        self.run_on(3)
        self.assertEqual(set(self.statuses().values()), {"completed"})


class ByFileOpenAi(ByFile):
    which, reader = "openai", "_lines"


class SomeGoWrong(BatchCase):
    free = False  # 逐条出错的，对方写没写明不收费

    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 6)

    def spoil(self, unit: str, how: str) -> None:
        self.far.spoil = lambda key, material: how if material["units"][0]["unit_id"] == unit else ""

    def test_an_error_line_is_sent_once_more_at_once(self) -> None:
        self.spoil("U0003", "error")
        self.run_on(3)
        self.assertEqual((self.now_units(), len(self.far.batches), set(self.statuses().values())), (["U0001", "U0003"], 1, {"completed"}))
        mine = [x for x in self.account() if x[0] == "tl_3"]
        self.assertEqual(mine, [("tl_3", "initial", "failed_in_batch", "released" if self.free else "uncertain_charged", 1), ("tl_3", "refill", "processed", "settled", 0)])
        first, second = self.rows("SELECT attempt_id, refill_of FROM send_attempts WHERE order_id = 'tl_3' ORDER BY rowid")
        self.assertEqual((first[1], second[1]), (None, first[0]))
        self.assertIn("写明不收费" if self.free else "没有写明", self.rows("SELECT error_detail FROM send_attempts WHERE attempt_id = ?", first[0])[0][0])

    def test_a_refill_that_fails_again_is_not_sent_for_ever(self) -> None:
        self.spoil("U0003", "error")
        self.bad = lambda process, material: "不照格式" if material["units"][0]["unit_id"] == "U0003" else None
        self.run_on(3)
        self.assertEqual((self.now_units(), self.statuses()["tl_3"]), (["U0001", "U0003", "U0003"], "failed"))  # 补发一次，照平常带毛病再问一次

    def test_no_line_at_all_is_an_unknown_outcome(self) -> None:
        self.spoil("U0003", "missing")
        self.run_on(3)
        self.assertEqual((self.now_units(), self.statuses()["tl_3"]), (["U0001"], "uncertain"))
        self.assertEqual(Counter(self.statuses().values()), {"completed": 5, "uncertain": 1})

    def test_a_reply_nobody_can_read(self) -> None:
        self.spoil("U0003", "garble")
        self.run_on(3)
        self.assertEqual((self.now_units(), self.statuses()["tl_3"]), (["U0001"], "uncertain"))

    def test_a_bad_answer_follows_the_usual_rules(self) -> None:
        self.spoil("U0003", "truncate")
        self.run_on(3)
        self.assertEqual((self.now_units(), set(self.statuses().values())), (["U0001", "U0003"], {"completed"}))
        self.assertEqual([x[1] for x in self.account() if x[0] == "tl_3"], ["initial", "retry_with_feedback"])


class SomeGoWrongAnthropic(SomeGoWrong):
    which, free = "anthropic", True


class SomeGoWrongOpenAi(SomeGoWrong):
    which = "openai"


class NothingCameOfIt(BatchCase):
    held = True  # 没有结果的几件，占额留不留

    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 5)

    def expire(self, how: str = "EXPIRED") -> dict[str, Any]:
        self.far.ending = how
        self.run_on(3)
        self.assertEqual((len(self.now_units()), len(self.far.batches), self.state()[0]), (1, 1, "paused"))
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "pending": 4})
        (sheet,) = batches.undone(self.store)
        self.assertEqual((sheet["items"], sheet["choices"]), (4, [batches.AGAIN, batches.NOW_INSTEAD, batches.LEAVE]))
        self.assertEqual(sheet["still_held"], self.store.recompute_summary()["uncertain_charged_micros"])
        self.assertEqual(bool(sheet["still_held"]), self.held or how == "FAILED")  # 没有写明收不收费的，占额留着
        # 两种办法各约多少钱：原价正好是批处理价的两倍
        by_batch, at_once = (Decimal(sheet["cost"][k]["money"]) for k in (batches.AGAIN, batches.NOW_INSTEAD))
        self.assertAlmostEqual(at_once / by_batch, 2, places=4)
        self.assertGreater(by_batch, 0)
        return sheet

    def go_on(self) -> None:
        self.disp.resume_book()
        self.reopen()
        self.run_on(3)

    def test_expired_waits_for_the_reader(self) -> None:
        sheet = self.expire()
        self.go_on()  # 光点继续不会重办
        self.assertEqual((len(self.now_units()), len(self.far.batches), self.state()[0]), (1, 1, "paused"))
        self.assertEqual(batches.undone(self.store)[0]["token"], sheet["token"])

    def test_failed_and_sent_as_another_batch(self) -> None:
        sheet = self.expire("FAILED")
        self.far.ending = "SUCCEEDED"
        batches.settle_undone(self.store, sheet["batch"], sheet["token"], batches.AGAIN)
        self.go_on()
        self.assertEqual((len(self.now_units()), len(self.far.batches), set(self.statuses().values())), (1, 2, {"completed"}))

    def test_expired_and_done_at_once(self) -> None:
        sheet = self.expire()
        batches.settle_undone(self.store, sheet["batch"], sheet["token"], batches.NOW_INSTEAD)
        self.go_on()
        self.assertEqual((len(self.now_units()), len(self.far.batches), set(self.statuses().values())), (5, 1, {"completed"}))

    def test_left_alone(self) -> None:
        sheet = self.expire()
        self.assertEqual(batches.settle_undone(self.store, sheet["batch"], sheet["token"], batches.LEAVE), 0)
        self.assertEqual(batches.undone(self.store)[0]["token"], sheet["token"])

    def test_every_line_in_error_is_not_redone_at_full_price(self) -> None:
        self.far.spoil = lambda key, material: "error"
        self.run_on(3)
        self.assertEqual((len(self.now_units()), self.state()[0], batches.undone(self.store)[0]["items"]), (1, "paused", 4))

    def test_cancelled_by_the_reader(self) -> None:
        self.far.looks = None
        self.run_on()
        (batch,) = batches.facts(self.store)
        self.assertEqual(self.disp.batch_desk.cancel(batch["batch"]), "")
        self.run_on(2)  # 回应里带着一个错误项，仍照状态认
        self.assertEqual((self.far.cancels, len(self.now_units()), self.state()[0]), (1, 1, "paused"))
        self.assertIn("取消", batches.undone(self.store)[0]["why"])


class SmallBatches(BatchCase):
    """一批至多两件，五件分成一件探路、两批各两件。交出去以后就照整批的规矩，不因为件数少就当成零星件即时办。"""

    rules = {"max_items": 2}
    sizes = [2, 2]
    kept = True  # 逐条出错的没有写明收不收费，占额留着

    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 5)

    def all_in_error(self) -> list[dict[str, Any]]:
        self.far.spoil = lambda key, material: "error"
        self.run_on(5)
        sheets = batches.undone(self.store)
        self.assertEqual((self.now_units(), len(self.far.batches), self.state()[0]), (["U0001"], len(self.sizes), "paused"))
        self.assertEqual(sorted((s["items"] for s in sheets), reverse=True), self.sizes)
        self.assertEqual([x for x in self.account() if x[1] == "refill"], [])
        self.held_for(4)
        return sorted(sheets, key=lambda s: -s["items"])

    def held_for(self, count: int) -> None:
        """头一次交的那几件：没写明的占额还在，写明不收费的已经放掉。"""
        first = [x for x in self.account() if x[2] == "failed_in_batch"]
        self.assertEqual(Counter(x[3] for x in first), {"uncertain_charged" if self.kept else "released": count})
        self.assertEqual(bool(self.store.recompute_summary()["uncertain_charged_micros"]), self.kept)

    def go_on(self) -> None:
        self.disp.resume_book()
        self.reopen()
        self.run_on(5)

    def units(self, sheet: dict[str, Any]) -> list[str]:
        return [f"U{int(o[3:]):04d}" for (o,) in self.rows("SELECT order_id FROM work_orders WHERE batch_hold = ? ORDER BY order_id", sheet["batch"])]

    def test_all_in_error_waits_for_the_reader(self) -> None:
        self.all_in_error()

    def test_left_alone_and_opened_again_sends_nothing(self) -> None:
        for sheet in self.all_in_error():
            self.assertEqual(batches.settle_undone(self.store, sheet["batch"], sheet["token"], batches.LEAVE), 0)
        self.far.spoil = lambda key, material: ""
        for _ in range(2):
            self.go_on()
            self.assertEqual((self.now_units(), len(self.far.batches), self.state()[0]), (["U0001"], len(self.sizes), "paused"))
        self.assertEqual(sorted((s["items"] for s in batches.undone(self.store)), reverse=True), self.sizes)
        self.held_for(4)

    def test_only_the_one_chosen_goes_as_another_batch(self) -> None:
        *others, small = self.all_in_error()
        mine, before = self.units(small), self.batch_units()
        self.far.spoil = lambda key, material: ""
        batches.settle_undone(self.store, small["batch"], small["token"], batches.AGAIN)
        self.go_on()
        self.assertEqual((self.now_units(), self.batch_units()[len(before):], len(self.far.batches)), (["U0001"], mine, len(self.sizes) + 1))
        self.only_these_are_done(mine, others)

    def test_only_the_one_chosen_goes_at_once(self) -> None:
        *others, small = self.all_in_error()
        mine = self.units(small)
        self.far.spoil = lambda key, material: ""
        batches.settle_undone(self.store, small["batch"], small["token"], batches.NOW_INSTEAD)
        self.go_on()
        self.assertEqual((sorted(self.now_units()), len(self.far.batches)), (["U0001", *mine], len(self.sizes)))
        self.only_these_are_done(mine, others)

    def only_these_are_done(self, mine: list[str], others: list[dict[str, Any]]) -> None:
        """选了的那一批办成，另一批还等着；再点继续也不重发，原来那几件的占额照旧。"""
        done = {"U0001", *mine}
        sent = (len(self.service.received), len(self.far.items()))
        self.go_on()
        self.assertEqual((len(self.service.received), len(self.far.items())), sent)
        self.assertEqual({f"U{int(k[3:]):04d}" for k, v in self.statuses().items() if v == "completed"}, done)
        self.assertEqual([(s["batch"], s["items"]) for s in batches.undone(self.store)], [(s["batch"], s["items"]) for s in others])
        self.held_for(4)

    def test_one_of_two_in_error_is_sent_once_more_at_once(self) -> None:
        self.far.spoil = lambda key, material: "error" if material["units"][0]["unit_id"] == "U0003" else ""
        self.run_on(5)
        self.one_refilled()

    def test_a_reply_already_kept_still_counts_when_fetched_again(self) -> None:
        """两件一成一错，成的那件刚落盘就断了；再取的时候结果里连它也没有了：它仍算办成，这一批不算全败，也不重复入账。"""
        self.far.spoil = lambda key, material: "error" if material["units"][0]["unit_id"] == "U0003" else ""
        desk, real, seen = self.disp.batch_desk, self.disp.batch_desk._fault, []

        def cut(point: str) -> None:
            real(point)
            if point == "batch_reply_persisted" and not seen:
                seen.append(point)
                raise KeyboardInterrupt

        with mock.patch.object(desk, "_fault", cut), self.assertRaises(KeyboardInterrupt):
            self.run_on(5)
        self.assertEqual(self.now_units(), ["U0001"])
        kept = {k for (k,) in self.rows("SELECT batch_key FROM send_attempts WHERE batch_id IS NOT NULL AND raw_response_json IS NOT NULL")}
        self.assertEqual(len(kept), 1)
        self.reopen()
        link = api_batch.LINKS[self.which]
        results = link.results
        with mock.patch.object(link, "results", lambda me, note, look: [x for x in results(me, note, look) or [] if x.key not in kept] or None):
            self.run_on(5)
        self.one_refilled()

    def one_refilled(self) -> None:
        self.assertEqual((self.now_units(), len(self.far.batches), batches.undone(self.store)), (["U0001", "U0003"], len(self.sizes), []))
        self.assertEqual(set(self.statuses().values()), {"completed"})
        self.assertEqual(Counter((x[0], x[1]) for x in self.account()), dict.fromkeys([(f"tl_{i}", "initial") for i in range(1, 6)] + [("tl_3", "refill")], 1))
        self.assertEqual([x[3] for x in self.account() if x[0] == "tl_2"], ["settled"])
        self.assertEqual(len(self.store.list_artifact_versions("U0002", artifact_kind="translation")), 1)


class SmallBatchesAnthropic(SmallBatches):
    which, kept = "anthropic", False


class SmallBatchesOpenAi(SmallBatches):
    which = "openai"


class OneLeftOver(SmallBatches):
    """一批至多三件：三件一批，尾巴一件自成一批。这一件出错就是整批全败，一样等读者选。"""

    rules = {"max_items": 3}
    sizes = [3, 1]


class HalfCameOfIt:
    """过期、取消以前办完了几条的：办完的收下，没轮到的不自动重办，占额照写明的放掉。"""

    def test_what_was_done_is_kept_and_the_rest_waits_for_the_reader(self) -> None:
        self.far.ending, self.far.partial = "EXPIRED", 1
        self.run_on(3)
        self.assertEqual((Counter(self.statuses().values()), len(self.now_units()), self.state()[0]), ({"completed": 2, "pending": 3}, 1, "paused"))
        (sheet,) = batches.undone(self.store)
        self.assertEqual((sheet["items"], sheet["still_held"], self.store.recompute_summary()["reserved_micros"]), (3, 0, 0))
        self.far.ending = "SUCCEEDED"
        batches.settle_undone(self.store, sheet["batch"], sheet["token"], batches.AGAIN)
        self.go_on()
        self.assertEqual((len(self.now_units()), len(self.far.batches), set(self.statuses().values())), (1, 2, {"completed"}))


class NothingCameOfItAnthropic(HalfCameOfIt, NothingCameOfIt):
    which, held = "anthropic", False
    test_failed_and_sent_as_another_batch = None  # 这一家没有整批失败这种结局


class NothingCameOfItOpenAi(HalfCameOfIt, NothingCameOfIt):
    which, held = "openai", False

    def test_a_count_that_does_not_add_up_frees_nothing(self) -> None:
        """取消了的批说办完两条，结果里只有一条：缺的那几条说不清收没收费，占额都留着，照结果不明等读者定。"""
        self.far.ending, self.far.partial = "CANCELLED", 2
        self.far.spoil = lambda key, material: "missing" if key.endswith("-00002") else ""
        real = type(self.far)._told

        def told(far: Any, b: dict[str, Any], *, whole: bool) -> dict[str, Any]:
            out = real(far, b, whole=whole)
            out["request_counts"]["completed"] += 1 if b["results"] else 0
            return out

        with mock.patch.object(type(self.far), "_told", told):
            self.run_on(3)
        self.assertEqual((Counter(self.statuses().values()), batches.undone(self.store)), ({"completed": 2, "uncertain": 3}, []))
        held = self.rows("SELECT accounting_state, reserved_max_cost_micros > 0 FROM send_attempts WHERE outcome = 'uncertain'")
        self.assertEqual(held, [("uncertain_charged", 1)] * 3)


class OfficialAnthropic(BatchCase):
    """官方地址上能开金额保护的型号，发的时候改接本机：开着保护、用着缓存走批。"""

    which, official = "anthropic", True

    def test_guarded_and_cached_all_the_way(self) -> None:
        ref = self.plan["default"]
        self.plan["cache"] = {ref: cache_policy.scheme(self.fact, PRICE)}
        with d_draft.writing(self.store) as w:
            money_guard.write(w, {"on": True, "cap_nano": 60 * money_guard.NANO, "currency": "USD", "rates": {ref: money_guard.locked(PRICE, True)}, "accounts": [], "token": ""})
        add_orders(self.disp, 6)
        self.run_on(4)
        self.assertEqual((set(self.statuses().values()), self.state()), ({"completed"}, ("running", None)))  # 回件写着批处理的服务档，不拦后面的
        mark = {"type": "ephemeral", "ttl": "1h"}
        sent = [json.loads(self.service.received[0]["body"]), *(x["request"] for x in self.far.items())]
        self.assertEqual([x["system"][-1]["cache_control"] for x in sent], [mark] * 6)  # 探路的那一件和批里的写法一样
        spent, tiers = 0, Counter()
        for batch, raw in self.rows("SELECT batch_id, raw_response_json FROM send_attempts"):
            told = json.loads(raw)["usage"]["原始"]
            fresh, back, read, write = (told[k] for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            tiers[told.get("service_tier")] += 1
            if batch:  # 每百万：输入 1、输出 6、缓存读 0.1、一小时写 1；写明 global 的不加价
                spent += fresh * 1000 + back * 6000 + read * 100 + write * 1000
            else:  # 没写推理地点的照 1.1 倍
                spent += (fresh * 2000 + back * 12000) * 11 // 10
        self.assertEqual(tiers, {None: 1, "batch": 5})
        found = money_guard.tally(money_guard.ledger(self.store), [], "USD")
        self.assertEqual((found.spent, found.held, found.odd, found.unknown), (spent, 0, [], []))
        self.assertGreater(sum(json.loads(r[0])["usage"]["cache_read"] for r in self.rows("SELECT raw_response_json FROM send_attempts")), 0)

    def test_a_batch_price_never_signed_for_stops_the_round(self) -> None:
        ref = self.plan["default"]
        with d_draft.writing(self.store) as w:
            money_guard.write(w, {"on": True, "cap_nano": 60 * money_guard.NANO, "currency": "USD", "rates": {ref: money_guard.locked(PRICE)}, "accounts": [], "token": ""})
        add_orders(self.disp, 5)
        self.run_on(2)
        self.assertEqual((self.far.batches, self.state()[0]), ([], "paused"))
        self.assertIn("没有确认过", self.state()[1])


class OfficialOpenAi(BatchCase):
    which, official = "openai", True

    def test_asks_the_official_service_not_to_keep_the_requests(self) -> None:
        add_orders(self.disp, 5)
        self.run_on(3)
        self.assertEqual((self.far.quiet, set(self.statuses().values())), (4, {"completed"}))


class StoppedAndPutDown(BatchCase):
    def setUp(self) -> None:
        super().setUp()
        add_orders(self.disp, 5)
        self.far.looks = None
        self.run_on()
        self.assertEqual((len(self.far.batches), Counter(self.statuses().values())), (1, {"completed": 1, "in_progress": 4}))

    def test_fetched_while_stopped(self) -> None:
        add_orders(self.disp, 1, first=9)
        self.disp.stop_book()
        self.far.finish()
        self.run_on()
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "in_progress": 4, "pending": 1})  # 停着的不自己去问
        self.assertEqual(self.disp.batch_desk.collect(force=True), 1)
        self.assertEqual((Counter(self.statuses().values()), self.state()[0]), ({"completed": 5, "pending": 1}, "stopped"))
        self.assertEqual((len(self.now_units()), len(self.far.batches)), (1, 1))  # 对方没有收到新件

    def test_a_dead_process_does_not_lose_what_is_away(self) -> None:
        self.reopen()
        self.run_on()
        self.assertEqual(Counter(self.statuses().values()), {"completed": 1, "in_progress": 4})
        self.far.finish()
        self.run_on(2)
        self.assertEqual((set(self.statuses().values()), len(self.far.batches)), ({"completed"}, 1))

    def test_put_down_is_not_a_stop(self) -> None:
        before, listed = commission.stops(self.store), self.disp.go_on_list()["token"]
        self.assertTrue(batches.put_down(self.store))
        self.assertEqual((commission.stops(self.store), commission.halts(self.store), self.state()[0]), (before, 0, "running"))
        self.assertTrue(self.disp.put_down())
        self.far.finish()
        add_orders(self.disp, 1, first=9)
        self.run_on(2)  # 这个进程还活着，也不再发新件；已经办完的照收
        self.assertEqual((len(self.now_units()), self.statuses()["tl_9"]), (1, "pending"))
        self.assertIsNone(self.disp.claim_next_attempt())
        self.store.conn.execute("DELETE FROM work_orders WHERE order_id = 'tl_9'")
        self.assertEqual(self.disp.go_on_list()["token"], listed)  # 看过的清单照旧作数
        self.reopen()
        self.assertFalse(self.disp.put_down())  # 重新起来的不受上一次影响

    def test_not_put_down_while_anything_else_is_on(self) -> None:
        for outcome in ("in_flight", "received_unprocessed"):
            with self.subTest(outcome):
                self.store.conn.execute("UPDATE send_attempts SET outcome = ? WHERE order_id = 'tl_1'", (outcome,))
                self.assertFalse(batches.put_down(self.store))
        self.store.conn.execute("UPDATE send_attempts SET outcome = 'processed' WHERE order_id = 'tl_1'")
        for state in ("building", "submitting"):
            with self.subTest(state):
                self.store.conn.execute("UPDATE batches SET state = ?", (state,))
                self.assertFalse(batches.put_down(self.store))
        self.store.conn.execute("UPDATE batches SET state = 'submitted'")
        self.disp.stop_book()
        self.assertFalse(batches.put_down(self.store))  # 读者停过的，不能改口说没停
        self.assertEqual(self.rows("SELECT COUNT(*) FROM order_events WHERE event_type = ?", batches.PUT_DOWN), [(0,)])

    def test_a_book_with_something_away_cannot_be_taken_elsewhere(self) -> None:
        from xinyiju.storage import BookBusyError

        self.disp.stop_book()
        with self.assertRaises(BookBusyError):
            self.store.prepare_for_backup()
        self.assertEqual(len(batches.outside(self.store)), 1)

    def test_fetching_twice_counts_once(self) -> None:
        self.far.finish()
        self.run_on(2)
        before = (self.account(), self.store.recompute_summary(), self.rows("SELECT COUNT(*) FROM artifact_versions"))
        self.store.conn.execute("UPDATE batches SET state = 'submitted', next_check_at = 0")
        self.run_on(2)
        self.assertEqual((self.account(), self.store.recompute_summary(), self.rows("SELECT COUNT(*) FROM artifact_versions")), before)
        self.assertEqual(len(self.now_units()), 1)


class InTurns(BatchCase):
    rules = {"queue_items": 2}

    def test_a_small_queue_is_worked_through_without_the_reader(self) -> None:
        """排队额度一次只装两件：探路一件，其余六件分三次，前面的办完才交后面的，中间不停。"""
        add_orders(self.disp, 7)
        item = {"tokens": 1, "bytes": 1}
        self.assertEqual(batches.trips([item] * 6, {"queue_items": 2}), 3)
        self.run_on(8)
        self.assertEqual((self.far.log, self.state()[0]), (["建批 1", "办完 1", "建批 2", "办完 2", "建批 3", "办完 3"], "running"))
        self.assertEqual((len(self.now_units()), len(self.far.items()), set(self.statuses().values())), (1, 6, {"completed"}))


class WithinTheQueue(BatchCase):
    def test_what_is_away_never_exceeds_the_quota(self) -> None:
        """一轮装不进额度：不等对方拒绝，自己分几次交。对方那里同时排着的从来没有超过。"""
        add_orders(self.disp, 9)
        order = self.store.conn.execute("SELECT * FROM work_orders WHERE order_id = 'tl_2'").fetchone()
        one = self.disp.batch_desk._measure(self.disp.connectors.get("api"), order)
        self.assertEqual(one["tokens"], one["bound"].input_tokens)  # 和占额里的输入上界是同一个数
        quota = 3 * one["tokens"]
        self.use(queue_tokens=quota)
        self.run_on(10)
        self.assertEqual((self.far.most["items"], len(self.far.batches), len(self.far.items()), len(self.now_units())), (3, 3, 8, 1))
        self.assertLessEqual(self.far.most["tokens"], quota)
        self.assertEqual((set(self.statuses().values()), self.state()[0]), ({"completed"}, "running"))


class WithinTheQueueOpenAi(WithinTheQueue):
    which = "openai"


class AllAtOnce(BatchCase):
    rules = {"max_items": 2}

    def test_every_batch_of_a_round_leaves_before_the_first_comes_back(self) -> None:
        add_orders(self.disp, 7)
        self.run_on(4)
        self.assertEqual(self.far.log[:3], ["建批 1", "建批 2", "建批 3"])
        self.assertEqual((len(self.now_units()), len(self.far.items()), set(self.statuses().values())), (1, 6, {"completed"}))


class OneInDoubt(BatchCase):
    rules = {"max_items": 2}

    def test_nothing_more_leaves_until_the_doubt_is_cleared(self) -> None:
        self.far.on_create = ["swallow"]
        add_orders(self.disp, 7)
        with mock.patch.object(self.disp.batch_desk, "collect", lambda **_: 0):
            self.run_on(2)
        self.assertEqual((len(self.far.batches), self.rows("SELECT state FROM batches")), (1, [("unsure",)]))
        self.run_on(4)
        self.assertEqual((len(self.far.batches), len(self.far.items()), set(self.statuses().values())), (3, 6, {"completed"}))


class NotEnoughRoom(BatchCase):
    def test_a_round_that_does_not_fit_stays_home_and_says_how_short(self) -> None:
        add_orders(self.disp, 5)
        one = self.disp.go_on_list()["ordinary"][0]["hold"]
        self.store.conn.execute("UPDATE book_meta SET budget_limit_micros = ?", (one * 3,))  # 放得下探路的，放不下四件一起
        self.run_on(2)
        self.assertEqual((self.state(), self.far.batches, len(self.now_units())), (("paused", "budget_exhausted"), [], 1))
        self.assertRegex(batches.short_words(self.store), "整批提交 4 项.*还差")
        self.disp.resume_book(increase_budget_to_micros=one * 6)
        self.reopen()
        self.run_on(3)
        self.assertEqual((len(self.far.items()), set(self.statuses().values())), (4, {"completed"}))


class SevenRounds(unittest.TestCase):
    """七轮里谁走批：只看单子那几行，在内存里的空库上摆。"""

    ROUNDS = {  # 轮 → [(工序名, 工序, 步)]
        1: [("接续", "seam_observe", 1), ("对校", "proofread", 1)], 2: [("照录", "transcribe", 1)], 5: [("对校", "proofread", 2)],
        11: [("翻译", "translate", 1)], 12: [("校对", "copyedit", 1)], 13: [("译文复看", "translation_review", 1)], 72: [("写注", "note_write", 1), ("导读", "guide", 1)]}

    def setUp(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript(storage._SCHEMA_SQL)
        self.store = SimpleNamespace(conn=conn, get_book_meta=lambda: {"consecutive_epoch": 0})
        self.made = 0

    def order(self, round_no: int, process: str, step: int, status: str = "pending", **more: Any) -> str:
        self.made += 1
        row = {"order_id": f"o{self.made:03d}", "round_no": round_no, "process_name": process, "connector_name": "api", "model_name": "m", "target_units_json": "[]",
               "remaining_units_json": "[]", "max_cost_micros": 1, "current_step": step, "status": status, "created_at": self.made, "updated_at": 0, **more}
        self.store.conn.execute(f"INSERT INTO work_orders ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        return row["order_id"]

    def sent(self, order: str, round_no: int, step: int, outcome: str = "processed") -> None:
        self.store.conn.execute("INSERT INTO send_attempts (attempt_id, order_id, step_no, attempt_reason, sent_units_json, request_payload_json, connector_name, model_name, "
                                "reserved_max_cost_micros, accounting_state, outcome, sent_at, round_no) VALUES (?, ?, ?, 'initial', '[]', '{}', 'api', 'm', 1, 'settled', ?, 0, ?)",
                                (f"a{order}{step}", order, step, outcome, round_no))

    def sort(self, round_no: int, chosen: list[str]) -> Any:
        phase = d_phase.Phase(1, d_phase.WHOLE, ("p1",), None, (), None)
        with mock.patch.object(plans, "current", lambda _: {batches.FIELD: chosen}), mock.patch.object(d_phase, "phases", lambda _: [phase]):
            return batches.sort_out(self.store, round_no, None)

    def test_each_round_by_batch_and_at_once(self) -> None:
        for round_no, kinds in self.ROUNDS.items():
            with self.subTest(round_no):
                self.store.conn.execute("DELETE FROM send_attempts")
                self.store.conn.execute("DELETE FROM work_orders")
                made = {k[0]: [self.order(round_no, k[1], k[2]) for _ in range(4)] for k in kinds}
                every = {o for some in made.values() for o in some}
                self.assertFalse((self.sort(round_no, []) or batches.Sorting()).hold)  # 都即时
                others = [n for n in batches.names() if n not in made]
                self.assertFalse(self.sort(round_no, others).hold)  # 选的是别的工序，这一轮照旧
                got = self.sort(round_no, list(batches.names()))
                self.assertEqual((got.probes, got.hold, got.wave), ({some[0] for some in made.values()}, every - {some[0] for some in made.values()}, {}))  # 每道先探一件
                for name, process, step in kinds:
                    self.store.conn.execute("UPDATE work_orders SET status = 'completed' WHERE order_id = ?", (made[name][0],))
                    self.sent(made[name][0], round_no, step)
                got = self.sort(round_no, list(batches.names()))
                self.assertEqual((got.probes, {r["order_id"] for r in got.wave["m"]}), (set(), got.hold))
                self.assertEqual(got.hold, every - {some[0] for some in made.values()})

    def test_mixed_choices_in_one_round(self) -> None:
        """同一轮里接续走批、对校即时：各走各的。"""
        seams = [self.order(1, "seam_observe", 1) for _ in range(4)]
        looks = [self.order(1, "proofread", 1) for _ in range(4)]
        got = self.sort(1, ["接续"])
        self.assertEqual((got.probes, got.hold), ({seams[0]}, set(seams[1:])))
        self.assertFalse(got.hold & set(looks))

    def test_the_guide_goes_along_with_the_notes(self) -> None:
        """导读一本只有一件，和写注同一个型号的，跟着探过路的写注一起交，不各自探路。"""
        notes, guide = [self.order(72, "note_write", 1) for _ in range(4)], self.order(72, "guide", 1)
        self.assertEqual(self.sort(72, ["写注", "导读"]).probes, {notes[0]})
        self.store.conn.execute("UPDATE work_orders SET status = 'completed' WHERE order_id = ?", (notes[0],))
        self.sent(notes[0], 72, 1)
        self.assertEqual({r["order_id"] for r in self.sort(72, ["写注", "导读"]).wave["m"]}, {*notes[1:], guide})

    def test_only_a_first_sending_may_go_by_batch(self) -> None:
        for more in ({"next_attempt_reason": "retry_with_feedback"}, {"next_attempt_reason": "refill"}, {"split_used": 1}, {"single_send": 1}, {"way": "now"}):
            with self.subTest(more):
                self.store.conn.execute("DELETE FROM work_orders")
                for _ in range(5):
                    self.order(11, "translate", 1, **more)
                self.assertFalse(self.sort(11, ["翻译"]).hold)

    def test_trial_and_later_rounds_are_always_at_once(self) -> None:
        for round_no, process, step in ((14, "translate", 1), (15, "copyedit", 1), (16, "translation_review", 1), (3, "reading_review", 1), (8, "proofread", 1), (2, "transcribe", 2)):
            with self.subTest(round_no=round_no, process=process, step=step):
                self.store.conn.execute("DELETE FROM work_orders")
                for _ in range(5):
                    self.order(round_no, process, step)
                self.assertFalse(self.sort(round_no, list(batches.names())).hold)


class Numbers(unittest.TestCase):
    """不碰书、不碰网络的几样。"""

    def test_cutting(self) -> None:
        items = [{"tokens": 10, "bytes": 5, "n": n} for n in range(7)]
        none = {"batches": 0, "items": 0, "tokens": 0}

        def sizes(rules: dict[str, Any], queued: dict[str, int] = none) -> list[int]:
            return [len(x) for x in batches.cut(items, rules, queued)]

        self.assertEqual(sizes({"queue_items": 99}), [7])
        self.assertEqual(sizes({"max_items": 3}), [3, 3, 1])
        self.assertEqual(sizes({"max_bytes": 10}), [2, 2, 2, 1])
        self.assertEqual(sizes({"queue_tokens": 35}), [3])
        self.assertEqual(sizes({"max_items": 2, "max_batches": 2}), [2, 2])
        self.assertEqual(sizes({"queue_tokens": 35}, {"batches": 1, "items": 3, "tokens": 30}), [])
        self.assertEqual(sizes({"queue_tokens": 5}), [1])  # 一件就超过额度的，照样单独交，不死等
        self.assertEqual(batches.trips(items, {"queue_tokens": 35}), 3)

    def test_the_service_tier_is_read_with_the_records_in_hand(self) -> None:
        for told, batch, odd in (("standard", False, 0), ("standard", True, 0), ("SERVICE_TIER_STANDARD", True, 0), (None, True, 0), ("batch", True, 0),
                                 ("batch", False, 1), ("priority", True, 1), ("priority", False, 1)):
            with self.subTest(told=told, batch=batch):
                raw = {"input_tokens": 1, "output_tokens": 1, **({"service_tier": told} if told else {})}
                self.assertEqual(len(money_guard._odd(raw, batch)), odd)
        self.assertEqual(len(money_guard._odd({"input_tokens": 1, "mystery_fee": 3}, True)), 1)

    def test_the_price_of_a_batch_is_never_made_up(self) -> None:
        from xinyiju import connections

        self.assertIsNone(connections.batch_price({"input": "2", "output": "12"}))
        self.assertEqual(connections.batch_price(PRICE)["output"], "6")

    def test_the_amount_must_hold_the_widest_round_too(self) -> None:
        """金额保护至少要多少，手算：已花 0.5；往下输入一百万照 1 是 1，输出十万照 6 是 0.6；最大的一轮十件各占一万，照最贵的 6 再乘 1.1 是 0.66。"""
        can = {"rates": {"x": money_guard.locked(PRICE, True)}}
        est = {"分项": [{"型号引用": "x", "批处理": True, "低输入": 0, "低输出": 0, "高输入": 1_000_000, "高输出": 100_000}],
               "批处理各轮": [{"轮": "翻译", "各件": [{"型号引用": "x", "批处理": True, "件数": 10, "单件最大": 10_000}]}, {"轮": "照录", "各件": [{"型号引用": "x", "批处理": True, "件数": 9, "单件最大": 10_000}]}]}
        spent = money_guard.Sum(spent=money_guard.NANO // 2)
        self.assertEqual(money_guard._batch_need(can, spent, est), "2.76")
        self.assertIsNone(money_guard._batch_need({"rates": {}}, spent, est))  # 说不出价的不编数

    def test_no_quota_no_batch(self) -> None:
        """没填排队额度的型号：选批处理的时候拦下，说清缺什么、去哪里填；填上一样就能选。"""
        fact = {**w.fact("gemini"), "batch": {**w.fact("gemini")["batch"], "queue_tokens": None}}
        with self.assertRaisesRegex(ValueError, "没有填排队额度.*模型服务.*限额页"):
            batches.choose({batches.FIELD: ["翻译"]}, None, lambda _: "x", {"x": fact})
        self.assertEqual(batches.choose({batches.FIELD: []}, None, lambda _: "x", {"x": fact}), {batches.FIELD: []})
        fact["batch"]["queue_items"] = 5
        self.assertEqual(batches.choose({batches.FIELD: ["翻译"]}, None, lambda _: "x", {"x": fact}), {batches.FIELD: ["翻译"]})

    def test_words_nobody_documented_are_not_guessed(self) -> None:
        """文档、实收里没有的状态和种类：状态当还没有结果，条目当结果里没有。"""
        a, o = AnthropicBatch(None), OpenAiBatch(None)
        self.assertEqual([a._made({"id": "x", "processing_status": s}).state for s in ("in_progress", "canceling", "something_new", None)], ["running"] * 4)
        self.assertEqual([o._made({"id": "x", "status": s}).state for s in ("validating", "in_progress", "finalizing", "cancelling", "something_new", None)], ["running"] * 6)
        self.assertIsNone(a._one({"custom_id": "k", "result": {"type": "something_new"}}))
        self.assertIsNone(o._one({"custom_id": "k", "response": None, "error": {"code": "something_new"}}))
        self.assertEqual([o._one({"custom_id": "k", "response": None, "error": {"code": "batch_expired"}}).kind, a._one({"custom_id": "k", "result": {"type": "expired"}}).kind], ["undone"] * 2)

    def test_what_a_service_may_say(self) -> None:
        link = GeminiBatch(None)
        for told, how in (("BATCH_STATE_SUCCEEDED", "done"), ("JOB_STATE_SUCCEEDED", "done"), ("BATCH_STATE_EXPIRED", "expired"), ("BATCH_STATE_RUNNING", ""),
                          ("BATCH_STATE_SOMETHING_NEW", ""), ("SUCCEEDED", ""), (None, "")):
            self.assertEqual(link._state({"metadata": {"state": told}, "error": {"code": 13}, "done": True})[1], how)

    def test_the_interval_grows(self) -> None:
        self.assertEqual((CONFIG.batch_look_seconds, type(CONFIG)().batch_look_seconds, type(CONFIG)().batch_look_most_seconds), (0.0, 30.0, 300.0))


if __name__ == "__main__":
    unittest.main()
