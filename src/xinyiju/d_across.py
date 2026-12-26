"""跨页的事实：读页结果里哪些段印在好几页上、哪些页缝还没有着落。给试读、读页结果的页面看，只读书库。"""

from __future__ import annotations

from typing import Any

from . import d_doubts
from . import d_draft as d
from .d_sew import NOT_COPIED
from .segment_body import SegmentBody

JOINED, OPEN, UNCOPIED = "同一段跨页接续", "还没合缝，待核", "那一页没有抄"
_OPEN_WORDS = {d_doubts.UNSURE: "对着原图看过，接不接仍拿不准", "没收到结论": "复看没有办成", "没落上": "看过原图，说该接，却没能接上"}


def across_pages(store: Any, snapshot: dict[str, Any], pages: list[str]) -> dict[str, dict[str, Any]]:
    """这几页上哪些段是跨页的、哪些页缝还没有着落：页号 → {"joined": [...], "open": [...]}。

    只认底本里段的来处和骑缝的记录，不比字：两页上字句相同，可能是作者真的写了两遍。
    - joined：一段印在好几页上，已经接成一段。{"segment_id", "kind", "nos": 印在哪几页, "from": 接自第几页或空, "to": 接到第几页或空,
      "text": 这一页上的那一截（还带记号）, "words"}。每一页都列整段的，照它标明是同一段，别让人以为抄了两遍。
    - open：这一页的头或尾接不接还没有定。{"seam_id", "kind", "side": 页首或页末, "other": 另一页第几页, "said": 这一头印着的字, "segment_id": 这一头在哪一段或空, "words"}。
      kind 是“还没合缝，待核”的要请人看原页；“那一页没有抄”的只是另一页不在这一趟里。复看定了不接的不列。
      整道接缝没有看成的，也算待核，said 是空的。
    """
    numbers = {p["page_id"]: p["source_page_no"] for p in d.manifest_pages(store)}
    out: dict[str, dict[str, Any]] = {p: {"joined": [], "open": []} for p in pages}
    for segment in snapshot["segments"]:
        if len(segment["pages"]) < 2 or not out.keys() & set(segment["pages"]):
            continue
        cut = _cut_by_page(SegmentBody.from_content(store.get_artifact_by_version_id(segment["version_id"]).content))
        nos = [numbers[p] for p in segment["pages"]]
        for i, page in enumerate(segment["pages"]):
            if page in out:
                before, after = nos[i - 1] if i else None, nos[i + 1] if i + 1 < len(nos) else None
                where = "，".join([f"接自第 {before} 页"] * bool(before) + [f"接到第 {after} 页"] * bool(after))
                out[page]["joined"].append({"segment_id": segment["segment_id"], "kind": JOINED, "nos": nos, "from": before, "to": after,
                                            "text": cut.get(page, ""), "words": f"这一段跨第 {'、'.join(map(str, nos))} 页，是同一段，{where}"})
    home = {(b["page_id"], b["label"]): s for s, b in _blocks_of(store, snapshot)}
    waiting = {d_doubts.seam_of(q) for q in snapshot["unreviewed_doubts"]}
    for seam_id, seam in snapshot["seams"].items():
        if seam.get("applied"):
            continue
        if seam["unapplied_reason"] == NOT_COPIED:
            kind, why = UNCOPIED, "那一页这次没有抄，接起来的样子还看不到"
        elif seam_id in snapshot["seam_outcomes"]:
            kind, why = OPEN, _OPEN_WORDS[snapshot["seam_outcomes"][seam_id]]
        elif seam_id in waiting:
            kind, why = OPEN, "还没有复看过"
        else:
            continue  # 复看定了：不是同一段
        for mine, other, side, said, ref in ((seam["prev_page_id"], seam["next_page_id"], "页末", seam["prev_tail"], seam["prev_block_ref"]),
                                             (seam["next_page_id"], seam["prev_page_id"], "页首", seam["next_head"], seam["next_block_ref"])):
            if mine in out:
                out[mine]["open"].append({
                    "seam_id": seam_id, "kind": kind, "side": side, "other": numbers[other], "said": said,
                    "segment_id": home.get((ref["page_id"], ref["label"])) if ref else None,
                    "words": f"{side}“{said}”和第 {numbers[other]} 页是不是同一段，{'还不知道' if kind == UNCOPIED else '待核'}：{why}"})
    for seam in snapshot["boundaries"].values():
        if seam["state"] != "unobserved":
            continue
        for mine, other, side in ((seam["prev_page_id"], seam["next_page_id"], "页末"), (seam["next_page_id"], seam["prev_page_id"], "页首")):
            if mine in out:
                out[mine]["open"].append({"seam_id": None, "kind": OPEN, "side": side, "other": numbers[other], "said": "", "segment_id": None,
                                          "words": f"{side}和第 {numbers[other]} 页是不是接着的，待核：这道接缝没有看成"})
    return out


def _cut_by_page(body: SegmentBody) -> dict[str, str]:
    """一段的字照印在哪一页分开；接缝时添的空格跟着前一截。"""
    cut: dict[str, str] = {}
    page = body.units[0].page_id
    for start, end, source in body.spans():
        page = source.page_id if source else page
        cut[page] = cut.get(page, "") + body.text[start:end]
    return cut


def _blocks_of(store: Any, snapshot: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """没接上的缝，两头那一块现在在哪一段里。没有这样的缝就不去翻全书。"""
    if all(s.get("applied") for s in snapshot["seams"].values()):
        return []
    made = store.get_artifacts_by_version_ids(s["version_id"] for s in snapshot["segments"])
    return [(s["segment_id"], b.to_dict()) for s in snapshot["segments"] for b in SegmentBody.from_content(made[s["version_id"]].content).source_blocks]
