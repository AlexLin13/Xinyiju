"""独立环境整条走一遍：真打包、真开窗口。平时那一套和两套独立的同时开着，谁也看不见谁；分到浏览器禁用的端口照样开得起来。

全在临时夹里，不办书。只停自己起的进程。约 40 秒。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.test_integration import test_desktop_shell as shell

# 放进包里那个 Python 的开机小文件：头几次分到的端口照环境变量说的报。真占的是别的端口，不和别的测试抢。
_PORTS = """
import os, socketserver
left = [int(x) for x in os.environ.get("TEST_PORTS", "").split(",") if x]
real = socketserver.TCPServer.server_bind
def bind(server):
    real(server)
    if left:
        server.server_address = ("127.0.0.1", left.pop(0))
socketserver.TCPServer.server_bind = bind
"""


class TestApart(shell.ShellCase):
    def setUp(self) -> None:
        super().setUp()
        site = self.app / "运行环境" / "Lib" / "site-packages"
        (site / "sitecustomize.py").write_text(_PORTS, encoding="utf-8")
        self.env["TEST_PORTS"] = "1720,6000"

    def box(self, process: subprocess.Popen) -> str:
        """弹出来的那一句话；看完点掉。"""
        hwnd = shell.until(lambda: next((h for h in shell.windows_of(process.pid) if shell.text_of(h) == "新译局没有打开"), None), 30, "说明")
        words: list[str] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def each(child, _):
            words.append(shell.text_of(child))
            return True

        def read() -> list[str]:
            words.clear()
            ctypes.windll.user32.EnumChildWindows(ctypes.c_void_p(hwnd), each, 0)
            return words if any(len(x) > 6 for x in words) else []  # 钮比字先建好，光有钮不算

        shell.until(read, 20, "说明里的字")
        shell.post(hwnd, 0x0010)  # WM_CLOSE
        self.assertEqual(process.wait(20), 2)
        return "\n".join(words)

    def quit(self, process: subprocess.Popen | None, home: Path) -> None:
        self.pipe("quit", home)
        if process is not None:
            self.assertEqual(process.wait(60), 0)

    def test_leaving_waits_for_the_page_to_keep_its_draft_but_not_for_ever(self) -> None:
        """页面用替身：头一回慢半秒才存，退出要等它真落盘；第二回永远不回话，照样退得掉。"""
        folder = self.root / "独立 甲"
        home, kept = folder / "设置", folder / "设置" / "上次书库.json"
        slow = ("new Promise((r) => setTimeout(r, 500)).then(() => fetch('/do', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Workbench': '1'},"
                " body: JSON.stringify({action: 'switch_shelf', keep: true})}))")
        for n, (keep, words) in enumerate(((slow, "页面说草稿存过了"), ("new Promise(() => 0)", "页面没有回话，不再等")), 1):
            app = self.launch("--独立", str(folder))
            shell.until(lambda: self.log(home).count("页面已打开 /") == n, 40, "开好")
            page = self.page(home)
            page.wait("document.querySelector('[data-k=shelf-place]')")
            page.run(f"window.keepDraft = () => {keep}; window.chrome.webview.postMessage('kept'); 1")  # 冒充的回声不算
            self.assertEqual(kept.is_file(), n == 2)
            self.quit(app, home)
            self.assertIn(words, self.log(home))
            self.assertTrue(kept.is_file())

    def test_a_system_wide_browser_folder_is_not_shared_with_the_everyday_one(self) -> None:
        """系统里指定了 WebView2 的数据夹：平时那一套照它的，独立的一定用自己夹里那一份。"""
        common, folder = self.root / "系统指定的", self.root / "独立 甲"
        self.env["WEBVIEW2_USER_DATA_FOLDER"] = str(common)
        apart = self.launch("--独立", str(folder))
        self.said("页面已打开 /", home=folder / "设置")
        self.assertTrue((folder / "设置" / "WebView2" / "EBWebView").is_dir())
        self.assertFalse(common.exists())
        self.quit(apart, folder / "设置")
        everyday = self.launch()
        self.said("页面已打开 /")
        self.assertTrue((common / "EBWebView").is_dir())
        self.quit(everyday, self.home)

    def test_three_side_by_side(self) -> None:
        # 平时那一套，和同一个程序的另一份拷贝：设置是同一套，只开一个
        everyday = self.launch()
        self.said("页面已打开 /")  # 头两次分到的是禁用的端口，照样开得起来
        copy = self.root / "第二份程序"
        shutil.copytree(self.app, copy, copy_function=os.link)
        self.assertEqual(self.launch(app=copy).wait(20), 0)
        self.assertIsNone(everyday.poll())
        before = sorted(p.name for p in self.home.iterdir())

        # 两套独立的一起起，一套用程序的原件，一套用拷贝
        folders = [self.root / "独立 甲", self.root / "独立 乙"]
        chosen = self.root / "点名的 书架"
        apps = [self.launch("--独立", str(folders[0])), self.launch("--apart", str(folders[1]) + "\\", "--书架", str(chosen), app=copy)]
        homes = [f / "设置" for f in folders]
        for process, home, folder, shelf in zip(apps, homes, folders, (folders[0] / "书架", chosen)):
            self.said("页面已打开 /", home=home)
            shell.until(lambda: any(shell.text_of(h) == f"新译局（独立环境：{folder.name}）" for h in shell.windows_of(process.pid)), 20, "窗口标题")
            page = self.page(home)
            page.wait("document.querySelector('[data-k=shelf-place]')")
            said = page.run("document.querySelector('main').textContent")
            for words in (str(shelf), "这是一套独立环境", "不会自动删", str(folder)):
                self.assertIn(words, said)
            self.assertNotIn(str(self.shelf), said)
            self.assertEqual(json.loads((home / "独立环境.json").read_text(encoding="utf-8"))["格式"], "新译局独立环境 1")
            self.assertTrue(shelf.is_dir() and (home / "WebView2").is_dir())
        self.assertIsNone(everyday.poll())
        self.assertEqual(len([x for x in shell.running_from(self.root) if x.split()[1] == "新译局.exe"]), 3)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), before)
        self.assertFalse((self.root / "user" / "新译局书架").exists())

        # 写错了、选错了夹：说明白，不开平时那一套，也不动那个夹
        busy = self.root / "有东西的"
        busy.mkdir()
        (busy / "我的.txt").write_text("别动", encoding="utf-8")
        self.assertIn("已经有别的文件", self.box(self.launch("--独立", str(busy))))
        self.assertEqual([p.name for p in busy.iterdir()], ["我的.txt"])
        self.assertIn("平时存放设置的位置", self.box(self.launch("--独立", str(self.home))))
        self.assertIn("认不得", self.box(self.launch("--独力", str(busy))))

        # 退出以后什么都没删；经随包的 .cmd 再开，还是那一套
        for process, home in zip(apps, homes):
            self.quit(process, home)
        (folders[0] / "书架" / "留着.txt").write_text("留着", encoding="utf-8")
        double_click = f'cmd /c ""{self.app / "独立启动.cmd"}" "{folders[0]}""'  # 资源管理器就是这样起它的
        subprocess.run(double_click, env=self.env, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        shell.until(lambda: self.log(homes[0]).count("页面已打开 /") == 2, 40, "再开一次")
        self.assertTrue((folders[0] / "书架" / "留着.txt").is_file())
        self.quit(None, homes[0])
        self.quit(everyday, self.home)
        shell.until(lambda: not shell.running_from(self.root), 30, "零残留")


if __name__ == "__main__":
    unittest.main()
