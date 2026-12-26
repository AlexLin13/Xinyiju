"""注释、导读测试共用：译文已经落定、通读过、确认过要不要注和导读的小书。不含用例。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from unittest import mock

from tests.h_books import StagedBook, orders
from tests.helpers import book_template
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import e_check, e_publish, e_state, edition, n_flow, n_state, pricing, quote, r_make, r_state
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.fake_answers import _starting
from xinyiju.storage import BookStore

HARBOUR, FIVE = "海港小书", "薄线五页"
_READ_CANDIDATES = e_state.note_candidates  # 一条测试里开两回书时，免得取到上一回顶上去的


class NoteBook(StagedBook):
    """open_noted 打开一本译文落定的书，annotate 往下办注释导读。"""

    def open_noted(self, sample: str = HARBOUR, *, notes: bool = True, guide: bool = True, old: bool = False,
                   done: bool = False) -> None:
        """old：确认报价时还没有这两项的老书。候选是通读真交来的；要考别的候选，改 self.candidates。
        done：连注释导读都已照备好的回件办完的那一本，给只看落下来以后的用例共用。
        """
        name = f"{sample}译文落定" + ("（老书）" if old else "")
        template = book_template("海港小书注释导读办完", _build_done) if done else book_template(name, lambda root: _build(root, sample, old))
        shutil.copytree(template, self.tmp, dirs_exist_ok=True)
        self.store = BookStore.open_book(self.tmp / "quote")
        self.addCleanup(self.store.close)
        if not old and not done:
            with d.writing(self.store) as w:
                c = cm.current(self.store)
                cm.grant(w, {**c, "choices": {**c["choices"], "AI 注": notes, "导读": guide}})
        self.connect(self.store)
        self.candidates = _READ_CANDIDATES(self.store, self.snapshot)
        self.patch(e_state, "note_candidates", lambda store, snapshot: self.candidates)
        self.patch(n_state, "note_candidates", lambda store, snapshot: self.candidates)
        self.before = len(orders(self.fake))

    def patch(self, where: Any, name: str, value: Any) -> None:
        patcher = mock.patch.object(where, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def snapshot(self) -> dict[str, Any]:
        return read_snapshot(self.store, e_state.sealed_version(self.store))

    def sid(self, starts: str) -> str:
        found = _starting(self.snapshot["segments"], starts)
        self.assertIsNotNone(found, starts)
        return found

    def answer(self, process: str, reply: Any) -> None:
        """这道工序的回件改由 reply(请求, 原来备的) 交；交回字串就是坏件原文。"""
        book = self.fake.book
        real = getattr(type(book), f"_{process}")

        def answer(this: Any, request: Any, ctx: dict[str, Any]) -> Any:
            return reply(request, lambda: real(this, request, ctx))

        self.patch(type(book), f"_{process}", answer)

    def annotate(self, **kwargs: Any) -> bool:
        return n_flow.annotate_book(self.store, self.disp, **kwargs)

    def room(self, too_big: Any) -> None:
        """装不装得下由 too_big(工序, 单位, 材料, 第几步) 定：交回空就是装得下，交回字就是装不下的哪一种。"""
        def measure(store: Any, process: str, units: list[Any], materials: dict[str, Any], *, step_no: int = 1, **_: Any) -> dict[str, Any]:
            kind = too_big(process, units, materials, step_no) or ""
            return {"kind": kind, "why": f"{process} 装不下" if kind else "", "cost": 100_000}

        self.patch(pricing, "measure", measure)

    def windows_of(self, count: int) -> None:
        """统筹一件装不下，一窗至多装得下几个候选。"""
        self.room(lambda process, units, materials, step: "输出" if process == "note_plan" or (
            process == "note_window" and len(materials["candidates"]) > count) else "")

    def requests(self, process: str = "") -> list[dict[str, Any]]:
        """译完以后书外实收的请求，照先后；只看这一道工序的。"""
        rows = self.fake.get_received_requests()[self.before:]
        return [r["request_payload"] if "request_payload" in r else json.loads(r["request_payload_json"])
                for r in rows if process in ("", r["process_name"])]

    def publish(self, **kwargs: Any) -> e_publish.WebResult:
        """出一版。页图是 1×1 的小图，不从原件重核；别的照产品的路走，缺项照列出来的码确认。"""
        with mock.patch.object(e_state, "check_draft", lambda store, config, pages=None: None), \
                mock.patch.object(e_check, "check_draft", lambda store, config, pages=None: None):
            try:
                return e_publish.make_web(self.store, **{"new": True, **kwargs})
            except e_publish.NeedsConfirmation as asked:
                return e_publish.make_web(self.store, **{"new": True, **kwargs}, confirm=asked.token)

    def stop_at(self, order_id: str, *, sent: bool) -> None:
        """这张单开出来就停：没发过，或者发过一次、交回的是坏件、正等着带毛病再派。关掉再开。"""
        real_open, real_send = self.disp.create_work_order, self.disp.execute_claimed_attempt

        def create(**kwargs):
            real_open(**kwargs)
            if kwargs["order_id"] == order_id and not sent:
                self.disp.stop_book()

        def send(claimed):
            got = real_send(claimed)
            if claimed.order_id == order_id:
                self.disp.stop_book()
            return got

        self.disp.create_work_order, self.disp.execute_claimed_attempt = create, send
        if sent:
            real = self.fake.book.reply
            self.patch(type(self.fake.book), "reply", lambda this, request: "坏件" if request.order_id == order_id and request.feedback is None
                       else real(request))
        self.assertFalse(self.annotate())
        self.reopen()
        self.disp.resume_book()

    def leave_open(self) -> None:
        """底本里几样没有着落的：仍拿不准、没能落笔、引错了话的、没接上的缝；夹一条认不出的字，那是另一栏的。

        读页留下的记录照 read_snapshot 交回的样子添上，下游（拼网页、核对、改书重放）都走自己的路。
        """
        rowe, wreck, note = (self.sid(x) for x in ("Captain Rowe", "On the night of the fourth", "The light was first lit"))

        def doubt(n: int, sid: str | None, pages: list[str], issue: str, source: str = "对校", **more: Any) -> dict[str, Any]:
            return {"doubt_id": f"Q9{n:03d}", "segment_id": sid, "pages": pages, "issue": issue, "source": source, "quote": "", **more}

        more = {"unsure": [{"status": "仍拿不准", "reason": "", "doubts": [
                    doubt(1, rowe, ["p4", "p5"], f"{rowe} 里的 <spring>，好像和 [[注:{note}]] 说的不是一年"), doubt(2, rowe, ["p4"], "认不出的字", "gap")]}],
                "failed_conclusions": [{"status": "没落上", "reason": "引文出现了两次", "doubts": [doubt(3, wreck, ["p6"], "多了一个词")]},
                                       {"status": "没落上", "reason": "找不到引文", "doubts": [doubt(4, wreck, ["p6"], "印错了", quote="Swalow")]},
                                       {"status": "没落上", "reason": "接不上", "doubts": [doubt(5, None, ["p4", "p5"], "骑缝 S91 该接", seam_id="S91")]}]}
        seam = {"seam_id": "S91", "prev_page_id": "p4", "next_page_id": "p5", "prev_role": "正文", "next_role": "原注", "applied": False,
                "prev_tail": "when the harbour was", "next_head": "still full of ice"}

        def read(*args: Any) -> dict[str, Any]:
            snap = read_snapshot(*args)
            return {**snap, **{k: [*snap[k], *rows] for k, rows in more.items()},
                    "seams": {**snap["seams"], "S91": seam}, "seam_outcomes": {**snap["seam_outcomes"], "S91": "没落上"}}

        for where in (edition, r_state, r_make):
            self.patch(where, "read_snapshot", read)

    def change_note(self, note_id: str, **changes: Any) -> None:
        """读者把一条注改成别的样子：照改书的规矩记一个动作，前版后版写齐。"""
        now = edition.current(self.store)
        with d.writing(self.store) as w:
            rec = self.store.get_adopted_artifact(note_id, artifact_kind="ai_note")
            after = w.save("ai_note", note_id, {**rec.content, "by": "读者", **changes}, "test")
            me = r_state.revision_id(number := now.edits.number + 1)
            w.save(r_state.KIND, me, {
                "revision_id": me, "number": number, "what": "改注", "asked": [], "draft_version_id": now.snapshot["snapshot_version_id"],
                "changes": [{"kind": "ai_note", "id": note_id, "before": rec.version_id, "after": after}], "states": {}, "marks": {},
                "closed_gaps": [], "fixed": [], "moved": [], "checked": [], "choices": [], "dropped": [], "back_to": ""}, "test")

    def in_use(self) -> dict[str, str]:
        """现在在用的注：落点引文 → 正文。"""
        return {n.quote: n.text for n in n_state.annotations(self.store).notes}


def _build(root: Path, sample: str, old: bool) -> None:
    maker = StagedBook()
    try:
        maker.setUp()
        maker.tmp = root
        if sample == HARBOUR:
            offer = maker.at_quote()  # 办到报价的那一本，和考报价的用例共用
        else:
            maker.staged("quote", sample=sample)
            offer = maker.to_quote()
        asked = {"gaps": "照做"} if offer["pending"] else {}
        quote.accept_quote(maker.store, quote.make_quote(maker.store, **asked)["token"], **asked)
        if old:
            with d.writing(maker.store) as w:
                c = cm.current(maker.store)
                cm.grant(w, {**c, "choices": {k: v for k, v in c["choices"].items() if k not in (quote.NOTES, quote.GUIDE, quote.KEEP_MISSING)}})
        maker.assertIsNotNone(translate_book(maker.store, maker.disp, snapshot=read_snapshot(maker.store)))
        maker.disp.close()
        maker.fake.close()
        maker.store.prepare_for_backup()
    finally:
        maker.doCleanups()


def _build_done(root: Path) -> None:
    maker = NoteBook()
    try:
        maker.setUp()
        maker.tmp = root
        maker.open_noted()
        maker.assertTrue(maker.annotate())
        maker.disp.close()
        maker.fake.close()
        maker.store.prepare_for_backup()
    finally:
        maker.doCleanups()
