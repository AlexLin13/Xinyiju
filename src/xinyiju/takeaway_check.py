"""带走的那一份打开重核。应当有什么从库里自己算，不听拼的那一方说；不导入 takeaway。

单文件：从磁盘上的字节重新解析，段、原注、AI 注、导读、图逐项和库里比字、比数；目录每条的字和去处、卷首的书名作者和声明、
书末说明各节、跳来跳去的链接、全书各样东西的先后，和发布过的那一版（先核过散列）从头比到尾。再查有没有外链、脚本、整页图、
原文对照、书号和本机路径。压缩包和整夹：照那一版的清单逐个核散列，多一个少一个都不行，网页里点得到的都在里面。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import zipfile
from collections import Counter
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from . import r_state
from .models import GAP_MARKER_RE, NOTE_MARKER_RE

_MARKS = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
_DATA = re.compile(rb'src="data:image/png;base64,([A-Za-z0-9+/=]*)"')
_ALLOWED = frozenset("html head meta title style body header main section nav div p h1 h2 h3 h4 h5 h6 a ol ul li dl dt dd figure figcaption img sup sub "
                     "span details summary b strong em i br script".split())
_ATTRS = frozenset("lang charset name content http-equiv class id href src alt title tabindex role data-seg data-role data-state data-note data-item".split())
_VOID = {"meta", "img", "br"}
_STYLE_BANNED, _SCRIPT_BANNED = ("url(", "@import", "//"), ("http", "fetch", "XMLHttp", "WebSocket", "import", "eval", "location", "open(")
_SHOWS_SOURCE = ("没译成", "不译")


class CopyWrong(ValueError):
    """带走的这一份核不过，没有交出去。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"做出来的这一份核不过，没有交给你，原来的东西都没有动：{'；'.join(problems[:5])}{'……' if len(problems) > 5 else ''}")


class _Seen(HTMLParser):
    """照文件先后记下看见的东西。"""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, set[str], str]] = []  # （标签, 类, 段号）
        self.open: list[list[str] | None] = []            # 和 stack 一一对着：这一层的字记到 told 的哪一条
        self.problems: list[str] = []
        self.ids: Counter[str] = Counter()
        self.links: list[str] = []
        self.images: list[tuple[str, str]] = []           # （段号, 放的是第几张）
        self.metas: list[dict[str, str | None]] = []
        self.segments: dict[str, dict[str, Any]] = {}
        self.notes: list[str] = []
        self.guide: list[str] = []
        self.told: list[list[str]] = []                   # 照先后：（哪一样, 去处或哪一项, 写什么），给两份比
        self.raw = {"script": [], "style": []}
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        classes = set((given.get("class") or "").split())
        sid = self.stack[-1][2] if self.stack else ""
        if tag not in _ALLOWED:
            self.problems.append(f"有不该有的 <{tag}>")
        if strange := set(given) - _ATTRS:
            self.problems.append(f"<{tag}> 带着不该有的 {'、'.join(sorted(strange))}")
        if given.get("id"):
            self.ids[given["id"]] += 1
        if "href" in given:
            self.links.append(given["href"] or "")
        if tag == "meta":
            self.metas.append(given)
        if given.get("data-seg") and given.get("data-role"):
            sid = given["data-seg"]
            if sid in self.segments:
                self.problems.append(f"段 {sid} 出现了两次")
            self.segments[sid] = {"role": given["data-role"], "state": given.get("data-state"), "text": "", "all": ""}
        if tag == "img":
            self.images.append((sid, given.get("src") or ""))
        elif "src" in given:
            self.problems.append(f"<{tag}> 带着 src")
        if "ai-note" in classes:
            self.notes.append("")
        if "guide-text" in classes:
            self.guide.append("")
        if tag in self.raw:
            self.raw[tag].append("")
        if (what := self._what(tag, classes, given)) is not None:
            self.told.append([*what, ""])
        if tag not in _VOID:
            self.stack.append((tag, classes, sid))
            self.open.append(None if what is None else self.told[-1])

    def _what(self, tag: str, classes: set[str], given: dict[str, str | None]) -> tuple[str, str] | None:
        """读者看得见、两份都该有的：是哪一样，点了到哪里。带走时另加的那一节不算。"""
        around = {t for t, _, _ in self.stack} | set().union(*(c for _, c, _ in self.stack)) if self.stack else set()
        href = given.get("href") or ""
        if "this-copy" in around | classes:
            return None
        if given.get("data-seg") and given.get("data-role"):
            return "正文次序", given["data-seg"]
        if "toc-link" in classes:
            return "目录", href
        if tag == "a" and href.startswith("#"):
            return "页内链接", href
        if tag == "h1" or (tag == "p" and "front" in around):
            return "卷首", tag if tag == "h1" else " ".join(sorted(classes))
        if tag in ("dt", "dd"):
            return "书末说明", given.get("data-item") or ""
        if (tag == "h2" and "text" not in classes) or (tag == "li" and "empty-pages" in around) or classes & {"lost", "note-head", "guide-head"}:
            return "各节", ""
        return None

    def handle_endtag(self, tag: str) -> None:
        if self.open:
            self.open.pop()
        if not self.stack or self.stack.pop()[0] != tag:
            self.problems.append(f"</{tag}> 没有配平")

    def handle_comment(self, data: str) -> None:
        self.problems.append("有网页注释")

    def handle_data(self, data: str) -> None:
        if not self.stack:
            return
        tag, _, sid = self.stack[-1]
        if tag in self.raw:
            self.raw[tag][-1] += data
            return
        within = set().union(*(c for _, c, _ in self.stack))
        if not ("page-link" in within and data.startswith("看")):  # “看原书第几页”：单文件点不开，这句话本来就不带
            for one in self.open:
                if one is not None and one[0] != "正文次序":  # 段里的字另和库里比
                    one[2] += data
        if sid:
            one = self.segments[sid]
            one["all"] += data
            if "text" in within and "gap" not in within and not any(t == "sup" for t, _, _ in self.stack):
                one["text"] += data
        if "note-text" in within and self.notes:
            self.notes[-1] += data
        if "guide-text" in within:
            self.guide[-1] += data


def one_file(store: Any, record: dict[str, Any], path: Path, *, left: set[str], script: str) -> list[str]:
    """核单文件。left 是没带的图；script 是那几行固定的脚本。对得上交回几句“核过什么”，对不上抛 CopyWrong。"""
    digests: list[str] = []

    def out(m: re.Match[bytes]) -> bytes:
        try:
            digests.append(hashlib.sha256(base64.b64decode(m[1], validate=True)).hexdigest())
        except binascii.Error:
            digests.append("")
        return f'src="#{len(digests)}"'.encode()

    text = _DATA.sub(out, path.read_bytes()).decode("utf-8")  # 图先换成第几张再解成文字，几十兆的图不在内存里再翻一倍
    seen = _Seen(text)
    problems, wrong = list(dict.fromkeys(seen.problems)), []
    if [src for _, src in seen.images] != [f"#{n + 1}" for n in range(len(digests))]:
        problems.append("有图不是写在这个文件里的")
    if bad := [x for x in seen.links if not x.startswith("#") or x[1:] not in seen.ids]:
        problems.append(f"有 {len(bad)} 个链接通到外面或者没有落处，头一个是 {bad[0][:60]}")
    if doubled := [x for x, n in seen.ids.items() if n > 1]:
        problems.append(f"有重复的位置 {doubled[0]}")
    policy = next((m.get("content") or "" for m in seen.metas if m.get("http-equiv") == "Content-Security-Policy"), "")
    if "default-src 'none'" not in policy or "img-src data:;" not in policy or "http" in policy or len([m for m in seen.metas if "http-equiv" in m]) != 1:
        problems.append("没有写明不许联网")
    if seen.raw["script"] != [script] or any(x in script for x in _SCRIPT_BANNED):
        problems.append("脚本和定好的不一样")
    if len(seen.raw["style"]) != 1 or any(x in seen.raw["style"][0] for x in _STYLE_BANNED):
        problems.append("样式里有外面的东西")
    if any(len(x) >= 6 and x in text for x in (store.get_book_meta()["book_id"], str(store.book_dir), Path(store.book_dir).as_uri())):
        problems.append("里面写着书号或者这台电脑上的路径")

    pinned = store.get_artifact_by_version_id(record["snapshot_version_id"]).content["segment_versions"]
    sources = store.get_artifacts_by_version_ids(pinned.values())
    words = store.get_artifacts_by_version_ids(s["translation_version_id"] for s in record["segments"].values() if s["translation_version_id"])
    if set(seen.segments) != set(record["segments"]):
        problems.append(f"段数对不上：应有 {len(record['segments'])}，实有 {len(seen.segments)}")
    for sid, state in record["segments"].items():
        got, seg = seen.segments.get(sid), sources[pinned[sid]].content
        if got is None:
            continue
        due = words[state["translation_version_id"]].content["translation"] if state["translation_version_id"] else \
            seg["text"] if state["state"] in _SHOWS_SOURCE else ""
        if (got["role"], got["state"], got["text"]) != (seg["role"], state["state"], _MARKS.sub("", due)):
            wrong.append(sid)
        plain = _MARKS.sub("", seg["text"]).strip()
        if state["state"] not in _SHOWS_SOURCE and len(plain) >= 20 and plain not in due and plain in got["all"]:
            problems.append(f"段 {sid} 把原文也带进来了")
    if wrong:
        problems.append(f"有 {len(wrong)} 段的字和这一版书稿不一样：{'、'.join(wrong[:5])}")

    figures = [sid for sid in seen.segments if seen.segments[sid]["role"] == "图" and sid not in left]
    if [sid for sid, _ in seen.images] != figures or set(record["figures"]) != set(figures) | left:
        problems.append(f"图的处数对不上：应有 {len(record['figures']) - len(left)}，实有 {len(seen.images)}")
    crops = Counter(h for name, h in record["files"].items() if name.startswith("figures/"))
    if Counter(digests) - crops:
        problems.append("有图不是这一版裁好的那一张")
    if set(digests) & {h for name, h in record["files"].items() if name.startswith("pages/")}:
        problems.append("把整张原页带进来了")
    notes, guide, whole = _annotated(store, record)
    if notes is not None and Counter(x.strip("\n") for x in seen.notes) != Counter(notes):
        problems.append(f"AI 注对不上：应有 {len(notes)} 条，实有 {len(seen.notes)} 条")
    if guide is not None and seen.guide != guide:
        problems.append(f"导读对不上：应有 {len(guide)} 段，实有 {len(seen.guide)} 段")
    problems += _unlike(whole.told, seen.told)
    if problems:
        raise CopyWrong(problems)
    printed = sum(s["role"] == "原注" for s in seen.segments.values())
    return [f"正文 {len(seen.segments)} 段和书稿一字不差", f"原注 {printed} 条", f"AI 注 {len(seen.notes)} 条", f"导读 {len(seen.guide)} 段",
            f"目录 {sum(x[0] == '目录' for x in seen.told)} 条", f"图 {len(seen.images)} 处", "没有外链，断网也能看"]


def _unlike(want: list[list[str]], got: list[list[str]]) -> list[str]:
    """和那一版比：先一样一样比有没有少、改，都不缺再比先后。"""
    problems = []
    for kind in dict.fromkeys(x[0] for x in [*want, *got]):
        a, b = ([x for x in side if x[0] == kind] for side in (want, got))
        if a == b:
            continue
        if kind == "正文次序" and sorted(a) == sorted(b):
            problems.append("正文各段的先后和那一版不一样")
            continue
        n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        there, here = (f"“{side[n][2][:30]}”{f'→{side[n][1]}' if side[n][1] else ''}" if n < len(side) else "没有了" for side in (a, b))
        problems.append(f"{kind}对不上：应有 {len(a)} 条，实有 {len(b)} 条；第 {n + 1} 条应当是{there}，实际是{here}")
    return problems or (["各样东西的先后和那一版不一样"] if want != got else [])


def _annotated(store: Any, record: dict[str, Any]) -> tuple[list[str] | None, list[str] | None, _Seen]:
    """这一版该有哪几条 AI 注、导读哪几段；连同发布过的那一版网页。缺少依据、那一版动过的，拒绝交付。"""
    from .e_store import web_dir

    entry = (web_dir(store) / record["web_version"] / "index.html").read_bytes()
    if hashlib.sha256(entry).hexdigest() != record["files"]["index.html"]:
        raise ValueError("那一版网页和发布时记下的不一样，没有可比的")
    saved = r_state.basis_of(store, record["production_id"])
    if saved is None:
        raise ValueError("缺少制作依据，无法核对导出内容")
    basis = saved["basis"]
    notes = store.get_artifacts_by_version_ids(v for _, v in basis.get("注", ()))
    guide = store.get_artifact_by_version_id(basis["导读"]) if basis.get("导读") else None
    return [r.content["text"] for r in notes.values()], list(guide.content["paragraphs"]) if guide else [], _Seen(entry.decode("utf-8"))


# --- 整包、整夹 ---


def _files(record: dict[str, Any], names: list[str], read: Callable[[str], bytes], spare: set[str] = frozenset()) -> list[str]:
    """names 是里面实有的文件。交回哪里不对。"""
    want, problems = record["files"], []
    if len(names) != len(set(names)) or set(names) != {*want, *spare}:
        problems.append(f"文件对不上清单：多了 {sorted(set(names) - {*want, *spare})[:3]}，少了 {sorted({*want, *spare} - set(names))[:3]}")
        return problems
    if bad := [n for n, h in want.items() if hashlib.sha256(read(n)).hexdigest() != h]:
        problems.append(f"{'、'.join(bad[:3])} 和那一版的不一样")
    html = read("index.html").decode("utf-8")
    links = re.findall(r'(?:src|href)="([^"#][^"]*)"', html)
    if out := [x for x in links if x not in want]:
        problems.append(f"网页里有通到外面的 {out[0][:60]}")
    return problems


def pack(record: dict[str, Any], path: Path, top: str, spare: set[str]) -> list[str]:
    with zipfile.ZipFile(path) as opened:
        names = [n.removeprefix(f"{top}/") for n in opened.namelist()]
        if any(not n.startswith(f"{top}/") for n in opened.namelist()):
            raise CopyWrong(["压缩包里的东西不在一个文件夹里"])

        def read(name: str) -> bytes:
            return opened.read(f"{top}/{name}")

        problems = _files(record, names, read, spare)
        if not problems:
            told = json.loads(read("清单.json"))["文件"]
            if set(told) != set(names) - {"清单.json"} or any(hashlib.sha256(read(n)).hexdigest() != h for n, h in told.items() if n not in record["files"]) \
                    or any(told[n] != h for n, h in record["files"].items()):
                problems.append("清单和包里的文件对不上")
    if problems:
        raise CopyWrong(problems)
    return _all_there(record)


def folder(record: dict[str, Any], path: Path) -> list[str]:
    names = [p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()]
    if problems := _files(record, names, lambda name: (path / name).read_bytes()):
        raise CopyWrong(problems)
    return _all_there(record)


def _all_there(record: dict[str, Any]) -> list[str]:
    pages = sum(n.startswith("pages/") for n in record["files"])
    return [f"{len(record['files'])} 个文件逐个核过，和这一版一个字节不差", f"整张原页 {pages} 张", f"裁图 {len(record['files']) - pages - 1} 张", "网页里点得到的都在里面"]
