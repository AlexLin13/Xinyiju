"""翻译办到哪里，全从事实算。封存的底本、同版核对、单号和轮号、每段办到哪一步、四种没办成的。

不另存进度。每次都从派工单、译文成果、校对疑问、复看结论、落笔记录现算，自己只读书库，
不建派工器；只有封存底本那一次写库。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable

from . import d_draft as d
from . import commission, e_apply, e_names, r_state
from .config import PageImageConfig
from .d_deliver import _KINDS as _PINNED_KINDS
from .d_deliver import _PROOFREAD_DONE, NOT_ASKED, check_draft, read_snapshot
from .e_batch import reading_order, segments_without_text
from .e_formats import CANDIDATE
from .front_formats import bare_words, only_a_title, outline_breaks, outline_parents
from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .registry import NAME_DOUBT, PROCESS_REGISTRY, WorkUnit
from .storage import TERMINAL_ORDER_STATUSES

TRANSLATE, COPYEDIT, REVIEW, RETRANSLATE, RECHECK, REVIEW_AGAIN = "翻译", "校对", "复看", "重译", "补查", "再复看"
MERGE, RENAME = "归并译名", "改名复看"  # 轮间补名：每轮译完归并一次；译名换过的，轮界上找旧译法复看
READ, READ_REVIEW, READ_RETRANSLATE, READ_RECHECK, READ_REVIEW_AGAIN = "通读", "通读复看", "通读重译", "通读补查", "通读再复看"
# 单号、轮号、用哪道工序只在这里定；1 至 10 轮归读页。照办的先后排，归并和改名复看可能办几回
ROUNDS: dict[str, int] = {
    TRANSLATE: 11, MERGE: 51, RENAME: 52, COPYEDIT: 12, REVIEW: 13, RETRANSLATE: 14, RECHECK: 15, REVIEW_AGAIN: 16,
    READ: 61, READ_REVIEW: 62, READ_RETRANSLATE: 63, READ_RECHECK: 64, READ_REVIEW_AGAIN: 65,
}
PROCESSES: dict[str, str] = {
    TRANSLATE: "translate", MERGE: "name_merge", RENAME: "translation_review", COPYEDIT: "copyedit",
    REVIEW: "translation_review", RETRANSLATE: "translate", RECHECK: "copyedit", REVIEW_AGAIN: "translation_review",
    READ: "read_through", READ_REVIEW: "translation_review", READ_RETRANSLATE: "translate", READ_RECHECK: "copyedit",
    READ_REVIEW_AGAIN: "translation_review",
}
_PREFIXES = {TRANSLATE: "tl_", COPYEDIT: "ce_", REVIEW: "tv1_", RETRANSLATE: "rt_", RECHECK: "ce2_", REVIEW_AGAIN: "tv2_",
             MERGE: "mg_", RENAME: "nr_", READ: "rd_", READ_REVIEW: "tv3_", READ_RETRANSLATE: "rt2_", READ_RECHECK: "ce3_",
             READ_REVIEW_AGAIN: "tv4_"}
# 翻译只认自己的轮号；识书、分趟读页、定名、注释导读、改书用别的号
IN_THIS_STAGE = f"round_no IN ({', '.join(map(str, ROUNDS.values()))})"
REVIEW_KINDS = {1: REVIEW, 2: REVIEW_AGAIN}
REVIEWS_OF = {REVIEW: COPYEDIT, REVIEW_AGAIN: RECHECK, READ_REVIEW: READ, READ_REVIEW_AGAIN: READ_RECHECK}  # 复看单 → 疑问出自哪种单
LAST_REVIEWS = (REVIEW_AGAIN, READ_REVIEW_AGAIN)  # 再要求整段重译也不发了
ALL_REVIEWS = (*REVIEWS_OF, RENAME)
RETRANSLATES = (RETRANSLATE, READ_RETRANSLATE)
_LINE = tuple(k for k in ROUNDS if k not in (MERGE, RENAME))  # 一轮接一轮的正线


@dataclass(frozen=True)
class Pass:
    """把译稿查一遍的整套：送查、复看、要整段重译的重译、补查一次、再复看。校对和通读走的是同一套。"""

    check: str
    review: str
    retranslate: str
    recheck: str
    review_again: str


PROOF = Pass(COPYEDIT, REVIEW, RETRANSLATE, RECHECK, REVIEW_AGAIN)
READING = Pass(READ, READ_REVIEW, READ_RETRANSLATE, READ_RECHECK, READ_REVIEW_AGAIN)
_RETRANSLATED_AFTER = {p.review: p.retranslate for p in (PROOF, READING)}
REVIEW_BEFORE = {p.retranslate: p.review for p in (PROOF, READING)}  # 重译单 → 哪一次复看要的

DONE, UNFINISHED, UNTRANSLATED, NO_TEXT, LEFT_OUT = "译成", "没校完", "没译成", "无文字", "不译"

_PIN_NAMES = {
    "skipped_block": "略过块", "gap": "缺口", "seam": "骑缝", "boundary_status": "页界", "page_progress": "页面情况",
    "apply_record": "读页落笔记录", "doubt_group": "疑问归并", "program_doubt": "程序记的疑问",
}
TOO_LONG = "太长，装不下"  # 通读单预先算过装不下、作罢时写的原因，开头是这几个字
_NO_SEGMENT_OK = ("空白", "只有略过内容", "挂账", NOT_ASKED)


class DraftChanged(RuntimeError):
    """底本和封存的那一版不一样；文字里说差在哪里。"""


class NotSettled(RuntimeError):
    """还有没派的、没落笔的或没有交代的单子。"""


class FactsBroken(RuntimeError):
    """收下的成果取不出来，或者记录和库里的事实对不上。"""


def settled_elsewhere(store: Any) -> frozenset[str]:
    """翻译时不译的段：定名时译好的题名，读者定了不译的。"""
    return frozenset(commission.settled_titles(store)) | commission.left_out(store)


def batch_rules(store: Any, snapshot: dict[str, Any]) -> dict[str, Any]:
    """分批时要守的：哪些段不在这里译，从哪里起另起一批，图说搭不搭车。没有委托的书照从前的分法。"""
    c = commission.current(store)
    if c is None or c["stage"] != commission.TRANSLATING:
        return {"leave_out": settled_elsewhere(store), "breaks": frozenset(), "ride": False}
    return {"leave_out": settled_elsewhere(store), "breaks": batch_breaks(store, snapshot, commission.set_aside(store)),
            "ride": chapters_known(store) and not _figures_sent_alone(store, snapshot)}


def chapters_known(store: Any) -> bool:
    """章界有没有依据：通书逐章认过。没有的书，图说照旧单派，复看也不两组合一张。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
    return rec is not None and "chapters" in rec.content


def _figures_sent_alone(store: Any, snapshot: dict[str, Any]) -> bool:
    """这本书的图说早已照从前的分法一条一张派出去了。照新分法派的，搭上车的那几批先开，材料里看得出。"""
    figures = [s["segment_id"] for s in snapshot["segments"] if s["role"] == "图"]
    return any(d.order_status(store, order_id(TRANSLATE, sid)) is not None for sid in figures) and store.conn.execute(
        "SELECT 1 FROM work_orders WHERE round_no = ? AND INSTR(step_materials_json, '\"figure_context\"') LIMIT 1", (ROUNDS[TRANSLATE],)).fetchone() is None


def batch_breaks(store: Any, snapshot: dict[str, Any], aside: Iterable[str]) -> frozenset[str]:
    """从哪些段起要另起一批：起章的题名，和收在书末的各段。报价和真分批都从这里取。"""
    return frozenset(chapter_starts(store, snapshot)) | frozenset(aside)


# --- 目录和章界 ---

HEADING = "段首题名"  # 印在一段开头、后面接着正文的题名，译法记在译名表里，适用范围写这几个字
LEVEL_MARK = " › "


@dataclass(frozen=True)
class _Titles:
    """通书说的题名关系，照现在的底本认过一遍。order 是全部题名段，head 是段首兼着的那几个字，starts 是起章的段。"""

    order: tuple[str, ...]
    parents: dict[str, str]
    head: dict[str, str]
    starts: frozenset[str | None]


def _titles(store: Any, snapshot: dict[str, Any]) -> _Titles:
    """通书以后拆过、并过的段照来源认；说的层级现在套不上的，那一条不作数，不拿它硬排。"""
    by_id = {s["segment_id"]: s for s in snapshot["segments"]}
    titles = [sid for sid, s in by_id.items() if s["role"] == "标题" and s["text"].strip()]
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
    if rec is None or "chapters" not in rec.content:  # 没有通书，或者旧通书没有说起章：照从前逢标题就断
        return _Titles(tuple(titles), dict.fromkeys(titles, ""), {}, frozenset(titles))
    segments = d.adopted(store, "segment")
    family = {sid: d.ancestors(segments, sid) for sid in by_id}
    home: dict[str, str] = {}  # 通书看到的段 → 现在是哪一段；拆开了的认排在最前的
    for sid, olds in family.items():
        for old in olds:
            home.setdefault(old, sid)

    starts = {home.get(old) for old in rec.content["chapters"]}
    basis = {(x["artifact_kind"], x["artifact_id"]): x["version_id"] for x in rec.basis_versions["adopted_artifacts"]}
    seen_version = basis.get(("segment_order", d.BOOK_ID))
    if seen_version is not None:
        seen = set(store.get_artifact_by_version_id(seen_version).content["segment_ids"])
        starts |= {sid for sid in titles if not seen.intersection(family[sid])}  # 通书以后才补抄进来的题名它没见过，当新的一章

    said, head = {}, {}
    for row in rec.content.get("outline", ()):
        sid, up = home.get(row["segment_id"]), home.get(row["parent"], "")
        if sid is None:
            continue
        if row["text"]:
            text = _heading_now(store, basis.get(("segment", row["segment_id"])), row, by_id[sid])
            if text is None:
                continue
            if by_id[sid]["role"] != "标题" or not only_a_title(by_id[sid]["text"], text):
                head.setdefault(sid, text)
        if up or not row["parent"]:
            said.setdefault(sid, up)
    plain = set(titles)
    order = [sid for sid in by_id if sid in head or sid in plain]
    at = {sid: i for i, sid in enumerate(order)}
    said = {sid: up for sid, up in said.items() if sid in at and (not up or at.get(up, len(at)) < at[sid])}
    while broken := [sid for sid in outline_breaks(order, outline_parents(order, said)) if sid in said]:
        del said[broken[0]]
    parents = outline_parents(order, said)
    for sid in [x for x in starts if x in parents]:  # 一章归在一卷下面，那一卷的题名也从自己起，不留在前一章的末尾
        while sid := parents[sid]:
            starts.add(sid)
    return _Titles(tuple(order), parents, head, frozenset(starts))


def _heading_now(store: Any, seen_version: int | None, row: dict[str, Any], segment: dict[str, Any]) -> str | None:
    """通书指的段首那几个字，现在怎样写。对校改过字的，照改动挪；认不出题名到哪里为止的交回空，不猜。"""
    head, text = row["text"], segment["text"]
    if text.startswith(head):
        return head
    rec = None if seen_version is None or segment["segment_id"] != row["segment_id"] else store.get_artifact_by_version_id(seen_version)
    if rec is None or not rec.content["text"].startswith(head):
        return None
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, rec.content["text"], text, autojunk=False).get_opcodes():
        if i1 < len(head) <= i2 and (tag == "equal" or len(head) == i2):
            found = text[:j2 - (i2 - len(head)) if tag == "equal" else j2]
            return found if bare_words(found) else None
    return None


def outline(store: Any, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """全书的目录，照原书次序一个题名一项。要目录、要章的地方都从这里取，不自己挑标题段。

    segment_id：题名在哪一段；parent：归在哪个题名下面，最上一级是空串；level：第几级，最上一级是 0。
    text：中文题名，还没有定的是空串；source_text：原文题名。两样都不带记号，要带注号、缺口样子的照 segment_id 自己取。
    whole：整段就是题名。假的是段首兼着题名，题名只有 source_text 那几个字，整段还要照译，不能拿 text 当那一段的译文。
    kind：起章，或者题名。
    通书没有说层级的，全部平列；旧书也是。
    """
    found = _titles(store, snapshot)
    source = {s["segment_id"]: s for s in snapshot["segments"]}
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    table = rec.content if rec is not None else {"titles": [], "names": []}
    fixed = {t["segment_id"]: t["text"] for t in table["titles"]}
    heads = {n["source"]: n["translation"] for n in table["names"] if n["scope"] == HEADING}
    out: list[dict[str, Any]] = []
    level = {"": -1}
    for sid in found.order:
        head, up = found.head.get(sid), found.parents[sid]
        if head is None:
            done = store.get_adopted_artifact(sid, artifact_kind="translation")
            words = fixed.get(sid, "") if done is None else done.content["translation"]
        else:
            words = heads.get(bare_words(head), "")
        level[sid] = level[up] + 1
        out.append({"segment_id": sid, "parent": up, "level": level[sid], "text": GAP_MARKER_RE.sub("", NOTE_MARKER_RE.sub("", words)),
                    "source_text": bare_words(source[sid]["text"] if head is None else head), "whole": head is None,
                    "kind": "起章" if sid in found.starts else "题名"})
    return out


def chapter_starts(store: Any, snapshot: dict[str, Any]) -> list[str]:
    """从哪些段起是新的一章，照全书次序。

    照通书认定的起章题名；拆过、并过的段照来源认。通书以后才补抄进来的题名它没见过，当新的一章。
    旧通书没有这一项，或者没有通书的，照从前逢标题就断。
    """
    starts = _titles(store, snapshot).starts
    return [s["segment_id"] for s in snapshot["segments"] if s["segment_id"] in starts]


def chapters(store: Any, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """全书分章，照次序盖住全部段。头一章以前的归在一起；全书末尾收在书末的那一部分，不算进最后一章。

    title 是中文题名；这一章归在哪一卷、哪一编下面，连上面的题名一起写，各卷里同名的章才分得开。
    """
    order = [s["segment_id"] for s in snapshot["segments"]]
    aside = commission.set_aside(store)
    last = max((i for i, sid in enumerate(order) if sid not in aside), default=-1)
    cut = {*chapter_starts(store, snapshot), *order[last + 1:last + 2]}
    nodes = {n["segment_id"]: n for n in outline(store, snapshot)}

    def title(sid: str) -> str:
        node, words = nodes.get(sid), []
        while node is not None:
            words.insert(0, node["text"])
            node = nodes.get(node["parent"])
        return LEVEL_MARK.join(filter(None, words)) if words and words[-1] else ""

    out: list[dict[str, Any]] = []
    for sid in order:
        if not out or sid in cut:
            out.append({"lead": sid, "title": title(sid), "segment_ids": []})
        out[-1]["segment_ids"].append(sid)
    return out


def order_id(kind: str, key: str) -> str:
    """key 是领头段号；整段重译的单是那一段自己；归并的单是哪一轮译的，改名复看前面加上改到哪一条，通读是第几份。"""
    return f"{_PREFIXES[kind]}{key}"


# --- 封存底本、同版核对 ---


def sealed_version(store: Any) -> int | None:
    """封存的是哪一版底本快照；还没封存就是空。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="translation_basis")
    return None if rec is None else rec.content["snapshot_version_id"]


def seal_draft(store: Any, snapshot_version_id: int) -> None:
    """派第一张翻译以前封存一次，以后不改。"""
    with d.writing(store) as w:
        sealed = sealed_version(store)
        if sealed == snapshot_version_id:
            return
        if sealed is not None:
            raise DraftChanged(f"翻译用的底本已经封存为版本 {sealed}，不能改用版本 {snapshot_version_id}")
        rec = store.get_artifact_by_version_id(snapshot_version_id)
        if rec is None or rec.artifact_kind != "draft_snapshot":
            raise DraftChanged(f"版本 {snapshot_version_id} 不是交出的底本，不能封存")
        w.save("translation_basis", d.BOOK_ID, {"snapshot_version_id": snapshot_version_id}, "seal_draft")


def compare_with_current(store: Any, snapshot_version_id: int) -> None:
    """现在各样成果采用的版本，和这份快照钉住的逐项比。没进全书次序的段，不是退役的也算变了。"""
    pinned = _snapshot_content(store, snapshot_version_id)
    if pinned is None:
        raise DraftChanged(f"封存的底本版本 {snapshot_version_id} 取不出来")

    def current(kind: str) -> dict[str, int]:
        rows = store.conn.execute(
            "SELECT artifact_id, version_id FROM adopted_versions WHERE artifact_kind = ?", (kind,)
        ).fetchall()
        return {r["artifact_id"]: int(r["version_id"]) for r in rows}

    segments = {
        sid: v for sid, v in current("segment").items()
        if sid in pinned["segment_versions"] or not store.get_artifact_by_version_id(v).content["retired"]
    }
    now = {"manifest_version_id": current("page_manifest").get(d.BOOK_ID),
           "segment_order_version_id": current("segment_order").get(d.BOOK_ID), "segment_versions": segments,
           **{key: current(kind) for key, kind in _PINNED_KINDS}}
    if said := _differences(store, pinned, now):
        raise DraftChanged(f"封存以后底本变了：{said}")


def _snapshot_content(store: Any, version_id: Any) -> dict[str, Any] | None:
    rec = store.get_artifact_by_version_id(version_id) if isinstance(version_id, int) else None
    return rec.content if rec is not None and rec.artifact_kind == "draft_snapshot" else None


def _differences(store: Any, pinned: dict[str, Any], now: dict[str, Any]) -> str:
    """两份底本钉住的版本差在哪里：哪一样、哪个对象、原来第几版、现在第几版。一样就是空串。"""
    def nth(version_id: int) -> str:
        rec = store.get_artifact_by_version_id(version_id)
        return f"第 {rec.version_no} 版" if rec is not None else "取不出来的一版"

    said: list[str] = []

    def compare(name: str, a: int | None, b: int | None, more: str = "") -> None:
        if a == b:
            return
        if a is None:
            said.append(f"{name}（封存时没有，现在是{nth(b)}）{more}")
        else:
            said.append(f"{name}（封存的是{nth(a)}，现在{'没有了' if b is None else '是' + nth(b)}）{more}")

    compare("应办页单", pinned["manifest_version_id"], now["manifest_version_id"])
    a, b = pinned["segment_order_version_id"], now["segment_order_version_id"]
    if a != b:
        before, after = ([] if v is None else store.get_artifact_by_version_id(v).content["segment_ids"] for v in (a, b))
        compare("全书次序", a, b, _order_difference(before, after))
    for key, name in [("segment_versions", "段"), *((key, _PIN_NAMES[kind]) for key, kind in _PINNED_KINDS)]:
        for k in sorted(pinned[key].keys() | now[key].keys()):
            compare(f"{name} {k}", pinned[key].get(k), now[key].get(k))
    return "；".join(said[:10]) + (f"；等等，共 {len(said)} 处" if len(said) > 10 else "")


def _order_difference(before: list[str], after: list[str]) -> str:
    added = [s for s in after if s not in set(before)]
    lost = [s for s in before if s not in set(after)]
    if added or lost:
        said = [f"第 {after.index(s) + 1} 个位置多了 {s}" for s in added] + [f"少了 {s}" for s in lost]
        return "，".join(said)
    for i, (a, b) in enumerate(zip(before, after), start=1):
        if a != b:
            return f"第 {i} 个位置原来是 {a}，现在是 {b}"
    return "段和先后都一样，只是另存了一版"


def check_same_draft(store: Any, page_config: PageImageConfig, *, recheck_pages: bool) -> dict[str, Any]:
    """现在的底本还是封存的那一版才放行，交回封存那一版。recheck_pages：版本对上以后，再把页图从原件重核一遍。

    交付以后读者改过原文的，和改完当时钉下的那一版比；翻译关的依据仍是封存那一版。
    """
    sealed = sealed_version(store)
    if sealed is None:
        raise NotSettled("还没有封存翻译用的底本")
    compare_with_current(store, r_state.read(store).draft_version_id or sealed)
    if recheck_pages:
        check_draft(store, page_config)
    return read_snapshot(store, sealed)


def check_obtained_draft(store: Any, snapshot: dict[str, Any]) -> None:
    """这次真正取到手的那一份，照应办页单逐页核，再和封存的版本逐项比。没封存过的，和最近交出的那版比。"""
    try:
        _check_obtained(store, snapshot)
    except (KeyError, TypeError, AttributeError) as exc:
        raise DraftChanged(f"取到的底本残缺，读不下去：{exc!r}") from exc


def _check_obtained(store: Any, snapshot: dict[str, Any]) -> None:
    want = read_snapshot(store, sealed_version(store))
    if snapshot["snapshot_version_id"] != want["snapshot_version_id"]:
        got_content = _snapshot_content(store, snapshot["snapshot_version_id"])
        said = "库里没有这一版" if got_content is None else _differences(
            store, _snapshot_content(store, want["snapshot_version_id"]), got_content)
        raise DraftChanged(f"取到的底本是版本 {snapshot['snapshot_version_id']}，应当用版本 {want['snapshot_version_id']}：{said}")
    if snapshot["pages"] != want["pages"]:
        raise DraftChanged("取到的底本，应办页单和交出的不一样")
    numbers = {p["page_id"]: p["source_page_no"] for p in want["pages"]}
    filled = {p for s in snapshot["segments"] for p in s["pages"]}
    for page, number in numbers.items():
        if page not in filled and snapshot["page_progress"][page]["page_content_kind"] not in _NO_SEGMENT_OK:
            raise DraftChanged(f"取到的底本，第 {number} 页一段也没有，也没写明为什么")
        if snapshot["page_progress"][page] != want["page_progress"][page]:
            raise DraftChanged(f"取到的底本，第 {number} 页的页面记录和交出的不一样")

    got_ids = [s["segment_id"] for s in snapshot["segments"]]
    if repeated := [s for s, n in Counter(got_ids).items() if n > 1]:
        raise DraftChanged(f"取到的底本里段重了：{repeated}")
    got = {s["segment_id"]: s for s in snapshot["segments"]}
    for s in want["segments"]:
        sid, number = s["segment_id"], numbers[s["pages"][0]]
        if sid not in got:
            raise DraftChanged(f"取到的底本，第 {number} 页少了段 {sid}")
        if different := sorted(k for k in s.keys() | got[sid].keys() if s.get(k) != got[sid].get(k)):
            raise DraftChanged(f"取到的底本，第 {number} 页的段 {sid} 和交出的不一样：{different}")
    want_ids = [s["segment_id"] for s in want["segments"]]
    if got_ids != want_ids:
        raise DraftChanged(f"取到的底本，段的次序和交出的不一样：{_order_difference(want_ids, got_ids)}")
    if different := sorted(k for k in want.keys() | snapshot.keys() if want.get(k) != snapshot.get(k)):
        raise DraftChanged(f"取到的底本和交出的不一样：{different}")


# --- 派工单和各样成果 ---


@dataclass(frozen=True)
class Order:
    """库里的一张翻译派工单。"""

    kind: str
    key: str
    order_id: str
    status: str
    units: list[dict[str, Any]]
    remaining: frozenset[str]
    to_send: list[list[dict[str, Any]]]  # 真正会发出去的单位：还没办成的那些，拆过的另有两份
    materials: dict[str, Any]   # step1 的材料
    asked: dict[str, Any] | None  # 通读说过要查、还没有给的
    looked_up: tuple[dict[str, str], ...]  # 查了给它的段
    names_version: int | None   # 开单时用的是哪一版译名表；没有译名表的书为空
    reused_attempt: str | None = None  # 沿用了哪一次发送的回件
    too_long: bool = False             # 预先算过装不下、作罢没有发的

    @property
    def settled(self) -> bool:
        return self.status in TERMINAL_ORDER_STATUSES

    @property
    def unit_ids(self) -> list[str]:
        return [u["unit_id"] for u in self.units]

    @property
    def groups(self) -> list[str]:
        """这张单问的是哪几组的疑问；一组就是原来的一张单，号和它的单号后半一样。没有合过的只有自己一组。"""
        return list(dict.fromkeys(group_of(u.get("check_data", {}), self.key) for u in self.units)) or [self.key]


def group_of(check: dict[str, Any], key: str) -> str:
    """一条疑问归哪一组：两组合送的单子，每条的 check_data 里写明；没写的就是这张单自己。"""
    return check.get("group", key)


def batch_of(group: str) -> str:
    """一组疑问出自哪一批：改名复看的号前面还带着是哪一次换版，去掉。"""
    return group.rpartition("_")[2]


def listed_groups(units: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """两组合送时随材料写明的清单：每组是哪一批、问哪几条、能改哪几段。只有一组的不写。"""
    out: dict[str, dict[str, Any]] = {}
    for u in units:
        group = group_of(u.get("check_data", {}), key)
        mine = out.setdefault(group, {"batch": batch_of(group), "doubt_ids": [], "segment_ids": []})
        mine["doubt_ids"].append(u["unit_id"])
        if u["payload"]["segment_id"] not in mine["segment_ids"]:
            mine["segment_ids"].append(u["payload"]["segment_id"])
    return list(out.values()) if len(out) > 1 else []


@dataclass(frozen=True)
class Part:
    """一条结论（或一个没收到结论的疑问）在一段上的那一份，落笔记录就照这个一条一条记。"""

    apply_id: str
    segment_id: str
    seen_version_id: int
    doubt_ids: tuple[str, ...]
    decision_id: str | None
    decision_version_id: int | None
    ruling: e_apply.Ruling


@dataclass(frozen=True)
class Step:
    """下一步：what 是 派、落表、落笔、等、办完；keys 是要派的领头段号（或段号），等的时候是单号。"""

    what: str
    kind: str = ""
    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class SegmentState:
    state: str                          # 译成、没校完、没译成、无文字
    translation_version_id: int | None  # 正文用哪一版译文；没译成、无文字的为空
    reasons: tuple[str, ...]            # 没译成、没校完的原因
    versions: tuple[int, ...]           # 这一段历次译文的版本号


class _Change:
    """一条译名表换版的记录，带着前后两版表。"""

    def __init__(self, store: Any, content: dict[str, Any]) -> None:
        self.id, self.by, self.order_id = content["change_id"], content["by"], content["order_id"]
        self.after_version_id = content["after_version_id"]
        self.content = content
        self.before, self.after = (_table_at(store, content[f"{end}_version_id"]) for end in ("before", "after"))


def _table_at(store: Any, version_id: int) -> dict[str, Any]:
    rec = store.get_artifact_by_version_id(version_id)
    if rec is None or rec.artifact_kind != "name_table":
        raise FactsBroken(f"译名表版本 {version_id} 取不出来")
    return rec.content


class Facts:
    """这一刻库里的事实，一次读齐。只读。

    current：照派工单和落笔记录一路算下来，各段现在应当用哪一版译文。题名的译文跟着译名表走，另记在 titles。
    办完的单、译名表的每一版都留着，所以每次从头重放一遍，重开以后停在同一处。

    已经开出的单以库里存的为准，重放时只核事实：段和译文版本是当时该用的，模型的话出自回件，旧字真在那一版里，
    新译法出自那条换版记录。程序拟的问话、挑哪几处、分几份、怎样归堆，只在拟新单时用；以后改了，旧单照旧认得。
    """

    def __init__(self, store: Any, snapshot: dict[str, Any]) -> None:
        self.store = store = r_state.before(store)  # 交付以后读者改过的，由 r_state 重放接上，这里只算翻译关自己的
        self.segments: dict[str, dict[str, Any]] = {s["segment_id"]: s for s in snapshot["segments"]}
        self._at = {sid: i for i, sid in enumerate(self.segments)}
        self.snapshot = snapshot
        self.naming = commission.naming_materials(store)
        self.left_out = commission.left_out(store)
        self.late = commission.late_choices(store)
        self.aside = commission.set_aside(store)
        self._read_names()
        without_text = {*segments_without_text(snapshot), *self.left_out, *self.title_versions}
        self.texted = [sid for sid in self.segments if sid not in without_text]
        self.translations = store.list_versions_of(self.texted, artifact_kind="translation")
        self._versions = {r.version_id: r for rows in (*self.translations.values(), *self._title_rows.values()) for r in rows}
        self.decisions: dict[str, list[Any]] = {}
        for rec in store.list_adopted_artifacts(artifact_kind="translation_review").values():
            self.decisions.setdefault(rec.source_order_id, []).append(rec)
        try:
            self.records = e_apply.all_records(store)
        except e_apply.RecordError as exc:
            raise FactsBroken(str(exc)) from exc
        self.orders: dict[str, Order] = {}
        self._read_orders()
        for oid in self.records:
            order = self.orders.get(oid)
            if order is None or order.kind not in ALL_REVIEWS or not order.settled:
                raise FactsBroken(f"落笔记录指向不存在或尚未办完的复看单 {oid}")
        self.current: dict[str, int] = {}
        self._found: dict[str, list[dict[str, Any]]] = {}      # 单号 → 核过的疑问，一张只核一遍
        self._summed: dict[str, dict[str, list[int]]] = {}     # 汇总成果的种类 → 单号 → 每份几条，全书只读一遍
        self.lead_of: dict[str, str] = {}  # 段 → 它那一批的领头段；翻译单都有了交代才有

    # --- 译名表和题名 ---

    def _read_names(self) -> None:
        """译名表从确认报价起一版接一版，题名的译文跟着换；记录、表、译文三样对不上就停。"""
        store = self.store
        self.changes: list[_Change] = []       # 要在轮界上照着找旧译法的各次换版，照先后
        self.names_versions: list[int] = []    # 确认报价时的那一版，和以后的各版
        self._titles_at: list[dict[str, int]] = []  # 和上面一一对应：那时各题名用哪一版译文
        self._title_rows: dict[str, list[Any]] = {}
        self.title_versions: dict[str, int] = {}
        if not self.naming:
            return
        self.names_versions = [commission.names_at_start(store)]
        first = _table_at(store, self.names_versions[0])
        self._title_rows = store.list_versions_of([t["segment_id"] for t in first["titles"]], artifact_kind="translation")
        text_of = {r.version_id: r.content["translation"] for rows in self._title_rows.values() for r in rows}

        def check(titles: dict[str, int], table: dict[str, Any]) -> None:
            for t in table["titles"]:
                sid = t["segment_id"]
                if sid not in self.segments or text_of.get(titles.get(sid)) != t["text"]:
                    raise FactsBroken(f"题名 {sid} 的译文和确认过的译名表不一样")

        titles = {sid: rows[0].version_id for sid, rows in self._title_rows.items() if rows}
        check(titles, first)
        self._titles_at.append(titles)
        for content in commission.name_changes(store):
            change = _Change(store, content)
            if why := e_names.problem_of(content, change.before, change.after):
                raise FactsBroken(f"译名表的换版记录 {change.id} {why}")
            if change.after_version_id <= self.names_versions[0]:
                self.changes.append(change)  # 报价时改的：正文还没译，只有题名要回头看
                continue
            if content["before_version_id"] != self.names_versions[-1]:
                raise FactsBroken(f"译名表的换版记录 {change.id} 接不上前一版")
            for t in content["titles"]:
                if titles.get(t["segment_id"]) != t["before_version_id"]:
                    raise FactsBroken(f"译名表的换版记录 {change.id} 写的题名译文版本不对")
            titles = {**titles, **{t["segment_id"]: t["after_version_id"] for t in content["titles"]}}
            check(titles, change.after)
            self.changes.append(change)
            self.names_versions.append(change.after_version_id)
            self._titles_at.append(titles)
        if commission.adopted_version(store, "name_table") != self.names_versions[-1]:
            raise FactsBroken("译名表换了一版，却没有记录是谁改的、改了哪几条")
        self.title_versions = titles

    def table_at(self, names_version: int | None = None) -> dict[str, Any]:
        """那一版译名表；不说哪一版就是现在的。"""
        return _table_at(self.store, self.names_versions[-1] if names_version is None else names_version)

    def titles_at(self, names_version: int | None = None) -> dict[str, int]:
        if names_version is None or not self.names_versions:
            return self.title_versions
        return self._titles_at[self.names_versions.index(names_version)]

    def in_use(self, segment_id: str, names_version: int | None = None) -> int | None:
        """这一段重放到此刻用的是哪一版译文；题名看那时的译名表。"""
        return self.titles_at(names_version).get(segment_id, self.current.get(segment_id))

    def fixed_titles(self, names_version: int | None = None) -> set[str]:
        """读者定的题名，谁也不改。"""
        return {t["segment_id"] for t in self.table_at(names_version)["titles"] if t["by"] == e_names.READER} if self.names_versions else set()

    def _read_orders(self) -> None:
        rows = self.store.conn.execute(
            f"SELECT * FROM work_orders WHERE {IN_THIS_STAGE} ORDER BY round_no, order_id").fetchall()
        for row in rows:
            oid = row["order_id"]
            kind = next((k for k, n in ROUNDS.items() if n == row["round_no"]), "")
            key = oid[len(_PREFIXES[kind]):] if kind and oid.startswith(_PREFIXES[kind]) else ""
            if not self._known_key(kind, key) or row["process_name"] != PROCESSES[kind]:
                raise FactsBroken(f"翻译这一关里有不认得的派工单 {oid}")
            used = next((x["version_id"] for x in json.loads(row["basis_versions_json"])["adopted_artifacts"]
                         if (x["artifact_kind"], x["artifact_id"]) == ("name_table", d.BOOK_ID)), None)
            if self.names_versions and used not in self.names_versions:
                raise FactsBroken(f"派工单 {oid} 开单时用的译名表，不是确认过的那一版，也接不上以后的换版记录")
            remaining = json.loads(row["remaining_units_json"])
            parts = json.loads(row["split_parts_json"]) if row["split_parts_json"] else []
            materials, history = json.loads(row["step_materials_json"]), json.loads(row["step_history_json"] or "[]")
            order = Order(
                kind, key, oid, row["status"], json.loads(row["target_units_json"]),
                frozenset(u["unit_id"] for u in remaining), [remaining, *(p["units"] for p in parts)],
                materials.get("step1", {}), history[0]["payload"] if row["current_step"] == 2 and "step2" not in materials else None,
                tuple(materials.get("step2", {}).get("looked_up", ())), used if self.names_versions else None,
                (json.loads(row["reused_json"] or "{}")).get("source_attempt_id"),
                row["status"] == "voided" and (row["failure_reason"] or "").startswith(TOO_LONG),
            )
            self._check_sources(order)
            self.orders[oid] = order

    def _known_key(self, kind: str, key: str) -> bool:
        if kind == MERGE:
            return key in {str(ROUNDS[k]) for k in (TRANSLATE, *RETRANSLATES)}
        if kind == READ:
            return re.fullmatch(r"T\d{2,}", key) is not None
        if kind == RENAME:
            change, _, key = key.partition("_")
            if change not in {c.id for c in self.changes}:
                return False
        return key in self.segments

    def _check_sources(self, order: Order) -> None:
        """已经开出的单，原文也得是封存的那一版。"""
        if order.kind in (MERGE, READ):  # 归并的原文片段、通读的译文，重放到那一步时连同别的一起核
            return
        shown = [(m["segment_id"], m["source_text"]) for name in ("prev_context", "next_context", "segments")
                 for m in order.materials.get(name, [])]
        shown += [(m["segment_id"], m["source_text"]) for f in order.materials.get("figure_context", []) for m in (*f["prev"], *f["next"])]
        if order.kind not in ALL_REVIEWS:
            shown += [(u["unit_id"], u["payload"]["source_text"]) for u in order.units]
            for u in order.units:
                seg = self.segments.get(u["unit_id"])
                if seg is None or u.get("check_data", {}).get("segment_version_id") != seg["version_id"]:
                    raise FactsBroken(f"派工单 {order.order_id} 里的段 {u['unit_id']} 不是封存的那一版原文")
        for sid, text in shown:
            if sid not in self.segments or self.segments[sid]["text"] != text:
                raise FactsBroken(f"派工单 {order.order_id} 给出的段 {sid} 的原文，和封存的底本不一样")

    # --- 查 ---

    def in_order(self, segment_ids: Iterable[str]) -> list[str]:
        return sorted(segment_ids, key=self._at.__getitem__)

    def leads(self, keys: Iterable[str]) -> list[str]:
        """领头段照批的次序：先正文批，后单独派的，各照全书次序。"""
        return sorted(keys, key=lambda k: (self.segments[k]["role"] not in ("正文", "标题"), self._at[k]))

    def of(self, kind: str) -> list[Order]:
        found = {o.key: o for o in self.orders.values() if o.kind == kind}
        if kind in (MERGE, READ):
            return [found[k] for k in sorted(found, key=lambda k: (len(k), k))]
        if kind == RENAME:
            def split(key: str) -> tuple[int, str]:
                change, _, lead = key.partition("_")
                return int(change[1:]), lead

            at = {lead: i for i, lead in enumerate(self.leads({split(k)[1] for k in found}))}
            return [found[k] for k in sorted(found, key=lambda k: (split(k)[0], at[split(k)[1]]))]
        return [found[k] for k in self.leads(found)]

    def order(self, kind: str, key: str) -> Order:
        return self.orders[order_id(kind, key)]

    def review_of(self, kind: str, segment_id: str) -> Order | None:
        """这一轮里问这一段的那张复看单；一段的疑问只在一张上。"""
        return next((o for o in self.of(kind) if any(u["payload"]["segment_id"] == segment_id for u in o.units)), None)

    def version(self, version_id: Any) -> Any:
        if version_id not in self._versions:
            raise FactsBroken(f"译文版本 {version_id} 取不出来")
        return self._versions[version_id]

    def arrived(self, order: Order) -> dict[str, int]:
        """这张翻译单、重译单已经收下的：段号 → 译文版本。"""
        out = {}
        for sid in order.unit_ids:
            mine = [r.version_id for r in self.translations[sid] if r.source_order_id == order.order_id]
            if mine:
                out[sid] = mine[-1]
        return out

    def _received(self, order: Order) -> dict[str, int]:
        """有了交代的单收下哪些；单子说收下了而成果不在，报错。"""
        got = self.arrived(order)
        lost = [sid for sid in order.unit_ids if sid not in got and sid not in order.remaining]
        if lost:
            raise FactsBroken(f"派工单 {order.order_id} 收下的译文取不出来：{lost}")
        return got

    def findings(self, order: Order) -> list[dict[str, Any]]:
        """按每次实收原文重解，逐条比对。断件、再派、拆分的合格疑问都算。"""
        if order.order_id not in self._found:
            self._found[order.order_id] = self._checked_findings(order)
        return self._found[order.order_id]

    def _summaries(self, artifact_kind: str) -> dict[str, list[int]]:
        """每张单的疑问汇总成果各有几条。"""
        if artifact_kind not in self._summed:
            sums = self._summed[artifact_kind] = {}
            for r in self.store.list_adopted_artifacts(artifact_kind=artifact_kind).values():
                sums.setdefault(r.source_order_id, []).append(len(r.content["findings"]))
        return self._summed[artifact_kind]

    def _checked_findings(self, order: Order) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT * FROM findings_records WHERE order_id = ? ORDER BY finding_id",
            (order.order_id,),
        ).fetchall()
        stored: dict[str, list[dict[str, Any]]] = {}
        found = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError) as exc:
                raise FactsBroken(f"派工单 {order.order_id} 疑问 {row['finding_id']} 读不出来") from exc
            if (not isinstance(payload, dict) or row["target_id"] != payload.get("segment_id")
                    or row["issue_text"] != payload.get("issue") or row["process_name"] != PROCESSES[order.kind]):
                raise FactsBroken(f"派工单 {order.order_id} 疑问 {row['finding_id']} 的段、原话或工序和登记不符")
            stored.setdefault(row["attempt_id"], []).append(payload)
            found.append({**payload, "finding_id": int(row["finding_id"]), "attempt_id": row["attempt_id"],
                          "adopted": bool(row["adopted"])})
        attempts = self.store.conn.execute(
            "SELECT attempt_id, step_no, sent_units_json, raw_response_json FROM send_attempts "
            # +outcome：逼它走按单号的索引。走按结果的索引要翻全书办过的件，查错牵连几百张单就是件数的平方
            # 沿用别的单子那一次回件的，回件在那一次发送名下
            "WHERE (order_id = ? OR attempt_id = ?) AND +outcome = 'processed' AND raw_response_json IS NOT NULL "
            "ORDER BY response_processed, rowid", (order.order_id, order.reused_attempt),
        ).fetchall()
        for row in attempts:
            response = json.loads(row["raw_response_json"])
            parsed = PROCESS_REGISTRY.validate_response(
                PROCESSES[order.kind], response.get("raw_text") or "",
                [WorkUnit.from_dict(u) for u in json.loads(row["sent_units_json"])],
                truncated=bool(response.get("truncated")), step_no=int(row["step_no"]), step_context=order.materials,
            )
            actual = stored.pop(row["attempt_id"], [])
            if len(parsed.findings) != len(actual):
                raise FactsBroken(f"派工单 {order.order_id} 收下的疑问取不出来：回件里有 {len(parsed.findings)} 条合格的，"
                                  f"现在有 {len(actual)} 条")
            if parsed.findings != actual:
                raise FactsBroken(f"派工单 {order.order_id} 第 {row['attempt_id']} 次交来的疑问和原回件不符")
        if stored:
            raise FactsBroken(f"派工单 {order.order_id} 有疑问找不到原回件：{list(stored)}")
        if order.status == "completed":
            sums = self._summaries(PROCESS_REGISTRY.get(PROCESSES[order.kind]).artifact_kind).get(order.order_id)
            if not sums or sum(sums) != sum(f["adopted"] for f in found):
                raise FactsBroken(f"派工单 {order.order_id} 收下的疑问取不出来")
        return found

    # --- 复看单 ---

    def sent_versions(self, order: Order) -> dict[str, int]:
        """送查的单（校对、补查、通读）里，每段给看的是哪一版译文。"""
        if order.kind == READ:
            return order.units[0]["check_data"]["versions"]
        return {u["unit_id"]: u["check_data"]["translation_version_id"] for u in order.units}

    def finding_groups(self, source: Order) -> list[list[dict[str, Any]]]:
        """依送校的译文重算，组和组内各条都依首次出现排序。没有唯一范围的各自成组。通读交的注释候选、校对交的译名疑问不算。"""
        sent = self.sent_versions(source)
        groups: dict[tuple, list[dict[str, Any]]] = {}
        for finding in self.findings(source):
            if finding.get("kind") in (CANDIDATE, NAME_DOUBT):
                continue
            sid = finding["segment_id"]
            if sid not in sent:
                raise FactsBroken(f"派工单 {source.order_id} 的疑问指向未送校的段 {sid}")
            version = sent[sid]
            span = d.quote_range(self.version(version).content["translation"], finding["quote"])
            key = (sid, version, span) if span is not None else (finding["finding_id"],)
            groups.setdefault(key, []).append(finding)
        return list(groups.values())

    def desk(self, segment_id: str) -> str:
        """这一段的疑问归哪一批的复看单；题名跟着它后面那一批。"""
        if segment_id in self.lead_of:
            return self.lead_of[segment_id]
        order = list(self.segments)
        near = [*order[self._at[segment_id]:], *reversed(order[:self._at[segment_id]])]
        return next((self.lead_of[x] for x in near if x in self.lead_of), segment_id)

    def asks(self, kind: str, key: str) -> list[list[dict[str, Any]]]:
        """拟新的复看单该问什么：一组是同一处的几条，每条写明外发的话（payload）和只供核对的依据（check）。"""
        if kind in (RENAME, READ_REVIEW):
            return self._new_asks.get((kind, key), [])
        source = self.orders.get(order_id(REVIEWS_OF[kind], key))
        return [] if source is None else self._ask_groups(source)

    def _ask_groups(self, source: Order) -> list[list[dict[str, Any]]]:
        """一张送查的单交来的疑问，照原话拟成要问的话。"""
        sent, out = self.sent_versions(source), []
        for group in self.finding_groups(source):
            out.append([{"payload": {"segment_id": f["segment_id"], "issue": f["issue"], **({"quote": f["quote"]} if f["quote"] else {})},
                         "check": {"finding_id": f["finding_id"], "translation_version_id": sent[f["segment_id"]]}} for f in group])
        return out

    def _still(self, ask: dict[str, Any], names_version: int | None) -> bool:
        """题名在读过、找过以后又被读者改了、定了的，这一条不问了。正文只在轮界上改，不会这样。"""
        sid = ask["payload"]["segment_id"]
        return sid not in self.title_versions or (
            self.titles_at(names_version)[sid] == ask["check"]["translation_version_id"] and sid not in self.fixed_titles(names_version))

    def _new_key(self, kind: str, prefix: str, asks: list[dict[str, Any]]) -> str:
        """新拟的单归哪一批的领头段；那一批的单早已开出过，就用自己头一段的号。"""
        sids, used = [a["payload"]["segment_id"] for a in asks], {g for o in self.of(kind) for g in o.groups}
        return next((k for k in (prefix + x for x in (self.desk(sids[0]), *sids)) if k not in used), prefix + sids[0])

    def check_review(self, order: Order) -> None:
        """复看单问的正是校对、通读交来的原话（改名复看是那一版译文里真有的旧译法），给它看的正是送校的那一版译文；
        交来的结论引用得对。问话怎样措辞、挑了哪几处，以开单时存的为准。"""
        def bad(why: str) -> FactsBroken:
            return FactsBroken(f"复看单 {order.order_id} {why}")

        keys = [_basis_key(u.get("check_data", {})) for u in order.units]
        found: dict[tuple, dict[str, Any]] = {}
        if order.kind != RENAME:
            sources = self.of(READ) if order.kind == READ_REVIEW else [
                o for o in (self.orders.get(order_id(REVIEWS_OF[order.kind], g)) for g in order.groups) if o is not None]
            if not sources or (order.kind != READ_REVIEW and len(sources) != len(order.groups)):
                raise bad("找不到疑问出自哪张校对单")
            found = {_basis_key(ask["check"]): {**ask, "from": o.key} for o in sources for group in self._ask_groups(o) for ask in group}
        listed = listed_groups(order.units, order.key)
        shared = Counter(sid for g in listed for sid in g["segment_ids"])
        if order.materials.get("groups", []) != listed or any(n > 1 for n in shared.values()):
            raise bad("写的各组疑问和问的对不上")
        whole = order.kind not in (RENAME, READ_REVIEW)  # 这两种一轮的疑问分在几张单上，各张只核自己的
        if len(set(keys)) != len(keys) or (whole and sorted(keys) != sorted(found)):
            raise bad("问的疑问和校对交来的对不上")
        shown = {m["segment_id"]: m["translation"] for m in order.materials["segments"]}
        for u in order.units:
            p, check = u["payload"], u["check_data"]
            rec = self.version(check["translation_version_id"])
            if order.kind == RENAME:
                if why := self._not_an_old_name(order, p, check):
                    raise bad(f"疑问 {u['unit_id']} {why}")
            else:
                ask = found.get(_basis_key(check))
                if ask is None or (whole and ask["from"] != group_of(check, order.key)):
                    raise bad("问的疑问和校对交来的对不上")
                if any(p.get(k, "") != ask["payload"].get(k, "") for k in ("segment_id", "issue", "quote")):
                    raise bad(f"疑问 {u['unit_id']} 的段号或原话和校对交来的不一样")
                if check["translation_version_id"] != ask["check"]["translation_version_id"]:
                    raise bad(f"疑问 {u['unit_id']} 所看的译文不是送校的那一版")
            if rec.artifact_id != p["segment_id"]:
                raise bad(f"疑问 {u['unit_id']} 所看的译文不是送校的那一版")
            if shown.get(p["segment_id"]) != rec.content["translation"]:
                raise bad(f"给出的段 {p['segment_id']} 的译文和所记的版本不一样")

        answered = Counter(q for rec in self.decisions.get(order.order_id, []) for q in rec.content["doubt_ids"])
        if any(n > 1 or q not in order.unit_ids for q, n in answered.items()):
            raise bad("的结论答了别的疑问，或者一个疑问有两条结论")
        lost = [q for q in order.unit_ids if q not in answered and q not in order.remaining]
        if order.settled and lost:
            raise bad(f"收下的结论取不出来：{lost}")

    def _rename_targets(self, check: dict[str, Any]) -> tuple[str, ...]:
        """算出这条改名复看单位对应的允许新译法列表（照换版记录与译名表，不猜）。"""
        at = next((i for i, c in enumerate(self.changes) if c.id == check.get("change_id")), None)
        if at is None:
            return ()
        now = max(self.changes[at].after_version_id, self.names_versions[0])
        text = self.version(check["translation_version_id"]).content["translation"]
        start, end = check["place"]
        piece = text[start:end]
        rows = {(n["source"], n["scope"]): n["translation"] for n in self.table_at(now)["names"]}
        found: list[str] = []
        for c in self.changes[:at + 1]:
            for n in c.content["names"]:
                target = rows.get((n["source"], n["scope"]), "")
                if not target or target in found:
                    continue
                if any(piece == old or e_names.find_text(piece, old) == [(0, len(piece))] for old in n["before"]):
                    found.append(target)
        return tuple(found)

    def _not_an_old_name(self, order: Order, payload: dict[str, Any], check: dict[str, Any]) -> str:
        """改名复看的一条核事实：是哪一次换版、当时用的那一版译文、那几个字真是换掉的旧译法、问话里写着新译法。都对交回空串。"""
        at = next((i for i, c in enumerate(self.changes) if c.id == check.get("change_id")), None)
        if at is None or order.key.partition("_")[0] != check["change_id"]:
            return "写的不是这张单该问的那一次换版"
        now = max(self.changes[at].after_version_id, self.names_versions[0])
        if check["translation_version_id"] != self.in_use(payload["segment_id"], now):
            return "所看的译文不是当时用的那一版"
        text, (start, end) = self.version(check["translation_version_id"]).content["translation"], check["place"]
        span = d.quote_range(text, payload.get("quote", ""))
        if span is None or not span[0] <= start < end <= span[1]:
            return "的引文在那一版译文里对不上"
        new = self._rename_targets(check)
        if not any(x and x in payload["issue"] for x in new):
            return "问的不是换版记录里换掉的旧译法，或者没写那条记录里的新译法"
        return ""

    def limits(self, order: Order, part: Part) -> e_apply.Limits:
        """这一份结论最多能做什么：再复看不再发重译；改名只改问的那一处；题名只改字。"""
        if order.kind == RENAME:
            places = [
                (u["payload"]["quote"], *u["check_data"]["place"], self._rename_targets(u["check_data"]))
                for u in order.units
                if u["unit_id"] in part.doubt_ids
            ]
            return e_apply.Limits(no_retranslation="改名只改这一处，不整段重译", places=tuple(places))
        if part.segment_id in self.title_versions:
            return e_apply.Limits(no_retranslation="题名不整段重译；要换译法，请用改名")
        return e_apply.Limits(final=order.kind in LAST_REVIEWS)

    def rulings(self, order: Order) -> list[Part]:
        """一张复看单的结论，按段拆开；没收到结论的疑问各算一份。先要过 check_review。"""
        units = {u["unit_id"]: u for u in order.units}

        def part(segment_id: str, doubt_ids: list[str], rec: Any) -> Part:
            c = rec.content if rec else {}
            key = rec.artifact_id if rec else doubt_ids[0]
            # 答的疑问不全在它指的那一段，就算没有指对段
            astray = any(units[q]["payload"]["segment_id"] != c.get("segment_id") for q in c.get("doubt_ids", []))
            return Part(
                f"{order.order_id}_{key}_{segment_id}", segment_id,
                units[doubt_ids[0]]["check_data"]["translation_version_id"], tuple(doubt_ids),
                rec.artifact_id if rec else None, rec.version_id if rec else None,
                e_apply.Ruling(key, c.get("action", e_apply.NO_DECISION), "" if astray else c["segment_id"] if c else "",
                               c.get("quote", ""), c.get("replacement", "")),
            )

        out: list[Part] = []
        answered: set[str] = set()
        for rec in sorted(self.decisions.get(order.order_id, []), key=lambda r: r.version_id):
            by_segment: dict[str, list[str]] = {}
            for q in rec.content["doubt_ids"]:
                by_segment.setdefault(units[q]["payload"]["segment_id"], []).append(q)
            answered.update(rec.content["doubt_ids"])
            out += [part(sid, ids, rec) for sid, ids in by_segment.items()]
        out += [part(units[q]["payload"]["segment_id"], [q], None) for q in order.unit_ids if q not in answered]
        return out

    def _check_records(self, order: Order) -> dict[str, list[dict[str, Any]]]:
        """落笔记录逐条对着结论、疑问、译文版核；交回 段号 → 记录。"""
        moved = {v for titles in self._titles_at for v in titles.values()}
        def bad(record: dict[str, Any], why: str) -> FactsBroken:
            return FactsBroken(f"落笔记录 {record['apply_id']} {why}")

        parts = {p.apply_id: p for p in self.rulings(order)}
        records = self.records[order.order_id]
        if sorted(r["apply_id"] for r in records) != sorted(parts):
            raise FactsBroken(f"复看单 {order.order_id} 的落笔记录和结论对不上")
        by_segment: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            p = parts[r["apply_id"]]
            facts = (p.segment_id, list(p.doubt_ids), p.decision_id, p.decision_version_id, p.ruling.action, p.seen_version_id)
            told = (r["segment_id"], r["doubt_ids"], r["decision_id"], r["decision_version_id"], r["action"],
                    r["before_version_id"])
            if facts != told:
                raise bad(r, "引用的段、疑问、结论或译文版和库里的不一样")
            by_segment.setdefault(p.segment_id, []).append(r)
        for sid, mine in by_segment.items():
            again = any(r["status"] in (e_apply.ASKED, e_apply.ASKED_AGAIN) for r in mine)
            for r in mine:
                limits = self.limits(order, parts[r["apply_id"]])
                if r["status"] == e_apply.OUTDATED:
                    if sid not in self.title_versions:
                        raise bad(r, "记着已失效，可是只有读者改过的题名才会失效")
                    continue
                if r["status"] in (e_apply.ASKED, e_apply.ASKED_AGAIN) and \
                        (r["status"] == e_apply.ASKED_AGAIN) != limits.final:
                    raise bad(r, f"是{order.kind}的，不该记{r['status']}")
                if r["action"] == e_apply.RETRANSLATE and (r["status"] == e_apply.FAILED) != bool(limits.no_retranslation):
                    raise bad(r, f"是{order.kind}的，要求整段重译却记{r['status']}")
                if r["action"] == e_apply.EDIT and (r["status"] == e_apply.SUPERSEDED) != again:
                    raise bad(r, "和同一段有没有要求整段重译对不上")
            landed = [r for r in mine if r["status"] == e_apply.APPLIED]
            if not landed:
                continue
            after = {r["after_version_id"] for r in landed}
            if len(after) != 1:
                raise bad(landed[0], "和同一段别的改字指着不同的新版")
            rec, before = self.version(after.pop()), self.version(landed[0]["before_version_id"])
            text = before.content["translation"]
            changes = []
            for r in landed:
                ruling = parts[r["apply_id"]].ruling
                span, why = e_apply.locate(text, ruling.quote)
                limits = self.limits(order, parts[r["apply_id"]])
                if span is None or ruling.target != sid:
                    raise bad(r, f"记着已落，其实落不上：{why or '指的是别的地方'}")
                changes.append(limits.change(span, ruling))
            if rec.artifact_id != sid or rec.version_id <= before.version_id or rec.source_order_id is not None \
                    or rec.content["translation"] != e_apply.apply_changes(text, changes):
                raise bad(landed[0], "指的新版译文不是照这几条改出来的")
            if sid in self.title_versions and rec.version_id not in moved:
                raise bad(landed[0], "改了题名，译名表却没有跟着换")
        return by_segment

    # --- 办到哪一步 ---

    def next_step(self) -> Step:
        """照派工单和各样成果，从头走一遍，停在第一处还没办完的地方。"""
        self.current = {}
        self.dead: dict[str, str] = {}            # 没有可用译文的段 → 为什么
        self.trouble: dict[str, list[str]] = {}   # 有译文、可是没校完的段 → 为什么；整段重译以后从头算
        self.round_records: dict[str, dict[str, list[dict[str, Any]]]] = {k: {} for k in ALL_REVIEWS}
        self.checking: dict[str, dict[str, int]] = {}  # 送查的那一种单 → 该送哪几段、哪一版译文
        self._new_asks: dict[tuple[str, str], list[list[dict[str, Any]]]] = {}  # （哪一种复看，单号的后半）→ 要新拟的
        self._changes_done = 0

        sheets = self.of(TRANSLATE)
        times = Counter(sid for o in sheets for sid in o.unit_ids)
        wrong = [sid for sid, n in times.items() if n > 1 or sid not in self.translations]
        if wrong:
            raise FactsBroken(f"翻译单里有重派的或者不该派的段：{wrong}")
        if len(times) < len(self.texted):
            return Step("派", TRANSLATE)
        if step := self._waiting(sheets):
            return step
        self.lead_of = {sid: o.key for o in sheets for sid in o.unit_ids}
        for o in sheets:
            self.current.update(self._received(o))
        first = list(self.current)
        self.dead.update({sid: "翻译没有办成" for sid in self.texted if sid not in self.current})
        if step := self._between_rounds(TRANSLATE, reported_in=TRANSLATE):
            return step

        self.checking[COPYEDIT] = {sid: self.current[sid] for sid in first}
        if step := self._once_over(PROOF):
            return step
        if self.late is not None:
            self.checking[READ] = {sid: self.in_use(sid) for sid in self.readable()}
            if step := self._once_over(READING):
                return step
        self._check_adopted()
        return Step("办完")

    def _once_over(self, p: Pass) -> Step | None:
        """把译稿查一遍：送查、复看、落笔，要整段重译的重译以后补查一次、再复看一次，就此了结。"""
        if step := self._check_and_review(p.check, p.review):
            return step
        asked = {sid: rows[0]["before_version_id"] for sid, rows in self.round_records[p.review].items()
                 if any(r["status"] == e_apply.ASKED for r in rows)}
        for o in self.of(p.retranslate):  # 只派了一部分就断掉的，先派的那几张可能已经收下
            self.current.update(self.arrived(o))
        if step := self._stage(p.retranslate, self.in_order(asked)):
            return step
        fresh: list[str] = []
        for o in self.of(p.retranslate):
            (unit,) = o.units
            if o.unit_ids != [o.key] or unit["check_data"].get("previous_version_id") != asked[o.key]:
                raise FactsBroken(f"重译单 {o.order_id} 用的原译不是复看时看的那一版")
            fresh += self._received(o)
        for sid in asked:
            if sid in fresh:
                self.trouble.pop(sid, None)  # 以后只看新稿；旧稿没校完的地方不算到新稿头上
            else:
                self.dead[sid] = "整段重译没有办成"
        if step := self._between_rounds(p.retranslate, reported_in=p.retranslate):
            return step
        self.checking[p.recheck] = {sid: self.current[sid] for sid in fresh}
        return self._check_and_review(p.recheck, p.review_again) or self._between_rounds(p.review_again)

    def _check_and_review(self, check: str, review: str) -> Step | None:
        """送查一次，有疑问的复看一次、落笔。"""
        if step := self._read_sheets() if check == READ else self._check_sheets(check):
            return step
        if check == READ:
            doubted = self._read_doubts(review)
        else:
            doubted = [o.key for o in self.of(check) if self.finding_groups(o)]
        return self._stage(review, self.leads(doubted)) or self._land(self.of(review), Step("落笔", review))

    def _read_doubts(self, review: str) -> list[str]:
        """通读的疑问分在哪几张复看单上：开出过的照存下的认；还没问的拟新单，读者刚改过、定过的题名不再问。"""
        opened, bound = self.of(review), self._bound(review)
        asked = Counter(u["check_data"].get("finding_id") for o in opened for u in o.units)
        if any(n > 1 for n in asked.values()):
            raise FactsBroken("通读的一条疑问派进了两张复看单")
        left = [g for o in self.of(READ) for g in self._ask_groups(o)
                if not any(a["check"]["finding_id"] in asked for a in g) and self._still(g[0], bound)]
        if bound is not None or any(self.records.get(o.order_id) for o in opened):
            for g in left:  # 这一轮早已过去；漏问的不装作问过
                self.trouble.setdefault(g[0]["payload"]["segment_id"], []).append("通读提出的疑问没有复看")
            left = []
        by_desk: dict[str, list[list[dict[str, Any]]]] = {}
        for g in left:
            by_desk.setdefault(self.desk(g[0]["payload"]["segment_id"]), []).append(g)
        new = {self._new_key(review, "", groups[0]): groups for groups in by_desk.values()}
        self._new_asks.update({(review, k): groups for k, groups in new.items()})
        return [*(g for o in opened for g in o.groups), *new]

    def _check_sheets(self, check: str) -> Step | None:
        """校对、补查：一批一张，段和译文版都对得上。"""
        needed: dict[str, dict[str, int]] = {}
        for sid, version in self.checking[check].items():
            needed.setdefault(self.lead_of[sid], {})[sid] = version
        if step := self._stage(check, self.leads(needed)):
            return step
        for o in self.of(check):
            if {u["unit_id"]: u["check_data"].get("translation_version_id") for u in o.units} != needed[o.key]:
                raise FactsBroken(f"{check}单 {o.order_id} 送校的段或译文版不对")
            self._not_checked(o, o.unit_ids, check)
        return None

    def _read_sheets(self) -> Step | None:
        """通读：各份的段不重，读的正是当时用的译文。一共几份看最后开出的那一张写的；照什么分的不问。"""
        orders, read = self.of(READ), []
        for i, o in enumerate(orders, start=1):
            self.check_reading(o)
            read += self.sent_versions(o)
            if o.unit_ids != [part_id(i)]:
                raise FactsBroken(f"通读单 {o.order_id} 的份号接不上")
        if len(set(read)) != len(read):
            raise FactsBroken("通读的几份里有重读的段")
        if len(orders) < orders[-1].units[0]["check_data"]["parts"] if orders else self.checking[READ]:
            self._check_adopted()
            return Step("派", READ)
        if step := self._waiting(orders):
            return step
        for o in orders:
            self._not_checked(o, self.sent_versions(o), READ)
        return None

    def check_reading(self, order: Order) -> None:
        """通读单给看的正是当时用的译文。说明的话怎样写，以开单时存的为准。"""
        versions, shown = self.sent_versions(order), order.materials["reading_segments"]
        for m in (*order.materials.get("before_segments", ()), *order.materials.get("after_segments", ())):  # 只给看的前后一段，也得是当时用的译文
            now = self.in_use(m["segment_id"], order.names_version)
            if m["segment_id"] in versions or now is None or m["translation"] != self.version(now).content["translation"]:
                raise FactsBroken(f"通读单 {order.order_id} 前后带的段 {m['segment_id']} 不对")
        if [m["segment_id"] for m in shown] != list(versions) or any(
                self.in_use(sid, order.names_version) != v for sid, v in versions.items()):
            raise FactsBroken(f"通读单 {order.order_id} 读的段或译文版不对")
        if wrong := [m["segment_id"] for m in shown if m["translation"] != self.version(versions[m["segment_id"]]).content["translation"]
                     or m["role"] != self.segments[m["segment_id"]]["role"]]:
            raise FactsBroken(f"通读单 {order.order_id} 给出的译文和所记的版本不一样：{wrong}")
        for m in order.looked_up:  # 查了给它看的，也得真是这本书的译文
            rows = self.translations.get(m["segment_id"]) or self._title_rows.get(m["segment_id"]) or ()
            if m["text"] not in {r.content["translation"] for r in rows}:
                raise FactsBroken(f"通读单 {order.order_id} 查到的段 {m['segment_id']}，不是这本书的译文")

    def _not_checked(self, order: Order, segment_ids: Iterable[str], what: str) -> None:
        if order.status != "completed":
            for sid in segment_ids:
                self.trouble.setdefault(sid, []).append(f"{what}没有办成" + ("：太长，选定的型号一次装不下" if order.too_long else ""))

    def _land(self, reviews: list[Order], step: Step) -> Step | None:
        """这一轮复看都有了交代：没落笔的去落笔，落过的照记录换稿。"""
        for o in reviews:
            self.check_review(o)
        applied = [o for o in reviews if self.records.get(o.order_id)]
        if len(applied) < len(reviews):
            if applied:
                raise FactsBroken(f"{step.kind}这一轮只有一部分有落笔记录")
            self._check_adopted()
            return step
        for o in reviews:
            for sid, mine in self._check_records(o).items():
                self.round_records[o.kind].setdefault(sid, []).extend(mine)
                for r in mine:
                    if r["after_version_id"] is not None and sid not in self.title_versions:
                        self.current[sid] = r["after_version_id"]
                    if r["status"] in e_apply.UNFINISHED_STATUSES:
                        self.trouble.setdefault(sid, []).append(r["reason"])
                    elif r["status"] == e_apply.ASKED_AGAIN:
                        self.dead[sid] = "复看仍要求重译"
        return None

    def readable(self) -> list[str]:
        """通读读哪些段：成品正文里有中文的，照读下来的次序。收在书末的、没译成的不读。"""
        return [sid for sid in reading_order(self.snapshot)
                if sid not in self.aside and sid not in self.dead and self.in_use(sid) is not None]

    # --- 轮界上：归并新名字，找改了译名的地方 ---

    def _bound(self, after: str) -> int | None:
        """办到 after 这一轮为止，译名表用到哪一版：看后面各轮开出的第一张单；后面还没有单的就是现在的。"""
        later = [o.names_version for o in self.orders.values() if o.kind in _LINE[_LINE.index(after) + 1:]]
        return min(later, default=None)

    def _between_rounds(self, after: str, *, reported_in: str | None = None) -> Step | None:
        """一轮译完，先把译者报来的新名字归并进表；凡是换过译法的，找出还用着旧译法的地方，交复看只改那一处。

        读者在两轮之间改的名也从这里走。每次重放只认后面的单开出以前就有的换版，后来再改的留给下一个轮界。
        """
        if self.late is None:
            return None
        bound = self._bound(after)
        if reported_in is not None and (step := self._merge(reported_in, bound)):
            return step
        while due := [c for c in self.changes[self._changes_done:] if bound is None or c.after_version_id <= bound]:
            opened = {o.key.partition("_")[0] for o in self.of(RENAME)}
            size = next((i for i, c in enumerate(due, start=1) if c.id in opened), len(due))
            if step := self._rename(due[:size], bound):
                return step
            self._changes_done += size
        return None

    def _merge(self, reported_in: str, bound: int | None) -> Step | None:
        key = str(ROUNDS[reported_in])
        order = self.orders.get(order_id(MERGE, key))
        if order is None:
            if bound is not None:  # 后面的单已经开出：当时没有要归并的
                return None
            self.reported = e_names.reported(self.table_at(), ROUNDS[reported_in], (
                (self.segments[sid], self.version(v).content) for sid, v in self._reported_versions(reported_in)))
            if reported_in == RETRANSLATE:  # 校对疑的译名搭这一次裁定；全书只有这一次，后面的查稿不再收
                self.reported += e_names.doubted(self.table_at(), ROUNDS[reported_in], len(self.reported), (
                    (self.segments[f["segment_id"]], f) for f in self.name_findings()))
            if not self.reported:
                return None
            self._check_adopted()
            return Step("派", MERGE, (key,))
        self.check_merge(order)
        if step := self._waiting([order]):
            return step
        change = next((c for c in self.changes if c.order_id == order.order_id), None)
        if change is None:
            self._check_adopted()
            return Step("落表", MERGE, (key,))
        verdicts = self._verdicts(order)
        if e_names.not_as_merged(change.content, change.before, change.after, order.units, verdicts):
            raise FactsBroken(f"译名表的换版记录 {change.id} 不是照归并单 {order.order_id} 的交代写的")
        return None

    def check_merge(self, order: Order) -> None:
        """归并单问的每个名字，都真是译者在那一段报来的，原文片段也真在那一段里；给它看的是开单时那张表。挑了哪些来问，以存的为准。"""
        kind = next(k for k in (TRANSLATE, *RETRANSLATES) if str(ROUNDS[k]) == order.key)
        said = {sid: {(n["source"], n["translation"]) for n in self.version(v).content["new_names"]} for sid, v in self._reported_versions(kind)}
        doubts = {f["finding_id"]: f for f in self.name_findings()} if kind == RETRANSLATE else {}
        table = {(n["source"], n["scope"]): n["translation"] for n in order.materials["glossary"]}
        for u in order.units:
            p = u["payload"]
            if "doubt" in p:
                f = doubts.get(u.get("check_data", {}).get("finding_id"), {})
                if any(p[k] != f.get(v) for k, v in (("source", "source"), ("scope", "scope"), ("segment_id", "segment_id"), ("quote", "quote"),
                                                     ("doubt", "issue"))) or p["translation"] != table.get((p["source"], p["scope"])) \
                        or p["context"] not in self.segments[p["segment_id"]]["text"]:
                    raise FactsBroken(f"归并单 {order.order_id} 问的译名和校对疑的对不上：{u['unit_id']}")
                continue
            if (p["source"], p["translation"]) not in said.get(p["segment_id"], ()) or p["context"] not in self.segments[p["segment_id"]]["text"]:
                raise FactsBroken(f"归并单 {order.order_id} 问的名字和译者报来的对不上：{u['unit_id']}")
        if len(set(order.unit_ids)) != len(order.unit_ids) or not e_names.same_names(order.materials["glossary"], self.table_at(order.names_version)):
            raise FactsBroken(f"归并单 {order.order_id} 问的名字重了，或者给的不是开单时那张译名表")

    def name_findings(self) -> list[dict[str, Any]]:
        """校对对译名表提的异议，照全书次序。"""
        found = [f for o in self.of(COPYEDIT) for f in self.findings(o) if f.get("kind") == NAME_DOUBT]
        return sorted(found, key=lambda f: (self._at[f["segment_id"]], f["finding_id"]))

    def _reported_versions(self, kind: str) -> list[tuple[str, int]]:
        got = {sid: v for o in self.of(kind) for sid, v in self.arrived(o).items()}
        return [(sid, got[sid]) for sid in self.in_order(got)]

    def merged(self, order: Order, table: dict[str, Any]) -> tuple[dict[str, Any], dict[tuple[str, str], list[str]]]:
        """照这张归并单收下的交代，table 该改成什么。"""
        return e_names.merged(table, order.materials["glossary"], order.units, self._verdicts(order))

    def _verdicts(self, order: Order) -> dict[str, dict[str, str]]:
        verdicts = {k: r.content for k, r in self.store.list_adopted_artifacts(artifact_kind="name_merge").items()
                    if r.source_order_id == order.order_id}
        if lost := [u for u in order.unit_ids if u not in verdicts and u not in order.remaining]:
            raise FactsBroken(f"归并单 {order.order_id} 收下的交代取不出来：{lost}")
        return verdicts

    def _rename(self, changes: list[_Change], bound: int | None) -> Step | None:
        """这几次换版一起找旧译法。单号照其中最后一条；一处也没有的不派，也不另留记录。

        开出过的照存下的认；后面的单开出了、已经落了笔、出过网页的，这一轮就算过去，不照现在的找法再补。
        """
        last = changes[-1]
        mine = [o for o in self.of(RENAME) if o.key.startswith(f"{last.id}_")]
        if bound is None and not r_state.published(self.store) and not any(self.records.get(o.order_id) for o in mine):
            for o in mine:
                self.check_review(o)
            if new := self._places_left(changes, {u["payload"]["segment_id"] for o in mine for u in o.units}):
                self._check_adopted()
                return Step("派", RENAME, new)
        return self._waiting(mine) or self._land(mine, Step("落笔", RENAME, (last.id,)))

    def _places_left(self, changes: list[_Change], asked: set[str]) -> tuple[str, ...]:
        """还用着旧译法、又没有问过的各段，拟成新单；交回各单号的后半。"""
        last = changes[-1]
        at = max(last.after_version_id, self.names_versions[0])
        table, fixed = self.table_at(at), self.fixed_titles(at)
        early = e_names.old_words([c.content for c in changes], table)  # 报价时改的，正文是照新表译的，只看题名
        late = e_names.old_words([c.content for c in changes if c.after_version_id > self.names_versions[0]], table)
        found: dict[str, list[dict[str, Any]]] = {}
        for sid in self.segments:
            version = self.in_use(sid, at)
            olds = early if sid in self.title_versions else late
            if not olds or version is None or sid in self.dead or sid in fixed or sid in asked:
                continue
            for p in e_names.places(sid, version, self.version(version).content["translation"], olds):
                ask = {"payload": {"segment_id": sid, "issue": p.issue, "quote": p.quote},
                       "check": {"change_id": last.id, "place": [p.start, p.end], "translation_version_id": version}}
                if self._still(ask, None):
                    found.setdefault(self.desk(sid), []).append(ask)
        new = {self._new_key(RENAME, f"{last.id}_", asks): [[a] for a in asks] for asks in found.values()}
        self._new_asks.update({(RENAME, k): groups for k, groups in new.items()})
        return tuple(sorted(new, key=lambda k: self._at[k.partition("_")[2]]))

    # --- 公用 ---

    def _stage(self, kind: str, keys: list[str]) -> Step | None:
        """这一轮应办的都派了、都有了交代，交回空。复看单认它问了哪几组，一组一个号；合没合送照存下的单子。"""
        have = self.of(kind)
        sent = Counter(g for o in have for g in o.groups)
        extra = [o.order_id for o in have if any(g not in keys or sent[g] > 1 for g in o.groups)]
        if extra:
            raise FactsBroken(f"不该有的{kind}单：{extra}")
        missing = [k for k in keys if k not in sent]
        if missing:
            self._check_adopted()
            return Step("派", kind, tuple(missing))
        return self._waiting(have)

    @staticmethod
    def _waiting(orders: list[Order]) -> Step | None:
        waiting = tuple(o.order_id for o in orders if not o.settled)
        return Step("等", orders[0].kind, waiting) if waiting else None

    def _check_adopted(self) -> None:
        """当前采用的译文正是一路算下来该用的那一版。"""
        adopted = {sid: rec.version_id
                   for sid, rec in self.store.list_adopted_artifacts(artifact_kind="translation").items()}
        due = {**self.current, **self.title_versions}
        wrong = sorted(sid for sid in adopted.keys() | due.keys() if adopted.get(sid) != due.get(sid))
        if wrong:
            raise FactsBroken(f"当前采用的译文不是照记录该用的那一版，或者取不出来：{wrong}")


def part_id(number: int) -> str:
    """通读第几份。"""
    return f"T{number:02d}"


def _basis_key(check: dict[str, Any]) -> tuple:
    """一条疑问凭什么认：校对、通读交来的认疑问号，改名找出来的认是哪一次改名、哪一段、哪一处。"""
    return (check.get("finding_id") or 0, check.get("change_id") or "", check.get("translation_version_id") or 0
            if "change_id" in check else 0, tuple(check.get("place") or ()))


# --- 每段办到哪一步 ---


_settled: dict[tuple, dict[str, SegmentState]] = {}  # 本进程里算过、核过的最近几份


def _all_that_counts(store: Any, snapshot: dict[str, Any]) -> tuple:
    """翻译关算到头要看的全部事实此刻的样子。派工单、疑问、回件有一处不同，或者哪一样采用的版本不同，就不是同一份。

    单子和收发凡是重放时要核的列都算进来，材料、回件也逐字算，不只数长短，改过一个字、挪过一轮都认得出。
    成果只添不改，所以认版本号就够；交付以后读者改的、另出网页的不影响这里，不算进来。
    """
    later = ("revision", "web_version", "web_request", "web_basis", "figure_choice", "draft_snapshot", "readable", "web_current", *r_state.PROCESSES.values())
    back = {key: v for key, v in getattr(store, "_back", {}).items() if key[0] not in later}
    using = {(r[0], r[1]): r[2] for r in store.conn.execute("SELECT artifact_kind, artifact_id, version_id FROM adopted_versions")
             if r[0] not in later and (r[0], r[1]) != ("commission", commission.EDIT_GRANT)} | back
    seen = hashlib.sha256(repr(sorted((k, v) for k, v in using.items() if v is not None)).encode())
    for sql in (f"SELECT * FROM work_orders WHERE {IN_THIS_STAGE} ORDER BY order_id",
                f"SELECT * FROM findings_records WHERE order_id IN (SELECT order_id FROM work_orders WHERE {IN_THIS_STAGE}) ORDER BY finding_id",
                "SELECT attempt_id, order_id, step_no, outcome, sent_units_json, raw_response_json FROM send_attempts "
                f"WHERE order_id IN (SELECT order_id FROM work_orders WHERE {IN_THIS_STAGE}) ORDER BY attempt_id"):
        for r in store.conn.execute(sql):
            for value in r:
                seen.update(f"{type(value).__name__} {value}\0".encode("utf-8", "surrogatepass"))
    return str(store.db_path), store.get_book_meta()["book_id"], snapshot["snapshot_version_id"], seen.hexdigest()


def segment_states(store: Any, snapshot: dict[str, Any]) -> dict[str, SegmentState]:
    """全办完以后，每段算什么、用哪一版译文。还没办完抛 NotSettled。

    长书从头重放一遍要几秒，工作台上每点一下都要用。同一个进程里，看的事实一样没变的，用刚才核过的那一份。
    """
    step, states = _looked(store, snapshot)
    if states is None:
        what = {"派": "还没派齐", "落表": "还没写进译名表", "落笔": "还没落笔", "等": "还没有交代"}[step.what]
        raise NotSettled(f"{step.kind}这一轮{what}：{'、'.join(step.keys) or '全部'}")
    return dict(states)


def next_step_of(store: Any, snapshot: dict[str, Any]) -> Step:
    """现在停在哪一步（只看，不办）。和 segment_states 用同一次重放的结果。"""
    return _looked(store, snapshot)[0]


def _looked(store: Any, snapshot: dict[str, Any]) -> tuple[Step, dict[str, SegmentState] | None]:
    """从头重放一遍：停在哪一步；全办完的另给各段状态。看的事实没变就用上一次的。记录对不上的不留，每次照报。"""
    out = bool(r_state.published(store))  # 出过网页的书按出版时算，不再追着后来的程序重问：出没出过也得算进去
    store = r_state.before(store)
    key = (_all_that_counts(store, snapshot), out)
    if key not in _settled:
        facts = Facts(store, snapshot)
        step = facts.next_step()
        states = {sid: _state_of(facts, sid) for sid in facts.segments} if step.what == "办完" else None
        for old in list(_settled)[:max(0, len(_settled) - 2)]:
            _settled.pop(old, None)
        _settled[key] = step, states
    return _settled[key]


def _state_of(facts: Facts, sid: str) -> SegmentState:
    if sid in facts.left_out:
        return SegmentState(LEFT_OUT, None, (), ())
    if sid not in facts.translations and sid not in facts.title_versions:
        return SegmentState(NO_TEXT, None, (), ())
    versions = tuple(r.version_id for r in (facts._title_rows if sid in facts.title_versions else facts.translations)[sid])
    if sid in facts.dead:
        return SegmentState(UNTRANSLATED, None, (facts.dead[sid],), versions)
    reasons = tuple(dict.fromkeys(facts.trouble.get(sid, ())))
    return SegmentState(UNFINISHED if reasons else DONE, facts.in_use(sid), reasons, versions)


def note_candidates(store: Any, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """通读提出的注释候选，照书序、再照份内先后编号。读者不要注的、照旧报价办的是空的。引文是通读时那一稿的字，后来可能改过。

    一个候选是谁，看它从哪一份来、是那一份的第几条、锚在哪一段哪几个字、读的是哪一版译文；同一份坏件重发、补交时又写了一遍的只算一次，
    不同的份说得一模一样也是两个，是不是同一个困难由统筹判断。
    """
    facts = Facts(store, snapshot)
    if facts.late is None or not facts.late["AI 注"]:
        return []
    found = {}
    for order in facts.of(READ):
        versions, mine = facts.sent_versions(order), {}
        for f in facts.findings(order):
            if f["kind"] == CANDIDATE:
                row = {"segment_id": f["segment_id"], "quote": f["quote"], "stuck": f["issue"], "misread": f["misread"],
                       "covered": f["covered"]}
                mine.setdefault(tuple(row.values()), row)
        for number, row in enumerate(mine.values(), start=1):
            found[order.key, number] = {**row, "part": order.key, "no": number, "translation_version_id": versions[row["segment_id"]]}
    return [{"candidate_id": f"K{n:04d}", **row}
            for n, (_, row) in enumerate(sorted(found.items(), key=lambda x: (facts._at[x[1]["segment_id"]], x[0])), start=1)]


def name_doubts(store: Any, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """校对拿着原文对译名表提过的异议，照全书次序，各写明后来怎样：改了、维持，或者为什么没有交去裁定（像读者定的只提示）。"""
    facts = Facts(store, snapshot)
    if not facts.names_versions:
        return []
    order = facts.orders.get(order_id(MERGE, str(ROUNDS[RETRANSLATE])))
    verdicts = {} if order is None or not order.settled else facts._verdicts(order)
    asked = {} if order is None else {u["check_data"]["finding_id"]: u for u in order.units if "doubt" in u["payload"]}
    out = []
    for f in facts.name_findings():
        unit = asked.get(f["finding_id"])
        if unit is None:
            table = facts.table_at(None if order is None else order.names_version)
            result = e_names.why_not_asked(table, facts.segments[f["segment_id"]]["text"], f) or "还没有裁定"
        elif unit["unit_id"] not in verdicts:
            result = "还没有裁定" if not order.settled else "裁定没有办成，维持原定"
        else:
            now = verdicts[unit["unit_id"]]["translation"]
            result = "维持原定" if now == unit["payload"]["translation"] else f"裁定改作“{now}”"
        out.append({**{k: f[k] for k in ("segment_id", "source", "scope", "source_quote", "quote")}, "why": f["issue"], "result": result})
    return out


def web_segments(states: dict[str, SegmentState]) -> dict[str, dict[str, Any]]:
    """网页和发布记录用的形状。"""
    return {sid: {"state": s.state, "translation_version_id": s.translation_version_id} for sid, s in states.items()}


def missing_items(store: Any, snapshot: dict[str, Any], states: dict[str, SegmentState]) -> dict[str, list[dict[str, Any]]]:
    """四种没办成的。pages 是原书第几页；没对校的一项是一页或一道页界（前后两页）。"""
    numbers = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    unread = [{"page_id": p, "pages": [numbers[p]]} for p in snapshot["pending_pages"]]
    unproofread: list[dict[str, Any]] = [
        {"kind": "页", "page_id": p, "pages": [n]} for p, n in numbers.items()
        if snapshot["page_progress"][p]["page_content_kind"] != NOT_ASKED and (p in snapshot["pending_pages"] or snapshot["page_progress"][p]["proofread_state"] not in _PROOFREAD_DONE)
    ]
    between = {f"{p}_{q}": [numbers[p], numbers[q]] for p, q in zip(numbers, list(numbers)[1:])}
    unproofread += [{"kind": "页界", "boundary_id": b, "pages": between[b]} for b in snapshot["unchecked_boundaries"]]

    def segments(state: str) -> list[dict[str, Any]]:
        return [{"segment_id": s["segment_id"], "pages": [numbers[p] for p in s["pages"]],
                 "reasons": list(states[s["segment_id"]].reasons)}
                for s in snapshot["segments"] if states[s["segment_id"]].state == state]

    return {"没抄出来": unread, "没对校": unproofread, "没译成": segments(UNTRANSLATED), "没校完": segments(UNFINISHED)}
