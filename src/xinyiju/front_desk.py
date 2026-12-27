"""前台：识书、挑试读页、试读给读者看什么、开工单，和现在该办哪一步。

都不另存进度：办到哪一步从委托、各趟读页、派工单现算。开工单每次现拼，码由它的依据算出，读者照码确认才往下办。
定名和正式报价在 quote。
"""

from __future__ import annotations

import contextlib
import json
import math
from typing import Any

from . import commission as cm
from . import d_doubts as doubts_mod
from . import d_draft as d
from . import api_connector, api_protocols, batches, d_across, d_phase, decisions, e_state, estimate_scope, money_guard, pricing, r_state, scenes, tokens, tryout
from . import plan as plans
from .config import DEFAULT_CONFIG
from .d_deliver import NOT_ASKED, read_snapshot
from .models import GAP_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT
from .registry import WorkUnit
from .resume import BookRunner
from .segment_body import SegmentBody
from .storage import TERMINAL_ORDER_STATUSES

MAX_COST_MICROS = 100_000  # 一件最高，占额照它占
SCOUT_ORDER = "sc_book"
SCOUT_FIRST_PAGES = DEFAULT_CONFIG.scout_first_pages
SCOUT_MORE_PAGES = DEFAULT_CONFIG.scout_more_pages
DEFAULT_TRIAL_PAGES = DEFAULT_CONFIG.default_trial_pages

HOLD = "先收着，还没有委托"
SCOUT, TRIAL, WAIT_START = "识书", "试读", "等你看开工单"
READ, REREAD, NAMING, WAIT_QUOTE, TRANSLATE = "正式读页", "重读", "定名", "等你看正式报价", "翻译"


def _status(store: Any, order_id: str) -> str | None:
    row = store.conn.execute("SELECT status FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()
    return None if row is None else row[0]


# --- 现在该办哪一步 ---


def step(store: Any) -> str:
    """有委托的书现在停在哪一步。只看存下的事实。"""
    from . import quote

    c = cm.current(store)
    if c["stage"] == cm.HELD:
        return HOLD
    if c["stage"] == cm.EARLY:
        if not d.adopted(store, "read_phase"):
            return SCOUT
        return TRIAL if d_phase.current(store).result_version_id is None else WAIT_START
    if c["stage"] in (cm.READING, cm.REREADING):
        if d_phase.current(store).result_version_id is None:
            return READ if c["stage"] == cm.READING else REREAD
        return WAIT_QUOTE if quote.named(store) else NAMING
    return TRANSLATE


# --- 前期授权 ---


def early_estimate(trial_pages: int, page_count: int) -> dict[str, Any]:
    """模拟计价的书用。真连接的在开书以前就由 pricing.before_opening 估过，上限一定由读者写。"""
    return pricing.estimate(None, pricing.early_counts(trial_pages, page_count))


def held_commission(pages: list[str], title: str, asked: dict[str, Any]) -> dict[str, Any]:
    """先收进书房：只存原件，不准发任何东西。asked 是第一屏上当时选的几样，回来看时照样摆着，不算准许。"""
    return {"stage": cm.HELD, "token": "", "pages": pages, "model": "还没有选", "cap_micros": 0, "basis": {}, "choices": {"书名": title, "当时选的": asked}}


def accept_first(store: Any, token: str, made: dict[str, Any], early: dict[str, Any], money: Any = None) -> bool:
    """收着的书第一次点头：made 是照现在拼的那张第一屏，early 是它换成的前期授权。同一张点过了的交回假。"""
    with d.writing(store) as w:
        if any(x.token == token and x.subject == "首次委托" for x in decisions.listed(store, decisions.SIGN)):
            return False
        if step(store) != HOLD:
            raise cm.StaleConfirmation("这本书已经委托过了")
        if made["token"] != token:
            raise cm.StaleConfirmation("报价已经变化：原书、页、服务、价格或上限变过。请核对新的报价再确认")
        if made["why_not"]:
            raise ValueError("；".join(made["why_not"]))
        said, _ = decisions.record(w.conn, decisions.SIGN, "首次委托", token, {"停点": cm.TO_TRIAL, "上限": early["cap_micros"], "试译": made["try_translate"]["on"]})
        cm.grant(w, early, money_guard.take(store, early["choices"].get(cm.SERVICE), money, token))
        decisions.use(w.conn, said, f"委托 {cm.adopted_version(store, 'commission')}")
        if name := early["choices"]["书名"]:
            from . import quote

            quote.name_the_book(w, name)
        return True


def early_commission(pages: list[str], trial_pages: int, model: str, cap_micros: int | None, title: str = "",
                     second: str = "", offered: tuple[str, ...] | None = None, plan: dict[str, Any] | None = None, *,
                     trial_translate: bool = False, wanted: list[str] = (), estimate: dict[str, Any] | None = None) -> dict[str, Any]:
    """前期授权：准翻、准抄哪些页，试读几页，最多花多少。试读页前后各一页只看不抄。只到试读为止，往下办另要点头。

    second 是复看仍拿不准时换哪个更强的型号，空着就是不换。trial_translate：读者勾了“再试译”。wanted：读者自己点的试读页。
    estimate 是当时单子上的估计，存着留底。
    """
    if lost := [p for p in wanted if p not in pages]:
        raise ValueError(f"要试读的第 {'、'.join(p[1:] for p in lost)} 页不在准许翻看的范围里")
    if trial_translate and plan is None:
        raise ValueError("样书没有备试译的回件，不能试译")
    if trial_pages < 1:
        raise ValueError("试读至少一页")
    if plan is None:  # 有派单的，拼派单时已经核过
        _check_second(second, model, offered)
    return {"stage": cm.EARLY, "token": "", "pages": pages, "model": model,
            "cap_micros": cap_micros or early_estimate(trial_pages, len(pages))["最高"],
            "basis": {"估计": estimate} if estimate else {}, "choices": {
                cm.STOP_AT: cm.TO_TRIAL, "试读几页": trial_pages, "书名": title, cm.SECOND_MODEL: second,
                **({"试读页": list(wanted)} if wanted else {}), **({cm.TRIAL_TRANSLATE: True} if trial_translate else {}),
                                     **({cm.SERVICE: plan} if plan else {})}}


def _check_second(second: str, model: str, offered: tuple[str, ...] | None = None) -> None:
    """offered 是这条连接上能看图的型号；不给就不核。"""
    if second and second == model:
        raise ValueError(f"更强型号和默认的 {model} 相同，请选另一个，或者留空")
    if second and offered is not None and second not in offered:
        raise ValueError(f"更强型号“{second}”这条连接上没有，或者它看不了图；能选的有：{'、'.join(offered)}")


# --- 识书 ---


def scout(store: Any, dispatcher: Any) -> bool:
    """识书办到头交回真。没办成也算到头：照程序自己取的页试读，如实写明没识成。"""
    c = cm.current(store)
    images = {p["page_id"]: p["page_image_original_id"] for p in d.manifest_pages(store)}

    def shown(pages: list[str]) -> list[dict[str, str]]:
        return [{"page_id": p, "image": images[p]} for p in pages]

    if _status(store, SCOUT_ORDER) is None:
        dispatcher.create_work_order(
            order_id=SCOUT_ORDER, round_no=d_phase.R_SCOUT, process_name="scout", units=[WorkUnit(d.BOOK_ID)],
            max_cost_micros=MAX_COST_MICROS, step_materials={"step1": {
                "pages_shown": shown(c["pages"][:SCOUT_FIRST_PAGES]), "all_pages": c["pages"],
                "reader_title": reader_title(store), "pages_left": SCOUT_MORE_PAGES}})
    runner = BookRunner(dispatcher)
    while True:
        runner.run_until_idle()
        order = dispatcher.get_work_order(SCOUT_ORDER)
        if order["status"] in TERMINAL_ORDER_STATUSES:
            refresh_profile(store)
            return True
        step_no, materials = order["current_step"], order["step_materials"]
        if step_no == 1 or f"step{step_no}" in materials:
            return False
        # 两次要翻的页合起来不超过上限；看过的不重给，超出的写明没给
        turned = [p["page_id"] for p in materials.get("step2", {}).get("more_pages", [])]
        seen = {p["page_id"] for p in materials["step1"]["pages_shown"]} | set(turned)
        asked = order["step_history"][-1]["payload"]["want_pages"]
        fresh = [p for p in asked if p in c["pages"] and p not in seen]
        # 开单时告诉它还能翻几页，就照那个数；那时没说过的旧单子照现在的上限
        room = max(materials["step1"].get("pages_left", SCOUT_MORE_PAGES) - len(turned), 0)
        given, denied = shown(fresh[:room]), fresh[room:]
        dispatcher.supply_step_materials(SCOUT_ORDER, step_no, {
            "more_pages": given, "denied_pages": denied, "still_left": room - len(given)} if step_no == 2 else {
            "last_pages": given, "last_denied": denied})


def scouted(store: Any) -> dict[str, Any] | None:
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="scout")
    return None if rec is None else rec.content


def reader_title(store: Any) -> str:
    """读者给过的中文书名；没给过就空。"""
    table = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    title = table.content["book_title"] if table is not None else None
    return title["text"] if title and title["by"] == "读者" else ""


# --- 书情 ---


def profile_text(store: Any) -> str:
    """书情，写成人能直接读的文本。识书、试读、通书看出来的，后来的纠正，全由现有成果现算，不另存。

    每条写明是哪一步看出来的、依据哪几页、管得到哪里。看的人直接要这一份，不必先写文件，所以老书打开也不动它的文件。
    """
    pages = _numbers(store)

    def lines(notes: list[dict[str, Any]], stage: str, reach: str) -> list[str]:
        return [f"- {n['text']}（{stage}；依据：{_page_words([pages[p] for p in n['pages']])}；适用：{reach}）" for n in notes] or ["- 没有写"]

    got, overview = scouted(store), store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
    out = [f"# 书情：{cm.book_title(store)}", "", "> 状态：现行。办这本书时看出来的，只供参考；和原页不一样的，以原页为准。", ""]
    if got is None:
        out += ["这本书是一路办到底的，没有识书、通书。" if cm.current(store) is None else
                "识书没有办成，这里还没有认识。" if _status(store, SCOUT_ORDER) in TERMINAL_ORDER_STATUSES else "还没有识书。", ""]
    else:
        where = f"（印在第 {pages[got['title_page']]} 页）" if got["title_page"] else ""
        reach = "识书翻过的页，别处没有看过"
        out += ["## 识书", "", f"识书翻过{_page_words([pages[p] for p in _scout_saw(store)])}。", "",
                f"- 原书名：{got['title'] or '没有看到'}{where}", f"- 作者：{got['author'] or '没有看到'}", "",
                "### 分开读时要共同知道的", "", *lines(got["notes"], "识书", reach), "",
                "### 难处", "", *lines(got["troubles"], "识书", reach), ""]
    trial = next((p for p in d_phase.phases(store) if p.kind == d_phase.TRIAL and p.result_version_id is not None), None) if pages else None
    if trial is not None:
        changed = [f for f in _findings(store, trial, d.adopted(store, "segment")) if f["result"].startswith(("改成", "照复看")) and f["result"] != "照复看维持"]
        out += ["## 试读", "", f"试读了{_page_words([pages[p] for p in trial.pages])}。对校出过错、复看改定的：", "",
                *lines([{"text": f"{f['issue']}：{f['result']}", "pages": f["pages"]} for f in changed], "试读", "试读的页"), ""]
    if overview is not None:
        missing = [n for p, n in pages.items() if d.adopted(store, "page_progress").get(p, {}).get("page_content_kind") == NOT_ASKED]
        reach = f"全书，没有委托的{_page_words(missing)}除外" if missing else "全书"
        parts = [f"- {p['name']}（{p['use']}）：段 {p['first']} 至 {p['last']}（通书；适用：这几段）" for p in overview.content["parts"]]
        out += ["## 通书", "", "### 全书组成", "", *parts, "", "### 补充", "", *lines(overview.content["notes"], "通书", reach), ""]
    if fixes := corrections(store):
        out += ["## 后来的纠正", "", "> 上面的话照当时的样子留着；和这里不一样的，以这里为准。这里只说明改过什么，不是照录时要照着写的字。", ""]
        for kind in dict.fromkeys(f["kind"] for f in fixes):
            out += [f"### {kind}", "", *(f"- {f['text']}" + (f"（{_page_words([pages[p] for p in f['pages']])}）" if f["pages"] else "")
                                         for f in fixes if f["kind"] == kind), ""]
    return "\n".join(out)


def refresh_profile(store: Any) -> None:
    """照现在的成果把书情文件重写一份；没有变就不碰它。"""
    text = profile_text(store)
    if not store.profile_path.is_file() or store.read_book_profile() != text:
        store.write_book_profile(text)


def rewrite_profile(store: Any) -> None:
    """读者改过书或者译名，书情文件跟着重写；还没有页单的新书没有可写的。

    改动已经存妥，文件一时写不进不算没办成：看的人都是现算的，给模型看以前也会先重写。
    """
    if _numbers(store):
        with contextlib.suppress(OSError):
            refresh_profile(store)


def _numbers(store: Any) -> dict[str, str]:
    manifest = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest")
    return {} if manifest is None else {p["page_id"]: str(p["source_page_no"]) for p in manifest.content["pages"]}


def _page_words(numbers: list[str]) -> str:
    return f"原书第 {'、'.join(numbers)} 页" if numbers else "没有写页号"


def _scout_saw(store: Any) -> list[str]:
    """识书真看过的页，从那张单子的材料里取。"""
    row = store.conn.execute("SELECT step_materials_json FROM work_orders WHERE order_id = ?", (SCOUT_ORDER,)).fetchone()
    steps = json.loads(row[0]).values() if row is not None else ()
    saw = {p["page_id"] for step in steps for key in ("pages_shown", "more_pages", "last_pages") for p in step.get(key) or []}
    return [p for p in _numbers(store) if p in saw]


CHOSEN, REWORDED, DOUBTFUL = "读者定的", "读者改过的原文", "不作数的、要重新看的"


def corrections(store: Any) -> list[dict[str, Any]]:
    """书情写下以后又定了、改了什么：{"kind", "key", "text", "pages"}。key 认得出是哪一条，次序固定。"""
    pages = list(_numbers(store))
    if not pages:
        return []
    out = [{"kind": CHOSEN, **row} for row in _chosen(store)]
    try:
        changed = _reworded(store, pages)
    except e_state.FactsBroken as exc:
        changed = [{"key": "记录", "text": f"改书的记录对不上，后来改过哪些原文列不全：{exc}", "pages": []}]
    out += [{"kind": REWORDED, **row} for row in changed]
    return out + [{"kind": DOUBTFUL, **row} for row in _doubtful(store, {p for row in changed for p in row["pages"]})]


def _chosen(store: Any) -> list[dict[str, Any]]:
    """译名表里读者定的书名、作者、题名、译名，连同读者动手以前表里写的。"""
    versions = [r.content for r in store.list_artifact_versions(d.BOOK_ID, artifact_kind="name_table")]
    now = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    if now is None:
        return []

    def rows(table: dict[str, Any]) -> dict[str, tuple[str, str, str]]:
        """哪一条 → 叫什么，译法，谁定的。"""
        got = {"书名": ("中文书名", table["book_title"]["text"], table["book_title"]["by"]), "作者": ("作者", table["author"]["text"], table["author"]["by"])}
        got.update({f"题名:{t['segment_id']}": (f"题名（段 {t['segment_id']}）", readable(t["text"], segments), t["by"]) for t in table["titles"]})
        got.update({f"译名:{n['source']}|{n['scope']}": (f"{n['source']}{'（' + n['scope'] + '）' if n['scope'] else ''}", n["translation"], n["by"])
                    for n in table["names"]})
        return got

    segments = d.adopted(store, "segment")
    before: dict[str, str] = {}
    for table in versions:
        before.update({k: text for k, (_, text, by) in rows(table).items() if by != "读者" and text})
    out = []
    for key, (name, text, by) in rows(now.content).items():
        if by == "读者" and text:
            old = f"；原来写的是“{before[key]}”" if before.get(key, text) != text else ""
            out.append({"key": key, "text": f"{name}：{text}{old}", "pages": []})
    return out


def _reworded(store: Any, order: list[str]) -> list[dict[str, Any]]:
    """交付以后读者动过的原文：和动手以前的那一版比。整版退回去、又和原来一字不差的不算。"""
    edits = r_state.read(store)
    keys = [sid for kind, sid in edits.now if kind == "segment"]
    if not keys:
        return []
    found = store.get_artifacts_by_version_ids(v for table in (edits.back, edits.now) for (kind, _), v in table.items() if kind == "segment" and v)
    segments, out = d.adopted(store, "segment"), []
    made_from: dict[str, list[str]] = {}
    for sid in keys:
        new = segments[sid]
        if not new["retired"]:
            for old in new["derived_from"]:
                made_from.setdefault(old, []).append(sid)
    for sid in sorted(keys):
        old_version, new = edits.back["segment", sid], segments[sid]
        old = found[old_version].content if old_version is not None else None
        gone, was = new["retired"], old is not None and not old["retired"]
        if gone and not was:
            continue
        a, b = (readable(c["text"], segments) if c else "" for c in (old, new))
        if gone:
            words = f"拆开或者并过，现在是段 {'、'.join(made_from[sid])}" if sid in made_from else f"整段删去了：“{_short(a)}”"
        elif not was:
            if new["derived_from"]:
                continue  # 拆并出来的，已经写在原来那一段上
            words = f"补进来的一段：“{_short(b)}”"
        elif a == b:
            continue
        else:
            words = "“{}”改成“{}”".format(*_difference(a, b))
        out.append({"key": f"原文:{sid}", "text": f"段 {sid}，{words}", "pages": list(SegmentBody.from_content(old if gone else new).pages(order))})
    return out


def _short(text: str, most: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most] + "……"


def _difference(a: str, b: str, around: int = 10) -> tuple[str, str]:
    """两版文字不一样的那一截，两头各带几个字。"""
    head = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    tail = next((i for i, (x, y) in enumerate(zip(reversed(a[head:]), reversed(b[head:]))) if x != y), min(len(a), len(b)) - head)
    start = max(0, head - around)
    return tuple(_short(t[start:len(t) - max(0, tail - around)], 80) for t in (a, b))


def _doubtful(store: Any, changed_pages: set[str]) -> list[dict[str, Any]]:
    """识书、通书说过，后来的事实对不上的；和依据的那一页原文后来改过、还没有人重看的。"""
    out: list[dict[str, Any]] = []
    got, overview = scouted(store), store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
    copied, segments = d.transcripts(store), d.adopted(store, "segment")
    for p in got["blank_pages"] if got else []:
        if p in copied and not copied[p].content["blank"]:
            out.append({"key": f"识书空白:{p}", "text": "识书说这一页是空白的，后来抄出了字，不作数", "pages": [p]})
    notes = [("识书", k, i, n) for k in ("notes", "troubles") for i, n in enumerate(got[k])] if got else []
    notes += [("通书", "notes", i, n) for i, n in enumerate(overview.content["notes"])] if overview is not None else []
    for stage, field, i, n in notes:
        if hit := [p for p in n["pages"] if p in changed_pages]:
            out.append({"key": f"{stage}:{field}/{i}", "text": f"{stage}的“{_short(n['text'])}”，依据的页后来改过原文，还没有重新看过", "pages": hit})
    if overview is None:
        return out

    def lost(*ids: str) -> list[str]:
        return [s for s in ids if s not in segments or segments[s]["retired"]]

    for i, part in enumerate(overview.content["parts"]):
        if ids := lost(part["first"], part["last"]):
            out.append({"key": f"通书:parts/{i}", "text": f"通书的“{part['name']}”那一部分，头尾的段 {'、'.join(dict.fromkeys(ids))} 后来拆并过或者删去了，起止要照现在的书认", "pages": []})
    for i, link in enumerate(overview.content["links"]):
        if ids := lost(link["segment_id"], link["other_segment_id"]):
            out.append({"key": f"通书:links/{i}", "text": f"通书的“{_short(link['note'])}”，段 {'、'.join(ids)} 后来拆并过或者删去了，要照现在的书重新认", "pages": []})
    ended = {q: r for r in d.adopted(store, "apply_record").values() if r["status"] == "落上" for q in r["doubt_ids"]}
    for group in d.adopted(store, "doubt_group").values():
        for ref in group["source_refs"]:
            if ref["ref_kind"] != "overview_doubt" or ref["overview_version_id"] != overview.version_id or ref["doubt_id"] not in ended:
                continue
            if store.get_artifact_by_version_id(ended[ref["doubt_id"]]["decision_version_id"]).content["action"] == "维持":
                doubt = overview.content["doubts"][ref["doubt_index"]]
                out.append({"key": f"通书:doubts/{ref['doubt_index']}", "text": f"通书疑心“{_short(doubt['issue'])}”，复看过原页，原样不错，不作数", "pages": [doubt["page_id"]]})
    return out


# --- 挑试读页 ---


def pick_trial(allowed: list[str], quota: int, suggested: list[str], blank: list[str]) -> dict[str, Any]:
    """读者定几页；一半留给模型按识书所得提的，其余由程序在全书里匀着取，重了只算一页。

    看过是空白的不挑、不占名额。挑不满、模型提的用不上，都写明为什么。spare 是碰上空白页时照次序补的。
    """
    pool = [p for p in allowed if p not in blank]
    notes: list[str] = []
    usable = [p for p in dict.fromkeys(suggested) if p in pool]
    for p in dict.fromkeys(suggested):
        if p not in allowed:
            notes.append(f"模型建议的第 {p[1:]} 页不在准许的范围里，没有挑")
        elif p in blank:
            notes.append(f"模型建议的第 {p[1:]} 页看过是空白的，没有挑")
    want = min(quota, len(pool))
    why: dict[str, list[str]] = {p: ["模型建议"] for p in usable[:math.ceil(want / 2)]}
    # 先分散定位置，再给每处配相邻的责任页。只在允许且不空白的原页中挑。
    spots = max(1, want // 2) if want else 0
    left = max(0, spots - len(why))
    for k in range(left):
        start = int((k + 0.5) * len(pool) / left)
        spot = next(p for i in range(len(pool)) if (p := pool[(start + i) % len(pool)]) not in why)
        why[spot] = ["程序匀着取"]
    available = set(pool)
    for p in list(why):
        if len(why) == want:
            break
        n = int(p[1:])
        for other in sorted((f"p{n + 1}", f"p{n - 1}"), key=usable.__contains__):
            if other in available and other not in why:
                why[other] = ["程序匀着取"]
                break
    # 奇数名额优先延长一处。授权不连续时，剩下的名额仍从准许页中取。
    for p in sorted(pool, key=lambda p: not any(f"p{i}" in why for i in (int(p[1:]) - 1, int(p[1:]) + 1))):
        if len(why) == want:
            break
        why.setdefault(p, ["程序匀着取"])
    for p in usable:
        if why.get(p) == ["程序匀着取"]:
            why[p].append("模型建议")
    if want < quota:
        notes.append(f"你要试读 {quota} 页，准许的范围里去掉空白只有 {len(pool)} 页，就试这 {want} 页")
    spare = [p for p in [*usable, *pool] if p not in why]
    return {"pages": sorted(why, key=allowed.index), "why": why, "notes": notes, "spare": list(dict.fromkeys(spare))}


def open_trial(store: Any) -> None:
    """照识书所得挑好页，开第一趟。挑的结果存下来，重开以后不再变。"""
    c, got = cm.current(store), scouted(store)
    picked = pick_trial(c["pages"], c["choices"]["试读几页"], [t["page_id"] for t in got["try_pages"]] if got else [],
                        got["blank_pages"] if got else [])
    if got is None:
        picked["notes"].append("识书没有办成，试读的页全由程序取")
    if wanted := c["choices"].get("试读页"):
        picked = {"pages": wanted, "why": {p: ["你点的"] for p in wanted}, "notes": [], "spare": []}
    if not picked["pages"] and got is not None:  # 识书说全是空白：未必说得准，照样试读，读出来由读者看
        picked = pick_trial(c["pages"], c["choices"]["试读几页"], [], [])
        picked["notes"].append("识书说准许的范围里都是空白页，照样抄了来看")
    if not picked["pages"]:
        raise ValueError("准许的范围里没有可以试读的页")
    with d.writing(store) as w:
        d_phase.open_phase(w, d_phase.TRIAL, picked["pages"], picked["why"], picked["notes"], picked["spare"])


# --- 试读给读者看什么 ---


def readable(text: str, segments: dict[str, dict[str, Any]]) -> str:
    """把记号换成人看得懂的：注号写印的那个号，缺口写明看不清。"""
    text = NOTE_MARKER_RE.sub(lambda m: f"〔注 {segments[m.group(1)]['note_no'] if m.group(1) in segments else m.group(1)}〕", text)
    return GAP_MARKER_RE.sub(UNNUMBERED_GAP_TEXT, text)


def trial_view(store: Any) -> list[dict[str, Any]]:
    """试读的每一页：读出了哪些段，略过了什么，对校提了什么、最后怎样定的。旁边放原页图就能对着看。"""
    phase = next(p for p in d_phase.phases(store) if p.kind == d_phase.TRIAL)
    snap = read_snapshot(store, phase.result_version_id)
    by_id = {s["segment_id"]: s for s in snap["segments"]}
    why = d.adopted(store, "read_phase")[str(phase.number)]["why"]
    numbers = {p["page_id"]: p["source_page_no"] for p in d.manifest_pages(store)}
    cut, across = tryout.cuts(store, phase, snap), d_across.across_pages(store, snap, list(phase.pages))
    out, found, copied_by = [], _findings(store, phase, by_id), read_by(store)
    for pid in phase.pages:
        out.append({
            "page_id": pid, "no": numbers[pid], "why": why.get(pid, []), "read_by": copied_by.get(pid, ""),
            "kind": snap["page_progress"][pid]["page_content_kind"], "proofread": {"有疑问": "提过疑问，都复看过了", "复看后仍拿不准": "提过疑问，有的复看后仍拿不准"}.get(
                state := snap["page_progress"][pid]["proofread_state"], state),
            "segments": [{"segment_id": s["segment_id"], "role": s["role"], "note_no": s["note_no"], "text": readable(s["text"], by_id),
                          "cut": cut.get(s["segment_id"], [])} for s in snap["segments"] if pid in s["pages"]],
            "skipped": [s["text"] for s in snap["skipped_blocks"] if s["source_ref"]["page_id"] == pid],
            "found": [f for f in found if pid in f["pages"]],
            # segments 里一段总是整段；跨页接成一段的，本页只印着哪一截、接到哪一页在 joined，接不接还没定的在 open
            "across": {"joined": [{**x, "text": readable(x["text"], by_id)} for x in across[pid]["joined"]], "open": across[pid]["open"]},
        })
    return out


def read_by(store: Any) -> dict[str, str]:
    """现在采用的照录各是哪个型号抄的。中途换过型号的书，照这里说得清哪一页是谁的手。"""
    return {str(r[0]): str(r[1]) for r in store.conn.execute(
        "SELECT a.artifact_id, o.model_name FROM adopted_versions a JOIN artifact_versions v USING (version_id) "
        "JOIN work_orders o ON o.order_id = v.source_order_id WHERE a.artifact_kind = 'transcribe'")}


def _findings(store: Any, phase: d_phase.Phase, by_id: dict[str, Any]) -> list[dict[str, Any]]:
    """这一趟里起过的疑问和各自的结果。"""
    ended = {q: r for r in d.adopted(store, "apply_record").values() if r["cycle"] in phase.cycles and r["status"] != "转第二次"
             for q in r["doubt_ids"]}
    out = []
    for group in d.adopted(store, "doubt_group").values():
        if group["cycle"] not in phase.cycles:
            continue
        for ref in group["source_refs"]:
            info, rec = doubts_mod.resolve_ref(store, ref), ended.get(ref["doubt_id"])
            result = "先前定过，没有再办" if rec is None else rec["status"]
            if rec is not None and rec["status"] == "落上":
                decision = store.get_artifact_by_version_id(rec["decision_version_id"]).content
                result = f"改成“{readable(decision['replacement'], by_id)}”" if decision["action"] == "改字" else f"照复看{decision['action']}"
            out.append({"pages": ref["pages"], "from": info["source"], "issue": info["issue"], "evidence": info["evidence"],
                        "quote": readable(info["quote"], by_id), "result": result})
    return out


# --- 开工单 ---


def start_offer(store: Any, *, pages: list[str] | None = None, cap_micros: int | None = None,
                model: str | None = None, second: str | None = None, plan: dict[str, Any] | None = None, stop: str = cm.TO_NAMES,
                title: str | None = None, notes: bool = True, guide: bool = True, keep_missing: bool = True,
                front_matter: bool = False, money: Any = None) -> dict[str, Any]:
    """看完试读以后的那一张单子。范围、上限、型号、办到哪里由读者定；不给的用默认：全书、现在的上限、原来的型号、办到定名。

    plan 是按 Token 算的书的派单，默认型号、逐工序另选的、更强型号都在里面；别的书没有，用 model 和 second。

    second：复看仍拿不准时换哪个更强的型号再看一次；不给照原来选的，给空就是不换。
    stop：办到定名（开译前再看报价），或者办到成书（贯通）。估计和建议上限只算到那里。title 是读者这次定的中文书名。
    notes、guide、keep_missing、front_matter（出版事务也译）只有办到成书才用得上，和定名那一张一起存着，不生效。
    keep_missing 默认是真：没抄出、没对校、没译成、没校完的照实标在成书里；读者选了交书前问的是假。
    """
    c, order = cm.current(store), d.page_ids(store)
    trial = next(p for p in d_phase.phases(store) if p.kind == d_phase.TRIAL)
    if stop not in (cm.TO_NAMES, cm.TO_BOOK):
        raise ValueError(f"只能选办到“{cm.TO_NAMES}”还是“{cm.TO_BOOK}”")
    if stop == cm.TO_BOOK and not pricing.by_token(store):
        raise ValueError("这本书不是按 Token 计量的，要看过正式报价再开译")
    if unknown := sorted(set(pages or ()) - set(order)):
        raise ValueError(f"原书没有第 {'、'.join(p[1:] for p in unknown)} 页")
    if pages is None:  # 按 Token 办的书，开书时写过范围的照那个范围，不悄悄变回全书；要读全书由他在单子上改
        pages = c["pages"] if pricing.by_token(store) else order
    pages = [p for p in order if p in set(pages)]
    if lost := [p for p in trial.pages if p not in pages]:
        raise ValueError(f"第 {'、'.join(p[1:] for p in lost)} 页试读时已经抄好了，要算在范围里")
    progress = d.adopted(store, "page_progress")
    copied = {p for p in trial.pages if progress.get(p, {}).get("transcribe_state") == "办完"}
    fresh = [p for p in pages if p not in trial.pages or _status(store, trial.copy_order(p)) == "failed"]
    touched = [p for p in trial.pages if p in copied and
               (progress[p]["proofread_state"] == "没能办完" or set(d_phase.neighbours(order, [p])) & set(fresh))]
    bounds = [(a, b) for a, b in zip(order, order[1:]) if {a, b} & set(pages) and _status(store, f"seam_{a}_{b}") is None]
    reviews = store.conn.execute(
        "SELECT COUNT(*) FROM work_orders WHERE process_name = 'reading_review' AND round_no < 100").fetchone()[0]
    # 试读里复看过却没能接上的缝，正式读页再看一次；接上了那两页要补对校
    unjoined = {(s["prev_page_id"], s["next_page_id"]) for s in doubts_mod.open_seams(store)}
    touched = [p for p in trial.pages if p in touched or p in {x for pair in unjoined for x in pair}]
    rate, seams_again = reviews / len(trial.pages), len({a for a, _ in unjoined})
    spent, whole_estimate = cm.committed_micros(store), None
    if pricing.by_token(store):
        plan = plans.make(plan, store)
        model, second = plan["default"], plan["second"]

        def reading(scene: scenes.Scene) -> dict[str, int]:
            high = scene is scenes.HIGH  # 平常的书沿用第一步的观察；用不成的要连第一步重看
            return {"看接缝": len(bounds), "照录": len(fresh), "先看原页": len(fresh) + high * len(touched),
                    "对着底本核": len(pages) if high else len(fresh) + len(touched),
                    "读页复看": math.ceil(len(fresh) * (max if high else min)(scene.page_reviews, rate)) + seams_again, "通书": 1, "定名": 1}

        book = book_size(store, plan, len(pages), len(trial.pages))
        thick = tokens.density(store)
        given = {"notes": notes, "guide": guide, "largest_bound": api_connector.largest_bound,
                 "whole": thick and (thick[0] * len(pages), thick[1] * len(pages))}
        to_names = scenes.estimate(plan, book, reading, **{**given, "notes": False, "guide": False})
        whole_estimate = scenes.estimate(plan, book, lambda s: {**reading(s), **scenes.making_counts(book, s, notes, guide)}, **given)
        est = whole_estimate if stop == cm.TO_BOOK else to_names
        options = {k: cm.margin(whole_estimate, scenes.estimate(plan, book, lambda s: {**reading(s), **scenes.making_counts(book, s, **on)}, **{**given, **on}), k_on)
                   for k, k_on, on in (("AI 注", notes, {"notes": not notes, "guide": guide}), ("导读", guide, {"notes": notes, "guide": not guide}))}
    else:
        plan, model, options = None, model or c["model"], {}
        second = (store.get_reading_review_second_model() or "") if second is None else second
        offered = pricing.models(store)
        if model not in offered:
            raise ValueError(f"这本书的连接上没有型号“{model}”，能选的有：{'、'.join(offered)}")
        _check_second(second, model, offered)
        again = math.ceil(rate * len(fresh)) + seams_again
        est = pricing.estimate(store, {
            "看接缝": len(bounds), "照录": len(fresh), "通书": 1, "对校": 2 * len(fresh), "试读页补查后缝": 2 * len(touched),
            "复看": again, "更强型号再看": again if second else 0, "定名": 1}, model, plan)
    got, rates = scouted(store), pricing.rates_of(plan)
    guard = money_guard.propose(store, plan, money, largest={"total": est["单件最大"]} if plan else None, est=est if plan else None)
    chosen = {"AI 注": notes, "导读": guide, "缺口照做": keep_missing, "出版事务照译": front_matter}
    basis = {"单子": "开工单", **decisions.identity(store),
             "委托": cm.adopted_version(store, "commission"), "识书": cm.adopted_version(store, "scout"),
             "试读": trial.result_version_id, "书名": reader_title(store) if title is None else title, "范围": pages, "型号": model, cm.SECOND_MODEL: second, "已花": spent,
             "预计": est, "上限": cap_micros or pricing.default_cap(store, spent, est), "计价": pricing.price_of(store, model),
             cm.STOP_AT: stop, **({"选项": chosen, "预计累计界": spent + est["高"]} if stop == cm.TO_BOOK else {}),
             **cm.stops(store),
             **({cm.SERVICE: plan, "价": rates} if plan else {}), **guard["basis"]}
    return {
        **({"whole_estimate": whole_estimate, "reading_estimate": to_names, "suggest_cap": tokens.suggest_cap(spent, est, est["单件最大"]), "options": options,
            "bound": basis.get("预计累计界"), "rates": rates,
            "scope": estimate_scope.scope(store, estimate_scope.TO_BOOK if stop == cm.TO_BOOK else estimate_scope.TO_NAMES, est, pages=pages,
                                          options={"AI 注": notes, "导读": guide} if stop == cm.TO_BOOK else {}, spent=spent)} if plan else {}),
        **({"batch": batches.on_sheet(plan, est, spent, basis["上限"], tokens.suggest_cap(spent, est, est["单件最大"]), guard["view"])} if plan else {}),
        "money": guard["view"], "why_not": [*batches.unchosen(plan), *guard["why"]], "stop": stop, "chosen": chosen, "plan": plan, "price": basis["计价"], "second_model": second,
        "token": cm.token_of(basis), "basis": basis, "pages": pages, "all_pages": order, "model": model,
        "spent": spent, "estimate": est, "cap_micros": basis["上限"],
        "title": got["title"] if got else "", "author": got["author"] if got else "", "reader_title": basis["书名"],
        "title_opinion": got["title_opinion"] if got else "",
        "notes": got["notes"] if got else [], "troubles": got["troubles"] if got else [],
        "trial_notes": d.adopted(store, "read_phase")[str(trial.number)]["notes"], "trial": trial_view(store),
        "model_advice": _model_advice(store, trial, plans.model_for(plan, "transcribe") if plan else model),
    }


def book_size(store: Any, plan: dict[str, Any], pages: int, trial: int, **known: Any) -> scenes.Book:
    """照这本书自己的事实说它有多大：页图的宽高、抄出来的字的疏密、试读实收。都是同一个型号办的才拿来比。"""
    fact = plan["services"][plans.model_for(plan, "transcribe")]
    sizes = [api_protocols.image_bound(fact, (p["width_px"], p["height_px"])) for p in d.manifest_pages(store)] if fact.get("image_tokens") else []
    image = (min(sizes), max(sizes)) if sizes else scenes.images_of(plan)
    return scenes.with_density(scenes.Book(pages, image=image, trial=trial, seen=scenes.seen_in(store, plan), **known), tokens.density(store))


def _model_advice(store: Any, trial: d_phase.Phase, model: str) -> str:
    """型号由读者定，这里只说试读里实际见到的和换了以后旧成果怎样，不打分，不说没试过的行。"""
    snap = read_snapshot(store, trial.result_version_id)
    copied: dict[str, list[str]] = {}
    for page, who in read_by(store).items():
        if page in trial.pages and who != model:
            copied.setdefault(who, []).append(page[1:])
    said = [f"第 {'、'.join(sorted(pages, key=int))} 页是 {who} 试读时照录的，继续使用；之后的用 {model}。"
            for who, pages in copied.items()] or [f"继续使用 {model}。"]
    if unsure := sum(len(r["doubt_ids"]) for r in snap["unsure"]):
        said.append(f"试读里有 {unsure} 处复看以后仍拿不准，可以选一个更强的模型，只在这种情况使用。")
    if lost := snap["pending_pages"]:
        said.append(f"第 {'、'.join(p[1:] for p in lost)} 页没有抄出来。")
    return "".join(said) + "没有真实用过的模型，效果未知。"


CONDITIONS = ("读完全书重算，已用和较高的预计没有超过这次确认的预计累计界", "上限够用", "每一件都装得下",
              "范围、服务、模型、选项、价格都没有变", "确认以后没有停止或暂停过")
CARRIED = "没抄出来的页、没对校的地方、没核完的疑问、确认以后改的名字，不会因此停下，成书里照实写明"


def accept_start(store: Any, token: str, **asked: Any) -> bool:
    """照码确认：记委托、提上限、开正式读页那一趟，一个事务里一起生效。早已确认过这一张的交回假，不重复办。

    办到成书的，把当时签下的选项、预计累计界、硬上限和条件一起存进委托；读完页、定了名，照样出正式报价，见 quote.through。
    """
    with d.writing(store) as w:
        c = cm.current(store)
        if c is not None and c["stage"] == cm.READING and c["token"] == token:
            return False
        if step(store) != WAIT_START:
            raise cm.StaleConfirmation("现在没有等待确认的报价")
        offer = start_offer(store, **asked)
        if offer["token"] != token:
            raise cm.StaleConfirmation("报价已经变化：范围、上限、模型、书名或费用记录变过。请核对新的报价再确认")
        if why := batches.unchosen(offer["plan"]):
            raise ValueError(why[0])
        to_book = offer["stop"] == cm.TO_BOOK
        said, _ = decisions.record(w.conn, decisions.SIGN, "开工单", token, {
            "停点": offer["stop"], "选项": offer["chosen"] if to_book else {}, "上限": offer["cap_micros"], "预计累计界": offer.get("bound")})
        if (name := asked.get("title")) is not None and name != reader_title(store):
            from . import quote

            quote.name_the_book(w, name)
        cm.grant(w, {"stage": cm.READING, "token": token, "pages": offer["pages"], "model": offer["model"],
                     "cap_micros": offer["cap_micros"], "basis": offer["basis"],
                     "choices": {cm.STOP_AT: offer["stop"], **({estimate_scope.KEY: offer["scope"]} if offer["plan"] else {}), cm.SECOND_MODEL: offer["second_model"], **({cm.SERVICE: offer["plan"]} if offer["plan"] else {}),
                                 **({cm.THROUGH: _through(store, offer, said)} if to_book else {})}},
                 money_guard.take(store, offer["plan"], asked.get("money"), token))
        decisions.use(w.conn, said, f"委托 {cm.adopted_version(store, 'commission')}")
        d_phase.open_phase(w, d_phase.FORMAL, offer["pages"])
    if asked.get("title") is not None:
        rewrite_profile(store)
    return True


def _through(store: Any, offer: dict[str, Any], said: decisions.Decision) -> dict[str, Any]:
    """点到成书时签下的话；报价出来以后逐条拿来对。"""
    return {"选项": offer["chosen"], "译哪些": "出版事务也译" if offer["chosen"]["出版事务照译"] else "出版事务只留原页和中文题名",
            "预计累计界": offer["bound"], "硬上限": offer["cap_micros"], "条件": list(CONDITIONS), "签于": said.number,
            "身份": decisions.identity(store), "地方": cm.adopted_version(store, "book_place"), "停过": cm.halts(store),
            "译名表": cm.adopted_version(store, "name_table"), "范围": offer["pages"], cm.SERVICE: offer["plan"], "价": offer["rates"]}
