"""续办模块。

核心原则：不另写一套恢复程序。
程序每次启动和正常办书共用同一条推进逻辑：
1. 把已死亡进程遗留的 in_flight 发送转为结果不明（不误伤存活并发进程）；
2. 收下外部已送达的迟件/在途回件，优先处理所有已落盘尚未处理的回件（即使全书已停或暂停，已发出的照收照记账）；
3. 核对缺失费用的预估账更正与结果不明的查询/超时收场；交出去的批到时候去问，有结果的取回入账；
4. 检查全书是不是停着、暂停着；若停着或暂停着，绝不发起任何新发送；
5. 只有确实该发送、又没停的，才过闸领活发送；选了走批处理的整批交，别的照旧一件件发。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from .connector import ModelConnector
from .dispatch import BookDispatcher


@dataclass(frozen=True)
class StepReport:
    dead_marked_uncertain: int
    late_responses_delivered: int
    persisted_responses_applied: int
    reconcile_stats: dict[str, int]
    not_accepted_timed_out: bool
    sent_count: int
    run_state: str
    stop_reason: str | None
    batches_moved: int = 0  # 收拾、交出、取回了几批


def _send(dispatcher: BookDispatcher, most: int, halt: threading.Event | None = None) -> int:
    """领活、发出、收下，至多 most 件；停了、暂停了就收手。交回发了几件。"""
    sent = 0
    for _ in range(most):
        claimed = dispatcher.claim_next_attempt()
        if claimed is None:
            break
        response = dispatcher.execute_claimed_attempt(claimed)
        sent += 1
        # 可选故障注入点：单轮中办完一张单后、或部分收下后强杀
        dispatcher.fault_injector.maybe_trigger("after_one_send_completed")
        if halt is not None and response.status == "no_response":
            halt.set()  # 说不清收没收的，别的帮手也先停领，由主线照规矩处置
        # 每次发送后若已触发停止/暂停，立即收手不再领下一张
        if dispatcher.store.get_book_meta()["run_state"] != "running":
            break
    return sent


class BookRunner:
    """统一的推进与续办入口（每次启动直接调 step() 或 run_until_idle()）。"""

    def __init__(self, dispatcher: BookDispatcher) -> None:
        self.dispatcher = dispatcher

    def step(self, *, max_sends: int = 1) -> StepReport:
        """执行一轮统一检查与推进。"""
        # 1. 清理崩溃进程遗留的孤立在办记录（一律照结果不明办）
        dead_converted = self.dispatcher.mark_dead_in_flight_as_uncertain()
        desk = self.dispatcher.batch_desk
        moved = desk.recover()  # 等取回的批不随进程作废；交到一半断了的，没建批的放掉，说不清的先去找

        # 2. 提取连接上待送达的迟件/重复回件（停止状态下已发出的也照收照记账）
        connector = self.dispatcher._get_selected_connector()
        late_delivered = 0
        for late_resp in connector.poll_late_responses():
            if self.dispatcher.deliver_external_response(late_resp):
                late_delivered += 1

        # 3. 优先处理所有已落盘尚未处理的回件（能用已存回件办的先办，不重发）
        persisted_applied = self.dispatcher.process_pending_responses()

        # 4. 核对结果不明（先查再看等待上限）与预估费用更正（停止状态下不向连接发任何查询，继续后再查）
        meta_before_query = self.dispatcher.store.get_book_meta()
        if meta_before_query["run_state"] == "stopped":
            reconcile_stats = {
                "queried_completed": 0,
                "queried_not_accepted": 0,
                "scheduled_reissue": 0,
                "uncertain_failed": 0,
                "costs_corrected": 0,
            }
        else:
            moved += desk.collect()
            reconcile_stats = self.dispatcher.reconcile_uncertain_and_estimated()

        # 5. 检查没受理是否已到等待上限（到上限全书暂停，不记没办成）
        not_accepted_timed_out = self.dispatcher.check_not_accepted_timeouts()

        # 6. 检查全书状态：只有确实在运行、没停没暂停，才过闸发送
        meta = self.dispatcher.store.get_book_meta()
        sent_count = 0
        if meta["run_state"] == "running":
            moved += desk.submit()
            meta = self.dispatcher.store.get_book_meta()  # 整轮装不下、探路没办成的，这一步会停书
        if meta["run_state"] == "running":
            helpers = min(self.dispatcher.at_once, self.dispatcher.ready_count())
            if helpers > 1 and connector.can_twin:
                sent_count = self._send_together(connector, helpers)
            else:
                sent_count = _send(self.dispatcher, max_sends)

        final_meta = self.dispatcher.store.get_book_meta()
        return StepReport(
            dead_marked_uncertain=dead_converted,
            late_responses_delivered=late_delivered,
            persisted_responses_applied=persisted_applied,
            reconcile_stats=reconcile_stats,
            not_accepted_timed_out=not_accepted_timed_out,
            sent_count=sent_count,
            run_state=final_meta["run_state"],
            stop_reason=final_meta["stop_reason"],
            batches_moved=moved,
        )

    def _send_together(self, connector: ModelConnector, count: int) -> int:
        """起几个帮手同时领活：各领一件、发、收，再领，领不到就散。都散了才往下归拢、算下一轮。

        领不领得到全由派工的闸定，和开几个窗口同时办是一回事。哪一件说不清、哪个帮手出错，大家都不再领，在外的照收；
        错带回这条线照原样抛出。在这里按中断，也是先不再领、等在外的收完；再按一次才扔下不等。
        """
        halt, errors, sent = threading.Event(), [], [0] * count

        def work(n: int) -> None:
            try:
                with self.dispatcher.helper(connector) as mine:
                    while not halt.is_set() and _send(mine, 1, halt):
                        sent[n] += 1
            except BaseException as exc:  # noqa: BLE001 - 不在帮手里吞掉，交给主线抛
                errors.append(exc)
                halt.set()

        threads = [threading.Thread(target=work, args=(n,), daemon=True, name=f"发件 {n + 1}") for n in range(count)]
        for t in threads:
            t.start()
        interrupted = False
        while any(t.is_alive() for t in threads):
            try:
                for t in threads:
                    t.join(0.05)
            except KeyboardInterrupt:
                if interrupted:
                    raise
                interrupted = True
                halt.set()
        if interrupted:
            raise KeyboardInterrupt
        if errors:
            raise errors[0]
        return sum(sent)

    def run_until_idle(self, *, max_steps: int = 1000) -> dict[str, Any]:
        """持续推进直到无事可办（全部交代、或停下/暂停、或等待超时未到）。"""
        total_sent = 0
        total_applied = 0
        total_late = 0
        steps_run = 0
        last_report: StepReport | None = None
        hit_limit = True

        for _ in range(max_steps):
            steps_run += 1
            rep = self.step(max_sends=1)
            last_report = rep
            total_sent += rep.sent_count
            total_applied += rep.persisted_responses_applied
            total_late += rep.late_responses_delivered
            reconcile_mutated = (
                rep.reconcile_stats.get("queried_completed", 0) > 0
                or rep.reconcile_stats.get("queried_not_accepted", 0) > 0
                or rep.reconcile_stats.get("uncertain_failed", 0) > 0
                or rep.reconcile_stats.get("costs_corrected", 0) > 0
            )
            made_progress = (
                rep.dead_marked_uncertain > 0
                or rep.late_responses_delivered > 0
                or rep.persisted_responses_applied > 0
                or rep.sent_count > 0
                or rep.batches_moved > 0
                or rep.not_accepted_timed_out
                or reconcile_mutated
            )
            if not made_progress:
                hit_limit = False
                break

        if hit_limit:
            raise RuntimeError(f"run_until_idle 达到最大步数上限 {max_steps} 仍未收敛")

        return {
            "steps_run": steps_run,
            "total_sent": total_sent,
            "total_applied": total_applied,
            "total_late": total_late,
            "run_state": last_report.run_state if last_report else self.dispatcher.store.get_book_meta()["run_state"],
            "stop_reason": last_report.stop_reason if last_report else self.dispatcher.store.get_book_meta()["stop_reason"],
        }
