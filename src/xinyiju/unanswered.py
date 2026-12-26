"""发出去以后没有回音的那几件：逐件列出占着多少、再付一次要另占多少，和读者点头要用的码。

一条准许只管一个发送号，用一次就没。码绑住哪本书、哪个副本、哪一次发送、交给哪个型号、已经占多少、再占多少、停过几次；
有一样变了，看过的就不算，要重新看、重新点。这里只算、只看；真发的那一刻，占额的同一个事务里照同一个 token() 再核一遍。
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from . import commission, connections, decisions, money_guard, place, pricing
from .config import DEFAULT_CONFIG
from .connector import CannotSend, ConnectorRequest
from .registry import PROCESS_REGISTRY, ProcessRegistry, WorkUnit

ASKED = ("gate_blocked_uncertain", "uncertain_needs_reader")  # 问过读者：头一种连带停了全书，后一种别的照办
AGREED = "reissue_agreed"
_OPEN = """
    FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id
    WHERE a.outcome = 'uncertain' AND a.is_superseded = 0 AND o.status = 'uncertain'
"""
_READY_TO_PAY = "EXISTS (SELECT 1 FROM decisions WHERE kind = '补发' AND subject = a.attempt_id AND used_at IS NULL)"
_LAST = "COALESCE((SELECT MAX(event_id) FROM order_events WHERE attempt_id = a.attempt_id AND event_type IN ({})), 0)"
_LAST_ASKED, _LAST_AGREED = _LAST.format(", ".join(f"'{e}'" for e in ASKED)), _LAST.format(f"'{AGREED}'")


def asked(conn: sqlite3.Connection) -> list[str]:
    """问过读者、还等着他定的发送号。点了继续不算定；点过又作了废（停过、换过型号、发前取消）的照样等着他。"""
    return [r[0] for r in conn.execute(
        f"SELECT a.attempt_id {_OPEN} AND o.reissue_used = 0 AND o.single_send = 0 AND {_LAST_ASKED} > 0 "
        f"AND NOT ({_LAST_AGREED} > {_LAST_ASKED} AND {_READY_TO_PAY}) ORDER BY a.sent_at")]


def agreed(conn: sqlite3.Connection) -> list[str]:
    """读者点过再付一次、还没有发出去的。"""
    return [r[0] for r in conn.execute(
        f"SELECT a.attempt_id {_OPEN} AND o.reissue_used = 0 AND o.single_send = 0 AND {_LAST_AGREED} > {_LAST_ASKED} "
        f"AND {_READY_TO_PAY} ORDER BY a.sent_at")]


def token(store: Any, attempt_id: str, *, model: str, reserved: int, again: int) -> str:
    return commission.token_of({**decisions.identity(store), **commission.stops(store), "单子": decisions.REISSUE,
                                "发送号": attempt_id, "型号": model, "已占": reserved, "再占": again, **money_guard.mark(store)})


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
        f"SELECT o.*, a.attempt_id, a.sent_at, a.reserved_max_cost_micros, a.request_payload_json, a.part_index, a.error_detail {_OPEN} ORDER BY a.sent_at"
    ).fetchall()
    if not rows:
        return []
    now, link, money = time.time() if now is None else now, connector or _reckoner(store), pricing.money(store)
    left = store.recompute_summary()["remaining_micros"]
    return [_item(store, registry, row, link, money, left, now - float(row["sent_at"]), wait_seconds) for row in rows]


def _item(store: Any, registry: ProcessRegistry, row: Any, link: Any, money: pricing.Money, left: int, age: float, wait: float) -> dict[str, Any]:
    attempt_id, reserved, ready = row["attempt_id"], int(row["reserved_max_cost_micros"]), age >= wait
    asks = link is not None and link.reissue_question(reserved, "") is not None
    again, why, bound = _again(store, registry, row, link)
    if row["single_send"]:
        why = "这一件说好只发一次，不能再付一次补发"
    elif int(row["reissue_used"]):
        why = "补发的机会已经用过了"
    elif not asks:
        why = "这条连接会自己查清，不用你定"
    elif not ready:
        why = f"还在等，最多再等 {max(1, round(wait - age))} 秒"
    elif why is None and (moved := place.words(store)):
        why = moved
    elif why is None and again > left:
        why = f"还能占用 {money.words(max(left, 0))}，不够再占 {money.words(again)}；要补发得先加上限"
    elif why is None and bound is not None and (dear := money_guard.gate(store, row["model_name"], link, bound)).why:
        why = "金额保护里剩的钱不够再占这一件，要补发得先加金额" if dear.short else dear.why
    can, code = why is None, token(store, attempt_id, model=row["model_name"], reserved=reserved, again=again)
    said_yes = decisions.unused(store.conn, decisions.REISSUE, attempt_id)
    words = (f"对方可能已经收费，先保留 {money.words(reserved)}。不会自动再发。"
             + (f"要是同意这一次再付，会另外占 {money.words(again)}，对方两次都收的话就付了两份。" if can else f"{why}。"))
    return {"attempt": attempt_id, "order": row["order_id"], "process": row["process_name"], "label": registry.get(row["process_name"]).display_name,
            "units": [u["unit_id"] for u in json.loads(row["target_units_json"])], "model": row["model_name"], "sent_at": float(row["sent_at"]),
            "age_seconds": age, "ready": ready, "reserved": reserved, "again": again, "can_reissue": can, "can_decline": ready and asks,
            "granted": said_yes is not None and said_yes.token == code, "why_not": why or "", "words": words, "detail": row["error_detail"] or "",
            "token": code}


def _again(store: Any, registry: ProcessRegistry, row: Any, link: Any) -> tuple[int, str | None, Any]:
    """补发要另占多少，照真要发的那一份算；算不出、装不下的说为什么。真连接的另交回输入、输出各自的上界。"""
    made = parts_to_send(registry, row, row["part_index"])
    if made is None:
        return 0, "这一步的材料还没有齐", None
    _, units, context, _ = made
    if row["process_name"] == "overview":
        from . import casebook

        context, _ = casebook.last_look(store, row["order_id"], context)
    feedback = json.loads(row["request_payload_json"]).get("feedback") or row["pending_feedback"]
    try:
        bound = None if link is None else link.measure(request(registry, row, "", "reissue", units, context, feedback))
    except CannotSend as exc:
        return 0, f"现在发不出去：{exc}", None
    if bound is not None:
        return bound.cost_micros, None, bound
    costs = json.loads(row["step_max_costs_json"]) if row["step_max_costs_json"] else []
    step = int(row["current_step"])
    return int(costs[step - 1] if step <= len(costs) else row["max_cost_micros"]), None, None


def upcoming(store: Any, *, registry: ProcessRegistry = PROCESS_REGISTRY) -> dict[str, Any] | None:
    """开好了单、下一件要发的：交给谁、输入输出的上界各多少，照真要发的那一份量。没有等着的、量不出的交回空。只看，不写，不要钥匙。"""
    row = store.conn.execute(
        "SELECT * FROM work_orders WHERE status = 'pending' AND round_no = (SELECT MIN(round_no) FROM work_orders "
        "WHERE status NOT IN ('completed', 'failed', 'voided')) ORDER BY created_at, order_id LIMIT 1").fetchone()
    if row is None or (link := _reckoner(store)) is None or (made := parts_to_send(registry, row, None)) is None:
        return None
    _, units, context, _ = made
    if row["process_name"] == "overview":
        from . import casebook

        context, _ = casebook.last_look(store, row["order_id"], context)
    try:
        bound = link.measure(request(registry, row, "", row["next_attempt_reason"], units, context, row["pending_feedback"]))
    except CannotSend:
        return None
    return {"order": row["order_id"], "label": registry.get(row["process_name"]).display_name, "model": row["model_name"],
            "input": bound.input_tokens, "output": bound.output_tokens, "total": bound.cost_micros}


def _reckoner(store: Any) -> Any:
    """只用来算占额的连接：没有钥匙，也不发。样书的假连接会自己查清，用不着。"""
    from . import api_connector, plan

    name = store.get_book_meta()["selected_connector_name"]
    made = api_connector.ApiConnector(key=lambda fact: None, services=plan.services, rates=connections.rates) if name == pricing.API else None
    if made is not None:
        made.bind_book(store)
    return made
