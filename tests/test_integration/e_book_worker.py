"""强关测试子进程：书已办到交底本，走 translate_book、make_web 接着办到网页，到指定处 os._exit 真实强关。

关以前把进程里这时看到的几个数打印出来（没提交的也看得到），外面好和关掉以后库里的比。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]

from tests.e_book_runs import open_book_and_dispatcher, translation_versions
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_draft import adopted
from xinyiju.e_flow import translate_book
from xinyiju.e_publish import make_web
from xinyiju.e_store import web_dir

EXIT_KILLED = 99
WRITING = "web_writing"  # 产品没有这个故障点：暂存写到第几个文件的一半


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-dir", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--kill-at", default="")  # 故障点名；web_writing:第几个文件
    args = ap.parse_args()
    point, _, nth = args.kill_at.partition(":")
    store, fake, disp = open_book_and_dispatcher(Path(args.book_dir), Path(args.ledger))

    def kill() -> None:
        print(json.dumps({"applied": len(adopted(store, "translation_apply")),
                          "versions": sum(translation_versions(store).values())}), flush=True)
        os._exit(EXIT_KILLED)

    def fault(name: str) -> None:
        if name == point:
            kill()

    if point == WRITING:
        real_fsync, written = os.fsync, [0]

        def fsync(fd: int) -> None:
            if any(web_dir(store).glob(".staging-*")):
                written[0] += 1
                if written[0] == int(nth):
                    os.ftruncate(fd, os.fstat(fd).st_size // 2)
                    kill()
            real_fsync(fd)

        os.fsync = fsync

    states = translate_book(store, disp, snapshot=read_snapshot(store), fault_hook=fault)
    made = make_web(store, new=False, fault_hook=fault) if states else None
    disp.close()
    fake.close()
    store.close()
    sys.exit(0 if made else 3)


if __name__ == "__main__":
    main()
