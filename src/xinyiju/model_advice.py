"""这本书的各道工序交给哪个型号合适：只给建议，不替读者换，也不发请求去试。

次序是死的：先照能力筛（要看图的能不能看、装不装得下、写不写得完），筛掉的说为什么；再看凭据够不够；最后才比同一种币的费用。
凭据分四档，越往前越硬：本书试读办成过、别的真书跑过、只有说明没有跑过、读者自己填的。只看服务说明里写的事实和凭据，不认牌子和名字。
没有更硬或者一样硬的凭据，便宜也不建议换，只列作替代，写明风险。书里有难页、说不准的页时，看图的几道要拿本书试读的凭据才算够。
"""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from typing import Any

from . import api_connector, book_traits, cache_policy, capacity, connections, money_guard as mg, tokens
from . import plan as plans
from .e_store import production_digest

KEEP, CHANGE, BLOCKED = "keep", "change", "blocked"
OWN, RUN, TOLD, TYPED = 3, 2, 1, 0
EVIDENCE = {OWN: "这本书的试读办成过", RUN: "别的真书跑过，这本没有试过", TOLD: "只有说明，没有真跑过", TYPED: "容量是你填的，没有真跑过"}
_TRIED = ("scout", "seam_observe", "transcribe", "proofread", "reading_review")  # 试读里真办过的几道
NEEDS = {
    "scout": "翻几页认出是什么书", "seam_observe": "两页图并着看，认跨页怎样接", "transcribe": "看细字和图像，逐字照录", "proofread": "拿原页图和底本逐处核对",
    "reading_review": "看放大图，定疑难", "overview": "一次装下全书，理出结构", "naming": "一次装下全书，定译名和文风", "translate": "术语一致，语体合原书",
    "copyedit": "不顺着译者，独立挑错", "translation_review": "对着原文定疑难", "name_merge": "对照全书的译名，归并异译", "read_through": "一次装下大段译稿通读",
    "note_plan": "从全书候选里挑该注的", "note_write": "考订确实，写得简要", "guide": "通观全书写导读", "note_audit": "独立复审注和导读",
    "fix_review": "看原页图查错", "ripple_review": "改一处，查牵连", "fill_translate": "照已定的译名补译"}


def _tier(ref: str, process: str, fact: dict[str, Any], traits: dict[str, Any]) -> int:
    """凭据有多硬。本书试读只算这道工序真是它办的，而且没有留下没着落的疑问、没抄出来的页；书里有难页的，试读的页里要有难的才算，容易的页抄得好说明不了难的。"""
    trial = traits["trial"]
    if trial and process in _TRIED:
        alone = (trial.get("did") or {}).get(process) == [ref]  # 照录逐页认手笔；别的几道要整道都是它办的，两家混着办的谁也不算
        mine = [p for p in trial["pages"] if (p["model"] == ref if process == "transcribe" else alone)]
        hard = set(traits["groups"][book_traits.HARD])
        if mine and (not hard or hard & {p["page"] for p in mine}) and not trial["unsure"] and not any(p["unsure"] or not p["copied"] for p in mine):
            return OWN
    trust = fact.get("trust") or {connections._RUN: "run", "你填的": "reader"}.get(fact.get("basis"), "")  # 旧快照没有写可信程度，照依据的原话认
    return {"run": RUN, "reader": TYPED}.get(trust, TOLD)


@functools.lru_cache(maxsize=64)
def _fits(said: str, pages: int, density: tuple[int, int] | None) -> dict[str, str]:
    """这个型号一个人办全书，哪几道装不下：工序 → 为什么。和单子上的容量预核同一套。"""
    fact, ref = json.loads(said), "x/x"
    if words := api_connector.protocols.missing(fact, False):
        return {"": f"不知道{'、'.join(words)}"}
    rows = capacity.by_pages({"default": ref, "processes": {}, "second": "", "services": {ref: fact}}, pages, density)["rows"]
    return {r["process"]: r["words"] for r in rows if not r["ok"]}


def _unfit(process: str, images: bool, fact: dict[str, Any], pages: int, density: tuple[int, int] | None) -> str:
    """这道工序它为什么办不了；办得了是空的。"""
    if images and fact["sees_images"] is not True:
        return "不能看图" if fact["sees_images"] is False else "不知道能不能看图"
    if images and fact.get("image_tokens") is None:
        return "不知道一张整页图最多记几个 Token"
    lost = _fits(json.dumps(fact, sort_keys=True, ensure_ascii=False), pages, density)
    return lost.get("") or lost.get(process, "")


def _cost(row: dict[str, Any] | None, ref: str) -> dict[str, Any]:
    """这道工序照这个型号填的价约多少；同样多的 Token 算。没填价的说缺哪一档，不当零；分档的，低的一头照头一档，高的照最末一档；过期的当没有。"""
    rates = connections.rates(ref) or {}
    top = (rates.get("tiers") or [rates])[-1]
    lacking = [mg.PRICE_WORDS[k] for k in ("input", "output") if not (mg.cells(rates.get(k)) and mg.cells(top.get(k)))] + (["没过期的"] if connections.expired(rates) else [])
    made = {"low": None, "high": None, "currency": mg.currency_of(rates) if rates else None, "lacking": lacking}
    if row is None or lacking:
        return made
    dear = {k: max(rates[k], top[k], key=mg.cells) for k in ("input", "output")}
    return {**made, **{k: mg.cost(row[side + "输入"], mg.cells(own["input"])) + mg.cost(row[side + "输出"], mg.cells(own["output"]))
                       for k, side, own in (("low", "低", rates), ("high", "高", dear))}}


def _shown(cost: dict[str, Any]) -> dict[str, Any]:
    return {**cost, "low": mg.text(cost["low"]), "high": mg.text(cost["high"])}


def _against(one: dict[str, Any], now: dict[str, Any]) -> dict[str, Any] | None:
    """比现选多（正）或少（负）多少；算不出、不是一种币的是空。"""
    if None in (one["high"], now["high"]) or one["currency"] != now["currency"]:
        return None
    return {"low": mg.text(one["low"] - now["low"]), "high": mg.text(one["high"] - now["high"]), "currency": now["currency"]}


def _candidates() -> dict[str, dict[str, Any]]:
    return {ref: connections.fact(ref) for c in connections.listed() for m in c["models"] for ref in [f"{c['id']}/{m['name']}"]}


def advise(plan: dict[str, Any], est: dict[str, Any], traits: dict[str, Any], pages: int, density: tuple[int, int] | None = None) -> dict[str, Any]:
    """逐道工序一条。plan 是读者现在选的，est 是这张单子的估计；都不改。"""
    offered = {**_candidates(), **plan["services"]}
    asked = {(r["工序"], r["型号引用"]): r for r in est["分项"]}
    hard, unsure = traits["groups"][book_traits.HARD], traits["groups"][book_traits.UNSURE]
    rows = [_one(p, plan, offered, asked, traits, hard, unsure, pages, density) for p in plans.processes()]
    changes = [r for r in rows if r["advice"] != KEEP]
    words = [traits["words"], *(f"{r['label']}：{r['words']}" for r in changes)] if changes else [traits["words"], "各道工序都建议照你现在选的办。"]
    made = {"rows": rows, "second": _second(plan, traits), "traits": traits, "words": words, "sends_nothing": True,
            "limits": ["别家型号照同样多的 Token 折算，各家数法不同，会有出入", "费用只算输入、输出两档标价，不含缓存、重办和优惠", "质量没有打分：没有跑过的不说它行，也不说它不行"]}
    return {**made, "version": production_digest(made)[:12]}


def _one(p: dict[str, Any], plan: dict[str, Any], offered: dict[str, dict[str, Any]], asked: dict[tuple[str, str], dict[str, Any]], traits: dict[str, Any],
         hard: list[int], unsure: list[int], pages: int, density: tuple[int, int] | None) -> dict[str, Any]:
    name, images, now = p["name"], p["images"], plans.model_for(plan, p["name"])
    row = asked.get((name, now))
    strict = images and bool(hard or unsure)
    need = OWN if strict and name in _TRIED else RUN
    unfit = {ref: _unfit(name, images, f, pages, density) for ref, f in offered.items()}
    able = [ref for ref in offered if not unfit[ref]]
    tier = {ref: _tier(ref, name, offered[ref], traits) for ref in offered}
    cost = {ref: _cost(row, ref) for ref in offered}
    price = lambda ref: (cost[ref]["high"] is None, cost[ref]["high"] or 0, ref)  # noqa: E731 - 没价的排后面
    basis = [NEEDS[name], *([f"第 {book_traits.trial_pages._spans(hard)} 页难"] if images and hard else []), *([f"{len(unsure)} 页说不准难不难"] if images and unsure else []),
             f"现选：{EVIDENCE[tier[now]]}"]
    advice, pick = KEEP, None
    if now not in able:
        advice, pick = (CHANGE, sorted(able, key=lambda r: (-tier[r], *price(r)))[0]) if able else (BLOCKED, None)
        words = f"{now} 办不了：{unfit[now]}" + (f"。能办的里头凭据最硬的是 {pick}（{EVIDENCE[tier[pick]]}）" if pick else "；现有的型号没有一个办得了")
    else:
        better = [r for r in able if r != now and tier[r] >= max(need, tier[now]) and (gap := _against(cost[r], cost[now])) and gap["high"].startswith("-")]
        if better:
            advice, pick = CHANGE, sorted(better, key=price)[0]
            words = f"可以换成 {pick}：{EVIDENCE[tier[pick]]}，照所填的价便宜些"
        else:
            words = "保留现选" + ("" if tier[now] >= need else "：没有凭据更硬的可换")
    others = sorted((r for r in able if r != now), key=lambda r: (-tier[r], *price(r)))
    return {"process": name, "label": p["label"], "images": images, "sends": "页图和文字" if images else "只有文字", "current": now, "host": offered[now]["host"], "advice": advice, "suggest": pick, "words": words, "basis": basis,
            "confidence": "高" if advice == KEEP and tier[now] == OWN else "中" if tier[pick or now] >= need else "低",
            "in_sheet": row is not None, "cost": _shown(cost[now]), "cache": now in (plan.get(cache_policy.FIELD) or {}),
            "alternatives": [{"model": r, "host": offered[r]["host"], "evidence": EVIDENCE[tier[r]], "cost": _shown(cost[r]), "against": _against(cost[r], cost[now]),
                              "risk": _risk(tier[r], need, strict, offered[r]["host"] != offered[now]["host"])} for r in others],
            "ruled_out": [{"model": r, "why": why} for r, why in unfit.items() if why and r != now]}


def _risk(tier: int, need: int, strict: bool, moves: bool) -> list[str]:
    return [*([f"{EVIDENCE[tier]}{'，这本书又有难的或者说不准的页' if strict else ''}"] if tier < need else []), *(["书会多发到一家"] if moves else [])]


def _second(plan: dict[str, Any], traits: dict[str, Any]) -> dict[str, Any]:
    """“更强型号”那一格：只在复看仍拿不准时才用得上。"""
    trial = traits["trial"]
    left = trial["unsure"] if trial else None
    words = f"现选 {plan['second']}，只在复看仍拿不准时用" if plan["second"] else f"试读里有 {left} 处疑问没有着落，可以另选一个只管这种时候" if left else "现在没有要用它的地方，空着就好" if trial else "试读以后才知道有没有要用它的地方"
    return {"current": plan["second"] or None, "unsure": left, "words": words}


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """试读前后哪几道的建议变了、为什么。变了也不生效，要读者在单子上点了才算。"""
    was = {r["process"]: r for r in before["rows"]}
    keys = ("advice", "suggest", "confidence")
    return [{"process": r["process"], "label": r["label"], "before": {k: was[r["process"]][k] for k in keys}, "after": {k: r[k] for k in keys}, "why": r["basis"], "against": next((a["against"] for a in r["alternatives"] if a["model"] == r["suggest"]), None)}
            for r in after["rows"] if any(r[k] != was[r["process"]][k] for k in keys)]


def for_book(store: Any, plan: dict[str, Any], est: dict[str, Any], pages: Iterable[str]) -> dict[str, Any]:
    """在办的书：试读办完了的，照试读的结果再看一遍，另说和试读以前比变了哪几道。"""
    from .book_app import ORIGINAL_ID

    pdf, allowed = store.read_original_bytes(ORIGINAL_ID), [int(p[1:]) for p in pages]
    old, new = book_traits.look(pdf, allowed), book_traits.after_trial(store, pdf, allowed)
    made = advise(plan, est, new, len(allowed), tokens.density(store))
    return {**made, "changed": compare(advise(plan, est, old, len(allowed)), made) if new["trial"] else []}


def picked(before: dict[str, Any], choices: dict[str, str]) -> dict[str, Any]:
    """照读者逐道点的拼一份派单要的样子：没点的照旧。choices 是 工序 → 型号引用；合不合用由 plan.make 核。"""
    known = {p["name"] for p in plans.processes()}
    if lost := sorted(set(choices) - known):
        raise ValueError(f"没有“{'、'.join(lost)}”这道工序")
    return {"default": before["default"], "processes": {**before["processes"], **choices}, "second": before["second"]}
