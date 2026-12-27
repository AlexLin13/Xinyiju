"""读页分几趟办：哪几页归这一趟、单号和轮号怎样编、疑问从哪一步来。

试读和正式读页走的是同一条路，只是各管各的页。前一趟办过的页不再派，后一趟把新抄的接到原来的段上。
没有分过趟的书（开办一路办到底的那种），就是整本一趟，单号、轮号和从前一样。

- 每一趟存一份 read_phase：责任页、为什么挑它、这一趟要对校哪几页、办完时钉下的底本。
- 责任页前后各一页只看不抄，接缝和页底才判断得了；看过不算办过，也不记进页面情况。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import d_draft as d

WHOLE, TRIAL, FORMAL, REREAD = "整本一趟", "试读", "正式读页", "重读"

# 一轮疑问是哪一步提出来的。LEFT 是补查落笔以后才冒出来、这一趟不再复看的
SEWN, CHECKED, RECHECKED, LEFT, SURVEYED = 1, 2, 3, 4, 5
_STEPS = {WHOLE: (SEWN, CHECKED, RECHECKED), TRIAL: (SEWN, CHECKED, RECHECKED),
          FORMAL: (SEWN, SURVEYED, CHECKED, RECHECKED), REREAD: (SEWN, CHECKED, RECHECKED)}

# 轮号＝100×（第几趟－1）＋步号；11 至 16 归翻译。识书、试译、定名不分趟
R_SEAM, R_COPY, R_SURVEY, R_SCOUT, R_TRY, R_NAMING = 1, 2, 21, 31, 36, 41
R_LOOK = 24  # 对校的头一步和骑缝同一轮办；看进度时另列一行，用这个号，单子上不写它
_R_CHECK = {CHECKED: 5, RECHECKED: 8}
_R_REVIEW = {SEWN: (3, 4), CHECKED: (6, 7), RECHECKED: (9, 10), SURVEYED: (22, 23)}


@dataclass(frozen=True)
class Phase:
    number: int
    kind: str
    pages: tuple[str, ...]                 # 责任页，照原书次序
    proof_pages: tuple[str, ...] | None    # 这一趟要对校的页；缝好以后才定得下来
    spare: tuple[str, ...]                 # 试读碰上空白页时，照这个次序补挑
    result_version_id: int | None          # 办完时钉下的那一版底本

    # --- 轮次 ---

    @property
    def cycles(self) -> tuple[int, ...]:
        return tuple(self.cycle(step) for step in _STEPS[self.kind])

    def cycle(self, step: int) -> int:
        return 10 * (self.number - 1) + step

    def round_no(self, step: int) -> int:
        return 100 * (self.number - 1) + step

    def review_round(self, cycle: int, second: bool) -> int:
        return self.round_no(_R_REVIEW[step_of(cycle)][second])

    def check_round(self, cycle: int) -> int:
        return self.round_no(_R_CHECK[step_of(cycle)])

    # --- 单号：试读成功的照录单沿用，重读另起；试读失败的正式补办由派工入口另起 ---

    def seam_order(self, boundary_id: str) -> str:
        return f"seam_{boundary_id}"

    def copy_order(self, page_id: str) -> str:
        return f"tr{self.number if self.kind == REREAD else ''}_{page_id}"

    @property
    def survey_order(self) -> str:
        return f"ov{self.number}_book"


def step_of(cycle: int) -> int:
    return (cycle - 1) % 10 + 1


def phase_number(cycle: int) -> int:
    return (cycle - 1) // 10 + 1


def check_order(cycle: int, page_id: str) -> str:
    """对校、补查的单号；头一趟和从前一样，后面几趟带趟号。"""
    number = phase_number(cycle)
    return f"{'pf' if step_of(cycle) == CHECKED else 'rc'}{'' if number == 1 else number}_{page_id}"


def next_cycle(cycle: int, kind: str) -> int:
    """落笔时新冒出来的疑问归下一轮；补查以后没有下一轮，记成留下的。"""
    steps = _STEPS[kind]
    at = steps.index(step_of(cycle))
    return cycle - step_of(cycle) + (steps[at + 1] if at + 1 < len(steps) else LEFT)


# --- 存、取 ---


def phases(store: Any) -> list[Phase]:
    """这本书开过的各趟；没有分趟的书交回一趟整本的。"""
    found = [Phase(c["number"], c["kind"], tuple(c["pages"]),
                   None if c["proof_pages"] is None else tuple(c["proof_pages"]), tuple(c["spare"]), c["result_version_id"])
             for c in d.adopted(store, "read_phase").values()]
    if found:
        return sorted(found, key=lambda p: p.number)
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="draft_snapshot")
    return [Phase(1, WHOLE, tuple(d.page_ids(store)), None, (), None if rec is None else rec.version_id)]


def current(store: Any) -> Phase:
    return phases(store)[-1]


def open_phase(w: d.Writer, kind: str, pages: list[str], why: dict[str, list[str]] | None = None,
               notes: list[str] | None = None, spare: list[str] | None = None) -> int:
    """在调用者的事务里开新的一趟，交回趟号。上一趟要已经办完。"""
    staged = d.adopted(w.store, "read_phase")
    if any(c["result_version_id"] is None for c in staged.values()):
        raise d.DraftCheckError("上一趟读页还没有办完，不能另开一趟")
    order = d.page_ids(w.store)
    if not pages or len(set(pages)) != len(pages) or not set(pages) <= set(order):
        raise d.DraftCheckError(f"这一趟的责任页不对：{pages}")
    number = len(staged) + 1
    w.save("read_phase", str(number), {
        "number": number, "kind": kind, "pages": sorted(pages, key=order.index), "spare": spare or [], "why": why or {},
        "notes": notes or [], "proof_pages": None, "result_version_id": None}, "open_phase")
    return number


def update_phase(w: d.Writer, phase: Phase, **changes: Any) -> None:
    """整本一趟的没有这份记录，不用记。"""
    if phase.kind != WHOLE:
        w.save("read_phase", str(phase.number), {**d.adopted(w.store, "read_phase")[str(phase.number)], **changes}, "phase")


def neighbours(order: list[str], pages: Any) -> list[str]:
    """责任页前后各一页里不归这一趟办的：只看，不抄。"""
    mine = set(pages)
    near = {order[i + k] for i, p in enumerate(order) if p in mine for k in (-1, 1) if 0 <= i + k < len(order)}
    return [p for p in order if p in near - mine]
