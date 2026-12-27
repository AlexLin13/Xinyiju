"""各家批处理怎样交、怎样查、怎样取、怎样取消。核心只认 connector.BatchLink 那四个动作，一家一个转接，登记在 LINKS 里。

和即时发送同一条规矩：只连服务说明里那个主机，钥匙只进标头，写头以前算没发、写头以后说不清算说不清，不自己重发建批的请求。
对方给的上传地址里带着临时凭据，只在这里用一次，不进书库、不进话里。逐条出错的原话不留：里面可能夹着书稿，只留状态和代码；
整批不收时说的是账户、额度、写法的事，原话截短、抹掉钥匙，摆给读者看。

依据都是各家官方页，2026-12-27 核。Gemini 式、Anthropic 式另照真实服务的实收编过样例；OpenAI 式只有文档，没有真跑过，
凡是只凭文档写的，在它的类说明里逐条列着，真跑以后要核。文档和实收里都没有的状态、种类、错误码一律当认不得，不猜。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from . import api_protocols as protocols
from . import connections, deepseek, readonly
from .connector import BatchHalted, BatchLine, BatchLink, BatchLook, BatchSent
from .credentials import Secret

MOST_RESULT = 512 * 1024 * 1024  # 一批的结果至多读这么多字节
_CHUNK = 1024 * 1024
_BROKEN_SECONDS = 15.0  # 正文写断以后，只看一眼对方有没有先回了话（比如嫌太大），不是等它办事
_TRIES = 3  # 上传断了从头再传几次。上传不建批，不产生费用
_REFUSED = (400, 401, 402, 403, 404, 413, 422)  # 对方明说没收的
# 钱或者上限的事，认得出就照实告诉读者。只拿来说话，不拿来判收没收
_MONEY = {
    # https://developers.openai.com/api/docs/guides/error-codes，写在 error.code
    "credit_balance_exhausted": "账户的余额用完了", "organization_spend_limit_exceeded": "账户到了花费上限", "project_spend_limit_exceeded": "项目到了花费上限",
    "api_key_spend_limit_exceeded": "这个 API 密钥到了花费上限", "organization_usage_limit_exceeded": "账户到了用量上限",
    # https://platform.claude.com/docs/en/api/errors，写在 error.details.error_code
    "enforced_spend_limit_reached": "账户到了每月的花费上限",
}


class Wire:
    """一条连接的钥匙和连法。读用 readonly 那一份；写在这里，一次一条线。"""

    def __init__(self, fact: dict[str, Any], key: Secret, transport: Any, clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> None:
        self.fact, self.clock, self.sleep, self._key, self._transport = fact, clock, sleep, key, transport
        self.root = urlsplit(fact["base"]).path

    def said(self, data: bytes) -> str:
        """整批没收时对方怎样说：是钱、上限的事先点明，后面接它的原话；什么都没说的是空的。"""
        error = _told(data).get("error")
        if not isinstance(error, dict):
            return ""
        more = error.get("details") if isinstance(error.get("details"), dict) else {}
        money = next((_MONEY[c] for c in (error.get("code"), more.get("error_code")) if isinstance(c, str) and c in _MONEY), "")
        words = " ".join(str(error.get("message") or "").split()).replace(self._key.reveal(), "[key]")
        words = words if len(words) <= 300 else words[:300] + "…"
        return "；".join([*([f"{money}，请到服务商平台查看"] if money else []), *([f"服务商原话：{words}"] if words else [])])

    def get(self, path: str) -> readonly.Answer:
        return readonly.get(self.fact, self._key, path, max_bytes=MOST_RESULT, transport=self._transport)

    def post(self, path: str, body: Any, size: int, more: dict[str, str] | None = None, *, wrote: Callable[[], None] = lambda: None) -> tuple[str, int, bytes, dict[str, str]]:
        """body 是一截一截的字节，一共 size 个。交回（结局，状态码，正文，标头）；结局 ok 是收到了回话，unsent 是请求头还没写出去，
        unsure 是请求头写出去以后断的。正文没写完的也算 unsure：对方收到半件会怎样，没有依据，不猜。
        """
        link, begun, whole = None, False, False
        try:
            link = self._transport.open(self.fact)
            link.begin(path, {**protocols.headers(self.fact, self._key.reveal()), **(more or {}), "Content-Length": str(size), "Connection": "close"})
            begun = True
            try:
                for piece in body:
                    link.write(piece)
                whole = True
            except OSError:
                pass  # 对方可能没收完就先回了话，看看它说了什么
            if whole:
                wrote()
            status, data = link.read(deepseek.TOTAL_SECONDS if whole else _BROKEN_SECONDS)
            return "ok", status, data, {str(k).lower(): v for k, v in (getattr(link, "headers", None) or {}).items()}
        except BatchHalted:
            raise
        except Exception as exc:  # noqa: BLE001 - 异常的原话一律不留
            return "unsure" if begun else "unsent", 0, deepseek.KINDS[deepseek.kind_of(exc)].encode(), {}
        finally:
            if link is not None:
                link.close()


def _told(data: bytes) -> dict[str, Any]:
    """读得懂又不自相矛盾的一份 JSON 对象；不是的交回空。"""
    try:
        found = protocols.parse_json(data)
    except (ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) and not protocols.doubled(found) else {}


def _pieces(path: Path, stopped: Callable[[], bool]) -> Iterator[bytes]:
    """一截一截地读，不把整个文件放进内存；每一截问一次书停没停。"""
    with path.open("rb") as f:
        while piece := f.read(_CHUNK):
            if stopped():
                raise BatchHalted
            yield piece


def _lines(path: Path, stopped: Callable[[], bool], change: Callable[[bytes], bytes]) -> Iterator[bytes]:
    """一行一行地读，每行去掉换行、照 change 改过再交出去。"""
    with path.open("rb") as f:
        for line in f:
            if stopped():
                raise BatchHalted
            yield change(line.rstrip(b"\n"))


def _named(value: Any) -> str:
    """对方写的状态、种类：只认短短一个词，别的不留。"""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z_]{0,60}", value) else ""


def _spot(value: Any) -> str | None:
    """能放心接进网址里的编号。"""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,200}", value) else None


def _seconds(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


class _Link(BatchLink):
    """几家一样的几样。"""

    def __init__(self, wire: Wire) -> None:
        self.wire = wire

    def _not_taken(self, got: str, status: int, data: bytes) -> BatchSent:
        """建批没有拿到编号时，是哪一种。限流、忙和说不清的一律当可能收了。"""
        who = self.wire.fact["label"]
        if got == "unsent":
            return BatchSent("unsent", words=f"没有连上 {who}（{data.decode()}），请求没有发出")
        if got == "unsure":
            return BatchSent("unsure", words=f"提交以后连接中断（{data.decode()}），无法确认 {who} 是否收到")
        why = self.wire.said(data)
        if status in _REFUSED and not protocols.refusal_in_doubt(data):
            told = "；".join([*(["账户的余额或者付款有问题"] if status == 402 else []), why or "请核对型号和接口地址，或者改为即时办理"])
            return BatchSent("refused", words=f"{who} 返回状态 {status}：{told}")
        return BatchSent("unsure", words=f"{who} 返回状态 {status}，无法确认是否收到" + (f"：{why}" if why else ""))

    def _cancel(self, path: str, body: bytes = b"") -> str:
        got, status, data, _ = self.wire.post(path, [body] if body else [], len(body))
        if got == "ok" and status == 200:
            return ""
        return f"没有取消成（{f'状态 {status}' if got == 'ok' else data.decode()}），稍后再试"


class GeminiBatch(_Link):
    """Gemini 式：小批直接把请求放在建批的正文里，大批先传一个逐行的文件。批的显示名就是本地编号，查不到编号时翻列表自己比名字。"""

    LIMITS = {"max_items": 100, "max_bytes": 200_000_000}  # 过了 48 小时整批没有结果，一批不做太大；同一轮的几批接连交
    INLINE = 18_000_000  # 直接放在正文里的，对方每批总共收 20 MB
    PAGE = 100
    _STATE = re.compile(r"(?:BATCH|JOB)_STATE_([A-Z_]+)")  # 指南和接口定义里前缀不同，两种都认
    _ENDS = {"SUCCEEDED": "done", "FAILED": "failed", "CANCELLED": "cancelled", "EXPIRED": "expired"}
    _BATCH, _FILE = re.compile(r"batches/[A-Za-z0-9_-]{1,200}"), re.compile(r"files/[A-Za-z0-9_-]{1,200}")
    _COUNTS = {"requestCount": "items", "successfulRequestCount": "done", "failedRequestCount": "failed", "pendingRequestCount": "waiting"}

    @staticmethod
    def line(key: str, body: bytes) -> bytes:
        return b'{"key":' + json.dumps(key).encode("ascii") + b',"request":' + body + b"}\n"

    # --- 交 ---

    def submit(self, batch_id: str, path: Path, count: int, *, go: Any, stopped: Any, wrote: Any) -> BatchSent:
        if path.stat().st_size <= self.INLINE:
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            source: dict[str, Any] = {"requests": {"requests": [{"request": r["request"], "metadata": {"key": r["key"]}} for r in rows]}}
        else:
            name, words = self._upload(batch_id, path, stopped)
            if name is None:
                return BatchSent("unsent", words=words)
            source = {"fileName": name}
        body = json.dumps({"batch": {"displayName": batch_id, "inputConfig": source}}, separators=(",", ":")).encode("ascii")
        if not go():
            return BatchSent("unsent", words="书停了，没有交")
        model = quote(self.wire.fact["model"], safe="")
        got, status, data, _ = self.wire.post(f"{self.wire.root}/models/{model}:batchGenerateContent", [body], len(body), wrote=wrote)
        told = _told(data)
        if got == "ok" and status == 200 and self._BATCH.fullmatch(str(told.get("name"))):
            return BatchSent("submitted", told["name"], self._state(told)[0])
        return self._not_taken(got, status, data)

    def _upload(self, batch_id: str, path: Path, stopped: Callable[[], bool]) -> tuple[str | None, str]:
        """两步：先要一个上传地址，再把整个文件送过去。断了从头再来；还没有建批，怎样断都不产生费用。"""
        size, words = path.stat().st_size, ""
        for turn in range(_TRIES):
            if stopped():
                raise BatchHalted
            if turn:
                self.wire.sleep(2.0 * turn)
            ask = json.dumps({"file": {"displayName": batch_id}}).encode("ascii")
            got, status, data, heard = self.wire.post("/upload" + self.wire.root + "/files", [ask], len(ask), {
                "X-Goog-Upload-Protocol": "resumable", "X-Goog-Upload-Command": "start", "X-Goog-Upload-Header-Content-Length": str(size),
                "X-Goog-Upload-Header-Content-Type": "application/jsonl"})
            if got != "ok" or status != 200:
                words = f"要上传地址没有成（{f'状态 {status}' if got == 'ok' else data.decode()}）"
                if got == "ok" and status in _REFUSED:
                    break
                continue
            to = urlsplit(heard.get("x-goog-upload-url", ""))
            if to.hostname != urlsplit(self.wire.fact["base"]).hostname or not to.path.startswith("/"):
                return None, "返回的上传地址不在同一个主机上，没有上传"
            got, status, data, _ = self.wire.post(to.path + (f"?{to.query}" if to.query else ""), _pieces(path, stopped), size,
                                                  {"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize", "Content-Type": "application/jsonl"})
            file = _told(data).get("file") if got == "ok" and status == 200 else None
            if isinstance(file, dict) and self._FILE.fullmatch(str(file.get("name"))):
                return self._ready(file, stopped)
            words = f"请求文件没有传完（{f'状态 {status}' if got == 'ok' else data.decode()}）"
        return None, words

    def _ready(self, file: dict[str, Any], stopped: Callable[[], bool]) -> tuple[str | None, str]:
        for _ in range(30):
            if file.get("state") in ("ACTIVE", None):
                return file["name"], ""
            if file.get("state") == "FAILED":
                break
            if stopped():
                raise BatchHalted
            self.wire.sleep(2.0)
            got = self.wire.get(f"{self.wire.root}/{file['name']}")
            file = {"name": file["name"], "state": _told(got.body).get("state", "PROCESSING") if got.status == 200 else "PROCESSING"}
        return None, "请求文件上传以后，服务商没有处理成功"

    # --- 问 ---

    def _state(self, op: dict[str, Any]) -> tuple[str, str]:
        """（对方写的状态，结局）。只看状态：取消成功的回应里也带一个错误项。认不得的当作还没有结果。"""
        meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        told = str(meta.get("state") or "")
        found = self._STATE.fullmatch(told)
        return (found.group(1) if found else "")[:40], self._ENDS.get(found.group(1), "") if found else ""

    def look(self, note: Any) -> BatchLook:
        if note["remote_id"]:
            got = self.wire.get(f"{self.wire.root}/{note['remote_id']}")
            if got.status == 404:
                return BatchLook("missing", words="服务商没有这一批的记录")
            op = _told(got.body) if got.status == 200 else {}
            return self._made(op) if op.get("name") == note["remote_id"] else BatchLook("unreachable", words=got.words or f"状态 {got.status}")
        return self._find(note)

    def _find(self, note: Any) -> BatchLook:
        """没有拿到编号的，翻列表比名字。新的在前，翻到比提交早一天以上的就不用再往下；哪一页没问到，都不能说没有。"""
        token, since = "", float(note["submitted_at"] or note["created_at"]) - 86400
        while True:
            got = self.wire.get(f"{self.wire.root}/batches?pageSize={self.PAGE}" + (f"&pageToken={quote(token, safe='')}" if token else ""))
            page = _told(got.body) if got.status == 200 else None
            if page is None or not isinstance(rows := page.get("operations", []), list) or (not page and got.body.strip() != b"{}"):
                return BatchLook("unreachable", words=got.words or f"状态 {got.status}")
            for op in rows:
                meta = op.get("metadata") if isinstance(op, dict) and isinstance(op.get("metadata"), dict) else {}
                if meta.get("displayName") == note["batch_id"] and self._BATCH.fullmatch(str(op.get("name"))):
                    seen = self.look({**{k: note[k] for k in note.keys()}, "remote_id": op["name"]})  # 列表里不带结果，照编号再问一次整份
                    return BatchLook("running", op["name"], self._state(op)[0]) if seen.state == "unreachable" else seen
            made = [t for op in rows if isinstance(op, dict) and (t := _seconds((op.get("metadata") or {}).get("createTime"))) is not None]
            token = page.get("nextPageToken") or ""
            if not token or (made and max(made) < since):
                return BatchLook("missing")

    def _made(self, op: dict[str, Any]) -> BatchLook:
        meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        told, how = self._state(op)
        stats = meta.get("batchStats") if isinstance(meta.get("batchStats"), dict) else {}
        counts = {ours: int(stats[theirs]) for theirs, ours in self._COUNTS.items() if re.fullmatch(r"[0-9]{1,9}", str(stats.get(theirs)))}  # 计数写成字符串
        return BatchLook("ended" if how else "running", op["name"], told, how, counts, {"op": op} if how else {})

    # --- 取 ---

    def results(self, note: Any, look: BatchLook) -> list[BatchLine] | None:
        op = look.where["op"]
        meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        places = [p for p in (op.get("response"), meta.get("output")) if isinstance(p, dict)]
        for place in places:
            inline = place.get("inlinedResponses")
            inline = inline.get("inlinedResponses") if isinstance(inline, dict) else inline
            if isinstance(inline, list):
                return [x for r in inline if isinstance(r, dict) and (x := self._one((r.get("metadata") or {}).get("key"), r)) is not None]
        name = next((p["responsesFile"] for p in places if self._FILE.fullmatch(str(p.get("responsesFile")))), None)
        if name is None:
            if look.how != "done":
                return []
            ended = _seconds(meta.get("endTime"))  # 说办成了，却没有写结果在哪里：刚办完的过一会儿再问
            return [] if ended is not None and self.wire.clock() - ended > 3600 else None
        got = self.wire.get(f"/download{self.wire.root}/{name}:download?alt=media")
        if got.status != 200:
            return None
        lines = [x for x in got.body.splitlines() if x.strip()]
        if not got.whole and len(lines) < int(note["item_count"]):
            return None  # 没收全
        rows = [_told(x) for x in lines]
        return [x for r in rows if (x := self._one(r.get("key"), r)) is not None]

    @staticmethod
    def _one(key: Any, row: dict[str, Any]) -> BatchLine | None:
        """内联的编号在 metadata.key，文件的在顶层 key；对方没有写明出错的件收不收费。"""
        if not isinstance(key, str):
            return None
        if isinstance(row.get("response"), dict):
            return BatchLine(key, "reply", json.dumps(row["response"], ensure_ascii=False).encode("utf-8", "surrogatepass"))
        code = (row["error"] or {}).get("code") if isinstance(row.get("error"), dict) else None
        return BatchLine(key, "failed", words="服务商报告这一项出错" + (f"（代码 {code}）" if type(code) is int else ""))

    # --- 取消 ---

    def cancel(self, note: Any) -> str:
        return self._cancel(f"{self.wire.root}/{note['remote_id']}:cancel", b"{}")


class AnthropicBatch(_Link):
    """Anthropic 式：整批的请求就是建批那一个请求的正文，没有单独的上传。

    批上带不了名称和备注。没拿到编号的，先照创建时刻和条数找候选，等候选结束了读结果里的编号来认；认定以前既不算找到，也不算没有。
    逐条的四种结局都写明了：只有成功的计费，出错、取消、过期的都不收。结果次序是乱的。

    依据：https://platform.claude.com/docs/en/build-with-claude/batch-processing（编号的写法、逐条结局和收费、取消），
    https://platform.claude.com/docs/en/api/messages/batches/list（翻页、新的在前、三种状态）；建批、出错条目、取消、两档缓存用量另有真实回执。
    """

    PAGE = 100
    _SKEW = 900.0  # 两边的钟差出这么多以内都算候选
    _WORDS = {"canceled": "取消以前没有轮到这一项", "expired": "过期以前没有轮到这一项"}

    @staticmethod
    def line(key: str, body: bytes) -> bytes:
        return b'{"custom_id":' + json.dumps(key).encode("ascii") + b',"params":' + body + b"}\n"

    @property
    def _root(self) -> str:
        return self.wire.root + "/messages/batches"

    def submit(self, batch_id: str, path: Path, count: int, *, go: Any, stopped: Any, wrote: Any) -> BatchSent:
        """正文照文件一行一行地送。开始送就送到底，半路书停了也不掐断：掐断了反而说不清对方收没收。"""
        head, tail = b'{"requests":[', b"]}"
        size = len(head) + path.stat().st_size - count + (count - 1) + len(tail)  # 去掉每行的换行，添上中间的逗号

        def body() -> Iterator[bytes]:
            first = True
            yield head
            for line in _lines(path, lambda: False, bytes):
                yield line if first else b"," + line
                first = False
            yield tail

        if not go():
            return BatchSent("unsent", words="书停了，没有交")
        got, status, data, _ = self.wire.post(self._root, body(), size, wrote=wrote)
        told = _told(data)
        if got == "ok" and status == 200 and (number := _spot(told.get("id"))):
            return BatchSent("submitted", number, _named(told.get("processing_status")))
        return self._not_taken(got, status, data)

    def look(self, note: Any) -> BatchLook:
        if not note["remote_id"]:
            return self._find(note)
        got = self.wire.get(f"{self._root}/{note['remote_id']}")
        if got.status == 404:
            return BatchLook("missing", words="服务商没有这一批的记录")
        told = _told(got.body) if got.status == 200 else {}
        return self._made(told) if told.get("id") == note["remote_id"] else BatchLook("unreachable", words=got.words or f"状态 {got.status}")

    @staticmethod
    def _tally(told: dict[str, Any]) -> dict[str, int]:
        counts = told.get("request_counts")
        return {k: v for k, v in counts.items() if k in ("processing", "succeeded", "errored", "canceled", "expired") and type(v) is int and v >= 0} if isinstance(counts, dict) else {}

    def _made(self, told: dict[str, Any]) -> BatchLook:
        """取消中、没见过的状态都当还没有结果，等它写明结束。"""
        state, counts = _named(told.get("processing_status")), self._tally(told)
        how = "" if state != "ended" else "cancelled" if counts.get("canceled") else "expired" if counts.get("expired") else "done"
        return BatchLook("ended" if how else "running", told["id"], state, how, counts, free=True)

    def _find(self, note: Any) -> BatchLook:
        token, since, open_ = "", float(note["submitted_at"] or note["created_at"]) - self._SKEW, 0

        def end() -> BatchLook:
            return BatchLook("unreachable", words=f"有 {open_} 批像是它，还没办完，认不出") if open_ else BatchLook("missing")

        while True:
            got = self.wire.get(f"{self._root}?limit={self.PAGE}" + (f"&after_id={token}" if token else ""))
            page = _told(got.body) if got.status == 200 else {}
            if not isinstance(rows := page.get("data"), list) or type(page.get("has_more")) is not bool:
                return BatchLook("unreachable", words=got.words or f"状态 {got.status}")
            for told in rows:
                number = _spot(told.get("id")) if isinstance(told, dict) else None
                made = _seconds(told.get("created_at")) if number else None
                if made is None:
                    return BatchLook("unreachable", words="列表里有认不得的一批")  # 说不准是不是它，就不能说没有
                if made < since:  # 新的在前，往下都更早
                    return end()
                if sum(self._tally(told).values()) != int(note["item_count"]):
                    continue
                keys = self._keys(number) if told.get("processing_status") == "ended" else None
                if keys is None:
                    open_ += 1
                elif any(k.startswith(note["batch_id"] + "-") for k in keys):
                    return self._made(told)
            if not page["has_more"]:
                return end()
            if not (token := _spot(page.get("last_id")) or ""):
                return BatchLook("unreachable", words="列表翻不下去")

    def _rows(self, number: str) -> list[dict[str, Any]] | None:
        got = self.wire.get(f"{self._root}/{number}/results")
        if got.status != 200 or not got.whole:
            return None
        return [_told(x) for x in got.body.splitlines() if x.strip()]

    def _keys(self, number: str) -> list[str] | None:
        rows = self._rows(number)
        return None if rows is None else [r["custom_id"] for r in rows if isinstance(r.get("custom_id"), str)]

    def results(self, note: Any, look: BatchLook) -> list[BatchLine] | None:
        rows = self._rows(note["remote_id"])
        if rows is None:
            return None
        found = [x for r in rows if (x := self._one(r)) is not None]
        if look.how != "done":  # 取消、过期的也逐条都有交代；真缺了哪一条，是说不清，不能当成没有办
            missing = {f"{note['batch_id']}-{n:05d}" for n in range(1, int(note["item_count"]) + 1)} - {x.key for x in found}
            found += [BatchLine(k, "reply") for k in sorted(missing)]
        return found

    def _one(self, row: dict[str, Any]) -> BatchLine | None:
        key, result = row.get("custom_id"), row.get("result")
        if not isinstance(key, str) or not isinstance(result, dict):
            return None
        kind = result.get("type")
        if kind == "succeeded" and isinstance(result.get("message"), dict):
            return BatchLine(key, "reply", json.dumps(result["message"], ensure_ascii=False).encode("utf-8", "surrogatepass"))
        if kind in self._WORDS:
            return BatchLine(key, "undone", words=f"{self._WORDS[kind]}，服务商写明不收费", free=True)
        if kind != "errored":
            return None  # 没见过的结局：当结果里没有这一条，照说不清办
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        inner = error.get("error") if isinstance(error.get("error"), dict) else error
        why = _named(inner.get("type"))
        return BatchLine(key, "failed", words="服务商报告这一项出错" + (f"（{why}）" if why else "") + "，写明不收费", free=True)

    def cancel(self, note: Any) -> str:
        return self._cancel(f"{self._root}/{note['remote_id']}/cancel")


class OpenAiBatch(_Link):
    """OpenAI 式：先传一个逐行的文件，再用文件号建批；成功的和失败的分在两个结果文件里，次序不保。

    全部只凭官方文档写，没有真跑过，真跑以后逐条核：
    - https://developers.openai.com/api/docs/guides/batch：每行的写法、purpose 写 batch、取文件的地址、八种状态、失败的进错误文件、
      过期的那一行 response 为空而 error.code 是 batch_expired、过期和取消以后办完的照收费、次序不保；
    - https://developers.openai.com/api/reference/resources/batches：建批的几项、metadata 每值至多 512 个字、翻页用 after、取消最多十分钟落定；
    - https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create：不写 store 的照项目的设置，可能会留存。
    文档没有写的照保守的办：取消以后没轮到的那一行是什么样（办完的件数对得上才放占额）、出错的和整批没通过检查的收不收费（占额留着）、
    列表的次序（一直翻到底才说没有）。
    """

    PAGE, PAGES = 100, 200
    MARK = "local_id"  # 建批时带的备注名，值是本地编号
    _ENDS = {"completed": "done", "failed": "failed", "expired": "expired", "cancelled": "cancelled"}
    _QUIET = b',"store":false'  # 官方地址上写明不留存请求记录

    @staticmethod
    def line(key: str, body: bytes) -> bytes:
        return b'{"custom_id":' + json.dumps(key).encode("ascii") + b',"method":"POST","url":"/v1/chat/completions","body":' + body + b"}\n"

    def submit(self, batch_id: str, path: Path, count: int, *, go: Any, stopped: Any, wrote: Any) -> BatchSent:
        number, words = self._upload(batch_id, path, count, stopped)
        if number is None:
            return BatchSent("unsent", words=words)
        body = json.dumps({"input_file_id": number, "endpoint": "/v1/chat/completions", "completion_window": "24h", "metadata": {self.MARK: batch_id}},
                          separators=(",", ":")).encode("ascii")
        if not go():
            return BatchSent("unsent", words="书停了，没有交")
        got, status, data, _ = self.wire.post(self.wire.root + "/batches", [body], len(body), wrote=wrote)
        told = _told(data)
        if got == "ok" and status == 200 and (made := _spot(told.get("id"))):
            return BatchSent("submitted", made, _named(told.get("status")))
        return self._not_taken(got, status, data)

    def _upload(self, batch_id: str, path: Path, count: int, stopped: Callable[[], bool]) -> tuple[str | None, str]:
        """断了从头再传；还没有建批，怎样断都没有交出去。"""
        quiet = self._QUIET if protocols.official(self.wire.fact) else b""
        edge = f"----{batch_id}"
        head = (f'--{edge}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nbatch\r\n--{edge}\r\n'
                f'Content-Disposition: form-data; name="file"; filename="{batch_id}.jsonl"\r\nContent-Type: application/jsonl\r\n\r\n').encode("ascii")
        tail = f"\r\n--{edge}--\r\n".encode("ascii")

        def body() -> Iterator[bytes]:
            yield head
            yield from _lines(path, stopped, lambda line: line[:-2] + quiet + b"}}\n")  # 每行末尾两个括号：正文的，和这一行的
            yield tail

        words, size = "", len(head) + path.stat().st_size + count * len(quiet) + len(tail)
        for turn in range(_TRIES):
            if stopped():
                raise BatchHalted
            if turn:
                self.wire.sleep(2.0 * turn)
            got, status, data, _ = self.wire.post(self.wire.root + "/files", body(), size, {"Content-Type": f"multipart/form-data; boundary={edge}"})
            if got == "ok" and status == 200 and (number := _spot(_told(data).get("id"))):
                return number, ""
            words = f"请求文件没有传成（{f'状态 {status}' if got == 'ok' else data.decode()}" + (f"，{why}" if got == "ok" and (why := self.wire.said(data)) else "") + "）"
            if got == "ok" and status in _REFUSED:
                break
        return None, words

    def look(self, note: Any) -> BatchLook:
        if not note["remote_id"]:
            return self._find(note)
        got = self.wire.get(f"{self.wire.root}/batches/{note['remote_id']}")
        if got.status == 404:
            return BatchLook("missing", words="服务商没有这一批的记录")
        told = _told(got.body) if got.status == 200 else {}
        return self._made(told) if told.get("id") == note["remote_id"] else BatchLook("unreachable", words=got.words or f"状态 {got.status}")

    def _made(self, told: dict[str, Any]) -> BatchLook:
        state, tally = _named(told.get("status")), told.get("request_counts")
        counts = {k: v for k, v in tally.items() if k in ("total", "completed", "failed") and type(v) is int and v >= 0} if isinstance(tally, dict) else {}
        how = self._ENDS.get(state, "")
        return BatchLook("ended" if how else "running", told["id"], state, how, counts, {"told": told} if how else {}, free=how in ("expired", "cancelled"))

    def _find(self, note: Any) -> BatchLook:
        """建批时带了备注，翻列表比它。"""
        token = ""
        for _ in range(self.PAGES):
            got = self.wire.get(f"{self.wire.root}/batches?limit={self.PAGE}" + (f"&after={token}" if token else ""))
            page = _told(got.body) if got.status == 200 else {}
            if not isinstance(rows := page.get("data"), list) or type(page.get("has_more")) is not bool:
                return BatchLook("unreachable", words=got.words or f"状态 {got.status}")
            for told in rows:
                if isinstance(told, dict) and isinstance(told.get("metadata"), dict) and told["metadata"].get(self.MARK) == note["batch_id"] and _spot(told.get("id")):
                    return self._made(told)
            if not page["has_more"]:
                return BatchLook("missing")
            if not (token := _spot(page.get("last_id")) or ""):
                break
        return BatchLook("unreachable", words="列表翻不到底")

    def results(self, note: Any, look: BatchLook) -> list[BatchLine] | None:
        told, found, odd = look.where["told"], [], set()
        numbers = [n for k in ("output_file_id", "error_file_id") if (n := _spot(told.get(k)))]
        if not numbers and look.how == "done":
            ended = told.get("completed_at")  # 说办成了，却没有写结果在哪里：刚办完的过一会儿再问
            return [] if type(ended) is int and self.wire.clock() - ended > 3600 else None
        for number in numbers:
            got = self.wire.get(f"{self.wire.root}/files/{number}/content")
            if got.status != 200 or not (got.whole or got.body.endswith(b"\n")):
                return None  # 有一个没取全，这一回都不算
            rows = [_told(line) for line in got.body.splitlines() if line.strip()]
            found += [x for row in rows if (x := self._one(row)) is not None]
            odd |= {k for row in rows if isinstance(k := row.get("custom_id"), str) and self._one(row) is None}
        if look.free:  # 对方写明只收办完的。办完的件数和收到的对不上，就说不清是哪几条，一条也不当成没有收费；有行却看不懂的也一样
            missing = {f"{note['batch_id']}-{n:05d}" for n in range(1, int(note["item_count"]) + 1)} - {x.key for x in found}
            even = look.counts.get("completed") == sum(x.kind == "reply" for x in found)
            found += [BatchLine(k, "reply") for k in sorted(missing & odd if even else missing)]
        return found

    @staticmethod
    def _one(row: dict[str, Any]) -> BatchLine | None:
        key, reply = row.get("custom_id"), row.get("response")
        if not isinstance(key, str):
            return None
        error = row.get("error") if isinstance(row.get("error"), dict) else {}
        if not isinstance(reply, dict):  # 别的写法看不懂：当结果里没有这一条
            return BatchLine(key, "undone", words="过期以前没有轮到这一项，服务商写明只收取办完的费用", free=True) if error.get("code") == "batch_expired" else None
        status = reply.get("status_code")
        if status == 200 and isinstance(reply.get("body"), dict) and not row.get("error"):
            return BatchLine(key, "reply", json.dumps(reply["body"], ensure_ascii=False).encode("utf-8", "surrogatepass"))
        return BatchLine(key, "failed", words=f"服务商报告这一项出错（状态 {status}）") if type(status) is int and status != 200 else None

    def cancel(self, note: Any) -> str:
        return self._cancel(f"{self.wire.root}/batches/{note['remote_id']}/cancel")


LINKS: dict[str, type[BatchLink]] = {"gemini": GeminiBatch, "anthropic": AnthropicBatch, "openai": OpenAiBatch}


def rules(fact: dict[str, Any]) -> dict[str, int | None]:
    """资料里写的，和转接自己的固定规矩，取严的那一头；空的是不知道。"""
    told, own = fact.get("batch") or {}, getattr(LINKS.get(fact["protocol"]), "LIMITS", {})
    return {k: min((v for v in (told.get(k), own.get(k)) if v is not None), default=None) for k in connections.BATCH_KEYS if k.startswith(("max_", "queue_"))}
