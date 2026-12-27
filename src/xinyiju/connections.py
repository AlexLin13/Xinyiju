"""这台电脑上的连接表：连到哪家、什么协议、有哪些型号、各自的容量和费率。不含钥匙。

官方接口地址只许写在这个文件里（deepseek.py 的旧连接除外）。
办书只认书里带的那份服务说明；这张表只在开工、换连接时读一次。

表里的型号事实分两种来处，都写在 basis 里，除了写明真跑过的，都没有真发过请求验证：
- 别处核过的（deepseek.py 里记的官方文档核对、本机随附的接口说明、本软件上一代的源码）；
- 凭记忆写的。
拿不准的写 None，发到要用它的那一步会停下来请读者填。

型号能做什么只看资料，不看名字：思考怎样关、图怎样计量、有没有缓存，都是资料里的一项，由 api_protocols 认得的几种做法里选。
资料分三层：程序带的参考（OFFICIAL、_KNOWN）、本地更新文件给的（from 记 update）、读者自己填的（from 记 reader），后面的盖前面的。
拼派单时由 snapshot 配成一份带摘要的快照进书；以后只拿这张表和书里的比，变紧了就挡住新件，从不改书里的。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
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
RATE_MORE = ("effective", "expires", "tiers", "batch")  # 哪天起、到哪天止（写年-月-日）；按整件总输入分的档；批处理的价，只作资料
FORMAT = 2  # 连接表和服务说明的格式版；别的号一概不读、不改
VERSIONS = {"anthropic": "2023-06-01", "openai": "v1", "gemini": "v1beta", "deepseek": "v1"}  # 没写协议版本的就是这一版
# 型号资料里后添的几项，空的都是不知道。含义见 docs/architecture.md
IMAGE_KEYS, CACHE_KEYS = ("formats", "max_count", "max_edge", "rule"), ("mode", "min_tokens", "marks", "ttls")
BATCH_ADDED = ("max_batches", "queue_tokens", "queue_items", "keep_days")  # 先前的连接表里没有这几项
BATCH_KEYS = ("can", "max_items", "max_bytes", "wait_hours", "with_cache", *BATCH_ADDED)
CACHE_MODES, TTLS = ("marker", "auto", "none"), ("5m", "1h")  # 要写标记才缓存、对方自动缓存、没有缓存
FORMATS = ("image/png", "image/jpeg", "image/gif", "image/webp")
_OLD_FACTS = ("sees_images", *CAPACITY)
_NEW_FACTS = ("thinking", "aliases", "images", "cache", "batch", "params")
FACTS = _OLD_FACTS + _NEW_FACTS
TRUST = ("doc", "bundled", "old", "memory", "reader")  # 更新文件能写的可信程度；run（真跑核过）只有程序自己带的能写
ABOUT = ("label", "basis", "trust", "effective", "facts_version", "rates", "rates_version", "digest")  # 不影响怎么发的几项
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")
_MONEY = re.compile(r"[0-9]{1,6}(\.[0-9]{1,8})?")
_thread_lock = threading.RLock()


BATCH_WORDS = {"max_items": "一批最多几条", "max_bytes": "一批最多多少字节", "wait_hours": "多久没办完就过期", "with_cache": "折扣能不能和缓存叠着算",
               "max_batches": "同时最多几批", "queue_tokens": "排队 Token 额度", "queue_items": "排队条数额度", "keep_days": "结果留存几天"}


class ConnectionProblem(ValueError):
    """连接表读写、填写上的毛病。话是说给读者听的。"""


def _blank() -> dict[str, Any]:
    return {"thinking": None, "aliases": [], "images": dict.fromkeys(IMAGE_KEYS), "cache": dict.fromkeys(CACHE_KEYS),
            "batch": dict.fromkeys(BATCH_KEYS), "params": [], "effective": None}


def _model(name: str, sees: bool | None, context: int | None, output: int | None, image: int | None, basis: str, trust: str = "memory",
           **more: Any) -> dict[str, Any]:
    made = {"name": name, "sees_images": sees, "context_tokens": context, "max_output_tokens": output, "image_tokens": image, **_blank(),
            "basis": basis, "trust": trust}
    note = more.pop("queue_note", "")
    for key, value in more.items():
        made[key] = {**made[key], **value} if isinstance(value, dict) else value
    if made["batch"]["can"]:  # 空着的每一项都写明是页上没写，不让人以为是没有限制
        gaps = "、".join(words for key, words in BATCH_WORDS.items() if made["batch"][key] is None)
        made["basis"] += ("；批处理资料照官方页 2026-12-27 核对" + (f"，页上没写{gaps}" if gaps else "") + f"；排队额度照最低付费档填{note}，"
                          "同一型号还有别的书、别的程序在排队的，本机看不见")
    return made


_SKILL = "本机随附的接口说明（2026-12-10 版），未真验"
_RUN = "本机随附的接口说明（2026-12-10 版）；2026-12-25 真跑两本书，其中 482 件逐件核过用量，都没有超过上界"
_OPENAI = "型号名和容量没有逐项对过官方文档，容量取保守值，未真验"
_GEMINI = "型号名和容量没有对过官方文档，未真验"
_DEEPSEEK = "2026-12-24 查官方文档核定（见 deepseek.py 开头），未真验调用"
# 批处理照各家官方页核过写明的数，页上没写明的空着；随账号档位变的排队额度按型号填最低付费档
_BATCH: dict[str, dict[str, Any]] = {
    "anthropic": {"can": True, "max_items": 100_000, "max_bytes": 256_000_000, "wait_hours": 24, "queue_items": 200_000, "keep_days": 29},
    "openai": {"can": True, "max_items": 50_000, "max_bytes": 200_000_000, "wait_hours": 24, "keep_days": 30},
    "gemini": {"can": True, "max_bytes": 2_000_000_000, "wait_hours": 48, "max_batches": 100},
}
_INPUT = "，按排队中的输入 Token 合计"
_MAYBE_INPUT = "，页上没写照输入还是照合计算，这里照输入算，是推测"
# 缓存出自本机随附的接口说明，真跑没有用到过；它自己写明最短前缀要对过官方页再用
_BATCH["anthropic"]["with_cache"] = True  # 官方批处理页写明两种折扣可以叠加
_CLAUDE: dict[str, Any] = {"images": {"rule": "patch28"}, "cache": {"mode": "marker", "min_tokens": 512, "marks": 4, "ttls": ["5m", "1h"]},
                           "batch": _BATCH["anthropic"]}

OFFICIAL: dict[str, dict[str, Any]] = {
    "anthropic": {"label": "Anthropic 官方", "protocol": "anthropic", "base": "https://api.anthropic.com/v1", "models": [
        _model("claude-opus-5-6", True, 1_000_000, 128_000, 4784, _RUN, "run", thinking="effort_low", **_CLAUDE),
        _model("claude-sonnet-5-6", True, 1_000_000, 128_000, 4784, _SKILL, "bundled", thinking="effort_low", **_CLAUDE),
        _model("claude-haiku-5-5", True, 1_000_000, 128_000, 4784, _SKILL, "bundled", thinking="disabled", **_CLAUDE),
    ]},
    "openai": {"label": "OpenAI 官方", "protocol": "openai", "base": "https://api.openai.com/v1", "models": [
        _model("gpt-5.4-2026-03-05", True, 400_000, 128_000, 2500, _OPENAI, thinking="effort_none", images={"rule": "patch32"},
               # https://developers.openai.com/api/docs/models/gpt-5.4，Build 档 Batch queue limit
               batch={**_BATCH["openai"], "queue_tokens": 3_000_000}, queue_note=_INPUT),
        # mini 一类按倍数另算，没有把握，不给公式
        _model("gpt-5.4-mini-2026-03-17", True, 400_000, 128_000, None, _OPENAI + "；看图最多记几个 Token 不知道", thinking="effort_none",
               # https://developers.openai.com/api/docs/models/gpt-5.4-mini，同上
               batch={**_BATCH["openai"], "queue_tokens": 20_000_000}, queue_note=_INPUT),
    ]},
    "gemini": {"label": "Google Gemini 官方", "protocol": "gemini", "base": "https://generativelanguage.googleapis.com/v1beta", "models": [
        _model("gemini-3.1-pro-preview", True, 1_048_576, 65_536, 1120, _GEMINI, thinking="level_low",
               # https://aistudio.google.com/docs/rate-limits，Batch API 第 1 档
               batch={**_BATCH["gemini"], "queue_tokens": 5_000_000}, queue_note=_MAYBE_INPUT),
        _model("gemini-3-flash-preview", True, 1_048_576, 65_536, 1120, _GEMINI, thinking="level_minimal",
               batch={**_BATCH["gemini"], "queue_tokens": 3_000_000}, queue_note="（页上第 1 档没有列这个型号，照同页 Flash 各行里最低的填，是推测）" + _MAYBE_INPUT),
    ]},
    "deepseek": {"label": "DeepSeek 官方", "protocol": "deepseek", "base": "https://" + deepseek.HOST, "models": [
        _model(m.name, m.limits.sees_images, m.limits.context_tokens, m.limits.max_output_tokens,
               deepseek.IMAGE_TOKENS if m.limits.sees_images else None, _DEEPSEEK, "doc", thinking="disabled", aliases=[m.version])
        for m in deepseek.MODELS.values()
    ]},
}
# 下面三样是程序核过才写的，读者改不了，资料文件也带不进来。加一家、加一个型号要连着核过的依据一起加
# 协议 → 型号 → 附加系数最坏是十分之几：官方地址上能证明一件最多花多少的，金额保护只对它们开放，见 money_guard
PROVEN: dict[str, dict[str, int]] = {"anthropic": {"claude-opus-5-6": 11, "claude-sonnet-5-6": 11}}
MARKED_CACHE = ("anthropic",)  # 核过断点怎样写、怎样收费的协议，见 cache_policy
# 协议 → 每分钟额度写在哪几个标头里、几时回满是写时刻还是写还要多久，见 api_pace
PACE_HEADERS: dict[str, dict[str, Any]] = {
    "anthropic": {"left": "anthropic-ratelimit-{dashed}-remaining", "limit": "anthropic-ratelimit-{dashed}-limit", "reset": "anthropic-ratelimit-{dashed}-reset", "clock": True},
    "openai": {"left": "x-ratelimit-remaining-{kind}", "limit": "x-ratelimit-limit-{kind}", "reset": "x-ratelimit-reset-{kind}", "clock": False},
}
# 官方地址上、预置表里没列、名字整个对上的几个型号，思考怎样关（出处同上面各家）。容量照样要读者自己填。别处地址上叫同样名字的不认
_KNOWN: dict[str, dict[str, str]] = {
    "anthropic": {"claude-opus-5-5": "effort_low", "claude-sonnet-5-5": "between_tools", "claude-haiku-4-5": "none", "claude-sonnet-4-5": "none",
                  "claude-opus-4-5": "none", **dict.fromkeys(("claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-5",
                                                              "claude-sonnet-4-6"), "disabled")},
    "openai": {"gpt-5.4": "effort_none", "gpt-5.4-mini": "effort_none", "gpt-5.2": "effort_none", "gpt-5.1": "effort_none", "gpt-5": "effort_minimal",
               "gpt-5-mini": "effort_minimal", "o3": "effort_low", "o4-mini": "effort_low", "gpt-4o": "none", "gpt-4o-mini": "none", "gpt-4.1": "none"},
    "gemini": {"gemini-3-pro-preview": "level_low", "gemini-2.5-flash": "budget_0", "gemini-2.5-pro": "budget_128"},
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
    return {"version": FORMAT, "next": 1, "connections": {}, "rates": {}}


class _Clash(ValueError):
    pass


def strict_json(text: str) -> Any:
    """同一层写了两遍的键、NaN 和无穷大都不认。"""
    def pairs(found: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({k for k, _ in found}) != len(found):
            raise ValueError("同一项写了两遍")
        return dict(found)

    def never(word: str) -> Any:
        raise ValueError("有不是有限数的数")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=never)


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
        data = strict_json(text)
        assert type(data["version"]) is int and data["version"] >= 1
        if data["version"] > FORMAT:
            raise _Clash(f"连接表“{FILE}”的格式是 {data['version']}，不是这个版本的程序写的，没有读取，也不会改动。请用写入它的那个版本打开，或者把它移走以后重新填写连接")
        if data["version"] < FORMAT:
            raise _Clash(f"连接表“{FILE}”是格式 {data['version']}，这一版读不了，没有读，也不会改它。请把它挪走以后重新填连接")
        assert type(data["next"]) is int and isinstance(data["rates"], dict)
        for cid, entry in data["connections"].items():
            assert "/" not in cid and entry["protocol"] in PROTOCOLS and isinstance(entry["label"], str)
            assert normalize_base(entry["base"]) == entry["base"]
            assert all(set(m) >= {"name", "sees_images", "basis", *CAPACITY} for m in entry["models"])
            names = [m["name"] for m in entry["models"]]
            if twice := sorted({n for n in names if names.count(n) > 1}):
                raise _Clash(f"连接表“{FILE}”里 {cid} 这条连接有重名的型号：{'、'.join(twice)}。说不清该用哪一份，没有替你合并，也没有动它。请留下对的那一份")
        for entry in data["connections"].values():
            for m in entry["models"]:
                if isinstance(m.get("batch"), dict):  # 后添的几项没写就是不知道
                    m["batch"] = {**dict.fromkeys(BATCH_ADDED), **m["batch"]}
                mine, told = m.get("from") or {}, {k: m[k] for k in _NEW_FACTS if k in m}
                assert isinstance(mine, dict) and set(mine) <= set(FACTS) & set(m) and _more_facts(told, entry["protocol"], m["name"]) == told
        return data
    except _Clash as exc:
        raise ConnectionProblem(str(exc)) from None
    except Exception:  # noqa: BLE001
        raise broken from None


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
                was = copy.deepcopy(data)
                yield data
                if data != was:  # 没有变就不写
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
    _put(folder, folder / FILE, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def _put(folder: Path, to: Path, raw: bytes) -> None:
    """写临时文件，读回来对过，再整个换上去。"""
    handle, temp = tempfile.mkstemp(prefix="连接.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if Path(temp).read_bytes() != raw:
            raise ConnectionProblem(f"“{to.name}”写下去读回来不一样，没有换上去")
        for attempt in range(50):
            try:
                os.replace(temp, to)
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
        return {"id": cid, **saved, "models": [_seen(cid, saved, m) for m in saved["models"]], "official": preset is not None}
    if preset is not None:
        return {"id": cid, **preset, "models": [{**copy.deepcopy(m), "from": {}} for m in preset["models"]], "official": True}
    return None


def _seen(cid: str, entry: dict[str, Any], stored: dict[str, Any]) -> dict[str, Any]:
    """一个存着的型号现在怎么看：程序带的参考垫底，更新文件和读者写过的盖在上面。"""
    preset = OFFICIAL.get(entry["protocol"])
    at_home = preset is not None and entry["base"] == preset["base"]
    same = next((m for m in preset["models"] if m["name"] == stored["name"]), None) if at_home else None
    mine = stored.get("from") or {}
    made = {"name": stored["name"], **_blank(), "trust": "reader"}
    if same is not None and cid in OFFICIAL:  # 预置的那一个：没改过的项跟着程序走
        made = {**copy.deepcopy(same), **{k: stored[k] for k in FACTS if k in mine}}
        if mine:
            made.update(basis=stored["basis"], trust=stored.get("trust") or "reader")
    else:
        if same is not None:
            made.update({k: copy.deepcopy(same[k]) for k in _NEW_FACTS})
        elif at_home:
            made["thinking"] = _KNOWN.get(entry["protocol"], {}).get(stored["name"])
        made.update({k: stored[k] for k in (*_OLD_FACTS, "basis")}, trust=stored.get("trust") or "reader")
        made.update({k: stored[k] for k in _NEW_FACTS if k in mine})
    return {**made, "effective": stored.get("effective"), "from": dict(mine)}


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
    more = {k: raw[k] for k in _NEW_FACTS if k in raw}
    made.update(_more_facts(more, protocol, name))
    old = before.get(name)
    same = old is not None and all(old[k] == v for k, v in made.items() if k in FACTS)
    made["basis"] = old["basis"] if same else "你填的"
    return made


def _whole(value: Any, what: str) -> int | None:
    if value is not None and (type(value) is not int or not 0 < value < 10**12):
        raise ConnectionProblem(f"{what}要填正整数，不知道就空着")
    return value


def _some(value: Any, allowed: tuple[str, ...], what: str) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v in allowed for v in value) or len(set(value)) != len(value):
        raise ConnectionProblem(f"{what}只能从这几样里选，不重复：{'、'.join(allowed)}；不知道就空着")
    return list(value)


def _box(value: Any, keys: tuple[str, ...], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - set(keys):
        raise ConnectionProblem(f"{what}只有 {'、'.join(keys)} 这几项")
    return {**dict.fromkeys(keys), **value}


def _more_facts(raw: dict[str, Any], protocol: str, name: str) -> dict[str, Any]:
    """后添的几项资料，写了的才核。做法只能从程序认得的里面选，资料里不收请求字段。"""
    from . import api_protocols  # 它也要用本模块

    made: dict[str, Any] = {}
    if "thinking" in raw:
        ways = tuple(api_protocols.THINKING[protocol])
        if raw["thinking"] is not None and not (isinstance(raw["thinking"], str) and raw["thinking"] in ways):
            raise ConnectionProblem(f"型号 {name} 的思考做法只能是 {'、'.join(ways)}，不知道就空着")
        made["thinking"] = raw["thinking"]
    if "params" in raw:
        made["params"] = _some(raw["params"] or None, api_protocols.PARAMS[protocol] or ("（这种写法没有可选的）",), f"型号 {name} 的可选参数") or []
    if "aliases" in raw:
        told = raw["aliases"]
        if not isinstance(told, list) or not all(isinstance(a, str) and _MODEL_NAME.fullmatch(a) for a in told) or len({name, *told}) != len(told) + 1:
            raise ConnectionProblem(f"型号 {name} 的回报别名要是一串型号名，不重复，也不写它自己")
        made["aliases"] = list(told)
    if "images" in raw:
        box = _box(raw["images"], IMAGE_KEYS, f"型号 {name} 的图像限制")
        if box["rule"] is not None and box["rule"] not in api_protocols.IMAGE_RULES:
            raise ConnectionProblem(f"型号 {name} 的图像计量公式只能是 {'、'.join(api_protocols.IMAGE_RULES)}，不知道就空着")
        made["images"] = {"formats": _some(box["formats"], FORMATS, "图像格式"), "max_count": _whole(box["max_count"], "一次最多几张图"),
                          "max_edge": _whole(box["max_edge"], "图的边长上限"), "rule": box["rule"]}
    if "cache" in raw:
        box = _box(raw["cache"], CACHE_KEYS, f"型号 {name} 的缓存")
        if box["mode"] is not None and box["mode"] not in CACHE_MODES:
            raise ConnectionProblem(f"型号 {name} 的缓存方式只能是 {'、'.join(CACHE_MODES)}，不知道就空着")
        if box["mode"] == "none" and any(box[k] is not None for k in CACHE_KEYS[1:]):
            raise ConnectionProblem(f"型号 {name} 写了没有缓存，就不能再写最短前缀、断点数和期限")
        made["cache"] = {"mode": box["mode"], "min_tokens": _whole(box["min_tokens"], "缓存最短前缀"), "marks": _whole(box["marks"], "缓存断点数"),
                         "ttls": _some(box["ttls"], TTLS, "缓存期限")}
    if "batch" in raw:
        box = _box(raw["batch"], BATCH_KEYS, f"型号 {name} 的批处理")
        if any(box[k] is not None and type(box[k]) is not bool for k in ("can", "with_cache")):
            raise ConnectionProblem(f"型号 {name} 的批处理，can 和 with_cache 只能是真、假、空")
        if box["can"] is False and any(box[k] is not None for k in BATCH_KEYS[1:]):
            raise ConnectionProblem(f"型号 {name} 写了没有批处理，就不能再写它的限制")
        made["batch"] = {**box, **{k: _whole(box[k], f"批处理的 {k}") for k in BATCH_KEYS if k not in ("can", "with_cache")}}
    return made


def _stored(made: dict[str, Any], old: dict[str, Any] | None, view: dict[str, Any] | None, by: str, trust: str) -> dict[str, Any]:
    """要落盘的样子：这一次改了的几项记上是谁写的，没有提到、没有改的照原来，认不得的扩展项留着。old 是存着的，view 是现在看到的。"""
    origin = dict((old or {}).get("from") or {})
    plain = view or {**dict.fromkeys(_OLD_FACTS), **_blank()}
    origin.update({k: by for k in FACTS if k in made and made[k] != plain[k]})
    kept = {k: v for k, v in (old or {}).items() if k not in (*FACTS, "basis", "trust", "from")}
    facts = {k: made.get(k, (view or {}).get(k)) for k in _OLD_FACTS}
    facts.update({k: made.get(k, (view or {}).get(k)) for k in _NEW_FACTS if k in origin})
    basis = made["basis"]
    out = {**kept, "name": made["name"], **facts, "basis": basis, "from": origin}
    if origin:
        out["trust"] = trust if view is None or basis != view["basis"] else (old or {}).get("trust") or trust
    return out


def _no_borrowed_names(models: list[dict[str, Any]]) -> None:
    """别名不许是同一条连接上另一个型号的名字，不然认不出回的是谁。"""
    names = {m["name"] for m in models}
    for m in models:
        if clash := sorted(names & set(m.get("aliases") or ())):
            raise ConnectionProblem(f"型号 {m['name']} 的回报别名 {'、'.join(clash)} 是这条连接上另一个型号的名字，分不清回的是哪一个")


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
        kept: dict[str, Any] = {}
        if id:
            old = _entry(data, id)
            if old is None:
                raise ConnectionProblem("没有这条连接，可能已经删了")
            if (protocol, base) != (old["protocol"], old["base"]):
                raise ConnectionProblem("一条连接的写法和地址定了就不能改。要换地址，请另添一条连接（钥匙也要另填）")
            before = {m["name"]: m for m in old["models"]}
            kept = data["connections"].get(id) or {}
        else:
            id = f"{protocol}-{data['next']}"  # 号只往上走，删掉的号不再发给别的连接
            data["next"] += 1
        cleaned = [_clean_model(m, protocol, before) for m in models]
        if len({m["name"] for m in cleaned}) != len(cleaned):
            raise ConnectionProblem("型号表里有重名的")
        _no_borrowed_names(cleaned)
        was = {m["name"]: m for m in kept.get("models", ())}
        data["connections"][id] = {**kept, "label": label, "protocol": protocol, "base": base,
                                   "models": [_stored(m, was.get(m["name"]), before.get(m["name"]), "reader", "reader") for m in cleaned]}
    return id


def remove(cid: str) -> None:
    """删掉自己添的连接和它的费率；官方的是改回预置的样子。钥匙由调用方另删。"""
    with _writing() as data:
        if data["connections"].pop(cid, None) is None and cid not in OFFICIAL:
            raise ConnectionProblem("没有这条连接，可能已经删了")
        data["rates"] = {ref: r for ref, r in data["rates"].items() if split_ref(ref)[0] != cid}
        if "rate_from" in data:
            data["rate_from"] = {ref: r for ref, r in data["rate_from"].items() if ref in data["rates"]}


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


def _fact(data: dict[str, Any], ref: str) -> dict[str, Any] | None:
    found = _find(data, ref)
    if found is None:
        return None
    entry, model = found
    return {"connection": entry["id"], "label": entry["label"], "protocol": entry["protocol"], "base": entry["base"],
            "host": host_of(entry["base"]), "model": model["name"], **{k: model[k] for k in _OLD_FACTS}, "basis": model["basis"],
            "format": FORMAT, "protocol_version": entry.get("protocol_version") or VERSIONS[entry["protocol"]],
            **{k: copy.deepcopy(model[k]) for k in _NEW_FACTS}, "trust": model["trust"], "effective": model["effective"]}


def fact(ref: str) -> dict[str, Any] | None:
    """一个型号引用此刻的能力说明，不含价、不含钥匙。表里没有的交回空。要进书的用 snapshot。"""
    return _fact(_read(), ref)


# --- 进书的快照 ---


def _mark(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8", "surrogatepass")).hexdigest()


def digest(note: dict[str, Any]) -> str:
    return _mark({k: v for k, v in note.items() if k != "digest"})


def snapshot(ref: str) -> dict[str, Any] | None:
    """能力和价配成一份，带能力版、价格版和整份的摘要；都由内容算出，同样的内容总是同一个。进书、进单子、进确认码的就是它。"""
    data = _read()  # 只读一次：能力和价是同一刻的
    made = _fact(data, ref)
    if made is None:
        return None
    price = copy.deepcopy(data["rates"].get(ref)) or None
    made.update(rates=price, facts_version=_mark({k: made[k] for k in FACTS})[:12],
                rates_version=None if price is None else _mark({k: price[k] for k in (*RATE_KEYS, "currency", *RATE_MORE) if k in price})[:12])
    return {**made, "digest": digest(made)}


def intact(note: dict[str, Any]) -> bool:
    """书里那一份和它自己的摘要对不对得上；没有摘要的算对不上。"""
    return note.get("digest") == digest(note)


def essence(note: dict[str, Any] | None) -> dict[str, Any] | None:
    """管怎么发、发给谁的那几项；叫法、依据和价不算。"""
    return None if note is None else {k: v for k, v in note.items() if k not in ABOUT}


def same_service(one: dict[str, Any] | None, other: dict[str, Any] | None) -> bool:
    """两份说明发出去是不是一回事。"""
    return essence(one) == essence(other)


def _today() -> date:
    return date.today()


def expired(price: dict[str, Any] | None) -> bool:
    until = (price or {}).get("expires")
    return bool(until) and _today() > date.fromisoformat(until)


_FACT_WORDS = {"context_tokens": "一次能装的 Token", "max_output_tokens": "一次最多写的 Token", "image_tokens": "一张图最多记的 Token"}
_PRICE_WORDS = {"input": "输入价", "output": "输出价", "cache_read": "缓存读价", "cache_write": "缓存写价（五分钟）", "cache_write_1h": "缓存写价（一小时）"}


def changes(was: dict[str, Any], now: dict[str, Any] | None, *, prices: bool = True, batch: bool = True) -> list[dict[str, Any]]:
    """签过的 was 和此刻的 now 比，会挡住新件的差异：换了接收方或协议、能力变紧、调价、过期。放宽了的、头一回填上的不算。

    now 为空（连接或者型号已经从这台电脑上删了）没有新消息可比，只看签过的价过没过期。prices 为假的不比价，由别处核。
    batch 为假的是这本书不拿它走批处理：批处理的资料和价变了，管不到它。
    """
    out: list[dict[str, Any]] = []

    def say(what: str, field: str, old: Any, new: Any, words: str) -> None:
        out.append({"what": what, "field": field, "was": old, "now": new, "words": words})

    if now is not None:
        for key, words in (("base", "接收地址"), ("protocol", "接口写法"), ("protocol_version", "协议版本")):
            old = was.get(key) or VERSIONS.get(was["protocol"])
            if old != now[key]:
                say("receiver", key, old, now[key], f"{words}从 {old} 变成 {now[key]}")
        if (seen := was.get("sees_images")) != now["sees_images"] and now["sees_images"] is not True and seen is not False:
            say("facts", "sees_images", seen, now["sees_images"], "现在写着不能看图" if now["sees_images"] is False else "能不能看图变成不知道")
        for key, words in _FACT_WORDS.items():
            old, new = was.get(key), now[key]
            if old is not None and now["sees_images"] is False and key == "image_tokens":
                continue
            if old is not None and (new is None or (new > old if key == "image_tokens" else new < old)):
                say("facts", key, old, new, f"{words}从 {old} 变成 {'不知道' if new is None else new}")
        if batch:
            _batch_changed(was.get("batch") or {}, now.get("batch") or {}, say)
        _new_facts_changed(was, now, say)
        if prices:
            _price_changed(was.get("rates") or {}, now.get("rates") or {}, say, batch)
    price = (now or {}).get("rates") or was.get("rates")
    if expired(price):
        say("price", "expires", price["expires"], _today().isoformat(), f"价只管到 {price['expires']}，已经过期，要先在“模型服务”里重新核过价")
    return out


_BATCH_LIMITS = {"max_items": "一批最多几条", "max_bytes": "一批最多多少字节", "wait_hours": "一批多久没办完就过期（小时）", "max_batches": "同时最多几批"}


def _batch_changed(was: dict[str, Any], now: dict[str, Any], say: Any) -> None:
    """只比管得住能不能交的几项。留存天数和排队额度只影响说明和接力，不拦。"""
    if was.get("can") is True and now.get("can") is not True:
        say("facts", "batch.can", True, now.get("can"), "现在写着没有批处理" if now.get("can") is False else "有没有批处理变成不知道")
        return
    if was.get("with_cache") is True and now.get("with_cache") is not True:
        say("facts", "batch.with_cache", True, now.get("with_cache"), "批处理折扣不再写着能和缓存叠着算")
    for key, words in _BATCH_LIMITS.items():
        old, new = was.get(key), now.get(key)
        if old is not None and (new is None or new < old):
            say("facts", f"batch.{key}", old, new, f"{words}从 {old} 变成 {'不知道' if new is None else new}")


def _new_facts_changed(was: dict[str, Any], now: dict[str, Any], say: Any) -> None:
    if was["thinking"] != now["thinking"]:
        say("facts", "thinking", was["thinking"], now["thinking"], f"思考做法从 {was['thinking'] or '不知道'} 变成 {now['thinking'] or '不知道'}")
    if gone := sorted(set(was["params"]) - set(now["params"])):
        say("facts", "params", was["params"], now["params"], f"不再支持 {'、'.join(gone)}")
    if gone := sorted(set(was["aliases"]) - set(now["aliases"])):
        say("facts", "aliases", was["aliases"], now["aliases"], f"不再准许回件报 {'、'.join(gone)} 这个名字")
    for key, words in (("max_count", "一次最多几张图"), ("max_edge", "图的边长上限")):
        old, new = was["images"][key], now["images"][key]
        if new is not None and (old is None or new < old):
            say("facts", f"images.{key}", old, new, f"{words}变成 {new}")
    old, new = was["images"]["formats"], now["images"]["formats"]
    if new is not None and set(old or FORMATS) - set(new):
        say("facts", "images.formats", old, new, f"图像格式只剩 {'、'.join(new)}")
    if was["images"]["rule"] != now["images"]["rule"] and was["images"]["rule"] is not None:
        say("facts", "images.rule", was["images"]["rule"], now["images"]["rule"], "图像计量的算法变了")
    old, new = was["cache"]["mode"], now["cache"]["mode"]
    if old != new and (old is not None or new == "auto"):
        say("facts", "cache.mode", old, new, f"缓存方式从 {old or '不知道'} 变成 {new or '不知道'}")
        return
    for key, words in (("min_tokens", "缓存最短前缀"), ("marks", "缓存断点数")):
        old, new = was["cache"][key], now["cache"][key]
        if old is not None and (new is None or (new > old if key == "min_tokens" else new < old)):
            say("facts", f"cache.{key}", old, new, f"{words}从 {old} 变成 {'不知道' if new is None else new}")
    if gone := sorted(set(was["cache"]["ttls"] or ()) - set(now["cache"]["ttls"] or ())):
        say("facts", "cache.ttls", was["cache"]["ttls"], now["cache"]["ttls"], f"缓存不再有 {'、'.join(gone)} 这一档期限")


def _price_changed(was: dict[str, Any], now: dict[str, Any], say: Any, batch: bool = True) -> None:
    if not was or not now:
        return
    if (old := was.get("currency") or "USD") != (new := now.get("currency") or "USD"):
        say("price", "currency", old, new, f"币种从 {old} 变成 {new}")
    for key, words in _PRICE_WORDS.items():
        old, new = was.get(key), now.get(key)
        if old and new and Decimal(old) != Decimal(new):
            say("price", key, old, new, f"{words}从 {old} 变成 {new}")
    if _plain_tiers(was) != _plain_tiers(now):
        say("price", "tiers", was.get("tiers"), now.get("tiers"), "阶梯价变了")
    if not batch:
        return
    batch_was, batch_now = was.get("batch") or {}, now.get("batch") or {}
    for key, words in _PRICE_WORDS.items():
        old, new = batch_was.get(key), batch_now.get(key)
        if old and new and Decimal(old) != Decimal(new):
            say("price", f"batch.{key}", old, new, f"批处理的{words}从 {old} 变成 {new}")
    if batch_was.get("with_cache") is True and batch_now and batch_now.get("with_cache") is not True:
        say("price", "batch.with_cache", True, batch_now.get("with_cache"), "批处理价不再写着能和缓存叠着算")


def _plain_tiers(price: dict[str, Any]) -> list[Any]:
    return [(t["above"], {k: Decimal(t[k]) for k in RATE_KEYS if k in t}) for t in price.get("tiers") or ()]


def tier(price: dict[str, Any] | None, sent: int) -> dict[str, Any] | None:
    """一件总输入（普通＋缓存读写）sent 个 Token，整件照哪一档。above 是严格大于；那一档没写的价就是没有，不拿头一档顶。"""
    if not price or not price.get("tiers"):
        return price
    fits = [t for t in price["tiers"] if sent > t["above"]]
    return price if not fits else {**{k: v for k, v in price.items() if k not in RATE_KEYS}, **{k: v for k, v in fits[-1].items() if k != "above"}}


def batch_price(price: dict[str, Any] | None) -> dict[str, Any] | None:
    """走批处理的一件照哪份价记：只有填过的批处理价。没填就是空，不拿平时价顶替，也不照折扣去算。"""
    found = (price or {}).get("batch")
    return None if not found else {**{k: found[k] for k in RATE_KEYS if found.get(k)}, "currency": (price or {}).get("currency") or "USD", "办理方式": "批处理"}


def price_gaps(note: dict[str, Any], caching: bool) -> list[str]:
    """要算得出这一件的钱，还缺哪几档价。对方自动缓存或者不知道会不会的，自己不缓存也照样要读写价。"""
    box = note.get("cache") or {}
    needed = ["input", "output"]
    if caching or box.get("mode") in (None, "auto"):
        needed += ["cache_read", "cache_write", *(["cache_write_1h"] if "1h" in (box.get("ttls") or TTLS) else [])]
    have = note.get("rates") or {}
    return [k for k in needed if have.get(k) is None]


# --- 价 ---


def rates(ref: str) -> dict[str, Any] | None:
    found = _read()["rates"].get(ref)
    return copy.deepcopy(found) if found else None


def _day(value: Any, what: str) -> str:
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ConnectionProblem(f"{what}要写成年-月-日，比如 2026-12-26") from None


def _amounts(values: dict[str, Any], what: str) -> dict[str, str]:
    made = {}
    for key, value in values.items():
        text = value.strip() if isinstance(value, str) else ""
        if key not in RATE_KEYS or not _MONEY.fullmatch(text):
            raise ConnectionProblem(f"{what}要写成不带符号的数字，比如 3 或者 0.25（每百万 Token 几块），只有输入、输出、缓存读、缓存写（五分钟、一小时）五项")
        made[key] = text
    return made


def _clean_rates(values: dict[str, Any]) -> dict[str, Any]:
    """核一份价。空的就是没填，不是零；全空交回空的。"""
    made: dict[str, Any] = {}
    about: dict[str, str] = {}
    more: dict[str, Any] = {}
    for key, value in values.items():
        if key not in RATE_KEYS + RATE_ABOUT + RATE_MORE:
            raise ConnectionProblem("费率只有输入、输出、缓存读、缓存写（五分钟、一小时）五项，和币种、条件、确认日期、来源、起止日、阶梯、批价")
        if value is None or value == [] or value == {} or (isinstance(value, str) and not value.strip()):
            continue
        if key in ("effective", "expires"):
            more[key] = _day(value, "价的起止日")
        elif key == "tiers":
            if not isinstance(value, list) or not all(isinstance(t, dict) and type(t.get("above")) is int and t["above"] > 0 and len(t) > 1 for t in value) \
                    or [t["above"] for t in value] != sorted({t["above"] for t in value}):
                raise ConnectionProblem("阶梯价每一档要写 above（整件总输入超过多少 Token，正整数，从小到大不重复）和这一档的价")
            more[key] = [{"above": t["above"], **_amounts({k: v for k, v in t.items() if k != "above"}, "阶梯价")} for t in value]
        elif key == "batch":
            if not isinstance(value, dict) or not isinstance(value.get("with_cache"), (bool, type(None))):
                raise ConnectionProblem("批价要写价和 with_cache（能不能和缓存叠着算：真、假、空）")
            priced = _amounts({k: v for k, v in value.items() if k != "with_cache" and v not in (None, "")}, "批价")
            if priced:
                more[key] = {**priced, "with_cache": value.get("with_cache")}
            elif value.get("with_cache") is not None:
                raise ConnectionProblem("只写了批价能不能叠缓存，没有写批价")
        elif key in RATE_ABOUT:
            text = value.strip() if isinstance(value, str) else ""
            if not text or len(text) > 120 or any(ord(c) < 32 for c in text):
                raise ConnectionProblem("币种、条件、确认日期、来源各写一句，不要换行，不要太长")
            if key == "currency" and not re.fullmatch("[A-Za-z]{3}", text):
                raise ConnectionProblem("币种写三个字母，比如 USD、CNY、EUR")
            about[key] = text.upper() if key == "currency" else text
        else:
            made.update(_amounts({key: value}, "费率"))
    if (about or more) and not made:
        raise ConnectionProblem("只写了币种、来源这些，没有写价。至少填一项价，或者都清掉")
    zero = [k for part in (made, *more.get("tiers", ()), more.get("batch") or {}) for k, v in part.items() if k in RATE_KEYS and not Decimal(v)]
    if zero and "source" not in about:
        raise ConnectionProblem("价写成零的要写明来源：在哪里看到它不收钱。不知道就空着，空着不当零")
    if "expires" in more and more["expires"] < more.get("effective", ""):
        raise ConnectionProblem("价的到期日早过了生效日")
    if more.get("effective", "") > _today().isoformat():
        raise ConnectionProblem(f"这份价要到 {more['effective']} 才生效，现在收下会错算今天的钱。请到那天再更新")
    return {**made, **about, **more}


def set_rates(ref: str, values: dict[str, Any] | None) -> None:
    """每百万 Token 几块，写成十进制字符串，连同币种、条件、确认日期和来源。空的就是没填，不是零；一项价都没填就删掉。"""
    made = _clean_rates(values or {})
    with _writing() as data:
        old = data["rates"].get(ref) or {}
        if made:
            if _find(data, ref) is None:
                raise ConnectionProblem(f"连接表里没有“{ref}”这个型号，费率没有存")
            if hidden := [w for k, w in (("tiers", "阶梯价"), ("batch", "批价")) if old.get(k) and k not in (values or {})]:
                if any(old.get(k) != made.get(k) for k in (*RATE_KEYS, "currency")):
                    raise ConnectionProblem(f"这个型号另有{'和'.join(hidden)}，只改这几格会对不上，没有存。请用资料更新文件整份改，或者先清掉再填")
                made.update({k: old[k] for k in ("tiers", "batch") if old.get(k) and k not in (values or {})})
            if all(old.get(k) == made.get(k) for k in (*RATE_KEYS, "currency", "checked")):  # 只改了说明的，起止日照旧；重新核过的不沿用
                made.update({k: old[k] for k in ("effective", "expires") if k in old and k not in (values or {})})
            kept = {k: v for k, v in old.items() if k not in RATE_KEYS + RATE_ABOUT + RATE_MORE}
            data["rates"][ref] = {**made, **kept}
        else:
            data["rates"].pop(ref, None)
        data.get("rate_from", {}).pop(ref, None)


# --- 本地更新文件 ---

_DOC = ("format", "source", "checked", "trust", "effective", "mine", "unit", "connections", "models", "rates")
_UNIT = "每百万 Token"


def _document(given: Any) -> dict[str, Any]:
    """认一份更新文件。只说哪一项不对，不把写的内容抄出来：里面可能混着钥匙。"""
    if isinstance(given, str):
        try:
            given = strict_json(given)
        except (ValueError, RecursionError):
            raise ConnectionProblem("更新文件不是完整的 JSON，或者同一项写了两遍、有不是有限数的数。一项也没有收") from None
    if not isinstance(given, dict) or set(given) - set(_DOC):
        raise ConnectionProblem(f"更新文件最外层只收 {'、'.join(_DOC)}。一项也没有收")
    if type(given.get("format")) is not int or given["format"] != FORMAT:
        raise ConnectionProblem(f"更新文件的 format 要是 {FORMAT}；别的格式这一版认不得。一项也没有收")
    source = given.get("source")
    if not isinstance(source, str) or not source.strip() or len(source) > 120 or any(ord(c) < 32 for c in source):
        raise ConnectionProblem("更新文件要用 source 写一句从哪里来的")
    if given.get("trust", "reader") not in TRUST:
        raise ConnectionProblem(f"更新文件的 trust 只能是 {'、'.join(TRUST)}；真跑核过的只有程序自己能写")
    if not isinstance(given.get("mine", False), bool):
        raise ConnectionProblem("更新文件的 mine 只能是真或者假：真是照读者自己的意思，盖过先前手填的")
    if given.get("unit", _UNIT) != _UNIT:
        raise ConnectionProblem(f"价只收“{_UNIT}”这一种单位，请换算好再写")
    if any(not isinstance(given.get(k, []), list) for k in ("connections", "models")) or not isinstance(given.get("rates", {}), dict):
        raise ConnectionProblem("更新文件的 connections、models 要是列表，rates 要是按型号引用分的")
    checked = _day(given.get("checked"), "更新文件的 checked")
    effective = _day(given["effective"], "更新文件的 effective") if given.get("effective") is not None else None
    if (effective or "") > _today().isoformat():
        raise ConnectionProblem(f"这份资料要到 {effective} 才生效。请到那天再更新，一项也没有收")
    return {"connections": [], "models": [], "rates": {}, "trust": "reader", "mine": False, **given, "source": source.strip(), "checked": checked, "effective": effective}


def _apply(data: dict[str, Any], doc: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """照文件改 data。交回（改了的，因为是读者手填的而留着没改的）。任何一处不对就抛出来，调用方整份不要。"""
    rows: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    models, prices = [], dict(doc["rates"])
    for raw in doc["connections"]:
        if not isinstance(raw, dict) or set(raw) - {"id", "label", "protocol", "base", "protocol_version", "models"}:
            raise ConnectionProblem("更新文件里的连接只收 id、label、protocol、base、protocol_version、models；钥匙和请求头不从这里进")
        cid = _connect(data, raw, rows)
        for m in raw.get("models") or ():
            if not isinstance(m, dict) or not isinstance(m.get("name"), str) or "ref" in m:
                raise ConnectionProblem("更新文件里连接下面的型号要写 name")
            ref = f"{cid}/{m['name']}"
            models.append({"ref": ref, "new": True, **{k: v for k, v in m.items() if k not in ("name", "rates")}})
            if "rates" in m:
                if ref in prices:
                    raise ConnectionProblem(f"{ref} 的价写了两份")
                prices[ref] = m["rates"]
    refs = [m.get("ref") if isinstance(m, dict) else None for m in models + doc["models"]]
    if not all(isinstance(r, str) for r in refs) or len(set(refs)) != len(refs):
        raise ConnectionProblem("更新文件里的型号要写 ref（连接号/型号名），一个只写一次")
    for raw in [*models, *doc["models"]]:
        _renew_model(data, doc, dict(raw), rows, kept)
    for ref, raw in prices.items():
        _renew_price(data, doc, ref, raw, rows, kept)
    return rows, kept


def _connect(data: dict[str, Any], raw: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    """文件里说的是哪一条连接。写了号的照号，地址和写法只许一样；没写号的照写法、地址、叫法找，没有才新添。"""
    version = raw.get("protocol_version")
    if version is not None and (not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version)):
        raise ConnectionProblem("protocol_version 照服务商写的版本号抄")
    if "id" in raw:
        cid = raw["id"]
        entry = _entry(data, cid) if isinstance(cid, str) else None
        if entry is None:
            raise ConnectionProblem("更新文件里写的连接号，这台电脑上没有")
        if any(k in raw and raw[k] != entry[k] for k in ("protocol", "base")):
            raise ConnectionProblem(f"{cid} 的写法和地址定了就不能改。要换地址，请不写 id 另添一条：接收方要重新核准，钥匙也要另填")
    else:
        label, protocol = raw.get("label"), raw.get("protocol")
        if not isinstance(label, str) or not label.strip() or len(label) > 80 or not label.isprintable() or protocol not in PROTOCOLS:
            raise ConnectionProblem("新连接要写 label（80 字以内）、protocol 和 base")
        base = normalize_base(raw.get("base"))
        same = [c for c in (*OFFICIAL, *(x for x in data["connections"] if x not in OFFICIAL))
                if (e := _entry(data, c)) and (e["protocol"], e["base"], e["label"]) == (protocol, base, label.strip())]
        if len(same) > 1:
            raise ConnectionProblem(f"叫“{label.strip()}”的连接有 {len(same)} 条，请写明 id")
        cid = same[0] if same else f"{protocol}-{data['next']}"
        if not same:
            data["next"] += 1
            data["connections"][cid] = {"label": label.strip(), "protocol": protocol, "base": base, "models": []}
            rows.append({"ref": cid, "field": "connection", "was": None, "now": base})
        entry = _entry(data, cid)
    if version is not None and version != (entry.get("protocol_version") or VERSIONS[entry["protocol"]]):
        _own(data, cid)["protocol_version"] = version
        rows.append({"ref": cid, "field": "protocol_version", "was": entry.get("protocol_version") or VERSIONS[entry["protocol"]], "now": version})
    return cid


def _own(data: dict[str, Any], cid: str) -> dict[str, Any]:
    """这条连接存着的那一份；官方的还没存过就照预置抄一份，各项仍跟着程序走。"""
    if cid not in data["connections"]:
        preset = OFFICIAL[cid]
        data["connections"][cid] = {k: preset[k] for k in ("label", "protocol", "base")} | {
            "models": [{**{k: m[k] for k in ("name", *_OLD_FACTS, "basis")}, "from": {}} for m in preset["models"]]}
    return data["connections"][cid]


def _renew_model(data: dict[str, Any], doc: dict[str, Any], raw: dict[str, Any], rows: list[dict[str, Any]], kept: list[dict[str, Any]]) -> None:
    ref, new = raw.pop("ref"), raw.pop("new", False)
    if extra := set(raw) - set(FACTS):
        raise ConnectionProblem(f"{ref} 里有 {len(extra)} 项不收：型号资料只收 {'、'.join(FACTS)}")
    cid, name = split_ref(ref)
    found = _find(data, ref)
    if found is None and not new:
        raise ConnectionProblem(f"这台电脑的连接表里没有 {ref}。要新添型号，请写在它那条连接的 models 里")
    view = found[1] if found else None
    entry = _entry(data, cid)
    full = {**({k: view[k] for k in _OLD_FACTS} if view else {}), **raw}
    for key in CAPACITY:  # 文件里要写整数，不收字
        if key in raw and raw[key] is not None and type(raw[key]) is not int:
            raise ConnectionProblem(f"型号 {name} 的容量要填正整数（Token 个数），不知道就写空")
    if view:  # 几格一组的，只写了的那几格换掉
        full.update({k: {**view[k], **raw[k]} for k in ("images", "cache", "batch") if isinstance(raw.get(k), dict)})
    clean = _clean_model({"name": name, **full}, entry["protocol"], {})
    if clean["sees_images"] is False and clean["image_tokens"] is not None:
        raise ConnectionProblem(f"型号 {name} 写了不能看图，就不能再写一张图记几个 Token")
    if clean.get("images", {}).get("rule") and entry["base"] != OFFICIAL[entry["protocol"]]["base"]:
        raise ConnectionProblem(f"型号 {name} 的图像计量公式只用在官方地址上；别处请写一张图最多记几个 Token")
    wanted = {k: clean[k] for k in raw}
    if view and not doc["mine"]:
        for key in [k for k in wanted if view["from"].get(k) == "reader" and wanted[k] != view[k]]:
            kept.append({"ref": ref, "field": key, "was": view[key], "now": wanted.pop(key)})
    blank = {**dict.fromkeys(_OLD_FACTS), **_blank()}
    changed = {k: v for k, v in wanted.items() if v != (view or blank)[k]}
    if view and not changed:
        return
    rows += [{"ref": ref, "field": k, "was": (view or blank)[k], "now": v} for k, v in changed.items()] or [{"ref": ref, "field": "model", "was": None, "now": name}]
    own = _own(data, cid)
    old = next((m for m in own["models"] if m["name"] == name), None)
    made = _stored({"name": clean["name"], **changed, "basis": f"{doc['source']}（{doc['checked']} 核）"}, old, view, "reader" if doc["mine"] else "update", doc["trust"])
    made["trust"] = doc["trust"]
    if doc["effective"]:
        made["effective"] = doc["effective"]
    own["models"] = [made if m is old else m for m in own["models"]] if old else [*own["models"], made]
    _no_borrowed_names([_seen(cid, own, m) for m in own["models"]])


def _renew_price(data: dict[str, Any], doc: dict[str, Any], ref: str, raw: Any, rows: list[dict[str, Any]], kept: list[dict[str, Any]]) -> None:
    if _find(data, ref) is None:
        raise ConnectionProblem("更新文件里有一份价，它的型号引用在这台电脑的连接表里没有")
    if not isinstance(raw, dict) or not raw:
        raise ConnectionProblem(f"{ref} 的价要逐档写")
    made = _clean_rates({"source": doc["source"], "checked": doc["checked"], **({"effective": doc["effective"]} if doc["effective"] else {}), **raw})
    old = data["rates"].get(ref)
    told = {k: v for k, v in (old or {}).items() if k in RATE_KEYS + RATE_ABOUT + RATE_MORE}
    if told == made:
        return
    if old and not doc["mine"] and data.get("rate_from", {}).get(ref) != "update":
        kept.append({"ref": ref, "field": "rates", "was": told, "now": made})
        return
    rows.append({"ref": ref, "field": "rates", "was": told or None, "now": made})
    data["rates"][ref] = {**made, **{k: v for k, v in (old or {}).items() if k not in told}}
    origin = data.setdefault("rate_from", {})
    origin.pop(ref, None) if doc["mine"] else origin.update({ref: "update"})


def preview_update(given: Any) -> dict[str, Any]:
    """看一份更新文件会改什么，不写。rows 是要改的，kept 是读者手填过、留着没改的，token 是照这一眼确认要的码。"""
    doc, data = _document(given), _read()
    was = _mark(data)
    rows, kept = _apply(data, doc)
    return {"rows": rows, "kept": kept, "source": doc["source"], "checked": doc["checked"], "effective": doc["effective"], "trust": doc["trust"], "mine": doc["mine"],
            "token": _mark([was, doc])[:12]}


def apply_update(given: Any, token: str) -> dict[str, Any]:
    """照码收下。连接表或者文件在看过以后变了的不收；有一处不对整份不收。不碰任何一本书。"""
    doc = _document(given)
    with _writing() as data:
        if _mark([_mark(data), doc])[:12] != token:
            raise ConnectionProblem("连接表或者更新文件在你看过以后变了，没有收。请再看一遍差异，照新的码确认")
        rows, kept = _apply(data, doc)
    return {"rows": rows, "kept": kept}
