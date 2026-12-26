"""给模型的说明、单点格式定义与假模型默认好件自检。"""

from __future__ import annotations

import dataclasses
import json
import re
import unittest

from tests.helpers import REPO_ROOT
from xinyiju.registry import ActionFieldRule, PROCESS_REGISTRY, THIN_LINE_PROCESS_NAMES, ProcessRegistry, WorkUnit


class TestWorkOrderCReworkRegistry(unittest.TestCase):
    def test_item6_prompts_restored_examples_valid_and_default_good_passes_validator(self) -> None:
        """读页四道还原试验原文、去掉试验专用句、补全字段说明；译文复看去掉 reason；每道每步示例与默认好件自检全过。"""
        trial_only_sentence = "这些页是从书里截取的连续几页，开头和结尾可能接不上前后文"
        for name in ("seam_observe", "transcribe", "proofread", "reading_review"):
            spec = PROCESS_REGISTRY.get(name)
            for step_no in range(1, spec.max_steps + 1):
                instr = PROCESS_REGISTRY.build_format_instructions(name, step_no=step_no)
                self.assertNotIn(trial_only_sentence, instr, f"{name} step {step_no} 不应残留试验专用句")

        # 读页原文关键句回归检查
        trans_instr = PROCESS_REGISTRY.build_format_instructions("transcribe", step_no=1)
        self.assertIn("不得擅自删节正文、旁注或脚注", trans_instr)
        self.assertIn("不猜测缺失字", trans_instr)
        self.assertIn("reason", trans_instr)
        self.assertIn("seam_id", trans_instr)
        self.assertIn("note", trans_instr)

        pr2_instr = PROCESS_REGISTRY.build_format_instructions("proofread", step_no=2)
        self.assertIn("双向核对", pr2_instr)
        self.assertIn("__START__", pr2_instr)

        rr_instr = PROCESS_REGISTRY.build_format_instructions("reading_review", step_no=1)
        self.assertIn("仅出现一次的精确原文片段", rr_instr)
        self.assertIn("不得重叠", rr_instr)
        self.assertIn("__START__", rr_instr)
        self.assertIn("不接", rr_instr)
        self.assertIn("确实拿不准的选“仍拿不准”，不得猜补", rr_instr)

        # 翻译、两种复看不许把空列表写成合法空件
        for name in ("translate", "reading_review", "translation_review"):
            step = PROCESS_REGISTRY.get(name).get_step_spec(1)
            assert step is not None
            self.assertIsNone(step.empty_example, f"{name} 不得把空列表登记为合法空件")
            instr = PROCESS_REGISTRY.build_format_instructions(name, step_no=1)
            self.assertNotIn("合法空件", instr)

        # 译文复看去掉 reason，读页复看保留 reason
        trv_bad_reason = PROCESS_REGISTRY.validate_response(
            "translation_review",
            json.dumps({"decisions": [{"doubt_ids": ["TQ1"], "action": "维持", "reason": "多出的"}]}, ensure_ascii=False),
            [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i"})],
            step_context={"segments": [{"segment_id": "U1", "source_text": "s", "translation": "t"}]},
        )
        self.assertFalse(trv_bad_reason.is_complete_format)

        rr_with_reason = PROCESS_REGISTRY.validate_response(
            "reading_review",
            json.dumps({"decisions": [{"doubt_ids": ["Q1"], "action": "维持", "reason": "原页一致"}]}, ensure_ascii=False),
            [WorkUnit("Q1", payload={"issue": "i"})],
            step_context={
                "page_images": ["p1.png"],
                "is_last_page": True,
                "draft_segments": [{"segment_id": "U1", "text": "s"}],
                "seams": [],
            },
        )
        self.assertTrue(rr_with_reason.is_complete_format)

        # 每道每步的默认好件（含带记号的翻译、带半章的照录）拿自己的收件检查都过
        sample_inputs = {
            ("seam_observe", 1): (
                [WorkUnit("p1_p2")],
                {"prev_page_image": "p1.png", "next_page_image": "p2.png"},
            ),
            ("transcribe", 1): (
                [WorkUnit("p3")],
                {
                    "full_page": "p3.png",
                    "expected_stamps": [
                        {"seam_id": "S002", "stamp_id": "S002_前", "position": "tail"},
                        {"seam_id": "S003", "stamp_id": "S003_前", "position": "tail"},
                    ],
                },
            ),
            ("transcribe", 2): (
                [WorkUnit("p3")],
                {
                    "full_page": "p3.png",
                    "expected_stamps": [
                        {"seam_id": "S002", "stamp_id": "S002_前", "position": "tail"},
                    ],
                    "zoom_crop": "p3_crop.png",
                },
            ),
            ("proofread", 1): (
                [WorkUnit("p1")],
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
            ),
            ("proofread", 2): (
                [WorkUnit("p1")],
                {
                    "page_images": ["p1.png", "p2.png"],
                    "is_last_page": False,
                    "draft_segments": [{"segment_id": "U1", "text": "abc"}],
                    "skipped_blocks": [],
                },
            ),
            ("reading_review", 1): (
                [WorkUnit("Q1", payload={"issue": "i1"})],
                {
                    "page_images": ["p1.png"],
                    "is_last_page": True,
                    "draft_segments": [{"segment_id": "U1", "text": "abc"}],
                    "seams": [],
                },
            ),
            ("translate", 1): (
                [WorkUnit("U1", payload={"source_text": "Text [[注:N1]] and [[缺:G0001]]"})],
                {},
            ),
            ("copyedit", 1): (
                [WorkUnit("U1", payload={"source_text": "src", "translation": "译文"})],
                {},
            ),
            ("translation_review", 1): (
                [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
                {"segments": [{"segment_id": "U1", "source_text": "src", "translation": "译文"}]},
            ),
        }

        # 每道每步的示例（empty_example 与 normal_example）与默认好件拿自己的收件检查都过
        example_inputs = {
            ("seam_observe", 1): (
                [WorkUnit("p1_p2")],
                {"prev_page_image": "p1.png", "next_page_image": "p2.png"},
            ),
            ("transcribe", 1): ([WorkUnit("p1")], {"full_page": "p1.png", "expected_stamps": []}),
            ("transcribe", 2): (
                [WorkUnit("p1")],
                {"full_page": "p1.png", "expected_stamps": [], "zoom_crop": "p1_crop.png"},
            ),
            ("proofread", 1): (
                [WorkUnit("p1")],
                {"page_images": ["p1.png", "p2.png"], "is_last_page": False},
            ),
            ("proofread", 2): (
                [WorkUnit("p1")],
                {
                    "page_images": ["p1.png", "p2.png"],
                    "is_last_page": False,
                    "draft_segments": [{"segment_id": "U0001", "text": "is allowed"}],
                    "skipped_blocks": [],
                },
            ),
            ("reading_review", 1): (
                [WorkUnit("Q1", payload={"issue": "i1"}), WorkUnit("Q2", payload={"issue": "i2"})],
                {
                    "page_images": ["p1.png"],
                    "is_last_page": True,
                    "draft_segments": [{"segment_id": "U0001", "text": "is allowed"}],
                    "seams": [],
                },
            ),
            ("translate", 1): (
                [WorkUnit("U0001", payload={"source_text": "Plain text"})],
                {},
            ),
            ("copyedit", 1): (
                [WorkUnit("U0001", payload={"source_text": "I do not agree.", "translation": "我同意。"})],
                {},
            ),
            ("translation_review", 1): (
                [
                    WorkUnit("TQ1", payload={"segment_id": "U0001", "issue": "i1"}),
                    WorkUnit("TQ2", payload={"segment_id": "U0002", "issue": "i2"}),
                ],
                {
                    "segments": [
                        {"segment_id": "U0001", "source_text": "s1", "translation": "我同意。"},
                        {"segment_id": "U0002", "source_text": "s2", "translation": "t2"},
                    ]
                },
            ),
        }
        for name in THIN_LINE_PROCESS_NAMES:
            spec = PROCESS_REGISTRY.get(name)
            for step_no in range(1, spec.max_steps + 1):
                step_spec = spec.get_step_spec(step_no)
                assert step_spec is not None
                ex_units, ex_ctx = example_inputs[(name, step_no)]
                self.assertIsNotNone(step_spec.normal_example, f"{name} step {step_no} 缺少 normal_example")
                p_norm = PROCESS_REGISTRY.validate_response(
                    name,
                    json.dumps(step_spec.normal_example, ensure_ascii=False),
                    ex_units,
                    step_no=step_no,
                    step_context=ex_ctx,
                )
                self.assertTrue(
                    p_norm.is_complete_format,
                    f"{name} step {step_no} normal_example 未过收件：{p_norm.format_errors}",
                )
                if step_spec.empty_example is not None:
                    p_empty = PROCESS_REGISTRY.validate_response(
                        name,
                        json.dumps(step_spec.empty_example, ensure_ascii=False),
                        ex_units,
                        step_no=step_no,
                        step_context=ex_ctx,
                    )
                    self.assertTrue(
                        p_empty.is_complete_format,
                        f"{name} step {step_no} empty_example 未过收件：{p_empty.format_errors}",
                    )

        for name in THIN_LINE_PROCESS_NAMES:
            spec = PROCESS_REGISTRY.get(name)
            for step_no in range(1, spec.max_steps + 1):
                units, ctx = sample_inputs[(name, step_no)]
                default_raw = PROCESS_REGISTRY.build_default_good_response(
                    name, units, step_no=step_no, step_context=ctx
                )
                parsed = PROCESS_REGISTRY.validate_response(
                    name, default_raw, units, step_no=step_no, step_context=ctx
                )
                self.assertTrue(
                    parsed.is_complete_format,
                    f"{name} step {step_no} 默认好件未通过收件检查：{parsed.format_errors}",
                )

    def test_round2_item2_review_action_rules_single_source_of_truth(self) -> None:
        """只换掉登记的动作定义（含改动作名、条件必填与互斥二选一），说明里的封闭取值、各动作字段与收件三处同步变化（读页复看、译文复看各考一次）。"""
        # 1. 读页复看：只替换 action_field_rules（“维持”改名“保持”并另必填 probe_rr；“插入”原注条件必填改为 note_probe；“改接续”互斥组改为 seam_alt_a vs seam_alt_b+seam_alt_c）
        orig_rr = PROCESS_REGISTRY.get("reading_review")
        orig_rr_step = orig_rr.get_step_spec(1)
        assert orig_rr_step is not None
        new_rr_rules = []
        for r in orig_rr_step.action_field_rules:
            assert isinstance(r, ActionFieldRule)
            if r.action == "维持":
                new_rr_rules.append(dataclasses.replace(r, action="保持", required_fields=("probe_rr",)))
            elif r.action == "插入":
                new_rr_rules.append(
                    dataclasses.replace(
                        r,
                        conditional_required=(
                            ("insert_role", "原注", ("insert_note_no", "note_probe")),
                            ("insert_role", "图", ("insert_box",)),
                        ),
                    )
                )
            elif r.action == "改接续":
                new_rr_rules.append(
                    dataclasses.replace(
                        r,
                        exclusive_required_groups=(
                            ("seam_alt_a",),
                            ("seam_alt_b", "seam_alt_c"),
                        ),
                    )
                )
            else:
                new_rr_rules.append(r)
        new_rr_step = dataclasses.replace(orig_rr_step, action_field_rules=tuple(new_rr_rules))
        new_rr_spec = dataclasses.replace(orig_rr, step_specs=(new_rr_step,))
        reg_rr = ProcessRegistry()
        reg_rr.register(new_rr_spec)

        # 不手清 optional_entry_fields，ProcessSpec 应自动同步新字段
        self.assertIn("probe_rr", new_rr_spec.optional_entry_fields)
        rr_instr = reg_rr.build_format_instructions("reading_review", step_no=1)
        rr_enum_line = next(line for line in rr_instr.splitlines() if line.startswith("封闭取值："))
        rr_act_line = next(line for line in rr_instr.splitlines() if line.startswith("各动作字段："))
        self.assertIn("保持", rr_enum_line)
        self.assertNotIn("维持", rr_enum_line)
        self.assertIn("保持", rr_act_line)
        self.assertNotIn("维持", rr_act_line)
        self.assertIn("probe_rr", rr_instr)
        self.assertIn("note_probe", rr_instr)
        self.assertIn("seam_alt_a", rr_instr)
        self.assertIn("seam_alt_b", rr_instr)
        rr_ctx = {
            "page_images": ["p1.png"],
            "is_last_page": True,
            "draft_segments": [{"segment_id": "U1", "text": "abc"}],
            "seams": [],
        }
        # 1a) 旧动作名“维持”被拒；新动作名“保持”没填 probe_rr 被拒，填了通过
        rr_old_act = reg_rr.validate_response(
            "reading_review",
            json.dumps({"decisions": [{"doubt_ids": ["Q1"], "action": "维持", "probe_rr": "yes"}]}, ensure_ascii=False),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertFalse(rr_old_act.is_complete_format, "动作改名后旧名“维持”应被拒")
        rr_missing = reg_rr.validate_response(
            "reading_review",
            json.dumps({"decisions": [{"doubt_ids": ["Q1"], "action": "保持"}]}, ensure_ascii=False),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertFalse(rr_missing.is_complete_format, "替换动作定义后，缺少 probe_rr 应判坏件")
        rr_ok = reg_rr.validate_response(
            "reading_review",
            json.dumps({"decisions": [{"doubt_ids": ["Q1"], "action": "保持", "probe_rr": "yes"}]}, ensure_ascii=False),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertTrue(rr_ok.is_complete_format, f"替换动作定义后，填上 probe_rr 应通过：{rr_ok.format_errors}")

        # 1b) 插入原注：条件必填 note_probe 缺则拒、补则过
        rr_ins_miss = reg_rr.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "插入",
                            "insert_after_unit_id": "U1",
                            "insert_page": "本页",
                            "insert_role": "原注",
                            "insert_text": "note text",
                            "insert_belongs_to": [],
                            "insert_note_no": "1",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertFalse(rr_ins_miss.is_complete_format)
        rr_ins_ok = reg_rr.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "插入",
                            "insert_after_unit_id": "U1",
                            "insert_page": "本页",
                            "insert_role": "原注",
                            "insert_text": "note text",
                            "insert_belongs_to": [],
                            "insert_note_no": "1",
                            "note_probe": "p",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertTrue(rr_ins_ok.is_complete_format, f"补上 note_probe 应通过：{rr_ins_ok.format_errors}")

        # 1c) 改接续：互斥组改为 seam_alt_a vs seam_alt_b+seam_alt_c
        rr_seam_ok = reg_rr.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "改接续",
                            "new_join_mode": "不接",
                            "seam_alt_a": "x",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertTrue(rr_seam_ok.is_complete_format, f"改接续新互斥组单选应通过：{rr_seam_ok.format_errors}")
        rr_seam_both = reg_rr.validate_response(
            "reading_review",
            json.dumps(
                {
                    "decisions": [
                        {
                            "doubt_ids": ["Q1"],
                            "action": "改接续",
                            "new_join_mode": "不接",
                            "seam_alt_a": "x",
                            "seam_alt_b": "y",
                            "seam_alt_c": "z",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [WorkUnit("Q1", payload={"issue": "i1"})],
            step_context=rr_ctx,
        )
        self.assertFalse(rr_seam_both.is_complete_format, "改接续新互斥组两头都填应被拒")

        # 2. 译文复看：只替换 action_field_rules（“维持”改名“保持”并另必填 probe_tr；“整段重译”另可选 extra_opt）
        orig_tr = PROCESS_REGISTRY.get("translation_review")
        orig_tr_step = orig_tr.get_step_spec(1)
        assert orig_tr_step is not None
        new_tr_rules = []
        for r in orig_tr_step.action_field_rules:
            assert isinstance(r, ActionFieldRule)
            if r.action == "维持":
                new_tr_rules.append(dataclasses.replace(r, action="保持", required_fields=("probe_tr",)))
            elif r.action == "整段重译":
                new_tr_rules.append(dataclasses.replace(r, optional_fields=("extra_opt",)))
            else:
                new_tr_rules.append(r)
        new_tr_step = dataclasses.replace(orig_tr_step, action_field_rules=tuple(new_tr_rules))
        new_tr_spec = dataclasses.replace(orig_tr, step_specs=(new_tr_step,))
        reg_tr = ProcessRegistry()
        reg_tr.register(new_tr_spec)

        self.assertIn("probe_tr", new_tr_spec.optional_entry_fields)
        self.assertIn("extra_opt", new_tr_spec.optional_entry_fields)
        tr_instr = reg_tr.build_format_instructions("translation_review", step_no=1)
        tr_enum_line = next(line for line in tr_instr.splitlines() if line.startswith("封闭取值："))
        tr_act_line = next(line for line in tr_instr.splitlines() if line.startswith("各动作字段："))
        self.assertIn("保持", tr_enum_line)
        self.assertNotIn("维持", tr_enum_line)
        self.assertIn("保持", tr_act_line)
        self.assertNotIn("维持", tr_act_line)
        self.assertIn("probe_tr", tr_instr)
        self.assertIn("extra_opt", tr_instr)
        tr_ctx = {"segments": [{"segment_id": "U1", "source_text": "s1", "translation": "t1"}]}
        tr_old_act = reg_tr.validate_response(
            "translation_review",
            json.dumps({"decisions": [{"doubt_ids": ["TQ1"], "action": "维持", "probe_tr": "yes"}]}, ensure_ascii=False),
            [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
            step_context=tr_ctx,
        )
        self.assertFalse(tr_old_act.is_complete_format, "动作改名后旧名“维持”应被拒")
        tr_missing = reg_tr.validate_response(
            "translation_review",
            json.dumps({"decisions": [{"doubt_ids": ["TQ1"], "action": "保持"}]}, ensure_ascii=False),
            [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
            step_context=tr_ctx,
        )
        self.assertFalse(tr_missing.is_complete_format, "替换动作定义后，缺少 probe_tr 应判坏件")
        tr_ok = reg_tr.validate_response(
            "translation_review",
            json.dumps({"decisions": [{"doubt_ids": ["TQ1"], "action": "保持", "probe_tr": "yes"}]}, ensure_ascii=False),
            [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
            step_context=tr_ctx,
        )
        self.assertTrue(tr_ok.is_complete_format, f"替换动作定义后，填上 probe_tr 应通过：{tr_ok.format_errors}")
        tr_opt_ok = reg_tr.validate_response(
            "translation_review",
            json.dumps(
                {"decisions": [{"doubt_ids": ["TQ1"], "action": "整段重译", "segment_id": "U1", "extra_opt": "note"}]},
                ensure_ascii=False,
            ),
            [WorkUnit("TQ1", payload={"segment_id": "U1", "issue": "i1"})],
            step_context=tr_ctx,
        )
        self.assertTrue(tr_opt_ok.is_complete_format, f"替换动作定义后，新增可选字段应通过：{tr_opt_ok.format_errors}")

    def test_round2_item3_prompts_and_examples_have_no_ground_truth_answer_words(self) -> None:
        """各道说明和示例里六个字母以上的英文词（除完整登记字段名与工序名外）在五页标准答案里都找不到。"""
        fixture_root = REPO_ROOT / "tests" / "fixtures" / "work_order_c"
        exp = json.loads((fixture_root / "expectations" / "reading_expectations.json").read_text(encoding="utf-8"))

        # 收集五页标准答案中的所有英文词（长度 >= 6，小写）
        five_page_gt_words: set[str] = set()
        for page_exp in exp["pages_expected"]:
            gt_doc = json.loads((fixture_root / page_exp["ground_truth_file"]).read_text(encoding="utf-8"))
            gt_page = next(p for p in gt_doc["pages"] if p["page_id"] == page_exp["ground_truth_page_id"])
            for blk in gt_page["blocks"]:
                for w in re.findall(r"[A-Za-z]{6,}", blk["text"]):
                    five_page_gt_words.add(w.lower())

        # 只收集完整登记字段名与完整工序名，绝不按 '_' 拆碎放水
        schema_identifiers: set[str] = set()
        for name in THIN_LINE_PROCESS_NAMES:
            schema_identifiers.add(name.lower())
            spec = PROCESS_REGISTRY.get(name)
            for s in spec.step_specs:
                for fname in (
                    list(s.top_level_fields)
                    + list(s.required_entry_fields)
                    + list(s.optional_entry_fields)
                    + [p for p, _ in s.nested_field_specs]
                    + [k for _, ks in s.nested_field_specs for k in ks]
                    + [f for f, _ in s.enum_constraints]
                ):
                    schema_identifiers.add(fname.lower())

        for name in THIN_LINE_PROCESS_NAMES:
            spec = PROCESS_REGISTRY.get(name)
            for step_no in range(1, spec.max_steps + 1):
                step_spec = spec.get_step_spec(step_no)
                assert step_spec is not None
                blobs = [PROCESS_REGISTRY.build_format_instructions(name, step_no=step_no)]
                if step_spec.normal_example is not None:
                    blobs.append(json.dumps(step_spec.normal_example, ensure_ascii=False))
                if step_spec.empty_example is not None:
                    blobs.append(json.dumps(step_spec.empty_example, ensure_ascii=False))
                combined = "\n".join(blobs)

                # 仅整词跳过完整匹配的登记字段名/工序名；未命中的普通词提取 [A-Za-z]{6,} 后不做二次拆词放水
                non_schema_words: set[str] = set()
                for token in re.findall(r"[A-Za-z_]+", combined):
                    if token.lower() in schema_identifiers:
                        continue
                    for w in re.findall(r"[A-Za-z]{6,}", token):
                        non_schema_words.add(w.lower())

                leaked = sorted(non_schema_words & five_page_gt_words)
                self.assertEqual(
                    leaked,
                    [],
                    f"工序 {name} 第 {step_no} 步的说明或示例包含五页标准答案里的英文词：{leaked}",
                )


if __name__ == "__main__":
    unittest.main()
