"""沿用一次已经收下的回件：先核两边要发的东西是不是一字不差，差一样都不沿用。

比的是真要发给模型的那一份：单位、材料、先前各步、图的校验值和次序、工序、连接、型号引用、服务说明（地址、协议、容量）、
格式说明全文、毛病说明。来源还得是有效的完整回件：自己那张单子没有作废、没有记没办成，回件没拒答、没截断、照现在的登记处再验一遍仍然合格。

这里只核、只取，不写库。写库和建单在 dispatch，同一个事务。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .connector import ConnectorRequest, ConnectorResponse
from .registry import ProcessRegistry, ProcessSpec, WorkUnit
from .storage import OriginalIntegrityError


class ReuseMismatch(Exception):
    """和来源那一次不全等，或者来源不是有效的完整回件。调用方改为照常全办。"""


@dataclass(frozen=True)
class Source:
    """核过的来源：那一次发送、它的回件，和照登记处重新验出来的成果。"""

    attempt: Any
    order: Any
    response: ConnectorResponse
    parsed: Any
    units: list[WorkUnit]
    images: list[list[str]]
    history: list[dict[str, Any]]

    def record(self, kind: str) -> dict[str, Any]:
        return {"kind": kind, "source_attempt_id": self.attempt["attempt_id"], "source_order_id": self.order["order_id"],
                "step_no": int(self.attempt["step_no"]), "images": self.images}


def check(store: Any, conn: Any, registry: ProcessRegistry, connector: Any, *, process_name: str, connector_name: str, model_name: str,
          units: list[WorkUnit], materials: dict[str, Any], source_attempt_id: str, source_order_id: str | None = None,
          whole: bool) -> Source:
    """在调用者的事务里核。whole 是整件沿用；不然只沿用第一步的观察。"""
    if process_name == "overview":
        raise ReuseMismatch("通书带不带旧案要在发出的当时核，不沿用")
    att = conn.execute("SELECT * FROM send_attempts WHERE attempt_id = ?", (source_attempt_id,)).fetchone()
    if att is None or (source_order_id is not None and att["order_id"] != source_order_id):
        raise ReuseMismatch("没有这一次发送，或者它不是那张单子发的")
    order = conn.execute("SELECT * FROM work_orders WHERE order_id = ?", (att["order_id"],)).fetchone()
    if order["status"] in ("voided", "failed") or (whole and order["status"] != "completed"):
        raise ReuseMismatch(f"来源那张单子是“{order['status']}”，不算有效的完整回件")
    if att["outcome"] != "processed" or att["accounting_state"] != "settled" or int(att["response_processed"]) != 1:
        raise ReuseMismatch("来源那一次没有收下有效回件")
    spec, step = registry.get(process_name), int(att["step_no"])
    if not whole and step != 1:
        raise ReuseMismatch("只有第一步的观察能这样沿用")

    history = [h for h in json.loads(order["step_history_json"] or "[]") if h["step_no"] < step]
    if [h["step_no"] for h in history] != list(range(1, step)):
        raise ReuseMismatch("来源那一次以前各步的记录不全")
    images: list[list[str]] = []
    for at, attempt in [*((h["step_no"], _attempt(conn, h["attempt_id"])) for h in history), (step, att)]:
        images = _same_request(store, conn, registry, spec, connector, at, attempt, history[:at - 1], units, materials,
                               process_name, connector_name, model_name, whole)

    payload = json.loads(att["request_payload_json"])
    response = ConnectorResponse.from_dict(json.loads(att["raw_response_json"]))
    sent = [WorkUnit.from_dict(u) for u in json.loads(att["sent_units_json"])]
    parsed = registry.validate_response(process_name, response.raw_text, sent, truncated=response.truncated, step_no=step,
                                        step_context=payload.get("step_context") or {})
    if response.status != "ok" or response.refused or response.truncated or not parsed.is_complete_format \
            or parsed.conflicting_ids or parsed.out_of_scope_ids:
        raise ReuseMismatch("来源那一次的回件不完整、不合格")
    if parsed.is_intermediate_step == whole:
        raise ReuseMismatch("来源那一次不是这一步该交的东西")
    if not whole and not any(h["attempt_id"] == source_attempt_id for h in json.loads(order["step_history_json"] or "[]")):
        raise ReuseMismatch("来源那一次的观察没有被它自己的单子采用")
    return Source(att, order, response, parsed, sent, images, history)


def _attempt(conn: Any, attempt_id: str) -> Any:
    row = conn.execute("SELECT * FROM send_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise ReuseMismatch("来源先前那一步的发送记录找不到了")
    return row


def _same_request(store: Any, conn: Any, registry: ProcessRegistry, spec: ProcessSpec, connector: Any, step: int, att: Any,
                  history: list[dict[str, Any]], units: list[WorkUnit], materials: dict[str, Any],
                  process_name: str, connector_name: str, model_name: str, whole: bool) -> list[list[str]]:
    """现在要发的和当时发的逐项比。交回这一步用到的图：[图号, 校验值]，照点到的先后。"""
    made = spec.build_step_wire_payload(step, units, materials, history)
    if made is None:
        raise ReuseMismatch(f"第 {step} 步的材料还没有齐，比不出一样不一样")
    wire_units, context = made
    now = ConnectorRequest(
        attempt_id="", order_id="", connector_name=connector_name, model_name=model_name, process_name=process_name,
        attempt_reason="", units=wire_units, format_instructions=registry.build_format_instructions(process_name, step_no=step),
        step_no=step, step_context=context, include_required_markers=not spec.enforce_material_schema).to_payload_dict()
    then = json.loads(att["request_payload_json"])
    if whole:  # 试译和翻译对模型自称同一道，说的话一字不差：整件沿用时比自称的那个名字，落库照新单的工序
        now, then = ({**p, "process_name": _said_as(registry, p["process_name"])} for p in (now, then))
    for key, what in (("process_name", "工序"), ("connector_name", "连接"), ("model_name", "型号"), ("step_no", "步次"),
                      ("format_instructions", "格式说明"), ("feedback", "毛病说明"), ("units", "办理单位"), ("step_context", "材料")):
        if _plain(now[key]) != _plain(then.get(key)):
            raise ReuseMismatch(f"第 {step} 步的{what}和来源那一次不一样")

    row = conn.execute("SELECT detail_json FROM order_events WHERE attempt_id = ? AND event_type = 'gate_passed_and_reserved'",
                       (att["attempt_id"],)).fetchone()
    served = connector.service(model_name)
    if row is None or json.loads(row[0]).get("service") != served:
        raise ReuseMismatch(f"第 {step} 步的服务说明和来源那一次不一样，或者当时没有记下")

    known = {r[0]: r[1] for r in conn.execute("SELECT original_id, sha256 FROM originals")}
    basis = json.loads(conn.execute("SELECT basis_versions_json FROM work_orders WHERE order_id = ?", (att["order_id"],)).fetchone()[0])
    images = [[i, known[i]] for i in dict.fromkeys(_strings(context)) if i in known]
    for image_id, sha in images:
        if basis.get("originals", {}).get(image_id, sha) != sha:
            raise ReuseMismatch(f"图 {image_id} 和来源那一次看的不是同一张")
        try:
            store.read_original_bytes(image_id)  # 自带校验值核对
        except (OriginalIntegrityError, OSError) as exc:
            raise ReuseMismatch(f"图 {image_id} 坏了或者丢了，核不出一样不一样") from exc
    return images


def _said_as(registry: ProcessRegistry, name: str) -> str:
    return (getattr(registry.get(name), "said_as", None) or (None, name))[1]


def _plain(value: Any) -> str:
    """不管字典里的先后，列表的次序照比。先前各步只比交给模型看的那几样，内部记的发送号不算。"""
    if isinstance(value, dict) and "previous_steps" in value:
        value = {**value, "previous_steps": [{k: s.get(k) for k in ("step_no", "payload")} for s in value["previous_steps"]]}
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    children = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else ()
    return [s for v in children for s in _strings(v)]
