"""网页的成品核对。

打开写好的一版网页逐项核。实际只从磁盘上的字节读；预期从底本快照、各段办到哪一步、收下的译文
和存下的原文件自己算。不导入生成那一方的任何东西，文件名和句式都照网页的结构约定在这里另写一遍。

照委托不译的部分，原文收在正文之后、原注之前的 section.aside 里，哪些段归这里由调用的人点名。
AI 注（K19）和导读（K20）：该有哪几条、挂在哪个字后面、书末照实写什么，都从库里现在采用的成果自己算，
不听拼网页的那一方说；没做这道工艺的书，照旧一条也不许有。

核对范围有两种，由制作的一方声明，这里照声明另算一遍：
- 完整：选了的 AI 注、导读都得有了交代，留下的一条不少。
- 正文：注和导读一条也不许有，卷首、书末写明缺哪几样；附项其实早办齐了的，声明不认（K22），不许退称先读版蒙混过去。
正文、原注、图、四类挂账、目录两种范围一样核，少一段就不过。目录从 e_state.outline 取事实，怎样套层自己另排。
书名可以不进目录、章号和章名可以并成一条，卷首另写原书名和作者。哪几条并了、哪一条没列，从网页上看出来，
再在这里另核凭据够不够：紧挨着印的两个题名，前一个只是个章号，后一个照印的样子站得住是名字；没列的就是书名，印了几遍都算，
底下没有自己的正文，接着就起章。凭据不够的照少了一条算。
先读版没有另抄整页原图的，文件夹里不许冒出页图，图和校验值照书内原件核。

只读，不改任何文件；只核对不对得上，不判断译文好坏，也不比长度。K1 至 K22 是核对项的代号，报错时带着，各管什么见下面各段的小标题。
"""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable

from . import decisions, e_state
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .d_deliver import _plainly, check_draft
from .d_doubts import seam_of
from .models import GAP_MARKER_RE, MALFORMED_MARKER_RE, NOTE_MARKER_RE, UNNUMBERED_GAP_TEXT
from .page_images import crop_figure
from . import pricing
from .registry import (
    FIGURE_MODES,
    WEB_ENTRY_FILE,
    WEB_SEGMENT_STATES,
    WEB_SEGMENT_STATES_WITHOUT_TRANSLATION,
)

NOTICE = "本书由 AI 翻译，建议联网查证"
NOTICE_WITH_NOTES = "本书由 AI 翻译并加注，建议联网查证"
NOTICE_SAMPLE = "。这是样书，译文是模拟的，不是真译稿"  # 用假模型办的、新办法的书
UNTRANSLATED = "这一段没有译成"
LOOSE_TEXT = "待定位：这一段的译文后来改过，原来挂的地方定不准了，暂放在段末。"
NOT_YET_TEXT = "还没有办齐，不在这一份里"
# 只是个章号的题名长什么样：第几章、卷几、Chapter IV、光一个数
_NUMERALS = "[0-9]+|[〇零一二两三四五六七八九十百]+|[ivxlc]+|" + "|".join(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "first second third fourth fifth sixth seventh eighth ninth tenth".split())
_NTH_RE = re.compile(rf"第\s*(?:{_NUMERALS})\s*[章回节講讲课幕场卷部篇编辑册]|[章卷部篇编辑册]\s*(?:{_NUMERALS})")
_COUNT_RE = re.compile(rf"\W*(?:{_NTH_RE.pattern}|(?:[^\W\d_]+\W+){{0,2}}(?:{_NUMERALS}))\W*")
# 一到二百各种写法，倒过来查：认得出这一条写的是第几
_COUNTS = {word: n for n in range(1, 201) for tens, ones, hundred in [(n % 100 // 10, n % 10, n // 100)] for word in (
    str(n), "c" * hundred + ("", "x", "xx", "xxx", "xl", "l", "lx", "lxx", "lxxx", "xc")[tens] + ("", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix")[ones],
    (f"{'〇一二'[hundred]}百" if hundred else "") + ("零" if hundred and ones and not tens else "")
    + (f"{'' if tens == 1 and not hundred else '〇一二三四五六七八九'[tens]}十" if tens else "") + ("" if not ones else "〇一二三四五六七八九"[ones]))}
_DIGIT_RE = re.compile(r"[0-9]+|[〇零一二两三四五六七八九十百]+|(?<![^\W\d_])[ivxlc]+(?![^\W\d_])")
_ONLY_COUNT_RE = re.compile(rf"\W*(?:第|章|卷|部|(?:chapter|part|book|volume|act|scene)\W+)?\s*({_DIGIT_RE.pattern})\s*[章回节講讲课幕场卷部篇编辑册]?\W*")
_CHAPTER_RE = re.compile(r"第[^章]+章")
_VOLUME_RE = re.compile(r"[卷部篇编辑册幕]|\b(?:part|book|volume|act)\b")
# 一看就自成一篇的：带不带编号、带不带谁写的都算
_SEPARATE_RE = re.compile(r"^附录|^致读者|^跋$|后记$|提要$|(?:^|[版自译])序$|^作者的话$")
_SEPARATE_ABROAD_RE = re.compile(r"^(?:appendix|preface|foreword)(?![-\w])|^to the reader$|(?<![-\w])(?:afterword|postscript)$")
_ABOUT_TITLED = "书名和作者|版次|原件|译了哪些|没译成|没抄出来|没对校|没校完|看不清|没有着落|空白和略过|定名|读者改定|校对和通读|AI 注|导读|没做的|来处".split("|")
NOT_DONE_TEXT = "没有做通读，没有 AI 注，没有导读"
_PROOFREAD_DONE = ("没发现疑问", "有疑问", "复看后仍拿不准")
_NOT_ASKED = "没委托"  # 读者没有委托办的页：写明就行，不算没对校
_SHOWS_SOURCE = ("没译成", "不译")  # 就位的是原文
_NO_FOLD = ("无文字", "不译")      # 没有另外展开的原文
_MARKER_RE = re.compile(f"{NOTE_MARKER_RE.pattern}|{GAP_MARKER_RE.pattern}")
_BAD_ENTITY_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|#13);)")
_STYLE_BANNED = ("url(", "@import", "//")
_SCRIPT_BANNED = (
    "//", "http", "fetch", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import", "eval",
    "Function(", "window.open", "localStorage",
)

# 各种元素（标签名.class）→（属性，里面许放什么，许不许直接放字）。不在表里的一律算多出来的。
_SEG_ATTRS = "class id data-seg data-role data-state"
_TEXTS = "div.text|h2.text|div.text table"
_INLINE = "a.ref|a.ref ai|sup.ref-dead|a.gap"
_RULES: dict[str, tuple[frozenset[str], frozenset[str], bool]] = {
    kind: (frozenset(attrs.split()), frozenset(kids.split("|")) - {""}, has_text)
    for kind, attrs, kids, has_text in (
        ("html", "lang", "head|body", False),
        ("head", "", "meta|title|style", False),
        ("title", "", "", True),
        ("style", "", "", True),
        ("script", "", "", True),
        ("body", "", "header.front|section.guide|nav.toc|main.book|section.aside|section.notes|section.ai-notes|section.empty-pages|section.about"
                     "|div.note-panel|div.viewer|script", False),
        ("header.front", "class", "h1|p.origin|p.author|p.notice|p.scope|p.ways", False),
        ("p.origin", "class", "", True),
        ("p.author", "class", "", True),
        ("p.scope", "class", "", True),
        ("p.ways", "class", "a", False),
        ("h1", "", "", True),
        ("p.notice", "class", "", True),
        ("nav.toc", "class", "h2|ol", False),
        ("h2", "", "", True),
        ("ol", "", "li", False),
        ("ul", "", "li", False),
        ("li", "", "a|a.toc-link|a.page-link|a.seg-link|ol", True),
        ("a", "href", "", True),
        ("a.toc-link", "class href", "", True),
        ("a.page-link", "class href", "", True),
        ("a.seg-link", "class href", "", True),
        ("main.book", "class id", "section.seg|figure.seg|section.lost-page", False),
        ("section.seg", _SEG_ATTRS, f"p.untranslated|{_TEXTS}|details.src|p.by-reader|p.page-links", False),
        ("figure.seg", _SEG_ATTRS, "img.figure|figcaption|p.by-reader|p.page-links", False),
        ("img.figure", "class src alt", "", False),
        ("figcaption", "", "p.untranslated|div.text|details.src|p.by-reader|p.page-links", False),
        ("section.aside", "class", "h2|section.seg|figure.seg|section.seg note", False),
        ("p.untranslated", "class", "", True),
        ("p.by-reader", "class", "", True),
        ("div.text", "class", _INLINE, True),
        ("h2.text", "class", _INLINE, True),
        ("div.text table", "class", _INLINE, True),
        ("a.ref", "class id href", "sup", False),
        ("a.ref ai", "class id href", "sup", False),
        ("section.guide", "class", "details.guide-fold", False),
        ("details.guide-fold", "class", "summary.guide-head|div.guide-text", False),
        ("summary.guide-head", "class", "", True),
        ("div.guide-text", "class id", "", True),
        ("section.ai-notes", "class id", "h2|section.ai-note", False),
        ("section.ai-note", "class id data-note", "h3.note-head|div.note-text|p.loose|p.back", False),
        ("p.loose", "class", "", True),
        ("div.note-text", "class", "", True),
        ("sup", "", "", True),
        ("sup.ref-dead", "class", "", True),
        ("a.gap", "class href", "", True),
        ("details.src", "class", "summary|div.src-text|div.src-text table|p.by-reader|p.page-links", False),
        ("summary", "", "", True),
        ("div.src-text", "class", "sup.src-ref|a.gap", True),
        ("div.src-text table", "class", "sup.src-ref|a.gap", True),
        ("sup.src-ref", "class", "", True),
        ("p.page-links", "class", "a.page-link", False),
        ("section.lost-page", "class", "p.lost|p.page-links", False),
        ("p.lost", "class", "", True),
        ("section.notes", "class", "h2|section.seg note", False),
        ("section.seg note", _SEG_ATTRS,
         f"h3.note-head|p.untranslated|{_TEXTS}|details.src|p.by-reader|p.page-links|p.back", False),
        ("h3.note-head", "class", "span.note-no", True),
        ("span.note-no", "class", "", True),
        ("p.back", "class", "a.back-link", True),
        ("a.back-link", "class href", "", True),
        ("section.empty-pages", "class", "h2|ul", False),
        ("section.about", "class id", "h2|dl", False),
        ("dl", "", "dt|dd", False),
        ("dt", "", "", True),
        ("dd", "data-item", "ul|p", True),
        ("p", "", "", True),
        ("div.note-panel", "class role aria-label hidden", "", False),
        ("div.viewer", "class role aria-modal aria-label hidden",
         "div.viewer-bar|div.viewer-body|ol.page-index", False),
        ("div.viewer-bar", "class", "span.viewer-title|button.viewer-prev|button.viewer-next|button.viewer-close",
         False),
        ("span.viewer-title", "class", "", False),
        ("button.viewer-prev", "type class", "", True),
        ("button.viewer-next", "type class", "", True),
        ("button.viewer-close", "type class", "", True),
        ("div.viewer-body", "class", "", False),
        ("ol.page-index", "class hidden", "li", False),
    )
}
# 写死的属性值和文字
_FIXED_ATTRS: dict[str, dict[str, str | None]] = {
    "html": {"lang": "zh-CN"},
    "div.note-panel": {"role": "dialog", "aria-label": "原注", "hidden": None},
    "div.viewer": {"role": "dialog", "aria-modal": "true", "aria-label": "原书页", "hidden": None},
    "ol.page-index": {"hidden": None},
    "button.viewer-prev": {"type": "button"},
    "button.viewer-next": {"type": "button"},
    "button.viewer-close": {"type": "button"},
}
_FIXED_TEXT = {
    "summary": "原文", "button.viewer-prev": "上一页", "button.viewer-next": "下一页", "button.viewer-close": "关闭",
}
# 每种元素里面正好放哪几样、什么次序（段、注和各清单另核）
_FIXED_KIDS = {
    "html": ["head", "body"],
    "head": ["meta", "meta", "title", "style"],
    "nav.toc": ["h2", "ol"],
    "section.lost-page": ["p.lost", "p.page-links"],
    "section.empty-pages": ["h2", "ul"],
    "section.about": ["h2", "dl"],
    "a.ref": ["sup"],
    "a.ref ai": ["sup"],
    "section.guide": ["details.guide-fold"],
    "div.viewer": ["div.viewer-bar", "div.viewer-body", "ol.page-index"],
    "div.viewer-bar": ["span.viewer-title", "button.viewer-prev", "button.viewer-next", "button.viewer-close"],
}
_METAS = [
    {"charset": "utf-8"},
    {"name": "viewport", "content": "width=device-width, initial-scale=1"},
]
_HEADINGS = {
    "nav.toc": "目录", "section.aside": "没有译的部分", "section.notes": "原注", "section.ai-notes": "AI 注", "section.empty-pages": "没有正文的页", "section.about": "关于这个中文版",
}
_SEG_KINDS = ("section.seg", "figure.seg", "section.seg note")
_TEXT_KINDS = tuple(_TEXTS.split("|"))
_SRC_KINDS = ("div.src-text", "div.src-text table")


class WebCheckError(RuntimeError):
    """成品核对不过。problems 是逐条的错处，点名哪一项、哪个对象、原书第几页、预期什么、实际什么。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__(f"成品核对不过，共 {len(self.problems)} 处：\n" + "\n".join(self.problems))


def web_problems(
    store: Any,
    folder: Path,
    snapshot: dict[str, Any],
    states: dict[str, dict[str, Any]],
    *,
    title: str,
    figure_modes: dict[str, str],
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    recheck_pages: bool = True,
    aside: frozenset[str] = frozenset(),
    scope: str = "完整",
    pages_copied: bool = True,
) -> list[str]:
    """打开写好的这一版网页逐项核，交回全部错处；空清单即过。只读，不改任何文件。

    recheck_pages 为假时不从原文件重核页图（K1），给不考出图的测试，和不带整页原图的先读版用。
    scope、pages_copied 是制作的一方声明的：先读的正文还是完整的，整页原图抄没抄进来。
    """
    return _Check(store, Path(folder), snapshot, states, title, figure_modes, page_config, aside, scope, pages_copied).run(recheck_pages)


def check_web(
    store: Any,
    folder: Path,
    snapshot: dict[str, Any],
    states: dict[str, dict[str, Any]],
    *,
    title: str,
    figure_modes: dict[str, str],
    page_config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
    recheck_pages: bool = True,
    aside: frozenset[str] = frozenset(),
    scope: str = "完整",
    pages_copied: bool = True,
) -> None:
    """有错处就抛 WebCheckError；都对就什么也不交回。"""
    problems = web_problems(
        store, folder, snapshot, states,
        title=title, figure_modes=figure_modes, page_config=page_config, recheck_pages=recheck_pages, aside=aside,
        scope=scope, pages_copied=pages_copied,
    )
    if problems:
        raise WebCheckError(problems)


# --- 读网页：把字节读成一棵树 ---


class _Node:
    """一个元素。kids 里是下级元素和文字。"""

    def __init__(self, tag: str, attrs: list[tuple[str, str | None]], parent: "_Node | None", line: int) -> None:
        self.tag = tag
        self.pairs = attrs
        self.attrs: dict[str, str | None] = {}
        for name, value in attrs:
            self.attrs.setdefault(name, value)  # 同名属性浏览器认前一个
        self.parent = parent
        self.line = line
        self.kids: list["_Node | str"] = []

    @property
    def kind(self) -> str:
        cls = self.attrs.get("class")
        return self.tag if cls is None else f"{self.tag}.{cls}"

    def get(self, name: str) -> str:
        return self.attrs.get(name) or ""

    @property
    def elements(self) -> list["_Node"]:
        return [k for k in self.kids if isinstance(k, _Node)]

    def child(self, *kinds: str) -> "_Node | None":
        return next((k for k in self.elements if k.kind in kinds), None)

    def walk(self) -> Iterable["_Node"]:
        """自己和全部下级，照文件里的次序。"""
        yield self
        for kid in self.elements:
            yield from kid.walk()

    def all(self, *kinds: str) -> list["_Node"]:
        return [n for n in self.walk() if n is not self and n.kind in kinds]

    @property
    def text(self) -> str:
        return "".join(k if isinstance(k, str) else k.text for k in self.kids)

    def up(self, *kinds: str) -> "_Node | None":
        node: _Node | None = self
        while node is not None and node.kind not in kinds:
            node = node.parent
        return node


class _Tree(HTMLParser):
    """只搭树、记毛病，不替写错的网页圆场。"""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("", [], None, 0)
        self.at = self.root
        self.faults: list[str] = []
        self.doctypes: list[str] = []
        self.feed(source)
        self.close()
        while self.at is not self.root:
            self.faults.append(f"标签没配平：第 {self.at.line} 行的 <{self.at.tag}> 没有结束")
            self.at = self.at.parent

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, attrs, self.at, self.getpos()[0])
        self.at.kids.append(node)
        if tag not in ("meta", "img", "link", "base", "br", "hr", "input", "source", "embed", "wbr", "area", "col", "track"):
            self.at = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # 浏览器不认斜杠，照开始标签办
        self.faults.append(f"第 {self.getpos()[0]} 行的 <{tag}> 写了斜杠")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self.at.tag == tag:
            self.at = self.at.parent
            return
        self.faults.append(f"标签没配平：第 {self.getpos()[0]} 行的 </{tag}> 对不上"
                           f"第 {self.at.line} 行的 <{self.at.tag}>")
        node = self.at
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.at = node.parent

    def handle_data(self, data: str) -> None:
        if self.at.kids and isinstance(self.at.kids[-1], str):
            self.at.kids[-1] += data
        else:
            self.at.kids.append(data)

    def handle_comment(self, data: str) -> None:
        self.faults.append(f"第 {self.getpos()[0]} 行有网页注释：{_short(data)}")

    def handle_decl(self, decl: str) -> None:
        self.doctypes.append(decl)

    def unknown_decl(self, data: str) -> None:
        self.faults.append(f"第 {self.getpos()[0]} 行有不认识的声明：{_short(data)}")

    def handle_pi(self, data: str) -> None:
        self.faults.append(f"第 {self.getpos()[0]} 行有不认识的声明：{_short(data)}")


def _short(text: str, limit: int = 60) -> str:
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    return f"“{text[:limit]}…”" if len(text) > limit else f"“{text}”"


def _flat(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().lower()


def _plain_letters(text: str) -> str:
    """比书名、人名用：只看字母和字，不分大小写、不看重音。"""
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if c.isalnum())


# --- 记号串：一段文字切成一串，逐个比 ---
# ("字", 文字)、("注", 显示的写法, 通到的段号)、("死注", 显示的写法)、("缺", 第几页, 显示的字)、
# ("AI注", 显示的写法, 通到的注号)

_Token = tuple


def _add_text(tokens: list[_Token], text: str) -> None:
    if not text:
        return
    if tokens and tokens[-1][0] == "字":
        tokens[-1] = ("字", tokens[-1][1] + text)
    else:
        tokens.append(("字", text))


def _shown(token: _Token) -> str:
    """读者看到的字。"""
    return token[2] if token[0] == "缺" else token[1]


class _Check:
    def __init__(
        self, store: Any, folder: Path, snapshot: dict[str, Any], states: dict[str, dict[str, Any]],
        title: str, figure_modes: dict[str, str], config: PageImageConfig, aside: frozenset[str],
        scope: str = "完整", pages_copied: bool = True,
    ) -> None:
        self.scope, self.pages_copied = scope, pages_copied
        self.aside_ids = aside
        self.store, self.folder, self.snapshot, self.states = store, folder, snapshot, states
        self.title, self.figure_modes, self.config = title, figure_modes, config
        self.problems: list[str] = []
        self.body: _Node | None = None
        self.frames: dict[str, list[_Node]] = {}  # 段号 → 网页里它的外框（弄重了就不止一个）
        self.want_files: set[str] = set()

    # --- 总次序 ---

    def run(self, recheck_pages: bool) -> list[str]:
        if recheck_pages or not self.pages_copied:
            self._step("K1", self._k1_draft)
        inputs_ok = self._step("K2", self._k2_inputs)
        if not inputs_ok:
            # 输入不齐就没有可比的预期，这是程序丢的，确认参数也不放行
            self._say("K2", "输入不齐，后面各项没法核")
            return self.problems
        for code, step in (("K3", self._k3_files), ("K4", self._k4_page_images), ("K6", self._read_page),
                           ("K5", self._k5_figures)):
            self._step(code, step)
        if self.body is None:
            return self.problems
        for code, step in (
            ("K6", self._k6_structure), ("K7", self._k7_main), ("K8", self._k8_marks),
            ("K9", self._k9_texts), ("K10", self._k10_sources), ("K11", self._k11_page_links),
            ("K12", self._k12_notes), ("K13", self._k13_back), ("K14", self._k14_pages_open),
            ("K15", self._k15_front), ("K16", self._k16_about), ("K17", self._k17_no_outside),
            ("K18", self._k18_no_inner_marks), ("K19", self._k19_ai_notes), ("K20", self._k20_guide),
            ("K21", self._k21_by_reader), ("K22", self._k22_scope),
        ):
            self._step(code, step)
        return self.problems

    def _step(self, code: str, step: Callable[[], None]) -> bool:
        """核一项；核对自己出错也算错处，不往外抛。交回这一项是不是没有错处。"""
        before = len(self.problems)
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - 核不下去就是不过，写明原因
            self._say(code, f"这一项核不下去：{type(exc).__name__}：{exc}")
        return len(self.problems) == before

    def _say(self, code: str, text: str) -> None:
        self.problems.append(f"{code} {text}")

    # --- 预期用的小件 ---

    def _pages_words(self, seg: dict[str, Any]) -> str:
        return "原书第 " + "、".join(str(self.page_no[p]) for p in seg["pages"]) + " 页"

    def _name(self, sid: str | None) -> str:
        """报错时怎样称呼一段。"""
        seg = self.segs.get(sid)
        if seg is None:
            return f"段 {sid}（底本里没有）" if sid else "没有段号的一块"
        note = self._note_words(seg) if seg["role"] == "原注" else seg["role"]
        return f"段 {sid}（{self._pages_words(seg)}，{note}）"

    def _note_words(self, seg: dict[str, Any]) -> str:
        """一条原注怎样称呼：印刷注号照原样，首尾空白也不去；没有的只写“原注”。"""
        return f"原注 {seg['note_no']}" if seg["note_no"] else "原注"

    def _page_path(self, page_no: int) -> str:
        return f"pages/page-{page_no:04d}.png"

    def _printed(self, sid: str) -> str:
        """注号显示成什么：那条原注的印刷注号；没有的写“注”。"""
        return self.segs[sid]["note_no"] or "注"

    def _tokens(self, text: str, *, linked: bool) -> list[_Token]:
        """把库里的一段文字切成预期的记号串。linked 为假时（展开的原文）注号都点不动。"""
        out: list[_Token] = []
        end = 0
        for found in _MARKER_RE.finditer(text):
            _add_text(out, text[end:found.start()])
            end = found.end()
            note, gap = found.group(1), found.group(2)
            if gap is not None:
                out.append(("缺", self.gap_page.get(gap), UNNUMBERED_GAP_TEXT))
            elif note not in self.segs:
                out.append(("死注", note))
            elif linked:
                out.append(("注", self._printed(note), note))
            else:
                out.append(("死注", self._printed(note)))
        _add_text(out, text[end:])
        return out

    def _place(self, seg: dict[str, Any]) -> str:
        """书末清单里一段的去处。"""
        note = self._note_words(seg) if seg["role"] == "原注" else seg["role"]
        return f"{self._pages_words(seg)}，{note}"

    # --- K1 至 K4：底本、输入、文件 ---

    def _k1_draft(self) -> None:
        try:
            check_draft(self.store, self.config, *(() if self.pages_copied else ((),)))  # 不带整页原图的，只对数，不从原件重出图
        except Exception as exc:  # noqa: BLE001
            self._say("K1", f"底本核对不过：{exc}")

    def _k2_inputs(self) -> None:
        snap = self.snapshot
        self.page_no = {p["page_id"]: p["source_page_no"] for p in snap["pages"]}
        self.page_of_path = {self._page_path(n): n for n in self.page_no.values()}
        self.segs = {s["segment_id"]: s for s in snap["segments"]}
        self.gap_page = {g["gap_id"]: self.page_no[g["page_id"]] for g in snap["gaps"]}
        kept = [s for s in snap["segments"] if s["segment_id"] not in self.aside_ids]
        self.asides = [s for s in snap["segments"] if s["segment_id"] in self.aside_ids]
        self.notes = [s for s in kept if s["role"] == "原注"]
        self.mains = [s for s in kept if s["role"] != "原注"]
        self.everything = self.mains + self.asides + self.notes  # 网页里从上到下的次序
        for sid in sorted(self.aside_ids - set(self.segs)):
            self._say("K2", f"说要收在书末的段 {sid} 底本里没有")
        for sid, item in self.states.items():
            if item.get("state") == "不译" and sid not in self.aside_ids:
                self._say("K2", f"{self._name(sid)}：记着不译，却没有点名收在书末")
        self.figures = [s for s in snap["segments"] if s["role"] == "图"]
        self.figure_path: dict[str, str] = {}
        self.version_no: dict[str, int] = {}
        self.place_text: dict[str, str] = {}

        for sid in sorted(set(self.states) - set(self.segs)):
            self._say("K2", f"各段状态里多出底本没有的段 {sid}")
        for seg in snap["segments"]:
            self._k2_segment(seg)

        for sid in sorted(set(self.figure_modes) - {s["segment_id"] for s in self.figures}):
            self._say("K2", f"图的放法里多出 {self._name(sid)}，它不是图")
        for rank, seg in enumerate(self.figures, start=1):
            sid = seg["segment_id"]
            mode = self.figure_modes.get(sid)
            if mode not in FIGURE_MODES:
                self._say("K2", f"{self._name(sid)}：没写明放裁图还是整页，给的是 {mode!r}")
            elif mode == "整页":
                self.figure_path[sid] = self._page_path(self.page_no[seg["figure_page_id"]])
            else:
                self.figure_path[sid] = f"figures/figure-{rank:04d}.png"

        self.refs_to: dict[str, list[tuple[str, int]]] = {s["segment_id"]: [] for s in self.notes}
        for seg in self.everything:
            sid = seg["segment_id"]
            seen: Counter[str] = Counter()
            for token in self._tokens(self.place_text.get(sid, ""), linked=True):
                if token[0] == "注" and token[2] in self.refs_to:
                    seen[token[2]] += 1
                    self.refs_to[token[2]].append((sid, seen[token[2]]))
        self._k2_annotations()
        words = ["[[注:", "[[缺:", *self.segs, *self.gap_page, *(note["note_id"] for note in self.ai)]
        self.inner_re = re.compile("|".join(map(re.escape, words)))

    def _kept(self, kind: str) -> dict[str, dict[str, Any]]:
        """这一种成果现在采用的内容，按对象号。"""
        return {k: r.content for k, r in self.store.list_adopted_artifacts(artifact_kind=kind).items()}

    def _k2_annotations(self) -> None:
        """该有哪几条 AI 注、按什么先后编号、记号插在第几个字后面、有没有导读，都从库里算。"""
        self.ai: list[dict[str, Any]] = []
        self.ai_at: dict[str, list[tuple[int, str, str]]] = {}  # 段号 → （第几个字以后, 记号写什么, 注号）
        self.guide: dict[str, Any] | None = None
        self.loose: set[str] = set()  # 挂不住的几条
        asked = self._kept("commission").get("book", {}).get("choices", {})
        self.asked = asked if "AI 注" in asked else None  # 空的是没做这道工艺的书
        self.not_yet = [k for k in ("AI 注", "导读") if self.asked and self.asked[k]] if self.scope == "正文" else []
        if self.scope not in ("正文", "完整") or (self.scope == "正文" and not self.not_yet):
            self._say("K2", f"声明的范围“{self.scope}”这本书用不上")
        if self.asked is None or self.scope == "正文":
            return
        notes = self._kept("ai_note")
        kept = {k for k, v in self._kept("note_verdict").items() if v["verdict"] == "留" and k != "guide"}
        for note_id in sorted(kept ^ set(notes)):
            self._say("K2", f"AI 注 {note_id}：{'复审说留，库里却没有落下来' if note_id in kept else '没有复审的“留”，库里却有'}")
        if self.asked["导读"]:
            self.guide = self._kept("guide_text").get("book")
            if self.guide is None:
                self._say("K2", "要了导读，库里却没有写明导读是什么、为什么没有")
        at = {seg["segment_id"]: i for i, seg in enumerate(self.everything)}
        found = []
        for note_id, note in notes.items():
            if note["state"] != "在用":
                continue
            sid = note["segment_id"]
            if sid not in at or not self.place_text.get(sid):
                self._say("K2", f"AI 注 {note_id} 要挂的段 {sid} 在书里没有，或者没有字")
                continue
            found.append((at[sid], self._ai_offset(sid, note["quote"]), note_id, note))
        for n, (_, offset, note_id, note) in enumerate(sorted(found, key=lambda x: x[:3]), start=1):
            self.ai.append(note)
            if self._came_loose(note):
                self.loose.add(note_id)
            words = f"AI注{n}" + ("（待定位）" if note_id in self.loose else "")
            self.ai_at.setdefault(note["segment_id"], []).append((offset, words, note_id))

    def _came_loose(self, note: dict[str, Any]) -> bool:
        """落注时那几个字正好一处，这一版的译文里却不是一处了。写明没有落点的、挂在表上的，本来就在段末，不算。"""
        now, then = self.states[note["segment_id"]].get("translation_version_id"), note["translation_version_id"]
        if not note["quote"] or not now or now == then or self.segs[note["segment_id"]]["role"] == "表":
            return False
        was = self.store.get_artifact_by_version_id(then) if then else None
        count = lambda text: len(text.split(note["quote"])) - 1  # noqa: E731
        return was is not None and count(was.content["translation"]) == 1 and count(self.place_text[note["segment_id"]]) != 1

    def _ai_offset(self, sid: str, quote: str) -> int:
        """引文在译文里正好一处就跟在它后面，不然在段末；表里不插，放的是原文的段也在末尾。"""
        text = self.place_text[sid]
        starts = [m.start() for m in re.finditer(f"(?={re.escape(quote)})", text)] if quote else []
        if len(starts) != 1 or self.segs[sid]["role"] == "表" or self.states[sid]["state"] in _SHOWS_SOURCE:
            return len(text)
        end = starts[0] + len(quote)
        return len(text) if any(m.start() < end < m.end() for m in _MARKER_RE.finditer(text)) else end

    def _place_tokens(self, sid: str, text: str) -> list[_Token]:
        """就位文字的记号串，AI 注的记号插在该在的地方。"""
        out, pos = [], 0
        for offset, words, note_id in self.ai_at.get(sid, []):
            out += [*self._tokens(text[pos:offset], linked=True), ("AI注", words, note_id)]
            pos = offset
        return out + self._tokens(text[pos:], linked=True)

    def _k2_segment(self, seg: dict[str, Any]) -> None:
        sid = seg["segment_id"]
        item = self.states.get(sid)
        if item is None:
            self._say("K2", f"{self._name(sid)}：没有交代办到哪一步")
            return
        state, version_id = item.get("state"), item.get("translation_version_id")
        if state not in WEB_SEGMENT_STATES:
            self._say("K2", f"{self._name(sid)}：办到哪一步写的是 {state!r}，不认识")
            return
        if state == "无文字" and seg["text"].strip():
            self._say("K2", f"{self._name(sid)}：底本里有文字，却记成“无文字”")
        if state != "无文字" and not seg["text"]:
            self._say("K2", f"{self._name(sid)}：底本里没有文字，却记成“{state}”")
        self._k2_text(sid, "原文", seg["text"])
        if state in WEB_SEGMENT_STATES_WITHOUT_TRANSLATION:
            if version_id is not None:
                self._say("K2", f"{self._name(sid)}：记的是“{state}”，却带着译文版本 {version_id}")
            self.place_text[sid] = seg["text"] if state in _SHOWS_SOURCE else ""
            return
        if version_id is None:
            self._say("K2", f"{self._name(sid)}：记的是“{state}”，却没写用哪一版译文")
            return
        record = self.store.get_artifact_by_version_id(version_id)
        if record is None:
            self._say("K2", f"{self._name(sid)}：译文版本 {version_id} 取不出来")
        elif record.artifact_kind != "translation" or record.artifact_id != sid:
            self._say("K2", f"{self._name(sid)}：版本 {version_id} 不是这一段的译文，"
                            f"是 {record.artifact_id} 的 {record.artifact_kind}")
        elif not isinstance(record.content.get("translation"), str):
            self._say("K2", f"{self._name(sid)}：译文版本 {version_id} 里没有译文")
        else:
            self.version_no[sid] = record.version_no
            self.place_text[sid] = record.content["translation"]
            self._k2_text(sid, "译文", self.place_text[sid])
            confirmed = self.snapshot.get("reader_marks", {}).get(sid)
            if confirmed is not None and sorted(m.group(0) for m in _MARKER_RE.finditer(self.place_text[sid])) != confirmed:
                self._say("K2", f"{self._name(sid)}：译文里的注号和缺口，和读者确认过的对不上")
            if UNNUMBERED_GAP_TEXT in self.place_text[sid]:
                self._say("K2", f"{self._name(sid)}：译文里有没编号的{UNNUMBERED_GAP_TEXT}")

    def _k2_text(self, sid: str, what: str, text: str) -> None:
        """这几种情形没法照结构约定写进网页，当场报。"""
        for found in MALFORMED_MARKER_RE.finditer(text):
            self._say("K2", f"{self._name(sid)}：{what}里有写坏的记号 {found.group(0)}")
        for gap in GAP_MARKER_RE.findall(text):
            if gap not in self.gap_page:
                self._say("K2", f"{self._name(sid)}：{what}里的缺口号 {gap} 没有出处")
        for note in NOTE_MARKER_RE.findall(text):
            if note in self.segs and self.segs[note]["role"] != "原注":
                self._say("K2", f"{self._name(sid)}：{what}里的注号指着 {self._name(note)}，它不是原注")
        if "\0" in text:
            self._say("K2", f"{self._name(sid)}：{what}里有浏览器存不住的空字符")

    def _k3_files(self) -> None:
        want = {WEB_ENTRY_FILE: "网页本身"}
        pages = {path: f"原书第 {n} 页的原页图" for path, n in self.page_of_path.items()}
        want.update(pages if self.pages_copied else {})
        for seg in self.figures:
            path = self.figure_path[seg["segment_id"]]
            if path not in want and path not in pages:
                want[path] = f"{self._name(seg['segment_id'])} 的裁图"
        self.want_files = {*want, *pages}  # 网页里链得到的；先读版的页图不在夹里，由程序从书内原件取
        found = list(self.folder.rglob("*"))
        have = {p.relative_to(self.folder).as_posix() for p in found if p.is_file()}
        for path in want:
            if path not in have:
                self._say("K3", f"缺文件 {path}（{want[path]}）")
        for path in sorted(have - set(want)):
            self._say("K3", f"多出文件 {path}")
        folders = {path.rsplit("/", 1)[0] for path in want if "/" in path}
        for path in sorted(p.relative_to(self.folder).as_posix() for p in found if p.is_dir()):
            if path not in folders:
                self._say("K3", f"多出文件夹 {path}")

    def _k4_page_images(self) -> None:
        if not self.pages_copied and self.scope != "正文":
            self._say("K4", "完整的一版要自带全部原页图")
        for page in self.snapshot["pages"]:
            path = self._page_path(page["source_page_no"])
            want = self.store.read_original_bytes(page["page_image_original_id"])
            got = self._read_page_image(path)
            if got is None:
                self._say("K4", f"原书第 {page['source_page_no']} 页的原页图 {path} 读不到")
            elif got != want:
                self._say("K4", f"原书第 {page['source_page_no']} 页的原页图 {path} 和存下的那一张不一样")

    def _read(self, path: str) -> bytes | None:
        target = self.folder / path
        return target.read_bytes() if target.is_file() else None

    def _read_page_image(self, path: str) -> bytes | None:
        """原页图：抄进来的读文件；先读版没抄的，照应办页单从书内取，再和页单记的校验值比。"""
        if self.pages_copied or path not in self.page_of_path:
            return self._read(path)
        page = next(p for p in self.snapshot["pages"] if p["source_page_no"] == self.page_of_path[path])
        data = self.store.read_original_bytes(page["page_image_original_id"])
        return data if hashlib.sha256(data).hexdigest() == page["sha256"] else None

    # --- 读 index.html ---

    def _read_page(self) -> None:
        raw = self._read(WEB_ENTRY_FILE)
        if raw is None:
            self._say("K6", f"{WEB_ENTRY_FILE} 读不到，网页里的各项都没法核")
            return
        if raw.startswith(b"\xef\xbb\xbf"):
            self._say("K6", f"{WEB_ENTRY_FILE} 带了 BOM")
        if b"\r" in raw:
            self._say("K6", f"{WEB_ENTRY_FILE} 里有 CR，换行只许用 LF")
        if not raw.endswith(b"\n") or raw.endswith(b"\n\n"):
            self._say("K6", f"{WEB_ENTRY_FILE} 末尾不是正好一个 LF")
        try:
            source = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._say("K6", f"{WEB_ENTRY_FILE} 不是 UTF-8，网页里的各项都没法核：{exc}")
            return
        self.tree = _Tree(source)
        for fault in self.tree.faults:
            self._say("K6", fault)
        if self.tree.doctypes != ["DOCTYPE html"] or not source.startswith("<!DOCTYPE html>"):
            self._say("K6", "开头不是正好一个 <!DOCTYPE html>")
        outside_code = re.sub(r"(?s)<(style|script)>.*?</\1>", lambda m: "\n" * m.group(0).count("\n"), source)
        for found in _BAD_ENTITY_RE.finditer(outside_code):
            line = outside_code.count("\n", 0, found.start()) + 1
            self._say("K6", f"第 {line} 行的 & 没有照约定转义：{_short(outside_code[found.start():][:20])}")
        html = self.tree.root.child("html")
        self.body = html.child("body") if html else None
        if self.body is None:
            self._say("K6", "没有 <html> 和 <body>，网页里的各项都没法核")
            return

        self.nodes = [n for n in self.tree.root.walk() if n is not self.tree.root]
        self.by_id: dict[str, _Node] = {}
        for node in self.nodes:
            if "id" in node.attrs:
                self.by_id.setdefault(node.get("id"), node)
        self.frame_before: dict[_Node, _Node | None] = {}  # 每个元素前面最近的一段，报错时说得出在哪里
        last = None
        for node in self.nodes:
            self.frame_before[node] = last
            if node.kind in _SEG_KINDS:
                last = node
                if node.get("data-seg") in self.segs:
                    self.frames.setdefault(node.get("data-seg"), []).append(node)

    def _area(self, kind: str) -> _Node | None:
        return self.body.child(kind)

    def _framed(self, segs: list[dict[str, Any]]) -> Iterable[tuple[str, dict[str, Any], _Node]]:
        for seg in segs:
            for frame in self.frames.get(seg["segment_id"], []):
                yield seg["segment_id"], seg, frame

    def _target(self, node: _Node | None) -> _Node | None:
        """顺着 href 的 # 找到元素。"""
        href = node.get("href") if node is not None else ""
        return self.by_id.get(href[1:]) if href.startswith("#") else None

    def _target_seg(self, node: _Node | None) -> str | None:
        """顺着 href 落到哪一段的外框；落空或落在别处交回 None。"""
        found = self._target(node)
        return found.get("data-seg") if found is not None and found.kind in _SEG_KINDS else None

    def _read_tokens(self, box: _Node) -> list[_Token]:
        """把网页里一个文字容器读成记号串。"""
        out: list[_Token] = []
        for kid in box.kids:
            if isinstance(kid, str):
                _add_text(out, kid)
            elif kid.kind == "a.ref":
                out.append(("注", kid.text, self._target_seg(kid)))
            elif kid.kind == "a.ref ai":
                found = self._target(kid)
                out.append(("AI注", kid.text, found.get("data-note") if found is not None and found.kind == "section.ai-note" else None))
            elif kid.kind == "a.gap":
                out.append(("缺", self.page_of_path.get(kid.get("href")), kid.text))
            elif kid.kind in ("sup.ref-dead", "sup.src-ref"):
                out.append(("死注", kid.text))
            else:
                out.append((f"不认识的 <{kid.kind}>", kid.text))
        return out

    def _near(self, node: _Node) -> str:
        """说清一个元素在哪里：所在的段，或者它前面最近的一段。"""
        frame = node.up(*_SEG_KINDS)
        if frame is not None:
            return f"在{self._name(frame.get('data-seg'))}里，第 {node.line} 行"
        last = self.frame_before[node]
        where = f"最近的一段是它前面的{self._name(last.get('data-seg'))}" if last is not None else "它前面还没有段"
        return f"第 {node.line} 行，{where}"

    # --- K5 图 ---

    def _k5_figures(self) -> None:
        pdf = self.store.read_original_bytes(self.snapshot["original_id"]) if self.figures else b""
        for seg in self.figures:
            sid, path = seg["segment_id"], self.figure_path[seg["segment_id"]]
            page = self.page_no[seg["figure_page_id"]]
            name = f"图 {sid}（原书第 {page} 页）"
            if self.figure_modes[sid] == "整页":
                record = next(p for p in self.snapshot["pages"] if p["page_id"] == seg["figure_page_id"])
                want, differs = self.store.read_original_bytes(record["page_image_original_id"]), "和存下的原页图不一样"
            else:
                want = crop_figure(pdf, page, seg["figure_box"], self.config).png_bytes
                differs = "和从原件重裁的不一样"
            got = self._read_page_image(path)
            if got is None:
                self._say("K5", f"{name}：应当用的文件 {path} 读不到")
            elif got != want:
                self._say("K5", f"{name}：文件 {path} {differs}")
            for frame in self.frames.get(sid, []):
                images = [n for n in frame.walk() if n.tag == "img"]
                if len(images) != 1:
                    self._say("K5", f"{name}：应当正好有一张图 {path}，实际 {len(images)} 张")
                for image in images:
                    src = image.get("src")
                    if src != path:
                        # 图号认段：连错的那个文件只要不是自己这张，画面也对不上
                        other = self._read_page_image(src) if src in self.want_files else None
                        tail = f"，画面{differs}" if other is not None and other != want else ""
                        self._say("K5", f"{name}：应当连 {path}，实际连 {src or '空'}{tail}")
                    if image.get("alt") != f"原书第 {page} 页的图":
                        self._say("K5", f"{name}：alt 应为“原书第 {page} 页的图”，实际“{image.get('alt')}”")

    # --- K6 结构 ---

    def _k6_structure(self) -> None:
        for kid in self.tree.root.kids:
            if isinstance(kid, str) and kid.strip():
                self._say("K6", f"<html> 外面冒出文字 {_short(kid.strip())}")
        if [n.kind for n in self.tree.root.elements] != ["html"]:
            self._say("K6", "最外层应当正好一个 <html>")
        for node in self.nodes:
            self._k6_node(node)

        metas = [dict(n.pairs) for n in self.nodes if n.tag == "meta"]
        if metas != _METAS:
            self._say("K6", f"meta 应为 {_METAS}，实际 {metas}")
        front = self._area("header.front")
        if front is not None:
            self._k6_kids(front, ["h1", *(kind for kind, _ in self._bylines()), "p.notice", *["p.scope"] * bool(self.not_yet), "p.ways"])
        has_empty_pages = any(self._empty_kind(p) for p in self.page_no)
        want = ["header.front"] + ["section.guide"] * bool(self.guide and self.guide["paragraphs"]) + ["nav.toc"] * bool(self._toc_segs()) + ["main.book"]
        want += ["section.aside"] * bool(self.asides)
        want += ["section.notes"] * bool(self.notes) + ["section.ai-notes"] * bool(self.ai) + ["section.empty-pages"] * has_empty_pages
        want += ["section.about", "div.note-panel", "div.viewer", "script"]
        self._k6_kids(self.body, want)
        for kind, heading in _HEADINGS.items():
            area = self._area(kind)
            if area is None:
                continue
            first = area.elements[0] if area.elements else None
            if first is None or first.kind != "h2" or first.text != heading:
                self._say("K6", f"{kind} 开头应当是标题“{heading}”")
        for sid, seg, frame in self._framed(self.everything):
            self._k6_frame(sid, seg, frame)
        for ident, count in Counter(n.get("id") for n in self.nodes if "id" in n.attrs).items():
            if count > 1:
                owners = [n for n in self.nodes if n.attrs.get("id") == ident]
                self._say("K6", f"id “{ident}”重复，出现 {count} 次：" + "；".join(self._near(n) for n in owners))

    def _k6_node(self, node: _Node) -> None:
        """一个元素：标签、属性、放在哪里、直接带的字。"""
        kind = node.kind
        for name, count in Counter(name for name, _ in node.pairs).items():
            if count > 1:
                self._say("K6", f"<{kind}> 的属性 {name} 写了 {count} 次（{self._near(node)}）")
        for name, value in node.pairs:
            if value is None and name != "hidden":
                self._say("K6", f"<{kind}> 的属性 {name} 没有值（{self._near(node)}）")
        if node.tag == "meta":  # 两个 meta 另外整个比
            return
        rule = _RULES.get(kind)
        if rule is None:
            self._say("K6", f"多出约定里没有的 <{kind}>（{self._near(node)}）")
            return
        attrs, kids, has_text = rule
        if kind == "div.guide-text" and node is not self._first_guide():
            attrs = attrs - {"id"}  # 落脚的 id 只在导读头一段上
        have = set(node.attrs)
        if kind == "li" and node.parent.up("section.about"):
            have -= {"data-seg"}
        for name in sorted(have - attrs):
            self._say("K6", f"<{kind}> 多出属性 {name}=“{node.get(name)}”（{self._near(node)}）")
        for name in sorted(attrs - have):
            self._say("K6", f"<{kind}> 少了属性 {name}（{self._near(node)}）")
        fixed = {**_FIXED_ATTRS.get(kind, {}), **({"aria-label": "注释"} if kind == "div.note-panel" and self.ai else {})}
        for name, value in fixed.items():
            if name in node.attrs and node.attrs[name] != value:
                self._say("K6", f"<{kind}> 的 {name} 应为 {value!r}，实际 {node.attrs[name]!r}（{self._near(node)}）")
        for kid in node.elements:
            if kid.kind in _RULES and kid.kind not in kids:
                self._say("K6", f"<{kid.kind}> 不该放在 <{kind}> 里（{self._near(kid)}）")
        for kid in node.kids:
            if isinstance(kid, str) and kid.strip() and not has_text:
                self._say("K6", f"<{kind}> 里冒出文字 {_short(kid.strip())}（{self._near(node)}）")
        if kind in _FIXED_TEXT and node.text != _FIXED_TEXT[kind]:
            self._say("K6", f"<{kind}> 应写“{_FIXED_TEXT[kind]}”，实际 {_short(node.text)}（{self._near(node)}）")
        if kind in _FIXED_KIDS:
            self._k6_kids(node, _FIXED_KIDS[kind])

    def _k6_kids(self, node: _Node, want: list[str]) -> None:
        got = [k.kind for k in node.elements]
        if got != want:
            self._say("K6", f"<{node.kind}> 里应当依次是 {'、'.join(want)}；实际 {'、'.join(got) or '空'}（{self._near(node)}）")

    def _k6_frame(self, sid: str, seg: dict[str, Any], frame: _Node) -> None:
        """一段的外框里依次放什么。没译成的标记归 K8，跳回那一行归 K13，读者改定归 K21。"""
        state, role = self.states[sid]["state"], seg["role"]
        inner = [self._text_kind(sid)] + (["p.page-links"] if state in _NO_FOLD else ["details.src"])
        if role == "图":
            want = ["img.figure"] + (["p.page-links"] if state == "无文字" else ["figcaption"])
        else:
            want = (["h3.note-head"] if role == "原注" else []) + inner
        self._k6_frame_kids(sid, frame, want)
        if role == "图" and state != "无文字":
            for caption in frame.all("figcaption"):
                self._k6_frame_kids(sid, caption, inner)
        for details in frame.all("details.src"):
            self._k6_frame_kids(sid, details, ["summary", self._source_kind(role), "p.page-links"])
        back = frame.child("p.back")
        if back is not None and frame.elements[-1] is not back:
            self._say("K6", f"{self._name(sid)}：“跳回引用处”应当放在最后")

    def _k6_frame_kids(self, sid: str, node: _Node, want: list[str]) -> None:
        got = [k.kind for k in node.elements if k.kind not in ("p.untranslated", "p.by-reader", "p.back")]
        if got != want:
            self._say("K6", f"{self._name(sid)} 的 <{node.kind}> 里应当依次是 {'、'.join(want)}；"
                            f"实际 {'、'.join(got) or '空'}")

    def _text_kind(self, sid: str) -> str:
        """就位文字该用哪种框。整段就是题名的才排成标题；段首兼着题名的，整段是正文。"""
        role = self.segs[sid]["role"]
        if role == "标题" and any(n["segment_id"] == sid and not n["whole"] for n in self._outline()):
            return "div.text"
        return {"标题": "h2.text", "表": "div.text table"}.get(role, "div.text")

    def _source_kind(self, role: str) -> str:
        return "div.src-text table" if role == "表" else "div.src-text"

    # --- K7、K12 次序 ---

    def _k7_main(self) -> None:
        want: list[Any] = [s["segment_id"] for s in self.mains]
        first_page = {s["segment_id"]: self.page_no[s["pages"][0]] for s in self.mains}
        for page in sorted(self.page_no[p] for p in self.snapshot["pending_pages"]):
            # 放在第一个首页不早于它的正文段前面；没有这样的段放在末尾。先放的占位页号都更小，留在它前面
            at = next((i for i, x in enumerate(want) if x in first_page and first_page[x] >= page), len(want))
            want.insert(at, page)
        area = self._area("main.book")
        got: list[Any] = []
        for node in area.elements if area else []:
            if node.kind == "section.lost-page":
                links = node.all("a.page-link")
                page = self.page_of_path.get(links[0].get("href")) if links else None
                got.append(page)
                self._same_rows("K7", f"没抄出来的页（{self._near(node)}）",
                                [f"原书第 {page} 页没有抄出来", self._page_row(page, "看原书第 {} 页")],
                                [n.text if n.kind == "p.lost" else self._link_row(n)
                                 for n in node.all("p.lost", "a.page-link")])
            else:
                got.append(node.get("data-seg"))
        self._same_order("K7", "正文", want, got)

    def _k12_notes(self) -> None:
        area = self._area("section.aside")
        self._same_order("K12", "没有译的部分", [s["segment_id"] for s in self.asides],
                         [n.get("data-seg") for n in area.elements if n.kind != "h2"] if area else [])
        area = self._area("section.notes")
        got = [n.get("data-seg") for n in area.elements if n.kind != "h2"] if area else []
        self._same_order("K12", "书末原注", [s["segment_id"] for s in self.notes], got)
        for sid, seg, frame in self._framed(self.notes + [s for s in self.asides if s["role"] == "原注"]):
            head = frame.child("h3.note-head")
            want = self._note_words(seg)
            if head is None or head.text != want:
                self._say("K12", f"{self._name(sid)}：注头应写“{want}”，实际“{head.text if head else '没有'}”")
            spans = [n.text for n in head.elements] if head else []
            if spans != ([seg["note_no"]] if seg["note_no"] else []):
                self._say("K12", f"{self._name(sid)}：注头里的印刷注号应为“{seg['note_no']}”，实际 {spans}")

    def _same_order(self, code: str, area: str, want: list[Any], got: list[Any]) -> None:
        """两串外框逐个比，分开报：缺、出现几次、多出、次序。整数是没抄出来那一页的占位。"""
        def name(item: Any) -> str:
            return f"原书第 {item} 页没有抄出来的占位" if isinstance(item, int) else self._name(item)

        counts = Counter(got)
        for i, item in enumerate(want):
            if not counts[item]:
                after = f"{name(want[i - 1])}后面" if i else "最前面"
                self._say(code, f"{area}少了{name(item)}，应当在{after}")
            elif counts[item] > 1:
                self._say(code, f"{area}里{name(item)}出现 {counts[item]} 次，应当正好 1 次")
        for item in counts:
            if item not in want:
                self._say(code, f"{area}里多出{name(item)}")
        left = [x for x in want if counts[x]]
        right = [x for x in dict.fromkeys(got) if x in want]
        for i, (a, b) in enumerate(zip(left, right), start=1):
            if a != b:
                moved = "、".join(name(x) for x, y in zip(left, right) if x != y)
                self._say(code, f"{area}从第 {i} 个位置起次序不同：预期{name(a)}，实际{name(b)}；位置不对的有{moved}")
                break

    # --- K8 身份和标识 ---

    def _k8_marks(self) -> None:
        for sid, seg, frame in self._framed(self.everything):
            name, state = self._name(sid), self.states[sid]["state"]
            want_kind = {"图": "figure.seg", "原注": "section.seg note"}.get(seg["role"], "section.seg")
            if frame.kind != want_kind:
                self._say("K8", f"{name}：外框应为 <{want_kind}>，实际 <{frame.kind}>")
            if frame.get("data-role") != seg["role"]:
                self._say("K8", f"{name}：身份应为“{seg['role']}”，实际“{frame.get('data-role')}”")
            if frame.get("data-state") != state:
                self._say("K8", f"{name}：应当标“{state}”，实际标“{frame.get('data-state')}”")
            for box in frame.all(*_TEXT_KINDS):
                if box.kind != self._text_kind(sid):
                    self._say("K8", f"{name}：文字应放在 <{self._text_kind(sid)}> 里，实际 <{box.kind}>")
            marks = frame.all("p.untranslated")
            if state != "没译成":
                if marks:
                    self._say("K8", f"{name}：办到“{state}”，不该标“{UNTRANSLATED}”")
                continue
            if len(marks) != 1:
                self._say("K8", f"{name}：应当标“{UNTRANSLATED}”正好一次，实际 {len(marks)} 次")
            for mark in marks:
                if mark.text != UNTRANSLATED:
                    self._say("K8", f"{name}：标记应写“{UNTRANSLATED}”，实际“{mark.text}”")
                beside = mark.parent.elements
                at = beside.index(mark) + 1
                if at >= len(beside) or beside[at].kind not in _TEXT_KINDS:
                    self._say("K8", f"{name}：“{UNTRANSLATED}”应当紧挨在文字前面")

    # --- K9、K10 文字 ---

    def _k9_texts(self) -> None:
        for sid, seg, frame in self._framed(self.everything):
            boxes = frame.all(*_TEXT_KINDS)
            want_boxes = 0 if seg["role"] == "图" and self.states[sid]["state"] == "无文字" else 1
            if len(boxes) != want_boxes:
                self._say("K9", f"{self._name(sid)}：就位文字应当正好 {want_boxes} 份，实际 {len(boxes)} 份")
            want = self._place_tokens(sid, self.place_text[sid])
            for box in boxes:
                got = self._read_tokens(box)
                if got != want and self._without_ai(got) == self._without_ai(want):
                    self._say_ai_marks(sid, want, got)
                elif got != want:
                    self._say_tokens("K9", sid, self._basis(sid), want, got, self._old_draft(sid, got))

    def _basis(self, sid: str) -> str:
        """就位文字应当放什么。"""
        if sid in self.version_no:
            return f"就位文字应当用第 {self.version_no[sid]} 版译文"
        return "就位文字应当放原文" if self.states[sid]["state"] in _SHOWS_SOURCE else "这里应当没有文字"

    def _without_ai(self, tokens: list[_Token]) -> list[_Token]:
        """不看 AI 注的记号，只看字、原注和缺口。"""
        out: list[_Token] = []
        for token in tokens:
            if token[0] == "字":
                _add_text(out, token[1])
            elif token[0] != "AI注":
                out.append(token)
        return out

    def _say_ai_marks(self, sid: str, want: list[_Token], got: list[_Token]) -> None:
        """字都对，只是 AI 注的记号漏了、多了、挂错了地方或者指错了。"""
        def places(tokens: list[_Token]) -> list[str]:
            out, before = [], 0
            for token in tokens:
                if token[0] == "AI注":
                    out.append(f"第 {before} 个字后面{self._token_words(token)}")
                else:
                    before += len(_shown(token))
            return out

        self._say("K9", f"{self._name(sid)}：AI 注的记号不对，应当是{'、'.join(places(want)) or '没有'}，实际{'、'.join(places(got)) or '没有'}")

    def _old_draft(self, sid: str, got: list[_Token]) -> str:
        """放错的字若正好是这一段别的哪一版译文，说出是第几版。"""
        plain = self._without_ai(got)
        for record in self.store.list_artifact_versions(sid, artifact_kind="translation"):
            text = record.content.get("translation")
            if record.version_no != self.version_no.get(sid) and isinstance(text, str) \
                    and self._tokens(text, linked=True) == plain:
                return f"；实际放的是第 {record.version_no} 版译文"
        return ""

    def _k10_sources(self) -> None:
        for sid, seg, frame in self._framed(self.everything):
            name = self._name(sid)
            folds = [n for n in frame.walk() if n.tag == "details"]
            want_folds = 0 if self.states[sid]["state"] in _NO_FOLD else 1
            if len(folds) != want_folds:
                self._say("K10", f"{name}：展开的原文应当正好 {want_folds} 份，实际 {len(folds)} 份")
            for fold in folds:
                if "open" in fold.attrs:
                    self._say("K10", f"{name}：原文应当默认收起，实际一打开就展开着")
                boxes = fold.all(*_SRC_KINDS)
                if len(boxes) != 1:
                    self._say("K10", f"{name}：展开处应当正好一份原文，实际 {len(boxes)} 份")
                want = self._tokens(seg["text"], linked=False)
                for box in boxes:
                    got = self._read_tokens(box)
                    if got != want:
                        self._say_tokens("K10", sid, "展开的应当是原文", want, got, "")

    def _say_tokens(self, code: str, sid: str, basis: str, want: list[_Token], got: list[_Token], tail: str) -> None:
        """两串记号对不上：样子一样只是内容不同的逐个报，长短不同的报第一处。"""
        same_shape = [t[0] for t in want] == [t[0] for t in got]
        before, gaps = 0, 0
        for i in range(max(len(want), len(got))):
            a = want[i] if i < len(want) else None
            b = got[i] if i < len(got) else None
            gaps += a is not None and a[0] == "缺"
            if a != b:
                self._say(code, f"{self._name(sid)}：{basis}，{self._token_diff(a, b, before, gaps)}{tail}")
                if not same_shape:
                    return
            before += len(_shown(a)) if a is not None else 0

    def _token_diff(self, want: _Token | None, got: _Token | None, before: int, gap_no: int) -> str:
        if want is not None and got is not None and want[0] == got[0]:
            if want[0] == "字":
                a, b = want[1], got[1]
                at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                return (f"第 {before + at + 1} 个字起不同：预期 {_short(a[at:at + 20])}，"
                        f"实际 {_short(b[at:at + 20])}")
            if want[0] == "缺" and want[1] != got[1]:
                actual = f"第 {got[1]} 页" if got[1] is not None else "不是原页图的地方"
                return f"第 {gap_no} 处缺口应在第 {want[1]} 页，实际指{actual}"
            if want[0] == "注" and want[2] != got[2]:
                actual = self._name(got[2]) if got[2] else "落空，网页里没有那条注"
                return f"注号“{want[1]}”应通到{self._name(want[2])}，实际通到{actual}"
        return f"第 {before + 1} 个字处：预期{self._token_words(want)}，实际{self._token_words(got)}"

    def _token_words(self, token: _Token | None) -> str:
        if token is None:
            return "到此为止"
        if token[0] == "注":
            return f"通到 {token[2]} 的注号“{token[1]}”"
        if token[0] == "AI注":
            return f"通到 AI 注 {token[2]} 的记号“{token[1]}”"
        if token[0] == "死注":
            return f"点不动的注号“{token[1]}”"
        if token[0] == "缺":
            return f"第 {token[1]} 页的缺口 {_short(token[2])}"
        return f"文字 {_short(token[1])}" if token[0] == "字" else f"{token[0]} {_short(token[1])}"

    # --- 清单：一行一行比 ---

    def _goes(self, node: _Node) -> str:
        """一个链接去哪里：第几页，哪一段，或者照写的地址。"""
        href = node.get("href")
        if href in self.page_of_path:
            return f"第 {self.page_of_path[href]} 页"
        return f"段 {self._target_seg(node)}" if href.startswith("#") else (href or "空")

    def _link_row(self, link: _Node) -> str:
        return f"{link.text}→{self._goes(link)}"

    def _page_row(self, page: Any, words: str) -> str:
        return f"{words.format(page)}→第 {page} 页"

    def _list_row(self, item: _Node) -> str:
        """清单里的一行：全部的字、标的段号、每个链接的字和去处。"""
        links = "".join(f"｜{link.kind} {self._link_row(link)}" for link in item.elements)
        return f"{item.text}〔{item.get('data-seg')}〕{links}"

    def _want_row(self, text: str, link: str = "", sid: str = "") -> str:
        return f"{text}〔{sid}〕" + (f"｜{link}" if link else "")

    def _same_rows(self, code: str, what: str, want: list[str], got: list[str]) -> None:
        if want == got:
            return
        lost, extra = Counter(want) - Counter(got), Counter(got) - Counter(want)
        if not lost and not extra:
            self._say(code, f"{what}：次序不对，预期 {want}，实际 {got}")
            return
        said = [f"少了 {_short(x, 120)}" for x in lost.elements()] + [f"多出 {_short(x, 120)}" for x in extra.elements()]
        self._say(code, f"{what}：应有 {len(want)} 项，实有 {len(got)} 项；" + "；".join(said))

    # --- K11 翻原页 ---

    def _k11_page_links(self) -> None:
        for sid, seg, frame in self._framed(self.everything):
            want = [self._page_row(self.page_no[p], "看原书第 {} 页") for p in seg["pages"]]
            self._same_rows("K11", f"{self._name(sid)} 翻原页的按钮", want,
                            [self._link_row(n) for n in frame.all("a.page-link")])

    # --- K13 跳回 ---

    def _k13_back(self) -> None:
        for sid, _seg, frame in self._framed(self.notes):
            name, refs, backs = self._name(sid), self.refs_to[sid], frame.all("p.back")
            if len(backs) != bool(refs):
                self._say("K13", f"{name}：有 {len(refs)} 处引用，“跳回引用处”应有 {int(bool(refs))} 行，实际 {len(backs)} 行")
            words = [self._back_words(source) for source, _ in refs]
            want = [f"{self._name(source)}第 {nth} 处“{w}”" for (source, nth), w in zip(refs, words)]
            for back in backs:
                got = [self._back_row(link, sid) for link in back.all("a.back-link")]
                self._same_rows("K13", f"{name} 的跳回", want, got)
                if back.text != "跳回引用处：" + "、".join(words):
                    self._say("K13", f"{name}：应写“跳回引用处：{'、'.join(words)}”，实际“{back.text}”")

    def _back_words(self, source: str) -> str:
        seg = self.segs[source]
        return self._note_words(seg) if seg["role"] == "原注" else "正文"

    def _back_row(self, link: _Node, note: str) -> str:
        """一个跳回链接落在哪一段的第几处引用；落空、落错都照实写。"""
        ref = self._target(link)
        frame = ref.up(*_SEG_KINDS) if ref is not None else None
        if ref is None or frame is None or ref.kind != "a.ref":
            return f"落空（{link.get('href')}）“{link.text}”"
        source = self._name(frame.get("data-seg"))
        goes = self._target_seg(ref)
        if goes != note:
            return f"{source}里指着{self._name(goes)}的注号“{link.text}”"
        same = [n for n in frame.all("a.ref") if self._target_seg(n) == note]
        return f"{source}第 {same.index(ref) + 1} 处“{link.text}”"

    # --- K14 每页打得开 ---

    def _empty_kind(self, page_id: str) -> str:
        """没有正文的页写什么；有正文的交回空。"""
        kind = self.snapshot["page_progress"][page_id]["page_content_kind"]
        return {"空白": "是空白页", "只有略过内容": "只有略过的内容", _NOT_ASKED: "没有委托办", "读者删去": "的内容由读者删去了"}.get(kind, "")

    def _k14_pages_open(self) -> None:
        opened = set()
        for kind in ("main.book", "section.aside", "section.notes", "section.empty-pages"):
            area = self._area(kind)
            opened |= {self.page_of_path.get(n.get("href")) for n in area.all("a.page-link")} if area else set()
        for page in self.page_no.values():
            if page not in opened:
                self._say("K14", f"原书第 {page} 页没有地方打得开")
        want = []
        for page_id, page in self.page_no.items():
            words = self._empty_kind(page_id)
            if words:
                button = f"看原书第 {page} 页"
                want.append(self._want_row(f"原书第 {page} 页{words}。{button}", f"a.page-link {button}→第 {page} 页"))
        area = self._area("section.empty-pages")
        self._same_rows("K14", "没有正文的页", want, [self._list_row(n) for n in area.all("li")] if area else [])
        index = [n for n in self.nodes if n.kind == "ol.page-index"]
        self._same_rows("K14", "原页查看层的页序",
                        [self._want_row(f"第 {n} 页", f"a 第 {n} 页→第 {n} 页") for n in self.page_no.values()],
                        [self._list_row(n) for box in index for n in box.elements])

    # --- K15 开头和目录 ---

    def _toc_segs(self) -> list[dict[str, Any]]:
        """进目录的标题段；文字删空了的不进。段首兼着题名的正文段也进。"""
        inside = {n["segment_id"] for n in self._outline()}
        return [s for s in self.mains if (s["role"] == "标题" or s["segment_id"] in inside) and self.states[s["segment_id"]]["state"] != "无文字"]

    def _outline(self) -> list[dict[str, Any]]:
        if not hasattr(self, "_outlined"):
            self._outlined = e_state.outline(self.store, self.snapshot)
        return self._outlined

    def _toc_words(self, sid: str) -> str:
        """目录里写什么：整段是题名的写就位的字；段首兼题名的只写那一截，中文还没定的写原文。"""
        node = next((n for n in self._outline() if n["segment_id"] == sid), None)
        if node is not None and not node["whole"]:
            return node["text"] or node["source_text"]
        return "".join(_shown(t) for t in self._tokens(self.place_text[sid], linked=True) if t[0] in ("字", "缺"))

    def _first_guide(self) -> _Node | None:
        return next((n for n in self.nodes if n.kind == "div.guide-text"), None)

    def _bylines(self) -> list[tuple[str, str]]:
        """书名底下该有的几行：识书认出来的原书名，定名那张表里的作者。读者改过作者的，不带识书认的原文。"""
        seen, table = self._kept("scout").get("book", {}), self._kept("name_table").get("book")
        original, author = seen.get("title", "").strip(), table["author"] if table else {"text": "", "by": ""}
        name, printed = author["text"].strip(), seen.get("author", "").strip()
        beside = f"（{printed}）" if printed and author["by"] != "读者" and _plain_letters(printed) != _plain_letters(name) else ""
        return [("p.origin", f"原书名：{original}")] * bool(original) + [("p.author", f"作者：{name}{beside}")] * bool(name)

    def _toc_joined(self, on_page: list[str | None]) -> tuple[frozenset[str], dict[str, str]]:
        """目录上没有自己一条的题名，凭据够的是哪几个：（没列的那几遍书名, {章名那一段: 它前面的章号}）。凭据不够的不在里面，照少了算。"""
        listed, rows = [s["segment_id"] for s in self._toc_segs()], {n["segment_id"]: n for n in self._outline()}
        at = {s["segment_id"]: i for i, s in enumerate(self.mains)}
        lead = next((i for i, sid in enumerate(listed) if sid in on_page), len(listed))
        names = listed[:lead] if lead < len(listed) and self._are_book_names(listed, lead, rows, at) else []
        joined: dict[str, str] = {}
        for before, sid in zip(listed, listed[1:]):
            if sid in on_page or sid in names or before not in on_page or not (rows.get(sid, {}).get("whole") and rows.get(before, {}).get("whole")):
                continue
            if at[sid] == at[before] + 1 and rows[sid]["kind"] != "起章" and _COUNT_RE.fullmatch(_flat(self._toc_words(before))) \
                    and not _NTH_RE.fullmatch(_flat(self._toc_words(sid))):
                joined[sid] = before
        doubted = self._doubtful_joins(listed, joined, rows, at)
        return frozenset(names), {sid: number for sid, number in joined.items() if sid not in doubted}

    def _are_book_names(self, listed: list[str], lead: int, rows: dict[str, Any], at: dict[str, int]) -> bool:
        """最前头这几条是不是同一个书名印了几遍：字都对得上中文名或原书名，前面没有正文，一遍一遍之间、到第一章以前只有同一页上的字。

        紧接着的得是起章的；自己起章的、只罩着一部分题名的，是同名的一章、一卷，不算。
        """
        seen = self._kept("scout").get("book", {}).get("title", "")
        if any(s["role"] != "图" for s in self.mains[:at[listed[0]]]) or rows.get(listed[lead], {}).get("kind") != "起章":
            return False
        for i, sid in enumerate(listed[:lead]):
            pairs = ((self._toc_words(sid), self.title), (self.segs[sid]["text"], seen))
            if not rows.get(sid, {}).get("whole") or not any(_plain_letters(a) and _plain_letters(b).startswith(_plain_letters(a)) for a, b in pairs):
                return False
            last = self.page_no[self.segs[sid]["pages"][-1]]
            if any(self.page_no[p] > last for s in self.mains[at[sid] + 1:at[listed[i + 1]]] for p in s["pages"]):
                return False
            under = [sid in self._above(x, rows) for x in listed[i + 1:]]
            if not all(under) and (any(under) or rows[sid]["kind"] == "起章"):
                return False
        return True

    @staticmethod
    def _above(sid: str, rows: dict[str, Any]) -> list[str]:
        """这一条上面一级一级都是谁，近的在前。"""
        out: list[str] = []
        while (sid := rows[sid]["parent"] if sid in rows else "") and sid not in out:
            out.append(sid)
        return out

    def _doubtful_joins(self, listed: list[str], joined: dict[str, str], rows: dict[str, Any], at: dict[str, int]) -> set[str]:
        """并了的几条里，照印着的样子站不住的。不管排目录的一方怎样想的，只问这几样，答不上来就算并错：

        - 自成一篇的不是章名。
        - 卷、部、幕的名字底下没有自己的正文，接着就是下一个题名。
        - 章名后面、下一处并的章号以前，不该还有平着的别的题名。
        - 几处章名不会一字不差。
        - 光写一个数的，从一挨着数。
        - 写着第几章的有好几处，不会只有一处有名字：那一个多半是小标题。
        """
        out, seen = set(), {}
        counts = {sid: self._count_of(self._toc_words(sid), rows[sid]["source_text"]) if sid in rows else None for sid in listed}
        numbers, position = set(joined.values()), {sid: i for i, sid in enumerate(listed)}
        steps: dict[int, int] = {}

        def level_of(x: str) -> int:
            return sum(y in position for y in self._above(x, rows))
        chapters = Counter(level_of(x) for x in listed if counts[x] is not None and _CHAPTER_RE.fullmatch(_flat(self._toc_words(x))))
        named = Counter(level_of(x) for x in numbers)
        for sid, number in sorted(joined.items(), key=lambda x: position[x[1]]):
            words, level = self._toc_words(sid), level_of(number)
            after = listed[position[sid] + 1:]
            if _SEPARATE_RE.search(_flat(words)) or _SEPARATE_ABROAD_RE.search(_flat(rows[sid]["source_text"])):
                out.add(sid)
            if named[level] == 1 and chapters[level] > 1 and _CHAPTER_RE.fullmatch(_flat(self._toc_words(number))):
                out.add(sid)
            large = _VOLUME_RE.search(_flat(self._toc_words(number))) is not None or any(
                counts[x] is not None and rows[x]["parent"] == number for x in after if x in rows)
            if large:
                if not after or at[after[0]] != at[sid] + 1 or not (_COUNT_RE.fullmatch(_flat(self._toc_words(after[0]))) or rows.get(after[0], {}).get("kind") == "起章"):
                    out.add(sid)
            else:
                stop = next((i for i, x in enumerate(after) if _COUNT_RE.fullmatch(_flat(self._toc_words(x))) or rows.get(x, {}).get("kind") == "起章"), len(after))
                beside = [x for x in after[:stop] if x in rows and rows[x]["parent"] in (rows[sid]["parent"], number)]
                more = any(x in numbers and rows[x]["parent"] == rows[number]["parent"] for x in after)
                if beside and (more or rows[sid]["parent"] == number):
                    out.add(sid)
            kind = (_DIGIT_RE.sub("", _flat(self._toc_words(number))), _DIGIT_RE.sub("", _flat(rows[number]["source_text"])), level)
            seen.setdefault((*kind, _plain_letters(words)), []).append(sid)
            if not re.sub(r"[\W_]", "", kind[0] + kind[1]) and counts[number] is not None:
                if counts[number] not in (1, steps.get(level, 0) + 1):
                    out.add(sid)
                steps[level] = counts[number]
        return out | {sid for same in seen.values() if len(same) > 1 for sid in same}

    @staticmethod
    def _count_of(*texts: str) -> int | None:
        """整条只是一个号的，写的是第几；几种字说的不是同一个数，或者还带着别的字的，交回空。"""
        found = {_COUNTS.get(m[1]) if (m := _ONLY_COUNT_RE.fullmatch(_flat(text))) else None for text in texts}
        return found.pop() if len(found) == 1 else None

    def _toc_levels(self, names: frozenset[str] = frozenset(), joined: dict[str, str] | None = None) -> dict[str, int]:
        """每一项该在第几层：数一数它上面还有几级也进了目录的题名。上一级要在它前面、还没收尾，才算套在里面。归在章名下面的，归到章号那一条。"""
        inside = {s["segment_id"] for s in self._toc_segs()} - names - {*(joined or {})}
        up = {n["segment_id"]: n["parent"] for n in self._outline()} | (joined or {})
        levels: dict[str, int] = {}
        nearest: dict[int, str] = {}  # 第几层眼下是哪一项
        for node in self._outline():
            sid, above, hops = node["segment_id"], node["parent"], 0
            if sid not in inside:
                continue
            while above and above not in nearest.values() and hops <= len(up):
                above, hops = up.get(above, ""), hops + 1
            level = levels[above] + 1 if above in nearest.values() else 1
            nearest = {k: v for k, v in nearest.items() if k < level} | {level: sid}
            levels[sid] = level
        return levels

    def _k15_front(self) -> None:
        for kind, want in (("title", self.title), ("h1", self.title),
                           ("p.notice", (NOTICE_WITH_NOTES if self.ai else NOTICE) + (NOTICE_SAMPLE if self.asked and not pricing.is_real(
                               self.store.get_book_meta()["selected_connector_name"]) else ""))):
            got = [n.text for n in self.nodes if n.kind == kind]
            if got != [want]:
                self._say("K15", f"<{kind}> 应当正好一个，写“{want}”；实际 {got}")
        want_lines, got_lines = self._bylines(), [(n.kind, n.text) for n in self.nodes if n.kind in ("p.origin", "p.author")]
        if got_lines != want_lines:
            self._say("K15", f"书名底下的原书名、作者应为 {want_lines}，实际 {got_lines}")
        nav = self._area("nav.toc")
        rows = [(seg["segment_id"], self._toc_words(seg["segment_id"])) for seg in self._toc_segs()]
        names, joined = self._toc_joined([self._target_seg(n) for n in nav.all("a.toc-link")] if nav else [])
        levels = self._toc_levels(names, joined)
        tail = {number: f"　{self._toc_words(sid)}" for sid, number in joined.items()}
        rows = [(sid, text + tail.get(sid, "")) for sid, text in rows if sid not in names and sid not in joined]
        for sid in [sid for sid, _ in rows if sid not in levels]:
            self._say("K15", f"目录的事实里少了题名 {self._name(sid)}")
        want_rows = [f"第 {levels.get(sid, 1)} 层 {text}→段 {sid}" for sid, text in rows]
        got_rows = []
        for item in nav.all("li") if nav else []:
            depth, node = 0, item.parent
            while node is not None and node is not nav:
                depth, node = depth + (node.tag == "ol"), node.parent
            link = item.child("a.toc-link")
            loose = "".join(k for k in item.kids if isinstance(k, str)).strip()
            got_rows.append(f"第 {depth} 层 {link.text}→段 {self._target_seg(link)}{loose}" if link is not None else f"第 {depth} 层没有链接的一项 {item.text}")
        self._same_rows("K15", "目录", want_rows, got_rows)
        ways = [(n.text, n.get("href")) for box in self.nodes if box.kind == "p.ways" for n in box.elements]
        extras = [("导读（AI 写的）", "#guide")] * bool(self.guide and self.guide["paragraphs"])
        extras += [(f"AI 注（{len(self.ai)} 条）", "#ai-notes")] * bool(self.ai)
        if ways != [("直接读正文", "#text"), *extras, ("关于这个中文版", "#about")]:
            self._say("K15", f"卷首的几处捷径不对：{ways}")

    # --- K16 关于这个中文版 ---

    def _k16_about(self) -> None:
        want = self._titled_items(self._about_items())
        area = self._area("section.about")
        cells = area.all("dt", "dd") if area else []
        self._same_rows("K16", "“关于这个中文版”的各项",
                        [x for item, head, _ in want for x in (f"dt {head}", f"dd {item}")],
                        [f"dt {n.text}" if n.tag == "dt" else f"dd {n.get('data-item')}" for n in cells])
        for item, head, rows in want:
            for cell in cells:
                if cell.tag == "dd" and cell.get("data-item") == item:
                    self._same_rows("K16", f"“关于这个中文版”的“{head}”", rows, self._about_rows(cell))

    def _titled_items(self, items: list[tuple[str, str, list[str]]]) -> list[tuple[str, str, list[str]]]:
        """另添书名和作者、版次，逐页的来处单列一项，声明改了说法，次序照“是什么、缺什么、附什么”。"""
        rows = {item: (head, lines) for item, head, lines in items}
        first, *origins = rows["原件"][1]
        rows["原件"] = ("原件", [first])
        if origins:
            rows["来处"] = ("每一页从哪里来", origins)
        rows["没做的"] = ("AI 翻译声明", [f"{NOTICE_WITH_NOTES if self.ai else NOTICE}。办的时候{rows['没做的'][1][0]}"])
        seen, table = self._kept("scout").get("book", {}), self._kept("name_table").get("book")
        by = table["book_title"]["by"] if table and table["book_title"]["text"] else ""
        named = {"读者": "读者定的", "定名": "定名时拟的"}.get(by, "开书时写的，没有另外定名")
        original = seen.get("title", "").strip()
        printed = f"，印在原书第 {self.page_no[seen['title_page']]} 页" if seen.get("title_page") in self.page_no else ""
        author = table["author"]["text"].strip() if table else ""
        rows["书名和作者"] = ("书名和作者", [f"中文书名《{self.title}》，{named}；" + (f"原书名 {original}{printed}" if original else "原书名没有认出来")
                                 + "；" + (f"作者 {author}" if author else "作者没有认出来")])
        scope = f"先读的一版，只有正文，选了的{'、'.join(self.not_yet)}还没有办齐" if self.not_yet else "完整的一版"
        rows["版次"] = ("版次", [f"{scope}。第几版写在文件夹或者文件的名字里"])
        if told := self._later_names(table):
            rows["定名"] = ("读者定的名字", ["。".join(told)])
        return [(item, *rows[item]) for item in _ABOUT_TITLED if item in rows]

    def _later_names(self, table: dict[str, Any] | None) -> list[str]:
        """签了办到成书以后读者又定的名字、开译时打架的译名怎样了结：照委托和译名表前后两版自己比。"""
        chosen = self._kept("commission").get("book", {}).get("choices", {})

        def fixed(content: dict[str, Any] | None) -> tuple[list[str], dict[tuple[str, str], str], dict[str, str]]:
            if content is None:
                return [], {}, {}
            heads = [words for words, item in ((f"中文书名《{content['book_title']['text']}》", content["book_title"]),
                                               (f"作者 {content['author']['text']}", content["author"])) if item["by"] == "读者"]
            return (heads, {(n["source"], n["scope"]): n["translation"] for n in content["names"] if n["by"] == "读者"},
                    {t["segment_id"]: _MARKER_RE.sub("", t["text"]) for t in content["titles"] if t["by"] == "读者"})

        said = []
        if "签字时的译名表" in chosen:
            then = chosen["签字时的译名表"]
            old_heads, old_names, old_titles = fixed(self.store.get_artifact_by_version_id(then).content if then else None)
            heads, names, titles = fixed(table)
            rows = [x for x in heads if x not in old_heads]
            for (source, scope), text in names.items():
                was, general = old_names.get((source, "")), names.get((source, ""))
                follows = scope == e_state.HEADING and text in (was, general) or scope and text == general != was  # 跟着不分范围的那条走的，不另算
                if old_names.get((source, scope)) != text and not follows:
                    rows.append(source + (f"（{scope}）" if scope else "") + f" → {text}")
            if count := len([k for k in titles if old_titles.get(k) != titles[k]]):
                rows.append(f"题名 {count} 条")
            said += [f"签了办到成书以后，读者又定过：{'；'.join(rows)}。译名表照这些写"] if rows else []
        ended = []
        for x in chosen.get("定名冲突", []):
            here, general = f"“{x['here']}”", f"“{x['general']}”"
            ended.append(f"“{x['source']}”（{x['scope']}）读者先定的是{here}，后来又定了{general}，以后定的为准，都照{general}" if x["general_wins"]
                         else f"“{x['source']}”有两种译法：“{x['scope']}”照读者定的{here}，别处照{general}")
        return said + ([f"开译时，{'；'.join(ended)}"] if ended else [])

    def _about_rows(self, cell: _Node) -> list[str]:
        rows = []
        for kid in cell.kids:
            if isinstance(kid, str):
                rows.append(kid)
            elif kid.kind == "ul":
                rows += [self._list_row(n) for n in kid.elements]
            else:
                rows.append(f"<{kid.kind}> {kid.text}")
        return rows

    def _where_from(self, pages: str) -> list[str]:
        """原件一项：交来的不是 PDF 的，要写明是哪个文件、页是不是程序排的、说得出来处的每一页。"""
        kept = self._kept("source_map").get("book")
        if kept is None:
            return [pages]
        files = [o.filename for o in self.store.list_originals() if o.original_id.startswith("given_")]
        first = next(f["name"] for f in kept["files"] if f["original_id"] == "given_1")
        several = "" if len(files) == 1 else f" 等 {len(files)} 个文件"
        laid = "，它没有固定的页，页面是程序排的" if kept["generated"] else ""
        return [f"{pages}。原件是 {first}{several}{laid}",
                *(self._want_row(f"第 {n} 页：{o['from']}") for n, o in enumerate(kept["origins"], start=1) if o["from"] != f"程序排的第 {n} 页")]

    def _about_items(self) -> list[tuple[str, str, list[str]]]:
        """八项各自应当写什么：（data-item，dt，逐行）。"""
        snap, progress = self.snapshot, self.snapshot["page_progress"]

        def pages(ids: Iterable[str], tail: Callable[[str], str] = lambda _p: "") -> list[str]:
            out = []
            for page_id in ids:
                words, n = f"原书第 {self.page_no[page_id]} 页", self.page_no[page_id]
                out.append(self._want_row(words + tail(page_id), f"a.page-link {words}→第 {n} 页"))
            return out

        def segments(state: str) -> list[str]:
            out = []
            for seg in snap["segments"]:
                sid = seg["segment_id"]
                if self.states[sid]["state"] == state:
                    words = self._place(seg)
                    out.append(self._want_row(words, f"a.seg-link {words}→段 {sid}", sid))
            return out

        order = list(self.page_no)
        borders = {f"{p}_{q}": (self.page_no[p], self.page_no[q]) for p, q in zip(order, order[1:])}
        unasked = sum(progress[p]["page_content_kind"] == _NOT_ASKED for p in order)
        unchecked = pages(p for p in order if progress[p]["proofread_state"] not in (*_PROOFREAD_DONE, _NOT_ASKED))
        unchecked += [self._want_row("原书第 {} 页和第 {} 页之间的接缝".format(*borders[b]))
                      for b in snap["unchecked_boundaries"]]
        left = [g for g in snap["gaps"] if g["gap_id"] not in snap.get("closed_gaps", [])]  # 读者改字时销掉的不算
        gaps = Counter(g["page_id"] for g in left)
        unclear = pages((p for p in order if gaps[p]), lambda p: f"，{gaps[p]} 处")
        kinds = Counter(progress[p]["page_content_kind"] for p in order)
        none = ["没有"]
        return [
            ("原件", "原件", self._where_from(f"共 {len(order)} 页" + (f"，其中 {unasked} 页没有委托办" if unasked else ""))),
            ("没抄出来", "没抄出来的页", pages(p for p in order if p in snap["pending_pages"]) or none),
            ("没对校", "没对校的页和接缝", unchecked or none),
            ("没译成", "没译成的段", segments("没译成") or none),
            ("没校完", "没校完的段", segments("没校完") or none),
            ("看不清", "看不清的地方", [f"<p> 共 {len(left)} 处", *unclear] if unclear else none),
            ("空白和略过", "空白页和略过的内容",
             [f"空白页 {kinds['空白']} 页；只有略过内容的页 {kinds['只有略过内容']} 页；"
              f"略过的内容 {len(snap['skipped_blocks'])} 处"]),
            *([("读者改定", "读者改定的地方", [self._fixed_words()])] if self._by_reader() else []),
            *self._work_items(),
        ]

    def _work_items(self) -> list[tuple[str, str, list[str]]]:
        """做了哪些、没做哪些：没做通读那几道的书只有一句；别的按委托和库里的成果一项一项写。"""
        if self.asked is None:
            return [("没做的", "没做的事", [NOT_DONE_TEXT])]
        pages = sorted({self.page_no[p] for seg in self.asides for p in seg["pages"]})
        left = f"原书第 {'、'.join(map(str, pages))} 页里有定了不译的部分，放的是原文，收在书末；别的都译"
        if self.scope == "正文":
            notes_words, guide = (NOT_YET_TEXT if k in self.not_yet else "没有。报价时选了不要" for k in ("AI 注", "导读"))
            return self._new_work_items(pages, left, notes_words, guide)
        guide = "没有。报价时选了不要"
        if self.guide is not None:
            guide = f"没有。{self.guide['why_not']}"
            if self.guide["paragraphs"]:
                guide = "有，放在卷首，是 AI 写的，可以跳过" + ("；读者改定过" if self.guide["by"] == "读者" else "")
        return self._new_work_items(pages, left, self._ai_words(), guide)

    def _new_work_items(self, pages: list[int], left: str, notes_words: str, guide: str) -> list[tuple[str, str, list[str]]]:
        return [
            ("没有着落", "原文里没有着落的地方", self._open_rows() or ["没有"]),
            ("译了哪些", "译了哪些部分", [left if pages else "没有定了不译的部分"]),
            ("校对和通读", "校对和通读", ["译文逐段校对过，译完以后又从头到尾通读过一遍；没有办成的列在“没校完的段”里"]),
            ("AI 注", "AI 注", [notes_words]), ("导读", "导读", [guide]),
            ("没做的", "没做的事", ["没有联网查证，没有请人核对"]),
        ]

    def _reader_settled(self) -> tuple[set[str], list[list[str]]]:
        """读者已经动过原文、并过拆过的段，和他并成的跨页段在哪几页：照封存的底本和改书的记录自己比。"""
        edits = list(self._kept("revision").values())
        if not edits:
            return set(), []
        sealed = self.store.get_artifact_by_version_id(self._kept("translation_basis")["book"]["snapshot_version_id"])
        before = sealed.content["segment_versions"]
        touched = {key.partition(":")[2] for edit in edits for key in edit["fixed"] if key.startswith("原文:")}
        gone = set(before) - set(self.segs)
        changed = {sid for sid in touched & set(before) & set(self.segs) if self.segs[sid]["version_id"] != before[sid]}
        return gone | changed, [seg["pages"] for sid, seg in self.segs.items() if sid not in before and len(seg["pages"]) > 1]

    def _open_rows(self) -> list[str]:
        """原文里没有着落的地方，照底本里各样记录自己归：没接上的缝、复看仍拿不准的、没能落笔的、没再复看的、注号没配上的。

        该列哪几处、为什么没有着落，都在这里另归一遍；只有把程序的号换成大白话这一步（_plainly）和报价单用同一个。
        """
        snap = self.snapshot
        settled, joined = self._reader_settled()
        found: list[tuple[list[str], str | None, str, str]] = []
        seen: dict[str, int] = {}

        def put(doubt_id: str, pages: list[str], sid: str | None, what: str, why: str) -> None:
            if sid in settled or (sid is None and pages in joined):
                return
            row = (pages, sid if sid in self.segs else None, _plainly(what, self.segs), _plainly(why, self.segs))
            if doubt_id in seen:  # 同一条疑问记了两回，以后一回为准
                found[seen[doubt_id]] = row
            else:
                seen[doubt_id] = len(found)
                found.append(row)

        # 接续一道缝只列一条，照两头印着的字说，原来几条疑问怎样写都不另列
        seams, ended = snap["seams"], snap["seam_outcomes"]

        def put_seam(seam_id: str, why: str) -> None:
            seam, said = seams[seam_id], []
            for side, words, inline, outside in (("prev", seam["prev_tail"], "末", "末尾"), ("next", seam["next_head"], "首", "开头")):
                page, role = seam[f"{side}_page_id"], seam[f"{side}_role"]
                at = inline if role == "正文" else f"的{role}{outside}"
                said.append(f"第 {self.page_no[page]} 页{at}“{textwrap.shorten(words, 60, placeholder='……')}”")
            put(seam_id, [seam["prev_page_id"], seam["next_page_id"]], None, f"{said[0]}和{said[1]}看来是接着的，没有接上", why)

        for seam_id, status in ended.items():
            if status == "仍拿不准":
                put_seam(seam_id, "对着原图看过，接不接仍拿不准")
            elif status == "没收到结论":
                put_seam(seam_id, "复看没有办成")
            else:
                put_seam(seam_id, "看过原图，说该接，却没能接上")
        for record in [*snap["unsure"], *snap["failed_conclusions"]]:
            for doubt in record["doubts"]:
                if doubt["source"] == "gap" or seam_of(doubt) in seams:
                    continue
                sid, quote = doubt["segment_id"], doubt["quote"]
                if record["status"] == "仍拿不准":
                    why = "对着原图复看以后仍拿不准"
                elif record["status"] == "没收到结论":
                    why = "复看没有办成"
                elif record["status"] == "没落上" and quote and sid in self.segs and quote not in self.segs[sid]["text"]:
                    why = "说有错的那几个字，底本里并没有，多半是看错了，所以没有改"
                else:
                    why = f"复看有了结论，却没能改上：{record['reason']}"
                put(doubt["doubt_id"], doubt["pages"], sid, doubt["issue"], why)
        for doubt in snap["unreviewed_doubts"]:
            seam_id = seam_of(doubt)
            if doubt["source_kind"] == "gap":
                continue
            if seam_id not in seams:
                put(doubt["doubt_id"], doubt.get("pages") or [doubt["page_id"]], doubt.get("segment_id"), doubt["issue"],
                    "补查以后才发现，没有再复看")
            elif not seams[seam_id]["applied"] and seam_id not in ended:
                put_seam(seam_id, "最后才发现，没有再复看")
        told = [(sid, what) for _, sid, what, _ in found]
        for sid, seg in self.segs.items():
            for number in NOTE_MARKER_RE.findall(seg["text"]):
                if number not in self.segs and not any(
                        at == sid and re.search(rf"注号 {re.escape(number)}(?=[：\s])", what) for at, what in told):
                    row = (seg["pages"], sid, f"注号 {number} 没有配上原注", "原书这一页没有找到它的注")
                    if row not in found:
                        found.append(row)
        order = {p: i for i, p in enumerate(self.page_no)}
        found.sort(key=lambda row: min((order[p] for p in row[0] if p in order), default=0))
        rows = []
        for pages, sid, what, why in found:
            links = [f"原书第 {self.page_no[p]} 页" for p in pages if p in self.page_no]
            text = f"{'、'.join(links)}：{self._reader_words(what)}（{self._reader_words(why)}）" + ("看这一段" if sid else "")
            goes = [f"a.page-link {w}→{w[2:]}" for w in links] + ([f"a.seg-link 看这一段→段 {sid}"] if sid else [])
            rows.append(self._want_row(text, "｜".join(goes)))
        return rows

    def _reader_words(self, words: str) -> str:
        """记录里的程序号不给读者看：注号写印的那个，段号写在第几页。"""
        out, end = [], 0
        for found in re.finditer(f"{_MARKER_RE.pattern}|(U\\d{{4,}})", words):
            note, gap, sid = found.groups()
            out.append(words[end:found.start()])
            end = found.end()
            if gap is not None:
                out.append(UNNUMBERED_GAP_TEXT)
            elif note is not None:
                printed = self.segs[note]["note_no"] if note in self.segs else note
                out.append(f"注号 {printed}" if printed else "注号")
            else:
                out.append(f"原书第 {self.page_no[self.segs[sid]['pages'][0]]} 页的一段" if sid in self.segs else "另一段")
        return "".join(out) + words[end:]

    def _ai_words(self) -> str:
        if not self.asked["AI 注"]:
            return "没有。报价时选了不要"
        # 71 是统筹那一步，一件办的、分窗办的都在这一轮；预先算过发不出去的另有记录
        planned = self.store.conn.execute("SELECT COUNT(*) FROM work_orders WHERE round_no = 71 AND status != 'voided'").fetchone()[0]
        blocked = next((r["kind"] for r in self._kept("annex_blocked").get("book", {"rows": []})["rows"] if r["step"] == "统筹"), None)
        plan, drafts = self._kept("note_plan").get("book"), self._kept("note_draft")
        lost = len(plan["topics"]) - len(drafts) if plan else 0
        tail = f"；另有 {lost} 处打算注的没有写成" if lost else ""
        if self.ai:
            changed = sum(note["by"] == "读者" for note in self.ai)
            return (f"{len(self.ai)} 条，都标明是 AI 注，书末列在一起"
                    + (f"；其中 {changed} 条由读者改定" if changed else "") + tail)
        if blocked is not None:
            why = "决定哪些地方要注的那一步没有办：" + ("剩下的授权不够占住这一件" if blocked == "余额" else "材料太长，选定的型号一次装不下")
        elif not planned:
            why = "通读以后没有提出要注的地方"
        elif plan is None:
            why = "决定哪些地方要注的那一步没有办成"
        elif not plan["topics"]:
            why = "通读提出的地方，统看以后认为都不用注"
        elif self._kept("ai_note"):
            why = "写好的后来都撤去了"
        elif any(draft["text"] for draft in drafts.values()):
            why = "写好的复审以后一条也没有留下"
        else:
            why = "打算注的地方，一条也没有写出来"
        return f"没有。{why}{tail}"

    # --- K17 网外地址 ---

    def _k17_no_outside(self) -> None:
        for node in self.nodes:
            for name, value in node.pairs:
                value = value or ""
                if name in ("href", "src"):
                    if value.startswith("#") and value[1:] in self.by_id:
                        continue
                    if value in self.want_files:
                        continue
                    why = "本页没有这个去处" if value.startswith("#") else "不是这一版里的文件"
                    self._say("K17", f"<{node.kind}> 的 {name} 写着“{value}”，{why}（{self._near(node)}）")
                elif "//" in value or re.match(r"(?i)\s*(https?|javascript|data|file|mailto):", value):
                    self._say("K17", f"<{node.kind}> 的 {name} 里有网外地址“{value}”（{self._near(node)}）")
        for tag, banned, lower in (("style", _STYLE_BANNED, True), ("script", _SCRIPT_BANNED, False)):
            for node in (n for n in self.nodes if n.tag == tag):
                source = node.text.lower() if lower else node.text  # 样式不分大小写
                for word in banned:
                    at = source.find(word)
                    if at >= 0:
                        line = node.line + node.text.count("\n", 0, at)
                        around = node.text[max(0, at - 30):at + 80]
                        self._say("K17", f"<{tag}> 源码第 {line} 行有不许出现的“{word}”：{_short(around, 110)}")

    # --- K18 内部记号 ---

    def _k18_no_inner_marks(self) -> None:
        for node in self.nodes:
            if node.tag in ("style", "script"):
                continue
            shown = [("文字", k) for k in node.kids if isinstance(k, str)]
            shown += [(name, value or "") for name, value in node.pairs if name not in ("data-seg", "data-note")]
            for what, text in shown:
                for word in dict.fromkeys(self.inner_re.findall(text)):
                    if word not in self._own_words(node):
                        self._say("K18", f"<{node.kind}> 的{what}里露出内部记号“{word}”：{_short(text)}（{self._near(node)}）")

    def _own_words(self, node: _Node) -> str:
        """这个地方照理就有的字：原文、译文、书名、印刷注号里自己带的同样字串不算露记号。"""
        frame = node.up(*_SEG_KINDS)
        if node.kind in ("title", "h1"):
            return self.title  # 书名是读者填的，不切记号，照字显示
        if node.up("section.ai-notes", "section.guide", "section.about"):
            guide = [*self.guide["paragraphs"], self.guide["why_not"]] if self.guide else []
            title = [self.title] if node.up("section.about") else []  # “书名和作者”那一项照字写着书名
            return "\n".join([*title, *(note["text"] for note in self.ai), *guide, *(s["note_no"] for s in self.notes)])
        if node.up("nav.toc"):
            own = [self.place_text[s["segment_id"]] for s in self._toc_segs()]
        elif frame is not None and frame.get("data-seg") in self.segs:
            sid = frame.get("data-seg")
            own = [self.place_text[sid], self.segs[sid]["text"]]
        else:
            own = []
        plain = [t[1] for text in own for t in self._tokens(text, linked=False) if t[0] == "字"]
        return "\n".join(plain + [s["note_no"] for s in self.notes])

    # --- K19 AI 注、K20 导读 ---

    def _k19_ai_notes(self) -> None:
        """书末一条一条核：哪一条、注头、正文、跳回哪一段的记号。正文里的记号由 K9 核。"""
        area = self._area("section.ai-notes")
        got = [node for node in area.elements if node.kind == "section.ai-note"] if area else []
        want_ids = [note["note_id"] for note in self.ai]
        got_ids = [node.get("data-note") for node in got]
        for note_id in want_ids:
            if note_id not in got_ids:
                self._say("K19", f"书末少了 AI 注 {note_id}")
        for note_id, count in Counter(got_ids).items():
            if note_id not in want_ids:
                self._say("K19", f"书末多出 AI 注 {note_id}，库里没有在用的这一条")
            elif count > 1:
                self._say("K19", f"书末 AI 注 {note_id} 出现 {count} 次")
        if sorted(want_ids) == sorted(got_ids) and want_ids != got_ids:
            self._say("K19", f"书末 AI 注的次序不对：应当是 {want_ids}，实际 {got_ids}")
        for n, note in enumerate(self.ai, start=1):
            head = f"AI 注 {n}" + ("，读者改定" if note["by"] == "读者" else "")
            for node in (x for x in got if x.get("data-note") == note["note_id"]):
                loose = note["note_id"] in self.loose
                self._k6_kids(node, ["h3.note-head", "div.note-text", *["p.loose"] * loose, "p.back"])
                for kind, want in (*[("p.loose", LOOSE_TEXT)] * loose, ("h3.note-head", head), ("div.note-text", note["text"]),
                                   ("p.back", f"跳回引用处：{self._back_words(note['segment_id'])}")):
                    box = node.child(kind)
                    if box is None or box.text != want:
                        self._say("K19", f"AI 注 {note['note_id']} 的 <{kind}> 应写{_short(want)}，"
                                         f"实际{_short(box.text) if box is not None else '没有'}")
                links = node.all("a.back-link")
                goes = [self._target(link) for link in links]
                if len(goes) != 1 or goes[0] is None or goes[0].kind != "a.ref ai" or self._target(goes[0]) is not node:
                    self._say("K19", f"AI 注 {note['note_id']} 跳不回正文里自己的记号")
        marks = Counter(token[2] for frames in self.frames.values() for frame in frames for box in frame.all(*_TEXT_KINDS)
                        for token in self._read_tokens(box) if token[0] == "AI注")
        for note in self.ai:
            if marks[note["note_id"]] != 1:
                self._say("K19", f"AI 注 {note['note_id']} 在正文里的记号应当正好 1 个，实际 {marks[note['note_id']]} 个")

    def _k20_guide(self) -> None:
        area = self._area("section.guide")
        want = self.guide["paragraphs"] if self.guide else []
        got = [node.text for node in area.all("div.guide-text")] if area else []
        for n, words in enumerate(want, start=1):
            if words not in got:
                self._say("K20", f"卷首少了导读第 {n} 段：{_short(words)}")
        for words in got:
            if words not in want:
                self._say("K20", f"卷首多出一段导读：{_short(words)}")
        if sorted(got) == sorted(want) and got != want:
            self._say("K20", "导读各段的次序不对")
        if want and area is not None:
            head = "导读（AI 写的" + ("，读者改定" if self.guide["by"] == "读者" else "") + "，可以跳过）"
            heads = [node.text for node in area.all("summary.guide-head")]
            if heads != [head]:
                self._say("K20", f"导读开头应写“{head}”，实际 {heads}")

    # --- K21 读者改定 ---

    def _by_reader(self) -> dict[str, list[str]]:
        """哪几段现在用的译文、原文是读者写下的：从改书的记录倒着查这一版的来历。

        这一版是读者那一下直接写的，算；只是跟着换了记号的，看它前一版；拆并出来的，看它从谁来；不是改书写下的，都是模型的。
        """
        edits = sorted(self._kept("revision").values(), key=lambda edit: edit["number"])
        wrote: dict[tuple[str, str, int], tuple[dict[str, Any], int | None]] = {}
        for edit in edits:
            for x in edit["changes"] if not edit["back_to"] else ():
                wrote.setdefault((x["kind"], x["id"], x["after"]), (edit, x["before"]))

        def using(kind: str, sid: str, number: int) -> int | None:
            """第 number 个动作动手以前，这一段用的是哪一版；没有动过的查它头一回动的时候的前版。"""
            rows = [(edit["number"], x) for edit in edits for x in edit["changes"] if (x["kind"], x["id"]) == (kind, sid)]
            earlier = [x["after"] for n, x in rows if n < number]
            return earlier[-1] if earlier else next((x["before"] for n, x in rows if n >= number), None)

        def his(what: str, kind: str, sid: str, version: int | None) -> bool:
            if (kind, sid, version) not in wrote:
                return False
            edit, before = wrote[kind, sid, version]
            if f"{what}:{sid}" in edit["fixed"] or his(what, kind, sid, before):
                return True
            return any(sid in ids and (f"{what}:{old}" in edit["fixed"] or his(what, kind, old, using(kind, old, edit["number"])))
                       for old, ids in edit["moved"] if old != sid)

        found = {sid: [what for what, kind, version in (
                     ("译文", "translation", self.states[sid].get("translation_version_id")), ("原文", "segment", seg["version_id"]))
                     if his(what, kind, sid, version)] for sid, seg in self.segs.items()}
        return {sid: what for sid, what in found.items() if what}

    def _fixed_words(self) -> str:
        counts = Counter(what for kinds in self._by_reader().values() for what in kinds)
        return "，".join(f"{what} {counts[what]} 段" for what in ("译文", "原文") if counts[what])

    def _k22_scope(self) -> None:
        """先读的正文：卷首写明缺哪几样；附项真的还没有办齐，才许这样声明。"""
        shown = [n.text for n in self.nodes if n.kind == "p.scope"]
        want = [f"这一份先给你读正文。选了的{'、'.join(self.not_yet)}还没有办齐，不在这一份里；"
                "办齐以后另出完整的一版，这一份照旧留着。"] if self.not_yet else []
        if shown != want:
            self._say("K22", f"卷首说明范围的那一句应为 {want}，实际 {shown}")
        if self.scope == "正文" and not self._annex_open():
            self._say("K22", "选了的附项都已经有了交代，这一版却只声明先读的正文；要出就出完整的")

    def _annex_open(self) -> bool:
        """附项还有没有没办的：照派工单和收下的成果自己数，不听制作的一方说。读者点过头要重办的那几件，先前没办成的不算交代。"""
        found = self.store.conn.execute("SELECT order_id, process_name, status, target_units_json, step_materials_json FROM work_orders "
                                        "WHERE round_no BETWEEN 71 AND 74 AND status != 'voided' ORDER BY rowid").fetchall()
        if any(r["status"] not in ("completed", "failed") for r in found):
            return True
        again = {(order, unit) for one in decisions.listed(self.store, decisions.REDO_ANNEX) for order, unit in one.detail["units"]}
        rows = [{**dict(r), "units": left} for r in found if (left := [u["unit_id"] for u in json.loads(r["target_units_json"]) if (r["order_id"], u["unit_id"]) not in again])]
        sent = Counter(r["process_name"] for r in rows)
        plan, drafts, verdicts = self._kept("note_plan").get("book"), self._kept("note_draft"), self._kept("note_verdict")
        held = {(r["step"], r["id"]) for r in self._kept("annex_blocked").get("book", {"rows": []})["rows"]}  # 预先算过发不出去的，也是交代
        if self.asked["导读"] and (not sent["guide"] and ("导读", "book") not in held or "book" not in self._kept("guide_text")):
            return True
        if not self.asked["AI 注"]:
            return False
        if plan is None:  # 没有交来的统筹：没派过、或者派过没成。派过没成又没有别的要办，才算有交代
            if ("统筹", "book") in held or sent["note_plan"]:
                return False
            last = next((r for r in reversed(rows) if r["process_name"] == "note_window"), None)  # 分窗的：没办成的，或者最后一窗收下了却没定完的，才算到头
            return last is None or (last["status"] != "failed" and not json.loads(last["step_materials_json"])["step1"]["last_window"])
        written = {uid for step, uid in held if step == "写注"} | {u for r in rows if r["process_name"] == "note_write" for u in r["units"]}
        judged = {uid for step, uid in held if step == "复审"} | {u for r in rows if r["process_name"] == "note_audit" for u in r["units"]}
        kept = {k for k, v in verdicts.items() if v["verdict"] == "留" and k != "guide"}
        return (len(written) < len(plan["topics"]) or any(c["text"] and k not in judged for k, c in drafts.items())
                or bool(kept - set(self._kept("ai_note"))))

    def _k21_by_reader(self) -> None:
        """读者改定的，在看原文、翻原页的那一层标一句；没改过的一个字也不标。"""
        due = self._by_reader()
        words = {("译文",): "译文是读者改定的", ("原文",): "原文是读者改定的", ("译文", "原文"): "译文和原文都是读者改定的"}
        for sid, _seg, frame in self._framed(self.everything):
            want = [words[tuple(due[sid])]] if sid in due else []
            marks = frame.all("p.by-reader")
            if [mark.text for mark in marks] != want:
                self._say("K21", f"{self._name(sid)}：应标{want or '不标'}，实际{[mark.text for mark in marks] or '没有标'}")
            for mark in marks:
                beside = mark.parent.elements
                after = beside[beside.index(mark) + 1:][:1]
                if [node.kind for node in after] != ["p.page-links"]:
                    self._say("K21", f"{self._name(sid)}：“{mark.text}”应当紧挨在翻原页的按钮前面")
