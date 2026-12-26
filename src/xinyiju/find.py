"""找词：全书只有这一处认字面。查书、改名时找旧译法、模型要翻译稿，都从这里过。

全半角、大小写、引号破折号的写法、多出来的空白都不计较；写了的每个字都照字面，没有通配符。空格可以抵任何标点；
书名号、引号、间隔号、连字符没写也认得出。原文里的注号不挡着，缺口照“看不清”那几个字找。
"""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any, Collection, Iterable

from .models import GAP_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT

MAX_WORDS = 200

_NOTE = "\x00"  # 注号的位置；读者看见的字里没有它，任何两个字中间夹着它都不算隔开
_PIECE = re.compile(
    rf"(?P<note>{NOTE_MARKER_RE.pattern})|(?P<gap>{GAP_MARKER_RE.pattern})|(?P<dots>[.．]{{3,}}|[…⋯‥]+)|(?P<space>\s+)|"
    r"(?P<char>.[\u0300-\u036f\u1ab0-\u1aff\u20d0-\u20ff\u3099\u309a]*)", re.DOTALL)
_SAME = {ord(c): to for chars, to in (
    ("“”„‟«»‹›「」『』《》〈〉", '"'), ("‘’‚‛′‵`´", "'"), ("‐‑‒–—―−─", "-"), ("。", "."), ("、", ","),
    ("・•‧∙", "·"), ("〜", "~"), ("【〔〖", "["), ("】〕〗", "]")) for c in chars}
_SOFT = "[\"'·\\-\x00]*"
_ANY = " .,;:!?\"'·…~()\\[\\]<>\x00\\-"


def _plain_chars(piece: str) -> str:
    """一个字（连同叠在它上面的符号）化成比较用的样子。"""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", piece).casefold())
    return "".join(c for c in folded.translate(_SAME) if unicodedata.category(c) != "Cf")


def _wide(char: str) -> bool:
    return unicodedata.east_asian_width(char) in "WF"


def _narrow_word(char: str) -> bool:
    return char.isalnum() and not _wide(char)


def _fold(text: str) -> tuple[str, list[tuple[int, int]]]:
    """化成比较用的字串，每个字都记着原来在第几个字到第几个字。空白连成一个，标点的几种写法归成一种。"""
    chars: list[str] = []
    at: list[tuple[int, int]] = []
    for m in _PIECE.finditer(text):
        kind = m.lastgroup
        piece = {"note": _NOTE, "dots": "…", "space": " "}.get(kind)
        if piece is None:
            piece = "".join(map(_plain_chars, UNNUMBERED_GAP_TEXT)) if m["gap"] else _plain_chars(m.group())
        for c in piece:
            if chars and c == chars[-1] and c in " -…":
                at[-1] = (at[-1][0], m.end())
            else:
                chars.append(c)
                at.append(m.span())
    return "".join(chars), at


def _without_spare_spaces(folded: str, at: list[tuple[int, int]]) -> tuple[str, list[tuple[int, int]]]:
    """只有两头都是外文字母、数字的空白才分得开词，别处的不算数。"""
    kept = [i for i, c in enumerate(folded) if c != " " or _parts_words(folded, i)]
    return "".join(folded[i] for i in kept), [at[i] for i in kept]


def _parts_words(folded: str, i: int) -> bool:
    left, right = folded[:i].rstrip(_NOTE + " ")[-1:], folded[i + 1:].lstrip(_NOTE + " ")[:1]
    return bool(left and right) and _narrow_word(left) and _narrow_word(right)


def _pattern(words: str) -> re.Pattern[str] | None:
    asked = _fold(words)[0].replace(_NOTE, "").strip()
    if not asked:
        return None
    out = [re.escape(asked[0])]
    for i in range(1, len(asked)):
        c, before = asked[i], asked[i - 1]
        if c == " ":
            out.append(f"[{_ANY}]{'+' if _narrow_word(before) and _narrow_word(asked[i + 1]) else '*'}")
        else:
            out.append(("" if before == " " else _SOFT if _wide(c) or _wide(before) else _NOTE + "*") + re.escape(c))
    return re.compile("".join(out))


def _core(text: str) -> str:
    """只剩字母、数字、汉字。它里面没有，细找也一定没有；整串一次化，比逐字快得多。"""
    if "[[" in text:
        text = GAP_MARKER_RE.sub(UNNUMBERED_GAP_TEXT, NOTE_MARKER_RE.sub("", text))
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())
    return re.sub(r"[\W_]+", "", folded)


class Finder:
    """一个检索词，查许多段时只备一次。"""

    def __init__(self, words: str) -> None:
        self.pattern, self.core = _pattern(words), _core(words)

    def find(self, text: str, core: str | None = None) -> list[tuple[int, int]]:
        """core 是 _core(text)；同一段要找许多词的先算好一次给进来。"""
        if self.pattern is None or (self.core and self.core not in (_core(text) if core is None else core)):
            return []
        folded, at = _without_spare_spaces(*_fold(text))
        return [(at[m.start()][0], at[m.end() - 1][1]) for m in self.pattern.finditer(folded)]


def find_text(text: str, words: str) -> list[tuple[int, int]]:
    """words 在 text 里的每一处，交回 [起, 止)，照先后、不重叠。位置按 text 原样数，不会切开 [[注:…]]、[[缺:…]]。"""
    return Finder(words).find(text)


_finder = functools.lru_cache(maxsize=512)(Finder)  # 改名时同一批旧译法要在每一段里找一遍


def find_all(text: str, words: Iterable[str]) -> list[tuple[int, int, str]]:
    """几个词一起找，保留所有命中（包括长短重叠的候选），交回 [起, 止, 是哪个词)，照先后排序。"""
    core = _core(text)
    every = [(a, b, -len(word), word) for word in set(words) for a, b in _finder(word).find(text, core)]
    return [(a, b, word) for a, b, _, word in sorted(every)]


def find_any(text: str, words: Iterable[str]) -> list[tuple[int, int, str]]:
    """几个词一起找，交回 [起, 止, 是哪个词)，照先后、不重叠。同一处认得出几个的，认长的那个。"""
    core = _core(text)
    every = [(a, a - b, -len(word), word) for word in set(words) for a, b in _finder(word).find(text, core)]
    out: list[tuple[int, int, str]] = []
    for a, size, _, word in sorted(every):
        if not out or out[-1][1] <= a:
            out.append((a, a - size, word))
    return out


def check_words(words: Any) -> str:
    """读者写的检索词：去掉前后空白再数，照 Unicode 的字数。空的和太长的各说各的；交回去过空白的，往下都用它。"""
    words = words.strip() if isinstance(words, str) else ""
    if len(words) > MAX_WORDS:
        raise ValueError(f"关键词最多 {MAX_WORDS} 个字，现在是 {len(words)} 个，请删短一些")
    if _pattern(words) is None:
        raise ValueError("请输入关键词")
    return words


# --- 给模型调阅 ---

# 哪道工序准翻本书的哪一类。没写在这里的一律不准；原文、书情、译名表、注、导读和旧案，哪道都不准从这里翻
FOR_MODEL: dict[str, str] = dict.fromkeys(("read_through", "note_plan", "note_window", "guide", "note_audit"), "译文")


class NotAllowed(ValueError):
    """这道工序不准调阅。"""


def _asked_by_model(words: Any) -> str:
    """模型要查的词。这句原话会写进给它的答复，收哪些、不收哪些也看得见：两样都不跟着读者那一路改。"""
    if not isinstance(words, str) or len(words) > MAX_WORDS or _pattern(words) is None:
        raise ValueError(f"要写上找什么字，最多 {MAX_WORDS} 个")
    return words


def lookup_for_model(process_name: str, kind: str, texts: dict[str, str], asked: dict[str, list[str]], *, most: int,
                     own: Collection[str] = ()) -> dict[str, Any]:
    """替模型在本书里查一次：先给点名的段，再给有这些词的段，整段照全书次序给，最多 most 段；没给的说明为什么。

    texts 是调用的人手上核过的这一类文字（段号 → 照存的样子，照全书次序），不准看的段不要放进来；kind 说是哪一类。
    own 是它手上那一份里已有的段，不重给。asked 是它交来的 read_segments、find_words。
    """
    if FOR_MODEL.get(process_name) != kind:
        raise NotAllowed(f"工序 {process_name} 不准翻{kind}")
    there = "别的章的译文" if own else "译文"
    can = [sid for sid in texts if sid not in own]
    found: list[str] = []
    denied: list[str] = []
    for sid in dict.fromkeys(asked["read_segments"]):
        if sid in texts and sid not in own:
            found.append(sid)
        else:
            denied.append(f"段 {sid}：{'就在你手上这一份里' if sid in own else '这本书的译文里没有'}")
    for word in dict.fromkeys(asked["find_words"]):
        try:
            finder = Finder(_asked_by_model(word))
        except ValueError as exc:
            denied.append(f"“{word[:40]}”：查不了，{exc}")
            continue
        hits = [sid for sid in can if finder.find(texts[sid])]
        if not hits:
            denied.append(f"“{word}”：{there}里没有这个词")
        found += [sid for sid in hits if sid not in found]
    if len(found) > most:
        denied.append(f"找到 {len(found)} 段，一次最多给 {most} 段")
    given = set(found[:most])
    return {"looked_up": [{"segment_id": sid, "text": texts[sid]} for sid in can if sid in given], "not_given": denied}
