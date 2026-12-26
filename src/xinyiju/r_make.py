"""改书以后的各版网页：接着原来的制作入口出新的一版、照旧依据重做丢了的一版、退回到某一版。

- 出不出得了，出到哪一步，都从库里现算。断在落笔和制作之间、暂存以后、发布中，重开都只补缺的那一次，同号只一份。
- 每次制作都存了完整依据（web_basis）。缺少记录即拒绝重做。
- 退回是一个新动作：整批换回那一版用的各样版本，另出新的一版。后来的版本、花过的钱、说不清的、没办成的次数都留着。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from typing import Any, Callable

from . import commission as cm
from . import d_draft as d
from . import e_publish, e_state, e_store, edition, front_desk, quote, r_state
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .d_deliver import read_snapshot
from .r_edit import Done, Outdated, _check_ready, labels, to_reader
from .r_state import GUIDE, NAME, NOTE, SOURCE, TITLE, WORDS


class NoBasis(RuntimeError):
    """这一版没有完整的依据，重做不了，也退不回去。"""


# --- 出新的一版 ---


def make(store: Any, *, confirm: str | None = None, page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
         fault_hook: Callable[[str], None] | None = None) -> e_publish.WebResult | None:
    """书改过、网页还没跟上的，补出一版；上一次做到一半的，先接着做完。都不缺、文件也还好好的就交回空，不多出。"""
    made = None
    request = e_store.current_web_request(store)
    if request is not None and e_store.web_request_state(store, request)[0] in e_publish._PENDING:
        # 没制完就又改过书、或者换了程序续不了的，那一次不用了，直接出现在这一版
        made = _web(store, e_publish.outgrown_request(store), confirm, page_config, fault_hook)
    using = e_publish.in_use(store)
    broken = made is None and using is not None and e_store.fault_of(store, using) is not None
    if r_state.waiting(store) or broken:  # 现在用的那一版坏了、丢了，也从这里另号修，坏的不动
        made = _web(store, True, confirm, page_config, fault_hook)
    return made


def _web(store: Any, new: bool, confirm: str | None, page_config: PageImageConfig, fault_hook: Any) -> e_publish.WebResult:
    """没办成的地方，出上一版时读者已经点过头的，不再问第二遍；多出来新的才问。"""
    def go(code: str | None) -> e_publish.WebResult:
        return e_publish.make_web(store, new=new, confirm=code, page_config=page_config, fault_hook=fault_hook)

    try:
        return go(confirm)
    except e_publish.NeedsConfirmation as asked:
        known = _confirmed(store)
        if any(_plain(x) not in known for items in asked.missing.values() for x in items):
            raise
        return go(asked.token)


def _plain(item: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in item.items() if k != "reasons"}, ensure_ascii=False, sort_keys=True)


def _confirmed(store: Any) -> set[str]:
    """最新一版正常制作的网页里照实写着的那些没办成的（排除另号恢复的旧版）。"""
    done = r_state.published(store)
    primary = [r for r in done if not _restored_from(r_state.basis_of(store, r["production_id"]))]
    last = (primary or done)[-1]
    try:
        missing = basis_for(store, last)["basis"]["没办成的"]
    except NoBasis:
        return set()
    return {_plain(x) for items in missing.values() for x in items}


# --- 一版的完整依据 ---


def basis_for(store: Any, record: dict[str, Any]) -> dict[str, Any]:
    """只用制作时与请求一起保存的记录，缺证不反推。"""
    saved = r_state.basis_of(store, record["production_id"])
    if saved is None:
        raise NoBasis(f"{record['web_version']} 没有存下完整的依据，不能恢复或退回。现有网页和书稿未动。")
    if not e_publish.can_lay(saved["basis"]):
        raise NoBasis("不支持的阅读版格式，不能恢复或退回")
    return saved


def _config(saved: dict[str, Any]) -> PageImageConfig:
    """严格按所选版保存的配置恢复。"""
    return PageImageConfig(**saved)


def _record(store: Any, web_version: str) -> dict[str, Any]:
    record = d.adopted(store, "web_version").get(web_version)
    if record is None or record["state"] != "已发布":
        raise ValueError(f"没有出过 {web_version} 这一版")
    return record


def _restored_from(basis: dict[str, Any] | None) -> str:
    if not basis:
        return ""
    info = basis.get("basis", {}).get("恢复自")
    return str(info.get("web_version") or "") if isinstance(info, dict) else ""


def _check_basis_complete(store: Any, web_version: str, basis: dict[str, Any]) -> None:
    """核对恢复该历史版所需的底本、各段译文、注、导读与原件是否全部完整存在；缺什么明说什么。"""
    missing: list[str] = []
    try:
        draft = read_snapshot(store, basis["draft_version_id"])
    except Exception as exc:  # noqa: BLE001
        raise NoBasis(f"{web_version} 缺少底本版本 {basis['draft_version_id']}，无法按原依据恢复：{exc}") from exc
    needed_trans = {
        int(s["translation_version_id"])
        for s in basis["states"].values()
        if s.get("translation_version_id") is not None
    }
    if needed_trans:
        found = store.get_artifacts_by_version_ids(needed_trans)
        if lost_t := sorted(needed_trans - set(found)):
            missing.append(f"译文版本 {lost_t}")
    for note_id, ver_id in basis["basis"].get("注", ()):
        if ver_id is not None and ver_id not in store.get_artifacts_by_version_ids([ver_id]):
            missing.append(f"AI 注 {note_id}（版本 {ver_id}）")
    guide_ver = basis["basis"].get("导读")
    if isinstance(guide_ver, int) and guide_ver not in store.get_artifacts_by_version_ids([guide_ver]):
        missing.append(f"导读（版本 {guide_ver}）")
    orig_ids = {p["page_image_original_id"] for p in draft.get("pages", []) if p.get("page_image_original_id")}
    needs_pdf = any(
        s.get("role") == "图" and basis["figures"].get(s["segment_id"]) != "整页"
        for s in draft.get("segments", [])
    )
    if needs_pdf and draft.get("original_id"):
        try:
            store.read_original_bytes(draft["original_id"])
        except Exception:  # noqa: BLE001
            missing.append(f"原件 {draft['original_id']}")
    for oid in sorted(orig_ids):
        try:
            store.read_original_bytes(oid)
        except Exception:  # noqa: BLE001
            missing.append(f"原页图 {oid}")
    if missing:
        raise NoBasis(f"{web_version} 的历史依据不完整，缺少：{'、'.join(missing)}。不能拿当前书稿冒充历史版本")


def _next_production_id(store: Any) -> str:
    used = {r["production_id"] for r in e_store.web_requests(store)}
    used |= {r["production_id"] for r in d.adopted(store, "web_version").values()}
    used |= set(d.adopted(store, r_state.WEB_BASIS))
    number = len(used) + 1
    while f"M{number:04d}" in used:
        number += 1
    return f"M{number:04d}"


def history(store: Any) -> list[dict[str, Any]]:
    """出过的各版，照先后：在不在、是不是另号恢复出来的、有没有完整依据、比前一版多了哪些改动。"""
    actions, out, at = r_state.read(store).actions, [], 0
    published = r_state.published(store)
    restored_map: dict[str, list[str]] = {}
    bases = {r["production_id"]: r_state.basis_of(store, r["production_id"]) for r in published}
    for record in published:
        if src := _restored_from(bases[record["production_id"]]):
            restored_map.setdefault(src, []).append(record["web_version"])
    for record in published:
        basis = bases[record["production_id"]]
        restored_from = _restored_from(basis)
        exists = (e_store.web_dir(store) / record["web_version"] / e_publish.WEB_ENTRY_FILE).is_file()
        can_restore, basis_error = False, ""
        if not exists:
            try:
                resolved = basis_for(store, record)
                _check_basis_complete(store, record["web_version"], resolved)
                can_restore = True
            except NoBasis as exc:
                basis_error = str(exc)
        number = basis["revision"] if basis else 0
        if restored_from:
            changes = [f"照 {restored_from} 原依据另号恢复"]
            back_to = ""
        else:
            changes = [f"第 {a['number']} 个动作：{a['what']}" for a in actions[at:number] if a["changes"]]
            back_to = actions[number - 1]["back_to"] if number else ""
            at = number
        out.append({
            "version": record["web_version"], "production": record["production_id"], "action": number,
            "exists": exists, "changes": changes, "back_to": back_to,
            "restored_from": restored_from, "restored_as": restored_map.get(record["web_version"], []),
            "can_restore": can_restore, "basis_error": basis_error})
    return out


def restore(store: Any, web_version: str, *, fault_hook: Callable[[str], None] | None = None) -> e_publish.WebResult | None:
    """历史网页核查与丢失恢复：
    - 目录仍在：逐字节核查完整性，完好则不动并交回 None；损坏则报错不动。
    - 目录丢失：按对应历史版本的真实依据重建，校验一致后分配新制作号与新版号另号恢复，保留历史关联、现稿、读者改定、后续版本与全部账目；
      依据不完整时明确拒绝并说明缺少什么，绝不拿当前书稿冒充。
    """
    with e_store.making(store):
        return _restore(store, web_version, fault_hook)


def _restore(store: Any, web_version: str, fault_hook: Callable[[str], None] | None) -> e_publish.WebResult | None:
    record = _record(store, web_version)
    if (e_store.web_dir(store) / web_version).exists() and e_store.fault_of(store, record) is None:
        return None  # 还在、又好好的，不用另做；坏了的一个字节不动，往下照原来的依据另号做一份
    request = e_store.current_web_request(store)
    if request is not None and e_store.web_request_state(store, request)[0] in e_publish._PENDING:
        raise e_publish.WebPending(request["production_id"], f"恢复历史网页 {web_version}")
    basis = basis_for(store, record)
    _check_basis_complete(store, web_version, basis)
    files = e_publish.rebuild(store, basis, _config(basis["page_config"]))
    staged = e_store.stage_web(store, files)
    with e_publish._clearing(store, staged):
        if e_store._digests(staged) != record["files"]:
            raise NoBasis(f"{web_version} 的依据都在，可是网页的做法后来换过，做不出一模一样的。要这一版的内容，请退回到它，另出新的一版")
        new_pid = _next_production_id(store)
        restored_basis = {
            **basis,
            "production_id": new_pid,
            "basis": {**basis["basis"], "恢复自": {"web_version": web_version, "production_id": record["production_id"]}},
        }
        with d.writing(store) as w:
            w.save(r_state.WEB_BASIS, new_pid, restored_basis, "web_restored")
        new_version = e_store.publish_web(
            store, staged, production_id=new_pid, snapshot_version_id=record["snapshot_version_id"],
            segments=record["segments"], figures=record["figures"], fault_hook=fault_hook)
    return e_publish.WebResult(new_version, e_store.web_dir(store) / new_version / e_publish.WEB_ENTRY_FILE, new_pid, True)


# --- 退回到某一版 ---


def back_offer(store: Any, web_version: str) -> dict[str, Any]:
    """退回去会变些什么。读者改定的单列一份；照码确认才退。"""
    _check_ready(store)
    now, basis = edition.current(store), basis_for(store, _record(store, web_version))
    then = read_snapshot(store, basis["draft_version_id"])
    a, b = ({s["segment_id"]: s for s in snap["segments"]} for snap in (now.snapshot, then))
    versions = {v for s in now.states.values() if (v := s.translation_version_id)} | {
        v for s in basis["states"].values() if (v := s["translation_version_id"])}
    words = {v: r.content["translation"] for v, r in store.get_artifacts_by_version_ids(versions).items()}
    changes, protected = [], []

    def shown(segments: dict[str, Any], sid: str, version: int | None) -> dict[str, str] | None:
        if sid not in segments:
            return None
        texts = [segments[sid]["text"], words.get(version, "")]
        names = labels(texts, {k: s["note_no"] for k, s in segments.items()})
        return {"source": to_reader(texts[0], names), "words": to_reader(texts[1], names)}

    for sid in [*b, *(s for s in a if s not in b)]:
        mine = now.states[sid].translation_version_id if sid in a else None
        theirs = basis["states"][sid]["translation_version_id"] if sid in b else None
        if sid in a and sid in b and (a[sid]["version_id"], mine) == (b[sid]["version_id"], theirs):
            continue
        row = {"id": sid, "before": shown(a, sid, mine), "after": shown(b, sid, theirs)}
        changes.append(row)
        if touched := [x for x, k, m, t in ((SOURCE, "source", a.get(sid, {}).get("version_id"), b.get(sid, {}).get("version_id")),
                                            (WORDS, "words", mine, theirs)) if m != t and f"{x}:{sid}" in now.protected]:
            protected.append({"id": sid, "what": touched})
    moved = [s for s in b if s in a] != [s for s in a if s in b]
    others = []
    if basis["title"] != now.title:
        others.append(f"书名：{now.title} → {basis['title']}")
        protected += [{"id": TITLE, "what": [TITLE]}] if TITLE in now.protected else []
    table, had = quote.table(store) or quote._empty(), basis["pointers"].get("name_table", {}).get(d.BOOK_ID)
    then_table = store.get_artifact_by_version_id(had).content if had else quote._empty()
    old_names = {(n["source"], n["scope"]): n["translation"] for n in then_table["names"]}
    others += [f"译名“{n['source']}”：{n['translation']} → {old_names.get((n['source'], n['scope']), '（没有）')}"
               for n in table["names"] if old_names.get((n["source"], n["scope"])) != n["translation"]]
    protected += [{"id": n["source"], "what": [NAME]} for n in table["names"]
                  if old_names.get((n["source"], n["scope"])) != n["translation"] and f"{NAME}:{n['source']}|{n['scope']}" in now.protected]
    if moved:
        others.append("段的先后次序换回那一版的")
    for kind, side, name in (("ai_note", NOTE, "AI 注"), ("guide_text", GUIDE, "导读")):
        using = d.adopted(store, kind)
        for artifact_id, version in basis["pointers"].get(kind, {}).items():
            if cm.adopted_version(store, kind, artifact_id) != version:
                a_text, b_text = (_note_words(c) for c in (using[artifact_id], store.get_artifact_by_version_id(version).content))
                others.append(f"{name}{' ' + artifact_id if side == NOTE else ''}：{a_text} → {b_text}")
                if f"{side}:{artifact_id}" in now.protected:
                    protected.append({"id": artifact_id if side == NOTE else GUIDE, "what": [side]})
    figures = e_publish.figure_modes(store, now.snapshot)
    others += [f"图 {s} 的放法：{figures[s]} → {m}" for s, m in basis["figures"].items() if figures.get(s, m) != m]
    return {"to": web_version, "changes": changes, "protected": protected, "others": others,
            "token": cm.token_of({"单子": "回退", "书号": store.get_book_meta()["book_id"], "退到": web_version,
                                  "接在第几个动作后面": now.edits.number})}


def _note_words(content: dict[str, Any]) -> str:
    """一条注、一篇导读现在是什么字；不用的写明没有。"""
    text = " ".join(content["paragraphs"]) if "paragraphs" in content else content["text"] if content["state"] == r_state.NOTE_IN_USE else ""
    return (text if len(text) <= 60 else text[:60] + "……") or "（没有）"


def go_back(store: Any, web_version: str, token: str) -> Done:
    """照码退回去：那一版用的每一样一起换回来，记成一个新动作。"""
    done = _go_back(store, web_version, token)
    front_desk.rewrite_profile(store)
    return done


def _go_back(store: Any, web_version: str, token: str) -> Done:
    with d.writing(store) as w:
        offer = back_offer(store, web_version)
        if offer["token"] != token:
            raise cm.StaleConfirmation("给的码对不上：你看过以后书又改过了。请重新看一遍会变些什么，再确认")
        now, basis = edition.current(store), basis_for(store, _record(store, web_version))
        figures = e_publish.figure_modes(store, now.snapshot)
        for sid, mode in basis["figures"].items():
            if figures.get(sid, e_publish.DEFAULT_FIGURE_MODE) != mode:
                w.save("figure_choice", sid, {"segment_id": sid, "mode": mode}, "reader_back")
        number = _put_back(w, now, _Was(
            basis["draft_version_id"], {(k, i): v for k, items in basis["pointers"].items() for i, v in items.items()},
            {sid: {"state": s["state"], "reasons": s["reasons"], "aside": sid in basis["aside"]} for sid, s in basis["states"].items()},
            basis["marks"], basis["closed_gaps"], now.edits.actions[basis["revision"] - 1].get("dropped", []) if basis["revision"] else []),
            what=f"退回到 {web_version}", asked={"do": r_state.BACK, "to": web_version}, back_to=web_version)
        return Done(number, f"退回到 {web_version}", [f"整本退回到 {web_version} 那时的样子，动了 {len(offer['changes'])} 段"],
                    [f"其中读者改定的有 {len(offer['protected'])} 处，改过的那几版都还留着"] if offer["protected"] else [],
                    basis["draft_version_id"] != now.snapshot["snapshot_version_id"])


@dataclass(frozen=True)
class _Was:
    """要换回去的那个样子：哪一版底本、别的几样各用哪一版、各段状态、有效记号。"""

    draft: int
    pointers: dict[tuple[str, str], int | None]  # 译文、译名表、注、导读；段和次序由底本钉着
    states: dict[str, dict[str, Any]]
    marks: dict[str, list[str]]
    closed_gaps: list[str]
    dropped: list[str]


def _put_back(w: d.Writer, now: edition.Edition, was: _Was, *, what: str, asked: dict[str, Any], back_to: str) -> int:
    """把那个样子用的各版重新采用，记成一个新动作；中间的各版一份不删。交回动作号。"""
    store = w.store
    target = store.get_artifact_by_version_id(was.draft).content
    using = store.get_artifact_by_version_id(now.snapshot["snapshot_version_id"]).content
    adopted = {(r["artifact_kind"], r["artifact_id"]): int(r["version_id"]) for r in w.conn.execute(
        "SELECT artifact_kind, artifact_id, version_id FROM adopted_versions")}
    changes: list[dict[str, Any]] = []

    def switch(kind: str, artifact_id: str, version: int) -> None:
        if adopted.get((kind, artifact_id)) != version:
            store.set_adopted_version_in_tx(w.conn, artifact_kind=kind, artifact_id=artifact_id, version_id=version, reason="reader_back")
            changes.append({"kind": kind, "id": artifact_id, "before": adopted.get((kind, artifact_id)), "after": version})

    for sid, version in target["segment_versions"].items():
        switch("segment", sid, version)
    gone = [sid for sid in using["segment_versions"] if sid not in target["segment_versions"]]
    for sid in gone:  # 后来拆出来、并出来的，退役
        content = store.get_adopted_artifact(sid, artifact_kind="segment").content
        switch("segment", sid, w.save("segment", sid, {**content, "retired": True}, "reader_back"))
    switch("segment_order", d.BOOK_ID, target["segment_order_version_id"])
    for seam, version in target["seam_versions"].items():
        switch("seam", seam, version)
    for (kind, artifact_id), version in was.pointers.items():
        if version is not None:
            switch(kind, artifact_id, version)
    if ("name_table", d.BOOK_ID) in adopted and was.pointers.get(("name_table", d.BOOK_ID), None) is None:
        switch("name_table", d.BOOK_ID, w.save("name_table", d.BOOK_ID, quote._empty(), "reader_back"))
    mine = {sid: {"state": s.state, "reasons": list(s.reasons), "aside": sid in now.aside} for sid, s in now.states.items()}
    me = r_state.revision_id(number := now.edits.number + 1)
    w.save(r_state.KIND, me, {
        "revision_id": me, "number": number, "what": what, "asked": [asked], "draft_version_id": was.draft, "changes": changes,
        "states": {sid: s for sid, s in was.states.items() if mine.get(sid) != s}, "marks": was.marks, "closed_gaps": was.closed_gaps,
        "fixed": [], "moved": _relatives(store, gone, set(target["segment_versions"])), "checked": [], "choices": [],
        "dropped": was.dropped, "back_to": back_to}, "reader_back")
    return number


# --- 撤销、重做一个动作 ---


def undo(store: Any, number: Any, *, redo: bool = False) -> Done:
    """撤销最后一个还算数的改动，或者把刚撤掉的放回来。是一次新的改定：旧内容重新采用，中间的版本、花过的钱都留着。

    number 是读者看着要撤的是第几个动作；对不上（别处又改过）就不动。
    """
    do = r_state.REDO if redo else r_state.UNDO
    with d.writing(store) as w:
        _check_ready(store)
        now = edition.current(store)
        live, off = r_state.line_of(now.edits.actions)
        if not (row := off if redo else live):
            raise ValueError(f"现在没有可以{do}的改动")
        if number != row[-1]:
            raise Outdated([f"第 {number} 个动作"])
        action, upto = now.edits.actions[number - 1], number if redo else number - 1
        side = "after" if redo else "before"
        base, sealed = e_state.segment_states(store, read_snapshot(store, e_state.sealed_version(store))), e_state.sealed_version(store)
        told = {sid: s for a in now.edits.actions[:upto] for sid, s in a["states"].items()}
        draft = now.edits.draft_after(upto) or sealed
        aside = r_state.aside_after(store, r_state.Edits(now.edits.actions[:upto]))
        last = now.edits.actions[upto - 1] if upto else {"marks": {}, "closed_gaps": [], "dropped": []}
        pointers = {(k, i): v for k, items in r_state.pointers(store).items() for i, v in items.items()}
        pointers.update({(x["kind"], x["id"]): x[side] for x in action["changes"] if (x["kind"], x["id"]) in pointers})
        what = f"{do}第 {number} 个动作（{action['what']}）"
        done = _put_back(w, now, _Was(
            draft, pointers, {sid: told.get(sid) or {"state": base[sid].state, "reasons": list(base[sid].reasons), "aside": sid in aside}
                              for sid in store.get_artifact_by_version_id(draft).content["segment_versions"]},
            last["marks"], last["closed_gaps"], last["dropped"]),
            what=what, asked={"do": do, "number": number}, back_to=f"第 {number} 个动作{'以后' if redo else '以前'}")
    front_desk.rewrite_profile(store)
    return Done(done, what, [f"{do}了第 {number} 个动作：{'、'.join(x['what'] for x in r_state.places(action)) or action['what']}"],
                ["中间的各版都还留着，花过的钱不退"] if not redo else [], draft != now.snapshot["snapshot_version_id"])


def _relatives(store: Any, gone: list[str], kept: set[str]) -> list[list[Any]]:
    """退役的段和换回来的旧段是哪几个有来历上的牵连，读者改定的保护跟着走。"""
    segments = d.adopted(store, "segment")
    out = []
    for sid in gone:
        family = set(d.ancestors(segments, sid))
        if ids := sorted(kept & family):
            out.append([sid, ids])
    return out
