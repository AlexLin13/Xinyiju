"""推送以前的扫描：自编的假词表、临时小仓。命中要拦下，输出里不带词和那一行；远端上已有的不重复报。"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import unittest
import zipfile
from unittest import mock

from scripts import scan_private
from tests.helpers import make_temp_dir, rmtree_safe

LIST = "# 假词表\n\nqqalpha\n词:Zed\n正则:wq[0-9]{3}\n"


class ScanCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("scan_")
        self.addCleanup(rmtree_safe, self.tmp)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.words = self.tmp / "词表.txt"
        self.words.write_text(LIST, encoding="utf-8")
        self.repo = self.tmp / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo), at=self.tmp)
        self.commit("开头", {"a.txt": "平常的字\n"})

    def git(self, *args: str, at=None) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=at or self.repo,
                              check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def commit(self, message: str, files: dict[str, str] | None = None) -> None:
        for name, text in (files or {}).items():
            (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def published(self) -> None:
        """当作现在这些已经在远端上了。"""
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def scan(self, *refs: str) -> tuple[int, str]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = scan_private.main(["--repo", str(self.repo), "--words", str(self.words), *refs])
        return code, out.getvalue()

    def clean_output(self, said: str) -> None:
        for never in ("qqalpha", "zed", "wq123", "那一行", str(self.tmp).lower()):
            self.assertNotIn(never, said.lower())


class TestScanPrivate(ScanCase):
    def test_body_name_message_and_tag_are_each_stopped(self) -> None:
        self.published()
        self.assertEqual(self.scan()[0], 0)
        self.commit("正文", {"b.txt": "一\n那一行 QQAlpha\n"})
        self.commit("名字", {"qqalpha.txt": "x\n"})
        self.commit("说明里有 wq123")
        self.git("tag", "-a", "v1", "-m", "给 Zed 的版本")
        code, said = self.scan()
        self.assertEqual(code, 1, said)
        for words in ("（b.txt） 第 2 行：对上词表第 3 行", "个文件的名字：对上词表第 3 行", "对上词表第 5 行", "标签对象"):
            self.assertIn(words, said)
        self.clean_output(said)

    def test_three_letters_in_machine_code_are_chance_but_a_path_is_not(self) -> None:
        """程序文件：短词夹在乱码里不算；写在路径、版本信息里的算，两种编码都一样；长词在乱码里也算。"""
        words, junk = scan_private.load(self.words), b"\x00\x01\xff\x02"
        self.assertEqual(scan_private.look(words, junk + b"zed" + junk, "甲"), [])
        self.assertEqual(scan_private.look(words, junk + b"$Zed" + junk, "甲"), [])
        self.assertTrue(scan_private.look(words, junk + b"C:" + rb"\Users\Zed\x" + junk, "甲"))
        self.assertTrue(scan_private.look(words, junk + "Made by Zed\0".encode("utf-16-le") + junk, "甲"))
        self.assertTrue(scan_private.look(words, junk + b"qqalpha" + junk, "甲"))
        self.assertTrue(scan_private.look(words, b"zed", "甲"))  # 不是程序文件的照旧

    def test_a_text_inside_a_zip_is_judged_by_itself(self) -> None:
        """压缩包自己带空字节，里头的普通文本不沾光：短词照旧算；同一包里的机器码照旧只认读得通的地方。"""
        (self.tmp / "短词.txt").write_text("xyz\n", encoding="utf-8")
        words, junk = scan_private.load(self.tmp / "短词.txt"), b"\x00\x01\xff\x02"

        def packed(*members: tuple[str, bytes]) -> bytes:
            with zipfile.ZipFile(out := io.BytesIO(), "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in members:
                    z.writestr(name, data)
            return out.getvalue()

        for text in (b"xyz", b"abc xyz def"):
            with self.subTest(text=text):
                self.assertEqual(scan_private.look(words, text, "裸"), ["裸 第 1 行：对上词表第 1 行"])
                self.assertEqual(scan_private.look(words, packed(("sample.txt", text)), "包"), ["包（包里第 1 件） 第 1 行：对上词表第 1 行"])
        self.assertEqual(scan_private.look(words, packed(("xyz", b"-")), "包"), ["包（包里第 1 件的名字） 第 1 行：对上词表第 1 行"])
        mixed = packed(("a.txt", b"xyz"), ("b.dll", junk + b"xyz" + junk), ("c.dll", junk + rb"\home\xyz\code" + junk), ("d.dll", junk + "Made by xyz\0".encode("utf-16-le") + junk))
        found = scan_private.look(words, mixed, "包")
        self.assertEqual([n for n in range(1, 5) if any(f"包里第 {n} 件" in x for x in found)], [1, 3, 4])
        self.assertEqual(scan_private.look(words, junk + b"xyz" + junk, "裸"), [])

    def test_whole_word_does_not_catch_part_of_a_word(self) -> None:
        self.published()
        self.commit("平常", {"c.txt": "Zedekiah amazed wq12\n"})
        self.assertEqual(self.scan()[0], 0)
        self.commit("整词", {"c.txt": "给zed看\n"})
        code, said = self.scan()
        self.assertEqual(code, 1, said)
        self.assertIn("对上词表第 4 行", said)

    def test_only_what_is_about_to_go_out(self) -> None:
        self.commit("早有的 qqalpha", {"old.txt": "qqalpha\n"})
        self.published()
        self.commit("新的", {"new.txt": "干净\n"})
        code, said = self.scan()
        self.assertEqual(code, 0, said)
        self.commit("先加", {"gone.txt": "qqalpha，和线上那份不是同一份\n"})
        (self.repo / "gone.txt").unlink()
        self.commit("后删")
        code, said = self.scan()
        self.assertEqual(code, 1, said)
        self.assertIn("（gone.txt） 第 1 行", said)
        self.assertNotIn("old.txt", said)
        self.clean_output(said)

    def test_a_key_added_and_removed_again_is_still_seen(self) -> None:
        self.published()
        key = "msg" + "batch_" + "01Hk9XyZ" * 3
        self.commit("加", {"k.txt": key + "\n"})
        (self.repo / "k.txt").unlink()
        self.commit("删")
        code, said = self.scan()
        self.assertEqual(code, 1, said)
        self.assertNotIn(key, said)

    def test_no_list_empty_list_and_unreadable_list_do_not_pass(self) -> None:
        for content, words in ((None, "没有找到私人词表，这一步没有做"), (b"# x\n\n", "空的"), (b"\xff\xfe\x00", "读不出来"),
                               (b"qqalpha\n" + "正则:wq(123".encode(), "第 2 行的正则写错了"), ("词:".encode(), "第 1 行")):
            with self.subTest(words):
                self.words.unlink(missing_ok=True)
                if content is not None:
                    self.words.write_bytes(content)
                code, said = self.scan()
                self.assertEqual(code, 2, said)
                self.assertIn(words, said)
                self.clean_output(said)


if __name__ == "__main__":
    unittest.main()
