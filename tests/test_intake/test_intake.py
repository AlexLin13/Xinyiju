"""原件接收的轻测：不起任何进程。版面印得对不对在 test_integration/test_intake_render.py。"""

from __future__ import annotations

import base64
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from tests.test_intake import samples as S
from tests.test_page_images.test_page_images import _ENCRYPTED_PDF_B64
from xinyiju import intake, intake_docs
from xinyiju.page_images import render_full_page

X = "{http://www.w3.org/1999/xhtml}"


class IntakeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def refused(self, name, data, said):
        with self.assertRaises(intake.CannotTake) as caught:
            intake.prepare([self.file(name, data)], self.dir / "work")
        self.assertIn(said, str(caught.exception), name)

    def test_late_renderer_release(self):
        root = self.dir / "work"
        root.mkdir()
        keep = self.file("work/留着", b"keep")
        remove = intake.shutil.rmtree
        attempts = []

        def busy_once(path, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                if not kwargs.get("ignore_errors"):
                    raise PermissionError("排版刚退出，临时文件尚未释放")
                return
            remove(path, **kwargs)

        with mock.patch.object(intake.shutil, "rmtree", side_effect=busy_once):
            self.refused("坏.pdf", b"wrong", "")
        self.assertEqual(list(root.iterdir()), [keep])
        self.assertEqual(keep.read_bytes(), b"keep")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])

    def test_jpeg_pages_order_direction_and_pdf_passthrough(self):
        # 16×8 的图，左半黑右半白。方向 6＝顺时针转 90 度看：黑在上。方向 3＝倒过来：黑在右
        halves = lambda c, r: 0 if c == 0 else 255
        paths = [self.file("p10.jpg", S.jpeg(2, 1, halves, orientation=3)), self.file("p2.jpg", S.jpeg(2, 1, halves, orientation=6))]
        ordered = sorted(paths, key=lambda p: intake.natural_order([q.name for q in paths]).index(p.name))
        done = intake.prepare(ordered, self.dir / "work")
        self.assertEqual(["p2.jpg", "p10.jpg"], [o["from"] for o in done.origins])
        self.assertEqual(("jpeg", False, ["p2.jpg", "p10.jpg"]), (done.format, done.generated, [n for n, _ in done.sources]))
        self.assertIn(paths[0].read_bytes(), done.pdf)  # 原样嵌入，没有重新压缩

        def dark(page, x, y):
            from xinyiju.page_images import _decode_png_rgb
            from xinyiju.config import PageImageConfig
            image = render_full_page(done.pdf, page, PageImageConfig(page_image_long_side_px=64))
            rgb, width, height = _decode_png_rgb(image.png_bytes)
            return (width, height), rgb[(int(y * height) * width + int(x * width)) * 3] < 128

        self.assertEqual(((32, 64), True), dark(1, 0.5, 0.2))
        self.assertEqual(((32, 64), False), dark(1, 0.5, 0.8))
        self.assertEqual(((64, 32), False), dark(2, 0.2, 0.5))
        self.assertEqual(((64, 32), True), dark(2, 0.8, 0.5))
        again = intake.prepare(ordered, self.dir / "work")
        self.assertEqual(done.pdf, again.pdf)
        kept = intake.prepare(self.file("x.pdf", done.pdf), self.dir / "work")
        self.assertEqual((done.pdf, "pdf", ["x.pdf 第 1 页", "x.pdf 第 2 页"]), (kept.pdf, kept.format, [o["from"] for o in kept.origins]))
        self.assertEqual([], list((self.dir / "work").iterdir()))

    def test_a_stopped_renderer_says_where_and_keeps_the_jargon_apart(self):
        """排版程序报的两行：停在哪一步、错误码、版本各归各位；英文报错不进给读者的话，书里哪张图坏了要进。"""
        cases = (
            ("ERR fail COMException bad state (0x8007139F)\nAT 开排版页|0x8007139F|159.0.1\n", ("开排版页", "taken", "0x8007139F", "159.0.1", False), "数据目录正被别的程序占着", "COMException"),
            ("ERR fail IOException 某个本机位置\nAT 印第 2 份|0x80070020|159.0.1\n", ("印第 2 份", "fail", "0x80070020", "159.0.1", False), "没有排出页面", "某个本机位置"),
            ("ERR image a.xhtml pic.png\nAT 量第 1 份的版面||159.0.1\n", ("量第 1 份的版面", "image", "", "159.0.1", True), "图片显示不出来（文件坏了或格式不支持），硬排会少一幅。请换一份完好的文件。（a.xhtml pic.png）", "ERR"),
            ("", ("启动排版组件", "退出码 1", "", "", False), "没有排出页面", "退出码"))
        for told, facts, said, never in cases:
            with self.subTest(told), mock.patch.object(intake, "renderer", lambda: self.dir / "x"), \
                    mock.patch.object(intake.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", told.encode())), self.assertRaises(intake.RenderFault) as caught:
                intake._run("打印", {}, self.dir)
            fault = caught.exception
            self.assertEqual((fault.stage, fault.code, fault.hresult, fault.runtime, fault.about_book), facts)
            self.assertIn(said, str(fault))
            self.assertNotIn(never, str(fault))

    def test_refusals_say_why(self):
        self.refused("a.doc", b"\xd0\xcf\x11\xe0xx", "另存为 DOCX")
        self.refused("a.docm", S.docx(S.p("x")), "宏")
        self.refused("a.mobi", b"BOOKMOBI", "能接的是")
        self.refused("a.pdf", b"%PDF-1.7 broken", "打不开")
        self.refused("a.jpg", S.jpeg(1, 1, lambda c, r: 0)[:-2], "不完整")
        self.refused("a.png", S.png(1, 1, lambda x, y: S.RED, extra=S._chunk(b"acTL", bytes(8))), "动图")
        self.refused("huge.png", b"\x89PNG\r\n\x1a\n" + S._chunk(b"IHDR", (20000).to_bytes(4, "big") * 2 + bytes(5)) + S._chunk(b"IEND", b""), "太大")
        self.refused("ru.txt", "Во поле берёза стояла, во поле кудрявая стояла.".encode("cp1251"), "UTF-8")
        self.refused("koi.txt", "Во поле берёза стояла, во поле кудрявая стояла.".encode("koi8-r"), "UTF-8")
        self.refused("fr.txt", "Très élégant, déjà vu à côté de la fenêtre.".encode("latin-1"), "UTF-8")
        self.refused("bin.txt", "abc".encode("utf-16-le"), "不是文字")
        self.refused("empty.txt", b" \n ", "一个字也没有")
        self.refused("a.docx", b"\xd0\xcf\x11\xe0" + bytes(64), "密码")
        math = "<w:p><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></w:p>"
        self.refused("m.docx", S.docx(math), "公式")
        self.refused("r.docx", S.docx('<w:p><w:ins w:id="1"><w:r><w:t>新</w:t></w:r></w:ins></w:p>'), "修订")
        self.refused("c.docx", S.docx('<w:p><w:r><w:drawing><c:chart xmlns:c="urn:c"/></w:drawing></w:r></w:p>'), "图表")
        self.refused("s.docx", S.docx('<w:p><w:r><w:drawing><wp:inline/></w:drawing></w:r></w:p>'), "自选图形")
        self.refused("f.docx", S.docx('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> DATE </w:instrText></w:r>'
                                      '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'), "还没算出结果的域")
        self.refused("l.docx", S.docx('<w:p><w:r><w:drawing><a:blip r:link="rId404"/></w:drawing></w:r></w:p>'), "图片找不到")
        page = S.xhtml('<p>x<img src="gone.png"/></p>')
        self.refused("g.epub", S.epub([("a.xhtml", page, True)]), "缺了图片")
        self.refused("w.epub", S.epub([("a.xhtml", S.xhtml('<img src="http://example.invalid/a.png"/>'), True)]), "书外面")
        ok = [("a.xhtml", S.xhtml("<p>x</p>"), True)]
        lock = ('<encryption xmlns="e"><EncryptedData><EncryptionMethod Algorithm="urn:aes"/><CipherData>'
                '<CipherReference URI="OPS/a.xhtml"/></CipherData></EncryptedData></encryption>')
        self.refused("d.epub", S.epub(ok, extra={"META-INF/encryption.xml": lock}), "加了密")
        self.refused("x.epub", S.epub(ok, metadata='<meta property="rendition:layout">pre-paginated</meta>'), "固定版式")
        upright = S.xhtml("<p>x</p>", "<style>body{writing-mode:vertical-rl}</style>")
        self.refused("v.epub", S.epub([("a.xhtml", upright, True)]), "竖排")
        self.refused("t.epub", S.pack({"../evil": "x"}), "越出书本")
        bomb = '<?xml version="1.0"?><!DOCTYPE c [<!ENTITY a "aaaaaaaaaa">]><container>&a;</container>'
        self.refused("b.epub", S.pack({"META-INF/container.xml": bomb}), "实体")
        self.assertEqual([], list((self.dir / "work").iterdir()))

    def test_locked_missing_linked_and_macro_parts_are_refused_not_dropped(self):
        """加密、缺资源、指到书外面的、带宏带嵌入的：每一样都停下说明，不悄悄排少一块。"""
        def locked(data):  # 压缩包里每个文件的“加了密”那一位
            out = bytearray(data)
            for mark, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
                found = out.find(mark)
                while found >= 0:
                    out[found + at] |= 1
                    found = out.find(mark, found + 4)
            return bytes(out)

        picture = '<w:p><w:r><w:drawing><a:blip r:link="rId7"/></w:drawing></w:r></w:p>'
        linked = S.rels(("rId7", "image", "gone.png")).replace("/></Rel", ' TargetMode="External"/></Rel')
        ok = [("a.xhtml", S.xhtml("<p>x</p>"), True)]
        self.refused("p.pdf", base64.b64decode(_ENCRYPTED_PDF_B64), "有密码")
        self.refused("p.docx", locked(S.docx(S.p("x"))), "有密码")
        self.refused("p.epub", locked(S.epub(ok)), "有密码")
        self.refused("half.epub", S.epub(ok)[:-40], "打不开")
        self.refused("drm.epub", S.epub(ok, extra={"META-INF/rights.xml": "<r/>"}), "版权保护")
        self.refused("link.docx", S.docx(picture, more={"word/_rels/document.xml.rels": linked}), "链接到文件外面")
        self.refused("gone.docx", S.docx('<w:p><w:r><w:footnoteReference w:id="9"/></w:r></w:p>'), "找不到注文")
        self.refused("macro.docx", S.docx(S.p("x"), more={"word/vbaProject.bin": b"x"}), "带宏")
        self.refused("frame.epub", S.epub([("a.xhtml", S.xhtml('<iframe src="http://example.invalid/"></iframe>'), True)]), "嵌入的内容")
        self.refused("lost.epub", S.pack({"META-INF/container.xml": '<container xmlns="c"><rootfiles><rootfile full-path="b.opf"/></rootfiles></container>',
                                          "b.opf": '<package xmlns="p"><manifest><item id="a" href="gone.xhtml" media-type="application/xhtml+xml"/></manifest>'
                                                   '<spine><itemref idref="a"/></spine></package>'}), "缺了文件")
        with self.assertRaisesRegex(intake.CannotTake, "一次只能交一本书"):
            intake.prepare([self.file("1.png", S.png(1, 1, lambda x, y: S.RED)), self.file("2.txt", "字".encode())], self.dir / "work")
        self.assertEqual([], list((self.dir / "work").iterdir()))

    def test_text_encodings_and_lines(self):
        for data in ("中文的一段话，是这样的。\n  缩进".encode("gb18030"), "中文的一段话，是这样的。\n  缩进".encode("utf-16")):
            self.assertEqual("中文的一段话，是这样的。\n  缩进", intake_docs.decode_text(data))
        items, _ = intake_docs.text_items("甲\n\n\t<script>x</script>\u200b\n\f乙\n".encode(), self.dir)
        tree = ET.parse(self.dir / items[0].page)
        pages = tree.findall(f"{X}body/{X}div")
        self.assertEqual([["甲", None, "\t<script>x</script>\u200b"], ["乙"]], [[p.text for p in d] for d in pages])
        self.assertEqual("brk", pages[1].get("class"))

    def asked(self, data):
        """要读者选才对：不给字，也不先替读者选。交回对照用的资料。"""
        with self.assertRaises(intake_docs.NeedsEncoding, msg=data[:60]) as caught:
            intake_docs.decode_text(data)
        look = caught.exception.look
        self.assertEqual((True, "", ("utf-8", "gb18030")), look[:3])
        self.assertEqual(look, intake_docs.look_text(data))
        return look

    def test_text_that_reads_two_ways_is_shown_not_guessed(self):
        """同一串字节两种编码都读得通：摆出两种读法请读者选，选了哪种就照哪种读，别的字一个不变。"""
        look = self.asked(b"Name=\xc2\xa1\nPort and lamp.\n")
        self.assertEqual(((("Name=", ("¡", "隆"), ""),), 1, False), look[3:])
        look = self.asked("Interview with Mr. 路平, 1998. Mr. 目 left.".encode("gb18030"))
        self.assertEqual((("Interview with Mr. ", ("·ƽ", "路平"), ", 1998. Mr. "), (", 1998. Mr. ", ("Ŀ", "目"), " left.")), look.pieces)
        for data, utf8, chinese in ((b"Name=\xc2\xa1\r\n", "Name=¡\r\n", "Name=隆\r\n"), (b"caf\xc3\xa9", "café", "caf茅")):
            self.assertEqual(utf8, intake_docs.decode_text(data, "utf-8"))
            self.assertEqual(chinese, intake_docs.decode_text(data, "gb18030"))
        self.assertEqual((False, "gb18030"), intake_docs.look_text(b"Name=\xc2\xa1", "gb18030")[:2])
        for encoding, word in (("utf-8", "¡"), ("gb18030", "隆")):
            items, notes = intake_docs.text_items(b"Name=\xc2\xa1", self.dir, encoding)
            self.assertIn(f"<p>Name={word}</p>", (self.dir / items[0].page).read_text(encoding="utf-8"))
        # 没有接上选择的地方也只会停下说明，不会猜一个往下排
        self.refused("n.txt", b"Name=\xc2\xa1", "对照着选一种")

    def test_every_two_byte_character_with_two_readings_is_asked(self):
        """两字节、两种编码都读得通的一共 1,920 个，单独夹在英文里，一个也不许悄悄定。"""
        pairs = [bytes([a, b]) for a in range(0xC2, 0xE0) for b in range(0x80, 0xC0)]
        self.assertEqual(1920, len(pairs))
        for pair in pairs:
            for data in (b"Name=" + pair, b"Written by Zhang" + pair + b" in 1998."):
                with self.assertRaises(intake_docs.NeedsEncoding, msg=data) as caught:
                    intake_docs.decode_text(data)
                self.assertEqual((pair.decode("utf-8"), pair.decode("gb18030")), caught.exception.look.pieces[0].readings)

    def test_ordinary_text_is_not_asked(self):
        """平常的中文、整段的西文和别的文字照旧直接读；下面标了真的几句，两种编码确实都读得通。"""
        for text, both in (("Do not exceed 5 mg.", True), ("他在港口等船，天色已经晚了。", False), ("中文", True), ("你好世界", True), ("これはテスト", True),
                           ("Señor José pagó £5 por el café.", True), ("Müller fährt für Brüder nach Köln.", True), ("The café was naïve.", True),
                           ("Très élégant, déjà vu à côté de la fenêtre.", True), ("¡Hola! ¿Qué tal, señor?", True), ("MÜLLER GRÖSSE ÄRGER", True),
                           ("It’s fine.", True), ("Tiếng Việt Nam rất đẹp", True), ("Привет, мир", True), ("Во поле берёза стояла.", True),
                           ("Καλημέρα κόσμε", True), ("สวัสดีครับ ชาวโลก", True)):
            with self.subTest(text):
                data = text.encode("utf-8")
                self.assertEqual(text, intake_docs.decode_text(data))
                self.assertEqual((False, "utf-8"), intake_docs.look_text(data)[:2])
                if both:
                    data.decode("gb18030")
                else:
                    self.assertRaises(UnicodeDecodeError, data.decode, "gb18030")
        chinese = "他在港口等船，天色已经晚了。一句 English 夹在中间。"
        self.assertEqual(chinese, intake_docs.decode_text(chinese.encode("gb18030")))
        self.assertEqual((False, "gb18030"), intake_docs.look_text(chinese.encode("gb18030"))[:2])
        self.assertEqual("Name=¡", intake_docs.decode_text(b"\xef\xbb\xbfName=\xc2\xa1"))  # 开头写明了编码的不问

    def test_thin_evidence_is_asked(self):
        """单凭一处说不准：孤零零的重音、符号，和真有可能是中文人名的，都问。"""
        for text in ("café", "Müller", "Zoë and Noël", "£5 and £6", "20°C", "© 2020", "5\u00a0mg", "мама", "莎士比亚"):
            with self.subTest(text):
                self.asked(text.encode("utf-8"))
        for text in ("平目", "Li毛 and Wang梅", "Zhang毛, foo毛bar", "魏维伟 and 魏伟为", "谢小雪", "陳宏偉", "雲宏偉", "璐红喆", "璐锋喆", "鈺紅"):
            with self.subTest(text):
                self.assertIn(text.split()[0].strip(","), "".join(p.before + p.readings[1] + p.after for p in self.asked(text.encode("gb18030")).pieces))

    def test_a_chosen_encoding_is_kept_or_refused(self):
        """读者选定的读不通、和文件开头写明的相反、或者不是这两种，都拒绝，不改用别的。"""
        for data, encoding, said in (("他在港口等船。".encode("gb18030"), "utf-8", "UTF-8 读不通"), ("字".encode("utf-8"), "gb18030", "GB18030 读不通"),
                                     (b"\xef\xbb\xbfName=\xc2\xa1", "gb18030", "写明了是 UTF-8"), ("字".encode("utf-16"), "utf-8", "写明了是 UTF-16"),
                                     (b"Name=\xc2\xa1", "big5", "不认识"), ("Во поле берёза".encode("cp1251"), "gb18030", "认不准"),
                                     (b"Name=\x00\xc2\xa1", "gb18030", "不是文字"), (b"Name=\x00\xc2\xa1", "", "不是文字"), (b"\xc2\xa0", "utf-8", "一个字也没有")):
            with self.subTest(data=data, encoding=encoding), self.assertRaises(intake_docs.CannotTake) as caught:
                intake_docs.decode_text(data, encoding)
            self.assertNotIsInstance(caught.exception, intake_docs.NeedsEncoding)
            self.assertIn(said, str(caught.exception))
        self.assertEqual("他在港口等船。", intake_docs.decode_text("他在港口等船。".encode("gb18030"), "gb18030"))
        self.assertEqual("abc", intake_docs.decode_text(b"abc", "gb18030"))

    def test_a_big_file_gives_a_short_comparison(self):
        """几百万处不同也只摆几处、数到上限就停；一处特别长的截短。"""
        class Counted:
            def __init__(self, pattern):
                self.pattern, self.seen = pattern, 0

            def finditer(self, data):
                for match in self.pattern.finditer(data):
                    self.seen += 1
                    yield match

        runs, accents = Counted(intake_docs._GB_RUN), Counted(intake_docs._ACCENTED)
        lines = b"".join(b"Name%d=\xc3\xa9\n" % n for n in range(300_000))
        with mock.patch.object(intake_docs, "_GB_RUN", runs), mock.patch.object(intake_docs, "_ACCENTED", accents):
            look = intake_docs.look_text(lines)
        self.assertEqual((True, 6, 1000, True), (look.needs_choice, len(look.pieces), look.total, look.more))
        self.assertEqual(("Name5=", ("é", "茅"), ""), look.pieces[5])
        self.assertLessEqual(runs.seen, 1001)
        self.assertLessEqual(accents.seen, 20_000)
        look = self.asked(b"x" * 1000 + b"\xc2\xa1" * 1_000_000 + b"y" * 1000)
        self.assertEqual(((("x" * 24, ("¡" * 24 + "…", "隆" * 24 + "…"), "y" * 24),), 1, False), look[3:])

    def test_docx_structure(self):
        cell = lambda text, props="": f"<w:tc><w:tcPr>{props}</w:tcPr>{S.p(text)}</w:tc>"
        num = lambda level: f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="1"/></w:numPr>'
        body = (S.p("Глава", '<w:pStyle w:val="h1"/>')
                + '<w:p><w:r><w:t>Слово</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r>'
                  '<w:r><w:endnoteReference w:id="3"/></w:r><w:r><w:rPr><w:i/><w:smallCaps/></w:rPr><w:t>курсив</w:t></w:r>'
                  '<w:r><w:rPr><w:vanish/></w:rPr><w:t>тайна</w:t></w:r><w:hyperlink r:id="zz"><w:r><w:t>ссылка</w:t></w:r></w:hyperlink></w:p>'
                + S.p("один", num(0)) + S.p("вложенный", num(1)) + S.p("два", num(0))
                + "<w:tbl><w:tblGrid><w:gridCol w:w='100'/><w:gridCol w:w='300'/></w:tblGrid>"
                + "<w:tr>" + cell("шапка", '<w:gridSpan w:val="2"/>') + "</w:tr>"
                + "<w:tr>" + cell("высокая", '<w:vMerge w:val="restart"/>') + cell("раз") + "</w:tr>"
                + "<w:tr>" + cell("", "<w:vMerge/>") + cell("два") + "</w:tr></w:tbl>"
                + '<w:p><w:r><w:br w:type="page"/><w:drawing><wp:inline><wp:extent cx="1270000" cy="635000"/>'
                  '<a:blip r:embed="rId9"/></wp:inline></w:drawing></w:r></w:p>')
        items, notes = intake_docs.docx_items(S.docx(body), self.dir)
        tree = ET.parse(self.dir / items[0].page).find(f"{X}body")
        words = ["".join(n.itertext()) for n in tree]
        self.assertEqual(["Глава", "Слово1iкурсивссылка", "1 Подстрочное примечание о ѣ.", "1. один", "1.а) вложенный", "2. два"],
                         [" ".join(w.split()) for w in words[:6]])
        self.assertEqual(f"{X}h1", tree[0].tag)
        self.assertEqual("notes", tree[2].get("class"))
        self.assertIn("Концевое примечание.", words[-1])
        self.assertNotIn("тайна", "".join(words))
        cells = [("".join(td.itertext()), td.get("colspan"), td.get("rowspan")) for td in tree.iter(f"{X}td")]
        self.assertEqual([("шапка", "2", None), ("высокая", None, "2"), ("раз", None, None), ("два", None, None)], cells)
        picture = tree.find(f".//{X}img")
        self.assertEqual(("media/1.png", "width:100.0pt"), (picture.get("src"), picture.get("style")))
        self.assertTrue((self.dir / "media/1.png").is_file())
        self.assertTrue(any("隐藏" in n for n in notes))

    def test_epub_cleaning_and_order(self):
        first = S.xhtml('<h1 onclick="x()">Первая</h1><script>alert(1)</script><p><a epub:type="noteref" href="n.xhtml#a">1</a>'
                        '<a href="http://example.invalid/">сайт</a></p>',
                        '<link rel="stylesheet" href="http://example.invalid/a.css"/><style>@import url(http://example.invalid/b.css);'
                        'p{background:url("//example.invalid/c.png")}</style>')
        data = S.epub([("b.xhtml", S.xhtml("<h2>Вторая</h2>"), False), ("a.xhtml", first, True), ("z.xhtml", S.xhtml("<p>z</p>"), True),
                       ("n.xhtml", S.xhtml('<aside epub:type="footnote" id="a" hidden="hidden"><p>сноска</p></aside>'), False)])
        items, notes = intake_docs.epub_items(data, self.dir)
        self.assertEqual(["OPS/a.xhtml《Первая》", "OPS/z.xhtml《t》", "OPS/n.xhtml《t》"],
                         [i.origin.removeprefix("EPUB 里的 ") for i in items])
        written = (self.dir / items[0].page).read_text(encoding="utf-8")
        for gone in ("alert", "onclick", "example.invalid", "@import"):
            self.assertNotIn(gone, written)
        self.assertIn("сайт", written)
        self.assertNotIn("hidden=", (self.dir / items[2].page).read_text(encoding="utf-8"))
        self.assertTrue(any("脚本" in n for n in notes))
