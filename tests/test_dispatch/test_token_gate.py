"""Token 这本账和它的闸。全用假钥匙和假传输。

预期的数要么写死（回件是手写的，里面的用量就是那几个），要么从假传输实收的请求字节手算，不拿书库里的账当答案。
占额的算法：说明和材料的 UTF-8 字节数＋2048＋每一段 64，再加请求里写的输出封顶。
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from typing import Any
from unittest import mock

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from tests.x_deepseek import FakeWire
from tests.x_deepseek import connector as old_connector
from xinyiju import commission as cm
from xinyiju import connections, front_desk, quote
from xinyiju import d_draft as d
from xinyiju import plan as plans
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, ConnectorResponse
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

OPENAI, ANTHROPIC, GEMINI = "openai/gpt-5.4-2026-03-05", "anthropic/claude-opus-5-6", "gemini/gemini-3-flash-preview"
DEEPSEEK = "deepseek/deepseek-flash"
UNITS = [WorkUnit("U0001", {"source_text": "First line."}), WorkUnit("U0002", {"source_text": "Second line."})]
GOOD = json.dumps({"segments": [{"segment_id": "U0001", "translation": "第一段。", "new_names": []},
                                {"segment_id": "U0002", "translation": "第二段。", "new_names": []}]}, ensure_ascii=False)
CAP = 10_000_000


def on_the_wire(sent: dict[str, Any]) -> int:
    """照实收的那一次请求手算占额。"""
    body = json.loads(sent["body"])
    if "systemInstruction" in body:
        texts = [body["systemInstruction"]["parts"][0]["text"], body["contents"][0]["parts"][0]["text"]]
        output = body["generationConfig"]["maxOutputTokens"]
    else:
        texts = [body["system"]] if "system" in body else []
        texts += [m["content"] for m in body["messages"]]
        output = body.get("max_tokens") or body["max_completion_tokens"]
    return sum(len(t.encode("utf-8")) for t in texts) + 2048 + 64 + output


class Ledger(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("gate_")
        self.addCleanup(rmtree_safe, self.root)
        patch = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        patch.start()
        self.addCleanup(patch.stop)
        self.now = 1_800_000_000.0
        self.keys: dict[tuple[str, str], str] = {
            (p, connections.OFFICIAL[p]["base"]): w.FAKE_KEY for p in connections.OFFICIAL}

    # --- 搭书 ---

    def book(self, name: str = "书", *, default: str = OPENAI, processes: dict[str, str] | None = None, cap: int = CAP,
             book_id: str = "b1") -> BookStore:
        store = BookStore.create_book(self.root / name, book_id=book_id, title="同一个书名", selected_connector_name="api",
                                      selected_model=default, budget_limit_micros=cap)
        self.addCleanup(store.close)
        self.grant(store, plans.make({"default": default, "processes": processes or {}}), cap)
        return store

    def grant(self, store: BookStore, plan: dict[str, Any], cap: int = CAP) -> None:
        with d.writing(store) as writer:
            cm.grant(writer, {"stage": cm.TRANSLATING, "token": "0123456789ab", "pages": ["p1", "p2"], "model": plan["default"],
                              "cap_micros": cap, "basis": {"单子": "正式报价"},
                              "choices": {"试读几页": 1, "不译的段": [], "收在书末": [], cm.SERVICE: plan}})

    def dispatcher(self, store: BookStore, wire: w.ApiWire, **more: Any) -> BookDispatcher:
        link = ApiConnector(key=lambda f: Secret(k) if (k := self.keys.get((f["connection"], f["base"]))) else None,
                            services=plans.services, rates=lambda ref: None, transport=wire)
        link.bind_book(store)
        made = BookDispatcher(store, ConnectorRegistry({"api": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0, max_in_flight_orders=8), **more)
        self.addCleanup(made.close)
        return made

    def order(self, disp: BookDispatcher, order_id: str = "tl_1", process: str = "translate", round_no: int = 11,
              units: list[WorkUnit] | None = None, **more: Any) -> None:
        disp.create_work_order(order_id=order_id, round_no=round_no, process_name=process, max_cost_micros=1,
                               units=units or UNITS, **more)

    def one(self, disp: BookDispatcher) -> Any:
        claimed = disp.claim_next_attempt()
        if claimed is not None:
            disp.execute_claimed_attempt(claimed)
        return claimed

    def yes(self, disp: BookDispatcher, again: int | None = None) -> None:
        """读者对着正等他定的那一件同意再付一次；again 是单子上写的再占多少。"""
        (item,) = disp.uncertain_items()
        self.assertTrue(item["can_reissue"], item["why_not"])
        if again is not None:
            self.assertEqual(item["again"], again)
        disp.grant_reissue(item["attempt"], item["token"])

    def money(self, store: BookStore) -> tuple[int, int, int]:
        s = store.recompute_summary()
        return s["settled_micros"], s["reserved_micros"], s["uncertain_charged_micros"]

    def attempts(self, store: BookStore) -> list[tuple]:
        return [tuple(r) for r in store.conn.execute(
            "SELECT model_name, accounting_state, reserved_max_cost_micros, actual_cost_micros, cost_estimated, raw_response_json IS NULL "
            "FROM send_attempts ORDER BY rowid")]

    def price(self) -> int:
        """两个单位的翻译单子交给 openai 那一个型号发一次占多少：另开一本书发一次，照实收的字节算。"""
        wire = w.ApiWire(w.openai(GOOD))
        disp = self.dispatcher(self.book("量一量"), wire)
        self.order(disp)
        self.one(disp)
        return on_the_wire(wire.sent[0])


class LastBalance(Ledger):
    def test_one_token_short_stops_and_exactly_enough_goes(self) -> None:
        need = self.price()
        for name, cap, sends in (("差一", need - 1, 0), ("正好", need, 1)):
            wire = w.ApiWire(w.openai(GOOD))
            store = self.book(name, cap=cap)
            disp = self.dispatcher(store, wire)
            self.order(disp)
            self.one(disp)
            self.assertEqual(len(wire.sent), sends, name)
            self.assertEqual(self.money(store), (150 * sends, 0, 0), name)
            if not sends:
                self.assertEqual(store.get_book_meta()["stop_reason"], "budget_exhausted")

    def test_two_windows_on_the_last_balance_send_once(self) -> None:
        need = self.price()
        store = self.book(cap=2 * need - 1)
        setup = self.dispatcher(store, w.ApiWire())
        self.order(setup, "tl_1")
        self.order(setup, "tl_2")
        wire = w.ApiWire(w.openai(GOOD), w.openai(GOOD))
        claimed, start, both = [], threading.Barrier(2), threading.Barrier(2)

        def window() -> None:
            mine = BookStore.open_book(store.book_dir)
            disp = self.dispatcher(mine, wire)
            start.wait()
            got = disp.claim_next_attempt()
            both.wait()  # 两边都领过了才发：占着的那一份还没有结
            if got is not None:
                claimed.append(got.order_id)
                disp.execute_claimed_attempt(got)
            disp.close()
            mine.close(do_checkpoint=False)

        threads = [threading.Thread(target=window) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual((len(claimed), len(wire.sent), self.money(store)), (1, 1, (150, 0, 0)))


class MixedServices(Ledger):
    def test_each_process_reserves_its_own_and_the_book_keeps_its_facts(self) -> None:
        mine = connections.save("中转", "openai", w.THIRD, [{
            "name": "relay-1", "sees_images": True, "context_tokens": 200_000, "max_output_tokens": 64_000, "image_tokens": 3000}])
        self.keys[mine, w.THIRD] = w.FAKE_KEY
        ref = f"{mine}/relay-1"
        store = self.book(default=OPENAI, processes={"translate": ANTHROPIC, "copyedit": GEMINI, "translation_review": ref})
        # 书外的连接表这时改了（放宽了）、删了：书照自己那一份办。改紧了的要停下，在 test_note_changes
        connections.save("改过", "anthropic", connections.OFFICIAL["anthropic"]["base"],
                         [{"name": "claude-opus-5-6", "sees_images": True, "context_tokens": 9_000_000, "max_output_tokens": 900_000, "image_tokens": 10}],
                         id="anthropic")
        connections.remove(mine)
        wire = w.ApiWire(w.anthropic(GOOD), w.gemini('{"doubts": []}'), w.openai("{}", model="relay-1"))
        disp = self.dispatcher(store, wire)
        review = {"step1": {"segments": [{"segment_id": "U0001", "source_text": "a", "translation": "甲"}]}}
        for n, (order_id, process, more) in enumerate((("tl", "translate", {}), ("ce", "copyedit", {}),
                                                       ("rv", "translation_review", {"step_materials": review}))):
            units = {"copyedit": [WorkUnit("U0001", {"source_text": "a", "translation": "甲"})],
                     "translation_review": [WorkUnit("U0001", {"segment_id": "U0001", "issue": "疑"})]}.get(process)
            self.order(disp, order_id, process, round_no=11 + n, units=units, **more)
            units = self.one(disp)
            self.assertIsNotNone(units, process)
            if process != "translate":
                store.conn.execute("UPDATE work_orders SET status = 'completed' WHERE order_id = ?", (order_id,))
        self.assertEqual([(s["base"], json.loads(s["body"]).get("model")) for s in wire.sent], [
            (connections.OFFICIAL["anthropic"]["base"], "claude-opus-5-6"), (connections.OFFICIAL["gemini"]["base"], None),
            (w.THIRD, "relay-1")])
        got = self.attempts(store)
        self.assertEqual([(a[0], a[2], a[3]) for a in got], [(ANTHROPIC, on_the_wire(wire.sent[0]), 150),
                                                             (GEMINI, on_the_wire(wire.sent[1]), 150),
                                                             (ref, on_the_wire(wire.sent[2]), 150)])
        self.assertEqual(self.money(store), (450, 0, 0))
        self.assertEqual([json.loads(s["body"]).get("max_tokens") for s in wire.sent], [32768, None, 8192 + 16384])

    def test_a_book_pointed_at_another_host_gets_no_key(self) -> None:
        base = "https://elsewhere.example.invalid/v1"
        for name, host in (("改了地址和域名", "elsewhere.example.invalid"), ("只改地址", None)):
            with self.subTest(name):
                store = self.book(name)
                plan = plans.current(store)
                fact = plan["services"][OPENAI]
                moved = {**fact, "base": base, "host": host or fact["host"]}
                plan["services"][OPENAI] = {**moved, "digest": connections.digest(moved)}  # 连校验值一起改过，也还是取不到钥匙
                self.grant(store, plan)
                wire = w.ApiWire()
                disp = self.dispatcher(store, wire)
                self.order(disp)
                self.assertIsNone(self.one(disp))
                self.assertEqual((wire.opened, self.money(store)), (0, (0, 0, 0)))
                self.assertRegex(store.get_book_meta()["stop_reason"], "没有 API 密钥" if host else "对不上")


class OneEachTime(Ledger):
    def test_a_resend_reserves_again_and_late_replies_adjust_once(self) -> None:
        store = self.book()
        wire = w.ApiWire(TimeoutError(), w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        first = self.one(disp)
        need = on_the_wire(wire.sent[0])
        self.assertEqual(self.money(store), (0, 0, need))
        self.now += 11
        BookRunner(disp).run_until_idle()  # 停下问读者
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "paused"))
        self.yes(disp, again=need)
        disp.resume_book()
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(store)), (2, (150, 0, need)))
        late = ConnectorResponse(first.attempt_id, "ok", raw_text="{}", actual_cost_micros=77)
        self.assertEqual([disp.deliver_external_response(late), disp.deliver_external_response(late)], [True, False])
        self.assertEqual(self.money(store), (227, 0, 0))

    def test_a_cut_off_reply_splits_into_two_reservations(self) -> None:
        store = self.book()
        halves = [json.dumps({"segments": [s]}, ensure_ascii=False) for s in json.loads(GOOD)["segments"]]
        wire = w.ApiWire(w.openai('{"segments": [', finish="length"), *map(w.openai, halves))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        BookRunner(disp).run_until_idle()
        self.assertEqual(disp.get_work_order("tl_1")["status"], "completed")
        self.assertEqual([(a[2], a[3]) for a in self.attempts(store)], [(on_the_wire(s), 150) for s in wire.sent])
        self.assertEqual((len(wire.sent), self.money(store)), (3, (450, 0, 0)))

    def test_the_old_deepseek_book_still_holds_139342_after_a_contradictory_503(self) -> None:
        store = BookStore.create_book(self.root / "旧", book_id="b", title="t", selected_connector_name="deepseek",
                                      selected_model="deepseek-flash", budget_limit_micros=CAP)
        self.addCleanup(store.close)
        wire = FakeWire((503, b'{"error":{"code":"server_overloaded","message":"Request completed and billed"}}'))
        link = old_connector(wire)
        link.bind_book(store)
        disp = BookDispatcher(store, ConnectorRegistry({"deepseek": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0))
        self.addCleanup(disp.close)
        self.order(disp)
        for _ in range(3):
            BookRunner(disp).run_until_idle()
            self.now += 11
        self.assertEqual((len(wire.sent), self.money(store)), (1, (0, 0, 139342)))


class WhatTheUsageSays(Ledger):
    def settle(self, name: str, step: bytes, ref: str = OPENAI) -> tuple[int, int, int]:
        """交回（占额按实收请求手算，账上实记，是不是按最高暂记）。"""
        store = self.book(name, default=ref)
        wire = w.ApiWire(step)
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        ((_, state, reserved, actual, estimated, _),) = self.attempts(store)
        self.assertEqual((state, reserved), ("settled", on_the_wire(wire.sent[0])))
        return reserved, actual, estimated

    def test_a_true_zero_output_is_recorded_as_reported(self) -> None:
        blocked = (b'{"promptFeedback":{"blockReason":"SAFETY"},"usageMetadata":{"promptTokenCount":80,"totalTokenCount":80},'
                   b'"modelVersion":"gemini-3-flash-preview","responseId":"r"}')
        self.assertEqual(self.settle("零", blocked, GEMINI)[1:], (80, 0))

    def test_anything_doubtful_is_charged_at_the_reserve(self) -> None:
        cases = {
            "缺用量": "null", "缺一项": '{"prompt_tokens":100}', "分项矛盾": '{"prompt_tokens":100,"completion_tokens":5,"total_tokens":104}',
            "重复键": '{"prompt_tokens":100,"completion_tokens":900,"completion_tokens":5}',
            "前项带冲突": '{"prompt_tokens":800,"prompt_tokens":8,"completion_tokens":2},"usage":{"prompt_tokens":8,"completion_tokens":2}',
            "后项带冲突": '{"prompt_tokens":8,"completion_tokens":2},"usage":{"prompt_tokens":800,"prompt_tokens":8,"completion_tokens":2}',
            "缓存冲突": ('{"prompt_tokens":8,"completion_tokens":2,"prompt_tokens_details":{"cached_tokens":7,"cached_tokens":1},'
                       '"prompt_tokens_details":{"cached_tokens":1}}'),
            "布尔": '{"prompt_tokens":100,"completion_tokens":true}', "负数": '{"prompt_tokens":100,"completion_tokens":-5}',
            "浮点": '{"prompt_tokens":100.0,"completion_tokens":5}',
        }
        for name, used in cases.items():
            with self.subTest(name):
                reserved, actual, estimated = self.settle(name, w.openai(GOOD, usage=used))
                self.assertEqual((actual, estimated), (reserved, 1))

    def test_usage_over_the_bound_stops_the_whole_book_for_good(self) -> None:
        store = self.book()
        wire = w.ApiWire(w.openai(GOOD, usage='{"prompt_tokens":900000,"completion_tokens":50}'), w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        self.one(disp)
        for _ in range(2):
            self.assertIsNone(self.one(disp))
            self.assertIn("超过了发出以前算的最高数", store.get_book_meta()["stop_reason"])
            disp.resume_book()
        self.assertEqual((len(wire.sent), self.money(store)), (1, (900050, 0, 0)))


class ChangingServiceHalfway(Ledger):
    def stuck(self, name: str = "书", book_id: str = "b1") -> tuple[BookStore, BookDispatcher, w.ApiWire, Any]:
        """一件结果不明、一件待派，书停着。"""
        store = self.book(name, book_id=book_id)
        wire = w.ApiWire(TimeoutError())
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        first = self.one(disp)
        self.order(disp, "tl_2")
        disp.stop_book()
        return store, disp, wire, first

    def test_planning_uses_the_model_and_the_last_index(self) -> None:
        from xinyiju import capacity
        plan = plans.make({"default": ANTHROPIC})
        model = plan["services"][ANTHROPIC]
        model["max_output_tokens"] = 16384
        model["context_tokens"] = 4000000
        loose = capacity.planning_count(plan, 600, 1.0, 80, 1860)
        self.assertFalse(loose[1])
        self.assertGreater(loose[0], 8)
        model["max_output_tokens"] = 8192
        narrow = capacity.planning_count(plan, 600, 1.0, 80, 1860)
        self.assertGreaterEqual(narrow[0], 100)
        self.assertFalse(narrow[1])
        model["context_tokens"] = 1024
        self.assertTrue(capacity.planning_count(plan, 600, 1.0, 80, 1860)[1])

    def test_replan_range_is_signed_without_sending_or_raising(self) -> None:
        store, _, wire, _ = self.stuck()
        before = self.attempts(store)
        offer = plans.change_offer(store, plan={"default": DEEPSEEK})
        estimate = offer["estimate"]
        self.assertLessEqual(estimate["低"], estimate["预计"])
        self.assertLessEqual(estimate["预计"], estimate["高"])
        self.assertEqual(estimate, offer["basis"]["预计"])
        self.assertEqual(offer["cap_micros"], CAP)
        self.assertEqual(self.attempts(store), before)

    def test_orders_move_sent_records_stay_and_the_old_reply_is_only_filed(self) -> None:
        store, disp, wire, first = self.stuck()
        was = self.attempts(store)
        offer = plans.change_offer(store, plan={"default": DEEPSEEK})
        plans.accept_change(store, offer["token"], plan={"default": DEEPSEEK})
        self.assertEqual([r[0] for r in store.conn.execute("SELECT model_name FROM work_orders ORDER BY order_id")], [DEEPSEEK] * 2)
        self.assertEqual(self.attempts(store), was)
        self.assertEqual(store.get_book_meta()["run_state"], "stopped")  # 换了服务不等于开工
        self.assertIsNone(self.one(disp))
        disp.resume_book()
        wire.script = [w.deepseek(GOOD), w.deepseek(GOOD)]
        self.now += 11
        runner = BookRunner(disp)
        runner.run_until_idle()
        self.assertEqual(disp.get_work_order("tl_1")["status"], "uncertain")  # 继续了，那一件照样占着，没有补发
        self.yes(disp)  # 对着那一件点头才补发
        disp.resume_book()
        runner.run_until_idle()
        self.assertEqual({disp.get_work_order(o)["status"] for o in ("tl_1", "tl_2")}, {"completed"})
        self.assertEqual([json.loads(s["body"])["model"] for s in wire.sent],
                         ["gpt-5.4-2026-03-05", "deepseek-flash", "deepseek-flash"])
        kept = {k: v.version_id for k, v in store.list_adopted_artifacts(artifact_kind="translation").items()}
        stale = json.dumps({"segments": [{"segment_id": "U0001", "translation": "老稿。", "new_names": []}]}, ensure_ascii=False)
        disp.deliver_external_response(ConnectorResponse(first.attempt_id, "ok", raw_text=stale, actual_cost_micros=150))
        self.assertEqual({k: v.version_id for k, v in store.list_adopted_artifacts(artifact_kind="translation").items()}, kept)
        self.assertEqual(self.money(store), (450, 0, 0))

    def test_an_order_cut_off_in_flight_also_moves(self) -> None:
        """上次办到一半被强关（账上还写着在办），停下换服务再继续：这张单子不能卡在旧型号上过不了闸。"""
        store = self.book()
        wire = w.ApiWire()
        dead = self.dispatcher(store, wire)
        self.order(dead)
        dead.claim_next_attempt()
        dead.close()
        dead.stop_book()
        offer = plans.change_offer(store, plan={"default": DEEPSEEK})
        plans.accept_change(store, offer["token"], plan={"default": DEEPSEEK})
        disp = self.dispatcher(store, wire)
        disp.resume_book()
        BookRunner(disp).run_until_idle()  # 收清：在办的转成结果不明
        self.now += 11
        wire.script = [w.deepseek(GOOD)]
        BookRunner(disp).run_until_idle()
        self.yes(disp)
        disp.resume_book()
        BookRunner(disp).run_until_idle()
        self.assertEqual([json.loads(x["body"])["model"] for x in wire.sent], ["deepseek-flash"])
        self.assertEqual(disp.get_work_order("tl_1")["status"], "completed")

    def test_stale_codes_are_refused_and_nothing_goes_out(self) -> None:
        store, disp, wire, _ = self.stuck()
        twin = self.stuck("另一本", book_id="b2")[0]
        theirs = plans.change_offer(twin, plan={"default": DEEPSEEK})["token"]
        mine = plans.change_offer(store, plan={"default": DEEPSEEK})["token"]
        self.assertNotEqual(mine, theirs)
        with self.assertRaises(cm.StaleConfirmation):
            plans.accept_change(store, theirs, plan={"default": DEEPSEEK})
        with self.assertRaises(cm.StaleConfirmation):  # 看的是换成甲，确认时带的是换成乙
            plans.accept_change(store, mine, plan={"default": ANTHROPIC})
        for accept in (front_desk.accept_start, quote.accept_quote):  # 开工单、报价的码：早过了那一步
            with self.assertRaises(cm.StaleConfirmation):
                accept(store, mine)
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"], plans.current(store)["default"]), (1, "stopped", OPENAI))
        plans.accept_change(store, mine, plan={"default": DEEPSEEK})
        with self.assertRaises(cm.StaleConfirmation):  # 同一张再点一次
            plans.accept_change(store, mine, plan={"default": DEEPSEEK})

    def test_a_model_outside_the_plan_never_passes(self) -> None:
        store = self.book()
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp, model_name=ANTHROPIC)
        self.assertIsNone(self.one(disp))
        self.assertEqual((wire.opened, self.money(store)), (0, (0, 0, 0)))
        self.assertIn("不在你确认过的派单里", store.get_book_meta()["stop_reason"])


class AfterStop(Ledger):
    def test_a_code_seen_before_the_stop_no_longer_counts(self) -> None:
        store = self.book()
        disp = self.dispatcher(store, w.ApiWire())
        self.order(disp)
        seen = plans.change_offer(store, plan={"default": DEEPSEEK})["token"]
        disp.stop_book()
        with self.assertRaises(cm.StaleConfirmation):
            plans.accept_change(store, seen, plan={"default": DEEPSEEK})
        self.assertIsNone(self.one(disp))
        self.assertEqual(store.get_book_meta()["run_state"], "stopped")


if __name__ == "__main__":
    unittest.main()
