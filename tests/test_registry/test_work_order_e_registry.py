"""程序成果的种类与字段在登记处一处写明；一批多大按页，默认 2。"""

from __future__ import annotations

import unittest

from tests.helpers import SRC_DIR  # noqa: F401
from xinyiju.config import DEFAULT_CONFIG, PENDING_TRIAL_FIELDS, FoundationConfig
from xinyiju.registry import PROGRAM_ARTIFACT_REGISTRY

DIGEST = "0" * 64

GOOD: dict[str, dict] = {
    "translation_basis": {"snapshot_version_id": 7},
    "translation_context": {"order_id": "tl1", "batch_size": 2, "context_segments": 1, "prev_segment_ids": [], "next_segment_ids": ["U0007"]},
    "translation_apply": {
        "apply_id": "a1", "segment_id": "U0001", "review_order_id": "trv1", "decision_id": "dec_1",
        "decision_version_id": 3, "doubt_ids": ["Q1"], "action": "改字", "status": "已落", "reason": "",
        "before_version_id": 1, "after_version_id": 2,
    },
    "figure_choice": {"segment_id": "U0021", "mode": "整页"},
    "web_version": {
        "web_version": "v0001", "state": "已发布", "snapshot_version_id": 7,
        "production_id": "job-1", "staging": ".staging-12-0a1b2c3d4e",
        "segments": {
            "U0001": {"state": "译成", "translation_version_id": 2},
            "U0002": {"state": "没译成", "translation_version_id": None},
            "U0003": {"state": "没校完", "translation_version_id": 4},
        },
        "figures": {"U0021": "裁图"},
        "files": {"index.html": DIGEST, "pages/p1.png": DIGEST},
    },
}

NO_CONCLUSION = {
    **GOOD["translation_apply"], "action": "", "decision_id": None, "decision_version_id": None,
    "status": "没收到结论", "after_version_id": None,
}


class TestProgramArtifactKinds(unittest.TestCase):
    def assert_bad(self, kind: str, **changes) -> None:
        with self.assertRaises(ValueError, msg=f"{kind} {changes}"):
            PROGRAM_ARTIFACT_REGISTRY.validate(kind, {**GOOD[kind], **changes})

    def test_good_contents_are_accepted(self) -> None:
        for kind, content in GOOD.items():
            PROGRAM_ARTIFACT_REGISTRY.validate(kind, content)
        PROGRAM_ARTIFACT_REGISTRY.validate("translation_apply", NO_CONCLUSION)

    def test_missing_and_extra_fields_are_rejected(self) -> None:
        for kind, content in GOOD.items():
            for field in content:
                with self.assertRaises(ValueError, msg=f"{kind} 缺 {field}"):
                    PROGRAM_ARTIFACT_REGISTRY.validate(kind, {k: v for k, v in content.items() if k != field})
            self.assert_bad(kind, extra_field=1)

    def test_model_doubts_and_conclusions_are_referenced_not_copied(self) -> None:
        for copied in ("quote", "issue", "replacement", "translation"):
            self.assert_bad("translation_apply", **{copied: "抄来的原话"})

    def test_field_values(self) -> None:
        self.assert_bad("translation_basis", snapshot_version_id=True)
        self.assert_bad("translation_basis", snapshot_version_id=0)
        self.assert_bad("translation_context", order_id="")
        self.assert_bad("translation_context", batch_size=0)
        self.assert_bad("translation_context", context_segments=-1)
        self.assert_bad("translation_context", prev_segment_ids=None)
        self.assert_bad("translation_context", next_segment_ids=["U0007", "U0007"])
        self.assert_bad("translation_apply", doubt_ids=[])
        self.assert_bad("translation_apply", action="插入")
        self.assert_bad("translation_apply", decision_version_id=None)
        self.assert_bad("translation_apply", action="")
        self.assert_bad("translation_apply", status="")
        self.assert_bad("translation_apply", before_version_id=None)
        self.assert_bad("figure_choice", mode="放大")
        self.assert_bad("web_version", web_version="1")
        self.assert_bad("web_version", state="半份")
        self.assert_bad("web_version", production_id=" ")
        self.assert_bad("web_version", staging="v0001")
        self.assert_bad("web_version", staging="../.staging-1-ab")
        self.assert_bad("web_version", figures={"U0021": "放大"})
        self.assert_bad("web_version", files={})
        self.assert_bad("web_version", files={"../index.html": DIGEST})
        self.assert_bad("web_version", files={"index.html": "abc"})
        # 没译成的段不许带译稿版本，旧稿进不了正文；译成的必须写明用了哪一版
        self.assert_bad("web_version", segments={"U0002": {"state": "没译成", "translation_version_id": 1}})
        self.assert_bad("web_version", segments={"U0001": {"state": "译成", "translation_version_id": None}})
        self.assert_bad("web_version", segments={"U0001": {"state": "好了", "translation_version_id": 1}})


class TestBatchConfig(unittest.TestCase):
    def test_batch_is_counted_in_pages_and_defaults_to_two(self) -> None:
        self.assertEqual(DEFAULT_CONFIG.batch_size, 2)
        self.assertIn("页", PENDING_TRIAL_FIELDS["batch_size"])
        self.assertEqual(FoundationConfig(batch_size=3).batch_size, 3)
        self.assertEqual(FoundationConfig(batch_size=1).batch_size, 1)
        with self.assertRaises(ValueError):
            FoundationConfig(batch_size=0)

    def test_old_positional_calls_keep_their_meaning(self) -> None:
        """早先的位置参数次序，逐个照旧；后添的字段只能按名字给。"""
        old = ("batch_size", "max_in_flight_orders", "uncertain_wait_seconds", "not_accepted_wait_seconds",
               "not_accepted_retry_interval_seconds", "consecutive_failure_limit")
        values = (11, 12, 13.0, 14.0, 15.0, 16)
        for count in range(1, len(old) + 1):
            config = FoundationConfig(*values[:count])
            self.assertEqual([getattr(config, n) for n in old[:count]], list(values[:count]))
            self.assertEqual(config.context_segments, 1)
        config = FoundationConfig(3, 2)
        self.assertEqual((config.batch_size, config.max_in_flight_orders, config.context_segments), (3, 2, 1))
        with self.assertRaises(TypeError):
            FoundationConfig(*values, 1)

    def test_context_amount_is_configured(self) -> None:
        self.assertEqual(DEFAULT_CONFIG.context_segments, 1)
        self.assertIn("待试验", PENDING_TRIAL_FIELDS["context_segments"])
        self.assertEqual(FoundationConfig(context_segments=2).context_segments, 2)
        with self.assertRaises(ValueError):
            FoundationConfig(context_segments=-1)


if __name__ == "__main__":
    unittest.main()
