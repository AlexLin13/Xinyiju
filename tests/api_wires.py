"""新连接的测试共用：假钥匙、不联网的假传输、照各家写法手写的原始回件。不含用例。

回件一律是手写的 JSON 原文，只把几个数和字填进去，不用被测代码拼。
"""

from __future__ import annotations

import json
from typing import Any

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from xinyiju import connections
from xinyiju.api_connector import ApiConnector
from xinyiju.credentials import Secret

FAKE_KEY = "sk" + "-" + "fakeapimark0123456789abcdefFAKE"  # 虚构的

MODELS = {"anthropic": "claude-opus-5-6", "openai": "gpt-5.4-2026-03-05", "gemini": "gemini-3-flash-preview",
          "deepseek": "deepseek-flash", "other": "vendor/some-model"}
THIRD = "https://third.example.invalid/v1"


def fact(which: str, **over: Any) -> dict[str, Any]:
    if which == "other":
        made = {"connection": "openai-1", "label": "别家兼容服务", "protocol": "openai", "base": THIRD, "model": MODELS[which],
                "sees_images": True, "context_tokens": 200_000, "max_output_tokens": 64_000, "image_tokens": 3000,
                "basis": "你填的"}
    else:
        preset = connections.OFFICIAL[which]
        model = next(m for m in preset["models"] if m["name"] == MODELS[which])
        made = {"connection": which, "label": preset["label"], "protocol": preset["protocol"], "base": preset["base"],
                "model": model["name"], **{k: v for k, v in model.items() if k != "name"}}
    made.update(over)
    made.setdefault("host", connections.host_of(made["base"]))
    return made


def ref(f: dict[str, Any]) -> str:
    return f"{f['connection']}/{f['model']}"


# --- 手写回件 ---


def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def anthropic(text: str = "{}", *, model: str = MODELS["anthropic"], stop: str = "end_turn", usage: str | None = None) -> bytes:
    used = usage or ('{"input_tokens":70,"cache_creation_input_tokens":20,"cache_read_input_tokens":10,"output_tokens":50,'
                     '"cache_creation":{"ephemeral_5m_input_tokens":20,"ephemeral_1h_input_tokens":0},'
                     '"output_tokens_details":{"thinking_tokens":5},"service_tier":"standard"}')
    return ('{"id":"msg_01AbC","type":"message","role":"assistant","model":' + _quoted(model) +
            ',"content":[{"type":"text","text":' + _quoted(text) + '}],"stop_reason":' + _quoted(stop) +
            ',"stop_sequence":null,"usage":' + used + '}').encode()


def openai(text: str = "{}", *, model: str = MODELS["openai"], finish: str = "stop", usage: str | None = None,
           refusal: str | None = None) -> bytes:
    used = usage or ('{"prompt_tokens":100,"completion_tokens":50,"total_tokens":150,'
                     '"prompt_tokens_details":{"cached_tokens":10,"audio_tokens":0},'
                     '"completion_tokens_details":{"reasoning_tokens":5}}')
    message = '{"role":"assistant","content":' + _quoted(text) + ',"refusal":' + json.dumps(refusal) + '}'
    return ('{"id":"chatcmpl-9x","object":"chat.completion","created":1,"model":' + _quoted(model) +
            ',"choices":[{"index":0,"message":' + message + ',"logprobs":null,"finish_reason":' + _quoted(finish) +
            '}],"usage":' + used + '}').encode()


def gemini(text: str = "{}", *, model: str = MODELS["gemini"], finish: str = "STOP", usage: str | None = None) -> bytes:
    used = usage or ('{"promptTokenCount":100,"cachedContentTokenCount":10,"candidatesTokenCount":45,"thoughtsTokenCount":5,'
                     '"totalTokenCount":150,"promptTokensDetails":[{"modality":"TEXT","tokenCount":100}]}')
    return ('{"candidates":[{"content":{"parts":[{"text":' + _quoted(text) + ',"thoughtSignature":"c2ln"}],"role":"model"},'
            '"finishReason":' + _quoted(finish) + ',"index":0}],"usageMetadata":' + used +
            ',"modelVersion":' + _quoted(model) + ',"responseId":"resp-77"}').encode()


def deepseek(text: str = "{}", *, model: str = MODELS["deepseek"], finish: str = "stop", usage: str | None = None) -> bytes:
    used = usage or ('{"prompt_tokens":100,"completion_tokens":50,"total_tokens":150,"prompt_cache_hit_tokens":10,'
                     '"prompt_cache_miss_tokens":90}')
    return ('{"id":"ds-1","object":"chat.completion","created":1,"model":' + _quoted(model) +
            ',"choices":[{"index":0,"finish_reason":' + _quoted(finish) + ',"message":{"role":"assistant","content":' +
            _quoted(text) + '}}],"usage":' + used + '}').encode()


def other(text: str = "{}", **over: Any) -> bytes:
    return openai(text, **{"model": MODELS["other"], **over})


REPLY = {"anthropic": anthropic, "openai": openai, "gemini": gemini, "deepseek": deepseek, "other": other}
# 默认回件里的数：没走缓存的输入、缓存读、缓存写、输出、其中思考
COUNTS = {"anthropic": (70, 10, 20, 50, 5), "openai": (90, 10, 0, 50, 5), "gemini": (90, 10, 0, 50, 5),
          "deepseek": (90, 10, 0, 50, 0), "other": (90, 10, 0, 50, 5)}


class ApiWire:
    """假传输：在最后的发送边界上记下连去哪里、写了什么头和正文，照剧本交回。

    剧本每项是正文（按 200 回）、（状态，正文）、（状态，正文，回话标头）、要抛的异常；用完了用 answer(正文) 现答。
    """

    def __init__(self, *script: Any, answer: Any = None) -> None:
        self.script, self.answer = list(script), answer
        self.sent: list[dict[str, Any]] = []
        self.opened = 0

    def open(self, fact: dict[str, Any]) -> "_Link":
        self.opened += 1
        return _Link(self, fact)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(s["body"]) for s in self.sent]


class _Link:
    def __init__(self, wire: ApiWire, fact: dict[str, Any]) -> None:
        self.wire = wire
        self.now = {"base": fact["base"], "path": None, "headers": None, "body": b""}
        self.headers: dict[str, str] = {}  # 回话的标头，收到以后才有

    def begin(self, method_path: str, headers: dict[str, str]) -> None:
        self.now.update(path=method_path, headers=headers)
        self.wire.sent.append(self.now)

    def write(self, body: bytes) -> None:
        self.now["body"] = body

    def read(self, seconds: float) -> tuple[int, bytes]:
        step = self.wire.script.pop(0) if self.wire.script else self.wire.answer(self.now["body"])
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, bytes):
            return 200, step
        if len(step) == 3:
            self.headers = step[2]
        return step[0], step[1]

    def close(self) -> None:
        pass


def connector(wire: Any, facts: dict[str, dict[str, Any]], *, keys: dict[tuple[str, str], str] | None = None,
              rates: dict[str, Any] | None = None) -> ApiConnector:
    """钥匙按（连接号，地址）认；不给 keys 就是书里每条说明都有同一把假钥匙。"""
    held = keys if keys is not None else {(f["connection"], f["base"]): FAKE_KEY for f in facts.values()}

    def key(f: dict[str, Any]) -> Secret | None:
        found = held.get((f["connection"], f["base"]))
        return Secret(found) if found else None

    return ApiConnector(key=key, services=lambda store: facts, rates=(rates or {}).get, transport=wire,
                        known=lambda ref: None)  # 不去读这台电脑上的连接表
