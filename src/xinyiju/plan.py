"""派单：一本书的各道工序各交给哪条连接的哪个型号，和这些服务的说明。

型号写成引用“连接号/型号名”。读者没有逐工序另选的，都用默认那一个。定下来的派单连同用到的服务说明一起写进委托，
办书只认书里这一份；电脑上的连接表后来改了、删了，不影响在办的书，要换就出一张新单子让读者确认。
只有连接名是 api 的书有派单；样书没有，这里一律交回空。
"""

from __future__ import annotations

from typing import Any

from . import commission as cm
from . import batches, cache_policy, connections, decisions
from .registry import FOUNDATION_PROCESS_NAMES, PROCESS_MODEL_SLOTS, PROCESS_REGISTRY, READING_REVIEW_SECOND_MODEL_KEY, SAME_MODEL_AS

SERVICE = cm.SERVICE
# 要把原页图发出去的几道；别的只发文字
SEES_PAGES = ("scout", "seam_observe", "transcribe", "proofread", "reading_review", "fix_review")


def processes() -> list[dict[str, Any]]:
    """能逐一另选型号的工序，照登记的先后。"""
    names = [n for n in PROCESS_MODEL_SLOTS if n != READING_REVIEW_SECOND_MODEL_KEY and n not in FOUNDATION_PROCESS_NAMES]
    return [{"name": n, "label": PROCESS_REGISTRY.get(n).display_name, "images": n in SEES_PAGES} for n in names]


def current(store: Any) -> dict[str, Any] | None:
    c = cm.current(store)
    return None if c is None else c["choices"].get(SERVICE)


def services(store: Any) -> dict[str, dict[str, Any]]:
    """历次委托里出现过的服务说明，后来的盖前面的。换过型号以后，先前发出的那几件仍照它解释。"""
    found: dict[str, dict[str, Any]] = {}
    for rec in store.list_artifact_versions(cm.d.BOOK_ID, artifact_kind="commission"):
        found.update((rec.content["choices"].get(SERVICE) or {}).get("services", {}))
    return found


def model_for(plan: dict[str, Any], process: str) -> str:
    return plan["processes"].get(SAME_MODEL_AS.get(process, process)) or plan["default"]


def make(given: dict[str, Any] | None, store: Any = None) -> dict[str, Any]:
    """照读者选的拼一份派单，配上此刻的服务说明；不给就照书里现在这一份重新配。拼不成的说为什么。"""
    was = current(store) if store is not None else None
    given = given or was
    if not given or not given.get("default"):
        raise ValueError("还没有选用哪条连接的哪个型号")
    known = {p["name"]: p for p in processes()}
    chosen = {k: v for k, v in (given.get("processes") or {}).items() if v and v != given["default"]}
    if unknown := sorted(set(chosen) - set(known)):
        raise ValueError(f"没有“{'、'.join(unknown)}”这道工序")
    second = given.get("second") or ""
    old = services(store) if store is not None else {}
    facts = {}
    for ref in dict.fromkeys([given["default"], *chosen.values(), *([second] if second else [])]):
        fact = connections.snapshot(ref) or old.get(ref)  # 连接表里现在的说明为准，连价一起配成一份；连接已经删了的，用书里存着的
        if fact is None:
            raise ValueError(f"没有“{ref}”这个型号，请先在“模型服务”里添上")
        facts[ref] = fact
    made = {"default": given["default"], "processes": {k: chosen[k] for k in sorted(chosen)}, "second": second, "services": facts}
    blind = [known[p]["label"] for p in SEES_PAGES if facts[model_for(made, p)]["sees_images"] is False]
    if blind:
        raise ValueError(f"{'、'.join(blind)}要看原页图，选的型号不能看图，请给它们另选一个")
    if second and facts[second]["sees_images"] is False:
        raise ValueError(f"更强型号“{second}”不能看图，复看用不了")
    if second and second == model_for(made, "reading_review"):
        raise ValueError(f"更强型号和平时复看用的 {second} 一样，等于没选；要选就选另一个，不换就空着")
    return {**made, **cache_policy.choose(given, was, facts), **batches.choose(given, was, lambda process: model_for(made, process), facts)}


def sends_to(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """书里的页图和文字会发到哪几处，各是哪些型号。"""
    out: dict[tuple[str, str], list[str]] = {}
    for fact in plan["services"].values():
        out.setdefault((fact["label"], fact["host"]), []).append(fact["model"])
    return [{"label": label, "host": host, "models": sorted(set(models))} for (label, host), models in out.items()]


def words(plan: dict[str, Any]) -> list[str]:
    """命令行的单子上怎么说。"""
    labels = {p["name"]: p["label"] for p in processes()}
    said = [f"各道工序默认交给 {plan['default']}" + "".join(f"；{labels[k]}用 {v}" for k, v in plan["processes"].items())
            + (f"；复看仍拿不准时换 {plan['second']} 再看一次" if plan["second"] else "")]
    return said + [f"原书的页图和文字会发到 {s['host']}（{s['label']}）" for s in sends_to(plan)]


def standing_estimate(store: Any) -> tuple[dict[str, Any], int] | None:
    """往下的预计现在照哪一份：（那份估计，估的时候已经花掉和占着的）。平常是点过头的那张单子；
    等着签正式报价的，照眼下这张报价，免得同一屏上旧估数和报价各说各的。报价以后底本、译名、委托又变过的说不出。"""
    from . import front_desk, quote

    c = cm.current(store)
    if c is None or SERVICE not in c["choices"]:
        return None
    if front_desk.step(store) == front_desk.WAIT_QUOTE:
        last = quote.records(store)[-1:]
        sheet = last[0]["sheet"] if last else None
        same = sheet and {"委托": cm.adopted_version(store, "commission"), **cm.translation_basis(store)}.items() <= sheet["basis"].items()
        return (sheet["estimate"], sheet["spent"]) if same else None
    est = c["basis"].get("预计")
    return None if est is None else (est, c["basis"]["已花"])


def expect_more(store: Any) -> int | None:
    """这一阶段大约还要用多少：standing_estimate 那一份预计，减去那以后已经办掉的。没有单子可照、说不出还要多少的交回空。

    在途、没有回音的占着最高的数，那不是会用掉的数，照单子上平均一件的预计减；不然一件没有回音就把“还要多少”减成零。
    """
    from . import tokens

    if (standing := standing_estimate(store)) is None:
        return None
    est, spent = standing
    now, pieces = tokens.sums(store), sum(est.get("件数", {}).values())
    held = store.conn.execute("SELECT COUNT(*) FROM send_attempts WHERE accounting_state IN ('reserved', 'uncertain_charged')").fetchone()[0]
    gone = max(0, now["used"] + now["estimated"] - spent) + (held * est["预计"] // pieces if pieces else 0)
    return est["预计"] - gone if est["预计"] > gone else None


# --- 半路换服务、换型号 ---


def stopped_times(store: Any) -> int:
    return cm.stops(store).get("停过", 0)


def _still_agreed(store: Any, made: dict[str, Any], resign: bool) -> list[dict[str, Any]]:
    """读者准许过、照 made 换了以后仍然算数的补发。换了型号、资料或者保护的，准许随着作废，不会自己发，不在里面。"""
    from . import unanswered

    if resign or not unanswered.agreed(store.conn):
        return []
    was, now = services(store), current(store) or {}
    out = []
    for i in unanswered.items(store):
        again = i["process"] == "reading_review" and now.get("second") and i["model"] == now["second"]  # 换更强型号再看的那几件跟着更强型号走
        to = (made["second"] if again else "") or model_for(made, i["process"])
        if i["granted"] and to == i["model"] and made["services"][to].get("digest") == was.get(to, {}).get("digest"):
            out.append(i)
    return out


def change_offer(store: Any, *, plan: dict[str, Any] | None = None, cap_micros: int | None = None, money: Any = None) -> dict[str, Any]:
    """停着的书换派单要看的那一张：准办到哪一步、哪几页都不变，只换谁来办；上限可以一起加。

    等着看开工单、报价的，在那两张单子上换，不用这一张。预计是现在这一阶段从头办一遍的数，办过的不会重办。
    """
    from . import api_connector, front_desk, money_guard, pricing, quote, scenes, tokens

    c = cm.current(store)
    if c is None or not pricing.by_token(store):
        raise ValueError("这本书不是按 Token 办的，换不了服务")
    if out := batches.outside(store):
        raise ValueError(f"还有 {len(out)} 批交在对方那里没有取回，取回以前不能换服务、换型号。先点继续等它办完，或者停着的时候取回、取消")
    if front_desk.step(store) in (front_desk.HOLD, front_desk.WAIT_START, front_desk.WAIT_QUOTE):
        raise ValueError("现在有单子等着你看，要换请在那张单子上换")
    made, spent, now = make(plan, store), cm.committed_micros(store), store.get_book_meta()["budget_limit_micros"]
    cap = cap_micros or max(now, spent)
    if cap < now:
        raise ValueError("上限只能往上加")
    options = c["choices"]
    pages, trial = max(1, len(c["pages"])), options.get("试读几页", 1)
    book = (front_desk.book_size(store, made, pages, trial) if store.get_adopted_artifact("book", artifact_kind="page_manifest")
            else scenes.Book(pages, trial=trial, image=scenes.images_of(made)))
    chosen = options.get(cm.THROUGH, {}).get("选项", options)
    notes, guide = chosen.get(quote.NOTES, False), chosen.get(quote.GUIDE, False)

    def counts(scene: scenes.Scene) -> dict[str, int]:
        if c["stage"] == cm.EARLY:
            return scenes.early_counts(book.trial, book.pages, scene)
        jobs = scenes.reading_counts(book, scene) if c["stage"] in (cm.READING, cm.REREADING) else {}
        if c["stage"] == cm.TRANSLATING or options.get(cm.THROUGH):
            jobs.update(scenes.making_counts(book, scene, notes, guide))
        return jobs

    estimate = scenes.estimate(made, book, counts, notes=notes, guide=guide, largest_bound=api_connector.largest_bound, by_batch=c["stage"] in (cm.READING, cm.TRANSLATING))
    estimate["words"].append("按这一阶段从头办理估算，已经办好的不重办。换服务后须重新确认下一阶段。")
    guard = money_guard.propose(store, made, money, largest={"total": estimate["单件最大"]}, est=estimate)
    if again := _still_agreed(store, made, guard["record"] is not None):  # 确认以后接着开工，补发排在最前头：先写明白
        estimate["words"].append(f"先前准许过的补发 {len(again)} 件会先发，最多另占 {pricing.money(store).words(sum(i['again'] for i in again))}："
                                 + "、".join(f"{i['label']}（{'、'.join(i['units'])}）" for i in again) + "。")
    basis = {"单子": "换服务", **decisions.identity(store), "委托": cm.adopted_version(store, "commission"),
             SERVICE: made, "已花": spent, "上限": cap, "计价": pricing.price_of(store), "价": pricing.rates_of(made),
             # 确认换服务会接着开工，所以看过单子以后又叫过停的，旧码不认
             "停过": stopped_times(store), "预计": estimate, **guard["basis"],
             **({"准许过的补发": [[i["attempt"], i["order"], i["again"]] for i in again]} if again else {})}
    return {"token": cm.token_of(basis), "basis": basis, "money": guard["view"], "why_not": guard["why"], "can_sign": not guard["why"], "plan": made, "was": current(store), "model": made["default"], "spent": spent,
            "estimate": estimate, "rates": basis["价"], "cap_micros": cap, "price": basis["计价"], "pages": c["pages"],
            "suggest_cap": (suggest := max(cap, tokens.needed_cap(spent, estimate) or 0)), "agreed": [i["attempt"] for i in again],
            "batch": batches.on_sheet(made, estimate, spent, cap, suggest, guard["view"])}


def accept_change(store: Any, token: str, **asked: Any) -> None:
    """照码换。没有交代的单子跟着换型号；发出去过的照原样记着，迟到的老回件只存档，盖不了新稿。"""
    from . import money_guard

    with cm.d.writing(store) as w:
        offer = change_offer(store, **asked)
        if offer["token"] != token:
            raise cm.StaleConfirmation("给的码对不上现在这张单子：派单、服务的说明、上限或者账变过。请看过新的一张再确认")
        c = cm.current(store)
        said, _ = decisions.record(w.conn, decisions.SIGN, "换服务", token, {"停点": c["choices"].get(cm.STOP_AT, ""), "上限": offer["cap_micros"]})
        decisions.use(w.conn, said, "换服务")
        cm.grant(w, {**c, "token": token if c["token"] else "", "model": offer["model"], "cap_micros": offer["cap_micros"],
                     "choices": {**c["choices"], SERVICE: offer["plan"]}}, money_guard.take(store, offer["plan"], asked.get("money"), token))


__all__ = ["accept_change", "change_offer", "SEES_PAGES", "SERVICE", "current", "make", "model_for", "processes", "sends_to", "services", "words"]
