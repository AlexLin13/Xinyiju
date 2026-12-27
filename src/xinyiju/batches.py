"""批处理：哪几件走批、什么时候交、怎样取回和入账。只认“一批请求”的四个动作（connector.BatchLink），不知道对面是哪一家。

一批的状态（batches 表的 state）：
- building：单子领了、占额占了，请求在写、在上传。建批的请求还没有送出去，进程没了、书停了都只是放掉占额，可以重来；
- submitting：提交记录已经落盘，建批的请求正要送、正在送。进程死在这里的当 unsure；
- submitted：对方给了编号。等取回，不占同时在外的名额，进程没了也不变成结果不明；
- unsure：送出去以后说不清对方收没收。不重交，先到对方那里照本地编号找，找到就是 submitted；
- lost：对方那里完整查过、过了等待时限还是没有。每件转成结果不明，占额照留，读者对整批定一次去留；以后找到了照收；
- fetched：结果全部入账。dropped：确证没有交出去，占额放了。

提交记录先落盘，再送建批的请求。查不到、问不到都不重交。结果次序不作数，只认编号；同一批取两次，不重复入账。
每一轮先即时办一件探路，合格了才交其余的；同一轮的各批接连交出去，不等前面的；对方排队的额度装不下的留着，前面的腾出来再交。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import commission, connections, d_phase, decisions, money_guard, pricing, unanswered  # unanswered 也要用本模块，两边都只在函数里用
from .connector import BATCH, BatchHalted, CannotSend

FIELD = "批处理"  # 派单里的那一项：走批处理的工序。没有这一项是读者还没选，空表是都即时
STEPS: dict[str, tuple[tuple[str, int], ...]] = {
    "接续": (("seam_observe", 1),), "照录": (("transcribe", 1),), "对校": (("proofread", 1), ("proofread", 2)),
    "翻译": (("translate", 1),), "校对": (("copyedit", 1),), "译文复看": (("translation_review", 1),),
    "写注": (("note_write", 1),), "导读": (("guide", 1), ("guide", 2)),
}
_NAME_OF = {step: name for name, steps in STEPS.items() for step in steps}
OUT = ("submitting", "submitted", "unsure")  # 交出去了，或者说不清交没交出去
_OUT = ", ".join(f"'{s}'" for s in OUT)
# 单子（表名叫 work_orders 的那一行）有一次发送在等取回：不占同时在外的名额
IS_OUT = "EXISTS (SELECT 1 FROM send_attempts b WHERE b.order_id = work_orders.order_id AND b.outcome = 'awaiting_batch')"
FEW = 2  # 还没交出去、只剩这么几件的直接即时办完，不为它们等一批
PUT_DOWN = "book_put_down"
BLOCKED = "batch:"  # 停下原因的开头，后面是说给读者听的话
AGAIN, NOW_INSTEAD, LEAVE = "再交一批", "即时办理", "暂不办"  # 整批没有结果的，读者选哪一样
KEEP, DECLINE, REISSUE = "先留着", "不再补发", "批准补发"  # 整批没有回音的
FOLDER = "batch_tmp"  # 书夹里放请求文件的地方，交完就删


# --- 选了哪几道 ---


def names() -> tuple[str, ...]:
    return tuple(STEPS)


def chosen(plan: dict[str, Any] | None) -> tuple[str, ...]:
    return tuple((plan or {}).get(FIELD) or ())


def models(plan: dict[str, Any] | None) -> set[str]:
    """这份派单里，哪几个型号要走批处理。"""
    from . import plan as plans

    return {plans.model_for(plan, process) for name in chosen(plan) for process, _ in STEPS[name][:1]} if plan else set()


def choose(given: dict[str, Any], was: dict[str, Any] | None, model_for: Any, services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """拼派单时定这一项，交回要并进派单的。没提的照书里现在那一份；书里也没有的不写，单子上写明还没有选。"""
    asked = given.get(FIELD, (was or {}).get(FIELD))
    if asked is None:
        return {}
    if not isinstance(asked, (list, tuple)) or (odd := sorted(set(map(str, asked)) - set(STEPS))):
        raise ValueError(f"批处理只能选这几道：{'、'.join(STEPS)}" + (f"；不包括“{'、'.join(odd)}”" if isinstance(asked, (list, tuple)) else ""))
    for name in asked:
        ref = model_for(STEPS[name][0][0])
        if words := lacking(services[ref]) or no_queue(services[ref]):
            raise ValueError(f"{name}不能走批处理：{words}")
    return {FIELD: [n for n in STEPS if n in asked]}


def lacking(fact: dict[str, Any]) -> str:
    """这份服务说明能不能走批处理；能的是空的。空着和写明没有，说法不同。"""
    from . import api_batch

    who, can = f"{fact.get('label') or ''}的 {fact.get('model') or ''}", (fact.get("batch") or {}).get("can")
    if can is not True:
        return f"{who} 没有批处理" if can is False else f"{who} 是否支持批处理，资料里没有写"
    return "" if fact.get("protocol") in api_batch.LINKS else f"{who} 的批处理，本程序没有适配"


def no_queue(fact: dict[str, Any]) -> str:
    """没有填排队额度的，选批处理的时候拦一下：不知道一次能交多少，就没法照额度分几次交。"""
    told = fact.get("batch") or {}
    if told.get("queue_tokens") is not None or told.get("queue_items") is not None:
        return ""
    return (f"{fact.get('label') or ''}的 {fact.get('model') or ''} 没有填排队额度，不知道一次能提交多少。请在“模型服务”里这个型号的批处理资料中，"
            "填“排队中的输入 Token 额度”或者“排队中的条数额度”，数字见服务商的限额页，随账号档位变")


def unchosen(plan: dict[str, Any] | None) -> list[str]:
    """开工单、正式报价上还没有点选办理方式的，不能点头。样书没有派单，不问。"""
    return [] if plan is None or FIELD in plan else ["还没有选办理方式：即时办理，还是批处理办理"]


def shown(plan: dict[str, Any]) -> dict[str, Any]:
    """派单给界面看的那几样：选了哪些型号，和办理方式；没选过办理方式的不写那一项。"""
    return {**{k: plan[k] for k in ("default", "processes", "second")}, **({FIELD: plan[FIELD]} if FIELD in plan else {})}


def picks(plan: dict[str, Any]) -> dict[str, Any]:
    """单子上选办理方式的那一格：现在选的是哪几道，没选过的是空；哪一道不能走批处理，为什么。"""
    from . import plan as plans

    steps = []
    for name, ((process, _), *_) in STEPS.items():
        fact = plan["services"][ref := plans.model_for(plan, process)]
        why = lacking(fact) or no_queue(fact)
        steps.append({"name": name, "model": ref, "can": not why, "why": why})
    return {"chosen": plan.get(FIELD), "steps": steps}


def on_sheet(plan: dict[str, Any], est: dict[str, Any], spent: int, cap: int, suggest: int, money: dict[str, Any]) -> dict[str, Any]:
    """开工单、报价、换服务三张单子上说办理方式的那一块。outlook 是选了批处理才有的：所需的上限、要等几次、留存几天，words 是照着念的话。"""
    from . import tokens

    made = {**picks(plan), "outlook": None}
    if not (rounds := waits(plan, est)):
        return made
    need, services = tokens.needed_cap(spent, est), [plan["services"][ref] for ref in sorted(models(plan))]
    keep = [{"label": f"{f['label']}的 {f['model']}", "days": f["batch"]["keep_days"]} for f in services]
    guard = {"need": money.get("batch_need"), "suggest": money["suggest"], "currency": money["currency"]} if money["on"] else None
    total = sum(r["waits"] for r in rounds)
    words = [f"同一轮的各项同时按最高用量预留，办完释放。累计上限至少要 {need:,} 才放得下最大的一轮，建议 {suggest:,}"]
    if cap < need:
        words.append(f"现在的上限是 {cap:,}，放不下最大的一轮，办到那一轮会停下")
    if guard:
        words.append(f"金额保护也要放得下最大的一轮：至少 {guard['need']} {guard['currency']}，建议 {guard['suggest']} {guard['currency']}" if guard["need"] and guard["suggest"]
                     else "放得下最大一轮的保护金额，现在算不出来")
    words += [f"按所填的排队额度，这一段预计等待 {total} 次，可能多一次或少一次：" + "，".join(f"{r['round']} {r['waits']} 次" for r in rounds)
              + "。同一型号有别的书或程序在排队时，等待更久",
              "个别没有办成的，自动按即时原价补发一次，不另询问",
              "提交以后可以取消；已经办完的照样收费，也照样取回",
              "书稿和结果会在服务商处留存：" + "，".join(f"{k['label']} 约 {k['days']} 天" if k["days"] else f"{k['label']} 天数未知" for k in keep)]
    return {**made, "outlook": {"need": need, "suggest": suggest, "rounds": rounds, "waits": total, "keep": keep, "money": guard, "words": words}}


# --- 这一轮里谁走批、谁先探路 ---


@dataclass
class Sorting:
    """一轮里等着派的单子怎样分。hold 是现在不许即时领走的，probes 是先即时办的探路件，wave 是可以整批交的，failed 是探路没办成的。"""

    hold: set[str] = field(default_factory=set)
    probes: set[str] = field(default_factory=set)
    wave: dict[str, list[sqlite3.Row]] = field(default_factory=dict)  # 型号 → 单子
    failed: list[str] = field(default_factory=list)
    undecided: set[str] = field(default_factory=set)  # 整批没有结果、等读者定的


def _rounds(store: Any) -> set[tuple[int, str, int]]:
    """七轮：（轮号，工序，第几步）。试读、重读、复看、重译、补查和附项别的几步不在里面，一律即时。"""
    from . import e_state, n_state

    found = {(e_state.ROUNDS[k], e_state.PROCESSES[k], 1) for k in (e_state.TRANSLATE, e_state.COPYEDIT, e_state.REVIEW)}
    found |= {(n_state.ROUNDS[n_state.WRITE], process, step) for name in ("写注", "导读") for process, step in STEPS[name]}
    for phase in d_phase.phases(store):
        if phase.kind in (d_phase.FORMAL, d_phase.WHOLE):
            first = phase.round_no(d_phase.R_SEAM)
            found |= {(first, "seam_observe", 1), (first, "proofread", 1), (phase.round_no(d_phase.R_COPY), "transcribe", 1),
                      *((phase.check_round(phase.cycle(d_phase.CHECKED)), "proofread", step) for step in (1, 2))}
    return found


def sort_out(store: Any, round_no: int, now: float | None) -> Sorting | None:
    """这一轮里等着派的单子怎样分；没有选过批处理的书、都是即时的，是空。领活、整批提交、继续清单都照这一份。"""
    from . import plan as plans

    conn = store.conn
    made = Sorting(undecided={r[0] for r in conn.execute("SELECT order_id FROM work_orders WHERE batch_hold IS NOT NULL AND status = 'pending'")})
    made.hold |= made.undecided
    names_ = chosen(plans.current(store))
    if not names_:
        return made if made.undecided else None
    allowed = {x for x in _rounds(store) if _NAME_OF[x[1:]] in names_ and x[0] == round_no}
    rows: dict[str, list[sqlite3.Row]] = {}
    for r in unanswered.pending_rows(conn, round_no, now):
        if ((round_no, r["process_name"], int(r["current_step"])) in allowed and r["next_attempt_reason"] == "initial" and not r["split_used"]
                and not r["single_send"] and r["way"] != "now" and r["batch_hold"] is None):
            rows.setdefault(r["model_name"], []).append(r)
    again = [r for r in unanswered.reissue_rows(conn, round_no, time.time(), 0.0) if r["way"] == "batch"] if allowed else []
    if again:  # 读者批准整批补发、又说走批处理的
        out = {*unanswered.kept(conn), *unanswered.asked(conn)}
        for r in again:
            if r["uncertain_attempt_id"] not in out and unanswered.consent(conn, r["uncertain_attempt_id"]) is not None:
                rows.setdefault(r["model_name"], []).append(r)
    epoch = store.get_book_meta()["consecutive_epoch"]
    for model, mine in rows.items():
        _sort_model(conn, made, round_no, model, mine, int(epoch))
    return made


def _sort_model(conn: sqlite3.Connection, made: Sorting, round_no: int, model: str, rows: list[sqlite3.Row], epoch: int) -> None:
    groups: dict[tuple[str, int], list[sqlite3.Row]] = {}
    for r in rows:
        groups.setdefault((r["process_name"], int(r["current_step"])), []).append(r)
    tried: dict[tuple[str, int], dict[str, sqlite3.Row]] = {}
    for a in conn.execute(
            """
            SELECT o.process_name, a.step_no, a.order_id, a.outcome, a.batch_id, o.status, o.current_step, o.finalized_epoch
            FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id
            WHERE a.round_no = ? AND a.model_name = ? AND a.outcome NOT IN ('not_accepted', 'connector_unavailable') ORDER BY a.rowid
            """, (round_no, model)):
        tried.setdefault((a["process_name"], int(a["step_no"])), {})[a["order_id"]] = a  # 一张单只看最后那一次
    out = conn.execute(f"SELECT 1 FROM batches WHERE round_no = ? AND model_name = ? AND state IN ('building', {_OUT}) LIMIT 1", (round_no, model)).fetchone()
    begun = any(a["batch_id"] for g in groups for a in tried.get(g, {}).values())  # 这道工序已经交过批，剩下的是等额度接力的，照样整批交
    if not out and not begun and len(rows) <= FEW and not any(r["way"] == "batch" for r in rows):
        return  # 零星一两件，即时办完

    def passed(group: tuple[str, int]) -> bool:
        return any(a["outcome"] == "processed" and (a["status"] == "completed" or int(a["current_step"]) > group[1]) for a in tried.get(group, {}).values())

    size = {g: len(groups[g]) + len(set(tried.get(g, {})) - {r["order_id"] for r in groups[g]}) for g in groups}
    big = [g for g in groups if size[g] > FEW] or [max(groups, key=lambda g: size[g])]  # 零星一两件的跟着同型号的一起交，不各自探路
    made.hold |= {r["order_id"] for r in rows}
    unproven = [g for g in big if not passed(g)]
    for g in unproven:
        orders = {o: a for o, a in tried.get(g, {}).items() if o not in {r["order_id"] for r in groups[g]}}
        if any(a["status"] not in ("completed", "failed", "voided") and int(a["current_step"]) == g[1] for a in orders.values()):
            continue  # 探路的还没有交代
        if any(a["status"] == "failed" and a["finalized_epoch"] == epoch for a in orders.values()):
            made.failed.append(_NAME_OF[g])
            continue
        first = groups[g][0]["order_id"]
        made.probes.add(first)
        made.hold.discard(first)
    if not unproven:
        made.wave[model] = rows


# --- 看 ---


def rows(store: Any, *states: str) -> list[sqlite3.Row]:
    some = f"WHERE state IN ({','.join('?' * len(states))})" if states else ""
    return store.conn.execute(f"SELECT * FROM batches {some} ORDER BY created_at, batch_id", states).fetchall()


def outside(store: Any) -> list[sqlite3.Row]:
    """对方那里可能还有东西要取的：在外的，和一直没有回音、还没有定完去留的。换服务、换型号、拷走以前都要先没有它们。"""
    return [r for r in rows(store, "building", *OUT, "lost") if r["state"] != "lost" or store.conn.execute(
        "SELECT 1 FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id WHERE a.batch_id = ? AND a.outcome = 'uncertain' AND a.is_superseded = 0 "
        "AND o.status = 'uncertain' LIMIT 1", (r["batch_id"],)).fetchone()]


def facts(store: Any) -> list[dict[str, Any]]:
    """每一批此刻的样子，照先后。最晚几时取回照资料里写的留存天数算，没写的是空。"""
    from . import plan as plans

    known, out = plans.services(store), []
    for r in rows(store):
        if r["state"] == "dropped":
            continue
        fact = known.get(r["model_name"], {})
        keep = (fact.get("batch") or {}).get("keep_days")
        done = dict(store.conn.execute("SELECT outcome, COUNT(*) FROM send_attempts WHERE batch_id = ? GROUP BY outcome", (r["batch_id"],)).fetchall())
        out.append({"batch": r["batch_id"], "round": int(r["round_no"]), "model": r["model_name"], "label": fact.get("label") or "", "state": r["state"],
                    "items": int(r["item_count"]), "outcomes": done, "submitted_at": r["submitted_at"], "checked_at": r["checked_at"], "ended_at": r["ended_at"],
                    "cancel_asked_at": r["cancel_asked_at"], "cancel_sent_at": r["cancel_sent_at"], "remote_state": r["remote_state"] or "", "counts": json.loads(r["remote_counts_json"] or "{}"),
                    "keep_until": None if keep is None or r["submitted_at"] is None else r["submitted_at"] + 86400 * keep, "words": r["words"] or ""})
    return out


def ask_now(store: Any) -> int:
    """读者要现在就去问一次：交出去的都提到最前。只记下，问由拿着书的那个进程去问。交回有几批。"""
    with store.immediate_transaction() as conn:
        return conn.execute(f"UPDATE batches SET next_check_at = 0 WHERE state IN ({_OUT})").rowcount


def ask_cancel(store: Any, batch_id: str) -> None:
    """读者点了取消：先记下，下一次去问的时候告诉对方。停止不等于取消，只有读者点了才来。"""
    with store.immediate_transaction() as conn:
        changed = conn.execute("UPDATE batches SET cancel_asked_at = ?, next_check_at = 0 WHERE batch_id = ? AND state = 'submitted' AND cancel_asked_at IS NULL",
                               (time.time(), batch_id)).rowcount
        if not changed:
            raise ValueError("这一批现在不能取消：已经取回、已经取消过，或者还不能确认服务商是否收到")
        store._append_event(conn, event_type="batch_cancel_asked", detail={"batch": batch_id}, created_at=time.time())


def next_look(store: Any) -> float | None:
    """最早几时该再去问一次；没有在外的是空。"""
    found = store.conn.execute(f"SELECT MIN(next_check_at) FROM batches WHERE state IN ({_OUT})").fetchone()[0]
    return None if found is None else float(found)


def short_words(store: Any) -> str:
    """整轮装不下上限停的，说差多少；不是这样停的是空。"""
    row = store.conn.execute("SELECT detail_json FROM order_events WHERE event_type IN ('gate_blocked_budget', 'gate_blocked_money') ORDER BY event_id DESC LIMIT 1").fetchone()
    told = json.loads(row[0]).get("wave") if row else None
    return "" if not told else (f"这一轮要整批提交 {told['items']} 项，最多同时占用 {told['needed']}，现在只剩 {told['left']}，还差 {told['short']}。"
                                "占用的部分办完释放，不等于费用")


# --- 整批没有结果的、整批没有回音的：读者对着一张单子定一次 ---


def undone(store: Any) -> list[dict[str, Any]]:
    """整批过期、失败、取消或者一件也没办成的：件数，两种办法各最多占多少，照所填的价最多多少钱。等读者选再交一批、改即时，或者先不办。"""
    out = []
    for batch_id, count in store.conn.execute("SELECT batch_hold, COUNT(*) FROM work_orders WHERE batch_hold IS NOT NULL AND status = 'pending' GROUP BY batch_hold").fetchall():
        batch = store.conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        mine = store.conn.execute(
            "SELECT o.order_id, a.accounting_state, a.reserved_max_cost_micros AS held, json_extract(e.detail_json, '$.bound') AS bound FROM work_orders o "
            "JOIN send_attempts a ON a.order_id = o.order_id AND a.batch_id = o.batch_hold AND a.outcome = 'failed_in_batch' "
            "LEFT JOIN order_events e ON e.attempt_id = a.attempt_id AND e.event_type = 'gate_passed_and_reserved' WHERE o.batch_hold = ? AND o.status = 'pending' "
            "ORDER BY o.order_id", (batch_id,)).fetchall()
        kept = sum(int(r["held"]) for r in mine if r["accounting_state"] == "uncertain_charged")
        again, plan = sum(int(r["held"]) for r in mine), _price_in_book(store, batch["model_name"])
        cost = {}
        for way, price in ((AGAIN, connections.batch_price(plan)), (NOW_INSTEAD, plan)):
            bounds = [json.loads(r["bound"]) for r in mine if r["bound"]]
            known = money_guard.full(price) and len(bounds) == len(mine)
            cost[way] = {"money": money_guard.text(sum(money_guard.worst(price, *b) for b in bounds)) if known else None,
                         "currency": money_guard.currency_of(price) if known else None}
        code = commission.token_of({**decisions.identity(store), **commission.stops(store), "单子": decisions.BATCH, "批": batch_id,
                                    "件": [r["order_id"] for r in mine], "占": again, **money_guard.mark(store)})
        out.append({"batch": batch_id, "round": int(batch["round_no"]), "model": batch["model_name"], "items": count, "hold": again, "still_held": kept, "cost": cost,
                    "why": batch["words"] or "", "choices": [AGAIN, NOW_INSTEAD, LEAVE], "token": code,
                    "words": f"这一批有 {count} 项没有办：{batch['words']}。不会自动重办。再交一批或改为即时，最多另占 {pricing.money(store).words(again)}"
                             + "".join(f"；{way}最多约 {c['money']} {c['currency']}" for way, c in cost.items() if c["money"])
                             + (f"。原来那几项是否收费，服务商没有写明，{pricing.money(store).words(kept)} 仍预留" if kept else "。原来那几项服务商写明不收费，预留已释放")})
    return out


def _price_in_book(store: Any, ref: str) -> dict[str, Any] | None:
    from . import plan as plans

    guard = money_guard.current(store)
    return (guard or {"rates": {}})["rates"].get(ref) or plans.services(store).get(ref, {}).get("rates") or connections.rates(ref)


def settle_undone(store: Any, batch_id: str, token: str, choice: str) -> int:
    """照读者选的办，交回几件。选暂不办的不动，书照旧停着。不解开停办，也不发；要办由他点继续。"""
    with store.immediate_transaction() as conn:
        sheet = next((s for s in undone(store) if s["batch"] == batch_id), None)
        if sheet is None or sheet["token"] != token:
            raise commission.StaleConfirmation("这一批的情况已经变化：处理过、预留变过，或者停过。请重新核对。没有改动")
        if choice not in sheet["choices"]:
            raise ValueError(f"只能选{'、'.join(sheet['choices'])}")
        if choice == LEAVE:
            return 0
        said, _ = decisions.record(conn, decisions.BATCH, batch_id, token, {"选": choice, "件数": sheet["items"], "占": sheet["hold"]})
        decisions.use(conn, said, choice)
        conn.execute("UPDATE work_orders SET batch_hold = NULL, way = ? WHERE batch_hold = ? AND status = 'pending'", ("batch" if choice == AGAIN else "now", batch_id))
        store._append_event(conn, event_type="batch_undone_settled", detail={"batch": batch_id, "choice": choice, "items": sheet["items"]}, created_at=time.time())
        return sheet["items"]


def lost(dispatcher: Any) -> list[dict[str, Any]]:
    """一直没有回音、对方那里又查不到的批，一批一张单子。三种处置和逐件的一样，只是一次定完。"""
    store, out = dispatcher.store, []
    if not (found := rows(store, "lost")):
        return out
    by = {r["attempt_id"]: r["batch_id"] for r in store.conn.execute("SELECT attempt_id, batch_id FROM send_attempts WHERE outcome = 'uncertain' AND is_superseded = 0 AND batch_id IS NOT NULL")}
    open_ = [i for i in dispatcher.uncertain_items() if i["attempt"] in by]
    for batch in found:
        if not (mine := [i for i in open_ if by[i["attempt"]] == batch["batch_id"]]):
            continue
        reserved, again, words = sum(i["reserved"] for i in mine), sum(i["again"] for i in mine), pricing.money(store).words
        why = next((i["why_not"] for i in mine if not i["can_reissue"]), "")
        left = store.recompute_summary()["remaining_micros"]
        if not why and again > left:
            why = f"剩余额度 {words(max(left, 0))}，不够再预留 {words(again)}；要补发请先提高上限"
        out.append({"batch": batch["batch_id"], "round": int(batch["round_no"]), "model": batch["model_name"], "items": len(mine), "reserved": reserved, "again": again,
                    "choice": mine[0]["choice"] if len({i["choice"] for i in mine}) == 1 else "mixed", "can_reissue": not why, "why_not": why, "choices": [KEEP, DECLINE, *([] if why else [REISSUE])],
                    "attempts": [i["attempt"] for i in mine],
                    "token": commission.token_of({**decisions.identity(store), **commission.stops(store), "单子": decisions.BATCH, "批": batch["batch_id"], "件": [i["token"] for i in mine]}),
                    "words": f"这一批 {len(mine)} 项：{batch['words']}。服务商可能已经收到并计费，没有自动重交，预留 {words(reserved)}。"
                             + (f"{why}。" if why else f"批准补发另外预留 {words(again)}，两次都收费的，最多重复 {len(mine)} 项。")})
    return out


def settle_lost(dispatcher: Any, batch_id: str, token: str, choice: str, *, way: str = "batch") -> int:
    """对整批定一次，交回几件。每一件照逐件的同一套办：先留着、记没办成、准许补发一次。way 是补发走批还是即时。"""
    store = dispatcher.store
    with store.immediate_transaction() as conn:
        sheet = next((s for s in lost(dispatcher) if s["batch"] == batch_id), None)
        if sheet is None or sheet["token"] != token:
            raise commission.StaleConfirmation("这一批的情况已经变化：有的项已经有结果，预留或模型变过，或者停过。请重新核对。没有改动")
        if choice not in sheet["choices"] or way not in ("batch", "now"):
            raise ValueError(f"现在只能选{'、'.join(sheet['choices'])}" + (f"：{sheet['why_not']}" if sheet["why_not"] else ""))
        meta, found = store.get_book_meta(), {i["attempt"]: i for i in dispatcher.uncertain_items()}
        for attempt in sheet["attempts"]:
            {KEEP: dispatcher.keep_in_tx, DECLINE: dispatcher.decline_in_tx, REISSUE: dispatcher.grant_in_tx}[choice](conn, found[attempt])
        dispatcher.question_answered_in_tx(conn)
        if meta["run_state"] == "running":  # 一次记下几百件没办成，是读者自己定的，不是连着失手，不因此停书
            conn.execute("UPDATE book_meta SET run_state = 'running', stop_reason = ?, consecutive_failures = ? WHERE id = 1", (meta["stop_reason"], meta["consecutive_failures"]))
        if choice == REISSUE:
            conn.execute("UPDATE work_orders SET way = ? WHERE order_id IN (SELECT order_id FROM send_attempts WHERE batch_id = ? AND outcome = 'uncertain')", (way, batch_id))
        store._append_event(conn, event_type="batch_lost_settled", detail={"batch": batch_id, "choice": choice, "items": sheet["items"], "way": way}, created_at=time.time())
        return sheet["items"]


# --- 退出、关机 ---


def put_down(store: Any) -> bool:
    """程序要退出、关机，而外面只有等取回的批：记一笔“放下”，不算停过，签过的授权、看过的清单照旧。

    还有别的在办（在途的请求、收下没处理的回件、正在写正在传正在建的批），就不能这样放下，交回假，由调用的人照平常停止。
    判断和写入在同一个事务里；办理进程领活、建批以前都在事务里看这一笔，所以记下以后，等着派的单子一件也不会再发。
    """
    with store.immediate_transaction() as conn:
        if store.get_book_meta()["run_state"] != "running":
            return False
        busy = conn.execute(
            "SELECT 1 FROM send_attempts WHERE outcome IN ('in_flight', 'received_unprocessed') "
            "UNION ALL SELECT 1 FROM batches WHERE state IN ('building', 'submitting') LIMIT 1").fetchone()
        if busy or not conn.execute("SELECT 1 FROM batches WHERE state IN ('submitted', 'unsure') LIMIT 1").fetchone():
            return False
        store._append_event(conn, event_type=PUT_DOWN, detail={"batches": [r["batch_id"] for r in rows(store, "submitted", "unsure")]}, created_at=time.time())
        return True


# --- 办 ---


class BatchDesk:
    """办理进程里管批处理的那一头。闸、占额、收件入账都用派工的，这里只管什么时候交、问、取。"""

    def __init__(self, dispatcher: Any) -> None:
        self.d, self.store = dispatcher, dispatcher.store
        self._looked_for_lost = False  # 没有回音的批，每次继续都再去找一遍
        self._tried: tuple[Any, ...] | None = None  # 上次装不进额度时外面是哪几批、还剩几件；没变过的不再从头量

    def _now(self) -> float:
        return self.d._now()

    def _fault(self, point: str) -> None:
        self.d.fault_injector.maybe_trigger(point)

    def _link(self, batch: Any) -> Any:
        return self.d._get_selected_connector().batch(batch["model_name"])

    # --- 收拾上一次断在半路的 ---

    def recover(self) -> int:
        """进程没了留下的：还没建批的放掉占额，可以重来；提交记录落了盘的当说不清，先到对方那里找，绝不重交。"""
        from .storage import ProcessSessionLock

        done = 0
        for batch in rows(self.store, "building", "submitting"):
            if batch["owner_token"] and ProcessSessionLock.is_token_alive(self.store.locks_dir, batch["owner_token"], own_token=self.d.session_token):
                continue
            if batch["state"] == "building":
                self.d.let_batch_go(batch["batch_id"], None, "aborted_before_send:办到一半被关掉，这一批还没有交")
            else:
                self._set(batch["batch_id"], state="unsure", words="提交时程序中断，无法确认服务商是否收到", next_check_at=0)
            self._path(batch["batch_id"]).unlink(missing_ok=True)
            done += 1
        return done

    def _path(self, batch_id: str) -> Path:
        return Path(self.store.book_dir) / FOLDER / f"{batch_id}.jsonl"

    def _set(self, batch_id: str, **values: Any) -> None:
        with self.store.immediate_transaction() as conn:
            conn.execute(f"UPDATE batches SET {', '.join(f'{k} = ?' for k in values)} WHERE batch_id = ?", (*values.values(), batch_id))

    # --- 交 ---

    def submit(self) -> int:
        """这一轮该整批交的都交出去，交回交了几批。装不进对方额度的留着，等前面的腾出来。"""
        round_no = unanswered.active_round(self.store.conn)
        if round_no is None or self.store.get_book_meta()["run_state"] != "running" or self.d.put_down():
            return 0
        sorting = sort_out(self.store, round_no, self._now())
        if sorting is None:
            return 0
        if sorting.failed:
            self._pause(f"{'、'.join(sorting.failed)}先即时办理的那一项没有办成，这一轮其余的没有提交。核对原因以后点继续，会换下一项再试")
            return 0
        if any(b["state"] == "unsure" for b in rows(self.store, "unsure")):
            return 0  # 有一批说不清收没收，先弄清它，不再往外交
        made, away = 0, [b["batch_id"] for b in rows(self.store, *OUT)]
        mark = (tuple(away), {m: len(r) for m, r in sorting.wave.items()})
        if sorting.wave and mark != self._tried:
            made = self._send_wave(sorting.wave, bool(away))
            self._tried = None if made else mark
        if not made and sorting.undecided and not self._others(round_no, sorting):
            self._pause("整批没有结果的几项等你决定：再交一批、改成即时办理，或者暂不办。不会自动重办")
        return made

    def _others(self, round_no: int, sorting: Sorting) -> bool:
        """除了等读者定的，这一轮还有没有别的能往下走。"""
        return self.store.conn.execute(
            "SELECT 1 FROM work_orders WHERE round_no = ? AND (status IN ('in_progress', 'uncertain') OR (status = 'pending' AND batch_hold IS NULL)) "
            f"AND NOT {unanswered.NOT_YET_DUE} LIMIT 1", (round_no,)).fetchone() is not None

    def _pause(self, words: str) -> None:
        with self.store.immediate_transaction() as conn:
            if self.store.get_book_meta()["run_state"] != "running":
                return
            conn.execute("UPDATE book_meta SET run_state = 'paused', stop_reason = ?, updated_at = ? WHERE id = 1", (BLOCKED + words, self._now()))
            self.store._append_event(conn, event_type="gate_blocked_batch", detail={"reason": words}, created_at=self._now())

    def _send_wave(self, wave: dict[str, list[sqlite3.Row]], away: bool) -> int:
        connector, sized = self.d._get_selected_connector(), {}
        for model, orders in wave.items():
            if words := connector.batch_why_not(model):
                self._pause(f"{words}，这一轮没有提交。请在“更换服务或模型”里重新选择办理方式")
                return 0
            try:
                sized[model] = [x for x in (self._measure(connector, r) for r in orders) if x is not None]
            except CannotSend as exc:
                self._pause(f"有一项不能发送，这一轮没有提交：{exc}")
                return 0
        if not self._room_for([x for some in sized.values() for x in some], away):
            return 0
        made = 0
        for model, items in sized.items():
            for some in cut(items, connector.batch_rules(model), self._queued(model)):
                if not self._one(connector, model, some):
                    return made
                made += 1
                if rows(self.store, "unsure"):
                    return made  # 这一批说不清收没收，弄清以前不再往外交
        return made

    def _measure(self, connector: Any, order: sqlite3.Row) -> dict[str, Any] | None:
        old = order["uncertain_attempt_id"] if "uncertain_attempt_id" in order.keys() else None
        part = order["uncertain_part_index"] if old else None
        to_send = unanswered.parts_to_send(self.d.registry, order, part)
        if to_send is None:
            return None
        bound = connector.bound(replace(unanswered.request(self.d.registry, order, "", "initial", to_send[1], to_send[2], None), way=BATCH))
        return {"order": order["order_id"], "old": old, "part": part, "bound": bound, "model": order["model_name"], "bytes": bound.body_bytes, "tokens": bound.input_tokens}

    def _queued(self, model: str) -> dict[str, int]:
        row = self.store.conn.execute(f"SELECT COUNT(*), COALESCE(SUM(item_count), 0), COALESCE(SUM(queue_tokens), 0) FROM batches WHERE model_name = ? AND state IN ({_OUT})",
                                      (model,)).fetchone()
        return {"batches": int(row[0]), "items": int(row[1]), "tokens": int(row[2])}

    def _room_for(self, items: list[dict[str, Any]], away: bool) -> bool:
        """整轮（连还没轮到交的）同时在外放不放得下。放不下一件也不交，说差多少；有在外的先等它们结清。"""
        summary, needed, words = self.store.recompute_summary(), sum(x["bound"].cost_micros for x in items), pricing.money(self.store).words
        if (short := needed - summary["remaining_micros"]) > 0:
            self._short("gate_blocked_budget", "budget_exhausted", items, away, needed=words(needed), left=words(max(summary["remaining_micros"], 0)), short=words(short))
            return False
        guard = money_guard.current(self.store)
        if guard is not None and (now := money_guard.standing(self.store)) is not None:
            priced = [(connections.batch_price(guard["rates"].get(x["model"])), x["bound"]) for x in items]
            if all(money_guard.full(p) for p, _ in priced):  # 没签过批处理价的，逐件过闸时说
                need, left = sum(money_guard.worst(p, b.input_tokens, b.output_tokens) for p, b in priced), guard["cap_nano"] - now.total
                if need > left:
                    said = {k: f"{money_guard.text(v)} {guard['currency']}" for k, v in (("needed", need), ("left", max(left, 0)), ("short", need - left))}
                    self._short("gate_blocked_money", money_guard.EXHAUSTED, items, away, **said)
                    return False
        return True

    def _short(self, event: str, reason: str, items: list[dict[str, Any]], away: bool, **said: str) -> None:
        if away:
            return
        with self.store.immediate_transaction() as conn:
            if self.store.get_book_meta()["run_state"] != "running":
                return
            self.store._append_event(conn, event_type=event, detail={"wave": {"items": len(items), **said}, "paused": True, "reason": reason, "short": True}, created_at=self._now())
            conn.execute("UPDATE book_meta SET run_state = 'paused', stop_reason = ?, updated_at = ? WHERE id = 1", (reason, self._now()))

    def _one(self, connector: Any, model: str, items: list[dict[str, Any]]) -> bool:
        """交一批：领活占额 → 写请求文件 → 上传 → 过闸落提交记录 → 建批。真的交了（连说不清的）交回真。"""
        batch_id, path = f"xyb{uuid.uuid4().hex[:20]}", None
        claimed = self.d.claim_batch(batch_id, [(x["order"], x["old"], x["part"]) for x in items], queue_tokens=sum(x["tokens"] for x in items))
        if not claimed:
            return False
        self._fault("batch_claimed")
        epoch = claimed[0].epoch

        def stopped() -> bool:
            meta = self.store.get_book_meta()
            return meta["run_state"] != "running" or int(meta["consecutive_epoch"]) != epoch

        def go() -> bool:
            """建批以前最后一道：书没停、没放下，提交记录先落盘。"""
            with self.store.immediate_transaction() as conn:
                if stopped() or self.d.put_down(conn):
                    return False
                changed = conn.execute("UPDATE batches SET state = 'submitting', submitted_at = ? WHERE batch_id = ? AND state = 'building'", (self._now(), batch_id)).rowcount
                self.store._append_event(conn, event_type="batch_submitting", detail={"batch": batch_id, "items": len(claimed)}, created_at=self._now())
            self._fault("batch_recorded")
            return changed == 1

        def let_go(why: str) -> bool:
            self.d.let_batch_go(batch_id, claimed, f"aborted_before_send:{why}")
            return False

        try:
            path = self._write(connector, batch_id, claimed, stopped)
            sent = connector.batch(model).submit(batch_id, path, len(claimed), go=go, stopped=stopped, wrote=lambda: self._fault("batch_request_written"))
        except BatchHalted:
            return let_go("书停了")
        except CannotSend as exc:
            let_go("请求拼不成")
            self._pause(f"这一轮没有提交：{exc}")
            return False
        except BaseException as exc:
            # 提交记录没有落盘的，确证没有建批；落了的说不清，留给下面按没有回音办
            if self._state(batch_id) == "building":
                let_go(f"准备或上传时出错（{type(exc).__name__}）")
            else:
                self._set(batch_id, state="unsure", words=f"提交时出错（{type(exc).__name__}），无法确认服务商是否收到", next_check_at=0)
            raise
        finally:
            if path is not None:
                path.unlink(missing_ok=True)
        self._fault("batch_id_received")
        if sent.state == "unsent":
            let_go(sent.words or "没有交出去")
            if not stopped() and not self.d.put_down():
                self._pause(f"这一批没有提交，没有产生费用，已完成的都保留：{sent.words}。继续会重新提交")
            return False
        if sent.state == "refused":
            let_go("对方没有收")
            self._pause(f"服务商没有接受这一批：{sent.words}")
            return False
        with self.store.immediate_transaction() as conn:
            known = sent.state == "submitted"
            conn.execute("UPDATE batches SET state = ?, remote_id = ?, remote_state = ?, words = ?, next_check_at = ? WHERE batch_id = ?",
                         ("submitted" if known else "unsure", sent.remote_id, sent.told, None if known else sent.words, self._now() + (self.d.config.batch_look_seconds if known else 0), batch_id))
            self.store._append_event(conn, event_type="batch_submitted" if known else "batch_unsure", detail={"batch": batch_id, "items": len(claimed)}, created_at=self._now())
        return True

    def _state(self, batch_id: str) -> str:
        return self.store.conn.execute("SELECT state FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()[0]

    def _write(self, connector: Any, batch_id: str, claimed: list[Any], stopped: Any) -> Path:
        """逐件拼好就写进文件，不把整批的正文堆在内存里。"""
        path = self._path(batch_id)
        path.parent.mkdir(exist_ok=True)
        with path.open("wb") as f:
            for one in claimed:
                if stopped():
                    raise BatchHalted
                if (damaged := self.d._find_damaged_original(one.step_context)) is not None:
                    raise CannotSend(f"派工单 {one.order_id} 要用的原件 {damaged[0]!r} 坏了、丢了或读不出")
                f.write(connector.batch_line(self.d._request_of(one), one.batch_key))
            f.flush()
            os.fsync(f.fileno())
        return path

    # --- 问、取 ---

    def collect(self, *, force: bool = False) -> int:
        """到时候的几批去问一次，有结果的取回入账。只收件、记账，不发新件，停着的书也能用。交回有几批变了样。"""
        now, moved, lost_too = self._now(), 0, force or not self._looked_for_lost
        self._looked_for_lost = True
        for batch in rows(self.store, "submitted", "unsure", *(("lost",) if lost_too else ())):
            if (force or batch["state"] == "lost" or float(batch["next_check_at"]) <= now) and self._ask(batch):
                moved += 1
        return moved

    def _ask(self, batch: sqlite3.Row) -> bool:
        link, now, batch_id = self._link(batch), self._now(), batch["batch_id"]
        if link is None:
            return False
        if batch["cancel_asked_at"] and not batch["cancel_sent_at"] and batch["remote_id"]:
            why = link.cancel(batch)  # 没说通的下一次再说；已经办完的，下面照样取回
            self._set(batch_id, **({"words": f"取消请求尚未确认：{why}"} if why else {"cancel_sent_at": now, "words": None}))
        look = link.look(batch)
        since = now - float(batch["submitted_at"] or batch["created_at"])
        wait = now + min(self.d.config.batch_look_most_seconds, max(self.d.config.batch_look_seconds, since / 10))
        if look.state == "unreachable":  # 网络不通什么也说明不了：不改状态，不停书
            self._set(batch_id, next_check_at=wait)
            return False
        if look.state == "missing":
            if batch["state"] == "lost":
                return False
            if since < self.d.config.uncertain_wait_seconds:
                self._set(batch_id, checked_at=now, next_check_at=now + min(self.d.config.batch_look_seconds, self.d.config.uncertain_wait_seconds - since))
                return False
            self.d.lose_batch(batch_id, f"{batch['words'] or '提交以后未收到有效响应'}；也没有查到这一批")
            return True
        found = {"remote_id": look.remote_id or batch["remote_id"], "remote_state": look.told, "checked_at": now, "next_check_at": wait}
        if batch["state"] == "lost" and look.remote_id:
            self.d.find_batch(batch_id)
        if look.counts:
            found["remote_counts_json"] = json.dumps(look.counts)
        self._set(batch_id, **found, **({"state": "submitted", "words": None} if batch["state"] in ("unsure", "lost") and look.remote_id else {}))
        if look.state != "ended":
            return batch["state"] in ("unsure", "lost")
        batch = self.store.conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        lines = link.results(batch, look)
        if lines is None:
            return False
        self._fault("batch_results_received")
        self._take(batch, look, lines)
        return True

    def _take(self, batch: sqlite3.Row, look: Any, lines: list[Any]) -> None:
        """一批的结果逐条入账。先收下全部回件，再收拾没有回件的；半路断了再取一次，办过的认得出来。"""
        batch_id, connector = batch["batch_id"], self.d._get_selected_connector()
        attempts = {r["batch_key"]: r["attempt_id"] for r in self.store.conn.execute("SELECT batch_key, attempt_id FROM send_attempts WHERE batch_id = ? ORDER BY batch_key", (batch_id,))}
        mine = {x.key: x for x in lines if x.key in attempts}  # 编号对不上的不认；同一个编号两条的认后一条
        good = [k for k in attempts if k in mine and mine[k].kind == "reply"]  # 照交的先后入账，不照对方给的次序
        for key in good:
            if self.d.persist_raw_response(connector.batch_reply(attempts[key], batch["model_name"], mine[key].data)) == "duplicate":
                continue  # 上一次取的时候已经入过账
            self._fault("batch_reply_persisted")
            self.d._apply_persisted_response(attempts[key])
        how = {"failed": "整批没有办成", "cancelled": "这一批已取消", "expired": "这一批已过期"}.get(look.how, "每一项都没有办成")
        # 交出去了的，几件都一样：一件也没办成就等读者选，不自动改原价。FEW 只管交出去以前的零星件
        nothing = not good and not self._had_replies(batch_id)
        words, held = "", 0
        for key, attempt in attempts.items():
            line = mine.get(key)
            if line is not None and line.kind == "reply":
                continue
            left_out = line is None or line.kind == "undone"
            if left_out and look.how == "done" and line is None:
                self._no_line(attempt)  # 结果里没有这一条：说不清，逐件办
                continue
            hold = batch_id if nothing or left_out else None
            held += self.d.fail_in_batch(attempt, line.words if line is not None and line.words else how, free=line.free if line is not None else look.free, hold=hold) and bool(hold)
        if held:
            words = how
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE batches SET state = 'fetched', ended_at = ?, words = ? WHERE batch_id = ?", (self._now(), words or None, batch_id))
            self.store._append_event(conn, event_type="batch_fetched", detail={"batch": batch_id, "how": look.how, "replies": len(good), "items": len(attempts), "held": held}, created_at=self._now())

    def _had_replies(self, batch_id: str) -> bool:
        return self.store.conn.execute("SELECT 1 FROM send_attempts WHERE batch_id = ? AND raw_response_json IS NOT NULL LIMIT 1", (batch_id,)).fetchone() is not None

    def _no_line(self, attempt_id: str) -> None:
        with self.store.immediate_transaction() as conn:
            r = conn.execute("SELECT * FROM send_attempts WHERE attempt_id = ? AND outcome = 'awaiting_batch'", (attempt_id,)).fetchone()
            if r is not None:
                self.d._transition_attempt_to_uncertain_in_tx(conn, attempt_id=attempt_id, order_id=r["order_id"], part_index=r["part_index"],
                                                              attempt_reason=r["attempt_reason"], error_detail="整批已办完，结果里没有这一项", now=self._now())

    # --- 取消 ---

    def cancel(self, batch_id: str) -> str:
        """记下取消，当场去说一次、问一次；办完的照样取回入账。交回空是对方收到了，不然是为什么没取消成，下一次问的时候再说。"""
        ask_cancel(self.store, batch_id)
        self._ask(next(b for b in rows(self.store, "submitted") if b["batch_id"] == batch_id))
        now = self.store.conn.execute("SELECT cancel_sent_at, words FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        return "" if now["cancel_sent_at"] else now["words"] or ""


def cut(items: list[dict[str, Any]], rules: dict[str, int | None], queued: dict[str, int]) -> list[list[dict[str, Any]]]:
    """一个型号等着交的，照一批的条数、字节和对方排队的额度切成几批；额度装不下的留在外面，下次再切。空着的额度是不知道，不当成有限制。

    外面一批也没有、头一件自己就超过排队额度的，照样单独交：等多久也腾不出更多来，收不收由对方说。
    """
    out: list[list[dict[str, Any]]] = []
    count, tokens, batches_ = queued["items"], queued["tokens"], queued["batches"]
    size = 0

    def fits(limit: int | None, value: int) -> bool:
        return limit is None or value <= limit

    for x in items:
        if not (fits(rules.get("queue_items"), count + 1) and fits(rules.get("queue_tokens"), tokens + x["tokens"])) and (out or batches_):
            break
        if not out or len(out[-1]) + 1 > (rules.get("max_items") or len(items)) or not fits(rules.get("max_bytes"), size + x["bytes"]):
            if not fits(rules.get("max_batches"), batches_ + len(out) + 1):
                break
            out.append([])
            size = 0
        out[-1].append(x)
        count, tokens, size = count + 1, tokens + x["tokens"], size + x["bytes"]
    return out


def trips(items: list[dict[str, Any]], rules: dict[str, int | None]) -> int:
    """这一轮照这份额度要分几次等：每次把装得进的全交出去，都取回了再交下一次。"""
    left, count = list(items), 0
    while left:
        gone = sum(map(len, cut(left, rules, {"batches": 0, "items": 0, "tokens": 0})))
        left, count = left[gone:], count + 1
    return count


def waits(plan: dict[str, Any], est: dict[str, Any]) -> list[dict[str, Any]] | None:
    """签字以前说的：每一轮最多约要等几次。照单子上往高里估的件数和每件的输入上界算，和真切批同一个口径。没选批处理的是空。"""
    if not (waves := est.get("批处理各轮")):
        return None
    out = []
    for wave in waves:
        by: dict[str, list[dict[str, Any]]] = {}
        for row in wave["各件"]:
            by.setdefault(row["型号引用"], []).extend({"tokens": row["输入上界"], "bytes": 0} for _ in range(row["件数"]))
        counts = []
        for ref, items in by.items():
            told = (plan["services"].get(ref) or {}).get("batch") or {}
            rules = {k: told.get(k) for k in ("max_items", "max_batches", "queue_tokens", "queue_items")}
            items = items[1:] if len(items) > FEW + 1 else []  # 一件先即时探路；剩下只有一两件的也即时
            counts.append(trips(items, rules))
        out.append({"round": wave["轮"], "items": sum(r["件数"] for r in wave["各件"]), "waits": max(counts)})
    return out
