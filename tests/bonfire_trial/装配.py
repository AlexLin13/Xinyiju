"""把模拟启动件装到试用夹：python tests/bonfire_trial/装配.py <试用夹>/模拟 --护栏 <sitecustomize.py>

只认提交里的原样，工作树不干净就不装；写明来自哪个提交。已有的 运行、初态 不动。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ("tests/__init__.py", "tests/helpers.py", "tests/offline_service.py", "tests/offline_answers.py", "tests/bonfire_answers.py",
           "tests/bonfire_pdf.py", "tests/bonfire_ledger.py")


def git(*args: str) -> str:
    return subprocess.check_output(["git", "-c", "core.quotepath=false", "-C", str(ROOT), *args]).decode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--护栏", dest="guard", type=Path, required=True)
    args = parser.parse_args()
    if git("status", "--porcelain", "--", "tests"):
        print("tests 里有没提交的改动，先提交再装")
        return 1
    out, here = args.out.resolve(), Path(__file__).resolve().parent
    inner = out / "inner"
    if inner.exists():
        shutil.rmtree(inner)
    (inner / "护栏").mkdir(parents=True)
    shutil.copy2(args.guard, inner / "护栏" / "sitecustomize.py")
    shutil.copy2(here / "模拟.py", inner)
    shutil.copy2(here / "造初态.py", inner)
    shutil.copy2(here / "bonfire_disk.py", inner)
    shutil.copy2(here / "run.ps1", inner)
    for name in SERVICE:
        target = inner / "服务" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    shutil.copytree(ROOT / "tests" / "fixtures" / "bonfire_book", inner / "服务" / "tests" / "fixtures" / "bonfire_book")
    for path in (here / "入口").iterdir():
        shutil.copy2(path, out)
    shutil.copy2(here / "说明.md", out)
    (inner / "来自.txt").write_text(git("rev-parse", "HEAD").strip() + "\n", encoding="utf-8")
    sys.path[:0] = [str(ROOT)]
    from tests import bonfire_pdf

    (out / "样书").mkdir(exist_ok=True)
    (out / "样书" / "Notes from the Tide Mill.pdf").write_bytes(bonfire_pdf.make())
    files = [p for p in sorted(out.rglob("*")) if p.is_file() and p.relative_to(out).parts[0] not in ("运行", "初态") and p.name != "清单.json"]
    (out / "清单.json").write_text(json.dumps({p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                                            ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"装好了：{out}（{len(files)} 件，来自 {git('rev-parse', '--short', 'HEAD').strip()}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
