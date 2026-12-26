"""制作请求 web_request 的字段在登记处写定，只有三样。"""

from __future__ import annotations

import unittest

from tests.helpers import SRC_DIR  # noqa: F401
from xinyiju.registry import PROGRAM_ARTIFACT_REGISTRY

GOOD = {"production_id": "M0001", "snapshot_version_id": 7, "input_digest": "0123456789abcdef" * 4}


class TestWebRequestKind(unittest.TestCase):
    def assert_bad(self, **changes) -> None:
        with self.assertRaises(ValueError, msg=str(changes)):
            PROGRAM_ARTIFACT_REGISTRY.validate("web_request", {**GOOD, **changes})

    def test_the_three_fields_are_accepted(self) -> None:
        self.assertIn("web_request", PROGRAM_ARTIFACT_REGISTRY.list_kinds())
        PROGRAM_ARTIFACT_REGISTRY.validate("web_request", GOOD)

    def test_each_field_is_required_and_nothing_else_is_allowed(self) -> None:
        for field in GOOD:
            with self.assertRaises(ValueError, msg=f"缺 {field}"):
                PROGRAM_ARTIFACT_REGISTRY.validate("web_request", {k: v for k, v in GOOD.items() if k != field})
        # 版号、发布状态、暂存归属仍只记在 web_version 里，请求里一样都不许带
        for extra in ("web_version", "state", "staging", "files", "confirmed", "created_at"):
            self.assert_bad(**{extra: "x"})

    def test_field_values(self) -> None:
        for bad_id in ("", "  ", " M0001", "M0001 ", None, 1):
            self.assert_bad(production_id=bad_id)
        for bad_snapshot in (0, -1, True, "7", None, 7.0):
            self.assert_bad(snapshot_version_id=bad_snapshot)
        for bad_digest in ("", "abc", "0" * 63, "0" * 65, "G" * 64, "ABCDEF0123456789" * 4, None, 0):
            self.assert_bad(input_digest=bad_digest)

    def test_the_web_version_record_is_unchanged(self) -> None:
        """增补不动旧网页格式：web_version 仍是原来那八样。"""
        record = {
            "web_version": "v0001", "state": "已发布", "production_id": "M0001",
            "staging": ".staging-12-0a1b2c3d4e", "snapshot_version_id": 7,
            "segments": {}, "figures": {}, "files": {"index.html": "0" * 64},
        }
        PROGRAM_ARTIFACT_REGISTRY.validate("web_version", record)
        with self.assertRaises(ValueError):
            PROGRAM_ARTIFACT_REGISTRY.validate("web_version", {**record, "input_digest": "0" * 64})


if __name__ == "__main__":
    unittest.main()
