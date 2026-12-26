"""读页的最后一步：交出原文底本。

交之前照应办页单逐页核对，从存下的原件重新核页图；核过以后把取的每一样钉在同一版的版本号上。
后面的翻译只按这份快照读，底本后来换版也不混着给。
"""

from __future__ import annotations

import re
import textwrap
from typing import Any

from . import d_doubts as doubts_mod
from . import d_draft as d
from . import d_phase
from .config import PageImageConfig
from .models import GAP_MARKER_RE, NOTE_MARKER_RE
from .page_images import verify_page_images
from .segment_body import SegmentBody

_KINDS = (
    ("skipped_block_versions", "skipped_block"),
    ("gap_versions", "gap"),
    ("seam_versions", "seam"),
    ("boundary_status_versions", "boundary_status"),
    ("page_progress_versions", "page_progress"),
    ("apply_record_versions", "apply_record"),
    ("doubt_group_versions", "doubt_group"),
    ("program_doubt_versions", "program_doubt"),
)


NOT_ASKED = "没委托"  # 读者没有委托办的页：不是没办成，成品里照实写明
_NOT_SETTLED = ("没落上", "没收到结论", doubts_mod.UNSURE)
_PROOFREAD_DONE = ("没发现疑问", "有疑问", "复看后仍拿不准")


def check_draft(store: Any, config: PageImageConfig, pages: tuple[str, ...] | None = None) -> None:
    """每页要么有段，要么写明为什么没有；抄出来的每一块正好在一段里或在略过的里。过不了点名哪一页。

    pages：试读只核这一趟的责任页；不给就核全书。
    """
    manifest = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest").content
    problems = verify_page_images(store, b"", manifest, config, re_render=True if pages is None else pages)
    if problems:
        raise d.DraftCheckError("页图核对不过：" + "；".join(problems))

    draft = d.Draft(store)
    transcripts = d.transcripts(store)
    draft.check(transcripts, d.skipped_refs(store))
    # 读者把一页上的段都删去了的，那一页说得清去处
    pages_with_segments = {p for sid in [*draft.order, *d.dropped_by_reader(store)] for p in draft.pages_of(sid)}
    progress = d.adopted(store, "page_progress")
    for pid in draft.pages if pages is None else pages:
        state = progress.get(pid)
        if state is None:
            raise d.DraftCheckError(f"第 {pid} 页说不清去处：没有办理记录")
        if pid not in transcripts:
            if state["page_content_kind"] not in ("挂账", NOT_ASKED):
                raise d.DraftCheckError(f"第 {pid} 页说不清去处：没有照录，也没记挂账")
            continue
        if pid not in pages_with_segments and state["page_content_kind"] not in ("空白", "只有略过内容"):
            raise d.DraftCheckError(f"第 {pid} 页说不清去处：一段也没有，页面记的是 {state['page_content_kind']}")


def deliver(store: Any, config: PageImageConfig) -> int:
    """核对后钉下一份快照，交回它的版本号。内容没变就沿用上一份。没委托的页先写明，才谈得上每页都有去处。"""
    phase = d_phase.current(store)
    with d.writing(store) as w:
        progress = d.adopted(store, "page_progress")
        for pid in d.page_ids(store):
            if phase.kind != d_phase.WHOLE and pid not in progress:
                w.save("page_progress", pid, {
                    "page_id": pid, "transcribe_state": NOT_ASKED, "page_content_kind": NOT_ASKED,
                    "proofread_state": NOT_ASKED, "handling_count": 0, "recheck_done": False}, "deliver")
    check_draft(store, config)
    return _pin(store, d.BOOK_ID, phase)


def deliver_trial(store: Any, config: PageImageConfig, phase: d_phase.Phase) -> int:
    """试读办完：只核这一趟的页，钉一份给读者看、也给正式读页比对用的底本。它不是交给翻译的底本。"""
    check_draft(store, config, phase.pages)
    return _pin(store, f"trial{phase.number}", phase)


def pinned_now(w: d.Writer, name: str) -> dict[str, Any]:
    """在调用者的事务里，把现在采用的各样钉成一份底本快照的内容。"""
    def pinned(kind: str) -> dict[str, int]:
        rows = w.conn.execute(
            "SELECT artifact_id, version_id FROM adopted_versions WHERE artifact_kind = ?", (kind,)
        ).fetchall()
        return {r["artifact_id"]: int(r["version_id"]) for r in rows}

    segments = pinned("segment")
    order_version = pinned("segment_order")[d.BOOK_ID]
    order = w.store.get_artifact_by_version_id(order_version).content["segment_ids"]
    content: dict[str, Any] = {
        "snapshot_id": name,
        "manifest_version_id": pinned("page_manifest")[d.BOOK_ID],
        "segment_order_version_id": order_version,
        "segment_versions": {s: segments[s] for s in order},
    }
    for key, kind in _KINDS:
        content[key] = pinned(kind)
    return content


def _pin(store: Any, name: str, phase: d_phase.Phase) -> int:
    with d.writing(store) as w:
        content = pinned_now(w, name)
        previous = store.get_adopted_artifact(name, artifact_kind="draft_snapshot")
        version = previous.version_id if previous is not None and previous.content == content \
            else w.save("draft_snapshot", name, content, "deliver")
        d_phase.update_phase(w, phase, result_version_id=version)
        return version


def read_snapshot(store: Any, snapshot_version_id: int | None = None) -> dict[str, Any]:
    """E 取底本：照快照钉住的版本读，不看现在采用的是哪一版。默认取最近一次交出的。"""
    if snapshot_version_id is None:
        rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="draft_snapshot")
    else:
        rec = store.get_artifact_by_version_id(snapshot_version_id)
    if rec is None or rec.artifact_kind != "draft_snapshot":
        raise d.DraftCheckError("还没有交出底本")
    snap = rec.content

    pinned = store.get_artifacts_by_version_ids([
        snap["manifest_version_id"], snap["segment_order_version_id"], *snap["segment_versions"].values(),
        *(v for key, _ in _KINDS for v in snap[key].values())])

    def load(versions: dict[str, int]) -> dict[str, Any]:
        return {k: pinned.get(v).content for k, v in sorted(versions.items())}

    manifest = pinned.get(snap["manifest_version_id"]).content
    # 试读的底本只管试读那几页，别的页还没有办理记录
    book_pages = [p["page_id"] for p in manifest["pages"]]
    pages = [p["page_id"] for p in manifest["pages"] if p["page_id"] in snap["page_progress_versions"]]
    segments = []
    gap_ids: set[str] = set()
    unpaired: list[dict[str, str]] = []
    order = pinned.get(snap["segment_order_version_id"]).content["segment_ids"]
    for sid in order:
        version = pinned.get(snap["segment_versions"][sid])
        c = version.content
        body = SegmentBody.from_content(c)
        gap_ids.update(GAP_MARKER_RE.findall(c["text"]))
        unpaired += [{"segment_id": sid, "printed_note_no": n} for n in NOTE_MARKER_RE.findall(c["text"])
                     if n not in snap["segment_versions"]]
        item = {
            "segment_id": sid, "version_no": version.version_no, "version_id": version.version_id,
            "role": c["role"], "text": c["text"], "belongs_to": c["belongs_to"], "note_no": c["note_no"],
            "pages": list(body.pages(book_pages)), "derived_from": c["derived_from"],
        }
        if c["role"] == "图":
            item.update(figure_page_id=c["figure_page_id"], figure_box=c["figure_box"])
        segments.append(item)

    gaps = load(snap["gap_versions"])
    records = load(snap["apply_record_versions"])
    progress = load(snap["page_progress_versions"])
    groups = load(snap["doubt_group_versions"])
    settled = {x for r in records.values() for x in r["doubt_ids"]}
    settled |= {r["doubt_id"] for g in groups.values() if g["status"] == doubts_mod.GROUP_DECIDED
                for r in g["source_refs"]}
    programs = load(snap["program_doubt_versions"])
    # 疑问号 → 原话和印在哪几页，翻译那一段不必自己去翻归并记录
    words = {
        ref["doubt_id"]: {"doubt_id": ref["doubt_id"], **doubts_mod.resolve_ref(store, ref), "pages": ref["pages"]}
        for g in groups.values() for ref in g["source_refs"]
    }

    def outcomes(*statuses: str) -> list[dict[str, Any]]:
        out = []
        for r in records.values():
            if r["status"] in statuses:
                decision = store.get_artifact_by_version_id(r["decision_version_id"]) if r["decision_version_id"] else None
                out.append({**r, "doubts": [words[x] for x in r["doubt_ids"]],
                            "decision": decision.content if decision else None})
        return out

    unsettled = {x for r in records.values() if r["status"] in _NOT_SETTLED for x in r["doubt_ids"]}
    unreviewed = [c for c in programs.values() if c["doubt_id"] not in settled]
    unsettled.update(c["doubt_id"] for c in unreviewed)
    boundaries = load(snap["boundary_status_versions"])
    seams = load(snap["seam_versions"])
    return {
        "snapshot_version_id": rec.version_id,
        "pages": [p for p in manifest["pages"] if p["page_id"] in snap["page_progress_versions"]],
        "original_id": manifest["original_id"],
        "segments": segments,
        "skipped_blocks": list(load(snap["skipped_block_versions"]).values()),
        "gaps": [gaps[g] for g in sorted(gap_ids)],
        # 没抄出来的页，交付以后读者自己补了段的，不再算没抄出来（没对校照旧列着）
        "pending_pages": [p for p in pages if progress[p]["page_content_kind"] == "挂账" and p not in {q for s in segments for q in s["pages"]}],
        "failed_conclusions": outcomes("没落上", "没收到结论"),
        "unsure": outcomes(doubts_mod.UNSURE),
        "unpaired_notes": unpaired,
        "unclear_belongs": [c for c in programs.values()
                            if c["source_kind"] in d.BELONGS_DOUBTS and c["doubt_id"] in unsettled],
        # 缝书和落笔时起的、到交件时仍没经过复看的疑问（补查以后新冒出来的照实列在这里）
        "unreviewed_doubts": unreviewed,
        "seams": seams,
        # 没接上的骑缝里复看没有了结的：骑缝号 → 落得怎样
        "seam_outcomes": doubts_mod.seam_outcomes(seams, groups.values(), records.values(), words),
        "boundaries": boundaries,
        # 没有人对着底本查过的页界：前一页没对校成，或者后一页没抄出来，前一页对校过也不算
        "unchecked_boundaries": [
            f"{p}_{q}" for p, q in zip(book_pages, book_pages[1:]) if p in progress and q in progress
            and progress[p]["page_content_kind"] != NOT_ASKED != progress[q]["page_content_kind"]
            and (progress[p]["proofread_state"] not in _PROOFREAD_DONE or progress[q]["page_content_kind"] == "挂账")
        ],
        "page_progress": progress,
    }


def _plainly(words: str, segments: dict[str, dict[str, Any]]) -> str:
    """疑问和原因的原话是写给办书的人看的，带着程序自己的号；给读者看以前换成页号和那一段开头的几个字。"""
    def segment(m: re.Match[str]) -> str:
        text = NOTE_MARKER_RE.sub("", GAP_MARKER_RE.sub("", segments[m.group(1)]["text"])) if m.group(1) in segments else ""
        return f"“{textwrap.shorten(text, 24, placeholder='…')}”那一段" if text.strip() else "那一段"

    words = re.sub(r"\[\[注:(U\d+)\]\]", "注号", words)
    words = re.sub(r"(?:段号?\s*)?(?<![A-Za-z0-9])(U\d{3,})(?![0-9])\s*(?:那一段|这一段|段)?", segment, words)
    words = re.sub(r"(?:第\s*)?(?<![A-Za-z0-9])p(\d+)(?![A-Za-z0-9])\s*页?\s*", r"第 \1 页", words)
    words = re.sub(r"(?<=[\u4e00-\u9fff，。；：、“”）]) (?=第 \d)", "", words)
    words = re.sub(r"[（(]?骑缝\s*[SR]\d+[\w]*[）)]?\s*|[（(]?(?<![A-Za-z0-9])Q\d+(?![0-9])[）)]?\s*", "", words)
    return words.replace("draft_segments", "底本").replace("skipped_blocks", "略过的内容")


def open_questions(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """底本里字认得、关系或文字却没有着落的地方，一处一条，照原书次序；给正式报价和“关于这个中文版”如实列出来。

    认不出的字（缺口）、没抄出来的页、没对校的页另有各自的单子，这里不重列。
    交付以后读者已经改过原文、并过拆过的段（reader_settled，由 r_state 接上），先前那些疑问不再列。
    """
    settled = snapshot.get("reader_settled", {"segments": [], "joined": []})
    here = {s["segment_id"]: s for s in snapshot["segments"]}
    pages = [p["page_id"] for p in snapshot["pages"]]
    number = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    found: dict[str, dict[str, Any]] = {}

    def add(key: str, where: list[str], segment_id: str | None, what: str, why: str) -> None:
        if segment_id in settled["segments"] or (segment_id is None and where in settled["joined"]):
            return
        found[key] = {"pages": where, "segment_id": segment_id if segment_id in here else None,
                      "what": _plainly(what, here), "why": _plainly(why, here)}

    # 接续另说：不管原来几条疑问怎样写，一道缝只列一条，照两头印着的字说
    def add_seam(seam_id: str, why: str) -> None:
        seam = snapshot["seams"][seam_id]
        ends = [(seam["prev_page_id"], seam["prev_role"], "末", seam["prev_tail"]), (seam["next_page_id"], seam["next_role"], "首", seam["next_head"])]
        said = [f"第 {number.get(page, page[1:])} 页" + (at if role == "正文" else f"的{role}{'末尾' if at == '末' else '开头'}")
                + f"“{textwrap.shorten(words, 60, placeholder='……')}”" for page, role, at, words in ends]
        add(seam_id, [seam["prev_page_id"], seam["next_page_id"]], None, f"{said[0]}和{said[1]}看来是接着的，没有接上", why)

    for seam_id, status in snapshot["seam_outcomes"].items():
        add_seam(seam_id, {doubts_mod.UNSURE: "对着原图看过，接不接仍拿不准", "没收到结论": "复看没有办成"}.get(status, "看过原图，说该接，却没能接上"))
    for rows in (snapshot["unsure"], snapshot["failed_conclusions"]):
        for record in rows:
            for q in record["doubts"]:
                if q["source"] == "gap" or doubts_mod.seam_of(q) in snapshot["seams"]:
                    continue
                why = {doubts_mod.UNSURE: "对着原图复看以后仍拿不准", "没收到结论": "复看没有办成"}.get(
                    record["status"], f"复看有了结论，却没能改上：{record['reason']}")
                if record["status"] == "没落上" and q["quote"] and q["segment_id"] in here and q["quote"] not in here[q["segment_id"]]["text"]:
                    why = "说有错的那几个字，底本里并没有，多半是看错了，所以没有改"
                add(q["doubt_id"], q["pages"], q["segment_id"], q["issue"], why)
    for q in snapshot["unreviewed_doubts"]:
        if q["source_kind"] == "gap":
            continue
        if (seam_id := doubts_mod.seam_of(q)) in snapshot["seams"]:
            if not snapshot["seams"][seam_id]["applied"] and seam_id not in snapshot["seam_outcomes"]:
                add_seam(seam_id, "最后才发现，没有再复看")
            continue
        add(q["doubt_id"], q.get("pages") or [q["page_id"]], q.get("segment_id"), q["issue"], "补查以后才发现，没有再复看")
    where = {s["segment_id"]: s["pages"] for s in snapshot["segments"]}
    told = {(x["segment_id"], n) for x in found.values() for n in re.findall(r"注号 (\S+?)[：\s]", x["what"])}
    for mark in snapshot["unpaired_notes"]:
        sid, number = mark["segment_id"], mark["printed_note_no"]
        if (sid, number) not in told:  # 读者动过这一段、注号仍没配上的，照样是没有着落
            found[f"{sid} {number}"] = {"pages": where[sid], "segment_id": sid, "what": f"注号 {number} 没有配上原注",
                                        "why": "原书这一页没有找到它的注"}
    return sorted(found.values(), key=lambda x: min((pages.index(p) for p in x["pages"] if p in pages), default=0))


def open_page(store: Any, page_id: str) -> bytes:
    """照固定页号打开原页图；一段也没有的页也打得开。"""
    for p in d.manifest_pages(store):
        if p["page_id"] == page_id:
            return store.read_original_bytes(p["page_image_original_id"])
    raise KeyError(page_id)
