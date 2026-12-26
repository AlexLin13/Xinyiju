"""骑缝、页界、段、缺口这些数据怎样表示，和记号的机械核对。

仅做事务性数据表示与机械记号核对，不包含任何判断原文或译文意思的逻辑。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

UNNUMBERED_GAP_TEXT = "【此处识别不清晰】"
NOTE_MARKER_RE = re.compile(r"\[\[注:([^\[\]]+)\]\]")
GAP_MARKER_RE = re.compile(r"\[\[缺:([^\[\]]+)\]\]")
# 捕获全角冒号或空内容/纯空白的非法原注/缺口记号（如 [[注：3]]、[[注:]]、[[缺：G0001]]、[[缺:]]）
MALFORMED_MARKER_RE = re.compile(r"\[\[(?:注|缺)(?:：[^\[\]]*|:\s*)\]\]")
MALFORMED_NOTE_MARKER_RE = re.compile(r"\[\[注(?:：[^\[\]]*|:\s*)\]\]")
MALFORMED_GAP_MARKER_RE = re.compile(r"\[\[缺(?:：[^\[\]]*|:\s*)\]\]")

VALID_BOUNDARY_STATES = frozenset({"unobserved", "observed_no_seams", "observed_with_seams"})


@dataclass(frozen=True)
class BlockSourceRef:
    """来源块指认：精确定位到页、照录版本和页内 label。"""

    page_id: str
    transcribe_version_id: int
    label: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_id": self.page_id,
            "transcribe_version_id": self.transcribe_version_id,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BlockSourceRef":
        return cls(
            page_id=str(data["page_id"]),
            transcribe_version_id=int(data["transcribe_version_id"]),
            label=str(data["label"]),
        )


@dataclass(frozen=True)
class SeamRecord:
    """骑缝记录（程序发骑缝号）。"""

    seam_id: str
    boundary_id: str
    prev_page_id: str
    next_page_id: str
    prev_pos: str
    prev_role: str
    prev_tail: str
    next_pos: str
    next_role: str
    next_head: str
    join_mode: str
    prev_block_ref: BlockSourceRef | None = None
    next_block_ref: BlockSourceRef | None = None
    applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "seam_id": self.seam_id,
            "boundary_id": self.boundary_id,
            "prev_page_id": self.prev_page_id,
            "next_page_id": self.next_page_id,
            "prev_pos": self.prev_pos,
            "prev_role": self.prev_role,
            "prev_tail": self.prev_tail,
            "next_pos": self.next_pos,
            "next_role": self.next_role,
            "next_head": self.next_head,
            "join_mode": self.join_mode,
            "prev_block_ref": self.prev_block_ref.to_dict() if self.prev_block_ref else None,
            "next_block_ref": self.next_block_ref.to_dict() if self.next_block_ref else None,
            "applied": self.applied,
        }


@dataclass(frozen=True)
class BoundaryStatusRecord:
    """每道页界的办理情况：严格区分‘还没看’与‘看过了，没有接续’。"""

    boundary_id: str
    prev_page_id: str
    next_page_id: str
    state: str = "unobserved"  # unobserved | observed_no_seams | observed_with_seams
    seam_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.state not in VALID_BOUNDARY_STATES:
            raise ValueError(f"非法的页界办理状态：{self.state!r}")


@dataclass(frozen=True)
class SegmentRecord:
    """段记录（程序发段号；改字/改归属/调序不变，拆并时旧号退役、新段领号记来源）。"""

    segment_id: str
    role: str
    text: str
    order_index: int
    source_blocks: tuple[BlockSourceRef, ...]
    belongs_to: tuple[str, ...] = ()
    note_no: str = ""
    figure_page_id: str | None = None
    figure_box: tuple[float, float, float, float] | None = None
    retired: bool = False
    derived_from: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "role": self.role,
            "text": self.text,
            "order_index": self.order_index,
            "source_blocks": [b.to_dict() for b in self.source_blocks],
            "belongs_to": list(self.belongs_to),
            "note_no": self.note_no,
            "figure_page_id": self.figure_page_id,
            "figure_box": list(self.figure_box) if self.figure_box is not None else None,
            "retired": self.retired,
            "derived_from": list(self.derived_from),
        }


@dataclass(frozen=True)
class SkippedBlockRecord:
    """略过的块不成段，另存备查。"""

    source_ref: BlockSourceRef
    text: str
    pos: str


@dataclass(frozen=True)
class GapRecord:
    """缺口编号与出处记录（全书不重，缝书后不丢；出处两种：照录块或复看结论，不假造）。"""

    gap_id: str
    page_id: str
    source_kind: str = "transcribe_block"  # "transcribe_block" | "review_decision"
    transcribe_version_id: int | None = None
    block_label: str | None = None
    decision_id: str | None = None
    decision_version_id: int | None = None

    def __post_init__(self) -> None:
        if self.source_kind == "transcribe_block":
            if self.transcribe_version_id is None or self.block_label is None:
                raise ValueError("transcribe_block 缺口必须指明 transcribe_version_id 与 block_label")
            if self.decision_id is not None or self.decision_version_id is not None:
                raise ValueError("transcribe_block 缺口不得携带 decision_id/decision_version_id")
        elif self.source_kind == "review_decision":
            if self.decision_id is None or self.decision_version_id is None:
                raise ValueError("review_decision 缺口必须指明 decision_id 与 decision_version_id")
            if self.transcribe_version_id is not None or self.block_label is not None:
                raise ValueError("review_decision 缺口不得假造照录块（transcribe_version_id/block_label 必须为 None）")
        else:
            raise ValueError(f"非法的缺口来源：{self.source_kind!r}")

    @property
    def marker(self) -> str:
        return f"[[缺:{self.gap_id}]]"

    def to_dict(self) -> dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "page_id": self.page_id,
            "source_kind": self.source_kind,
            "transcribe_version_id": self.transcribe_version_id,
            "block_label": self.block_label,
            "decision_id": self.decision_id,
            "decision_version_id": self.decision_version_id,
        }


@dataclass(frozen=True)
class MarkerCheckResult:
    """翻译收件/改稿的记号机械核对结果。"""

    ok: bool
    errors: tuple[str, ...] = ()


def extract_note_and_gap_markers(text: str) -> tuple[Counter[str], Counter[str], int]:
    """从文本中机械提取全部原注记号、缺口记号以及未编号缺口数量。"""
    note_counts = Counter(m.group(0) for m in NOTE_MARKER_RE.finditer(text))
    gap_counts = Counter(m.group(0) for m in GAP_MARKER_RE.finditer(text))
    unnumbered_gaps = text.count(UNNUMBERED_GAP_TEXT)
    return note_counts, gap_counts, unnumbered_gaps


def find_numbered_or_malformed_gap_markers(text: str) -> list[str]:
    """查找文本中所有带号或格式非法的缺口记号（照录 text、复看 insert_text 均禁止出现）。"""
    found = [m.group(0) for m in GAP_MARKER_RE.finditer(text)]
    found.extend(m.group(0) for m in MALFORMED_GAP_MARKER_RE.finditer(text))
    return found


def find_malformed_note_markers(text: str) -> list[str]:
    """查找文本中全角冒号或空/纯空白内容的非法原注记号（如 [[注：3]]、[[注:]]，照录时即判坏）。"""
    return [m.group(0) for m in MALFORMED_NOTE_MARKER_RE.finditer(text)]


def check_replacement_gap_markers(quote: str, replacement: str) -> list[str]:
    """复看改字的 replacement 只许保留同一条 quote 里原有的缺口号，不得模型自编或新增。"""
    errors: list[str] = []
    malformed = [m.group(0) for m in MALFORMED_GAP_MARKER_RE.finditer(replacement)]
    if malformed:
        errors.append(f"replacement 包含格式非法的缺口记号：{malformed}")
    quote_gaps = Counter(m.group(0) for m in GAP_MARKER_RE.finditer(quote))
    rep_gaps = Counter(m.group(0) for m in GAP_MARKER_RE.finditer(replacement))
    for marker, cnt in sorted(rep_gaps.items()):
        allowed = quote_gaps.get(marker, 0)
        if cnt > allowed:
            errors.append(
                f"replacement 不允许模型自编或新增缺口号 {marker}（quote 中 {allowed} 处，replacement 中 {cnt} 处）"
            )
    return errors


def check_translation_markers(source_text: str, translation_text: str) -> MarkerCheckResult:
    """翻译收件及改动译文共用的严格数记号核对。

    从译文取出全部原注记号和缺口记号，与原文逐种、逐次完全相等；
    多了、少了、改了、凭空添了（含原文零记号而译文新增），或译文出现未编号的
    【此处识别不清晰】或非法全角/空记号（如 [[注：3]]、[[注:]]），一律不收。
    """
    src_notes, src_gaps, _ = extract_note_and_gap_markers(source_text)
    dst_notes, dst_gaps, dst_unnumbered = extract_note_and_gap_markers(translation_text)

    errors: list[str] = []
    malformed = [m.group(0) for m in MALFORMED_MARKER_RE.finditer(translation_text)]
    if malformed:
        errors.append(f"译文包含格式非法的原注或缺口记号：{malformed}")

    if dst_unnumbered > 0:
        errors.append(
            f"译文包含 {dst_unnumbered} 处未编号的缺口记号 {UNNUMBERED_GAP_TEXT!r}"
        )

    all_note_keys = sorted(set(src_notes.keys()) | set(dst_notes.keys()))
    for key in all_note_keys:
        sc = src_notes.get(key, 0)
        dc = dst_notes.get(key, 0)
        if sc != dc:
            errors.append(f"原注记号 {key} 次数不符：原文 {sc} 次，译文 {dc} 次")

    all_gap_keys = sorted(set(src_gaps.keys()) | set(dst_gaps.keys()))
    for key in all_gap_keys:
        sc = src_gaps.get(key, 0)
        dc = dst_gaps.get(key, 0)
        if sc != dc:
            errors.append(f"缺口记号 {key} 次数不符：原文 {sc} 次，译文 {dc} 次")

    return MarkerCheckResult(ok=not errors, errors=tuple(errors))


def assign_gap_ids(
    text: str,
    *,
    page_id: str,
    transcribe_version_id: int | None = None,
    block_label: str | None = None,
    start_index: int = 1,
    source_kind: str = "transcribe_block",
    decision_id: str | None = None,
    decision_version_id: int | None = None,
) -> tuple[str, list[GapRecord], int]:
    """进底本时将【此处识别不清晰】编成全书不重的 [[缺:G0001]] 并记下出处。"""
    records: list[GapRecord] = []
    next_idx = start_index

    def _repl(_match: re.Match[str]) -> str:
        nonlocal next_idx
        gap_id = f"G{next_idx:04d}"
        next_idx += 1
        rec = GapRecord(
            gap_id=gap_id,
            page_id=page_id,
            source_kind=source_kind,
            transcribe_version_id=transcribe_version_id,
            block_label=block_label,
            decision_id=decision_id,
            decision_version_id=decision_version_id,
        )
        records.append(rec)
        return rec.marker

    replaced = re.sub(re.escape(UNNUMBERED_GAP_TEXT), _repl, text)
    return replaced, records, next_idx


def render_gaps_for_reader(
    text: str,
    gap_index: dict[str, GapRecord],
) -> tuple[str, list[GapRecord]]:
    """给读者展示时把 [[缺:Gxxxx]] 换回【此处识别不清晰】，并按译文出现顺序返回出处列表。"""
    resolved_refs: list[GapRecord] = []

    def _repl(match: re.Match[str]) -> str:
        gid = match.group(1)
        if gid not in gap_index:
            raise KeyError(f"未知缺口号：{gid!r}")
        resolved_refs.append(gap_index[gid])
        return UNNUMBERED_GAP_TEXT

    rendered = GAP_MARKER_RE.sub(_repl, text)
    return rendered, resolved_refs


@dataclass(frozen=True)
class NotePairingResult:
    """按原页配对原注记号的结果。"""

    rewritten_blocks: dict[tuple[str, str], str]  # (page_id, block_label) -> 替换成 [[注:原注段号]] 后的文本
    unmatched_refs: list[dict[str, str]] = field(default_factory=list)
    unmatched_notes: list[dict[str, str]] = field(default_factory=list)


def pair_page_note_refs(
    blocks: list[dict[str, Any]],
    note_segments_by_page_and_no: dict[tuple[str, str], str],
    *,
    continuation_note_blocks: set[tuple[str, str]] | None = None,
) -> NotePairingResult:
    """按注号实际印在的那一页配对 [[注:印刷注号]] -> [[注:原注段号]]。

    - blocks: 每项至少含 page_id、label、role、text、note_no。
    - note_segments_by_page_and_no: (page_id, printed_note_no) -> 原注段号。
    - continuation_note_blocks: 跨页长注的后半截 (page_id, label) 集合；
      续块不另算一条原注、不因 note_no 为空起疑，但其正文内引用的注号仍按续块所在页配对。
    - 配不上的记入 unmatched_refs / unmatched_notes 交复看，程序不自己修改。
    """
    cont_set = continuation_note_blocks or set()
    rewritten: dict[tuple[str, str], str] = {}
    unmatched_refs: list[dict[str, str]] = []
    referenced_keys: set[tuple[str, str]] = set()

    for blk in blocks:
        page_id = str(blk["page_id"])
        label = str(blk["label"])
        text = str(blk["text"])

        def _repl(match: re.Match[str]) -> str:
            printed_no = match.group(1)
            key = (page_id, printed_no)
            if key in note_segments_by_page_and_no:
                referenced_keys.add(key)
                return f"[[注:{note_segments_by_page_and_no[key]}]]"
            unmatched_refs.append(
                {
                    "page_id": page_id,
                    "block_label": label,
                    "printed_note_no": printed_no,
                    "reason": "注号在本页找不到对应原注",
                }
            )
            return match.group(0)

        rewritten[(page_id, label)] = NOTE_MARKER_RE.sub(_repl, text)

    unmatched_notes: list[dict[str, str]] = []
    for (page_id, printed_no), seg_id in sorted(note_segments_by_page_and_no.items()):
        if (page_id, printed_no) not in referenced_keys:
            unmatched_notes.append(
                {
                    "page_id": page_id,
                    "printed_note_no": printed_no,
                    "note_segment_id": seg_id,
                    "reason": "原注在本页找不到对应引用注号",
                }
            )

    # 校验非续块的原注块如果印刷注号为空，记起疑（跨页续块在 cont_set 中，不因此起疑）
    for blk in blocks:
        if blk.get("role") == "原注":
            key = (str(blk["page_id"]), str(blk["label"]))
            if not str(blk.get("note_no") or "").strip() and key not in cont_set:
                unmatched_notes.append(
                    {
                        "page_id": key[0],
                        "block_label": key[1],
                        "printed_note_no": "",
                        "reason": "非跨页续块的原注缺少印刷注号",
                    }
                )

    return NotePairingResult(
        rewritten_blocks=rewritten,
        unmatched_refs=unmatched_refs,
        unmatched_notes=unmatched_notes,
    )


# ============================================================================
# 读页复看的几样：插入落在哪一页、注号怎样换。段文字来处和接缝在 segment_body.py。
# 只做事务性数据表示与机械核对，不判断原文意思。
# ============================================================================

SEGMENT_NOTE_REF_RE = re.compile(r"^U\d+$")


def _is_segment_note_ref(content: str, known_segment_ids: set[str] | frozenset[str]) -> bool:
    """判断 [[注:内容]] 的内容是不是段号（而非印刷注号）。"""
    return SEGMENT_NOTE_REF_RE.match(content) is not None or content in known_segment_ids


def resolve_insert_page_id(insert_page: str, current_page_id: str, next_page_id: str | None) -> str:
    """把读页复看插入的 insert_page（本页/后一页）换成固定页号；末页填后一页是坏件。"""
    if insert_page == "本页":
        return current_page_id
    if insert_page == "后一页":
        if next_page_id is None:
            raise ValueError("末页不能填“后一页”")
        return next_page_id
    raise ValueError(f"非法 insert_page：{insert_page!r}")


def build_canonical_insert_key(
    *,
    after_anchor: str,
    resolved_page_id: str,
    insert_role: str,
    insert_text: str,
    insert_belongs_to: list[str] | tuple[str, ...],
    insert_note_no: str | None = None,
    insert_box: list[float] | tuple[float, ...] | None = None,
) -> dict[str, Any]:
    """把一条插入结论换固定页号后归一成可判重的规范键；原注的注号、图的框都纳入身份，不吞不同项。"""
    return {
        "after_anchor": after_anchor,
        "resolved_page_id": resolved_page_id,
        "insert_role": insert_role,
        "insert_text": insert_text,
        "insert_belongs_to": list(insert_belongs_to or []),
        "insert_note_no": insert_note_no,
        "insert_box": list(insert_box) if insert_box is not None else None,
    }


def are_inserts_equivalent(k1: dict[str, Any], k2: dict[str, Any]) -> bool:
    """两条插入在位置、页号、身份、文字、归属都一样时判为同一条。"""
    import json as _json

    return _json.dumps(k1, ensure_ascii=False, sort_keys=True) == _json.dumps(
        k2, ensure_ascii=False, sort_keys=True
    )


def check_reading_review_replacement_note_markers(
    quote: str,
    replacement: str,
    known_segment_ids: set[str] | frozenset[str] | None = None,
) -> list[str]:
    """读页复看改字的注号机械核对：引文里原有的 [[注:段号]] 照抄照认，新添的必须写印刷注号；
    模型自造引文里没有的段号、全角冒号、空注号都是坏件。"""
    known = frozenset(known_segment_ids or ())
    errors: list[str] = []
    malformed_quote = find_malformed_note_markers(quote)
    if malformed_quote:
        errors.append(f"quote 包含格式非法的原注记号：{malformed_quote}")
    malformed = find_malformed_note_markers(replacement)
    if malformed:
        errors.append(f"replacement 包含格式非法的原注记号：{malformed}")
    quote_notes = Counter(m.group(0) for m in NOTE_MARKER_RE.finditer(quote))
    rep_notes = Counter(m.group(0) for m in NOTE_MARKER_RE.finditer(replacement))
    for marker, cnt in sorted(rep_notes.items()):
        content = marker[4:-2]
        if _is_segment_note_ref(content, known):
            if quote_notes.get(marker, 0) < cnt:
                errors.append(f"replacement 新增了引文里没有的原注段号 {marker}")
    return errors


def check_reading_review_insert_note_markers(
    text: str,
    known_segment_ids: set[str] | frozenset[str] | None = None,
) -> list[str]:
    """读页复看插入的注号机械核对：插入里只许写印刷注号，段号、全角冒号、空注号都是坏件。"""
    known = frozenset(known_segment_ids or ())
    errors: list[str] = []
    malformed = find_malformed_note_markers(text)
    if malformed:
        errors.append(f"插入 insert_text 包含格式非法的原注记号：{malformed}")
    for m in NOTE_MARKER_RE.finditer(text):
        content = m.group(1)
        if _is_segment_note_ref(content, known):
            errors.append(f"插入 insert_text 禁止出现原注段号 {m.group(0)}（应写印刷注号）")
    return errors


@dataclass(frozen=True)
class ReviewNoteResolveResult:
    """复看新添印刷注号按实际印在页配对的结果。"""

    rewritten_text: str
    doubts: list[dict[str, Any]] = field(default_factory=list)


def resolve_review_note_markers(
    text: str,
    preserved_segment_note_markers: Counter[str],
    candidate_page_ids: list[str] | tuple[str, ...],
    note_candidates_by_page_and_no: dict[tuple[str, str], list[str]],
) -> ReviewNoteResolveResult:
    """复看里新添的 [[注:印刷注号]] 按实际印在的那一页配对成 [[注:原注段号]]。

    原有 [[注:段号]] 照旧保留不被当印刷号重配；同一页有两条同样的印刷注号、或说不清哪一页，
    不配，原样留着并记一处疑问。
    """
    doubts: list[dict[str, Any]] = []
    known_segment_ids = {seg for segs in note_candidates_by_page_and_no.values() for seg in segs}
    unique_pages = list(dict.fromkeys(candidate_page_ids))  # 候选页先去重

    def _repl(match: re.Match[str]) -> str:
        marker = match.group(0)
        if marker in preserved_segment_note_markers:
            return marker
        content = match.group(1)
        # 已换成段号的，按段号核对，不再当印刷号配
        if _is_segment_note_ref(content, known_segment_ids):
            if content not in known_segment_ids:
                doubts.append(
                    {"source_kind": "note_unknown_segment", "marker": marker, "segment_id": content}
                )
            return marker
        printed_no = content
        # 候选页去重后多于一页就是说不清哪一页；一页也没有也起疑，不许抛错
        if len(unique_pages) > 1:
            doubts.append(
                {
                    "source_kind": "note_ambiguous_page",
                    "printed_note_no": printed_no,
                    "marker": marker,
                    "candidate_page_ids": list(unique_pages),
                }
            )
            return marker
        if len(unique_pages) == 0:
            doubts.append(
                {"source_kind": "note_ambiguous_page", "printed_note_no": printed_no, "marker": marker}
            )
            return marker
        page = unique_pages[0]
        segs = note_candidates_by_page_and_no.get((page, printed_no))
        if not segs:
            doubts.append(
                {
                    "source_kind": "note_unmatched_printed_no",
                    "printed_note_no": printed_no,
                    "marker": marker,
                    "page_id": page,
                }
            )
            return marker
        if len(segs) != 1:
            doubts.append(
                {
                    "source_kind": "note_duplicate_printed_no",
                    "printed_note_no": printed_no,
                    "marker": marker,
                    "page_id": page,
                    "candidate_segment_ids": list(segs),
                }
            )
            return marker
        return f"[[注:{segs[0]}]]"

    rewritten = NOTE_MARKER_RE.sub(_repl, text)
    return ReviewNoteResolveResult(rewritten_text=rewritten, doubts=doubts)


def pair_page_note_refs_strict(
    blocks: list[dict[str, Any]],
    note_candidates: list[tuple[str, str, str]],
    *,
    continuation_note_blocks: set[tuple[str, str]] | None = None,
) -> NotePairingResult:
    """严格按原页配对注号：本页同一印刷注号出现两条原注时不配，记起疑，原样留着。

    双向都报：正文里找不到注的（unmatched_refs）、注没有正文引用的（unmatched_notes）；
    跨页长注的后半截照旧不算（不在 note_candidates 里，也不会因缺印刷注号起疑）。
    """
    by_key: dict[tuple[str, str], list[str]] = {}
    known_segment_ids: set[str] = set()
    for page_id, printed_no, seg_id in note_candidates:
        by_key.setdefault((str(page_id), str(printed_no)), []).append(str(seg_id))
        known_segment_ids.add(str(seg_id))
    cont_set = continuation_note_blocks or set()

    rewritten: dict[tuple[str, str], str] = {}
    unmatched_refs: list[dict[str, Any]] = []
    referenced_keys: set[tuple[str, str]] = set()
    referenced_segment_ids: set[str] = set()
    for blk in blocks:
        page_id = str(blk["page_id"])
        label = str(blk["label"])
        text = str(blk["text"])

        def _repl(match: re.Match[str]) -> str:
            content = match.group(1)
            # 已换成段号的，按段号核对，不再当印刷号配
            if _is_segment_note_ref(content, known_segment_ids):
                referenced_segment_ids.add(content)
                if content not in known_segment_ids:
                    unmatched_refs.append(
                        {
                            "page_id": page_id,
                            "block_label": label,
                            "source_kind": "note_unknown_segment",
                            "segment_id": content,
                            "reason": "指向不存在的段号",
                        }
                    )
                return match.group(0)
            printed_no = content
            key = (page_id, printed_no)
            segs = by_key.get(key)
            if segs is None:
                unmatched_refs.append(
                    {
                        "page_id": page_id,
                        "block_label": label,
                        "printed_note_no": printed_no,
                        "source_kind": "note_unmatched_ref",
                        "reason": "注号在本页找不到对应原注",
                    }
                )
                return match.group(0)
            if len(segs) != 1:
                unmatched_refs.append(
                    {
                        "page_id": page_id,
                        "block_label": label,
                        "printed_note_no": printed_no,
                        "source_kind": "note_duplicate_printed_no",
                        "candidate_segment_ids": list(segs),
                        "reason": "本页有两条同样的印刷注号，不配",
                    }
                )
                return match.group(0)
            referenced_keys.add(key)
            return f"[[注:{segs[0]}]]"

        rewritten[(page_id, label)] = NOTE_MARKER_RE.sub(_repl, text)

    # 反向：注没有正文引用的（原注在本页找不到对应引用注号）；已按段号引用的不报孤注
    unmatched_notes: list[dict[str, Any]] = []
    for (page_id, printed_no), segs in sorted(by_key.items()):
        if (page_id, printed_no) in referenced_keys:
            continue
        for seg_id in segs:
            if seg_id in referenced_segment_ids:
                continue
            unmatched_notes.append(
                {
                    "page_id": page_id,
                    "printed_note_no": printed_no,
                    "note_segment_id": seg_id,
                    "reason": "原注在本页找不到对应引用注号",
                }
            )

    # 反向补充：非续块的原注缺印刷注号（跨页续块例外）
    for blk in blocks:
        if blk.get("role") == "原注":
            key = (str(blk["page_id"]), str(blk["label"]))
            if not str(blk.get("note_no") or "").strip() and key not in cont_set:
                unmatched_notes.append(
                    {
                        "page_id": key[0],
                        "block_label": key[1],
                        "printed_note_no": "",
                        "reason": "非跨页续块的原注缺少印刷注号",
                    }
                )

    return NotePairingResult(
        rewritten_blocks=rewritten,
        unmatched_refs=unmatched_refs,
        unmatched_notes=unmatched_notes,
    )
