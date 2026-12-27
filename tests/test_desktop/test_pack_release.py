"""scripts/build_desktop.py 和 scripts/pack_release.py 的把关：该带的一件不少，多的、改过的、没填好的都不打。不真编译，不联网。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.helpers import make_temp_dir, rmtree_safe

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import build_desktop  # noqa: E402
import pack_release  # noqa: E402

TOLD = {"name": "新译局", "version": "9.8.7", "tag": "v9.8.7", "official": "https://example.org/xinyiju",
        "source": "https://example.org/xinyiju/tree/v9.8.7", "copyright": "2026 某人"}
USES = {"python": "3.13.17", "pypdfium2": "5.13.0", "webview2": "1.0.4402.50"}
GUIDE = "\ufeff新译局 v9.8.7，CPython 3.13.17，pypdfium2 5.13.0，WebView2 SDK 1.0.4402.50，https://example.org/xinyiju/tree/v9.8.7\r\n"
ABOUT = "程序/src/xinyiju/about.json"


def sha(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


class TestPackRelease(unittest.TestCase):
    """一份样样齐全的小目录，每条用例弄坏一处。许可清单照真的件数和名字，第三方正文换成短的替身，AGPL 用真的全文。"""

    def setUp(self) -> None:
        self.home = make_temp_dir("pack_")
        self.addCleanup(rmtree_safe, self.home)
        self.made, self.lock = self.home / "做好的", self.home / "夹" / "清单.json"
        texts = {name: f"{name} 的正文\n".encode() for name in json.loads(pack_release.LOCK.read_text(encoding="utf-8"))}
        texts |= {"LICENSE.txt": (ROOT / "LICENSE").read_bytes(), "取得源码.txt": GUIDE.encode()}
        self.locked = {name: {"sha256": sha(data), "据": "替身"} for name, data in texts.items()}
        self.lock.parent.mkdir()
        self.write_lock()
        change = patch.object(pack_release, "LOCK", self.lock)
        change.start()
        self.addCleanup(change.stop)
        # 用自编的假词表，绝不去读跑测试这台电脑上的那一份
        self.words = self.home / "夹" / "词表.txt"
        self.words.write_text("# 假的\nzzqq-secret\n", encoding="utf-8")
        named = patch.dict("os.environ", {"XINYIJU_PRIVATE_WORDS": str(self.words)})
        named.start()
        self.addCleanup(named.stop)
        self.put({**texts, "先读说明.txt": b"hello", "程序/a.py": b"x = 1\n", ABOUT: self.about()})

    @staticmethod
    def about(**more: str) -> bytes:
        return json.dumps({**TOLD, **more}, ensure_ascii=False).encode()

    def write_lock(self) -> None:
        self.lock.write_text(json.dumps(self.locked, ensure_ascii=False), encoding="utf-8")

    def put(self, files: dict[str, bytes], **record: object) -> None:
        """放几件进去，再照现状重写构建记录：这样挡下来的是许可和内容这一关，不是记录对不上。"""
        for name, data in files.items():
            (self.made / name).parent.mkdir(parents=True, exist_ok=True)
            (self.made / name).write_bytes(data)
        there = {p.relative_to(self.made).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.made.rglob("*") if p.is_file() and p.name != "构建记录.json"}
        told = {"产品": TOLD["name"], "版本": TOLD["version"], "标签": TOLD["tag"], "源码": TOLD["source"], "没有填好的": [],
                "含未提交的改动": False, "依赖": USES, **record, "文件": there}
        (self.made / "构建记录.json").write_text(json.dumps(told, ensure_ascii=False), encoding="utf-8")

    def refused(self, words: str) -> None:
        with self.assertRaises(build_desktop.BuildError) as caught:
            pack_release.pack(self.made, self.home / "试.zip")
        self.assertIn(words, str(caught.exception))
        self.assertEqual([], [p.name for p in self.home.iterdir() if p.is_file()])

    def test_same_folder_packs_to_the_same_bytes_under_one_top_folder(self) -> None:
        first, again = self.home / "一" / "试.zip", self.home / "二" / "试.zip"
        first.parent.mkdir(), again.parent.mkdir()
        self.assertEqual(pack_release.pack(self.made, first), pack_release.pack(self.made, again))
        self.assertEqual(first.read_bytes(), again.read_bytes())
        with zipfile.ZipFile(first) as z:
            self.assertEqual(sorted(z.namelist()), sorted(f"试/{n}" for n in (*self.locked, "先读说明.txt", "构建记录.json", "程序/a.py", ABOUT)))
            self.assertEqual(hashlib.sha256(z.read("试/LICENSE.txt")).hexdigest(), build_desktop.AGPL)
        self.assertEqual((first.parent / "试.zip.sha256").read_text(encoding="utf-8"), f"{hashlib.sha256(first.read_bytes()).hexdigest()}  试.zip\n")
        with self.assertRaises(FileExistsError):
            pack_release.pack(self.made, first)

    def test_unlisted_missing_altered_dirty_and_private_things_are_refused(self) -> None:
        (self.made / "多出来的.txt").write_bytes(b"?")
        self.refused("多出：多出来的.txt")
        (self.made / "多出来的.txt").unlink()
        (self.made / "程序/a.py").write_bytes(b"x")  # 截断
        self.refused("改过：程序/a.py")
        (self.made / "程序/a.py").unlink()
        self.refused("缺：程序/a.py")
        self.put({}, 含未提交的改动=True)
        self.refused("含未提交的改动")
        for name, data, words in (("外壳.log", b"", "不该带的文件"), ("b.txt", b"sk-ant-" + b"Q7" * 20, "像是钥匙"),
                                  ("d.txt", b"msg" + b"batch_" + b"01Hk" * 6, "服务端编号"),
                                  ("c.txt", str(Path.home()).encode("utf-16-le"), "名字或目录")):
            with self.subTest(name):
                self.put({name: data})
                self.refused(words)
                (self.made / name).unlink()

    def test_private_words_stop_the_pack_without_being_repeated(self) -> None:
        for name, data in (("程序/c.txt", b"a\nsee ZZQQ-Secret here\n"), ("程序/zzqq-secret.txt", b"x"),
                           ("程序/d.exe", b"MZ\0\0" + "zzqq-secret".encode("utf-16-le"))):
            with self.subTest(name):
                self.put({name: data})
                with self.assertRaises(build_desktop.BuildError) as caught:
                    pack_release.pack(self.made, self.home / "试.zip")
                said = str(caught.exception)
                self.assertIn("对上词表第 2 行", said)
                self.assertNotIn("zzqq", said.lower())
                self.assertNotIn("see ", said)
                self.assertEqual([], [p.name for p in self.home.iterdir() if p.is_file()])
                (self.made / name).unlink()
                self.put({})

    def test_without_a_word_list_it_stops_unless_said_so(self) -> None:
        self.words.unlink()
        self.refused("没有找到私人词表")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pack_release.pack(self.made, self.home / "试.zip", allow_missing=True)
        self.assertIn("这一步没有做", out.getvalue())
        self.words.write_text("# 只有注释\n", encoding="utf-8")  # 空的词表不是“没有词表”
        with self.assertRaisesRegex(build_desktop.BuildError, "空的"):
            pack_release.pack(self.made, self.home / "又.zip", allow_missing=True)

    def test_license_missing_even_from_build_record(self) -> None:
        """构建记录里也没有登记的，照样要发现少了。"""
        for name in ("LICENSE.txt", "授权说明.txt", "附加许可.txt", "取得源码.txt", "第三方许可/第三方清单.txt", "第三方许可/pypdfium2/LICENSES-BSD-3-Clause.txt"):
            with self.subTest(name):
                was = (self.made / name).read_bytes()
                (self.made / name).unlink()
                self.put({})
                self.refused(f"缺少许可或声明：{name}")
                self.put({name: was})

    def test_changed_truncated_or_unknown_license_is_refused(self) -> None:
        full = (ROOT / "LICENSE").read_bytes()
        for name, data in (("LICENSE.txt", full.replace(b"Version 3", b"Version 4", 1)), ("LICENSE.txt", full[:-200]), ("LICENSE.txt", b""),
                           ("取得源码.txt", GUIDE.encode()[:20]), ("第三方许可/Python-LICENSE.txt", b"truncated")):
            with self.subTest(name, size=len(data)):
                was = (self.made / name).read_bytes()
                self.put({name: data})
                self.refused(f"许可或声明的内容已变，请复核：{name}")
                self.put({name: was})
        self.put({"第三方许可/新来的.txt": b"?"})
        self.refused("多出没有核过的许可：第三方许可/新来的.txt")

    def test_lock_itself_must_be_whole_and_name_the_real_agpl(self) -> None:
        whole = dict(self.locked)
        self.locked.pop("第三方许可/Python-LICENSE.txt")
        self.write_lock()
        self.refused("不完整")
        other = b"another license\n"
        self.locked = {**whole, "LICENSE.txt": {"sha256": sha(other), "据": "?"}}  # 清单跟着假的全文一起改，也不行
        self.write_lock()
        self.put({"LICENSE.txt": other})
        self.refused("AGPLv3 全文")

    def test_unfilled_or_mismatched_public_facts_are_refused(self) -> None:
        for more, words in (({"official": ""}, "没有填官方仓库地址"), ({"source": " "}, "没有填这一版源码的地址"), ({"copyright": ""}, "没有填版权署名"), ({"copyright": "版权 © 2026 某人"}, "只写年份和名字"),
                            ({"official": "example.org/x"}, "不是完整的 https 网址"), ({"tag": "v1"}, "标签和版本号对不上"),
                            ({"source": "https://example.org/xinyiju"}, "没有这一版的标签"),
                            ({"version": "9.8.8", "tag": "v9.8.8", "source": "https://example.org/xinyiju/tree/v9.8.8"}, "构建记录里的版本")):
            with self.subTest(words):
                self.put({ABOUT: self.about(**more)})
                self.refused(words)
        self.put({ABOUT: b"{"})
        self.refused("没有填版本号")
        self.put({ABOUT: self.about()}, 没有填好的=["README 里还有没填的记号"])
        self.refused("还有没填的记号")

    def test_placeholders_left_in_shipped_pages_are_refused(self) -> None:
        for mark in ("REPO_URL", "HOLDER", "SECURITY"):
            for name in ("先读说明.txt", "反馈办法.txt", "使用说明.md", "程序/b.py"):
                with self.subTest(mark, name=name):
                    was = (self.made / name).read_bytes() if (self.made / name).is_file() else None
                    self.put({name: f"到 __{mark}__ 看".encode()})
                    self.refused(f"{name} 里还有没填的记号")
                    (self.made / name).unlink()
                    self.put({} if was is None else {name: was})

    def test_source_page_must_name_the_versions_really_shipped(self) -> None:
        self.put({}, 依赖={**USES, "python": "3.13.1"})  # 3.13.17 里含着这几个字，不能当成写了
        self.refused("没有写 python 3.13.1")
        moved = "https://example.org/fork/tree/v9.8.7"  # 改版换了源码地址，说明也要跟着换
        self.put({ABOUT: self.about(source=moved)}, 源码=moved)
        self.refused("没有写 源码地址 " + moved)
        self.put({ABOUT: self.about()}, 依赖={k: v for k, v in USES.items() if k != "pypdfium2"})
        self.refused("没有 pypdfium2 的版本")

    def test_a_zip_cut_short_while_writing_is_refused(self) -> None:
        real = zipfile.ZipFile.writestr

        def short(self_: zipfile.ZipFile, info: zipfile.ZipInfo, data: bytes, **more: object) -> None:
            real(self_, info, data[:-1] if info.filename.endswith("a.py") else data, **more)  # type: ignore[arg-type]

        with patch.object(zipfile.ZipFile, "writestr", short):
            self.refused("读回来对不上")

    def test_the_login_name_is_refused_even_in_the_public_signature(self) -> None:
        with patch.dict("os.environ", {"USERNAME": "somebody", "COMPUTERNAME": ""}):
            self.put({"程序/c.txt": b"by somebody"})
            self.refused("名字或目录")
            self.put({"程序/c.txt": b"by nobody", ABOUT: self.about(copyright="2026 somebody")})
            self.refused("名字或目录")


class TestBuildGate(unittest.TestCase):
    """构建前那几道关：缺说明、许可不对、公开信息没填好，都在编译以前停。"""

    def setUp(self) -> None:
        self.home = make_temp_dir("gate_")
        self.addCleanup(rmtree_safe, self.home)
        self.tree = self.home / "树"
        for name in (*build_desktop.PAGES, build_desktop.GUIDE):
            self.write(name, "一\n")
        self.write("docs/许可/取得源码.txt", GUIDE)
        (self.tree / "LICENSE").write_bytes((ROOT / "LICENSE").read_bytes())
        self.write(build_desktop.ABOUT, json.dumps(TOLD))

    def write(self, name: str, text: str) -> None:
        (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
        (self.tree / name).write_text(text, encoding="utf-8", newline="\n")

    def stopped(self, words: str, allow_dirty: bool = False) -> None:
        """到不了编译那一步。编译换成一个会响的替身。"""
        def take(into: Path, _allow: bool) -> dict[str, object]:
            build_desktop.shutil.copytree(self.tree, into, dirs_exist_ok=True)
            return {"提交": "0" * 40, "含未提交的改动": False, "未提交的文件": []}

        with (patch.object(build_desktop, "take_source", take), patch.object(build_desktop, "compile_shell", side_effect=build_desktop.BuildError("到了编译")),
              self.assertRaises(build_desktop.BuildError) as caught):
            build_desktop.build(self.home / "出", allow_dirty=allow_dirty)
        self.assertIn(words, str(caught.exception))

    def test_a_whole_tree_reaches_the_compiler(self) -> None:
        self.stopped("到了编译")

    def test_missing_page_or_license_stops_even_when_dirty_is_allowed(self) -> None:
        for name in ("LICENSE", build_desktop.GUIDE, *build_desktop.PAGES):
            with self.subTest(name):
                was = (self.tree / name).read_bytes()
                (self.tree / name).unlink()
                self.stopped(name, allow_dirty=True)
                (self.tree / name).write_bytes(was)

    def test_changed_license_stops(self) -> None:
        (self.tree / "LICENSE").write_bytes((ROOT / "LICENSE").read_bytes()[:-1])
        self.stopped("对不上", allow_dirty=True)

    def test_unfilled_facts_stop_a_release_build_only(self) -> None:
        self.write(build_desktop.ABOUT, json.dumps({**TOLD, "official": "", "source": ""}))
        self.write("docs/随包/先读说明.txt", "看 __REPO_URL__\n")
        for words in ("没有填官方仓库地址", "没有填这一版源码的地址", "先读说明.txt 里还有没填的记号"):
            self.stopped(words)
        self.stopped("到了编译", allow_dirty=True)

    def test_repo_pages_match_the_locked_list(self) -> None:
        """仓库里自己写的几份改了，清单也要跟着改；这条替封包早说一声。"""
        locked = json.loads(pack_release.LOCK.read_text(encoding="utf-8"))
        self.assertEqual(len(locked), pack_release.LOCKED)
        self.assertEqual(hashlib.sha256((ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")).hexdigest(), build_desktop.AGPL)
        for name, place in build_desktop.PAGES.items():
            if name.startswith("docs/许可/"):
                self.assertEqual(locked[place]["sha256"], sha(build_desktop._for_notepad(ROOT / name)), name)
        for name in ("WEBVIEW2-LICENSE.txt", "WEBVIEW2-NOTICE.txt"):
            self.assertEqual(locked[f"第三方许可/{name}"]["sha256"], sha((ROOT / "desktop/vendor/webview2" / name).read_bytes()), name)

    def test_pages_open_in_notepad(self) -> None:
        page = self.home / "p.txt"
        page.write_text("一\n二\n", encoding="utf-8", newline="\n")
        self.assertEqual(build_desktop._for_notepad(page).decode("utf-8-sig"), "一\r\n二\r\n")


if __name__ == "__main__":
    unittest.main()
