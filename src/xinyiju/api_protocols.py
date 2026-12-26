"""四种接口写法：请求怎样拼、回件怎样认、用量怎样归一、发出以前的上界怎样算。全是纯函数，不碰网络。

字段的依据（都没有真发过请求验证，待真验）：
- anthropic：本机随附的接口说明（2026-12-10 版）和本软件上一代的源码；版本标头 2023-06-01。
- openai：上一代源码（字段名、reasoning_effort 取 none），其余凭记忆。
- gemini：凭记忆。
- deepseek：见 deepseek.py 开头记的官方文档核对。

协议版本管鉴权、路径、请求参数和回件的样子，都写在这里；型号能做什么只看资料（connections），资料只能从这里认得的做法里点名。
没适配过的协议版本一个字也不发：要在这里添写法、在测试里添手写回件，不去试别的写法、地址或者型号。

算上界的规矩：字按 UTF-8 每个字节至多一个 Token，另加结构余量；图按这个型号“一张最多记几个”算，
官方给得出按像素算的公式的，取两者里小的。缺哪一项事实就说缺哪一项，不拿平均值顶替。
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from . import connections, deepseek
from .connector import CannotSend

ANTHROPIC_VERSION = "2023-06-01"
ADAPTED = {"anthropic": (ANTHROPIC_VERSION,), "openai": ("v1",), "gemini": ("v1beta",), "deepseek": ("v1",)}  # 写过编码、解码和手写回件的版本
THINK_ROOM = 16384  # 思考关不掉的型号，在正文要留的以外再留这么多（待试验）
MB = 1024 * 1024
MAX_BODY = {"anthropic": 32 * MB, "openai": 48 * MB, "gemini": 20 * MB, "deepseek": deepseek.MAX_BODY_BYTES}
MAX_IMAGE = {"anthropic": 5 * MB, "openai": 20 * MB, "gemini": 20 * MB, "deepseek": deepseek.MAX_IMAGE_BYTES}  # base64 后
_FACT_WORDS = {"context_tokens": "一次能装多少 Token", "max_output_tokens": "一次最多交回多少 Token",
               "sees_images": "能不能看图", "image_tokens": "一张整页图最多记几个 Token"}


def official(fact: dict[str, Any]) -> bool:
    preset = connections.OFFICIAL.get(fact["protocol"])
    return preset is not None and fact["base"] == preset["base"]


def unadapted(fact: dict[str, Any]) -> str:
    """这份说明写的协议版本有没有适配过；适配过的是空的。"""
    known = ADAPTED.get(fact["protocol"], ())
    told = fact.get("protocol_version") or connections.VERSIONS.get(fact["protocol"])
    if told in known:
        return ""
    return (f"{fact['label']}写的协议版本是 {told}，这一版程序只适配过 {'、'.join(known) or '别的写法'}，没有发送，也没有换别的写法去试。"
            "要用它得先在程序里添这一版的写法和核对样例")


# --- 思考 ---

_ON, _OFF = True, False  # 这一项请求字段发了以后，思考还会不会占输出
# 做法 → （请求里添的字段，思考会不会仍占输出）。资料的 thinking 只能写这里有的名字；空着的什么也不发，当作关不掉
THINKING: dict[str, dict[str, tuple[dict[str, Any], bool]]] = {
    "anthropic": {"effort_low": ({"output_config": {"effort": "low"}}, _ON),
                  "between_tools": ({"thinking": {"type": "between_tools"}}, _OFF),  # 这里不带工具，等于没有
                  "disabled": ({"thinking": {"type": "disabled"}}, _OFF), "none": ({}, _OFF)},  # none：不写就是不思考
    "gemini": {"level_low": ({"thinkingConfig": {"thinkingLevel": "low"}}, _ON),
               "level_minimal": ({"thinkingConfig": {"thinkingLevel": "minimal"}}, _ON),  # minimal 也不保证一点不想
               "budget_0": ({"thinkingConfig": {"thinkingBudget": 0}}, _OFF), "budget_128": ({"thinkingConfig": {"thinkingBudget": 128}}, _ON), "none": ({}, _OFF)},
    "openai": {"effort_none": ({"reasoning_effort": "none"}, _OFF), "effort_minimal": ({"reasoning_effort": "minimal"}, _ON),
               "effort_low": ({"reasoning_effort": "low"}, _ON), "none": ({}, _OFF)},
    "deepseek": {"disabled": ({"thinking": {"type": "disabled"}}, _OFF), "none": ({}, _OFF)},
}
# 别处的 OpenAI 兼容服务可以点名用的；官方地址上三样都用
PARAMS: dict[str, tuple[str, ...]] = {"anthropic": (), "openai": ("max_completion_tokens", "json_object", "detail_high"), "gemini": (), "deepseek": ()}
IMAGE_RULES = {"patch28": 28, "patch32": 32}  # 一块这么大记一个；对方缩图只会更少


def thinking(fact: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """（请求里添的字段，思考会不会仍占输出）。资料没写的什么也不添，当作会占。"""
    if "thinking" not in fact:
        return _first_release_thinking(fact)
    return THINKING[fact["protocol"]].get(fact["thinking"], ({}, _ON))


# v1.0.0 的书里那份说明没有写思考做法，那时是认名字的。在办的旧书照当时的发法接着办，只在读那种旧说明时用；换过一次单子就不再走这里。
_FIRST_ANTHROPIC = {**dict.fromkeys(("claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5"), "effort_low"), "claude-sonnet-5-5": "between_tools",
                    **dict.fromkeys(("claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-5", "claude-sonnet-4-6",
                                     "claude-haiku-5-5"), "disabled"),
                    **dict.fromkeys(("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5"), "none")}
_FIRST_GEMINI = (("gemini-3.1-pro", "level_low"), ("gemini-3-pro", "level_low"), ("gemini-3-flash", "level_minimal"),
                 ("gemini-2.5-flash", "budget_0"), ("gemini-2.5-pro", "budget_128"))
_FIRST_OPENAI = (("gpt-5.4", "effort_none"), ("gpt-5.2", "effort_none"), ("gpt-5.1", "effort_none"), ("gpt-5", "effort_minimal"), ("o3", "effort_low"), ("o4", "effort_low"))


def _first_release_thinking(fact: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    protocol, model = fact["protocol"], fact["model"]

    def named(rows: tuple[tuple[str, str], ...]) -> str | None:
        return next((way for name, way in rows if model == name or model.startswith(name + "-")), None)

    if protocol == "deepseek":
        way: str | None = "disabled"
    elif protocol == "anthropic":
        way = _FIRST_ANTHROPIC.get(re.sub(r"-[0-9]{8}$", "", model))
    elif protocol == "gemini":
        way = named(_FIRST_GEMINI)
    elif model.startswith("gpt-4.") or named((("gpt-4o", "none"), ("gpt-4", "none"))):
        way = "none"
    else:
        way = named(_FIRST_OPENAI) if official(fact) else None
    return THINKING[protocol].get(way, ({}, _ON))


# --- 上界 ---


def missing(fact: dict[str, Any], images: bool) -> list[str]:
    """办这一步要用、而说明里没有的事实，用读者看得懂的叫法列出来。"""
    needed = ["context_tokens", "max_output_tokens", *(("sees_images",) if images else ())]
    if images and fact.get("sees_images"):
        needed.append("image_tokens")
    return [_FACT_WORDS[k] for k in needed if fact.get(k) is None]


def need(fact: dict[str, Any], images: bool) -> None:
    if words := unadapted(fact):
        raise CannotSend(words)
    lacking = missing(fact, images)
    if lacking:
        raise CannotSend(f"{fact['label']}的模型 {fact['model']} 还缺“{'”“'.join(lacking)}”，算不出最多用多少，没有发送。"
                         "请到“模型服务”里这个模型的那几格填上，再到“更换服务或模型”里重新确认一次")


def output_bound(fact: dict[str, Any], room: int) -> int:
    """请求里写的输出封顶。思考关不掉的，在正文要留的以外再留一份，封到型号上限；正文本身就超了的照原数交回，由预先核装不装得下的那一步说。"""
    most = fact.get("max_output_tokens")
    if not thinking(fact)[1]:
        return room
    extra = room + THINK_ROOM
    return extra if most is None else (min(extra, most) if room <= most else room)


def image_bound(fact: dict[str, Any], size: tuple[int, int] | None) -> int:
    """一张图最多记几个 Token。size 是发出去那张图的宽高；认不出宽高的、没有公式的，照型号的封顶。"""
    cap = fact["image_tokens"]
    if size is None or not official(fact):
        return cap
    if "images" in fact:
        edge = IMAGE_RULES.get(fact["images"]["rule"])
    else:  # v1.0.0 的书里那份说明没有写公式，照当时的办法
        edge = {"anthropic": 28, "openai": 32}.get(fact["protocol"])
        if edge == 32 and not re.fullmatch(r"gpt-5\.4(-[0-9]{4}-[0-9]{2}-[0-9]{2})?", fact["model"]):
            edge = None
    if edge is None:
        return cap
    width, height = size
    return min(cap, -(-width // edge) * -(-height // edge))


def picture_limits(fact: dict[str, Any], count: int) -> tuple[int | None, int, tuple[str, ...]]:
    """（一次最多几张，边长上限，收哪几种格式）。程序里各写法的保守数和资料里写的，取严的那一头。"""
    if fact["protocol"] == "anthropic":
        edge = 2000 if count > 20 else 8000
    else:
        edge = deepseek.MAX_EDGE_WHEN_MANY if count >= deepseek.MANY_IMAGES else deepseek.MAX_EDGE
    told = fact.get("images") or {}
    return told.get("max_count"), min(edge, told.get("max_edge") or edge), tuple(told.get("formats") or connections.FORMATS)


def text_bound(texts: list[str], parts: int) -> int:
    return (sum(len(t.encode("utf-8", "surrogatepass")) for t in texts) + deepseek.FRAME_TOKENS + deepseek.PART_TOKENS * parts)


# --- 请求 ---


def path(fact: dict[str, Any]) -> str:
    root = urlsplit(fact["base"]).path
    if fact["protocol"] == "anthropic":
        return root + "/messages"
    if fact["protocol"] == "gemini":
        return f"{root}/models/{quote(fact['model'], safe='')}:generateContent"
    return root + "/chat/completions"


def headers(fact: dict[str, Any], key: str) -> dict[str, str]:
    """钥匙只进标头，不进网址和正文。"""
    auth = {"anthropic": {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
            "gemini": {"x-goog-api-key": key}}.get(fact["protocol"], {"Authorization": f"Bearer {key}"})
    return {**auth, "Content-Type": "application/json", "Accept": "application/json"}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _openai_way(fact: dict[str, Any]) -> dict[str, Any]:
    """官方和第三方兼容的差别只在这里：官方认地址，别处照资料点名的来，没点的不发。"""
    if fact["protocol"] == "deepseek":
        return {"limit": "max_tokens", "json": True, "detail": "original"}
    uses = PARAMS["openai"] if official(fact) else tuple(fact.get("params") or ())
    return {"limit": "max_completion_tokens" if "max_completion_tokens" in uses else "max_tokens", "json": "json_object" in uses,
            "detail": "high" if "detail_high" in uses else None}


CACHE_MARK = {"type": "ephemeral", "ttl": "5m"}  # 唯一核过价的写法；放在哪里只有 encode 定
_CACHE_KEY = b'"cache_control":'  # 正文里的引号都带反斜杠，数得到的只会是真的字段名


def encode(fact: dict[str, Any], system: str, parts: list[Any], output: int, *, cached: bool = False) -> bytes:
    """parts 里是字，或者（图片类型，图的字节）。cached：在说明末尾放一处缓存断点，见 cache_policy；别的一个字不变。"""
    protocol, extra = fact["protocol"], thinking(fact)[0]
    if cached and protocol != "anthropic":
        raise CannotSend("这种接口写法没有核过主动缓存，没有发送")
    plain = len(parts) == 1 and isinstance(parts[0], str)
    if protocol == "anthropic":
        content: Any = parts[0] if plain else [
            {"type": "text", "text": p} if isinstance(p, str) else
            {"type": "image", "source": {"type": "base64", "media_type": p[0], "data": _b64(p[1])}} for p in parts]
        body = {"model": fact["model"], "max_tokens": output, "system": [{"type": "text", "text": system, "cache_control": CACHE_MARK}] if cached else system,
                "messages": [{"role": "user", "content": content}], **extra}
    elif protocol == "gemini":
        made = [{"text": p} if isinstance(p, str) else {"inlineData": {"mimeType": p[0], "data": _b64(p[1])}} for p in parts]
        config = {"maxOutputTokens": output, "responseMimeType": "application/json", **extra}
        if not plain:
            config["mediaResolution"] = "MEDIA_RESOLUTION_HIGH"
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": made}],
                "generationConfig": config}
    else:
        way = _openai_way(fact)
        detail = {"detail": way["detail"]} if way["detail"] else {}
        content = parts[0] if plain else [
            {"type": "text", "text": p} if isinstance(p, str) else
            {"type": "image_url", "image_url": {"url": f"data:{p[0]};base64,{_b64(p[1])}", **detail}} for p in parts]
        body = {"model": fact["model"], "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
                "stream": False, way["limit"]: output, **extra}
        if way["json"]:
            body["response_format"] = {"type": "json_object"}
    return json.dumps(body, separators=(",", ":")).encode("ascii")


# 占额算过价的请求只有这几样；多出一样，最坏花多少就不再是那个数
_PRICED = frozenset({"model", "max_tokens", "system", "messages", "output_config", "thinking"})


def marks_wrong(body: bytes, cached: bool) -> bool:
    """断点的个数和定下的对不上：没说要带的一处也不许有，说了要带的正好一处。"""
    return body.count(_CACHE_KEY) != cached


def unpriced(body: bytes, *, cached: bool = False) -> list[str]:
    """编码好的 Anthropic 请求里，金额保护没有算过价的项：最外层认不得的，和哪一层里的缓存标记。

    cached：过闸时核过价的那一处断点（说明末尾、五分钟）不算；位置、期限差一点，或者另外还有，照样算。
    """
    told = json.loads(body)
    system = told.get("system")
    if cached and isinstance(system, list) and len(system) == 1 and system[0] == {"type": "text", "text": system[0].get("text"), "cache_control": CACHE_MARK}:
        told["system"] = system[0]["text"]
    found, rest = sorted(set(told) - _PRICED), [told.get("system"), told.get("messages")]
    while rest:
        value = rest.pop()
        if isinstance(value, dict):
            if "cache_control" in value:
                return [*found, "cache_control"]
            rest.extend(value.values())
        elif isinstance(value, list):
            rest.extend(value)
    return found


# --- 回件 ---


class _Twice(dict):
    """同一个名字写了两遍、值还不一样的那一层。"""

    names: frozenset[str] = frozenset()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    made: dict[str, Any] = {}
    twice = set()
    for name, value in pairs:
        # 序列化只看得到折叠后的值，不能让后来的同值对象抹掉前一份里的冲突。
        if name in made and (doubled(made[name]) or json.dumps(made[name], sort_keys=True) != json.dumps(value, sort_keys=True)):
            twice.add(name)
        made[name] = value
    if not twice:
        return made
    marked = _Twice(made)
    marked.names = frozenset(twice)
    return marked


def parse_json(data: bytes) -> Any:
    return json.loads(data.strip() or b"null", object_pairs_hook=_pairs)


def doubled(value: Any) -> bool:
    if isinstance(value, _Twice):
        return True
    if isinstance(value, dict):
        return any(map(doubled, value.values()))
    return isinstance(value, list) and any(map(doubled, value))


def refusal_in_doubt(data: bytes, *, whole: bool = True) -> bool:
    """退回的话里有没有“其实收下了、办了、计费了”的迹象。有就不能放占额。

    whole：传输那一头核过是收齐了的。没有凭据、又像 JSON 却解不开的，可能是半份，后半说了什么不知道，也算有。
    """
    try:
        payload = parse_json(data) if data.strip() else None
    except (ValueError, RecursionError):
        return not whole and data.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] in (b"{", b"[")
    if isinstance(payload, list) and len(payload) == 1:
        payload = payload[0]
    if not isinstance(payload, dict):
        return False
    err = payload.get("error")
    err = err if isinstance(err, dict) else None
    seen = ("usage", "usageMetadata", "choices", "content", "candidates", "output", "responseId")
    return (doubled(payload) or any(k in payload and payload[k] not in (None, [], "") for k in seen)
            or bool(err and (err.get("usage") or err.get("usageMetadata")))
            or deepseek._contradictory_or_uncertain(payload, err))


EXTRA = "认不得的计费项"  # 记在用量里的名字：Token 照记，钱说不准


@dataclass
class Reply:
    """认出来的回件。problem 非空的按结果不明办；counts 为空是用量靠不住，why 说为什么。"""

    problem: str | None = None
    text: str = ""
    refused: bool = False
    truncated: bool = False
    request_id: str | None = None
    counts: dict[str, int] | None = None
    why: str = ""
    raw_usage: Any = None
    model: str | None = None  # 对方说是哪个型号办的
    extra: list[str] = field(default_factory=list)  # 用量里认不得而又不是零的项：Token 照记，钱说不准


class _Odd(Exception):
    pass


class _Untrusted(Exception):
    pass


def decode(fact: dict[str, Any], data: bytes, *, cached: bool = False) -> Reply:
    """cached：这一件带了缓存断点，回件必须写明写了几个、读了几个；没写的不当零。"""
    try:
        reply = parse_json(data)
    except (ValueError, RecursionError):
        return Reply("回件不是完整的 JSON")
    if reply is None:
        return Reply("对方收下以后没有交回东西就断了")
    if not isinstance(reply, dict):
        return Reply("回件的样子不对")
    protocol = fact["protocol"]
    usage_key = "usageMetadata" if protocol == "gemini" else "usage"
    if (isinstance(reply, _Twice) and reply.names - {usage_key}) or any(doubled(v) for k, v in reply.items() if k != usage_key):
        return Reply("回件里同一项写了两遍而且不一样")
    made = Reply(raw_usage=reply.get(usage_key))
    try:
        made.request_id = _ident(reply.get("responseId" if protocol == "gemini" else "id"))
        made.model = _model_matches(fact, reply.get("modelVersion" if protocol == "gemini" else "model"))
        has_output = _READERS.get(protocol, _read_openai)(reply, made)
    except _Odd as exc:
        made.problem = str(exc)
        return made
    try:
        if doubled(made.raw_usage) or (isinstance(reply, _Twice) and usage_key in reply.names):
            raise _Untrusted("同一项写了两遍而且不一样")
        made.extra = _extras(protocol, made.raw_usage)
        made.counts = _counts(protocol, made.raw_usage)
        if cached and (lost := [k for k in ("cache_creation_input_tokens", "cache_read_input_tokens") if made.raw_usage.get(k) is None]):
            raise _Untrusted(f"带了缓存断点，却没有报 {'、'.join(lost)}")
        if made.counts["input"] + made.counts["cache_read"] + made.counts["cache_write"] <= 0:
            raise _Untrusted("输入用量为零")
        if has_output and made.counts["output"] <= 0:
            raise _Untrusted("有非空回件但输出用量为零")
    except _Untrusted as exc:
        made.counts, made.why = None, str(exc)
    return made


def _ident(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or not value.isprintable():
        raise _Odd("回件没有带请求号")
    return value


def _model_matches(fact: dict[str, Any], reported: Any) -> str:
    """回的型号要是要的那一个，或者资料里准许的别名。另照各家的写法认带日期、版次的同一个：
    anthropic 名后加 -八位日期；openai 加 -年-月-日；gemini 加 -三位版次（要的名字本身不带版次时）。别的一律不认。
    """
    asked, protocol = fact["model"], fact["protocol"]
    if isinstance(reported, str):
        name = reported.removeprefix("models/") if protocol == "gemini" else reported
        aliases = fact.get("aliases")
        if aliases is None and protocol == "deepseek":  # v1.0.0 的说明没有别名这一项，那时认价表里记着的版本名
            aliases = [known.version] if (known := deepseek.MODELS.get(asked)) else []
        dated = {"anthropic": r"-[0-9]{8}", "openai": r"-[0-9]{4}-[0-9]{2}-[0-9]{2}",
                 "gemini": None if re.search(r"-[0-9]{3}$", asked) else r"-[0-9]{3}"}.get(protocol)
        loose = protocol in ("openai", "deepseek")  # 这两种写法的服务有的改了大小写交回来
        same = (lambda a, b: a.lower() == b.lower()) if loose else (lambda a, b: a == b)
        if any(same(name, x) for x in (asked, *(aliases or ()))) or (dated and re.fullmatch(re.escape(asked) + dated, name, re.I if loose else 0)):
            return reported
    shown = f"，回的是 {reported}" if isinstance(reported, str) and re.fullmatch(r"[A-Za-z0-9._/-]{1,60}", reported) else ""
    raise _Odd(f"回件的型号不是要的那一个{shown}")


def _read_anthropic(reply: dict[str, Any], made: Reply) -> bool:
    blocks, stop = reply.get("content"), reply.get("stop_reason")
    if reply.get("type") != "message" or not isinstance(blocks, list) or not all(isinstance(b, dict) for b in blocks):
        raise _Odd("回件的样子不对")
    if any(b.get("type") not in ("text", "thinking", "redacted_thinking") for b in blocks):
        raise _Odd("回件里有没有要过的东西（工具调用一类）")
    texts = [b.get("text") for b in blocks if b["type"] == "text"]
    if not all(isinstance(t, str) for t in texts):
        raise _Odd("回件的样子不对")
    if stop not in ("end_turn", "max_tokens", "stop_sequence", "refusal", "model_context_window_exceeded"):
        named = f"（{stop}）" if isinstance(stop, str) and re.fullmatch(r"[a-z_]{1,60}", stop) else ""
        raise _Odd(f"回件没有写明是怎么结束的，或者是没见过的结束法{named}，不当成办完")
    made.text, made.refused = "".join(texts), stop == "refusal"
    made.truncated = stop not in ("end_turn", "refusal")
    return bool(blocks)


def _read_openai(reply: dict[str, Any], made: Reply) -> bool:
    choices = reply.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise _Odd("回件的样子不对（要正好一份答复）")
    message, finish = choices[0].get("message"), choices[0].get("finish_reason")
    if not isinstance(message, dict) or not isinstance(message.get("content"), (str, type(None))):
        raise _Odd("回件的样子不对")
    if message.get("tool_calls") or message.get("function_call"):
        raise _Odd("回件里有没有要过的东西（工具调用一类）")
    if finish not in ("stop", "length", "content_filter", "insufficient_system_resource", "aborted"):
        raise _Odd("回件没有写明是怎么结束的")
    made.text = message.get("content") or ""
    made.refused = finish == "content_filter" or bool(message.get("refusal"))
    made.truncated = finish != "stop" and not made.refused
    return bool(message.get("content") or message.get("reasoning_content") or message.get("refusal"))


_GEMINI_REFUSED = ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY")


def _read_gemini(reply: dict[str, Any], made: Reply) -> bool:
    feedback, candidates = reply.get("promptFeedback"), reply.get("candidates")
    blocked = isinstance(feedback, dict) and bool(feedback.get("blockReason"))
    if blocked and not candidates:
        made.refused = True
        return False
    if blocked or not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
        raise _Odd("回件的样子不对（要正好一份答复）")
    finish, content = candidates[0].get("finishReason"), candidates[0].get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else None
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        raise _Odd("回件的样子不对")
    if any(set(p) - {"text", "thought", "thoughtSignature"} for p in parts):
        raise _Odd("回件里有没有要过的东西（工具调用一类）")
    texts = [p.get("text", "") for p in parts if not p.get("thought")]
    if not all(isinstance(t, str) for t in texts):
        raise _Odd("回件的样子不对")
    if finish not in ("STOP", "MAX_TOKENS", "OTHER", "LANGUAGE", *_GEMINI_REFUSED):
        raise _Odd("回件没有写明是怎么结束的")
    made.text, made.refused = "".join(texts), finish in _GEMINI_REFUSED
    made.truncated = finish != "STOP" and not made.refused
    return bool(parts)


_READERS = {"anthropic": _read_anthropic, "gemini": _read_gemini}


# --- 用量 ---

MOST_TOKENS = 10**12  # 一件回件报的数，单项、合计都到这里为止，和读者能写的上限同一个顶；再大就是乱写的，也存不进账


def _number(source: dict[str, Any], name: str, default: int | None = None) -> int | None:
    """缺着的给 default；写了的必须是非负整数（布尔不算）。"""
    value = source.get(name)
    if value is None:
        return default
    if type(value) is not int or value < 0:
        raise _Untrusted(f"{name} 不是非负整数")
    if value > MOST_TOKENS:
        raise _Untrusted(f"{name} 大得不像真的")
    return value


def _required(source: dict[str, Any], name: str) -> int:
    value = _number(source, name)
    if value is None:
        raise _Untrusted(f"缺 {name}")
    return value


def _part(source: dict[str, Any], name: str) -> dict[str, Any]:
    value = source.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _Untrusted(f"{name} 的样子不对")
    return value


def _agree(values: list[int | None], what: str) -> int | None:
    found = {v for v in values if v is not None}
    if len(found) > 1:
        raise _Untrusted(f"上下层的{what}互相矛盾")
    return found.pop() if found else None


_TERMS = ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
_KNOWN = {
    "anthropic": {"": ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "total_tokens"),
                  "cache_creation": _TERMS, "output_tokens_details": ("thinking_tokens",)},
    "openai": {"": ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"),
               "prompt_tokens_details": ("cached_tokens", "cache_write_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "text_tokens", "image_tokens"),
               "prompt_tokens_details.cache_creation": _TERMS,
               "completion_tokens_details": ("reasoning_tokens", "text_tokens", "accepted_prediction_tokens", "rejected_prediction_tokens")},
    "gemini": {"": ("promptTokenCount", "cachedContentTokenCount", "candidatesTokenCount", "thoughtsTokenCount", "totalTokenCount", "toolUsePromptTokenCount")},
}
_BY_KIND = ("promptTokensDetails", "candidatesTokensDetails", "cacheTokensDetails")  # gemini 按文字、图分的明细，总数里已经有


def _extras(protocol: str, usage: Any) -> list[str]:
    """用量里不认得而又带着非零数的项，写明在哪一层。只有字的说明项不算。"""
    known, found = _KNOWN["openai" if protocol == "deepseek" else protocol], []

    def look(part: dict[str, Any], where: str) -> None:
        for key, value in part.items():
            at = f"{where}.{key}" if where else key
            if key in known.get(where, ()) or (protocol == "gemini" and key in _BY_KIND):
                continue
            if isinstance(value, dict):
                look(value, at)
            elif isinstance(value, list) or (isinstance(value, (int, float)) and value and value is not True):
                found.extend([at[:80]] if value else [])

    if isinstance(usage, dict):
        look(usage, "")
    return found


def _split(source: dict[str, Any], write: int | None) -> None:
    """缓存写的期限明细加起来要等于总数；明细是总数里面的，不另加。"""
    split = _part(source, "cache_creation")
    if split and sum(_number(split, k, 0) for k in split) != write:
        raise _Untrusted("缓存写入的分项和总数对不上")


def _counts(protocol: str, usage: Any) -> dict[str, int]:
    """归一成 input（不含缓存）、cache_read、cache_write、output（含思考）、reasoning（output 里面的）。"""
    if not isinstance(usage, dict):
        raise _Untrusted("没有用量")
    if protocol == "anthropic":
        fresh, output = _required(usage, "input_tokens"), _required(usage, "output_tokens")
        read, write = _number(usage, "cache_read_input_tokens", 0), _number(usage, "cache_creation_input_tokens", 0)
        _split(usage, write)
        reasoning = _number(_part(usage, "output_tokens_details"), "thinking_tokens", 0)
        total = fresh + read + write + output
    elif protocol == "gemini":
        prompt, total = _required(usage, "promptTokenCount"), _required(usage, "totalTokenCount")
        answered, reasoning = _number(usage, "candidatesTokenCount", 0), _number(usage, "thoughtsTokenCount", 0)
        read, write, output = _number(usage, "cachedContentTokenCount", 0), 0, answered + reasoning
        if _number(usage, "toolUsePromptTokenCount", 0):
            raise _Untrusted("出现了没有要过的工具用量")
        if total != prompt + output:
            raise _Untrusted("总用量和分项之和对不上")
        fresh = prompt - read
    else:
        prompt, output = _required(usage, "prompt_tokens"), _required(usage, "completion_tokens")
        detail, out_detail = _part(usage, "prompt_tokens_details"), _part(usage, "completion_tokens_details")
        _agree([prompt, _number(usage, "input_tokens")], "输入总量")
        _agree([output, _number(usage, "output_tokens")], "输出总量")
        hit = _agree([_number(usage, "prompt_cache_hit_tokens"), _number(detail, "prompt_cache_hit_tokens"),
                      _number(detail, "cached_tokens")], "缓存命中数")
        miss = _agree([_number(usage, "prompt_cache_miss_tokens"), _number(detail, "prompt_cache_miss_tokens")], "缓存未命中数")
        read, write = hit or 0, _number(detail, "cache_write_tokens", 0)
        _split(detail, write)
        if miss is not None and miss != prompt - read:
            raise _Untrusted("缓存命中和未命中之和与输入总量对不上")
        fresh = prompt - read - write
        reasoning = _number(out_detail, "reasoning_tokens", 0)
        total = _number(usage, "total_tokens", prompt + output)
        if total != prompt + output:
            raise _Untrusted("总用量和分项之和对不上")
    if total > MOST_TOKENS:
        raise _Untrusted("总用量大得不像真的")
    if fresh < 0:
        raise _Untrusted("缓存用量大于输入总量")
    if reasoning > output:
        raise _Untrusted("思考用量超过输出总量")
    stated = _number(usage, "total_tokens")
    if protocol == "anthropic" and stated is not None and stated != total:
        raise _Untrusted("总用量和分项之和对不上")
    return {"input": fresh, "cache_read": read, "cache_write": write, "output": output, "reasoning": reasoning}
