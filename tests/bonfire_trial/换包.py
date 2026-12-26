"""把做好的产品包原样换进试用夹，再把模拟启动件跟到同一套。一条命令：

python tests/bonfire_trial/换包.py <做好的包> <试用夹> --护栏 <sitecustomize.py>

先照包里的构建记录逐件核散列，再拷到 试用/产品，拷完再核一遍。原来那一份挪到 试用/换下来的/<时刻>，不删。
初态母本是照着某一个包造的：换了包就不再对，一并挪走，另跑 inner/造初态.py。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def check(folder: Path) -> dict[str, str]:
    """和构建记录一件不差才交回记录。"""
    record = json.loads((folder / "构建记录.json").read_text(encoding="utf-8"))
    there = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}
    there.pop("构建记录.json")
    if there != record["文件"]:
        odd = sorted({k for k in there.keys() | record["文件"].keys() if there.get(k) != record["文件"].get(k)})
        raise SystemExit(f"{folder} 和构建记录对不上 {len(odd)} 件：{odd[:5]}")
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--护栏", dest="guard", type=Path, required=True)
    args = parser.parse_args()
    package, trial = args.package.resolve(), args.trial.resolve()
    record = check(package)
    product, moni = trial / "产品", trial / "模拟"
    if (now := moni / "运行" / "现在这一份.txt").is_file() and (moni / "运行" / now.read_text(encoding="utf-8").strip() / "程序").is_dir():
        raise SystemExit("模拟还开着一份。先退出清场，再换包")
    aside = trial / "换下来的" / time.strftime("%m%d-%H%M%S")
    for old in (product, moni / "初态"):
        if old.exists():
            aside.mkdir(parents=True, exist_ok=True)
            old.rename(aside / old.name)
    shutil.copytree(package, product)
    check(product)
    if subprocess.run([sys.executable, str(HERE / "装配.py"), str(moni), "--护栏", str(args.guard.resolve())], check=False).returncode:
        return 1
    print(f"换好了：{product}\n产品提交 {record['提交']}，{len(record['文件'])} 件逐件核过；构建记录 sha256 {hashlib.sha256((product / '构建记录.json').read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
