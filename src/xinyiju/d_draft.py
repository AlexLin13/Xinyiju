"""从缝书到交底本共用的几样：读当前底本、在一个事务里写程序成果、发号、定位“印在哪一页”。

只做事务性取存和机械定位，不判断原文意思。
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from typing import Any, Iterator

from .models import GAP_MARKER_RE, NOTE_MARKER_RE, BlockSourceRef
from .registry import PROGRAM_ARTIFACT_REGISTRY
from .segment_body import InsertUnit, SegmentBody

BOOK_ID = "book"
BELONGS_DOUBTS = ("belongs_to_skipped", "apply_belongs")  # 说不清归属的疑问来处
NO_TEXT_KINDS = ("空白", "只有图", "只有略过内容")  # 抄出来了，但没有正文和注的页
LOOK_PAST = 3  # 待试验：隔着几页没有正文的还往后翻
MERGE_SEAM_PREFIX = "R"  # 复看并段添的缝；骑缝号是 S 开头


class DraftCheckError(RuntimeError):
    """底本或交件核对不过；文字里点名是哪一页。"""


class Writer:
    """在一个事务里写几样程序成果：登记处校验、只添新版、换采用指针。"""

    def __init__(self, store: Any, conn: Any) -> None:
        self.store = store
        self.conn = conn

    def save(self, kind: str, artifact_id: str, content: dict[str, Any], reason: str) -> int:
        PROGRAM_ARTIFACT_REGISTRY.validate(kind, content)
        vid = self.store.append_artifact_version_in_tx(
            self.conn, artifact_id=artifact_id, artifact_kind=kind, content=content
        )
        self.store.set_adopted_version_in_tx(
            self.conn, artifact_kind=kind, artifact_id=artifact_id, version_id=vid, reason=reason
        )
        return vid


@contextmanager
def writing(store: Any) -> Iterator[Writer]:
    with store.immediate_transaction() as conn:
        yield Writer(store, conn)


def adopted(store: Any, kind: str) -> dict[str, Any]:
    """某一种类当前采用的成果内容，按对象号。"""
    return {k: v.content for k, v in store.list_adopted_artifacts(artifact_kind=kind).items()}


def order_status(store: Any, order_id: str) -> str | None:
    """这张单现在的状态，没有这张单交回空。一趟要问上千次，不把整张单连材料一起读出来。"""
    row = store.conn.execute("SELECT status FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
    return None if row is None else str(row[0])


def basis(images: list[str], **given: Any) -> dict[str, Any]:
    """派工单的依据只记这一张实际给了什么：哪几张图、哪几份成果（种类＝对象号）。

    不写的话每张单都抄一份全书清单，几百页的书库会随页数的平方涨，每一步都越办越慢。
    """
    return {"basis_original_ids": list(images),
            "basis_artifact_keys": [("page_manifest", BOOK_ID), *((k, x) for k, ids in given.items() for x in ids)]}


def ancestors(segments: dict[str, Any], segment_id: str) -> list[str]:
    """一段自己和它拆并以前的旧号，一路追到头；近的在前。segments 是全书现在采用的各段，由调用的人取一次。"""
    out = [segment_id]
    for sid in out:
        out += [x for x in segments.get(sid, {}).get("derived_from", []) if x not in out]
    return out


def manifest_pages(store: Any) -> list[dict[str, Any]]:
    rec = store.get_adopted_artifact(BOOK_ID, artifact_kind="page_manifest")
    if rec is None:
        raise DraftCheckError("还没有应办页单")
    return rec.content["pages"]


def page_ids(store: Any) -> list[str]:
    return [p["page_id"] for p in manifest_pages(store)]


def pair_of(pages: list[str], page_id: str) -> list[str]:
    """本页和后一页；末页只有本页。"""
    i = pages.index(page_id)
    return pages[i : i + 2]


def transcripts(store: Any) -> dict[str, Any]:
    """页号 → 采用的照录成果；没办成的页没有。"""
    found = store.list_adopted_artifacts(artifact_kind="transcribe")
    return {pid: found[pid] for pid in page_ids(store) if pid in found}


def dropped_by_reader(store: Any) -> list[str]:
    """交付以后读者删去的段：退役了，留底可以退回来，它占的照录块算有去处。"""
    actions = adopted(store, "revision").values()
    return max(actions, key=lambda a: a["number"]).get("dropped", []) if actions else []


def skipped_refs(store: Any, dropped: list[str] | None = None) -> list[dict[str, Any]]:
    """没有放进正文的照录块：略过的，和读者删去的段里的。dropped 不给就取现在记着的。"""
    refs = [b["source_ref"] for b in adopted(store, "skipped_block").values()]
    for sid in dropped_by_reader(store) if dropped is None else dropped:
        body = SegmentBody.from_content(store.get_adopted_artifact(sid, artifact_kind="segment").content)
        refs += [u.to_dict() for u in body.source_blocks]
    return refs


def shared_notes(store: Any) -> dict[str, str]:
    """识书记下的、分开读每一页时要共同知道的事和难处，给逐页办的人参考；没识成、没写的不带这一项。"""
    rec = store.get_adopted_artifact(BOOK_ID, artifact_kind="scout")
    lines = [f"{n['text']}（见 {'、'.join(n['pages']) or '没有写页号'}）" for k in ("notes", "troubles") for n in rec.content[k]] if rec else []
    return {"book_notes": "\n".join(lines)} if lines else {}


def next_number(ids: Any, prefix: str) -> int:
    nums = [int(x[len(prefix):]) for x in ids if x.startswith(prefix) and x[len(prefix):].isdigit()]
    return max(nums, default=0) + 1


def next_doubt_number(store: Any) -> int:
    ids = [c["doubt_id"] for c in adopted(store, "program_doubt").values()]
    for group in adopted(store, "doubt_group").values():
        ids += [r["doubt_id"] for r in group["source_refs"]]
    return next_number(ids, "Q")


class Draft:
    """读进内存的当前底本：全书次序和各段内容。改动先改内存，最后一次写回。"""

    def __init__(self, store: Any) -> None:
        self.pages = page_ids(store)
        order = store.get_adopted_artifact(BOOK_ID, artifact_kind="segment_order")
        if order is None:
            raise DraftCheckError("还没有底本")
        self.order: list[str] = list(order.content["segment_ids"])
        self.segments: dict[str, dict[str, Any]] = adopted(store, "segment")
        self._printed: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {}

    def body(self, segment_id: str) -> SegmentBody:
        return SegmentBody.from_content(self.segments[segment_id])

    def set_body(self, segment_id: str, body: SegmentBody) -> None:
        self.segments[segment_id] = {**self.segments[segment_id], **body.to_content()}

    def active(self, segment_id: str) -> bool:
        seg = self.segments.get(segment_id)
        return seg is not None and not seg["retired"]

    def pages_of(self, segment_id: str) -> list[str]:
        """这一段印在哪几页。段换了内容就是另一份字典，记着的那份跟着作废。"""
        seg = self.segments[segment_id]
        known = self._printed.get(segment_id)
        if known is None or known[0] is not seg:
            known = self._printed[segment_id] = (seg, self.body(segment_id).pages(self.pages))
        return list(known[1])

    def on_pages(self, wanted: list[str]) -> list[str]:
        """全书次序里沾到这几页的段号。"""
        keep = set(wanted)
        return [s for s in self.order if keep.intersection(self.pages_of(s))]

    def incoming(self) -> dict[str, list[list[str]]]:
        """段号 → 别处指着它的归属和注号。"""
        out: dict[str, list[list[str]]] = {}
        for sid in self.order:
            seg = self.segments[sid]
            for target in seg["belongs_to"]:
                out.setdefault(target, []).append(["归属", sid])
            for target in dict.fromkeys(NOTE_MARKER_RE.findall(seg["text"])):
                out.setdefault(target, []).append(["注号", sid])
        return {k: sorted(v) for k, v in out.items()}

    def check(self, transcripts: dict[str, Any], skipped: list[dict[str, Any]]) -> None:
        """装完、落完、交件前都核这一遍：次序不重不漏，没有指向旧号的链接，每一块正好有一个去处。

        transcripts：页号 → 这一页采用的照录成果；skipped：略过块的来源。过不了点名是哪一页。
        """
        if len(set(self.order)) != len(self.order):
            raise DraftCheckError(f"全书次序里有重复的段：{sorted({s for s in self.order if self.order.count(s) > 1})}")
        for sid in self.order:
            if not self.active(sid):
                raise DraftCheckError(f"全书次序里有退役或不存在的段 {sid}")
        listed = set(self.order)
        lost = [s for s in self.segments if self.active(s) and s not in listed]
        if lost:
            raise DraftCheckError(
                "全书次序漏了段：" + "；".join(f"{s}（第 {self.pages_of(s)[0]} 页）" for s in lost))
        used = Counter((r["page_id"], r["transcribe_version_id"], r["label"]) for r in skipped)
        for sid in self.order:
            seg = self.segments[sid]
            used.update((r.page_id, r.transcribe_version_id, r.label) for r in self.body(sid).source_blocks)
            links = seg["belongs_to"] + [n for n in NOTE_MARKER_RE.findall(seg["text"]) if n in self.segments]
            stale = [x for x in links if x not in listed]
            if stale:
                raise DraftCheckError(f"第 {self.pages_of(sid)[0]} 页的段 {sid} 还指着不在底本里的段 {stale}")
        for pid, rec in transcripts.items():
            for blk in rec.content["blocks"]:
                count = used.pop((pid, rec.version_id, blk["label"]), 0)
                if count != 1:
                    raise DraftCheckError(f"第 {pid} 页的照录块 {blk['label']} 应正好装进一次，实为 {count} 次")
        if used:
            raise DraftCheckError(f"底本里有照录成果中没有的块：{sorted(used)}")

    def note_targets(self) -> dict[tuple[str, str], list[str]]:
        """（原注印在哪一页, 印刷注号）→ 段号。"""
        out: dict[tuple[str, str], list[str]] = {}
        for sid in self.order:
            seg = self.segments[sid]
            if seg["role"] == "原注" and seg["note_no"]:
                page = self.body(sid).unit_pages[0]
                out.setdefault((page, seg["note_no"]), []).append(sid)
        return out

    def view(self, segment_ids: list[str]) -> list[dict[str, Any]]:
        """给模型看的底本部分。"""
        return [
            {
                "segment_id": s,
                "role": self.segments[s]["role"],
                "text": self.segments[s]["text"],
                "note_no": self.segments[s]["note_no"],
                "belongs_to": list(self.segments[s]["belongs_to"]),
                "pages": self.pages_of(s),
            }
            for s in segment_ids
        ]


def seam_ends(draft: Draft, seam: dict[str, Any]) -> tuple[str | None, str | None]:
    """一道没接上的骑缝，两头现在各是哪一段；认不出唯一一段的交回空。

    先看照录把号落在哪一块：那一块还在段的那一头、身份也对，就是它。再看接续观察抄下的那几个字：
    那一页那种身份的段里，正好一段以它收尾（或开头）。两样说的不是同一段，就算认不出。字要一个不差，不找相近的。
    """
    def end(page: str, role: str, words: str, ref: dict[str, Any] | None, tail: bool) -> str | None:
        words, found = " ".join(words.split()), set()
        for sid in draft.order:
            seg = draft.segments[sid]
            if seg["role"] != role or draft.pages_of(sid)[-1 if tail else 0] != page:
                continue
            unit = draft.body(sid).units[-1 if tail else 0]
            text = " ".join(seg["text"].split())
            if (ref is not None and isinstance(unit, BlockSourceRef) and unit.to_dict() == ref) or (
                    words and (text.endswith(words) if tail else text.startswith(words))):
                found.add(sid)
        return found.pop() if len(found) == 1 else None

    return (end(seam["prev_page_id"], seam["prev_role"], seam["prev_tail"], seam.get("prev_block_ref"), True),
            end(seam["next_page_id"], seam["next_role"], seam["next_head"], seam.get("next_block_ref"), False))


class Desk:
    """派一轮单子开头读一遍的底本和页面情况。派单只添单子、不动底本，这一轮里就不用每张单重读全书。"""

    def __init__(self, store: Any) -> None:
        self.draft = Draft(store)
        self.images = {p["page_id"]: str(p["page_image_original_id"]) for p in manifest_pages(store)}
        self.progress = adopted(store, "page_progress")
        self.skipped = dict(sorted(adopted(store, "skipped_block").items()))
        self.seams = [s for _, s in sorted(adopted(store, "seam").items())]
        self.notes = shared_notes(store)
        self.duty: set[str] | None = None  # 这一趟准办的页；空的不另限

    def later(self, page_id: str) -> list[str]:
        """后一页没有正文（空白、整页插图、只有页眉一类）时，再往后翻到有正文的那一页为止，交回后一页以后的那几页。

        正文和注会隔着这样的页接下去。翻不到、翻得太远，或者中间的页不归这一趟办，就不翻。
        """
        kinds = [self.progress.get(p, {}).get("page_content_kind") for p in self.draft.pages]
        at = here = self.draft.pages.index(page_id)
        if kinds[here] != "有内容":
            return []
        while (at := at + 1) < len(kinds) and kinds[at] in NO_TEXT_KINDS:
            if at - here > LOOK_PAST or (self.duty is not None and self.draft.pages[at] not in self.duty):
                return []
        return self.draft.pages[here + 2:at + 1] if at < len(kinds) and kinds[at] == "有内容" else []

    def later_material(self, page_id: str) -> dict[str, Any]:
        later = self.later(page_id)
        return {"later_pages": [{"page_id": p, "image": self.images[p]} for p in later]} if later else {}

    def skipped_view(self, pages: Any) -> list[dict[str, str]]:
        """给模型看的略过内容：印在哪一页、哪个位置、什么字；程序自己的来源号不给。复看已经插回来的不再列，免得又当成漏的。"""
        back = {(u.page_id, " ".join(self.draft.segments[s]["text"].split())) for s in self.draft.on_pages(list(pages))
                for u in self.draft.body(s).units if isinstance(u, InsertUnit)}
        return [{"page_id": s["source_ref"]["page_id"], "pos": s["pos"], "text": s["text"]} for s in self.skipped_on(pages).values()
                if (s["source_ref"]["page_id"], " ".join(s["text"].split())) not in back]

    def skipped_on(self, pages: Any) -> dict[str, Any]:
        return {k: s for k, s in self.skipped.items() if s["source_ref"]["page_id"] in pages}


def quote_range(text: str, quote: str) -> tuple[int, int] | None:
    """引文在段里正好出现一次时的范围；空、找不到、出现两次都交回 None。"""
    if not quote:
        return None
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return start, start + len(quote)


def pages_in_range(body: SegmentBody, start: int, end: int) -> list[str]:
    """[start, end) 这些字印在哪几页（接缝添的空格不算）。"""
    return list(
        dict.fromkeys(src.page_id for s, e, src in body.spans() if src is not None and s < end and start < e)
    )


def place_signature(
    draft: Draft, segment_id: str | None, quote: str, incoming: dict[str, list[list[str]]]
) -> dict[str, Any] | None:
    """一处地方的样子：文字、来源和有关的归属、接法、注号。说不清是哪一处的交回 None。"""
    if not segment_id or not draft.active(segment_id):
        return None
    body = draft.body(segment_id)
    rng = quote_range(body.text, quote)
    if rng is None:
        return None
    start, end = rng
    seg = draft.segments[segment_id]
    sources = [
        [max(s, start) - start, min(e, end) - start, src.source_kind, src.page_id,
         src.transcribe_version_id, src.block_label, src.decision_id]
        for s, e, src in body.spans()
        if src is not None and s < end and start < e
    ]
    return {
        "segment_id": segment_id,
        "quote": quote,
        "sources": sources,
        "belongs_to": list(seg["belongs_to"]),
        "note_no": seg["note_no"],
        "incoming": incoming.get(segment_id, []),
        "joins": [[s.seam_id, s.join_mode] for s in body.seams],
        "notes": NOTE_MARKER_RE.findall(quote),
        "gaps": GAP_MARKER_RE.findall(quote),
    }
