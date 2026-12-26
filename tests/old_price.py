"""退役计价契约。只在历史反例的作用域安装，沿用原来的假传输。"""
from __future__ import annotations
from unittest import mock
from tests import old_link
from xinyiju.pricing import (
    API,
    FAKE,
    FAKE_PRICE,
    SENDS_EACH,
    TOKEN,
    _GROWS,
    _OTHER,
    _SEGMENTS_PER_PAGE,
    _SHORT_BOOK,
    _SIZES,
    _TOKENS_PER_PAGE,
    _UNITS_EACH,
    _WORDS_PER_PAGE,
    _connector_name,
    _page_count,
    by_token,
    early_counts,
)
from xinyiju import pricing, unanswered
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from xinyiju import deepseek
from xinyiju.config import DEFAULT_CONFIG
from xinyiju.connector import CannotSend, refusal
from xinyiju.registry import PROCESS_REGISTRY

YUAN = pricing.Money(1_000_000, "元", True)
def is_real(connector_name: str) -> bool:
    """要向真服务发请求的，不论按什么单位记。"""
    return connector_name in (deepseek.NAME, API)


def money_named(connector_name: str) -> Money:
    return {deepseek.NAME: YUAN, API: TOKEN}.get(connector_name, FAKE)


def money_of(price: dict[str, Any]) -> Money:
    """照单子上那份计价认是哪一种。"""
    if price.get("单位") == TOKEN.unit:
        return TOKEN
    return YUAN if "币种" in price else FAKE


def models_of(connector_name: str) -> tuple[str, ...]:
    """真连接只列能看图的：读页非看图不可。各工序另选的规矩在 plan 里核。"""
    if connector_name == API:
        from xinyiju import connections

        return tuple(f"{c['id']}/{m['name']}" for c in connections.listed() for m in c["models"] if m["sees_images"] is not False)
    if is_real(connector_name):
        return tuple(name for name, m in old_link.MODELS.items() if m.limits.sees_images)
    return ("fake-m1", "fake-m2")


def price_of(store: Any, model: str | None = None) -> dict[str, Any]:
    """单子上那一份计价，进确认码：价表变了，旧码就不认。"""
    if by_token(store):  # 美元费率只供参考，不进确认码：改了费率不算换了委托
        return {"名称": "按 Token 计量", "单位": TOKEN.unit, "每件最多发几次": SENDS_EACH,
                "说明": "只数 Token：输入（连缓存）加输出（连思考），照各家回件里报的数记。每一件发出以前先照最坏的占住，占不下就不发。"
                        "花多少钱以各家的账单为准。"}
    if not is_real(_connector_name(store)):
        return FAKE_PRICE
    m = old_link.MODELS[model or store.get_book_meta()["selected_model"]]
    hit, miss, out = m.peak
    return {"名称": "DeepSeek 价表", "币种": "人民币", "型号": m.name, "版本": m.version, "核价日": old_link.PRICE_CHECKED,
            "高峰价每百万 token 几分": list(m.peak), "每件最多发几次": SENDS_EACH,
            "说明": f"人民币，按 {old_link.PRICE_CHECKED} 核的 {m.name} 高峰价估：每百万 token 输入 {miss / 100:g} 元、输出 {out / 100:g} 元。"
                    "这是估算，不是厂家实扣。每一件发出以前还会照实际材料再算一次最高，占得下才发。"}


def estimate(store: Any, counts: dict[str, int], model: str | None = None, plan: dict[str, Any] | None = None, *, whole: int | None = None,
             whole_chars: int | None = None) -> dict[str, Any]:
    """件数折成预计和最高。最高是照次数账封顶的，不是会花到那么多。plan、whole（整本原文约几个 Token）、whole_chars
    （几个字）只有按 Token 算的书用；plan 不给就照书里现在的派单。"""
    counts = {k: n for k, n in counts.items() if n}
    if by_token(store):
        from xinyiju import api_connector, tokens
        from xinyiju import plan as plans

        return tokens.estimate(counts, plan or plans.current(store), _page_count(store), whole=whole, whole_chars=whole_chars,
                               largest_bound=api_connector.largest_bound)
    if not is_real(_connector_name(store)):
        total = sum(counts.values())
        return {"件数": counts, "预计": total * FAKE_PRICE["每件预计"], "最高": total * FAKE_PRICE["每件最高"] * SENDS_EACH}
    return _estimate(old_link.MODELS[model or store.get_book_meta()["selected_model"]], counts, _page_count(store))


def _estimate(m: old_link.Model, counts: dict[str, int], page_count: int) -> dict[str, Any]:
    likely = most = 0
    for label, n in counts.items():
        process, images, text, out = _SIZES.get(label, _OTHER)
        more_in, more_out, items = _GROWS.get(label, (0, 0, 0))
        share = page_count / (n if label == "通读" else 1)  # 通读几份合起来带一遍译稿，别的每件都带全书
        text, out = text + round(more_in * share), out + round(more_out * share)
        if label in _SHORT_BOOK and (whole := _TOKENS_PER_PAGE * page_count) <= DEFAULT_CONFIG.whole_text_chars:
            text += whole
        pictures = images * deepseek.IMAGE_TOKENS
        load = deepseek.Load(units=_UNITS_EACH, items=math.ceil(items * share), text=text)
        likely += n * m.cost(0, pictures + text, out)
        # 占额照每个字节一个 token 算，约是估数的三四倍
        most += n * SENDS_EACH * m.cost(0, pictures + 4 * text + deepseek.FRAME_TOKENS, deepseek.max_tokens(process, load=load))
    return {"件数": counts, "预计": likely, "最高": most}


# --- 开书以前 ---


def _whole_counts(pages: int) -> dict[str, int]:
    """全书从头办到网页，只凭页数约莫各要办几件。件数的算法照正式报价那一套，批数、章数是猜的。"""
    n, chapters = math.ceil(pages * 0.75), math.ceil(pages / 15)
    return {"识书": 3, "看接缝": pages - 1, "照录": pages, "对校": 2 * pages, "复看": pages, "通书": 1, "定名": 1,
            "翻译": n, "归并译名": 2, "改名复看": math.ceil(n / 4), "译文校对": n, "译文复看": n, "整段重译": math.ceil(n / 4),
            "重译补查和复看": 2 * math.ceil(n / 4), "通读": math.ceil(pages * _WORDS_PER_PAGE / DEFAULT_CONFIG.read_through_chars),
            "通读复看": math.ceil(n / 2), "通读后重译、补查和复看": 3 * math.ceil(n / 8), "注释统筹": 1, "写注": chapters,
            "写导读": 1, "注释导读复审": math.ceil(chapters / 4)}


def before_opening(model: str, page_count: int, trial_pages: int, cap_micros: int | None = None) -> dict[str, Any]:
    """真连接开书以前的估价：前期（识书、试读）预计和最坏，和全书粗估，单位是元。

    words 是能照念的几句话，命令和工作台用同一份。
    """
    m, trial = old_link.MODELS[model], min(trial_pages, page_count)
    early, whole = (_estimate(m, {k: n for k, n in counts.items() if n}, page_count)
                    for counts in (early_counts(trial, page_count), _whole_counts(page_count)))
    words = [
        f"开书先办前期（识书，试读 {trial} 页）：预计约 {YUAN.rough(early['预计'])}，最坏每件都要重办、都写满，到 {YUAN.rough(early['最高'])}。办完停下给你看开工单",
        f"{page_count} 页全书从头办到网页，粗估约 {YUAN.rough(whole['预计'])}。这个数很粗：现在只知道页数，是按每页约 {_TOKENS_PER_PAGE} 个 token、{_SEGMENTS_PER_PAGE} 段、"
        "每一步都顺当、注和导读都要估的；字的疏密、毛病和注的多少，都能让它差出一倍以上。开工单和正式报价会照实际再估两次，你看过才往下花",
        f"按 {old_link.PRICE_CHECKED} 核的 {m.name} 高峰价算，空闲时段便宜一半。这是估算，不是厂家实扣",
    ]
    if cap_micros is not None and cap_micros < early["最高"]:
        words.append(f"你写的上限是 {YUAN.words(cap_micros)}，比前期最坏的数低，可能办到一半停下问你")
    return {"pages": page_count, "trial": trial, "model": m.name, "currency": YUAN.unit, "words": words,
            "early": {"likely": early["预计"] / YUAN.per, "most": early["最高"] / YUAN.per}, "whole": {"likely": whole["预计"] / YUAN.per}}


def measure(store: Any, process_name: str, units: list[Any], materials: dict[str, Any], *, step_no: int = 1, images: int = 0,
            model: str | None = None, plan: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """预先把这一件的几个数量出来，和领活时的闸用同一套算法；cost 是占额，照这本书记账的格数。

    units 是这一件的单位（发出去的那几样字段），materials 是这一步的材料；images 是要看几张图。各项见 api_connector.measure。
    型号说明不齐、认不得型号的抛 CannotSend。假连接没有能力可核，交回空。
    plan 是还没定下来的派单，换服务、报价以前先照它算；不给就照书里现在的。
    """
    if not is_real(_connector_name(store)):
        return None
    if by_token(store):
        from xinyiju import api_connector
        from xinyiju import plan as plans

        plan = plan or plans.current(store)
        got = api_connector.measure(plan["services"][model or plans.model_for(plan, process_name)], process_name, units, materials,
                                    step_no=step_no, images=images)
        return {**got, "cost": got["input_bound"] + got["output"]}
    name = model or store.get_book_meta()["selected_model"]
    if name not in old_link.MODELS:
        raise CannotSend(f"DeepSeek 连接不认得型号“{name}”")
    m, wire = old_link.MODELS[name], [u.to_wire_dict() if hasattr(u, "to_wire_dict") else u for u in units]
    given = deepseek.wire_materials(process_name, wire, materials)
    text = (PROCESS_REGISTRY.build_format_instructions(process_name, step_no=step_no) + deepseek.more_words(process_name, wire, given)
            + json.dumps([wire, given], ensure_ascii=False))
    load, pictures = deepseek.load_of(process_name, wire, materials), images * deepseek.IMAGE_TOKENS
    output, least = deepseek.max_tokens(process_name, step_no, load), deepseek.least_tokens(process_name, step_no, load)
    sent = deepseek.fit_tokens(text) + pictures
    kind, why = refusal(m.limits, output_tokens=output, images=images, least_tokens=least, input_tokens=sent) or ("", "")
    most = len(text.encode("utf-8", "surrogatepass")) + deepseek.FRAME_TOKENS + deepseek.PART_TOKENS * (1 + 2 * images) + pictures
    return {"input": sent, "text_room": output, "output": output, "least": least, "images": images, "input_bound": most,
            "context": m.limits.context_tokens, "max_output": m.limits.max_output_tokens, "kind": kind, "why": why, "cost": m.cost(0, most, output)}



def install(case):
    def reckoner(store):
        made = old_link.DeepSeekConnector(key=lambda: None, transport=object())
        made.bind_book(store)
        return made
    case.enterContext(mock.patch.object(unanswered, "_reckoner", reckoner))
    for name in ("is_real", "money_named", "money_of", "models_of", "price_of", "estimate", "measure"):
        case.enterContext(mock.patch.object(pricing, name, globals()[name]))

from xinyiju import book_app, quote, front_desk
from xinyiju.book_app import (Halt, REFUSED, FRONT_CONNECTOR, MODEL_NAME, _micros, open_pdf_info, PdfRenderError, _plain, _second, _other_window, _writing)


def engage(self, args: argparse.Namespace) -> int:
    """`委托`：只授权识书和试读，办到开工单就停下等读者。"""
    given = (args.title or "").strip()
    if given:
        try:
            quote.check_words(given, "书名")
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。没有建书。") from exc

    if args.model and "/" in args.model:
        return self.engage_api(args, given)
    if args.connector and not self.seams.api_connector:  # 只有先前那样开的书照旧续办；新书的上限一律按 Token
        raise Halt(REFUSED, "新书改成按 Token 定上限了，请写 --型号 <连接号/型号名> --上限 <几个 Token>；先前用这条连接开的书照旧接着办。没有建书。")
    name = args.connector or FRONT_CONNECTOR
    real, money = args.connector or "", YUAN if args.connector else pricing.FAKE
    model = args.model or (deepseek.DEFAULT_MODEL if real else MODEL_NAME)
    if model not in pricing.models_of(name):
        raise Halt(REFUSED, f"没有型号“{model}”，或者它看不了原页图，办不了书；能选的有：{'、'.join(pricing.models_of(name))}。没有建书。")
    if real and args.ledger is not None:
        raise Halt(REFUSED, "真连接的书没有收件记录，不要带 --收件记录。没有建书。")
    cap = _micros(args.cap, money)

    def early(data: bytes) -> dict[str, Any]:
        try:
            count = open_pdf_info(data).page_count
        except PdfRenderError as exc:
            raise Halt(REFUSED, f"{_plain(exc)}没有建书。") from exc
        pages = args.pages or list(range(1, count + 1))
        if pages[-1] > count:
            raise Halt(REFUSED, f"这份 PDF 只有 {count} 页，没有第 {pages[-1]} 页。没有建书。")
        if real:  # 建书以前先把大概要多少钱说出来；没写上限的，看了这个数再定
            guess = "\n".join(f"{x}。" for x in before_opening(model, len(pages), args.trial, cap)["words"])
            if cap is None:
                raise Halt(REFUSED, f"用真连接办书要花真钱，请写明最多准花多少元，例如 --上限 5。没有建书。\n{guess}")
            self.say(guess)
        try:
            return front_desk.early_commission([f"p{n}" for n in pages], args.trial, model, cap, given, _second(args) or "",
                                               pricing.models_of(name))
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。没有建书。") from exc

    with self.create(args.pdf, args.folder, given or args.pdf.stem, args.ledger, args.slow, early, real) as (catalog, ledger):
        self.say(f"书建好了，先识书、试读。{_other_window(args.folder)}")
        with _writing(args.folder) as store:
            return self.work(store, args, catalog, ledger)
