"""沿用一次已收的回件，和只准发一次的单子。假钥匙、假传输；发出几次一律数传输那一头实收的。"""

from __future__ import annotations

import json
import struct
import unittest
import zlib
from dataclasses import replace
from typing import Any

from tests import api_wires as w
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry, ConnectorResponse
from xinyiju.dispatch import BookDispatcher, ReuseMismatch
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

SEEN = '{"status":"已看完","notes":"页尾一句接到下一页"}'
NONE_WRONG = '{"doubts":[]}'
WRONG = '{"doubts":[{"segment_id":"U0001","quote":"old","position":"这段之内","issue":"疑","evidence":"第 1 行"}]}'
TWO = [WorkUnit("U0001", {"source_text": "First."}), WorkUnit("U0002", {"source_text": "Second."})]


def png(shade: int) -> bytes:
    """一张 8×8 的灰图，照格式手拼。"""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + bytes([shade]) * 8 for _ in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def said(*pairs: tuple[str, str]) -> str:
    return json.dumps({"segments": [{"segment_id": s, "translation": t, "new_names": []} for s, t in pairs]}, ensure_ascii=False)


class ReuseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("reuse_")
        self.addCleanup(rmtree_safe, self.root)
        self.now = 1_800_000_000.0
        self.facts = {w.ref(f): f for f in (w.fact("openai"), w.fact("anthropic"))}
        self.store = BookStore.create_book(self.root / "书", book_id="b", title="t", selected_connector_name="api",
                                           selected_model=w.ref(w.fact("openai")), budget_limit_micros=50_000_000)
        self.addCleanup(self.store.close)
        for n in (1, 2, 3):
            self.store.add_original(f"page_img_p{n}", f"p{n}.png", png(n * 40))
        self.wire = w.ApiWire()
        self.disp = self.dispatcher()

    def dispatcher(self) -> BookDispatcher:
        link = w.connector(self.wire, self.facts)
        link.bind_book(self.store)
        made = BookDispatcher(self.store, ConnectorRegistry({"api": link}), clock=lambda: self.now,
                              config=FoundationConfig(uncertain_wait_seconds=10.0))
        self.addCleanup(made.close)
        return made

    def run_with(self, *script: Any) -> None:
        self.wire.script = [*script]
        BookRunner(self.disp).run_until_idle()

    def look(self, draft: str = "old", images: tuple[str, ...] = ("page_img_p1", "page_img_p2"), **first: Any) -> dict[str, Any]:
        return {"step1": {"page_images": list(images), "is_last_page": False, **first},
                "step2": {"draft_segments": [{"segment_id": "U0001", "text": draft}], "skipped_blocks": []}}

    def proof(self, order_id: str, round_no: int, materials: dict[str, Any], **more: Any) -> None:
        self.disp.create_work_order(order_id=order_id, round_no=round_no, process_name="proofread", units=[WorkUnit("p1")],
                                    max_cost_micros=1, step_materials=materials, **more)

    def first_proof(self) -> dict[str, str]:
        """头一张对校：两步都发，都收齐。交回第一步那次发送和它的单号。"""
        self.proof("pr_1", 1, self.look())
        self.run_with(w.openai(SEEN), w.openai(NONE_WRONG))
        self.assertEqual((len(self.wire.sent), self.status("pr_1")), (2, "completed"))
        return {"source_attempt_id": self.disp.list_attempts("pr_1")[0]["attempt_id"], "source_order_id": "pr_1"}

    def status(self, order_id: str) -> str:
        return self.disp.get_work_order(order_id)["status"]

    def rows(self, sql: str) -> list[tuple]:
        return [tuple(r) for r in self.store.conn.execute(sql)]


class FirstLook(ReuseCase):
    def test_the_second_order_sends_only_its_second_step(self) -> None:
        source = self.first_proof()
        self.proof("pr_2", 2, self.look("new"), reused_step1=source)
        self.assertEqual((len(self.wire.sent), self.disp.list_attempts("pr_2")), (2, []))  # 沿用不添发送记录
        spent = self.store.recompute_summary()["committed_micros"]
        self.assertEqual(spent, 300)  # 两次各 150，沿用不占额
        self.run_with(w.openai(WRONG.replace("old", "new")))
        self.assertEqual((len(self.wire.sent), self.status("pr_2"), self.store.recompute_summary()["committed_micros"]), (3, "completed", 450))
        body = self.wire.sent[-1]["body"].decode("utf-8")
        got = json.loads(body)["messages"][1]["content"][0]["text"]
        self.assertIn("页尾一句接到下一页", got)  # 第二步带着原来那一眼的要点
        self.assertIn('"text":"new"', got)
        order = self.disp.get_work_order("pr_2")
        self.assertEqual((order["reused"]["source_attempt_id"], order["reused"]["source_order_id"], order["reused"]["kind"]),
                         (source["source_attempt_id"], "pr_1", "step1"))
        self.assertEqual([i for i, _ in order["reused"]["images"]], ["page_img_p1", "page_img_p2"])
        self.assertEqual(self.rows("SELECT order_id FROM order_events WHERE event_type = 'step_reused'"), [("pr_2",)])

    def test_any_one_difference_opens_nothing(self) -> None:
        source = self.first_proof()
        images = ("page_img_p1", "page_img_p2")
        cases = {
            "换图": self.look(images=("page_img_p1", "page_img_p3")), "图的次序": self.look(images=images[::-1]),
            "多一项材料": self.look(later_pages=[{"page_id": "p3", "image": "page_img_p3"}]),
            "少一张": {**self.look(), "step1": {"page_images": list(images[:1]), "is_last_page": True}},
        }
        for name, materials in cases.items():
            with self.subTest(name), self.assertRaises(ReuseMismatch):
                self.proof("pr_2", 2, materials, reused_step1=source)
        with self.subTest("换单位"), self.assertRaises(ReuseMismatch):
            self.disp.create_work_order(order_id="pr_2", round_no=2, process_name="proofread", units=[WorkUnit("p2")], max_cost_micros=1,
                                        step_materials=self.look(), reused_step1=source)
        with self.subTest("换型号"), self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1=source, model_name=w.ref(w.fact("anthropic")))
        with self.subTest("第二步不能当第一步"), self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1={**source, "source_attempt_id": self.disp.list_attempts("pr_1")[1]["attempt_id"]})
        with self.subTest("张冠李戴"), self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1={**source, "source_order_id": "pr_9"})
        self.assertEqual(self.rows("SELECT order_id FROM work_orders"), [("pr_1",)])  # 一张也没有开出来

    def test_a_changed_service_or_wording_opens_nothing(self) -> None:
        source, name = self.first_proof(), w.ref(w.fact("openai"))
        good = self.facts[name]
        for key, value in (("base", w.THIRD), ("context_tokens", 9_999_999), ("max_output_tokens", 60_000), ("image_tokens", 1)):
            changed = {**good, key: value}
            self.facts[name] = {**changed, "host": "third.example.invalid"} if key == "base" else changed
            with self.subTest(key), self.assertRaises(ReuseMismatch):
                self.proof("pr_2", 2, self.look(), reused_step1=source)
        self.facts[name] = {**good, "label": "改了个叫法"}  # 只是叫法变了，照样是同一处
        self.proof("pr_2", 2, self.look(), reused_step1=source)
        said_before = self.disp.registry.build_format_instructions
        self.disp.registry.build_format_instructions = lambda *a, **k: said_before(*a, **k) + "另加一句"  # type: ignore[method-assign]
        self.addCleanup(self.disp.registry.__dict__.pop, "build_format_instructions", None)
        with self.assertRaises(ReuseMismatch):
            self.proof("pr_3", 3, self.look(), reused_step1=source)

    def test_a_source_that_is_not_whole_is_not_used(self) -> None:
        self.proof("pr_1", 1, self.look())
        self.run_with(TimeoutError())
        lost = self.disp.list_attempts("pr_1")[0]["attempt_id"]
        with self.subTest("没有回音"), self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1={"source_attempt_id": lost, "source_order_id": "pr_1"})
        self.disp.void_work_order("pr_1")
        self.disp.deliver_external_response(ConnectorResponse(lost, "ok", raw_text=SEEN, actual_cost_micros=150))
        with self.subTest("作废以后才到的"), self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1={"source_attempt_id": lost, "source_order_id": "pr_1"})
        self.proof("pr_3", 2, self.look())
        self.run_with(w.openai(SEEN[:-5]), w.openai(SEEN), w.openai("坏"))  # 第一次残缺；带着毛病再问才交齐；第二步坏，单子没办成
        torn, asked_again, _ = self.disp.list_attempts("pr_3")
        self.assertEqual(self.status("pr_3"), "failed")
        for name, attempt in (("残缺", torn), ("带过毛病说明，又没办成", asked_again)):
            with self.subTest(name), self.assertRaises(ReuseMismatch):
                self.proof("pr_4", 3, self.look(), reused_step1={"source_attempt_id": attempt["attempt_id"], "source_order_id": "pr_3"})

    def test_a_damaged_picture_is_never_taken_as_the_same(self) -> None:
        source = self.first_proof()
        path = next(self.store.originals_dir.rglob("*p1*"))
        path.chmod(0o644)
        path.write_bytes(png(7))
        with self.assertRaises(ReuseMismatch):
            self.proof("pr_2", 2, self.look(), reused_step1=source)


class WholeReply(ReuseCase):
    def test_a_two_step_reply_is_taken_whole_and_only_once(self) -> None:
        self.proof("pr_1", 1, self.look())
        self.run_with(w.openai(SEEN), w.openai(WRONG))
        final = self.disp.list_attempts("pr_1")[1]["attempt_id"]
        before = self.store.recompute_summary()
        for _ in range(2):  # 重启以后再来一遍
            self.disp.complete_by_reuse("pr_2", 2, "proofread", [WorkUnit("p1")], self.look(), final)
        self.assertEqual((len(self.wire.sent), self.disp.list_attempts("pr_2"), self.status("pr_2")), (2, [], "completed"))
        after = self.store.recompute_summary()
        self.assertEqual({k: after[k] for k in ("committed_micros", "total_attempts")}, {k: before[k] for k in ("committed_micros", "total_attempts")})
        self.assertEqual(self.rows("SELECT order_id, attempt_id, issue_text FROM findings_records ORDER BY finding_id"),
                         [("pr_1", final, "疑"), ("pr_2", final, "疑")])
        self.assertEqual(self.rows("SELECT source_order_id, source_attempt_id FROM artifact_versions ORDER BY version_id"),
                         [("pr_1", final), ("pr_2", final)])
        with self.assertRaises(ReuseMismatch):  # 底本改过一个字
            self.disp.complete_by_reuse("pr_3", 3, "proofread", [WorkUnit("p1")], self.look("新"), final)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_orders"), [(2,)])

    def test_segments_land_under_the_new_order_and_failures_keep_counting(self) -> None:
        def order(order_id: str, round_no: int, units: list[WorkUnit]) -> None:
            self.disp.create_work_order(order_id=order_id, round_no=round_no, process_name="translate", units=units, max_cost_micros=1)

        order("tl_1", 1, TWO)
        order("tl_2", 1, TWO[:1])
        self.run_with(w.openai(said(("U0001", "一"), ("U0002", "二"))), w.openai("坏"), w.openai("坏"))
        self.assertEqual((self.status("tl_1"), self.status("tl_2")), ("completed", "failed"))
        whole = self.disp.list_attempts("tl_1")[0]["attempt_id"]
        self.assertEqual(self.store.get_book_meta()["consecutive_failures"], 1)
        self.disp.complete_by_reuse("tl_3", 2, "translate", TWO, None, whole)
        self.assertEqual({k: (r.source_order_id, r.source_attempt_id, r.content["translation"])
                          for k, r in self.store.list_adopted_artifacts(artifact_kind="translation").items()},
                         {"U0001": ("tl_3", whole, "一"), "U0002": ("tl_3", whole, "二")})
        self.assertEqual((len(self.wire.sent), self.store.get_book_meta()["consecutive_failures"]), (3, 1))
        for name, units, attempt in (("少一段", TWO[:1], whole), ("换次序", TWO[::-1], whole),
                                     ("来源没办成", TWO[:1], self.disp.list_attempts("tl_2")[0]["attempt_id"])):
            with self.subTest(name), self.assertRaises(ReuseMismatch):
                self.disp.complete_by_reuse("tl_4", 3, "translate", units, None, attempt)


class SaysTheSame(ReuseCase):
    """试译对模型自称“翻译”，说的话一字不差：整件收得进翻译单。用临时登记的假工序，不靠试译那一道自己。"""

    def setUp(self) -> None:
        super().setUp()
        registry, self.words = self.disp.registry.clone(), {}
        for name, said_as, extra in (("fake_trial", ("翻译", "translate"), ""), ("fake_other", None, ""), ("fake_wordy", ("翻译", "translate"), "。")):
            spec = replace(registry.get("translate"), name=name, artifact_kind="fake_sample")
            object.__setattr__(spec, "said_as", said_as)
            registry.register(spec)
            self.words[name] = extra
        plain = registry.build_format_instructions
        # 四道的说明都照翻译那一份；多一字的那道只差一个句号
        registry.build_format_instructions = lambda name, **k: plain("translate" if name in self.words else name, **k) + self.words.get(name, "")
        self.disp.registry = registry

    def tried(self, process: str) -> str:
        self.disp.create_work_order(order_id=f"o_{process}", round_no=1, process_name=process, units=TWO, max_cost_micros=1, single_send=True)
        self.run_with(w.openai(said(("U0001", "一"), ("U0002", "二"))))
        self.assertEqual(self.status(f"o_{process}"), "completed")
        return self.disp.list_attempts(f"o_{process}")[0]["attempt_id"]

    def test_a_trial_that_says_the_same_lands_as_a_translation(self) -> None:
        trial = self.tried("fake_trial")
        self.assertEqual(self.store.list_adopted_artifacts(artifact_kind="translation"), {})
        self.disp.complete_by_reuse("tl_1", 2, "translate", TWO, None, trial)
        self.assertEqual({k: (r.source_order_id, r.source_attempt_id) for k, r in self.store.list_adopted_artifacts(artifact_kind="translation").items()},
                         {"U0001": ("tl_1", trial), "U0002": ("tl_1", trial)})
        self.assertEqual((len(self.wire.sent), self.disp.list_attempts("tl_1"), self.disp.get_work_order("tl_1")["process_name"]), (1, [], "translate"))
        with self.assertRaises(ReuseMismatch):  # 字改了一个，不收
            self.disp.complete_by_reuse("tl_2", 3, "translate", [WorkUnit("U0001", {"source_text": "First!"}), TWO[1]], None, trial)

    def test_another_process_or_one_more_character_is_refused(self) -> None:
        for process, what in (("fake_other", "工序"), ("fake_wordy", "格式说明")):
            attempt = self.tried(process)
            with self.subTest(process), self.assertRaisesRegex(ReuseMismatch, what):
                self.disp.complete_by_reuse("tl_1", 2, "translate", TWO, None, attempt)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_orders WHERE process_name = 'translate'"), [(0,)])

    def test_the_first_look_still_wants_the_very_same_process(self) -> None:
        spec = replace(self.disp.registry.get("proofread"), name="fake_look")
        object.__setattr__(spec, "said_as", ("对校", "proofread"))
        self.disp.registry.register(spec)
        self.words["fake_look"] = ""
        plain = self.disp.registry.build_format_instructions
        self.disp.registry.build_format_instructions = lambda name, **k: plain("proofread" if name == "fake_look" else name, **k)
        source = self.first_proof()
        with self.assertRaisesRegex(ReuseMismatch, "工序"):
            self.disp.create_work_order(order_id="lk_1", round_no=2, process_name="fake_look", units=[WorkUnit("p1")], max_cost_micros=1,
                                        step_materials=self.look(), reused_step1=source)


class SendOnce(ReuseCase):
    def once(self, *script: Any) -> tuple[str, str, int, dict[str, int]]:
        """开一张只准发一次的单子办到头。交回（状态，原因，实收几次，账）。"""
        self.disp.create_work_order(order_id="tt_1", round_no=1, process_name="translate", units=TWO, max_cost_micros=1, single_send=True)
        self.run_with(*script)
        self.now += 11
        self.run_with(*[w.openai(said(("U0001", "一"), ("U0002", "二")))] * 2)
        order, money = self.disp.get_work_order("tt_1"), self.store.recompute_summary()
        return order["status"], order["failure_reason"], len(self.wire.sent), money

    def test_a_good_reply_is_kept(self) -> None:
        self.assertEqual(self.once(w.openai(said(("U0001", "一"), ("U0002", "二"))))[:3], ("completed", None, 1))

    def test_half_a_reply_keeps_that_half_and_asks_no_more(self) -> None:
        status, why, sent, money = self.once(w.openai(said(("U0001", "一"))))
        self.assertEqual((status, why, sent, money["settled_micros"]), ("failed", "single_send_incomplete", 1, 150))
        self.assertEqual(list(self.store.list_adopted_artifacts(artifact_kind="translation")), ["U0001"])
        self.assertEqual([u["unit_id"] for u in self.disp.get_work_order("tt_1")["remaining_units"]], ["U0002"])

    def test_cut_off_or_refused_is_not_split(self) -> None:
        self.assertEqual(self.once(w.openai('{"segments":[', finish="length"))[:3], ("failed", "single_send_truncated", 1))

    def test_refused(self) -> None:
        self.assertEqual(self.once(w.openai("", refusal="不办"))[:3], ("failed", "single_send_refused", 1))

    def test_no_answer_is_never_asked_about_and_keeps_its_money(self) -> None:
        status, why, sent, money = self.once(TimeoutError())
        self.assertEqual((status, why, sent), ("failed", "single_send_uncertain", 1))
        reserved = self.disp.list_attempts("tt_1")[0]["reserved_max_cost_micros"]
        self.assertEqual((money["uncertain_charged_micros"], money["settled_micros"]), (reserved, 0))
        self.assertEqual(self.store.get_book_meta()["run_state"], "running")

    def test_not_connected_releases_and_ends(self) -> None:
        self.wire.open = lambda fact: (_ for _ in ()).throw(OSError())  # type: ignore[method-assign]
        self.assertEqual(self.once()[:3], ("failed", "single_send_not_accepted", 0))
        self.assertEqual(self.store.recompute_summary()["committed_micros"], 0)

    def test_two_steps_cannot_be_promised_in_one_send(self) -> None:
        with self.assertRaises(ValueError):
            self.proof("pr_1", 1, self.look(), single_send=True)
        source = self.first_proof()
        self.proof("pr_2", 2, self.look("新"), reused_step1=source, single_send=True)  # 只剩第二步，准
        self.run_with(w.openai("坏"), w.openai(NONE_WRONG))
        self.assertEqual((self.status("pr_2"), len(self.wire.sent)), ("failed", 3))


if __name__ == "__main__":
    unittest.main()
