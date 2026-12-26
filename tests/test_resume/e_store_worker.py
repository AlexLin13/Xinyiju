"""译文和网页存取的强杀子进程：到指定点立即退出（退出码 99），不做任何收尾。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from xinyiju.d_draft import writing  # noqa: E402
from xinyiju.e_store import publish_web, save_revised_translation, stage_web  # noqa: E402
from xinyiju.storage import BookStore  # noqa: E402

WEB_FILES = {"index.html": "<!doctype html><p>假网页</p>".encode("utf-8"), "pages/p1.png": b"fake-png"}
WEB_RECORD = {
    "snapshot_version_id": 1,
    "segments": {"U0001": {"state": "译成", "translation_version_id": 1}},
    "figures": {},
}


def apply_once(store: BookStore, base_version_id: int) -> None:
    """一次落笔：译文新版和落笔记录在同一个事务里。"""
    with writing(store) as w:
        after = save_revised_translation(
            w, segment_id="U0001", base_version_id=base_version_id, translation="改过的假译。"
        )
        w.save("translation_apply", "a1", {
            "apply_id": "a1", "segment_id": "U0001", "review_order_id": "trv1", "decision_id": "dec_1",
            "decision_version_id": 1, "doubt_ids": ["Q1"], "action": "改字", "status": "已落", "reason": "",
            "before_version_id": base_version_id, "after_version_id": after,
        }, "apply")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-dir", required=True)
    parser.add_argument("--job", choices=["apply", "web"], required=True)
    parser.add_argument("--kill-at", default="")
    parser.add_argument("--production", default="job-1")
    args = parser.parse_args()

    def hook(point: str) -> None:
        if point == args.kill_at:
            os._exit(99)

    store = BookStore.open_book(args.book_dir)
    if args.job == "apply":
        base = store.get_adopted_artifact("U0001", artifact_kind="translation").version_id
        store.set_tx_fault_hook(hook)
        apply_once(store, base)
    else:
        staged = stage_web(store, WEB_FILES)
        hook("web_staged")
        publish_web(store, staged, production_id=args.production, fault_hook=hook, **WEB_RECORD)
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
