"""可选的本册金额停发线：按读者所填的费率控制发送。不是平台账单的硬上限，和 Token 上限两样都要过。

- **签定的保护**是一条只添不改的成果（对象号 book）：开没开、金额、币种、各型号锁定的五档价、既往没价的件照哪份价补算。
  和委托、和读者的点头在同一个事务里写；开着的时候书库结构号是 5，免得不认得它的旧程序打开以后照样发，解除时改回 4。
- **占额**按这一件最坏能花到的数：输入上界 × 输入类里最贵的一档，加输出上界 × 输出价，再乘附加系数。和 Token 占额、
  发送号在 dispatch 领活的那一个事务里一起落库，锁定的价也记在那条事件里。以后改了价，发过的件不跟着变。
- **已花多少**每次从发送记录和那些事件现算，不另存总数。没有可信分项用量的（在途、没回音、估记）一律按占额算。
- 有一件算不出、有一件的计费方式和假设的不一样，就不再发，等读者定。

算钱只用整数，单位是纳元（10⁻⁹ 元），每一项向上取整。只对能证明上界的组合开放：官方 Anthropic 地址上的两个型号，
依据见 https://platform.claude.com/docs/en/about-claude/pricing （2026-12-25 核）：整个上下文内同价；思考算在输出里；
工作区可以指定在美国推理，全部加价 1.1 倍，所以占额一律乘 1.1。请求里不带工具、快速模式；缓存标记只认 cache_policy 过闸时定下的
那一处，它的写价本来就在占额里（取最贵的一档）。别的照样防着。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from . import api_protocols, connections, d_draft as d, decisions
from . import commission as cm
from .e_store import production_digest

KIND, FIELD, SUBJECT = "money_guard", "金额保护", "金额保护"
MODELS = ("claude-opus-5-6", "claude-sonnet-5-6")  # 能证明上界的型号；别的先不开放
PRICES = connections.RATE_KEYS
INPUTS = tuple(k for k in PRICES if k != "output")  # 互斥的输入各档；不知道会落在哪一档，占额取最贵的
PRICE_WORDS = {"input": "输入", "output": "输出", "cache_read": "缓存读", "cache_write": "缓存写（五分钟）", "cache_write_1h": "缓存写（一小时）"}
NANO, MOST = 10 ** 9, 10 ** 18  # 一元几格；再大的数一律不认（十亿元）
_PRICE_CELLS = 10 ** 8  # 填的价至多八位小数，折成整数
PLAIN, WORST = 10, 11  # 附加系数，十分之几：平常是 1，在美国推理是 1.1
EXHAUSTED, BLOCKED = "money_exhausted", "money_guard:"  # 停下的两种原因；后一种后面接说给读者听的话
NOTE = "按所填费率控制发送：发每一件以前先照最坏的价占住，占不下就不发。它不是平台账单的硬上限，实际扣费看供应商"
_CAP = re.compile(r"[0-9]{1,9}(\.[0-9]{1,9})?")
OFF = "不用"
# 开不成、签不成的每一条是哪一种，和在哪里能就地修好；没有写的就是没有办法就地修，照实说
FIXES = {"unsupported": "model", "missing_price": "price", "expired_price": "price", "tiered": "price", "currency": "price"}


class TooBig(ValueError):
    """钱数大得不像真的，或者会溢出：不算，也不发。"""


# --- 整数算钱 ---


def cells(price: Any) -> int | None:
    """每百万 Token 几块，折成整数格。没填、认不得的交回空，不当零。"""
    text = str(price).strip() if price is not None else ""
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,8})?", text):
        return None
    return int(Decimal(text) * _PRICE_CELLS)


def cost(tokens: int, price: int, factor: int = PLAIN) -> int:
    """这么多 Token 几纳元，向上取整。price 是 cells 的整数格，factor 是十分之几。"""
    if tokens < 0 or price < 0:
        raise ValueError("Token 和价都不能是负的")
    made = -(-tokens * price * factor // (10 ** 5 * PLAIN))
    if made > MOST:
        raise TooBig("这一件算出来的钱数大得不像真的")
    return made


def cents(nano: int) -> str:
    """给读者照着填的数：向上进到分。"""
    step = NANO // 100
    return text(-(-nano // step) * step)


def text(nano: int | None) -> str | None:
    """纳元写成十进制字符串，去掉尾零；算不出的照样是空。"""
    if nano is None:
        return None
    return f"{(Decimal(nano) / NANO).normalize():f}"


def nano_of(value: Any) -> int:
    """读者写的金额折成纳元。"""
    told = value.strip() if isinstance(value, str) else ""
    if not _CAP.fullmatch(told) or not (made := int(Decimal(told) * NANO)):
        raise ValueError("金额要写成大于零的数，比如 30 或者 12.5")
    if made > MOST:
        raise ValueError("金额写得太大")
    return made


def full(rates: dict[str, Any] | None) -> bool:
    """五档价是不是都填了。写成零的也不算：真服务没有不收钱的一档，照零算就等于没有保护。"""
    return all(cells((rates or {}).get(k)) for k in PRICES)


def tiered(rates: dict[str, Any] | None) -> bool:
    """价分档：整件多大就按哪一档收。上界没有照档算过，不拿头一档的价充数。"""
    return bool((rates or {}).get("tiers"))


def _gaps(rates: dict[str, Any] | None) -> list[str]:
    return [k for k in PRICES if not cells((rates or {}).get(k))]


def lacking(rates: dict[str, Any] | None) -> list[str]:
    return [PRICE_WORDS[k] for k in _gaps(rates)]


def block(kind: str, words: str, model: str | None = None, lacks: list[str] | None = None) -> dict[str, Any]:
    """一条阻碍：哪一种、哪个型号、缺哪几档、整句话、去哪里修。整句话和单子上 why_not 里的是同一句，两样都从这里出。"""
    fix = FIXES.get(kind) if kind != "past" else "price" if model else None
    return {"kind": kind, "model": model, "lacking": lacks or [], "words": words, "fix": fix}


def _said(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一句话只留头一条。"""
    seen: dict[str, dict[str, Any]] = {}
    for one in blocks:
        seen.setdefault(one["words"], one)
    return list(seen.values())


def currency_of(rates: dict[str, Any] | None) -> str:
    return str((rates or {}).get("currency") or "USD")


def locked(rates: dict[str, Any]) -> dict[str, str]:
    """要锁定的只有五档价和币种；来源、日期这些改了不算换价。"""
    return {**{k: str(rates[k]) for k in PRICES}, "currency": currency_of(rates)}


def same_price(one: dict[str, Any] | None, other: dict[str, Any] | None) -> bool:
    """价一样不一样照数比：4 和 4.0 是同一个价。"""
    return (full(one) and full(other) and currency_of(one) == currency_of(other) and all(cells(one[k]) == cells(other[k]) for k in PRICES)
            and not one.get("tiers") and not other.get("tiers"))  # 有阶梯价的还不会照档取上界，见 eligible


def worst(rates: dict[str, Any], sent: int, back: int) -> int:
    """输入至多 sent、输出至多 back 的一件，最坏几纳元。"""
    return cost(sent, max(cells(rates[k]) for k in INPUTS), WORST) + cost(back, cells(rates["output"]), WORST)


def at_most(rates: dict[str, Any], tokens: int) -> int | None:
    """账上看个大概用：照填了的几档里最贵的算；输入、输出都没填的说不出。不进闸。"""
    if cells(rates.get("input")) is None or cells(rates.get("output")) is None:
        return None
    return cost(tokens, max(c for part in (rates, *(rates.get("tiers") or ())) for k in PRICES if (c := cells(part.get(k))) is not None), WORST)


def dearest(rates: dict[str, Any], tokens: int) -> int:
    """只知道一共至多几个 Token、分不清哪一档的，全按最贵的一档。"""
    return cost(tokens, max(cells(rates[k]) for k in PRICES), WORST)


# --- 一件的用量 ---

_KNOWN = frozenset({"input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "cache_creation", "output_tokens_details",
                    "service_tier", "speed", "inference_geo", "server_tool_use", "total_tokens"})
_WRITES = {"ephemeral_5m_input_tokens": "cache_write", "ephemeral_1h_input_tokens": "cache_write_1h"}


def supported(fact: dict[str, Any] | None) -> str:
    """这份服务说明能不能证明上界；能的是空的，不能的说为什么。"""
    if not fact or fact.get("protocol") != "anthropic" or not api_protocols.official(fact) or fact.get("model") not in MODELS:
        who = f"{fact.get('host') or ''} 的 {fact.get('model') or ''}".strip() if fact else "这一件"
        return f"{who} 暂不支持金额保护：阶梯价、另收的费这些还证明不了最多花多少"
    preset = next(m for m in connections.OFFICIAL["anthropic"]["models"] if m["name"] == fact["model"])
    if (fact.get("image_tokens") or 0) < preset["image_tokens"]:  # 读者把一张图最多记几个改小了，占额就不是上界
        return f"{fact['model']} 的“一张整页图最多记几个 Token”填得比官方的 {preset['image_tokens']} 小，算不准最多花多少"
    return ""


def factor(raw: Any, fact: dict[str, Any] | None) -> int:
    """附加系数，十分之几，照回件写的推理地点。这两个型号没写地点的按 1.1；别的服务没有这一说。全仓只在这里定。"""
    geo = raw.get("inference_geo") if isinstance(raw, dict) else None
    if not fact or fact.get("protocol") != "anthropic" or not api_protocols.official(fact):
        return PLAIN
    return WORST if geo == "us" or (geo != "global" and fact.get("model") in MODELS) else PLAIN


def _odd(raw: Any) -> list[str]:
    """回件里有没有和计价假设不一样的地方：换了档、另收工具费、认不得的计费项。"""
    if not isinstance(raw, dict):
        return []
    found = [f"{words}是 {str(raw[k])[:40]}" for k, words in (("service_tier", "服务档"), ("speed", "速度档")) if raw.get(k) not in (None, "standard")]
    if raw.get("inference_geo") not in (None, "global", "us"):
        found.append(f"推理地点是 {str(raw['inference_geo'])[:40]}")
    tools, writes = raw.get("server_tool_use"), raw.get("cache_creation")
    if tools and (not isinstance(tools, dict) or any(tools.values())):
        found.append("另有工具用量")
    if isinstance(writes, dict) and any(v for k, v in writes.items() if k not in _WRITES):
        found.append("缓存写入有认不得的期限")
    found += [f"有认不得的计费项 {k[:40]}" for k, v in raw.items() if k not in _KNOWN and v]
    return found


@dataclass
class Item:
    """一次发送在钱上的样子。tokens 是各档实报；空的是没有可信的分项。"""

    attempt: str
    model: str
    state: str
    held: int  # Token：占着的，或者结了却没有分项的那个总数
    fact: dict[str, Any] | None
    tokens: dict[str, int] | None
    own: dict[str, Any] | None  # 收件时记下的价
    lock: dict[str, Any] | None  # 过闸时锁定的占额和价
    factor: int = PLAIN
    odd: list[str] = field(default_factory=list)

    @property
    def released(self) -> bool:
        return self.state == "released"

    def lacks(self, rates: dict[str, Any] | None) -> bool:
        """照这份价，用到的那几档有没有没填的。"""
        rates = connections.tier(rates, self._sent())
        return any(n and cells((rates or {}).get(k)) is None for k, n in (self.tokens or {}).items())

    def _sent(self) -> int:
        return sum(n for k, n in (self.tokens or {}).items() if k in INPUTS)

    def exact(self, rates: dict[str, Any]) -> int:
        """照实报的分项算。计费方式和标准的不一样的，按能证明的最高数：占过额的不低于占额。"""
        rates, times = connections.tier(rates, self._sent()), WORST if self.odd and (self.fact or {}).get("protocol") == "anthropic" else self.factor
        made = sum(cost(n, cells(rates[k]), times) for k, n in self.tokens.items() if n)
        return max(made, self.lock["hold_nano"]) if self.odd and self.lock else made


def hour_writes(raw: Any, write: int, timed: bool) -> int:
    """缓存写里有几个是一小时那一档。Anthropic 分两种期限，没写明、对不上的全按一小时，它不比五分钟便宜；别的服务没有这一说。"""
    if not write:
        return 0
    parts = raw.get("cache_creation") if isinstance(raw, dict) else None
    if not timed:  # 兼容写法把期限明细放在输入明细里；没有写的没有这一说
        inner = raw.get("prompt_tokens_details") if isinstance(raw, dict) else None
        if not isinstance(parts := inner.get("cache_creation") if isinstance(inner, dict) else None, dict):
            return 0
    told = isinstance(parts, dict) and all(type(v) is int for v in parts.values()) and sum(parts.values()) == write
    return parts.get("ephemeral_1h_input_tokens", 0) if told else write


def _split(used: dict[str, Any], charged: int, timed: bool) -> dict[str, int] | None:
    """实报的五档，缓存写分两种期限。对不上实记总数的不算分项。"""
    try:
        read, write, fresh, back = (used[k] for k in ("cache_read", "cache_write", "input", "output"))
    except KeyError:
        return None
    if any(type(n) is not int or n < 0 for n in (read, write, fresh, back)) or read + write + fresh + back != charged:
        return None
    hour = hour_writes(used.get("原始"), write, timed)
    return {"input": fresh, "cache_read": read, "cache_write": write - hour, "cache_write_1h": hour, "output": back}


def _item(row: Any) -> Item:
    state, estimated = row["accounting_state"], bool(row["cost_estimated"])
    used = json.loads(row["usage"]) if row["usage"] else {}
    used = used if isinstance(used, dict) else {}
    fact, raw = json.loads(row["service"]) if row["service"] else None, used.get("原始")
    charged = int(row["actual_cost_micros"] or 0) if state == "settled" else int(row["reserved_max_cost_micros"])
    own, timed = used.get("费率"), bool(fact) and fact.get("protocol") == "anthropic"
    return Item(row["attempt_id"], row["model_name"], state, charged, fact, _split(used, charged, timed) if state == "settled" and not estimated else None,
                own if isinstance(own, dict) else None, json.loads(row["money"]) if row["money"] else None,
                factor(raw, fact), _odd(raw) if timed else [f"有{api_protocols.EXTRA} {x}" for x in used.get(api_protocols.EXTRA) or ()])


def ledger(store: Any, only: list[str] | None = None) -> list[Item]:
    """每一次发送一条，照先后。价、占额、用量都从发送记录和过闸的那条事件现取。only 给了的只取那几件。"""
    some = "attempt_id IS NOT NULL" if only is None else "attempt_id IN (SELECT value FROM json_each(?))"
    told = () if only is None else (json.dumps(only),) * 2
    return [_item(row) for row in store.conn.execute(
        f"""
        SELECT a.attempt_id, a.model_name, a.accounting_state, a.cost_estimated, a.reserved_max_cost_micros, a.actual_cost_micros,
               CASE WHEN a.accounting_state = 'settled' THEN json_extract(a.raw_response_json, '$.usage') END AS usage, g.service, g.money
        FROM send_attempts a
        LEFT JOIN (SELECT attempt_id, MAX(json_extract(detail_json, '$.service')) AS service, MAX(json_extract(detail_json, '$.money')) AS money
                   FROM order_events WHERE event_type = 'gate_passed_and_reserved' AND {some} GROUP BY attempt_id) g ON g.attempt_id = a.attempt_id
        WHERE a.{some} ORDER BY a.rowid
        """, told)]


_SEEN: dict[tuple[str, str], dict[str, tuple[tuple[Any, ...], Item]]] = {}


def remembered(store: Any) -> list[Item]:
    """和 ledger 一样，只是没变过的件用上次拆好的：工作台每秒看一眼，不必每次重拆几百件回件。

    只在本进程内记着，只给人看用；闸和点头一律现读。一件变没变，凭它自己的状态和记账的数认，不看时间。
    """
    rows = [tuple(r) for r in store.conn.execute(
        "SELECT attempt_id, accounting_state, cost_estimated, actual_cost_micros, reserved_max_cost_micros FROM send_attempts ORDER BY rowid")]
    key = str(store.db_path), store.get_book_meta()["copy_id"]
    had = _SEEN.get(key, {})
    if stale := [r[0] for r in rows if r[0] not in had or had[r[0]][0] != r]:
        fresh = {x.attempt: x for x in ledger(store, stale)}
        had = {r[0]: (r, fresh[r[0]] if r[0] in fresh else had[r[0]][1]) for r in rows}
        if key not in _SEEN and len(_SEEN) >= 16:
            _SEEN.pop(next(iter(_SEEN)))
        _SEEN[key] = had
    return [had[r[0]][1] for r in rows]


# --- 签定的保护 ---


def check(content: dict[str, Any]) -> None:
    """登记处存以前核样子。"""
    if type(content["on"]) is not bool or type(content["cap_nano"]) is not int or not 0 <= content["cap_nano"] <= MOST or (content["on"] and not content["cap_nano"]):
        raise ValueError("金额保护要写明开没开、金额多少")
    if not isinstance(content["currency"], str) or not isinstance(content["token"], str) or not isinstance(content["rates"], dict) or (content["on"] and not content["rates"]):
        raise ValueError("金额保护要写明币种、价和码")
    if not all(full(r) and currency_of(r) == content["currency"] for r in content["rates"].values()):
        raise ValueError("金额保护里每个型号的五档价都要有，币种只有一种")
    if not isinstance(content["accounts"], list) or not all(full(x["rates"]) and isinstance(x["attempts"], list) for x in content["accounts"]):
        raise ValueError("金额保护里补算既往件的凭据不全")


def signed(store: Any) -> tuple[int | None, dict[str, Any] | None]:
    """最近签定的那一份和它的版本号；没签过的都是空的。解除了的也交回来，补算的凭据还在里面。"""
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind=KIND)
    return (None, None) if rec is None else (rec.version_id, rec.content)


def current(store: Any) -> dict[str, Any] | None:
    """开着的那一份；没开是空的。"""
    now = signed(store)[1]
    return now if now and now["on"] else None


def mark(store: Any) -> dict[str, Any]:
    """放进别的单子的码里：保护改过，先前看过的就不认。没签过保护的书不添这一项，原来的码不变。"""
    version = signed(store)[0]
    return {} if version is None else {FIELD: version}


def write(w: d.Writer, record: dict[str, Any]) -> None:
    """在调用者的事务里记下，结构号跟着换。"""
    from .storage import CURRENT_SCHEMA_VERSION, GUARDED_SCHEMA_VERSION

    w.save(KIND, d.BOOK_ID, record, "reader")
    w.conn.execute(f"PRAGMA user_version = {GUARDED_SCHEMA_VERSION if record['on'] else CURRENT_SCHEMA_VERSION}")
    w.store._append_event(w.conn, event_type="money_guard_set", detail={k: record[k] for k in ("on", "cap_nano", "currency", "token")}, created_at=cm._now(w.conn))


# --- 照保护算已花 ---


@dataclass
class Sum:
    """照一份保护算出来的账。unknown 是算不出可靠数的，odd 是计费方式和假设不一样的。"""

    spent: int = 0
    held: int = 0
    unknown: list[Item] = field(default_factory=list)
    odd: list[Item] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.spent + self.held


def _basis(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {a: x["rates"] for x in accounts for a in x["attempts"]}


def _worth(item: Item, basis: dict[str, Any] | None, currency: str) -> int | None:
    """这一件记几纳元；算不出的是空。先认过闸时锁定的价，再认读者签过的补算价，再认收件时记下的价。"""
    if item.lock:
        rates, hold = item.lock["rates"], item.lock["hold_nano"]
        if currency_of(rates) != currency:
            return None
        if item.tokens is None:  # 占着的、估记的、结了却没有分项的：占额不放
            return max(hold, dearest(rates, item.held) if item.state == "settled" and item.held > item.lock["input_bound"] + item.lock["output_bound"] else 0)
        return item.exact(rates)
    rates = basis or (item.own if item.tokens is not None and not item.lacks(item.own) else None)
    if rates is None or item.odd or supported(item.fact) or currency_of(rates) != currency:
        return None
    return dearest(rates, item.held) if item.tokens is None else item.exact(rates)


def tally(items: list[Item], accounts: list[dict[str, Any]], currency: str) -> Sum:
    made, basis = Sum(), _basis(accounts)
    for item in items:
        if item.released:
            continue
        if item.odd:
            made.odd.append(item)
        if (worth := _worth(item, basis.get(item.attempt), currency)) is None:
            made.unknown.append(item)
        elif item.tokens is None:
            made.held += worth
        else:
            made.spent += worth
    if made.total > MOST:
        raise TooBig("已花的钱数大得不像真的")
    return made


# --- 闸：在领活的那一个事务里调 ---


@dataclass(frozen=True)
class Verdict:
    """money 是过了闸要和占额一起记下的；why 是不准发的原因，空的就是准。short 为真的只是钱不够，等在途的结清或者读者加钱。"""

    money: dict[str, Any] | None = None
    why: str = ""
    short: bool = False
    detail: dict[str, Any] = field(default_factory=dict)


def outdated(guard: dict[str, Any], model: str, connector: Any) -> str:
    """签过的保护还管不管得住这个型号：没签过它的价、服务不支持、现在填的价变了或者分了档，说为什么；管得住是空的。"""
    price = guard["rates"].get(model)
    if price is None:
        return f"金额保护里没有签过 {model} 的价，算不出这一件最多花多少。请重新看过金额保护再签，或者解除它"
    if words := supported(connector.service(model)):
        return f"{words}。请换回支持的服务，或者解除金额保护"
    try:
        filled = connector.rates(model)
    except ValueError as exc:  # 连接表读不出来：不知道价变没变，当成变了
        return f"现在填的价读不出来，没有再发：{exc}"
    if tiered(filled):
        return f"{model} 现在填的价分档，证明不了最多花多少，没有再发。请核对所填的价，或者解除金额保护"
    if not same_price(price, filled):
        return f"{model} 现在填的价和你签金额保护时的不一样了。发过的件照当时的价记着；往下要照新价，请重新看过再签"
    return ""


def gate(store: Any, model: str, connector: Any, bound: Any) -> Verdict:
    """这一件照签定的保护准不准发。没开保护的直接过。看到的就是这一刻的账；bound 是连接照真材料算的输入、输出上界。

    服务说明和此刻的价都问连接要：真要照着发、照着记价的就是那一份。
    """
    version, guard = signed(store)
    if guard is None or not guard["on"]:
        return Verdict()
    if words := outdated(guard, model, connector):
        return Verdict(why=words)
    if bound is None:
        return Verdict(why=f"算不出 {model} 这一件最多花多少，没有再发。请重新看过金额保护，或者解除它")
    price = guard["rates"][model]
    try:
        hold = worst(price, bound.input_tokens, bound.output_tokens)
        found = tally(ledger(store), guard["accounts"], guard["currency"])
        if found.total + hold > MOST:
            raise TooBig("已花的加上这一件，钱数大得不像真的")
    except TooBig as exc:
        return Verdict(why=f"{exc}，没有再发。请核对所填的价")
    if found.odd:
        return Verdict(why=f"有 {len(found.odd)} 件的计费方式和签的时候假设的不一样（{'；'.join(found.odd[0].odd)}），这几件按能证明的最高数记着。"
                           "往下的钱算不准了，没有再发。请到服务商那里核对；要接着办，得先解除金额保护")
    if found.unknown:
        return Verdict(why=f"有 {len(found.unknown)} 件算不出可靠的钱数，没有再发。请重新看过金额保护")
    detail = {"cap_nano": guard["cap_nano"], "spent_nano": found.spent, "held_nano": found.held, "needed_nano": hold}
    if found.total + hold > guard["cap_nano"]:
        return Verdict(why="钱不够", short=True, detail=detail)
    return Verdict({"hold_nano": hold, "input_bound": bound.input_tokens, "output_bound": bound.output_tokens, "rates": price,
                    "factor": f"{WORST / PLAIN}", "guard": version}, detail=detail)


def stray(store: Any, attempt_id: str, bound: Any) -> str:
    """写请求头以前最后核一次：开着保护的书，这个发送号要有过闸时占下的钱，上下界也没有变大。可以发是空的。

    领活的闸已经拦过；这里防的是绕开领活直接来发，和过闸以后要发的东西变了。
    """
    if store is None or current(store) is None:
        return ""
    row = store.conn.execute("SELECT json_extract(e.detail_json, '$.money') FROM order_events e JOIN send_attempts a ON a.attempt_id = e.attempt_id "
                             "WHERE e.attempt_id = ? AND e.event_type = 'gate_passed_and_reserved' AND a.accounting_state = 'reserved'", (attempt_id,)).fetchone()
    lock = json.loads(row[0]) if row and row[0] else None
    if lock is None:
        return "这本书开着金额保护，这一件没有先占下钱，没有发送"
    if bound.input_tokens > lock["input_bound"] or bound.output_tokens > lock["output_bound"]:
        return "过闸以后要发的东西变大了，占下的钱不够它最坏的数，没有发送"
    return ""


# --- 能不能开 ---


def _backfill(items: list[Item], had: list[dict[str, Any]], rates: Callable[[str], dict[str, Any] | None], currency: str) -> tuple[list[dict[str, Any]], list[Item], list[dict[str, Any]]]:
    """既往件里没有锁定价、也没有记全价的，照现在所填的价补算。交回（凭据，这次新补的几件，补不了的为什么）。先前签过的凭据照旧。"""
    accounts, known = [dict(x) for x in had], _basis(had)
    fresh: list[Item] = []
    why: dict[str, list[Any]] = {}  # 为什么 → [几件, 填好哪个型号的价就行, 缺哪几档]
    for item in items:
        model, lacks = None, []
        if item.released or item.lock or item.attempt in known:
            continue
        words = supported(item.fact) or ("；".join(item.odd) and f"有一件的{'；'.join(item.odd)}，计费方式和标准的不一样")
        if not words and item.tokens is not None and not item.lacks(item.own):
            words = "" if currency_of(item.own) == currency else f"发过的件有的按 {currency_of(item.own)} 记价，和现在的 {currency} 不是一种币"
            if not words:
                continue
        price = rates(item.model)
        if not words and not full(price):
            words, model, lacks = f"发过的件用过 {item.model}，没有填齐它的{'、'.join(lacking(price))}价，补不出已花多少", item.model, _gaps(price)
        if not words and currency_of(price) != currency:
            words, model = f"{item.model} 填的是 {currency_of(price)}，和 {currency} 不是一种币", item.model
        if words:
            why.setdefault(words, [0, model, lacks])[0] += 1
        else:
            fresh.append(item)
    for ref in dict.fromkeys(x.model for x in fresh):
        accounts.append({"model": ref, "rates": locked(rates(ref)), "attempts": [x.attempt for x in fresh if x.model == ref]})
    return accounts, fresh, [block("past", f"既往的件算不出可靠的钱数：{words}（{n} 件）", model, lacks) for words, (n, model, lacks) in why.items()]


def eligible(plan: dict[str, Any] | None, store: Any = None, *, rates: Callable[[str], dict[str, Any] | None] | None = None,
             items: list[Item] | None = None) -> dict[str, Any]:
    """照这份派单和已经发生的账，能不能开。交回 {"can","why_not","blocks","currency"}，另带开起来要锁的价、补算凭据和已花。

    blocks 是逐条的阻碍，见 block；why_not 就是它们的整句话，一条对一条。
    """
    rates = rates or connections.rates
    made: dict[str, Any] = {"can": False, "currency": None, "rates": {}, "accounts": [], "fresh": [], "sum": None}
    why: list[dict[str, Any]] = []
    _weigh(made, why, plan, store, rates, items)
    why = _said(why)
    return {**made, "can": not why, "blocks": why, "why_not": [b["words"] for b in why]}


def _weigh(made: dict[str, Any], why: list[dict[str, Any]], plan: dict[str, Any] | None, store: Any, rates: Callable[[str], dict[str, Any] | None],
           items: list[Item] | None) -> None:
    """eligible 的正身：阻碍一条条添进 why，别的几样填进 made。"""
    from . import deepseek

    if not plan or not plan.get("services"):
        why.append(block("no_service", "这本书还没有选用自己的服务和模型，或者是不花真钱的样书，用不上金额保护"))
        return
    prices = {ref: rates(ref) for ref in sorted(plan["services"])}
    why += [block("unsupported", w, ref) for ref, f in plan["services"].items() if (w := supported(f))]
    why += [block("missing_price", f"{ref} 还没有填齐：缺{'、'.join(lacking(p))}价（五档都要，缓存写分五分钟和一小时）", ref, _gaps(p))
            for ref, p in prices.items() if not supported(plan["services"][ref]) and not full(p)]
    why += [block("tiered", f"{ref} 填的是分档的阶梯价，占额还不会按档取上界，暂不支持金额保护", ref) for ref, p in prices.items() if tiered(p)]
    why += [block("expired_price", f"{ref} 的价只管到 {p['expires']}，已经过期，请重新核过价", ref) for ref, p in prices.items() if connections.expired(p)]
    kinds = {currency_of(p) for p in prices.values() if p}
    if len(kinds) > 1:
        why.append(block("currency", f"几个型号填的不是一种币（{'、'.join(sorted(kinds))}），不能相加"))
    if len(kinds) != 1:
        return
    made["currency"] = currency = next(iter(kinds))
    if store is not None:
        if deepseek.broken_ceiling(store, "api"):
            why.append(block("ceiling", "先前有一件的用量超过了发出以前算的最高数，算上限的办法靠不住了"))
        items = ledger(store) if items is None else items
        made["accounts"], made["fresh"], cannot = _backfill(items, (signed(store)[1] or {"accounts": []})["accounts"], rates, currency)
        why += cannot
        try:
            made["sum"] = found = tally(items, made["accounts"], currency)
        except TooBig as exc:
            why.append(block("too_big", str(exc)))
            return
        if found.odd and not cannot:
            why.append(block("odd", f"有 {len(found.odd)} 件的计费方式和标准的不一样（{'；'.join(found.odd[0].odd)}），证明不了最多花多少"))
        elif found.unknown and not cannot:
            why.append(block("past", f"有 {len(found.unknown)} 件算不出可靠的钱数"))
    made["rates"] = {ref: locked(p) for ref, p in prices.items() if full(p)}


# --- 单子上的那一格 ---


def asked(ask: Any) -> dict[str, Any] | None:
    """读者交来的 {"on","cap"}，只核样子；没带是空。"""
    if ask is None:
        return None
    if not isinstance(ask, dict) or type(ask.get("on")) is not bool or not isinstance(ask.get("cap") or "", str):
        raise ValueError("金额保护写得不对：要写开不开，和金额")
    if ask["on"] and (ask.get("cap") or "").strip():
        nano_of(ask["cap"])
    return {"on": ask["on"], "cap": (ask.get("cap") or "").strip()}


def typed(value: str) -> dict[str, Any]:
    """命令行上的 --金额：一个数是开到多少，“不用”是解除，空着是要开还没写多少。"""
    import argparse

    if value == OFF:
        return {"on": False, "cap": ""}
    try:
        nano_of(value) if value.strip() else None
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return {"on": True, "cap": value}


def argv(ask: Any) -> list[str]:
    """工作台交来的那一格写成命令行的样子；没带是空的，照旧。"""
    told = asked(ask)
    return [] if told is None else [f"--金额={told['cap'] if told['on'] else OFF}"]


def propose(store: Any, plan: dict[str, Any] | None, ask: Any = None, *, largest: dict[str, int] | None = None, est: dict[str, Any] | None = None,
            rates: Callable[[str], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """一张单子上金额保护那一格，和点了头要写的那一份。

    ask 不带就是照旧：没开的还是没开，开着的还是签的那一份。可是价、型号或者要补算的件和签的时候不一样了，就要重签；
    没有明确带着金额来签的一律不许点，不替读者照新价签。所有单子都从这里过，只有这一条规矩。
    交回 {"view": 给界面的, "record": 点头要写的（不用动是空的）, "basis": 放进码的, "why": 为什么不能照这样点头}；why 也并进 view 的 why_not。
    view 的 blocks 和 why_not 一条对一条；另有两种不是保护本身的阻碍：amount 是金额没写或者写低了，resign 是要重签。
    """
    want, (version, was) = asked(ask), (None, None) if store is None else signed(store)
    now = was if was and was["on"] else None
    on = want["on"] if want else bool(now)
    items = None if store is None or not plan else ledger(store)
    can = eligible(plan, store, rates=rates, items=items)
    kept = can["accounts"] or (was or {"accounts": []})["accounts"]
    cap = (nano_of(want["cap"]) if want["cap"] else None) if want and on else now["cap_nano"] if on else None  # 要开就要写明多少，空着不替他沿用
    total, why, record = can["sum"], [], None  # why 是一条条的阻碍，见 block
    if on:
        why += can["blocks"]
        if cap is None:
            why.append(block("amount", "先写金额保护的累计金额"))
        elif total and cap < total.total:
            why.append(block("amount", f"金额不能低于已经花掉和占着的 {text(total.total)} {can['currency']}"))
        if not why:
            record = {"on": True, "cap_nano": cap, "currency": can["currency"], "rates": can["rates"], "accounts": kept, "token": ""}
            if now and _same(now, record):
                record = None
    elif now:
        record = {"on": False, "cap_nano": 0, "currency": now["currency"], "rates": {}, "accounts": kept, "token": ""}
    stale = bool(now and want is None and (record or why))
    if stale:
        first = next((b for b in why if b["fix"]), why[0] if why else block("resign", ""))  # 几条并成一句的，修复入口给头一条修得了的
        why, record = [{**first, "words": f"这本书开着金额保护，照现在这样接不下去：{'；'.join(b['words'] for b in why)}。要么改回来，要么解除保护" if why else
                        "价、型号或者要补算的件和签金额保护的时候不一样了。要接着办，先把五档价逐档核过，连金额一起重签；或者解除保护"}], None
    view = _view(now, on, want, cap, can, largest, est)
    view["on"] = on and (bool(now) or not why)  # 开不成的不写成开着
    view["resign"], view["blocks"] = stale, _said([*why, *(() if on else can["blocks"])])
    view["why_not"], why = [b["words"] for b in view["blocks"]], [b["words"] for b in why]
    basis = {} if version is None and not on else {FIELD: {"版": version, "签": record and production_digest(record), "已花": total and [total.spent, total.held]}}
    return {"view": view, "record": record, "basis": basis, "why": why, "spent_nano": total and total.total}


def _same(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """和签着的是不是一回事：金额、币种、补算的一样，价照数比一样。"""
    return all(one[k] == other[k] for k in ("on", "cap_nano", "currency", "accounts")) and one["rates"].keys() == other["rates"].keys() \
        and all(same_price(one["rates"][r], other["rates"][r]) for r in one["rates"])


def _next(can: dict[str, Any], largest: dict[str, int] | None) -> int | None:
    """largest：{"model","input","output"} 是真量过的下一件；{"total"} 只有一个估的总数，照最贵的一档算。"""
    if not largest or not can["rates"]:
        return None
    if "input" in largest:
        price = can["rates"].get(largest["model"])
        return None if price is None else worst(price, largest["input"], largest["output"])
    return max(dearest(p, largest["total"]) for p in can["rates"].values())


def _view(now: dict[str, Any] | None, on: bool, want: dict[str, Any] | None, cap: int | None, can: dict[str, Any], largest: dict[str, int] | None,
          est: dict[str, Any] | None) -> dict[str, Any]:
    total, one, back = can["sum"], _next(can, largest), None
    known = total is not None and not total.unknown and can["currency"] is not None
    if total is None and can["currency"] and not can["why_not"]:
        total, known = Sum(), True  # 还没建书，一件都没发过
    left = cap - total.total if on and cap is not None and known else None
    sign, words = can["currency"] or (now or {}).get("currency") or "", [NOTE]
    if can["fresh"] and total is not None:
        back = tally(can["fresh"], can["accounts"], sign).total
        words.append(f"先前有 {len(can['fresh'])} 件发出时没有记全价，照现在所填的价补算约 {text(back)} {sign}，计进已花；开起来就是同意照这样补算。原来的记录不改")
    if on and can["rates"]:
        words += [f"要锁定的 {ref} 五档价，每百万 Token：" + "，".join(f"{PRICE_WORDS[k]} {r[k]}" for k in PRICES) + f"（{r['currency']}）" for ref, r in can["rates"].items()]
        words += [f"{ref} 的五分钟缓存写填得不比一小时的便宜，请核一下是不是填错了格" for ref, r in can["rates"].items() if cells(r["cache_write"]) >= cells(r["cache_write_1h"])]
    if total is not None and total.odd:
        words.append(f"有 {len(total.odd)} 件的计费方式和标准的不一样，按能证明的最高数记着，说不准")
    if now and on and cap != now["cap_nano"]:
        words.append(f"金额从 {text(now['cap_nano'])} 改成 {text(cap)} {sign}")
    if now and not on:
        words.append("解除以后只剩 Token 上限管着，花多少钱不再拦")
    if left is not None and one is not None and one > left:
        words.append(f"还能用 {text(left)} {sign}，下一件最多可能占到 {text(one)}，多半一发就停")
    return {"on": on, "can": can["can"], "why_not": can["why_not"], "blocks": can["blocks"], "currency": can["currency"], "granted": text(now["cap_nano"]) if now else None,
            "asked": (want["cap"] or None) if want and want["on"] else None, "will_be": text(cap) if on else None,
            "spent": text(total.spent) if known else None, "held": text(total.held) if known else None, "left": text(left), "next": text(one),
            "note": NOTE, "words": "。".join(words) + "。", "now": bool(now), "expected_total": _expected(can, total if known else None, est), "suggest": _suggest(can, total if known else None, one, est),
            "odd": len(total.odd) if total else 0, "prices": [{"model": ref, **r, "names": dict(PRICE_WORDS)} for ref, r in can["rates"].items()], "backfill": {"items": len(can["fresh"]), "amount": text(back)}}


def _expected(can: dict[str, Any], total: Sum | None, est: dict[str, Any] | None) -> list[str] | None:
    """已花和占着的，加这张单子照所填的价往下还要的，低高两头；说不出的是空。"""
    if est is None or total is None or any(r["型号引用"] not in can["rates"] for r in est["分项"]):
        return None
    ends = (("低", "高") if all("低输入" in r for r in est["分项"]) else ("预计", "预计"))
    return [text(total.total + sum(cost(r[e + "输入"], cells(p["input"])) + cost(r[e + "输出"], cells(p["output"]))
                                   for r in est["分项"] for p in [can["rates"][r["型号引用"]]])) for e in ends]


def too_little(view: dict[str, Any]) -> list[str]:
    """真量过的这一件，金额保护里剩的放不放得下。"""
    if view["on"] and view["left"] is not None and view["next"] is not None and Decimal(view["next"]) > Decimal(view["left"]):
        return [f"金额保护还剩 {view['left']} {view['currency']}，这一件最多可能占到 {view['next']}，不够"]
    return []


def _suggest(can: dict[str, Any], total: Sum | None, one: int | None, est: dict[str, Any] | None) -> str | None:
    """替读者起个头的金额：已花的，加预计的一倍半，至少放得下预计再加几件同时在外。和建议的 Token 上限一个办法，不填进去。"""
    from .config import DEFAULT_CONFIG

    if est is None or total is None or one is None or any(r["型号引用"] not in can["rates"] for r in est["分项"]):
        return None
    likely = sum(cost(r["预计输入"], cells(p["input"])) + cost(r["预计输出"], cells(p["output"])) for r in est["分项"] for p in [can["rates"][r["型号引用"]]])
    need = total.total + max(likely * 3 // 2, likely + one * DEFAULT_CONFIG.max_in_flight_orders)
    return text(-(-need // (NANO // 10)) * (NANO // 10))


def take(store: Any, plan: dict[str, Any] | None, ask: Any, token: str) -> dict[str, Any] | None:
    """别的单子点头时，在它的事务里照同样的选择重拼一次，交回要一起写下的保护；不用动的是空的。"""
    return grantable(propose(store, plan, ask), token)


def grantable(offer: dict[str, Any], token: str) -> dict[str, Any] | None:
    """点头那一刻：不能照这样点的抛出来；要写保护的交回那一份，带上这张单子的码。"""
    if offer["why"]:
        raise ValueError("；".join(offer["why"]))
    return None if offer["record"] is None else {**offer["record"], "token": token}


# --- 单独一张：中途启用、改高、改低、解除 ---


def offer(store: Any, ask: Any = None, *, largest: dict[str, int] | None = None) -> dict[str, Any]:
    """中途改保护的那一张。没有要改的，码是空的。"""
    from . import plan as plans

    plan = plans.current(store) if cm.current(store) is not None else None
    made = propose(store, plan, ask, largest=largest)
    code = None
    if made["record"] is not None and not made["why"]:
        code = cm.token_of({"单子": SUBJECT, **decisions.identity(store), **cm.stops(store), "委托": cm.adopted_version(store, "commission"), **made["basis"]})
    return {**made, "token": code}


def accept(store: Any, token: str, ask: Any) -> bool:
    """照码改。同一张点过了的交回假，什么都不写。"""
    with d.writing(store) as w:
        if any(x.token == token and x.subject == SUBJECT for x in decisions.listed(store, decisions.SIGN)):
            return False
        made = offer(store, ask)
        record = grantable(made, token)
        if record is None or made["token"] != token:
            raise cm.StaleConfirmation("给的码对不上现在的金额保护：保护、价、金额或者账变过。请看过新的再点")
        said, _ = decisions.record(w.conn, decisions.SIGN, SUBJECT, token, {"开": record["on"], "金额": text(record["cap_nano"]), "币种": record["currency"]})
        write(w, record)
        decisions.use(w.conn, said, f"{SUBJECT} {signed(store)[0]}")
        return True
