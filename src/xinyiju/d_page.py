"""读页的头两道：开骑缝、照录，怎样派工、怎样续办。

下一轮派什么，每次都从已经存下的事实（应办页单、页界状态、骑缝、照录成果）算，不靠内存进度。
"""

from __future__ import annotations

import re
from functools import cached_property
from typing import Any

from . import d_draft as d
from . import d_phase
from .config import DEFAULT_PAGE_IMAGE_CONFIG, PageImageConfig
from .page_images import PdfRenderError, crop_zoom, same_picture, verify_page_images
from .registry import PROGRAM_ARTIFACT_REGISTRY, WorkUnit
from .storage import TERMINAL_ORDER_STATUSES, OriginalImmutableError


class PageDriver:
    """开骑缝与照录的派工、收件、发骑缝号、分半章、裁图补给。"""

    def __init__(
        self,
        store: Any,
        dispatcher: Any,
        *,
        config: PageImageConfig = DEFAULT_PAGE_IMAGE_CONFIG,
        fault_hook: Any = None,
    ) -> None:
        self.store = store
        self.dispatcher = dispatcher
        self.config = config
        self.fault_hook = fault_hook

    @cached_property
    def phase(self) -> d_phase.Phase:
        """现在办到第几趟；记录改过以后由改的人清掉重取。"""
        return d_phase.current(self.store)

    # --- 从存下的事实取状态 ---

    def manifest(self, artifact_id: str = "book") -> dict[str, Any]:
        rec = self.store.get_adopted_artifact(artifact_id, artifact_kind="page_manifest")
        if rec is None:
            raise RuntimeError("还没有应办页单")
        return rec.content

    def boundaries(self) -> list[tuple[str, str, str]]:
        """这一趟要看的页界：两头至少有一页归这一趟抄。"""
        pages = [p["page_id"] for p in self.manifest()["pages"]]
        return [(f"{a}_{b}", a, b) for a, b in zip(pages, pages[1:]) if a in self.phase.pages or b in self.phase.pages]

    def _has_order(self, order_id: str) -> bool:
        return self._order_status(order_id) is not None

    def _order_status(self, order_id: str) -> str | None:
        return d.order_status(self.store, order_id)

    def copy_order(self, page_id: str) -> str:
        original = self.phase.copy_order(page_id)
        if self.phase.kind == d_phase.FORMAL and self._order_status(original) == "failed":
            if self.dispatcher.get_work_order(original)["round_no"] < self.phase.round_no(d_phase.R_COPY):
                return f"tr{self.phase.number}_{page_id}"
        return original

    def page_image_id(self, page_id: str) -> str:
        for p in self.manifest()["pages"]:
            if p["page_id"] == page_id:
                return str(p["page_image_original_id"])
        raise KeyError(page_id)

    def page_no(self, page_id: str) -> int:
        for p in self.manifest()["pages"]:
            if p["page_id"] == page_id:
                return int(p["source_page_no"])
        raise KeyError(page_id)

    def boundary_terminal(self, boundary_id: str) -> bool:
        """观察单已经交了、没办成或者作废，这道页界才算有交代；待派/在办/结果不明/没受理都跳过继续等。"""
        return self._order_status(f"seam_{boundary_id}") in TERMINAL_ORDER_STATUSES

    def _page_ready(self, page_id: str) -> bool:
        """前后两道页界都有交代（接续观察单已终态：办成或没办成）才派这一页。"""
        for bid, prev, nxt in self.boundaries():
            if prev == page_id or nxt == page_id:
                if not self.boundary_terminal(bid):
                    return False
        return True

    def page_stamps(self, page_id: str) -> list[dict[str, str]]:
        """从已开的骑缝里取发给本页的半章清单（没有半章就空列表）。缝是别的趟开的也一样发。

        连同接续观察看到的本页这一头：什么身份、在哪里、印着哪几个字、怎样接。光给号，模型会当成印在书页上的记号去找。
        """
        stamps: list[dict[str, str]] = []
        for c in d.adopted(self.store, "seam").values():
            for page, half, position, side, words in ((c["prev_page_id"], "前", "tail", "prev", "prev_tail"),
                                                      (c["next_page_id"], "后", "head", "next", "next_head")):
                if page == page_id:
                    stamps.append({"seam_id": c["seam_id"], "stamp_id": f"{c['seam_id']}_{half}", "position": position,
                                   "role": c[f"{side}_role"], "pos": c[f"{side}_pos"], "words": c[words], "join_mode": c["join_mode"]})
        return stamps

    # --- 下一轮派什么（从存下的事实算） ---

    def plan(self) -> list[tuple[str, str]]:
        # 每次打开、每次派活以前，先核页单齐不齐、每张图读不读得出、校验值对不对；有问题就停下
        self._verify_images()
        # 每次打开，先把收到还没处理的处理完，再算下一轮派什么；已经补过的局部图也在这里重核
        self._process_seams()
        self._process_transcribe_zoom()
        actions: list[tuple[str, str]] = []
        # 1. 开骑缝：先补还没派过（无单）的页界；漏派了一道，这一轮只补那一道，不同时派照录
        missing_seams = [bid for bid, _p, _n in self.boundaries() if not self._has_order(f"seam_{bid}")]
        if missing_seams:
            return [("seam_observe", bid) for bid in missing_seams]
        # 2. 应办页单上的全部页界都有了交代，才派照录
        if not all(self.boundary_terminal(bid) for bid, _p, _n in self.boundaries()):
            return actions
        for pid in self.phase.pages:
            if self._has_order(self.copy_order(pid)):
                continue
            if self._page_ready(pid):
                actions.append(("transcribe", pid))
        return actions

    def dispatch(self, actions: list[tuple[str, str]], *, round_no: int | None = None) -> int:
        round_no = self.phase.round_no(d_phase.R_SEAM) if round_no is None else round_no
        # 真正派活以前再核一次页图和局部图（列计划时核过，列完到派之间图可能坏）
        self._verify_images()
        self._process_transcribe_zoom()
        n = 0
        for kind, oid in actions:
            if kind == "seam_observe":
                self._dispatch_seam_observe(oid, round_no)
            else:
                self._dispatch_transcribe(oid, round_no + 1)  # 照录用下一个轮号
            n += 1
        return n

    def _dispatch_seam_observe(self, boundary_id: str, round_no: int) -> None:
        prev_pid, nxt_pid = boundary_id.split("_", 1)
        images = [self.page_image_id(prev_pid), self.page_image_id(nxt_pid)]
        self.dispatcher.create_work_order(
            order_id=f"seam_{boundary_id}",
            round_no=round_no,
            process_name="seam_observe",
            units=[WorkUnit(boundary_id)],
            max_cost_micros=100_000,
            step_materials={
                "step1": {"prev_page_image": images[0], "next_page_image": images[1]}
            },
            **d.basis(images),
        )

    def _dispatch_transcribe(self, page_id: str, round_no: int) -> None:
        image, stamps = self.page_image_id(page_id), self.page_stamps(page_id)
        self.dispatcher.create_work_order(
            order_id=self.copy_order(page_id),
            round_no=round_no,
            process_name="transcribe",
            units=[WorkUnit(page_id)],
            max_cost_micros=100_000,
            step_materials={
                "step1": {"full_page": image, "expected_stamps": stamps, **d.shared_notes(self.store)}
            },
            **d.basis([image], seam=[s["seam_id"] for s in stamps]),
        )

    # --- 收件后处理 ---

    def process_results(self) -> bool:
        self._process_seams()
        supplied_zoom = self._process_transcribe_zoom()
        self._record_page_progress()
        return supplied_zoom

    def _record_page_progress(self) -> None:
        """每页照录办没办成，写明挂账（写进 page_progress，不只从派工单状态看）。内容没变就不存；对校写进来的字段不盖掉。"""
        for pid in self.phase.pages:
            status = self._order_status(self.copy_order(pid))
            if status == "completed":
                state = "办完"
            elif status in TERMINAL_ORDER_STATUSES:  # 没办成、作废
                state = "没办成"
            elif status is None:
                state = "还没派"
            else:
                state = "在办"
            existing = self.store.get_adopted_artifact(pid, artifact_kind="page_progress")
            if existing is not None and existing.content.get("transcribe_state") == state:
                continue  # 没变化，不存
            content = {
                "page_id": pid,
                "transcribe_state": state,
                "page_content_kind": "unknown",
                "proofread_state": "还没对校",
                "handling_count": 0,  # 数的是对校以后的办理，这里还没对校，写 0
                "recheck_done": False,
            }
            if existing is not None:
                # 缝书和对校以后写进来的字段，这里不许盖掉
                content = {**existing.content, "transcribe_state": state}
            self.store.save_program_artifact(
                artifact_kind="page_progress",
                artifact_id=pid,
                content=content,
                reason="record_progress",
            )

    def _verify_images(self) -> None:
        """派活前核页单齐不齐、每张图读不读得出、校验值对不对；有问题就停下，说出是哪一页。"""
        manifest = self.manifest()
        problems = verify_page_images(self.store, b"", manifest, self.config, re_render=False)
        if problems:
            raise PdfRenderError("页图核对不过：" + "；".join(problems))

    def _process_seams(self) -> None:
        boundaries = self.boundaries()
        # 1. 没办成/作废：仍记“还没看”，不写成“没有接续”；没变化就不存（让两边的页可以照录）
        for bid, prev_pid, nxt_pid in boundaries:
            existing = self.store.get_adopted_artifact(bid, artifact_kind="boundary_status")
            if existing is not None and existing.content.get("state") in ("observed_no_seams", "observed_with_seams"):
                continue
            status = self._order_status(f"seam_{bid}")
            if status is None or status not in TERMINAL_ORDER_STATUSES:
                # 还没派、待派、在办、结果不明、没受理：跳过，继续等
                continue
            if status != "completed" and existing is None:
                self._save_boundary(bid, prev_pid, nxt_pid, "unobserved", [])

        # 2. 应办页单上的全部页界都有了交代，才一起发骑缝号，按书里的次序发（有一道来得晚，号的次序也不变）
        if not all(self.boundary_terminal(bid) for bid, _p, _n in boundaries):
            return
        for bid, prev_pid, nxt_pid in boundaries:
            existing = self.store.get_adopted_artifact(bid, artifact_kind="boundary_status")
            if existing is not None and existing.content.get("state") in ("observed_no_seams", "observed_with_seams"):
                continue  # 已发过号，不重复
            status = self._order_status(f"seam_{bid}")
            if status != "completed":
                continue  # 没办成/作废，不发号
            art = self.store.get_adopted_artifact(bid, artifact_kind="seam_observe")
            if art is None:
                continue
            seams = art.content.get("seams") or []
            # 一道页界的骑缝和页界情况一次存成，不留半份
            self._save_seams_and_boundary_atomically(
                bid,
                prev_pid,
                nxt_pid,
                seams,
                "observed_with_seams" if seams else "observed_no_seams",
            )

    def _save_seams_and_boundary_atomically(
        self,
        boundary_id: str,
        prev_pid: str,
        nxt_pid: str,
        seams: list[dict[str, Any]],
        state: str,
    ) -> None:
        seam_ids: list[str] = []
        with self.store.immediate_transaction() as conn:
            for sm in seams:
                sid = self._next_seam_id_in_conn(conn)
                content = {
                    "seam_id": sid,
                    "boundary_id": boundary_id,
                    "prev_page_id": prev_pid,
                    "next_page_id": nxt_pid,
                    "prev_pos": sm.get("prev_pos"),
                    "prev_role": sm.get("prev_role"),
                    "prev_tail": sm.get("prev_tail"),
                    "next_pos": sm.get("next_pos"),
                    "next_role": sm.get("next_role"),
                    "next_head": sm.get("next_head"),
                    "join_mode": sm.get("join_mode"),
                }
                PROGRAM_ARTIFACT_REGISTRY.validate("seam", content)
                vid = self.store.append_artifact_version_in_tx(
                    conn, artifact_id=sid, artifact_kind="seam", content=content
                )
                self.store.set_adopted_version_in_tx(
                    conn, artifact_kind="seam", artifact_id=sid, version_id=vid, reason="open_seams"
                )
                seam_ids.append(sid)
            if self.fault_hook is not None:
                self.fault_hook("after_seams_before_boundary")
            boundary_content = {
                "boundary_id": boundary_id,
                "prev_page_id": prev_pid,
                "next_page_id": nxt_pid,
                "state": state,
                "seam_ids": seam_ids,
            }
            PROGRAM_ARTIFACT_REGISTRY.validate("boundary_status", boundary_content)
            vid = self.store.append_artifact_version_in_tx(
                conn, artifact_id=boundary_id, artifact_kind="boundary_status", content=boundary_content
            )
            self.store.set_adopted_version_in_tx(
                conn,
                artifact_kind="boundary_status",
                artifact_id=boundary_id,
                version_id=vid,
                reason="open_seams",
            )

    def _save_boundary(self, boundary_id: str, prev_pid: str, nxt_pid: str, state: str, seam_ids: list[str]) -> None:
        self.store.save_program_artifact(
            artifact_kind="boundary_status",
            artifact_id=boundary_id,
            content={
                "boundary_id": boundary_id,
                "prev_page_id": prev_pid,
                "next_page_id": nxt_pid,
                "state": state,
                "seam_ids": seam_ids,
            },
        )

    def _next_seam_id_in_conn(self, conn: Any) -> str:
        row = conn.execute("SELECT COUNT(*) AS c FROM adopted_versions WHERE artifact_kind = 'seam'").fetchone()
        return f"S{int(row['c']) + 1:03d}"

    def _process_transcribe_zoom(self) -> bool:
        """照录第一步要求放大时：按页单记的原件编号自己取 PDF、裁局部图、补进原件区、补给第二步。

        已经补给第二步的，恢复和发出以前都要核：指的还是这一页的局部图，存着的和登记的校验值一样；不对就停，说出是哪一页。
        不重裁来比，清晰度和放宽多少的默认值改了，补过的那张还是当初那张。
        """
        supplied = False
        original_id = self.manifest()["original_id"]
        pdf_bytes = self.store.read_original_bytes(original_id)
        for pid in self.phase.pages:
            order_id = self.copy_order(pid)
            if self._order_status(order_id) in (None, *TERMINAL_ORDER_STATUSES):
                continue  # 没有单子或已经办结；结果不明、等着补发的照样要核
            order = self.dispatcher.get_work_order(order_id)
            if order["current_step"] != 2:
                continue
            zoom_req: dict[str, Any] | None = None
            for h in order["step_history"] or []:
                if isinstance(h, dict) and h.get("step_no") == 1:
                    payload = h.get("payload") or {}
                    if isinstance(payload, dict) and payload.get("zoom_request"):
                        zoom_req = payload["zoom_request"]
            if zoom_req is None:
                continue
            step2 = (order.get("step_materials") or {}).get("step2") or {}
            if "zoom_crop" in step2:
                if not re.fullmatch(rf"zoom\d*_{pid}", step2["zoom_crop"]):  # 从前重抄的单子也用头一张的图号
                    raise PdfRenderError(f"第 {pid} 页局部图材料指向别的原件")
                try:
                    self.store.read_original_bytes(step2["zoom_crop"])
                except Exception as exc:  # noqa: BLE001
                    raise PdfRenderError(f"第 {pid} 页局部图丢了或坏了：{exc}") from exc
                continue
            box = [zoom_req["x1"], zoom_req["y1"], zoom_req["x2"], zoom_req["y2"]]
            crop = crop_zoom(pdf_bytes, self.page_no(pid), box, self.config)
            crop_id = f"zoom{order_id.removeprefix('tr')}"  # 另起一张单重抄的，图也另存，不和头一张撞
            try:
                self.store.add_original(crop_id, f"{pid}_zoom.png", crop.png_bytes)
            except OriginalImmutableError:
                existing_crop = self.store.read_original_bytes(crop_id)
                if not same_picture(existing_crop, crop.png_bytes):
                    raise PdfRenderError(f"局部图 {crop_id} 已存在但内容不同，不放过")
            self.dispatcher.supply_step_materials(order_id, 2, {"zoom_crop": crop_id})
            supplied = supplied or order["status"] == "pending"
        return supplied
