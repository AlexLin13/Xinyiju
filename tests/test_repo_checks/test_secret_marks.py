"""钥匙和服务端编号：每种样式不带假标记的拦下、带的放行，普通字样不误伤。样本现拼，源码里不留整串。"""

from __future__ import annotations

import unittest

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.repo_checks import FAKE_MARK, check_repository, find_secrets

TAIL = "01Hk9XyZ" * 3
SAMPLES = (("AQ" + ".", "Ab8_-x" * 8), ("msg" + "batch_", TAIL), ("batch" + "_", TAIL), ("file" + "-", TAIL),
           ("batch" + "es/", "k3j9x0q2m7abcd"), ("fil" + "es/", "abc123xyz789"))
PLAIN = ("batch_size", "batch_size_changed_half_way", "file-selector-button", "file-input", "profiles/abc123def456",
         "files/figure-0001.png", "files/chapter0001.xhtml", "files/screenshots", "a/batches/results", "msg_off_7", "AQ.short")


class TestSecretMarks(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("marks_")
        self.addCleanup(rmtree_safe, self.root)

    def test_each_shape_is_stopped_unless_marked(self) -> None:
        for prefix, tail in SAMPLES:
            with self.subTest(prefix):
                real = prefix + tail
                self.assertEqual([found for _, found in find_secrets(f'x = "{real}"。')], [real])
                self.assertEqual(find_secrets(f'x = "{prefix}{FAKE_MARK}{tail}"'), [])

    def test_ordinary_words_are_left_alone(self) -> None:
        for text in PLAIN:
            with self.subTest(text):
                self.assertEqual(find_secrets(text), [])

    def test_shell_source_style_sheets_and_file_names_are_looked_at(self) -> None:
        real = "msg" + "batch_" + TAIL
        (self.root / "a.cs").write_text(f'var id = "{real}";\n', encoding="utf-8")
        (self.root / "b.css").write_text(f"/* {real} */\n", encoding="utf-8")
        (self.root / f"{real}.bin").write_bytes(b"\0")
        found = check_repository(self.root)
        self.assertEqual(sorted(v.rel_path for v in found), ["a.cs", "b.css", "（略）.bin"])
        self.assertNotIn(real, repr(found))


if __name__ == "__main__":
    unittest.main()
