"""《潮磨札记》八页自制书的答话人：照手写的 答案.json，把发来的活认出来、填上这次的段号和记号再交回。

这里和答案文件都不引产品代码：产品的解析、拼稿、核对有没有错，不会顺带把答案也改了。对不上的活就明说缺什么，绝不现编。
- 在测试里：`answering(BOOK, heard)`（tests/offline_answers.py）或者 `serve(service 的参数…)`；也能当 AnsweringConnector 的回件册用。
- 单独起服务：--answers tests.bonfire_answers:tide_mill。
- 后来添的工序：`@extra("工序名")` 登记一个 (书, 活, 材料) → 回件 的函数就行，见文件末尾。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tests import bonfire_pdf

HOME = Path(__file__).resolve().parent / "fixtures" / "bonfire_book"
_NOTE, _GAP = re.compile(r"\[\[注:([^\[\]]+)\]\]"), re.compile(r"\[\[缺:([^\[\]]+)\]\]")
_ASK_NOTHING = {"find_words": [], "read_segments": []}
_EXTRA: dict[str, Callable[["TideMill", Any, dict[str, Any]], Any]] = {}


class Unprepared(Exception):
    """答案里没有备这一件；话里说缺哪一样。服务照“说不清”断开，不替它编。"""


def extra(process: str) -> Callable[[Any], Any]:
    """给后来添的工序登记一个答法；同名的盖掉原来那个。"""
    def keep(made: Any) -> Any:
        _EXTRA[process] = made
        return made
    return keep


def _names(told: Any) -> list[dict[str, str]]:
    """译名表有两种写法：一条一个对象，或者列名写一次、尾上照常的几格省掉（omitted）。照发来的话里说明的读法还原。"""
    if not isinstance(told, dict):
        return told
    return [{**told["omitted"], **dict(zip(told["columns"], row))} for row in told["rows"]]


def _wants(request: Any, field: str) -> bool:
    """这一版的格式说明要不要这一列：早先的版本和后来的差着几列，照说明答。不经报文来的，当作要。"""
    system = getattr(request, "system", None)
    return system is None or f"'{field}'" in system


def _same(text: str) -> str:
    return _GAP.sub("[[缺]]", _NOTE.sub("[[注]]", text)).strip()


@dataclass
class TideMill:
    """一本书的全部答案。同一个请求问几次都答一样的话，不记先后。"""

    data: dict[str, Any]
    pdf: bytes
    pdf_sha256: str
    name: str = field(init=False)
    only_resume: bool = False

    def __post_init__(self) -> None:
        self.name = self.data["名称"]

    def reply(self, request: Any) -> str:
        made = _EXTRA.get(request.process_name) or getattr(type(self), f"_{request.process_name}", None)
        if made is None:
            raise Unprepared(f"没有备“{request.process_name}”这道工序；用 bonfire_answers.extra 登记一个")
        ctx = dict(request.step_context or {})
        if "glossary" in ctx:
            ctx["glossary"] = _names(ctx["glossary"])
        said = made(self, request, ctx)
        return said if isinstance(said, str) else json.dumps(said, ensure_ascii=False)

    def fee(self, process: str, step_no: int) -> tuple[int, int] | None:
        """手写的费用表：这一件报多少（入，出）。"""
        told = self.data["费用"].get(f"{process}/{step_no}")
        return None if told is None else (told[0], told[1])

    # --- 读页 ---

    def _scout(self, request: Any, ctx: dict[str, Any]) -> Any:
        told = self.data["识书"]
        if request.step_no == 1:
            shown = {p["page_id"] for p in ctx["pages_shown"]}
            return {"want_pages": [p for p in told["要翻"] if p in ctx["all_pages"] and p not in shown]}
        seen = {p["page_id"] for key in ("pages_shown", "more_pages", "last_pages") for p in ctx.get(key) or []}
        out = {k: told[k] for k in ("title", "author", "title_page")} if told["title_page"] in seen else dict.fromkeys(("title", "author", "title_page"), "")
        out["title_opinion"] = told["title_opinion"] if ctx.get("reader_title") else ""
        out |= {k: [n for n in told[k] if set(n["pages"]) <= seen] for k in ("notes", "troubles")}
        out |= {"blank_pages": [], "try_pages": [t for t in told["try_pages"] if t["page_id"] in ctx["all_pages"]]}
        return {"want_pages": [], **out} if request.step_no == 2 else out

    def _seam_observe(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"seams": self.data["接缝"].get(request.units[0].unit_id, [])}

    def _transcribe(self, request: Any, ctx: dict[str, Any]) -> Any:
        page = request.units[0].unit_id
        if page not in self.data["照录"]:
            raise Unprepared(f"没有备第 {page} 页的照录")
        stamps = {s["position"]: s["stamp_id"] for s in ctx["expected_stamps"]}
        blocks = []
        for n, b in enumerate(self.data["照录"][page], start=1):
            text = b["text"]
            for slip in self.data["故意抄错"]:
                if slip["页"] == page:
                    text = text.replace(slip["印的"], slip["抄成"])
            blocks.append({"label": f"b{n}", "role": b["role"], "text": text, "pos": b.get("pos", "中部"), "note_no": b.get("note_no", ""),
                           "head_stamp": stamps.get("head", "") if b.get("接前") else "", "tail_stamp": stamps.get("tail", "") if b.get("接后") else "",
                           "belongs_to": [], "box": b.get("box")})
        given = {b[k] for b in blocks for k in ("head_stamp", "tail_stamp")} - {""}
        if left := set(stamps.values()) - given:
            raise Unprepared(f"第 {page} 页没有备这几枚半章：{sorted(left)}")
        return {"blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []}

    def _proofread(self, request: Any, ctx: dict[str, Any]) -> Any:
        if request.step_no == 1:
            return {"status": "已看完", "notes": ""}
        return {"doubts": [
            {"segment_id": s["segment_id"], "quote": d["quote"], "position": "这段之内", "issue": d["issue"], "evidence": d["evidence"]}
            for d in self.data["对校"] if d["页"] == request.units[0].unit_id for s in ctx["draft_segments"] if s["text"].count(d["quote"]) == 1]}

    def _reading_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        out = []
        for u in request.units:
            rule = next((r for r in self.data["读页复看"] if r["问含"] in u.payload["issue"]), None)
            if rule is None:
                raise Unprepared(f"读页复看没有备这条疑问：{u.payload['issue']}")
            here = [s["segment_id"] for s in ctx["draft_segments"] if s["text"].count(rule["quote"]) == 1]
            fixed = {"action": "改字", "target_unit_id": here[0], **{k: rule[k] for k in ("quote", "replacement", "reason")}} if here else {"action": "维持"}
            out.append({"doubt_ids": [u.unit_id], **fixed})
        return {"decisions": _merged(out)}

    def _overview(self, request: Any, ctx: dict[str, Any]) -> Any:
        told, segments = self.data["通书"], ctx["draft_segments"]
        parts = []
        for part in told["parts"]:
            mine = [s["segment_id"] for s in segments if s["pages"][0] in part["pages"]]
            if mine:
                parts.append({"first": mine[0], "last": mine[-1], "use": part["use"], "name": part["name"]})
        pages = {p for s in segments for p in s["pages"]}
        at = {s["text"]: s["segment_id"] for s in segments}
        outline = [{"segment_id": at[r["题名"]], "parent": at[r["归"]], "text": "", "evidence": r["依据"]}
                   for r in told["层次"] if r["题名"] in at and r["归"] in at]
        return {**({"outline": outline} if _wants(request, "outline") else {}), "parts": parts, "chapters": [s["segment_id"] for s in segments if s["text"] in told["chapters"]], "links": [],
                "notes": [n for n in told["notes"] if set(n["pages"]) <= pages], "doubts": []}

    # --- 定名、翻译 ---

    def _naming(self, request: Any, ctx: dict[str, Any]) -> Any:
        told = self.data["定名"]
        titles = []
        for t in ctx["titles"]:
            if t["text"] not in told["titles"]:
                raise Unprepared(f"题名没有备译法：{t['text']}")
            titles.append({"segment_id": t["segment_id"], "translation": told["titles"][t["text"]]})
        taken = {n["source"] for key in ("fixed_names", "known_names") for n in ctx.get(key) or []}
        whole = "\n".join(s["text"] for s in ctx["draft_segments"])
        return {"book_title": ctx.get("reader_title") or told["book_title"], "author": told["author"], "style": told["style"], "titles": titles,
                "names": [n for n in told["names"] if n["source"] in whole and n["source"] not in taken]}

    def _translate(self, request: Any, ctx: dict[str, Any]) -> Any:
        table = {n["source"]: n["translation"] for n in ctx.get("glossary") or []}
        out = []
        for u in request.units:
            source = u.payload["source_text"]
            entry = next((e for e in self.data["译文"] if _same(e["原文"]) == _same(source)), None)
            if entry is None:
                raise Unprepared(f"译文没有备这一段：{source[:30]}……")
            fallback = self.data["没有译名表时"] | {n["source"]: n["translation"] for n in entry.get("新名字", [])}
            used = re.findall(r"\{\{(.+?)\}\}", entry["译文"])
            text = re.sub(r"\{\{(.+?)\}\}", lambda m: table.get(m[1], fallback.get(m[1], m[1])), entry["译文"])
            marks = iter(_NOTE.findall(source))
            text = _NOTE.sub(lambda m: f"[[注:{next(marks)}]]", text)
            if "previous_translation" in u.payload:  # 整段重译：把校对指出来的一并改对
                for rule in self.data["校对"]:
                    text = text.replace(rule["quote"], rule["replacement"])
            fresh = [{"source": s, "translation": fallback[s]} for s in used if s not in table]
            fresh += [n for n in entry.get("新名字", []) if n["source"] not in table and n not in fresh]
            out.append({"segment_id": u.unit_id, "translation": text, "new_names": fresh})
        return {"segments": out}

    _trial_translate = _translate

    def _name_merge(self, request: Any, ctx: dict[str, Any]) -> Any:
        out = []
        for u in request.units:
            source = u.payload["source"]
            known = next((g for g in ctx["glossary"] if g["source"] == source), None)
            row = known or ({"source": source, **self.data["归并"][source]} if source in self.data["归并"] else None)
            if row is None:
                raise Unprepared(f"归并没有备这个新名字：{source}")
            out.append({"item_id": u.unit_id, **{k: row[k] for k in ("source", "translation", "scope")}})
        return {"names": out}

    def _copyedit(self, request: Any, ctx: dict[str, Any]) -> Any:
        more = {"name_doubts": []} if _wants(request, "name_doubts") else {}
        return {**more, "doubts": [{"segment_id": u.unit_id, "quote": r["quote"], "issue": r["issue"]}
                           for u in request.units for r in self.data["校对"] if u.payload["translation"].count(r["quote"]) == 1]}

    def _translation_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        now = {s["segment_id"]: s["translation"] for s in ctx.get("segments") or []}
        out = []
        for u in request.units:
            sid, quote = u.payload["segment_id"], u.payload.get("quote", "")
            rule = next((r for r in self.data["校对"] if r["quote"] == quote), None)
            if rule is None and "译作" in u.payload["issue"]:  # 译名改了的：译者当初的译法换成全书定的
                rule = next(({"quote": n["translation"], "replacement": self.data["归并"][n["source"]]["translation"]} for e in self.data["译文"]
                             for n in e.get("新名字", []) if n["translation"] in quote and n["translation"] != self.data["归并"][n["source"]]["translation"]), None)
            if rule is None or now.get(sid, rule["quote"]).count(rule["quote"]) != 1:
                if rule is None and "译作" not in u.payload["issue"] and not any(r["quote"] == quote for r in self.data["通读"]):
                    raise Unprepared(f"译文复看没有备这条疑问：{u.payload['issue']}")
                out.append({"doubt_ids": [u.unit_id], "action": "维持"})
            else:
                out.append({"doubt_ids": [u.unit_id], "action": "改字", "segment_id": sid, "quote": rule["quote"], "replacement": rule["replacement"]})
        return {"decisions": _merged(out)}

    # --- 通读、注释、导读 ---

    def _read_through(self, request: Any, ctx: dict[str, Any]) -> Any:
        def found(rows: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
            return [{"segment_id": s["segment_id"], **{k: r[k] for k in ("quote", *keys)}}
                    for s in ctx["reading_segments"] for r in rows if s["translation"].count(r["quote"]) == 1]
        return {**(_ASK_NOTHING if request.step_no == 1 else {}), "doubts": found(self.data["通读"], "issue"),
                "candidates": found(self.data["注释候选"], "stuck", "misread", "covered") if ctx.get("notes_wanted") else []}

    def _note_plan(self, request: Any, ctx: dict[str, Any]) -> Any:
        told, left, topics = self.data["统筹"], {c["candidate_id"]: c for c in ctx["candidates"]}, []
        for t in told["题目"]:
            mine = [cid for cid, c in left.items() if c["quote"] in t["候选"]]
            at = [left[cid]["segment_id"] for cid in mine if left[cid]["quote"] == t["quote"]]
            if mine and at:
                topics.append({"candidate_ids": mine, "segment_id": at[0], **{k: t[k] for k in ("quote", "question", "misread", "avoid")}, "needs": []})
                left = {cid: c for cid, c in left.items() if cid not in mine}
        why = {x["候选"]: x["why"] for x in told["不注"]}
        if odd := [c["quote"] for c in left.values() if c["quote"] not in why]:
            raise Unprepared(f"统筹没有备这几条候选的去处：{odd}")
        return {**(_ASK_NOTHING if request.step_no == 1 else {}), "topics": topics,
                "skipped": [{"candidate_id": cid, "why": why[c["quote"]]} for cid, c in left.items()]}

    def _note_write(self, request: Any, ctx: dict[str, Any]) -> Any:
        by = {t["question"]: t for t in self.data["统筹"]["题目"]}
        if odd := [u.payload["question"] for u in request.units if u.payload["question"] not in by]:
            raise Unprepared(f"写注没有备这几道题：{odd}")
        return {"notes": [{"topic_id": u.unit_id, **{k: by[u.payload["question"]][k] for k in ("text", "why_not")}} for u in request.units]}

    def _guide(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {**(_ASK_NOTHING if request.step_no == 1 else {}), **self.data["导读"]}

    def _note_audit(self, request: Any, ctx: dict[str, Any]) -> Any:
        out = []
        for u in request.units:
            why = next((x["why"] for x in self.data["复审"]["删"] if x["text含"] in (u.payload or {}).get("text", "")), "")
            out.append({"id": u.unit_id, "verdict": "删" if why else "留", "why": why})
        return {**(_ASK_NOTHING if request.step_no == 1 else {}), "decisions": out}

    # --- 改书 ---

    def _fix_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        told, (unit,) = self.data["改书"], request.units
        sid = unit.payload["segment_id"]
        shown = next(s for s in ctx["segments"] if s["segment_id"] == sid)
        for r in told["查错"]:
            if shown["source_text"].startswith(r["段"]) and shown["translation"].count(r["quote"]) == 1:
                return {"advice": [{"target_id": sid, **{k: r[k] for k in ("action", "quote", "replacement", "reason")}}]}
        return {"advice": [{"action": "维持", "target_id": "", "quote": "", "replacement": "", "reason": told["其余"]}]}

    def _ripple_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        out = []
        for u in request.units:
            text, edits = u.payload["text"], []
            for n in u.payload.get("renamed") or []:
                if text.count(n["old"]) == 1:
                    edits.append({"quote": n["old"], "replacement": n["new"]})
            out.append({"unit_id": u.unit_id, "action": "改字" if edits else "不动", "edits": edits, "new_text": "",
                        "reason": "说的是同一个名字，照新定的换。" if edits else self.data["改书"]["牵连"]})
        return {"advice": out}

    def _fill_translate(self, request: Any, ctx: dict[str, Any]) -> Any:
        """拆出来、补进来的段，断在哪里事先不知道：备了的照备好的，没备的标明是仿的，记号照样留着。"""
        out = []
        for u in request.units:
            source = u.payload["source_text"]
            entry = next((e["译文"] for e in self.data["译文"] if _same(e["原文"]) == _same(source) and "{{" not in e["译文"] and "[[" not in e["译文"]), None)
            marks = "".join(m[0] for m in re.finditer(r"\[\[[注缺]:[^\[\]]+\]\]", source))
            plain = " ".join(re.sub(r"\[\[[^\[\]]+\]\]", " ", source).split())
            out.append({"segment_id": u.unit_id, "translation": entry or f"（模拟补译）{plain[:40]}{marks}", "new_names": []})
        return {"segments": out}


def _merged(decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """几条疑问说的是同一处、同一个改法，合成一条交，免得同一处改两遍。"""
    out: dict[str, dict[str, Any]] = {}
    for d in decisions:
        key = d["doubt_ids"][0] if d["action"] == "维持" else json.dumps({k: v for k, v in d.items() if k != "doubt_ids"}, sort_keys=True)
        if key in out:
            out[key]["doubt_ids"] += d["doubt_ids"]
        else:
            out[key] = d
    return list(out.values())


def load() -> TideMill:
    data = json.loads((HOME / "答案.json").read_text(encoding="utf-8"))
    pdf = bonfire_pdf.make()
    if not bonfire_pdf.SHA256 == data["PDF校验值"] == hashlib.sha256(pdf).hexdigest():
        raise ValueError("现造的 PDF 和登记的校验值不符")
    return TideMill(data, pdf, bonfire_pdf.SHA256)


BOOK = load()


def tide_mill(process: str, material: dict[str, Any]) -> Any:
    """离线服务的回调：照答案答，用量照手写的费用表报。答不出来的断开，缘故记进收件簿。"""
    from tests.offline_answers import understand

    try:
        text = BOOK.reply(understand(material))
    except Exception as exc:  # noqa: BLE001 - 模拟服务自己不许倒；缘故落盘，外面看得见
        return {"text": "", "do": "drop", "why": f"{type(exc).__name__}：{exc}"}
    return {"text": text, "fee": BOOK.fee(material["called"], material["step_no"])}
