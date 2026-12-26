"""制作请求的强杀子进程：照“请求 → 暂存 → 发布”走，到指定点立即退出（退出码 99），不做任何收尾。

make_once、carry_on 两个函数也给测试在本进程里直接用；它们只按 e_store 的次序调存取函数，不是 e_publish 的出网页流程。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from xinyiju.e_store import (  # noqa: E402
    begin_web_request,
    production_digest,
    publish_requested_web,
    recover_requested_web,
    resume_web_request,
    stage_requested_web,
)
from xinyiju.storage import BookStore  # noqa: E402

SNAPSHOT = 1
FILES = {
    "a": {"index.html": "<!doctype html><p>假网页</p>".encode("utf-8"), "pages/p1.png": b"fake-png"},
    "b": {"index.html": "<!doctype html><p>另一份假网页</p>".encode("utf-8"), "pages/p1.png": b"fake-png"},
}
RECORD = {"segments": {"U0001": {"state": "译成", "translation_version_id": 1}}, "figures": {}}
# 两份制作依据：第二份多确认了一处没校完
DIGESTS = {
    "a": production_digest({"书名": "假书", "没校完": [], "确认": []}),
    "b": production_digest({"书名": "假书", "没校完": ["U0021"], "确认": ["U0021"]}),
}


def _quiet(_: str) -> None:
    return None


def make_once(
    store: BookStore, *, digest: str = "a", files: str = "a", hook: Callable[[str], None] = _quiet
) -> str:
    """一次明确的新制作：先存请求，再写暂存，再发布。"""
    basis = {"snapshot_version_id": SNAPSHOT, "input_digest": DIGESTS[digest]}
    hook("before_request")
    request = begin_web_request(store, **basis)
    hook("after_request")
    staged = stage_requested_web(store, request, FILES[files], **basis)
    hook("web_staged")
    return publish_requested_web(store, staged, request, fault_hook=hook, **basis, **RECORD)


def carry_on(
    store: BookStore, *, digest: str = "a", files: str = "a", hook: Callable[[str], None] = _quiet
) -> str:
    """重开后继续：取回保存的请求，认得回就认回，认不回才从暂存做起。不另开请求。"""
    basis = {"snapshot_version_id": SNAPSHOT, "input_digest": DIGESTS[digest]}
    request, _ = resume_web_request(store, **basis)
    name = recover_requested_web(store, request, **basis)
    if name is None:
        staged = stage_requested_web(store, request, FILES[files], **basis)
        hook("web_staged")
        name = publish_requested_web(store, staged, request, fault_hook=hook, **basis, **RECORD)
    return name


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-dir", required=True)
    parser.add_argument("--job", choices=["make", "continue"], required=True)
    parser.add_argument("--kill-at", default="")
    parser.add_argument("--digest", choices=sorted(DIGESTS), default="a")
    parser.add_argument("--files", choices=sorted(FILES), default="a")
    args = parser.parse_args()

    def hook(point: str) -> None:
        if point == args.kill_at:
            os._exit(99)

    store = BookStore.open_book(args.book_dir)
    # 事务提交前后也能关：点名写成 tx_before_commit、tx_after_commit
    store.set_tx_fault_hook(lambda point: hook(f"tx_{point}"))
    job = make_once if args.job == "make" else carry_on
    print(job(store, digest=args.digest, files=args.files, hook=hook))
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
