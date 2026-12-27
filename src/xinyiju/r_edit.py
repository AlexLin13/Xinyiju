"""直接改书：读者写什么就是什么，程序照写，不请模型，不花钱。

- 一次交一批，算一个动作，全部在一个事务里：有一条过期、有一条写不进去，整批不动，逐条列出来。
- 每条都要写明看的是哪一版（seen）。版本由 r_state.stamps 算，改出去又改回来的也认得出。
- 注号、看不清的地方，读者看到的是〔注 1〕、【此处识别不清晰】，存的是内部记号，只在这里来回换。
- 改译文只动本处。改了原文就钉一份新底本；会牵连到谁，由 r_review 去找，这里只写。
"""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import commission as cm
from . import d_draft as d
from . import decisions, e_publish, e_state, e_store, edition, front_desk, quote, r_state
from .d_deliver import pinned_now
from .models import BlockSourceRef, GAP_MARKER_RE, MALFORMED_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT
from .r_state import AUTHOR, GUIDE, NAME, NOTE, SOURCE, TITLE, WORDS
from .storage import TERMINAL_ORDER_STATUSES
from .segment_body import (
    HYPHEN_CHARS,
    JOIN_ADD_SPACE,
    JOIN_AS_IS,
    JOIN_REMOVE_HYPHEN,
    SEAM_JOIN_MODES,
    SegmentBody,
    SegmentRefused,
    TextSource,
    _marker_units,
)

READER = quote.READER
_MARK = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
_LOOKS_LIKE_LABEL = re.compile(r"〔注[^〕\n]*〕|" + re.escape(UNNUMBERED_GAP_TEXT[:-1]) + r"[^】\n]*】")
_MAIN = ("正文", "标题")


class Outdated(RuntimeError):
    """看的已经不是现在这一版。items 逐条写是哪一处。"""

    def __init__(self, items: list[str]) -> None:
        self.items = items
        super().__init__("这几处在你看过以后又变了，整批都没有动，请重新看过再改：" + "；".join(items))


class NeedsYes(RuntimeError):
    """写以前要读者先点头的。words 逐条写会怎样，token 是这一批的码。"""

    def __init__(self, words: list[str], token: str) -> None:
        self.words, self.token = words, token
        super().__init__("；".join(words))


# --- 记号，读者看的样子和存的样子 ---


def marks_in(text: str) -> list[str]:
    return [m.group(0) for m in _MARK.finditer(text)]


def labels(texts: Iterable[str], note_numbers: dict[str, str]) -> dict[str, str]:
    """内部记号 → 读者看的样子。一段的原文和译文一起给，两边写法就一样；同一个样子有几处的，后面标 ·2、·3。

    note_numbers：原注的段号 → 书上印的注号。
    """
    texts = list(texts)
    plain = "\n".join(_MARK.sub("", t) for t in texts)
    out: dict[str, str] = {}
    for raw in dict.fromkeys(m for t in texts for m in marks_in(t)):
        if raw.startswith("[[注:"):
            number = note_numbers.get(raw[4:-2], raw[4:-2])
            head, tail = f"〔注 {number}".rstrip(), "〕"
        else:
            head, tail = UNNUMBERED_GAP_TEXT[:-1], UNNUMBERED_GAP_TEXT[-1]
        name, n = head + tail, 1
        while name in plain or name in out.values():
            n += 1
            name = f"{head}·{n}{tail}"
        out[raw] = name
    return out


def to_reader(text: str, names: dict[str, str]) -> str:
    return _MARK.sub(lambda m: names[m.group(0)], text)


def from_reader(text: Any, names: dict[str, str], old: str = "") -> str:
    """读者写的换成存的。别的字一个不动；认不得的记号不猜，也不许直接写内部记号。old 是原来存的那一份。"""
    if not isinstance(text, str):
        raise ValueError("写的必须是文字")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\0" in text or any("\ud800" <= c <= "\udfff" for c in text):
        raise ValueError("里面有存不进去的字符")
    if _MARK.search(text) or MALFORMED_MARKER_RE.search(text):
        raise ValueError("注号请写成〔注 1〕这个样子，不要写 [[ ]] 这种内部记号")
    if names:
        back = {shown: raw for raw, shown in names.items()}
        text = re.sub("|".join(re.escape(x) for x in sorted(back, key=len, reverse=True)), lambda m: back[m.group(0)], text)
    known = Counter(_LOOKS_LIKE_LABEL.findall(old))
    if strange := list((Counter(_LOOKS_LIKE_LABEL.findall(text)) - known).elements()):
        raise ValueError(f"这一段里没有 {'、'.join(strange)}。要把别处的注挂过来，请用“改挂”")
    return text


# --- 一批改动，先在内存里做完 ---


@dataclass
class Done:
    number: int                    # 第几个动作
    what: str
    said: list[str]                # 逐条做了什么
    hints: list[str] = field(default_factory=list)
    source_changed: bool = False   # 原文、次序、拆并、归属动过，要去看牵连


class _Work:
    """一个动作。先把每一条都在内存里做一遍，做得成才 save；光看结果的不 save。

    me 是这个动作存下的头一版的版本号，新的原文字拿它作来源；只看不写的随便给一个。
    """

    def __init__(self, store: Any, now: edition.Edition, me: int) -> None:
        self.store, self.now, self.me = store, now, me
        self.number = now.edits.number + 1
        self.stamps = r_state.stamps(now)
        self.table_stamp = r_state.stamp_of(store, now.edits, "name_table")
        self.draft = d.Draft(store)
        self.old = {s: dict(c) for s, c in self.draft.segments.items()}
        self.old_order = list(self.draft.order)
        records = store.list_adopted_artifacts(artifact_kind="translation")
        self.records = records
        self.words: dict[str, str | None] = {
            sid: records[sid].content["translation"] if s.translation_version_id else None for sid, s in now.states.items()}
        self.old_words = dict(self.words)
        self.states = {sid: {"state": s.state, "reasons": list(s.reasons), "aside": sid in now.aside} for sid, s in now.states.items()}
        self.old_states = json.loads(json.dumps(self.states))
        self.table = quote.table(store)
        self.old_table = self.table
        self.seams = d.adopted(store, "seam")
        self.changed_seams: set[str] = set()
        self.marks: dict[str, list[str]] = dict(now.snapshot.get("reader_marks", {}))
        self.closed: list[str] = list(now.snapshot.get("closed_gaps", []))
        self.dropped: list[str] = list(now.edits.actions[-1].get("dropped", [])) if now.edits.actions else []  # 读者删去的段
        self.dropped_before = list(self.dropped)
        self.asks: list[str] = []  # 写以前要读者先点头的
        self.fixed: list[str] = []
        self.checked: list[str] = []
        self.moved: list[list[Any]] = []
        self.said: list[str] = []
        self.hints: list[str] = []
        self.used: set[tuple[str, str]] = set()
        self.notes = d.adopted(store, "ai_note")      # AI 注，照现在采用的
        self.old_notes = dict(self.notes)
        guide = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
        self.guide = self.old_guide = None if guide is None else guide.content
        self.reworded: set[str] = set()   # 译文换过的段，字一样也算新的一版
        self.next_segment = d.next_number(self.draft.segments, "U")
        self.retitled: tuple[str, str] | None = None  # 改过书名：旧的、新的
        self.followed: set[str] = set()   # 跟着书名换了字的题名，不算读者单独改定的
        self.rehung: list[str] = []       # 重新定位过的 AI 注，照落笔以后的那一版译文认
        self.pieces = 0                   # 这个动作里第几处新字，来源各记各的

    # --- 小件 ---

    def source(self, page: str) -> TextSource:
        self.pieces += 1
        return TextSource.from_decision(page, f"{r_state.revision_id(self.number)}-{self.pieces}", self.me)

    def names(self, *segment_ids: str) -> dict[str, str]:
        numbers = {sid: c["note_no"] for sid, c in self.draft.segments.items()}
        return labels([t for sid in segment_ids for t in (self.draft.segments[sid]["text"], self.words[sid] or "")], numbers)

    def where(self, sid: str) -> str:
        page_no = {p["page_id"]: p["source_page_no"] for p in self.now.snapshot["pages"]}
        pages = "、".join(str(page_no[p]) for p in self.draft.pages_of(sid))
        return f"原书第 {pages} 页的{self.draft.segments[sid]['role']} {sid}"

    def take(self, item: dict[str, Any], key: str = "id", side: str = "") -> str:
        """side 空着是整段都动（拆并、改挂），和同一批里别的改法都冲突；原文、译文各改各的不冲突。"""
        sid = item.get(key)
        if not isinstance(sid, str) or sid not in self.states:
            raise ValueError(f"书里现在没有 {sid!r} 这一段")
        if any(s == sid and (x == side or not x or not side) for s, x in self.used):
            raise ValueError(f"同一批里 {sid} 写了两次")
        self.used.add((sid, side))
        return sid

    def put_words(self, sid: str, text: str) -> None:
        self.words[sid] = text
        self.reworded.add(sid)

    def find(self, text: str, words: Any, names: dict[str, str], what: str) -> tuple[int, int]:
        """读者点的那几个字在哪里；要正好出现一次。"""
        words = from_reader(words, names, text)
        span = d.quote_range(text, words)
        if span is None:
            raise ValueError(f"{what}里“{to_reader(words, names)}”{'不止一处，多写几个字' if words and words in text else '找不到'}")
        return span

    # --- 各种改法 ---

    def _words(self, item: dict[str, Any]) -> None:
        sid = self.take(item, side=WORDS)
        old, state = self.words[sid], self.states[sid]
        if state["state"] == "无文字":
            raise ValueError(f"{self.where(sid)} 没有字，没有译文可改")
        names = self.names(sid)
        text = from_reader(item.get("text"), names, old or "")
        if not text.strip():
            raise ValueError(f"{self.where(sid)} 的译文不能空着")
        allowed = Counter(marks_in(self.draft.segments[sid]["text"])) | Counter(marks_in(old or ""))
        if extra := Counter(marks_in(text)) - allowed:
            raise ValueError(f"{self.where(sid)} 里 {'、'.join(names[x] for x in extra)} 多写了")
        if text != old:
            self._settle_words(sid, text, "译文照你写的改了")

    def _settle_words(self, sid: str, text: str, said: str) -> None:
        """读者定下这一段的译文。别处的不跟着动：注挂不住了、别的段原文一模一样，都只说出来。"""
        old = self.words[sid] or ""
        self.put_words(sid, text)
        self.states[sid].update(state="译成", reasons=[])
        self.fixed.append(f"{WORDS}:{sid}")
        self.checked.append(sid)
        self.said.append(f"{self.where(sid)}：{said}")
        for nid, note in self.notes.items():
            if note["segment_id"] == sid and note["state"] == r_state.NOTE_IN_USE and note["quote"] \
                    and old.count(note["quote"]) == 1 != text.count(note["quote"]) and self.draft.segments[sid]["role"] != "表":
                self.hints.append(f"AI 注 {nid} 原来挂在“{note['quote']}”后面，现在挂不住了，列为待定位；要重新挂请用“挂注”")
        mine = self.draft.segments[sid]["text"]
        if twins := [s for s in self.draft.order if s != sid and self.draft.segments[s]["text"] == mine]:
            self.hints.append(f"{'、'.join(twins)} 的原文和这一段一字不差，译文没有跟着动")

    def _old_words(self, item: dict[str, Any]) -> None:
        """单段采用旧稿：以那一版的字作一次新的改定。中间的各版都留着。"""
        sid, no = self.take(item, side=WORDS), item.get("no")
        had = {r.version_no: r for r in self.store.list_artifact_versions(sid, artifact_kind="translation")}
        if type(no) is not int or no not in had:
            raise ValueError(f"{self.where(sid)} 没有第 {no} 版译文")
        text = had[no].content["translation"]
        allowed = Counter(marks_in(self.draft.segments[sid]["text"])) | Counter(marks_in(self.words[sid] or ""))
        if Counter(marks_in(text)) - allowed:
            raise ValueError(f"第 {no} 版里有现在这一段没有的注号或者看不清的地方，不能照搬；请照它的字自己改")
        if text != self.words[sid]:
            self._settle_words(sid, text, f"译文换回第 {no} 版的字")

    def _swap(self, item: dict[str, Any]) -> None:
        """只换点名的那一处字，别处一样的不动。"""
        sid = item.get("id")
        old, a, b = self.words.get(sid) or "", item.get("old"), item.get("new")
        if not all(isinstance(x, str) and x for x in (a, b)) or _MARK.search(a):
            raise ValueError("要写明换哪几个字、换成什么")
        spots = [m.start() for m in re.finditer(re.escape(a), old)]
        at = item.get("at") or (1 if len(spots) == 1 else 0)
        if type(at) is not int or not 1 <= at <= len(spots):
            raise ValueError(f"{sid} 的译文里“{a}”有 {len(spots)} 处，要写明是第几处")
        start = spots[at - 1]
        names = self.names(sid) if sid in self.states else {}
        self._words({**item, "text": to_reader(old[:start], names) + b + to_reader(old[start + len(a):], names)})

    def _source(self, item: dict[str, Any]) -> None:
        sid = self.take(item, side=SOURCE)
        body, seg, names = self.draft.body(sid), self.draft.segments[sid], self.names(sid)
        text = from_reader(item.get("text"), names, body.text)
        if not text.strip() and seg["role"] != "图":
            raise ValueError(f"{self.where(sid)} 的原文不能空着；要去掉这一段，请把它并到前后一段里")
        allowed = Counter(marks_in(body.text)) | Counter(marks_in(self.words[sid] or ""))
        if extra := Counter(marks_in(text)) - allowed:
            raise ValueError(f"{self.where(sid)} 里 {'、'.join(names[x] for x in extra)} 多写了")
        if text == body.text:
            return
        self.draft.set_body(sid, self._rewrite(body, text))
        state = self.states[sid]
        if not text.strip():
            state.update(state="无文字", reasons=[])
            self.words[sid] = None
        elif state["state"] == "无文字":
            state.update(state="没译成", reasons=[r_state.LATER_TEXT])
        self.fixed.append(f"{SOURCE}:{sid}")
        self.said.append(f"{self.where(sid)}：原文照你写的改了")

    def _rewrite(self, body: SegmentBody, text: str) -> SegmentBody:
        """只动真正不一样的那几处，别的字照旧记着来自哪一块。从后往前改，前面的位置不动。"""
        if not body.text:
            return body._insert(0, 0, text, self.source(body.unit_pages[0]))
        old, new = _marker_units(body.text), _marker_units(text)
        starts = [0]
        for unit in old:
            starts.append(starts[-1] + len(unit))
        source: dict[str, TextSource] = {}
        for tag, a, b, x, y in reversed(difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()):
            if tag == "equal":
                continue
            put = "".join(new[x:y])
            if a == b:  # 纯添字，借旁边一个字来定位
                a, put = (a - 1, old[a - 1] + put) if a else (0, put + old[0])
                b = a + 1
            page = (d.pages_in_range(body, starts[a], starts[b]) or [body.unit_pages[0]])[0]
            if page not in source:
                source[page] = self.source(page)
            body = body.revise(starts[a], starts[b], put, source[page])
        assert body.text == text
        return body

    def _belongs(self, item: dict[str, Any]) -> None:
        sid, wanted = self.take(item), item.get("belongs_to")
        if not isinstance(wanted, list) or any(x not in self.states or x == sid for x in wanted):
            raise ValueError(f"{sid} 要归到书里现有的别的段")
        wanted = list(dict.fromkeys(wanted))
        if wanted != self.draft.segments[sid]["belongs_to"]:
            self.draft.segments[sid]["belongs_to"] = wanted
            self.fixed.append(f"{SOURCE}:{sid}")
            self.said.append(f"{self.where(sid)}：改归 {'、'.join(wanted) or '（不归哪一段）'}")

    def _hang(self, item: dict[str, Any]) -> None:
        """把一条原注挂到另一段：注号从原来那一处拿掉，原文、译文里各放到点名的字后面。"""
        note, to = self.take(item), item.get("to")
        if self.draft.segments[note]["role"] != "原注" or to not in self.states or to == note:
            raise ValueError("改挂要写明哪一条原注、挂到哪一段")
        raw = f"[[注:{note}]]"
        used = [s for s in self.draft.order if raw in self.draft.segments[s]["text"] or raw in (self.words[s] or "")]
        origin = item.get("from") or None
        if origin not in (used or [None]):
            raise ValueError(f"这条注现在{'挂在 ' + '、'.join(used) if used else '没有挂在哪一段'}，要写明是从哪一段挪走")
        for sid in dict.fromkeys(x for x in (origin, to) if x):
            self.take({"id": sid})
        for side, sid in ((s, x) for s in (SOURCE, WORDS) for x in (origin, to) if x):
            text = self.draft.segments[sid]["text"] if side == SOURCE else self.words[sid]
            if text is None:
                continue
            if sid == origin:
                text = text.replace(raw, "", 1)
            if sid == to:
                text = self._hang_at(text, note, raw, item.get("after_source" if side == SOURCE else "after_words"), side, sid)
            if side == SOURCE and text != self.draft.segments[sid]["text"]:
                self.draft.set_body(sid, self._rewrite(self.draft.body(sid), text))
                self.fixed.append(f"{SOURCE}:{sid}")
            elif side == WORDS and text != self.words[sid]:
                self.put_words(sid, text)
        self.said.append(f"{self.where(note)}：改挂到 {to}")

    def _hang_at(self, text: str, note: str, raw: str, after: Any, side: str, sid: str) -> str:
        printed = f"[[注:{self.draft.segments[note]['note_no']}]]"
        if not after and text.count(printed) == 1:  # 那一段本来就印着这个号，只是没配上
            return text.replace(printed, raw)
        if not after:
            return text + raw
        names = labels([text], {s: c["note_no"] for s, c in self.draft.segments.items()})
        return text[:(end := self.find(text, after, names, f"{sid} 的{side}")[1])] + raw + text[end:]

    def _move(self, item: dict[str, Any]) -> None:
        sid, after = self.take(item), item.get("after")
        if after not in ("", *self.states) or after == sid:
            raise ValueError("要写明排在哪一段后面；排到最前面的写空")
        order = [s for s in self.draft.order if s != sid]
        order.insert(order.index(after) + 1 if after else 0, sid)
        if order != self.draft.order:
            self.draft.order[:] = order
            self.fixed.append(f"{SOURCE}:{sid}")
            self.said.append(f"{self.where(sid)}：排到{after + ' 后面' if after else '最前面'}")

    def _new_segment(self) -> str:
        sid = f"U{self.next_segment:04d}"
        self.next_segment += 1
        return sid

    def _split(self, item: dict[str, Any]) -> None:
        old = self.take(item)
        seg, body, words, state = self.draft.segments[old], self.draft.body(old), self.words[old], self.states[old]
        if seg["role"] == "图" or not body.text:
            raise ValueError("图和没有字的段不能拆")
        where, names = self.where(old), self.names(old)
        at = self.find(body.text, item.get("source_from"), names, f"{old} 的原文")[0]
        if not at:
            raise ValueError("后一段要从中间起，不能从头一个字起")
        halves: list[str | None] = [words, None]
        if words is not None and item.get("words_from"):
            cut = self.find(words, item["words_from"], names, f"{old} 的译文")[0]
            halves = [words[:cut], words[cut:]]
            if not all(h.strip() for h in halves):
                raise ValueError("译文断开的地方，两边都要有字")
        page = d.pages_in_range(body, at, len(body.text))[0]
        seam = next((s.seam_id for k, s in enumerate(body.seams)
                     if body._piece_ranges()[k][1] <= at <= body._piece_ranges()[k + 1][0]), None)
        ids = [self._new_segment(), self._new_segment()]
        for i, (sid, part) in enumerate(zip(ids, body.cut(at, self.source(page)))):
            self.draft.segments[sid] = {**seg, "segment_id": sid, **part.to_content(), "note_no": seg["note_no"] if i == 0 else "",
                                        "retired": False, "derived_from": [old]}
            self.states[sid] = dict(state)
            self.words[sid] = halves[i]
            if halves[i] is not None:
                self.reworded.add(sid)
        if words is not None and halves[1] is None:
            self.states[ids[1]].update(state="没译成", reasons=[r_state.HALF])
        self._seam_now(seam, applied=False, unapplied_reason="读者拆开")
        self._replace([old], ids)
        self.said.append(f"{where}：拆成 {ids[0]} 和 {ids[1]}")

    def _join(self, item: dict[str, Any]) -> None:
        a, b = self.take(item), self.take(item, "next")
        first, second, order = self.draft.segments[a], self.draft.segments[b], self.draft.order
        same = first["role"]
        between = order[order.index(a) + 1:order.index(b)] if order.index(a) < order.index(b) else None
        if same != second["role"] or same == "图":
            raise ValueError("只能并同一种身份的两段，图不能并")
        if between is None or any(self.draft.segments[s]["role"] in ({same} | (set(_MAIN) if same in _MAIN else set())) for s in between):
            raise ValueError(f"{a} 和 {b} 不是紧挨着的前后两段")
        x, y = self.states[a], self.states[b]
        if x["aside"] != y["aside"] or (x["state"] == "不译") != (y["state"] == "不译"):
            raise ValueError("一段译、一段不译的，不能并")
        left, right = self.draft.body(a), self.draft.body(b)
        self.pieces += 1
        seam, fresh = self._open_seam_between(left, right), f"{d.MERGE_SEAM_PREFIX}{r_state.revision_id(self.number)}_{self.pieces}"
        mode = item.get("join") or (self.seams[seam]["join_mode"] if seam else _usual_join(left.text, right.text))
        if mode not in SEAM_JOIN_MODES:
            raise ValueError(f"接法只有{'、'.join(SEAM_JOIN_MODES)}")
        given = item.get("text")
        if given is not None:
            words: str | None = from_reader(given, self.names(a, b), (self.words[a] or "") + (self.words[b] or ""))
            if not words.strip():
                raise ValueError("并好以后的整段译文不能空着；不写就照两段原来的接起来")
        elif (self.words[a] is None) != (self.words[b] is None):
            raise ValueError(f"{a} 和 {b} 只有一段有译文，要连同并好以后的整段译文一起写")
        else:
            words = None if self.words[a] is None else self.words[a] + self.words[b]
        where, sid = self.where(a), self._new_segment()
        body = left.join(right, seam or fresh, mode)
        ends = [u.to_dict() if isinstance(u, BlockSourceRef) else None for u in (left.units[-1], right.units[0])]
        self._seam_now(seam, applied=True, unapplied_reason=None, join_mode=mode, prev_block_ref=ends[0], next_block_ref=ends[1])
        self.draft.segments[sid] = {
            **first, "segment_id": sid, **body.to_content(), "note_no": first["note_no"] or second["note_no"], "retired": False,
            "belongs_to": [s for s in dict.fromkeys(first["belongs_to"] + second["belongs_to"]) if s not in (a, b)], "derived_from": [a, b]}
        self.states[sid] = {**x, "state": x["state"] if x["state"] == y["state"] else "没校完",
                            "reasons": list(dict.fromkeys(x["reasons"] + y["reasons"]))}
        self.words[sid] = words
        if words is not None:
            self.reworded.add(sid)
            if given is not None:
                self.states[sid].update(state="译成", reasons=[])
                self.fixed.append(f"{WORDS}:{sid}")
                self.checked.append(sid)  # 整段译文是读者当场给的，不用再请人看
        names = self.names(sid)
        head = to_reader(left.text[:-1] if mode == JOIN_REMOVE_HYPHEN else left.text, names)[-30:]
        shown = f"{head}{' ' if mode == JOIN_ADD_SPACE else ''}{to_reader(right.text, names)[:30]}"
        self.said.append(f"{where}：和 {b} 并成 {sid}，接口处的原文是“……{' '.join(shown.split())}……”（{mode}）")
        self._replace([a, b], [sid])
        if mode != JOIN_REMOVE_HYPHEN and left.text.rstrip()[-1:] in HYPHEN_CHARS:
            self.hints.append(f"{a} 的末尾是一个连字符；要是一个词断在这里，接法请选“{JOIN_REMOVE_HYPHEN}”")

    def _open_seam_between(self, left: SegmentBody, right: SegmentBody) -> str | None:
        """这两头本来就是一道看出来过、当时没接上的骑缝，交回它的号；接法也照它。

        半章没落的那一头没有记是哪一块，就看印在哪一页、那几个字对不对得上。
        """
        for seam_id, s in self.seams.items():
            ends = ((s["prev_block_ref"], left.units[-1], s["prev_page_id"], left.text.rstrip().endswith(s["prev_tail"].strip())),
                    (s["next_block_ref"], right.units[0], s["next_page_id"], right.text.lstrip().startswith(s["next_head"].strip())))
            if not s["applied"] and all(
                    unit.page_id == page and (words if ref is None else isinstance(unit, BlockSourceRef) and ref == unit.to_dict())
                    for ref, unit, page, words in ends):
                return seam_id
        return None

    def _insert(self, item: dict[str, Any]) -> None:
        """补一段漏掉的：读者给原文、身份、排在哪一段后面、印在原书第几页；译文可以先不给。"""
        after, role, no = item.get("after"), item.get("role") or "正文", item.get("page")
        pages = {p["source_page_no"]: p["page_id"] for p in self.now.snapshot["pages"]}
        if after not in ("", *self.states):
            raise ValueError("要写明排在哪一段后面；排到最前面的写空")
        if role not in ("正文", "标题", "原注", "表"):
            raise ValueError("只能插正文、标题、原注、表；图要从原书裁，这里插不了")
        if no not in pages:
            raise ValueError(f"原书没有第 {no} 页")
        text = from_reader(item.get("text"), {})
        words = None if item.get("words") is None else from_reader(item["words"], {})
        if not text.strip() or (words is not None and not words.strip()):
            raise ValueError("原文、译文写了就不能空着；译文可以先不写")
        belongs = item.get("belongs_to") or []
        if not isinstance(belongs, list) or any(x not in self.states for x in belongs):
            raise ValueError("要归到书里现有的段")
        sid = self._new_segment()
        body = SegmentBody.from_review(text, self.source(pages[no]))
        self.draft.segments[sid] = {
            "segment_id": sid, "role": role, **body.to_content(), "belongs_to": list(dict.fromkeys(belongs)),
            "note_no": str(item.get("note_no") or "") if role == "原注" else "", "retired": False, "derived_from": []}
        self.draft.order.insert(self.draft.order.index(after) + 1 if after else 0, sid)
        # 插在不译的那一部分里的，跟着不译
        aside = bool(after) and self.states[after]["aside"]
        state = "译成" if words is not None else "不译" if aside and role != "标题" else "没译成"
        self.states[sid] = {"state": state, "reasons": [r_state.INSERTED] if state == "没译成" else [], "aside": aside}
        self.words[sid] = words
        self.fixed.append(f"{SOURCE}:{sid}")
        if words is not None:
            self.reworded.add(sid)
            self.fixed.append(f"{WORDS}:{sid}")
        self.checked.append(sid)
        self.said.append(f"{self.where(sid)}：插在{after + ' 后面' if after else '最前面'}" + ("，还没有译文" if state == "没译成" else ""))

    def _drop(self, item: dict[str, Any]) -> None:
        """删一段：退役留底，退回旧版就能回来。指着它的注号、归属，落在它上面的 AI 注，一起说明再动。"""
        sid = self.take(item)
        seg, where, raw = self.draft.segments[sid], self.where(sid), f"[[注:{sid}]]"
        if len(self.draft.order) == 1:
            raise ValueError("书里只剩这一段了，不能再删")
        self.asks.append(f"删去 {where}：原文、译文都留着底，退回以前的版本就能回来")
        users = [s for s in self.draft.order if s != sid and (raw in self.draft.segments[s]["text"] or raw in (self.words[s] or ""))]
        if users:
            self.asks.append(f"这条原注一起没有了，{'、'.join(users)} 里指着它的注号也一并拿掉")
        self.draft.order.remove(sid)
        self.draft.segments[sid] = {**seg, "retired": True}
        self.dropped.append(sid)
        del self.states[sid], self.words[sid]
        self.reworded.discard(sid)
        for s in self.draft.order:
            body = self.draft.body(s)
            if raw in body.text:
                self.draft.set_body(s, self._rewrite(body, body.text.replace(raw, "")))
            if raw in (self.words[s] or ""):
                self.put_words(s, self.words[s].replace(raw, ""))
        if kin := [s for s in self.draft.order if sid in self.draft.segments[s]["belongs_to"]]:
            self.asks.append(f"{'、'.join(kin)} 原来归在它下面，以后不归它了")
            for s in kin:
                self.draft.segments[s] = {**self.draft.segments[s], "belongs_to": [x for x in self.draft.segments[s]["belongs_to"] if x != sid]}
        notes = [nid for nid, n in self.notes.items() if n["segment_id"] == sid and n["state"] == r_state.NOTE_IN_USE]
        if notes:
            self.asks.append(f"落在它上面的 AI 注 {'、'.join(notes)} 一起不用了")
            for nid in notes:
                self.notes[nid] = {**self.notes[nid], "state": r_state.NOTE_NOT_USED, "why": "所在的那一段由读者删去了", "by": READER}
        self.said.append(f"{where}：删去了")

    def _seam_now(self, seam_id: str | None, **changes: Any) -> None:
        if seam_id in self.seams:
            self.seams[seam_id] = {**self.seams[seam_id], **changes}
            self.changed_seams.add(seam_id)

    def _replace(self, old: list[str], ids: list[str]) -> None:
        """旧号退役，新号顶上：全书里指着旧号的归属、注号跟着换，原文译文都换。"""
        at = self.draft.order.index(old[0])
        self.draft.order[at:at + 1] = ids
        for sid in old:
            self.moved.append([sid, list(ids)])
            if sid in self.draft.order:
                self.draft.order.remove(sid)
            self.draft.segments[sid] = {**self.draft.segments[sid], "retired": True}
            del self.states[sid], self.words[sid]
            self.reworded.discard(sid)
        for nid, note in self.notes.items():  # AI 注跟着它落的那几个字走
            if note["segment_id"] in old:
                home = next((s for s in ids if note["quote"] and (self.words[s] or "").count(note["quote"]) == 1), ids[0])
                self.notes[nid] = {**note, "segment_id": home}
        for sid in self.draft.order:
            seg = self.draft.segments[sid]
            belongs = list(dict.fromkeys(y for x in seg["belongs_to"] for y in (ids if x in old else [x]) if y != sid))
            if belongs != seg["belongs_to"]:
                self.draft.segments[sid] = {**seg, "belongs_to": belongs}
            for x in old:
                raw, new = f"[[注:{x}]]", f"[[注:{ids[0]}]]"
                while raw in (body := self.draft.body(sid)).text:
                    start = body.text.index(raw)
                    self.draft.set_body(sid, body.renumber(start, start + len(raw), new))
                if raw in (self.words[sid] or ""):
                    self.put_words(sid, self.words[sid].replace(raw, new))

    def _name(self, item: dict[str, Any]) -> None:
        """书名、作者、译名：写进唯一的那张译名表。"""
        do = item["do"]
        table = json.loads(json.dumps(self.table or quote._empty()))
        text = quote.check_words(item.get("text"), do.lstrip("改"))
        if do in ("改书名", "改作者"):
            row = table["book_title" if do == "改书名" else "author"]
            key, old = (TITLE if do == "改书名" else AUTHOR), row["text"]
        else:
            source, scope = item.get("source"), item.get("scope")
            rows = [n for n in table["names"] if n["source"] == source and scope in (None, n["scope"])]
            if len(rows) != 1:
                raise ValueError(f"译名表里“{source}”{'分了几条，要写明是哪一条' if rows else '没有'}")
            (row,), key, old = rows, f"{NAME}:{source}|{rows[0]['scope']}", rows[0]["translation"]
        field_name = "translation" if "translation" in row else "text"
        if old == text and row["by"] == READER:
            return
        if do == "改书名":
            self.retitled = (old or self.now.title, text)
        row.update({field_name: text, "by": READER})
        self.table = table
        self.fixed.append(key)
        self.said.append(f"{key.split(':')[0]}{'' if ':' not in key else '“' + item['source'] + '”'}：{old or '（原来没有）'} → {text}")

    def _follow_title(self) -> None:
        """整段就是旧书名的题名跟着书名走。读者单独改定过的不替他换，说出来由他定。"""
        if self.retitled is None:
            return
        his = r_state.by_reader(self.store, self.now.edits)
        rows = {t["segment_id"] for t in (self.old_table or quote._empty())["titles"] if t["by"] == READER}
        for sid in self.draft.order:
            if self.draft.segments[sid]["role"] != "标题" or f"{WORDS}:{sid}" in self.fixed:
                continue
            text = quote.follow_title(self.words[sid], *self.retitled)
            if text is None:
                continue
            if sid in rows or (sid in self.now.states and self.now.states[sid].translation_version_id in his):
                self.hints.append(f"{self.where(sid)} 也写着旧书名“{self.retitled[0]}”，是你单独定过的，没有跟着换；要换请改这一段的译文")
                continue
            self.put_words(sid, text)
            self.followed.add(sid)
            self.said.append(f"{self.where(sid)}：写的就是旧书名，跟着换成“{self.retitled[1]}”")

    def _note(self, item: dict[str, Any]) -> None:
        """改一条 AI 注，或者删掉它。书上原有的注是一段，译文照段来改。"""
        nid = item.get("id")
        note = self.notes.get(nid)
        if note is None or note["state"] != r_state.NOTE_IN_USE:
            raise ValueError(f"书里现在没有 {nid!r} 这条 AI 注；书上原有的注请用“改译文”")
        if (nid, NOTE) in self.used:
            raise ValueError(f"同一批里 {nid} 写了两次")
        self.used.add((nid, NOTE))
        if item["do"] == "删注":
            new = {**note, "state": r_state.NOTE_NOT_USED, "why": "读者删去了", "by": READER}
        else:
            new = {**note, "text": from_reader(item.get("text"), {}, note["text"]), "by": READER}
            if not new["text"].strip():
                raise ValueError("注不能空着；不要这一条，请用“删注”")
        if new["text"] == note["text"] and item["do"] == "改注":
            return
        self.notes[nid] = new
        self.fixed.append(f"{NOTE}:{nid}")
        self.checked.append(nid)
        self.said.append(f"AI 注 {nid}：{'删去了' if item['do'] == '删注' else '照你写的改了'}")

    def _rehang(self, item: dict[str, Any]) -> None:
        """给一条 AI 注重新定位：挂到所在那一段译文里点名的几个字后面。注的字不动。"""
        nid = item.get("id")
        note = self.notes.get(nid)
        if note is None or note["state"] != r_state.NOTE_IN_USE or note["segment_id"] not in self.states:
            raise ValueError(f"书里现在没有 {nid!r} 这条 AI 注；书上原有的注请用“改挂”")
        if (nid, NOTE) in self.used:
            raise ValueError(f"同一批里 {nid} 写了两次")
        self.used.add((nid, NOTE))
        sid, words = note["segment_id"], item.get("quote")
        text = self.words[sid] or ""
        if self.draft.segments[sid]["role"] == "表" or not text:
            raise ValueError(f"{self.where(sid)} 是表，或者还没有译文，注只能放在段末")
        if not isinstance(words, str) or not words.strip() or _MARK.search(words) or _LOOKS_LIKE_LABEL.search(words):
            raise ValueError("要写明挂在哪几个字后面，注号不算在内")
        self.find(text, words, self.names(sid), f"{sid} 的译文")
        if words != note["quote"]:
            self.notes[nid] = {**note, "quote": words}
            self.rehung.append(nid)
            self.said.append(f"AI 注 {nid}：改挂在“{words}”后面")

    def _guide(self, item: dict[str, Any]) -> None:
        """导读整篇换成读者写的，空行分段；空着就是不要导读。"""
        if self.guide is None:
            raise ValueError("这本书没有做导读")
        text = from_reader(item.get("text"), {}, "\n\n".join(self.guide["paragraphs"]))
        paragraphs = [p.strip("\n") for p in re.split(r"\n[ \t]*\n", text) if p.strip()]
        if paragraphs != self.guide["paragraphs"]:
            self.guide = {**self.guide, "paragraphs": paragraphs, "why_not": "" if paragraphs else "读者删去了", "by": READER}
            self.fixed.append(f"{GUIDE}:{d.BOOK_ID}")
            self.checked.append(GUIDE)
            self.said.append("导读：" + ("照你写的改了" if paragraphs else "删去了"))

    def _fine(self, item: dict[str, Any]) -> None:
        """看过牵连，说不用动。id 也可以是 AI 注的号、“导读”；写“整体”的，是看过译名表、注、导读那几条提示。"""
        if item.get("id") == r_state.WHOLE:
            self.checked.append(r_state.WHOLE)
            self.said.append("译名表、注、导读那几条提示，你看过了")
            return
        if item.get("id") in self.notes or item.get("id") == GUIDE:
            self.checked.append(item["id"])
            self.said.append(f"{item['id'] if item['id'] == GUIDE else 'AI 注 ' + item['id']}：你看过了，不用动")
            return
        sid = self.take(item, side=WORDS)
        self.checked.append(sid)
        self.said.append(f"{self.where(sid)}：你看过了，不用动")

    # --- 一批 ---

    _DOES: dict[str, Callable[["_Work", dict[str, Any]], None]] = {
        "改译文": _words, "换字": _swap, "改原文": _source, "改归属": _belongs, "改挂": _hang, "拆": _split, "并": _join,
        "插": _insert, "删": _drop,
        "调序": _move, "改书名": _name, "改作者": _name, "改译名": _name, "改注": _note, "删注": _note, "改导读": _guide,
        "用旧稿": _old_words, "挂注": _rehang, r_state.FINE: _fine}

    def seen_now(self, item: dict[str, Any]) -> list[tuple[Any, str, str | None]]:
        """这一条动到的各样：是哪一样、读者写看的是哪一版用哪个字段、现在是哪一版。"""
        do = item["do"]
        if do in ("改书名", "改作者", "改译名"):
            return [("译名表", "seen", self.table_stamp)]
        if do in ("改注", "删注", "挂注") or item.get("id") in self.notes:
            nid = item.get("id")
            return [(nid, "seen", r_state.stamp_of(self.store, self.now.edits, "ai_note", nid) if nid in self.notes else "没有")]
        if do == "改导读" or item.get("id") == GUIDE:
            return [("导读", "seen", r_state.stamp_of(self.store, self.now.edits, "guide_text"))]
        if do == r_state.FINE and item.get("id") == r_state.WHOLE:
            return []
        if do == "插":  # 看的是它前面那一段；插在最前面的没有哪一段可看
            return [(item["after"], "seen", self.stamps.get(item["after"]))] if item.get("after") else []
        return [(item.get(k), s, self.stamps.get(item.get(k)))
                for k, s in (("id", "seen"), ("next", "seen_next"), ("from", "seen_from"), ("to", "seen_to")) if item.get(k)]

    def do(self, items: list[dict[str, Any]]) -> None:
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) and i.get("do") in self._DOES for i in items):
            raise ValueError("没有写改什么，或者写的改法不认得")
        stale = [str(name) for i in items for name, s, want in self.seen_now(i) if want != "没有" and (want is None or i.get(s) != want)]
        if stale:
            raise Outdated(list(dict.fromkeys(stale)))
        for i in items:
            try:
                self._DOES[i["do"]](self, i)
            except SegmentRefused as exc:
                raise ValueError(f"{i.get('id')} 这样改不行：{exc}") from exc
        self._follow_title()
        self._settle()

    # --- 记号合起来算一遍 ---

    def _settle(self) -> None:
        """各段记号和原文对不上的，记下现在这几个就是有效的；丢了注号的要先问；看不清的地方改没了的，销掉那一处。"""
        renamed = {f"[[注:{old}]]": f"[[注:{ids[0]}]]" for old, ids in self.moved}

        def total(texts: Iterable[str | None]) -> Counter[str]:
            out: Counter[str] = Counter()
            for m in (m for t in texts if t for m in marks_in(t)):
                while m in renamed:
                    m = renamed[m]
                out[m] += 1
            return out

        old_side = [self.old[s]["text"] for s in self.old_order], list(self.old_words.values())
        new_side = [self.draft.segments[s]["text"] for s in self.draft.order], list(self.words.values())
        for what, a, b in zip((SOURCE, WORDS), old_side, new_side):
            for raw in total(a) - total(b):
                if raw.startswith("[[注:") and raw[4:-2] not in self.dropped:
                    self.asks.append(f"{what}里少了一处{self._note_name(raw)}。这条注的正文照样留在书末，只是从这里点不过去了")
        shown = [{m for m in total(self._shown(texts, words, order)) if m.startswith("[[缺:")}
                 for texts, words, order in ((self.old, self.old_words, self.old_order), (self.draft.segments, self.words, self.draft.order))]
        before, after = ({m[4:-2] for m in s} for s in shown)
        before -= {g for s in self.dropped if s not in self.dropped_before for g in GAP_MARKER_RE.findall(self.old[s]["text"])}  # 随段删去的不算销掉
        self.closed = sorted((set(self.closed) | (before - after)) - after)
        for gap in sorted(before - after):
            self.said.append(f"销掉一处看不清的地方（{gap}）")
        for sid in self.draft.order:
            source, words = sorted(marks_in(self.draft.segments[sid]["text"])), self.words[sid]
            mine = None if words is None else sorted(marks_in(words))
            if mine is None or mine == source:
                self.marks.pop(sid, None)
            else:
                self.marks[sid] = mine
        self.marks = {s: m for s, m in self.marks.items() if s in self.states}

    @staticmethod
    def _shown(segments: dict[str, Any], words: dict[str, str | None], order: list[str]) -> list[str]:
        return [words[s] if words[s] is not None else segments[s]["text"] for s in order]

    def _note_name(self, raw: str) -> str:
        note = raw[4:-2]
        return f"〔注 {self.draft.segments[note]['note_no'] if note in self.draft.segments else note}〕"

    @property
    def structural(self) -> bool:
        return bool(self.changed_segments or self.draft.order != self.old_order)

    @property
    def changed_segments(self) -> list[str]:
        return [s for s, c in self.draft.segments.items() if c != self.old.get(s)]

    def renames(self) -> list[tuple[str, str]]:
        """这一批换掉的译名、书名：旧的 → 新的。"""
        had = {(n["source"], n["scope"]): n["translation"] for n in (self.old_table or quote._empty())["names"]}
        out = [(had.get((n["source"], n["scope"]), ""), n["translation"]) for n in (self.table or quote._empty())["names"]]
        return [(a, b) for a, b in [*out, *([self.retitled] if self.retitled else [])] if a and a != b]

    # --- 写 ---

    def save(self, w: d.Writer, items: list[dict[str, Any]], choices: list[dict[str, str]], what: str) -> Done:
        changes: list[dict[str, Any]] = []

        def note(kind: str, artifact_id: str, after: int) -> None:
            changes.append({"kind": kind, "id": artifact_id, "before": before.get((kind, artifact_id)), "after": after})

        before = {(r["artifact_kind"], r["artifact_id"]): int(r["version_id"]) for r in w.conn.execute(
            f"SELECT artifact_kind, artifact_id, version_id FROM adopted_versions WHERE artifact_kind IN "
            f"({','.join('?' * len(r_state.MOVED_KINDS))})", r_state.MOVED_KINDS)}
        structural = self.structural
        if structural:
            self.draft.check(d.transcripts(self.store), d.skipped_refs(self.store, []) + [
                u.to_dict() for sid in self.dropped for u in self.draft.body(sid).source_blocks])
            for sid in self.changed_segments:
                note("segment", sid, w.save("segment", sid, self.draft.segments[sid], "reader"))
            if self.draft.order != self.old_order:
                note("segment_order", d.BOOK_ID, w.save("segment_order", d.BOOK_ID, {"segment_ids": self.draft.order}, "reader"))
            for seam in sorted(self.changed_seams):
                note("seam", seam, w.save("seam", seam, self.seams[seam], "reader"))
        for sid in sorted(self.reworded):
            had = self.records.get(sid)
            note("translation", sid, save_words(w, sid, self.words[sid], had.content["new_names"] if had else []))
        for nid, content in self.notes.items():
            if nid in self.rehung:
                content = {**content, "translation_version_id": cm.adopted_version(self.store, "translation", content["segment_id"])}
            if content != self.old_notes[nid]:
                note("ai_note", nid, w.save("ai_note", nid, content, "reader"))
        if self.guide != self.old_guide:
            note("guide_text", d.BOOK_ID, w.save("guide_text", d.BOOK_ID, self.guide, "reader"))
        if (table := self._titles(changes)) != self.old_table:
            note("name_table", d.BOOK_ID, w.save("name_table", d.BOOK_ID, table, "reader"))
        draft = w.save("draft_snapshot", r_state.EDITED_DRAFT, pinned_now(w, r_state.EDITED_DRAFT), "reader") if structural \
            else self.now.snapshot["snapshot_version_id"]
        me = r_state.revision_id(self.number)
        w.save(r_state.KIND, me, {
            "revision_id": me, "number": self.number, "what": what, "asked": items, "draft_version_id": draft, "changes": changes,
            "states": {s: v for s, v in self.states.items() if v != self.old_states.get(s)}, "marks": self.marks,
            "closed_gaps": self.closed, "fixed": list(dict.fromkeys(self.fixed)), "moved": self.moved,
            "checked": list(dict.fromkeys(self.checked)), "choices": choices, "dropped": self.dropped, "back_to": ""}, "reader")
        return Done(self.number, what, self.said, self.hints, structural)

    def _titles(self, changes: list[dict[str, Any]]) -> dict[str, Any] | None:
        """题名的译法在译名表里也有一份，目录、改名都认它：改了题名、拆并了题名，跟着换。"""
        table = self.table
        if table is None or not table["titles"]:
            return table
        by_segment = {x["id"]: x["after"] for x in changes if x["kind"] == "segment"}
        rows = {t["segment_id"]: dict(t) for t in table["titles"]}
        for old, ids in self.moved:
            if (row := rows.pop(old, None)) is not None:
                rows.update({sid: {**row, "segment_id": sid} for sid in ids})
        for sid, row in rows.items():
            if self.words.get(sid) is not None and row["text"] != self.words[sid]:
                row.update(text=self.words[sid], by=row["by"] if sid in self.followed else READER)
            row["source_version_id"] = by_segment.get(sid, row["source_version_id"])
        fresh = [s for s in self.draft.order if s not in rows and self.draft.segments[s]["role"] == "标题" and self.words[s] is not None]
        partly = part_titles(self.store, [self.draft.segments[s] for s in self.draft.order]) if fresh else {}
        for sid in fresh:  # 后来插进来的题名，有了译法就进表；段首兼着题名的，整段译文不是题名
            if sid not in partly:
                rows[sid] = {"segment_id": sid, "text": self.words[sid], "by": READER,
                             "source_version_id": by_segment.get(sid) or cm.adopted_version(self.store, "segment", sid)}
        order = {s: i for i, s in enumerate(self.draft.order)}
        titles = sorted((t for s, t in rows.items() if s in order), key=lambda t: order[t["segment_id"]])
        return {**table, "titles": titles}


def part_titles(store: Any, segments: list[dict[str, Any]]) -> dict[str, str]:
    """题名只是段首那几个字、后面接着正文的段 → 原文题名。它的译法记在译名表的名字里（quote._heading_row），不在题名那几行里。"""
    return {n["segment_id"]: n["source_text"] for n in e_state.outline(store, {"segments": segments}) if not n["whole"]}


def _usual_join(left: str, right: str) -> str:
    """没有骑缝可照的：两头已经有空白，或者是不用空格的文字，照原样接；别的中间加一个空格。"""
    a, b = left[-1:], right[:1]
    return JOIN_AS_IS if a.isspace() or b.isspace() or any("\u2e80" <= c <= "\u9fff" for c in (a, b)) else JOIN_ADD_SPACE


def save_words(w: d.Writer, sid: str, text: str, new_names: list[Any]) -> int:
    """译文添一版并采用；格式和翻译交来的一样，没有派工单可记。"""
    version = w.store.append_artifact_version_in_tx(w.conn, artifact_id=sid, artifact_kind="translation", content={
        "segment_id": sid, "translation": text, "new_names": new_names})
    w.store.set_adopted_version_in_tx(w.conn, artifact_kind="translation", artifact_id=sid, version_id=version, reason="reader")
    return version


# --- 入口 ---


class _Nothing(Exception):
    """写的和现在一样，这个动作不算。"""


CAN, STOP_FIRST, WAIT_FOR, NOT_YET = "可以改", "先停派", "等在途", "还不能改"


def gate(store: Any) -> dict[str, Any]:
    """现在准不准落笔：{"can", "state", "why"}。正文先读着、附项还在办的，要先停派，再等在途的有交代；
    在那以前可以存草稿。查错、牵连的单子各记着看的是哪一版，改了就算过期，不拦。"""
    def said(state: str, why: str = "") -> dict[str, Any]:
        return {"can": state == CAN, "state": state, "why": why}

    try:
        r_state.check_open(store)
    except ValueError as exc:
        return said(NOT_YET, str(exc))
    mine = f"work_orders.round_no NOT IN ({','.join('?' * len(r_state.ROUNDS))})"
    rounds = tuple(r_state.ROUNDS.values())
    kept = {x.subject for x in decisions.listed(store, decisions.DECLINE)}  # 读者说过不补发的，算有了交代
    out = [r["attempt_id"] for r in store.conn.execute(
        "SELECT attempt_id FROM send_attempts JOIN work_orders USING (order_id) WHERE (outcome IN ('in_flight', 'awaiting_batch', 'received_unprocessed') "
        f"OR (outcome = 'uncertain' AND is_superseded = 0)) AND {mine}", rounds) if r["attempt_id"] not in kept]
    if store.get_book_meta()["run_state"] == "running" and store.conn.execute(
            f"SELECT 1 FROM work_orders WHERE status NOT IN ({','.join('?' * len(TERMINAL_ORDER_STATUSES))}) AND {mine} LIMIT 1",
            (*TERMINAL_ORDER_STATUSES, *rounds)).fetchone():
        return said(STOP_FIRST, "注和导读还在办理。要修改请先点“停止发送”，等在途的请求有了结果再改；现在可以保存为草稿")
    if out:
        return said(WAIT_FOR, f"还有 {len(out)} 件发送以后还没有结果，等它们返回或者处理以后再改；现在可以保存为草稿")
    return said(CAN)


def _check_ready(store: Any) -> None:
    if not (now := gate(store))["can"]:
        raise ValueError(now["why"])
    request = e_store.current_web_request(store)
    if request is not None and e_store.web_request_state(store, request)[0] in e_publish._PENDING and not e_publish.outgrown_request(store):
        raise e_publish.WebPending(request["production_id"], "改书")


def _token(work: _Work, items: list[dict[str, Any]]) -> str:
    return cm.token_of({"单子": "改书", "书号": work.store.get_book_meta()["book_id"], "接在第几个动作后面": work.number - 1,
                        "写的": json.loads(json.dumps(items)), "会怎样": work.asks})


def preview(store: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    """只在内存里做一遍，一个字不写：会改成什么样，要不要先点头。"""
    _check_ready(store)
    work = _Work(store, edition.current(store), 1)
    work.do(items)
    old_numbers = {s: c["note_no"] for s, c in work.old.items()}
    numbers = {s: c["note_no"] for s, c in work.draft.segments.items()}

    def pair(sid: str) -> dict[str, Any]:
        was = [work.old[sid]["text"], work.old_words[sid] or ""] if sid in work.old_words else None
        now = [work.draft.segments[sid]["text"], work.words[sid] or ""] if sid in work.words else None
        return {"id": sid, **{k: None if x is None else {"source": to_reader(x[0], labels(x, n)), "words": to_reader(x[1], labels(x, n))}
                              for k, x, n in (("before", was, old_numbers), ("after", now, numbers))}}

    from . import r_ripple  # 它也要用本模块的几样，用到时才取

    touched = sorted({*work.changed_segments, *work.reworded})
    impact = r_ripple.foresee(
        store, work.now, source=[*work.changed_segments, *(s for s in work.old_order if s not in work.words)], words=sorted(work.reworded),
        after={s: work.draft.segments[s]["text"] for s in work.words}, renamed=work.renames())
    return {"said": work.said, "asks": work.asks, "hints": work.hints, "token": _token(work, items) if work.asks else None,
            "changes": [pair(s) for s in touched], "source_changed": work.structural, "impact": impact, "may_miss": r_ripple.MAY_MISS}


def edit(store: Any, items: list[dict[str, Any]], *, confirm: str | None = None, choices: list[dict[str, str]] = (),
         what: str | None = None,
         prepare: Callable[[edition.Edition], tuple[list[dict[str, Any]], list[dict[str, str]], str]] | None = None) -> Done | None:
    """一批改动一起落笔，算一个动作。什么都没变的交回空，不添版。出网页是另一步。"""
    try:
        done = _edit(store, items, confirm, list(choices), what, prepare)
    except _Nothing:
        return None
    front_desk.rewrite_profile(store)
    return done


def _edit(
    store: Any, items: list[dict[str, Any]], confirm: str | None, choices: list[dict[str, str]], what: str | None,
    prepare: Callable[[edition.Edition], tuple[list[dict[str, Any]], list[dict[str, str]], str]] | None = None,
) -> Done:
    with d.writing(store) as w:
        _check_ready(store)
        now = edition.current(store)
        if prepare is not None:
            items, choices, what = prepare(now)
        number = now.edits.number + 1
        what = what or "、".join(dict.fromkeys(i["do"] for i in items if isinstance(i, dict) and "do" in i)) or "处置建议"
        me = r_state.revision_id(number)
        first = w.save(r_state.KIND, me, {
            "revision_id": me, "number": number, "what": what, "asked": list(items), "draft_version_id": None, "changes": None, "states": {},
            "marks": {}, "closed_gaps": [], "fixed": [], "moved": [], "checked": [], "choices": [],
            "dropped": [], "back_to": ""}, "reader")
        work = _Work(store, now, first)
        if items or not choices:
            work.do(items)
            if work.asks and confirm != _token(work, items):
                raise NeedsYes(work.asks, _token(work, items))
        if not (work.said or choices):
            raise _Nothing()
        return work.save(w, list(items), choices, what)


