"""账的命令和工作台动作：四样占用、逐件明细、没有回音的那几件逐笔决定。账在 dispatch、tokens，这里只取来说给读者听。"""

from __future__ import annotations

import argparse
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from http import HTTPStatus
from pathlib import Path
from typing import Any

from . import book_app, commission, connections, money_guard, pricing, r_state, tokens, unanswered
from . import plan as plans
from .config import DEFAULT_CONFIG, FoundationConfig
from .connector import ConnectorRegistry
from .dispatch import BookDispatcher, reissue_asked, uncertain_items

USAGE: dict[str, str] = {
    "账": "账 <书文件夹> [--逐件]",
    "没回音": "没回音 <书文件夹>；列出发出去以后没有回音的每一件，和各自定下来的命令",
    "补发": "补发 <书文件夹> --件 <发送号> --码 <码>；同意再付一次，只补发这一件，只这一次",
    "不补发": "不补发 <书文件夹> --件 <发送号> --码 <码>；只管这一件，先前占着的照最高的记着",
    "金额保护": "金额保护 <书文件夹> [--金额 <累计最多花多少，或者 不用>] [--码 <码>]；照你填的费率控制发送，不带码是先看单子，不发东西",
}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    """这一块自己的命令要哪些参数。"""
    parser.add_argument("folder", type=book_app._folder)
    if action == "账":
        parser.add_argument("--逐件", dest="each", action="store_true")
    if action == "金额保护":
        parser.add_argument("--金额", dest="money", type=money_guard.typed)
        parser.add_argument("--码", dest="token")
    if action in ("补发", "不补发"):
        parser.add_argument("--件", dest="attempt", required=True)
        parser.add_argument("--码", dest="token", required=True)


# --- 看 ---


def account(store: Any, *, each: bool = True) -> dict[str, Any]:
    """这本书的账。四样互不重叠，加起来就是已计占用；还没发的预计另列，不在里面。数都是账面整数，单位照这本书原来的。

    each 为假只要总数：工作台每秒看一眼，逐件的打开明细才取。
    """
    money, sums, rows = pricing.money(store), tokens.sums(store), tokens.listed(store) if each else []
    # 出过网页、也没有单子开着的，不再说“还要多少”：单子上的预计总有富余，剩下的不会再用
    done = r_state.published(store) and store.conn.execute(
        "SELECT 1 FROM work_orders WHERE status NOT IN ('completed', 'failed', 'voided') LIMIT 1").fetchone() is None
    expect = None if done else plans.expect_more(store)
    c = commission.current(store)
    largest = None if c is None else (c["basis"].get("预计") or {}).get("单件最大")
    suggest = None if expect is None or largest is None else tokens.suggest_cap(sums["committed"], expect, largest)
    said, usd = money.rough, tokens.dollars(rows) if each and money is pricing.TOKEN else None
    words = [
        f"累计上限 {said(sums['cap'])}，已计占用 {said(sums['committed'])}，还能占用 {said(sums['left'])}",
        f"已用 {said(sums['used'])}，按上界暂记 {said(sums['estimated'])}，在途 {said(sums['in_flight'])}，结果不明 {said(sums['uncertain'])}",
        *([f"还没发的，预计再用 {said(expect)}；预计不等于占额，不算在已计占用里"] if expect is not None else []),
        *([f"{usd['words']}。照每件发出时填的费率算，只供参考，实际扣费看供应商"] if usd is not None else []),
    ]
    halted = store.get_book_meta()["run_state"] != "running"
    ahead = unanswered.upcoming(store) if money is pricing.TOKEN and (each or halted) else None
    guard = money_guard.current(store)
    dear, one = _money(store, expect, done) if money is pricing.TOKEN else None, _next(store, ahead, guard)
    if usd is not None and dear and dear["odd"]:
        words.append(f"上面这个数里有 {dear['odd']} 件的计费方式和标准的不一样，照标准价折的，说不准；费用那一栏按能证明的最高数记")
    return {"unit": money.unit, "per": money.per, **sums, "expect_unsent": expect, "suggest_cap": suggest, "items": rows,
            "usd": usd["words"] if usd is not None and usd["known"] else None, "words": words,
            "money": dear, "next": one, "stop": _stop(store, sums, one, guard, expect), "guard": _signed(store), "tariffs": _tariffs(store) if money is pricing.TOKEN else []}


def _signed(store: Any) -> dict[str, Any] | None:
    """签着的金额保护：开没开、多少、什么币。从来没签过是空，解除了的写明没开。"""
    record = money_guard.signed(store)[1]
    return record and {"on": record["on"], "cap": money_guard.text(record["cap_nano"]) if record["on"] else None, "currency": record["currency"]}


def _money(store: Any, expect: int | None, done: bool) -> dict[str, Any]:
    """花了多少钱：发出时记着价的照当时的，没记价的照现在所填的临时补算，另列，不改原记录。几种币各说各的。"""
    items = [i for i in money_guard.remembered(store) if not i.released]
    sums: dict[str, dict[str, int]] = {}
    unpriced = lost = odd = 0
    for item in items:
        kind, rates = _priced_by(item)
        if rates is None:
            unpriced, lost = unpriced + (item.tokens is not None), lost + (item.tokens is None)
            continue
        row = sums.setdefault(money_guard.currency_of(rates), {"recorded": 0, "backfilled": 0, "held": 0})
        odd += bool(item.odd)
        row[kind] += item.exact(rates) if item.tokens is not None else item.lock["hold_nano"] if item.lock else money_guard.at_most(rates, item.held)
    (ahead, unsaid), no_split = _expect_money(store, expect, done), sum(i.tokens is None for i in items)
    # 往下要用的币，没花过也摆出来；一件都没发过的，不用知道价也是零
    for sign in ahead or (() if items else ("USD",)):
        sums.setdefault(sign, {"recorded": 0, "backfilled": 0, "held": 0})
    out, told, short = {}, [], unpriced + lost
    for sign, row in sums.items():
        spent, more = sum(row.values()), (ahead or {}).get(sign)
        out[sign] = {**{k: money_guard.text(n) for k, n in row.items()}, "unknown_items": short, "expect": more and [money_guard.text(n) for n in more],
                     "total": more and [money_guard.text(spent + n) for n in more], "total_partial": bool(more and short)}
        told.append(f"照发出时记的价 {money_guard.text(row['recorded'])} {sign}" + "".join(
            f"，{what} {money_guard.text(row[k])}" for k, what in (("backfilled", "没记价的照现在所填的价补算约"), ("held", "在途、没回音和估记的按最高占着")) if row[k]))
    gaps = [*([f"{unpriced} 件没有价，不知道花了多少，没有算进去"] if unpriced else []), *([f"{lost} 件没有分项用量也没有价"] if lost else []),
            *([f"有 {odd} 件的计费方式和标准的不一样，按能证明的最高数记着，说不准"] if odd else [])]
    partial = f"不含没定价的 {short} 件，实际会更多" if short and ahead else ""
    gaps += [f"预计累计{partial}"] if partial else []
    words = "；".join([*told, *gaps]) + "。补算的不是账单实扣，也没有改原来的记录；实际扣费看供应商"
    # 两样各数各的：没有回件的，和有回件却没有可信分项、按最高暂记的
    lost_items, guessed = store.conn.execute("SELECT COALESCE(SUM(accounting_state = 'uncertain_charged'), 0), COALESCE(SUM(accounting_state = 'settled' AND cost_estimated = 1), 0) FROM send_attempts").fetchone()
    return {"known": not short and not odd, "uncertain_items": int(lost_items), "estimated_items": int(guessed), "currencies": out, "unpriced": short, "no_split": no_split, "odd": odd, "partial_words": partial, "expect_why": unsaid, "words": words}


def _priced_by(item: money_guard.Item) -> tuple[str, dict[str, Any] | None]:
    """这一件归哪一栏、照哪份价算：过闸时锁定的，收件时记下的，现在所填的；都没有是空。"""
    if item.lock:
        return "recorded" if item.tokens is not None else "held", item.lock["rates"]
    now = connections.rates(item.model)
    if item.tokens is None:
        return "held", next((r for r in (item.own, now) if r and money_guard.at_most(r, 0) is not None), None)
    if item.own and not item.lacks(item.own):
        return "recorded", item.own
    return "backfilled", now if now and not item.lacks(now) else None


def _expect_money(store: Any, expect: int | None, done: bool) -> tuple[dict[str, list[int]] | None, str]:
    """往下大约还要多少钱，低高两头：照点过头的那张单子的预计，减去办掉的那一截。办完了是零；说不出的是空，和为什么。

    每道工序照现在的派单认型号：点头以后换过服务的，预计的件还是那些，价要照新的那一家。
    """
    if (est := _ahead_by_model(store)) is None or any("低输入" not in r for r in est["分项"]) or (expect is None and not done):
        return None, "没有单子可照，说不出往下还要多少"
    found = tokens.priced(est, connections.rates)
    if not found["complete"]:
        return None, "、".join(f"没填 {x['model']} 的{'和'.join(x['what'])}" for x in found["lacking"]) + "，算不出往下要多少钱"
    left = Decimal(0 if done else expect) / est["预计"]
    return {sign: [int(Decimal(x) * left * money_guard.NANO) for x in both] for sign, both in found["totals"].items()}, ""


def _ahead_by_model(store: Any) -> dict[str, Any] | None:
    """往下照的那份预计，每道工序换成现在派单里的型号；换过更强型号的照换成的。"""
    standing, plan = plans.standing_estimate(store), plans.current(store)
    if standing is None or not (est := standing[0]).get("预计"):
        return None
    second = (commission.current(store)["basis"].get(commission.SERVICE) or plan)["second"]
    return {**est, "分项": [{**r, "型号引用": plan["second"] if second and r["型号引用"] == second and plan["second"] else plans.model_for(plan, r["工序"])} for r in est["分项"]]}


def _enough_money(store: Any, guard: dict[str, Any], expect: int | None, least: str) -> str | None:
    """金额保护改到多少才够把这一段办完：和单子上建议金额一个算法，只算还没办的那一截；说不出的是空。"""
    if expect is None or (est := _ahead_by_model(store)) is None:
        return None
    rest = {"单件最大": est["单件最大"], "分项": [{**r, **{k: -(-r[k] * expect // est["预计"]) for k in ("预计输入", "预计输出")}} for r in est["分项"]]}
    ask = {"on": True, "cap": money_guard.text(guard["cap_nano"])}
    made = money_guard.propose(store, plans.current(store), ask, largest={"total": est["单件最大"]}, est=rest)["view"]["suggest"]
    return made and money_guard.text(max(money_guard.nano_of(made), money_guard.nano_of(least)))


def _tariffs(store: Any) -> list[dict[str, Any]]:
    """这本书用到的每个型号：价是多少、什么单位、什么币、适用什么条件、哪天从哪里抄的、还缺哪几档。"""
    out = []
    for ref, fact in ((plans.current(store) or {}).get("services") or {}).items():
        own = connections.rates(ref) or {}
        out.append({"model": ref, "label": fact["label"], "host": fact["host"], "unit": "每百万 Token", "currency": money_guard.currency_of(own) if own else None,
                    "prices": {k: own.get(k) for k in connections.RATE_KEYS}, "names": dict(money_guard.PRICE_WORDS), **{k: own.get(k) for k in ("conditions", "checked", "source")},
                    "missing": money_guard.lacking(own)})
    return out


def _next(store: Any, ahead: dict[str, Any] | None, guard: dict[str, Any] | None) -> dict[str, Any] | None:
    """下一件最多要占多少；没开保护的照现在所填的价说个最坏数，价不全的钱是空。"""
    if ahead is None:
        return None
    rates = (guard or {"rates": {}})["rates"].get(ahead["model"]) or connections.rates(ahead["model"])
    money = money_guard.worst(rates, ahead["input"], ahead["output"]) if money_guard.full(rates) else None
    return {"tokens": ahead["total"], "input": ahead["input"], "output": ahead["output"], "label": ahead["label"], "model": ahead["model"],
            "money": money_guard.text(money), "currency": money_guard.currency_of(rates) if money is not None else None}


_BY_EVENT = {"gate_blocked_capacity": "capacity", "gate_blocked_uncertain": "unanswered", "gate_blocked_place": "commission", "connector_unavailable_stopped": "connection"}
_BY_REASON = {"budget_exhausted": "token", "money_exhausted": "money", "consecutive_failures": "failures", "not_accepted_timeout": "connection", "uncertain_answered": "unanswered",
              "user_stop": "reader", "user_pause": "reader", "stop_here": "reader"}


def _stop_kind(store: Any, reason: str) -> str:
    if reason.startswith(book_app._STOP_AFTER):
        return "reader"
    if reason.startswith(money_guard.BLOCKED):
        return "money"
    if reason.startswith(commission.BLOCKED):
        return "commission"
    if reason.startswith(book_app._UNAVAILABLE):
        row = store.conn.execute(f"SELECT event_type FROM order_events WHERE event_type IN ({','.join('?' * len(_BY_EVENT))}) ORDER BY event_id DESC LIMIT 1", tuple(_BY_EVENT)).fetchone()
        return _BY_EVENT[row[0]] if row else "connection"
    return _BY_REASON.get(reason, "reader" if reason else "")


def _stop(store: Any, sums: dict[str, int], one: dict[str, Any] | None, guard: dict[str, Any] | None, expect: int | None) -> dict[str, Any]:
    """为什么停着、办到哪里、下一件还差多少、光点继续行不行、还要做什么。没停的 kind 是空的。"""
    meta = store.get_book_meta()
    counts = store.conn.execute("SELECT process_name, COUNT(*) AS n FROM work_orders WHERE status = 'completed' GROUP BY process_name ORDER BY MIN(created_at)").fetchall()
    done = f"已经办好 {sum(r['n'] for r in counts)} 件：{'、'.join(f'{tokens._process_label(r['process_name'])} {r['n']}' for r in counts)}" if counts else "还没有办好的件"
    out = {"kind": "", "words": "", "done": done, "short_tokens": None, "short_money": None, "can_continue": True, "needs": [], "resign": False, "least_money": None, "enough_money": None,
           "kept": "已经办好的都留用，接着办不会重发，也不会重复付费" if counts else ""}
    if meta["run_state"] == "running":
        return out
    kind, reason = _stop_kind(store, meta["stop_reason"] or ""), meta["stop_reason"] or ""
    needs: list[str] = []
    if one and one["tokens"] > sums["left"]:
        out["short_tokens"] = one["tokens"] - sums["left"]
        needs.append(f"Token 上限至少加到 {sums['committed'] + one['tokens']:,}")
    if guard:
        made = money_guard.propose(store, plans.current(store), {"on": True, "cap": money_guard.text(guard["cap_nano"])})
        spent = made["spent_nano"]
        if made["why"] or made["record"]:
            if made["why"]:
                needs.extend(made["why"])
            elif any(not money_guard.same_price(guard["rates"].get(model), price) for model, price in made["record"]["rates"].items() if model in guard["rates"]):
                needs.append("当前价格和签金额保护时不同，请核对各档价格并重新签字，或者恢复原价")
            else:
                needs.append("当前型号或补算账目和签金额保护时不同，请重新核对")
            needs.append("重新看一遍金额保护，或者解除它")
        elif one and one["money"] and (short := spent + money_guard.nano_of(one["money"]) - guard["cap_nano"]) > 0:
            least = money_guard.cents(guard["cap_nano"] + short)
            enough = _enough_money(store, guard, expect, least)
            out.update(short_money=money_guard.text(short), least_money=least, enough_money=enough)
            needs.append(f"金额保护至少加到 {least} {guard['currency']}，只够发下一件" + (f"；要办完这一段，建议加到 {enough}" if enough else ""))
    needs += {"capacity": ["换一个装得下的型号，或者缩小范围；加上限没有用"], "unanswered": [] if reason == "uncertain_answered" else ["未收到有效响应的那几件，逐件决定"],
              "commission": ["照上面说的重新确认"], "connection": ["先把连接、钥匙或者余额弄好"]}.get(kind, [])
    return {**out, "kind": kind, "words": book_app._stop_words(reason), "can_continue": not needs or kind == "connection", "needs": needs,
            "resign": kind in ("token", "money", "commission", "capacity") or bool(out["short_tokens"] or out["short_money"])}


def _item_words(item: dict[str, Any], money: pricing.Money) -> str:
    """一件一行。"""
    parts = [time.strftime("%m-%d %H:%M", time.localtime(item["at"])), f"{item['label']}（{'、'.join(item['units'][:3])}{' 等' if len(item['units']) > 3 else ''}）",
             item["model"], item["why"], item["result"], money.words(item["charged"])]
    if item["input"] is not None:
        parts.append(f"输入 {item['input']}、缓存读 {item['cache_read']}、缓存写 {item['cache_write']}、输出 {item['output']}（里面思考 {item['reasoning']}）")
    elif item["held_because"]:
        parts.append(item["held_because"])
    parts += [f"迟到更正 {money.words(c['from'])} → {money.words(c['to'])}" for c in item["corrections"]]
    return "　".join(parts)


def say_account(app: Any, args: argparse.Namespace) -> int:
    with book_app.reading(args.folder) as store:
        made, money = account(store), pricing.money(store)
        asked = len(reissue_asked(store.conn))
    app.say("\n".join([*made["words"], *([f"有 {asked} 件没有回音，等你逐件定，请敲：\n{book_app._command('没回音', args.folder)}"] if asked else []),
                       *([_item_words(i, money) for i in made["items"]] if args.each else [])]))
    return book_app.OK


def say_unknown(app: Any, args: argparse.Namespace) -> int:
    with book_app.reading(args.folder) as store:
        found = uncertain_items(store, wait_seconds=app.config.uncertain_wait_seconds)
    if not found:
        app.say("没有说不清的件。")
        return book_app.OK
    for i in found:
        which = ("--件", i["attempt"], "--码", i["token"])
        app.say("\n".join([
            f"{i['label']}（{'、'.join(i['units'])}），交给 {i['model']}，发送号 {i['attempt']}", i["words"],
            *(["你已经同意再付一次了；书在办就会发；没在办的，先看这次会发哪几件：\n" + book_app._command("继续", args.folder, "--看")] if i["granted"] else []),
            *([f"同意再付一次、只补发这一件：\n{book_app._command('补发', args.folder, *which)}"] if i["can_reissue"] and not i["granted"] else []),
            *([f"不补发，记没办成：\n{book_app._command('不补发', args.folder, *which)}"] if i["can_decline"] else [])]))
    return book_app.OK


# --- 做 ---


@contextmanager
def _deciding(folder: Path, config: FoundationConfig) -> Iterator[BookDispatcher]:
    """只写读者的决定，不领活、不发。别的窗口正在办也能定，所以不拿书锁（和“停止”一样）。"""
    book_app._need_book(folder)
    store = book_app._open(folder, holding_lock=False)
    try:
        dispatcher = BookDispatcher(store, ConnectorRegistry(), config=config)
        try:
            yield dispatcher
        finally:
            dispatcher.close()
    finally:
        store.close(do_checkpoint=False)


def _decide(folder: Path, again: bool, attempt: str, token: str, config: FoundationConfig = DEFAULT_CONFIG) -> tuple[dict[str, Any], dict[str, Any]]:
    """定这一件；交回（这一件，这本书现在停没停）。"""
    with _deciding(folder, config) as dispatcher:
        item = (dispatcher.grant_reissue if again else dispatcher.decline_reissue)(attempt, token)
        return item, book_app.run_facts(dispatcher.store)


def decide(app: Any, args: argparse.Namespace) -> int:
    """`补发`、`不补发`：读者对着一个发送号定。这里不发，发是“继续”的事。"""
    again = args.action == "补发"
    try:
        item, run = _decide(args.folder, again, args.attempt, args.token, app.config)
    except commission.StaleConfirmation as exc:
        raise book_app.Halt(book_app.UNCONFIRMED, f"{exc}：\n{book_app._command('没回音', args.folder)}") from exc
    except ValueError as exc:
        raise book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。") from exc
    said = f"记下了：只补发“{item['label']}”这一件，只这一次。" if again else f"“{item['label']}”这一件不补发，记没办成；先前占着的照最高的记着。"
    go = f"现在没有发。先看这次一共会发哪几件，请敲：\n{book_app._command('继续', args.folder, '--看')}" if again else f"接着办请敲：\n{book_app._command('继续', args.folder)}"
    app.say(said + ("正在办的那个窗口会接着办。" if run["working"] and run["run_state"] == "running" else go))
    return book_app.OK


def guard(app: Any, args: argparse.Namespace) -> int:
    """`金额保护`：看，或者照码启用、改金额、解除。只记读者的决定，不发。"""
    if args.token is None:
        with book_app.reading(args.folder) as store:
            made = _guard_view(store, args.money)
        said = [made["words"], *(f"现在不能开：{x}" for x in made["why_not"])]
        if made["token"]:
            said += ["照这样改，请敲：", book_app._command("金额保护", args.folder, "--金额", "不用" if not args.money["on"] else args.money["cap"], "--码", made["token"])]
        app.say("\n".join(said))
        return book_app.OK
    with book_app._writing(args.folder) as store:
        try:
            fresh = money_guard.accept(store, args.token, args.money)
        except commission.StaleConfirmation as exc:
            raise book_app.Halt(book_app.UNCONFIRMED, f"{exc}：\n{book_app._command('金额保护', args.folder)}") from exc
        except ValueError as exc:
            raise book_app.Halt(book_app.REFUSED, f"{exc}。什么都没有动。") from exc
        app.say(("记下了。" if fresh else "这一张早就点过头，没有再改。") + _guard_view(store, None)["words"])
    return book_app.OK


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"账": say_account, "没回音": say_unknown, "补发": decide, "不补发": decide, "金额保护": guard}


# --- 工作台 ---


def _guard_view(store: Any, ask: dict[str, Any] | None) -> dict[str, Any]:
    made = money_guard.offer(store, ask, largest=unanswered.upcoming(store))
    return {**made["view"], "token": made["token"]}


def look_guard(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """这本书的金额保护现在怎样；带 money 的是要改成那样，交回码。"""
    with book_app.reading(_of_a_book(folder)) as store:
        return _guarded(lambda: _guard_view(store, money_guard.asked(ask.get("money"))))


def set_guard(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """照码启用、改金额、解除。书正在办的不让改，先停。只记决定，不发。"""
    from .workbench import Refused, _token

    token, want = _token(ask), {"on": ask.get("on"), "cap": ask.get("cap")}
    with book_app._writing(_of_a_book(folder)) as store:
        def work() -> dict[str, Any]:
            try:
                changed = money_guard.accept(store, token, money_guard.asked(want))
            except commission.StaleConfirmation as exc:
                raise Refused(f"{exc}。", HTTPStatus.CONFLICT) from exc
            return {"changed": changed, "money": _guard_view(store, None)}

        return _guarded(work)


def _guarded(work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    from .workbench import Refused

    try:
        return work()
    except ValueError as exc:
        raise Refused(f"{exc}。", HTTPStatus.BAD_REQUEST) from exc


def _of_a_book(folder: Any) -> Path:
    from .workbench import Refused

    if folder is None:
        raise Refused("要先说是哪一本书。")
    return folder


def look_account(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(_of_a_book(folder)) as store:
        return account(store)


def look_unknown(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(_of_a_book(folder)) as store:
        money = pricing.money(store)
        items = uncertain_items(store)
        return {"unit": money.unit, "per": money.per, "items": items, "prompts": [i["attempt"] for i in items if i["prompt"]],
                "kept": [i["attempt"] for i in items if i["choice"] == "kept"], "closed": unanswered.closed(store)}


def _going(store: Any, cap: int | None = None) -> dict[str, Any]:
    """点继续会发哪几件；名额照这本书真开工时的那个数。cap 是打算一起提到的上限。"""
    most = max(commission.at_once(store) or 0, DEFAULT_CONFIG.max_in_flight_orders)
    return unanswered.go_on_list(store, most_out=most, cap=cap)


def look_going(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """继续以前看的清单：普通的、准许过的补发各几件、逐件是哪一件、最多另占多少。只看，不发，也不用掉准许。

    带 cap 的（和“继续”那里一样写法）照提了上限以后列；继续时 cap、list 两样要一起交回来。"""
    from .workbench import Refused, _text

    with book_app.reading(_of_a_book(folder)) as store:
        money = pricing.money(store)
        try:
            cap = money.micros(_text(ask, "cap") or None)
        except (ValueError, ArithmeticError) as exc:
            raise Refused("上限写得不对。") from exc
        if cap is not None and cap <= store.get_book_meta()["budget_limit_micros"]:
            raise Refused("新的上限要比现在的多。")
        return {"unit": money.unit, "per": money.per, "working": book_app.run_facts(store)["working"], **_going(store, cap)}


def _do(desk: Any, folder: Any, ask: dict[str, Any], again: bool) -> dict[str, Any]:
    from .workbench import Refused, _token

    attempt = ask.get("attempt")
    if not isinstance(attempt, str) or not attempt:
        raise Refused("要先说是哪一次发送。")
    try:
        item, run = _decide(_of_a_book(folder), again, attempt, _token(ask))
    except (ValueError, commission.StaleConfirmation, sqlite3.Error) as exc:
        raise Refused(book_app._plain(exc), HTTPStatus.CONFLICT) from exc
    said, others = {"attempt": attempt, "item": item, "going": None}, None  # 决定已经记下：清单取不出来，也不能说成没记上
    try:
        with book_app.reading(folder) as store:
            going = _going(store)
        said["going"] = {k: going[k] for k in ("counts", "hold", "later", "blocked", "words")}
        others = sum(going["counts"].values()) - any(x["attempt"] == attempt for x in going["reissue"])
    except (OSError, ValueError, sqlite3.Error, book_app.Halt):
        pass
    if not again:
        return {**said, "started": False, "words": "记下了，正在办的那个窗口会接着办。" if run["working"] else "这一件不补发，记没办成。要接着办别的，点“查看继续清单”。"}
    beside = "；同时会发的还有哪几件，现在取不出来，请看清单" if others is None else f"；原来就在等着的另外 {others} 件也会接着发" if others else ""
    halt = f"。不过办到半路会停下：{said['going']['blocked']}" if said["going"] and said["going"]["blocked"] else ""
    # 准许只记准许：哪怕书没有停，也不替他把整本开起来。书正在办的，那个窗口自己会领走这一件，话里要说在前头
    if run["run_state"] == "running" and (run["working"] or _sending(desk, ask.get("book"))):
        return {**said, "started": False, "sends": "now", "words": "记下了。书正在办，那个窗口会随即补发这一件，只补发这一次。"}
    return {**said, "started": False, "sends": "on_go_on", "words": "记下了，现在没有发。点“查看继续清单”，看过再确认，才发这一件" + beside + halt + "。"}


def _sending(desk: Any, name: Any) -> bool:
    """工作台刚起、书锁还没拿到手的命令也算在办；停止和出网页不发件。"""
    return any(j.running and j.action not in ("停止", "网页") for j in desk.jobs.get(name, []))


def keep_waiting(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """“先留着”：记下读者这样说过，不再为这一件提醒。不发，占着的照占；对不上这本书、这一件现在样子的，什么也不记。"""
    from .workbench import Refused, _token

    attempt = ask.get("attempt")
    if not isinstance(attempt, str) or not attempt:
        raise Refused("要先说是哪一次发送。")
    token = _token(ask)
    try:
        with _deciding(_of_a_book(folder), DEFAULT_CONFIG) as dispatcher:
            item = dispatcher.keep_waiting(attempt, token)
    except (ValueError, commission.StaleConfirmation, sqlite3.Error) as exc:
        raise Refused(book_app._plain(exc), HTTPStatus.CONFLICT) from exc
    return {"attempt": attempt, "item": item, "words": "先留着：不会自动再发，占着的照占；回件要是来了，照实更正。以后还可以再来定。"}


def look_attempt(desk: Any, folder: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """某一次发送的账、传输经过和可以拷走的那一行。只看。"""
    from .workbench import Refused

    attempt = ask.get("attempt")
    if not isinstance(attempt, str) or not attempt:
        raise Refused("要先说是哪一次发送。")
    with book_app.reading(_of_a_book(folder)) as store:
        try:
            return {"attempt": attempt, "unit": pricing.money(store).unit, **unanswered.told(store, attempt)}
        except ValueError as exc:
            raise Refused(f"{exc}。", HTTPStatus.NOT_FOUND) from exc


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"account": look_account, "unknown": look_unknown, "go_on_list": look_going, "attempt": look_attempt, "money_guard": look_guard}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "reissue": lambda desk, folder, ask: _do(desk, folder, ask, True), "decline_reissue": lambda desk, folder, ask: _do(desk, folder, ask, False),
    "keep_waiting": keep_waiting, "set_money_guard": set_guard}
