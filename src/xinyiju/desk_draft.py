"""三张单子上还没签字的草稿：第一屏、第二次点头、正式报价，各书各阶段分开存在这台电脑的设置夹里（办理草稿/<键>.json）。

- 只是替读者记着屏幕上填了什么，不是准许：不进书库、不拿书锁、不进出版物，存、取、恢复默认都不会发出任何请求。
- 认书凭 书架实际位置＋书号＋副本号；还没建书的凭 书架＋原件内容。从不按书名认，同名的、拷出去的另一份都不串。
- 原始输入照原样存，读得出的值和毛病现算。没有这一格、空着、写了否、写了零、写得不对，是五回事。
- 存的时候要带手上那一版的号，号对不上就不写，交回现在的那一份；签字也核这个号，和要签的几样逐项对一遍。
- 原件、单子、用的服务在存过以后变了的，那几格标成“要重新确认”，仍摆原来填的，确认以前签不了。
- 文件坏了照实说读不出，不动它，更不当成没填过。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from http import HTTPStatus
from pathlib import Path
from typing import Any

from . import app_connect, batches, connections, credentials, front_desk, pricing, sources
from . import commission as cm
from . import d_draft as d
from .storage import changing_json, read_json

FOLDER = "办理草稿"
OPENING, DEAL, QUOTE = STAGES = ("opening", "deal", "quote")
_FORMAT = 1
_LONGEST, _WIDEST = 500, 20_000  # 一格最多几个字；一张小表写成 JSON 最多几个字

# 只收这几样，说给读者听时各叫什么。钥匙、码、已同意、补发许可都不在里面，来了就拒
TEXTS = {"pages": "办哪些页", "trial_pages": "试读哪几页", "title": "中文书名", "folder": "放进哪个文件夹", "gaps": "没抄出来的页怎么办", "stop": "办到哪里",
         "cap": "累计上限", "money_cap": "金额上限", "at_once": "同时发几件", "model": "模型", "second": "更强模型"}
FLAGS = {"try_translate": "试译", "notes": "AI 注", "guide": "导读", "front_matter": "出版事务也译", "keep_missing": "缺口照实标出", "trial_later": "试读页识书以后再挑", "money_on": "金额保护"}
TABLES = {"plan": "服务和模型", "choices": "译哪些部分", "caps": "两种办法各自的上限"}
NAMES = {**TEXTS, **FLAGS, **TABLES}
CARRY = ("notes", "guide", "keep_missing")  # 上一张签过的选择，下一张照着摆
_NOT_HELD = ("cap", "money_on", "money_cap", "at_once")  # 先收进书房不授权，这几样不带

Fields = dict[str, Any]


@dataclass
class _Spot:
    """这一份草稿管的是哪一本、这一刻的事实。"""

    path: Path
    source: str  # 原件内容
    step: str = ""  # 这张单子依据的委托和底本；换了一张就不是同一张
    pages: int = 0
    by_token: bool = True
    title: str = ""  # 读者先前给过的书名
    signed: frozenset[str] = frozenset()  # 书里记着的历次委托的码
    now: dict[str, Any] | None = None  # 现在生效的委托
    files: frozenset[str] = frozenset()  # 书里存着的原件
    encoding: str = ""  # 有两种读法的 TXT，照哪一种读的；别的都是空串
    shelf: Path = field(default_factory=Path)
    folder: Path | None = None


def _refused(words: str, status: HTTPStatus = HTTPStatus.CONFLICT, **more: Any) -> Exception:
    made = app_connect._refused(words, status)
    made.more = more  # 连同这几样一起交回网页
    return made


# --- 认是哪一份 ---


def _path(*mark: str) -> Path:
    return connections.home() / FOLDER / f"{hashlib.sha256(json.dumps(mark, ensure_ascii=False).encode()).hexdigest()[:32]}.json"


def _shelf(root: Path) -> str:
    return os.path.normcase(str(root.resolve()))


def _spot(desk: Any, folder: Path | None, ask: dict[str, Any]) -> _Spot:
    shelf = desk.shelf.root
    if folder is None:
        picked = desk.picked
        if not picked or ask.get("pdf") != picked["id"]:
            raise _refused("请先点选一份原书。")
        source = "+".join(picked.get("seal") or [str(p) for p in picked["paths"]])
        encoding = picked["encoding"] if picked.get("other_reading") else ""  # 同一份原件换种读法是另一份草稿；只有一种读法的，键和从前一样
        return _Spot(_path(_shelf(shelf), "原件", source, *([encoding] if encoding else [])), source, pages=picked["pages"], shelf=shelf, encoding=encoding)
    from . import book_app

    with book_app.reading(folder) as store:
        meta, c = store.get_book_meta(), cm.current(store)
        files = {o.original_id: o.sha256 for o in store.list_originals() if not o.original_id.startswith("page_img")}
        return _Spot(
            _path(_shelf(shelf), "书", meta["book_id"], meta["copy_id"]), files.get(book_app.ORIGINAL_ID, ""),
            f"{cm.adopted_version(store, 'commission')}/{cm.adopted_version(store, 'draft_snapshot')}",
            pages=len(d.adopted(store, "page_manifest") and d.page_ids(store)) or len(c["pages"] if c else ()), by_token=pricing.by_token(store),
            title=front_desk.reader_title(store),
            signed=frozenset(r.content["token"] for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="commission")),
            now=_in_force(store, c), files=frozenset(files.values()), encoding=sources.encoding_of(store), shelf=shelf, folder=folder)


def _in_force(store: Any, c: dict[str, Any] | None) -> dict[str, Any] | None:
    """现在真正管着这本书的那一份委托：改草稿不动它。"""
    if c is None or c["stage"] == cm.HELD:
        return None
    choices, plan = c["choices"], c["choices"].get(cm.SERVICE)
    chosen = (choices.get(cm.THROUGH) or {}).get("选项") or choices
    return {"stage": c["stage"], "stop": choices.get(cm.STOP_AT), "pages": [int(p[1:]) for p in c["pages"]], "cap": store.get_book_meta()["budget_limit_micros"],
            "title": front_desk.reader_title(store), "notes": chosen.get("AI 注"), "guide": chosen.get("导读"), "keep_missing": chosen.get("缺口照做"),
            "plan": plan and {**{k: plan[k] for k in ("default", "processes", "second")}, **({"cache": "on" if plan["cache"] else "off"} if "cache" in plan else {}),
                              **({batches.FIELD: plan[batches.FIELD]} if batches.FIELD in plan else {})}}


# --- 文件 ---


def _load(path: Path) -> dict[str, Any]:
    try:
        told = read_json(path)
        if not told:
            return {"format": _FORMAT, "stages": {}}
        if told["format"] != _FORMAT:
            raise ValueError("不是这一版的写法")
        for stage, rec in told["stages"].items():
            if stage not in STAGES or type(rec["rev"]) is not int:
                raise ValueError("阶段或者号不对")
            for key, x in (rec["fields"] or {}).items():
                _check_shape(key, x["raw"])
                if not isinstance(x["seen"], dict):
                    raise ValueError("没有写明照的事实")
        return told
    except Exception as exc:  # noqa: BLE001 - 坏成什么样都一样说
        raise _refused(f"先前存的草稿读不出来（{FOLDER}/{path.name}），没有改动它。要继续填写，请先把它移开。", broken=True) from exc


def _changing(spot: _Spot, work: Callable[[dict[str, Any]], Any]) -> Any:
    """拿着锁读、改、整个换上去。写不进就照实说，原来那一份不动。"""
    try:
        with changing_json(spot.path, lambda: _load(spot.path)) as told:
            return work(told)
    except OSError as exc:
        raise _refused(f"草稿没有存下来：设置文件夹不能写入（{exc.strerror or type(exc).__name__}）。") from exc


def _stage(ask: dict[str, Any]) -> str:
    if (stage := ask.get("stage")) not in STAGES:
        raise _refused("没有指明是哪一张报价的草稿。", HTTPStatus.BAD_REQUEST)
    return stage


def _record(told: dict[str, Any], stage: str) -> dict[str, Any]:
    return told["stages"].get(stage) or {"rev": 0, "saved_at": None, "fields": None}


# --- 一格一格地读 ---


def _check_shape(key: str, raw: Any) -> None:
    """只收白名单里的，样子也要对；写得对不对另说。"""
    if key not in NAMES:
        raise _refused(f"草稿里不收“{key}”。API 密钥、确认码、同意和补发许可一律不存。", HTTPStatus.BAD_REQUEST)
    if key in FLAGS:
        fine = type(raw) is bool
    elif key in TEXTS:
        fine = isinstance(raw, str) and len(raw) <= _LONGEST
    elif not isinstance(raw, dict):
        fine = False
    elif key == "plan":
        fine = set(raw) <= {"default", "processes", "second", "cache", batches.FIELD} and app_connect.asked_plan({"plan": raw}) is not None
    elif key == "caps":
        fine = set(raw) <= {cm.TO_BOOK, cm.TO_NAMES} and all(isinstance(x, str) for x in raw.values())
    else:
        fine = all(re.fullmatch(r"U\d{4,}", str(k)) and type(v) is bool for k, v in raw.items())
    text = json.dumps(raw, ensure_ascii=False)
    if not fine or len(text) > _WIDEST:
        raise _refused(f"“{NAMES[key]}”这一格的样子不对，没有存。", HTTPStatus.BAD_REQUEST)
    if credentials._IN_TEXT.search(text):
        raise _refused(f"“{NAMES[key]}”这一格里像是一个 API 密钥，没有存。密钥只在另开的窗口里填写。", HTTPStatus.BAD_REQUEST)


def _pages(spot: _Spot, raw: str) -> list[int] | None:
    from . import book_app

    if not raw.strip():
        return None
    try:
        found = book_app._page_list(raw)
    except Exception:  # noqa: BLE001 - argparse 的话是说给命令行的
        raise ValueError("页的写法不对，要像 1-3,5 这样") from None
    if found[-1] > spot.pages:
        raise ValueError(f"这份原书只有 {spot.pages} 页，没有第 {found[-1]} 页")
    return found


def _amount(spot: _Spot, raw: str) -> int | str | None:
    """累计上限。Token 的认 800K、1.5M、80万 和千分位；模拟单位照原样。"""
    if not (text := re.sub(r"[,，\s]|Token", "", raw, flags=re.I)):
        return None
    if not spot.by_token:
        if not re.fullmatch(r"\d{1,13}(\.\d{1,6})?", text) or not Decimal(text):
            raise ValueError("上限要写成正数")
        return f"{Decimal(text).normalize():f}"
    found = re.fullmatch(r"(\d{1,13}(?:\.\d{1,6})?)([KkMm万]?)", text)
    count = Decimal(found[1]) * {"": 1, "K": 1_000, "M": 1_000_000, "万": 10_000}[found[2].upper()] if found else Decimal(0)
    if count != int(count) or not 0 < count <= 10**12:
        raise ValueError("上限要写成正整数个 Token，像 2000000、800K 或者 2.5M")
    return int(count)


def _money(raw: str) -> str | None:
    if not (text := raw.strip()):
        return None
    if not re.fullmatch(r"\d{1,9}(\.\d{1,9})?", text) or not Decimal(text):  # 和 money_guard.nano_of 一样严，不认逗号
        raise ValueError("金额要写成 1000 或者 30.5 这样，不带逗号，要大于零")
    return f"{Decimal(text).normalize():f}"


def _value(spot: _Spot, stage: str, key: str, raw: Any) -> Any:
    """读出这一格的意思；空着的交回空，读不通的抛 ValueError。"""
    if key in FLAGS or key == "choices":
        return raw
    if key in ("pages", "trial_pages"):
        return _pages(spot, raw)
    if key == "cap":
        return _amount(spot, raw)
    if key == "caps":
        return {k: _amount(spot, x) for k, x in sorted(raw.items())}
    if key == "money_cap":
        return _money(raw)
    if key == "plan":
        plan = app_connect.asked_plan({"plan": raw})
        if not plan["default"]:
            raise ValueError("还没有选用哪个模型")
        return {**plan, "processes": {k: v for k, v in sorted(plan["processes"].items()) if v}}
    text = raw.strip()
    if key == "title":
        if len(text) > 200 or any(ord(c) < 32 for c in text):
            raise ValueError("书名写在一行里，最多 200 个字")
        if not text and spot.title and stage != OPENING:
            raise ValueError(f"书名先前已经定为“{spot.title}”，不能清空；要换请填写新的")
    elif key == "gaps" and text not in ("", "照做", "重读"):
        raise ValueError("只能选“照做”或者“重读”")
    elif key == "stop" and text not in ("", cm.TO_TRIAL, cm.TO_NAMES, cm.TO_BOOK):
        raise ValueError("没有这个停点")
    elif key == "at_once" and text and not (re.fullmatch("[1-9][0-9]?", text) and int(text) <= cm.MOST_AT_ONCE):
        raise ValueError(f"同时发几件要写 1 到 {cm.MOST_AT_ONCE}")
    return text or None


def _read(spot: _Spot, stage: str, key: str, raw: Any) -> dict[str, Any]:
    try:
        return {"raw": raw, "value": _value(spot, stage, key, raw), "bad": ""}
    except ValueError as exc:
        return {"raw": raw, "value": None, "bad": str(exc)}


# --- 存过以后变没变 ---


def _refs(plan: dict[str, Any]) -> list[str]:
    return sorted({x for x in (plan.get("default"), plan.get("second"), *(plan.get("processes") or {}).values()) if x})


def _seen(spot: _Spot, key: str, raw: Any) -> dict[str, str]:
    """存这一格时照的事实：原件、单子，和用到的型号说明。"""
    out = {"source": spot.source, "step": spot.step}
    if key == "plan":
        facts = [[ref, connections.essence(connections.fact(ref)) or {}] for ref in _refs(raw)]
        out["service"] = hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    return out


def _stale(spot: _Spot, key: str, row: dict[str, Any]) -> str:
    """这一格存过以后，它照的事实变了没有；变了的说一句为什么。"""
    was, now, name = row["seen"], _seen(spot, key, row["raw"]), NAMES[key]
    if was.get("source") != now["source"]:
        return f"{name}：原件换过，这是按先前那一份填写的"
    if was.get("step") != now["step"]:
        return f"{name}：书已经办到另一张报价，这是按先前那一张填写的"
    if was.get("service") != now.get("service"):
        gone = [ref for ref in _refs(row["raw"]) if connections.fact(ref) is None]
        return f"{name}：{'、'.join(gone)} 已经不在本机的连接里" if gone else f"{name}：选用的模型，资料在保存草稿以后改过"
    if was.get("unsure"):
        return f"{name}：原件、报价或服务变过，还没有重新确认"
    return ""


def _used_up(spot: _Spot, rec: dict[str, Any]) -> bool:
    """这一版已经签成了：书里有照它的码记下的委托，或者照它开成了书。只点过头、命令没有办成的不算，草稿还在。"""
    mark = rec.get("signed")
    if not mark or mark["rev"] != rec["rev"]:
        return False
    return _opened(spot, mark) if mark.get("folder") else mark["token"] in spot.signed


def _opened(spot: _Spot, mark: dict[str, Any]) -> bool:
    """那个文件夹里的，是不是点头以后照这份原件建成的那一本。只是同名、本来就在那里的不算。"""
    from . import book_app, bookshelf

    folder = spot.shelf / mark["folder"]
    if not bookshelf.is_book(folder):
        return False
    try:
        with book_app.reading(folder) as store:
            born = store.conn.execute("SELECT created_at FROM book_meta").fetchone()[0]
            if spot.encoding and sources.encoding_of(store) != spot.encoding:
                return False
            return born >= mark["at"] and bool(set(spot.source.split("+")) & {o.sha256 for o in store.list_originals()})
    except Exception:  # noqa: BLE001 - 正在建、打不开，都还说不上建成
        return False


def _alive(spot: _Spot, rec: dict[str, Any]) -> Fields | None:
    return None if rec["fields"] is None or _used_up(spot, rec) else rec["fields"]


# --- 看 ---


def _view(spot: _Spot, stage: str, told: dict[str, Any]) -> dict[str, Any]:
    rec = _record(told, stage)
    rows = _alive(spot, rec)
    out = {"stage": stage, "rev": rec["rev"], "saved_at": None, "fields": None, "stale": [], "carried": None, "seen": None, "now": spot.now}
    if rows is None:  # 说过恢复默认的，就摆默认，不再替他接着上一张
        return {**out, "carried": None if rec["rev"] and rec["fields"] is None else _carried(spot, stage, told)}
    return {**out, "saved_at": rec["saved_at"], "seen": rec.get("seen"), "fields": {k: _read(spot, stage, k, x["raw"]) for k, x in rows.items()},
            "stale": [{"field": k, "words": words} for k, x in rows.items() if (words := _stale(spot, k, x))]}


def _carried(spot: _Spot, stage: str, told: dict[str, Any]) -> dict[str, Any] | None:
    """这一张还没有草稿时，读者前面选过的接着摆：上一张签成的注、导读、缺口；先收进书房以前在第一屏填的。只是初值，照样要他点头。"""
    if stage == OPENING:
        if spot.folder is None or spot.folder.parent != spot.shelf:
            return None
        before = _load(_waiting(spot.shelf, spot.folder.name))["stages"].get(OPENING)
        if not before or not set(before["source"].split("+")) & spot.files or before.get("encoding", spot.encoding) != spot.encoding:
            return None
        fields, words = {k: x for k, x in before["fields"].items() if k != "folder"}, "先收进书房以前你在第一屏填的"
    else:
        before = next((r for x in (QUOTE, DEAL) if (r := told["stages"].get(x)) and r["fields"] and _used_up(spot, r)), None)
        fields, words = {k: before["fields"][k] for k in CARRY if before and k in before["fields"]}, "你上一张签字时选的"
    return {"words": words, "fields": {k: _read(spot, stage, k, x["raw"]) for k, x in fields.items()}} if fields else None


def _waiting(shelf: Path, name: str) -> Path:
    """先收进书房的那一本，建成以前书号还不知道，先照文件夹记着。"""
    return _path(_shelf(shelf), "夹", name)


def look_draft(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """这一张单子上次填到哪里。只看，不写。"""
    stage, spot = _stage(ask), _spot(desk, folder, ask)
    return _view(spot, stage, _load(spot.path))


# --- 存、恢复默认 ---


def _same_rev(spot: _Spot, stage: str, told: dict[str, Any], rev: Any) -> dict[str, Any]:
    rec = _record(told, stage)
    if type(rev) is not int or rev != rec["rev"]:
        raise _refused("另一个窗口改过这张报价的草稿，这边的没有保存。", theirs=_view(spot, stage, told))
    return rec


def save_draft(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """整张存一版。confirm 点名的几格，是读者看过变化、说照现在的认；unsure 是两个窗口里选了这一边、可本来就等着重新确认的。"""
    stage, given, confirm, unsure = _stage(ask), ask.get("fields"), ask.get("confirm") or [], ask.get("unsure") or []
    if not isinstance(given, dict) or not given or not isinstance(confirm, list) or not isinstance(unsure, list):
        raise _refused("草稿的样子不对，没有存。", HTTPStatus.BAD_REQUEST)
    for key, raw in given.items():
        _check_shape(key, raw)
    spot = _spot(desk, folder, ask)

    def work(told: dict[str, Any]) -> dict[str, Any]:
        rec = _same_rev(spot, stage, told, ask.get("rev"))
        was = _alive(spot, rec) or {}
        kept = {k: was[k]["seen"] if k in was and was[k]["raw"] == raw and k not in confirm else _seen(spot, k, raw) for k, raw in given.items()}
        kept |= {k: {**kept[k], "unsure": "是"} for k in unsure if k in kept}
        made = {"rev": rec["rev"] + 1, "saved_at": time.time(), "fields": {k: {"raw": raw, "seen": kept[k]} for k, raw in given.items()}, "seen": rec.get("seen") if was else None}
        told["stages"][stage] = made
        view = _view(spot, stage, told)
        return {"rev": made["rev"], "saved_at": made["saved_at"], "stale": view["stale"], "bad": {k: x["bad"] for k, x in view["fields"].items() if x["bad"]}}

    return _changing(spot, work)


def drop_draft(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """恢复默认，只管这一阶段。broken 为真的是把读不出的那一份挪到旁边（不删），从头存起。"""
    stage, spot = _stage(ask), _spot(desk, folder, ask)
    if ask.get("broken") is True:
        return _set_aside(spot)

    def work(told: dict[str, Any]) -> dict[str, Any]:
        rec = _same_rev(spot, stage, told, ask.get("rev"))
        told["stages"][stage] = {"rev": rec["rev"] + 1, "saved_at": time.time(), "fields": None}
        return {"rev": rec["rev"] + 1, "saved_at": None}

    return _changing(spot, work)


def _set_aside(spot: _Spot) -> dict[str, Any]:
    from .workbench import Refused

    for path in (spot.path, *([_waiting(spot.shelf, spot.folder.name)] if spot.folder else [])):  # 先收进书房带过来的那一份也可能坏
        try:
            _load(path)
        except Refused:
            aside = path.with_name(f"{path.stem}.读不出-{time.strftime('%m%d-%H%M%S')}.json")
            try:
                os.replace(path, aside)
            except OSError as exc:
                raise _refused("读不出的草稿不能移开，没有改动。") from exc
            return {"rev": _record(_load(spot.path), OPENING)["rev"] if path != spot.path else 0, "saved_at": None, "kept": aside.name}
    raise _refused("草稿现在可以读取，没有移开。请重新打开这张报价。")


def note_sheet(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """记下读者照这一版草稿看过的那张单子上的几个数，下回打开好说哪里变了。没有草稿的不记。"""
    stage, rows = _stage(ask), ask.get("rows")
    if not isinstance(rows, list) or len(rows) > 40 or not all(isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) and len(x) <= 400 for x in r) for r in rows):
        raise _refused("报价的格式不对，没有记录。", HTTPStatus.BAD_REQUEST)
    spot = _spot(desk, folder, ask)

    def work(told: dict[str, Any]) -> dict[str, Any]:
        rec = _record(told, stage)
        if noted := rec["fields"] is not None and rec["rev"] == ask.get("rev"):
            rec["seen"] = {"rows": rows, "at": time.time()}
        return {"noted": noted}

    return _changing(spot, work)


# --- 签字 ---


def _wanted(ask: dict[str, Any]) -> Fields:
    """签字请求里的几样，写成和草稿一样的格子。"""
    out = {k: ask[k] for k in NAMES if ask.get(k) is not None}
    if isinstance(money := ask.get("money"), dict):
        out |= {"money_on": money.get("on"), "money_cap": money.get("cap") or ""}
    if "at_once" in out:
        out["at_once"] = str(out["at_once"])
    return out


def _off(spot: _Spot, stage: str, rows: Fields, ask: dict[str, Any]) -> list[str]:
    """草稿和要签的哪几格对不上。空着和没有这一格一样看；关着的金额保护，格子里剩的数不算；读不通的一律算对不上。"""
    wanted, kept = _wanted(ask), {k: x["raw"] for k, x in rows.items()}
    # 停点由点哪一只钮定，不预选；“以后再挑”签下去就是试读页空着；报价单上改名字另存，不随签字走
    skip = {"stop", "trial_later", *(_NOT_HELD if ask.get("hold") is True else ()), *(("title",) if stage == QUOTE else ())}

    def told(fields: Fields, key: str) -> Any:
        if key not in fields or (key == "money_cap" and not fields.get("money_on")):
            return None
        _check_shape(key, fields[key])
        got = _value(spot, stage, key, fields[key])
        return ({k: v for k, v in got.items() if v is not None} or None) if key == "caps" else None if got == {} else got

    out = []
    for key in (k for k in NAMES if k not in skip and (k in kept or k in wanted)):
        try:
            if told(kept, key) != told(wanted, key):
                out.append(NAMES[key])
        except ValueError as exc:
            out.append(f"{NAMES[key]}（{exc}）")
    return out


def signing(desk: Any, folder: Path | None, ask: dict[str, Any], go: Callable[[], Any]) -> Any:
    """签字以前核草稿：要签的就是现在这一版、几样逐项一致、没有等着重新确认的，才交给 go 去办。

    办之前先记下这一版交给了哪一张；书里真有了那张委托，这一版才算用掉。没有带号来的（命令、旧页面），只要这一张没有草稿就照办。
    """
    stage, rev = ask.get("sheet"), ask.get("draft_rev")
    if stage not in STAGES or (folder is None and not desk.picked):
        return go()  # 没有这张单子、没有点选原书的，由办的那一头说
    spot = _spot(desk, folder, ask)
    if rev is None and not spot.path.exists():
        return go()

    def work(told: dict[str, Any]) -> None:
        rec = _record(told, stage)
        rows = _alive(spot, rec)
        if rev is None and rows is None:
            return
        if type(rev) is not int or rev != rec["rev"]:
            raise _refused("这张报价的草稿在别处改过，或者这一页是旧的。请核对现在的再确认。没有发送。", theirs=_view(spot, stage, told))
        if rows is None:
            return
        if stale := _view(spot, stage, told)["stale"]:
            raise _refused(f"草稿里有几样要重新确认：{'；'.join(x['words'] for x in stale)}。没有发送。", stale=stale)
        if off := _off(spot, stage, rows, ask):
            raise _refused(f"要确认的和保存的草稿不同：{'、'.join(off)}。请核对现在的报价再确认。没有发送。")
        rec["signed"] = {"rev": rec["rev"], "at": time.time(), "token": ask.get("token") or "",
                         **({"folder": ask["folder"].strip()} if folder is None and isinstance(ask.get("folder"), str) else {})}

    if rev == 0 and not spot.path.exists():
        return go()  # 一格都没有改过，没有草稿可核
    _changing(spot, work)
    try:
        done = go()
    except BaseException:
        _unsign(spot, stage)
        raise
    if folder is None and ask.get("hold") is True:
        _leave_for(spot, ask)
    return done


def _unsign(spot: _Spot, stage: str) -> None:
    """没有办成：撤掉“交给了哪一张”的记号，草稿原样留着，同一版照样再核。撤不掉也不盖过原来的话，_opened 还会再认一道。"""
    from .workbench import Refused

    try:
        _changing(spot, lambda told: _record(told, stage).pop("signed", None))
    except Refused:
        pass


def _leave_for(spot: _Spot, ask: dict[str, Any]) -> None:
    """先收进书房：第一屏填的留给那一本，从书房打开时接着摆。"""
    rec = _record(_load(spot.path), OPENING)
    if rec["fields"] is None or not isinstance(ask.get("folder"), str):
        return
    kept = {"rev": 1, "saved_at": rec["saved_at"], "source": spot.source, **({"encoding": spot.encoding} if spot.encoding else {}), "fields": rec["fields"]}
    _changing(_Spot(_waiting(spot.shelf, ask["folder"].strip()), spot.source), lambda told: told["stages"].update({OPENING: kept}))


USAGE: dict[str, str] = {}
ACTIONS: dict[str, Any] = {}
LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"draft": look_draft}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"save_draft": save_draft, "drop_draft": drop_draft, "note_sheet": note_sheet}
