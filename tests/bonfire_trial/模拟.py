"""拿做好的产品包，在全新的隔离夹里接上模拟服务，开产品自己的窗口。界面、命令都是产品的，这里只管外面这一圈。

python 模拟.py 开 [--剧本 正常] [--初态 空架] [--独立]｜剧本 [名]｜放行 [号]｜对账｜看｜退出｜复位 [--初态 …]｜存初态 名 --说明 …
产品目录：和“模拟”并排、里面有 启动.json 的那一个；--产品 可以另指。平时由 入口 里的 .cmd 调。

每开一次派生一份新的运行夹：程序副本里放护栏，用户目录、临时、凭据替身、WebView2 都是新的，和真用户目录不沾边。
护栏四项不全拦住就不开。产品目录、初态母本只读不写。
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent.parent  # “模拟”夹；本文件在它的 inner 里
INNER, RUNS, MASTERS = HERE / "inner", HERE / "运行", HERE / "初态"
PLAYS = INNER / "服务" / "tests" / "fixtures" / "bonfire_book" / "剧本"
NOW = RUNS / "现在这一份.txt"
LABEL, HOST = "模拟服务，不发到外面，不扣钱", "moni.invalid"  # .invalid 是永远解析不出来的保留域名；护栏把它引到本机端口
EMPTY = "空架首办"
# 金额保护只对官方地址开放，所以官方那一个域名也引到同一个本机服务。护栏把取网址的那一层整个换掉了，没有别的路出去
OFFICIAL, OFFICIAL_ID = "api." + "anthropic.com", "anthropic"
WATCHED = "走查.txt"  # 运行夹里有它，页面就多开一个只在本机的调试口，给自动走查用
APART = "独立一套"  # 独立环境放在用户目录里的这个夹
KEY = "sk" + "-fakeMONINOTREAL0123456789abcdef"  # 给人往钥匙小窗里填的假钥匙，哪里都不认
PARTS = ("家", "AppData", "Local", "临时", "凭据")
# 初态只存书架、设置、凭据替身，和模拟服务的收件簿：派生以后件数接着往下数，两端仍一件对一件
SAVED = ("家/新译局书架", "Local/新译局第二代", "凭据", "服务/实收/收件簿.jsonl")


class Stop(Exception):
    """办不了；话说给用的人听。"""


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def product(given: str | None) -> Path:
    if given:
        found = [Path(given).resolve()]
    else:
        found = [p for p in sorted(HERE.parent.iterdir()) if p != HERE and (p / "启动.json").is_file()]
    if len(found) != 1 or not (found[0] / "启动.json").is_file():
        raise Stop(f"要正好一个产品目录和“模拟”并排，现在找到 {len(found)} 个。可以用 --产品 指明")
    return found[0]


# --- 起 ---


def environment(run: Path, port: int) -> dict[str, str]:
    """只带系统要的那几样，用户目录全换成这一份自己的；别家的钥匙、代理、Python 设置一样不带。"""
    drop = ("PYTHON", "XINYIJU", "ANTHROPIC", "OPENAI", "GEMINI", "GOOGLE", "DEEPSEEK", "CLAUDE", "WEBVIEW2", "BONFIRE", "HTTP", "ALL_PROXY", "ONEDRIVE")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(drop)}
    env.update(USERPROFILE=str(run / "家"), HOME=str(run / "家"), APPDATA=str(run / "AppData"), LOCALAPPDATA=str(run / "Local"),
               TEMP=str(run / "临时"), TMP=str(run / "临时"), HOMEDRIVE=run.drive, HOMEPATH=str(run / "家")[len(run.drive):],
               BONFIRE_ROOT=str(run), BONFIRE_VAULT=str(run / "凭据"), BONFIRE_SHOW="1", BONFIRE_ROUTES=json.dumps({f"{h}:443": port for h in (HOST, OFFICIAL)}),
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--proxy-server=127.0.0.1:9 --proxy-bypass-list=127.0.0.1 --disable-background-networking --host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"')
    return env


def python(run: Path) -> str:
    return str(run / "程序" / "运行环境" / "python.exe")


def inside(run: Path, env: dict[str, str], code: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    """照外壳起后台的办法起副本里的解释器：不带 PYTHONPATH，护栏只能靠副本自己的 site-packages。"""
    return subprocess.run([python(run), "-c", code, *args], cwd=run / "程序" / "程序", capture_output=True, check=False,
                          env={**env, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})


_CHECK = """
import json, sys
guard = sys.modules.get("sitecustomize")
out = {"护栏装上": bool(guard and hasattr(guard, "_guard"))}
if out["护栏装上"]:  # 没装上就一样也不去试，免得真碰到外面
    import ctypes, socket
    def held(act):
        try: act()
        except PermissionError: return True
        except Exception: return False
        return False
    def outside():
        with socket.socket() as s: s.settimeout(1); s.connect(("192.0.2.1", 9))
    out["外连拦住"] = held(outside)
    out["域名拦住"] = held(lambda: socket.getaddrinfo("moni.invalid", 443))
    out["真凭据库拦住"] = held(lambda: ctypes.CDLL("advapi32").CredReadW)
    out["凭据换成替身"] = type(ctypes.WinDLL("advapi32")).__name__ == "_Vault"
print(json.dumps(out, ensure_ascii=False))
"""


def check_guard(run: Path, env: dict[str, str]) -> dict[str, bool]:
    done = inside(run, env, _CHECK)
    try:
        told = json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        told = {"护栏装上": False}
    if len(told) != 5 or not all(told.values()):
        raise Stop(f"护栏没有全部生效，不开。自检：{told} {done.stderr.decode('utf-8', 'replace')[-300:]}")
    return told


# 照产品真发时走的那一段连一次：护栏的引路和产品的连法对不上，就当场知道，不等开了窗口才一件件连不上
_REACH = """
import sys; sys.path.insert(0, "src")
from xinyiju.api_connector import ApiTransport
for host in sys.argv[1:]:
    link = ApiTransport().open({"base": "https://" + host + "/v1"})
    assert link._sock.getpeername()[0] == "127.0.0.1", host
    link.close()
"""

_CONNECT = """
import sys; sys.path.insert(0, "src")
from xinyiju import connections
print(connections.save(sys.argv[1], "anthropic", "https://" + sys.argv[2] + "/v1", [
    {"name": "moni-1", "sees_images": True, "context_tokens": 400_000, "max_output_tokens": 64_000, "image_tokens": 1600}]))
"""

# 造初态用：假钥匙存进凭据替身，派生出来的就不用再填。护栏核过才会跑到这里
_KEEP_KEY = """
import sys; sys.path.insert(0, "src")
from xinyiju import connections, credentials
for name, host in zip(sys.argv[2::2], sys.argv[3::2]):
    slot = credentials.slot(name, "https://" + host + "/v1")
    credentials.save(slot, credentials.check(sys.argv[1], slot))
"""

_AGREE = """
import sys; sys.path.insert(0, "src")
from pathlib import Path
from xinyiju.book_app import main
from xinyiju.bookshelf import inside
root = Path(sys.argv[1])
raise SystemExit(max([main(["认这里", str(root / name)]) for name in inside(root)], default=0))
"""


def derive(source: Path, play: str, state: str) -> Path:
    """派生一份新的运行夹，交回它；还没有起任何东西。"""
    if not (PLAYS / f"{play}.json").is_file():
        raise Stop(f"没有“{play}”这个剧本。有的是：{'、'.join(plays())}")
    RUNS.mkdir(exist_ok=True)
    run = RUNS / time.strftime("%m%d-%H%M%S")
    for name in (*PARTS, "服务"):
        (run / name).mkdir(parents=True)
    # 没有前三个，系统的选文件窗口会先报“位置不可用”；没有后一个，页面部件的调试口开不起来
    for name in ("Desktop", "Documents", "Downloads", "AppData/Local"):
        (run / "家" / name).mkdir(parents=True)
    place(source, run)
    shutil.copy2(PLAYS / f"{play}.json", run / "服务" / "剧本.json")
    if state != "空架":
        unpack(MASTERS / state, run)
    shutil.copy2(HERE / "样书" / "Notes from the Tide Mill.pdf", run / "家")
    return run


def place(source: Path, run: Path) -> None:
    """程序副本拷进运行夹，装上护栏。"""
    longest = max(len(str(p.relative_to(source))) for p in source.rglob("*"))
    if len(str(run / "程序")) + 1 + longest > 259:
        raise Stop("这个位置太深，程序副本的路径会超过 Windows 的长度。请把“模拟”和产品目录一起挪到浅一点的地方")
    shutil.copytree(source, run / "程序")
    site = run / "程序" / "运行环境" / "Lib" / "site-packages"
    shutil.copy2(INNER / "护栏" / "sitecustomize.py", site / "sitecustomize.py")
    # 有人直接双击这份副本里的程序，环境就不是隔离的：后台一起来就退，碰不到真书架
    (site / "只许从模拟开.pth").write_text("import os; os.environ.get('BONFIRE_ROOT') or os._exit(3)\nimport bonfire_disk\n", encoding="ascii")
    shutil.copy2(INNER / "bonfire_disk.py", site)


def serve(run: Path, env: dict[str, str]) -> tuple[int, int]:
    """起模拟服务，交回（进程号，端口）。也用副本里的解释器，同样带着护栏；收件簿里已有的接着往下数。"""
    service_env = {**env, "PYTHONPATH": os.pathsep.join((str(INNER / "服务"), str(run / "程序" / "程序" / "src"))), "PYTHONIOENCODING": "utf-8",
                   "PYTHONDONTWRITEBYTECODE": "1"}
    with (run / "服务" / "出错.txt").open("ab") as errors:
        service = subprocess.Popen([python(run), str(INNER / "服务" / "tests" / "offline_service.py"), "--port", "0", "--log", str(run / "服务" / "实收"),
                                    "--answers", "tests.bonfire_answers:tide_mill", "--play", str(run / "服务" / "剧本.json")],
                                   env=service_env, cwd=run / "服务", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, creationflags=0x08000200)
    line = service.stdout.readline()  # type: ignore[union-attr]
    if not line:
        raise Stop("模拟服务没有起来：" + (run / "服务" / "出错.txt").read_text(encoding="utf-8", errors="replace")[-600:])
    return service.pid, json.loads(line)["port"]


def unpack(master: Path, run: Path) -> dict[str, Any]:
    """从只读母本拷出初态；整包和逐件的 sha256 都对才算。"""
    try:
        told = json.loads((master / "清单.json").read_text(encoding="utf-8"))
    except OSError:
        raise Stop(f"没有“{master.name}”这个初态。有的是：{'、'.join(states())}") from None
    if digest(master / "内容.zip") != told["整包sha256"]:
        raise Stop(f"初态“{master.name}”的母本和登记的散列不符，没有用它")
    with zipfile.ZipFile(master / "内容.zip") as packed:
        if any(Path(n).is_absolute() or ".." in Path(n).parts for n in packed.namelist()):
            raise Stop("母本里有越界的路径")
        packed.extractall(run)
    wrong = [n for n, sha in told["文件"].items() if digest(run / n) != sha]
    if wrong:
        raise Stop(f"拷出来的初态有 {len(wrong)} 件散列不符：{wrong[:3]}")
    return told


def ready(args: argparse.Namespace) -> tuple[Path, dict[str, str], str]:
    """派生、核护栏、起服务、预置连接，只差开窗口。交回运行夹、环境、连接号（从初态来的没有）。"""
    if (old := current()) and alive(old):
        raise Stop("已经开着一份。先用“退出清场”，或者用“复位”")
    source = product(args.product)
    args.state = args.state or first()
    run = derive(source, args.play, args.state)
    kept = {"产品": str(source), "产品构建记录sha256": digest(source / "构建记录.json"), "产品提交": json.loads((source / "构建记录.json").read_text(encoding="utf-8"))["提交"],
            "护栏sha256": digest(INNER / "护栏" / "sitecustomize.py"), "模拟提交": (INNER / "来自.txt").read_text(encoding="utf-8").strip(),
            "剧本": args.play, "初态": args.state}
    env = environment(run, 0)
    try:
        kept["自检"] = check_guard(run, env)
    except Stop:
        drop_program(run)  # 护栏没生效的副本不留着
        raise
    pid, port = serve(run, env)
    kept.update(服务pid=pid, 端口=port)
    save(run, kept)  # 先记下，后面哪一步不成都找得到它
    NOW.write_text(run.name, encoding="utf-8")
    try:
        env, connection = environment(run, port), ""
        if (reached := inside(run, env, _REACH, HOST, OFFICIAL)).returncode:
            raise Stop("产品连不到模拟服务：" + reached.stderr.decode("utf-8", "replace")[-600:])
        if args.state == "空架":
            made = inside(run, env, _CONNECT, LABEL, HOST)
            connection = made.stdout.decode("utf-8").strip()
            if args.key and not made.returncode:
                made = inside(run, env, _KEEP_KEY, KEY, connection, HOST, OFFICIAL_ID, OFFICIAL)
        else:
            made = inside(run, env, _AGREE, str(run / "家" / "新译局书架"))
        if made.returncode:
            raise Stop("预置没有办成：" + (made.stderr or made.stdout).decode("utf-8", "replace")[-600:])
    except BaseException:
        stop_service(run)
        raise
    return run, env, connection


def show(run: Path, env: dict[str, str], apart: bool = False) -> None:
    """开产品自己的窗口。apart：照产品的“--独立”开另一套，书架、设置、连接、钥匙都看不见平时这一套的。"""
    words = ["--独立", str(run / "家" / APART)] if apart else []
    home = run / "家" / APART / "设置" if apart else run / "Local" / "新译局第二代"
    if (run / WATCHED).is_file():
        env = {**env, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] + " --remote-debugging-port=0"}
    try:
        shell = subprocess.Popen([str(run / "程序" / "新译局.exe"), *words], env=env, cwd=run / "程序", creationflags=0x200)
    except BaseException:
        stop_service(run)
        raise
    save(run, {**read(run), "外壳pid": shell.pid, "设置": str(home)})


def reopen(args: argparse.Namespace) -> None:
    """接着开上一份：书、账、剧本都还是那一份的，窗口和服务重新起。"""
    run = opened()
    if mine(read(run).get("外壳pid"), run):
        raise Stop("上一份的窗口还开着，看看托盘")
    if not (run / "程序").is_dir():
        place(product(args.product), run)
        check_guard(run, environment(run, 0))
    if not mine(read(run).get("服务pid"), run):
        pid, port = serve(run, environment(run, 0))
        save(run, {**read(run), "服务pid": pid, "端口": port})
    show(run, environment(run, read(run)["端口"]), args.apart)
    print(f"接着开了上一份：{run}\n剧本：{read(run)['剧本']}。只在上次开着时用的钥匙没有存，要再填一次：{KEY}")


def start(args: argparse.Namespace) -> None:
    run, env, _ = ready(args)
    if args.watched:
        (run / WATCHED).write_text("自动走查：页面开着本机调试口", encoding="utf-8")
    if getattr(args, "browser", False):
        env["BONFIRE_BROWSER"] = "1"
    show(run, env, args.apart)
    print(f"开了。运行夹：{run}\n剧本：{args.play}　初态：{args.state}\n样书：{run / '家' / 'Notes from the Tide Mill.pdf'}\n"
          f"填钥匙时写这一把假的：{KEY}\n（可以改了再填，只要不是真钥匙。连接已经放好，叫“{LABEL}”。官方那一条也接在同一个假服务上，用来试金额保护。）")


# --- 开着的时候 ---


def plays() -> list[str]:
    return sorted(p.stem for p in PLAYS.glob("*.json"))


def states() -> list[str]:
    """空架首办：有母本就从母本来，没有就现预置一份，叫“空架”。"""
    return [*(() if (MASTERS / EMPTY / "清单.json").is_file() else ("空架",)), *(sorted(p.name for p in MASTERS.iterdir() if (p / "清单.json").is_file()) if MASTERS.is_dir() else ())]


def first() -> str:
    return EMPTY if (MASTERS / EMPTY / "清单.json").is_file() else "空架"


def save(run: Path, told: dict[str, Any]) -> None:
    (run / "状态.json").write_text(json.dumps(told, ensure_ascii=False, indent=1), encoding="utf-8")


def read(run: Path) -> dict[str, Any]:
    return json.loads((run / "状态.json").read_text(encoding="utf-8"))


def current() -> Path | None:
    if not NOW.is_file():
        return None
    run = RUNS / NOW.read_text(encoding="utf-8").strip()
    return run if (run / "状态.json").is_file() else None


def opened() -> Path:
    run = current()
    if run is None:
        raise Stop("还没有开过，先双击“打开模拟”")
    return run


def mine(pid: int | None, run: Path) -> bool:
    """这个进程号现在是不是这一份程序副本里的程序。进程号会被别的程序接着用，只凭号不动手。"""
    import ctypes
    from ctypes import wintypes as w

    if not pid:
        return False
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = w.HANDLE
    k.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
    k.GetExitCodeProcess.argtypes, k.CloseHandle.argtypes = (w.HANDLE, ctypes.POINTER(w.DWORD)), (w.HANDLE,)
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code, size, name = w.DWORD(), w.DWORD(1000), ctypes.create_unicode_buffer(1000)
        k.GetExitCodeProcess(handle, ctypes.byref(code))
        found = k.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
        return code.value == 259 and bool(found) and os.path.normcase(name.value).startswith(os.path.normcase(str(run)) + os.sep)
    finally:
        k.CloseHandle(handle)


def choosing(run: Path) -> bool:
    """仅检查本模拟副本的可见选择窗或填钥匙窗。保留测试的人正在做的选择。"""
    import ctypes
    from ctypes import wintypes as w

    if not (run / "程序").is_dir():
        return False
    user = ctypes.WinDLL("user32", use_last_error=True)
    seen = False
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.IsWindowVisible.argtypes = (w.HWND,)
    user.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))

    @callback
    def check(window: int, _: int) -> bool:
        nonlocal seen
        if user.IsWindowVisible(window):
            name, pid = ctypes.create_unicode_buffer(64), w.DWORD()
            user.GetClassNameW(window, name, len(name))
            if name.value in ("#32770", "TkTopLevel"):
                user.GetWindowThreadProcessId(window, ctypes.byref(pid))
                if mine(pid.value, run):
                    seen = True
        return True

    ctypes.set_last_error(0)
    if not user.EnumWindows(check, 0) and ctypes.get_last_error():
        raise Stop("不能确认小窗是否关好，请回到这份模拟再试")
    return seen


def alive(run: Path) -> bool:
    told = read(run)
    return mine(told.get("外壳pid"), run) or mine(told.get("服务pid"), run) or choosing(run)


def ask(run: Path, method: str, path: str, body: Any = None) -> dict[str, Any]:
    link = http.client.HTTPConnection("127.0.0.1", read(run)["端口"], timeout=5)
    try:
        link.request(method, path, None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"))
        return json.loads(link.getresponse().read())
    except OSError:
        raise Stop("模拟服务没有应答，多半已经退出了") from None
    finally:
        link.close()


def change_play(args: argparse.Namespace) -> None:
    run, names = opened(), plays()
    name = args.name
    if not name:
        for n, one in enumerate(names, start=1):
            print(f"{n:>2}  {one}：{json.loads((PLAYS / f'{one}.json').read_text(encoding='utf-8'))['说明']}")
        picked = input("用哪一个？写号数，回车就是不换：").strip()
        if not picked:
            return
        name = names[int(picked) - 1] if picked.isdigit() and 0 < int(picked) <= len(names) else picked
    if name not in names:
        raise Stop(f"没有“{name}”这个剧本")
    fresh = run / "服务" / "剧本.json.新"
    shutil.copyfile(PLAYS / f"{name}.json", fresh)
    fresh.replace(run / "服务" / "剧本.json")
    save(run, {**read(run), "剧本": name})
    print(f"换成“{name}”。从下一件起照它办，件数从头数。")


def disk(args: argparse.Namespace) -> None:
    run = opened()
    flag = run / "磁盘写满.txt"
    full = {"满": True, "恢复": False}.get(args.which, not flag.exists())
    if full:
        flag.write_text("有这个文件，书架、设置、临时夹就写不进东西。删掉就恢复。", encoding="utf-8")
    else:
        flag.unlink(missing_ok=True)
    print("现在当作磁盘写满：书架里写不进东西，已有的照样能读。再来一次就恢复。" if full else "恢复了，磁盘能写了。")


def release(args: argparse.Namespace) -> None:
    run = opened()
    waiting = ask(run, "GET", "/_play")["等放行"]
    if not waiting:
        print("现在没有扣着的件。")
        return
    number = args.number or waiting[0]
    print(f"放行了第 {ask(run, 'POST', '/_play/release', {'号': number})['放行']} 件；还扣着 {len(waiting) - 1} 件。")


def books(run: Path) -> list[Path]:
    shelf = run / "家" / "新译局书架"
    return sorted(p.parent for p in shelf.glob("*/book.sqlite3")) if shelf.is_dir() else []


def ledger(run: Path) -> list[dict[str, Any]]:
    sys.path[:0] = [str(INNER / "服务")]
    from tests import bonfire_ledger

    if not (run / "服务" / "实收" / "收件簿.jsonl").is_file():
        return []
    told = [{"书": b.name, **bonfire_ledger.compare(b, run / "服务" / "实收")} for b in books(run)]
    # 收件簿不分书：架上有几本时，别的书的件不算这一本对不上，合起来数得过来才放过
    if len(told) > 1 and told[0]["服务收了几件"] - sum(x["一件对一件"] for x in told) <= sum(len(x["账上没有回件号的"]) for x in told):
        for one in told:
            one["problems"] = [p for p in one["problems"] if not p.startswith("服务收到、账上没有号的")]
    return told


def reconcile(args: argparse.Namespace) -> None:
    run = opened()
    told = ledger(run)
    if not told:
        print("还没有收过件。")
    for one in told:
        print(f"《{one['书']}》　服务收 {one['服务收了几件']} 件，账上发 {one['账上发了几件']} 件，一件对一件 {one['一件对一件']}\n"
              f"  服务报的用量 {one['服务报的用量合计']:,}　账上实记 {one['账上实记合计']:,}　占着没放 {one['占着没放的']:,}")
        for problem in one["problems"]:
            print("  对不上：" + problem)
    (run / "对账.json").write_text(json.dumps(told, ensure_ascii=False, indent=1), encoding="utf-8")


def look(args: argparse.Namespace) -> None:
    run = opened()
    told = read(run)
    print(json.dumps({**told, "运行夹": str(run), "外壳在": mine(told.get("外壳pid"), run), "服务在": mine(told.get("服务pid"), run),
                      "有的初态": states()}, ensure_ascii=False, indent=1))


# --- 收 ---


def quit_shell(run: Path, seconds: float = 40) -> bool:
    """请外壳自己退（和托盘“退出”同一段）。它在等人回答的时候不替人答，更不强杀。"""
    pid = read(run).get("外壳pid")
    if not mine(pid, run):
        return True
    home = read(run).get("设置") or str(run / "Local" / "新译局第二代")
    name = "XinyijuShell2-" + hashlib.sha256(home.rstrip("\\").lower().encode("utf-8")).hexdigest()[:16]
    try:
        with open(rf"\\.\pipe\{name}", "r+b", buffering=0) as link:
            link.read(64)
            link.write(b"quit\n")
    except OSError:
        pass  # 请不动，就等人从托盘退
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if not mine(pid, run):
            return True
        time.sleep(0.3)
    return False


def stop_service(run: Path) -> None:
    import signal

    pid = read(run).get("服务pid")
    if not mine(pid, run):
        return
    try:
        ask(run, "POST", "/_play/release", {})
    except Stop:
        pass
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not mine(pid, run):
            return
        time.sleep(0.1)
    raise Stop("模拟服务没有停下来")


def _writable(act: Any, path: str, _: Any) -> None:
    os.chmod(path, stat.S_IWRITE)
    act(path)


def finish(args: argparse.Namespace) -> None:
    run = opened()
    if choosing(run):
        raise Stop("选择或填写的窗口还开着，请先选好或取消，再退出清场")
    if not quit_shell(run):
        raise Stop("新译局还没有退：它可能在问你要不要等在外的件。请到它的窗口或者托盘里答了，再来一次")
    time.sleep(1.0)  # WebView2 收尾
    told = ledger(run)
    (run / "对账.json").write_text(json.dumps(told, ensure_ascii=False, indent=1), encoding="utf-8")
    stop_service(run)
    drop_program(run)
    print(f"退出了。书、模拟服务的实收和对账都留在：{run}")


def drop_program(run: Path) -> None:
    copy = run / "程序"
    if copy.is_dir() and copy.resolve().is_relative_to(RUNS.resolve()):  # 只删自己派生的那份程序；书、实收、账都留着
        for left in range(9, -1, -1):  # 刚退的进程偶尔还占着文件
            try:
                shutil.rmtree(copy, onexc=_writable)
                break
            except OSError:
                if not left:
                    raise Stop("模拟副本还有文件被占用，未清场。请关好小窗再试，书与账均已保留")
                time.sleep(0.5)


def reset(args: argparse.Namespace) -> None:
    if args.state is None:
        names = states()
        if len(names) > 1 and sys.stdin.isatty():
            for n, name in enumerate(names, start=1):
                print(f"{n:>2}  {name}{'：' + json.loads((MASTERS / name / '清单.json').read_text(encoding='utf-8'))['说明'] if name != '空架' else '：什么都还没有'}")
            picked = input("从哪一个开始？写号数，回车是空架：").strip()
            args.state = names[int(picked) - 1] if picked.isdigit() and 0 < int(picked) <= len(names) else None
        args.state = args.state or first()
    if args.play is None:
        args.play = "正常" if args.state == "空架" else json.loads((MASTERS / args.state / "清单.json").read_text(encoding="utf-8"))["剧本"]
    if (run := current()) and alive(run):
        finish(args)
    start(args)


def freeze(args: argparse.Namespace) -> None:
    """把退出以后的这一份存成只读母本。只存书、设置和凭据替身，不存浏览器缓存。"""
    run, master = opened(), MASTERS / args.name
    if alive(run):
        raise Stop("先退出清场，再存")
    if master.exists():
        raise Stop(f"已经有“{args.name}”这个初态，没有盖掉它")
    found = [p for top in SAVED for p in ([run / top] if (run / top).is_file() else sorted((run / top).rglob("*")))]
    files = [p for p in found if p.is_file() and "WebView2" not in p.relative_to(run).parts and p.name != "外壳.log"]
    master.mkdir(parents=True)
    with zipfile.ZipFile(master / "内容.zip", "w", zipfile.ZIP_DEFLATED) as packed:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(run).as_posix(), date_time=(2026, 12, 25, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            packed.writestr(info, path.read_bytes())
    was = read(run)
    told = {"名": args.name, "说明": args.words, "剧本": args.play, "产品提交": was["产品提交"], "产品构建记录sha256": was["产品构建记录sha256"], "模拟提交": was["模拟提交"],
            "存下时两端": [{k: one[k] for k in ("书", "服务收了几件", "账上发了几件", "账上实记合计", "占着没放的", "problems")} for one in ledger(run)],
            "整包sha256": digest(master / "内容.zip"), "文件": {p.relative_to(run).as_posix(): digest(p) for p in files}}
    (master / "清单.json").write_text(json.dumps(told, ensure_ascii=False, indent=1), encoding="utf-8")
    for path in master.iterdir():
        path.chmod(stat.S_IREAD)
    print(f"存下初态“{args.name}”：{len(files)} 件，整包 {told['整包sha256']}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description="接着模拟服务开产品")
    parser.add_argument("--产品", dest="product")
    does = parser.add_subparsers(dest="do", required=True)
    for name, act in (("开", start), ("复位", reset)):
        one = does.add_parser(name)
        one.add_argument("--剧本", dest="play", default="正常" if act is start else None)
        one.add_argument("--初态", dest="state", default=None)
        one.add_argument("--备钥匙", dest="key", action="store_true", help="造初态用：假钥匙先存进凭据替身")
        one.add_argument("--browser", action="store_true", help="只用独立数据目录的 Edge")
        one.add_argument("--独立", dest="apart", action="store_true", help="开产品的独立环境，放在用户目录里另一个夹")
        one.add_argument("--走查", dest="watched", action="store_true", help="自动走查用：给页面开一个只在本机的调试口")
        one.set_defaults(act=act)
    one = does.add_parser("剧本")
    one.add_argument("name", nargs="?")
    one.set_defaults(act=change_play)
    one = does.add_parser("磁盘")
    one.add_argument("which", nargs="?", choices=("满", "恢复"))
    one.set_defaults(act=disk)
    one = does.add_parser("放行")
    one.add_argument("number", nargs="?", type=int)
    one.set_defaults(act=release)
    for name, act in (("对账", reconcile), ("看", look), ("退出", finish)):
        does.add_parser(name).set_defaults(act=act)
    one = does.add_parser("再开")
    one.add_argument("--独立", dest="apart", action="store_true")
    one.set_defaults(act=reopen)
    one = does.add_parser("存初态")
    one.add_argument("name")
    one.add_argument("--说明", dest="words", required=True)
    one.add_argument("--剧本", dest="play", default="正常")
    one.set_defaults(act=freeze)
    args = parser.parse_args(argv)
    try:
        args.act(args)
    except Stop as exc:
        print(f"没有办成：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
