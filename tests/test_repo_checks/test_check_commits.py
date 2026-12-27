"""文书里的提交号对得上仓库：写错一个要指得出来。用临时小仓，不碰本机的 git 设置。"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import unittest
from unittest import mock

from scripts import check_commits
from tests.helpers import make_temp_dir, rmtree_safe


class TestCheckCommits(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("commits_")
        self.addCleanup(rmtree_safe, self.tmp)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.tmp / "repo"
        self.git("init", "-q", str(self.repo), at=self.tmp)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "一")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args: str, at=None) -> str:
        return subprocess.run(["git", *args], cwd=at or self.repo, check=True, capture_output=True,
                              encoding="utf-8").stdout.strip()

    def check(self, text: str) -> tuple[int, str]:
        document = self.tmp / "文书.md"
        document.write_text(text, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = check_commits.main(["--repo", str(self.repo), str(document)])
        return code, out.getvalue()

    def test_a_wrong_id_is_pointed_out(self) -> None:
        right = f"基线提交 `{self.head[:7]}`，全写是 {self.head}。\n日期 20261227，共 1234567 字。\n"
        code, said = self.check(right)
        self.assertEqual(code, 0, said)
        wrong = self.head[:6] + ("0" if self.head[6] != "0" else "1")
        code, said = self.check(right + f"冻结在提交 {wrong}。\n")
        self.assertEqual(code, 1, said)
        self.assertIn(f":3 查不到这个提交：{wrong}", said)

    def test_digits_only_count_when_the_line_says_commit(self) -> None:
        self.assertEqual(check_commits.cited("提交 1234567\n花了 7654321 字"), [(1, "1234567")])


if __name__ == "__main__":
    unittest.main()
