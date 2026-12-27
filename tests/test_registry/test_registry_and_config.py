"""工序登记与一处配置测试。"""

from __future__ import annotations

import unittest

from tests.helpers import SRC_DIR  # noqa: F401
from xinyiju.config import (
    DEFAULT_CONFIG,
    DEFAULT_PAGE_IMAGE_CONFIG,
    FoundationConfig,
    PENDING_TRIAL_FIELDS,
)
from xinyiju.registry import PROCESS_REGISTRY, ProcessSpec, WorkUnit


class TestRegistryAndConfig(unittest.TestCase):
    def test_config_pending_trial_fields_complete_and_validated(self) -> None:
        """一处配置包含全部待试验数并标明待试验。"""
        expected_fields = {
            "scout_first_pages", "scout_more_pages", "default_trial_pages",
            "batch_size", "read_through_chars",
            "batch_look_seconds", "batch_look_most_seconds",
            "context_segments",
            "max_in_flight_orders",
            "uncertain_wait_seconds",
            "not_accepted_wait_seconds",
            "not_accepted_retry_interval_seconds",
            "consecutive_failure_limit",
            "page_image_long_side_px",
            "crop_scale_factor",
            "figure_padding_ratio",
            "review_zoom_overlap",
            "notes_per_order",
            "audit_notes_per_order",
            "lookup_segments",
            "whole_text_chars",
            "zoom_min_side_ratio",
        }
        self.assertEqual(set(PENDING_TRIAL_FIELDS.keys()), expected_fields)
        for field_name, note in PENDING_TRIAL_FIELDS.items():
            self.assertIn("待试验", note)
            self.assertTrue(
                hasattr(DEFAULT_CONFIG, field_name) or hasattr(DEFAULT_PAGE_IMAGE_CONFIG, field_name),
                f"{field_name} 应登记在默认配置里",
            )

        with self.assertRaises(ValueError):
            FoundationConfig(max_in_flight_orders=0)
        with self.assertRaises(ValueError):
            FoundationConfig(consecutive_failure_limit=0)

    def test_three_fake_and_seven_thin_line_processes_registered(self) -> None:
        """登记的工序不多不少：三种基础测试用的假工序，和读页、翻译的七道正式工序。

        另有开译以前的识书、通书、定名，注释导读那几道，和下面列着的别的几道，不许有别的。"""
        expected_names = {
            "itemized",
            "findings",
            "whole",
            "seam_observe",
            "transcribe",
            "proofread",
            "reading_review",
            "translate",
            "trial_translate",
            "copyedit",
            "translation_review",
            "scout",
            "overview",
            "naming",
            "name_merge",
            "read_through",
            "note_plan",
            "note_window",
            "note_write",
            "guide",
            "note_audit",
            "fix_review",
            "ripple_review",
            "fill_translate",
        }
        self.assertEqual(set(PROCESS_REGISTRY.list_names()), expected_names)

        itemized = PROCESS_REGISTRY.get("itemized")
        self.assertTrue(itemized.can_verify_completeness)
        self.assertTrue(itemized.splittable)
        self.assertTrue(itemized.can_split_units([WorkUnit("u1"), WorkUnit("u2")]))
        self.assertFalse(itemized.can_split_units([WorkUnit("u1")]))

        findings = PROCESS_REGISTRY.get("findings")
        self.assertFalse(findings.can_verify_completeness)
        self.assertTrue(findings.splittable)
        self.assertTrue(findings.can_split_units([WorkUnit("u1"), WorkUnit("u2")]))
        self.assertFalse(findings.can_split_units([WorkUnit("u1")]))

        whole = PROCESS_REGISTRY.get("whole")
        self.assertFalse(whole.can_verify_completeness)
        self.assertFalse(whole.splittable)
        self.assertFalse(whole.can_split_units([WorkUnit("p1"), WorkUnit("p2")]))

    def test_tolerant_wrapper_and_strict_fields(self) -> None:
        """宽容外包装，不猜近义字段名，不把交谈当成果。"""
        units = [WorkUnit("s1"), WorkUnit("s2")]
        valid_json = PROCESS_REGISTRY.build_valid_response_json(
            "itemized",
            items=[
                {"id": "s1", "content": "译文一"},
                {"id": "s2", "content": "译文二"},
            ],
        )
        # 多余空行、前后礼貌语与多层代码围栏应当宽容收下
        wrapped = f"\n\n好的，下面是结果：\n```markdown\n```json\n{valid_json}\n```\n```\n"
        parsed = PROCESS_REGISTRY.validate_response("itemized", wrapped, units)
        self.assertTrue(parsed.is_complete_format)
        self.assertEqual(set(parsed.valid_items.keys()), {"s1", "s2"})

        # 把规定字段改成近义词或中文键名：绝不猜测
        wrong_field = '{"kind":"itemized","items":[{"id":"s1","text":"译文一"},{"id":"s2","译文":"译文二"}]}'
        parsed_wrong = PROCESS_REGISTRY.validate_response("itemized", wrong_field, units)
        self.assertFalse(parsed_wrong.is_complete_format)
        self.assertEqual(parsed_wrong.valid_items, {})
        self.assertEqual(parsed_wrong.missing_unit_ids, ["s1", "s2"])

        # 开头合格、后半段改成交谈道歉：已闭合项可提取，整体判不完整
        chatter = (
            '{"kind":"itemized","items":[{"id":"s1","content":"译文一"}, '
            '抱歉，第二段太难了我先解释一下为什么没写下去。'
        )
        parsed_chatter = PROCESS_REGISTRY.validate_response("itemized", chatter, units)
        self.assertFalse(parsed_chatter.is_complete_format)
        self.assertEqual(list(parsed_chatter.valid_items.keys()), ["s1"])
        self.assertEqual(parsed_chatter.missing_unit_ids, ["s2"])

    def test_itemized_out_of_scope_duplicate_conflict_and_markers(self) -> None:
        """按身份核对，防串件、防冲突、核对显式记号。"""
        units = [
            WorkUnit("s1", required_markers={"[1]": 1}),
            WorkUnit("s2"),
            WorkUnit("s3"),
        ]
        # 漏 s2，同时重复 s1（且 s1 两份不同），混入上一批 s0，s3 交空白
        bad_payload = (
            '{"kind":"itemized","items":['
            '{"id":"s1","content":"甲[1]"},'
            '{"id":"s1","content":"乙[1]"},'
            '{"id":"s0","content":"串件"},'
            '{"id":"s3","content":"   "}'
            ']}'
        )
        parsed = PROCESS_REGISTRY.validate_response("itemized", bad_payload, units)
        self.assertFalse(parsed.is_complete_format)
        self.assertEqual(parsed.valid_items, {})
        self.assertEqual(parsed.out_of_scope_ids, ["s0"])
        self.assertEqual(parsed.conflicting_ids, ["s1"])
        self.assertEqual(parsed.missing_unit_ids, ["s1", "s2", "s3"])

        # s1 漏掉原注号 [1]：该项不收下，其余合格项照收
        missing_marker = (
            '{"kind":"itemized","items":['
            '{"id":"s1","content":"丢了注号"},'
            '{"id":"s2","content":"第二段"},'
            '{"id":"s3","content":"第三段"}'
            ']}'
        )
        parsed_m = PROCESS_REGISTRY.validate_response("itemized", missing_marker, units)
        self.assertFalse(parsed_m.is_complete_format)
        self.assertEqual(set(parsed_m.valid_items.keys()), {"s2", "s3"})
        self.assertEqual(parsed_m.missing_unit_ids, ["s1"])

    def test_findings_empty_vs_no_response_and_partial_salvage(self) -> None:
        """正常空疑问清单与空回件严格区分；截断时保留合格疑问。"""
        units = [WorkUnit("s1"), WorkUnit("s2")]
        empty_ok = PROCESS_REGISTRY.build_valid_response_json("findings", findings=[])
        parsed_ok = PROCESS_REGISTRY.validate_response("findings", empty_ok, units)
        self.assertTrue(parsed_ok.is_complete_format)
        self.assertEqual(parsed_ok.findings, [])

        parsed_blank = PROCESS_REGISTRY.validate_response("findings", "   ", units)
        self.assertFalse(parsed_blank.is_complete_format)

        truncated_findings = (
            '{"kind":"findings","findings":['
            '{"target_id":"s1","issue":"疑问一"},'
            '{"target_id":"s2","issue":"写到一半被截'
        )
        parsed_trunc = PROCESS_REGISTRY.validate_response(
            "findings", truncated_findings, units, truncated=True
        )
        self.assertFalse(parsed_trunc.is_complete_format)
        self.assertEqual(parsed_trunc.findings, [{"target_id": "s1", "issue": "疑问一"}])

    def test_register_new_process_for_thin_line_extension(self) -> None:
        """新增带自定义字段名和可选字段的新工序只需登记，不改校验器且保留可选字段。"""
        cloned = PROCESS_REGISTRY.clone()
        cloned.register(
            ProcessSpec(
                name="thin_line_translate_with_names",
                display_name="演示翻译（带新名字）",
                response_kind="itemized",
                can_verify_completeness=True,
                splittable=True,
                top_level_fields=("kind", "items"),
                envelope_field="items",
                required_entry_fields=("seg_id", "zh_text"),
                optional_entry_fields=("new_names",),
                id_field="seg_id",
                content_field="zh_text",
            )
        )
        entry = cloned.build_entry(
            "thin_line_translate_with_names",
            unit_id="seg-1",
            text="这是译文",
            extras={"new_names": ["伊万诺夫"]},
        )
        payload = cloned.build_valid_response_json(
            "thin_line_translate_with_names",
            items=[entry],
        )
        # 同时验证以 { 开头并附简短尾语时宽容剥离
        parsed = cloned.validate_response(
            "thin_line_translate_with_names",
            payload + " 以上为结果",
            [WorkUnit("seg-1")],
        )
        self.assertTrue(parsed.is_complete_format)
        self.assertEqual(parsed.valid_items["seg-1"]["zh_text"], "这是译文")
        self.assertEqual(parsed.valid_items["seg-1"]["new_names"], ["伊万诺夫"])

    def test_custom_kind_and_optional_list_schema_and_handwritten_bad_samples_from_registry(self) -> None:
        """顶层 kind 字段、嵌套可选列表键名及假模型手写坏件样本全部取自登记处。"""
        from xinyiju.connector import HandwrittenSamples

        cloned = PROCESS_REGISTRY.clone()
        cloned.register(
            ProcessSpec(
                name="custom_whole_links",
                display_name="自定义整件与关系字段",
                response_kind="whole",
                can_verify_completeness=False,
                splittable=False,
                top_level_fields=("doc_type", "page_key", "body_text"),
                envelope_field="body_text",
                required_entry_fields=("page_key", "body_text"),
                optional_entry_fields=("links",),
                kind_field="doc_type",
                id_field="page_key",
                content_field="body_text",
                optional_list_item_fields=(("links", ("src", "dst", "edge")),),
            )
        )
        good_json = cloned.build_valid_response_json(
            "custom_whole_links",
            target_id="p1",
            content="整页文本",
            relations=[{"src": "p1", "dst": "p2", "edge": "next"}],
        )
        parsed_ok = cloned.validate_response("custom_whole_links", good_json, [WorkUnit("p1")])
        self.assertTrue(parsed_ok.is_complete_format)
        self.assertEqual(parsed_ok.valid_items["p1"]["links"][0]["edge"], "next")

        bad_links_json = cloned.build_valid_response_json(
            "custom_whole_links",
            target_id="p1",
            content="整页文本",
            relations=[{"src": "p1", "missing_dst": "p2"}],
        )
        parsed_bad = cloned.validate_response("custom_whole_links", bad_links_json, [WorkUnit("p1")])
        self.assertFalse(parsed_bad.is_complete_format)
        self.assertTrue(any("links[0]" in e and "src/dst/edge" in e for e in parsed_bad.format_errors))

        # 手写坏件样本传入自定义登记处时也使用登记处的字段名
        cloned.register(
            ProcessSpec(
                name="custom_itemized",
                display_name="自定义逐项交",
                response_kind="itemized",
                can_verify_completeness=True,
                splittable=True,
                top_level_fields=("msg_kind", "records"),
                envelope_field="records",
                required_entry_fields=("uid", "body"),
                kind_field="msg_kind",
                id_field="uid",
                content_field="body",
            )
        )
        trunc_sample = HandwrittenSamples.itemized_truncated_midway(
            [("u1", "已完成1")],
            "u2",
            process_name="custom_itemized",
            registry=cloned,
        )
        self.assertIn('"msg_kind":"itemized"', trunc_sample)
        self.assertIn('"records":[', trunc_sample)
        self.assertIn('"uid": "u1"', trunc_sample)
        parsed_trunc = cloned.validate_response(
            "custom_itemized", trunc_sample, [WorkUnit("u1"), WorkUnit("u2")], truncated=True
        )
        self.assertFalse(parsed_trunc.is_complete_format)
        self.assertIn("u1", parsed_trunc.valid_items)
        self.assertEqual(parsed_trunc.missing_unit_ids, ["u2"])


if __name__ == "__main__":
    unittest.main()
