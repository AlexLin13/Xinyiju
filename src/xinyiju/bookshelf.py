"""书架：默认书架里的书照实列，别处的书由读者明确打开以后登记；和每本书的历次办理（历书）。

- 登记是书架根下的一份小文件，只记位置、书号、最近打开和有没有从列表移除。丢了不丢书：
  默认书架里的照样列得出，别处的重新选一次文件夹就是。每本书的样子都从它自己的书夹现看。
- 认书只凭书号。同名的不当成一本，同一本书的两份拷贝也各列各的，并提示不要两处都办。
- 列表只看几样轻的（委托、账、网页版、占多大地方），不算进度；进度点开那一本才算。
- 旧结构只报告不支持，绝不转换。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import book_app, e_publish, e_store, edition, front_desk, money_guard, place, pricing, quote, sources, unanswered
from . import commission as cm
from . import d_draft as d
from .registry import PROCESS_REGISTRY, WEB_ENTRY_FILE
from .storage import BookStore, ProcessSessionLock, StorageError

FILE, FORMAT = "书架登记.json", "新译局书架登记 1"
LIBRARY = "图书馆"  # 旧案摘记放这里，见 casebook
RESERVED = (FILE, LIBRARY)
OUTSIDE = "别处/"  # 登记进来的书的叫法以它开头；文件夹名里不会有斜杠，所以和书架里的书不会重
_lock = threading.RLock()


class ShelfError(ValueError):
    """说给读者听的：这件事办不了和为什么。"""


# --- 认得出书夹 ---


def _itself(path: Path) -> bool:
    """这条路径就是它自己，不是联接，也没有绕到别处。"""
    try:
        return path.resolve() == path
    except (OSError, RuntimeError):
        return False


def is_book(folder: Path) -> bool:
    db = folder / BookStore.DB_FILENAME
    return _itself(folder) and db.is_file() and _itself(db)


def why_shut(root: Path) -> str:
    """这个书架现在为什么打不开；打得开交回空。只看，不建任何东西。"""
    try:
        with os.scandir(root) as found:
            next(found, None)
        return "这里现在是一本书自己的文件夹，不是书架。" if is_book(root) else ""
    except PermissionError:
        return "Windows 不许打开这个文件夹，没有权限。请用有权限的账户打开，或者改好这个文件夹的权限。"
    except NotADirectoryError:
        return "这个位置现在是一个文件，不是文件夹。"
    except OSError:
        pass
    drive = root.anchor
    if drive and not os.path.exists(drive):
        return (f"现在连不上 {drive}，多半是网络没有通，或者那台电脑没有开。" if drive.startswith("\\\\") else
                f"这台电脑上现在没有 {drive[:2]} 盘。书架在移动硬盘或 U 盘上的，插好再试；插着的，看看盘符是不是变了。")
    return "文件夹不见了，可能搬走、改名或者删掉了。"


def can_write(root: Path) -> bool:
    """书架里放不放得进东西。真放一个转眼就没的小文件来试，只看属性不准。"""
    trial = root / f".试写-{os.getpid()}-{time.time_ns()}"
    try:
        os.close(os.open(trial, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_TEMPORARY", 0)))  # Windows 上文件一关就自己没了
        trial.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def inside(root: Path) -> list[str]:
    """书架根下面一层里的书。"""
    if why_shut(root):
        return []
    return sorted(p.name for p in root.iterdir() if not p.name.startswith(".") and is_book(p))


def book_id_of(folder: Path) -> str:
    with book_app.reading(folder) as store:
        return store.get_book_meta()["book_id"]


_sizes: dict[Path, tuple[tuple[int, int], int]] = {}  # 书夹 → （书库的大小和改动时刻，整夹多大）；书库没动就不重数


def size_of(folder: Path) -> int:
    """整个书夹占多少字节。看不全的照看得见的算。"""
    try:
        info = (folder / BookStore.DB_FILENAME).stat()
        stamp = (info.st_size, info.st_mtime_ns)
    except OSError:
        return 0
    if folder not in _sizes or _sizes[folder][0] != stamp:
        total, todo = 0, [folder]
        while todo:
            try:
                with os.scandir(todo.pop()) as found:
                    for x in found:
                        if x.is_dir(follow_symlinks=False):
                            todo.append(Path(x.path))
                        else:
                            total += x.stat(follow_symlinks=False).st_size
            except OSError:
                continue
        _sizes[folder] = stamp, total
    return _sizes[folder][1]


# --- 一本书的几样轻的 ---


def _web_state(store: BookStore, name: str | None, there: bool) -> str:
    """阅读版现在给不给读，书卡照它给去处。不重放整本书，所以只看入口在不在，里头哪个文件坏了要点开才知道。

    ready 打得开；making 正在做；lost 做过，文件不见了；half 头一次就停在半路；gaps 正文好了，有缺项要读者先看过；
    make 正文好了，读以前要先做一份；none 正文还没好。
    """
    if there:
        return "ready"
    if e_store.being_made(store):
        return "making"
    if name is not None:
        return "lost"
    if book_app._request_state(store)[0] in (e_store.REQUEST_UNFINISHED, e_store.REQUEST_PREPARED):
        return "half"
    text = edition.pinned(store)
    return "none" if text is None else "gaps" if cm.still_to_ask(store, text["missing"]) else "make"


def brief(store: BookStore) -> dict[str, Any]:
    """书名、作者、委托、账、网页版和大概办到哪里。不碰译文，几百页的书也是一眼的事。"""
    meta, commission, money = store.get_book_meta(), cm.current(store), pricing.money(store)
    table, scouted = quote.table(store), front_desk.scouted(store)
    webs = sorted((r for r in d.adopted(store, "web_version").values() if r["state"] == e_store.REQUEST_PUBLISHED),
                  key=lambda r: int(r["web_version"][1:]))
    name = e_store.current_version(store, webs)
    current = next((r for r in webs if r["web_version"] == name), None)
    entry_exists = name is not None and (e_store.web_dir(store) / name / e_publish.WEB_ENTRY_FILE).is_file()
    working = ProcessSessionLock.is_token_alive(store.locks_dir, book_app.WRITER_LOCK)
    if commission is None or commission["stage"] == cm.TRANSLATING:
        stage = "作注和导读" if current and e_store.scope_of(store, current["production_id"]) == e_store.TEXT_ONLY else "办完了" if webs else "翻译" if cm.adopted_version(store, "draft_snapshot") is not None else "读页"
    else:
        stage = front_desk.step(store)
    if webs and stage == "办完了" and not store.conn.execute(
            "SELECT 1 FROM work_orders WHERE status NOT IN ('completed', 'failed', 'voided') LIMIT 1").fetchone():
        state = "正在办" if working else "办完了" if meta["run_state"] == "running" else \
            f"没有等着办的；先前停下来的原因：{book_app._stop_words(meta['stop_reason'])}"
    elif meta["run_state"] != "running":
        state = f"{'停着' if meta['run_state'] == 'stopped' else '暂停着'}，原因：{book_app._stop_words(meta['stop_reason'])}"
    else:
        state = "正在办" if working else "等着你看单子" if stage in (front_desk.WAIT_START, front_desk.WAIT_QUOTE) else \
            "办完了" if stage == "办完了" else "没有窗口在办"
    return {
        "format": sources.format_of(store), "started": _when(store.conn.execute("SELECT created_at FROM book_meta").fetchone()[0]),
        "book_id": meta["book_id"], "title": cm.book_title(store), "opened_as": meta["title"],
        "author": (table["author"]["text"] if table else "") or (scouted["author"] if scouted else ""),
        "source_title": scouted["title"] if scouted else "",
        "stage": stage, "state": state, "working": working, "connector": meta["selected_connector_name"],
        "stopped": meta["run_state"] != "running", "by_user": (meta["stop_reason"] or "").startswith(("user_stop", "user_pause", book_app._STOP_AFTER)),
        "uncertain": store.conn.execute("SELECT COUNT(*) FROM send_attempts WHERE outcome = 'uncertain' AND is_superseded = 0").fetchone()[0],
        "pages": len(manifest.content["pages"]) if (manifest := store.get_adopted_artifact(d.BOOK_ID, artifact_kind="page_manifest")) else None,
        "readable": store.get_adopted_artifact(d.BOOK_ID, artifact_kind="readable") is not None,
        "not_here": place.words(store),  # 不空的：这一份要先接管才能花钱
        "commissions": store.conn.execute("SELECT COUNT(*) FROM artifact_versions WHERE artifact_kind = 'commission'").fetchone()[0],
        "spent": cm.committed_micros(store) / money.per, "cap": meta["budget_limit_micros"] / money.per, "unit": money.unit,
        "webs": [r["web_version"] for r in webs],
        "entry_exists": entry_exists, "current": name, "web_state": _web_state(store, name, entry_exists),
        "to_decide": len(unanswered.prompts(store.conn)),  # 没有回音的里头还等读者定的；暂留的、批准过的不算
    }


def outstanding(places: dict[str, Path]) -> list[dict[str, str]]:
    """手上还有事没了的书：正在办、有件在外没收回来、有件不知道结果。换到别的书架以前照这个交代去向。只看，不催、不续办。"""
    out = []
    for name, folder in places.items():
        try:
            with book_app.reading(folder) as store:
                book, left = brief(store), book_app._unsettled(store)
        except (book_app.Halt, OSError, sqlite3.Error, StorageError, ValueError, KeyError, d.DraftCheckError):
            continue  # 打不开的书架上本来就写着
        lost, batch = left.get("uncertain", 0), left.get("awaiting_batch", 0)
        away = sum(left.values()) - lost - batch
        said = [words for words, true in (("正在办", book["working"]), (f"{away} 件在途，等待响应", away), (f"{batch} 件交给了批处理，等取回", batch), (f"{lost} 件未收到有效响应，结果不明", lost)) if true]
        if said:
            out.append({"name": name, "title": book["title"], "words": f"办到“{book['stage']}”，{'；'.join(said)}"})
    return out


# --- 历次办理 ---

_STOPS = {
    "book_stopped": "停止", "book_paused": "暂停", "gate_blocked_budget": "额度不够", "gate_blocked_commission": "委托没有准许",
    "gate_blocked_money": "金额保护的剩余金额不够再发下一件", "gate_blocked_capacity": "有一件发不出去", "gate_blocked_uncertain": "有一项未收到有效响应，等你决定",
    "gate_blocked_place": "书换了地方，等你认", "gate_blocked_batch": "批处理有一处要你看过再办",
    "not_accepted_timeout_paused": "模型那边一直没受理", "connector_unavailable_stopped": "连接用不了",
    "consecutive_failures_triggered_stop": "连着几件没办成",
}


def _when(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def _stops(store: BookStore) -> list[dict[str, str]]:
    """停过几次、为什么。已经停着又记的同一回，不算第二次。"""
    marks = (*_STOPS, "book_resumed", "gate_passed_and_reserved")
    out, running = [], True
    for r in store.conn.execute(f"SELECT event_type, detail_json, created_at FROM order_events WHERE event_type IN "
                                f"({','.join('?' * len(marks))}) ORDER BY event_id", marks):
        told = json.loads(r["detail_json"])
        if r["event_type"] not in _STOPS:
            running = True
        elif running and told.get("paused", True):  # 等在途结清的那种没有停；从前的记录没写这一项，照停算
            running, reason = False, "" if told.get("short") else told.get("reason") or ""
            words = book_app._stop_words(reason) if reason else ""
            out.append({"when": _when(r["created_at"]), "why": words if re.search("[\u4e00-\u9fff]", words) else _STOPS[r["event_type"]]})
    return out


def _guards(store: BookStore) -> list[dict[str, Any]]:
    """金额保护历次签定：开、改高、改低、照新价重签、解除，各是多少、什么币。"""
    out, was = [], 0
    for v in store.list_artifact_versions(d.BOOK_ID, artifact_kind=money_guard.KIND):
        on, cap = v.content["on"], v.content["cap_nano"]
        did = "解除" if not on else "开" if not was else "改高" if cap > was else "改低" if cap < was else "金额不变，照现在的价重签"
        out.append({"when": _when(v.created_at), "did": did, "on": on, "cap": money_guard.text(cap) if on else None, "currency": v.content["currency"],
                    "words": f"金额保护：{did}" + (f"，{money_guard.text(cap)} {v.content['currency']}" if on else "")})
        was = cap if on else 0
    return out


def history(store: BookStore) -> dict[str, Any]:
    """历书：可读的书情，历次委托、各网页版、花在哪几道上、停过几次。"""
    root = e_store.web_dir(store)
    webs = []
    for name, rec in sorted(store.list_adopted_artifacts(artifact_kind="web_version").items(), key=lambda x: int(x[0][1:])):
        first = store.list_artifact_versions(name, artifact_kind="web_version")[0]
        entry = root / name / WEB_ENTRY_FILE
        webs.append({"version": name, "state": rec.content["state"], "made": _when(first.created_at),
                     "can_open": rec.content["state"] == e_store.REQUEST_PUBLISHED and entry.is_file(), "entry": str(entry)})
    spent = store.conn.execute(
        "SELECT o.process_name AS name, COUNT(*) AS n, SUM(CASE a.accounting_state WHEN 'settled' THEN a.actual_cost_micros "
        "WHEN 'released' THEN 0 ELSE a.reserved_max_cost_micros END) AS cost FROM send_attempts a "
        "JOIN work_orders o USING (order_id) GROUP BY o.process_name ORDER BY MIN(a.sent_at)").fetchall()
    per = pricing.money(store).per
    return {
        **brief(store), "profile": front_desk.profile_text(store),
        "granted": [{"when": _when(v.created_at), "stage": v.content["stage"], "model": v.content["model"],
                     "pages": len(v.content["pages"]), "cap": v.content["cap_micros"] / per}
                    for v in store.list_artifact_versions(d.BOOK_ID, artifact_kind="commission")],
        "guards": _guards(store), "web_versions": webs, "stops": _stops(store),
        "spent_on": [{"name": PROCESS_REGISTRY.get(r["name"]).display_name, "sent": r["n"], "cost": (r["cost"] or 0) / per} for r in spent],
    }


# --- 登记 ---


class Register:
    """书架根下的登记文件。每次现读，改完整份换上。"""

    def __init__(self, root: Path) -> None:
        self.root, self.path = root, root / FILE

    def _load(self) -> list[dict[str, Any]]:
        try:
            told = json.loads(self.path.read_text(encoding="utf-8"))
            rows = told["书"] if told["格式"] == FORMAT else None
            wanted = {"name": str, "place": str, "book_id": str, "title": str, "hidden": bool}
            if isinstance(rows, list) and all(isinstance(r, dict) and all(isinstance(r.get(k), t) for k, t in wanted.items()) for r in rows):
                return rows
        except FileNotFoundError:
            return []
        except OSError:
            if why_shut(self.root):  # 盘拔了、没有权限：不是登记坏了，不去挪它
                return []
        except (ValueError, KeyError, TypeError):
            pass
        # 读不懂的不当真也不删，挪到一边，从头记起
        aside = self.path.with_name(f"{FILE}.读不懂-{time.time_ns()}")
        try:
            os.replace(self.path, aside)
        except OSError as exc:
            raise ShelfError(f"书架登记读不出来，也挪不开：{self.path}") from exc
        return []

    def _save(self, rows: list[dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"格式": FORMAT, "说明": "只记书放在哪里，丢了可以重建，不影响书。", "书": rows}, ensure_ascii=False, indent=1)
        temp = self.path.with_name(f".{FILE}.{os.getpid()}.tmp")
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, self.path)

    def _save_if_it_can(self, rows: list[dict[str, Any]]) -> None:
        """只是顺手记一笔的：书架只读也不耽误看书。"""
        try:
            self._save(rows)
        except OSError:
            pass

    def _place(self, row: dict[str, Any]) -> Path:
        return Path(row["place"]) if row["name"].startswith(OUTSIDE) else self.root / row["name"]

    # --- 查 ---

    def places(self) -> dict[str, Path]:
        """现在列着、书夹也在的书：叫法 → 位置。"""
        with _lock:
            rows = self._load()
        hidden = {r["name"] for r in rows if r["hidden"]}
        out = {n: self.root / n for n in inside(self.root) if n not in hidden}
        out.update((r["name"], Path(r["place"])) for r in rows
                   if r["name"].startswith(OUTSIDE) and not r["hidden"] and is_book(Path(r["place"])))
        return out

    def known_id(self, name: str) -> str | None:
        """登记时认下的书号；书架里的书不靠登记认。"""
        with _lock:
            return next((r["book_id"] for r in self._load() if r["name"] == name and name.startswith(OUTSIDE)), None)

    def copies(self, book_id: str) -> list[Path]:
        """这个书号现在找得到的每一份，从列表移除的也算。"""
        with _lock:
            rows = self._load()
        places = [self.root / n for n in inside(self.root)] + [Path(r["place"]) for r in rows if r["name"].startswith(OUTSIDE)]
        out = []
        for place in dict.fromkeys(places):
            try:
                if is_book(place) and book_id_of(place) == book_id:
                    out.append(place)
            except (book_app.Halt, OSError, sqlite3.Error, StorageError):
                continue
        return out

    def rows(self) -> list[dict[str, Any]]:
        """书架列表。搬走的、打不开的照列，写明为什么；书架里改过文件夹名的照书号认回来。"""
        with _lock:
            before = self._load()
            kept = {r["name"]: dict(r) for r in before}
            present = inside(self.root)
            seen: dict[str, dict[str, Any]] = {}
            for name in dict.fromkeys([*present, *kept]):
                place = self.root / name if name in present else self._place(kept[name])
                seen[name] = _look_at(place)
            for name in present:
                got = seen[name]
                if name not in kept:
                    moved = next((r for r in kept.values() if got["who"] and r["book_id"] == got["who"]["book_id"]
                                  and not r["name"].startswith(OUTSIDE) and r["name"] not in present), None)
                    if moved is not None:
                        kept.pop(moved["name"])
                        got["notes"].append(f"这本书的文件夹改过名，原来叫“{moved['name']}”。")
                    kept[name] = {**(moved or {"hidden": False, "opened": None}), "name": name, "place": "", "book_id": "", "title": ""}
                elif got["who"] and kept[name]["book_id"] not in ("", got["who"]["book_id"]):
                    got["notes"].append(f"这个文件夹里原来是另一本《{kept[name]['title']}》，现在换成了这一本。")
            for name, row in kept.items():
                who = seen[name]["who"]
                if who and (name in present or row["book_id"] in ("", who["book_id"])):
                    row.update(book_id=who["book_id"], title=who["title"])
                elif who:
                    seen[name].update(who=None, book=None, problem=f"这个位置现在是另一本书《{who['title']}》，不是登记时的那一本。请重新定位。")
            order = sorted(kept.values(), key=lambda r: (r["name"].startswith(OUTSIDE), r["name"]))
            if order != before and (order or before):
                self._save_if_it_can(order)
        shown = [r for r in order if not r["hidden"]]
        out = []
        for row in shown:
            got, name = seen[row["name"]], row["name"]
            others = [r for r in shown if r["name"] != name and seen[r["name"]]["who"]]
            same_book = [r["name"] for r in others if r["book_id"] == row["book_id"]] if got["who"] else []
            same_title = [r["name"] for r in others if r["title"] == row["title"] and r["book_id"] != row["book_id"]] if got["who"] else []
            notes = list(got["notes"])
            if same_book:
                notes.append(f"和“{'”“'.join(same_book)}”是同一本书的几份拷贝，费用和进度各自记录。不要在两处办理，否则会各自计费。")
            if same_title:
                notes.append(f"和“{'”“'.join(same_title)}”同名，但是不同的书。")
            out.append({"name": name, "place": str(self._place(row)), "inside": not name.startswith(OUTSIDE), "book_id": row["book_id"],
                        "title": row["title"], "last_opened": row.get("opened"), "same_book": same_book, "same_title": same_title,
                        "notes": notes, "problem": got["problem"], "missing": got["missing"], "book": got["book"],
                        "size_bytes": size_of(self._place(row)) if got["who"] else 0})
        return out

    def place_of(self, name: Any, book_id: Any) -> Path | None:
        """列着的这一行放在哪里，现在打不打得开都行；书号要和登记时认下的一样。"""
        with _lock:
            row = next((r for r in self._load() if r["name"] == name and not r["hidden"] and r["book_id"] == book_id), None)
        return None if row is None else self._place(row)

    # --- 改 ---

    def add(self, folder: Path) -> str:
        """登记一个书夹，交回它的叫法。只由读者在本机窗口或命令行里点名，不收网页给的路径。"""
        folder = _checked(folder)
        book = _need(folder)
        with _lock:
            rows = self._load()
            if folder.parent == self.root:
                name = folder.name
                row = next((r for r in rows if r["name"] == name), None)
                if row is not None and row["hidden"]:
                    row["hidden"] = False
                    self._save(rows)
                return name
            row = next((r for r in rows if r["name"].startswith(OUTSIDE) and Path(r["place"]) == folder), None)
            if row is None:
                taken, name, n = {r["name"] for r in rows}, OUTSIDE + folder.name, 1
                while name in taken:
                    n += 1
                    name = f"{OUTSIDE}{folder.name}（{n}）"
                row = {"name": name, "place": str(folder), "opened": None}
                rows.append(row)
            row.update(hidden=False, book_id=book["book_id"], title=book["title"])
            self._save(rows)
            return row["name"]

    def _change(self, name: Any, book_id: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        rows = self._load()
        row = next((r for r in rows if r["name"] == name), None)
        if row is None or row["hidden"]:
            raise ShelfError("列表里没有这本书。")
        if row["book_id"] != book_id:
            raise ShelfError("这一行已经换成别的书了，请刷新书架再试。")
        return rows, row

    def remove(self, name: Any, book_id: Any) -> None:
        """只从列表里拿掉，书和文件一样不动。书架里还在的书记一笔“不列”，不然下次又列出来。"""
        with _lock:
            rows, row = self._change(name, book_id)
            if row["name"].startswith(OUTSIDE) or not is_book(self.root / row["name"]):
                rows.remove(row)
            else:
                row["hidden"] = True
            self._save(rows)

    def relocate(self, name: Any, book_id: Any, folder: Path) -> str:
        """书搬了家，指给它新的位置。书号要一样；原处还打得开的就是拷贝，不算搬家。"""
        folder = _checked(folder)
        book = _need(folder)
        with _lock:
            rows, row = self._change(name, book_id)
            if book["book_id"] != row["book_id"]:
                raise ShelfError(f"这里是《{book['title']}》，和要找的《{row['title']}》不是同一本书（书号不一样）。没有改动。")
            old = _look_at(self._place(row))["who"]
            if old is not None and old["book_id"] == row["book_id"]:
                raise ShelfError("原位置的书还在，也打得开，这里的是一份拷贝。两份都要列出，请用“找回已有书档”，但不要在两处办理。没有改动。")
            opened = row.get("opened")
            rows.remove(row)
            self._save(rows)
            new = self.add(folder)
            if opened:
                self._touch(new, opened)
            return new

    def _touch(self, name: str, when: str) -> None:
        rows = self._load()
        for row in rows:
            if row["name"] == name:
                row["opened"] = when
        self._save_if_it_can(rows)

    def opened(self, name: str) -> None:
        """记下最近打开。"""
        with _lock:
            if all(r["name"] != name for r in self._load()):
                self.rows()  # 书架里刚放进来、还没记过的
            self._touch(name, _when(time.time()))


def _checked(folder: Path) -> Path:
    """认真实位置：给的是联接，就登记它指到的地方。"""
    try:
        folder = Path(folder).resolve()
    except (OSError, RuntimeError) as exc:
        raise ShelfError("这个文件夹打不开。") from exc
    if not is_book(folder):
        raise ShelfError(f"“{folder.name}”里没有新译局的书。要选书自己的那个文件夹，里面有 {BookStore.DB_FILENAME}。")
    return folder


def _look_at(folder: Path) -> dict[str, Any]:
    """这个位置现在是哪本书（who）、几样轻的（book）、看不了的为什么（problem）。"""
    out: dict[str, Any] = {"who": None, "book": None, "problem": "", "notes": [], "missing": False}
    if not is_book(folder):
        why = "文件夹不见了，可能搬走、改名或者删掉了。" if not folder.exists() else "文件夹还在，里面的书不见了。"
        return {**out, "problem": why + "搬走的请重新定位；不要了可以移出书架，不删文件。", "missing": True}
    try:
        with book_app.reading(folder) as store:
            book = brief(store)
        return {**out, "who": {k: book[k] for k in ("book_id", "title")}, "book": book}
    except (book_app.Halt, OSError, sqlite3.Error, StorageError, ValueError, KeyError, d.DraftCheckError) as exc:
        return {**out, "problem": f"这本书现在打不开：{book_app._plain(exc)}"}


def _need(folder: Path) -> dict[str, Any]:
    got = _look_at(folder)
    if got["who"] is None:
        raise ShelfError(got["problem"])
    return got["who"]
