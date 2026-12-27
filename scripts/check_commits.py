"""核对文书里写的提交号在仓库里有没有。

    python scripts/check_commits.py [--repo 仓库] 文书或文件夹...

认 7 到 40 位的十六进制串；纯数字的只在同一行写着“提交”时才认（不然日期、数目都会算进来）。
几个仓库都要认的，--repo 写几次。有查不到的就逐条指出来，退出码 1。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

_ID = re.compile(r"(?<![0-9A-Za-z_-])[0-9a-f]{7,40}(?![0-9A-Za-z_-])")


def cited(text: str) -> list[tuple[int, str]]:
    """（行号，提交号）。"""
    return [(no, found) for no, line in enumerate(text.splitlines(), start=1) for found in _ID.findall(line)
            if not found.isdigit() or "提交" in line]


def known(repo: Path, ids: list[str]) -> set[str]:
    """这些里头仓库认得的。缩写撞上两个提交的也算不认得。"""
    if not ids:
        return set()
    asked = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-check"], check=True, capture_output=True,
                           input="".join(f"{i}^{{commit}}\n" for i in ids), encoding="utf-8").stdout.splitlines()
    return {i for i, answer in zip(ids, asked) if answer.split()[1:2] == ["commit"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="核对文书里写的提交号")
    parser.add_argument("--repo", action="append", help="到哪个仓库里查，默认当前目录")
    parser.add_argument("documents", nargs="+", help="文书，或者装着 Markdown 文书的文件夹")
    args = parser.parse_args(argv)
    files: list[Path] = []
    for name in args.documents:
        path = Path(name)
        if path.is_dir():
            files += sorted(path.rglob("*.md"))
        elif path.is_file():
            files.append(path)
        else:
            parser.error(f"没有这份文书：{name}")
    places = [(f, no, i) for f in files for no, i in cited(f.read_text(encoding="utf-8-sig", errors="replace"))]
    ids = sorted({i for _, _, i in places})
    found: set[str] = set()
    for repo in args.repo or ["."]:
        try:
            found |= known(Path(repo), ids)
        except (OSError, subprocess.CalledProcessError) as exc:
            parser.error(f"{repo} 查不了：{(getattr(exc, 'stderr', '') or str(exc)).strip()}")
    missing = [(f, no, i) for f, no, i in places if i not in found]
    lines = [f"{f}:{no} 查不到这个提交：{i}" for f, no, i in missing]
    lines.append(f"核了 {len(files)} 份文书里的 {len(places)} 处提交号，查不到 {len(missing)} 处")
    encoding = sys.stdout.encoding or "utf-8"
    print("\n".join(lines).encode(encoding, errors="backslashreplace").decode(encoding))
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
