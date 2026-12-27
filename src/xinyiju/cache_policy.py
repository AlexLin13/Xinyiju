"""主动缓存：哪些件带断点、凭什么带、值不值。只做本地决定，不发请求，也不为了攒缓存多发一件。

- **方案**签在派单里（plan 的 cache：型号引用 → 条件和当时的价）。新开的单子默认用，读者说不用的照办；签过的派单里没有这一项的，一律不带。
- **断点只有一处**：放在说明（system）那一整块的末尾。说明的字一个不改，材料、图、次序、输出封顶都不动，所以回件不受影响。
- **逐件决定**在领活过闸时做，和占额记在同一条事件里；真发时照那一条办，说明变过一个字就不发。写缓存比平常贵，
  所以只有后面确有一件会照一字不差的说明再问时才带。
- 占额不因为有缓存而少占：照输入里最贵的一档占（一小时的写价也在里面），全部没命中、过期重写都够。
- 期限两档都认得：过闸时定下哪一档，请求、核对、记账都照它。单子上现在只签五分钟的，一小时的留给隔得久的办法用。

条件的依据：https://platform.claude.com/docs/en/build-with-claude/prompt-caching 和 …/about-claude/pricing，2026-12-26 核。
有效期从写或者读的那次请求开始算；要等头一件开始回话，后面的才读得到。没有真发过，命中多少待真验。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

from . import api_protocols, connections, connector, deepseek
from .registry import PROCESS_REGISTRY

FIELD, OFF = "cache", "off"  # 派单里的那一项；读者说不用
TTL = "5m"  # 单子上签的那一档
SECONDS = {"5m": 300, "1h": 3600}  # 每一档管多久
CHECKED, SOURCE = "2026-12-26", "https://platform.claude.com/docs/en/build-with-claude/prompt-caching"
# 报价表上的一件 → 这道工序的第几步。只办一两件、下一件又不会照同样的说明问的，不列
_STEPS = {"看接缝": ("seam_observe", 1), "照录": ("transcribe", 1), "先看原页": ("proofread", 1), "对着底本核": ("proofread", 2),
          "读页复看": ("reading_review", 1), "翻译": ("translate", 1), "译文校对": ("copyedit", 1), "译文复看": ("translation_review", 1),
          "写注": ("note_write", 1)}


# --- 方案 ---


def least(fact: dict[str, Any], ttl: str = TTL) -> int | None:
    """说明至少多少 Token 才缓存得了；没有核过、不是靠标记缓存的、没有这一档期限的是空。"""
    able = fact.get("cache") or {}
    good = able.get("mode") == "marker" and ttl in (able.get("ttls") or ()) and (able.get("marks") or 0) >= 1
    return able.get("min_tokens") if good else None


def unsupported(fact: dict[str, Any], ttl: str = TTL) -> str:
    """这份服务说明能不能用；能的是空的，不能的说为什么。"""
    who, mode = f"{fact.get('host') or ''} 的 {fact.get('model') or ''}".strip(), (fact.get("cache") or {}).get("mode")
    if words := {"none": "没有缓存", "auto": "由服务商自动缓存，不需要标记，省多少无法估算"}.get(mode):
        return f"{who} {words}"
    if fact.get("protocol") not in connections.MARKED_CACHE or not api_protocols.official(fact) or not least(fact, ttl):
        return f"{who} 的缓存条件和收费没有核对过"
    return ""


def why_not(ref: str, fact: dict[str, Any], rates: dict[str, Any] | None) -> str:
    """这个型号现在为什么不能用缓存；能用是空的。缺价点名缺哪一档。"""
    from . import money_guard as mg

    if words := unsupported(fact):
        return words
    if mg.tiered(rates):
        return f"{ref} 是阶梯价，能否省钱取决于每一件的大小，没有核对过"
    if not mg.full(rates):
        return f"{ref} 缺{'、'.join(mg.lacking(rates))}价，算不出写进缓存要多花多少"
    plain, write, read = (mg.cells(rates[k]) for k in ("input", "cache_write", "cache_read"))
    if read >= plain:
        return f"{ref} 填写的缓存读价不低于输入价，不能省钱"
    if write - plain > plain - read:
        return f"{ref} 填写的缓存写价太高，写一次、读一次不能省钱"
    return ""


def scheme(fact: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    from . import money_guard as mg

    return {"ttl": TTL, "least": least(fact), "rates": mg.locked(rates), "checked": CHECKED, "source": SOURCE}


def choose(given: dict[str, Any], was: dict[str, Any] | None, services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """拼派单时定这一项，交回要并进派单的。三种样子：没有这一项（一律不带）、空表（读者说不用）、写着型号和条件（用）。

    given 里明说 on、off 的照办；没有提的，照书里现在那一种。新开的单子默认用：省不省还没有真验过，单子上写明两头的估计，读者可以关掉。
    书里签过、没有这一项的，本来用得上却没有用，就照旧不用，不替读者改；签的时候一个型号都用不上的，谈不上选过，另选型号时照新开的办。
    照旧要用的也照此刻的价重拼：价变过，单子就和签的不一样，要重新看过。
    """
    asked = given.get(FIELD)
    if asked not in (None, "on", OFF) and not isinstance(asked, dict):
        raise ValueError("缓存只能写用或者不用")
    now = asked if asked in ("on", OFF) else (was or {}).get(FIELD)
    if now == OFF or now == {}:
        return {FIELD: {}}
    if now is None and was is not None and (given is was or any(not why_not(ref, fact, fact.get("rates")) for ref, fact in was["services"].items())):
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


def prefix(fact: dict[str, Any], system: str, ttl: str = TTL) -> str:
    """前缀的记号：连接、地址、型号、思考写法、说明、期限，哪一样变了都不是同一份。"""
    basis = [fact["connection"], fact["base"], fact["model"], api_protocols.thinking(fact)[0], system, api_protocols.CACHE_MARKS[ttl]]
    return hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def stale(terms: dict[str, Any], rates: dict[str, Any] | None) -> bool:
    """签的时候的价和现在填的不一样了。"""
    from . import money_guard as mg

    return not mg.same_price(terms["rates"], rates)


def broken(terms: dict[str, Any], fact: dict[str, Any], now: dict[str, Any] | None) -> str:
    """签过的办法还作不作数，作数是空的。fact 是书里签的那份说明，now 是这台电脑上此刻的快照；能力放宽不拦。"""
    if words := unsupported(fact, terms["ttl"]):
        return words
    if now is None:
        return "本机已经没有这个型号的资料和费率，不能核对缓存的收费"
    if words := unsupported(now, terms["ttl"]):
        return words
    if least(now, terms["ttl"]) > terms["least"]:
        return f"现在要满 {least(now, terms['ttl'])} 个 Token 才缓存，你确认时是 {terms['least']}"
    return "现在的费率和确认时不同" if stale(terms, now.get("rates")) else ""


def decide(store: Any, terms: dict[str, Any], fact: dict[str, Any], request: Any, system: str, now: float) -> dict[str, Any] | None:
    """这一件带不带断点；带的交回要记进过闸事件的那几样。不够长的、写了没有下一件会读的不带。

    只看本书：同一份前缀在期限里带着发过（多半读得到），或者还有等着派的单子会照同样的说明问（写了有人读）。
    """
    size, ttl = deepseek.fit_tokens(system), ttl_for(terms, fact, request.way)
    if size < terms["least"]:
        return None
    mark = prefix(fact, system, ttl)
    warm = store.conn.execute(
        "SELECT 1 FROM order_events WHERE event_type = 'gate_passed_and_reserved' AND created_at > ? AND json_extract(detail_json, '$.cache.prefix') = ? LIMIT 1",
        (now - SECONDS[ttl], mark)).fetchone() is not None
    if not warm and not _asked_again(store, request, system):
        return None
    return {"prefix": mark, "ttl": ttl, "tokens": size, "expect": "read" if warm else "write"}


def ttl_for(terms: dict[str, Any], fact: dict[str, Any], way: str) -> str:
    """这一件带哪一档。批里的件隔多久办说不准，用一小时那一档；先即时探路的那一件跟它一样，好让整批读得到它写的。没有这一档的照签的。"""
    return "1h" if way != connector.NOW and not unsupported(fact, "1h") and least(fact, "1h") <= terms["least"] else terms["ttl"]


def _asked_again(store: Any, request: Any, system: str) -> bool:
    """等着派的单子里，还有没有一件会照一字不差的说明问到这一步。同一道工序也不一定一样：有表、有图说、合了几组的，说明里另有话。"""
    from . import unanswered

    step = request.step_no
    for row in store.conn.execute(
            "SELECT * FROM work_orders WHERE process_name = ? AND model_name = ? AND status = 'pending' AND order_id != ? AND current_step <= ? ORDER BY round_no, created_at, order_id",
            (request.process_name, request.model_name, request.order_id, step)):
        if (made := unanswered.parts_to_send(PROCESS_REGISTRY, row, None)) is None:
            continue  # 材料还没有齐，这会儿发不了
        # 还没办到这一步的，单位和材料先照它现在这一步的认：办过去以后问的就是这一步的说明
        its = unanswered.request(PROCESS_REGISTRY, row, "", request.attempt_reason, made[1], made[2], None)
        if deepseek.instructions(replace(its, step_no=step, format_instructions=PROCESS_REGISTRY.build_format_instructions(request.process_name, step_no=step))) == system:
            return True
    return False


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
            why = "只有一件，写入以后没有下一件可用"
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
            "assume": ["同一步的说明逐字相同，五分钟内再次发送才能命中", f"正常命中按同时发送 {at_once} 件计算，头几件各写入一次", "没有实际命中的记录，不计入预计，也不减少上限的占用"],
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
