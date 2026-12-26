"""本书检索：在一本书里照普通文字找，说清是哪一类、原书第几页、网页里的哪一处。

- 取材只有 _stock 这一处。给了网页版号，就照那一版钉住的底本、译文取，别的（译名表、注、书情）取做那一版时在用的，不混现稿。
- 怎样算找到，只在 find 里定。
- 每次都从书稿现找，不在盘上建索引，所以书搬家、删掉派生的目录都不影响结果。取好的材料只在本进程里留最近取的那些，照条数封顶
  （算“现在这一版书”要核全书的记录，长书很慢；照条数封顶）；书里的成果、采用、办理记录有一样动过就重取。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any, Iterable

from . import commission as cm
from . import d_draft as d
from . import d_phase, e_state, edition
from .d_deliver import read_snapshot
from .find import Finder, check_words, find_text  # noqa: F401 - 改书页按字找段从这里取 find_text
from .front_desk import corrections, readable
from .segment_body import SegmentBody

KINDS = ("原文", "译文", "题名", "译名表", "原注", "AI 注", "导读", "书情")
MAX_BATCH, AROUND = 100, 40
_ROLE_KIND = {"标题": "题名", "原注": "原注"}  # 别的身份照是哪一面，叫原文或者译文


# --- 取材 ---


@dataclass(frozen=True)
class Item:
    """书里查得到的一样东西：一段的原文或译文、译名表的一条、书情的一句。"""

    kind: str               # KINDS 里的一类
    side: str               # 原文、译文；不分两面的为空
    artifact_kind: str      # 存在哪种成果里
    object_id: str
    part: str               # 一份成果里的哪一条；整份就是一条的为空
    version_id: int | None
    text: str               # 照存的样子，带记号
    pages: tuple[str, ...] = ()   # 页号；没有对应页的为空
    segment_id: str | None = None
    where: str = ""         # 不在段上的，说清出处


@dataclass(frozen=True)
class _Stock:
    items: list[Item]
    segments: dict[str, dict[str, Any]]
    numbers: dict[str, int]    # 页号 → 原书第几页
    settled: bool              # 译文是不是都落定了


def _segment_items(segment: dict[str, Any], translation: Any) -> list[Item]:
    sid, kind, pages = segment["segment_id"], _ROLE_KIND.get(segment["role"]), tuple(segment["pages"])
    out = [Item(kind or "原文", "原文", "segment", sid, "", segment["version_id"], segment["text"], pages, sid)]
    if translation is not None:
        out.append(Item(kind or "译文", "译文", "translation", sid, "", translation.version_id,
                        translation.content["translation"], pages, sid))
    return out


def _names_items(rec: Any) -> list[Item]:
    c = rec.content

    def item(kind: str, side: str, part: str, text: str, where: str) -> Item:
        return Item(kind, side, "name_table", rec.artifact_id, part, rec.version_id, text, where=where)

    out = [item("题名", "译文", "书名", c["book_title"]["text"], "中文书名"), item("译名表", "", "作者", c["author"]["text"], "作者名")]
    for n in c["names"]:
        scope = f"（{n['scope']}）" if n["scope"] else ""
        out.append(item("译名表", "", f"{n['source']}{scope}", f"{n['source']}{scope} → {n['translation']}", "译名表"))
    return out


def _scout_items(rec: Any) -> list[Item]:
    c = rec.content

    def item(part: str, text: str, where: str, pages: Iterable[str] = ()) -> Item:
        return Item("书情", "", "scout", rec.artifact_id, part, rec.version_id, text, tuple(pages), where=f"书情·识书，{where}")

    out = [item("原书名", c["title"], "原书名", [c["title_page"]] if c["title_page"] else ()), item("作者", c["author"], "原书作者")]
    for field, name in (("notes", "分开读时要共同知道的"), ("troubles", "难处")):
        out += [item(f"{field}/{i}", n["text"], f"{name}（列的是依据的页）" if n["pages"] else name, n["pages"])
                for i, n in enumerate(c[field])]
    return out


def _overview_items(rec: Any) -> list[Item]:
    c = rec.content

    def item(part: str, text: str, where: str, pages: Iterable[str] = ()) -> Item:
        return Item("书情", "", "overview", rec.artifact_id, part, rec.version_id, text, tuple(pages), where=f"书情·通书，{where}")

    out = [item(f"parts/{i}", f"{p['name']}（{p['use']}）", "全书组成") for i, p in enumerate(c["parts"])]
    out += [item(f"links/{i}", x["note"], f"相隔很远的关系（段 {x['segment_id']} 和 {x['other_segment_id']}）")
            for i, x in enumerate(c["links"])]
    return out + [item(f"notes/{i}", n["text"], "补充（列的是依据的页）" if n["pages"] else "补充", n["pages"])
                  for i, n in enumerate(c["notes"])]


def _fix_items(store: Any) -> list[Item]:
    """后来的纠正，见 front_desk.corrections。现算的，没有版本号。"""
    return [Item("书情", "", "book_profile", d.BOOK_ID, f["key"], None, f["text"], tuple(f["pages"]), where=f"书情·后来的纠正，{f['kind']}")
            for f in corrections(store)]


def _guide_items(guide_id: str, version_id: int | None, content: Any) -> list[Item]:
    """导读按自然段查。content 是 guide_text 的内容，或者现在这一版书里的那几段。"""
    paragraphs = content.get("paragraphs") if isinstance(content, dict) else content
    lines = [line for text in paragraphs or () for line in text.split("\n") if line.strip()]
    return [Item("导读", "", "guide_text", guide_id, f"第{i}段", version_id, line, where=f"导读第 {i} 段") for i, line in enumerate(lines, 1)]


def _note_item(note_id: str, version_id: int | None, text: str, segment: dict[str, Any]) -> Item:
    return Item("AI 注", "", "ai_note", note_id, "", version_id, text, tuple(segment["pages"]), segment["segment_id"])


_SPLIT = {"name_table": _names_items, "scout": _scout_items, "overview": _overview_items}


def _in_use(content: dict[str, Any]) -> bool:
    """这一条注还在用；复审没留的、读者删了的都还存着，只是不用。"""
    return content.get("state") != "不用"


def _as_of(store: Any, basis: dict[str, Any], kind: str) -> dict[str, Any]:
    """只认制作时存下的版本，不按保存时间猜。"""
    pinned = basis["pointers"].get(kind)
    if pinned is None:
        raise ValueError("缺少网页取材记录，无法检索这一版")
    found = store.get_artifacts_by_version_ids(pinned.values())
    if any(v not in found or found[v].artifact_kind != kind or found[v].artifact_id != k for k, v in pinned.items()):
        raise ValueError("网页取材与所存版本不一致")
    return {k: found[v] for k, v in sorted(pinned.items())}


def web_record(store: Any, version: str) -> dict[str, Any]:
    """发布过的那一版网页的记录；没有这一版就抛 ValueError。"""
    rec = store.get_adopted_artifact(version, artifact_kind="web_version") if isinstance(version, str) else None
    if rec is None or rec.content["state"] != "已发布":
        raise ValueError(f"这本书没有出过网页 {version}")
    return rec.content


def _draft_version(store: Any) -> int | None:
    """该用哪一版底本：封存的；没封存的用交出的；都没有就用最近办完的那一趟（试读）的。"""
    found = e_state.sealed_version(store) or cm.adopted_version(store, "draft_snapshot")
    if found is None and store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest") is not None:
        found = next((p.result_version_id for p in reversed(d_phase.phases(store)) if p.result_version_id is not None), None)
    return found


_kept: dict[tuple, _Stock] = {}
_KEEP_ITEMS = 60_000  # 留着的取材一共几条：小书上百本、长书几十本，约几十兆内存；到处找第二次起不用再一本本重取


def _stamp(store: Any) -> tuple:
    """书库此刻的样子：添过版、换过采用、办理有进展，都会变。"""
    row = store.conn.execute(
        "SELECT (SELECT MAX(version_id) FROM artifact_versions), (SELECT MAX(event_id) FROM order_events), "
        "COUNT(*), TOTAL(version_id), MAX(updated_at) FROM adopted_versions").fetchone()
    return (os.path.normcase(str(store.db_path)), store.get_book_meta()["book_id"], *row)


def _stock(store: Any, version: str | None) -> _Stock:
    """取材。书一点没动过的，用本进程上次取好的那一份。"""
    key = (version, *_stamp(store))
    found = _kept.get(key)
    if found is None:
        found = _collect(store, version)
        for old in list(_kept):
            if old[:3] == key[:3]:  # 同一本同一版的旧样子用不着了
                _kept.pop(old, None)
        _kept[key] = found
        total = sum(len(s.items) for s in list(_kept.values()))
        for old in list(_kept)[:-1]:  # 从最早取的丢起，刚取的这一份总留着
            if total <= _KEEP_ITEMS:
                break
            if (gone := _kept.pop(old, None)) is not None:
                total -= len(gone.items)
    return found


def _collect(store: Any, version: str | None) -> _Stock:
    """译文还没都落定的书，译文取此刻采用的那一版，settled 为假。"""
    notes, guide, settled = [], None, True
    if version is not None:
        record = web_record(store, version)
        saved = store.get_adopted_artifact(record["production_id"], artifact_kind="web_basis")
        if saved is None:
            raise ValueError("缺少网页制作依据，无法检索这一版")
        basis = saved.content
        snapshot = read_snapshot(store, record["snapshot_version_id"])
        chosen = {sid: s["translation_version_id"] for sid, s in record["segments"].items()}
        books = {kind: _as_of(store, basis, kind) for kind in ("name_table", "scout", "overview")}
        notes = [(k, r.version_id, r.content) for k, r in _as_of(store, basis, "ai_note").items() if _in_use(r.content)]
        guide = next(((k, r.version_id, r.content) for k, r in _as_of(store, basis, "guide_text").items()), None)
    else:
        books = {kind: store.list_adopted_artifacts(artifact_kind=kind) for kind in ("name_table", "scout", "overview")}
        draft, chosen = _draft_version(store), None
        snapshot, settled = {"segments": []}, False
        if draft is not None:
            try:
                now = edition.current(store) if e_state.sealed_version(store) is not None else None
            except (e_state.NotSettled, e_state.FactsBroken):
                now = None
            if now is None:
                snapshot = read_snapshot(store, draft)
            else:
                settled, snapshot, chosen = True, now.snapshot, {sid: s.translation_version_id for sid, s in now.states.items()}
                notes = [(n.note_id, n.version_id, {"segment_id": n.segment_id, "text": n.text}) for n in getattr(now, "notes", None) or ()]
                if (got := getattr(now, "guide", None)) is not None:
                    guide = (d.BOOK_ID, got.version_id, got.paragraphs)
    if chosen is None:
        translations = store.list_adopted_artifacts(artifact_kind="translation")
    else:
        found = store.get_artifacts_by_version_ids([v for v in chosen.values() if v is not None])
        translations = {sid: found[v] for sid, v in chosen.items() if v is not None}

    segments = {s["segment_id"]: s for s in snapshot["segments"]}
    on: dict[str, list[Item]] = {}
    for note_id, version_id, content in notes:
        if content.get("text") and content.get("segment_id") in segments:
            on.setdefault(content["segment_id"], []).append(
                _note_item(note_id, version_id, content["text"], segments[content["segment_id"]]))
    items = [x for r in books["name_table"].values() for x in _names_items(r) if x.kind == "题名"]
    for sid, segment in segments.items():
        items += [*_segment_items(segment, translations.get(sid)), *on.get(sid, [])]
    if guide is not None:
        items += _guide_items(*guide)
    items += [x for kind in ("name_table", "scout", "overview") for r in books[kind].values() for x in _SPLIT[kind](r) if x.kind != "题名"]
    items += _fix_items(store) if version is None else []
    manifest = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest")
    numbers = {p["page_id"]: p["source_page_no"] for p in (manifest.content["pages"] if manifest is not None else [])}
    return _Stock([x for x in items if x.text], segments, numbers, settled)


def item_now(store: Any, artifact_kind: str, object_id: str, part: str = "") -> Item | None:
    """某一样东西此刻采用的样子；不在了交回空。只取这一样，不算全书。"""
    if artifact_kind == "segment":
        rec = store.get_adopted_artifact(object_id, artifact_kind="segment")
        if rec is None or rec.content["retired"]:
            return None
        body = SegmentBody.from_content(rec.content)
        segment = {**rec.content, "version_id": rec.version_id, "pages": body.pages(d.page_ids(store))}
        return _segment_items(segment, None)[0]
    if artifact_kind == "book_profile":
        return next((x for x in _fix_items(store) if x.part == part), None)
    rec = store.get_adopted_artifact(object_id, artifact_kind=artifact_kind)
    if rec is None or not _in_use(rec.content):
        return None
    if artifact_kind in ("translation", "ai_note"):
        home = item_now(store, "segment", object_id if artifact_kind == "translation" else rec.content["segment_id"])
        if home is None:
            return None
        kind, side = ("AI 注", "") if artifact_kind == "ai_note" else (home.kind if home.kind != "原文" else "译文", "译文")
        text = rec.content["text" if artifact_kind == "ai_note" else "translation"]
        return replace(home, kind=kind, side=side, artifact_kind=artifact_kind, object_id=object_id, version_id=rec.version_id, text=text)
    items = _guide_items(object_id, rec.version_id, rec.content) if artifact_kind == "guide_text" else _SPLIT[artifact_kind](rec)
    return next((x for x in items if x.part == part), None)


def item_at(store: Any, version: str | None, artifact_kind: str, object_id: str, part: str = "") -> tuple[Item, str, str] | None:
    """指定网页版（不给就是现稿）里的一样东西，连同读者看的文字和在哪里；没有交回空。"""
    stock = _stock(store, version)
    item = next((x for x in stock.items if (x.artifact_kind, x.object_id, x.part) == (artifact_kind, object_id, part)), None)
    return None if item is None else (item, readable(item.text, stock.segments), _place(item, stock.numbers))


# --- 查 ---


def _place(item: Item, numbers: dict[str, int]) -> str:
    nos = [str(numbers[p]) for p in item.pages if p in numbers]
    pages = f"原书第 {'、'.join(nos)} 页" if nos else "无对应页"
    return "；".join(x for x in (item.where, pages) if x)


def _printed_on(store: Any, item: Item, start: int, end: int, numbers: dict[str, int]) -> list[int]:
    """命中的这几个字印在哪几页；只有原文说得清。"""
    if item.artifact_kind != "segment":
        return []
    body = SegmentBody.from_content(store.get_artifact_by_version_id(item.version_id).content)
    return sorted({numbers[p] for p in d.pages_in_range(body, start, end)})


def _latest_web(store: Any) -> dict[str, Any] | None:
    done = [r for r in d.adopted(store, "web_version").values() if r["state"] == "已发布"]
    return max(done, key=lambda r: int(r["web_version"][1:]), default=None)


def _anchors(store: Any, record: dict[str, Any] | None) -> dict[str, str]:
    """段号 → 那一版网页里段外框的 id。和 e_web 同一条规则：照底本里段的次序从 s-1 起编。"""
    if record is None:
        return {}
    pinned = store.get_artifact_by_version_id(record["snapshot_version_id"]).content
    order = store.get_artifact_by_version_id(pinned["segment_order_version_id"]).content["segment_ids"]
    return {sid: f"s-{n}" for n, sid in enumerate(order, start=1)}


def _basis(store: Any, *asked: Any) -> str:
    """书、书稿和问法的指纹。两批之间书稿变过、换了一本书就对不上，不拿旧的位置接着数。"""
    state = store.conn.execute("SELECT (SELECT MAX(version_id) FROM artifact_versions), COUNT(*), TOTAL(version_id) FROM adopted_versions").fetchone()
    return cm.token_of({"书号": store.get_book_meta()["book_id"], "库": [int(x or 0) for x in state], "问": list(asked)})


def search(store: Any, words: str, *, version: str | None = None, kinds: Iterable[str] | None = None,
           limit: int = 20, after: str | None = None) -> dict[str, Any]:
    """在一本书里找 words。只读；写错了抛 ValueError。

    version 给网页版号就只查那一版；不给查现稿，锚点指到最新出的那一版网页。after 是上一批交回的 next。
    """
    words = check_words(words)
    finder = Finder(words)
    wanted = list(KINDS) if kinds is None else [k for k in KINDS if k in set(kinds)]
    if kinds is not None and (not wanted or set(kinds) - set(KINDS)):
        raise ValueError(f"只能查这几类：{'、'.join(KINDS)}")
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError(f"一批最多 {MAX_BATCH} 条")
    basis, start = _basis(store, words, version, wanted), 0
    if after is not None:
        mark, _, number = after.partition("-") if isinstance(after, str) else ("", "", "")
        if mark != basis or not number.isdecimal():
            raise ValueError("书稿或者要找的字变过了，请从头再查一次")
        start = int(number)

    stock = _stock(store, version)
    record = web_record(store, version) if version is not None else _latest_web(store)
    anchors = _anchors(store, record)
    counts = dict.fromkeys(wanted, 0)
    hits: list[dict[str, Any]] = []
    total = 0
    for item in stock.items:
        if item.kind not in counts:
            continue
        for a, b in finder.find(item.text):
            counts[item.kind] += 1
            total += 1
            if start < total <= start + limit:
                hits.append(_hit(store, stock, item, a, b, anchors, record))
    notes = [] if stock.settled else ["译文还没有都定稿，查的是此刻的样子。" if stock.segments else "页还没有读完，现在只查得到书籍信息。"]
    return {"words": words, "version": version, "kinds": wanted, "total": total, "counts": counts, "hits": hits,
            "next": f"{basis}-{start + limit}" if total > start + limit else None, "settled": stock.settled, "notes": notes}


def _hit(store: Any, stock: _Stock, item: Item, a: int, b: int, anchors: dict[str, str], record: dict[str, Any] | None) -> dict[str, Any]:
    before, found, after = (readable(x, stock.segments) for x in (item.text[:a], item.text[a:b], item.text[b:]))
    return {
        "kind": item.kind, "side": item.side, "segment_id": item.segment_id, "version_id": item.version_id,
        "object": {"kind": item.artifact_kind, "id": item.object_id, "part": item.part},
        "before": ("…" if len(before) > AROUND else "") + before[-AROUND:], "hit": found,
        "after": after[:AROUND] + ("…" if len(after) > AROUND else ""),
        "at": [len(before), len(before) + len(found)], "raw": [a, b],
        "pages": [stock.numbers[p] for p in item.pages if p in stock.numbers],
        "printed_on": _printed_on(store, item, a, b, stock.numbers), "place": _place(item, stock.numbers),
        "web_version": record["web_version"] if record is not None and item.segment_id in anchors else None,
        "anchor": anchors.get(item.segment_id),
    }
