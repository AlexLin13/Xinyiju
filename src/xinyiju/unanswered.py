"""发出去以后没有回音的那几件：逐件列出占着多少、再付一次要另占多少，和读者点头要用的码。

一条准许只管一个发送号，用一次就没。码绑住哪本书、哪个副本、哪一次发送、交给哪个型号、已经占多少、再占多少、停过几次；
有一样变了，看过的就不算，要重新看、重新点。这里只算、只看；真发的那一刻，占额的同一个事务里照同一个 token() 再核一遍。
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from . import api_pace, batches, commission, connections, decisions, deepseek, money_guard, place, pricing
from .config import DEFAULT_CONFIG
from .connector import CannotSend, ConnectorRequest
from .registry import PROCESS_REGISTRY, ProcessRegistry, WorkUnit

ASKED = ("gate_blocked_uncertain", "uncertain_needs_reader")  # 问过读者：头一种连带停了全书，后一种别的照办
AGREED = "reissue_agreed"
KEPT = "reissue_kept_waiting"  # 读者说先留着：只收起提醒，单子照旧不明、照旧占着、照旧挡着往下办
_OPEN = """
    FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id
    WHERE a.outcome = 'uncertain' AND a.is_superseded = 0 AND o.status = 'uncertain'
"""
_READY_TO_PAY = "EXISTS (SELECT 1 FROM decisions WHERE kind = '补发' AND subject = a.attempt_id AND used_at IS NULL)"
_LAST = "COALESCE((SELECT MAX(event_id) FROM order_events WHERE attempt_id = a.attempt_id AND event_type IN ({})), 0)"
_LAST_ASKED, _LAST_AGREED = _LAST.format(", ".join(f"'{e}'" for e in ASKED)), _LAST.format(f"'{AGREED}'")
_IS_KEPT = f"{_LAST.format(f"'{KEPT}'")} > {_LAST_AGREED}"  # 留着以后又准许过的，不再算留着


def asked(conn: sqlite3.Connection) -> list[str]:
    """问过读者、还等着他定的发送号，先留着的也在内：它们自己不会往下走。点了继续不算定；点过又作了废（停过、换过型号、发前取消）的照样等着他。

    要提醒读者的是哪几件，用 prompts；两样不能混用，不然收起提醒会变成放行。"""
    return [r[0] for r in conn.execute(
        f"SELECT a.attempt_id {_OPEN} AND o.reissue_used = 0 AND o.single_send = 0 AND {_LAST_ASKED} > 0 "
        f"AND NOT ({_LAST_AGREED} > {_LAST_ASKED} AND {_READY_TO_PAY}) ORDER BY a.sent_at")]


def kept(conn: sqlite3.Connection) -> list[str]:
    """读者说过先留着、后来没有另作决定的。"""
    return [r[0] for r in conn.execute(f"SELECT a.attempt_id {_OPEN} AND {_IS_KEPT} ORDER BY a.sent_at")]


def prompts(conn: sqlite3.Connection) -> list[str]:
    """该提醒读者来定的：等着他定的，去掉先留着的。"""
    held = set(kept(conn))
    return [a for a in asked(conn) if a not in held]


def agreed(conn: sqlite3.Connection) -> list[str]:
    """读者点过再付一次、还没有发出去的。"""
    return [r[0] for r in conn.execute(
        f"SELECT a.attempt_id {_OPEN} AND o.reissue_used = 0 AND o.single_send = 0 AND {_LAST_AGREED} > {_LAST_ASKED} "
        f"AND {_READY_TO_PAY} AND NOT ({_IS_KEPT}) ORDER BY a.sent_at")]


def token(store: Any, attempt_id: str, *, model: str, reserved: int, again: int) -> str:
    from . import plan

    used = int(store.conn.execute("SELECT COUNT(*) FROM decisions WHERE kind = ? AND subject = ? AND used_at IS NOT NULL",
                                  (decisions.REISSUE, attempt_id)).fetchone()[0])  # 准许过、没发成又退回来的：旧码不能再用
    note = plan.services(store).get(model, {}).get("digest")  # 准许以后又照新价、新资料换过单子的，要对着新的再准许；旧书没有这一项，原来的码不变
    return commission.token_of({**decisions.identity(store), **commission.stops(store), "单子": decisions.REISSUE, "发送号": attempt_id, "型号": model,
                                "已占": reserved, "再占": again, **({"资料": note} if note else {}), **({"用过": used} if used else {}), **money_guard.mark(store)})


class StaleList(commission.StaleConfirmation):
    """读者照着点继续的那张清单对不上了：一件都不发。和别的单子对不上分开认，工作台要叫他重新看清单。"""


def consent(conn: sqlite3.Connection, attempt_id: str) -> decisions.Decision | None:
    """读者最后一次准许补发这一件，指的是哪一条；用掉了、没准许过的是空的。

    两个型号上先后都准许过，再换回头一个又准许，记的还是头一条：照先后取最后一条就认错了。早先的记录没写是哪一条，照旧取最后那条。
    """
    row = conn.execute("SELECT json_extract(detail_json, '$.decision') FROM order_events WHERE attempt_id = ? AND event_type = ? ORDER BY event_id DESC LIMIT 1",
                       (attempt_id, AGREED)).fetchone()
    if row is None or row[0] is None:
        return decisions.unused(conn, decisions.REISSUE, attempt_id)
    return decisions.unused_one(conn, int(row[0]))


def outdated(store: Any, rows: list[Any]) -> set[str]:
    """这几件里改书的付费单子，点头以后书又改过的单号：不能补发，先前的准许也不算数。"""
    from . import r_review

    orders = {r["order_id"] for r in rows if r["process_name"] in r_review.PROCESSES.values()}
    return r_review.outdated(store, orders) if orders else set()


# --- 哪几张单子轮得到发：派工的闸和“继续以前看清单”用同一套筛法 ---


NOT_YET_DUE = "(later_round IS NOT NULL AND current_step > 1)"  # 头一步早办过、第二步的材料还没有的单子：等它那一轮到了再算


def active_round(conn: sqlite3.Connection) -> int | None:
    """正在办的那一轮：一轮全部有了交代（已交、没办成、作废）才开下一轮。都交代完了是空的。"""
    found = conn.execute(f"SELECT MIN(round_no) FROM work_orders WHERE status NOT IN ('completed', 'failed', 'voided') AND NOT {NOT_YET_DUE}").fetchone()[0]
    return None if found is None else int(found)


def reissue_rows(conn: sqlite3.Connection, round_no: int, now: float, wait_seconds: float) -> list[sqlite3.Row]:
    """这一轮里没有回音、等到了头、补发机会还在的。准没准许另外核。"""
    return conn.execute(
        """
        SELECT o.*, a.attempt_id AS uncertain_attempt_id, a.sent_at AS uncertain_sent_at,
               a.part_index AS uncertain_part_index, a.reserved_max_cost_micros AS uncertain_reserved,
               a.error_detail AS uncertain_detail, a.request_payload_json AS uncertain_request
        FROM work_orders o
        JOIN send_attempts a ON a.order_id = o.order_id
        WHERE o.round_no = ?
          AND o.status = 'uncertain'
          AND o.reissue_used = 0
          AND o.single_send = 0
          AND a.outcome = 'uncertain'
          AND a.is_superseded = 0
          AND (? - a.sent_at) >= ?
        ORDER BY a.sent_at ASC, o.order_id ASC
        """, (round_no, now, wait_seconds)).fetchall()


def pending_rows(conn: sqlite3.Connection, round_no: int, now: float | None) -> list[sqlite3.Row]:
    """这一轮里等着发的普通单子。now 给了的，没受理还在歇着的不算；读者点继续会把歇着的一起放开，那时不给。"""
    return conn.execute(
        """
        SELECT * FROM work_orders
        WHERE round_no = ? AND status = 'pending'
          AND (? IS NULL OR not_accepted_next_retry_at IS NULL OR not_accepted_next_retry_at <= ?)
        ORDER BY created_at ASC, rowid ASC
        """, (round_no, now, now)).fetchall()


def unsent_reissues(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """读者准许过、用掉了，却确证没有办成（没连上、对方明说没办）的补发：（单号、补发号、原来的发送号、第几份）。

    单子这时写着“待派”。它不是普通任务：原来那次可能已经收了费，再发要重新问，不能混在普通任务里跟着“继续”走。
    """
    return conn.execute(
        """
        SELECT o.order_id, a.attempt_id, d.subject AS original, a.part_index, o.split_parts_json
        FROM work_orders o JOIN send_attempts a ON a.order_id = o.order_id
        JOIN decisions d ON d.kind = '补发' AND d.used_for = a.attempt_id
        JOIN send_attempts b ON b.attempt_id = d.subject
        WHERE o.status = 'pending' AND a.outcome IN ('not_accepted', 'connector_unavailable') AND b.outcome = 'uncertain' AND b.is_superseded = 1
          AND NOT EXISTS (SELECT 1 FROM send_attempts n WHERE n.order_id = o.order_id AND n.rowid > a.rowid
                          AND n.outcome NOT IN ('not_accepted', 'connector_unavailable'))
        """).fetchall()


def parts_to_send(registry: ProcessRegistry, order: Any, part_index: int | None) -> tuple[int | None, list[WorkUnit], dict[str, Any], str | None] | None:
    """这张单现在这一步该发什么：第几份、单位、材料、拆分记录改成什么样。材料还没有齐的交回空。首发、再派、补发都从这里取。"""
    spec, split = registry.get(order["process_name"]), order["split_parts_json"]
    if int(order["split_used"]) == 1 and split:
        parts = json.loads(split)
        part_index = int(order["active_part_index"]) if part_index is None else int(part_index)
        raw, parts[part_index]["status"] = parts[part_index]["units"], "in_progress"
        split = json.dumps(parts, ensure_ascii=False)
    else:
        part_index, raw = None, json.loads(order["remaining_units_json" if spec.can_verify_completeness else "target_units_json"])
    made = spec.build_step_wire_payload(int(order["current_step"]), [WorkUnit.from_dict(u) for u in raw],
                                        json.loads(order["step_materials_json"] or "{}"), json.loads(order["step_history_json"] or "[]"))
    return None if made is None else (part_index, *made, split)


def request(registry: ProcessRegistry, order: Any, attempt_id: str, reason: str, units: list[WorkUnit], context: dict[str, Any],
            feedback: str | None) -> ConnectorRequest:
    step, spec = int(order["current_step"]), registry.get(order["process_name"])
    return ConnectorRequest(
        attempt_id=attempt_id, round_no=int(order["round_no"]), order_id=order["order_id"], connector_name=order["connector_name"],
        model_name=order["model_name"], process_name=order["process_name"], attempt_reason=reason, units=units,
        format_instructions=registry.build_format_instructions(order["process_name"], step_no=step), feedback=feedback, step_no=step,
        step_context=context, include_required_markers=not spec.enforce_material_schema)


def items(store: Any, *, now: float | None = None, wait_seconds: float = DEFAULT_CONFIG.uncertain_wait_seconds,
          connector: Any = None, registry: ProcessRegistry = PROCESS_REGISTRY) -> list[dict[str, Any]]:
    """没有回音、还没有交代的每一件。只看，不写，不要钥匙，也不碰网络。connector 不给就照书里点名的那条自己配一个只会算的。"""
    rows = store.conn.execute(
        f"SELECT o.*, a.attempt_id, a.sent_at, a.reserved_max_cost_micros, a.request_payload_json, a.part_index, a.error_detail, a.batch_id {_OPEN} ORDER BY a.sent_at"
    ).fetchall()
    if not rows:
        return []
    now, link, money = time.time() if now is None else now, connector or _reckoner(store), pricing.money(store)
    left, held, open_ = store.recompute_summary()["remaining_micros"], set(kept(store.conn)), set(asked(store.conn))
    old, sums = outdated(store, rows), money_guard.standing(store)  # 一批没有回音就是几百件，账只读一遍
    return [_item(store, registry, row, link, money, left, now - float(row["sent_at"]), wait_seconds, row["attempt_id"] in held, row["attempt_id"] in open_, row["order_id"] in old, sums) for row in rows]


def _item(store: Any, registry: ProcessRegistry, row: Any, link: Any, money: pricing.Money, left: int, age: float, wait: float, held: bool, open_: bool, old: bool,
          sums: money_guard.Sum | None) -> dict[str, Any]:
    """old 是点头以后书又改过的改书单子。held 是读者说先留着的，open_ 是问过以后还没有（重新）准许的：换走型号又换回来，码会碰巧一样，先前那次准许也不能跟着回来。"""
    attempt_id, reserved, ready = row["attempt_id"], int(row["reserved_max_cost_micros"]), age >= wait
    asks = link is not None and link.reissue_question(reserved, "") is not None
    again, why, bound = _again(store, registry, row, link, attempt_id)
    if row["single_send"]:
        why = "这一件限定只发送一次，不能补发"
    elif int(row["reissue_used"]):
        why = "补发的机会已经用过了"
    elif old:
        why = "核对以后书又改过，补发的建议不能采用，不能补发"
    elif not asks:
        why = "这条连接会自动查清，不需要处理"
    elif not ready:
        why = f"还在等，最多再等 {max(1, round(wait - age))} 秒"
    elif why is None and (moved := place.words(store)):
        why = moved
    elif why is None and again > left:
        why = f"剩余额度 {money.words(max(left, 0))}，不够再预留 {money.words(again)}；要补发请先提高上限"
    elif why is None and bound is not None and (dear := money_guard.gate(store, row["model_name"], link, bound, seen=sums)).why:
        why = "金额保护的剩余金额不够这一件，要补发请先提高金额" if dear.short else dear.why
    can, code = why is None, token(store, attempt_id, model=row["model_name"], reserved=reserved, again=again)
    said_yes = consent(store.conn, attempt_id)
    granted = said_yes is not None and said_yes.token == code and not held and not open_ and not old
    choice = "kept" if held else "approved" if granted else "stale" if said_yes is not None else "none"
    may = ready and asks  # 没等到头、连接会自己查清的，都还轮不到读者定
    over = bool(row["single_send"]) or int(row["reissue_used"]) == 1  # 不能再补发了，等到头自己记没办成，不催
    actions = [name for name, on in (("keep_waiting", may and not over and choice in ("none", "stale")), ("decline_reissue", may), ("reissue", can and not granted)) if on]
    words = (f"服务商可能已经计费，预留 {money.words(reserved)}。不会自动重发。"
             + (f"批准补发另外预留 {money.words(again)}，两次可能都收费。" if can else f"{why}。"))
    return {"attempt": attempt_id, "batch": row["batch_id"], "order": row["order_id"], "process": row["process_name"], "label": registry.get(row["process_name"]).display_name,
            "units": [u["unit_id"] for u in json.loads(row["target_units_json"])], "model": row["model_name"], "sent_at": float(row["sent_at"]),
            "age_seconds": age, "ready": ready, "reserved": reserved, "again": again, "can_reissue": can, "can_decline": ready and asks,
            "choice": choice, "prompt": may and not over and choice in ("none", "stale"), "actions": actions, **told(store, attempt_id),
            "granted": granted, "asks": asks, "why_not": why or "", "words": words, "detail": row["error_detail"] or "",
            "token": code}


def told(store: Any, attempt_id: str) -> dict[str, Any]:
    """这一次发送现在的账、传输经过和一行可以拷走的话。哪一样没有记下就是空，不拿零顶，也不拿本地发送号冒充对方的编号。"""
    row = store.conn.execute(
        "SELECT a.*, (SELECT detail_json FROM order_events e WHERE e.attempt_id = a.attempt_id AND e.event_type = ? ORDER BY e.event_id DESC LIMIT 1) AS wire "
        "FROM send_attempts a WHERE a.attempt_id = ?", (api_pace.WIRE, attempt_id)).fetchone()
    if row is None:
        raise ValueError("这本书里没有这一次发送")
    seen, state, money = json.loads(row["wire"] or "{}"), row["accounting_state"], pricing.money(store)
    stage, kind = seen.get("stage"), seen.get("kind")
    reserved, actual = int(row["reserved_max_cost_micros"]), None if state in ("reserved", "uncertain_charged") else int(row["actual_cost_micros"] or 0)
    basis = {"reserved": "还在外面，照发出以前算的最高数占着", "uncertain_charged": "可能送到了，没有可靠的回件，占额保留",
             "settled": "受理了，用量缺了或者对不上，按最高的暂记" if row["cost_estimated"] else "照回件报的用量结清",
             "released": {"connect": "没有连上，确证没有发出去，占额放掉", "begin": "请求头没有写完，正文没有送出去，占额放掉",
                          "check": "对方明说没有办，占额放掉"}.get(stage or "", "确证没有办，占额放掉")}[state]
    facts = {"attempt": attempt_id, "service_id": seen.get("service_id"), "service_id_from": seen.get("service_id_from"), "stage": stage, "kind": kind,
             "write_failed": seen.get("write_failed"), "elapsed_ms": seen.get("elapsed_ms"), "status": seen.get("status"), "declared": seen.get("declared"),
             "received": seen.get("received"), "account": state, "outcome": row["outcome"], "superseded": bool(row["is_superseded"]),
             "reserved": reserved, "actual": actual, "estimated": bool(row["cost_estimated"]), "basis": basis}
    got = "收了多少未知" if stage is None else "没有收到正文" if facts["received"] is None else \
        (f"声明 {facts['declared']} B" if facts["declared"] is not None else "没有声明长度") + f"，收到 {facts['received']} B"
    copy = "｜".join([f"本地 {attempt_id}", f"服务编号 {facts['service_id']}" if facts["service_id"] else "服务编号未知",
                     "断在哪里未知" if stage is None else "收齐" if kind == "ok" else deepseek.STAGES[stage] + deepseek.KINDS[kind],
                     "耗时未知" if facts["elapsed_ms"] is None else f"{facts['elapsed_ms']} ms", got, f"预留 {money.words(reserved)}",
                     "实际费用未知" if actual is None else "没有占用" if state == "released" else
                     f"{'按最高暂记' if row['cost_estimated'] else '实记'} {money.words(actual)}"])
    return {"account": state, "facts": facts, "copy": copy}


def closed(store: Any, *, registry: ProcessRegistry = PROCESS_REGISTRY) -> list[dict[str, Any]]:
    """曾经没有回音、现在不用再定的：不补发的、已经另发一次的、回件晚到结清的。只供回查，什么也做不了。"""
    out = []
    for row in store.conn.execute(
            f"""
            SELECT a.*, o.process_name, o.target_units_json, o.status AS order_status, o.failure_reason,
                   (SELECT used_for FROM decisions WHERE kind = '补发' AND subject = a.attempt_id AND used_at IS NOT NULL ORDER BY decision_id DESC LIMIT 1) AS successor,
                   EXISTS (SELECT 1 FROM decisions WHERE kind = '不补发' AND subject = a.attempt_id) AS declined
            FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id
            WHERE EXISTS (SELECT 1 FROM order_events e WHERE e.attempt_id = a.attempt_id AND e.event_type = 'attempt_uncertain')
              AND a.attempt_id NOT IN (SELECT a.attempt_id {_OPEN}) ORDER BY a.sent_at
            """).fetchall():
        out.append({"attempt": row["attempt_id"], "order": row["order_id"], "process": row["process_name"], "label": registry.get(row["process_name"]).display_name,
                    "units": [u["unit_id"] for u in json.loads(row["target_units_json"])], "model": row["model_name"], "sent_at": float(row["sent_at"]),
                    "choice": "declined" if row["declined"] else "used" if row["successor"] else "none", "successor": row["successor"],
                    "order_status": row["order_status"], "failure_reason": row["failure_reason"], "prompt": False, "actions": [],
                    "reserved": int(row["reserved_max_cost_micros"]), **told(store, row["attempt_id"])})
    return out


TALLY = ("done", "out", "ready", "approved", "to_decide", "kept", "waiting", "failed")


def tally(store: Any, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """每一轮的单子各在哪一格，一张单只算一格，八格加起来就是 total；作废的不算。found 是 items() 刚交回的那一份。

    done 办完、out 在外、ready 点继续就轮得到、approved 准许过补发还没发、to_decide 等读者定、kept 先留着、
    waiting 还没等到头或者不能再补发、failed 没办成。没了结的几格另给单号，和 items、go_on_list 里的 order 是同一个号。
    数的是单子，不是页，也不是发送次数；还没开出来的单子不在里面。
    """
    of = {"completed": "done", "in_progress": "out", "pending": "ready", "failed": "failed"}
    back = {r["order_id"] for r in unsent_reissues(store.conn)}
    seen: dict[str, set[str]] = {}
    for i in found:
        seen.setdefault(i["order"], set()).add("to_decide" if i["prompt"] else i["choice"] if i["choice"] in ("kept", "approved") else "waiting")
    rounds: dict[int, dict[str, Any]] = {}
    for order, number, status in store.conn.execute(f"SELECT order_id, round_no, status FROM work_orders WHERE status != 'voided' AND NOT {NOT_YET_DUE} ORDER BY round_no, created_at, order_id"):
        if status == "uncertain":  # 拆成几份的单子可能有几份都不明：最要紧的那一样说了算
            where = next(k for k in ("to_decide", "waiting", "kept", "approved") if k in seen.get(order, {"waiting"}))
        else:
            where = "to_decide" if order in back else of[status]
        row = rounds.setdefault(int(number), {"round": int(number), "total": 0, "counts": dict.fromkeys(TALLY, 0), "orders": {}})
        row["total"] += 1
        row["counts"][where] += 1
        if where != "done":
            row["orders"].setdefault(where, []).append(order)
    return list(rounds.values())


def _again(store: Any, registry: ProcessRegistry, row: Any, link: Any, old: str | None) -> tuple[int, str | None, Any]:
    """这一件要另占多少，照真要发的那一份算；算不出、装不下的说为什么。真连接的另交回输入、输出各自的上界。old 是补发接替的那一次，普通的没有。"""
    has = row.keys()
    made = parts_to_send(registry, row, None if old is None else row["part_index" if "part_index" in has else "uncertain_part_index"])
    if made is None:
        return 0, "这一步的材料还没有齐", None
    _, units, context, _ = made
    if row["process_name"] == "overview":
        from . import casebook

        context, _ = casebook.last_look(store, row["order_id"], context)
    reason = row["next_attempt_reason"] if old is None else "reissue"
    feedback = None if old is None else json.loads(row["request_payload_json" if "request_payload_json" in has else "uncertain_request"]).get("feedback")
    if feedback is None and reason != "initial":
        feedback = row["pending_feedback"]
    try:
        bound = None if link is None else link.measure(request(registry, row, "", reason, units, context, feedback))
    except CannotSend as exc:
        return 0, f"现在发不出去：{exc}", None
    if bound is not None:
        return bound.cost_micros, None, bound
    costs = json.loads(row["step_max_costs_json"]) if row["step_max_costs_json"] else []
    step = int(row["current_step"])
    return int(costs[step - 1] if step <= len(costs) else row["max_cost_micros"]), None, None


def go_on_list(store: Any, *, now: float | None = None, wait_seconds: float = DEFAULT_CONFIG.uncertain_wait_seconds,
               most_out: int = DEFAULT_CONFIG.max_in_flight_orders, connector: Any = None, registry: ProcessRegistry = PROCESS_REGISTRY,
               cap: int | None = None) -> dict[str, Any]:
    """点继续以后，眼下这些单子里哪几件会发：普通的、准许过的补发分开列。只看，不写，不要钥匙，不发，也不用掉准许。

    cap 是打算同时提到的上限：照提了以后的样子列，码也跟着它走；上限本身不在这里改。

    筛法、次序、各道闸都和 claim_next_attempt 用同一份；差别只在这里不占额，所以一路办下去的钱只能给最坏的合计。
    往后照流程还会生出多少件，现在说不出，不猜。钥匙、对方的额度、网络通不通，也要真发时才知道。
    """
    now, link, money, conn = time.time() if now is None else now, connector or _reckoner(store), pricing.money(store), store.conn
    round_no, found = active_round(conn), items(store, now=now, wait_seconds=wait_seconds, connector=connector, registry=registry)
    back = {r["order_id"] for r in unsent_reissues(conn)}  # 真去领活的那一刻会退回等读者定，不算普通的
    known = {i["attempt"]: i for i in found}
    again = [] if round_no is None else [r for r in reissue_rows(conn, round_no, now, wait_seconds)
                                         if (i := known[r["uncertain_attempt_id"]])["granted"] or not i["asks"]]
    gone = outdated(store, conn.execute("SELECT order_id, process_name FROM work_orders WHERE status = 'pending'").fetchall())  # 书又改过的查错、牵连，一开工就作废
    sorting = None if round_no is None else batches.sort_out(store, round_no, None)
    undecided = sorting.undecided if sorting else set()  # 整批没有结果、等读者定的：光点继续不会发
    by_batch = (sorting.hold - undecided) if sorting else set()  # 这几件走批处理；探路的、零星的不在里面
    plain = [] if round_no is None else [r for r in pending_rows(conn, round_no, None) if r["order_id"] not in back | gone | undecided]
    guard = money_guard.current(store) if link is not None else None
    blocked = place.words(store) or ""
    if not blocked and link is not None and deepseek.broken_ceiling(store, link.name):
        blocked = "先前有一件的用量超过了发送前计算的最高数，这本书不再向外发送"
    lines, models = [], {}  # 型号 → （价，金额保护说的话，保护里还剩几纳元）
    for row, old in [(r, r["uncertain_attempt_id"]) for r in again] + [(r, None) for r in plain]:
        to_send = parts_to_send(registry, row, row["uncertain_part_index"] if old else None)
        if to_send is None:
            continue  # 后补的材料还没到，闸也是跳过它
        model, batch = row["model_name"], row["order_id"] in by_batch
        hold, cannot, bound = _again(store, registry, row, link, old)
        if batch and not cannot and link is not None:
            cannot = link.batch_why_not(row["model_name"])
        if (model, batch) not in models:  # 过钱那道闸要重读整本账：同一个型号只问头一件，钱够不够往下按合计说
            stale = link.refuses(model) if link is not None and not cannot else ""  # 和真去领活一个次序：先看资料、价、缓存条件变没变，再看钱
            dear = money_guard.gate(store, model, link, bound, batch=batch) if link is not None and not (cannot or stale) else money_guard.Verdict()
            rates = (guard or {"rates": {}})["rates"].get(model) or (link.rates(model) if link is not None else None)
            models[model, batch] = connections.batch_price(rates) if batch else rates, stale or ("金额保护的剩余金额不够这一件" if dear.short else dear.why), \
                dear.detail["cap_nano"] - dear.detail["spent_nano"] - dear.detail["held_nano"] if dear.detail else None
        rates, dear_why, _ = models[model, batch]
        nano = money_guard.worst(rates, bound.input_tokens, bound.output_tokens) if bound is not None and money_guard.full(rates) else None
        lines.append({"order": row["order_id"], "process": row["process_name"], "label": registry.get(row["process_name"]).display_name,
                      "units": [u.unit_id for u in to_send[1]], "model": model, "hold": hold, "money": money_guard.text(nano),
                      "currency": None if nano is None else money_guard.currency_of(rates), "way": "批处理" if batch else "即时",
                      **({"attempt": old, "old_reserved": int(row["uncertain_reserved"])} if old else {}),
                      "_nano": nano, "_why": commission.refusal(store, row["process_name"], [u.unit_id for u in to_send[1]], to_send[2])
                      or commission.model_refusal(store, model) or cannot or dear_why or ""})
    cap = store.get_book_meta()["budget_limit_micros"] if cap is None else cap
    left = cap - store.recompute_summary()["committed_micros"]
    stuck = conn.execute(f"SELECT COUNT(*) FROM work_orders WHERE status IN ('in_progress', 'uncertain') AND NOT {batches.IS_OUT}").fetchone()[0] + len(back) - len(again)
    for n, line in enumerate(lines):  # 领活是一件件往下领的：哪一件过不了闸，书就停在它那里，后面的也不发
        why = blocked or line["_why"] or ("" if n or line["hold"] <= left else f"剩余额度 {money.words(max(left, 0))}，不够预留 {money.words(line['hold'])}")
        if not why and "attempt" not in line and stuck >= most_out:
            why = f"同时在途至多 {most_out} 件，都被未收到有效响应的占用，要先逐件决定"
        if why:
            lines, blocked = lines[:n], why
            break
    ordinary, reissue = [x for x in lines if "attempt" not in x], [x for x in lines if "attempt" in x]
    hold, unpriced = sum(x["hold"] for x in lines), sum(x["money"] is None for x in lines)
    sums: dict[str, int] = {}
    for x in lines:
        nano, _ = x.pop("_nano"), x.pop("_why")
        if nano is not None:
            sums[x["currency"]] = sums.get(x["currency"], 0) + nano
    spare = min((m[2] for m in models.values() if m[2] is not None), default=None)
    going = {x["attempt"] for x in reissue}
    later = int(conn.execute(f"SELECT COUNT(*) FROM work_orders WHERE status = 'pending' AND NOT {NOT_YET_DUE}").fetchone()[0]) - len(back | gone | undecided) - len(ordinary)
    code = commission.token_of({**decisions.identity(store), **commission.stops(store), "单子": "继续清单", "上限": cap,
                                "件": [[x["order"], x.get("attempt", ""), x["model"], x["hold"], x["units"], *(["批处理"] if x["way"] == "批处理" else [])] for x in lines], **money_guard.mark(store)})
    return {"ordinary": ordinary, "reissue": reissue, "by_batch": sum(x["way"] == "批处理" for x in lines), "undecided": len(undecided), "counts": {"ordinary": len(ordinary), "reissue": len(reissue)}, "waiting": [i["attempt"] for i in found if i["attempt"] not in going],
            "hold": hold, "left": left, "cap": cap, "may_run_short": hold > left or (spare is not None and sum(sums.values()) > spare), "money": {k: money_guard.text(n) for k, n in sums.items()}, "money_unknown": unpriced,
            "old_reserved": sum(x["old_reserved"] for x in reissue), "later": later, "later_new": None, "blocked": blocked, "token": code,
            "words": _list_words(money, ordinary, reissue, hold, later, blocked, sum(x["way"] == "批处理" for x in lines), len(undecided))}


def _list_words(money: pricing.Money, ordinary: list[Any], reissue: list[Any], hold: int, later: int, blocked: str, by_batch: int = 0, undecided: int = 0) -> str:
    said = [f"这次会发送普通任务 {len(ordinary)} 件、已批准的补发 {len(reissue)} 件，最多另外预留 {money.words(hold)}" if ordinary or reissue else "现在没有可以发送的件"]
    if by_batch:
        said.append(f"其中 {by_batch} 件用批处理：先即时办理一件试探，再整批提交")
    if undecided:
        said.append(f"另有 {undecided} 件整批没有结果，要先由你决定，这次不会发送")
    if reissue:
        said.append(f"补发的 {len(reissue)} 件，原预留 {money.words(sum(x['old_reserved'] for x in reissue))} 仍保留，两次可能都收费")
    if later:
        said.append(f"另有 {later} 件已经安排、还没有轮到")
    if blocked:
        said.append(f"到这里会停下：{blocked}")
    return "；".join(said) + "。之后还会生成多少件，现在无法确定。"


def upcoming(store: Any, *, registry: ProcessRegistry = PROCESS_REGISTRY) -> dict[str, Any] | None:
    """下一件要发的：交给谁、输入输出的上界各多少，照真要发的那一份量。没有等着的、量不出的交回空。只看，不写，不要钥匙。

    只说头一件，不代表点一次继续会发的全部；全部的见 go_on_list。准许过的补发排在普通的前头，和领活一个次序。
    """
    conn = store.conn
    round_no = active_round(conn)
    if round_no is None or (link := _reckoner(store)) is None:
        return None
    old = next((i["attempt"] for i in items(store, connector=link, registry=registry) if i["granted"]), None) if agreed(conn) else None
    back = {r["order_id"] for r in unsent_reissues(conn)}
    row = next((r for r in reissue_rows(conn, round_no, time.time(), 0.0) if r["uncertain_attempt_id"] == old) if old
               else (r for r in pending_rows(conn, round_no, None) if r["order_id"] not in back and r["batch_hold"] is None), None)
    if row is None:
        return None
    _, why, bound = _again(store, registry, row, link, old)
    if why or bound is None:
        return None
    return {"order": row["order_id"], "label": registry.get(row["process_name"]).display_name, "model": row["model_name"],
            "input": bound.input_tokens, "output": bound.output_tokens, "total": bound.cost_micros}


def changed(store: Any) -> list[dict[str, Any]]:
    """现在的派单里，哪几个型号签过的资料、价、缓存条件已经不作数，下一件会停。和领活、和继续清单问的是同一套核查。"""
    from . import plan as plans

    plan, link = plans.current(store), _reckoner(store)
    if plan is None or link is None:
        return []
    guard, out = money_guard.current(store), []
    for ref in dict.fromkeys(r for r in (plan["default"], *plan["processes"].values(), plan["second"]) if r):
        words = [w for w in (link.refuses(ref), "" if guard is None else money_guard.outdated(guard, ref, link)) if w]
        if words:
            out.append({"model": ref, "words": words})
    return out


def _reckoner(store: Any) -> Any:
    """只用来算占额的连接：没有钥匙，也不发。样书的假连接会自己查清，用不着。"""
    from . import api_connector, plan

    name = store.get_book_meta()["selected_connector_name"]
    made = api_connector.ApiConnector(key=lambda fact: None, services=plan.services, rates=connections.rates) if name == pricing.API else None
    if made is not None:
        made.bind_book(store)
    return made
