"""桌面外壳整条走一遍：真打包、搬到带中文和空格的路径、真开窗口。

数据目录、书架、用户目录全在临时夹里；办的是不花钱的样书。只停自己起的进程。
跑的时候独占这块桌面：窗口会跳到最前，任务栏上多一个托盘图标，不能和别的开窗口的用例同时跑。不动鼠标键盘，消息直接发给窗口。
有托盘的桌面上关窗收进托盘；没有托盘的（隔离跑测试用的后台桌面就是）关窗当成退出来问。两种都照实走。
"""

from __future__ import annotations

import ctypes
import hashlib
import http.server
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from tests.test_integration.test_reader_browser import Page

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import build_desktop  # noqa: E402

WM_SYSCOMMAND, SC_CLOSE, BM_CLICK = 0x0112, 0xF060, 0x00F5
TRAY_MESSAGE, BALLOON_CLICK = 0x0800, 0x0405  # WinForms 的 NotifyIcon 收气泡点击的那一对
STOP_AND_WAIT, LEAVE_NOW, STAY = "停止发送，等在途的返回后再退出", "停止发送，马上退出", "不退了"
ASK_AGAIN, UNSURE = "再查一次", "尚未确认停止，后台可能仍在办"


def has_tray() -> bool:
    """这块桌面上有没有任务栏。"""
    return bool(ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None))


def freeze(pid: int, still: bool) -> None:
    """让一个自己起的进程停住不回话，再放开。"""
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x0800, False, pid))  # PROCESS_SUSPEND_RESUME
    try:
        (ctypes.windll.ntdll.NtSuspendProcess if still else ctypes.windll.ntdll.NtResumeProcess)(handle)
    finally:
        kernel.CloseHandle(handle)


def until(check, seconds: float, what: str):
    end = time.monotonic() + seconds
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"{seconds} 秒内没有等到：{what}")
        time.sleep(0.2)


def windows_of(pid: int) -> list[int]:
    from ctypes import wintypes

    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            found.append(hwnd)
        return True

    user.EnumWindows(each, 0)
    return found


def text_of(hwnd: int) -> str:
    words = ctypes.create_unicode_buffer(400)
    ctypes.windll.user32.GetWindowTextW(ctypes.c_void_p(hwnd), words, 400)
    return words.value


def child_named(parent: int, text: str) -> int | None:
    from ctypes import wintypes

    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if text_of(hwnd) == text and ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            found.append(hwnd)
        return True

    ctypes.windll.user32.EnumChildWindows(ctypes.c_void_p(parent), each, 0)
    return found[0] if found else None


def pixels(icon: int) -> tuple[int, bytes]:
    """一个图标句柄的边长和像素。"""
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("icon", wintypes.BOOL), ("x", wintypes.DWORD), ("y", wintypes.DWORD), ("mask", wintypes.HBITMAP), ("color", wintypes.HBITMAP)]

    user, gdi, info = ctypes.windll.user32, ctypes.windll.gdi32, Info()
    if not user.GetIconInfo(ctypes.c_void_p(icon), ctypes.byref(info)):
        raise AssertionError("取不到图标")
    user.GetDC.restype = ctypes.c_void_p
    screen = ctypes.c_void_p(user.GetDC(None))
    try:
        shape = ctypes.create_string_buffer(32)
        gdi.GetObjectW(ctypes.c_void_p(info.color), 32, shape)
        side = struct.unpack_from("<i", shape, 4)[0]
        head = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, side, -side, 1, 32, 0, 0, 0, 0, 0, 0), 44)
        data = ctypes.create_string_buffer(side * side * 4)
        gdi.GetDIBits(screen, ctypes.c_void_p(info.color), 0, side, data, head, 0)
        return side, data.raw
    finally:
        user.ReleaseDC(None, screen)
        for bitmap in (info.mask, info.color):
            gdi.DeleteObject(ctypes.c_void_p(bitmap))


def drawn(file: Path, side: int) -> bytes:
    """图标文件里这个边长的一张，画出来的像素。"""
    data = file.read_bytes()
    for at in range(6, 6 + 16 * struct.unpack_from("<H", data, 4)[0], 16):
        if data[at] == side:
            size, offset = struct.unpack_from("<II", data, at + 8)
            make = ctypes.windll.user32.CreateIconFromResourceEx
            make.restype = ctypes.c_void_p
            icon = make(data[offset:offset + size], size, True, 0x00030000, side, side, 0)
            try:
                return pixels(icon)[1]
            finally:
                ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(icon))
    raise AssertionError(f"{file.name} 里没有 {side} 像素的")


def post(hwnd: int, message: int, w: int = 0, l: int = 0) -> None:
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), message, ctypes.c_size_t(w), ctypes.c_ssize_t(l))


def alive(pid: int) -> bool:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # 还没结束
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def running_from(root: Path) -> list[str]:
    """命令行或程序路径在这个临时夹里的进程。"""
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
              "Where-Object { $_.ProcessId -ne $PID -and (($_.ExecutablePath -like $env:XY) -or ($_.CommandLine -like $env:XY)) } | "
              "ForEach-Object { \"$($_.ProcessId) $($_.Name) $($_.CommandLine)\" }")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, check=True,
                          env={**os.environ, "XY": f"*{root.name}*"})
    return [x for x in done.stdout.decode("utf-8", "replace").splitlines() if x.strip()]


@unittest.skipUnless(os.name == "nt", "只在 Windows 上有桌面外壳")
class ShellCase(unittest.TestCase):
    """打好包、搬好家、备好一套临时的用户目录，和开窗、点按钮、看日志的手脚。本身没有用例。"""

    def setUp(self) -> None:
        self.root = make_temp_dir("desk_")
        self.addCleanup(self.remove)
        self.started: list[subprocess.Popen] = []
        self.addCleanup(self.clear_up)
        build_desktop.build(self.root / "out", allow_dirty=True)
        self.app = self.root / "搬过来 的地方" / "新译局 测试"
        self.app.parent.mkdir()
        shutil.move(self.root / "out", self.app)
        self.home, self.shelf = self.root / "数据 目录", self.root / "我的 书架"
        start = json.loads((self.app / "启动.json").read_text(encoding="utf-8"))
        (self.app / "启动.json").write_text(json.dumps({**start, "shelf": str(self.shelf)}, ensure_ascii=False), encoding="utf-8")
        temp = self.root / "temp"
        temp.mkdir()
        self.shelf.mkdir()
        local = self.root / "user" / "AppData" / "Local"  # 真用户一定有；缺了它页面部件的调试口开不起来
        local.mkdir(parents=True)
        self.env = {**os.environ, "XINYIJU_HOME": str(self.home), "USERPROFILE": str(self.root / "user"),
                    "LOCALAPPDATA": str(local), "TEMP": str(temp), "TMP": str(temp), "PYTHONIOENCODING": "utf-8",
                    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--remote-debugging-port=0"}
        self.env.setdefault("BONFIRE_ROOT", str(self.root))  # 隔离启动：外壳弹话不出提示音，外链也不交给系统浏览器

    def clear_up(self) -> None:
        for process in self.started:  # 只停自己起的，连它起的子进程
            if process.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
                process.wait(10)

    def remove(self) -> None:
        for left in range(20, -1, -1):  # 页面部件退出比外壳晚一点，手里的文件要等它放开
            try:
                return rmtree_safe(self.root)
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.5)

    # --- 手脚 ---

    def launch(self, *args: str, app: Path | None = None) -> subprocess.Popen:
        process = subprocess.Popen([str((app or self.app) / "新译局.exe"), *args], env=self.env)
        self.started.append(process)
        return process

    def log(self, home: Path | None = None) -> str:
        path = (home or self.home) / "外壳.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def said(self, words: str, seconds: float = 40, home: Path | None = None) -> None:
        try:
            until(lambda: words in self.log(home), seconds, words)
        except AssertionError as exc:
            raise AssertionError(f"{exc}\n{self.log(home)}") from None

    def main_window(self, pid: int) -> int:
        return until(lambda: next((h for h in windows_of(pid) if text_of(h) == "新译局"), None), 30, "主窗口")

    def shown(self, hwnd: int) -> bool:
        return bool(ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(hwnd)))

    def book(self, *args: str) -> subprocess.Popen:
        process = subprocess.Popen([str(self.app / "运行环境" / "python.exe"), str(self.app / "程序" / "scripts" / "book.py"), *args],
                                   cwd=self.app / "程序", env={**self.env, "PYTHONDONTWRITEBYTECODE": "1"},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self.started.append(process)
        return process

    def pipe(self, command: str, home: Path | None = None) -> None:
        key = hashlib.sha256(str((home or self.home).resolve()).rstrip("\\").lower().encode("utf-8")).hexdigest()[:16]
        with open(rf"\\.\pipe\XinyijuShell2-{key}", "r+b", buffering=0) as link:
            link.read(64)
            link.write(f"{command}\n".encode("ascii"))

    def click(self, window: int, text: str) -> None:
        post(until(lambda: child_named(window, text), 30, f"按钮“{text}”"), BM_CLICK)

    def slow_book(self, name: str, seconds: str = "4") -> subprocess.Popen:
        """另一个窗口里正在办的书：慢回的样书。慢得够久，机器忙的时候也不会在问退不退以前先办完。"""
        worker = self.book("委托", "海港小书", str(self.shelf / name), "--假模型慢回", seconds)
        until(lambda: (self.shelf / name / ".locks").is_dir() and list((self.shelf / name / ".locks").glob("session_book_writer*")),
              30, "书开始办")
        return worker

    def page(self, home: Path | None = None) -> Page:
        """接上窗口里那一页。端口由部件自己挑，写在它的用户数据夹里。"""
        def tabs() -> tuple[int, list] | None:
            try:
                port = int(((home or self.home) / "WebView2" / "EBWebView" / "DevToolsActivePort").read_text().split()[0])
                listed = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2))
            except (OSError, ValueError, IndexError):
                return None
            ours = [x for x in listed if x["type"] == "page" and x["url"].startswith("http://127.0.0.1")]
            return (port, ours) if ours else None

        port, found = until(tabs, 20, "页面")
        page = Page(port, found[0]["webSocketDebuggerUrl"].split(str(port), 1)[1])
        self.addCleanup(page.close)
        return page


class TestDesktopShell(ShellCase):
    def outside_link_sends_nothing(self, app: int, window: int) -> None:
        """页面要去别处：先问读者；点取消，那一头连一个请求都没收到。"""
        hits: list[str] = []

        class Outside(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                hits.append(self.path)

            def handle(self) -> None:
                try:
                    super().handle()
                except ConnectionError:  # 部件只搭个连接就挂掉
                    pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Outside)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        page = self.page()
        page.run(f"location.href='http://127.0.0.1:{server.server_address[1]}/outside'")
        box = until(lambda: next((h for h in windows_of(app) if h != window and child_named(h, "取消")), None), 15, "确认框")
        self.click(box, "取消")
        until(lambda: not self.shown(box), 10, "确认框关上")
        self.assertEqual((hits, page.run("location.pathname")), ([], "/"))

    # --- 一条走到底 ---

    def test_one_door_tray_notice_and_three_ways_out(self) -> None:
        app = self.launch()
        window = self.main_window(app.pid)
        self.said("页面已打开 /")
        self.assertTrue(self.shown(window))
        ask = ctypes.windll.user32.SendMessageW
        ask.restype = ctypes.c_void_p
        for which in (0, 1):  # 标题栏、任务栏：各用图标里合尺寸的那一张，不是拿一张硬缩
            side, got = pixels(ask(ctypes.c_void_p(window), 0x007F, which, 0))  # WM_GETICON
            self.assertEqual(got, drawn(REPO_ROOT / "desktop" / "shell" / "assets" / "window.ico", side), f"{side} 像素")
        backend = int(self.log().split("后台已起 pid=")[1].split()[0])

        self.outside_link_sends_nothing(app.pid, window)

        # 只问一问关机（随后取消了）：什么都不停
        for message in (0x0011, 0x0016):  # WM_QUERYENDSESSION、WM_ENDSESSION（不结束）
            ctypes.windll.user32.SendMessageTimeoutW(ctypes.c_void_p(window), message, 0, 0, 2, 5000, None)
        self.assertTrue(app.poll() is None and alive(backend))

        # 二次启动：唤回同一个，自己退出
        self.assertEqual(self.launch().wait(20), 0)
        self.assertIsNone(app.poll())
        self.assertEqual(len([x for x in running_from(self.root) if x.split()[1] == "新译局.exe"]), 1)

        if has_tray():  # 关窗收进托盘，后台照开；再启动唤回来
            post(window, WM_SYSCOMMAND, SC_CLOSE)
            until(lambda: not self.shown(window), 10, "窗口收起")
            self.assertTrue(app.poll() is None and alive(backend))
            self.assertEqual(self.launch().wait(20), 0)
            until(lambda: self.shown(window), 10, "窗口唤回")

        # 书办到等读者：弹一次通知，点了回到那本书
        self.slow_book("小书", "0.5")  # 要让三秒一回的轮询看见它“正在办”
        self.said("通知 《", 90)
        for hwnd in windows_of(app.pid):
            if hwnd != window:
                post(hwnd, TRAY_MESSAGE, 0, BALLOON_CLICK)
        self.said("通知点开 小书")

        # 办书中退出：先问；不退了；再退，停下等收完
        worker = self.slow_book("慢书", "6")
        if has_tray():
            self.pipe("quit")
        else:  # 没有托盘接着：关窗不许把窗口藏没了，照退出来问
            post(window, WM_SYSCOMMAND, SC_CLOSE)
            self.said("托盘没有接住，关窗当成退出来问")
            self.assertNotIn("收进托盘", self.log())
        self.said("在途的请求不能撤回，可能仍会上传、返回并计费")  # 停止管不到已经开始的，按以前就说清
        self.click(window, STAY)
        self.said("不退了")
        self.assertTrue(app.poll() is None and self.shown(window))

        # 叫停的时候后台不回话：不说“已停”，也不杀它；放开以后再查，照样停得下来
        self.pipe("quit")
        until(lambda: child_named(window, STOP_AND_WAIT), 30, "先问")
        freeze(backend, True)
        try:
            self.click(window, STOP_AND_WAIT)
            self.said(UNSURE, 60)
            self.assertNotIn("已停止发送，不再开始新的请求", self.log())
            self.assertTrue(app.poll() is None and alive(backend))
        finally:
            freeze(backend, False)
        self.click(window, ASK_AGAIN)
        self.click(window, STOP_AND_WAIT)
        self.assertEqual(app.wait(90), 0)
        until(lambda: not alive(backend), 15, "后台退出")
        self.assertIsNotNone(worker.wait(30))
        self.assertEqual(self.log().count("（小书） 等你决定"), 1, self.log())  # 隔了好几轮轮询，同一件事只说一次

        # 再开一次，办书中选“马上退出”：书照样停得干净
        before = {n: self.sent(n) for n in ("小书", "慢书")}
        app = self.launch()
        window = self.main_window(app.pid)
        until(lambda: self.log().count("页面已打开 /") >= 2, 40, "第二次开好")
        time.sleep(4)  # 过一回轮询
        self.assertEqual({n: self.sent(n) for n in before}, before)  # 重开不等于继续：没有点继续，一件也不添
        worker = self.slow_book("快走")
        backend = int(self.log().split("后台已起 pid=")[-1].split()[0])
        self.pipe("quit")
        until(lambda: child_named(window, LEAVE_NOW), 30, "先问")
        # 占住书库，停止那条命令写不进去：没有记下以前，外壳不说停妥，也不走
        hold = sqlite3.connect(self.shelf / "快走" / "book.sqlite3", isolation_level=None, timeout=30)
        try:
            hold.execute("BEGIN IMMEDIATE")
            self.click(window, LEAVE_NOW)
            time.sleep(4)
            self.assertEqual((self.log().count("已确认停发"), app.poll(), alive(backend)), (1, None, True), self.log())
            hold.execute("ROLLBACK")
        finally:
            hold.close()
        self.assertEqual(app.wait(60), 0)
        until(lambda: not alive(backend), 15, "后台退出")  # 退出的调用真到了后台
        self.assertEqual(self.log().count("已确认停发"), 2)  # 两回退出都等到书里真记下停了
        self.assertIsNotNone(worker.wait(60))
        until(lambda: not running_from(self.root), 30, "零残留")
        for name in ("慢书", "快走"):
            self.assertIn("停着", self.progress(name))

    def sent(self, name: str) -> str:
        """这本书发过几次，照书里记的。"""
        return next(x for x in self.progress(name).splitlines() if x.startswith("收发："))

    def progress(self, name: str) -> str:
        done = subprocess.run([str(self.app / "运行环境" / "python.exe"), str(self.app / "程序" / "scripts" / "book.py"), "进度",
                               str(self.shelf / name)], cwd=self.app / "程序", env={**self.env, "PYTHONDONTWRITEBYTECODE": "1"},
                              capture_output=True, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
        return done.stdout.decode("utf-8", "replace")


if __name__ == "__main__":
    unittest.main()
