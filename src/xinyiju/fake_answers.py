"""分阶段办的样书用的模拟回件：按原文内容对号，不按段号、单号。

读者定试读几页、正式办到哪一页，段号、骑缝号、疑问号都跟着变，照号备件备不过来。所以每本样书备一份回件册，
收到请求先看发来的材料：页照页号认，段照原文认，疑问照引的话认。对得上的才交，对不上就在受理以前停下说缺什么，绝不现编。
外账、慢回、查回、认书这些都沿用 fake_book 的假连接。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .connector import ConnectorRequest
from .deepseek import names_from_wire
from .fake_book import INDEX_NAME, CatalogError, CatalogFakeConnector, CatalogItem, _dumps, _fill, _need, _read_checked
from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .sample_pdf import make_pdf

EDIT_ANSWERS, EDIT_KEY = "改书.json", "改书"  # 交付以后改书的回件单独一个文件，每本样书备一两例
NAME_OPEN, NAME_CLOSE = "{{", "}}"  # 译文里写成 {{原名}} 的，照发来的译名表填


class NoReply(Exception):
    """回件册里没有这一件；话里说缺哪一样。"""


def shape(text: str) -> str:
    """注号、缺口号每次发的不一样，认段时不看号，只看那里有一个。"""
    return GAP_MARKER_RE.sub("[[缺]]", NOTE_MARKER_RE.sub("[[注]]", text))


def shape_key(text: str) -> str:
    return hashlib.sha256(shape(text).encode("utf-8")).hexdigest()


def _once(segments: list[dict[str, Any]], quote: str) -> str | None:
    """正好有一段正好印着一次这句话，交回段号。"""
    found = [s["segment_id"] for s in segments if s["text"].count(quote) == 1]
    return found[0] if len(found) == 1 else None


def _starting(segments: list[dict[str, Any]], words: str) -> str | None:
    found = [s["segment_id"] for s in segments if s["text"].startswith(words)]
    return found[0] if len(found) == 1 else None


@dataclass(frozen=True)
class AnswerBook:
    """一本样书备好的全部回件。"""

    name: str
    pdf: bytes
    pdf_sha256: str
    data: dict[str, Any]
    only_resume: bool = False  # 换下来的旧样书：只供先前开了没办完的书接着办，不再开新的

    def reply(self, request: ConnectorRequest) -> str:
        answer = getattr(self, f"_{request.process_name}", None)
        if answer is None:
            raise NoReply(f"没有备{request.process_name}这道工序的回件")
        ctx = request.step_context or {}
        if "glossary" in ctx:  # 从报文里拆出来的，译名表可能是省着写的那一种
            ctx = {**ctx, "glossary": names_from_wire(ctx["glossary"])}
        made = answer(request, ctx)
        return made if isinstance(made, str) else _dumps(made)

    # --- 识书、读页 ---

    def _scout(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        prepared = self.data["识书"]
        if request.step_no == 1:
            shown = {p["page_id"] for p in ctx["pages_shown"]}
            return {"want_pages": [p for p in prepared["要翻"] if p in ctx["all_pages"] and p not in shown]}
        seen = {p["page_id"] for key in ("pages_shown", "more_pages", "last_pages") for p in ctx.get(key) or []}
        got = dict(prepared["交"])
        for field in ("notes", "troubles"):
            got[field] = [n for n in got[field] if set(n["pages"]) <= seen]
        got["blank_pages"] = [p for p in got["blank_pages"] if p in seen]
        got["try_pages"] = [t for t in got["try_pages"] if t["page_id"] in ctx["all_pages"]]
        if got["title_page"] not in seen:
            got.update(title="", author="", title_page="")
        if not ctx["reader_title"]:
            got["title_opinion"] = ""
        return {"want_pages": [], **got} if request.step_no == 2 else got

    def _seam_observe(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        return self._by_page("观察", request.units[0].unit_id)

    def _transcribe(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """照录是照整本一趟备的，半章号照这次发来的换；几枚对不上就不交。备了“交不好的”，那张单子怎么派都交坏件。"""
        if request.order_id in self.data.get("交不好的", []):
            return "这一页我抄不出来。"
        page = json.loads(_dumps(self._by_page("照录", request.units[0].unit_id)))
        for field, position in (("head_stamp", "head"), ("tail_stamp", "tail")):
            given = sorted(s["stamp_id"] for s in ctx["expected_stamps"] if s["position"] == position)
            marked = sorted((b for b in page["blocks"] if b[field]), key=lambda b: b[field])
            if len(given) != len(marked):
                raise NoReply(f"第 {request.units[0].unit_id} 页备的半章是 {len(marked)} 枚，这次发来 {len(given)} 枚")
            for block, stamp in zip(marked, given):
                block[field] = stamp
        return page

    def _by_page(self, table: str, key: str) -> Any:
        if key not in self.data[table]:
            raise NoReply(f"{table}没有备 {key}")
        return self.data[table][key]

    def _proofread(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        if request.step_no == 1:
            return {"status": "已看完", "notes": ""}
        return {"doubts": [d for _, d in self._doubts("对校", ctx["draft_segments"], request.units[0].unit_id)]}

    def _doubts(self, table: str, segments: list[dict[str, Any]], page: str | None) -> list[tuple[str, dict[str, Any]]]:
        """备好的疑问里，这一页的、现在的底本还没改掉的那几条。"""
        out = []
        for item in self.data[table] if table == "对校" else self.data[table]["doubts"]:
            if page is not None and item["page_id"] != page:
                continue
            if any(item["除非已有"] in s["text"] for s in segments) if "除非已有" in item else False:
                continue
            sid = _starting(segments, item["段"]) if "段" in item else _once(segments, item["quote"])
            if sid is not None:
                out.append((item["page_id"], {"segment_id": sid, **{
                    k: item[k] for k in ("quote", "position", "issue", "evidence")}}))
        return out

    def _reading_review(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        segments, groups = ctx["draft_segments"], {}
        for unit in request.units:
            told = unit.payload
            for n, rule in enumerate(self.data["读页复看"]):
                if rule.get("quote含", "") in told.get("quote", "") and rule.get("issue含", "") in told["issue"]:
                    groups.setdefault((n, told.get("segment_id")), []).append(unit.unit_id)
                    break
            else:
                raise NoReply(f"读页复看没有备这条疑问：{told['issue']}")
        decisions = []
        for (n, sid), ids in groups.items():
            rule = self.data["读页复看"][n]
            made = {"doubt_ids": ids, "action": rule["action"], **rule.get("填", {})}
            if rule["action"] == "改字":
                made["target_unit_id"] = _once(segments, rule["填"]["quote"]) or sid
            if "插在" in rule:
                made["insert_after_unit_id"] = _starting(segments, rule["插在"]) or "__START__"
                here = ctx["page_images"].index(f"page_img_{rule['印在']}") if f"page_img_{rule['印在']}" in ctx["page_images"] else -1
                if here < 0:
                    raise NoReply(f"要插的那段印在 {rule['印在']}，这次没有给这一页")
                made["insert_page"] = ("本页", "后一页")[here]
            decisions.append(made)
        return {"decisions": decisions}

    def _overview(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        prepared, segments = self.data["通书"], ctx["draft_segments"]
        where = {p: part for part in prepared["parts"] for p in part["pages"]}
        parts: list[dict[str, Any]] = []
        last = None
        for s in segments:
            part = where.get(s["pages"][0])
            if part is None:
                raise NoReply(f"通书没有备第 {s['pages'][0]} 页归哪一部分")
            if part is not last:
                parts.append({"first": s["segment_id"], "last": s["segment_id"], "use": part["use"], "name": part["name"]})
                last = part
            parts[-1]["last"] = s["segment_id"]
        links = []
        for link in prepared["links"]:
            a, b = _starting(segments, link["段"]), _starting(segments, link["另一段"])
            if a and b:
                links.append({"segment_id": a, "other_segment_id": b, "note": link["note"]})
        given = {p["page_id"] for p in ctx["book_pages"]}
        chapters = [sid for words in prepared["chapters"] if (sid := _starting(segments, words)) is not None]
        outline = []
        for row in prepared.get("outline", []):
            sid, up = _starting(segments, row["段"]), _starting(segments, row["归"]) if row["归"] else ""
            if sid is not None and up is not None:
                outline.append({"segment_id": sid, "parent": up, "text": row.get("题名", ""), "evidence": row["依据"]})
        return {"parts": parts, "chapters": chapters, "outline": outline, "links": links, "notes": [n for n in prepared["notes"] if set(n["pages"]) <= given],
                "doubts": [{"page_id": p, **d} for p, d in self._doubts("通书", segments, None) if p in given]}

    # --- 定名、翻译 ---

    def _naming(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        prepared = self.data["定名"]
        titles = []
        for t in ctx["titles"]:
            entry = prepared["titles"].get(shape(t["text"]))
            if entry is None:
                raise NoReply(f"题名没有备译法：{t['text']}")
            titles.append({"segment_id": t["segment_id"], "translation": _put_back(entry, t["text"], {})})
        taken = {n["source"] for key in ("fixed_names", "known_names") for n in ctx[key]}
        whole = "\n".join(s["text"] for s in ctx["draft_segments"])
        return {"book_title": ctx["reader_title"] or prepared["book_title"], "author": prepared["author"], "titles": titles,
                "names": [n for n in prepared["names"] if n["source"] in whole and n["source"] not in taken],
                "style": prepared["style"]}

    def _translate(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        names = {n["source"]: n["translation"] for n in ctx.get("glossary") or []}
        out = []
        for unit in request.units:
            table = "重译" if "previous_translation" in unit.payload else "译文"
            source = unit.payload["source_text"]
            entry = next((e for e in self.data[table] if e["原文"] == shape_key(source)), None)
            if entry is None:
                raise NoReply(f"{table}没有备段 {unit.unit_id}：{source[:20]}……")
            out.append({"segment_id": unit.unit_id, "translation": _put_back(entry, source, names),
                        "new_names": [
                            {k: n[k] for k in ("source", "translation")} for n in entry.get("新名字", [])
                            if n["source"] not in names or n.get("同名")]})
        return {"segments": out}

    def _copyedit(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """译名疑问备在“译名疑问”里，照作证的原文认是哪一段；单子上没有要的不交。"""
        doubts = [{"segment_id": u.unit_id, "quote": item["quote"], "issue": item["issue"]}
                  for u in request.units for item in self.data["校对"] if u.payload["translation"].count(item["quote"]) == 1]
        if not ctx.get("name_doubts_wanted"):
            return {"doubts": doubts, "name_doubts": []}
        return {"doubts": doubts, "name_doubts": [
            {"segment_id": u.unit_id, "quote": "", **{k: item[k] for k in ("source", "scope", "source_quote", "why")}}
            for u in request.units for item in self.data.get("译名疑问", []) if item["在"] in u.payload["source_text"]]}

    def _translation_review(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        decisions = []
        for unit in request.units:
            if unit.payload["issue"].startswith("译名改了："):
                decisions.append(self._renamed(unit))
                continue
            rule = next((r for r in self.data["译文复看"] if r["quote"] == unit.payload.get("quote")), None)
            if rule is None:
                raise NoReply(f"译文复看没有备这条疑问：{unit.payload['issue']}")
            made = {"doubt_ids": [unit.unit_id], "action": rule["action"]}
            if rule["action"] != "维持":
                made["segment_id"] = unit.payload["segment_id"]
            if rule["action"] == "改字":
                made.update(quote=rule["quote"], replacement=rule["replacement"])
            decisions.append(made)
        return {"decisions": decisions}

    # --- 注释、导读：候选照引的译文认，段照原文认，题照问的话认 ---

    def _made(self, name: str) -> Any:
        if name not in self.data:
            raise NoReply(f"没有备{name}的回件")
        return self.data[name]

    def _note_plan(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        prepared = self._made("统筹")
        sources = [{"segment_id": s["segment_id"], "text": s["source_text"]} for s in ctx["segments"] + ctx["original_notes"]]
        asked = {"find_words": [], "read_segments": []} if request.step_no == 1 else {}
        if request.step_no == 1 and "先查" in prepared:
            read = [_starting(sources, words) for words in prepared["先查"]["段"]]
            return {"find_words": prepared["先查"]["find_words"], "read_segments": [x for x in read if x], "topics": [], "skipped": []}
        left, topics = {c["candidate_id"]: c for c in ctx["candidates"]}, []
        for topic in prepared["题目"]:
            mine = [cid for cid, c in left.items() if c["quote"] in topic["候选含"]]
            sid = _starting(sources, topic["段"])
            if mine and sid is not None:
                needs = [_starting(sources, words) for words in topic["needs段"]]
                topics.append({"candidate_ids": mine, "segment_id": sid, "needs": [n for n in needs if n],
                               **{k: topic[k] for k in ("quote", "question", "misread", "avoid")}})
                left = {cid: c for cid, c in left.items() if cid not in mine}
        return {**asked, "topics": topics, "skipped": [
            {"candidate_id": cid, "why": next((x["why"] for x in prepared["不注"] if x["候选含"] == c["quote"]), prepared["其余"])}
            for cid, c in left.items()]}

    def _note_window(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """分窗统筹照同一册“统筹”办：题目前面的窗定过的并进去，没定过的出新题；段不在这一窗里的先不注。"""
        prepared, sources = self._made("统筹"), [{"segment_id": s["segment_id"], "text": s["source_text"]} for s in ctx["segments"] + ctx["original_notes"]]
        left, old = {c["candidate_id"]: c for c in ctx["candidates"]}, {t["question"]: t["topic_id"] for t in ctx["old_topics"]}
        topics, joined, number = [], [], int(ctx["first_new_topic"][1:])
        for topic in prepared["题目"]:
            mine = [cid for cid, c in left.items() if c["quote"] in topic["候选含"]]
            sid = _starting(sources, topic["段"])
            if mine and topic["question"] in old:
                joined += [{"candidate_id": cid, "topic_id": old[topic["question"]]} for cid in mine]
            elif mine and sid is not None:
                needs = [n for words in topic["needs段"] if (n := _starting(sources, words))]
                topics.append({"topic_id": f"J{number:04d}", "candidate_ids": mine, "segment_id": sid, "needs": needs, "names": [], "covers": "",
                               **{k: topic[k] for k in ("quote", "question", "misread", "avoid")}})
                number += 1
            else:
                continue
            left = {cid: c for cid, c in left.items() if cid not in mine}
        asked = {"find_words": [], "read_segments": [], "look_back": []} if request.step_no == 1 else {}
        return {**asked, "topics": topics, "joined": joined, "changed": [], "merged": [], "dropped": [], "unsettled": [],
                "whole_checked": ctx["last_window"], "skipped": [
                    {"candidate_id": cid, "why": next((x["why"] for x in prepared["不注"] if x["候选含"] == c["quote"]), prepared["其余"])}
                    for cid, c in left.items()]}

    def _note_write(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        notes = []
        for unit in request.units:
            entry = next((x for x in self._made("写注") if x["question"] == unit.payload["question"]), None)
            if entry is None:
                raise NoReply(f"写注没有备这道题：{unit.payload['question']}")
            notes.append({"topic_id": unit.unit_id, "text": entry["text"], "why_not": entry["why_not"]})
        return {"notes": notes}

    def _guide(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        prepared = self._made("导读")
        if request.step_no == 1 and "先查" in prepared:
            return {"find_words": prepared["先查"]["find_words"], "read_segments": [], "paragraphs": [], "why_not": ""}
        asked = {"find_words": [], "read_segments": []} if request.step_no == 1 else {}
        return {**asked, "paragraphs": prepared["paragraphs"], "why_not": prepared["why_not"]}

    def _note_audit(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """备了要删的删，别的都写明“留”。"""
        prepared, decisions = self._made("复审"), []
        for unit in request.units:
            if unit.unit_id == "guide":
                told = prepared.get("导读", {"verdict": "留", "why": ""})
                decisions.append({"id": "guide", **told, **({"still_coherent": True} if told["verdict"] == "删段" else {})})
                continue
            gone = next((x["why"] for x in prepared["删"] if x["text含"] in unit.payload["text"]), None)
            decisions.append({"id": unit.unit_id, "verdict": "留" if gone is None else "删", "why": gone or ""})
        return {"find_words": [], "read_segments": [], "decisions": decisions}


    # --- 归并译名、改名复看、通读 ---

    def _name_merge(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """照备好的归法；表里已经有那一条、或者读者定过同一个原名的，照抄表里的。校对疑的那几行照“译名裁定”，没备的维持。"""
        out = []
        for unit in request.units:
            if "doubt" in unit.payload:
                ruled = next((r["translation"] for r in self.data.get("译名裁定", []) if r["source"] == unit.payload["source"]), unit.payload["translation"])
                out.append({"item_id": unit.unit_id, "source": unit.payload["source"], "translation": ruled, "scope": unit.payload["scope"]})
                continue
            told = [unit.payload["source"], unit.payload["translation"]]
            rule = next((r for r in self.data["归并"] if r["报"] == told), None)
            if rule is None:
                raise NoReply(f"归并没有备这个新名字：{' → '.join(told)}")
            to = rule["归到"]
            known = [g for g in ctx["glossary"] if g["source"] == to["source"]
                     and (g["scope"] == to["scope"] or g["by"] == "读者" and g["scope"] == "")]
            out.append({"item_id": unit.unit_id, **{k: (known or [to])[0][k] for k in ("source", "translation", "scope")}})
        return {"names": out}

    def _renamed(self, unit: Any) -> dict[str, Any]:
        """备了“维持”的那几处不动，其余照问的话里写的新译法改那一处。"""
        quote, issue = unit.payload["quote"], unit.payload["issue"]
        old, new = re.search("“([^”]*)”说的如果就是它", issue).group(1), re.search("现在译作“([^”]*)”", issue).group(1)
        nth = int(m.group(1)) if (m := re.search(r"第 (\d+) 处“", issue)) else 1
        at = [m.start() for m in re.finditer(re.escape(old), quote)][nth - 1]
        for rule in self.data["改名复看"]:
            if (start := quote.find(rule["含"])) >= 0 and start <= at < start + len(rule["含"]):
                return {"doubt_ids": [unit.unit_id], "action": rule["action"]}
        return {"doubt_ids": [unit.unit_id], "action": "改字", "segment_id": unit.payload["segment_id"], "quote": quote,
                "replacement": quote[:at] + new + quote[at + len(old):]}

    def _read_through(self, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
        """备好的疑问和候选里，这一份看得到的那几条；要对着别处才看得出的，那一处不在这一份里就提不出来。"""
        segments = [{"segment_id": s["segment_id"], "text": s["translation"]} for s in ctx["reading_segments"]]
        ask = {"find_words": [], "read_segments": []} if request.step_no == 1 else {}
        if request.step_no == 1 and ctx.get("chapters"):
            wanted = [x for x in self.data["通读"].get("先查", []) if _once(segments, x["读到"]) is not None]
            if wanted:
                return {"find_words": [w for x in wanted for w in x["找"]], "read_segments": [], "doubts": [], "candidates": []}
        whole = "\n".join(s["text"] for s in [*segments, *ctx.get("looked_up", [])])

        def seen(rows: list[dict[str, Any]], *fields: str) -> list[dict[str, Any]]:
            return [{"segment_id": sid, **{k: row[k] for k in ("quote", *fields)}} for row in rows
                    if row.get("要看到", "") in whole and (sid := _once(segments, row["quote"])) is not None]

        return {**ask, "doubts": seen(self.data["通读"]["doubts"], "issue"),
                "candidates": seen(self.data["注释候选"], "stuck", "misread", "covered") if ctx["notes_wanted"] else []}


def _put_back(entry: dict[str, Any], source: str, names: dict[str, str]) -> str:
    """把备好的译文里的记号换成这次原文里同一位置的那一个，再填译名。"""
    text = entry["译文"]
    for kind, pattern in (("注", NOTE_MARKER_RE), ("缺", GAP_MARKER_RE)):
        now = pattern.findall(source)
        was = entry.get(kind, [])
        if len(was) != len(now):
            raise NoReply(f"备的译文里{kind}的记号是 {len(was)} 个，原文是 {len(now)} 个")
        swap = dict(zip(was, now))
        text = pattern.sub(lambda m: f"[[{kind}:{swap.get(m.group(1), m.group(1))}]]", text)
    for name in entry.get("译名", []):
        text = text.replace(f"{NAME_OPEN}{name}{NAME_CLOSE}", names.get(name, entry.get("没定就译", {}).get(name, name)))
    return text


# --- 读回件册 ---


def load_answers(folder: Path) -> dict[str, AnswerBook]:
    """读一个文件夹里登记的每一本，核引用的材料都在、校验值都对。交回 PDF 校验值 → 回件册。"""
    base = Path(folder)
    try:
        index = json.loads((base / INDEX_NAME).read_text(encoding="utf-8"))
        retired = index.get("续办", [])
        books = [(json.loads((base / name).read_text(encoding="utf-8")), name in retired) for name in [*index["样书"], *retired]]
    except (OSError, ValueError, KeyError) as exc:
        raise CatalogError(f"分阶段样书的回件册读不出来：{exc}") from exc
    out = {}
    for book, only_resume in books:
        files = {}
        for name, entry in book["文件"].items():
            files[name] = json.loads(_read_checked(base, entry, f"文件“{name}”").decode("utf-8"))
        data = {k: _fill(files, v, f"样书“{book['名称']}”") for k, v in book.items() if k not in ("文件", "PDF")}
        if "版面" in book["PDF"]:
            pdf = make_pdf(book["PDF"]["版面"])
            _need(hashlib.sha256(pdf).hexdigest() == book["PDF"]["sha256"], f"现造的样书和登记的校验值不符：{book['名称']}")
        else:
            pdf = _read_checked(base, book["PDF"], "样书原件")
        found = AnswerBook(book["名称"], pdf, hashlib.sha256(pdf).hexdigest(), data, only_resume)
        _need(found.pdf_sha256 not in out, f"样书登记重了：{book['名称']}")
        out[found.pdf_sha256] = found
    if (path := base / EDIT_ANSWERS).is_file():
        for name, made in json.loads(path.read_text(encoding="utf-8")).items():
            next(b for b in out.values() if b.name == name).data[EDIT_KEY] = made
    return out


class AnsweringConnector(CatalogFakeConnector):
    """分阶段样书的假连接。catalog 给的是 load_answers 的结果；认了书才知道用哪一本。"""

    book: AnswerBook | None = None

    def twin(self, store: Any) -> "AnsweringConnector":
        made = super().twin(store)
        made.book = self.book
        return made

    def bind_book(self, store: Any, *, record: bool = True) -> None:
        super().bind_book(store, record=record)
        shas = {o.sha256 for o in store.list_originals()}
        self.book = next((b for sha, b in self.catalog.items() if sha in shas), None)

    def _find(self, request: ConnectorRequest, unit_ids: list[str], send_no: int) -> CatalogItem | str:
        try:
            if self.book is None:
                raise NoReply("没有给这本书备回件")
            text = self.book.reply(request)
        except NoReply as exc:
            return str(exc)
        return CatalogItem(request.process_name, request.order_id, request.round_no, request.step_no,
                           frozenset(unit_ids), frozenset({send_no}), text)


# --- 交付以后改书：只收备好的问题，备件在 改书.json ---


def _edits(book: AnswerBook, table: str) -> Any:
    if table not in book.data.get(EDIT_KEY, {}):
        raise NoReply(f"没有备{table}的回件")
    return book.data[EDIT_KEY][table]


def _fix_review(book: AnswerBook, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
    """段照原文开头认，问题照里面有没有那几个字认。引的话里的 {缺} 换成这次那一段里同一个位置的缺口记号。"""
    (unit,) = request.units
    shown = {s["segment_id"]: s for s in ctx["segments"]}
    source = shown[unit.payload["segment_id"]]["source_text"]
    rule = next((r for r in _edits(book, "查错") if source.startswith(r["段"]) and r["问含"] in unit.payload["issue"]), None)
    if rule is None:
        raise NoReply(f"查错没有备这个问题：{unit.payload['issue']}")
    advice = []
    for a in rule["建议"]:
        text = shown[unit.payload["segment_id"]]["source_text" if a["action"] == "改原文" else "translation"]
        gaps = [m.group(0) for m in GAP_MARKER_RE.finditer(text)]
        target = {"维持": "", "改注": None, "删注": None}.get(a["action"], unit.payload["segment_id"])
        if target is None:
            target = next((n["note_id"] for n in ctx["ai_notes"] if a["注含"] in n["text"]), "")
        advice.append({"action": a["action"], "target_id": target, "quote": a.get("quote", "").replace("{缺}", gaps[0] if gaps else ""),
                       "replacement": a.get("replacement", ""), "reason": a["reason"]})
    return {"advice": advice}


def _ripple_review(book: AnswerBook, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
    """改译名的，字对得上就换；改原文的照备好的认：现在的原文里有没有那几个字、为什么找到它。"""
    advice = []
    for unit in request.units:
        told = unit.payload
        olds = {n["old"]: n["new"] for n in told["renamed"]} if told["old_source"] == told["new_source"] else {}
        rule = next((r for r in _edits(book, "牵连") if r.get("新原文含", "") in told["new_source"] and r.get("因为含", "") in told["why"]
                     and r.get("译文含", "") in told["text"] and ("旧译名" in r) == bool(olds) and r.get("旧译名") in (None, *olds)), None)
        if rule is None:
            raise NoReply(f"牵连没有备这一处：{told['text'][:20]}……（{told['why']}）")
        edits = [{"quote": old, "replacement": new} for old, new in olds.items()] if rule["action"] == "改字" and olds else rule.get("edits", [])
        advice.append({"unit_id": unit.unit_id, "action": rule["action"], "edits": edits, "new_text": rule.get("译文", ""), "reason": rule["reason"]})
    return {"advice": advice}


def _fill_translate(book: AnswerBook, request: ConnectorRequest, ctx: dict[str, Any]) -> Any:
    out = []
    for unit in request.units:
        entry = next((e for e in _edits(book, "补译") if e["原文"] == unit.payload["source_text"].strip()), None)
        if entry is None:
            raise NoReply(f"补译没有备这一段：{unit.payload['source_text'][:20]}……")
        out.append({"segment_id": unit.unit_id, "translation": entry["译文"], "new_names": []})
    return {"segments": out}


AnswerBook._fix_review, AnswerBook._ripple_review, AnswerBook._fill_translate = _fix_review, _ripple_review, _fill_translate  # type: ignore[attr-defined]
