"""每分钟额度很小的账户办一本 60 页的合成书：从委托一路到正式报价，一次 429 都不该撞上。

真命令、真报文、真回环；额度窗口缩成几秒（不是一分钟），默认几件齐发。内容是仿的，只证明节奏。
"""

from __future__ import annotations

import unittest

from tests import f_book_runs as f
from tests.h_long_book import make
from tests.test_integration.test_api_book import ApiBookCase

PAGES = 60
QUOTA = {"requests": 40, "tokens": 120_000, "window": 2.0}
TIGHT = {"requests": 8, "tokens": 120_000, "window": 15.0}  # 先紧一窗：机器快慢都得等一回


class TestSmallQuota(ApiBookCase):
    book = make(PAGES)

    def test_sixty_pages_to_the_quote_without_a_single_429(self) -> None:
        self.service.quota = QUOTA
        folder = self.shelf / "长"
        self.tell("委托", self.pdf, folder, "--型号", self.ref["甲家"], "--上限", "100M", "--试读", 1, "--批处理", "都即时", code=7)
        begun = len(self.heard)

        def loosen(_request) -> None:  # 第九件到了，就是等过了；往下照平常的
            if len(self.heard) - begun == 9:
                self.service.quota, self.service._window = QUOTA, 0.0

        self.trouble = loosen
        self.service.quota, self.service._window = TIGHT, 0.0
        self.confirm(folder, "开工单", "--上限", "100M", code=7)
        self.assertIn("正式报价", self.tell("报价", folder, code=0))
        self.assertEqual(self.service.limited, 0)
        self.assertEqual(f.rows(folder, "SELECT COUNT(*) FROM send_attempts WHERE outcome = 'uncertain'"), [(0,)])
        waited = f.rows(folder, "SELECT COUNT(*) FROM order_events WHERE event_type = 'rate_wait'")[0][0]
        self.assertGreater(waited, 0)  # 额度确实紧过：是等过来的，不是本来就够


if __name__ == "__main__":
    unittest.main()
