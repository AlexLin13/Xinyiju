"""坏件、缺件、迟件、不回音放在一趟里，从 PDF 一路到网页，账和书稿都对。

读页、翻译的坏件各在自己那一段考过；只有这一条把它们一路带到网页，再对全书的账。
"""

from __future__ import annotations

import json
import re
import unittest

from tests import e_book_runs as runs
from tests import e_book_scripts as e_scripts
from tests import f_book_runs as f
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from xinyiju import e_state
from xinyiju.d_deliver import read_snapshot
from xinyiju.storage import BookStore

BAD_JSON = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "bad" / "real_invalid_escape_run01_S00320.txt"
LATE = "迟到的旧稿"
SILENT = {"status": "no_response", "query_state": "unknown", "actual_cost_micros": None}
FIRST, SECOND = e_scripts.BATCHES["U0001"], e_scripts.BATCHES["U0007"]
GOOD, LOST = ("processed", "settled", 10_000), ("uncertain", "uncertain_charged", 100_000)


class TestSecondGate(unittest.TestCase):
    def setUp(self) -> None:
        cache_page_rendering(self)
        self.tmp = make_temp_dir("fgate2_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.book, self.ledger = self.tmp / "薄线 五页", self.tmp / "收件"

    def test_bad_short_late_and_silent_replies_39_requests(self) -> None:
        initial = e_scripts.INITIAL
        seams = f.catalog_seams(
            wait_seconds=1.0,  # 等到上限只等 1 秒
            changed={
                "tr_p3#1": {"raw_text": BAD_JSON.read_text(encoding="utf-8")},
                "tl_U0001#1": {"raw_text": e_scripts.translated({s: initial[s] for s in FIRST[:-1]})},
                "tl_U0007#1": SILENT,
                "ce_U0021#1": SILENT, "ce_U0021#2": SILENT,
            },
            late={"tl_U0007#2": e_scripts.translated({s: LATE + initial[s] for s in SECOND})})
        code, said = f.command("开办", f.PDF, self.book, "--书名", "薄线集", "--收件记录", self.ledger, seams=seams)

        # 办到头先停下，只列 U0021 没校完
        self.assertEqual(code, 5, said)
        listed = [line for line in said.splitlines() if re.match(r"没抄出来|没拿准|没译成|没校完", line)]
        self.assertEqual(len(listed), 1, said)
        self.assertRegex(listed[0], r"^没校完：原书第 5 页的段 U0021（[^；]*）$")
        self.assertFalse((self.book / "web").exists())
        self.assert_requests()
        self.assert_money()
        self.assert_late_reply_only_archived()

        # 不带码、带错码都不出；带上确认码才出
        go_on = ("继续", self.book, "--收件记录", self.ledger)
        for more in ((), ("--确认缺项", "000000000000")):
            self.assertEqual(f.command(*go_on, *more, seams=seams)[0], 5)
            self.assertFalse((self.book / "web").exists())
        code, said = f.command(*go_on, "--确认缺项", re.search(r"--确认缺项 (\w+)", said)[1], seams=seams)
        self.assertEqual(code, 0, said)
        self.assert_words()
        self.assertEqual(len(f.received(self.ledger)), 39)
        self.assertEqual(f.committed(self.book), 570_000)

    def assert_requests(self) -> None:
        """先逐张列出事的四张单，再核其余 31 次各一次，最后核总数。"""
        steps = {attempt_id: x[1] for attempt_id, x in f.attempts(self.book).items()}
        sent: dict[tuple[str, int], list[dict]] = {}  # （单号，第几步）→ 依次收到的
        for r in f.received(self.ledger):
            sent.setdefault((r["order_id"], steps[r["attempt_id"]]), []).append(r)
        troubled = {("tr_p3", 1), ("tl_U0001", 1), ("tl_U0007", 1), ("ce_U0021", 1)}
        what = {key: [(r["attempt_reason"], [u["unit_id"] for u in r["sent_units"]]) for r in sent[key]] for key in troubled}
        self.assertEqual(what, {
            ("tr_p3", 1): [("initial", ["p3"]), ("retry_with_feedback", ["p3"])],
            ("tl_U0001", 1): [("initial", FIRST), ("retry_with_feedback", ["U0006"])],
            ("tl_U0007", 1): [("initial", SECOND), ("reissue", SECOND)],
            ("ce_U0021", 1): [("initial", ["U0021"]), ("reissue", ["U0021"])],
        })
        # 带着具体毛病再派；补发的和原来一样，不带
        for key, words in ((("tr_p3", 1), "JSON"), (("tl_U0001", 1), "U0006")):
            first, second = sent[key]
            self.assertFalse(first["feedback"])
            self.assertIn(words, second["feedback"])
        for key in (("tl_U0007", 1), ("ce_U0021", 1)):
            self.assertEqual([r["feedback"] or "" for r in sent[key]], ["", ""])
        # 其余照正常那趟，各一次；第一批缺过一段，校对仍按原来一批
        normal = {(o, n + 1) for o, times in runs.READ_ORDERS.items() for n in range(times)}
        normal |= {(o["order"], 1) for o in e_scripts.EXPECTED["orders"]}
        self.assertEqual({key: len(rs) for key, rs in sent.items()}, {key: 2 if key in troubled else 1 for key in normal})
        self.assertEqual(len(normal - troubled), 31)
        self.assertEqual([u["unit_id"] for u in sent[("ce_U0001", 1)][0]["sent_units"]], FIRST)
        self.assertEqual(sum(map(len, sent.values())), 39)

    def assert_money(self) -> None:
        got: dict[str, list[tuple]] = {}
        for order_id, _, *money in f.attempts(self.book).values():
            got.setdefault(order_id, []).append(tuple(money))
        self.assertEqual(got.pop("tr_p3"), [GOOD, GOOD])
        self.assertEqual(got.pop("tl_U0001"), [GOOD, GOOD])
        self.assertEqual(got.pop("tl_U0007"), [("late_archived", "settled", 10_000), GOOD])  # 先记 100，迟到件来了改 10
        self.assertEqual(got.pop("ce_U0021"), [LOST, LOST])
        rest = [money for each in got.values() for money in each]
        self.assertEqual(rest, [GOOD] * 31)
        self.assertEqual(f.committed(self.book), 570_000)
        # 假连接自己的账对得上前 37 笔；没有回音的那两次，它也说不清收没收
        costs = [r["final_cost_micros"] for r in f.received(self.ledger)]
        self.assertEqual((costs.count(10_000), costs.count(None), len(costs)), (37, 2, 39))
        self.assertEqual(f.peak(self.book), 560_000 + f.MAX_COST)
        statuses = dict(f.rows(self.book, "SELECT order_id, status FROM work_orders"))
        self.assertEqual({o for o, s in statuses.items() if s != "completed"}, {"ce_U0021"})
        self.assertEqual(statuses["ce_U0021"], "failed")

    def assert_late_reply_only_archived(self) -> None:
        """迟到的那份库里查得到，译文没有一版出自它；它到以前账上确实先按 100 占着。"""
        order = list(f.attempts(self.book))
        late, used = [a for a, x in f.attempts(self.book).items() if x[0] == "tl_U0007"]
        (gate,), = f.rows(self.book, "SELECT detail_json FROM order_events WHERE event_type = 'gate_passed_and_reserved' "
                                     "AND attempt_id = ?", used)
        self.assertEqual(json.loads(gate)["committed_before_micros"], (order.index(used) - 1) * 10_000 + f.MAX_COST)
        (raw,), = f.rows(self.book, "SELECT raw_response_json FROM send_attempts WHERE attempt_id = ?", late)
        self.assertEqual(raw.count(LATE), len(SECOND))
        when = {(a, name): n for a, name, n in f.rows(
            self.book, "SELECT attempt_id, event_type, event_id FROM order_events WHERE attempt_id IN (?, ?)", late, used)}
        self.assertGreater(when[late, "late_response_archived"], when[used, "response_persisted"])
        self.assertEqual(f.rows(self.book, "SELECT artifact_id FROM artifact_versions WHERE artifact_kind = 'translation' "
                                           "AND (source_attempt_id = ? OR content_json LIKE ?)", late, f"%{LATE}%"), [])
        self.assertEqual(f.rows(self.book, "SELECT COUNT(*) FROM artifact_versions WHERE artifact_kind = 'translation' "
                                           "AND source_attempt_id = ?", used), [(len(SECOND),)])

    def assert_words(self) -> None:
        """22 个对象的文字和正常那趟一样；网页搜不到迟到的那份；书末写着 U0021 没校完。"""
        store = BookStore.open_book(self.book)
        try:
            snapshot = read_snapshot(store)
            states = e_state.segment_states(store, snapshot)
            adopted = store.list_adopted_artifacts(artifact_kind="translation")
            self.assertEqual({s: r.content["translation"] for s, r in adopted.items()}, runs.FINAL)
            self.assertEqual({k: [x["segment_id"] for x in v] for k, v in
                              e_state.missing_items(store, snapshot, states).items() if v}, {"没校完": ["U0021"]})
        finally:
            store.close()
        html = (self.book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")
        body, about = html.split('<section class="about"')
        runs.assert_shown(self, body, snapshot)
        self.assertNotIn(LATE, html)
        self.assertIn('<dd data-item="没校完"><ul><li data-seg="U0021"><a class="seg-link" href="#s-21">原书第 5 页，图</a>'
                      '</li></ul></dd>', about)
        self.assertEqual(about.count("data-seg="), 1)
        for item in ("没抄出来", "没对校", "没译成"):
            self.assertIn(f'<dd data-item="{item}">没有</dd>', about)


if __name__ == "__main__":
    unittest.main()
