"""旧案摘记：读者从办过的书里选一条，写明问题、做法、教训、适用条件，存成人能直接读的文本；和准不准带给另一本书的模型。

- 一案一个文件，放在书架根的“图书馆”文件夹。查的时候现读这些文件；旁边的“目录.md”只给人翻，删了会照文件重写。
- 更正和撤回都在原文件里留着旧话、时间和缘由，不删。摘记只是参考，用过几次、抄过几条都不算它更可信，也不记这个数。
- 带给模型默认是关的。每本书单独准、点名准哪几案；只在这本书自己识完书以后，只给通书这一道，只给四样写好的话，
  不带别的书的原文、书名、位置、账。连接是外部服务的一律不带。发出前那一刻在派工领活的同一个事务里再核一次。
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from . import commission as cm
from . import d_draft as d
from . import place, search
from .find import check_words, find_text
from .front_desk import readable, scouted

FORMAT = "新译局旧案 1"
USABLE, CORRECTED, WITHDRAWN = "可用", "已更正", "已撤回"
FIELDS = {"problem": "问题", "practice": "做法", "lesson": "教训", "conditions": "适用条件"}
INDEX_FILE = "目录.md"
MAX_FIELD, MAX_QUOTE, MAX_GRANTED = 1000, 120, 10
OUTSIDE_WORDS = "外送禁用：这本书连的是外部服务，翻译案例不带出去"
_FILE_RE = re.compile(r"C\d{4,}\.md")
_SOURCE = {"book_id": "书号", "title": "书名", "other_titles": "别的书名", "web_version": "网页版", "kind": "类别", "artifact_kind": "存在哪里", "object_id": "对象",
           "part": "细目", "place": "位置", "version_id": "依据版本", "digest": "依据校验"}
_lock = threading.Lock()


class CaseError(ValueError):
    """说给读者听的：这件事办不了和为什么。"""


@dataclass(frozen=True)
class Case:
    case_id: str
    status: str
    revision: int
    problem: str
    practice: str
    lesson: str
    conditions: str
    quote: str
    source: dict[str, str]
    added: str
    changes: str   # 更正史，照文件里的样子

    @property
    def told(self) -> dict[str, str]:
        """能给模型看的全部内容。"""
        return {k: getattr(self, k) for k in FIELDS}

    @property
    def digest(self) -> str:
        return cm.token_of({"案": self.case_id, "版": self.revision, **self.told})


# --- 文件 ---


def _shield(text: str) -> str:
    """正文里行首的 # 前面加反斜线，不会被当成本文件自己的标题。"""
    return re.sub(r"(?m)^(\\*#)", r"\\\1", text)


def _unshield(text: str) -> str:
    return re.sub(r"(?m)^\\(\\*#)", r"\1", text)


def _write_words(case: Case) -> str:
    head = " ".join(case.problem.split())
    lines = [f"# {case.case_id}　{head[:40]}{'…' if len(head) > 40 else ''}", "",
             f"> 格式：{FORMAT}", f"> 状态：{case.status}", f"> 第几版：{case.revision}", f"> 记下的时间：{case.added}", ""]
    for key, name in FIELDS.items():
        lines += [f"## {name}", "", _shield(getattr(case, key)), ""]
    lines += ["## 来源", "", *(f"- {name}：{case.source[key]}" for key, name in _SOURCE.items()), "",
              "## 依据原话", "", _shield(case.quote), "", "## 更正史", "", case.changes or "没有改过。", ""]
    return "\n".join(lines)


def _read_words(case_id: str, text: str) -> Case:
    """照本文件的写法读回来；缺了哪样就抛 CaseError。"""
    pieces = re.split(r"(?m)^## (问题|做法|教训|适用条件|来源|依据原话|更正史)[ \t]*$", text.replace("\r\n", "\n"))
    parts = {name: body.strip() for name, body in zip(pieces[1::2], pieces[2::2])}
    told = dict(re.findall(r"(?m)^> (格式|状态|第几版|记下的时间)：(.*?)[ \t]*$", pieces[0]))
    source = dict(re.findall(r"(?m)^- ([^：\n]+)：(.*)$", parts.get("来源", "")))
    if len(pieces[1::2]) != len(parts) or not {*FIELDS.values(), "来源", "依据原话", "更正史"} <= set(parts) \
            or told.get("格式") != FORMAT or told.get("状态") not in (USABLE, CORRECTED, WITHDRAWN) \
            or not re.fullmatch("[1-9][0-9]{0,5}", told.get("第几版", "")) or not set(_SOURCE.values()) <= set(source):
        raise CaseError("文件的写法读不懂，可能手改过，缺了几样")
    changes = parts["更正史"]
    return Case(case_id, told["状态"], int(told["第几版"]), **{k: _unshield(parts[name]) for k, name in FIELDS.items()},
                quote=_unshield(parts["依据原话"]), source={k: source[name].strip() for k, name in _SOURCE.items()},
                added=told.get("记下的时间", ""), changes="" if changes == "没有改过。" else changes)


def _files(library: Path) -> list[Path]:
    if not library.is_dir():
        return []
    return sorted((p for p in library.iterdir() if _FILE_RE.fullmatch(p.name) and p.is_file()), key=lambda p: int(p.stem[1:]))


def load(library: Path, case_id: Any) -> Case:
    """读一案。只认“C 加数字”的号，不拼别的路径。"""
    if not isinstance(case_id, str) or not _FILE_RE.fullmatch(f"{case_id}.md"):
        raise CaseError(f"没有这一案：{case_id}")
    path = library / f"{case_id}.md"
    try:
        if path.resolve() != library.resolve() / path.name:
            raise CaseError(f"{case_id} 的文件不在图书馆里")
        return _read_words(case_id, path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CaseError(f"没有这一案：{case_id}") from exc
    except (OSError, UnicodeError) as exc:
        raise CaseError(f"{case_id} 的文件打不开") from exc


def _replace_file(path: Path, text: str) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def write_index(library: Path) -> None:
    """给人翻的目录。全从各案的文件来，没有任何地方读它。"""
    lines = ["# 图书馆目录", "", "> 照旁边各案的文件写成，删了会再写一份；要看全文请打开那一案的文件。", ""]
    for path in _files(library):
        try:
            case = load(library, path.stem)
            lines.append(f"- [{case.case_id}]({path.name})（{case.status}）{' '.join(case.problem.split())}——《{case.source['title']}》")
        except CaseError as exc:
            lines.append(f"- [{path.stem}]({path.name})（{exc}）")
    _replace_file(library / INDEX_FILE, "\n".join(lines) + "\n")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


def _fields(given: dict[str, Any]) -> dict[str, str]:
    out = {}
    for key, text in given.items():
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_FIELD or "\x00" in text:
            raise CaseError(f"“{FIELDS[key]}”要写，最多 {MAX_FIELD} 个字")
        out[key] = "\n".join(line.rstrip() for line in text.strip().splitlines())
    return out


# --- 选入、更正、撤回 ---


def _digest(shown: str) -> str:
    return cm.token_of({"依据": shown})


def _evidence(store: Any, version: str | None, obj: Any, quote: Any) -> tuple[dict[str, str], str]:
    """核来源：那一版的那一处确有这句话。出处、页都由程序写，不听读者说。"""
    if not isinstance(obj, dict) or not all(isinstance(obj.get(k, ""), str) for k in ("kind", "id", "part")):
        raise CaseError("没有说清依据是书里的哪一处")
    if not isinstance(quote, str) or not quote.strip() or len(quote) > MAX_QUOTE:
        raise CaseError(f"依据原话要摘一句，最多 {MAX_QUOTE} 个字")
    found = search.item_at(store, version, obj.get("kind", ""), obj.get("id", ""), obj.get("part", ""))
    if found is None:
        raise CaseError("书里找不到这一处，请重新从检索结果里选")
    item, shown, place = found
    at = find_text(shown, quote)
    if not at:
        raise CaseError("这一处没有这句话。原话要照书里的字摘")
    title, known = " ".join(cm.book_title(store).split()), scouted(store)
    others = [" ".join(x.split()) for x in (store.get_book_meta()["title"], known["title"] if known else "")]
    return ({"book_id": store.get_book_meta()["book_id"], "title": title, "web_version": version or "",
             "other_titles": "｜".join(dict.fromkeys(x for x in others if x and x != title)),
             "kind": item.kind if not item.side or item.kind == item.side else f"{item.kind}·{item.side}",
             "artifact_kind": item.artifact_kind, "object_id": item.object_id, "part": item.part, "place": place,
             "version_id": str(item.version_id or ""), "digest": _digest(shown)}, shown[at[0][0]:at[0][1]])


def add(library: Path, store: Any, *, obj: dict[str, Any], quote: str, version: str | None = None, **told: str) -> Case:
    """从一本书选一条。obj 照检索结果里的 object（kind、id、part），version 是网页版号，不给就是现稿。"""
    if set(told) != set(FIELDS):
        raise CaseError(f"四样都要写：{'、'.join(FIELDS.values())}")
    words = _fields(told)
    source, quote = _evidence(store, version, obj, quote)
    library.mkdir(parents=True, exist_ok=True)
    with _lock:
        number = max((int(p.stem[1:]) for p in _files(library)), default=0) + 1
        while True:
            case = Case(f"C{number:04d}", USABLE, 1, **words, quote=quote, source=source, added=_now(), changes="")
            try:
                with (library / f"{case.case_id}.md").open("x", encoding="utf-8") as f:
                    f.write(_write_words(case))
                break
            except FileExistsError:  # 另一个窗口刚占了这个号
                number += 1
        write_index(library)
    return case


def _change(library: Path, case_id: Any, reason: Any, what: str, new: Callable[[Case], Case]) -> Case:
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_FIELD:
        raise CaseError("要写明缘由")
    with _lock:
        old = load(library, case_id)
        if old.status == WITHDRAWN:
            raise CaseError(f"{old.case_id} 已经撤回了，不能再改；要再用请另记一案")
        case = replace(new(old), revision=old.revision + 1)
        lines = [f"### {_now()}　{what}（第 {old.revision} 版到第 {case.revision} 版）", "", f"缘由：{' '.join(reason.split())}"]
        before = {**{FIELDS[k]: getattr(old, k) for k in FIELDS if getattr(old, k) != getattr(case, k)},
                  **({"依据原话": old.quote} if old.quote != case.quote else {})}
        if old.source != case.source:
            before["依据"] = f"《{old.source['title']}》{old.source['web_version'] or '当时的现稿'}，{old.source['place']}，校验 {old.source['digest']}"
        for name, words in before.items():
            lines += ["", f"原来的{name}：", "", *(f"> {line}" for line in words.splitlines())]
        case = replace(case, changes="\n\n".join(x for x in (old.changes, "\n".join(lines)) if x))
        _replace_file(library / f"{old.case_id}.md", _write_words(case))
        write_index(library)
    return case


def correct(library: Path, case_id: str, *, reason: str, store: Any = None, obj: dict[str, Any] | None = None,
            quote: str | None = None, version: str | None = None, **told: str) -> Case:
    """更正：改哪几样就给哪几样，旧话留在更正史里。

    给了来源那本书（store）就照它重新核一遍依据：不另说是哪一处、哪句话的，沿用原来的。先前准带给模型的，要重新准。
    """
    if set(told) - set(FIELDS):
        raise CaseError("只能改问题、做法、教训、适用条件")
    words = _fields({k: v for k, v in told.items() if v is not None})
    if not words and store is None:
        raise CaseError("没有写要改什么")

    def new(old: Case) -> Case:
        case = replace(old, status=CORRECTED, **words)
        if store is not None:
            if store.get_book_meta()["book_id"] != old.source["book_id"]:
                raise CaseError("这不是这一案来源的那本书，不能拿它重新核依据")
            was = {"kind": old.source["artifact_kind"], "id": old.source["object_id"], "part": old.source["part"]}
            source, said = _evidence(store, version, obj or was, quote or old.quote)
            case = replace(case, source=source, quote=said)
        return case

    return _change(library, case_id, reason, "更正", new)


def withdraw(library: Path, case_id: str, *, reason: str) -> Case:
    return _change(library, case_id, reason, "撤回", lambda old: replace(old, status=WITHDRAWN))


# --- 查 ---


def _source_now(case: Case, copies: Callable[[str], list[Path]], reading: Callable[[Path], Any]) -> tuple[str, str]:
    """来源的书还找不找得到，那条依据是不是还是选它时的样子；和那本书现在的书名（找不到就空）。"""
    places, title = copies(case.source["book_id"]), ""
    if not places:
        return f"来源的书《{case.source['title']}》现在找不到，核不了依据", ""
    for place in places:
        with reading(place) as store:
            title = title or cm.book_title(store)
            item = search.item_now(store, case.source["artifact_kind"], case.source["object_id"], case.source["part"])
            if item is not None:
                segments = d.adopted(store, "segment") if "[[" in item.text else {}
                if _digest(readable(item.text, segments)) == case.source["digest"]:
                    return "", cm.book_title(store)
    return "来源那一处后来改过或者不在了，这一案还没有重新核过", title


def look(library: Path, words: str | None = None, *, copies: Callable[[str], list[Path]],
         reading: Callable[[Path], Any]) -> list[dict[str, Any]]:
    """图书馆里的案，照案号。words 给了就只列提到它的。usable 为假的不推荐，why_not 说为什么。"""
    if words is not None:
        words = check_words(words)
    found: list[tuple[str, Case | None, str]] = []
    for path in _files(library):
        try:
            case = load(library, path.stem)
        except CaseError as exc:
            if words is None:
                found.append((path.stem, None, str(exc)))
            continue
        if words is None or any(find_text(x, words) for x in (*case.told.values(), case.quote, case.source["title"])):
            found.append((path.stem, case, ""))
    out = []
    known: dict[str, list[Path]] = {}

    def once(book_id: str) -> list[Path]:
        if book_id not in known:
            known[book_id] = copies(book_id)
        return known[book_id]

    def same(case: Case) -> tuple[str, ...]:
        return tuple(case.source[k] for k in ("book_id", "artifact_kind", "object_id", "part"))

    for case_id, case, problem in found:
        if case is None:
            out.append({"case_id": case_id, "status": "读不懂", "usable": False, "why_not": problem})
            continue
        why, title = _source_now(case, once, reading)
        if case.status == WITHDRAWN:
            why = "已经撤回，只留着备查"
        out.append({"case_id": case_id, "status": case.status, "revision": case.revision, **case.told, "quote": case.quote,
                    "source": dict(case.source), "source_title_now": title, "added": case.added, "changes": case.changes, "usable": not why, "why_not": why,
                    "same_source": [i for i, other, _ in found if other is not None and i != case_id and same(other) == same(case)]})
    return out


# --- 准带给模型 ---


def goes_outside(connector_name: str) -> bool:
    """这条连接会不会把材料送出这台电脑。只有 fake_ 开头的模拟连接不会；别的一律当外部服务。"""
    return not connector_name.startswith("fake_")


def _tells_on_source(case: Case) -> str:
    """四样话里有没有带出来源的书：书名、书号、原话、位置。带了就不许给别的书的模型看。"""
    text = "\n".join(case.told.values())
    titles = [case.source["title"], *case.source["other_titles"].split("｜")]
    if any(find_text(text, t) for t in titles) or case.source["book_id"] in text:
        return "写着来源的书名或书号"
    size = 8 if re.search("[\u2e80-\u9fff]", case.quote) else 24
    pieces = {case.quote[i:i + size] for i in range(max(1, len(case.quote) - size + 1))}
    if any(p.strip() and find_text(text, p) for p in pieces):
        return "抄着来源那本书的原话"
    if re.search(r"[A-Za-z]:[\\/]|\\\\[^\\\s]+\\", text):
        return "写着文件的位置"
    return ""


def granted(store: Any) -> dict[str, Any] | None:
    rec = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="case_grant")
    return None if rec is None or not rec.content["cases"] else rec.content


def grant(store: Any, library: Path, case_ids: Iterable[str], known: list[dict[str, Any]]) -> bool:
    """准这一本书的模型参考哪几案；给空的就是一案都不准。known 是 look 的结果。交回有没有变。

    准的是那一案此刻的那一版。记着书夹现在的位置：整夹拷走的那一份不带着这份准许。
    """
    ids = list(dict.fromkeys(case_ids))
    if len(ids) > MAX_GRANTED:
        raise CaseError(f"一本书一次最多准 {MAX_GRANTED} 案")
    if ids and goes_outside(store.get_book_meta()["selected_connector_name"]):
        raise CaseError(OUTSIDE_WORDS)
    rows, cases = {r["case_id"]: r for r in known}, []
    for case_id in ids:
        case = load(library, case_id)
        if case.source["book_id"] == store.get_book_meta()["book_id"]:
            raise CaseError(f"{case_id} 就是从这本书记下的，不用准")
        if not rows.get(case_id, {}).get("usable"):
            raise CaseError(f"{case_id} 不能准：{rows.get(case_id, {}).get('why_not') or '没有这一案'}")
        if problem := _tells_on_source(case):
            raise CaseError(f"{case_id} 不能准：里面{problem}。先更正，把它去掉")
        cases.append({"case_id": case_id, "revision": case.revision, "digest": case.digest})
    content = {"library": str(library.resolve()), "book_place": place.folder(store), "cases": cases}
    with d.writing(store) as w:
        now = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="case_grant")
        if (now is None and not cases) or (now is not None and now.content == content):
            return False
        w.save("case_grant", d.BOOK_ID, content, "reader")
        return True


def _allowed(store: Any) -> tuple[list[tuple[dict[str, Any], dict[str, str]]], list[dict[str, str]]]:
    """此刻真能带的（准的那一条，四样话），和准过、可是这一刻不能带的、为什么。"""
    given = granted(store)
    if given is None:
        return [], []
    why = OUTSIDE_WORDS if goes_outside(store.get_book_meta()["selected_connector_name"]) else \
        "这本书自己的识书没有办成，先不看翻译案例" if scouted(store) is None else \
        "这个书夹搬过或是拷贝，要在这里重新准一次" if not place.is_here(store, given["book_place"]) else ""
    good, held = [], []
    for ref in given["cases"]:
        problem = why
        if not problem:
            try:
                case = load(Path(given["library"]), ref["case_id"])
                problem = "已经撤回" if case.status == WITHDRAWN else \
                    "准过以后改过，要重新准" if case.digest != ref["digest"] else _tells_on_source(case)
            except CaseError as exc:
                problem = str(exc)
        if problem:
            held.append({"case_id": ref["case_id"], "why": problem})
        else:
            good.append((ref, case.told))
    return good, held


def for_overview(store: Any) -> dict[str, Any]:
    """通书那张单子上添的材料；没有准许的就什么也不添。"""
    told = [words for _, words in _allowed(store)[0]]
    return {"old_cases": told} if told else {}


def last_look(store: Any, order_id: str, context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """通书发出前最后一核，在领活的事务里调：单子开出以后撤了准许、撤了案、改过案的，当场抽掉。

    交回真要发的材料，和要记下的 case_use；与旧案无关的单子第二样为空。
    """
    carried = context.get("old_cases", [])
    if not carried and granted(store) is None:
        return context, None
    good, held = _allowed(store)
    used = [(ref, words) for ref, words in good if words in carried]
    held += [{"case_id": ref["case_id"], "why": "这张单子开出以后才准的，没有带"} for ref, words in good if words not in carried]
    record = {"order_id": order_id, "process_name": "overview", "used": [ref for ref, _ in used], "withheld": held,
              "fields": list(FIELDS)}
    rest = {k: v for k, v in context.items() if k != "old_cases"}
    return ({**rest, "old_cases": [words for _, words in used]} if used else rest), record


def note_use(store: Any, conn: Any, record: dict[str, Any]) -> None:
    """过了闸、真要发了，和占额在同一个事务里记下带了哪几案哪一版；同样的不重复记。费用照单号在账上查。"""
    before = store.get_adopted_artifact(record["order_id"], artifact_kind="case_use")
    if before is None or before.content != record:
        d.Writer(store, conn).save("case_use", record["order_id"], record, "send")


# --- 登记处用的校验 ---


def check_grant(content: dict[str, Any]) -> None:
    rows = content["cases"]
    if not all(isinstance(content[k], str) and content[k] for k in ("library", "book_place")) or not isinstance(rows, list) \
            or not all(isinstance(r, dict) and set(r) == {"case_id", "revision", "digest"} for r in rows):
        raise ValueError("case_grant 要写明图书馆、书夹的位置，和准的每一案的号、版、校验")


def check_use(content: dict[str, Any]) -> None:
    if not all(isinstance(content[k], str) and content[k] for k in ("order_id", "process_name")) \
            or not all(isinstance(r, dict) and set(r) == {"case_id", "revision", "digest"} for r in content["used"]) \
            or not all(isinstance(r, dict) and set(r) == {"case_id", "why"} for r in content["withheld"]):
        raise ValueError("case_use 要写明哪张单、带了哪几案哪一版、哪几案没带和为什么")
