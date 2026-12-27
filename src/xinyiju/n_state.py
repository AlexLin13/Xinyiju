"""注释和导读办到哪一步、现在用哪几条注、导读是什么、为什么没有。

不另存进度。都从派工单、写注稿、导读稿、复审结论和落下来的成果现算，只读。
“照复审该是什么”由 NoteFacts.due_notes、due_guide 从稿子和结论重算，一律照读者动手以前的书库（r_state.before）算；
“现在用哪一版”看 ai_note、guide_text 的采用版，读者改过的由 r_state 逐条核过前后相接。对不上就报 FactsBroken。
只比事实（哪一稿、哪条结论、留下的字），程序自己拟的措辞不比：换了新版程序，旧书照样打得开、办得完。

办到一半读者改了译名：稿子里真写着旧译法的，当没写过，只重写、重审那一件；没写着的照用。

统筹一件装不下的分窗办（np_w01 起，一窗一张单，依次办）。办到第几窗、前面定了什么，都照收下的几窗一窗一窗重放（_chain），
每窗发出去的索引要和重放到那里的一样；前面哪一窗依据的译文改过，从那一窗起不算数，等读者看过新价再重办。
预先算过发不出去的附项记在 annex_blocked 里，绕过它往下办：它只欠它自己，不挡别的附项，更不挡正文。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from . import commission, decisions
from . import d_draft as d
from . import e_names, e_store, n_windows, pricing, r_state
from .d_deliver import read_snapshot
from .e_state import FactsBroken, NotSettled, Step, note_candidates, sealed_version
from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .n_formats import AI, DROP, DROP_PARTS, GUIDE, IN_USE, KEEP, NOT_USED, READER
from .storage import TERMINAL_ORDER_STATUSES

PLAN, WINDOW, WRITE, INTRO, AUDIT = "统筹", "分窗统筹", "写注", "导读", "复审"
# 分窗和一件的统筹是同一步，一本书只走其中一样。导读的材料里没有注稿，不用等，和写注同一轮
ROUNDS: dict[str, int] = {PLAN: 71, WINDOW: 71, WRITE: 72, INTRO: 72, AUDIT: 74}
SHOWN = {**ROUNDS, INTRO: 73}  # 看进度时一步一行，导读另列
PROCESSES: dict[str, str] = {PLAN: "note_plan", WINDOW: "note_window", WRITE: "note_write", INTRO: "guide", AUDIT: "note_audit"}
_KINDS = {PLAN: "note_plan", WINDOW: "note_window", WRITE: "note_draft", INTRO: "guide_draft", AUDIT: "note_verdict"}  # 收下的成果
PLAN_ORDER, INTRO_ORDER = "np_book", "gd_book"
BLOCKED = "annex_blocked"
MONEY = "余额"  # 发不出去的几种里，不是型号装不下、是授权的上限不够的那一种
BLOCKED_WORDS = {False: "材料太长，选定的型号一次装不下", True: "剩下的授权不够占住这一件"}  # 印在书末的说法
_MARKS = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
PREFIXES = {WRITE: "nw_", AUDIT: "na_"}

STALE_NOTE = "写注以后这一段的译文改过，旧稿不用"
REWRITTEN_OUT = "改过译名以后重写重审，没有留下"
NO_GUIDE_ASKED = "报价时选了不要"


class NotAnnotated(NotSettled):
    """译文已经落定，注释和导读还没有办完。正文这时已经能读、能带走，见 edition.current。"""


def delivered(store: Any) -> bool:
    """连同附项的完整一版出过没有。先读的正文出得再多也不算：附项还要接着落。"""
    return any(e_store.scope_of(store, r["production_id"]) == e_store.WHOLE for r in r_state.published(store))


def redone(store: Any) -> frozenset[tuple[str, str]]:
    """读者看过增量、点过头要重办的那几件没办成的：（单号，件号）。没点过头的，刷新多少回也不重办。"""
    return frozenset((order, unit) for one in decisions.listed(store, decisions.REDO_ANNEX) for order, unit in one.detail["units"])


@dataclass(frozen=True)
class Note:
    note_id: str      # A0001 起
    segment_id: str
    quote: str        # 译文里的落点；空的、找不到的、不唯一的落段末
    text: str
    version_id: int   # 现在用的是 ai_note 的哪一版
    by: str           # “AI” 或 “读者”


@dataclass(frozen=True)
class Guide:
    paragraphs: tuple[str, ...]
    version_id: int
    by: str


@dataclass(frozen=True)
class Annotations:
    """现在这一版书的注和导读。said 是“关于这个中文版”里照实写的两句，没做这道工艺的老书为空。"""

    notes: tuple[Note, ...] = ()
    guide: Guide | None = None
    why_no_guide: str = "没有做导读"
    said: dict[str, str] | None = None

    @property
    def has_any(self) -> bool:
        return bool(self.notes or self.guide)


@dataclass(frozen=True)
class Order:
    kind: str
    order_id: str
    status: str
    unknown: bool              # 有发出去没有回音、还没定下来的
    unsent: bool               # 一次也没有发出去过（对方明说没受理的不算发过）
    units: list[dict[str, Any]]
    remaining: frozenset[str]
    materials: dict[str, Any]  # step1 的材料，开单时存下的
    asked: dict[str, Any] | None  # 说过要查、还没有给的

    @property
    def settled(self) -> bool:
        return self.status in TERMINAL_ORDER_STATUSES

    @property
    def unit_ids(self) -> list[str]:
        return [u["unit_id"] for u in self.units]


def window_id(number: int) -> str:
    return f"w{number:02d}"


@dataclass(frozen=True)
class Chain:
    """分窗的统筹办到哪里：从头一窗重放到第一处接不上的地方。"""

    orders: tuple[Order, ...]        # 算数的几窗
    index: n_windows.Index           # 办完这几窗的全部决定
    rows: dict[str, dict[str, Any]]  # 候选号 → 当初给统筹看的那一行
    state: str                       # 空的是还有下一窗要办；等、没办成、依据改过、没定完、齐
    why: str = ""

    @property
    def next(self) -> str:
        return window_id(len(self.orders) + 1)


def check_blocked(content: dict[str, Any]) -> None:
    """发不出去的附项：step 是哪一步，id 是哪一件（整件的那几步写 book），kind 是哪一种，stamp、need 是凭什么算的。"""
    for row in content["rows"]:
        if set(row) != {"step", "id", "kind", "why", "stamp", "need"} or row["step"] not in ROUNDS or not all(
                isinstance(row[k], str) and row[k].strip() for k in ("id", "kind", "why")) or type(row["need"]) is not int:
            raise ValueError(f"annex_blocked 的一行不对：{row}")


class NoteFacts:
    """这一刻库里的事实，一次读齐。"""

    def __init__(self, store: Any, *, without: frozenset[str] = frozenset(), snapshot: dict[str, Any] | None = None) -> None:
        """作废的单不算；without 是当没有开过的几张。snapshot 是调用的人手上那份封存的底本，不给就用到时自己读。"""
        self.now, self.store = store, r_state.before(store)  # now 只在落笔时用：读者先动过的段，注不能照旧挂上去
        store = self.store
        self.redone = redone(store)
        # 欠着的有没有可能又接着办：读者点头重办过，或者有过发不出去的（换了型号、加了授权就会接上）。完整的出过以后也还要落
        self.reopened = bool(self.redone) or bool(store.list_artifact_versions(d.BOOK_ID, artifact_kind=BLOCKED))
        self.wanted = commission.late_choices(store) or {"AI 注": False, "导读": False}
        self.orders: dict[str, Order] = {}
        for row in store.conn.execute(
                "SELECT *, NOT EXISTS (SELECT 1 FROM send_attempts a WHERE a.order_id = w.order_id AND a.accounting_state != 'released') "
                "AS unsent, EXISTS (SELECT 1 FROM send_attempts a WHERE a.order_id = w.order_id AND a.outcome = 'uncertain' AND a.is_superseded = 0) "
                f"AS unknown FROM work_orders w WHERE round_no IN ({','.join('?' * len(set(ROUNDS.values())))}) AND status != 'voided' "
                "ORDER BY round_no, w.rowid", tuple(set(ROUNDS.values()))):
            if row["order_id"] not in without:
                self._read(row)
        self.owner = {(o.kind, uid): o for o in self.orders.values() for uid in o.unit_ids}  # 改名以后重写、重审过的，认最后一张
        self.got = {kind: self._received(kind) for kind in ROUNDS}  # 哪一步 → 号 → 收下的成果
        self.topics = {uid: next(u for u in o.units if u["unit_id"] == uid) for (kind, uid), o in self.owner.items() if kind == WRITE}
        rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind=BLOCKED)
        self.blocked: dict[tuple[str, str], dict[str, Any]] = {(r["step"], r["id"]): r for r in (rec.content["rows"] if rec else ())}
        self._candidates: list[dict[str, Any]] | None = None
        self._snapshot = snapshot
        self._chained: Chain | None = None
        summed = self.got[PLAN].get(d.BOOK_ID)
        if summed is not None and summed.source_order_id is None and summed.content != self.summed_plan():
            raise FactsBroken("汇总的全书题目和收下的几窗统筹对不上")
        self.outdated = self._outdated()

    def _read(self, row: Any) -> None:
        kind = next((k for k, n in ROUNDS.items() if n == row["round_no"] and row["process_name"] == PROCESSES[k]), None)
        if kind is None:
            raise FactsBroken(f"注释导读这一关里有不认得的派工单 {row['order_id']}")
        materials = json.loads(row["step_materials_json"])
        history = json.loads(row["step_history_json"] or "[]")
        parts = json.loads(row["split_parts_json"]) if row["split_parts_json"] else []
        units, remaining = json.loads(row["target_units_json"]), json.loads(row["remaining_units_json"])
        opened = {u["unit_id"]: u for u in units}
        if any(opened.get(u["unit_id"]) != u for part in [remaining, *(p["units"] for p in parts)] for u in part):
            raise FactsBroken(f"派工单 {row['order_id']} 还没办成的那几件，和开单时的不一样")
        if again := {u for order, u in self.redone if order == row["order_id"]}:  # 准许重办的只是没办成的那几件；收下的照旧算它交来的
            units, remaining = ([u for u in part if u["unit_id"] not in again] for part in (units, remaining))
            if not units:
                return
        self.orders[row["order_id"]] = Order(
            kind, row["order_id"], row["status"], bool(row["unknown"]), bool(row["unsent"]), units, frozenset(u["unit_id"] for u in remaining),
            materials.get("step1", {}), history[0]["payload"] if row["current_step"] == 2 and "step2" not in materials else None)

    def _outdated(self) -> set[str]:
        """写好以后译名、书名、题名又改过，字里还写着旧译法的稿子。完整的出过以后不再看：以后的改名就是改书。"""
        changes = commission.name_changes(self.store)
        if not changes or delivered(self.store):
            return set()
        out = set()
        table = self.store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table").content
        for (kind, uid), order in self.owner.items():
            rec = self.got[kind].get(uid) if kind in (WRITE, INTRO) else None
            if rec is None:
                continue
            unit = next(u for u in order.units if u["unit_id"] == uid)
            since = unit.get("check_data", {}).get("name_table_version_id", rec.version_id)  # 照哪一版译名表写的
            later = [c for c in changes if c["after_version_id"] > since]
            words = [rec.content["text"]] if kind == WRITE else [*rec.content["paragraphs"], rec.content["why_not"]]
            if later and _still_says(self.store, later, table, words):
                out.add(GUIDE if kind == INTRO else uid)
        return out

    def of(self, kind: str) -> list[Order]:
        return [o for o in self.orders.values() if o.kind == kind]

    def _received(self, kind: str) -> dict[str, Any]:
        """这一步收下的；单子说收下了而成果不在，或者采用的不是这张单交来的，报错。"""
        adopted, out = self.store.list_adopted_artifacts(artifact_kind=_KINDS[kind]), {}
        mine = {uid: o for (k, uid), o in self.owner.items() if k == kind}
        for uid, o in mine.items():
            rec = adopted.get(uid)
            here = rec is not None and rec.source_order_id == o.order_id
            if o.settled and here != (o.status == "completed" if kind in (PLAN, WINDOW, INTRO) else uid not in o.remaining):
                raise FactsBroken(f"派工单 {o.order_id} 收下的 {uid} 取不出来，或者不是它交来的那一份")
            if here:
                out[uid] = rec
        summed = adopted.get(d.BOOK_ID) if kind == PLAN and d.BOOK_ID not in mine else None
        if summed is not None and summed.source_order_id is None:  # 几窗汇总成的；对不对在 summed_plan 里照几窗重算
            return {d.BOOK_ID: summed}
        again = {order for order, _ in self.redone}  # 点过头要重办的几窗，先前交来的不再算数
        if strange := sorted(uid for uid in set(adopted) - set(mine) if adopted[uid].source_order_id not in again):
            raise FactsBroken(f"{kind}的成果 {strange} 找不到是哪张派工单交来的")
        return out

    def draft(self, uid: str) -> Any:
        """写成、现在还能用的那一稿；写着旧译法的当没有。"""
        rec = self.got[INTRO].get(d.BOOK_ID) if uid == GUIDE else self.got[WRITE].get(uid)
        return None if uid in self.outdated else rec

    # --- 分窗的统筹 ---

    @property
    def candidates(self) -> list[dict[str, Any]]:
        if self._candidates is None:
            sealed, held = sealed_version(self.store), self._snapshot
            if held is None or held["snapshot_version_id"] != sealed:
                held = read_snapshot(self.store, sealed)
            self._candidates = note_candidates(self.store, held)
        return self._candidates

    @property
    def chain(self) -> Chain:
        if self._chained is None:
            self._chained = self._replay(fresh=self.plan is None)
        return self._chained

    def _replay(self, *, fresh: bool) -> Chain:
        """一窗一窗重放。fresh：还没汇总的要看依据的译文改没改过；汇总以后题号就固定了，改名、改稿由写注那一步各自认。"""
        index, rows, orders = n_windows.Index(), {}, []
        while (order := self.owner.get((WINDOW, window_id(len(orders) + 1)))) is not None:
            if not order.settled:
                return Chain(tuple(orders), index, rows, "等")
            if fresh and (why := self._moved(order, index, rows)):
                return Chain(tuple(orders), index, rows, "依据改过", why)
            rec, given = self.got[WINDOW].get(order.unit_ids[0]), order.materials["candidates"]
            if rec is None:
                return Chain(tuple(orders), index, rows, "没办成")
            index, bad = n_windows.fold(index, rec.content, [c["candidate_id"] for c in given])
            if bad:
                raise FactsBroken(f"第 {len(orders) + 1} 窗统筹收下的决定重放不出来：{'；'.join(bad)}")
            rows |= {c["candidate_id"]: c for c in given}
            orders.append(order)
            if order.materials["last_window"]:
                every = {c["candidate_id"] for c in self.candidates} if fresh else set(rows)
                if every != set(rows) or every != set(index.places):  # 收件时已经一窗一窗核过，定稿以前拿通读交来的全部候选再对一遍
                    raise FactsBroken(f"分窗的统筹办到最后一窗，候选和通读交来的对不上：{sorted(every ^ set(index.places))}")
                done = rec.content["whole_checked"] and not index.unsettled
                return Chain(tuple(orders), index, rows, "齐" if done else "没定完",
                             "" if done else "；".join(o["why"] for o in index.unsettled) or "最后一窗没有把全部题目对过")
        return Chain(tuple(orders), index, rows, "")

    def _moved(self, order: Order, index: n_windows.Index, rows: dict[str, dict[str, Any]]) -> str:
        """这一窗依据的东西和现在的还一不一样：前面几窗的决定，和它看到的译文。字没有变的换版照用。"""
        if any(order.materials[k] != v for k, v in index.material(rows).items()):
            return "前面的窗重新定过"
        seen = order.units[0]["check_data"]["translation_version_ids"]
        now = {sid: commission.adopted_version(self.store, "translation", sid) for sid in seen}
        changed = [sid for sid, v in seen.items() if now[sid] != v]
        texts = self.store.get_artifacts_by_version_ids([v for sid in changed for v in (seen[sid], now[sid]) if v is not None])
        if any(now[sid] is None or texts[seen[sid]].content["translation"] != texts[now[sid]].content["translation"] for sid in changed):
            return "这一窗看过的译文后来改过"
        return ""

    def summed_plan(self) -> dict[str, Any]:
        """几窗都定完以后的全书题目，照一件办成的样子，另写明每个候选从哪一份通读的第几条来。"""
        chain = self.chain
        sources = {cid: s for o in chain.orders for cid, s in o.units[0]["check_data"]["sources"].items()}
        return {
            "topics": [{"topic_id": tid, **t, "sources": [
                {"candidate_id": cid, "segment_id": chain.rows[cid]["segment_id"], **sources[cid]} for cid in t["candidate_ids"]]}
                for tid, t in chain.index.topics.items()],
            "skipped": [{"candidate_id": cid, "why": why} for cid, why in chain.index.skipped.items()],
            "windows": [{"order_id": o.order_id, "version_id": self.got[WINDOW][o.unit_ids[0]].version_id} for o in chain.orders]}

    # --- 办到哪一步 ---

    @property
    def plan(self) -> dict[str, Any] | None:
        """统筹交来的；没派、没办成都是空，要分开看 of(PLAN)。"""
        rec = self.got[PLAN].get(d.BOOK_ID)
        return None if rec is None else rec.content

    @property
    def topic_count(self) -> int:
        return len((self.plan or {"topics": []})["topics"])

    def to_audit(self) -> list[str]:
        """实际写出来、要有复审结论的：导读放第一个，注照号排。"""
        guide = self.draft(GUIDE)
        return [GUIDE] * bool(guide and guide.content["paragraphs"]) + sorted(
            nid for nid in self.topics if (rec := self.draft(nid)) is not None and rec.content["text"])

    def unaudited(self) -> list[str]:
        """现在这一稿还没有送审过的。送过、没得到结论的不再送；算过装不下的也不送。

        导读先独自审过、后来才补回注的，同一稿和那几条注一起再审一回：说没说破、和注重不重，得放在一起看。
        """
        sent = {(u["unit_id"], u["check_data"]["draft_version_id"]) for o in self.of(AUDIT) for u in o.units}
        everything = self.to_audit()
        left = [uid for uid in everything if (uid, self.draft(uid).version_id) not in sent and (AUDIT, uid) not in self.blocked]
        if self.reopened and GUIDE in everything and GUIDE not in left and (AUDIT, GUIDE) in self.owner:
            beside = {n["note_id"] for n in self.owner[(AUDIT, GUIDE)].materials.get("all_notes", [])}
            left = [GUIDE] * bool(set(left) - beside) + left
        return left

    def unwritten(self, topic_ids: list[str]) -> list[str]:
        """还没有派出去写的，和写着旧译法、要重写的题；算过装不下的不算。"""
        return [nid for nid in topic_ids if (nid not in self.topics or nid in self.outdated) and (WRITE, nid) not in self.blocked]

    @property
    def topic_ids(self) -> list[str]:
        """题目定下以后，写注用的号：照落点在书里的先后从 A0001 编起。"""
        return [f"A{n:04d}" for n in range(1, self.topic_count + 1)]

    @property
    def intro_due(self) -> bool:
        """导读还要不要派去写。"""
        return self.wanted["导读"] and (not self.of(INTRO) or GUIDE in self.outdated) and (INTRO, d.BOOK_ID) not in self.blocked

    def _plan_step(self) -> Step | None:
        """统筹还差哪一步；定完了、办不成了、发不出去的都是空的。"""
        if self.plan is not None or self.of(PLAN) or (PLAN, d.BOOK_ID) in self.blocked:
            return None
        if not self.of(WINDOW):
            return Step("派", PLAN) if self.candidates else None
        chain = self.chain
        if chain.state == "齐":
            return Step("落", PLAN)
        return Step("派", WINDOW, (chain.next,)) if chain.state == "" else None  # 依据改过、没定完的，等读者看过新价点头，见 to_redo

    def next_step(self) -> Step:
        """下一步：派、等、落，或者办完。没有候选的不派统筹；统筹没办成的不写注，导读照写。"""
        if waiting := [o for o in self.orders.values() if not o.settled]:
            return Step("等", waiting[0].kind, tuple(o.order_id for o in waiting))
        if self.wanted["AI 注"]:
            if (step := self._plan_step()) is not None:
                return step
            if self.unwritten(self.topic_ids):
                return Step("派", WRITE)
        if self.intro_due:
            return Step("派", INTRO)
        if self.unaudited():
            return Step("派", AUDIT)
        return Step("落") if self.unlanded() else Step("办完")

    # --- 照复审该是什么 ---

    def _verdict(self, uid: str) -> Any:
        """对现在这一稿的结论；审的是换掉的旧稿，不算。"""
        rec, order, draft = self.got[AUDIT].get(uid), self.owner.get((AUDIT, uid)), self.draft(uid)
        seen = next((u["check_data"]["draft_version_id"] for u in order.units if u["unit_id"] == uid), None) if order else None
        return rec if rec is not None and draft is not None and seen == draft.version_id else None

    def due_notes(self) -> dict[str, dict[str, Any]]:
        """复审明说“留”的注，各应落成什么。没有结论的、删的都不在里面。"""
        out = {}
        for nid, unit in self.topics.items():
            draft, verdict = self.draft(nid), self._verdict(nid)
            if draft is None or verdict is None or verdict.content["verdict"] != KEEP:
                continue
            out[nid] = {
                "note_id": nid, "segment_id": unit["payload"]["segment_id"], "quote": unit["payload"]["quote"],
                "text": draft.content["text"], "by": AI, "state": IN_USE, "why": "",
                "translation_version_id": unit["check_data"]["translation_version_id"],
                "draft_version_id": draft.version_id, "verdict_version_id": verdict.version_id}
        return out

    def due_guide(self) -> dict[str, Any]:
        """导读应落成什么：复审以后剩下的各段，或者没有导读的原因。"""
        draft, verdict = self.draft(GUIDE), self._verdict(GUIDE)
        paragraphs: list[str] = []
        if draft is None:
            why = f"导读还没有写：{BLOCKED_WORDS[row['kind'] == MONEY]}" if (row := self.blocked.get((INTRO, d.BOOK_ID))) else "导读没有写成"
        elif not draft.content["paragraphs"]:
            why = f"写导读的 AI 说明不写：{draft.content['why_not']}"
        elif verdict is None:
            why = "写好的导读没有取得复审的结论，不能用"
        elif verdict.content["verdict"] == DROP:
            why = "写好的导读，复审以后整篇删去了"
        else:
            gone = verdict.content["drop_paragraphs"] if verdict.content["verdict"] == DROP_PARTS else []
            why, paragraphs = "", [p for n, p in enumerate(draft.content["paragraphs"], start=1) if n not in gone]
        order = self.owner.get((INTRO, d.BOOK_ID))
        return {"paragraphs": paragraphs, "why_not": why, "by": AI,
                "name_table_version_id": order.units[0]["check_data"]["name_table_version_id"] if order else None,
                "draft_version_id": draft.version_id if draft else None,
                "verdict_version_id": verdict.version_id if verdict else None}


    # --- 落下来的对不对 ---

    def note_now(self, nid: str, due: dict[str, Any] | None, version: int | None) -> dict[str, Any]:
        """这条注该落成什么。version 是落的时候那一段用的译文：和统筹时不是同一版的，只因为改了译名的照用，别的留一条“不用”的。"""
        if due is None:  # 早先落过，改名以后重写重审，这回没有留下
            had = self.store.get_adopted_artifact(nid, artifact_kind="ai_note").content
            return {**had, "state": NOT_USED, "why": had["why"] or REWRITTEN_OUT}
        if version == due["translation_version_id"] or self._only_renamed(due["segment_id"], due["translation_version_id"], version):
            return {**due, "translation_version_id": version}
        return {**due, "state": NOT_USED, "why": STALE_NOTE, "translation_version_id": version or 0}

    def _only_renamed(self, sid: str, was: int, now: int | None) -> bool:
        """从 was 到 now，每换一版都是改名复看改的字，或者读者改的题名。"""
        steps = {r["before_version_id"]: r["after_version_id"] for r in d.adopted(self.store, "translation_apply").values()
                 if r["segment_id"] == sid and r["after_version_id"] is not None and r["review_order_id"].startswith(_RENAMING)}
        steps.update({t["before_version_id"]: t["after_version_id"] for c in commission.name_changes(self.store)
                      for t in c["titles"] if t["segment_id"] == sid and t["after_version_id"] is not None})
        while was != now and was in steps:
            was = steps.pop(was)
        return was == now

    def landing(self) -> dict[str, dict[str, Any]]:
        """照此刻各段的译文，每条注各该落成什么；早先落过、现在不该有的也在里面。"""
        due, had = self.due_notes(), self.store.list_adopted_artifacts(artifact_kind="ai_note")
        # 出过完整的一版以后才补办的：早先落好的一条不动，读者多半已经接着它改过
        return {nid: had[nid].content if self.reopened and nid in had and nid in due and _same_draft(had[nid].content, due[nid])
                else self.note_now(nid, due.get(nid), self._words_now(due[nid]["segment_id"]) if nid in due else None)
                for nid in sorted({*due, *had})}

    def _words_now(self, sid: str) -> int | None:
        """这一段此刻用的译文。先读着的时候读者改过的，认改过的那一版；段已经拆掉、并掉的没有。"""
        rec = self.now.get_adopted_artifact(sid, artifact_kind="segment")
        return None if rec is not None and rec.content.get("retired") else commission.adopted_version(self.now, "translation", sid)

    def unlanded(self) -> bool:
        """有没有该落、还没落的：没落过，或者落的是换掉的那一稿、那条结论。落过以后字被动了手脚的不在这里补，annotations 会报错。

        完整的出过的早已落齐，以后改书另有记录；只有读者点过头要重办的，补回来的还要落。
        """
        if delivered(self.store) and not self.reopened:
            return False

        def old(had: dict[str, Any] | None, want: dict[str, Any]) -> bool:
            return had is None or not _same_draft(had, want)

        due, had = self.due_notes(), d.adopted(self.store, "ai_note")
        written = [uid for o in self.of(WRITE) for uid in o.unit_ids]
        again = {uid for uid in written if written.count(uid) > 1}  # 改名以后重写过的，这回没留下的要撤
        guide = self.store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
        return any(old(had.get(nid), want) for nid, want in due.items()) or any(
            had[nid]["state"] == IN_USE for nid in had if nid not in due and nid in again) or (
            self.wanted["导读"] and old(guide and guide.content, self.due_guide()))


_RENAMING = "nr_"  # 改名复看的单号开头，见 e_state


def _still_says(store: Any, changes: list[dict[str, Any]], table: dict[str, Any], words: list[str]) -> bool:
    """这几段字里还有没有写着换掉的旧译法、旧书名、旧作者名、旧题名。已经是新译法一部分的不算。"""
    olds = e_names.old_words(changes, table)
    now = {t["segment_id"]: t["text"] for t in table["titles"]}
    for change in changes:
        before = store.get_artifact_by_version_id(change["before_version_id"]).content
        pairs = [(before[k]["text"], table[k]["text"]) for k in ("book_title", "author")]
        pairs += [(t["text"], now.get(t["segment_id"], t["text"])) for t in before["titles"]]
        for was, new in ((_MARKS.sub("", a).strip(), _MARKS.sub("", b).strip()) for a, b in pairs):
            if was and was != new:
                olds.setdefault(was, []).append({"source": was, "translation": new, "scope": ""})
    return any(e_names.places("", 0, text, olds) for text in words)


def _same_draft(had: dict[str, Any], want: dict[str, Any]) -> bool:
    """落的是不是同一稿、同一条结论。"""
    return all(had[k] == want[k] for k in ("draft_version_id", "verdict_version_id"))


def _same_note(had: dict[str, Any], want: dict[str, Any]) -> bool:
    """同一稿、同一条结论、同样的字、用不用也一样。为什么不用是程序的话，不比；落的时候是哪一版译文，也只作记录。"""
    return all(had[k] == want[k] for k in ("note_id", "segment_id", "quote", "text", "by", "state", "draft_version_id", "verdict_version_id"))


def _same_guide(had: dict[str, Any], want: dict[str, Any]) -> bool:
    return all(had[k] == want[k] for k in ("paragraphs", "by", "draft_version_id", "verdict_version_id"))


# --- 现在用的 ---


def annotations(store: Any, facts: NoteFacts | None = None) -> Annotations:
    """现在用哪几条注、哪一篇导读。还没办完抛 NotAnnotated；和稿子、复审结论对不上抛 FactsBroken。"""
    if commission.late_choices(store) is None:
        return Annotations()
    facts = facts or NoteFacts(store)
    step = facts.next_step()
    if step.what != "办完":
        if not (facts.reopened and delivered(store)):
            raise NotAnnotated("注释和导读还没有办完" + (f"：{step.kind}" if step.kind else ""))
        return _landed(store, facts)

    r_state.read(store)  # 读者动过的，记录和采用指针接不接得上在这里核过

    def kept_and_now(kind: str, artifact_id: str) -> tuple[Any, Any]:
        """读者动手以前用的那一版（只能是照稿子和复审结论落下的，下面逐条核），和现在用的。"""
        return tuple(x.get_adopted_artifact(artifact_id, artifact_kind=kind) for x in (facts.store, store))

    due, notes = facts.due_notes(), []
    for nid in sorted({*due, *store.list_adopted_artifacts(artifact_kind="ai_note")}):
        if nid not in facts.topics:
            raise FactsBroken(f"注 {nid} 没有取得复审的“留”")
        kept, now = kept_and_now("ai_note", nid)
        kept = kept.content
        if nid not in due and kept["state"] == IN_USE:
            raise FactsBroken(f"注 {nid} 没有取得复审的“留”")
        if nid in due and not _same_note(kept, facts.note_now(nid, due[nid], kept["translation_version_id"])):
            raise FactsBroken(f"注 {nid} 和写注稿、复审结论对不上")
        if now.content["state"] == IN_USE:
            notes.append(_note(now))
    guide, why = None, NO_GUIDE_ASKED
    if facts.wanted["导读"]:
        kept, now = kept_and_now("guide_text", d.BOOK_ID)
        kept = kept.content
        if kept["paragraphs"] and not _same_guide(kept, facts.due_guide()):  # 早先的程序会因为译名表换版整篇不用，那样的照旧认
            raise FactsBroken("导读和导读稿、复审结论对不上")
        why = now.content["why_not"]
        guide = _guide(now) if now.content["paragraphs"] else None
    return Annotations(tuple(notes), guide, why, _said(facts, notes, guide, why))


# --- 还差什么 ---

NOTES, INTRODUCTION = "AI 注", "导读"
# 一项附项现在算哪一种。前五种是还没到手的；后四种是有了交代的，不再催、不重试。书停没停另看书的状态，不算一种
UNKNOWN, DOING, WAITING, NO_ROOM, FAILED = "未知", "在办", "未到", "容量堵", "失败"
LANDED, DROPPED_ALL, REFUSED_TO, NOT_ASKED = "已留", "审删", "明决不写", "没选"
STILL_OUT = (UNKNOWN, DOING, WAITING, NO_ROOM, FAILED)


def standing(store: Any, facts: NoteFacts | None = None) -> list[dict[str, Any]]:
    """两项附项各到了哪一步：没选、未知、在办、未到、容量堵、失败、明决不写、审删、已留，分得清。done、total 是几件里办了几件。

    can_redo 是要读者看过新价、点过头才接着办的：真失败的，和依据改过要重办的统筹。审删的、明说不写的、没选的不重试；
    还在办的接着办就是；装不下的换个型号、授权不够的加了授权，自己就接上，也不在这里点头。
    """
    facts = facts or NoteFacts(store)

    def said(what: str, state: str, words: str, done: int = 0, total: int | None = None, redo: bool = False) -> dict[str, Any]:
        return {"what": what, "state": state, "done": done, "total": total, "words": words,
                "can_redo": (state == FAILED or redo) and not (what == INTRODUCTION and his_guide)}

    his_guide = ("guide_text", d.BOOK_ID) in r_state.read(store).touched  # 导读读者自己写过了，不拿补办的去盖

    return [_notes_standing(facts, said), _guide_standing(facts, said)]


def _open(orders: list[Order]) -> str | None:
    """这几张单里还有没有没交代的：结果不明的先说。"""
    left = [o.unknown for o in orders if not o.settled]
    return None if not left else UNKNOWN if any(left) else DOING


def _held(facts: NoteFacts, *keys: tuple[str, str]) -> str:
    """这几件里预先算过发不出去的，差在哪里；都发得出去是空的。"""
    return "；".join(dict.fromkeys(facts.blocked[k]["why"] for k in keys if k in facts.blocked))


def to_redo(facts: NoteFacts) -> list[Order]:
    """分窗的统筹里收下过、却要重办才算数的：依据的译文改过的，从改到的那一窗起到最后；最后一窗说还有没定下来的，是那一窗。"""
    if facts.plan is not None or facts.chain.state not in ("依据改过", "没定完"):
        return []
    first = len(facts.chain.orders) + (facts.chain.state == "依据改过")
    return [o for n in range(first, len(facts.of(WINDOW)) + 1) if (o := facts.owner.get((WINDOW, window_id(n)))) is not None]


def _windows_standing(facts: NoteFacts, said: Any) -> dict[str, Any]:
    """分窗的统筹还没有汇总成一份的。"""
    chain, now = facts.chain, len(facts.chain.orders) + 1
    if (state := _open(facts.of(WINDOW))) is not None:
        return said(NOTES, state, f"AI 注正在分窗统筹哪些地方要注，办到第 {now} 窗")
    if chain.state == "没办成":
        return said(NOTES, FAILED, f"AI 注没有办成：统筹第 {now} 窗没有交来")
    if chain.state == "没定完":
        return said(NOTES, FAILED, f"AI 注没有办成：统筹到最后还有没定下来的，{chain.why}")
    if chain.state == "依据改过":
        return said(NOTES, WAITING, f"AI 注的统筹从第 {now} 窗起要重办：{chain.why}", redo=True)
    return said(NOTES, WAITING, f"AI 注的统筹办完了 {len(chain.orders)} 窗，还没办完")


def _notes_standing(facts: NoteFacts, said: Any) -> dict[str, Any]:
    if not facts.wanted[NOTES]:
        return said(NOTES, NOT_ASKED, "没有选 AI 注")
    if why := _held(facts, (PLAN, d.BOOK_ID)):
        return said(NOTES, NO_ROOM, f"AI 注没有办：决定哪些地方要注的那一步发不出去，{why}")
    if (state := _open(facts.of(PLAN))) is not None:
        return said(NOTES, state, "AI 注正在统筹哪些地方要注")
    if facts.of(WINDOW) and facts.plan is None:
        return _windows_standing(facts, said)
    if not facts.of(PLAN) and facts.plan is None:
        step = facts.next_step()
        return said(NOTES, WAITING, "AI 注还没开始") if step == Step("派", PLAN) else said(NOTES, REFUSED_TO, "通读以后没有要注的地方")
    if facts.plan is None:
        return said(NOTES, FAILED, "AI 注没有办成：决定哪些地方要注的那一步没有交来")
    total, groups = len(facts.plan["topics"]), facts.of(WRITE)
    if not total:
        return said(NOTES, REFUSED_TO, "统看以后认为都不用注")
    done, finished = len(facts.got[WRITE]), sum(o.settled for o in groups)
    if (state := _open(groups)) is not None:
        return said(NOTES, state, f"AI 注办到第 {finished} 组" if finished else "AI 注正在写头一组", done, total)
    if facts.unwritten(facts.topic_ids):
        return said(NOTES, WAITING, "AI 注要注的地方定了，还没动笔" if not done else f"AI 注写了 {done} 处，还有 {total - len(facts.topics)} 处没动笔", done, total)
    written = [nid for nid in facts.to_audit() if nid != GUIDE]
    if (state := _open([o for o in facts.of(AUDIT) if set(o.unit_ids) - {GUIDE}])) is not None:
        return said(NOTES, state, "AI 注写好了，正在审", done, total)
    if set(facts.unaudited()) - {GUIDE}:
        return said(NOTES, WAITING, "AI 注写好了，还没审", done, total)
    lost, silent = total - done, [nid for nid in written if facts._verdict(nid) is None]
    held = [k for k in facts.blocked if k[0] in (WRITE, AUDIT) and k[1] != GUIDE]
    if held and len(held) == lost + len(silent):
        return said(NOTES, NO_ROOM, f"AI 注有 {len(held)} 处发不出去：{_held(facts, *held)}", done - len(silent), total)
    if lost or silent:
        return said(NOTES, FAILED, "AI 注" + "，".join(
            [f"有 {lost} 处没有写成"] * bool(lost) + [f"有 {len(silent)} 条写好了没有审成"] * bool(silent)), done - len(silent), total)
    kept = len(facts.due_notes())
    return said(NOTES, LANDED, f"AI 注 {kept} 条", total, total) if kept else said(
        NOTES, DROPPED_ALL if written else REFUSED_TO, "AI 注审完一条也没有留下" if written else "写注的说明都不用注", total, total)


def _guide_standing(facts: NoteFacts, said: Any) -> dict[str, Any]:
    if not facts.wanted[INTRODUCTION]:
        return said(INTRODUCTION, NOT_ASKED, "没有选导读")
    if why := _held(facts, (INTRO, d.BOOK_ID), (AUDIT, GUIDE)):
        return said(INTRODUCTION, NO_ROOM, f"导读发不出去：{why}")
    if (state := _open(facts.of(INTRO))) is not None:
        return said(INTRODUCTION, state, "导读正在写")
    if not facts.of(INTRO) or GUIDE in facts.outdated:
        return said(INTRODUCTION, WAITING, "导读还没写")
    draft = facts.draft(GUIDE)
    if draft is None:
        return said(INTRODUCTION, FAILED, "导读没有写成")
    if not draft.content["paragraphs"]:
        return said(INTRODUCTION, REFUSED_TO, "写导读的说明不写", 1, 1)
    if (state := _open([o for o in facts.of(AUDIT) if GUIDE in o.unit_ids])) is not None:
        return said(INTRODUCTION, state, "导读写好了，正在审")
    if GUIDE in facts.unaudited():
        return said(INTRODUCTION, WAITING, "导读还没审")
    verdict = facts._verdict(GUIDE)
    if verdict is None:
        return said(INTRODUCTION, FAILED, "导读写好了，没有审成")
    return said(INTRODUCTION, DROPPED_ALL if verdict.content["verdict"] == DROP else LANDED,
                "导读审完整篇删去了" if verdict.content["verdict"] == DROP else "导读办好了", 1, 1)


def lacking(store: Any, facts: NoteFacts | None = None) -> list[dict[str, Any]]:
    """选了、还没有到手的附项。没选的、明说不写的、审完删去的都不在里面。"""
    if commission.late_choices(store) is None:
        return []
    return [x for x in standing(store, facts) if x["state"] in STILL_OUT]


def text_only(store: Any, facts: NoteFacts | None = None) -> Annotations:
    """先读的正文带的那两句话：没审过的注和导读一条也不放，只写明没在这一份里。办到哪一步天天在变，不写进成品。"""
    facts = facts or NoteFacts(store)
    said = _said(facts, [], None, NO_GUIDE_ASKED)
    return Annotations((), None, NOT_IN_THIS_ONE, {**said, **{k: NOT_IN_THIS_ONE for k, wanted in facts.wanted.items() if wanted}})


NOT_IN_THIS_ONE = "还没有办齐，不在这一份里"


def _landed(store: Any, facts: NoteFacts) -> Annotations:
    """完整的出过以后又在补办的：补回来的还没落，就照先前落好的那些，不退回到一条注也没有的正文。"""
    r_state.read(store)
    notes = [_note(r) for r in store.list_adopted_artifacts(artifact_kind="ai_note").values() if r.content["state"] == IN_USE]
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="guide_text")
    guide = _guide(rec) if rec is not None and rec.content["paragraphs"] else None
    why = NO_GUIDE_ASKED if rec is None else rec.content["why_not"]
    return Annotations(tuple(notes), guide, why, _said(facts, notes, guide, why))


def _note(rec: Any) -> Note:
    c = rec.content
    return Note(c["note_id"], c["segment_id"], c["quote"], c["text"], rec.version_id, c["by"])


def _guide(rec: Any) -> Guide:
    return Guide(tuple(rec.content["paragraphs"]), rec.version_id, rec.content["by"])


def annotations_of(store: Any, basis: dict[str, Any]) -> Annotations:
    """某一版网页的制作依据里钉着的那几条注和导读；照旧依据重做时用，不看现在采用哪一版。"""
    if "注" not in basis:
        return Annotations()
    rec = store.get_artifact_by_version_id(basis["导读"]) if basis["导读"] else None
    guide, notes = _guide(rec) if rec is not None and rec.content["paragraphs"] else None, tuple(
        _note(store.get_artifact_by_version_id(v)) for _, v in basis["注"])
    why = rec.content["why_not"] if rec is not None else NO_GUIDE_ASKED
    said = basis.get("注和导读的交代") or _said(NoteFacts(store), list(notes), guide, why)
    return Annotations(notes, guide, why, said)


SIMULATED = "这是样书，译文是模拟的，不是真译稿"


def _said(facts: NoteFacts, notes: list[Note], guide: Guide | None, why: str) -> dict[str, str]:
    """“关于这个中文版”里照实写的两句；样书另有一句，跟在封面那行提示后面，拷给别人也不会当成真译稿。"""
    simulated = not pricing.is_real(facts.store.get_book_meta()["selected_connector_name"])
    return {**({"样书": SIMULATED} if simulated else {}),
            "AI 注": _notes_said(facts, notes),
            "导读": "有，放在卷首，是 AI 写的，可以跳过" + ("；读者改定过" if guide.by == READER else "") if guide else f"没有。{why}"}


def _notes_said(facts: NoteFacts, notes: list[Note]) -> str:
    """AI 注有几条；一条没有的，照实写是哪一种没有，没办成和不用注分得开。"""
    if not facts.wanted["AI 注"]:
        return f"没有。{NO_GUIDE_ASKED}"
    lost = facts.topic_count - len(facts.got[WRITE])
    tail = f"；另有 {lost} 处打算注的没有写成" if lost else ""
    if notes:
        mine = sum(n.by == READER for n in notes)
        return f"{len(notes)} 条，都标明是 AI 注，书末列在一起" + (f"；其中 {mine} 条由读者改定" if mine else "") + tail
    if row := facts.blocked.get((PLAN, d.BOOK_ID)):
        why = f"决定哪些地方要注的那一步没有办：{BLOCKED_WORDS[row['kind'] == MONEY]}"
    elif not facts.of(PLAN) and not facts.of(WINDOW):
        why = "通读以后没有提出要注的地方"
    elif facts.plan is None:
        why = "决定哪些地方要注的那一步没有办成"
    elif not facts.topic_count:
        why = "通读提出的地方，统看以后认为都不用注"
    elif facts.due_notes():
        why = "写好的后来都撤去了"
    elif any(rec.content["text"] for rec in facts.got[WRITE].values()):
        why = "写好的复审以后一条也没有留下"
    else:
        why = "打算注的地方，一条也没有写出来"
    return f"没有。{why}{tail}"


__all__ = ["Annotations", "Guide", "Note", "NoteFacts", "NotAnnotated", "annotations", "annotations_of", "delivered", "lacking", "standing",
           "text_only", "to_redo"]
