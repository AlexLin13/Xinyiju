"""手写底本预期（work_order_d/draft_expectation.json）加 work_order_c 的标准答案，拼出五页样书应有的底本并逐段比。"""

from __future__ import annotations

import json
import re
import unittest

from tests.helpers import REPO_ROOT
from xinyiju.segment_body import HYPHEN_CHARS, JOIN_REMOVE_HYPHEN

EXPECTATION = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "work_order_d" / "draft_expectation.json").read_text(encoding="utf-8")
)


def _block_texts() -> dict[tuple[str, str], str]:
    """（页号, 块号）→ 标准答案里的文字。答案没有块号，按块的次序对 b1、b2……"""
    out = {}
    for page_id, where in EXPECTATION["ground_truth_map"].items():
        data = json.loads((REPO_ROOT / where["file"]).read_text(encoding="utf-8"))
        page = next(p for p in data["pages"] if p["page_id"] == where["page_id"])
        for i, block in enumerate(page["blocks"], start=1):
            out[(page_id, f"b{i}")] = block["text"]
    return out


def expected_texts() -> list[str]:
    blocks = _block_texts()
    joins = {s["seam_id"]: s["join_mode"] for s in EXPECTATION["seams"]}
    out = []
    for segment in EXPECTATION["segments"]:
        parts = [blocks[(r["page_id"], r["label"])] for r in segment["source_blocks"]]
        text = parts[0]
        for part in parts[1:]:
            mode = joins[segment["seam"]]
            if mode == JOIN_REMOVE_HYPHEN:
                assert text[-1] in HYPHEN_CHARS
                text = text[:-1] + part
            else:
                text = text + " " + part
        out.append(text)
    return out


def assert_expected_draft(case: unittest.TestCase, snap: dict) -> None:
    """22 段的次序、身份、文字、来自哪几页、注号配对、5 处缺口、10 块略过、三处接缝。"""
    segments = snap["segments"]
    wanted = EXPECTATION["segments"]
    case.assertEqual([s["segment_id"] for s in segments], [w["segment_id"] for w in wanted])
    numbers = {s["segment_id"]: s["note_no"] for s in segments}
    for got, want, text in zip(segments, wanted, expected_texts()):
        with case.subTest(want["segment_id"]):
            case.assertEqual((got["role"], got["note_no"]), (want["role"], want["note_no"]))
            case.assertEqual(got["pages"], list(dict.fromkeys(r["page_id"] for r in want["source_blocks"])))
            case.assertEqual(got["belongs_to"], [])
            # 底本记号换回印刷注号、【此处识别不清晰】以后和标准答案逐字一样
            plain = re.sub(r"\[\[注:(U\d+)\]\]", lambda m: numbers[m.group(1)], got["text"])
            plain = re.sub(r"\[\[缺:G\d+\]\]", "【此处识别不清晰】", plain)
            case.assertEqual(plain, text)
            refs = [numbers[x] for x in re.findall(r"\[\[注:(U\d+)\]\]", got["text"])]
            case.assertEqual(refs, want.get("note_refs", []))
    paired = [x for s in segments for x in re.findall(r"\[\[注:(U\d+)\]\]", s["text"])]
    case.assertEqual(sorted(paired), sorted(p["segment_id"] for p in EXPECTATION["note_pairing"]))
    case.assertEqual(snap["unpaired_notes"], [])
    figure = next(s for s in segments if s["role"] == "图")
    case.assertEqual((figure["figure_page_id"], figure["figure_box"]), ("p5", [0.21, 0.32, 0.87, 0.67]))
    case.assertEqual([(g["gap_id"], g["page_id"], g["block_label"]) for g in snap["gaps"]],
                     [(g["gap_id"], g["page_id"], g["label"]) for g in EXPECTATION["gaps"]])
    case.assertEqual(
        sorted((s["source_ref"]["page_id"], s["source_ref"]["label"]) for s in snap["skipped_blocks"]),
        sorted((s["page_id"], s["label"]) for s in EXPECTATION["skipped_blocks"]))
    joined = "\n".join(s["text"] for s in segments)
    for reading in ("expectations of what", "wilderness in which Ismael", "Jerom, Le Clerc"):
        case.assertIn(reading, joined)
    case.assertEqual(
        {k: (v["applied"], v["join_mode"]) for k, v in snap["seams"].items()},
        {s["seam_id"]: (True, s["join_mode"]) for s in EXPECTATION["seams"]})
