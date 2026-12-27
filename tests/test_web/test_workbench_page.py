"""工作台网页几个文件的静态核对：互相对得上、没有行内脚本和样式、色彩够看得清、读者要的入口和原话在。好不好用在 test_workbench_browser。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from xinyiju import workbench

PACKAGE = Path(workbench.__file__).parent
HTML, CSS, LOOK = ((PACKAGE / x).read_text(encoding="utf-8") for x in ("workbench.html", "workbench.css", "look.css"))
SCRIPTS = {name: (PACKAGE / name).read_text(encoding="utf-8") for name in workbench.SCRIPTS}
JS, BASE = "\n".join(SCRIPTS.values()), SCRIPTS["workbench_base.js"]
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
            bare = re.sub(r"(?m)(?<!:)//.*$|\"(?:[^\"\\\n]|\\.)*\"", "", re.sub(r"(?s)/\*.*?\*/", "", IMPORT.sub("", text)))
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
        """读者要的入口一个不少。名字照公共规范；还可能换说法的，认它办的那件事。"""
        for view, words in (("home", "书房"), ("library", "图书馆"), ("connect", "模型服务"), ("new", "翻译新书")):
            self.assertRegex(HTML, rf'<button type="button" data-go="{view}">{words}</button>')
        self.assertIn("模拟服务，不向外发送，不产生费用", HTML)
        for words in ("找回已有书档", "打开示例书", "重新定位", "移出书架", "切换书架", "就用这里", "再找一次", "书档版本不受支持", "接着上次",
                      "暂留", "不再补发", "批准补发", "确认发送", "取消", "精确数值"):
            self.assertIn(words, HTML + JS)
        for deed in ('hold: true', '"stop_here"', '"stop"', '"go_on"', '"keep_waiting"', '"decline_reissue"', '"reissue"', '"take_away"', '"data-k": "adopt"', '"data-k": "replan"', '"data-k": "start"',
                     '"sign-names"', '"accept-quote"'):
            self.assertIn(deed, JS)
        self.assertRegex(JS, "不会(把书交出去|发送)")  # 同意以前不发，要写在页面上
        for state in ("尚未检查", "尚未向服务商验证", "(没有|未)填写?[^\"]*(钥匙|密钥)|(钥匙|密钥)未填写", "(钥匙|密钥)[^\"]*失效", "(钥匙|密钥)(读不到|无法读取)", "(型号|模型)(没有|无)权限"):
            self.assertRegex(JS, state)

    def test_names_on_the_screen_are_not_the_inner_keys(self) -> None:
        """页签的键存在会话里，网址和跳转也认它：键一个不改，读者看到的另有显示名。"""
        names = dict(re.findall(r'"([^"]+)": "([^"]+)"', re.search(r"TAB_NAMES = \{([^}]*)\}", BASE)[1]))
        self.assertEqual(names, {"办理": "翻译进度", "改书": "修订", "带走和各版": "导出与版本", "找一找": "搜索", "书情和历史": "书籍信息与历史"})
        shell = SCRIPTS["workbench.js"]
        self.assertEqual(re.findall(r'(?m)^  "([^"]+)": ', shell[shell.index("const TABS = {"):shell.index("hooks.tabNow")]), [k for k in names if k != "改书"])  # 修订页收起了，不挂
        self.assertIn("map((key) => [key, TAB_NAMES[key]])", shell)
        for kept in ('memory.tabs[id] = "带走和各版"', '["connect", "library", "new", "about"]'):
            self.assertIn(kept, shell)

    def test_nothing_points_to_what_is_put_away(self) -> None:
        """修订页、相关改动、翻译案例的准许收起了：页上没有入口，也没有一句话、一个钮叫读者到那里去。阅读页的“改这一段”还在。"""
        reader = (PACKAGE / "reader.js").read_text(encoding="utf-8")
        for name, text in {**SCRIPTS, "reader.js": reader}.items():
            bare = re.sub(r"(?m)(?<!:)//.*$", "", re.sub(r"(?s)/\*.*?\*/", "", text))
            with self.subTest(file=name):
                self.assertNotRegex(bare, r"[/#]revise/|从“|revise: \"挑一段改\"")
                if name != "workbench_revise.js":  # 收起的那一页自己的字留着，没有人挂它
                    self.assertNotRegex(bare, r"reviseTab|reviseAt|setTab\(\"改书\"\)|tabs\[[^\]]*\] = \"改书\"|tabName\(\"改书\"\)")
                    self.assertNotRegex(IMPORT.sub("", bare).replace('"改书": "修订"', "").replace('"牵连": "相关改动检查"', ""), "修订|相关改动|模型建议")
                if name not in ("workbench_book.js", "workbench_shelf.js"):  # 准许那一块写在这两份里，只许没有人挂
                    self.assertNotRegex(bare, "grantPanel|fillGrant|case_grant")
        self.assertEqual(JS.count("grantPanel"), 2)  # 一处说明，一处定义
        for name in ("workbench_book.js", "workbench_shelf.js"):
            left = SCRIPTS[name].split("export const fillGrant")[0]
            self.assertNotRegex(re.sub(r"(?s)/\*.*?\*/", "", left), "里准许|重新准许|不能准许")
        revise = SCRIPTS["workbench_revise.js"]
        settle = revise[revise.index("export const settle"):revise.index("/* 改了会影响到哪里")]  # 退回旧版也走这一段，话要说得到
        self.assertNotIn("PART_NAMES", settle)
        self.assertIn('$("tab-edit")', reader)

    def test_the_back_end_does_not_point_there_either(self) -> None:
        """页面照摆的几句话由后台给：同样不叫读者到收起的那一页去。"""
        for path in sorted(PACKAGE.glob("*.py")):
            with self.subTest(file=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), "“修订”|到修订|改书页里")

    def test_old_names_are_gone(self) -> None:
        """换过名的不再给读者看，别处的指路也跟着换；页签的键只许整个当键用。"""
        for name, text in SCRIPTS.items():
            bare = re.sub(r"(?m)(?<!:)//.*$", "", re.sub(r"(?s)/\*.*?\*/", "", text))
            bare = bare.replace('settle("先留着")', "")  # 交给后台的内部值，页上写的是“暂留”
            with self.subTest(file=name):
                self.assertNotRegex(HTML + bare, "服务与钥匙|办一本新书|没有回音|先留着|查这笔|旧案|open_when_ready")
                self.assertNotRegex(bare, '(?<!")(带走和各版|找一找|书情和历史)|(带走和各版|找一找|书情和历史)(?!")')

    def test_the_filter_stays_in_the_study(self) -> None:
        """筛书的格子不在顶栏，别的屏上看不见，也没有打一个字就跳回书房这回事。"""
        self.assertNotIn("seek", HTML[HTML.index("<header"):HTML.index("</header>")])
        self.assertLess(HTML.index('class="seek"'), HTML.index("<main"))  # 在正文外面：书目重画时不动它，组字不断
        self.assertIn('body:not([data-view="home"]) .seekbar { display: none; }', CSS)
        for line in (x for x in SCRIPTS["workbench_shelf.js"].splitlines() if x.startswith('$(".seek")')):
            self.assertNotIn("go(", line)

    def test_a_kept_block_does_the_newest_deed(self) -> None:
        """长得一样的旧块留着不闪，但点下去办的是最新那一块的事；单选、勾选上有焦点不耽误换上新的决定。"""
        self.assertNotRegex(BASE, r"isEqualNode\(x\)\) return was")
        self.assertIn("newest.set(was, { x, held: !same })", BASE)
        self.assertRegex(BASE, r'for \(const kind of \["click", "change", "keydown"\]\) main\.addEventListener\(kind, follow, true\)')
        self.assertRegex(BASE, r'const TEXT = "[^"]*:not\(\[type=checkbox\], \[type=radio\]')

    def test_a_page_opens_itself_only_for_the_making_it_waits_for(self) -> None:
        """做好就打开只认刚交出去的那一次：没做成也收场，换页签、换屏、又办别的都作罢。"""
        made = BASE[BASE.index("export const madeNow"):]
        self.assertLess(made.index("at.making = null"), made.index("code === 0"))
        self.assertRegex(BASE, r"export const act = async [^\n]*\n  at\.making = null;")
        self.assertRegex(BASE, r"read: false, making: null \}, more\)")
        self.assertRegex(SCRIPTS["workbench.js"], r"hooks\.setTab = [^\n]*at\.making = null")

    def test_numbers_are_never_rounded_into_a_limit(self) -> None:
        """上限和读数只用整数运算；写得不对的说出来，不替读者改数。"""
        part = BASE[BASE.index("const natural"):BASE.index("export const spans")]
        self.assertNotRegex(part, r"Math\.|parseFloat|toFixed|1e[36]")
        for words in ("换算后不是整数 Token，请直接填写完整数字", "上限必须大于 0", "数值超出可用范围", "格式不对", '"<1M"', '"约"'):
            self.assertIn(words, part)

    def test_errors_stay_where_they_happened(self) -> None:
        """出错不走会自己消失的提示条；提示条占顶上一整行，在版面里，不浮在按钮上。"""
        said = BASE[BASE.index("export const fail"):BASE.index("export const num")]
        self.assertNotIn("tell(", said)
        self.assertIn("wrong(by, e.message)", said)
        self.assertLess(HTML.index('class="toast"'), HTML.index("<header"))
        self.assertNotRegex(re.search(r"(?m)^\.toast \{[^}]*\}", CSS)[0], "position|z-index")

    def test_before_sending_everything_is_said(self) -> None:
        """发送确认写全：件数在前，接收方、内容、预留、费用、范围、停止后六样一样不少，没给的写未知，不会发送的有内容才列；焦点先落在取消上，Esc 也是取消。"""
        for words in ("接收方", "内容", "新增预留", "费用", "授权范围", "不会发送", "停止后", "请求数", "不能撤回，可能仍会上传、返回并计费"):
            self.assertIn(words, BASE)
        self.assertRegex(BASE, r"box\.showModal\(\);\n  no\.focus\(\);")
        self.assertRegex(BASE, r"oncancel = [^\n]*end\(false\)")
        self.assertIn('<button type="button" class="no">取消</button>', HTML)

    def test_paying_is_never_what_enter_does(self) -> None:
        """花钱的钮只有自己被按下去才算：页面上没有表单，回车只在找字、跳页的格子里起作用。"""
        self.assertNotRegex(HTML + JS, r"<form|\"form\", \{|requestSubmit|type: \"submit\"|autofocus")
        for line in (x for x in JS.splitlines() if '"Enter"' in x):
            self.assertNotRegex(line, r"sign|agree|reissue|accept|yes", line)

    def test_both_colour_schemes(self) -> None:
        self.assertIn("color-scheme: light dark", LOOK)

    def test_no_new_colours_or_fonts(self) -> None:
        """颜色和字体只用原有的：look.css 的名字没有增减，排版的那一份除了书脊六色、封面纸墨和两处阴影，不另写颜色。"""
        self.assertEqual(set(COLOURS), {"paper", "card", "sunk", "ink", "soft", "line", "edge", "main", "deep", "on", "wash", "risk", "risk-wash", "good", "good-wash", "mark"})
        self.assertEqual(set(re.findall(r"#[0-9A-Fa-f]{3,8}\b", CSS)), {"#FAF7F0", "#252822", "#fff", "#294764", "#4C5B40", "#6A463E", "#37585C", "#5A4C68", "#6B5530"})
        self.assertEqual(set(re.findall(r"rgba?\([^)]*\)|hsla?\([^)]*\)|color-mix\(", CSS)), {"rgb(0 0 0 / .18)", "rgb(20 24 28 / .55)"})
        self.assertNotIn("@font-face", CSS + LOOK)
        self.assertNotIn("font-family: \"", CSS)


if __name__ == "__main__":
    unittest.main()
