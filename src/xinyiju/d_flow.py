"""读页的主入口：给一份 PDF，用派工一路办到一份原文底本。

拆页出图 → 开骑缝、逐页先看原页 → 照录 → 缝书装底本 → 疑问复看、落笔 → 逐页对着底本核 → 复看、落笔 →
受影响的页补查一次 → 复看、落笔 → 交底本。下一轮派什么每次从存下的事实算，强行关掉再开走同一条路。

对校的头一步只看原图，不用底本，所以和开骑缝同一轮就看；第二步等底本装好，仍是那一张单子，用的就是那一次的观察。
到时候该给看的和当时不一样了（后一页抄出来是空白，要接着往后看）的，那几页从头一步重办，不拿旧观察充数。

分趟办的（见 d_phase）：试读只办挑出来的几页，办完钉一份试读的底本；正式读页接着办其余的页，
缝好以后先通书、再对校。试读对校过的页，只有页上的内容或者后一页的有无变了，才再对校一次。
再对校的页，头一步独立看图要是和上次一字不差，就沿用上次的观察；对着现在的底本查，永远重办。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import d_doubts as doubts_mod
from . import d_draft as d
from . import casebook, d_phase
from .d_apply import apply_cycle
from .d_deliver import deliver, deliver_trial, read_snapshot
from .d_page import PageDriver
from .d_sew import sew
from .dispatch import ReuseMismatch
from .front_desk import refresh_profile
from .page_images import build_page_images
from .registry import WorkUnit
from .resume import BookRunner
from .storage import TERMINAL_ORDER_STATUSES

ORIGINAL_ID = "orig_pdf"
SURVEY_COST_MICROS = 100_000


class ReadDriver(PageDriver):
    """在开骑缝、照录之后接着办第 5 至 10 步。"""

    def plan(self) -> list[tuple[str, str]]:
        actions = super().plan()
        if looks := self._looks_due():  # 和骑缝同一轮；上次开到一半断了的，也先补齐再派照录
            return [*(a for a in actions if a[0] == "seam_observe"), *looks]
        if actions:
            return actions
        if any(self._order_status(self.copy_order(p)) not in TERMINAL_ORDER_STATUSES for p in self.phase.pages):
            return []
        self._record_page_progress()
        if self._replace_blanks():
            return self.plan()
        return self.plan_draft()

    def _looks_due(self) -> list[tuple[str, str]]:
        """这一趟新抄的页里，还没派“先看原页”的。照录已经派过的不补：等对校那一轮连着第二步一起办。前几趟对校过的也不先看，变没变要等缝好才知道。"""
        cycle = self.phase.cycle(d_phase.CHECKED)
        done = [past.cycle(d_phase.CHECKED) for past in d_phase.phases(self.store)[:-1]]
        return [("look", p) for p in self.phase.pages
                if self._order_status(self.copy_order(p)) is None and self._order_status(d_phase.check_order(cycle, p)) is None
                and not any(self._order_status(d_phase.check_order(c, p)) == "completed" for c in done)]

    def _dispatch_look(self, page_id: str) -> None:
        cycle, images = self.phase.cycle(d_phase.CHECKED), {p["page_id"]: str(p["page_image_original_id"]) for p in self.manifest()["pages"]}
        pair = d.pair_of(list(images), page_id)
        shown = [images[p] for p in pair]
        self.dispatcher.create_work_order(
            order_id=d_phase.check_order(cycle, page_id), round_no=self.phase.round_no(d_phase.R_SEAM), later_round=self.phase.check_round(cycle),
            process_name="proofread", units=[WorkUnit(page_id)], max_cost_micros=100_000,
            step_materials={"step1": {"page_images": shown, "is_last_page": len(pair) == 1}}, **d.basis(shown))

    def _replace_blanks(self) -> bool:
        """试读抄出来是空白的不占名额，从备挑的页里补上；没有可补的就这样。"""
        phase = self.phase
        if phase.kind != d_phase.TRIAL or phase.result_version_id is not None:
            return False
        blank = [p for p, rec in d.transcripts(self.store).items() if p in phase.pages and rec.content["blank"]]
        used = d.adopted(self.store, "read_phase")[str(phase.number)]
        short = len(blank) - sum(words == ["补空白页"] for words in used["why"].values())
        more = list(phase.spare[:max(short, 0)])
        if not more:
            if short > 0:
                note = f"照录时发现空白，准许范围内没有备选页可补，试读少了 {short} 页"
                if note not in used["notes"]:
                    with d.writing(self.store) as w:
                        d_phase.update_phase(w, phase, notes=[*used["notes"], note])
            return False
        order = d.page_ids(self.store)
        with d.writing(self.store) as w:
            d_phase.update_phase(w, phase, pages=sorted([*phase.pages, *more], key=order.index),
                                 spare=list(phase.spare[len(more):]), why={**used["why"], **{p: ["补空白页"] for p in more}})
        self._refresh()
        return True

    def plan_draft(self) -> list[tuple[str, str]]:
        """照录全有了交代以后的下一轮：缝书、归并、落笔、交底本就地办掉，要派的单子交回。"""
        if self.phase.result_version_id is not None:
            return []
        sew(self.store, fault_hook=self.fault_hook)
        doubts_mod.ask_again_about_open_seams(self.store)
        for cycle in self.phase.cycles:
            step = d_phase.step_of(cycle)
            if step == d_phase.SURVEYED:
                status = self._order_status(self.phase.survey_order)
                if status is None:
                    return [("overview", d.BOOK_ID)]
                if status not in TERMINAL_ORDER_STATUSES:
                    return []
            elif step != d_phase.SEWN:
                missing, done = self._page_round(cycle)
                if not done:
                    return missing
            doubts_mod.merge(self.store, self.dispatcher, cycle)
            actions, done = doubts_mod.review_actions(self.store, self.dispatcher, cycle)
            if not done:
                return actions
            apply_cycle(self.store, self.dispatcher, cycle, fault_hook=self.fault_hook)
            self._record_handling()
        if self.phase.kind == d_phase.TRIAL:
            deliver_trial(self.store, self.config, self.phase)
        else:
            deliver(self.store, self.config)
        self._refresh()
        return []

    def _refresh(self) -> None:
        self.__dict__.pop("phase", None)

    def dispatch(self, actions: list[tuple[str, str]], *, round_no: int | None = None) -> int:
        early = [a for a in actions if a[0] in ("seam_observe", "transcribe")]
        count = super().dispatch(early, round_no=round_no)
        desk = self._desk() if any(a[0] not in ("seam_observe", "transcribe", "look") for a in actions) else None
        for kind, target in actions:
            if kind == "look":
                self._dispatch_look(target)
            elif kind in ("proofread", "recheck"):
                self._dispatch_proofread(kind, target, desk)
            elif kind == "overview":
                self._dispatch_overview()
            elif kind.startswith("review"):
                cycle, second = int(kind[len("review"):-1]), kind.endswith("b")
                doubts_mod.dispatch_review(self.store, self.dispatcher, self.config, cycle, second, target,
                                           self.phase.review_round(cycle, second), desk)
            else:
                continue
            count += 1
        return count

    def _desk(self) -> d.Desk:
        desk = d.Desk(self.store)
        if self.phase.kind == d_phase.REREAD:  # 和闸认的是同一个范围
            desk.duty = {*self.phase.pages, *(self.phase.proof_pages or ()),
                         *(p for p, s in desk.progress.items() if s.get("recheck_needed") == self.phase.number)}
        return desk

    # --- 通书 ---

    def _dispatch_overview(self) -> None:
        """缝好的全书给一次：各部分起什么作用、相隔很远的关系、有没有漏掉放错的。认识只作参考，改不改仍走复看。"""
        desk = self._desk()
        draft, progress = desk.draft, desk.progress
        self.dispatcher.create_work_order(
            order_id=self.phase.survey_order, round_no=self.phase.round_no(d_phase.R_SURVEY), process_name="overview",
            units=[WorkUnit(d.BOOK_ID)], max_cost_micros=SURVEY_COST_MICROS,
            step_materials={"step1": {
                "book_pages": [{"page_id": p, "kind": {"挂账": "没抄出来"}.get(
                    kind := progress[p]["page_content_kind"], kind)} for p in self.phase.pages],
                "draft_segments": draft.view(draft.order),
                "skipped_blocks": desk.skipped_view(draft.pages),
                "book_notes": self._profile(),
                **casebook.for_overview(self.store),
            }})

    def _profile(self) -> str:
        """书情照现在的成果重写一遍再给：读者定过的书名、试读改定的都要在里面。"""
        refresh_profile(self.store)
        return self.store.read_book_profile()

    # --- 对校与补查 ---

    def _proof_pages(self) -> tuple[str, ...]:
        """这一趟要对校哪几页。缝好、前面的疑问也落完笔以后定一次，存下来，后来的改动不再牵动它。"""
        if self.phase.proof_pages is not None:
            return self.phase.proof_pages
        progress = d.adopted(self.store, "page_progress")
        # 重读补回一页，前一页的后缝也要重看，所以不只看责任页
        scope = d.page_ids(self.store) if self.phase.kind == d_phase.REREAD else self.phase.pages
        copied = [p for p in scope if p in progress and progress[p]["transcribe_state"] == "办完"]
        if self.phase.kind == d_phase.WHOLE:
            return tuple(copied)
        draft = d.Draft(self.store)
        now = page_looks(self.store)
        fresh = d.Desk(self.store)  # 不限这一趟准办哪几页：只问事实变没变
        # seen 是上次收场时这一页的样子，prior 是上次连着给看了什么。只先看过原页、没轮到对着底本核就收了场的单子没有第二步，
        # 那时给看的不全，比不出什么，写空。这样的页从来没有对校过，页面情况上写着“没能办完”：扩书时一定重办；
        # 只授权重读别的页时照旧不顺手办它（它自己的字变了才办），也绝不改口说对校过
        seen, prior = {}, {}
        for past in d_phase.phases(self.store)[:-1]:
            looks = page_looks(self.store, past.result_version_id)
            for p in past.proof_pages or ():
                order_id = d_phase.check_order(past.cycle(d_phase.CHECKED), p)
                if self._order_status(order_id) in TERMINAL_ORDER_STATUSES:
                    seen[p] = looks.get(p)
                    materials = self.dispatcher.get_work_order(order_id)["step_materials"]
                    prior[p] = (materials["step1"].get("later_pages", []), materials["step2"].get("far_links", [])) if "step2" in materials else None
        chosen = [p for p in copied
                  if p not in seen or (progress[p]["proofread_state"] == "没能办完" and self.phase.kind != d_phase.REREAD)
                  or now[p] != seen[p]
                  # 隔着空白页接下去的那一页，上次还没抄、没给看过，这次要连着看
                  or prior[p] not in (None, (fresh.later_material(p).get("later_pages", []), self._far_links(draft, p).get("far_links", [])))]
        with d.writing(self.store) as w:
            for p in chosen:
                w.save("page_progress", p, {**progress[p], "proofread_state": "还没对校"}, "phase")
            d_phase.update_phase(w, self.phase, proof_pages=chosen)
        self._refresh()
        return tuple(chosen)

    def _page_orders(self, cycle: int) -> list[tuple[str, str]]:
        """这一轮应办的页和单号：对校办定下的那几页，补查只办这一趟里结构动过的页。"""
        if d_phase.step_of(cycle) == d_phase.CHECKED:
            pages = self._proof_pages()
        else:
            progress = d.adopted(self.store, "page_progress")
            pages = [p for p in d.page_ids(self.store) if progress.get(p, {}).get("recheck_needed") == self.phase.number]
        return [(p, d_phase.check_order(cycle, p)) for p in pages]

    def _page_round(self, cycle: int) -> tuple[list[tuple[str, str]], bool]:
        kind = "proofread" if d_phase.step_of(cycle) == d_phase.CHECKED else "recheck"
        orders = self._page_orders(cycle)
        waiting = self._looked_already()
        if kind == "proofread":
            for order_id in waiting - {order_id for _, order_id in orders}:  # 先看过、后来没抄出来的页，没有底本可对
                self.dispatcher.void_work_order(order_id, "这一页没有抄出来，先看的那一遍用不上")
        missing = [(kind, p) for p, order_id in orders if self._order_status(order_id) is None or order_id in waiting]
        if missing:
            return missing, False
        if any(self._order_status(order_id) not in TERMINAL_ORDER_STATUSES for _, order_id in orders):
            return [], False
        unsure = self._unsure_before() if kind == "proofread" else set()
        states, handled = d.adopted(self.store, "page_progress"), self._handlings()
        with d.writing(self.store) as w:
            for page_id, order_id in orders:
                progress = dict(states[page_id])
                if kind == "proofread" and progress["proofread_state"] != "还没对校":
                    continue
                if kind == "recheck" and progress["recheck_done"]:
                    continue
                before = progress["proofread_state"]
                if page_id in unsure:
                    before = "复看后仍拿不准"  # 上一趟就拿不准的，这次没再提不等于有了着落
                if self._order_status(order_id) != "completed":
                    progress["proofread_state"] = "没能办完"
                elif before == "复看后仍拿不准":
                    progress["proofread_state"] = before  # 补查没再提，不等于先前拿不准的那处有了着落
                elif self.dispatcher.list_findings(order_id) or before == "有疑问":
                    progress["proofread_state"] = "有疑问"
                else:
                    progress["proofread_state"] = "没发现疑问"
                progress["recheck_done"] = kind == "recheck"
                progress["handling_count"] = handled[page_id]
                w.save("page_progress", page_id, progress, kind)
        return [], True

    def _looked_already(self) -> set[str]:
        """这一趟里头一步早看过、等着补第二步材料的单子。"""
        return {r[0] for r in self.store.conn.execute(
            "SELECT order_id FROM work_orders WHERE process_name = 'proofread' AND status = 'pending' AND current_step = 2 AND later_round = ?",
            (self.phase.check_round(self.phase.cycle(d_phase.CHECKED)),))}

    def _earlier_look(self, page_id: str) -> dict[str, str] | None:
        """前几趟对校这一页时，那一次独立看图的发送和它的单号；没有办齐的、信不过的交回空，照常重看。

        要发的和那次是不是一字不差、那份回件是不是完整有效，由派工开单时核（见 reuse）；这里只挑哪一次，和看它说的话站不站得住。
        """
        orders = [o for past in d_phase.phases(self.store)[:-1] for o in [d_phase.check_order(past.cycle(d_phase.CHECKED), page_id)]
                  if self._order_status(o) is not None]
        if not orders or self._order_status(orders[-1]) != "completed" or page_id in self._unsure_before() \
                or doubts_mod.overruled(self.store, orders):
            return None
        look = next(h["attempt_id"] for h in self.dispatcher.get_work_order(orders[-1])["step_history"] if h["step_no"] == 1)
        sent_by = self.store.conn.execute("SELECT order_id FROM send_attempts WHERE attempt_id = ?", (look,)).fetchone()
        return None if sent_by is None else {"source_attempt_id": look, "source_order_id": sent_by[0]}

    def _unsure_before(self) -> set[str]:
        """前几趟办完时，复看以后仍拿不准的页。"""
        return {p for past in d_phase.phases(self.store)[:-1]
                for p, c in read_snapshot(self.store, past.result_version_id)["page_progress"].items()
                if c["proofread_state"] == "复看后仍拿不准"}

    def _handlings(self) -> Counter[str]:
        """每一页从对校算起办过几件（对校一件办两步，算一次）。几趟的加在一起。"""
        cycles = [c for phase in d_phase.phases(self.store) for c in phase.cycles
                  if d_phase.step_of(c) in (d_phase.CHECKED, d_phase.RECHECKED)]
        prefixes = {name[:-1] for c in cycles for name in (
            d_phase.check_order(c, ""), doubts_mod.review_order_id(c, False, ""), doubts_mod.review_order_id(c, True, ""))}
        rows = self.store.conn.execute(
            "SELECT order_id FROM work_orders WHERE process_name IN ('proofread', 'reading_review') "
            "AND (later_round IS NULL OR status IN ('completed', 'failed'))")  # 只先看过原页的还不算对校
        return Counter(page for r in rows for prefix, _, page in [r[0].partition("_")] if prefix in prefixes)

    def _record_handling(self) -> None:
        progress, handled = d.adopted(self.store, "page_progress"), self._handlings()
        for page_id, content in progress.items():
            count = handled[page_id]
            if count != content["handling_count"]:
                self.store.save_program_artifact(
                    artifact_kind="page_progress", artifact_id=page_id,
                    content={**content, "handling_count": count}, reason="count_handling",
                )

    def _dispatch_proofread(self, kind: str, page_id: str, desk: d.Desk) -> None:
        cycle = self.phase.cycle(d_phase.CHECKED if kind == "proofread" else d_phase.RECHECKED)
        draft = desk.draft
        pair = d.pair_of(draft.pages, page_id)
        aside = desk.skipped_on(pair)
        skipped = desk.skipped_view(pair)
        shown, links = draft.on_pages([*pair, *desk.later(page_id)]), self._far_links(draft, page_id)
        images, beyond = [desk.images[p] for p in pair], desk.later_material(page_id)
        for other in pair[1:]:
            state = desk.progress.get(other)
            if state is None:
                skipped.append({"page_id": other, "note": "后一页只给你看接续，还没有抄，所以底本里没有它；这不是漏掉，不要替它提疑问"})
            elif state["transcribe_state"] != "办完":
                skipped.append({"page_id": other, "note": "后一页没有抄出来，已经另外记下，所以底本里没有它；不要替它提疑问"})
        sheet = dict(
            order_id=d_phase.check_order(cycle, page_id),
            round_no=self.phase.check_round(cycle),
            process_name="proofread",
            units=[WorkUnit(page_id)],
            max_cost_micros=100_000,
            step_materials={
                "step1": {"page_images": images, "is_last_page": len(pair) == 1, **beyond},
                "step2": {"draft_segments": draft.view(shown), "skipped_blocks": skipped, **links},
            },
            **d.basis([*images, *(p["image"] for p in beyond.get("later_pages", []))], segment=[*shown, *(x["other_segment_id"] for x in links.get("far_links", []))],
                      skipped_block=aside, **({"overview": [d.BOOK_ID]} if links else {})),
        )
        if sheet["order_id"] in self._looked_already():
            self.dispatcher.finish_materials(sheet["order_id"], sheet["step_materials"], **{k: v for k, v in sheet.items() if k.startswith("basis_")})
            return
        # 补查是结构动过以后专门再看一遍，不沿用
        if kind == "proofread" and (look := self._earlier_look(page_id)) is not None:
            try:
                self.dispatcher.create_work_order(**sheet, reused_step1=look)
                return
            except ReuseMismatch:  # 差一样就照常从看图办起
                pass
        self.dispatcher.create_work_order(**sheet)

    def _far_links(self, draft: d.Draft, page_id: str) -> dict[str, Any]:
        """通书定下的远处关系，牵到这一页的，把另一头的原文一并给。没有就不带这一项。"""
        rec = self.store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
        out = []
        for link in rec.content["links"] if rec is not None else []:
            for here, there in ((link["segment_id"], link["other_segment_id"]), (link["other_segment_id"], link["segment_id"])):
                if draft.active(here) and draft.active(there) and page_id in draft.pages_of(here):
                    out.append({"segment_id": here, "other_segment_id": there,
                                "other_text": draft.segments[there]["text"], "note": link["note"]})
        return {"far_links": out} if out else {}

    # --- 发送前核图 ---

    def _verify_images(self) -> None:
        super()._verify_images()
        for cycle in self.phase.cycles:
            for group in doubts_mod.waiting_groups(self.store, cycle):
                for second in (False, True):
                    order_id = doubts_mod.review_order_id(cycle, second, group["assigned_page_id"])
                    if self._order_status(order_id) in (None, *TERMINAL_ORDER_STATUSES):
                        continue
                    materials = self.dispatcher.get_work_order(order_id)["step_materials"]["step1"]
                    for page_id in dict.fromkeys(z["page_id"] for z in materials["zoom_images"]):
                        doubts_mod.review_zoom_images(self.store, self.config, page_id)


def page_looks(store: Any, snapshot_version_id: int | None = None) -> dict[str, Any]:
    """核对每页的底本版本、配对的原页图、后缝和照录覆盖。"""
    if snapshot_version_id is None:
        draft = d.Draft(store)
        manifest = d.manifest_pages(store)
        adopted = store.list_adopted_artifacts(artifact_kind="segment")
        segments = [(adopted[s].version_id, draft.pages_of(s)) for s in draft.order]
        skipped, progress = list(d.adopted(store, "skipped_block").values()), d.adopted(store, "page_progress")
        seams = d.adopted(store, "seam")
        boundaries = d.adopted(store, "boundary_status")
    else:
        snap = read_snapshot(store, snapshot_version_id)
        pinned = store.get_artifact_by_version_id(snapshot_version_id).content
        manifest = store.get_artifact_by_version_id(pinned["manifest_version_id"]).content["pages"]
        segments = [(s["version_id"], s["pages"]) for s in snap["segments"]]
        skipped, progress = snap["skipped_blocks"], snap["page_progress"]
        seams, boundaries = snap["seams"], snap["boundaries"]
    pages = [p["page_id"] for p in manifest]
    image_refs = {p["page_id"]: p for p in manifest}
    on_page: dict[str, list[int]] = {p: [] for p in pages}
    for version, covered in segments:
        for p in covered:
            on_page[p].append(version)
    copied = {p for p, c in progress.items() if c["transcribe_state"] == "办完"}
    aside: dict[str, list[Any]] = {}
    for block in skipped:
        aside.setdefault(block["source_ref"]["page_id"], []).append(block)
    outgoing: dict[str, list[Any]] = {}
    for seam in seams.values():
        outgoing.setdefault(seam["prev_page_id"], []).append(seam)
    return {
        p: (on_page[p], aside.get(p, []), [image_refs[q] for q in pair], outgoing.get(p, []),
            boundaries.get("_".join(pair)), len(pair) == 2 and pair[1] in copied)
        for p in pages if p in copied
        for pair in [d.pair_of(pages, p)]
    }


def read_book(
    store: Any,
    dispatcher: Any,
    *,
    pdf_bytes: bytes,
    filename: str,
    fault_hook: Any = None,
) -> dict[str, Any] | None:
    """读页从头办到交底本；重开后照样调这一个。办到头交回底本快照，停在半路交回 None。

    分趟办的，这里只办现在这一趟；交回的是这一趟钉下的底本。
    """
    build_page_images(store, original_id=ORIGINAL_ID, pdf_bytes=pdf_bytes, filename=filename, fault_hook=fault_hook)
    driver = ReadDriver(store, dispatcher, fault_hook=fault_hook)
    runner = BookRunner(dispatcher)
    max_steps = 1000 + 20 * len(d.page_ids(store))  # 一轮的步数跟着页数走，大部头不当成停不下来
    # 重开时先核存下的材料，再让运行器领已有的单。
    driver._verify_images()
    driver._process_transcribe_zoom()
    while True:
        report = runner.run_until_idle(max_steps=max_steps)
        supplied_zoom = driver.process_results()
        actions = driver.plan()
        if actions:
            driver.dispatch(actions)
        elif not supplied_zoom or report["run_state"] != "running":
            break
    result = d_phase.current(store).result_version_id
    return None if result is None else read_snapshot(store, result)
