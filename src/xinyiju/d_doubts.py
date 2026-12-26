"""读页的疑问：归并，派复看。

每条疑问天生属于某一轮复看（cycle）：1 缝书与照录时起的，2 对校提的，3 补查提的，5 通书提的；
第二趟读页起加 10，依此类推（见 d_phase）。落笔时新冒出来的记下一轮。归并只引用原话所在处，不抄第二份。
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import d_draft as d
from . import d_phase
from .config import PageImageConfig
from .d_sew import NOT_COPIED, open_seam_words
from .page_images import PdfRenderError, crop_page, png_dimensions
from .registry import PROOFREAD_START_MARKER, WorkUnit
from .storage import TERMINAL_ORDER_STATUSES, StorageError

GROUP_WAITING = "待复看"
GROUP_APPLIED = "已落笔"
GROUP_DECIDED = "已决记下"
UNSURE = "仍拿不准"


def ref_key(ref: dict[str, Any]) -> tuple:
    if ref["ref_kind"] == "program_doubt":
        return ("P", ref["version_id"])
    if ref["ref_kind"] == "transcribe_seam_doubt":
        return ("T", ref["transcribe_version_id"], ref["seam_doubt_index"])
    if ref["ref_kind"] == "overview_doubt":
        return ("O", ref["overview_version_id"], ref["doubt_index"])
    return ("F", ref["order_id"], ref["finding_id"])


def resolve_ref(store: Any, ref: dict[str, Any]) -> dict[str, Any]:
    """顺着引用取回原话。交回 segment_id / quote / position / issue / evidence 等，原话一字不改。"""
    if ref["ref_kind"] == "program_doubt":
        c = store.get_artifact_by_version_id(ref["version_id"]).content
        return {
            "segment_id": c.get("segment_id"), "quote": c.get("quote", ""), "position": c["position"],
            "issue": c["issue"], "evidence": c["evidence"], "pages": c.get("pages") or [], "source": c["source_kind"],
            "seam_id": c.get("seam_id"),
        }
    if ref["ref_kind"] == "transcribe_seam_doubt":
        rec = store.get_artifact_by_version_id(ref["transcribe_version_id"])
        item = rec.content["seam_doubts"][ref["seam_doubt_index"]]
        seam = store.get_adopted_artifact(item["seam_id"], artifact_kind="seam").content
        return {
            "segment_id": None, "quote": "", "position": "", "issue": item["note"], "evidence": "",
            "seam_id": item["seam_id"], "pages": [seam["prev_page_id"], seam["next_page_id"]], "source": "照录",
        }
    if ref["ref_kind"] == "overview_doubt":
        item = store.get_artifact_by_version_id(ref["overview_version_id"]).content["doubts"][ref["doubt_index"]]
        return {k: item[k] for k in ("segment_id", "quote", "position", "issue", "evidence")} | {"source": "通书"}
    row = store.conn.execute(
        "SELECT payload_json FROM findings_records WHERE finding_id = ? AND order_id = ?",
        (ref["finding_id"], ref["order_id"]),
    ).fetchone()
    if row is not None:
        p = json.loads(row["payload_json"])
        return {
            "segment_id": p["segment_id"], "quote": p["quote"], "position": p["position"],
            "issue": p["issue"], "evidence": p["evidence"], "source": "对校",
        }
    raise d.DraftCheckError(f"疑问原话找不到了：{ref}")


def seam_of(info: dict[str, Any]) -> str | None:
    """疑问说的是哪一道骑缝；早先存下的只把号写在话里。"""
    found = re.match(r"骑缝 (S\d+)", info["issue"])
    return info.get("seam_id") or (found.group(1) if found else None)


def seam_outcomes(seams: dict[str, Any], groups: Any, records: Any, words: dict[str, dict[str, Any]]) -> dict[str, str]:
    """两页都抄了却还没接上的骑缝，最近一轮复看以后落得怎样：没落上、没收到结论、仍拿不准。定了不接的不在里面。

    words 是疑问号 → 原话。只从给的这几样算，办书时和钉好的底本里用的是同一个算法。
    """
    about = {ref["doubt_id"]: seam_of(words[ref["doubt_id"]]) for g in groups for ref in g["source_refs"] if ref["doubt_id"] in words}
    seen: dict[str, list[tuple[int, str]]] = {}
    for r in records:
        for q in r["doubt_ids"]:
            seam = seams.get(about.get(q) or "", {})
            if r["status"] != "转第二次" and seam.get("applied") is False and seam["unapplied_reason"] != NOT_COPIED:
                seen.setdefault(about[q], []).append((r["cycle"], r["status"]))
    out = {}
    for seam_id, rows in sorted(seen.items()):
        last = {status for cycle, status in rows if cycle == max(c for c, _ in rows)}
        if worst := next((x for x in ("没落上", "没收到结论", UNSURE) if x in last), None):
            out[seam_id] = worst
    return out


def open_seams(store: Any) -> list[dict[str, Any]]:
    """复看没有了结的骑缝：最近那一轮的结论没能落上，或者没有收到。仍拿不准的已经看到头，不算。"""
    seams, groups = d.adopted(store, "seam"), d.adopted(store, "doubt_group").values()
    if all(s.get("applied") for s in seams.values()):
        return []
    words = {ref["doubt_id"]: resolve_ref(store, ref) for g in groups for ref in g["source_refs"]
             if ref["ref_kind"] in ("program_doubt", "transcribe_seam_doubt")}
    ended = seam_outcomes(seams, groups, d.adopted(store, "apply_record").values(), words)
    return [seams[k] for k, status in ended.items() if status != UNSURE]


def ask_again_about_open_seams(store: Any) -> None:
    """前几趟没有了结的缝，页面不变就没有别的机会再看：正式读页、重读开头各给一次复看，这一趟只此一次。

    已经往下办的（归并过、派过通书、定过对校哪几页）不补，免得动到办了一半的一轮。
    """
    phase = d_phase.current(store)
    if phase.kind not in (d_phase.FORMAL, d_phase.REREAD) or phase.proof_pages is not None:
        return
    cycle = phase.cycle(d_phase.SEWN)
    if d.order_status(store, phase.survey_order) or any(g["cycle"] == cycle for g in d.adopted(store, "doubt_group").values()):
        return
    raised = {seam_of(c) for c in d.adopted(store, "program_doubt").values() if c["cycle"] == cycle}
    fresh = [s for s in open_seams(store) if s["seam_id"] not in raised
             and (phase.kind == d_phase.FORMAL or {s["prev_page_id"], s["next_page_id"]} & set(phase.pages))]
    if not fresh:
        return
    number = d.next_doubt_number(store)
    with d.writing(store) as w:
        for i, seam in enumerate(fresh):
            w.save("program_doubt", f"Q{number + i}", {
                "doubt_id": f"Q{number + i}", "cycle": cycle, "source_kind": "seam_unjoined", "target_kind": "boundary",
                "boundary_id": seam["boundary_id"], "seam_id": seam["seam_id"], "page_id": seam["prev_page_id"],
                "position": "这段之内", "quote": "", **open_seam_words(seam, "上一次看过，结论没能落到底本上，请再看一次")}, "ask_again")


def _unmerged(store: Any, dispatcher: Any, cycle: int, pages: list[str]) -> list[dict[str, Any]]:
    """这一轮还没归并的疑问引用（按固定次序），带上是哪一页提的。"""
    consumed = {ref_key(r) for g in d.adopted(store, "doubt_group").values() for r in g["source_refs"]}
    out: list[dict[str, Any]] = []
    step = d_phase.step_of(cycle)
    phase = d_phase.current(store)
    # 上一趟补查落笔以后才冒出来、没来得及复看的，这一趟开头一起办
    due = {cycle} | ({cycle - 10 - step + d_phase.LEFT} if step == d_phase.SEWN and cycle > 10 else set())
    programs = store.list_adopted_artifacts(artifact_kind="program_doubt")
    for rec in sorted(programs.values(), key=lambda r: int(r.content["doubt_id"][1:])):
        if rec.content["cycle"] not in due:
            continue
        if phase.kind == d_phase.REREAD and rec.content["cycle"] != cycle and not set(phase.pages).intersection(
                rec.content.get("pages") or []):
            continue
        out.append({"ref_kind": "program_doubt", "version_id": rec.version_id, "doubt_id": rec.content["doubt_id"]})
    if step == d_phase.SEWN:
        for pid in pages:
            rec = store.get_adopted_artifact(pid, artifact_kind="transcribe")
            for i in range(len(rec.content["seam_doubts"]) if rec else 0):
                out.append({"ref_kind": "transcribe_seam_doubt", "transcribe_version_id": rec.version_id,
                            "seam_doubt_index": i})
    elif step == d_phase.SURVEYED:
        rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="overview")
        if rec is not None and rec.source_order_id == f"ov{d_phase.phase_number(cycle)}_book":
            for i, item in enumerate(rec.content["doubts"]):
                out.append({"ref_kind": "overview_doubt", "overview_version_id": rec.version_id,
                            "doubt_index": i, "raiser": item["page_id"]})
    else:
        for pid in pages:
            order_id = d_phase.check_order(cycle, pid)
            # 断件里已经合格的和再派以后交来的一起归并，那一页最后没办完也照样
            for f in dispatcher.list_findings(order_id):
                out.append({"ref_kind": "finding_record", "order_id": order_id, "attempt_id": f["attempt_id"],
                            "finding_id": f["finding_id"], "raiser": pid})
    return [r for r in out if ref_key(r) not in consumed]


def _candidate_pages(draft: d.Draft, info: dict[str, Any], raiser: str | None) -> list[str]:
    """疑问实际可能印在哪几页。唯一引文有几页字源就保留几页。"""
    order = draft.pages
    if info.get("pages"):
        found = list(info["pages"])
    else:
        pair = d.pair_of(order, raiser)
        sid = info["segment_id"]
        if sid == PROOFREAD_START_MARKER or not draft.active(sid):
            found = pair
        else:
            body = draft.body(sid)
            rng = d.quote_range(body.text, info["quote"])
            pages = draft.pages_of(sid)
            if rng is not None:
                found = d.pages_in_range(body, *rng)
            elif info["position"] == "这段之后":
                found = [p for p in pair if order.index(p) >= order.index(pages[-1])]
            else:
                found = [p for p in pages if p in pair]
            found = found or pages
    return sorted(dict.fromkeys(found), key=order.index)


def _clusters(items: list[dict[str, Any]]) -> None:
    """给引文相同或重叠的疑问标上同一个号，放到同一件里。"""
    spans: dict[str, list[dict[str, Any]]] = {}
    for i, it in enumerate(items):
        it["cluster"] = it["key"] if it["key"] is not None else i
        if it["key"] is not None and it["key"][1] != "after":
            spans.setdefault(it["key"][0], []).append(it)
    for same_segment in spans.values():
        same_segment.sort(key=lambda it: it["key"][1])
        head, reach = same_segment[0], same_segment[0]["key"][1][1]
        for it in same_segment[1:]:
            start, end = it["key"][1]
            if start < reach:
                it["cluster"] = head["cluster"]
            else:
                head = it
            reach = max(reach, end)


def merge(store: Any, dispatcher: Any, cycle: int) -> None:
    """把这一轮的疑问按页归成件。归过的不再归，一次事务存完。"""
    draft = d.Draft(store)
    incoming = draft.incoming()
    fresh = _unmerged(store, dispatcher, cycle, draft.pages)
    if not fresh:
        return
    decided = [p for rec in d.adopted(store, "apply_record").values() for p in rec.get("places", [])]
    number = d.next_doubt_number(store)

    items: list[dict[str, Any]] = []
    for ref in fresh:
        raiser = ref.pop("raiser", None)
        info = resolve_ref(store, ref)
        if "doubt_id" not in ref:
            ref["doubt_id"] = f"Q{number}"
            number += 1
        sig = d.place_signature(draft, info["segment_id"], info["quote"], incoming)
        pages = _candidate_pages(draft, info, raiser)
        # 同一处：同一版同一段、引文只出现一次且范围一模一样才并；整段漏掉的同一个空档只放进同一件，仍分开列
        key = None
        if draft.active(info["segment_id"] or ""):
            rng = d.quote_range(draft.body(info["segment_id"]).text, info["quote"])
            if rng is not None:
                key = (info["segment_id"], rng)
        # “漏在最前面”各页说的是各页的开头，不是同一个空档
        if key is None and info["position"] == "这段之后" and info["segment_id"] != PROOFREAD_START_MARKER:
            key = (info["segment_id"], "after")
        items.append({"ref": ref, "raiser": raiser, "pages": pages, "key": key,
                      "decided": sig is not None and sig in decided})

    # 说的是同一处或者引文有重叠的放进同一件；前后两页都提了的，排在前面那一页名下
    order = draft.pages
    _clusters(items)
    clusters: dict[Any, list[dict[str, Any]]] = {}
    for it in items:
        clusters.setdefault(it["cluster"], []).append(it)
    for members in clusters.values():
        said = {it["raiser"] for it in members} - {None}
        printed = {p for it in members for p in it["pages"]}
        first = min(printed, key=order.index)
        if len(said) > 1:
            earliest = min(said, key=order.index)
            if members[0]["key"][1] == "after" or printed <= set(d.pair_of(order, earliest)):
                first = earliest
        for it in members:
            it["assigned"] = first
    groups: dict[tuple[str, bool], list[dict[str, Any]]] = {}
    for it in items:
        it["ref"]["pages"] = it["pages"]
        groups.setdefault((it["assigned"], it["decided"]), []).append(it)

    with d.writing(store) as w:
        for (assigned, is_decided), members in groups.items():
            group_id = f"DG{cycle}{'x' if is_decided else ''}_{assigned}"
            same: dict[tuple, list[str]] = {}
            for it in members:
                if it["key"] is not None and it["key"][1] != "after":
                    same.setdefault(it["key"], []).append(it["ref"]["doubt_id"])
            w.save("doubt_group", group_id, {
                "doubt_group_id": group_id, "assigned_page_id": assigned,
                "source_refs": [it["ref"] for it in members],
                "status": GROUP_DECIDED if is_decided else GROUP_WAITING, "cycle": cycle,
                "same_place": [ids for ids in same.values() if len(ids) > 1],
            }, "merge")


def waiting_groups(store: Any, cycle: int) -> list[dict[str, Any]]:
    groups = [g for g in d.adopted(store, "doubt_group").values()
              if g["cycle"] == cycle and g["status"] == GROUP_WAITING]
    pages = d.page_ids(store)
    return sorted(groups, key=lambda g: pages.index(g["assigned_page_id"]))


def review_order_id(cycle: int, second: bool, page_id: str) -> str:
    return f"rv{cycle}{'b' if second else 'a'}_{page_id}"


def decisions_of(store: Any, order_id: str) -> dict[str, Any]:
    """这张复看单收下的结论：疑问号 → 结论成果记录。"""
    out: dict[str, Any] = {}
    for rec in store.list_adopted_artifacts(artifact_kind="reading_review").values():
        if rec.source_order_id == order_id:
            for did in rec.content["doubt_ids"]:
                out[did] = rec
    return out


def overruled(store: Any, order_ids: list[str]) -> bool:
    """这几张对校单提的疑问，有没有对着原图复看以后没有照它办的：维持原样、仍拿不准、没落上、没收到结论。有，那次看图就信不过。"""
    said = {ref["doubt_id"] for g in d.adopted(store, "doubt_group").values() for ref in g["source_refs"]
            if ref["ref_kind"] == "finding_record" and ref["order_id"] in order_ids}
    return bool(said) and any(said.intersection(r["doubt_ids"]) and r["status"] in ("维持", "没落上", "没收到结论", UNSURE)
                              for r in d.adopted(store, "apply_record").values())


def review_actions(store: Any, dispatcher: Any, cycle: int) -> tuple[list[tuple[str, str]], bool]:
    """这一轮复看还缺派哪些单；第二个值是“这一轮的单子全有了交代”。"""
    groups = waiting_groups(store, cycle)
    first_done = True
    missing: list[tuple[str, str]] = []
    for g in groups:
        order_id = review_order_id(cycle, False, g["assigned_page_id"])
        status = d.order_status(store, order_id)
        if status is None:
            missing.append((f"review{cycle}a", g["assigned_page_id"]))
        elif status not in TERMINAL_ORDER_STATUSES:
            first_done = False
    if missing:
        return missing, False
    if not first_done:
        return [], False
    if store.get_reading_review_second_model() is None:
        return [], True
    all_done = True
    for g in groups:
        page = g["assigned_page_id"]
        if not _unsure_refs(store, cycle, g):
            continue
        status = d.order_status(store, review_order_id(cycle, True, page))
        if status is None:
            missing.append((f"review{cycle}b", page))
        elif status not in TERMINAL_ORDER_STATUSES:
            all_done = False
    return missing, not missing and all_done


def _unsure_refs(store: Any, cycle: int, group: dict[str, Any]) -> list[dict[str, Any]]:
    """第一次没看准的疑问；第二次只带它们。"""
    first = decisions_of(store, review_order_id(cycle, False, group["assigned_page_id"]))
    return [r for r in group["source_refs"]
            if r["doubt_id"] in first and first[r["doubt_id"]].content["action"] == UNSURE]


def review_zoom_images(store: Any, config: PageImageConfig, page_id: str) -> list[dict[str, Any]]:
    """疑问所在页的高清图，上下两张略有重叠，从原件直接裁。

    裁过的照存着的用，只核和登记的校验值一不一样，不重裁来比：清晰度、重叠多少的默认值以后改了，旧图还是当初那张。
    框也照那张图实际盖住多少写，不照现在的默认。
    """
    manifest = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest").content
    page = next(p for p in manifest["pages"] if p["page_id"] == page_id)
    registered, pdf, out = {o.original_id for o in store.list_originals()}, None, []
    for suffix in ("a", "b"):
        image_id, part = f"rz_{page_id}_{suffix}", 0.5 + config.review_zoom_overlap / 2
        if image_id in registered:
            try:
                width, height = png_dimensions(store.read_original_bytes(image_id))
            except (StorageError, OSError, ValueError) as exc:
                raise PdfRenderError(f"第 {page_id} 页放大图丢了或坏了：{exc}") from exc
            covers = height * page["width_px"] / (width * page["height_px"])  # 左右总是裁满的，高就看得出盖住几成
            part = part if abs(covers - part) < 0.002 else min(round(covers, 4), 1.0)
        box = [0.0, 0.0, 1.0, part] if suffix == "a" else [0.0, round(1.0 - part, 6), 1.0, 1.0]
        if image_id not in registered:
            pdf = pdf or store.read_original_bytes(manifest["original_id"])
            store.add_original(image_id, f"{image_id}.png", crop_page(pdf, page["source_page_no"], box, config).png_bytes)
        out.append({"page_id": page_id, "image": image_id, "box": box})
    return out


def _seam_view(draft: d.Draft, seam: dict[str, Any]) -> dict[str, Any]:
    """给复看看的一道骑缝：两头印着什么字、现在在底本的哪一段里。没接上的，两头的段号认得出才给。"""
    out = {k: seam[k] for k in ("seam_id", "prev_page_id", "next_page_id", "join_mode", "applied")}
    out |= {"role": seam["prev_role"], "prev_words": seam["prev_tail"], "next_words": seam["next_head"]}
    if seam["applied"]:
        home = next((s for s in draft.order if seam["prev_page_id"] in draft.pages_of(s)
                     and any(j["seam_id"] == seam["seam_id"] for j in draft.segments[s]["seam_joins"])), None)
        return out | ({"unit_id": home} if home else {})
    if seam["unapplied_reason"] == NOT_COPIED:
        return out | {"note": "另一头那一页还没有抄，这一处现在不用管"}
    return out | {k: v for k, v in zip(("prev_unit_id", "next_unit_id"), d.seam_ends(draft, seam)) if v}


def _note_for(draft: d.Draft, info: dict[str, Any], seams: dict[str, dict[str, Any]]) -> str:
    """疑问照原话给，这里另写程序核得出的两样：说的那道骑缝现在怎样、引的话底本里有没有。"""
    said = []
    seam = seams.get(info.get("seam_id") or "")
    if seam is not None and not seam["applied"] and seam["unapplied_reason"] != NOT_COPIED:
        view = _seam_view(draft, seam)
        ends = [view.get("prev_unit_id"), view.get("next_unit_id")]
        said.append(f"接续观察说 {seam['prev_page_id']} 的“{seam['prev_tail']}”接到 {seam['next_page_id']} 的“{seam['next_head']}”，"
                    f"接法是{seam['join_mode']}；底本里现在是分开的两段，还没有接。" + (
                        f"照这几个字看，前一段是 {ends[0]}，后一段是 {ends[1]}。" if all(ends) else "两头各是哪一段程序认不准，请对着原图认。")
                    + "该接的用“改接续”，填 target_unit_id（前一段）、merge_next_unit_id（后一段）和 new_join_mode；不该接的选“维持”。")
    if info["quote"] and draft.active(info["segment_id"] or ""):
        times = draft.segments[info["segment_id"]]["text"].count(info["quote"])
        if times != 1:
            said.append(f"疑问里引的这句话，底本的 {info['segment_id']} 里" + (
                "没有，可能是提疑问的人自己抄错了：请看 draft_segments 里这一段现在到底怎么写，本来就和原图一样的选“维持”。" if not times
                else f"出现了 {times} 次。"))
    return "".join(said)


def dispatch_review(store: Any, dispatcher: Any, config: PageImageConfig, cycle: int, second: bool,
                    page_id: str, round_no: int, desk: d.Desk) -> None:
    group = next(g for g in waiting_groups(store, cycle) if g["assigned_page_id"] == page_id)
    refs = _unsure_refs(store, cycle, group) if second else group["source_refs"]
    draft = desk.draft
    pair = d.pair_of(draft.pages, page_id)
    units = []
    seam_of = {s["seam_id"]: s for s in desk.seams}
    for ref in refs:
        info = resolve_ref(store, ref)
        payload = {k: info.get(k) for k in ("issue", "segment_id", "quote", "position", "evidence", "seam_id")}
        payload["note"] = _note_for(draft, info, seam_of)
        units.append(WorkUnit(ref["doubt_id"], {k: v for k, v in payload.items() if v}))
    # 整页仍给本页与后一页；跨过整页范围的疑问也保留所有高清依据。
    zoom_pages = sorted({p for r in refs for p in r["pages"]}, key=draft.pages.index)
    seams = [
        _seam_view(draft, s) for s in desk.seams
        if s["prev_page_id"] in pair or s["next_page_id"] in pair
    ]
    # 复看并段添的缝没有骑缝单，也照给，后一次复看才能指明要拆哪一道
    beyond = desk.later_material(page_id)
    shown = draft.on_pages([*pair, *desk.later(page_id)])
    listed = {s["seam_id"] for s in seams}
    for sid in shown:
        body = draft.body(sid)
        for k, joint in enumerate(body.seams):
            if joint.seam_id.startswith(d.MERGE_SEAM_PREFIX) and joint.seam_id not in listed:
                seams.append({"seam_id": joint.seam_id, "prev_page_id": body.pieces[k].units[-1].page_id,
                              "next_page_id": body.pieces[k + 1].units[0].page_id,
                              "join_mode": joint.join_mode, "applied": True, "unit_id": sid})
    aside = desk.skipped_on(pair)
    zooms = [img for p in zoom_pages for img in review_zoom_images(store, config, p)]
    dispatcher.create_work_order(
        order_id=review_order_id(cycle, second, page_id),
        round_no=round_no,
        process_name="reading_review",
        units=units,
        max_cost_micros=100_000,
        model_slot="reading_review_second" if second else None,
        step_materials={"step1": {
            "page_images": [desk.images[p] for p in pair],
            "is_last_page": len(pair) == 1,
            **beyond, **desk.notes,
            "zoom_images": zooms,
            "draft_segments": draft.view(shown),
            "seams": seams,
            "skipped_blocks": desk.skipped_view(pair),
        }},
        # 结论可以指到这几页以外的段（通书说的远处关系），落笔要核它没换过版，所以段记全
        **d.basis([*(desk.images[p] for p in pair), *(p["image"] for p in beyond.get("later_pages", [])), *(z["image"] for z in zooms)], segment=draft.order,
                  seam=[s["seam_id"] for s in seams], skipped_block=aside),
    )
