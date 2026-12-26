"""阅读页在真浏览器里走一遍：打开、滚动、关掉重开回到原处、对照、注释浮层、放大页图、改排版、窄窗、换版次。

用本机的 Edge 无头模式，独立的临时配置目录，域名一律解析不出去、只连回环；用标准库直接说 DevTools 协议。
没有装 Edge 的机器跳过。
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from tests.browser_job import BrowserJob
from tests.f_book_runs import command
from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import ReviseBook
from tests.test_web.test_reader import own_home, publish, shelved
from xinyiju import book_app, n_state, reader, workbench

EDGE = next((p for base in ("ProgramFiles(x86)", "ProgramFiles") if os.environ.get(base)
             for p in [Path(os.environ[base]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"] if p.is_file()), None)

NOTES = (n_state.Note("A0001", "U0002", "面包", "这里的“面包”指船上的硬饼干，能放几个月。", 1, "AI"),)
SAID = {"AI 注": "按委托加了 1 条", "导读": "没有写导读"}



class Page:
    """一个浏览器标签页：只用得着 DevTools 协议里的几样，WebSocket 照协议手写。"""

    def __init__(self, port: int, path: str) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.file = self.sock.makefile("rb")
        while self.file.readline() not in (b"\r\n", b""):
            pass
        self.number = 0
        self.troubles: list[str] = []  # 页面里没接住的错和浏览器报的错（含 CSP 拦下的）
        for domain in ("Runtime", "Log", "Page"):
            self.call(f"{domain}.enable")

    def close(self) -> None:
        self.file.close()
        self.sock.close()

    def _write(self, data: bytes) -> None:
        mask, n = os.urandom(4), len(data)
        head = b"\x81" + (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536
                          else b"\xff" + struct.pack(">Q", n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self) -> dict[str, Any]:
        data = b""
        while True:
            first, second = self.file.read(2)
            n = second & 0x7F
            if n > 125:
                n = int.from_bytes(self.file.read(2 if n == 126 else 8), "big")
            data += self.file.read(n)
            if first & 0x80:
                return json.loads(data)

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.number += 1
        self._write(json.dumps({"id": self.number, "method": method, "params": params}).encode())
        while True:
            got = self._read()
            if got.get("id") == self.number:
                if "error" in got:
                    raise AssertionError(f"{method}：{got['error']}")
                return got["result"]
            if got.get("method") == "Runtime.exceptionThrown":
                self.troubles.append(json.dumps(got["params"]["exceptionDetails"], ensure_ascii=False)[:500])
            elif got.get("method") == "Log.entryAdded" and got["params"]["entry"]["level"] == "error" \
                    and "favicon" not in got["params"]["entry"].get("url", ""):
                self.troubles.append(got["params"]["entry"]["text"])

    def run(self, script: str) -> Any:
        got = self.call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in got:
            raise AssertionError(f"脚本出错：{script}\n{got['exceptionDetails']}")
        return got["result"].get("value")

    def wait(self, script: str, seconds: float = 15) -> Any:
        end = time.monotonic() + seconds
        while True:
            try:
                got = self.run(f"Boolean({script})")
            except AssertionError:
                got = None  # 页面正在换，这一下没问成
            if got:
                return got
            if time.monotonic() > end:
                raise AssertionError(f"等不到：{script}；页面上的错：{self.troubles}")
            time.sleep(0.05)

    def size(self, width: int, height: int = 800) -> None:
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def key(self, key: str, code: int, text: str = "", shift: bool = False) -> None:
        more = {"key": key, "windowsVirtualKeyCode": code, "modifiers": 8 if shift else 0}
        self.call("Input.dispatchKeyEvent", type="keyDown", **more, **({"text": text} if text else {}))
        self.call("Input.dispatchKeyEvent", type="keyUp", **more)

    def enter(self) -> None:
        self.key("Enter", 13, "\r")

    def tab_to(self, selector: str, shift: bool = False) -> None:
        """只用 Tab 走过去；走不到就是键盘够不着。"""
        for _ in range(80):
            self.key("Tab", 9, shift=shift)
            if self.run(f"Boolean(document.activeElement?.matches({json.dumps(selector)}))"):
                return
        raise AssertionError(f"Tab 走不到 {selector}，停在 {self.run('document.activeElement?.outerHTML.slice(0, 200)')}")

    def shot(self, path: Path) -> None:
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))


@unittest.skipUnless(os.name == "nt", "浏览器作业只在 Windows 使用")
class TestBrowserJob(unittest.TestCase):
    def test_launcher_exits_before_the_cache_owner(self) -> None:
        profile = make_temp_dir("cache_owner_")
        self.addCleanup(rmtree_safe, profile)
        marker = profile / "journal.baj"
        holder = "import sys,time; f=open(sys.argv[1], 'xb'); f.write(b'x'); f.flush(); time.sleep(30)"
        launch = ("import sys,subprocess; subprocess.Popen([sys.executable, '-I', '-B', '-c', "
                  "sys.argv[1], sys.argv[2]])")
        job = BrowserJob([sys.executable, "-I", "-B", "-c", launch, holder, str(marker)], dict(os.environ))
        try:
            self.assertEqual(job.launcher.wait(10), 0)
            until = time.monotonic() + 8
            while not marker.exists() and time.monotonic() < until:
                time.sleep(0.02)
            self.assertTrue(marker.exists())
            self.assertGreaterEqual(job.active(), 1)
            with self.assertRaises(PermissionError):
                marker.unlink()
        finally:
            job.finish()
        # Windows 报告进程已退出后，文件句柄仍可能在释放。走与真实用例相同的 8 秒清理。
        Browser._remove_profile(profile)
        self.assertFalse(marker.exists())
        self.assertFalse(profile.exists())


class Browser:
    """起一个无头 Edge 和一个接好阅读网址的工作台；用完只停本例的进程组。"""

    def __init__(self, add_cleanup: Any, desk: workbench.Desk, *flags: str) -> None:
        self.server = workbench.Server(desk)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        add_cleanup(self.server.server_close)
        add_cleanup(self.server.shutdown)
        profile = make_temp_dir("edge_")
        add_cleanup(self._remove_profile, profile)
        # 浏览器自己的“用户目录”也放在临时夹里，并且要真有这几层，不然它起不来
        home = profile / "home"
        local, roaming = home / "AppData" / "Local", home / "AppData" / "Roaming"
        local.mkdir(parents=True)
        roaming.mkdir()
        self.job = BrowserJob(
            [str(EDGE), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}", "--no-first-run",
             "--no-default-browser-check", "--disable-background-networking", "--disable-component-update", "--disable-sync",
             "--disable-background-mode",
             "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", *flags, "about:blank"],
            env={**os.environ, "USERPROFILE": str(home), "LOCALAPPDATA": str(local), "APPDATA": str(roaming), "TEMP": str(local), "TMP": str(local)})
        add_cleanup(self._stop)
        found = profile / "DevToolsActivePort"
        end = time.monotonic() + 30
        while True:
            try:
                self.port = int(found.read_text().split()[0])
                pages = [p for p in self._targets() if p["type"] == "page"]
                if pages:
                    break
            except (OSError, ValueError, IndexError):
                pass
            if time.monotonic() > end:
                raise AssertionError("Edge 没有起来")
            time.sleep(0.05)
        self.page = Page(self.port, urlsplit(pages[0]["webSocketDebuggerUrl"]).path)
        self.page.call("Page.navigate", url=self.server.url)  # 一次性的钥匙换成凭证
        # loading 占位也有子节点。等书架首次路由完成，再允许用例切换到书内。
        self.page.wait("document.readyState === 'complete' && location.search === '' && document.querySelector('button[data-k=new]')")

    def _targets(self) -> list[dict[str, Any]]:
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            link.request("GET", "/json/list")
            return json.loads(link.getresponse().read())
        finally:
            link.close()

    def _stop(self) -> None:
        # 清理按后进先出运行，不能先断开控制连接再发 Browser.close。
        try:
            self.page._write(json.dumps({"id": 10 ** 6, "method": "Browser.close"}).encode())
        except (OSError, AttributeError):
            pass
        try:
            self.job.finish()
        finally:
            if hasattr(self, "page"):
                self.page.close()

    @staticmethod
    def _remove_profile(profile: Path) -> None:
        # 主进程退出后缓存进程仍可能持有文件。只等本例目录，超时保留原错。
        deadline = time.monotonic() + 8
        while True:
            try:
                rmtree_safe(profile)
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 145) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def read(self, **query: str) -> Page:
        """打开阅读页，等正文排好。"""
        self.page.call("Page.navigate", url="about:blank")
        self.page.wait("location.href === 'about:blank'")
        hash_ = query.pop("hash", "")
        self.page.call("Page.navigate", url=f"http://{self.server.host}/read?{urlencode(query)}{hash_}")
        self.page.wait("document.querySelector('#text .seg') && location.hash === ''")
        return self.page


# 此刻窗口最上面的那一段：照眼睛看到的点去认。没排版的块里的段量出来的位置不作数，不能挨个量
TOP = """(() => { const line = document.querySelector('.bar').getBoundingClientRect().bottom + 8;
  const x = document.querySelector('#text').getBoundingClientRect().left + 60;
  for (let y = line + 2; y < innerHeight; y += 4) {
    const seg = document.elementFromPoint(x, y)?.closest('#text .seg[data-seg]');
    if (seg) return seg.dataset.seg;
  }
  return null; })()"""
SEG = "document.querySelector('#text .seg[data-seg=\"{}\"]')"


@unittest.skipIf(EDGE is None, "这台机器没有 Edge，阅读页没有在浏览器里验")
class TestReadingInARealBrowser(unittest.TestCase):
    def test_the_whole_way_through(self) -> None:
        own_home(self.addCleanup)
        book, desk, query = shelved(self.addCleanup)
        publish(book, "M0002", notes=NOTES, said=SAID)
        browser = Browser(self.addCleanup, desk)
        base = {"book": query["book"], "id": query["id"]}

        def saved() -> dict[str, Any]:
            return desk.ask({"what": "reading_state", "book": base["book"], "book_id": base["id"]})

        def until_saved(check: Any) -> dict[str, Any]:
            end = time.monotonic() + 10
            while not check(state := saved()):
                self.assertLess(time.monotonic(), end, f"记录没有等到：{state}")
                time.sleep(0.05)
            return state

        page = browser.read(**base)
        page.size(1000, 420)
        # 打开就是最新版；目录、缺页、没校完、没译成、看不清都看得见；发布文件里的样式脚本一样没带进来
        self.assertIn("v=v0002", page.run("location.search"))
        seen = page.run("""({lost: document.querySelectorAll('.lost-page').length, unchecked: document.querySelectorAll('.unchecked').length,
            untranslated: document.querySelectorAll('.untranslated').length, gaps: document.querySelectorAll('#text a.gap').length,
            toc: document.querySelectorAll('#toc-list button').length, alien: document.querySelectorAll('#text style, #text script, #text [style]:not(.table), #text button:not(#start, #to-about, .front button)').length,
            tags: document.querySelector('#text').textContent.includes('<b>面包')})""")
        self.assertTrue(all(seen[k] for k in ("lost", "unchecked", "untranslated", "gaps", "toc", "tags")), seen)
        self.assertEqual(seen["alien"], 0)
        # 缺着的地方在目录里列得出、点得到，原处也写着
        self.assertIn("原书第 3 页没有抄出来", page.run("document.querySelector('#lacks').textContent"))
        page.run("[...document.querySelectorAll('#lacks button')].find((b) => b.textContent.includes('第 3 页')).click()")
        page.wait("document.querySelector('.lost-page.flash .lost').textContent.includes('第 3 页')")
        page.run("document.querySelector('#to-about').click()")
        page.wait("document.querySelector('.about.flash')")
        page.run("document.querySelector('#start').click()")  # 直接读正文
        page.wait("document.querySelector('.book .flash')")
        # 太宽的表横着滚，不冒出竖的滚动条
        self.assertEqual(page.run("Array.from(document.querySelectorAll('#text .text.table')).map((t) => getComputedStyle(t).overflowY)"
                                  ".filter((x) => x !== 'hidden').length"), 0)
        page.run("window.scrollTo(0, 0)")

        # 滚到某一段，记下；关掉再开回到原处
        page.run(SEG.format("U0012") + ".scrollIntoView()")
        page.run("new Promise((done) => setTimeout(done, 900))")
        where = saved()["position"]["segment"]
        self.assertEqual(where, page.run(TOP))
        page = browser.read(**base)
        page.wait(f"{TOP} === '{where}'")

        # 对照：原文露出来，选择记在程序这一侧；窄窗上下叠、不横着滚
        page.run("document.querySelector('[data-view=both]').click()")
        shown = "getComputedStyle(document.querySelector('.seg.has-source > .source')).display !== 'none'"
        self.assertTrue(page.run(shown))
        until_saved(lambda s: s["prefs"]["view"] == "both")
        page.size(400, 700)
        self.assertLessEqual(page.run("document.documentElement.scrollWidth"), 400)
        self.assertTrue(page.run("""(() => { const s = document.querySelector('.seg.has-source[data-role=正文]');
            return s.querySelector('.source').getBoundingClientRect().top >= s.querySelector('.words').getBoundingClientRect().bottom - 1; })()"""))

        # 改排版
        page.run("""for (const [k, v] of [['paper', 'night'], ['size', '24']]) {
            const s = document.querySelector(`[data-pref=${k}]`); s.value = v; s.dispatchEvent(new Event('change')); }""")
        until_saved(lambda s: (s["prefs"]["paper"], s["prefs"]["size"]) == ("night", 24))
        self.assertEqual(page.run("getComputedStyle(document.querySelector('#text')).fontSize"), "24px")
        self.assertEqual(page.run("document.documentElement.dataset.paper"), "night")

        # 原注和 AI 注浮出，Esc 收起，焦点回到注号；能到书末再回来
        for link in ("a.ref:not(.ai)", "a.ref.ai"):
            page.run(f"document.querySelector('#text {link}').focus(); document.querySelector('#text {link}').click()")
            page.wait("!document.querySelector('#note').hidden && document.querySelector('#note-body').textContent.trim()")
            page.key("Escape", 27)
            self.assertTrue(page.run(f"document.querySelector('#note').hidden && document.activeElement.matches('{link}')"))
        page.run("document.querySelector('#text a.ref').click(); document.querySelector('#note-end').click()")
        page.wait("!document.querySelector('#return').hidden && document.querySelector('.notes .seg.flash')")
        page.run("document.querySelector('#return').click()")
        page.wait("document.querySelector('#return').hidden")

        # 页图：按需取，能放大、拖得动、前后翻、复位，关掉焦点回到链接
        page.run("const a = document.querySelector('#text .lost-page a'); a.focus(); a.click()")
        picture, sheet = "document.querySelector('#viewer img')", "document.querySelector('#viewer .sheet')"
        page.wait(f"{picture}.complete && {picture}.naturalWidth > 0")
        first = page.run("document.querySelector('#viewer .leaf-title').textContent")
        narrow = page.run(f"{picture}.getBoundingClientRect().width")
        page.run("for (let i = 0; i < 2; i += 1) document.querySelector('#viewer [data-leaf=in]').click()")
        self.assertGreater(page.run(f"{picture}.getBoundingClientRect().width"), narrow * 1.5)
        page.wait(f"{picture}.complete && {sheet}.scrollWidth > {sheet}.clientWidth")
        box = page.run(f"(() => {{ const r = {sheet}.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
        before = page.run(f"{sheet}.scrollLeft")
        for kind, dx, held in (("mousePressed", 0, 1), ("mouseMoved", -120, 1), ("mouseReleased", -120, 0)):
            page.call("Input.dispatchMouseEvent", type=kind, x=box[0] + dx, y=box[1], button="left", buttons=held, clickCount=1)
        self.assertGreater(page.run(f"{sheet}.scrollLeft"), before + 60)
        page.run("document.querySelector('#viewer [data-leaf=reset]').click()")
        self.assertAlmostEqual(page.run(f"{picture}.getBoundingClientRect().width"), narrow, delta=20)
        page.run("document.querySelector('#viewer [data-leaf=next]').click()")
        self.assertNotEqual(page.run("document.querySelector('#viewer .leaf-title').textContent"), first)
        page.key("Escape", 27)
        page.wait("!document.querySelector('#viewer').open && document.activeElement.matches('.lost-page a')")

        # 本书查找走现成的检索，点结果跳过去
        page.run("""document.querySelector('[data-open=find]').click(); document.querySelector('#words').value = '大副';
            document.querySelector('#find-form').requestSubmit()""")
        page.wait("document.querySelector('#hits button')")
        page.run("document.querySelector('#hits button').click()")
        page.wait("!document.querySelector('#find').open && document.querySelector('.seg.flash[data-seg=U0012]')")
        moving = "getComputedStyle(document.querySelector('.seg.flash')).animationName"
        self.assertEqual(page.run(moving), "flash")
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        self.assertEqual(page.run(moving), "none")  # 系统要减少动效的，不闪，只留底色
        page.call("Emulation.setEmulatedMedia", features=[])

        # 旧版次照看不误、不静默换版；点了才换，换到同一处
        until_saved(lambda s: s["position"]["segment"])
        page = browser.read(**base, v="v0001", hash="#U0010")
        page.wait("document.querySelector('#banner').textContent.includes('已出 v0002')")
        self.assertIn("v=v0001", page.run("location.search"))
        page.wait(f"{TOP} === 'U0010'")
        # 人在书中间，“出了新版”的提示和换版的钮也要看得见、点得着，不能只挂在书的最上头
        self.assertEqual(page.run("""(() => { const r = document.querySelector('#see-latest').getBoundingClientRect();
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return [scrollY > 100, hit && hit.id]; })()"""), [True, "see-latest"])
        page.run("document.querySelector('#see-latest').click()")
        page.wait(f"location.search.includes('v=v0002') && {TOP} === 'U0010'")
        # 到位以后上面的图才到、把页面顶下去，还得停在这一段；人自己滚走以后就不许再拽回来
        grow = """(() => { document.documentElement.style.overflowAnchor = 'none';
            const s = document.querySelector('#text .seg'); s.style.paddingTop = `${(parseFloat(s.style.paddingTop) || 0) + 185}px`; })()"""
        rest = "new Promise((done) => setTimeout(done, 600))"  # 等页面自己挪完
        page.run(rest)
        page.run("window.dispatchEvent(new Event('scroll'))")  # 窗口画得慢，自己挪的那一下通知来晚了，不能当成人滚的
        page.run(grow)
        page.run(rest)
        self.assertEqual(page.run(TOP), "U0010")
        self.assertEqual([saved()["position"][k] for k in ("v", "segment", "ratio")], ["v0002", "U0010", 0])
        page.run("window.scrollBy(0, 300)")
        page.run(rest)
        there = page.run("window.scrollY")
        page.run(grow)
        page.run(rest)
        self.assertEqual(page.run("window.scrollY"), there)
        self.assertEqual(page.troubles, [])

    def test_beside_the_text(self) -> None:
        """点一段出侧栏：正文让出地方而那一段不动；原文、原页各看各的；三种窗宽都够得着，长段在侧栏里自己滚。"""
        own_home(self.addCleanup)
        book, desk, query = shelved(self.addCleanup)
        browser = Browser(self.addCleanup, desk)
        page = browser.read(book=query["book"], id=query["id"])
        text = SEG.format("U0002") + ".querySelector('.text')"
        top = f"Math.round({text}.getBoundingClientRect().top)"
        for width, height, side in ((1366, 768, 360), (1100, 700, 360), (800, 600, 320), (320, 568, 305)):
            with self.subTest(width=width):
                page.size(width, height)
                page.run(f"document.querySelector('#side-close').click(); {text}.scrollIntoView({{block: 'center'}})")
                page.run("new Promise((done) => setTimeout(done, 700))")
                was = page.run(top)
                page.run(f"{text}.click()")
                page.wait("!document.querySelector('#side').hidden && document.querySelector('.part button')")
                page.run("new Promise((done) => setTimeout(done, 300))")
                box = page.run("(() => { const r = document.querySelector('#side').getBoundingClientRect(); return [r.width, r.right, r.bottom]; })()")
                self.assertAlmostEqual(box[0], side, delta=16)
                self.assertLessEqual(box[1], width)
                self.assertLessEqual(page.run("document.documentElement.scrollWidth"), width)
                if width >= 760:  # 让出地方以后，那一段还在原来的高低，也没有被盖住
                    self.assertAlmostEqual(page.run(top), was, delta=2)
                    self.assertTrue(page.run(f"{text}.getBoundingClientRect().right <= document.querySelector('#side').getBoundingClientRect().left"))
                else:  # 底张：点的那一段露在上面
                    self.assertLess(page.run(f"{text}.getBoundingClientRect().top"), page.run("document.querySelector('#side').getBoundingClientRect().top") - 20)
        self.assertIn("Salt & <b>bread</b>", page.run("document.querySelector('#side-body').textContent"))
        page.run("document.querySelector('.part button').click()")  # 从原文那一截去看它印在哪里
        page.wait("document.querySelector('#side .mark') && document.querySelector('#side .leaf-title').textContent.includes('第 2 页')")
        self.assertIn("大概", page.run("document.querySelector('#side .leaf-note').textContent"))
        page.run("document.querySelector('#side [data-leaf=next]').click()")
        self.assertIn("不在这一页", page.run("document.querySelector('#side .leaf-note').textContent"))
        self.assertEqual(page.troubles, [])

    def test_late_outline_keeps_keyboard_focus(self) -> None:
        """在目录已打开时放行真实的层级回件，不能让键盘焦点跟旧按钮一起消失。"""
        own_home(self.addCleanup)
        book, desk, query = shelved(self.addCleanup)
        publish(book, "M0002", notes=NOTES, said=SAID)
        browser = Browser(self.addCleanup, desk)
        browser.page.call("Page.addScriptToEvaluateOnNewDocument", source="""
            const originalFetch = window.fetch;
            window.fetch = async (...args) => {
                const response = await originalFetch(...args);
                if (args[1]?.body?.includes('reading_outline')) {
                    const data = await response.clone().json();
                    if (data.rows.length) await new Promise(done => { window.releaseOutline = done; });
                    response.json = async () => {
                        setTimeout(() => { window.outlineDelivered = true; }, 0);
                        return data;
                    };
                }
                return response;
            };
        """)
        page = browser.read(book=query["book"], id=query["id"])
        page.wait("window.releaseOutline")
        page.tab_to("[data-open=toc]")
        page.enter()
        page.wait("document.activeElement.matches('#toc-list .go-to')")
        page.run("window.beforeOutline = document.activeElement; releaseOutline()")
        page.wait("window.outlineDelivered")
        self.assertTrue(page.run("document.activeElement === beforeOutline && beforeOutline.isConnected"))
        page.key("Escape", 27)
        page.wait("!document.querySelector('#toc').open && !beforeOutline.isConnected")


    def test_keyboard_only(self) -> None:
        """不碰鼠标：目录和版次、查找和接着列、换段换章、侧栏、原页层、注释浮层。全书的段只占一个 Tab。"""
        own_home(self.addCleanup)
        book, desk, query = shelved(self.addCleanup)
        publish(book, "M0002", notes=NOTES, said=SAID)
        browser = Browser(self.addCleanup, desk)
        page = browser.read(book=query["book"], id=query["id"])
        page.size(1000, 700)
        focus = "document.activeElement"

        page.tab_to("[data-open=toc]")
        page.enter()
        page.wait("document.querySelector('#toc').open && document.activeElement.closest('#toc')")
        page.tab_to("#version")
        page.key("ArrowUp", 38)
        page.wait("location.search.includes('v=v0001') && !document.querySelector('#toc').open")

        page.tab_to("[data-open=find]", shift=page.run(f"Boolean({focus}.matches('[data-view], [data-open=look]'))"))
        page.enter()
        page.wait(f"{focus}.id === 'words'")
        page.call("Input.insertText", text="e")
        page.enter()
        page.wait("document.querySelectorAll('#hits li').length === 20 && !document.querySelector('#more-hits').hidden")
        page.tab_to("#more-hits")
        page.enter()
        page.wait("document.querySelectorAll('#hits li').length > 20")
        page.tab_to("#hits button", shift=True)
        page.enter()
        page.wait(f"!document.querySelector('#find').open && {focus}.matches('.seg, .front, .guide')")

        page.call("Page.navigate", url="about:blank")
        page.wait("location.href === 'about:blank'")
        page.call("Page.navigate", url=f"http://{browser.server.host}/read?{urlencode({'book': query['book'], 'id': query['id'], 'v': 'v0002'})}")
        page.wait("document.querySelector('#text .seg') && location.hash === ''")
        self.assertEqual(page.run("document.querySelectorAll('#text .seg[tabindex=\"0\"]').length"), 1)
        page.run("new Promise((done) => setTimeout(done, 900))")  # 等它回到上次读的地方，再从头读
        page.run("window.scrollTo(0, 0)")
        page.run("new Promise((done) => setTimeout(done, 900))")
        page.tab_to("#text .seg")
        self.assertNotEqual(page.run(f"getComputedStyle({focus}).outlineStyle"), "none")  # 焦点看得见
        here = page.run(f"{focus}.dataset.seg")
        page.key("ArrowDown", 40)
        self.assertNotEqual(page.run(f"{focus}.dataset.seg"), here)
        page.key("ArrowUp", 38)
        self.assertEqual(page.run(f"{focus}.dataset.seg"), here)
        page.key("]", 221, "]")  # 下一章
        page.wait(f"{focus}.dataset.role === '标题'")

        # 回车开侧栏，左右键换页签；翻页的键只在原页那一层里管用；Esc 退回那一段
        there = page.run(f"{focus}.dataset.seg")
        page.enter()
        page.wait(f"{focus}.id === 'tab-source'")
        page.key("ArrowRight", 39)
        page.wait(f"{focus}.id === 'tab-page' && document.querySelector('#side .sheet')")
        title = "document.querySelector('#side .leaf-title').textContent"
        first = page.run(title)
        page.tab_to("#side .sheet")
        page.key("ArrowRight", 39)
        self.assertNotEqual(page.run(title), first)
        page.key("+", 187, "+")
        self.assertGreater(page.run("document.querySelector('#side .leaf').getBoundingClientRect().width"),
                           page.run("document.querySelector('#side .sheet').clientWidth") * 1.2)
        page.tab_to("#side [data-leaf=full]", shift=True)
        page.enter()
        page.wait("document.querySelector('#viewer').open")
        page.key("Escape", 27)
        page.wait(f"!document.querySelector('#viewer').open && {focus}.matches('#side [data-leaf=full]')")
        page.key("Escape", 27)
        page.wait(f"document.querySelector('#side').hidden && {focus}.dataset.seg === '{there}'")

        # 段里的注号跟着那一段：换到有注号的段，再 Tab 一下就到
        for _ in range(40):
            if page.run(f"Boolean({focus}.querySelector('a.ref'))"):
                break
            page.key("ArrowDown", 40)
        page.tab_to("#text a.ref")
        page.enter()
        page.wait(f"!document.querySelector('#note').hidden && {focus}.id === 'note-close'")
        page.tab_to("#note-end", shift=True)
        page.enter()
        page.wait("!document.querySelector('#return').hidden && document.activeElement.matches('.seg.note, .ai-note')")
        self.assertEqual(page.troubles, [])

    def test_at_200_percent(self) -> None:
        """浏览器放大到两倍（不是只把窗口弄窄）：不横着滚，按钮都在窗口里，对照上下叠，浮层和原页层盖得住。"""
        own_home(self.addCleanup)
        _, desk, query = shelved(self.addCleanup)
        browser = Browser(self.addCleanup, desk, "--force-device-scale-factor=2", "--window-size=500,800")  # 窗口按放大后的尺寸给：屏上 1000 点宽
        page = browser.read(book=query["book"], id=query["id"])
        self.assertEqual(page.run("devicePixelRatio"), 2)
        self.assertLessEqual(page.run("innerWidth"), 520)
        fits = """document.documentElement.scrollWidth <= innerWidth && [...document.querySelectorAll('.bar button, .bar a')].filter((b) => b.checkVisibility())
            .every((b) => { const r = b.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth; })"""
        self.assertTrue(page.run(fits))
        page.run("document.querySelector('#more').click()")  # 次要的几个钮收在“更多”里
        self.assertTrue(page.run("document.querySelector('[data-view=both]').checkVisibility()"))
        self.assertTrue(page.run(fits))
        page.run("document.querySelector('[data-view=both]').click()")
        self.assertTrue(page.run(fits))
        page.run("document.querySelector('#text a.ref').click()")
        self.assertTrue(page.run("document.querySelector('#note').getBoundingClientRect().height <= innerHeight * 0.55"))
        page.run("document.querySelector('#note-close').click(); document.querySelector('#text a.page-link').click()")
        self.assertTrue(page.run("""[...document.querySelectorAll('#viewer .leaf-bar button')].every((b) => b.getBoundingClientRect().right <= innerWidth)
            && document.querySelector('#viewer .sheet').clientHeight > innerHeight / 2"""))
        self.assertEqual(page.troubles, [])

    def test_a_long_book_stays_usable(self) -> None:
        """几千段的书：分块排版，打开、跳到远处、记位置都在几秒以内。"""
        own_home(self.addCleanup)
        book, desk, query = shelved(self.addCleanup)

        def stretch(files: dict[str, bytes]) -> dict[str, bytes]:
            html = files["index.html"].decode("utf-8")
            body = "".join(
                f'<section class="seg" id="s-{n}" data-seg="U{n:04d}" data-role="正文" data-state="译成">\n'
                f'<div class="text">第 {n} 段。{"这是一段用来撑长全书的假译文。" * 8}</div>\n</section>\n'
                for n in range(1000, 7000))
            return {**files, "index.html": html.replace("</main>", body + "</main>").encode("utf-8")}

        extra = {f"U{n:04d}": {"state": "无文字", "translation_version_id": None} for n in range(1000, 7000)}
        publish(book, "M0002", edit=stretch, extra=extra)
        browser = Browser(self.addCleanup, desk)
        base = {"book": query["book"], "id": query["id"]}
        started = time.monotonic()
        page = browser.read(**base)
        opened = time.monotonic() - started
        self.assertEqual(page.run("document.querySelectorAll('#text .seg').length > 6000"), True)
        started = time.monotonic()
        page = browser.read(**base, hash="#U6000")
        page.wait(f"{TOP} === 'U6000'")
        jumped = time.monotonic() - started
        end = time.monotonic() + 10
        ask = {"what": "reading_state", "book": base["book"], "book_id": base["id"]}
        while (desk.ask(ask)["position"] or {}).get("segment") != "U6000":
            self.assertLess(time.monotonic(), end, desk.ask(ask))
            time.sleep(0.05)
        started = time.monotonic()
        page = browser.read(**base)
        page.wait(f"{TOP} === 'U6000'")
        resumed = time.monotonic() - started
        self.assertLess(max(opened, jumped, resumed), 10)
        self.assertEqual(page.troubles, [])


class InProcess:
    """在本进程里敲一条命令，模样和工作台的 Job 一样。"""

    def __init__(self, argv: list[str]) -> None:
        self.got: dict[str, Any] = {"code": None, "said": ""}
        self.action = argv[0]

        def go() -> None:
            self.got.update(zip(("code", "said"), command(*argv)))

        self.thread = threading.Thread(target=go)
        self.thread.start()

    @property
    def running(self) -> bool:
        return self.thread.is_alive()

    def facts(self) -> dict[str, Any]:
        return {"action": self.action, "running": self.running, **self.got}


@unittest.skipIf(EDGE is None, "这台机器没有 Edge，阅读页没有在浏览器里验")
class TestBackFromRevising(ReviseBook):
    """读着改：侧栏里看差异、点头才写，更新以后还在原处，能撤销；请模型复看先看单子，付费的头在确认框里点。
    到改书那一页去的，改完回来还是那一处；新版没出、出了都照实说，不静默换版。"""

    def reading(self, *flags: str) -> tuple[workbench.Desk, Browser, dict[str, str]]:
        """后台的命令在本进程里敲：这本书的页图是 1×1 的小图，另起的进程不认。"""
        own_home(self.addCleanup)
        self.store = self.opened()
        desk = workbench.Desk(workbench.Shelf(self.tmp))
        desk.ledgers["revise"] = self.tmp / "revise.账"

        def start(name: str, action: str, argv: list[str], plan: Any = None) -> dict[str, str]:
            desk.jobs.setdefault(name, []).append(InProcess([action, *argv]))
            return {"book": name}

        desk._start = start
        return desk, Browser(self.addCleanup, desk, *flags), {"book": "revise", "id": self.store.get_book_meta()["book_id"]}

    def test_edit_undo_and_a_paid_look_without_leaving(self) -> None:
        desk, browser, base = self.reading()
        sid = self.sid("On the night of the fourth of March")
        old, text = self.words(sid), SEG.format(sid) + ".querySelector('.text')"
        page = browser.read(**base)
        page.size(1366, 400)
        page.run(f"{text}.scrollIntoView({{block: 'center'}})")
        page.run("new Promise((done) => setTimeout(done, 700))")
        page.run(f"{text}.click(); document.querySelector('#tab-edit').click()")
        area = "document.querySelector('#side textarea')"
        page.wait(area)
        write = "(() => { const a = %s; a.value = a.value.replace(%s, %s); a.dispatchEvent(new Event('input')); document.querySelector('#preview').click(); })()"
        page.run(write % (area, "'夜里'", "'深夜'"))
        page.wait("document.querySelector('#commit')")
        self.assertEqual(page.run("[...document.querySelectorAll('#side .diff')][0].innerHTML"), "三月四日<del>夜里</del><ins>深夜</ins>，燕子号撞上了沙洲。")
        self.assertEqual(self.words(sid), old)  # 看差异不落笔
        was = page.run(f"{text}.getBoundingClientRect().top - document.querySelector('.bar').offsetHeight")
        page.run("document.querySelector('#commit').click()")
        page.wait("location.search.includes('v=v0002')", 30)  # 自己点的更新，好了就换过去
        page.wait(f"{text}.textContent.includes('深夜') && !document.querySelector('#side').hidden")
        page.run("new Promise((done) => setTimeout(done, 700))")
        self.assertAlmostEqual(page.run(f"{text}.getBoundingClientRect().top - document.querySelector('.bar').offsetHeight"), was, delta=3)
        page.wait("document.querySelector('#undo')")
        self.assertIn("已经锁住", page.run("document.querySelector('#side-body').textContent"))

        # 请复看：先看单子，再过发送确认；看单子、取消都不发，确认了只发这一次，交回来的是建议
        before = len(self.sent_since())
        page.run("""(() => { document.querySelector('#ask-model').open = true;
            document.querySelector('#ask-model textarea').value = '“沙洲”是哪里的？'; document.querySelector('#see-offer').click(); })()""")
        page.wait("document.querySelector('#offer')")
        offer = page.run("document.querySelector('#offer').textContent")
        for words in ("第 6 页", "这一次最多（连同出错重发）300 模拟单位", "其中发一次最多占 100", "这一段的原文和译文", "累计上限", "交回来的只是建议"):
            self.assertIn(words, offer)
        self.assertEqual(len(self.sent_since()), before)
        page.run("(() => { const b = document.querySelector('#pay'); b.focus(); b.click(); })()")
        page.wait("document.querySelector('#ask').open")
        sure = page.run("document.querySelector('#ask').textContent")
        for words in ("将发送 1 项：普通 1 项，补发 0 项", "接收方", "第 6 页的整页图", "最多 300 模拟单位", "模拟服务，不扣钱", "授权范围", "不会发送", "不能撤回，可能仍会上传、返回并计费"):
            self.assertIn(words, sure)
        self.assertEqual(page.run("document.activeElement.textContent"), "取消")
        page.key("Escape", 27)
        page.wait("!document.querySelector('#ask').open && document.activeElement.id === 'pay'")
        self.assertEqual(len(self.sent_since()), before)
        page.run("document.querySelector('#pay').click()")
        page.wait("document.querySelector('#ask').open")
        page.run("document.querySelector('#ask-yes').click()")
        page.wait("document.querySelector('[data-advice]')", 30)
        self.assertEqual(len(self.sent_since()), before + 1)
        self.assertIn("深夜", self.words(sid))
        self.assertIn("你先前改定的", page.run("document.querySelector('[data-advice]').textContent"))
        page.run("[...document.querySelectorAll('[data-advice] button')].find((b) => b.textContent === '不采纳').click()")
        page.wait("!document.querySelector('[data-advice]') && document.querySelector('#undo')")

        # 攒着：存下一处，阅读版不动，顶上写明差几处；撤销以后就不差了
        page.run(write % (area, "'燕子号'", "'燕号'"))
        page.wait("document.querySelector('#commit')")
        page.run("(() => { document.querySelector('#side .tick input').checked = true; document.querySelector('#commit').click(); })()")
        page.wait("document.querySelector('#update')?.textContent === '更新阅读版（1 处）'")
        self.assertIn("v=v0002", page.run("location.search"))
        self.assertIn("燕号", self.words(sid))
        page.wait("document.querySelector('#undo')")
        page.run("document.querySelector('#undo').click()")
        page.wait("!document.querySelector('#update')")
        self.assertIn("燕子号", self.words(sid))

        # 写了没存的，换段、关侧栏都留着
        page.wait(area)
        page.run(f"(() => {{ const a = {area}; a.value += '没存的字'; a.dispatchEvent(new Event('input')); }})()")
        page.key("Escape", 27)
        page.wait("document.querySelector('#side').hidden")
        page.run(f"{text}.click()")
        page.wait(f"{area}?.value.endsWith('没存的字')")
        self.assertEqual(page.troubles, [])

    def test_numbers_and_caps_follow_the_workbench(self) -> None:
        """常规读数不跨档进位，未知和零分开；上限写错的说出来，不替读者改数。"""
        _, browser, base = self.reading()
        page = browser.read(**base)
        script = (Path(reader.__file__).parent / "reader.js").read_text(encoding="utf-8")
        block = script.split("/* ---------- 数字", 1)[1].split("*/", 1)[1].split("/* ---------- ", 1)[0]
        got = page.run("(() => { %s; const cap = (t) => { try { return capRead(t, 'Token'); } catch (e) { return e.message; } };"
                       " return [[0, 999, 1000, 85317, 999994, 999999, 1000000, 1000001, null, -1, 1.5].map(short), whole(8409366),"
                       " ['1,000,000', '800K', '1.5M', '80万', '1,00', '1.0005K', '0', ''].map(cap)]; })()" % block)
        self.assertEqual(got[:2], [["0", "999", "1K", "约85.32K", "约999.99K", "<1M", "1M", "约1M", "未知", "未知", "未知"], "8,409,366"])
        self.assertEqual(got[2][:4], ["1000000", "800000", "1500000", "800000"])
        for said, words in zip(got[2][4:], ("格式不对", "不是整数", "必须大于 0", "请填写上限")):
            self.assertIn(words, said)

    def test_round_trip(self) -> None:
        desk, browser, base = self.reading()
        sid = next(s["segment_id"] for s in self.now.snapshot["segments"]
                   if s["role"] == "正文" and self.now.states[s["segment_id"]].translation_version_id)
        old = self.words(sid)
        page = browser.read(**base)
        page.size(1000, 360)
        seg = SEG.format(sid)
        page.run(f"{seg}.querySelector('.text').click(); document.querySelector('#tab-edit').click()")
        page.wait("document.querySelector('#side a.wrong')")
        page.run("document.querySelector('#side a.wrong').click()")
        page.wait(f"location.hash.startsWith('#/book/revise/revise/{sid}?v=v0001&from=read')")

        def position() -> dict[str, Any]:
            return desk.ask({"what": "reading_state", "book": base["book"], "book_id": base["id"]})["position"] or {}

        end = time.monotonic() + 10
        while position().get("segment") != sid:
            self.assertLess(time.monotonic(), end, position())
            time.sleep(0.05)

        self.change(sid, old + "（读者改过这一句）")
        banner = "document.querySelector('#banner').textContent"
        page = browser.read(**base, v="v0001", hash=f"#{sid}")
        page.wait(f"{banner}.includes('阅读版还未更新') && {TOP} === '{sid}'")
        self.assertNotIn("读者改过这一句", page.run(f"{seg}.textContent"))  # 读的仍是发布过的那一版

        self.assertEqual(self.make().web_version, "v0002")
        page = browser.read(**base, v="v0001", hash=f"#{sid}")
        page.wait(f"{banner}.includes('已出 v0002')")
        self.assertIn("v=v0001", page.run("location.search"))
        page.run("document.querySelector('#see-latest').click()")
        page.wait(f"location.search.includes('v=v0002') && {banner}.includes('改过了') && {TOP} === '{sid}'")
        self.assertIn("读者改过这一句", page.run(f"{seg}.textContent"))

        # 记着的段首和这一版对不上（另一份书的记录）：带链接也不跳。先离开阅读页：走的时候它会再存一次自己的位置
        page.call("Page.navigate", url="about:blank")
        page.wait("location.href === 'about:blank'")
        time.sleep(0.5)
        desk.do({"action": "keep_reading", "book": base["book"], "book_id": base["id"], "v": "v0002", "segment": sid,
                 "head": "别的书里的字", "ratio": 0})
        page = browser.read(**base, v="v0002", hash=f"#{sid}")
        page.wait(f"{banner}.includes('对不上')")
        self.assertEqual(page.run("scrollY"), 0)
        self.assertEqual(page.troubles, [])


if __name__ == "__main__":
    unittest.main()
