"""工作台页面测试用的替身后台：各种情形的书一样一本，话和数都是写死的。不起命令、不建书、不发请求。不含用例。

    desk = StandIn(workbench.Shelf(夹))      # desk.asked 记下页面交来的每一个决定，desk.wire 是照清单真“发出去”的单号
    desk.put(two_lost())                     # 另摆一本：two_lost 两件待处理，mixed 普通、已批准、待处理、已暂留各有
    desk.drift += 1                          # 看过清单以后情形又变：拿着旧清单来继续的一件不发
    desk.finish("书", ok=False)              # 正在做的阅读版收场：做成或者没做成
    desk.held["词"] = threading.Event()      # 搜这个词的先卡住不回；desk.bad 里的词说读不出来
    desk.changed("书")                       # 签过的资料、价后来变了
    desk.two_readings()                      # 点选的 TXT 有两种读法，要读者选
    desk.guard = lacking_price()             # 金额保护开不成：缺价、型号不支持
只喂页面要的形状；业务对不对由各模块自己的测试管，真后台那一条在 test_workbench_browser 里走。
"""

from __future__ import annotations

import hashlib
import itertools
import json
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Any

from xinyiju import page_images, workbench

LONG = "论一七八九年至一八一五年间北方诸港口之商船登记、水手名册与灯塔看守人往来书信中所见的地名异写及其考订（附海图九幅、名单三种）"
HOST = "api.example-relay.test"


def _model(name: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "sees_images": True, "context_tokens": 1_000_000, "max_output_tokens": 128_000, "image_tokens": 4784, "basis": "读者自己填的",
            "missing": [], "rates": None, "price_gaps": [], **more}


CHECK, FILL = ({"do": "check_key", "words": "仅在本机检查", "note": "只在本机查找这条连接的 API 密钥，不联系服务商"},
               {"do": "fill_key", "words": "在桌面窗口填写", "note": "默认仅本次使用；要存到这台电脑，得在窗口里另外选"})
REFILL, CHOOSE = {"do": "fill_key", "words": "重新填写", "note": "填好也不会自动重发"}, {"do": "choose", "words": "改选连接", "note": "改选以后也不会自动重发"}


def connections(sham: bool = False) -> list[dict[str, Any]]:
    def row(cid: str, label: str, protocol: str, host: str, state: str, status: str, steps: list[dict[str, str]], *models: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"id": cid, "label": label, "protocol": protocol, "base": f"https://{host}/v1", "host": host, "official": True, "key_state": state, "ready": state == "memory", "expired": False,
                "last_ok": None, "key_status": status, "words": status, "next": steps, "models": [{**m, "ref": f"{cid}/{m['name']}"} for m in models], **more}

    return [row("jia", "模拟服务" if sham else "甲家中转", "openai", "127.0.0.1:8931" if sham else HOST, "memory", "本机已有 API 密钥，仅本次使用，关掉工作台就没有了，尚未向服务商验证", [],
                _model("see-1"), _model("see-2", missing=["一次最多写多少 Token"]), official=False),
            row("anthropic", "Anthropic 官方", "anthropic", "official-one.test", "unchecked", "尚未检查这条连接", [CHECK, FILL], _model("claude-opus-5-6")),
            row("openai", "OpenAI 官方", "openai", "official-two.test", "none", "没有填写 API 密钥", [FILL], _model("gpt-5.4")),
            row("gemini", "Google Gemini 官方", "gemini", "a-rather-long-official-name.example.test", "refused", "Google Gemini 官方说不接受这个 API 密钥：填错了，或者已经作废（12 月 25 日，对方拒绝，不是这台电脑读不到）", [REFILL, CHOOSE], _model("gemini-3"))]


SENDS = [{"host": HOST, "label": "甲家中转", "protocol": "openai", "official": False, "models": ["see-1"]}]
PLAN = {"default": "jia/see-1", "processes": {}, "second": ""}


def book(name: str, **more: Any) -> dict[str, Any]:
    """一本办着的书，照 Desk.look 的样子。tally 不写就照各步和没有回音的几件现算，见 tally。"""
    used, held, lost, tight = more.pop("money", (360_000, 80_000, 0, 10_000))
    cap = more.pop("cap", 1_240_000)
    web = {"versions": [], "current": None, "entry": None, "unfinished": False, "behind": False, "half": None, **more.pop("web", {})}
    can = {"go_on": False, "stop": False, "new_web": False, "read": bool(web["entry"]), **more.pop("can", {})}
    account = {"unit": "Token", "cap": cap, "used": used, "estimated": tight, "in_flight": held, "uncertain": lost, "committed": used + held + lost + tight,
               "left": cap - used - held - lost - tight, "expect_unsent": 500_000, "suggest_cap": 1_300_000, "items": [], "words": [], "per": 1, "usd": None}
    going = next((s for s in more.get("steps", ()) if s["total"] is None or s["done"] < s["total"]), None)
    task = {"round": more["steps"].index(going) + 1, "name": going["name"].split("·")[-1], "sent_at": 1_766_600_000, "heard_at": 1_766_600_030} if going else None
    return {"name": name, "book_id": f"book-{name}", "folder": f"本机\\书库\\{name}", "exists": True, "jobs": [], "title": name, "working": False, "halted": False,
            "stage": "翻译", "state": "正在办", "pages": 86, "images": 86, "steps": [], "waiting": {}, "sent": "发出 41 次", "reissue_asked": 0, "moved": "",
            "pulse": {"copy": "c", "activation": 0, "seen": 1, "sent_at": 1_766_600_000, "heard_at": 1_766_600_030, "retry_at": None, "now": 1_766_600_060, "task": task},
            "short_of_money": False, "money": {"settled_micros": used + tight, "reserved_micros": held, "uncertain_charged_micros": lost, "estimated_settled_micros": tight,
                                               "budget_limit_micros": cap, "remaining_micros": account["left"], "committed_micros": account["committed"]},
            "account": account, "unknown": [], "tally": None, "changes": [], "reissue_kept": 0, "left": [], "tried": None, "blocked": "", "usage": None, "plan": PLAN, "sends_to": SENDS, "format": "pdf", "unit": "Token", "at_once": 4, "currency": "Token", "real": True,
            "connector": "api", "model": "jia/see-1", "missing": [], "settled": False, "broken": False, "confirm": None, "asking": False, "sheet_mark": None, "ledger_notice": "",
            "sheet": None, "new_names": [], "new_names_note": "", "web": web, "stuck": [], "can": can,
            "readable": {"ready": False, "version": None, "scope": None, "entry_exists": False}, "lacking": [], "publish": None, **more}


def step(name: str, done: int, total: int | None, failed: int = 0) -> dict[str, Any]:
    return {"name": name, "done": done, "total": total, "failed": failed, "sent": done}


WEB = {"versions": ["v0001", "v0002"], "current": "v0002", "entry": "本机\\x\\index.html"}
STAGE = {None: "断在哪里未知", "connect": "建连接", "head": "等回话", "body": "读正文"}
KIND = {None: "", "timeout": "等过了时限", "reset": "连接断了", "truncated": "截断", "refused": "连不上"}


def lost(attempt: str, **more: Any) -> dict[str, Any]:
    """发出去没有回音的一件，照 unanswered.items 的样子。choice、prompt、actions 对得上：待定的三样都能点，暂留的两样，已批准的只能放弃。

    wire 是传输经过，没写的是 None；旧书全是 None。
    """
    wire = {"service_id": None, "stage": "head", "kind": "reset", "elapsed_ms": 62_000, "status": None, "declared": None, "received": None, **more.pop("wire", {})}
    choice, ready = more.get("choice", "none"), more.get("ready", True)
    may = {"none": ["keep_waiting", "decline_reissue", "reissue"], "stale": ["keep_waiting", "decline_reissue", "reissue"], "kept": ["decline_reissue", "reissue"], "approved": ["decline_reissue"]}[choice] if ready else []
    held = more.get("reserved", 50_000)
    got = "收了多少未知" if wire["stage"] is None else "没有收到正文" if wire["received"] is None else f"声明 {wire['declared']} B，收到 {wire['received']} B"
    copy = "｜".join([f"本地 {attempt}", f"服务编号 {wire['service_id']}" if wire["service_id"] else "服务编号未知", STAGE[wire["stage"]] + KIND[wire["kind"]],
                     "耗时未知" if wire["elapsed_ms"] is None else f"{wire['elapsed_ms']} ms", got, f"预留 {held} Token", "实际费用未知"])
    return {"attempt": attempt, "order": f"o-{attempt}", "process": "translate", "label": "翻译", "units": ["U0003"], "model": "jia/see-1", "sent_at": 1_766_590_000, "age_seconds": 400, "ready": ready,
            "reserved": held, "again": 52_000, "can_reissue": ready, "can_decline": ready, "choice": choice, "prompt": ready and choice in ("none", "stale"), "actions": may, "account": "uncertain_charged",
            "facts": {"attempt": attempt, "service_id_from": None, "write_failed": None, "account": "uncertain_charged", "outcome": "uncertain", "superseded": False, "reserved": held, "actual": None, "estimated": False,
                      "basis": "可能送到了，没有可靠的回件，占额保留", **wire},
            "copy": copy, "granted": choice == "approved", "asks": True, "why_not": "" if ready else "还在等，最多再等 80 秒", "detail": "对方断了线", "token": hashlib.sha256(f"{attempt}{choice}".encode()).hexdigest()[:12],
            "words": "对方可能已经收费，先保留 50,000 Token。不会自动再发。", **more}


LOST = lost("at-77", token="0123456789ab")
CELLS = ("done", "out", "ready", "approved", "to_decide", "kept", "waiting", "failed")


def tally(b: dict[str, Any]) -> list[dict[str, Any]]:
    """每一步一行，八格互斥，加起来就是 total；没回音的几件都算在正办着的那一步。照 unanswered.tally 的样子。"""
    if b["tally"] is not None:
        return b["tally"]
    rows, going = [], next((s for s in b["steps"] if s["total"] is None or s["done"] < s["total"]), None)
    for n, s in enumerate(b["steps"], 1):
        counts = {**dict.fromkeys(CELLS, 0), "done": s["done"] - s["failed"], "failed": s["failed"]}
        if s is going:
            counts["out"] = b["waiting"].get("in_flight", 0)
            for x in b["unknown"]:
                counts["to_decide" if x["prompt"] else x["choice"] if x["choice"] in ("kept", "approved") else "waiting"] += 1
            counts["ready"] = max(0, (s["total"] or 0) - sum(counts.values()))
        rows.append({"round": n, "name": s["name"].split("·")[-1], "total": sum(counts.values()), "counts": counts, "orders": {}})
    return rows


def two_lost(name: str = "两件待处理") -> dict[str, Any]:
    """140 项里办好 138，两项都等读者定，点继续没有可发的。"""
    return book(name, title=LONG, halted=True, state="停着，原因：发出去以后没有回音", steps=[step("翻译", 140, 140), step("译文校对", 138, 140)], money=(16_000_000, 0, 170_634, 420_000), cap=25_000_000, can={"go_on": True},
                unknown=[lost("at-1", label="译文校对", units=["U0143", "U0144"], reserved=85_317, again=85_317),
                         lost("at-2", label="译文校对", units=["U0145"], reserved=85_317, again=85_317, wire={"stage": "body", "kind": "truncated", "elapsed_ms": 320, "status": 200, "declared": 9, "received": 2})])


def mixed(name: str = "混合") -> dict[str, Any]:
    """140 项里办好 135，普通 2、已批准 1、待处理 1、已暂留 1，加起来正好。"""
    b = two_lost(name)
    b["steps"][1]["done"] = 135
    b["unknown"] = [*b["unknown"][1:], lost("at-3", label="译文校对", units=["U0141"], choice="approved"), lost("at-4", label="译文校对", units=["U0142"], choice="kept", wire={"stage": None, "kind": None, "elapsed_ms": None})]
    return b


def priced(b: dict[str, Any], **more: Any) -> dict[str, Any]:
    """这本书的账上添钱数：已用、未结清、往下和累计都有，美元。more 盖过 money 里的。"""
    money = {"known": True, "currencies": {"USD": {"recorded": "79.63", "backfilled": "0", "held": "14.45", "unknown_items": 0, "expect": ["5.38", "7.5"], "total": ["99.46", "101.58"], "total_partial": False}},
             "unpriced": 0, "no_split": 0, "odd": 0, "partial_words": "", "expect_why": "", "words": "照发出时记的价 79.63 USD。", **more}
    return {**b, "account": {**b["account"], "money": money, "next": None, "stop": None, "guard": None, "tariffs": []}}


def books() -> dict[str, dict[str, Any]]:
    return {b["name"]: b for b in (
        book("岛屿志", title="岛屿志", stage="正式读页", working=True, steps=[step("识书", 2, 2), step("正式读页·照录", 86, 86), step("正式读页·对校", 36, 86, 1)],
             waiting={"in_flight": 2}, can={"stop": True}, jobs=[{"id": 1, "action": "继续", "running": True, "code": None, "said": "", "why": ""}]),
        book("港口名录", title="北方港口名录", halted=True, state="停着，原因：发出去以后没有回音", unknown=[LOST, lost("at-78", age_seconds=40, ready=False, label="译文校对")],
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


def cache_view(plan: dict[str, Any]) -> dict[str, Any]:
    """缓存那一格，照 cache_policy.outlook 的样子：用得成，选了才用，数是估的，两头都给。"""
    choice, ref = plan.get("cache"), plan["default"]
    return {"on": choice == "on", "can": True, "choice": choice, "ttl": "5m",
            "steps": [{"step": "照录", "process": "transcribe", "model": ref, "count": [86, 86], "prefix_tokens": 1_881, "able": True, "why": "", "worst": "-0.1617", "best": "0.5871", "currency": "USD"},
                      {"step": "定名", "process": "naming", "model": ref, "count": [1, 1], "prefix_tokens": 2_100, "able": False, "why": "只有一件，写了没有下一件读"}],
            "off": [] if choice == "on" else [{"model": ref, "why": "你选了不用" if choice == "off" else "你还没有选用"}], "saving": [{"currency": "USD", "worst": "-0.1617", "best": "0.5871"}],
            "assume": ["同一步的说明逐字相同，隔不到五分钟再问才读得到", "顺着办的那一头按同时发 4 件算，头几件都要各写一次", "没有命中过，不算进预计，也不少占上限"], "checked": "2026-12-26", "source": "https://docs.example.test/caching"}


def advice_view(plan: dict[str, Any]) -> dict[str, Any]:
    """分工序建议，照 model_advice.for_book 的样子：照录建议换，翻译没有更硬的凭据就保留。改选过的照改选的当现选。"""
    now, other = lambda step: plan["processes"].get(step) or plan["default"], "gemini/gemini-3"

    def row(process: str, label: str, images: bool, **more: Any) -> dict[str, Any]:
        return {"process": process, "label": label, "images": images, "sends": "页图和文字" if images else "只发文字", "current": now(process), "host": HOST, "advice": "keep", "suggest": None, "words": "保留现选：没有凭据更硬的可换",
                "basis": ["现选：别的真书跑过，这本没有试过"], "confidence": "低", "in_sheet": True, "cost": {"low": "0.169", "high": "0.227", "currency": "USD", "lacking": []}, "cache": False, "alternatives": [], "ruled_out": [], **more}

    return {"rows": [row("transcribe", "照录", True, **({"advice": "change", "suggest": other, "words": "可以换：这本书的试读办成过", "alternatives": [
                {"model": other, "host": "a-rather-long-official-name.example.test", "evidence": "这本书的试读办成过", "cost": {"low": "0.19", "high": "0.25", "currency": "USD", "lacking": []},
                 "against": {"low": "0.021", "high": "0.023", "currency": "USD"}, "risk": ["样本只有 2 页"]}]} if now("transcribe") != other else {})),
                     row("translate", "翻译", False, cost={"low": None, "high": None, "currency": None, "lacking": ["输出"]})],
            "second": {"current": plan.get("second") or None, "unsure": None, "words": "试读以后才知道有没有要用它的地方"}, "changed": [],
            "traits": {"pages": [], "count": 86, "seen": 86, "groups": {"清楚": [1, 2], "难": [3, 4], "说不准": [], "字少": []}, "scripts": ["拉丁字母"], "note_lines": 6, "mixed": True, "trial": None,
                       "unknown": ["分不分栏、字有多小，程序看不出"], "words": "看了 86 页：清楚 2 页，难 2 页。"},
            "words": ["照录可以换一个型号。"], "sends_nothing": True, "limits": ["质量没有打分：没有跑过的不说它行，也不说它不行"], "version": hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:12]}


NAMES = {"input": "输入", "output": "输出", "cache_read": "缓存读", "cache_write": "缓存写（五分钟）", "cache_write_1h": "缓存写（一小时）"}


def block(kind: str, words: str, fix: str | None, model: str | None = None, lacking: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"kind": kind, "model": model, "lacking": list(lacking), "words": words, "fix": fix}


def guard_view(*blocks: dict[str, Any], **more: Any) -> dict[str, Any]:
    """金额保护那一格，照 money_guard.propose 的 view：没开。给了 blocks 就是开不成，why_not 和它一条对一条。"""
    prices = [] if blocks else [{"model": "jia/see-1", "input": "4", "output": "20", "cache_read": "0.4", "cache_write": "5", "cache_write_1h": "8", "currency": "USD", "names": NAMES}]
    return {"on": False, "can": not blocks, "why_not": [b["words"] for b in blocks], "blocks": list(blocks), "currency": "USD", "granted": None, "asked": None, "will_be": None, "spent": "0.6", "held": "0", "left": None,
            "next": "2.03", "note": "", "words": "细账。", "now": False, "resign": False, "expected_total": ["20.58", "28.58"], "suggest": "31", "odd": 0, "prices": prices, "backfill": {"items": 0, "amount": None}, **more}


def lacking_price() -> dict[str, Any]:
    return guard_view(block("missing_price", "jia/see-1 还没有填齐：缺缓存写（一小时）价（五档都要，缓存写分五分钟和一小时）", "price", "jia/see-1", ("cache_write_1h",)),
                      block("unsupported", "jia/see-2 暂不支持金额保护", "model", "jia/see-2"), block("odd", "有 1 件的计费方式和标准的不一样，证明不了最多花多少", None))


def _choices(got: dict[str, Any], ask: dict[str, Any]) -> dict[str, Any]:
    """改了派单的照改过的摆；缓存、建议两格跟着派单走。"""
    if got.get("plan"):
        plan = ask.get("plan") or got["plan"]
        got |= {"cache": cache_view(plan), "advice": advice_view(plan)}
    return got


def _cap(view: dict[str, Any], text: str) -> None:
    if text:
        view["cap"] |= {"asked": int(text), "will_be": int(text)}


def opening(ask: dict[str, Any]) -> dict[str, Any]:
    got = told("opening")
    _cap(got, ask.get("cap") or "")
    got |= {"can_sign": bool(ask.get("cap")), "token": hashlib.sha256(json.dumps(ask, sort_keys=True).encode()).hexdigest()[:12]}
    got["trial"] = {"count": 2, "pages": [1, 2], "words": f"试第 {ask['trial_pages']} 页"}
    return _choices(got, ask)


def deal(ask: dict[str, Any]) -> dict[str, Any]:
    """改了哪一项，码就换一个；写了上限的照写的摆。"""
    got = told("deal")
    asked = {k: v for k, v in ask.items() if k not in ("what", "book", "book_id")}
    for stop, view in got["stops"].items():
        _cap(view, (asked.get("caps") or {}).get(stop, ""))
        view["token"] = hashlib.sha256(json.dumps([stop, asked], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    return _choices(got, ask)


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
    return _choices(got, ask)


PLACE = "D:" + r"\我的 书"  # 假后台说的目标位置，不是真有的地方


def web_state(b: dict[str, Any]) -> str:
    """书卡上阅读版给不给读，次序照 bookshelf 的那一处。"""
    if b["web"]["entry"]:
        return "ready"
    if any(j["running"] and j["action"] == "网页" for j in b["jobs"]):
        return "making"
    if b["web"]["versions"]:
        return "lost"
    if b["web"]["half"] or b["web"]["unfinished"]:
        return "half"
    return "none" if not b["readable"]["ready"] else "gaps" if b["readable"].get("confirm") else "make"


def hit(words: str, number: int = 3) -> dict[str, Any]:
    """搜到的一处，照 search.search 的样子。"""
    sid = f"U{number:04d}"
    return {"kind": "译文", "side": "译文", "segment_id": sid, "version_id": 1, "object": {"kind": "translation", "id": sid, "part": ""}, "before": "灯下的", "hit": words, "after": "。",
            "at": [3, 3 + len(words)], "raw": [3, 3 + len(words)], "pages": [number], "printed_on": [], "place": f"原书第 {number} 页", "web_version": None, "anchor": None}


class StandIn(workbench.Desk):
    """看什么给什么，做什么记什么。sham 为真的时候，服务是只连本机、名叫“模拟”的那一条。"""

    def __init__(self, shelf: workbench.Shelf, *, pdf: bytes, sham: bool = False, empty: bool = False) -> None:
        super().__init__(shelf)
        self.asked: list[dict[str, Any]] = []
        self.pdf, self.sham, self.books = pdf, sham, {} if empty else books()
        self.tried, self.drafts = False, {}
        self.fault: dict[str, Any] | None = None  # 选原件没办成的那张卡
        self.places: list[Any] = []               # 选地方的窗口依次交回什么
        self.encoding: dict[str, Any] | None = None  # 两种编码都读得通、等读者选的那份对照
        self.guard: dict[str, Any] | None = None     # 单子上金额保护那一格；空的是单子上没有这一格
        self.wire: list[str] = []                    # 照清单继续以后，真“发出去”的单号
        self.closed: dict[str, list[dict[str, Any]]] = {}  # 书名 → 已经了结的
        self.looked: list[tuple[str, str]] = []      # 搜过什么：（search 或者 find_everywhere，词）
        self.held: dict[str, threading.Event] = {}
        self.bad: set[str] = set()
        self.drift = 0                               # 加一就是看过清单以后情形又变了
        self._numbers = itertools.count(100)
        self.picked = {"id": "pp", "pdf": pdf, "paths": [Path("x.pdf")], "name": "The Fog Harbour Papers.pdf", "pages": page_images.open_pdf_info(pdf).page_count, "format": "pdf", "generated": False,
                       "notes": [], "names": ["The Fog Harbour Papers.pdf"], "lying": [], "encoding": None, "other_reading": False, "seal": []}

    # --- 摆情形 ---

    def put(self, b: dict[str, Any]) -> dict[str, Any]:
        """另摆一本，或者把原来那本换成这个样子。"""
        self.books[b["name"]] = b
        return b

    def job(self, name: str, action: str, *, code: int | None = None, said: str = "", why: str = "") -> int:
        """这本书添一条命令；code 不写就是还在跑。"""
        number = next(self._numbers)
        self.books[name]["jobs"] = [*self.books[name]["jobs"], {"id": number, "action": action, "running": code is None, "code": code, "said": said, "why": why}]
        return number

    def finish(self, name: str, ok: bool = True) -> None:
        """正在做的阅读版收场：做成了就有能打开的一版，没做成照实说。"""
        b = self.books[name]
        b["jobs"] = [{**j, "running": False, "code": 0 if ok else 1, "said": "" if ok else "阅读版没有做出来。"} if j["running"] and j["action"] == "网页" else j for j in b["jobs"]]
        if ok:
            b |= {"web": {**b["web"], "versions": ["v0001"], "current": "v0001", "entry": "本机\\x\\index.html"}, "can": {**b["can"], "read": True}}

    def changed(self, name: str) -> None:
        self.books[name]["changes"] = [{"model": "jia/see-1", "words": ["输出价从每百万 20 改成 25", "一次最多写的从 128K 改成 64K"]}]

    def two_readings(self) -> None:
        self.picked = None
        self.encoding = {"id": "两读1", "name": "港口名册.txt", "options": [{"value": "utf-8", "label": "UTF-8"}, {"value": "gb18030", "label": "GB18030"}], "total": 2, "more": False,
                         "pieces": [{"before": "Name=", "readings": ["¡", "隆"], "after": "，水手"}, {"before": "住在", "readings": ["Â·", "路"], "after": "口"}]}

    def _read_as(self, encoding: Any) -> dict[str, Any]:
        if encoding not in ("utf-8", "gb18030"):
            raise workbench.Refused("编码写得不对。")
        self.encoding = None
        self.picked = {"id": f"pp-{encoding}", "pdf": self.pdf, "paths": [Path("x.txt")], "name": "港口名册.txt", "pages": page_images.open_pdf_info(self.pdf).page_count, "format": "txt", "generated": True,
                       "notes": [], "names": ["港口名册.txt"], "lying": [], "encoding": encoding, "other_reading": True, "seal": []}
        return {"said": "照选的读法排好了。", "picked": self.picked["id"]}

    def going(self, name: str, cap: Any = None) -> dict[str, Any]:
        """点继续会发哪几件，照 unanswered.go_on_list 的样子：普通的照“可继续”那一格的件数，补发的是准许过的。"""
        b, was = self.books[name], self.books[name]["account"]["cap"]
        if cap is not None and int(cap) <= was:
            raise workbench.Refused("新的上限要比现在的多。")
        now = next((t for t in tally(b) if any(t["counts"][k] for k in CELLS[1:7])), None)
        yes, label = [x for x in b["unknown"] if x["choice"] == "approved"], now["name"] if now else "翻译"
        ordinary = [{"order": f"o-r{n}", "process": "translate", "label": label, "units": [f"U{146 + n:04d}"], "model": "jia/see-1", "hold": 20_000, "money": None, "currency": None} for n in range(now["counts"]["ready"] if now else 0)]
        reissue = [{"order": x["order"], "process": x["process"], "label": x["label"], "units": x["units"], "model": x["model"], "hold": x["again"], "money": None, "currency": None, "attempt": x["attempt"], "old_reserved": x["reserved"]} for x in yes]
        blocked = b["blocked"] or ("还能占用的不够占下一件" if b["short_of_money"] and cap is None else "")
        if blocked:
            ordinary, reissue = [], []
        hold, left = sum(x["hold"] for x in (*ordinary, *reissue)), (was if cap is None else int(cap)) - b["account"]["committed"]
        code = json.dumps([name, cap, self.drift, [x["order"] for x in (*ordinary, *reissue)]], ensure_ascii=False)
        return {"unit": b["unit"], "per": 1, "working": b["working"], "ordinary": ordinary, "reissue": reissue, "counts": {"ordinary": len(ordinary), "reissue": len(reissue)},
                "waiting": [x["attempt"] for x in b["unknown"] if x not in yes], "hold": hold, "left": left, "cap": was if cap is None else int(cap), "may_run_short": hold > left, "money": {}, "money_unknown": len(ordinary) + len(reissue),
                "old_reserved": sum(x["old_reserved"] for x in reissue), "later": 0, "later_new": None, "blocked": blocked, "token": hashlib.sha256(code.encode()).hexdigest()[:12], "words": ""}

    def _go_on(self, ask: dict[str, Any]) -> dict[str, Any]:
        """带着清单来继续：对得上就照单“发出去”，书办起来；对不上一件不发，上限不动，命令自己说为什么。"""
        name, now = ask["book"], self.going(ask["book"], ask.get("cap"))
        if ask["list"] != now["token"]:
            return {"book": name, "job": self.job(name, "继续", code=5, why="list", said="给的清单对不上现在的样子，一件也没有发。")}
        b, sent = self.books[name], [x["order"] for x in (*now["reissue"], *now["ordinary"])]
        self.wire += sent
        yes = [x for x in b["unknown"] if x["choice"] == "approved"] if now["reissue"] else []
        self._close(name, yes, "used")
        if sent:
            b.update(working=True, halted=False, state="正在办", short_of_money=False, waiting={"in_flight": len(sent)}, can={**b["can"], "go_on": False, "stop": True})
            b["pulse"] = {**b["pulse"], "seen": b["pulse"]["seen"] + 1}
        return {"book": name, "job": self.job(name, "继续", code=None if sent else 0)}

    def _close(self, name: str, items: list[dict[str, Any]], choice: str) -> None:
        b = self.books[name]
        b["unknown"] = [x for x in b["unknown"] if x not in items]
        self.closed[name] = [*self.closed.get(name, []), *({**x, "choice": choice, "prompt": False, "actions": [], "successor": f"{x['attempt']}-新" if choice == "used" else None,
                                                            "order_status": "failed" if choice == "declined" else "in_progress", "failure_reason": None} for x in items)]
        if choice == "declined" and (step_ := next((s for s in b["steps"] if s["total"] is None or s["done"] < s["total"]), None)):
            step_ |= {"done": step_["done"] + len(items), "failed": step_["failed"] + len(items)}

    def _decide(self, ask: dict[str, Any]) -> dict[str, Any]:
        """逐件的三样：件号、码要对得上，而且那一件现在许这样做。批准只记下，不发。"""
        name, action = ask["book"], ask["action"]
        b = self.books[name]
        item = next((x for x in b["unknown"] if x["attempt"] == ask.get("attempt")), None)
        if item is None or item["token"] != ask.get("token") or action not in item["actions"]:
            raise workbench.Refused("这一件的情形刚刚变了，请照现在的样子再定。", HTTPStatus.CONFLICT)
        said = {"attempt": item["attempt"], "item": item, "words": "记下了。"}
        if action == "decline_reissue":
            self._close(name, [item], "declined")
            return {**said, "started": False}
        b["unknown"] = [x if x is not item else {**x, "choice": (new := "kept" if action == "keep_waiting" else "approved"), "prompt": False, "granted": new == "approved", "token": hashlib.sha256(f"{x['token']}{new}".encode()).hexdigest()[:12],
                                                 "actions": ["decline_reissue", "reissue"] if new == "kept" else ["decline_reissue"]} for x in b["unknown"]]
        return said if action == "keep_waiting" else {**said, "going": None, "started": False, "sends": "now" if b["working"] else "on_go_on"}

    def rows(self) -> list[dict[str, Any]]:
        out = []
        for n, (name, b) in enumerate(self.books.items()):
            out.append({"name": name, "place": f"本机\\我的书库\\{name}", "inside": True, "book_id": b["book_id"], "title": b["title"], "last_opened": f"2026-12-{10 + n:02d} 10:00", "same_book": [], "same_title": [],
                        "notes": [], "problem": "", "missing": False,
                        "book": {"format": "pdf", "pages": b["pages"], "author": "M. Reed" if n % 2 else "В. Орлов", "source_title": "", "title": b["title"], "stage": b["stage"], "state": b["state"], "working": b["working"],
                                 "stopped": b["halted"], "by_user": False, "uncertain": len(b["unknown"]), "readable": b["readable"]["ready"], "connector": "api", "spent": 1, "cap": 2, "unit": "Token",
                                 "entry_exists": bool(b["web"]["entry"]), "web_state": web_state(b), "to_decide": sum(x["prompt"] for x in b["unknown"]), "current": b["web"]["current"], "webs": b["web"]["versions"], "opened_as": name, "commissions": 1, "started": ""}})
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
        working, yes = b["working"] or any(j["running"] for j in b["jobs"]), any(x["choice"] == "approved" for x in b["unknown"])
        b = {**b, "working": working, "tally": tally(b), "jobs": [{"id": n, "why": "", **j} for n, j in enumerate(b["jobs"], 1)], "can": {**b["can"], "go_on": b["can"]["go_on"] or (yes and not working)},
             "reissue_asked": sum(x["prompt"] for x in b["unknown"]), "reissue_kept": sum(x["choice"] == "kept" for x in b["unknown"])}
        return {**b, "sends_to": [{**SENDS[0], "host": "127.0.0.1:8931", "label": "模拟服务"}]} if self.sham else b

    def sheet(self, name: Any, asked: dict[str, Any]) -> dict[str, Any]:
        """换服务、换型号那一张；改了派单、上限、金额保护，码就换一个。别的单子走 ask。"""
        if asked.get("kind") != "replan":
            raise workbench.Refused("替身只备了换型号那一张单子。")
        plan, b = asked.get("plan") or PLAN, self.books[name]
        cap, refs = int(asked["cap"]) if asked.get("cap") else b["account"]["cap"], [plan["default"], *plan["processes"].values(), plan.get("second")]
        sends = [{"host": c["host"], "label": c["label"], "protocol": c["protocol"], "official": c["official"], "models": models} for c in connections(self.sham) if (models := [m["name"] for m in c["models"] if m["ref"] in refs])]
        code = json.dumps({k: v for k, v in asked.items() if k not in ("kind", "book", "book_id")}, sort_keys=True, ensure_ascii=False)
        got = {"kind": "replan", "token": hashlib.sha256(code.encode()).hexdigest()[:12], "plan": plan, "sends_to": sends, "usd": None, "granted_cap": b["account"]["cap"], "cap_micros": cap, "suggest_cap": None, "spent": b["account"]["committed"],
               "estimate": {"预计": 480_000, "最高": 610_000, "低": 450_000, "高": 520_000, "words": []}, "unit": "Token", "per": 1, "currency": "Token", "real": True, "models": [], "price_note": "", "money": self.guard or guard_view()}
        return _choices(got, asked)

    def page_image(self, name: Any, number: int, book_id: Any = None) -> bytes:
        return page_images.draw_page(self.pdf, (number - 1) % self.picked["pages"] + 1, 900)

    def cover(self, name: Any, book_id: Any = None) -> bytes | None:
        return page_images.draw_page(self.pdf, 1, 200) if name in ("岛屿志", "海湾里的灯", "雾港志") else None

    def ask(self, ask: dict[str, Any]) -> dict[str, Any]:
        what = ask["what"]
        if what == "connections":
            found = connections(self.sham)
            return {"connections": found, "default_plan": PLAN, "processes": [{"name": "transcribe", "label": "照录", "images": True}, {"name": "translate", "label": "翻译", "images": False}],
                    "window": None, "protocols": [{"id": "openai", "label": "OpenAI"}], "encoding": self.encoding, "picked": self.picked and {k: v for k, v in self.picked.items() if k not in ("pdf", "paths", "seal")}}
        if what == "shelf":
            return {"shelf": "本机\\我的书库", "library": "本机\\我的书库\\图书馆", "rows": self.rows()}
        if what == "suggest_trial":
            return {"pages": [1, 2], "sure": True, "why": "第 1、2 页是连着的正文，约有 3 段从头到尾都在里面", "skipped": []}
        if what == "opening_deal":
            return self._guarded(opening(ask))
        if what == "go_on_list":
            return self.going(ask["book"], ask.get("cap"))
        if what in ("search", "find_everywhere"):
            return self._search(ask)
        if what == "unknown":
            items = self.books[ask["book"]]["unknown"]
            return {"unit": "Token", "per": 1, "items": items, "prompts": [x["attempt"] for x in items if x["prompt"]], "kept": [x["attempt"] for x in items if x["choice"] == "kept"], "closed": self.closed.get(ask["book"], [])}
        if what == "money_guard":
            return {**(self.guard or guard_view()), "token": "0123456789ab"}
        if what == "redo_annex":
            return {"annex": ask["annex"], "items": [{"step": "写注", "order": "o-n1", "units": ["U0001", "U0002"], "most": 40_000, "estimate": 12_000}], "estimate": 12_000, "most": 40_000, "cap": 1_240_000, "left": 700_000, "unit": "Token",
                    "token": "0123456789ab", "money": self.guard or guard_view(), "why_not": [], "can_sign": True, "words": "写注没办成 2 件。"}
        if what == "spots":
            return {"spots": {x: f"第 {int(x[1:])} 页那一段正文（“The harbour……”）" for x in ask["ids"]}}
        if what == "ledger":
            return {"unit": "Token", "rows": [], "total": None, "usd_note": ""}
        if what == "draft":
            return self.draft(ask)
        if what == "fit":
            return {"ok_until": "补注", "blocked": [], "risky": [], "short_of_money": [], "words": "照页数粗算，每一步都装得下；字特别密的书可能不够，读过试读页再算一次。", "space": {"ok": True, "words": "这个盘还有 212 GiB，办这本约要 0.1 GiB。"}, "largest": {}, "rows": []}
        if what == "deal":
            return self._guarded(quoted(ask) if self.books[ask["book"]]["sheet"] == "quote" else deal(ask))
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

    def _search(self, ask: dict[str, Any]) -> dict[str, Any]:
        words = ask["words"].strip()
        self.looked.append((ask["what"], words))
        if words in self.held:
            self.held[words].wait(20)
        if words in self.bad:
            raise workbench.Refused("这本书读不出来。")
        one = {"total": 1, "counts": {"译文": 1}, "hits": [hit(words)], "next": None, "notes": []}
        if ask["what"] == "search":
            return {"words": words, "version": ask.get("version"), "kinds": ["译文"], "settled": True, **one}
        return {"words": words, "books": [{"name": n, "book_id": b["book_id"], "title": b["title"], "place": "", "same_book": [], **one} for n, b in list(self.books.items())[:2]], "cases": [], "not_searched": []}

    def _guarded(self, got: dict[str, Any]) -> dict[str, Any]:
        return got if self.guard is None else {**got, "money": self.guard}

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
            self.books[ask["book"]].update(working=False, halted=True, state="停着，原因：你停止了发送", can={"go_on": True, "stop": False, "new_web": False, "read": False}, jobs=[])
            self.books[ask["book"]]["pulse"] = {**self.books[ask["book"]]["pulse"], "seen": 2}
        if ask["action"] == "take_place":  # 依次交回先放好的几样：空是取消，字串是不许放
            got = self.places.pop(0)
            if isinstance(got, str):
                raise workbench.Refused(got)
            return {"place": got, "said": "" if got else "没有选地方，什么都没有写。"}
        if ask["action"] == "take_away":
            return {"taken": PLACE + "\\海湾里的灯 v0002（2）.html", "id": "成1", "kind": ask["kind"], "name": "海湾里的灯 v0002（2）.html", "folder": PLACE, "form": "一个文件", "bytes": 4_100_123,
                    "size": "4,100,123 字节（3.9 MiB）", "checked": ["正文 9 段和书稿一字不差"], "left_out": [], "how": "双击就能读。", "said": "存好了。"}
        if ask["action"] == "go_on":
            if ask.get("list") is None and self.books[ask["book"]]["real"]:
                raise workbench.Refused("要先看过继续清单，才能继续。", HTTPStatus.CONFLICT)
            return self._go_on(ask) if ask.get("list") is not None else {"book": ask["book"], "job": self.job(ask["book"], "继续")}
        if ask["action"] in ("keep_waiting", "decline_reissue", "reissue"):
            return self._decide(ask)
        if ask["action"] == "new_web":
            return {"book": ask["book"], "job": self.job(ask["book"], "网页")}
        if ask["action"] == "choose_encoding":
            if self.encoding is None or ask.get("id") != self.encoding["id"]:
                raise workbench.Refused("这份原件的读法刚刚变了，请照现在的再选。", HTTPStatus.CONFLICT)
            return self._read_as(ask.get("encoding"))
        if ask["action"] == "reread_source":
            if not self.picked or ask.get("pdf") != self.picked["id"] or not self.picked["other_reading"]:
                raise workbench.Refused("请先点选一份原书。", HTTPStatus.CONFLICT)
            return self._read_as(ask.get("encoding"))
        if ask["action"] in ("retry_source", "drop_source_fault"):
            self.fault = None
            return {"said": "选好了。"}
        if ask["action"] == "try_translate":
            self.tried = True
            self.books[ask["book"]]["sheet_mark"] = "ab"
        return {"book": ask.get("book")}
