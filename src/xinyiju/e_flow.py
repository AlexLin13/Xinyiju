"""翻译的主入口：从交出的底本办到每段译文都落定。

派翻译 → 校对 → 复看、落笔 → 要整段重译的重译 → 补查一次 → 再复看、落笔。
照新报价办的书，每轮译完把译者报来的新名字归并进表，改了译名的找旧译法复看；校对这一趟了结以后通读，通读的疑问照同一套再走一趟。
下一轮派什么每次从存下的事实算（e_state），强行关掉再开走同一条路。不做网页。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from . import d_draft as d
from . import commission, deepseek, e_apply, e_names, find, n_flow, pricing, tryout
from . import e_state as s
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .d_deliver import check_draft
from .e_batch import Batch, beside, context_for_segment, pair_up, plan_batches, plan_reading
from .e_formats import table_problems
from .registry import RETRANSLATE_DOUBT_FIELDS, RETRANSLATION_FIELDS, SEGMENT_MATERIAL_FIELDS, WorkUnit
from .resume import BookRunner

MAX_COST_MICROS = 100_000  # 一张单的最高费用，沿用读页的

_TRANSLATE_FIELDS = ("source_text", "role", "note_no", "belongs_to")
# 每种单的单位里必给的和可给可不给的；多一样都不发
_UNIT_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    s.TRANSLATE: (_TRANSLATE_FIELDS, ()),
    s.COPYEDIT: (("source_text", "translation", "role", "note_no"), ("table_check",)),
    s.REVIEW: (("segment_id", "issue"), ("quote",)),
    s.RETRANSLATE: ((*_TRANSLATE_FIELDS, *RETRANSLATION_FIELDS), ()),
}
_UNIT_FIELDS[s.READ_RETRANSLATE] = _UNIT_FIELDS[s.RETRANSLATE]
_UNIT_FIELDS |= dict.fromkeys((s.RECHECK, s.READ_RECHECK), _UNIT_FIELDS[s.COPYEDIT])
_UNIT_FIELDS |= dict.fromkeys(s.ALL_REVIEWS, _UNIT_FIELDS[s.REVIEW])
# 材料里除了必给的，还可以有哪几样；没列的一样也没有
_MORE_MATERIALS = {s.TRANSLATE: {"figure_context"}, s.COPYEDIT: {"figure_context", "name_doubts_wanted"},
                   **dict.fromkeys((s.RECHECK, s.READ_RECHECK), {"figure_context"}), **dict.fromkeys(s.ALL_REVIEWS, {"groups"})}


class MaterialError(ValueError):
    """这张单的材料不对，不能开。"""


@dataclass
class Sheet:
    """拟好、还没开的一张单。"""

    kind: str
    key: str
    units: list[WorkUnit]
    materials: dict[str, Any]


# --- 开单前自己核材料 ---


def check_materials(facts: s.Facts, sheet: Sheet, opened: s.Order | None = None) -> None:
    """单位号不重复、字段类型对、原文和身份出自封存的底本、译文就是所记的那一版、不夹别的东西；
    疑问逐条对得上库里校对交来的原话。已经开出、还没交代的单（opened）也核，译名表认开单时的那一版；程序拟的话和挑选以存下的为准，照原样发。"""
    name = s.order_id(sheet.kind, sheet.key)

    def need(ok: bool, why: str) -> None:
        if not ok:
            raise MaterialError(f"派工单 {name} 不能开：{why}")

    def from_draft(item: dict[str, Any], sid: Any, *fields: str) -> None:
        need(isinstance(sid, str) and sid in facts.segments, f"段 {sid!r} 不在封存的底本里")
        for field in fields:
            need(item[field] == facts.segments[sid]["text" if field == "source_text" else field],
                 f"段 {sid} 的 {field} 和封存的底本不一样")

    def is_text(value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip())

    names_version = None if opened is None else opened.names_version
    naming = facts.naming if names_version is None else commission.naming_of(facts.table_at(names_version))
    if sheet.kind in (s.MERGE, s.READ):
        if opened is not None:
            facts.check_merge(opened) if sheet.kind == s.MERGE else facts.check_reading(opened)
        else:
            want = _merge_sheet(facts, sheet.key, naming) if sheet.kind == s.MERGE else \
                _read_sheet(facts, sheet.key, list(sheet.units[0].check_data["versions"]), sheet.units[0].check_data["parts"],
                            sheet.units[0].check_data.get("beside"))
            need([u.to_dict() for u in sheet.units] == [u.to_dict() for u in want.units] and sheet.materials == want.materials,
                 "问的和给的，和照库里事实该拟的不一样")
        return

    ids = [u.unit_id for u in sheet.units]
    need(bool(ids) and all(is_text(i) for i in ids), "没有办理单位，或者单位号不是字")
    need(len(set(ids)) == len(ids), f"单位号重了：{sorted({i for i in ids if ids.count(i) > 1})}")
    required, optional = _UNIT_FIELDS[sheet.kind]
    for u in sheet.units:
        p, where = u.payload, f"单位 {u.unit_id} "
        need(set(required) <= set(p) <= {*required, *optional}, f"{where}给的材料多了或少了：{sorted(map(str, p))}")
        need(not u.required_markers, f"{where}夹了内部核对用的记号数")
        for field in p:
            if field == "belongs_to":
                need(isinstance(p[field], list) and all(isinstance(x, str) and x in facts.segments for x in p[field]),
                     f"{where}的 belongs_to 必须是底本里的段号")
            elif field == "retranslate_doubts":
                need(isinstance(p[field], list) and bool(p[field]) and all(
                    isinstance(x, dict) and set(x) == set(RETRANSLATE_DOUBT_FIELDS)
                    and all(isinstance(v, str) for v in x.values()) for x in p[field]),
                    f"{where}的 retranslate_doubts 每条只许 {list(RETRANSLATE_DOUBT_FIELDS)}，都是字")
            else:
                need(isinstance(p[field], str), f"{where}的 {field} 必须是字")
        sid = u.unit_id if "source_text" in p else p["segment_id"]
        from_draft(p, sid, *(f for f in _TRANSLATE_FIELDS if f in p))
        if "source_text" in p:
            need(u.check_data.get("segment_version_id") == facts.segments[sid]["version_id"], f"{where}记的原文版本不对")
        version_key = {s.TRANSLATE: None, **dict.fromkeys(s.RETRANSLATES, "previous_version_id")}.get(sheet.kind, "translation_version_id")
        if version_key:
            need(u.check_data.get(version_key) == facts.in_use(sid, names_version), f"{where}记的译文版本不是现在用的那一版")
        for field in ("translation", "previous_translation"):
            if field in p:
                need(p[field] == facts.version(facts.in_use(sid)).content["translation"], f"{where}的 {field} 和所记的版本不一样")

    review = sheet.kind in s.ALL_REVIEWS
    names = {"segments"} if review else {"prev_context", "next_context"}
    more = set(sheet.materials) - names - set(naming)
    need(names | set(naming) <= set(sheet.materials) and more <= _MORE_MATERIALS.get(sheet.kind, set()),
         f"给的材料不是 {sorted(names | set(naming))}")
    need(not naming or (e_names.same_names(sheet.materials["glossary"], {"names": naming["glossary"]})
                        and sheet.materials["style"] == naming["style"]), "给的译名表不是确认过的那一张")
    seen: list[str] = []
    for field, items in ((k, v) for k, v in sheet.materials.items() if k in names):
        need(isinstance(items, list), f"{field} 必须是列表")
        for item in items:
            need(isinstance(item, dict) and set(item) == set(SEGMENT_MATERIAL_FIELDS[field])
                 and all(isinstance(v, str) for v in item.values()),
                 f"{field} 每项只许 {list(SEGMENT_MATERIAL_FIELDS[field])}，都是字")
            sid = item["segment_id"]
            from_draft(item, sid, "source_text")
            if review:
                now = facts.in_use(sid, names_version)
                need(now is not None and item["translation"] == facts.version(now).content["translation"],
                     f"{field} 里段 {sid} 的译文不是现在用的那一版")
            seen.append(sid)
    need(len(set(seen)) == len(seen), "材料里有重复的段")
    for f in sheet.materials.get("figure_context", []):
        need(f["unit_id"] in ids and facts.segments[f["unit_id"]]["role"] == "图", f"给了前后文的 {f['unit_id']} 不是本批的图说")
        for m in (*f["prev"], *f["next"]):
            from_draft(m, m["segment_id"], "source_text")
    if review:
        need(set(seen) == {u.payload["segment_id"] for u in sheet.units}, "给出的段和疑问所在的段对不上")
    else:
        need(not set(seen) & set(ids), "本批的段又当了前后文")
    if review:
        if opened is not None:
            facts.check_review(opened)
        else:
            _check_doubts(facts, sheet, need)
        _check_numbers(facts, sheet, need)
    elif sheet.kind in s.RETRANSLATES:
        _check_asked(facts, sheet, need)


def _doubt_fields(payload: dict[str, Any]) -> tuple[str, str, str]:
    return payload["segment_id"], payload.get("quote", ""), payload["issue"]


def _check_doubts(facts: s.Facts, sheet: Sheet, need: Any) -> None:
    """复看单：问的正是同一批校对单（补查单、通读单）交来的那几条，或者改名找出来的那几处，一条不多、一条不少，
    原话一字不改。"""
    source = s.REVIEWS_OF.get(sheet.kind, "改名")
    groups = list(dict.fromkeys(s.group_of(u.check_data, sheet.key) for u in sheet.units))
    found = [_asked_in(ask, g, groups) for g in groups for group in facts.asks(sheet.kind, g) for ask in group]
    need(bool(found) and all(facts.asks(sheet.kind, g) for g in groups), "找不到疑问出自哪张校对单")
    need(sheet.materials.get("groups", []) == s.listed_groups([u.to_dict() for u in sheet.units], sheet.key), "写的各组疑问和问的对不上")
    need([_which(u.check_data) for u in sheet.units] == [_which(ask["check"]) for ask in found],
         f"送的疑问和{source}交来的不一样：应当是 {[_which(ask['check']) for ask in found]}，"
         f"现在是 {[_which(u.check_data) for u in sheet.units]}")
    for u, ask in zip(sheet.units, found):
        need(_doubt_fields(u.payload) == _doubt_fields(ask["payload"]), f"疑问 {u.unit_id} 的段号或原话和{source}交来的不一样")
        need(u.check_data == ask["check"], f"疑问 {u.unit_id} 所看的译文不是送校的那一版")


def _asked_in(ask: dict[str, Any], group: str, groups: list[str]) -> dict[str, Any]:
    """合送的单子，每条疑问在依据里另写明归哪一组；没有合送的照旧，不添字。"""
    return ask if len(groups) == 1 else {**ask, "check": {**ask["check"], "group": group}}


def _check_numbers(facts: s.Facts, sheet: Sheet, need: Any) -> None:
    """疑问号没有人用过，接着往下编。"""
    others = {q for kind in s.ALL_REVIEWS for o in facts.of(kind)
              if (o.kind, o.key) != (sheet.kind, sheet.key) for q in o.unit_ids}
    first_free = d.next_doubt_number(facts.store)  # 读页用到它前面一个为止
    for u in sheet.units:
        number = u.unit_id[1:]
        need(u.unit_id[0] == "Q" and number.isdecimal() and int(number) >= first_free and u.unit_id not in others,
             f"疑问号 {u.unit_id} 已经用过，或者不是接着往下编的")


def _which(check: dict[str, Any]) -> Any:
    """一条疑问在来处的记认：第几条疑问，或者改名找出来的哪一处。"""
    return check.get("finding_id") or check.get("place")


def _check_asked(facts: s.Facts, sheet: Sheet, need: Any) -> None:
    """重译单：引的正是要求重译这一段的那几条结论，疑问号和原话都出自它们。"""
    need(len(sheet.units) == 1 and sheet.units[0].unit_id == sheet.key, "整段重译一段一张单")
    (unit,) = sheet.units
    review = facts.review_of(s.REVIEW_BEFORE[sheet.kind], sheet.key)
    need(review is not None, "找不到要求重译的复看单")
    asking = [p for p in facts.rulings(review) if p.segment_id == sheet.key and p.ruling.action == e_apply.RETRANSLATE]
    need(sorted(p.decision_version_id for p in asking) == unit.check_data.get("retranslate_decision_version_ids"),
         "引的结论不是要求重译这一段的那几条")
    raised = {u["unit_id"]: u["payload"] for u in review.units}
    wanted = sorted((q, *_doubt_fields(raised[q])[1:]) for p in asking for q in p.doubt_ids)
    given = sorted((x["doubt_id"], x["quote"], x["issue"]) for x in unit.payload["retranslate_doubts"])
    need(given == wanted, "疑问号或原话和所引的复看结论对不上")


def _doubt_start(facts: s.Facts) -> int:
    """下一个疑问号：接着读页用过的和已经派出的译文复看单往下编。"""
    used = [q for kind in s.ALL_REVIEWS for o in facts.of(kind) for q in o.unit_ids]
    return max(d.next_doubt_number(facts.store), d.next_number(used, "Q"))


def _groups(sheet: Sheet) -> list[str]:
    """这张单办的是该派的哪几个号：复看可以两组一张，别的都是自己一个。"""
    return list(dict.fromkeys(s.group_of(u.check_data, sheet.key) for u in sheet.units))


def _check_round(facts: s.Facts, step: s.Step, sheets: list[Sheet]) -> None:
    """一轮拟好的单合起来核：该派的一张不少，疑问号正是按规则该发的那几个。"""
    if step.keys and [(x.kind, g) for x in sheets for g in _groups(x)] != [(step.kind, k) for k in step.keys]:
        raise MaterialError(f"{step.kind}这一轮拟出的单和应当派的对不上")
    if step.kind in s.ALL_REVIEWS:
        start = _doubt_start(facts)
        # 号按校对交回的次序发。同处的几条排到一起，原号不动。
        numbered = [u for x in sheets for g in _groups(x) for u in sorted(
            (u for u in x.units if s.group_of(u.check_data, x.key) == g), key=lambda u: u.check_data.get("finding_id", 0))]
        for i, q in enumerate(u.unit_id for u in numbered):
            if q != f"Q{start + i}":
                raise MaterialError(f"疑问号 {q} 不对，这一条应当是 Q{start + i}")


# --- 重开时，先核已经开出的 ---


def _check_waiting(facts: s.Facts) -> None:
    """已经开出、还没有交代的单，运行器会接着发。发以前照开单时的办法再核一遍，核的是真正要发的那几份。"""
    for order in facts.orders.values():
        if order.settled:
            continue
        opened = {u["unit_id"]: u for u in order.units}
        for units in order.to_send:
            ids = [u["unit_id"] for u in units]
            if len(set(ids)) != len(ids) or any(opened.get(u["unit_id"]) != u for u in units):
                raise s.FactsBroken(f"派工单 {order.order_id} 还没办成的那几个单位，和开单时的不一样，不能接着发")
        try:
            check_materials(facts, Sheet(order.kind, order.key, [WorkUnit.from_dict(u) for u in order.units], order.materials),
                            order)
        except MaterialError as exc:
            raise s.FactsBroken(f"已经开出的单子材料不对，不能接着发：{exc}") from exc


def _kept_settings(facts: s.Facts, config: Any) -> Any:
    """本版中断后照首张译单的记录续排，不遍历页数猜分法。"""
    for order in facts.of(s.TRANSLATE):
        saved = facts.store.get_adopted_artifact(order.order_id, artifact_kind="translation_context")
        if saved is None or saved.content["order_id"] != order.order_id:
            raise s.FactsBroken("已派译单缺少分批依据，不能继续派单")
        return replace(config, **{k: saved.content[k] for k in ("batch_size", "context_segments")})
    return config


# --- 拟单 ---


def _merge_sheet(facts: s.Facts, key: str, naming: dict[str, Any]) -> Sheet:
    """这一轮报来的新名字合成一张；给它看的是已经定下的那张表。"""
    units = [WorkUnit(u["unit_id"], dict(u["payload"]), check_data=dict(u.get("check_data", {}))) for u in facts.reported]
    return Sheet(s.MERGE, key, units, {"glossary": naming["glossary"]})


def _read_sheet(facts: s.Facts, key: str, segment_ids: list[str], parts: int, around: list[list[str]] | None = None) -> Sheet:
    """一份通读：照成品次序的译文和原注，不给原文、书情、译名表；说明这是第几份、看得到哪里。

    around：一章拆成几份的，紧挨在前面、后面、只给看的那一段（各是一串段号，可以是空的）；整章整章的没有。
    """
    versions = {sid: facts.in_use(sid) for sid in segment_ids}
    text = {sid: facts.version(v).content["translation"] for sid, v in versions.items() if v is not None}
    number, order = int(key[1:]), list(facts.segments)
    at = [order.index(sid) for sid in segment_ids if facts.segments[sid]["role"] != "原注"] or [0]
    lost = sum(1 for sid in order[min(at):max(at) + 1] if sid in facts.dead and sid not in facts.aside)
    note = "这是全书的译稿，只有这一份，从头到尾都在这里。" if parts == 1 else (
        f"全书译稿照章分成 {parts} 份同时读，这是第 {number} 份，只有这一份里的几章。"
        + ("前面的" if number > 1 else "") + ("和" if 1 < number < parts else "") + ("后面的" if number < parts else "")
        + "没有给你；别处可能交代过的，不要只因为这里没讲就说它不对，拿不准可以先查一次。")
    if around is not None:
        shown = " 和 ".join(f"{name}（{where}一段）" for name, where, ids in (
            ("before_segments", "前", around[0]), ("after_segments", "后", around[1])) if ids)
        note += "这一章太长，照完整的段又拆开了，这一份只有其中一截，不是整章，更不是全书。" + (
            f"{shown}只给你看接不接得上，不归你提；从你这一份里起头、牵到外面的问题，照你这一份里起头的那一段提。" if shown
            else "紧挨着的前后两段太长，没有给你。")
    if lost:
        note += f"中间有 {lost} 段没有译成，成品里放的是原文，这里空着，接不上的不用提。"

    def rows(ids: list[str]) -> list[dict[str, str]]:
        return [{"segment_id": sid, "role": facts.segments[sid]["role"],
                 "translation": facts.version(facts.in_use(sid)).content["translation"]} for sid in ids]

    return Sheet(s.READ, key, [WorkUnit(key, {}, check_data={"versions": versions, "parts": parts, **({"beside": around} if around is not None else {})})], {
        **({"before_segments": rows(around[0]), "after_segments": rows(around[1])} if around is not None else {}),
        "part_note": note, "notes_wanted": facts.late["AI 注"], **({"chapters": _outline(facts)} if parts > 1 else {}),
        "reading_segments": [{"segment_id": sid, "role": facts.segments[sid]["role"], "translation": text.get(sid, "")}
                             for sid in segment_ids]})


def _basis_keys(sheet: Sheet) -> list[tuple[str, str]]:
    """这张单依据的是什么：封存的底本、译名表，和真给它看了的那几段的原文、译文。不抄全书清单，大书才办得动。"""
    shown = {u.unit_id for u in sheet.units} | {u.payload["segment_id"] for u in sheet.units if "segment_id" in u.payload}
    shown |= {m["segment_id"] for k in ("prev_context", "next_context", "segments", "reading_segments", "before_segments", "after_segments") for m in sheet.materials.get(k, [])}
    shown |= {m["segment_id"] for f in sheet.materials.get("figure_context", []) for m in (*f["prev"], *f["next"])}
    return [("translation_basis", d.BOOK_ID), ("name_table", d.BOOK_ID),
            *((kind, sid) for sid in sorted(shown) for kind in ("segment", "translation"))]


def _outline(facts: s.Facts) -> list[dict[str, str]]:
    """全书各章从哪一段到哪一段、中文题名；分了份的才给，好说要查哪里。"""
    out = []
    for c in s.chapters(facts.store, facts.snapshot):
        if ids := [sid for sid in c["segment_ids"] if sid not in facts.aside]:
            out.append({"lead": ids[0], "last": ids[-1], "title": c["title"]})
    return out


def _look_up(facts: s.Facts, order: s.Order, most: int) -> dict[str, Any]:
    """在这本书别的份里查一次：给的是通读准读的那些段，此刻用着的译文；自己这一份里的不重给。"""
    texts = {sid: facts.version(facts.in_use(sid)).content["translation"] for sid in facts.in_order(facts.readable())}
    return find.lookup_for_model("read_through", "译文", texts, order.asked, most=most, own=set(facts.sent_versions(order)))


class _Rounds:
    """照这一刻的事实，拟出下一轮的单。"""

    def __init__(self, store: Any, dispatcher: Any, snapshot: dict[str, Any], facts: s.Facts) -> None:
        self.store = store
        self.dispatcher = dispatcher
        self.snapshot = snapshot
        self.facts = facts
        self.config = _kept_settings(facts, dispatcher.config)
        self._breaks = s.batch_rules(store, snapshot)["breaks"]
        self._names: dict[str, Any] = {}  # 工序 → 省着写的译名表

    def dispatch(self, step: s.Step) -> None:
        """整轮先拟好、核好，再一张一张开。"""
        sheets = self.sheets(step)
        for sheet in sheets:
            check_materials(self.facts, sheet)
        _check_round(self.facts, step, sheets)
        for sheet in sheets:
            order_id = s.order_id(sheet.kind, sheet.key)
            if sheet.kind in (s.TRANSLATE, *s.RETRANSLATES):
                self._save_context(order_id, sheet.materials)
            if sheet.kind == s.TRANSLATE and tryout.take(self.store, self.dispatcher, order_id, s.ROUNDS[sheet.kind], sheet.units, sheet.materials, _basis_keys(sheet)):
                continue  # 和看试读时试译的那一份逐项全等：收作待校稿，不再发
            self.dispatcher.create_work_order(
                order_id=order_id, round_no=s.ROUNDS[sheet.kind], process_name=s.PROCESSES[sheet.kind],
                units=sheet.units, max_cost_micros=MAX_COST_MICROS, step_materials={"step1": sheet.materials},
                basis_original_ids=[], basis_artifact_keys=_basis_keys(sheet),
            )

    def sheets(self, step: s.Step) -> list[Sheet]:
        if step.kind == s.TRANSLATE:
            return [self._translate(b) for b in self._batches_to_send()]
        if step.kind in s.RETRANSLATES:
            return [self._retranslate(step.kind, sid) for sid in step.keys]
        if step.kind in s.ALL_REVIEWS:
            return self._reviews(step)
        if step.kind == s.MERGE:
            return [_merge_sheet(self.facts, key, self.facts.naming) for key in step.keys]
        if step.kind == s.READ:
            return self._readings()
        return [self._check(step.kind, lead) for lead in step.keys]

    def _batches_to_send(self) -> list[Batch]:
        """按本书已记的设置续排，已办的段不再派。"""
        rules = s.batch_rules(self.store, self.snapshot)
        done = {sid for order in self.facts.of(s.TRANSLATE) for sid in order.unit_ids}
        return plan_batches(self.snapshot, self.config, **{**rules, "leave_out": rules["leave_out"] | done}, fits=self._batch_fits)

    def _batch_fits(self, batch: Batch) -> bool:
        """这一批装不装得下：翻译照实料算，后面校对的那一张还没有译文，拿原文的长短顶着算。"""
        sheet = self._translate(batch)
        check = [WorkUnit(u.unit_id, {**{k: v for k, v in u.payload.items() if k != "belongs_to"}, "translation": u.payload["source_text"]})
                 for u in sheet.units]
        return self._fits(sheet) and self._fits(replace(sheet, kind=s.COPYEDIT, units=check))

    def _fits(self, sheet: Sheet) -> bool:
        """和发前那道闸同一套算法，照真发出去的写法算。"""
        process, units, given = s.PROCESSES[sheet.kind], [u.to_wire_dict() for u in sheet.units], sheet.materials
        if "glossary" in given:  # 全书的表每张单都一样，一轮只拼一次
            if process not in self._names:
                self._names[process] = deepseek.names_on_wire(process, given["glossary"])
            given = {**given, "glossary": self._names[process]}
        return pricing.capacity_problem(self.store, process, units, given) is None

    def _readings(self) -> list[Sheet]:
        """通读分几份：短书一份读完，长书照章分。派到一半、再开时分法变了的，派过的照旧算，没读到的另行分份，份号接着编。"""
        facts, sent = self.facts, [list(self.facts.sent_versions(o)) for o in self.facts.of(s.READ)]
        whole = list(facts.checking[s.READ])
        self._chapter_at = set(s.chapter_starts(self.store, self.snapshot)) | set(whole[:1])
        parts = self._parts(whole)
        if parts[:len(sent)] != sent:
            done = {sid for part in sent for sid in part}
            parts = [*sent, *self._parts([sid for sid in whole if sid not in done])]
        return [self._reading(s.part_id(n), part, len(parts)) for n, part in enumerate(parts, start=1) if n > len(sent)]

    def _parts(self, segment_ids: list[str]) -> list[list[str]]:
        chapters: list[list[str]] = [[]]
        for sid in segment_ids:
            if sid in self._chapter_at:
                chapters.append([])
            chapters[-1].append(sid)
        count = 1 if len(segment_ids) == len(self.facts.checking[s.READ]) else 2
        return plan_reading(
            chapters, {sid: len(self._translation(sid)) for sid in segment_ids}, self.config.read_through_chars, glued=self._notes(segment_ids),
            fits=lambda part: self._fits(self._reading(s.part_id(1), part, count if len(part) == len(segment_ids) else 2)))

    def _notes(self, segment_ids: Any) -> list[str]:
        """跟着所注的那一段走、不许从它前面断开的原注。"""
        return [sid for sid in segment_ids if self.facts.segments[sid]["role"] == "原注"]

    def _reading(self, key: str, part: list[str], parts: int) -> Sheet:
        """一章拆开的那几份，前后各带紧挨着的一段；那一段自己就太长、带上装不下的，少带哪一头照实说。"""
        whole = list(self.facts.checking[s.READ])
        ends = whole.index(part[-1]) + 1
        if part[0] in self._chapter_at and (ends == len(whole) or whole[ends] in self._chapter_at):
            return _read_sheet(self.facts, key, part, parts)
        before, after = beside(part, whole, self._notes(whole))
        for around in ([before, after], [before, []], [[], after]):
            if self._fits(sheet := _read_sheet(self.facts, key, part, parts, around)):
                return sheet
        return _read_sheet(self.facts, key, part, parts, [[], []])

    def _sources(self, segment_ids: Any) -> list[dict[str, str]]:
        return [{"segment_id": sid, "source_text": self.facts.segments[sid]["text"]} for sid in segment_ids]

    def _payload(self, sid: str, *fields: str) -> dict[str, Any]:
        seg = self.facts.segments[sid]
        every = {"source_text": seg["text"], "role": seg["role"], "note_no": seg["note_no"],
                 "belongs_to": list(seg["belongs_to"])}
        return {f: every[f] for f in fields}

    def _translation(self, sid: str) -> str:
        return self.facts.version(self.facts.in_use(sid)).content["translation"]

    def _translate(self, batch: Batch) -> Sheet:
        units = [WorkUnit(sid, self._payload(sid, *_TRANSLATE_FIELDS),
                          check_data={"segment_version_id": self.facts.segments[sid]["version_id"]})
                 for sid in batch.segment_ids]
        return Sheet(s.TRANSLATE, batch.lead_id, units, {
            "prev_context": self._sources(batch.prev_context_ids), "next_context": self._sources(batch.next_context_ids),
            **({"figure_context": [{"unit_id": r.segment_id, "prev": self._sources(r.prev_context_ids), "next": self._sources(r.next_context_ids)}
                                   for r in batch.riders]} if batch.riders else {}),
            **self.facts.naming})

    def _check(self, kind: str, lead: str) -> Sheet:
        """校对、补查：同一批里译成的（补查是重译成功的）各段，前后文照翻译那一批。"""
        facts = self.facts
        texts = facts.checking[kind]
        units = [
            WorkUnit(sid, {**self._payload(sid, "source_text", "role", "note_no"), "translation": self._translation(sid)},
                     check_data={"segment_version_id": facts.segments[sid]["version_id"],
                                 "translation_version_id": texts[sid]})
            for sid in facts.in_order(sid for sid in texts if facts.lead_of[sid] == lead)
        ]
        for u in units:
            if u.payload["role"] == "表" and (said := table_problems(u.payload["source_text"], u.payload["translation"])):
                u.payload["table_check"] = said
        around, ids = facts.order(s.TRANSLATE, lead).materials, {u.unit_id for u in units}
        figures = [f for f in around.get("figure_context", []) if f["unit_id"] in ids]
        return Sheet(kind, lead, units, {
            **facts.naming, **{k: self._sources(m["segment_id"] for m in around[k]) for k in ("prev_context", "next_context")},
            **({"figure_context": figures} if figures else {}),
            # 译名只在头一次校对时收异议，改的话搭着重译以后那一次归并办；照旧报价办的书没有归并这一步
            **({"name_doubts_wanted": True} if kind == s.COPYEDIT and facts.late is not None else {})})

    def _reviews(self, step: s.Step) -> list[Sheet]:
        """一批的疑问是一组；同一章里挨着的两组合一张，装不下的照旧各一张。疑问号接着读页和已经派出的往下编。

        同一轮新拟的单子，词表、型号、看得见的都是同一份，所以只再核章界和装不装得下。章界没有依据的书不合。
        """
        facts = self.facts
        number, asked = _doubt_start(facts), {}
        for key in step.keys:
            asks = [ask for group in facts.asks(step.kind, key) for ask in group]
            by_turn = sorted(range(len(asks)), key=lambda i: asks[i]["check"].get("finding_id", 0))
            numbers = {i: f"Q{n}" for n, i in enumerate(by_turn, start=number)}
            number += len(asks)
            asked[key] = [(numbers[i], ask) for i, ask in enumerate(asks)]

        def sheet(keys: list[str]) -> Sheet:
            units = [WorkUnit(q, ask["payload"], check_data=_asked_in(ask, key, keys)["check"]) for key in keys for q, ask in asked[key]]
            shown = facts.in_order({u.payload["segment_id"] for u in units})
            listed = s.listed_groups([u.to_dict() for u in units], keys[0])
            return Sheet(step.kind, keys[0], units, {
                "segments": [{**m, "translation": self._translation(m["segment_id"])} for m in self._sources(shown)],
                **({"groups": listed} if listed else {}), **facts.naming})

        if not s.chapters_known(self.store):
            return [sheet([key]) for key in step.keys]
        at = {sid: i for i, sid in enumerate(facts.segments)}
        part = {f["finding_id"]: o.key for o in facts.of(s.READ) for f in facts.findings(o)} if step.kind == s.READ_REVIEW else {}

        def alike(key: str) -> tuple:
            """第几章的批；通读提的，还看出自哪一份：看到的范围不一样的不合。"""
            lead = at[s.batch_of(key)]
            return sum(at[sid] <= lead for sid in self._breaks), {part[ask["check"]["finding_id"]] for _, ask in asked[key]} if part else set()

        return [sheet(keys) for keys in pair_up(list(step.keys), alike, lambda keys: self._fits(sheet(keys)))]

    def _retranslate(self, kind: str, sid: str) -> Sheet:
        facts, review = self.facts, s.REVIEW_BEFORE[kind]
        asked = [r for r in facts.round_records[review][sid] if r["status"] == e_apply.ASKED]
        wanted = {q for r in asked for q in r["doubt_ids"]}
        doubts = [{"doubt_id": u["unit_id"], "quote": u["payload"].get("quote", ""), "issue": u["payload"]["issue"]}
                  for u in facts.review_of(review, sid).units if u["unit_id"] in wanted]
        unit = WorkUnit(
            sid,
            {**self._payload(sid, *_TRANSLATE_FIELDS), "previous_translation": self._translation(sid),
             "retranslate_doubts": doubts},
            check_data={
                "segment_version_id": facts.segments[sid]["version_id"],
                "previous_version_id": asked[0]["before_version_id"],
                "retranslate_decision_version_ids": sorted(r["decision_version_id"] for r in asked),
            },
        )
        before, after = context_for_segment(self.snapshot, sid, self.config)
        return Sheet(kind, sid, [unit],
                     {"prev_context": self._sources(before), "next_context": self._sources(after), **facts.naming})

    def _save_context(self, order_id: str, materials: dict[str, Any]) -> None:
        """这张单实际用了哪些前后文，开单以前先存；没变不添新版。"""
        content = {"order_id": order_id, "batch_size": self.config.batch_size, "context_segments": self.config.context_segments,
                   "prev_segment_ids": [m["segment_id"] for m in materials["prev_context"]],
                   "next_segment_ids": [m["segment_id"] for m in materials["next_context"]]}
        rec = self.store.get_adopted_artifact(order_id, artifact_kind="translation_context")
        if rec is None or rec.content != content:
            self.store.save_program_artifact(
                artifact_kind="translation_context", artifact_id=order_id, content=content, reason="dispatch")


def settle_merge(store: Any, snapshot: dict[str, Any], key: str) -> None:
    """归并单有了交代，把新名字写进译名表，留下换版记录。已经写过的不再写。

    照此刻的表写，不照派单时的：派出去以后读者又定了同一个名字的，照读者的。
    """
    with d.writing(store) as w:
        facts = s.Facts(store, snapshot)
        step = facts.next_step()
        if (step.what, step.kind, step.keys) != ("落表", s.MERGE, (key,)):
            return
        order = facts.order(s.MERGE, key)
        table, said = facts.merged(order, facts.table_at())
        e_names.save_table(w, table, by=e_names.BY_MERGE, order_id=order.order_id, said=said, reason="name_merge")


def _skip_too_long(store: Any, dispatcher: Any, snapshot: dict[str, Any]) -> None:
    """通读只剩一段还装不下的那几份，不发，作罢，那一段照没校完记；别的份照常办。只看还没发过的单。"""
    for order in s.Facts(store, snapshot).of(s.READ):
        if order.settled or store.conn.execute(
                "SELECT 1 FROM send_attempts WHERE order_id = ? AND accounting_state != 'released'", (order.order_id,)).fetchone():
            continue
        if why := pricing.capacity_problem(store, s.PROCESSES[s.READ], [WorkUnit.from_dict(u) for u in order.units], order.materials):
            dispatcher.void_work_order(order.order_id, reason=f"{s.TOO_LONG}，没有发：{why}")


def _answer_reading(store: Any, dispatcher: Any, facts: s.Facts, order: s.Order) -> None:
    """通读说过要查的，查了给它。带上查到的以后装不下，这一份作罢、照没校完记；付过的那一步照记，不截短。"""
    found = _look_up(facts, order, dispatcher.config.lookup_segments)
    materials = {**order.materials, **found, "previous_steps": [{"step_no": 1, "payload": order.asked}]}
    why = pricing.capacity_problem(store, s.PROCESSES[s.READ], [WorkUnit.from_dict(u) for u in order.units], materials, step_no=2)
    if why is None:
        dispatcher.supply_step_materials(order.order_id, 2, found)
    else:
        dispatcher.void_work_order(order.order_id, reason=f"{s.TOO_LONG}，带上查到的译文以后没有再发：{why}")


# --- 主入口 ---


def translate_book(
    store: Any,
    dispatcher: Any,
    *,
    snapshot: dict[str, Any] | None,
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    fault_hook: Any = None,
) -> dict[str, s.SegmentState] | None:
    """从头办到每段译文落定；重开后照样调这一个。

    snapshot 是这次从读页真正取到的底本，没有就不办。全办完交回各段办到哪一步；停在半路交回 None。
    底本和封存的不一样、收下的成果取不出来，都抛错停下，不再派。
    """
    if not snapshot:
        return None
    s.check_obtained_draft(store, snapshot)
    if s.sealed_version(store) is None:
        s.compare_with_current(store, snapshot["snapshot_version_id"])
        check_draft(store, page_config)
        s.seal_draft(store, snapshot["snapshot_version_id"])
    else:
        # 封存以后、第一张还没派就断掉的，页图再从原件重核一遍
        started = store.conn.execute(f"SELECT 1 FROM work_orders WHERE {s.IN_THIS_STAGE} LIMIT 1")
        s.check_same_draft(store, page_config, recheck_pages=started.fetchone() is None)
    facts = s.Facts(store, snapshot)
    settled = facts.next_step().what == "办完"
    n_flow.drop_unsent(store, dispatcher, translated=settled)  # 停在注释导读里改过名的，旧单不能让下面的运行器发出去
    if not settled:
        _check_waiting(facts)
        _skip_too_long(store, dispatcher, snapshot)

    runner = BookRunner(dispatcher)
    max_steps = 1000 + 20 * len(snapshot["segments"])  # 一轮的步数跟着段数走
    done: set[s.Step] = set()
    while True:
        runner.run_until_idle(max_steps=max_steps)
        sealed = s.check_same_draft(store, page_config, recheck_pages=False)
        facts = s.Facts(store, sealed)
        step = facts.next_step()
        if step.what == "办完":
            return s.segment_states(store, sealed)
        if step.what == "等":
            asking = [o for o in facts.of(s.READ) if not o.settled and o.asked is not None]
            if not asking or store.get_book_meta()["run_state"] != "running":
                return None
            for order in asking:
                _answer_reading(store, dispatcher, facts, order)
            continue
        if step in done:  # 派过、落过的这一轮又要从头办，说明没有进展，再转也没有用
            raise s.FactsBroken(f"停在{step.kind}这一轮：{step.what}过以后没有任何进展（{'、'.join(step.keys) or '全部'}）")
        done.add(step)
        if step.what == "落笔":
            e_apply.apply_round(store, dispatcher, sealed, step.kind, fault_hook=fault_hook)
            continue
        if step.what == "落表":
            settle_merge(store, sealed, *step.keys)
            continue
        point = {s.COPYEDIT: "e_translated", s.RECHECK: "e_retranslated", s.RENAME: "e_names_settled", s.READ: "e_proofread",
                 s.READ_RECHECK: "e_reread"}.get(step.kind)
        if point and fault_hook is not None and not facts.of(step.kind):
            fault_hook(point)
        _Rounds(store, dispatcher, sealed, facts).dispatch(step)
        if step.kind == s.READ:
            _skip_too_long(store, dispatcher, sealed)
