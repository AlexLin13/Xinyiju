"""“关于新译局”的后台：about.json 是名字、版本和地址的唯一来源；全文只给登记过的两份，缺了照实说。页面好不好用在 test_about_browser。"""

from __future__ import annotations

import http.client
import json
import re
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from xinyiju import about, workbench

SITE = "https://example.invalid/somebody/Xinyiju"
TOLD = {"name": "新译局", "version": "1.0.0", "tag": "v1.0.0", "official": SITE, "source": f"{SITE}/tree/v1.0.0", "copyright": "2026 某人"}


class AboutCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("about_")
        self.addCleanup(rmtree_safe, self.root)

    def tell(self, told: object) -> None:
        file = self.root / "about.json"
        file.write_text(told if isinstance(told, str) else json.dumps(told, ensure_ascii=False), encoding="utf-8")
        patch = mock.patch.object(about, "FILE", file)
        patch.start()
        self.addCleanup(patch.stop)

    def live_in(self, root: Path) -> None:
        patch = mock.patch.object(about, "ROOT", root)
        patch.start()
        self.addCleanup(patch.stop)


class TestTheOneSource(AboutCase):
    def test_the_file_that_ships(self) -> None:
        told = json.loads(about.FILE.read_text(encoding="utf-8"))
        self.assertEqual(set(told), {"name", "version", "tag", "official", "source", "copyright"})
        self.assertEqual((told["name"], told["tag"]), ("新译局", f"v{told['version']}"))
        self.assertRegex(told["version"], r"^\d+\.\d+\.\d+$")
        if told["source"]:  # 写了就要指到这一版，不能只指首页
            self.assertIn(told["tag"], told["source"])
        self.assertEqual(about.facts()["problem"], "")

    def test_the_addresses_come_from_it_and_nowhere_else(self) -> None:
        self.tell(TOLD)
        got = about.facts()
        self.assertEqual((got["official"], got["download"], got["source"]), (SITE, f"{SITE}/releases", f"{SITE}/tree/v1.0.0"))
        page = (Path(workbench.__file__).parent / "workbench_about.js").read_text(encoding="utf-8")
        self.assertNotRegex(page, r"https?://|github")

    def test_an_address_that_is_not_one_counts_as_none(self) -> None:
        for bad in ("", "  ", "待定", "javascript:alert(1)", "http://example.invalid/x", "https://", "https://exam ple.invalid/x", "file:///x", 7, None):
            with self.subTest(bad):
                self.tell({**TOLD, "official": bad, "source": bad})
                got = about.facts()
                self.assertEqual((got["official"], got["download"], got["source"], got["problem"]), ("", "", "", ""))

    def test_a_broken_file_is_said_and_the_rest_still_comes(self) -> None:
        for bad in ("{", "[]", '"x"'):
            with self.subTest(bad):
                self.tell(bad)
                got = about.facts()
                self.assertIn("about.json 读不出来", got["problem"])
                self.assertEqual((got["name"], got["version"], got["official"], len(got["texts"])), ("新译局", "", "", 3))


class TestTheTexts(AboutCase):
    def test_from_source_and_from_the_package(self) -> None:
        """从源码运行看仓库里的，程序包看最外层的；记事本用的 BOM 和换行不带到页面上。"""
        repo = self.root / "repo"
        (repo / "docs" / "许可").mkdir(parents=True)
        (repo / "LICENSE").write_text("the licence\n", encoding="utf-8")
        (repo / "docs" / "许可" / "附加许可.txt").write_text("附加\n", encoding="utf-8")
        (repo / "docs" / "许可" / "第三方清单.txt").write_text("清单\n", encoding="utf-8")
        self.live_in(repo)
        self.assertEqual([about.text(x)["text"] for x in about.TEXTS], ["the licence\n", "附加\n", "清单\n"])
        self.assertEqual([x["where"] for x in about.facts()["texts"]], ["源码根目录下的 LICENSE", "源码根目录下的 docs/许可/附加许可.txt", "源码根目录下的 docs/许可/第三方清单.txt"])
        pack = self.root / "包"
        for folder in ("程序", "运行环境", "第三方许可"):
            (pack / folder).mkdir(parents=True)
        (pack / "运行环境" / "python.exe").write_bytes(b"")
        (pack / "LICENSE.txt").write_bytes("\ufeffone\r\ntwo\r\n".encode("utf-8"))
        (pack / "附加许可.txt").write_text("包里的附加", encoding="utf-8")
        (pack / "第三方许可" / "第三方清单.txt").write_text("包里的清单", encoding="utf-8")
        self.live_in(pack / "程序")
        self.assertEqual([about.text(x)["text"] for x in about.TEXTS], ["one\ntwo\n", "包里的附加", "包里的清单"])

    def test_a_missing_text_is_said(self) -> None:
        self.live_in(self.root / "空的")
        for which in about.TEXTS:
            got = about.text(which)
            self.assertEqual(got["text"], "")
            self.assertIn("没有找到这份文件", got["why"])
        (self.root / "空的").mkdir()
        (self.root / "空的" / "LICENSE").write_text(" \n", encoding="utf-8")
        self.assertIn("是空的", about.text("license")["why"])
        with mock.patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertIn("读不出来", about.text("license")["why"])

    def test_the_repository_has_both(self) -> None:
        for _, _, kept in about.TEXTS.values():
            self.assertTrue((REPO_ROOT / kept).is_file(), kept)


class TestOverTheWire(AboutCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = workbench.Server(workbench.Desk(workbench.Shelf(self.root / "书架")))
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path: str, known: bool = True) -> tuple[int, dict, dict]:
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            link.request("GET", path, headers={"Cookie": f"{self.server.cookie}={self.server.pass_key}"} if known else {})
            reply = link.getresponse()
            return reply.status, json.loads(reply.read()), dict(reply.getheaders())
        finally:
            link.close()

    def test_only_the_registered_names(self) -> None:
        (self.root / "repo").mkdir()
        (self.root / "repo" / "LICENSE").write_text("the licence", encoding="utf-8")
        self.live_in(self.root / "repo")
        self.assertEqual(self.get("/about")[1]["texts"][0]["id"], "license")
        self.assertEqual(self.get("/about/text?id=license")[1]["text"], "the licence")
        self.assertEqual(self.get("/about/text?id=third")[0], 200)  # 登记过、文件不在：照实说，不算出错
        for bad in ("", "LICENSE", "about.json", "../src/xinyiju/about.py", "docs/许可/第三方清单.txt", "C:" + "\\Windows\\win.ini", "license\x00"):
            with self.subTest(bad):
                status, got, _ = self.get(f"/about/text?id={quote(bad)}")
                self.assertEqual((status, set(got) & {"text"}), (404, set()))
        self.assertEqual(self.get("/about/LICENSE")[0], 404)

    def test_strangers_get_nothing_and_no_page_tells_where_it_came_from(self) -> None:
        for path in ("/about", "/about/text?id=license"):
            self.assertEqual(self.get(path, known=False)[0], 403)
        heads = self.get("/about")[2]
        self.assertEqual(heads["Referrer-Policy"], "no-referrer")
        self.assertIn("default-src 'none'", heads["Content-Security-Policy"])

    def test_it_answers_when_the_shelf_cannot_be_opened(self) -> None:
        self.server.desk.shelf = workbench.Shelf(self.root / "搬走了", known=True)
        self.assertTrue(self.get("/shelf")[1]["reselect"])
        self.assertEqual(self.get("/about")[0], 200)


class TestTheWords(unittest.TestCase):
    def test_what_a_free_licence_has_to_say_on_screen(self) -> None:
        """AGPLv3 第 0、5 条说的交互界面告知：版权、无担保、可依本许可再分发、怎样看全文。来历那几段一字不差。"""
        page = (Path(workbench.__file__).parent / "workbench_about.js").read_text(encoding="utf-8")
        for words in ("版权 ©", "不附带任何担保", "GNU Affero General Public License 第 3 版", "仅第 3 版（AGPL-3.0-only）", "再分发", "以许可全文为准",
                      "新译局最初的灵感，来自一段曾在推特上流传的论文阅读提示词。我们想把这个念头往前推一步，让读者能读完一本外文书，随时翻回原页，亲手改好自己的译本。",
                      "我们把新译局的源码公开，欢迎你研究它、修改它、把它带到更多语言里。也希望后来的人，能从你的版本里接着做下去。",
                      "官方版可免费下载。使用自己的模型服务时，服务商可能另行收费。"):
            self.assertIn(words, page)
        html = (Path(workbench.__file__).parent / "workbench.html").read_text(encoding="utf-8")
        self.assertTrue(re.search(r'<button type="button"[^>]*data-go="about">免费开源 · 官方下载与源码</button>', html))


if __name__ == "__main__":
    unittest.main()
