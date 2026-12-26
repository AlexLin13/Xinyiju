"""翻译的落笔：把复看的结论写进译文。

译文复看这一轮的单全有了交代，才把结论照办到译文上。位置都照复看时看的那一版算，各段的新版和
全部落笔记录在一个事务里存成。落不上的逐条写明原因，别的照落。

算“这一段改成什么、哪条落得上”的是纯函数，不碰书库；程序只数记号、比位置，不看译文意思。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from . import d_draft as d
from . import e_names
from .e_store import save_revised_translation
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, check_translation_markers
from .storage import TERMINAL_ORDER_STATUSES

EDIT, KEEP, UNSURE, RETRANSLATE, NO_DECISION = "改字", "维持", "仍拿不准", "整段重译", ""

APPLIED = "已落"
FAILED = "没落上"
SUPERSEDED = "随重译作废"
KEPT = "维持"
STILL_UNSURE = "仍拿不准"
ASKED = "要求重译"
ASKED_AGAIN = "复看仍要求重译"
MISSING = "没收到结论"
OUTDATED = "已失效"  # 问的题名后来被读者改了、定了：留下记录，不落笔，也不算没校完

# 落笔记录里 action、status 允许的组合只在这里写。值：有没有这一轮的新版
RECORD_RULES: dict[tuple[str, str], bool] = {
    (EDIT, APPLIED): True,
    (EDIT, FAILED): False,
    (EDIT, SUPERSEDED): False,
    (KEEP, KEPT): False,
    (UNSURE, STILL_UNSURE): False,
    (RETRANSLATE, ASKED): False,
    (RETRANSLATE, ASKED_AGAIN): False,
    (NO_DECISION, MISSING): False,
    (RETRANSLATE, FAILED): False,  # 只许改一处的那几种，要求整段重译的不照办
    **{(action, OUTDATED): False for action in (EDIT, KEEP, UNSURE, RETRANSLATE, NO_DECISION)},
}
# 照旧用译文、但要记“没校完”的几种
UNFINISHED_STATUSES = (FAILED, STILL_UNSURE, MISSING)

_OTHER_SEGMENT = "结论指的段不是疑问所在的那一段"
_STALE = "复看时看的那一稿已经不是现在用的译文"
_NOT_FOUND = "引文在译文里找不到"
_TWICE = "引文在译文里不止出现一次"
_CUTS_MARKER = "引文切断了一个注号或缺口记号"
_OVERLAP = "和另一条改法不同的结论动到了同一处"
_MARKERS = "改完以后注号或缺口和原文对不上"
_TOGETHER = "几处合起来改完，注号或缺口和原文对不上"
_EMPTY = "几处合起来改完，这一段就空了"
_OTHER_PLACE = "改的不是问的那一处"
_READER_TITLE = "这个题名后来由读者定了"


class RecordError(ValueError):
    """落笔记录的写法不在允许的组合里。"""


def check_record(content: dict[str, Any]) -> None:
    """写以前和读的时候都照这一处核。"""
    rule = RECORD_RULES.get((content["action"], content["status"]))
    if rule is None:
        raise RecordError(f"落笔记录 {content['apply_id']} 的写法不认得：{content['action']!r}／{content['status']!r}")
    if (content["after_version_id"] is not None) != rule:
        raise RecordError(f"落笔记录 {content['apply_id']} 记着{content['status']}，新版译文却{'没写' if rule else '写了'}")
    if content["status"] not in (APPLIED, KEPT) and not content["reason"].strip():
        raise RecordError(f"落笔记录 {content['apply_id']} 记着{content['status']}，没有写原因")


# --- 纯计算 ---


@dataclass(frozen=True)
class Change:
    """把译文 [start, end) 换成 replacement。"""

    start: int
    end: int
    replacement: str


@dataclass(frozen=True)
class Ruling:
    """一条结论在一段上的那一份。target 是结论自己指的段，维持和仍拿不准没有。"""

    key: str
    action: str
    target: str = ""
    quote: str = ""
    replacement: str = ""


@dataclass(frozen=True)
class Limits:
    """一条结论最多能做什么。"""

    final: bool = False                  # 再复看：再要求重译也不发了
    no_retranslation: str = ""           # 这一种不许整段重译，写明为什么
    places: tuple[tuple[Any, ...], ...] = ()  # 只许改这几处：（问的那一句，旧字起，旧字止[, 新译法元组]）；空的不限

    def allows(self, translation: str, ruling: Ruling) -> bool:
        return not self.places or e_names.on_place(translation, ruling.quote, ruling.replacement, self.places)

    def change(self, span: tuple[int, int], ruling: Ruling) -> Change:
        """落到译文上的改动。改名几处挨得近、引文相叠的，只看真正动到的字，不算撞车。"""
        if not self.places:
            return Change(*span, ruling.replacement)
        head, tail = e_names.touched(ruling.quote, ruling.replacement)
        kept = len(ruling.quote) - tail
        return Change(span[0] + head, span[0] + tail, ruling.replacement[head:len(ruling.replacement) - kept])


@dataclass(frozen=True)
class Settled:
    text: str | None                       # 这一段的新译文；没有一条落上就是 None
    outcomes: dict[str, tuple[str, str]]   # 结论 → （status，原因）


def locate(translation: str, quote: str) -> tuple[tuple[int, int] | None, str]:
    """引文正好出现一次、也没有切断记号时的范围；否则交回原因。"""
    span = d.quote_range(translation, quote)
    if span is None:
        return None, _TWICE if quote and quote in translation else _NOT_FOUND
    for pattern in (NOTE_MARKER_RE, GAP_MARKER_RE):
        for marker in pattern.finditer(translation):
            if any(marker.start() < edge < marker.end() for edge in span):
                return None, _CUTS_MARKER
    return span, ""


def apply_changes(translation: str, changes: Iterable[Change]) -> str:
    """几处互不重叠的改动照原来的位置一起改；一样的只改一次。"""
    for c in sorted(set(changes), key=lambda c: c.start, reverse=True):
        translation = translation[:c.start] + c.replacement + translation[c.end:]
    return translation


def revise(source_text: str, translation: str, edits: list[Ruling], limits: dict[str, Limits]) -> Settled:
    """几条改字一起落到一段译文上。"""
    failed: dict[str, str] = {}
    changes: dict[str, Change] = {}
    for e in edits:
        span, why = locate(translation, e.quote)
        if span is None:
            failed[e.key] = why
        else:
            changes[e.key] = limits[e.key].change(span, e)

    def drop(keys: Iterable[str], why: str) -> None:
        for key in list(keys):
            failed[key] = why
            del changes[key]

    drop([k for k, a in changes.items()
          if any(a != b and a.start < b.end and b.start < a.end for b in changes.values())], _OVERLAP)

    def markers_ok(some: Iterable[Change]) -> bool:
        return check_translation_markers(source_text, apply_changes(translation, some)).ok

    if not markers_ok(changes.values()):
        drop([k for k, c in changes.items() if not markers_ok([c])], _MARKERS)
        if not markers_ok(changes.values()):
            drop(changes, _TOGETHER)
    text = apply_changes(translation, changes.values())
    if changes and not text.strip():
        drop(changes, _EMPTY)
    return Settled(
        text if changes else None,
        {e.key: (FAILED, failed[e.key]) if e.key in failed else (APPLIED, "") for e in edits},
    )


def settle_segment(
    segment_id: str, source_text: str, translation: str, rulings: list[Ruling], *, final: bool, stale: bool = False,
    limits: dict[str, Limits] | None = None,
) -> Settled:
    """一段在一轮复看里的全部结论怎样办。final：这是第二次复看，再要求重译也不发了。limits：结论 → 另有的限制。"""
    outcomes: dict[str, tuple[str, str]] = {}
    of = {r.key: (limits or {}).get(r.key, Limits(final=final)) for r in rulings}
    retranslate = any(r.action == RETRANSLATE and not of[r.key].no_retranslation for r in rulings)
    edits: list[Ruling] = []
    for r in rulings:
        if r.action == RETRANSLATE and of[r.key].no_retranslation:
            outcomes[r.key] = (FAILED, of[r.key].no_retranslation)
        elif r.action == RETRANSLATE:
            outcomes[r.key] = (ASKED_AGAIN, "复看仍要求重译") if of[r.key].final else (ASKED, "复看要求整段重译")
        elif r.action == KEEP:
            outcomes[r.key] = (KEPT, "")
        elif r.action == UNSURE:
            outcomes[r.key] = (STILL_UNSURE, "复看仍拿不准")
        elif r.action == NO_DECISION:
            outcomes[r.key] = (MISSING, "译文复看没有交回这一条的结论")
        elif retranslate:
            outcomes[r.key] = (SUPERSEDED, "同一段要整段重译，这一处不单改")
        elif r.target != segment_id:
            outcomes[r.key] = (FAILED, _OTHER_SEGMENT)
        elif stale:
            outcomes[r.key] = (FAILED, _STALE)
        elif not of[r.key].allows(translation, r):
            outcomes[r.key] = (FAILED, _OTHER_PLACE)
        else:
            edits.append(r)
    done = revise(source_text, translation, edits, of)
    return Settled(done.text, {**outcomes, **done.outcomes})


# --- 读记录 ---


def all_records(store: Any) -> dict[str, list[dict[str, Any]]]:
    """复看单号 → 它的落笔记录，照存下的先后。"""
    out: dict[str, list[dict[str, Any]]] = {}
    found = store.list_adopted_artifacts(artifact_kind="translation_apply").values()
    for rec in sorted(found, key=lambda r: r.version_id):
        check_record(rec.content)
        out.setdefault(rec.content["review_order_id"], []).append(rec.content)
    return out


def records_of(store: Any, review_order_id: str) -> list[dict[str, Any]]:
    """这张复看单的落笔记录；还没落笔就是空的。"""
    return all_records(store).get(review_order_id, [])


# --- 落一轮 ---


def apply_round(
    store: Any, dispatcher: Any, snapshot: dict[str, Any], which: int | str, *, fault_hook: Any = None
) -> None:
    """落一轮复看的笔。which 是 1、2（校对以后头一次、第二次复看），或者哪一种复看。没有复看单、或者已经落过，就什么也不做。"""
    from .e_state import REVIEW_KINDS, REVIEWS_OF, Facts, NotSettled  # e_state 也要用本模块核记录，放在里面免得互相导入

    kind = REVIEW_KINDS.get(which, which)
    facts = Facts(store, snapshot)
    step = facts.next_step() if kind not in REVIEW_KINDS.values() else None  # 改名、通读的疑问要重放到这一步才认得齐
    orders = facts.of(kind)
    if step is not None:
        if (step.what, step.kind) != ("落笔", kind):
            return
        orders = [o for o in orders if kind in REVIEWS_OF or o.key.partition("_")[0] in step.keys]
    if not orders or any(facts.records.get(o.order_id) for o in orders):
        return
    waiting = [o.order_id for o in orders if o.status not in TERMINAL_ORDER_STATUSES]
    if waiting:
        raise NotSettled(f"复看单还没有交代，不能落笔：{waiting}")
    for order in orders:
        facts.check_review(order)
    if fault_hook is not None:
        fault_hook("e_before_apply")

    with d.writing(store) as w:
        records, titles = [], []
        for order in orders:
            records += _settle_order(w, facts, order, titles)
        if titles:  # 题名的译文和译名表里那一条一起改
            texts = {t["segment_id"]: store.get_artifact_by_version_id(t["after_version_id"]).content["translation"] for t in titles}
            table = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table").content
            e_names.save_table(w, e_names.title_with(table, texts), by=e_names.BY_REVIEW, titles=titles, reason="apply_review")
        for i, record in enumerate(records):
            check_record(record)
            w.save("translation_apply", record["apply_id"], record, "apply_review")
            if i == 0 and fault_hook is not None:
                fault_hook("e_apply_mid")


def _settle_order(w: d.Writer, facts: Any, order: Any, titles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """算一张复看单，存下各段的新版，交回要存的记录；改了题名的另记进 titles。一段只在一张复看单里。"""
    out: list[dict[str, Any]] = []
    parts = facts.rulings(order)
    limits = {p.apply_id: facts.limits(order, p) for p in parts}
    fixed = facts.fixed_titles()
    for segment_id in facts.in_order({p.segment_id for p in parts}):
        mine = [p for p in parts if p.segment_id == segment_id]
        seen = mine[0].seen_version_id
        current = w.store.get_adopted_artifact(segment_id, artifact_kind="translation")
        stale = current is None or current.version_id != seen
        if segment_id in facts.title_versions and (stale or segment_id in fixed):
            settled = Settled(None, {p.ruling.key: (OUTDATED, _READER_TITLE) for p in mine})
        else:
            settled = settle_segment(
                segment_id, facts.segments[segment_id]["text"], facts.version(seen).content["translation"],
                [p.ruling for p in mine], final=False, stale=stale, limits={p.ruling.key: limits[p.apply_id] for p in mine})
        after = None
        if settled.text is not None:
            after = save_revised_translation(
                w, segment_id=segment_id, base_version_id=seen, translation=settled.text)
            if segment_id in facts.title_versions:
                titles.append({"segment_id": segment_id, "before_version_id": seen, "after_version_id": after})
        for p in mine:
            status, reason = settled.outcomes[p.ruling.key]
            out.append({
                "apply_id": p.apply_id, "segment_id": segment_id, "review_order_id": order.order_id,
                "decision_id": p.decision_id, "decision_version_id": p.decision_version_id,
                "doubt_ids": list(p.doubt_ids), "action": p.ruling.action, "status": status, "reason": reason,
                "before_version_id": seen, "after_version_id": after if status == APPLIED else None,
            })
    return out
