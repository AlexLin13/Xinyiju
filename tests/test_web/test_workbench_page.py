"""工作台网页几个文件的静态核对：互相对得上、没有行内脚本和样式、色彩够看得清、读者要的入口和原话在。好不好用在 test_workbench_browser。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from xinyiju import workbench

PACKAGE = Path(workbench.__file__).parent
HTML, CSS, LOOK = ((PACKAGE / x).read_text(encoding="utf-8") for x in ("workbench.html", "workbench.css", "look.css"))
SCRIPTS = {name: (PACKAGE / name).read_text(encoding="utf-8") for name in workbench.SCRIPTS}
JS = "\n".join(SCRIPTS.values())
IMPORT = re.compile(r'import (?:\{([^}]*)\} from )?"\./([^"]+)";')
COLOURS = {k: (a, b) for k, a, b in re.findall(r"--([\w-]+): light-dark\((#\w{6}), (#\w{6})\)", LOOK)}


def _light(colour: str) -> float:
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one: str, other: str) -> float:
    dark, light = sorted((_light(one), _light(other)))
    return (light + 0.05) / (dark + 0.05)


class TestWorkbenchPage(unittest.TestCase):
    def test_no_inline_script_or_style(self) -> None:
        """内容安全策略只准本站的文件：行内脚本、行内样式、脚本里现写样式都会被浏览器拦掉。"""
        self.assertNotRegex(HTML, r"(?i)<style|<script(?![^>]*\bsrc=)| style=| on[a-z]+=")
        self.assertNotRegex(JS, r"\.style\.|\bstyle:|setAttribute\(\"style\"|innerHTML")

    def test_the_files_name_each_other(self) -> None:
        for wanted in ("/look.css", "/workbench.css", "/workbench.js"):
            self.assertIn(f'"{wanted}"', HTML)
        self.assertEqual({path for path in workbench.PAGES}, {"/", "/look.css", "/workbench.css", *(f"/{x}" for x in SCRIPTS)})
        for name in re.findall(r'\$\("(?:dialog)?\.([a-z-]+)"[,)]', JS):  # 脚本按类名找的几处页面上得有
            self.assertRegex(HTML + JS, rf'class(?:="|: ")[^"]*\b{name}\b', name)
        used = set(re.findall(r"var\(--([\w-]+)\)", CSS))
        self.assertEqual(used - set(re.findall(r"--([\w-]+):", LOOK)), set())  # 颜色、字体、尺寸都从 look.css 来

    def test_every_import_is_there(self) -> None:
        """一处名字对不上，整页脚本都起不来。"""
        gives = {name: set(re.findall(r"^export (?:const|let) ([\w$]+)", text, re.M)) | {x.strip() for g in re.findall(r"^export \{([^}]*)\}", text, re.M) for x in g.split(",")}
                 for name, text in SCRIPTS.items()}
        for name, text in SCRIPTS.items():
            body = IMPORT.sub("", text)
            for names, source in IMPORT.findall(text):
                for one in filter(None, (x.strip() for x in names.split(","))):
                    with self.subTest(file=name, name=one):
                        given, _, here = one.partition(" as ")
                        self.assertIn(given, gives[source])
                        self.assertRegex(body, rf"(?<![\w$]){re.escape(here or given)}(?![\w$])")
        every = set().union(*gives.values())
        for name, text in SCRIPTS.items():  # 用了没引的，点到那一下才报错
            bare = re.sub(r"(?m)(?<!:)//.*$|\"(?:[^\"\\]|\\.)*\"", "", re.sub(r"(?s)/\*.*?\*/", "", IMPORT.sub("", text)))
            has = {x.strip().split(" as ")[-1] for names, _ in IMPORT.findall(text) for x in names.split(",")} | gives[name] | set(re.findall(r"(?:const|let|function) ([\w$]+)", bare))
            called = set(re.findall(r"(?:(?<![\w$.])|(?<=\.\.\.))([\w$]+)\(", bare)) & every
            with self.subTest(file=name):
                self.assertEqual(called - has, set())

    def test_colours_can_be_read_in_both_schemes(self) -> None:
        """正文、次文、链接、警示在每一种底上至少 4.5:1；控件的边、主按钮上的字也算过。"""
        for scheme in (0, 1):
            for text in ("ink", "soft", "main", "risk", "good"):
                for ground in ("paper", "card", "sunk", "wash", "risk-wash"):
                    with self.subTest(scheme=scheme, text=text, ground=ground):
                        self.assertGreaterEqual(contrast(COLOURS[text][scheme], COLOURS[ground][scheme]), 4.5)
            for ground in ("paper", "card", "sunk", "wash", "risk-wash"):
                self.assertGreaterEqual(contrast(COLOURS["edge"][scheme], COLOURS[ground][scheme]), 3.0, ground)
            for button in ("main", "deep"):
                self.assertGreaterEqual(contrast(COLOURS["on"][scheme], COLOURS[button][scheme]), 4.5, button)
        self.assertEqual({k: COLOURS[k] for k in ("paper", "ink", "main", "risk")},
                         {"paper": ("#FAF7F0", "#1C2229"), "ink": ("#252822", "#E8E4DD"), "main": ("#294764", "#A9CFF4"), "risk": ("#963D2F", "#FFB19F")})

    def test_the_ways_in_are_there(self) -> None:
        for view in ("home", "new", "connect", "library"):
            self.assertIn(f'data-go="{view}"', HTML)
        self.assertIn("模拟服务，不发到外面，不扣钱", HTML)
        for words in ("办一本新书", "找回已有书档", "打开示例书", "重新定位", "移出书架", "切换书架", "就用这里", "再找一次", "书档版本不受支持", "接着上次", "看办理",
                      "按下同意发送以前，不会把书交出去", "同意发送，办到试读为止", "先收进书房", "就到这里，保留已有的", "同意按这张单办到成书", "只办到定名，开译前给我看",
                      "暂停发送", "继续办理", "先留着", "查这笔", "我同意这一次再付", "采用建议", "只填进格子", "带走一份", "接着读", "回到阅读处", "换服务或型号"):
            self.assertIn(words, JS)
        for state in ("尚未检查这条连接", "没有填钥匙", "本机已有钥匙，尚未向服务商验证", "钥匙失效", "钥匙读不到", "型号没有权限"):
            self.assertIn(state, JS)

    def test_paying_is_never_what_enter_does(self) -> None:
        """花钱的钮只有自己被按下去才算：页面上没有表单，回车只在找字、跳页的格子里起作用。"""
        self.assertNotRegex(HTML + JS, r"<form|\"form\", \{|requestSubmit|type: \"submit\"|autofocus")
        for line in (x for x in JS.splitlines() if '"Enter"' in x):
            self.assertNotRegex(line, r"sign|agree|reissue|accept|yes", line)

    def test_both_colour_schemes(self) -> None:
        self.assertIn("color-scheme: light dark", LOOK)


if __name__ == "__main__":
    unittest.main()
