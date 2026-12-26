"""离线服务照什么答：从真发出去的那几段字里认出是哪道工序、哪几件，再照一本书备好的答案交回件。不含用例。

只看报文里的字，不看程序内部的请求对象，所以请求拼漏了、图标错了页，这里就答不出来。
AnswerBook 是人写的答案；OpenBook 给没有备译文的书用：读页照备好的，译文等后面几道按原文现编一句标明是仿的话，只证明流程，不证明质量。
"""

from __future__ import annotations

import hashlib
import json
import re
from types import SimpleNamespace
from typing import Any, Callable

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from xinyiju.fake_answers import AnswerBook, NoReply
from xinyiju.models import GAP_MARKER_RE, NOTE_MARKER_RE

_PICTURE = re.compile(r"(图\d+)＝第 \d+ 页（(p\d+)）(上半页|下半页)?(整页图|要求放大的那一块|放大图)")
_KIND = {"整页图": "page_img", "要求放大的那一块": "zoom", "放大图": "rz"}
_MARK = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")


def understand(material: dict[str, Any]) -> SimpleNamespace:
    """把离线服务从报文里拆出来的字还原成一件活：工序、第几步、单位、材料；图1、图2 换回是第几页的图。"""
    if not material["process"]:
        raise NoReply("认不出这是哪道工序")
    pictures = {}
    for found in _PICTURE.finditer(material["text"]):
        label, page, half, kind = found.groups()
        pictures[label] = f"{_KIND[kind]}_{page}" + {"上半页": "_a", "下半页": "_b", None: ""}[half]
    if len(pictures) != len(material["images"]):
        raise NoReply(f"说有 {len(pictures)} 张图，实际夹了 {len(material['images'])} 张")

    def back(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: back(v) for k, v in value.items()}
        if isinstance(value, list):
            return [back(v) for v in value]
        return pictures.get(value, value) if isinstance(value, str) else value

    units = [SimpleNamespace(unit_id=u["unit_id"], payload=u["payload"]) for u in material["units"]]
    return SimpleNamespace(process_name=material["process"], step_no=material["step_no"], units=units, step_context=back(material["materials"]),
                           pictures=dict(zip(pictures.values(), material["images"])), model=material["model"], protocol=material["protocol"], system=material["system"],
                           order_id=f"tr_{units[0].unit_id}" if material["process"] == "transcribe" else "")


class OpenBook(AnswerBook):
    """只备了读页答案的书：译文、定名照原文现编，标明是仿的；校对、通读没有意见，不加注。"""

    def reply(self, request: Any) -> str:
        try:
            return super().reply(request)
        except (NoReply, KeyError):
            made = getattr(self, f"_any_{request.process_name}", None)
            if made is None:
                raise
            return json.dumps(made(request, request.step_context), ensure_ascii=False)

    @staticmethod
    def imitate(source: str) -> str:
        """仿译：记号原样留着，字换成一句仿的话加原文的头几个词，看得出是哪一段。"""
        words = " ".join(_MARK.sub(" ", source).split())
        return f"（仿译）{words[:40]}" + "".join(m.group(0) for m in _MARK.finditer(source)) + "。"

    def _any_reading_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"decisions": [{"doubt_ids": [u.unit_id], "action": "维持"} for u in request.units]}

    def _any_translate(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"segments": [{"segment_id": u.unit_id, "translation": self.imitate(u.payload["source_text"]), "new_names": []} for u in request.units]}

    def _any_naming(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"book_title": ctx["reader_title"] or "仿译的书", "author": "", "names": [], "style": "平实。",
                "titles": [{"segment_id": t["segment_id"], "translation": self.imitate(t["text"])} for t in ctx["titles"]]}

    def _any_copyedit(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"doubts": []}

    def _any_translation_review(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"decisions": [{"doubt_ids": [u.unit_id], "action": "维持"} for u in request.units]}

    def _any_read_through(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {**({"find_words": [], "read_segments": []} if request.step_no == 1 else {}), "doubts": [], "candidates": []}

    def _any_guide(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {**({"find_words": [], "read_segments": []} if request.step_no == 1 else {}), "paragraphs": ["这是一篇仿的导读，只看样子。"], "why_not": ""}

    def _any_note_audit(self, request: Any, ctx: dict[str, Any]) -> Any:
        return {"find_words": [], "read_segments": [], "decisions": [{"id": u.unit_id, "verdict": "留", "why": ""} for u in request.units]}


def block(label: str, text: str, role: str = "正文", **more: Any) -> dict[str, Any]:
    return {"label": label, "role": role, "text": text, "pos": "中部", "belongs_to": [], "note_no": "", "box": None, "head_stamp": "", "tail_stamp": "", **more}


def open_book(name: str, pages: list[list[dict[str, Any]]], seams: dict[str, Any] | None = None, **more: Any) -> OpenBook:
    """一本只备读页答案的书：每页印着哪几块由写测试的人照原件写；没写接缝的页界就是不接。"""
    ids = [f"p{n}" for n in range(1, len(pages) + 1)]
    data = {
        "识书": {"要翻": [], "交": {"title": "", "author": "", "title_page": "", "title_opinion": "", "notes": [], "troubles": [],
                               "blank_pages": [p for p, blocks in zip(ids, pages) if not blocks], "try_pages": []}},
        "观察": {f"{a}_{b}": {"seams": (seams or {}).get(f"{a}_{b}", [])} for a, b in zip(ids, ids[1:])},
        "照录": {p: {"blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []} for p, blocks in zip(ids, pages)},
        "通书": {"parts": [{"pages": ids, "use": "阅读内容", "name": "正文"}], "chapters": [], "links": [], "notes": [], "doubts": []},
        "对校": [], "读页复看": [], **more}
    return OpenBook(name, b"", hashlib.sha256(name.encode()).hexdigest(), data)


def answering(book: AnswerBook, heard: Callable[[SimpleNamespace], Any] = lambda _: None) -> Callable[[str, dict[str, Any]], Any]:
    """交给离线服务的回调。heard 每收到一件叫一次：考点用它看发来的是什么；交回 "503" 这类的，这一件就照那样坏掉。"""
    def answer(process: str, material: dict[str, Any]) -> Any:
        request = understand(material)
        fee = getattr(book, "fee", None)  # 手写了费用表的书照表报用量
        return {"text": book.reply(request), "do": heard(request) or "ok",
                **({"fee": told} if fee and (told := fee(material["called"], request.step_no)) else {})}

    return answer


def harbour(process: str, material: dict[str, Any]) -> Any:
    """单独起离线服务时用：--answers tests.offline_answers:harbour，照海港小书的回件册答。"""
    from tests.h_books import ANSWERS

    return answering(next(b for b in ANSWERS.values() if b.name == "海港小书"))(process, material)


def slow_harbour(process: str, material: dict[str, Any]) -> Any:
    """同上，每件慢两秒：走查停止、退出、关窗时用。"""
    return {**harbour(process, material), "do": "slow", "seconds": 2.0}
