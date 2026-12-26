"""手写小样书：直接摆好照录结果和骑缝，照录之后的步骤走产品自己的调度（plan_draft / dispatch）。

只省掉出图和照录那两步；页图是占位小图，放大图也换成占位（出图本身另有测试考）。
"""

from __future__ import annotations

import hashlib
import json
import unittest
from unittest import mock

from tests import d_book_scripts as scripts
from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import d_deliver, d_doubts, d_draft
from xinyiju.d_flow import ReadDriver
from xinyiju.d_deliver import read_snapshot
from xinyiju.page_images import encode_png_rgb, verify_page_images
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

PAGES = ["p1", "p2", "p3", "p4", "p5"]


def blk(label, text, role="正文", *, note_no="", head="", tail="", belongs=(), box=None, pos="中部"):
    return {"label": label, "role": role, "text": text, "pos": pos, "note_no": note_no,
            "head_stamp": head, "tail_stamp": tail, "belongs_to": list(belongs), "box": box}


def seam(seam_id, prev, join_mode="加一个空格接", prev_role="正文", next_role=None):
    """prev 页与下一页之间的一道骑缝。"""
    nxt = PAGES[PAGES.index(prev) + 1]
    return {
        "seam_id": seam_id, "boundary_id": f"{prev}_{nxt}", "prev_page_id": prev, "next_page_id": nxt,
        "prev_pos": "页底", "prev_role": prev_role, "prev_tail": "前", "next_pos": "页顶",
        "next_role": next_role or prev_role, "next_head": "后", "join_mode": join_mode,
    }


def keep_all(units):
    return scripts.decisions({"doubt_ids": [u["unit_id"] for u in units], "action": "维持"})


def one(action, **fields):
    """一件里的全部疑问合交一条结论。"""
    def build(units):
        return scripts.decisions({"doubt_ids": [u["unit_id"] for u in units], "action": action, **fields})
    return build


def each(*entries):
    """按疑问次序一条一条交结论；多出来的疑问答维持。"""
    def build(units):
        ids = [u["unit_id"] for u in units]
        out = [{"doubt_ids": [i], **e} for i, e in zip(ids, entries)]
        if ids[len(entries):]:
            out.append({"doubt_ids": ids[len(entries):], "action": "维持"})
        return scripts.decisions(*out)
    return build


def doubt(segment_id, quote, position="这段之内", issue="疑问"):
    return {"segment_id": segment_id, "quote": quote, "position": position, "issue": issue, "evidence": "原页"}


def found(*doubts):
    return json.dumps({"doubts": list(doubts)}, ensure_ascii=False)


def insert(after, text, *, page="本页", role="正文", belongs=(), **extra):
    return {"insert_after_unit_id": after, "insert_page": page, "insert_role": role,
            "insert_text": text, "insert_belongs_to": list(belongs), **extra}


class SeededCase(unittest.TestCase):
    """子类用 self.book(...) 摆一本书，self.run_book() 跑到头。"""

    def setUp(self) -> None:
        self.tmp = make_temp_dir("dseed_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.sent: list[str] = []

        def cheap_zoom(store, config, page_id):
            out = []
            for suffix, box in (("a", [0.0, 0.0, 1.0, 0.55]), ("b", [0.0, 0.45, 1.0, 1.0])):
                image_id = f"rz_{page_id}_{suffix}"
                if image_id not in {o.original_id for o in store.list_originals()}:
                    store.add_original(image_id, f"{image_id}.png", encode_png_rgb(bytes(3), 1, 1))
                out.append({"page_id": page_id, "image": image_id, "box": box})
            return out

        def no_render(store, pdf, manifest, config, *, re_render=True):
            return verify_page_images(store, pdf, manifest, config, re_render=False)

        for patcher in (mock.patch.object(d_doubts, "review_zoom_images", cheap_zoom),
                        mock.patch.object(d_deliver, "verify_page_images", no_render)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def book(self, pages, seams=(), *, failed=(), seam_doubts=None, strong=False, unobserved=()) -> None:
        store = BookStore.create_book(
            self.tmp / "book", book_id="b", title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=10_000_000,
            process_models={"reading_review_second": scripts.STRONG} if strong else None,
        )
        pdf = scripts.PDF.read_bytes()
        store.add_original("orig_pdf", "book.pdf", pdf)
        entries = []
        png = encode_png_rgb(bytes(3), 1, 1)
        for i, pid in enumerate(PAGES, start=1):
            store.add_original(f"page_img_{pid}", f"{pid}.png", png)
            entries.append({"page_id": pid, "source_page_no": i, "page_image_original_id": f"page_img_{pid}",
                            "width_px": 1, "height_px": 1, "sha256": hashlib.sha256(png).hexdigest(),
                            "rotation_deg": 0})
        store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content={
            "original_id": "orig_pdf", "original_sha256": hashlib.sha256(pdf).hexdigest(), "page_count": 5,
            "images_complete": True, "pages": entries})
        for pid in PAGES:
            if pid in failed:
                continue
            blocks = pages.get(pid, [])
            store.save_and_adopt_artifact(artifact_id=pid, artifact_kind="transcribe", content={
                "blocks": blocks, "blank": not blocks, "zoom_request": None,
                "seam_doubts": (seam_doubts or {}).get(pid, [])})
        for content in seams:
            store.save_program_artifact(artifact_kind="seam", artifact_id=content["seam_id"], content=content)
        for i in range(4):
            bid = f"{PAGES[i]}_{PAGES[i + 1]}"
            ids = [s["seam_id"] for s in seams if s["boundary_id"] == bid]
            state = "unobserved" if bid in unobserved else "observed_with_seams" if ids else "observed_no_seams"
            store.save_program_artifact(artifact_kind="boundary_status", artifact_id=bid, content={
                "boundary_id": bid, "prev_page_id": PAGES[i], "next_page_id": PAGES[i + 1],
                "state": state, "seam_ids": ids})
        self.store = store
        self.fake, self.disp = scripts.open_dispatcher(store)
        for resource in (store, self.fake, self.disp):
            self.addCleanup(resource.close)

    def run_book(self, answers=None, *, rounds=20) -> None:
        """answers: 单号 → 回件原文或照实发单位现拼回件的函数；断件补问要喂几份就给列表。

        没写的：对校没疑问，复看一律维持。
        """
        answers = answers or {}
        driver = ReadDriver(self.store, self.disp)
        runner = BookRunner(self.disp)
        for _ in range(rounds):
            actions = driver.plan_draft()
            if not actions:
                return
            driver.dispatch(actions)
            for kind, page in actions:
                prefix = {"proofread": "pf", "recheck": "rc"}.get(kind) or f"rv{kind[-2:]}"
                order_id = f"{prefix}_{page}"
                answer = answers.get(order_id)
                if kind.startswith("review"):
                    units = self.disp.get_work_order(order_id)["target_units"]
                    build = answer or keep_all
                    raws = build if isinstance(build, list) else [build]
                    self.fake.enqueue(*[scripts.step(order_id, r if isinstance(r, str) else r(units)) for r in raws])
                else:
                    raws = answer if isinstance(answer, list) else [answer]
                    steps = scripts.proofread(order_id, raws[0])
                    self.fake.enqueue(*steps, *[scripts.step(order_id, r) for r in raws[1:]])
                self.sent.append(order_id)
            runner.run_until_idle()
        self.fail("调度没有收敛")

    # --- 取结果 ---

    def snap(self):
        return read_snapshot(self.store)

    def segment(self, segment_id):
        return self.store.get_adopted_artifact(segment_id, artifact_kind="segment").content

    def texts(self):
        return [s["text"] for s in self.snap()["segments"]]

    def ids(self):
        return [s["segment_id"] for s in self.snap()["segments"]]

    def records(self, status=None):
        found_ = list(d_draft.adopted(self.store, "apply_record").values())
        return [r for r in found_ if status is None or r["status"] == status]

    def versions(self, segment_id):
        return len(self.store.list_artifact_versions(segment_id, artifact_kind="segment"))
