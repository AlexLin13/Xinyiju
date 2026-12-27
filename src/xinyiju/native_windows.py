"""本机原生小窗：填钥匙、点选一个文件。

工作台的网页碰不到钥匙和路径，所以由它另起一个子进程弹窗，结果只从管道交回；窗开着多久都不耽误工作台别的请求。
命令行自己也能直接弹填钥匙的窗。
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from . import credentials
from .credentials import KeyProblem, Secret

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "book.py"
CHILD_FLAG = "--小窗"  # 只给工作台起子进程用，写法里不列
WAIT_SECONDS = 15 * 60
PICTURES = ("png", "jpg", "jpeg", "webp", "tif", "tiff")
SOURCES = ("pdf", *PICTURES, "txt", "docx", "epub")
MANY = ("images",)  # 一次点选好几份的
FILES = {  # 点选哪一种文件 → 窗上的话、只列哪些
    "pdf": ("选择 PDF", [("PDF", "*.pdf")]),
    "source": ("选择原书", [("支持的原书", " ".join(f"*.{x}" for x in SOURCES)), ("全部文件", "*.*")]),
    "images": ("选择这本书的页图，可以多选，按文件名里的数字排序", [("页图", " ".join(f"*.{x}" for x in PICTURES))]),
    "ledger": ("指出这本样书开办时用的那份收件记录", [("收件记录", "*.sqlite3"), ("全部文件", "*.*")]),
    "renew": ("选择模型资料文件", [("资料文件", "*.json"), ("全部文件", "*.*")]),
}


class KeyForm:
    """填钥匙的窗。格子里只显示圆点；确认、取消以后都清空。"""

    def __init__(self, root: Any, *, may_keep_in_memory: bool, name: str = "deepseek", label: str = "DeepSeek") -> None:
        import tkinter as tk
        from tkinter import ttk

        self.root, self.secret, self.kept, self.name = root, None, "", name
        root.title(f"新译局：填写 {label} 的 API 密钥")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.cancel)
        box = ttk.Frame(root, padding=18)
        box.grid()
        ttk.Label(box, text=f"API 密钥只留在这台电脑上，只在向 {label} 发送请求时使用。这里不显示内容。").grid(columnspan=3, sticky="w")
        self.entry = ttk.Entry(box, show="●", width=52)
        self.entry.grid(row=1, columnspan=3, pady=10, sticky="we")
        self.entry.bind("<Return>", lambda _: self.confirm())
        self.where = tk.StringVar(root, "memory" if may_keep_in_memory else "manager")
        if may_keep_in_memory:
            ttk.Radiobutton(box, text="仅本次使用：不保存，关闭工作台后需要重新填写", variable=self.where, value="memory").grid(row=2, columnspan=3, sticky="w")
        ttk.Radiobutton(box, text="存到这台电脑：放进 Windows 凭据管理器", variable=self.where, value="manager").grid(row=3, columnspan=3, sticky="w")
        self.said = ttk.Label(box, wraplength=440)
        self.said.grid(row=4, columnspan=3, pady=8, sticky="w")
        ttk.Button(box, text="从一份 Word 文档里取…", command=self.pick).grid(row=5, column=0, sticky="w")
        ttk.Button(box, text="取消", command=self.cancel).grid(row=5, column=1, sticky="e")
        ttk.Button(box, text="确认", command=self.confirm).grid(row=5, column=2, sticky="e")

    def pick(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(parent=self.root, title="选择写有 API 密钥的 Word 文档", filetypes=[("Word 文档", "*.docx")])
        if path:
            self.take(Path(path))

    def take(self, path: Path) -> None:
        try:
            found = credentials.from_docx(path, self.name)
        except KeyProblem as exc:
            self.said["text"] = f"{exc}。"
            return
        self.entry.delete(0, "end")
        self.entry.insert(0, found.reveal())
        self.said["text"] = "已填入上面的格子，点“确认”以后生效。"

    def confirm(self) -> None:
        try:
            secret = credentials.check(self.entry.get(), self.name)
            if self.where.get() == "manager":
                credentials.save(self.name, secret)
        except KeyProblem as exc:
            self.said["text"] = f"{exc}。"
            return
        self.secret, self.kept = secret, self.where.get()
        self._shut()

    def cancel(self) -> None:
        self._shut()

    def _shut(self) -> None:
        self.entry.delete(0, "end")
        self.root.destroy()


def _root() -> Any:
    import tkinter as tk

    root = tk.Tk()
    root.attributes("-topmost", True)  # 从后台弹出来，免得压在浏览器底下找不到
    return root


def ask_key(*, may_keep_in_memory: bool, name: str = "deepseek", label: str = "DeepSeek") -> tuple[Secret | None, str]:
    """弹窗等读者填。交回（钥匙，留在哪里：memory、manager）；取消的是（空，空字）。要在主线程里调。"""
    root = _root()
    form = KeyForm(root, may_keep_in_memory=may_keep_in_memory, name=name, label=label)
    form.entry.focus_force()
    root.mainloop()
    return form.secret, form.kept


def child(kind: str, name: str = "deepseek", label: str = "DeepSeek") -> dict[str, Any]:
    """子进程这一头。存进凭据管理器的，钥匙不再往回传。"""
    if kind == "key":
        secret, kept = ask_key(may_keep_in_memory=True, name=name, label=label)
        return {"kept": kept, **({"key": secret.reveal()} if secret and kept == "memory" else {})}
    from tkinter import filedialog

    title, types = FILES[kind]
    root = _root()
    root.withdraw()
    if kind in MANY:
        paths = filedialog.askopenfilenames(parent=root, title=title, filetypes=types)
        root.destroy()
        return {"paths": list(paths)}
    path = filedialog.askopenfilename(parent=root, title=title, filetypes=types)
    root.destroy()
    return {"path": path or ""}


def ask_child(kind: str, *extra: str) -> dict[str, Any]:
    """工作台这一头：起子进程弹窗，等它交回。钥匙只走这条管道，不上命令行，也不落盘。"""
    quiet: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    done = subprocess.run([sys.executable, str(SCRIPT), "连接", CHILD_FLAG, kind, *extra], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=WAIT_SECONDS, check=False, **quiet)
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise KeyProblem("填写窗口没有打开，或者中途关闭了") from None


class Window:
    """工作台正开着的那一个小窗。另起一条线等它，等的时候工作台照常。"""

    def __init__(self, kind: str, done: Callable[[dict[str, Any]], str], ask: Callable[[str], dict[str, Any]] | None = None) -> None:
        self.kind, self.said = kind, ""
        self._done, self._ask = done, ask or ask_child
        self._thread = threading.Thread(target=self._wait, daemon=True)
        self._thread.start()

    def _wait(self) -> None:
        try:
            self.said = self._done(self._ask(self.kind))
        except subprocess.TimeoutExpired:
            self.said = "窗口太久没有填写，已关闭。"
        except Exception as exc:  # noqa: BLE001 - 只说固定的话，免得把内容带出来
            self.said = f"{exc}。" if isinstance(exc, KeyProblem) else f"没有办成（{type(exc).__name__}）。"

    def join(self, seconds: float) -> None:
        self._thread.join(seconds)

    def facts(self) -> dict[str, Any]:
        return {"kind": self.kind, "open": self._thread.is_alive(), "said": self.said}
