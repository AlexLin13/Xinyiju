"""七道工序的登记、五页好件比对、记号核对，和程序不判断内容。"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.dispatch import BookDispatcher
from xinyiju.models import (
    BlockSourceRef,
    BoundaryStatusRecord,
    SeamRecord,
    SegmentRecord,
    UNNUMBERED_GAP_TEXT,
    assign_gap_ids,
    check_translation_markers,
    pair_page_note_refs,
    render_gaps_for_reader,
)
from xinyiju.registry import PROCESS_REGISTRY, THIN_LINE_PROCESS_NAMES, WorkUnit
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "work_order_c"


def _strip_note_marker_brackets(text: str) -> str:
    """将新格式注号 [[注:X]] 还原为旧答案里的 X，用于和只读标准答案逐字比对。"""
    return re.sub(r"\[\[注:([^\[\]]+)\]\]", r"\1", text)


class TestWorkOrderCProcessesAndFixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("woc_proc_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_single_registry_controls_all_seven_processes(self) -> None:
        """七道工序的格式、说明、认得出/认不出、能拆/不能拆、步数、成果种类全在一处登记。"""
        expected_table = {
            # name: (can_verify_completeness, splittable, max_steps, artifact_kind)
            "seam_observe": (False, False, 1, "seam_observe"),
            "transcribe": (False, False, 2, "transcribe"),
            "proofread": (False, False, 2, "proofread_doubts"),
            "reading_review": (True, False, 1, "reading_review"),
            "translate": (True, True, 1, "translation"),
            "copyedit": (False, True, 1, "copyedit_doubts"),
            "translation_review": (True, False, 1, "translation_review"),
        }
        self.assertEqual(set(THIN_LINE_PROCESS_NAMES), set(expected_table.keys()))

        for name, (can_verify, splittable, max_steps, art_kind) in expected_table.items():
            spec = PROCESS_REGISTRY.get(name)
            self.assertEqual(spec.can_verify_completeness, can_verify, name)
            self.assertEqual(spec.splittable, splittable, name)
            self.assertEqual(spec.max_steps, max_steps, name)
            self.assertEqual(spec.artifact_kind, art_kind, name)
            self.assertTrue(spec.artifact_object_id_role, name)
            for step_no in range(1, max_steps + 1):
                instr = PROCESS_REGISTRY.build_format_instructions(name, step_no=step_no)
                self.assertTrue(instr.strip(), f"{name} step {step_no} 说明为空")

        # 核对模型说明里的几处硬要求
        seam_instr = PROCESS_REGISTRY.build_format_instructions("seam_observe")
        self.assertIn("另起一段", seam_instr)
        trans_instr = PROCESS_REGISTRY.build_format_instructions("transcribe", step_no=1)
        self.assertIn("旧拼写", trans_instr)
        self.assertIn("长 s", trans_instr)
        self.assertIn("分开写", trans_instr)
        self.assertIn("图夹在一段话中间", trans_instr)
        for pending_name in ("translate", "copyedit", "translation_review"):
            self.assertIn("待试验", PROCESS_REGISTRY.build_format_instructions(pending_name))

    def test_five_pages_nine_good_fixtures_roundtrip_match_ground_truth_and_expectations(self) -> None:
        """5 页原件校验值正确；9 份读页好件全收下入库，取出后与只读标准答案及手写预期逐块一致。"""
        exp = json.loads(
            (FIXTURE_ROOT / "expectations" / "reading_expectations.json").read_text(encoding="utf-8")
        )
        pdf_path = FIXTURE_ROOT / exp["pdf_original"]["rel_path"]
        self.assertTrue(pdf_path.exists())
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        self.assertEqual(actual_sha, exp["pdf_original"]["sha256"])

        book_dir = self.tmp_root / "five_pages_book"
        store = BookStore.create_book(
            book_dir,
            book_id="five_pages",
            title="五页样书",
            selected_connector_name="fake_main",
            selected_model="fake-m1",
            budget_limit_micros=50_000_000,
        )
        fake_conn = FakeConnector("fake_main")
        disp = BookDispatcher(store, ConnectorRegistry({"fake_main": fake_conn}))
        runner = BookRunner(disp)
        try:
            # 先将 5 页原件原样入库
            orig = store.add_original("thin_5p", "thin_5p.pdf", pdf_path.read_bytes())
            self.assertEqual(orig.sha256, exp["pdf_original"]["sha256"])

            # 1. 第 1 轮：4 份接续观察好件
            for idx, seam_exp in enumerate(exp["seams_expected"], start=1):
                raw_text = (FIXTURE_ROOT / seam_exp["fixture"]).read_text(encoding="utf-8")
                order_id = f"seam_{idx}"
                prev_p, next_p = seam_exp["boundary_id"].split("_", 1)
                disp.create_work_order(
                    order_id=order_id,
                    round_no=1,
                    process_name="seam_observe",
                    units=[WorkUnit(seam_exp["boundary_id"])],
                    max_cost_micros=100_000,
                    step_materials={
                        "step1": {
                            "prev_page_image": f"{prev_p}.png",
                            "next_page_image": f"{next_p}.png",
                        }
                    },
                )
                fake_conn.enqueue(
                    FakeScriptStep(
                        status="ok",
                        raw_text=raw_text,
                        actual_cost_micros=10_000,
                        match_order_id=order_id,
                    )
                )

            # 2. 第 2 轮：5 份照录好件（带上对应半章清单）
            stamps_by_page: dict[str, list[dict[str, str]]] = {f"p{i}": [] for i in range(1, 6)}
            for seam_exp in exp["seams_expected"]:
                for s in seam_exp["expected_seams"]:
                    stamps_by_page[s["prev_page"]].append(
                        {"seam_id": s["seam_id"], "stamp_id": f"{s['seam_id']}_前", "position": "tail"}
                    )
                    stamps_by_page[s["next_page"]].append(
                        {"seam_id": s["seam_id"], "stamp_id": f"{s['seam_id']}_后", "position": "head"}
                    )

            for idx, page_exp in enumerate(exp["pages_expected"], start=1):
                raw_text = (FIXTURE_ROOT / page_exp["fixture"]).read_text(encoding="utf-8")
                order_id = f"transcribe_{idx}"
                disp.create_work_order(
                    order_id=order_id,
                    round_no=2,
                    process_name="transcribe",
                    units=[WorkUnit(page_exp["page_id"])],
                    max_cost_micros=200_000,
                    step_materials={
                        "step1": {
                            "full_page": f"{page_exp['page_id']}.png",
                            "expected_stamps": stamps_by_page[page_exp["page_id"]],
                        }
                    },
                )
                fake_conn.enqueue(
                    FakeScriptStep(
                        status="ok",
                        raw_text=raw_text,
                        actual_cost_micros=20_000,
                        match_order_id=order_id,
                    )
                )

            runner.run_until_idle()
            self.assertEqual(fake_conn.count_received_requests(), 9)

            # 核对 4 份接续观察从库里取出的结果（含两份空列表也存下了办理记录）
            for idx, seam_exp in enumerate(exp["seams_expected"], start=1):
                self.assertEqual(disp.get_work_order(f"seam_{idx}")["status"], "completed")
                art = store.get_adopted_artifact(seam_exp["boundary_id"], artifact_kind="seam_observe")
                self.assertIsNotNone(art)
                assert art is not None
                seams = art.content["seams"]
                self.assertEqual(len(seams), seam_exp["expected_count"])
                for got, want in zip(seams, seam_exp["expected_seams"]):
                    self.assertEqual(got["prev_role"], want["prev_role"])
                    self.assertEqual(got["next_role"], want["next_role"])
                    self.assertEqual(got["join_mode"], want["join_mode"])

            # 核对 5 份照录从库里取出后：旧字段与只读标准答案逐块比，新/改写字段与手写预期比
            for idx, page_exp in enumerate(exp["pages_expected"], start=1):
                self.assertEqual(disp.get_work_order(f"transcribe_{idx}")["status"], "completed")
                art = store.get_adopted_artifact(page_exp["page_id"], artifact_kind="transcribe")
                self.assertIsNotNone(art)
                assert art is not None

                self.assertEqual(art.content["blank"], page_exp["expected_blank"])
                self.assertIsNone(art.content["zoom_request"])
                blocks = art.content["blocks"]
                self.assertEqual(len(blocks), page_exp["expected_block_count"])
                self.assertEqual([b["label"] for b in blocks], page_exp["expected_labels"])

                # 读只读标准答案
                gt_doc = json.loads((FIXTURE_ROOT / page_exp["ground_truth_file"]).read_text(encoding="utf-8"))
                gt_page = next(
                    p for p in gt_doc["pages"] if p["page_id"] == page_exp["ground_truth_page_id"]
                )
                gt_blocks = gt_page["blocks"]
                self.assertEqual(len(blocks), len(gt_blocks))

                marked_texts = page_exp.get("expected_marked_block_texts", {})
                for got_blk, gt_blk in zip(blocks, gt_blocks):
                    self.assertEqual(got_blk["role"], gt_blk["role"])
                    self.assertEqual(got_blk["note_no"], gt_blk["note_no"])
                    lbl = got_blk["label"]
                    # 五页原注记号连记号的整块文字直接全等比对（无注块的直接与标准答案全等）
                    if lbl in marked_texts:
                        self.assertEqual(
                            got_blk["text"],
                            marked_texts[lbl],
                            f"{page_exp['page_id']}/{lbl} 连记号整块文字与手写预期不一致",
                        )
                    else:
                        self.assertEqual(
                            got_blk["text"],
                            gt_blk["text"],
                            f"{page_exp['page_id']}/{lbl} 无注块文字与标准答案不一致",
                        )
                    self.assertEqual(_strip_note_marker_brackets(got_blk["text"]), gt_blk["text"])
                    # 新加与改写字段与手写预期逐项比对
                    exp_stamp = page_exp["expected_stamps"].get(lbl, {"head_stamp": "", "tail_stamp": ""})
                    self.assertEqual(got_blk["head_stamp"], exp_stamp["head_stamp"])
                    self.assertEqual(got_blk["tail_stamp"], exp_stamp["tail_stamp"])
                    self.assertEqual(got_blk["belongs_to"], page_exp["expected_belongs_to"].get(lbl, []))
                    self.assertEqual(got_blk["box"], page_exp["expected_boxes"].get(lbl, None))

                # 原注记号序列亦逐块全量比对
                expected_refs_by_blk: dict[str, list[str]] = {}
                for ref in page_exp["expected_note_refs"]:
                    expected_refs_by_blk.setdefault(ref["block_label"], []).append(ref["raw_ref"])
                self.assertEqual(
                    set(marked_texts.keys()),
                    set(expected_refs_by_blk.keys()),
                    f"{page_exp['page_id']} expected_marked_block_texts 应覆盖全部含原注记号的块",
                )
                for blk in blocks:
                    actual_refs = [m.group(0) for m in re.finditer(r"\[\[注:[^\[\]]+\]\]", blk["text"])]
                    self.assertEqual(
                        actual_refs,
                        expected_refs_by_blk.get(blk["label"], []),
                        f"{page_exp['page_id']}/{blk['label']} 原注记号列表与手写预期不一致",
                    )
        finally:
            disp.close()
            fake_conn.close()
            store.close()

    def test_markers_note_pairing_cross_page_note24_and_gap_reordering(self) -> None:
        """第 3/4 页 * 不串；第 24 条跨页注只算一条；第 20 条两处缺口译文换序仍回到原处；译文增删改记号全拒。"""
        p3 = json.loads((FIXTURE_ROOT / "good" / "transcribe_p3.json").read_text(encoding="utf-8"))
        p4 = json.loads((FIXTURE_ROOT / "good" / "transcribe_p4.json").read_text(encoding="utf-8"))
        exp = json.loads(
            (FIXTURE_ROOT / "expectations" / "reading_expectations.json").read_text(encoding="utf-8")
        )["marker_pairing_expected"]

        # 预置第 3、4 页的块、骑缝落实与原注段号映射（跨页第 24 条注只有一条段号 N_p3_24，p4/b4 为续块）
        all_blocks = []
        for b in p3["blocks"]:
            all_blocks.append({"page_id": "p3", **b})
        for b in p4["blocks"]:
            all_blocks.append({"page_id": "p4", **b})

        note_seg_map = {
            ("p3", "20"): "N_p3_20",
            ("p3", "21"): "N_p3_21",
            ("p3", "22"): "N_p3_22",
            ("p3", "23"): "N_p3_23",
            ("p3", "24"): exp["cross_page_note_24_segment_id"],
            ("p3", "*"): exp["p3_star_note_segment_id"],
            ("p4", "25"): "N_p4_25",
            ("p4", "26"): "N_p4_26",
            ("p4", "*"): exp["p4_star_note_segment_id"],
            ("p4", "†"): "N_p4_dagger",
        }
        res = pair_page_note_refs(
            all_blocks,
            note_seg_map,
            continuation_note_blocks={("p4", "b4")},
        )
        self.assertEqual(res.unmatched_refs, [])
        self.assertEqual(res.unmatched_notes, [])

        # 第 3 页的 * 配到 N_p3_star，第 4 页跨页第 24 条后半截里的 * 配到 N_p4_star，绝不串
        self.assertIn(f"[[注:{exp['p3_star_note_segment_id']}]]", res.rewritten_blocks[("p3", "b6")])
        self.assertIn(f"[[注:{exp['p4_star_note_segment_id']}]]", res.rewritten_blocks[("p4", "b4")])
        self.assertNotIn(f"[[注:{exp['p3_star_note_segment_id']}]]", res.rewritten_blocks[("p4", "b4")])
        self.assertIn("[[注:N_p4_dagger]]", res.rewritten_blocks[("p4", "b5")])

        # 若故意缺一个原注映射，应报起疑，程序不自己改原文
        res_unmatched = pair_page_note_refs(
            [{"page_id": "p3", "label": "b3", "role": "正文", "text": "test[[注:99]]", "note_no": ""}],
            {("p3", "88"): "N_p3_88"},
        )
        self.assertEqual(len(res_unmatched.unmatched_refs), 1)
        self.assertEqual(len(res_unmatched.unmatched_notes), 1)
        self.assertEqual(res_unmatched.rewritten_blocks[("p3", "b3")], "test[[注:99]]")

        # 第 3 页第 20 条原注（b5）里的两处缺口编号，译文调换次序后仍各自回到原处
        note20_raw = next(b["text"] for b in p3["blocks"] if b["label"] == "b5")
        numbered_text, gap_recs, next_idx = assign_gap_ids(
            note20_raw, page_id="p3", transcribe_version_id=1, block_label="b5", start_index=1
        )
        self.assertEqual(len(gap_recs), exp["note_20_gap_count"])
        self.assertEqual([g.gap_id for g in gap_recs], exp["note_20_expected_gap_ids"])
        self.assertEqual(next_idx, 3)
        self.assertNotIn(UNNUMBERED_GAP_TEXT, numbered_text)

        # 译文将 G0002 排在 G0001 之前：翻译收件应照收，渲染给读者时换回文字且按顺序各自回到原处
        swapped_zh = "译文先提第二处[[缺:G0002]]，再提第一处[[缺:G0001]]。"
        self.assertTrue(check_translation_markers(numbered_text, swapped_zh).ok)
        gap_index = {g.gap_id: g for g in gap_recs}
        reader_text, resolved = render_gaps_for_reader(swapped_zh, gap_index)
        self.assertEqual(reader_text, f"译文先提第二处{UNNUMBERED_GAP_TEXT}，再提第一处{UNNUMBERED_GAP_TEXT}。")
        self.assertEqual([r.gap_id for r in resolved], ["G0002", "G0001"])
        self.assertTrue(all(r.page_id == "p3" and r.block_label == "b5" for r in resolved))

        # 翻译记号负向：少、多、改号、原文零记号凭空添、缺口补字、未编号缺口 -> 全拒
        src = "正文[[注:N_p3_20]]与[[缺:G0001]]"
        self.assertFalse(check_translation_markers(src, "少了原注与[[缺:G0001]]").ok)
        self.assertFalse(check_translation_markers(src, "多了[[注:N_p3_20]][[注:N_p3_20]]与[[缺:G0001]]").ok)
        self.assertFalse(check_translation_markers(src, "改号[[注:N_p3_99]]与[[缺:G0001]]").ok)
        self.assertFalse(check_translation_markers(src, "缺口补字[[注:N_p3_20]]与补出的字").ok)
        self.assertFalse(check_translation_markers(src, "换缺口号[[注:N_p3_20]]与[[缺:G9999]]").ok)
        self.assertFalse(
            check_translation_markers(src, f"未编号[[注:N_p3_20]]与{UNNUMBERED_GAP_TEXT}").ok
        )
        # 原文零记号，译文凭空添了一个原注或一个缺口 -> 必拒
        self.assertFalse(check_translation_markers("纯正文无记号", "译文凭空添[[注:N_p3_20]]").ok)
        self.assertFalse(check_translation_markers("纯正文无记号", "译文凭空添[[缺:G0001]]").ok)
        self.assertFalse(
            check_translation_markers("纯正文无记号", f"译文凭空添{UNNUMBERED_GAP_TEXT}").ok
        )

        # 验证数据结构：骑缝与页界区分“还没看”与“看过无接续”；段来源指认到页+版本+label
        b_unobs = BoundaryStatusRecord("p2_p3", "p2", "p3", state="unobserved")
        b_none = BoundaryStatusRecord("p2_p3", "p2", "p3", state="observed_no_seams")
        self.assertNotEqual(b_unobs.state, b_none.state)
        ref = BlockSourceRef(page_id="p3", transcribe_version_id=2, label="b9")
        seg = SegmentRecord(
            segment_id="N_p3_24",
            role="原注",
            text="...",
            order_index=5,
            source_blocks=(ref, BlockSourceRef(page_id="p4", transcribe_version_id=1, label="b4")),
            note_no="24",
        )
        self.assertEqual(seg.to_dict()["source_blocks"][0]["transcribe_version_id"], 2)
        seam = SeamRecord(
            seam_id="S003",
            boundary_id="p3_p4",
            prev_page_id="p3",
            next_page_id="p4",
            prev_pos="页底原注",
            prev_role="原注",
            prev_tail="Jerom,",
            next_pos="页顶原注",
            next_role="原注",
            next_head="Le Clerc",
            join_mode="加一个空格接",
            prev_block_ref=ref,
        )
        self.assertEqual(seam.to_dict()["seam_id"], "S003")

    def test_content_errors_with_valid_format_are_accepted_not_blocked(self) -> None:
        """手续全对、内容错（漏一条原注、接续判错、否定说反、对校引文查不着）程序一律照收。"""
        # 1. 接续观察判错接法/错文字（如 Calnet 或本该不接却判接）-> 照收
        wrong_seam = json.dumps(
            {
                "seams": [
                    {
                        "prev_pos": "页底正文",
                        "prev_role": "正文",
                        "prev_tail": "unrelated end.",
                        "next_pos": "页顶正文",
                        "next_role": "正文",
                        "next_head": "New chapter.",
                        "join_mode": "去掉连字符直接接",
                    }
                ]
            },
            ensure_ascii=False,
        )
        p_seam = PROCESS_REGISTRY.validate_response("seam_observe", wrong_seam, [WorkUnit("p2_p3")])
        self.assertTrue(p_seam.is_complete_format)

        # 2. 照录漏抄一条原注（少一个块但手续全对）-> 照收
        p3 = json.loads((FIXTURE_ROOT / "good" / "transcribe_p3.json").read_text(encoding="utf-8"))
        p3_missing_note = {
            **p3,
            "blocks": [b for b in p3["blocks"] if b["label"] != "b10"],
        }
        p_tr = PROCESS_REGISTRY.validate_response(
            "transcribe",
            json.dumps(p3_missing_note, ensure_ascii=False),
            [WorkUnit("p3")],
            step_context={
                "full_page": "p3.png",
                "expected_stamps": [
                    {"seam_id": "S002", "stamp_id": "S002_前", "position": "tail"},
                    {"seam_id": "S003", "stamp_id": "S003_前", "position": "tail"},
                ],
            },
        )
        self.assertTrue(p_tr.is_complete_format)

        # 3. 翻译否定说反（手续和记号全对，意思完全相反：I do not agree. -> 我同意。）-> 照收
        flipped_zh = json.dumps(
            {
                "segments": [
                    {
                        "segment_id": "U0001",
                        "translation": "我同意。",
                        "new_names": [],
                    }
                ]
            },
            ensure_ascii=False,
        )
        p_zh = PROCESS_REGISTRY.validate_response(
            "translate",
            flipped_zh,
            [WorkUnit("U0001", payload={"source_text": "I do not agree."})],
        )
        self.assertTrue(p_zh.is_complete_format)

        # 4. 对校引文在底本里找不到 -> 照收不当坏件
        unfound_quote = json.dumps(
            {
                "doubts": [
                    {
                        "segment_id": "U0001",
                        "quote": "这段话在底本里其实根本找不到",
                        "position": "这段之内",
                        "issue": "疑有抄错",
                        "evidence": "原页第 3 行",
                    }
                ]
            },
            ensure_ascii=False,
        )
        p_pr = PROCESS_REGISTRY.validate_response(
            "proofread",
            unfound_quote,
            [WorkUnit("p1")],
            step_no=2,
            step_context={
                "page_images": ["p1.png", "p2.png"],
                "is_last_page": False,
                "draft_segments": [{"segment_id": "U0001", "text": "Actual text"}],
                "skipped_blocks": [],
            },
        )
        self.assertTrue(p_pr.is_complete_format)
        self.assertEqual(len(p_pr.findings), 1)

    def test_planted_typo_and_downstream_good_samples_validate(self) -> None:
        """埋错照录、两页对校疑问、读页复看合交改字、翻译/校对/译文复看小样全部合规。"""
        p2_typo = (FIXTURE_ROOT / "good" / "transcribe_p2_planted_typo.json").read_text(encoding="utf-8")
        r_typo = PROCESS_REGISTRY.validate_response(
            "transcribe",
            p2_typo,
            [WorkUnit("p2")],
            step_context={
                "full_page": "p2.png",
                "expected_stamps": [
                    {"seam_id": "S001", "stamp_id": "S001_后", "position": "head"}
                ],
            },
        )
        self.assertTrue(r_typo.is_complete_format)

        for fname, page_id in (
            ("proofread_p1_typo_doubt.json", "p1"),
            ("proofread_p2_typo_doubt.json", "p2"),
        ):
            raw = (FIXTURE_ROOT / "good" / fname).read_text(encoding="utf-8")
            r = PROCESS_REGISTRY.validate_response(
                "proofread",
                raw,
                [WorkUnit(page_id)],
                step_no=2,
                step_context={
                    "page_images": [f"{page_id}.png", "next.png"],
                    "is_last_page": False,
                    "draft_segments": [
                        {"segment_id": "U0001", "text": "t1"},
                        {"segment_id": "U0002", "text": "t2"},
                        {"segment_id": "U0003", "text": "like a good Mussulman and fatelist"},
                    ],
                    "skipped_blocks": [],
                },
            )
            self.assertTrue(r.is_complete_format, fname)
            self.assertEqual(r.findings[0]["segment_id"], "U0003")

        rr = (FIXTURE_ROOT / "good" / "reading_review_fix_typo.json").read_text(encoding="utf-8")
        r_rr = PROCESS_REGISTRY.validate_response(
            "reading_review",
            rr,
            [WorkUnit("Q1", payload={"issue": "i1"}), WorkUnit("Q2", payload={"issue": "i2"})],
            step_context={
                "page_images": ["p1.png", "p2.png"],
                "is_last_page": False,
                "draft_segments": [{"segment_id": "U0003", "text": "like a good Mussulman and fatelist"}],
                "seams": [],
            },
        )
        self.assertTrue(r_rr.is_complete_format)
        self.assertEqual(len(r_rr.decision_records), 1)
        self.assertEqual(set(r_rr.covered_unit_ids), {"Q1", "Q2"})

        tr_raw = (FIXTURE_ROOT / "good" / "translate_sample.json").read_text(encoding="utf-8")
        r_tr = PROCESS_REGISTRY.validate_response(
            "translate",
            tr_raw,
            [
                WorkUnit("U0001", payload={"source_text": "Source [[注:N_p3_20]]"}),
                WorkUnit("U0002", payload={"source_text": "Source [[缺:G0001]] and [[缺:G0002]]"}),
            ],
        )
        self.assertTrue(r_tr.is_complete_format)

        ce_raw = (FIXTURE_ROOT / "good" / "copyedit_sample.json").read_text(encoding="utf-8")
        r_ce = PROCESS_REGISTRY.validate_response(
            "copyedit",
            ce_raw,
            [
                WorkUnit("U0001", payload={"source_text": "s1", "translation": "重演自己曾做过的事"}),
                WorkUnit("U0002", payload={"source_text": "s2", "translation": "t2"}),
            ],
        )
        self.assertTrue(r_ce.is_complete_format)
        self.assertEqual(len(r_ce.findings), 2)

        ce_empty = (FIXTURE_ROOT / "good" / "copyedit_empty_sample.json").read_text(encoding="utf-8")
        self.assertTrue(
            PROCESS_REGISTRY.validate_response(
                "copyedit",
                ce_empty,
                [WorkUnit("U0001", payload={"source_text": "s1", "translation": "t1"})],
            ).is_complete_format
        )

        trv_raw = (FIXTURE_ROOT / "good" / "translation_review_sample.json").read_text(encoding="utf-8")
        r_trv = PROCESS_REGISTRY.validate_response(
            "translation_review",
            trv_raw,
            [
                WorkUnit("TQ1", payload={"segment_id": "U0001", "issue": "i1"}),
                WorkUnit("TQ2", payload={"segment_id": "U0001", "issue": "i2"}),
                WorkUnit("TQ3", payload={"segment_id": "U0002", "issue": "i3"}),
                WorkUnit("TQ4", payload={"segment_id": "U0001", "issue": "i4"}),
                WorkUnit("TQ5", payload={"segment_id": "U0002", "issue": "i5"}),
            ],
            step_context={
                "segments": [
                    {"segment_id": "U0001", "source_text": "s1", "translation": "重演自己曾做过的事"},
                    {"segment_id": "U0002", "source_text": "s2", "translation": "t2"},
                ]
            },
        )
        self.assertTrue(r_trv.is_complete_format)
        self.assertEqual(len(r_trv.decision_records), 4)


if __name__ == "__main__":
    unittest.main()
