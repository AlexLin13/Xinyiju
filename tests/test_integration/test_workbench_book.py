"""工作台亲手办一本：慢回时停、换一个工作台接着办到网页，和命令行、书外收件记录对得上。

真起子进程敲真命令，用默认回件册。独占的只有自己的临时书架和收件夹（改了本进程的用户主目录变量）；
独有的检错是“关掉工作台不断活、重开从书里认回”，别处的命令测试没有工作台这一头。预计 15 秒左右。
"""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import f_book_runs as f
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import workbench
from xinyiju.fake_book import default_ledger_path


def until(check, seconds: float = 90):
    """等到 check() 有了结果；等不到就报最后看到的。"""
    end = time.time() + seconds
    while not (got := check()):
        if time.time() > end:
            raise AssertionError("等不到")
        time.sleep(0.1)
    return got


class TestOneBookByHand(unittest.TestCase):
    def test_slow_stop_reopen_and_finish(self) -> None:
        root = make_temp_dir("bench_book_")
        self.addCleanup(rmtree_safe, root)
        patcher = mock.patch.dict(os.environ, {"USERPROFILE": str(root / "家"), "HOME": str(root / "家")})
        patcher.start()
        self.addCleanup(patcher.stop)
        shelf, name = root / "书 架", "薄线"
        book = shelf / name
        first = workbench.Desk(workbench.Shelf(shelf))
        self.addCleanup(lambda: [j.process.kill() for desk in (first, second) for jobs in desk.jobs.values()
                                 for j in jobs if j.running])
        second = workbench.Desk(workbench.Shelf(shelf))
        first.do({"action": "open", "staged": False, "sample": "s1", "title": "薄线 集", "folder": name, "slow": 1})

        # 有一件在外、慢慢等着的时候提停止：马上记下，在外那件照收，之后一件不发
        def one_out():
            seen = first.look(name)
            return seen["exists"] and seen["working"] and "在途 1 件" in seen["sent"] and seen
        until(one_out)
        # 换一个工作台来停：头一个的记忆它没有，只看得到书夹
        seen = second.look(name)
        self.assertTrue(seen["working"])
        self.assertEqual((seen["can"]["go_on"], seen["can"]["stop"], seen["jobs"]), (False, True, []))
        second.do({"action": "stop", "book": name})
        until(lambda: second.look(name)["halted"], 20)
        until(lambda: not second.still_working() and not first.still_working())
        seen = second.look(name)
        self.assertEqual([j["code"] for j in seen["jobs"]], [0], seen["jobs"])
        self.assertIn("可以整个文件夹拷走", seen["jobs"][0]["said"])
        self.assertEqual(first.look(name)["jobs"][0]["code"], 3)
        ledger = Path(default_ledger_path(f.rows(book, "SELECT book_id FROM book_meta")[0][0]))
        self.assertTrue(ledger.is_relative_to(root))
        count = len(f.received(ledger))
        self.assertTrue(0 < count < 35)
        f.assert_all_settled(self, book, ledger, count)
        time.sleep(1.2)
        self.assertEqual(len(f.received(ledger)), count)

        # 界面和命令行说的是同一份
        code, said = f.command("进度", book)
        self.assertEqual(code, 0, said)
        for words in (f"发出 {count} 次，都收清了", f"账上：{count * 10}（", "停着，原因：你停止了发送", f"办到哪一步：{seen['stage']}"):
            self.assertIn(words, said)
        self.assertEqual((seen["money"]["settled_micros"], seen["money"]["reserved_micros"]), (count * 10, 0))
        self.assertEqual(seen["sent"], f"发出 {count} 次，都收清了")

        # 重开接着办，一直到网页；已办的不重发
        second.do({"action": "go_on", "book": name})
        until(lambda: not second.still_working())
        seen = second.look(name)
        self.assertEqual((seen["stage"], seen["jobs"][-1]["code"]), ("办完了", 0), seen["jobs"])
        requests = f.received(ledger)
        self.assertEqual((len(requests), len({r["attempt_id"] for r in requests})), (35, 35))
        entry = book / "web" / "v0001" / "index.html"
        self.assertEqual(seen["web"]["entry"], str(entry))
        self.assertIn(str(entry), f.command("进度", book)[1])
        self.assertEqual(second.page_image(name, 3), (entry.parent / "pages" / "page-0003.png").read_bytes())
        with self.assertRaises(workbench.Refused):
            second.page_image(name, 6)
        with mock.patch.dict(workbench.os.environ, {"BONFIRE_ROOT": ""}), mock.patch.object(workbench.webbrowser, "open") as opened:
            second.do({"action": "read", "book": name})
        self.assertEqual(opened.call_args.args, (entry.as_uri(),))


if __name__ == "__main__":
    unittest.main()
