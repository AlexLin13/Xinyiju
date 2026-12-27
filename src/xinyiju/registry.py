"""一处管：工序登记、交件格式定义、模型格式说明生成与纯形式收件检查。

几条不能破的规矩：
1. 每种工序只在 PROCESS_REGISTRY 这一处写明：交件格式、字段名、认得出还是认不出、能不能拆。
2. 给模型的说明、收件形式检查、假模型生成合法回件都从这一处取，不在别处硬编码字段名。
3. 收件检查只做格式语法、规定字段名、类型非空、派工身份集合与显式声明记号的机械核对，
   严禁包含任何判断原文意思、语义对错、数字/否定词/译文长度的逻辑。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from .models import (
    GAP_MARKER_RE,
    MALFORMED_MARKER_RE,
    VALID_BOUNDARY_STATES,
    GapRecord,
    check_reading_review_insert_note_markers,
    check_reading_review_replacement_note_markers,
    check_replacement_gap_markers,
    check_translation_markers,
    extract_note_and_gap_markers,
    find_malformed_note_markers,
    find_numbered_or_malformed_gap_markers,
)
from .segment_body import SEAM_JOIN_MODES, SegmentBody


# --- 七道工序共用封闭枚举（全仓仅此一处定义） ---
BLOCK_ROLES: tuple[str, ...] = ("正文", "标题", "原注", "表", "图", "略过")
JOIN_MODES: tuple[str, ...] = SEAM_JOIN_MODES
REVIEW_JOIN_MODES: tuple[str, ...] = (*SEAM_JOIN_MODES, "不接")
PROOFREAD_POSITIONS: tuple[str, ...] = ("这段之内", "这段之后")
READING_REVIEW_ACTIONS: tuple[str, ...] = ("维持", "仍拿不准", "改字", "插入", "改归属", "改接续")
TRANSLATION_REVIEW_ACTIONS: tuple[str, ...] = ("维持", "改字", "整段重译", "仍拿不准")
PROOFREAD_START_MARKER = "__START__"

# 发给照录的每枚半章写明的几样；前三样以外是接续观察看到的本页这一头，旧单子上没有
STAMP_FIELDS: tuple[str, ...] = ("seam_id", "stamp_id", "position", "role", "pos", "words", "join_mode")

# 底本是程序装订过的样子，里面几种写法原书上印的不是这样；凡是给模型看底本的工序都带这几句
DRAFT_WORDS = (
    "底本（draft_segments）怎么看：每一项是装订好的一段，segment_id 是程序编的段号，pages 是它印在哪几页，跨页的已经接成一段，"
    "页界不再标出；note_no 是原注印的注号；belongs_to 是它管着或附着的段。"
    "文字里的 [[注:U0011]] 是一个注号，指到段号 U0011 的那条原注，原书上印的是那条原注的 note_no；"
    "[[缺:…]] 和“【此处识别不清晰】”是还认不出的字。这些都是程序的写法，不是抄错。\n"
    "pages 里有这次没给你看的页的，印在那几页的字你看不到是正常的，不是没有依据。\n"
    "skipped_blocks 是抄出来却没有放进底本的内容。放在那里的不会翻译，读者也看不到，所以只该有页眉、页码这类每页照例印的东西；"
    "里面要是有旁注、注文、正文、图下说明，就是漏掉了，不能算保留了。只有 note 的那几条是程序的说明。"
)

# 七道正式工序名称元组（全仓仅此一处）
THIN_LINE_PROCESS_NAMES: tuple[str, ...] = (
    "seam_observe",
    "transcribe",
    "proofread",
    "reading_review",
    "translate",
    "copyedit",
    "translation_review",
)


# --- 读页：插入落页的封闭取值、书的型号名目、程序成果种类登记 ---

INSERT_PAGE_CHOICES: tuple[str, ...] = ("本页", "后一页")
READING_REVIEW_SECOND_MODEL_KEY = "reading_review_second"

# --- 翻译和出网页：整段重译的两样材料、程序成果的封闭取值 ---

RETRANSLATION_FIELDS: tuple[str, ...] = ("previous_translation", "retranslate_doubts")
RETRANSLATE_DOUBT_FIELDS: tuple[str, ...] = ("doubt_id", "quote", "issue")
# 只给程序核对“同一段、同一稿”用的版本号，存在 check_data 里，绝不外发
RETRANSLATION_CHECK_FIELDS: tuple[str, ...] = ("previous_version_id", "retranslate_decision_version_ids")
RETRANSLATION_NOTE_FIELD = "retranslation_note"
RETRANSLATION_NOTE = "这是上一稿和它的问题，请重新译整段"

FIGURE_MODES: tuple[str, ...] = ("裁图", "整页")
WEB_VERSION_STATES: tuple[str, ...] = ("准备发布", "已发布", "作废")
WEB_SEGMENT_STATES: tuple[str, ...] = ("译成", "没校完", "没译成", "无文字", "不译")
WEB_SEGMENT_STATES_WITHOUT_TRANSLATION: tuple[str, ...] = ("没译成", "无文字", "不译")
WEB_ENTRY_FILE = "index.html"
# Windows 会把这些名字当设备，写进去的内容留不下
_DEVICE_NAMES = frozenset(("con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(1, 10))))

# 前后文和复看段外发时只许这几样，版本依据不许夹带
SEGMENT_MATERIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "prev_context": ("segment_id", "source_text"),
    "next_context": ("segment_id", "source_text"),
    "segments": ("segment_id", "source_text", "translation"),
}

# 译名表和文风：翻译、校对、复看给的是同一份；by 写“读者”的绝对照用
NAMING_FIELDS: tuple[str, ...] = ("glossary", "style")
# 校对对译名表里机器定的译法提的异议，和译文疑问分两列交、存在一处，凭 kind 分
NAME_DOUBT = "译名疑问"
NAME_DOUBT_FIELDS: tuple[str, ...] = ("segment_id", "source", "scope", "source_quote", "quote", "why")

# 三种假工序（只供基础测试用）也认型号名目
FOUNDATION_PROCESS_NAMES: tuple[str, ...] = ("itemized", "findings", "whole")

# 开译以前要看整本书的三道，格式在 front_formats
FRONT_PROCESS_NAMES: tuple[str, ...] = ("scout", "overview", "naming")

# 初译以后的归并译名和全书通读，格式在 e_formats
LATE_PROCESS_NAMES: tuple[str, ...] = ("name_merge", "read_through")
# 注释和导读四道，格式在 n_formats
NOTE_PROCESS_NAMES: tuple[str, ...] = ("note_plan", "note_write", "guide", "note_audit")
# 统筹装不进一件时分窗办的那一道，用统筹的型号，不让读者另选一次
SAME_MODEL_AS: dict[str, str] = {"note_window": "note_plan"}

# 交付以后改书的三道，格式在 r_formats
EDIT_PROCESS_NAMES: tuple[str, ...] = ("fix_review", "ripple_review", "fill_translate")

# 书设置里各工序的型号名目（读页复看第二次只改型号，不另立工序，未选绝不兜底默认型号）
PROCESS_MODEL_SLOTS: dict[str, dict[str, Any]] = {
    name: {"display_name": name, "process_name": name, "fallback_to_default": True}
    for name in FOUNDATION_PROCESS_NAMES + THIN_LINE_PROCESS_NAMES + FRONT_PROCESS_NAMES + LATE_PROCESS_NAMES + NOTE_PROCESS_NAMES
    + EDIT_PROCESS_NAMES
}
PROCESS_MODEL_SLOTS[READING_REVIEW_SECOND_MODEL_KEY] = {
    "display_name": "读页复看第二次",
    "process_name": "reading_review",
    "fallback_to_default": False,
}


def validate_process_models(process_models: dict[str, Any] | None) -> dict[str, str | None]:
    """校验并归一书的各工序型号设置：只认登记过的名目，空串/None 记成 None。"""
    cleaned: dict[str, str | None] = {}
    for key, val in (process_models or {}).items():
        if key not in PROCESS_MODEL_SLOTS:
            raise ValueError(f"未登记的型号名目：{key!r}")
        if val is None or (isinstance(val, str) and not val.strip()):
            cleaned[key] = None
        elif isinstance(val, str):
            cleaned[key] = val
        else:
            raise ValueError(f"型号名目 {key!r} 必须为字符串或空/None")
    return cleaned


def resolve_process_model(
    process_models: dict[str, Any],
    process_name: str,
    *,
    selected_model: str,
    model_slot: str,
) -> str | None:
    """按型号名目解析某工序实际使用的型号；未选且不兜底的返回 None（绝不拿默认型号兜底）。"""
    slot = PROCESS_MODEL_SLOTS.get(model_slot)
    if slot is None:
        raise ValueError(f"未登记的型号名目：{model_slot!r}")
    if slot["process_name"] != process_name:
        raise ValueError(
            f"型号名目 {model_slot!r} 属于工序 {slot['process_name']!r}，不能用于 {process_name!r}"
        )
    value = (process_models or {}).get(model_slot)
    if value:
        return value
    if slot["fallback_to_default"]:
        return selected_model
    return None


def _validate_program_doubt_artifact(content: dict[str, Any]) -> None:
    target_kind = content.get("target_kind")
    if target_kind not in ("segment", "page", "boundary"):
        raise ValueError(f"program_doubt 的 target_kind 非法：{target_kind!r}")
    if target_kind == "segment":
        if not isinstance(content.get("segment_id"), str) or not content["segment_id"].strip():
            raise ValueError("program_doubt 指向段时必须填非空 segment_id")
        return
    if "segment_id" in content:
        raise ValueError(f"program_doubt 指向 {target_kind} 时不得硬填段号 segment_id")
    if target_kind == "page":
        if not isinstance(content.get("page_id"), str) or not content["page_id"].strip():
            raise ValueError("program_doubt 指向页时必须填非空 page_id")
    if target_kind == "boundary":
        if not isinstance(content.get("boundary_id"), str) or not content["boundary_id"].strip():
            raise ValueError("program_doubt 指向页界时必须填非空 boundary_id")


def _validate_doubt_group_artifact(content: dict[str, Any]) -> None:
    refs = content.get("source_refs")
    if not isinstance(refs, list) or not refs:
        raise ValueError("doubt_group 的 source_refs 必须为非空列表")
    for idx, ref in enumerate(refs):
        if not isinstance(ref, dict):
            raise ValueError(f"doubt_group source_refs[{idx}] 必须为对象")
        ref_kind = ref.get("ref_kind")
        # 每条引用必须写明发给复看的疑问号，必填：重开后从复看结论的疑问号能一路查回原话
        if not isinstance(ref.get("doubt_id"), str) or not ref["doubt_id"].strip():
            raise ValueError(f"doubt_group source_refs[{idx}] 必须写明发给复看的疑问号 doubt_id")
        if ref_kind == "finding_record":
            for k in ("finding_id", "order_id", "attempt_id"):
                if k not in ref:
                    raise ValueError(f"doubt_group finding_record 引用缺少 {k}")
            for k in ("quote", "issue", "text", "evidence", "position"):
                if k in ref:
                    raise ValueError(f"doubt_group 归并不得抄写模型疑问原文第二份（含字段 {k!r}）")
        elif ref_kind == "program_doubt":
            for k in ("version_id",):
                if k not in ref:
                    raise ValueError(f"doubt_group program_doubt 引用缺少 {k}")
        elif ref_kind == "transcribe_seam_doubt":
            # 照录者质疑骑缝的话存在照录成果里：用照录版本号和数组下标定位原话，不另抄
            for k in ("transcribe_version_id", "seam_doubt_index"):
                if k not in ref:
                    raise ValueError(f"doubt_group transcribe_seam_doubt 引用缺少 {k}")
            for k in ("quote", "issue", "text", "note", "evidence", "position"):
                if k in ref:
                    raise ValueError(f"doubt_group 归并不得抄写照录质疑原文第二份（含字段 {k!r}）")
        elif ref_kind == "overview_doubt":
            # 通书提的疑问存在通书成果里，同样只记版本号和下标
            for k in ("overview_version_id", "doubt_index"):
                if k not in ref:
                    raise ValueError(f"doubt_group overview_doubt 引用缺少 {k}")
        else:
            raise ValueError(f"doubt_group 非法的 ref_kind：{ref_kind!r}")


_SEGMENT_FIELDS = (
    "segment_id",
    "role",
    "text",
    "pieces",
    "seam_joins",
    "belongs_to",
    "note_no",
    "retired",
    "derived_from",
)
_SEGMENT_FIGURE_FIELDS = ("figure_page_id", "figure_box")


def _validate_segment_artifact(content: dict[str, Any]) -> None:
    # 来源块、来自哪几页、第几个字来自哪里都由各截算出来，另存一份就会对不上
    extra = set(content) - set(_SEGMENT_FIELDS) - set(_SEGMENT_FIGURE_FIELDS)
    if extra:
        raise ValueError(f"segment 不另存 {sorted(map(str, extra))}")
    body = SegmentBody.from_content(content)
    segment_id = content["segment_id"]
    if not isinstance(segment_id, str) or not segment_id.strip():
        raise ValueError("segment 的 segment_id 必须为非空字符串")
    # 身份照 BLOCK_ROLES 查；略过的块另存，不成段
    role = content["role"]
    if role not in BLOCK_ROLES or role == "略过":
        raise ValueError(f"segment 的 role 非法：{role!r}")
    for key in ("belongs_to", "derived_from"):
        value = content[key]
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError(f"segment 的 {key} 必须为段号列表")
        if len(set(value)) != len(value) or segment_id in value:
            raise ValueError(f"segment 的 {key} 不许重复，也不许指自己")
    if not isinstance(content["note_no"], str):
        raise ValueError("segment 的 note_no 必须为字符串")
    if not isinstance(content["retired"], bool):
        raise ValueError("segment 的 retired 必须为布尔值")
    # 段的图出处页与框：图段必填（翻译和出网页取底本，要用它开原页图），别的段不许带
    if role == "图":
        fpid = content.get("figure_page_id")
        if fpid not in body.unit_pages:
            raise ValueError(f"图段的 figure_page_id 必须是本段图的来源页：{fpid!r}")
        fb_err = _validate_box_list(content.get("figure_box"), "figure_box")
        if fb_err is not None:
            raise ValueError(fb_err)
    elif any(content.get(k) not in (None, "") for k in _SEGMENT_FIGURE_FIELDS):
        raise ValueError(f"{role}段不许带图页和图框")


def _validate_gap_artifact(content: dict[str, Any]) -> None:
    GapRecord(
        gap_id=str(content["gap_id"]),
        page_id=str(content["page_id"]),
        source_kind=str(content.get("source_kind") or "transcribe_block"),
        transcribe_version_id=content.get("transcribe_version_id"),
        block_label=content.get("block_label"),
        decision_id=content.get("decision_id"),
        decision_version_id=content.get("decision_version_id"),
    )


def _validate_boundary_status_artifact(content: dict[str, Any]) -> None:
    if content.get("state") not in VALID_BOUNDARY_STATES:
        raise ValueError(f"boundary_status 的 state 非法：{content.get('state')!r}")


def _validate_seam_artifact(content: dict[str, Any]) -> None:
    for role_k in ("prev_role", "next_role"):
        if content.get(role_k) not in BLOCK_ROLES:
            raise ValueError(f"seam 的 {role_k} 非法：{content.get(role_k)!r}")
    if content.get("join_mode") not in JOIN_MODES:
        raise ValueError(f"seam 的 join_mode 非法：{content.get('join_mode')!r}")


def _validate_page_manifest_artifact(content: dict[str, Any]) -> None:
    pages = content.get("pages")
    if not isinstance(pages, list):
        raise ValueError("page_manifest 的 pages 必须为列表")
    if int(content.get("page_count") or 0) != len(pages):
        raise ValueError(
            f"page_manifest 的张数不符：page_count={content.get('page_count')}，pages={len(pages)}"
        )


def is_safe_web_path(path: Any) -> bool:
    """网页版本目录内的相对路径：正斜杠、不出目录，且每一节在 Windows 上照原名落盘。"""
    if not isinstance(path, str) or not path or "\\" in path or ":" in path:
        return False
    if any(c in '<>"|?*' or ord(c) < 32 for c in path):
        return False
    return all(
        part not in ("", ".", "..")
        and part[-1] not in ". "  # Windows 会去掉结尾的点和空格
        and part.split(".")[0].rstrip().casefold() not in _DEVICE_NAMES
        for part in path.split("/")
    )


def _is_version_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _require_text(kind: str, content: dict[str, Any], *fields: str) -> None:
    for name in fields:
        if not isinstance(content[name], str) or not content[name].strip():
            raise ValueError(f"{kind} 的 {name} 必须为非空字符串")


def _require_id_list(kind: str, name: str, value: Any) -> None:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{kind} 的 {name} 必须为字符串列表")
    if len(set(value)) != len(value):
        raise ValueError(f"{kind} 的 {name} 不许重复")


def _validate_translation_basis_artifact(content: dict[str, Any]) -> None:
    if not _is_version_id(content["snapshot_version_id"]):
        raise ValueError("translation_basis 的 snapshot_version_id 必须为底本快照的版本号")


def _validate_translation_context_artifact(content: dict[str, Any]) -> None:
    _require_text("translation_context", content, "order_id")
    if not _is_version_id(content["batch_size"]) or type(content["context_segments"]) is not int or content["context_segments"] < 0:
        raise ValueError("派单页数或上下文段数无效")
    for name in ("prev_segment_ids", "next_segment_ids"):
        _require_id_list("translation_context", name, content[name])


def _validate_translation_apply_artifact(content: dict[str, Any]) -> None:
    kind = "translation_apply"
    _require_text(kind, content, "apply_id", "segment_id", "review_order_id", "status")
    _require_id_list(kind, "doubt_ids", content["doubt_ids"])
    if not content["doubt_ids"]:
        raise ValueError("translation_apply 的 doubt_ids 不能为空")
    if not isinstance(content["reason"], str):
        raise ValueError("translation_apply 的 reason 必须为字符串")
    # 结论只引用不抄：有结论时给结论号和版本号，没收到结论时三样一起空着
    action = content["action"]
    if action == "":
        if content["decision_id"] is not None or content["decision_version_id"] is not None:
            raise ValueError("translation_apply 没收到结论时不得填结论号和结论版本")
    elif action not in TRANSLATION_REVIEW_ACTIONS:
        raise ValueError(f"translation_apply 的 action 非法：{action!r}")
    else:
        _require_text(kind, content, "decision_id")
        if not _is_version_id(content["decision_version_id"]):
            raise ValueError("translation_apply 有结论时必须引用结论版本号")
    if not _is_version_id(content["before_version_id"]):
        raise ValueError("translation_apply 的 before_version_id 必须为复看时看的那一版译文")
    if content["after_version_id"] is not None and not _is_version_id(content["after_version_id"]):
        raise ValueError("translation_apply 的 after_version_id 必须为版本号或空")


def _validate_figure_choice_artifact(content: dict[str, Any]) -> None:
    _require_text("figure_choice", content, "segment_id")
    if content["mode"] not in FIGURE_MODES:
        raise ValueError(f"figure_choice 的 mode 非法：{content['mode']!r}")


def _validate_web_version_artifact(content: dict[str, Any]) -> None:
    name = content["web_version"]
    if not isinstance(name, str) or re.fullmatch(r"v\d{4,}", name) is None:
        raise ValueError(f"web_version 的版号非法：{name!r}")
    if content["state"] not in WEB_VERSION_STATES:
        raise ValueError(f"web_version 的 state 非法：{content['state']!r}")
    _require_text("web_version", content, "production_id")
    staging = content["staging"]
    if not isinstance(staging, str) or re.fullmatch(r"\.staging-\d+-[0-9a-f]+", staging) is None:
        raise ValueError(f"web_version 的 staging 必须为本次暂存目录名：{staging!r}")
    if not _is_version_id(content["snapshot_version_id"]):
        raise ValueError("web_version 的 snapshot_version_id 必须为底本快照的版本号")
    segments, figures, files = content["segments"], content["figures"], content["files"]
    if not isinstance(segments, dict) or not isinstance(figures, dict) or not isinstance(files, dict):
        raise ValueError("web_version 的 segments、figures、files 必须为对象")
    for sid, item in segments.items():
        if not isinstance(item, dict) or set(item) != {"state", "translation_version_id"}:
            raise ValueError(f"web_version 段 {sid} 只记 state 和 translation_version_id")
        if item["state"] not in WEB_SEGMENT_STATES:
            raise ValueError(f"web_version 段 {sid} 的 state 非法：{item['state']!r}")
        if item["state"] in WEB_SEGMENT_STATES_WITHOUT_TRANSLATION:
            if item["translation_version_id"] is not None:
                raise ValueError(f"web_version 段 {sid} {item['state']}，不得带译稿版本")
        elif not _is_version_id(item["translation_version_id"]):
            raise ValueError(f"web_version 段 {sid} {item['state']}，必须写明用了哪一版译文")
    for sid, mode in figures.items():
        if mode not in FIGURE_MODES:
            raise ValueError(f"web_version 图 {sid} 的放法非法：{mode!r}")
    if WEB_ENTRY_FILE not in files:
        raise ValueError(f"web_version 的 files 必须含 {WEB_ENTRY_FILE}")
    for path, digest in files.items():
        if not is_safe_web_path(path):
            raise ValueError(f"web_version 的文件路径非法：{path!r}")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError(f"web_version 的文件 {path} 缺校验值")


def _validate_web_request_artifact(content: dict[str, Any]) -> None:
    _require_text("web_request", content, "production_id")
    if content["production_id"] != content["production_id"].strip():
        raise ValueError("web_request 的 production_id 首尾不许带空白")
    if not _is_version_id(content["snapshot_version_id"]):
        raise ValueError("web_request 的 snapshot_version_id 必须为底本快照的版本号")
    digest = content["input_digest"]
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("web_request 的 input_digest 必须为制作依据的 SHA-256")


def _validate_read_phase_artifact(content: dict[str, Any]) -> None:
    kind = "read_phase"
    if not _is_version_id(content["number"]) or content["kind"] not in ("试读", "正式读页", "重读"):
        raise ValueError(f"{kind} 的趟号或种类不对：{content['number']!r}、{content['kind']!r}")
    _require_id_list(kind, "pages", content["pages"])
    if not content["pages"]:
        raise ValueError(f"{kind} 的 pages 不能为空")
    _require_id_list(kind, "spare", content["spare"])
    if content["proof_pages"] is not None:
        _require_id_list(kind, "proof_pages", content["proof_pages"])
    if content["result_version_id"] is not None and not _is_version_id(content["result_version_id"]):
        raise ValueError(f"{kind} 的 result_version_id 必须为版本号或空")
    if not isinstance(content["why"], dict) or not isinstance(content["notes"], list):
        raise ValueError(f"{kind} 的 why 必须为对象、notes 必须为列表")


def _validate_commission_artifact(content: dict[str, Any]) -> None:
    kind = "commission"
    if content["stage"] not in ("收着", "前期", "读页", "重读", "开译", "改书"):
        raise ValueError(f"{kind} 的 stage 非法：{content['stage']!r}")
    _require_text(kind, content, "model")
    _require_id_list(kind, "pages", content["pages"])
    if not content["pages"]:
        raise ValueError(f"{kind} 的 pages 不能为空")
    if content["cap_micros"] != 0 if content["stage"] == "收着" else not _is_version_id(content["cap_micros"]):
        raise ValueError(f"{kind} 的 cap_micros 必须为正整数；先收着、还没委托的只能是零")
    if not isinstance(content["token"], str) or bool(content["token"]) == (content["stage"] in ("收着", "前期")):
        raise ValueError(f"{kind} 除了前期授权，都要记下确认的是哪张单子")
    if not isinstance(content["basis"], dict) or not isinstance(content["choices"], dict):
        raise ValueError(f"{kind} 的 basis、choices 必须为对象")


def _validate_name_table_artifact(content: dict[str, Any]) -> None:
    kind, who = "name_table", ("读者", "定名")
    if content["snapshot_version_id"] is not None and not _is_version_id(content["snapshot_version_id"]):
        raise ValueError(f"{kind} 的 snapshot_version_id 必须为版本号或空")
    for name in ("book_title", "author"):
        item = content[name]
        if not isinstance(item, dict) or set(item) != {"text", "by"} or not isinstance(item["text"], str) or item["by"] not in who:
            raise ValueError(f"{kind} 的 {name} 必须写明 text 和 by")
    for name, fields in (("titles", {"segment_id", "source_version_id", "text", "by"}),
                         ("names", {"source", "translation", "scope", "by"})):
        for row in content[name]:
            if not isinstance(row, dict) or set(row) != fields or row["by"] not in who:
                raise ValueError(f"{kind} 的 {name} 每条要有 {sorted(fields)}")
    ids = [t["segment_id"] for t in content["titles"]]
    keys = [(n["source"], n["scope"]) for n in content["names"]]
    if len(set(ids)) != len(ids) or len(set(keys)) != len(keys):
        raise ValueError(f"{kind} 里同一个题名、同一个名字只许一条")
    if not isinstance(content["style"], str):
        raise ValueError(f"{kind} 的 style 必须为字符串")


def _validate_ai_note_artifact(content: dict[str, Any]) -> None:
    from .n_formats import check_ai_note

    check_ai_note(content)


def _validate_guide_text_artifact(content: dict[str, Any]) -> None:
    from .n_formats import check_guide_text

    check_guide_text(content)


def _validate_revision_artifact(content: dict[str, Any]) -> None:
    from .r_state import validate_revision  # 改书的几样，校验写在它自己的模块里

    validate_revision(content)


def _validate_web_basis_artifact(content: dict[str, Any]) -> None:
    from .r_state import validate_web_basis

    validate_web_basis(content)


def _e_kind(fields: tuple[str, ...], validator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """翻译和出网页的程序成果只许登记过的字段，免得把模型交来的话另抄一份。"""
    return {"required": fields, "validator": validator, "exact": True}


def _checked_in(module: str, name: str) -> Callable[[dict[str, Any]], None]:
    """校验写在业务自己的模块里；那些模块也要用本模块，所以用到时才取。"""
    return lambda content: getattr(importlib.import_module(f"{__package__}.{module}"), name)(content)


_PROGRAM_ARTIFACT_KIND_SPECS: dict[str, dict[str, Any]] = {
    # 书库：读者准这本书的模型参考哪几案（对象号 book）；每张通书单真带了哪几案哪一版（对象号＝单号）
    "case_grant": _e_kind(("library", "book_place", "cases"), _checked_in("casebook", "check_grant")),
    # 不是 PDF 的原书：交来的原件存在哪里，排成的每一页从哪里来（对象号 book）
    "source_map": {"required": ("format", "generated", "files", "origins", "notes"), "validator": _checked_in("sources", "check")},  # 可有可无的编码一项由 check 认，别的多余字段照样不收
    # 读者给这本书定的同时发几件（对象号 book）
    "at_once": _e_kind(("count",), _checked_in("commission", "check_at_once")),
    # 读者准许这本书在哪台电脑、哪个文件夹花钱（对象号 book）
    "book_place": _e_kind(("machine", "folder"), _checked_in("place", "check")),
    "case_use": _e_kind(("order_id", "process_name", "used", "withheld", "fields"), _checked_in("casebook", "check_use")),
    # 读页分几趟办，每趟管哪几页（对象号＝趟号）
    "read_phase": _e_kind(
        ("number", "kind", "pages", "spare", "why", "notes", "proof_pages", "result_version_id"), _validate_read_phase_artifact),
    # 全书只认这一张译名表：书名、各级题名、名字的译法，写明是读者定的还是定名定的（对象号 book）
    "name_table": _e_kind(
        ("snapshot_version_id", "book_title", "author", "titles", "names", "style"), _validate_name_table_artifact),
    # 译名表每添一版写一条（对象号 N0001 起）：前版、后版、谁改的、改了哪几条
    "name_change": _e_kind(
        ("change_id", "before_version_id", "after_version_id", "by", "order_id", "names", "titles", "words"),
        _checked_in("e_names", "check_change")),
    # 读者准办到哪一步、哪几页、最多花多少；每确认一次添一版（对象号 book）
    "commission": _e_kind(
        ("stage", "token", "pages", "model", "cap_micros", "basis", "choices"), _validate_commission_artifact),
    # 读者签定的金额保护（对象号 book）：开没开、金额、锁定的价、既往件补算的凭据；每改一次添一版
    "money_guard": _e_kind(("on", "cap_nano", "currency", "rates", "accounts", "token"), _checked_in("money_guard", "check")),
    # 正式报价每出一张存一版（对象号 book）：整张单子的样子，和为什么没有照先前签下的接着办
    "quote_record": _e_kind(("token", "at", "through", "sheet"), _checked_in("quote", "check_record")),
    # 交付以后读者的一个动作：每样东西的前版、后版（对象号 V0001 起，连号）
    "revision": _e_kind(
        ("revision_id", "number", "what", "asked", "draft_version_id", "changes", "states", "marks", "closed_gaps",
         "fixed", "moved", "checked", "choices", "dropped", "back_to"), _validate_revision_artifact),
    # 每次制作的完整依据（对象号＝制作号）：旧版丢了照它重做，回退照它重新采用
    "web_basis": _e_kind(
        ("production_id", "basis", "revision", "draft_version_id", "states", "title", "figures", "aside", "marks",
         "closed_gaps", "pointers", "page_config"), _validate_web_basis_artifact),
    # 翻译用的哪一版底本（对象号 book）
    "translation_basis": _e_kind(("snapshot_version_id",), _validate_translation_basis_artifact),
    # 每张翻译单实际用了哪些前后文（对象号＝单号）；版次由底本快照钉住，不另存
    "translation_context": _e_kind(
        ("order_id", "prev_segment_ids", "next_segment_ids", "batch_size", "context_segments"), _validate_translation_context_artifact
    ),
    # 译文落笔记录：结论、疑问只引用
    "translation_apply": _e_kind(
        (
            "apply_id",
            "segment_id",
            "review_order_id",
            "decision_id",
            "decision_version_id",
            "doubt_ids",
            "action",
            "status",
            "reason",
            "before_version_id",
            "after_version_id",
        ),
        _validate_translation_apply_artifact,
    ),
    # 每张图放裁图还是整页（对象号＝段号）
    "figure_choice": _e_kind(("segment_id", "mode"), _validate_figure_choice_artifact),
    # 每一版网页用了哪些原文、译文，做到哪一步（对象号＝版号）；制作号和暂存名供续办认领
    "web_version": _e_kind(
        (
            "web_version", "state", "production_id", "staging",
            "snapshot_version_id", "segments", "figures", "files",
        ),
        _validate_web_version_artifact,
    ),
    # 一次明确的新制作添一版（对象号 book）：制作号、所用底本版本、制作依据的校验值。
    # 这一次办到哪一步不存在这里，由它名下的 web_version 记录现算
    "web_request": _e_kind(
        ("production_id", "snapshot_version_id", "input_digest"), _validate_web_request_artifact
    ),
    # 正文定了稿的那一刻（对象号 book）：底本、各段译文、当时的委托、四类挂账、选了哪些附项；重定一回添一版
    "readable": _e_kind(
        ("snapshot_version_id", "commission_version_id", "name_table_version_id", "title", "aside", "states", "missing", "asked"),
        _checked_in("edition", "check_readable")),
    # 改回从前的依据时，现在用的网页指回哪一版（对象号 book）
    "web_current": _e_kind(("web_version", "after"), _checked_in("e_store", "check_current")),
    # 复审留下的一条 AI 注（对象号＝注号 A0001 起）；读者改过的添新版，by 写“读者”
    "ai_note": _e_kind(
        ("note_id", "segment_id", "quote", "text", "by", "state", "why",
         "translation_version_id", "draft_version_id", "verdict_version_id"), _validate_ai_note_artifact),
    # 复审留下的导读，或者没有导读的原因（对象号 book）
    "guide_text": _e_kind(
        ("paragraphs", "why_not", "by", "name_table_version_id", "draft_version_id", "verdict_version_id"),
        _validate_guide_text_artifact),
    # 统筹分窗办的，几窗定完汇总成的全书题目（对象号 book）；一件办成的由回件自己存，样子一样，没有 windows
    "note_plan": _e_kind(("topics", "skipped", "windows"), _checked_in("n_formats", "check_summed_plan")),
    # 预先算过、现在发不出去的附项（对象号 book）：哪一步、哪几件、差在哪里。只挡住它自己，不挡正文和别的附项
    "annex_blocked": _e_kind(("rows",), _checked_in("n_state", "check_blocked")),
    "page_manifest": {
        "required": ("original_id", "original_sha256", "page_count", "images_complete", "pages"),
        "validator": _validate_page_manifest_artifact,
    },
    "boundary_status": {
        "required": ("boundary_id", "prev_page_id", "next_page_id", "state", "seam_ids"),
        "validator": _validate_boundary_status_artifact,
    },
    "seam": {
        "required": (
            "seam_id",
            "boundary_id",
            "prev_page_id",
            "next_page_id",
            "prev_pos",
            "prev_role",
            "prev_tail",
            "next_pos",
            "next_role",
            "next_head",
            "join_mode",
        ),
        "validator": _validate_seam_artifact,
    },
    "segment": {
        "required": _SEGMENT_FIELDS,
        "validator": _validate_segment_artifact,
    },
    "segment_order": {
        "required": ("segment_ids",),
        "validator": None,
    },
    "skipped_block": {
        "required": ("source_ref", "text", "pos"),
        "validator": None,
    },
    "gap": {
        "required": ("gap_id", "page_id"),
        "validator": _validate_gap_artifact,
    },
    "program_doubt": {
        "required": ("doubt_id", "source_kind", "target_kind", "position", "issue", "evidence"),
        "validator": _validate_program_doubt_artifact,
    },
    "doubt_group": {
        "required": ("doubt_group_id", "assigned_page_id", "source_refs", "status"),
        "validator": _validate_doubt_group_artifact,
    },
    "apply_record": {
        "required": ("apply_id", "decision_id", "decision_version_id", "doubt_ids", "action", "status"),
        "validator": None,
    },
    "page_progress": {
        "required": (
            "page_id",
            "transcribe_state",
            "page_content_kind",
            "proofread_state",
            "handling_count",
            "recheck_done",
        ),
        "validator": None,
    },
    "draft_snapshot": {
        "required": (
            "snapshot_id",
            "manifest_version_id",
            "segment_order_version_id",
            "segment_versions",
            "skipped_block_versions",
            "gap_versions",
            "seam_versions",
            "boundary_status_versions",
            "page_progress_versions",
            "apply_record_versions",
            "doubt_group_versions",
            "program_doubt_versions",
        ),
        "validator": None,
    },
}


class ProgramArtifactRegistry:
    """程序自己做出来的成果（应办页单、页界、骑缝、段、略过块、缺口、疑问、落笔、进度等）的唯一登记处。

    都用现成的“种类＋对象号”存（不加表），种类与必填字段只在此处写；模型交来的疑问仍存原处，
    归并只引用不抄第二份；程序起的疑字段照对校疑问另写来处，无段可指时指页或页界，不硬填段号。
    """

    def __init__(self) -> None:
        self._kinds = dict(_PROGRAM_ARTIFACT_KIND_SPECS)

    def list_kinds(self) -> list[str]:
        return list(self._kinds.keys())

    def validate(self, kind: str, content: dict[str, Any]) -> None:
        if kind not in self._kinds:
            raise ValueError(f"未登记的程序成果种类：{kind!r}")
        if not isinstance(content, dict):
            raise ValueError(f"程序成果 {kind!r} 内容必须为对象")
        spec = self._kinds[kind]
        missing = [k for k in spec["required"] if k not in content]
        if missing:
            raise ValueError(f"程序成果 {kind!r} 缺少必填字段：{missing}")
        if spec.get("exact"):
            extra = sorted(set(map(str, content)) - set(spec["required"]))
            if extra:
                raise ValueError(f"程序成果 {kind!r} 含未登记的字段：{extra}")
        if spec["validator"] is not None:
            spec["validator"](content)


PROGRAM_ARTIFACT_REGISTRY = ProgramArtifactRegistry()


@dataclass(frozen=True)
class WorkUnit:
    """派工单中的一个可独立指认的完整办理单位。"""

    unit_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    # 仅做事务性机械核对的可选规定记号，例如原注号 "[3]" 或缺口记号 "此处识别不清晰" -> 至少出现次数
    required_markers: dict[str, int] = field(default_factory=dict)
    # 仅供程序内部核对的数据，绝不随请求发往模型连接
    check_data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "unit_id": self.unit_id,
            "payload": self.payload,
            "required_markers": dict(self.required_markers),
        }
        if self.check_data:
            out["check_data"] = dict(self.check_data)
        return out

    def to_wire_dict(
        self,
        allowed_payload_keys: set[str] | frozenset[str] | None = None,
        *,
        include_required_markers: bool = False,
    ) -> dict[str, Any]:
        """构造发往模型连接的对外载荷：绝不附带 check_data，按白名单过滤 payload；仅三种假工序附带 required_markers。"""
        if allowed_payload_keys is None:
            wire_payload = dict(self.payload)
        else:
            wire_payload = {k: v for k, v in self.payload.items() if k in allowed_payload_keys}
        out: dict[str, Any] = {
            "unit_id": self.unit_id,
            "payload": wire_payload,
        }
        if include_required_markers:
            out["required_markers"] = dict(self.required_markers)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkUnit":
        return cls(
            unit_id=str(data["unit_id"]),
            payload=dict(data.get("payload") or {}),
            required_markers={
                str(k): int(v) for k, v in (data.get("required_markers") or {}).items()
            },
            check_data=dict(data.get("check_data") or {}),
        )


@dataclass(frozen=True)
class ParsedResponse:
    """收件形式检查的结构化结果。"""

    process_name: str
    is_complete_format: bool
    valid_items: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing_unit_ids: list[str] = field(default_factory=list)
    invalid_unit_reasons: dict[str, str] = field(default_factory=dict)
    out_of_scope_ids: list[str] = field(default_factory=list)
    conflicting_ids: list[str] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    salvaged_draft: dict[str, Any] | None = None
    format_errors: list[str] = field(default_factory=list)
    # 合格的中间步回件（如对校第一步“已看完”、照录第一步放大请求）
    is_intermediate_step: bool = False
    intermediate_payload: dict[str, Any] | None = None
    # 两种复看：按结论保存（一条结论可管多个疑问号，只存一条决定，不按疑问号复制）
    decision_records: list[dict[str, Any]] = field(default_factory=list)
    covered_unit_ids: list[str] = field(default_factory=list)

    @property
    def has_any_valid_items(self) -> bool:
        return bool(self.valid_items)

    @property
    def has_any_findings(self) -> bool:
        return bool(self.findings)


@dataclass(frozen=True)
class ActionFieldRule:
    """复看单个动作的唯一字段规则（必填、可选、条件必填、互斥二选一），供说明与收件共同读取。"""

    action: str
    required_fields: tuple[str, ...] = ()
    optional_fields: tuple[str, ...] = ()
    # 条件必填：((条件字段名, 条件值, 附加必填字段元组), ...)
    conditional_required: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    # 互斥二选一必填组：((组1字段元组), (组2字段元组), ...)
    exclusive_required_groups: tuple[tuple[str, ...], ...] = ()

    def all_fields(self) -> tuple[str, ...]:
        seen: list[str] = []
        for f in self.required_fields:
            if f not in seen:
                seen.append(f)
        for _, _, extra in self.conditional_required:
            for f in extra:
                if f not in seen:
                    seen.append(f)
        for grp in self.exclusive_required_groups:
            for f in grp:
                if f not in seen:
                    seen.append(f)
        for f in self.optional_fields:
            if f not in seen:
                seen.append(f)
        return tuple(seen)


@dataclass(frozen=True)
class StepSpec:
    """多步或单步工序中某一步的唯一格式、材料、示例与模型说明定义（集中于登记处）。"""

    step_no: int
    step_name: str
    top_level_fields: tuple[str, ...]
    envelope_field: str
    required_entry_fields: tuple[str, ...] = ()
    optional_entry_fields: tuple[str, ...] = ()
    # 嵌套子对象/子列表的必填字段声明，例如 zoom_request -> (x1, y1, x2, y2, reason)
    nested_field_specs: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # 封闭枚举字段声明，供说明生成与校验共用
    enum_constraints: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # 复看各动作的字段约束：ActionFieldRule（亦兼容三元组 (action, required, optional)）
    action_field_rules: tuple[ActionFieldRule | tuple[str, tuple[str, ...], tuple[str, ...]], ...] = ()
    # 本步对外发送的材料声明（没登记的不发，开单缺的当场报，后补的未到不发不占额）
    unit_required_fields: tuple[str, ...] = ()
    unit_optional_fields: tuple[str, ...] = ()
    context_required_fields: tuple[str, ...] = ()
    context_optional_fields: tuple[str, ...] = ()
    deferred_context_fields: tuple[str, ...] = ()
    inherits_prev_step_context: bool = False
    # 合法空件仅对允许空件的工序填写；认得出的工序置 None，改填 normal_example
    empty_example: dict[str, Any] | None = None
    normal_example: dict[str, Any] | None = None
    prompt_text: str = ""
    allows_intermediate: bool = False

    def __post_init__(self) -> None:
        if self.action_field_rules:
            normalized_rules = tuple(
                r
                if isinstance(r, ActionFieldRule)
                else ActionFieldRule(
                    action=str(r[0]),
                    required_fields=tuple(r[1]),
                    optional_fields=tuple(r[2]),
                )
                for r in self.action_field_rules
            )
            object.__setattr__(self, "action_field_rules", normalized_rules)
            # 由 action_field_rules 单点派生条目级 optional_entry_fields，杜绝两处重复声明
            req_base = set(self.required_entry_fields)
            derived_opt: list[str] = []
            for rule in normalized_rules:
                for fname in rule.all_fields():
                    if fname not in req_base and fname not in derived_opt:
                        derived_opt.append(fname)
            object.__setattr__(self, "optional_entry_fields", tuple(derived_opt))
            # 由 action_field_rules 单点派生 enum_constraints 中的 action 封闭取值，杜绝说明与收件分离
            action_names = tuple(rule.action for rule in normalized_rules)
            other_enums = tuple((k, v) for k, v in self.enum_constraints if k != "action")
            object.__setattr__(self, "enum_constraints", (("action", action_names),) + other_enums)

    @property
    def allowed_unit_fields(self) -> frozenset[str]:
        return frozenset(self.unit_required_fields) | frozenset(self.unit_optional_fields)

    @property
    def allowed_context_fields(self) -> frozenset[str]:
        return (
            frozenset(self.context_required_fields)
            | frozenset(self.context_optional_fields)
            | frozenset(self.deferred_context_fields)
        )

    def get_nested_fields(self, field_name: str) -> set[str]:
        for parent, subkeys in self.nested_field_specs:
            if parent == field_name:
                return set(subkeys)
        return set()

    def get_action_rule(self, action: str) -> ActionFieldRule | None:
        for rule in self.action_field_rules:
            assert isinstance(rule, ActionFieldRule)
            if rule.action == action:
                return rule
        return None


ValidatorFunc = Callable[[str, list[WorkUnit], bool], ParsedResponse]
# 开单时要对照库里事实的材料检查：(书库, 开单事务, 办理单位)，过不了抛 ValueError
OrderCheckFunc = Callable[[Any, Any, list[WorkUnit]], None]


def _validate_retranslation_materials(units: list[WorkUnit]) -> None:
    """整段重译一段一张单；两样材料要么都给、要么都不给；版本号放 check_data，供开单时对库核对。"""
    marks = set(RETRANSLATION_FIELDS) | set(RETRANSLATION_CHECK_FIELDS)
    if len(units) > 1 and any(marks & (set(u.payload) | set(u.check_data)) for u in units):
        raise ValueError("工序 'translate' 整段重译一段一张单，不许混初译或多段重译")
    for u in units:
        prefix = f"工序 'translate' 单位 {u.unit_id!r}"
        given = [k for k in RETRANSLATION_FIELDS if k in u.payload]
        if not given:
            if any(k in u.check_data for k in RETRANSLATION_CHECK_FIELDS):
                raise ValueError(f"{prefix} 点了重译依据，却没有给原译和要求重译的疑问")
            continue
        if len(given) != len(RETRANSLATION_FIELDS):
            raise ValueError(f"{prefix} 重译的原译和疑问要么都给、要么都不给，现在只有 {given}")
        previous = u.payload["previous_translation"]
        if not isinstance(previous, str) or not previous.strip():
            raise ValueError(f"{prefix} 的 previous_translation 必须为非空字符串")
        doubts = u.payload["retranslate_doubts"]
        if not isinstance(doubts, list) or not doubts:
            raise ValueError(f"{prefix} 的 retranslate_doubts 必须为非空列表")
        for item in doubts:
            if (
                not isinstance(item, dict)
                or set(item) != set(RETRANSLATE_DOUBT_FIELDS)
                or not all(isinstance(item[k], str) for k in RETRANSLATE_DOUBT_FIELDS)
                or not item["doubt_id"].strip()
                or not item["issue"].strip()
            ):
                raise ValueError(
                    f"{prefix} 的 retranslate_doubts 每条只许 {list(RETRANSLATE_DOUBT_FIELDS)}，号和问题不能空"
                )
        if len({item["doubt_id"] for item in doubts}) != len(doubts):
            raise ValueError(f"{prefix} 的 retranslate_doubts 疑问号不许重复")
        if not _is_version_id(u.check_data.get("previous_version_id")):
            raise ValueError(f"{prefix} 重译必须在 check_data 写明原译的版本号 previous_version_id")
        decided = u.check_data.get("retranslate_decision_version_ids")
        if not isinstance(decided, list) or not decided or not all(_is_version_id(v) for v in decided):
            raise ValueError(
                f"{prefix} 重译必须在 check_data 写明结论版本号 retranslate_decision_version_ids"
            )


def _check_retranslation_basis(store: Any, conn: Any, units: list[WorkUnit]) -> None:
    """重译材料对库核对：原文是复看时看的那段，原译是本段当前采用的那一版，疑问正是要求重译这一稿的那几个。

    只比版本号和原样文字，不判断内容。
    """
    for u in units:
        if "previous_translation" not in u.payload:
            continue
        uid = u.unit_id
        prefix = f"重译段 {uid!r}"
        version_id = u.check_data["previous_version_id"]
        previous = u.payload["previous_translation"]
        current = conn.execute(
            "SELECT version_id FROM adopted_versions WHERE artifact_kind = 'translation' AND artifact_id = ?",
            (uid,),
        ).fetchone()
        if current is None or int(current["version_id"]) != version_id:
            raise ValueError(f"{prefix} 给的原译版本不是本段当前采用的译稿（旧稿或别段的稿）")
        if store.get_artifact_by_version_id(version_id).content["translation"] != previous:
            raise ValueError(f"{prefix} 给的原译与所指版本文字不符")

        asked: dict[str, tuple[str, str]] = {}
        named = set(u.check_data["retranslate_decision_version_ids"])
        review_order_ids: set[str] = set()
        for decision_version_id in sorted(named):
            decision = store.get_artifact_by_version_id(decision_version_id)
            if (
                decision is None
                or decision.artifact_kind != "translation_review"
                or decision.source_order_id is None
                or decision.content.get("action") != "整段重译"
                or decision.content.get("segment_id") != uid
            ):
                raise ValueError(f"{prefix} 引用的版本 {decision_version_id} 不是本段的整段重译结论")
            seen = {"artifact_kind": "translation", "artifact_id": uid, "version_id": version_id}
            if not any(
                all(entry.get(k) == v for k, v in seen.items())
                for entry in decision.basis_versions.get("adopted_artifacts", [])
            ):
                raise ValueError(f"{prefix} 的复看结论不是对这一版译稿下的")
            order = conn.execute(
                "SELECT target_units_json, step_materials_json FROM work_orders WHERE order_id = ?",
                (decision.source_order_id,),
            ).fetchone()
            shown = [
                seg
                for seg in json.loads(order["step_materials_json"])["step1"]["segments"]
                if seg["segment_id"] == uid
            ]
            if any(seg["source_text"] != u.payload["source_text"] for seg in shown):
                raise ValueError(f"{prefix} 给的原文和复看时看的原文不一样（错段，或原文已变）")
            if not shown or any(seg["translation"] != previous for seg in shown):
                raise ValueError(f"{prefix} 的复看当时给出的文字和这一版译稿不一样")
            review_order_ids.add(decision.source_order_id)
            raised = {w["unit_id"]: w["payload"] for w in json.loads(order["target_units_json"])}
            for doubt_id in decision.content["doubt_ids"]:
                asked[doubt_id] = (str(raised[doubt_id].get("quote") or ""), raised[doubt_id]["issue"])

        left_out = [
            d.version_id
            for d in store.list_adopted_artifacts(artifact_kind="translation_review").values()
            if d.source_order_id in review_order_ids
            and d.content.get("action") == "整段重译"
            and d.content.get("segment_id") == uid
            and d.version_id not in named
        ]
        if left_out:
            raise ValueError(f"{prefix} 漏了同一次复看里要求重译本段的结论版本 {left_out}")
        given = {d["doubt_id"]: (d["quote"], d["issue"]) for d in u.payload["retranslate_doubts"]}
        if given != asked:
            raise ValueError(f"{prefix} 给的疑问和要求重译的那几个疑问对不上（多了、少了或改过原话）")


def _validate_material_field_value(
    field_name: str,
    value: Any,
    container: dict[str, Any],
    *,
    process_name: str,
    step_no: int,
) -> None:
    """校验登记处声明的某项材料字段类型与显式空声明。"""
    prefix = f"工序 {process_name!r} 第 {step_no} 步材料 {field_name!r}"
    from . import e_formats, front_formats, n_formats

    for formats in (front_formats, e_formats, n_formats):
        if (problem := formats.check_material(field_name, value)) is not None:
            raise ValueError(f"{prefix}：{problem}")
    if field_name in ("prev_page_image", "next_page_image", "full_page", "zoom_crop"):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{prefix} 必须为非空字符串")
        return
    if field_name == "is_last_page":
        if not isinstance(value, bool):
            raise ValueError(f"{prefix} 必须为布尔值（末页明写 True，非末页明写 False）")
        return
    if field_name == "page_images":
        if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
            raise ValueError(f"{prefix} 必须为非空字符串列表")
        is_last = container.get("is_last_page")
        if isinstance(is_last, bool):
            expected_len = 1 if is_last else 2
            if len(value) != expected_len:
                raise ValueError(
                    f"{prefix} 长度不符：is_last_page={is_last} 时必须提供 {expected_len} 张页图，实际 {len(value)} 张"
                )
        elif not value:
            raise ValueError(f"{prefix} 不能为空列表")
        return
    if field_name == "expected_stamps":
        if not isinstance(value, list):
            raise ValueError(f"{prefix} 必须为列表（没有半章请明写空列表 []）")
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                raise ValueError(f"{prefix}[{idx}] 必须为对象")
            for k in ("seam_id", "stamp_id"):
                if not isinstance(item.get(k), str) or not item[k].strip():
                    raise ValueError(f"{prefix}[{idx}].{k} 必须为非空字符串")
            pos = item.get("position")
            if not isinstance(pos, str) or pos not in ("head", "tail"):
                raise ValueError(f"{prefix}[{idx}].position 必须为 'head' 或 'tail'")
            # 只给号的是旧写法；写了这一头的情况，就几样都要写全，也不许夹带别的
            if set(item) not in (set(STAMP_FIELDS[:3]), set(STAMP_FIELDS)):
                raise ValueError(f"{prefix}[{idx}] 只许 {list(STAMP_FIELDS)}，要写就写全")
            if any(not isinstance(item[k], str) or not item[k].strip() for k in STAMP_FIELDS if k in item):
                raise ValueError(f"{prefix}[{idx}] 的各项都必须为非空字符串")
            if "role" in item and (item["role"] not in BLOCK_ROLES or item["join_mode"] not in JOIN_MODES):
                raise ValueError(f"{prefix}[{idx}] 的 role 或 join_mode 非法")
        return
    if field_name == "draft_segments":
        if not isinstance(value, list):
            raise ValueError(f"{prefix} 必须为列表（整页无段请明写空列表 []）")
        for idx, seg in enumerate(value):
            if not isinstance(seg, dict):
                raise ValueError(f"{prefix}[{idx}] 必须为对象（至少含 segment_id 与 text）")
            if not isinstance(seg.get("segment_id"), str) or not seg["segment_id"].strip():
                raise ValueError(f"{prefix}[{idx}].segment_id 必须为非空字符串")
            if not isinstance(seg.get("text"), str):
                raise ValueError(f"{prefix}[{idx}].text 必须为字符串")
        return
    if field_name == "skipped_blocks":
        if not isinstance(value, list):
            raise ValueError(f"{prefix} 必须为列表（没有略过块请明写空列表 []）")
        return
    if field_name == "seams":
        if not isinstance(value, list):
            raise ValueError(f"{prefix} 必须为列表（没有骑缝请明写空列表 []）")
        for idx, sm in enumerate(value):
            if not isinstance(sm, dict):
                raise ValueError(f"{prefix}[{idx}] 必须为对象（含 seam_id）")
            if not isinstance(sm.get("seam_id"), str) or not sm["seam_id"].strip():
                raise ValueError(f"{prefix}[{idx}].seam_id 必须为非空字符串")
        return
    if field_name == "zoom_images":
        # 读页复看新增材料：疑问所在页的高清放大图（上下略有重叠），写明页号与框
        if not isinstance(value, list) or not value:
            raise ValueError(f"{prefix} 必须为非空列表（每项含 page_id、image、box）")
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                raise ValueError(f"{prefix}[{idx}] 必须为对象")
            pid = item.get("page_id")
            if not isinstance(pid, str) or not pid.strip():
                raise ValueError(f"{prefix}[{idx}].page_id 必须为非空字符串")
            img = item.get("image")
            if not isinstance(img, str) or not img.strip():
                raise ValueError(f"{prefix}[{idx}].image 必须为非空字符串")
            box_err = _validate_box_list(item.get("box"), f"{prefix}[{idx}].box")
            if box_err is not None:
                raise ValueError(box_err)
        return
    if field_name in SEGMENT_MATERIAL_FIELDS:
        if not isinstance(value, list) or (field_name == "segments" and not value):
            kind = "非空段列表" if field_name == "segments" else "列表（没有请明写空列表 []）"
            raise ValueError(f"{prefix} 必须为{kind}")
        allowed = SEGMENT_MATERIAL_FIELDS[field_name]
        for idx, seg in enumerate(value):
            if not isinstance(seg, dict):
                raise ValueError(f"{prefix}[{idx}] 必须为对象")
            if set(seg) - set(allowed):
                raise ValueError(f"{prefix}[{idx}] 只许 {list(allowed)}，多出 {sorted(set(map(str, seg)) - set(allowed))}")
            if not isinstance(seg.get("segment_id"), str) or not seg["segment_id"].strip():
                raise ValueError(f"{prefix}[{idx}].segment_id 必须为非空字符串")
            for name in allowed[1:]:
                if not isinstance(seg.get(name), str):
                    raise ValueError(f"{prefix}[{idx}].{name} 必须为字符串")
        if field_name == "segments":
            _require_distinct_segments(prefix, value)
        return


def _require_distinct_segments(prefix: str, items: list[dict[str, Any]]) -> None:
    ids = [item["segment_id"] for item in items]
    repeated = sorted({sid for sid in ids if ids.count(sid) > 1})
    if repeated:
        raise ValueError(f"{prefix} 段号重复：{repeated}")


def _check_context_segments(process_name: str, materials: dict[str, Any], unit_ids: Iterable[str]) -> None:
    """前后文两侧合起来不重复，也不许把本批要办的段当前后文发。"""
    context = [*materials.get("prev_context", []), *materials.get("next_context", [])]
    prefix = f"工序 {process_name!r} 的前后文"
    _require_distinct_segments(prefix, context)
    inside = sorted({item["segment_id"] for item in context} & set(unit_ids))
    if inside:
        raise ValueError(f"{prefix} 含本批要办的段：{inside}")


def _validate_unit_material_field(
    field_name: str,
    value: Any,
    *,
    process_name: str,
    unit_id: str,
) -> None:
    prefix = f"工序 {process_name!r} 单位 {unit_id!r} 的材料 {field_name!r}"
    if field_name in ("source_text", "translation"):
        if not isinstance(value, str):
            raise ValueError(f"{prefix} 必须为字符串")
        return
    if field_name in ("issue", "segment_id"):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{prefix} 必须为非空字符串")
        return


@dataclass(frozen=True)
class ProcessSpec:
    """单道工序的唯一登记项（字段名、材料、格式说明、校验器、假模型、成果号规则全由此处驱动）。"""

    name: str
    display_name: str
    response_kind: str
    can_verify_completeness: bool
    splittable: bool
    # 当提供 step_specs 时，顶层/条目字段与步数均自动从 step_specs 派生，不在两处重复声明
    top_level_fields: tuple[str, ...] = ()
    envelope_field: str = ""
    required_entry_fields: tuple[str, ...] = ()
    optional_entry_fields: tuple[str, ...] = ()
    # 角色字段名映射：默认取 required_entry_fields 的第 0、1 项，使任意自定义字段名只需改这一处
    kind_field: str = "kind"
    id_field: str = ""
    content_field: str = ""
    # 可选列表字段及其条目必填子键（如 whole 的 relations -> (from, to, relation)），全部在登记处集中声明
    optional_list_item_fields: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # 多步办理与成果种类/对象号/存储形态定义（全在登记处一处写明）
    max_steps: int = 1
    artifact_kind: str = ""
    artifact_object_id_role: str = ""
    artifact_id_prefix: str = ""
    single_unit_only: bool = False
    storage_mode: str = ""  # "itemized" | "decisions" | "whole" | "findings" | "custom"
    enforce_material_schema: bool = False
    step_specs: tuple[StepSpec, ...] = ()
    prompt_text: str = ""
    description: str = ""
    custom_validator: ValidatorFunc | None = None
    # 核收件时要对照这一步发出去的材料：(登记项, 原文, 单位, 截断没有, 第几步, 这一步的材料)
    context_validator: Callable[..., ParsedResponse] | None = None
    order_check: OrderCheckFunc | None = None
    # 说明里对模型自称哪一道（叫法、名字）；空着就用自己的。试译和翻译说同样的话，收到的才可能沿用
    said_as: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        if self.step_specs:
            final_step = self.step_specs[-1]
            if not self.top_level_fields:
                object.__setattr__(self, "top_level_fields", final_step.top_level_fields)
            if not self.envelope_field:
                object.__setattr__(self, "envelope_field", final_step.envelope_field)
            if not self.required_entry_fields:
                object.__setattr__(self, "required_entry_fields", final_step.required_entry_fields)
            if not self.optional_entry_fields or final_step.action_field_rules:
                object.__setattr__(self, "optional_entry_fields", final_step.optional_entry_fields)
            if self.max_steps == 1 and len(self.step_specs) > 1:
                object.__setattr__(self, "max_steps", len(self.step_specs))
        if not self.id_field and len(self.required_entry_fields) >= 1:
            object.__setattr__(self, "id_field", self.required_entry_fields[0])
        if not self.content_field and len(self.required_entry_fields) >= 2:
            object.__setattr__(self, "content_field", self.required_entry_fields[1])
        if not self.artifact_kind:
            object.__setattr__(self, "artifact_kind", self.name)
        if not self.storage_mode:
            mode_map = {
                "itemized": "itemized",
                "translate": "itemized",
                "reading_review": "decisions",
                "translation_review": "decisions",
                "whole": "whole",
                "seam_observe": "whole",
                "transcribe": "whole",
                "findings": "findings",
                "proofread": "findings",
                "copyedit": "findings",
            }
            object.__setattr__(self, "storage_mode", mode_map.get(self.response_kind, "custom"))
        if not self.single_unit_only and self.response_kind in (
            "whole",
            "seam_observe",
            "transcribe",
            "proofread",
        ):
            object.__setattr__(self, "single_unit_only", True)
        if self.max_steps < 1:
            raise ValueError(f"工序 {self.name!r} 的 max_steps 必须 >= 1")

    def get_step_spec(self, step_no: int = 1) -> StepSpec | None:
        for s in self.step_specs:
            if s.step_no == step_no:
                return s
        return self.step_specs[0] if self.step_specs else None

    def can_split_units(self, units: list[WorkUnit]) -> bool:
        """能拆的只指由两个及以上能单独派的完整单位拼成的一批。"""
        return self.splittable and len(units) >= 2

    # --- 登记处统一决定的成果号组装规则 ---

    def build_decision_id(self, doubt_ids: list[str]) -> str:
        """为一条复看结论生成无歧义、不会碰撞的结论号（不拼接 '+'）。"""
        canonical = json.dumps(sorted(doubt_ids), ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return f"dec_{digest}"

    def build_decision_artifact_id(self, order_id: str, doubt_ids: list[str]) -> str:
        """为一条复看结论生成全书无碰撞的成果对象号（含单号与疑问号集合，绝不因 '+' 或 ':' 相撞）。"""
        canonical = json.dumps([order_id, sorted(doubt_ids)], ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
        return f"dec_{digest}"

    def build_findings_artifact_id(self, order_id: str, part_index: int | None = None) -> str:
        """由登记处统一决定疑问汇总成果的对象号（不在 dispatch.py 按假工序名称分支）。"""
        base = f"{self.artifact_id_prefix}{order_id}"
        if part_index is not None:
            return f"{base}:part{part_index}"
        return base

    def build_finding_summary_entry(
        self,
        raw_payload: dict[str, Any],
        *,
        target_id: str,
        issue_text: str,
        from_salvaged: bool,
        attempt_id: str,
        order_id: str,
    ) -> dict[str, Any]:
        """由登记处统一构造汇总疑问条目，补齐登记的 id_field/content_field 并保留全部字段。"""
        merged_entry = dict(raw_payload)
        merged_entry.setdefault(self.id_field, target_id)
        merged_entry.setdefault(self.content_field, issue_text)
        merged_entry["from_salvaged"] = bool(from_salvaged)
        merged_entry["attempt_id"] = attempt_id
        merged_entry["order_id"] = order_id
        return merged_entry

    # --- 每步材料核查与对外发送过滤 ---

    def _prior_step_context_keys(self, step_no: int) -> set[str]:
        keys: set[str] = set()
        for s in self.step_specs:
            if s.step_no < step_no:
                keys.update(s.allowed_context_fields)
        return keys

    def validate_order_materials(
        self,
        units: list[WorkUnit],
        step_materials: dict[str, Any] | None,
        *,
        later_step: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        """开单时检查该给的材料是否齐全、类型是否合法、是否试图夹带/覆盖，并返回规范化的 step_materials。

        later_step：从这一步起的材料开单时还没有，等到了那一轮再补；没补以前那一步发不出去。
        """
        if not self.enforce_material_schema:
            return dict(step_materials or {})

        if step_materials is not None and not isinstance(step_materials, dict):
            raise ValueError("step_materials 必须为字典或 None")
        raw_sm = dict(step_materials or {})
        valid_step_keys = {f"step{s.step_no}" for s in self.step_specs}
        unknown_top = sorted(set(raw_sm.keys()) - valid_step_keys)
        if unknown_top:
            raise ValueError(f"工序 {self.name!r} step_materials 含未登记的步骤键：{unknown_top}")

        normalized: dict[str, dict[str, Any]] = {}
        for s in self.step_specs:
            skey = f"step{s.step_no}"
            mat = raw_sm.get(skey)
            if mat is None:
                mat_dict: dict[str, Any] = {}
            elif not isinstance(mat, dict):
                raise ValueError(f"工序 {self.name!r} 的 {skey} 材料必须为字典")
            else:
                mat_dict = dict(mat)

            if "previous_steps" in mat_dict:
                raise ValueError(f"工序 {self.name!r} 的 {skey} 不允许外部写入程序保留字段 'previous_steps'")

            prior_keys = self._prior_step_context_keys(s.step_no)
            overlap_prior = sorted(set(mat_dict.keys()) & prior_keys)
            if overlap_prior:
                raise ValueError(
                    f"工序 {self.name!r} 的 {skey} 不允许覆盖前序步骤材料：{overlap_prior}"
                )

            extra_keys = sorted(set(mat_dict.keys()) - s.allowed_context_fields)
            if extra_keys:
                raise ValueError(
                    f"工序 {self.name!r} 的 {skey} 含未登记的材料字段：{extra_keys}"
                )

            # 后补材料（如照录第 2 步局部图 zoom_crop）须在前序步提出要求后再补，开单时禁止提前提供
            early_deferred = sorted(set(mat_dict.keys()) & set(s.deferred_context_fields))
            if early_deferred:
                raise ValueError(
                    f"工序 {self.name!r} 的 {skey} 后补材料 {early_deferred} 不允许在开单时提前提供，须在前序步提出要求后再补"
                )

            # 开单时即应齐备的 context_required_fields，缺了当场报错
            if later_step is not None and s.step_no >= later_step and not mat_dict:
                continue
            missing_ctx = [k for k in s.context_required_fields if k not in mat_dict]
            if missing_ctx:
                raise ValueError(
                    f"工序 {self.name!r} 开单缺少第 {s.step_no} 步必需材料：{missing_ctx}"
                )

            for k, v in mat_dict.items():
                _validate_material_field_value(
                    k, v, mat_dict, process_name=self.name, step_no=s.step_no
                )

            _check_context_segments(self.name, mat_dict, (u.unit_id for u in units))

            # 第 1 步校验每个单位必需的 payload 材料
            if s.step_no == 1 and s.unit_required_fields:
                for u in units:
                    missing_u = [k for k in s.unit_required_fields if k not in u.payload]
                    if missing_u:
                        raise ValueError(
                            f"工序 {self.name!r} 单位 {u.unit_id!r} 缺少必需材料：{missing_u}"
                        )
                    for k in s.unit_required_fields:
                        _validate_unit_material_field(
                            k, u.payload[k], process_name=self.name, unit_id=u.unit_id
                        )
                if self.response_kind == "translate":
                    _validate_retranslation_materials(units)
                # 译文复看：每个疑问所属的 segment_id 必须存在于 step1.segments 中
                if self.response_kind == "translation_review":
                    seg_ids = {seg["segment_id"] for seg in mat_dict["segments"]}
                    for u in units:
                        sid = u.payload["segment_id"]
                        if sid not in seg_ids:
                            raise ValueError(
                                f"译文复看疑问 {u.unit_id!r} 指向的段号 {sid!r} 不在本次提供的 segments 材料中"
                            )

            if mat_dict:
                normalized[skey] = mat_dict

        return normalized

    def validate_supplied_step_materials(
        self,
        step_no: int,
        existing_step_materials: dict[str, Any],
        new_materials: dict[str, Any],
        unit_ids: Iterable[str] = (),
    ) -> dict[str, Any]:
        """校验并合并给指定步补充的材料（禁止覆盖前序步骤材料、已有键与 previous_steps）。"""
        if isinstance(step_no, bool) or not isinstance(step_no, int):
            raise ValueError("step_no 必须为整数")
        if step_no < 1 or step_no > self.max_steps:
            raise ValueError(f"工序 {self.name!r} 不存在第 {step_no} 步（最多 {self.max_steps} 步）")
        if not isinstance(new_materials, dict) or not new_materials:
            raise ValueError("补充的材料必须为非空字典")
        if "previous_steps" in new_materials:
            raise ValueError("不允许外部写入或覆盖程序保留字段 'previous_steps'")

        step_spec = self.get_step_spec(step_no)
        if self.enforce_material_schema and step_spec is not None:
            prior_keys = self._prior_step_context_keys(step_no)
            overlap_prior = sorted(set(new_materials.keys()) & prior_keys)
            if overlap_prior:
                raise ValueError(
                    f"第 {step_no} 步补充材料不允许覆盖前序步骤材料：{overlap_prior}"
                )
            extra_keys = sorted(set(new_materials.keys()) - step_spec.allowed_context_fields)
            if extra_keys:
                raise ValueError(
                    f"工序 {self.name!r} 第 {step_no} 步补充材料含未登记字段：{extra_keys}"
                )

        updated = {k: dict(v) if isinstance(v, dict) else v for k, v in existing_step_materials.items()}
        skey = f"step{step_no}"
        merged = dict(updated.get(skey) or {})
        overlap_existing = sorted(set(new_materials.keys()) & set(merged.keys()))
        if overlap_existing:
            raise ValueError(
                f"工序 {self.name!r} 第 {step_no} 步不允许覆盖已提供的材料字段：{overlap_existing}"
            )
        merged.update(new_materials)

        if self.enforce_material_schema and step_spec is not None:
            for k, v in merged.items():
                _validate_material_field_value(
                    k, v, merged, process_name=self.name, step_no=step_no
                )
            _check_context_segments(self.name, merged, unit_ids)
        updated[skey] = merged
        return updated

    def build_step_wire_payload(
        self,
        step_no: int,
        units: list[WorkUnit],
        step_materials: dict[str, Any],
        step_history: list[dict[str, Any]],
    ) -> tuple[list[WorkUnit], dict[str, Any]] | None:
        """为当前步组装对外发送的 units 与 step_context；若本步必需/后补材料未齐，返回 None（不发、不占额）。"""
        step_spec = self.get_step_spec(step_no)
        if not self.enforce_material_schema or step_spec is None:
            step_context: dict[str, Any] = {}
            if step_no == 1:
                if isinstance(step_materials.get("step1"), dict):
                    step_context.update(step_materials["step1"])
            else:
                if isinstance(step_materials.get("step1"), dict):
                    step_context.update(step_materials["step1"])
                cur_mat = step_materials.get(f"step{step_no}")
                if isinstance(cur_mat, dict):
                    for k, v in cur_mat.items():
                        if k != "previous_steps" and k not in step_context:
                            step_context[k] = v
                step_context["previous_steps"] = list(step_history)
            wire_units = [
                WorkUnit(u.unit_id, dict(u.payload), dict(u.required_markers)) for u in units
            ]
            return wire_units, step_context

        cur_mat = step_materials.get(f"step{step_no}")
        cur_dict = cur_mat if isinstance(cur_mat, dict) else {}
        # 检查本步全部必需材料与后补材料（如照录第 2 步 zoom_crop）是否齐全
        needed_keys = list(step_spec.context_required_fields) + list(step_spec.deferred_context_fields)
        if any(k not in cur_dict for k in needed_keys):
            return None

        step_context = {}
        if step_no > 1 and step_spec.inherits_prev_step_context:
            for prev_spec in self.step_specs:
                if prev_spec.step_no < step_no:
                    prev_mat = step_materials.get(f"step{prev_spec.step_no}")
                    if isinstance(prev_mat, dict):
                        for k in prev_spec.allowed_context_fields:
                            if k in prev_mat:
                                step_context[k] = prev_mat[k]

        # 本步新增材料只能填本步登记的键，绝不能覆盖前序步骤材料与 previous_steps
        for k in step_spec.allowed_context_fields:
            if k in cur_dict and k != "previous_steps" and k not in step_context:
                step_context[k] = cur_dict[k]

        if step_no > 1:
            # 第一步回件始终由程序最后写入，谁也不能盖
            step_context["previous_steps"] = list(step_history)

        allowed_unit_keys = step_spec.allowed_unit_fields
        wire_units = [
            WorkUnit(
                unit_id=u.unit_id,
                payload={k: v for k, v in u.payload.items() if k in allowed_unit_keys},
            )
            for u in units
        ]
        if self.response_kind == "translate":
            # 重译的那一段随材料写明这是什么；初译不带
            for u in wire_units:
                if "previous_translation" in u.payload:
                    u.payload[RETRANSLATION_NOTE_FIELD] = RETRANSLATION_NOTE
        return wire_units, step_context

    def build_format_instructions(self, step_no: int = 1) -> str:
        """从本登记项的步骤定义直接生成给模型的交件说明与格式要求（格式不依赖服务方）。"""
        step_spec = self.get_step_spec(step_no)
        if step_spec is not None and step_spec.prompt_text:
            parts = [
                "工序：{}（{}，第 {}/{} 步：{}）。".format(*(self.said_as or (self.display_name, self.name)), step_no, self.max_steps, step_spec.step_name),
                step_spec.prompt_text,
                f"必须返回单个严格 JSON 对象，顶层仅允许字段 {list(step_spec.top_level_fields)}。",
            ]
            if step_spec.required_entry_fields:
                opt_desc = (
                    f"，可选字段 {list(step_spec.optional_entry_fields)}"
                    if step_spec.optional_entry_fields
                    else ""
                )
                parts.append(
                    f"条目必填字段 {list(step_spec.required_entry_fields)}{opt_desc}。"
                )
            if step_spec.nested_field_specs:
                nested_parts = [
                    f"{parent} 含字段 {list(subkeys)}"
                    for parent, subkeys in step_spec.nested_field_specs
                ]
                parts.append("嵌套字段要求：" + "；".join(nested_parts) + "。")
            if step_spec.enum_constraints:
                enum_parts = [
                    f"{fname} 仅限 {list(vals)}"
                    for fname, vals in step_spec.enum_constraints
                ]
                parts.append("封闭取值：" + "；".join(enum_parts) + "。")
            if step_spec.action_field_rules:
                act_parts = []
                for rule in step_spec.action_field_rules:
                    assert isinstance(rule, ActionFieldRule)
                    segs: list[str] = []
                    if rule.required_fields:
                        segs.append(f"另填 {list(rule.required_fields)}")
                    for cond_f, cond_v, extra_req in rule.conditional_required:
                        segs.append(f"当 {cond_f}={cond_v} 时另必填 {list(extra_req)}")
                    if rule.exclusive_required_groups:
                        grp_desc = " 或 ".join(str(list(g)) for g in rule.exclusive_required_groups)
                        segs.append(f"互斥二选一必填 {grp_desc}")
                    if not segs:
                        segs.append("不另填")
                    opt_s = f"（按需可填 {list(rule.optional_fields)}）" if rule.optional_fields else ""
                    act_parts.append(f"{rule.action}：{'，'.join(segs)}{opt_s}")
                parts.append("各动作字段：" + "；".join(act_parts) + "。")
            if step_spec.empty_example is not None:
                parts.append(
                    f"合法空件：{json.dumps(step_spec.empty_example, ensure_ascii=False)}"
                )
            if step_spec.normal_example is not None:
                parts.append(
                    f"正常示例（只看样子，里面的号和字都是编的，不要抄进回件）：{json.dumps(step_spec.normal_example, ensure_ascii=False)}"
                )
            return "\n".join(parts)

        if self.response_kind == "itemized":
            example_entry = {f: f"<{f}>" for f in self.required_entry_fields}
            schema_example = {
                self.kind_field: self.response_kind,
                self.envelope_field: [example_entry],
            }
            opt_desc = (
                f"，可选字段 {list(self.optional_entry_fields)}"
                if self.optional_entry_fields
                else ""
            )
            return (
                f"工序：{self.display_name}（{self.name}）。"
                f"必须返回 JSON 对象，顶层仅允许字段 {list(self.top_level_fields)}，"
                f"每个条目必填字段 {list(self.required_entry_fields)}{opt_desc}，"
                f"每个派出的单位都必须按原 {self.id_field} 逐项交回非空 {self.content_field}。"
                f"示例：{json.dumps(schema_example, ensure_ascii=False)}"
            )
        if self.response_kind == "findings":
            example_entry = {f: f"<{f}>" for f in self.required_entry_fields}
            schema_example = {
                self.kind_field: self.response_kind,
                self.envelope_field: [example_entry],
            }
            opt_desc = (
                f"，可选字段 {list(self.optional_entry_fields)}"
                if self.optional_entry_fields
                else ""
            )
            return (
                f"工序：{self.display_name}（{self.name}）。"
                f"必须返回 JSON 对象，顶层仅允许字段 {list(self.top_level_fields)}，"
                f"每条疑问必填字段 {list(self.required_entry_fields)}{opt_desc}；"
                f"没有发现疑问时返回空数组 []。"
                f"示例：{json.dumps(schema_example, ensure_ascii=False)}"
            )
        schema_example = {
            self.kind_field: self.response_kind,
            **{f: f"<{f}>" for f in self.required_entry_fields},
        }
        return (
            f"工序：{self.display_name}（{self.name}）。"
            f"必须返回 JSON 对象，必填字段为 {list(self.required_entry_fields)}，"
            f"可选字段为 {list(self.optional_entry_fields)}。"
            f"示例：{json.dumps(schema_example, ensure_ascii=False)}"
        )


def strip_tolerant_wrapper(raw_text: str) -> tuple[str, bool]:
    """宽容剥离外包装（空行、多层代码围栏、围栏外或完整 JSON 前后的短礼貌语）。

    返回 (核心文本, 是否检测到未闭合代码围栏)。
    绝不修改 JSON 内部字段或猜测内容。
    """
    text = raw_text.lstrip("\ufeff").strip()
    if not text:
        return "", False

    unclosed_fence = False
    # 逐层剥离成对代码围栏（兼容外层 markdown + 内层 json 等多层包裹）
    for _ in range(4):
        lines = text.splitlines()
        open_idx: int | None = None
        close_idx: int | None = None
        for idx, line in enumerate(lines):
            if line.strip().startswith("```"):
                open_idx = idx
                break
        if open_idx is not None:
            for idx in range(len(lines) - 1, open_idx, -1):
                if lines[idx].strip() == "```":
                    close_idx = idx
                    break
            prefix = "\n".join(lines[:open_idx]).strip()
            if close_idx is not None:
                suffix = "\n".join(lines[close_idx + 1 :]).strip()
                if not prefix.startswith("{") and not suffix.startswith("{"):
                    text = "\n".join(lines[open_idx + 1 : close_idx]).strip()
                    continue
            else:
                if not prefix.startswith("{"):
                    text = "\n".join(lines[open_idx + 1 :]).strip()
                    unclosed_fence = True
                    continue
        break

    # 若文本前后带简短礼貌语且主体为单个完整闭合 JSON 对象，则宽容剥离外包装；
    # 若 JSON 本身未闭合或后面跟着大段交谈/道歉/结构文本，则保留供后续报错与截断挽救。
    if text:
        brace_idx = text.find("{")
        if brace_idx >= 0:
            prefix = text[:brace_idx].strip()
            candidate = text[brace_idx:].strip()
            try:
                decoder = json.JSONDecoder()
                _, end_pos = decoder.raw_decode(candidate)
                trailing = candidate[end_pos:].strip()
                prefix_ok = (not prefix) or (len(prefix) <= 80 and "\n\n" not in prefix)
                trailing_ok = (not trailing) or (
                    len(trailing) <= 40
                    and "\n" not in trailing
                    and "{" not in trailing
                    and "[" not in trailing
                )
                if prefix_ok and trailing_ok:
                    text = candidate[:end_pos]
            except (json.JSONDecodeError, ValueError, RecursionError):
                if brace_idx > 0:
                    text = candidate
                    unclosed_fence = True

    return text, unclosed_fence


def _extract_complete_array_objects(raw_text: str, array_key: str) -> list[dict[str, Any]]:
    """从截断或尾随交谈的不完整 JSON 中，只按 JSON 语法提取指定数组里已经完整闭合的对象。

    绝不补齐半截字符串或猜测字段；只有 100% 合法闭合的 JSON dict 才会被提取。
    """
    pattern = re.compile(rf'"{re.escape(array_key)}"\s*:\s*\[')
    m = pattern.search(raw_text)
    if not m:
        return []

    decoder = json.JSONDecoder()
    pos = m.end()
    length = len(raw_text)
    extracted: list[dict[str, Any]] = []

    while pos < length:
        while pos < length and raw_text[pos] in " \t\r\n,":
            pos += 1
        if pos >= length or raw_text[pos] == "]":
            break
        if raw_text[pos] != "{":
            break
        try:
            obj, next_pos = decoder.raw_decode(raw_text, pos)
        except (json.JSONDecodeError, ValueError, RecursionError):
            break
        if isinstance(obj, dict):
            extracted.append(obj)
        pos = next_pos

    return extracted


def _check_required_markers(content: str, required_markers: dict[str, int]) -> list[str]:
    """机械检查显式声明的必填记号（如原注号、缺口记号）是否齐全。"""
    missing: list[str] = []
    for marker, min_count in required_markers.items():
        if content.count(marker) < min_count:
            missing.append(f"缺少规定记号 {marker!r}（需要至少 {min_count} 处）")
    return missing


def _validate_itemized(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
) -> ParsedResponse:
    expected_map = {u.unit_id: u for u in expected_units}
    expected_order = [u.unit_id for u in expected_units]
    id_key = spec.id_field
    content_key = spec.content_field
    format_errors: list[str] = []
    out_of_scope: list[str] = []
    conflicting: list[str] = []
    invalid_reasons: dict[str, str] = {}
    valid_items: dict[str, dict[str, Any]] = {}

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=list(expected_order),
            format_errors=["回件为空，缺少规定 JSON 对象"],
        )

    is_complete_json = False
    entries: list[Any] = []

    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            format_errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        format_errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        top_keys = set(parsed_obj.keys())
        allowed_top = set(spec.top_level_fields)
        if top_keys != allowed_top:
            format_errors.append(
                f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(top_keys)}"
            )
            is_complete_json = False
        elif parsed_obj.get(spec.kind_field) != spec.response_kind:
            format_errors.append(
                f"{spec.kind_field} 字段不匹配：期望 {spec.response_kind!r}，实际 {parsed_obj.get(spec.kind_field)!r}"
            )
            is_complete_json = False
        elif not isinstance(parsed_obj.get(spec.envelope_field), list):
            format_errors.append(f"字段 {spec.envelope_field!r} 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj[spec.envelope_field]
    elif parsed_obj is not None:
        format_errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, spec.envelope_field)

    required_keys = set(spec.required_entry_fields)
    allowed_keys = required_keys | set(spec.optional_entry_fields)
    seen_payloads: dict[str, list[str]] = {}
    candidate_items: dict[str, dict[str, Any]] = {}

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            format_errors.append(f"第 {idx} 项不是 JSON 对象")
            continue
        entry_keys = set(entry.keys())
        if not required_keys.issubset(entry_keys) or not entry_keys.issubset(allowed_keys):
            format_errors.append(
                f"第 {idx} 项字段名不合规定：期望必填 {sorted(required_keys)}，实际 {sorted(entry_keys)}"
            )
            continue
        uid = entry.get(id_key)
        content = entry.get(content_key)
        if not isinstance(uid, str) or not uid.strip():
            format_errors.append(f"第 {idx} 项 {id_key} 必须为非空字符串")
            continue
        if uid not in expected_map:
            if uid not in out_of_scope:
                out_of_scope.append(uid)
            format_errors.append(f"身份 {uid!r} 不属于本批派工范围，已拒收")
            continue
        if not isinstance(content, str) or not content.strip():
            invalid_reasons[uid] = f"{content_key} 不能为空或纯空白"
            format_errors.append(f"身份 {uid!r} 的 {content_key} 为空")
            continue
        marker_errors = _check_required_markers(content, expected_map[uid].required_markers)
        if marker_errors:
            invalid_reasons[uid] = "；".join(marker_errors)
            format_errors.append(f"身份 {uid!r}：" + invalid_reasons[uid])
            continue

        # 完整保留全部登记的必填与可选字段（不再静默丢弃 optional_entry_fields）
        normalized: dict[str, Any] = {k: entry[k] for k in spec.required_entry_fields}
        for opt_k in spec.optional_entry_fields:
            if opt_k in entry:
                normalized[opt_k] = entry[opt_k]

        canonical_sig = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        seen_payloads.setdefault(uid, []).append(canonical_sig)
        candidate_items[uid] = normalized

    for uid, sigs in seen_payloads.items():
        if uid in invalid_reasons:
            continue
        if len(set(sigs)) > 1:
            conflicting.append(uid)
            invalid_reasons[uid] = "同一身份交回多份互不相同的内容，无法自动择一"
            format_errors.append(f"身份 {uid!r} 重复交回互不相同的内容")
            continue
        valid_items[uid] = candidate_items[uid]

    missing_unit_ids = [uid for uid in expected_order if uid not in valid_items]
    if missing_unit_ids:
        format_errors.append(f"尚缺单位：{missing_unit_ids}")

    is_complete_format = (
        is_complete_json
        and not truncated
        and not format_errors
        and not missing_unit_ids
        and not out_of_scope
        and not conflicting
        and not invalid_reasons
    )

    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        valid_items=valid_items,
        missing_unit_ids=missing_unit_ids,
        invalid_unit_reasons=invalid_reasons,
        out_of_scope_ids=out_of_scope,
        conflicting_ids=conflicting,
        format_errors=format_errors,
    )


def _validate_findings(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
) -> ParsedResponse:
    expected_ids = {u.unit_id for u in expected_units}
    id_key = spec.id_field
    issue_key = spec.content_field
    format_errors: list[str] = []
    out_of_scope: list[str] = []
    valid_findings: list[dict[str, Any]] = []

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=["回件为空，不能等同于没有疑问"],
        )

    is_complete_json = False
    entries: list[Any] = []
    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            format_errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        format_errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        top_keys = set(parsed_obj.keys())
        allowed_top = set(spec.top_level_fields)
        if top_keys != allowed_top:
            format_errors.append(
                f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(top_keys)}"
            )
            is_complete_json = False
            if isinstance(parsed_obj.get(spec.envelope_field), list):
                entries = parsed_obj[spec.envelope_field]
        elif parsed_obj.get(spec.kind_field) != spec.response_kind:
            format_errors.append(
                f"{spec.kind_field} 字段不匹配：期望 {spec.response_kind!r}，实际 {parsed_obj.get(spec.kind_field)!r}"
            )
            is_complete_json = False
        elif not isinstance(parsed_obj.get(spec.envelope_field), list):
            format_errors.append(f"字段 {spec.envelope_field!r} 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj[spec.envelope_field]
    elif parsed_obj is not None:
        format_errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, spec.envelope_field)

    required_keys = set(spec.required_entry_fields)
    allowed_keys = required_keys | set(spec.optional_entry_fields)

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            format_errors.append(f"第 {idx} 条疑问不是 JSON 对象")
            is_complete_json = False
            continue
        entry_keys = set(entry.keys())
        if not required_keys.issubset(entry_keys) or not entry_keys.issubset(allowed_keys):
            format_errors.append(
                f"第 {idx} 条疑问字段不合规定：期望 {sorted(required_keys)}，实际 {sorted(entry_keys)}"
            )
            is_complete_json = False
            continue
        tid = entry.get(id_key)
        issue = entry.get(issue_key)
        if not isinstance(tid, str) or not tid.strip():
            format_errors.append(f"第 {idx} 条疑问 {id_key} 必须为非空字符串")
            is_complete_json = False
            continue
        if tid not in expected_ids:
            if tid not in out_of_scope:
                out_of_scope.append(tid)
            format_errors.append(f"疑问指向的身份 {tid!r} 不属于本批范围，已拒收")
            is_complete_json = False
            continue
        if not isinstance(issue, str) or not issue.strip():
            format_errors.append(f"第 {idx} 条疑问 {issue_key} 不能为空")
            is_complete_json = False
            continue
        normalized_f: dict[str, Any] = {k: entry[k] for k in spec.required_entry_fields}
        for opt_k in spec.optional_entry_fields:
            if opt_k in entry:
                normalized_f[opt_k] = entry[opt_k]
        valid_findings.append(normalized_f)

    is_complete_format = is_complete_json and not truncated and not format_errors and not out_of_scope

    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        findings=valid_findings,
        out_of_scope_ids=out_of_scope,
        format_errors=format_errors,
    )


def _validate_whole(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
) -> ParsedResponse:
    if len(expected_units) != 1:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=[f"整件交工序期望 1 个目标单位，实际为 {len(expected_units)}"],
        )
    expected = expected_units[0]
    id_key = spec.id_field
    content_key = spec.content_field
    format_errors: list[str] = []
    out_of_scope: list[str] = []
    salvaged_draft: dict[str, Any] | None = None

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[expected.unit_id],
            format_errors=["回件为空，缺少规定 JSON 对象"],
        )

    decoder = json.JSONDecoder()
    is_complete_json = False
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            format_errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        format_errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False
        salvaged_draft = {id_key: expected.unit_id, "partial_raw": stripped}

    if not isinstance(parsed_obj, dict):
        if parsed_obj is not None:
            format_errors.append("顶层必须是 JSON 对象")
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[expected.unit_id],
            salvaged_draft=salvaged_draft,
            format_errors=format_errors,
        )

    required_keys = {spec.kind_field} | set(spec.required_entry_fields)
    allowed_keys = required_keys | set(spec.optional_entry_fields)
    actual_keys = set(parsed_obj.keys())
    if not required_keys.issubset(actual_keys) or not actual_keys.issubset(allowed_keys):
        format_errors.append(
            f"字段不合规定：期望必填 {sorted(required_keys)}，可选 {sorted(spec.optional_entry_fields)}，实际 {sorted(actual_keys)}"
        )
        is_complete_json = False
    if parsed_obj.get(spec.kind_field) != spec.response_kind:
        format_errors.append(
            f"{spec.kind_field} 字段不匹配：期望 {spec.response_kind!r}，实际 {parsed_obj.get(spec.kind_field)!r}"
        )
        is_complete_json = False

    tid = parsed_obj.get(id_key)
    content = parsed_obj.get(content_key)

    if not isinstance(tid, str) or not tid.strip():
        format_errors.append(f"{id_key} 必须为非空字符串")
        is_complete_json = False
    elif tid != expected.unit_id:
        out_of_scope.append(tid)
        format_errors.append(f"{id_key} 不匹配：期望 {expected.unit_id!r}，实际 {tid!r}")
        is_complete_json = False

    if not isinstance(content, str) or not content.strip():
        format_errors.append(f"{content_key} 不能为空或纯空白")
        is_complete_json = False
    else:
        marker_errors = _check_required_markers(content, expected.required_markers)
        if marker_errors:
            format_errors.extend(marker_errors)
            is_complete_json = False

    for list_field, req_subkeys in spec.optional_list_item_fields:
        if list_field in spec.optional_entry_fields and parsed_obj.get(list_field) is not None:
            list_val = parsed_obj.get(list_field)
            if not isinstance(list_val, list):
                format_errors.append(f"{list_field} 必须为列表")
                is_complete_json = False
            else:
                req_sub_set = set(req_subkeys)
                for r_idx, rel in enumerate(list_val):
                    if not isinstance(rel, dict) or not req_sub_set.issubset(rel.keys()):
                        format_errors.append(
                            f"{list_field}[{r_idx}] 缺少规定键 {'/'.join(req_subkeys)}"
                        )
                        is_complete_json = False

    if not is_complete_json or truncated or format_errors:
        if isinstance(tid, str) and tid == expected.unit_id and isinstance(content, str) and content.strip():
            salvaged_draft = {k: parsed_obj[k] for k in spec.required_entry_fields if k in parsed_obj}
            for opt_k in spec.optional_entry_fields:
                if opt_k in parsed_obj:
                    salvaged_draft[opt_k] = parsed_obj[opt_k]
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[expected.unit_id],
            out_of_scope_ids=out_of_scope,
            salvaged_draft=salvaged_draft,
            format_errors=format_errors or (["回件被截断，整件不算办完"] if truncated else ["回件不完整"]),
        )

    valid_payload: dict[str, Any] = {k: parsed_obj[k] for k in spec.required_entry_fields}
    for opt_k in spec.optional_entry_fields:
        if opt_k in parsed_obj and parsed_obj[opt_k] is not None:
            valid_payload[opt_k] = parsed_obj[opt_k]

    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=True,
        valid_items={expected.unit_id: valid_payload},
        format_errors=[],
    )


def _contains_unencodable_surrogate(obj: Any) -> bool:
    """递归检查任意文本或 JSON 解码对象中是否含无法按 UTF-8 存库的孤立代理项字符。

    U+0000 一并算坏字：它存得进库，可是进不了网页，收下以后整本书会卡在出网页上，读者也改不到它。
    """
    if isinstance(obj, str):
        if "\x00" in obj:
            return True
        try:
            obj.encode("utf-8")
            return False
        except UnicodeEncodeError:
            return True
    if isinstance(obj, dict):
        return any(
            _contains_unencodable_surrogate(k) or _contains_unencodable_surrogate(v)
            for k, v in obj.items()
        )
    if isinstance(obj, (list, tuple)):
        return any(_contains_unencodable_surrogate(item) for item in obj)
    return False


def _is_valid_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_valid_unit_coord(value: Any) -> bool:
    """先验类型与 [0, 1] 范围再做转换，防止超大整数（如 10**400）转 float 抛 OverflowError。"""
    if not _is_valid_number(value):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return 0 <= value <= 1


def _validate_box_list(value: Any, label: str) -> str | None:
    """校验 [左, 上, 右, 下] 比例框：四个 0..1 的数，左 < 右，上 < 下。"""
    if not isinstance(value, list) or len(value) != 4:
        return f"{label} 必须为长度 4 的数值列表 [左, 上, 右, 下]"
    if not all(_is_valid_number(v) for v in value):
        return f"{label} 的四个坐标必须均为数值"
    if not all(_is_valid_unit_coord(v) for v in value):
        return f"{label} 必须满足 0 <= 左 < 右 <= 1 且 0 <= 上 < 下 <= 1"
    x1, y1, x2, y2 = (float(v) for v in value)
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        return f"{label} 必须满足 0 <= 左 < 右 <= 1 且 0 <= 上 < 下 <= 1"
    return None


def _validate_zoom_request_obj(
    value: Any, required_fields: set[str] | None = None
) -> str | None:
    """校验放大请求对象（字段集合取自步骤定义 nested_field_specs），左 < 右，上 < 下。"""
    if not isinstance(value, dict):
        return "zoom_request 必须为对象或 null"
    required = required_fields if required_fields else {"x1", "y1", "x2", "y2", "reason"}
    if set(value.keys()) != required:
        return f"zoom_request 字段不合规定：期望 {sorted(required)}，实际 {sorted(value.keys())}"
    for k in ("x1", "y1", "x2", "y2"):
        if not _is_valid_number(value[k]):
            return f"zoom_request.{k} 必须为数值"
        if not _is_valid_unit_coord(value[k]):
            return "zoom_request 坐标必须满足 0 <= x1 < x2 <= 1 且 0 <= y1 < y2 <= 1"
    x1, y1, x2, y2 = float(value["x1"]), float(value["y1"]), float(value["x2"]), float(value["y2"])
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        return "zoom_request 坐标必须满足 0 <= x1 < x2 <= 1 且 0 <= y1 < y2 <= 1"
    if not isinstance(value["reason"], str):
        return "zoom_request.reason 必须为字符串"
    return None


def _parse_single_json_object(
    raw_text: str, truncated: bool
) -> tuple[dict[str, Any] | None, str, bool, list[str]]:
    """宽容剥离外包装后解析顶层单个 JSON 对象，返回 (parsed_obj, stripped, is_complete_json, errors)。"""
    errors: list[str] = []
    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return None, "", False, ["回件为空，缺少规定 JSON 对象"]
    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete = False
        else:
            is_complete = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        return None, stripped, False, [f"JSON 未闭合或语法错误：{msg}"]
    if not isinstance(parsed_obj, dict):
        return None, stripped, False, ["顶层必须是 JSON 对象"]
    return parsed_obj, stripped, is_complete, errors


def _validate_seam_observe(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
) -> ParsedResponse:
    if len(expected_units) != 1:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=[f"接续观察期望 1 道页界单位，实际为 {len(expected_units)}"],
        )
    unit = expected_units[0]
    parsed_obj, stripped, is_complete, errors = _parse_single_json_object(raw_text, truncated)
    if parsed_obj is None:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[unit.unit_id],
            salvaged_draft={"boundary_id": unit.unit_id, "partial_raw": stripped} if stripped else None,
            format_errors=errors,
        )

    allowed_top = set(spec.top_level_fields)
    if set(parsed_obj.keys()) != allowed_top:
        errors.append(f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}")
        is_complete = False

    seams_val = parsed_obj.get(spec.envelope_field)
    if not isinstance(seams_val, list):
        errors.append(f"字段 {spec.envelope_field!r} 必须为列表")
        is_complete = False
        seams_val = []

    req_entry = set(spec.required_entry_fields)
    role_set = set(BLOCK_ROLES)
    join_set = set(JOIN_MODES)
    normalized_seams: list[dict[str, Any]] = []
    for idx, item in enumerate(seams_val):
        if not isinstance(item, dict):
            errors.append(f"seams[{idx}] 必须为 JSON 对象")
            is_complete = False
            continue
        if set(item.keys()) != req_entry:
            errors.append(
                f"seams[{idx}] 字段不匹配：期望 {sorted(req_entry)}，实际 {sorted(item.keys())}"
            )
            is_complete = False
            continue
        for str_k in ("prev_pos", "prev_tail", "next_pos", "next_head"):
            if not isinstance(item[str_k], str) or not item[str_k].strip():
                errors.append(f"seams[{idx}].{str_k} 必须为非空字符串")
                is_complete = False
        for role_k in ("prev_role", "next_role"):
            if not isinstance(item[role_k], str) or item[role_k] not in role_set:
                errors.append(f"seams[{idx}].{role_k} 非法：{item[role_k]!r}")
                is_complete = False
        if not isinstance(item["join_mode"], str) or item["join_mode"] not in join_set:
            errors.append(f"seams[{idx}].join_mode 非法：{item['join_mode']!r}")
            is_complete = False
        normalized_seams.append({k: item[k] for k in spec.required_entry_fields})

    if not is_complete or truncated or errors:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[unit.unit_id],
            salvaged_draft={"boundary_id": unit.unit_id, "partial_raw": stripped},
            format_errors=errors or ["回件不完整或被截断"],
        )

    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=True,
        valid_items={unit.unit_id: {"seams": normalized_seams}},
        format_errors=[],
    )


def _validate_transcribe(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
    step_no: int = 1,
    step_context: dict[str, Any] | None = None,
) -> ParsedResponse:
    if len(expected_units) != 1:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=[f"照录期望 1 页单位，实际为 {len(expected_units)}"],
        )
    unit = expected_units[0]
    parsed_obj, stripped, is_complete, errors = _parse_single_json_object(raw_text, truncated)
    if parsed_obj is None:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[unit.unit_id],
            salvaged_draft={"page_id": unit.unit_id, "partial_raw": stripped} if stripped else None,
            format_errors=errors,
        )

    allowed_top = set(spec.top_level_fields)
    if set(parsed_obj.keys()) != allowed_top:
        errors.append(f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}")
        is_complete = False

    blocks_val = parsed_obj.get("blocks")
    blank_val = parsed_obj.get("blank")
    zoom_val = parsed_obj.get("zoom_request")
    seam_doubts_val = parsed_obj.get("seam_doubts")

    step_spec = spec.get_step_spec(step_no)
    zoom_req_fields = step_spec.get_nested_fields("zoom_request") if step_spec else None
    seam_doubt_fields = step_spec.get_nested_fields("seam_doubts") if step_spec else {"seam_id", "note"}

    if not isinstance(blocks_val, list):
        errors.append("blocks 必须为列表")
        is_complete = False
        blocks_val = []
    if not isinstance(blank_val, bool):
        errors.append("blank 必须为布尔值")
        is_complete = False
    if zoom_val is not None:
        z_err = _validate_zoom_request_obj(zoom_val, required_fields=zoom_req_fields)
        if z_err is not None:
            errors.append(z_err)
            is_complete = False
    if not isinstance(seam_doubts_val, list):
        errors.append("seam_doubts 必须为列表")
        is_complete = False
        seam_doubts_val = []

    # 校验 seam_doubts 结构（字段集合取自步骤定义，只认骑缝号和非空 note，不判断文字意思）
    normalized_seam_doubts: list[dict[str, str]] = []
    doubted_seam_ids: set[str] = set()
    for idx, sd in enumerate(seam_doubts_val):
        if not isinstance(sd, dict) or set(sd.keys()) != seam_doubt_fields:
            errors.append(f"seam_doubts[{idx}] 必须仅包含 {sorted(seam_doubt_fields)}")
            is_complete = False
            continue
        if not isinstance(sd["seam_id"], str) or not sd["seam_id"].strip():
            errors.append(f"seam_doubts[{idx}].seam_id 必须为非空字符串")
            is_complete = False
            continue
        if not isinstance(sd["note"], str) or not sd["note"].strip():
            errors.append(f"seam_doubts[{idx}].note 必须为非空字符串")
            is_complete = False
            continue
        doubted_seam_ids.add(sd["seam_id"])
        normalized_seam_doubts.append({"seam_id": sd["seam_id"], "note": sd["note"]})

    # 从实际发送给本页的材料取半章/骑缝清单；即使在放大请求步，seam_doubts 也不许捏造骑缝号
    expected_stamps = list((step_context or {}).get("expected_stamps") or [])
    expected_by_stamp: dict[str, dict[str, str]] = {}
    expected_seam_ids: set[str] = set()
    for es in expected_stamps:
        sid = str(es["stamp_id"])
        seam_id = str(es["seam_id"])
        expected_seam_ids.add(seam_id)
        expected_by_stamp[sid] = {
            "seam_id": seam_id,
            "stamp_id": sid,
            "position": str(es.get("position") or ""),
        }

    for doubted_sid in sorted(doubted_seam_ids):
        if doubted_sid not in expected_seam_ids:
            errors.append(f"seam_doubts 捏造了未发给本页的骑缝号：{doubted_sid!r}")
            is_complete = False

    # 三种正常交件形态：有块、整页空白、要求放大
    has_blocks = len(blocks_val) > 0
    is_zoom_step = (not has_blocks) and (blank_val is False) and (zoom_val is not None)
    is_blank_page = (not has_blocks) and (blank_val is True) and (zoom_val is None)
    is_normal_blocks = has_blocks and (blank_val is False) and (zoom_val is None)

    if not (is_normal_blocks or is_blank_page or is_zoom_step):
        errors.append(
            "照录交件不符合三种合法形态之一（有块且 blank=false 无放大 / 无块且 blank=true 无放大 / 无块且 blank=false 有放大）"
        )
        is_complete = False

    if is_zoom_step and step_no >= spec.max_steps:
        errors.append("照录只许放大一次，拿到局部图后再次要求放大按形式坏件办")
        is_complete = False

    # 放大请求中间步：不查最终落印，但已校验过 seam_doubts 的骑缝号范围，合格则返还中间回件留底
    if is_zoom_step and is_complete and not truncated and not errors:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=True,
            is_intermediate_step=True,
            intermediate_payload={
                "blocks": [],
                "blank": False,
                "zoom_request": dict(zoom_val),
                "seam_doubts": normalized_seam_doubts,
            },
            format_errors=[],
        )

    # 最终照录：逐块校验字段、label 唯一性、belongs_to 引用、图块 box、禁止自编缺口号、半章落印
    req_block_keys = set(spec.required_entry_fields)
    role_set = set(BLOCK_ROLES)
    seen_labels: set[str] = set()
    normalized_blocks: list[dict[str, Any]] = []
    block_belongs_checks: list[tuple[int, list[str]]] = []
    placed_stamps: list[tuple[str, str]] = []  # (position: "head"|"tail", stamp_id)

    for idx, blk in enumerate(blocks_val):
        if not isinstance(blk, dict):
            errors.append(f"blocks[{idx}] 必须为 JSON 对象")
            is_complete = False
            continue
        if set(blk.keys()) != req_block_keys:
            errors.append(
                f"blocks[{idx}] 字段不匹配：期望 {sorted(req_block_keys)}，实际 {sorted(blk.keys())}"
            )
            is_complete = False
            continue
        lbl = blk["label"]
        if not isinstance(lbl, str) or not lbl.strip():
            errors.append(f"blocks[{idx}].label 必须为非空字符串")
            is_complete = False
        elif lbl in seen_labels:
            errors.append(f"本页内块号 label 重复：{lbl!r}")
            is_complete = False
        else:
            seen_labels.add(lbl)

        role = blk["role"]
        if not isinstance(role, str) or role not in role_set:
            errors.append(f"blocks[{idx}].role 非法：{role!r}")
            is_complete = False
        if not isinstance(blk["text"], str):
            errors.append(f"blocks[{idx}].text 必须为字符串")
            is_complete = False
        else:
            if invented := sorted(set(re.findall(r"\[\[注:U\d{4,}\]\]", blk["text"]))):
                errors.append(f"blocks[{idx}].text 里的注号要照原书印的写，不许写成段号：{invented}")
                is_complete = False
            bad_gaps = find_numbered_or_malformed_gap_markers(blk["text"])
            if bad_gaps:
                errors.append(
                    f"blocks[{idx}].text 禁止模型自编缺口号（请使用【此处识别不清晰】）：{bad_gaps}"
                )
                is_complete = False
            bad_notes = find_malformed_note_markers(blk["text"])
            if bad_notes:
                errors.append(
                    f"blocks[{idx}].text 包含格式非法的原注记号（须使用半角冒号且注号非空，如 [[注:3]]）：{bad_notes}"
                )
                is_complete = False
        if not isinstance(blk["pos"], str) or not blk["pos"].strip():
            errors.append(f"blocks[{idx}].pos 必须为非空字符串")
            is_complete = False
        for str_k in ("note_no", "head_stamp", "tail_stamp"):
            if not isinstance(blk[str_k], str):
                errors.append(f"blocks[{idx}].{str_k} 必须为字符串")
                is_complete = False
        belongs = blk["belongs_to"]
        if not isinstance(belongs, list) or not all(isinstance(x, str) and x.strip() for x in belongs):
            errors.append(f"blocks[{idx}].belongs_to 必须为本页块号字符串列表")
            is_complete = False
        else:
            block_belongs_checks.append((idx, list(belongs)))

        box = blk["box"]
        if role == "图":
            b_err = _validate_box_list(box, f"blocks[{idx}].box")
            if b_err is not None:
                errors.append(b_err)
                is_complete = False
        else:
            if box is not None:
                errors.append(f"非图块 blocks[{idx}].box 必须为 null")
                is_complete = False

        if isinstance(blk["head_stamp"], str) and blk["head_stamp"]:
            placed_stamps.append(("head", blk["head_stamp"]))
        if isinstance(blk["tail_stamp"], str) and blk["tail_stamp"]:
            placed_stamps.append(("tail", blk["tail_stamp"]))

        normalized_blocks.append({k: blk[k] for k in spec.required_entry_fields})

    # belongs_to 必须全部指向本页存在的 label
    for idx, refs in block_belongs_checks:
        for ref in refs:
            if ref not in seen_labels:
                errors.append(f"blocks[{idx}].belongs_to 指向本页不存在的块号 {ref!r}")
                is_complete = False

    # 逐枚核对发给本页的半章落印（仅最终交件检查；放大步豁免落印但已在前面核对过骑缝号）
    if is_normal_blocks or is_blank_page:
        counts_by_stamp: dict[str, int] = {}
        for pos_kind, sid in placed_stamps:
            if sid not in expected_by_stamp:
                errors.append(f"捏造了未发给本页的半章号：{sid!r}")
                is_complete = False
                continue
            exp_pos = expected_by_stamp[sid]["position"]
            if exp_pos and pos_kind != exp_pos:
                errors.append(f"半章 {sid!r} 落错头尾位置：期望 {exp_pos}，实际 {pos_kind}")
                is_complete = False
            counts_by_stamp[sid] = counts_by_stamp.get(sid, 0) + 1

        for sid, cnt in counts_by_stamp.items():
            if cnt > 1:
                errors.append(f"半章 {sid!r} 在本页重复落印 {cnt} 次")
                is_complete = False

        for sid, info in expected_by_stamp.items():
            if counts_by_stamp.get(sid, 0) == 0:
                # 没落但 seam_doubts 里写了对应骑缝号的，照收留疑；否则形式坏件
                if info["seam_id"] not in doubted_seam_ids:
                    errors.append(f"收到的半章 {sid!r}（骑缝 {info['seam_id']!r}）未落印且未在 seam_doubts 质疑")
                    is_complete = False

    if not is_complete or truncated or errors:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=[unit.unit_id],
            salvaged_draft={"page_id": unit.unit_id, "partial_raw": stripped},
            format_errors=errors or ["照录回件不完整或被截断"],
        )

    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=True,
        valid_items={
            unit.unit_id: {
                "blocks": normalized_blocks,
                "blank": blank_val,
                "zoom_request": None,
                "seam_doubts": normalized_seam_doubts,
            }
        },
        format_errors=[],
    )


def _validate_proofread(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
    step_no: int = 1,
    step_context: dict[str, Any] | None = None,
) -> ParsedResponse:
    if len(expected_units) != 1:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=[f"对校期望 1 页单位，实际为 {len(expected_units)}"],
        )
    unit = expected_units[0]
    step_spec = spec.get_step_spec(step_no)
    assert step_spec is not None

    if step_no == 1:
        parsed_obj, stripped, is_complete, errors = _parse_single_json_object(raw_text, truncated)
        if parsed_obj is None:
            return ParsedResponse(
                process_name=spec.name,
                is_complete_format=False,
                missing_unit_ids=[unit.unit_id],
                format_errors=errors,
            )
        allowed_top = set(step_spec.top_level_fields)
        if set(parsed_obj.keys()) != allowed_top:
            errors.append(
                f"对校第一步顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}"
            )
            is_complete = False
        if parsed_obj.get("status") != "已看完":
            errors.append(f"对校第一步 status 必须为 '已看完'，实际为 {parsed_obj.get('status')!r}")
            is_complete = False
        if not isinstance(parsed_obj.get("notes"), str):
            errors.append("对校第一步 notes 必须为字符串")
            is_complete = False

        if not is_complete or truncated or errors:
            return ParsedResponse(
                process_name=spec.name,
                is_complete_format=False,
                missing_unit_ids=[unit.unit_id],
                format_errors=errors or ["对校第一步回件不完整"],
            )
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=True,
            is_intermediate_step=True,
            intermediate_payload={"status": "已看完", "notes": parsed_obj["notes"]},
            format_errors=[],
        )

    # 第二步：交疑问（空列表合法；截断/不完整时提取已闭合的合法疑问）
    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=["对校第二步回件为空，不能等同于没有疑问"],
        )

    errors: list[str] = []
    out_of_scope: list[str] = []
    valid_findings: list[dict[str, Any]] = []
    is_complete_json = False
    entries: list[Any] = []

    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        allowed_top = set(step_spec.top_level_fields)
        if set(parsed_obj.keys()) != allowed_top:
            errors.append(
                f"对校第二步顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}"
            )
            is_complete_json = False
            if isinstance(parsed_obj.get("doubts"), list):
                entries = parsed_obj["doubts"]
        elif not isinstance(parsed_obj.get("doubts"), list):
            errors.append("字段 'doubts' 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj["doubts"]
    elif parsed_obj is not None:
        errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, "doubts")

    # 对校认哪些段号，一律从实际发给它看的底本 draft_segments 里取，不另报一份
    draft_segs = (step_context or {}).get("draft_segments") or []
    allowed_seg_ids = {
        seg["segment_id"]
        for seg in draft_segs
        if isinstance(seg, dict) and isinstance(seg.get("segment_id"), str) and seg["segment_id"].strip()
    }
    req_keys = set(step_spec.required_entry_fields)
    pos_set = set(PROOFREAD_POSITIONS)

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"第 {idx} 条疑问不是 JSON 对象")
            is_complete_json = False
            continue
        if set(entry.keys()) != req_keys:
            errors.append(
                f"第 {idx} 条疑问字段不合规定：期望 {sorted(req_keys)}，实际 {sorted(entry.keys())}"
            )
            is_complete_json = False
            continue
        seg_id = entry["segment_id"]
        quote = entry["quote"]
        pos = entry["position"]
        issue = entry["issue"]
        evidence = entry["evidence"]

        if not isinstance(seg_id, str) or not seg_id.strip():
            errors.append(f"第 {idx} 条疑问 segment_id 必须为非空字符串")
            is_complete_json = False
            continue
        if not isinstance(quote, str):
            errors.append(f"第 {idx} 条疑问 quote 必须为字符串")
            is_complete_json = False
            continue
        if not isinstance(pos, str) or pos not in pos_set:
            errors.append(f"第 {idx} 条疑问 position 非法：{pos!r}")
            is_complete_json = False
            continue
        if pos == "这段之后" and quote != "":
            errors.append(f"第 {idx} 条疑问 position 为 '这段之后'（整段漏掉）时 quote 必须为空串")
            is_complete_json = False
            continue
        if not isinstance(issue, str) or not issue.strip():
            errors.append(f"第 {idx} 条疑问 issue 不能为空")
            is_complete_json = False
            continue
        if not isinstance(evidence, str) or not evidence.strip():
            errors.append(f"第 {idx} 条疑问 evidence 不能为空")
            is_complete_json = False
            continue

        # 派工单位是页，疑问引用的是本次提供的底本段号（整段遗漏允许 __START__）
        if seg_id == PROOFREAD_START_MARKER:
            if pos != "这段之后":
                errors.append(f"第 {idx} 条疑问使用 {PROOFREAD_START_MARKER!r} 时 position 必须为 '这段之后'")
                is_complete_json = False
                continue
        elif seg_id not in allowed_seg_ids:
            if seg_id not in out_of_scope:
                out_of_scope.append(seg_id)
            errors.append(f"疑问指向的段号 {seg_id!r} 不在本次提供的底本段号中，已拒收")
            is_complete_json = False
            continue

        valid_findings.append({k: entry[k] for k in step_spec.required_entry_fields})

    is_complete_format = is_complete_json and not truncated and not errors and not out_of_scope
    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        findings=valid_findings,
        out_of_scope_ids=out_of_scope,
        format_errors=errors,
    )


def _validate_review_common(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
    *,
    validate_action_entry: Callable[[int, dict[str, Any]], tuple[dict[str, Any] | None, list[str]]],
) -> ParsedResponse:
    """读页复看与译文复看共用的收件检查：按疑问号核对交齐、按结论保存、冲突全作废重问。"""
    expected_ids = {u.unit_id for u in expected_units}
    expected_order = [u.unit_id for u in expected_units]
    errors: list[str] = []
    out_of_scope: list[str] = []
    conflicting: list[str] = []
    invalid_reasons: dict[str, str] = {}

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=list(expected_order),
            format_errors=["回件为空，缺少规定 JSON 对象"],
        )

    is_complete_json = False
    entries: list[Any] = []
    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        allowed_top = set(spec.top_level_fields)
        if set(parsed_obj.keys()) != allowed_top:
            errors.append(
                f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}"
            )
            is_complete_json = False
            if isinstance(parsed_obj.get("decisions"), list):
                entries = parsed_obj["decisions"]
        elif not isinstance(parsed_obj.get("decisions"), list):
            errors.append("字段 'decisions' 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj["decisions"]
    elif parsed_obj is not None:
        errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, "decisions")

    # 第一遍：先把每条结论里认得出的在批疑问号全部登记（防止 [B, null] 因含 null 被提前跳过而漏判冲突）
    entry_infos: list[dict[str, Any]] = []
    doubt_appearances: dict[str, list[int]] = {}
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"decisions[{idx}] 不是 JSON 对象")
            continue
        raw_dids = entry.get("doubt_ids")
        if isinstance(raw_dids, str):
            errors.append(f"decisions[{idx}].doubt_ids 必须为非空字符串列表，不能写成单个字符串")
            if raw_dids.strip():
                if raw_dids in expected_ids:
                    # 写的正好是在批的疑问号，也要登记参与冲突核对
                    doubt_appearances.setdefault(raw_dids, []).append(idx)
                    invalid_reasons[raw_dids] = "结论 doubt_ids 写成字符串而非列表"
                elif raw_dids not in out_of_scope:
                    out_of_scope.append(raw_dids)
            continue
        if not isinstance(raw_dids, list) or not raw_dids:
            errors.append(f"decisions[{idx}].doubt_ids 必须为非空字符串列表")
            continue

        recognizable_in_scope: list[str] = []
        oos: list[str] = []
        seen_valid_str: set[str] = set()
        has_invalid_elem = False
        has_dup_in_entry = False
        for elem in raw_dids:
            if not isinstance(elem, str) or not elem.strip():
                has_invalid_elem = True
                continue
            if elem in seen_valid_str:
                has_dup_in_entry = True
            else:
                seen_valid_str.add(elem)
            if elem in expected_ids:
                if elem not in recognizable_in_scope:
                    recognizable_in_scope.append(elem)
            else:
                if elem not in oos:
                    oos.append(elem)

        # 无论该条随后合不合格，先登记其所有可识别的在批疑问号，确保冲突必被捕获
        for d in recognizable_in_scope:
            doubt_appearances.setdefault(d, []).append(idx)

        if has_invalid_elem:
            errors.append(f"decisions[{idx}].doubt_ids 包含非字符串或空字符串元素")
            for d in recognizable_in_scope:
                invalid_reasons[d] = "结论 doubt_ids 包含非法元素"
            continue

        if has_dup_in_entry:
            errors.append(f"decisions[{idx}].doubt_ids 内部存在重复疑问号")
            for d in recognizable_in_scope:
                invalid_reasons[d] = "结论内 doubt_ids 重复"
            continue

        if oos:
            for d in oos:
                if d not in out_of_scope:
                    out_of_scope.append(d)
            errors.append(f"decisions[{idx}] 包含范围外疑问号：{oos}")
            for d in recognizable_in_scope:
                invalid_reasons[d] = f"结论混入范围外疑问号 {oos}"
            continue

        normalized, entry_errs = validate_action_entry(idx, entry)
        if entry_errs or normalized is None:
            msg = "；".join(entry_errs) or "结论字段不合规定"
            errors.append(f"decisions[{idx}]：{msg}")
            for d in raw_dids:
                invalid_reasons[d] = msg
            entry_infos.append({"idx": idx, "doubt_ids": list(raw_dids), "normalized": None})
        else:
            entry_infos.append({"idx": idx, "doubt_ids": list(raw_dids), "normalized": normalized})

    # 第二遍：冲突检测（同一疑问号出现在不止一条结论里，凡是沾到冲突的结论都作废）
    conflicted_entry_indices: set[int] = set()
    for did, idxs in doubt_appearances.items():
        if len(idxs) > 1:
            if did not in conflicting:
                conflicting.append(did)
            conflicted_entry_indices.update(idxs)
            errors.append(f"疑问号 {did!r} 出现在多条结论里，沾到冲突的结论全部作废重问")

    decision_records: list[dict[str, Any]] = []
    covered_unit_ids: list[str] = []
    for info in entry_infos:
        idx = info["idx"]
        dids = info["doubt_ids"]
        if idx in conflicted_entry_indices:
            for d in dids:
                invalid_reasons[d] = "沾到冲突结论，作废重问"
            continue
        if info["normalized"] is None:
            continue
        # 按结论为保存单位（由登记处发无碰撞结论号，疑问号单独存成列表）
        decision_id = spec.build_decision_id(dids)
        decision_records.append(
            {
                "decision_id": decision_id,
                "doubt_ids": list(dids),
                "decision": info["normalized"],
            }
        )
        for d in dids:
            if d not in covered_unit_ids:
                covered_unit_ids.append(d)

    covered_set = set(covered_unit_ids)
    missing_unit_ids = [uid for uid in expected_order if uid not in covered_set]
    if missing_unit_ids:
        errors.append(f"尚缺疑问结论：{missing_unit_ids}")

    is_complete_format = (
        is_complete_json
        and not truncated
        and not errors
        and not missing_unit_ids
        and not out_of_scope
        and not conflicting
        and not invalid_reasons
    )
    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        missing_unit_ids=missing_unit_ids,
        invalid_unit_reasons=invalid_reasons,
        out_of_scope_ids=out_of_scope,
        conflicting_ids=conflicting,
        format_errors=errors,
        decision_records=decision_records,
        covered_unit_ids=covered_unit_ids,
    )


def _validate_action_fields_against_step(
    entry: dict[str, Any],
    step_spec: StepSpec,
) -> tuple[ActionFieldRule | None, list[str]]:
    """按步骤定义里的 ActionFieldRule 统一校验复看动作名、必填/可选、条件必填与互斥二选一。"""
    action = entry.get("action")
    if not isinstance(action, str):
        return None, [f"action 非法：{action!r}"]
    rule = step_spec.get_action_rule(action)
    if rule is None:
        return None, [f"action 非法：{action!r}"]

    errs: list[str] = []
    required = set(step_spec.required_entry_fields) | set(rule.required_fields)
    optional = set(rule.optional_fields)

    for cond_field, cond_val, extra_req in rule.conditional_required:
        if entry.get(cond_field) == cond_val:
            required |= set(extra_req)

    if rule.exclusive_required_groups:
        present_groups = [
            grp for grp in rule.exclusive_required_groups if any(k in entry for k in grp)
        ]
        grp_desc = " 与 ".join(str(list(g)) for g in rule.exclusive_required_groups)
        if len(present_groups) > 1:
            errs.append(f"动作 {action!r} 只能在 {grp_desc} 中互斥二选一")
        elif len(present_groups) == 0:
            errs.append(f"动作 {action!r} 必须指明 {grp_desc} 之一")
        else:
            required |= set(present_groups[0])

    if not errs:
        allowed = required | optional
        actual_keys = set(entry.keys())
        missing = sorted(required - actual_keys)
        extra = sorted(actual_keys - allowed)
        if missing:
            errs.append(f"动作 {action!r} 缺少必填字段：{missing}")
        if extra:
            errs.append(f"动作 {action!r} 不允许额外字段：{extra}")

    return rule, errs


def _validate_reading_review_action(
    idx: int,
    entry: dict[str, Any],
    *,
    step_spec: StepSpec,
    allowed_segment_ids: set[str] | None = None,
    allowed_seam_ids: set[str] | None = None,
    is_last_page: bool | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    rule, errs = _validate_action_fields_against_step(entry, step_spec)
    if rule is None:
        return None, errs
    action = rule.action

    # 以下仅做各字段的类型、取值与范围检查；必填/可选/条件必填/互斥二选一均已从 step_spec 统一取完
    if "reason" in entry and not isinstance(entry["reason"], str):
        errs.append("reason 必须为字符串")

    if "insert_role" in entry:
        role = entry["insert_role"]
        if not isinstance(role, str) or role not in BLOCK_ROLES:
            errs.append(f"插入 insert_role 非法：{role!r}")

    if "new_join_mode" in entry:
        njm = entry["new_join_mode"]
        if not isinstance(njm, str) or njm not in REVIEW_JOIN_MODES:
            errs.append(f"改接续 new_join_mode 非法：{njm!r}")

    if "target_unit_id" in entry:
        tid = entry["target_unit_id"]
        if not isinstance(tid, str) or not tid.strip():
            errs.append(f"{action} target_unit_id 必须为非空字符串")
        elif allowed_segment_ids is not None and tid not in allowed_segment_ids:
            errs.append(f"{action} target_unit_id {tid!r} 不在本次提供的底本段号中")

    if "quote" in entry:
        if not isinstance(entry["quote"], str) or not entry["quote"].strip():
            errs.append(f"{action} quote 必须为非空字符串")

    if "replacement" in entry:
        if not isinstance(entry["replacement"], str):
            errs.append(f"{action} replacement 必须为字符串")
        elif "quote" in entry and isinstance(entry["quote"], str):
            errs.extend(check_replacement_gap_markers(entry["quote"], entry["replacement"]))

    if "insert_after_unit_id" in entry:
        after_id = entry["insert_after_unit_id"]
        if not isinstance(after_id, str) or not after_id.strip():
            errs.append("插入 insert_after_unit_id 必须为非空字符串")
        elif (
            allowed_segment_ids is not None
            and after_id != PROOFREAD_START_MARKER
            and after_id not in allowed_segment_ids
        ):
            errs.append(
                f"插入 insert_after_unit_id {after_id!r} 不在本次提供的底本段号中（插在最前用 {PROOFREAD_START_MARKER!r}）"
            )

    if "insert_text" in entry:
        if not isinstance(entry["insert_text"], str):
            errs.append("插入 insert_text 必须为字符串")
        else:
            if entry.get("insert_role") != "图" and not entry["insert_text"].strip():
                errs.append("非图块插入的 insert_text 不能为空")
            bad_gaps = find_numbered_or_malformed_gap_markers(entry["insert_text"])
            if bad_gaps:
                errs.append(f"插入 insert_text 禁止模型自编缺口号：{bad_gaps}")

    if "insert_belongs_to" in entry:
        ib = entry["insert_belongs_to"]
        if not isinstance(ib, list) or not all(isinstance(x, str) and x.strip() for x in ib):
            errs.append("插入 insert_belongs_to 必须为段号字符串列表")
        elif allowed_segment_ids is not None:
            bad_refs = [x for x in ib if x not in allowed_segment_ids]
            if bad_refs:
                errs.append(f"插入 insert_belongs_to 包含不在本次底本中的段号：{bad_refs}")

    if "insert_note_no" in entry:
        note_no = entry["insert_note_no"]
        if not isinstance(note_no, str) or not note_no.strip():
            errs.append("插入原注 insert_note_no 必须为非空字符串")

    if "insert_box" in entry:
        b_err = _validate_box_list(entry["insert_box"], "insert_box")
        if b_err is not None:
            errs.append(b_err)

    if "new_belongs_to" in entry:
        nb = entry["new_belongs_to"]
        if not isinstance(nb, list) or not all(isinstance(x, str) and x.strip() for x in nb):
            errs.append("改归属 new_belongs_to 必须为段号字符串列表")
        elif allowed_segment_ids is not None:
            bad_refs = [x for x in nb if x not in allowed_segment_ids]
            if bad_refs:
                errs.append(f"改归属 new_belongs_to 包含不在本次底本中的段号：{bad_refs}")

    if "target_seam_id" in entry:
        tsid = entry["target_seam_id"]
        if not isinstance(tsid, str) or not tsid.strip():
            errs.append("target_seam_id 必须为非空字符串")
        elif allowed_seam_ids is not None and tsid not in allowed_seam_ids:
            errs.append(f"改接续 target_seam_id {tsid!r} 不在本次提供的骑缝号中")

    if "merge_next_unit_id" in entry:
        mid = entry["merge_next_unit_id"]
        if not isinstance(mid, str) or not mid.strip():
            errs.append("merge_next_unit_id 必须为非空字符串")
        elif allowed_segment_ids is not None and mid not in allowed_segment_ids:
            errs.append(f"改接续 merge_next_unit_id {mid!r} 不在本次提供的底本段号中")
        tid = entry.get("target_unit_id")
        if isinstance(tid, str) and isinstance(mid, str) and tid == mid:
            errs.append("改接续（合并两段）的 target_unit_id 与 merge_next_unit_id 不能相同")

    # 插入必填 insert_page（本页/后一页），末页填后一页是坏件
    if "insert_page" in entry:
        ip = entry["insert_page"]
        if not isinstance(ip, str) or ip not in INSERT_PAGE_CHOICES:
            errs.append(f"插入 insert_page 必须为 {'/'.join(INSERT_PAGE_CHOICES)}")
        elif ip == "后一页" and is_last_page:
            errs.append("末页不能填“后一页”")

    # 复看注号（引文里原有的 [[注:段号]] 照抄，新添只许印刷注号；全角/空/自造段号都是坏件）
    if action == "改字" and "quote" in entry and "replacement" in entry:
        if isinstance(entry["quote"], str) and isinstance(entry["replacement"], str):
            errs.extend(
                check_reading_review_replacement_note_markers(
                    entry["quote"], entry["replacement"], allowed_segment_ids
                )
            )
    if action == "插入" and "insert_text" in entry and isinstance(entry["insert_text"], str):
        errs.extend(
            check_reading_review_insert_note_markers(entry["insert_text"], allowed_segment_ids)
        )

    if errs:
        return None, errs
    return dict(entry), []


def _validate_translation_review_action(
    idx: int,
    entry: dict[str, Any],
    *,
    step_spec: StepSpec,
    allowed_segment_ids: set[str] | None = None,
    doubt_segment_map: dict[str, str] | None = None,
    groups: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    rule, errs = _validate_action_fields_against_step(entry, step_spec)
    if rule is None:
        return None, errs
    action = rule.action
    # 几组疑问合在一张上问的，各组各答：不许一条结论跨着两组，也不许改到别组的段上
    mine = [g for g in groups or [] if set(g["doubt_ids"]) & set(entry.get("doubt_ids", []))]
    if len(mine) > 1:
        errs.append(f"一条结论跨了 {[g['batch'] for g in mine]} 几组，各组要分开答")
    elif mine and "segment_id" in entry and entry["segment_id"] not in mine[0]["segment_ids"]:
        errs.append(f"{action} segment_id {entry['segment_id']!r} 不归 {mine[0]['batch']} 这一组")

    # 以下仅做各字段的类型、取值与范围检查；必填/可选均已从 step_spec 统一取完
    if "segment_id" in entry:
        sid = entry["segment_id"]
        if not isinstance(sid, str) or not sid.strip():
            errs.append(f"{action} segment_id 必须为非空字符串")
        else:
            if allowed_segment_ids is not None and sid not in allowed_segment_ids:
                errs.append(f"{action} segment_id {sid!r} 不在本次提供的段号中")
            if action == "整段重译" and doubt_segment_map is not None:
                mismatched = [
                    (did, doubt_segment_map.get(did))
                    for did in entry.get("doubt_ids", [])
                    if doubt_segment_map.get(did) != sid
                ]
                if mismatched:
                    errs.append(
                        f"整段重译 segment_id={sid!r} 管辖的疑问不全属于该段（不同段的重译须分开交）：{mismatched}"
                    )

    if "quote" in entry:
        if not isinstance(entry["quote"], str) or not entry["quote"].strip():
            errs.append(f"{action} quote 必须为非空字符串")

    if "replacement" in entry:
        if not isinstance(entry["replacement"], str):
            errs.append(f"{action} replacement 必须为字符串")
        elif "quote" in entry and isinstance(entry["quote"], str):
            # 译文里凭空出现没有编号的【此处识别不清晰】，也算添了记号；以后改动译文都用这一条检查。
            mres = check_translation_markers(entry["quote"], entry["replacement"])
            if not mres.ok:
                errs.extend(mres.errors)

    if errs:
        return None, errs
    return dict(entry), []


def _validate_translate(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
) -> ParsedResponse:
    expected_map = {u.unit_id: u for u in expected_units}
    expected_order = [u.unit_id for u in expected_units]
    errors: list[str] = []
    out_of_scope: list[str] = []
    conflicting: list[str] = []
    invalid_reasons: dict[str, str] = {}
    valid_items: dict[str, dict[str, Any]] = {}

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            missing_unit_ids=list(expected_order),
            format_errors=["回件为空，缺少规定 JSON 对象"],
        )

    is_complete_json = False
    entries: list[Any] = []
    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        allowed_top = set(spec.top_level_fields)
        if set(parsed_obj.keys()) != allowed_top:
            errors.append(
                f"顶层字段不匹配：期望 {sorted(allowed_top)}，实际 {sorted(parsed_obj.keys())}"
            )
            is_complete_json = False
            if isinstance(parsed_obj.get(spec.envelope_field), list):
                entries = parsed_obj[spec.envelope_field]
        elif not isinstance(parsed_obj.get(spec.envelope_field), list):
            errors.append(f"字段 {spec.envelope_field!r} 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj[spec.envelope_field]
    elif parsed_obj is not None:
        errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, spec.envelope_field)

    req_keys = set(spec.required_entry_fields)
    seen_payloads: dict[str, list[str]] = {}
    candidate_items: dict[str, dict[str, Any]] = {}

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"segments[{idx}] 不是 JSON 对象")
            continue
        uid = entry.get("segment_id")
        if not isinstance(uid, str) or not uid.strip():
            errors.append(f"segments[{idx}].segment_id 必须为非空字符串")
            continue
        if uid not in expected_map:
            if uid not in out_of_scope:
                out_of_scope.append(uid)
            errors.append(f"段号 {uid!r} 不属于本批翻译范围（如前后文），已拒收")
            continue
        if set(entry.keys()) != req_keys:
            msg = f"段 {uid!r} 字段不合规定：期望 {sorted(req_keys)}，实际 {sorted(entry.keys())}"
            invalid_reasons[uid] = msg
            errors.append(msg)
            continue
        translation = entry["translation"]
        if not isinstance(translation, str) or not translation.strip():
            invalid_reasons[uid] = "translation 不能为空或纯空白"
            errors.append(f"段 {uid!r} 的 translation 为空")
            continue
        new_names = entry["new_names"]
        if not isinstance(new_names, list):
            invalid_reasons[uid] = "new_names 必须为列表"
            errors.append(f"段 {uid!r} 的 new_names 类型不对")
            continue
        step_spec_tr = spec.get_step_spec(1)
        new_name_fields = step_spec_tr.get_nested_fields("new_names") if step_spec_tr else {"source", "translation"}
        names_ok = True
        normalized_names: list[dict[str, str]] = []
        for n_idx, nm in enumerate(new_names):
            if (
                not isinstance(nm, dict)
                or set(nm.keys()) != new_name_fields
                or not isinstance(nm["source"], str)
                or not nm["source"].strip()
                or not isinstance(nm["translation"], str)
                or not nm["translation"].strip()
            ):
                invalid_reasons[uid] = f"new_names[{n_idx}] 必须仅包含非空字符串 {sorted(new_name_fields)}"
                errors.append(f"段 {uid!r}：{invalid_reasons[uid]}")
                names_ok = False
                break
            normalized_names.append({"source": nm["source"], "translation": nm["translation"]})
        if not names_ok:
            continue

        # 翻译收件数记号：严格逐种逐次比对（含原文零记号而译文凭空添记号）
        unit = expected_map[uid]
        source_text = str(unit.payload.get("source_text") or "")
        mres = check_translation_markers(source_text, translation)
        if not mres.ok:
            invalid_reasons[uid] = "；".join(mres.errors)
            errors.append(f"段 {uid!r} 记号核对失败：{invalid_reasons[uid]}")
            continue

        normalized = {
            "segment_id": uid,
            "translation": translation,
            "new_names": normalized_names,
        }
        sig = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        seen_payloads.setdefault(uid, []).append(sig)
        candidate_items[uid] = normalized

    for uid, sigs in seen_payloads.items():
        if uid in invalid_reasons:
            continue
        if len(set(sigs)) > 1:
            conflicting.append(uid)
            invalid_reasons[uid] = "同一段号交回多份互不相同的译文，无法自动择一"
            errors.append(f"段 {uid!r} 重复交回互不相同的译文")
            continue
        valid_items[uid] = candidate_items[uid]

    missing_unit_ids = [uid for uid in expected_order if uid not in valid_items]
    if missing_unit_ids:
        errors.append(f"尚缺段落：{missing_unit_ids}")

    is_complete_format = (
        is_complete_json
        and not truncated
        and not errors
        and not missing_unit_ids
        and not out_of_scope
        and not conflicting
        and not invalid_reasons
    )
    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        valid_items=valid_items,
        missing_unit_ids=missing_unit_ids,
        invalid_unit_reasons=invalid_reasons,
        out_of_scope_ids=out_of_scope,
        conflicting_ids=conflicting,
        format_errors=errors,
    )


def _validate_copyedit(
    spec: ProcessSpec,
    raw_text: str,
    expected_units: list[WorkUnit],
    truncated: bool,
    context: dict[str, Any],
) -> ParsedResponse:
    """两列都可以空。译名疑问那一列是后添的：没有要它的单子（旧单子、重译以后的补查）交了也不收，旧回件没有这一列照样收。"""
    expected_ids = {u.unit_id for u in expected_units}
    errors: list[str] = []
    out_of_scope: list[str] = []
    valid_findings: list[dict[str, Any]] = []

    stripped, unclosed_fence = strip_tolerant_wrapper(raw_text)
    if not stripped:
        return ParsedResponse(
            process_name=spec.name,
            is_complete_format=False,
            format_errors=["校对回件为空，不能等同于没有疑问"],
        )

    is_complete_json = False
    entries: list[Any] = []
    name_entries: Any = []
    decoder = json.JSONDecoder()
    try:
        parsed_obj, end_pos = decoder.raw_decode(stripped)
        trailing = stripped[end_pos:].strip()
        if trailing:
            errors.append("JSON 之后存在未规定的尾随文本/交谈内容")
            is_complete_json = False
        else:
            is_complete_json = not unclosed_fence and not truncated
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        parsed_obj = None
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
        errors.append(f"JSON 未闭合或语法错误：{msg}")
        is_complete_json = False

    if isinstance(parsed_obj, dict):
        allowed_top = set(spec.top_level_fields)
        name_entries = parsed_obj.get("name_doubts", [])
        if not {"doubts"} <= set(parsed_obj.keys()) <= allowed_top or not isinstance(name_entries, list):
            errors.append(
                f"校对顶层字段不匹配：期望 {sorted(allowed_top)}（都是列表），实际 {sorted(parsed_obj.keys())}"
            )
            is_complete_json = False
            if isinstance(parsed_obj.get("doubts"), list):
                entries = parsed_obj["doubts"]
        elif not isinstance(parsed_obj.get("doubts"), list):
            errors.append("字段 'doubts' 必须为列表")
            is_complete_json = False
        else:
            entries = parsed_obj["doubts"]
    elif parsed_obj is not None:
        errors.append("顶层必须是 JSON 对象")
        is_complete_json = False
    else:
        entries = _extract_complete_array_objects(stripped, "doubts")
        name_entries = _extract_complete_array_objects(stripped, "name_doubts")

    req_keys = set(spec.required_entry_fields)
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"第 {idx} 条校对疑问不是 JSON 对象")
            is_complete_json = False
            continue
        if set(entry.keys()) != req_keys:
            errors.append(
                f"第 {idx} 条校对疑问字段不合规定：期望 {sorted(req_keys)}，实际 {sorted(entry.keys())}"
            )
            is_complete_json = False
            continue
        seg_id = entry["segment_id"]
        quote = entry["quote"]
        issue = entry["issue"]
        if not isinstance(seg_id, str) or not seg_id.strip():
            errors.append(f"第 {idx} 条校对疑问 segment_id 必须为非空字符串")
            is_complete_json = False
            continue
        if seg_id not in expected_ids:
            if seg_id not in out_of_scope:
                out_of_scope.append(seg_id)
            errors.append(f"校对疑问指向的段号 {seg_id!r} 不属于本批范围，已拒收")
            is_complete_json = False
            continue
        if not isinstance(quote, str):
            errors.append(f"第 {idx} 条校对疑问 quote 必须为字符串")
            is_complete_json = False
            continue
        if not isinstance(issue, str) or not issue.strip():
            errors.append(f"第 {idx} 条校对疑问 issue 不能为空")
            is_complete_json = False
            continue
        # issue 文字里带着改法的照收，只当疑问，不当译文
        valid_findings.append({"segment_id": seg_id, "quote": quote, "issue": issue})

    for idx, entry in enumerate(name_entries if context.get("name_doubts_wanted") and isinstance(name_entries, list) else []):
        if (not isinstance(entry, dict) or set(entry) != set(NAME_DOUBT_FIELDS) or not all(isinstance(v, str) for v in entry.values())
                or not all(entry[k].strip() for k in ("segment_id", "source", "source_quote", "why"))):
            errors.append(f"name_doubts[{idx}] 必须正好有 {list(NAME_DOUBT_FIELDS)}，都是字符串；只有 scope、quote 可以空")
        elif entry["segment_id"] not in expected_ids:
            out_of_scope.append(entry["segment_id"])
            errors.append(f"name_doubts[{idx}] 的段号 {entry['segment_id']!r} 不属于本批范围，已拒收")
        else:
            valid_findings.append({"kind": NAME_DOUBT, "issue": entry["why"], **{k: v for k, v in entry.items() if k != "why"}})

    is_complete_format = is_complete_json and not truncated and not errors and not out_of_scope
    return ParsedResponse(
        process_name=spec.name,
        is_complete_format=is_complete_format,
        findings=valid_findings,
        out_of_scope_ids=out_of_scope,
        format_errors=errors,
    )


class ProcessRegistry:
    """工序唯一登记处（一处管）。"""

    def __init__(self) -> None:
        self._specs: dict[str, ProcessSpec] = {}

    def register(self, spec: ProcessSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"工序 {spec.name!r} 已登记，禁止重复定义")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ProcessSpec:
        if name not in self._specs:
            raise KeyError(f"未登记的工序：{name!r}")
        return self._specs[name]

    def list_names(self) -> list[str]:
        return list(self._specs.keys())

    def clone(self) -> "ProcessRegistry":
        """复制注册表，便于测试验证“新增工序只需登记、不改闸与收场表”。"""
        copied = ProcessRegistry()
        for spec in self._specs.values():
            copied.register(spec)
        return copied

    def build_format_instructions(self, name: str, step_no: int = 1) -> str:
        return self.get(name).build_format_instructions(step_no=step_no)

    def build_default_good_response(
        self,
        name: str,
        units: list[WorkUnit],
        *,
        step_no: int = 1,
        step_context: dict[str, Any] | None = None,
    ) -> str:
        """供假模型使用的默认合规回件构造：字段取自步骤定义，保住记号、落好半章，自己造的件自己收件必过。"""
        spec = self.get(name)
        step_spec = spec.get_step_spec(step_no)
        ctx = step_context or {}

        if spec.response_kind == "seam_observe":
            assert step_spec is not None and step_spec.empty_example is not None
            return json.dumps(step_spec.empty_example, ensure_ascii=False)
        if spec.response_kind == "transcribe":
            assert step_spec is not None
            expected_stamps = list(ctx.get("expected_stamps") or [])
            if not expected_stamps:
                assert step_spec.empty_example is not None
                return json.dumps(step_spec.empty_example, ensure_ascii=False)
            # 为收到的每枚半章造一块并准确落到 head_stamp / tail_stamp，确保默认好件自己收件必过
            blocks: list[dict[str, Any]] = []
            for idx, st in enumerate(expected_stamps, start=1):
                blk = {k: "" for k in step_spec.required_entry_fields}
                blk["label"] = f"b{idx}"
                blk["role"] = BLOCK_ROLES[0]
                blk["text"] = f"默认合规块 {idx}"
                blk["pos"] = "中部"
                blk["belongs_to"] = []
                blk["box"] = None
                if st.get("position") == "head":
                    blk["head_stamp"] = str(st["stamp_id"])
                else:
                    blk["tail_stamp"] = str(st["stamp_id"])
                blocks.append(blk)
            assert step_spec.empty_example is not None
            payload = dict(step_spec.empty_example)
            payload[step_spec.envelope_field] = blocks
            payload["blank"] = False
            return json.dumps(payload, ensure_ascii=False)
        if spec.response_kind == "proofread":
            assert step_spec is not None and step_spec.empty_example is not None
            return json.dumps(step_spec.empty_example, ensure_ascii=False)
        if spec.response_kind in ("reading_review", "translation_review"):
            assert step_spec is not None
            return json.dumps(
                {
                    step_spec.envelope_field: [
                        {spec.id_field: [u.unit_id], spec.content_field: "维持"}
                        for u in units
                    ]
                },
                ensure_ascii=False,
            )
        if spec.response_kind == "translate":
            assert step_spec is not None
            segs = []
            for unit in units:
                src_text = str(unit.payload.get("source_text") or "")
                base_text = unit.payload.get("expected_text") or f"手写合规译文:{unit.unit_id}"
                if check_translation_markers(src_text, base_text).ok:
                    final_text = base_text
                else:
                    note_counts, gap_counts, _ = extract_note_and_gap_markers(src_text)
                    marker_tokens = [
                        k for k, cnt in sorted(note_counts.items()) for _ in range(cnt)
                    ] + [
                        k for k, cnt in sorted(gap_counts.items()) for _ in range(cnt)
                    ]
                    final_text = f"{base_text}{''.join(marker_tokens)}"
                segs.append(
                    {
                        spec.id_field: unit.unit_id,
                        spec.content_field: final_text,
                        "new_names": [],
                    }
                )
            return json.dumps({step_spec.envelope_field: segs}, ensure_ascii=False)
        if spec.response_kind == "copyedit":
            assert step_spec is not None and step_spec.empty_example is not None
            return json.dumps(step_spec.empty_example, ensure_ascii=False)

        if spec.response_kind == "itemized":
            items = []
            for unit in units:
                markers_suffix = "".join(
                    marker * count for marker, count in unit.required_markers.items()
                )
                base_text = unit.payload.get("expected_text") or f"手写合规译文:{unit.unit_id}"
                items.append(
                    self.build_entry(
                        spec.name,
                        unit_id=unit.unit_id,
                        text=f"{base_text}{markers_suffix}",
                        extras=unit.payload.get("expected_extras"),
                    )
                )
            return self.build_valid_response_json(spec.name, items=items)
        if spec.response_kind == "findings":
            return self.build_valid_response_json(spec.name, findings=[])
        target = units[0]
        markers_suffix = "".join(
            marker * count for marker, count in target.required_markers.items()
        )
        base_text = target.payload.get("expected_text") or f"手写整件成果:{target.unit_id}"
        return self.build_valid_response_json(
            spec.name,
            target_id=target.unit_id,
            content=f"{base_text}{markers_suffix}",
        )

    def build_entry(
        self,
        name: str,
        *,
        unit_id: str,
        text: str,
        extras: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """直接从登记处取 id_field / content_field 构造单条合规载荷，避免外部硬编码字段名。"""
        spec = self.get(name)
        entry: dict[str, Any] = {spec.id_field: unit_id, spec.content_field: text}
        if extras:
            for k, v in extras.items():
                if k in spec.optional_entry_fields or k in spec.required_entry_fields:
                    entry[k] = v
        return entry

    def build_valid_response_json(
        self,
        name: str,
        *,
        items: list[dict[str, Any]] | None = None,
        findings: list[dict[str, Any]] | None = None,
        target_id: str | None = None,
        content: str | None = None,
        relations: list[dict[str, Any]] | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> str:
        """供假模型使用的合规回件构造函数，字段名与 kind 全部取自同一登记处。"""
        spec = self.get(name)
        if spec.response_kind == "itemized":
            payload = {
                spec.kind_field: spec.response_kind,
                spec.envelope_field: items if items is not None else [],
            }
            return json.dumps(payload, ensure_ascii=False)
        if spec.response_kind == "findings":
            payload = {
                spec.kind_field: spec.response_kind,
                spec.envelope_field: findings if findings is not None else [],
            }
            return json.dumps(payload, ensure_ascii=False)
        payload: dict[str, Any] = {
            spec.kind_field: spec.response_kind,
            spec.id_field: target_id or "",
            spec.content_field: content or "",
        }
        if relations is not None and spec.optional_list_item_fields:
            first_list_field = spec.optional_list_item_fields[0][0]
            if first_list_field in spec.optional_entry_fields:
                payload[first_list_field] = relations
        if extra_fields:
            for k, v in extra_fields.items():
                if k in spec.optional_entry_fields:
                    payload[k] = v
        return json.dumps(payload, ensure_ascii=False)

    def validate_response(
        self,
        name: str,
        raw_text: str,
        expected_units: list[WorkUnit],
        *,
        truncated: bool = False,
        step_no: int = 1,
        step_context: dict[str, Any] | None = None,
    ) -> ParsedResponse:
        spec = self.get(name)
        # 原文字符串含无法存库的坏字符（如孤立代理项 \ud800）-> 立即按形式坏件办
        if not isinstance(raw_text, str) or _contains_unencodable_surrogate(raw_text):
            return ParsedResponse(
                process_name=spec.name,
                is_complete_format=False,
                missing_unit_ids=[u.unit_id for u in expected_units],
                format_errors=["回件包含无法按 UTF-8 存库的非法字符（如孤立代理项字符），请重新按合法字符输出"],
            )

        res = self._dispatch_validate_response(
            spec,
            raw_text,
            expected_units,
            truncated=truncated,
            step_no=step_no,
            step_context=step_context,
        )

        # JSON 内的 \ud800 转义在解码后才会变成孤立代理项，入库前必须统一拦截
        if (
            _contains_unencodable_surrogate(res.valid_items)
            or _contains_unencodable_surrogate(res.findings)
            or _contains_unencodable_surrogate(res.decision_records)
            or _contains_unencodable_surrogate(res.intermediate_payload)
            or _contains_unencodable_surrogate(res.salvaged_draft)
            or _contains_unencodable_surrogate(res.format_errors)
            or _contains_unencodable_surrogate(res.invalid_unit_reasons)
            or _contains_unencodable_surrogate(res.out_of_scope_ids)
            or _contains_unencodable_surrogate(res.conflicting_ids)
        ):
            return ParsedResponse(
                process_name=spec.name,
                is_complete_format=False,
                missing_unit_ids=[u.unit_id for u in expected_units],
                format_errors=["回件 JSON 解码后包含无法按 UTF-8 存库的非法字符（如孤立代理项字符），请重新按合法字符输出"],
            )
        return res

    def _dispatch_validate_response(
        self,
        spec: ProcessSpec,
        raw_text: str,
        expected_units: list[WorkUnit],
        *,
        truncated: bool = False,
        step_no: int = 1,
        step_context: dict[str, Any] | None = None,
    ) -> ParsedResponse:
        if spec.context_validator is not None:
            return spec.context_validator(spec, raw_text, expected_units, truncated, step_no, step_context)
        if spec.custom_validator is not None:
            return spec.custom_validator(raw_text, expected_units, truncated)
        if spec.response_kind == "seam_observe":
            return _validate_seam_observe(spec, raw_text, expected_units, truncated)
        if spec.response_kind == "transcribe":
            return _validate_transcribe(
                spec, raw_text, expected_units, truncated, step_no=step_no, step_context=step_context
            )
        if spec.response_kind == "proofread":
            return _validate_proofread(
                spec, raw_text, expected_units, truncated, step_no=step_no, step_context=step_context
            )
        if spec.response_kind == "reading_review":
            step_spec = spec.get_step_spec(step_no)
            assert step_spec is not None
            allowed_segs: set[str] | None = None
            allowed_seams: set[str] | None = None
            is_last_page: bool | None = None
            if step_context is not None:
                allowed_segs = {
                    seg["segment_id"]
                    for seg in (step_context.get("draft_segments") or [])
                    if isinstance(seg, dict) and isinstance(seg.get("segment_id"), str) and seg["segment_id"].strip()
                }
                allowed_seams = {
                    s["seam_id"]
                    for s in (step_context.get("seams") or [])
                    if isinstance(s, dict) and isinstance(s.get("seam_id"), str) and s["seam_id"].strip()
                }
                if isinstance(step_context.get("is_last_page"), bool):
                    is_last_page = step_context["is_last_page"]
            return _validate_review_common(
                spec,
                raw_text,
                expected_units,
                truncated,
                validate_action_entry=lambda i, e: _validate_reading_review_action(
                    i,
                    e,
                    step_spec=step_spec,
                    allowed_segment_ids=allowed_segs,
                    allowed_seam_ids=allowed_seams,
                    is_last_page=is_last_page,
                ),
            )
        if spec.response_kind == "translate":
            return _validate_translate(spec, raw_text, expected_units, truncated)
        if spec.response_kind == "copyedit":
            return _validate_copyedit(spec, raw_text, expected_units, truncated, step_context or {})
        if spec.response_kind == "translation_review":
            step_spec = spec.get_step_spec(step_no)
            assert step_spec is not None
            allowed_segs = None
            if step_context is not None:
                allowed_segs = {
                    seg["segment_id"]
                    for seg in (step_context.get("segments") or [])
                    if isinstance(seg, dict) and isinstance(seg.get("segment_id"), str) and seg["segment_id"].strip()
                }
            doubt_seg_map: dict[str, str] | None = None
            if all(isinstance(u.payload.get("segment_id"), str) and u.payload["segment_id"].strip() for u in expected_units):
                doubt_seg_map = {u.unit_id: str(u.payload["segment_id"]) for u in expected_units}
            return _validate_review_common(
                spec,
                raw_text,
                expected_units,
                truncated,
                validate_action_entry=lambda i, e: _validate_translation_review_action(
                    i,
                    e,
                    step_spec=step_spec,
                    allowed_segment_ids=allowed_segs,
                    doubt_segment_map=doubt_seg_map,
                    groups=(step_context or {}).get("groups"),
                ),
            )
        if spec.response_kind == "itemized":
            return _validate_itemized(spec, raw_text, expected_units, truncated)
        if spec.response_kind == "findings":
            return _validate_findings(spec, raw_text, expected_units, truncated)
        if spec.response_kind == "whole":
            return _validate_whole(spec, raw_text, expected_units, truncated)
        raise ValueError(f"不支持的 response_kind：{spec.response_kind!r}")


def create_default_registry() -> ProcessRegistry:
    """创建唯一默认注册表：基础测试用的三种假工序，和办书的全部正式工序。"""
    registry = ProcessRegistry()

    # --- 三种假工序，只供基础测试用 ---
    registry.register(
        ProcessSpec(
            name="itemized",
            display_name="逐项交（假工序，像翻译）",
            response_kind="itemized",
            can_verify_completeness=True,
            splittable=True,
            top_level_fields=("kind", "items"),
            envelope_field="items",
            required_entry_fields=("id", "content"),
            id_field="id",
            content_field="content",
            artifact_kind="itemized",
            artifact_object_id_role="办理单位号",
            description="派出去以前已知要收哪几项，认得出办完没有；剩两个及以上单位时能拆，只剩一个时不能拆。",
        )
    )
    registry.register(
        ProcessSpec(
            name="findings",
            display_name="交疑问（假工序，像校对）",
            response_kind="findings",
            can_verify_completeness=False,
            splittable=True,
            top_level_fields=("kind", "findings"),
            envelope_field="findings",
            required_entry_fields=("target_id", "issue"),
            id_field="target_id",
            content_field="issue",
            artifact_kind="findings",
            artifact_object_id_role="派工单号",
            artifact_id_prefix="findings:",
            description="只交发现的疑问，空数组算正常交件；认不出办完没有；两个及以上单位时能拆。",
        )
    )
    registry.register(
        ProcessSpec(
            name="whole",
            display_name="整件交（假工序，像照录）",
            response_kind="whole",
            can_verify_completeness=False,
            splittable=False,
            top_level_fields=("kind", "target_id", "content"),
            envelope_field="content",
            required_entry_fields=("target_id", "content"),
            optional_entry_fields=("relations",),
            id_field="target_id",
            content_field="content",
            optional_list_item_fields=(("relations", ("from", "to", "relation")),),
            artifact_kind="whole",
            artifact_object_id_role="目标单位号",
            description="按整件交回，认不出办完没有，不能拆。",
        )
    )

    # --- 读页和翻译的七道正式工序（全仓仅此一处登记，字段只写在步骤定义里） ---
    registry.register(
        ProcessSpec(
            name="seam_observe",
            display_name="接续观察",
            response_kind="seam_observe",
            can_verify_completeness=False,
            splittable=False,
            artifact_kind="seam_observe",
            artifact_object_id_role="页界号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="观察页界接续",
                    top_level_fields=("seams",),
                    envelope_field="seams",
                    required_entry_fields=(
                        "prev_pos",
                        "prev_role",
                        "prev_tail",
                        "next_pos",
                        "next_role",
                        "next_head",
                        "join_mode",
                    ),
                    enum_constraints=(
                        ("prev_role", BLOCK_ROLES),
                        ("next_role", BLOCK_ROLES),
                        ("join_mode", JOIN_MODES),
                    ),
                    context_required_fields=("prev_page_image", "next_page_image"),
                    empty_example={"seams": []},
                    normal_example={
                        "seams": [
                            {
                                "prev_pos": "页底正文末行",
                                "prev_role": "正文",
                                "prev_tail": "silver lan-",
                                "next_pos": "页顶正文首行",
                                "next_role": "正文",
                                "next_head": "terns glow",
                                "join_mode": "去掉连字符直接接",
                            }
                        ]
                    },
                    prompt_text=(
                        "你将看到相邻的两张独立原书页图（前页与后页）。\n\n"
                        "你的唯一任务是判断这两页之间实际存在的跨页接续关系：哪些内容相接、前页哪里接后页哪里、怎样接"
                        "（包括跨页断词、跨页段落、跨页原注等原书通过版面表达的必要接续关系）。\n\n"
                        "要求：\n"
                        "1. 只判断本道页界两页之间的接续，不照录整页，不写书情总结或工作建议。\n"
                        "2. 接法只能从四种封闭值里选一种：去掉连字符直接接、照原样直接接、加一个空格接、换一行接。"
                        "同一张表跨到后页、断在两行之间的，用“换一行接”；别的都不用它。\n"
                        "3. 如果两页之间没有任何跨页接续，必须明确交回空列表，不能不交。\n"
                        "4. 只有同一段话、同一条注或同一张表被页界切成两半，才算接续。后页开头另起一段（首行缩进）、"
                        "另起一条或另起标题的，即使同属一张名单、一道命令，也不算；后页首行没有缩进、接着上一段往下排的，"
                        "即使前页末句已经说完，也算。\n"
                        "5. prev_tail 照抄前页断开处最后的三到八个词，next_head 照抄后页接着的头三到八个词，一字不改，断开的半截词也照抄；"
                        "prev_pos、next_pos 写它们在页上哪里。后面的人要照这几个字去找这两头。"
                    ),
                ),
            ),
            description="一道页界一件；交这道页界上的全部接续，没有就交空列表；认不出，不能拆。",
        )
    )

    transcribe_prompt = (
        "你将看到一张完整原书页图，以及本页和前后页相接的地方的清单 expected_stamps（可能为空）。\n\n"
        "你的任务是按原页的阅读顺序，忠实照录本页实际印出的全部内容成块，并把清单里的每个号填到它说的那一块上。\n\n"
        "要求：\n"
        "1. 只写本页实际印出的内容；半截词留半截，不越界补写，旧拼写、长 s 照原样写，不顺手改成现代拼写，不猜测缺失字；另起的段分开写："
        "原书上另起一行、首行缩进的就是另一段，对话里换一个人说话也是，各写成一块，不要用换行并在一块里。\n"
        "2. 看不清的地方原位留记号“【此处识别不清晰】”，不猜补、不自己编号；如果原图局部细节不足，第一步可以先交放大请求"
        "（zoom_request 给出占整页宽高的比例框 x1、y1、x2、y2 与 reason，满足左小于右、上小于下，blocks 置空、blank 为 false），"
        "拿到高清局部图后再交完整照录，不要因为放大重复抄写，只许放大一次。\n"
        "3. 每块给本页内不重复的 label（如 b1、b2）；块身份只能选六种之一：正文、标题、原注、表、图、略过。"
        "表照行列写，原表一行占一行，同一行的各格之间用一个制表符隔开，空着的格子也留出位置；图只写图下说明，没有说明就留空，图块必须填 box（占整页宽高的比例 [左, 上, 右, 下]，0 到 1，左小于右、上小于下），其余块 box 填 null；"
        "图夹在一段话中间时，先把这段写完整，图排在后面；正文或注里出现注号的地方写成 [[注:注号]]（如 [[注:3]]、[[注:*]]），原注块的 note_no 写印出的注号，text 从注的正文写起，不再重复开头的注号；"
        "页底接着上一页没完的注、本页没有印注号的，也是原注块，note_no 留空串；"
        "普通页眉、页码可标“略过”，不得擅自删节正文、旁注或脚注。"
        "标了“略过”的不会翻译，读者也看不到：旁注、边注（印在正文旁边、页边空白处的字，不管字多小、是不是斜体）不是页眉页码，绝不能标略过，"
        "身份写正文，并在 belongs_to 里写明它管着哪几块；拿不准算不算页眉页码的，也不标略过。\n"
        "4. expected_stamps 的每一条说的是：本页有一块的开头或末尾，要和邻页的文字接成一段。seam_id、stamp_id 是程序编的内部号，"
        "原图上没有印，不要在图上找它们，要找的是 words 里那几个印着的字：role 说它是正文、原注还是别的，pos 说它在页上哪里。\n"
        "position 是 tail 的，words 是那一块最后的几个字，抄完那一块，把 stamp_id 填进它的 tail_stamp；"
        "position 是 head 的，words 是那一块最前的几个字，把 stamp_id 填进它的 head_stamp。"
        "一块可以头尾各填一个；没有号要填的留空串。例如给了 stamp_id 为 S001_前、position 为 tail、words 为“from a chro-”的一条，"
        "就把末尾是“from a chro-”的那一块的 tail_stamp 写成 S001_前。\n"
        "只有本页确实找不到这几个字，或者你认为这里不该和邻页相接，才不填，并在 seam_doubts 里写一条（seam_id 与 note 说明为什么）。\n"
        "5. 单凭文字和次序保不住的归属关系（例如旁注写清管哪几块），在 belongs_to 里明确写出本页的 label 列表，只写它真正管着的那几块；保得住的留空列表 []。\n"
        "6. 照阅读顺序一路交块，不要求先交全页索引或汇总；真的是空白页才填 blank 为 true（此时 blocks 为空列表、zoom_request 为 null）。\n"
        "7. 给了 book_notes 的，是先前翻这本书时记下的，只帮你认它怎样编排；和眼前的原页不一样的以原页为准，不得因它少抄、略过或改字。"
    )
    transcribe_top_fields = ("blocks", "blank", "zoom_request", "seam_doubts")
    transcribe_entry_fields = (
        "label",
        "role",
        "text",
        "pos",
        "note_no",
        "head_stamp",
        "tail_stamp",
        "belongs_to",
        "box",
    )
    transcribe_nested_specs = (
        ("zoom_request", ("x1", "y1", "x2", "y2", "reason")),
        ("seam_doubts", ("seam_id", "note")),
    )
    transcribe_enums = (("role", BLOCK_ROLES),)
    transcribe_empty_ex = {
        "blocks": [],
        "blank": True,
        "zoom_request": None,
        "seam_doubts": [],
    }
    transcribe_normal_ex = {
        "blocks": [
            {
                "label": "b1",
                "role": "正文",
                "text": "A quiet wooden bridge crossed the narrow creek.",
                "pos": "上部",
                "note_no": "",
                "head_stamp": "",
                "tail_stamp": "",
                "belongs_to": [],
                "box": None,
            }
        ],
        "blank": False,
        "zoom_request": None,
        "seam_doubts": [],
    }
    registry.register(
        ProcessSpec(
            name="transcribe",
            display_name="照录",
            response_kind="transcribe",
            can_verify_completeness=False,
            splittable=False,
            artifact_kind="transcribe",
            artifact_object_id_role="页号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="整页照录（可先请求放大一次）",
                    top_level_fields=transcribe_top_fields,
                    envelope_field="blocks",
                    required_entry_fields=transcribe_entry_fields,
                    nested_field_specs=transcribe_nested_specs,
                    enum_constraints=transcribe_enums,
                    context_required_fields=("full_page", "expected_stamps"),
                    context_optional_fields=("book_notes",),
                    empty_example=transcribe_empty_ex,
                    normal_example=transcribe_normal_ex,
                    prompt_text=transcribe_prompt,
                    allows_intermediate=True,
                ),
                StepSpec(
                    step_no=2,
                    step_name="结合高清局部图交最终照录（不得再次放大）",
                    top_level_fields=transcribe_top_fields,
                    envelope_field="blocks",
                    required_entry_fields=transcribe_entry_fields,
                    nested_field_specs=transcribe_nested_specs,
                    enum_constraints=transcribe_enums,
                    deferred_context_fields=("zoom_crop",),
                    inherits_prev_step_context=True,
                    empty_example=transcribe_empty_ex,
                    normal_example=transcribe_normal_ex,
                    prompt_text=transcribe_prompt + "\n本次已提供高清局部图，请直接交照录（zoom_request 必须为 null）。",
                    allows_intermediate=False,
                ),
            ),
            description="一页一件；按阅读顺序交块、空白声明、放大请求与骑缝质疑；认不出，不能拆，最多 2 步。",
        )
    )

    registry.register(
        ProcessSpec(
            name="proofread",
            display_name="对校",
            response_kind="proofread",
            can_verify_completeness=False,
            splittable=False,
            id_field="segment_id",
            content_field="issue",
            artifact_kind="proofread_doubts",
            artifact_object_id_role="派工单号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="先看原页",
                    top_level_fields=("status", "notes"),
                    envelope_field="status",
                    enum_constraints=(("status", ("已看完",)),),
                    context_required_fields=("page_images", "is_last_page"),
                    context_optional_fields=("later_pages",),
                    empty_example={"status": "已看完", "notes": ""},
                    normal_example={"status": "已看完", "notes": "已仔细查看原页与后缝"},
                    prompt_text=(
                        "你将看到原书页图（本页与后一页两张独立整图；若本页为末页则只有本页一张整图）。\n\n"
                        "这一步只让你先独立仔细观察原书页图的内容、顺序、旁注、脚注、归属及本页与后一页之间的实际接续，"
                        "暂不提供底本，也不要求你此刻提出疑问或重抄整页。\n"
                        "后一页没有正文时（空白、整页插图），再往后的页在 later_pages 里给出，"
                        "只用来看本页的正文或注是不是隔着它们接下去。\n\n"
                        "看完原图后，照规定格式回复 status 为“已看完”（可在 notes 留空或写简短观察要点，供下一步核对底本使用）。"
                    ),
                    allows_intermediate=True,
                ),
                StepSpec(
                    step_no=2,
                    step_name="对照底本交疑问",
                    top_level_fields=("doubts",),
                    envelope_field="doubts",
                    required_entry_fields=("segment_id", "quote", "position", "issue", "evidence"),
                    enum_constraints=(("position", PROOFREAD_POSITIONS),),
                    context_required_fields=("draft_segments", "skipped_blocks"),
                    context_optional_fields=("far_links",),
                    inherits_prev_step_context=True,
                    empty_example={"doubts": []},
                    normal_example={
                        "doubts": [
                            {
                                "segment_id": "U0001",
                                "quote": "is allowed",
                                "position": "这段之内",
                                "issue": "底本漏掉了否定词 not",
                                "evidence": "本页中部第 4 行印作 is not allowed",
                            }
                        ]
                    },
                    prompt_text=(
                        "现在向你提供已经装订形成的底本中与本页及后缝有关的部分，和这两页略过的内容（误略过的照遗漏提出）。\n"
                        + DRAFT_WORDS + "\n\n"
                        "请依据刚才看到的完整原书页图，双向核对这份底本：既查原书内容、旁注、脚注、归属和后缝接续有没有忠实保留，"
                        "也查底本里的文字和关系有没有充分的原书依据。\n\n"
                        "要求：\n"
                        "1. 只提有原页依据的具体疑问，不直接改稿，不重抄整页。"
                        "每次都要看一眼页界：本页最后一段、页底最后一条注，在后一页还有没有下文；"
                        "有下文的，底本里应当已经是一段，还分成两段的就是漏接，把疑问提在前面那一段上，写明接到哪一段。\n"
                        "2. 每条疑问必须写明：segment_id（必须是本次提供的底本段号）、quote（从 draft_segments 那一段的 text 里一字不差地照抄你认为不对的那几个字，不要凭看图的印象写；"
                        "提以前先回头核一遍，底本里确实是这样写的才提；整段漏掉的必须留空串）、"
                        "position（“这段之内”或“这段之后”；整段漏掉的写漏在哪一段后面并填“这段之后”；"
                        "漏在所给范围最前面，或者整页被误当空白、没有段号可写时，segment_id 填 __START__（程序约定的写法，意思是“最前面”）"
                        "且 position 填“这段之后”；其余填“这段之内”）、"
                        "issue（疑在哪里）、evidence（原页依据在哪里）。\n"
                        "3. 本页的话或注没有完、隔着没有正文的页接到 later_pages 里的，把疑问提在前面那一段上，"
                        "写明接到哪一段；那几页别的内容不归你查。\n"
                        "4. 给了 far_links 的，是通看全书的人认为本页某一段和远处另一段有关系，other_text 是另一头的原文；"
                        "请一并核这层关系在底本里对不对。\n"
                        "5. 把 skipped_blocks 里的每一条和原图对一眼：有旁注、注文、正文、图下说明被放进去的，一条提一个疑问，"
                        "照整段漏掉的写法，写明它印的是什么、管着哪一段。position 没有“这段之前”，漏在某段前面的，写它再前一段的段号。\n"
                        "6. 没有发现疑问时，必须明确交回空列表。"
                    ),
                    allows_intermediate=False,
                ),
            ),
            description="一页一件，兼查和后一页的接缝；分两步（先看原页回已看完，再给底本交疑问）；认不出，不能拆。",
        )
    )

    registry.register(
        ProcessSpec(
            name="reading_review",
            display_name="读页复看",
            response_kind="reading_review",
            can_verify_completeness=True,
            splittable=False,
            id_field="doubt_ids",
            content_field="action",
            artifact_kind="reading_review",
            artifact_object_id_role="结论号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="依据原页给出复看结论",
                    top_level_fields=("decisions",),
                    envelope_field="decisions",
                    required_entry_fields=("doubt_ids", "action"),
                    enum_constraints=(
                        ("insert_role", BLOCK_ROLES),
                        ("insert_page", INSERT_PAGE_CHOICES),
                        ("new_join_mode", REVIEW_JOIN_MODES),
                    ),
                    action_field_rules=(
                        ActionFieldRule("维持", (), ("reason",)),
                        ActionFieldRule("仍拿不准", (), ("reason",)),
                        ActionFieldRule("改字", ("target_unit_id", "quote", "replacement"), ("reason",)),
                        ActionFieldRule(
                            "插入",
                            (
                                "insert_after_unit_id",
                                "insert_page",
                                "insert_role",
                                "insert_text",
                                "insert_belongs_to",
                            ),
                            ("reason",),
                            conditional_required=(
                                ("insert_role", "原注", ("insert_note_no",)),
                                ("insert_role", "图", ("insert_box",)),
                            ),
                        ),
                        ActionFieldRule("改归属", ("target_unit_id", "new_belongs_to"), ("reason",)),
                        ActionFieldRule(
                            "改接续",
                            ("new_join_mode",),
                            ("reason",),
                            exclusive_required_groups=(
                                ("target_seam_id",),
                                ("target_unit_id", "merge_next_unit_id"),
                            ),
                        ),
                    ),
                    unit_required_fields=("issue",),
                    unit_optional_fields=("segment_id", "quote", "position", "evidence", "seam_id", "note", "source"),
                    context_required_fields=("page_images", "is_last_page", "zoom_images", "draft_segments", "seams"),
                    context_optional_fields=("skipped_blocks", "later_pages", "book_notes"),
                    empty_example=None,
                    normal_example={
                        "decisions": [
                            {
                                "doubt_ids": ["Q1"],
                                "action": "改字",
                                "target_unit_id": "U0001",
                                "quote": "is allowed",
                                "replacement": "is not allowed",
                            },
                            {"doubt_ids": ["Q2"], "action": "维持"},
                        ]
                    },
                    prompt_text=(
                        "你将看到原书页图（本页与后一页；末页只给本页）、疑问所在页的高清放大图（每张写明页号与框），"
                        "以及当前底本有关部分和针对本页提出的编号疑问清单。"
                        "疑问是别人提的，可能提错；疑问里的 note 是程序核出来的情况，请先看。\n"
                        + DRAFT_WORDS + "\n\n"
                        "请依据原书重新独立判断每一条疑问，给出明确、可机械执行的结论。\n\n"
                        "要求：\n"
                        "1. 每个交去的疑问号都必须有明确结论（几个疑问合解的可以在 doubt_ids 里合交一条），不得遗漏、冲突或编造疑问号。\n"
                        "2. 结论动作只能从六种中选：维持、仍拿不准、改字、插入、改归属、改接续；新添看不清的地方照写“【此处识别不清晰】”，不自己编号。\n"
                        "3. 选择“改字”时，必须填 target_unit_id、quote 与 replacement（可为空串，即删去）；quote 必须是目标段里仅出现一次的精确原文片段，从 draft_segments 那一段的 text 里照抄，不要照抄疑问里引的话；底本本来就和原图一样的选“维持”；同一段内的多条改动范围不得重叠。引文和替换里原有的 [[注:段号]] 照抄照旧；新添的注号必须写印刷注号（如 [[注:3]]），不得自造引文里没有的段号，不得写全角冒号或空注号（如 [[注：3]]、[[注:]]）。\n"
                        "4. 选择“插入”时，insert_after_unit_id 必须写明唯一存在的段号（插在最前面写 __START__，这是程序约定的写法），insert_page 必填（本页或后一页；末页只许本页），并给出 insert_role、insert_text 与 insert_belongs_to（段号列表，无则空列表 []）；插入原注另必填非空 insert_note_no；插入图另必填 insert_box（[左, 上, 右, 下]），图没有说明的 insert_text 可以空。插入的文字里新添的注号只许写印刷注号，不得写段号、全角冒号或空注号。"
                        "疑问说旁注、注文、正文或图下说明被放进了略过的内容的，对着原图看：确实印着、又不是页眉页码的，就用“插入”把它放回来，"
                        "旁注的 insert_role 写正文，insert_belongs_to 写它管着的段，insert_after_unit_id 写那一段的前一段；"
                        "不要因为 skipped_blocks 里存着就选“维持”，只有确实是页眉、页码一类才维持。\n"
                        "5. 选择“改归属”时，必须指明 target_unit_id 与 new_belongs_to（段号列表，可空）；选择“改接续”时，必须填 new_join_mode（可选：去掉连字符直接接、照原样直接接、加一个空格接、换一行接、不接；换一行接只用于表），再照下面两种情况只选一种写法。"
                        "seams 列的是相邻两页之间每一处接续，seam_id 是程序编的号，原图上没有印；applied 为 true 的已经接在一段里（unit_id），"
                        "为 false 的还是分开的两段。\n"
                        "　　已经接上、要改接法或者拆开（不接）的：填 target_seam_id。\n"
                        "　　还没接上、要接成一段的：填 target_unit_id（前一段）和 merge_next_unit_id（后一段），"
                        "段号看 prev_unit_id、next_unit_id；没有给的，对着原图从 draft_segments 里认。本来就没接、也不该接的选“维持”。\n"
                        "　　本页的话隔着没有正文的页接到 later_pages 里的，就用这一种合并两段。可选附 reason 说明依据。确实拿不准的选“仍拿不准”，不得猜补。\n"
                        "6. 给了 book_notes 的，是先前翻书时记下的，只作参考，一律以眼前的原页为准。"
                    ),
                ),
            ),
            description="一页的疑问合成一件；按疑问号核对交齐、按结论保存；认得出，不能拆。",
        )
    )

    registry.register(
        ProcessSpec(
            name="translate",
            display_name="翻译",
            response_kind="translate",
            can_verify_completeness=True,
            splittable=True,
            id_field="segment_id",
            content_field="translation",
            artifact_kind="translation",
            artifact_object_id_role="段号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="按段交回译文与新名字",
                    top_level_fields=("segments",),
                    envelope_field="segments",
                    required_entry_fields=("segment_id", "translation", "new_names"),
                    nested_field_specs=(("new_names", ("source", "translation")),),
                    unit_required_fields=("source_text",),
                    unit_optional_fields=("role", "note_no", "belongs_to", *RETRANSLATION_FIELDS),
                    context_optional_fields=("prev_context", "next_context", "figure_context", *NAMING_FIELDS),
                    empty_example=None,
                    normal_example={
                        "segments": [
                            {
                                "segment_id": "U0001",
                                "translation": "第一段译文。",
                                "new_names": [{"source": "Aldenbrook", "translation": "奥尔登布鲁克"}],
                            }
                        ]
                    },
                    prompt_text=(
                        "【待试验】将本批派出的每个原文段译成自然流畅的中文，只译本批段落，不交前后文。\n"
                        "要求：\n"
                        "1. 每段交回 segment_id、translation、new_names（每项含 source 和 translation；没有新名字交空列表 []）。\n"
                        "2. 原文里的原注记号 [[注:...]] 和缺口记号 [[缺:...]] 必须原样、逐种、逐次保留，不得增删改写或猜补缺口。"
                        "记号只能照抄原文里已有的，不能自己添，也不能拿它来写说明。原文在这里断开的（一个词或一句话只有半截），"
                        "就照断开的译，不补全，不解释。\n"
                        "3. 给了译名表 glossary 的一律照表译，by 是“读者”的绝对不改；表里没有的名字照译，并报进 new_names。"
                        "new_names 只报人名、地名、机构名、船名、书名这类专名，和书里反复出现的专门术语；普通名词（像 cutter 小艇）不报。"
                        "给了 style 的照它的文风。正文不括注外文原名。"
                    ),
                ),
            ),
            description=(
                "一批段一件；每段交段号、译文、新名字列表；认得出，能拆。"
                "整段重译另给原译和要求重译的疑问，两样同给，交件格式不变。"
            ),
            order_check=_check_retranslation_basis,
        )
    )

    # 读者看定价钱以前试译几段：说的话、收的格式和翻译一字不差，全等的才能在开译以后收作待校稿；成果另存一类，不进正文
    registry.register(replace(
        registry.get("translate"), name="trial_translate", display_name="试译", said_as=("翻译", "translate"), artifact_kind="trial_translation",
        splittable=False, order_check=None, description="试读以后、定名以前译几段给读者看；一件只发一次，不带毛病再派，不拆，不补发。"))

    registry.register(
        ProcessSpec(
            name="copyedit",
            display_name="校对",
            response_kind="copyedit",
            can_verify_completeness=False,
            splittable=True,
            id_field="segment_id",
            content_field="issue",
            artifact_kind="copyedit_doubts",
            artifact_object_id_role="派工单号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="逐段校对交疑问",
                    top_level_fields=("doubts", "name_doubts"),
                    envelope_field="doubts",
                    required_entry_fields=("segment_id", "quote", "issue"),
                    nested_field_specs=(("name_doubts", NAME_DOUBT_FIELDS),),
                    unit_required_fields=("source_text", "translation"),
                    unit_optional_fields=("role", "note_no", "table_check"),
                    context_optional_fields=("prev_context", "next_context", "figure_context", "name_doubts_wanted", *NAMING_FIELDS),
                    empty_example={"doubts": [], "name_doubts": []},
                    normal_example={
                        "doubts": [
                            {
                                "segment_id": "U0001",
                                "quote": "我同意。",
                                "issue": "原文为否定句 I do not agree.，译文意思说反。",
                            }
                        ],
                        "name_doubts": [
                            {
                                "segment_id": "U0002",
                                "source": "Swan",
                                "scope": "",
                                "source_quote": "the Swan dropped anchor",
                                "quote": "天鹅",
                                "why": "表里译作“天鹅”，这句说它下锚，是一条船的名字，不是鸟。",
                            }
                        ],
                    },
                    prompt_text=(
                        "【待试验】对照原文逐段校对译文，只提会让人误会、少知道或读不通的具体疑问，不交改好的译文。\n"
                        "要求：\n"
                        "1. 每条疑问填 segment_id（本批段号）、quote（照抄译文，可空）、issue（疑在哪里）。\n"
                        "2. 没有发现疑问时交空列表 {\"doubts\": [], \"name_doubts\": []}。\n"
                        "3. 给了译名表 glossary 的，译文没照表译的，提在 doubts 里。表里的译法本身有没有毛病，和译文分开提，见第 4 条。\n"
                        "4. name_doubts_wanted 是 true 的，本批原文能证明 glossary 里某一行的译法定错了的（把人当成物、同名认错了人、译反了意思），"
                        "在 name_doubts 里提一条：source、scope 照抄那一行，source_quote 从 source_text 里一字不差抄出作证的那一句，"
                        "quote 抄译文里用着它的那几个字（没有就留空），why 写怎样冲突。只提有原文作证的；只是觉得另一种译法更好听的不提。"
                        "不要自己在译文里另用译法，改不改另有人定；by 是“读者”的也可以提，只作提示，不会改。没有的、不是 true 的交空列表。"
                    ),
                ),
            ),
            description="一批段一件；只提疑问，不交改好的译文；认不出，能拆。",
        )
    )

    registry.register(
        ProcessSpec(
            name="translation_review",
            display_name="译文复看",
            response_kind="translation_review",
            can_verify_completeness=True,
            splittable=False,
            id_field="doubt_ids",
            content_field="action",
            artifact_kind="translation_review",
            artifact_object_id_role="结论号",
            enforce_material_schema=True,
            step_specs=(
                StepSpec(
                    step_no=1,
                    step_name="给出译文复看结论",
                    top_level_fields=("decisions",),
                    envelope_field="decisions",
                    required_entry_fields=("doubt_ids", "action"),
                    action_field_rules=(
                        ActionFieldRule("维持", (), ()),
                        ActionFieldRule("仍拿不准", (), ()),
                        ActionFieldRule("改字", ("segment_id", "quote", "replacement"), ()),
                        ActionFieldRule("整段重译", ("segment_id",), ()),
                    ),
                    unit_required_fields=("segment_id", "issue"),
                    unit_optional_fields=("quote",),
                    context_required_fields=("segments",),
                    context_optional_fields=("groups", *NAMING_FIELDS),
                    empty_example=None,
                    normal_example={
                        "decisions": [
                            {
                                "doubt_ids": ["TQ1"],
                                "action": "改字",
                                "segment_id": "U0001",
                                "quote": "我同意。",
                                "replacement": "我不同意。",
                            },
                            {"doubt_ids": ["TQ2"], "action": "整段重译", "segment_id": "U0002"},
                        ]
                    },
                    prompt_text=(
                        "【待试验】对照原文和译文，对本批每个校对疑问号给出明确结论。\n"
                        "要求：\n"
                        "1. units 里一项是一个疑问，unit_id（像 Q12）就是疑问号，是我们编的，书里没有；doubt_ids 照抄它。"
                        "每个疑问号都必须恰好覆盖一次（几个可合交一条），不得遗漏或冲突。segments 里是有关各段的原文和现在的译文。\n"
                        "2. action 四选一：维持、改字、整段重译、仍拿不准。\n"
                        "3. 改字另填 segment_id、quote、replacement；整段重译只另填 segment_id，不在此交新译文，不同段分开交。"
                        "quote 从现在的译文里一字不差地照抄，在这一段里只出现一次；replacement 只写替换它的字。\n"
                        "4. 给了译名表 glossary 的，改出来的字也照表；by 是“读者”的译法不得改。\n"
                        "5. 改字只改疑问说的毛病。换掉的那几个字里没有毛病的意思一样也不能少：“有时”“大约”“据说”这类限定的话、"
                        "“不”、数字、单位，原文有的，replacement 里照样要有。同一处有几个疑问的合成一条改，不要分开改两遍。"
                    ),
                ),
            ),
            description="一批疑问一件；按疑问号核对交齐、按结论保存；认得出，不能拆。",
        )
    )

    from . import e_formats, front_formats, n_formats, r_formats

    for formats in (front_formats, e_formats, n_formats, r_formats):
        formats.register(registry)
    return registry


# 全仓默认唯一工序登记实例
PROCESS_REGISTRY = create_default_registry()
