"""本机钥匙：Windows 凭据管理器里存、取、换、删，或者只在这个进程的内存里用一阵。

- 只认本产品自己的固定目标名。不翻环境变量、旧配置、桌面和别的程序的凭据。
- 钥匙一进来就装进 Secret：打印、报错、存盘都看不到内容，只有连接写授权头的那一刻才 reveal。
- 说给人听的话、异常里都不带钥匙的任何片段。
- 普通查看只说得出“还没查过”。读者点名查哪一条，才去读哪一条；查到的只留“有没有”，不留内容。
- 对方认不认这把钥匙，发件时记一笔结论（连接近况.json：哪条连接、几时、认不认），不记钥匙和原话。钥匙一换，旧结论作废。
"""

from __future__ import annotations

import contextlib
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

TARGETS = {"deepseek": "新译局第二代/DeepSeek 钥匙"}  # 连接名 → 凭据管理器里的目标名
PIPE_FLAG = "--钥匙走管道"  # 工作台起子命令时用：钥匙从标准输入的第一行来，不上命令行，写法里不列
IN_MANAGER, IN_MEMORY = "存在 Windows 凭据管理器里", "仅本次使用，关闭工作台后需要重新填写"
UNCHECKED = "尚未检查（普通查看不读取 Windows 凭据管理器）"
ANSWERS = "连接近况.json"

_KEY = re.compile(r"sk-[A-Za-z0-9_-]{16,200}")
_ANY_KEY = re.compile(r"[\x21-\x7e]{8,400}")  # 各家的样子不一样，只核是一整串、没有空格和中文
_IN_TEXT = re.compile(r"(?<![A-Za-z0-9_-])" + _KEY.pattern + r"(?![A-Za-z0-9_-])")
_MAX_DOCX, _MAX_XML = 20 * 1024 * 1024, 20 * 1024 * 1024
_WORDS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class KeyProblem(Exception):
    """钥匙填得不对、取不到、存不下；话里不带内容。"""


class Secret:
    """一把钥匙。除了 reveal，哪里都看不到内容。"""

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    def reveal(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return "<钥匙>"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __reduce_ex__(self, protocol: Any) -> Any:
        raise TypeError("钥匙不许存盘")


def slot(connection: str, base: str) -> str:
    """一条连接的钥匙叫什么：连接号和接收地址一起认。书里带来的说明地址对不上，就取不到这把钥匙。

    DeepSeek 官方那一条沿用先前的名字，填过的不用再填。
    """
    from . import deepseek

    if (connection, base) == (deepseek.NAME, "https://" + deepseek.HOST):
        return deepseek.NAME
    return f"{connection}@{base}"


def _target(name: str) -> str:
    from . import apart

    return (TARGETS.get(name) or f"新译局第二代/连接/{name}") + apart.mark()  # 独立环境看不见平时存的


def check(text: Any, name: str = "deepseek") -> Secret:
    """核样子：前后空白去掉，整串要像一把钥匙。样子不对的不存、不发，免得把别的东西送出去。"""
    text = text.strip() if isinstance(text, str) else ""
    if name not in TARGETS:
        if not _ANY_KEY.fullmatch(text):
            raise KeyProblem("这不像一把密钥（应该是一整串字母、数字和符号，没有空格和中文）。没有保存，也没有使用")
        return Secret(text)
    if not _KEY.fullmatch(text):
        raise KeyProblem("这不像一把 DeepSeek 密钥（应该是 sk- 开头的一长串字母数字，没有空格）。没有保存，也没有使用")
    return Secret(text)


# --- 用哪一把 ---

_held: dict[str, Secret] = {}
_known_in_manager: dict[str, bool] = {}  # 仅记录本进程显式存、删、查以后的状态，查询状态绝不自行读凭据管理器
_unreadable: dict[str, str] = {}  # 查过、本机读不出来的那几条：为什么


def hold(name: str, secret: Secret | None) -> None:
    """只在这个进程里用；给空就是放下。"""
    if secret is None:
        _held.pop(name, None)
    else:
        _held[name] = secret


def held(name: str) -> Secret | None:
    return _held.get(name)


def note_saved(name: str) -> None:
    """本进程通过子窗口存进凭据管理器后登记；不读回内容。"""
    _known_in_manager[name] = True
    _unreadable.pop(name, None)


def look_here(name: str) -> None:
    """读者点了“仅在本机检查”：只读这一条，记下有没有、读不读得出，内容当场放掉。不问服务商。"""
    _unreadable.pop(name, None)
    try:
        _known_in_manager[name] = load(name) is not None
    except KeyProblem as exc:
        _known_in_manager.pop(name, None)
        _unreadable[name] = str(exc)


def clear_known(name: str | None = None) -> None:
    """清除本进程记录的凭据管理器状态（多用于隔离测试清理）。"""
    if name is None:
        _known_in_manager.clear()
        _unreadable.clear()
    else:
        _known_in_manager.pop(name, None)
        _unreadable.pop(name, None)


def find(name: str) -> Secret | None:
    """仅在已获授权的真连接发件确有需要时取用：先用内存里这一把，没有再看凭据管理器里本产品那一条。"""
    return _held.get(name) or load(name)


def status(name: str) -> tuple[str, str | None]:
    """不读取本机凭据管理器内容的无损状态查询：返回 (状态码, 给读者看的话)。"""
    if name in _held:
        return "memory", IN_MEMORY
    if os.name != "nt":
        return "none", None
    if name in _unreadable:
        return "unreadable", _unreadable[name]
    known = _known_in_manager.get(name)
    if known is True:
        return "manager", IN_MANAGER
    if known is False:
        return "none", None
    return "unchecked", UNCHECKED


def where(name: str) -> str | None:
    """现在确定用得上的那一把在哪里；未检查或没有就交回空。绝不为了查询状态去读 Windows 凭据管理器。"""
    state, label = status(name)
    return label if state in ("memory", "manager") else None


# --- 对方认不认 ---


def _answers() -> dict[str, Any]:
    from .connections import home
    from .storage import read_json

    try:
        return {k: v for k, v in read_json(home() / ANSWERS).items() if isinstance(v, dict)}
    except (OSError, ValueError):
        return {}  # 只是一份近况，坏了当作没有


def _note(change: Any) -> None:
    from .connections import home
    from .storage import changing_json

    with contextlib.suppress(OSError):  # 记不下近况不能耽误收件，也不能拦住存钥匙
        with changing_json(home() / ANSWERS, _answers) as told:
            change(told)


def heard(fact: dict[str, Any], verdict: str) -> None:
    """发件的连接听到对方的答话：ok、refused（不认）、expired（过期）、no_access（没有权限用这个型号）。"""
    name = slot(fact["connection"], fact["base"])
    row = {"verdict": verdict, "at": time.time(), "where": "memory" if name in _held else "manager"}

    def change(told: dict[str, Any]) -> None:
        mine = told.setdefault(name, {})
        if verdict in ("refused", "expired"):
            mine.clear()  # 这把钥匙不认了，先前哪个型号能用都不算数
            mine[""] = row
        else:
            mine.pop("", None)
            mine[fact["model"]] = row

    _note(change)


def forget_answers(name: str) -> None:
    """钥匙换了、删了：先前的“能用”“不认”都不是说这一把的。"""
    if name in _answers():
        _note(lambda told: told.pop(name, None))


def answers(name: str) -> dict[str, dict[str, Any]]:
    """现在这把钥匙上次发件的结论：型号名 → 结论；整把都不认的记在空名下。放在别处的钥匙得来的不算。"""
    where = status(name)[0]
    return {k: v for k, v in _answers().get(name, {}).items() if isinstance(v, dict) and v.get("where") == where}


# --- Windows 凭据管理器 ---


def _advapi() -> Any:
    if os.name != "nt":
        raise KeyProblem("这台电脑没有 Windows 凭据管理器，只能选“只在工作台开着时用”")
    import ctypes
    from ctypes import wintypes

    class Credential(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                    ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                    ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.CredWriteW.argtypes = (ctypes.POINTER(Credential), wintypes.DWORD)
    api.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential)))
    api.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    api.CredFree.argtypes = (ctypes.c_void_p,)
    api.CredFree.restype = None
    for name in ("CredWriteW", "CredReadW", "CredDeleteW"):
        getattr(api, name).restype = wintypes.BOOL
    return ctypes, api, Credential


_GENERIC, _THIS_MACHINE, _NOT_FOUND = 1, 2, 1168


def save(name: str, secret: Secret) -> None:
    """存进当前 Windows 用户名下；已经有的就换掉。"""
    ctypes, api, Credential = _advapi()
    blob = secret.reveal().encode("utf-8")
    raw = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    record = Credential(Type=_GENERIC, TargetName=_target(name), CredentialBlobSize=len(blob),
                        CredentialBlob=ctypes.cast(raw, ctypes.POINTER(ctypes.c_ubyte)), Persist=_THIS_MACHINE, UserName=name[:200])
    done, code = api.CredWriteW(ctypes.byref(record), 0), ctypes.get_last_error()
    ctypes.memset(raw, 0, len(blob))
    if not done:
        raise KeyProblem(f"Windows 凭据管理器拒绝保存（代码 {code}）。密钥没有保存")
    note_saved(name)
    forget_answers(name)


def load(name: str) -> Secret | None:
    if os.name != "nt":
        return None
    ctypes, api, Credential = _advapi()
    found = ctypes.POINTER(Credential)()
    if not api.CredReadW(_target(name), _GENERIC, 0, ctypes.byref(found)):
        if (code := ctypes.get_last_error()) == _NOT_FOUND:
            return None
        raise KeyProblem(f"Windows 凭据管理器读不出来（代码 {code}）")
    try:
        blob = ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize)
    finally:
        api.CredFree(found)
    try:
        return check(blob.decode("utf-8"), name)
    except (UnicodeDecodeError, KeyProblem):
        raise KeyProblem("凭据管理器里保存的内容不像密钥，请删除以后重新填写") from None


def delete(name: str) -> bool:
    """内存里的和存着的一起删；本来就没有的交回假。"""
    had = _held.pop(name, None) is not None
    _unreadable.pop(name, None)
    forget_answers(name)
    if os.name != "nt":
        return had
    ctypes, api, _ = _advapi()
    if api.CredDeleteW(_target(name), _GENERIC, 0):
        _known_in_manager[name] = False
        return True
    if (code := ctypes.get_last_error()) != _NOT_FOUND:
        raise KeyProblem(f"Windows 凭据管理器拒绝删除（代码 {code}）")
    _known_in_manager[name] = False
    return had


# --- 从读者点选的一份 Word 文档里取 ---


def from_docx(path: Path, name: str = "deepseek") -> Secret:
    """只读正文的字，找唯一的一把钥匙。不跑宏，不跟链接，不解嵌入的东西；没有或者不止一把就不取。"""
    try:
        if path.suffix.lower() != ".docx" or path.stat().st_size > _MAX_DOCX:
            raise KeyProblem("只支持一份 .docx 文档，而且不能太大。没有读取")
        with zipfile.ZipFile(path) as pack:
            entry = pack.getinfo("word/document.xml")
            if entry.file_size > _MAX_XML:
                raise KeyProblem("这份文档太大，没有读取")
            with pack.open(entry) as part:
                data = part.read(_MAX_XML + 1)
        if len(data) > _MAX_XML or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise KeyProblem("这份文档的格式不能识别，没有读取")
        body = ElementTree.fromstring(data)
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError, NotImplementedError, ElementTree.ParseError):
        raise KeyProblem("这份文档读不出来：不是 .docx、坏了、加了密，或者正被占用。没有读取") from None
    # 一把钥匙在文档里常被切成几截，照段落接起来再找
    found = {m.group(0) for p in body.iter(_WORDS + "p") for m in _IN_TEXT.finditer("".join(t.text or "" for t in p.iter(_WORDS + "t")))}
    if len(found) != 1:
        raise KeyProblem("这份文档里没有找到密钥，没有读取" if not found else "这份文档里不止一把密钥，不能确定用哪一把，没有读取")
    return check(found.pop(), name)
