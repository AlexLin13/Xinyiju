"""真服务按 Token，样书按模拟单位。各家填的费率只供参考。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from . import deepseek
from .config import DEFAULT_CONFIG
from .connector import CannotSend, refusal
from .registry import PROCESS_REGISTRY

SENDS_EACH = 3  # 每件最多发几次：首发、带毛病再派、补发各一次
# 模拟计价：只为走通报价和授权，不是任何真服务的价钱
FAKE_PRICE = {"名称": "模拟计价", "每件预计": 10_000, "每件最高": 100_000, "每件最多发几次": SENDS_EACH,
              "说明": "每件回件按 10 个模拟单位估，占额按 100 占；最高按每件首发、带毛病再派、补发各一次算。不是真服务的价钱。"}

# 报价单上的一件 → （工序，看几张图，约多少字的材料，约交回多少），都是 token，待试验。没列的照最后一行
_SIZES: dict[str, tuple[str, int, int, int]] = {
    "识书": ("scout", 4, 1000, 500), "看接缝": ("seam_observe", 2, 800, 300), "照录": ("transcribe", 1, 1500, 1500),
    "重抄": ("transcribe", 1, 1500, 1500), "对校": ("proofread", 2, 2000, 300), "试读页补查后缝": ("proofread", 2, 2000, 300),
    "复看": ("reading_review", 4, 3000, 600), "更强型号再看": ("reading_review", 4, 3000, 600), "通书": ("overview", 0, 2000, 2000), "定名": ("naming", 0, 2000, 1500),
    "补定名": ("naming", 0, 2000, 1500), "翻译": ("translate", 0, 3500, 2500), "整段重译": ("translate", 0, 3500, 1500),
    "译文校对": ("copyedit", 0, 5000, 400), "译文复看": ("translation_review", 0, 4000, 500),
    "重译补查和复看": ("copyedit", 0, 4000, 500), "归并译名": ("name_merge", 0, 3000, 1000), "改名复看": ("translation_review", 0, 3000, 500),
    "通读": ("read_through", 0, 1000, 2500), "通读复看": ("translation_review", 0, 3000, 500),
    "通读后重译、补查和复看": ("translate", 0, 3500, 1000), "注释统筹": ("note_plan", 0, 6000, 2500), "写注": ("note_write", 0, 6000, 1500),
    "写导读": ("guide", 0, 8000, 2000), "注释导读复审": ("note_audit", 0, 8000, 1500),
    "查错复看": ("fix_review", 2, 3000, 600), "牵连复看": ("ripple_review", 0, 8000, 2000), "牵连补译": ("fill_translate", 0, 1500, 600),
}
_OTHER = ("", 0, 6000, 1500)
_TOKENS_PER_PAGE, _SEGMENTS_PER_PAGE, _WORDS_PER_PAGE = 900, 5, 450  # 一页原文约几个 token、几段，译成约几个字（待试验）
# 跟着全书长的几件 → 每页另添多少材料、多少回件，和装回件的那一处每页数得出几样（段、题名、候选）
_GROWS: dict[str, tuple[int, int, float]] = {
    "通书": (_TOKENS_PER_PAGE, 30, _SEGMENTS_PER_PAGE), "定名": (_TOKENS_PER_PAGE, 60, 0.2), "补定名": (_TOKENS_PER_PAGE, 20, 0.2),
    "通读": (_TOKENS_PER_PAGE, 300, 0), "注释统筹": (500, 120, 1.5),
}
_UNITS_EACH = 10  # 一件约带几个单位，估回件最多留多少时用
_SHORT_BOOK = ("写导读", "注释导读复审")  # 书不长时每件另带全书译文


_TOKENS = re.compile(r"\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]+))?\s*([KkMm万]?)\s*(?:[Tt][Oo][Kk][Ee][Nn])?\s*")
_TIMES = {"": 1, "K": 1_000, "M": 1_000_000, "万": 10_000}


@dataclass(frozen=True)
class Money:
    """这本书的账怎么说。per 是一个单位折账上几格。"""

    per: int
    unit: str
    real: bool

    def words(self, micros: int) -> str:
        """Token 写带千分位的原整数；真钱带上“元”，模拟的只写数。"""
        if self.per == 1:
            return f"{micros:,} {self.unit}"
        return self.number(micros) + (f" {self.unit}" if self.real else "")

    def rough(self, micros: int) -> str:
        """估出来的数：真钱进到分，Token 写成 K、M，不是整整好的自带“约”。"""
        if self.per == 1:
            from . import tokens  # tokens 也要用本模块的件数表

            return f"{tokens.short(micros)} {self.unit}"
        return self.words(-(-micros // 10_000) * 10_000 if self.real else micros)

    def number(self, micros: int) -> str:
        return f"{(Decimal(micros) / self.per).normalize():f}"

    def micros(self, amount: str | None) -> int | None:
        """读者写的上限折成微元。真钱可以写到分，模拟的要整数。"""
        if amount is None:
            return None
        if self.per == 1:  # Token：整数、合规的千分位，或者 800K、2.5M、80万 这样写。收的和网页一样，不替读者改数
            wrote = _TOKENS.fullmatch(amount.replace("，", ","))
            count = Decimal(f"{wrote[1].replace(',', '')}.{wrote[2] or 0}") * _TIMES[wrote[3].upper()] if wrote else Decimal(0)
            if count != int(count) or not 0 < count <= 10**12:
                raise ValueError("上限要写成整数个 Token，或者像 1,000,000、800K、2.5M、80万 这样")
            return int(count)
        if amount[-1:].upper() in ("K", "M"):
            raise ValueError("K、M 只用在按 Token 算的书上")
        whole, _, rest = amount.partition(".")
        if rest and (not self.real or len(rest) > 6):
            raise ValueError("上限写到元，最多六位小数" if self.real else "上限要写正整数")
        return int(Decimal(amount) * self.per)


FAKE, TOKEN = Money(1_000, "模拟单位", False), Money(1, "Token", True)
API = "api"  # 新书的连接名：各家服务都从这一条走，见 api_connector


def is_real(connector_name: str) -> bool:
    """要向真服务发请求的，不论按什么单位记。"""
    return connector_name == API


def by_token(store: Any) -> bool:
    return _connector_name(store) == API


def _connector_name(store: Any) -> str:
    return "" if store is None else store.get_book_meta()["selected_connector_name"]


def money_named(connector_name: str) -> Money:
    if connector_name == "deepseek":
        raise ValueError("已停用按元计费的连接，请用原件按 Token 另建。")
    return TOKEN if connector_name == API else FAKE


def money(store: Any) -> Money:
    return money_named(_connector_name(store))


def money_of(price: dict[str, Any]) -> Money:
    """照单子上那份计价认是哪一种。"""
    if price.get("单位") == TOKEN.unit:
        return TOKEN
    return FAKE


def models(store: Any) -> tuple[str, ...]:
    """这本书的连接上，读者能选哪几个型号。"""
    return models_of(_connector_name(store))


def models_of(connector_name: str) -> tuple[str, ...]:
    """真连接只列能看图的：读页非看图不可。各工序另选的规矩在 plan 里核。"""
    if connector_name == API:
        from . import connections

        return tuple(f"{c['id']}/{m['name']}" for c in connections.listed() for m in c["models"] if m["sees_images"] is not False)
    return ("fake-m1", "fake-m2")


def price_of(store: Any, model: str | None = None) -> dict[str, Any]:
    """单子上那一份计价，进确认码：价表变了，旧码就不认。"""
    if by_token(store):  # 美元费率只供参考，不进确认码：改了费率不算换了委托
        return {"名称": "按 Token 计量", "单位": TOKEN.unit, "每件最多发几次": SENDS_EACH,
                "说明": "只数 Token：输入（连缓存）加输出（连思考），照各家回件里报的数记。每一件发出以前先照最坏的占住，占不下就不发。"
                        "花多少钱以各家的账单为准。"}
    return FAKE_PRICE


def estimate(store: Any, counts: dict[str, int], model: str | None = None, plan: dict[str, Any] | None = None, *, whole: int | None = None,
             whole_chars: int | None = None) -> dict[str, Any]:
    """件数折成预计和最高。最高是照次数账封顶的，不是会花到那么多。plan、whole（整本原文约几个 Token）、whole_chars
    （几个字）只有按 Token 算的书用；plan 不给就照书里现在的派单。"""
    counts = {k: n for k, n in counts.items() if n}
    if by_token(store):
        from . import api_connector, tokens
        from . import plan as plans

        return tokens.estimate(counts, plan or plans.current(store), _page_count(store), whole=whole, whole_chars=whole_chars,
                               largest_bound=api_connector.largest_bound)
    total = sum(counts.values())
    return {"件数": counts, "预计": total * FAKE_PRICE["每件预计"], "最高": total * FAKE_PRICE["每件最高"] * SENDS_EACH}


def rates_of(plan: dict[str, Any] | None) -> dict[str, Any]:
    """派单里各型号此刻填的价。单子的依据里带着它：价改过，看过的单子要重看一遍才作数。"""
    from . import connections

    return {ref: connections.rates(ref) for ref in sorted((plan or {}).get("services", {}))}


def early_counts(trial_pages: int, page_count: int) -> dict[str, int]:
    """识书、试读各要办几件。"""
    n = min(trial_pages, page_count)
    return {"识书": 3, "看接缝": min(2 * n, page_count - 1), "照录": n, "对校": 2 * n, "复看": 2 * n}


def _page_count(store: Any) -> int:
    manifest = store.get_adopted_artifact("book", artifact_kind="page_manifest")
    return 0 if manifest is None else int(manifest.content["page_count"])


def default_cap(store: Any, spent: int, est: dict[str, Any]) -> int:
    """读者没写上限时用哪个数。真花钱的绝不替他往上提：就用现在这个上限。"""
    if is_real(_connector_name(store)):
        return max(spent, store.get_book_meta()["budget_limit_micros"])
    return spent + est["最高"]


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
        from . import api_connector
        from . import plan as plans

        plan = plan or plans.current(store)
        got = api_connector.measure(plan["services"][model or plans.model_for(plan, process_name)], process_name, units, materials,
                                    step_no=step_no, images=images)
        return {**got, "cost": got["input_bound"] + got["output"]}


def capacity_problem(store: Any, process_name: str, units: list[Any], materials: dict[str, Any], *, step_no: int = 1, images: int = 0,
                     model: str | None = None) -> str | None:
    """同上，装得下交回空，不然交回说给读者听的话。"""
    try:
        found = measure(store, process_name, units, materials, step_no=step_no, images=images, model=model)
    except CannotSend as exc:
        return str(exc)
    return None if found is None else found["why"] or None
