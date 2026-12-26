"""挑刺：真连接的书在钱上的几处。全用假钥匙、假传输，不联网。"""

from __future__ import annotations

import shutil
import unittest

from tests.test_dispatch.test_real_connection import GOOD, RealCase
from tests.test_integration import test_real_book
from tests.x_deepseek import FAKE_KEY, FakeWire, connector, reply
from xinyiju.resume import BookRunner


class TestACopyIsNotTheSameTask(test_real_book.TestRealBook):
    test_any_pdf_to_the_web_like_the_fake_one = None
    test_the_bench_hands_the_key_through_a_pipe_only = None

    def test_the_copy_does_not_spend_the_same_permission_again(self) -> None:
        """整夹复制一份，原处还在：两份各拿着同一份授权，各自发、各自记账，合起来花得比准许的多。"""
        book, copy = self.shelf / "原书", self.root / "别处的拷贝"
        self.key = None
        self.tell("委托", self.pdf, book, "--连接", "deepseek", "--上限", "0.5", "--试读", 1, code=3)
        shutil.copytree(book, copy)
        self.key = FAKE_KEY
        self.tell("继续", book, code=7)
        sent = len(self.wire.sent)
        try:
            self.tell("继续", copy, code=7)
        except AssertionError:
            pass  # 停下说明的，退出码不会是 7
        self.assertEqual(len(self.wire.sent), sent, "拷贝没有再问读者，就照原来的授权又发了一遍")


class TestBrokenCeilingStaysBroken(RealCase):
    def test_reopening_does_not_trust_the_ceiling_again(self) -> None:
        """有一件的用量超过了占额的最高数，算钱的办法已经靠不住：说好先不再发，换个进程点继续也不该又发出去。"""
        wire = FakeWire(reply(GOOD, prompt=900_000, output=20), answer=lambda _: reply(GOOD))
        store = self.book()
        disp = self.dispatcher(store, connector(wire))
        self.order(disp)
        self.order(disp, "tl_2")
        BookRunner(disp).run_until_idle()
        self.assertEqual((len(wire.sent), store.get_book_meta()["run_state"]), (1, "paused"))
        disp.close()
        again = self.dispatcher(store, connector(wire))  # 换一个进程，连接是新的
        again.resume_book()
        BookRunner(again).run_until_idle()
        self.assertEqual(len(wire.sent), 1)


if __name__ == "__main__":
    unittest.main()
