"""交付以后改书的三道工序的登记：查错复看、牵连复看、牵连补译。

三道都只交建议，程序不照着落笔，读者点头才写。只核字段、号、引的话在不在、记号齐不齐，不判断建议说得对不对。

| 工序 | 认不认得出办完 | 能不能拆 |
|---|---|---|
| 查错复看 fix_review | 认不出，一个问题一张单，整件收 | 不能 |
| 牵连复看 ripple_review | 认得出，一段一项，漏了只补那几段 | 能，按段拆 |
| 牵连补译 fill_translate | 和翻译一样，只是交来的先存成建议 | 能 |
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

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

FIX_SOURCE, FIX_WORDS, FIX_NOTE, DROP_NOTE, LEAVE = "改原文", "改译文", "改注", "删注", "维持"
STAY, REWORD, REDO = "不动", "改字", "重译"
_ADVICE = ("action", "target_id", "quote", "replacement", "reason")
_ITEM = ("unit_id", "action", "edits", "new_text", "reason")
_UNIT = ("kind", "id", "why", "old_source", "new_source", "text", "marks", "renamed")

# 三道都要先讲明的：哪些是程序的写法，书上并没有印
_MARKS = (
    "先说明几种程序的写法，它们不印在书上，不要到图上去找，也不要当成抄错：\n"
    "· U0003 这样的是段号，A0001 这样的是 AI 注的号，只用来指认说的是哪一段、哪一条。\n"
    "· 文字里的 [[注:U0009]] 表示书上这里印着一个注的角标，那条注的正文就是段号 U0009 的那一段。\n"
    "· 文字里的 [[缺:G0001]] 表示书上这里有字，当时没认出来；冒号后面是编号，不是字。\n")


def _marks(text: str) -> list[str]:
    return sorted(m.group(0) for p in (NOTE_MARKER_RE, GAP_MARKER_RE) for m in p.finditer(text))


# --- 收件 ---


def _fix(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
         step_context: dict[str, Any] | None) -> ParsedResponse:
    unit, context = units[0], step_context or {}
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    kept: list[dict[str, str]] = []
    if parsed is not None:
        r = _Reader()
        kept = _check_advice(r, parsed.get("advice"), context)
        errors += r.errors
    if parsed is None or errors or not complete:
        return ParsedResponse(process_name=spec.name, is_complete_format=False, missing_unit_ids=[unit.unit_id],
                              salvaged_draft={"partial_raw": stripped} if stripped else None, format_errors=errors or ["回件不完整"])
    return ParsedResponse(process_name=spec.name, is_complete_format=True, valid_items={unit.unit_id: {"advice": kept}})


def _used(entry: dict[str, Any], *fields: str) -> dict[str, Any]:
    """只留这个动作用得着的字段，别的填了什么都不看：多填不算坏件，原件里照样留着。"""
    return {k: entry.get(k, "") if k in (*fields, "action", "reason") else "" for k in _ADVICE}


def _check_advice(r: _Reader, value: Any, context: dict[str, Any]) -> list[dict[str, str]]:
    """交回收下来的样子。真要用的字段缺了、错了才算坏。"""
    from .e_apply import locate  # 它经由 e_store 要用登记处，登记时还没有建好

    segments = {s["segment_id"]: s for s in context.get("segments") or []}
    notes = {n["note_id"] for n in context.get("ai_notes") or []}
    if not isinstance(value, list) or not value or not all(isinstance(a, dict) for a in value):
        r.bad("advice 要是一列建议，至少一条；看过觉得不用改的，交一条“维持”并写明理由")
        return []
    kept: list[dict[str, str]] = []
    taken: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for i, entry in enumerate(value):
        where, before = f"advice[{i}]", len(r.errors)
        action = entry.get("action")
        r.text(entry.get("reason"), f"{where}.reason", empty=False)
        if action in (FIX_SOURCE, FIX_WORDS):
            a = _used(entry, "target_id", "quote", "replacement")
            for field in ("target_id", "quote", "replacement"):
                r.text(entry.get(field), f"{where}.{field}", empty=field == "replacement")
            if len(r.errors) > before:
                continue
            if a["target_id"] not in segments:
                r.bad(f"{where}.target_id 不是这次给的段号")
                continue
            text = segments[a["target_id"]]["source_text" if action == FIX_SOURCE else "translation"]
            span, why = locate(text, a["quote"])
            if span is None:
                r.bad(f"{where}：{why}")
                continue
            if a["quote"] == a["replacement"]:  # 换上去的和原来一样，就是不用改
                a = {**_used(entry), "action": LEAVE}
            else:
                old, new = _marks(a["quote"]), _marks(a["replacement"])
                if [m for m in old if m.startswith("[[注:")] != [m for m in new if m.startswith("[[注:")] or \
                        any(m not in old or new.count(m) > old.count(m) for m in new) or "【此处识别不清晰】" in a["replacement"]:
                    r.bad(f"{where} 引的话里的注号要原样留在 replacement 里；[[缺:…]] 看清了才换成字，不许添新的")
                spans = taken.setdefault((action, a["target_id"]), [])
                if any(x < span[1] and span[0] < y for x, y in spans):
                    r.bad(f"{where} 和前面一条动到同一处")
                spans.append(span)
        elif action in (FIX_NOTE, DROP_NOTE):
            a = _used(entry, "target_id", *(["replacement"] if action == FIX_NOTE else []))
            if a["target_id"] not in notes:
                r.bad(f"{where}.target_id 不是这次给的 AI 注的号；书上原有的注是一段，请用改原文、改译文")
            if action == FIX_NOTE and (not isinstance(a["replacement"], str) or not a["replacement"].strip() or "[[" in a["replacement"]):
                r.bad(f"{where}：改注要在 replacement 里交整条新的注，不带 [[ ]] 记号")
        elif action == LEAVE:
            a = _used(entry)
        else:
            r.bad(f"{where}.action 只能是 {[FIX_SOURCE, FIX_WORDS, FIX_NOTE, DROP_NOTE, LEAVE]}")
            continue
        kept.append(a)
    return kept


def _ripple(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
            step_context: dict[str, Any] | None) -> ParsedResponse:
    """一段一项收：不在这张单上的不认，合格的先收下，漏的、不合格的只补那几段。"""
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    entries: Any = _extract_complete_array_objects(stripped, "advice") if parsed is None else parsed.get("advice")
    if not isinstance(entries, list):
        errors.append("advice 必须为列表")
        entries = []
    due = {u.unit_id: u for u in units}
    good: dict[str, dict[str, Any]] = {}
    outside: list[str] = []
    twice: list[str] = []
    wrong: dict[str, str] = {}
    for i, entry in enumerate(entries):
        uid = entry.get("unit_id") if isinstance(entry, dict) else None
        if not isinstance(uid, str) or uid not in due:
            errors.append(f"advice[{i}] 的号 {uid!r} 不在这张单上，不收")
            outside += [uid] if isinstance(uid, str) and uid not in outside else []
            continue
        r = _Reader()
        item = _check_item(r, entry, due[uid].payload)
        if r.errors:
            wrong[uid] = "；".join(r.errors)
        elif json.dumps(good.setdefault(uid, item), sort_keys=True) != json.dumps(item, sort_keys=True):
            twice.append(uid)
            wrong[uid] = "同一段交了两份不一样的"
    good = {uid: item for uid, item in good.items() if uid not in wrong}
    missing = [uid for uid in due if uid not in good]
    errors += [f"{uid}：{why}" for uid, why in wrong.items()] + ([f"还缺 {missing}"] if missing else [])
    return ParsedResponse(process_name=spec.name, is_complete_format=complete and not errors, valid_items=good, missing_unit_ids=missing,
                          invalid_unit_reasons=wrong, out_of_scope_ids=outside, conflicting_ids=twice, format_errors=errors)


def _check_item(r: _Reader, entry: dict[str, Any], told: dict[str, Any]) -> dict[str, Any]:
    """交回收下来的样子：这个动作用不着的字段填了什么都不看。"""
    from .e_apply import Change, apply_changes, locate

    r.text(entry.get("reason"), "reason", empty=False)
    kept = {"unit_id": entry["unit_id"], "action": entry.get("action"), "edits": [], "new_text": "", "reason": entry.get("reason")}
    allowed = (STAY, REWORD) if told["renamed"] and told["old_source"] == told["new_source"] else (STAY, REWORD, REDO)
    if kept["action"] not in allowed:
        r.bad(f"action 只能是 {list(allowed)}")
    if r.errors or kept["action"] == STAY:
        return kept
    if kept["action"] == REWORD:
        rows = entry.get("edits")
        if not isinstance(rows, list) or not rows or not all(isinstance(e, dict) for e in rows):
            r.bad("改字要在 edits 里写明每一处的 quote 和 replacement")
            return kept
        changes = []
        for e in rows:
            span, why = locate(told["text"], e["quote"]) if isinstance(e.get("quote"), str) and isinstance(e.get("replacement"), str) \
                else (None, "每一处的 quote、replacement 都要写")
            if span is None:
                r.bad(why)
                return kept
            changes.append(Change(*span, e["replacement"]))
        if any(a is not b and a.start < b.end and b.start < a.end for a in changes for b in changes):
            r.bad("几处改动叠在一起")
            return kept
        text = apply_changes(told["text"], changes)
        if text == told["text"]:  # 改完和原来一样，就是不用动
            return {**kept, "action": STAY}
        kept["edits"] = [{"quote": e["quote"], "replacement": e["replacement"]} for e in rows]
    else:
        text = kept["new_text"] = entry.get("new_text")
        r.text(text, "new_text", empty=False)
        if r.errors:
            return kept
    if not text.strip() or _marks(text) not in (sorted(told["marks"]), _marks(told["text"])) or "【此处识别不清晰】" in text:
        r.bad(f"改完以后，注号和缺口记号要正好是 {told['marks']}")
    return kept


# --- 登记 ---

_FIX_WORDS = (
    "【待试验】一本外文书已经译成中文，读者读的时候指着一处说不对。请你对着原书的页图，把那一段的原文、译文看一遍，说该不该改、怎么改。"
    "你只提建议，读者看过才定。\n\n" + _MARKS + "\n"
    "给你的材料：\n"
    "· units 里只有一件：segment_id 是读者指着的那一段，issue 是读者的话，quote 是他点中的那几个字（没有这一项，就是说整段）。\n"
    "· page_images 是那一段印在的那几页，照先后；页眉、页码和同页别的段不用管。\n"
    "· segments 里有读者指着的那一段，和跟它连着的注（或者引着这条注的正文）。source_text 是从书上抄下来的原文，translation 是现在的译文。\n"
    "· printed_notes 写明 segments 里哪几段是书上原有的注，note_no 是书上印的注号；正文图上看到的那个角标就是它。\n"
    "· ai_notes 是这个中文版自己加的注，原书没有；text 是注的正文。\n"
    "· 有 glossary 的，是全书统一的译名，by 写着“读者”的是读者定的，不要改；style 是全书的文风。\n\n"
    "怎样交（advice 里一条建议一项；下面没说要填的字段，填空字符串）：\n"
    "1. 先看图：原文抄得对不对；再看译文：意思对不对、读者会不会误会。读者不一定说得对，以图为准。\n"
    "2. 原文抄错了，action 写“改原文”；译得不对，写“改译文”。target_id 写要改的那一段的段号。quote 从要改的那份文字里一字不差地抄："
    "改原文抄 source_text，改译文抄 translation，不要照图抄；抄的话在那一段里只能出现一次，短了不够分辨就多抄几个字。"
    "replacement 写换成什么。只动不对的几个字，不重写整段。原文错了带得译文也错的，两条都交。\n"
    "3. quote 里带着 [[注:…]] 的，replacement 里照样留着。带着 [[缺:…]] 的，图上认出来了就在 replacement 里换成那几个字，认不出来就别碰那一处。\n"
    "4. AI 注说错了，写“改注”，replacement 交整条新的注；不该有，写“删注”。target_id 都写 A 开头的注号，quote 留空。"
    "书上原有的注本身就是 segments 里的一段，照第 2 条改。\n"
    "5. 看过觉得都不用改，只交一条“维持”：只填 action 和 reason，target_id、quote、replacement 都是空字符串，"
    "像 {\"action\": \"维持\", \"target_id\": \"\", \"quote\": \"\", \"replacement\": \"\", \"reason\": \"书上印的就是向北，译文没有错。\"}。\n"
    "6. reason 是说给读者听的，用平常话写明图上印的是什么、为什么这样改；不要写段号这类程序的号。")

_RIPPLE_WORDS = (
    "【待试验】一本外文书已经译成中文、交给读者。读者后来改过几处原文，或者改过几个译名，别处的中文可能要跟着动。"
    "下面每一件是可能受影响的一处，请逐件看要不要动、怎么动。你只提建议，读者看过才定。\n\n" + _MARKS + "\n"
    "给你的材料：\n"
    "· units 一件一处。unit_id 是这一件的号，交回时照抄。kind 写这是什么：译文、AI 注（中文版自己加的注），或者导读（中文版卷首的介绍）。\n"
    "· text 是现在的中文，要动就动它。why 写为什么找到这一处：这一段的原文改了哪几个字，或者挨着的段改过，"
    "或者这段译文是把几截直接接起来的、还没有人通读过。\n"
    "· old_source 是当初照着译的原文，new_source 是现在的原文；两样一样，说明这一段自己没有改，是旁边的段或者译名变了。注和导读没有原文，两样都空着。\n"
    "· renamed 列出换过的译名和书名，old 是旧的，new 是现在定的；没有换过的是空的。\n"
    "· marks 是改完以后 text 里应当正好有的那几个记号。\n"
    "· materials 里的 changed 列出全书改过原文的各段，前后两种都有，供你对照。glossary 是全书统一的译名，style 是文风。\n\n"
    "怎样交（advice 里一件一项，一件不能少；unit_id、action、reason 每件都填）：\n"
    "1. 先把 text 从头到尾通读一遍：句子通不通，接起来的地方断没断、重没重；有 new_source 的，再一句一句对着看，意思合不合、漏没漏、多没多。"
    "通读过、都没有毛病，才写“不动”，edits 交空列表，new_text 留空。只因为看着像、或者改动不在这一段，就不通读，是不行的。\n"
    "2. 换几个字就行的，写“改字”：edits 里每处写 quote 和 replacement，quote 从 text 里一字不差地抄，在 text 里只能出现一次，"
    "短了不够分辨就多抄几个字；同一个词有几处要换，就写几处，各带上旁边的字。new_text 留空。\n"
    "3. 原文改得多，换几个字救不回来的，才写“重译”：new_text 交这一段完整的新译文，edits 交空列表。只译 new_source，不要把旁边的段译进来。\n"
    "4. 改完以后，记号要正好是 marks 里那几个，一个不多，一个不少。\n"
    "5. 有 renamed、old_source 和 new_source 一样、why 里也没有别的缘故的，只看这几个名字：确实是同一个人、同一个地方、说的就是这本书的，把旧的换成新的；"
    "字一样、其实说的是别的，就别动。别处一个字不改，也不许重译。\n"
    "6. reason 是说给读者听的，用平常话写一两句，不要写段号这类程序的号。")

_FILL_WORDS = (
    "【待试验】一本外文书已经译成中文、交给读者。读者后来发现漏了一段，或者把一段拆成了两段，新的这一段还没有译文。请把它译成自然流畅的中文。\n\n" + _MARKS + "\n"
    "给你的材料：units 里的 source_text 是要译的原文，unit_id 就是它的段号；role 是它的身份，note_no 是原注在书上印的号，belongs_to 是它附着在哪几段。"
    "prev_context、next_context 是紧挨着它的前后各段的原文，只供你看上下文，不要译出来交。\n\n"
    "怎样交：segments 里每段一项：segment_id 照抄 unit_id；translation 是译文；new_names 是这一段里 glossary 没有收的人名、地名，每个写 source 原文和 translation 译法，"
    "没有就交空列表。\n"
    "1. 原文里的 [[注:…]]、[[缺:…]] 原样放进译文里相当的位置，一个不多，一个不少，不要猜缺的是什么字。\n"
    "2. 名字照 glossary 译，by 写着“读者”的绝对不改；文风照 style。译文里不要括注外文原名。\n"
    "3. 这一段可能从半句开始、到半句结束，照样译这半句，不要补全。")


def register(registry: ProcessRegistry) -> None:
    registry.register(ProcessSpec(
        name="fix_review", display_name="查错复看", response_kind="fix_review", artifact_kind="fix_review", storage_mode="whole",
        can_verify_completeness=False, splittable=False, single_unit_only=True, enforce_material_schema=True, artifact_object_id_role="问题号",
        context_validator=_fix, description="读者指着一处说不对，对着原页看一次，只交建议和理由。",
        step_specs=(StepSpec(
            step_no=1, step_name="对着原页看读者说的这一处", top_level_fields=("advice",), envelope_field="advice",
            nested_field_specs=(("advice", _ADVICE),), enum_constraints=(("action", (FIX_SOURCE, FIX_WORDS, FIX_NOTE, DROP_NOTE, LEAVE)),),
            unit_required_fields=("segment_id", "issue"), unit_optional_fields=("quote",),
            context_required_fields=("page_images", "segments", "printed_notes", "ai_notes"), context_optional_fields=NAMING_FIELDS,
            normal_example={"advice": [
                {"action": FIX_SOURCE, "target_id": "U0003", "quote": "turned north", "replacement": "turned south",
                 "reason": "书上印的是 south，抄错了。"},
                {"action": FIX_WORDS, "target_id": "U0003", "quote": "折向北去", "replacement": "折向南去", "reason": "原文是向南，译文跟着改。"}]},
            prompt_text=_FIX_WORDS),)))
    registry.register(ProcessSpec(
        name="ripple_review", display_name="牵连复看", response_kind="ripple_review", artifact_kind="ripple_review", storage_mode="itemized",
        can_verify_completeness=True, splittable=True, enforce_material_schema=True, artifact_object_id_role="建议号",
        id_field="unit_id", content_field="action", context_validator=_ripple,
        description="原文或者译名改过以后，受牵连的译文、注和导读各看一遍，只交建议。",
        step_specs=(StepSpec(
            step_no=1, step_name="看受牵连的中文要不要跟着动", top_level_fields=("advice",), envelope_field="advice",
            required_entry_fields=_ITEM, nested_field_specs=(("edits", ("quote", "replacement")),),
            enum_constraints=(("action", (STAY, REWORD, REDO)),),
            unit_required_fields=_UNIT, context_required_fields=("changed",), context_optional_fields=NAMING_FIELDS,
            normal_example={"advice": [
                {"unit_id": "C0002.1", "action": STAY, "edits": [], "new_text": "", "reason": "旁边那段只是改了一个拼写，这里的意思没有变。"},
                {"unit_id": "C0002.2", "action": REWORD, "edits": [{"quote": "折向北去", "replacement": "折向南去"}], "new_text": "",
                 "reason": "原文改成了向南，译文跟着改。"}]},
            prompt_text=_RIPPLE_WORDS),)))
    translate = registry.get("translate")
    (step,) = translate.step_specs
    registry.register(replace(
        translate, name="fill_translate", display_name="牵连补译", artifact_kind="fill_translate", order_check=None,
        step_specs=(replace(step, step_name="译还没有译文的这一段", prompt_text=_FILL_WORDS,
                            unit_optional_fields=("role", "note_no", "belongs_to")),),
        description="后来插进来、拆出来还没有译文的段，照翻译的格式译一遍，交来的先存成建议。"))
