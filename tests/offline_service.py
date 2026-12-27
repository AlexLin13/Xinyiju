"""本机回环上的假模型服务：三种报文都会说（anthropic、openai 及兼容、gemini；deepseek 走 openai 那一种）。

单独起：python tests/offline_service.py --port 0 --log 夹 [--answers 模块:函数] [--script 503,drop,ok]
起来后在标准输出打一行 JSON：{"port":…,"url":…}。连接表里把地址写成 url + "/v1"（gemini 写 url + "/v1beta"）。

回调 answer(process_hint, material) 交回字，或者 {"text":…, "do":…, "seconds":…}。material 里有
protocol、model、system、text、images（字节）、units、materials、step_no。
do：ok、slow（等 seconds 秒再回）、drop（不回话就断）、503、429、truncate、refuse、badjson、nousage、dupkey。
--script 照先后逐件盖过回调给的 do；用完了照常。
--quota requests=20,tokens=60000,window=60 是“每分钟额度”剧本（窗口几秒自定）：超了回 429 带 retry-after，
每次回话照 anthropic、openai 各自的写法带限流标头（和被测代码认的是同一份记忆，待真验）。
收到的请求头和正文逐件落盘（0001.json、0001.body），钥匙只记散列；收件簿.jsonl 每收一件记一行“收”、办完记一行“回”，
写明做了什么、回了几、报了多少用量，和产品自己的账一件对一件（回件号 msg_off_N、chatcmpl-off-N、off-N 就是第 N 件）。

剧本（--play 文件；或者运行中 POST /_play）：{"名称", "说明", "条目": [{…}]}，每收一件从上往下找第一条合得上的。
认哪一件：工序、步、含（材料里有这几个字）、第几件（合得上的第几回，数或数列）；都不写就是每一件。最多几次：用完这一条就让开。
怎么做：正常、延迟、迟到、未受理、已计费失败、失联、矛盾回件、漏一件、坏件、等放行；秒、状态、样子各取所需，见 _ACTS。
同一份剧本、同样的来件次序，做的事每次一样。剧本文件改了，下一件来以前自动重读，计数从头来；读不通的剧本当场拒绝，不悄悄照旧。
批处理见 GeminiBatches 和它下面的两家：.batch 是 Gemini 式，.batch_of 三家都有，上面记着收了几批、几件，要它怎样坏也在那里写。
控制口只在本机：GET /_play 看现在的剧本、收了几件、谁在等；POST /_play 换剧本；POST /_play/release {"号": N} 放行一件，不写号全放。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import itertools
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from xinyiju.registry import PROCESS_REGISTRY, WorkUnit  # noqa: E402

_SECRET_HEADERS = ("authorization", "x-api-key", "x-goog-api-key", "cookie", "proxy-authorization")


def default_answer(process_hint: str, material: dict[str, Any]) -> str:
    """不给回调时：照工序登记处生成一份手续合格的回件。"""
    units = [WorkUnit.from_dict(u) for u in material["units"]]
    return PROCESS_REGISTRY.build_default_good_response(
        process_hint, units, step_no=material["step_no"], step_context=material["materials"])


_TITLE = re.compile(r"工序：[^\n（]+（([a-z_]+)，第 (\d+)/\d+ 步")


def _process_of(system: str) -> tuple[str, int]:
    found, best = ("", 1), 0
    for name in PROCESS_REGISTRY.list_names():
        for step in PROCESS_REGISTRY.get(name).step_specs:
            words = PROCESS_REGISTRY.build_format_instructions(name, step_no=step.step_no)
            if len(words) > best and system.startswith(words):
                found, best = (name, step.step_no), len(words)
    if not found[0] and (told := _TITLE.match(system)):  # 登记处还没有、说明文字照老样子写了工序名的，也认得出
        return told.group(1), int(told.group(2))
    return found


def take_apart(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """从报文里拆出说明、材料的字和图的字节。"""
    texts: list[str] = []
    images: list[bytes] = []
    if path.endswith(":generateContent"):
        protocol, model = "gemini", path.rsplit("/", 1)[1].split(":")[0]
        system = "".join(p["text"] for p in body["systemInstruction"]["parts"])
        for p in body["contents"][0]["parts"]:
            texts.append(p["text"]) if "text" in p else images.append(base64.b64decode(p["inlineData"]["data"]))
    else:
        model = body["model"]
        if path.endswith("/messages"):
            protocol, system, content = "anthropic", body["system"], body["messages"][0]["content"]
            system = system if isinstance(system, str) else "".join(b["text"] for b in system)  # 带缓存断点的写成一块
        else:
            protocol, system, content = "openai", body["messages"][0]["content"], body["messages"][1]["content"]
        for p in [{"type": "text", "text": content}] if isinstance(content, str) else content:
            if p["type"] == "text":
                texts.append(p["text"])
            else:
                data = p["source"]["data"] if p["type"] == "image" else p["image_url"]["url"].split(",", 1)[1]
                images.append(base64.b64decode(data))
    asked: dict[str, Any] = {}
    if texts and "\n" in texts[0]:
        try:
            asked = json.JSONDecoder().raw_decode(texts[0].split("\n", 1)[1])[0]
        except ValueError:
            pass
    process, step_no = _process_of(system)
    # 试译和翻译说的话一字不差，只差定名以后才有的文风：没有文风的那一件记作试译，剧本、费用、收件簿都照它分开
    trial = process == "translate" and "trial_translate" in PROCESS_REGISTRY.list_names() and not asked.get("materials", {}).get("style")
    return {"called": "trial_translate" if trial else process, "protocol": protocol, "model": model, "system": system, "text": "\n".join(texts), "images": images,
            "units": asked.get("units", []), "materials": asked.get("materials", {}), "process": process, "step_no": step_no}


def _input_of(material: dict[str, Any]) -> int:
    return len((material["system"] + material["text"]).encode("utf-8", "surrogatepass")) // 4 + 2 * len(material["images"]) + 1


def reply_of(material: dict[str, Any], text: str, do: str, number: int, fee: tuple[int, int] | None = None) -> bytes:
    """fee 给了的，用量照它报（入，出），不照字数估。"""
    protocol, model = material["protocol"], material["model"]
    sent = _input_of(material)
    out = len(text.encode("utf-8", "surrogatepass")) // 4 + 1
    sent, out = fee or (sent, out)
    if do == "truncate":
        text = text[: len(text) // 2]
    elif do == "refuse":
        text = ""
    if protocol == "anthropic":
        stop = {"truncate": "max_tokens", "refuse": "refusal"}.get(do, "end_turn")
        reply = {"id": f"msg_off_{number}", "type": "message", "role": "assistant", "model": model,
                 "content": [{"type": "text", "text": text}] if text else [], "stop_reason": stop,
                 "usage": {"input_tokens": sent, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": out}}  # 不演缓存，照实报零
        used = "usage"
    elif protocol == "gemini":
        finish = {"truncate": "MAX_TOKENS", "refuse": "SAFETY"}.get(do, "STOP")
        reply = {"responseId": f"off-{number}", "modelVersion": model,
                 "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish}],
                 "usageMetadata": {"promptTokenCount": sent, "candidatesTokenCount": out, "totalTokenCount": sent + out}}
        used = "usageMetadata"
    else:
        finish = {"truncate": "length", "refuse": "content_filter"}.get(do, "stop")
        reply = {"id": f"chatcmpl-off-{number}", "object": "chat.completion", "model": model,
                 "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": text}}],
                 "usage": {"prompt_tokens": sent, "completion_tokens": out, "total_tokens": sent + out}}
        used = "usage"
    if do == "nousage":
        del reply[used]
    if do == "clash":  # 上下两层说的不是一回事：总数和分项对不上
        reply[used]["totalTokenCount" if protocol == "gemini" else "total_tokens"] = sent + out + 7
    data = json.dumps(reply, ensure_ascii=True).encode("ascii")
    if do == "badjson":
        return data[: len(data) // 2]
    if do == "dupkey":  # 同一个用量块写两遍，前一遍是空的
        data = data.replace(f'"{used}":'.encode(), f'"{used}": {{}}, "{used}":'.encode(), 1)
    return data


# --- 剧本 ---

_ACTS: dict[str, dict[str, Any]] = {
    "正常": {}, "延迟": {"秒": 3.0}, "迟到": {"秒": 125.0},  # 迟到：过了产品等的那 120 秒才回
    "未受理": {"状态": 400},  # 明说没有办
    "已计费失败": {"样子": "拒答"},  # 拒答、截断：200 带用量；503：明说办了收了钱却没有成品
    "失联": {"样子": "断开", "秒": 1.0},  # 收下整件：断开（过几秒掐断）、不响（一直不说话，对方走了为止）
    "矛盾回件": {"样子": "说没办却带用量"},  # 或者：用量对不上、同一项写两遍
    "漏一件": {}, "坏件": {}, "等放行": {},
}
_LOOKS = {"已计费失败": ("拒答", "截断", "503"), "失联": ("断开", "不响"), "矛盾回件": ("说没办却带用量", "用量对不上", "同一项写两遍")}
_ENTRY = {"工序", "步", "含", "第几件", "最多几次", "做", "秒", "状态", "样子"}


class PlayError(ValueError):
    """剧本写错了；话里说哪一条。"""


class Play:
    """一份剧本和它数到第几件。"""

    def __init__(self, told: dict[str, Any] | None = None) -> None:
        told = told or {"名称": "正常", "条目": []}
        self.name, self.entries = str(told.get("名称", "")), told.get("条目", [])
        if not isinstance(self.entries, list):
            raise PlayError("条目要是一个列表")
        for n, e in enumerate(self.entries, start=1):
            if not isinstance(e, dict) or set(e) - _ENTRY or e.get("做") not in _ACTS:
                raise PlayError(f"第 {n} 条写得不对：{e}")
            if "样子" in e and e["样子"] not in _LOOKS.get(e["做"], ()):
                raise PlayError(f"第 {n} 条的样子只能是 {_LOOKS.get(e['做'], '不写')}")
        self.seen, self.used = [0] * len(self.entries), [0] * len(self.entries)

    def cue(self, process: str, step_no: int, text: str) -> dict[str, Any]:
        for n, e in enumerate(self.entries):
            if e.get("工序", process) != process or e.get("步", step_no) != step_no or e.get("含", "") not in text:
                continue
            self.seen[n] += 1
            nth = e.get("第几件")
            if (nth is not None and self.seen[n] not in (nth if isinstance(nth, list) else [nth])) or self.used[n] >= e.get("最多几次", 10**9):
                continue
            self.used[n] += 1
            return {**_ACTS[e["做"]], **e}
        return {"做": "正常"}


def _drop_last(text: str) -> str:
    """回件里头一个有两项以上的列表，去掉最后一项；只有一项的交空列表。"""
    told = json.loads(text)
    key = next((k for k, v in told.items() if isinstance(v, list) and len(v) > 1), None) or next(k for k, v in told.items() if isinstance(v, list) and v)
    told[key] = told[key][:-1]
    return json.dumps(told, ensure_ascii=False)


def _at(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).isoformat().replace("+00:00", "Z")


class GeminiBatches:
    """假的批处理，Gemini 式：建批（正文里直接放，或者先传文件）、查一批、翻列表、下载结果、取消。只记实收，不看产品的账。

    回执的样子照真实服务的实收另编，编号全是假的：计数写成字符串；内联结果的编号在 metadata.key，文件结果的在顶层 key；
    取消以后的回应同时带 done 和一个错误项；状态名前缀两种都会说。

    要它怎样坏，直接改这几样：
    - on_create：逐次用掉。ok、drop（没收下就断）、swallow（收下了、不回话就断）、badjson（收下了、回话读不懂）、数字（回这个状态，没收）、
      （状态，错误码，原话）也是没收。
    - on_upload：逐次用掉。ok、drop（传到一半断）。
    - looks：问到第几次才有结果；None 是一直没有，直到 finish()。ending：结局，SUCCEEDED 以外的 Gemini 式都没有结果，
      另两家照 partial 有头几条办完了的。
    - spoil(编号, 材料)：这一条交回 ""（正常）、error（带错误）、missing（结果里没有）、garble（回件读不懂）、doc 里 reply_of 认得的那几种。
    - down：往下这么多次读取都不通。forget：为真时列表和查询都说没有。
    """

    NAMES, PARTIAL = "batches/fakeNOTREAL", False  # 编号的开头；没办完的批有没有部分结果

    def __init__(self, service: Any) -> None:
        self.service, self._lock = service, threading.Lock()
        self.files: dict[str, bytes] = {}
        self.batches: list[dict[str, Any]] = []  # 收下的批，照先后
        self.on_create: list[Any] = []
        self.on_upload: list[str] = []
        self.looks: int | None = 1
        self.ending, self.prefix, self.down, self.forget = "SUCCEEDED", "BATCH_STATE_", 0, False
        self.spoil: Any = lambda key, material: ""
        self.uploads = self.asked = self.cancels = 0
        self.log: list[str] = []  # 照先后：建批、取回
        self.trouble: list[str] = []  # 回调答不出来的
        self.partial = 0
        self.most = {"items": 0, "tokens": 0}  # 排在这里、还没有结局的，最多时有几件、几个输入 Token（照自己报用量的算法数）

    # --- 数实收 ---

    def items(self) -> list[dict[str, Any]]:
        """收下的每一条：哪一批、编号、请求。"""
        return [{"batch": b["name"], "display": b["display"], "key": k, "request": r} for b in self.batches for k, r in b["rows"]]

    def _took(self, rows: list[tuple[str, dict[str, Any]]], display: str, model: str, *, by_file: bool) -> dict[str, Any]:
        """收下一批，记上。"""
        with self._lock:
            n = len(self.batches) + 1
            tokens = sum(_input_of(take_apart(self._path_of(model), r)) for _, r in rows)
            made = {"n": n, "name": f"{self.NAMES}{n:04d}", "display": display, "model": model, "rows": rows, "by_file": by_file, "made": time.time(), "asked": 0,
                    "state": "PENDING", "ended": None, "results": None, "looks": self.looks, "tokens": tokens}
            self.batches.append(made)
            away = [b for b in self.batches if b["ended"] is None]
            self.most = {"items": max(self.most["items"], sum(len(b["rows"]) for b in away)), "tokens": max(self.most["tokens"], sum(b["tokens"] for b in away))}
            self.log.append(f"建批 {n}")
        return made

    def _act(self) -> Any:
        with self._lock:
            return self.on_create.pop(0) if self.on_create else "ok"

    @staticmethod
    def _path_of(model: str) -> str:
        return f"/v1beta/models/{model}:generateContent"

    def _refuse(self, handler: Any, act: Any) -> None:
        status, code, words = act if isinstance(act, tuple) else (act, "FAKE", "fake refusal")
        self._say(handler, status, {"error": {"code": status, "message": words, "status": code}})

    def finish(self) -> None:
        """一直压着的，现在都有结局。"""
        self.looks = 0

    # --- 口子 ---

    def serve(self, handler: Any) -> bool:
        url = urlsplit(handler.path)
        if not (url.path.startswith(("/upload/", "/download/")) or ":batchGenerateContent" in url.path or re.fullmatch(r"/v1beta/(batches|files)(/.*)?", url.path)):
            return False
        size = int(handler.headers.get("Content-Length") or 0)
        try:
            (self._upload if url.path.startswith("/upload/") else self._create if url.path.endswith(":batchGenerateContent") else
             self._cancel if url.path.endswith(":cancel") else self._read)(handler, url, size)
        except (BrokenPipeError, ConnectionError):
            handler.close_connection = True
        return True

    def _say(self, handler: Any, status: int, told: Any, more: dict[str, str] | None = None) -> None:
        body = told if isinstance(told, bytes) else json.dumps(told, ensure_ascii=False).encode()
        handler.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(body)), "Connection": "close", **(more or {})}.items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(body)
        handler.close_connection = True

    @staticmethod
    def _drop(handler: Any) -> None:
        handler.close_connection = True
        handler.connection.close()

    def _upload(self, handler: Any, url: Any, size: int) -> None:
        if handler.headers.get("X-Goog-Upload-Command") == "start":
            handler.rfile.read(size)
            return self._say(handler, 200, {}, {"X-Goog-Upload-URL": f"{self.service.url}/upload/v1beta/files?upload_id=FAKE-UPLOAD-NOTREAL&upload_protocol=resumable"})
        with self._lock:
            act = self.on_upload.pop(0) if self.on_upload else "ok"
            self.uploads += 1
        if act == "drop":
            handler.rfile.read(size // 2)
            return self._drop(handler)
        name = f"files/fakeNOTREAL{len(self.files) + 1:04d}"
        self.files[name] = handler.rfile.read(size)
        now = time.time()
        self._say(handler, 200, {"file": {"name": name, "mimeType": "application/jsonl", "sizeBytes": str(size), "createTime": _at(now), "expirationTime": _at(now + 172800),
                                          "uri": f"{self.service.url}/v1beta/{name}", "state": "ACTIVE", "source": "UPLOADED"}})

    def _create(self, handler: Any, url: Any, size: int) -> None:
        batch, act = json.loads(handler.rfile.read(size))["batch"], self._act()
        if act == "drop":
            return self._drop(handler)
        if isinstance(act, (int, tuple)):
            return self._refuse(handler, act)
        source = batch["inputConfig"]
        if "fileName" in source:
            lines = [json.loads(x) for x in self.files[source["fileName"]].splitlines()]
            rows = [(x["key"], x["request"]) for x in lines]
        else:
            rows = [(x["metadata"]["key"], x["request"]) for x in source["requests"]["requests"]]
        made = self._took(rows, batch["displayName"], url.path.rsplit("/", 1)[1].split(":")[0], by_file="fileName" in source)
        if act == "swallow":
            return self._drop(handler)
        self._say(handler, 200, b'{"name": "batches/' if act == "badjson" else self._told(made, whole=False))

    def _read(self, handler: Any, url: Any, size: int) -> None:
        with self._lock:
            self.asked += 1
            down = self.down > 0
            self.down -= down
        if down:
            return self._drop(handler)
        if url.path.startswith("/download/"):
            name = url.path.removeprefix("/download/v1beta/").removesuffix(":download")
            return self._say(handler, 200, self.files[name])
        if url.path == "/v1beta/batches":
            asked = parse_qs(url.query)
            start, count = int(asked.get("pageToken", ["0"])[0]), int(asked["pageSize"][0])
            newest = [] if self.forget else list(reversed(self.batches))
            page = {"operations": [self._told(b, whole=False) for b in newest[start:start + count]]}
            return self._say(handler, 200, {**page, **({"nextPageToken": str(start + count)} if len(newest) > start + count else {})} if newest else {})
        found = next((b for b in self.batches if "/v1beta/" + b["name"] == url.path), None)
        if found is None or self.forget:
            return self._say(handler, 404, {"error": {"code": 404, "message": "not found", "status": "NOT_FOUND"}})
        self._move(found)
        self._say(handler, 200, self._told(found, whole=True))

    def _cancel(self, handler: Any, url: Any, size: int) -> None:
        handler.rfile.read(size)
        found = next(b for b in self.batches if f"/v1beta/{b['name']}:cancel" == url.path)
        with self._lock:
            self.cancels += 1
            if found["ended"] is None:
                found["state"], found["ended"] = "CANCELLED", time.time()
        self._say(handler, 200, {})

    # --- 办 ---

    def _move(self, b: dict[str, Any]) -> None:
        with self._lock:
            b["asked"] += 1
            looks = 0 if self.looks == 0 else b["looks"]
            if b["ended"] is not None:
                return
            if looks is None or b["asked"] <= looks:
                b["state"] = "RUNNING"
                return
            b["state"], b["ended"] = self.ending, time.time()
            self.log.append(f"办完 {self.batches.index(b) + 1}")
        done = len(b["rows"]) if b["state"] == "SUCCEEDED" else self.partial
        if done or self.PARTIAL:
            b["results"] = []
            for n, (key, request) in enumerate(b["rows"][:done], 1):
                try:
                    made = self._one(b, n, key, request)
                except Exception as exc:  # noqa: BLE001 - 答不出来的那一条照出错回，留下为什么给测试看
                    self.trouble.append(repr(exc))
                    made = self._bad(key)
                b["results"] += [made] if made is not None else []
            b["results"] += [x for key, _ in b["rows"][done:] if (x := self._undone(b, key)) is not None]
            b["results"].reverse()  # 次序不作数

    @staticmethod
    def _bad(key: str) -> dict[str, Any]:
        return {"key": key, "error": {"code": 3, "message": "Request contains an invalid argument.", "status": "INVALID_ARGUMENT"}}

    @staticmethod
    def _undone(b: dict[str, Any], key: str) -> dict[str, Any] | None:
        return None

    @staticmethod
    def _good(b: dict[str, Any], key: str, reply: dict[str, Any], material: dict[str, Any]) -> dict[str, Any]:
        if "usageMetadata" in reply:
            reply["usageMetadata"]["serviceTier"] = "SERVICE_TIER_STANDARD" if b["by_file"] else "standard"  # 两种提交写法不同，都看不出批处理价
        return {"key": key, "response": reply}

    def _one(self, b: dict[str, Any], n: int, key: str, request: dict[str, Any]) -> dict[str, Any] | None:
        material = take_apart(self._path_of(b["model"]), request)
        act = self.spoil(key, material)
        if act == "missing":
            return None
        if act == "error":
            return self._bad(key)
        told = self.service.answer(material["process"], material)
        text = told if isinstance(told, str) else told["text"]
        do = act or ("ok" if isinstance(told, str) else told.get("do", "ok"))
        if do == "garble":
            return self._good(b, key, {"candidates": "x"}, material)
        return self._good(b, key, json.loads(reply_of(material, text, do, 100_000 * b["n"] + n)), material)

    def _told(self, b: dict[str, Any], *, whole: bool) -> dict[str, Any]:
        count, ended = len(b["rows"]), b["ended"] is not None
        failed = sum("error" in r for r in b["results"] or ())
        stats = {"requestCount": str(count), **({"successfulRequestCount": str(len(b["results"]) - failed), **({"failedRequestCount": str(failed)} if failed else {})}
                                               if b["results"] is not None else {"pendingRequestCount": str(count)})}
        meta = {"@type": "type.googleapis.com/google.ai.generativelanguage.v1main.GenerateContentBatch", "model": f"models/{b['model']}", "displayName": b["display"],
                "createTime": _at(b["made"]), "updateTime": _at(b["ended"] or b["made"]), **({"endTime": _at(b["ended"])} if ended else {}),
                "batchStats": stats, "state": self.prefix + b["state"], "name": b["name"]}
        out: dict[str, Any] = {"name": b["name"], "metadata": meta}
        if ended:
            out["done"] = True
        if ended and b["state"] == "CANCELLED":
            out["error"] = {"code": 13, "message": "Batch fake failed without error."}
        if b["results"] is not None and whole:
            if b["by_file"]:
                name = f"files/batch-{b['name'].removeprefix('batches/')}"
                self.files[name] = b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in b["results"])
                place: dict[str, Any] = {"responsesFile": name}
            else:
                place = {"inlinedResponses": {"inlinedResponses": [{**{k: v for k, v in r.items() if k != "key"}, "metadata": {"key": r["key"]}} for r in b["results"]]}}
            meta["output"] = place
            out["response"] = {"@type": "type.googleapis.com/google.ai.generativelanguage.v1main.GenerateContentBatchOutput", **place}
        return out


class AnthropicBatches(GeminiBatches):
    """Anthropic 式，照真实回执另编：请求就是建批的正文；批上没有名称；结果逐行，次序是乱的，四种结局；服务档写 batch；缓存用量分两档。

    others 是账号里别的程序交的批，列表里和自己的混在一起。
    """

    NAMES, PARTIAL = "msgbatch_fakeNOTREAL", True
    _ROOT = "/v1/messages/batches"

    def __init__(self, service: Any) -> None:
        super().__init__(service)
        self.others: list[dict[str, Any]] = []
        self._warm: set[str] = set()

    def other(self, count: int, *, ended: bool, made: float | None = None) -> dict[str, Any]:
        """别的程序也交了一批，条数由着写。"""
        n = len(self.others) + 1
        self.others.append({"n": 9000 + n, "name": f"{self.NAMES}{9000 + n}", "display": "", "model": "m", "rows": [(f"theirs-{k}", {}) for k in range(count)], "made": made or time.time(),
                            "asked": 0, "state": "SUCCEEDED" if ended else "RUNNING", "ended": time.time() if ended else None, "looks": None, "tokens": 0,
                            "results": [{"custom_id": f"theirs-{k}", "result": {"type": "canceled"}} for k in range(count)]})
        return self.others[-1]

    @staticmethod
    def _path_of(model: str) -> str:
        return "/v1/messages"

    def _refuse(self, handler: Any, act: Any) -> None:
        status, code, words = act if isinstance(act, tuple) else (act, None, "fake refusal")
        self._say(handler, status, {"type": "error", "error": {"type": "invalid_request_error" if status == 400 else "rate_limit_error", "message": words,
                                                              "details": {"error_code": code} if code else None}, "request_id": "req_fakeNOTREAL"})

    def serve(self, handler: Any) -> bool:
        url = urlsplit(handler.path)
        if url.path != self._ROOT and not url.path.startswith(self._ROOT + "/"):
            return False
        size = int(handler.headers.get("Content-Length") or 0)
        try:
            (self._read if handler.command == "GET" else self._cancel if url.path.endswith("/cancel") else self._create)(handler, url, size)
        except (BrokenPipeError, ConnectionError):
            handler.close_connection = True
        return True

    def _create(self, handler: Any, url: Any, size: int) -> None:
        if self.on_create[:1] == ["cut"]:  # 正文收到一半就断
            self._act()
            handler.rfile.read(size // 2)
            return self._drop(handler)
        raw, act = handler.rfile.read(size), self._act()
        if act == "drop":
            return self._drop(handler)
        if isinstance(act, (int, tuple)):
            return self._refuse(handler, act)
        rows = [(x["custom_id"], x["params"]) for x in json.loads(raw)["requests"]]
        assert all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", k) for k, _ in rows) and len({k for k, _ in rows}) == len(rows)
        made = self._took(rows, "", rows[0][1]["model"], by_file=False)
        if act == "swallow":
            return self._drop(handler)
        self._say(handler, 200, b'{"id": "msgb' if act == "badjson" else self._told(made, whole=False))

    def _read(self, handler: Any, url: Any, size: int) -> None:
        with self._lock:
            self.asked += 1
            down = self.down > 0
            self.down -= down
        if down:
            return self._drop(handler)
        every = [] if self.forget else sorted([*self.batches, *self.others], key=lambda b: -b["made"])
        if url.path == self._ROOT:
            for b in self.batches:
                self._move(b)
            asked = parse_qs(url.query)
            after, count = asked.get("after_id", [""])[0], int(asked["limit"][0])
            start = next((i + 1 for i, b in enumerate(every) if b["name"] == after), 0)
            page = every[start:start + count]
            return self._say(handler, 200, {"data": [self._told(b, whole=False) for b in page], "has_more": len(every) > start + count,
                                            "first_id": page[0]["name"] if page else None, "last_id": page[-1]["name"] if page else None})
        name, _, rest = url.path.removeprefix(self._ROOT + "/").partition("/")
        found = next((b for b in every if b["name"] == name), None)
        if found is None:
            return self._say(handler, 404, {"type": "error", "error": {"type": "not_found_error", "message": "not found"}})
        if rest == "results":
            return self._say(handler, 200, b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in found["results"]))
        self._move(found)
        self._say(handler, 200, self._told(found, whole=True))

    def _cancel(self, handler: Any, url: Any, size: int) -> None:
        handler.rfile.read(size)
        found = next(b for b in self.batches if url.path == f"{self._ROOT}/{b['name']}/cancel")
        self.cancels += 1
        found["cancelling"], self.ending, found["looks"] = time.time(), "CANCELLED", found["asked"]  # 先转入取消中，下一次问才有结局
        self._say(handler, 200, self._told(found, whole=False))

    @staticmethod
    def _bad(key: str) -> dict[str, Any]:
        return {"custom_id": key, "result": {"type": "errored", "error": {"type": "error", "error": {"details": None, "type": "invalid_request_error",
                                                                                                  "message": "max_tokens: fake"}, "request_id": None}}}

    @staticmethod
    def _undone(b: dict[str, Any], key: str) -> dict[str, Any] | None:
        return {"custom_id": key, "result": {"type": "expired" if b["state"] == "EXPIRED" else "canceled"}}

    def _good(self, b: dict[str, Any], key: str, reply: dict[str, Any], material: dict[str, Any]) -> dict[str, Any]:
        if "usage" in reply:
            system = next(r for k, r in b["rows"] if k == key)["system"]
            marked = isinstance(system, list) and system[-1].get("cache_control") == {"type": "ephemeral", "ttl": "1h"}
            size = min(len(material["system"].encode()) // 4, reply["usage"]["input_tokens"] - 1) if marked else 0
            read = size if material["system"] in self._warm else 0
            self._warm.add(material["system"]) if marked else None
            reply["usage"].update(input_tokens=reply["usage"]["input_tokens"] - size, cache_read_input_tokens=read, cache_creation_input_tokens=size - read,
                                  cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": size - read},
                                  output_tokens_details={"thinking_tokens": 0}, service_tier="batch", inference_geo="global", speed="standard")
        return {"custom_id": key, "result": {"type": "succeeded", "message": reply}}

    def _told(self, b: dict[str, Any], *, whole: bool) -> dict[str, Any]:
        ended, kinds = b["ended"] is not None, [r["result"]["type"] for r in b["results"] or ()]
        return {"id": b["name"], "type": "message_batch", "processing_status": "ended" if ended else "canceling" if b.get("cancelling") else "in_progress",
                "request_counts": {"processing": 0 if ended else len(b["rows"]), **{k: kinds.count(k) if ended else 0 for k in ("succeeded", "errored", "canceled", "expired")}},
                "ended_at": _at(b["ended"]) if ended else None, "created_at": _at(b["made"]), "expires_at": _at(b["made"] + 86400), "archived_at": None,
                "cancel_initiated_at": _at(b["cancelling"]) if b.get("cancelling") else None,
                "results_url": f"{self.service.url}{self._ROOT}/{b['name']}/results" if ended else None}


class OpenAiBatches(GeminiBatches):
    """OpenAI 式，照官方文档另编，没有经真实服务验证：先传文件再建批，成功的和失败的分两个文件，次序打乱；批带自定备注。

    取消以后没轮到的那几条，文档没有写是什么样，这里不给出行来。
    """

    NAMES, PARTIAL = "batch_fakeNOTREAL", True

    def __init__(self, service: Any) -> None:
        super().__init__(service)
        self.quiet = 0  # 写明不留存的有几条

    @staticmethod
    def _path_of(model: str) -> str:
        return "/v1/chat/completions"

    def _refuse(self, handler: Any, act: Any) -> None:
        status, code, words = act if isinstance(act, tuple) else (act, None, "fake refusal")
        self._say(handler, status, {"error": {"message": words, "type": "insufficient_quota" if status == 429 else "invalid_request_error", "param": None, "code": code}})

    def serve(self, handler: Any) -> bool:
        url = urlsplit(handler.path)
        if not re.fullmatch(r"/v1/(files|batches)(/.*)?", url.path):
            return False
        size = int(handler.headers.get("Content-Length") or 0)
        try:
            (self._read if handler.command == "GET" else self._cancel if url.path.endswith("/cancel") else self._upload if url.path == "/v1/files" else self._create)(handler, url, size)
        except (BrokenPipeError, ConnectionError):
            handler.close_connection = True
        return True

    def _upload(self, handler: Any, url: Any, size: int) -> None:
        with self._lock:
            act = self.on_upload.pop(0) if self.on_upload else "ok"
            self.uploads += 1
        if act == "drop":
            handler.rfile.read(size // 2)
            return self._drop(handler)
        edge = b"--" + handler.headers["Content-Type"].split("boundary=")[1].encode()
        parts = [p.split(b"\r\n\r\n", 1) for p in handler.rfile.read(size).split(edge)[1:-1]]
        fields = {re.search(rb'name="(\w+)"', head).group(1).decode(): body[:-2] for head, body in parts}
        assert fields["purpose"] == b"batch"
        name = f"file-fakeNOTREAL{len(self.files) + 1:04d}"
        self.files[name] = fields["file"]
        self._say(handler, 200, {"id": name, "object": "file", "bytes": len(fields["file"]), "created_at": int(time.time()), "filename": "x.jsonl", "purpose": "batch", "status": "processed"})

    def _create(self, handler: Any, url: Any, size: int) -> None:
        told, act = json.loads(handler.rfile.read(size)), self._act()
        if act == "drop":
            return self._drop(handler)
        if isinstance(act, (int, tuple)):
            return self._refuse(handler, act)
        assert (told["endpoint"], told["completion_window"]) == ("/v1/chat/completions", "24h")
        lines = [json.loads(x) for x in self.files[told["input_file_id"]].splitlines()]
        assert all((x["method"], x["url"]) == ("POST", told["endpoint"]) for x in lines)
        self.quiet += sum(x["body"].pop("store", True) is False for x in lines)
        made = self._took([(x["custom_id"], x["body"]) for x in lines], "", lines[0]["body"]["model"], by_file=True)
        made["metadata"], made["input"] = told.get("metadata"), told["input_file_id"]
        if act == "swallow":
            return self._drop(handler)
        self._say(handler, 200, b'{"id": "bat' if act == "badjson" else self._told(made, whole=False))

    def _read(self, handler: Any, url: Any, size: int) -> None:
        with self._lock:
            self.asked += 1
            down = self.down > 0
            self.down -= down
        if down:
            return self._drop(handler)
        if url.path.startswith("/v1/files/"):
            return self._say(handler, 200, self.files[url.path.split("/")[3]])
        every = [] if self.forget else list(reversed(self.batches))
        if url.path == "/v1/batches":
            asked = parse_qs(url.query)
            after, count = asked.get("after", [""])[0], int(asked["limit"][0])
            start = next((i + 1 for i, b in enumerate(every) if b["name"] == after), 0)
            page = every[start:start + count]
            return self._say(handler, 200, {"object": "list", "data": [self._told(b, whole=False) for b in page], "has_more": len(every) > start + count,
                                            "first_id": page[0]["name"] if page else None, "last_id": page[-1]["name"] if page else None})
        found = next((b for b in every if url.path == f"/v1/batches/{b['name']}"), None)
        if found is None:
            return self._say(handler, 404, {"error": {"message": "not found", "type": "invalid_request_error", "param": None, "code": None}})
        self._move(found)
        self._say(handler, 200, self._told(found, whole=True))

    def _cancel(self, handler: Any, url: Any, size: int) -> None:
        handler.rfile.read(size)
        found = next(b for b in self.batches if url.path == f"/v1/batches/{b['name']}/cancel")
        self.cancels += 1
        found["cancelling"], self.ending, found["looks"] = int(time.time()), "CANCELLED", found["asked"]
        self._say(handler, 200, self._told(found, whole=False))

    @staticmethod
    def _bad(key: str) -> dict[str, Any]:
        return {"id": "batch_req_fakeNOTREAL", "custom_id": key, "response": {"status_code": 400, "request_id": "req_fakeNOTREAL", "body": {"error": {"message": "fake", "type": "invalid_request_error"}}},
                "error": None}

    @staticmethod
    def _undone(b: dict[str, Any], key: str) -> dict[str, Any] | None:
        return {"id": "batch_req_fakeNOTREAL", "custom_id": key, "response": None,
                "error": {"code": "batch_expired", "message": "This request could not be executed before the completion window expired."}} if b["state"] == "EXPIRED" else None

    @staticmethod
    def _good(b: dict[str, Any], key: str, reply: dict[str, Any], material: dict[str, Any]) -> dict[str, Any]:
        return {"id": "batch_req_fakeNOTREAL", "custom_id": key, "response": {"status_code": 200, "request_id": "req_fakeNOTREAL", "body": reply}, "error": None}

    def _told(self, b: dict[str, Any], *, whole: bool) -> dict[str, Any]:
        good = [r for r in b["results"] or () if (r["response"] or {}).get("status_code") == 200]
        bad = [r for r in b["results"] or () if r not in good]
        out = {"id": b["name"], "object": "batch", "endpoint": "/v1/chat/completions", "errors": None, "input_file_id": b["input"], "completion_window": "24h",
               "status": {"PENDING": "validating", "RUNNING": "in_progress", "SUCCEEDED": "completed"}.get(b["state"], b["state"].lower()) if b["ended"] or not b.get("cancelling") else "cancelling",
               "output_file_id": None, "error_file_id": None, "created_at": int(b["made"]), "completed_at": int(b["ended"]) if b["ended"] and b["state"] == "SUCCEEDED" else None,
               "request_counts": {"total": len(b["rows"]), "completed": len(good), "failed": len(bad)}, "metadata": b["metadata"]}
        if b["ended"] and b["state"] == "FAILED":
            out["errors"] = {"object": "list", "data": [{"code": "fake_validation_code", "line": 1, "message": "fake", "param": None}]}
        elif b["ended"]:
            for kind, rows in (("output", good), ("error", bad)):
                if rows:
                    out[f"{kind}_file_id"] = name = f"file-fakeNOTREAL{kind}{b['n']:04d}"
                    self.files[name] = b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in rows)
        return out


class OfflineService:
    """只绑 127.0.0.1。with 里用，或者 start() 以后自己 close()。"""

    def __init__(self, answer: Callable[[str, dict[str, Any]], Any] = default_answer, *, log: Path | str | None = None,
                 port: int = 0, script: list[str] | None = None, quota: dict[str, float] | None = None, play: dict[str, Any] | Path | str | None = None) -> None:
        self._play_file = None if play is None or isinstance(play, dict) else Path(play)
        self._play_mark: Any = None
        self.play, self.held, self._closing = Play(play if isinstance(play, dict) else None), {}, threading.Event()
        self._refresh()
        self.quota, self.limited = quota, 0  # limited：因超额回过几次 429
        self._window, self._used = 0.0, {"requests": 0, "tokens": 0}
        self.answer, self.script = answer, list(script or [])
        self.log = None if log is None else Path(log)
        if self.log is not None:
            self.log.mkdir(parents=True, exist_ok=True)
        self.received: list[dict[str, Any]] = []
        self._numbers = itertools.count(1 + self._last_number())
        self._lock = threading.Lock()
        self.batch = GeminiBatches(self)
        self.batch_of = {"gemini": self.batch, "anthropic": AnthropicBatches(self), "openai": OpenAiBatches(self)}
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                if any(b.serve(self) for b in service.batch_of.values()):
                    return
                service._control(self) if self.path.startswith("/_play") else service._serve(self)

            def do_GET(self) -> None:  # noqa: N802
                if not any(b.serve(self) for b in service.batch_of.values()):
                    service._control(self)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread: threading.Thread | None = None

    def start(self) -> "OfflineService":
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closing.set()
        self.release()
        if self._thread is not None:
            self._server.shutdown()
            self._thread.join()
        self._server.server_close()

    def __enter__(self) -> "OfflineService":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _spend(self, requests: int, tokens: int) -> tuple[bool, float]:
        """（这一窗装不装得下，离回满还有几秒）。装得下就记上。"""
        with self._lock:
            now = time.time()
            if now >= self._window:
                self._window, self._used = now + self.quota["window"], {"requests": 0, "tokens": 0}
            fits = not requests or (self._used["requests"] + requests <= self.quota["requests"]
                                    and self._used["tokens"] + tokens <= self.quota["tokens"])
            if fits:
                self._used["requests"] += requests
                self._used["tokens"] += tokens
            return fits, self._window - now

    def _limit_headers(self, protocol: str) -> dict[str, str]:
        if self.quota is None:
            return {}
        with self._lock:
            used, left = dict(self._used), max(self._window - time.time(), 0.0)
        made: dict[str, str] = {}
        for kind, names in (("requests", ("requests",)), ("tokens", ("tokens", "input-tokens"))):
            limit = int(self.quota[kind])
            remaining = str(max(limit - used[kind], 0))
            if protocol == "anthropic":
                at = datetime.fromtimestamp(time.time() + left, timezone.utc).isoformat().replace("+00:00", "Z")
                for name in names:
                    made.update({f"anthropic-ratelimit-{name}-{k}": v for k, v in
                                 (("limit", str(limit)), ("remaining", remaining), ("reset", at))})
            elif protocol == "openai":
                made.update({f"x-ratelimit-limit-{kind}": str(limit), f"x-ratelimit-remaining-{kind}": remaining,
                             f"x-ratelimit-reset-{kind}": f"{left:.3f}s"})
        return made

    # --- 剧本和收件簿 ---

    def _last_number(self) -> int:
        """收件簿里已经有的（重开、从初态派生），接着往下数：回件号不重，两端才对得上。"""
        book = None if self.log is None else self.log / "收件簿.jsonl"
        if book is None or not book.is_file():
            return 0
        return max((json.loads(line).get("收", 0) for line in book.read_text(encoding="utf-8").splitlines()), default=0)

    def _refresh(self) -> None:
        """剧本文件换过就重读。"""
        if self._play_file is None:
            return
        stat = self._play_file.stat()
        if (mark := (stat.st_mtime_ns, stat.st_size)) != self._play_mark:
            self.play, self._play_mark = Play(json.loads(self._play_file.read_text(encoding="utf-8-sig"))), mark

    def direct(self, told: dict[str, Any]) -> None:
        """换一份剧本，从头数。"""
        fresh = Play(told)
        with self._lock:
            self.play = fresh

    def release(self, number: int | None = None) -> list[int]:
        """放行正等着的那一件；不写号就全放。交回放了哪几件。"""
        with self._lock:
            going = [n for n in self.held if number in (None, n)]
            for n in going:
                self.held.pop(n).set()
        return going

    def _control(self, handler: BaseHTTPRequestHandler) -> None:
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        try:
            told = json.loads(raw) if raw else {}
            if handler.command == "POST" and handler.path == "/_play/release":
                said: dict[str, Any] = {"放行": self.release(told.get("号"))}
            elif handler.command == "POST" and handler.path == "/_play":
                self.direct(told)
                said = {"剧本": self.play.name}
            elif handler.command == "GET" and handler.path == "/_play":
                with self._lock:
                    said = {"剧本": self.play.name, "收了几件": len(self.received), "等放行": sorted(self.held), "用过": self.play.used}
            else:
                return self._send(handler, 404, b"{}")
        except (ValueError, AttributeError) as exc:
            return self._send(handler, 400, json.dumps({"不对": str(exc)}, ensure_ascii=False).encode("utf-8"))
        self._send(handler, 200, json.dumps(said, ensure_ascii=False).encode("utf-8"))

    def _note(self, line: dict[str, Any]) -> None:
        if self.log is not None:
            with self._lock, (self.log / "收件簿.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"时刻": round(time.time(), 3), **line}, ensure_ascii=False) + "\n")

    def _act(self, handler: BaseHTTPRequestHandler, number: int, material: dict[str, Any], cue: dict[str, Any], text: str,
             fee: tuple[int, int] | None) -> dict[str, Any]:
        """照剧本办这一件，交回记进收件簿的话。做的事只有这里定。"""
        act, look = cue["做"], cue.get("样子", "")
        if act == "等放行":
            gate = threading.Event()
            with self._lock:
                self.held[number] = gate
                if self._closing.is_set():
                    gate.set()
            gate.wait()
        if act in ("延迟", "迟到"):
            self._closing.wait(cue["秒"])
        if act == "失联":
            if look == "不响":
                handler.connection.settimeout(0.5)
                while not self._closing.is_set():
                    try:
                        if not handler.connection.recv(1):
                            break
                    except TimeoutError:
                        continue
                    except OSError:
                        break
            else:
                self._closing.wait(cue["秒"])
            handler.close_connection = True
            return {"做": act, "样子": look, "状态": None}
        if act == "未受理":
            sent = self._send(handler, cue["状态"], b'{"error":{"type":"invalid_request_error","message":"request was not accepted; nothing was processed"}}')
            return {"做": act, "状态": cue["状态"], "送到": sent}
        billed = {"input_tokens": (fee or (900, 0))[0], "output_tokens": 0}
        if (act, look) in (("已计费失败", "503"), ("矛盾回件", "说没办却带用量")):
            status = 503 if act == "已计费失败" else 400
            words = "the request was processed and charged, no output" if status == 503 else "request rejected"
            sent = self._send(handler, status, json.dumps({"error": {"type": "api_error", "message": words}, "usage": billed}).encode())
            return {"做": act, "样子": look, "状态": status, "入": billed["input_tokens"], "出": 0, "送到": sent}
        do = {"拒答": "refuse", "截断": "truncate", "用量对不上": "clash", "同一项写两遍": "dupkey"}.get(look, "ok")
        if act == "漏一件":
            text = _drop_last(text)
        elif act == "坏件":
            text = "这一件我说不出照格式的话。"
        data = reply_of(material, text, do, number, fee)
        if self.quota is not None:
            self._spend(0, len(text.encode("utf-8", "surrogatepass")) // 4 + 1)
        sent = self._send(handler, 200, data, self._limit_headers(material["protocol"]))
        told = json.loads(data)
        used = told.get("usage") or told.get("usageMetadata") or {}
        first = next((used[k] for k in ("input_tokens", "prompt_tokens", "promptTokenCount") if k in used), None)
        last = next((used[k] for k in ("output_tokens", "completion_tokens", "candidatesTokenCount") if k in used), None)
        return {"做": act, "样子": look, "状态": 200, "入": first, "出": last, "送到": sent}

    def _serve(self, handler: BaseHTTPRequestHandler) -> None:
        body = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        headers = {k: (f"sha256:{hashlib.sha256(v.encode('utf-8', 'surrogateescape')).hexdigest()}"
                       if k.lower() in _SECRET_HEADERS else v) for k, v in handler.headers.items()}
        with self._lock:
            number = next(self._numbers)
            self.received.append({"path": handler.path, "headers": headers, "body": body})
            forced = self.script.pop(0) if self.script else None
        if self.log is not None:
            (self.log / f"{number:04d}.body").write_bytes(body)
            (self.log / f"{number:04d}.json").write_text(
                json.dumps({"path": handler.path, "headers": headers}, ensure_ascii=False), encoding="utf-8")
        try:
            material = take_apart(handler.path, json.loads(body))
        except (ValueError, KeyError, TypeError, IndexError):
            return self._send(handler, 400, b'{"error":{"message":"bad request"}}')
        if self.quota is not None:
            sent = len((material["system"] + material["text"]).encode("utf-8", "surrogatepass")) // 4 + 2 * len(material["images"]) + 1
            fits, wait = self._spend(1, sent)
            if not fits:
                with self._lock:
                    self.limited += 1
                return self._send(handler, 429, b'{"error":{"message":"rate limit"}}',
                                  {**self._limit_headers(material["protocol"]), "retry-after": str(int(wait) + 1)})
        do, seconds, text = forced, 1.0, ""
        with self._lock:
            broken = ""
            try:
                self._refresh()
                cue = self.play.cue(material["called"], material["step_no"], material["text"])
            except (OSError, ValueError) as exc:
                cue, broken = {"做": "失联"}, f"剧本读不通：{exc}"
        self._note({"收": number, "工序": material["called"], "步": material["step_no"], "单位": [u["unit_id"] for u in material["units"]],
                    "型号": material["model"], "图": len(material["images"]), "字节": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                    "剧本": self.play.name, "做": cue["做"]})
        fee = None
        if broken:
            handler.close_connection = True
            return self._note({"回": number, "做": "失联", "状态": None, "缘故": broken})
        if do not in ("drop", "503", "429"):
            said = self.answer(material["process"], material)
            if isinstance(said, dict):
                fee, why = said.get("fee"), said.get("why", "")
                if why:
                    self._note({"号": number, "缘故": why})
                do, seconds, said = do or said.get("do"), said.get("seconds", seconds), said.get("text", "")
            text = said
        if do in (None, "ok"):
            return self._note({"回": number, **self._act(handler, number, material, cue, text, fee)})
        self._note({"回": number, "做": do, "状态": {"drop": None, "503": 503, "429": 429}.get(do, 200)})
        if do == "drop":
            handler.close_connection = True
            return None
        if do in ("503", "429"):
            return self._send(handler, int(do), b'{"error":{"message":"busy"}}')
        if do == "slow":
            time.sleep(seconds)
        if self.quota is not None:
            self._spend(0, len(text.encode("utf-8", "surrogatepass")) // 4 + 1)
        return self._send(handler, 200, reply_of(material, text, do, number, fee), self._limit_headers(material["protocol"]))

    @staticmethod
    def _send(handler: BaseHTTPRequestHandler, status: int, data: bytes, extra: dict[str, str] | None = None) -> bool:
        """交回那头收没收：对方已经走了就是没收到。"""
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(data)))
            for name, value in (extra or {}).items():
                handler.send_header(name, value)
            handler.end_headers()
            handler.wfile.write(data)
            return True
        except OSError:
            return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本机回环上的假模型服务")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--log", required=True)
    parser.add_argument("--answers", help="模块:函数")
    parser.add_argument("--script", default="", help="逗号分开的 do")
    parser.add_argument("--play", help="剧本文件")
    parser.add_argument("--quota", default="", help="requests=…,tokens=…,window=秒")
    args = parser.parse_args(argv)
    quota = {k: float(v) for k, v in (x.split("=") for x in args.quota.split(",") if x)} or None
    answer = default_answer
    if args.answers:
        module, _, function = args.answers.partition(":")
        answer = getattr(importlib.import_module(module), function)
    service = OfflineService(answer, log=args.log, port=args.port, script=[s for s in args.script.split(",") if s], quota=quota,
                             play=args.play)
    print(json.dumps({"port": service.port, "url": service.url}), flush=True)
    try:
        service._server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service._server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
