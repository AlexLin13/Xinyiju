"""命令层：开办、委托、停止、继续、进度、网页，和分阶段办书时的开工单、报价、改名、两次确认。

“开办”是样书的快捷演示，一路办到网页。“委托”建的书分阶段办：识书、试读以后等读者看过开工单，读完页、定了名以后
等读者看过正式报价，都照码确认了才往下办；以后敲“继续”也只办到该等读者的地方，快捷的那条路进不去。

只把读页（read_book）、翻译（translate_book）、出网页（make_web）三个现成的主入口接起来。
该办哪一步每次从库里的事实算，不另存进度。

- 同一本书同一时刻只让一个窗口办：开办、继续、网页全程拿着书锁，发布、认回、隔离作废都在锁里。
  被强行关掉的，系统自己放锁。停止只写“停止”一事；进度只读。这两个始终能从另一个窗口敲。
- 没拿到书锁的不用 BookStore.open_book：它会整理原件区，可能删掉别的窗口刚存、还没登记完的页图。
- 底本交出以后不再调 read_book：它的运行器见单就领，会绕过翻译派发前的同版核对。
- 书停着就不再调任何会写的主入口。

退出码：0 办到了；2 敲错了或前置检查不过，书没有动；3 停在半路，或停止以后还不能拷；
4 另一个窗口正在办；5 有没办成的，等确认；6 核对不过或程序出错，已停下；7 该你看单子了，确认以后才往下办。
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from contextlib import closing, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, NoReturn

from . import d_draft as d
from . import commission as cm
from . import api_connector, api_pace, batches, connections, credentials, d_phase, e_publish, e_state, e_store, edition, front_desk, intake, money_guard, n_flow, n_state, place, pricing, quote, r_review, r_state, scenes, sources, tokens, tryout
from . import plan as plans
from .config import DEFAULT_CONFIG, FoundationConfig
from .connector import ConnectorRegistry, ModelConnector
from .d_deliver import read_snapshot
from .d_flow import ORIGINAL_ID, read_book
from . import unanswered
from .dispatch import BookDispatcher, FaultInjectionConfig, reissue_asked
from .e_flow import translate_book
from .e_batch import plan_batches
from .page_images import PdfRenderError, build_page_images, open_pdf_info
from .storage import (
    TERMINAL_ORDER_STATUSES,
    BookBusyError,
    BookStore,
    ProcessSessionLock,
    UnsupportedSchemaError,
)

OK, REFUSED, HALTED, BUSY, UNCONFIRMED, BROKEN, YOUR_TURN = 0, 2, 3, 4, 5, 6, 7

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_DIR = REPO_ROOT / "tests" / "fixtures" / "work_order_f"
ANSWERS_DIR = REPO_ROOT / "tests" / "fixtures" / "work_order_huben"
CONNECTOR_NAME, MODEL_NAME = "fake_main", "fake-m1"
FRONT_CONNECTOR = "fake_front"  # 分阶段办的样书用的模拟连接
NO_SECOND = "不用"  # --更强型号 这样写就是不换
NO_PER = "不另选"  # --工序型号 这样写就是各道都用默认的
CACHE_WORDS = {"on": "用", "off": "不用"}  # --缓存，见 cache_policy
ALL_BATCH, NO_BATCH = "全部", "都即时"  # --批处理，见 batches
BUDGET_MICROS = 10_000_000
WRITER_LOCK = "book_writer"
FOR_DESK = "XINYIJU_FOR_DESK"  # 工作台起的命令带着它：末尾另写一行停在哪一种，读者自己敲的不写
STRICT = "XINYIJU_STRICT"  # 读者设成 1 就是严格模式：继续不带 --清单 的，付费的书一件也不发
WHY_LINE = "#停在："
LOCK_TRIES, LOCK_PAUSE = 8, 0.05

USAGE = {
    "开办": "开办 <PDF> <书文件夹> --书名 <名> [--收件记录 <文件>] [--假模型慢回 <秒>]",
    "委托": "委托 <PDF，或者样书名 薄线五页、海港小书> <书文件夹> [--书名 <名>] [--试读 <几页>] [--范围 <如 1-3,5>] [--上限 <单位>] [--更强型号 <名>] "
            "[--收件记录 <文件>] [--假模型慢回 <秒>]；办自己的书（PDF、图片、TXT、DOCX、EPUB）：再加 --型号 <连接号/型号名> --上限 <最多几个 Token，可写 800K、2.5M> "
            "[--工序型号 <工序>=<连接号/型号名> …] [--批处理 <接续、照录这些工序名 …，或者 全部、都即时>] [--接着的图 <文件> …] [--编码 utf-8|gb18030] [--试读页 <如 1-2>] [--试译] [--金额 <累计最多花多少>] [--同时 <几件>]",
    "开工单": "开工单 <书文件夹> [--办到 定名|成书] [--范围 <页>] [--上限 <单位>] [--金额 <累计最多花多少，或者 不用>] [--型号 <名>] [--更强型号 <名，或者 不用>] [--工序型号 <工序>=<型号> …，或者 不另选] "
            "[--批处理 <工序名 …，或者 全部、都即时>] [--书名 <名>] [--不要注] [--不要导读] [--交书前问我] [--出版事务照译]",
    "确认开工": "确认开工 <书文件夹> --码 <码> [和看单子时一样的那几样] [--收件记录 <文件>] [--假模型慢回 <秒>]",
    "改名": "改名 <书文件夹> [--书名 <名>] [--作者 <名>] [--名 <原名>=<译法> …，同名的写 <原名>（<范围>）=<译法>] [--题名 <段号>=<译法> …]",
    "报价": "报价 <书文件夹> [--上限 <单位>] [--金额 <累计最多花多少，或者 不用>] [--译 <段号> …] [--不译 <段号> …] [--缺页 照做|重读] [--不要注] [--不要导读] [--交书前问我] "
          "[--型号 <名>] [--更强型号 <名，或者 不用>] [--工序型号 …] [--批处理 …]",
    "确认报价": "确认报价 <书文件夹> --码 <码> [和看单子时一样的 --上限 --译 --不译 --缺页 --不要注 --不要导读 --交书前问我 --型号 --更强型号 --工序型号 --批处理 --金额] "
             "[--收件记录 <文件>] [--假模型慢回 <秒>]",
    "换服务": "换服务 <书文件夹> [--型号 <连接号/型号名>] [--更强型号 <名，或者 不用>] [--工序型号 <工序>=<型号> …，或者 不另选] [--批处理 <工序名 …，或者 全部、都即时>] [--上限 <加到多少>] [--金额 <累计最多花多少，或者 不用>]；停着的书才能换",
    "确认换服务": "确认换服务 <书文件夹> --码 <码> [和看单子时一样的几样] [--同时 <几件>]；换好就接着办",
    "继续": "继续 <书文件夹> [--收件记录 <文件>] [--假模型慢回 <秒>] [--确认缺项 <码>] [--上限 <加到多少>] [--不补发 [<发送号> …]] [--看 | --清单 <码>] [--同时 <几件>]；--看 只列这次会发哪几件，不办，交回带码的下一句命令；"
            "不带 --清单 就是没看清单也接着发：照此刻的样子，该发的都发，不再问；环境变量 XINYIJU_STRICT 设成 1 是严格模式，付费的书没带 --清单 就不办，一件也不发；没有回音的那几件，继续不等于准许补发，逐件定用“没回音”",
    "停止": "停止 <书文件夹>",
    "进度": "进度 <书文件夹> [--收件记录 <文件>]",
    "工作台": "工作台 [--书架 <文件夹>] [--不弹浏览器 | --桌面]；--桌面 是桌面窗口自己用的",
    "网页": "网页 <书文件夹> [--只要正文] [--确认缺项 <码>] [--整页 <段号> …] [--裁图 <段号> …] [--作废半份 <版号>]；和现在这份书一样、文件也好好的，交回原来那一版；"
          "--只要正文 是注和导读还没办齐时先在程序里读，整页原图等带走时再抄",
}

# 轮号（去掉第几趟的百位）→ 对读者的叫法；1 至 10 是读页，翻译以后的都照 e_state.ROUNDS
STEP_NAMES = {
    1: "看接缝", d_phase.R_LOOK: "先看原页", 2: "照录", 3: "照录后复看", 4: "照录后复看（更强型号）", 5: "对校", 6: "对校后复看",
    7: "对校后复看（更强型号）", 8: "补查", 9: "补查后复看", 10: "补查后复看（更强型号）",
    d_phase.R_SURVEY: "通书", 22: "通书后复看", 23: "通书后复看（更强型号）", d_phase.R_SCOUT: "识书", d_phase.R_TRY: "试译", d_phase.R_NAMING: "定名",
    e_state.ROUNDS[e_state.TRANSLATE]: "翻译", e_state.ROUNDS[e_state.COPYEDIT]: "译文校对",
    e_state.ROUNDS[e_state.REVIEW]: "译文复看", e_state.ROUNDS[e_state.RETRANSLATE]: "整段重译",
    e_state.ROUNDS[e_state.RECHECK]: "重译后补查", e_state.ROUNDS[e_state.REVIEW_AGAIN]: "重译后复看",
    **{e_state.ROUNDS[k]: k for k in (e_state.MERGE, e_state.RENAME, e_state.READ, e_state.READ_REVIEW)},
    e_state.ROUNDS[e_state.READ_RETRANSLATE]: "通读后重译", e_state.ROUNDS[e_state.READ_RECHECK]: "通读后补查",
    e_state.ROUNDS[e_state.READ_REVIEW_AGAIN]: "通读后再复看",
    n_state.ROUNDS[n_state.PLAN]: "注释统筹", n_state.ROUNDS[n_state.WRITE]: "写注",
    n_state.SHOWN[n_state.INTRO]: "写导读", n_state.ROUNDS[n_state.AUDIT]: "注释导读复审",
    **{number: name for name, number in r_state.ROUNDS.items()},
}

_AFTER_READING = frozenset({*e_state.ROUNDS.values(), *n_state.SHOWN.values(), *r_state.ROUNDS.values()})  # 不分趟的轮号

STOP_WORDS = {
    "user_stop": "你停止了发送", "stop_here": "你选择停在这里，已有的都保留", "user_pause": "你暂停过", "budget_exhausted": "额度不够再发下一件",
    "not_accepted_timeout": "服务商一直没有受理，等待到了上限", "consecutive_failures": "连着几件没办成",
    "money_exhausted": "金额保护的剩余金额不够再发下一件",
    "uncertain_answered": "未收到有效响应的几件都已决定；查看继续清单以后再继续",
}
_UNAVAILABLE = "connector_unavailable:"
# 在已有的书上会解开停办、会发请求的命令。从起步到拿着书锁隔着一小会儿，这一段靠 Start 让停止看得见它们
SENDING_ACTIONS = frozenset({"继续", "确认换服务", "确认补办", "首次委托", "确认开工", "确认报价", "试译", "查错", "牵连"})
START_LOCK = "start_"  # 待启动锁的名字开头
START_STOPS = "XINYIJU_START_STOPS"  # 工作台起命令时，把点下去那一刻书停过几次交给它
_STOP_AFTER = "user_stop_after:"  # 暂停着又敲停止，后面接原来的原因，两样都留着


@dataclass
class Seams:
    """只给测试用的注入口；scripts/book.py 不传，也没有对应的命令行参数。"""

    fault_hook: Callable[[str], None] | None = None  # 派工和运行器的故障点也走这一个
    foundation_config: FoundationConfig | None = None
    catalog: Any = None  # 不给就从默认位置读

    api_connector: Callable[[], ModelConnector] | None = None  # 新书那一条连接的替身
    # 参数和 CatalogFakeConnector 一样：(name, *, catalog, ledger_db_path, slow_seconds)
    connector_factory: Callable[..., ModelConnector] | None = None
    sleep: Callable[[float], None] | None = None


class Halt(Exception):
    """说完这句话就结束，带着退出码。why 是工作台要分清的两种：list 是继续清单对不上，gaps 是有缺项要确认。"""

    def __init__(self, code: int, words: str, why: str = "") -> None:
        self.code, self.why = code, why
        super().__init__(words)


def why_halted(exc: Halt) -> str:
    """停下的是哪一种。出网页要确认缺项的有好几处，都从同一种错来，照来处认。"""
    return exc.why or ("gaps" if isinstance(exc.__cause__, e_publish.NeedsConfirmation) else "")


class _HookInjector(FaultInjectionConfig):
    """把派工和运行器的故障点也交给同一个钩子。"""

    def __init__(self, hook: Callable[[str], None]) -> None:
        super().__init__()
        object.__setattr__(self, "_hook", hook)

    def maybe_trigger(self, current_point: str) -> None:
        self._hook(current_point)  # type: ignore[attr-defined]


# --- 说话 ---


_BARE = re.compile(r"[\w.\-/:=+]+")  # 反斜杠不在里面：Windows 的路径一律加引号
_POWERSHELL_QUOTES = "\u201c\u201d\u201e"  # PowerShell 把中文弯引号也当引号


def _quoted(value: Any, *, always: bool = False) -> str:
    """命令里的一个值，写成贴进 PowerShell 就能用的样子。没有特别字符的原样写；一般的加英文引号，CMD 里也认；
    里面有引号、$、反引号、换行的，照 PowerShell 的规矩转义。"""
    text = str(value)
    if _BARE.fullmatch(text) and not always and not (text[0] == "-" and set(text) & set(".:")):
        return text
    text = re.sub(r'(\\*)"', r'\1\1\\"', text)              # 传给程序时，里面的引号前要有反斜杠
    text = re.sub(r"(\\+)$", r"\1\1", text)
    text = re.sub(f'[`$"{_POWERSHELL_QUOTES}]', lambda m: "`" + m.group(0), text)
    return '"' + text.replace("\r\n", "\n").replace("\n", "`n") + '"'


def _python() -> str:
    """提示里写哪个 Python：正用着程序包自带的那一个，就写它在哪里，电脑上多半没有别的。"""
    own = REPO_ROOT.parent / "运行环境" / "python.exe"
    if not own.is_file() or os.path.normcase(sys.executable) != os.path.normcase(own):
        return "python"
    return "..\\运行环境\\python.exe" if Path.cwd() == REPO_ROOT else f"& {_quoted(own, always=True)}"


def _command(action: str, folder: Path, *extra: Any) -> str:
    """能照抄的整条命令；extra 是一个个原样的参数，要不要加引号只在这里定。

    空着的值和横线开头的值，要紧挨着写成 --字=…：分开写，前者 PowerShell 会丢掉，后者会被当成别的参数。
    """
    script = REPO_ROOT / "scripts" / "book.py"
    shown = "scripts/book.py" if Path.cwd() == REPO_ROOT else _quoted(script, always=True)
    parts: list[str] = []
    for value in map(str, extra):
        if (not value or value[0] == "-" and not re.fullmatch(r"--\w+", value)) and parts and re.fullmatch(r"--\w+", parts[-1]):
            parts[-1] = f"{parts[-1]}={value}"
        else:
            parts.append(value)
    return " ".join([_python(), shown, action, _quoted(folder, always=True), *map(_quoted, parts)])


def _other_window(folder: Path) -> str:
    return f"想看进度或停下来，另开一个窗口敲：\n{_command('进度', folder)}\n{_command('停止', folder)}"


def _pages_in_words(text: str) -> str:
    """固定页号 p5 换成人看的 5。"""
    return re.sub(r"(?<![A-Za-z0-9_])p(\d+)(?![A-Za-z0-9_])", r"\1", text)


def _plain(exc: BaseException) -> str:
    """一样错说成一句中文；原话里没有中文的只报是哪一类，不甩英文。"""
    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL or isinstance(exc, OSError) and (
            exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112):
        return "书所在的磁盘已满，不能写入。腾出空间以后可以继续，费用记录不受影响。"
    if isinstance(exc, OSError):
        where = f"：{exc.filename}" if exc.filename else ""
        return f"有文件不能打开、不能写入，或者被其他程序占用{where}。"
    if isinstance(exc, sqlite3.Error):
        return "书库或收件记录读写出错，可能被其他程序占用，或者文件损坏。"
    text = _pages_in_words(" ".join(str(exc).split()))
    if not re.search(r"[\u4e00-\u9fff]", text):
        return f"程序出错（{type(exc).__name__}）。"
    text = text if len(text) <= 400 else text[:400] + "……（后面还有，略）"
    return text if text.endswith(("。", "！", "？", "）")) else text + "。"


def _stop_words(reason: str | None) -> str:
    reason = reason or ""
    if reason.startswith(_UNAVAILABLE):
        return reason[len(_UNAVAILABLE):]
    if reason.startswith(money_guard.BLOCKED):
        return reason[len(money_guard.BLOCKED):]
    if reason.startswith(cm.BLOCKED):
        return reason[len(cm.BLOCKED):]
    if reason.startswith(batches.BLOCKED):
        return reason[len(batches.BLOCKED):]
    if reason.startswith(_STOP_AFTER):
        return f"你停止了发送；此前已经暂停，因为{_stop_words(reason[len(_STOP_AFTER):])}"
    return STOP_WORDS.get(reason, reason or "没有记下原因")


_units = pricing.FAKE.words  # 只给模拟计价的书；真连接的书一律从 pricing.money(store) 取


# --- 参数 ---


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise Halt(REFUSED, f"命令写得不对。写法是：\n{usage().get(self.prog) or _all_usage()}")


def more() -> tuple[Any, ...]:
    """连接、改书、书库、阅读几块业务自己的命令和工作台动作，各写在自己的模块里；它们也要用本模块，所以用到时才取。"""
    from . import app_batch, app_connect, app_deal, app_annex, app_ledger, app_library, app_revise, capacity, desk_draft, intake_fault, reader, takeaway, trial_pages

    return app_connect, app_deal, app_ledger, app_batch, app_annex, app_revise, app_library, takeaway, capacity, reader, desk_draft, intake_fault, trial_pages


def usage() -> dict[str, str]:
    return {**USAGE, **{k: v for m in more() for k, v in m.USAGE.items()}}


def _all_usage() -> str:
    return "\n".join(f"  {_python()} scripts/book.py {line}" for line in usage().values())


def _folder(text: str) -> Path:
    # 命令行里 "...\" 结尾的反斜杠会把引号吃进来
    text = text.rstrip('"').strip()
    if not text:
        raise argparse.ArgumentTypeError("空路径")
    return Path(os.path.abspath(text))


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("秒数不对")
    return value


def _amount(text: str) -> str:
    """上限。是 Token、元还是模拟单位，要等知道是哪本书才折得出。千分位和“万”和网页收的一样，在这里就折成平常的数。"""
    wrote = re.fullmatch(r"\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(\.[0-9]+)?\s*([KkMm万]?)\s*(?:[Tt][Oo][Kk][Ee][Nn])?\s*", text.replace("，", ","))
    whole = wrote[1].replace(",", "") if wrote else ""
    if not wrote or len(whole) > 13 or not Decimal(whole + (wrote[2] or "")):
        raise argparse.ArgumentTypeError("要是正数")
    return f"{(Decimal(whole + (wrote[2] or '')) * 10_000).normalize():f}" if wrote[3] == "万" else whole + (wrote[2] or "") + wrote[3]


def _whole(text: str) -> int:
    if not re.fullmatch("[1-9][0-9]{0,8}", text):
        raise argparse.ArgumentTypeError("要是正整数")
    return int(text)


def _at_once(text: str) -> int:
    if (count := _whole(text)) > cm.MOST_AT_ONCE:
        raise argparse.ArgumentTypeError("太多")
    return count


def _page_list(text: str) -> list[int]:
    """1-3,5 这样写的页，交回页码；从小到大，不重。"""
    found: set[int] = set()
    for part in re.split("[,，、]", text):
        m = re.fullmatch(r"\s*([1-9]\d{0,4})\s*(?:[-–—~至]\s*([1-9]\d{0,4}))?\s*", part)
        if m is None or int(m.group(2) or m.group(1)) < int(m.group(1)):
            raise argparse.ArgumentTypeError("页的写法不对")
        found.update(range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1))
    return sorted(found)


def _pair(text: str) -> tuple[str, str]:
    left, mark, right = text.partition("=")
    if not mark or not left.strip() or not right.strip():
        raise argparse.ArgumentTypeError("要写成 原文=译法")
    return left.strip(), right.strip()


def _parse(argv: list[str]) -> argparse.Namespace:
    if argv and argv[0] in ("-h", "--help", "帮助"):
        raise Halt(OK, f"{len(usage())} 个动作：\n{_all_usage()}")
    if not argv or argv[0] not in usage():
        raise Halt(REFUSED, f"没有写明动作。写法是：\n{_all_usage()}")
    action = argv[0]
    parser = _Parser(prog=action, add_help=False, allow_abbrev=False)
    if action not in USAGE:
        next(m for m in more() if action in m.USAGE).add_arguments(action, parser)
        args = parser.parse_args(argv[1:])
        args.action = action
        return args
    if action in ("开办", "委托"):
        parser.add_argument("pdf", type=_folder)
    if action == "工作台":
        parser.add_argument("--书架", dest="shelf", type=_folder)
        parser.add_argument("--不弹浏览器", dest="quiet", action="store_true")
        parser.add_argument("--桌面", dest="desktop", action="store_true")
    else:
        parser.add_argument("folder", type=_folder)
    if action in ("开办", "委托", "改名", "开工单", "确认开工"):
        parser.add_argument("--书名", dest="title", required=action == "开办")
    if action in ("开办", "委托", "继续", "进度", "确认开工", "确认报价", "确认换服务"):
        parser.add_argument("--收件记录", dest="ledger", type=_folder)
    if action == "委托":
        parser.add_argument("--试读", dest="trial", type=_whole, default=front_desk.DEFAULT_TRIAL_PAGES)
        parser.add_argument("--试读页", dest="wanted", type=_page_list, default=[])
        parser.add_argument("--试译", dest="try_translate", action="store_true")  # 默认不办；勾了也只发一次
    if action in ("委托", "开工单", "确认开工"):
        parser.add_argument("--范围", dest="pages", type=_page_list)
    if action in ("委托", "开工单", "确认开工", "报价", "确认报价", "换服务", "确认换服务", "继续"):
        parser.add_argument("--上限", dest="cap", type=_amount)
    if action in ("委托", "开工单", "确认开工", "报价", "确认报价", "换服务", "确认换服务"):
        parser.add_argument("--金额", dest="money", type=money_guard.typed)  # 金额保护；不写就是照旧
        parser.add_argument("--工序型号", dest="per", nargs="+")
        parser.add_argument("--缓存", dest="cache", choices=tuple(CACHE_WORDS.values()))
        parser.add_argument("--批处理", dest="batch", nargs="+")  # 几道工序走批处理；不写就是照书里现在的
        parser.add_argument("--型号", dest="model")
        parser.add_argument("--更强型号", dest="second")  # 只在读页复看仍拿不准时换它再看一次
    if action == "委托":
        parser.add_argument("--接着的图", dest="more", type=_folder, nargs="+", default=[])
        parser.add_argument("--编码", dest="encoding", choices=intake.ENCODINGS, default="")  # TXT 两种读法里读者选定的那一种
    if action in ("确认开工", "确认报价", "确认换服务"):
        parser.add_argument("--码", dest="token", required=True)
    if action in ("报价", "确认报价"):
        parser.add_argument("--译", dest="do", nargs="+", default=[])
        parser.add_argument("--不译", dest="skip", nargs="+", default=[])
        parser.add_argument("--缺页", dest="gaps", choices=(quote.KEEP_GAPS, quote.READ_AGAIN))
    if action in ("开工单", "确认开工"):
        parser.add_argument("--办到", dest="stop", choices=(cm.TO_NAMES, cm.TO_BOOK), default=cm.TO_NAMES)
        parser.add_argument("--出版事务照译", dest="front_matter", action="store_true")
    if action in ("开工单", "确认开工", "报价", "确认报价"):
        parser.add_argument("--不要注", dest="notes", action="store_false")
        parser.add_argument("--不要导读", dest="guide", action="store_false")
        parser.add_argument("--交书前问我", dest="keep_missing", action="store_false")  # 不写就是有缺口的地方照实标出，不问
        parser.add_argument("--缺口照做", dest="keep_missing", action="store_true")  # 就是默认的；从前抄下的命令照样认
        parser.set_defaults(keep_missing=True)
    if action == "改名":
        parser.add_argument("--作者", dest="author")
        parser.add_argument("--名", dest="names", type=_pair, nargs="+", default=[])
        parser.add_argument("--题名", dest="titles", type=_pair, nargs="+", default=[])
    if action in ("开办", "委托", "继续", "确认开工", "确认报价", "确认换服务"):
        parser.add_argument("--假模型慢回", dest="slow", type=_seconds, default=0.0)
    if action in ("委托", "继续", "确认开工", "确认报价", "确认换服务"):
        parser.add_argument("--同时", dest="at_once", type=_at_once)
    if action in ("继续", "网页"):
        parser.add_argument("--确认缺项", dest="confirm")
    if action == "继续":  # 点名哪一件不补发；只写 --不补发 的，正好只有一件时才算
        parser.add_argument("--不补发", dest="no_reissue", nargs="*")
        parser.add_argument("--看", dest="look", action="store_true")  # 只看这次会发哪几件，不办
        parser.add_argument("--清单", dest="listed")  # 看过的那张“这次会发哪几件”的码；变了就不往下办
    if action == "网页":
        parser.add_argument("--整页", dest="full", nargs="+", default=[])
        parser.add_argument("--裁图", dest="crop", nargs="+", default=[])
        parser.add_argument("--作废半份", dest="discard")
        parser.add_argument("--只要正文", dest="text_only", action="store_true")
    args = parser.parse_args(argv[1:])
    args.action = action
    return args


# --- 开书、书锁 ---


def _need_book(folder: Path, *, writing: bool = True) -> None:
    if not (folder / BookStore.DB_FILENAME).is_file():
        raise Halt(REFUSED, f"这里没有书：{folder}")
    if not writing:
        return
    # 写入前连锁文件也不能落进旧书目录。
    try:
        BookStore._verify_existing_db_schema(folder / BookStore.DB_FILENAME)
    except UnsupportedSchemaError as exc:
        raise Halt(REFUSED, f"这个文件夹里的书库打不开：{exc}。原件未动，请用原书另建。") from exc


def _open(folder: Path, *, holding_lock: bool) -> BookStore:
    """拿着书锁的才整理原件区。别的窗口正在写时，核版本号那一下可能读到半截，隔一会儿再试。"""
    for left in range(4, -1, -1):
        store = BookStore(folder)
        try:
            if holding_lock:
                return BookStore.open_book(folder)
            store.open()
            return store
        except (UnsupportedSchemaError, OSError, sqlite3.Error) as exc:
            store.close(do_checkpoint=False)
            if left and not isinstance(exc, UnsupportedSchemaError):
                time.sleep(LOCK_PAUSE)
            elif isinstance(exc, UnsupportedSchemaError):
                raise Halt(REFUSED, f"这个文件夹里的书库打不开：{exc}。原件未动，请用原书另建。{folder}") from exc
            else:
                raise
    raise AssertionError("走不到这里")


def _try_lock(store_dir: Path, tries: int = LOCK_TRIES) -> ProcessSessionLock | None:
    """抢书锁；看进度的窗口探一下锁也会占一瞬间，所以多试几次。抢不到交回空。"""
    lock = ProcessSessionLock(store_dir / BookStore.LOCKS_DIRNAME, WRITER_LOCK)
    for turn in range(tries):
        try:
            lock.acquire()
            return lock
        except OSError:
            if turn + 1 < tries:
                time.sleep(LOCK_PAUSE)
    return None


class Start:
    """一条会发件的命令从起步到拿着书锁的这一段。

    拿着一把待启动锁，里面记着起步时书停过几次；停止看见它，就补记一笔停止。拿到书锁以后先核这个数：变过就是中间有人叫停，
    什么都不动就退出。进程没了，锁由系统放开。工作台起的命令，工作台在起进程以前先拿一把，命令自己起来再拿一把，记的是同一个数。
    """

    def __init__(self, folder: Path, stops: int | None = None, *, listed: bool = False) -> None:
        self.folder, self.listed, self._lock = folder, listed, None
        _need_book(folder)
        first = _stopped_times(folder) if stops is None else stops
        for left in range(LOCK_TRIES - 1, -1, -1):
            lock = ProcessSessionLock(folder / BookStore.LOCKS_DIRNAME, f"{START_LOCK}{os.getpid()}_{uuid.uuid4().hex[:10]}")
            try:
                lock.acquire()
                break
            except OSError:  # 别的窗口正好在探这把锁
                if not left:
                    raise
                time.sleep(LOCK_PAUSE)
        self._lock = lock
        try:  # 拿到锁再读一遍，取小的：两次之间有人叫停，也算起步以后
            self.stops = first if stops is not None else min(first, _stopped_times(folder))
            lock.note(self.stops)
        except BaseException:
            self.close()
            raise

    def arrive(self, store: BookStore, folder: Path) -> None:
        """拿到书锁了：停止从此看书锁，这一把放开；起步以后有没有人叫过停，在动任何东西以前核。"""
        if self._lock is None or folder != self.folder:
            return
        self.close()
        if plans.stopped_times(store) == self.stops:
            return
        if self.listed:
            raise Halt(UNCONFIRMED, "看过清单以后又停止过发送，那张清单作废，请重新查看。什么都没有动，也没有发送。", "list")
        raise Halt(HALTED, f"这条命令刚开始，发送就被停止，没有继续。什么都没有动，也没有发送。要办请敲：\n{_command('继续', folder)}")

    def close(self) -> None:
        lock, self._lock = self._lock, None
        if lock is not None:
            lock.release()

    __del__ = close  # 没人接手的，随手放开


_START: ContextVar[Start | None] = ContextVar("start", default=None)  # 正在办的这条命令起步时拿的那一把


def _stopped_times(folder: Path) -> int:
    with reading(folder) as store:
        return plans.stopped_times(store)


def _sends(args: argparse.Namespace) -> bool:
    """这条命令会不会发：继续只看清单的、别的没带码只看单子的，都不发。"""
    return args.action in SENDING_ACTIONS and (not args.look if args.action == "继续" else getattr(args, "token", None) is not None)


def starting(folder: Path, stops: int) -> bool:
    """有没有起了步、还没拿到书锁，又没被叫停过的命令。stops 是书现在停过几次。没人拿着的空壳顺手清掉；数还没记上的当它在。"""
    found = False
    for path in (folder / BookStore.LOCKS_DIRNAME).glob(f"session_{START_LOCK}*.lock"):
        if ProcessSessionLock.is_held(path):
            before = ProcessSessionLock.noted(path)
            found = found or before is None or before >= stops
        else:
            with suppress(OSError):
                path.unlink(missing_ok=True)
    return found


def halted(run_state: str, store: BookStore, jobs: list[Any]) -> bool:
    """能不能说这本书已经停妥。账本上停着还不够：工作台起了会发件的命令，起步以后又还没人叫过停，它随时会把书解开。"""
    if run_state == "running":
        return False
    stops = plans.stopped_times(store)
    return not any(isinstance(before := getattr(j, "stops_before", None), int) and stops <= before and j.running and j.action in SENDING_ACTIONS for j in jobs)


@contextmanager
def _writing(folder: Path, *, taking_over: bool = False) -> Iterator[BookStore]:
    """独占这本书：先拿锁，后打开。同一本书另有一份看得见的，这里只能看，除非读者正是来说“就在这里办”。"""
    _need_book(folder)
    lock = _try_lock(folder)
    if lock is None:
        raise Halt(BUSY, "另一个窗口正在办这本书，这里先退出，什么都没有动。"
                         f"看办到哪里请敲：\n{_command('进度', folder)}")
    try:
        store = _open(folder, holding_lock=True)
        try:
            if not taking_over and (why := place.not_here(store)):
                raise Halt(REFUSED, f"{why}。就在这里接着办请敲：\n{_command('认这里', folder)}")
            if (start := _START.get()) is not None:
                start.arrive(store, folder)
            yield store
        finally:
            store.close()
    finally:
        lock.release()


@contextmanager
def _for_making(folder: Path) -> Iterator[BookStore]:
    """做网页用。没有别的窗口在办，和 _writing 一样独占。附项正在另一头办、正文早已定稿的，不必等它：
    做网页另有制作权（e_store.making），不碰派工和账；底本和译文都认版本号，另一头添什么也动不到它。"""
    _need_book(folder)
    lock = _try_lock(folder)
    try:
        store = _open(folder, holding_lock=lock is not None)
        try:
            if lock is None and edition.pinned(store) is None:
                raise Halt(BUSY, "另一个窗口正在办这本书，正文还没有定稿，这里先退出，什么都没有动。"
                                 f"看办到哪里请敲：\n{_command('进度', folder)}")
            yield store
        finally:
            store.close(do_checkpoint=lock is not None)
    finally:
        if lock is not None:
            lock.release()


@contextmanager
def reading(folder: Path) -> Iterator[BookStore]:
    """只看不动：库开成只许读，一趟读完，前后是同一刻的样子。"""
    _need_book(folder, writing=False)
    store = _open(folder, holding_lock=False)
    try:
        store.conn.execute("PRAGMA query_only = ON;")
        store.conn.execute("BEGIN;")
        try:
            yield store
        finally:
            store.conn.execute("ROLLBACK;")
    finally:
        store.close(do_checkpoint=False)


# --- 建书 ---


def _rmtree(path: Path) -> None:
    def force(func: Any, name: str, _: Any) -> None:
        os.chmod(name, stat.S_IWRITE | stat.S_IREAD)  # 原件是只读的
        func(name)

    shutil.rmtree(path, onerror=force)


def _staging_prefix(target: Path) -> str:
    return f".{target.name}.开办中-"


@contextmanager
def _opening(path: Path) -> Iterator[None]:
    """建书前书夹还不存在，先按真实位置互斥；书夹和外账分别加锁。"""
    token = hashlib.sha256(os.path.normcase(os.path.realpath(path)).encode("utf-8")).hexdigest()
    if os.name == "nt":
        # 命名对象随最后一个进程关闭而释放，与窗口各自的 TEMP 无关；同进程重入也算冲突。
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateMutexW
        create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        handle = create(None, False, "Global\\Xinyiju-Open-" + token)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                raise Halt(BUSY, "另一个窗口正在使用这本书或这份收件记录。")
            yield
        finally:
            kernel.CloseHandle(handle)
        return
    lock = ProcessSessionLock(Path(tempfile.gettempdir()) / "xinyiju-open", token)
    try:
        lock.acquire()
    except OSError as exc:
        raise Halt(BUSY, "另一个窗口正在使用这本书或这份收件记录。") from exc
    try:
        yield
    finally:
        lock.release()


def _ready_book(folder: Path, title: str, data: bytes, early: dict[str, Any] | None = None) -> tuple[Path, str] | None:
    """仅认原件就位后、改名前强关的完整暂存。绝不按名字清理旧目录。"""
    prefix = _staging_prefix(folder)
    for path in folder.parent.iterdir():
        if not path.name.startswith(prefix) or not re.fullmatch("[0-9a-f]{32}", path.name[len(prefix):]):
            continue
        book_id = "book-" + path.name[len(prefix):]
        db = path / BookStore.DB_FILENAME
        try:
            if path.resolve() != path or not db.is_file() or db.resolve() != db:
                continue
            if {p.name for p in path.iterdir()} != {
                    BookStore.DB_FILENAME, BookStore.ORIGINALS_DIRNAME, BookStore.PROFILE_FILENAME}:
                continue
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as c:
                if c.execute("SELECT book_id,title FROM book_meta").fetchall() != [(book_id, title)]:
                    continue
                if c.execute("SELECT 1 FROM work_orders LIMIT 1").fetchone():
                    continue
                had = c.execute("SELECT v.content_json FROM adopted_versions a JOIN artifact_versions v USING (version_id) "
                                "WHERE a.artifact_kind = 'commission'").fetchone()
                if (None if had is None else json.loads(had[0])) != early:
                    continue  # 一路办的和分阶段办的不混，授权不一样的也不认
                original = c.execute("SELECT original_id,rel_path,sha256 FROM originals").fetchall()
            files = list((path / BookStore.ORIGINALS_DIRNAME).iterdir())
            if len(files) == 1 and files[0].resolve() == files[0] and original == [
                    (ORIGINAL_ID, files[0].relative_to(path).as_posix(), hashlib.sha256(data).hexdigest())
            ] and files[0].read_bytes() == data:
                return path, book_id
        except (sqlite3.Error, OSError):
            continue
    return None


def _check_target(folder: Path) -> None:
    """书文件夹要不存在或是空的，上级要在，也不能开在另一本书里面。"""
    if (folder / BookStore.DB_FILENAME).exists():
        raise Halt(REFUSED, f"这里已经有一本书，没有另建。接着办请敲：\n{_command('继续', folder)}")
    if not folder.name or not folder.parent.is_dir() or (folder.exists() and not folder.is_dir()):
        raise Halt(REFUSED, f"书文件夹的路径不对，上一级文件夹要先有：{folder}。没有建书。")
    if folder.is_dir() and any(folder.iterdir()):
        raise Halt(REFUSED, f"书文件夹要是空的，这里已经有东西：{folder}。没有建书。")
    if any((up / BookStore.DB_FILENAME).exists() for up in folder.parents):
        raise Halt(REFUSED, f"这个位置在另一本书的文件夹里面：{folder}。没有建书。")


def _place(staging: Path, target: Path) -> None:
    """临时夹改名到位。"""
    was_there = target.is_dir()
    if was_there:
        target.rmdir()
    for left in range(9, -1, -1):
        try:
            os.rename(staging, target)
            return
        except OSError:
            if target.exists() or not left:
                if was_there and not target.exists():
                    target.mkdir()
                raise
            time.sleep(LOCK_PAUSE)  # 杀毒软件常在这一瞬间占着新文件


class _App:
    def __init__(self, seams: Seams, out: Any) -> None:
        self.seams, self.out = seams, out
        self.config = seams.foundation_config or DEFAULT_CONFIG
        self.at_work: BookDispatcher | None = None  # 正在办的这一趟，凭它认得出程序是不是退出、关机把书放下了
        self.batch_said: Any = None  # 等取回的时候说过哪一句，没变的不再说
        self.sleep = seams.sleep or time.sleep

    def say(self, words: str) -> None:
        print(words, file=self.out, flush=True)

    def hook(self, point: str) -> None:
        if self.seams.fault_hook is not None:
            self.seams.fault_hook(point)

    # --- 假模型和收件记录 ---

    def catalog(self, staged: bool = False) -> Any:
        if self.seams.catalog is not None:
            return self.seams.catalog
        from .fake_book import CatalogError, load_catalog

        try:
            if staged:
                from .fake_answers import load_answers

                return load_answers(ANSWERS_DIR)
            return load_catalog(CATALOG_DIR)
        except CatalogError as exc:
            raise Halt(REFUSED, f"假模型的回件册不对，没有开始办：{_plain(exc)}") from exc

    def ledger_path(self, given: Path | None, book_id: str, folder: Path) -> Path:
        if given is None:
            from .fake_book import default_ledger_path

            given = Path(default_ledger_path(book_id))
        elif not given.parent.is_dir() or given.is_dir():
            raise Halt(REFUSED, f"收件记录的路径不对，要是一个文件，上一级文件夹要先有：{given}")
        if Path(os.path.realpath(given)).is_relative_to(os.path.realpath(folder)):
            raise Halt(REFUSED, f"收件记录要放在书文件夹外面，搬家以后才接得上：{given}")
        return given

    def outside(self, store: BookStore, args: argparse.Namespace) -> tuple[Any, Path | None]:
        """假模型在书外的两样：回件册和收件记录。真连接的书都没有。"""
        if pricing.money(store).real:
            return None, None
        ledger = self.ledger_path(args.ledger, store.get_book_meta()["book_id"], args.folder)
        return self.catalog(cm.current(store) is not None), ledger

    def connect(self, store: BookStore, catalog: Any, ledger: Path | None, slow: float, *, record: bool = True) -> ModelConnector:
        """连上假模型，并核收件记录是不是这本书的；record 为假时只核，不把书号记进去。真连接的书接它自己的那一条。

        record 为真的是书夹就位以后真要办：头一次办顺手记下这个地方，以前办的书没记过，也当作原处。
        """
        if pricing.money(store).real:
            real = (self.seams.api_connector or _api)()
            real.bind_book(store)
            if record:
                place.remember(store)
            return real
        from .fake_book import LedgerMismatch

        def mismatch(exc: LedgerMismatch) -> Halt:
            return Halt(REFUSED, f"收件记录和这本书对不上，没有开始办：{_plain(exc)}收件记录在：{ledger}")

        sent = store.conn.execute("SELECT 1 FROM send_attempts LIMIT 1").fetchone()
        if sent is not None and not ledger.is_file():
            # 不新建一份顶替：那样“没记就是没收”成了假话，会重发
            raise Halt(REFUSED, f"找不到这本书的收件记录：{ledger}。开办时用 --收件记录 指过别处的，请照样带上。书没有动。")
        factory = self.seams.connector_factory
        if factory is None and store.get_book_meta()["selected_connector_name"] == FRONT_CONNECTOR:
            from .fake_answers import AnsweringConnector as factory
        elif factory is None:
            from .fake_book import CatalogFakeConnector as factory
        try:
            connector = factory(store.get_book_meta()["selected_connector_name"],
                                catalog=catalog, ledger_db_path=ledger, slow_seconds=slow)
        except LedgerMismatch as exc:  # 指的那个文件根本不是收件记录
            raise mismatch(exc) from exc
        except (sqlite3.Error, OSError) as exc:
            raise Halt(REFUSED, f"收件记录打不开：{ledger}。书没有动。") from exc
        bind = getattr(connector, "bind_book", None)
        if bind is not None:
            try:
                bind(store, record=record)
            except LedgerMismatch as exc:
                _close(connector)
                raise mismatch(exc) from exc
            except BaseException:
                _close(connector)
                raise
        if record:  # 收件记录对不上的在前面就退回了，书没有动
            place.remember(store)
        return connector

    # --- 开办 ---

    @contextmanager
    def create(self, pdf: Path, folder: Path, title: str, ledger: Path | None, slow: float = 0.0,
               early: Callable[[bytes], dict[str, Any]] | None = None, real: str = "",
               taken: intake.Prepared | None = None, guard: dict[str, Any] | None = None) -> Iterator[tuple[Any, Path | None]]:
        """前置检查全过了才碰盘；在临时夹里建好书、存好原件、核好收件记录，再一次改名到位。交回回件册和收件记录的位置。

        early 给了的是分阶段办的：照这份 PDF 拟好前期授权，和书一起建好，不会有一本没有授权的半成书。guard 是一起签下的金额保护。

        收件记录这里只核不认书，改名以后开始办时才认；这样断在改名以前，同一条命令还能照样再敲。
        real 是要发真请求的那条连接的名字：任意一份原书都收，没有回件册和收件记录。taken 是已经排成 PDF 的原书和它的来处。
        """
        title = title.strip()
        if not title or any(ord(c) < 32 for c in title):
            raise Halt(REFUSED, "书名不能空着，也不能换行。没有建书。")
        catalog = None
        if early is not None and not real and not pdf.exists():  # 分阶段的样书可以只写名字，PDF 从回件册里来
            catalog = self.catalog(True)
            named = next((b for b in catalog.values() if b.name == pdf.name), None)
            if named is not None:
                pdf, sample = pdf.with_name(f"{named.name}.pdf"), named.pdf
        if catalog is None or named is None:
            if not pdf.is_file():
                raise Halt(REFUSED, f"找不到这份 PDF：{pdf}。没有建书。")
            sample = None
        data = taken.pdf if taken else sample if sample is not None else pdf.read_bytes()  # 只读这一次：核的和存的是同一份
        _check_target(folder)
        catalog = catalog or (None if real else self.catalog(early is not None))
        if not real and hashlib.sha256(data).hexdigest() not in (
                set(catalog) if early is not None else catalog.accepted_pdfs):
            which = "这一份（薄线五页的样书）" if early is None else "样书的回件"
            raise Halt(REFUSED, f"没有写明连接时只能用模拟服务，它只能办{which}；办别的 PDF 请写 --型号 连接号/型号名 和 --上限。没有建书。")
        granted = early(data) if early is not None else None
        with _opening(folder):
            _check_target(folder)
            ready = None if taken else _ready_book(folder, title, data, granted)
            nonce = uuid.uuid4().hex
            staging, book_id = ready or (folder.parent / f"{_staging_prefix(folder)}{nonce}", "book-" + nonce)
            ledger = None if real else self.ledger_path(ledger, book_id, folder)
            with nullcontext() if ledger is None else _opening(ledger):
                self._prepare(staging, folder, ready is None, book_id, title, taken.name if taken else pdf.name, data, catalog, ledger, slow, granted, real, taken, guard)
                yield catalog, ledger

    def _prepare(self, staging: Path, folder: Path, fresh: bool, book_id: str, title: str, pdf_name: str, data: bytes, catalog: Any,
                 ledger: Path | None, slow: float, early: dict[str, Any] | None, real: str, taken: intake.Prepared | None,
                 guard: dict[str, Any] | None = None) -> None:
        owned_dir = owned_file = None
        if ledger is not None and not ledger.exists() and any(os.path.lexists(f"{ledger}{suffix}") for suffix in ("-wal", "-shm", "-journal")):
            raise Halt(REFUSED, "收件记录的主文件不在，旁边还有日志。请保留原件，另选一个空位置。")
        try:
            if fresh:
                staging.mkdir()
                owned_dir = staging.stat()
                store = BookStore.create_book(
                    staging, book_id=book_id, title=title,
                    selected_connector_name=CONNECTOR_NAME if early is None else real or FRONT_CONNECTOR,
                    selected_model=MODEL_NAME if early is None else early["model"], budget_limit_micros=BUDGET_MICROS if early is None else early["cap_micros"])
            else:
                store = _open(staging, holding_lock=False)
            try:
                if fresh:
                    store.add_original(ORIGINAL_ID, pdf_name, data)
                    if taken is not None:
                        sources.keep(store, taken)
                    if early is not None:
                        with d.writing(store) as w:
                            cm.grant(w, early, guard)
                        if early["choices"]["书名"]:  # 和授权一起建好，书夹就位以后断了也不丢
                            quote.set_names(store, title=early["choices"]["书名"])
                if ledger is not None and not ledger.exists():
                    ledger.parent.mkdir(parents=True, exist_ok=True)
                    with ledger.open("xb") as f:
                        owned_file = os.fstat(f.fileno())
                _close(self.connect(store, catalog, ledger, slow, record=False))
                # 预检过的账留给重开，不能因后续失败删掉其他窗口可能已认领的文件。
                owned_file = None
            finally:
                store.close()
            self.hook("book_ready")
            _place(staging, folder)
        except BaseException as exc:
            if owned_dir and staging.exists() and os.path.samestat(owned_dir, staging.lstat()):
                _rmtree(staging)
            if owned_file and ledger is not None and ledger.exists() and os.path.samestat(owned_file, ledger.lstat()):
                ledger.unlink()
            if isinstance(exc, OSError) and fresh and not owned_dir:
                raise Halt(REFUSED, f"书文件夹的路径不对，或者这里不让写：{folder}。没有建书。") from exc
            raise

    def start(self, args: argparse.Namespace) -> int:
        with self.create(args.pdf, args.folder, args.title, args.ledger, args.slow) as (catalog, ledger):
            self.say(f"书建好了，开始办。{_other_window(args.folder)}")
            with _writing(args.folder) as store:
                return self.work(store, args, catalog, ledger)

    # --- 分阶段办 ---

    def engage(self, args: argparse.Namespace) -> int:
        """`委托`：只授权识书和试读，办到开工单就停下等读者。"""
        given = (args.title or "").strip()
        if given:
            try:
                quote.check_words(given, "书名")
            except ValueError as exc:
                raise Halt(REFUSED, f"{exc}。没有建书。") from exc

        if args.model and "/" in args.model:
            return self.engage_api(args, given)
        name, money, model = FRONT_CONNECTOR, pricing.FAKE, args.model or MODEL_NAME
        if model not in pricing.models_of(name):
            raise Halt(REFUSED, f"没有型号“{model}”，或者它看不了原页图，办不了书；能选的有：{'、'.join(pricing.models_of(name))}。没有建书。")
        cap = _micros(args.cap, money)

        def early(data: bytes) -> dict[str, Any]:
            try:
                count = open_pdf_info(data).page_count
            except PdfRenderError as exc:
                raise Halt(REFUSED, f"{_plain(exc)}没有建书。") from exc
            pages = args.pages or list(range(1, count + 1))
            if pages[-1] > count:
                raise Halt(REFUSED, f"这份 PDF 只有 {count} 页，没有第 {pages[-1]} 页。没有建书。")
            try:
                return front_desk.early_commission([f"p{n}" for n in pages], args.trial, model, cap, given, _second(args) or "",
                                                   pricing.models_of(name))
            except ValueError as exc:
                raise Halt(REFUSED, f"{exc}。没有建书。") from exc

        with self.create(args.pdf, args.folder, given or args.pdf.stem, args.ledger, args.slow, early) as (catalog, ledger):
            self.say(f"书建好了，先识书、试读。{_other_window(args.folder)}")
            with _writing(args.folder) as store:
                return self.work(store, args, catalog, ledger)

    def engage_api(self, args: argparse.Namespace, given: str) -> int:
        """办自己的书：先把原书排成能看图读的样子，拼好派单，再照 Token 上限建书。"""
        if args.ledger is not None:
            raise Halt(REFUSED, "办自己的书没有收件记录，不要带 --收件记录。没有建书。")
        _check_target(args.folder)
        cap = _micros(args.cap, pricing.TOKEN)
        try:
            plan = plans.make(_plan_asked(args, None))
            with tempfile.TemporaryDirectory(prefix="xinyiju-", ignore_cleanup_errors=True) as work:
                taken = intake.prepare([args.pdf, *args.more], Path(work), args.encoding)
            count = open_pdf_info(taken.pdf).page_count
        except intake.NeedsEncoding as exc:
            raise Halt(REFUSED, f"{exc}没有建书。\n{intake.choice_words(exc.look)}") from exc
        except (ValueError, intake.CannotTake, PdfRenderError) as exc:
            raise Halt(REFUSED, f"{_plain(exc)}没有建书。") from exc
        pages = args.pages or list(range(1, count + 1))
        if pages[-1] > count:
            raise Halt(REFUSED, f"这份原书只有 {count} 页，没有第 {pages[-1]} 页。没有建书。")
        trial = len(args.wanted) or args.trial
        seen = scenes.before_opening(plan, len(pages), trial, cap, rates=connections.rates, trial_translate=args.try_translate, largest_bound=api_connector.largest_bound)
        from . import app_deal

        guess = "\n".join([*(f"{x}。" for x in [*seen["words"], f"照你填的价，前期{seen['cost']['early']['money']['words']}", *plans.words(plan)]),
                           *app_deal.advice_words(app_deal.advised(plan, seen["estimates"]["whole"], taken.pdf, pages))])
        if cap is None:
            raise Halt(REFUSED, f"请写明这本书最多准用多少 Token，例如 --上限 {seen['suggest_cap']}。没有建书。\n{guess}")
        self.say("\n".join([*taken.notes, guess]))
        try:
            early = front_desk.early_commission([f"p{n}" for n in pages], trial, plan["default"], cap, given, plan["second"], plan=plan,
                                                trial_translate=args.try_translate, wanted=[f"p{n}" for n in args.wanted],
                                                estimate=scenes.kept(seen))
            guard = money_guard.take(None, plan, args.money, "")
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。没有建书。") from exc
        title = given or Path(taken.name).stem
        with self.create(args.pdf, args.folder, title, None, early=lambda _: early, real=pricing.API, taken=taken, guard=guard) as (catalog, ledger):
            self.say(f"书建好了，先识书、试读。{_other_window(args.folder)}")
            with _writing(args.folder) as store:
                return self.work(store, args, catalog, ledger)

    def staged(self, store: BookStore, dispatcher: BookDispatcher, go_on: str) -> None:
        """照委托往下办；该读者看单子的地方停下，交回 Halt。办到准许翻译才返回。"""
        folder = Path(store.book_dir)
        while (step := front_desk.step(store)) != front_desk.TRANSLATE:
            self.check_running(store, go_on)
            if step == front_desk.HOLD:
                raise Halt(YOUR_TURN, "这本书只收进了书房，还没有发送。看首次报价请敲：\n" + _command("首次委托", folder))
            if step == front_desk.WAIT_START:
                if not tryout.run(store, dispatcher):  # 点过头的那一件试译
                    self.wait(store, go_on)
                    continue
                self.check_running(store, go_on)
                raise Halt(YOUR_TURN, "试读已完成。看报价请敲：\n" + _command("开工单", folder))
            if step == front_desk.WAIT_QUOTE:
                self.hook("quote")
                done, seen = quote.go_through(store)
                if done:
                    self.say(f"全书已读完并定名，正式报价已保存：预计累计 {seen['now']:,}，没有超过确认的 {seen['bound']:,}。按试读以后的确认继续开译。" + "".join(f"\n  {x}" for x in seen["lacks"])
                             + ("\n带着这几处往下办，成书里照实写明：" + "".join(f"\n  - {x}" for x in seen["carry"]) if seen["carry"] else ""))
                    continue
                why = "".join(f"\n  - {x}" for x in seen["why"])
                raise Halt(YOUR_TURN, "全书已读完并定名，请看正式报价。" + (f"没有按先前的确认继续开译，因为：{why}\n" if why else "") + "看单子请敲：\n" + _command("报价", folder))
            if step == front_desk.SCOUT:
                name = next(o.filename for o in store.list_originals() if o.original_id == ORIGINAL_ID)
                build_page_images(store, original_id=ORIGINAL_ID, pdf_bytes=store.read_original_bytes(ORIGINAL_ID),
                                  filename=name, fault_hook=self.seams.fault_hook)
                self.hook("scout")
                done = front_desk.scout(store, dispatcher)
                if done:
                    front_desk.open_trial(store)
            elif step == front_desk.NAMING:
                front_desk.refresh_profile(store)
                self.hook("naming")
                done = quote.name_book(store, dispatcher)
            else:
                done = self.read_once(store, dispatcher)
            self.hook(f"done:{step}" if done else f"waiting:{step}")
            if not done:
                self.wait(store, go_on)

    def look_at(self, args: argparse.Namespace) -> int:
        """`开工单`、`报价`：只看，不改也不办。"""
        with reading(args.folder) as store:
            offer = self.offer(store, args)
            words = _start_words if args.action == "开工单" else _quote_words
            self.say("\n".join([*words(offer), "", *_confirm_words(args, offer)]))
        return OK

    def offer(self, store: BookStore, args: argparse.Namespace) -> dict[str, Any]:
        """现拼一张单子。看和确认都从这里拼，参数一样，码就一样。"""
        start = args.action in ("开工单", "确认开工")
        self.need_step(store, front_desk.WAIT_START if start else front_desk.WAIT_QUOTE)
        try:
            return (front_desk.start_offer if start else quote.make_quote)(store, **_asked(args, pricing.money(store), store))
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。什么都没有动。") from exc

    def need_step(self, store: BookStore, wanted: str) -> None:
        if cm.current(store) is None:
            raise Halt(REFUSED, "这本书一次办到底，没有报价要确认。")
        now = front_desk.step(store)
        if now != wanted:
            raise Halt(REFUSED, f"现在办到“{now}”，还没有到这一步，或者已经过了。什么都没有动。")

    def confirm(self, args: argparse.Namespace) -> int:
        """`确认开工`、`确认报价`：照码记下委托，再接着往下办。"""
        accept, wanted = ((front_desk.accept_start, front_desk.WAIT_START) if args.action == "确认开工"
                          else (quote.accept_quote, front_desk.WAIT_QUOTE))
        with _writing(args.folder) as store:
            c = cm.current(store)
            self.check_running(store, _command("继续", args.folder))
            if c is None or c["token"] != args.token:
                self.need_step(store, wanted)
            try:
                fresh = accept(store, args.token, **_asked(args, pricing.money(store), store))
            except cm.StaleConfirmation as exc:
                raise Halt(UNCONFIRMED, f"{exc}：\n{_command('开工单' if args.action == '确认开工' else '报价', args.folder)}") from exc
            except ValueError as exc:
                raise Halt(REFUSED, f"{exc}。什么都没有动。{_agree_words(store)}") from exc
            self.say("确认了，往下办。" if fresh else "先前已经确认过，没有重复办理，继续往下办。")
            self.hook("accepted")
            # 确认可以接回中断，不能撤销另一个窗口已经发出的停止。
            return self.work(store, args, *self.outside(store, args))

    def change_service(self, args: argparse.Namespace) -> int:
        """`换服务`：停着的书换哪条连接、哪个型号来办，先看单子，照码确认才换；换好就接着办。"""
        if args.action == "换服务":
            with reading(args.folder) as store:
                offer = self.change_offer(store, plans.change_offer, args)
                go = _cannot_words(offer) if offer["why_not"] else ["确认更换并继续，请敲：", _command(
                    "确认换服务", args.folder, "--码", offer["token"], "--上限", pricing.money(store).number(offer["cap_micros"]),
                    *money_guard.argv(args.money), *_plan_typed(offer["plan"]))]
                self.say("\n".join(["换服务", *plans.words(offer["plan"]), *_way_words(offer["plan"], offer["batch"]), *_estimate_words(offer), "已完成的都沿用，不重办；之后的用新的选择。", "", *go]))
            return OK
        with _writing(args.folder) as store:
            if store.get_book_meta()["run_state"] == "running" and _unsettled(store):
                raise Halt(REFUSED, f"还有在途的请求，请先停止再更换：\n{_command('停止', args.folder)}")
            stops = plans.stopped_times(store)
            self.change_offer(store, lambda *a, **kw: plans.accept_change(*a[:1], args.token, **kw), args)
            if getattr(args, "at_once", None):
                cm.set_at_once(store, args.at_once)
            args.listed = self.going(store, None)["token"]  # 码里记着停过几次，解开停办的那个事务里会再核一遍
            if plans.stopped_times(store) != stops:  # 刚换好又有窗口叫停：听停的，不接着开工
                raise Halt(HALTED, f"已更换；同时另一个窗口停止了发送，没有继续。要办请敲：\n{_command('继续', args.folder)}")
            self.say("换好了，接着办。")
            return self.work(store, args, *self.outside(store, args))

    def change_offer(self, store: BookStore, work: Callable[..., Any], args: argparse.Namespace) -> Any:
        try:
            return work(store, plan=_plan_asked(args, store), cap_micros=_micros(args.cap, pricing.money(store)), money=args.money)
        except cm.StaleConfirmation as exc:
            raise Halt(UNCONFIRMED, f"{exc}：\n{_command('换服务', args.folder)}") from exc
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。什么都没有动。{_agree_words(store)}") from exc

    def rename(self, args: argparse.Namespace) -> int:
        """`改名`：读者定的译名写进表。改了，看过的报价就作废，要重新看过再确认。"""
        # “原名（范围）=译法”指明是哪一条；不写范围的就是改表里那一条
        cut = [(re.fullmatch(r"(.+?)（([^（）]+)）", a), a, b) for a, b in args.names]
        names = [(m.group(1), b, m.group(2)) if m else (a, b, None) for m, a, b in cut]
        if not (args.title or args.author or names or args.titles):
            raise Halt(REFUSED, f"没有写改什么。写法是：\n  {_python()} scripts/book.py {USAGE['改名']}")
        with _writing(args.folder) as store:
            if r_state.published(store):  # 交付以后改名就是改书，记成读者的一个动作
                from . import app_revise

                return app_revise.rename(self, store, args.folder, title=args.title, author=args.author, names=names, titles=dict(args.titles))
            if cm.current(store) is None:
                raise Halt(REFUSED, "这本书是一路办到底的那种，没有译名表。")
            was = cm.book_title(store)
            try:
                changed = quote.set_names(store, title=args.title, author=args.author, names=names, titles=dict(args.titles))
            except ValueError as exc:
                raise Halt(REFUSED, f"{exc}。什么都没有动。") from exc
            step = front_desk.step(store)
            left = quote.own_titles(store, was) if args.title else []
        if left:
            self.say(f"{'、'.join(left)} 这个题名也写着旧书名“{was}”，是你单独定过的，没有跟着换；要换请用 --题名。")
        more = {front_desk.WAIT_QUOTE: f"报价跟着变了，请重新看过：\n{_command('报价', args.folder)}",
                front_desk.TRANSLATE: "译文里仍用旧译法的地方，继续时各复看一次，只改那几处，"
                                      f"费用算在现有的上限里。接着办请敲：\n{_command('继续', args.folder)}"}
        self.say(("已保存，标明是你定的，以后一律使用。" if changed else "和现在的一样，没有动。") + (more.get(step, "") if changed else ""))
        return OK

    # --- 继续 ---

    def going(self, store: BookStore, cap: int | None) -> dict[str, Any]:
        """点继续会发哪几件：看的和真去办的同一份算法。"""
        return unanswered.go_on_list(store, wait_seconds=self.config.uncertain_wait_seconds, cap=cap,
                                     most_out=max(cm.at_once(store) or 0, self.config.max_in_flight_orders))

    def look_ahead(self, args: argparse.Namespace) -> int:
        """`继续 --看`：只列这次会发哪几件，不拿锁、不写、不发；末尾是带码的那一句命令，中间有变就不认。"""
        with reading(args.folder) as store:
            money, now = pricing.money(store), store.get_book_meta()["budget_limit_micros"]
            cap = _micros(args.cap, money)
            if cap is not None and cap <= now:
                raise Halt(REFUSED, f"现在的上限是 {money.words(now)}，新的上限要更高。什么都没有动。")
            seen = self.going(store, cap)
        lines = [seen["words"]]
        for x in [*seen["reissue"], *seen["ordinary"]]:
            old = f"；补发，原来那一次 {x['attempt']} 仍预留 {money.words(x['old_reserved'])}" if "attempt" in x else ""
            lines.append(f"  {x['label']}（{'、'.join(x['units'])}），交给 {x['model']}，最多另外预留 {money.words(x['hold'])}{old}")
        if seen["waiting"]:
            lines.append(f"还有 {len(seen['waiting'])} 件未收到有效响应，没有批准补发，这次不会发送。")
        self.say("\n".join([*lines, "确认按这张清单继续，请敲：", _command(
            "继续", args.folder, *(["--收件记录", args.ledger] if args.ledger else []), *(["--上限", money.number(cap)] if cap is not None else []), "--清单", seen["token"])]))
        return OK

    def resume(self, args: argparse.Namespace) -> int:
        if args.look:
            if args.listed is not None or args.no_reissue is not None:
                raise Halt(REFUSED, "--看 是只看不办，不和 --清单、--不补发 一起写。什么都没有动。")
            return self.look_ahead(args)
        with _writing(args.folder) as store:
            if ORIGINAL_ID not in {o.original_id for o in store.list_originals()}:
                raise Halt(REFUSED, "这本书里没有存下原来的 PDF，接不下去。请换一个空文件夹重新开办。")
            if args.listed is None and os.environ.get(STRICT, "").strip() not in ("", "0") and pricing.by_token(store):  # 样书不花真钱，和网页一样不强求
                look = _command("继续", args.folder, "--看", *(["--上限", args.cap] if args.cap else []))
                raise Halt(REFUSED, f"现在是严格模式（环境变量 {STRICT}），没带 --清单 不办，什么都没有动，也没有发。先看这次会发哪几件请敲：\n{look}")
            catalog, ledger = self.outside(store, args)
            cap = _micros(args.cap, pricing.money(store))
            if args.listed is not None and self.going(store, cap)["token"] != args.listed:  # 早一点说；作数的是解开停办那个事务里再核的那一次
                raise Halt(UNCONFIRMED, "清单已经变化，请重新查看以后再确认。什么都没有动。", "list")
            if cap is not None:
                self.may_raise(store, cap)
                args.raise_to = cap  # 到解开停办的那个事务里才提：清单对不上、中间有人叫停的，上限也不动
            return self.work(store, args, catalog, ledger)

    def may_raise(self, store: BookStore, cap: int) -> None:
        """加授权写得对不对。只看，不提。"""
        now, words = store.get_book_meta()["budget_limit_micros"], pricing.money(store).words
        if cap <= now:
            raise Halt(REFUSED, f"现在的上限是 {words(now)}，新的上限要更高。什么都没有动。")
        c = cm.current(store)
        if c is None:
            raise Halt(REFUSED, "这本示例书的上限是固定的，不需要提高。什么都没有动。")
        if c["stage"] == cm.HELD:
            raise Halt(REFUSED, f"这本书还没有确认首次报价，上限在首次报价里填写。请敲：\n{_command('首次委托', Path(store.book_dir))}")

    def set_going(self, store: BookStore, args: argparse.Namespace, dispatcher: BookDispatcher, listed: str | None, stops: int | None) -> None:
        """加授权、核清单、解开停办，在一个事务里要么都成，要么都不成。读者明确继续才重新数连败；没有要恢复的状态时不写空事件。"""
        meta, cap = store.get_book_meta(), getattr(args, "raise_to", None)
        halted = args.action in ("继续", "确认换服务", "确认补办") and (meta["run_state"] != "running" or meta["consecutive_failures"]
                or store.conn.execute("SELECT 1 FROM work_orders WHERE status='pending' "
                                      "AND not_accepted_wait_started_at IS NOT NULL LIMIT 1").fetchone())
        if not halted and listed is None and cap is None:
            return
        try:
            (dispatcher.resume_book if halted else dispatcher.check_list)(listed=listed, stops=stops, increase_budget_to_micros=cap)
        except ValueError as exc:
            raise Halt(REFUSED, f"{exc}。什么都没有动。{_agree_words(store)}") from exc
        if cap is not None:
            self.say(f"累计上限提高到 {pricing.money(store).words(cap)}。")

    def work(self, store: BookStore, args: argparse.Namespace, catalog: Any, ledger: Path | None) -> int:
        """拿着书锁，从库里的事实往下办到出网页。"""
        again = ["--收件记录", args.ledger] if args.ledger else []  # 指过位置的，提示里照样带上
        go_on = _command("继续", args.folder, *again)
        connector = self.connect(store, catalog, ledger, args.slow)
        if args.action == "继续" and _request_state(store)[0] != e_store.REQUEST_PUBLISHED:
            self.say(f"接着办。{_other_window(args.folder)}")
        try:
            if getattr(args, "at_once", None):  # 记在书里，以后每条命令、工作台都照它
                cm.set_at_once(store, args.at_once)
            dispatcher = self.at_work = self.dispatcher(store, connector)
            try:
                if getattr(args, "no_reissue", None) is not None:
                    self.not_again(store, dispatcher, args.no_reissue)
                listed = getattr(args, "listed", None)
                stops = None if listed is not None else getattr(args, "stops", None)  # 起步时停过几次；带清单的由清单的码管
                if stops not in (None, plans.stopped_times(store)):
                    raise cm.StoppedSince
                self.set_going(store, args, dispatcher, listed, stops)
                if cm.current(store) is None:
                    self.read(store, dispatcher, go_on)
                else:
                    self.staged(store, dispatcher, go_on)
                r_review.drop_outdated(store, dispatcher)  # 改书的单子开了没发、书又改过的，不再照旧材料发
                self.translate(store, dispatcher, go_on)
                self.settle(store)
                for case in r_review.stuck(store):  # 点过头、断在半路的查错牵连，接着办完
                    while not r_review.send(store, dispatcher, case):
                        self.wait(store, go_on)
                self.annotate(store, dispatcher, go_on)
            finally:
                self.at_work = None
                dispatcher.close()
        except cm.StoppedSince as exc:
            raise Halt(HALTED, f"另一个窗口停止了发送，没有继续。要办请敲：\n{go_on}") from exc
        except cm.StaleConfirmation as exc:
            raise Halt(UNCONFIRMED, f"{exc}。", "list" if isinstance(exc, unanswered.StaleList) else "") from exc
        except PdfRenderError as exc:
            raise Halt(BROKEN, f"原页图这一步停下了：{_plain(exc)}存下的图不能改，请换一个空文件夹重新开办。") from exc
        finally:
            _close(connector)
        self.check_running(store, go_on)
        self.hook("before_web")
        # 书改过、附项刚办齐，网页还没跟上的，接着办就是补出那一版；做到一半的先做完
        behind = _request_state(store)[0] == e_store.REQUEST_PUBLISHED and (r_state.waiting(store) or e_publish.behind(store, edition.current(store)))
        result = self.web(store, args.folder, new=behind, confirm=getattr(args, "confirm", None),
                          again=lambda code: _command("继续", args.folder, *again, "--确认缺项", code))
        self.say(f"办完了。双击打开：\n{result.index_path}" if result.made_now
                 else f"这本书早已办完，网页还是原来那一版。双击打开：\n{result.index_path}\n"
                      f"要另出一版请敲：\n{_command('网页', args.folder)}")
        return OK

    def not_again(self, store: BookStore, dispatcher: BookDispatcher, named: list[str]) -> None:
        """`继续 --不补发`：点名的那几件不补发。没点名的，正好只有一件在等才算，不替读者一把全定了。"""
        open_ = {i["attempt"]: i for i in dispatcher.uncertain_items() if i["can_decline"]}
        if not named and len(open_) > 1:
            raise Halt(REFUSED, f"有 {len(open_)} 件未收到有效响应，请写明哪一件不补发。什么都没有动。{unanswered_words(store)}")
        if unknown := [n for n in named if n not in open_]:
            raise Halt(REFUSED, f"{'、'.join(unknown)} 不是现在等待决定的发送号。什么都没有动。{unanswered_words(store)}")
        for attempt in named or open_:
            dispatcher.decline_reissue(attempt, open_[attempt]["token"])
        self.say(f"有 {len(named or open_)} 件不再补发，按未完成记下；原预留仍按最高用量保留。" if open_ else "现在没有等待决定的件，照常往下办。")

    def dispatcher(self, store: BookStore, connector: ModelConnector) -> BookDispatcher:
        """真连接默认同时发到在外上限那么多件；模拟的默认一件件办。读者定过几件的照他定的。"""
        count = cm.at_once(store) or (self.config.max_in_flight_orders if pricing.money(store).real else 1)
        config = replace(self.config, max_in_flight_orders=max(count, self.config.max_in_flight_orders))
        return BookDispatcher(store, ConnectorRegistry({connector.name: connector}), config=config, at_once=count,
                              fault_injector=_HookInjector(self.hook) if self.seams.fault_hook else None)

    def read(self, store: BookStore, dispatcher: BookDispatcher, go_on: str) -> None:
        if _delivered(store):
            return
        self.hook("original_saved")
        while True:
            self.check_running(store, go_on)
            if self.read_once(store, dispatcher):
                return
            self.wait(store, go_on)

    def read_once(self, store: BookStore, dispatcher: BookDispatcher) -> bool:
        """读页现在这一趟往前办；办到头交回真。"""
        name = next(o.filename for o in store.list_originals() if o.original_id == ORIGINAL_ID)
        return read_book(store, dispatcher, pdf_bytes=store.read_original_bytes(ORIGINAL_ID), filename=name,
                         fault_hook=self.seams.fault_hook) is not None

    def translate(self, store: BookStore, dispatcher: BookDispatcher, go_on: str) -> None:
        told = False
        while True:
            self.check_running(store, go_on)
            draft = take_draft(store)
            if not told:
                self.hook("draft_ready")
                told = True
            if translate_book(store, dispatcher, snapshot=draft, fault_hook=self.seams.fault_hook) is not None:
                return
            self.wait(store, go_on)

    def settle(self, store: BookStore) -> None:
        """正文定了稿：对过数、记下凭据，再开始附项。从这一刻起，后面办成什么样，正文都能读。"""
        had = edition.pinned(store)
        now = e_publish.settle_text(store)
        self.hook("text_settled")
        if had is None and now.scope == e_store.TEXT_ONLY:
            self.say(f"正文已完成，不用等注和导读就能读。要先读，另开一个窗口敲：\n{_command('网页', Path(store.book_dir), '--只要正文')}")

    def annotate(self, store: BookStore, dispatcher: BookDispatcher, go_on: str) -> None:
        """译稿定了以后办注释和导读；两项都不要的、没有这两项的书直接过去。停在半路的，写明正文照样能读。"""
        try:
            while True:
                self.check_running(store, go_on)
                if n_flow.annotate_book(store, dispatcher, fault_hook=self.seams.fault_hook):
                    return
                self.wait(store, go_on)
        except Halt as exc:
            if not (words := edition.reading_words(store)):
                raise
            raise Halt(exc.code, f"{exc}\n{words}{self.annex_more(store)}要阅读或导出，请敲：\n{_command('网页', Path(store.book_dir))}") from exc

    @staticmethod
    def annex_more(store: BookStore) -> str:
        """停下以后再接着办附项，大约还要花多少；先说清再由他点继续。估不出的不说。"""
        more = plans.expect_more(store) if pricing.by_token(store) else None
        return f"继续办附项预计再用 {pricing.money(store).rough(more)}，算在现有上限里。" if more else ""

    def check_running(self, store: BookStore, go_on: str) -> None:
        """停了、暂停了就不再往下办，也不再写。程序退出、关机把书放下的也一样，只是那不算停过。"""
        meta = store.get_book_meta()
        if meta["run_state"] == "running" and self.at_work is not None and self.at_work.put_down():
            raise Halt(HALTED, f"程序已退出：已提交的批处理仍在服务商处办理，已确认的授权不变。重新打开以后要取回请敲：\n{go_on}")
        if meta["run_state"] != "running":
            what = "已停" if meta["run_state"] == "stopped" else "暂停了"
            more = ""
            if meta["stop_reason"] == "budget_exhausted" and cm.current(store) is not None:
                more = f"现在的上限是 {pricing.money(store).words(meta['budget_limit_micros'])}，提高以后才能继续，在后面添上 --上限 <提高到多少>。"
            if meta["stop_reason"] in ("budget_exhausted", money_guard.EXHAUSTED):
                more = batches.short_words(store) + more
            from . import app_batch, app_revise

            more += "".join(f"{x}\n" for x in app_batch.settle_lines(store, Path(store.book_dir)))
            raise Halt(HALTED, f"{what}，不再发送新请求：{_stop_words(meta['stop_reason'])}。{more}接着办请敲：\n{go_on}"
                       + _agree_words(store)
                       + (unanswered_words(store) if reissue_asked(store.conn) else "") + app_revise.waiting_words(store))

    def wait(self, store: BookStore, go_on: str) -> None:
        """这一步没办完又没停：等结果不明、没受理的到期再转；都不是就停下说明，不空转。"""
        self.check_running(store, go_on)
        asked = set(reissue_asked(store.conn))  # 等读者逐件定的不算在等：多久也不会自己往下走
        times = [float(r[0]) + self.config.uncertain_wait_seconds for r in store.conn.execute(
            "SELECT sent_at, attempt_id FROM send_attempts WHERE outcome = 'uncertain' AND is_superseded = 0") if r[1] not in asked]
        times += [float(r[0]) for r in store.conn.execute(
            "SELECT not_accepted_next_retry_at FROM work_orders "
            "WHERE status = 'pending' AND not_accepted_next_retry_at IS NOT NULL")]
        if not times and (look := batches.next_look(store)) is not None:
            self.wait_for_batches(store, go_on, look)
            return
        if not times:
            raise Halt(BROKEN, f"状态异常：没有等待的件，也没有可办的件。已停下。{_where(store)}")
        until = min(times) + 0.02
        if until - time.time() > 2:
            rate_limited = store.conn.execute(
                "SELECT 1 FROM send_attempts WHERE outcome = 'not_accepted' AND error_detail LIKE '%429%' "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone() is not None
            prefix = "服务商限流，暂停等待重试：" if rate_limited else ""
            self.say(f"{prefix}有 {len(times)} 件未收到有效响应或没有受理，最多等 {math.ceil(until - time.time())} 秒再试（到上限会自动暂停）。")
        self.sleep(0.05)  # 已经过了时候的，也别转得太急
        while (left := until - time.time()) > 0 and not unanswered.agreed(store.conn):  # 等着的时候读者点了哪一件，马上去办
            self.check_running(store, go_on)
            self.sleep(min(left, 1.0))

    def wait_for_batches(self, store: BookStore, go_on: str, until: float) -> None:
        """只剩等取回的批：到时候才去问，等的时候一件不发。隔几秒看一眼书停没停、放没放下。"""
        away = [b for b in batches.facts(store) if b["state"] in batches.OUT]
        said = [(b["batch"], b["state"], b["remote_state"]) for b in away]
        if said != self.batch_said:
            self.batch_said = said
            self.say(f"有 {len(away)} 批、{sum(b['items'] for b in away)} 项已交给批处理，等待取回。可以关闭程序，以后点继续再取。")
        self.sleep(0.05)
        while (left := (batches.next_look(store) or 0.0) - time.time()) > 0:  # 每次现看：读者点了查一次、取消，就马上去问
            self.check_running(store, go_on)
            self.sleep(min(left, 1.0))

    # --- 出网页 ---

    def web(self, store: BookStore, folder: Path, *, new: bool, confirm: str | None,
            again: Callable[[str], str], copy_pages: bool = True) -> e_publish.WebResult:
        """调 make_web，把它的各种停法换成人话和下一步。"""
        fresh = _command("网页", folder)
        try:
            return e_publish.make_web(store, new=new, confirm=confirm, fault_hook=self.seams.fault_hook, copy_pages=copy_pages)
        except e_publish.NeedsConfirmation as exc:
            raise Halt(UNCONFIRMED, _asking(exc, again(exc.token))) from exc
        except e_publish.WebPending as exc:
            raise Halt(HALTED, f"上一次阅读版还没有制作完，这次没有另出。请先接着办完：\n{_command('继续', folder)}") from exc
        except e_publish.WebVoided as exc:
            raise Halt(HALTED, f"上一次那版网页的半份丢了或已经隔离，不能再接着做。要重新出一版请敲：\n{fresh}") from exc
        except e_publish.BasisChanged as exc:
            raise Halt(BROKEN, f"{exc}\n改回以后请敲：\n{_command('继续', folder)}\n不改回，照现在的样子新出一版，请敲：\n{fresh}") from exc
        except (e_store.WebBusy, e_store.WebNoRoom) as exc:
            raise Halt(BUSY if isinstance(exc, e_store.WebBusy) else HALTED, f"{exc}。") from exc
        except e_store.WebStoreError as exc:
            state, record = _request_state(store)
            if record is not None and state == e_store.REQUEST_PREPARED:
                raise Halt(BROKEN, f"网页 {record['web_version']} 只发布了一半，文件又和当时记下的不一样，没有动它。"
                                   "要放弃这半份（只挪开，不删），请敲：\n"
                                   + _command("网页", folder, "--作废半份", record["web_version"])) from exc
            if record is not None and state == e_store.REQUEST_PUBLISHED:
                raise Halt(BROKEN, f"网页 {record['web_version']} 的文件和出的时候不一样了，没有动它。要重新出一版请敲：\n{fresh}") from exc
            raise

    def make_page(self, args: argparse.Namespace) -> int:
        """`网页`：要一版照现在这份书的；改图的放法、隔离坏了的半份、修坏了的那一版也从这里进。"""
        folder = args.folder
        modes = {**dict.fromkeys(args.full, "整页"), **dict.fromkeys(args.crop, "裁图")}
        if set(args.full) & set(args.crop):
            raise Halt(REFUSED, "同一张图不能又放整页又放裁图。什么都没有改。")
        if args.discard and (modes or args.confirm):
            raise Halt(REFUSED, "--作废半份 要单独用，不和别的参数一起。什么都没有动。")
        with _for_making(folder) as store:
            meta = store.get_book_meta()
            if meta["run_state"] != "running" and not may_make_while_halted(store):
                raise Halt(HALTED, f"书停着（{_stop_words(meta['stop_reason'])}），没有生成阅读版。请先敲：\n{_command('继续', folder)}")
            if args.discard:
                return self.discard(store, folder, args.discard)
            if e_state.sealed_version(store) is None:
                raise Halt(HALTED, f"书还没有办完，不能生成阅读版。接着办请敲：\n{_command('继续', folder)}")
            try:
                now = edition.current(store)
            except e_state.NotSettled as exc:
                raise Halt(HALTED, f"书还没有办完，不能生成阅读版。接着办请敲：\n{_command('继续', folder)}") from exc
            snapshot = now.snapshot
            figures = [s["segment_id"] for s in snapshot["segments"] if s["role"] == "图"]
            wrong = [sid for sid in modes if sid not in figures]
            if wrong:
                raise Halt(REFUSED, f"{'、'.join(wrong)} 不是这本书里的图；书里的图有：{'、'.join(figures) or '一张也没有'}。什么都没有改。")
            if modes and _request_state(store)[0] in (e_store.REQUEST_UNFINISHED, e_store.REQUEST_PREPARED):
                self.while_pending(store, folder, modes)

            # 没确认以前不改图的放法；提示的命令把这次的参数都带上
            desired = {**e_publish.figure_modes(store, snapshot), **modes}
            token = e_publish.to_confirm(store, now, desired)
            figure_args = [x for flag, ids in (("--整页", args.full), ("--裁图", args.crop)) if ids for x in (flag, *ids)]

            def again(code: str) -> str:
                return _command("网页", folder, "--确认缺项", code, *figure_args)

            if modes and token is not None and args.confirm != token:
                asked = e_publish.NeedsConfirmation(now.missing, token, wrong_code=args.confirm is not None)
                raise Halt(UNCONFIRMED, _asking(asked, again(token)), "gaps")
            for sid, mode in modes.items():
                e_publish.set_figure_mode(store, sid, mode)
            result = self.web(store, folder, new=True, confirm=args.confirm, again=again, copy_pages=not args.text_only)
            words = edition.reading_words(store) if now.scope == e_store.TEXT_ONLY else ""
        self.say((f"已生成新的一版 {result.web_version}，旧版保留。" if result.made_now
                  else f"{result.web_version} 和现在的书稿相同，文件核对无误，没有另出。") + words + f"双击打开：\n{result.index_path}")
        return OK

    def while_pending(self, store: BookStore, folder: Path, modes: dict[str, str]) -> NoReturn:
        """上一次没制完：不另起。图的放法只准改回开始时那一种。"""
        go_on = _command("继续", folder)
        try:
            for sid, mode in modes.items():
                e_publish.set_figure_mode(store, sid, mode)
        except e_publish.WebPending as exc:
            raise Halt(HALTED, f"上一次网页还没有制完，现在不能改图的放法，也没有另出。请先接着办完：\n{go_on}") from exc
        told = "图的放法照你说的了，但" if modes else ""
        raise Halt(HALTED, f"{told}上一次网页还没有制完，没有另出。请先接着办完：\n{go_on}")

    def discard(self, store: BookStore, folder: Path, version: str) -> int:
        record = d.adopted(store, "web_version").get(version)
        if record is None or record["state"] != e_store.REQUEST_PREPARED:
            raise Halt(REFUSED, f"{version} 不是没发布完的半份，不能作废。什么都没有动。")
        with e_store.making(store):
            moved = e_store.discard_unfinished_web(store, version)
        where = "\n".join(str(p) for p in moved) or "（文件已经不在了，只记了作废）"
        self.say(f"{version} 这半份已经挪开，没有删，在：\n{where}\n这一版作废了。要重新出一版请敲：\n{_command('网页', folder)}")
        return OK

    # --- 工作台 ---

    def workbench(self, args: argparse.Namespace) -> int:
        from . import workbench

        return workbench.run(args.shelf, self.say, show=not args.quiet, desktop=args.desktop)

    # --- 停止 ---

    def stop(self, args: argparse.Namespace) -> int:
        folder = args.folder
        _need_book(folder)
        store = _open(folder, holding_lock=False)
        try:
            meta = store.get_book_meta()
            # 已经停着、又没有窗口拿着书锁的不再写，免得白白作废看过的码。有窗口拿着锁，多半是正要接着办：补记一笔停止，
            # 它手上那张清单就对不上，一件也发不出去；原来的原因不改。起了步、还没拿到书锁的也一样。先看待启动锁再看书锁：
            # 命令是拿到书锁才放开前一把的，这个次序漏不掉它
            already = meta["run_state"] == "stopped"
            coming = already and starting(folder, plans.stopped_times(store))
            idle = _try_lock(folder, tries=2) if already and not coming else None  # 看进度的窗口探锁只占一瞬间，不算
            if idle is not None:
                idle.release()
            else:
                dispatcher = BookDispatcher(store, ConnectorRegistry())
                try:
                    dispatcher.stop_book((meta["stop_reason"] or "user_stop") if already else "user_stop" if meta["run_state"] == "running"
                                         else f"{_STOP_AFTER}{meta['stop_reason'] or ''}")
                finally:
                    dispatcher.close()
            try:
                lock = self.wait_for_writer(store, folder)
            except KeyboardInterrupt:
                raise Halt(HALTED, "已停止发送；办理的窗口还没有收尾，请先不要拷贝。"
                                   f"过一会儿再敲一次：\n{_command('停止', folder)}") from None
            try:
                try:
                    with e_store.making(store):  # 正文先读的那一版可以在别的窗口做着，也要等它写完
                        self.check_quiet(store, folder)
                except e_store.WebBusy as exc:
                    raise Halt(HALTED, f"已停止发送；但{exc}。请先不要拷贝，稍后再敲一次：\n{_command('停止', folder)}") from exc
            finally:
                lock.release()
        finally:
            store.close(do_checkpoint=False)
        outside = "账都在书里，没有书外的东西。" if pricing.is_real(meta["selected_connector_name"]) else _ledger_words(meta["book_id"])
        self.say(f"已停止发送，在途的都已收回，可以拷走整个文件夹。{outside}\n在新位置先确认一次再继续，请敲"
                 f"（换成新的路径）：\n{_command('认这里', folder)}\n{_command('继续', folder)}")
        return OK

    def wait_for_writer(self, store: BookStore, folder: Path) -> ProcessSessionLock:
        """等办理的窗口放锁；在外的件数变了就说一声。"""
        said = None
        while (lock := _try_lock(folder, tries=2)) is None:
            if store.get_book_meta()["run_state"] == "running":
                raise Halt(HALTED, "停止以后又有窗口继续办理，请先不要拷贝。")
            count = sum(_unsettled(store).values())
            if count != said:
                said = count
                self.say(f"已停止发送。请先不要拷贝：办理的窗口正在收尾，在途的还有 {count} 件。")
            self.sleep(0.5)
        if store.get_book_meta()["run_state"] == "running":
            lock.release()
            raise Halt(HALTED, "停止以后又有窗口继续办理，请先不要拷贝。要停请再敲一次停止。")
        return lock

    def check_quiet(self, store: BookStore, folder: Path) -> None:
        """拿着书锁核：在外的都收清了，日志也并回了主库。"""
        count = sum(_unsettled(store).values())
        if batch := _unsettled(store).get("awaiting_batch"):
            raise Halt(HALTED, f"已停止发送。有 {batch} 项交给了批处理，还没有取回，请先不要拷贝。要取回请敲（不发送新请求，书仍停着）：\n{_command('取回', folder)}")
        if count and set(_unsettled(store)) == {"uncertain"}:
            raise Halt(HALTED, f"已停止发送。还有 {count} 件未收到有效响应，无法确认是否已办，请先不要拷贝。"
                               + (f"处理完再敲停止。{unanswered_words(store)}" if pricing.money(store).real
                                  else f"请先继续，处理完再敲停止：\n{_command('继续', folder)}"))
        for left in range(9, -1, -1):
            if count:
                break
            try:
                store.prepare_for_backup()
                return
            except BookBusyError:
                count = sum(_unsettled(store).values())
                if not left and not count:
                    raise Halt(HALTED, "已停止发送；书库仍被别的窗口打开，请先不要拷贝。"
                                       f"关闭它们再敲一次：\n{_command('停止', folder)}") from None
                self.sleep(0.1)
        raise Halt(HALTED, f"已停止发送。还有 {count} 件没有收尾（上次办理中途被关闭），请先不要拷贝。"
                           f"请先继续，处理完再敲停止：\n{_command('继续', folder)}")

    # --- 进度 ---

    def progress(self, args: argparse.Namespace) -> int:
        """全部现算。库开成只许读，一趟读完，前后是同一刻的样子。"""
        with reading(args.folder) as store:
            ledger = None if pricing.money(store).real else self.ledger_path(args.ledger, store.get_book_meta()["book_id"], args.folder)
            lines, code = _progress_lines(store, ledger, self.config)
        self.say("\n".join(lines))
        return code


# --- 单子上的话 ---


def _api() -> ModelConnector:
    """新书的那一条连接：服务说明只认书里存着的，钥匙照连接号和接收地址取，费率取此刻电脑上填的。"""
    from .api_connector import ApiConnector

    return ApiConnector(key=lambda fact: credentials.find(credentials.slot(fact["connection"], fact["base"])),
                        services=plans.services, rates=connections.rates, heard=credentials.heard)


def _micros(amount: str | None, money: pricing.Money) -> int | None:
    try:
        return money.micros(amount)
    except ValueError as exc:
        raise Halt(REFUSED, f"{exc}。什么都没有动。") from exc


def _second(args: argparse.Namespace) -> str | None:
    """没提就是空（照原来选的），写了“不用”是空字符串。"""
    return "" if args.second == NO_SECOND else args.second


def _plan_asked(args: argparse.Namespace, store: BookStore | None) -> dict[str, Any] | None:
    """读者点的派单。哪一样没提就照书里现在的；都没提交回空。工序型号要写就写全，写“不另选”是都用默认。"""
    if args.model is None and args.second is None and args.per is None and args.cache is None and args.batch is None:
        return None
    was = (plans.current(store) if store is not None else None) or {"default": "", "processes": {}, "second": ""}
    per = was["processes"] if args.per is None else {}
    for row in args.per or ():
        if row != NO_PER:
            name, mark, ref = row.partition("=")
            if not mark or not ref:
                raise Halt(REFUSED, f"--工序型号 要写成 工序=连接号/型号名，或者 {NO_PER}。什么都没有动。")
            per[name] = ref
    cache = {"cache": next(k for k, v in CACHE_WORDS.items() if v == args.cache)} if args.cache else {}
    batch = {} if args.batch is None else {batches.FIELD: list(batches.names()) if args.batch == [ALL_BATCH] else [] if args.batch == [NO_BATCH] else args.batch}
    return {"default": args.model or was["default"], "processes": per, "second": was["second"] if args.second is None else _second(args), **cache, **batch}


def _asked(args: argparse.Namespace, money: pricing.Money, store: BookStore | None = None) -> dict[str, Any]:
    """读者在单子上选的几样，交给拼单子的函数。"""
    plan = _plan_asked(args, store) if money is pricing.TOKEN else None
    if money is not pricing.TOKEN and args.per:
        raise Halt(REFUSED, "这本书不是按 Token 办的，不能逐工序另选。什么都没有动。")
    if args.action in ("开工单", "确认开工"):
        rest = {"plan": plan} if money is pricing.TOKEN else {"model": args.model, "second": _second(args)}
        return {"pages": None if args.pages is None else [f"p{n}" for n in args.pages], "cap_micros": _micros(args.cap, money), **rest,
                "stop": args.stop, "title": args.title, "notes": args.notes, "guide": args.guide, "keep_missing": args.keep_missing,
                "front_matter": args.front_matter, "money": args.money}
    if money is not pricing.TOKEN and (args.model or args.second):
        raise Halt(REFUSED, "这本书的型号在开工单上定过了，报价时不能换。什么都没有动。")
    if both := set(args.do) & set(args.skip):
        raise Halt(REFUSED, f"{'、'.join(sorted(both))} 不能又译又不译。")
    return {"cap_micros": _micros(args.cap, money), "plan": plan, "gaps": args.gaps, "notes": args.notes, "guide": args.guide, "keep_missing": args.keep_missing, "money": args.money,
            "choices": {**dict.fromkeys(args.do, True), **dict.fromkeys(args.skip, False)}}


def _estimate_words(offer: dict[str, Any]) -> list[str]:
    est, money = offer["estimate"], pricing.money_of(offer["price"])
    words = money.words
    worst = f"；最高（每件都重办、都写满）{money.rough(est['最高'])}" if money.real else ""
    return [f"已用和预留：{words(offer['spent'])}",
            f"后续预计 {sum(est['件数'].values())} 件，{money.rough(est['预计'])}（{'，'.join(f'{k} {n}' for k, n in est['件数'].items())}）{worst}",
            *_span_words(offer),
            f"累计上限（含已用）：{words(offer['cap_micros'])}。到上限就停下，不会超出",
            *([offer["money"]["words"]] if offer.get("money") and (offer["money"]["on"] or offer["money"]["now"]) else []),
            f"计价：{offer['price']['说明']}"]


def _span_words(offer: dict[str, Any]) -> list[str]:
    """按 Token 算的书另说的几句：低高两头、分在哪几样、多少钱、建议上限。"""
    if not offer.get("suggest_cap"):
        return []
    est = offer["estimate"]
    cost = tokens.cost(est, lambda ref: (offer.get("rates") or {}).get(ref)) if "低" in est else None
    columns = "，".join(f"{k} {tokens.short(low)} 到 {tokens.short(high)}" for k, (low, high) in est.get("分列", {}).items() if low or high)
    return [*([f"低高两头：{cost['words']}" + (f"（{columns}）" if columns else ""), f"照你填的价：{cost['money']['words']}", *est["words"]] if cost else []),
            *([f"整本办到成书还要 {tokens.short(offer['whole_estimate']['低'])} 到 {tokens.short(offer['whole_estimate']['高'])} Token"]
              if offer.get("whole_estimate") and offer["stop"] != cm.TO_BOOK else []),
            f"建议上限 {tokens.short(offer['suggest_cap'])} Token，只管这一次确认的部分；没有自动提高，要用请加 --上限 {offer['suggest_cap']}"]


def _start_words(offer: dict[str, Any]) -> list[str]:
    def noted(rows: list[dict[str, Any]]) -> list[str]:
        return [f"  - {n['text']}（依据：第 {'、'.join(p[1:] for p in n['pages'])} 页）" for n in rows] or ["  - 没有"]

    lines = ["开工单", f"原书名：{offer['title'] or '没有看到'}　作者：{offer['author'] or '没有看到'}"]
    if offer["title_opinion"]:
        lines.append(f"对你给的书名“{offer['reader_title']}”有一条意见，由你决定：{offer['title_opinion']}")
    lines += ["难处：", *noted(offer["troubles"]), "分开读时要知道的：", *noted(offer["notes"]), "试读：",
              *(f"  - {n}" for n in offer["trial_notes"])]
    for page in offer["trial"]:
        lines.append(f"  第 {page['no']} 页（{'、'.join(page['why'])}）：{page['kind']}，{len(page['segments'])} 段，"
                     f"略过 {len(page['skipped'])} 处；对校：{page['proofread']}")
        lines += [f"    · {f['issue']} → {f['result']}" for f in page["found"]]
        lines += [f"    · 段 {s['segment_id']} {w}" for s in page["segments"] for w in s["cut"]]
    second = offer["second_model"]
    return [*lines, f"型号：{offer['model']}。{offer['model_advice']}",
            f"复看仍拿不准时：换 {second} 再看一次" if second else "复看仍拿不准时：不换模型，记为“拿不准”。要换请加 --更强型号 <名>",
            *(plans.words(offer["plan"]) if offer["plan"] else ()),
            f"正式读页的范围：第 {_ranges(offer['pages'])} 页，共 {len(offer['pages'])} 页；确认以后读页、通书、对校，再定一次名",
            *_stop_at_words(offer), *_way_words(offer["plan"], offer.get("batch")),
            *_estimate_words(offer)]


def _stop_at_words(offer: dict[str, Any]) -> list[str]:
    if offer["stop"] != cm.TO_BOOK:
        return ["这一张只办到定名，开译前给出报价，要再次确认"] if offer["plan"] else []
    chosen = offer["chosen"]
    return [f"这一张办到成书：AI 注{'要' if chosen['AI 注'] else '不要'}，导读{'要' if chosen['导读'] else '不要'}，原注始终保留；"
            f"出版事务{'也译' if chosen['出版事务照译'] else '只留原页和中文题名'}；{'有缺口的地方照实标出，不再询问' if chosen['缺口照做'] else '有缺口的地方交书前问你'}",
            f"预计累计界 {offer['bound']:,}。读完全书会保存正式报价，下面几条都符合才自动开译，有一条不符合就停下：",
            *(f"  - {x}" for x in front_desk.CONDITIONS), front_desk.CARRIED]


def _quote_words(offer: dict[str, Any]) -> list[str]:
    lines = ["正式报价", f"中文书名：{offer['book_title']['text']}（{offer['book_title']['by']}定的）　作者：{offer['author']['text'] or '没有'}",
             f"授权范围：原书第 {'、'.join(map(str, offer['numbers']))} 页",
             "目录：", *([f"  {'　　' * t['level']}{t['segment_id']} 第 {t['page']} 页  {t['text']}（{t['source']}）{'　你定的' if t['by'] == '读者' else ''}{'　跟着那一部分收在书末' if t['aside'] else ''}"
                        for t in offer["toc"]] or ["  这本书没有题名"]),
             "译名表：", *([f"  {n['source']} → {n['translation']}{f'（{n_scope}）' if (n_scope := n['scope']) else ''}{'　你定的' if n['by'] == '读者' else ''}"
                          for n in offer["names"]] or ["  没有"]),
             "各部分：", *(f"  从 {p['first']} 起：{p['name']}（{p['use']}，第 {'、'.join(map(str, p['pages']))} 页）{'译' if p['translate'] else '不译，收在书末看原文'}"
                          for p in offer["parts"])]
    if offer["pending"]:
        lines.append(f"没抄出来的页：第 {'、'.join(map(str, offer['pending']))} 页。"
                     + {None: "照实标缺，成品里写明缺这几页；要另付费用重读请添上 --缺页 重读，完成后重新报价",
                        quote.KEEP_GAPS: "你选了照实标缺，成品里写明缺这几页",
                        quote.READ_AGAIN: "你选了重读：这一张只重读这几页并补定名，完成后重新报价，不开译"}[offer["gaps"]])
    if offer["not_asked"]:
        lines.append(f"没有选入范围的页：第 {'、'.join(map(str, offer['not_asked']))} 页，成品里写明")
    if offer["unproofread"]:
        lines.append(f"没对校的页：第 {'、'.join(map(str, offer['unproofread']))} 页")
    if offer["unchecked_boundaries"]:
        lines.append("没对校的页界：" + "、".join(f"第 {a} 页与第 {b} 页之间" for a, b in offer["unchecked_boundaries"]))
    if offer["open_questions"]:
        lines += ["原文里未解决的疑问（按现在的文字翻译，生成阅读版以后可以自己改）：",
                  *(f"  第 {'、'.join(map(str, q['pages']))} 页：{q['what']}（{q['why']}）" for q in offer["open_questions"])]
    options, money = offer["options"], pricing.money_of(offer["price"])
    for name, flag, without in ((quote.NOTES, "--不要注", "只通读检查译文，不写注"), (quote.GUIDE, "--不要导读", "书前不写导读")):
        cost = f"预计约 {money.words(options[name]['预计'])}，最高 {money.words(options[name]['最高'])}"
        lines.append(f"{name}：要，{cost}。不要请添上 {flag}" if options[name]["on"] else f"{name}：不要，{without}（要的话{cost}）")
    lines.append("没抄出来、没对校、没译成、没校完的地方：照实标在成品里，不再询问；要先询问请添上 --交书前问我" if options[quote.KEEP_MISSING]["on"]
                 else "有没办成的地方：交书前先询问")
    return [*lines, "原注照译照留，全书译稿都通读一遍", f"型号：{offer['model']}", *(plans.words(offer["plan"]) if offer["plan"] else ()), *_way_words(offer["plan"], offer.get("batch")), *_estimate_words(offer)]


def _plan_typed(plan: dict[str, Any]) -> list[str]:
    """派单写成命令：三样都写全。"""
    return ["--型号", plan["default"], "--更强型号", plan["second"] or NO_SECOND, "--工序型号",
            *([f"{k}={v}" for k, v in plan["processes"].items()] or [NO_PER]),
            *(["--缓存", CACHE_WORDS["on" if plan["cache"] else "off"]] if "cache" in plan else []),
            *(["--批处理", *(plan[batches.FIELD] or [NO_BATCH])] if batches.FIELD in plan else [])]


def _way_words(plan: dict[str, Any] | None, told: dict[str, Any] | None) -> list[str]:
    """办理方式那几句：现在选的是什么，哪几道不能走批处理，选了批处理的要占多少、等几次。"""
    if plan is None or told is None:
        return []
    names, why = told["chosen"], {}
    for x in told["steps"]:
        if not x["can"]:
            why.setdefault(x["why"], []).append(x["name"])
    if names is None:
        said = "办理方式：还没有选。即时办理发送以后随即返回；批处理办理约半价，以所填的批处理价为准，每一轮提交以后要等待，书稿和结果会在服务商处留存"
    elif not names:
        said = "办理方式：都即时办理"
    else:
        rest = [x["name"] for x in told["steps"] if x["name"] not in names]
        said = f"办理方式：{'、'.join(names)}走批处理" + (f"；{'、'.join(rest)}即时办理" if rest else "") + "。其余工序一律即时"
    return [said, *(f"  - {x}" for x in (told["outlook"] or {"words": []})["words"]), *(f"  - 不能走批处理的：{'、'.join(steps)}。{x}" for x, steps in why.items())]


def _cannot_words(offer: dict[str, Any]) -> list[str]:
    """还不能点头的：说为什么、怎样补上，不给能照抄的确认命令。"""
    why, unchosen = offer["why_not"], batches.unchosen(offer["plan"])
    said = [*(f"还不能确认：{x}。" for x in why), *([f"重新看报价，添上 --批处理 {NO_BATCH}，或者 --批处理 {ALL_BATCH}，或者在 --批处理 后面写明哪几道：{'、'.join(batches.names())}"] if unchosen else [])]
    return said if why == unchosen else [*said, "写明金额再看一遍（--金额 <累计最多花多少>），就是按现在的五档费率重新确认；--金额 不用 是解除"]


def _confirm_words(args: argparse.Namespace, offer: dict[str, Any]) -> list[str]:
    """把这次的参数都带上，照抄就能确认这一张。"""
    if offer.get("why_not"):
        return _cannot_words(offer)
    start, again = args.action == "开工单", []
    cap = pricing.money_of(offer["price"]).number(offer["cap_micros"])
    if start:
        chosen = ["--范围", _ranges(offer["pages"])] + (_plan_typed(offer["plan"]) if offer["plan"] else (
            ["--型号", args.model] if args.model else []) + (["--更强型号", args.second] if args.second else []))
        chosen += ["--办到", offer["stop"]] + (["--书名", args.title] if args.title is not None else [])
        chosen += [flag for flag, on in (("--不要注", not args.notes), ("--不要导读", not args.guide), ("--交书前问我", not args.keep_missing),
                                         ("--出版事务照译", args.front_matter)) if on]
    else:
        chosen = [x for flag, ids in (("--译", args.do), ("--不译", args.skip)) if ids for x in (flag, *ids)]
        chosen += [flag for flag, on in (("--不要注", not args.notes), ("--不要导读", not args.guide), ("--交书前问我", not args.keep_missing)) if on]
        chosen += _plan_typed(offer["plan"]) if offer["plan"] else []
        if offer["pending"] and offer["gaps"] is None:
            shown = [*(["--上限", cap] if args.cap is not None else []), *money_guard.argv(args.money), *chosen]
            again = ["没抄出来的页要另付费用重读的，先看另一张报价，请敲：", _command("报价", args.folder, "--缺页", quote.READ_AGAIN, *shown)]
        chosen += ["--缺页", offer["gaps"]] if offer["gaps"] else []
    return [*again, "照这一张办，请敲：", _command("确认开工" if start else "确认报价", args.folder, "--码", offer["token"], "--上限", cap, *money_guard.argv(args.money), *chosen)]


def unanswered_words(store: BookStore) -> str:
    return f"\n未收到有效响应的要逐件决定（批准补发或不再补发），看有哪几件请敲：\n{_command('没回音', Path(store.book_dir))}"


def _agree_words(store: BookStore) -> str:
    """书夹换了地方才有：确认就在这里办的那条命令。"""
    return f"\n确认原位置不再办理、在这里继续，请敲：\n{_command('认这里', Path(store.book_dir))}" if place.moved(store) else ""


def _ranges(pages: list[str]) -> str:
    """p1 p2 p3 p5 写成 1-3,5。"""
    out: list[list[int]] = []
    for n in (int(p[1:]) for p in pages):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


# --- 只读的小计算 ---


def _close(connector: Any) -> None:
    close = getattr(connector, "close", None)
    if close is not None:
        close()


def _delivered(store: BookStore) -> bool:
    return store.get_adopted_artifact(d.BOOK_ID, artifact_kind="draft_snapshot") is not None


def take_draft(store: BookStore) -> dict[str, Any]:
    """从读页取底本，只在这一处取；取到的由 translate_book 自己核。"""
    return read_snapshot(store)


def _request_state(store: BookStore) -> tuple[str | None, dict[str, Any] | None]:
    request = e_store.current_web_request(store)
    return e_store.web_request_state(store, request) if request is not None else (None, None)


def _asking(exc: e_publish.NeedsConfirmation, command: str) -> str:
    head = "清单已经变化，确认码不对" if str(exc).startswith("给的确认码") else "已办完，但有没办成的地方"
    items = [f"{name}：{'；'.join(e_publish._missing_words(rows))}" for name, rows in exc.missing.items() if rows]
    return "\n".join([f"{head}，没有生成阅读版。", *items, "确认照这样生成，请敲：", command])


def _unsettled(store: BookStore) -> dict[str, int]:
    """还没收清的发送，按哪一种分；已被补发替代的不算。"""
    rows = store.conn.execute(
        "SELECT outcome, COUNT(*) FROM send_attempts WHERE outcome IN ('in_flight', 'awaiting_batch', 'received_unprocessed') "
        "OR (outcome = 'uncertain' AND is_superseded = 0) GROUP BY outcome")
    return {r[0]: int(r[1]) for r in rows}


def may_make_while_halted(store: BookStore) -> bool:
    """停办期间只有明确落库的正文可以制作。"""
    return edition.pinned(store) is not None


def _where(store: BookStore) -> str:
    rows = store.conn.execute(
        f"SELECT order_id FROM work_orders WHERE status NOT IN ({','.join('?' * len(TERMINAL_ORDER_STATUSES))}) "
        "ORDER BY round_no, order_id LIMIT 5", tuple(TERMINAL_ORDER_STATUSES)).fetchall()
    return f"还没交代的派工单：{'、'.join(r[0] for r in rows)}。" if rows else ""


def check_ledger(store: BookStore, path: Path) -> None:
    """读者指出来的这一份是不是这本样书的收件记录；只看不写，对不上就说为什么。"""
    from .fake_book import LedgerMismatch, check_bound_ledger

    if Path(os.path.realpath(path)).is_relative_to(os.path.realpath(store.book_dir)):
        raise Halt(REFUSED, "收件记录要放在书文件夹外面，这一份没有接。")
    try:
        check_bound_ledger(store, path)
    except LedgerMismatch as exc:
        raise Halt(REFUSED, f"这一份没有接：{_plain(exc)}") from exc
    except (sqlite3.Error, OSError) as exc:
        raise Halt(REFUSED, "这一份打不开，没有接。") from exc


def _default_ledger_exists(book_id: str) -> bool:
    from .fake_book import default_ledger_path

    return Path(default_ledger_path(book_id)).is_file()


def _ledger_words(book_id: str) -> str:
    """停止不收收件记录的参数，只能说默认位置那一份。"""
    from .fake_book import default_ledger_path

    if _default_ledger_exists(book_id):
        return f"假模型的收件记录在书外面，同一台电脑上不用拷：{default_ledger_path(book_id)}"
    return "假模型的收件记录在书外面；开办时用 --收件记录 指过位置的，继续时照样带上。"


def _steps(store: BookStore, pages: int | None, config: FoundationConfig, sealed: dict[str, Any] | None = None,
           translated: bool = False) -> list[dict[str, Any]]:
    """每一步办了几件、派了几件、共几件（还算不出的为空）、没办成几件。"""
    counts: dict[int, dict[str, int]] = {}
    for r in store.conn.execute("SELECT CASE WHEN process_name = 'guide' THEN ? ELSE round_no END AS line, status, COUNT(*) AS n FROM work_orders "
                                "WHERE later_round IS NULL GROUP BY line, status", (n_state.SHOWN[n_state.INTRO],)):
        counts.setdefault(int(r["line"]), {})[r["status"]] = int(r["n"])
    looks = [number - number % 100 + d_phase.R_LOOK for number, *_ in store.conn.execute("SELECT DISTINCT later_round FROM work_orders WHERE later_round IS NOT NULL")]
    for r in store.conn.execute("SELECT later_round, CASE WHEN current_step > 1 THEN 'completed' ELSE status END AS now, COUNT(*) AS n FROM work_orders "
                                "WHERE later_round IS NOT NULL AND status != 'voided' GROUP BY later_round, now"):
        counts.setdefault(int(r["later_round"]) - int(r["later_round"]) % 100 + d_phase.R_LOOK, {})[r["now"]] = int(r["n"])
    staged = cm.current(store)
    phases = d_phase.phases(store) if pages is not None else []
    if staged is not None and phases and phases[0].kind == d_phase.WHOLE:
        phases = []  # 分阶段办的，还没开头一趟
    totals: dict[int, int] = {number: sum(counts[number].values()) for number in looks if number in counts}
    progress = d.adopted(store, "page_progress")
    for phase in phases:
        totals.update(_phase_totals(store, phase, progress))
        for number, got in counts.items():
            mine = number // 100 + 1 == phase.number and _of_reading(number)
            # 这一趟办完了，或者已经转入下一轮的，可据其全体派工单计总数
            if mine and (phase.result_version_id is not None or _round_rank(number) < max(map(_round_rank, counts))):
                totals.setdefault(number, sum(got.values()))
    for number in (d_phase.R_SCOUT, d_phase.R_TRY, d_phase.R_NAMING):
        if number in counts:
            totals[number] = sum(counts[number].values())
    if _delivered(store) and (staged is None or staged["stage"] == cm.TRANSLATING):
        draft = sealed or read_snapshot(store, e_state.sealed_version(store))
        totals[e_state.ROUNDS[e_state.TRANSLATE]] = len(plan_batches(draft, config, **e_state.batch_rules(store, draft)))
        for number in (n for n in counts if n in _AFTER_READING):
            totals.setdefault(number, sum(counts[number].values()))
        try:
            step = None if translated else e_state.next_step_of(store, draft)  # 译完了就没有要派的，不必再重放
            if step is not None and step.what == "派" and step.keys:
                number = e_state.ROUNDS[step.kind]
                totals[number] = sum(counts.get(number, {}).values()) + len(step.keys)
        except e_state.FactsBroken:
            pass  # 记录不符由 _missing_lines 另报
    for number in (n for n in counts if n in n_state.SHOWN.values()):
        counts[number].pop("voided", None)  # 没发过就作废另开的，不算办过
        totals[number] = sum(counts[number].values())  # 这四步都是一次派齐
    kinds = {p.number: p.kind for p in phases}
    out = []
    for number in sorted(counts.keys() | totals.keys(), key=_round_rank):
        got = counts.get(number, {})
        out.append({"name": _round_name(number, kinds), "sent": sum(got.values()),
                    "done": sum(got.get(s, 0) for s in TERMINAL_ORDER_STATUSES),
                    "failed": got.get("failed", 0), "total": totals.get(number)})
    return out


def _phase_totals(store: BookStore, phase: d_phase.Phase, progress: dict[str, Any]) -> dict[int, int]:
    """一趟读页里，派以前就知道件数的几步。前几趟办过的不重复算。"""
    order = d.page_ids(store)
    before = {p for past in d_phase.phases(store)[:phase.number - 1] for p in past.pages}
    seams = [(a, b) for a, b in zip(order, order[1:]) if {a, b} & set(phase.pages) and not {a, b} & before]
    totals = {phase.round_no(d_phase.R_SEAM): len(seams),
              phase.round_no(d_phase.R_COPY): len(phase.pages if phase.kind == d_phase.REREAD else set(phase.pages) - before)}
    if phase.kind == d_phase.WHOLE:
        read = [p["transcribe_state"] for p in progress.values()]
        if len(read) == len(order) and all(state in ("办完", "没办成") for state in read):  # 照录都有了交代，才知道对校共几页
            totals[phase.check_round(d_phase.CHECKED)] = read.count("办完")
    elif phase.proof_pages is not None:
        totals[phase.check_round(phase.cycle(d_phase.CHECKED))] = len(phase.proof_pages)
    return {k: n for k, n in totals.items() if n or phase.kind == d_phase.WHOLE}


def _of_reading(number: int) -> bool:
    """这个轮号是不是分趟读页的。识书、试译、定名是 31、36、41；初译是 11 到 16，再往后的（归并、通读、注释、改书）都在 50 以上。"""
    step = number % 100
    return step <= 10 or 20 < step < d_phase.R_SCOUT


def _round_rank(number: int) -> tuple[int, float]:
    """照办事的先后排：识书、各趟读页（通书排在照录后复看以后）、定名、翻译到通读，再往后的（注释导读、改书）照轮号。"""
    step = number % 100
    if number == d_phase.R_SCOUT:
        return (0, 0)
    if number == d_phase.R_TRY:
        return (1, 99)
    if number == d_phase.R_NAMING:
        return (900, 0)
    if not _of_reading(number):
        line = list(e_state.ROUNDS.values())
        return (999, line.index(number) if number in line else number)
    return (number // 100 + 1, d_phase.R_SEAM + 0.5 if step == d_phase.R_LOOK else 4 + (step - 20) / 10 if step > 20 else step)


def _round_name(number: int, kinds: dict[int, str]) -> str:
    step, kind = number % 100, kinds.get(number // 100 + 1, d_phase.WHOLE)
    name = STEP_NAMES.get(step, f"第 {number} 轮")
    if not _of_reading(number) or kind == d_phase.WHOLE:
        return name
    return f"{kind}·{name}"


def _step_words(step: dict[str, Any]) -> str:
    words = (f"办了 {step['done']} 件，共 {step['total']} 件" if step["total"] is not None
             else f"办了 {step['done']} 件，已派 {step['sent']} 件，总数待定")
    return f"  {step['name']}：{words}" + (f"（其中没办成 {step['failed']} 件）" if step["failed"] else "")


def _unread_words(store: BookStore) -> str:
    lost = [n for n, c in d.adopted(store, "page_progress").items() if c["page_content_kind"] == "挂账"]
    return f"没抄出来：原书第 {'、'.join(x.lstrip('p') for x in lost)} 页" if lost else "读页还没办完，办完才列得全" \
        if not _delivered(store) else "没有"


def _missing_lines(store: BookStore, seen: dict[str, Any] | None = None) -> tuple[list[str], bool, int]:
    """四种没办成的；译文落定没有；记录对不对得上。

    seen 是给 book_status 接着用的：读到的封存底本、译文那几轮是不是都办完了、现在这一版书，省得各处再读一遍。
    """
    seen = {} if seen is None else seen
    sealed = e_state.sealed_version(store)
    if not _delivered(store):
        return [f"没办成的：{_unread_words(store)}"], False, OK
    snapshot = seen["sealed"] = read_snapshot(store, sealed)
    settled, code, tail = False, OK, []
    try:
        now = seen["now"] = edition.current(store, snapshot=snapshot)
        snapshot, states, settled = now.snapshot, now.states, now.scope == e_store.WHOLE  # 附项没办齐，四种没办成的也列得全了
        seen["translated"] = True
    except (e_state.NotSettled, e_state.FactsBroken) as exc:
        # 译文没落定时只列得出读页那两种：先当各段都没有毛病
        states = {s["segment_id"]: e_state.SegmentState(e_state.DONE, None, (), ()) for s in snapshot["segments"]}
        if isinstance(exc, e_state.FactsBroken):
            tail, code = [f"  记录对不上：{_plain(exc)}"], BROKEN
        else:
            tail = ["  没译成、没校完：翻译还没办完，办完才列得出"]
    missing = seen["gaps"] = e_state.missing_items(store, snapshot, states)
    lines = [f"  {name}：{'；'.join(e_publish._missing_words(rows))}" for name, rows in missing.items() if rows]
    if settled and not lines:
        return ["没办成的：没有"], True, code
    if not lines and not tail:
        return ["没办成的：没有"], False, code
    return ["没办成的：", *lines, *tail], settled, code


def _new_names(store: BookStore) -> list[dict[str, str]]:
    """译者照译以后报来、还没有归并进译名表的名字。照旧报价办的书不归并，一直列在这里。"""
    known = {(n["source"], n["translation"]) for n in (quote.table(store) or {"names": []})["names"]}
    done = set(store.list_adopted_artifacts(artifact_kind="name_merge"))
    asked = {(u["payload"]["source"], u["payload"]["translation"]) for (units,) in store.conn.execute(
        "SELECT target_units_json FROM work_orders WHERE process_name = 'name_merge'")
        for u in json.loads(units) if u["unit_id"] in done}
    found = {(n["source"], n["translation"]) for rec in store.list_adopted_artifacts(artifact_kind="translation").values()
             for n in rec.content["new_names"]}
    if cm.late_choices(store) is None:
        found = {x for x in found if x[0] not in {source for source, _ in known}}
    return [{"source": a, "translation": b} for a, b in sorted(found - known - asked)]


def _confirm_code(store: BookStore, now: edition.Edition | None = None) -> str | None:
    """译文都落定以后，有缺项的，照现在这份清单出网页要带的确认码；没有缺项、早已照这样出过的交回空。"""
    return e_publish.to_confirm(store, now or edition.current(store))


def _web_facts(store: BookStore, now: edition.Edition | None = None) -> dict[str, Any]:
    """出过哪几版、现在用哪一版。now 是调用的人刚取的这一版书，给了才看得出附项办齐以后还没有跟着出。"""
    records = d.adopted(store, "web_version")
    published = sorted((r["web_version"] for r in records.values() if r["state"] == e_store.REQUEST_PUBLISHED),
                       key=lambda name: int(name[1:]))
    entry = None
    if published:
        latest = e_store.current_version(store, [records[v] for v in published])
        if latest is not None:
            entry = e_store.web_dir(store) / latest / e_publish.WEB_ENTRY_FILE
    return {
        "published": published, "entry": entry, "entry_exists": entry is not None and entry.is_file(),
        "current": None if entry is None else entry.parent.name,  # 现在这份书稿是哪一版；恢复出来的旧版号再新也不算
        "unfinished": _request_state(store)[0] in (e_store.REQUEST_UNFINISHED, e_store.REQUEST_PREPARED),
        "behind": r_state.waiting(store) or (now is not None and e_publish.behind(store, now)),
        "scope": None if entry is None else e_store.scope_of(store, records[entry.parent.name]["production_id"]),
    }


def _web_lines(web: dict[str, Any]) -> list[str]:
    lines = ["网页：还没有出"]
    if web["published"]:
        lines = [f"网页：最新一版 {web['current']}{'（先读的正文）' if web['scope'] == e_store.TEXT_ONLY else ''}，{web['entry']}"
                 + ("" if web["entry_exists"] else "（文件不见了，敲继续可以重做）")]
    if web["unfinished"]:
        lines.append("  有一版做到一半，敲继续接着做")
    elif web["behind"]:
        lines.append("  书后来改过，这一版还是改以前的；敲重制出新的一版")
    if web["published"] and (stuck := web.get("stuck")):
        lines.append(f"  查错牵连的单子 {'、'.join(stuck)} 点过头还没有收清，敲继续接着办，或者敲放弃")
    return lines


def run_facts(store: BookStore) -> dict[str, Any]:
    """停没停、在没在办、等不等读者看单子：几句查询就有的那几样。书架外壳只靠它认得出大多数闲着和在办的书。

    stage 只有读页这几段（分阶段办、还没准许翻译）才有，别的为空，要 book_status 现算。
    """
    meta, staged = store.get_book_meta(), cm.current(store)
    stage = None if staged is None or staged["stage"] == cm.TRANSLATING else front_desk.step(store)
    retry_waiting = int(store.conn.execute(
        "SELECT COUNT(*) FROM work_orders WHERE status = 'pending' AND not_accepted_next_retry_at IS NOT NULL"
    ).fetchone()[0])
    retry_reason = ""
    if retry_waiting:
        row = store.conn.execute(
            "SELECT error_detail FROM send_attempts WHERE outcome = 'not_accepted' AND error_detail IS NOT NULL "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        retry_reason = row[0] if row else ""
    return {"run_state": meta["run_state"], "stop_reason": meta["stop_reason"],
            "working": ProcessSessionLock.is_token_alive(store.locks_dir, WRITER_LOCK),
            "staged": staged is not None, "stage": stage, "your_turn": stage in (front_desk.WAIT_START, front_desk.WAIT_QUOTE),
            "retry_waiting": retry_waiting, "retry_reason": retry_reason, "away": _unsettled(store).get("awaiting_batch", 0)}


def book_status(store: BookStore, ledger: Path | None, config: FoundationConfig) -> dict[str, Any]:
    """这本书此刻的样子，全部现算。命令行的“进度”和工作台都从这一份取，只各自换说法。"""
    meta, summary = store.get_book_meta(), store.recompute_summary()
    manifest = store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest")
    pages = manifest.content["page_count"] if manifest is not None else None
    run = run_facts(store)
    staged, stage = run["staged"], run["stage"]
    seen: dict[str, Any] = {}
    if stage is None:
        missing, settled, code = _missing_lines(store, seen)
    else:
        missing, settled, code = [f"没办成的：{_unread_words(store)}"], False, OK
    web = _web_facts(store, seen.get("now"))
    noting = not settled and seen.get("translated", False)
    # 另一头正在对数定稿的那几秒还做不出来：等凭据记下了才说能读，免得一点就被退回
    at_hand = bool(web["published"]) or edition.pinned(store) is not None or not ProcessSessionLock.is_token_alive(store.locks_dir, WRITER_LOCK)

    waiting = _unsettled(store)
    sent = summary["total_attempts"] - summary["released_attempts"]
    unconfirmed = waiting.pop("in_flight", 0)
    sent -= unconfirmed
    if unconfirmed and ledger is not None and ledger.is_file():
        # 占额落库在实发之前。只以书外实收为准，不通过连接发查询。
        pending = {r[0] for r in store.conn.execute("SELECT attempt_id FROM send_attempts WHERE outcome='in_flight'")}
        try:
            with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                accepted = {r[0] for r in conn.execute("SELECT attempt_id FROM fake_received_requests WHERE accepted=1")}
            confirmed = len(pending & accepted)
            sent += confirmed
            unconfirmed -= confirmed
            waiting["in_flight"] = confirmed
        except sqlite3.Error:
            pass  # 外账忙或不可用时如实显示待核数，不臆测已发
    return {
        "format": sources.format_of(store), "book_id": meta["book_id"], "title": meta["title"], "connector": meta["selected_connector_name"], "model": meta["selected_model"],
        **run,
        "stage": stage or ("出原页图" if pages is None else "读页" if not _delivered(store) else "作注和导读" if noting else "翻译" if not settled
                  else "出网页" if not web["published"] or web["scope"] == e_store.TEXT_ONLY else "办完了"),
        "pages": pages, "images": sum(o.original_id.startswith("page_img_") for o in store.list_originals()),
        "steps": _steps(store, pages, config, seen.get("sealed"), seen.get("translated", False)),
        "reissue_asked": len(unanswered.prompts(store.conn)), "reissue_kept": len(unanswered.kept(store.conn)), "moved": place.words(store),
        "sent": sent, "unconfirmed": unconfirmed, "waiting": {k: n for k, n in waiting.items() if n},
        "quota_waiting": api_pace.waiting_count(store), "batches": batches.facts(store),
        "money": {k: summary[k] for k in ("committed_micros", "settled_micros", "estimated_settled_micros",
                                          "reserved_micros", "uncertain_charged_micros",
                                          "budget_limit_micros", "remaining_micros")},
        "edition": seen.get("now"),  # 这一版书本身，给还要用它的人，不再整本重放
        "missing": missing, "gaps": seen.get("gaps"), "settled": settled, "code": code, "web": web, "new_names": _new_names(store) if staged else [],
        "new_names_note": "" if not staged else "还没有归并；这一轮译完一起定，再写进译名表" if cm.late_choices(store) and not settled
        else "归并没有办成，译文照各处译者译的" if cm.late_choices(store) else "译名表里没有；这本书照先前的报价办，不归并",
        "confirm": _confirm_code(store, seen.get("now")) if settled else None, **_readable_facts(store, seen.get("now") if at_hand else None, web), "stuck": r_review.stuck(store) if web["published"] else [],
    }


def _readable_facts(store: BookStore, now: edition.Edition | None, web: dict[str, Any]) -> dict[str, Any]:
    """正文能不能读、读得到的是哪一版、差哪几样附项。version 是照现在这份书出的那一版；还没有做的为空，要读就现做。"""
    if now is None:
        return {"readable": {"ready": False, "version": None, "scope": None, "entry_exists": False, "confirm": None, "words": ""}, "lacking": []}
    version = None if web["behind"] else web["current"]
    return {"readable": {"ready": True, "version": version, "scope": web["scope"] if version else now.scope,
                         "entry_exists": bool(version) and web["entry_exists"],
                         "confirm": None if version and web["entry_exists"] else e_publish.to_confirm(store, now),
                         "words": edition.reading_words(store) if now.scope == e_store.TEXT_ONLY else ""},
            "lacking": list(now.lacking)}


def _state_words(status: dict[str, Any]) -> str:
    if status["stage"] == front_desk.HOLD and status["run_state"] == "running":
        return "先收着，还没有委托，什么都没有发过"
    if status["run_state"] == "running":
        if status.get("retry_waiting"):
            why = status.get("retry_reason") or "对方暂未受理"
            return f"正在等待重试（{why}）"
        away = status.get("away")
        return "正在办" if status["working"] else "等着你看单子" if status["your_turn"] else \
            f"没有停；有 {away} 项交给了批处理，等待取回，点继续可以取回" if away else "没有停止，但现在没有在办理"
    return (f"{'停着' if status['run_state'] == 'stopped' else '暂停着'}，原因：{_stop_words(status['stop_reason'])}"
            + ("；办理的窗口还在收尾" if status["working"] else ""))


def _sent_words(status: dict[str, Any]) -> str:
    parts = [f"{words} {status['waiting'][key]} 件" for key, words in (
        ("in_flight", "在途"), ("awaiting_batch", "交给批处理、等取回"), ("received_unprocessed", "回件存下还没处理"), ("uncertain", "结果不明"))
        if status["waiting"].get(key)]
    if status.get("retry_waiting"):
        why = status.get("retry_reason") or "未受理"
        parts.append(f"等待重发 {status['retry_waiting']} 件（{why}）")
    if status["unconfirmed"] and pricing.is_real(status["connector"]):
        parts.append(f"另有 {status['unconfirmed']} 件已经占额，" + ("正在发或者等回件" if status["working"] else "发到一半断了，接着办时照结果不明核"))
        if status["working"] and status.get("quota_waiting"):
            parts.append(f"其中 {status['quota_waiting']} 件在等对方的每分钟额度，还没发")
    elif status["unconfirmed"]:
        parts.append(f"另有 {status['unconfirmed']} 件已占额、发出与否待核（可用 --收件记录 指定外账）")
    return f"发出 {status['sent']} 次" + (f"，其中{'、'.join(parts)}" if parts else "，都收清了" if status["sent"] else "")


def _money_words(status: dict[str, Any]) -> str:
    money, real = status["money"], pricing.is_real(status["connector"])
    words = pricing.money_named(status["connector"]).words
    said = [f"已结清 {words(money['settled_micros'])}"]
    if money.get("estimated_settled_micros"):
        said.append(f"其中待核（按最高记）{words(money['estimated_settled_micros'])}")
    said += [f"{name} {words(money[key])}" for key, name in (
        ("reserved_micros", "占着"), ("uncertain_charged_micros", "结果不明先记")) if money[key]]
    if real:
        said.append(f"上限 {words(money['budget_limit_micros'])}，还能用 {words(money['remaining_micros'])}")
    kind = "模拟单位，不是真钱" if not real else "按各家响应报告的用量记录，费用以各家账单为准" if status["connector"] == pricing.API \
        else "按响应的用量推算，不是实际扣费"
    return f"{words(money['committed_micros'])}（{'，'.join(said)}；{kind}）"


def _away_lines(store: BookStore) -> list[str]:
    """还没取回的批，一批一行；整批等读者定的，连命令一起说。取回了的在“批处理”那条命令里看得到。"""
    from . import app_batch

    folder = Path(store.book_dir)
    away = [b for b in app_batch.view(store)["batches"] if b["state"] != "fetched"]
    return [*(f"批处理：{app_batch.batch_words(b)}" for b in away), *([f"立即查询请敲：\n{_command('取回', folder)}"] if away else []), *app_batch.settle_lines(store, folder)]


def _progress_lines(store: BookStore, ledger: Path | None, config: FoundationConfig) -> tuple[list[str], int]:
    status = book_status(store, ledger, config)
    folder, pages, images = Path(store.book_dir), status["pages"], status["images"]
    lines = [
        f"《{status['title']}》：{_state_words(status)}",
        f"办到哪一步：{status['stage']}",
        f"页：共 {pages} 页，原页图出了 {images} 张" if pages is not None else f"页：页单还没列好，原页图出了 {images} 张",
        *map(_step_words, status["steps"]),
        f"收发：{_sent_words(status)}",
        *_away_lines(store),
        f"账上：{_money_words(status)}",
        *status["missing"],
        *([status["readable"]["words"]] if status["readable"]["words"] else [f"附项还缺：{'；'.join(x['words'] for x in status['lacking'])}"] if status["lacking"] else []),
        *_web_lines(status["web"]),
    ]
    if status["new_names"]:
        lines.append(f"译者新报的名字（{status['new_names_note']}）：" + "、".join(f"{n['source']} → {n['translation']}" for n in status["new_names"]))
    if status["reissue_asked"]:
        lines.append(f"有 {status['reissue_asked']} 件等你决定。" + unanswered_words(store).strip())
    if status["reissue_kept"]:
        lines.append(f"有 {status['reissue_kept']} 件未收到有效响应的已暂留，预留保留。" + (unanswered_words(store).strip() if not status["reissue_asked"] else ""))
    if status["your_turn"] and not status["working"] and status["run_state"] == "running":
        lines.append(f"看报价请敲：\n{_command('开工单' if status['stage'] == front_desk.WAIT_START else '报价', folder)}")
    elif not status["working"] and (status["run_state"] != "running" or not status["web"]["published"]):
        lines.append(f"接着办请敲：\n{_command('继续', folder)}")
        if status["sent"] and ledger is not None and not _default_ledger_exists(status["book_id"]):
            lines.append("（开办时用 --收件记录 指过别处的，继续时照样带上。）")
    return lines, status["code"]


# --- 单独可调的导入 ---


def import_pdf(pdf: Path, folder: Path, *, title: str, ledger: Path | None = None,
               seams: Seams | None = None) -> dict[str, Any]:
    """建书、存原件、出页图，到应办页单为止，不派活；交回应办页单。前置检查和建法就是开办那一套。"""
    seams = seams or Seams()
    folder = Path(os.path.abspath(folder))
    with _App(seams, sys.stdout).create(Path(pdf), folder, title, ledger):
        pass
    with _writing(folder) as store:
        name = next(o.filename for o in store.list_originals() if o.original_id == ORIGINAL_ID)
        return build_page_images(store, original_id=ORIGINAL_ID, pdf_bytes=store.read_original_bytes(ORIGINAL_ID),
                                 filename=name, fault_hook=seams.fault_hook)


# --- 入口 ---


def hold_piped(line: str) -> None:
    """工作台递来的一行：钥匙名 → 钥匙。几条连接的一起递，只留在这个进程的内存里。"""
    try:
        given = json.loads(line)
    except ValueError:
        raise credentials.KeyProblem("连接资料格式不正确") from None
    if not isinstance(given, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in given.items()):
        raise credentials.KeyProblem("连接资料格式不正确")
    for name, text in given.items():
        credentials.hold(name, credentials.check(text, name))


def main(argv: list[str] | None = None, *, seams: Seams | None = None, out: Any = None) -> int:
    """办一个动作，交回退出码。"""
    if out is None:
        out = sys.stdout
        if hasattr(out, "reconfigure"):
            out.reconfigure(errors="replace")  # 控制台编码写不出的字不许把命令弄断
    app = _App(seams or Seams(), out)
    args = start = None
    handed = os.environ.pop(START_STOPS, "")
    outer = _START.set(None)
    try:
        argv = list(sys.argv[1:] if argv is None else argv)
        if credentials.PIPE_FLAG in argv:  # 工作台起的命令：钥匙从管道进来，只留在这个进程的内存里
            argv.remove(credentials.PIPE_FLAG)
            try:
                hold_piped(sys.stdin.readline(20_000))
            except credentials.KeyProblem as exc:
                raise Halt(REFUSED, f"{exc}。") from None
        args = _parse(argv)
        if _sends(args):  # 抢书锁以前先亮明：从这里起叫停的，都算停在它后面
            start = Start(args.folder, int(handed) if re.fullmatch("[0-9]{1,18}", handed) else None, listed=getattr(args, "listed", None) is not None)
            args.stops = start.stops
            _START.set(start)
        action = {"开办": app.start, "继续": app.resume, "停止": app.stop, "进度": app.progress, "网页": app.make_page,
                  "工作台": app.workbench, "委托": app.engage, "开工单": app.look_at, "报价": app.look_at,
                  "确认开工": app.confirm, "确认报价": app.confirm, "改名": app.rename, "换服务": app.change_service, "确认换服务": app.change_service}
        if args.action not in action:
            return next(m for m in more() if args.action in m.ACTIONS).ACTIONS[args.action](app, args)
        return action[args.action](args)
    except Halt as exc:
        app.say(str(exc))
        if os.environ.get(FOR_DESK) and (why := why_halted(exc)):
            app.say(WHY_LINE + why)
        return exc.code
    except KeyboardInterrupt:
        has_book = getattr(args, "folder", None) is not None and (args.folder / BookStore.DB_FILENAME).exists()
        app.say(f"已中断。接着办请敲：\n{_command('继续', args.folder)}" if has_book else "已中断，没有建书。")
        return HALTED
    except Exception as exc:  # noqa: BLE001 - 不甩英文堆栈
        has_book = getattr(args, "folder", None) is not None and (args.folder / BookStore.DB_FILENAME).exists()
        tail = f"已停下，已完成的都保留。问题解决以后请敲：\n{_command('继续', args.folder)}" if has_book else "没有办成。"
        app.say(f"{_plain(exc)}{tail}")
        return BROKEN
    finally:
        _START.reset(outer)
        if start is not None:
            start.close()
