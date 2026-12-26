"""定名、译名表和正式报价：读完页以后、开译以前的那一张单子。

- 译名表只有一张（对象号 book），每改一次添一版。读者定的一律照用，以后定名、补定名都不碰它。
- 报价每次现拼。码由底本版本、译名表版本、范围、选择、上限和账算出；改了哪一样都要重新看过再确认，改回同样的字也一样。
- AI 注、导读默认都要，分列费用；不要注照样通读，只交译文疑问。开译以后、出网页以前还能改名，下一个轮界上找旧译法复看。
- 看过试读时点到成书的（贯通），报价照出、照存；签下的条件逐条对过全符合，才替读者接着开译，见 through。改过、停过、超过签的数，都停在报价。
- 有没抄出来的页，读者要么说照做，要么加钱重读；重读先只准那几页和补定一次名，办完出新的报价，再确认才开译。
"""

from __future__ import annotations

import math
import time
from typing import Any

from . import commission as cm
from . import d_draft as d
from . import api_connector, capacity, connections, d_phase, decisions, deepseek, e_names, e_state, e_store, estimate_scope, money_guard, pricing, scenes, tokens, tryout
from . import plan as plans
from .config import DEFAULT_CONFIG, FoundationConfig
from .d_deliver import _PROOFREAD_DONE, NOT_ASKED, open_questions, read_snapshot
from .e_batch import count_sheets, plan_batches, plan_reading, reading_order
from .front_desk import MAX_COST_MICROS, WAIT_QUOTE, _status, book_size, readable, reader_title, refresh_profile, rewrite_profile, scouted, step
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, check_translation_markers
from .registry import WorkUnit
from .resume import BookRunner
from .storage import TERMINAL_ORDER_STATUSES

READER, DESK = "读者", "定名"
KEEP_GAPS, READ_AGAIN = "照做", "重读"
NOTES, GUIDE, KEEP_MISSING = "AI 注", "导读", "缺口照做"  # 报价单上的三样选项


class NamingFailed(RuntimeError):
    """定名没有办成，报不了价。"""


# --- 译名表 ---


def table(store: Any) -> dict[str, Any] | None:
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    return None if rec is None else rec.content


def named(store: Any) -> bool:
    """译名表是不是照现在交出的这版底本定齐的。"""
    now = table(store)
    return now is not None and now["snapshot_version_id"] == cm.adopted_version(store, "draft_snapshot")


def _empty() -> dict[str, Any]:
    nobody = {"text": "", "by": DESK}
    return {"snapshot_version_id": None, "book_title": nobody, "author": nobody, "titles": [], "names": [], "style": ""}


def check_words(text: Any, what: str) -> str:
    if not isinstance(text, str) or not text.strip() or len(text) > 200 or any(ord(c) < 32 for c in text):
        raise ValueError(f"{what}不能空着，不能换行，也不能太长")
    return text.strip()


def renaming_closed(store: Any) -> str:
    """现在为什么不能从这里改名；能改交回空串。"""
    c = cm.current(store)
    if c is None or c["stage"] != cm.TRANSLATING:
        return ""
    if cm.late_choices(store) is None:
        return "已经确认开译了，这本书照当时的报价办，译名不能再从这里改"
    request = e_store.current_web_request(store)
    if request is not None and e_store.web_request_state(store, request)[0] != e_store.REQUEST_VOID:
        return "已经出过网页了，改译名要走改书"
    return ""


def set_names(store: Any, *, title: str | None = None, author: str | None = None,
              names: list[tuple[str, str, str | None]] = (), titles: dict[str, str] | None = None) -> bool:
    """读者定名：写进表，标明读者定的。真有改动才添新版，交回改没改。

    names 每条是（原名，译法，适用范围）。范围不给的，就是改表里那一条，不另添一条让同一个名字有两种译法；
    同名不同人已经分开写了的，要说清改哪一条。

    开译以后改的，这里只换表；译文里用着旧译法的地方，等下一个轮界交复看。指明的题名、扉页上的旧书名当场照写。
    """
    changed = _set_names(store, title, author, names, titles)
    if changed:
        rewrite_profile(store)
    return changed


def _set_names(store: Any, title: str | None, author: str | None, names: list[tuple[str, str, str | None]],
               titles: dict[str, str] | None) -> bool:
    with d.writing(store) as w:
        return _names_into(w, title, author, names, titles)


def name_the_book(w: d.Writer, title: str) -> None:
    """读者在单子上顺手定的中文书名，和这次点头一起存。"""
    _names_into(w, title, None, [], None)


def _names_into(w: d.Writer, title: str | None, author: str | None, names: list[tuple[str, str, str | None]],
                titles: dict[str, str] | None) -> bool:
    store = w.store
    c = cm.current(store)
    if why := renaming_closed(store):
        raise ValueError(why)
    now = table(store) or _empty()
    new = {**now, "names": [dict(n) for n in now["names"]], "titles": [dict(t) for t in now["titles"]]}
    if title is not None:
        was, new["book_title"] = cm.book_title(store), {"text": check_words(title, "书名"), "by": READER}
        for t in new["titles"]:  # 谁定的不改：再改书名还跟着走
            if t["by"] != READER and (text := follow_title(t["text"], was, new["book_title"]["text"])) is not None:
                t["text"] = text
    if author is not None:
        new["author"] = {"text": check_words(author, "作者名"), "by": READER}
    for source, translation, scope in names:
        source, translation = check_words(source, "原名"), check_words(translation, "译名")
        same = [i for i, n in enumerate(new["names"]) if n["source"] == source and scope in (None, n["scope"])]
        if len(same) > 1:
            raise ValueError(f"“{source}”在表里分了几条，要写明改哪一条：{'、'.join(new['names'][i]['scope'] or '没写范围的' for i in same)}")
        if same:
            new["names"][same[0]] = {**new["names"][same[0]], "translation": translation, "by": READER}
        else:
            new["names"].append({"source": source, "translation": translation, "scope": (scope or "").strip(), "by": READER})
    for sid, text in (titles or {}).items():
        row = next((t for t in new["titles"] if t["segment_id"] == sid), None)
        if row is None and (head := _heading_row(store, new, sid)) is not None:
            head.update(translation=check_words(text, "题名"), by=READER)
            continue
        if row is None:
            raise ValueError(f"目录里没有 {sid} 这个题名")
        text = _with_marks(store, d.adopted(store, "segment"), sid, row, check_words(text, "题名"))
        row.update(text=text, by=READER)
    if new == now:
        return False
    if now["snapshot_version_id"] is None:  # 还没定过名，没有用过旧译法的地方
        w.save("name_table", d.BOOK_ID, new, "reader")
        return True
    opened = c is not None and c["stage"] == cm.TRANSLATING
    moved = _rewrite_titles(w, now, new) if opened else []
    e_names.save_table(w, new, by=e_names.BY_READER, said=_already_used(store, now, new) if opened else {}, titles=moved, reason="reader")
    return True


def _heading_row(store: Any, new: dict[str, Any], sid: str) -> dict[str, Any] | None:
    """印在一段开头、后面接着正文的题名，译法记在译名表里那一条；改了它，那一段里用着旧译法的地方照改名的办法复看。"""
    if new["snapshot_version_id"] is None:
        return None
    node = next((n for n in e_state.outline(store, read_snapshot(store)) if n["segment_id"] == sid and not n["whole"]), None)
    return node and next((n for n in new["names"] if (n["source"], n["scope"]) == (node["source_text"], e_state.HEADING)), None)


def follow_title(text: str | None, old: str, new: str) -> str | None:
    """题名整段恰好就是旧书名的（扉页那一条，目录头一条也从它来），跟着换成新书名，注号照留。不是的交回空。"""
    if not text or not old or old == new or old not in text:
        return None
    plain = GAP_MARKER_RE.sub("", NOTE_MARKER_RE.sub("", text)).strip()
    return text.replace(old, new, 1) if plain == old else None


def own_titles(store: Any, old: str) -> list[str]:
    """还写着旧书名的扉页题名：读者单独定过，改书名不替他换。"""
    return [t["segment_id"] for t in (table(store) or _empty())["titles"]
            if t["by"] == READER and follow_title(t["text"], old, cm.book_title(store)) is not None]


def _rewrite_titles(w: d.Writer, now: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """读者指明的题名照写：译文换一版，交回前后两版。"""
    out = []
    for old, t in zip(now["titles"], new["titles"]):
        if old["text"] != t["text"]:
            before = w.store.get_adopted_artifact(t["segment_id"], artifact_kind="translation").version_id
            _save_titles(w, [t])
            after = w.store.get_adopted_artifact(t["segment_id"], artifact_kind="translation").version_id
            out.append({"segment_id": t["segment_id"], "before_version_id": before, "after_version_id": after})
    return out


def _already_used(store: Any, now: dict[str, Any], new: dict[str, Any]) -> dict[tuple[str, str], list[str]]:
    """读者新添的名字，译者先前照着同一个原名译过、报来过的，那些译法也算旧译法。"""
    known = {(n["source"], n["scope"]) for n in now["names"]}
    added = {n["source"]: (n["source"], n["scope"]) for n in new["names"] if (n["source"], n["scope"]) not in known}
    out: dict[tuple[str, str], list[str]] = {}
    for rec in store.list_adopted_artifacts(artifact_kind="translation").values() if added else ():
        for n in rec.content["new_names"]:
            if n["source"] in added:
                out.setdefault(added[n["source"]], []).append(n["translation"])
    return out


def _with_marks(store: Any, segments: dict[str, Any], sid: str, row: dict[str, Any], text: str) -> str:
    """读者写的是人看的样子（〔注 1〕），存的要带内部记号。读者没写注号的，照旧接在末尾，注不会丢。"""
    source = store.get_artifact_by_version_id(row["source_version_id"]).content["text"]
    marks = [m.group(0) for m in NOTE_MARKER_RE.finditer(source)] + [m.group(0) for m in GAP_MARKER_RE.finditer(source)]
    for old in {m.group(0) for p in (NOTE_MARKER_RE, GAP_MARKER_RE) for m in p.finditer(text)} - set(marks):
        text = text.replace(old, "")  # 换号以前的旧记号
    for mark in marks:
        if mark not in text:
            shown = readable(mark, segments)
            text = text.replace(shown, mark, 1) if shown in text else text + mark
    checked = check_translation_markers(source, text)
    if not checked.ok:
        raise ValueError(f"题名 {sid} 里的注号和原书对不上：{'；'.join(checked.errors)}")
    return text


# --- 定名、补定名 ---


def name_book(store: Any, dispatcher: Any) -> bool:
    """定名办到头交回真。重读以后只给新添的、变过的题名，已经定下的照旧。没办成抛 NamingFailed，下次再敲继续另开一张。"""
    snapshot = read_snapshot(store)
    now = table(store) or _empty()
    nodes = {n["segment_id"]: n for n in e_state.outline(store, snapshot)}
    titles = [s if nodes[s["segment_id"]]["whole"] else {**s, "text": nodes[s["segment_id"]]["source_text"], "heading": True}
              for s in snapshot["segments"] if s["segment_id"] in nodes]
    levels = [{"segment_id": sid, "parent": n["parent"]} for sid, n in nodes.items() if n["parent"]]
    segments = d.adopted(store, "segment")
    due = [s for s in titles if _kept_title(store, segments, now, s) is None]
    tried = [r[0] for r in store.conn.execute("SELECT order_id FROM work_orders WHERE process_name = 'naming' ORDER BY created_at, order_id")]
    order_id = next((o for o in tried if _status(store, o) not in TERMINAL_ORDER_STATUSES), None)
    if order_id is None and tried and _status(store, tried[-1]) == "completed" \
            and _basis_snapshot(store.get_adopted_artifact(d.BOOK_ID, artifact_kind="naming")) == snapshot["snapshot_version_id"]:
        order_id = tried[-1]  # 照这一版底本定的名已经收下，只是断在写进表以前；接着写，不再问一次
    if order_id is None:
        order_id = f"nm{len(tried) + 1}_book"
        info = scouted(store) or {"title": "", "author": ""}
        names = {by: [{k: n[k] for k in ("source", "translation", "scope")} for n in now["names"] if (n["by"] == READER) == by]
                 for by in (True, False)}
        dispatcher.create_work_order(
            order_id=order_id, round_no=d_phase.R_NAMING, process_name="naming", units=[WorkUnit(d.BOOK_ID)],
            max_cost_micros=MAX_COST_MICROS, step_materials={"step1": {
                "titles": [{"segment_id": s["segment_id"], "text": s["text"]} for s in due], **({"title_levels": levels} if levels else {}),
                "book_info": {"title": info["title"], "author": info["author"]}, "book_notes": store.read_book_profile(),
                "reader_title": reader_title(store), "fixed_names": names[True], "known_names": names[False],
                "draft_segments": [{k: s[k] for k in ("segment_id", "role", "text", "note_no", "belongs_to", "pages")}
                                   for s in snapshot["segments"]]}})
    BookRunner(dispatcher).run_until_idle()
    status = _status(store, order_id)
    if status not in TERMINAL_ORDER_STATUSES:
        return False
    if status != "completed":
        raise NamingFailed("定名没有办成：题名没有交齐，或者回件的样子不对。没有报价，也没有开译")
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="naming")
    _settle(store, snapshot, rec, titles)
    return True


_ancestors = d.ancestors


def _basis_snapshot(rec: Any) -> int | None:
    """定名的成果是照哪一版底本定的。"""
    return None if rec is None else next((x["version_id"] for x in rec.basis_versions["adopted_artifacts"]
                                          if (x["artifact_kind"], x["artifact_id"]) == ("draft_snapshot", d.BOOK_ID)), None)


def _kept_title(store: Any, segments: dict[str, Any], now: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any] | None:
    """这个题名已经定下的那一条；要重新定的交回空。读者定的，题名换了版、并过段也跟着走，注号照现在的换。"""
    if "heading" in segment:  # 段首兼着的题名记在译名表的名字里，不占这一段的译文
        mine = [n for n in now["names"] if n["source"] == segment["text"] and (n["scope"] == e_state.HEADING or (n["scope"], n["by"]) == ("", READER))]
        return {**mine[-1], "scope": e_state.HEADING} if mine else None
    rows = {t["segment_id"]: t for t in now["titles"]}
    sid = segment["segment_id"]
    mine = rows.get(sid)
    if mine is not None and mine["source_version_id"] == segment["version_id"]:
        return mine
    fixed = next((rows[x] for x in d.ancestors(segments, sid) if x in rows and rows[x]["by"] == READER), None)
    if fixed is None:
        return None
    row = {"segment_id": sid, "source_version_id": segment["version_id"], "by": READER}
    return {**row, "text": _with_marks(store, segments, sid, row, fixed["text"])}


def _settle(store: Any, snapshot: dict[str, Any], rec: Any, titles: list[dict[str, Any]]) -> None:
    """把定名的结果并进译名表。读者定的不动；先前定下的也不动。"""
    got = rec.content
    with d.writing(store) as w:
        now = table(store) or _empty()
        fresh = {t["segment_id"]: t["translation"] for t in got["titles"]}
        segments = d.adopted(store, "segment")
        rows = [_kept_title(store, segments, now, s) or {"segment_id": s["segment_id"], "source_version_id": s["version_id"],
                                               "text": fresh[s["segment_id"]], "by": DESK} for s in titles if "heading" not in s]
        heads = {s["text"]: _kept_title(store, segments, now, s) or {
            "source": s["text"], "translation": fresh[s["segment_id"]], "scope": e_state.HEADING, "by": DESK} for s in reversed(titles) if "heading" in s}
        # 题名的字对校时改过的，照旧字定的那一条不留；读者定的都留着
        known = [n for n in now["names"] if n["scope"] != e_state.HEADING or (n["by"] == READER and n["source"] not in heads)]
        taken = {(n["source"], n["scope"]) for n in known} | {(n["source"], "") for n in known if n["by"] == READER} | {(x, "") for x in heads}
        names = [*known, *reversed(heads.values()), *({**n, "by": DESK} for n in got["names"]
                                  if (n["source"], n["scope"]) not in taken and (n["source"], "") not in taken)]

        def one(field: str) -> dict[str, str]:
            old = now[field]
            return old if old["by"] == READER or old["text"] else {"text": got[field].strip(), "by": DESK}

        w.save("name_table", d.BOOK_ID, {
            "snapshot_version_id": snapshot["snapshot_version_id"], "book_title": one("book_title"), "author": one("author"),
            "titles": rows, "names": names, "style": now["style"] or got["style"]}, "naming")


# --- 各部分译不译 ---


def parts(store: Any, snapshot: dict[str, Any], choices: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    """通书认定的各部分，和译不译。出版事务默认不译，读者可以逐部分改。重读补进来的段，跟着它前面那一段走。"""
    order = [s["segment_id"] for s in snapshot["segments"]]
    numbers = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    pages = {s["segment_id"]: [numbers[p] for p in s["pages"]] for s in snapshot["segments"]}
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
    said = rec.content["parts"] if rec is not None else [{"first": "", "last": "", "use": "阅读内容", "name": "全书"}]
    starts: dict[str, int] = {}  # 段 → 从它起是第几部分；通书以后拆开、并过的，认最先由那一段来的
    segments = d.adopted(store, "segment")
    family = {sid: set(d.ancestors(segments, sid)) for sid in order}
    for i, part in enumerate(said):
        if (sid := next((s for s in order if part["first"] in family[s]), None)) is not None:
            starts[sid] = i
    out: list[dict[str, Any]] = []
    at = 0
    for sid in order:
        at = starts.get(sid, at)
        if not out or out[-1]["at"] != at:
            out.append({"at": at, "name": said[at]["name"], "use": said[at]["use"], "first": sid, "segment_ids": [], "pages": []})
        out[-1]["segment_ids"].append(sid)
        out[-1]["pages"] = sorted({*out[-1]["pages"], *pages[sid]})
    wrong = sorted(set(choices or {}) - {p["first"] for p in out})
    if wrong:
        raise ValueError(f"没有从 {'、'.join(wrong)} 起头的部分")
    for p in out:
        p.pop("at")
        p["translate"] = (choices or {}).get(p["first"], p["use"] == "阅读内容")
    return out


def left_by_default(store: Any) -> frozenset[str]:
    """不译的段里，哪些不是读者挑的：通书认作出版事务这类、程序默认留原文的部分。照点头那一张报价的留底认。"""
    c = cm.current(store)
    kept = next((r["sheet"] for r in reversed(records(store)) if c is not None and r["token"] == c["token"]), None)
    return frozenset(sid for p in (kept or {"parts": ()})["parts"] if not p["translate"] and p["use"] != "阅读内容" for sid in p["segment_ids"])


def _left_out(snapshot: dict[str, Any], split: list[dict[str, Any]], titles: set[str]) -> list[str]:
    """不译的段：选了不译的部分里，除了整段就是题名的都不译。"""
    skipped = {sid for p in split if not p["translate"] for sid in p["segment_ids"]}
    return [s["segment_id"] for s in snapshot["segments"] if s["segment_id"] in skipped - titles and s["text"].strip()]


def _save_titles(w: d.Writer, titles: list[dict[str, Any]]) -> None:
    """题名的译文存在题名自己名下，格式和翻译交来的一样；网页和目录都从那里取，不再译第二遍。"""
    for t in titles:
        sid, content = t["segment_id"], {"segment_id": t["segment_id"], "translation": t["text"], "new_names": []}
        had = w.store.get_adopted_artifact(sid, artifact_kind="translation")
        if had is None or had.content != content:
            version = w.store.append_artifact_version_in_tx(w.conn, artifact_id=sid, artifact_kind="translation", content=content)
            w.store.set_adopted_version_in_tx(w.conn, artifact_kind="translation", artifact_id=sid, version_id=version, reason="naming")


# --- 正式报价 ---


def _renamed_titles(store: Any, names: dict[str, Any]) -> bool:
    """报价时改了译名，定名译好的题名里还用不用着旧译法；用着的开译以后要交一次复看。"""
    olds = e_names.old_words(cm.name_changes(store), names)
    return any(e_names.places(t["segment_id"], 0, t["text"], olds) for t in names["titles"] if t["by"] != READER)


def _counts(store: Any, snapshot: dict[str, Any], names: dict[str, Any], split: list[dict[str, Any]], left_out: list[str],
            config: FoundationConfig) -> tuple[dict[str, int], int]:
    """译稿定下来以前各要办几件，和要译的有几章。分批、合送、分章和真办时是同一套；译文多长、有多少疑问现在不知道，照件数估。"""
    aside = {sid for p in split if not p["translate"] for sid in p["segment_ids"]}
    sheets = count_sheets(snapshot, config, **_batching(store, snapshot, names, split, left_out))
    n = sheets["翻译"]
    starts, chapters = set(e_state.chapter_starts(store, snapshot)), [[]]
    sizes = {s["segment_id"]: len(s["text"]) // 2 for s in snapshot["segments"]}  # 待试验：中文大约是西文字母数的一半以下
    for sid in reading_order(snapshot):
        if sid in starts:
            chapters.append([])
        if sid not in aside and sizes[sid]:
            chapters[-1].append(sid)
    chapters = [c for c in chapters if c]
    return {"翻译": n, "归并译名": 2, "改名复看": math.ceil(n / 4) + _renamed_titles(store, names),
            "译文校对": sheets["译文校对"], "译文复看": sheets["译文复看"], "整段重译": math.ceil(n / 4), "重译补查和复看": 2 * math.ceil(n / 4),
            "通读": len(plan_reading(chapters, sizes, config.read_through_chars)), "通读复看": n,
            "通读后重译、补查和复看": 3 * math.ceil(n / 8)}, len(chapters)


def _batching(store: Any, snapshot: dict[str, Any], names: dict[str, Any], split: list[dict[str, Any]], left_out: list[str]) -> dict[str, Any]:
    """开译以后怎样分批，照现在单子上选的；和 e_state.batch_rules 是同一套规矩，只是还没点头。"""
    aside = {sid for p in split if not p["translate"] for sid in p["segment_ids"]}
    return {"leave_out": [*left_out, *(t["segment_id"] for t in names["titles"])], "breaks": e_state.batch_breaks(store, snapshot, aside),
            "ride": e_state.chapters_known(store)}


def _optional(notes: bool, guide: bool, chapters: int) -> dict[str, int]:
    """AI 注、导读各要办几件。两样都没有就没有稿子可复审。"""
    return {"注释统筹": int(notes), "写注": chapters * notes, "写导读": int(guide),
            "注释导读复审": math.ceil(chapters / 4) if notes else int(guide)}


def make_quote(store: Any, *, cap_micros: int | None = None, choices: dict[str, bool] | None = None, gaps: str | None = None,
               notes: bool = True, guide: bool = True, keep_missing: bool = False, plan: dict[str, Any] | None = None,
               config: FoundationConfig = DEFAULT_CONFIG, money: Any = None) -> dict[str, Any]:
    """照现在的事实拼一张正式报价。不给的都有默认：各部分照通书认定，缺页不替读者定，注和导读都要，交付前有缺口再问。"""
    c, snapshot, names = cm.current(store), read_snapshot(store), table(store)
    numbers = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    pending = [p for p in snapshot["pending_pages"]]
    if gaps not in (None, KEEP_GAPS, READ_AGAIN):
        raise ValueError(f"没抄出来的页只能选“{KEEP_GAPS}”或者“{READ_AGAIN}”")
    if gaps is not None and not pending:
        gaps = None
    split = parts(store, snapshot, choices)
    nodes, settled = e_state.outline(store, snapshot), {t["segment_id"]: t for t in names["titles"]}
    heads = {n["source"]: {"text": n["translation"], "by": n["by"]} for n in names["names"] if n["scope"] == e_state.HEADING}
    left_out = _left_out(snapshot, split, {n["segment_id"] for n in nodes if n["whole"]})
    spent = cm.committed_micros(store)
    plan = plans.make(plan, store) if pricing.by_token(store) else None  # 开译以前还可以换服务、换型号，和报价一起确认
    said = [s["text"] for s in snapshot["segments"]] if plan else []
    size = {"whole": sum(map(deepseek.fit_tokens, said)), "whole_chars": sum(map(len, said))} if plan else {}  # 页读完了，照实有的字估
    saved: list[int] = []
    fixed, chapters = _counts(store, snapshot, names, split, left_out, config)
    if gaps == READ_AGAIN:
        order = d.page_ids(store)
        near = d_phase.neighbours(order, pending)
        est = pricing.estimate(store, {"重抄": len(pending), "对校": 2 * (len(pending) + len(near)), "复看": len(pending), "补定名": 1}, plan=plan)
        est = tokens.flat(est) if plan else est
    elif plan:
        saved = _reused(store, plan, snapshot, names, split, left_out)
        est = _making(store, plan, snapshot, names, fixed, chapters, notes, guide, size, saved)
    else:
        est = pricing.estimate(store, {**fixed, **_optional(notes, guide, chapters)}, plan=plan, **size)

    def costs(which: str) -> dict[str, int]:
        """这一项单要多少：别的照现在选的，有它和没有它差几件的钱。"""
        if plan:
            asked = {"notes": notes, "guide": guide}
            return {k: n for k, n in cm.margin(*(_making(store, plan, snapshot, names, fixed, chapters, **on, size=size, saved=saved)
                                                 for on in (asked, {**asked, which: not asked[which]})), asked[which]).items() if k != "on"}
        have, without = (_optional(**{"notes": notes, "guide": guide, which: on}, chapters=chapters) for on in (True, False))
        extra = pricing.estimate(store, {k: have[k] - without[k] for k in have}, plan=plan, **size)
        return {"预计": extra["预计"], "最高": extra["最高"]}

    guard = money_guard.propose(store, plan, money, largest={"total": est["单件最大"]} if plan else None, est=est if plan else None)
    basis = {
        "单子": "正式报价", **decisions.identity(store),
        "委托": cm.adopted_version(store, "commission"), **cm.translation_basis(store),
        "通书": cm.adopted_version(store, "overview"), "范围": c["pages"], "型号": plan["default"] if plan else c["model"], "译哪些": {p["first"]: p["translate"] for p in split},
        NOTES: notes, GUIDE: guide, KEEP_MISSING: keep_missing,
        "不译的段": left_out, "缺页": pending, "缺页怎么办": gaps, "已花": spent, "预计": est, "上限": cap_micros or pricing.default_cap(store, spent, est),
        "计价": pricing.price_of(store), **({cm.SERVICE: plan, "价": pricing.rates_of(plan)} if plan else {}), **cm.stops(store), **guard["basis"],
    }
    by_id = {s["segment_id"]: s for s in snapshot["segments"]}
    aside = {sid for p in split if not p["translate"] for sid in p["segment_ids"]}
    progress = snapshot["page_progress"]
    unread = [p for p in numbers if progress[p]["page_content_kind"] == NOT_ASKED]
    unproofread = [numbers[p] for p in numbers if p not in unread and
                   (p in pending or progress[p]["proofread_state"] not in _PROOFREAD_DONE)]
    between = {f"{p}_{q}": [numbers[p], numbers[q]] for p, q in zip(numbers, list(numbers)[1:])}
    return {
        "token": cm.token_of(basis), "basis": basis, "money": guard["view"], "why_not": guard["why"], "gaps": gaps, "pages": c["pages"], "model": basis["型号"], "plan": plan,
        **({"suggest_cap": tokens.suggest_cap(spent, est, est["单件最大"]), "rates": basis["价"], "reused": saved} if plan else {}),
        **({"scope": estimate_scope.scope(store, estimate_scope.REREADING if gaps == READ_AGAIN else estimate_scope.MAKING, est, pages=c["pages"],
                                          options={NOTES: notes, GUIDE: guide}, spent=spent, reused=saved)} if plan else {}),
        "numbers": [numbers[p] for p in c["pages"]],
        "spent": spent, "estimate": est, "cap_micros": basis["上限"], "price": basis["计价"],
        "book_title": names["book_title"], "author": names["author"], "style": names["style"],
        "toc": [{"segment_id": sid, "source": readable(by_id[sid]["text"], by_id) if n["whole"] else n["source_text"],
                 "text": readable(t["text"], by_id), "by": t["by"], "aside": sid in aside, "page": numbers[by_id[sid]["pages"][0]],
                 **{k: n[k] for k in ("parent", "level", "whole")}}
                for n in nodes for sid in [n["segment_id"]] for t in [settled.get(sid) if n["whole"] else heads.get(n["source_text"])] if t],
        "names": names["names"], "parts": split, "pending": [numbers[p] for p in pending],
        "not_asked": [numbers[p] for p in unread],
        "options": {NOTES: {"on": notes, **costs("notes")}, GUIDE: {"on": guide, **costs("guide")}, KEEP_MISSING: {"on": keep_missing}},
        "unproofread": unproofread,
        "unchecked_boundaries": [between[b] for b in snapshot["unchecked_boundaries"]],
        "open_questions": [{"pages": [numbers[p] for p in q["pages"]], "what": q["what"], "why": q["why"]} for q in open_questions(snapshot)],
    }


def _making(store: Any, plan: dict[str, Any], snapshot: dict[str, Any], names: dict[str, Any], fixed: dict[str, int], chapters: int,
            notes: bool, guide: bool, size: dict[str, int], saved: list[int]) -> dict[str, Any]:
    """开译以后到成书要多少。批、章、通读份数照真底本分的，字照实有的，译名表照真的那一张量；试译能整件沿用的，据实扣掉。"""
    done = [p for p in snapshot["pages"] if snapshot["page_progress"][p["page_id"]]["page_content_kind"] != NOT_ASKED]
    naming = cm.naming_of(names)
    table_size = deepseek.fit_tokens(deepseek._dumps({**naming, "glossary": deepseek.names_on_wire("translate", naming["glossary"])}))  # 照真发出去的写法量
    book = book_size(store, plan, max(1, len(done)), 0, names=len(names["names"]), names_size=(round(table_size * 0.83), table_size))
    book = scenes.replace(book, density=size["whole"] / scenes.PAGE_DENSITY[0] / book.pages)
    est = scenes.estimate(plan, book, lambda s: {**scenes.making_counts(book, s, notes, guide, batches=fixed["翻译"], pairs=fixed["译文复看"], chapters=chapters, readings=fixed["通读"])},
                          notes=notes, guide=guide, whole=(size["whole"], size["whole_chars"]), largest_bound=api_connector.largest_bound)
    if saved:
        row, before = next(r for r in est["分项"] if r["工序"] == "translate"), (est["低"], est["高"])
        for k, n in zip(("输入", "输出"), saved):
            for side in ("低", "高", "预计"):
                row[side + k] = max(0, row[side + k] - n)
        for side in ("低", "高", "预计"):
            est[side] = sum(r[side + "输入"] + r[side + "输出"] for r in est["分项"])
        est["分列"]["试译沿用"] = [est["低"] - before[0], est["高"] - before[1]]
        est["words"] = [*est["words"], f"试译过的那几段和开译时要送的一样，不再重译，少算 {tokens.short(sum(saved))}；照样要校对和通读"]
    elif tryout.agreed(store) is not None:
        est["words"] = [*est["words"], "试译过的那几段，定名以后要送的和那时不一样，照重译算在里面"]
    return est


def _reused(store: Any, plan: dict[str, Any], snapshot: dict[str, Any], names: dict[str, Any], split: list[dict[str, Any]],
            left_out: list[str]) -> list[int]:
    """照现在这张译名表，开译要送的那一批和试译的逐项全等，交回那一次实收的输入、输出；不等交回空。真开译时还要再核一遍。"""
    if (asked := tryout.agreed(store)) is None:
        return []
    segments, ref = {s["segment_id"]: s for s in snapshot["segments"]}, plans.model_for(plan, "translate")
    for b in plan_batches(snapshot, DEFAULT_CONFIG, **_batching(store, snapshot, names, split, left_out)):
        if [u["unit_id"] for u in asked.detail["units"]] == list(b.segment_ids):
            units, materials = tryout.sheet(segments, b.segment_ids, b.prev_context_ids, b.next_context_ids, cm.naming_of(names), b.riders)
            return tryout.reused_tokens(store) if tryout.same_as(store, units, materials, ref, plan["services"][ref]) else []
    return []


# --- 确认 ---


def accept_quote(store: Any, token: str, **asked: Any) -> bool:
    """照码确认。照做的，准许开译；选了重读的，只准那几页和补定名。早已确认过这一张的交回假。"""
    with d.writing(store) as w:
        c = cm.current(store)
        if c is not None and c["stage"] in (cm.REREADING, cm.TRANSLATING) and c["token"] == token:
            return False
        if step(store) != WAIT_QUOTE:
            raise cm.StaleConfirmation("现在没有等着确认的正式报价")
        offer = make_quote(store, **asked)
        if offer["token"] != token:
            raise cm.StaleConfirmation("给的码对不上现在这张报价：译名、范围、选择、上限或者账变过。请看过新的一张再确认")
        if offer["pending"] and offer["gaps"] is None:
            raise ValueError(f"原书第 {'、'.join(map(str, offer['pending']))} 页没有抄出来，要先选“{KEEP_GAPS}”还是“{READ_AGAIN}”")
        _grant(w, offer, "读者照报价点头", [], money=asked.get("money"))
        return True


def _grant(w: d.Writer, offer: dict[str, Any], by: str, why: list[str], lacks: list[str] = (), money: Any = None) -> None:
    store, token = w.store, offer["token"]
    again, service = offer["gaps"] == READ_AGAIN, {cm.SERVICE: offer["plan"]} if offer["plan"] else {}
    said, _ = decisions.record(w.conn, decisions.SIGN, "正式报价", token, {
        "凭": by, "停点": cm.TO_NAMES if again else cm.TO_BOOK, "上限": offer["cap_micros"], "选项": {k: offer["basis"][k] for k in (NOTES, GUIDE, KEEP_MISSING)}})
    cm.grant(w, {
        "stage": cm.REREADING if again else cm.TRANSLATING, "token": token, "pages": offer["pages"], "model": offer["model"],
        "cap_micros": offer["cap_micros"], "basis": offer["basis"],
        "choices": {**service, cm.STOP_AT: cm.TO_NAMES} if again else {
            **service, cm.STOP_AT: cm.TO_BOOK, "缺页照做": offer["gaps"] == KEEP_GAPS, "不译的段": offer["basis"]["不译的段"],
            **{k: offer["basis"][k] for k in (NOTES, GUIDE, KEEP_MISSING)},
            "收在书末": [sid for p in offer["parts"] if not p["translate"] for sid in p["segment_ids"]]}}, money_guard.take(store, offer["plan"], money, token))
    decisions.use(w.conn, said, f"委托 {cm.adopted_version(store, 'commission')}")
    _keep_record(w, offer, by, why, lacks)
    if not again:
        _save_titles(w, table(store)["titles"])
    else:
        d_phase.open_phase(w, d_phase.REREAD, [f"p{n}" for n in offer["pending"]])


# --- 贯通：照先前签下的接着办 ---


def signed_through(store: Any) -> dict[str, Any] | None:
    c = cm.current(store)
    return None if c is None or c["stage"] != cm.READING else c["choices"].get(cm.THROUGH)


def through_asked(store: Any, signed: dict[str, Any]) -> dict[str, Any]:
    """签下的选项，换成拼报价要的那几样。"""
    chosen = signed["选项"]
    all_parts = {p["first"]: True for p in parts(store, read_snapshot(store))} if chosen["出版事务照译"] else None
    return {"notes": chosen[NOTES], "guide": chosen[GUIDE], "keep_missing": chosen[KEEP_MISSING], "choices": all_parts}


def through(store: Any) -> dict[str, Any]:
    """报价出来以后，符不符合看试读时签下的条件。每条不符写一句人话；全符合才许替读者接着开译。只看，不写。"""
    signed = signed_through(store)
    if signed is None:
        return {"ok": False, "why": [], "lacks": [], "offer": make_quote(store), "asked": {}}
    asked = through_asked(store, signed)
    offer = make_quote(store, **asked)
    now, bound, cap = offer["spent"] + offer["estimate"]["高"], signed["预计累计界"], offer["cap_micros"]
    why = []
    if decisions.identity(store) != signed["身份"] or cm.adopted_version(store, "book_place") != signed["地方"]:
        why.append("书换过地方，或者是另一份副本，那时签的不能带过来")
    if cm.halts(store) != signed["停过"]:
        why.append("签了以后停过或者暂停过")
    if cm.current(store)["pages"] != signed["范围"]:
        why.append("准许办的页和签的时候不一样")
    if not _same_served(offer["plan"], signed[cm.SERVICE]):
        why.append("办书的服务、型号或者派单和签的时候不一样")
    if offer["rates"] != signed["价"]:
        why.append("填的价改过，要重新看一遍合不合算")
    if _renamed_since(store, signed["译名表"]):
        why.append("签了以后你改过名字，这张报价要你再看一遍")
    if now > bound:
        why.append(f"照读完的书重算，累计约要用到 {now:,}，超过签的时候说的 {bound:,}")
    if now > cap:
        why.append(f"上限 {cap:,} 不够，累计约要用到 {now:,}")
    why += _money_short(offer["money"])
    if offer["pending"]:
        why.append(f"原书第 {'、'.join(map(str, offer['pending']))} 页没有抄出来")
    if offer["unproofread"] or offer["unchecked_boundaries"]:
        why.append("有没对校的地方：" + "、".join([*(f"第 {n} 页" for n in offer["unproofread"]), *(f"第 {a} 页与第 {b} 页之间" for a, b in offer["unchecked_boundaries"])]))
    if unseen := [q for q in offer["open_questions"] if any(x in q["why"] for x in ("没有办成", "没有再复看", "没能"))]:
        why.append(f"有 {len(unseen)} 处疑问还没有核完：" + "；".join(f"第 {'、'.join(map(str, q['pages']))} 页，{q['what']}" for q in unseen[:3]))
    why += lock_conflicts(store)
    room = capacity.forecast(store, offer["plan"])
    why += [f"有一件装不下：{x['words']}" for x in room["blocked"] if x["stops"]]
    why += room["short_of_money"]
    # 只欠附项的不挡正文：照走，把哪一项办不了写明
    lacks = [f"{x['only']}办不了，正文照出：{x['words']}" for x in room["blocked"] if not x["stops"]]
    return {"ok": not why, "why": why, "lacks": lacks, "offer": offer, "asked": asked, "bound": bound, "now": now}


def _same_served(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """两份派单交给的是不是同一批服务；叫法、说明从哪里来的那句话改了，或者只是旧版说明换了新格式，不算换了服务。"""
    a, b = one["services"], other["services"]
    return ({k: v for k, v in one.items() if k != "services"} == {k: v for k, v in other.items() if k != "services"}
            and a.keys() == b.keys() and all(connections.same_service(a[r], b[r]) for r in a))


def _money_short(guard: dict[str, Any]) -> list[str]:
    """开着金额保护的，替读者接着开译以前：保护不用重签，累计也不会超过它。"""
    if guard["resign"]:
        return ["金额保护要你重新看一遍再签"]
    if guard["on"] and guard["expected_total"] and money_guard.nano_of(guard["will_be"]) < money_guard.nano_of(guard["expected_total"][1]):
        return [f"金额保护 {guard['will_be']} {guard['currency']} 不够，累计约要花到 {guard['expected_total'][1]}"]
    return []


def go_through(store: Any) -> tuple[bool, dict[str, Any]]:
    """报价存证；条件全符合的，在同一个事务里照这张报价开译。交回接没接上、和为什么。"""
    with d.writing(store) as w:
        seen = through(store)
        if seen["ok"] and store.get_book_meta()["run_state"] == "running":
            _grant(w, seen["offer"], "照看试读时签下的接着办", [], seen["lacks"])
            return True, seen
        _keep_record(w, seen["offer"], "", seen["why"], seen["lacks"])
        return False, seen


def lock_conflicts(store: Any) -> list[str]:
    """读者定死的名字互相打架，或者题名里还写着别的译法。"""
    now, out = table(store) or _empty(), []
    fixed = [n for n in now["names"] if n["by"] == READER]
    for n in fixed:
        others = {m["translation"] for m in now["names"] if m["source"] == n["source"] and m["scope"] in ("", n["scope"]) and m["translation"] != n["translation"]}
        if others:
            out.append(f"“{n['source']}”你定的是“{n['translation']}”，表里另有“{'”“'.join(sorted(others))}”，要你定用哪个")
    if _renamed_titles(store, now):
        out.append("有题名还写着你改掉的旧译法")
    return list(dict.fromkeys(out))


def _locked(content: dict[str, Any] | None) -> Any:
    """译名表里读者定的那几样。"""
    if content is None:
        return None
    return {"书名": content["book_title"] if content["book_title"]["by"] == READER else None, "作者": content["author"] if content["author"]["by"] == READER else None,
            "名": [n for n in content["names"] if n["by"] == READER], "题": {t["segment_id"]: t["text"] for t in content["titles"] if t["by"] == READER}}


def _renamed_since(store: Any, version: int | None) -> bool:
    """签字以后读者动过名字没有；改过又改回来也算动过。"""
    rows = [r for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="name_table") if version is None or r.version_id >= version]
    was = [_locked(r.content) for r in rows]
    if version is None and was and was[0] != _locked(_empty()):
        return True
    return any(a != b for a, b in zip(was, was[1:]))


# --- 报价留底 ---


def check_record(content: dict[str, Any]) -> None:
    if not isinstance(content["token"], str) or not isinstance(content["sheet"], dict) or not isinstance(content["through"], dict):
        raise ValueError("正式报价的留底要有码、单子和接没接着办")


def _keep_record(w: d.Writer, offer: dict[str, Any], by: str, why: list[str], lacks: list[str] = ()) -> None:
    """正式报价整张存一版：底本、目录、译名表、书名、范围、选项、去向、价据、预计和上限都在里面。同一张不重存。"""
    last, said = records(w.store)[-1:], {"凭": by, "为什么停下": why, "办不了的附项": list(lacks)}
    if last and (last[0]["token"], last[0]["through"]) == (offer["token"], said):
        return
    w.save("quote_record", d.BOOK_ID, {"token": offer["token"], "at": time.time(), "through": said, "sheet": offer}, "quote")


def records(store: Any) -> list[dict[str, Any]]:
    """历次正式报价，照先后；重估以后旧的都还在。"""
    return [{**r.content, "version": r.version_id} for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="quote_record")]


__all__ = ["accept_quote", "go_through", "make_quote", "name_book", "named", "parts", "refresh_profile", "renaming_closed", "set_names", "table", "through"]
