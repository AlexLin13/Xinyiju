"""造只读初态母本：在派生的隔离副本里走产品自己的命令，办到要停的那一步，退干净，存成母本。不开窗口。

python 造初态.py --产品 <产品目录> [只造哪几个…]        放在 模拟/inner 里跑，和 模拟.py 用同一套派生、护栏、服务。
每个初态写明：拿哪个剧本造、停在哪、预期请求数、双击以后该看见什么。书怎样坏由这里动手，坏在哪也写进说明。
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

_spec = importlib.util.spec_from_file_location("moni", Path(__file__).with_name("模拟.py"))
m: Any = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(m)  # type: ignore[union-attr]


class Hand:
    """在一份派生副本里敲产品命令。退出码对不上当场停。"""

    def __init__(self, source: Path, play: str, *, key: bool = True) -> None:
        args = argparse.Namespace(product=str(source), play=play, state="空架", key=key)
        self.run, self.env, self.connection = m.ready(args)
        self.shelf = self.run / "家" / "新译局书架"
        self.shelf.mkdir(exist_ok=True)
        self.book = self.shelf / "潮磨札记"

    def tell(self, *words: Any, code: int) -> str:
        done = subprocess.run([m.python(self.run), "scripts/book.py", *map(str, words)], cwd=self.run / "程序" / "程序", capture_output=True, check=False,
                              stdin=subprocess.DEVNULL, env={**self.env, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
        said = (done.stdout + done.stderr).decode("utf-8", "replace")
        if done.returncode != code:
            raise m.Stop(f"{words[0]} 的退出码是 {done.returncode}，要 {code}：{said[-1500:]}")
        return said

    def confirm(self, *words: Any, code: int) -> str:
        """先看单子，再照单子末尾给的那一行带码确认。"""
        said = self.tell(*words, code=0)
        line = [x for x in said.splitlines() if "--码" in x][-1]
        asked = [w.strip('"') for w in shlex.split(line, posix=False)]
        return self.tell(*asked[asked.index(next(w for w in asked if w.endswith("book.py"))) + 1:], code=code)

    def to_quote(self) -> None:
        pdf = self.run / "家" / "Notes from the Tide Mill.pdf"
        self.tell("委托", pdf, self.book, "--型号", f"{self.connection}/moni-1", "--上限", "800K", "--试读", 2, "--批处理", "都即时", code=7)
        self.confirm("开工单", self.book, code=7)

    def play(self, name: str) -> None:
        m.change_play(argparse.Namespace(name=name))

    def find(self, words: str) -> tuple[str, str]:
        """译文里有这几个字的那一段：段号和现在的版。"""
        lines = self.tell("看段", self.book, code=0).splitlines()
        head = lines[next(n for n, x in enumerate(lines) if words in x) - 1]  # 段号和版在译文的上一行
        number, version = re.search(r"(U\d+)〔.*版 ([^\s〕]+)〕", head).groups()  # type: ignore[union-attr]
        return number, version

    def keep(self, name: str, words: str, play: str) -> None:
        m.finish(None)
        m.freeze(argparse.Namespace(name=name, words=words, play=play))


def empty(source: Path) -> None:
    Hand(source, "正常", key=False).keep("空架首办", "什么书都还没有，连接已经放好，钥匙还没有填。样书在用户目录里。", "正常")


def interrupted(source: Path) -> None:
    hand = Hand(source, "没有回音")
    hand.to_quote()
    hand.confirm("报价", hand.book, code=3)
    hand.keep("处理中断", "翻译有一件发出去没有回音，已经停发，等你决定。换过剧本，再发的会照常回。", "正常")


def readable(source: Path) -> None:
    hand = Hand(source, "注释统筹办不成")
    hand.to_quote()
    hand.confirm("报价", hand.book, code=0)
    hand.keep("已可读有注待补", "正文已经能读能带走；注释统筹没有办成，AI 注还欠着。剧本已换回正常，可以补办。", "正常")


def damaged(source: Path) -> None:
    hand = Hand(source, "正常")
    hand.to_quote()
    hand.confirm("报价", hand.book, code=0)
    number, version = hand.find("大霜冻那年")
    hand.tell("改译文", hand.book, number, "--版", version, "--换", "四十一天=整整四十一天", code=0)
    picture = sorted((hand.book / "web" / "v0002").rglob("*.png"))[0]
    picture.write_bytes(picture.read_bytes()[: picture.stat().st_size // 2])
    hand.keep("改书和修复", f"八页办完，出过两版。最新一版 v0002 里的 {picture.name} 被截去一半，v0001 是好的。可以试改书，也可以试修复。", "正常")


STATES: dict[str, Callable[[Path], None]] = {"空架首办": empty, "处理中断": interrupted, "已可读有注待补": readable, "改书和修复": damaged}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser()
    parser.add_argument("--产品", dest="product", required=True)
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    for name in args.names or STATES:
        try:
            STATES[name](m.product(args.product))
        except m.Stop as exc:
            print(f"“{name}”没有造成：{exc}")
            if (run := m.current()) is not None:
                m.stop_service(run)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
