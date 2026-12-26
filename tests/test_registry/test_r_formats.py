"""改书三道工序的收件：合格的照收，号不对、引的话不在、记号丢了、格式不对的一条不收。纯计算，不碰书库。"""

from __future__ import annotations

import json
import unittest

from tests import helpers  # noqa: F401  先把 src 放进路径
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

SEGMENT = {"segment_id": "U0003", "source_text": "He went north[[注:U0009]] in [[缺:G0001]]. He went.", "translation": "他向北去了[[注:U0009]]，在[[缺:G0001]]。他去了。"}
CONTEXT = {"page_images": ["page_img_p1"], "segments": [SEGMENT], "ai_notes": [{"note_id": "A0001", "segment_id": "U0003", "quote": "", "text": "旧注。"}]}


def advice(action: str = "改译文", target: str = "U0003", quote: str = "向北", replacement: str = "向南", reason: str = "原页是 south。") -> dict:
    return {"action": action, "target_id": target, "quote": quote, "replacement": replacement, "reason": reason}


class TestFixReview(unittest.TestCase):
    def reply(self, *rows: dict, truncated: bool = False):
        return PROCESS_REGISTRY.validate_response("fix_review", json.dumps({"advice": list(rows)}, ensure_ascii=False),
                                                  [WorkUnit("C0001", {"segment_id": "U0003", "issue": "?"})], truncated=truncated, step_context=CONTEXT)

    def test_good(self) -> None:
        for rows in ([advice()], [advice("维持", "", "", "")], [advice("改注", "A0001", "", "新注。")], [advice("删注", "A0001", "", "")],
                     [advice("改原文", quote="in [[缺:G0001]]", replacement="in May"), advice(quote="在[[缺:G0001]]", replacement="在五月")]):
            with self.subTest(rows):
                got = self.reply(*rows)
                self.assertEqual((got.is_complete_format, got.valid_items), (True, {"C0001": {"advice": rows}}), got.format_errors)

    def test_what_the_action_does_not_use_is_ignored(self) -> None:
        """用不着的字段填了什么都不算坏：真模型头一回就这样白花了两次钱。"""
        for name in ("fix_review_keeps_but_fills_more", "fix_review_keeps_but_fills_the_sheet_no"):
            raw = (helpers.REPO_ROOT / "tests" / "fixtures" / "sample_books" / "real" / f"{name}.json").read_text(encoding="utf-8")
            got = PROCESS_REGISTRY.validate_response("fix_review", raw, [WorkUnit("C0001", {"segment_id": "U0003", "issue": "?"})], step_context=CONTEXT)
            (one,) = got.valid_items["C0001"]["advice"]
            self.assertEqual((got.is_complete_format, one["action"], one["target_id"], one["quote"]), (True, "维持", "", ""), got.format_errors)
            self.assertIn("That night he wrote", one["reason"])
        for row, kept in ((advice("维持", "U0004", "没有的话", "x"), advice("维持", "", "", "")), ({**advice(), "more": 1}, advice()),
                          (advice(replacement="向北"), advice("维持", "", "", "")), (advice("删注", "A0001", "x", "y"), advice("删注", "A0001", "", "")),
                          ({"action": "维持", "reason": "原页是 south。"}, advice("维持", "", "", ""))):
            with self.subTest(row):
                self.assertEqual(self.reply(row).valid_items, {"C0001": {"advice": [kept]}})

    def test_bad(self) -> None:
        for name, rows in {
            "空的": [], "没有理由": [advice(reason=" ")], "没给的段": [advice(target="U0004")], "引的话不在": [advice(quote="向东")],
            "引的话有两处": [advice(quote="去了")], "切断记号": [advice(quote="注:U0009")], "丢了注号": [advice(quote="去了[[注:U0009]]", replacement="去了")],
            "添了缺口": [advice(replacement="[[缺:G0001]]")], "没编号的缺口": [advice(replacement="【此处识别不清晰】")],
            "叠在一起": [advice(), advice(quote="他向北", replacement="她向北")],
            "没给的注": [advice("改注", "A0002", "", "x")], "改注空着": [advice("改注", "A0001", "", "")], "不认得的动作": [advice("重写")],
            "缺了要用的": [{"action": "改译文", "target_id": "U0003", "reason": "x"}]}.items():
            with self.subTest(name):
                got = self.reply(*rows)
                self.assertFalse(got.is_complete_format)
                self.assertEqual((got.valid_items, bool(got.format_errors)), ({}, True))
        self.assertFalse(self.reply(advice(), truncated=True).is_complete_format)


class TestRippleReview(unittest.TestCase):
    UNITS = [WorkUnit(f"C0002.{n}", {"kind": "译文", "id": "U0003", "why": "x", "old_source": "a", "new_source": "b", "text": SEGMENT["translation"], "renamed": [],
                                     "marks": ["[[注:U0009]]", "[[缺:G0001]]"], **more}) for n, more in ((1, {}), (2, {"old_source": "b", "renamed": [{"old": "他", "new": "她"}]}))]

    def reply(self, *rows: dict):
        return PROCESS_REGISTRY.validate_response("ripple_review", json.dumps({"advice": list(rows)}, ensure_ascii=False), self.UNITS)

    @staticmethod
    def row(n: int, action: str = "不动", edits: list | None = None, translation: str = "") -> dict:
        return {"unit_id": f"C0002.{n}", "action": action, "edits": [{"quote": a, "replacement": b} for a, b in edits or []],
                "new_text": translation, "reason": "理由。"}

    def test_good_ones_are_kept_one_by_one(self) -> None:
        good = self.row(1, "改字", [("向北", "向南"), ("他去了", "他走了")])
        got = self.reply(good, self.row(2, "重译", translation="整段换掉[[注:U0009]][[缺:G0001]]"))
        self.assertEqual((got.valid_items, got.missing_unit_ids, got.is_complete_format), ({"C0002.1": good}, ["C0002.2"], False))  # 改名不许重译
        redone = self.row(1, "重译", translation="重译[[缺:G0001]][[注:U0009]]")
        self.assertTrue(self.reply(redone, self.row(2)).is_complete_format)

    def test_what_the_action_does_not_use_is_ignored(self) -> None:
        for row, kept in ((self.row(1, "不动", [("没有", "x")], "x"), self.row(1)), (self.row(1, "改字", [("向北", "向北")]), self.row(1)),
                          (self.row(1, "改字", [("向北", "向南")], "多写的"), self.row(1, "改字", [("向北", "向南")])),
                          ({"unit_id": "C0002.1", "action": "不动", "reason": "理由。", "more": 1}, self.row(1))):
            with self.subTest(row):
                self.assertEqual(self.reply(row, self.row(2)).valid_items["C0002.1"], kept)

    def test_bad(self) -> None:
        for name, row in {
            "漏了注号": self.row(1, "重译", translation="重译[[缺:G0001]]"), "改字没写": self.row(1, "改字"), "重译没写": self.row(1, "重译"),
            "引的话不在": self.row(1, "改字", [("向东", "x")]), "叠在一起": self.row(1, "改字", [("他向北", "x"), ("向北", "y")]),
            "少了字段": {"unit_id": "C0002.1"}}.items():
            with self.subTest(name):
                got = self.reply(row, self.row(2))
                self.assertEqual((list(got.valid_items), got.missing_unit_ids), (["C0002.2"], ["C0002.1"]))
        self.assertEqual(self.reply(self.row(1), self.row(2), self.row(3)).out_of_scope_ids, ["C0002.3"])
        self.assertEqual(self.reply(self.row(1), self.row(1, "改字", [("向北", "向南")]), self.row(2)).conflicting_ids, ["C0002.1"])


if __name__ == "__main__":
    unittest.main()
