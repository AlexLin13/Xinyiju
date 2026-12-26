"""一条命令，从现在这个提交重打整套试用包：做产品包、逐件核、换进试用夹、装模拟启动件、造四个初态、终核。不开窗口，不联网。

python tests/bonfire_trial/重打.py <试用夹> --护栏 <sitecustomize.py> [--只造初态 名…]

工作树要干净：产品、模拟、初态都记同一个提交，终核时逐个对。原来那一套挪到 试用夹/换下来的/，不删。
中途断了照原样再跑一遍；只有初态没造完的，用 --只造初态 接着造。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STATES = ("空架首办", "处理中断", "已可读有注待补", "改书和修复")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run(*words: Any) -> None:
    print("—", *(Path(str(w)).name for w in words[:3]), flush=True)
    if code := subprocess.run([sys.executable, "-B", *map(str, words)], cwd=ROOT, check=False).returncode:
        raise SystemExit(f"这一步没有办成，退出码 {code}：{words[0]}")


def final(trial: Path, commit: str) -> None:
    """产品、模拟、四个初态是同一个提交，逐件散列对得上，存初态时两端一件对一件。"""
    spec = importlib.util.spec_from_file_location("swap", HERE / "换包.py")
    swap: Any = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(swap)  # type: ignore[union-attr]
    product, moni = trial / "产品", trial / "模拟"
    record, wrong = swap.check(product), []
    if record["提交"] != commit or record["含未提交的改动"] or (moni / "inner" / "来自.txt").read_text(encoding="utf-8").strip() != commit:
        wrong.append("产品或模拟不是这个提交")
    wrong += [f"模拟/{n}" for n, was in read(moni / "清单.json").items() if sha(moni / n) != was]
    mark = sha(product / "构建记录.json")
    print(f"产品 {len(record['文件'])} 件，构建记录 sha256 {mark}")
    for name in STATES:
        folder = moni / "初态" / name
        if not (folder / "清单.json").is_file():
            wrong.append(f"没有初态“{name}”")
            continue
        told = read(folder / "清单.json")
        with zipfile.ZipFile(folder / "内容.zip") as packed:
            inside = {n: hashlib.sha256(packed.read(n)).hexdigest() for n in packed.namelist()}
        if (told["产品提交"], told["模拟提交"], told["产品构建记录sha256"], told["整包sha256"], told["文件"]) != (commit, commit, mark, sha(folder / "内容.zip"), inside):
            wrong.append(f"初态“{name}”和登记的对不上")
        wrong += [f"初态“{name}”两端对不上：{p}" for one in told["存下时两端"] for p in one["problems"]]
        print(f"{name}：{len(inside)} 件，整包 {told['整包sha256']}，两端 {[(x['服务收了几件'], x['账上发了几件'], x['占着没放的']) for x in told['存下时两端']]}")
    if wrong:
        raise SystemExit("终核没过：\n" + "\n".join(wrong))
    print(f"终核过了：{trial}，提交 {commit}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser()
    parser.add_argument("trial", type=Path)
    parser.add_argument("--护栏", dest="guard", type=Path, required=True)
    parser.add_argument("--只造初态", dest="only", nargs="+", choices=STATES)
    args = parser.parse_args()
    trial, guard = args.trial.resolve(), args.guard.resolve()
    git = ["git", "-C", str(ROOT)]
    if subprocess.check_output([*git, "status", "--porcelain"]).strip():
        raise SystemExit("工作树有没提交的改动，先提交再打")
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if not args.only:
        fresh = trial / "新包"
        if fresh.exists():  # 上一回断在半路留下的，是这里自己做的
            shutil.rmtree(fresh)
        trial.mkdir(parents=True, exist_ok=True)
        run("scripts/build_desktop.py", fresh)
        run("scripts/build_desktop.py", fresh, "--核对")
        run(HERE / "换包.py", fresh, trial, "--护栏", guard)
        shutil.rmtree(fresh)
    run(trial / "模拟" / "inner" / "造初态.py", "--产品", trial / "产品", *(args.only or STATES))
    final(trial, commit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
