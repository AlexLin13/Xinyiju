"""挑刺：程序升级、换了运行库以后，先前办完的、断在半路的书还续得了。五页主例，真页图，合起来约十秒。"""

from __future__ import annotations

import unittest
import zlib
from dataclasses import asdict
from types import SimpleNamespace
from unittest import mock

from tests import helpers
from tests.e_publish_books import FIVE, open_translated, publish
from tests.r_books import FiveCase
from xinyiju import e_publish, page_images, r_edit, r_make

ADDED_SINCE = {"zoom_min_side_ratio"}  # 造旧书那时的 PageImageConfig 里没有的


class Killed(BaseException):
    """模拟强关。"""


def killed_at(point: str):
    def hook(now: str) -> None:
        if now == point:
            raise Killed
    return hook


class TestTheNextUpgrade(FiveCase):
    def test_a_half_made_web_whose_basis_moved_has_a_way_out(self) -> None:
        """网页格式号加一以后，断在暂存的那一次续不了；读者明确说另出一版，要出得来。"""
        store = open_translated(self, FIVE)
        with self.assertRaises(Killed):
            publish(store, fault_hook=killed_at("web_staged"))
        store = self.reopen(store)
        with mock.patch.multiple(e_publish, WEB_FORMAT=100):
            self.assertEqual(publish(store).web_version, "v0001")

    def test_the_same_picture_packed_by_another_zlib_is_the_same_picture(self) -> None:
        """换一版 Python，zlib 压出来的字节就可能不同，画面一点没变：老书照样改得了、出得了。"""
        store = open_translated(self, FIVE, published=True)
        r_edit.edit(store, [self.look(store, next(iter(self.seen(store))), "改了一句。")])
        packed = {k: getattr(zlib, k) for k in ("crc32", "decompress")} | {"compress": lambda data, level=9: zlib.compress(data, 6)}
        with mock.patch.dict(page_images._expected, clear=True), mock.patch.dict(page_images._matched, clear=True), mock.patch.dict(helpers._png_memo, clear=True), \
                mock.patch.object(page_images, "zlib", SimpleNamespace(**packed)):
            self.assertEqual(r_make.make(store).web_version, "v0002")


if __name__ == "__main__":
    unittest.main()
