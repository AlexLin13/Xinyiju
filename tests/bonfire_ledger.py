"""两端对账：产品书库里的发送记录，对模拟服务的收件簿，一件对一件。只读，书库先拷一份再看，不碰原件。

python -m tests.bonfire_ledger <书夹> <模拟服务的实收夹>     对得上退出 0，对不上退出 1，差在哪逐条写明。
按回件号对（msg_off_7、chatcmpl-off-7、off-7 就是服务收到的第 7 件）；没有回件号的（失联、退回、在途）只比件数。
一个服务同时办几本书的，“服务收到、这本书没有认领”的会多出来，照实列，不算错。
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

_DATABASE = "book.sqlite3"


def heard(log: Path) -> dict[int, dict[str, Any]]:
    """收件簿归成一件一行。"""
    out: dict[int, dict[str, Any]] = {}
    for line in (Path(log) / "收件簿.jsonl").read_text(encoding="utf-8").splitlines():
        told = json.loads(line)
        number = told.get("收") or told.get("回") or told.get("号")
        out.setdefault(number, {"号": number, "回了": False}).update({k: v for k, v in told.items() if k not in ("收", "回", "号", "时刻")})
        if "回" in told:
            out[number]["回了"] = True
    return out


def sent(book: Path) -> list[dict[str, Any]]:
    """这本书的发送记录，照先后。"""
    with tempfile.TemporaryDirectory(prefix="ledger_") as folder:
        for name in (_DATABASE, _DATABASE + "-wal"):
            if (Path(book) / name).is_file():
                shutil.copy2(Path(book) / name, Path(folder) / name)
        db = sqlite3.connect(Path(folder) / _DATABASE)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(
                "SELECT a.attempt_id, a.order_id, o.process_name, a.step_no, a.attempt_reason, a.model_name, a.outcome, a.accounting_state,"
                " a.reserved_max_cost_micros AS reserved, a.actual_cost_micros AS actual, a.cost_estimated AS estimated, a.provider_request_id"
                " FROM send_attempts a JOIN work_orders o USING (order_id) ORDER BY a.sent_at, a.attempt_id")]
        finally:
            db.close()


def compare(book: Path, log: Path) -> dict[str, Any]:
    """两边各数一遍，再逐件比。problems 空就是对得上。"""
    ours, theirs, problems, claimed = sent(book), heard(log), [], set()
    # 明说没受理、发前就取消的，也可能到过服务那头；没有回件号的都归这一类，只数个数
    quiet = [r for r in ours if not r["provider_request_id"]]
    for r in ours:
        found = re.search(r"off[-_](\d+)$", r["provider_request_id"] or "")
        if not found:
            continue
        number = int(found.group(1))
        there = theirs.get(number)
        if there is None:
            problems.append(f"{r['attempt_id']} 说收过第 {number} 件，服务没有这一件")
            continue
        if number in claimed:
            problems.append(f"第 {number} 件被认领了两次")
        claimed.add(number)
        if (there["工序"], there["步"]) != (r["process_name"], r["step_no"]):
            problems.append(f"第 {number} 件：服务收的是 {there['工序']}/{there['步']}，账上是 {r['process_name']}/{r['step_no']}")
        if not r["estimated"] and r["actual"] is not None and r["actual"] != (there.get("入") or 0) + (there.get("出") or 0):
            problems.append(f"第 {number} 件：服务报了 {there.get('入')}+{there.get('出')}，账上记 {r['actual']}")
    unclaimed = [t for n, t in theirs.items() if n not in claimed]
    if len(unclaimed) > len(quiet):
        problems.append(f"服务收到、账上没有号的有 {len(unclaimed)} 件，账上没有号的只有 {len(quiet)} 件")
    by: dict[str, int] = {}
    for t in theirs.values():
        by[f"{t['工序']}/{t['步']}"] = by.get(f"{t['工序']}/{t['步']}", 0) + 1
    return {"服务收了几件": len(theirs), "账上发了几件": len(ours), "一件对一件": len(claimed), "服务收到没有回好的": unclaimed,
            "账上没有回件号的": quiet, "服务报的用量合计": sum((t.get("入") or 0) + (t.get("出") or 0) for t in theirs.values()),
            "账上实记合计": sum(r["actual"] or 0 for r in ours if r["accounting_state"] == "settled"),
            "占着没放的": sum(r["reserved"] for r in ours if r["accounting_state"] in ("reserved", "uncertain_charged")),
            "各工序收了几件": dict(sorted(by.items())), "problems": problems}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    told = compare(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(told, ensure_ascii=False, indent=1))
    raise SystemExit(1 if told["problems"] else 0)
