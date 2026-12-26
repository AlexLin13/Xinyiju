"""本机工作台：一个只在这台电脑上开的网页，做的事就是替读者敲 scripts/book.py 那几条命令。

- 办书的动作一律另起进程去敲现成的命令，不在这里另写一套；进度取命令层同一份 book_status。
  所以关掉工作台不会停办，重开以后从书夹里的事实接着看，两个入口看到的版本和账也是同一份。
- 只听回环地址，端口由系统现给。打开时网址里带一次性的钥匙，换成只给本页用的凭证；别的网页既读不到也按不动。
- 网页只能点名书架里的书、书里的第几页，和登记过的样书，不收路径，也不收命令。
"""

from __future__ import annotations

import hmac
import itertools
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import book_app, bookshelf
from .d_deliver import open_page, read_snapshot
from . import about, apart, app_annex, app_connect, app_ledger, cache_policy, connections, credentials, e_publish, e_state, e_store, front_desk, model_advice, money_guard, page_images, pricing, quote, r_review, tryout, unanswered
from . import plan as plans
from .fake_answers import load_answers
from .fake_book import default_ledger_path
from .pick import pick
from .ports import LoopbackServer, NoPort
from .storage import BookStore

_HERE = Path(__file__).parent
SCRIPTS = ("workbench.js", *(f"workbench_{x}.js" for x in ("base", "draft", "money", "shelf", "open", "trial", "deal", "work", "book", "revise", "fault", "takeaway", "help", "about")))  # 进门的一份，后面一屏一份
PAGES = {"/": ("workbench.html", "text/html"),  # 网页自己的几个文件，别的一概不送；look.css 和阅读页共用
         **{f"/{name}": (name, "text/css") for name in ("look.css", "workbench.css")},
         **{f"/{name}": (name, "text/javascript") for name in SCRIPTS}}
MAX_BODY = 64 * 1024
_EXTERNAL_LEDGER = ("找不到这本样书的收件记录，先不能接着办。开办时用 --收件记录 放到别处的，请点“指定收件记录”选那一份；"
                    "也可以用原命令带同一个 --收件记录 继续。不会另建一份空的顶替。")
# 停在哪一步，页面摆哪一张单子
_SHEETS = {front_desk.HOLD: "first", front_desk.WAIT_START: "start", front_desk.WAIT_QUOTE: "quote"}
_NAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICE = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?")


class Refused(Exception):
    """这个请求不办；话是说给读者听的。"""

    def __init__(self, words: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        self.status = status
        super().__init__(words)


def open_external(url: str) -> None:
    """隔离试用只能走桌面外壳给的独立入口。"""
    if os.environ.get("BONFIRE_ROOT"):
        raise Refused("模拟运行不调用系统浏览器，请在工作台内阅读，或用窗口的独立浏览器入口。")
    webbrowser.open(url)


class OtherBook(Refused):
    """页面拿着的书号和这个位置现在的书对不上。页面见了就把手上这本清空，重新取。"""

    def __init__(self) -> None:
        super().__init__("这已经不是你刚才看的那本书了，请回书架重新打开。", HTTPStatus.CONFLICT)


# --- 书架 ---


class Shelf:
    """一个文件夹，里面一本书一个子文件夹，每次照实列；别处的书由读者打开过、登记了才算在内（见 bookshelf）。

    known 是说这个书架本来就有：后来打不开了要说出来，不能当成一个空的新架。problem 是连书架在哪里都说不清的时候写的原因。
    """

    def __init__(self, root: Path, *, known: bool = False, problem: str = "") -> None:
        self.root = root.resolve()
        self.known, self.problem = known or self.root.is_dir(), problem
        # 用过的别的书架，换回来不用再找：{"path","left","when"}，left 是离开时手上还有事没了的几本
        self.others: list[dict[str, Any]] = []
        self._writable: bool | None = None
        self.register = bookshelf.Register(self.root)
        self.library = self.root / bookshelf.LIBRARY

    def why_shut(self) -> str:
        """这个书架为什么打不开；打得开的、还没建过的交回空。"""
        if self.problem:
            return self.problem
        self.known = self.known or self.root.is_dir()
        return bookshelf.why_shut(self.root) if self.known else ""

    def read_only(self) -> bool:
        if self._writable is None:
            self._writable = not self.known or bookshelf.can_write(self.root)
        return not self._writable

    def names(self) -> list[str]:
        return list(self.register.places())

    def book(self, name: Any, book_id: Any = None) -> Path:
        """只认列着的那几本，不拼路径。

        请求带着书号的要对得上：旧页面拿着别的书的号，或者文件夹里换了一本，都不办。别处的书一律照登记时的书号核。
        """
        folder = self.register.places().get(name) if isinstance(name, str) else None
        if folder is None:
            raise Refused("书架上没有这本书。", HTTPStatus.NOT_FOUND)
        wanted = [x for x in (book_id, self.register.known_id(name)) if x is not None]
        if wanted and any(x != bookshelf.book_id_of(folder) for x in wanted):
            raise OtherBook()
        return folder

    def place_for(self, name: Any) -> Path:
        """给新书起的文件夹名；只许是书架下面的一层。"""
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > 60 or name[0] == "." or name[-1] == "." or _NAME_BAD.search(name) or _DEVICE.fullmatch(name):
            raise Refused('文件夹名不能空着，也不能带 \\ / : * ? " < > | 这些字符。')
        if name in bookshelf.RESERVED:
            raise Refused(f"“{name}”是书架自己要用的名字，换一个。")
        place = self.root / name
        if not bookshelf._itself(place):
            raise Refused("新书文件夹必须直接放在书架里。")
        return place


def samples() -> dict[str, dict[str, Any]]:
    """能办的样书：只有备好了模拟回件的。号 → 名字、几页、PDF 或样书名、能不能一路快捷演示。"""
    index = json.loads((book_app.CATALOG_DIR / "index.json").read_text(encoding="utf-8"))
    quick = {entry["sha256"]: (book_app.CATALOG_DIR / entry["路径"]).resolve() for entry in index["认可的PDF"]}
    return {f"s{n}": {"name": book.name, "pages": len(book.data["照录"]), "source": str(quick.get(sha, book.name)), "quick": sha in quick}
            for n, (sha, book) in enumerate(load_answers(book_app.ANSWERS_DIR).items(), start=1) if not book.only_resume}


# --- 替读者敲命令 ---


_MAKES = ("委托", "开办", "先收着")  # 会新建一本书的几条命令


class Job:
    """一条正在跑或者刚跑完的命令。工作台关了它照样跑完。

    secrets 是工作台内存里的钥匙（钥匙名 → 钥匙）：只从标准输入的管道递过去，命令行、环境变量、文件里都没有。
    start 是工作台替它先拿着的待启动锁，命令完了就放开；stops_before 是点下去时书停过几次，会发件的命令才有。
    id 由工作台排号，一次开程序内不重；why 是命令自己报的停在哪一种，见 book_app.why_halted。
    """

    id = 0
    stops_before: int | None = None

    def __init__(self, action: str, argv: list[str], secrets: dict[str, credentials.Secret] | None = None, *, start: book_app.Start | None = None) -> None:
        self.action = action
        self._output = tempfile.TemporaryFile()
        if os.name == "nt":  # 自己一个看不见的控制台：关掉工作台的窗口，不会连它一起关
            apart: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            apart = {"start_new_session": True}
        self.process = subprocess.Popen(
            [sys.executable, str(book_app.REPO_ROOT / "scripts" / "book.py"), *argv, *([credentials.PIPE_FLAG] if secrets else [])],
            stdin=subprocess.PIPE if secrets else subprocess.DEVNULL,
            stdout=self._output, stderr=subprocess.STDOUT, cwd=book_app.REPO_ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", book_app.FOR_DESK: "1",
                 book_app.START_STOPS: "" if start is None else str(start.stops)}, **apart)
        if start is not None:
            threading.Thread(target=lambda: (self.process.wait(), start.close()), name=f"start-{self.process.pid}", daemon=True).start()
        if secrets:
            try:
                with self.process.stdin as pipe:
                    pipe.write(json.dumps({k: v.reveal() for k, v in secrets.items()}).encode("ascii") + b"\n")
            except OSError:
                pass  # 命令刚起来就退了，它自己会说为什么
        self._said: str | None = None
        self.why = ""

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def facts(self) -> dict[str, Any]:
        # 两边共用一个读写位置，没跑完不去读，免得把它正写的话弄乱
        if not self.running and self._said is None:
            self._output.seek(0)
            said, self.why = _split_why(self._output.read().decode("utf-8", "replace"))
            self._said = _without_commands(said)
            self._output.close()
        return {"id": self.id, "action": self.action, "running": self.running, "code": self.process.returncode, "said": self._said or "", "why": self.why}


def _split_why(text: str) -> tuple[str, str]:
    """命令说的话，和它在最后一行另报的停在哪一种；没有报的是空串。只认最后一行，书里的字冒充不了。"""
    *lines, last = text.rstrip().splitlines() or [""]
    return ("\n".join(lines), last[len(book_app.WHY_LINE):]) if last in (f"{book_app.WHY_LINE}{w}" for w in ("list", "gaps")) else (text, "")


class Desk:
    """工作台能做的事。不认得网页，测试直接调。"""

    def __init__(self, shelf: Shelf, *, remember: bool = False) -> None:
        self.remember_shelf = remember
        self.first = False  # 这套设置还没有记过书架：书房里要说清现在放在哪里
        self.shelf = shelf
        self.jobs: dict[str, list[Job]] = {}  # 书 → 命令，后来的在后
        # 下面三样只在内存里，网页看不到路径：正开着的本机小窗、点选好的 PDF、样书另放的收件记录
        self.window: Any = None  # 本机小窗
        self.picked: dict[str, Any] | None = None
        self.unread: dict[str, Any] | None = None  # 两种编码都读得通、等读者选读法的 TXT；有它的时候没有 picked
        self.ledgers: dict[str, Path] = {}
        self._covers: dict[tuple[str, str], bytes | None] = {}  # 书号、图的校验值 → 书目里的小图
        self._numbers = itertools.count(1)  # 命令排号
        self._still_good: dict[str, tuple[Any, ...]] = {}  # 书号 → 上次核过签的资料都还作数时，照的是哪几样
        self._lock = threading.RLock()
        self.opening_epoch = 0  # 只有这次点选、这个工作台可消费

    # --- 看 ---

    def overview(self) -> dict[str, Any]:
        shelf, shut = self.shelf, self.shelf.why_shut()
        names = [] if shut else shelf.names()
        with self._lock:
            # 正在建、或者没建成的；书已经在的不算（可能搬走了、从列表里拿掉了）
            opening = [n for n, jobs in self.jobs.items() if n not in names and any(_making(j) for j in jobs)
                       and not bookshelf.is_book(shelf.root / n)]
        usual = _usual_shelf()
        return {"shelf": "" if shelf.problem else str(shelf.root), "shelf_name": _called(shelf.root), "books": names, "opening": opening,
                "reselect": bool(shut), "why_shut": shut, "made": shelf.known, "read_only": not shut and shelf.read_only(),
                "first": self.first, "apart": apart.place(),
                "usual": None if usual is None or usual == shelf.root else {"name": _called(usual), "place": str(usual)},
                "recent": [{"number": n, "name": _called(x["path"]), "place": str(x["path"]), "left": x["left"], "when": x["when"]}
                           for n, x in enumerate(shelf.others)],
                "samples": [{"id": k, **{f: v[f] for f in ("name", "pages", "quick")}} for k, v in samples().items()],
                "trial_pages": front_desk.DEFAULT_TRIAL_PAGES}

    def look(self, name: Any, book_id: Any = None) -> dict[str, Any]:
        """一本书此刻的样子，和命令行的“进度”是同一份事实。"""
        with self._lock:
            ran = list(self.jobs.get(name, [])) if isinstance(name, str) else []
            jobs = [{"id": getattr(j, "id", 0), "why": "", **j.facts()} for j in ran]
        if jobs and name not in self.shelf.names():
            return {"name": name, "jobs": jobs, "exists": False}
        folder = self.shelf.book(name, book_id)
        with book_app.reading(folder) as store:
            ledger, money = self._ledger(name, store), pricing.money(store)
            status = book_app.book_status(store, ledger, book_app.DEFAULT_CONFIG)
            external_ledger = _missing_ledger(store, ledger)
            # 改书的单子点过头、断在半路的：不收清，后面的都问不了
            stuck = [{"case": c["case"], "kind": c["kind"], "spent": c["spent_micros"] / money.per} for c in r_review.cases(store)
                     if c["case"] in status["stuck"]] if status["stuck"] else []
            plan = plans.current(store)
            at_once = book_app.cm.at_once(store) or (book_app.DEFAULT_CONFIG.max_in_flight_orders if money.real else 1)
            state, record = book_app._request_state(store)
            half = record["web_version"] if state == e_store.REQUEST_PREPARED else None  # 发布到一半的那一版
            pulse = _pulse(store)
            left, tried = app_annex.left(store, status), tryout.state(store) if status["stage"] == front_desk.WAIT_START else None
            account, unknown = app_ledger.account(store, each=False), unanswered.items(store)
            tally = [{**t, "name": book_app._round_name(t["round"], {})} for t in unanswered.tally(store, unknown)]
            changes, halted = self._changes(store), book_app.halted(status["run_state"], store, ran)
            publish = None if status["working"] or not (status["readable"]["ready"] or status["web"]["published"]) else e_publish.look(store, status["edition"])
        web, working = status["web"], status["working"] or any(j["running"] for j in jobs)
        waiting = status["your_turn"]
        approved = any(i["choice"] == "approved" for i in unknown)  # 准许过、还没发的：书哪怕已经办完，也要有地方发出去
        finished = bool(web["published"]) and web["scope"] != e_store.TEXT_ONLY  # 只出过先读的正文，附项还要接着办
        whole = web["entry_exists"] and not web["unfinished"]
        return {
            "name": name, "book_id": status["book_id"], "folder": str(folder), "exists": True, "jobs": jobs,
            "title": status["title"], "working": working, "halted": halted, "stage": status["stage"],
            "state": book_app._state_words(status), "pages": status["pages"], "images": status["images"],
            "steps": status["steps"], "waiting": status["waiting"], "pulse": pulse, "sent": book_app._sent_words(status), "reissue_asked": status["reissue_asked"], "reissue_kept": status["reissue_kept"], "moved": status["moved"],
            "short_of_money": halted and status["staged"] and status["stop_reason"] == "budget_exhausted", "money": {k: v / money.per for k, v in status["money"].items()},
            "account": account, "unknown": unknown, "tally": tally, "changes": changes, "plan": plan and {k: plan[k] for k in ("default", "processes", "second")},
            "sends_to": plans.sends_to(plan) if plan else [], "format": status["format"], "unit": money.unit,
            "at_once": at_once, "currency": money.unit, "real": money.real, "connector": status["connector"], "model": status["model"],
            "missing": status["missing"], "settled": status["settled"], "broken": status["code"] != book_app.OK,
            "confirm": status["confirm"], "sheet_mark": f"{pulse['made']}|{pulse['seen']}|{status['money']['budget_limit_micros']}", "ledger_notice": _EXTERNAL_LEDGER if external_ledger else "",
            "sheet": None if working or halted or external_ledger else _SHEETS.get(status["stage"]), "new_names": status["new_names"],
            "new_names_note": status["new_names_note"],
            "web": {"versions": web["published"], "current": web["current"], "entry": str(web["entry"]) if web["entry_exists"] else None,
                    "unfinished": web["unfinished"], "behind": web["behind"], "half": half, "scope": web["scope"]},
            "readable": status["readable"], "lacking": status["lacking"], "publish": publish,
            "stuck": stuck, "left": left, "tried": tried,
            "can": {"go_on": not working and (approved or status["stage"] != front_desk.HOLD and not external_ledger and (halted or not finished or not whole or bool(stuck)) and (halted or not waiting)),
                    "stop": not halted and (working or not finished) and not (waiting and not working) and status["stage"] != front_desk.HOLD,
                    "new_web": not working and not halted and finished and not web["unfinished"],
                    "read": web["entry_exists"]},
        }

    def _changes(self, store: BookStore) -> list[dict[str, Any]]:
        """签过的资料、价、缓存条件现在还作不作数。页面每秒都来问：书里签的和这台电脑的连接表都没动过、上次又都作数的，不再核。"""
        try:
            seen = os.stat(connections.home() / connections.FILE)
            table = (seen.st_mtime_ns, seen.st_size)
        except OSError:
            table = None
        meta = store.get_book_meta()
        mark = (meta["copy_id"], book_app.cm.adopted_version(store, "commission"), money_guard.signed(store)[0], table, time.strftime("%Y-%m-%d"))  # 价有管到哪天的
        if self._still_good.get(meta["book_id"]) == mark:
            return []
        if not (found := unanswered.changed(store)):
            self._still_good[meta["book_id"]] = mark
        return found

    def page_image(self, name: Any, number: int, book_id: Any = None) -> bytes:
        with book_app.reading(self.shelf.book(name, book_id)) as store:
            try:
                if book_app.d.adopted(store, "page_manifest"):
                    return open_page(store, f"p{number}")
                original = store.read_original_bytes(book_app.ORIGINAL_ID)  # 收着的书还没有出页图，照原件当场画一页，不存
                return page_images.draw_page(original, number, 1600)
            except Exception as exc:  # noqa: BLE001 - 没有这一页、图坏了，都只说看不了
                raise Refused(f"原书第 {number} 页的图现在看不了。", HTTPStatus.NOT_FOUND) from exc

    def cover(self, name: Any, book_id: Any = None) -> bytes | None:
        """书目里认书用的小封面：只拿书里已有的第一页图缩小，不另出图，更不问模型。没有就交回空，页面用题签顶上。"""
        with book_app.reading(self.shelf.book(name, book_id)) as store:
            first = next((x for x in store.list_originals() if x.original_id.startswith("page_img_")), None)
            if first is None:
                return None
            key = (store.get_book_meta()["book_id"], first.sha256)
            if key not in self._covers:
                self._covers[key] = page_images.thumbnail(store.read_original_bytes(first.original_id), 200)
            return self._covers[key]

    def picked_page(self, asked: dict[str, str]) -> bytes:
        """还没开书的那份原件，照原样看一页。只在本机画，不建书，不发请求。"""
        picked, number = self.picked, asked.get("no", "")
        if not picked or asked.get("id") != picked["id"] or not re.fullmatch("[1-9][0-9]{0,4}", number) or int(number) > picked["pages"]:
            raise Refused("没有这一页。", HTTPStatus.NOT_FOUND)
        return page_images.draw_page(picked["pdf"], int(number), 360 if asked.get("small") else 2200)

    def sheet(self, name: Any, asked: dict[str, Any]) -> dict[str, Any]:
        """开工单或者正式报价。和命令行拼的是同一张，选得一样码就一样。"""
        with book_app.reading(self.shelf.book(name, asked.get("book_id"))) as store:
            try:
                step = front_desk.step(store) if book_app.cm.current(store) is not None else None
                if asked.get("kind") == "replan":
                    step, offer = "", plans.change_offer(store, plan=app_connect.asked_plan(asked), cap_micros=pricing.money(store).micros(_text(asked, "cap") or None), money=asked.get("money"))
                elif step == front_desk.WAIT_START:
                    offer = front_desk.start_offer(store, **_start_asked(asked, pricing.money(store), store))
                    offer["numbers"] = {k: [int(p[1:]) for p in offer[k]] for k in ("pages", "all_pages")}
                elif step == front_desk.WAIT_QUOTE:
                    offer = quote.make_quote(store, **_quote_asked(asked, pricing.money(store), store))
                else:
                    raise Refused("现在没有等着你看的单子。", HTTPStatus.CONFLICT)
            except ValueError as exc:
                raise Refused(f"{exc}。") from exc
            models, granted = list(pricing.models(store)), store.get_book_meta()["budget_limit_micros"]
            if offer.get("plan"):
                from . import app_deal

                est = offer.get("whole_estimate") or offer["estimate"]
                offer |= {"cache": cache_policy.outlook(offer["plan"], est, app_deal._at_once(store)), "advice": model_advice.for_book(store, offer["plan"], est, offer["pages"])}
        offer.pop("basis")
        money = pricing.money_of(offer["price"])
        if money is pricing.TOKEN:
            plan, est = offer.pop("plan"), offer["estimate"]
            offer |= {"plan": {k: plan[k] for k in ("default", "processes", "second")}, "sends_to": plans.sends_to(plan),
                      "usd": app_connect.usd_words(offer.get("whole_estimate") or est)}
        return {**offer, "granted_cap": granted, "unit": money.unit, "kind": {front_desk.WAIT_START: "start", front_desk.WAIT_QUOTE: "quote"}.get(step, "replan"), "per": money.per, "currency": money.unit, "real": money.real,
                "models": models, "price_note": offer["price"]["说明"]}

    def ask(self, ask: dict[str, Any]) -> dict[str, Any]:
        """连接、改书、书库三块业务要看的东西。只看，不写。"""
        what, name = ask.get("what"), ask.get("book")
        if what == "names":
            return self._names(self.shelf.book(name, ask.get("book_id")))
        if what == "spots":
            return self._spots(self.shelf.book(name, ask.get("book_id")), ask.get("ids"))
        if what == "last_read":
            from . import reader

            ids = ask.get("ids")
            if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                raise Refused("要看哪几本写得不对。")
            return {"books": {x: at for x in ids if (at := reader.last_read(x)) is not None}}
        look = next((m.LOOK[what] for m in book_app.more() if what in m.LOOK), None)
        if look is None:
            raise Refused("没有这样东西可看。", HTTPStatus.NOT_FOUND)
        return look(self, None if name is None else self.shelf.book(name, ask.get("book_id")), ask)

    def _spots(self, folder: Path, ids: Any) -> dict[str, Any]:
        """这几个段号说成读者认得的话：第几页的哪一段，开头是什么字。"""
        if not isinstance(ids, list) or not all(isinstance(x, str) and re.fullmatch(r"U\d{4,}", x) for x in ids):
            raise Refused("段号写得不对。")
        with book_app.reading(folder) as store:
            segments, numbers = book_app.d.adopted(store, "segment"), {p["page_id"]: p["source_page_no"] for p in book_app.d.manifest_pages(store)}
            draft = book_app.d.Draft(store)
            return {"spots": {sid: f"第 {numbers[draft.pages_of(sid)[0]]} 页那一段{segments[sid]['role']}（“{front_desk.readable(segments[sid]['text'], segments)[:8].strip()}……”）"
                              for sid in ids if sid in segments}}

    def _names(self, folder: Path) -> dict[str, Any]:
        """现在的译名表和题名；能不能从这里改，不能改为什么。"""
        with book_app.reading(folder) as store:
            table = quote.table(store)
            if table is None:
                raise Refused("这本书还没有译名表。", HTTPStatus.CONFLICT)
            segments = book_app.d.adopted(store, "segment")
            settled, heads = {t["segment_id"]: t for t in table["titles"]}, {n["source"]: n for n in table["names"] if n["scope"] == e_state.HEADING}
            # 目录只从 outline 取：整段是题名的照译名表那一行；段首兼着题名的只有那几个字，译法记在译名里
            titles = [{"segment_id": n["segment_id"], "level": n["level"], "whole": n["whole"], "source": n["source_text"],
                       "text": front_desk.readable(t["text"], segments) if n["whole"] else t["translation"], "by": t["by"]}
                      for n in e_state.outline(store, read_snapshot(store, e_state.sealed_version(store)))
                      if (t := settled.get(n["segment_id"]) if n["whole"] else heads.get(n["source_text"]))]
            closed = quote.renaming_closed(store)
        return {"book_title": table["book_title"], "author": table["author"], "names": table["names"], "style": table["style"],
                "titles": titles,
                "may_change": not closed, "why_not": closed}

    # --- 做 ---

    def do(self, ask: dict[str, Any]) -> dict[str, Any]:
        action, name = ask.get("action"), ask.get("book")
        if action != "switch_shelf" and (shut := self.shelf.why_shut()):
            raise Refused(f"书架现在打不开：{shut}请先找回它，或者切换书架。", HTTPStatus.CONFLICT)
        if action == "open":
            return self._open_new(ask)
        if action == "switch_shelf":
            return self._switch(ask)
        if (act := next((m.DO[action] for m in book_app.more() if action in m.DO), None)) is not None:
            return act(self, None if name is None else self.shelf.book(name, ask.get("book_id")), ask)
        folder = self.shelf.book(name, ask.get("book_id"))
        if action == "read":
            return self._read(folder)
        if action == "stop":
            return self._start(name, "停止", [str(folder)])
        if action in ("go_on", "accept_start", "accept_quote"):
            with book_app.reading(folder) as store:
                if _missing_ledger(store, self._ledger(name, store)):
                    raise Refused(_EXTERNAL_LEDGER, HTTPStatus.CONFLICT)
        if action == "go_on":
            if ask.get("list") is None:  # 真要付费的，先看过件数和对象才发；样书不花真钱，照旧
                with book_app.reading(folder) as store:
                    if pricing.by_token(store):
                        raise Refused("请先看过继续清单，确认这次会发哪几件，再继续。没有发送。", HTTPStatus.CONFLICT)
            cap = _text(ask, "cap")
            return self._start(name, "继续", [str(folder), *_slow(ask), *_at_once(ask), *_code(ask), *([f"--上限={cap}"] if cap else []), *(["--不补发"] if ask.get("no_reissue") is True else []),
                                             *(["--清单", _token({"token": ask["list"]})] if ask.get("list") is not None else []), *self._ledger_argv(name)])
        if action in ("accept_start", "accept_quote"):
            token, plan = _token(ask), app_connect.asked_plan(ask)
            start = action == "accept_start"
            argv = _start_argv(ask) if start else _quote_argv(ask)
            return self._start(name, "确认开工" if start else "确认报价", [str(folder), "--码", token, *argv, *_slow(ask), *_at_once(ask), *self._ledger_argv(name)], plan=plan)
        if action == "rename":
            return self._rename(folder, ask)
        if action == "new_web":
            return self._start(name, "网页", [str(folder), *(["--只要正文"] if ask.get("scope") == "正文" else []), *_code(ask), *_modes(ask)])
        if action == "drop_half_web":
            version = ask.get("version")
            if not isinstance(version, str) or not re.fullmatch(r"v\d{4,}", version):
                raise Refused("没有这样的半份网页。")
            return self._start(name, "网页", [str(folder), "--作废半份", version])
        raise Refused("没有这个动作。")

    def _switch(self, ask: dict[str, Any]) -> dict[str, Any]:
        """换一个书架看。书都不搬，两边的办理都不动；这边还有书在办的先不换，免得没人看着。

        路径由本机窗口问，或者是用过的那几处、平常放书的那一处。手上还有事没了的书，连同它们在哪个书架，一起记下来。
        """
        if working := self.still_working():
            raise Refused(f"这个书架里还有书在办：{'、'.join(working)}。等它们停下，或者先点“停止发送”，再换。\n它们在：{self.shelf.root}", HTTPStatus.CONFLICT)
        number, before = ask.get("number"), self.shelf
        if ask.get("keep") is True:  # 第一次来，就用现在这一处
            return self._keep()
        if ask.get("usual") is True:
            chosen = _usual_shelf()
            if chosen is not None:
                _make(chosen)
        elif number is None:
            chosen = pick("folder", "选书架：里面一本书一个文件夹", before.root if before.root.is_dir() else None)
        elif type(number) is int and 0 <= number < len(before.others):
            chosen = before.others[number]["path"]
        else:
            raise Refused("没有这个书架。")
        if chosen is None or (chosen.resolve() == before.root and not before.why_shut()):
            return {"shelf": None}
        if bookshelf.is_book(chosen):
            raise Refused("这是一本书自己的文件夹，不是书架。要把这一本列进来，请点“找回已有书档”。")
        if shut := bookshelf.why_shut(chosen):
            raise Refused(f"这个书架现在打不开：{shut}\n{chosen}")
        target = Shelf(chosen)
        left = [] if before.why_shut() else bookshelf.outstanding(before.register.places())
        leaving = [] if before.problem else [{"path": before.root, "left": left, "when": bookshelf._when(time.time())}]
        others = [*leaving, *(x for x in before.others if x["path"] != before.root)]
        others = [x for x in others if x["path"] != target.root]
        target.others = [x for n, x in enumerate(others) if n < 5 or x["left"]]  # 还有事没了的一个不丢
        with self._lock:
            if before is not self.shelf or self.still_working():
                raise Refused("书架已切换或正在办书，请重新查看。", HTTPStatus.CONFLICT)
            self.shelf, self.first = target, False
            self.opening_epoch += 1
            self.picked = self.unread = None
            self.jobs.clear()
            self.__dict__.pop("_shell_seen", None)
        self.ledgers.clear()
        return {"shelf": str(target.root), "from": "" if before.problem else str(before.root), "left": left, "said": self._remember()}

    def _keep(self) -> dict[str, Any]:
        if shut := self.shelf.why_shut():
            raise Refused(f"书架现在打不开：{shut}")
        _make(self.shelf.root)
        self.shelf.known, self.first = True, False
        return {"shelf": str(self.shelf.root), "from": "", "left": [], "said": self._remember()}

    def _remember(self) -> str:
        """记下现在的书架和用过的几处，下次打开直接进。没记成的交回一句话。书架已经换好，不为这个退回去。"""
        if not self.remember_shelf:
            return ""
        from .storage import changing_json, read_json

        path, shelf = connections.home() / LAST_SHELF, self.shelf

        def read() -> dict[str, Any]:
            try:
                return read_json(path)
            except ValueError:  # 读不懂的挪到一边，从头记
                os.replace(path, path.with_name(f"{path.name}.读不懂-{time.time_ns()}"))
                return {}

        try:
            with changing_json(path, read) as saved:
                saved["path"] = str(shelf.root)
                saved["others"] = [{**x, "path": str(x["path"])} for x in shelf.others]
        except OSError:
            return f"但是没能记住：设置文件夹写不进去。下次打开要重新选一次。\n{connections.home()}"
        return ""

    def new_place(self, name: Any) -> Path:
        """书架上给新书留的空位置。"""
        folder, shelf = self.shelf.place_for(name), self.shelf
        if shut := shelf.why_shut():
            raise Refused(f"书架现在打不开：{shut}没有另建一个空的。")
        if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            raise Refused(f"书架上已经有“{folder.name}”，换个文件夹名。")
        if not shelf.known:
            _make(shelf.root)
            shelf.known = True
        if not bookshelf.can_write(shelf.root):
            raise Refused(f"这个书架只能看，放不进新书：它在只读的位置，或者你没有写入的权限。请先切换到别的书架。\n{shelf.root}")
        if self.first:
            self.first = False
            self._remember()
        return folder

    def _ledger(self, name: str, store: BookStore) -> Path | None:
        """样书的收件记录在哪里：读者指过的那一份，不然是默认位置。真连接的书没有。"""
        if pricing.money(store).real:
            return None
        return self.ledgers.get(name) or Path(default_ledger_path(store.get_book_meta()["book_id"]))

    def _ledger_argv(self, name: str) -> list[str]:
        return ["--收件记录", str(self.ledgers[name])] if name in self.ledgers else []

    def _secrets(self, name: str, plan: dict[str, Any] | None, fresh: bool) -> dict[str, credentials.Secret]:
        """办这本书用得着的那几条连接的钥匙，只递内存里有的；存进凭据管理器的，命令自己去取。"""
        facts = [connections.fact(ref) for ref in ((plan["default"], *plan["processes"].values(), plan["second"]) if plan else ()) if ref]
        slots = {credentials.slot(f["connection"], f["base"]) for f in facts if f}
        if not fresh:
            with book_app.reading(self.shelf.book(name)) as store:
                if pricing.by_token(store):
                    slots |= {credentials.slot(f["connection"], f["base"]) for f in plans.services(store).values()}
        return {s: held for s in sorted(slots) if (held := credentials.held(s))}

    def _open_new(self, ask: dict[str, Any]) -> dict[str, Any]:
        sample = samples().get(ask.get("sample"))
        if sample is None:
            raise Refused("只能办备好了模拟回件的样书。别的书现在办不了，不会造假译文充数。")
        title, staged = ask.get("title"), ask.get("staged") is not False
        if not isinstance(title, str) or len(title) > 200 or not (title.strip() or staged):
            raise Refused("书名不能空着。")
        if not staged and not sample["quick"]:
            raise Refused("这本样书只能分阶段办。")
        folder = self.new_place(ask.get("folder"))
        # 写成 --书名=…，书名以横线开头也不会被当成别的参数
        named = [f"--书名={title.strip()}"] if title.strip() else []
        if not staged:
            return self._start(folder.name, "开办", [sample["source"], str(folder), *named, *_slow(ask)])
        trial, pages, second = ask.get("trial", front_desk.DEFAULT_TRIAL_PAGES), _text(ask, "pages"), _text(ask, "second")
        if type(trial) is not int or not 1 <= trial <= 1000:
            raise Refused("试读几页要写一个正整数。")
        return self._start(folder.name, "委托", [
            sample["source"], str(folder), "--试读", str(trial), *named, *([f"--范围={pages}"] if pages else []),
            *([f"--更强型号={second}"] if second else []), *_slow(ask)])

    def _rename(self, folder: Path, ask: dict[str, Any]) -> dict[str, Any]:
        """改译名很快，直接办，和命令行的“改名”走同一个入口；正在办的书改不了。"""
        rows = ask.get("names", [])
        titles = ask.get("titles", {})
        if not isinstance(rows, list) or not isinstance(titles, dict) or not all(
                isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("source", "translation"))
                and isinstance(r.get("scope"), (str, type(None))) for r in rows):
            raise Refused("改名写得不对。")
        with book_app._writing(folder) as store:
            if book_app.r_state.published(store):  # 交付以后改名就是改书，要写明看的是哪一版
                raise Refused("书已经出过网页，改名请到“修订”里改。")
            if book_app.cm.current(store) is None:
                raise Refused("这本书没有译名表。")
            try:
                changed = quote.set_names(
                    store, title=ask.get("title") or None, author=ask.get("author") or None, titles=titles,
                    names=[(r["source"], r["translation"], r.get("scope")) for r in rows])
            except ValueError as exc:
                raise Refused(f"{exc}。") from exc
        return {"changed": changed}

    def _start(self, name: str, action: str, argv: list[str], *, plan: dict[str, Any] | None = None) -> dict[str, Any]:
        """同一本书同时只许一个窗口在办；停止、先读正文不受这条限制（附项办着的时候，正文照样能读）。真正的独占仍由命令层的锁管。"""
        beside = action == "停止" or "--只要正文" in argv
        secrets = {} if action == "停止" else self._secrets(name, plan, action in _MAKES)
        with self._lock:
            jobs = self.jobs.setdefault(name, [])
            busy = [j for j in jobs if j.running]
            # 上一条停止还在等收尾，后来又起了会发件的：这一次停止是冲着后来那条去的，不能拿“正在停”挡回去
            newest = next((j.action for j in reversed(busy) if j.action == "停止" or j.action in book_app.SENDING_ACTIONS), None)
            if not (action == "停止" and newest != "停止") and any(j.action == action or not (beside or j.action == "停止") for j in busy):
                raise Refused("这本书正在办，等它停下再点。", HTTPStatus.CONFLICT)
            jobs[:] = busy[-3:]
            start = book_app.Start(Path(argv[0])) if action in book_app.SENDING_ACTIONS else None  # 起进程以前先亮明，停止才看得见它
            try:
                job = Job(action, [action, *argv], *([secrets] if secrets else []), **({"start": start} if start else {}))
            except BaseException:
                if start is not None:
                    start.close()
                raise
            if start is not None:
                job.stops_before = start.stops
            job.id = number = next(self._numbers)
            jobs.append(job)
        return {"book": name, "job": number}

    def _read(self, folder: Path) -> dict[str, Any]:
        """用浏览器直接打开书夹里那一版；它是离线网页，和工作台没有关系。"""
        with book_app.reading(folder) as store:
            web = book_app._web_facts(store)
            if not web["entry_exists"]:
                raise Refused("还没有可以打开的网页。")
            e_store.fill_pages(store, web["current"])  # 先读的正文没抄整页原图，离开程序打开以前抄齐；只写网页夹，不写书库
        open_external(web["entry"].as_uri())
        return {"opened": str(web["entry"])}

    def still_working(self) -> list[str]:
        with self._lock:
            return [n for n, jobs in self.jobs.items() if any(j.running for j in jobs)]


def _making(job: Job) -> bool:
    """这一条命令是不是还在建书、或者没建成。建成过的书后来搬走、从列表移除了，不能又说成正在建。"""
    facts = job.facts()
    return facts["action"] in _MAKES and (facts["running"] or facts["code"] not in (0, 3, 7))


def _pulse(store: BookStore) -> dict[str, Any]:
    """办得动不动：最近一次发出、最近一次回音、下一次再看的时候。连同书办过几回事、存过几版，页面凭它认出晚到的旧样子和变过的单子。"""
    meta = store.get_book_meta()
    sent, heard = store.conn.execute("SELECT MAX(sent_at), MAX(received_at) FROM send_attempts").fetchone()
    again = store.conn.execute("SELECT MIN(not_accepted_next_retry_at) FROM work_orders WHERE status = 'pending'").fetchone()[0]
    seen, made = store.conn.execute("SELECT (SELECT COALESCE(MAX(event_id), 0) FROM order_events), (SELECT COALESCE(MAX(version_id), 0) FROM artifact_versions)").fetchone()
    return {"copy": meta["copy_id"], "activation": meta["activation"], "seen": seen, "made": made, "sent_at": sent, "heard_at": heard, "retry_at": again, "now": time.time(), "task": _task(store)}


def _task(store: BookStore) -> dict[str, Any] | None:
    """正在办的那一轮：最近一次发出、最近一次响应，只数它自己的单子；没有连上的不算发出，也不算响应。没有在办的轮是空的。"""
    if (number := unanswered.active_round(store.conn)) is None:
        return None
    sent, heard = store.conn.execute("SELECT MAX(a.sent_at), MAX(a.received_at) FROM send_attempts a JOIN work_orders o ON o.order_id = a.order_id "
                                     "WHERE o.round_no = ? AND a.outcome != 'connector_unavailable'", (number,)).fetchone()
    return {"round": number, "name": book_app._round_name(number, {}), "sent_at": sent, "heard_at": heard}


def _missing_ledger(store: BookStore, ledger: Path | None) -> bool:
    return ledger is not None and not ledger.is_file() and store.conn.execute("SELECT 1 FROM send_attempts LIMIT 1").fetchone() is not None


def _at_once(ask: dict[str, Any]) -> list[str]:
    """同时发几件。没提就不动，照书里记着的。"""
    count = ask.get("at_once")
    if count is None:
        return []
    if type(count) is not int or not 1 <= count <= book_app.cm.MOST_AT_ONCE:
        raise Refused(f"同时发几件要写 1 到 {book_app.cm.MOST_AT_ONCE}。")
    return ["--同时", str(count)]


def _slow(ask: dict[str, Any]) -> list[str]:
    seconds = ask.get("slow", 0)
    if type(seconds) is not int or not 0 <= seconds <= 10:
        raise Refused("慢回的秒数不对。")
    return ["--假模型慢回", str(seconds)] if seconds else []


def _text(ask: dict[str, Any], name: str) -> str:
    value = ask.get(name) or ""
    if not isinstance(value, str) or len(value) > 200:
        raise Refused("写得不对。")
    return value.strip()


def _token(ask: dict[str, Any]) -> str:
    token = ask.get("token")
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{12}", token):
        raise Refused("确认码不对。")
    return token


def _parsed(argv: list[str], action: str, money: pricing.Money, store: BookStore | None = None) -> dict[str, Any]:
    """借命令行的那一套解析，网页和命令写的范围、上限、派单是同一种读法。"""
    return book_app._asked(book_app._parse([action, "x", *argv]), money, store)


def _start_argv(ask: dict[str, Any]) -> list[str]:
    return [f"--{flag}={value}" for flag, name in (("范围", "pages"), ("上限", "cap"), ("型号", "model"), ("更强型号", "second")) if (value := _text(ask, name))] \
        + _guard(ask) + app_connect.plan_argv(app_connect.asked_plan(ask))


def _guard(ask: dict[str, Any]) -> list[str]:
    """单子上金额保护那一格；没带就是照旧。"""
    try:
        return money_guard.argv(ask.get("money"))
    except ValueError as exc:
        raise Refused(f"{exc}。") from exc


def _quote_argv(ask: dict[str, Any]) -> list[str]:
    choices = ask.get("choices") or {}
    if not isinstance(choices, dict) or not all(re.fullmatch(r"U\d{4,}", str(k)) and type(v) is bool for k, v in choices.items()):
        raise Refused("译哪些部分写得不对。")
    out = [f"--{flag}={value}" for flag, name in (("上限", "cap"), ("缺页", "gaps")) if (value := _text(ask, name))]
    for flag, wanted in (("--译", True), ("--不译", False)):
        ids = [k for k, v in choices.items() if v is wanted]
        out += [flag, *ids] if ids else []
    for name, default, flag in (("notes", True, "--不要注"), ("guide", True, "--不要导读"), ("keep_missing", False, "--缺口照做")):
        if type(value := ask.get(name, default)) is not bool:
            raise Refused("要不要注、导读，缺口照不照做，写得不对。")
        out += [flag] if value is not default else []
    return out + _guard(ask) + app_connect.plan_argv(app_connect.asked_plan(ask))


def _start_asked(ask: dict[str, Any], money: pricing.Money, store: BookStore | None = None) -> dict[str, Any]:
    return _parsed(_start_argv(ask), "开工单", money, store)


def _quote_asked(ask: dict[str, Any], money: pricing.Money, store: BookStore | None = None) -> dict[str, Any]:
    return _parsed(_quote_argv(ask), "报价", money, store)


def _modes(ask: dict[str, Any]) -> list[str]:
    """改几张图的放法：段号 → 整页、裁图。"""
    modes = ask.get("modes") or {}
    if not isinstance(modes, dict) or not all(re.fullmatch(r"U\d{4,}", str(k)) and v in ("整页", "裁图") for k, v in modes.items()):
        raise Refused("图要怎样放写得不对。")
    return [x for mode in ("整页", "裁图") if (ids := [k for k, v in modes.items() if v == mode]) for x in (f"--{mode}", *ids)]


def _code(ask: dict[str, Any]) -> list[str]:
    code = ask.get("confirm")
    if code is None:
        return []
    if not isinstance(code, str) or not re.fullmatch("[0-9a-f]{12}", code):
        raise Refused("确认码不对。")
    return ["--确认缺项", code]


# 命令那一行的开头，写法见 book_app._python：python，或者程序包自带的那一个
_COMMAND = re.compile(r'\s*(?:python|(?:\.\.|& ".*)[\\]运行环境[\\]python\.exe"?) .*book\.py')


def _without_commands(words: str) -> str:
    """去掉“请敲：”和后面那行命令，页面上有按钮。"""
    lines = [x for x in words.splitlines() if not _COMMAND.match(x)]
    out = []
    for line in lines:
        cut = re.sub(r"[^。；，\n]*(?:请敲|写法是|窗口敲)[^\n]*：\s*$", "", line)
        out.append(cut if cut == line else re.sub(r"[^。]*，$", "", cut))  # 去掉命令以后剩下的半句，也不留
    said = "\n".join(out).strip()
    return (said[:-1] + "。" if said.endswith("：") else said) or "没有办成。"


# --- 网页这一头 ---


class Server(LoopbackServer):
    daemon_threads = True

    def __init__(self, desk: Desk) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.desk = desk
        self.ticket: str | None = secrets.token_urlsafe(32)  # 网址里那一把，换过凭证就作废
        self.pass_key = secrets.token_urlsafe(32)
        self.host = f"127.0.0.1:{self.server_address[1]}"
        self.cookie = f"xinyiju_{self.server_address[1]}"

    @property
    def url(self) -> str:
        return f"http://{self.host}/?k={self.ticket}"


class _Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 30

    def log_message(self, *_: Any) -> None:
        pass

    def _send(self, status: HTTPStatus, body: bytes, kind: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
        headers.setdefault("Cache_Control", "no-store")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _known(self) -> bool:
        """本机、本次、本页：主机名要对（防别的域名指过来），凭证要对。"""
        if self.headers.get("Host") != self.server.host:
            return False
        try:
            held = SimpleCookie(self.headers.get("Cookie", "")).get(self.server.cookie)
        except CookieError:
            return False
        return held is not None and hmac.compare_digest(held.value.encode(), self.server.pass_key.encode())

    def _answer(self, work: Any) -> None:
        try:
            self._try(work)
        except (ConnectionError, TimeoutError):  # 页面走了，话说到一半也不用再说
            self.close_connection = True

    def _try(self, work: Any) -> None:
        try:
            work()
        except Refused as exc:
            self._json({"error": str(exc), "other_book": isinstance(exc, OtherBook), **getattr(exc, "more", {})}, exc.status)
        except book_app.Halt as exc:  # 命令那头的原话带着怎么敲命令，网页上用不着
            self._json({"error": _without_commands(str(exc))}, HTTPStatus.CONFLICT)
        except (ConnectionError, TimeoutError):
            raise
        except Exception as exc:  # noqa: BLE001 - 不甩英文堆栈
            if shut := bookshelf.why_shut(self.server.desk.shelf.root):  # 正读着，盘拔了、文件夹搬走了：不是程序出错
                return self._json({"error": f"书架现在打不开：{shut}"}, HTTPStatus.NOT_FOUND)
            self._json({"error": book_app._plain(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _get(self) -> None:
        url = urlsplit(self.path)
        asked = {k: v[-1] for k, v in parse_qs(url.query).items()}
        if url.path == "/" and "k" in asked and self.headers.get("Host") == self.server.host:
            ticket, given = self.server.ticket, asked["k"]
            if ticket is not None and hmac.compare_digest(ticket.encode(), given.encode()):
                self.server.ticket = None
                self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", Location="/",
                           Set_Cookie=f"{self.server.cookie}={self.server.pass_key}; HttpOnly; SameSite=Strict; Path=/")
                return
        if url.path.startswith("/shell/"):
            self._shell("GET", url.path, None)
            return
        if not self._known():
            raise Refused("这个页面只能从工作台自己打开的那个网址进。请回到启动它的窗口，重新启动一次。", HTTPStatus.FORBIDDEN)
        if url.path == "/read" or url.path.startswith("/read/"):
            from . import reader

            if (got := reader.route(self.server.desk, url.path, asked)) is not None:
                self._send(*got, Cache_Control="private, max-age=3600" if url.path == "/read/file" else "no-store")
                return
        if url.path == "/favicon.ico":  # 浏览器自己会来要；没有就说没有，不算出错
            self._send(HTTPStatus.NO_CONTENT, b"", "text/plain")
            return
        if url.path in PAGES:
            name, kind = PAGES[url.path]
            self._send(HTTPStatus.OK, (_HERE / name).read_bytes(), f"{kind}; charset=utf-8")
        elif url.path == "/about":
            self._json(about.facts())
        elif url.path == "/about/text":  # 只认登记的两个号，不收路径
            if (kept := about.text(asked.get("id"))) is None:
                raise Refused("没有这份文件。", HTTPStatus.NOT_FOUND)
            self._json(kept)
        elif url.path == "/shelf":
            self._json(self.server.desk.overview())
        elif url.path == "/book":
            self._json(self.server.desk.look(asked.get("name"), asked.get("id")))
        elif url.path == "/picked":
            self._send(HTTPStatus.OK, self.server.desk.picked_page(asked), "image/png", Cache_Control="private, max-age=3600")
        elif url.path == "/cover":
            if (small := self.server.desk.cover(asked.get("name"), asked.get("id"))) is None:
                self._send(HTTPStatus.NO_CONTENT, b"", "text/plain")  # 没有页图：页面用题签，不算出错
                return
            self._send(HTTPStatus.OK, small, "image/png", Cache_Control="private, max-age=3600")
        elif url.path == "/page":
            number = asked.get("no", "")
            if not re.fullmatch("[1-9][0-9]{0,4}", number):
                raise Refused("没有这一页。", HTTPStatus.NOT_FOUND)
            self._send(HTTPStatus.OK, self.server.desk.page_image(asked.get("name"), int(number), asked.get("id")), "image/png",
                       Cache_Control="private, max-age=3600")
        else:
            raise Refused("没有这个网址。", HTTPStatus.NOT_FOUND)

    def _shell(self, method: str, path: str, body: Any) -> None:
        """桌面外壳的请求：凭它自己那一把钥匙，和网页的凭证不通用；没有外壳的时候一律不认。"""
        from . import desk_host

        held = getattr(self.server, "shell_key", None)
        given = self.headers.get("X-Shell-Key", "")
        if held is None or self.headers.get("Host") != self.server.host or not hmac.compare_digest(held.encode(), given.encode("utf-8", "replace")):
            raise Refused("这个口子只给桌面窗口用。", HTTPStatus.FORBIDDEN)
        got = desk_host.route(self.server.desk, method, path, body if isinstance(body, dict) else {})
        if got is None:
            raise Refused("没有这个网址。", HTTPStatus.NOT_FOUND)
        self._json(got[1], got[0])

    def _post(self) -> None:
        length = self.headers.get("Content-Length", "")
        if self.path.startswith("/shell/"):
            if not length.isdecimal() or int(length) > MAX_BODY:
                self.close_connection = True
                raise Refused("请求太长了。", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            try:
                body = json.loads(self.rfile.read(int(length)) or b"{}")
            except ValueError as exc:
                raise Refused("请求读不懂。") from exc
            self._shell("POST", self.path, body)
            return
        # 别的网页发不出这样的请求：来源要是本页，还要带自己加的标头和 JSON
        if not self._known() or self.headers.get("Origin") != f"http://{self.server.host}" \
                or self.headers.get("X-Workbench") != "1" or self.headers.get_content_type() != "application/json":
            self.close_connection = True
            if length.isdecimal():  # 先收下正文再拒绝：没收完就断线，对方看到的是连接断了，不是为什么不办
                self.rfile.read(min(int(length), MAX_BODY))
            raise Refused("这个动作只能从工作台的页面上点。", HTTPStatus.FORBIDDEN)
        if not length.isdecimal() or int(length) > MAX_BODY:
            self.close_connection = True
            raise Refused("请求太长了。", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        try:
            ask = json.loads(self.rfile.read(int(length)))
        except ValueError as exc:
            raise Refused("请求读不懂。") from exc
        if self.path == "/sheet" and isinstance(ask, dict):  # 只是看，选项多，所以也用这种请求
            self._json(self.server.desk.sheet(ask.get("book"), ask))
            return
        if self.path == "/ask" and isinstance(ask, dict):
            self._json(self.server.desk.ask(ask))
            return
        if self.path != "/do" or not isinstance(ask, dict):
            raise Refused("没有这个动作。", HTTPStatus.NOT_FOUND)
        self._json(self.server.desk.do(ask))


LAST_SHELF = "上次书库.json"  # 设置目录里：{"path": 上次的书架, "others": 用过的别的几处}


def _called(root: Path) -> str:
    return root.name or str(root)


def _make(root: Path) -> None:
    """建书架的文件夹。只在读者说了就用这里、或者头一次往里放书的时候建。"""
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Refused(f"这里建不了书架，可能是只读的位置，或者没有权限：{root}") from exc


def _usual_shelf() -> Path | None:
    """没有选过的时候放书的地方：独立环境照它的说明，平常是用户主目录里的“新译局书架”。说明读不懂的交回空。"""
    if not apart.on():
        return Path.home() / "新译局书架"
    try:
        return apart.shelf()
    except (OSError, ValueError):
        return None


def _to_open() -> tuple[Shelf, bool]:
    """该进哪个书架，和是不是头一次（什么都没记过）。上次的打不开也照样交回它，由书架自己说为什么。"""
    from .storage import read_json

    nowhere = connections.home().resolve() / ".待重选"  # 只占个位置，从来不建
    try:
        told = read_json(connections.home() / LAST_SHELF)
        path, others = told.get("path"), told.get("others") or []
        if path is not None and not (isinstance(path, str) and Path(path).is_absolute()):
            raise ValueError
        others = [{"path": Path(x["path"]), "left": [{k: str(b[k]) for k in ("name", "title", "words")} for b in x["left"]], "when": str(x["when"])}
                  for x in others]
    except (OSError, ValueError, KeyError, TypeError):
        return Shelf(nowhere, known=True, problem=f"记着上次书架的那份文件读不出来，不知道它在哪里。书没有动过，请重新选一次。文件在：{connections.home() / LAST_SHELF}"), False
    if path is not None:
        shelf, first = Shelf(Path(path), known=True), False
    elif apart.on():
        usual = _usual_shelf()
        shelf, first = (Shelf(nowhere, known=True, problem=f"{apart.BROKEN}。请重新选一次。") if usual is None else Shelf(usual, known=True)), False
    else:
        shelf, first = Shelf(Path.home() / "新译局书架"), True
    shelf.others = others
    return shelf, first


def default_shelf() -> Path:
    """命令行没有点名书架时用的那一个。打不开的说明白，不拿一个空的顶替。"""
    shelf, _ = _to_open()
    if shut := shelf.why_shut():
        raise Refused(f"上次的书架打不开：{shut}" + ("" if shelf.problem else f"\n{shelf.root}"))
    return shelf.root


def open_desk(shelf: Path | None = None) -> Desk:
    """照记着的书架开工作台；点了名的只管这一回，不改记着的。独立环境里点了名的，换书架照样记在它自己那一套里。"""
    # 点了名、整个盘却不在的，是找不到，不是还没有建
    found, first = (Shelf(shelf, known=not os.path.exists(shelf.anchor)), False) if shelf else _to_open()
    desk = Desk(found, remember=shelf is None or apart.on())
    desk.first = first
    return desk


def run(shelf: Path | None, say: Any, *, show: bool = True, desktop: bool = False) -> int:
    """开工作台，一直到按 Ctrl+C 或者关掉窗口。desktop 是桌面外壳起的：只打一行 JSON 给它，它不在了就跟着收尾。"""
    desk = open_desk(shelf)
    try:
        server = Server(desk)
    except NoPort as exc:  # 外壳把这句话转给读者看
        say(str(exc))
        return book_app.REFUSED
    if desktop:
        from . import desk_host

        say(desk_host.announce(server))
        desk_host.watch_stdin(server.shutdown)
        try:
            server.serve_forever()
        finally:
            server.server_close()
        return book_app.OK
    shut = desk.shelf.why_shut()
    say("工作台开了，只有这台电脑能看。" + (f"上次的书架打不开：{shut}请在页面上重新选。" if shut else f"书架在：{desk.shelf.root}") + "\n"
        f"浏览器没有自己弹出来的话，把这个网址贴进去（只能用一次）：\n{server.url}\n"
        "用完按 Ctrl+C，或者直接关掉这个窗口。正在办的书不会因此停下，要停请先在页面上点“停止”。")
    if show and not os.environ.get("BONFIRE_ROOT"):
        open_external(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    left = desk.still_working()
    say("工作台关了。" + (f"还在后台接着办的书：{'、'.join(left)}。" if left else ""))
    return book_app.OK
