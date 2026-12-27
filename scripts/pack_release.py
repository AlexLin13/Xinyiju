"""把 build_desktop.py 做好的目录打成可以发布的 ZIP。全程不联网。

用法：python scripts/pack_release.py <做好的目录> <输出.zip> [--words 词表] [--没有词表照样打包]

只收构建记录里登记过、散列对得上的文件，多一件少一件都不打。许可全文、声明、取得源码的说明缺了或者变了，版本和地址没有填好，
也不打。ZIP 里只有一个最外层文件夹，名字和 ZIP 一样。
打包以前照私人词表扫一遍（词表和写法见 scan_private.py），命中不打。没有词表也不打；自己从源码打包、本来就没有词表的，
加 --没有词表照样打包。
同一份目录两次打出来逐字节相同。写完逐件读回，旁边另写 .sha256。已有的 ZIP 不覆盖。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scan_private  # noqa: E402
from build_desktop import ABOUT, AGPL, BLANKS, BuildError, about, outdated, unfilled, verify  # noqa: E402

WHEN = (2026, 1, 1, 0, 0, 0)
STORED = (".png", ".docx", ".epub")
LONGEST = 150  # 包里最长的一条路径。Windows 平常只认到 259，留一百来个字给解压的位置
LOCK, LOCKED = Path(__file__).with_name("release_licenses.json"), 30  # 件数写死，加减许可时连它一起改
LICENSE, SOURCE, NOTICES = "LICENSE.txt", "取得源码.txt", "第三方许可/"
# 不该出现在给人的包里的东西：文件名，和文件里的字节
BAD_NAMES = re.compile(r"(?i)\.(log|sqlite3(-\w+)?|lock|tmp|bak|key|pfx|bundle)$|(^|/)(\.env|\.git|connections?\.local\.json|连接\.json)")
BAD_BYTES = re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{40}|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}|\bAIza[0-9A-Za-z_-]{35}")


def private_words() -> list[bytes]:
    """这台电脑自己的名字和目录，哪一件里都不许有。用时现取，不写进仓库。"""
    words = {str(Path(__file__).resolve().parents[1]), str(Path.home()), os.environ.get("COMPUTERNAME", "")}
    if len(name := os.environ.get("USERNAME", "")) >= 4:
        words.add(name)
    words |= {w.replace("\\", "/") for w in words} | {w.replace("\\", "\\\\") for w in words}
    return [w.encode(code) for w in sorted(words) if len(w) >= 4 for code in ("utf-8", "utf-16-le")]


def look_over(folder: Path, names: list[str]) -> list[str]:
    words, wrong = private_words(), []
    for name in names:
        data = (folder / name).read_bytes()
        if BAD_NAMES.search(name):
            wrong.append(f"不该带的文件：{name}")
        # 运行环境是别人的原件，里面像编号的字样多，只查钥匙那两样
        ours = not name.startswith("运行环境/") and b"\0" not in data
        if BAD_BYTES.search(data) or ours and scan_private.find_secrets(data.decode("utf-8", errors="replace")):
            wrong.append(f"像是钥匙或服务端编号：{name}")
        if any(w in data for w in words):
            wrong.append(f"写着这台电脑的名字或目录：{name}")
    return wrong


def check_licenses(folder: Path) -> None:
    """独立于构建记录核随包的许可、声明和源码说明。换依赖、改声明时，先对过上游或自己的原文，再改 release_licenses.json。"""
    locked = json.loads(LOCK.read_text(encoding="utf-8"))
    if not isinstance(locked, dict) or len(locked) != LOCKED:
        raise BuildError(f"许可清单 release_licenses.json 不完整，应有 {LOCKED} 项。")
    if locked.get(LICENSE, {}).get("sha256") != AGPL or SOURCE not in locked:
        raise BuildError("许可清单 release_licenses.json 里的 AGPLv3 全文或取得源码说明不对。")
    wrong = []
    for name, told in locked.items():
        item = folder / name
        if not item.is_file():
            wrong.append(f"缺少许可或声明：{name}")
        elif hashlib.sha256(item.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != told["sha256"]:
            wrong.append(f"许可或声明的内容已变，请复核：{name}")
    there = {p.relative_to(folder).as_posix() for p in (folder / NOTICES).rglob("*") if p.is_file()}
    wrong += [f"多出没有核过的许可：{name}" for name in sorted(there - locked.keys())]
    if wrong:
        raise BuildError("\n".join(wrong))


def check_public(folder: Path, record: dict[str, Any]) -> None:
    """版本、地址、署名都填好了，记录、程序和源码说明写的是同一版。不只信构建记录，照包里的文件再看一遍。"""
    told = about(folder / "程序" / ABOUT)
    wrong = unfilled(told) + list(record.get("没有填好的") or [])
    wrong += [f"构建记录里的{mine}和 {ABOUT} 不一样" for mine, key in (("版本", "version"), ("标签", "tag"), ("源码", "source")) if record.get(mine) != told[key]]
    versions = record.get("依赖") or {}
    wrong += [f"构建记录里没有 {name} 的版本" for name in ("python", "pypdfium2", "webview2") if not versions.get(name)]
    wrong += outdated((folder / SOURCE).read_text(encoding="utf-8-sig"), told["tag"], {**versions, "源码地址": told["source"]})
    wrong += [f"{name} 里还有没填的记号" for name in record["文件"]
              if not name.startswith("运行环境/") and BLANKS.search((folder / name).read_bytes())]
    if wrong:
        raise BuildError("公开信息还没有填好：\n" + "\n".join(wrong))


def look_for_private_words(folder: Path, top: str, words: Path | None, allow_missing: bool) -> None:
    """放在最前面：别的关会照录文件名，名字里带私人字样的要先在这里停下。"""
    try:
        listed = scan_private.load(words or scan_private.word_list())
    except scan_private.NoList as exc:
        if not allow_missing:
            raise BuildError(f"{exc}。自己从源码打包、本来就没有词表的，加 --没有词表照样打包。") from None
        print("注意：没有私人词表，这一步没有做，照样打包。")
        return
    except scan_private.NotDone as exc:
        raise BuildError(str(exc)) from None
    wrong = [f"ZIP 的名字：对上词表第 {line} 行" for _, line in scan_private.hits(listed, top)]
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    for number, name in enumerate(names, start=1):
        in_name = scan_private.hits(listed, name)
        wrong += [f"第 {number} 个文件的名字：对上词表第 {line} 行" for _, line in in_name]
        where = f"第 {number} 个文件" + ("" if in_name else f"（{name}）")
        wrong += scan_private.look(listed, (folder / name).read_bytes(), where)
    if wrong:
        raise BuildError("包里有词表上的字样（文件按相对路径排序数）：\n" + "\n".join(wrong[:20]))


def pack(folder: Path, target: Path, words: Path | None = None, allow_missing: bool = False) -> str:
    look_for_private_words(folder, target.stem, words, allow_missing)
    if wrong := verify(folder):
        raise BuildError("和构建记录对不上：\n" + "\n".join(wrong[:20]))
    record = json.loads((folder / "构建记录.json").read_text(encoding="utf-8"))
    if record["含未提交的改动"]:
        raise BuildError("这个目录含未提交的改动，不能发布。")
    check_licenses(folder)
    check_public(folder, record)
    names, top = sorted([*record["文件"], "构建记录.json"]), target.stem
    if wrong := look_over(folder, names):
        raise BuildError("包里有不该公开的东西：\n" + "\n".join(wrong[:20]))
    if longest := [n for n in names if len(f"{top}/{n}") > LONGEST]:
        raise BuildError("路径太长，别的电脑上可能解不开：\n" + "\n".join(longest[:5]))
    part = target.with_suffix(".未写完")
    try:
        with zipfile.ZipFile(part, "x", zipfile.ZIP_DEFLATED, compresslevel=9) as out:
            for name in names:
                info = zipfile.ZipInfo(f"{top}/{name}", WHEN)
                info.compress_type = zipfile.ZIP_STORED if name.endswith(STORED) else zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                out.writestr(info, (folder / name).read_bytes(), compresslevel=9)
        with zipfile.ZipFile(part) as back:
            read = {n.removeprefix(f"{top}/"): hashlib.sha256(back.read(n)).hexdigest() for n in back.namelist()}
        if read.pop("构建记录.json", None) != hashlib.sha256((folder / "构建记录.json").read_bytes()).hexdigest() or read != record["文件"]:
            raise BuildError("写好的 ZIP 读回来对不上。")
        os.link(part, target)  # 已经有同名的就停，不覆盖
    finally:
        part.unlink(missing_ok=True)
    with target.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    target.with_name(target.name + ".sha256").write_text(f"{digest}  {target.name}\n", encoding="utf-8", newline="\n")
    return digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", help="build_desktop.py 做好的目录")
    parser.add_argument("target", help="输出的 ZIP")
    parser.add_argument("--words", help="私人词表，缺省是用户主目录下的 .private-words.txt")
    parser.add_argument("--没有词表照样打包", dest="allow_missing", action="store_true")
    args = parser.parse_args()
    folder, target = Path(args.folder).resolve(), Path(args.target).resolve()
    try:
        digest = pack(folder, target, Path(args.words) if args.words else None, args.allow_missing)
    except OSError as exc:  # 原话里带完整路径，只报种类和文件名
        print(f"没有打成：{type(exc).__name__} {Path(str(exc.filename or '')).name}")
        return 1
    except (BuildError, ValueError, KeyError) as exc:
        print(f"没有打成：{exc}")
        return 1
    print(f"打好了：{target.name}（{target.stat().st_size / 1e6:.1f} MB）\n{digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
