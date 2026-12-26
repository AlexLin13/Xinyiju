"""归并译名、全书通读两道工序的登记：要什么材料、交什么格式、怎样核收件。

和 registry 里别的工序守同一条线：只核字段、类型、号对不对得上发出去的材料，不判断内容说得对不对。
"""

from __future__ import annotations

import re
from typing import Any

from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .registry import (
    ParsedResponse,
    ProcessRegistry,
    ProcessSpec,
    StepSpec,
    WorkUnit,
    _extract_complete_array_objects,
    _parse_single_json_object,
)

VERDICT_FIELDS = ("item_id", "source", "translation", "scope")
DOUBT_FIELDS = ("segment_id", "quote", "issue")
ASK_FIELDS = ("find_words", "read_segments")  # 分了份的长书，通读可以先说要在本书译文里查什么
CANDIDATE_FIELDS = ("segment_id", "quote", "stuck", "misread", "covered")
DOUBT, CANDIDATE = "译文疑问", "注释候选"  # 通读交的两列，存在一处，凭 kind 分


def _entries(raw_text: str, truncated: bool, fields: tuple[str, ...],
             more: tuple[str, ...] = ()) -> tuple[dict[str, list[Any]], bool, list[str]]:
    """顶层正好是这几列；more 是可以不写的。断件里已经写完整的条目照样取出来，另记这一件不完整。"""
    parsed, stripped, complete, errors = _parse_single_json_object(raw_text, truncated)
    if parsed is None:
        return {f: _extract_complete_array_objects(stripped, f) for f in fields}, False, errors
    if not set(fields) <= set(parsed) <= {*fields, *more}:
        errors.append(f"顶层字段必须正好是 {list(fields)}，实际是 {sorted(map(str, parsed))}")
    out = {}
    for f in (*fields, *more):
        out[f] = parsed[f] if isinstance(parsed.get(f), list) else []
        if f in parsed and (not isinstance(parsed[f], list) or (f in more and not all(isinstance(x, str) and x.strip() for x in parsed[f]))):
            errors.append(f"{f} 必须为{'非空字符串' if f in more else ''}列表")
    return out, complete, errors


def _text_problem(row: Any, fields: tuple[str, ...], filled: tuple[str, ...]) -> str:
    if not isinstance(row, dict) or set(row) != set(fields):
        return f"必须正好有字段 {list(fields)}"
    if wrong := [f for f in fields if not isinstance(row[f], str) or (f in filled and not row[f].strip())]:
        return f"{wrong} 必须为{'非空' if set(wrong) & set(filled) else ''}字符串"
    return ""


# --- 归并译名 ---


def _check_merge(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
                 context: dict[str, Any] | None) -> ParsedResponse:
    """逐条认收：每条报来的新名字归到哪一条。表里已有的照抄那一条，不许改它的译法。

    只有校对拿着原文疑过的那几行（单位里带 doubt）可以改译法，而且只能由答这条疑问的那几条来改，几条要改得一样。
    """
    wanted = [u.unit_id for u in units]
    got, complete, errors = _entries(raw_text, truncated, ("names",))
    table = {(n["source"], n["scope"]): n["translation"] for n in (context or {}).get("glossary") or []}
    bad: dict[str, str] = {}
    good: dict[str, dict[str, str]] = {}
    outside, clash = [], []
    for i, row in enumerate(got["names"]):
        problem = _text_problem(row, VERDICT_FIELDS, VERDICT_FIELDS[:3])
        item = row.get("item_id") if isinstance(row, dict) else None
        if problem:
            errors.append(f"names[{i}] {problem}")
            if item in wanted:
                bad[item] = problem
        elif item not in wanted:
            outside.append(item)
            errors.append(f"names[{i}] 的 item_id {item!r} 不是这次报来的")
        elif item in good and good[item] != row:
            clash.append(item)
        else:
            good[item] = dict(row)
    contested = {u.unit_id: (u.payload["source"], u.payload["scope"]) for u in units if "doubt" in u.payload}
    scopes: dict[str, set[str]] = {}
    says: dict[tuple[str, str], set[str]] = {}
    for source, scope in [*table, *((v["source"], v["scope"]) for v in good.values())]:
        scopes.setdefault(source, set()).add(scope)
    for v in good.values():
        says.setdefault((v["source"], v["scope"]), set()).add(v["translation"])
    for item, v in good.items():
        key = (v["source"], v["scope"])
        if item in clash:
            bad[item] = "同一条交了两种归法"
        elif item in contested and key != contested[item]:
            bad[item] = f"这一条问的是表里“{contested[item][0]}”那一行定得对不对，source、scope 照抄那一行"
        elif key in table and table[key] != v["translation"] and key not in contested.values():
            bad[item] = f"表里“{key[0]}”已经定作“{table[key]}”，归到这一条就照抄它"
        elif len(says[key]) > 1:
            bad[item] = f"同一条“{key[0]}”定了几种译法：{sorted(says[key])}，只能定一种"
        elif key not in table and not key[1] and len(scopes[key[0]]) > 1:
            bad[item] = f"“{key[0]}”不止一条，要写 scope 说明是哪一个；归到已有那一条的，scope 也照抄"
    errors += [f"{item}：{why}" for item, why in bad.items()]
    good = {item: v for item, v in good.items() if item not in bad}
    missing = [x for x in wanted if x not in good]
    if missing:
        errors.append(f"还缺这几条的交代：{missing}")
    return ParsedResponse(process_name=spec.name, is_complete_format=complete and not errors, valid_items=good,
                          missing_unit_ids=missing, invalid_unit_reasons=bad, out_of_scope_ids=outside,
                          conflicting_ids=clash, format_errors=errors)


# --- 通读 ---


def _check_reading(spec: ProcessSpec, raw_text: str, units: list[WorkUnit], truncated: bool, step_no: int,
                   context: dict[str, Any] | None) -> ParsedResponse:
    """两列都可以空；段号只能是这一份里的。没有注释要做的，候选交了也不收。

    分了份的长书（材料里有 chapters）第一步可以只说要在别的份里查什么，算办完了一步；短书手上就是全部译稿，没有可查的。
    先前没有这两列的旧单子、旧回件照样收。
    """
    here = {s["segment_id"] for s in (context or {}).get("reading_segments") or []}
    got, complete, errors = _entries(raw_text, truncated, ("doubts", "candidates"), ASK_FIELDS if step_no == 1 else ())
    if any(got.get(f) for f in ASK_FIELDS):
        if not (context or {}).get("chapters"):
            errors.append(f"你手上就是全部译稿，没有别处可查；{list(ASK_FIELDS)} 交空列表，直接交件")
        elif got["doubts"] or got["candidates"]:
            errors.append(f"要么先查（只填 {list(ASK_FIELDS)}，doubts、candidates 交空列表），要么直接交，不能两样都填")
        elif complete and not errors:
            return ParsedResponse(process_name=spec.name, is_complete_format=True, is_intermediate_step=True,
                                  intermediate_payload={f: list(dict.fromkeys(got[f])) for f in ASK_FIELDS})
    found: list[dict[str, Any]] = []
    outside: list[str] = []
    for field, fields, filled in (("doubts", DOUBT_FIELDS, ("segment_id", "issue")),
                                  ("candidates", CANDIDATE_FIELDS, ("segment_id", "stuck"))):
        for i, row in enumerate(got[field]):
            if problem := _text_problem(row, fields, filled):
                errors.append(f"{field}[{i}] {problem}")
            elif row["segment_id"] not in here:
                outside.append(row["segment_id"])
                errors.append(f"{field}[{i}] 的段号 {row['segment_id']!r} 不在这一份里")
            elif field == "doubts":
                found.append({"kind": DOUBT, **row})
            elif (context or {}).get("notes_wanted"):
                found.append({"kind": CANDIDATE, "segment_id": row["segment_id"], "quote": row["quote"], "issue": row["stuck"],
                              "misread": row["misread"], "covered": row["covered"]})
    return ParsedResponse(process_name=spec.name, is_complete_format=complete and not errors, findings=found,
                          out_of_scope_ids=outside, format_errors=errors)


# --- 材料 ---


def check_material(name: str, value: Any) -> str | None:
    """通读和翻译关后添的几样材料的字段类型；交回毛病，没有就空。登记处开单时调。"""
    def segments() -> bool:
        return isinstance(value, list) and all(
            isinstance(x, dict) and set(x) == {"segment_id", "role", "translation"} and all(isinstance(v, str) for v in x.values()) for x in value)

    good = {
        "reading_segments": lambda: bool(value) and segments(),
        "before_segments": lambda: segments(), "after_segments": lambda: segments(),
        "part_note": lambda: isinstance(value, str) and bool(value.strip()),
        "notes_wanted": lambda: isinstance(value, bool),
        "name_doubts_wanted": lambda: isinstance(value, bool),
        "figure_context": lambda: isinstance(value, list) and bool(value) and all(
            isinstance(x, dict) and set(x) == {"unit_id", "prev", "next"} and isinstance(x["unit_id"], str) and all(
                isinstance(m, dict) and set(m) == {"segment_id", "source_text"} and all(isinstance(v, str) for v in m.values())
                for m in [*x["prev"], *x["next"]]) for x in value),
        "groups": lambda: isinstance(value, list) and len(value) > 1 and all(
            isinstance(x, dict) and set(x) == {"batch", "doubt_ids", "segment_ids"} and isinstance(x["batch"], str)
            and all(isinstance(v, list) and v and all(isinstance(i, str) for i in v) for v in (x["doubt_ids"], x["segment_ids"])) for x in value),
    }.get(name)
    return None if good is None or good() else f"{name} 的样子不对"


# --- 表：程序数得出的行、格和记号 ---

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _cells(text: str) -> list[list[str]]:
    return [row.split("\t") for row in text.split("\n")]


def _anchors(rows: list[list[str]]) -> dict[str, list[tuple[int, int]]]:
    """每个数字、注号、缺口号印在第几行第几格。"""
    out: dict[str, list[tuple[int, int]]] = {}
    for i, row in enumerate(rows, start=1):
        for j, cell in enumerate(row, start=1):
            marks = [m.group(0) for pattern in (NOTE_MARKER_RE, GAP_MARKER_RE) for m in pattern.finditer(cell)]
            bare = GAP_MARKER_RE.sub(" ", NOTE_MARKER_RE.sub(" ", cell))
            for mark in (*marks, *(n.replace(",", "") for n in _NUMBER.findall(bare))):
                out.setdefault(mark, []).append((i, j))
    return out


def table_problems(source: str, translation: str) -> str:
    """一张表的原文和译文，行、格、数字、记号对不上的地方，说给校对听；都对得上又行行认得出的交回空串。

    认一行靠只出现过一次的数字和记号。一样也没有的行，程序就说认不出，不拿行数相等、字数差不多当作没有串行。
    """
    was, now = _cells(source), _cells(translation)
    said = [f"原文 {len(was)} 行，译文 {len(now)} 行。"] if len(was) != len(now) else [
        f"第 {i} 行原文 {len(a)} 格，译文 {len(b)} 格。" for i, (a, b) in enumerate(zip(was, now), start=1) if len(a) != len(b)]
    before, after, known = _anchors(was), _anchors(now), set()
    for mark, places in before.items():
        if len(places) != 1 or len(after.get(mark, ())) != 1:
            continue
        (row, cell), (row_now, cell_now) = places[0], after[mark][0]
        known.add(row)
        if (row, cell) != (row_now, cell_now):
            said.append(f"{mark} 原文在第 {row} 行第 {cell} 格，译文在第 {row_now} 行第 {cell_now} 格。")
    unknown = [str(i) for i, row in enumerate(was, start=1) if i not in known and any(c.strip() for c in row)]
    if unknown and len(was) > 1:
        said.append(f"第 {'、'.join(unknown)} 行没有对得上的数字或记号，程序认不出它们有没有串行。")
    return "".join(said)


# --- 这一张另要交代的话 ---

_TABLE = {
    "translate": "role 是“表”的：一行占一行，各格之间一个制表符，照原来的行、格先后译，不并行、不拆行、不换位置，空着的格子也留着；"
                 "每行的数字、单位、有没有“不”都照这一行的原文。",
    "copyedit": "role 是“表”的，一行一行对：有没有哪两行调了位置，这一行的数字、单位、“不”有没有落到别行、漏掉或者说反。"
                "quote 可以连着几行抄，换行和制表符照抄。table_check 是程序数出来的行、格、数字、注号对不上的地方，和它认不出的行；"
                "它只数记号，不懂意思，写了的不一定错，没写的也不等于对，都要你照原文定。"}
_FIGURE = ("figure_context 说的是图下面印的说明，图本身没有给你。每项写明 unit_id 那条图说印在哪里：prev、next 是它前面、后面最近的正文，"
           "只供你看；只写了段号的，原文就在这次给的材料里。图说里的“他”“这里”先照它自己的 prev、next 认，不要因为和别的段同送就当成说的是那些段。")
_GROUPS = ("这一张合着几批的疑问，groups 每项写明 batch 哪一批、doubt_ids 它的疑问号、segment_ids 它能改的段。各组分开看、分开答："
           "一条结论的 doubt_ids 不能跨两组，segment_id 只能是本组的。")


ALL_MORE = (*_TABLE.values(), _FIGURE, _GROUPS)


def more_words(process_name: str, units: list[dict[str, Any]], materials: dict[str, Any]) -> str:
    """有表、有搭车的图说、合了几组疑问的单子，说明后面另加的话；都没有就空着。用不上的单子不带，省得白付。"""
    said = []
    if process_name in _TABLE and any(u.get("payload", u).get("role") == "表" for u in units):
        said.append(_TABLE[process_name])
    if materials.get("figure_context"):
        said.append(_FIGURE)
    if materials.get("groups"):
        said.append(_GROUPS)
    return "".join(f"\n{x}" for x in said)


# --- 通读的说明 ---

_READING_EXAMPLE = {
    "doubts": [{"segment_id": "U0012", "quote": "他的表哥", "issue": "前面说这个人是他堂弟，这里成了表哥。"}],
    "candidates": [{"segment_id": "U0020", "quote": "引水员", "stuck": "不知道引水员是做什么的，看不出他为什么先到",
                    "misread": "会当成挑水的人", "covered": ""}]}
_READING_WORDS = (
    "【待试验】请你当一个普通的中文读者，把下面的译稿从头读到尾。这位读者中文很好、读得仔细，但是没有外国历史、宗教、"
    "旧行当、旧制度的底子：外国的节日和结账日、旧时的职业和器具、当时的法令和办事规矩、书里顺口提到的典故，他多半不知道。它是一本外文书的中文译稿，已经照成书的样子排好，你看不到原文。\n"
    "给你的材料：\n"
    "- reading_segments 是译稿，照读的先后一段一项。translation 是这一段印出来的字；role 是它在书里是什么："
    "标题、正文、原注（原书作者自己的注，紧跟在它所注的那一段后面）、表（格子之间用制表符隔开）、图（图下面的说明，图本身没有给你）；"
    "segment_id 是段号，像 U0012，是我们为了指得准编的，不会印在书里，读的时候不用管，提问题时用它说明是哪一段。\n"
    "- part_note 说明这是全书的哪一份、你能看到哪里。\n"
    "- before_segments、after_segments 只有一章拆成几份时才有，是紧挨在这一份前面、后面的一段（连同它的原注），只给你看接不接得上。"
    "不要给它们提问题；从你这一份里起头、牵到后面那一段的，照你这一份里起头的那一段提。\n"
    "- notes_wanted 说买书的人要不要我们在书里加注释。\n"
    "- units 里只有一项，像 T01，是这一份译稿的编号，不是段号，交回时用不着它。\n"
    "- 译稿里形如 [[注:U0009]] 的是原书的注号，指的是段号为 U0009 的那条原注，印出来只是一个小数字；"
    "形如 [[缺:G0001]] 的是原书印得看不清的地方，印出来会照实说明。这两种都不是毛病。\n"
    "只提两种问题，分两列交；没有就交空列表。不要逐段填，也不写读后感：\n"
    "1. doubts：译文读着不对的地方，像句子不通、前后矛盾、同一个人有两个名字或两种称呼。segment_id 写哪一段；"
    "quote 从这一段的 translation 里一字不差地抄出有问题的那几个字，说不准是哪几个字就留空；issue 写哪里不对，要对着别处看的写明别处怎样说。"
    "只指出来，不用交改好的译文。\n"
    "2. candidates：译文没有毛病，可是普通读者会看不懂，或者会把意思读错，值得加一条注释的地方。segment_id、quote 同上；"
    "stuck 写读者卡在哪里、不知道什么；misread 写会错成什么意思，不会读错就留空；"
    "covered 写你读到的这些里，书自己在哪里讲明白过，没有讲过就留空。"
    "凡是要靠外国的历史、宗教、习俗、行当、器具、制度才明白这句话为什么这样写、这个人为什么这样做的，或者一般读者会照字面误会的，都提；"
    "你自己恰好知道的，也要替不知道的读者提。拿不准该不该提的就提，要不要注后面另有人决定，这里宁可多提。"
    "同一样不懂在几处碰到，照实各提一条。书有意留到后面才揭开的，不算。\n"
    "3. notes_wanted 是 false 的，candidates 交空列表，doubts 照提。\n"
    "4. 只能用 reading_segments 里有的段号，两列里的每一条都要写全规定的字段，空着的写成空字符串。"
)
_MAY_LOOK = (
    "\n这一步怎样交：\n"
    "- 材料里没有 chapters 的，你手上就是全部译稿，直接交件，find_words、read_segments 都交空列表。\n"
    "- 材料里有 chapters 的，是长书分了份，你手上只有其中几章。chapters 列出全书各章，照先后排：lead 是这一章头一段的段号，"
    "last 是最后一段的段号，title 是题名（空的是没有题名）。读完以后有两种交法，只能选一种：\n"
    "  甲、不用看别处也断得了：直接交件，find_words、read_segments 交空列表。\n"
    "  乙、有的地方要对着别的章才断得了，像这个人在别处叫什么、这件事别处怎样说、别处讲明白过没有：先只写要查什么，"
    "doubts、candidates 都交空列表。find_words 写要在别的章里找的中文词，read_segments 写要翻看的段号。"
    "查的只是这本书的中文译稿，只能查这一次；下一步把查到的给你，那时再把全部问题一起交。")
_LOOKED = (
    "\n你上一步说要在别的章里查东西（原话在 previous_steps 里）。查到的段在 looked_up 里：segment_id 是段号，text 是那一段的译文；"
    "没有查到、没有给的，在 not_given 里说明。chapters 是全书各章的起止段号和题名。\n"
    "这一步必须交件，不能再查；把你这一份里读到的全部问题都写上，不只是刚查过的那几处。"
    "looked_up 里的段只供核对，segment_id 仍然只能写 reading_segments 里有的。")


# --- 登记 ---


def register(registry: ProcessRegistry) -> None:
    registry.register(ProcessSpec(
        name="name_merge", display_name="归并译名", response_kind="name_merge", artifact_kind="name_merge",
        artifact_object_id_role="报来的那一条", can_verify_completeness=True, splittable=False, storage_mode="itemized",
        id_field="item_id", content_field="translation", enforce_material_schema=True, context_validator=_check_merge,
        description="一轮译完，译者报来的新名字和校对对译名的异议一次定齐；逐条交代归到哪一条，认得出，不能拆。",
        step_specs=(StepSpec(
            step_no=1, step_name="定新名字", top_level_fields=("names",), envelope_field="names",
            required_entry_fields=VERDICT_FIELDS,
            unit_required_fields=("source", "translation", "segment_id", "context"), unit_optional_fields=("scope", "quote", "doubt"),
            context_required_fields=("glossary",),
            normal_example={"names": [
                {"item_id": "M11_001", "source": "Petrel", "translation": "海燕号", "scope": "船"},
                {"item_id": "M11_002", "source": "Petrel", "translation": "海燕号", "scope": "船"}]},
            prompt_text=(
                "【待试验】一本书由几位译者分头译成中文。每位译者遇到译名表里没有的名字（人名、地名、船名、机构、反复出现的术语），"
                "先照自己的意思译了，再报上来。他们互相没有商量过，所以同一个名字可能有几种译法。请你把报来的名字一次定下来。\n"
                "给你的材料：\n"
                "- units 是报来的名字，一处一条。unit_id 是这一条的编号，像 M11_001，是我们为了对账编的，书里没有。"
                "source 是这个名字在原文里的写法，translation 是那位译者用的译法，segment_id 是它在哪一段（段号也是我们编的），"
                "context 是那里的一小截原文，头尾可能是断的。\n"
                "- glossary 是已经定下来的译名表，一行一个名字：source 原文写法；translation 定好的译法；"
                "scope 是一句短说明，写这个名字指的是谁、是什么，同样写法指着两个人时就靠它分开，可以是空的；"
                "by 是谁定的，“读者”是买书的人亲自定的，“定名”是开译以前定的。\n"
                "要求：\n"
                "1. units 里有几条，names 就交几条。item_id 照抄那一条的 unit_id；source、translation、scope 三样合起来，"
                "写的是这一条最后归到译名表的哪一行，不是把译者报的抄一遍。\n"
                "2. 归到 glossary 里已有的一行：把那一行的 source、translation、scope 原样照抄，一个字也不改。\n"
                "3. 表里没有的，就是新添一行。几条说的是同一个名字，它们的 source、translation、scope 要写得完全一样，"
                "译法从报来的几种里挑一种，都不好也可以另定；原文因为单复数、变格写得不一样的，source 统一写成基本的那一种。\n"
                "4. 写法一样、指的不是同一个人或同一样东西的，分成两行，各写各的 scope 说明是谁。是不是同一个，看 context 里说的事，不要只看拼写。\n"
                "5. 原文只叫名、只叫姓或者用简称的（表里是 Tobias Vane，这里只写 Tobias），照短的另添一行："
                "source 写短的原文，translation 写短的译法，用字和全名里相应的那几个字一致，scope 写明是谁的短称。不要归到全名那一行，免得处处被改成全名。\n"
                "6. scope 只用几个字说是谁、是什么，能和别的行分开就行，像“船”“引水员”“Tobias Vane 的短称”；不需要就留空。"
                "不写理由，不写怎样定的。\n"
                "7. 带 doubt 的几条不是新名字，是校对拿着原文，说 glossary 里这一行定错了：source、scope、translation 是表里现在的那一行，"
                "context 里有作证的原文，doubt 是理由，quote 是译文里用着它的几个字。交回时 source、scope 照抄；"
                "原文确实证明定错了的，translation 写该用的译法，证据不够、只是另一种译法也行的，照抄现在的译法，不改。"
                "同一行有几条这样的疑问，几条写得一样。别的条目归到这一行的，也照你这次定下的写。"),
        ),)))
    reading = {"nested_field_specs": (("doubts", DOUBT_FIELDS), ("candidates", CANDIDATE_FIELDS))}
    registry.register(ProcessSpec(
        name="read_through", display_name="通读", response_kind="read_through", artifact_kind="read_through",
        artifact_object_id_role="派工单号", can_verify_completeness=False, splittable=False, storage_mode="findings",
        single_unit_only=True, id_field="segment_id", content_field="issue", enforce_material_schema=True,
        context_validator=_check_reading,
        description="译稿排好以后，用普通中文读者的眼光读一遍；译文疑问和注释候选分开交，都可以空。认不出，不能拆。",
        step_specs=(
            StepSpec(
                step_no=1, step_name="通读译稿，长书也可以先说要查什么", top_level_fields=(*ASK_FIELDS, "doubts", "candidates"), envelope_field="doubts",
                context_required_fields=("reading_segments", "part_note", "notes_wanted"), context_optional_fields=("chapters", "before_segments", "after_segments"), allows_intermediate=True,
                empty_example={"find_words": [], "read_segments": [], "doubts": [], "candidates": []},
                normal_example={"find_words": [], "read_segments": [], **_READING_EXAMPLE}, prompt_text=_READING_WORDS + _MAY_LOOK, **reading),
            StepSpec(
                step_no=2, step_name="带着查到的交件", top_level_fields=("doubts", "candidates"), envelope_field="doubts",
                deferred_context_fields=("looked_up",), context_optional_fields=("not_given",), inherits_prev_step_context=True,
                empty_example={"doubts": [], "candidates": []}, normal_example=_READING_EXAMPLE, prompt_text=_READING_WORDS + _LOOKED, **reading),
        )))
