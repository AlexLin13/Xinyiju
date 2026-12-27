"""原件真排版：现编一个排版.exe，一次把各种格式走一遍，独立核页、字、图、方向，并证明书里的东西出不了门、跑不了。

预期全是手写的。要系统自带的 csc 和 WebView2 运行时。
"""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_intake import old_scan
from tests.test_intake import samples as S
from xinyiju import intake
from xinyiju.config import PageImageConfig
from xinyiju.intake_docs import Item
from xinyiju.page_images import _decode_png_rgb, render_full_page

SMALL = PageImageConfig(page_image_long_side_px=400)


def picture(pdf: bytes, page: int):
    rgb, width, height = _decode_png_rgb(render_full_page(pdf, page, SMALL).png_bytes)
    return rgb, width, height


def at(pdf: bytes, page: int, x: float, y: float) -> tuple[int, int, int]:
    rgb, width, height = picture(pdf, page)
    start = (int(y * height) * width + int(x * width)) * 3
    return tuple(rgb[start:start + 3])


def holds(pdf: bytes, page: int, colour) -> bool:
    rgb, _, _ = picture(pdf, page)
    return bytes(colour) * 8 in rgb


def texts(pdf: bytes) -> list[str]:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(pdf)
    try:
        return [" ".join(page.get_textpage().get_text_bounded().split()) for page in document]
    finally:
        document.close()


class Listener:
    """回环上的一只耳朵：谁敲过门都记下来。"""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.hits, self.stop = 0, False
        self.thread = threading.Thread(target=self._wait, daemon=True)
        self.thread.start()

    def _wait(self) -> None:
        while not self.stop:
            try:
                client, _ = self.sock.accept()
            except OSError:
                continue
            self.hits += 1
            client.close()

    def close(self) -> None:
        self.stop = True
        self.thread.join()
        self.sock.close()


# 占住一个数据目录的小程序：照外壳的样子用自己的开法起网页组件，只挂在收消息的窗口上，不上屏。成了说 READY，等标准输入断开就走。
HOLDER = """
using System; using System.Threading; using System.Windows.Forms; using Microsoft.Web.WebView2.Core;
static class Holder {
    [STAThread] static int Main(string[] args) {
        int code = 0; CoreWebView2Controller held = null;
        var context = new WindowsFormsSynchronizationContext(); SynchronizationContext.SetSynchronizationContext(context);
        context.Post(async delegate {
            try {
                var env = await CoreWebView2Environment.CreateAsync(null, args[0], new CoreWebView2EnvironmentOptions(args[1]));
                held = await env.CreateCoreWebView2ControllerAsync(new IntPtr(-3));
                Console.WriteLine("READY");
                new Thread(() => { Console.In.ReadToEnd(); context.Post(delegate { held.Close(); Application.ExitThread(); }, null); }).Start();
            } catch (Exception e) { Console.WriteLine("0x" + e.HResult.ToString("X8")); code = 1; Application.ExitThread(); }
        }, null);
        Application.Run(); return code;
    }
}
"""


class RenderBesideTheShellTest(unittest.TestCase):
    def test_the_renderer_never_shares_a_folder_someone_holds(self):
        """真遇到过的一回：数据目录统一指到一处，外壳开着占住它，排版也被带过去，报 0x8007139F。现在排版只用自己的。"""
        root = make_temp_dir("持夹_")
        self.addCleanup(rmtree_safe, root)  # 占着夹的那个浏览器退得慢，等它放手再清
        exe = intake.build_renderer(root / "排版")
        source, holder = root / "holder.cs", root / "排版" / "holder.exe"
        source.write_text(HOLDER, encoding="utf-8")
        framework = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        subprocess.run([str(framework), "/nologo", "/platform:x64", "/codepage:65001", f"/out:{holder}", "/r:System.Windows.Forms.dll",
                        f"/r:{exe.parent / 'Microsoft.Web.WebView2.Core.dll'}", str(source)], check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        shared = root / "大家的数据目录"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("WEBVIEW2_")}

        def hold(flag: str) -> subprocess.Popen:
            started = subprocess.Popen([str(holder), str(shared), flag], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=clean, creationflags=subprocess.CREATE_NO_WINDOW)
            self.addCleanup(started.communicate)  # 收走管子，它自己就退
            return started

        first = hold("--disable-background-networking")
        self.assertEqual(b"READY", first.stdout.readline().strip())
        other = hold("--disable-background-networking --hide-scrollbars")  # 对照：同一个夹、另一种开法，真的起不来
        self.assertEqual(b"0x8007139F", other.stdout.readline().strip())
        book = root / "b.epub"
        book.write_bytes(S.epub([("a.xhtml", S.xhtml("<p>Рядом.</p>"), True)]))
        with mock.patch.object(intake, "renderer", lambda: exe), mock.patch.dict(os.environ, {"WEBVIEW2_USER_DATA_FOLDER": str(shared)}):
            self.assertEqual(["Рядом."], texts(intake.prepare([book], root / "work").pdf))
        self.assertIsNone(first.poll(), "占着的那一个一直没有动过")


def leftovers(work: Path) -> list[Path]:
    """作业夹里没清掉的文件。只放过网页组件自己的缓存：intake-某次/profile/EBWebView 底下的；别处同名的夹不算。"""
    def cache(parts: tuple[str, ...]) -> bool:
        return len(parts) > 3 and parts[0].startswith("intake-") and parts[1:3] == ("profile", "EBWebView")

    return [p for p in work.rglob("*") if p.is_file() and not cache(p.relative_to(work).parts)]


class LeftoversTest(unittest.TestCase):
    def test_only_the_real_cache_is_let_off(self):
        work = make_temp_dir("残留_")
        self.addCleanup(rmtree_safe, work)
        cache = work / "intake-1" / "profile" / "EBWebView" / "Default" / "c"
        strays = [work / "intake-1" / "EBWebView" / "书稿.xhtml", work / "intake-1" / "site" / "EBWebView" / "书稿.xhtml",
                  work / "EBWebView" / "书稿.txt", work / "intake-1" / "site" / "profile" / "EBWebView" / "书稿.xhtml",
                  work / "intake-1" / "profile" / "书稿.pdf"]
        for path in (cache, *strays):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        self.assertEqual(sorted(strays), sorted(leftovers(work)))


class IntakeRenderTest(unittest.TestCase):
    def test_every_format_becomes_stable_pages(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        exe = intake.build_renderer(self.dir / "排版")
        patch = mock.patch.object(intake, "renderer", lambda: exe)
        patch.start()
        self.addCleanup(patch.stop)

        with self.subTest("TXT"):
            self.check_text()
        with self.subTest("DOCX"):
            self.check_word()
        with self.subTest("EPUB"):
            self.check_epub()
        with self.subTest("图片"):
            self.check_pictures()
        with self.subTest("什么都出不去、跑不了"):
            self.check_sealed()
        with self.subTest("不听外面指定的数据目录"):
            self.check_own_profile()
        with self.subTest("无字扫描页"):
            data = old_scan.scanned_pdf(self.dir, dpi=100)
            self.assertEqual(["", "", ""], texts(data))
            self.assertEqual({1, 2, 3}, {block["page"] for block in old_scan.expected()})
        self.assertEqual([], leftovers(self.dir / "work"), "书的材料要清干净；网页组件自己晚放手的缓存不算")

    def prepare(self, name: str, data: bytes) -> intake.Prepared:
        path = self.dir / name
        path.write_bytes(data)
        return intake.prepare([path], self.dir / "work")

    def check_text(self):
        source = "ПЕРВАЯ\n\n\tѣ ѳ ѵ і ё ſ αβγ 😀\n<script>alert(1)</script>\n" + "строка\n" * 40 + "ПОСЛЕДНЯЯ\n\fНОВЫЙ ЛИСТ\n"
        done = self.prepare("t.txt", source.encode())
        words = texts(done.pdf)
        self.assertEqual(3, len(words))
        self.assertTrue(words[0].startswith("ПЕРВАЯ ѣ ѳ ѵ і ё ſ αβγ 😀 <script>alert(1)</script> строка"))
        self.assertTrue(words[1].endswith("строка ПОСЛЕДНЯЯ"))
        self.assertEqual("НОВЫЙ ЛИСТ", words[2])
        self.assertEqual(40, " ".join(words).count("строка"))
        self.assertEqual((True, ["程序排的第 1 页", "程序排的第 2 页", "程序排的第 3 页"]), (done.generated, [o["from"] for o in done.origins]))
        again = self.prepare("t.txt", source.encode())
        self.assertEqual([picture(done.pdf, n) for n in (1, 2, 3)], [picture(again.pdf, n) for n in (1, 2, 3)])

    def check_word(self):
        cell = lambda text, props="": f"<w:tc><w:tcPr>{props}</w:tcPr>{S.p(text)}</w:tc>"
        body = ('<w:p><w:r><w:t>Слово</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
                + "<w:tbl><w:tr>" + cell("шапка", '<w:gridSpan w:val="2"/>') + "</w:tr><w:tr>" + cell("лево") + cell("право") + "</w:tr></w:tbl>"
                + '<w:p><w:r><w:br w:type="page"/><w:drawing><wp:inline><wp:extent cx="2540000" cy="1270000"/><a:blip r:embed="rId9"/>'
                  "</wp:inline></w:drawing></w:r></w:p>" + S.p("КОНЕЦ"))
        done = self.prepare("w.docx", S.docx(body))
        words = texts(done.pdf)
        self.assertEqual(2, len(words))
        self.assertEqual("Слово 1 1 Подстрочное примечание о ѣ. шапка лево право", words[0])
        self.assertEqual("КОНЕЦ", words[1])
        self.assertTrue(holds(done.pdf, 2, S.RED))
        self.assertFalse(holds(done.pdf, 1, S.RED))

    def check_epub(self):
        cover = S.png(40, 40, lambda x, y: S.BLUE)
        first = S.xhtml('<h1>Первая</h1><p>начало<a epub:type="noteref" href="n.xhtml#a">1</a></p><p><img src="i/c.png"/></p>',
                        '<link rel="stylesheet" href="s.css"/>')
        second = S.xhtml("<h1>Вторая</h1><table><tr><td>" + "Щ" * 200 + "</td></tr></table><p>финал</p>")
        note = S.xhtml('<aside epub:type="footnote" id="a"><p>1 Сноска.</p></aside>')
        done = self.prepare("e.epub", S.epub(
            [("a.xhtml", first, True), ("b.xhtml", second, True), ("n.xhtml", note, False)],
            extra={"OPS/i/c.png": cover, "OPS/s.css": "h1{color:#008000}body{width:2000px}aside{display:none}@page{size:30in 30in}"}))
        words = texts(done.pdf)
        self.assertEqual(["Первая начало1", "Вторая", "1 Сноска."], [words[0], words[1][:6], words[2]])
        self.assertEqual(200, words[1].count("Щ"), "比纸宽的长串要折行，不许切掉")
        self.assertTrue(words[1].endswith("финал"))
        self.assertTrue(holds(done.pdf, 1, S.BLUE))
        self.assertEqual(["EPUB 里的 OPS/a.xhtml《Первая》的第 1 页（程序排的第 1 页）", "EPUB 里的 OPS/b.xhtml《Вторая》的第 1 页（程序排的第 2 页）"],
                         [o["from"] for o in done.origins[:2]])
        with self.assertRaisesRegex(intake.CannotTake, "图片显示不出来"):
            self.prepare("bad.epub", S.epub([("a.xhtml", S.xhtml('<p><img src="x.png"/></p>'), True)], extra={"OPS/x.png": b"not a picture"}))
        wide = S.xhtml('<div style="position:absolute;left:900px">далеко</div>')
        with self.assertRaisesRegex(intake.CannotTake, "比纸宽"):
            self.prepare("wide.epub", S.epub([("a.xhtml", wide, True)]))
        left = S.xhtml('<p style="margin-left:-3em">Начало строки за краем листа.</p>')  # 往左露一半，不算进滚动宽度
        with self.assertRaisesRegex(intake.CannotTake, "比纸宽"):
            self.prepare("left.epub", S.epub([("a.xhtml", left, True)]))
        hung = S.xhtml('<p style="text-indent:-2em;padding-left:2em">Висячий отступ.</p><span style="position:absolute;left:-9999px">для чтеца</span>')
        self.assertEqual(1, len(texts(self.prepare("hung.epub", S.epub([("a.xhtml", hung, True)])).pdf)))

    def check_pictures(self):
        half = lambda x, y: (*S.RED, 255) if x < 20 else (0, 0, 0, 0)
        done = self.prepare("a.png", S.png(40, 20, half, alpha=True, dpi=100))
        self.assertEqual((S.RED, S.WHITE), (at(done.pdf, 1, 0.25, 0.5), at(done.pdf, 1, 0.75, 0.5)))

        done = self.prepare("a.webp", S.webp(40, 20, S.RED, S.BLUE, lambda x, y: x >= 20))
        self.assertEqual((S.RED, S.BLUE), (at(done.pdf, 1, 0.25, 0.5), at(done.pdf, 1, 0.75, 0.5)))

        left_red = bytes((255, 0, 0) * 20 + (0, 255, 0) * 20) * 20
        frames = [(40, 20, left_red, {}), (8, 4, bytes(32), {254: 1}), (40, 20, bytes(800), {}), (40, 20, left_red, {274: 6})]
        done = self.prepare("a.tif", S.tiff(frames))
        self.assertEqual(["a.tif 第 1 帧", "a.tif 第 2 帧", "a.tif 第 3 帧"], [o["from"] for o in done.origins])
        self.assertEqual((S.RED, S.GREEN), (at(done.pdf, 1, 0.25, 0.5), at(done.pdf, 1, 0.75, 0.5)))
        self.assertEqual(S.BLACK, at(done.pdf, 2, 0.5, 0.5))
        _, width, height = picture(done.pdf, 3)
        self.assertEqual((200, 400), (width, height))
        self.assertEqual((S.RED, S.GREEN), (at(done.pdf, 3, 0.5, 0.25), at(done.pdf, 3, 0.5, 0.75)))

    def check_own_profile(self):
        """机器上给 WebView2 统一指定了数据目录时，外壳开着就占着那个夹；排版要是也用它，开法不同，必报 0x8007139F。

        这里不真起外壳：那个夹从头到尾没有人动过，就是没有用它。真外壳占着的那一种没有写成用例。
        """
        shared = self.dir / "大家的数据目录"
        with mock.patch.dict(os.environ, {"WEBVIEW2_USER_DATA_FOLDER": str(shared), "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--remote-debugging-port=0"}):
            self.assertEqual(["Одна."], texts(self.prepare("own.epub", S.epub([("a.xhtml", S.xhtml("<p>Одна.</p>"), True)])).pdf))
        self.assertFalse(shared.exists())

    def check_sealed(self):
        """绕过清理，直接把带脚本和外链的页交给排版.exe：它自己也得拦得住。"""
        ear = Listener()
        self.addCleanup(ear.close)
        url = f"http://127.0.0.1:{ear.sock.getsockname()[1]}"
        root = self.dir / "sealed"
        (root / "site").mkdir(parents=True)
        (self.dir / "secret.txt").write_text("secret", encoding="utf-8")
        page = S.xhtml(
            f'<p onclick="x()">safe</p><iframe src="{url}/frame"></iframe><iframe src="../secret.txt"></iframe>'
            f'<script>document.body.append("RAN"); fetch("{url}/fetch")</script><script src="{url}/s.js"></script>'
            f'<object data="{url}/o"></object><div style="width:10px;height:10px;background:url({url}/bg.png)"></div>',
            f'<link rel="stylesheet" href="{url}/a.css"/><link rel="preconnect" href="{url}"/><link rel="prefetch" href="{url}/p"/>'
            f'<meta http-equiv="refresh" content="0;url={url}/refresh"/><style>@import "{url}/i.css";'
            f'@font-face{{font-family:f;src:url({url}/f.woff)}}p{{font-family:f,serif}}</style>')
        (root / "site" / "p.xhtml").write_text(page, encoding="utf-8")
        pdf, _, _ = intake._typeset([Item("p.xhtml", "")], root)
        self.assertEqual(["safe"], texts(pdf))
        self.assertEqual(0, ear.hits)
        self.assertFalse((root / "profile").exists(), "浏览器用户数据用完要删")


if __name__ == "__main__":
    unittest.main()
