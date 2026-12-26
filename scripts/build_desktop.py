"""做出能独立双击运行的程序目录。全程不联网。

用法：python scripts/build_desktop.py <输出夹> [--允许未提交]
      python scripts/build_desktop.py --核对 <做好的夹>

输出夹要么还不存在，要么是空的。里面是：新译局.exe、独立启动.cmd、启动.json、程序、运行环境、排版、样书、第三方许可、构建记录.json，
最外层另有许可全文（LICENSE.txt）、授权说明、附加许可、取得源码、使用说明，和 docs/随包 里的几份说明。这几件缺一件就停，不跳过。
版本号、官方仓库和源码的地址只从 src/xinyiju/about.json 取。没有填好的，正式构建会停；加 --允许未提交 才放行，记录里写明缺什么。
打成 ZIP 用 scripts/pack_release.py。
整个夹拷到哪里都能跑：启动.json 里全是相对路径。`--核对` 按构建记录里的散列逐个核文件，不改任何东西。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import distribution
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
EXE = "新译局.exe"
# 双击它，或者把一个文件夹拖到它上面，开一套和平时分开的环境（见 desktop/shell/Apart.cs）。
# 里头只许写 ASCII：命令行窗口照系统的编码念，别的字在有的电脑上是乱码。程序夹顶层只有一个 exe。
APART, APART_LINES = "独立启动.cmd", '@echo off\r\nfor %%f in ("%~dp0*.exe") do start "" "%%~f" --apart %1\r\n'
WEBVIEW = ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll")
# 样书现在就放在测试夹具里（book_app 的 CATALOG_DIR、ANSWERS_DIR），照原相对位置带；别的测试不带
SAMPLE_DIRS = ("tests/fixtures/work_order_f", "tests/fixtures/work_order_huben")
PACKAGES = ("pypdfium2",)
# AGPLv3 官方全文（https://www.gnu.org/licenses/agpl-3.0.txt）的散列，换行按 LF 算
AGPL = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
ABOUT = "src/xinyiju/about.json"
# 源码里在哪里 → 包里在哪里。都是非带不可的；docs/随包 里另外的 .txt 也放在最外层
PAGES = {
    "docs/许可/授权说明.txt": "授权说明.txt",
    "docs/许可/附加许可.txt": "附加许可.txt",
    "docs/许可/取得源码.txt": "取得源码.txt",
    "docs/许可/第三方清单.txt": "第三方许可/第三方清单.txt",
    "docs/许可/Python内含软件许可.txt": "第三方许可/Python内含软件许可.txt",
    "docs/许可/PDFium内含软件许可补充.txt": "第三方许可/PDFium内含软件许可补充.txt",
    "docs/随包/先读说明.txt": "先读说明.txt",
    "docs/随包/反馈办法.txt": "反馈办法.txt",
    "docs/随包/更新与已知问题.txt": "更新与已知问题.txt",
}
GUIDE = "docs/使用说明.md"
BLANKS = re.compile(rb"__(?:REPO_URL|HOLDER|SECURITY)__")  # 还没填的记号
WEBVIEW_VERSION = "1.0.4402.50"
LEFT_OUT = {"site-packages", "__pycache__", "test", "tests", "idlelib", "turtledemo", "ensurepip", "venv", "demos"}


class BuildError(Exception):
    pass


def framework() -> Path:
    path = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    if not (path / "csc.exe").is_file():
        raise BuildError("找不到系统自带的 .NET Framework 4 编译器 csc.exe")
    return path


def _csc(target: Path, kind: str, sources: list[Path], refs: list[str], *extra: str) -> None:
    fw = framework()
    command = [str(fw / "csc.exe"), "/nologo", f"/target:{kind}", "/platform:x64", "/codepage:65001", "/optimize+",
               f"/out:{target}", f"/lib:{fw / 'WPF'}", *(f"/r:{r}" for r in refs), *extra, *map(str, sources)]
    done = subprocess.run(command, capture_output=True, check=False)
    if done.returncode or not target.is_file():
        raise BuildError(f"编译 {target.name} 没有过：\n" + done.stdout.decode("mbcs", "replace"))


def compile_shell(source: Path, out: Path) -> None:
    """外壳和它要的三个 WebView2 文件。source 是仓根。"""
    shell, vendor = source / "desktop" / "shell", source / "desktop" / "vendor" / "webview2"
    out.mkdir(parents=True, exist_ok=True)
    for name in WEBVIEW:
        shutil.copy2(vendor / name, out / name)
    _csc(out / EXE, "winexe", sorted(shell.glob("*.cs")),
         ["System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll",
          str(vendor / WEBVIEW[0]), str(vendor / WEBVIEW[1])],
         f"/win32icon:{shell / 'assets' / 'app.ico'}", f"/resource:{shell / 'assets' / 'window.ico'},window.ico",
         f"/resource:{shell / 'assets' / 'tray.ico'},tray.ico", f"/win32manifest:{shell / 'app.manifest'}")


def compile_renderer(source: Path, out: Path) -> bool:
    """排版.exe（源码在 desktop/render）；还没有源码就跳过。"""
    sources = sorted((source / "desktop" / "render").glob("*.cs"))
    if not sources:
        return False
    vendor = source / "desktop" / "vendor" / "webview2"
    out.mkdir(parents=True, exist_ok=True)
    for name in (WEBVIEW[0], WEBVIEW[2]):
        shutil.copy2(vendor / name, out / name)
    _csc(out / "排版.exe", "exe", sources,
         ["System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll",
          "System.Xaml.dll", "PresentationCore.dll", "WindowsBase.dll", str(vendor / WEBVIEW[0])])
    return True


# --- 取源码 ---


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-c", "core.quotepath=false", "-C", str(REPO_ROOT), *args])


def take_source(into: Path, allow_dirty: bool) -> dict[str, object]:
    """把要打包的那一版放进临时夹：干净时取提交里的原样，允许未提交时照工作树拷。"""
    if not (REPO_ROOT / ".git").exists():  # 从提交里单独导出的一份，没有 git 可问
        if not allow_dirty:
            raise BuildError("这里没有 git 记录，说不清是哪个提交。请在仓里打包，或者加 --允许未提交。")
        shutil.copytree(REPO_ROOT, into, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "build"))
        return {"提交": "没有 git 记录（独立导出）", "含未提交的改动": True, "未提交的文件": []}
    commit = _git("rev-parse", "HEAD").decode().strip()
    dirty = [line for line in _git("status", "--porcelain").decode("utf-8").splitlines() if line]
    if dirty and not allow_dirty:
        raise BuildError("工作树不干净。先提交，或者加 --允许未提交（构建记录里会写明）。")
    if dirty:
        for name in _git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode("utf-8").split("\0"):
            if name and (REPO_ROOT / name).is_file():
                target = into / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO_ROOT / name, target)
    else:
        with tempfile.TemporaryFile() as packed:
            packed.write(_git("-c", "core.autocrlf=false", "archive", "--format=tar", commit))  # 换行照提交里的，不随这台电脑的设置变
            packed.seek(0)
            with tarfile.open(fileobj=packed) as tar:
                tar.extractall(into, filter="data")
    return {"提交": commit, "含未提交的改动": bool(dirty), "未提交的文件": dirty}


# --- 许可、说明和公开信息 ---


def pages(source: Path) -> dict[str, str]:
    """要放进包里的说明：源码里的相对路径 → 包里的相对路径。缺一件就停。"""
    wanted = {**PAGES, **{f"docs/随包/{p.name}": p.name for p in sorted((source / "docs" / "随包").glob("*.txt"))}}
    if lost := [name for name in ("LICENSE", GUIDE, *wanted) if not (source / name).is_file()]:
        raise BuildError("缺这几件，不能构建：" + "、".join(lost))
    if hashlib.sha256(license_text(source)).hexdigest() != AGPL:
        raise BuildError("LICENSE 和 AGPLv3 官方全文对不上。")
    return wanted


def license_text(source: Path) -> bytes:
    return (source / "LICENSE").read_bytes().replace(b"\r\n", b"\n")


def about(path: Path) -> dict[str, str]:
    """about.json 里的几样。读不出来的当没有填。"""
    try:
        told = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        told = None
    told = told if isinstance(told, dict) else {}
    return {k: v.strip() if isinstance(v := told.get(k), str) else "" for k in ("name", "version", "tag", "official", "source", "copyright")}


def unfilled(told: dict[str, str]) -> list[str]:
    """about.json 里还缺什么、哪里不对。空就是齐了。"""
    names = {"name": "名字", "version": "版本号", "tag": "标签", "official": "官方仓库地址", "source": "这一版源码的地址", "copyright": "版权署名"}
    wrong = [f"{ABOUT} 没有填{words}（{key}）" for key, words in names.items() if not told[key]]
    for key in ("official", "source"):
        try:
            whole = urlsplit(told[key]).scheme == "https" and bool(urlsplit(told[key]).hostname)
        except ValueError:
            whole = False
        if told[key] and not whole:
            wrong.append(f"{ABOUT} 的{names[key]}（{key}）不是完整的 https 网址")
    if re.search(r"版权|©|\(c\)|copyright", told["copyright"], re.I):
        wrong.append(f"{ABOUT} 的版权署名只写年份和名字，“版权 ©”由程序添上")
    if told["version"] and told["tag"] and told["tag"] != f"v{told['version']}":
        wrong.append(f"{ABOUT} 的标签和版本号对不上")
    if told["tag"] and told["source"] and told["tag"] not in told["source"]:
        wrong.append(f"{ABOUT} 的源码地址里没有这一版的标签")
    return wrong


def outdated(guide: str, tag: str, versions: dict[str, str]) -> list[str]:
    """“取得源码”那一页写的版本，要和这一次真带进去的一样。"""
    return [f"取得源码.txt 里没有写 {name} {version}" for name, version in (("新译局", tag), *versions.items())
            if version and not re.search(rf"(?<![\w.]){re.escape(version)}(?![\w]|\.\d)", guide)]


# --- 程序 ---


def _referenced(source: Path, folders: tuple[str, ...]) -> set[Path]:
    """样书册里带“路径”的项指到别处的那几个文件。"""
    found: set[Path] = set()

    def walk(value: object, base: Path) -> None:
        if isinstance(value, dict):
            if isinstance(path := value.get("路径"), str):
                found.add((base / path).resolve())
            for item in value.values():
                walk(item, base)
        elif isinstance(value, list):
            for item in value:
                walk(item, base)

    for folder in folders:
        for book in (source / folder).rglob("*.json"):
            walk(json.loads(book.read_text(encoding="utf-8")), book.parent)
    return found


def copy_program(source: Path, out: Path) -> None:
    source = source.resolve()
    wanted = {p for p in (source / "src").rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    wanted.add(source / "scripts" / "book.py")
    for folder in SAMPLE_DIRS:
        wanted.update(p for p in (source / folder).rglob("*") if p.is_file() and p.name != "MANIFEST.md")  # 那份只给改仓库的人看
    wanted |= _referenced(source, SAMPLE_DIRS)
    for path in sorted(wanted):
        if not path.is_file():
            raise BuildError(f"样书册指到的文件不在：{path.name}")
        target = out / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


# --- 运行环境 ---


def copy_runtime(out: Path, licenses: Path) -> dict[str, str]:
    """本机 CPython 的必需部分，加 tkinter 和 pypdfium2。"""
    if sys.version_info[:2] != (3, 13):
        raise BuildError("要用 Python 3.13 构建")
    root = Path(sys.base_prefix)
    out.mkdir(parents=True)
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python313.dll", "vcruntime140.dll", "vcruntime140_1.dll",
                 "LICENSE.txt"):
        shutil.copy2(root / name, out / name)

    def wanted(name: str) -> bool:
        return name not in LEFT_OUT and not name.startswith(("_test", "_ctypes_test")) and not name.endswith((".pyc", ".ico", ".lib"))

    pairs = []
    for folder in ("DLLs", "Lib", "tcl/tcl8", "tcl/tcl8.6", "tcl/tk8.6"):
        for here, dirs, names in os.walk(root / folder):
            dirs[:] = [d for d in dirs if wanted(d)]
            target = out / Path(here).relative_to(root)
            target.mkdir(parents=True, exist_ok=True)
            pairs += [(Path(here) / n, target / n) for n in names if wanted(n)]
    with ThreadPoolExecutor(8) as hands:  # 两千多个小文件，一个个拷太慢
        list(hands.map(lambda pair: shutil.copy2(*pair), pairs))
    site = out / "Lib" / "site-packages"
    versions = {"python": sys.version.split()[0]}
    for package in PACKAGES:
        dist = distribution(package)
        home = Path(str(dist.locate_file(""))).resolve()
        versions[package] = dist.version
        for item in dist.files or []:
            path = Path(str(dist.locate_file(item))).resolve()
            parts = PurePosixPath(str(item)).parts
            if not path.is_relative_to(home) or "__pycache__" in parts or path.suffix == ".pyc" or path.name == "direct_url.json":
                continue
            if "licenses" in parts:  # 许可只放进“第三方许可”一处：原来那层路径太深，程序夹放得深时拷不动
                target = licenses / package / "-".join(parts[parts.index("licenses") + 1:])
            else:
                target = site / path.relative_to(home)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    shutil.copy2(root / "LICENSE.txt", licenses / "Python-LICENSE.txt")
    shutil.copy2(root / "tcl" / "tk8.6" / "license.terms", licenses / "TclTk-license.terms")
    return versions


def _clean_env(**more: str) -> dict[str, str]:
    """带出去的解释器用的环境：不靠这台电脑装的任何 Python。"""
    env = {**os.environ, "PATH": str(Path(os.environ["WINDIR"]) / "System32"), "PYTHONIOENCODING": "utf-8",
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", **more}
    for name in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    return env


def precompile(out: Path) -> None:
    """预先编好字节码：按内容认，整夹搬走也照用，运行时不用往程序夹里写。

    用带出去的解释器编、散列种子固定，同一份源码两次编出来一样。
    """
    done = subprocess.run(
        [str(out / "运行环境" / "python.exe"), "-m", "compileall", "-q", "-f", "-j", "0", "--invalidation-mode", "unchecked-hash",
         "-s", str(out), str(out / "运行环境" / "Lib"), str(out / "程序" / "src")],
        env=_clean_env(PYTHONHASHSEED="0"), capture_output=True, check=False)
    if done.returncode:
        raise BuildError("预编字节码没有过：\n" + done.stdout.decode("utf-8", "replace")[-1500:])


def check_runtime(out: Path) -> None:
    """用带出去的解释器自己试一遍：库都在，搜索路径没有伸到夹外。"""
    check = ("import os, sys, tkinter, pypdfium2, sqlite3, ssl; sys.path.insert(0, 'src'); "
             "from xinyiju import workbench, desk_host; tkinter.Tcl(); "
             "home = os.path.normcase(os.path.dirname(os.path.realpath(sys.executable))); "
             "here = os.path.normcase(os.path.realpath('.')); "
             "stray = [p for p in sys.path if p and not os.path.normcase(os.path.realpath(p)).startswith((home, here))]; "
             "sys.exit('路径伸到了夹外：' + repr(stray) if stray else 0)")
    done = subprocess.run([str(out / "运行环境" / "python.exe"), "-c", check], cwd=out / "程序", env=_clean_env(),
                          capture_output=True, check=False)
    if done.returncode:
        raise BuildError("带出去的运行环境没有过检查：\n" + done.stderr.decode("utf-8", "replace"))


# --- 样书：给读者亲手试“选文件” ---

_SAMPLE_LINES = ("The lamp keeper wrote a short note every evening.", "The ferry came late, and nobody minded.",
                 "In spring the gulls returned to the old pier.", "He closed the book and trimmed the wick.")


def _settled(data: bytes) -> bytes:
    """压缩包里的时间钉死，同一份内容两次做出来一样。"""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
            new.writestr(info, old.read(name))
    return out.getvalue()


def make_samples(source: Path, out: Path) -> None:
    """海港小书的 PDF（照样书册现造的那一份）和自制的 DOCX、EPUB 小样。造小样用收件测试现成的那套。"""
    out.mkdir()
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
            "from xinyiju.fake_answers import load_answers; "
            "book = next(b for b in load_answers(Path(sys.argv[2])).values() if b.name == '海港小书'); "
            "Path(sys.argv[3]).write_bytes(book.pdf)")
    subprocess.run([sys.executable, "-B", "-c", code, str(source / "src"), str(source / SAMPLE_DIRS[1]), str(out / "海港小书.pdf")],
                   check=True)
    spec = importlib.util.spec_from_file_location("_intake_samples", source / "tests" / "test_intake" / "samples.py")
    made = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    dont = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(made)  # type: ignore[union-attr]
    finally:
        sys.dont_write_bytecode = dont
    body = made.p("The Lamp Keeper", '<w:pStyle w:val="h1"/>') + "".join(made.p(line) for line in _SAMPLE_LINES)
    body += '<w:p><w:r><w:t xml:space="preserve">A footnote follows.</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
    (out / "自制小样.docx").write_bytes(_settled(made.docx(body)))
    chapters = [(f"c{n}.xhtml", made.xhtml(f"<h1>Chapter {n}</h1>" + "".join(f"<p>{line}</p>" for line in _SAMPLE_LINES[n - 1:n + 1])), True)
                for n in (1, 2)]
    (out / "自制小样.epub").write_bytes(_settled(made.epub(chapters)))


def _for_notepad(page: Path) -> bytes:
    return "\ufeff".encode("utf-8") + page.read_text(encoding="utf-8-sig").replace("\n", "\r\n").encode("utf-8")


# --- 核对 ---


def verify(folder: Path) -> list[str]:
    """按构建记录核一个做好的夹。交回对不上的话；空就是一件不差。"""
    record = json.loads((folder / "构建记录.json").read_text(encoding="utf-8"))["文件"]
    there = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*") if p.is_file()}
    there.pop("构建记录.json", None)
    wrong = [f"缺：{name}" for name in sorted(record.keys() - there.keys())]
    wrong += [f"多出：{name}" for name in sorted(there.keys() - record.keys())]
    wrong += [f"改过：{name}" for name in sorted(record.keys() & there.keys())
              if hashlib.sha256(there[name].read_bytes()).hexdigest() != record[name]]
    return wrong


# --- 合起来 ---


def build(output: Path, *, allow_dirty: bool = False) -> Path:
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise BuildError("输出夹里已经有东西了，换一个空的。")
    if output.is_relative_to(REPO_ROOT):
        raise BuildError("输出夹不要放在仓里。")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "src-tree"
        source.mkdir()
        record: dict[str, object] = {"产品": "", "版本": "", "标签": "", "源码": "", **take_source(source, allow_dirty)}
        wanted, told = pages(source), about(source / ABOUT)
        lacking = unfilled(told) + [f"{name} 里还有没填的记号" for name in (*wanted, GUIDE, ABOUT)
                                    if (source / name).is_file() and BLANKS.search((source / name).read_bytes())]
        if lacking and not allow_dirty:
            raise BuildError("公开信息还没有填好，不能做正式的包：\n" + "\n".join(lacking))
        record.update(产品=told["name"], 版本=told["version"], 标签=told["tag"], 源码=told["source"], 没有填好的=lacking)
        compile_shell(source, output)
        rendered = compile_renderer(source, output / "排版")
        record["排版程序"] = "排版/排版.exe" if rendered else "没有：这一版没有 desktop/render 源码"
        copy_program(source, output / "程序")
        licenses = output / "第三方许可"
        licenses.mkdir()
        record["依赖"] = copy_runtime(output / "运行环境", licenses)
        vendor = source / "desktop" / "vendor" / "webview2"
        for name in ("WEBVIEW2-LICENSE.txt", "WEBVIEW2-NOTICE.txt"):
            shutil.copy2(vendor / name, licenses / name)
        record["依赖"]["webview2"] = WEBVIEW_VERSION  # type: ignore[index]
        if stale := outdated((source / "docs/许可/取得源码.txt").read_text(encoding="utf-8"), told["tag"], {**record["依赖"], "源码地址": told["source"]}):  # type: ignore[dict-item]
            if not allow_dirty:
                raise BuildError("源码说明和这次带的版本对不上：\n" + "\n".join(stale))
            lacking += stale
        make_samples(source, output / "样书")
        shutil.copy2(source / GUIDE, output / "使用说明.md")
        (output / "LICENSE.txt").write_bytes(license_text(source))  # 官方原文，一个字节不改
        for name, place in wanted.items():  # 记事本双击就开：带 BOM，换行照 Windows
            (output / place).write_bytes(_for_notepad(source / name))
    start = {"python": "运行环境\\python.exe", "args": ["scripts\\book.py"], "cwd": "程序"}
    (output / "启动.json").write_text(json.dumps(start, ensure_ascii=False, indent=1), encoding="utf-8")
    (output / APART).write_bytes(APART_LINES.encode("ascii"))
    precompile(output)
    check_runtime(output)
    record["文件"] = {p.relative_to(output).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(output.rglob("*")) if p.is_file()}
    (output / "构建记录.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="做程序目录")
    parser.add_argument("output", type=Path, help="输出夹（不存在或者空的）；带 --核对 时是做好的夹")
    parser.add_argument("--核对", dest="verify", action="store_true")
    parser.add_argument("--允许未提交", dest="allow_dirty", action="store_true")
    args = parser.parse_args()
    if args.verify:
        try:
            wrong = verify(args.output)
        except (OSError, ValueError, KeyError) as exc:
            print(f"核不了：{exc}")
            return 1
        print("\n".join(wrong) if wrong else "核对过了：和构建记录一件不差。")
        return 1 if wrong else 0
    try:
        out = build(args.output, allow_dirty=args.allow_dirty)
    except (BuildError, OSError, subprocess.CalledProcessError) as exc:
        print(f"没有做成：{exc}")
        return 1
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"做好了：{out / EXE}（整夹 {size / 1e6:.0f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
