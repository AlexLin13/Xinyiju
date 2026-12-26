"""候选极多的自造长书：题目、归并、不注的去处都先写死在这里，回件照它交，用例也照它对。不含用例。

每页 PARAGRAPHS 段，每段三处候选，每 PAGES_PER_CHAPTER 页一章。第 k 个候选（从 1 数起，照书序）的去处：k 是 7 的倍数的不注；
别的归第 k % KINDS 种困难，同一种全书只该有一道题，注在头一回碰到的地方。装不装得下照真预置型号的算法算，不真连。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from unittest import mock

from tests import h_books
from tests.d_seeded_book import blk
from tests.n_books import NoteBook
from xinyiju import api_connector, connections, n_state, pricing, quote
from xinyiju.connector import Bound, CannotSend
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.fake_answers import AnswerBook
from xinyiju.sample_pdf import make_pdf
from xinyiju.storage import BookStore

PARAGRAPHS, PAGES_PER_CHAPTER, KINDS = 31, 4, 90
SPOTS = "甲乙丙"  # 一段里的三处，译文写成“甲17”这样
_FILLER = "The keeper set down the hour and the weather in his book. "


def label(k: int) -> str:
    """第 k 个候选说的是哪一种困难；不该注的是空的。"""
    return "" if k % 7 == 0 else f"困难{k % KINDS}"


def number(quote_: str) -> int:
    """引文 → 第几个候选。"""
    return 3 * (int(quote_[1:]) - 1) + SPOTS.index(quote_[0]) + 1


class CrowdedBook(AnswerBook):
    """照上面的死规矩答每一道工序。"""

    def _translate(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"segments": [{"segment_id": u.unit_id, "new_names": [], "translation": self.words(u.payload["source_text"])} for u in request.units]}

    @staticmethod
    def words(source: str) -> str:
        n = re.match(r"Entry (\d+)\.", source).group(1)
        return f"第{n}条。甲{n}添油，乙{n}看潮，丙{n}数船。"

    def _copyedit(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"doubts": []}

    def _read_through(self, request: Any, ctx: dict[str, Any]) -> Any:
        rows = [(s["segment_id"], m) for s in ctx["reading_segments"] for m in re.findall(r"[甲乙丙]\d+", s["translation"])]
        return {"find_words": [], "read_segments": [], "doubts": [], "candidates": [
            {"segment_id": sid, "quote": q, "stuck": f"不懂{label(number(q)) or '这个'}", "misread": "", "covered": ""} for sid, q in rows]}

    def _note_plan(self, request: Any, ctx: dict[str, Any]) -> Any:
        got = self._note_window(request, {**ctx, "old_topics": [], "first_new_topic": "J0001", "last_window": True})
        keep = ("candidate_ids", "segment_id", "quote", "question", "misread", "avoid", "needs")
        return {"find_words": [], "read_segments": [], "skipped": got["skipped"], "topics": [{k: t[k] for k in keep} for t in got["topics"]]}

    def _note_window(self, request: Any, ctx: dict[str, Any]) -> Any:
        old = {t["names"][0]: t["topic_id"] for t in ctx["old_topics"]}
        fresh: dict[str, dict[str, Any]] = {}
        joined, skipped = [], []
        for c in ctx["candidates"]:
            kind = label(number(c["quote"]))
            if not kind:
                skipped.append({"candidate_id": c["candidate_id"], "why": "正文讲过"})
            elif kind in old:
                joined.append({"candidate_id": c["candidate_id"], "topic_id": old[kind]})
            else:
                topic = fresh.setdefault(kind, {
                    "topic_id": f"J{int(ctx['first_new_topic'][1:]) + len(fresh):04d}", "candidate_ids": [], "segment_id": c["segment_id"],
                    "quote": c["quote"], "question": f"{kind}是什么？", "misread": "", "avoid": "", "needs": [], "names": [kind], "covers": "只讲字面"})
                topic["candidate_ids"].append(c["candidate_id"])
        asked = {"find_words": [], "read_segments": [], "look_back": []} if request.step_no == 1 else {}
        return {**asked, "topics": list(fresh.values()), "joined": joined, "skipped": skipped, "changed": [], "merged": [], "dropped": [],
                "unsettled": [], "whole_checked": ctx["last_window"]}

    def _note_write(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"notes": [{"topic_id": u.unit_id, "text": f"{u.payload['question'][:-4]}是灯塔上的差事。", "why_not": ""} for u in request.units]}

    def _guide(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"find_words": [], "read_segments": [], "paragraphs": ["这是一本灯塔日志。"], "why_not": ""}

    def _note_audit(self, request: Any, ctx: dict[str, Any]) -> Any:
        """困难号是 5 的倍数的那几条，审了删掉。"""
        def verdict(unit: Any) -> dict[str, str]:
            gone = unit.unit_id != "guide" and int(re.search(r"\d+", unit.payload["text"]).group()) % 5 == 0
            return {"id": unit.unit_id, "verdict": "删" if gone else "留", "why": "没有它也读得懂" if gone else ""}

        return {"find_words": [], "read_segments": [], "decisions": [verdict(u) for u in request.units]}


def make(pages: int) -> CrowdedBook:
    ids = [f"p{n}" for n in range(1, pages + 1)]

    def page(n: int) -> list[dict[str, Any]]:
        head = [blk("t", f"CHAPTER {(n - 1) // PAGES_PER_CHAPTER + 1}.", "标题")] if n % PAGES_PER_CHAPTER == 1 else []
        return head + [blk(f"b{i}", f"Entry {PARAGRAPHS * (n - 1) + i}. {_FILLER}") for i in range(1, PARAGRAPHS + 1)]

    blocks = {p: page(n) for n, p in enumerate(ids, start=1)}
    titles = {b["text"]: {"原文": "", "译文": f"第 {b['text'][8:-1]} 章"} for bs in blocks.values() for b in bs if b["role"] == "标题"}
    data = {
        "识书": {"要翻": [], "交": {"title": "", "author": "", "title_page": "", "title_opinion": "", "notes": [], "troubles": [],
                                  "blank_pages": [], "try_pages": []}},
        "观察": {f"{a}_{b}": {"seams": []} for a, b in zip(ids, ids[1:])},
        "照录": {p: {"blocks": bs, "blank": False, "zoom_request": None, "seam_doubts": []} for p, bs in blocks.items()},
        "通书": {"parts": [{"pages": ids, "use": "阅读内容", "name": "正文"}], "chapters": list(titles), "links": [], "notes": [], "doubts": []},
        "对校": [], "读页复看": [],
        "定名": {"book_title": "灯塔日志", "author": "某", "titles": titles, "names": [], "style": "平实。"},
    }
    pdf = make_pdf([[blk("b", f"sheet {n}")] for n in range(1, pages + 1)])
    return CrowdedBook(f"候选极多的书{pages}", pdf, hashlib.sha256(pdf).hexdigest(), data)


def preset(name: str = "claude-opus-5-6", **changes: Any) -> dict[str, Any]:
    """真预置里这个型号的服务说明；changes 改几样，造别的能力。"""
    home = connections.OFFICIAL["anthropic"]
    model = next(m for m in home["models"] if m["name"] == name)
    return {**model, "protocol": "anthropic", "label": home["label"], "base": home["base"], "model": name, "host": connections.host_of(home["base"]), **changes}


class CrowdedCase(NoteBook):
    """译文落定、候选几千的书；大小照 self.fact 那个型号真算，领活的闸也照它拦。"""

    fact = preset()

    def crowded(self, pages: int) -> None:
        book = make(pages)
        patcher = mock.patch.dict(h_books.ANSWERS, {book.pdf_sha256: book})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.staged(f"crowded{pages}", sample=book.name, trial=1, cap=1_000_000_000_000)
        offer = self.to_quote()
        quote.accept_quote(self.store, offer["token"])
        self.measure_for_real()
        self.assertIsNotNone(translate_book(self.store, self.disp, snapshot=read_snapshot(self.store)))
        self.before = len(h_books.orders(self.fake))

    def measure_for_real(self) -> None:
        def measure(store: Any, process: str, units: list[Any], materials: dict[str, Any], *, step_no: int = 1, images: int = 0, **_: Any) -> dict[str, Any]:
            got = api_connector.measure(self.fact, process, units, materials, step_no=step_no)
            return {**got, "cost": got["input_bound"] + got["output"]}

        self.patch(pricing, "measure", measure)

    def connect(self, store: BookStore, ledger: Any = None) -> None:
        super().connect(store, ledger)

        def bound(request: Any) -> Bound:
            got = api_connector.measure(self.fact, request.process_name, request.wire_units_dicts(), request.step_context, step_no=request.step_no)
            self.gated.append((request.order_id, got))
            if got["kind"] and not request.process_name.startswith(("scout", "seam", "trans", "proof")):
                raise CannotSend(got["why"])
            return Bound(got["input_bound"], got["output"], got["input_bound"] + got["output"])

        self.gated: list[tuple[str, dict[str, Any]]] = []
        self.fake.bound = bound

    def destinations(self) -> dict[int, str]:
        """第 k 个候选最后归了哪一种困难；不注的是空的。"""
        facts = n_state.NoteFacts(self.store)
        at = {c["candidate_id"]: number(c["quote"]) for c in facts.candidates}
        out = {at[s["candidate_id"]]: "" for s in facts.plan["skipped"]}
        out.update({at[cid]: t["question"][:-4] for t in facts.plan["topics"] for cid in t["candidate_ids"]})
        return out
