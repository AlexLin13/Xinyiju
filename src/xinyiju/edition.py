"""现在这一版书：该用哪一版底本、各段哪一版译文、书名是什么、有哪几条注、导读是什么。

网页、进度、缺项和确认码都从这一处取，不各自再算。只读书库；正文还没定稿就抛 e_state.NotSettled。

一版书有两种范围：
- 完整：连同选了的 AI 注、导读，都有了交代（留、删、明说不写、没有办成，照实写在书末）。
- 正文：正文已经定稿，附项还没办齐。注和导读一条也不放，写明没在这一份里。先读、断网、拒发、停着的时候都凭它。
记录对不上、程序丢了件，两种都不给：不许拿“先读”去蒙混没核过的完整版。

正文定稿的那一刻另存一份 readable（settle）：用的哪一版底本、各段译文、当时的委托、四类挂账、选了哪些附项。
它是凭据，不是第二套进度：现在能不能读仍旧现算。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import commission, e_state, n_state, r_state
from . import d_draft as d
from .d_deliver import read_snapshot
from .e_store import TEXT_ONLY, WHOLE

READABLE = "readable"


@dataclass(frozen=True)
class Edition:
    snapshot: dict[str, Any]
    states: dict[str, e_state.SegmentState]
    title: str
    aside: frozenset[str]        # 照委托不译、收在书末的段
    protected: dict[str, str]    # 读者改定的东西 → 怎么来的
    edits: r_state.Edits         # 读者改过些什么
    annotations: n_state.Annotations = n_state.Annotations()
    scope: str = WHOLE
    lacking: tuple[dict[str, Any], ...] = ()  # 选了还没到手的附项，见 n_state.lacking

    @property
    def notes(self) -> tuple[n_state.Note, ...]:
        return self.annotations.notes

    @property
    def guide(self) -> n_state.Guide | None:
        return self.annotations.guide

    @property
    def missing(self) -> dict[str, list[dict[str, Any]]]:
        """四种没办成的。附项没到手的另在 lacking 里，不混进来。"""
        return e_state.missing_items(None, self.snapshot, self.states)


def current(store: Any, scope: str | None = None, *, snapshot: dict[str, Any] | None = None) -> Edition:
    """scope 空着：附项都有了交代就交回完整的，不然交回正文；写明要完整的，没办齐就抛 n_state.NotAnnotated。

    snapshot 是调用的人刚核过的、封存的那一版底本；不给就自己取。读者改过原文的，交回的是改过的底本。
    """
    if snapshot is None:
        snapshot = read_snapshot(store, e_state.sealed_version(store))
    now = r_state.replay(store, snapshot, e_state.segment_states(store, snapshot))
    # 办理页、改书页每次都走这里：附项的事实一次读齐，缺什么、用哪几条、先读的那两句话都从这一份说
    facts = None if commission.late_choices(store) is None else n_state.NoteFacts(store, snapshot=snapshot)
    lacking = tuple(n_state.lacking(store, facts))
    if scope != TEXT_ONLY:
        try:
            scope, noted = WHOLE, n_state.annotations(store, facts)
        except n_state.NotAnnotated:
            if scope == WHOLE:
                raise
            scope = TEXT_ONLY
    if scope == TEXT_ONLY:
        noted = n_state.text_only(store, facts)
    return Edition(now.snapshot, now.states, commission.book_title(store), now.aside, now.protected, now.edits, noted, scope, lacking)


def reading_words(store: Any) -> str:
    """附项没办齐时说给读者听的一句：正文可读，那两样各办到哪里，这一份里没有它们。办齐了的交回空。"""
    asked = [x for x in (n_state.standing(store) if commission.late_choices(store) else []) if x["state"] != n_state.NOT_ASKED]
    if not any(x["state"] in n_state.STILL_OUT for x in asked):
        return ""
    return f"正文可读。{'，'.join(x['words'] for x in asked)}。此份不含{'这两项' if len(asked) == 2 else '这一项'}。"


# --- 正文定稿的凭据 ---


def _pinned(store: Any, now: Edition) -> dict[str, Any]:
    return {
        "snapshot_version_id": now.snapshot["snapshot_version_id"], "commission_version_id": commission.adopted_version(store, "commission"),
        "name_table_version_id": commission.adopted_version(store, "name_table"), "title": now.title, "aside": sorted(now.aside),
        "states": {sid: {"state": s.state, "translation_version_id": s.translation_version_id, "reasons": list(s.reasons)}
                   for sid, s in now.states.items()},
        "missing": now.missing, "asked": commission.late_choices(store)}


def pinned(store: Any) -> dict[str, Any] | None:
    """最近一次定稿的凭据；还没有定过、照老办法办的书没有。"""
    return d.adopted(store, READABLE).get(d.BOOK_ID)


def settled_now(store: Any, now: Edition) -> bool:
    """现在这份正文是不是记下的那一份。委托后来只加了上限、换了服务的不算不同，所以委托的版号不比。"""
    had, want = pinned(store), _pinned(store, now)
    return had is not None and all(had[k] == want[k] for k in want if k != "commission_version_id")


def settle(store: Any, now: Edition) -> bool:
    """在一个事务里记下定稿的这一份；和上次记的一样就不添版。交回这一次记没记。"""
    if settled_now(store, now):
        return False
    with d.writing(store) as w:
        w.save(READABLE, d.BOOK_ID, _pinned(store, now), "text_settled")
    return True


def check_readable(content: dict[str, Any]) -> None:
    """登记处用的校验。"""
    if not all(isinstance(content[k], kind) for k, kind in (("snapshot_version_id", int), ("title", str), ("aside", list), ("states", dict),
                                                            ("missing", dict), ("asked", (dict, type(None))))):
        raise ValueError("readable 的底本、书名、各段状态、挂账或附项写得不对")
    if any(set(s) != {"state", "translation_version_id", "reasons"} for s in content["states"].values()):
        raise ValueError("readable 的各段状态要写明办到哪一步、用哪一版译文、为什么")
    if set(content["missing"]) != {"没抄出来", "没对校", "没译成", "没校完"}:
        raise ValueError("readable 要四类挂账都写明，没有的空着")
