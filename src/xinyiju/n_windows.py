"""统筹分几张单办时的账：每道题的号、每个候选现在归哪里。纯计算，不碰书库，不判断该不该注。

候选太多、材料太长，一件装不下的，照全书次序分成几窗依次办。每一窗都看得到前面定下的全部题目和“不注”的清单（索引），
交回来的只是变动：新题、并进旧题、不注、改旧题、整题并掉、整题撤掉，和还没定下来的。

fold 把一窗的变动落到索引上，漏一个、重一个、号悬空、并成一圈，都说得出是哪一个。收件时核的、续办时重放的是同一个 fold，
所以收得下的一定重放得出来。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MOST = 256  # 一窗最多几个候选：回件正文因此至多留 2048＋200×256＝53248，给思考和改旧题让出地方。不是型号的上限

SPOT = ("segment_id", "quote", "question", "misread", "avoid", "needs", "names", "covers")  # 一道题说的事
TOPIC = ("topic_id", "candidate_ids", *SPOT)
CHANGE = ("topic_id", *SPOT, "why")
JOIN, SKIP = ("candidate_id", "topic_id"), ("candidate_id", "why")
MERGE, DROP = ("topic_id", "into", "why"), ("topic_id", "why")
OPEN = ("ids", "why")
FIELDS = ("topics", "joined", "skipped", "changed", "merged", "dropped", "unsettled", "whole_checked")
OLD_SKIP = ("candidate_id", "segment_id", "quote", "why")

_NUMBER = re.compile(r"J(\d{4,})")


def topic_id(number: int) -> str:
    return f"J{number:04d}"


@dataclass(frozen=True)
class Index:
    """办到这一窗为止的全部决定。题号只往上编，撤掉的号不再用。"""

    topics: dict[str, dict[str, Any]] = field(default_factory=dict)  # 题号 → 候选号和 SPOT 各项
    skipped: dict[str, str] = field(default_factory=dict)            # 不注的候选 → 为什么
    unsettled: list[dict[str, Any]] = field(default_factory=list)    # 上一窗说还没定的
    next_number: int = 1

    @property
    def places(self) -> dict[str, str]:
        """候选 → 归哪道题；不注的是空的。"""
        return {**{cid: tid for tid, t in self.topics.items() for cid in t["candidate_ids"]}, **dict.fromkeys(self.skipped, "")}

    def material(self, rows: dict[str, dict[str, str]]) -> dict[str, Any]:
        """发给下一窗看的样子。rows：候选号 → 当初给统筹看的那一行。"""
        return {"old_topics": [{"topic_id": tid, **t} for tid, t in self.topics.items()],
                "old_skipped": [{"candidate_id": cid, **{k: rows[cid][k] for k in ("segment_id", "quote")}, "why": why}
                                for cid, why in self.skipped.items()],
                "old_unsettled": self.unsettled, "first_new_topic": topic_id(self.next_number)}


def index_of(context: dict[str, Any]) -> Index:
    """照发出去的材料认前面的索引。"""
    return Index({t["topic_id"]: {k: v for k, v in t.items() if k != "topic_id"} for t in context.get("old_topics") or []},
                 {s["candidate_id"]: s["why"] for s in context.get("old_skipped") or []},
                 list(context.get("old_unsettled") or []), int((context.get("first_new_topic") or "J0001")[1:]))


def may_touch(count: int, index: Index) -> int:
    """这一窗至多另动几处旧的：和本窗的候选一样多为止。照这个数给回件留地方，超了的不收。"""
    return min(count, len(index.topics) + len(index.skipped))


def fold(index: Index, got: dict[str, Any], mine: list[str]) -> tuple[Index, list[str]]:
    """一窗的变动落到索引上。交回（新的索引，毛病）；有毛病的不能用新索引。got 的各行字段已经核过。"""
    bad: list[str] = []

    def repeated(ids: list[str], what: str) -> None:
        if twice := sorted({x for x in ids if ids.count(x) > 1}):
            bad.append(f"{what}：{twice}")

    was, fresh = index.places, {t["topic_id"]: t for t in got["topics"]}
    repeated([t["topic_id"] for t in got["topics"]], "新题的题号重了")
    for tid in fresh:
        found = _NUMBER.fullmatch(tid)
        if found is None or int(found.group(1)) < index.next_number:
            bad.append(f"新题的题号 {tid!r} 不对，要从 {topic_id(index.next_number)} 起往下编，用过的号不能再用")

    # 每个候选的去处
    said = [*((cid, t["topic_id"], "") for t in got["topics"] for cid in t["candidate_ids"]),
            *((j["candidate_id"], j["topic_id"], "") for j in got["joined"]), *((s["candidate_id"], "", s["why"]) for s in got["skipped"])]
    ids = [cid for cid, _, _ in said]
    repeated(ids, "这几个候选有两个去处")
    if lost := sorted(set(mine) - set(ids)):
        bad.append(f"这几个候选没有去处：{lost}")
    if strange := sorted(set(ids) - set(mine) - set(was)):
        bad.append(f"这几个候选不在这一窗里，前面也没有：{strange}")

    # 旧题怎样动
    into = {m["topic_id"]: m["into"] for m in got["merged"]}
    dropped = {x["topic_id"]: x["why"] for x in got["dropped"]}
    changed = {c["topic_id"]: c for c in got["changed"]}
    repeated([x["topic_id"] for key in ("merged", "dropped", "changed") for x in got[key]], "同一道旧题动了两回")
    if strange := sorted({*into, *dropped, *changed} - set(index.topics)):
        bad.append(f"要改、并、撤的不是前面定下的题：{strange}")
    alive = (set(index.topics) - set(into) - set(dropped)) | set(fresh)

    def ends(tid: str) -> str | None:
        """并来并去最后落在哪道题上；悬空、转圈的没有。"""
        seen = set()
        while tid in into and tid not in seen:
            seen.add(tid)
            tid = into[tid]
        return tid if tid in alive else None

    for tid in into:
        if ends(tid) is None:
            bad.append(f"题 {tid} 并进的 {into[tid]} 没有着落：不是留着的题，或者并成了一圈")
    if strange := sorted({tid for _, tid, _ in said if tid and tid not in alive}):
        bad.append(f"候选要归到的题不在了，或者没有这个号：{strange}")
    known = set(index.topics) | set(was) | set(fresh) | set(mine)
    if strange := sorted({x for o in got["unsettled"] for x in o["ids"]} - known):
        bad.append(f"unsettled 里有没见过的号：{strange}")

    touched, most = len(into) + len(dropped) + len(changed) + len(set(ids) & set(was)), may_touch(len(mine), index)
    if touched > most:
        bad.append(f"旧的动了 {touched} 处，这一窗至多动 {most} 处。只动最要紧的，动不了的写进 unsettled")
    if bad:
        return index, bad

    place, why = {}, dict(index.skipped)
    for cid, tid in was.items():  # 没单独说的，跟着原来的题走
        place[cid] = "" if tid in dropped else ends(tid) or ""
        if tid in dropped:
            why[cid] = dropped[tid]
    for cid, tid, reason in said:
        place[cid] = tid
        why[cid] = reason
    topics = {tid: dict(t) for tid, t in index.topics.items() if tid in alive}
    topics |= {tid: {k: t[k] for k in ("candidate_ids", *SPOT)} for tid, t in sorted(fresh.items(), key=lambda x: int(x[0][1:]))}
    for tid, c in changed.items():
        topics[tid] |= {k: c[k] for k in SPOT}
    members: dict[str, list[str]] = {tid: [] for tid in topics}
    for cid in sorted(place, key=lambda c: (len(c), c)):
        if place[cid]:
            members[place[cid]].append(cid)
    if empty := [tid for tid, held in members.items() if not held]:
        return index, [f"这几道题一个候选也没有了，要写明并掉或者撤掉：{empty}"]
    for tid, held in members.items():
        topics[tid]["candidate_ids"] = held
    last = max((int(tid[1:]) for tid in fresh), default=index.next_number - 1)
    return Index(topics, {cid: why[cid] for cid in sorted(place, key=lambda c: (len(c), c)) if not place[cid]},
                 [dict(o) for o in got["unsettled"]], last + 1), []


__all__ = ["Index", "MOST", "fold", "index_of", "may_touch", "topic_id"]
