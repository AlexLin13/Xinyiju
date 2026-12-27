"""自造的六页旧俄文小册子和一个模拟审者。不含用例。

原页印着什么、照录故意抄错哪几处、审者看着图会说什么，全是手写的；程序怎样收场在用例里另写预期。
回件照最后写出去的报文现拆现答：拆不出是哪一步、少了哪张图，这里就答不上来。

p1 题名；一段断在词中间接到 p2；边注“Ивановъ 1-й”；一条长注接到 p2
p2 续页；段间夹一幅图；边注“Ивановъ 2-й”，和 p1 的同姓不同人，照录把它挂到了上一段；长注的后半截，半枚章盖错了块
p3 小题名；一张表，照录漏了末一行的后半行；表上压着一枚印章；末一段没有完，隔着空白页接到 p5
p4 空白
p5 接着 p3 的那句；一处看不清；一条注
p6 图坏得抄不出来
"""

from __future__ import annotations

import json
from typing import Any

from tests import api_wires as w
from tests.offline_answers import block, understand
from tests.offline_service import take_apart
from xinyiju.page_images import encode_png_rgb
from xinyiju.sample_pdf import make_pdf

PAGES = [f"p{n}" for n in range(1, 7)]
PICTURES = {p: encode_png_rgb(bytes([40 * n, 7, 9]), 1, 1) for n, p in enumerate(PAGES, start=1)}
PDF = make_pdf([[block("b1", f"page {n}")] for n in range(1, 7)])  # 只占六页的位子，页图另用小图；底稿的字以下面的册子为准
UNREADABLE = "【此处识别不清晰】"
SECOND, LAST_ROW = "Ивановъ 2-й", "1840\t388"
CUT, REST = "Сборъ упалъ: рейдъ стоялъ подо льдомъ до апрѣля, а", "суда ждали въ открытомъ морѣ."

# 照录交来的块，错处照上面说的埋；章写成（哪一头，那一半说的是哪几个字）
COPIED: dict[str, list[dict[str, Any]]] = {
    "p1": [block("b1", "ОТЧЕТЪ О ПОРТОВЫХЪ СБОРАХЪ", "标题"),
           block("b2", "Въ портѣ служили два смотрителя.[[注:1]] Старшій велъ книгу при-", tail_stamp="книгу при-"),
           block("b3", "Ивановъ 1-й", belongs_to=["b2"], pos="左边页边"),
           block("b4", "Списокъ составленъ въ 1841 году по", "原注", note_no="1", tail_stamp="1841 году по")],
    "p2": [block("b1", "ходовъ, младшій — книгу расходовъ.", head_stamp="ходовъ, младшій"),
           block("b2", "Печать порта, рисунокъ съ подлинника.", "图", box=[0.2, 0.3, 0.8, 0.6]),
           block("b3", "Оба подписались подъ описью."),
           block("b4", SECOND, belongs_to=["b1"], pos="右边页边", head_stamp="приказу начальника"),  # 章该盖在下面那条注上；人该归 b3
           block("b5", "приказу начальника порта.", "原注")],
    "p3": [block("b1", "ТАБЛИЦА I.", "标题"),
           block("b2", f"Годъ\tСборъ\tНедоимка\n1839\t412\t7\n{LAST_ROW}", "表"),  # 末一行还印着一个 15
           block("b3", CUT),
           block("b4", "ПОРТЪ. КАНЦЕЛЯРІЯ", "略过", belongs_to=["b2"], pos="压在表上的圆印")],
    "p4": [],
    "p5": [block("b1", REST),
           block("b2", f"Ивановъ 1-й просилъ отставки въ 18{UNREADABLE} году.[[注:2]]"),
           block("b3", "См. выше, стр. 1.", "原注", note_no="2")],
}
SEAMS = {"p1_p2": [("正文", "книгу при-", "ходовъ, младшій", "去掉连字符直接接"),
                   ("原注", "1841 году по", "приказу начальника", "加一个空格接")]}
# 看着图、还没见过底本时记下的要点
NOTES = {"p1": "末行断在 при-；页底注没完", "p2": "右边注写的是 Ивановъ 2-й，对着 Оба подписались 那一行", "p3": "表末行有三格；末段没有句点",
         "p4": "本页没有字；后一页首行小写起", "p5": "18 后面两个数字糊了",
         "p6": "整页发黑，看不清有没有字，一个字也认不出"}


class Auditor:
    """照预定的回件册答；每一件收到的报文留一份，拆开的样子在 heard 里。"""

    def __init__(self, which: str) -> None:
        self.which = which
        self.wire = w.ApiWire(answer=self.answer)
        self.heard: list[Any] = []
        self.broken: Exception | None = None

    def answer(self, body: bytes) -> bytes:
        got = understand(take_apart(self.wire.sent[-1]["path"], json.loads(body)))
        got.body = body
        self.heard.append(got)
        try:
            said = getattr(self, f"_{got.process_name}")(got, got.units, got.step_context)
        except Exception as exc:
            self.broken = exc  # 在传输里抛的会被当成断线，另记一份给用例报出来
            raise
        return w.REPLY[self.which](said if isinstance(said, str) else json.dumps(said, ensure_ascii=False))

    def of(self, process: str, page: str | None = None) -> list[Any]:
        return [h for h in self.heard if h.process_name == process and page in (None, h.units[0].unit_id)]

    # --- 照册子答 ---

    def _seam_observe(self, got: Any, units: list[Any], ctx: dict[str, Any]) -> Any:
        return {"seams": [{"prev_pos": "页底", "prev_role": role, "prev_tail": tail, "next_pos": "页顶", "next_role": role, "next_head": head, "join_mode": mode}
                          for role, tail, head, mode in SEAMS.get(units[0].unit_id, [])]}

    def _transcribe(self, got: Any, units: list[Any], ctx: dict[str, Any]) -> Any:
        page = units[0].unit_id
        if page not in COPIED:
            return "整页发黑，一个字也认不出。"
        stamp = {(s["position"], s["words"]): s["stamp_id"] for s in ctx["expected_stamps"]}
        blocks = [{**b, "head_stamp": stamp.get(("head", b["head_stamp"]), ""), "tail_stamp": stamp.get(("tail", b["tail_stamp"]), "")} for b in COPIED[page]]
        return {"blocks": blocks, "blank": not blocks, "zoom_request": None, "seam_doubts": []}

    def _overview(self, got: Any, units: list[Any], ctx: dict[str, Any]) -> Any:
        said = ctx["draft_segments"]
        find = lambda words, page: next(s["segment_id"] for s in said if s["text"].startswith(words) and page in s["pages"])  # noqa: E731
        title, table = find("ОТЧЕТЪ", "p1"), find("ТАБЛИЦА", "p3")
        return {"parts": [{"first": said[0]["segment_id"], "last": said[-1]["segment_id"], "use": "阅读内容", "name": "全文"}],
                "chapters": [title], "notes": [], "doubts": [],
                "outline": [{"segment_id": table, "parent": title, "text": "", "evidence": "题名里印着表的次第，附在这一篇后面"}],
                "links": [{"segment_id": find("Ивановъ 1-й", "p1"), "other_segment_id": find("Ивановъ 1-й просилъ", "p5"), "note": "同一个人"}]}

    def _proofread(self, got: Any, units: list[Any], ctx: dict[str, Any]) -> Any:
        page = units[0].unit_id
        if got.step_no == 1:
            return {"status": "已看完", "notes": NOTES[page]}
        here = {s["segment_id"]: s for s in ctx["draft_segments"]}
        by_text = {s["text"]: s["segment_id"] for s in here.values()}

        def doubt(sid: str, quote: str, issue: str) -> dict[str, str]:
            return {"segment_id": sid, "quote": quote, "position": "这段之内", "issue": issue, "evidence": f"原书 {page}"}

        out = []
        if page == "p2" and [here[x]["text"] for x in here[by_text[SECOND]]["belongs_to"]] != ["Оба подписались подъ описью."]:
            out.append(doubt(by_text[SECOND], SECOND, "同姓的是两个人，这一个边注归错了段"))
        if page == "p3":
            table = next(s for s in here.values() if s["role"] == "表")
            if table["text"].endswith(LAST_ROW):
                out.append(doubt(table["segment_id"], LAST_ROW, "末一行漏了后半行"))
            if CUT in by_text:
                out.append(doubt(by_text[CUT], "апрѣля, а", "这一段隔着空白页接到后面"))
        return {"doubts": out}

    def _reading_review(self, got: Any, units: list[Any], ctx: dict[str, Any]) -> Any:
        by_text = {s["text"]: s["segment_id"] for s in ctx["draft_segments"]}

        def decide(told: dict[str, Any]) -> dict[str, Any]:
            issue = told["issue"]
            if "归错了段" in issue:
                return {"action": "改归属", "target_unit_id": by_text[SECOND], "new_belongs_to": [by_text["Оба подписались подъ описью."]]}
            if "漏了后半行" in issue:
                return {"action": "改字", "target_unit_id": told["segment_id"], "quote": LAST_ROW, "replacement": f"{LAST_ROW}\t15"}
            if "隔着空白页" in issue:
                return {"action": "改接续", "target_unit_id": by_text[CUT], "merge_next_unit_id": by_text[REST], "new_join_mode": "加一个空格接"}
            if told.get("seam_id"):
                return {"action": "改接续", "target_seam_id": told["seam_id"], "new_join_mode": "加一个空格接"}
            if "ПОРТЪ. КАНЦЕЛЯРІЯ" in issue or "缺少印刷注号" in issue:  # 印章不是正文；那一条是前一页长注的后半截，本来就没印注号
                return {"action": "维持"}
            if "识别不清晰" in issue:
                return {"action": "仍拿不准"}
            raise AssertionError(f"册子里没有这条疑问：{issue}")

        return {"decisions": [{"doubt_ids": [u.unit_id], **decide(u.payload)} for u in units]}
