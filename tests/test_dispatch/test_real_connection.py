"""真连接经真派工：占额、停办、断线、重开、迟到，全用假钥匙和假传输。和假连接同一张单子比落版、次数和账。"""

from __future__ import annotations

import json
import shutil
import threading
import unittest
from unittest import mock

from tests import api_wires as w
from tests.test_dispatch.test_token_gate import DEEPSEEK, UNITS, Ledger, on_the_wire
from xinyiju import api_pace, connections, deepseek
from xinyiju.api_connector import ApiConnector
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, ConnectorResponse, FakeConnector, FakeScriptStep
from xinyiju.credentials import Secret
from xinyiju.dispatch import BookDispatcher, reissue_asked
from xinyiju import plan as plans
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

GOOD = {"segments": [{"segment_id": "U0001", "translation": "第一段。", "new_names": []},
                     {"segment_id": "U0002", "translation": "第二段。", "new_names": []}]}
reply, refusal = w.ds, w.refusal


class RealCase(Ledger):
    """书和账照 Ledger 那一套，发到 DeepSeek 写法的那个型号上。"""

    def setUp(self) -> None:
        super().setUp()
        gate = api_pace.Gate()  # 这条连接当作已经收到过回话：不然头一件没回来以前不放第二件
        gate.done(gate.admit("deepseek-flash", {}, clock=lambda: 0.0, sleep=lambda _: None, stopped=lambda: False), replied=True)
        self.gates = {("deepseek", connections.OFFICIAL["deepseek"]["base"]): gate}

    def book(self, name: str = "书", *, budget: int = 10_000_000) -> BookStore:
        return super().book(name, default=DEEPSEEK, cap=budget)

    def link(self, wire: w.ApiWire, store: BookStore) -> ApiConnector:
        link = ApiConnector(key=lambda f: Secret(k) if (k := self.keys.get((f["connection"], f["base"]))) else None,
                            services=plans.services, rates=lambda ref: None, transport=wire, gates=self.gates)
        link.bind_book(store)
        return link

    def dispatcher(self, store: BookStore, wire: w.ApiWire, **more) -> BookDispatcher:
        made = BookDispatcher(store, ConnectorRegistry({"api": self.link(wire, store)}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0), **more)
        self.addCleanup(made.close)
        return made

    def order(self, disp: BookDispatcher, order_id: str = "tl_1", unit_ids=("U0001", "U0002")) -> None:
        super().order(disp, order_id, units=[u for u in UNITS if u.unit_id in unit_ids])

    def cost(self, store: BookStore) -> int:
        """这张单子一次发送的最高：另开一本书发一次，照实收的字节手算。"""
        wire = w.ApiWire(reply(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        BookRunner(disp).run_until_idle()
        return on_the_wire(wire.sent[0])


class SameOrderSameBook(RealCase):
    def test_the_two_connections_leave_the_same_book_behind(self) -> None:
        """同一张单子：先交坏件、再交齐。两条连接的落版、次数、单子状态都一样，账只差价钱。"""
        half = {"segments": GOOD["segments"][:1]}
        wire = w.ApiWire(reply("乱写", prompt=1000, output=10), reply(half, prompt=1000, output=20), reply(GOOD))
        real = self.book("真")
        fake = BookStore.create_book(self.root / "假", book_id="b2", title="t", selected_connector_name="fake_main",
                                     selected_model="fake-m1", budget_limit_micros=10_000_000)
        self.addCleanup(fake.close)
        link = FakeConnector("fake_main")
        self.addCleanup(link.close)
        link.enqueue(*(FakeScriptStep(raw_text=t, actual_cost_micros=c) for t, c in (("乱写", 1010), (json.dumps(half, ensure_ascii=False), 1020))))
        seen = {}
        for store in (real, fake):
            if store is real:
                disp = self.dispatcher(store, wire)
            else:
                disp = BookDispatcher(store, ConnectorRegistry({link.name: link}), clock=lambda: self.now)
                self.addCleanup(disp.close)
            self.order(disp)
            BookRunner(disp).run_until_idle()
            seen[store.book_dir.name] = (
                disp.get_work_order("tl_1")["status"],
                {k: v.content for k, v in store.list_adopted_artifacts(artifact_kind="translation").items()},
                [(a["attempt_reason"], a["outcome"], a["accounting_state"], a["actual_cost_micros"]) for a in disp.list_attempts()][:2],
                len(disp.list_attempts()), self.money(store)[1:])
        self.assertEqual(seen["真"], seen["假"])
        self.assertIn("translation", wire.sent[-1]["body"].decode())
        self.assertIn("上一次交回的有毛病", wire.bodies[1]["messages"][1]["content"])


class TheMoneyGate(RealCase):
    def test_exactly_enough_goes_and_one_micro_less_does_not(self) -> None:
        need = self.cost(self.book("量"))
        for name, budget, sent in (("恰好", need, 1), ("差一", need - 1, 0)):
            with self.subTest(name):
                wire = w.ApiWire(answer=lambda _: reply(GOOD, prompt=50, output=20))
                store = self.book(name, budget=budget)
                disp = self.dispatcher(store, wire)
                self.order(disp)
                BookRunner(disp).run_until_idle()
                self.assertEqual(len(wire.sent), sent)
                self.assertEqual(self.money(store), (70, 0, 0) if sent else (0, 0, 0))
                if not sent:
                    self.assertEqual(store.get_book_meta()["stop_reason"], "budget_exhausted")

    def test_missing_usage_keeps_the_dearest_and_reopening_does_not_reset(self) -> None:
        need = self.cost(self.book("量"))
        wire = w.ApiWire(reply(GOOD, usage=None), reply(GOOD))
        store = self.book(budget=2 * need - 1)
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.order(disp, "tl_2")
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(store)), (1, (need, 0, 0)))
        disp.close()
        store.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        disp = self.dispatcher(again, wire)
        disp.resume_book()
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), self.money(again)), (1, (need, 0, 0)))

    def test_only_a_new_way_of_reckoning_lifts_a_broken_ceiling(self) -> None:
        """输入超过上界的一件，连输出一起还没超过占额，也算失准；账重开、点继续都不解除，算法换了版才解除。"""
        over = self.cost(self.book("量")) - 16384 + 1  # 占额里除掉输出封顶就是输入上界
        wire = w.ApiWire(reply(GOOD, prompt=over, output=20), answer=lambda _: reply(GOOD))
        store = self.book()
        disp = self.dispatcher(store, wire)
        for n in range(3):
            self.order(disp, f"tl_{n}")
        BookRunner(disp).run_until_idle()
        first = disp.list_attempts()[0]
        self.assertLess(first["actual_cost_micros"], first["reserved_max_cost_micros"])
        for _ in range(2):
            disp.close()
            disp = self.dispatcher(store, wire)
            disp.resume_book()
            BookRunner(disp).run_until_idle()
            self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "paused"))
        self.assertIn("继续也不会发送。请保留书文件夹", store.get_book_meta()["stop_reason"])
        with mock.patch.object(deepseek, "BOUND_RULES", "2"):
            disp.resume_book()
            BookRunner(disp).run_until_idle()
        self.assertEqual(len(wire.sent), 3)

    def test_two_windows_racing_for_the_last_send(self) -> None:
        need = self.cost(self.book("量"))
        store = self.book(budget=need)
        disp = self.dispatcher(store, w.ApiWire())
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        wires, gate, threads = [w.ApiWire(answer=lambda _: TimeoutError()) for _ in range(4)], threading.Barrier(4), []

        def window(wire: w.ApiWire) -> None:
            mine = BookStore(store.book_dir)
            mine.open()
            worker = BookDispatcher(mine, ConnectorRegistry({"api": self.link(wire, mine)}), clock=lambda: self.now)
            gate.wait()
            claimed = worker.claim_next_attempt()
            if claimed is not None:
                worker.execute_claimed_attempt(claimed)
            worker.close()
            mine.close(do_checkpoint=False)

        for wire in wires:
            threads.append(threading.Thread(target=window, args=(wire,)))
            threads[-1].start()
        for t in threads:
            t.join(30)
        self.assertEqual(sum(len(w.sent) for w in wires), 1)
        self.assertEqual(self.money(store), (0, 0, need))

    def test_what_cannot_be_sent_pauses_without_reserving(self) -> None:
        cases = (("没有 API 密钥", "source"), ("多了约", "长" * 1_100_000))
        held = dict(self.keys)
        for n, (words, text) in enumerate(cases):
            with self.subTest(words):
                self.keys.clear()
                if n:
                    self.keys.update(held)
                store = self.book(f"书{n}")
                disp = self.dispatcher(store, w.ApiWire())
                disp.create_work_order(order_id="tl_1", round_no=11, process_name="translate", max_cost_micros=1, units=[WorkUnit("U0001", {"source_text": text})])
                self.assertIsNone(disp.claim_next_attempt())
                meta = store.get_book_meta()
                self.assertEqual(meta["run_state"], "paused")
                self.assertRegex(meta["stop_reason"], f"^connector_unavailable:翻译这一步没有发：.*{words}")
                self.assertEqual(disp.list_attempts(), [])


class StopAndBreak(RealCase):
    def one(self, *script, **more):
        self.wire = w.ApiWire(*script, **more)
        self.store = self.book()
        self.disp = self.dispatcher(self.store, self.wire)
        self.order(self.disp)
        return self.disp.claim_next_attempt()

    def stop_from_another_window(self) -> None:
        """另一条线、另一个打开的书库；写锁要是还被占着，这里会等到超时报错。"""
        def work() -> None:
            other = BookStore(self.store.book_dir)
            other.open()
            other.conn.execute("PRAGMA busy_timeout = 500;")
            stopper = BookDispatcher(other, ConnectorRegistry())
            stopper.stop_book()
            stopper.close()
            other.close(do_checkpoint=False)
            self.stopped = True

        self.stopped = False
        t = threading.Thread(target=work)
        t.start()
        t.join(10)
        self.assertTrue(self.stopped)

    def test_stopped_before_writing_sends_nothing(self) -> None:
        claimed = self.one(reply(GOOD))
        self.wire.before_begin = self.stop_from_another_window  # 连好了线，还没写请求头
        self.disp.execute_claimed_attempt(claimed)
        self.assertEqual((self.wire.opened, self.wire.sent, self.money(self.store)), (1, [], (0, 0, 0)))
        self.assertEqual(self.disp.get_work_order("tl_1")["status"], "pending")

    def test_stopped_while_waiting_still_receives_and_pays(self) -> None:
        claimed = self.one(reply(GOOD, prompt=50, output=20))
        self.wire.before_read = self.stop_from_another_window  # 写完了在等；这时别的窗口写得进书库，就是没占锁
        self.disp.execute_claimed_attempt(claimed)
        self.assertEqual((len(self.wire.sent), self.money(self.store)), (1, (70, 0, 0)))
        self.assertEqual(self.disp.get_work_order("tl_1")["status"], "completed")
        self.assertIsNone(self.disp.claim_next_attempt())
        self.assertEqual(self.store.get_book_meta()["stop_reason"], "user_stop")

    def test_broken_after_writing_is_never_resent_without_a_word_from_the_reader(self) -> None:
        self.one(TimeoutError(), reply(GOOD, prompt=50, output=20))
        self.disp.close()
        wire, store = self.wire, self.store
        disp = self.dispatcher(store, wire)
        disp.mark_dead_in_flight_as_uncertain()  # 上面领了没发就关掉的，占着的不放
        (_, _, need) = self.money(store)
        self.assertGreater(need, 0)
        runner = BookRunner(disp)
        for _ in range(3):
            self.now += 11
            runner.run_until_idle()
        meta = store.get_book_meta()
        self.assertEqual((wire.sent, meta["run_state"], self.money(store)), ([], "paused", (0, 0, need)))
        self.assertRegex(meta["stop_reason"], f"没有自动重发；用量先按最高的 {need} 个 Token 记着")

        disp.resume_book()  # 光点继续不算准补发：一个字也不发，又停下来问
        runner.run_until_idle()
        self.assertEqual((wire.sent, store.get_book_meta()["run_state"], self.money(store)), ([], "paused", (0, 0, need)))
        ((attempt, again, token),) = [(i["attempt"], i["again"], i["token"]) for i in disp.uncertain_items()]
        self.assertEqual(again, need)
        disp.grant_reissue(attempt, token)  # 对着这一件同意再付一次：补发一次，另占一份；这次写出去以后又断了
        disp.resume_book()
        runner.run_until_idle()
        self.assertEqual((len(wire.sent), self.money(store)), (1, (0, 0, 2 * need)))
        self.now += 11
        runner.run_until_idle()  # 补发的机会已经用完，记没办成，不再发，也不放额
        self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (1, (0, 0, 2 * need), "failed"))

    def test_reader_may_decline_the_resend_and_the_rest_goes_on(self) -> None:
        first = self.one(TimeoutError(), reply({"segments": GOOD["segments"][:1]}, prompt=50, output=20))
        self.order(self.disp, "tl_2", ("U0001",))
        self.disp.execute_claimed_attempt(first)
        runner = BookRunner(self.disp)
        runner.run_until_idle()  # 等着的时候别的单子照办
        self.assertEqual(self.disp.get_work_order("tl_2")["status"], "completed")
        (early,) = self.disp.uncertain_items()
        self.assertEqual((early["ready"], early["can_reissue"], early["can_decline"]), (False, False, False))
        for decide in (self.disp.decline_reissue, self.disp.grant_reissue):  # 还没等到头，两样都不许先定
            with self.assertRaises(ValueError):
                decide(early["attempt"], early["token"])
        self.now += 11
        runner.run_until_idle()
        self.assertEqual(reissue_asked(self.store.conn), [first.attempt_id])
        self.disp.decline_reissue(first.attempt_id, self.disp.uncertain_items()[0]["token"])
        self.disp.resume_book()
        runner.run_until_idle()
        self.assertEqual((len(self.wire.sent), self.disp.get_work_order("tl_1")["status"], self.store.get_book_meta()["run_state"]), (2, "failed", "running"))
        self.assertEqual(self.money(self.store), (70, 0, first.reserved_max_cost_micros))
        self.disp.close()
        self.store.prepare_for_backup()  # 都有了交代，可以整夹拷走

    def test_late_and_repeated_replies_settle_once(self) -> None:
        first = self.one(TimeoutError(), reply(GOOD, prompt=50, output=20))
        self.disp.execute_claimed_attempt(first)
        self.now += 11
        BookRunner(self.disp).run_until_idle()
        self.disp.grant_reissue(first.attempt_id, self.disp.uncertain_items()[0]["token"])
        self.disp.resume_book()
        BookRunner(self.disp).run_until_idle()
        need = first.reserved_max_cost_micros
        self.assertEqual(self.money(self.store), (70, 0, need))
        before = {k: v.version_id for k, v in self.store.list_adopted_artifacts(artifact_kind="translation").items()}
        late = ConnectorResponse(first.attempt_id, "ok", raw_text="{}", actual_cost_micros=77)
        self.assertTrue(self.disp.deliver_external_response(late))
        self.assertFalse(self.disp.deliver_external_response(late))
        self.assertEqual(self.money(self.store), (70 + 77, 0, 0))
        self.assertEqual({k: v.version_id for k, v in self.store.list_adopted_artifacts(artifact_kind="translation").items()}, before)

    def test_killed_after_reserving_keeps_the_money_through_reopening(self) -> None:
        """占了额、还没发就被强关：分不清发没发，按最高记着，重开以后不清零，也不自己重发。"""
        self.one(reply(GOOD))
        need = self.money(self.store)[1]
        self.assertGreater(need, 0)
        self.disp.close()
        self.store.close()
        store = BookStore.open_book(self.store.book_dir)
        self.addCleanup(store.close)
        disp = self.dispatcher(store, self.wire)
        BookRunner(disp).run_until_idle()
        self.assertEqual((self.wire.sent, self.money(store)), ([], (0, 0, need)))

    def test_refused_by_the_other_side_stops_and_releases(self) -> None:
        claimed = self.one(refusal(402))
        self.disp.execute_claimed_attempt(claimed)
        meta = self.store.get_book_meta()
        self.assertEqual((meta["run_state"], self.money(self.store)), ("stopped", (0, 0, 0)))
        self.assertIn("余额不够", meta["stop_reason"])

    def test_unproven_503_408_429_preserve_reservation_and_never_auto_resend(self) -> None:
        for label, bad_reply in (
            ("503-empty", (503, b'{"error":{}}')),
            ("503-unknown", (503, b'{"error":{"message":"upstream execution status unknown"}}')),
            ("503-generic", (503, b'{"error":{"type":"x","message":"busy"}}')),
            ("503-billed", (503, b'{"error":{"code":"server_overloaded","message":"Request completed and billed"}}')),
            ("408-empty", (408, b"")),
            ("429-rate-limited", refusal(429)),
        ):
            with self.subTest(label):
                wire = w.ApiWire(bad_reply, reply(GOOD))
                store = self.book(f"不明_{label}")
                disp = self.dispatcher(store, wire)
                self.order(disp)
                claimed = disp.claim_next_attempt()
                need = claimed.reserved_max_cost_micros
                resp = disp.execute_claimed_attempt(claimed)
                self.assertEqual(resp.status, "no_response")
                if label == "429-rate-limited":
                    self.assertIn("限流", resp.error_message)
                self.assertEqual(self.money(store), (0, 0, need))
                disp.close()
                store.close()
                store = BookStore.open_book(store.book_dir)
                self.addCleanup(store.close)
                disp = self.dispatcher(store, wire)
                self.now += 6
                BookRunner(disp).run_until_idle()
                self.assertEqual(len(wire.sent), 1)
                self.assertEqual(self.money(store), (0, 0, need))
                self.assertEqual(disp.get_work_order("tl_1")["status"], "uncertain")
                # 到达结果不明等待上限后暂停问读者，不自动重发
                self.now += 6
                BookRunner(disp).run_until_idle()
                self.assertEqual(len(wire.sent), 1)
                self.assertEqual(store.get_book_meta()["run_state"], "paused")
                self.assertEqual(self.money(store), (0, 0, need))
                late = ConnectorResponse(claimed.attempt_id, "ok", raw_text=json.dumps(GOOD, ensure_ascii=False),
                                         actual_cost_micros=130)
                self.assertTrue(disp.deliver_external_response(late))
                self.assertFalse(disp.deliver_external_response(late))
                self.assertEqual(self.money(store), (130, 0, 0))

    def test_proven_429_shows_rate_limit_wait_and_pauses_at_wait_limit(self) -> None:
        from xinyiju import book_app

        claimed = self.one(refusal(429), refusal(429), reply(GOOD))
        # 在连接契约边界注入确知的未受理，保留派工等待分支的覆盖。
        # DeepSeek 的 HTTP 429 本身没有给出这种保证。
        rejected = ConnectorResponse(claimed.attempt_id, "not_accepted", error_code="rate_limited",
                                     error_message="对方确认未受理，限流（状态 429）")
        with mock.patch.object(self.disp._get_selected_connector(), "_read", return_value=rejected):
            resp = self.disp.execute_claimed_attempt(claimed)
        self.assertEqual(resp.status, "not_accepted")
        self.assertEqual(self.money(self.store), (0, 0, 0))
        status = book_app.book_status(self.store, None, self.disp.config)
        self.assertEqual(status["retry_waiting"], 1)
        self.assertIn("限流", book_app._state_words(status))
        # 冷却期内不发；超过冷却期可重发
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(len(self.wire.sent), 1)
        # 持续限流直到超过等待上限，全书自动暂停
        self.now += self.disp.config.not_accepted_wait_seconds + 1
        BookRunner(self.disp).run_until_idle()
        self.assertEqual(self.store.get_book_meta()["run_state"], "paused")
        self.assertEqual(self.store.get_book_meta()["stop_reason"], "not_accepted_timeout")

    def test_contradicting_or_zero_usage_keeps_conservative_cost_while_accepting_valid_delivery(self) -> None:
        need = self.cost(self.book("量"))
        for label, bad_usage in (
            ("total-mismatch", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 150}),
            ("zero-nonempty", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
            ("cache-conflict", {"prompt_tokens": 100, "completion_tokens": 50, "prompt_cache_hit_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40}}),
        ):
            with self.subTest(label):
                wire = w.ApiWire(reply(GOOD, usage=bad_usage), reply(GOOD))
                store = self.book(f"账_{label}", budget=2 * need - 1)
                disp = self.dispatcher(store, wire)
                self.order(disp, "tl_1")
                self.order(disp, "tl_2")
                BookRunner(disp).run_until_idle()
                # 第一单业务交件有效并落版，但费用按最高占额待核记账，不按 0 结清，因此第二单无法越额发出
                self.assertEqual(disp.get_work_order("tl_1")["status"], "completed")
                self.assertEqual(len(store.list_adopted_artifacts(artifact_kind="translation")), 2)
                self.assertEqual(len(wire.sent), 1)
                summary = store.recompute_summary()
                self.assertEqual(summary["settled_micros"], need)
                self.assertEqual(summary["estimated_settled_micros"], need)
                self.assertEqual(store.get_book_meta()["stop_reason"], "budget_exhausted")
                # 重开后待核费用不重置
                disp.close()
                store.close()
                reopened = BookStore.open_book(store.book_dir)
                self.addCleanup(reopened.close)
                self.assertEqual(reopened.recompute_summary()["estimated_settled_micros"], need)

    def test_the_key_is_nowhere_in_the_book_after_every_kind_of_trouble(self) -> None:
        wire = w.ApiWire(refusal(429), refusal(500), RuntimeError(w.FAKE_KEY), reply("乱"), reply(GOOD, finish="length"), refusal(401),
                         answer=lambda _: reply(GOOD))
        store = self.book()
        for n in range(6):
            disp = self.dispatcher(store, wire)
            self.order(disp, f"tl_{n}")
            for _ in range(3):
                self.now += 400
                for i in disp.uncertain_items():
                    if i["can_reissue"]:
                        disp.grant_reissue(i["attempt"], i["token"])
                disp.resume_book()
                BookRunner(disp).run_until_idle()
            disp.close()
        self.assertGreaterEqual(len(wire.sent), 6)
        self.assertEqual({s["headers"]["Authorization"] for s in wire.sent}, {"Bearer " + w.FAKE_KEY})
        store.checkpoint()
        copy = self.root / "备份"
        shutil.copytree(store.book_dir, copy, ignore=shutil.ignore_patterns(".locks"))
        for path in (p for root in (store.book_dir, copy) for p in root.rglob("*") if p.is_file() and ".locks" not in p.parts):
            self.assertFalse(w.FAKE_KEY[3:15].encode() in path.read_bytes(), path.name)


if __name__ == "__main__":
    unittest.main()
