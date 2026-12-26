"""TXT、DOCX、EPUB 变成干净、自足的 XHTML，交给排版.exe 印成页。

三条规矩：
- 只搬原书有的字和图，不猜段义、不补标题、不改写；页是印出来才有的。
- 会悄悄丢内容的，能照实呈现就呈现，呈现不了就整本拒绝并点名是什么。
- 书里的脚本、事件属性、外部资源一概不带；宏从不执行。
受理范围和实体展开的办法借自本软件上一代的源码。
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import unicodedata
import zlib
from codecs import getincrementaldecoder
from html.entities import html5
from itertools import islice
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


class CannotTake(Exception):
    """这份原件办不了；话是说给读者听的原因。"""


class Item(NamedTuple):
    page: str  # 相对作业夹的 xhtml
    origin: str  # 这一份在原件里是什么；空串＝整本就这一份，页号即来处


MAX_ENTRIES = 10_000
MAX_UNPACKED = 700 * 1024 * 1024  # 整包展开后的上限，防压缩炸弹
MAX_PART = 60 * 1024 * 1024  # 单个部件

XHTML = "http://www.w3.org/1999/xhtml"
SVG = "http://www.w3.org/2000/svg"
MATHML = "http://www.w3.org/1998/Math/MathML"
XLINK = "http://www.w3.org/1999/xlink"
EPUB_NS = "http://www.idpf.org/2007/ops"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def escape(text: str) -> str:
    """转成 XML 里的字。XML 装不下的控制符换成替换号，看得见，不悄悄丢。"""
    text = re.sub("[^\t\n\r -\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "\ufffd", text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("\r", "&#13;")


# 排出来的纸面。EPUB 自带样式的书只加“别出纸”那几条（GUARD），TXT、DOCX 再加字体字号（BOOK）。
GUARD = """
html,body{background:#fff;overflow:visible!important;height:auto!important;width:auto!important}
body,body *{min-width:0!important;max-width:100%!important;box-sizing:border-box}
:where(html){font-family:"Times New Roman",Cambria,serif}
img,svg{max-width:100%!important;max-height:7in;break-inside:avoid}
pre{white-space:pre-wrap!important}
body,td,th,pre{overflow-wrap:anywhere}
table{max-width:100%}
"""
BOOK = GUARD + """
body{margin:0;color:#000;font:11pt/1.45 "Times New Roman",Cambria,"SimSun",serif}
p{margin:0;white-space:pre-wrap;tab-size:4;orphans:2;widows:2;min-height:1.45em}
h1,h2,h3,h4,h5,h6{margin:.9em 0 .5em;line-height:1.25;white-space:pre-wrap;break-after:avoid}
h1{font-size:18pt}h2{font-size:15pt}h3{font-size:13pt}h4,h5,h6{font-size:11pt}
table{border-collapse:collapse;width:100%;margin:.6em 0;table-layout:fixed}
td{border:1px solid #000;padding:2px 5px;vertical-align:top}
img{vertical-align:bottom}
.num{display:inline-block;min-width:2.2em}
.box{border:1px solid #000;padding:4px 8px;margin:.6em 1.5em}
.notes{margin:.5em 0 .8em;border-top:1px solid #000;padding-top:2px;font-size:9pt;line-height:1.3;width:100%}
.notes p{min-height:0;text-indent:0}
.brk{break-before:page}
"""


def page_of(body: str, css: str = BOOK, lang: str = "") -> str:
    attr = f' lang="{escape(lang)}" xml:lang="{escape(lang)}"' if lang else ""
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="{XHTML}"{attr}><head><meta charset="utf-8"/><title></title>'
            f"<style>{css}</style></head><body>{body}</body></html>")


def _write(root: Path, name: str, data: str | bytes) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


# ---------- TXT ----------

# 现代汉语最常用的字和标点。别的单字节编码（俄文、西欧）硬按 GB18030 读出来的乱码，落进这里的很少。
_COMMON = set(
    "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经"
    "十三之进着等部度家电力里如水化高自二理起小物现实量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相"
    "全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变条只没结解问意建月公无系军很情者最立代想已通并提直题党程展五"
    "果料象员革位入常文总次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指几九区强放决西被干做必战先"
    "回则任取据处队南给色光门即保治北造百规热领七海口东导器压志世金增争济阶油思术极交受联什认六共权收证改清己美再采转更单风切打白教"
    "速花带安场身车例真务具万每目至达走积示议声报斗完类八离华名确才科张信马节话米整空元况今集温传土许步群广石记需段研界拉林律叫且究"
    "观越织装影算低持音众书布复容儿须际商非验连断深难近矿千周委素技备半办青省列习响约支般史感劳便团往酸历市克何除消构府称太准精值号"
    "率族维划选标写存候毛亲快效斯院查江型眼王按格养易置派层片始却专状育厂京识适属圆包火住调满县局照参红细引听该铁价严龙飞"
    "，。、；：？！“”‘’（）《》…—　·【】"
)


UTF8, GB18030 = "utf-8", "gb18030"  # 读者选定的编码只有这两个值，随书存的也是它们
ENCODING_NAMES = {UTF8: "UTF-8", GB18030: "GB18030（中文旧编码，含 GBK、GB2312）", "utf-16": "UTF-16", "utf-32": "UTF-32"}
_UNSURE = "认不准这个 TXT 是什么编码，硬读会变成乱码。请用记事本打开，“另存为”时编码选 UTF-8 再交来。"
_SIGNED = ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"),
           (b"\xef\xbb\xbf", UTF8))  # 四字节的记号要先认，它的头两字节和 UTF-16 的一样

MAX_PIECES = 6  # 摆给读者看几处
MAX_COUNTED = 1000  # 差异最多数到这么多处，再多只说“以上”
_BESIDE = 24  # 每处前后各带多少字
_PIECE = 48  # 每处最多解多少字节
_LOOKED = 20_000  # 判断像不像字时最多看多少处，看完还说不准就问


class Piece(NamedTuple):
    """两种读法读得不同的一处。前后文是两种读法都一样的字；readings 的次序和 options 一样。"""

    before: str
    readings: tuple[str, str]
    after: str


class TextLook(NamedTuple):
    """这份 TXT 该怎么读。needs_choice 为真时 encoding 是空串：程序不替读者选，也不先勾一个。"""

    needs_choice: bool
    encoding: str
    options: tuple[str, ...]  # 读得通、可以选的编码；界面名在 ENCODING_NAMES
    pieces: tuple[Piece, ...]
    total: int  # 一共几处不同
    more: bool  # 真：不止 total 处


class NeedsEncoding(CannotTake):
    """两种编码都读得通、读出来又不一样，要读者选。look 是给页面对照用的资料。"""

    def __init__(self, look: TextLook) -> None:
        super().__init__("这个 TXT 按 UTF-8 和按 GB18030 都读得通，读出来的字却不一样，程序不替你猜。请对照着选一种；"
                         "也可以用记事本打开，确认字都对，“另存为”时编码选“带有 BOM 的 UTF-8”再交来。")
        self.look = look


# GB18030 里连着的一串非 ASCII 字。它的第二个字节可以是 ASCII，所以要整字地认；占有量词不回头，几十 MB 也不堆栈。
_GB_RUN = re.compile(rb"(?:[\x81-\xfe][0-9][\x81-\xfe][0-9]|[\x81-\xfe][\x40-\x7e\x80-\xfe])++")
_LATIN = "A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u1e00-\u1eff"
_ACCENTED = re.compile("[\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u017f\u1e00-\u1eff]")
_HEAD, _TAIL = re.compile(f"[{_LATIN}]*$"), re.compile(f"[{_LATIN}]*")
# 希腊、西里尔（只算现代字母）、亚美尼亚、希伯来、阿拉伯、印度到泰老、格鲁吉亚、谚文：同一种字母连着三个以上算一个词
_OTHER_WORD = re.compile("|".join(f"[{r}]{{3,}}" for r in (
    "\u0386-\u03ce", "\u0400-\u045f", "\u0531-\u0587", "\u05d0-\u05ea", "\u0620-\u0652", "\u0900-\u0dff", "\u0e01-\u0eff", "\u10a0-\u10ff", "\uac00-\ud7a3")))
# 弯引号、破折号、省略号，日文假名和标点，全角标点：按 GB18030 读，头一个字必是“鈥銆銇銈銉锛锝”这类不成话的字
_MARKS = re.compile("[\u2010-\u203a\u3001-\u30ff\uff01-\uff5e]")


def _even(word: str) -> bool:
    """大小写像一个词：全小写、只有头一个大写，或者全大写。没有大小写的文字也算。"""
    return word[1:] == word[1:].lower() or word == word.upper()


def _surely_utf8(text: str, other: str) -> bool:
    """两种都读得通时，UTF-8 这一种像不像字、GB18030 那一种像不像乱码。有一条说得准才放过；说不准交回假。"""
    chars = set(text)
    if any(unicodedata.category(c) in ("Cn", "Co") or "\x80" <= c <= "\x9f" for c in chars):
        return False
    rare = 0  # GB18030 那种读法里，不在 GB2312 常用字符集里的字有几个
    for c in set(other):
        try:
            c.encode("gb2312")
        except UnicodeEncodeError:
            rare += 1
    # 一、中日文和弯引号
    if rare:
        if any(_MARKS.match(c) for c in chars):
            return True
        han = [c for c in chars if "\u4e00" <= c <= "\u9fff"]
        known = sum(c in _COMMON for c in han)
        if len(han) >= 2 and known == len(han) or len(han) >= 4 and known >= 0.4 * len(han) or len(han) >= 8 and rare >= 3:
            return True
    # 二、俄文、希腊文、阿拉伯文、朝鲜文等：两个以上不同的词
    if rare >= 3:
        words: set[str] = set()
        for match in islice(_OTHER_WORD.finditer(text), _LOOKED):
            word = match[0][:40]
            if len(set(word)) >= 3 and _even(word):
                words.add(word)
                if len(words) == 2:
                    return True
    # 三、带重音的西文：两种以上重音字母，落在两个以上不同的词里，至少一处两边都是字母（按 GB18030 读就是词中间夹着汉字）
    letters: set[str] = set()
    latin: set[str] = set()
    wedged = False
    for match in islice(_ACCENTED.finditer(text), _LOOKED):
        at, end = match.span()
        head, tail = _HEAD.search(text[max(0, at - 30):at])[0], _TAIL.match(text[end:end + 30])[0]  # type: ignore[index]
        word = head + match[0] + tail
        if max(len(head), len(tail)) == 30 or not _even(word) or not re.search("[A-Za-z]", word):  # 看不全的长词不算
            continue
        letters.add(match[0].lower())
        if len(latin) < 2:
            latin.add(word.lower())
        wedged = wedged or head[-1:].isascii() and tail[:1].isascii() and bool(head and tail)
        if wedged and len(letters) >= 2 and len(latin) == 2:
            return True
    return False


def _pieces(raw: bytes) -> tuple[tuple[Piece, ...], int, bool]:
    """两种读法不同的地方：前几处的对照，一共几处，是不是还有更多。同样的一处只摆一次。"""
    pieces: list[Piece] = []
    runs = list(islice(_GB_RUN.finditer(raw), MAX_COUNTED + 1))
    for number, run in enumerate(runs[:MAX_COUNTED]):
        if len(pieces) == MAX_PIECES:
            break
        start, end = run.span()
        back = max(runs[number - 1].end() if number else 0, start - _BESIDE)
        ahead = min(runs[number + 1].start() if number + 1 < len(runs) else len(raw), end + _BESIDE)
        bit = raw[start:min(end, start + _PIECE)]
        cut = "…" if end - start > _PIECE else ""
        before = re.split("[\r\n]", raw[back:start].decode("ascii"))[-1]
        after = re.split("[\r\n]", raw[end:ahead].decode("ascii"))[0]
        piece = Piece(before, tuple(getincrementaldecoder(e)().decode(bit) + cut for e in (UTF8, GB18030)), after)
        if piece not in pieces:
            pieces.append(piece)
    return tuple(pieces), min(len(runs), MAX_COUNTED), len(runs) > MAX_COUNTED


def _read(raw: bytes, encoding: str) -> str | None:
    try:
        return raw.decode("utf-8-sig" if encoding == UTF8 else encoding)
    except UnicodeDecodeError:
        return None


def _look(raw: bytes, chosen: str) -> tuple[TextLook, str]:
    """看清楚该怎么读，连同读出来的字。要读者选的时候字是空串。"""
    if chosen not in ("", UTF8, GB18030):
        raise CannotTake("选的编码不认识，只能选 UTF-8 或 GB18030。")
    signed = next((name for mark, name in _SIGNED if raw.startswith(mark)), "")
    if signed:
        if chosen and chosen != signed:
            raise CannotTake(f"这个 TXT 开头写明了是 {signed.upper()}，不能按 {chosen.upper()} 读。")
        text = _read(raw, signed)
        if text is None:
            raise CannotTake(_UNSURE)
        return TextLook(False, signed, (signed,), (), 0, False), text
    if raw.isascii():
        return TextLook(False, chosen or UTF8, (UTF8, GB18030), (), 0, False), raw.decode("ascii")
    text, other = _read(raw, UTF8), _read(raw, GB18030)
    if text is None and other is not None:  # 只剩 GB18030：确实像中文才认
        high = [c for c in other if ord(c) > 127]
        if sum(c in _COMMON for c in high) < 0.4 * len(high):
            other = None
    if text is None and other is None:
        raise CannotTake(_UNSURE)
    if chosen and (text if chosen == UTF8 else other) is None:
        raise CannotTake(f"这个 TXT 按 {chosen.upper()} 读不通，硬读会变成乱码。请换另一种读法。")
    if text is None or other is None or text == other:
        encoding = chosen or (GB18030 if text is None else UTF8)
        return TextLook(False, encoding, (encoding,), (), 0, False), text if text is not None else other  # type: ignore[return-value]
    pieces, total, more = _pieces(raw)
    encoding = chosen or (UTF8 if _surely_utf8(text, other) else "")
    look = TextLook(not encoding, encoding, (UTF8, GB18030), pieces, total, more)
    return look, {UTF8: text, GB18030: other}.get(encoding, "")


def _plain(raw: bytes, chosen: str) -> tuple[TextLook, str]:
    """同上，再挡掉不是文字的和一个字也没有的。"""
    look, text = _look(raw, chosen)
    # 控制符是 ASCII，两种读法里都在原处，不必等读者选完再说
    if re.search(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]", raw) if look.needs_choice else re.search("[\x00-\x08\x0e-\x1a\x1c-\x1f]", text):
        raise CannotTake("这个文件里有不是文字的内容（也可能是没带记号的 UTF-16）。请以 UTF-8 纯文本另存后再交来。")
    if not look.needs_choice and not text.strip():
        raise CannotTake("这个 TXT 里一个字也没有。")
    return look, text


def look_text(raw: bytes, encoding: str = "") -> TextLook:
    """只看不改：这份 TXT 要不要读者选编码、两种读法差在哪。encoding 是读者已经选定的，空串＝没选。办不了抛 CannotTake。"""
    return _plain(raw, encoding)[0]


def decode_text(raw: bytes, encoding: str = "") -> str:
    """认得准才读：UTF-8、带记号的 UTF-16、确实像中文的 GB18030。两种都读得通又说不准，抛 NeedsEncoding 请读者选；
    别的一律请读者另存，不许静默乱码。encoding 是读者选定的，读不通就拒绝，不改用别的。"""
    look, text = _plain(raw, encoding)
    if look.needs_choice:
        raise NeedsEncoding(look)
    return text


def text_items(raw: bytes, root: Path, encoding: str = "") -> tuple[list[Item], list[str]]:
    text = decode_text(raw, encoding).replace("\r\n", "\n").replace("\r", "\n")
    body = []
    for number, chunk in enumerate(text.split("\f")):
        # 一行一个 p：空行、缩进、制表原样留着；换页符另起一页
        lines = (chunk[:-1] if chunk.endswith("\n") else chunk).split("\n")
        rows = "".join(f"<p>{escape(line)}</p>" for line in lines)
        body.append(f'<div class="{"brk" if number else ""}">{rows}</div>')
    _write(root, "text.xhtml", page_of("".join(body)))
    return [Item("text.xhtml", "")], []


# ---------- 压缩包与 XML ----------


class Package:
    """DOCX、EPUB 都是 zip。开包时就把炸弹和越界路径挡掉。"""

    def __init__(self, raw: bytes, kind: str) -> None:
        self.kind = kind
        if raw.startswith(b"\xd0\xcf\x11\xe0"):
            raise CannotTake(f"这个 {kind} 有密码，或者其实是旧版 Office 文件。请去掉密码、另存为未加密的 {kind} 再交来。")
        try:
            self.zip = ZipFile(io.BytesIO(raw))
        except (BadZipFile, OSError):
            raise CannotTake(f"这个 {kind} 打不开：文件坏了、不全，或者根本不是 {kind}。") from None
        infos = self.zip.infolist()
        if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise CannotTake(f"这个 {kind} 展开以后文件太多或太大，请分册后再交来。")
        for info in infos:
            name = info.filename
            if name.startswith(("/", "\\")) or "\\" in name or ".." in name.split("/") or ":" in name:
                raise CannotTake(f"这个 {kind} 里有越出书本的文件路径，不收。")
            if info.flag_bits & 1:
                raise CannotTake(f"这个 {kind} 有密码，请提供去掉密码的副本。")
        self.names = {i.filename: i for i in infos if not i.is_dir()}

    def read(self, name: str) -> bytes:
        info = self.names.get(name)
        if info is None:
            raise CannotTake(f"这个 {self.kind} 缺了文件“{name}”。")
        if info.file_size > MAX_PART:
            raise CannotTake(f"这个 {self.kind} 里的“{name}”单个就太大，请分册后再交来。")
        try:
            return self.zip.read(info)
        except (BadZipFile, zlib.error, NotImplementedError, OSError, RuntimeError):
            raise CannotTake(f"这个 {self.kind} 里的“{name}”读不出来，文件坏了或者用了不认识的压缩法。") from None

    def xml(self, name: str) -> ET.Element:
        return parse_xml(self.read(name), name)


_XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def parse_xml(raw: bytes, name: str) -> ET.Element:
    try:
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeDecodeError:
        raise CannotTake(f"书里的“{name}”编码不是 UTF-8/UTF-16，读不准。") from None
    # 自定义实体可以把几百字节撑成几个 G，一概不收；XHTML 常见的无内部子集的 DOCTYPE 直接去掉
    if "<!ENTITY" in text or re.search(r"<!DOCTYPE[^>\[]*\[", text):
        raise CannotTake(f"书里的“{name}”自带实体声明，这类写法可以用来撑爆内存，不收。")
    text = re.sub(r"<!DOCTYPE[^>]*>", "", text)
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)

    def named(match: re.Match[str]) -> str:
        value = None if match[1] in _XML_ENTITIES else html5.get(match[1] + ";")
        return match[0] if value is None else "".join(f"&#{ord(c)};" for c in value)

    try:
        return ET.fromstring(re.sub(r"&([A-Za-z][A-Za-z0-9]{1,31});", named, text))
    except ET.ParseError:
        raise CannotTake(f"书里的“{name}”格式坏了（不是合法的 XML），硬读会丢内容。请换一份完好的文件。") from None


def split_tag(tag: str) -> tuple[str, str]:
    return tuple(tag[1:].split("}", 1)) if tag.startswith("{") else ("", tag)  # type: ignore[return-value]


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def attr(node: ET.Element | None, key: str, default: str = "") -> str:
    """按本名取属性，不管它挂在哪个命名空间。"""
    if node is None:
        return default
    return next((v for k, v in node.attrib.items() if local(k) == key), default)


def child(node: ET.Element | None, name: str) -> ET.Element | None:
    return None if node is None else next((c for c in node if local(c.tag) == name), None)


def descendants(node: ET.Element, name: str) -> list[ET.Element]:
    return [n for n in node.iter() if local(n.tag) == name]


def resolve(source: str, link: str) -> str | None:
    """包内链接换成包内文件名；指向包外（网址、协议、越界）交回 None。"""
    url = urlsplit(link.strip())
    if url.scheme or url.netloc or "\\" in url.path:
        return None
    path = unquote(url.path)
    if not path:
        return source
    name = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(posixpath.dirname(source), path))
    return None if name.startswith(("..", "/")) or ":" in name else name


# ---------- DOCX ----------

_SHOWABLE = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp"}
_REFUSE = {
    "oMath": "公式（Word 公式编辑器）", "oMathPara": "公式（Word 公式编辑器）", "chart": "图表",
    "relIds": "SmartArt 图示", "OLEObject": "嵌入对象（表格、公式、幻灯片等）", "control": "控件",
    "altChunk": "嵌进来的另一份文档", "subDoc": "子文档（主控文档）", "ruby": "注音（拼音指南）", "contentPart": "墨迹或扩展内容",
}
_REVISIONS = {"ins", "del", "moveFrom", "moveTo", "cellIns", "cellDel", "cellMerge"}
_ROMAN = ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"),
          (4, "iv"), (1, "i"))
_RU = "абвгдежзиклмнопрстуфхцчшщэюя"
# 这些域本来就没有看得见的结果
_SILENT_FIELDS = {"XE", "TA", "TC", "RD", "SET", "ASK", "BOOKMARK", "PRIVATE", "ADVANCE"}


def number_text(value: int, fmt: str) -> str:
    """Word 的编号样式换成字。认不出的样式不猜。"""
    if fmt in ("decimal", ""):
        return str(value)
    if fmt == "decimalZero":
        return f"{value:02d}"
    if fmt in ("lowerLetter", "upperLetter", "russianLower", "russianUpper") and value > 0:
        table = _RU if fmt.startswith("russian") else "abcdefghijklmnopqrstuvwxyz"
        text = table[(value - 1) % len(table)] * ((value - 1) // len(table) + 1)
        return text.upper() if "Upper" in fmt or "upper" in fmt else text
    if fmt in ("lowerRoman", "upperRoman") and 0 < value < 4000:
        out = ""
        for size, letters in _ROMAN:
            while value >= size:
                out, value = out + letters, value - size
        return out.upper() if fmt == "upperRoman" else out
    if fmt == "chicago" and value > 0:
        return "*†‡§"[(value - 1) % 4] * ((value - 1) // 4 + 1)
    if fmt == "none":
        return ""
    raise CannotTake(f"DOCX 里用了“{fmt}”这种编号样式，程序排不出一模一样的编号。请在 Word 里换成数字或字母编号再交来。")


class _Word:
    def __init__(self, package: Package, root: Path) -> None:
        self.pkg, self.root = package, root
        self.notes_said: set[str] = set()
        self.counters: dict[str, dict[int, int]] = {}
        self.pending: list[str] = []  # 本块里引到的脚注，块排完紧跟着印
        self.endnotes: list[str] = []
        self.boxes: list[str] = []  # 本段里的文本框，段排完接在后面
        self.numbers = {"footnote": 0, "endnote": 0}
        self.fields: list[dict[str, Any]] = []  # 复杂域的栈
        self.images: dict[str, str] = {}
        rels = self.rels("")
        self.main = next((t for k, t, _ in rels.values() if k == "officeDocument" and t), "word/document.xml")
        self.parts = self.rels(self.main)
        self.styles: dict[str, ET.Element] = {}
        self.default_style = ""
        self.base_run: ET.Element | None = None
        self.base_para: ET.Element | None = None
        styles = self.part("styles")
        if styles is not None:
            for node in styles:
                if local(node.tag) == "style":
                    self.styles[attr(node, "styleId")] = node
                    if attr(node, "type") == "paragraph" and attr(node, "default") in ("1", "true", "on"):
                        self.default_style = attr(node, "styleId")
                elif local(node.tag) == "docDefaults":
                    self.base_run = child(child(node, "rPrDefault"), "rPr")
                    self.base_para = child(child(node, "pPrDefault"), "pPr")
        self.levels: dict[str, dict[int, ET.Element]] = {}
        self.overrides: dict[str, dict[int, int]] = {}
        self.abstract: dict[str, str] = {}
        numbering = self.part("numbering")
        if numbering is not None:
            abstract = {attr(n, "abstractNumId"): {int(attr(lv, "ilvl", "0")): lv for lv in n if local(lv.tag) == "lvl"}
                        for n in numbering if local(n.tag) == "abstractNum"}
            for num in (n for n in numbering if local(n.tag) == "num"):
                number, base = attr(num, "numId"), attr(child(num, "abstractNumId"), "val")
                self.levels[number] = dict(abstract.get(base, {}))
                self.abstract[number] = base
                for override in (c for c in num if local(c.tag) == "lvlOverride"):
                    level = int(attr(override, "ilvl", "0"))
                    if child(override, "lvl") is not None:
                        self.levels[number][level] = child(override, "lvl")  # type: ignore[assignment]
                    start = child(override, "startOverride")
                    if start is not None:
                        self.overrides.setdefault(number, {})[level] = int(attr(start, "val", "1"))
        settings = self.part("settings")
        self.note_format = {"footnote": "decimal", "endnote": "lowerRoman"}
        for kind in self.note_format:
            chosen = child(child(settings, kind + "Pr"), "numFmt")
            if chosen is not None:
                self.note_format[kind] = attr(chosen, "val")
        self.note_bodies: dict[str, dict[str, ET.Element]] = {}
        for kind in ("footnote", "endnote"):
            tree = self.part(kind + "s")
            self.note_bodies[kind] = {} if tree is None else {attr(n, "id"): n for n in tree if local(n.tag) == kind and not attr(n, "type")}

    # --- 包里的关系 ---

    def rels(self, part: str) -> dict[str, tuple[str, str, bool]]:
        """关系号 → (种类, 包内文件名或原链接, 是否包外)。"""
        directory, name = posixpath.split(part)
        path = posixpath.join(directory, "_rels", name + ".rels")
        if path not in self.pkg.names:
            return {}
        out = {}
        for rel in self.pkg.xml(path):
            external = attr(rel, "TargetMode") == "External"
            target = attr(rel, "Target")
            out[attr(rel, "Id")] = (attr(rel, "Type").rsplit("/", 1)[-1], target if external else resolve(part, target) or "", external)
        return out

    def part(self, kind: str) -> ET.Element | None:
        for found, target, external in self.parts.values():
            if found == kind and not external and target in self.pkg.names:
                return self.pkg.xml(target)
        return None

    # --- 样式 ---

    def chain(self, style: str) -> list[ET.Element]:
        """样式连同它所本的样式，祖宗在前。"""
        out, seen = [], set()
        while style in self.styles and style not in seen:
            seen.add(style)
            out.append(self.styles[style])
            style = attr(child(self.styles[style], "basedOn"), "val")
        return out[::-1]

    @staticmethod
    def merge(*layers: ET.Element | None) -> dict[str, ET.Element]:
        out: dict[str, ET.Element] = {}
        for layer in layers:
            for node in () if layer is None else layer:
                name = local(node.tag)
                if name in out and name in ("ind", "spacing", "rFonts", "numPr"):
                    joined = ET.Element(node.tag, {**out[name].attrib, **node.attrib})
                    have = {local(c.tag): c for c in out[name]}
                    have.update({local(c.tag): c for c in node})
                    joined.extend(have.values())
                    node = joined
                out[name] = node
        return out

    # --- 图 ---

    def image(self, relation: str, part_rels: dict[str, tuple[str, str, bool]]) -> str:
        kind, target, external = part_rels.get(relation, ("", "", False))
        if external:
            raise CannotTake("DOCX 里有链接到文件外面的图片，文件里并没有它。请在 Word 里把图片嵌进文档再交来。")
        if kind != "image" or target not in self.pkg.names:
            raise CannotTake("DOCX 里有一张图片找不到了（文件缺了内容），请换一份完好的文件。")
        suffix = posixpath.splitext(target)[1].lower()
        if suffix not in _SHOWABLE:
            raise CannotTake(f"DOCX 里有 {suffix[1:].upper() or '不明'} 格式的图片，程序显示不了。请在 Word 里换成 PNG 或 JPEG 再交来。")
        if target not in self.images:
            self.images[target] = f"media/{len(self.images) + 1}{suffix}"
            _write(self.root, self.images[target], self.pkg.read(target))
        return self.images[target]

    def graphic(self, node: ET.Element, rels: dict) -> str:
        """drawing / pict / object：图片和文本框排出来，别的图形点名拒绝。"""
        for found in node.iter():
            name = local(found.tag)
            if name in _REFUSE:
                raise CannotTake(f"DOCX 里有{_REFUSE[name]}，程序没法照原样排出来。请在 Word 里把它换成图片，或另存为 PDF 再交来。")
        out, shown = [], False
        extent = next(iter(descendants(node, "extent")), None)
        width = ""
        if extent is not None and attr(extent, "cx").isdigit():
            width = f' style="width:{int(attr(extent, "cx")) / 12700:.1f}pt"'
        boxes = descendants(node, "txbxContent")
        boxed = {id(n) for box in boxes for n in box.iter()}
        for found in node.iter():
            name = local(found.tag)
            if id(found) in boxed:
                continue  # 文本框里的图随文本框排
            if name == "blip" or name == "imagedata":
                relation = attr(found, "embed") or (attr(found, "id") if name == "imagedata" else "") or attr(found, "link")
                out.append(f'<img src="{self.image(relation, rels)}"{width} alt=""/>')
                shown = True
            elif name == "srcRect" and found.attrib:
                self.notes_said.add("有图片在 Word 里是裁过的，这里按整张图排出来。")
        for box in boxes:
            self.boxes.append(f'<div class="box">{self.blocks(box, rels, nested=True)}</div>')
            self.notes_said.add("文本框里的字排在它所在段落处的方框里。")
            shown = True
        if not shown:
            raise CannotTake("DOCX 里有自选图形（线条、箭头、形状组合），程序排不出来。请在 Word 里把它另存成图片插回去，或整本另存为 PDF。")
        if child(node, "anchor") is not None:
            self.notes_said.add("浮动的图片排在它锚定的段落里，位置和 Word 里可能不同。")
        return "".join(out)

    # --- 行内 ---

    def run(self, node: ET.Element, para_run: list[ET.Element | None], rels: dict) -> str:
        own = child(node, "rPr")
        style = attr(child(own, "rStyle"), "val")
        look = self.merge(*para_run, *(child(s, "rPr") for s in self.chain(style)), own)

        def on(key: str) -> bool:
            return key in look and attr(look[key], "val", "1") not in ("0", "false", "off", "none")

        out: list[str] = []
        for item in node:
            name = local(item.tag)
            if name == "rPr":
                continue
            if name == "fldChar":
                out.append(self.field(attr(item, "fldCharType")))
            elif name == "instrText":
                if self.fields:
                    self.fields[-1]["code"] += item.text or ""
            elif self.fields and not self.fields[-1]["shown"]:
                continue  # 域代码那一半本来就不显示
            elif name == "t":
                if self.fields and item.text:
                    self.fields[-1]["result"] = True
                out.append(escape(item.text or ""))
            elif name in ("tab", "ptab"):
                out.append("\t")
            elif name == "br" and attr(item, "type") == "page":
                out.append('<span class="brk" style="display:block"></span>')
            elif name in ("br", "cr"):
                out.append("<br/>")
            elif name == "noBreakHyphen":
                out.append("\u2011")
            elif name == "softHyphen":
                out.append("\u00ad")
            elif name == "sym":
                font, code = attr(item, "font"), attr(item, "char")
                if not re.fullmatch("[0-9A-Fa-f]{4}", code):
                    raise CannotTake("DOCX 里有一个认不出的符号字符。")
                out.append(f'<span style="font-family:\'{escape(font)}\'">&#x{code};</span>')
            elif name in ("footnoteReference", "endnoteReference"):
                out.append(self.note(name[:-9], attr(item, "id"), attr(item, "customMarkFollows") in ("1", "true"), rels))
            elif name in ("drawing", "pict", "object"):
                out.append(self.graphic(item, rels))
                if self.fields:
                    self.fields[-1]["result"] = True
            elif name == "AlternateContent":
                pick = child(item, "Choice")
                pick = pick if pick is not None else child(item, "Fallback")
                if pick is not None:
                    out.append(self.run(pick, para_run, rels))
            elif name in ("footnoteRef", "endnoteRef", "separator", "continuationSeparator", "lastRenderedPageBreak", "annotationRef", "delText"):
                if name == "delText":
                    raise CannotTake(_UNACCEPTED)
            elif name == "commentReference":
                self.notes_said.add("Word 批注不排进书里。")
            elif name in ("pgNum", "dayShort", "dayLong", "monthShort", "monthLong", "yearShort", "yearLong"):
                raise CannotTake("DOCX 里有自动页码或日期字段，打开时才算得出，程序排不出。请在 Word 里换成普通文字。")
            else:
                self.unknown(item)
        text = "".join(out)
        if not text:
            return ""
        if on("vanish"):
            self.notes_said.add("Word 里设成“隐藏文字”的内容照打印效果不排。")
            return ""
        css = []
        if "b" in look:
            css.append("font-weight:" + ("bold" if on("b") else "normal"))
        if "i" in look:
            css.append("font-style:" + ("italic" if on("i") else "normal"))
        lines = [w for w, key in (("underline", "u"), ("line-through", "strike"), ("line-through", "dstrike")) if on(key)]
        if lines:
            css.append("text-decoration:" + " ".join(dict.fromkeys(lines)))
        if on("smallCaps"):
            css.append("font-variant:small-caps")
        if on("caps"):
            css.append("text-transform:uppercase")
        size = attr(look.get("sz"), "val")
        if size.isdigit():
            css.append(f"font-size:{int(size) / 2:g}pt")
        fonts = look.get("rFonts")
        face = attr(fonts, "ascii") or attr(fonts, "hAnsi")
        if face:
            css.append(f"font-family:'{face}','{attr(fonts, 'eastAsia')}','Times New Roman',serif")
        colour = attr(look.get("color"), "val")
        if re.fullmatch("[0-9A-Fa-f]{6}", colour) and colour.upper() != "FFFFFF":
            css.append("color:#" + colour)
        place = attr(look.get("vertAlign"), "val")
        if place in ("superscript", "subscript"):
            tag = "sup" if place == "superscript" else "sub"
            text = f"<{tag}>{text}</{tag}>"
        if on("rtl"):
            text = f'<bdo dir="rtl">{text}</bdo>'
        return f'<span style="{escape(";".join(css))}">{text}</span>' if css else text

    def field(self, kind: str) -> str:
        if kind == "begin":
            self.fields.append({"code": "", "shown": False, "result": False})
        elif self.fields and kind == "separate":
            self.fields[-1]["shown"] = True
        elif self.fields and kind == "end":
            done = self.fields.pop()
            words = done["code"].split()
            if not done["result"] and words and words[0].upper() not in _SILENT_FIELDS:
                raise CannotTake(f"DOCX 里有一个还没算出结果的域（{words[0].upper()[:20]}）。请在 Word 里全选后按 F9 更新，再保存。")
            if self.fields and done["result"]:
                self.fields[-1]["result"] = True
        return ""

    def note(self, kind: str, number: str, custom: bool, rels: dict) -> str:
        body = self.note_bodies[kind].get(number)
        if body is None:
            raise CannotTake("DOCX 里有脚注或尾注的号，却找不到注文（文件缺了内容）。")
        if custom:
            mark, label = "", "※"  # 自定义记号紧跟在正文里，注文开头另有同一记号
        else:
            self.numbers[kind] += 1
            label = number_text(self.numbers[kind], self.note_format[kind])
            mark = f"<sup>{label}</sup>"
        part = next((t for k, t, _ in self.parts.values() if k == kind + "s"), "")
        note_rels = self.rels(part) if part else {}
        held, self.fields = self.fields, []
        inner = self.blocks(body, note_rels, nested=True, lead="" if custom else f"<sup>{label}</sup> ")
        self.fields = held
        (self.pending if kind == "footnote" else self.endnotes).append(f"<div>{inner}</div>")
        return mark

    def unknown(self, node: ET.Element) -> None:
        """不认识的结构：里头有字或图就不能当没看见。"""
        for found in node.iter():
            name = local(found.tag)
            if name in _REFUSE:
                raise CannotTake(f"DOCX 里有{_REFUSE[name]}，程序没法照原样排出来。请在 Word 里把它换成图片，或另存为 PDF 再交来。")
            if name in _REVISIONS:
                raise CannotTake(_UNACCEPTED)
            if name in ("t", "delText", "blip", "imagedata", "sym"):
                raise CannotTake(f"DOCX 里有程序不认识的结构（{local(node.tag)}），里面有内容，硬排会丢。请另存为 PDF 再交来。")

    def inline(self, node: ET.Element, para_run: list, rels: dict) -> str:
        out = []
        for item in node:
            name = local(item.tag)
            if name == "r":
                out.append(self.run(item, para_run, rels))
            elif name in ("hyperlink", "smartTag", "customXml", "dir", "bdo", "sdtContent"):
                out.append(self.inline(item, para_run, rels))
            elif name == "sdt":
                content = child(item, "sdtContent")
                out.append("" if content is None else self.inline(content, para_run, rels))
            elif name == "fldSimple":
                words = attr(item, "instr").split()
                inner = self.inline(item, para_run, rels)
                if not inner and words and words[0].upper() not in _SILENT_FIELDS:
                    raise CannotTake(f"DOCX 里有一个还没算出结果的域（{words[0].upper()[:20]}）。请在 Word 里全选后按 F9 更新，再保存。")
                out.append(inner)
            elif name in _REVISIONS:
                raise CannotTake(_UNACCEPTED)
            elif name == "AlternateContent":
                pick = child(item, "Choice")
                pick = pick if pick is not None else child(item, "Fallback")
                if pick is not None:
                    out.append(self.inline(pick, para_run, rels))
            elif name not in ("pPr", "proofErr", "bookmarkStart", "bookmarkEnd", "commentRangeStart", "commentRangeEnd", "permStart",
                              "permEnd", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd"):
                self.unknown(item)
        return "".join(out)

    # --- 段、表 ---

    def paragraph(self, node: ET.Element, rels: dict, lead: str = "") -> str:
        own = child(node, "pPr")
        style = attr(child(own, "pStyle"), "val") or self.default_style
        chain = self.chain(style)
        mark = child(own, "rPr")
        if child(mark, "del") is not None or child(mark, "ins") is not None:
            raise CannotTake(_UNACCEPTED)
        numbered = self.merge(*(child(s, "pPr") for s in chain), own).get("numPr")
        number, level = attr(child(numbered, "numId"), "val"), int(attr(child(numbered, "ilvl"), "val", "0") or 0)
        definition = self.levels.get(number, {}).get(level) if number not in ("", "0") else None
        look = self.merge(self.base_para, child(definition, "pPr") if definition is not None else None,
                          *(child(s, "pPr") for s in chain), own)
        para_run = [self.base_run, *(child(s, "rPr") for s in chain)]
        held, self.boxes = self.boxes, []
        body = self.inline(node, para_run, rels)
        boxes, self.boxes = "".join(self.boxes), held
        label = self.label(number, level) if definition is not None else ""

        css = []
        align = attr(look.get("jc"), "val")
        align = {"center": "center", "right": "right", "end": "right", "both": "justify", "distribute": "justify"}.get(align)
        if align:
            css.append("text-align:" + align)
        indent = look.get("ind")

        def twips(*keys: str) -> float | None:
            for key in keys:
                value = attr(indent, key)
                if re.fullmatch(r"-?\d+", value):
                    return int(value) / 20
            return None

        left, right, first, hanging = twips("left", "start"), twips("right", "end"), twips("firstLine"), twips("hanging")
        for prop, value in (("margin-left", left), ("margin-right", right),
                            ("text-indent", -hanging if hanging is not None else first)):
            if value is not None:
                css.append(f"{prop}:{value:g}pt")
        space = look.get("spacing")
        for prop, key in (("margin-top", "before"), ("margin-bottom", "after")):
            if attr(space, key).isdigit():
                css.append(f"{prop}:{min(int(attr(space, key)) / 20, 72):g}pt")
        if "pageBreakBefore" in look and attr(look["pageBreakBefore"], "val", "1") not in ("0", "false"):
            css.append("break-before:page")
        if "bidi" in look:
            css.append("direction:rtl")

        outline = attr(look.get("outlineLvl"), "val")
        heading = int(outline) + 1 if outline.isdigit() and int(outline) < 9 else 0
        for one in chain:
            found = re.match(r"(?i)(?:heading|标题)\s*(\d)", attr(child(one, "name"), "val"))
            if found:
                heading = int(found[1])
        tag = f"h{min(heading, 6)}" if heading else "p"
        if heading:  # 标题自身的字号粗细照它的样式走
            merged = self.merge(*para_run)
            if attr(merged.get("sz"), "val").isdigit():
                css.append(f"font-size:{int(attr(merged['sz'], 'val')) / 2:g}pt")
        if label:
            body = f'<span class="num">{escape(label)} </span>{body}'
        body = lead + body
        styled = f' style="{";".join(css)}"' if css else ""
        out = f"<{tag}{styled}>{body}</{tag}>{boxes}" if body or not boxes else boxes
        section = child(own, "sectPr")
        if section is not None and attr(child(section, "type"), "val") != "continuous":
            out += '<div class="brk"></div>'
        return out

    def label(self, number: str, level: int) -> str:
        levels = self.levels[number]
        counts = self.counters.setdefault(self.abstract.get(number, number), {})

        def start(at: int) -> int:
            return int(attr(child(levels.get(at), "start"), "val", "1") or 1)

        restart = self.overrides.get(number, {})
        if level in restart:
            counts[level] = restart.pop(level) - 1
        counts[level] = counts.get(level, start(level) - 1) + 1
        for deeper in [k for k in counts if k > level]:
            del counts[deeper]
        definition = levels[level]
        fmt = attr(child(definition, "numFmt"), "val")
        text = attr(child(definition, "lvlText"), "val")
        if fmt == "bullet":
            # 项目符号常是 Symbol/Wingdings 的私用区字，换成看得见的圆点
            return text if text and not "\ue000" <= text[0] <= "\uf8ff" else "•"

        def value(match: re.Match[str]) -> str:
            at = int(match[1]) - 1
            shown = attr(child(levels.get(at), "numFmt"), "val")
            return number_text(counts.get(at, start(at)), "decimal" if child(definition, "isLgl") is not None else shown)

        return re.sub(r"%(\d)", value, text)

    def table(self, node: ET.Element, rels: dict) -> str:
        columns = child(node, "tblGrid")
        grid = [] if columns is None else [attr(c, "w") for c in columns if local(c.tag) == "gridCol"]
        rows: list[list[dict[str, Any]]] = []
        for row in self.unwrap(node, "tr"):
            cells, column = [], int(attr(child(child(row, "trPr"), "gridBefore"), "val", "0") or 0)
            if column:
                cells.append({"at": 0, "span": column, "merge": "", "body": "", "rows": 1})
            if child(child(row, "trPr"), "ins") is not None or child(child(row, "trPr"), "del") is not None:
                raise CannotTake(_UNACCEPTED)
            for cell in self.unwrap(row, "tc"):
                props = child(cell, "tcPr")
                span = int(attr(child(props, "gridSpan"), "val", "1") or 1)
                merge = child(props, "vMerge")
                kind = "" if merge is None else attr(merge, "val", "continue")
                if child(props, "hMerge") is not None:
                    raise CannotTake("DOCX 表格用了旧式的横向合并，程序排不准。请在 Word 里重新合并一次单元格再保存。")
                cells.append({"at": column, "span": span, "merge": kind, "body": self.blocks(cell, rels, nested=True), "rows": 1})
                column += span
            rows.append(cells)
        owner: dict[int, dict[str, Any]] = {}
        for cells in rows:
            for cell in cells:
                if cell["merge"] == "continue" and cell["at"] in owner:
                    owner[cell["at"]]["rows"] += 1
                    if re.sub(r"<[^>]*>", "", cell["body"]).strip():
                        raise CannotTake("DOCX 表格里被合并掉的格子还藏着字，程序排不出。请在 Word 里重新合并单元格。")
                    cell["skip"] = True
                elif cell["merge"] == "restart":
                    owner[cell["at"]] = cell
                else:
                    owner.pop(cell["at"], None)
        widths = [int(w) for w in grid if w.isdigit()]
        cols = ""
        if widths and sum(widths):
            cols = "<colgroup>" + "".join(f'<col style="width:{w * 100 / sum(widths):.2f}%"/>' for w in widths) + "</colgroup>"
        body = "".join(
            "<tr>" + "".join(
                "<td" + (f' colspan="{c["span"]}"' if c["span"] > 1 else "") + (f' rowspan="{c["rows"]}"' if c["rows"] > 1 else "")
                + f">{c['body']}</td>" for c in cells if not c.get("skip")) + "</tr>"
            for cells in rows)
        return f"<table>{cols}<tbody>{body}</tbody></table>"

    def unwrap(self, node: ET.Element, wanted: str):
        for item in node:
            name = local(item.tag)
            if name == wanted:
                yield item
            elif name in ("sdt", "sdtContent", "customXml"):
                yield from self.unwrap(item, wanted)
            elif name in _REVISIONS:
                raise CannotTake(_UNACCEPTED)
            elif name not in ("tblPr", "tblGrid", "trPr", "tcPr", "tblPrEx", "sdtPr", "sdtEndPr", "customXmlPr", "bookmarkStart", "bookmarkEnd"):
                self.unknown(item)

    def blocks(self, node: ET.Element, rels: dict, *, nested: bool = False, lead: str = "") -> str:
        out: list[str] = []
        for item in node:
            name = local(item.tag)
            if name == "p":
                out.append(self.paragraph(item, rels, lead))
                lead = ""
            elif name == "tbl":
                out.append(self.table(item, rels))
            elif name in ("sdt", "sdtContent", "customXml"):
                out.append(self.blocks(item, rels, nested=True))
            elif name == "AlternateContent":
                pick = child(item, "Choice")
                pick = pick if pick is not None else child(item, "Fallback")
                if pick is not None:
                    out.append(self.blocks(pick, rels, nested=True))
            elif name in _REVISIONS:
                raise CannotTake(_UNACCEPTED)
            elif name not in ("sectPr", "tcPr", "sdtPr", "sdtEndPr", "customXmlPr", "bookmarkStart", "bookmarkEnd", "proofErr",
                              "commentRangeStart", "commentRangeEnd", "permStart", "permEnd", "moveFromRangeStart", "moveFromRangeEnd",
                              "moveToRangeStart", "moveToRangeEnd"):
                self.unknown(item)
            # 脚注紧跟在引它的那一块后面：同一页上注号和注文对得上
            if not nested and self.pending:
                out.append('<div class="notes">' + "".join(self.pending) + "</div>")
                self.pending = []
        return "".join(out)


_UNACCEPTED = "DOCX 里还有没接受或拒绝的修订，排哪一版要你定。请在 Word 的“审阅”里全部接受或拒绝后保存，再交来。"


def docx_items(raw: bytes, root: Path) -> tuple[list[Item], list[str]]:
    package = Package(raw, "DOCX")
    if any(name.lower().endswith("vbaproject.bin") for name in package.names):
        raise CannotTake("这个 Word 文档带宏。请在 Word 里另存为不含宏的 .docx 再交来（程序从不运行宏）。")
    word = _Word(package, root)
    tree = package.xml(word.main)
    body = child(tree, "body")
    if body is None:
        raise CannotTake("这个文件里没有 Word 正文，不是 DOCX。")
    html = word.blocks(body, word.parts)
    if word.fields:
        raise CannotTake("DOCX 里的域没有收尾，文件坏了。请在 Word 里打开另存一次。")
    if word.endnotes:
        html += '<div class="notes">' + "".join(word.endnotes) + "</div>"
        word.notes_said.add("尾注排在全书末尾。")
    if not re.sub(r"<[^>]*>", "", html).strip() and "<img" not in html:
        raise CannotTake("这个 DOCX 里没有任何文字和图片。")
    if any(k in ("header", "footer") for k, _, _ in word.parts.values()):
        said = "".join(t.text or "" for k, target, external in word.parts.values()
                       if k in ("header", "footer") and target in package.names for t in descendants(package.xml(target), "t"))
        if re.sub(r"[\d\s.\-—/|]", "", said):
            word.notes_said.add("页眉页脚里的字没有排进书里。")
    if word.numbers["footnote"]:
        word.notes_said.add("脚注紧跟在引它的段落后面。")
    _write(root, "word.xhtml", page_of(html))
    return [Item("word.xhtml", "")], sorted(word.notes_said)


# ---------- EPUB ----------

_DROP = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "base", "noscript", "template", "portal", "animate", "set",
         "foreignObject"}
_FONT_MASK = {"http://www.idpf.org/2008/embedding": 1040, "http://ns.adobe.com/pdf/enc#RC": 1024}


def _local_url(value: str) -> bool:
    url = urlsplit(value.strip())
    return value.strip().startswith("data:image/") or not (url.scheme or url.netloc) and "\\" not in value


def clean_css(text: str) -> str:
    """去掉指向包外的引用和 @page（纸型由排版定）。"""
    text = re.sub(r"(?is)@import\s+(?:url\()?\s*['\"]?\s*(?:[a-z][a-z0-9+.-]*:|//)[^;]*;", "", text)
    text = re.sub(r"(?is)url\(\s*(['\"]?)\s*(?!data:)(?:[a-z][a-z0-9+.-]*:|//)[^)]*\)", "none", text)
    return re.sub(r"(?is)@page\b[^{]*\{(?:[^{}]|\{[^{}]*\})*\}", "", text)


class _Epub:
    def __init__(self, package: Package, root: Path) -> None:
        self.pkg, self.root = package, root
        self.said: set[str] = set()
        self.wanted: set[str] = set()  # 页面里引到的包内资源

    def xhtml(self, name: str) -> tuple[str, str, set[str]]:
        """清一份正文。交回 (XHTML 文本, 章名, 链接到的包内文件)。"""
        tree = parse_xml(self.pkg.read(name), name)
        if split_tag(tree.tag) != (XHTML, "html"):
            raise CannotTake(f"EPUB 里的“{name}”不是标准的 XHTML 页面，读不准。")
        links: set[str] = set()
        title = ""
        for node in tree.iter():
            if split_tag(node.tag)[1] in ("h1", "h2", "h3") and not title:
                title = " ".join("".join(node.itertext()).split())[:60]
        head = tree.find(f"{{{XHTML}}}head")
        if not title and head is not None:
            title = " ".join((head.findtext(f"{{{XHTML}}}title") or "").split())[:60]
        out: list[str] = []
        self.emit(tree, name, "", out, links)
        return "".join(out), title, links

    def resource(self, source: str, value: str, what: str) -> str:
        """正文引到的图：必须在包里。"""
        if value.strip().startswith("data:image/"):
            return value
        target = resolve(source, value)
        if target is None:
            raise CannotTake(f"EPUB 的“{source}”里有{what}放在书外面（网上），书里并没有它。请换一份资源齐全的 EPUB。")
        if target not in self.pkg.names:
            raise CannotTake(f"EPUB 缺了{what}“{target}”（{source} 里要用），硬排会少一幅。请换一份完好的文件。")
        self.wanted.add(target)
        return quote(posixpath.relpath(target, posixpath.dirname(source) or "."))

    def emit(self, node: ET.Element, source: str, parent_ns: str, out: list[str], links: set[str]) -> None:
        namespace, name = split_tag(node.tag)
        if namespace not in (XHTML, SVG, MATHML):
            if "".join(node.itertext()).strip():
                raise CannotTake(f"EPUB 的“{source}”里有不认识的标记 {name}，里面有字，硬排可能丢。")
            return
        if name in _DROP:
            if name == "script":
                self.said.add("书里的脚本已去掉，不运行。")
            elif name == "noscript":
                for kid in node:  # 本来就不跑脚本：noscript 里的话正是给这种情形的
                    self.emit(kid, source, parent_ns, out, links)
                out.append(escape(node.text or ""))
            elif name in ("object", "iframe", "embed", "foreignObject") and ("".join(node.itertext()).strip() or attr(node, "data") or attr(node, "src")):
                raise CannotTake(f"EPUB 的“{source}”里有嵌入的内容（{name}），程序排不出来。")
            return
        if name in ("audio", "video"):
            self.said.add("书里的音频和视频排不进纸面。")
            return
        attributes: dict[str, str] = {}
        for key, value in node.attrib.items():
            space, short = split_tag(key)
            if short.lower().startswith("on") or short in ("srcset", "ping", "autofocus", "contenteditable"):
                continue
            if space == XML_NS:
                short = "xml:" + short
            elif space == EPUB_NS:
                short = "epub:" + short
            elif space == XLINK:
                short = "xlink:" + short
            elif space:
                continue
            attributes[short] = value
        if name == "meta" and "http-equiv" in attributes:
            return
        if name == "link":
            rel, href = attributes.get("rel", "").lower().split(), attributes.get("href", "")
            if "stylesheet" not in rel or "alternate" in rel:
                return
            if resolve(source, href) is None or not _local_url(href):
                self.said.add("书里指向网上的样式和字体没有去取。")
                return
        if name == "a":
            href = attributes.pop("href", attributes.pop("xlink:href", ""))
            target = resolve(source, href) if href else None
            if target and target != source:
                links.add(target)
        for key in ("src", "poster"):
            if key in attributes and name == "img":
                attributes[key] = self.resource(source, attributes[key], "图片")
        if name == "image":
            for key in ("xlink:href", "href"):
                if key in attributes:
                    attributes[key] = self.resource(source, attributes[key], "图片")
        if name == "use":
            for key in ("xlink:href", "href"):
                if key in attributes and not attributes[key].startswith("#"):
                    attributes[key] = self.resource(source, attributes[key], "矢量图")
        if "style" in attributes:
            attributes["style"] = clean_css(attributes["style"])
        kinds = attributes.get("epub:type", "") + " " + attributes.get("role", "")
        if re.search("footnote|endnote|rearnote", kinds):
            attributes.pop("hidden", None)  # 弹出式注释在纸上要看得见
            attributes["data-note"] = "1"
        out.append("<" + name)
        if namespace != parent_ns:
            out.append(f' xmlns="{namespace}"')
        if not parent_ns:
            out.append(f' xmlns:epub="{EPUB_NS}" xmlns:xlink="{XLINK}"')
        out.extend(f' {key}="{escape(value)}"' for key, value in attributes.items())
        out.append(">")
        if name == "style":
            out.append(escape(clean_css("".join(node.itertext()))))
        else:
            out.append(escape(node.text or ""))
            for kid in node:
                self.emit(kid, source, namespace, out, links)
                out.append(escape(kid.tail or ""))
        if name == "head":
            out.append(f'<style xmlns="{XHTML}">{GUARD}[data-note]{{display:block!important;visibility:visible!important}}</style>')
        out.append(f"</{name}>")


def epub_items(raw: bytes, root: Path) -> tuple[list[Item], list[str]]:
    package = Package(raw, "EPUB")
    book = _Epub(package, root)
    masked: dict[str, str] = {}
    if "META-INF/rights.xml" in package.names:
        raise CannotTake("这本 EPUB 带版权保护（DRM），读不出正文。请提供可以在本机读取的授权副本。")
    if "META-INF/encryption.xml" in package.names:
        for block in descendants(package.xml("META-INF/encryption.xml"), "EncryptedData"):
            method = attr(next(iter(descendants(block, "EncryptionMethod")), None), "Algorithm")
            uri = unquote(attr(next(iter(descendants(block, "CipherReference")), None), "URI"))
            if method not in _FONT_MASK:
                raise CannotTake("这本 EPUB 的内容加了密（版权保护）。请提供可以在本机读取的授权副本。")
            masked[uri] = method
    container = package.xml("META-INF/container.xml")
    rootfile = next(iter(descendants(container, "rootfile")), None)
    opf = attr(rootfile, "full-path")
    tree = package.xml(opf)
    for meta in descendants(tree, "meta"):
        if attr(meta, "property") == "rendition:layout" and (meta.text or "").strip() == "pre-paginated" or \
                attr(meta, "name") == "fixed-layout" and attr(meta, "content") == "true":
            raise CannotTake("这是固定版式的 EPUB（每页按画面摆好的），程序还排不准。请改用它的 PDF 版，或逐页的图片。")
    items: dict[str, tuple[str, str, str]] = {}
    for node in descendants(tree, "item"):
        target = resolve(opf, attr(node, "href"))
        if target:
            items[attr(node, "id")] = (target, attr(node, "media-type"), attr(node, "properties"))
    pages = {path for path, kind, _ in items.values() if kind in ("application/xhtml+xml", "text/html")}
    spine: list[str] = []
    aside = 0
    for ref in descendants(tree, "itemref"):
        found = items.get(attr(ref, "idref"))
        if found is None or found[0] not in pages:
            raise CannotTake("EPUB 的目录次序里有一项找不到对应的正文页，硬排会漏章。")
        if "pre-paginated" in attr(ref, "properties"):
            raise CannotTake("这本 EPUB 里有固定版式的页，程序还排不准。")
        aside += attr(ref, "linear") == "no"
        spine.append(found[0])
    spine = list(dict.fromkeys(spine))
    if not spine:
        raise CannotTake("这本 EPUB 没有写明正文次序，无法照原书排。")
    if aside:
        book.said.add(f"有 {aside} 份原书标为“不在主线”的内容（多是注释、封面），照原书登记的次序排在原位。")

    for path, kind, _ in items.values():
        if kind == "text/css" and path in package.names:
            text = package.read(path).decode("utf-8-sig", "replace")
            if re.search(r"writing-mode\s*:\s*(vertical|tb)", text):
                raise CannotTake("这本 EPUB 是竖排版式，程序还排不准。")

    navigation = {path for path, _, props in items.values() if "nav" in props.split()}
    done: dict[str, tuple[str, str, set[str]]] = {}
    order = list(spine)
    position = 0
    while position < len(order):  # 正文链接到、却没登记次序的页（常是注释页）接在后面，不能悄悄丢
        name = order[position]
        done[name] = book.xhtml(name)
        for target in sorted(done[name][2]):
            if target in pages and target not in order and target not in navigation:
                order.append(target)
        position += 1
    if len(order) > len(spine):
        book.said.add(f"有 {len(order) - len(spine)} 份正文链接到、但没登记次序的页面，接排在书末。")

    if re.search(r"writing-mode\s*:\s*(vertical|tb)", "".join(text for text, _, _ in done.values())):
        raise CannotTake("这本 EPUB 是竖排版式，程序还排不准。")

    identifier = ""
    unique = attr(tree, "unique-identifier")
    for node in descendants(tree, "identifier"):
        if attr(node, "id") == unique:
            identifier = node.text or ""
    # 样式、图片、字体照原相对路径摆好，页面里的相对链接不用改
    safe = {".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ttf", ".otf", ".woff", ".woff2"}
    for name in package.names:
        suffix = posixpath.splitext(name)[1].lower()
        if suffix not in safe and name not in book.wanted:
            continue
        data = package.read(name)
        if name in masked:
            data = _unmask(data, masked[name], identifier)
        if suffix == ".css":
            data = clean_css(data.decode("utf-8-sig", "replace")).encode("utf-8")
        _write(root, "book/" + name, data)

    out = []
    for number, name in enumerate(order, start=1):
        target = f"book/{name}.__{number}.xhtml"
        _write(root, target, done[name][0])
        title = done[name][1]
        out.append(Item(target, f"EPUB 里的 {name}" + (f"《{title}》" if title else f"（第 {number} 份）")))
    return out, sorted(book.said)


def _unmask(data: bytes, method: str, identifier: str) -> bytes:
    """字体混淆（不是版权加密）：按规范用书的标识把开头异或回来。解不出就原样给，字体坏了浏览器用系统字。"""
    if method.endswith("embedding"):
        key = hashlib.sha1(re.sub("[\u0020\u0009\u000d\u000a]", "", identifier).encode("utf-8")).digest()
    else:
        digits = re.sub("[^0-9a-fA-F]", "", identifier.rsplit(":", 1)[-1])
        if len(digits) != 32:
            return data
        key = bytes.fromhex(digits)
    span = min(len(data), _FONT_MASK[method])
    return bytes(data[i] ^ key[i % len(key)] for i in range(span)) + data[span:]


def stem_of(name: str) -> str:
    return unicodedata.normalize("NFC", Path(name).stem).strip() or "新书"
