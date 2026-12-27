"""命令行入口：照 xinyiju.repo_checks 的规则三、规则四检查指定的仓库目录。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xinyiju.repo_checks import check_repository


def main() -> int:
    parser = argparse.ArgumentParser(description="检查仓库：没有本机路径、私人书、真接口、钥匙和服务端编号，链接不断，文档写明状态（只扫指定目录内部）")
    parser.add_argument("target_dir", nargs="?", default=str(REPO_ROOT), help="要检查的目录，默认当前仓库根目录")
    args = parser.parse_args()

    violations = check_repository(args.target_dir)
    if not violations:
        print(f"OK: 仓库自查通过（目录：{Path(args.target_dir).name}）")
        return 0

    print(f"FAIL: 共发现 {len(violations)} 处违规：")
    for v in violations:
        loc = f"{v.rel_path}:{v.line_no}" if v.line_no is not None else v.rel_path
        print(f"  [{v.rule}] {loc} -> {v.message}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
