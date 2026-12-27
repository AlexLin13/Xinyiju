"""注释和导读的主入口：译稿定了以后，统筹 → 按章写注，连同导读 → 复审 → 落下来。

下一步办什么每次从库里现算（n_state），强行关掉再开走同一条路，办成的不重派、不重收费。
停止以后不开新单，也不替谁查译文。只在这里拼要外发的材料，写注能看到哪里为止也只在这里定。

开单以前先拿真材料算一遍发不发得出去（_Fit，和领活时的闸同一套算法）。统筹装不下的分窗，写注、复审装不下的减件数，
减到一件还装不下、或者剩下的授权占不住的，记下为什么，绕过它往下办：它自己欠办，不停整本书。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from . import commission
from . import d_draft as d
from . import deepseek, e_state, find, n_windows
from . import n_state as s
from . import plan as plans
from . import pricing
from .config import DEFAULT_CONFIG
from .connector import CannotSend
from .d_deliver import read_snapshot
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT
from .n_formats import GUIDE
from .registry import SAME_MODEL_AS, WorkUnit
from .resume import BookRunner

MAX_COST_MICROS = 100_000  # 一张单的最高费用，沿用翻译的


class Sheet(NamedTuple):
    """拟好、还没开的一张单：哪一步、要办的单位、第一步的材料。"""

    kind: str
    units: list[WorkUnit]
    materials: dict[str, Any]


class _Fit:
    """开单以前先算这一件发不发得出去：型号装不装得下，剩下的授权占不占得住。发不出去的记在 found 里，由主入口存。"""

    def __init__(self, store: Any, plan: dict[str, Any] | None = None) -> None:
        self.store, self.plan = store, plan
        self.found: list[dict[str, Any]] = []

    def measure(self, kind: str, units: list[WorkUnit], materials: dict[str, Any], *, step_no: int = 1) -> dict[str, Any]:
        """kind 空着就是装得下；cost 是这一件要占多少。假连接没有大小可核，照单子的最高费用占。"""
        try:
            got = pricing.measure(self.store, s.PROCESSES[kind], units, materials, step_no=step_no, plan=self.plan)
        except CannotSend as exc:
            return {"kind": "型号说明不齐", "why": str(exc), "cost": 0}
        return got or {"kind": "", "why": "", "cost": MAX_COST_MICROS}

    def ok(self, sheet: Sheet) -> bool:
        return not self.measure(*sheet)["kind"]

    def block(self, sheet: Sheet, ids: Iterable[str], got: dict[str, Any]) -> None:
        """统筹不管分没分窗，都记在统筹名下。"""
        step = s.PLAN if sheet.kind == s.WINDOW else sheet.kind
        self.found += [{"step": step, "id": x, "kind": got["kind"], "why": got["why"], "need": got["cost"], "stamp": self.stamp(sheet.kind)} for x in ids]

    def stamp(self, kind: str) -> str:
        """照什么算的装不下：哪个型号、它的说明、给回件留地方的算法。换过了就重新算。"""
        name = s.PROCESSES[kind]
        plan = plans.current(self.store) if pricing.by_token(self.store) else None
        service = plan["services"][plans.model_for(plan, name)] if plan else self.store.get_book_meta()["selected_model"]
        return hashlib.sha256(json.dumps([service, repr(deepseek.ROOMS.get(name))], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]

    @property
    def free(self) -> int:
        """授权还剩多少没占着。"""
        return self.store.get_book_meta()["budget_limit_micros"] - commission.committed_micros(self.store)

    def still(self, row: dict[str, Any]) -> bool:
        """先前记下发不出去的，现在还是不是。"""
        if row["kind"] == s.MONEY:
            return self.free < row["need"]
        return row["stamp"] in {self.stamp(kind) for kind in ((s.PLAN, s.WINDOW) if row["step"] == s.PLAN else (row["step"],))}


def most(count: int, ok: Callable[[int], bool]) -> int:
    """从头数起至多几件装得下，一件都装不下是 0。多一件只会更大，所以折半找。"""
    if count and ok(count):
        return count
    low, high = 0, count
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if ok(middle) else (low, middle)
    return low


def _packed(items: list[Any], size: Callable[[list[Any]], int], make: Callable[[list[Any]], Sheet], fit: _Fit) -> list[Sheet]:
    """照次序一张一张装：每张至多 size 件，装不下就减；单独一件还装不下的记下来跳过。"""
    out, rest = [], list(items)
    while rest:
        n = most(size(rest), lambda k: fit.ok(make(rest[:k])))
        sheet = make(rest[:max(n, 1)])
        if n:
            out.append(sheet)
        else:
            fit.block(sheet, [u.unit_id for u in sheet.units], fit.measure(*sheet))
        rest = rest[max(n, 1):]
    return out


class _Text:
    """定下来的译稿：各段现在的译文、次序、归哪一章，和派单要的几种摘取。"""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.snapshot = read_snapshot(store, e_state.sealed_version(store))
        self.segments = {x["segment_id"]: x for x in self.snapshot["segments"]}
        self.at = {sid: i for i, sid in enumerate(self.segments)}
        self.aside = commission.set_aside(store)
        self.version: dict[str, int] = {}
        self.words: dict[str, str] = {}  # 有译文的段；没译成的、不译的不在里面
        for sid, state in e_state.segment_states(store, self.snapshot).items():
            if state.translation_version_id is not None:
                self.version[sid] = state.translation_version_id
                self.words[sid] = store.get_artifact_by_version_id(state.translation_version_id).content["translation"]
        self.body = [sid for sid, x in self.segments.items() if x["role"] != "原注" and sid in self.words and sid not in self.aside]
        self.chapters, self._outline = e_state.chapters(store, self.snapshot), e_state.outline(store, self.snapshot)
        self._chapter = {sid: i for i, c in enumerate(self.chapters) for sid in c["segment_ids"]}
        self.cited_in: dict[str, str] = {}  # 原注 → 头一处引用它的段
        for sid, x in self.segments.items():
            for n in NOTE_MARKER_RE.findall(x["text"]):
                self.cited_in.setdefault(n, sid)
        table = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
        self.names = table.content
        self.names_version = table.version_id
        self.naming = commission.naming_materials(store)  # 只给统筹：备注是看过全书的人写的，常说到后文
        self.names_only = {**self.naming, **({"glossary": _names_only(self.naming["glossary"])} if self.naming else {})}

    def chapter_of(self, sid: str) -> int:
        """原注跟着头一处引用它的正文走：书末注印在最后，读者却是在前面看到的。"""
        seen = set()
        while self.segments[sid]["role"] == "原注" and sid in self.cited_in and sid not in seen:
            seen.add(sid)
            sid = self.cited_in[sid]
        return self._chapter[sid]

    def around(self, sid: str) -> list[str]:
        """这一段，连同前后各一段；原注带上引用它的那一段。"""
        if sid in self.body:
            i = self.body.index(sid)
            return self.body[max(0, i - 1): i + 2]
        return [x for x in (self.cited_in.get(sid), sid) if x is not None]

    def pairs(self, ids: Any) -> list[dict[str, str]]:
        """原文和译文，照全书次序。"""
        return [{"segment_id": sid, "source_text": self.segments[sid]["text"], "translation": self.words.get(sid, "")}
                for sid in sorted(set(ids), key=self.at.__getitem__)]

    def original_notes(self, ids: Any) -> list[dict[str, str]]:
        """这几段引到的原注。"""
        cited = {n for sid in ids for n in NOTE_MARKER_RE.findall(self.segments[sid]["text"]) if n in self.segments}
        return [{"segment_id": sid, "note_no": self.segments[sid]["note_no"], "source_text": self.segments[sid]["text"],
                 "translation": self.words.get(sid, "")} for sid in sorted(cited, key=self.at.__getitem__)]

    def plain(self, sid: str) -> str:
        return _bare(self.words[sid])

    @property
    def toc(self) -> list[str]:
        """中文题名一项一个，归在上一项下面的往里缩两格。段首兼着题名的只写题名那几个字。"""
        return ["　　" * n["level"] + (self.plain(sid) if n["whole"] else n["text"] or n["source_text"])
                for n in self._outline if (sid := n["segment_id"]) in self.words and sid not in self.aside]

    @property
    def book(self) -> dict[str, Any]:
        """写导读、审导读都给的：书名作者、书情、中文目录、译名表。"""
        return {"book_info": {"title": commission.book_title(self.store), "author": self.names["author"]["text"]},
                "book_notes": self.store.read_book_profile(), "toc": self.toc, **self.names_only}

    def whole(self, most: int) -> dict[str, Any]:
        """全书译文，照读者看到的次序；书太长的不给，留给办的人自己查。写导读的人、复审的人没看过正文，不给就不知道什么是后文。"""
        ids = [sid for sid in self.segments if sid in self.words and sid not in self.aside]
        if sum(len(self.words[sid]) for sid in ids) > most:
            return {}
        return {"book_text": [{"segment_id": sid, "role": self.segments[sid]["role"], "text": self.words[sid]} for sid in ids]}

    def look_up(self, process_name: str, asked: dict[str, Any], most: int) -> dict[str, Any]:
        """在本书译文里查一次；收在书末的不给。"""
        return find.lookup_for_model(process_name, "译文", {sid: self.words[sid] for sid in self.segments if sid in self.words and sid not in self.aside},
                                     asked, most=most)


def _names_only(glossary: list[dict[str, str]]) -> list[dict[str, str]]:
    """去掉备注的译名表；同一个原名有两条、不看备注分不开的，那几条留着。"""
    sources = [g["source"] for g in glossary]
    return [g if sources.count(g["source"]) > 1 else {k: v for k, v in g.items() if k != "scope"} for g in glossary]


def _write_glossary(glossary: list[dict[str, str]], visible_trans: str, visible_src: str) -> list[dict[str, str]]:
    """按章写注用的译名表：只给可见范围内用得上的译名，且一律剥离 scope 备注，防止借同名异人备注把后文秘密带入前章。

    同名异人/异物（同一 source 有多条）只凭译文实际出现的 translation 收入，避免前章原文出现同名却把后章另一人的词条带进来。
    """
    sources = [g["source"] for g in glossary]
    out: list[dict[str, str]] = []
    for g in glossary:
        trans, src = g.get("translation", ""), g.get("source", "")
        if sources.count(src) > 1:
            matched = bool(trans and trans in visible_trans)
        else:
            matched = bool((trans and trans in visible_trans) or (src and src in visible_src))
        if matched:
            out.append({k: v for k, v in g.items() if k != "scope"})
    return out


def _bare(words: str) -> str:
    """去掉程序的记号，只留读者看得到的字。"""
    return GAP_MARKER_RE.sub(UNNUMBERED_GAP_TEXT, NOTE_MARKER_RE.sub("", words))


# --- 拟单 ---


def _planning(text: _Text, candidates: list[dict[str, Any]]) -> tuple[dict[str, int], dict[str, Any]]:
    """统筹要看的：这几个候选、它们所在的段连同前后各一段现在的原文译文（不用通读时的旧稿）、引到的原注、全书章次、译名表。

    几个候选落在一起的，段只给一次。另交回给看的译文各是哪一版。
    """
    shown = {x for c in candidates for x in text.around(c["segment_id"])}
    return {sid: text.version[sid] for sid in sorted(shown, key=text.at.__getitem__) if sid in text.version}, {
        "candidates": [{k: c.get(k) or "" for k in ("candidate_id", "segment_id", "quote", "stuck", "misread", "covered")} for c in candidates],
        "segments": text.pairs(shown), "original_notes": text.original_notes(shown),
        "chapters": [{"lead": c["lead"], "last": c["segment_ids"][-1], "title": _bare(c["title"])} for c in text.chapters],
        **text.naming}


def _plan(text: _Text, facts: s.NoteFacts, config: Any, fit: _Fit) -> dict[str, Sheet]:
    """先试全部候选一次给齐；装不下的分窗，这一次只拟下一窗。"""
    if not facts.chain.orders:
        versions, materials = _planning(text, facts.candidates)
        whole = Sheet(s.PLAN, [WorkUnit(d.BOOK_ID, check_data={"translation_version_ids": versions})], materials)
        if fit.ok(whole):
            return {s.PLAN_ORDER: whole}
    return _window(text, facts, fit)


def _window(text: _Text, facts: s.NoteFacts, fit: _Fit) -> dict[str, Sheet]:
    """照全书次序往下装一窗：至多 MOST 个候选，装不下就减，减到一个还装不下（多半是前面的索引太长）就停在这里欠办。

    前面定下的全部题目和不注的清单每窗都带；不按装不下的样子截短，也不少留回件的地方。
    """
    chain, rest = facts.chain, [c for c in facts.candidates if c["candidate_id"] not in facts.chain.rows]
    number, before = len(chain.orders) + 1, len(chain.rows)

    def make(count: int) -> Sheet:
        mine, end = rest[:count], before + count
        versions, materials = _planning(text, mine)
        last = count == len(rest)
        note = (f"全书一共 {before + len(rest)} 个候选，这是第 {number} 窗，管第 {before + 1} 个到第 {end} 个。"
                + ("这是最后一窗，别的都定过了。" if last else "后面还有，没有给你；以后还可以回头改这一窗定的。"))
        return Sheet(s.WINDOW, [WorkUnit(chain.next, check_data={
            "translation_version_ids": versions,
            "sources": {c["candidate_id"]: {"part": c.get("part", ""), "no": c.get("no", 0), "translation_version_id": c.get("translation_version_id")}
                        for c in mine}})], {
            **materials, **chain.index.material(chain.rows), "window_note": note, "last_window": last,
            "may_touch": n_windows.may_touch(count, chain.index)})

    count = most(min(len(rest), n_windows.MOST), lambda n: fit.ok(make(n)))
    if not count:
        sheet = make(1)
        got = fit.measure(*sheet)
        fit.block(sheet, [d.BOOK_ID], {**got, "why": f"统筹分到第 {number} 窗，只放一个候选也发不出去：{got['why']}"})
        return {}
    if count < len(rest):  # 尽量在章界上收：往回让至多四分之一，不为它多出一窗，多一窗就多带一回索引、多付一回
        chapter = [text.chapter_of(c["segment_id"]) for c in rest[:count + 1]]
        left = -(-len(rest) // count) - 1  # 照这样装，后面还有几窗
        count = next((n for n in range(count, count - count // 4 - 1, -1) if n and chapter[n - 1] != chapter[n] and len(rest) - n <= left * count), count)
    return {f"np_{chain.next}": make(count)}


def _write(text: _Text, facts: s.NoteFacts, config: Any, fit: _Fit) -> dict[str, Sheet]:
    """同一章的几道题一组。材料只到本章为止，更后面的只给统筹点名的那几段；点了后文的那道题单独一张，别的题看不到。

    整章的正文、原注一律给全；装不下就少派几题，单独一题还装不下的记欠办。
    """
    topics = sorted(facts.plan["topics"], key=lambda t: text.at[t["segment_id"]])  # 同一段的照统筹交来的先后
    planned = {sid: v for o in facts.of(s.PLAN)[-1:] or facts.chain.orders for sid, v in o.units[0]["check_data"]["translation_version_ids"].items()}
    due = set(facts.unwritten(facts.topic_ids))
    groups: list[tuple[int, list[WorkUnit], bool]] = []
    for n, topic in enumerate(topics, start=1):
        if f"A{n:04d}" not in due:
            continue
        sid = topic["segment_id"]
        chapter = text.chapter_of(sid)
        inside = set(_seen_in(text, chapter, [sid]))
        needs = [x for x in topic["needs"] if x not in inside]
        ahead = any(text.chapter_of(x) > chapter for x in needs)
        unit = WorkUnit(f"A{n:04d}", {
            "segment_id": sid, "source_text": text.segments[sid]["text"], "translation": text.words[sid],
            **{k: topic[k] for k in ("quote", "question", "misread")}, "avoid": topic["avoid"] or (_AHEAD if ahead else ""),
            **({"needs": [{"segment_id": x, "text": text.words[x]} for x in needs]} if needs else {}),
        }, check_data={"translation_version_id": planned.get(sid, text.version[sid]), "name_table_version_id": text.names_version})
        last = groups[-1] if groups else None
        if last and not ahead and last[0] == chapter and not last[2] and len(last[1]) < config.notes_per_order:
            last[1].append(unit)
        else:
            groups.append((chapter, [unit], ahead))

    def make(chapter: int, units: list[WorkUnit]) -> Sheet:
        anchors = [u.payload["segment_id"] for u in units]
        seen = _seen_in(text, chapter, anchors)
        orig_notes = text.original_notes(seen)
        needs_texts = [n["text"] for u in units for n in u.payload.get("needs", [])]
        visible_trans = "\n".join([
            *(text.words.get(x, "") for x in seen),
            *(n.get("translation", "") for n in orig_notes),
            *needs_texts,
        ])
        visible_src = "\n".join([
            *(text.segments[x]["text"] for x in seen),
            *(n.get("source_text", "") for n in orig_notes),
        ])
        naming = dict(text.names_only)
        if naming and "glossary" in naming:  # 只给这一章（及获准 needs）里用得着的名字，且一律剥离 scope
            naming["glossary"] = _write_glossary(naming["glossary"], visible_trans, visible_src)
        return Sheet(s.WRITE, units, {
            "chapter_text": [{"segment_id": x, "text": text.words.get(x) or text.segments[x]["text"]} for x in seen],
            "original_notes": orig_notes, **naming})

    sheets = [x for chapter, units, _ in groups for x in _packed(units, len, lambda some, chapter=chapter: make(chapter, some), fit)]
    return {f"{s.PREFIXES[s.WRITE]}{x.units[0].unit_id}": x for x in sheets}


# 统筹准看后面的章、又没写哪些不能讲的，程序替它写上
_AHEAD = "needs 里是后面章的内容，除了答这个问题非用不可的，一个字都不要说"


def _seen_in(text: _Text, chapter: int, anchors: list[str]) -> list[str]:
    """写这一章的注看得到的段：本章的正文、题名、图说、表，和要注的那几段。原注另列。"""
    ids = {sid for sid in text.chapters[chapter]["segment_ids"]
           if text.segments[sid]["role"] != "原注" and text.segments[sid]["text"].strip() and sid not in text.aside}
    return sorted(ids | set(anchors), key=text.at.__getitem__)


def _intro(text: _Text, facts: s.NoteFacts, config: Any, fit: _Fit) -> dict[str, Sheet]:
    sheet = Sheet(s.INTRO, [WorkUnit(d.BOOK_ID, check_data={"name_table_version_id": text.names_version})],
                  {**text.book, **text.whole(config.whole_text_chars)})
    if fit.ok(sheet):
        return {s.INTRO_ORDER: sheet}
    fit.block(sheet, [d.BOOK_ID], fit.measure(*sheet))
    return {}


def _audit(text: _Text, facts: s.NoteFacts, config: Any, fit: _Fit) -> dict[str, Sheet]:
    """每批都带全部注的清单，书不长的连同全书译文：说没说破后文要靠它看。导读只归第一批定，后几批只给看。

    装不下就少派几条决定，清单、全文照给；单独一条还装不下的，那一条欠着，没有“留”就不印。
    """
    everything, items = facts.to_audit(), facts.unaudited()
    drafts = {nid: facts.draft(nid) for nid in everything if nid != GUIDE}
    units = {}
    for nid, rec in drafts.items():
        topic = facts.topics[nid]["payload"]
        units[nid] = WorkUnit(nid, {**{k: topic[k] for k in ("segment_id", "quote", "question", "avoid")}, "text": rec.content["text"]},
                              check_data={"draft_version_id": rec.version_id})
    shared: dict[str, Any] = {**text.names_only, **text.whole(config.whole_text_chars)}
    if units:
        shared["all_notes"] = [{"note_id": nid, **{k: u.payload[k] for k in ("segment_id", "quote", "text")}} for nid, u in units.items()]
    if GUIDE in everything:
        rec = facts.draft(GUIDE)
        units[GUIDE] = WorkUnit(GUIDE, check_data={"draft_version_id": rec.version_id})
        shared["guide_text"] = [{"no": n, "text": p} for n, p in enumerate(rec.content["paragraphs"], start=1)]
    book = {k: text.book[k] for k in ("book_info", "book_notes", "toc")}

    def make(batch: list[str]) -> Sheet:
        at = {units[x].payload["segment_id"] for x in batch if x != GUIDE}
        return Sheet(s.AUDIT, [units[x] for x in batch], {
            **shared, **({"segments": text.pairs(at), "original_notes": text.original_notes(at)} if at else {}),
            **(book if GUIDE in batch else {})})

    sheets = _packed(items, lambda rest: min(len(rest), config.audit_notes_per_order + (rest[0] == GUIDE)), make, fit)  # 导读不占条数
    return {f"{s.PREFIXES[s.AUDIT]}{n}": x for n, x in enumerate(sheets, start=1 + len(facts.of(s.AUDIT)))}


def _write_and_intro(text: _Text, facts: s.NoteFacts, config: Any, fit: _Fit) -> dict[str, Sheet]:
    """写注和导读同一轮派：导读不看注稿，不必等它们写完。"""
    return {**_write(text, facts, config, fit), **(_intro(text, facts, config, fit) if facts.intro_due else {})}


_SHEETS = {s.PLAN: _plan, s.WINDOW: _plan, s.WRITE: _write_and_intro, s.INTRO: _intro, s.AUDIT: _audit}


def sheets(store: Any, facts: s.NoteFacts, fit: _Fit, config: Any = DEFAULT_CONFIG) -> dict[str, Sheet]:
    """下一步要派的，照真材料拟出来，不开。预先算装不装得下用。"""
    step = facts.next_step()
    return _SHEETS[step.kind](_Text(store), facts, config, fit) if step.what == "派" else {}


def drop_unsent(store: Any, dispatcher: Any, *, translated: bool) -> None:
    """开出来、一次也没有发过的单，和现在拟的不一样就作废，随后照现在的书稿另开，不花钱。

    停着的时候读者改了名、程序换了新版、分组的设置改了，都从这里过。发过的单以库里存的为准，照收照记账，不拿现在的拼法去比。
    translated：译文是不是都落定了；没有落定就还拟不出新的，没发过的一律先作废。运行器见单就发，所以要赶在它前面。
    """
    facts = s.NoteFacts(store)
    waiting = {o.order_id: o for o in facts.orders.values() if o.unsent and not o.settled}
    if not waiting:
        return
    fresh: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
    if translated:
        text, rest, fit = _Text(store), s.NoteFacts(store, without=frozenset(waiting)), _Fit(store)
        for kind in dict.fromkeys(o.kind for o in waiting.values()):
            fresh += [([u.to_dict() for u in x.units], x.materials) for x in _SHEETS[kind](text, rest, dispatcher.config, fit).values()]
    for order in waiting.values():
        if (order.units, order.materials) not in fresh:
            dispatcher.void_work_order(order.order_id, reason="开出以后没有发过，书稿、译名或者程序的拟法已经不同，另开")


def _free_id(store: Any, order_id: str) -> str:
    """单号不重用：作废过的、改名以后要重写重审的，后面加上第几回。"""
    used, n = {r[0] for r in store.conn.execute("SELECT order_id FROM work_orders")}, 2
    name = order_id
    while name in used:
        name, n = f"{order_id}_{n}", n + 1
    return name


# --- 记下发不出去的 ---


def _keep_blocked(store: Any, rows: list[dict[str, Any]]) -> None:
    """现在发不出去的附项，存成此刻的样子；没有变的不添版。"""
    had = s.NoteFacts(store).blocked
    if {(r["step"], r["id"]): r for r in rows} != had:
        with d.writing(store) as w:
            w.save(s.BLOCKED, d.BOOK_ID, {"rows": rows}, "annotate")


def _still_blocked(store: Any, fit: _Fit) -> None:
    """换过型号、加过授权的，先前记的发不出去不再作数，重新算。"""
    _keep_blocked(store, [r for r in s.NoteFacts(store).blocked.values() if fit.still(r)])


def _open(store: Any, dispatcher: Any, facts: s.NoteFacts, sheets: dict[str, Sheet], fit: _Fit) -> None:
    """一张一张开。剩下的授权一次占不住全部的，先开占得住的，收清了再开下一批；单独一件都占不住的记欠办。"""
    free = left = fit.free
    model = store.get_book_meta()["process_models"]
    for order_id, sheet in sheets.items():
        need = fit.measure(*sheet)["cost"]
        if need > free:
            words = pricing.money(store).words
            fit.block(sheet, [d.BOOK_ID] if sheet.kind == s.WINDOW else [u.unit_id for u in sheet.units], {
                "kind": s.MONEY, "cost": need, "why": f"这一件发出以前要占 {words(need)}，授权只剩 {words(max(free, 0))}，占不住，没有发"})
            continue
        if need > left:
            break
        left -= need
        process = s.PROCESSES[sheet.kind]
        dispatcher.create_work_order(
            order_id=_free_id(store, order_id), round_no=s.ROUNDS[sheet.kind], process_name=process, units=sheet.units, max_cost_micros=MAX_COST_MICROS,
            step_materials={"step1": sheet.materials}, model_name=model.get(SAME_MODEL_AS.get(process, process)))
    if fit.found:
        _keep_blocked(store, [*facts.blocked.values(), *fit.found])


def _supply(store: Any, dispatcher: Any, facts: s.NoteFacts, order: s.Order, text: _Text, fit: _Fit) -> None:
    """说过要查的，查了给它。带上查到的以后装不下，这张单就此作罢，记它名下的欠办；已经付的那一步照记，不截短、不装作没查。"""
    found = text.look_up(s.PROCESSES[order.kind], order.asked, dispatcher.config.lookup_segments)
    if order.kind == s.WINDOW:
        found = _look_back(text, facts.chain, order, dispatcher.config.lookup_segments)
    sheet = Sheet(order.kind, [WorkUnit.from_dict(u) for u in order.units], {
        **order.materials, **found, "previous_steps": [{"step_no": 1, "payload": order.asked}]})
    got = fit.measure(*sheet, step_no=2)
    if not got["kind"]:
        dispatcher.supply_step_materials(order.order_id, 2, found)
        return
    dispatcher.void_work_order(order.order_id, reason=f"带上查到的译文以后装不下，没有再发：{got['why']}")
    fit.block(sheet, [d.BOOK_ID] if order.kind == s.WINDOW else order.unit_ids, got)
    _keep_blocked(store, [*facts.blocked.values(), *fit.found])


def _look_back(text: _Text, chain: s.Chain, order: s.Order, limit: int) -> dict[str, Any]:
    """分窗的统筹照号回查：前面的候选原样给，连同它们所在的段；题号给它名下的候选。"""
    asked, rows = order.asked, {**chain.rows, **{c["candidate_id"]: c for c in order.materials["candidates"]}}
    back: dict[str, None] = {}
    at, denied = list(asked["read_segments"]), []
    for x in asked["look_back"]:
        topic = chain.index.topics.get(x)
        if topic is not None:
            at.append(topic["segment_id"])
        for cid in topic["candidate_ids"] if topic is not None else [x] if x in rows else []:
            back[cid] = None
            at.append(rows[cid]["segment_id"])
        if topic is None and x not in rows:
            denied.append(f"{x}：前面没有这个号")
    if len(back) > limit:
        denied.append(f"要回查的候选有 {len(back)} 个，一次最多给 {limit} 个")
    given = [cid for cid in back][:limit]
    found = text.look_up(s.PROCESSES[s.WINDOW], {"find_words": asked["find_words"], "read_segments": list(dict.fromkeys(at))}, limit)
    return {**found, "not_given": [*found["not_given"], *denied], "looked_back": [rows[cid] for cid in given]}


# --- 主入口 ---


def annotate_book(store: Any, dispatcher: Any, *, fault_hook: Any = None) -> bool:
    """译稿定了以后办注释和导读；能办的都办到头交回真，停在半路交回假。两项都不要的直接交回真。

    交回真的时候可能还欠着发不出去的，欠什么看 n_state.lacking。
    """
    if not any((commission.late_choices(store) or {}).values()):
        return True
    fit = _Fit(store)
    _still_blocked(store, fit)
    drop_unsent(store, dispatcher, translated=True)
    if s.NoteFacts(store).next_step().what == "办完":
        return True
    text, config, runner = _Text(store), dispatcher.config, BookRunner(dispatcher)
    done = set()
    while True:
        runner.run_until_idle(max_steps=1000 + 20 * len(text.segments))
        facts, fit = s.NoteFacts(store), _Fit(store)
        step = facts.next_step()
        if step.what == "办完":
            return True
        if store.get_book_meta()["run_state"] != "running":
            return False
        if step.what == "等":
            asking = [o for o in facts.orders.values() if o.asked is not None and not o.settled]
            if not asking:
                return False
            for order in asking:
                _supply(store, dispatcher, facts, order, text, fit)
            continue
        mark = step, len(facts.orders), len(facts.blocked)
        if mark in done:
            raise s.FactsBroken(f"停在{step.kind or '落笔'}这一步：办过以后没有任何进展")
        done.add(mark)
        if fault_hook is not None:
            fault_hook({s.PLAN: "n_plan", s.WINDOW: "n_plan", s.WRITE: "n_write", s.INTRO: "n_guide", s.AUDIT: "n_audit"}.get(step.kind, "n_land")
                       if step.what == "派" else "n_land")
            if (step.what, step.kind) == ("派", s.WRITE) and facts.intro_due:
                fault_hook("n_guide")
        if step.what == "落":
            _sum_up(store, facts) if step.kind == s.PLAN else _land(store, facts)
            continue
        _open(store, dispatcher, facts, _SHEETS[step.kind](text, facts, config, fit), fit)


def _sum_up(store: Any, facts: s.NoteFacts) -> None:
    """几窗都定完了，汇总成一份全书题目，题号从此固定，写注照它派。"""
    with d.writing(store) as w:
        w.save("note_plan", d.BOOK_ID, facts.summed_plan(), "annotate")


def _land(store: Any, facts: s.NoteFacts) -> None:
    """复审留下的注和导读，在一个事务里落成程序成果；和已经落下的一样的不添版。比的是读者动手以前落的那一版。"""
    with d.writing(store) as w:
        had, guide = d.adopted(facts.store, "ai_note"), d.adopted(facts.store, "guide_text").get(d.BOOK_ID)
        for nid, note in facts.landing().items():
            if had.get(nid) != note:
                w.save("ai_note", nid, note, "annotate")
        if facts.wanted["导读"] and not (facts.reopened and guide == facts.due_guide()):
            w.save("guide_text", d.BOOK_ID, facts.due_guide(), "annotate")


__all__ = ["annotate_book", "drop_unsent", "most", "sheets"]
