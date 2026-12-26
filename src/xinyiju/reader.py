"""在程序里读成品：阅读页的几个网址、读到哪里和个人排版、换了版次以后去哪一处。

- 正文只有一份，就是发布过的那一版 web/vNNNN/index.html。这里只把它的原字节和那一版清单里的图片送出去，
  页面在浏览器里解析、重排版面；不另存正文、不另拼网页、不改发布的文件。
- 个人偏好只留在程序这一侧（阅读.json）：排版全局一份，读到哪里按书号记；不进书夹，也不进成品。
- 找位置只认段号的来历：段号不复用（新号取全书用过的最大号加一，退役的段也还记着），
  所以新版里同号的就是同一段；不在了的照 derived_from 追拆并。一处变成几处的，照读到的那几个字认是哪一处；
  认不出来就不替读者跳，交回前后相邻的几处让他自己挑。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable

from . import app_revise, book_app, commission, connections, contents, e_publish, e_state, e_store, edition, r_edit, r_state, search, workbench
from . import d_draft as d
from .d_deliver import read_snapshot
from .models import NOTE_MARKER_RE
from . import plan as plans
from . import pricing
from .registry import WEB_ENTRY_FILE
from .segment_body import SegmentBody

_HERE = Path(__file__).parent
_PAGES = {"/read": ("reader.html", "text/html"), "/read/app.css": ("reader.css", "text/css"),
          "/read/look.css": ("look.css", "text/css"), "/read/app.js": ("reader.js", "text/javascript")}
_VERSION = re.compile(r"v\d{4,}")
_SEGMENT = re.compile(r"U\d{4,}")
_HEAD = 40  # 记位置时带的开头几个字
_NEAR = 24  # 读到的那一处后面几个字，换版以后照它认

Reply = tuple[HTTPStatus, bytes, str]


# --- 网址 ---


def route(desk: Any, path: str, query: dict[str, str]) -> Reply | None:
    """管 /read 和 /read/…；不是这里的交回空。办不了的抛 workbench.Refused。"""
    if path in _PAGES:
        name, kind = _PAGES[path]
        return HTTPStatus.OK, (_HERE / name).read_bytes(), f"{kind}; charset=utf-8"
    if path not in ("/read/text", "/read/file"):
        return None
    folder = _folder(desk, query.get("book"), query.get("id"))
    wanted = WEB_ENTRY_FILE if path == "/read/text" else query.get("f", "")
    with book_app.reading(folder) as store:
        record = _record(store, query.get("v"))
        # 文件名只认那一版清单里有的：拼不出清单以外的路径，也就没有穿越
        if wanted not in record["files"] or (path == "/read/file" and not wanted.endswith(".png")):
            raise _no("这一版里没有这个文件。")
        try:
            data = e_store.read_web_file(store, record, wanted)  # 先读的正文没抄整页原图，从书内原件取
        except OSError as exc:
            raise _no(f"网页 {record['web_version']} 的文件不见了，打不开。") from exc
        except e_store.WebStoreError as exc:
            raise _no(f"网页 {record['web_version']} 的文件和发布时记下的不一样，这里不拿它给你读。") from exc
    return HTTPStatus.OK, data, "image/png" if path == "/read/file" else "text/html; charset=utf-8"


def _no(words: str) -> workbench.Refused:
    return workbench.Refused(words, HTTPStatus.NOT_FOUND)


def _folder(desk: Any, name: Any, book_id: Any) -> Path:
    """书名和书号都要有、要对得上，换了一本书不办。"""
    if not isinstance(name, str) or not isinstance(book_id, str) or not book_id:
        raise workbench.Refused("要说清是哪一本书，请回书架重新打开。")
    return desk.shelf.book(name, book_id)


def _record(store: Any, version: Any) -> dict[str, Any]:
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise _no("没有这一版。")
    try:
        return search.web_record(store, version)
    except ValueError as exc:
        raise _no(f"{exc}。") from exc


# --- 阅读.json ---


_FILE = "阅读.json"
_lock = threading.Lock()
# 排版的每一项和许取的值；头一个是默认
_PREFS: dict[str, tuple[Any, ...]] = {
    "size": (20, 16, 18, 22, 24, 28),             # 字号（像素）
    "line": (1.85, 1.6, 2.2),                     # 行距
    "paper": ("auto", "cream", "white", "night"),  # auto：明暗跟着系统走
    "width": (34, 28, 40),                        # 版心：一行几个汉字
    "view": ("words", "both", "source"),          # 译文、对照、只看原文
    "columns": (True, False),                     # 对照时左右两栏；否则上下
}


def _load() -> tuple[dict[str, Any], str]:
    """读全部记录：{"prefs": 排版, "books": {书号: {"position": …}}}。文件坏了当没有，并交回一句话。"""
    empty = {"prefs": {}, "books": {}}
    try:
        data = json.loads((connections.home() / _FILE).read_text(encoding="utf-8"))
        books = data["books"]
        if not isinstance(books, dict) or not all(isinstance(x, dict) for x in books.values()):
            raise ValueError
    except FileNotFoundError:
        return empty, ""
    except (OSError, ValueError, KeyError, TypeError):
        return empty, f"记着读到哪里和排版的那个文件（{_FILE}）读不出来，这回照没有记过处理，书不受影响。"
    return {"prefs": data.get("prefs"), "books": books}, ""


def _keep(change: Callable[[dict[str, Any]], None]) -> str:
    """改一处记下来。原文件坏了的，改名留着再另写。交回要告诉读者的话。"""
    with _lock:
        data, notice = _load()
        change(data)
        home = connections.home()
        try:
            home.mkdir(parents=True, exist_ok=True)
            if notice:
                os.replace(home / _FILE, home / f"坏的{_FILE}")
            handle, temp = tempfile.mkstemp(prefix=_FILE, dir=home)
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False)
            os.replace(temp, home / _FILE)
        except OSError:
            return "读到哪里和排版这回没有记下来（那个文件写不进），读书不受影响。"
        return notice


def _prefs(given: Any) -> dict[str, Any]:
    """只认表里的值，别的用默认。"""
    given = given if isinstance(given, dict) else {}
    return {k: given[k] if type(given.get(k)) is type(allowed[0]) and given[k] in allowed else allowed[0]
            for k, allowed in _PREFS.items()}


def _position(given: Any) -> dict[str, Any] | None:
    """读到哪里：哪一版、哪一段、段内多高。offset 是读到的那一行头一个字在段里排第几，near 是从它起的几个字，
    dy 是那一行比顶上该在的线低几个像素：换了字号、窗口宽窄，段的高矮变了，照字认才不偏。没有字的（图）只有 ratio。"""
    try:
        v, segment, head, ratio = (given[k] for k in ("v", "segment", "head", "ratio"))
        if not (_VERSION.fullmatch(v) and _SEGMENT.fullmatch(segment) and isinstance(head, str) and type(ratio) in (int, float)):
            return None
        out = {"v": v, "segment": segment, "head": head[:_HEAD], "ratio": min(max(float(ratio), 0.0), 1.0)}
        offset, near, dy = given.get("offset"), given.get("near"), given.get("dy")
        if type(offset) is int and offset >= 0 and isinstance(near, str) and type(dy) in (int, float):
            out.update(offset=offset, near=near[:_NEAR], dy=min(max(dy, -400), 400))
        return out
    except (KeyError, TypeError, AttributeError):
        return None


def last_read(book_id: str) -> dict[str, Any] | None:
    """这本书上次读到哪里，给书架“接着上次”用：版、段、所在的章名、什么时候（秒）。没读过交回空。"""
    mine = _load()[0]["books"].get(book_id, {})
    if (at := _position(mine.get("position"))) is None:
        return None
    return {"v": at["v"], "segment": at["segment"], "chapter": str(mine.get("chapter") or ""), "when": float(mine.get("when") or 0)}


# --- 找位置 ---


def place(segment: str, old: dict[str, Any], new: dict[str, Any], lineage: dict[str, Any],
          holds: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """从一版的某一段到另一版。old、new：{"version", "order": [段号], "stamps": {段号: 它用的原文版和译文版}}。
    holds 答得出“读到的那几个字在不在新版的这一段里”，一段变成几段时靠它认；不给就认不出。

    交回 {"kind", "segment": 去哪一段或空, "said"}，不知道该去哪一处的另有 choices：[{"segment", "side"}]，不替读者挑。
    kind：same 原样、changed 同一段改过、split 拆开、merged 并进别的段、earlier 那一版还是拆并以前的样子、
    removed 没有这一段、missing 找不到。
    """
    def to(kind: str, target: str | None, said: str) -> dict[str, Any]:
        return {"kind": kind, "segment": target, "said": said}

    def among(kind: str, found: list[str], why: str) -> dict[str, Any]:
        """一处对着几处：只有一处有读到的那几个字，才算认出来。"""
        if len(found) == 1:
            return to(kind, found[0], f"{why}，带你到对着的那一处。")
        if holds is not None and len(hits := [s for s in found if holds(s)]) == 1:
            return to(kind, hits[0], f"{why}，照你读到的那几个字，带你到其中那一处。")
        return {**to(kind, None, f"{why}，说不准你读到的是哪一处，没有替你跳。"),
                "choices": [{"segment": s, "side": f"其中第 {n} 处"} for n, s in enumerate(found[:6], start=1)]}

    there = new["version"]
    if segment not in old["stamps"]:
        return to("missing", None, f"{old['version']} 里本来就没有这一段，没法照它找。")
    if segment in new["stamps"]:
        if new["stamps"][segment] == old["stamps"][segment]:
            return to("same", segment, "")
        return to("changed", segment, f"这一段在 {there} 里改过了。")
    later = [s for s in new["order"] if segment in d.ancestors(lineage, s)]
    if later:
        together = any(x != segment and x in old["stamps"] for x in d.ancestors(lineage, later[0]))
        if together and len(later) == 1:
            return to("merged", later[0], f"这一段在 {there} 里和别的段并成了一段。")
        return among("split", later, f"这一段在 {there} 里拆开或者重新分过段")
    family = set(d.ancestors(lineage, segment))
    if first := [s for s in new["order"] if s in family]:
        return among("earlier", first, f"{there} 里这一段还没有拆并成现在的样子")
    # 退回去以后又另分了一次：同一个来源分出来的另一批段
    if first := [s for s in new["order"] if family.intersection(d.ancestors(lineage, s))]:
        return among("split", first, f"这一段在 {there} 里是另一种分法")
    if segment in old["order"]:
        at = old["order"].index(segment)
        near = [(next((s for s in side if s in new["stamps"]), None), words) for side, words in (
            (reversed(old["order"][:at]), "它前面最近的一段"), (old["order"][at + 1:], "它后面最近的一段"))]
        if any(s for s, _ in near):
            return {**to("removed", None, f"{there} 里没有这一段了，没有替你跳。"),
                    "choices": [{"segment": s, "side": words} for s, words in near if s]}
    return to("missing", None, f"{there} 里找不到这一段，也说不出它挪到了哪里。")


def _facts(store: Any, record: dict[str, Any]) -> dict[str, Any]:
    pinned = store.get_artifact_by_version_id(record["snapshot_version_id"]).content["segment_versions"]
    return {"version": record["web_version"], "order": list(search._anchors(store, record)),
            "stamps": {sid: (pinned.get(sid), s["translation_version_id"], s["state"]) for sid, s in record["segments"].items()}}


def find_place(store: Any, version: Any, segment: Any, from_version: Any = None, near: Any = None) -> dict[str, Any]:
    """version 那一版里，对应 from_version 版 segment 段的地方。from_version 不给就取有这一段的最新一版。near 是读到的那几个字。"""
    if not isinstance(segment, str) or not _SEGMENT.fullmatch(segment):
        raise _no("没有这一段。")
    new = _record(store, version)
    if from_version:
        old = _record(store, from_version)
    else:
        had = [r for r in r_state.published(store) if segment in r["segments"]]
        if not had:
            return {"kind": "missing", "segment": None, "said": "这本书出过的各版里都没有这一段。"}
        old = had[-1]
    there = _facts(store, new)

    def holds(sid: str) -> bool:
        source, words, _ = there["stamps"][sid]
        texts = [r.content[k] for r, k in ((store.get_artifact_by_version_id(v), k) for v, k in ((source, "text"), (words, "translation")) if v)]
        return any(near in "".join(NOTE_MARKER_RE.sub("", t).split()) for t in texts)

    near = "".join(near.split())[:_NEAR] if isinstance(near, str) else ""
    return place(segment, _facts(store, old), there, d.adopted(store, "segment"), holds if len(near) >= 4 else None)


# --- 目录 ---


def outline(store: Any, version: Any) -> dict[str, Any]:
    """这一版的目录分几层。整段是题名的，字以页面上那一版的为准；段首兼着题名的、章号章名并成一条的，用这里给的字。

    照新排版出的，用它自己钉下的那一份；从前出的旧版，文件不动，在程序里照同一套办法另排一遍给人看。
    """
    record = _record(store, version)
    saved, snapshot, states = r_state.basis_of(store, record["production_id"]), read_snapshot(store, record["snapshot_version_id"]), record["segments"]
    if saved is not None and e_publish.format_of(saved["basis"]) >= contents.SINCE:
        rows = saved["basis"]["目录"]
    else:
        rows = contents.rows_of(store, snapshot, states, frozenset(saved["aside"] if saved else ()), saved["title"] if saved else commission.book_title(store))
    return {"rows": contents.levels(rows, store, snapshot, states)}


# --- 一段原文印在哪里 ---


# 照录时只记了块在页上的大致位置（上部、中部……），没有坐标。标在页图上的是个大概的范围，说明里也这样写
_BANDS = (("页眉", (.02, .09)), ("页脚", (.92, .99)), ("页底", (.78, .97)), ("页顶", (.04, .2)), ("中下", (.45, .85)), ("中上", (.15, .55)),
          ("上部至中部", (.06, .66)), ("中部至下部", (.34, .94)), ("上", (.06, .4)), ("中", (.3, .7)), ("下", (.6, .94)))


def _band(blocks: list[dict[str, Any]], label: str) -> list[float] | None:
    """这一块在页上大概从哪到哪。同一个位置写着几块的，照抄录次序和字数匀开。"""
    mine = next(b for b in blocks if b["label"] == label)
    if mine["box"]:
        return [mine["box"][1], mine["box"][3]]
    band = next((b for word, b in _BANDS if word in mine["pos"]), None)
    if band is None:
        return None
    same = [b for b in blocks if b["pos"] == mine["pos"] and not b["box"]]
    sizes = [max(len(b["text"]), 20) for b in same]
    at, span = same.index(mine), (band[1] - band[0]) / sum(sizes)
    return [round(band[0] + span * sum(sizes[:at]), 3), round(band[0] + span * sum(sizes[:at + 1]), 3)]


def sources(store: Any, version: Any, segment: Any) -> dict[str, Any]:
    """这一版里一段原文的来处，照原书先后一页一截：印在第几页、大概在页上哪里、是哪几个字。只取这一段的，书多长都一样快。"""
    record = _record(store, version)
    if segment not in record["segments"]:
        raise _no("这一版里没有这一段。")
    pinned = store.get_artifact_by_version_id(record["snapshot_version_id"]).content
    content = store.get_artifact_by_version_id(pinned["segment_versions"][segment]).content
    numbers = {p["page_id"]: p["source_page_no"] for p in store.get_artifact_by_version_id(pinned["manifest_version_id"]).content["pages"]}
    body, parts = SegmentBody.from_content(content), []
    notes = {n: store.get_artifact_by_version_id(pinned["segment_versions"][n]).content["note_no"]
             for n in NOTE_MARKER_RE.findall(content["text"]) if n in pinned["segment_versions"]}
    names = r_edit.labels([content["text"]], notes)
    for start, end, source in body.spans():
        page = source.page_id if source else parts[-1]["page_id"]
        if not parts or parts[-1]["page_id"] != page:
            parts.append({"page_id": page, "text": "", "blocks": []})
        parts[-1]["text"] += content["text"][start:end]
        if source and source.block and source.block not in parts[-1]["blocks"]:
            parts[-1]["blocks"].append(source.block)
    if not parts:  # 没有字的图，和读者删空了的：页还是说得出
        parts = [{"page_id": u.page_id, "text": "", "blocks": [u] if u in body.source_blocks else []} for u in body.units]
    out = []
    for part in parts:
        marks = []
        for ref in part["blocks"]:
            blocks = store.get_artifact_by_version_id(ref.transcribe_version_id).content["blocks"]
            block = next(b for b in blocks if b["label"] == ref.label)
            marks.append({"pos": block["pos"], "band": _band(blocks, ref.label), "box": block["box"]})
        out.append({"page": numbers[part["page_id"]], "text": r_edit.to_reader(part["text"], names), "marks": marks})
    return {"segment": segment, "parts": out}


# --- 工作台 ---

_Act = Callable[[Any, Any, dict[str, Any]], dict[str, Any]]


def _on_a_book(work: Callable[[Any, dict[str, Any]], dict[str, Any]]) -> _Act:
    def checked(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        _folder(desk, ask.get("book"), ask.get("book_id"))
        with book_app.reading(folder) as store:
            return work(store, ask)
    return checked


_NOWHERE = re.compile(r"(127\.0\.0\.1|localhost|\[::1\]|[\w.-]+\.invalid)(:\d+)?")  # 和工作台页面 pretend 的认法一样


def _sham(store: Any) -> bool:
    """这本书的服务到不了外面：样书，或者叫法写着模拟、地址又出不了这台电脑。光是叫法带这两个字的真服务不算。"""
    plan = plans.current(store)
    if plan is None:
        return not pricing.money(store).real
    return all(_NOWHERE.fullmatch(s["host"]) and "模拟" in s["label"] for s in plans.sends_to(plan))


def _state(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
    """打开就要的几样，都是一眼就有的；要翻全书才说得出的放在 reading_make 里，正文出来以后再问。"""
    jobs = desk.jobs.get(ask.get("book"), [])
    data, notice = _load()
    with book_app.reading(_folder(desk, ask.get("book"), ask.get("book_id"))) as store:
        root, web = e_store.web_dir(store), book_app._web_facts(store)
        out = [r for r in r_state.published(store) if (root / r["web_version"] / WEB_ENTRY_FILE).is_file()]
        mine = data["books"].get(store.get_book_meta()["book_id"], {})
        scopes = {r["web_version"]: e_store.scope_of(store, r["production_id"]) for r in out}
        sham = _sham(store)
    return {"sham": sham, "versions": list(scopes), "latest": web["entry"].parent.name if web["entry_exists"] else None, "scopes": scopes,
            "job": jobs[-1].facts() if jobs else None, "position": _position(mine.get("position")), "prefs": _prefs(data["prefs"]), "notice": notice}


def _make(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    """现在这一版阅读版和书对不对得上、好不好，选了的附项还缺哪几样，改书那边攒着什么。正文没定稿的说不出后两样。"""
    try:
        now = edition.current(store)
        lacking, pending = list(now.lacking), app_revise._pending_view(store, {})
    except e_state.NotSettled:
        now, lacking, pending = None, [], None
    return {**e_publish.look(store, now), "lacking": lacking, "pending": pending}


def _find(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    return find_place(store, ask.get("v"), ask.get("segment"), ask.get("from_v"), ask.get("near"))


def _keep_reading(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    record = _record(store, ask.get("v"))
    position = _position(ask)
    if position is None or position["segment"] not in record["segments"]:
        raise workbench.Refused("读到哪里写得不对。")
    chapter = ask.get("chapter")
    mine = {"position": position, "chapter": chapter[:120] if isinstance(chapter, str) else "", "when": round(time.time())}
    book_id = store.get_book_meta()["book_id"]
    return {"notice": _keep(lambda data: data["books"].update({book_id: mine}))}


def _set_reading(store: Any, ask: dict[str, Any]) -> dict[str, Any]:
    prefs = _prefs(ask.get("prefs"))
    return {"prefs": prefs, "notice": _keep(lambda data: data.update(prefs=prefs))}


LOOK: dict[str, _Act] = {
    "reading_state": _state, "reading_make": _on_a_book(_make), "find_place": _on_a_book(_find),
    "reading_outline": _on_a_book(lambda store, ask: outline(store, ask.get("v"))),
    "reading_sources": _on_a_book(lambda store, ask: sources(store, ask.get("v"), ask.get("segment")))}
DO: dict[str, _Act] = {"keep_reading": _on_a_book(_keep_reading), "set_reading": _on_a_book(_set_reading)}
USAGE: dict[str, str] = {}  # 阅读没有命令行动作；book_app.more() 要的这两张表给空的
ACTIONS: dict[str, Callable[..., int]] = {}
