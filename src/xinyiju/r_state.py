"""改书：读者动作的记录和重算。

交付以后，译文、原文、次序、译名、注的当前版本 ＝ 翻译关那一套算出来的 ＋ 按先后重放读者动作。
- 每个动作是一份 revision 成果（对象号 V0001 起，连号）。同一个事务里存两版：头一版只记读者写了什么，新的原文段
  拿它作字源；后一版写齐每样东西的前版、后版。采用的总是后一版。
- 重放时逐条核前后相接，最后和采用指针比。绕开这里直接改指针的，照样报错，字一样也不行。
- 翻译关、注释导读那些重算，一律从 before() 进：它交回“读者动手以前”的采用指针，那几套不必知道有人改过书。
- “看的是哪一版”用 stamp：带着最后动过它的是第几个动作，所以改出去再改回来、整版退回去，旧的也不认。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import d_draft as d
from . import commission, e_store
from .d_deliver import read_snapshot
from .models import GAP_MARKER_RE

KIND, WEB_BASIS = "revision", "web_basis"
EDITED_DRAFT = "edited"  # 改过原文以后钉的底本，和交给翻译的那份分开放
MOVED_KINDS = ("segment", "segment_order", "seam", "translation", "name_table", "ai_note", "guide_text")
SOURCE, WORDS, NOTE, NAME, TITLE, AUTHOR, GUIDE = "原文", "译文", "注", "译名", "书名", "作者", "导读"
NOTE_IN_USE, NOTE_NOT_USED = "在用", "不用"  # AI 注的 state，和 n_formats 一样；这里不导入它，免得和登记处互相导入
EMPTIED = "读者删去"  # 一页上的段都由读者删去了，记在页面情况里
# 还没有译文、等着补译的几种段，写在“没译成”的原因里
HALF, LATER_TEXT, INSERTED = "是拆出来的，还没有分到译文", "原文是后来补上的，还没有译", "是后来插进来的，还没有译"
WHOLE = "整体"  # 译名表、注、导读合起来的那几条提示
TAKEN, LEFT_ALONE, REWRITTEN = "采纳", "不采纳", "另改"  # 对一条建议的处置
UNDO, REDO, FINE, BACK = "撤销", "重做", "不用动", "回退"  # 记在动作 asked 里的 do，别处要照它认的几种

# 交付以后的几种单：轮号和工序只在这里定
FIX, RIPPLE, FILL = "查错复看", "牵连复看", "牵连补译"
ROUNDS: dict[str, int] = {FIX: 81, RIPPLE: 82, FILL: 83}
PROCESSES: dict[str, str] = {FIX: "fix_review", RIPPLE: "ripple_review", FILL: "fill_translate"}

Key = tuple[str, str]  # （成果种类，对象号）


def revision_id(number: int) -> str:
    return f"V{number:04d}"


# --- 登记处用的校验 ---


def _need(ok: bool, why: str) -> None:
    if not ok:
        raise ValueError(why)


def _is_version(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_revision(c: dict[str, Any]) -> None:
    n = c["number"]
    _need(_is_version(n) and c["revision_id"] == revision_id(n), f"revision 的号不对：{c['revision_id']!r}")
    _need(isinstance(c["what"], str) and bool(c["what"].strip()), "revision 要写明做了什么")
    _need(isinstance(c["asked"], list) and isinstance(c["back_to"], str), "revision 的 asked、back_to 不对")
    if c["changes"] is None:  # 头一版：只有读者写的
        return
    _need(_is_version(c["draft_version_id"]), "revision 要写明用的是哪一版底本")
    seen = set()
    for x in c["changes"]:
        _need(set(x) == {"kind", "id", "before", "after"} and x["kind"] in MOVED_KINDS, f"revision 的 changes 不对：{x}")
        _need(_is_version(x["after"]) and (x["before"] is None or _is_version(x["before"])) and x["before"] != x["after"],
              f"revision 要写明 {x['id']} 的前版和后版")
        _need((x["kind"], x["id"]) not in seen, f"revision 里 {x['id']} 写了两次")
        seen.add((x["kind"], x["id"]))
    _need(all(isinstance(v, dict) and set(v) == {"state", "reasons", "aside"} for v in c["states"].values()), "revision 的 states 不对")
    _need(all(isinstance(c[k], list) for k in ("closed_gaps", "fixed", "moved", "checked", "choices", "dropped")), "revision 的各清单必须为列表")
    _need(isinstance(c["marks"], dict) and all(isinstance(x, list) and len(x) == 2 for x in c["moved"]), "revision 的 marks、moved 不对")
    _need(all(set(x) == {"id", "choice"} and x["choice"] in (TAKEN, LEFT_ALONE, REWRITTEN) for x in c["choices"]), "revision 的 choices 不对")


def validate_web_basis(c: dict[str, Any]) -> None:
    _need(isinstance(c["production_id"], str) and bool(c["production_id"].strip()), "web_basis 要写明是哪一次制作的")
    _need(_is_version(c["draft_version_id"]) and isinstance(c["revision"], int) and c["revision"] >= 0, "web_basis 的底本或动作号不对")
    _need(all(isinstance(c[k], dict) for k in ("basis", "states", "figures", "marks", "pointers", "page_config")), "web_basis 的几样必须为对象")
    _need(isinstance(c["title"], str) and all(isinstance(c[k], list) for k in ("aside", "closed_gaps")), "web_basis 的书名或清单不对")


# --- 读动作，核链 ---


@dataclass(frozen=True)
class Edits:
    """全部读者动作，核过前后相接。"""

    actions: tuple[dict[str, Any], ...] = ()
    back: dict[Key, int | None] = field(default_factory=dict)  # 头一个动作以前采用的
    now: dict[Key, int] = field(default_factory=dict)          # 现在采用的
    touched: dict[Key, int] = field(default_factory=dict)      # 最后动过它的是第几个动作

    @property
    def number(self) -> int:
        return len(self.actions)

    @property
    def last_change(self) -> int:
        """最后一个真动了书的动作；只处置建议、只说看过了的不算。"""
        return max((a["number"] for a in self.actions if a["changes"]), default=0)

    @property
    def draft_version_id(self) -> int | None:
        return self.actions[-1]["draft_version_id"] if self.actions else None

    @property
    def standing(self) -> int:
        """撤销、重做以后，书稿等于第几个动作以后的样子；没有改过、全撤回去了是 0。算制作依据用它：改出去又撤回来，依据照旧。"""
        return (line_of(self.actions)[0] or [0])[-1]

    def draft_after(self, number: int) -> int | None:
        """第几个动作以后用的是哪一版底本；0 是还没动过。"""
        return self.actions[number - 1]["draft_version_id"] if number else None


NONE = Edits()


def line_of(actions: Any) -> tuple[list[int], list[int]]:
    """现在算数的是哪几个动作，照先后；撤掉了还能重做的是哪几个，最后一个先重做。

    撤销、重做各是一个新动作，把哪一个撤掉、放回写在 asked 里；另做一个新的改动，撤掉的就不能再重做了。
    只处置建议、只说看过了的没有动书，撤销越过它们。
    """
    live: list[int] = []
    off: list[int] = []
    for a in actions:
        if not a["changes"]:
            continue
        step = a["asked"][0] if a["asked"] and isinstance(a["asked"][0], dict) else {}
        if step.get("do") in (UNDO, REDO):
            here, there = (live, off) if step["do"] == UNDO else (off, live)
            if not here or here[-1] != step.get("number"):
                raise _broken(f"读者改书的记录 {a['revision_id']} 说{step['do']}第 {step.get('number')} 个动作，和前面的接不上")
            there.append(here.pop())
        else:
            live.append(a["number"])
            off.clear()
    return live, off


def _broken(why: str) -> Exception:
    from .e_state import FactsBroken  # e_state 要用本模块，放在里面免得互相导入

    return FactsBroken(why)


def read(store: Any) -> Edits:
    """读齐全部动作，逐条核前版是不是当时采用的那一版，最后和采用指针比。"""
    actions = sorted((r.content for r in store.list_adopted_artifacts(artifact_kind=KIND).values()), key=lambda c: c["number"])
    if not actions:
        return NONE
    if [a["number"] for a in actions] != list(range(1, len(actions) + 1)) or any(a["changes"] is None for a in actions):
        raise _broken("读者改书的记录缺了一份，或者有一份没有写齐")
    back: dict[Key, int | None] = {}
    now: dict[Key, int] = {}
    touched: dict[Key, int] = {}
    for a in actions:
        for x in a["changes"]:
            key = (x["kind"], x["id"])
            if key in now and now[key] != x["before"]:
                raise _broken(f"读者改书的记录 {a['revision_id']} 接不上前一个动作：{x['kind']} {x['id']}")
            back.setdefault(key, x["before"])
            now[key], touched[key] = x["after"], a["number"]
    marks = ",".join("?" * len(MOVED_KINDS))
    adopted = {(r["artifact_kind"], r["artifact_id"]): int(r["version_id"]) for r in store.conn.execute(
        f"SELECT artifact_kind, artifact_id, version_id FROM adopted_versions WHERE artifact_kind IN ({marks})", MOVED_KINDS)}
    if wrong := sorted(f"{k[0]} {k[1]}" for k, v in now.items() if adopted.get(k) != v):
        raise _broken(f"当前采用的版本不是照读者改书的记录该用的那一版：{'、'.join(wrong)}")
    return Edits(tuple(actions), back, now, touched)


class Before:
    """读者动手以前的书库：动过的东西，采用的版本退回头一个动作以前。只读；别的照旧转给原来的书库。"""

    def __init__(self, store: Any, back: dict[Key, int | None]) -> None:
        self._store, self._back = store, back

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def get_adopted_artifact(self, artifact_id: str, *, artifact_kind: str) -> Any:
        key = (artifact_kind, artifact_id)
        if key not in self._back:
            return self._store.get_adopted_artifact(artifact_id, artifact_kind=artifact_kind)
        return None if self._back[key] is None else self._store.get_artifact_by_version_id(self._back[key])

    def list_adopted_artifacts(self, *, artifact_kind: str) -> dict[str, Any]:
        found = self._store.list_adopted_artifacts(artifact_kind=artifact_kind)
        mine = {aid: v for (kind, aid), v in self._back.items() if kind == artifact_kind}
        if not mine:
            return found
        old = self._store.get_artifacts_by_version_ids(v for v in mine.values() if v is not None)
        found = {**{k: r for k, r in found.items() if k not in mine}, **{r.artifact_id: r for r in old.values()}}
        return dict(sorted(found.items()))


def before(store: Any) -> Any:
    """没有人改过的书，交回原来的书库。"""
    if isinstance(store, Before):
        return store
    edits = read(store)
    if not edits.actions:
        return store
    return Before(store, {**edits.back, **{(KIND, a["revision_id"]): None for a in edits.actions}})


# --- 现在这一版 ---


@dataclass(frozen=True)
class Now:
    """重放完的样子。protected：读者改定的东西 → 怎么来的（自己写的为空）。"""

    snapshot: dict[str, Any]
    states: dict[str, Any]
    aside: frozenset[str]
    protected: dict[str, str]
    edits: Edits


def stamps(now: Any) -> dict[str, str]:
    """各段现在是哪一版：最后动过它的动作号、原文版、译文版。now 是 edition.current 交回的。"""
    touched = now.edits.touched
    return {s["segment_id"]: f"{max(touched.get((k, s['segment_id']), 0) for k in ('segment', 'translation'))}"
                             f".{s['version_id']}.{now.states[s['segment_id']].translation_version_id or 0}"
            for s in now.snapshot["segments"]}


def stamp_of(store: Any, edits: Edits, kind: str, artifact_id: str = d.BOOK_ID) -> str:
    """译名表、注、导读这些单件的。"""
    return f"{edits.touched.get((kind, artifact_id), 0)}.{commission.adopted_version(store, kind, artifact_id) or 0}"


def aside_after(store: Any, edits: Edits) -> set[str]:
    """收在书末的段：委托里定的，加上后来拆出来、并出来的。退役的旧号也在里面，用的人自己和底本取交集。"""
    aside = set(commission.set_aside(store))
    for a in edits.actions:
        for sid, s in a["states"].items():
            (aside.add if s["aside"] else aside.discard)(sid)
    return aside


def replay(store: Any, snapshot: dict[str, Any], states: dict[str, Any]) -> Now:
    """snapshot、states 是翻译关算出来的；接上读者动作，交回现在的底本、各段状态、收在书末的、读者改定的。"""
    edits = read(store)
    aside = aside_after(store, edits)
    if not edits.actions:
        return Now(snapshot, states, frozenset(aside), {}, edits)
    if edits.draft_version_id != snapshot["snapshot_version_id"]:
        snapshot = read_snapshot(store, edits.draft_version_id)
    states, told = dict(states), {}
    protected: dict[str, str] = {}
    for a in edits.actions:
        told.update(a["states"])
        inherit(protected, a["moved"])
        protected.update(dict.fromkeys(a["fixed"], ""))
    using = pointers(store)["translation"]
    for sid in {*told, *(sid for kind, sid in edits.now if kind == "translation")}:
        state, reasons = (told[sid]["state"], told[sid]["reasons"]) if sid in told else (states[sid].state, states[sid].reasons)
        history = tuple(r.version_id for r in store.list_artifact_versions(sid, artifact_kind="translation"))
        states[sid] = _state(state, using[sid] if state in ("译成", "没校完") else None, tuple(reasons), history)
    order = [s["segment_id"] for s in snapshot["segments"]]
    last = edits.actions[-1]
    snapshot = with_marks(store, snapshot, [states[sid].translation_version_id for sid in order], last["marks"], last["closed_gaps"], edits.number)
    return Now(snapshot, {sid: states[sid] for sid in order}, frozenset(aside & set(order)), protected, edits)


def _state(*given: Any) -> Any:
    from .e_state import SegmentState

    return SegmentState(*given)


def inherit(protected: dict[str, str], moved: list[list[Any]]) -> None:
    """拆、并、退回以后，读者改定跟着走；分不清是哪几个字，就整段都护着，并且说明。"""
    for old, ids in moved:
        for what in (SOURCE, WORDS):
            if f"{what}:{old}" in protected:
                for sid in ids:
                    protected.setdefault(f"{what}:{sid}", f"从 {old} 传下来的，分不清是哪几个字，整段都算你改定的")


def by_reader(store: Any, edits: Edits | None = None) -> frozenset[int]:
    """读者写下的那些原文、译文版本（version_id）：某一段现在用的、或者旧网页当时用的那一版在里面，才标“读者改定”。

    读者直接写的、采纳或另改建议的；后来只跟着换了记号的；从它拆出来、和它并成的（分不清是哪几个字，算整段）。
    edits 是调用的人刚读齐的，正在写下一个动作的时候只能给它。整版退回去用的是当初那一版，是谁写的就算谁的。书名、作者、译名、题名、AI 注、导读自己记着 by，不从这里问。
    """
    side = {"segment": SOURCE, "translation": WORDS}
    out: set[int] = set()
    using: dict[Key, int] = {}
    for a in (edits or read(store)).actions:
        mine = [x for x in a["changes"] if x["kind"] in side]
        if not a["back_to"]:
            his = {*a["fixed"], *(f"{side[kind]}:{sid}" for (kind, sid), v in using.items() if v in out)}
            for old, ids in a["moved"]:
                his.update(f"{what}:{sid}" for what in (SOURCE, WORDS) if f"{what}:{old}" in his for sid in ids)
            out.update(x["after"] for x in mine if f"{side[x['kind']]}:{x['id']}" in his)
        using.update({(x["kind"], x["id"]): x["after"] for x in mine})
    return frozenset(out)


def with_marks(store: Any, snapshot: dict[str, Any], versions: list[int | None], marks: dict[str, list[str]],
               closed_gaps: list[str], number: int) -> dict[str, Any]:
    """底本带上读者确认过的有效记号、销掉的缺口，网页、核对、缺项都从这里取。

    原文已经改掉、译文里还留着记号的缺口也补进来：网页上还要点得开原页。versions 是各段用的译文版本，number 是改到第几个动作。
    """
    have = {g["gap_id"]: g for g in snapshot["gaps"]}
    texts = store.get_artifacts_by_version_ids(v for v in versions if v is not None).values()
    if lost := {g for r in texts for g in GAP_MARKER_RE.findall(r.content["translation"])} - set(have):
        every = d.adopted(store, "gap")
        have.update({g: every[g] for g in lost if g in every})
    filled = {p for s in snapshot["segments"] for p in s["pages"]}
    kinds = {(True, "空白"): "有内容", (True, "只有略过内容"): "有内容", (False, "有内容"): EMPTIED}  # 插进来的、删空了的页
    progress = {p: {**x, "page_content_kind": kinds.get((p in filled, x["page_content_kind"]), x["page_content_kind"])}
                for p, x in snapshot["page_progress"].items()}
    return {**snapshot, "gaps": [have[g] for g in sorted(have)], "reader_marks": marks, "closed_gaps": closed_gaps, "page_progress": progress,
            **({"reader_settled": settled(store, snapshot, number), "by_reader": _fixed_now(store, snapshot, versions)} if number else {})}


def _fixed_now(store: Any, snapshot: dict[str, Any], versions: list[int | None]) -> dict[str, list[str]]:
    """这一版书里，哪几段用的译文、原文是读者写下的：段号 → 哪几样。网页照它标“读者改定”。"""
    wrote = by_reader(store)
    found = {s["segment_id"]: [what for what, v in ((WORDS, version), (SOURCE, s["version_id"])) if v in wrote]
             for s, version in zip(snapshot["segments"], versions)}
    return {sid: what for sid, what in found.items() if what}


def settled(store: Any, snapshot: dict[str, Any], number: int) -> dict[str, list[Any]]:
    """读者已经动过原文的段：改字、改归属、挪位置，或者并掉、拆掉了。底本里先前说这几段没有着落的，不再列。

    和封存的那一版底本比：只因为别处改号、文字跟着换了记号的不算动过；整版退回去、段又是原来那一版的，照旧要列。
    joined 是读者并成的、跨页的段各印在哪几页，说这两页接不接得上的疑问跟着了结。
    """
    sealed = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="translation_basis").content["snapshot_version_id"]
    first = store.get_artifact_by_version_id(sealed).content["segment_versions"]
    fixed = {x for a in read(store).actions[:number] for x in a["fixed"]}
    now = {s["segment_id"]: s for s in snapshot["segments"]}
    return {"segments": sorted(sid for sid, v in first.items() if sid not in now
                               or (now[sid]["version_id"] != v and f"{SOURCE}:{sid}" in fixed)),
            "joined": [s["pages"] for sid, s in now.items() if sid not in first and len(s["pages"]) > 1]}


# --- 准不准改，要不要重制 ---


def published(store: Any) -> list[dict[str, Any]]:
    """出过的各版网页，照先后。"""
    found = [r for r in d.adopted(store, "web_version").values() if r["state"] == "已发布"]
    return sorted(found, key=lambda r: int(r["web_version"][1:]))


def check_open(store: Any) -> None:
    if not published(store):
        raise ValueError("这本书还没有出过网页，出了头一版才能改")


def basis_of(store: Any, production_id: str) -> dict[str, Any] | None:
    """这一次制作当时的完整依据；早先出的没有存。"""
    rec = store.get_adopted_artifact(production_id, artifact_kind=WEB_BASIS)
    return None if rec is None else rec.content


# 下面几样只看动作的记录，不重放全书，工作台随时可以问


def places(action: dict[str, Any]) -> list[dict[str, str]]:
    """一个动作动了哪几处：key 认是不是同一处，what 给读者看。"""
    out: dict[str, dict[str, str]] = {}
    for item in action["asked"]:
        do = item["do"]
        if do == FINE:
            continue
        if do == BACK:
            key, uid, what = BACK, "", f"整本退回到 {item['to']}"
        elif do == "改译名":
            key, uid, what = f"{NAME}:{item['source']}|{item.get('scope') or ''}", "", f"译名“{item['source']}”"
        elif do in ("改书名", "改作者", "改导读"):
            key, uid, what = do[1:], "", do[1:]
        elif item.get("id"):
            key, uid, what = str(item["id"]), str(item["id"]), f"{do} {item['id']}"
        else:  # 新插进来的，那时还没有号
            key, uid, what = f"{do}:{action['number']}", "", f"{do}了一段"
        out.setdefault(key, {"key": key, "id": uid, "what": what})
    return list(out.values())


def _unmade(store: Any) -> list[dict[str, Any]]:
    """阅读版还没有跟上的动作：后来改的，和阅读版里有、现在撤掉了的。历史目录丢失后另号恢复的旧版不回退已覆盖进度；
    改回从前、指回去用旧的那一版的，照那一版算。"""
    done = published(store)
    name = e_store.current_version(store, done)
    if not name:
        return []
    current = next(r for r in done if r["web_version"] == name)
    basis = basis_of(store, current["production_id"])
    covered = int(basis["revision"]) if basis else 0
    actions = read(store).actions
    then, now = line_of(actions[:covered])[0], line_of(actions)[0]
    return [actions[n - 1] for n in sorted(set(then) ^ set(now))]


def behind(store: Any) -> list[dict[str, str]]:
    """阅读版还没有的是哪几处。同一处改几回算一处；改了又撤回去、和阅读版用的一样了，就不算。"""
    out: dict[str, dict[str, str]] = {}
    for action in _unmade(store):
        for x in places(action):
            out.setdefault(x["key"], x)
    return list(out.values())


def waiting(store: Any) -> bool:
    """书改过了，最新一版网页还没有跟上。"""
    return bool(_unmade(store))


def loose_notes(store: Any, now: Any) -> list[dict[str, Any]]:
    """读者改了译文以后挂不住的 AI 注：原来挂得好好的那几个字没有了，或者变成了好几处。列出来等读者重新定位，不替他猜。
    本来就挂在段末的（没有落点、表）不算。now 是 edition.current 交回的。"""
    notes = {nid: n for nid, n in d.adopted(store, "ai_note").items() if n["state"] == NOTE_IN_USE and n["quote"]}
    at = {s["segment_id"]: s for s in now.snapshot["segments"]}
    using = {nid: now.states[n["segment_id"]].translation_version_id for nid, n in notes.items() if n["segment_id"] in at}
    moved = [nid for nid, version in using.items() if version and version != notes[nid]["translation_version_id"]
             and at[notes[nid]["segment_id"]]["role"] != "表"]
    texts = store.get_artifacts_by_version_ids(v for nid in moved for v in (using[nid], notes[nid]["translation_version_id"]) if v)
    out = []
    for nid in moved:
        note, was = notes[nid], texts.get(notes[nid]["translation_version_id"])
        count = texts[using[nid]].content["translation"].count(note["quote"])
        if count != 1 and was is not None and was.content["translation"].count(note["quote"]) == 1:
            out.append({"id": nid, "segment_id": note["segment_id"], "quote": note["quote"], "text": note["text"],
                        "seen": stamp_of(store, now.edits, "ai_note", nid),
                        "why": f"原来挂在“{note['quote']}”后面，这几个字{'现在有好几处' if count else '改掉了'}，要重新定位"})
    return out


def pointers(store: Any) -> dict[str, dict[str, int]]:
    """回退时要一起换回去的几样，现在各采用哪一版。段和次序由底本快照钉着，不在这里。"""
    kinds = ("translation", "name_table", "ai_note", "guide_text", "scout", "overview")
    out: dict[str, dict[str, int]] = {k: {} for k in kinds}
    for r in store.conn.execute("SELECT artifact_kind, artifact_id, version_id FROM adopted_versions "
                                f"WHERE artifact_kind IN ({','.join('?' * len(kinds))}) ORDER BY artifact_kind, artifact_id", kinds):
        out[r["artifact_kind"]][r["artifact_id"]] = int(r["version_id"])
    return out


