"""用系统自带的窗口选一个文件夹或文件，或者在本机小窗里写一个文件夹，交回路径；取消、关掉、等太久都交回空。

窗口开在单独的子进程里（tkinter 要占住它所在的线程），工作台的服务照常应答。网页只能请本机弹出这个窗口，
从头到尾不收路径。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

WAIT_SECONDS = 600
_one = threading.Lock()  # 同时只开一个，免得两个窗口叠在一起分不清选给谁


class PickerBusy(RuntimeError):
    """已经有一个选择窗口开着。"""


def pick(what: str = "folder", title: str = "", start: Path | None = None, *, wait: float = WAIT_SECONDS) -> Path | None:
    """what 是 folder、file 或 type（自己写文件夹的路径）；title 是窗口标题；start 是先打开哪里。"""
    if what not in ("folder", "file", "type"):
        raise ValueError("只能选文件夹或者文件")
    if not _one.acquire(blocking=False):
        raise PickerBusy("已经有一个选择窗口开着，先在那个窗口里选好或者取消。")
    try:
        hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        done = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), json.dumps([what, title, str(start) if start else ""])],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=wait, **hidden)
        if done.returncode != 0:
            raise RuntimeError("这台电脑上打不开选择窗口。")
        chosen = json.loads(done.stdout)
        return Path(chosen) if chosen else None
    except subprocess.TimeoutExpired:
        return None
    finally:
        _one.release()


def _window(what: str, title: str, start: str) -> str:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    if what == "type":
        return _typed(root, title, start)
    root.withdraw()
    root.attributes("-topmost", True)  # 不然会藏在浏览器后面
    ask = filedialog.askdirectory if what == "folder" else filedialog.askopenfilename
    given = {"parent": root, "title": title or None, "initialdir": start or None}
    chosen = ask(**({**given, "mustexist": True} if what == "folder" else given))
    root.destroy()
    return str(chosen) if chosen else ""


def folder_fault(text: str) -> str:
    """写下的这一行当不当得了目标文件夹；空字是当得了。只认这台电脑上已经有的，不替读者新建，也不去碰网上邻居。"""
    if not text:
        return "还没有写。"
    if text.startswith(("\\\\", "//")) or not os.path.isabs(text) or not os.path.splitdrive(text)[0]:
        return "请从盘符写起，照资源管理器地址栏里的样子写全；网络位置不收。"
    return "" if os.path.isdir(text) else "没有这个文件夹。只认已经有的，请先建好，或者改一改。"


def _typed(root, title: str, start: str) -> str:
    """自己写路径的小窗。写的只交给起它的程序，网页看不到这个格子。"""
    from tkinter import ttk

    got = []
    root.title(title or "写一个文件夹")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    box = ttk.Frame(root, padding=18)
    box.grid()
    ttk.Label(box, text="照资源管理器地址栏里的样子，从盘符起写全。只写到文件夹，文件名由程序定，同名的不覆盖。").grid(columnspan=2, sticky="w")
    line = ttk.Entry(box, width=70)
    line.insert(0, start)
    line.grid(row=1, columnspan=2, pady=10, sticky="we")
    said = ttk.Label(box, wraplength=480)
    said.grid(row=2, columnspan=2, sticky="w")

    def confirm(_=None) -> None:
        text = line.get().strip().strip('"').strip()  # 从资源管理器“复制文件地址”来的带着引号
        said["text"] = folder_fault(text)
        if not said["text"]:
            got.append(text)
            root.destroy()

    ttk.Button(box, text="就放这里", command=confirm).grid(row=3, column=0, pady=(10, 0), sticky="e")
    ttk.Button(box, text="取消", command=root.destroy).grid(row=3, column=1, pady=(10, 0), sticky="e")
    line.bind("<Return>", confirm)
    line.focus_force()
    root.mainloop()
    return got[0] if got else ""


if __name__ == "__main__":
    print(json.dumps(_window(*json.loads(sys.argv[1]))))  # 纯 ASCII，不受控制台编码影响
