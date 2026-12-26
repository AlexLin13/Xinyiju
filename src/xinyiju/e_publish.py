"""出一版网页的主入口，和改一张图的放法。工作台、命令、改书、恢复都走这里，规矩只有一份。

制作只问两件事：依据相同吗，成品还好吗。
- 依据（制作依据的校验值）：底本、各段译文、注和导读、图的放法、模板格式、输出配置、范围和欠项。时钟、办到第几组、阅读偏好不算。
- 依据相同、文件逐个核过都还好的，交回原来那一版：不写一个字节，不添制作记录，不发请求。改了又改回去的也算。
- 目录丢了、入口丢了、资源坏了：坏的一字节不动，凭完整依据另号修复。
- 没制完的：依据相同就续原号；依据变了、半份坏了，说清楚，由读者明确隔离那半份或者另出。

次序：各段办到哪一步 → 算制作依据 → 有没有现成的好的 → 没办成的先问 → 制作请求 → 拼文件 → 暂存 → 成品核对 → 发布。
从头到尾拿着制作权（e_store.making），几处同时点只有一处在做，后来的等它做完，多半交回同一版。
制作号、暂存、发布都只走 e_store 带请求的入口；断在哪里，重开后继续，沿用原号。

附项没办齐时出的是先读的正文（edition 的范围），和完整的同一种成品、同一个核对器。程序丢了件，两种都不出。

已知限制：
- 制作请求只存依据的校验值，依据变了时只能点名图的放法、底本版本和输出配置是否偏离默认，别的认不出，
  只照实列出可能的几样。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

from . import d_draft as d
from . import commission, contents, e_check, e_state, e_store, e_web, edition, n_state, r_state
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .d_deliver import read_snapshot
from .registry import FIGURE_MODES, WEB_ENTRY_FILE

# 现在新出的网页用这一号。书稿版号与网页格式号各自独立。
WEB_FORMAT = contents.SINCE
_OLDER_FORMATS = (5,)  # 已经在读者手里的旧号：拼法留着不动，丢了、坏了照它原来那一号重做
DEFAULT_FIGURE_MODE = "裁图"
_PENDING = (e_store.REQUEST_UNFINISHED, e_store.REQUEST_PREPARED)


@dataclass(frozen=True)
class WebResult:
    web_version: str   # 如 v0001
    index_path: Path   # 这一版 index.html 的完整路径
    production_id: str
    made_now: bool     # 这一次真的做了；交回早已出完的那一版时为假


class NeedsConfirmation(RuntimeError):
    """有没办成的，还没确认。确认码同时绑定四种清单和本次制作依据。"""

    def __init__(self, missing: dict[str, list[dict[str, Any]]], token: str, *, wrong_code: bool = False) -> None:
        self.missing, self.token = missing, token
        lines = ["给的确认码对不上现在这份清单或制作依据，没有出网页。"] if wrong_code else ["这本书有没办成的地方，先停下，没有出网页。"]
        lines += [f"{name}：{'；'.join(_missing_words(items))}" for name, items in missing.items() if items]
        super().__init__("\n".join([*lines, f"要照这样出，请带上确认码 {token} 再来一次。"]))


class WebPending(RuntimeError):
    """上一次还没制完，要做的事得等它制完。"""

    def __init__(self, production_id: str, wanted: str) -> None:
        self.production_id = production_id
        super().__init__(f"上一次制作 {production_id} 还没有制完，请先继续那一次，制完再{wanted}。")


class WebVoided(RuntimeError):
    """要继续的那一次，号已经作废。"""

    def __init__(self, production_id: str) -> None:
        self.production_id = production_id
        super().__init__(f"上一次制作 {production_id} 的半份丢了或已经隔离，这个号作废，不能再继续；请明确新出一版。")


class BasisChanged(RuntimeError):
    """要继续的那一次，依据和开始时保存的不一样。changes 逐条写差在哪里。"""

    def __init__(self, production_id: str, changes: list[str], published: str | None = None) -> None:
        self.production_id, self.changes = production_id, changes
        what = f"网页 {published}（制作 {production_id}）的文件夹不见了，要照原来的依据重做" if published \
            else f"上一次制作 {production_id} 还没有制完"
        advice = "请把上面这几样改回原样再继续，或者明确新出一版" + ("。" if published else "（没制完的那一次就不用了，它还没有留下网页）。")
        super().__init__("\n".join([f"{what}，可是依据变了，先停下，没有动任何文件：", *changes, advice]))


def _missing_words(items: list[dict[str, Any]]) -> list[str]:
    """一种清单说成人话：整页的并成一句，页界、段各说各的。"""
    pages = [str(x["pages"][0]) for x in items if "page_id" in x]
    words = [f"原书第 {'、'.join(pages)} 页"] if pages else []
    words += ["原书第 {} 页和第 {} 页之间的接缝".format(*x["pages"]) for x in items if "boundary_id" in x]
    return words + [f"原书第 {'、'.join(map(str, x['pages']))} 页的段 {x['segment_id']}（{'，'.join(x['reasons'])}）"
                    for x in items if "segment_id" in x]


def confirm_token(
    store: Any, snapshot: dict[str, Any], states: dict[str, e_state.SegmentState],
    missing: dict[str, list[dict[str, Any]]], figures: dict[str, str],
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG, noted: n_state.Annotations | None = None,
) -> str:
    """改图前按拟采用的全套放法预核，和正式制作使用同一份依据。"""
    digest = e_store.production_digest(_basis(store, snapshot, states, missing, figures, page_config, noted))
    return _confirmation_code(store, digest)


def _confirmation_code(store: Any, input_digest: str) -> str:
    return commission.token_of({"单子": "网页缺项", "书号": store.get_book_meta()["book_id"], "制作依据": input_digest})


# --- 图的放法 ---


def set_figure_mode(store: Any, segment_id: str, mode: str) -> None:
    """一张图放裁图还是整页，下一次新出一版起生效。

    上一次没制完时不许改，只准改回这张图在那一次开始时的放法。
    """
    if mode not in FIGURE_MODES:
        raise ValueError(f"图的放法只有{'、'.join(FIGURE_MODES)}两种，没有“{mode}”。")
    snapshot = read_snapshot(store, r_state.read(store).draft_version_id or e_state.sealed_version(store))
    figures = [s["segment_id"] for s in snapshot["segments"] if s["role"] == "图"]
    if segment_id not in figures:
        raise ValueError(f"{segment_id} 不是这本书里的图；书里的图有：{'、'.join(figures) or '一张也没有'}。")
    with d.writing(store) as w:
        request = e_store.current_web_request(store)
        if request is not None and e_store.web_request_state(store, request)[0] in _PENDING \
                and mode != _mode_when_requested(store, segment_id):
            raise WebPending(request["production_id"], "改图的放法")
        if figure_modes(store, snapshot)[segment_id] != mode:
            w.save("figure_choice", segment_id, {"segment_id": segment_id, "mode": mode}, "figure_mode")


def figure_modes(store: Any, snapshot: dict[str, Any]) -> dict[str, str]:
    """每张图明写放法；没选过的是裁图。"""
    chosen = d.adopted(store, "figure_choice")
    return {s["segment_id"]: chosen.get(s["segment_id"], {}).get("mode", DEFAULT_FIGURE_MODE)
            for s in snapshot["segments"] if s["role"] == "图"}


def _mode_when_requested(store: Any, segment_id: str) -> str:
    """当前这次制作请求保存时，这张图是哪种放法：看版本号先后，不看时钟。"""
    requested = store.get_adopted_artifact(e_store.WEB_REQUEST_ID, artifact_kind="web_request").version_id
    earlier = [v for v in store.list_artifact_versions(segment_id, artifact_kind="figure_choice")
               if v.version_id < requested]
    return max(earlier, key=lambda v: v.version_id).content["mode"] if earlier else DEFAULT_FIGURE_MODE


# --- 制作依据 ---


# 起初就记进依据的几项，等不等于默认都写；_NOT_IN_WEB 和网页长什么样无关，从来不写
_FIRST_CONFIG = ("page_image_long_side_px", "crop_scale_factor", "figure_padding_ratio", "review_zoom_overlap")
_NOT_IN_WEB = ("zoom_min_side_ratio",)


def _config_basis(page_config: PageImageConfig, web_format: int = WEB_FORMAT) -> dict[str, Any]:
    """输出配置里决定网页的几项。后来添的项等于默认就不写：先前的程序没有这一项，旧书的依据要照样对得上。"""
    plain = asdict(DEFAULT_PAGE_IMAGE_CONFIG)
    return {"网页格式": web_format, "页图": {
        k: v for k, v in asdict(page_config).items() if k in _FIRST_CONFIG or (k not in _NOT_IN_WEB and v != plain[k])}}


def _annotated_basis(store: Any, got: n_state.Annotations) -> dict[str, Any]:
    """要不要、注和导读各用哪一版。老书没有这几样，依据里一个字也不添。书末怎样措辞是程序的事，不进依据。"""
    if got.said is None:
        return {}
    if got.why_no_guide == n_state.NOT_IN_THIS_ONE:  # 先读的正文：只写选了哪几样还没到，不写办到哪一步
        chosen = commission.late_choices(store) or {}
        return {"要了什么": chosen, "注": [], "导读": None, "范围": e_store.TEXT_ONLY, "欠着": sorted(k for k, v in chosen.items() if v)}
    return {"要了什么": commission.late_choices(store), "注": [[n.note_id, n.version_id] for n in got.notes],
            "导读": commission.adopted_version(store, "guide_text")}


def _basis(
    store: Any, snapshot: dict[str, Any], states: dict[str, e_state.SegmentState],
    missing: dict[str, list[dict[str, Any]]], figures: dict[str, str], page_config: PageImageConfig,
    noted: n_state.Annotations | None = None,
) -> dict[str, Any]:
    """这一版网页由什么决定。不放路径、时间、随机名、书号、制作号。noted 是调用的人刚取的注和导读，不给就自己取。"""
    version = snapshot["snapshot_version_id"]
    edits = r_state.read(store)
    aside = sorted(r_state.aside_after(store, edits) & {s["segment_id"] for s in snapshot["segments"]})
    annotated = _annotated_basis(store, edition.current(store).annotations if noted is None else noted)
    return {
        **annotated,
        "目录": contents.rows_of(store, snapshot, e_state.web_segments(states), frozenset(aside), commission.book_title(store)),
        **({"题名区": front} if (front := contents.front(store)) else {}),
        **({"待定位": loose} if annotated.get("注") and (loose := _loose(store, snapshot, states, edits)) else {}),
        **({"收在书末": aside} if aside else {}),  # 没有的不写，先前的书依据不变
        **({"读者改书": {"改到第几个动作": edits.standing, "有效记号": snapshot["reader_marks"], "销掉的缺口": snapshot["closed_gaps"]}}
           if edits.standing else {}),  # 改出去又撤回来的，和没动过一样
        "书名": commission.book_title(store),
        "底本版本": version,
        "段": [{"段号": s["segment_id"], "来源版本": s["version_id"], "处置": states[s["segment_id"]].state,
               "译文版本": states[s["segment_id"]].translation_version_id} for s in snapshot["segments"]],
        "图的放法": figures,
        "输出配置": _config_basis(page_config, WEB_FORMAT),
        "没办成的": missing,
        # 真去写的时候，列出来的都确认过了；没有要确认的就空着，多给的码不算
        "确认的范围": sorted(kind for kind, items in missing.items() if items),
    }


def _loose(store: Any, snapshot: dict[str, Any], states: dict[str, e_state.SegmentState], edits: r_state.Edits) -> list[str]:
    """读者改了译文以后挂不住的 AI 注：连着依据钉住，网页上标“待定位”，不静静放在段末。"""
    return sorted(x["id"] for x in r_state.loose_notes(store, SimpleNamespace(snapshot=snapshot, states=states, edits=edits)))


def _basis_now(store: Any, now: edition.Edition, page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG) -> dict[str, Any]:
    return _basis(store, now.snapshot, now.states, now.missing, figure_modes(store, now.snapshot), page_config, now.annotations)


def _changes(store: Any, request: dict[str, Any], basis: dict[str, Any], snapshot: dict[str, Any]) -> list[str]:
    """依据和这次请求保存的差在哪里。把认得出旧值的换回去再算，校验值对上了，就只差这几样。"""
    then, said = dict(basis), []
    if request["snapshot_version_id"] != basis["底本版本"]:
        then["底本版本"] = request["snapshot_version_id"]
        said.append(f"底本版本：开始时是 {request['snapshot_version_id']}，现在是 {basis['底本版本']}")

    numbers = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    page_of = {s["segment_id"]: numbers[s["figure_page_id"]] for s in snapshot["segments"] if s["role"] == "图"}
    then["图的放法"] = {}
    for sid, now in basis["图的放法"].items():
        then["图的放法"][sid] = old = _mode_when_requested(store, sid)
        if old != now:
            said.append(f"图 {sid} 的放法（原书第 {page_of[sid]} 页）：开始时是{old}，现在是{now}")

    def matches(candidate: dict[str, Any]) -> bool:
        return e_store.production_digest(candidate) == request["input_digest"]

    if not matches(then):
        if matches({**then, "输出配置": _config_basis(DEFAULT_PAGE_IMAGE_CONFIG, basis["输出配置"]["网页格式"])}):
            said.append("输出配置：开始时用的是默认的，现在不是")
        else:
            said.append(f"{'另外，' if said else ''}书名、输出配置、各段的处置、注和导读、没办成的清单里至少有一样变了"
                        "（开始时只存了校验值，认不出是哪一样）")
    return said


def outgrown_request(store: Any, now: edition.Edition | None = None) -> bool:
    """上一次没制完、又还没有留下任何网页记录，而且书和那时已经不一样：续不了了，准许另出一版、准许接着改书。"""
    request = e_store.current_web_request(store)
    if request is None or e_store.web_request_state(store, request)[0] != e_store.REQUEST_UNFINISHED:
        return False
    basis = _basis_now(store, now or edition.current(store))
    return request["input_digest"] != e_store.production_digest(basis)


# --- 出一版 ---


def make_web(
    store: Any, *, new: bool, confirm: str | None = None,
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    fault_hook: Callable[[str], None] | None = None, copy_pages: bool = True,
) -> WebResult:
    """要一版照现在这份书的网页。依据相同、文件还好的交回原来那一版，made_now 为假。

    new=True 是明确要照现在的另出；new=False 是接着办：没制完的续上，出完了的取回，不拿现在的依据去比。
    copy_pages=False 只给在程序里先读正文用：整页原图不另抄，等要带走了再由 e_store.fill_pages 抄齐。完整的一版总是抄齐。
    """
    with e_store.making(store):
        made = _make_web(store, new, confirm, page_config, fault_hook, copy_pages)
    if copy_pages:
        e_store.fill_pages(store, made.web_version)
    return made


def _make_web(store: Any, new: bool, confirm: str | None, page_config: PageImageConfig,
              fault_hook: Callable[[str], None] | None, copy_pages: bool) -> WebResult:
    e_state.check_same_draft(store, page_config, recheck_pages=False)
    e_store.clear_dead_stages(store)
    now = edition.current(store)
    copy_pages = copy_pages or now.scope == e_store.WHOLE
    snapshot, figures = now.snapshot, figure_modes(store, now.snapshot)
    basis = _basis_now(store, now, page_config)
    saved_as = {"snapshot_version_id": basis["底本版本"], "input_digest": e_store.production_digest(basis)}

    def result(name: str, production_id: str, made_now: bool) -> WebResult:
        return WebResult(name, e_store.web_dir(store) / name / WEB_ENTRY_FILE, production_id, made_now)

    request = e_store.current_web_request(store)
    state, record = e_store.web_request_state(store, request) if request is not None else (None, None)
    same = request is not None and all(request[k] == v for k, v in saved_as.items())
    twins = _twins(store, saved_as["input_digest"])  # 照同一份依据出过的，新的在前
    if state not in _PENDING or (state == e_store.REQUEST_UNFINISHED and not same):
        for twin in twins:
            if e_store.fault_of(store, twin) is None:
                e_store.point_to(store, twin["web_version"])
                if state == e_store.REQUEST_UNFINISHED:  # 刚开头的那一次书已经变了，不用了；免得一直说“做到一半”
                    e_store.back_to_request(store, twin["production_id"])
                return result(twin["web_version"], twin["production_id"], False)

    if not new and state == e_store.REQUEST_PUBLISHED:
        fault = e_store.fault_of(store, record)
        if fault is None or fault[0] == e_store.DAMAGED:  # 当时出这一版时已经确认过，只取回，不再问
            return result(_recover(store, request, saved_as), request["production_id"], False)
        stored = None if same else r_state.basis_of(store, request["production_id"])
        if not same and (stored is None or not _same_facts(stored["basis"], basis)):  # 书没变、只是程序换了拼法的，往下照现在的另出
            raise BasisChanged(request["production_id"], _changes(store, request, basis, snapshot), record["web_version"])
    repairing = twins[0] if twins else None  # 坏了、丢了的那一版：依据还在，另号做一份，坏的不动
    if state == e_store.REQUEST_PUBLISHED:
        request, state = None, None

    outgrown = None  # 换了新版程序以前没制完的那一次：书上的事实没变，只是拼法变了，另起一次接着出，不把书卡住
    if state == e_store.REQUEST_UNFINISHED and not same:
        stored = None if new else r_state.basis_of(store, request["production_id"])
        if new or (stored is not None and (_same_facts(stored["basis"], basis) or _only_extras_came(stored["basis"], basis))):
            # 读者明确另出一版、先读的正文做到一半附项办齐了，也一样：旧的那一次一份文件也没记下，换成这一次
            outgrown, request, state = request["production_id"], None, None
    if state == e_store.REQUEST_PREPARED and not same:
        if new:
            raise WebPending(request["production_id"], "照现在的样子另出一版")
        # 文件和校验值都已经记下，照记下的认回就是，不拿现在的依据去比
        stored = r_state.basis_of(store, request["production_id"])
        if stored is not None and _only_extras_came(stored["basis"], basis):  # 认回的是先读的正文，如今附项齐了：接着出完整的，不拿它当办完
            _recover(store, request, {k: request[k] for k in saved_as})
            return _make_web(store, True, confirm, page_config, fault_hook, copy_pages)
        return result(_recover(store, request, {k: request[k] for k in saved_as}), request["production_id"], True)
    if state == e_store.REQUEST_VOID:
        if not new:
            raise WebVoided(request["production_id"])
        request, state = None, None
    if request is not None and not same:
        raise BasisChanged(request["production_id"], _changes(store, request, basis, snapshot))
    token = to_confirm(store, now, figures, page_config)
    if token is not None and confirm != token:
        raise NeedsConfirmation(now.missing, token, wrong_code=confirm is not None)
    if request is not None and (name := _recover(store, request, saved_as)) is not None:
        return result(name, request["production_id"], True)
    if copy_pages:
        e_state.check_same_draft(store, page_config, recheck_pages=True)  # 真要做了才从原件重核页图

    build = _builder(store, now, basis, figures, page_config, copy_pages)
    files = build()  # 先拼一遍：拼不成的不存请求
    if request is None:
        request = e_store.begin_web_request(store, **saved_as, instead_of=outgrown,
                                            full_basis=_full_basis(store, now, basis, figures, page_config, repairing))
    in_book = {} if copy_pages else {f"pages/page-{p['source_page_no']:04d}.png": p["sha256"] for p in snapshot["pages"]}
    name = _put_out(store, request, now, basis, files, in_book, saved_as, page_config, fault_hook)
    return result(name, request["production_id"], True)


def _twins(store: Any, digest: str) -> list[dict[str, Any]]:
    """补制件继承原制作的依据，健康时也能复用。"""
    same = {r["production_id"] for r in e_store.web_requests(store) if r["input_digest"] == digest}
    twins = []
    for r in r_state.published(store):
        pid = r["production_id"]
        if pid not in same:
            saved = r_state.basis_of(store, pid)
            if not saved or saved["basis"].get("恢复自", {}).get("production_id") not in same:
                continue
            same.add(pid)
        twins.append(r)
    return twins[::-1]


def _builder(store: Any, now: edition.Edition, basis: dict[str, Any], figures: dict[str, str], page_config: PageImageConfig,
             copy_pages: bool) -> Callable[[], dict[str, bytes]]:
    return lambda: e_web.build_web(
        store, now.snapshot, e_state.web_segments(now.states), title=basis["书名"], figure_modes=figures, page_config=page_config,
        aside=now.aside, notes=now.notes, guide=now.guide, said=now.annotations.said, copy_pages=copy_pages, **_layout(basis))


def _layout(basis: dict[str, Any]) -> dict[str, Any]:
    """照依据里钉着的格式号、目录和欠项拼；旧版重做也从这里取。"""
    if not can_lay(basis) or "目录" not in basis:
        raise ValueError("此版网页格式不受支持或目录依据缺失")
    return {"web_format": format_of(basis), "outline": basis["目录"], "not_yet": tuple(_owed(basis)),
            "loose": frozenset(basis.get("待定位", ())), "front": basis.get("题名区", {})}


def can_lay(basis: dict[str, Any]) -> bool:
    """这一份依据用的那一号格式，这个程序还拼不拼得出。"""
    return format_of(basis) in (*_OLDER_FORMATS, WEB_FORMAT)


def format_of(basis: dict[str, Any]) -> float:
    """这一份依据照的是哪一号格式；没有记下的算 0。"""
    return basis.get("输出配置", {}).get("网页格式", 0)


def _owed(basis: dict[str, Any]) -> list[str]:
    return [k for k in ("AI 注", "导读") if k in basis.get("欠着", ())]


def _put_out(store: Any, request: dict[str, Any], now: edition.Edition, basis: dict[str, Any], files: dict[str, bytes],
             in_book: dict[str, str], saved_as: dict[str, Any], page_config: PageImageConfig, fault_hook: Callable[[str], None] | None) -> str:
    """暂存、核对、发布。核对的那一方不收拼网页的给的注和导读，自己从库里算应当有哪些。"""
    segments, figures = e_state.web_segments(now.states), figure_modes(store, now.snapshot)
    staged = e_store.stage_requested_web(store, request, files, **saved_as)
    if fault_hook is not None:
        fault_hook("web_staged")
    with _clearing(store, staged):
        _check(store, staged, now, basis, figures, page_config, pages_copied=not in_book)
    if fault_hook is not None:
        fault_hook("web_checked")
    with _clearing(store, staged):
        e_state.check_same_draft(store, page_config, recheck_pages=False)
        if in_book and e_store.production_digest(_basis_now(store, edition.current(store), page_config)) != saved_as["input_digest"]:
            raise e_store.WebRequestError("做的时候书又变了，这一份没有交出去。请再来一次")  # 先读的正文做的时候，附项还在另一头办
        return e_store.publish_requested_web(
            store, staged, request, segments=segments, figures=figures, fault_hook=fault_hook, in_book=in_book,
            expected_digests={**in_book, **{path: hashlib.sha256(data).hexdigest() for path, data in files.items()}}, **saved_as)


def _check(store: Any, folder: Path, now: edition.Edition, basis: dict[str, Any], figures: dict[str, str], page_config: PageImageConfig,
           *, pages_copied: bool) -> None:
    e_check.check_web(store, folder, now.snapshot, e_state.web_segments(now.states), title=basis["书名"], figure_modes=figures,
                      page_config=page_config, aside=now.aside, web_format=basis["输出配置"]["网页格式"], scope=now.scope,
                      pages_copied=pages_copied)


def settle_text(store: Any, page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG) -> edition.Edition:
    """正文定了稿：先拼一份先读的正文，对着原文从头核过一遍，再在一个事务里记下凭据，然后才准开始附项。

    核不过就停在这里，附项一件也不发。没选附项的不另核：紧接着就是完整的出版。拼出来核的这一份核完就删，不留成品。
    """
    now = edition.current(store)
    if now.annotations.said is None or edition.settled_now(store, now):
        return now
    if now.scope == e_store.TEXT_ONLY:
        basis, figures = _basis_now(store, now, page_config), figure_modes(store, now.snapshot)
        with e_store.trying(store, _builder(store, now, basis, figures, page_config, False)()) as folder:
            _check(store, folder, now, basis, figures, page_config, pages_copied=False)
    edition.settle(store, now)
    return now


def to_confirm(store: Any, now: edition.Edition, figures: dict[str, str] | None = None,
               page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG) -> str | None:
    """照现在这份书（图照 figures 的放法）要一版，还要不要读者点头；要就交回确认码。照这份依据出过的、点过头的不再问。"""
    if not commission.still_to_ask(store, now.missing):
        return None
    basis = _basis(store, now.snapshot, now.states, now.missing, figures or figure_modes(store, now.snapshot), page_config, now.annotations)
    digest = e_store.production_digest(basis)
    return None if _twins(store, digest) or _confirmed_in_text(store, now, basis) else _confirmation_code(store, digest)


def behind(store: Any, now: edition.Edition) -> bool:
    """附项办齐、补齐以后，现在用的那一版还没有跟上：它是先读的正文，或者注和导读和现在的不是同一批。读者改书另有 r_state.waiting。"""
    record = in_use(store)
    if record is None or now.annotations.said is None or now.scope != e_store.WHOLE:
        return False
    if e_store.scope_of(store, record["production_id"]) == e_store.TEXT_ONLY:
        return True
    saved = r_state.basis_of(store, record["production_id"])
    return bool(n_state.redone(store)) and saved is not None and saved["revision"] == now.edits.number and any(
        saved["basis"].get(k) != json.loads(json.dumps(v)) for k, v in _annotated_basis(store, now.annotations).items() if k in ("注", "导读"))


def in_use(store: Any) -> dict[str, Any] | None:
    """现在这份书用的是哪一版的记录：最近出的那一版，或者改回从前以后指回去的那一版；旧版另号恢复出来的不顶替它。"""
    done = r_state.published(store)
    name = e_store.current_version(store, done)
    return next((r for r in done if r["web_version"] == name), None)


def _confirmed_in_text(store: Any, now: edition.Edition, basis: dict[str, Any]) -> bool:
    """先读的正文出的时候，同样几处、同样的依据，读者已经点过头：办齐附项再出完整的，不问第二遍。"""
    done = [r for r in r_state.published(store) if e_store.scope_of(store, r["production_id"]) == e_store.TEXT_ONLY]
    if not done or now.scope != e_store.WHOLE:
        return False
    then = (r_state.basis_of(store, done[-1]["production_id"]) or {"basis": {}})["basis"]
    return all(then.get(k) == json.loads(json.dumps(basis.get(k))) for k in ("没办成的", "底本版本", "段", "收在书末", "读者改书"))


# --- 看一眼：依据同不同，成品好不好，能做什么 ---

FRESH, CHANGED, HALF, NEVER = "最新", "有改动", "半份", "没有做过"
READ_ON, TAKE, UPDATE, GO_ON, SET_ASIDE, REPAIR, MAKE = "接着读", "带走一份", "更新阅读版", "继续制作", "隔离这半份", "修复阅读版", "制作阅读版"


def look(store: Any, now: edition.Edition | None = None) -> dict[str, Any]:
    """只看不做：现在用的那一版和这份书还对不对得上、文件还好不好、有没有半份、下一步能点什么。

    文件大小和改动时刻都没变的不重读，所以打开书的时候可以常问；真要复用、带走，另外逐字节核。
    now 是调用的人刚取的这一版书，给了就不再整本重放一遍。
    """
    try:
        now = now or edition.current(store)
    except e_state.NotSettled:
        now = None
    record = in_use(store)
    fault = None if record is None else e_store.fault_of(store, record, glance=True)
    basis = None if now is None else _basis_now(store, now)
    changes = [] if record is None or basis is None else _differences(store, record, now, basis)
    same = record is not None and basis is not None and record in _twins(store, e_store.production_digest(basis))
    half = _half(store, now, basis)
    openable = [r["web_version"] for r in r_state.published(store) if r != record and e_store.fault_of(store, r, glance=True) is None]
    saved = record and r_state.basis_of(store, record["production_id"])
    older = bool(saved) and format_of(saved["basis"]) in _OLDER_FORMATS  # 从前的排版：照样读，要新排版由读者自己点
    out = {"version": record and record["web_version"], "older": older, "scope": record and e_store.scope_of(store, record["production_id"]),
           "same": same or (record is not None and not changes), "healthy": record is not None and fault is None,
           "changes": changes, "half": half, "others": openable, "damaged": [] if fault is None else fault[1]}
    reading = [READ_ON, TAKE] * (record is not None and fault is None)
    if half is not None:
        return {**out, "state": HALF, "can": [*half["can"], *reading], "words": half["words"]}
    if record is None:
        return {**out, "state": NEVER, "can": [MAKE] if now else [], "words": "正文定了稿，还没有做过阅读版。" if now else "正文还没有定稿，做不了阅读版。"}
    name = record["web_version"]
    if fault is not None:
        kind, files = fault
        what = {e_store.GONE: "整个文件夹不见了", e_store.NO_ENTRY: "入口 index.html 不见了"}.get(kind, f"里头有 {len(files)} 个文件和出的时候不一样：{'、'.join(files[:5])}")
        able = bool(changes) or now is not None
        return {**out, "state": kind, "can": [UPDATE if changes else REPAIR] if able else [], "words":
                f"{name} {what}，没有动它。" + (("书后来也改过，照现在的另出一版就是。" if changes else "正文的依据都在，可以照现在的排版另出一份。" if older else "依据都在，可以另号修一份一模一样的。") if able else "眼下修不了。")
                + (f"还能打开的旧版：{'、'.join(openable)}。" if openable else "")}
    if changes and now is not None:
        return {**out, "state": CHANGED, "can": [UPDATE, *reading], "words": f"{name} 以后又变了 {len(changes)} 处：{'；'.join(changes)}。阅读版还没有更新。"}
    return {**out, "state": FRESH, "can": reading, "words": f"{name} 和现在这份书一样，文件都好好的。"}


def _half(store: Any, now: edition.Edition | None, basis: dict[str, Any] | None) -> dict[str, Any] | None:
    """没制完的那一次：在制着、续得上、续不上，还是坏了要先隔离。"""
    request = e_store.current_web_request(store)
    if request is None:
        return None
    state, record = e_store.web_request_state(store, request)
    if state not in _PENDING:
        return None
    pid, name = request["production_id"], record and record["web_version"]
    same = basis is not None and request["input_digest"] == e_store.production_digest(basis)
    broken = e_store.half_fault(store, record) if record is not None else ""
    if e_store.being_made(store):
        can, words = [], f"另一个窗口正在做（制作 {pid}），等它做完。"
    elif broken:
        can, words = [SET_ASIDE], f"上一次制作 {pid} 停在半路，{broken}。先把它隔离（只挪开，不删），再另做。"
    elif same:
        can, words = [GO_ON], f"上一次制作 {pid} 停在半路，依据没有变，接着做还是原来那个号。"
    elif record is not None:
        can, words = [GO_ON, SET_ASIDE], f"上一次制作 {pid} 停在半路，书后来又变了。接着做出来的是当时那一份；不要了就先隔离（只挪开，不删）。"
    else:
        can, words = [UPDATE] if now else [], f"上一次制作 {pid} 刚开头就停了，一份文件也没留下，书后来又变了，照现在的另出就是。"
    return {"production": pid, "version": name, "same": same, "broken": broken, "can": can, "words": words}


def _differences(store: Any, record: dict[str, Any], now: edition.Edition, basis: dict[str, Any]) -> list[str]:
    """现在这份书和那一版差在哪里，一样一句。只看书上的事实，程序换了拼法不算；制作依据缺失时明示。"""
    saved = r_state.basis_of(store, record["production_id"])
    if saved is None:
        return ["缺少制作依据，不能确认版本"]
    was, is_now = _both_facts(saved["basis"], basis)
    said = []
    if was.get("范围") != is_now.get("范围"):
        said.append("附项办齐了，那一版只是先读的正文" if now.scope == e_store.WHOLE else "那一版带着附项，现在这份只有正文")
    elif was.get("导读") != is_now.get("导读"):
        said.append("导读换过")
    old, new = ({x["段号"]: x for x in b["段"]} for b in (was, is_now))
    if touched := sum(old.get(k) != new.get(k) for k in old.keys() | new.keys()):
        said.append(f"正文改过 {touched} 段")
    if [x["段号"] for x in was["段"] if x["段号"] in new] != [x["段号"] for x in is_now["段"] if x["段号"] in old]:
        said.append("段的先后换过")
    if was["书名"] != is_now["书名"]:
        said.append(f"书名：{was['书名']} → {is_now['书名']}")
    front, front_now = was.get("题名区", {}), is_now.get("题名区", {})
    said += [f"{k}：{front.get(k, '没有')} → {front_now.get(k, '没有')}" for k in ("原书名", "作者") if front.get(k) != front_now.get(k)]
    said += [f"图 {k}：{was['图的放法'].get(k, '没有')} → {v}" for k, v in is_now["图的放法"].items() if was["图的放法"].get(k) != v]
    if was.get("范围") == is_now.get("范围") and (n := len({tuple(x) for x in was.get("注", [])} ^ {tuple(x) for x in is_now.get("注", [])})):
        said.append(f"AI 注变过（{n} 处不同）")
    if not said and was != is_now:
        said.append("依据里别的几样变过（挂账、收在书末的、输出配置或者你确认过的记号）")
    return said


def _facts(basis: dict[str, Any]) -> dict[str, Any]:
    """制作依据里书上的事实：去掉由程序定的拼法、措辞。"""
    out = {k: v for k, v in basis.items() if k not in ("注和导读的交代", "要了什么", "目录", "待定位", "修复自", "恢复自")}
    out["导读"] = basis.get("导读")
    out["输出配置"] = {k: v for k, v in basis["输出配置"].items() if k != "网页格式"}
    out["没办成的"] = {kind: [{k: v for k, v in x.items() if k != "reasons"} for x in items] for kind, items in basis["没办成的"].items()}
    return json.loads(json.dumps(out))


def _both_facts(was: dict[str, Any], now: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """两份依据里书上的事实。从前那一号没有题名区，也就没有记；缺着它不算书改过，不催读者重出。"""
    a, b = _facts(was), _facts(now)
    if "题名区" not in was and format_of(was) in _OLDER_FORMATS:
        b.pop("题名区", None)
    return a, b


def _same_facts(was: dict[str, Any], now: dict[str, Any]) -> bool:
    a, b = _both_facts(was, now)
    return a == b


def rebuild(store: Any, full: dict[str, Any], page_config: PageImageConfig) -> dict[str, bytes]:
    """照一版自己存下的完整依据重拼：底本、译文、注、导读、图的放法、格式号、目录都用当时的，一样也不看现在的。"""
    segments = {sid: {k: s[k] for k in ("state", "translation_version_id")} for sid, s in full["states"].items()}
    draft = read_snapshot(store, full["draft_version_id"])
    versions = [segments[s["segment_id"]]["translation_version_id"] for s in draft["segments"]]  # 照全书次序，“读者改定”才标得到原来那一段
    snapshot = r_state.with_marks(store, draft, versions, full["marks"], full["closed_gaps"], full["revision"])
    noted = n_state.annotations_of(store, full["basis"])
    return e_web.build_web(store, snapshot, segments, title=full["title"], figure_modes=full["figures"], page_config=page_config,
                           aside=frozenset(full["aside"]), notes=noted.notes, guide=noted.guide, said=noted.said, **_layout(full["basis"]))


def _only_extras_came(was: dict[str, Any], now: dict[str, Any]) -> bool:
    """当时出的是先读的正文，后来只是附项有了交代，书上别的一样没变。正文、书名、图的放法改过一处都不算。"""
    a, b = ({k: v for k, v in x.items() if k not in ("范围", "欠着", "注", "导读")} for x in _both_facts(was, now))
    return was.get("范围") == e_store.TEXT_ONLY and now.get("范围") != e_store.TEXT_ONLY and a == b


def _full_basis(store: Any, now: edition.Edition, basis: dict[str, Any], figures: dict[str, str],
                page_config: PageImageConfig, repairing: dict[str, Any] | None = None) -> dict[str, Any]:
    """这一版用的每一样是哪一版，写全。旧版丢了照它重做，读者要退回去照它重新采用。repairing 是另号修的是哪一版。"""
    return {
        # 书末那两句的原话只跟着完整依据存，照旧版重做时用得着；不算进校验值
        "basis": {**basis, **({"注和导读的交代": now.annotations.said} if now.annotations.said else {}),
                  **({"修复自": repairing["web_version"]} if repairing else {})}, "revision": now.edits.number, "draft_version_id": now.snapshot["snapshot_version_id"],
        "states": {sid: {"state": s.state, "translation_version_id": s.translation_version_id, "reasons": list(s.reasons)}
                   for sid, s in now.states.items()},
        "title": now.title, "figures": figures, "aside": sorted(now.aside), "marks": now.snapshot.get("reader_marks", {}),
        "closed_gaps": now.snapshot.get("closed_gaps", []), "pointers": r_state.pointers(store), "page_config": asdict(page_config)}


def _recover(store: Any, request: dict[str, Any], saved_as: dict[str, Any]) -> str | None:
    """认回这一次已经发布的、发布到一半的；还没有出过暂存的交回空。认不回的把话说给人听。"""
    try:
        return e_store.recover_requested_web(store, request, **saved_as)
    except e_store.WebStoreError as exc:
        state, record = e_store.web_request_state(store, request)
        if state == e_store.REQUEST_VOID:
            raise WebVoided(request["production_id"]) from exc
        if record is None:
            raise
        advice = "请明确新出一版" if state == e_store.REQUEST_PUBLISHED else "要放弃这半份，先把它隔离作废，再明确新出一版"
        raise e_store.WebStoreError(
            f"网页 {record['web_version']}（制作 {request['production_id']}）的文件和发布时记下的不一样，"
            f"没有动任何文件；{advice}。") from exc


@contextmanager
def _clearing(store: Any, staged: Path) -> Iterator[None]:
    """出了错就删掉自己这一份暂存；已经记了“准备发布”的不删，留着认回。"""
    try:
        yield
    except Exception:
        claimed = {r["staging"] for r in d.adopted(store, "web_version").values() if r["state"] == e_store.REQUEST_PREPARED}
        if staged.is_dir() and staged.name not in claimed:
            shutil.rmtree(staged)
        raise
