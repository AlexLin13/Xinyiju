"""推送以前扫一遍要送出去的东西：私人词表里的字样，和像真的钥匙、服务端编号。只在本机跑，不联网。

    python scripts/scan_private.py [--words 词表] [--remote origin] [要推的分支和标签...]

不点名就查当前分支和本机全部带说明的标签。远端分支上已有的提交不再查；还没推的提交，每一笔的文件正文、文件名、提交说明和署名都查，
先加后删的也算。词表缺省是用户主目录下的 .private-words.txt（环境变量 XINYIJU_PRIVATE_WORDS 可以指到别处）：
空行和 # 开头的不算；普通行按不分大小写的子串；“词:”开头按整词；“正则:”开头按正则，不分大小写。
命中只报位置和词表第几行，不照录词和那一行。退出码 0 通过，1 有命中，2 这一步没有做成。
程序文件里不到五个字的词，只在至少八个字连着读得通的地方才算：机器码里随处能碰巧凑出三四个字母。更长的词不论在哪里都算。
不查的：PDF、图片里压缩过的内容，压缩包里再套的压缩包，UTF-8、UTF-16 以外的编码。
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Iterator, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from xinyiju.repo_checks import find_secrets  # noqa: E402

MISSING = "没有找到私人词表，这一步没有做"
# 整词：两边不能紧挨着字母或数字；汉字和下划线算断开
_EDGE = r"[^\W_\u4e00-\u9fff]"


class NotDone(Exception):
    """这一步做不成；话里不带路径和词。"""


class NoList(NotDone):
    pass


class Word(NamedTuple):
    line: int
    plain: str  # 小写的原词，先拿它筛一遍；正则没有
    pattern: re.Pattern


def word_list(chosen: str | None = None) -> Path:
    chosen = chosen or os.environ.get("XINYIJU_PRIVATE_WORDS")
    return Path(chosen) if chosen else Path.home() / ".private-words.txt"


def load(path: Path) -> list[Word]:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        raise NoList(MISSING) from None
    except (OSError, UnicodeError):
        raise NotDone("私人词表读不出来（要存成 UTF-8），这一步没有做") from None
    words = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kind, rest = re.fullmatch(r"(?:(词|正则)[:：])?(.*)", line).groups()
        rest = rest.strip()
        try:
            if kind == "正则":
                pattern = re.compile(rest, re.IGNORECASE | re.MULTILINE)
            elif kind == "词":
                pattern = re.compile(f"(?<!{_EDGE}){re.escape(rest)}(?!{_EDGE})", re.IGNORECASE)
            else:
                pattern = re.compile(re.escape(rest), re.IGNORECASE)
        except re.error:
            raise NotDone(f"私人词表第 {number} 行的正则写错了，这一步没有做") from None
        if not rest or pattern.search(""):
            raise NotDone(f"私人词表第 {number} 行什么都能对上，这一步没有做")
        words.append(Word(number, "" if kind == "正则" else rest.lower(), pattern))
    if not words:
        raise NotDone("私人词表是空的，这一步没有做")
    return words


def _by_chance(text: str, start: int, end: int) -> bool:
    """程序文件里短词落在乱码中间：连着读得通的不到八个字。"""
    if end - start >= 5:
        return False
    def readable(at: int) -> bool:
        return 0 <= at < len(text) and text[at].isprintable() and text[at] != "\ufffd"

    left, right = start, end
    while end - left < 8 and readable(left - 1):
        left -= 1
    while right - left < 8 and readable(right):
        right += 1
    return right - left < 8


def hits(words: list[Word], text: str, machine: bool = False) -> list[tuple[int, int]]:
    """（文字里第几行，词表第几行）。machine 是这份内容带空字节，多半是程序文件。"""
    lowered, found = text.lower(), set()
    for word in words:
        if word.plain and word.plain not in lowered:
            continue
        found |= {(text.count("\n", 0, m.start()) + 1, word.line) for m in word.pattern.finditer(text)
                  if not (machine and _by_chance(text, *m.span()))}
    return sorted(found)


def texts(data: bytes, inside: bool = True) -> Iterator[tuple[str, str, bool]]:
    """一份内容能读出的各种文字：（里头哪一处，文字，是不是程序文件）。压缩包拆一层，里头每一件照自己的内容判。"""
    machine = b"\0" in data
    yield "", data.decode("utf-8", errors="replace"), machine
    if not machine:
        return
    for shift in (0, 1):  # UTF-16 的字不一定落在偶数位上
        yield "（按 UTF-16 读）", data[shift:].decode("utf-16-le", errors="replace"), machine
    if not (inside and data.startswith(b"PK")):
        return
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            for number, member in enumerate(packed.infolist(), start=1):
                yield f"（包里第 {number} 件的名字）", member.filename, False
                for where, text, code in texts(packed.read(member), inside=False):
                    yield f"（包里第 {number} 件）{where}", text, code
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        return  # 拆不开的照上面整份读过了


def look(words: list[Word], data: bytes, where: str) -> list[str]:
    return [f"{where}{part} 第 {line} 行：对上词表第 {listed} 行"
            for part, text, machine in texts(data) for line, listed in hits(words, text, machine)]


def _git(repo: Path, *args: str, send: bytes | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", *args], input=send, capture_output=True)
    if done.returncode:
        raise NotDone(f"git {args[0]} 没有办成（退出码 {done.returncode}），这一步没有做")
    return done.stdout


def _objects(repo: Path, ids: list[str]) -> Iterator[tuple[str, str, bytes]]:
    """一次读出这些对象：（号，种类，内容）。"""
    out, at = _git(repo, "cat-file", "--batch", send="".join(f"{i}\n" for i in ids).encode()), 0
    for _ in ids:
        end = out.index(b"\n", at)
        head = out[at:end].split()
        if len(head) != 3:
            raise NotDone("有对象读不出来，这一步没有做")
        size = int(head[2])
        yield head[0].decode(), head[1].decode(), out[end + 1:end + 1 + size]
        at = end + size + 2


def scan(repo: Path, words: list[Word], refs: list[str], remote: str) -> tuple[list[str], str]:
    """交回（逐条命中，查了多少）。"""
    found: list[str] = []
    if refs:
        names = refs
    else:
        tags = _git(repo, "for-each-ref", "--format=%(objecttype) %(refname)", "refs/tags").decode().splitlines()
        current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
        names = [current, *(t.split(" ", 1)[1] for t in tags if t.startswith("tag "))]
    tips = []
    for number, name in enumerate(names, start=1):
        tips.append(_git(repo, "rev-parse", "--verify", "--end-of-options", name).decode().strip())
        found += [f"第 {number} 个要推的分支或标签的名字：对上词表第 {listed} 行" for _, listed in hits(words, name)]
    new = [*tips, "--not", f"--remotes={remote}"]
    paths = dict((line.split(" ", 1) + [""])[:2] for line in _git(repo, "rev-list", "--objects", *new).decode("utf-8", "replace").splitlines())
    paths.update({tip: paths.get(tip, "") for tip, kind, _ in _objects(repo, tips) if kind == "tag"})

    def shown(path: str) -> str:
        return "（文件名也命中，不照录）" if not path or hits(words, path) or find_secrets(path) else f"（{path}）"

    count = {"commit": 0, "blob": 0, "tag": 0}
    for number, kind, data in _objects(repo, list(paths)):
        if kind == "tree":
            continue
        count[kind] += 1
        where = {"commit": f"提交 {number[:8]} 的说明和署名", "tag": f"标签对象 {number[:8]} 的说明",
                 "blob": f"文件内容 {number[:8]}{shown(paths[number])}"}[kind]
        found += look(words, data, where)
        for part, text, _ in texts(data):
            found += [f"{where}{part} 第 {text.count(chr(10), 0, text.index(secret)) + 1} 行：像是真的{what}"
                      for what, secret in find_secrets(text)]

    # 文件名：每一笔还没推的提交动过的。远端上早有的名字不再报
    online: set[str] = set()
    for ref in _git(repo, "for-each-ref", "--format=%(refname)", f"refs/remotes/{remote}").decode().split():
        online.update(_git(repo, "ls-tree", "-r", "-z", "--name-only", ref).decode("utf-8", "replace").split("\0"))
    log = _git(repo, "log", "-z", "--name-only", "--no-renames", "--diff-merges=separate", "--root", "--format=%x01%H", *new)
    commit, at = "", 0
    for piece in log.decode("utf-8", "replace").split("\0"):
        piece = piece.lstrip("\n")
        if piece.startswith("\x01"):
            head, _, piece = piece[1:].partition("\n")
            if head[:8] != commit:
                commit, at = head[:8], 0
        if not piece:
            continue
        at += 1
        if piece not in online:
            where = f"提交 {commit} 动过的第 {at} 个文件的名字"
            found += [f"{where}：对上词表第 {listed} 行" for _, listed in hits(words, piece)]
            found += [f"{where}：像是带着真的{what}" for what, _ in find_secrets(piece)]
    said = f"查了 {count['commit']} 个提交、{count['blob']} 份文件内容、{count['tag']} 个标签，词表 {len(words)} 条"
    return list(dict.fromkeys(found)), said


def say(text: str) -> None:
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, errors="backslashreplace").decode(encoding))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="推送以前扫私人字样、钥匙和服务端编号")
    parser.add_argument("refs", nargs="*", help="要推的分支和标签，不写就是当前分支加全部带说明的标签")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--words", help="词表，缺省是用户主目录下的 .private-words.txt")
    parser.add_argument("--remote", default="origin", help="公开仓库在本机叫什么；它的分支上已有的不再查")
    args = parser.parse_args(argv)
    try:
        found, said = scan(Path(args.repo), load(word_list(args.words)), args.refs, args.remote)
    except NotDone as exc:
        say(f"没有通过：{exc}")
        return 2
    except Exception as exc:  # 出错的原话里可能带路径和文件内容，只报种类
        say(f"没有通过：扫描出错（{type(exc).__name__}），这一步没有做")
        return 2
    for line in found[:100]:
        say(line)
    if found:
        say(f"没有通过：{len(found)} 处命中{'，只列前 100 处' if len(found) > 100 else ''}。先别推。{said}。")
        return 1
    say(f"通过：{said}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
