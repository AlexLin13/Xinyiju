"""识书、通书、定名三道工序的登记：要什么材料、交什么格式、怎样核收件。

和 registry 里别的工序守同一条线：只核字段、类型、号对不对得上发出去的材料，不判断内容说得对不对。
三道都要看整本书，认不出办完没有，不能拆；交得不齐就整件不算。
"""

from __future__ import annotations

from typing import Any, Callable

from .models import GAP_MARKER_RE, NOTE_MARKER_RE, check_translation_markers
from .registry import (
    DRAFT_WORDS,
    PROOFREAD_POSITIONS,
    ParsedResponse,
    ProcessRegistry,
    ProcessSpec,
    StepSpec,
    WorkUnit,
    _parse_single_json_object,
)

PART_USES = ("阅读内容", "出版事务")
_NOTE_FIELDS = ("pages", "text")

Check = Callable[["_Reader", dict[str, Any], dict[str, Any]], None]


class _Reader:
    """逐项核一份回件，毛病都记下来，最后一起说。"""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def bad(self, why: str) -> None:
        self.errors.append(why)

    def text(self, value: Any, where: str, *, empty: bool = True) -> None:
        if not isinstance(value, str) or (not empty and not value.strip()):
            self.bad(f"{where} 必须为{'' if empty else '非空'}字符串")

    def rows(self, value: Any, where: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
        """一列对象，字段正好是这几个；不合的不往下核。"""
        if not isinstance(value, list):
            self.bad(f"{where} 必须为列表")
            return []
        good = []
        for i, row in enumerate(value):
            if isinstance(row, dict) and set(row) == set(fields):
                good.append(row)
            else:
                self.bad(f"{where}[{i}] 必须正好有字段 {list(fields)}")
        return good

    def ids(self, value: Any, where: str, allowed: set[str], what: str) -> None:
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            self.bad(f"{where} 必须为{what}列表")
        elif len(set(value)) != len(value):
            self.bad(f"{where} 里有重复的{what}")
        elif wrong := [x for x in value if x not in allowed]:
            self.bad(f"{where} 里有这次没给的{what}：{wrong}")

    def notes(self, value: Any, where: str, pages: set[str]) -> None:
        """书情：说了什么，依据印在哪几页。"""
        for i, row in enumerate(self.rows(value, where, _NOTE_FIELDS)):
            self.text(row["text"], f"{where}[{i}].text", empty=False)
            self.ids(row["pages"], f"{where}[{i}].pages", pages, "页号")


def _whole(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
           step_context: dict[str, Any] | None) -> ParsedResponse:
    """三道共用的收法：解析、核字段、核内容，合格就整件收下，或者算办完了一步。"""
    unit, step = units[0], spec.get_step_spec(step_no)
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    if spec.name == "scout" and step_no == 2 and parsed is not None and "still_left" not in (step_context or {}):
        parsed.setdefault("want_pages", [])  # 发出去的是从前那种单子，没有说过还能再翻，回件自然没有这一项
    if spec.name == "overview" and parsed is not None:
        parsed.setdefault("outline", [])  # 从前那种单子没有问过层级；没有交这一项就是没有说，全部平列
    if parsed is not None and set(parsed) != set(step.top_level_fields):
        errors.append(f"顶层字段必须正好是 {list(step.top_level_fields)}，实际是 {sorted(map(str, parsed))}")
    elif parsed is not None:
        reader = _Reader()
        _CHECKS[(spec.name, step_no)](reader, parsed, step_context or {})
        errors += reader.errors
    # 识书两步都可以说还要翻哪几页；第二步不要了，交的就是书情
    ask = step.allows_intermediate and (step_no == 1 or bool(parsed and parsed.get("want_pages")))
    if parsed is None or errors or not complete:
        return ParsedResponse(process_name=spec.name, is_complete_format=False, missing_unit_ids=[unit.unit_id],
                              salvaged_draft={"partial_raw": stripped} if stripped else None,
                              format_errors=errors or ["回件不完整"])
    if ask:
        return ParsedResponse(process_name=spec.name, is_complete_format=True, is_intermediate_step=True,
                              intermediate_payload={"want_pages": parsed["want_pages"]})
    return ParsedResponse(process_name=spec.name, is_complete_format=True,
                          valid_items={unit.unit_id: {k: v for k, v in parsed.items() if k != "want_pages"}})


# --- 识书 ---


def _pages_given(context: dict[str, Any]) -> set[str]:
    return {p["page_id"] for key in ("pages_shown", "more_pages", "last_pages") for p in context.get(key) or []}


def _check_scout_ask(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    r.ids(got["want_pages"], "want_pages", set(context.get("all_pages") or []), "页号")


def _check_scout_or_ask(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    """还要翻的只核要的页，别的以后交全；不翻了就照书情核。"""
    _check_scout_ask(r, got, context)
    if not got["want_pages"]:
        _check_scout(r, got, context)


def _check_scout(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    seen, every = _pages_given(context), set(context.get("all_pages") or [])
    for field in ("title", "author", "title_page", "title_opinion"):
        r.text(got[field], field)
    if got["title_page"] not in ("", *seen):
        r.bad("title_page 必须是这次看过的页号，或者留空")
    if isinstance(got["title"], str) and got["title"].strip() and not got["title_page"]:
        r.bad("写了原书名，就要写明它印在哪一页 title_page")
    r.notes(got["notes"], "notes", seen)
    r.notes(got["troubles"], "troubles", seen)
    r.ids(got["blank_pages"], "blank_pages", seen, "页号")
    tries = r.rows(got["try_pages"], "try_pages", ("page_id", "why"))
    r.ids([t["page_id"] for t in tries], "try_pages", every, "页号")
    for i, t in enumerate(tries):
        r.text(t["why"], f"try_pages[{i}].why", empty=False)


# --- 通书 ---


OUTLINE_FIELDS = ("segment_id", "parent", "text", "evidence")
MAX_HEADING = 200  # 和读者改题名时一样长


def bare_words(text: str) -> str:
    """去掉注号、缺口这些记号，只留印着的字。"""
    return GAP_MARKER_RE.sub("", NOTE_MARKER_RE.sub("", text)).strip()


def only_a_title(text: str, heading: str) -> bool:
    """题名后面是不是没有别的字了（剩个句点不算）。"""
    return not any(c.isalnum() for c in bare_words(text[len(heading):]))


def outline_parents(order: list[str], stated: dict[str, str]) -> dict[str, str]:
    """每个题名归在哪个题名下面。order 是全部题名，照全书次序；stated 是说明白了的。

    没说的：后一个题名归在甲下面、甲又排在它前面，那它就印在甲的里头，也归甲；别的一律平列。
    """
    at = {sid: i for i, sid in enumerate(order)}
    out: dict[str, str] = {}
    following = ""
    for sid in reversed(order):
        inside = following if following and at[following] < at[sid] else ""
        out[sid] = following = stated.get(sid, inside)
    return out


def outline_breaks(order: list[str], parents: dict[str, str]) -> list[str]:
    """哪几个题名归得不对：上一级不是排在前面的题名，或者中间已经另起了同级、更高一级的题名。照次序走一遍就没有环。"""
    broken, above = [], []
    for sid in order:
        while above and above[-1] != parents[sid]:
            above.pop()
        if parents[sid] and not above:
            broken.append(sid)
        above.append(sid)
    return broken


def _check_outline(r: _Reader, value: Any, segments: list[dict[str, Any]]) -> set[str]:
    """题名的层级：归在前面的哪个题名下面；段首兼题名的，题名是那一段开头印着的原字。交回这样兼着题名的段。"""
    rows = r.rows(value, "outline", OUTLINE_FIELDS)
    by_id = {s["segment_id"]: s for s in segments}
    for i, row in enumerate(rows):
        for field in OUTLINE_FIELDS:
            r.text(row[field], f"outline[{i}].{field}", empty=field in ("parent", "text"))
    if r.errors:
        return set()
    stated = {row["segment_id"]: row["parent"] for row in rows}
    if unknown := [x for x in stated if x not in by_id]:
        r.bad(f"outline 里有这次没给的段号：{unknown}")
        return set()
    if [row["segment_id"] for row in rows] != [sid for sid in by_id if sid in stated]:
        r.bad("outline 要照全书次序排，一个题名只写一条")
        return set()
    inline = set()
    for row in rows:
        sid, head, segment = row["segment_id"], row["text"], by_id[row["segment_id"]]
        role, text = segment.get("role"), segment.get("text") or ""
        if role not in ("标题", "正文"):
            r.bad(f"outline 里的 {sid} 是{role}，不能当题名")
        elif not head:
            if role != "标题":
                r.bad(f"{sid} 不是标题段；它开头印着题名的，text 要照抄那几个字")
            elif not text.strip():
                r.bad(f"{sid} 没有字，不能当题名")
        elif not text.startswith(head) or not bare_words(head):
            r.bad(f"{sid} 的 text 不是这一段开头印着的原字")
        elif len(head) > MAX_HEADING:
            r.bad(f"{sid} 的 text 太长，只抄题名那几个字")
        elif role != "标题":
            inline.add(sid)
    if r.errors:
        return inline
    order = [s["segment_id"] for s in segments if s["segment_id"] in inline or (s.get("role") == "标题" and (s.get("text") or "").strip())]
    if lost := [f"{sid}→{up}" for sid, up in stated.items() if up and up not in order]:
        r.bad(f"outline 里的上一级不是题名：{lost}")
    elif ahead := [sid for sid, up in stated.items() if up and order.index(up) >= order.index(sid)]:
        r.bad(f"outline 里的上一级要排在前面，不能绕成一圈：{ahead}")
    elif broken := outline_breaks(order, outline_parents(order, stated)):
        r.bad(f"outline 里这几个题名和上一级之间已经另起了一部分：{broken}")
    return inline


def _check_chapters(r: _Reader, value: Any, segments: list[dict[str, Any]], inline: set[str]) -> None:
    """起章的题名：是这次给的标题段，或者 outline 里写明段首兼着题名的，照全书次序，不重。"""
    roles = {s["segment_id"]: s.get("role") for s in segments}
    r.ids(value, "chapters", set(roles), "段号")
    if r.errors:
        return
    if wrong := [x for x in value if roles[x] != "标题" and x not in inline]:
        r.bad(f"chapters 里只能是标题段，这几个不是：{wrong}")
    if value != [sid for sid in roles if sid in set(value)]:
        r.bad("chapters 要照全书次序排")


def _check_overview(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    given = context.get("draft_segments") or []
    _check_chapters(r, got["chapters"], given, _check_outline(r, got["outline"], given))
    order = [s["segment_id"] for s in context.get("draft_segments") or []]
    pages = {p["page_id"] for p in context.get("book_pages") or []}
    at = {sid: i for i, sid in enumerate(order)}

    parts = r.rows(got["parts"], "parts", ("first", "last", "use", "name"))
    expected = 0
    for i, part in enumerate(parts):
        r.text(part["name"], f"parts[{i}].name", empty=False)
        if part["use"] not in PART_USES:
            r.bad(f"parts[{i}].use 只能是 {list(PART_USES)}")
        first, last = at.get(part["first"]), at.get(part["last"])
        if first is None or last is None:
            r.bad(f"parts[{i}] 的 first、last 必须是这次给的段号")
            return
        if first != expected or last < first:
            r.bad(f"parts[{i}] 没有接着前一部分往下排，应当从 {order[expected] if expected < len(order) else '（已经到头）'} 起")
            return
        expected = last + 1
    if expected != len(order):
        r.bad(f"parts 没有排到全书末尾，{order[expected]} 起还没有归")
    for i, link in enumerate(r.rows(got["links"], "links", ("segment_id", "other_segment_id", "note"))):
        r.text(link["note"], f"links[{i}].note", empty=False)
        if link["segment_id"] not in at or link["other_segment_id"] not in at or link["segment_id"] == link["other_segment_id"]:
            r.bad(f"links[{i}] 的两头必须是这次给的两个不同的段号")
    r.notes(got["notes"], "notes", pages)
    for i, doubt in enumerate(r.rows(got["doubts"], "doubts", (
            "page_id", "segment_id", "quote", "position", "issue", "evidence"))):
        where = f"doubts[{i}]"
        for field in ("quote", "issue", "evidence"):
            r.text(doubt[field], f"{where}.{field}", empty=field == "quote")
        if doubt["page_id"] not in pages:
            r.bad(f"{where}.page_id 不是这次办的页")
        if doubt["segment_id"] not in at:
            r.bad(f"{where}.segment_id 不是这次给的段号")
        if doubt["position"] not in PROOFREAD_POSITIONS:
            r.bad(f"{where}.position 只能是 {list(PROOFREAD_POSITIONS)}")


# --- 定名 ---


def _check_naming(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    for field in ("book_title", "author", "style"):
        r.text(got[field], field, empty=field != "book_title")
    wanted = {t["segment_id"]: t["text"] for t in context.get("titles") or []}
    titles = r.rows(got["titles"], "titles", ("segment_id", "translation"))
    ids = [t["segment_id"] for t in titles]
    if sorted(map(str, ids)) != sorted(wanted):
        lost = sorted(set(wanted) - set(map(str, ids)))
        r.bad(f"题名要一个不多、一个不少：缺 {lost}，多出或重复 {sorted(x for x in map(str, ids) if x not in wanted or ids.count(x) > 1)}")
    for i, t in enumerate(titles):
        r.text(t["translation"], f"titles[{i}].translation", empty=False)
        if isinstance(t["translation"], str) and t["segment_id"] in wanted:
            marks = check_translation_markers(wanted[t["segment_id"]], t["translation"])
            if not marks.ok:
                r.bad(f"题名 {t['segment_id']} 的记号对不上：{'；'.join(marks.errors)}")
    names = r.rows(got["names"], "names", ("source", "translation", "scope"))
    for i, n in enumerate(names):
        for field in ("source", "translation", "scope"):
            r.text(n[field], f"names[{i}].{field}", empty=field == "scope")
    keys = [(n["source"], n["scope"]) for n in names if isinstance(n["source"], str) and isinstance(n["scope"], str)]
    if repeated := sorted({k for k in keys if keys.count(k) > 1}):
        r.bad(f"同一个名字、同样的适用范围写了两条：{repeated}")


_CHECKS: dict[tuple[str, int], Check] = {
    ("scout", 1): _check_scout_ask, ("scout", 2): _check_scout_or_ask, ("scout", 3): _check_scout,
    ("overview", 1): _check_overview, ("naming", 1): _check_naming,
}


# --- 材料 ---


def _without_remarks(value: Any) -> bool:
    """写注、导读、复审用的译名表：备注可以不带，带的只有同名分不开的那几条。"""
    return isinstance(value, list) and all(
        isinstance(x, dict) and {"source", "translation", "by"} <= set(x) <= {"source", "translation", "by", "scope"}
        and all(isinstance(v, str) for v in x.values()) for x in value)


def check_material(name: str, value: Any) -> str | None:
    """这三道工序的材料字段类型；交回毛病，没有就空。登记处开单时调。"""
    def rows(*fields: str) -> bool:
        return isinstance(value, list) and all(
            isinstance(x, dict) and set(x) == set(fields) and all(isinstance(v, str) for v in x.values()) for x in value)

    good = {
        "pages_shown": lambda: bool(value) and rows("page_id", "image"),
        "more_pages": lambda: rows("page_id", "image"), "last_pages": lambda: rows("page_id", "image"),
        "pages_left": lambda: type(value) is int and value >= 0, "still_left": lambda: type(value) is int and value >= 0,
        "all_pages": lambda: isinstance(value, list) and bool(value) and all(isinstance(x, str) for x in value),
        "denied_pages": lambda: isinstance(value, list) and all(isinstance(x, str) for x in value),
        "last_denied": lambda: isinstance(value, list) and all(isinstance(x, str) for x in value),
        "reader_title": lambda: isinstance(value, str), "book_notes": lambda: isinstance(value, str),
        "later_pages": lambda: bool(value) and rows("page_id", "image"),
        "book_pages": lambda: bool(value) and rows("page_id", "kind"),
        "titles": lambda: rows("segment_id", "text"), "title_levels": lambda: bool(value) and rows("segment_id", "parent"),
        "book_info": lambda: isinstance(value, dict) and set(value) == {"title", "author"}
        and all(isinstance(v, str) for v in value.values()),
        "fixed_names": lambda: rows("source", "translation", "scope"),
        "known_names": lambda: rows("source", "translation", "scope"),
        "glossary": lambda: rows("source", "translation", "scope", "by") or _without_remarks(value), "style": lambda: isinstance(value, str),
        "old_cases": lambda: bool(value) and rows("problem", "practice", "lesson", "conditions"),
        "far_links": lambda: rows("segment_id", "other_segment_id", "other_text", "note"),
    }.get(name)
    return None if good is None or good() else f"{name} 的样子不对"


# --- 登记 ---


_SCOUT_FIELDS = ("title", "author", "title_page", "title_opinion", "notes", "troubles", "blank_pages", "try_pages")
_SCOUT_NESTED = (("notes", _NOTE_FIELDS), ("troubles", _NOTE_FIELDS), ("try_pages", ("page_id", "why")))
_SCOUT_EXAMPLE = {
    "title": "The Book", "author": "A. Writer", "title_page": "p1", "title_opinion": "",
    "notes": [{"pages": ["p1"], "text": "分卷，每卷另起页码。"}],
    "troubles": [{"pages": ["p7"], "text": "页底注排成两栏，容易读串。"}],
    "blank_pages": ["p2"], "try_pages": [{"page_id": "p7", "why": "页底注跨页"}]}
_SCOUT_RULES = (
    "1. title、author 照封面或扉页印的原文写，title_page 写印在哪一页；没看到就都留空，不猜。\n"
    "2. notes 写分开读每一页时需要共同知道的事，troubles 写难处，每条写明依据印在哪几页。这些只作参考，以后可以推翻。\n"
    "3. blank_pages 只列你看过、确实空白的页。\n"
    "4. try_pages 建议先试读哪几页、为什么，挑最能看出难处的。\n"
    "5. 读者给过中文书名的（reader_title），觉得不妥可以在 title_opinion 里说一次理由，由读者定；没有意见留空。")


def register(registry: ProcessRegistry) -> None:
    whole = {"can_verify_completeness": False, "splittable": False, "storage_mode": "whole", "single_unit_only": True,
             "enforce_material_schema": True, "artifact_object_id_role": "整本书", "context_validator": _whole}
    registry.register(ProcessSpec(
        name="scout", display_name="识书", response_kind="scout", artifact_kind="scout", **whole,
        description="开读前翻一翻书；说还要翻哪几页（最多说两次），再交初步书情、原书名和建议试读的页。",
        step_specs=(
            StepSpec(
                step_no=1, step_name="说还要翻哪几页", top_level_fields=("want_pages",), envelope_field="want_pages",
                context_required_fields=("pages_shown", "all_pages", "reader_title"),
                context_optional_fields=("pages_left",), allows_intermediate=True,
                empty_example={"want_pages": []}, normal_example={"want_pages": ["p7", "p120"]},
                prompt_text=(
                    "【待试验】你将看到一本外文书开头的几页原图，和全书的页号清单。\n"
                    "请先认一认这本书怎样编排、用什么语言、有哪些地方分开读时容易弄错。"
                    "这一步只说还想翻哪几页，写在 want_pages 里；已经看够了就交空列表。不必翻遍全书。\n"
                    "看过这几页，下一步还可以再说一次；两次合起来最多再翻 pages_left 页，用不完就不用。"),
            ),
            StepSpec(
                step_no=2, step_name="交初步书情，或者再要几页", top_level_fields=("want_pages", *_SCOUT_FIELDS),
                envelope_field="notes", nested_field_specs=_SCOUT_NESTED,
                context_optional_fields=("denied_pages", "still_left"), deferred_context_fields=("more_pages",),
                inherits_prev_step_context=True, allows_intermediate=True,
                normal_example={"want_pages": [], **_SCOUT_EXAMPLE},
                prompt_text=(
                    "【待试验】现在给出你要翻的页（这次没给看的列在 denied_pages）。看够了就把 want_pages 交空列表，写齐初步书情。\n"
                    "看过以后才发现还要翻别处的，把页号写进 want_pages（最多还有 still_left 页），其余字段先留空，看过那几页再交。\n"
                    "要求：\n" + _SCOUT_RULES),
            ),
            StepSpec(
                step_no=3, step_name="交初步书情", top_level_fields=_SCOUT_FIELDS,
                envelope_field="notes", nested_field_specs=_SCOUT_NESTED,
                context_optional_fields=("last_denied",), deferred_context_fields=("last_pages",),
                inherits_prev_step_context=True, normal_example=_SCOUT_EXAMPLE,
                prompt_text=(
                    "【待试验】这是你第二次要翻的页（这次没给看的列在 last_denied）。请照看过的全部页交初步书情。\n"
                    "要求：\n" + _SCOUT_RULES),
            ),
        )))
    registry.register(ProcessSpec(
        name="overview", display_name="通书", response_kind="overview", artifact_kind="overview", **whole,
        description="整本读完一遍，认清各部分起什么作用、相隔很远的关系，顺带提出漏掉放错的疑问；不改稿。",
        step_specs=(
            StepSpec(
                step_no=1, step_name="确认全书组成并提疑问", top_level_fields=("parts", "chapters", "outline", "links", "notes", "doubts"),
                envelope_field="doubts",
                nested_field_specs=(
                    ("parts", ("first", "last", "use", "name")), ("outline", OUTLINE_FIELDS), ("links", ("segment_id", "other_segment_id", "note")),
                    ("notes", _NOTE_FIELDS), ("doubts", ("page_id", "segment_id", "quote", "position", "issue", "evidence"))),
                enum_constraints=(("use", PART_USES), ("position", PROOFREAD_POSITIONS)),
                context_required_fields=("book_pages", "draft_segments", "skipped_blocks", "book_notes"),
                context_optional_fields=("old_cases",),
                normal_example={
                    "parts": [{"first": "U0001", "last": "U0009", "use": "阅读内容", "name": "正文"}],
                    "chapters": ["U0001", "U0005"],
                    "outline": [{"segment_id": "U0005", "parent": "U0001", "text": "", "evidence": "原书目录第 3 页把这一章列在第一卷下面"},
                                {"segment_id": "U0007", "parent": "U0005", "text": "Of the Tides.—", "evidence": "目录里有这一节，正文接着题名往下印"}],
                    "links": [{"segment_id": "U0003", "other_segment_id": "U0090", "note": "书末勘误改的是这一句"}],
                    "notes": [], "doubts": []},
                prompt_text=(
                    "【待试验】你将看到整本书装订好的原文，以及没有成段的页。请确认全书的组成，并留意有没有漏掉、放错、归错的地方。\n"
                    + DRAFT_WORDS + "\n"
                    "book_pages 列出每一页抄出来是什么：有内容、空白、只有图、只有略过内容，“没抄出来”的已经另外记下，不用再提。\n"
                    "要求：\n"
                    "1. parts 照原书次序把全部段分成几部分，一段不漏、不重；每部分写头尾段号、作用（阅读内容，或版权页、广告、"
                    "书单、索引、原书目录这类出版事务）和一个短名字。\n"
                    "2. chapters 照次序列出起章的题名段号：从这个题名起是新的一章（前言、附录这类自成一篇的也算）。"
                    "书名和一章里面的小标题不列。以后翻译、通读、作注都照它分章。\n"
                    "3. outline 写题名之间的上下级，照次序排，只写有依据的：segment_id 是下一级的题名，parent 是它归在哪个题名下面（那个题名排在它前面），"
                    "text 留空串，evidence 写明凭什么：原书目录怎样列、题名里印着的卷章次第、正文里的话。字大字小、居不居中、空几行不算依据。"
                    "没有依据的不写，不写就是平列；书名不当别的题名的上一级。\n"
                    "一段开头几个字是题名、后面接着就是正文的，也写一条：text 照抄开头那几个字，一字不差，不要抄进后面的正文；"
                    "没有上一级的 parent 留空串。这种段整段照样会译，题名只另外进目录；它起一章的，也列进 chapters。\n"
                    "4. links 只写相隔很远、单看一页看不出的关系，note 写明依据。\n"
                    "5. 觉得原文不对的写进 doubts：page_id 写该回哪一页看，segment_id、quote、position、issue、evidence 这样写：segment_id 是有问题的段号；"
                    "quote 照抄那一段 text 里不对的几个字；position 填“这段之内”，整段漏掉的填“这段之后”，写漏在哪一段后面，quote 留空串；"
                    "issue 写疑在哪里，evidence 写凭什么这样说。"
                    "只提抄写和装订的错：漏掉、多出、错位、归错、接错，和 skipped_blocks 里不该放进去的旁注、注文、正文；"
                    "作者写得明不明白、故事前后合不合，不是抄错，不提。"
                    "只提疑问，不改稿；目录、编例也可能印错，不许照着它们补造。\n"
                    "6. 没有的交空列表。不必逐页重读，也不写报告。\n"
                    "7. 给了 old_cases 的，是办别的书时记下的问题和教训，只作参考；这本书怎样，一律以这里的原文为准。"),
            ),
        )))
    registry.register(ProcessSpec(
        name="naming", display_name="定名", response_kind="naming", artifact_kind="naming", **whole,
        description="一次定齐中文书名、各级题名和译名表；缺一个题名整件不算。",
        step_specs=(
            StepSpec(
                step_no=1, step_name="定书名、题名和译名", top_level_fields=("book_title", "author", "titles", "names", "style"),
                envelope_field="titles",
                nested_field_specs=(("titles", ("segment_id", "translation")), ("names", ("source", "translation", "scope"))),
                context_required_fields=("titles", "book_info", "book_notes", "reader_title", "fixed_names", "known_names", "draft_segments"),
                context_optional_fields=("title_levels",),
                normal_example={
                    "book_title": "论某事", "author": "某某", "style": "文风平实，用现代汉语。",
                    "titles": [{"segment_id": "U0001", "translation": "第一章 出海"}],
                    "names": [{"source": "Aldenbrook", "translation": "奥尔登布鲁克", "scope": ""}]},
                prompt_text=(
                    "【待试验】开译以前先把名字定下来，全书只认这一张表。\n"
                    "要求：\n"
                    "1. titles 把给出的每个题名都译出，一个不多、一个不少；题名里的 [[注:…]]、[[缺:…]] 记号原样保留。"
                    "给了 title_levels 的，写明哪个题名归在哪个题名（parent）下面，同一级的译法体例要一致。\n"
                    "2. names 收人名、地名、机构和反复出现的核心术语，写原文、译法，必要时用几个字写适用范围 scope，说是谁、是什么，不写理由；同名不同人的分开写。\n"
                    "3. fixed_names 和 reader_title 是读者定的，一律照用，不改也不提异议；known_names 是已经定下的，不必重写。\n"
                    "4. book_title 拟一个中文书名；author 译作者名，书上没有印作者的留空，不写“佚名”一类的话；style 写几句全书的文风。"),
            ),
        )))
