"""把样书的三种 EPUB 生成到指定目录，拿去给 EPUBCheck 核。不是测试，测试发现不会收它。

用法（在仓库根目录）：python tests/make_sample_epubs.py <放到哪个现成的空文件夹>
样书是装满少见情形的十页小书：纯中文、中文加整页扫描、中文加原文各一本。只写进给的目录和用完即删的临时夹。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print(__doc__)
        return 2
    from tests.e_web_books import small_book
    from tests.test_web.test_reader import publish
    from xinyiju import n_state, takeaway

    keeping = unittest.TestCase()  # 只借它登记清理
    try:
        book = small_book(keeping.addCleanup)
        book.front = {"原书名": "Small Book", "作者": "埃伦·马什"}
        publish(book, notes=(n_state.Note("A0001", "U0002", "面包", "这里的“面包”指船上的硬饼干。", 1, "AI"),),
                guide=n_state.Guide(("导读头一段。", "第二段。"), 1, "AI"), said={"AI 注": "按委托加了 1 条", "导读": "有，放在卷首"})
        for content in takeaway.CONTENTS:
            print(takeaway.take(book.store, Path(sys.argv[1]), content=content, fmt="epub")["taken"])
    finally:
        keeping.doCleanups()
    return 0


if __name__ == "__main__":
    sys.exit(main())
