"""落笔：纯计算一层，和走完整派工一层。坏情形和预期手写在 work_order_e/apply_cases.json。"""

from __future__ import annotations

import json
import unittest
from collections import Counter

from tests import e_book_scripts as b
from tests.d_book_scripts import decisions
from tests.helpers import REPO_ROOT
from xinyiju import e_apply
from xinyiju.d_draft import writing
from xinyiju.e_apply import APPLIED, FAILED, Ruling, apply_round, check_record, records_of, settle_segment
from xinyiju.e_state import FactsBroken, NotSettled, segment_states
from xinyiju.e_store import save_revised_translation
from xinyiju.models import GAP_MARKER_RE, NOTE_MARKER_RE

DATA = json.loads((REPO_ROOT / "tests" / "fixtures" / "work_order_e" / "apply_cases.json").read_text(encoding="utf-8"))
CASES = {c["name"]: c for c in DATA["cases"]}


def markers(text: str) -> tuple[Counter, Counter, int]:
    return Counter(NOTE_MARKER_RE.findall(text)), Counter(GAP_MARKER_RE.findall(text)), text.count("【此处识别不清晰】")


class TestPure(unittest.TestCase):
    def test_hand_written_cases(self) -> None:
        for name, case in CASES.items():
            with self.subTest(name):
                source = DATA[case["text"]]["source"]
                before = case.get("translation") or DATA[case["text"]]["translation"]
                rulings = [
                    Ruling(str(i), "改字", "U0001", *e) if e else Ruling(str(i), "整段重译", "U0001")
                    for i, e in enumerate(case["edits"])
                ]
                settled = settle_segment("U0001", source, before, rulings, final=False)
                self.assertEqual(settled.text, case["after"])
                for i, (status, reason) in enumerate(case["outcomes"]):
                    self.assertEqual(settled.outcomes[str(i)][0], status)
                    self.assertIn(reason, settled.outcomes[str(i)][1])
                self.assertEqual(markers(settled.text or before), markers(source))
                # 和结论交来的先后无关
                self.assertEqual(settle_segment("U0001", source, before, rulings[::-1], final=False), settled)

    def test_other_segment_and_stale_edits_do_not_land(self) -> None:
        good = Ruling("a", "改字", "U0001", "甲", "子")
        astray = Ruling("b", "改字", "U0002", "乙", "丑")
        settled = settle_segment("U0001", "x", "甲乙", [good, astray], final=False)
        self.assertEqual(settled.text, "子乙")
        self.assertEqual(settled.outcomes["b"], (FAILED, "结论指的段不是疑问所在的那一段"))
        settled = settle_segment("U0001", "x", "甲乙", [good], final=False, stale=True)
        self.assertIsNone(settled.text)
        self.assertEqual(settled.outcomes["a"][0], FAILED)
        self.assertIn("不是现在用的", settled.outcomes["a"][1])

    def test_other_actions_and_second_round(self) -> None:
        rulings = [Ruling("a", "维持"), Ruling("b", "仍拿不准"), Ruling("c", ""), Ruling("d", "整段重译", "U0001"),
                   Ruling("e", "整段重译", "U0001")]
        settled = settle_segment("U0001", "x", "甲", rulings, final=True)
        self.assertIsNone(settled.text)
        self.assertEqual([settled.outcomes[k][0] for k in "abcde"],
                         ["维持", "仍拿不准", "没收到结论", "复看仍要求重译", "复看仍要求重译"])

    def test_only_listed_combinations_are_allowed(self) -> None:
        def record(action: str, status: str, after: int | None, reason: str = "说明") -> dict:
            return {"apply_id": "x", "action": action, "status": status, "after_version_id": after, "reason": reason}

        allowed = {("改字", "已落", True), ("改字", "没落上", False), ("改字", "随重译作废", False), ("维持", "维持", False),
                   ("仍拿不准", "仍拿不准", False), ("整段重译", "要求重译", False), ("整段重译", "复看仍要求重译", False),
                   ("", "没收到结论", False), ("整段重译", "没落上", False),
                   *((action, "已失效", False) for action in ("改字", "维持", "仍拿不准", "整段重译", ""))}
        actions = {a for a, _, _ in allowed}
        statuses = {s for _, s, _ in allowed} | {"随便写"}
        for action in actions:
            for status in statuses:
                for after in (True, False):
                    content = record(action, status, 7 if after else None)
                    with self.subTest(action=action, status=status, after=after):
                        if (action, status, after) in allowed:
                            check_record(content)
                        else:
                            with self.assertRaises(e_apply.RecordError):
                                check_record(content)
        with self.assertRaises(e_apply.RecordError):
            check_record(record("改字", "没落上", None, ""))


class TestThroughDispatch(b.HandBookCase):
    """同样的坏情形走完整派工：U0001 是坏的那一段，U0002 每次都有一处好改字。"""

    def run_case(self, name: str) -> None:
        case = CASES[name]
        base = DATA[case["text"]]
        before = case.get("translation") or base["translation"]
        self.hand_book(base["printed"], "Another line.")
        self.assertEqual(self.snapshot["segments"][0]["text"], base["source"])
        edits, count = case["edits"], len(case["edits"])
        rejected = case.get("intake", [False] * count)
        entries = [b.edit("U0001", *e, self.q(i)) if e else b.retranslate("U0001", self.q(i))
                   for i, e in enumerate(edits, start=1)]
        entries.append(b.edit("U0002", "春", "秋", self.q(count + 1)))
        answers = {
            "tl_U0001": [b.translated({"U0001": before, "U0002": "春天。"})],
            "ce_U0001": [b.doubts(*[b.doubt("U0001", "", f"第 {i} 处") for i in range(count)], b.doubt("U0002", "春"))],
            "tv1_U0001": [decisions(*entries)] + [b.BAD] * any(rejected),
        }
        if "retranslated" in case:
            answers["rt_U0001"] = [b.translated({"U0001": case["retranslated"]})]
            answers["ce2_U0001"] = [b.doubts()]
        states = self.translate(answers)

        records = {q: r for r in records_of(self.store, "tv1_U0001") for q in r["doubt_ids"]}
        self.assertEqual(len(records), count + 1)
        for i, (status, reason) in enumerate(case["outcomes"]):
            if rejected[i]:
                status, reason = "没收到结论", "没有交回"
            record = records[self.q(i + 1)]
            self.assertEqual((record["segment_id"], record["status"]), ("U0001", status))
            self.assertIn(reason, record["reason"])
        self.assertEqual(records[self.q(count + 1)]["status"], APPLIED)
        self.assertEqual(self.text_of("U0002"), "秋天。")
        self.assertEqual((states["U0002"].state, len(states["U0002"].versions)), ("译成", 2))

        final = case.get("retranslated") or case["after"] or before
        self.assertEqual(self.text_of("U0001"), final)
        self.assertEqual(markers(final), markers(base["source"]))
        self.assertEqual(len(states["U0001"].versions), 1 if final == before else 2)
        unfinished = "retranslated" not in case and any(s == "没落上" for s, _ in case["outcomes"])
        self.assertEqual(states["U0001"].state, "没校完" if unfinished else "译成")
        self.assertEqual(bool(states["U0001"].reasons), unfinished)


def _add_cases() -> None:
    for i, name in enumerate(CASES, start=1):
        def test(self, name=name) -> None:
            self.run_case(name)
        test.__doc__ = name
        setattr(TestThroughDispatch, f"test_case_{i:02d}", test)


_add_cases()


class TestRounds(b.HandBookCase):
    def to_review(self, *entries: dict, doubts: list[dict], texts: dict[str, str], more: dict | None = None):
        """两段的小书办到复看交回、还没落笔。"""
        self.hand_book("First line.", "Second line.")

        class Stop(Exception):
            pass

        def hook(point: str) -> None:
            if point == "e_before_apply":
                raise Stop

        with self.assertRaises(Stop):
            self.translate({"tl_U0001": [b.translated(texts)], "ce_U0001": [b.doubts(*doubts)],
                            "tv1_U0001": [decisions(*entries)], **(more or {})}, fault_hook=hook)

    def by_doubt(self) -> dict[str, dict]:
        return {q: r for r in records_of(self.store, "tv1_U0001") for q in r["doubt_ids"]}

    def test_edit_that_points_at_another_segment_does_not_land(self) -> None:
        self.to_review(b.edit("U0002", "乙", "丑", "Q1"), b.edit("U0002", "丙", "寅", "Q2"),
                       doubts=[b.doubt("U0001", "甲"), b.doubt("U0002", "丙")], texts={"U0001": "甲", "U0002": "乙丙"})
        states = self.go()
        self.assertEqual((self.text_of("U0001"), self.text_of("U0002")), ("甲", "乙寅"))
        record = self.by_doubt()["Q1"]
        self.assertEqual((record["segment_id"], record["status"]), ("U0001", FAILED))
        self.assertEqual([states[s].state for s in ("U0001", "U0002")], ["没校完", "译成"])

    def test_one_edit_answering_doubts_of_two_segments_does_not_land(self) -> None:
        self.to_review(b.edit("U0001", "甲", "子", "Q1", "Q2"),
                       doubts=[b.doubt("U0001", "甲"), b.doubt("U0002", "乙")], texts={"U0001": "甲", "U0002": "乙"})
        states = self.go()
        self.assertEqual(self.text_of("U0001"), "甲")
        self.assertEqual({q: (r["segment_id"], r["status"]) for q, r in self.by_doubt().items()},
                         {"Q1": ("U0001", FAILED), "Q2": ("U0002", FAILED)})
        self.assertEqual([states[s].state for s in ("U0001", "U0002")], ["没校完", "没校完"])

    def test_one_decision_for_two_doubts_lands_once(self) -> None:
        self.to_review(b.edit("U0001", "甲", "子", "Q1", "Q2"),
                       doubts=[b.doubt("U0001", "甲", "一"), b.doubt("U0001", "甲", "二")], texts={"U0001": "甲乙", "U0002": "丙"})
        states = self.go()
        (record,) = records_of(self.store, "tv1_U0001")
        self.assertEqual((record["doubt_ids"], record["status"]), (["Q1", "Q2"], APPLIED))
        self.assertEqual(self.text_of("U0001"), "子乙")
        self.assertEqual(states["U0001"].versions[-1], record["after_version_id"])
        self.assertEqual(len(states["U0001"].versions), 2)

    def test_reviewed_version_is_no_longer_current(self) -> None:
        self.to_review(b.edit("U0001", "甲", "子", "Q1"), b.edit("U0002", "乙", "丑", "Q2"),
                       doubts=[b.doubt("U0001", "甲"), b.doubt("U0002", "乙")], texts={"U0001": "甲", "U0002": "乙"})
        old = self.store.get_adopted_artifact("U0001", artifact_kind="translation").version_id
        with writing(self.store) as w:
            save_revised_translation(w, segment_id="U0001", base_version_id=old, translation="甲甲")
        apply_round(self.store, self.disp, self.snapshot, 1)
        self.assertEqual((self.text_of("U0001"), self.text_of("U0002")), ("甲甲", "丑"))
        record = self.by_doubt()["Q1"]
        self.assertEqual((record["status"], record["before_version_id"]), (FAILED, old))
        self.assertIn("不是现在用的", record["reason"])
        with self.assertRaisesRegex(FactsBroken, "U0001"):  # 来路不明的一版，也不当作译成
            segment_states(self.store, self.snapshot)

    def test_round_is_applied_once_and_all_or_nothing(self) -> None:
        self.to_review(b.edit("U0001", "甲", "甲甲", "Q1"), b.keep("Q2"),
                       doubts=[b.doubt("U0001", "甲"), b.doubt("U0002", "乙")], texts={"U0001": "甲", "U0002": "乙"})

        def boom(point: str) -> None:
            if point == "e_apply_mid":
                raise RuntimeError("断")

        with self.assertRaisesRegex(RuntimeError, "断"):
            apply_round(self.store, self.disp, self.snapshot, 1, fault_hook=boom)
        self.assertEqual(self.text_of("U0001"), "甲")
        self.assertEqual(records_of(self.store, "tv1_U0001"), [])
        points: list[str] = []
        for _ in range(3):
            apply_round(self.store, self.disp, self.snapshot, 1, fault_hook=points.append)
        self.assertEqual(points, ["e_before_apply", "e_apply_mid"])
        self.assertEqual(self.text_of("U0001"), "甲甲")
        self.assertEqual(len(self.store.list_artifact_versions("U0001", artifact_kind="translation")), 2)
        self.assertEqual(sorted(r["status"] for r in records_of(self.store, "tv1_U0001")), sorted(["已落", "维持"]))

    def test_unsettled_review_is_not_applied(self) -> None:
        self.hand_book("First line.", "Second line.")
        self.fake.enqueue(*b.steps({"tl_U0001": [b.translated({"U0001": "甲", "U0002": "乙"})],
                                    "ce_U0001": [b.doubts(b.doubt("U0001", "甲"))]}))
        self.fake.enqueue(b.FakeScriptStep(match_order_id="tv1_U0001", status="no_response"))
        self.assertIsNone(self.go())
        with self.assertRaisesRegex(NotSettled, "tv1_U0001"):
            apply_round(self.store, self.disp, self.snapshot, 1)
        self.assertEqual(records_of(self.store, "tv1_U0001"), [])


if __name__ == "__main__":
    unittest.main()
