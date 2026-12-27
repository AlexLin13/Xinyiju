"""两种情景各要用多少 Token：平常的书（低），和图说、名字、毛病都多的书（高）。只算数，不写库、不发请求。

每一件的大小是照 2026-12-25 那本八页实收（66 笔）逐道摊出来的，件数随页数怎样长是照那本书外推的假设，不是历史均值，
也不是有把握的最高价。知道了就换：读过的页照实有的字，试读实收过的几道照实收，
开译以前照真分出来的批、章和真的译名表。换不了的写进“未知”，不当成零。

一本书的数分五列，互不相交：固定（只办一次、和每件都带的说明）、随页（字和图）、词表重复（译名表每件带一遍）、
改稿（复看、重译、改名牵连）、附项（AI 注、导读和它们的复审）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import api_protocols, deepseek, tokens
from .config import DEFAULT_CONFIG

FIXED, PAGED, GLOSSARY, REWORK, ANNEX = COLUMNS = ("固定", "随页", "词表重复", "改稿", "附项")
SAMPLE_PAGES, SAMPLE_NAMES = 8, 61          # 样本：八页，译名表 61 条
PAGE_DENSITY = (749, 1492)                  # 样本每页原文照 fit_tokens 量几个、几个字；疏密都和它比
IMAGE_SEEN = 3330                           # 样本一张整页图实收几个 Token
_TRANSLATED = 501                           # 样本每页译文几个 Token
_NAME = 22                                  # 译名表一条几个 Token
_ZOOM = 2 * tokens.IMAGE_TOKENS_GUESS       # 读页复看另带两张局部
_RULER = 620 / PAGE_DENSITY[0]              # fit_tokens 是往宽里估的；样本实收和它差这么多


@dataclass(frozen=True)
class Scene:
    """一种情景里，一页（或一条名字）引出几件别的事。"""

    name: str
    captions: float     # 每页几条图说
    names_grow: float   # 名字随篇幅长的幂
    candidates: float   # 每页几个注释候选
    page_reviews: float
    doubts: float
    retold: float
    renamed: float


LOW = Scene("普通", 0.15, 0.60, 2, 0.125, 0.6, 0.01, 0.05)
HIGH = Scene("高压", 0.50, 0.75, 3.1, 0.4, 1, 0.05, 0.2)


@dataclass(frozen=True)
class Book:
    """要办的这一截书有多大。density 是每页的字和样本比疏密几倍；names_size 是译名表真量出来几个 Token（低、高）。"""

    pages: int
    density: float = 1.0
    image: tuple[int, int] = (IMAGE_SEEN, IMAGE_SEEN)
    names_size: tuple[int, int] | None = None
    names: int | None = None
    trial: int = 2                    # 试读过几页：正式对校要对着底本再核一遍
    seen: Mapping[str, dict[str, Any]] = field(default_factory=dict)  # 件 → 这本书里实收过的均数、最大数


# 件 → （工序，报价表里的叫法，哪一段）。先后就是办的先后
STEPS: dict[str, tuple[str, str, str]] = {
    "识书": ("scout", "识书", "前期"), "看接缝": ("seam_observe", "看接缝", "读页"), "照录": ("transcribe", "照录", "读页"),
    "先看原页": ("proofread", "对校", "读页"), "对着底本核": ("proofread", "对校", "读页"), "读页复看": ("reading_review", "复看", "读页"),
    "通书": ("overview", "通书", "读页"), "定名": ("naming", "定名", "定名"),
    "翻译": ("translate", "翻译", "译校"), "译文校对": ("copyedit", "译文校对", "译校"),
    "译文复看": ("translation_review", "译文复看", "译校"), "改名复看": ("translation_review", "改名复看", "译校"),
    "整段重译": ("translate", "整段重译", "译校"), "通读": ("read_through", "通读", "译校"),
    "注释统筹": ("note_plan", "注释统筹", "附项"), "写注": ("note_write", "写注", "附项"),
    "写导读": ("guide", "写导读", "附项"), "注释导读复审": ("note_audit", "注释导读复审", "附项"),
}
EARLY_STEPS = ("识书", "看接缝", "照录", "先看原页", "对着底本核", "读页复看")
READING_STEPS = (*EARLY_STEPS[1:], "通书", "定名")
MAKING_STEPS = ("翻译", "译文校对", "译文复看", "改名复看", "整段重译", "通读", "注释统筹", "写注", "写导读", "注释导读复审")


# 七轮：一轮里走批处理的件同时在外。(轮的叫法, 里面的件)；试读、复看、重译、补查、附项的别的几步一律即时，不在里面
ROUNDS = (("看接缝和先看原页", ("看接缝", "先看原页")), ("照录", ("照录",)), ("对着底本核", ("对着底本核",)), ("翻译", ("翻译",)),
          ("译文校对", ("译文校对",)), ("译文复看", ("译文复看",)), ("写注和导读", ("写注", "写导读")))
# 件 → 读者选办理方式时的工序名，见 batches.STEPS
CHOICE = {"看接缝": "接续", "照录": "照录", "先看原页": "对校", "对着底本核": "对校", "翻译": "翻译", "译文校对": "校对", "译文复看": "译文复看", "写注": "写注", "写导读": "导读"}


def _up(value: float) -> int:
    return math.ceil(round(value, 9))  # 0.6×20 这样的积差最后一位，不许因此多算一件


def names_of(book: Book, scene: Scene) -> int:
    if book.names is not None:
        return book.names
    counts = [_up(SAMPLE_NAMES * (book.pages / SAMPLE_PAGES) ** s.names_grow) for s in (LOW, HIGH)]
    return (max if scene is HIGH else min)(counts)  # 比样本还短的书，幂大的那一头反而少


def early_counts(trial: int, pages: int, scene: Scene) -> dict[str, int]:
    """识书、试读各几件。试读的两页挨着，页界少看一道；隔开的要各看两边。"""
    n = min(trial, pages)
    return {"识书": 2, "看接缝": min(n + 1 if scene is LOW else 2 * n, max(pages - 1, 0)), "照录": n, "先看原页": n, "对着底本核": n,
            "读页复看": _up(n * scene.page_reviews)}


def reading_counts(book: Book, scene: Scene) -> dict[str, int]:
    """全书读到定名，连前期那几件。第一步的观察材料没变就沿用，不再看一遍。"""
    p = book.pages
    return {"识书": 2, "看接缝": max(p - 1, 0), "照录": p, "先看原页": p, "对着底本核": p + min(book.trial, p),
            "读页复看": _up(p * scene.page_reviews), "通书": 1, "定名": 1}


def making_counts(book: Book, scene: Scene, notes: bool, guide: bool, *, batches: int | None = None, pairs: int | None = None,
                  chapters: int | None = None, readings: int | None = None) -> dict[str, int]:
    """翻译到附项。batches、chapters、readings 是照真底本分出来的批数、章数、通读份数，给了就用真的；复看两组合一张，至多 pairs 张。"""
    p, n, g = book.pages, int(notes), int(guide)
    made, parts = _up(p / 2) if batches is None else batches, _up(p / 25) if chapters is None else chapters
    k = _up(p * scene.candidates)
    topics, asked = n * _up(k / 5), _up(_up(p * scene.doubts) / 2)
    return {"翻译": made, "译文校对": made, "译文复看": asked if pairs is None else min(asked, pairs), "改名复看": _up(p * scene.renamed),
            "整段重译": _up(p * scene.retold), "通读": _up(p / 100) if readings is None else readings,
            "注释统筹": n * (1 if k <= 629 else _up(k / 256)), "写注": parts * _up(topics / (6 * parts)) if parts else 0,
            "写导读": g, "注释导读复审": _up(max(topics, g) / 30)}


def _sizes(book: Book, scene: Scene, counts: dict[str, int], notes: bool, guide: bool) -> dict[str, dict[str, Any]]:
    """每一件共要多少：说明 fixed、随页的 paged、词表 names、回件 out。字都照疏密乘。"""
    high = scene is HIGH
    p, w, image = book.pages, book.pages * book.density, book.image[high]
    t = names_of(book, scene)
    table = book.names_size[high] if book.names_size else _NAME * t
    captions, k, n, g = _up(p * scene.captions), _up(p * scene.candidates), int(notes), int(guide)
    topics = n * _up(k / 5)
    doubts = _up(p * scene.doubts)
    # 短书的导读、复审各带一遍全书译文；和真办时用的是同一条线
    whole = 625 * w if _TRANSLATED * w <= DEFAULT_CONFIG.whole_text_chars else 0
    size: dict[str, dict[str, Any]] = {
        "识书": {"fixed": 1802, "paged": image * (min(2, p) + (min(6, p) if p > 2 else 0)), "out": 1665},
        "看接缝": {"fixed": 1110, "paged": 2 * image, "out": 136, "each": True},
        "照录": {"fixed": 3495, "paged": image, "out": 244 + 620 * book.density, "each": True},
        "先看原页": {"fixed": 623, "paged": 1.9 * image, "out": 351, "each": True},
        "对着底本核": {"fixed": 3135, "paged": 1.9 * image + 620 * book.density, "out": 32, "each": True},
        "读页复看": {"fixed": 5991, "paged": 2 * image + _ZOOM, "out": 190, "each": True},
        "通书": {"fixed": 2000, "paged": 750 * w, "out": 400 + 50 * p},
        "定名": {"fixed": 2000, "paged": 750 * w, "names": table, "out": 800 + 30 * p + 45 * t},
        "翻译": {"fixed": 1790 * counts.get("翻译", 0), "paged": 620 * w, "names": table * counts.get("翻译", 0), "out": 578 * w + 112 * captions},
        "译文校对": {"fixed": 2050 * counts.get("译文校对", 0), "paged": 1250 * w, "names": table * counts.get("译文校对", 0),
                 "out": 250 * counts.get("译文校对", 0)},
        "译文复看": {"fixed": 2300 * counts.get("译文复看", 0), "names": table * counts.get("译文复看", 0), "out": 105 * doubts},
        "改名复看": {"fixed": 3000, "names": table, "out": 100, "each": True},
        "整段重译": {"fixed": 11000, "names": 3 * table, "out": 1800, "each": True},  # 重译、补查、再复看各一件
        "通读": {"fixed": 2000 * counts.get("通读", 0), "paged": 625 * w, "out": 160 * w, "annex": 100 * k * n},
        "注释统筹": {"fixed": 2500, "names": table, "out": 0, "each": True},
        "写注": {"fixed": 1600 + 625 * min(p, 25) * book.density, "names": table, "out": 0, "each": True},
        "写导读": {"fixed": 4300 + whole, "names": table, "out": 1591, "each": True},  # 导读 1191，复审跟着多写约 400
        "注释导读复审": {"fixed": 5000 + whole + 180 * topics, "names": table, "out": 200, "each": True},
    }
    # 附项里不随件数、只随候选和题目长的那一截
    windows = counts.get("注释统筹", 0)
    more = {"注释统筹": (1200 * w + 100 * k + max(windows - 1, 0) * 40 * topics, 105 * k), "写注": (1450 * topics, 130 * topics),
            "注释导读复审": (1400 * topics, 150 * topics)}
    for label, (put, out) in more.items():
        size[label] |= {"more_in": put * n, "more_out": out * n}
    return size


def _share(label: str) -> str:
    """这一件的字归哪一列；说明和词表另归。"""
    return ANNEX if STEPS[label][2] == "附项" else REWORK if label in ("读页复看", "译文复看", "改名复看", "整段重译") else PAGED


def lines(book: Book, scene: Scene, counts: dict[str, int], notes: bool, guide: bool) -> list[dict[str, Any]]:
    """一件一行：几件，输入、输出，和分到五列里各多少。"""
    size, out = _sizes(book, scene, counts, notes, guide), []
    for label in STEPS:
        if not (count := counts.get(label, 0)):
            continue
        s, own = size[label], _share(label)
        many = count if s.get("each") else 1
        if (seen := book.seen.get(label)) and seen["件数"]:  # 这本书自己实收过的，比样本作数
            put, back = (count * seen[k] for k in (("输入最大", "输出最大") if scene is HIGH else ("输入", "输出")))
            split = {own: put + back}
            annex = 0
        else:
            fixed, names = many * s["fixed"], many * s.get("names", 0)
            paged, back, annex = many * s.get("paged", 0) + s.get("more_in", 0), many * s["out"] + s.get("more_out", 0), s.get("annex", 0)
            put = fixed + names + paged
            split = {own: put + back} if own in (ANNEX, REWORK) and not (own == REWORK and names) else {}
            if not split:
                split = {own: back + paged + (fixed if own == REWORK else 0), GLOSSARY: names, FIXED: 0 if own == REWORK else fixed}
        row = {"件": label, "段": STEPS[label][2], "工序": STEPS[label][0], "件数": count, "输入": round(put), "输出": round(back + annex),
               "实收": bool(seen)}
        total = row["输入"] + row["输出"]
        columns = {c: round(split.get(c, 0)) for c in COLUMNS}
        columns[ANNEX] += round(annex)
        columns[own] += total - sum(columns.values())  # 四舍五入的零头归自己那一列，五列加起来正好是这一行
        out.append({**row, "分列": columns})
    return out


def total(rows: list[dict[str, Any]]) -> tuple[int, int]:
    return sum(r["输入"] for r in rows), sum(r["输出"] for r in rows)


Counts = Callable[[Scene], dict[str, int]]


def estimate(plan: dict[str, Any], book: Book, counts: Counts, *, notes: bool = True, guide: bool = True, page_count: int | None = None,
             whole: tuple[int, int] | None = None, largest_bound: tokens.LargestBound | None = None, by_batch: bool = True) -> dict[str, Any]:
    """两种情景的数合成单子上的一份估计。

    低、高是两头；预计取正中，只用来定建议上限和“还要用多少”。最高、单件最大照老办法（每件发满、写满）算，是防备用的数。
    派单里选了走批处理的几件另成一行，照批处理价估；by_batch 为假的是试读、重读这些一律即时的段。
    """
    from . import capacity
    warnings = []
    made = {}
    for s in (LOW, HIGH):
        jobs = dict(counts(s))
        if jobs.get("注释统筹") and plan["services"][tokens._ref(plan, "注释统筹", "note_plan")].get("protocol"):
            windows, warning = capacity.planning_count(plan, book.pages, book.density, names_of(book, s), _up(book.pages * s.candidates))
            jobs["注释统筹"] = max(windows, jobs["注释统筹"])
            warnings.append(f"{s.name}情形估计统筹 {jobs['注释统筹']} 件，按型号试装，候选齐后重算{'。' if warning else ''}{warning.rstrip('。')}")
        made[s] = lines(book, s, jobs, notes, guide)
    low, high = ({r["件"]: r for r in made[s]} for s in (LOW, HIGH))
    rows: dict[tuple[str, str, bool], dict[str, Any]] = {}
    old: dict[str, int] = {}
    batched = {x for x, name in CHOICE.items() if by_batch and name in (plan.get("批处理") or ())}
    for label in (x for x in STEPS if x in low or x in high):
        process, name, _ = STEPS[label]
        ref = tokens._ref(plan, name, process)
        row = rows.setdefault((process, ref, label in batched), {"工序": process, "型号引用": ref, **({"批处理": True} if label in batched else {}), "件数": 0, "预计输入": 0, "预计输出": 0,
                                               **{k: 0 for k in ("低输入", "低输出", "高输入", "高输出")}})
        for side, found in (("低", low.get(label)), ("高", high.get(label))):
            for k in ("输入", "输出"):
                row[side + k] += found[k] if found else 0
        count = high.get(label, low.get(label))["件数"]
        row["件数"] += count
        old[name] = old.get(name, 0) + count
        if label == "整段重译":
            old["重译补查和复看"] = 2 * count
    for row in rows.values():
        for k in ("输入", "输出"):
            row["预计" + k] = -(-(row["低" + k] + row["高" + k]) // 2)
    size = {} if whole is None else {"whole": whole[0], "whole_chars": whole[1]}
    guard = tokens.estimate(old, plan, page_count or book.pages, largest_bound=largest_bound, **size)
    parts = list(rows.values())
    waves = []
    for name, labels in ROUNDS:
        inside = [{"件": x, "型号引用": tokens._ref(plan, STEPS[x][1], STEPS[x][0]), "批处理": True, "件数": high[x]["件数"], "单件最大": guard["各件最大"][STEPS[x][1]],
                   "输入上界": guard["各件最大"][STEPS[x][1]] - _written(plan, STEPS[x][1], STEPS[x][0])} for x in labels if x in batched and x in high]
        if inside:
            waves.append({"轮": name, "各件": inside, "占用": sum(r["件数"] * r["单件最大"] for r in inside)})
    return {
        **({"批处理各轮": waves, "批处理占用": max(x["占用"] for x in waves)} if waves else {}),
        "件数": guard["件数"], "低": sum(total(made[LOW])), "高": sum(total(made[HIGH])),
        "预计": sum(r["预计输入"] + r["预计输出"] for r in parts), "最高": guard["最高"], "单件最大": guard["单件最大"], "分项": parts,
        "分列": {c: [sum(r["分列"][c] for r in made[s]) for s in (LOW, HIGH)] for c in COLUMNS},
        "分段": {part: [sum(r["输入"] + r["输出"] for r in made[s] if r["段"] == part) for s in (LOW, HIGH)]
               for part in dict.fromkeys(STEPS[x][2] for x in STEPS if x in low or x in high)},
        "各件": [{"件": x, "件数": [side[x]["件数"] if x in side else 0 for side in (low, high)],
                 "Token": [side[x]["输入"] + side[x]["输出"] if x in side else 0 for side in (low, high)],
                 **{k: [side[x][k] if x in side else 0 for side in (low, high)] for k in ("输入", "输出")},
                 "照": "本书实收" if x in book.seen and book.seen[x]["件数"] else "八页样本"} for x in STEPS if x in low or x in high],
        "words": [*guard["words"], *warnings],
    }


def _written(plan: dict[str, Any], label: str, process: str) -> int:
    """占额里留给回件的那一截（连关不掉的思考）；减掉它就是输入的上界。"""
    fact = plan["services"][tokens._ref(plan, label, process)]
    room = api_protocols.output_bound(fact, deepseek.max_tokens(process))
    return min(room, fact.get("max_output_tokens") or room)


def before_opening(plan: dict[str, Any], page_count: int, trial_pages: int, cap: int | None = None, rates: tokens.Rates | None = None, *,
                   trial_translate: bool = False, largest_bound: tokens.LargestBound | None = None) -> dict[str, Any]:
    """开书以前的单子：前期（识书、试读，勾了的再加一笔试译）要多少，整本粗估，和只管前期的建议上限。"""
    from . import tryout

    trial = min(trial_pages, page_count)
    book = Book(page_count, image=images_of(plan), trial=trial)
    early = estimate(plan, book, lambda s: early_counts(trial, page_count, s), notes=False, guide=False, largest_bound=largest_bound, by_batch=False)
    whole = estimate(plan, book, lambda s: {**reading_counts(book, s), **making_counts(book, s, True, True)}, largest_bound=largest_bound)
    likely = tryout.early_range(trial)
    extra = tryout.estimate(tokens._ref(plan, "", "translate"), likely["低"], likely["高"])
    asked = early["预计"] + (extra["预计"] if trial_translate else 0)
    suggested = tokens.suggest_cap(0, asked, max(early["单件最大"], tryout.LIMIT if trial_translate else 0))
    words = [
        f"开书先办前期（识书，试读 {trial} 页）：预计 {_words(early)}，最高（每件都重办、都写满）{tokens.short(early['最高'])}。完成后停下，确认以后才继续",
        *([f"再试译试读页里能独立读完的段：另加 {_words(extra)}，最多发送一次"] if trial_translate else []),
        f"{page_count} 页整本粗估 {_words(whole)}，含试读和两项附项。现在只知道页数，按平常和偏多两种情形估算，"
        "误差较大：文字比样本密一倍，随页的几项也会翻倍。试读以后按实际重新估算",
        f"建议上限 {tokens.short(suggested)} Token，只管到试读结束，不含之后的。实际扣费以服务商账单为准", *early["words"]]
    if cap is not None and cap < asked:
        words.append(f"你填写的上限是 {tokens.short(cap)} Token，低于试读的预计用量，可能中途停下")
    cost = {k: tokens.cost(v, rates) for k, v in (("early", early), ("try_translate", extra), ("whole", whole))}
    money = cost["whole"]["money"]
    return {"unit": tokens.UNIT, "pages": page_count, "trial": trial, "early": {"likely": early["预计"], "low": early["低"], "high": early["高"], "most": early["最高"]},
            "whole": {"likely": whole["预计"], "low": whole["低"], "high": whole["高"]}, "suggest_cap": suggested, "words": words,
            "usd": money["words"] if money["known"] else None, "cost": cost, "estimates": {"early": early, "try_translate": extra, "whole": whole}}


def kept(made: dict[str, Any]) -> dict[str, Any]:
    """开书时估的数存进委托的那几样；重估以后旧的还查得到。"""
    return {k: {x: made["estimates"][k][x] for x in ("低", "高", "预计", "分列")} for k in ("early", "whole")}


def _words(est: dict[str, Any]) -> str:
    return f"{tokens.short(est['低'])} 到 {tokens.short(est['高'])} Token"


def images_of(plan: dict[str, Any], processes: tuple[str, ...] = ("transcribe",)) -> tuple[int, int]:
    """还没出页图时，一张整页图约几个 Token：低照样本实收，高照型号写明的封顶；型号没写的照内部示例值。"""
    facts = [(plan.get("services") or {}).get(tokens._ref(plan, "", p)) or {} for p in processes]
    cap = max(f.get("image_tokens") or tokens.IMAGE_TOKENS_GUESS for f in facts)
    return min(IMAGE_SEEN, cap), cap


def seen_in(store: Any, plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """这本书读页几道自己实收过的：件 → 几件、输入输出的均数和最大数。换过型号的不算，用量没拿到的不算。"""
    found: dict[str, list[dict[str, Any]]] = {}
    names = {("seam_observe", 1): "看接缝", ("proofread", 1): "先看原页", ("proofread", 2): "对着底本核", ("transcribe", 1): "照录", ("reading_review", 1): "读页复看"}
    for item in tokens.detail(store)["items"]:
        label = names.get((item["process"], item["step"]))
        if label and item["input"] is not None and item["why"] == "首发" and item["model"] == tokens._ref(plan, "", item["process"]):
            found.setdefault(label, []).append({"输入": item["input"] + item["cache_read"] + item["cache_write"], "输出": item["output"]})
    return {label: {"件数": len(rows), **{k: round(sum(r[k] for r in rows) / len(rows)) for k in ("输入", "输出")},
                    **{k + "最大": max(r[k] for r in rows) for k in ("输入", "输出")}} for label, rows in found.items()}


def with_density(book: Book, density: tuple[int, int] | None) -> Book:
    return book if density is None else replace(book, density=density[0] / PAGE_DENSITY[0])


__all__ = ["Book", "COLUMNS", "before_opening", "EARLY_STEPS", "HIGH", "LOW", "MAKING_STEPS", "PAGE_DENSITY", "READING_STEPS", "Scene", "early_counts", "estimate",
           "images_of", "kept", "lines", "making_counts", "reading_counts", "replace", "seen_in", "total", "with_density"]
