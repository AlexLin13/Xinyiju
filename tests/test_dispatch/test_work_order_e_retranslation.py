"""整段重译的两样材料要同给，缺件、错段、旧稿在开单时拒绝；走完整派工，以假连接实收为准。"""

from __future__ import annotations

import copy
import json
import unittest

from tests.d_book_scripts import decisions, open_dispatcher, step
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.d_draft import adopted, writing
from xinyiju.e_store import publish_web, save_revised_translation, stage_web
from xinyiju.registry import WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

SCENE = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "work_order_e" / "good" / "retranslation_scene.json").read_text(
        encoding="utf-8"
    )
)
SEGMENTS = SCENE["segments"]
NOTE = SCENE["expected_retranslate_payload"]["retranslation_note"]
RETRANSLATION_KEYS = ("previous_translation", "retranslate_doubts", "retranslation_note")


def translated(**texts: str) -> str:
    return json.dumps(
        {"segments": [{"segment_id": s, "translation": t, "new_names": []} for s, t in texts.items()]},
        ensure_ascii=False,
    )


class RetranslationCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("e_retr_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.store = BookStore.create_book(
            self.tmp / "book", book_id="b", title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=10_000_000,
        )
        self.fake, self.disp = open_dispatcher(self.store)
        for resource in (self.store, self.fake, self.disp):
            self.addCleanup(resource.close)
        self.runner = BookRunner(self.disp)

    # --- 走到复看交回“整段重译” ---

    def order(self, order_id: str, process: str, units: list[WorkUnit], **materials) -> None:
        self.disp.create_work_order(
            order_id=order_id, round_no=1, process_name=process, units=units, max_cost_micros=100_000,
            step_materials={"step1": materials} if materials else None,
        )

    def run_order(self, order_id: str, raw: str) -> None:
        self.fake.enqueue(step(order_id, raw))
        self.runner.run_until_idle()
        self.assertEqual(self.disp.get_work_order(order_id)["status"], "completed")

    def requests(self, order_id: str) -> list[dict]:
        return [r for r in self.fake.get_received_requests() if r["order_id"] == order_id]

    def translation(self, segment_id: str):
        return self.store.get_adopted_artifact(segment_id, artifact_kind="translation")

    def initial_translation(self) -> None:
        units = [WorkUnit(s, payload={"source_text": SEGMENTS[s]["source_text"]}) for s in ("U0001", "U0002")]
        self.order("tl1", "translate", units, **SCENE["initial_context"])
        self.run_order("tl1", translated(**{s: SEGMENTS[s]["translation_v1"] for s in ("U0001", "U0002")}))

    def review_materials(self) -> list[dict]:
        return [
            {"segment_id": s, "source_text": SEGMENTS[s]["source_text"], "translation": SEGMENTS[s]["translation_v1"]}
            for s in ("U0001", "U0002")
        ]

    def copyedit_and_review(self, review: list[dict] | None = None, order_id: str = "trv1") -> None:
        units = [
            WorkUnit(s, payload={"source_text": SEGMENTS[s]["source_text"],
                                 "translation": SEGMENTS[s]["translation_v1"]})
            for s in ("U0001", "U0002")
        ]
        self.order("ce1", "copyedit", units)
        self.run_order("ce1", json.dumps({"doubts": SCENE["copyedit_doubts"]}, ensure_ascii=False))
        findings = self.disp.list_findings("ce1")
        doubt_units = [
            WorkUnit(q, payload={k: f["payload"][k] for k in ("segment_id", "quote", "issue")})
            for q, f in zip(SCENE["doubt_ids"], findings)
        ]
        self.order(order_id, "translation_review", doubt_units, segments=self.review_materials())
        self.run_order(order_id, decisions(*(review or SCENE["review_decisions"])))

    def decision_versions(self, action: str = "整段重译", order_id: str = "trv1") -> list[int]:
        found = self.store.list_adopted_artifacts(artifact_kind="translation_review").values()
        return sorted(
            r.version_id for r in found if r.content["action"] == action and r.source_order_id == order_id
        )

    def retranslate_unit(self, segment_id: str = "U0001") -> WorkUnit:
        expected = SCENE["expected_retranslate_payload"]
        return WorkUnit(
            segment_id,
            payload={
                "source_text": SEGMENTS[segment_id]["source_text"],
                "previous_translation": expected["previous_translation"],
                "retranslate_doubts": copy.deepcopy(expected["retranslate_doubts"]),
            },
            check_data={
                "previous_version_id": self.translation("U0001").version_id,
                "retranslate_decision_version_ids": self.decision_versions(),
            },
        )

    def assert_rejected(self, unit: WorkUnit, message: str) -> None:
        before = self.fake.count_received_requests()
        with self.assertRaisesRegex(ValueError, message):
            self.order("bad", "translate", [unit])
        with self.assertRaises(KeyError):
            self.disp.get_work_order("bad")
        self.runner.run_until_idle()
        self.assertEqual(self.fake.count_received_requests(), before)


class TestRetranslationGood(RetranslationCase):
    def test_initial_translation_carries_no_retranslation_material(self) -> None:
        self.initial_translation()
        (request,) = self.requests("tl1")
        for unit in request["request_payload"]["units"]:
            self.assertEqual(sorted(unit["payload"]), ["source_text"])
        self.assertEqual(request["step_context"], SCENE["initial_context"])
        for key in RETRANSLATION_KEYS:
            self.assertNotIn(key, json.dumps(request["request_payload"], ensure_ascii=False))

    def test_review_receives_source_current_translation_and_doubt_correspondence(self) -> None:
        self.initial_translation()
        self.copyedit_and_review()
        (request,) = self.requests("trv1")
        self.assertEqual(request["step_context"], {"segments": self.review_materials()})
        self.assertEqual(
            [(u["unit_id"], u["payload"]) for u in request["request_payload"]["units"]],
            list(zip(SCENE["doubt_ids"], SCENE["copyedit_doubts"])),
        )
        wire = json.dumps([request["request_payload"]["units"], request["step_context"]], ensure_ascii=False)
        for internal in ("version", "basis", "check_data", "finding_id", "attempt_id"):
            self.assertNotIn(internal, wire)

    def test_retranslation_sends_both_materials_and_adds_a_new_version(self) -> None:
        self.initial_translation()
        self.copyedit_and_review()
        context = {
            "prev_context": [],
            "next_context": [{"segment_id": "U0002", "source_text": SEGMENTS["U0002"]["source_text"]}],
        }
        self.order("rt1", "translate", [self.retranslate_unit()], **context)
        self.run_order("rt1", translated(U0001=SEGMENTS["U0001"]["translation_v2"]))

        (request,) = self.requests("rt1")
        (unit,) = request["request_payload"]["units"]
        self.assertEqual(unit, {"unit_id": "U0001", "payload": SCENE["expected_retranslate_payload"]})
        self.assertEqual(request["step_context"], context)
        wire = json.dumps(request["request_payload"], ensure_ascii=False)
        for internal in ("check_data", "version_id", "basis"):
            self.assertNotIn(internal, wire)

        versions = self.store.list_artifact_versions("U0001", artifact_kind="translation")
        self.assertEqual(
            [v.content["translation"] for v in versions],
            [SEGMENTS["U0001"]["translation_v1"], SEGMENTS["U0001"]["translation_v2"]],
        )
        self.assertEqual(self.translation("U0001").version_id, versions[-1].version_id)

    def test_resend_after_a_bad_reply_still_carries_both_materials(self) -> None:
        self.initial_translation()
        self.copyedit_and_review()
        self.order("rt1", "translate", [self.retranslate_unit()])
        self.fake.enqueue(
            step("rt1", translated(U0001="〔假译·重译〕漏了注号。")),
            step("rt1", translated(U0001=SEGMENTS["U0001"]["translation_v2"])),
        )
        self.runner.run_until_idle()
        first, second = self.requests("rt1")
        self.assertEqual(second["attempt_reason"], "retry_with_feedback")
        for request in (first, second):
            (unit,) = request["request_payload"]["units"]
            self.assertEqual(unit["payload"], SCENE["expected_retranslate_payload"])
        self.assertEqual(self.translation("U0001").version_no, 2)

    def test_retranslation_order_survives_reopen_and_is_sent_once(self) -> None:
        self.initial_translation()
        self.copyedit_and_review()
        self.order("rt1", "translate", [self.retranslate_unit()])
        self.disp.close()
        self.store.close()
        self.store = BookStore.open_book(self.tmp / "book")
        fake, self.disp = open_dispatcher(self.store)
        for resource in (self.store, fake, self.disp):
            self.addCleanup(resource.close)
        fake.enqueue(step("rt1", translated(U0001=SEGMENTS["U0001"]["translation_v2"])))
        BookRunner(self.disp).run_until_idle()
        (request,) = fake.get_received_requests()
        self.assertEqual(request["request_payload"]["units"][0]["payload"], SCENE["expected_retranslate_payload"])
        self.assertEqual(self.translation("U0001").version_no, 2)


class TestRetranslationRejected(RetranslationCase):
    def setUp(self) -> None:
        super().setUp()
        self.initial_translation()
        self.copyedit_and_review()

    def altered(self, *, drop: tuple[str, ...] = (), check: dict | None = None, **payload) -> WorkUnit:
        unit = self.retranslate_unit()
        new_payload = {k: v for k, v in {**unit.payload, **payload}.items() if k not in drop}
        return WorkUnit(unit.unit_id, payload=new_payload,
                        check_data=unit.check_data if check is None else check)

    def test_one_of_the_two_materials_is_missing(self) -> None:
        self.assert_rejected(self.altered(drop=("retranslate_doubts",)), "要么都给")
        self.assert_rejected(self.altered(drop=("previous_translation",)), "要么都给")
        self.assert_rejected(self.altered(retranslate_doubts=[]), "retranslate_doubts")
        self.assert_rejected(self.altered(previous_translation=""), "previous_translation")
        self.assert_rejected(self.altered(check={}), "previous_version_id")
        self.assert_rejected(self.altered(drop=("previous_translation", "retranslate_doubts")), "没有给")

    def test_wrong_segment(self) -> None:
        self.assert_rejected(self.retranslate_unit("U0002"), "当前采用")
        own = self.retranslate_unit("U0001")
        wrong = WorkUnit(
            "U0002",
            payload={**own.payload, "source_text": SEGMENTS["U0002"]["source_text"],
                     "previous_translation": SEGMENTS["U0002"]["translation_v1"]},
            check_data={**own.check_data, "previous_version_id": self.translation("U0002").version_id},
        )
        self.assert_rejected(wrong, "不是本段")

    def test_stale_draft(self) -> None:
        stale = self.retranslate_unit()
        with writing(self.store) as w:
            save_revised_translation(
                w, segment_id="U0001", base_version_id=stale.check_data["previous_version_id"],
                translation="〔假译〕我不太赞成这项办法。[[注:U0009]]",
            )
        self.assert_rejected(stale, "当前采用")
        # 版本号换成当前的、文字也换成当前的：疑问仍是对旧稿提的
        current = self.translation("U0001")
        self.assert_rejected(
            self.altered(previous_translation=current.content["translation"]), "不是对这一版译稿下的"
        )

    def test_a_new_version_with_the_same_wording_is_still_a_new_draft(self) -> None:
        old = self.retranslate_unit()
        with writing(self.store) as w:
            save_revised_translation(
                w, segment_id="U0001", base_version_id=old.check_data["previous_version_id"],
                translation=SEGMENTS["U0001"]["translation_v1"],
            )
        self.assert_rejected(self.retranslate_unit(), "不是对这一版译稿下的")

    def test_the_review_must_have_been_shown_this_very_text(self) -> None:
        shown = self.review_materials()
        shown[0]["translation"] = "〔假译〕复看时给错的另一稿。[[注:U0009]]"
        self.order(
            "trv2", "translation_review",
            [WorkUnit("Q9", payload={"segment_id": "U0001", "quote": "", "issue": "问"})], segments=shown,
        )
        self.run_order("trv2", decisions({"doubt_ids": ["Q9"], "action": "整段重译", "segment_id": "U0001"}))
        unit = WorkUnit(
            "U0001",
            payload={**self.retranslate_unit().payload,
                     "retranslate_doubts": [{"doubt_id": "Q9", "quote": "", "issue": "问"}]},
            check_data={
                "previous_version_id": self.translation("U0001").version_id,
                "retranslate_decision_version_ids": self.decision_versions(order_id="trv2"),
            },
        )
        self.assert_rejected(unit, "复看当时给出的文字")

    def test_text_does_not_match_the_named_version(self) -> None:
        self.assert_rejected(self.altered(previous_translation="〔假译〕另一稿。[[注:U0009]]"), "文字不符")

    def test_doubts_must_be_exactly_those_that_asked_for_retranslation(self) -> None:
        doubts = SCENE["expected_retranslate_payload"]["retranslate_doubts"]
        self.assert_rejected(self.altered(retranslate_doubts=doubts[:1]), "疑问")
        kept = {"doubt_id": "Q3", **{k: SCENE["copyedit_doubts"][2][k] for k in ("quote", "issue")}}
        self.assert_rejected(self.altered(retranslate_doubts=[*doubts, kept]), "疑问")
        edited = [doubts[0], {**doubts[1], "issue": "改过的话"}]
        self.assert_rejected(self.altered(retranslate_doubts=edited), "疑问")

    def test_decision_must_be_a_retranslation_of_this_segment(self) -> None:
        base = self.retranslate_unit()
        self.assert_rejected(
            self.altered(check={**base.check_data,
                                "retranslate_decision_version_ids": self.decision_versions("维持")}),
            "整段重译",
        )
        self.assert_rejected(
            self.altered(check={**base.check_data,
                                "retranslate_decision_version_ids": [base.check_data["previous_version_id"]]}),
            "整段重译",
        )

    def test_source_text_must_be_the_one_shown_at_review(self) -> None:
        """段号、原译、疑问都对，只有原文是别段的或改过的，也不开单。"""
        own = SEGMENTS["U0001"]["source_text"]
        for source in (SEGMENTS["U0002"]["source_text"], own.replace("not ", "")):
            self.assert_rejected(self.altered(source_text=source), "复看时看的原文")

    def test_a_doubt_given_twice(self) -> None:
        first, second = SCENE["expected_retranslate_payload"]["retranslate_doubts"]
        self.assert_rejected(self.altered(retranslate_doubts=[first, first, second]), "不许重复")

    def test_a_doubt_with_an_unlisted_field(self) -> None:
        first, second = SCENE["expected_retranslate_payload"]["retranslate_doubts"]
        self.assert_rejected(self.altered(retranslate_doubts=[{**first, "version_id": 1}, second]), "每条只许")

    def test_decision_versions_are_missing(self) -> None:
        only_draft = {"previous_version_id": self.translation("U0001").version_id}
        for check in (only_draft, {**only_draft, "retranslate_decision_version_ids": []}):
            self.assert_rejected(self.altered(check=check), "retranslate_decision_version_ids")

    def test_a_wording_fix_of_this_very_draft_is_not_a_retranslation(self) -> None:
        """同一段、同一稿、疑问也对得上，结论却是改字：不能拿来重译。"""
        doubt = {"quote": "我赞成", "issue": "译反了。"}
        self.order("trv2", "translation_review",
                   [WorkUnit("Q9", payload={"segment_id": "U0001", **doubt})], segments=self.review_materials())
        self.run_order("trv2", decisions(
            {"doubt_ids": ["Q9"], "action": "改字", "segment_id": "U0001", "quote": "我赞成", "replacement": "我不赞成"}
        ))
        (fix,) = self.decision_versions("改字", "trv2")
        unit = self.altered(
            retranslate_doubts=[{"doubt_id": "Q9", **doubt}],
            check={"previous_version_id": self.translation("U0001").version_id,
                   "retranslate_decision_version_ids": [fix]},
        )
        self.assert_rejected(unit, "不是本段的整段重译结论")


class TestEveryRetranslationDecisionIsCarried(RetranslationCase):
    def test_two_retranslation_decisions_must_both_be_given(self) -> None:
        self.initial_translation()
        self.copyedit_and_review(
            review=[
                {"doubt_ids": ["Q1"], "action": "整段重译", "segment_id": "U0001"},
                {"doubt_ids": ["Q2"], "action": "整段重译", "segment_id": "U0001"},
                {"doubt_ids": ["Q3"], "action": "维持"},
            ]
        )
        unit = self.retranslate_unit()
        partial = WorkUnit(
            "U0001",
            payload={**unit.payload, "retranslate_doubts": unit.payload["retranslate_doubts"][:1]},
            check_data={
                **unit.check_data,
                "retranslate_decision_version_ids": [
                    v for v in self.decision_versions()
                    if self.store.get_artifact_by_version_id(v).content["doubt_ids"] == ["Q1"]
                ],
            },
        )
        self.assert_rejected(partial, "漏了")
        self.order("rt1", "translate", [unit])
        self.run_order("rt1", translated(U0001=SEGMENTS["U0001"]["translation_v2"]))
        (request,) = self.requests("rt1")
        self.assertEqual(request["request_payload"]["units"][0]["payload"], SCENE["expected_retranslate_payload"])


SOURCE_2 = SEGMENTS["U0002"]["source_text"]
CONTEXT = {"prev_context": [], "next_context": [{"segment_id": "U0003", "source_text": "Context only."}]}
LEAKS = ("version_id", "previous_version_id", "decision_version_id", "check_data", "basis_versions")


class TestOneRetranslationPerOrder(RetranslationCase):
    def setUp(self) -> None:
        super().setUp()
        self.initial_translation()
        self.copyedit_and_review(review=[
            {"doubt_ids": ["Q1", "Q2"], "action": "整段重译", "segment_id": "U0001"},
            {"doubt_ids": ["Q3"], "action": "整段重译", "segment_id": "U0002"},
        ])

    def both(self) -> tuple[WorkUnit, WorkUnit]:
        found = self.store.list_adopted_artifacts(artifact_kind="translation_review").values()
        by_segment = {r.content["segment_id"]: r.version_id for r in found}
        third = SCENE["copyedit_doubts"][2]
        first = self.retranslate_unit()
        first.check_data["retranslate_decision_version_ids"] = [by_segment["U0001"]]
        second = WorkUnit(
            "U0002",
            payload={"source_text": SOURCE_2, "previous_translation": SEGMENTS["U0002"]["translation_v1"],
                     "retranslate_doubts": [{"doubt_id": "Q3", "quote": third["quote"], "issue": third["issue"]}]},
            check_data={"previous_version_id": self.translation("U0002").version_id,
                        "retranslate_decision_version_ids": [by_segment["U0002"]]},
        )
        return first, second

    def assert_order_rejected(self, units: list[WorkUnit]) -> None:
        before = self.fake.count_received_requests()
        with self.assertRaisesRegex(ValueError, "一段一张单"):
            self.order("bad", "translate", units)
        with self.assertRaises(KeyError):
            self.disp.get_work_order("bad")
        self.runner.run_until_idle()
        self.assertEqual(self.fake.count_received_requests(), before)

    def test_mixed_with_a_first_translation(self) -> None:
        first, _ = self.both()
        plain = WorkUnit("U0003", payload={"source_text": "three"})
        self.assert_order_rejected([first, plain])
        self.assert_order_rejected([plain, first])

    def test_two_retranslations_in_one_order(self) -> None:
        first, second = self.both()
        self.assert_order_rejected([first, second])
        for order_id, unit in (("rt1", first), ("rt2", second)):
            self.order(order_id, "translate", [unit])


class TestNothingExtraLeaves(RetranslationCase):
    """翻译、校对的前后文和复看的 segments 逐项只许登记过的几样；拒单无落库、无发件。"""

    def assert_refused(self, process: str, units: list[WorkUnit], materials: dict, message: str) -> None:
        before = self.fake.count_received_requests()
        with self.assertRaisesRegex(ValueError, message):
            self.order("bad", process, units, **materials)
        with self.assertRaises(KeyError):
            self.disp.get_work_order("bad")
        self.runner.run_until_idle()
        self.assertEqual(self.fake.count_received_requests(), before)

    def cases(self) -> list[tuple[str, list[WorkUnit]]]:
        return [
            ("translate", [WorkUnit("U0001", payload={"source_text": "s"})]),
            ("copyedit", [WorkUnit("U0001", payload={"source_text": "s", "translation": "t"})]),
        ]

    def test_context_items_carry_only_the_segment_id_and_source(self) -> None:
        for process, units in self.cases():
            for side in ("prev_context", "next_context"):
                for key in (*LEAKS, "translation"):
                    item = {"segment_id": "U0002", "source_text": "ctx", key: 921}
                    self.assert_refused(process, units, {side: [item]}, "只许")
                for bad in ({"segment_id": "U0002"}, {"source_text": "ctx"}, "ctx",
                            {"segment_id": "U0002", "source_text": {"version_id": 1}},
                            {"segment_id": " ", "source_text": "ctx"}):
                    self.assert_refused(process, units, {side: [bad]}, side)
                self.assert_refused(process, units, {side: {"segment_id": "U0002"}}, side)

    def test_repeated_or_in_batch_context_segments(self) -> None:
        one = {"segment_id": "U0002", "source_text": "ctx"}
        other = {"segment_id": "U0002", "source_text": "another"}
        inside = {"segment_id": "U0001", "source_text": "s"}
        for process, units in self.cases():
            self.assert_refused(process, units, {"next_context": [one, other]}, "重复")
            self.assert_refused(process, units, {"prev_context": [one], "next_context": [other]}, "重复")
            self.assert_refused(process, units, {"prev_context": [inside]}, "本批")

    def test_review_segments_carry_only_three_fields_and_no_repeats(self) -> None:
        units = [WorkUnit("QX", payload={"segment_id": "U0001", "issue": "问"})]
        good = self.review_materials()
        for key in LEAKS:
            self.assert_refused("translation_review", units,
                                {"segments": [{**good[0], key: 833}, good[1]]}, "只许")
        conflicting = {**good[0], "source_text": "other source"}
        self.assert_refused("translation_review", units, {"segments": [*good, conflicting]}, "重复")
        self.assert_refused("translation_review", units, {"segments": [*good, good[0]]}, "重复")

    def test_material_supplied_later_goes_through_the_same_checks(self) -> None:
        self.order("tl1", "translate", [WorkUnit("U0001", payload={"source_text": "s"})])
        clean = {"segment_id": "U0002", "source_text": "ctx"}
        for materials, message in (
            ({"next_context": [{**clean, "version_id": 5}]}, "只许"),
            ({"next_context": [{"segment_id": "U0001", "source_text": "s"}]}, "本批"),
            ({"prev_context": [clean], "next_context": [clean]}, "重复"),
        ):
            with self.assertRaisesRegex(ValueError, message):
                self.disp.supply_step_materials("tl1", 1, materials)
        self.disp.supply_step_materials("tl1", 1, {"next_context": [clean]})
        self.run_order("tl1", translated(U0001="译"))
        (request,) = self.requests("tl1")
        self.assertEqual(request["step_context"], {"next_context": [clean]})

    def test_resend_and_reopen_carry_exactly_the_clean_material(self) -> None:
        self.initial_translation()
        self.copyedit_and_review()
        self.order("rt1", "translate", [self.retranslate_unit()], **CONTEXT)
        self.disp.close()
        self.store.close()
        self.store = BookStore.open_book(self.tmp / "book")
        fake, self.disp = open_dispatcher(self.store)
        for resource in (self.store, fake, self.disp):
            self.addCleanup(resource.close)
        fake.enqueue(
            step("rt1", translated(U0001="〔假译·重译〕漏了注号。")),
            step("rt1", translated(U0001=SEGMENTS["U0001"]["translation_v2"])),
        )
        BookRunner(self.disp).run_until_idle()
        sent = fake.get_received_requests()
        self.assertEqual(len(sent), 2)
        for request in sent:
            self.assertEqual(request["step_context"], CONTEXT)
            (unit,) = request["request_payload"]["units"]
            self.assertEqual(unit["payload"], SCENE["expected_retranslate_payload"])
            wire = json.dumps([request["request_payload"]["units"], request["step_context"]], ensure_ascii=False)
            for internal in LEAKS:
                self.assertNotIn(internal, wire)


class TestSourceChain(RetranslationCase):
    """落笔记录和网页版本引用的号都取自走过派工的真实成果，重开后能一路查回疑问原话。底本版号仍是手给的。"""

    def test_web_version_traces_back_to_the_doubt(self) -> None:
        self.initial_translation()
        self.copyedit_and_review(review=[
            {"doubt_ids": ["Q1"], "action": "改字", "segment_id": "U0001", "quote": "我赞成", "replacement": "我不赞成"},
            {"doubt_ids": ["Q2", "Q3"], "action": "维持"},
        ])
        (decided,) = self.decision_versions("改字")
        decision = self.store.get_artifact_by_version_id(decided)
        before = self.translation("U0001")
        with writing(self.store) as w:
            after = save_revised_translation(
                w, segment_id="U0001", base_version_id=before.version_id,
                translation=before.content["translation"].replace("我赞成", "我不赞成"),
            )
            w.save("translation_apply", "a1", {
                "apply_id": "a1", "segment_id": "U0001", "review_order_id": decision.source_order_id,
                "decision_id": decision.artifact_id, "decision_version_id": decided, "doubt_ids": ["Q1"],
                "action": "改字", "status": "已落", "reason": "",
                "before_version_id": before.version_id, "after_version_id": after,
            }, "apply_review")
        publish_web(
            self.store, stage_web(self.store, {"index.html": b"<p>x</p>"}), production_id="job-1",
            snapshot_version_id=1, figures={},
            segments={"U0001": {"state": "译成", "translation_version_id": after}},
        )

        self.disp.close()
        self.store.close()
        store = BookStore.open_book(self.tmp / "book")
        self.addCleanup(store.close)
        used = adopted(store, "web_version")["v0001"]["segments"]["U0001"]["translation_version_id"]
        record = next(r for r in adopted(store, "translation_apply").values() if r["after_version_id"] == used)
        concluded = store.get_artifact_by_version_id(record["decision_version_id"])
        self.assertEqual((concluded.artifact_id, concluded.source_order_id),
                         (record["decision_id"], record["review_order_id"]))
        self.assertEqual(concluded.content["doubt_ids"], record["doubt_ids"])
        self.assertIn(
            {"artifact_kind": "translation", "artifact_id": "U0001", "version_id": record["before_version_id"]},
            [{k: e[k] for k in ("artifact_kind", "artifact_id", "version_id")}
             for e in concluded.basis_versions["adopted_artifacts"]],
        )
        shown = store.get_artifact_by_version_id(record["before_version_id"]).content["translation"]
        self.assertIn(SCENE["copyedit_doubts"][0]["quote"], shown)
        self.assertIn("我不赞成", store.get_artifact_by_version_id(used).content["translation"])


if __name__ == "__main__":
    unittest.main()
