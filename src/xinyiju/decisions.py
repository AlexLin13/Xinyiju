"""读者的一次性决定：点过哪一张单、准许了哪一件，用没用过。

一条决定只管它写明的那一样（kind＋subject），凭看单子时的码（token）认；用过一次就不能再用，也改不了、删不掉（库里有触发器守着）。
双击、旧标签页、重启以后再来的同一条，交回原来那一条，不另添一条准许。码由调用的人照 identity() 和当时的全部依据算，
所以换了书、换了副本、停过、账变过的旧码都对不上。

这里只管记和用，不判准不准：准不准在各自的闸里，和费用是同一个事务。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

# 登记过的几种；别的模块要添先在这里添
TRY_TRANSLATE = "试译"      # subject：试译单号
SIGN = "签单"               # subject：开工单、正式报价等单子的种类；detail 里有停点、选项、上限
REISSUE = "补发"            # subject：结果不明的那一次发送号
DECLINE = "不补发"          # subject：同上
REDO_ANNEX = "补办附项"     # subject：AI 注、导读；detail 里点名哪张单的哪几件
BATCH = "整批去留"          # subject：批号；整批没有结果的再交一批还是改即时。整批没有回音的，准许仍逐件记成补发
KINDS = frozenset({TRY_TRANSLATE, SIGN, REISSUE, DECLINE, REDO_ANNEX, BATCH})


@dataclass(frozen=True)
class Decision:
    number: int
    kind: str
    subject: str
    token: str
    detail: dict[str, Any]
    used_for: str | None  # 空的是还没有用


def identity(store: Any) -> dict[str, Any]:
    """放进每一张单子的依据里：哪本书、哪个副本、第几次激活。同名、同书号的另一份拷贝，码也不一样。"""
    meta = store.get_book_meta()
    return {"书号": meta["book_id"], "副本": meta["copy_id"], "激活": meta["activation"]}


def record(conn: Any, kind: str, subject: str, token: str, detail: dict[str, Any]) -> tuple[Decision, bool]:
    """在调用者的事务里记下一条；早已记过的交回原来那一条和假。"""
    if kind not in KINDS or not subject or not token:
        raise ValueError(f"没有登记过这种决定，或者没写明管哪一样：{kind!r}")
    had = _one(conn, "kind = ? AND subject = ? AND token = ?", (kind, subject, token))
    if had is not None:
        return had, False
    conn.execute("INSERT INTO decisions (kind, subject, token, detail_json, decided_at) VALUES (?, ?, ?, ?, ?)",
                 (kind, subject, token, json.dumps(detail, ensure_ascii=False, sort_keys=True), time.time()))
    made = _one(conn, "kind = ? AND subject = ? AND token = ?", (kind, subject, token))
    assert made is not None
    return made, True


def unused(conn: Any, kind: str, subject: str) -> Decision | None:
    """这一样有没有还没用过的准许；有几条的取最后那一条。"""
    return _one(conn, "kind = ? AND subject = ? AND used_at IS NULL", (kind, subject))


def unused_one(conn: Any, number: int) -> Decision | None:
    """点名的这一条还没用过，就交回它。"""
    return _one(conn, "decision_id = ? AND used_at IS NULL", (number,))


def use(conn: Any, decision: Decision, used_for: str) -> None:
    """用掉。和它准许的那件事（占额、开单）在同一个事务里；用过的再用，库里的触发器报错，整个事务回滚。"""
    done = conn.execute("UPDATE decisions SET used_at = ?, used_for = ? WHERE decision_id = ? AND used_at IS NULL",
                        (time.time(), used_for, decision.number))
    if done.rowcount != 1:
        raise RuntimeError(f"“{decision.kind}”这条准许已经用过了")


def listed(store: Any, kind: str | None = None) -> list[Decision]:
    rows = store.conn.execute("SELECT * FROM decisions WHERE ? IS NULL OR kind = ? ORDER BY decision_id", (kind, kind))
    return [_made(r) for r in rows]


def _one(conn: Any, where: str, params: tuple[Any, ...]) -> Decision | None:
    row = conn.execute(f"SELECT * FROM decisions WHERE {where} ORDER BY decision_id DESC LIMIT 1", params).fetchone()
    return None if row is None else _made(row)


def _made(row: Any) -> Decision:
    return Decision(int(row["decision_id"]), row["kind"], row["subject"], row["token"], json.loads(row["detail_json"]), row["used_for"])
