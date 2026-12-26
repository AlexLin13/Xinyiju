"""主动缓存：哪些件带断点、凭什么带、值不值。只做本地决定，不发请求，也不为了攒缓存多发一件。

- **方案**签在派单里（plan 的 cache：型号引用 → 条件和当时的价）。读者没有确认过的书没有这一项，一律不带。
- **断点只有一处**：放在说明（system）那一整块的末尾。说明的字一个不改，材料、图、次序、输出封顶都不动，所以回件不受影响。
- **逐件决定**在领活过闸时做，和占额记在同一条事件里；真发时照那一条办，说明变过一个字就不发。
- 占额不因为有缓存而少占：照输入里最贵的一档占，全部没命中、过期重写都在里面。

条件的依据：https://platform.claude.com/docs/en/build-with-claude/prompt-caching 和 …/about-claude/pricing，2026-12-26 核。
有效期从写或者读的那次请求开始算；要等头一件开始回话，后面的才读得到。没有真发过，命中多少待真验。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import api_protocols, connections, deepseek
from .registry import PROCESS_REGISTRY

FIELD, OFF = "cache", "off"  # 派单里的那一项；读者说不用
TTL, SECONDS = "5m", 300
MARK = api_protocols.CACHE_MARK
CHECKED, SOURCE = "2026-12-26", "https://platform.claude.com/docs/en/build-with-claude/prompt-caching"
# 只给没有 cache 这一项的旧快照兜底（连接表格式 1 时签的书）：核过条件的型号 → 说明至少多少 Token 才缓存。有这一项的一律照它，不看名字
_LEAST = {"claude-opus-5-6": 512, "claude-sonnet-5-6": 512}
# 报价表上的一件 → 这道工序的第几步。只办一两件、下一件又不会照同样的说明问的，不列
_STEPS = {"看接缝": ("seam_observe", 1), "照录": ("transcribe", 1), "先看原页": ("proofread", 1), "对着底本核": ("proofread", 2),
          "读页复看": ("reading_review", 1), "翻译": ("translate", 1), "译文校对": ("copyedit", 1), "译文复看": ("translation_review", 1),
          "写注": ("note_write", 1)}


# --- 方案 ---


def least(fact: dict[str, Any]) -> int | None:
    """说明至少多少 Token 才缓存得了；没有核过、不是靠标记缓存的、没有五分钟这一档的是空。"""
    if "cache" not in fact:
        return _LEAST.get(fact.get("model"))
    able = fact["cache"] or {}
    good = able.get("mode") == "marker" and TTL in (able.get("ttls") or ()) and (able.get("marks") or 0) >= 1
    return able.get("min_tokens") if good else None


def unsupported(fact: dict[str, Any]) -> str:
    """这份服务说明能不能用；能的是空的，不能的说为什么。"""
    who, mode = f"{fact.get('host') or ''} 的 {fact.get('model') or ''}".strip(), (fact.get("cache") or {}).get("mode")
    if words := {"none": "没有缓存", "auto": "由对方自动缓存，这里不加标记，也估不出省多少"}.get(mode):
        return f"{who} {words}"
    if fact.get("protocol") != "anthropic" or not api_protocols.official(fact) or not least(fact):
        return f"{who} 没有核过缓存的条件和收费"
    return ""


def why_not(ref: str, fact: dict[str, Any], rates: dict[str, Any] | None) -> str:
    """这个型号现在为什么不能用缓存；能用是空的。缺价点名缺哪一档。"""
    from . import money_guard as mg

    if words := unsupported(fact):
        return words
    if mg.tiered(rates):
        return f"{ref} 的价分档，省不省要看每一件多大，没有核过"
    if not mg.full(rates):
        return f"{ref} 缺{'、'.join(mg.lacking(rates))}价，算不出写进缓存要多花多少"
    plain, write, read = (mg.cells(rates[k]) for k in ("input", "cache_write", "cache_read"))
    if read >= plain:
        return f"{ref} 填的缓存读价不比输入价低，用了不会省"
    if write - plain > plain - read:
        return f"{ref} 填的缓存写价太高，写一次、读一次还收不回来"
    return ""


def scheme(fact: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    from . import money_guard as mg

    return {"ttl": TTL, "least": least(fact), "rates": mg.locked(rates), "checked": CHECKED, "source": SOURCE}


def choose(given: dict[str, Any], was: dict[str, Any] | None, services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """拼派单时定这一项，交回要并进派单的。三种样子：没有这一项（没有确认过，一律不带）、空表（读者说不用）、写着型号和条件（用）。

    given 里明说 on、off 的照办；没有提的，照书里现在那一种，新书就是没有：省不省还没有真验过，不替读者开，单子上写明能省多少由他定。
    照旧要用的也照此刻的价重拼：价变过，单子就和签的不一样，要重新看过。
    """
    asked = given.get(FIELD)
    if asked not in (None, "on", OFF) and not isinstance(asked, dict):
        raise ValueError("缓存只能写用或者不用")
    now = asked if asked in ("on", OFF) else (was or {}).get(FIELD)
    if now == OFF or now == {}:
        return {FIELD: {}}
    if now is None:
        return {}
    prices = {ref: connections.rates(ref) for ref in services}
    made = {ref: scheme(fact, prices[ref]) for ref, fact in services.items() if not why_not(ref, fact, prices[ref])}
    return {FIELD: made} if made else {}


def signed(store: Any, ref: str) -> dict[str, Any] | None:
    """这本书现在签着的方案；没有确认过、或者不用的是空的。"""
    from . import plan as plans

    plan = None if store is None else plans.current(store)
    return ((plan or {}).get(FIELD) or {}).get(ref)


# --- 一件 ---


def prefix(fact: dict[str, Any], system: str) -> str:
    """前缀的记号：连接、地址、型号、思考写法、说明，哪一样变了都不是同一份。"""
    basis = [fact["connection"], fact["base"], fact["model"], api_protocols.thinking(fact)[0], system, MARK]
    return hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def stale(terms: dict[str, Any], rates: dict[str, Any] | None) -> bool:
    """签的时候的价和现在填的不一样了。"""
    from . import money_guard as mg

    return not mg.same_price(terms["rates"], rates)


def broken(terms: dict[str, Any], fact: dict[str, Any], now: dict[str, Any] | None) -> str:
    """签过的办法还作不作数，作数是空的。fact 是书里签的那份说明，now 是这台电脑上此刻的快照；能力放宽不拦。"""
    if words := unsupported(fact):
        return words
    if now is None:
        return "这台电脑上已经没有这个型号的资料和价，核不了缓存怎样收费"
    if words := unsupported(now):
        return words
    if least(now) > terms["least"]:
        return f"现在要满 {least(now)} 个 Token 才缓存，你确认时是 {terms['least']}"
    return "现在填的价和你确认缓存办法时的不一样了" if stale(terms, now.get("rates")) else ""


def decide(store: Any, terms: dict[str, Any], fact: dict[str, Any], request: Any, system: str, now: float) -> dict[str, Any] | None:
    """这一件带不带断点；带的交回要记进过闸事件的那几样。不够长的、写了没有下一件会读的不带。

    只看本书：同一份前缀五分钟里带着发过（多半读得到），或者还有同一道工序、同一型号的单子等着派（写了有人读）。
    """
    size = deepseek.fit_tokens(system)
    if size < terms["least"]:
        return None
    mark = prefix(fact, system)
    warm = store.conn.execute(
        "SELECT 1 FROM order_events WHERE event_type = 'gate_passed_and_reserved' AND created_at > ? AND json_extract(detail_json, '$.cache.prefix') = ? LIMIT 1",
        (now - SECONDS, mark)).fetchone() is not None
    if not warm and store.conn.execute(
            "SELECT 1 FROM work_orders WHERE process_name = ? AND model_name = ? AND status = 'pending' AND order_id != ? LIMIT 1",
            (request.process_name, request.model_name, request.order_id)).fetchone() is None:
        return None
    return {"prefix": mark, "ttl": terms["ttl"], "tokens": size, "expect": "read" if warm else "write"}


def reserved(store: Any, attempt_id: str) -> dict[str, Any] | None:
    """过闸时给这个发送号定下的；没有记过就是不带。"""
    row = None if store is None else store.conn.execute(
        "SELECT json_extract(detail_json, '$.cache') FROM order_events WHERE attempt_id = ? AND event_type = 'gate_passed_and_reserved'", (attempt_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


# --- 单子上怎么说 ---


def said(process: str, step: int) -> int:
    """这一步的说明约几个 Token。有表、有图说的件另加的话不算。"""
    return deepseek.fit_tokens(f"{PROCESS_REGISTRY.build_format_instructions(process, step_no=step)}\n{deepseek._RULES}")


def outlook(plan: dict[str, Any], est: dict[str, Any], at_once: int) -> dict[str, Any]:
    """估一估省多少，两头都给：顺着办（每步只有头几件写，后面都读到）和一次也没读到。负数是多花。不并进预计，也不减占额。"""
    from . import money_guard as mg, tokens

    schemes, rows, totals = plan.get(FIELD) or {}, [], {}
    prices = {ref: connections.rates(ref) for ref in plan["services"]}
    lost = {ref: why_not(ref, fact, prices[ref]) for ref, fact in plan["services"].items()}
    could = schemes or {ref: scheme(fact, prices[ref]) for ref, fact in plan["services"].items() if not lost[ref]}  # 没有开的，照开了估
    for row in est.get("各件", ()):
        if row["件"] not in _STEPS:
            continue
        process, step = _STEPS[row["件"]]
        ref = tokens._ref(plan, "", process)
        size, count = said(process, step), row["件数"]
        terms = could.get(ref)
        why = "" if terms else lost.get(ref) or "这个型号签的时候没有算进来"
        if terms and size < terms["least"]:
            why = f"说明约 {size} 个 Token，不到 {terms['least']}，缓存不了"
        elif terms and max(count) < 2:
            why = "只有一件，写了没有下一件读"
        made = {"step": row["件"], "process": process, "model": ref, "count": list(count), "prefix_tokens": size, "able": not why, "why": why}
        if not why:
            price = {k: mg.cells(terms["rates"][k]) for k in ("input", "cache_write", "cache_read")}
            worst, best = (_saved(price, size, n, writes) for n, writes in ((count[1], count[1]), (count[1], min(at_once, count[1]))))
            made |= {"worst": mg.text(worst), "best": mg.text(best), "currency": terms["rates"]["currency"]}
            had = totals.setdefault(terms["rates"]["currency"], [0, 0])
            had[0], had[1] = had[0] + worst, had[1] + best
        rows.append(made)
    off = [{"model": ref, "why": lost[ref] or ("你选了不用" if FIELD in plan else "你还没有选用")} for ref in plan["services"] if ref not in schemes]
    return {"on": bool(schemes), "can": bool(could), "choice": OFF if plan.get(FIELD) == {} else "on" if schemes else None, "ttl": TTL, "steps": rows, "off": off,
            "saving": [{"currency": c, "worst": mg.text(x[0]), "best": mg.text(x[1])} for c, x in totals.items()],
            "assume": ["同一步的说明逐字相同，隔不到五分钟再问才读得到", f"顺着办的那一头按同时发 {at_once} 件算，头几件都要各写一次", "没有命中过，不算进预计，也不少占上限"],
            "checked": CHECKED, "source": SOURCE}


def _saved(price: dict[str, int], size: int, count: int, writes: int) -> int:
    """count 件里 writes 件是写、其余是读，比照原样少花几纳元；多花的是负数。"""
    return ((count - writes) * size * (price["input"] - price["cache_read"]) - writes * size * (price["cache_write"] - price["input"])) // 10 ** 5


def happened(store: Any) -> list[dict[str, Any]]:
    """带过断点的件，照回件实报的说：写了几个、读了几个，比不带断点少花多少（负的是多花）。没有报的另数，不当零。照工序归拢。

    不带断点时这些 Token 都按普通输入价；别的几档一样，所以差额只看写和读这两样。没有价的件不算钱，另数。
    """
    from . import money_guard as mg

    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for r in store.conn.execute(
            """
            SELECT o.process_name, a.model_name, a.accounting_state, a.cost_estimated, json_extract(a.raw_response_json, '$.usage') AS used
            FROM order_events g JOIN send_attempts a ON a.attempt_id = g.attempt_id JOIN work_orders o ON o.order_id = a.order_id
            WHERE g.event_type = 'gate_passed_and_reserved' AND json_extract(g.detail_json, '$.cache') IS NOT NULL ORDER BY a.rowid
            """):
        row = rows.setdefault((r[0], r[1]), {"process": r[0], "model": r[1], "marked": 0, "written": 0, "read": 0, "hits": 0, "neither": 0, "unknown": 0, "unpriced": 0, "saved": 0, "currency": None})
        if r["accounting_state"] == "released":
            continue
        row["marked"] += 1
        used = json.loads(r["used"]) if r["used"] else {}
        if r["accounting_state"] != "settled" or r["cost_estimated"] or "cache_read" not in used:
            row["unknown"] += 1
            continue
        row["written"] += used["cache_write"]
        row["read"] += used["cache_read"]
        row["hits"] += used["cache_read"] > 0
        row["neither"] += not used["cache_read"] and not used["cache_write"]
        price = used.get("费率")
        if not mg.full(price):
            row["unpriced"] += 1
            continue
        hour = mg.hour_writes(used.get("原始"), used["cache_write"], True)
        put = {"cache_read": used["cache_read"], "cache_write": used["cache_write"] - hour, "cache_write_1h": hour}
        row["saved"] += sum(n * (mg.cells(price["input"]) - mg.cells(price[k])) for k, n in put.items()) // 10 ** 5
        row["currency"] = mg.currency_of(price)
    return [{**r, "saved": mg.text(r["saved"])} for r in rows.values()]
