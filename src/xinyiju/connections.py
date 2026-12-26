"""这台电脑上的连接表：连到哪家、什么协议、有哪些型号、各自的容量和费率。不含钥匙。

官方接口地址只许写在这个文件里（deepseek.py 的旧连接除外）。
办书只认书里带的那份服务说明；这张表只在开工、换连接时读一次。

表里的型号事实分两种来处，都写在 basis 里，除了写明真跑过的，都没有真发过请求验证：
- 别处核过的（deepseek.py 里记的官方文档核对、本机随附的接口说明、本软件上一代的源码）；
- 凭记忆写的。
拿不准的写 None，发到要用它的那一步会停下来请读者填。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

from . import deepseek

FILE, LOCK = "连接.json", "连接.lock"
APP_DIR = "新译局第二代"
PROTOCOLS = {"anthropic": "Anthropic Messages", "openai": "OpenAI Chat Completions 及兼容",
             "gemini": "Google Gemini generateContent", "deepseek": "DeepSeek"}
CAPACITY = ("context_tokens", "max_output_tokens", "image_tokens")  # 正整数或不知道
RATE_KEYS = ("input", "output", "cache_read", "cache_write", "cache_write_1h")  # 每百万 Token 几块；缓存写分五分钟（cache_write）和一小时两档
RATE_ABOUT = ("currency", "conditions", "checked", "source")  # 这个价是哪种币（空着是美元）、适用什么条件、哪天确认的、从哪里抄的
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")
_MONEY = re.compile(r"[0-9]{1,6}(\.[0-9]{1,8})?")
_thread_lock = threading.RLock()


class ConnectionProblem(ValueError):
    """连接表读写、填写上的毛病。话是说给读者听的。"""


def _model(name: str, sees: bool | None, context: int | None, output: int | None, image: int | None, basis: str) -> dict[str, Any]:
    return {"name": name, "sees_images": sees, "context_tokens": context, "max_output_tokens": output,
            "image_tokens": image, "basis": basis}


_SKILL = "本机随附的接口说明（2026-12-10 版），未真验"
_RUN = "本机随附的接口说明（2026-12-10 版）；2026-12-25 真跑两本书，其中 482 件逐件核过用量，都没有超过上界"
_OPENAI = "型号名和容量没有逐项对过官方文档，容量取保守值，未真验"
_GEMINI = "型号名和容量没有对过官方文档，未真验"
_DEEPSEEK = "2026-12-24 查官方文档核定（见 deepseek.py 开头），未真验调用"

OFFICIAL: dict[str, dict[str, Any]] = {
    "anthropic": {"label": "Anthropic 官方", "protocol": "anthropic", "base": "https://api.anthropic.com/v1", "models": [
        _model("claude-opus-5-6", True, 1_000_000, 128_000, 4784, _RUN),
        _model("claude-sonnet-5-6", True, 1_000_000, 128_000, 4784, _SKILL),
        _model("claude-haiku-5-5", True, 1_000_000, 128_000, 4784, _SKILL),
    ]},
    "openai": {"label": "OpenAI 官方", "protocol": "openai", "base": "https://api.openai.com/v1", "models": [
        _model("gpt-5.4-2026-03-05", True, 400_000, 128_000, 2500, _OPENAI),
        _model("gpt-5.4-mini-2026-03-17", True, 400_000, 128_000, None, _OPENAI + "；看图最多记几个 Token 不知道"),
    ]},
    "gemini": {"label": "Google Gemini 官方", "protocol": "gemini", "base": "https://generativelanguage.googleapis.com/v1beta", "models": [
        _model("gemini-3.1-pro-preview", True, 1_048_576, 65_536, 1120, _GEMINI),
        _model("gemini-3-flash-preview", True, 1_048_576, 65_536, 1120, _GEMINI),
    ]},
    "deepseek": {"label": "DeepSeek 官方", "protocol": "deepseek", "base": "https://" + deepseek.HOST, "models": [
        _model(m.name, m.limits.sees_images, m.limits.context_tokens, m.limits.max_output_tokens,
               deepseek.IMAGE_TOKENS if m.limits.sees_images else None, _DEEPSEEK)
        for m in deepseek.MODELS.values()
    ]},
}


def home() -> Path:
    """本产品在这台电脑上放设置的地方。只在写的时候建。"""
    chosen = os.environ.get("XINYIJU_HOME")
    if chosen:
        return Path(chosen)
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home()) / APP_DIR


# --- 地址 ---


def normalize_base(value: Any) -> str:
    """https，或者本机回环地址的 http；不带用户名密码、查询、片段；主机小写、默认端口和末尾斜杠去掉。"""
    wrong = ConnectionProblem("接口地址要写 https:// 开头的根地址（本机上的服务可以用 http://），不带用户名密码、问号和井号后面的东西")
    if not isinstance(value, str):
        raise wrong
    text = value.strip()
    if not text or len(text) > 500 or any(c in "\\?#" or c.isspace() or ord(c) < 32 for c in text):
        raise wrong
    try:
        url = urlsplit(text)
        host, port = url.hostname, url.port
    except ValueError:
        raise wrong from None
    scheme = url.scheme.lower()
    if scheme not in ("https", "http") or not host or "@" in url.netloc or (scheme == "http" and host not in _LOOPBACK):
        raise wrong
    if not re.fullmatch(r"[a-z0-9.:-]+", host) or not url.path.isascii():
        raise wrong
    if port == (443 if scheme == "https" else 80):
        port = None
    netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port is not None else "")
    return f"{scheme}://{netloc}{url.path.rstrip('/')}"


def host_of(base: str) -> str:
    return urlsplit(base).netloc


# --- 文件 ---


def _empty() -> dict[str, Any]:
    return {"version": 1, "next": 1, "connections": {}, "rates": {}}


def _read() -> dict[str, Any]:
    path = home() / FILE
    broken = ConnectionProblem(f"连接表“{FILE}”读不出来或者内容不对。没有动它，也没有当成空表。请把它改好，或者挪走以后重新填连接")
    for attempt in range(50):
        try:
            text = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return _empty()
        except PermissionError:  # 别的进程正在换这个文件
            if attempt == 49:
                raise broken from None
            time.sleep(0.01)
        except (OSError, UnicodeDecodeError):
            raise broken from None
    try:
        data = json.loads(text)
        assert data["version"] == 1 and type(data["next"]) is int and isinstance(data["rates"], dict)
        for cid, entry in data["connections"].items():
            assert "/" not in cid and entry["protocol"] in PROTOCOLS and isinstance(entry["label"], str)
            assert normalize_base(entry["base"]) == entry["base"]
            assert all(set(m) >= {"name", "sees_images", "basis", *CAPACITY} for m in entry["models"])
    except Exception:  # noqa: BLE001
        raise broken from None
    return data


@contextmanager
def _writing() -> Iterator[dict[str, Any]]:
    """两个进程一起改也不丢：拿着锁读、改、写临时文件、整个换上去。"""
    with _thread_lock:
        folder = home()
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / LOCK).open("a+b") as guard:
            _lock(guard)
            try:
                data = _read()
                yield data
                _replace(folder, data)
            finally:
                _unlock(guard)


def _lock(guard: Any) -> None:
    if os.name != "nt":
        import fcntl

        fcntl.flock(guard, fcntl.LOCK_EX)
        return
    import msvcrt

    guard.seek(0)
    for _ in range(500):
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.02)
    raise ConnectionProblem("连接表正被别的进程占着，没有改。请稍后再试")


def _unlock(guard: Any) -> None:
    if os.name != "nt":
        return  # 关文件就放了
    import msvcrt

    guard.seek(0)
    msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)


def _replace(folder: Path, data: dict[str, Any]) -> None:
    handle, temp = tempfile.mkstemp(prefix="连接.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(50):
            try:
                os.replace(temp, folder / FILE)
                return
            except PermissionError:
                if attempt == 49:
                    raise
                time.sleep(0.01)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


# --- 连接 ---


def _entry(data: dict[str, Any], cid: str) -> dict[str, Any] | None:
    saved = data["connections"].get(cid)
    preset = OFFICIAL.get(cid)
    if saved is not None:
        return {"id": cid, **saved, "official": preset is not None}
    if preset is not None:
        return {"id": cid, **preset, "models": [dict(m) for m in preset["models"]], "official": True}
    return None


def listed() -> list[dict[str, Any]]:
    """官方四家在前，自己添的照添的先后。每条：id、label、protocol、base、host、official、models。"""
    data = _read()
    ids = [*OFFICIAL, *(c for c in data["connections"] if c not in OFFICIAL)]
    return [{**entry, "host": host_of(entry["base"])} for entry in (_entry(data, c) for c in ids)]


def _clean_model(raw: Any, protocol: str, before: dict[str, dict[str, Any]]) -> dict[str, Any]:
    name = raw.get("name") if isinstance(raw, dict) else None
    name = name.strip() if isinstance(name, str) else ""
    if protocol == "gemini":
        name = name.removeprefix("models/")
    if not _MODEL_NAME.fullmatch(name) or ".." in name or (protocol == "gemini" and "/" in name):
        raise ConnectionProblem("型号名照对方给的原样填：字母、数字和 . _ - : / @，中间没有空格")
    sees = raw.get("sees_images")
    if sees is not None and not isinstance(sees, bool):
        raise ConnectionProblem("“能不能看图”只能是能、不能、不知道")
    made: dict[str, Any] = {"name": name, "sees_images": sees}
    for key in CAPACITY:
        value = raw.get(key)
        if value == "":
            value = None
        elif isinstance(value, str) and re.fullmatch(r"\s*[0-9]{1,9}\s*", value):
            value = int(value)
        if value is not None and (type(value) is not int or not 0 < value < 10**9):
            raise ConnectionProblem(f"型号 {name} 的容量要填正整数（Token 个数），不知道就空着")
        made[key] = value
    old = before.get(name)
    same = old is not None and all(old[k] == made[k] for k in ("sees_images", *CAPACITY))
    made["basis"] = old["basis"] if same else "你填的"
    return made


def save(label: str, protocol: str, base: str, models: list[dict[str, Any]], id: str | None = None) -> str:  # noqa: A002
    """新添一条（不给号）或者改一条的叫法和型号表。交回连接号。协议和地址定了就不能改。"""
    label = label.strip() if isinstance(label, str) else ""
    if not label or len(label) > 80 or not label.isprintable():
        raise ConnectionProblem("请给这条连接起个叫法（80 字以内）")
    if protocol not in PROTOCOLS:
        raise ConnectionProblem("请选对方接口用的是哪一种写法")
    base = normalize_base(base)
    if not isinstance(models, list) or len(models) > 200:
        raise ConnectionProblem("型号表的样子不对")
    with _writing() as data:
        before: dict[str, dict[str, Any]] = {}
        if id:
            old = _entry(data, id)
            if old is None:
                raise ConnectionProblem("没有这条连接，可能已经删了")
            if (protocol, base) != (old["protocol"], old["base"]):
                raise ConnectionProblem("一条连接的写法和地址定了就不能改。要换地址，请另添一条连接（钥匙也要另填）")
            before = {m["name"]: m for m in old["models"]}
        else:
            id = f"{protocol}-{data['next']}"  # 号只往上走，删掉的号不再发给别的连接
            data["next"] += 1
        cleaned = [_clean_model(m, protocol, before) for m in models]
        if len({m["name"] for m in cleaned}) != len(cleaned):
            raise ConnectionProblem("型号表里有重名的")
        data["connections"][id] = {"label": label, "protocol": protocol, "base": base, "models": cleaned}
    return id


def remove(cid: str) -> None:
    """删掉自己添的连接和它的费率；官方的是改回预置的样子。钥匙由调用方另删。"""
    with _writing() as data:
        if data["connections"].pop(cid, None) is None and cid not in OFFICIAL:
            raise ConnectionProblem("没有这条连接，可能已经删了")
        data["rates"] = {ref: r for ref, r in data["rates"].items() if split_ref(ref)[0] != cid}


# --- 型号引用 ---


def split_ref(ref: str) -> tuple[str, str]:
    """只在第一个 / 处切开。"""
    cid, _, model = ref.partition("/")
    return cid, model


def _find(data: dict[str, Any], ref: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    cid, name = split_ref(ref)
    entry = _entry(data, cid)
    model = next((m for m in (entry or {}).get("models", ()) if m["name"] == name), None)
    return None if model is None else (entry, model)


def fact(ref: str) -> dict[str, Any] | None:
    """一个型号引用的全部说明：进书、进单子、进确认码，不含钥匙。表里没有的交回空。"""
    found = _find(_read(), ref)
    if found is None:
        return None
    entry, model = found
    return {"connection": entry["id"], "label": entry["label"], "protocol": entry["protocol"], "base": entry["base"],
            "host": host_of(entry["base"]), "model": model["name"], "sees_images": model["sees_images"],
            **{k: model[k] for k in CAPACITY}, "basis": model["basis"]}


def rates(ref: str) -> dict[str, str] | None:
    found = _read()["rates"].get(ref)
    return dict(found) if found else None


def set_rates(ref: str, values: dict[str, Any] | None) -> None:
    """每百万 Token 几块，写成十进制字符串，连同币种、条件、确认日期和来源。空的就是没填，不是零；一项价都没填就删掉。"""
    made: dict[str, str] = {}
    about: dict[str, str] = {}
    for key, value in (values or {}).items():
        if key not in RATE_KEYS + RATE_ABOUT:
            raise ConnectionProblem("费率只有输入、输出、缓存读、缓存写（五分钟、一小时）五项，和币种、条件、确认日期、来源")
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        text = value.strip() if isinstance(value, str) else ""
        if key in RATE_ABOUT:
            if not text or len(text) > 120 or any(ord(c) < 32 for c in text):
                raise ConnectionProblem("币种、条件、确认日期、来源各写一句，不要换行，不要太长")
            if key == "currency" and not re.fullmatch("[A-Za-z]{3}", text):
                raise ConnectionProblem("币种写三个字母，比如 USD、CNY、EUR")
            about[key] = text.upper() if key == "currency" else text
            continue
        if not _MONEY.fullmatch(text):
            raise ConnectionProblem("费率要写成不带符号的数字，比如 3 或者 0.25（每百万 Token 几块）")
        made[key] = text
    if about and not made:
        raise ConnectionProblem("只写了币种、来源这些，没有写价。至少填一项价，或者都清掉")
    with _writing() as data:
        if made:
            if _find(data, ref) is None:
                raise ConnectionProblem(f"连接表里没有“{ref}”这个型号，费率没有存")
            data["rates"][ref] = {**made, **about}
        else:
            data["rates"].pop(ref, None)
