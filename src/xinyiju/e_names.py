"""开译以后的译名：新名字怎样并进表、换了译法以后去哪里找旧译法、每次换版留什么记录。

- 哪几条是同一个名字由模型定，程序不比字面；读者定的译法谁也不动。
- 译名改了，按中文旧译法在译文和题名里找，每处交译文复看，只改这一处；不按原文找，不直接替换字词。
- 每添一版译名表写一条 name_change，前版后版一条接一条，闸和各张单的材料都照它认。

只算、只存，不派单；轮到哪一步在 e_state 里算。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from . import d_draft as d
from .find import find_all, find_text
from .models import GAP_MARKER_RE, NOTE_MARKER_RE

READER, DESK = "读者", "定名"  # 表里每一条是谁定的
BY_READER, BY_MERGE, BY_REVIEW = "读者", "归并", "复看"  # 这一版是谁换的；出过网页以后的改名不在这里，见 r_state
_CONTEXT = 100  # 报来的新名字，原文前后各给多少字
_SENTENCE = re.compile(r"[。！？；\n]")

Table = dict[str, Any]
Key = tuple[str, str]  # （原文写法，适用范围）


# --- 记录 ---


def check_change(content: dict[str, Any]) -> None:
    """name_change 的样子。"""
    kind = "name_change"

    def version(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    if not re.fullmatch(r"N\d{4,}", str(content["change_id"])):
        raise ValueError(f"{kind} 的号不对：{content['change_id']!r}")
    if not version(content["before_version_id"]) or not version(content["after_version_id"]) \
            or content["before_version_id"] >= content["after_version_id"]:
        raise ValueError(f"{kind} 必须写明前后两版译名表")
    if content["by"] not in (BY_READER, BY_MERGE, BY_REVIEW) or not isinstance(content["order_id"], str):
        raise ValueError(f"{kind} 没有写明是谁改的")
    for n in content["names"]:
        if set(n) != {"source", "scope", "before", "after"} or not isinstance(n["before"], list) or n["after"] in n["before"]:
            raise ValueError(f"{kind} 的 names 每条要有原名、范围、旧译法、新译法")
    for t in content["titles"]:
        if set(t) != {"segment_id", "before_version_id", "after_version_id"}:
            raise ValueError(f"{kind} 的 titles 每条要有段号和前后两版译文")
    if not set(content["words"]) <= {"书名", "作者"}:
        raise ValueError(f"{kind} 的 words 只能是书名、作者")


def _rows(table: Table) -> dict[Key, dict[str, Any]]:
    return {(n["source"], n["scope"]): n for n in table["names"]}


def difference(before: Table, after: Table) -> dict[str, Any]:
    """两版译名表差哪几条。旧译法照前一版写；归并时译者报来的别的译法另添。"""
    had = _rows(before)
    names = []
    for key, n in _rows(after).items():
        old = had.get(key)
        if old != n:
            names.append({"source": key[0], "scope": key[1], "after": n["translation"],
                          "before": [old["translation"]] if old is not None and old["translation"] != n["translation"] else []})
    titles = {t["segment_id"]: t for t in before["titles"]}
    return {"names": names, "titles": [t["segment_id"] for t in after["titles"] if titles.get(t["segment_id"]) != t],
            "words": [word for word, field in (("书名", "book_title"), ("作者", "author")) if before[field] != after[field]]}


def save_table(w: d.Writer, new: Table, *, by: str, order_id: str = "", said: dict[Key, list[str]] | None = None,
               titles: Iterable[dict[str, Any]] = (), reason: str = "names") -> str:
    """添一版译名表，同时留下记录。said：译者报过、没被采用的译法；titles：跟着换了版的题名译文。"""
    rec = w.store.get_adopted_artifact(d.BOOK_ID, artifact_kind="name_table")
    after = w.save("name_table", d.BOOK_ID, new, reason)
    differ, said = difference(rec.content, new), dict(said or {})
    names = differ["names"] + [
        {"source": k[0], "scope": k[1], "before": [], "after": _rows(new)[k]["translation"]}
        for k in said if k not in {(n["source"], n["scope"]) for n in differ["names"]}]
    for n in names:
        extra = [x for x in said.get((n["source"], n["scope"]), []) if x != n["after"]]
        n["before"] = list(dict.fromkeys([*n["before"], *extra]))
    given = {t["segment_id"]: t for t in titles}
    unchanged = [sid for sid in given if sid not in differ["titles"]]  # 改回同样字的，译文照样换了版
    number = d.next_number(d.adopted(w.store, "name_change"), "N")
    change_id = f"N{number:04d}"
    w.save("name_change", change_id, {
        "change_id": change_id, "before_version_id": rec.version_id, "after_version_id": after, "by": by, "order_id": order_id,
        "names": names, "words": differ["words"],
        "titles": [given.get(sid, {"segment_id": sid, "before_version_id": None, "after_version_id": None})
                   for sid in [*differ["titles"], *unchanged]]}, reason)
    return change_id


def problem_of(change: dict[str, Any], before: Table, after: Table) -> str:
    """记录和前后两版表对不对得上；读者定的有没有被别人动过。对得上交回空串。"""
    now, had = _rows(after), _rows(before)
    differ = difference(before, after)
    told = {(n["source"], n["scope"]): n for n in change["names"]}
    for n in differ["names"]:
        mine = told.get((n["source"], n["scope"]))
        if mine is None or mine["after"] != n["after"] or not set(n["before"]) <= set(mine["before"]):
            return f"没有写明“{n['source']}”改了"
    if any(k not in now or now[k]["translation"] != n["after"] for k, n in told.items()) or had.keys() - now.keys():
        return "记的译法和后一版表不一样"
    if set(differ["titles"]) - {t["segment_id"] for t in change["titles"]} or change["words"] != differ["words"]:
        return "没有写明改了哪些题名、书名"
    if (before["style"], before["snapshot_version_id"]) != (after["style"], after["snapshot_version_id"]):
        return "文风或者所照的底本也换了"
    if change["by"] in (BY_MERGE, BY_REVIEW):
        fixed = {t["segment_id"] for t in before["titles"] if t["by"] == READER}
        if differ["words"] or fixed & {t["segment_id"] for t in change["titles"]} or any(n["by"] == READER and now[k] != n for k, n in had.items()):
            return "动了读者定的译法"
    return ""


# --- 归并 ---


def reported(table: Table, round_no: int, found: Iterable[tuple[dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
    """这一轮报来的新名字，一处一条。found 是（段，这一段的回件），照全书次序。表里已有、译法也一样的不用再问。"""
    known = {(n["source"], n["translation"]) for n in table["names"]}
    out = []
    for segment, content in found:
        for name in {(n["source"], n["translation"]): n for n in content["new_names"]}.values():
            if (name["source"], name["translation"]) in known:
                continue
            at = max(segment["text"].find(name["source"]), 0)
            out.append({"unit_id": f"M{round_no}_{len(out) + 1:03d}", "payload": {
                "source": name["source"], "translation": name["translation"], "segment_id": segment["segment_id"],
                "context": segment["text"][max(at - _CONTEXT, 0):at + len(name["source"]) + _CONTEXT]}})
    return out


def doubted(table: Table, round_no: int, start: int, found: Iterable[tuple[dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
    """校对疑的译名里要交去裁定的，接着 start 往下编号。found 是（段，这一条疑问），照全书次序。为什么不交见 why_not_asked。"""
    out = []
    for segment, f in found:
        if why_not_asked(table, segment["text"], f):
            continue
        at = segment["text"].find(f["source_quote"])
        out.append({"unit_id": f"M{round_no}_{start + len(out) + 1:03d}", "check_data": {"finding_id": f["finding_id"]}, "payload": {
            "source": f["source"], "translation": _rows(table)[f["source"], f["scope"]]["translation"], "scope": f["scope"],
            "segment_id": f["segment_id"], "context": segment["text"][max(at - _CONTEXT, 0):at + len(f["source_quote"]) + _CONTEXT],
            "quote": f["quote"], "doubt": f["issue"]}})
    return out


def why_not_asked(table: Table, source_text: str, finding: dict[str, Any]) -> str:
    """这条译名疑问为什么不交去裁定；该交的交回空串。读者定的只提示，拿不出原文的维持原定。"""
    row = _rows(table).get((finding["source"], finding["scope"]))
    if row is None:
        return "译名表里没有这一行"
    if row["by"] == READER:
        return "这是读者定的译法，只提示，不改"
    return "" if finding["source_quote"] in source_text else "作证的话在这一段原文里找不到，维持原定"


def merged(table: Table, shown: list[dict[str, Any]], units: list[dict[str, Any]],
           verdicts: dict[str, dict[str, str]]) -> tuple[Table, dict[Key, list[str]]]:
    """照模型的交代把新名字写进表。shown 是派单时给它看的那张表。交回新表，和报过、没被采用的译法。

    派出去以后读者又定了同一个名字的，照读者的；表里原有的一条不动，除非校对拿着原文疑过它、裁定也说改，它又还是疑的时候那个译法。
    报来的译法本来就是定下那个译法的一部分的，是只叫名、只叫姓的短称，不算另一种译法，不回头改。
    """
    seen = {(n["source"], n["scope"]) for n in shown}
    names = [dict(n) for n in table["names"]]
    rows = {(n["source"], n["scope"]): n for n in names}
    said: dict[Key, list[str]] = {}
    for u in units:
        v, p = verdicts.get(u["unit_id"]), u["payload"]
        row = rows.get((p["source"], p["scope"])) if v is not None and "doubt" in p else None
        if row is not None and row["by"] == DESK and row["translation"] == p["translation"]:
            row["translation"] = v["translation"]
    for u in units:
        v = verdicts.get(u["unit_id"])
        if v is None or "doubt" in u["payload"]:
            continue
        key = (v["source"], v["scope"])
        if key not in rows:
            fresh = [k for k, n in rows.items() if k[0] == key[0] and n["by"] == READER and k not in seen]
            if len(fresh) == 1:
                (key,) = fresh
            else:
                rows[key] = {"source": key[0], "translation": v["translation"], "scope": key[1], "by": DESK}
                names.append(rows[key])
        if u["payload"]["translation"] not in rows[key]["translation"]:
            said.setdefault(key, []).append(u["payload"]["translation"])
    return {**table, "names": names}, said


def same_names(given: list[dict[str, Any]], table: Table) -> bool:
    """单子上给的译名和那一版表是不是同样几条。"""
    fields = ("source", "translation", "scope", "by")
    return [tuple(n.get(f) for f in fields) for n in given] == [tuple(n[f] for f in fields) for n in table["names"]]


def not_as_merged(change: dict[str, Any], before: Table, after: Table, units: list[dict[str, Any]],
                  verdicts: dict[str, dict[str, str]]) -> bool:
    """归并换的这一版，是不是有哪里不出自模型的交代：旧的几条一字不动（疑过、又裁定要改的那几行除外），新添的都是它交代的，旧译法都是译者报过的。

    哪些报来的译法算旧译法是当时的规矩，不照现在的重算。
    """
    had, now = _rows(before), _rows(after)
    told = {(v["source"], v["scope"], v["translation"]) for v in verdicts.values()}
    said = {u["payload"]["translation"] for u in units}
    may = {(u["payload"]["source"], u["payload"]["scope"], u["payload"]["translation"], verdicts[u["unit_id"]]["translation"])
           for u in units if "doubt" in u["payload"] and u["unit_id"] in verdicts}

    def ruled(old: dict[str, Any], new: dict[str, Any] | None) -> bool:
        return new is not None and old["by"] == DESK and {**old, "translation": new["translation"]} == new \
            and (old["source"], old["scope"], old["translation"], new["translation"]) in may

    return (any(now.get(k) != n and not ruled(n, now.get(k)) for k, n in had.items())
            or any((k[0], k[1], n["translation"]) not in told for k, n in now.items() if k not in had)
            or any(set(n["before"]) - said for n in change["names"])
            or bool({v["source"] for v in verdicts.values()} - {source for source, _ in now}))


# --- 找旧译法 ---


@dataclass(frozen=True)
class Place:
    """译文里用着旧译法的一处。start、end 是旧译法那几个字；quote 是给复看看的那一句，在这一稿里只出现一次。"""

    segment_id: str
    version_id: int
    start: int
    end: int
    quote: str
    issue: str


def old_words(changes: Iterable[dict[str, Any]], table: Table) -> dict[str, list[dict[str, Any]]]:
    """旧译法 → 它原来指的那几条。照 table 里现在的译法看，还在用的不算旧。"""
    rows, out = _rows(table), {}
    for change in changes:
        for n in change["names"]:
            row = rows[n["source"], n["scope"]]
            for old in n["before"]:
                if old != row["translation"] and row not in out.setdefault(old, []):
                    out[old].append(row)
    return {k: v for k, v in out.items() if v}


def still_old(text: str, olds: dict[str, Iterable[str]]) -> list[tuple[int, int, str]]:
    """还写着旧译法的几处：[起, 止, 哪个旧译法)。olds：旧译法 → 现在的译法。已经是该旧译法对应新译法一部分的不算。

    多个旧译法长短重叠时（如“小明”与“明”），全部保留给正式复看消歧，不因长词优先而丢弃短词候选。
    怎样算写着旧译法照 find 的认法，换种标点、夹着注号的也认得出；怎样算已经是新译法，要和新译法一字不差：改名可能只改了一个间隔号。
    """
    if not olds:
        return []
    hits = find_all(text, olds)
    if not hits:
        return []
    settled_by_old: dict[str, list[tuple[int, int]]] = {}
    all_new: set[str] = set()
    own_new: dict[str, set[str]] = {}
    for old, nows in olds.items():
        related = {now for now in nows if now and find_text(now, old)}
        own_new[old] = related
        all_new.update(related)
    exact_new: dict[str, list[tuple[int, int]]] = {}
    if all_new:
        for a, b, word in find_all(text, all_new):
            if text[a:b] == word:
                exact_new.setdefault(word, []).append((a, b))
    for old, related in own_new.items():
        settled_by_old[old] = [span for w in related for span in exact_new.get(w, ())]
    return [
        (a, b, old)
        for a, b, old in hits
        if not any(s <= a and b <= e for s, e in settled_by_old.get(old, ()))
    ]


def places(segment_id: str, version_id: int, text: str, olds: dict[str, list[dict[str, Any]]]) -> list[Place]:
    """一段译文里用着旧译法的各处。"""
    found = still_old(text, {old: [row["translation"] for row in rows] for old, rows in olds.items()})
    out = []
    for i, (a, b, old) in enumerate(found):
        floor = max((e for _, e, _ in found[:i] if e <= a), default=0)
        more = any(s >= b for s, _, _ in found[i + 1:])
        quote = _quote(text, a, b, floor, more)
        start = d.quote_range(text, quote)[0]
        here = [x for x, _ in find_text(quote, old)]
        nth, many = sum(x <= a - start for x in here), len(here) > 1
        now = "；".join(f"原名 {r['source']}{'（' + r['scope'] + '）' if r['scope'] else ''}现在译作“{r['translation']}”" for r in olds[old])
        out.append(Place(segment_id, version_id, a, b, quote, (
            f"译名改了：{now}。这里{f'第 {nth} 处' if many else ''}“{old}”说的如果就是它，只照新译法改这一处；"
            "碰巧同字的别的词、别的人，维持不动；原文在这里只叫名、只叫姓的，译文照样短写，只是长短不同的也维持。不整段重译。")))
    return out


def _quote(text: str, start: int, end: int, floor: int, more: bool) -> str:
    """这一处所在的那一句。句子里还有别处非重叠旧译法的先切开；切开以后不止出现一次，就放宽到整句、整段。

    floor：前一处不重叠旧译法到哪里为止；more：后面还有没有不重叠的旧译法。
    """
    head = max((m.end() for m in _SENTENCE.finditer(text, 0, start)), default=0)
    tail = next((m.end() for m in _SENTENCE.finditer(text, end)), len(text))
    for a, b in ((max(head, floor), end if more else tail), (max(head, floor), tail), (head, tail)):
        if a <= start and end <= b and d.quote_range(text, text[a:b]) is not None:
            return text[a:b]
    return text


def touched(quote: str, replacement: str) -> tuple[int, int]:
    """改字真正动到引文里的哪一截：去掉两头一样的字。"""
    head = next((i for i, (a, b) in enumerate(zip(quote, replacement)) if a != b), min(len(quote), len(replacement)))
    tail = 0
    while tail < min(len(quote), len(replacement)) - head and quote[-1 - tail] == replacement[-1 - tail]:
        tail += 1
    return head, len(quote) - tail


def _bare_text(text: str) -> str:
    return GAP_MARKER_RE.sub("", NOTE_MARKER_RE.sub("", text))


def _matches_target(old_piece: str, new_piece: str, targets: tuple[str, ...]) -> bool:
    """检查单处槽位改写是否属于允许的新译法（支持保留原记号、标点等价及合理短称）。"""
    bare_new = _bare_text(new_piece)
    bare_old = _bare_text(old_piece)
    if not bare_new.strip():
        return False
    if not _SENTENCE.search(bare_old) and _SENTENCE.search(bare_new):
        return False
    if not targets:
        # 未提供目标新译法时（纯函数 3 元组调用）：若旧名未变且仅在边界纯插入标点/空格以外的多余短语，保守校验
        if bare_new != bare_old and (bare_new.startswith(bare_old) or bare_new.endswith(bare_old)):
            extra = bare_new[len(bare_old):] if bare_new.startswith(bare_old) else bare_new[:-len(bare_old)]
            if re.search(r"[\s，,、。！？；：；]", extra):
                return False
        return True
    for target in targets:
        if not target:
            continue
        if bare_new == target:
            return True
        if find_text(bare_new, target) == [(0, len(bare_new))] and find_text(target, bare_new) == [(0, len(target))]:
            return True
        if find_text(target, bare_new) and bare_new != bare_old:
            return True
    return False


def _match_slots(replacement: str, fixed: list[str], old_slots: list[str], targets_list: list[tuple[str, ...]]) -> bool:
    """校验 replacement 是否严格保持全部非授权片段 fixed 原样不动，且至少改到一处合法授权槽位。"""
    if not replacement.startswith(fixed[0]) or not replacement.endswith(fixed[-1]):
        return False
    min_len = sum(len(f) for f in fixed)
    if len(replacement) < min_len:
        return False
    k = len(old_slots)
    start_pos = len(fixed[0])
    end_limit = len(replacement) - len(fixed[-1])
    if k == 1:
        piece = replacement[start_pos:end_limit]
        return piece != old_slots[0] and _matches_target(old_slots[0], piece, targets_list[0])

    # 多槽位合答：回溯查找中间非授权固定片段 F_1..F_{k-1}，确保全部非授权文字逐字守恒
    def search(idx: int, pos: int, chosen: list[str]) -> bool:
        if idx == k - 1:
            piece = replacement[pos:end_limit]
            if piece != old_slots[idx] and not _matches_target(old_slots[idx], piece, targets_list[idx]):
                return False
            all_pieces = [*chosen, piece]
            return any(p != o for p, o in zip(all_pieces, old_slots))
        sep = fixed[idx + 1]
        if not sep:
            # 两个授权槽位紧邻无间隔
            for split in range(pos, end_limit + 1):
                piece = replacement[pos:split]
                if (piece == old_slots[idx] or _matches_target(old_slots[idx], piece, targets_list[idx])) and search(idx + 1, split, [*chosen, piece]):
                    return True
            return False
        found_at = replacement.find(sep, pos, end_limit)
        while found_at != -1:
            piece = replacement[pos:found_at]
            if (piece == old_slots[idx] or _matches_target(old_slots[idx], piece, targets_list[idx])) and search(idx + 1, found_at + len(sep), [*chosen, piece]):
                return True
            found_at = replacement.find(sep, found_at + 1, end_limit)
        return False

    return search(0, start_pos, [])


def on_place(text: str, quote: str, replacement: str, allowed: Iterable[tuple[Any, ...]]) -> bool:
    """改名复看的改字，改的是不是问的那一处：
    1. 引文不出所问的句子范围；
    2. 引文中全部非授权文字必须逐字保持不变（禁止越权改原句含义、禁止在未授权区增删改）；
    3. 至少一处授权旧译法被改为合法新译法。
    allowed 每项为 (quote, start, end) 或 (quote, start, end, new_names)。
    """
    span = d.quote_range(text, quote)
    if span is None:
        return True  # 落不上另有说法
    if quote == replacement:
        return False
    marks: list[tuple[tuple[int, int], int, int, tuple[str, ...]]] = []
    for item in allowed:
        q, s, e = item[0], int(item[1]), int(item[2])
        targets = tuple(item[3]) if len(item) >= 4 and item[3] else ()
        q_span = d.quote_range(text, q)
        if q_span is None:
            return False
        marks.append((q_span, s, e, targets))
    if not marks:
        return False
    if not (min(q[0] for q, _, _, _ in marks) <= span[0] and span[1] <= max(q[1] for q, _, _, _ in marks)):
        return False
    clipped: list[tuple[int, int, tuple[str, ...]]] = []
    for _, s, e, targets in marks:
        a, b = max(s, span[0]), min(e, span[1])
        if a < b:
            clipped.append((a, b, targets))
    if not clipped:
        return False
    # 合并重叠的授权槽位；不合并相离槽位，以保住中间非授权文本
    clipped.sort(key=lambda x: (x[0], x[1]))
    slots: list[tuple[int, int, tuple[str, ...]]] = []
    for a, b, targets in clipped:
        if slots and a < slots[-1][1]:
            pa, pb, pt = slots[-1]
            merged_targets = tuple(dict.fromkeys([*pt, *targets])) if (pt and targets) else ()
            slots[-1] = (pa, max(pb, b), merged_targets)
        else:
            slots.append((a, b, targets))
    fixed: list[str] = []
    old_slots: list[str] = []
    targets_list: list[tuple[str, ...]] = []
    cursor = span[0]
    for a, b, targets in slots:
        fixed.append(text[cursor:a])
        old_slots.append(text[a:b])
        targets_list.append(targets)
        cursor = b
    fixed.append(text[cursor:span[1]])
    return _match_slots(replacement, fixed, old_slots, targets_list)


def title_with(table: Table, texts: dict[str, str]) -> Table:
    """题名照这几条换过的译名表；谁定的不变。"""
    return {**table, "titles": [{**t, "text": texts.get(t["segment_id"], t["text"])} for t in table["titles"]]}


