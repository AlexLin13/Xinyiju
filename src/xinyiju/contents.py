"""给读者看的目录和卷首题名区：哪几条列出来、哪两条并成一条，原书名和作者从哪里取。

目录的事实只有 e_state.outline 那一份，这里不改它，只排成给人看的样子。正文、段号、锚点、原页对应都不归这里管：
并进来的、不列的那一段照旧在正文原处，少的只是目录里那一行。

两件事都要几样依据凑齐才做，缺一样就照原样列：
- 书名不进目录：排在最前头，字就是这本书的中文名或原名，不起章，底下没有自己的正文，前面也没有正文，紧接着的一条起章。
- 章号和章名并成一条：章号的原文和中文是同一个数，章名紧挨着它印、自己不起章，全书同一种章号都是这个样子。
  “一九一四”这样的年份、有号没名的章、卷首的一篇、序跋附录、章里的小标题，都不并。

守不住的一种：每一章都只有号没有名，又恰好每章开头紧跟着一个、也只有一个字句不同的小标题。书上印的样子和“章号、章名”
一模一样，通书也没有另说，只能当章名；并的是目录里的一行，点过去仍在章号那里，正文不受影响。

核对的一方（e_check）不用这里的，另写了一份。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from . import commission, e_state, front_desk, quote
from .models import GAP_MARKER_RE, NOTE_MARKER_RE

SINCE = 6       # 网页格式从这一号起，目录照这里的排
GAP = "　"      # 章号和章名之间空一个字
WITH = "连着"   # 并进这一条的那一段，记在制作依据的“目录”里
_STARTS = "起章"

# --- 认章号 ---

_BIG = "卷部篇编辑册"  # 比章大的几种；底下还有章，名字常常不印
_UNITS = {
    **dict.fromkeys(("chapter", "chap", "ch", "chapitre", "kapitel", "capitulo", "capitolo", "глава", "hoofdstuk", "kapitola", "rozdział"), "章"),
    **dict.fromkeys(("part", "partie", "teil", "parte", "часть"), "部"), **dict.fromkeys(("book", "buch", "livre", "libro", "книга"), "卷"),
    **dict.fromkeys(("volume", "vol", "band", "tome", "том"), "册"), **dict.fromkeys(("section", "sec", "abschnitt"), "节"),
    **dict.fromkeys(("act", "acte", "akt", "aufzug"), "幕"), **dict.fromkeys(("scene", "szene", "auftritt"), "场"),
}
_SPELT = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
                                     "seventeen eighteen nineteen twenty".split(), start=1)} | {
          w: n for n, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth".split(), start=1)}
_ROMAN = re.compile(r"(?=[ivxlc])(c?)(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})")
_DIGITS = {c: n for n, c in enumerate("〇一二三四五六七八九")} | {"零": 0, "两": 2}
_NUMERAL = r"[0-9]+|[〇零一二两三四五六七八九十百]+|[A-Za-z]+"
_CHINESE = re.compile(rf"第\s*({_NUMERAL})\s*([章回节講讲课幕场{_BIG}])|([章{_BIG}])\s*({_NUMERAL})")
_FOREIGN = re.compile(rf"([^\W\d_]+)\.?\s+(?:the\s+)?({_NUMERAL})\.?")
_BARE = re.compile(rf"[(\[]?\s*({_NUMERAL})\s*[)\]]?\s*[.、。:]?")
_MOST = 200  # 再大的多半是年份、编号，不当章号


@dataclass(frozen=True)
class _Number:
    value: int
    unit: str  # 章、卷、部……；光写一个数的是空串


def _value(word: str) -> int | None:
    word = word.lower()
    if word.isdecimal():
        return int(word)
    if word in _SPELT:
        return _SPELT[word]
    if (m := _ROMAN.fullmatch(word)) is not None:
        hundred, ten, one = m.groups()
        tens = {"xc": 90, "xl": 40}.get(ten, 50 * ten.count("l") + 10 * ten.count("x"))
        return 100 * len(hundred) + tens + {"ix": 9, "iv": 4}.get(one, 5 * one.count("v") + one.count("i"))
    if all(c in _DIGITS for c in word):  # 一九一四
        return int("".join(str(_DIGITS[c]) for c in word))
    if not set(word) <= {*_DIGITS, "十", "百"}:
        return None
    total = at = 0
    for c in word:
        if c in "十百":
            total, at = total + (at or 1) * (10 if c == "十" else 100), 0
        else:
            at = _DIGITS[c]
    return total + at


def _printed_number(words: str) -> tuple[int | None, str]:
    """整条写成一个号的，交回（第几, 单位）；带着别的字的交回空。“第〇章”“一九一四”也认得出是号，当不当章号由 _number 定。"""
    text = unicodedata.normalize("NFKC", words).strip().rstrip(".。:：").strip()
    unit, word = "", ""
    if m := _CHINESE.fullmatch(text):
        word, unit = (m[1], m[2]) if m[1] else (m[4], m[3])
    elif (m := _FOREIGN.fullmatch(text)) and (known := _UNITS.get(_letters(m[1]))):
        word, unit = m[2], known
    elif m := _BARE.fullmatch(text):
        word = m[1]
    return _value(word) if word else None, unit


def _number(words: str) -> _Number | None:
    value, unit = _printed_number(words)
    return _Number(value, unit) if value and value <= _MOST else None


def _letters(words: str) -> str:
    """比字用的写法：不分大小写、不看重音符号，标点和空白不算。"""
    plain = unicodedata.normalize("NFKD", words).casefold()
    return unicodedata.normalize("NFC", "".join(c for c in plain if c.isalnum()))


# --- 哪一条怎样列 ---

# 自成一篇的，放在章号后面也不是那一章的名字：序跋、附录、提要、致读者这一类，带编号、带谁写的都认。
# “秩序”“程序”不是序；“引言”“导论”常常就是第一章的名字，不在这里
_OWN = re.compile(r"(?:附录|附件|附表|附记|补遗|补记|致读者|告读者|致谢|凡例|提要|题记|献词).*|.*(?:附录|后记|前言|序言|序幕|弁言|提要|致谢|致读者|告读者|凡例|题记|跋|小引|楔子)"
                  r"|(?:作者|译者|编者|出版者)(?:的话|按|说明)|附信|尾声|结语|索引|注释|参考书目|参考文献|(?:.*[版自原译代总新小大前后者人])?序")
_OWN_FOREIGN = frozenset("""appendix appendices addendum addenda afterword postscript postface epilogue foreword preface prologue prelude acknowledgment acknowledgments
    acknowledgement acknowledgements bibliography index glossary notes synopsis argument dedication errata introductory
    vorwort nachwort anhang nachtrag preambule avantpropos appendice annexe epilog предисловие послесловие приложение""".split())
_ARTICLES = frozenset(("the", "a", "an", "der", "die", "das", "le", "la", "l"))
_LARGE = frozenset(_BIG + "幕")


@dataclass
class _Row:
    sid: str
    parent: str
    whole: bool
    starts: bool
    words: str   # 目录里现在写的字
    source: str
    at: int      # 在正文里排第几
    pages: tuple[int, int]
    number: _Number | None = None


def arrange(rows: list[dict[str, Any]], body: list[dict[str, Any]], words: dict[str, str], *, titles: tuple[str, str], author: tuple[str, ...]) \
        -> tuple[tuple[str, ...], dict[str, str]]:
    """看哪几条是书名不必列、哪几条并得起来：（不列的那几段, {章号那一段: 章名那一段}）。

    rows 是 e_state.outline 的各项；body 是正文里的各段，照先后，写明 segment_id、role、text、page_nos；
    words 是进得了目录的各条现在写的字；titles 是中文书名和原书名，author 是作者的几种写法。
    """
    at = {s["segment_id"]: i for i, s in enumerate(body)}
    kept = [_Row(r["segment_id"], r["parent"], r["whole"], r["kind"] == _STARTS, words[r["segment_id"]], r["source_text"], at[r["segment_id"]],
                 (body[at[r["segment_id"]]]["page_nos"][0], body[at[r["segment_id"]]]["page_nos"][-1]))
            for r in rows if r["segment_id"] in words and r["segment_id"] in at]
    listed = {r.sid for r in kept}
    up = {r["segment_id"]: r["parent"] for r in rows}
    for row in kept:
        hops = 0
        while row.parent and row.parent not in listed and hops <= len(up):  # 上一级没列的，挂到再上一级
            row.parent, hops = up.get(row.parent, ""), hops + 1
        row.number = _numbered(row)
    names = _book_names(kept, body, titles, author)
    return names, _pairs(kept[len(names):], body)


def _numbered(row: _Row) -> _Number | None:
    """章号要两种字对得上：原文、中文是同一个数。原文认不出的（别的文字拼写的数），中文得写明是第几章。"""
    if not row.whole or (shown := _number(row.words)) is None:
        return None
    source = _number(row.source)
    if source is None:
        return shown if shown.unit else None
    return _Number(shown.value, shown.unit or source.unit) if source.value == shown.value else None


def _book_names(rows: list[_Row], body: list[dict[str, Any]], titles: tuple[str, str], author: tuple[str, ...]) -> tuple[str, ...]:
    """卷首印着的书名。半题名、书名页、正文前头连着印几遍的，每一遍凭据都够才一起不列，有一遍不够就全留着。

    紧接着的那一条得是起章的：通书认得出书从哪里开头，又没有把这一条算进去，才说得准它不是同名的头一篇。
    """
    lead = 0
    while lead < len(rows) and _names_the_book(rows, lead, titles):
        lead += 1
    rest = rows[lead:]
    if not lead or not rest or not rest[0].starts or any(s["role"] != "图" for s in body[:rows[0].at]) or _counts_again(rest):
        return ()
    for row, after in zip(rows[:lead], rows[1:]):
        between, page = body[row.at + 1:after.at], row.pages[1]
        # 单独一张书名页：几行短字里认得出作者，后面另起一页
        title_page = all(s["page_nos"][-1] <= page and len(s["text"]) <= 120 for s in between) and after.pages[0] > page and any(
            _letters(a) and _letters(a) in _letters(s["text"]) for s in between for a in author)
        if between and not title_page:
            return ()
    return tuple(r.sid for r in rows[:lead])


def _names_the_book(rows: list[_Row], i: int, titles: tuple[str, str]) -> bool:
    row, before = rows[i], {r.sid for r in rows[:i]}
    if not row.whole or (row.parent and row.parent not in before) or not (_same_name(row.words, titles[0]) or _same_name(row.source, titles[1])):
        return False
    under = {row.sid}
    for later in rows[i + 1:]:
        if later.parent in under:
            under.add(later.sid)
    if len(under) > 1:  # 只罩着一部分题名的是同名的一卷；罩着后面全部的才是书名，它算起章是因为底下起章
        return len(under) == len(rows) - i
    return not row.starts


def _counts_again(rest: list[_Row]) -> bool:
    """头一条是个号，后面同一层又从它数起，又没有分卷：这几节多半是同名那一篇自己的。"""
    head = rest[0]
    return head.number is not None and not any(r.number and r.number.unit in _LARGE for r in rest) and any(
        r.number == head.number and r.parent == head.parent for r in rest[1:])


def _same_name(words: str, title: str) -> bool:
    """题名和书名是不是同一个：全同，或者书名带副题、这里只印了正题。"""
    here = _letters(words)
    return bool(here) and here in (_letters(title), _letters(re.split(r"[:：]|——", title)[0]))


SURE, TAIL, NONE, TORN = "只此一条", "末一章，后面还有别的", "没有", "分不清"


def _pairs(rows: list[_Row], body: list[dict[str, Any]]) -> dict[str, str]:
    """章号 → 它的章名。同一种章号一起看，凭据凑不齐就一条也不并。

    - 有一处分不清是章名还是小标题，整种不并；几处的名字一字不差的（每章一段“提要”），也不是章名。
    - 卷、部、幕这一级，和光写一个数的，要每一个号都有名字。光写一个数的还要从一挨着数下来，不止一处。
    - 写明第几章的，两处以上有名字，或者全书只有这一章。末一章后面还跟着别的题名的，要另有两处坐实，才照样认。
    """
    groups: dict[tuple[str, int], list[tuple[_Row, _Row | None, str]]] = {}
    parents = {r.sid: r.parent for r in rows}
    for i, row in enumerate(rows):
        if row.number is not None:
            groups.setdefault((row.number.unit, _depth(row.sid, parents)), []).append((row, *_title_of(rows, i, body)))
    out: dict[str, str] = {}
    for (unit, _), group in groups.items():
        found = [(row, title, how) for row, title, how in group if title is not None]
        sure = sum(how == SURE for _, _, how in found)
        every = unit in _LARGE or not unit
        if any(how == TORN for _, _, how in group) or any(len({_letters(x) for x in said}) < len(found) for said in ([t.words for _, t, _ in found], [t.source for _, t, _ in found])):
            continue
        if (sure < len(found) and sure < 2) or (every and len(found) < len(group)) or (len(found) < 2 and (len(group) > 1 or not unit)):
            continue
        if not unit and not _in_step([row for row, _, _ in group], rows):
            continue
        out.update((row.sid, title.sid) for row, title, _ in found)
    return out


def _title_of(rows: list[_Row], i: int, body: list[dict[str, Any]]) -> tuple[_Row | None, str]:
    """紧跟着第 i 条章号的是不是它的名字，说得有多准。"""
    row, under = rows[i], [r for r in rows if r.parent == rows[i].sid]
    beside = [r for r in rows[i + 1:] if r.parent == row.parent]
    last = not under and all(r.number is None for r in beside)
    scope = under or beside[:next((n for n, r in enumerate(beside) if r.number is not None or r.starts), len(beside))]
    plain = [r for r in scope if r.number is None and not r.starts]
    title = rows[i + 1] if i + 1 < len(rows) else None
    if title is None or not plain or title is not plain[0] or title.at != row.at + 1 or title.pages[0] > row.pages[1] + 1:
        torn = bool(plain) and not last and any(s["role"] in ("正文", "表") for s in body[row.at + 1:plain[0].at])
        return None, TORN if torn else NONE  # 正文起了头才见题名：这本书里章下面是有小标题的
    if not title.whole or _is_a_number(title) or _stands_alone(title):
        return None, NONE
    if row.number.unit in _LARGE or any(r.number is not None for r in under):
        # 一卷的名字底下没有自己的正文，接着就是第几章；有正文的是卷首的一篇
        after = rows[i + 2] if i + 2 < len(rows) else None
        if after is None or after.at != title.at + 1 or not (after.number is not None or after.starts):
            return None, NONE
        return (title, SURE) if len(plain) == 1 else (None, TORN)
    return (title, SURE) if len(plain) == 1 else (title, TAIL) if last else (None, TORN)


def _is_a_number(row: _Row) -> bool:
    """自己就是个号的（第一场、第〇章、Scene I），轮不到它当名字。"""
    return any(_number(x) is not None or _printed_number(x)[1] for x in (row.words, row.source)) or bool(
        re.fullmatch(rf"第\s*(?:{_NUMERAL})\s*\w{{1,2}}", unicodedata.normalize("NFKC", row.words).strip()))


def _stands_alone(row: _Row) -> bool:
    tokens = [_letters(t) for t in re.findall(r"[^\W_]+(?:-[^\W_]+)*", row.source)]
    while len(tokens) > 1 and _value(tokens[-1]):
        tokens.pop()
    while len(tokens) > 1 and tokens[0] in _ARTICLES:
        tokens.pop(0)
    foreign = bool(tokens) and (tokens[0] in _OWN_FOREIGN or tokens[-1] in _OWN_FOREIGN or tokens[-3:] == ["to", "the", "reader"])
    return foreign or any(_OWN.fullmatch(re.sub(r"[\W_]", "", x)) for x in (row.words, row.source))


def _depth(sid: str, parents: dict[str, str]) -> int:
    deep = 0
    while (sid := parents.get(sid, "")) in parents and deep <= len(parents):
        deep += 1
    return deep


def _in_step(numbers: list[_Row], rows: list[_Row]) -> bool:
    """从一起，一个接一个往下数；另起一卷可以从一再数起。"""
    order = {r.sid: i for i, r in enumerate(rows)}
    if numbers[0].number.value != 1:
        return False
    for was, now in zip(numbers, numbers[1:]):
        between = rows[order[was.sid] + 1:order[now.sid]]
        fresh = now.number.value == 1 and (now.parent != was.parent or any(r.number is not None for r in between))
        if now.number.value != was.number.value + 1 and not fresh:
            return False
    return True


# --- 从书里取 ---


def rows_of(store: Any, snapshot: dict[str, Any], states: dict[str, dict[str, Any]], aside: frozenset[str], title: str) -> list[dict[str, Any]]:
    """这一份书展示用的目录，连着制作依据一起钉住：旧版照它自己的重做，不看现在的。

    一项一条：segment_id、parent、text（整段是题名的留空，写就位的字）；并进来的那一段记在“连着”里，它自己不另列一条。
    states 是各段的状态和译文版本。"""
    outline = e_state.outline(store, snapshot)
    numbers = {p["page_id"]: p["source_page_no"] for p in snapshot["pages"]}
    body = [{"segment_id": s["segment_id"], "role": s["role"], "text": s["text"], "page_nos": [numbers[p] for p in s["pages"]]}
            for s in snapshot["segments"] if s["role"] != "原注" and s["segment_id"] not in aside]
    words = {n["segment_id"]: n["text"] or n["source_text"] for n in outline} | _shown(
        store, snapshot, states, [n["segment_id"] for n in outline if n["whole"]])
    about = front(store)
    names, pairs = arrange(outline, body, {k: w for k, w in words.items() if w.strip()}, titles=(title, about.get("原书名", "")),
                           author=tuple(filter(None, (about.get("作者"), about.get("作者原名")))))
    moved = {sid: number for number, sid in pairs.items()}
    moved.update(dict.fromkeys(names, ""))  # 书名底下的往上提到最外一层
    return [{"segment_id": n["segment_id"], "parent": moved.get(n["parent"], n["parent"]), "text": None if n["whole"] else n["text"] or n["source_text"],
             **({WITH: pairs[n["segment_id"]]} if n["segment_id"] in pairs else {})}
            for n in outline if n["segment_id"] not in moved]


def _shown(store: Any, snapshot: dict[str, Any], states: dict[str, dict[str, Any]], wanted: Iterable[str]) -> dict[str, str]:
    """这几段就位的字，去掉注号、缺口这些记号。"""
    source, versions = {s["segment_id"]: s["text"] for s in snapshot["segments"]}, {sid: states[sid]["translation_version_id"] for sid in wanted}
    made = store.get_artifacts_by_version_ids(v for v in versions.values() if v)
    return {sid: GAP_MARKER_RE.sub("", NOTE_MARKER_RE.sub("", made[v].content["translation"] if v else
                                                          source[sid] if states[sid]["state"] != "无文字" else "")) for sid, v in versions.items()}


def levels(rows: list[dict[str, Any]], store: Any, snapshot: dict[str, Any], states: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """钉住的目录说成“第几层、写什么字”，给程序里的阅读页。只有一段的字以页面上的为准，text 留空。"""
    shown = _shown(store, snapshot, states, [x for r in rows if r.get(WITH) for x in (r["segment_id"], r[WITH])])
    deep, out = {"": -1}, []
    for row in rows:
        deep[row["segment_id"]] = deep.get(row["parent"], -1) + 1
        text = row["text"] or ""
        if row.get(WITH):
            text = f"{shown[row['segment_id']]}{GAP}{shown[row[WITH]]}"
        out.append({"segment_id": row["segment_id"], "level": deep[row["segment_id"]], "text": text})
    return out


def front(store: Any) -> dict[str, Any]:
    """卷首题名区另外写的几样，只取书档里定了的：原书名照识书在书名页上认出来的，作者照定名那张表。没有的不写，不拿文件名顶。

    读者自己改过作者名的，不再带识书认的原文：那可能就是他要改的。
    """
    seen, table = front_desk.scouted(store) or {}, quote.table(store)
    author = table["author"] if table else {"text": "", "by": ""}
    original = (seen.get("author") or "").strip()
    out = {
        "原书名": (seen.get("title") or "").strip(), "原书名页": seen.get("title_page") or "", "作者": author["text"].strip(),
        "作者原名": original if author["text"].strip() and author["by"] != quote.READER and _letters(original) != _letters(author["text"]) else "",
        "书名谁定": table["book_title"]["by"] if table and table["book_title"]["text"] else "",
    }
    return {k: v for k, v in out.items() if v}
