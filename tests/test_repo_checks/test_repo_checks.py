"""仓库自查，和测试报告怎样说对错、超时。"""

from __future__ import annotations

import subprocess
import sys
import unittest

from scripts.run_tests import SingleTestOutcome, format_report_markdown
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju.repo_checks import check_repository


class TestRepoChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("repo_check_")
        self.addCleanup(rmtree_safe, self.tmp_root)

    def test_current_repository_passes_rule3_and_rule4(self) -> None:
        """扫描当前产品仓库本身应零违规。"""
        violations = check_repository(REPO_ROOT)
        self.assertEqual(violations, [], f"当前仓库存在违规：{violations}")

    def test_detects_local_path_and_missing_status_and_broken_link_and_key(self) -> None:
        """往传入目录故意放本机路径、缺状态句、断链/坏图/仓外链、.env与假接口/钥匙、私人书，都能查出且不误报合法写法。"""
        # 1. 合法文档（包含带标题合法链接、行内反引号示例链接，均不得误报）
        (self.tmp_root / "target.md").write_text(
            "# 目标文档\n\n> 状态：现行。被链接文档。\n", encoding="utf-8"
        )
        (self.tmp_root / "good.md").write_text(
            '# 正常文档\n\n> 状态：现行。见 [目标](target.md "标题说明")，反引号示例 `[假](nonexistent.md)` 不应误报。\n',
            encoding="utf-8",
        )
        # 2. 缺状态句的文档 + 断链 + 损坏图片链接 + 仓外相对路径逃逸
        (self.tmp_root / "no_status.md").write_text(
            "# 忘了写状态的文档\n\n正文缺状态。[断链](not_exists.md) ![缺图](missing.png) [越界](../../outside.md)。\n",
            encoding="utf-8",
        )
        # 3. 缺一级标题的 Markdown 文档
        (self.tmp_root / "no_heading.md").write_text("没有标题也没有状态句\n", encoding="utf-8")
        # 4. 含本机绝对路径与疑似真接口/钥匙的文件（运行时动态拼接，不在仓库源码里留字面量）
        bad_local_path = chr(68) + ":" + chr(92) + "MySecretFolder" + chr(92) + "book.txt"
        bad_endpoint = "https://" + "api." + "openai.com" + "/v1/chat/completions"
        bad_key = "sk" + "-" + "1234567890abcdefghij123456"
        (self.tmp_root / "bad_code.py").write_text(
            f'PATH = "{bad_local_path}"\nURL = "{bad_endpoint}"\nKEY = "{bad_key}"\n',
            encoding="utf-8",
        )
        # 5. .env 本地环境密钥文件
        (self.tmp_root / ".env").write_text(f"API_SECRET={bad_key}\n", encoding="utf-8")
        # 6. 私人书 PDF 文件
        (self.tmp_root / "private_book.pdf").write_bytes(b"%PDF-1.4 dummy")

        # 7. 官方地址只准写在真连接自己的文件里；别处写它、它里面写别家，都算违规
        own = "api." + "deepseek.com"
        (self.tmp_root / "src" / "xinyiju").mkdir(parents=True)
        (self.tmp_root / "src" / "xinyiju" / "deepseek.py").write_text(f'HOST = "{own}"\n', encoding="utf-8")
        self.assertEqual([v for v in check_repository(self.tmp_root) if v.rel_path.endswith("deepseek.py")], [])
        (self.tmp_root / "src" / "xinyiju" / "deepseek.py").write_text(f'HOST = "{bad_endpoint}"\n', encoding="utf-8")
        (self.tmp_root / "elsewhere.py").write_text(f'HOST = "{own}"\n', encoding="utf-8")
        found = {v.rel_path for v in check_repository(self.tmp_root) if v.rule == "rule3_real_endpoint_or_key"}
        self.assertLessEqual({"src/xinyiju/deepseek.py", "elsewhere.py"}, found)

        violations = check_repository(self.tmp_root)
        rules_hit = {v.rule for v in violations}
        self.assertIn("rule4_missing_status", rules_hit)
        self.assertIn("rule3_broken_link", rules_hit)
        self.assertIn("rule3_local_path", rules_hit)
        self.assertIn("rule3_real_endpoint_or_key", rules_hit)
        self.assertIn("rule3_private_book", rules_hit)

        # 核实合法文档 good.md 与 target.md 零误报
        violated_files = {v.rel_path for v in violations}
        self.assertNotIn("good.md", violated_files)
        self.assertNotIn("target.md", violated_files)
        self.assertIn(".env", violated_files)
        self.assertIn("no_heading.md", violated_files)
        broken_msgs = [v.message for v in violations if v.rule == "rule3_broken_link"]
        self.assertTrue(any("missing.png" in m for m in broken_msgs))
        self.assertTrue(any("outside.md" in m for m in broken_msgs))

        # CLI 传入违规目录也必须返回非 0 并打印违规说明
        cli = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "check_repo.py"), str(self.tmp_root)],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(cli.returncode, 1)
        self.assertIn("rule3_local_path", cli.stdout)
        self.assertIn("rule4_missing_status", cli.stdout)

    def test_timing_report_warns_over_limit_and_lists_slowest_10(self) -> None:
        """全部通过而总用时超了报警线：仍判通过，写明超时，列出最慢 10 项。"""
        outcomes = [
            SingleTestOutcome(test_id=f"case_{i}", passed=True, duration_seconds=float(i))
            for i in range(1, 13)
        ]
        md = format_report_markdown(
            label="快检超限演练",
            order_mode="random",
            seed=123,
            workers=4,
            limit_seconds=10.0,
            total_wall_seconds=12.5,
            outcomes=outcomes,
        )
        self.assertIn("结果：**通过**", md)
        self.assertIn("超过报警线", md)
        self.assertIn("case_12", md)
        self.assertIn("case_3", md)
        self.assertNotIn("case_2", md)  # 只列最慢 10 项（12 到 3）

    def test_detects_unc_tilde_paths_and_extensionless_files(self) -> None:
        """能查出 UNC 路径、~/ 开头路径以及没有扩展名的文本文件里的违规内容。"""
        bs = chr(92)
        unc_path = bs + bs + "WorkStation01" + bs + "SharedDocs" + bs + "draft.txt"
        tilde_path = "~" + "/" + "Documents" + "/" + "private_notes.md"
        win_path = chr(67) + ":" + bs + "Users" + bs + "tester" + bs + "book.txt"

        (self.tmp_root / "unc_sample.py").write_text(
            f'UNC = "{unc_path}"\n', encoding="utf-8"
        )
        (self.tmp_root / "tilde_sample.txt").write_text(
            f"path={tilde_path}\n", encoding="utf-8"
        )
        # 没有扩展名的文本文件
        (self.tmp_root / "NOTES").write_text(
            f"local={win_path}\n", encoding="utf-8"
        )
        # 没有扩展名的二进制文件（含 NUL 字节）不应崩溃也不应误报
        (self.tmp_root / "BINFILE").write_bytes(b"\x00\x01\x02binary_blob\x00")

        violations = check_repository(self.tmp_root)
        local_path_files = {v.rel_path for v in violations if v.rule == "rule3_local_path"}
        self.assertIn("unc_sample.py", local_path_files)
        self.assertIn("tilde_sample.txt", local_path_files)
        self.assertIn("NOTES", local_path_files)
        self.assertNotIn("BINFILE", local_path_files)

    def test_public_five_page_pdf_allowlist_rules(self) -> None:
        """5 页公版测试 PDF：在 tests/fixtures/ 下改名仍过，改 1 字节或放到别处一律拦下。"""
        real_pdf = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
        self.assertTrue(real_pdf.exists())
        pdf_bytes = real_pdf.read_bytes()

        # 1. 原内容放到 tests/fixtures/ 下改名 -> 放行
        renamed_dir = self.tmp_root / "case_renamed"
        renamed_path = renamed_dir / "tests" / "fixtures" / "nested" / "renamed_public.pdf"
        renamed_path.parent.mkdir(parents=True, exist_ok=True)
        renamed_path.write_bytes(pdf_bytes)
        v_renamed = check_repository(renamed_dir)
        self.assertEqual(v_renamed, [], f"改名同校验值 PDF 应当放行：{v_renamed}")

        # 2. 改 1 个字节仍在 tests/fixtures/ 下 -> 拦下
        modified_dir = self.tmp_root / "case_modified"
        modified_path = modified_dir / "tests" / "fixtures" / "modified.pdf"
        modified_path.parent.mkdir(parents=True, exist_ok=True)
        flipped = bytearray(pdf_bytes)
        flipped[-1] ^= 0x01
        modified_path.write_bytes(bytes(flipped))
        v_mod = check_repository(modified_dir)
        self.assertEqual([v.rule for v in v_mod], ["rule3_private_book"])

        # 3. 完整原字节放到 tests/fixtures/ 之外 -> 拦下
        elsewhere_dir = self.tmp_root / "case_elsewhere"
        elsewhere_path = elsewhere_dir / "docs" / "薄线_五页.pdf"
        elsewhere_path.parent.mkdir(parents=True, exist_ok=True)
        elsewhere_path.write_bytes(pdf_bytes)
        v_else = check_repository(elsewhere_dir)
        self.assertEqual([v.rule for v in v_else], ["rule3_private_book"])


if __name__ == "__main__":
    unittest.main()
