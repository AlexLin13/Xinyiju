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


def reply_of(material: dict[str, Any], text: str, do: str, number: int, fee: tuple[int, int] | None = None) -> bytes:
    """fee 给了的，用量照它报（入，出），不照字数估。"""
    protocol, model = material["protocol"], material["model"]
    sent = len((material["system"] + material["text"]).encode("utf-8", "surrogatepass")) // 4 + 2 * len(material["images"]) + 1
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
                 "usage": {"input_tokens": sent, "output_tokens": out}}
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
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                service._control(self) if self.path.startswith("/_play") else service._serve(self)

            def do_GET(self) -> None:  # noqa: N802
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
