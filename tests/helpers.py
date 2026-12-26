"""测试通用辅助工具（不共享文件、不占端口、兼容 Windows 只读文件清理）。"""

from __future__ import annotations

import atexit
import functools
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _handle_remove_readonly(func, path, exc_info):  # type: ignore[no-untyped-def]
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except FileNotFoundError:
        pass  # 浏览器收尾时自己先删了它，正是要的结果


def rmtree_safe(path: Path, patience: float = 15.0) -> None:
    """删掉临时夹。浏览器刚退出时会晚一会儿才放开手上的文件，等它一阵；到时还占着的照样报错，漏关的句柄瞒不过去。"""
    end = time.monotonic() + patience
    while path.exists():
        try:
            return shutil.rmtree(path, onerror=_handle_remove_readonly)
        except OSError as exc:  # 正占着、正在删、夹里又冒出新文件，都是还没放手的样子
            if getattr(exc, "winerror", None) not in (5, 32, 145) or time.monotonic() > end:
                raise
            time.sleep(0.2)


def make_temp_dir(prefix: str = "xinyiju_test_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def own_settings(case: unittest.TestCase) -> Path:
    """给这条用例一个自己的设置夹。换地方接着办要在本机登记，不隔开就会写进跑测试的人自己的设置里。"""
    home = make_temp_dir("settings_")
    case.addCleanup(rmtree_safe, home)
    patcher = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(home)})
    patcher.start()
    case.addCleanup(patcher.stop)
    return home


_templates: dict[str, Path] = {}


def book_template(name: str, build: Callable[[Path], None]) -> Path:
    """一个进程只搭一次的模板目录，进程结束时删掉。只供整夹复制，不要直接打开。

    build 往给它的空目录里搭，交回以前要把书关干净（prepare_for_backup）；中途出错不登记，下次重搭。
    """
    if name not in _templates:
        root = make_temp_dir("tpl_")
        atexit.register(rmtree_safe, root)
        build(root)
        _templates[name] = root
    return _templates[name]


_render_memo = None
_png_memo: dict[tuple[bytes, int, int], bytes] = {}


def cache_page_rendering(case: unittest.TestCase) -> None:
    """让这条测试复用出图和 PNG 压缩的结果（输入完全相同才复用），结束时自动摘掉。

    只给不考出图本身的测试用：挂上以后同一页出两次必然一样，查不出出图不确定。
    """
    global _render_memo
    from xinyiju import page_images

    real_encode = page_images.encode_png_rgb
    if _render_memo is None:
        _render_memo = functools.lru_cache(maxsize=16)(page_images._render_page_bitmap)

    def encode(rgb: bytes, width: int, height: int) -> bytes:
        key = (hashlib.sha256(rgb).digest(), width, height)
        if key not in _png_memo:
            _png_memo[key] = real_encode(rgb, width, height)
        return _png_memo[key]

    for name, stand_in in (("_render_page_bitmap", _render_memo), ("encode_png_rgb", encode)):
        patcher = mock.patch.object(page_images, name, stand_in)
        patcher.start()
        case.addCleanup(patcher.stop)


def plain_segment(segment_id: str, text: str) -> dict:
    """只为存取流程用的一段合格段成果：一块照录原样成段。"""
    from xinyiju.models import BlockSourceRef
    from xinyiju.segment_body import SegmentBody

    return {
        "segment_id": segment_id,
        "role": "正文",
        **SegmentBody.from_block(BlockSourceRef("p1", 1, "b1"), text).to_content(),
        "belongs_to": [],
        "note_no": "",
        "retired": False,
        "derived_from": [],
    }
