"""没有回音的件逐笔定，和一步一对的整数账。

每一步都拿两头对：传输那一头实收了几次、各是哪一件，书库里占着多少。预期的占额照实收的请求字节手算（on_the_wire），
回件里的用量是手写的 150。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from tests import api_wires as w
from tests.test_dispatch.test_token_gate import ANTHROPIC, DEEPSEEK, GOOD, OPENAI, UNITS, Ledger, on_the_wire
from xinyiju import commission as cm
from xinyiju import connections, decisions
from xinyiju import plan as plans
from xinyiju.connector import ConnectorResponse
from xinyiju.dispatch import BookDispatcher, FaultInjectionConfig, reissue_asked, uncertain_items
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

LOST = TimeoutError


def one_unit(n: int) -> list[WorkUnit]:
    return [WorkUnit(f"U{n:04d}", {"source_text": f"Line {n}."})]


def answer(body: bytes) -> bytes:
    """问哪几段就交哪几段。"""
    said = json.loads(body)["messages"][-1]["content"]
    asked = json.loads(said.split("\n")[1])["units"]
    return w.openai(json.dumps({"segments": [{"segment_id": u["unit_id"], "translation": "译。", "new_names": []} for u in asked]}, ensure_ascii=False))


class PayAgain(Ledger):
    def test_before_receipt(self) -> None:
        for stop in (False, True):
            store, disp, wire, (a,) = self.lost(3, name=f"迟到{stop}")
            self.agree(disp, a)
            disp.resume_book()
            claim = disp.claim_next_attempt()
            reply = ConnectorResponse(a, "ok", raw_text=json.dumps({"segments": [
                {"segment_id": "U0003", "translation": "及时。", "new_names": []}]}), actual_cost_micros=95)
            disp.deliver_external_response(reply)
            if stop:
                disp.stop_book()
            disp.execute_claimed_attempt(claim)
            self.go_on(disp)
            disp.deliver_external_response(reply)
            self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_3")["status"]), (1, (95, 0, 0), "completed"))

    def test_pause_invalidates_open_question(self) -> None:
        _, disp, _, (a,) = self.lost(3)
        token = self.item(disp, a)["token"]
        disp.pause_book()
        with self.assertRaises(cm.StaleConfirmation):
            disp.grant_reissue(a, token)

    def lost(self, *orders: int, name: str = "书", **more: Any) -> tuple[BookStore, BookDispatcher, w.ApiWire, list[str]]:
        """这几张单子都发了、都没有回音，也都等到了头。"""
        store = self.book(name, **more)
        wire = w.ApiWire(*[LOST()] * len(orders), answer=answer)
        disp = self.dispatcher(store, wire)
        for n in orders:
            self.order(disp, f"tl_{n}", units=one_unit(n))
        BookRunner(disp).run_until_idle()
        self.assertEqual(len(wire.sent), len(orders))
        self.now += 11
        return store, disp, wire, [a["attempt_id"] for a in disp.list_attempts()]

    def go_on(self, disp: BookDispatcher) -> None:
        disp.resume_book()
        BookRunner(disp).run_until_idle()

    def item(self, disp: BookDispatcher, attempt: str) -> dict[str, Any]:
        return next(i for i in disp.uncertain_items() if i["attempt"] == attempt)

    def agree(self, disp: BookDispatcher, attempt: str) -> dict[str, Any]:
        return disp.grant_reissue(attempt, self.item(disp, attempt)["token"])

    def test_yes_to_one_is_not_yes_to_the_other(self) -> None:
        store, disp, wire, (first, second) = self.lost(1, 2)
        need = [on_the_wire(s) for s in wire.sent]
        self.order(disp, "tl_3", units=one_unit(3))
        BookRunner(disp).run_until_idle()  # 别的能办的照办，办完了才停下来问；两件一件也没有补发
        self.assertEqual((len(wire.sent), self.money(store), store.get_book_meta()["run_state"]), (3, (150, 0, sum(need)), "paused"))
        self.assertIn("这样的一共有 2 件", store.get_book_meta()["stop_reason"])
        self.go_on(disp)  # 点继续不算同意
        self.assertEqual((len(wire.sent), reissue_asked(store.conn)), (3, [first, second]))
        with self.assertRaises(cm.StaleConfirmation):  # 甲的码不能用在乙身上
            disp.grant_reissue(second, self.item(disp, first)["token"])
        self.agree(disp, second)
        self.assertEqual((len(wire.sent), reissue_asked(store.conn)), (3, [first]))  # 点头那一下不发
        self.assertIn("没有自动重发", store.get_book_meta()["stop_reason"])  # 还有一件没定，问题照挂着
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (4, (300, 0, sum(need))))
        self.assertIn("U0002", wire.sent[3]["body"].decode())
        self.assertEqual([disp.get_work_order(f"tl_{n}")["status"] for n in (1, 2, 3)], ["uncertain", "completed", "completed"])
        self.go_on(disp)
        self.assertEqual(len(wire.sent), 4)
        disp.decline_reissue(first, self.item(disp, first)["token"])  # 不补发也只管这一件
        self.assertEqual((disp.get_work_order("tl_1")["status"], self.money(store), disp.uncertain_items()), ("failed", (300, 0, sum(need)), []))
        self.assertEqual((store.get_book_meta()["run_state"], store.get_book_meta()["stop_reason"]), ("paused", "uncertain_answered"))  # 都答过了，停还停着

    def test_one_yes_pays_once(self) -> None:
        store, disp, wire, (first,) = self.lost(1)
        need = on_the_wire(wire.sent[0])
        shown = self.item(disp, first)
        self.assertEqual({k: shown[k] for k in ("reserved", "again", "ready", "can_reissue", "granted", "why_not", "order", "label")},
                         {"reserved": need, "again": need, "ready": True, "can_reissue": True, "granted": False, "why_not": "", "order": "tl_1", "label": "翻译"})
        for _ in range(2):  # 双击、旧标签页
            disp.grant_reissue(first, shown["token"])
        self.assertEqual(len(decisions.listed(store, decisions.REISSUE)), 1)
        self.assertTrue(self.item(disp, first)["granted"])
        wire.script = [LOST()]
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (2, (0, 0, 2 * need)))
        with self.assertRaises(cm.StaleConfirmation):  # 旧页面再点一次：那一件已经有了交代
            disp.grant_reissue(first, shown["token"])
        (again,) = disp.uncertain_items()  # 补发的那一次也没有回音：次数用完了，不给入口
        self.assertEqual((again["can_reissue"], again["why_not"]), (False, "补发的机会已经用过了"))
        with self.assertRaises(ValueError):
            disp.grant_reissue(again["attempt"], again["token"])
        self.now += 11
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (2, (0, 0, 2 * need), "failed"))

    def test_a_code_dies_with_a_stop_another_model_or_another_copy(self) -> None:
        store, disp, wire, (first,) = self.lost(1)
        twin, twin_disp, twin_wire, (other,) = self.lost(1, name="同名的另一本")
        with self.assertRaises(cm.StaleConfirmation):
            twin_disp.grant_reissue(other, self.item(disp, first)["token"])
        self.assertEqual(len(twin_wire.sent), 1)
        self.agree(disp, first)
        disp.stop_book()  # 点过以后又停过：那一次点头不算了
        self.go_on(disp)
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"], reissue_asked(store.conn)), (1, "paused", [first]))
        self.agree(disp, first)
        disp.pause_book()
        offer = plans.change_offer(store, plan={"default": ANTHROPIC})  # 点过以后换了型号：占的数也变了，要重新问
        plans.accept_change(store, offer["token"], plan={"default": ANTHROPIC})
        self.go_on(disp)
        self.assertEqual((len(wire.sent), reissue_asked(store.conn)), (1, [first]))
        self.assertEqual(self.item(disp, first)["model"], ANTHROPIC)
        self.agree(disp, first)
        wire.script = [w.anthropic(json.dumps({"segments": [{"segment_id": "U0001", "translation": "译。", "new_names": []}]}, ensure_ascii=False))]
        shown = self.item(disp, first)["again"]
        self.go_on(disp)
        self.assertEqual((len(wire.sent), on_the_wire(wire.sent[1])), (2, shown))  # 单子上写的再占多少，就是真发时占的

    def test_without_the_money_there_is_no_way_in(self) -> None:
        need = self.price()
        store, disp, wire, (first,) = self.lost(1, cap=need)
        shown = self.item(disp, first)
        self.assertEqual((shown["can_reissue"], shown["can_decline"]), (False, True))
        self.assertIn("请先提高上限", shown["why_not"])
        with self.assertRaises(ValueError):
            disp.grant_reissue(first, shown["token"])
        self.go_on(disp)
        self.assertEqual((len(wire.sent), decisions.listed(store)), (1, []))

    def test_the_late_reply_before_and_after(self) -> None:
        store, disp, wire, (first, second) = self.lost(1, 2)
        need = on_the_wire(wire.sent[1])
        for attempt in (first, second):
            self.agree(disp, attempt)
        early = ConnectorResponse(first, "ok", raw_text=json.dumps({"segments": [{"segment_id": "U0001", "translation": "早到。", "new_names": []}]}, ensure_ascii=False),
                                  actual_cost_micros=90)
        self.assertTrue(disp.deliver_external_response(early))  # 点过头、还没补发，原来那次到了：照收，不再发
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (3, (90 + 150, 0, need)))
        self.assertNotIn("Line 1.", wire.sent[2]["body"].decode())
        late = ConnectorResponse(second, "ok", raw_text=early.raw_text.replace("U0001", "U0002"), actual_cost_micros=70)
        self.assertEqual([disp.deliver_external_response(late) for _ in range(3)], [True, False, False])  # 补发以后才到：只更正那一笔，一次
        self.assertEqual(self.money(store), (90 + 150 + 70, 0, 0))
        got = {k: r.content["translation"] for k, r in store.list_adopted_artifacts(artifact_kind="translation").items()}
        self.assertEqual(got, {"U0001": "早到。", "U0002": "译。"})
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM artifact_versions WHERE artifact_kind = 'translation'").fetchone()[0], 2)

    def test_called_off_before_it_left_needs_a_new_yes(self) -> None:
        store, disp, wire, (first,) = self.lost(1)
        need = on_the_wire(wire.sent[0])
        self.agree(disp, first)
        claimed = disp.claim_next_attempt()
        self.assertEqual((claimed.attempt_reason, self.money(store)), ("reissue", (0, need, need)))
        disp.stop_book()
        disp.execute_claimed_attempt(claimed)
        self.assertEqual((len(wire.sent), self.money(store), disp.get_work_order("tl_1")["status"]), (1, (0, 0, need), "uncertain"))
        self.go_on(disp)  # 那一次点头已经用掉，不留着下回自己发
        self.assertEqual((len(wire.sent), reissue_asked(store.conn), self.item(disp, first)["granted"]), (1, [first], False))
        self.agree(disp, first)
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(store)), (2, (150, 0, need)))

    def test_reopening_sends_nothing_and_forgets_nothing(self) -> None:
        store, disp, wire, (first,) = self.lost(1)
        self.order(disp, "tl_9", round_no=12, units=one_unit(9))  # 下一轮的：不明的没有交代，不许开
        need = on_the_wire(wire.sent[0])
        disp.close()
        store.close()
        again = BookStore.open_book(store.book_dir)
        self.addCleanup(again.close)
        self.assertEqual((len(wire.sent), self.money(again)), (1, (0, 0, need)))
        disp = self.dispatcher(again, wire)
        self.go_on(disp)
        self.assertEqual((len(wire.sent), self.money(again), reissue_asked(again.conn)), (1, (0, 0, need), [first]))
        # 不给连接也算得出同一个码：工作台上看的和命令里认的是同一份
        self.assertEqual({i["attempt"]: (i["again"], i["token"]) for i in uncertain_items(again, now=self.now, wait_seconds=10.0)},
                         {first: (need, self.item(disp, first)["token"])})


class EveryStep(Ledger):
    def check(self, store: BookStore, wire: w.ApiWire, sent: int, used: int, held: int, lost: int = 0) -> None:
        self.assertEqual((len(wire.sent), *self.money(store)), (sent, used, held, lost))
        self.assertEqual(store.recompute_summary()["committed_micros"], used + held + lost)

    def test_four_out_leave_no_room_for_a_fifth(self) -> None:
        store = self.book()
        wire = w.ApiWire(*[LOST()] * 4, answer=answer)
        disp = self.dispatcher(store, wire)
        disp.config = type(disp.config)(uncertain_wait_seconds=10.0)  # 产品原来的在外上限：四件
        for n in range(1, 6):
            self.order(disp, f"tl_{n}", units=one_unit(n))
        claims = [disp.claim_next_attempt() for _ in range(5)]
        self.assertEqual([c is None for c in claims], [False] * 4 + [True])
        held = 0
        for claimed in claims[:4]:
            disp.execute_claimed_attempt(claimed)
        held = sum(map(on_the_wire, wire.sent))
        self.check(store, wire, 4, 0, 0, held)
        self.assertIsNone(disp.claim_next_attempt())  # 四件都不明，名额照占，第五件不发
        self.now += 11
        self.assertIsNone(disp.claim_next_attempt())
        self.assertEqual(store.get_book_meta()["run_state"], "paused")  # 名额占满，别的办不了：停下来问
        first = claims[0].attempt_id
        disp.decline_reissue(first, next(i["token"] for i in disp.uncertain_items() if i["attempt"] == first))
        disp.resume_book()
        BookRunner(disp).run_until_idle()  # 让出一个名额，第五件才走；另三件不动
        self.check(store, wire, 5, 150, 0, held)
        self.assertEqual([disp.get_work_order(f"tl_{n}")["status"] for n in range(1, 6)], ["failed", "uncertain", "uncertain", "uncertain", "completed"])

    def test_short_of_money_waits_for_what_is_out(self) -> None:
        need = self.price()
        store = self.book(cap=2 * need - 1)
        wire = w.ApiWire(w.openai(GOOD), w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp, "tl_1")
        self.order(disp, "tl_2")
        claimed = disp.claim_next_attempt()
        self.assertIsNone(disp.claim_next_attempt())  # 差一个：在外的还没结，等它，不停全书，也不加上限
        self.assertEqual((store.get_book_meta()["run_state"], store.get_book_meta()["budget_limit_micros"]), ("running", 2 * need - 1))
        self.check(store, wire, 0, 0, need)
        disp.execute_claimed_attempt(claimed)
        self.check(store, wire, 1, 150, 0)
        self.assertEqual(self.one(disp).order_id, "tl_2")
        self.check(store, wire, 2, 300, 0)

    def test_half_a_reply_then_the_rest(self) -> None:
        half = json.dumps({"segments": json.loads(GOOD)["segments"][:1]}, ensure_ascii=False)
        rest = json.dumps({"segments": json.loads(GOOD)["segments"][1:]}, ensure_ascii=False)
        store = self.book()
        wire = w.ApiWire(w.openai(half), w.openai(rest))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.one(disp)
        self.check(store, wire, 1, 150, 0)
        claimed = disp.claim_next_attempt()
        self.assertEqual([u.unit_id for u in claimed.units], ["U0002"])  # 收下的那一段不再要
        disp.execute_claimed_attempt(claimed)
        self.check(store, wire, 2, 300, 0)
        self.assertEqual(claimed.reserved_max_cost_micros, on_the_wire(wire.sent[1]))

    def test_no_known_ceiling_no_send(self) -> None:
        store = self.book()
        plan = plans.current(store)
        fact = {**plan["services"][OPENAI], "max_output_tokens": None}
        plan["services"][OPENAI] = {**fact, "digest": connections.digest(fact)}  # 摘要也照新的写，不然是被摘要拦下的
        self.grant(store, plan)
        wire = w.ApiWire()
        disp = self.dispatcher(store, wire)
        self.order(disp)
        self.assertIsNone(self.one(disp))
        self.check(store, wire, 0, 0, 0)
        self.assertEqual((wire.opened, store.get_book_meta()["run_state"]), (0, "paused"))
        self.assertIn("一次最多交回多少 Token", store.get_book_meta()["stop_reason"])

    def test_stop_and_claim_at_the_same_moment(self) -> None:
        for n in range(6):
            store = self.book(f"撞 {n}")
            wire = w.ApiWire(answer=answer)
            disp = self.dispatcher(store, wire)
            self.order(disp)
            start = threading.Barrier(2)

            def stop() -> None:
                other = BookStore(store.book_dir)
                other.open()
                stopper = self.dispatcher(other, w.ApiWire())
                start.wait()
                stopper.stop_book()
                stopper.close()
                other.close(do_checkpoint=False)

            t = threading.Thread(target=stop)
            t.start()
            start.wait()
            self.one(disp)
            t.join(20)
            sent = len(wire.sent)  # 停在前头的一件也没有发，停在后头的收齐照记；没有第三种
            self.check(store, wire, sent, 150 * sent, 0)
            self.assertIn(sent, (0, 1))
            self.assertIsNone(self.one(disp))
            self.assertEqual(len(wire.sent), sent)

    def test_a_claim_from_before_the_stop_does_not_leave_after_it(self) -> None:
        store, wire = self.book(), w.ApiWire(w.openai(GOOD))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed = disp.claim_next_attempt()
        disp.stop_book()
        disp.resume_book()
        disp.execute_claimed_attempt(claimed)  # 停过又继续：领在停以前的那一次不凭旧准许走，放掉占额重新过闸
        self.check(store, wire, 0, 0, 0)
        self.assertEqual(self.one(disp).attempt_reason, "initial")
        self.check(store, wire, 1, 150, 0)

    def test_cut_off_between_any_two_writes(self) -> None:
        class Cut(BaseException):
            pass

        def cut(point: str) -> None:
            raise Cut(point)

        need = self.price()
        # 断在哪里 → 断的时候（实收、已用、在途），重开收清以后（实收、已用、不明）
        for point, broken, after in (("after_reserve_before_send", (0, 0, need), (0, 0, need)),
                                     ("after_response_persist_before_apply", (1, 0, need), (1, 150, 0)),
                                     ("during_apply_after_write_artifacts", (1, 0, need), (1, 150, 0)),
                                     ("during_apply_after_settle_before_commit", (1, 0, need), (1, 150, 0))):
            with self.subTest(point):
                store, wire = self.book(point), w.ApiWire(w.openai(GOOD))
                disp = self.dispatcher(store, wire, fault_injector=FaultInjectionConfig(point, cut))
                self.order(disp)
                with self.assertRaises(Cut):
                    self.one(disp)
                self.check(store, wire, *broken)
                disp.close()
                store.close()
                store = BookStore.open_book(store.book_dir)
                self.addCleanup(store.close)
                disp = self.dispatcher(store, wire)
                BookRunner(disp).run_until_idle()
                sent, used, lost = after
                self.check(store, wire, sent, used, 0, lost)
                self.assertEqual(len(store.list_adopted_artifacts(artifact_kind="translation")), 2 if used else 0)
                BookRunner(disp).run_until_idle()  # 再转一回，不重收、不重发
                self.check(store, wire, sent, used, 0, lost)

    def test_a_reply_without_usage_is_corrected_once(self) -> None:
        store, wire = self.book(), w.ApiWire(w.openai(GOOD, usage="null"))
        disp = self.dispatcher(store, wire)
        self.order(disp)
        claimed = self.one(disp)
        need = on_the_wire(wire.sent[0])
        self.assertEqual(store.recompute_summary()["estimated_settled_micros"], need)
        for cost, now in ((None, need), (140, 140), (90, 140)):  # 没带用量的不算数；头一个可信的数更正一次；再来的不认
            disp.deliver_external_response(ConnectorResponse(claimed.attempt_id, "ok", raw_text=GOOD, actual_cost_micros=cost))
            self.assertEqual(self.money(store), (now, 0, 0))
        self.assertEqual(store.recompute_summary()["estimated_settled_micros"], 0)
