"""工作台页面测试用的替身后台：各种情形的书一样一本，话和数都是写死的。不起命令、不建书、不发请求。不含用例。

    desk = StandIn(workbench.Shelf(夹))      # desk.asked 记下页面交来的每一个决定
只喂页面要的形状；业务对不对由各模块自己的测试管，真后台那一条在 test_workbench_browser 里走。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from xinyiju import page_images, workbench

LONG = "论一七八九年至一八一五年间北方诸港口之商船登记、水手名册与灯塔看守人往来书信中所见的地名异写及其考订（附海图九幅、名单三种）"
HOST = "api.example-relay.test"


def _model(name: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "sees_images": True, "context_tokens": 1_000_000, "max_output_tokens": 128_000, "image_tokens": 4784, "basis": "读者自己填的",
            "missing": [], "rates": None, **more}


CHECK, FILL = ({"do": "check_key", "words": "仅在本机检查", "note": "只找这条连接的钥匙，不问服务商"},
               {"do": "fill_key", "words": "在桌面窗口填写", "note": "默认仅本次使用；要存到这台电脑，得在窗口里另外选"})
REFILL, CHOOSE = {"do": "fill_key", "words": "重新填写", "note": "填好也不会自动重发"}, {"do": "choose", "words": "改选连接", "note": "改选以后也不会自动重发"}


def connections(sham: bool = False) -> list[dict[str, Any]]:
    def row(cid: str, label: str, protocol: str, host: str, state: str, status: str, steps: list[dict[str, str]], *models: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"id": cid, "label": label, "protocol": protocol, "base": f"https://{host}/v1", "host": host, "official": True, "key_state": state, "ready": state == "memory", "expired": False,
                "last_ok": None, "key_status": status, "words": status, "next": steps, "models": [{**m, "ref": f"{cid}/{m['name']}"} for m in models], **more}

    return [row("jia", "模拟服务" if sham else "甲家中转", "openai", "127.0.0.1:8931" if sham else HOST, "memory", "本机已有钥匙，仅本次使用，关掉工作台就没有了，尚未向服务商验证", [],
                _model("see-1"), _model("see-2", missing=["一次最多写多少 Token"]), official=False),
            row("anthropic", "Anthropic 官方", "anthropic", "official-one.test", "unchecked", "尚未检查这条连接", [CHECK, FILL], _model("claude-opus-5-6")),
            row("openai", "OpenAI 官方", "openai", "official-two.test", "none", "没有填钥匙", [FILL], _model("gpt-5.4")),
            row("gemini", "Google Gemini 官方", "gemini", "a-rather-long-official-name.example.test", "refused", "Google Gemini 官方说不认这把钥匙：填错了，或者已经作废（12 月 25 日，对方拒绝，不是这台电脑读不到）", [REFILL, CHOOSE], _model("gemini-3"))]


SENDS = [{"host": HOST, "label": "甲家中转", "protocol": "openai", "official": False, "models": ["see-1"]}]
PLAN = {"default": "jia/see-1", "processes": {}, "second": ""}


def book(name: str, **more: Any) -> dict[str, Any]:
    """一本办着的书，照 Desk.look 的样子。"""
    used, held, lost, tight = more.pop("money", (360_000, 80_000, 0, 10_000))
    cap = more.pop("cap", 1_240_000)
    web = {"versions": [], "current": None, "entry": None, "unfinished": False, "behind": False, "half": None, **more.pop("web", {})}
    can = {"go_on": False, "stop": False, "new_web": False, "read": bool(web["entry"]), **more.pop("can", {})}
    account = {"unit": "Token", "cap": cap, "used": used, "estimated": tight, "in_flight": held, "uncertain": lost, "committed": used + held + lost + tight,
               "left": cap - used - held - lost - tight, "expect_unsent": 500_000, "suggest_cap": 1_300_000, "items": [], "words": [], "per": 1, "usd": None}
    return {"name": name, "book_id": f"book-{name}", "folder": f"本机\\书库\\{name}", "exists": True, "jobs": [], "title": name, "working": False, "halted": False,
            "stage": "翻译", "state": "正在办", "pages": 86, "images": 86, "steps": [], "waiting": {}, "sent": "发出 41 次", "reissue_asked": 0, "moved": "",
            "pulse": {"copy": "c", "activation": 0, "seen": 1, "sent_at": 1_766_600_000, "heard_at": 1_766_600_030, "retry_at": None, "now": 1_766_600_060},
            "short_of_money": False, "money": {"settled_micros": used + tight, "reserved_micros": held, "uncertain_charged_micros": lost, "estimated_settled_micros": tight,
                                               "budget_limit_micros": cap, "remaining_micros": account["left"], "committed_micros": account["committed"]},
            "account": account, "unknown": [], "usage": None, "plan": PLAN, "sends_to": SENDS, "format": "pdf", "unit": "Token", "at_once": 4, "currency": "Token", "real": True,
            "connector": "api", "model": "jia/see-1", "missing": [], "settled": False, "broken": False, "confirm": None, "asking": False, "sheet_mark": None, "ledger_notice": "",
            "sheet": None, "new_names": [], "new_names_note": "", "web": web, "stuck": [], "can": can,
            "readable": {"ready": False, "version": None, "scope": None, "entry_exists": False}, "lacking": [], "publish": None, **more}


def step(name: str, done: int, total: int | None, failed: int = 0) -> dict[str, Any]:
    return {"name": name, "done": done, "total": total, "failed": failed, "sent": done}


WEB = {"versions": ["v0001", "v0002"], "current": "v0002", "entry": "本机\\x\\index.html"}
LOST = {"attempt": "at-77", "order": "o-9", "process": "translate", "label": "翻译", "model": "jia/see-1", "sent_at": 1_766_590_000, "age_seconds": 400, "ready": True,
        "reserved": 50_000, "again": 52_000, "can_reissue": True, "can_decline": True, "granted": False, "why_not": "", "detail": "对方断了线", "units": ["U0003"], "token": "0123456789ab", "words": "对方可能已经收费，先保留 50,000 Token。不会自动再发。"}


def books() -> dict[str, dict[str, Any]]:
    return {b["name"]: b for b in (
        book("岛屿志", title="岛屿志", stage="正式读页", working=True, steps=[step("识书", 2, 2), step("正式读页·照录", 86, 86), step("正式读页·对校", 36, 86, 1)],
             waiting={"in_flight": 2}, can={"stop": True}, jobs=[{"action": "继续", "running": True, "code": None, "said": ""}]),
        book("港口名录", title="北方港口名录", halted=True, state="停着，原因：发出去以后没有回音", unknown=[LOST, {**LOST, "attempt": "at-78", "age_seconds": 40, "ready": False, "label": "译文校对"}],
             money=(360_000, 0, 100_000, 10_000), steps=[step("翻译", 30, 44)], can={"go_on": True}),
        book("海湾里的灯", title="海湾里的灯", stage="办完了", state="办完了", web=WEB, settled=True, can={"new_web": True}, steps=[step("翻译", 9, 9), step("写注", 3, 3)],
             publish={"state": "最新", "same": True, "healthy": True, "version": "v0002", "changes": [], "half": None, "can": [], "words": ""}),
        book("补注中", title="盐道上的测绘员", stage="作注和导读", working=True, web=WEB, readable={"ready": True, "version": 3, "scope": "正文", "entry_exists": True},
             lacking=[{"what": "AI 注", "state": "在办", "done": 3, "total": 8, "words": "办到第 3 组，共 8 组"}, {"what": "导读", "state": "未到", "done": 0, "total": 1, "words": "还没有写", "can_redo": False}],
             steps=[step("写注", 3, 8)], waiting={"in_flight": 1}, can={"stop": True}),
        book("钱不够", title="无风带航行手册", halted=True, state="停着，原因：累计上限不够再发下一件", short_of_money=True, money=(1_200_000, 0, 0, 0), steps=[step("译文校对", 12, 30)], can={"go_on": True}),
        book("改过的", title="河口词典", stage="办完了", state="办完了", web={**WEB, "behind": True}, settled=True,
             publish={"state": "有改动", "same": False, "healthy": True, "version": "v0002", "changes": ["第 12 页，改了译文", "“河口”的译名", "删了一条 AI 注"], "half": None, "can": ["更新阅读版", "接着读", "带走一份"], "words": ""}),
        book("半份的", title="蜂场笔记", stage="办完了", state="办完了", web={**WEB, "half": "v0003", "unfinished": True}, settled=True, can={"go_on": True},
             publish={"state": "半份", "same": True, "healthy": False, "version": "v0002", "changes": [], "half": {"production": "p3", "version": "v0003", "same": False, "broken": "", "can": ["继续制作", "隔离这半份"], "words": ""}, "can": ["继续制作", "隔离这半份", "接着读"],
                      "words": "上一次制作 p3 停在半路，书后来又变了。接着做出来的是当时那一份；不要了就先隔离（只挪开，不删）。"}),
        book("坏了的", title="冬季植物园", stage="办完了", state="办完了", web=WEB, settled=True,
             publish={"state": "资源坏了", "same": True, "healthy": False, "version": "v0002", "changes": [], "half": None, "can": ["修复阅读版"], "words": "v0002 里头有 2 个文件和出的时候不一样，没有动它。依据都在，可以另号修一份一模一样的。"}),
        book("等着看", title="雾港志", stage="等你看开工单", state="等着你看单子", sheet="start", sheet_mark="aa", pages=8, money=(118_000, 0, 0, 0), cap=260_000, steps=[step("试读·对校", 2, 2)]),
        book("等报价", title="苔原来信", stage="等你看正式报价", state="等着你看单子", sheet="quote", sheet_mark="bb", money=(420_000, 0, 0, 0)),
    )}


def told(name: str) -> dict[str, Any]:
    """委托的几张单子：离线服务真走出来的原样 JSON，存在 fixtures/desk。"""
    return json.loads((Path(__file__).parent / "fixtures" / "desk" / f"{name}.json").read_text(encoding="utf-8"))


def _cap(view: dict[str, Any], text: str) -> None:
    if text:
        view["cap"] |= {"asked": int(text), "will_be": int(text)}


def opening(ask: dict[str, Any]) -> dict[str, Any]:
    got = told("opening")
    _cap(got, ask.get("cap") or "")
    got |= {"can_sign": bool(ask.get("cap")), "token": hashlib.sha256(json.dumps(ask, sort_keys=True).encode()).hexdigest()[:12]}
    got["trial"] = {"count": 2, "pages": [1, 2], "words": f"试第 {ask['trial_pages']} 页"}
    return got


def deal(ask: dict[str, Any]) -> dict[str, Any]:
    """改了哪一项，码就换一个；写了上限的照写的摆。"""
    got = told("deal")
    asked = {k: v for k, v in ask.items() if k not in ("what", "book", "book_id")}
    for stop, view in got["stops"].items():
        _cap(view, (asked.get("caps") or {}).get(stop, ""))
        view["token"] = hashlib.sha256(json.dumps([stop, asked], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    return got


def quoted(ask: dict[str, Any]) -> dict[str, Any]:
    got = told("quote")
    _cap(got, ask.get("cap") or "")
    got["toc"] = [{"segment_id": "U0001", "source": "Часть первая", "text": "第一部", "by": "定名", "aside": False, "page": 1, "level": 0, "whole": True},
                  {"segment_id": "U0004", "source": "Зимник", "text": "冬路", "by": "定名", "aside": False, "page": 2, "level": 1, "whole": False}]
    got["pending"] = got["held"]["没抄出来"] = [5]
    got["held"] |= {"没对校": [4], "没对校的页界": [[4, 5]]}
    got["ways"] = [{"gaps": "照做", "words": "带着已列的缺口办，成品里写明缺哪几页"}, {"gaps": "重读", "words": "只重读这些页并补定名，办完重新报价，再点头才开译"}, {"gaps": None, "words": "先停在这里"}]
    got["gaps"] = ask.get("gaps") or None
    if len(ask) > 3:
        got["through"] = None
        got["token"] = hashlib.sha256(json.dumps(ask, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    return got


PLACE = "D:" + r"\我的 书"  # 假后台说的目标位置，不是真有的地方

class StandIn(workbench.Desk):
    """看什么给什么，做什么记什么。sham 为真的时候，服务是只连本机、名叫“模拟”的那一条。"""

    def __init__(self, shelf: workbench.Shelf, *, pdf: bytes, sham: bool = False, empty: bool = False) -> None:
        super().__init__(shelf)
        self.asked: list[dict[str, Any]] = []
        self.pdf, self.sham, self.books = pdf, sham, {} if empty else books()
        self.tried, self.drafts = False, {}
        self.fault: dict[str, Any] | None = None  # 选原件没办成的那张卡
        self.places: list[Any] = []               # 选地方的窗口依次交回什么
        self.picked = {"id": "pp", "pdf": pdf, "paths": [Path("x.pdf")], "name": "The Fog Harbour Papers.pdf", "pages": page_images.open_pdf_info(pdf).page_count, "format": "pdf", "generated": False,
                       "notes": [], "names": ["The Fog Harbour Papers.pdf"], "lying": [], "seal": []}

    def rows(self) -> list[dict[str, Any]]:
        out = []
        for n, (name, b) in enumerate(self.books.items()):
            out.append({"name": name, "place": f"本机\\我的书库\\{name}", "inside": True, "book_id": b["book_id"], "title": b["title"], "last_opened": f"2026-12-{10 + n:02d} 10:00", "same_book": [], "same_title": [],
                        "notes": [], "problem": "", "missing": False,
                        "book": {"format": "pdf", "pages": b["pages"], "author": "M. Reed" if n % 2 else "В. Орлов", "source_title": "", "title": b["title"], "stage": b["stage"], "state": b["state"], "working": b["working"],
                                 "stopped": b["halted"], "by_user": False, "uncertain": len(b["unknown"]), "readable": b["readable"]["ready"], "connector": "api", "spent": 1, "cap": 2, "unit": "Token",
                                 "entry_exists": bool(b["web"]["entry"]), "current": b["web"]["current"], "webs": b["web"]["versions"], "opened_as": name, "commissions": 1, "started": ""}})
        if out:
            twin = dict(out[0], name="别处的 岛屿志", place="本机\\旧电脑\\书\\岛屿志", book_id="book-twin", same_title=["岛屿志"], last_opened=None)
            twin["book"] = dict(twin["book"], working=False, stage="办完了", state="办完了", entry_exists=True, current="v0001")
            out += [twin, dict(out[0], name="搬走的", title=LONG, book_id="book-gone", book=None, problem="文件夹不见了，可能搬走、改名或者删掉了。", missing=True, last_opened=None),
                    dict(out[0], name="旧书", title="达尔文书信选", book_id="book-old", book=None, problem="不支持的书库结构版本 2", last_opened=None)]
        return out

    def overview(self) -> dict[str, Any]:
        return {"shelf": "本机\\我的书库", "shelf_name": "我的书库", "made": True, "reselect": False, "first": False, "read_only": False, "apart": "", "usual": None, "books": list(self.books), "opening": [], "recent": [], "samples": [{"id": "s1", "name": "海港小书", "pages": 8, "quick": True}], "trial_pages": 2}

    def look(self, name: Any, book_id: Any = None) -> dict[str, Any]:
        if name not in self.books:
            raise workbench.Refused("书架上没有这本书。")
        b = self.books[name]
        return {**b, "sends_to": [{**SENDS[0], "host": "127.0.0.1:8931", "label": "模拟服务"}]} if self.sham else b

    def page_image(self, name: Any, number: int, book_id: Any = None) -> bytes:
        return page_images.draw_page(self.pdf, (number - 1) % self.picked["pages"] + 1, 900)

    def cover(self, name: Any, book_id: Any = None) -> bytes | None:
        return page_images.draw_page(self.pdf, 1, 200) if name in ("岛屿志", "海湾里的灯", "雾港志") else None

    def ask(self, ask: dict[str, Any]) -> dict[str, Any]:
        what = ask["what"]
        if what == "connections":
            found = connections(self.sham)
            return {"connections": found, "default_plan": PLAN, "processes": [{"name": "transcribe", "label": "照录", "images": True}, {"name": "translate", "label": "翻译", "images": False}],
                    "window": None, "protocols": [{"id": "openai", "label": "OpenAI"}], "picked": self.picked and {k: v for k, v in self.picked.items() if k not in ("pdf", "paths", "seal")}}
        if what == "shelf":
            return {"shelf": "本机\\我的书库", "library": "本机\\我的书库\\图书馆", "rows": self.rows()}
        if what == "suggest_trial":
            return {"pages": [1, 2], "sure": True, "why": "第 1、2 页是连着的正文，约有 3 段从头到尾都在里面", "skipped": []}
        if what == "opening_deal":
            return opening(ask)
        if what == "draft":
            return self.draft(ask)
        if what == "fit":
            return {"ok_until": "补注", "blocked": [], "risky": [], "short_of_money": [], "words": "照页数粗算，每一步都装得下；字特别密的书可能不够，读过试读页再算一次。", "space": {"ok": True, "words": "这个盘还有 212 GiB，办这本约要 0.1 GiB。"}, "largest": {}, "rows": []}
        if what == "deal":
            return quoted(ask) if self.books[ask["book"]]["sheet"] == "quote" else deal(ask)
        if what == "trial":
            return told("tried" if self.tried else "trial")
        if what == "source_fault":
            return {"fault": self.fault}
        if what == "takeaway":
            left = [{"what": "原书整页图", "id": "", "pages": [], "count": 8, "can_include": False, "words": "原书整页图 8 张"},
                    {"what": "裁图", "id": "U0021", "pages": [6], "count": 1, "can_include": True, "words": "第 6 页一张几乎占满整页的裁图，没有确认过"}]
            return {"version": "v0002", "kinds": [
                {"name": "一个网页，便于阅读", "kind": "one_file", "bytes": 4_200_000, "bytes_open": 4_200_000, "recommended": True, "contents": ["中文正文和目录", "原注 12 条", "AI 注 9 条，标明是 AI 写的", "插图 3 幅"], "left_out": left, "why_not": "", "words": "", "file": "海湾里的灯 v0002.html", "exact": False},
                {"name": "完整离线包", "kind": "zip", "bytes": 16_000_000, "bytes_open": 21_000_000, "recommended": False, "contents": ["上面那些", "原书整页图 8 张"], "left_out": [], "why_not": "", "words": "", "file": "海湾里的灯 v0002.zip", "exact": False},
                {"name": "整个文件夹", "kind": "folder", "bytes": 21_000_000, "bytes_open": 21_000_000, "recommended": False, "contents": ["和完整包一样"], "left_out": [], "why_not": "", "words": "", "file": "海湾里的灯 v0002", "exact": True}],
                "title": "海湾里的灯", "scope": "完整", "lacking": [], "needs_make": False, "problem": "", "notes": ["图里可能带着原书的字，发给别人以前自己看一眼。", "这不是书档备份，不能拿来接着办。"]}
        if what == "history":
            return {"web_versions": [{"version": v, "state": "已发布", "made": "2026-12-20 10:00", "can_open": True, "entry": f"本机\\x\\{v}\\index.html"} for v in WEB["versions"]], "profile": "# 书情\n\n一本讲港口的小书。",
                    "source_title": "The Lamp", "author": "M. Reed", "format": "pdf", "connector": "api", "granted": [], "spent": 0, "spent_on": [], "stops": [], "unit": "Token"}
        if what == "revise_versions":
            return {"versions": [{"version": v, "changes": ["第一版"], "restored_from": None, "restored_as": [], "can_restore": True, "back_to": None} for v in WEB["versions"]], "behind": False}
        if what == "account":
            return {"unit": "Token", "per": 1, "items": [{"at": 1_766_590_000, "label": "翻译", "units": ["U0001"], "model": "jia/see-1", "result": "结了", "input": 5_427, "cache_read": 0, "cache_write": 0, "output": 1_322,
                                                          "reasoning": 300, "charged": 6_749, "why": "首发", "held_because": "", "corrections": []}]}
        if what == "deals":
            return {"history": told("deal")["history"]}
        if what == "last_read":
            return {"books": {"book-海湾里的灯": {"v": "v0002", "segment": "U0009", "chapter": "第二章　潮水", "when": 1_766_600_000.0}}}
        if what == "names":
            return {"book_title": {"text": "雾港志", "by": "定名"}, "author": {"text": "马罗", "by": "定名"}, "names": [], "titles": [], "style": "", "may_change": True, "why_not": ""}
        if what == "cases":
            return {"library": "本机\\我的书库\\图书馆", "cases": []}
        if what == "case_use":
            return {"granted": [], "outside": True, "notes": ["连着外部服务的书一律不带旧案。"], "used": []}
        raise workbench.Refused(f"替身没有备“{what}”。")

    def draft(self, ask: dict[str, Any]) -> dict[str, Any]:
        """草稿只在内存里，存了就给，不核；真的那一份由 test_desk_draft、test_draft_browser 管。"""
        kept = self.drafts.get((ask.get("book") or ask.get("pdf"), ask["stage"]), {"rev": 0, "fields": None})
        return {"stage": ask["stage"], "saved_at": 1_766_600_000, "stale": [], "carried": None, "seen": None, "now": None, "rev": kept["rev"],
                "fields": kept["fields"] and {k: {"raw": v, "value": v, "bad": ""} for k, v in kept["fields"].items()}}

    def do(self, ask: dict[str, Any]) -> dict[str, Any]:
        if ask["action"] == "shelf_open":
            return {"name": ask["book"]}
        if ask["action"] in ("save_draft", "drop_draft"):
            self.drafts[ask.get("book") or ask.get("pdf"), ask["stage"]] = {"rev": ask["rev"] + 1, "fields": ask.get("fields")}
            return {"rev": ask["rev"] + 1, "saved_at": 1_766_600_000, "stale": [], "bad": {}}
        if ask["action"] == "note_sheet":
            return {"noted": True}
        self.asked.append(ask)
        if ask["action"] == "stop":
            self.books[ask["book"]].update(working=False, halted=True, state="停着，原因：你敲过停止", can={"go_on": True, "stop": False, "new_web": False, "read": False}, jobs=[])
            self.books[ask["book"]]["pulse"] = {**self.books[ask["book"]]["pulse"], "seen": 2}
        if ask["action"] == "take_place":  # 依次交回先放好的几样：空是取消，字串是不许放
            got = self.places.pop(0)
            if isinstance(got, str):
                raise workbench.Refused(got)
            return {"place": got, "said": "" if got else "没有选地方，什么都没有写。"}
        if ask["action"] == "take_away":
            return {"taken": PLACE + "\\海湾里的灯 v0002（2）.html", "id": "成1", "kind": ask["kind"], "name": "海湾里的灯 v0002（2）.html", "folder": PLACE, "form": "一个文件", "bytes": 4_100_123,
                    "size": "4,100,123 字节（3.9 MiB）", "checked": ["正文 9 段和书稿一字不差"], "left_out": [], "how": "双击就能读。", "said": "存好了。"}
        if ask["action"] in ("retry_source", "drop_source_fault"):
            self.fault = None
            return {"said": "选好了。"}
        if ask["action"] == "try_translate":
            self.tried = True
            self.books[ask["book"]]["sheet_mark"] = "ab"
        return {"book": ask.get("book")}
