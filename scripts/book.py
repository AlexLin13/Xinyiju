"""办书的命令入口：开办、停止、继续、进度、网页。不带参数敲一次，会列出写法。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xinyiju.book_app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
