"""注释和导读几道工序的登记：统筹（一件装不下的分窗）、写注、导读、复审要什么材料、交什么格式、怎样核收件。

照 front_formats 的写法，只核字段、类型、号对不对得上发出去的材料，不判断该不该注、说得对不对。

| 工序 | 认不认得出办完 | 能不能拆 |
|---|---|---|
| 统筹 note_plan | 认不出，整件收 | 不能，要看全书 |
| 分窗统筹 note_window | 认不出，一窗整件收，漏一个候选就不收 | 不能；每窗看得到前面的全部决定 |
| 写注 note_write | 认得出，一题一项，漏了只补那几题 | 能，按题拆 |
| 导读 guide | 认不出，整件收 | 不能 |
| 复审 note_audit | 认得出，一条注一项，导读也算一项 | 能，按条拆 |

统筹、导读、复审第一步可以直接交，也可以先说要在本书译文里查什么；程序查给它，第二步必须交，不能再查。
"""

from __future__ import annotations

import re
from typing import Any, Callable

from . import n_windows
from .front_formats import _Reader
from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .registry import (
    NAMING_FIELDS,
    ParsedResponse,
    ProcessRegistry,
    ProcessSpec,
    StepSpec,
    WorkUnit,
    _extract_complete_array_objects,
    _parse_single_json_object,
)

GUIDE = "guide"  # 复审单里，导读这一项的号
KEEP, DROP, DROP_PARTS = "留", "删", "删段"
IN_USE, NOT_USED = "在用", "不用"
AI, READER = "AI", "读者"

_ASK = ("find_words", "read_segments")
_WINDOW_ASK = (*_ASK, "look_back")  # 分窗的还可以照号回查前面的候选和题
_ASKS = {"note_window": _WINDOW_ASK}
_TOPIC = ("candidate_ids", "segment_id", "quote", "question", "misread", "avoid", "needs")
_SKIP = ("candidate_id", "why")
_NOTE = ("topic_id", "text", "why_not")
_VERDICT = ("id", "verdict", "why")
_VERDICT_GUIDE = ("drop_paragraphs", "still_coherent")


# --- 收件：共用 ---


def _ask_fields(name: str) -> tuple[str, ...]:
    return _ASKS.get(name, _ASK)


def _asks(r: _Reader, got: dict[str, Any], rest: tuple[str, ...], asks: tuple[str, ...]) -> bool:
    """这一件是不是只说要查什么。要查的和正式交件不能同时有。"""
    for field in asks:
        r.ids(got[field], field, set(got[field]) if _strings(got[field]) else set(), {"find_words": "词", "look_back": "号"}.get(field, "段号"))
        if _strings(got[field]) and not all(x.strip() for x in got[field]):
            r.bad(f"{field} 里有空的")
    asking = any(got[field] for field in asks)
    if asking and any(got[field] for field in rest):
        r.bad(f"要么先查（只填 {list(asks)}，别的都交空），要么直接交（{list(asks)} 交空列表），不能两样都填")
    return asking


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _words(r: _Reader, value: Any, where: str, context: dict[str, Any], *, empty: bool = False) -> None:
    """给读者看的字：不许夹程序的记号和段号，也不许有网页存不住的空字符。"""
    r.text(value, where, empty=empty)
    if not isinstance(value, str):
        return
    if NOTE_MARKER_RE.search(value) or GAP_MARKER_RE.search(value) or "[[" in value:
        r.bad(f"{where} 里夹着 [[…]] 这样的程序记号，读者看得到，请去掉")
    if "\x00" in value:
        r.bad(f"{where} 里有空字符")
    ids = {s["segment_id"] for key in ("segments", "chapter_text", "book_text", "looked_up", "original_notes") for s in context.get(key) or []}
    ids |= set(re.findall(r"U\d{4,}", context.get("book_notes") or ""))
    if inside := sorted(sid for sid in ids if sid in value):
        r.bad(f"{where} 里写着段号 {inside}，读者看不懂，请改成人话")


def _one_of(r: _Reader, row: dict[str, Any], text: str, why: str, where: str) -> None:
    """正文和“不写的理由”正好填一样。"""
    if isinstance(row[text], str) and isinstance(row[why], str) and bool(row[text].strip()) == bool(row[why].strip()):
        r.bad(f"{where} 的 {text} 和 {why} 要正好填一样：写了就交正文，不写就写明为什么")


def _failed(spec: ProcessSpec, units: list[WorkUnit], stripped: str, errors: list[str]) -> ParsedResponse:
    return ParsedResponse(process_name=spec.name, is_complete_format=False, missing_unit_ids=[u.unit_id for u in units],
                          salvaged_draft={"partial_raw": stripped} if stripped else None,
                          format_errors=errors or ["回件不完整"])


def _asked(spec: ProcessSpec, parsed: dict[str, Any]) -> ParsedResponse:
    return ParsedResponse(process_name=spec.name, is_complete_format=True, is_intermediate_step=True,
                          intermediate_payload={k: parsed[k] for k in _ask_fields(spec.name)})


def _fields_right(step: StepSpec, parsed: dict[str, Any], errors: list[str]) -> bool:
    if set(parsed) == set(step.top_level_fields):
        return True
    errors.append(f"顶层字段必须正好是 {list(step.top_level_fields)}，实际是 {sorted(map(str, parsed))}")
    return False


def _whole(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
           step_context: dict[str, Any] | None) -> ParsedResponse:
    """统筹、导读：合格就整件收下；第一步只说要查什么的，算办完了一步。"""
    asks = _ask_fields(spec.name)
    step, context = spec.get_step_spec(step_no), step_context or {}
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    asking = False
    if parsed is not None and _fields_right(step, parsed, errors):
        r = _Reader()
        rest = tuple(f for f in step.top_level_fields if f not in asks)
        asking = step.allows_intermediate and _asks(r, parsed, rest, asks)
        if not asking:
            _CHECKS[spec.name](r, parsed, context)
        errors += r.errors
    if parsed is None or errors or not complete:
        return _failed(spec, units, stripped, errors)
    if asking:
        return _asked(spec, parsed)
    return ParsedResponse(process_name=spec.name, is_complete_format=True, valid_items={
        units[0].unit_id: {k: v for k, v in parsed.items() if k not in asks}})


def _itemized(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
              step_context: dict[str, Any] | None) -> ParsedResponse:
    """写注、复审：一项一项收。不在这张单上的不认，合格的先收下，漏的、不合格的只补那几项。"""
    step, context = spec.get_step_spec(step_no), step_context or {}
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    if parsed is None:
        entries: Any = _extract_complete_array_objects(stripped, step.envelope_field)
    else:
        entries = parsed.get(step.envelope_field)
        if _fields_right(step, parsed, errors) and step.allows_intermediate:
            r = _Reader()
            asking = _asks(r, parsed, (step.envelope_field,), _ASK)
            if r.errors or (asking and not complete):
                return _failed(spec, units, stripped, errors + r.errors)
            if asking:
                return _asked(spec, parsed)
        if not isinstance(entries, list):
            errors.append(f"{step.envelope_field} 必须为列表")
            entries = []
    due = {u.unit_id: u for u in units}
    good: dict[str, dict[str, Any]] = {}
    outside: list[str] = []
    wrong: dict[str, str] = {}
    twice: list[str] = []
    for i, entry in enumerate(entries):
        uid = entry.get(step.required_entry_fields[0]) if isinstance(entry, dict) else None
        if not isinstance(uid, str) or uid not in due:
            errors.append(f"{step.envelope_field}[{i}] 的号 {uid!r} 不在这张单上，不收")
            outside += [uid] if isinstance(uid, str) and uid not in outside else []
            continue
        r = _Reader()
        item = _CHECKS[spec.name](r, entry, context, step)
        if r.errors:
            wrong[uid] = "；".join(r.errors)
        elif good.setdefault(uid, item) != item and uid not in twice:
            twice.append(uid)
    for uid in twice:
        wrong[uid] = "同一项交了两份不一样的"
    good = {uid: item for uid, item in good.items() if uid not in wrong}
    missing = [uid for uid in due if uid not in good]
    errors += [f"{uid}：{why}" for uid, why in wrong.items()]
    if missing:
        errors.append(f"还缺 {missing}")
    return ParsedResponse(process_name=spec.name, is_complete_format=complete and not errors, valid_items=good,
                          missing_unit_ids=missing, invalid_unit_reasons=wrong, out_of_scope_ids=outside,
                          conflicting_ids=twice, format_errors=errors)


# --- 收件：各道 ---


def _check_plan(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    """每个候选正好一个去处：并进某一道题，或者明说不注。"""
    due = [c["candidate_id"] for c in context.get("candidates") or []]
    seen = {s["segment_id"] for key in ("segments", "looked_up") for s in context.get(key) or []
            if s.get("translation", s.get("text"))}  # 没译成的段不作注，也不拿来当依据
    placed: list[str] = []
    for i, topic in enumerate(r.rows(got["topics"], "topics", _TOPIC)):
        where = f"topics[{i}]"
        r.ids(topic["candidate_ids"], f"{where}.candidate_ids", set(due), "候选号")
        placed += topic["candidate_ids"] if _strings(topic["candidate_ids"]) else []
        if not topic["candidate_ids"]:
            r.bad(f"{where} 没有写明是从哪几个候选来的")
        for field in ("quote", "question", "misread", "avoid"):
            r.text(topic[field], f"{where}.{field}", empty=field != "question")
        r.ids([topic["segment_id"]], f"{where}.segment_id", seen, "段号")
        r.ids(topic["needs"], f"{where}.needs", seen, "段号")
    for i, skip in enumerate(r.rows(got["skipped"], "skipped", _SKIP)):
        r.ids([skip["candidate_id"]], f"skipped[{i}].candidate_id", set(due), "候选号")
        r.text(skip["why"], f"skipped[{i}].why", empty=False)
        placed.append(str(skip["candidate_id"]))
    if lost := [c for c in due if c not in placed]:
        r.bad(f"这几个候选没有去处：{lost}；并进某一道题，或者写进 skipped")
    if twice := sorted({c for c in placed if placed.count(c) > 1}):
        r.bad(f"这几个候选有两个去处：{twice}")


def _check_window(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    """一窗的变动：各行的样子、段号、落点先核过，再照 n_windows 那本账落一遍，落得上才收。"""
    index = n_windows.index_of(context)
    texts = {s["segment_id"]: s.get("translation", s.get("text")) or "" for key in ("segments", "looked_up") for s in context.get(key) or []}
    seen = {sid for sid, text in texts.items() if text}

    def spot(row: dict[str, Any], where: str, old: dict[str, Any]) -> None:
        """注在哪里、答什么。旧题照旧注在原处的，那一段这一窗不一定又给了。"""
        for name in ("quote", "question", "misread", "avoid", "covers"):
            r.text(row[name], f"{where}.{name}", empty=name != "question")
        r.ids([row["segment_id"]], f"{where}.segment_id", seen | {old.get("segment_id")}, "段号")
        r.ids(row["needs"], f"{where}.needs", seen | set(old.get("needs", ())), "段号")
        if not _strings(row["names"]):
            r.bad(f"{where}.names 必须为文字列表")
        text = texts.get(row["segment_id"]) if isinstance(row["segment_id"], str) else None
        if text and isinstance(row["quote"], str) and row["quote"] and text.count(row["quote"]) != 1:
            r.bad(f"{where}.quote 要从那一段的译文里照抄，在那一段里只出现一次；现在找到 {text.count(row['quote'])} 处")
        if row["needs"] and isinstance(row["avoid"], str) and not row["avoid"].strip():
            r.bad(f"{where} 准许看别的章，就要在 avoid 里写明其中哪些事不能讲")

    rows = {name: r.rows(got[name], name, fields) for name, fields in (
        ("topics", n_windows.TOPIC), ("joined", n_windows.JOIN), ("skipped", n_windows.SKIP), ("changed", n_windows.CHANGE),
        ("merged", n_windows.MERGE), ("dropped", n_windows.DROP), ("unsettled", n_windows.OPEN))}
    for name, found in rows.items():
        for i, row in enumerate(found):
            where = f"{name}[{i}]"
            for key in {"topic_id", "candidate_id", "into", "why"} & set(row):
                r.text(row[key], f"{where}.{key}", empty=False)
            for key in {"candidate_ids", "ids"} & set(row):
                if not _strings(row[key]) or not row[key]:
                    r.bad(f"{where}.{key} 要写明是哪几个号")
            if name in ("topics", "changed"):
                spot(row, where, index.topics.get(row["topic_id"], {}) if isinstance(row["topic_id"], str) else {})
    if not isinstance(got["whole_checked"], bool):
        r.bad("whole_checked 只能写 true 或者 false")
    if not r.errors:
        for why in n_windows.fold(index, got, [c["candidate_id"] for c in context.get("candidates") or []])[1]:
            r.bad(why)


def _check_guide(r: _Reader, got: dict[str, Any], context: dict[str, Any]) -> None:
    r.text(got["why_not"], "why_not")
    if not _strings(got["paragraphs"]):
        r.bad("paragraphs 必须为一段一段的文字")
        return
    for i, words in enumerate(got["paragraphs"]):
        _words(r, words, f"paragraphs[{i}]", context)
    if got["why_not"]:
        _words(r, got["why_not"], "why_not", context)
    if isinstance(got["why_not"], str) and bool(got["paragraphs"]) == bool(got["why_not"].strip()):
        r.bad("paragraphs 和 why_not 要正好填一样：写了就交正文，不写就写明为什么")


def _check_note(r: _Reader, entry: dict[str, Any], context: dict[str, Any], step: StepSpec) -> dict[str, Any]:
    if set(entry) != set(step.required_entry_fields):
        r.bad(f"字段必须正好是 {list(step.required_entry_fields)}")
        return {}
    for field in ("text", "why_not"):
        _words(r, entry[field], field, context, empty=True)
    _one_of(r, entry, "text", "why_not", "这一题")
    return dict(entry)


def _check_verdict(r: _Reader, entry: dict[str, Any], context: dict[str, Any], step: StepSpec) -> dict[str, Any]:
    """注只有留、删；导读另可删去能单独拿掉的整段，并且要确认剩下的仍然连贯。"""
    if not set(step.required_entry_fields) <= set(entry) <= set(step.required_entry_fields) | set(step.optional_entry_fields):
        r.bad(f"字段必须有 {list(step.required_entry_fields)}，只有给导读删段时才另有 {list(step.optional_entry_fields)}")
        return {}
    verdict = entry["verdict"]
    allowed = (KEEP, DROP, DROP_PARTS) if entry["id"] == GUIDE else (KEEP, DROP)
    if verdict not in allowed:
        r.bad(f"verdict 只能是 {list(allowed)}")
    r.text(entry["why"], "why", empty=verdict == KEEP)
    if (verdict == DROP_PARTS) != (set(entry) >= set(_VERDICT_GUIDE)) or (
            verdict != DROP_PARTS and set(entry) & set(_VERDICT_GUIDE)):
        r.bad(f"{'删段要' if verdict == DROP_PARTS else '不是删段，不该'}填 {list(_VERDICT_GUIDE)}")
    elif verdict == DROP_PARTS:
        numbers = entry["drop_paragraphs"]
        have = [p["no"] for p in context.get("guide_text") or []]
        if not isinstance(numbers, list) or not numbers or any(type(n) is not int or n not in have for n in numbers) \
                or len(set(numbers)) != len(numbers):
            r.bad(f"drop_paragraphs 要写明删哪几段，段号只有 {have}")
        elif len(numbers) == len(have):
            r.bad("全部段都删，就写“删”，不要写“删段”")
        if entry["still_coherent"] is not True:
            r.bad("删段以前要确认剩下的仍然连贯、意思没变，still_coherent 写 true；确认不了就整篇删或者留")
    return {"id": entry["id"], "verdict": verdict, "why": entry["why"], "drop_paragraphs": entry.get("drop_paragraphs", [])}


_CHECKS: dict[str, Callable[..., Any]] = {
    "note_plan": _check_plan, "note_window": _check_window, "guide": _check_guide, "note_write": _check_note, "note_audit": _check_verdict}


# --- 材料 ---


def check_material(name: str, value: Any) -> str | None:
    """这几道工序的材料字段类型；交回毛病，没有就空。登记处开单时调。"""
    def rows(*fields: str) -> bool:
        return isinstance(value, list) and all(
            isinstance(x, dict) and set(x) == set(fields) and all(isinstance(v, str) for v in x.values()) for x in value)

    def table(fields: tuple[str, ...]) -> bool:
        return isinstance(value, list) and all(isinstance(x, dict) and set(x) == set(fields) for x in value)

    good = {
        "old_topics": lambda: table(n_windows.TOPIC), "old_skipped": lambda: rows(*n_windows.OLD_SKIP),
        "old_unsettled": lambda: table(n_windows.OPEN), "first_new_topic": lambda: isinstance(value, str) and value[:1] == "J",
        "may_touch": lambda: type(value) is int and value >= 0, "last_window": lambda: isinstance(value, bool),
        "window_note": lambda: isinstance(value, str) and bool(value.strip()),
        "looked_back": lambda: rows("candidate_id", "segment_id", "quote", "stuck", "misread", "covered"),
        "candidates": lambda: bool(value) and rows("candidate_id", "segment_id", "quote", "stuck", "misread", "covered"),
        "chapters": lambda: rows("lead", "last", "title"), "chapter_text": lambda: bool(value) and rows("segment_id", "text"),
        "original_notes": lambda: rows("segment_id", "note_no", "source_text", "translation"),
        "book_text": lambda: bool(value) and rows("segment_id", "role", "text"),
        "looked_up": lambda: rows("segment_id", "text"), "not_given": lambda: _strings(value), "toc": lambda: _strings(value),
        "all_notes": lambda: bool(value) and rows("note_id", "segment_id", "quote", "text"),
        "guide_text": lambda: isinstance(value, list) and bool(value) and all(
            isinstance(x, dict) and set(x) == {"no", "text"} and x["no"] == i and isinstance(x["text"], str)
            for i, x in enumerate(value, start=1)),
    }.get(name)
    return None if good is None or good() else f"{name} 的样子不对"


# --- 程序成果 ---


def check_ai_note(content: dict[str, Any]) -> None:
    """一条注现在的样子。state 是“不用”的不上成品，why 写明为什么。"""
    for name in ("note_id", "segment_id", "text"):
        if not isinstance(content[name], str) or not content[name].strip():
            raise ValueError(f"ai_note 的 {name} 必须为非空字符串")
    if not isinstance(content["quote"], str) or not isinstance(content["why"], str):
        raise ValueError("ai_note 的 quote、why 必须为字符串")
    if content["by"] not in (AI, READER) or content["state"] not in (IN_USE, NOT_USED):
        raise ValueError("ai_note 的 by、state 取值不对")
    if (content["state"] == NOT_USED) != bool(content["why"].strip()):
        raise ValueError("ai_note 不用的要写明为什么，在用的不写")
    if any(type(content[n]) is not int for n in ("translation_version_id", "draft_version_id", "verdict_version_id")):
        raise ValueError("ai_note 的几个版本号必须为整数")


def check_guide_text(content: dict[str, Any]) -> None:
    """导读现在的样子：一段一段的正文，或者没有导读的原因，正好一样。"""
    paragraphs, why = content["paragraphs"], content["why_not"]
    if not _strings(paragraphs) or not all(p.strip() for p in paragraphs) or not isinstance(why, str):
        raise ValueError("guide_text 的 paragraphs 必须为非空文字，why_not 必须为字符串")
    if bool(paragraphs) == bool(why.strip()) or content["by"] not in (AI, READER):
        raise ValueError("guide_text 的正文和原因要正好有一样，by 要写明")
    if any(content[n] is not None and type(content[n]) is not int
           for n in ("name_table_version_id", "draft_version_id", "verdict_version_id")):
        raise ValueError("guide_text 的几个版本号必须为整数或空")


def check_summed_plan(content: dict[str, Any]) -> None:
    """几窗定完汇总成的统筹：题目照一件办成时的样子，另写明每个候选从哪一份通读来；windows 写明照哪几窗汇总的。"""
    if not all(isinstance(content[k], list) for k in ("topics", "skipped", "windows")) or not content["windows"]:
        raise ValueError("note_plan 的 topics、skipped、windows 必须为列表，并写明照哪几窗汇总")
    for topic in content["topics"]:
        if set(topic) != {*_TOPIC, "topic_id", "names", "covers", "sources"}:
            raise ValueError(f"note_plan 的题目字段不对：{sorted(topic)}")
        if [s["candidate_id"] for s in topic["sources"]] != topic["candidate_ids"]:
            raise ValueError(f"note_plan 的题 {topic['topic_id']} 没有写齐候选的来处")


# --- 登记 ---

_FACTS_RULE = (
    "先用原书已经给出的材料解惑；书外的事，只写解决这一处非用不可、你又拿得准的。年代、数字、人名、轶事，"
    "以及制度、因果、人物动机一类的说法，不是非用不可的一律不写，觉得拿得准也不写。不写出处、网址，不凭记忆引别人的原话。")
_MARKS = (
    "先说材料怎么看。号和记号都是程序加的，不印在书里，读者看不到：segment_id（写成 U0007 这样）是段号，只用来说明是哪一段，和原书的页码、"
    "章节、注号都没有关系；文字里的 [[注:U0009]] 表示这里原书印着一个注号，指到段号 U0009 的那条原注；[[缺:…]] 表示原书这里有几个字认不出。"
    "“原注”是原书自己带的注，另列在 original_notes 里：note_no 是书上印的注号，source_text 是原文，translation 是译文。")
_MARKS_IN_TEXT = (
    "译文里的 [[注:U0009]] 表示那里原书印着一个注号，指到段号 U0009 的那条原注；[[缺:…]] 表示有几个字认不出。段号和记号都是程序加的，读者看不到。\n")
_NAMES = (
    "glossary 是全书统一的译名表：source 是原名，translation 是定下的译法，scope 说明指谁、用在哪里（可以是空的），by 是谁定的；"
    "style 是全书译文的文风。\n")
_NAMES_ONLY = (
    "glossary 是全书统一的译名表：source 是原名，translation 是定下的译法，by 是谁定的。个别同名的两条另有 scope，那是译书的人内部用来分清是谁的备注，"
    "可能说到后文，不许照搬，也不许透露。style 是给译者的文风要求，只供你知道语气，不要抄。\n")
_WRITE_NAMES_ONLY = (
    "glossary 是本章用得到的统一译名对照：source 是原名，translation 是定下的译法，by 是谁定的，不含涉及后文的备注。"
    "style 是给译者的文风要求，只供你知道语气，不要抄。\n")
_BOOK_TEXT = (
    "book_text 是全书的中文译文，照读者翻到的先后排：segment_id 是段号，role 是这一段是正文、标题、原注、表还是图的说明，text 是译文。"
    "书太长时没有这一项。\n")
_EXAMPLE = "最后的示例只示范写法，里面的号和内容都是编的，不要照抄。"
_LOOK_UP_RULE = (
    "这一步有两种交法，只能选一种：\n"
    "甲、材料够用了，直接交件：find_words、read_segments 都交空列表，别的字段照上面的要求写。\n"
    "乙、非得再看看译文才拿得准：只写要查什么，别的字段都交空（列表交 []，文字交 \"\"）。find_words 写要在译文里找的中文词，read_segments 写要翻看的段号"
    "（只能写材料里出现过的段号）。查的只是这一本书的译文，不能上网；只能查这一次，下一步把查到的给你，你再交件。\n")


def _two_steps(name: str, words: str, *, fields: tuple[str, ...], normal: dict[str, Any], first: str, ask: tuple[str, ...] = _ASK,
               also_given: tuple[str, ...] = (), **common: Any) -> tuple[StepSpec, StepSpec]:
    """可以先查一次的工序：第一步直接交或者说要查什么，第二步带着查到的必须交。交件的字段两步一样。"""
    context = {k: common.pop(k) for k in ("context_required_fields", "context_optional_fields")}
    return (
        StepSpec(step_no=1, step_name=f"{name}，或者先说要查什么", top_level_fields=(*ask, *fields), allows_intermediate=True,
                 normal_example={**{k: [] for k in ask}, **normal}, prompt_text=f"{first}\n{words}\n{_LOOK_UP_RULE}{_EXAMPLE}",
                 **context, **common),
        StepSpec(step_no=2, step_name=name, top_level_fields=fields, deferred_context_fields=("looked_up",),
                 context_optional_fields=("not_given", *also_given), inherits_prev_step_context=True, normal_example=normal,
                 prompt_text=(
                     f"{first}\n你上一步说要查译文（原话在 previous_steps 里），查到的段在 looked_up 里：segment_id 是段号，text 是现在的译文；"
                     f"没查到、没给的，在 not_given 里说明。这一步必须交件，不能再查。\n{words}\n{_EXAMPLE}"), **common),
    )


def register(registry: ProcessRegistry) -> None:
    whole = {"can_verify_completeness": False, "splittable": False, "storage_mode": "whole", "single_unit_only": True,
             "enforce_material_schema": True, "artifact_object_id_role": "整本书", "context_validator": _whole}
    itemized = {"can_verify_completeness": True, "splittable": True, "storage_mode": "itemized",
                "enforce_material_schema": True, "context_validator": _itemized}
    registry.register(ProcessSpec(
        name="note_plan", display_name="注释统筹", response_kind="note_plan", artifact_kind="note_plan", **whole,
        description="全书的注释候选一次定去处：哪些要注、注在哪里、只答什么；同一个困难全书只解决一次。",
        step_specs=_two_steps(
            "定每个候选的去处", fields=("topics", "skipped"), envelope_field="topics",
            nested_field_specs=(("topics", _TOPIC), ("skipped", _SKIP)),
            context_required_fields=("candidates", "segments", "original_notes", "chapters"),
            context_optional_fields=NAMING_FIELDS,
            normal={"topics": [{"candidate_ids": ["K0002", "K0005"], "segment_id": "U0007", "quote": "那盏灯",
                                "question": "“守灯”在这里是什么差事？", "misread": "会以为是守夜看门", "avoid": "不要提灯后来熄了",
                                "needs": []}],
                    "skipped": [{"candidate_id": "K0001", "why": "正文下一句就说明了"}]},
            first=(
                "【待试验】这是一本已经译成中文的外文书。译完以后，有人以普通中文读者的眼光把中文译稿从头读了一遍，"
                "把读着缺东西、会读错的地方一处一处记了下来，这就是“注释候选”。请你看过全部候选，一次决定：哪些地方要给读者加一条注，"
                "注在哪里，每条注只回答什么问题。你只定题目，注由别人写。"),
            words=(
                f"{_MARKS}\n"
                "candidates 是全部候选，一项一处：candidate_id（写成 K0001 这样）是候选的号；segment_id 是在哪一段；quote 是当时引的译文；"
                "stuck 是读者卡在哪里；misread 是会错成什么意思；covered 是当时读到的部分里原书有没有讲过。译文后来可能改过，quote 和现在的字不一样，"
                "都以 segments 为准。\n"
                "segments 是各处候选所在的段，连同前后各一段：source_text 是原文，translation 是现在定下的译文；translation 空着的是没有译成的段。\n"
                "chapters 是全书各章，照先后排：lead 是这一章头一段的段号，last 是最后一段的段号，title 是中文题名（空的是没有题名）。\n"
                f"{_NAMES}"
                "units 里只有一个 book，指整本书，不用管它。\n\n"
                "怎么决定：\n"
                "1. 只有缺了它，普通中文读者就读不懂，或者会把意思实质性读错的地方，才注。\n"
                "2. 照 segments 里现在的译文判断：译文已经改好的，正文或 original_notes 已经讲清楚的，不注。\n"
                "3. 几个候选其实是同一个困难的，只出一道题，注在读者头一次卡住的地方。是不是同一个，看全书的意思，不比字面。\n"
                "4. 版权页、书单一类的内容不注；作品和作者的一般介绍也不注。\n"
                "5. 原书有意留到后面才揭开的事，不为了解惑提前说破。怎样读这本书的提示（讽刺、戏仿、假托别人口吻）不算说破，可以注，"
                "但不要因此说出后文的具体事实。\n\n"
                "怎么交：每一个候选都要有去处，而且只有一个，不能漏，也不能写两次。\n"
                "- 要注的写进 topics，一项是一道题，也就是一条注：\n"
                "  candidate_ids：这道题是从哪几个候选来的，写候选的号；同一个困难的几个候选写在一起。\n"
                "  segment_id：注在哪一段。只能是 segments 里（或者查译文以后给你的）有译文的段。\n"
                "  quote：注的记号挂在哪几个字后面。从那一段的译文里一字不差地抄连着的几个字，不要抄原文，不要跨过 [[…]] 记号，"
                "这几个字在那一段里只出现一次。\n"
                "  question：这条注要回答的那一个问题，写成一句问话。写注的人照它写，读者看不到。\n"
                "  misread：读者会错成什么意思；只是看不懂、不会读错的，留空。\n"
                "  avoid：告诉写注的人，这条注里不许说破后文的什么事；没有就留空。\n"
                "  needs：写注的人已经看得到这一章全部的正文，看不到别的章。答这个问题非得用到别的章的，在这里写那几段的段号，"
                "只能写你看过的有译文的段，并在 avoid 里写清其中哪些事不能讲；用不着就交空列表。\n"
                "- 不注的写进 skipped：candidate_id 是候选的号，why 说明为什么不注。\n"
                "没有要注的，topics 交空列表，全部候选写进 skipped。")),
    ))
    registry.register(ProcessSpec(
        name="note_window", display_name="注释统筹（分窗）", response_kind="note_window", artifact_kind="note_window",
        **{**whole, "artifact_object_id_role": "第几窗"},
        description="候选太多、一件装不下时，照次序分几窗定去处；每窗看得到前面的全部决定，只交变动。",
        step_specs=_two_steps(
            "定这一窗每个候选的去处", fields=n_windows.FIELDS, envelope_field="topics", ask=_WINDOW_ASK, also_given=("looked_back",),
            nested_field_specs=(("topics", n_windows.TOPIC), ("joined", n_windows.JOIN), ("skipped", n_windows.SKIP), ("changed", n_windows.CHANGE),
                                ("merged", n_windows.MERGE), ("dropped", n_windows.DROP), ("unsettled", n_windows.OPEN)),
            context_required_fields=("window_note", "last_window", "candidates", "segments", "original_notes", "chapters", "old_topics", "old_skipped",
                                     "old_unsettled", "first_new_topic", "may_touch"),
            context_optional_fields=NAMING_FIELDS,
            normal={"topics": [{"topic_id": "J0012", "candidate_ids": ["K0302", "K0305"], "segment_id": "U0107", "quote": "那盏灯",
                                "question": "“守灯”在这里是什么差事？", "misread": "会以为是守夜看门", "avoid": "不要提灯后来熄了", "needs": [],
                                "names": ["守灯", "看灯的"], "covers": "守灯人夜里做什么"}],
                    "joined": [{"candidate_id": "K0303", "topic_id": "J0004"}],
                    "skipped": [{"candidate_id": "K0301", "why": "正文下一句就说明了"}],
                    "changed": [], "merged": [{"topic_id": "J0009", "into": "J0004", "why": "说的是同一种税，前面只是换了个叫法"}],
                    "dropped": [], "unsettled": [], "whole_checked": False},
            first=(
                "【待试验】这是一本已经译成中文的外文书。译完以后，有人以普通中文读者的眼光把中文译稿从头读了一遍，"
                "把读着缺东西、会读错的地方一处一处记了下来，这就是“注释候选”。请你定去处：哪些地方要给读者加一条注，注在哪里，每条注只回答什么问题。"
                "你只定题目，注由别人写。这本书的候选太多，一次看不完，照全书的先后分成几窗，一窗一窗地定；全书的决定只有一份，后一窗接着前一窗定。"),
            words=(
                f"{_MARKS}\n"
                "window_note 说明这是第几窗、管到哪里；last_window 是 true 的，这是最后一窗。\n"
                "candidates 是这一窗的候选，一项一处：candidate_id（写成 K0301 这样）是候选的号；segment_id 是在哪一段；quote 是当时引的译文；"
                "stuck 是读者卡在哪里；misread 是会错成什么意思；covered 是当时读到的部分里原书有没有讲过。译文后来可能改过，quote 和现在的字不一样，"
                "都以 segments 为准。号不同的，哪怕字一样，也是两处，各要有去处。\n"
                "segments 是这一窗各处候选所在的段，连同前后各一段：source_text 是原文，translation 是现在定下的译文；translation 空着的是没有译成的段。\n"
                "chapters 是全书各章，照先后排：lead 是这一章头一段的段号，last 是最后一段的段号，title 是中文题名（空的是没有题名）。\n"
                "old_topics 是前面几窗定下的全部题目，照现在的样子：topic_id（写成 J0004 这样）是题号，全书不变；candidate_ids 是并在这道题里的候选；"
                "names 是同一样东西在书里的别的叫法、写法；covers 是这条注讲明到哪里；别的字段和你要交的一样。\n"
                "old_skipped 是前面定了不注的候选和理由。old_unsettled 是前一窗说还没定下来的。\n"
                f"{_NAMES}"
                "units 里只有一项，是这一窗的编号，不用管它。\n\n"
                "怎么决定：\n"
                "1. 只有缺了它，普通中文读者就读不懂，或者会把意思实质性读错的地方，才注。\n"
                "2. 照 segments 里现在的译文判断：译文已经改好的，正文或 original_notes 已经讲清楚的，不注。\n"
                "3. 同一个困难，全书只出一道题，注在读者头一次卡住的地方。先拿这一窗的候选和 old_topics 逐一对：叫法不同、说的是一样东西的，并进那道旧题；"
                "字面相同、说的不是一样东西的，各是各的题。是不是同一个，看意思，不比字面。\n"
                "4. 版权页、书单一类的内容不注；作品和作者的一般介绍也不注。\n"
                "5. 原书有意留到后面才揭开的事，不为了解惑提前说破。这一窗才看到的后文，前面的题要是会说破它，就改那道题的 avoid。"
                "怎样读这本书的提示（讽刺、戏仿、假托别人口吻）不算说破，可以注，但不要因此说出后文的具体事实。\n"
                "6. 看了这一窗，发现前面定得不对的，可以改：有凭据才动，不为了措辞好看去动。\n\n"
                "怎么交：candidates 里每一个候选都要有去处，而且只有一个，不能漏，也不能写两次。\n"
                "- topics：新题，一项是一道题，也就是一条注：\n"
                "  topic_id：从 first_new_topic 起，照先后往下编，不能和别的题重。\n"
                "  candidate_ids：这道题是从哪几个候选来的；同一个困难的几个候选写在一起。前面定了不注、现在看应当注的，把它的号也写进来。\n"
                "  segment_id：注在哪一段。只能是 segments 里（或者查译文以后给你的）有译文的段。\n"
                "  quote：注的记号挂在哪几个字后面。从那一段的译文里一字不差地抄连着的几个字，不要抄原文，不要跨过 [[…]] 记号，"
                "这几个字在那一段里只出现一次；挂不准的留空，记号就放在段末。\n"
                "  question：这条注要回答的那一个问题，写成一句问话。写注的人照它写，读者看不到。\n"
                "  misread：读者会错成什么意思；只是看不懂、不会读错的，留空。\n"
                "  avoid：告诉写注的人，这条注里不许说破后文的什么事；没有就留空。\n"
                "  needs：写注的人已经看得到这一章全部的正文，看不到别的章。答这个问题非得用到别的章的，在这里写那几段的段号，"
                "只能写你看过的有译文的段，并且一定在 avoid 里写清其中哪些事不能讲；用不着就交空列表。\n"
                "  names：同一样东西在书里别的叫法、写法，好让后面几窗认得出是同一个；没有就交空列表。\n"
                "  covers：这条注讲明到哪里，一句话；后面几窗照它判断还用不用另注。\n"
                "- joined：并进旧题的，写候选的号和那道题的题号。\n"
                "- skipped：不注的，写候选的号和为什么。\n"
                "- changed：要改的旧题，写题号、为什么改，别的字段照改好以后的样子写全，不改的照抄。\n"
                "- merged：两道旧题其实是一道的，写并掉的题号、并进哪一道、为什么；它名下的候选都跟过去。\n"
                "- dropped：不该注的旧题，写题号和为什么；它名下的候选都算不注。只有个别候选归错了的，不用动题，把那几个候选重新写进 topics、joined 或者 skipped。\n"
                "- unsettled：还定不下来的：ids 写有关的候选号、题号，why 写差什么材料、差在哪里。拿不准就写在这里，不要硬定。\n"
                "- whole_checked：最后一窗把 old_topics 和这一窗的题从头对过一遍，没有该并没并的、没有互相打架的，写 true；不是最后一窗写 false。\n"
                "changed、merged、dropped 和重新归类的旧候选，加起来最多动 may_touch 处；要动的超过这个数，只动最要紧的，别的写进 unsettled。\n"
                "last_window 是 true 的那一窗，unsettled 要是空的，whole_checked 要是 true，全书的题目才算定下来；做不到就照实写，不要勉强。\n"
                "没有的各项都交空列表。先查译文的，另可以在 look_back 里写前面的候选号、题号，程序把当时的候选原样给你，连同那几段译文；不查就交空列表。")),
    ))
    registry.register(ProcessSpec(
        name="note_write", display_name="写注", response_kind="note_write", artifact_kind="note_draft",
        artifact_object_id_role="注号", **itemized,
        description="同一章的几道题一起写，一题交一条注，或者明说不写；漏交的不算不写，只补漏的。",
        step_specs=(
            StepSpec(
                step_no=1, step_name="一题一条，或者明说不写", top_level_fields=("notes",), envelope_field="notes",
                required_entry_fields=_NOTE, nested_field_specs=(("notes", _NOTE),),
                unit_required_fields=("segment_id", "source_text", "translation", "quote", "question", "misread", "avoid"),
                unit_optional_fields=("needs",),
                context_required_fields=("chapter_text", "original_notes"), context_optional_fields=NAMING_FIELDS,
                normal_example={"notes": [
                    {"topic_id": "A0001", "text": "守灯人要整夜添油剪芯，灯灭了要自己补点。", "why_not": ""},
                    {"topic_id": "A0002", "text": "", "why_not": "离了书外的制度答不了，我又拿不准"}]},
                prompt_text=(
                    "【待试验】这是一本已经译成中文的外文书。有人看过全书，定好了这一章里哪几处要给中文读者加注、每条注回答什么问题，"
                    "请你来写。你写的字会原样印在中文译本里，和原书自己的注分开，标明是 AI 注。\n"
                    f"{_MARKS}\n"
                    "units 是要你写的几道题，一项一条注：unit_id（写成 A0001 这样）是题号，题目在 payload 里：\n"
                    "  segment_id 是注在哪一段，source_text、translation 是这一段的原文和译文；quote 是注的记号挂在译文的哪几个字后面；\n"
                    "  question 是这条注要回答的问题；misread 是读者容易错成什么意思（空的是不会读错，只是看不懂）；\n"
                    "  avoid 是这条注里不许说破的事（空的是没有）；\n"
                    "  needs 是答这道题准许你看的、别的章里的几段译文，只有个别题有，只能用在这一道题上，也要守 avoid。\n"
                    "chapter_text 是这一章的正文，照书里的先后排，text 是译文（没有译成的段是原文）；后面各章不给你看。\n"
                    f"{_WRITE_NAMES_ONLY}\n"
                    "怎么写：\n"
                    "1. 一条注只回答 question 那一个问题，一到三句，直接说事，不写“此处”“译者按”一类的话。\n"
                    f"2. {_FACTS_RULE}离了书外的知识就答不了、你又拿不准的，这一条不写。\n"
                    "3. avoid 里写的事一个字都不要透露，也不要暗示“后文会讲到”。\n"
                    "4. 名字照 glossary 的译法。注的正文里不许出现段号、题号、[[…]] 记号和 question、avoid 这些字段的名字，"
                    "也不写“见导读”“见前注”“根据材料”。\n\n"
                    "怎么交：units 里每道题在 notes 里正好交一项。topic_id 照抄那道题的 unit_id。写了的，text 是注的正文，why_not 留空；"
                    "决定不写的，text 留空，why_not 说明为什么（只给办事的人看，不印）。漏交不等于不写，漏了会再要你补。\n"
                    f"{_EXAMPLE}"),
            ),
        )))
    registry.register(ProcessSpec(
        name="guide", display_name="导读", response_kind="guide", artifact_kind="guide_draft", **whole,
        description="写一篇卷首导读，或者明说不写；不泄底，不写梗概和评价。",
        step_specs=_two_steps(
            "交导读，或者明说不写", fields=("paragraphs", "why_not"), envelope_field="paragraphs",
            context_required_fields=("book_info", "book_notes", "toc"), context_optional_fields=("book_text", *NAMING_FIELDS),
            normal={"paragraphs": ["这是一本灯塔看守人的札记。", "书里的“我”是假托的口吻，不要当成作者自己的话。"], "why_not": ""},
            first=(
                "【待试验】这是一本已经译成中文的外文书。请给中文译本写一篇导读，放在正文前面，标明是 AI 写的，读者可以跳过。"
                "你写的字会原样印在书里。"),
            words=(
                "材料怎么看：\n"
                "book_info 是中文书名和作者（作者空着的是原书没有写明）；toc 是中文目录，一项一个题名，开头往里缩的归在上面缩得少的那一项下面，缩进只表示层级。\n"
                "book_notes 是办这本书时记下的情况，只供参考，可能有错；里面的“识书”“通书”“难处”说的是怎样抄录、怎样办理这本书，"
                "U0007 这样的号是程序编的段号，这些都和读者无关，不要写进导读。\n"
                f"{_NAMES_ONLY}{_MARKS_IN_TEXT}{_BOOK_TEXT}"
                "units 里只有一个 book，指整本书，不用管它。\n\n"
                "怎么写：\n"
                "1. 写：这是一本什么书，谁在什么处境下写的，今天的中文读者先知道什么会好读得多；"
                "不知道就会把全书意思读反的（讽刺、戏仿、假托别人口吻），要点明。\n"
                "2. 读者还没有读这本书。凡是书里到后面才说明的——谁和谁是什么关系、谁其实是谁、某件事的缘故、结局怎样——一律不提，"
                "也不要暗示有这样的事。一个人物只能说到他头一次出场时读者已经知道的那些。\n"
                "3. 不写：各章梗概，把人物、船只、地名逐个列出来介绍，文学评价的套话，版式和边注，这本书是怎样翻译出来的。"
                "也不用写“本导读由 AI 写成”“可以跳过”一类的话，成品上已经标明。\n"
                "4. 给了 book_text 的，先从头看一遍再写，说到书里的事都要和它对得上。没有给的，说到人物身份、关系、事情的缘故或结局以前，"
                "必须先查译文；没有查过、没有查到的一概不写。\n"
                f"5. {_FACTS_RULE}拿不准的那一项略去，只写拿得准的。\n"
                "6. 名字照 glossary 的译法。书里的注释另外有人写，不要提到注；正文里不许出现段号和这些材料的字段名。\n\n"
                "怎么交：paragraphs 是导读的正文，一项是一段，照先后排，各段尽量能单独成立；这时 why_not 留空。"
                "一样都拿不准、决定不写的，paragraphs 交空列表，why_not 用一句话说明为什么不写，这句话会印在书末给读者看。")),
    ))
    registry.register(ProcessSpec(
        name="note_audit", display_name="注释导读复审", response_kind="note_audit", artifact_kind="note_verdict",
        artifact_object_id_role="注号，导读是 guide", **itemized,
        description="注和导读放在一起复审，逐条定留还是删；没有明确“留”的不上成品。不改写，不退回重写。",
        step_specs=_two_steps(
            "逐条定留还是删", fields=("decisions",), envelope_field="decisions",
            required_entry_fields=_VERDICT, optional_entry_fields=_VERDICT_GUIDE,
            nested_field_specs=(("decisions", _VERDICT),), enum_constraints=(("verdict", (KEEP, DROP, DROP_PARTS)),),
            unit_optional_fields=("segment_id", "quote", "text", "question", "avoid"),
            context_required_fields=(),
            context_optional_fields=("segments", "all_notes", "original_notes", "guide_text", "book_info", "book_notes", "toc", "book_text", *NAMING_FIELDS),
            normal={"decisions": [
                {"id": "A0001", "verdict": KEEP, "why": ""}, {"id": "A0002", "verdict": DROP, "why": "说的年代拿不准，也不是非说不可"},
                {"id": GUIDE, "verdict": DROP_PARTS, "why": "第 2 段提前说出了结局", "drop_paragraphs": [2], "still_coherent": True}]},
            first=(
                "【待试验】这是一本已经译成中文的外文书。另有人给中文读者写了一些注和一篇导读（可能只有其中一样），都标明是 AI 写的，还没有印进书里。"
                "你没有参与过写作，请从头审一遍，逐项决定留还是删。没有你明确写“留”的，就不印。"),
            words=(
                f"{_MARKS}\n"
                "units 是归你决定的，一项一个决定，unit_id 是它的号：\n"
                "  写成 A0001 这样的是一条注，内容在 payload 里：text 是注的正文；segment_id 是注在哪一段；quote 是注的记号挂在译文的哪几个字后面；"
                "question 是这条注要回答的问题；avoid 是写的时候说好不许说破的事（空的是没有）。\n"
                "  写成 guide 的是整篇导读，payload 是空的，正文在 guide_text 里：no 是第几段，text 是这一段的字。\n"
                "segments 是这几条注所在的段：source_text 是原文，translation 是译文。\n"
                "all_notes 是全书全部的 AI 注，note_id 就是注的号，用来看有没有重复和矛盾。注太多时分几张单审，别的单上的注你只看、不决定；"
                "units 里没有 guide 的，guide_text 也只给你看。\n"
                "book_info 是书名和作者，toc 是中文目录，缩进表示层级，book_notes 是办这本书时记下的情况（可能有错），审导读时才给。\n"
                f"{_BOOK_TEXT}{_NAMES_ONLY}\n"
                "逐项问五件事：\n"
                "1. 删掉它，读者损失什么？没有损失的删。不要假定读者读过导读，不因为导读讲过就删注。\n"
                "2. 说的事和书里对不对得上，有没有看得出的错？用了书外知识的，是不是非用不可、又拿得准？不是的删。\n"
                "3. 和正文、原注、别的注有没有重复或者矛盾？重复的留读者最先用得着的那一条，矛盾的删错的那一条。\n"
                "4. 有没有提前说破后文？导读印在最前面，读它的人一页都还没有看；读一条注的人只看到了那一处。凡是书里到更后面才说明的——"
                "谁和谁是什么关系、谁其实是谁、某件事的缘故、结局怎样——说了就是说破，哪怕只有半句、哪怕说得对。"
                "给了 book_text 的，把导读和注里提到的每一个人、每一层关系、每一个缘故，都到 book_text 里找书上头一次说明白是在哪里；"
                "没有给、又拿不准的，先查译文。怎样读这本书的提示（讽刺、戏仿、假托口吻）不算说破。\n"
                "说破的话只在导读的某一段里的，那一段整段删；删不干净的，整篇删。\n"
                "5. 有没有不该给读者看的话（段号、[[…]] 记号、“根据材料”一类）？\n\n"
                "怎么交：units 里每一项在 decisions 里正好交一个决定，不在 units 里的不要交。\n"
                "- id 照抄那一项的 unit_id。\n"
                "- verdict：注只能写“留”或者“删”，整条留、整条删。导读可以写“留”“删”（整篇删），或者“删段”（只删其中能单独拿掉的整段）。\n"
                "- why：删和删段的写明为什么；留的留空。\n"
                "- 只有导读写“删段”时，另加两个字段：drop_paragraphs 写要删的段是第几段（照 guide_text 的 no，写数字）；"
                "still_coherent 写 true，表示你已经确认剩下的仍然连贯、意思没变。确认不了就不要删段。别的情况不要写这两个字段。\n"
                "只能留或者删，不能改写，也不能退回去重写。")),
    ))


__all__ = ["check_ai_note", "check_guide_text", "check_material", "check_summed_plan", "register"]
