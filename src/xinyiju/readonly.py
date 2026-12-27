"""不计费的只读请求：查批次进度、取结果文件、列型号。只发 GET，不带正文，钥匙只进标头。

连法、时限、长度核对、大小上限和发送用同一套：只连服务说明里那个主机，校验证书，不跟跳转，不看代理设置。
不记日志、不进书库、不自己重试；停着的书也能用，要不要问由调用的人定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import api_connector, api_protocols, deepseek
from .credentials import Secret

_PATH = re.compile(r"/(?!/)[\x21-\x7e]*")


@dataclass(frozen=True)
class Answer:
    """有 status 的是对方回了话（任何状态码都照实交回）；没有的是没拿到完整的回话，kind 和 words 说是哪一种。"""

    status: int | None
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)  # 名字一律小写
    whole: bool = False  # 长度核得上（说了字节数，或者分块收到了收尾）；只靠关线收尾的是假，收没收齐说不准
    kind: str = ""  # deepseek.KINDS 里的一个
    words: str = ""


def get(fact: dict[str, Any], key: Secret, path: str, *, max_bytes: int | None = None,
        seconds: float = deepseek.TOTAL_SECONDS, transport: Any = None) -> Answer:
    """向服务说明里那个主机读一次。path 从主机根算起，可以带问号后面的参数；seconds 是等回话到收完的总时限。

    网络上的事都交回 Answer，不抛异常；路径或钥匙写得不对是调用的人错了，抛 ValueError。
    """
    secret = key.reveal()
    if not secret or not _PATH.fullmatch(path) or "#" in path or "\\" in path or secret in path:
        raise ValueError("只读请求的路径要从 / 开头写在同一主机上，不带空格、井号和钥匙")
    link = None
    try:
        headers = api_protocols.headers(fact, secret)
        del headers["Content-Type"]  # 没有正文
        link = (transport or api_connector.ApiTransport()).open(fact)
        link.get(path, headers)
        status, body = link.read(seconds, max_bytes)
        told, whole = {name.lower(): value for name, value in link.headers.items()}, link.whole
    except Exception as exc:  # noqa: BLE001 - 异常的原话一律不留：里面可能夹着请求头或者回件
        kind = deepseek.kind_of(exc)
        return Answer(None, kind=kind, words=deepseek.KINDS[kind])
    finally:
        if link is not None:
            link.close()
    # 对方要是把钥匙抄回来，交出去以前抹掉
    echoed = api_connector._spelled(secret)

    def wipe(text: str) -> str:
        return echoed.sub(api_connector._BLANK, text)

    return Answer(status, wipe(body.decode("latin-1")).encode("latin-1"), {name: wipe(value) for name, value in told.items()}, whole)
