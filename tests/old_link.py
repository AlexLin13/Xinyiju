"""历史账例的专用替身。不随产品交付。"""
from __future__ import annotations
from xinyiju import deepseek
from xinyiju.deepseek import (
    BROKEN,
    FRAME_TOKENS,
    HOST,
    Https,
    IMAGE_TOKENS,
    MANY_IMAGES,
    MAX_EDGE,
    MAX_EDGE_WHEN_MANY,
    NAME,
    OUR_WAY,
    PART_TOKENS,
    Picture,
    _KINDS,
    _contradictory_or_uncertain,
    _kind_of,
    _load,
    _room_for,
    broken_ceiling,
    compose,
    exchange,
    fit_tokens,
    least_tokens,
    total_seconds,
    unsent,
)
import base64
import hashlib
import http.client
import json
import re
import ssl
import time
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Container

from xinyiju.connector import (
    Bound,
    CannotSend,
    ConnectorQueryResult,
    ConnectorRequest,
    ConnectorResponse,
    ModelConnector,
    ModelLimits,
    capacity_problem,
)
from xinyiju.credentials import KeyProblem, Secret
from xinyiju.registry import PROCESS_REGISTRY
from xinyiju.e_formats import ALL_MORE, more_words  # 登记处建好以后才取得到，排在它后面

# --- 价表 ---

PRICE_CHECKED, PRICE_GOOD_UNTIL = "2026-12-24", "2027-01-07"  # 核价的日子；过了后一天要重核才准发（两周，待试验）
BEIJING = timezone(timedelta(hours=8))
MAX_OUTPUT_TOKENS = 393_216  # 两个型号一样


@dataclass(frozen=True)
class Model:
    """一个型号。价钱依次是输入命中缓存、输入没命中、输出，单位是每百万 token 几分钱，也就是每个 token 百分之几微元。"""

    name: str
    version: str
    limits: ModelLimits
    peak: tuple[int, int, int]
    idle: tuple[int, int, int]

    def cost(self, hit: int, miss: int, output: int, *, peak: bool = True) -> int:
        """向上取整到微元。"""
        rates = self.peak if peak else self.idle
        return -(-(hit * rates[0] + miss * rates[1] + output * rates[2]) // 100)


MODELS = {m.name: m for m in (
    Model("deepseek-flash", "DeepSeek-V4.1-Flash-1214", ModelLimits(1_000_000, MAX_OUTPUT_TOKENS, True), (4, 200, 800), (2, 100, 400)),
    Model("deepseek-v4-pro", "DeepSeek-V4-Pro-0813", ModelLimits(1_000_000, MAX_OUTPUT_TOKENS, False), (30, 900, 2700), (15, 450, 1350)),
)}
DEFAULT_MODEL = "deepseek-flash"


def is_peak(at: float) -> bool:
    """北京时间周一到周五 9 至 12 点、14 至 18 点。法定节假日本来算空闲，这里不认节假日，一律按贵的算。"""
    now = datetime.fromtimestamp(at, BEIJING)
    return now.weekday() < 5 and (9 <= now.hour < 12 or 14 <= now.hour < 18)


_REFUSED = {  # 对方明说没有办，再发也一样：停下说明。话是固定的，不引对方的原文
    400: "DeepSeek 说这次请求的写法或者材料不对，没有办（状态 400）。不是钥匙和余额的事，重发也没有用，请把书夹留着交给修程序的人看",
    401: "DeepSeek 不认这把钥匙（状态 401）：填错了，或者已经作废。请换一把钥匙再接着办",
    402: "DeepSeek 账户的余额不够，这一件没有办（状态 402）。请到 DeepSeek 平台看余额；充值或者换钥匙都由你自己办，办好的部分都在",
    403: "这把钥匙没有权限用这个接口（状态 403）。请换一把钥匙再接着办",
    404: "DeepSeek 说没有这个接口或者型号（状态 404），可能改版了。没有办，请先更新程序",
    413: "这一件的材料太大，DeepSeek 退回来了（状态 413），没有办。请缩小这次办的页的范围",
}
_REFUSED[422] = _REFUSED[400].replace("400", "422")
class DeepSeekConnector(ModelConnector):
    """一条 DeepSeek 连接。一次只办一件；查不到历史请求，所以 query 永远如实说不知道。"""

    def __init__(self, *, key: Callable[[], Secret | None], transport: Any = None, clock: Callable[[], float] = time.time) -> None:
        self._key = key
        self._transport = transport or Https()
        self._clock = clock
        self._store: Any = None

    @property
    def name(self) -> str:
        return NAME

    can_twin = True

    def bind_book(self, store: Any) -> None:
        """认下这一本书：图只从它的原件里取。"""
        self._store = store

    def twin(self, store: Any) -> "DeepSeekConnector":
        made = type(self)(key=self._key, transport=self._transport, clock=self._clock)
        made.bind_book(store)
        return made

    # --- 发出以前算的 ---

    def limits(self, model: str) -> ModelLimits | None:
        return self._model(model).limits

    def service(self, model: str) -> dict[str, Any] | None:
        known = MODELS.get(model)
        return None if known is None else {"host": HOST, "model": model, "version": known.version, **known.limits.__dict__,
                                           "wrap": hashlib.sha256(OUR_WAY.encode()).hexdigest()[:16]}

    @staticmethod
    def _model(name: str) -> Model:
        if name not in MODELS:
            raise CannotSend(f"DeepSeek 连接不认得型号“{name}”，没有发送")
        return MODELS[name]

    def _secret(self) -> Secret:
        try:
            secret = self._key()
        except KeyProblem as exc:
            raise CannotSend(f"{exc}。没有发送") from None
        if secret is None:
            raise CannotSend("这本书用 DeepSeek 连接办，现在没有钥匙。请先在工作台的“服务与钥匙”里填上（或者用“连接 --填钥匙”），再接着办。看进度不用钥匙")
        return secret

    def _registered(self) -> set[str]:
        return set() if self._store is None else {r[0] for r in self._store.conn.execute("SELECT original_id FROM originals")}

    def bound(self, request: ConnectorRequest) -> Bound:
        self._model(request.model_name)
        if broken_ceiling(self._store, NAME):
            raise CannotSend("先前有一件的用量超过了发出以前算的最高数，算钱的办法靠不住了，这本书不再用真连接发。"
                             "再点继续也不会发，要等程序换了算法。请把书夹留着交给修程序的人看；看进度、自己动手改书、出网页都不受影响")
        if datetime.fromtimestamp(self._clock(), BEIJING).date().isoformat() > PRICE_GOOD_UNTIL:
            raise CannotSend(f"价表是 {PRICE_CHECKED} 核的，过了 {PRICE_GOOD_UNTIL} 就要重核，现在算不准最多花多少，没有发送。请先更新程序")
        self._secret()
        return self.measure(request)

    def measure(self, request: ConnectorRequest) -> Bound:
        model = self._model(request.model_name)
        system, parts = compose(request, self._registered())
        texts = [system, *(p for p in parts if isinstance(p, str))]
        pictures = [p for p in parts if isinstance(p, Picture)]
        output = _room_for(request)
        problem = capacity_problem(model.limits, output_tokens=output, images=len(pictures),
                                   least_tokens=least_tokens(request.process_name, request.step_no, _load(request)),
                                   input_tokens=sum(map(fit_tokens, texts)) + IMAGE_TOKENS * len(pictures))
        if problem:
            raise CannotSend(problem)
        self._check_pictures(pictures, sum(6 * len(t) for t in texts))
        most = (sum(len(t.encode("utf-8", "surrogatepass")) for t in texts) + FRAME_TOKENS + PART_TOKENS * len(parts)
                + IMAGE_TOKENS * len(pictures))
        return Bound(most, output, model.cost(0, most, output))

    def _check_pictures(self, pictures: list[Picture], text_bytes: int) -> None:
        """占额以前照登记的大小和文件开头核。超了就停，不缩图。真字节到发的时候再核一遍。"""
        total = text_bytes
        edge = MAX_EDGE_WHEN_MANY if len(pictures) >= MANY_IMAGES else MAX_EDGE
        for p in pictures:
            row = self._store.conn.execute("SELECT rel_path, size_bytes FROM originals WHERE original_id = ?", (p.original_id,)).fetchone()
            size = 4 * ((int(row["size_bytes"]) + 2) // 3)
            total += size
            if size > deepseek.MAX_IMAGE_BYTES:
                raise CannotSend(f"{p.words}有 {size // 1024 // 1024} 兆，超过一张图能发的 {deepseek.MAX_IMAGE_BYTES // 1024 // 1024} 兆，没有发送，也没有缩图")
            try:
                with (self._store.book_dir / row["rel_path"]).open("rb") as f:
                    head = f.read(32)
            except OSError:
                continue  # 丢了的，派工发出以前会逐个核出来
            if head and _kind_of(head) is None:
                raise CannotSend(f"{p.words}不是能发的图片格式，没有发送")
            if head.startswith(_KINDS[0][0]) and max(int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")) > edge:
                raise CannotSend(f"{p.words}的边长超过 {edge} 像素，没有发送，也没有缩图")
        if total > deepseek.MAX_BODY_BYTES:
            raise CannotSend(f"这一步的图加起来有 {total // 1024 // 1024} 兆，超过一次能发的 {deepseek.MAX_BODY_BYTES // 1024 // 1024} 兆，没有发送，也没有缩图。请缩小这次办的范围")

    def reissue_question(self, reserved_micros: int, why: str) -> str:
        return (f"有一件发出去以后没有收到能用的回件（{why.rstrip('。')}）。对方办没办、收没收钱，这条连接查不到，所以没有自动重发；"
                f"钱先按最高的 {reserved_micros / 1_000_000:g} 元记着。光点继续不会补发它：是同意再付一次、只补发这一件，还是不补发，要你对着这一件单独定")

    # --- 发 ---

    def _body(self, request: ConnectorRequest) -> bytes:
        system, parts = compose(request, self._registered())
        content: Any = parts[0]
        if len(parts) > 1:
            content = [{"type": "text", "text": p} if isinstance(p, str) else self._image(p) for p in parts]
        body = {
            "model": request.model_name,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "thinking": {"type": "disabled"}, "stream": False, "response_format": {"type": "json_object"},
            "max_tokens": _room_for(request),
        }
        data = json.dumps(body, separators=(",", ":")).encode("ascii")
        if len(data) > deepseek.MAX_BODY_BYTES:
            raise CannotSend(f"这一步的材料有 {len(data) // 1024 // 1024} 兆，超过一次能发的大小，没有发送")
        return data

    def _image(self, picture: Picture) -> dict[str, Any]:
        data = self._store.read_original_bytes(picture.original_id)  # 自带校验值核对
        kind = _kind_of(data)
        if kind is None:
            raise CannotSend(f"{picture.words}不是能发的图片格式，没有发送")
        return {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}", "detail": "original"}}

    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        return self.send_guarded(request, nullcontext())

    def send_guarded(self, request: ConnectorRequest, gate: AbstractContextManager[None]) -> ConnectorResponse:
        """闸只包住写请求头的那一刻：停办在它以前就一个字也不发，在它以后照收照记账。等回件时不占书库。"""
        try:
            bound, secret, body = self.bound(request), self._secret(), self._body(request)
        except CannotSend as exc:
            return unsent(request.attempt_id, "connector_unavailable", str(exc))
        except Exception as exc:  # noqa: BLE001 - 图读不出、库忙：还没有发，放额停下
            return unsent(request.attempt_id, "connector_unavailable", f"拼请求时出错（{type(exc).__name__}），没有发送")
        headers = {"Authorization": f"Bearer {secret.reveal()}", "Content-Type": "application/json",
                   "Accept": "application/json", "Content-Length": str(len(body)), "Connection": "close"}
        got = exchange(request.attempt_id, "DeepSeek", self._transport.open, gate, lambda link: link.begin(headers),
                       body, total_seconds(bound.output_tokens), self._clock)
        if isinstance(got, ConnectorResponse):
            return got
        status, data, span = got
        try:
            return self._read(request, bound, status, data, span)
        except Exception as exc:  # noqa: BLE001 - 已经发出去的，看不懂就是结果不明；异常的原话可能带着回件，不留
            return unsent(request.attempt_id, "no_response", f"收到的回件看不懂（{type(exc).__name__}）")

    def _read(self, request: ConnectorRequest, bound: Bound, status: int, data: bytes, span: tuple[float, float]) -> ConnectorResponse:
        attempt = request.attempt_id
        if status != 200:
            # 请求正文已交给传输层。已知接口没有保证限流、超时或服务端错误表示
            # 拒收的回件字段，错误类型和说明都不能用来释放占额或自动重发。
            if status in _REFUSED or 300 <= status < 400:
                payload, err = _parse_error(data)
                if _contradictory_or_uncertain(payload, err):
                    return ConnectorResponse(attempt, "no_response", error_message=f"对方返回了自相矛盾或状态不明的错误（状态 {status}），说不清这一件办没办")
                words = _REFUSED.get(status, f"对方要求转到别的地址（状态 {status}），没有跟过去，也没有办。可能改版了，请先更新程序")
                return ConnectorResponse(attempt, "connector_unavailable", error_code=words, error_message=words)
            if status == 429:
                return ConnectorResponse(attempt, "no_response", error_message="对方限流（状态 429），未能确认这一件办没办，保留占额，不自动重发")
            return ConnectorResponse(attempt, "no_response", error_message=f"对方出了故障或未证明未受理（状态 {status}），说不清这一件办没办")
        reply = json.loads(data.strip() or b"null")
        problem = _odd(reply, request.model_name)
        if problem:
            return ConnectorResponse(attempt, "no_response", error_message=problem)
        model, choice = MODELS[request.model_name], reply["choices"][0]
        message, reason = choice["message"], choice["finish_reason"]
        has_output = bool(message.get("content") or message.get("reasoning_content") or message.get("refusal"))
        usage, cost = self._bill(model, reply.get("usage"), span, has_output=has_output)
        if cost is not None and (usage["prompt_tokens"] > bound.input_tokens or usage["completion_tokens"] > bound.output_tokens):
            usage[BROKEN] = deepseek.BOUND_RULES  # 照实记账，和回件一起存下；以后领活时查得到，就不再发
        refused = reason == "content_filter" or bool(message.get("refusal"))
        return ConnectorResponse(
            attempt, "ok", raw_text=message.get("content") or "", refused=refused,
            # 被打断的和写满的一样，只照原规矩留下已经写完整的部分，不当成交齐
            truncated=reason != "stop" and not refused,
            usage=usage, actual_cost_micros=cost, provider_request_id=reply["id"])

    @staticmethod
    def _bill(model: Model, usage: Any, span: tuple[float, float], *, has_output: bool = True) -> tuple[dict[str, Any], int | None]:
        """照用量推算这一次花了多少。跨过价钱变的钟点按贵的算；缺项、零耗、错型或互相矛盾就交回空，由总账按最高记、待核。"""
        noted: dict[str, Any] = {"价表": f"{model.version}，{PRICE_CHECKED} 核", "怎么算的": "没有完整的用量，先按最高记"}

        def untrusted(why: str) -> tuple[dict[str, Any], None]:
            noted["怎么算的"] = f"用量账据不可信（{why}），先按最高记"
            return noted, None

        def nonneg_int(value: Any) -> bool:
            return type(value) is int and value >= 0

        if not isinstance(usage, dict):
            return noted, None
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if prompt is None or completion is None:
            return noted, None
        if not (nonneg_int(prompt) and nonneg_int(completion)):
            return untrusted("输入或输出用量不是非负整数")
        noted.update({"prompt_tokens": prompt, "completion_tokens": completion})

        total = usage.get("total_tokens")
        if total is not None:
            if not nonneg_int(total):
                return untrusted("总用量不是非负整数")
            noted["total_tokens"] = total
            if total != prompt + completion:
                return untrusted("总用量与输入输出之和不符")

        if prompt <= 0:
            return untrusted("输入用量为零")
        if has_output and completion <= 0:
            return untrusted("有非空回件但输出用量为零")

        detail = usage.get("prompt_tokens_details")
        if detail is not None and not isinstance(detail, dict):
            return untrusted("输入明细格式不对")
        detail_dict = detail if isinstance(detail, dict) else {}

        hit_values: list[int] = []
        for raw in (usage.get("prompt_cache_hit_tokens"), detail_dict.get("prompt_cache_hit_tokens"), detail_dict.get("cached_tokens")):
            if raw is not None:
                if not nonneg_int(raw):
                    return untrusted("缓存命中用量格式不对")
                hit_values.append(raw)
        if len(set(hit_values)) > 1:
            return untrusted("上下层缓存命中用量矛盾")

        miss_values: list[int] = []
        for raw in (usage.get("prompt_cache_miss_tokens"), detail_dict.get("prompt_cache_miss_tokens")):
            if raw is not None:
                if not nonneg_int(raw):
                    return untrusted("缓存未命中用量格式不对")
                miss_values.append(raw)
        if len(set(miss_values)) > 1:
            return untrusted("上下层缓存未命中用量矛盾")

        has_hit, has_miss = bool(hit_values), bool(miss_values)
        if has_hit and has_miss:
            hit, miss = hit_values[0], miss_values[0]
            if hit + miss != prompt:
                return untrusted("缓存命中与未命中之和与输入总量不符")
        elif has_hit:
            hit = hit_values[0]
            if hit > prompt:
                return untrusted("缓存命中超过输入总量")
            miss = prompt - hit
        elif has_miss:
            miss = miss_values[0]
            if miss != prompt:
                return untrusted("只给了未命中用量且小于输入总量，缺少命中明细")
            hit = 0
        else:
            hit, miss = 0, prompt

        noted.update({"prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": miss})

        comp_detail = usage.get("completion_tokens_details")
        if comp_detail is not None:
            if not isinstance(comp_detail, dict):
                return untrusted("输出明细格式不对")
            reasoning = comp_detail.get("reasoning_tokens")
            if reasoning is not None:
                if not nonneg_int(reasoning) or reasoning > completion:
                    return untrusted("思考用量格式不对或超过输出总量")

        peak = any(map(is_peak, span))
        cost = model.cost(hit, miss, completion, peak=peak)
        if cost <= 0:
            return untrusted("推算费用为零")
        noted.update({"怎么算的": "按用量推算，不是厂家实扣", "时段": "高峰" if peak else "空闲"})
        return noted, cost

    # --- 查 ---

    def query(self, attempt_id: str, provider_request_id: str | None = None) -> ConnectorQueryResult:
        return ConnectorQueryResult(attempt_id, "unknown")


def _parse_error(data: bytes) -> tuple[Any, dict[str, Any] | None]:
    if not data or not data.strip():
        return None, None
    try:
        payload = json.loads(data)
    except ValueError:
        return None, None
    err = payload.get("error") if isinstance(payload, dict) else None
    return payload, err if isinstance(err, dict) else None


def _odd(reply: Any, asked: str) -> str | None:
    """样子不对的回件不采用，也说不清该收多少钱：按结果不明办。"""
    if reply is None:
        return "对方收下以后没有交回东西就断了"
    choices = reply.get("choices") if isinstance(reply, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message"), dict):
        return "回件的样子不对"
    if not isinstance(reply.get("id"), str) or not reply["id"].strip() or len(reply["id"]) > 200:
        return "回件没有带请求号"
    model = reply.get("model")
    if not isinstance(model, str) or model.lower() not in (asked, MODELS[asked].version.lower()):
        shown = f"，回的是 {model}" if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,60}", model) else ""
        return f"回件的型号不是要的那一个{shown}"
    message = choices[0]["message"]
    if message.get("tool_calls") or not isinstance(message.get("content"), (str, type(None))):
        return "回件的样子不对"
    if choices[0].get("finish_reason") not in ("stop", "length", "content_filter", "insufficient_system_resource", "aborted"):
        return "回件没有写明是怎么结束的"
    return None
