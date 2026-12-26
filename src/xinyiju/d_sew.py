"""缝书、装底本。

照骑缝号和半章落点把各页照录的块接成段，发段号、缺口号，按印在哪一页配注号，
连同缝书时起的疑问在一个事务里一次存成；断在半途等于没装。接不上的不硬接、不猜。

分几趟抄的，每趟只装这一趟新抄的页，接到已有的底本上：已有的段号不变，后抄的半段接在它前面或后面；
两个老段被中间新抄的页连成一段，才照并段办（旧号退役，领新号，记来源）。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import d_draft as d
from . import d_phase
from .models import BlockSourceRef, assign_gap_ids, pair_page_note_refs_strict
from .segment_body import HYPHEN_CHARS, JOIN_NEW_LINE, JOIN_REMOVE_HYPHEN, SegmentBody

Key = tuple[str, str]  # (页号, 块号)；已经装好的老段用 (OLD, 段号)
OLD = ""
# 接不上的原因里程序自己的叫法 → 说给复看听的话
_PLAINLY = {"半章没落": "抄这两页的时候，有一头没有认出接在哪一段上", "半章落在略过的块上": "有一头被抄进了略过的内容里",
            "半章声明的身份和落到的块对不上": "有一头被抄进了另一种身份的段里"}
# 这句存进骑缝单，也照它认“还没抄”，改了字老书就认不出了
NOT_COPIED = "那一页还没有抄"  # 缝开在这一趟的边上，不是毛病，不起疑


def open_seam_words(seam: dict[str, Any], why: str) -> dict[str, Any]:
    """一道没接上的缝交复看时怎么说。"""
    return {
        "issue": f"{seam['prev_page_id']} 末了的“{seam['prev_tail']}”和 {seam['next_page_id']} 开头的“{seam['next_head']}”"
                 f"该不该接成一段、怎样接，还没有定（骑缝 {seam['seam_id']}）：{why}",
        "evidence": f"{seam['prev_page_id']} 的{seam['prev_pos']}，{seam['next_page_id']} 的{seam['next_pos']}",
        "pages": [seam["prev_page_id"], seam["next_page_id"]],
    }


def _half(blocks: dict[str, list[dict[str, Any]]], page_id: str, field: str, stamp: str) -> dict[str, Any] | None:
    return next((b for b in blocks.get(page_id, []) if b[field] == stamp), None)


def _join_problem(seam: dict[str, Any], left: dict[str, Any] | None, right: dict[str, Any] | None) -> str | None:
    """接不上的原因；能接交回 None。"""
    if left is None or right is None:
        return "半章没落"
    if "略过" in (left["role"], right["role"]):
        return "半章落在略过的块上"
    if (seam["prev_role"], seam["next_role"]) != (left["role"], right["role"]):
        return "半章声明的身份和落到的块对不上"
    if seam["prev_role"] != seam["next_role"]:
        return "两头不是同一种身份"
    if left["role"] == "图":
        return "跨页图各有图框，一段只能保存一页的一个图框"
    if seam["join_mode"] == JOIN_NEW_LINE and left["role"] != "表":
        return "只有表能换一行接"
    if seam["join_mode"] == JOIN_REMOVE_HYPHEN and left["text"][-1:] not in HYPHEN_CHARS:
        return "要去连字符而前一半末尾没有连字符"
    return None


def sew(store: Any, *, fault_hook: Any = None) -> None:
    """装底本。已经装过的页不再装。"""
    phase = d_phase.current(store)
    all_pages = d.page_ids(store)
    before = d.adopted(store, "page_progress")
    first = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="segment_order") is None
    pages = [p for p in phase.pages
             if first or before.get(p, {}).get("page_content_kind", "unknown") in ("unknown", "挂账")
             and _copied_since(store, before, p, phase)]
    if not pages:
        return
    old = None if first else d.Draft(store)

    # 1. 照录成果按页、按块排好；缺口发号（号进了块的文字，接缝和拆段都带着走）
    blocks: dict[str, list[dict[str, Any]]] = {}
    versions: dict[str, int] = {}
    failed: set[str] = set()
    blank: set[str] = set()
    gaps = []
    gap_start = d.next_number(d.adopted(store, "gap"), "G")
    for pid in pages:
        rec = store.get_adopted_artifact(pid, artifact_kind="transcribe")
        if rec is None:
            failed.add(pid)
            continue
        versions[pid] = rec.version_id
        if rec.content["blank"]:
            blank.add(pid)
        blocks[pid] = [dict(b) for b in rec.content["blocks"]]
        for blk in blocks[pid]:
            if blk["role"] == "略过":
                continue
            blk["text"], records, _ = assign_gap_ids(
                blk["text"],
                page_id=pid,
                transcribe_version_id=rec.version_id,
                block_label=blk["label"],
                start_index=gap_start + len(gaps),
            )
            gaps += records

    # 2. 每道骑缝找两半落在哪一块；一头在老底本里的，那一块要还在段的头上或尾上
    seams = {k: s for k, s in d.adopted(store, "seam").items()
             if not s.get("applied") and {s["prev_page_id"], s["next_page_id"]} & set(pages)}
    ends = _OldEnds(store, old)
    follow: dict[Key, tuple[Key, dict[str, Any]]] = {}
    continuations: set[Key] = set()
    loose: set[Key] = set()  # 前一半在没抄的页上：它是续块，只是现在接不到
    seam_results: dict[str, dict[str, Any]] = {}
    for sid in sorted(seams):
        seam = seams[sid]
        left, lkey, lref = _end(blocks, versions, ends, seam["prev_page_id"], "tail_stamp", f"{sid}_前")
        right, rkey, rref = _end(blocks, versions, ends, seam["next_page_id"], "head_stamp", f"{sid}_后")
        copied = [p in blocks or p in failed or p in ends.pages for p in (seam["prev_page_id"], seam["next_page_id"])]
        problem = _join_problem(seam, left, right) if all(copied) else NOT_COPIED
        if problem is None:
            follow[lkey] = (rkey, seam)
            continuations.add(rkey)
        elif problem == NOT_COPIED and not copied[0] and rkey is not None:
            loose.add(rkey)
        seam_results[sid] = {**seam, "applied": problem is None, "unapplied_reason": problem,
                             "prev_block_ref": lref, "next_block_ref": rref}

    # 3. 按页序走块接成链，发段号（接成的段排在前一半的位置）
    by_key: dict[Key, dict[str, Any]] = {(p, b["label"]): b for p, bs in blocks.items() for b in bs}
    skipped: list[Key] = []
    chains: list[list[Key]] = []
    order: list[str] = []
    segment_of: dict[Key, str] = {}
    moved: dict[str, str] = {}  # 并掉的老段 → 新段
    number = 1 if old is None else d.next_number(old.segments, "U")

    def start_chain(key: Key) -> None:
        nonlocal number
        chain = [key]
        while chain[-1] in follow:
            chain.append(follow[chain[-1]][0])
        olds = [k[1] for k in chain if k[0] == OLD]
        if len(olds) == 1:
            sid = olds[0]
        else:
            sid, number = f"U{number:04d}", number + 1
            moved.update(dict.fromkeys(olds, sid))
        chains.append(chain)
        order.append(sid)
        segment_of.update(dict.fromkeys(chain, sid))

    waiting = [] if old is None else list(old.order)
    for pid in all_pages:
        if pid in blocks or pid in failed:
            for blk in blocks.get(pid, []):
                key = (pid, blk["label"])
                if blk["role"] == "略过":
                    skipped.append(key)
                elif key not in continuations:
                    start_chain(key)
            continue
        # 老段照原来的先后跟着走；起头页在后面的，等到那一页再放
        while waiting and all_pages.index(old.pages_of(waiting[0])[0]) <= all_pages.index(pid):
            key = (OLD, waiting.pop(0))
            if key in continuations:
                continue  # 接到前面新抄的半段后头去了
            if key in follow:
                start_chain(key)
            else:
                order.append(key[1])

    # 4. 配注号：按它实际印在的那一页；跨页长注的后半截不另算一条原注
    fresh = [k for k in segment_of if k[0] != OLD]
    pairing = pair_page_note_refs_strict(
        [{"page_id": k[0], **by_key[k]} for k in fresh],
        [(c[0][0], by_key[c[0]]["note_no"], segment_of[c[0]]) for c in chains
         if c[0][0] != OLD and by_key[c[0]]["role"] == "原注" and by_key[c[0]]["note_no"]],
        continuation_note_blocks=continuations | loose,
    )
    for key, text in pairing.rewritten_blocks.items():
        by_key[key]["text"] = text

    doubts: list[dict[str, Any]] = []
    first_doubt = d.next_doubt_number(store)

    def raise_doubt(source_kind: str, page_id: str, issue: str, evidence: str, *, segment_id: str | None = None,
                    boundary_id: str | None = None, seam_id: str | None = None, quote: str = "", pages_hint: list[str] | None = None) -> None:
        content = {
            "doubt_id": f"Q{first_doubt + len(doubts)}", "cycle": phase.cycle(d_phase.SEWN),
            "source_kind": source_kind, "page_id": page_id,
            "position": "这段之内", "quote": quote, "issue": issue, "evidence": evidence,
            "pages": pages_hint or [page_id],
        }
        if seam_id:
            content["seam_id"] = seam_id
        if segment_id:
            content.update(target_kind="segment", segment_id=segment_id)
        elif boundary_id:
            content.update(target_kind="boundary", boundary_id=boundary_id)
        else:
            content.update(target_kind="page")
        doubts.append(content)

    # 首次照录留下的每处缺口
    for gap in gaps:
        raise_doubt("gap", gap.page_id, f"照录时这里识别不清晰（缺口 {gap.gap_id}）",
                    f"印在第 {gap.page_id} 页",
                    segment_id=segment_of[(gap.page_id, gap.block_label)], quote=gap.marker)

    # 配不上的注号
    for item in pairing.unmatched_refs:
        key = (item["page_id"], item["block_label"])
        number_said = item.get("printed_note_no", item.get("segment_id", ""))
        raise_doubt("note_ref", key[0], f"注号 {number_said}：{item['reason']}", f"印在第 {key[0]} 页",
                    segment_id=segment_of[key], quote=f"[[注:{number_said}]]")
    for item in pairing.unmatched_notes:
        sid = item.get("note_segment_id") or segment_of[(item["page_id"], item["block_label"])]
        raise_doubt("note_orphan", item["page_id"],
                    f"原注（注号 {item['printed_note_no']!r}）：{item['reason']}",
                    f"第 {item['page_id']} 页", segment_id=sid)

    # 标了略过、却又说它管着某一段：两样说法合不到一起，多半是把旁注当成了页眉页码
    for key in skipped:
        blk = by_key[key]
        managed = next((segment_of[key[0], x] for x in blk["belongs_to"] if (key[0], x) in segment_of), None)
        if managed is not None:
            raise_doubt("skipped_note", key[0],
                        f"印在{blk['pos']}的“{blk['text']}”照录时放进了略过的内容，却又写着它管着这一段。它要是旁注、注文或者正文，就是漏掉了，"
                        "要插入回来；确实是页眉、页码一类才不用", f"印在第 {key[0]} 页{blk['pos']}", segment_id=managed)

    # 5. 段：正文、来处、归属、图框
    segments: list[dict[str, Any]] = []
    for chain in chains:
        sid = segment_of[chain[0]]
        olds = [k[1] for k in chain if k[0] == OLD]
        body = None
        belongs: list[str] = []
        note_no = ""
        for i, key in enumerate(chain):
            if key[0] == OLD:
                was = old.segments[key[1]]
                piece = old.body(key[1])
                belongs += [x for x in was["belongs_to"] if x not in belongs]
                note_no = note_no or was["note_no"]
            else:
                piece = SegmentBody.from_block(BlockSourceRef(key[0], versions[key[0]], key[1]), by_key[key]["text"])
                note_no = note_no or (by_key[key]["note_no"] if i == 0 else "")
            body = piece if body is None else body.join(
                piece, follow[chain[i - 1]][1]["seam_id"], follow[chain[i - 1]][1]["join_mode"]
            )
            for label in [] if key[0] == OLD else by_key[key]["belongs_to"]:
                target = segment_of.get((key[0], label))
                if target is None:
                    raise_doubt("belongs_to_skipped", key[0], f"照录说这一段管着“{by_key[key[0], label]['text'][:30]}”，那一处却被略过了",
                                f"印在第 {key[0]} 页", segment_id=sid)
                elif target != sid and target not in belongs:
                    belongs.append(target)
        role = old.segments[olds[0]]["role"] if olds else by_key[chain[0]]["role"]
        content = {
            "segment_id": sid, "role": role, **body.to_content(), "belongs_to": belongs,
            "note_no": note_no, "retired": False,
            "derived_from": old.segments[sid]["derived_from"] if len(olds) == 1 else olds,
        }
        if role == "图":
            content.update(figure_page_id=chain[0][0], figure_box=by_key[chain[0]]["box"])
        segments.append(content)
    if moved:
        segments += _follow_merged(old, moved, segments)

    # 6. 接不上的缝：两半各自成段，算一处疑问
    for sid, seam in seam_results.items():
        if not seam["applied"] and seam["unapplied_reason"] != NOT_COPIED:
            prev = seam["prev_block_ref"]
            reason = seam["unapplied_reason"]
            words = open_seam_words(seam, _PLAINLY.get(reason, reason))
            raise_doubt("seam_unjoined", seam["prev_page_id"], words["issue"], words["evidence"], seam_id=sid,
                        segment_id=segment_of.get((prev["page_id"], prev["label"])) if prev else None,
                        boundary_id=seam["boundary_id"],
                        pages_hint=words["pages"])

    # 7. 装完核对：每一块要么在某一段里、要么在略过的里，正好一次
    used = Counter((u.page_id, u.label) for s in segments if not s["retired"]
                   for u in SegmentBody.from_content(s).source_blocks)
    used.update(skipped)
    for pid in blocks:
        for blk in blocks[pid]:
            if used[(pid, blk["label"])] != 1:
                raise d.DraftCheckError(f"第 {pid} 页块 {blk['label']} 没有正好装进去一次")
    if old is not None:  # 接到老底本上的，连老的一起核
        old.segments.update({s["segment_id"]: s for s in segments})
        old.order = order
        old.check(d.transcripts(store), d.skipped_refs(store) + [_ref(k, versions) for k in skipped])

    # 8. 一次存成
    with d.writing(store) as w:
        for n, (key) in enumerate(skipped, start=d.next_number(d.adopted(store, "skipped_block"), "K")):
            blk = by_key[key]
            w.save("skipped_block", f"K{n:04d}",
                   {"source_ref": _ref(key, versions), "text": blk["text"], "pos": blk["pos"]}, "sew")
        for gap in gaps:
            w.save("gap", gap.gap_id, gap.to_dict(), "sew")
        for sid, seam in seam_results.items():
            w.save("seam", sid, seam, "sew")
        for doubt in doubts:
            w.save("program_doubt", doubt["doubt_id"], doubt, "sew")
        for i, seg in enumerate(segments):
            w.save("segment", seg["segment_id"], seg, "sew")
            if fault_hook is not None and i == len(segments) // 2:
                fault_hook("sew_mid")
        for pid in pages:
            rec = store.get_adopted_artifact(pid, artifact_kind="page_progress")
            roles = {b["role"] for b in blocks.get(pid, [])} - {"略过"}
            if pid in failed:
                kind = "挂账"
            elif pid in blank:
                kind = "空白"
            elif not roles:
                kind = "只有略过内容"
            elif roles == {"图"}:
                kind = "只有图"
            else:
                kind = "有内容"
            progress = dict(rec.content) if rec else {
                "page_id": pid, "transcribe_state": "没办成" if pid in failed else "办完",
                "proofread_state": "还没对校", "handling_count": 0, "recheck_done": False,
            }
            progress["page_content_kind"] = kind
            progress["proofread_state"] = "挂账、没对校" if pid in failed else (
                "还没对校" if progress["proofread_state"] == "挂账、没对校" else progress["proofread_state"])
            w.save("page_progress", pid, progress, "sew")
        w.save("segment_order", d.BOOK_ID, {"segment_ids": order}, "sew")


def _copied_since(store: Any, before: dict[str, Any], page_id: str, phase: d_phase.Phase) -> bool:
    """从没装过的页都要装；挂过账的，这一趟真的重抄出来了才装。"""
    if before.get(page_id, {}).get("page_content_kind", "unknown") == "unknown":
        return True
    return phase.kind in (d_phase.FORMAL, d_phase.REREAD) and store.get_adopted_artifact(
        page_id, artifact_kind="transcribe") is not None


class _OldEnds:
    """老底本里，某一页带着某半枚章的那一块，现在还是不是一段的头或尾。"""

    def __init__(self, store: Any, old: d.Draft | None) -> None:
        self.pages: set[str] = set()
        self.found: dict[tuple[str, str, str], tuple[str, BlockSourceRef]] = {}  # (页, 哪一头, 章) → (段, 块)
        if old is None:
            return
        home = {ref: s for s in old.order for ref in old.body(s).source_blocks}
        skipped = {(r["page_id"], r["transcribe_version_id"], r["label"]) for r in d.skipped_refs(store)}
        for pid, rec in d.transcripts(store).items():
            mine = [BlockSourceRef(pid, rec.version_id, b["label"]) for b in rec.content["blocks"]]
            if any(r not in home and (r.page_id, r.transcribe_version_id, r.label) not in skipped for r in mine):
                continue  # 这一趟新抄的，还没装
            self.pages.add(pid)
            for blk, ref in zip(rec.content["blocks"], mine):
                for field in ("head_stamp", "tail_stamp"):
                    if blk[field] and ref in home:
                        self.found[(pid, field, blk[field])] = (home[ref], ref)
        self.old = old

    def end(self, page_id: str, field: str, stamp: str) -> tuple[dict[str, Any] | None, Key | None, dict[str, Any] | None]:
        sid, ref = self.found.get((page_id, field, stamp), (None, None))
        if sid is None:
            return None, None, None
        units = self.old.body(sid).units
        if units[-1 if field == "tail_stamp" else 0] != ref:
            return {"role": "", "text": ""}, None, ref.to_dict()  # 复看改过，这一块已经不在段的那一头
        seg = self.old.segments[sid]
        return {"role": seg["role"], "text": seg["text"]}, (OLD, sid), ref.to_dict()


def _end(blocks: dict[str, list[dict[str, Any]]], versions: dict[str, int], ends: _OldEnds, page_id: str,
         field: str, stamp: str) -> tuple[dict[str, Any] | None, Key | None, dict[str, Any] | None]:
    """一枚半章落在哪里：（身份和文字，链上的号，块的来处）。"""
    if page_id not in blocks:
        return ends.end(page_id, field, stamp)
    half = _half(blocks, page_id, field, stamp)
    key = (page_id, half["label"]) if half else None
    return half, key, _ref(key, versions)


def _follow_merged(old: d.Draft, moved: dict[str, str], segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """两个老段并成一段以后：旧号退役，别处指着旧号的归属和注号换成新号。交回另外要存的段。"""
    made = {s["segment_id"]: s for s in segments}
    also = {s: {**old.segments[s], "retired": True} for s in moved}
    for sid in [*made, *(s for s in old.order if s not in made and s not in moved)]:
        seg = made.get(sid) or old.segments[sid]
        belongs = list(dict.fromkeys(moved.get(x, x) for x in seg["belongs_to"] if moved.get(x, x) != sid))
        body = SegmentBody.from_content(seg)
        for was, now in moved.items():
            marker = f"[[注:{was}]]"
            while marker in body.text:
                at = body.text.index(marker)
                body = body.renumber(at, at + len(marker), f"[[注:{now}]]")
        changed = {**seg, **body.to_content(), "belongs_to": belongs}
        if sid in made:
            made[sid].update(changed)
        elif changed != seg:
            also[sid] = changed
    return list(also.values())


def _ref(key: Key | None, versions: dict[str, int]) -> dict[str, Any] | None:
    if key is None:
        return None
    return {"page_id": key[0], "transcribe_version_id": versions[key[0]], "label": key[1]}
