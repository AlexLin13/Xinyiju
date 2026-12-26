"""翻译怎样分批、收从属的段、取前后文。

纯函数，只吃 `read_snapshot` 交出的底本和配置，不碰书库。只看身份、页、注号、归属，不看文字意思，也不比长度。
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable

from .config import FoundationConfig
from .models import NOTE_MARKER_RE

BODY_BATCH = "正文批"
SINGLE = "单独派"
_MAIN_ROLES = ("正文", "标题")
_FOLLOWER_ROLES = ("原注", "表", "图")


class BatchPlanError(RuntimeError):
    """底本分不了批，或者分完核对不过；文字里点名是哪一段。"""


@dataclass(frozen=True)
class Rider:
    """搭正文批一起送的一条图说。前后文就是它自己单派时该给的那几段；只是同送，不改归属，也不改次序。"""

    segment_id: str
    prev_context_ids: tuple[str, ...]
    next_context_ids: tuple[str, ...]


@dataclass(frozen=True)
class Batch:
    lead_id: str                       # 领头段号，单号跟着它
    kind: str                          # "正文批" 或 "单独派"
    segment_ids: tuple[str, ...]       # 这张单要译的段，照全书次序
    prev_context_ids: tuple[str, ...]  # 前文，照全书次序，可能为空
    next_context_ids: tuple[str, ...]  # 后文，照全书次序，可能为空
    riders: tuple[Rider, ...] = ()     # 搭这一批送的图说，照全书次序


def _has_text(segment: dict[str, Any]) -> bool:
    return bool(segment["text"].strip())


class _Draft:
    """核过的底本，按段号和页的位置查。"""

    def __init__(self, snapshot: dict[str, Any]) -> None:
        self.pages: list[str] = [p["page_id"] for p in snapshot["pages"]]
        self.page_at = {p: i for i, p in enumerate(self.pages)}
        if len(self.page_at) != len(self.pages):
            raise BatchPlanError(f"应办页单里页号重了：{_repeated(self.pages)}")
        unknown = [p for p in snapshot["pending_pages"] if p not in self.page_at]
        if unknown:
            raise BatchPlanError(f"挂账的页不在应办页单里：{unknown}")
        self.pending = {self.page_at[p] for p in snapshot["pending_pages"]}

        self.segments: list[dict[str, Any]] = snapshot["segments"]
        self.order: list[str] = [s["segment_id"] for s in self.segments]
        self.at = {sid: i for i, sid in enumerate(self.order)}
        if len(self.at) != len(self.order):
            raise BatchPlanError(f"底本里段号重了：{_repeated(self.order)}")
        for s in self.segments:
            self._check_segment(s)

        self.followers: dict[str, list[str]] = {sid: [] for sid in self.order}
        for s in self.segments:
            for n in NOTE_MARKER_RE.findall(s["text"]):
                if n in self.at:  # 不在底本里的是没配上的印刷注号
                    self._follow(s["segment_id"], n)
            for target in s["belongs_to"]:
                self._follow(target, s["segment_id"])

    def _check_segment(self, s: dict[str, Any]) -> None:
        sid = s["segment_id"]
        if s["role"] not in _MAIN_ROLES + _FOLLOWER_ROLES:
            raise BatchPlanError(f"段 {sid} 的身份不认得：{s['role']!r}")
        if not s["pages"]:
            raise BatchPlanError(f"段 {sid} 没有写来自哪一页")
        unknown = [p for p in s["pages"] if p not in self.page_at]
        if unknown:
            raise BatchPlanError(f"段 {sid} 的页不在应办页单里：{unknown}")
        places = [self.page_at[p] for p in s["pages"]]
        if places != sorted(set(places)):
            raise BatchPlanError(f"段 {sid} 的页没有照应办页单排：{s['pages']}")
        if self.pending.issuperset(places):
            raise BatchPlanError(f"段 {sid} 所在的页记着挂账，不该有段：{s['pages']}")
        lost = [x for x in s["belongs_to"] if x not in self.at]
        if lost:
            raise BatchPlanError(f"段 {sid} 的归属指着不在底本里的段：{lost}")

    def _follow(self, user: str, follower: str) -> None:
        """派 user 时带上 follower。只有有文字的原注、表、图才跟着走。"""
        s = self.segment(follower)
        if s["role"] in _FOLLOWER_ROLES and _has_text(s):
            self.followers[user].append(follower)

    def segment(self, segment_id: str) -> dict[str, Any]:
        return self.segments[self.at[segment_id]]

    def start(self, segment_id: str) -> int:
        """起头页在应办页单里的位置。"""
        return self.page_at[self.segment(segment_id)["pages"][0]]

    def end(self, segment_id: str) -> int:
        return self.page_at[self.segment(segment_id)["pages"][-1]]

    def in_order(self, segment_ids: Iterable[str]) -> tuple[str, ...]:
        return tuple(sorted(segment_ids, key=self.at.__getitem__))

    def window(self, first: int, batch_size: int) -> range:
        """从 first 起的一批页，遇到挂账页就在它前面断开。"""
        stop = min(first + batch_size, len(self.pages))
        return range(first, min((q for q in self.pending if first < q < stop), default=stop))

    def pending_between(self, a: str, b: str) -> bool:
        """两段之间隔没隔着挂账页。"""
        return any(self.end(a) < q < self.start(b) or self.end(b) < q < self.start(a) for q in self.pending)

    def context(self, first: str, last: str, own: Iterable[str], count: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """first 往前、last 往后各取 count 段批外的正文。"""
        own = set(own)

        def nearest(boundary: str, outward: Iterable[str]) -> tuple[str, ...]:
            found: list[str] = []
            for sid in outward:
                if len(found) == count:
                    break
                s = self.segment(sid)
                if s["role"] != "正文" or not _has_text(s) or sid in own:
                    continue
                if self.pending_between(sid, boundary):
                    break
                found.append(sid)
            return self.in_order(found)

        before = nearest(first, reversed(self.order[:self.at[first]]))
        after = nearest(last, self.order[self.at[last] + 1:])
        return before, after


def plan_batches(snapshot: dict[str, Any], config: FoundationConfig, *, leave_out: Iterable[str] = (),
                 breaks: Iterable[str] = (), ride: bool = False, fits: Callable[[Batch], bool] = lambda _: True) -> list[Batch]:
    """全书的初译分成几张单：先正文批，后单独派的，各照全书次序。

    leave_out：翻译时不译的段，像定名时已经译好的题名、读者定了不译的部分。它们仍可当别的段的前后文。
    breaks：从这些段起要另起一批，一批不跨章。哪些段起章见 e_state.chapter_starts；小标题不断批。
    ride：没有正文可跟的图说，搭同一章、盖着它起头那一页的正文批一起送。章界没有依据的书给 False，照旧单派。
    fits：这张单装不装得下。装不下的先退掉搭车的图说，再把几段正文拆开，直到一段正文带着它的从属；还装不下的照样交出，由发前的闸拦。
    """
    draft = _Draft(snapshot)
    aside = frozenset(leave_out)
    if unknown := sorted(aside - set(draft.order)):
        raise BatchPlanError(f"说了不译的段不在底本里：{unknown}")
    taken: set[str] = set(aside)

    def collect(members: list[str], taken: set[str] = taken) -> list[str]:
        """收从属的：收进来的接着查，已经归了别的单的不再收。"""
        taken.update(members)
        queue = list(members)
        for user in queue:
            for follower in draft.followers[user]:
                if follower not in taken:
                    taken.add(follower)
                    queue.append(follower)
        return queue

    def batch(kind: str, main: list[str], members: list[str]) -> Batch:
        before, after = draft.context(main[0], main[-1], members, config.context_segments)
        return Batch(main[0], kind, draft.in_order(members), before, after)

    # 先把正文和标题全分好，再照批的先后收从属的
    waiting = [s["segment_id"] for s in draft.segments
               if s["role"] in _MAIN_ROLES and _has_text(s) and s["segment_id"] not in aside]
    mains: list[list[str]] = []
    fences = sorted(draft.at[sid] for sid in breaks)
    while waiting:
        window = draft.window(draft.start(waiting[0]), config.batch_size)
        fence = next((f for f in fences if f > draft.at[waiting[0]]), len(draft.order))
        mains.append([sid for sid in waiting if draft.start(sid) in window and draft.at[sid] < fence])
        waiting = [sid for sid in waiting if draft.start(sid) not in window or draft.at[sid] >= fence]

    def pieces(main: list[str]) -> list[list[str]]:
        """一批装不下就照次序拆成几批，每批至少一段正文带着它的从属。"""
        def ok(some: list[str]) -> bool:
            return len(some) == 1 or fits(batch(BODY_BATCH, some, collect(some, set(taken))))

        if ok(main):
            return [main]
        out: list[list[str]] = [[]]
        for sid in main:
            if out[-1] and not ok([*out[-1], sid]):
                out.append([])
            out[-1].append(sid)
        return out

    batches = [batch(BODY_BATCH, main, collect(main)) for whole in mains for main in pieces(whole)]

    left = [s["segment_id"] for s in draft.segments if _has_text(s) and s["segment_id"] not in taken]
    if ride:
        rides = _Rides(draft, batches, fences, config)
        for sid in left:
            if draft.segment(sid)["role"] == "图" and sid not in taken:
                group = collect([sid], set(taken))
                if rides.take(sid, group, batch, fits):
                    taken.update(group)
        batches = rides.batches
    for sid in left:
        if sid not in taken:
            batches.append(batch(SINGLE, [sid], collect([sid])))

    check_batches(snapshot, batches, aside)
    return batches


class _Rides:
    """没有正文可跟的图说搭哪一批送。只看页、章界和挂账，不猜它说的是哪一段。"""

    def __init__(self, draft: _Draft, batches: list[Batch], fences: list[int], config: FoundationConfig) -> None:
        self.draft, self.batches, self.fences, self.config = draft, batches, fences, config
        self.pages = [self._covered(b) for b in batches]
        self.home = {sid: i for i, b in enumerate(batches) for sid in b.segment_ids}

    def _covered(self, b: Batch) -> set[int]:
        """这一批盖着哪几页：分批时的那几页，加上它的正文一直印到的那几页。"""
        mains = [sid for sid in b.segment_ids if self.draft.segment(sid)["role"] in _MAIN_ROLES]
        return {*self.draft.window(self.draft.start(b.lead_id), self.config.batch_size),
                *(q for sid in mains for q in range(self.draft.start(sid), self.draft.end(sid) + 1))}

    def _chapter(self, segment_id: str) -> int:
        return bisect_right(self.fences, self.draft.at[segment_id])

    def _may(self, i: int, sid: str) -> bool:
        lead, page = self.batches[i].lead_id, self.draft.start(sid)
        between = range(min(page, self.draft.start(lead)), max(page, self.draft.start(lead)) + 1)
        return page in self.pages[i] and self._chapter(lead) == self._chapter(sid) and self.draft.pending.isdisjoint(between)

    def take(self, sid: str, group: list[str], batch: Callable[..., Batch], fits: Callable[[Batch], bool]) -> bool:
        """搭得上就换掉那一批，交回真。几批都盖着这一页的，先挑含前一段正文的，再照书序；装不下的不搭。"""
        alone = batch(SINGLE, [sid], group)
        nearest = next((self.home.get(x) for x in reversed(self.draft.order[:self.draft.at[sid]])
                        if self.draft.segment(x)["role"] == "正文" and _has_text(self.draft.segment(x))), None)
        for i in sorted((i for i in range(len(self.batches)) if self._may(i, sid)), key=lambda i: (i != nearest, i)):
            old = self.batches[i]
            riders = sorted([*old.riders, Rider(sid, alone.prev_context_ids, alone.next_context_ids)], key=lambda r: self.draft.at[r.segment_id])
            new = replace(old, segment_ids=self.draft.in_order([*old.segment_ids, *group]), riders=tuple(riders))
            if fits(new):
                self.batches[i] = new
                return True
        return False


def check_batches(snapshot: dict[str, Any], batches: list[Batch], aside: frozenset[str] = frozenset()) -> None:
    """发单以前核一遍，不对就报出是哪一段。只对着底本数，不用分批时的中间结果。"""
    texted = {s["segment_id"]: _has_text(s) for s in snapshot["segments"]}
    times = Counter(sid for b in batches for sid in b.segment_ids)
    for sid in times:
        if sid not in texted:
            raise BatchPlanError(f"段 {sid} 不在底本里，却派进了单")
    for sid, has_text in texted.items():
        if sid in aside:
            if times[sid]:
                raise BatchPlanError(f"段 {sid} 说了不在这一关译，却派进了单")
        elif has_text and times[sid] != 1:
            raise BatchPlanError(f"段 {sid} 应正好在一张单里，实为 {times[sid]} 次")
        if not has_text and times[sid]:
            raise BatchPlanError(f"段 {sid} 没有文字，不该派")
    for b in batches:
        if b.lead_id not in b.segment_ids:
            raise BatchPlanError(f"领头段 {b.lead_id} 不在自己那张单里")
        if lost := [r.segment_id for r in b.riders if r.segment_id not in b.segment_ids]:
            raise BatchPlanError(f"{b.lead_id} 领头的单，说搭了图说 {lost}，单里却没有")
        around = b.prev_context_ids + b.next_context_ids
        for sid in around:
            if sid in b.segment_ids:
                raise BatchPlanError(f"段 {sid} 在 {b.lead_id} 领头的单里，又当了它的前后文")
        if len(set(around)) != len(around):
            raise BatchPlanError(f"{b.lead_id} 领头的单，前后文里段重了：{_repeated(around)}")


# --- 合送：复看几组疑问一张 ---


def pair_up(keys: list[str], alike: Callable[[str], Any], fits: Callable[[list[str]], bool] = lambda _: True) -> list[list[str]]:
    """复看的几组疑问怎样合成单：照次序，挨着的两组合一张，alike 交回的（第几章、看得到哪里）要一样；
    装不下的照旧各一张。眼下最多两组。"""
    out: list[list[str]] = []
    for key in keys:
        if out and len(out[-1]) == 1 and alike(out[-1][0]) == alike(key) and fits([out[-1][0], key]):
            out[-1].append(key)
        else:
            out.append([key])
    return out


def count_sheets(snapshot: dict[str, Any], config: FoundationConfig, *, leave_out: Iterable[str] = (), breaks: Iterable[str] = (),
                 ride: bool = False) -> dict[str, int]:
    """翻译、校对各几件，复看至多几件（每一批都有疑问时）。报价、进度和真办用同一套分法，不另猜一份。"""
    breaks = tuple(breaks)
    batches = plan_batches(snapshot, config, leave_out=leave_out, breaks=breaks, ride=ride)
    at = {s["segment_id"]: i for i, s in enumerate(snapshot["segments"])}
    fences = sorted(at[sid] for sid in breaks)
    pairs = pair_up([b.lead_id for b in batches], lambda sid: bisect_right(fences, at[sid])) if ride else batches
    return {"翻译": len(batches), "译文校对": len(batches), "译文复看": len(pairs)}


def reading_order(snapshot: dict[str, Any]) -> list[str]:
    """照成品读下来的次序：每段后面跟着它的原注；没有归属的原注留在原处。"""
    draft = _Draft(snapshot)
    owned = {n for followers in draft.followers.values() for n in followers if draft.segment(n)["role"] == "原注"}
    out: dict[str, None] = {}

    def put(sid: str) -> None:
        if sid in out:
            return
        out[sid] = None
        for n in draft.followers[sid]:
            if n in owned:
                put(n)

    for sid in draft.order:
        if sid not in owned:
            put(sid)
    for sid in draft.order:  # 只在互相指着的注里才会漏下
        put(sid)
    return list(out)


def plan_reading(chapters: list[list[str]], sizes: dict[str, int], limit: int, *, glued: Iterable[str] = (),
                 fits: Callable[[list[str]], bool] = lambda part: True) -> list[list[str]]:
    """通读分几份：照次序把整章装进一份，装不下再起一份；单独一章就超过的，照完整的段拆开，每段只归一份。

    sizes：段 → 几个字；limit 是一份至多多少字。fits：这几段真发出去型号装不装得下，字数没超也要过它。
    glued：跟着前一段走、不从它前面断开的段（原注跟着它所注的那一段）。只剩一段还装不下的照样自成一份，由调用的人处置。
    """
    glued = set(glued)

    def whole(part: list[str]) -> bool:
        return sum(sizes[sid] for sid in part) <= limit and fits(part)

    def cut(groups: list[list[str]]) -> list[list[str]]:
        """照字数匀开；匀出来的哪一份还不行，那一份再匀。"""
        part = [sid for group in groups for sid in group]
        if len(groups) == 1 or whole(part):
            return [part]
        weights = [sum(sizes[sid] for sid in group) for group in groups]
        total, count = max(sum(weights), 1), max(2, math.ceil(sum(weights) / limit))
        pieces: dict[int, list[list[str]]] = {}
        before = 0
        for group, weight in zip(groups, weights):  # 段的正中落在哪一份里就归哪一份
            pieces.setdefault(int((before + weight / 2) * count / total), []).append(group)
            before += weight
        if len(pieces) == 1:
            pieces = {0: groups[:1], 1: groups[1:]}
        return [x for _, piece in sorted(pieces.items()) for x in cut(piece)]

    parts: list[list[str]] = []
    room = False  # 最后一份后面还能不能接着装
    for chapter in filter(None, chapters):
        if room and whole([*parts[-1], *chapter]):
            parts[-1] += chapter
            continue
        room = whole(chapter)
        groups: list[list[str]] = []
        for sid in chapter:
            groups[-1].append(sid) if sid in glued and groups else groups.append([sid])
        parts += [list(chapter)] if room else cut(groups)
    return parts


def beside(part: list[str], order: list[str], glued: Iterable[str]) -> tuple[list[str], list[str]]:
    """一份通读前后紧挨着的那一段，连同它的原注：只给看接不接得上，不归这一份提问题。"""
    glued, at = set(glued), {sid: i for i, sid in enumerate(order)}
    first, last = at[part[0]], at[part[-1]] + 1
    begin, end = first - 1, last + 1
    while begin > 0 and order[begin] in glued:
        begin -= 1
    while end < len(order) and order[end] in glued:
        end += 1
    return order[max(begin, 0):first], order[last:end]


def context_for_segment(
    snapshot: dict[str, Any], segment_id: str, config: FoundationConfig
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """整段重译那张单的前后文：以这一段自己为界。"""
    draft = _Draft(snapshot)
    if segment_id not in draft.at:
        raise BatchPlanError(f"段 {segment_id} 不在底本里")
    if not _has_text(draft.segment(segment_id)):
        raise BatchPlanError(f"段 {segment_id} 没有文字，不派翻译")
    return draft.context(segment_id, segment_id, (segment_id,), config.context_segments)


def segments_without_text(snapshot: dict[str, Any]) -> list[str]:
    """没有文字、不派翻译的段，照全书次序。"""
    return [s["segment_id"] for s in snapshot["segments"] if not _has_text(s)]


def _repeated(ids: Iterable[str]) -> list[str]:
    return [x for x, n in Counter(ids).items() if n > 1]
