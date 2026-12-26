"""原书是什么样交来的：PDF 直接办；别的格式先排成一份 PDF 再办，交来的原件一样留着，记下每一页从哪里来。

排成的那份 PDF 就是办书用的原件（d_flow.ORIGINAL_ID），排定以后不再重排；读者交来的那几份存在 given_1、given_2……名下。
直接交来 PDF 的书没有这份记录。
"""

from __future__ import annotations

from typing import Any

from . import d_draft as d

KIND = "source_map"


def check(content: dict[str, Any]) -> None:
    if not isinstance(content["format"], str) or not content["format"] or type(content["generated"]) is not bool:
        raise ValueError(f"{KIND} 要写明格式，和版面是不是程序排的")
    if [o.get("page") for o in content["origins"]] != list(range(1, len(content["origins"]) + 1)) or not all(
            isinstance(o.get("from"), str) and o["from"] for o in content["origins"]):
        raise ValueError(f"{KIND} 每一页都要写明来处，从第 1 页起一页不缺")
    if not content["files"] or not all(isinstance(f, dict) and set(f) == {"original_id", "name"} for f in content["files"]):
        raise ValueError(f"{KIND} 要写明原件存在哪里")
    if not isinstance(content["notes"], list):
        raise ValueError(f"{KIND} 的 notes 必须为列表")


def keep(store: Any, taken: Any) -> None:
    """建书时一起存下交来的原件和每页的来处。"""
    if taken.format == "pdf":
        return
    files = []
    for n, (name, data) in enumerate(taken.sources, start=1):
        store.add_original(f"given_{n}", name, data)
        files.append({"original_id": f"given_{n}", "name": name})
    with d.writing(store) as w:
        w.save(KIND, d.BOOK_ID, {"format": taken.format, "generated": taken.generated, "files": files, "notes": list(taken.notes),
                                 "origins": [{"page": o["page"], "from": o["from"]} for o in taken.origins]}, "opened")


def of(store: Any) -> dict[str, Any] | None:
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind=KIND)
    return None if rec is None else rec.content


def format_of(store: Any) -> str:
    kept = of(store)
    return "pdf" if kept is None else kept["format"]
