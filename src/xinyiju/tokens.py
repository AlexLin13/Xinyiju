"""Token 怎么估、怎么看：新书（连接 api）的账上整数就是 Token。这里只算数和读账，不写库、不发请求、不碰费率文件。

三个数分清，不能互相顶替：
- 预计：照件数和每件大约多少字估的，平平顺顺办下来约用多少。很粗，只给人看。
- 建议上限：已经花掉和占着的＋这一次要准的那一段的预计再加余量（见 suggest_cap）。是替读者起的头，读者可改，改了才算数。
- 发前守得住的上界：每一件发出以前，连接照真实材料算的占额（输入上界＋输出封顶）。只有它进闸，上限靠它守住。
  这里的“最高”照件数账和输出封顶估出来，材料多长还是猜的，不是这个上界。

全书、一段要用多少照两种情景估，在 scenes；这里照件数估的那一份管改书的单子、“最高”和“单件最大”。
件数的名目、每件多大沿用 pricing.py 那一张表，这里不抄第二份。
plan 是整份派单 {"default","processes","second","services":{型号引用: 服务事实}}。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from . import api_protocols, connections, d_draft, deepseek, money_guard, pricing
from .config import DEFAULT_CONFIG
from .registry import PROCESS_REGISTRY

UNIT, UNKNOWN = "Token", "未知"
# 型号没写一张图最多几个 Token 时估“预计”用的数：取连接表里官方 Anthropic 型号的那一个。
# 只用来估；发出以前的占额不许用它，缺这一项连接会拦下。
IMAGE_TOKENS_GUESS = 4784
MARGIN = Decimal("1.5")  # 建议上限在预计上放的余量（待试验）
CAP_STEP = 10_000  # 建议上限向上凑到这个整数
_PARTS = ("input", "cache_read", "cache_write", "output")
# 原文每个字（字母）译出来约几个字：照 quote._counts 的“中文大约是西文字母数的一半以下”（待试验）。一个中文字记一个 Token。
TRANSLATED_PER_CHAR = 0.5
# 按批办的几件，材料里带几份本批的字（翻译带原文；校对、复看带原文和译文）。_SIZES 里的数是照每批这么多原文定的：
# 每页约 _TOKENS_PER_PAGE 个、每批约一又三分之一页（_whole_counts 的批数是页数×0.75）。其余是说明和前后文。
_BATCH_COPIES = {"翻译": 1, "译文校对": 2, "译文复看": 2}
_BATCH_SOURCE = round(pricing._TOKENS_PER_PAGE / 0.75)
# 带全书的材料除了字，还有段号、角色这些记号：每页约几个 Token。照合成书通书实发材料减原文量的（每段约 90、每页不到三段；待试验）
_MARKS_PER_PAGE = 240
_PAGE_OUT = ("照录", "重抄")  # 回件就是这一页的字
_PAGE_IN = ("对校", "试读页补查后缝", "复看", "更强型号再看")  # 材料里带着这一页抄出来的字

LargestBound = Callable[[dict[str, Any], str], "int | None"]
Rates = Callable[[str], "dict[str, Any] | None"]


# --- 显示 ---


def short(n: int | float | Decimal | None) -> str:
    """给人看的短写法，和网页同一套：不足一千照写，往上 K、M，最多两位小数；不是整整好的加“约”，舍入会跨到下一档的写 <1M。

    空的是未知，不当零。估算里的小数先四舍五入成整个 Token。只用于显示，算账不许经过它。自带“约”，前面不要再写一个。
    """
    if n is None:
        return UNKNOWN
    if isinstance(n, bool) or not Decimal(str(n)).is_finite():
        raise ValueError("要给一个数")
    count = int(Decimal(str(n)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    sign, count = "-" if count < 0 else "", abs(count)
    if count < 1000:
        return f"{sign}{count}"
    unit, mark = (1_000_000, "M") if count >= 1_000_000 else (1000, "K")
    cents = (count * 100 + unit // 2) // unit
    if mark == "K" and cents >= 100_000:
        return "约-1M" if sign else "<1M"
    tail = f"{cents % 100:02d}".rstrip("0")
    return f"{'' if cents * unit == count * 100 else '约'}{sign}{cents // 100:,}{tail and '.' + tail}{mark}"


def span(low: int | float | Decimal, high: int | float | Decimal) -> str:
    """低高两头：两头一样只写一个；“约”只在最前面写一次。"""
    one, two = short(low), short(high)
    return one if one == two else f"{one}–{two.removeprefix('约') if one.startswith('约') else two}"


# --- 估 ---


def _ref(plan: dict[str, Any], label: str, process: str) -> str:
    if label == "更强型号再看" and plan.get("second"):
        return plan["second"]
    return (plan.get("processes") or {}).get(process) or plan["default"]


def _output_cap(process: str, load: deepseek.Load, fact: dict[str, Any]) -> int:
    """一次发送最多写多少。分两步的工序，件数里两步都算着，不分哪一件是哪一步，一律照写得多的那一步。"""
    most = max(deepseek.max_tokens(process, step, load) for step in (1, 2))
    limit = fact.get("max_output_tokens")
    return most if limit is None else min(most, limit)


def estimate(counts: dict[str, int], plan: dict[str, Any], page_count: int, *, whole: int | None = None,
             whole_chars: int | None = None, largest_bound: LargestBound | None = None) -> dict[str, Any]:
    """件数折成 Token。counts 是“报价单上的一件 → 几件”。

    预计＝预计输入＋预计输出。最高是每件发满 SENDS_EACH 次、每次写满、材料照四倍估数；单件最大是其中一次发送最大的那个数。
    分项照 工序×型号引用 归拢。图的 Token 用了猜的数时，words 里说明。

    whole 是整本原文照 deepseek.fit_tokens 量的 Token 数，whole_chars 是原文字数；给了就照实际长短估，不给照每页约数。
    largest_bound(服务事实, 工序名) 是连接给的这道工序一次最多占多少；给了的话，单件最大取它和估数里大的。
    """
    counts = {k: n for k, n in counts.items() if n}
    services = plan.get("services") or {}
    standard = pricing._TOKENS_PER_PAGE
    per_page = standard if whole is None or page_count <= 0 else whole / page_count
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    largest, guessed, each = 0, set(), {}
    for label, n in counts.items():
        process, images, text, out = pricing._SIZES.get(label, pricing._OTHER)
        more_in, more_out, items = pricing._GROWS.get(label, (0, 0, 0))
        split = n if label == "通读" else 1  # 通读几份合起来带一遍译稿，别的每件都带全书
        share = page_count / split
        if whole is None:
            text += round(more_in * share)
        else:
            marks = _MARKS_PER_PAGE * page_count if more_in == standard else 0
            text += round((whole * more_in / standard + marks) / split)
            if copies := _BATCH_COPIES.get(label):
                text += round(copies * (whole / n - _BATCH_SOURCE))
                if label == "翻译":
                    out = round(out * whole / n / _BATCH_SOURCE)
            denser = max(per_page, standard)  # 按页的几件只往上调：疏书实发的材料并不比原来的估数少
            if label in _PAGE_IN:
                text += round(denser - standard)
            if label in _PAGE_OUT:
                out = round(out * denser / standard)
        out += round(more_out * share)
        if label in pricing._SHORT_BOOK:  # 短书另带全书译文
            if whole_chars is not None:
                translated = int(whole_chars * TRANSLATED_PER_CHAR)
            else:
                translated = standard * page_count  # 没有原文字数时沿用 pricing.py 的比法
            if translated <= DEFAULT_CONFIG.whole_text_chars:
                text += translated
        ref = _ref(plan, label, process)
        fact = services.get(ref) or {}
        each_image = fact.get("image_tokens")
        if images and each_image is None:
            each_image = IMAGE_TOKENS_GUESS
            guessed.add(ref)
        pictures = images * (each_image or 0)
        load = deepseek.Load(units=pricing._UNITS_EACH, items=math.ceil(items * share), text=text)
        most = pictures + 4 * text + deepseek.FRAME_TOKENS + _output_cap(process, load, fact)
        bound = largest_bound(fact, process) if largest_bound else None
        largest = max(largest, most, bound or 0)
        # 真占额的那个最坏数：说明、最低输出（连思考）照连接给的，材料照四倍，比平常写得长的再加上
        each[label] = most if bound is None else pictures + 4 * text + deepseek.FRAME_TOKENS + bound + max(0, _output_cap(process, load, fact) - _output_cap(process, deepseek.Load(), fact))
        row = rows.setdefault((process, ref), {"工序": process, "型号引用": ref, "件数": 0, "预计输入": 0, "预计输出": 0, "最高": 0})
        row["件数"] += n
        row["预计输入"] += n * (pictures + text)
        row["预计输出"] += n * out
        row["最高"] += n * pricing.SENDS_EACH * most
    parts = list(rows.values())
    words = [f"{ref} 没写一张页图最多记几个 Token，预计里暂按每张 {IMAGE_TOKENS_GUESS} 个估" for ref in sorted(guessed)]
    return {"件数": counts, "预计": sum(r["预计输入"] + r["预计输出"] for r in parts), "最高": sum(r["最高"] for r in parts),
            "单件最大": largest, "各件最大": each, "分项": parts, "words": words}


def density(store: Any) -> tuple[int, int] | None:
    """(每页原文约几个 Token, 每页几个字)，照已经抄出来的页现算；空白页也算一页，略过的页眉页码不算字。没有抄出字来交回 None。"""
    if store.get_adopted_artifact(d_draft.BOOK_ID, artifact_kind="page_manifest") is None:
        return None
    pages = d_draft.transcripts(store).values()
    texts = ["".join(b["text"] for b in page.content["blocks"] if b["role"] != "略过") for page in pages]
    chars = sum(map(len, texts))
    if not chars:
        return None
    return round(sum(map(deepseek.fit_tokens, texts)) / len(texts)), round(chars / len(texts))


def needed_cap(spent: int, est: dict[str, Any]) -> int | None:
    """选了批处理的单子，上限至少给到多少才放得下最大的一轮同时在外：已花的，加这一段往高里估的用量，再加那一轮每件都照最坏的占。没选的是空。

    占额办完就放，不是会花掉的数。读完书件数比估的还多的，到装不下的那一轮照平常“上限不够”停下。
    """
    out = est.get("批处理占用")
    return None if not out else spent + est["高"] + out


def suggest_cap(spent: int, est: dict[str, Any] | int, largest_single: int,
                at_once: int = DEFAULT_CONFIG.max_in_flight_orders) -> int:
    """建议上限（累计总数，和总账同一个口径）。spent 是已经花掉和占着的，est 是这一次要准的那一段还要办的“预计”。

    推导：闸是“已花和占着的＋这一件的占额 ≤ 上限”才发。办到末尾，账上约是 已花＋预计，同时在外的几件各占着一份最大占额，
    所以要放得下 预计＋单件最大占额×同时在外件数；另外预计本身很粗，至少放 预计×余量。两样取大的，再向上凑整。
    它不保证够用（预计会偏），也不是发前上界；只替读者起个头，不填进上限，要读者自己点“采用建议”再确认。

    只算这一次拟准的范围：开书只管识书和试读，办到定名只管读页和定名，办到成书管到附项。单另加一件的（试译）只加那一件的占额。
    """
    likely = est["预计"] if isinstance(est, dict) else est
    need = max(math.ceil(likely * MARGIN), likely + largest_single * at_once, needed_cap(0, est) or 0 if isinstance(est, dict) else 0)
    return -(-(spent + need) // CAP_STEP) * CAP_STEP


# --- 钱（只供参考） ---


def _rate(rates: dict[str, Any] | None, key: str) -> Decimal | None:
    """每百万 Token 几美元。空着、认不得的当没填，不当零。"""
    value = (rates or {}).get(key)
    if value is None or not str(value).strip():
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def _usd_text(amount: Decimal, *, at_least: bool) -> str:
    """一分钱以上写到分，不到一分写四位，再小写“不到 $0.0001”。写“至少”的往下舍，不能说多了。"""
    if amount == 0:
        return "$0"
    if amount < Decimal("0.0001"):
        return "不到 $0.0001"
    step = Decimal("0.01") if amount >= Decimal("0.01") else Decimal("0.0001")
    return f"${amount.quantize(step, rounding=ROUND_DOWN if at_least else ROUND_HALF_UP):f}"


def dollars(rows: list[dict[str, Any]], rates: Rates | None = None) -> dict[str, Any]:
    """照费率用 Decimal 算钱。价另写了币种的照那个币种，几种币各说各的，不换算、不混加。两种行：

    - 已经发生的件（detail 的 items）：只用它自己记着的费率，费率表后来改了旧件不变；rates 参数用不上。
    - 预计的分项（estimate 的“分项”）：照 rates(型号引用) 现在的费率算。

    缺价不当零：用量不是零的那一样没有费率，这件就记“没填费率”，填了的部分照算，总数写“至少约”。
    没受理的不算件；占着的、按最高暂记的、没有分项的记“没有分项用量”。
    交回 {"usd": 美元那一份，不舍入的十进制字符串（没有是 None）, "totals": 各币种的, "known": 算没算出一点, "words",
    "unpriced": 缺费率几件, "unknown": 没有分项用量几件}。
    """
    totals: dict[str, Decimal] = {}
    priced, unpriced, unknown = False, 0, 0
    for row in rows:
        if "预计输入" in row:
            count, own = row["件数"], _price_of(row, rates) if rates else None
            tokens = {"input": row["预计输入"], "output": row["预计输出"]}
        elif row["input"] is None:
            unknown += bool(row["charged"])
            continue
        else:
            count, own = 1, connections.tier(row["rates"], row["input"] + row["cache_read"] + row["cache_write"])
            hour = row.get("cache_write_1h") or 0
            tokens = {**{k: row[k] for k in _PARTS}, "cache_write": row["cache_write"] - hour, "cache_write_1h": hour}
        missing = bool(row.get("extra"))  # 有认不得的计费项：认得的照算，总数只能说至少
        for key, number in tokens.items():
            if not number:
                continue
            if (rate := _rate(own, key)) is None:
                missing = True
            else:
                currency = str(own.get("currency") or "USD")
                totals[currency], priced = totals.get(currency, Decimal(0)) + number * rate * Decimal(row.get("times") or 1) / 1_000_000, True
        unpriced += count * missing
        priced = priced or not missing  # 用量是零的件：不用费率就知道是 $0
    gaps = [f"{n} {what}" for n, what in ((unpriced, "件没填费率"), (unknown, "件没有分项用量")) if n]
    if not totals and (priced or not gaps):
        totals["USD"] = Decimal(0)  # 一件都没花，不用知道价
    told = "，另加 ".join(_usd_text(x, at_least=bool(gaps)).replace("$", _SIGNS.get(c, f"{c} ")) for c, x in totals.items())
    result = {"usd": f"{totals['USD']:f}" if "USD" in totals else None, "totals": {c: f"{x:f}" for c, x in totals.items()},
              "known": bool(totals), "unpriced": unpriced, "unknown": unknown}
    if not gaps:
        return {**result, "words": f"约 {told}"}
    if not totals:
        return {**result, "words": f"算不出钱数：有 {'，'.join(gaps)}"}
    return {**result, "words": f"至少约 {told}，另有 {'，'.join(gaps)}"}


def _price_of(row: dict[str, Any], rates: Rates) -> dict[str, Any] | None:
    """预计的一行照哪份价：走批处理的只认填过的批处理价，没填就是没有，不拿平时价打折顶替。"""
    own = rates(row["型号引用"])
    return connections.batch_price(own) if row.get("批处理") else own


def flat(est: dict[str, Any]) -> dict[str, Any]:
    """只有一个数的估计，低、高两头写成一样，和两种情景的那种一样用。"""
    rows = [{**r, **{side + k: r["预计" + k] for side in ("低", "高") for k in ("输入", "输出")}} for r in est["分项"]]
    return {**est, "低": est["预计"], "高": est["预计"], "分项": rows}


EXAMPLE_RATES = {"input": "4", "output": "20"}
EXAMPLE_NOTE = "2026-12-25 设计算例，未核本服务价格"
_RATE_WORDS = {"input": "输入价", "output": "输出价"}
_SIGNS = {"USD": "$", "CNY": "¥"}


def _span(low: Decimal, high: Decimal, sign: str) -> str:
    texts = [_usd_text(x, at_least=False).replace("$", sign) for x in (low, high)]
    return texts[0] if texts[0] == texts[1] else "–".join(texts)


def priced(est: dict[str, Any], rates: Rates) -> dict[str, Any]:
    """两种情景的估计照读者填的价算钱。几个型号分开算再加；哪一个缺哪一档，点名说，只给已知的小计，不当零。

    价是读者在“连接”里填的每百万 Token 几块；另写了币种的照那个币种，几种币不换算、不混加。
    """
    models: dict[Any, dict[str, Any]] = {}
    for row in est["分项"]:
        batch = bool(row.get("批处理"))
        made = models.setdefault((row["型号引用"], batch), {"model": row["型号引用"], **({"batch": True} if batch else {}), "input": [0, 0], "output": [0, 0]})
        for n, side in enumerate(("低", "高")):
            made["input"][n] += row[side + "输入"]
            made["output"][n] += row[side + "输出"]
    known: dict[str, list[Decimal]] = {}
    lacking = []
    for (ref, batch), row in models.items():
        own = _price_of({"型号引用": ref, "批处理": batch}, rates) or {}
        currency, missing = str(own.get("currency") or "USD"), []
        sums = [Decimal(0), Decimal(0)]
        for key, words in _RATE_WORDS.items():
            if not any(row[key]):
                continue
            if (rate := _rate(own, key)) is None:
                missing.append(words)
                continue
            top = _rate(own["tiers"][-1], key) if own.get("tiers") else rate  # 有阶梯的，低的一头照头一档，高的照最末一档
            if top is None:
                missing.append(f"最高一档的{words}")
                continue
            sums = [s + n * r / 1_000_000 for s, n, r in zip(sums, row[key], (rate, max(rate, top)))]
        row |= {"rates": dict(own), "currency": currency, "lacking": missing, "subtotal": None if len(missing) == 2 else [f"{x:f}" for x in sums]}
        if missing:
            lacking.append({"model": ref, "what": [f"批处理的{x}" for x in missing] if batch else missing})
        if row["subtotal"] is not None:
            known[currency] = [a + b for a, b in zip(known.get(currency, [Decimal(0)] * 2), sums)]
    told = "，另加 ".join(_span(*both, _SIGNS.get(c, f"{c} ")) for c, both in known.items())
    gaps = "、".join(f"没填 {x['model']} 的{'和'.join(x['what'])}" for x in lacking)
    words = f"约 {told}" if not lacking else f"{gaps}，算不出总钱数" + (f"；已知的小计约 {told}" if known else "")
    return {"known": bool(known), "complete": not lacking, "words": words, "lacking": lacking, "by_model": list(models.values()),
            "totals": {c: [f"{x:f}" for x in both] for c, both in known.items()}}


def cost(est: dict[str, Any], rates: Rates | None) -> dict[str, Any]:
    """单子上“预计”那一格：几个 Token，照读者填的价约多少钱；没有价的，展开才看的例价。钱只供参考，不进授权。"""
    money = priced(est, rates or (lambda _: None))
    example = priced(est, lambda _: {**EXAMPLE_RATES, "batch": {k: str(Decimal(v) / 2) for k, v in EXAMPLE_RATES.items()}})
    return {"low": est["低"], "high": est["高"], "likely": est["预计"], "words": f"{span(est['低'], est['高'])} {UNIT}", "money": money,
            "example": {**EXAMPLE_RATES, "words": example["words"], "note": f"按例价算一遍：每百万入 $4、出 $20。{EXAMPLE_NOTE}"}}


MONEY_NOTES = ("没有计入缓存读写、阶梯价、按图或按次另收的费用、抵扣和优惠，以各家账单为准",
               "改费率只影响之后的件，已经发送的按当时的费率")


# --- 读账 ---


def _require_token_book(store: Any) -> dict[str, Any]:
    meta = store.get_book_meta()
    if meta["selected_connector_name"] != "api":
        raise ValueError("这本书的账不是按 Token 记的，照它原来的单位看")
    return meta


def usage(store: Any) -> dict[str, Any]:
    """按 Token 记的书的总账。"""
    _require_token_book(store)
    return {"unit": UNIT, **sums(store)}


def sums(store: Any) -> dict[str, int]:
    """总账，单位照这本书原来的。一次发送只有一行，也只算一份；补发是另一次发送，原来那次照占，迟到的回件来了改的还是那一行。

    used（照供应商报的用量结了的）＋in_flight（在途占额）＋uncertain（结果不明占额）＋estimated（没拿到用量、按最高暂记的）
    ＝committed，和派工闸里那一句 SQL 是同一个数。left 可以是负的（实记超过占额时），不抹平。
    """
    row = store.conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN accounting_state = 'settled' AND cost_estimated = 0 THEN actual_cost_micros END), 0),
            COALESCE(SUM(CASE WHEN accounting_state = 'reserved' THEN reserved_max_cost_micros END), 0),
            COALESCE(SUM(CASE WHEN accounting_state = 'uncertain_charged' THEN reserved_max_cost_micros END), 0),
            COALESCE(SUM(CASE WHEN accounting_state = 'settled' AND cost_estimated = 1 THEN actual_cost_micros END), 0)
        FROM send_attempts
        """).fetchone()
    used, in_flight, uncertain, estimated = (int(x) for x in row)
    committed, cap = used + in_flight + uncertain + estimated, store.get_book_meta()["budget_limit_micros"]
    return {"used": used, "in_flight": in_flight, "uncertain": uncertain, "estimated": estimated,
            "committed": committed, "cap": cap, "left": cap - committed}


_WHY = {"initial": "首发", "retry_with_feedback": "带毛病再派", "split": "拆小再发", "reissue": "补发", "refill": "批内失败后补发"}


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _reported(raw: str | None, charged: int) -> dict[str, Any] | None:
    """回件里的分项用量。四样缺一、不是非负整数、加起来对不上实记的数，都当没有分项。"""
    try:
        used = json.loads(raw)["usage"]
        tokens = {k: _count(used[k]) for k in _PARTS}
    except (TypeError, KeyError, ValueError):
        return None
    if None in tokens.values() or sum(tokens.values()) != charged:
        return None
    raw = used.get("原始") if isinstance(used.get("原始"), dict) else {}
    return {**tokens, "reasoning": _count(used.get("reasoning")) or 0, "source": used.get("来源"), "rates": used.get("费率"), "extra": used.get(api_protocols.EXTRA) or [],
            "cache_write_1h": money_guard.hour_writes(raw, tokens["cache_write"], "cache_creation" in raw or "cache_creation_input_tokens" in raw)}


def _said(raw: str | None) -> dict[str, Any]:
    """回件里和用量有关的原样：对方报的那一段，和认不下来时为什么。旧连接没有另存原样的，整段就是。"""
    try:
        used = json.loads(raw)["usage"]
    except (TypeError, KeyError, ValueError):
        return {}
    return used if isinstance(used, dict) else {}


_CORRECTING = ("cost_corrected", "superseded_uncertain_released", "superseded_uncertain_cost_corrected", "late_response_archived")


def _corrections(store: Any) -> dict[str, list[dict[str, Any]]]:
    """哪一次发送的账后来改过：几时、从多少改成多少。照事件记录现取。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for r in store.conn.execute(f"SELECT attempt_id, event_type, detail_json, created_at FROM order_events WHERE event_type IN "
                                f"({','.join('?' * len(_CORRECTING))}) ORDER BY event_id", _CORRECTING):
        said = json.loads(r["detail_json"])
        old = said.get("old_cost_micros", said.get("old_reserved_micros"))
        new = 0 if r["event_type"] == "superseded_uncertain_released" else said.get("new_cost_micros")
        if old is not None and new is not None and old != new:
            out.setdefault(r["attempt_id"], []).append({"at": r["created_at"], "from": old, "to": new})
    return out


def _item(row: Any, corrections: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    state, estimated = row["accounting_state"], bool(row["cost_estimated"])
    if state in ("reserved", "uncertain_charged"):
        charged, result = int(row["reserved_max_cost_micros"]), ("已提交，等待取回，按最高用量预留" if row["outcome"] == "awaiting_batch" else "在途，按最高用量预留") if state == "reserved" \
            else "批内没有办成，是否收费未写明，按最高用量预留" if row["outcome"] == "failed_in_batch" else "结果不明，按最高用量预留"
    elif state == "settled":
        charged = int(row["actual_cost_micros"])
        result = "没有用量，按最高用量暂记" if estimated else "迟到的回件，已结" if row["outcome"] == "late_archived" else "已结"
    else:
        charged, result = 0, "批内没有办成，服务商写明不收费，没有占用" if row["outcome"] == "failed_in_batch" else "没受理，没有占用"
    used = _reported(row["raw_response_json"], charged) if state == "settled" and not estimated else None
    said, served = _said(row["raw_response_json"]), json.loads(row["service"] or "null") or {}
    locked = (json.loads(row["money"] or "null") or {}).get("rates")  # 过金额保护时锁定的价；没有的认收件时记下的
    held = {"reserved": "在途，按发送前计算的最高用量预留", "uncertain_charged": row["error_detail"] or "没有回音",
            "settled": (said.get("来源") or said.get("怎么算的") or "回件没有带用量") if estimated else ""}.get(state, "")
    return {
        "attempt_id": row["attempt_id"], "at": row["sent_at"], "process": row["process_name"], "model": row["model_name"],
        "step": row["step_no"], "why": _WHY.get(row["attempt_reason"], row["attempt_reason"]), "state": state,
        "order_id": row["order_id"], "label": _process_label(row["process_name"]), "units": [u["unit_id"] for u in json.loads(row["target_units_json"])],
        "connection": served.get("connection") or row["connector_name"], "host": served.get("host") or "", "reserved": int(row["reserved_max_cost_micros"]),
        "received_at": row["received_at"], "settled_at": row["settled_at"], "raw_usage": said.get("原始"), "held_because": held,
        "way": "批处理" if row["batch_id"] else "即时",
        "corrections": corrections.get(row["attempt_id"], []), "batch": row["batch_id"], "refill_of": row["refill_of"],
        "result": result, "charged": charged, "estimated": state == "settled" and estimated,
        **({**used, "rates": locked or used["rates"], "times": "1.1" if money_guard.factor(said.get("原始"), served) == money_guard.WORST else None} if used else {**dict.fromkeys((*_PARTS, "reasoning")), "source": None, "rates": None, "extra": [], "cache_write_1h": None, "times": None}),
    }


def _sum_row(items: list[dict[str, Any]]) -> dict[str, Any]:
    """一组件数的合计。四样加起来＝total；reasoning 在 output 里面，不另加。

    total＋estimated_tokens（按最高暂记）＋held（在途和结果不明占着）＋unsplit（结了却没有分项）＝这一组记在账上的数。
    """
    known = [i for i in items if i["input"] is not None]
    money = dollars(items)
    return {
        "calls": len(items), **{k: sum(i[k] for i in known) for k in (*_PARTS, "reasoning")},
        "total": sum(i[k] for i in known for k in _PARTS),
        "estimated": sum(i["estimated"] for i in items),
        "estimated_tokens": sum(i["charged"] for i in items if i["estimated"]),
        "held": sum(i["charged"] for i in items if i["state"] in ("reserved", "uncertain_charged")),
        "unsplit": sum(i["charged"] for i in items if i["state"] == "settled" and not i["estimated"] and i["input"] is None),
        "sources": sorted({str(i["source"]) for i in known if i["source"]}),
        "usd": money["words"] if money["known"] else None,
    }


def _process_label(name: str) -> str:
    try:
        return PROCESS_REGISTRY.get(name).display_name
    except KeyError:
        return name


def listed(store: Any) -> list[dict[str, Any]]:
    """逐件清单，照发送先后：哪道工序、办哪几样、交给谁、原样报的用量、账上算多少、为什么暂记、后来改过没有。

    input（没走缓存的输入）、cache_read、cache_write、output 四样互不重叠；reasoning 已经在 output 里面，不另加。四样都空的是没有分项用量。
    """
    fixed = _corrections(store)
    return [_item(row, fixed) for row in store.conn.execute(
        """
        SELECT a.*, o.process_name, o.target_units_json, g.service, g.money
        FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id
        LEFT JOIN (SELECT attempt_id, MAX(json_extract(detail_json, '$.service')) AS service, MAX(json_extract(detail_json, '$.money')) AS money FROM order_events
                   WHERE event_type = 'gate_passed_and_reserved' GROUP BY attempt_id) g ON g.attempt_id = a.attempt_id
        ORDER BY a.sent_at, a.attempt_id
        """)]


def detail(store: Any) -> dict[str, Any]:
    """按 工序×型号引用 汇总，另给逐件清单（照发送先后）。数都是原始整数。"""
    _require_token_book(store)
    items = listed(store)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault((item["process"], item["model"]), []).append(item)
    money = dollars(items)
    return {
        "unit": UNIT,
        "rows": [{"process": p, "label": _process_label(p), "model": m, **_sum_row(group)} for (p, m), group in groups.items()],
        "total": _sum_row(items), "items": items,
        "usd": money["words"] if money["known"] else None,
        "usd_note": f"{money['words']}。按每件发送时的费率估算，实际扣费以服务商账单为准",
    }


__all__ = ["cost", "density", "detail", "dollars", "estimate", "flat", "listed", "priced", "short", "suggest_cap", "sums", "usage"]
