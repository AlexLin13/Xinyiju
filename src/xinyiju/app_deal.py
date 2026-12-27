"""委托的命令和工作台动作：第一屏、试译、第二次点头、到这里停。业务在 commission、front_desk、quote、tryout，估算在 scenes。

这里只把一张单子的每个数、每句话备齐交给界面，和把读者的点头换成命令。界面不另算钱、不另拼条件。
每个“预计”都是 tokens.cost 那一种样子：低高两头、说给人看的话、照读者填的价约多少钱、没有价时可以展开看的例价。
"""

from __future__ import annotations

import argparse
import json
import tempfile
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

from . import api_connector, app_connect, batches, book_app, book_traits, cache_policy, commission as cm, connections, d_draft as d
from . import decisions, desk_draft, estimate_scope, front_desk, intake, model_advice, money_guard, pricing, quote, scenes, sources, tokens, trial_pages, tryout
from . import plan as plans
from .config import DEFAULT_CONFIG
from .connector import ConnectorRegistry
from .dispatch import BookDispatcher
from .page_images import PdfRenderError, open_pdf_info

OPENING, DEAL, QUOTE = "opening", "deal", "quote"
_REASONS = {"single_send_refused": "对方拒绝回答", "single_send_truncated": "回件写到一半断了", "single_send_incomplete": "有的段没有交回来，或者交回来的不合格",
            "single_send_not_accepted": "服务商没有受理，没有占用", "single_send_unavailable": "这条连接现在不能发送，没有占用",
            "single_send_uncertain": "未收到有效响应，服务商可能已经计费，按最高用量预留"}


# --- 命令：试译 ---


USAGE: dict[str, str] = {
    "先收着": "先收着 <原书> <书文件夹> [--书名 <名>] [--接着的图 <文件> …] [--编码 utf-8|gb18030]；只存原件，不发送",
    "首次委托": "首次委托 <书文件夹> [--型号 <连接号/型号名>] [--更强型号 <名，或者 不用>] [--工序型号 <工序>=<型号> …] [--范围 <页>] [--试读 <几页> | --试读页 <页>] "
              "[--试译] [--书名 <名>] [--上限 <几个 Token>] [--金额 <累计最多花多少>] [--码 <码>] [--同时 <几件>]；用于已收进书房的书，不带码是只看报价",
    "试译": "试译 <书文件夹> [--段 <段号> …] [--上限 <加到多少>] [--金额 <累计最多花多少，或者 不用>] [--码 <码>] [--同时 <几件>]；不带码是只看报价，最多发送一次"}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    if action == "先收着":
        parser.add_argument("pdf", type=book_app._folder)
        parser.add_argument("--接着的图", dest="more", type=book_app._folder, nargs="+", default=[])
        parser.add_argument("--编码", dest="encoding", choices=intake.ENCODINGS, default="")
        parser.add_argument("--当时选的", dest="draft", default="{}")  # 工作台替读者记下第一屏上选过什么，不算准许
    parser.add_argument("folder", type=book_app._folder)
    if action != "先收着":
        parser.add_argument("--金额", dest="money", type=money_guard.typed)  # 金额保护，见 money_guard；不写就是照旧
    if action in ("先收着", "首次委托"):
        parser.add_argument("--书名", dest="title", default="")
    if action == "先收着":
        return
    if action == "首次委托":
        for flag, name in (("--型号", "model"), ("--更强型号", "second"), ("--范围", "pages"), ("--试读页", "trial_pages")):
            parser.add_argument(flag, dest=name)
        parser.add_argument("--工序型号", dest="per", nargs="+")
        parser.add_argument("--缓存", dest="cache", choices=tuple(book_app.CACHE_WORDS.values()))
        parser.add_argument("--批处理", dest="batch", nargs="+")
        parser.add_argument("--试读", dest="trial", type=book_app._whole, default=front_desk.DEFAULT_TRIAL_PAGES)
        parser.add_argument("--试译", dest="try_translate", action="store_true")
        parser.add_argument("--上限", dest="cap", type=book_app._amount)
        parser.add_argument("--码", dest="token")
        parser.add_argument("--同时", dest="at_once", type=book_app._at_once)
        return
    parser.add_argument("--段", dest="picks", nargs="+")
    parser.add_argument("--上限", dest="cap", type=book_app._amount)
    parser.add_argument("--码", dest="token")
    parser.add_argument("--同时", dest="at_once", type=book_app._at_once)


def try_out(app: Any, args: argparse.Namespace) -> int:
    """`试译`：先看这几段多大、最多占多少；照码点头才发，发完停回原处。"""
    if args.token is None:
        with book_app.reading(args.folder) as store:
            made = _offer(store, args)
        app.say("\n".join(_offer_words(args, made)))
        return book_app.OK
    with book_app._writing(args.folder) as store:
        app.check_running(store, book_app._command("继续", args.folder))
        try:
            fresh = tryout.accept(store, args.token, picks=args.picks, cap_micros=book_app._micros(args.cap, pricing.money(store)), money=args.money)
        except cm.StaleConfirmation as exc:
            raise book_app.Halt(book_app.UNCONFIRMED, f"{exc}：\n{book_app._command('试译', args.folder)}") from exc
        except ValueError as exc:
            raise book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。") from exc
        app.say("已记录，只发送这一次。" if fresh else "这张报价已经确认过，不会再次发送。")
        args.slow, args.ledger = 0.0, None
        return app.work(store, args, *app.outside(store, args))


def _offer(store: Any, args: argparse.Namespace) -> dict[str, Any]:
    try:
        return tryout.offer(store, picks=args.picks, cap_micros=book_app._micros(args.cap, pricing.money(store)), money=args.money)
    except ValueError as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。") from exc


def _offer_words(args: argparse.Namespace, made: dict[str, Any]) -> list[str]:
    lines = ["试译单"]
    for x in made["objects"]:
        lines.append(f"  {'送' if x['picked'] else '不送'}  {x['segment_id']} 第 {'、'.join(p[1:] for p in x['pages'])} 页 {x['role']}，{len(x['text'])} 字"
                     + (f"：{x['why_not']}" if x["why_not"] else ""))
    if made["bound"]:
        cost = tokens.cost(made["estimate"], connections.rates)
        lines += [f"{cost['words']}，照你填的价{cost['money']['words']}",
                  f"最多占 {made['bound']['total']:,}（写进去至多 {made['bound']['input']:,}，写回来连思考至多 {made['bound']['output']:,}），一件准许 {made['limit']:,}",
                  "译名还没有定，正式翻译时可能会再译一遍"]
    lines += [f"现在不能确认：{x}" for x in made["why_not"]]
    if made["can"]:
        more = [*(["--段", *args.picks] if args.picks else []), *(["--上限", str(made["cap_micros"])] if args.cap else []), *money_guard.argv(args.money)]
        lines += ["只试这一次，请敲：", book_app._command("试译", args.folder, "--码", made["token"], *more)]
    return lines


# --- 命令：先收着，回头再委托 ---


def hold(app: Any, args: argparse.Namespace) -> int:
    """`先收着`：建书、存原件，到此为止。没有委托，上限是零，继续也不会发。"""
    book_app._check_target(args.folder)
    try:
        draft = json.loads(args.draft)
        with tempfile.TemporaryDirectory(prefix="xinyiju-", ignore_cleanup_errors=True) as work:
            taken = intake.prepare([args.pdf, *args.more], Path(work), args.encoding)
        count = open_pdf_info(taken.pdf).page_count
    except intake.NeedsEncoding as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}没有建书。\n{intake.choice_words(exc.look)}") from exc
    except (ValueError, intake.CannotTake, PdfRenderError) as exc:
        raise book_app.Halt(book_app.REFUSED, f"{book_app._plain(exc)}没有建书。") from exc
    held = front_desk.held_commission([f"p{n}" for n in range(1, count + 1)], args.title.strip(), draft)
    with app.create(args.pdf, args.folder, args.title.strip() or Path(taken.name).stem, None, early=lambda _: held, real=pricing.API, taken=taken):
        app.say(f"已收进书房，共 {count} 页，只存在本机，没有发送。要办理请敲：\n{book_app._command('首次委托', args.folder)}")
    return book_app.OK


def first(app: Any, args: argparse.Namespace) -> int:
    """`首次委托`：收着的书，看第一张单子；照码点头才开始识书、试读。"""
    ask = {"pages": args.pages or "", "trial_pages": args.trial_pages or "", "trial": args.trial, "try_translate": args.try_translate, "cap": args.cap or "", "title": args.title, "money": args.money}
    from .workbench import Refused

    def sheet(store: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            source = _held_source(store)
            return _opening(source, {**ask, "plan": book_app._plan_asked(args, store) or source["draft"].get("plan")})
        except Refused as exc:
            raise book_app.Halt(book_app.REFUSED, f"{exc}什么都没有动。") from exc

    if args.token is None:
        with book_app.reading(args.folder) as store:
            made, early = sheet(store)
        typed = [*(x for flag, value in (("--范围", args.pages), ("--试读页", args.trial_pages), ("--书名", args.title), ("--上限", args.cap)) if value for x in (flag, value)),
                 "--试读", str(args.trial), *(["--试译"] if args.try_translate else []), *money_guard.argv(args.money), *book_app._plan_typed(early["choices"][cm.SERVICE])]
        app.say("\n".join([*(f"{x}。" for x in made["words"]), f"照你填的价，前期{made['early']['money']['words']}。", made["before_words"], *advice_words(made), *(f"还不能点：{x}" for x in made["why_not"]),
                           *(["照这一张办到试读，请敲：", book_app._command("首次委托", args.folder, "--码", made["token"], *typed)] if made["can_sign"] else [])]))
        return book_app.OK
    with book_app._writing(args.folder) as store:
        app.check_running(store, book_app._command("继续", args.folder))
        if front_desk.step(store) == front_desk.HOLD:
            made, early = sheet(store)
        else:
            made, early = {"token": ""}, {}
        try:
            fresh = front_desk.accept_first(store, args.token, made, early, args.money)
        except cm.StaleConfirmation as exc:
            raise book_app.Halt(book_app.UNCONFIRMED, f"{exc}：\n{book_app._command('首次委托', args.folder)}") from exc
        except ValueError as exc:
            raise book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。") from exc
        app.say("已确认，先识书、试读。" if fresh else "这张报价已经确认过，继续办理。")
        args.slow, args.ledger = 0.0, None
        return app.work(store, args, *app.outside(store, args))


def advised(plan: dict[str, Any], whole: dict[str, Any], pdf: bytes, allowed: list[int]) -> dict[str, Any]:
    """头一次可能花钱以前要摆出来的两样：各道工序交给谁合适，缓存办法省多少。只看本机的原书。"""
    return {"cache": cache_policy.outlook(plan, whole, DEFAULT_CONFIG.max_in_flight_orders), "advice": model_advice.advise(plan, whole, book_traits.look(pdf, allowed), len(allowed))}


def advice_words(made: dict[str, Any]) -> list[str]:
    """命令行的单子上：各道工序交给谁合适，这张用没用缓存，用了约省多少。"""
    c = made["cache"]
    now = "这张报价使用缓存；不用请加 --缓存 不用" if c["on"] else "这张报价不用缓存；要用请加 --缓存 用" if c["can"] else "用不了缓存：" + "；".join(dict.fromkeys(x["why"] for x in c["off"]))
    return ["各道工序交给谁：", *(f"  {x}" for x in made["advice"]["words"]), now,
            *(f"缓存估计（{x['currency']}，没有在真实服务上验过）：正常命中约省 {x['best']}，全部未命中约多花 {x['worst'].lstrip('-')}" for x in c["saving"])]


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"先收着": hold, "首次委托": first, "试译": try_out}


# --- 公用 ---


def _refused(words: str, status: HTTPStatus = HTTPStatus.CONFLICT) -> Exception:
    return app_connect._refused(words, status)


def _need(folder: Path | None) -> Path:
    if folder is None:
        raise _refused("要先说是哪一本书。", HTTPStatus.BAD_REQUEST)
    return folder


def _keys_ready(folder: Path, plan: dict[str, Any] | None) -> None:
    """在办的书点头以前：单子上要用的连接都确知本机有钥匙；没查过的不当成有。没另选派单的照书里现在的。"""
    if plan is None:
        with book_app.reading(folder) as store:
            plan = plans.current(store)
    if plan is not None:
        app_connect.need_ready((plan["default"], *plan["processes"].values(), plan["second"]))


def _flag(ask: dict[str, Any], name: str, default: bool = False) -> bool:
    if type(value := ask.get(name, default)) is not bool:
        raise _refused("报价里的选项写得不对。", HTTPStatus.BAD_REQUEST)
    return value


def _cap(ask: dict[str, Any]) -> int | None:
    """读者写的上限，几个 Token；没写是空。"""
    from . import workbench as w

    try:
        return pricing.TOKEN.micros(book_app._amount(text)) if (text := w._text(ask, "cap")) else None
    except (argparse.ArgumentTypeError, ValueError):
        raise _refused("上限要写成几个 Token，像 2000000、800K 或者 2.5M。", HTTPStatus.BAD_REQUEST) from None


def _cap_view(asked: int | None, granted: int, suggest: int, spent: int = 0) -> dict[str, Any]:
    """上限那一格：现在已准多少、建议多少、读者这次写的。建议只用来填格，没有写就还是原来的数。"""
    return {"granted": granted, "asked": asked, "suggest": suggest, "spent": spent, "will_be": granted if asked is None else asked,
            "words": f"建议 {tokens.short(suggest)}，只填入格子，确认以后生效" + (f"；不填就保持 {tokens.short(granted)}" if asked is None and granted else "")}


def _money_of(rows: list[dict[str, Any]], plan: dict[str, Any], rates: tokens.Rates) -> dict[str, Any]:
    """单子上某几件照读者填的价约多少钱：和整张的预计一个算法。价没填齐的 complete 为假。"""
    parts = []
    for row in rows:
        process, name, _ = scenes.STEPS[row["件"]]
        parts.append({"型号引用": tokens._ref(plan, name, process), **{side + k: row[k][n] for n, side in enumerate(("低", "高")) for k in ("输入", "输出")}})
    parts = [r for r in parts if any(v for k, v in r.items() if k != "型号引用")]
    if not parts:
        return {"complete": True, "words": "约 $0"}
    return {k: tokens.priced({"分项": parts}, rates)[k] for k in ("complete", "words")}


def _steps(plan: dict[str, Any], est: dict[str, Any]) -> list[dict[str, Any]]:
    """各步几件、交给谁、收在哪个域名。"""
    out = []
    for row in est["各件"]:
        process, name, part = scenes.STEPS[row["件"]]
        ref = tokens._ref(plan, name, process)
        out.append({"step": row["件"], "part": part, "count": row["件数"], "tokens": row["Token"], "basis": row["照"], "model": ref,
                    "label": plan["services"][ref]["label"], "host": plan["services"][ref]["host"], "sends_images": process in plans.SEES_PAGES})
    return out


# --- 第一屏 ---


def _page_set(ask: dict[str, Any], name: str) -> list[int]:
    from . import workbench as w

    try:
        return book_app._page_list(text) if (text := w._text(ask, name)) else []
    except argparse.ArgumentTypeError:
        raise _refused("页的写法不对，要像 1-3,5 这样。", HTTPStatus.BAD_REQUEST) from None


def _picked_source(desk: Any, ask: dict[str, Any]) -> dict[str, Any]:
    picked = desk.picked
    if not picked or ask.get("pdf") != picked["id"]:
        raise _refused("请先点选一份原书。")
    return {"name": picked["name"], "pages": picked["pages"], "format": picked["format"], "pdf": lambda: picked["pdf"], "is": {
        "点选": picked["id"], "次": desk.opening_epoch, "书库": str(desk.shelf.root.resolve()),
        "目标": ask.get("folder", ""), "书名": ask.get("title", ""), "原书": picked.get("seal") or [str(p) for p in picked["paths"]],
        **({"编码": picked["encoding"]} if picked.get("encoding") else {})}, "draft": {}}  # 原件的记号两种读法一样，照哪种读的要另写；不是 TXT 的码不变


def _held_source(store: Any) -> dict[str, Any]:
    """收着的书：原件就在书里，页数当场数。"""
    c = cm.current(store)
    if c is None or c["stage"] != cm.HELD:
        raise _refused("这本书已经确认过首次报价，请看现在的报价。")
    original = next(o for o in store.list_originals() if o.original_id == book_app.ORIGINAL_ID)
    return {"name": original.filename, "pages": len(c["pages"]), "format": sources.format_of(store), "encoding": sources.encoding_of(store) or None, "pdf": lambda: store.read_original_bytes(book_app.ORIGINAL_ID), "draft": c["choices"]["当时选的"],
            "is": {**decisions.identity(store), "委托": cm.adopted_version(store, "commission"), **cm.stops(store)}}


def _opening(source: dict[str, Any], ask: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """第一屏那张单子，和点了头要存的那份前期授权。原书在点选以后、还是已经收着，都从这里拼。"""
    from . import workbench as w

    try_it, cap = _flag(ask, "try_translate"), _cap(ask)
    try:
        plan = plans.make(app_connect.asked_plan(ask))
    except ValueError as exc:
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None
    allowed, wanted = _page_set(ask, "pages") or list(range(1, source["pages"] + 1)), _page_set(ask, "trial_pages")
    if allowed[-1] > source["pages"]:
        raise _refused(f"这份原书只有 {source['pages']} 页，没有第 {allowed[-1]} 页。", HTTPStatus.BAD_REQUEST)
    if lost := [n for n in wanted if n not in allowed]:
        raise _refused(f"要试读的第 {'、'.join(map(str, lost))} 页不在准许翻看的范围里。", HTTPStatus.BAD_REQUEST)
    made = scenes.before_opening(plan, len(allowed), len(wanted) or app_connect._trial(ask), cap, rates=connections.rates, trial_translate=try_it,
                                 largest_bound=api_connector.largest_bound)
    early, whole, count = made["estimates"]["early"], made["estimates"]["whole"], made["trial"]
    guard = _guard_of(None, plan, ask, early)
    basis = {"单子": "开书", **source["is"], "准许翻看": allowed, "试读": wanted or made["trial"], "试译": try_it, cm.SERVICE: plan, "价": pricing.rates_of(plan), "上限": cap, **guard["basis"]}
    first_pages = min(DEFAULT_CONFIG.scout_first_pages, len(allowed))
    more = min(DEFAULT_CONFIG.scout_more_pages, len(allowed) - first_pages)
    why_not = [*([] if cap else ["请填写累计最多准用多少 Token"]), *guard["why"]]
    sheet = {
        "kind": OPENING, "money": guard["view"], "token": cm.token_of(basis), "can_sign": not why_not, "why_not": why_not,
        "name": source["name"], "pages": source["pages"], "format": source["format"], "encoding": source.get("encoding"), "allowed": allowed, "draft": source["draft"],
        "trial": {"count": count, "pages": wanted, "words": f"试第 {'、'.join(map(str, wanted))} 页" if wanted else f"试 {count} 页，识书以后按难易挑选，会写明是哪几页"},
        "sends_to": plans.sends_to(plan), "plan": {k: plan[k] for k in ("default", "processes", "second")}, "steps": _steps(plan, early),
        "may_see": {"pages": allowed, "scout_first": first_pages, "scout_more": more,
                    "words": f"识书先看 {first_pages} 页，至多再看 {more} 页，都在选定的范围里。核对接缝和对校会看相邻页，包括范围两头紧挨着的各一页，也可能放大局部。同一页会发送不止一次，次数已经算在内"},
        "early": made["cost"]["early"], "early_split": early["分列"],
        "try_translate": {"on": try_it, "cost": made["cost"]["try_translate"], "limit": tryout.LIMIT, "sends": 1, "words": "再试译试读页里能独立读完的段，最多发送一次",
                          "why": ["译名还没有定，正式翻译时可能会再译一遍", "按相似的两页推算，长段、图片和不同的模型会有出入", "没有完整的一段就不发送，仍可查看照录", "没有译成或译文不全都不自动重试"]},
        "whole": made["cost"]["whole"], "whole_split": whole["分列"], "whole_steps": _steps(plan, whole), "whole_words": "整本的粗估，含试读；不计入这一次的上限",
        "unknown": ["字的疏密：现在只知道页数", "图说、注释、名字各有多少", *early["words"]],
        "cap": _cap_view(cap, 0, made["suggest_cap"]), "stop": cm.TO_TRIAL, "stop_words": "这一次只到试读结束，完成后停下",
        "before_words": "原书仍在本机，确认以前不会发送", "money_notes": list(tokens.MONEY_NOTES), "words": made["words"],
        "goes_out": trial_pages.goes_out(wanted, source["pages"], allowed, scout=(first_pages, more)),
    }
    sheet |= advised(plan, whole, source["pdf"](), allowed)
    try:
        granted = front_desk.early_commission([f"p{n}" for n in allowed], count, plan["default"], cap, w._text(ask, "title"), plan["second"], plan=plan,
                                              trial_translate=try_it, wanted=[f"p{n}" for n in wanted], estimate=scenes.kept(made)) if cap else {}
    except ValueError as exc:
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None
    return sheet, granted or {"choices": {cm.SERVICE: plan}}


def _guard_of(store: Any, plan: dict[str, Any] | None, ask: dict[str, Any], est: dict[str, Any] | None) -> dict[str, Any]:
    """金额保护那一格，照网页交来的选择拼。"""
    try:
        return money_guard.propose(store, plan, ask.get("money"), largest=est and {"total": est["单件最大"]}, est=est)
    except ValueError as exc:
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None


def _guard_argv(ask: dict[str, Any]) -> list[str]:
    try:
        return money_guard.argv(ask.get("money"))
    except ValueError as exc:
        raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from None


def look_opening(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """第一屏那张单子。只算数，不查钥匙、不发请求、不建书。改了哪一样就再问一次。带 book 的是先前收着的那一本。"""
    if folder is None:
        return _opening(_picked_source(desk, ask), ask)[0]
    with book_app.reading(folder) as store:
        source = _held_source(store)
        return _opening(source, {**ask, "plan": ask.get("plan") or source["draft"].get("plan")})[0]


def _ask_argv(ask: dict[str, Any], *names: tuple[str, str]) -> list[str]:
    from . import workbench as w

    return [f"--{flag}={value}" for flag, name in names if (value := w._text(ask, name))]


def _sign_opening(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """点头办到试读；hold 为真的只收进书房，不授权也不发。"""
    from . import workbench as w

    title, plan, shared = w._text(ask, "title"), app_connect.asked_plan(ask), (("书名", "title"), ("范围", "pages"), ("试读页", "trial_pages"), ("上限", "cap"))
    if any(ord(c) < 32 for c in title):
        raise _refused("书名不能换行。", HTTPStatus.BAD_REQUEST)
    if not _flag(ask, "hold") and plan is not None:  # 先收着的不发东西，用不着钥匙
        app_connect.need_ready((plan["default"], *plan["processes"].values(), plan["second"]))
    if folder is not None:
        return desk._start(ask["book"], "首次委托", [str(folder), "--码", w._token(ask), "--试读", str(len(_page_set(ask, "trial_pages")) or app_connect._trial(ask)), *_ask_argv(ask, *shared),
                                                 *(["--试译"] if _flag(ask, "try_translate") else []), *_guard_argv(ask), *w._at_once(ask), *app_connect.plan_argv(plan)], plan=plan)
    with desk._lock:
        source = _picked_source(desk, ask)
        picked, shelf = desk.picked, desk.shelf
    if not app_connect._unchanged(picked):
        raise _refused("选择以后这份原书变了，或者读不到了。请重新选择，核对页数和估算以后再确认。")
    book, *more = picked["paths"]
    pictures = [*(["--编码", encoding] if (encoding := app_connect.told_encoding(picked)) else []), *(["--接着的图", *map(str, more)] if more else [])]
    if _flag(ask, "hold"):
        draft = {k: ask[k] for k in ("pages", "trial", "trial_pages", "try_translate", "plan") if ask.get(k)}
        spot = desk.new_place(ask.get("folder"))
        return desk._start(spot.name, "先收着", [str(book), str(spot), f"--当时选的={json.dumps(draft, ensure_ascii=False)}", *_ask_argv(ask, ("书名", "title")), *pictures])
    made, _ = _opening(source, ask)
    if made["token"] != w._token(ask):
        raise _refused("报价和你看的时候不一样：原书、页、服务、价格或上限变过。请核对新的报价再确认。")
    if made["why_not"]:
        raise _refused("；".join(made["why_not"]) + "。", HTTPStatus.BAD_REQUEST)
    # 先在同一把锁下用掉本次决定。排队失败也必须重新看单，重开工作台会重选随机的点选号。
    with desk._lock:
        if desk.picked is not picked or desk.shelf is not shelf or desk.opening_epoch != source["is"]["次"]:
            raise _refused("这张报价已经用过，或者换过书，请重新确认。")
        spot = desk.new_place(ask.get("folder"))
        if spot.parent != shelf.root:
            raise _refused("书库已变，请重新确认。")
        desk.opening_epoch += 1
        return desk._start(spot.name, "委托", [str(book), str(spot), "--试读", str(made["trial"]["count"]), *_ask_argv(ask, *shared), *_guard_argv(ask), *w._at_once(ask), *app_connect.plan_argv(plan),
                                             *(["--试译"] if made["try_translate"]["on"] else []), *pictures], plan=plan)


# --- 看试读和试译 ---


def _picks(ask: dict[str, Any]) -> list[str] | None:
    picks = ask.get("segments")
    if picks is not None and not (isinstance(picks, list) and picks and all(isinstance(x, str) and x[:1] == "U" and x[1:].isdecimal() for x in picks)):
        raise _refused("要试译哪几段写得不对。", HTTPStatus.BAD_REQUEST)
    return picks


def _offer_view(store: Any, made: dict[str, Any], segments: dict[str, Any]) -> dict[str, Any]:
    granted = store.get_book_meta()["budget_limit_micros"]
    asked = made["cap_micros"] if made["cap_micros"] != granted else None
    return {"can": made["can"], "why_not": made["why_not"], "token": made["token"] if made["can"] else "", "limit": made["limit"], "bound": made["bound"], "model": made["model"],
            "count": len(made["picked"]), "objects": [{**x, "text": front_desk.readable(x["text"], segments), "chars": len(x["text"])} for x in made["objects"]],
            "cost": tokens.cost(made["estimate"], connections.rates) if made["estimate"] else None,
            "cap": {**_cap_view(asked, granted, made.get("suggest_cap", granted), made["spent"]), "needed": made.get("cap_needed")}, "money": made["money"],
            "words": [f"送 {len(made['picked'])} 段，都在试读页里能独立读完" if made["picked"] else "没有能单独试译的段",
                      "最多发送一次，没有译成或译文不全都不自动重试", "译名还没有定，正式翻译时可能会再译一遍"]}


def _translation_view(store: Any, segments: dict[str, Any]) -> dict[str, Any] | None:
    if (done := tryout.result(store)) is None:
        return None
    _, found = tryout.pieces(store)
    sent = {x["segment_id"] for x in done["segments"]}
    return {**done, "why": _REASONS.get(done["why"], done["why"]), "expected": tokens.cost(done["expected"], connections.rates),
            "segments": [{**x, "source": front_desk.readable(x["source"], segments), "text": x["text"] and front_desk.readable(x["text"], segments)} for x in done["segments"]],
            "covered": sum(x["text"] is not None for x in done["segments"]), "sent": len(done["segments"]),
            "left_out": [{"segment_id": x["segment_id"], "role": x["role"], "pages": x["pages"], "why": x["why_not"] or "这一次没有挑它"} for x in found if x["segment_id"] not in sent]}


def look_trial(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """对照看试读和试译：每一页读出了什么、哪里拿不准；译出来的几段、没译的为什么；没试过的给那一格单子。"""
    with book_app.reading(_need(folder)) as store:
        phase = tryout.trial_phase(store) if cm.current(store) is not None else None
        if phase is None:
            raise _refused("试读还没有办完。")
        try:
            made = tryout.offer(store, picks=_picks(ask), cap_micros=_cap(ask), money=ask.get("money"))
        except ValueError as exc:
            raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from exc
        segments = d.adopted(store, "segment")
        return {"pages": front_desk.trial_view(store), "notes": d.adopted(store, "read_phase")[str(phase.number)]["notes"],
                "translation": _translation_view(store, segments), "offer": _offer_view(store, made, segments), "step": front_desk.step(store),
                "state": tryout.state(store), "sample": made["sample"], "short": made["short"]}


def try_translate(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """点头试译这几段：照码，只发一次。"""
    from . import workbench as w

    picks, cap = _picks(ask), w._text(ask, "cap")
    _keys_ready(_need(folder), None)
    return desk._start(ask["book"], "试译", [str(_need(folder)), "--码", w._token(ask), *(["--段", *picks] if picks else []), *([f"--上限={cap}"] if cap else []), *_guard_argv(ask), *w._at_once(ask)])


# --- 第二次点头 ---


def _deal_argv(ask: dict[str, Any], stop: str) -> list[str]:
    """caps 是两个停点各自的上限，没分开写的用 cap。"""
    from . import workbench as w

    caps = ask.get("caps") or {}
    if not isinstance(caps, dict):
        raise _refused("上限写得不对。", HTTPStatus.BAD_REQUEST)
    cap = str(caps.get(stop) or "") if caps else w._text(ask, "cap")
    out = ["--办到", stop, *(f"--{flag}={value}" for flag, value in (("范围", w._text(ask, "pages")), ("上限", cap), ("书名", w._text(ask, "title"))) if value)]
    for name, default, flag in (("notes", True, "--不要注"), ("guide", True, "--不要导读"), ("keep_missing", True, "--交书前问我"), ("front_matter", False, "--出版事务照译")):
        out += [flag] if _flag(ask, name, default) is not default else []
    return out + _guard_argv(ask) + app_connect.plan_argv(app_connect.asked_plan(ask))


def _stop_view(offer: dict[str, Any], granted: int) -> dict[str, Any]:
    est, cap, spent, to_book = offer["estimate"], offer["cap_micros"], offer["spent"], offer["stop"] == cm.TO_BOOK
    low, high = spent + est["低"], spent + est["高"]
    warn = [f"上限 {cap:,} 低于预计累计用量 {low:,}，可能中途停下"] if cap < low else \
        [f"上限 {cap:,} 低于较高的预计 {high:,}，书较难时会停下"] if cap < high else []
    halts = ["上限不够发下一件", "有一件未收到有效响应，或者连续几件没有办成"]
    halts += [*(f"不符合：{x}" for x in front_desk.CONDITIONS), *([] if offer["chosen"]["缺口照做"] else ["成书以前有没抄出来、没对校、没译成、没校完的，你选了先问"])] if to_book \
        else ["定完名，出正式报价"]
    return {"token": offer["token"], "money": offer["money"], "can_sign": not offer["why_not"], "why_not": offer["why_not"], "cost": tokens.cost(est, offer["rates"].get), "split": est["分列"], "steps": _steps(offer["plan"], est),
            "batch": offer["batch"], "expected_total": [low, high], "cap": _cap_view(cap if cap != granted else None, granted, offer["suggest_cap"], spent), "bound": offer["bound"], "warn": warn,
            "words": f"会自动办到{'成书' if to_book else '定名，开译以前给出报价'}；累计到 {tokens.short(low)} 至 {tokens.short(high)}，上限 {tokens.short(cap)}", "will_stop": halts}


def look_deal(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """现在等着读者点头的那一整张：看完试读的（kind 是 deal），或者正式报价（kind 是 quote）。选得一样，码就一样。

    带 version 的是翻看先前那一张报价的留底。
    """
    from . import workbench as w

    with book_app.reading(_need(folder)) as store:
        if not pricing.by_token(store):
            raise _refused("这本书不是用你自己的连接办理的，请看原来的报价。")
        if ask.get("version") is not None:
            old = next((r for r in quote.records(store) if r["version"] == ask["version"]), None)
            if old is None:
                raise _refused("没有保存这张报价。", HTTPStatus.NOT_FOUND)
            return {**_quote_view(store, old["sheet"], None), "kind": "record", "version": old["version"], "at": old["at"], "through": old["through"]}
        step, granted = front_desk.step(store), store.get_book_meta()["budget_limit_micros"]
        try:
            if step == front_desk.WAIT_START:
                return _deal_view(store, ask, granted)
            if step == front_desk.WAIT_QUOTE:
                signed, seen = quote.signed_through(store), None
                if signed is not None and not {"notes", "guide", "keep_missing", "choices", "cap", "gaps", "plan", "money"} & set(ask):
                    seen = quote.through(store)  # 先照签下的选项摆出来，写明为什么没有接着办
                offer = seen["offer"] if seen else quote.make_quote(store, **w._quote_asked(ask, pricing.TOKEN, store))
                return {**_quote_view(store, offer, granted), "kind": QUOTE, "through": seen and {k: seen[k] for k in ("ok", "why", "lacks", "bound", "now", "asked")}}
        except ValueError as exc:
            raise _refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from exc
        raise _refused("现在没有等待确认的报价。")


def _at_once(store: Any) -> int:
    return cm.at_once(store) or DEFAULT_CONFIG.max_in_flight_orders


def _deal_view(store: Any, ask: dict[str, Any], granted: int) -> dict[str, Any]:
    from . import workbench as w

    halted = ["书停着，请先点“查看继续清单”继续，再确认"] if store.get_book_meta()["run_state"] != "running" else []
    offers = {stop: front_desk.start_offer(store, **w._parsed(_deal_argv(ask, stop), "开工单", pricing.TOKEN, store)) for stop in (cm.TO_BOOK, cm.TO_NAMES)}
    book, seen = offers[cm.TO_BOOK], scenes.seen_in(store, offers[cm.TO_BOOK]["plan"])
    plan, est, chosen = book["plan"], book["estimate"], book["chosen"]
    cost_of = lambda *names: _money_of([r for r in est["各件"] if scenes.STEPS[r["件"]][2] in names], plan, book["rates"].get)  # noqa: E731
    parts = {k: est["分段"].get(k, [0, 0]) for k in ("读页", "定名", "译校", "附项")}
    return {
        "kind": DEAL, "money": book["money"], "can_sign": not halted and any(not o["why_not"] for o in offers.values()), "why_not": halted or book["why_not"], "recommended": cm.TO_BOOK,
        "title": {"source": book["title"], "author": book["author"], "chinese": book["reader_title"], "opinion": book["title_opinion"]},
        "hard": {"troubles": book["troubles"], "notes": book["notes"],
                 "examples": [{"page": p["no"], "issue": f["issue"], "quote": f["quote"], "result": f["result"]} for p in book["trial"] for f in p["found"]],
                 "unknown": ["图说、注释、名字各有多少，读完全书才知道；现在按平常和偏多两种情形估算",
                             f"试读实收过的（{'、'.join(f'{k} {v['件数']} 件' for k, v in seen.items())}）按这本书估算，其余按样本" if seen else "试读没有可靠的用量，各步按样本估算"]},
        "pages": [int(p[1:]) for p in book["pages"]], "all_pages": [int(p[1:]) for p in book["all_pages"]], "trial_pages": [p["no"] for p in book["trial"]],
        "chosen": {"notes": chosen["AI 注"], "guide": chosen["导读"], "keep_missing": chosen["缺口照做"], "front_matter": chosen["出版事务照译"]},
        "front_matter_words": "出版事务也译" if chosen["出版事务照译"] else "出版事务仅留原页和中文题名", "original_notes": "原注始终保留",
        "options": {name: {"on": book["options"][k]["on"], "low": book["options"][k]["低"], "high": book["options"][k]["高"], "money": _money_of(book["options"][k]["各件"], plan, book["rates"].get),
                           "words": f"多用 {tokens.short(book['options'][k]['低'])} 到 {tokens.short(book['options'][k]['高'])} Token"} for name, k in (("notes", "AI 注"), ("guide", "导读"))},
        "options_words": "两样共用一次复审，两个差额不能相加",
        "missing_words": "没抄出来、没对校、没译成、没校完的地方照实标在成书里，不再询问" if chosen["缺口照做"] else "没抄出来、没对校、没译成、没校完的地方，交书前问你",
        "parts": [{"name": "读完原书并定名", "tokens": [a + b for a, b in zip(parts["读页"], parts["定名"])], "money": cost_of("读页", "定名")},
                  {"name": "翻译、校定", "tokens": parts["译校"], "money": cost_of("译校")},
                  {"name": "注与导读", "tokens": parts["附项"], "money": cost_of("附项")}],
        "granted": granted, "spent": book["spent"], "stops": {stop: _stop_view(o, granted) for stop, o in offers.items()}, "conditions": list(front_desk.CONDITIONS),
        "plan": batches.shown(plan), "sends_to": plans.sends_to(plan), "model_advice": book["model_advice"],
        "cache": cache_policy.outlook(plan, est, _at_once(store)), "batch": book["batch"], "advice": model_advice.for_book(store, plan, est, book["pages"]),
        "history": _history(store), "money_notes": list(tokens.MONEY_NOTES), "stop_here_words": "就到这里，保留已有的：不再发送请求，照录、试译和费用记录都保留",
        "goes_out": trial_pages.goes_out([int(p[1:]) for p in book["pages"]], len(book["all_pages"]), [int(p[1:]) for p in book["pages"]]),
    }


def look_deals(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """历次估的数和报价，办着、办完都能取。翻看哪一张，LOOK deal 带它的 version。"""
    with book_app.reading(_need(folder)) as store:
        return {"history": _history(store) if pricing.by_token(store) else [], "compared": estimate_scope.compare(store)}


def _history(store: Any) -> list[dict[str, Any]]:
    """先前估过的数，照先后；重估以后旧的都留着。"""
    out: list[dict[str, Any]] = []
    for rec in store.list_artifact_versions(d.BOOK_ID, artifact_kind="commission"):
        basis = rec.content["basis"]
        if "估计" in basis and not out:
            out += [{"what": what, "low": basis["估计"][k]["低"], "high": basis["估计"][k]["高"], "spent": 0}
                    for k, what in (("early", "开书时估的前期"), ("whole", "开书时粗估的整本"))]
        est = basis.get("预计") or {}
        if basis.get("单子") == "开工单" and "低" in est and all(x.get("token") != rec.content["token"] for x in out):
            out.append({"what": f"确认办到{basis[cm.STOP_AT]}时的估算", "low": est["低"], "high": est["高"], "spent": basis["已花"], "token": rec.content["token"]})
    return out + [{"what": "正式报价", "version": r["version"], "at": r["at"], "low": r["sheet"]["estimate"]["低"], "high": r["sheet"]["estimate"]["高"],
                   "spent": r["sheet"]["spent"], "why": r["through"]["为什么停下"]} for r in quote.records(store)]


def _quote_view(store: Any, offer: dict[str, Any], granted: int | None) -> dict[str, Any]:
    est, plan, names = offer["estimate"], offer["plan"], {quote.NOTES: "notes", quote.GUIDE: "guide", quote.KEEP_MISSING: "keep_missing"}
    ways = [{"gaps": None, "words": "照实标缺：带着已列的缺口办，成品里写明缺哪几页"}, {"gaps": quote.READ_AGAIN, "words": "只重读这些页并补定名，完成后重新报价，确认以后才开译"}]
    again = None
    if offer["pending"]:  # 重读会再发页图
        again = trial_pages.goes_out(offer["pending"], len(d.page_ids(store)), offer["numbers"])
        again["words"] += "。补回来的页影响前后段落的，相关的页会再核对一遍，连同后面一页也会发送"
    return {
        "money": offer.get("money"), **{k: offer[k] for k in ("token", "gaps", "pages", "numbers", "spent", "book_title", "author", "style", "toc", "names", "parts", "pending", "not_asked", "reused", "price")},
        "chosen": {name: offer["options"][k]["on"] for k, name in names.items()},
        "options": {names[k]: {"on": v["on"], "low": v["低"], "high": v["高"], "money": _money_of(v["各件"], plan, offer["rates"].get) if v.get("各件") else None, "words": f"多用 {tokens.short(v['低'])} 到 {tokens.short(v['高'])} Token"} for k, v in offer["options"].items() if "低" in v},
        "cost": tokens.cost(est, offer["rates"].get), "split": est.get("分列", {}), "steps": _steps(plan, est) if "各件" in est else [], "estimate_words": est["words"],
        "expected_total": [offer["spent"] + est[k] for k in ("低", "高")],
        "can_sign": granted is not None and not offer.get("why_not"), "why_not": offer.get("why_not", []), "goes_out": again if offer["gaps"] == quote.READ_AGAIN else None,
        "cap": None if granted is None else _cap_view(offer["cap_micros"] if offer["cap_micros"] != granted else None, granted, offer["suggest_cap"], offer["spent"]),
        "held": {"没抄出来": offer["pending"], "没对校": offer["unproofread"], "没对校的页界": offer["unchecked_boundaries"], "还没着落": offer["open_questions"]},
        "ways": ways if offer["pending"] else [], "lock_conflicts": quote.lock_conflicts(store), "sends_to": plans.sends_to(plan),
        "plan": batches.shown(plan), "history": _history(store), "money_notes": list(tokens.MONEY_NOTES),
        "cache": cache_policy.outlook(plan, est, _at_once(store)), "batch": offer.get("batch"),
        "advice": None if granted is None else model_advice.for_book(store, plan, est, offer["pages"])}  # 翻看留底的，不拿现在的建议充当时的


def sign(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """读者点头。先核没签字的草稿就是现在这一版、和要签的一致，再照码去办。"""
    return desk_draft.signing(desk, folder, ask, lambda: _sign(desk, folder, ask))


def _sign(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """照看过的那一张的码，换成一条命令去办。命令里再核一次，对不上就不认。"""
    from . import workbench as w

    kind, plan = ask.get("sheet"), app_connect.asked_plan(ask)
    if kind == OPENING:
        return _sign_opening(desk, folder, ask)
    if kind in (DEAL, QUOTE):
        _keys_ready(_need(folder), plan)
    if kind == QUOTE:
        return desk._start(ask["book"], "确认报价", [str(_need(folder)), "--码", w._token(ask), *w._quote_argv(ask), *w._at_once(ask)], plan=plan)
    if kind != DEAL:
        raise _refused("没有指明是哪一张报价。", HTTPStatus.BAD_REQUEST)
    if (stop := ask.get("stop")) not in (cm.TO_NAMES, cm.TO_BOOK):
        raise _refused("没有指明办到定名，还是办到成书。", HTTPStatus.BAD_REQUEST)
    return desk._start(ask["book"], "确认开工", [str(_need(folder)), "--码", w._token(ask), *_deal_argv(ask, stop), *w._at_once(ask)], plan=plan)


def stop_here(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """就到这里：停办，已有的都留着，不发任何请求。以后点继续，会重新出一张单子给他看，先前看过的码都不认。"""
    with book_app._writing(_need(folder)) as store:
        meta = store.get_book_meta()
        if meta["run_state"] != "stopped" or book_app.starting(_need(folder), plans.stopped_times(store)):  # 停着、可又有命令起了步的，也要补记
            dispatcher = BookDispatcher(store, ConnectorRegistry())
            try:
                dispatcher.stop_book((meta["stop_reason"] if meta["run_state"] == "stopped" else None) or "stop_here")
            finally:
                dispatcher.close()
    return {"stopped": True, "words": "已停在这里。原书、照录、试译和费用记录都保留，以后可以继续。"}


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"opening_deal": look_opening, "trial": look_trial, "deal": look_deal, "deals": look_deals}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"sign": sign, "try_translate": try_translate, "stop_here": stop_here}
