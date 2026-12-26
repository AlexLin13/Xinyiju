"""改了原文、改了译名以后牵连到谁：只找，不改，不花钱。

三路并在一起，去重：派工单里实际用过旧版的（只当前后文的也算）、前后文换了人的、范围变了的整体判断（只列提示）。
每一段从它上一次“看过”算起：翻译关译成以后，读者改过它的译文、采纳过它的建议、说过不用动，都算看过一次。
找不到派工依据的，明说“说不清”，不当成不受影响。远处意思上的关联找不全，这里不保证。
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any

from . import commission as cm
from . import d_draft as d
from . import e_names, e_state, edition, quote, r_state
from .config import DEFAULT_CONFIG
from .d_deliver import read_snapshot
from .e_batch import _Draft
from .models import NOTE_MARKER_RE

SOURCE_MOVED, NAME_MOVED, NO_WORDS = "原文牵连", "译名", "补译"
GUIDE = r_state.GUIDE  # 导读只有一篇，就用这个名字当它的号
MAY_MISS = "意思上隔得很远的关联找不全，这里列的可能有漏。"


@dataclass
class Item:
    """一处受牵连的：段号、AI 注的号，或者“导读”。near 为假的列出来，默认不送：
    regrouped 是拆开、并起来、改挂这些，读者看到的字没有变；其余是同一张单里远远见过旧字的。"""

    segment_id: str
    kind: str
    near: bool
    why: list[str]
    old_source: str = ""
    names: list[tuple[str, str]] = field(default_factory=list)  # 还写着的旧译法 → 新译法
    regrouped: bool = False


@dataclass
class Ripple:
    items: list[Item]
    unknown: list[str]           # 找不到当时用了哪些前后文，不能说不受影响
    hints: list[str]             # 译名表、注、导读这些，要不要重看由读者定
    changed: dict[str, tuple[str, str]]  # 改过的段 → （原来的原文，现在的原文）


class _Then:
    """某一版底本，和按段查前后文用的。"""

    def __init__(self, store: Any, version: int) -> None:
        self.snapshot = read_snapshot(store, version)
        self.by_id = {s["segment_id"]: s for s in self.snapshot["segments"]}
        self.draft = _Draft(self.snapshot)

    def around(self, ids: list[str], count: int) -> tuple[list[str], list[str]]:
        """这几段（一家）外头，前面几段、后面几段，都从挨得最近的数起。"""
        if not any(self.by_id[s]["text"].strip() for s in ids):
            return [], []
        before, after = self.draft.context(ids[0], ids[-1], ids, count)
        return list(before)[::-1], list(after)

    def users(self, sid: str) -> set[str]:
        """一条注、一张表、一张图挂在谁身上。"""
        return set(self.by_id[sid]["belongs_to"]) | {
            s for s, seg in self.by_id.items() if sid in NOTE_MARKER_RE.findall(seg["text"])}


def _seen(text: str, *, joined: bool = False) -> str:
    """只留字，用来比两版原文：注号挪了、换了不算改字。joined：拆并前后比，接口上的空白、连字符也不算。"""
    text = NOTE_MARKER_RE.sub("", text)
    return re.sub(r"[\s\-\u00ad\u2010\u2011]+", "", text) if joined else text


def _note_marks(text: str, root: dict[str, str]) -> list[str]:
    """段里引着哪几条注；拆并以后换了内部号的算同一条。"""
    return [root.get(n, n) for n in NOTE_MARKER_RE.findall(text)]


def _what_changed(old: str, new: str) -> str:
    """原文改了哪几个字，写给读者和复看的模型看。"""
    a, b = (re.findall(r"\w+|\W", _seen(x)) for x in (old, new))
    said = []
    for tag, i, j, x, y in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        was, now = "".join(a[i:j]).strip(), "".join(b[x:y]).strip()
        if tag != "equal" and (was or now):
            said.append(f"“{was}”改成“{now}”" if was and now else f"添了“{now}”" if now else f"去掉“{was}”")
    return "、".join(said[:3]) + (f"等 {len(said)} 处" if len(said) > 3 else "") if said else "只有空白变了"


def _same_nearby(a: list[str], b: list[str]) -> bool:
    """从最近的一段数起，挨着的还是不是原来那几家；一家拆成几段、几段并成一家的，不算换。"""
    a, b = ([k for k, _ in groupby(x)] for x in (a, b))
    n = min(len(a), len(b))
    return a[:n] == b[:n] and bool(a) == bool(b)


def _roots(segments: dict[str, Any]) -> dict[str, str]:
    """有来历上牵连的段合成一家，各取一个代表：拆、并、再拆再并，都在一家里。"""
    root = {s: s for s in segments}

    def top(s: str) -> str:
        while root[s] != s:
            s = root[s]
        return s

    for sid, seg in segments.items():
        for old in seg["derived_from"]:
            if old in root:
                a, b = sorted((top(sid), top(old)))
                root[b] = a
    return {s: top(s) for s in segments}


def find(store: Any, now: edition.Edition | None = None) -> Ripple:
    now = now or edition.current(store)
    edits = now.edits
    if not edits.last_change and not retitled(store, edits):
        return Ripple([], [], [], {})
    sealed, count = e_state.sealed_version(store), DEFAULT_CONFIG.context_segments
    drafts: dict[int, _Then] = {}

    def draft(version: int) -> _Then:
        if version not in drafts:
            drafts[version] = _Then(store, version)
        return drafts[version]

    current = draft(now.snapshot["snapshot_version_id"])
    segments = d.adopted(store, "segment")
    root = _roots(segments)
    moved_since: dict[int, dict[str, tuple[str, str]]] = {}
    kin_now, kin_then = _families(current, root), {}
    checked = _checked(edits)
    shown = _shown_by_orders(store)
    came: dict[str, list[tuple[int, str]]] = {}  # 段 → 各版译文里由派工单交来的：（版本号，单号）。只取这两列，全书一次
    for r in store.conn.execute("SELECT artifact_id, version_id, source_order_id FROM artifact_versions "
                                "WHERE artifact_kind = 'translation' AND source_order_id IS NOT NULL ORDER BY version_id"):
        came.setdefault(r["artifact_id"], []).append((int(r["version_id"]), r["source_order_id"]))
    named = {t["segment_id"] for t in (quote.table(store) or {"titles": []})["titles"]}
    items: dict[str, Item] = {}
    unknown: list[str] = []
    changed: dict[str, tuple[str, str]] = {}

    def add(sid: str, kind: str, near: bool, why: str, *, regrouped: bool = False) -> Item:
        item = items.setdefault(sid, Item(sid, kind, near, [], regrouped=regrouped))
        item.near |= near
        item.regrouped &= regrouped
        if why not in item.why:
            item.why.append(why)
        return item

    for sid, state in now.states.items():
        version = edits.draft_after(checked.get(sid, 0)) or sealed
        if state.state == "没译成" and set(state.reasons) & {r_state.HALF, r_state.LATER_TEXT, r_state.INSERTED}:
            add(sid, NO_WORDS, True, state.reasons[0])
            continue
        if state.translation_version_id is None or version == current.snapshot["snapshot_version_id"]:
            continue
        then = draft(version)
        family = [x for x in d.ancestors(segments, sid) if x in then.by_id] or [
            x for x in then.by_id if sid in d.ancestors(segments, x)]
        if version not in moved_since:
            moved_since[version], kin_then[version] = _moved(then, current, segments, root), _families(then, root)
        moved = moved_since[version]
        changed.update({k: v for k, v in moved.items() if k not in changed})
        text = "\n".join(then.by_id[x]["text"] for x in family)
        mine = current.by_id[sid]
        old = then.by_id.get(sid)
        if old is None:
            own = now.protected.get(f"{r_state.WORDS}:{sid}")
            if len(family) > 1 and own != "":  # 两截译文是程序接起来的，读起来顺不顺要看；整段译文由读者自己写的不用
                add(sid, SOURCE_MOVED, own is None, f"译文是把 {'、'.join(family)} 的几截直接接起来的，还没有人通读过", regrouped=own is not None)
            if any(x in moved for x in family):
                add(sid, SOURCE_MOVED, True, "这一段的原文改过")
                add(sid, SOURCE_MOVED, True, f"原文{_what_changed(text, _family_text(current, sid, root))}")
            elif not family:
                add(sid, SOURCE_MOVED, True, "是后来才有的一段")
            elif any(r_state.HALF in now.states[x].reasons for x in current.by_id if x != sid and root[x] == root[sid]):
                add(sid, SOURCE_MOVED, True, f"是从 {'、'.join(family)} 拆出来的，译文没有跟着断开，可能还带着另一半的话")
            else:
                add(sid, SOURCE_MOVED, False, f"是 {'、'.join(family)} {'并成' if len(family) > 1 else '拆出来'}的，字没有变", regrouped=True)
        elif _seen(old["text"]) != _seen(mine["text"]):
            add(sid, SOURCE_MOVED, True, "这一段的原文改过")
            add(sid, SOURCE_MOVED, True, f"原文{_what_changed(old['text'], mine['text'])}")
        elif _note_marks(old["text"], root) != _note_marks(mine["text"], root):
            add(sid, SOURCE_MOVED, False, "注号挪过，字没有变", regrouped=True)
        if family:
            # 拆成几段的，头一段只管前面、末一段只管后面，中间隔着自家的不算
            kin = kin_now[root[sid]]
            sides = [(a, b) for a, b, end in zip(then.around(kin_then[version][root[sid]], count), current.around(kin, count), (kin[0], kin[-1]))
                     if end == sid]
            if near := [x for a, _ in sides for x in a if x in moved]:
                add(sid, SOURCE_MOVED, True, f"挨着的 {'、'.join(near)} 原文改过")
            elif not all(_same_nearby([root[x] for x in a], [root[x] for x in b]) for a, b in sides):
                add(sid, SOURCE_MOVED, True, "前后挨着的段换了")
        if old is not None:
            if mine["role"] in ("原注", "表", "图") and {root[s] for s in then.users(sid)} != {root[s] for s in current.users(sid)}:
                add(sid, SOURCE_MOVED, False, "挂到别的段去了，字没有变", regrouped=True)
        order = _origin(now, segments, sid, came, named)
        if order is None:
            if moved and sid not in items:
                unknown.append(sid)
        elif far := [x for x in moved if root[x] != root[sid] and x in shown.get(order, ())]:
            add(sid, SOURCE_MOVED, False, f"当初译这一段时，一起看过 {'、'.join(far)} 的旧原文")
        if sid in items:
            items[sid].old_source = text

    for sid, was in changed.items():  # 同字异段：别处印着一字不差的一段，不替读者跟着改，列出来由他定
        for x in _same_words(current, was[0], sid):
            if x not in changed and checked.get(x, 0) < edits.touched.get(("segment", sid), 0):
                add(x, SOURCE_MOVED, False, f"原文和 {sid} 改以前的一字不差，那一段改过了，这一段没有动")
    hints = _whole(store, now, edits, sealed, current, draft, segments, checked, root)
    for sid, pairs in _old_names(store, now, checked).items():
        for what, old, new in pairs:
            add(sid, NAME_MOVED, True, f"还写着旧{what}“{old}”，现在定的是“{new}”").names.append((old, new))
    at = {s["segment_id"]: i for i, s in enumerate(now.snapshot["segments"])}
    return Ripple(sorted(items.values(), key=lambda i: (at.get(i.segment_id, len(at)), i.segment_id)), unknown, hints, changed)


def _lookers(one: _Then, sid: str) -> list[str]:
    """谁的前后文里有这一段。隔着表、注、图也算挨着，所以前后各看几十段就够。"""
    order = list(one.by_id)
    at = order.index(sid)
    return [x for x in order[max(at - 40, 0):at + 41] if x != sid and any(
        sid in side for side in one.around([x], DEFAULT_CONFIG.context_segments))]


def _same_words(one: _Then, text: str, sid: str) -> list[str]:
    """别处一字不差的段。只有记号、标点的（分隔用的星号）不算。"""
    return [x for x, s in one.by_id.items() if x != sid and s["text"] == text] if re.search(r"\w{2}", text) else []


def foresee(store: Any, now: edition.Edition, *, source: Any = (), words: Any = (), after: dict[str, str] | None = None,
            renamed: Any = ()) -> list[dict[str, Any]]:
    """落笔以前先看：这样改可能牵连到谁，每处写明为什么，读者自己定过的标 locked。只看，不改，不花钱。

    source 是原文、次序、拆并、归属要动的段，words 是译文要动的段，after 是动完以后各段的原文（不给就当不知道会改成什么），
    renamed 是换掉的译名（旧的, 新的）。找法和落笔以后的 find 同一个意思，只是这时还没有新底本可比。
    """
    then, notes, table = _Then(store, now.snapshot["snapshot_version_id"]), d.adopted(store, "ai_note"), quote.table(store)
    source, touched = [s for s in source if s in then.by_id], {*source, *words}
    why: dict[str, list[str]] = {}

    def add(uid: str, words_: str) -> None:
        if uid not in touched and words_ not in why.setdefault(uid, []):
            why[uid].append(words_)

    for sid in source:
        old, new = then.by_id[sid]["text"], None if after is None else after.get(sid, "")
        for x in _lookers(then, sid):
            add(x, f"挨着 {sid}，当初译它时一起看过这段原文")
        for x in then.users(sid) | {n for n in NOTE_MARKER_RE.findall(old) if n in then.by_id} | {
                x for x, s in then.by_id.items() if sid in s["belongs_to"]}:
            add(x, f"和 {sid} 挂在一起（注、表、图的归属）")
        for x in _same_words(then, old, sid):
            add(x, f"原文和 {sid} 一字不差，不会跟着改")
        if new != old:
            for name in dict.fromkeys(n["source"] for n in (table or {"names": []})["names"] if (n["source"] in old) != (n["source"] in (new or ""))):
                add("译名表", f"“{name}”在 {sid} 的原文里{'可能会' if new is None else ''}多了或者少了")
            if (guide := store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")) is not None and guide.content["paragraphs"]:
                add(GUIDE, "是照原来的译稿写的")
    for sid in words:
        for x in _same_words(then, then.by_id[sid]["text"], sid) if sid in then.by_id else ():
            add(x, f"原文和 {sid} 一字不差，译文不会跟着改")
    for nid, note in sorted(notes.items()):
        if note["segment_id"] in touched and note["state"] == r_state.NOTE_IN_USE:
            add(nid, f"这条 AI 注注的就是 {note['segment_id']}")
    for old, new in renamed:
        for use in uses(store, now, old, new):
            add(use["id"] or use["where"], f"还写着旧译法“{old}”")
    at = {s: i for i, s in enumerate(then.by_id)}

    def locked(uid: str) -> bool:
        if uid == GUIDE:
            return f"{GUIDE}:{d.BOOK_ID}" in now.protected
        return any(f"{what}:{uid}" in now.protected for what in ([r_state.NOTE] if uid in notes else [r_state.WORDS, r_state.SOURCE]))

    return [{"id": uid, "why": said, "locked": locked(uid)} for uid, said in sorted(why.items(), key=lambda x: (at.get(x[0], len(at)), x[0]))]


def _checked(edits: r_state.Edits) -> dict[str, int]:
    """段 → 最后一次看过它的是第几个动作。拆并出来的，照最早看过的那个旧段算。"""
    out: dict[str, int] = {}
    for a in edits.actions:
        for old, ids in a["moved"]:
            for sid in ids:
                out[sid] = min(out.get(sid, out.get(old, 0)), out.get(old, 0))
        out.update(dict.fromkeys(a["checked"], a["number"]))
    return out


def _moved(then: _Then, current: _Then, segments: dict[str, Any], root: dict[str, str]) -> dict[str, tuple[str, str]]:
    """两版底本之间原文真变过的段：旧号 → 前后两种原文。只是拆开、并起来、换了内部号的不算；拆并过又改了字的，一家一起算变过。"""
    out, now = {}, _families(current, root)
    for family, ids in _families(then, root).items():
        new, split = "\n".join(current.by_id[s]["text"] for s in now.get(family, [])), now.get(family) != ids
        if _seen("\n".join(then.by_id[s]["text"] for s in ids), joined=split) != _seen(new, joined=split):
            for sid in ids:
                if sid not in current.by_id or _seen(then.by_id[sid]["text"]) != _seen(current.by_id[sid]["text"]):
                    out[sid] = (then.by_id[sid]["text"], new if sid not in current.by_id else current.by_id[sid]["text"])
    return out


def _families(one: _Then, root: dict[str, str]) -> dict[str, list[str]]:
    """各家现有的几段，照全书先后。"""
    out: dict[str, list[str]] = {}
    for sid in one.by_id:
        out.setdefault(root[sid], []).append(sid)
    return out


def _family_text(one: _Then, sid: str, root: dict[str, str]) -> str:
    """同一家的几段照先后连起来；拆过并过的，一家一起比。"""
    return "\n".join(s["text"] for x, s in one.by_id.items() if root[x] == root[sid])


def _shown_by_orders(store: Any) -> dict[str, set[str]]:
    """翻译关的每张单，给出过原文的各段：自己办的、当前后文的。定名那张单给过全书，不算进来。"""
    out: dict[str, set[str]] = {}
    for row in store.conn.execute("SELECT order_id, target_units_json, step_materials_json FROM work_orders WHERE process_name = 'translate'"):
        materials = json.loads(row["step_materials_json"]).get("step1", {})
        out[row["order_id"]] = {m["segment_id"] for k in ("prev_context", "next_context") for m in materials.get(k, [])} | {
            u["unit_id"] for u in json.loads(row["target_units_json"])}
    return out


def _origin(now: edition.Edition, segments: dict[str, Any], sid: str, came: dict[str, list[tuple[int, str]]], named: set[str]) -> str | None:
    """现在这份译文追到头是哪张翻译单交来的；定名时译的题名记“定名”。追不到的交回空。"""
    limit = now.states[sid].translation_version_id
    for x in d.ancestors(segments, sid):
        for version, order in reversed(came.get(x, [])):
            if version <= limit:
                return order
    return "定名" if sid in named else None


def _whole(store: Any, now: edition.Edition, edits: r_state.Edits, sealed: int, current: _Then, draft: Any,
           segments: dict[str, Any], checked: dict[str, int], root: dict[str, str]) -> list[str]:
    """范围变了的整体判断：译名表、注、导读。只提示。"""
    version = edits.draft_after(checked.get(r_state.WHOLE, 0)) or sealed
    out: list[str] = []
    if version != current.snapshot["snapshot_version_id"]:
        moved = _moved(draft(version), current, segments, root)
        homes = {root[s]: s for s in moved}.values()
        pairs = [(_family_text(draft(version), s, root), _family_text(current, s, root)) for s in homes]
        names = list(dict.fromkeys(n["source"] for n in (quote.table(store) or {"names": []})["names"]
                                   if any((n["source"] in a) != (n["source"] in b) for a, b in pairs)))
        if names:
            out.append(f"译名表：{'、'.join(names)} 在改过的原文里多了或者少了，要不要重看这几个译名")
        notes = [nid for nid, n in d.adopted(store, "ai_note").items() if n["state"] == r_state.NOTE_IN_USE
                 and {n["segment_id"], *d.ancestors(segments, n["segment_id"])} & set(moved)]
        if notes:
            out.append(f"AI 注：{'、'.join(notes)} 注的那一段原文改过，要不要重看")
        guide = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
        if moved and guide is not None and guide.content["paragraphs"]:
            out.append("导读：是照原来的译稿写的，原文改过几处，要不要重看")
    for old, new in renamed(store, edits, checked.get(r_state.WHOLE, 0)):
        for use in uses(store, now, old, new):
            if use["where"] == "书名":
                out.append(f"书名：还写着旧译名“{old}”，现在定的是“{new}”，要改请直接改书名，不花钱")
    return out


# --- 译名 ---


def renamed(store: Any, edits: r_state.Edits, since: int = 0) -> list[tuple[str, str]]:
    """第几个动作以后用过、现在不用了的译法 → 现在译名表里定的那一个。

    改过几回的，只认现在这一个；改回去的、退回旧版的，自然不算。旧译法本来就是现在译法的一部分的，是短称，也不算。
    """
    table = quote.table(store)
    if table is None:
        return []
    have = {(n["source"], n["scope"]) for n in table["names"]}
    versions = {x[k] for a in edits.actions[since:] for x in a["changes"] if x["kind"] == "name_table" for k in ("before", "after") if x[k]}
    used = [{"names": [{"source": n["source"], "scope": n["scope"], "before": [n["translation"]]}
                       for n in r.content["names"] if (n["source"], n["scope"]) in have]}
            for _, r in sorted(store.get_artifacts_by_version_ids(versions).items())]
    return [(old, row["translation"]) for old, rows in e_names.old_words(used, table).items() for row in rows if old and old not in row["translation"]]


def retitled(store: Any, edits: r_state.Edits, since: int = 0) -> list[tuple[str, str]]:
    """第几个动作以后用过、现在不用了的书名 → 现在的书名。从头算的，连出网页以前（确认开译以后）改的也算，两时候改结果一样。"""
    now, first = cm.book_title(store), store.get_book_meta()["title"]
    versions = [] if since else cm.name_chain(store)
    versions += [x[k] for a in edits.actions[since:] for x in a["changes"] if x["kind"] == "name_table" for k in ("before", "after")]
    had = store.get_artifacts_by_version_ids({v for v in versions if v})
    titles = [(had[v].content["book_title"]["text"] or first) if v else first for v in versions] if len(versions) > 1 else []
    return [(old, now) for old in dict.fromkeys(titles) if old != now]


def uses(store: Any, now: edition.Edition, old: str, new: str = "") -> list[dict[str, Any]]:
    """还写着旧译法的地方：译文、题名、书名、注、导读。只比字，同形不同义的也会列进来；字面上已经是新译法的不列。"""
    out: list[dict[str, Any]] = []

    def look(where: str, uid: str, text: str) -> None:
        if found := e_names.still_old(text, {old: [new]}):
            out.append({"where": where, "id": uid, "count": len(found), "text": _snippet(text, *found[0][:2])})

    versions = store.get_artifacts_by_version_ids(s.translation_version_id for s in now.states.values() if s.translation_version_id)
    for s in now.snapshot["segments"]:
        version = now.states[s["segment_id"]].translation_version_id
        if version:
            look("题名" if s["role"] == "标题" else "译文", s["segment_id"], versions[version].content["translation"])
    look("书名", "", now.title)
    for nid, note in d.adopted(store, "ai_note").items():
        if note["state"] == r_state.NOTE_IN_USE:
            look("注", nid, note["text"])
    guide = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
    if guide is not None:
        look("导读", GUIDE, "\n".join(guide.content["paragraphs"]))
    return out


def _snippet(text: str, start: int, end: int, around: int = 12) -> str:
    return ("……" if start > around else "") + text[max(start - around, 0):end + around] + ("……" if end + around < len(text) else "")


def _old_names(store: Any, now: edition.Edition, checked: dict[str, int]) -> dict[str, list[tuple[str, str, str]]]:
    """改过译名、书名以后还写着旧的、读者也没有说过不用动的段、AI 注和导读；各是旧的什么、旧的、新的。"""
    known: dict[int, list[tuple[str, str, str]]] = {}

    def changed(since: int) -> list[tuple[str, str, str]]:
        if since not in known:
            known[since] = [("译名", *pair) for pair in renamed(store, now.edits, since)]
            known[since] += [("书名", *pair) for pair in retitled(store, now.edits, since)]
        return known[since]

    out: dict[str, list[tuple[str, str, str]]] = {}
    for what, old, new in changed(0):
        for use in uses(store, now, old, new):
            sid = use["id"]
            if use["where"] != "书名" and (what, old, new) in changed(checked.get(sid, 0)):
                out.setdefault(sid, []).append((what, old, new))
    return out
