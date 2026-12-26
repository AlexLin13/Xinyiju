"""读页的落笔：把复看的结论写进原文底本。

复看这一轮全有了交代，才把结论照办到底本上：位置都照复看时看的那一版算，算好了一个事务存成。
几条结论动到同一处、改法不一样的都不落；落不上的记原因，别的照落。程序不判断原文意思。

- 改字以整条引文定位、判撞车；真正动哪几个字由 SegmentBody.revise 缩范围，只缩那一次。
- 插入先换成全书里的空档（第几段前面）和固定页号，再比是不是同一条、排先后。
- 段变了，骑缝单、页面情况跟着变，同一个事务里一起存。
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from . import d_doubts as doubts_mod
from . import d_draft as d
from . import d_phase
from .models import NOTE_MARKER_RE, BlockSourceRef, assign_gap_ids, build_canonical_insert_key, resolve_insert_page_id
from .segment_body import JOIN_NEW_LINE, SegmentBody, SegmentRefused, TextSource, narrow_change

APPLIED = "落上"
FAILED = "没落上"
KEPT = "维持"
SENT_ON = "转第二次"
MISSING = "没收到结论"
STRUCTURAL = ("split", "merge")


@dataclass
class Op:
    kind: str  # edit | belongs | rejoin | split | merge | insert
    decision: Any  # 结论成果记录
    order_id: str
    group_page: str
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def segments(self) -> tuple[str, ...]:
        if self.kind == "merge":
            return (self.data["a"], self.data["b"])
        if self.kind == "insert":
            return ()
        return (self.data["segment"],)

    def same_as(self) -> str:
        if self.kind == "insert":
            keep: Any = self.data["key"]
        elif self.kind == "edit":  # 引文长短不同、实际改的一样，也是同一个改法
            keep = [self.data["segment"], self.data["change"]]
        else:
            drop = ("at", "seam") if self.kind == "merge" else ("at",)  # 指明骑缝或指明两段，说的是同一次合并
            keep = {k: v for k, v in self.data.items() if k not in drop}
        return json.dumps([self.kind, keep], ensure_ascii=False, sort_keys=True, default=str)


class _Fail(Exception):
    pass


class _AsItIs(Exception):
    """结论说的正是现在的样子，不用动。"""


def apply_cycle(store: Any, dispatcher: Any, cycle: int, *, fault_hook: Any = None) -> None:
    """落这一轮的笔。没有待落的件就什么也不做。"""
    groups = doubts_mod.waiting_groups(store, cycle)
    if not groups:
        return
    if fault_hook is not None:
        fault_hook("before_apply")
    _Applier(store, dispatcher, cycle, groups, fault_hook).run()


class _Applier:
    def __init__(self, store: Any, dispatcher: Any, cycle: int, groups: list[dict[str, Any]], fault_hook: Any) -> None:
        self.store = store
        self.dispatcher = dispatcher
        self.cycle = cycle
        self.step = d_phase.step_of(cycle)
        self.phase = d_phase.current(store)
        self.groups = groups
        self.fault_hook = fault_hook
        self.draft = d.Draft(store)
        self.before = {s: dict(c) for s, c in self.draft.segments.items()}
        self.records: dict[str, dict[str, Any]] = {}  # 结论号（没收到的用疑问号）→ 落笔记录
        self.new_gaps: list[dict[str, Any]] = []
        self.gap_number = d.next_number(d.adopted(store, "gap"), "G")
        self.segment_number = d.next_number(self.draft.segments, "U")
        self.seam_number = 0
        self.new_doubts: list[dict[str, Any]] = []
        self.recheck: set[str] = set()
        self.decision_by_doubt: dict[str, Any] = {}
        self.blocks = self._block_index()
        self.marker_counts = Counter(self._unpaired_markers())
        self.orphans = self._orphan_notes()
        self.seams = d.adopted(store, "seam")
        self.changed_seams: set[str] = set()
        self.segment_versions = {
            k: v.version_id for k, v in store.list_adopted_artifacts(artifact_kind="segment").items()
        }
        self.seen_versions: dict[str, dict[str, int]] = {}  # 复看单 → 派它时各段是第几版
        self.quote_pages = {
            c["decision_id"]: c["quote_pages"]
            for c in d.adopted(store, "apply_record").values() if c.get("quote_pages")
        }

    # --- 收结论 ---

    def _record(self, key: str, decision: Any, doubt_ids: list[str], action: str, status: str, reason: str = "") -> None:
        self.records[key] = {
            "apply_id": f"A{self.cycle}_{key}", "decision_id": decision.artifact_id if decision else "none",
            "decision_version_id": decision.version_id if decision else 0, "doubt_ids": list(doubt_ids),
            "action": action, "status": status, "reason": reason, "cycle": self.cycle,
        }

    def _collect(self) -> list[Op]:
        ops: list[Op] = []
        for group in self.groups:
            page = group["assigned_page_id"]
            first_id = doubts_mod.review_order_id(self.cycle, False, page)
            second_id = doubts_mod.review_order_id(self.cycle, True, page)
            first = doubts_mod.decisions_of(self.store, first_id)
            second = doubts_mod.decisions_of(self.store, second_id)
            todo: dict[str, tuple[Any, str]] = {}
            for ref in group["source_refs"]:
                did = ref["doubt_id"]
                a, b = first.get(did), second.get(did)
                if a is None:
                    self._record(f"none_{did}", None, [did], "", MISSING, "读页复看没有交回这一条")
                    continue
                if b is not None:
                    self._record(a.artifact_id, a, a.content["doubt_ids"], a.content["action"], SENT_ON)
                    todo[b.artifact_id] = (b, second_id)
                    self.decision_by_doubt[did] = b
                else:
                    todo[a.artifact_id] = (a, first_id)
                    self.decision_by_doubt[did] = a
            for _, (decision, order_id) in sorted(todo.items()):
                content = decision.content
                action = content["action"]
                if action == doubts_mod.UNSURE:
                    # 几个疑问合答拿不准、第二次只看准了其中几个的，这里只剩没看准的
                    left = [x for x in content["doubt_ids"] if self.decision_by_doubt.get(x) is decision]
                    self._record(decision.artifact_id, decision, left, action, doubts_mod.UNSURE)
                elif action == KEPT:
                    self._record(decision.artifact_id, decision, content["doubt_ids"], action, KEPT)
                else:
                    self._record(decision.artifact_id, decision, content["doubt_ids"], action, APPLIED)
                    try:
                        ops.append(self._build(decision, order_id, page))
                    except _AsItIs as exc:
                        self.records[decision.artifact_id].update(status=KEPT, reason=str(exc))
                    except (_Fail, SegmentRefused, ValueError) as exc:
                        self._fail(decision, str(exc))
        return ops

    def _fail(self, decision: Any, reason: str) -> None:
        rec = self.records[decision.artifact_id]
        rec["status"], rec["reason"] = FAILED, reason

    def _build(self, decision: Any, order_id: str, page: str) -> Op:
        c = decision.content
        action = c["action"]
        if action == "改字":
            sid = self._need(c["target_unit_id"], order_id)
            body = self.draft.body(sid)
            rng = d.quote_range(body.text, c["quote"])
            if rng is None:
                raise _Fail("引文在那一段里不是正好出现一次")
            start, end = rng
            body._check_range(start, end)
            pages = d.pages_in_range(body, start, end) or [page]
            change = narrow_change(c["quote"], c["replacement"])
            touched = pages
            if change is not None:
                left, right = start + change[0], start + change[1]
                change = [left, right, change[2]]
                # 实际动到的字印在哪一页；纯添字看引文里紧挨着的字
                near = (left, right) if left < right else (max(left - 1, start), min(left + 1, end))
                touched = d.pages_in_range(body, *near) or pages
            self.records[decision.artifact_id]["quote_pages"] = pages
            self.quote_pages[decision.artifact_id] = pages
            return Op("edit", decision, order_id, page, {
                "segment": sid, "l": start, "r": end, "new": c["replacement"], "change": change,
                "source_page": touched[0],
            })
        if action == "改归属":
            sid = self._need(c["target_unit_id"], order_id)
            value = list(dict.fromkeys(x for x in c["new_belongs_to"] if x != sid))
            for other in value:
                self._need(other, order_id)
            return Op("belongs", decision, order_id, page, {"segment": sid, "value": value})
        if action == "改接续":
            mode = c["new_join_mode"]
            if "target_seam_id" in c:
                seam_id = c["target_seam_id"]
                sid = next((s for s in self.draft.order if self._has_seam(s, seam_id)), None)
                if sid is None:
                    return self._build_open_seam(decision, order_id, page, seam_id, mode)
                self._need(sid, order_id)
                body = self.draft.body(sid)
                k = body._open_seam(seam_id)
                data = {"segment": sid, "seam": seam_id}
                if mode == "不接":
                    return Op("split", decision, order_id, page, data)
                self._fits(mode, sid)
                return Op("rejoin", decision, order_id, page,
                          {**data, "mode": mode, "at": body._piece_ranges()[k][1]})
            return self._build_merge(decision, order_id, page, c["target_unit_id"], c["merge_next_unit_id"], mode)
        return self._build_insert(decision, order_id, page)

    def _build_open_seam(self, decision: Any, order_id: str, page: str, seam_id: str, mode: str) -> Op:
        """结论指着一道还没接上的骑缝。两头各是哪一段，派复看时照同一个办法认出来写给它看过；认得出就照办，认不出不猜。"""
        seam = self.seams.get(seam_id)
        if seam is None or seam.get("applied"):
            raise _Fail(f"没有接在底本里的骑缝 {seam_id}")
        if mode == "不接":
            raise _AsItIs("这一处本来就没有接着")
        a, b = d.seam_ends(self.draft, seam)
        if a is None or b is None:
            raise _Fail(f"骑缝 {seam_id} 还没有接上，两头各是哪一段认不准；要接得指明是哪两段")
        return self._build_merge(decision, order_id, page, a, b, mode, seam_id)

    def _build_merge(self, decision: Any, order_id: str, page: str, a: str, b: str, mode: str, seam_id: str | None = None) -> Op:
        self._need(a, order_id), self._need(b, order_id)
        if mode == "不接":
            raise _AsItIs("这两段本来就没有接着")
        self._fits(mode, a)
        first, second = self.draft.segments[a], self.draft.segments[b]
        if first["role"] != second["role"]:
            raise _Fail("要并的两段不是同一种身份")
        if first["role"] == "图" and (
            first["figure_page_id"], first["figure_box"]
        ) != (second["figure_page_id"], second["figure_box"]):
            raise _Fail("两幅图各有图框，一段只能保存一页的一个图框")
        if self.draft.order.index(a) >= self.draft.order.index(b):
            raise _Fail(f"段 {b} 排在 {a} 前面，不能接在它后面")
        if seam_id is None:  # 本来就有一道没接上的骑缝说的是这两段，用它自己的号
            seam_id = next((k for k, s in self.seams.items() if not s.get("applied") and d.seam_ends(self.draft, s) == (a, b)), None)
        return Op("merge", decision, order_id, page, {"a": a, "b": b, "mode": mode, "seam": seam_id})

    def _fits(self, mode: str, segment_id: str) -> None:
        if mode == JOIN_NEW_LINE and self.draft.segments[segment_id]["role"] != "表":
            raise _Fail("只有表能换一行接")

    def _build_insert(self, decision: Any, order_id: str, page: str) -> Op:
        c = decision.content
        if c["insert_role"] == "略过":
            raise _Fail("略过的内容不成段，不插入")
        pages = self.draft.pages
        pair = d.pair_of(pages, page)
        target = resolve_insert_page_id(c["insert_page"], page, pair[1] if len(pair) > 1 else None)
        if self.store.get_adopted_artifact(target, artifact_kind="transcribe") is None:
            raise _Fail(f"第 {target} 页没有抄出来，不借插入来重抄")
        order = self.draft.order
        anchor = c["insert_after_unit_id"]
        shown = self.dispatcher.get_work_order(order_id)["step_materials"]["step1"]["draft_segments"]
        if anchor != "__START__":
            at = order.index(self._need(anchor, order_id)) + 1
        elif shown:
            at = order.index(self._need(shown[0]["segment_id"], order_id))
        else:  # 一段也没给它看过：按那一页在应办页单里的次序放
            at = next((i for i, s in enumerate(order)
                       if pages.index(self.draft.body(s).unit_pages[0]) > pages.index(target)), len(order))
        belongs = list(dict.fromkeys(c["insert_belongs_to"]))
        for other in belongs:
            self._need(other, order_id)
        key = build_canonical_insert_key(
            after_anchor=f"第 {at} 段前", resolved_page_id=target, insert_role=c["insert_role"],
            insert_text=c["insert_text"], insert_belongs_to=belongs,
            insert_note_no=c.get("insert_note_no"), insert_box=c.get("insert_box"),
        )
        return Op("insert", decision, order_id, page, {"key": key, "at": at})

    def _need(self, segment_id: str, order_id: str) -> str:
        """这一段还在用，而且就是派那件复看时给它看的那一版。"""
        if not self.draft.active(segment_id):
            raise _Fail(f"段 {segment_id} 不在现在的底本里")
        if order_id not in self.seen_versions:
            basis = self.dispatcher.get_work_order(order_id)["basis_versions"]["adopted_artifacts"]
            self.seen_versions[order_id] = {
                x["artifact_id"]: x["version_id"] for x in basis if x["artifact_kind"] == "segment"
            }
        if self.seen_versions[order_id].get(segment_id) != self.segment_versions[segment_id]:
            raise _Fail(f"段 {segment_id} 在复看以后换过版，结论对不上")
        return segment_id

    def _has_seam(self, segment_id: str, seam_id: str) -> bool:
        body = self.draft.body(segment_id)
        return any(s.seam_id == seam_id for s in body.seams) or any(
            s.seam_id == seam_id for p in body.pieces for s in p.closed_seams
        )

    # --- 撞车 ---

    @staticmethod
    def _clash(x: Op, y: Op) -> bool:
        """同在一段上的两条结论是不是动到同一处。"""
        kinds = {x.kind, y.kind}
        if kinds == {"split"} or kinds == {"rejoin"} or kinds == {"split", "rejoin"}:
            return x.data["seam"] == y.data["seam"]
        if kinds == {"merge"} and (x.data["b"] == y.data["a"] or y.data["b"] == x.data["a"]):
            return False  # 一前一后接成一串，不是两种改法
        if kinds & set(STRUCTURAL) or kinds == {"belongs"}:
            return True
        if kinds == {"edit"}:
            return x.data["l"] < y.data["r"] and y.data["l"] < x.data["r"]
        if kinds == {"edit", "rejoin"}:
            edit, join = (x, y) if x.kind == "edit" else (y, x)
            return edit.data["l"] - 1 <= join.data["at"] <= edit.data["r"]
        return False

    def _settle_clashes(self, ops: list[Op]) -> list[Op]:
        """改法完全一样的只落一次；动到同一处而改法不一样的都不落。"""
        self.twins: dict[str, list[Op]] = {}
        on_segment: dict[str, list[Op]] = {}
        for op in ops:
            self.twins.setdefault(op.same_as(), []).append(op)
            for sid in op.segments:
                on_segment.setdefault(sid, []).append(op)
        losers = {
            x.same_as()
            for same in on_segment.values() for x in same for y in same
            if x is not y and x.same_as() != y.same_as() and self._clash(x, y)
        }
        for key in losers:
            self._fail_all(key, "几条结论动到同一处而改法不一样，都不落")
        return [twins[0] for key, twins in self.twins.items() if key not in losers]

    def _fail_all(self, key: str, reason: str) -> None:
        for op in self.twins[key]:
            self._fail(op.decision, reason)

    # --- 照办 ---

    def _number_gaps(self, text: str, page: str, decision: Any) -> str:
        text, records, self.gap_number = assign_gap_ids(
            text, page_id=page, source_kind="review_decision", start_index=self.gap_number,
            decision_id=decision.artifact_id, decision_version_id=decision.version_id,
        )
        self.new_gaps += [r.to_dict() for r in records]
        return text

    def _edit(self, op: Op) -> None:
        sid, left, right, new = (op.data[k] for k in ("segment", "l", "r", "new"))
        page = op.data["source_page"]
        source = TextSource.from_decision(page, op.decision.artifact_id, op.decision.version_id)
        gap_mark, kept = self.gap_number, len(self.new_gaps)
        try:
            new = self._number_gaps(new, page, op.decision)
            self.draft.set_body(sid, self.draft.body(sid).revise(left, right, new, source))
        except SegmentRefused:
            self.gap_number = gap_mark
            del self.new_gaps[kept:]
            raise

    def _seam_now(self, seam_id: str, **changes: Any) -> None:
        """段里的缝动了，骑缝单跟着记；复看并段添的缝没有骑缝单。"""
        if seam_id in self.seams:
            self.seams[seam_id] = {**self.seams[seam_id], **changes}
            self.changed_seams.add(seam_id)

    def _new_segment_id(self) -> str:
        sid = f"U{self.segment_number:04d}"
        self.segment_number += 1
        return sid

    def _retire(self, segment_id: str) -> None:
        self.draft.segments[segment_id] = {**self.draft.segments[segment_id], "retired": True}
        self.draft.order.remove(segment_id)

    def _split(self, old: str, seam_ids: list[str], moved: dict[str, list[str]]) -> None:
        """一段里要拆的几道缝一次拆完，旧段只退役一次。"""
        was = self.draft.segments[old]
        parts = [self.draft.body(old)]
        for seam_id in seam_ids:
            k = next(i for i, p in enumerate(parts) if any(s.seam_id == seam_id for s in p.seams))
            parts[k:k + 1] = parts[k].split(seam_id)
        ids = [self._new_segment_id() for _ in parts]
        at = self.draft.order.index(old)
        self._retire(old)
        for i, (sid, body) in enumerate(zip(ids, parts)):
            head = self.blocks.get(body.units[0], {})
            self.draft.segments[sid] = self._segment(
                sid, was["role"], body, [], was["note_no"] if i == 0 else head.get("note_no", ""), [old], was
            )
            if was["role"] == "图" and head.get("box"):
                self.draft.segments[sid].update(figure_page_id=body.units[0].page_id, figure_box=head["box"])
            self.draft.order.insert(at + i, sid)
        moved[old] = ids
        for seam_id in seam_ids:
            self._seam_now(seam_id, applied=False, unapplied_reason="复看后拆开")

    def _merge(self, op: Op, moved: dict[str, list[str]]) -> None:
        a, b = (moved.get(x, [x])[0] for x in (op.data["a"], op.data["b"]))  # 连着三页的，前一次已经并成新段
        first, second = self.draft.segments[a], self.draft.segments[b]
        left, right = self.draft.body(a), self.draft.body(b)
        ends = [u.to_dict() if isinstance(u, BlockSourceRef) else None for u in (left.units[-1], right.units[0])]
        seam_id = op.data["seam"]
        if seam_id is None:
            self.seam_number += 1
            seam_id = f"{d.MERGE_SEAM_PREFIX}{self.cycle}_{op.group_page}_{self.seam_number}"
        body = left.join(right, seam_id, op.data["mode"])
        self._seam_now(seam_id, applied=True, unapplied_reason=None, join_mode=op.data["mode"],
                       prev_block_ref=ends[0], next_block_ref=ends[1])
        sid = self._new_segment_id()
        belongs = [x for x in dict.fromkeys(first["belongs_to"] + second["belongs_to"]) if x not in (a, b)]
        content = self._segment(sid, first["role"], body, belongs, first["note_no"] or second["note_no"], [a, b], first)
        at = self.draft.order.index(a)
        self._retire(a)
        self._retire(b)
        self.draft.segments[sid] = content
        self.draft.order.insert(min(at, len(self.draft.order)), sid)
        for old, now in moved.items():
            if now in ([a], [b]):
                moved[old] = [sid]
        moved[a] = moved[b] = [sid]

    @staticmethod
    def _segment(sid: str, role: str, body: SegmentBody, belongs: list[str], note_no: str,
                 derived: list[str], like: dict[str, Any]) -> dict[str, Any]:
        content = {"segment_id": sid, "role": role, **body.to_content(), "belongs_to": belongs,
                   "note_no": note_no, "retired": False, "derived_from": derived}
        if role == "图":
            content.update(figure_page_id=like["figure_page_id"], figure_box=like["figure_box"])
        return content

    def _insert(self, op: Op, moved: dict[str, list[str]]) -> str:
        """造好插入的段，交回段号；排在哪里由 _place_inserts 定。"""
        key = op.data["key"]
        page = key["resolved_page_id"]
        decision = op.decision
        text = self._number_gaps(key["insert_text"], page, decision)
        body = SegmentBody.from_review(text, TextSource.from_decision(page, decision.artifact_id, decision.version_id))
        sid = self._new_segment_id()
        belongs: list[str] = []
        for other in key["insert_belongs_to"]:
            now = moved.get(other, [other])
            if len(now) == 1:
                belongs.append(now[0])
            else:
                self._doubt(page, sid, f"插入的归属指着被拆开的段 {other}，换不出唯一的新号", kind="apply_belongs")
        content = {"segment_id": sid, "role": key["insert_role"], **body.to_content(),
                   "belongs_to": list(dict.fromkeys(belongs)),
                   "note_no": key["insert_note_no"] or "", "retired": False, "derived_from": []}
        if key["insert_role"] == "图":
            content.update(figure_page_id=page, figure_box=key["insert_box"])
        self.draft.segments[sid] = content
        self.recheck.add(page)
        return sid

    def _place_inserts(self, inserted: list[tuple[Op, str]], before: list[str], moved: dict[str, list[str]]) -> None:
        """空档照落笔以前的次序算；同一个空档里先按印在哪一页、再按结论先后排。"""
        order, pages = self.draft.order, self.draft.pages
        slots: dict[int, list[tuple[int, str]]] = {}
        for op, sid in inserted:
            slots.setdefault(op.data["at"], []).append((pages.index(op.data["key"]["resolved_page_id"]), sid))
        for at, items in slots.items():
            prev = before[at - 1] if at else None
            nxt = before[at] if at < len(before) else None
            if prev is not None and prev not in moved:
                spot = order.index(prev) + 1
            elif nxt is not None:  # 前一段拆了、并了，看后一段
                spot = order.index(moved.get(nxt, [nxt])[0])
            else:
                spot = len(order)
            order[spot:spot] = [sid for _, sid in sorted(items, key=lambda x: x[0])]

    # --- 换号、重配 ---

    def _block_index(self) -> dict[Any, dict[str, Any]]:
        """照录块单元 → 块内容。"""
        out: dict[Any, dict[str, Any]] = {}
        for sid in self.draft.order:
            for ref in self.draft.body(sid).source_blocks:
                rec = self.store.get_artifact_by_version_id(ref.transcribe_version_id)
                out[ref] = next(b for b in rec.content["blocks"] if b["label"] == ref.label)
        return out

    def _derived_belongs(self, segment_id: str) -> list[str]:
        """按照录块上写的归属算这一段应当指着哪些段。"""
        home = {(u.page_id, u.label): s for s in self.draft.order for u in self.draft.body(s).source_blocks}
        out: list[str] = []
        for ref in self.draft.body(segment_id).source_blocks:
            for label in self.blocks[ref]["belongs_to"]:
                target = home.get((ref.page_id, label))
                if target and target != segment_id and target not in out:
                    out.append(target)
        return out

    def _split_belongs(self, moved: dict[str, list[str]], original: dict[str, list[str]]) -> None:
        for old, ids in moved.items():
            if len(ids) < 2:
                continue
            derived = [self._derived_belongs(s) for s in ids]
            union = set().union(*derived)
            now = [moved.get(x, [x]) for x in original[old]]
            expected = {n[0] for n in now if len(n) == 1}
            if expected == union and all(len(n) == 1 for n in now):
                for sid, value in zip(ids, derived):
                    self.draft.segments[sid]["belongs_to"] = value
            elif original[old]:
                self._doubt(self.draft.body(ids[0]).unit_pages[0], ids[0],
                            f"段 {old} 拆开后，原来的归属 {original[old]} 分不出算哪一段", kind="apply_belongs")

    def _remap(self, moved: dict[str, list[str]]) -> None:
        """旧号退役以后，指着旧号的归属和注号换成新号；换不出唯一一个的不留指向旧号的链接。"""
        for sid in self.draft.order:
            seg = self.draft.segments[sid]
            belongs: list[str] = []
            for x in seg["belongs_to"]:
                now = moved.get(x, [x])
                if len(now) == 1:
                    if now[0] != sid and now[0] not in belongs:
                        belongs.append(now[0])
                else:
                    self._doubt(self.draft.body(sid).unit_pages[0], sid,
                                f"归属原来指着段 {x}，它拆开后换不出唯一的新号", kind="apply_belongs")
            seg["belongs_to"] = belongs
            for old, ids in moved.items():
                marker = f"[[注:{old}]]"
                while marker in self.draft.segments[sid]["text"]:
                    body = self.draft.body(sid)
                    at = body.text.index(marker)
                    number = self.before[old]["note_no"]
                    heads = [n for n in ids if number and self.draft.segments[n]["note_no"] == number]
                    if len(ids) == 1:
                        heads = ids
                    if len(heads) == 1:
                        new = f"[[注:{heads[0]}]]"
                    else:
                        new = f"[[注:{number or '?'}]]"
                        self._doubt(self.draft.body(sid).unit_pages[0], sid,
                                    f"注号原来指着段 {old}，它拆开后换不出唯一的新号", quote=new)
                    try:
                        self.draft.set_body(sid, body.renumber(at, at + len(marker), new))
                    except SegmentRefused as exc:
                        self._doubt(self.draft.body(sid).unit_pages[0], sid, f"注号 {marker} 换不了号：{exc}")
                        break

    def _unpaired_markers(self):
        for sid in self.draft.order:
            body = self.draft.body(sid)
            for marker in NOTE_MARKER_RE.finditer(body.text):
                number = marker.group(1)
                if number not in self.draft.segments:
                    yield sid, number, self._marker_sources(body, marker.start(), marker.end())

    def _orphan_notes(self) -> set[str]:
        """没有注号引用的原注。"""
        used = {n for s in self.draft.order for n in NOTE_MARKER_RE.findall(self.draft.segments[s]["text"])}
        return {s for s in self.draft.order if self.draft.segments[s]["role"] == "原注" and s not in used}

    @staticmethod
    def _marker_sources(body: SegmentBody, start: int, end: int) -> tuple[TextSource, ...]:
        return tuple(dict.fromkeys(src for s, e, src in body.spans() if src is not None and s < end and start < e))

    def _marker_pages(self, sources: tuple[TextSource, ...]) -> list[str]:
        """跨页引文里新添的注号保留全部候选页。"""
        pages = {p for src in sources for p in self.quote_pages.get(src.decision_id, [src.page_id])}
        return sorted(pages, key=self.draft.pages.index)

    def _pair_notes(self) -> None:
        """还没配上的注号，按它实际印在的那一页再配一次；这次新冒出来又配不上的算疑问。"""
        targets = self.draft.note_targets()
        for sid in self.draft.order:
            skip = 0
            while True:
                body = self.draft.body(sid)
                open_marks = [m for m in NOTE_MARKER_RE.finditer(body.text) if m.group(1) not in self.draft.segments]
                if skip >= len(open_marks):
                    break
                m = open_marks[skip]
                pages = self._marker_pages(self._marker_sources(body, m.start(), m.end()))
                found = targets.get((pages[0], m.group(1)), []) if len(pages) == 1 else []
                if len(found) == 1:
                    try:
                        self.draft.set_body(sid, body.renumber(m.start(), m.end(), f"[[注:{found[0]}]]"))
                        continue
                    except SegmentRefused:
                        pass
                skip += 1
        remaining = self.marker_counts.copy()
        for sid, number, sources in self._unpaired_markers():
            was = [sid, *self.draft.segments[sid]["derived_from"]]  # 拆出来、并出来的，从旧段算起
            old = next((key for s in was if remaining[key := (s, number, sources)] > 0), None)
            if old is not None:
                remaining[old] -= 1
                continue
            pages = self._marker_pages(sources) or self.draft.pages_of(sid)
            self._doubt(pages[0], sid, f"注号 {number} 配不上原注", quote=f"[[注:{number}]]", pages=pages)
        for sid in sorted(self._orphan_notes()):
            if not self.orphans & {sid, *self.draft.segments[sid]["derived_from"]}:
                self._doubt(self.draft.body(sid).unit_pages[0], sid, "这条原注找不到引用它的注号", kind="note_orphan")

    def _doubt(self, page: str, segment_id: str, issue: str, *, quote: str = "", kind: str = "apply",
               pages: list[str] | None = None) -> None:
        self.new_doubts.append({
            "cycle": d_phase.next_cycle(self.cycle, self.phase.kind), "source_kind": kind, "target_kind": "segment", "segment_id": segment_id,
            "page_id": page, "pages": pages or [page], "position": "这段之内", "quote": quote, "issue": issue,
            "evidence": f"第 {self.cycle} 轮落笔",
        })

    # --- 全过程 ---

    def run(self) -> None:
        ops = self._settle_clashes(self._collect())
        original_belongs = {s: list(c["belongs_to"]) for s, c in self.draft.segments.items()}
        before = list(self.draft.order)
        moved: dict[str, list[str]] = {}
        splits: dict[str, list[str]] = {}
        inserted: list[tuple[Op, str]] = []
        pages = self.draft.pages

        def rank(op: Op) -> tuple:
            # 同一段里从后往前改，前面的位置不动；其余照页次、结论先后，和回件先到后到无关
            kinds = {"edit": 0, "belongs": 1, "rejoin": 2, "split": 3, "merge": 4, "insert": 5}
            return (kinds[op.kind], -op.data.get("l", 0), pages.index(op.group_page), op.decision.version_id)

        for op in sorted(ops, key=rank):
            touched = [p for s in op.segments for p in self.draft.pages_of(s)]
            sid = op.data.get("segment", "")
            try:
                if op.kind == "edit":
                    self._edit(op)
                elif op.kind == "belongs":
                    changed = set(self.draft.segments[sid]["belongs_to"]) ^ set(op.data["value"])
                    self.draft.segments[sid]["belongs_to"] = op.data["value"]
                    if changed:
                        self.recheck.update(touched)
                        self.recheck.update(p for s in changed for p in self.draft.pages_of(s))
                elif op.kind == "rejoin":
                    self.draft.set_body(sid, self.draft.body(sid).rejoin(op.data["seam"], op.data["mode"]))
                    self._seam_now(op.data["seam"], join_mode=op.data["mode"])
                elif op.kind == "split":
                    splits.setdefault(sid, []).append(op.data["seam"])
                    self.recheck.update(touched)
                elif op.kind == "merge":
                    self._merge(op, moved)
                    self.recheck.update(touched)
                else:
                    inserted.append((op, self._insert(op, moved)))
            except SegmentRefused as exc:
                self._fail_all(op.same_as(), str(exc))
        for sid, seam_ids in splits.items():
            self._split(sid, seam_ids, moved)
        self._place_inserts(inserted, before, moved)

        self._split_belongs(moved, original_belongs)
        self._remap(moved)
        self._pair_notes()
        self._save()

    # --- 存 ---

    def _places(self) -> None:
        """记下每条结论管的地方是什么样子，以后同一处原样再提就只记不办。

        改过的地方记改完的样子；维持和仍拿不准记复看时看到的样子，同一轮别的结论动了它，再提照派。
        """
        seen = copy.copy(self.draft)
        seen.segments = self.before
        seen.order = [s for s in self.before if seen.active(s)]
        links_now, links_seen = self.draft.incoming(), seen.incoming()
        for group in self.groups:
            for ref in group["source_refs"]:
                decision = self.decision_by_doubt.get(ref["doubt_id"])
                if decision is None:
                    continue
                rec = self.records[decision.artifact_id]
                info = doubts_mod.resolve_ref(self.store, ref)
                quote = info["quote"]
                if rec["status"] == APPLIED and decision.content["action"] == "改字" \
                        and decision.content["quote"] in quote:
                    quote = quote.replace(decision.content["quote"], decision.content["replacement"])
                draft, links = (self.draft, links_now) if rec["status"] == APPLIED else (seen, links_seen)
                sig = d.place_signature(draft, info["segment_id"], quote, links)
                if sig is not None and rec["status"] != FAILED:
                    rec.setdefault("places", []).append(sig)

    def _page_states(self, w: d.Writer) -> None:
        unsure_pages: set[str] = set()
        filled = {p for s in self.draft.order for p in self.draft.pages_of(s)}
        for group in self.groups:
            for ref in group["source_refs"]:
                decision = self.decision_by_doubt.get(ref["doubt_id"])
                if decision is not None and self.records[decision.artifact_id]["status"] == doubts_mod.UNSURE:
                    unsure_pages.update(ref["pages"])
        for pid in self.draft.pages:
            rec = self.store.get_adopted_artifact(pid, artifact_kind="page_progress")
            if rec is None:  # 还没轮到抄的页
                continue
            progress = dict(rec.content)
            # 挂账没对校、没能办完的，不因为邻页的疑问拿不准就改写成查过
            if self.step != d_phase.SEWN and pid in unsure_pages and progress["proofread_state"] in ("有疑问", "没发现疑问"):
                progress["proofread_state"] = "复看后仍拿不准"
            # 只有对校以后那次落笔动了结构的页才补查；头一趟记 True（和从前一样），以后记第几趟
            if self.step == d_phase.CHECKED and pid in self.recheck and progress["transcribe_state"] == "办完":
                progress.update({"recheck_needed": True} if self.phase.number == 1
                                else {"recheck_needed": self.phase.number, "recheck_done": False})
            if pid in filled and progress["page_content_kind"] in ("空白", "只有略过内容"):
                progress["page_content_kind"] = "有内容"
            if progress != rec.content:
                w.save("page_progress", pid, progress, "apply")

    def _save(self) -> None:
        self.draft.check(d.transcripts(self.store), d.skipped_refs(self.store))
        self._places()
        number = d.next_doubt_number(self.store)
        for i, doubt in enumerate(self.new_doubts):
            doubt["doubt_id"] = f"Q{number + i}"
        with d.writing(self.store) as w:
            versions: dict[str, int] = {}
            for sid, content in self.draft.segments.items():
                if content != self.before.get(sid):
                    versions[sid] = w.save("segment", sid, content, "apply")
            if self.fault_hook is not None:
                self.fault_hook("apply_mid")
            order = self.store.get_adopted_artifact(d.BOOK_ID, artifact_kind="segment_order")
            if order.content["segment_ids"] != self.draft.order:
                w.save("segment_order", d.BOOK_ID, {"segment_ids": self.draft.order}, "apply")
            for seam_id in sorted(self.changed_seams):
                w.save("seam", seam_id, self.seams[seam_id], "apply")
            for gap in self.new_gaps:
                w.save("gap", gap["gap_id"], gap, "apply")
            for doubt in self.new_doubts:
                w.save("program_doubt", doubt["doubt_id"], doubt, "apply")
            for rec in self.records.values():
                rec["segment_versions"] = versions
                w.save("apply_record", rec["apply_id"], rec, "apply")
            for group in self.groups:
                w.save("doubt_group", group["doubt_group_id"], {**group, "status": doubts_mod.GROUP_APPLIED}, "apply")
            self._page_states(w)
