"""段的正文：一截一截，用缝接起来。

    段正文 = 截 (开缝 截)*
    截     = 有序来源链 + 现字串列表
    来源链 = 原始单元 (闭缝 原始单元)*

三件事分开记：原始单元记“这里本来有什么”（一块照录，或者一次复看插入），现字记“现在写着什么、
谁写的”，缝记“怎样接起来”。整段文字、第几个字、来源块清单、来自哪几页都由它们算出来，不另存。
只做事务性表示，不判断原文意思。

下面几条构造时就查，查不过的造不出来；每个操作只交回新值，也就受同一套检查：

1. 整段文字正好是各截现字依次接上，中间只夹“加一个空格接”的那个空格、“换一行接”的那个换行。它们归缝，没有字源。
2. 现字里每个字恰好一个字源：照录的某一块，或者某一条复看结论。
3. 原始单元只有两种来历：照录块、复看插入。改字结论只给新字作证，不算插入。单元按完整身份去重。
4. 每一截至少一个单元，现字可以为空。单元比缝（开的加合上的）正好多一个。
5. 照录字源必须是本截的单元，先后和单元的先后一致。
6. 去连字符的缝存着摘下来的那一个字和它的字源；照录的字源只能是这道缝左边的单元。
7. 缝号在段里不重，包括已经合上的。
8. 缝记着接的当时两边的字和第一次的接法，改接以后不覆盖。
9. 段里插入单元的结论只给它自己那一截的字作字源（现字和摘下的字都算），不能又当改字结论。

能在段内查的只是成员关系和这几条先后；一条结论是不是真的这样写过、全书次序对不对，
要对着原件，由装书以后的全书核对管。

做不到的一律报 SegmentRefused（code 是稳定的原因代号），原来的段不变。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Sequence, Union

from .models import UNNUMBERED_GAP_TEXT, BlockSourceRef

JOIN_REMOVE_HYPHEN = "去掉连字符直接接"
JOIN_AS_IS = "照原样直接接"
JOIN_ADD_SPACE = "加一个空格接"
JOIN_NEW_LINE = "换一行接"  # 只有表用：断在两行之间的，接起来还是两行
SEAM_JOIN_MODES: tuple[str, ...] = (JOIN_REMOVE_HYPHEN, JOIN_AS_IS, JOIN_ADD_SPACE, JOIN_NEW_LINE)
_GLUE = {JOIN_ADD_SPACE: " ", JOIN_NEW_LINE: "\n"}

# 行末断词用的连字符：普通、连字符、不断行连字符、软连字符、双斜连字符。破折号不算。
HYPHEN_CHARS = frozenset("-\u2010\u2011\u00ad\u2e17")

# 改字不许切开的记号：原注号、缺口号、还没编号的缺口。
_MARKER_RE = re.compile(r"\[\[(?:注|缺):[^\[\]]+\]\]|" + re.escape(UNNUMBERED_GAP_TEXT))


def _marker_kind(text: str) -> str | None:
    """完整且内容不空白的记号是哪一类；不是这样的记号交回 None。"""
    if text == UNNUMBERED_GAP_TEXT:
        return "unnumbered_gap"
    if not _MARKER_RE.fullmatch(text) or not text[4:-2].strip():
        return None
    return "note" if text.startswith("[[注:") else "gap"


# 换号只有两种：注换注，没发号的缺口发号。
_RENUMBER_KINDS = frozenset({("note", "note"), ("unnumbered_gap", "gap")})


class SegmentRefused(ValueError):
    """这样造、改、接、拆不行；段保持原样。code 是稳定的原因代号，说明在文字里。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _refuse(message: str, code: str = "invalid") -> SegmentRefused:
    return SegmentRefused(code, message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _exact_keys(data: Any, keys: tuple[str, ...], what: str) -> None:
    """不缺也不多：多出来的字段可能和算出来的对不上，不许悄悄丢掉。"""
    if not isinstance(data, dict):
        raise _refuse(f"{what}必须为对象")
    if set(data) != set(keys):
        raise _refuse(f"{what}字段不对：应为 {sorted(keys)}，实为 {sorted(map(str, data))}")


def _require_list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise _refuse(f"{what}必须为列表")
    return value


def _tuple_of(value: Any, types: Any, what: str) -> tuple:
    if not isinstance(value, (tuple, list)) or not all(isinstance(v, types) for v in value):
        raise _refuse(f"{what}的类型不对", "bad_argument")
    return tuple(value)


# --- 原始单元、字源、现字 ---


@dataclass(frozen=True)
class InsertUnit:
    """一次复看插入：写在固定页上的某一版插入结论。"""

    page_id: str
    decision_id: str
    decision_version_id: int


Unit = Union[BlockSourceRef, InsertUnit]

_BLOCK_UNIT = "transcribe_block"
_INSERT_UNIT = "review_insert"


def _check_unit(unit: Any) -> None:
    if isinstance(unit, BlockSourceRef):
        ok = _is_name(unit.page_id) and _is_name(unit.label) and _is_int(unit.transcribe_version_id)
    elif isinstance(unit, InsertUnit):
        ok = _is_name(unit.page_id) and _is_name(unit.decision_id) and _is_int(unit.decision_version_id)
    else:
        ok = False
    if not ok:
        raise _refuse(f"原始单元必须是写全了的照录块或复看插入：{unit!r}", "bad_argument")


def _unit_to_dict(unit: Unit) -> dict[str, Any]:
    if isinstance(unit, BlockSourceRef):
        return {"unit_kind": _BLOCK_UNIT, **unit.to_dict()}
    return {
        "unit_kind": _INSERT_UNIT,
        "page_id": unit.page_id,
        "decision_id": unit.decision_id,
        "decision_version_id": unit.decision_version_id,
    }


def _unit_from_dict(data: Any) -> Unit:
    kind = data.get("unit_kind") if isinstance(data, dict) else None
    if kind == _BLOCK_UNIT:
        _exact_keys(data, ("unit_kind", "page_id", "transcribe_version_id", "label"), "照录单元")
        unit: Unit = BlockSourceRef(data["page_id"], data["transcribe_version_id"], data["label"])
    elif kind == _INSERT_UNIT:
        _exact_keys(data, ("unit_kind", "page_id", "decision_id", "decision_version_id"), "插入单元")
        unit = InsertUnit(data["page_id"], data["decision_id"], data["decision_version_id"])
    else:
        raise _refuse(f"原始单元种类不认识：{kind!r}")
    _check_unit(unit)
    return unit


_SOURCE_KEYS = (
    "source_kind",
    "page_id",
    "transcribe_version_id",
    "block_label",
    "decision_id",
    "decision_version_id",
)


@dataclass(frozen=True)
class TextSource:
    """一串字的字源：照录的某一块，或者某一页的某一条复看结论。两种不混，不假造照录块。"""

    source_kind: str  # "transcribe_block" | "review_decision"
    page_id: str
    transcribe_version_id: int | None = None
    block_label: str | None = None
    decision_id: str | None = None
    decision_version_id: int | None = None

    def __post_init__(self) -> None:
        if not _is_name(self.page_id):
            raise _refuse("字源必须指明非空 page_id")
        if self.source_kind == "transcribe_block":
            if not _is_int(self.transcribe_version_id) or not _is_name(self.block_label):
                raise _refuse("照录字源必须指明 transcribe_version_id 与 block_label")
            if self.decision_id is not None or self.decision_version_id is not None:
                raise _refuse("照录字源不得携带 decision_id/decision_version_id")
        elif self.source_kind == "review_decision":
            if not _is_name(self.decision_id) or not _is_int(self.decision_version_id):
                raise _refuse("复看字源必须指明 decision_id 与 decision_version_id")
            if self.transcribe_version_id is not None or self.block_label is not None:
                raise _refuse("复看字源不得假造照录块")
        else:
            raise _refuse(f"非法的字源种类：{self.source_kind!r}")

    @classmethod
    def from_block(cls, block: BlockSourceRef) -> "TextSource":
        return cls("transcribe_block", block.page_id, block.transcribe_version_id, block.label)

    @classmethod
    def from_decision(cls, page_id: str, decision_id: str, decision_version_id: int) -> "TextSource":
        return cls("review_decision", page_id, decision_id=decision_id, decision_version_id=decision_version_id)

    @property
    def block(self) -> BlockSourceRef | None:
        if self.source_kind != "transcribe_block":
            return None
        return BlockSourceRef(self.page_id, self.transcribe_version_id, self.block_label)


@dataclass(frozen=True)
class TextRun:
    """字源相同、连着的一串字；不许为空。"""

    text: str
    source: TextSource

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise _refuse("一串字不能为空")
        if not isinstance(self.source, TextSource):
            raise _refuse("一串字必须有字源", "bad_argument")

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, **{k: getattr(self.source, k) for k in _SOURCE_KEYS}}

    @classmethod
    def from_dict(cls, data: Any) -> "TextRun":
        _exact_keys(data, ("text", *_SOURCE_KEYS), "一串字")
        return cls(data["text"], TextSource(**{k: data[k] for k in _SOURCE_KEYS}))


def _insert_identity(source: TextSource) -> InsertUnit | None:
    """复看字源按完整身份对应的插入单元写法；照录字源交回 None。"""
    if source.source_kind != "review_decision":
        return None
    return InsertUnit(source.page_id, source.decision_id, source.decision_version_id)


def _cut_runs(runs: tuple[TextRun, ...], start: int, end: int) -> tuple[TextRun, ...]:
    """取出 [start, end) 的字，字源照旧。"""
    out: list[TextRun] = []
    pos = 0
    for run in runs:
        text = run.text[max(start - pos, 0) : max(end - pos, 0)]
        if text:
            out.append(TextRun(text, run.source))
        pos += len(run.text)
    return tuple(out)


# --- 缝、截 ---

_SEAM_KEYS = ("seam_id", "join_mode", "first_join_mode", "left_original_text", "right_original_text", "removed")


@dataclass(frozen=True)
class Seam:
    """一道缝：现在的接法和摘下的连字符，和第一次接的当时两边的字、接法。

    first_join_mode 只在改接以后和现在的接法不同时才写，相同就是 None。原来的字只供查考，拆段不靠它。
    """

    seam_id: str
    join_mode: str
    left_original_text: str
    right_original_text: str
    removed: TextRun | None = None
    first_join_mode: str | None = None

    def __post_init__(self) -> None:
        if not _is_name(self.seam_id):
            raise _refuse("缝必须有非空 seam_id", "bad_argument")
        if self.join_mode not in SEAM_JOIN_MODES:
            raise _refuse(f"缝 {self.seam_id!r} 的接法非法：{self.join_mode!r}", "bad_join_mode")
        first = self.first_join_mode
        if first is not None and (first not in SEAM_JOIN_MODES or first == self.join_mode):
            raise _refuse(f"缝 {self.seam_id!r} 的首次接法写法不对：{first!r}", "bad_join_mode")
        if not isinstance(self.left_original_text, str) or not isinstance(self.right_original_text, str):
            raise _refuse(f"缝 {self.seam_id!r} 必须存两边原来的字")
        if (first or self.join_mode) == JOIN_REMOVE_HYPHEN:
            if self.left_original_text[-1:] not in HYPHEN_CHARS:
                raise _refuse(f"缝 {self.seam_id!r} 第一次就去连字符，左边原来的字末尾却没有连字符")
        if self.join_mode == JOIN_REMOVE_HYPHEN:
            if not isinstance(self.removed, TextRun) or self.removed.text not in HYPHEN_CHARS:
                raise _refuse(f"缝 {self.seam_id!r} 去掉了连字符，必须存着摘下来的那一个")
        elif self.removed is not None:
            raise _refuse(f"缝 {self.seam_id!r} 没有去连字符，不该存着连字符")

    @property
    def glue(self) -> str:
        return _GLUE.get(self.join_mode, "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "seam_id": self.seam_id,
            "join_mode": self.join_mode,
            "first_join_mode": self.first_join_mode,
            "left_original_text": self.left_original_text,
            "right_original_text": self.right_original_text,
            "removed": None if self.removed is None else self.removed.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Seam":
        _exact_keys(data, _SEAM_KEYS, "缝")
        removed = data["removed"]
        return cls(
            data["seam_id"],
            data["join_mode"],
            data["left_original_text"],
            data["right_original_text"],
            None if removed is None else TextRun.from_dict(removed),
            data["first_join_mode"],
        )


@dataclass(frozen=True)
class Link:
    """来源链上的一项：一个原始单元，和它前面那道已经合上的缝（链头没有）。"""

    unit: Unit
    closed_seam: Seam | None = None


@dataclass(frozen=True)
class Piece:
    """两道开缝之间的一截。"""

    origin: tuple[Link, ...]
    runs: tuple[TextRun, ...] = ()

    def __post_init__(self) -> None:
        origin = _tuple_of(self.origin, Link, "来源链")
        if not origin:
            raise _refuse("每一截至少要有一个原始单元")
        merged: list[TextRun] = []
        for run in _tuple_of(self.runs, TextRun, "一截的现字"):  # 字源相同、连着的并成一串，写法唯一
            if merged and merged[-1].source == run.source:
                merged[-1] = TextRun(merged[-1].text + run.text, run.source)
            else:
                merged.append(run)
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "runs", tuple(merged))

        for i, link in enumerate(origin):
            _check_unit(link.unit)
            if (link.closed_seam is None) != (i == 0) or not (i == 0 or isinstance(link.closed_seam, Seam)):
                raise _refuse("来源链除链头外，每个单元前面必须有一道合上的缝")

        used = [self._index_of(run.source) for run in self.runs]
        used = [i for i in used if i is not None]
        if used != sorted(used):
            raise _refuse("现字的先后和原始单元的先后不一致")

        for i, link in enumerate(origin[1:], start=1):
            removed = link.closed_seam.removed
            if removed is None:
                continue
            j = self._index_of(removed.source)
            if j is None:
                continue
            if j >= i:
                raise _refuse(f"缝 {link.closed_seam.seam_id!r} 摘下的连字符记在了缝的右边")
            if any(j < k < i for k in used):
                raise _refuse(f"缝 {link.closed_seam.seam_id!r} 左边还有比摘下的连字符更靠后的字")

    def _index_of(self, source: TextSource) -> int | None:
        """字源在来源链上的第几个单元；改字结论不是单元，没有次序可核，交回 None。"""
        unit = source.block or _insert_identity(source)
        for i, link in enumerate(self.origin):
            if link.unit == unit:
                return i
        if source.block is not None:
            raise _refuse(f"文字写着来自 {unit!r}，这一截的来源链里却没有它")
        return None

    @property
    def units(self) -> tuple[Unit, ...]:
        return tuple(link.unit for link in self.origin)

    @property
    def closed_seams(self) -> tuple[Seam, ...]:
        return tuple(link.closed_seam for link in self.origin[1:])

    @property
    def text(self) -> str:
        return "".join(run.text for run in self.runs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": [
                {
                    "closed_seam": None if link.closed_seam is None else link.closed_seam.to_dict(),
                    "unit": _unit_to_dict(link.unit),
                }
                for link in self.origin
            ],
            "runs": [r.to_dict() for r in self.runs],
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Piece":
        _exact_keys(data, ("origin", "runs"), "一截")
        origin = []
        for raw in _require_list(data["origin"], "一截的 origin"):
            _exact_keys(raw, ("closed_seam", "unit"), "来源链的一项")
            seam = raw["closed_seam"]
            origin.append(Link(_unit_from_dict(raw["unit"]), None if seam is None else Seam.from_dict(seam)))
        return cls(tuple(origin), tuple(TextRun.from_dict(r) for r in _require_list(data["runs"], "一截的 runs")))


def _take_hyphen(piece: Piece, seam_id: str) -> tuple[Piece, TextRun]:
    """摘下紧挨着缝的那个连字符；这一截末尾没有就不接，不越过空截往前借。"""
    if piece.text[-1:] not in HYPHEN_CHARS:
        raise _refuse(f"缝 {seam_id!r} 要去连字符，紧挨着它的那一截末尾却没有连字符", "no_hyphen")
    size = len(piece.text)
    (removed,) = _cut_runs(piece.runs, size - 1, size)
    return Piece(piece.origin, _cut_runs(piece.runs, 0, size - 1)), removed


# --- 引文和落笔范围 ---


def _marker_units(text: str) -> list[str]:
    """一个完整记号算一个单位，其余按字符。"""
    units: list[str] = []
    pos = 0
    for found in _MARKER_RE.finditer(text):
        units += text[pos : found.start()]
        units.append(found.group(0))
        pos = found.end()
    units += text[pos:]
    return units


def narrow_change(quote: str, replacement: str) -> tuple[int, int, str] | None:
    """引文整个换成 replacement，实际要动引文里的哪一段：交回 (起, 止, 换上的字)，相同交回 None。

    去掉两边能唯一保留的相同前后文。重复字让改动有好几个落点时，取盖住所有落点的最小一段，
    不把它推到某一边。起等于止表示能唯一定位的纯添字。
    """
    if not isinstance(quote, str) or not isinstance(replacement, str):
        raise _refuse("引文和替换必须是字符串", "bad_argument")
    if quote == replacement:
        return None
    old, new = _marker_units(quote), _marker_units(replacement)
    shorter = min(len(old), len(new))
    head = 0
    while head < shorter and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < shorter and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    if head + tail <= shorter:
        first, last = head, len(old) - tail
    else:  # 相同的前后文互相重叠，保留哪一段说不清
        first, last = shorter - tail, head + len(old) - shorter
    changed = "".join(new[first : len(new) - (len(old) - last)])
    return len("".join(old[:first])), len("".join(old[:last])), changed


# --- 段 ---


@dataclass(frozen=True)
class SegmentBody:
    """一段的正文。不可变：改、接、拆都交回新的。"""

    pieces: tuple[Piece, ...]
    seams: tuple[Seam, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pieces", _tuple_of(self.pieces, Piece, "段的各截"))
        object.__setattr__(self, "seams", _tuple_of(self.seams, Seam, "段的缝"))
        if len(self.pieces) != len(self.seams) + 1:
            raise _refuse(f"截数必须等于缝数加一：{len(self.pieces)} 截，{len(self.seams)} 道缝")
        ids = [s.seam_id for s in self.seams] + [s.seam_id for p in self.pieces for s in p.closed_seams]
        if len(set(ids)) != len(ids):
            raise _refuse(f"缝号在一段里重了：{ids}", "duplicate_seam")
        units = self.units
        if len(set(units)) != len(units):
            raise _refuse(f"同一个原始单元在一段里出现了两次：{units!r}", "duplicate_source")
        home = {u: k for k, p in enumerate(self.pieces) for u in p.units if isinstance(u, InsertUnit)}
        for k, piece in enumerate(self.pieces):
            used = [run.source for run in piece.runs]
            used += [s.removed.source for s in piece.closed_seams if s.removed is not None]
            if k < len(self.seams) and self.seams[k].removed is not None:
                used.append(self.seams[k].removed.source)
            for source in used:
                if home.get(_insert_identity(source), k) != k:
                    raise _refuse(f"插入结论 {source.decision_id!r} 的字记到了别的截上", "misplaced_source")
        for i in range(len(self.seams)):
            self._left_of(i)  # 摘下的连字符放得回左边那一截

    def _left_of(self, k: int) -> Piece:
        """第 k 道缝左边那一截，摘下来的连字符已经照原来的字源放回末尾。"""
        piece, removed = self.pieces[k], self.seams[k].removed
        return piece if removed is None else Piece(piece.origin, piece.runs + (removed,))

    # --- 造 ---

    @classmethod
    def from_block(cls, block: BlockSourceRef, text: str) -> "SegmentBody":
        """一块照录块原样成段；图没有说明的，文字为空。"""
        if not isinstance(block, BlockSourceRef) or not isinstance(text, str):
            raise _refuse("照录成段要给照录块和字符串", "bad_argument")
        runs = (TextRun(text, TextSource.from_block(block)),) if text else ()
        return cls((Piece((Link(block),), runs),))

    @classmethod
    def from_review(cls, text: str, source: TextSource) -> "SegmentBody":
        """复看插入的一段。图没有说明的，文字为空；别的空插入由收件检查判坏件。"""
        if not isinstance(source, TextSource) or source.source_kind != "review_decision":
            raise _refuse("复看插入的段，字源必须是复看结论", "bad_argument")
        if not isinstance(text, str):
            raise _refuse("插入的文字必须是字符串", "bad_argument")
        unit = InsertUnit(source.page_id, source.decision_id, source.decision_version_id)
        return cls((Piece((Link(unit),), (TextRun(text, source),) if text else ()),))

    # --- 算出来的，不另存 ---

    @property
    def text(self) -> str:
        return "".join(text for text, _ in self._cells())

    @property
    def units(self) -> tuple[Unit, ...]:
        return tuple(u for p in self.pieces for u in p.units)

    @property
    def source_blocks(self) -> tuple[BlockSourceRef, ...]:
        return tuple(u for u in self.units if isinstance(u, BlockSourceRef))

    @property
    def unit_pages(self) -> tuple[str, ...]:
        """原始单元所在的页，照来源链的书序。字删空了照样算。"""
        return tuple(dict.fromkeys(u.page_id for u in self.units))

    def pages(self, page_order: Sequence[str] | None = None) -> tuple[str, ...]:
        """来自哪几页：原始单元的页，加上现字的复看字源页。

        给了应办页单就按页单排。没给的，只有现字没带来别的页时才排得出，否则拒绝，不按页号字样猜。
        """
        needed = dict.fromkeys(self.unit_pages)
        for piece in self.pieces:
            needed.update(dict.fromkeys(run.source.page_id for run in piece.runs))
        if page_order is None:
            if len(needed) != len(self.unit_pages):
                raise _refuse(f"现字另有来自别页的复看字源，要按应办页单才排得出次序：{list(needed)}", "need_page_order")
            return self.unit_pages
        order = _tuple_of(page_order, str, "应办页单")
        if len(set(order)) != len(order):
            raise _refuse("应办页单里页号重了", "bad_argument")
        missing = [p for p in needed if p not in order]
        if missing:
            raise _refuse(f"应办页单里没有这些页：{missing}", "page_not_in_order")
        return tuple(p for p in order if p in needed)

    def spans(self) -> tuple[tuple[int, int, TextSource | None], ...]:
        """第几个字到第几个字来自哪里；接法添的空格字源写 None。"""
        out: list[tuple[int, int, TextSource | None]] = []
        pos = 0
        for text, source in self._cells():
            if text:
                out.append((pos, pos + len(text), source))
                pos += len(text)
        return tuple(out)

    def _cells(self):
        for i, piece in enumerate(self.pieces):
            if i:
                yield self.seams[i - 1].glue, None
            for run in piece.runs:
                yield run.text, run.source

    def _piece_ranges(self) -> list[tuple[int, int]]:
        ranges: list[tuple[int, int]] = []
        pos = 0
        for i, piece in enumerate(self.pieces):
            if i:
                pos += len(self.seams[i - 1].glue)
            ranges.append((pos, pos + len(piece.text)))
            pos += len(piece.text)
        return ranges

    # --- 改 ---

    def _check_range(self, start: Any, end: Any) -> None:
        """非空半开区间，两头都不许落在记号中间。"""
        if not _is_int(start) or not _is_int(end):
            raise _refuse("区间两端必须是整数", "bad_argument")
        if not 0 <= start < end <= len(self.text):
            raise _refuse(f"替换区间非法：[{start}, {end})，正文长度 {len(self.text)}", "bad_range")
        for found in _MARKER_RE.finditer(self.text):
            if found.start() < start < found.end() or found.start() < end < found.end():
                raise _refuse(f"区间 [{start}, {end}) 把记号 {found.group(0)} 切开了", "cuts_marker")

    def _check_edit(self, new_text: Any, source: Any) -> None:
        if not isinstance(new_text, str):
            raise _refuse("换上的字必须是字符串，删字写空串", "bad_argument")
        if not isinstance(source, TextSource) or source.source_kind != "review_decision":
            raise _refuse("改字的字源必须是复看结论；程序换号走 renumber", "bad_argument")
        if _insert_identity(source) in self.units:
            raise _refuse(f"结论 {source.decision_id!r} 是插入，不能又当改字", "misplaced_source")

    def replace(self, start: int, end: int, new_text: str, source: TextSource) -> "SegmentBody":
        """复看改字：把整段文字的 [start, end) 换成 new_text。空串就是删。

        只在一截之内的不碰缝。跨缝或改到缝的空格的，碰到的几截并成一截，那几道缝合进来源链。
        """
        self._check_range(start, end)
        self._check_edit(new_text, source)
        ranges = self._piece_ranges()
        # 起点归最后一个不晚于它开始的截，终点归最前一个不早于它结束的截。两头是同一截，就只动那一截；
        # 不是，中间的缝都被碰到。区间不为空，所以挤在边上的空截不会被误算进来。
        first = max(i for i, (s, _) in enumerate(ranges) if s <= start)
        last = min(i for i, (_, e) in enumerate(ranges) if e >= end)
        head = _cut_runs(self.pieces[first].runs, 0, start - ranges[first][0])
        tail = _cut_runs(self.pieces[last].runs, max(end - ranges[last][0], 0), len(self.pieces[last].text))
        middle = (TextRun(new_text, source),) if new_text else ()
        origin = list(self.pieces[first].origin)
        for i in range(first + 1, last + 1):
            head_link, *rest = self.pieces[i].origin
            origin.append(Link(head_link.unit, self.seams[i - 1]))
            origin.extend(rest)
        fused = Piece(tuple(origin), head + middle + tail)
        return SegmentBody(
            self.pieces[:first] + (fused,) + self.pieces[last + 1 :],
            self.seams[:first] + self.seams[last:],
        )

    def _insert(self, k: int, offset: int, new_text: str, source: TextSource) -> "SegmentBody":
        piece = self.pieces[k]
        runs = (
            _cut_runs(piece.runs, 0, offset)
            + (TextRun(new_text, source),)
            + _cut_runs(piece.runs, offset, len(piece.text))
        )
        return SegmentBody(self.pieces[:k] + (Piece(piece.origin, runs),) + self.pieces[k + 1 :], self.seams)

    def revise(self, start: int, end: int, replacement: str, source: TextSource) -> "SegmentBody":
        """落笔用：引文在 [start, end)，整条换成 replacement。只缩一次范围，只动实际改了的地方。"""
        self._check_range(start, end)
        self._check_edit(replacement, source)
        change = narrow_change(self.text[start:end], replacement)
        if change is None:
            return self
        left, right, changed = start + change[0], start + change[1], change[2]
        if left < right:
            return self.replace(left, right, changed, source)
        ranges = self._piece_ranges()
        at = [k for k, (s, e) in enumerate(ranges) if s <= left <= e]
        if len(at) != 1:  # 正落在缝上，不猜左右：看引文在哪一截
            at = [k for k, (s, e) in enumerate(ranges) if s <= start and end <= e]
            if not at:
                return self.replace(start, end, replacement, source)
        return self._insert(at[0], left - ranges[at[0]][0], changed, source)

    def renumber(self, start: int, end: int, marker: str) -> "SegmentBody":
        """换号：注换注（换段号、重挂），或给没编号的缺口发号。字源、单元、缝都不变。"""
        self._check_range(start, end)
        old = _marker_kind(self.text[start:end])
        if old is None:
            raise _refuse(f"换号只换一个完整记号，不是 {self.text[start:end]!r}", "not_a_marker")
        new = _marker_kind(marker) if isinstance(marker, str) else None
        if new is None:
            raise _refuse(f"换上的必须是一个完整记号：{marker!r}", "bad_argument")
        if (old, new) not in _RENUMBER_KINDS:
            raise _refuse(f"只能注换注、给缺口发号：{self.text[start:end]!r} 换不成 {marker!r}", "marker_kind")
        ranges = self._piece_ranges()
        k = next((i for i, (s, e) in enumerate(ranges) if s <= start and end <= e), None)
        if k is None:
            raise _refuse("记号跨过了缝，说不清算哪一边", "crosses_seam")
        piece, offset = self.pieces[k], ranges[k][0]
        covered = _cut_runs(piece.runs, start - offset, end - offset)
        if len(covered) != 1:
            raise _refuse("记号的字来自两个字源，说不清新号算谁的", "mixed_source")
        runs = (
            _cut_runs(piece.runs, 0, start - offset)
            + (TextRun(marker, covered[0].source),)
            + _cut_runs(piece.runs, end - offset, len(piece.text))
        )
        return SegmentBody(self.pieces[:k] + (Piece(piece.origin, runs),) + self.pieces[k + 1 :], self.seams)

    # --- 接、拆、改接 ---

    def join(self, right: "SegmentBody", seam_id: str, join_mode: str) -> "SegmentBody":
        """把 right 接在后面，中间留一道缝。"""
        if not isinstance(right, SegmentBody):
            raise _refuse("只能接另一段", "bad_argument")
        if join_mode not in SEAM_JOIN_MODES:
            raise _refuse(f"接法非法：{join_mode!r}", "bad_join_mode")
        last, removed = self.pieces[-1], None
        if join_mode == JOIN_REMOVE_HYPHEN:
            last, removed = _take_hyphen(last, seam_id)
        seam = Seam(seam_id, join_mode, self.text, right.text, removed)
        return SegmentBody(self.pieces[:-1] + (last,) + right.pieces, self.seams + (seam,) + right.seams)

    def _open_seam(self, seam_id: str) -> int:
        k = next((i for i, s in enumerate(self.seams) if s.seam_id == seam_id), None)
        if k is not None:
            return k
        if any(s.seam_id == seam_id for p in self.pieces for s in p.closed_seams):
            raise _refuse(f"缝 {seam_id!r} 被后来的改字跨过，已经分不出哪边是哪边的", "closed_seam")
        raise _refuse(f"段里没有这道缝：{seam_id!r}", "unknown_seam")

    def split(self, seam_id: str) -> tuple["SegmentBody", "SegmentBody"]:
        """从一道开缝断开。摘掉的连字符照原来的字、原来的字源放回左半末尾；接法添的空格去掉。"""
        k = self._open_seam(seam_id)
        return (
            SegmentBody(self.pieces[:k] + (self._left_of(k),), self.seams[:k]),
            SegmentBody(self.pieces[k + 1 :], self.seams[k + 1 :]),
        )

    def cut(self, at: int, source: TextSource) -> tuple["SegmentBody", "SegmentBody"]:
        """从第 at 个字前面断成两段。正好在开缝上的，照缝拆开；在一截中间的，这一截的来源块留在前一段，
        后半截的字改记到 source 名下（算它插入的），再往后的各截连同来源原样归后一段。每一块仍正好在一处。"""
        ranges = self._piece_ranges()
        for k, seam in enumerate(self.seams):
            if ranges[k][1] <= at <= ranges[k + 1][0]:
                return self.split(seam.seam_id)
        self._check_range(at - 1, at)
        if at >= len(self.text):
            raise _refuse("断开的地方两边都要有字", "bad_range")
        self._check_edit(self.text[at:], source)
        k = next(i for i, (start, end) in enumerate(ranges) if start < at < end)
        piece, offset = self.pieces[k], at - ranges[k][0]
        rest, seams = TextRun(piece.text[offset:], source), self.seams[k:]
        if seams and seams[0].removed is not None:  # 摘下的连字符跟着它左边那几个字走
            seams = (replace(seams[0], removed=TextRun(seams[0].removed.text, source)), *seams[1:])
        return (
            SegmentBody(self.pieces[:k] + (Piece(piece.origin, _cut_runs(piece.runs, 0, offset)),), self.seams[:k]),
            SegmentBody((Piece((Link(_insert_identity(source)),), (rest,)),) + self.pieces[k + 1 :], seams),
        )

    def rejoin(self, seam_id: str, join_mode: str) -> "SegmentBody":
        """在同一道缝上换一种接法。缝号、原来的字和第一次的接法不变；按现在两边的字验新接法。"""
        k = self._open_seam(seam_id)
        seam = self.seams[k]
        if join_mode not in SEAM_JOIN_MODES:
            raise _refuse(f"接法非法：{join_mode!r}", "bad_join_mode")
        if join_mode == seam.join_mode:
            return self
        left, removed = self._left_of(k), None
        if join_mode == JOIN_REMOVE_HYPHEN:
            left, removed = _take_hyphen(left, seam_id)
        first = seam.first_join_mode or seam.join_mode
        changed = Seam(
            seam_id,
            join_mode,
            seam.left_original_text,
            seam.right_original_text,
            removed,
            None if first == join_mode else first,
        )
        return SegmentBody(
            self.pieces[:k] + (left,) + self.pieces[k + 1 :],
            self.seams[:k] + (changed,) + self.seams[k + 1 :],
        )

    # --- 存、取 ---

    def to_content(self) -> dict[str, Any]:
        """存进段成果的三个字段。text 是给后道读的校验副本，取回时必须和算出来的一样。"""
        return {
            "text": self.text,
            "pieces": [p.to_dict() for p in self.pieces],
            "seam_joins": [s.to_dict() for s in self.seams],
        }

    @classmethod
    def from_content(cls, content: Any) -> "SegmentBody":
        """从段成果里取正文。content 可以带段的别的字段，正文三项里面一个字段都不许多。"""
        if not isinstance(content, dict) or not {"text", "pieces", "seam_joins"} <= set(content):
            raise _refuse("段缺少 text、pieces 或 seam_joins")
        stale = [k for k in ("source_blocks", "source_spans", "pages") if k in content]
        if stale:
            raise _refuse(f"段不另存算得出来的 {stale}")
        body = cls(
            tuple(Piece.from_dict(p) for p in _require_list(content["pieces"], "段的 pieces")),
            tuple(Seam.from_dict(s) for s in _require_list(content["seam_joins"], "段的 seam_joins")),
        )
        if content["text"] != body.text:
            raise _refuse("段的 text 和各截接起来的文字不一样")
        return body
