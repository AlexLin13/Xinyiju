"""带走一本书：一个网页、完整压缩包、现成整夹。只从健康的那一版取，不发请求，书库一个字不写。

- 一个网页：从发布过的那一版另取阅读内容，照名单留标签和属性，文字全部重新转义，图写成 data:，样式和脚本用这里自己的。
  原文库、整张原页、翻原页的层一样不带；没带的写明是哪几页、几处。
- 完整压缩包、整夹：照那一版的清单逐个文件搬，一个字节不改。压缩包另附说明、清单和定位。
- 都是先在目标旁边写一份临时的，核过才换成正式名字；同名的另取名，写不完就收掉自己那一份，原来的东西不碰。
- 核对在 takeaway_check，另走一条路，从库里算应当有什么。
"""
# 依 GNU AGPLv3 第 7 条，这里写进网页书的样式、脚本和说明文字另有附加许可，见 docs/许可/附加许可.txt。

from __future__ import annotations

import argparse
import base64
import hashlib
import itertools
import json
import os
import re
import shutil
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any

from . import book_app, e_store, page_images, r_state, search, takeaway_check
from . import commission as cm
from . import d_draft as d
from .d_deliver import read_snapshot
from .e_check import _Node, _Tree
from .pick import PickerBusy, pick
from .registry import WEB_ENTRY_FILE

ONE_FILE, ZIP, FOLDER = "one_file", "zip", "folder"
KINDS = {ONE_FILE: "一个网页", ZIP: "完整压缩包", FOLDER: "现成整夹"}
TAILS = {ONE_FILE: ".html", ZIP: ".zip", FOLDER: ""}
TEMP_PREFIX = ".新译局没写完-"
MIB = 1024 * 1024
BIG, TOO_BIG = 50 * MIB, 200 * MIB  # 单文件超过前一个先推荐压缩包，超过后一个不做
ROOM_LEAST, ROOM_SHARE = 1024 * MIB, 10  # 写完以后盘上至少还留 1 GiB，和新增量的十分之一，取大的
NEARLY_WHOLE = 0.8  # 裁图占到整页的几成，就当“几乎整页”，要读者确认过才带
SPARE_NAMES = {"说明.txt", "清单.json", "定位.json"}  # 压缩包里另附的几样

NOTES = ["图里可能有原书的字，不能当作匿名的。",
         "这是给人读的成品，不是书的备份：拿它不能接着翻译、改书或者对账。",
         "全在这台电脑上做，不联网，也不发给谁。"]


class CannotTake(ValueError):
    """带不走；话是说给读者听的。"""


# --- 取哪一版 ---


@dataclass(frozen=True)
class _Taking:
    """选定的那一版和它带得走的东西。"""

    version: str
    title: str
    record: dict[str, Any]
    folder: Path
    scope: str
    lacking: list[str]
    figures: dict[str, dict[str, Any]] = field(default_factory=dict)  # 图的段号 → {"page", "why"：不带的原因，空着就是带}


def _choose(store: Any, version: Any, with_figures: Any = ()) -> _Taking | None:
    """版不给就是现在这一版；一版也没有的交回空。"""
    if not isinstance(with_figures or [], (list, tuple)) or not all(isinstance(x, str) for x in with_figures or []):
        raise CannotTake("要带上哪几张图写得不对")
    version = version or book_app._web_facts(store)["current"]
    if version is None:
        return None
    record = search.web_record(store, version)
    basis = r_state.basis_of(store, record["production_id"])
    if basis is None or not basis.get("page_config"):
        raise CannotTake("缺少制作依据，不能核对这一版，未导出")
    lacking = [f"{x}还没有办齐，不在这一份里" for x in basis.get("basis", {}).get("欠着", [])]
    return _Taking(version, basis.get("title") or cm.book_title(store), record, e_store.web_dir(store) / version,
                   e_store.scope_of(store, record["production_id"]), lacking, _figures(store, record, set(with_figures or ())))


def _figures(store: Any, record: dict[str, Any], confirmed: set[str]) -> dict[str, dict[str, Any]]:
    """每张图带不带。整页放的不带；扩边后整页一律不带，近整页只认本次所选版的确认。"""
    if not record["figures"]:
        return {}
    if strange := confirmed - set(record["figures"]):
        raise CannotTake(f"{'、'.join(sorted(strange))} 不是这一版里的图")
    pinned = store.get_artifact_by_version_id(record["snapshot_version_id"]).content
    manifest = store.get_artifact_by_version_id(pinned["manifest_version_id"]).content
    pages = {p["page_id"]: p["source_page_no"] for p in manifest["pages"]}
    boxes = store.get_artifacts_by_version_ids(pinned["segment_versions"][sid] for sid in record["figures"])
    saved = r_state.basis_of(store, record["production_id"])
    if not saved:
        raise CannotTake("缺少本版裁图依据")
    config = page_images.PageImageConfig(**saved["page_config"])
    info, out = None, {}
    for sid, mode in record["figures"].items():
        content = boxes[pinned["segment_versions"][sid]].content
        why = ""
        if mode == "整页":
            why = "整页"
        else:
            if info is None:
                info = page_images.open_pdf_info(store.read_original_bytes(manifest["original_id"]))
            page = info.pages[pages[content["figure_page_id"]] - 1]
            share = page_images.figure_share(content["figure_box"], page, config)
            if share >= 1:
                why = "整页"
            elif share >= NEARLY_WHOLE and sid not in confirmed:
                why = "几乎整页"
        out[sid] = {"page": pages[content["figure_page_id"]], "why": why}
    return out


def _fault(store: Any, taking: _Taking, *, glance: bool = False) -> str:
    """这一版坏没坏，和制作、复用同一个判法；坏了的说哪里坏了。glance 只给看单子用，大小和时刻没变的不重读。"""
    if (fault := e_store.fault_of(store, taking.record, glance=glance)) is None:
        return ""
    kind, files = fault
    what = f"{kind}（{'、'.join(files[:3])}{f' 等 {len(files)} 个文件' if len(files) > 3 else ''}）" if files else kind
    return f"阅读版 {taking.version} 坏了：{what}。没有导出，也没有动它；请先修复这一版，或者另选一版"


def _sizes(store: Any, taking: _Taking) -> dict[str, int]:
    """每个文件多大。先读版还没抄出来的原页，照书里那一张算。"""
    spare = e_store.pages_in_book(store, taking.record)
    return {name: spare[name][1] if name in spare else (taking.folder / name).stat().st_size for name in taking.record["files"]}


def _taken_images(taking: _Taking, html: str) -> dict[str, str]:
    """要写进单文件的图：段号 → 文件名。只用来估大小；真写的时候认网页里那一张。"""
    shown = dict(re.findall(r'data-seg="(U\d+)"[^>]*>\s*(?:<[^>]*>\s*){0,3}?<img[^>]*? src="(figures/[^"]+)"', html))
    return {sid: shown[sid] for sid, x in taking.figures.items() if not x["why"] and sid in shown}


# --- 看：三种各多大、有什么、没有什么 ---


def look(store: Any, *, version: Any = None, with_figures: Any = ()) -> dict[str, Any]:
    taking = _choose(store, version, with_figures)
    if taking is None:
        return {"version": None, "title": cm.book_title(store), "scope": "", "lacking": [], "needs_make": True, "kinds": [], "notes": NOTES,
                "problem": "还没有做出阅读版，先生成一版才能导出。"}
    problem = _fault(store, taking, glance=True)
    out = {"version": taking.version, "title": taking.title, "scope": taking.scope, "lacking": taking.lacking, "needs_make": False,
           "problem": problem, "notes": NOTES, "kinds": []}
    return out if problem else {**out, "kinds": _kinds(store, taking)}


def _kinds(store: Any, taking: _Taking) -> list[dict[str, Any]]:
    sizes, html = _sizes(store, taking), (taking.folder / WEB_ENTRY_FILE).read_text(encoding="utf-8")
    images = _taken_images(taking, html)
    whole, single = sum(sizes.values()), _single_bytes(sizes, images.values())
    pack = whole + sum(len(f"{_plain_name(taking)}/{name}".encode()) * 2 + 120 for name in [*sizes, *SPARE_NAMES]) + 400 * len(sizes) + 4096
    big = single > BIG
    left = _left_out(taking, html)
    lack = f"，{'；'.join(taking.lacking)}" if taking.lacking else ""
    everything = ["这一版的正文和原注" if taking.scope == e_store.TEXT_ONLY else "这一版的全部正文、注和导读", f"{len(images) + sum(bool(x['why']) for x in taking.figures.values())} 处图" if taking.figures else "没有图",
                  f"{sum(n.startswith('pages/') for n in sizes)} 张整张原页，点得开、可以放大", "可展开的原文对照"]
    rows = [
        (ONE_FILE, single, single, not big, ["中文正文、题目和目录", "原注" if taking.scope == e_store.TEXT_ONLY else "原注，和已经收进书里的 AI 注、导读", f"{len(images)} 张裁图" if images else "没有带图",
                                             "没办成的地方和留在原位的原文，都照实写着"], left,
         f"做成一个网页最多要 {_size(single)}，超过单网页 {TOO_BIG // MIB} MiB 的限制，多数浏览器打不动，不做；请带完整压缩包" if single > TOO_BIG else "",
         f"只有一个文件，最多预留 {_size(single)}，写好多半小一些，到时报准数；双击就能读{lack}。" + ("文件偏大，建议改带完整压缩包。" if big else "")),
        (ZIP, pack, whole, big, [*everything, "打开说明、文件清单（带校验值）和段落定位"], [],
         "", f"最多预留 {_size(pack)}，写好再报准数；解压以后约 {_size(whole)}。要先解压，再双击里面的 {WEB_ENTRY_FILE}{lack}。"),
        (FOLDER, whole, whole, False, everything, [],
         "", f"和书里那一版一模一样的文件夹，正好 {_size(whole)}；发给别人要把整个文件夹一起给{lack}。")]
    return [{"kind": kind, "name": KINDS[kind], "bytes": size, "bytes_open": opened, "recommended": best, "contents": contents, "left_out": out,
             "why_not": why, "words": words, "file": f"{_plain_name(taking)}{TAILS[kind]}", "exact": kind == FOLDER} for kind, size, opened, best, contents, out, why, words in rows]


def _single_bytes(sizes: dict[str, int], images: Any) -> int:
    """图照 4×⌈字节/3⌉ 算，正文连模板照原来的入口文件算：删掉的原文对照比新样式多，不会估少。"""
    return sum(4 * -(-sizes[name] // 3) + 40 for name in images) + sizes[WEB_ENTRY_FILE] + len(_STYLE) + 8192


def _size(count: int) -> str:
    """和页面上 mib 同一个写法：同一个数两处不许写得不一样。"""
    return f"{count / (1024 * MIB):.2f} GiB" if count >= 1024 * MIB else f"{count / MIB:.1f} MiB" if count >= MIB else f"{max(int(count / 1024 + 0.5), 1)} KiB"


def _exact(count: int) -> str:
    return f"{count:,} 字节（{_size(count)}）"


def _left_out(taking: _Taking, html: str) -> list[dict[str, Any]]:
    """单文件里没有带的：是什么、在原书哪几页、几处。"""
    def row(what: str, pages: list[int], words: str, *, uid: str = "", can: bool = False) -> dict[str, Any]:
        return {"what": what, "id": uid, "pages": pages, "count": len(pages), "can_include": can, "words": words}

    out = []
    if pages := sorted(x["page"] for x in taking.figures.values() if x["why"] == "整页"):
        out.append(row("整页放的图", pages, f"整页放的图 {len(pages)} 处（原书第 {_numbers(pages)} 页），整页的都不带"))
    out += [row("几乎整页的裁图", [x["page"]], f"原书第 {x['page']} 页有一张裁图几乎占满整页，还没有人确认过它只是图；确认以后可以带上", uid=sid, can=True)
            for sid, x in taking.figures.items() if x["why"] == "几乎整页"]
    if lost := [int(n) for n in re.findall(r'<p class="lost">原书第 (\d+) 页', html)]:
        out.append(row("没抄出来的页", lost, f"没抄出来的 {len(lost)} 页（原书第 {_numbers(lost)} 页），原位写明，看不到原页"))
    tail = html.partition('<section class="empty-pages">')[2].partition("</section>")[0]
    if empty := [int(n) for n in re.findall(r"<li>原书第 (\d+) 页", tail)]:
        out.append(row("书末原页", empty, f"书末列着的没有正文的 {len(empty)} 页（原书第 {_numbers(empty)} 页），只写明，不放原页"))
    whole = sorted(int(n) for n in re.findall(r'<li><a href="pages/page-(\d+)\.png">', html))
    out.append(row("整张原页", whole, f"整张原页共 {len(whole)} 张都没有带；要对着原页读，请选完整压缩包"))
    return out


def _numbers(pages: list[int]) -> str:
    """5、6、7 说成 5–7。"""
    runs: list[list[int]] = []
    for n in sorted(set(pages)):
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return "、".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


# --- 单文件：取阅读内容，另拼一个网页 ---

_TAGS = frozenset("header main section nav div p h1 h2 h3 h4 h5 h6 ol ul li dl dt dd figure figcaption sup sub span details summary b strong em i br".split())
_VOID = {"br"}
_GONE_TAGS = {"script", "button"}                                    # 用不着的：脚本另有自己的
_GONE_CLASSES = {"src", "src-text", "viewer", "note-panel", "page-links", "page-index", "by-reader"}  # 原文对照、原页、翻页层
_ATTRS = ("id", "data-seg", "data-role", "data-state", "data-note", "data-item")
_PLAIN = re.compile(r"[A-Za-z0-9 _-]+")
_PAGE = re.compile(r"pages/page-(\d+)\.png")


@dataclass(frozen=True)
class _Image:
    """拼到这里要写进去的一张图；写的时候才读，不把全书的图都放在内存里。"""

    name: str


def _esc(text: str) -> str:
    return escape(text, quote=True).replace("\r", "&#13;")


class _Page:
    """把那一版网页的树抄成阅读用的一份。只认名单里的标签和属性，不认得的不猜，停下来说。"""

    def __init__(self, taking: _Taking) -> None:
        self.files, self.figures = taking.record["files"], taking.figures

    def copy(self, node: _Node) -> Iterator[str | _Image]:
        for kid in node.kids:
            yield from [_esc(kid)] if isinstance(kid, str) else self._element(kid)

    def _element(self, node: _Node) -> Iterator[str | _Image]:
        classes = set(node.get("class").split())
        if node.tag in _GONE_TAGS or classes & _GONE_CLASSES:
            return
        if node.tag == "img":
            yield from self._image(node)
        elif node.tag == "a":
            yield from self._link(node)
        elif node.tag in _TAGS:
            yield f"<{node.tag}{self._attributes(node)}>"
            if node.tag not in _VOID:
                yield from self.copy(node)
                yield f"</{node.tag}>"
        else:
            raise CannotTake(f"这一版网页里有不认得的部分（<{node.tag}>），不敢把它放进单文件；请带完整压缩包")

    @staticmethod
    def _attributes(node: _Node, extra: str = "") -> str:
        kept = [(k, node.get(k)) for k in _ATTRS if node.get(k)]
        if (css := node.get("class")) and _PLAIN.fullmatch(css):
            kept.insert(0, ("class", css))
        return "".join(f' {k}="{_esc(v)}"' for k, v in kept) + extra

    def _link(self, node: _Node) -> Iterator[str | _Image]:
        """书里跳来跳去的照留；翻原页的改成写明第几页的字。"""
        target = node.get("href")
        if target.startswith("#"):
            yield f'<a{self._attributes(node)} href="{_esc(target)}">'
            yield from self.copy(node)
            yield "</a>"
            return
        if node.text.startswith("看"):  # “看原书第几页”：看不了的，这句话也不留
            return
        page = _PAGE.fullmatch(target)
        yield f"<span{self._attributes(node)}" + (f' title="原书第 {int(page[1])} 页，这一份没有带原页">' if page else ">")
        yield from self.copy(node)
        yield "</span>"

    def _image(self, node: _Node) -> Iterator[str | _Image]:
        frame = node.up("figure.seg")
        sid = frame.get("data-seg") if frame is not None else ""
        src = node.get("src")
        if sid not in self.figures or src not in self.files:
            raise CannotTake("这一版网页里有一张说不清来处的图，不敢把它放进单文件；请带完整压缩包")
        page, why = self.figures[sid]["page"], self.figures[sid]["why"]
        if why or not src.startswith("figures/"):
            yield f'<p class="left-here">这里原来放的是原书第 {page} 页的{"整页图" if why == "整页" else "一张几乎占满整页的图"}，这一份没有带。</p>'
            return
        yield f'<div class="figure-box"><img class="figure" tabindex="0" role="button" title="点一下放大，再点一下还原" alt="原书第 {page} 页的图" src="'
        yield _Image(src)
        yield '"></div>'


def _one_file(taking: _Taking, html: str) -> Iterator[bytes]:
    """单文件的全部字节，一段一段交出来。"""
    tree = _Tree(html)
    body = next((n for n in tree.root.walk() if n.tag == "body"), None)
    if tree.faults or body is None:
        raise CannotTake("这一版网页读不通，做不成单文件；请带完整压缩包")
    stops = "".join(re.findall(r"#s-\d+ \.text\.table \{ tab-size: \d+em; \}", html))
    style = _STYLE + stops + "\n"
    policy = (f"default-src 'none'; img-src data:; style-src 'sha256-{_sha(style)}'; script-src 'sha256-{_sha(SCRIPT)}'; "
              "base-uri 'none'; form-action 'none'")
    page = _Page(taking)
    yield "\n".join([
        "<!DOCTYPE html>", '<html lang="zh-CN">', "<head>", '<meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">', '<meta name="referrer" content="no-referrer">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">', f"<title>{_esc(taking.title)}</title>",
        f"<style>{style}</style>", "</head>", "<body>", ""]).encode()
    for part in page.copy(body):
        if isinstance(part, _Image):
            yield b"data:image/png;base64," + base64.b64encode(_read(taking, part.name))
        else:
            yield part.encode()
    yield "\n".join(["", *_about_this(taking, html), f"<script>{SCRIPT}</script>", "</body>", "</html>", ""]).encode()


def _about_this(taking: _Taking, html: str) -> Iterator[str]:
    yield '<section class="this-copy">'
    yield "<h2>关于这一份</h2>"
    yield f"<p>取自阅读版 {taking.version}，是给人读的一个网页，不联网也能看。</p>"
    if taking.lacking:
        yield f"<p>{_esc('；'.join(taking.lacking))}。</p>"
    yield "<p>没有带进来的：</p>"
    yield f"<ul>{''.join(f'<li>{_esc(x["words"])}</li>' for x in _left_out(taking, html))}<li>逐段的原文对照</li></ul>"
    yield f"<p>{_esc(''.join(NOTES[:2]))}</p>"
    yield "</section>"


def _sha(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def _read(taking: _Taking, name: str) -> bytes:
    """照清单读一个文件，读到手的就核：核过以后才坏的也带不出去。"""
    data = (taking.folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != taking.record["files"][name]:
        raise CannotTake(f"阅读版 {taking.version} 的 {name} 和出的时候不一样，没有导出；请先修复这一版")
    return data


# --- 写到哪里 ---


def _plain_name(taking: _Taking) -> str:
    """能当文件名的书名，带版号。"""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", taking.title).strip(" .")[:60].strip(" .") or "成品"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = f"_{name}"
    return f"{name} {taking.version}"


def _room(place: Path, fresh: int) -> dict[str, Any]:
    """只说磁盘：和单网页 200 MiB 的限制、模型一次能装多少、Token 和金额都不相干。"""
    keep = max(ROOM_LEAST, fresh // ROOM_SHARE)
    free = shutil.disk_usage(place).free
    ok = free >= fresh + keep
    return {"free": free, "keep": keep, "ok": ok, "words": f"这个盘还剩 {_size(free)}；这一份最多占 {_size(fresh)}，写完另要留出 {_size(keep)}" if ok else
            f"那个盘放不下：这一份最多要 {_size(fresh)}，写完还要留出 {_size(keep)}，现在只剩 {_size(free)}"}


def _need_room(place: Path, fresh: int) -> None:
    if not (room := _room(place, fresh))["ok"]:
        raise CannotTake(f"{room['words']}。什么都没有写")


def _may_hold(store: Any, place: Path) -> None:
    """这个地方能不能放：得是现成的文件夹，不在任何一本书自己的夹里。选的、写的、敲命令的都过这一道。"""
    if not place.is_dir():
        raise CannotTake(f"没有这个文件夹：{place}")
    real = place.resolve()
    if real.is_relative_to(Path(store.book_dir).resolve()):
        raise CannotTake("不要存进这本书自己的文件夹，请另选一个地方")
    if any((up / book_app.BookStore.DB_FILENAME).is_file() for up in (real, *real.parents)):
        raise CannotTake("这是另一本书自己的文件夹，不要存进去，请另选一个地方")


def where(store: Any, place: Path, *, kind: str, version: Any = None, with_figures: Any = ()) -> dict[str, Any]:
    """写以前先说清：什么形式、会叫什么名字、放在哪里、最多占多少、盘上够不够。只看，不写。"""
    _may_hold(store, place)
    taking = _choose(store, version, with_figures)
    row = next(x for x in _kinds(store, taking) if x["kind"] == kind)
    return {"folder": str(place), "form": "一个文件夹" if kind == FOLDER else "一个文件", "file": _free_name(place, _plain_name(taking), TAILS[kind]).name, "reserve": row["bytes"],
            "exact": row["exact"], "room": _room(place, row["bytes"]), "left_over": sorted(p.name for p in place.iterdir() if p.name.startswith(TEMP_PREFIX))}


def _pack(store: Any, taking: _Taking, temp: Path) -> None:
    """压缩包：原样的网页和图，外加说明、清单、定位。图本来就压过，不再压。"""
    top = _plain_name(taking)
    segments = read_snapshot(store, taking.record["snapshot_version_id"])
    numbers = {p["page_id"]: p["source_page_no"] for p in segments["pages"]}
    anchors = search._anchors(store, taking.record)
    where = [{"段": s["segment_id"], "身份": s["role"], "位置": f"{WEB_ENTRY_FILE}#{anchors[s['segment_id']]}",
              "原书第几页": (pages := [numbers[p] for p in s["pages"]]), "原页": [f"pages/page-{n:04d}.png" for n in pages]}
             for s in segments["segments"]]
    spare = {"定位.json": json.dumps(where, ensure_ascii=False, indent=1), "说明.txt": _readme(taking)}
    files = {**taking.record["files"], **{k: hashlib.sha256(v.encode()).hexdigest() for k, v in spare.items()}}
    spare["清单.json"] = json.dumps({"书名": taking.title, "版": taking.version, "算法": "SHA-256", "文件": files}, ensure_ascii=False, indent=1)
    with zipfile.ZipFile(temp, "x") as pack:
        for name in taking.record["files"]:
            pack.writestr(f"{top}/{name}", _read(taking, name), zipfile.ZIP_STORED if name.endswith(".png") else zipfile.ZIP_DEFLATED)
        for name, text in spare.items():
            pack.writestr(f"{top}/{name}", text.encode(), zipfile.ZIP_DEFLATED)


def _readme(taking: _Taking) -> str:
    return "\r\n".join([
        f"《{taking.title}》中文版 {taking.version}", "",
        f"先把整个压缩包解压到一个文件夹，再双击里面的 {WEB_ENTRY_FILE}。不解压直接点开，图和原页会看不到。",
        "不联网也能看。pages 里是整张原页，figures 里是裁下来的图。", *([f"这一版还缺：{'；'.join(taking.lacking)}。"] if taking.lacking else []), "",
        "清单.json 列着每个文件的 SHA-256。想核对有没有传坏，可以在这个文件夹里打开 PowerShell，敲：",
        "Get-ChildItem -Recurse -File | Get-FileHash -Algorithm SHA256", "再和清单逐个比。", "",
        "定位.json 列着每一段在网页里的位置，和它印在原书第几页。", "", *NOTES[:2], ""])


def _write(temp: Path, parts: Iterator[bytes]) -> None:
    with temp.open("xb") as out:
        for part in parts:
            out.write(part)
        out.flush()
        os.fsync(out.fileno())


def take(store: Any, place: Path, *, kind: Any = ONE_FILE, version: Any = None, with_figures: Any = (), name: str | None = None) -> dict[str, Any]:
    """做一份放到 place 里。先写临时的、核过，再换成正式名字；中途有一处不对，收掉临时的，别的一样不动。"""
    kind = kind or ONE_FILE
    if kind not in KINDS:
        raise CannotTake(f"导出只有这几样：{'、'.join(KINDS.values())}")
    taking = _choose(store, version, with_figures)
    if taking is None:
        raise CannotTake("还没有做出阅读版，先生成一版才能导出")
    _may_hold(store, place)
    if problem := _fault(store, taking):
        raise CannotTake(problem)
    row = next(x for x in _kinds(store, taking) if x["kind"] == kind)
    if row["why_not"]:
        raise CannotTake(row["why_not"])
    _need_room(place, row["bytes"])
    if kind != ONE_FILE:  # 先读版没有另抄整张原页，整包、整夹要带的先抄齐；单文件用不着
        try:
            e_store.fill_pages(store, taking.version)
        except e_store.WebStoreError as exc:
            raise CannotTake(f"{exc}。没有导出") from exc
    temp = place / f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}"
    try:
        checked = _make(store, taking, kind, temp)
        target = _settle(temp, place, f"{_file_name(name) if name else _plain_name(taking)}", TAILS[kind])
    except OSError as exc:
        why = "那个文件夹不许写" if isinstance(exc, PermissionError) else "盘满了" if exc.errno == 28 or getattr(exc, "winerror", 0) == 112 else "写到一半出了错"
        raise CannotTake(f"{why}，没有写成：{place}。写了一半的那份收掉了，原来的东西都没有动") from exc
    finally:
        _clear(temp)
    size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) if kind == FOLDER else target.stat().st_size
    said = {ONE_FILE: "双击就能读，也可以直接发给别人。", ZIP: "先解压，再双击里面的 index.html。",
            FOLDER: f"双击里面的 {WEB_ENTRY_FILE}；要发给别人，把整个文件夹一起给，只发网页图会打不开。"}[kind]
    how = said + (f"这一份{'；'.join(taking.lacking)}。" if taking.lacking else "")
    return {"taken": str(target), "kind": kind, "name": target.name, "bytes": size, "version": taking.version, "checked": checked,
            "left_out": row["left_out"], "form": "一个文件夹" if kind == FOLDER else "一个文件", "folder": str(target.parent), "reserve": row["bytes"], "size": _exact(size),
            "how": how, "said": f"存好了：{target}，{_exact(size)}。{how}"}


def _make(store: Any, taking: _Taking, kind: str, temp: Path) -> list[str]:
    """写临时的那一份，读回来核。"""
    if kind == ONE_FILE:
        html = _read(taking, WEB_ENTRY_FILE).decode("utf-8")
        _write(temp, _one_file(taking, html))
        return takeaway_check.one_file(store, taking.record, temp, left={sid for sid, x in taking.figures.items() if x["why"]}, script=SCRIPT)
    if kind == ZIP:
        _pack(store, taking, temp)
        return takeaway_check.pack(taking.record, temp, _plain_name(taking), SPARE_NAMES)
    for name in taking.record["files"]:
        path = temp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_read(taking, name))
    return takeaway_check.folder(taking.record, temp)


def _file_name(name: str) -> str:
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or not name.strip(" .") or len(name) > 100:
        raise CannotTake("这个名字不能当文件名")
    return name.strip(" .")


def _settle(temp: Path, place: Path, name: str, tail: str) -> Path:
    """换成正式名字。同名的一律另取名；挑好以后别人抢先放了一份的，再往下挑。"""
    while True:
        target = _free_name(place, name, tail)
        try:
            os.rename(temp, target)
            return target
        except FileExistsError:
            continue


def _free_name(place: Path, name: str, tail: str) -> Path:
    names = (place / f"{name}{'' if n == 1 else f'（{n}）'}{tail}" for n in itertools.count(1))
    return next(x for x in names if not x.exists())


def _clear(temp: Path) -> None:
    """只收自己刚写的那一份。"""
    if temp.is_dir():
        shutil.rmtree(temp, ignore_errors=True)
    else:
        temp.unlink(missing_ok=True)


# --- 样式和脚本：固定字串，不拼书里的字 ---

_STYLE = """
* { box-sizing: border-box; }
:root { color-scheme: light dark; --paper: #FAF7F0; --ink: #252822; --quiet: #5d6058; --link: #294764; --warn: #963D2F; --line: #d9d3c5; }
@media (prefers-color-scheme: dark) {
  :root { --paper: #1C2229; --ink: #E8E4DD; --quiet: #b3b0a8; --link: #A9CFF4; --warn: #FFB19F; --line: #3b444f; }
}
html { background: var(--paper); }
.ways { margin: 0 0 32px; font-size: .8em; text-align: center; }
.ways a { display: inline-block; padding: 10px 12px; }
body {
  margin: 0; padding: 32px 20px 80px; background: var(--paper); color: var(--ink);
  font-family: Georgia, "Noto Serif SC", "Source Han Serif SC", "Songti SC", "SimSun", serif;
  font-size: 20px; line-height: 1.85; overflow-wrap: anywhere; -webkit-text-size-adjust: 100%; text-size-adjust: 100%;
}
body > * { max-width: 34em; margin-left: auto; margin-right: auto; }
h1 { margin: 32px 0 8px; font-size: 1.6em; line-height: 1.4; text-align: center; }
h2 { margin: 1.6em 0 .8em; font-size: 1.25em; line-height: 1.5; text-align: center; }
a { color: var(--link); }
a:focus-visible, summary:focus-visible, .figure:focus-visible { outline: 3px solid var(--link); outline-offset: 2px; }
.notice { margin: 0 0 32px; font-size: .8em; color: var(--quiet); text-align: center; }
.toc ol { list-style: none; padding-left: 1.4em; }
.toc > ol { padding-left: 0; }
.origin, .author { margin: 0 0 4px; font-size: .85em; color: var(--quiet); text-align: center; }
.toc-link { display: inline-block; padding: .15em 0; text-decoration: none; }
.aside, .notes, .ai-notes, .empty-pages, .about, .this-copy { margin-top: 48px; border-top: 1px solid var(--line); }
.seg { margin: 0 0 .9em; scroll-margin-top: 1em; }
.text { white-space: pre-wrap; tab-size: 8; }
.seg[data-role="正文"] > .text { text-indent: 2em; }
.seg[data-role="标题"] { margin: 2em 0 1.2em; text-align: center; }
h2.text { margin: 0; }
.untranslated, .left-here { margin: 0; font-size: .8em; color: var(--warn); }
.lost { margin: 0; }
.lost-page, .left-here { margin: 1.5em 0; padding: .8em; border: 1px dashed var(--line); text-align: center; }
sup { font-size: .65em; line-height: 0; vertical-align: super; }
.ref { padding: .5em .15em; text-decoration: none; }
.ref.ai { color: var(--warn); white-space: nowrap; }
.ref-dead { margin: 0 .15em; }
.gap { text-decoration: underline dotted; text-underline-offset: .25em; }
.text.table {
  max-width: 100%; margin: .5em 0; overflow-x: auto; white-space: pre; overflow-wrap: normal;
  font-family: "NSimSun", "SimSun", "Noto Sans Mono CJK SC", monospace; font-size: .85em; line-height: 1.6;
}
figure.seg { margin: 1.8em 0; text-align: center; }
.figure-box { overflow: auto; }
.figure { display: block; max-width: 100%; height: auto; margin: 0 auto .6em; cursor: zoom-in; }
.figure.actual { max-width: none; cursor: zoom-out; }
figcaption { font-size: .85em; line-height: 1.6; }
.note, .ai-note { font-size: .9em; padding-top: .4em; }
.note-head { margin: 0; font-size: .9em; color: var(--quiet); }
.back { margin: .2em 0 0; font-size: .8em; color: var(--quiet); }
.note-text, .guide-text { white-space: pre-wrap; }
.guide { margin-bottom: 32px; }
.guide-head { margin: 0 auto; width: fit-content; min-height: 44px; padding: 8px 12px; font-size: .8em; color: var(--quiet); cursor: pointer; }
.guide-text { margin: .8em 0; text-indent: 2em; }
.about, .empty-pages, .this-copy { font-size: .85em; }
.about dt { margin-top: .8em; font-weight: bold; }
.about dd { margin: 0; }
.about dd p { margin: 0; }
.about ul, .empty-pages ul, .this-copy ul { margin: 0; padding-left: 1.4em; }
@media (max-width: 480px) { body { padding: 16px 14px 48px; } }
"""

SCRIPT = """
(() => {
"use strict";
/* 只管一件事：点图放大、再点还原 */
const turn = (image) => { if (image) image.classList.toggle("actual"); };
document.addEventListener("click", (event) => turn(event.target.closest("img.figure")));
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const image = event.target.closest("img.figure");
  if (!image) return;
  event.preventDefault();
  turn(image);
});
})();
"""


# --- 命令行 ---

_SAID_KINDS = {"网页": ONE_FILE, "压缩包": ZIP, "整夹": FOLDER}
USAGE: dict[str, str] = {
    "带走": "带走 <书文件夹> [--到 <文件夹>] [--样 网页|压缩包|整夹] [--版 <v0001>] [--名 <文件名>] [--带上图 <段号> …]",
}


def add_arguments(action: str, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("folder", type=book_app._folder)
    parser.add_argument("--到", dest="place", type=book_app._folder)
    parser.add_argument("--样", dest="kind", choices=tuple(_SAID_KINDS))
    parser.add_argument("--版", dest="version")
    parser.add_argument("--名", dest="name")
    parser.add_argument("--带上图", dest="figures", nargs="+", default=[])


def _say(app: Any, args: argparse.Namespace) -> int:
    """不写放到哪里的，只报三种各多大、有什么、没有什么。"""
    with book_app.reading(args.folder) as store:
        try:
            if args.place is None:
                app.say("\n".join(_look_words(look(store, version=args.version, with_figures=args.figures), args.folder)))
                return book_app.OK
            got = take(store, args.place, kind=_SAID_KINDS.get(args.kind or "", ONE_FILE), version=args.version, with_figures=args.figures, name=args.name)
        except ValueError as exc:
            raise book_app.Halt(book_app.REFUSED, book_app._plain(exc)) from exc
    app.say("\n".join([got["said"], f"核过：{'，'.join(got['checked'])}。", *(["没有带的：", *(f"  - {x['words']}" for x in got["left_out"])] if got["left_out"] else []), *NOTES]))
    return book_app.OK


def _look_words(got: dict[str, Any], folder: Path) -> list[str]:
    if got["problem"]:
        return [got["problem"]]
    out = [f"《{got['title']}》阅读版 {got['version']}：", *(f"  还缺：{x}" for x in got["lacking"])]
    names = {v: k for k, v in _SAID_KINDS.items()}
    for x in got["kinds"]:
        out += [f"{x['name']}{'（建议）' if x['recommended'] else ''}：{x['why_not'] or x['words']}", f"  有：{'；'.join(x['contents'])}",
                *([f"  没有：{'；'.join(y['words'] for y in x['left_out'])}"] if x["left_out"] else []),
                "  " + book_app._command("带走", folder, "--样", names[x["kind"]], "--版", got["version"], "--到", "放到哪个文件夹")]
    return [*out, *got["notes"]]


ACTIONS: dict[str, Callable[[Any, argparse.Namespace], int]] = {"带走": _say}


# --- 工作台 ---


HOW = {"folder": "选一个文件夹：{}存进它里面（选的是文件夹，不是文件）", "type": "写一个文件夹：{}存进它里面"}


def _chosen(title: str, start: Path, how: str = "folder") -> Path | None:
    return pick(how, title, start if start.is_dir() else None)


def _plainly(work: Callable[[Any, Path, dict[str, Any]], dict[str, Any]]) -> Callable[[Any, Any, dict[str, Any]], dict[str, Any]]:
    def act(desk: Any, folder: Path | None, ask: dict[str, Any]) -> dict[str, Any]:
        from .workbench import Refused

        if folder is None or not isinstance(ask.get("book_id"), str):
            raise Refused("要说清是哪一本书，请回书架重新打开。")
        try:
            return work(desk, folder, ask)
        except (ValueError, PickerBusy) as exc:
            raise Refused(book_app._plain(exc)) from exc
    return act


def _look(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    with book_app.reading(folder) as store:
        return look(store, version=ask.get("version"), with_figures=ask.get("with_figures"))


def _take(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """目标由本机窗口选，网页不交路径：交来的 place 是 take_place 给的号；不带号的当场请读者选。选的时候书不开着。"""
    kind, seen = _asked_kind(desk, folder, ask)
    if ask.get("place") is None:
        place = _chosen(HOW["folder"].format(KINDS[kind]), Path.home())
        if place is None:
            return {"taken": None, "kind": kind, "name": "", "bytes": 0, "checked": [], "left_out": [], "said": "没有选地方，没有存。"}
    else:
        place = _held(desk, "take_places", ask["place"], ask["book_id"])
    with book_app.reading(folder) as store:
        got = take(store, place, kind=kind, version=seen["version"], with_figures=ask.get("with_figures"))
    return {**got, "id": _hold(desk, "taken_here", ask["book_id"], Path(got["taken"]))}


def _asked_kind(desk: Any, folder: Path, ask: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """要哪一样、现在带不带得走；带不走的在请读者选地方以前就说。"""
    kind, seen = ask.get("kind") or ONE_FILE, _look(desk, folder, ask)
    if why := "要导出哪一样写得不对" if kind not in KINDS else seen["problem"] or next(x["why_not"] for x in seen["kinds"] if x["kind"] == kind):
        raise CannotTake(why)
    return kind, seen


def _hold(desk: Any, what: str, book_id: str, path: Path) -> str:
    """路径只记在工作台内存里，网页拿到的是一个号；各记最近二十个。"""
    held = desk.__dict__.setdefault(what, {})
    number = uuid.uuid4().hex
    held[number] = (book_id, path)
    for old in list(held)[:-20]:
        del held[old]
    return number


def _held(desk: Any, what: str, number: Any, book_id: str) -> Path:
    whose, path = desk.__dict__.get(what, {}).get(number if isinstance(number, str) else "", (None, None))
    if whose != book_id:
        raise CannotTake("先前选的地方已经不记得了，请重新选一次")
    return path


def _place(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """请读者在本机窗口里选（或者写）放到哪个文件夹，交回写以前该看的几样。取消了什么都不变。"""
    kind, seen = _asked_kind(desk, folder, ask)
    how = ask.get("how") or "folder"
    if how not in HOW:
        raise CannotTake("选地方的办法写得不对")
    before = [path for whose, path in desk.__dict__.get("take_places", {}).values() if whose == ask["book_id"]]
    place = _chosen(HOW[how].format(KINDS[kind]), before[-1] if before else Path.home(), how)
    if place is None:
        return {"place": None, "said": "没有选地方，什么都没有写。"}
    with book_app.reading(folder) as store:
        told = where(store, place, kind=kind, version=seen["version"], with_figures=ask.get("with_figures"))
    return {"place": {"id": _hold(desk, "take_places", ask["book_id"], place), **told}, "said": ""}


def _reveal(desk: Any, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
    """打开放着成品的文件夹。只认这一回工作台自己写出来的那几份，不认路径。"""
    path = _held(desk, "taken_here", ask.get("id"), ask["book_id"])
    if not path.exists():
        raise CannotTake(f"那一份已经不在原处了：{path}")
    os.startfile(path.parent)
    return {"revealed": str(path.parent)}


LOOK: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"takeaway": _plainly(_look)}
DO: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {"take_place": _plainly(_place), "take_away": _plainly(_take), "take_reveal": _plainly(_reveal)}
