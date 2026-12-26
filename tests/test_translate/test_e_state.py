"""读事实：单号轮号、封存、同版核对点名差在哪、记录和事实对不上就停、缺漏清单。"""

from __future__ import annotations

import sqlite3
import unittest

from tests import e_book_scripts as b
from tests.d_book_scripts import decisions
from tests.helpers import plain_segment
from xinyiju import e_state
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG
from xinyiju.d_deliver import deliver
from xinyiju.e_apply import records_of
from xinyiju.e_state import (
    DraftChanged, FactsBroken, NotSettled, SegmentState, check_obtained_draft, check_same_draft, missing_items, seal_draft, segment_states,
    web_segments,
)
from xinyiju.storage import BookStore


class TestNames(unittest.TestCase):
    def test_order_ids_and_rounds(self) -> None:
        self.assertEqual(e_state.ROUNDS, {
            "翻译": 11, "归并译名": 51, "改名复看": 52, "校对": 12, "复看": 13, "重译": 14, "补查": 15, "再复看": 16,
            "通读": 61, "通读复看": 62, "通读重译": 63, "通读补查": 64, "通读再复看": 65})
        self.assertEqual([e_state.order_id(k, "U0007") for k in e_state.ROUNDS],
                         ["tl_U0007", "mg_U0007", "nr_U0007", "ce_U0007", "tv1_U0007", "rt_U0007", "ce2_U0007", "tv2_U0007",
                          "rd_U0007", "tv3_U0007", "rt2_U0007", "ce3_U0007", "tv4_U0007"])

    def test_web_shape(self) -> None:
        states = {"U0001": SegmentState("没校完", 7, ("原因",), (3, 7)), "U0002": SegmentState("没译成", None, ("原因",), (4,))}
        self.assertEqual(web_segments(states), {"U0001": {"state": "没校完", "translation_version_id": 7},
                                                "U0002": {"state": "没译成", "translation_version_id": None}})


class TestSealing(b.HandBookCase):
    def setUp(self) -> None:
        super().setUp()
        self.hand_book("First line.", "Second line.")
        self.version = self.snapshot["snapshot_version_id"]

    def basis_versions(self) -> int:
        return len(self.store.list_artifact_versions("book", artifact_kind="translation_basis"))

    def test_sealed_once(self) -> None:
        seal_draft(self.store, self.version)
        seal_draft(self.store, self.version)
        self.assertEqual(self.basis_versions(), 1)
        self.assertEqual(check_same_draft(self.store, CONFIG, recheck_pages=True), self.snapshot)

    def test_another_draft_cannot_be_sealed(self) -> None:
        with self.assertRaises(DraftChanged):
            seal_draft(self.store, 1)  # 不是交出的底本
        seal_draft(self.store, self.version)
        self.bump("page_progress", "p2", handling_count=9)
        newer = deliver(self.store, CONFIG)
        self.assertNotEqual(newer, self.version)
        with self.assertRaisesRegex(DraftChanged, "已经封存"):
            seal_draft(self.store, newer)
        self.assertEqual(self.basis_versions(), 1)

    def bump(self, kind: str, artifact_id: str, **fields) -> None:
        rec = self.store.get_adopted_artifact(artifact_id, artifact_kind=kind)
        self.store.save_program_artifact(artifact_kind=kind, artifact_id=artifact_id, content={**rec.content, **fields})

    def test_every_pinned_kind_is_compared(self) -> None:
        seal_draft(self.store, self.version)
        gap = {"gap_id": "G0009", "page_id": "p1", "block_label": "b1", "ordinal": 1}
        changes = [
            ("段 U0002（封存的是第 1 版，现在是第 2 版）", lambda: self.bump("segment", "U0002")),
            ("应办页单", lambda: self.bump("page_manifest", "book")),
            ("页面情况 p3", lambda: self.bump("page_progress", "p3")),
            ("页界 p1_p2", lambda: self.bump("boundary_status", "p1_p2")),
            ("全书次序.*第 1 个位置原来是 U0001，现在是 U0002", lambda: self.bump(
                "segment_order", "book", segment_ids=["U0002", "U0001"])),
            ("缺口 G0009（封存时没有，现在是第 1 版）", lambda: self.store.save_and_adopt_artifact(
                artifact_id="G0009", artifact_kind="gap", content=gap)),
            ("读页落笔记录 A9", lambda: self.store.save_and_adopt_artifact(
                artifact_id="A9", artifact_kind="apply_record", content={})),
        ]
        for said, change in changes:
            with self.subTest(said):
                before = {(r["artifact_kind"], r["artifact_id"]): r["version_id"]
                          for r in self.store.conn.execute("SELECT * FROM adopted_versions")}
                change()
                with self.assertRaisesRegex(DraftChanged, said):
                    check_same_draft(self.store, CONFIG, recheck_pages=False)
                self.restore(before)
                check_same_draft(self.store, CONFIG, recheck_pages=False)

    def test_adopted_segment_outside_the_order(self) -> None:
        """多出一段采用了、却没进全书次序的，也停；退役的不算。"""
        seal_draft(self.store, self.version)
        retired = {**plain_segment("U0010", "Old."), "retired": True}
        self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0010", content=retired)
        check_same_draft(self.store, CONFIG, recheck_pages=False)
        self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0009", content=plain_segment("U0009", "New."))
        with self.assertRaisesRegex(DraftChanged, "段 U0009（封存时没有，现在是第 1 版）"):
            check_same_draft(self.store, CONFIG, recheck_pages=False)

    def test_versions_are_compared_before_pages(self) -> None:
        """底本变了又恰好不自洽，先说变在哪里，不先抛读页内部的核对话。"""
        seal_draft(self.store, self.version)
        self.bump("segment_order", "book", segment_ids=["U0001"])
        with self.assertRaisesRegex(DraftChanged, "少了 U0002"):
            check_same_draft(self.store, CONFIG, recheck_pages=True)

    def test_newer_draft_in_hand_says_what_changed(self) -> None:
        seal_draft(self.store, self.version)
        self.bump("segment", "U0002")
        deliver(self.store, CONFIG)
        with self.assertRaisesRegex(DraftChanged, "段 U0002（封存的是第 1 版，现在是第 2 版）"):
            check_obtained_draft(self.store, self.snap())

    def restore(self, before: dict) -> None:
        with self.store.immediate_transaction() as conn:
            conn.execute("DELETE FROM adopted_versions")
            conn.executemany("INSERT INTO adopted_versions VALUES (?, ?, ?, 0, 'test')",
                             [(k, i, v) for (k, i), v in before.items()])


class TestFacts(b.HandBookCase):
    """办完一本小书，再把事实弄坏一处：一律抛 FactsBroken，不当成模型没办成。"""

    def setUp(self) -> None:
        super().setUp()
        self.hand_book("First line.", "Second line.", "Third line.")
        self.states = self.translate({
            "tl_U0001": [b.translated({"U0001": "甲乙", "U0002": "丙丁", "U0003": "戊己"})],
            "ce_U0001": [b.doubts(b.doubt("U0001", "甲", "一"), b.doubt("U0002", "丙", "二"), b.doubt("U0003", "戊", "三"))],
            "tv1_U0001": [decisions(b.edit("U0001", "甲", "子", "Q1"), b.keep("Q2"), b.retranslate("U0003", "Q3"))],
            "rt_U0003": [b.translated({"U0003": "新己"})],
            "ce2_U0001": [b.doubts()],
        })

    def broken(self, said: str = "") -> None:
        with self.assertRaisesRegex(FactsBroken, said):
            segment_states(self.store, self.snapshot)
        count = self.fake.count_received_requests()
        with self.assertRaises(FactsBroken):
            self.go()
        self.assertEqual(self.fake.count_received_requests(), count)

    def sql(self, *statements: str) -> None:
        with self.store.immediate_transaction() as conn:
            for statement in statements:
                conn.execute(statement)

    def record(self, doubt_id: str) -> dict:
        return next(r for r in records_of(self.store, "tv1_U0001") if doubt_id in r["doubt_ids"])

    def test_settled_book(self) -> None:
        self.assertEqual({s: (x.state, len(x.versions)) for s, x in self.states.items()},
                         {"U0001": ("译成", 2), "U0002": ("译成", 1), "U0003": ("译成", 2)})
        for s, x in self.states.items():
            self.assertEqual(x.translation_version_id, x.versions[-1])

    def test_works_on_a_read_only_connection(self) -> None:
        self.disp.close()
        self.store.close()
        store = BookStore.open_book(self.tmp / "book")
        self.addCleanup(store.close)
        store.conn.execute("PRAGMA query_only = ON")
        with self.assertRaises(sqlite3.OperationalError):
            store.conn.execute("DELETE FROM adopted_versions")
        states = segment_states(store, self.snapshot)
        self.assertEqual(states, self.states)
        self.assertEqual(check_same_draft(store, CONFIG, recheck_pages=False), self.snapshot)
        missing_items(store, self.snapshot, states)

    def test_adopted_translation_is_gone(self) -> None:
        self.sql("DELETE FROM adopted_versions WHERE artifact_kind = 'translation' AND artifact_id = 'U0002'")
        self.broken("U0002")

    def test_received_translation_is_gone(self) -> None:
        self.sql("PRAGMA defer_foreign_keys = ON", "DROP TRIGGER prevent_artifact_versions_delete",
                 "DELETE FROM adopted_versions WHERE artifact_kind = 'translation' AND artifact_id = 'U0002'",
                 "DELETE FROM artifact_versions WHERE artifact_kind = 'translation' AND artifact_id = 'U0002'")
        self.broken("取不出来.*U0002")

    def test_adopted_translation_was_rolled_back(self) -> None:
        self.store.rollback_adopted_version("U0001", self.states["U0001"].versions[0], artifact_kind="translation")
        self.broken("U0001")

    def test_doubts_are_gone(self) -> None:
        self.sql("DELETE FROM findings_records WHERE order_id = 'ce_U0001'")
        self.broken("ce_U0001 收下的疑问")

    def test_decision_is_gone(self) -> None:
        self.sql("DELETE FROM adopted_versions WHERE artifact_kind = 'translation_review'")
        self.broken("结论取不出来")

    def test_order_source_text_was_changed(self) -> None:
        self.sql("UPDATE work_orders SET target_units_json = replace(target_units_json, 'Second line.', 'Forged.') "
                 "WHERE order_id = 'tl_U0001'")
        self.broken("原文")

    def test_same_length_changes_are_not_hidden_by_what_was_just_checked(self) -> None:
        """刚核过的会留着用；材料、回件改了字，哪怕一样长，也得重新核出来。"""
        self.assertEqual(segment_states(self.store, self.snapshot), self.states)
        for statement in ("UPDATE work_orders SET step_materials_json = replace(step_materials_json, '甲乙', '甲丙') WHERE order_id = 'tv1_U0001'",
                          "UPDATE send_attempts SET raw_response_json = replace(raw_response_json, '甲', '乙') WHERE order_id = 'ce_U0001'"):
            with self.subTest(statement):
                table, order = statement.split()[1], statement.split("'")[-2]
                column = statement.split()[3]
                key = "order_id" if table == "work_orders" else "attempt_id"
                before = self.store.conn.execute(f"SELECT {key}, {column} FROM {table} WHERE order_id = ?", (order,)).fetchall()
                self.sql(statement)
                with self.assertRaises(FactsBroken):
                    segment_states(self.store, self.snapshot)
                with self.store.immediate_transaction() as conn:
                    conn.executemany(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", [(r[1], r[0]) for r in before])
        self.assertEqual(segment_states(self.store, self.snapshot), self.states)

    def test_unknown_order(self) -> None:
        self.sql("UPDATE work_orders SET round_no = 14 WHERE order_id = 'ce2_U0001'")
        self.broken("不认得")

    def test_orphaned_and_non_review_order_records(self) -> None:
        from xinyiju.e_publish import make_web
        for oid in ("tv1_U9999", "ce_U0001"):
            with self.subTest(order=oid):
                self.save("phantom", {**self.record("Q1"), "apply_id": "phantom", "review_order_id": oid})
                self.broken(oid)
                count = self.fake.count_received_requests()
                with self.assertRaisesRegex(FactsBroken, oid):
                    self.go()
                with self.assertRaisesRegex(FactsBroken, oid):
                    make_web(self.store, new=True)
                self.assertEqual(self.fake.count_received_requests(), count)

    def test_forged_records(self) -> None:
        old = self.states["U0001"].versions[0]
        edit, kept, asked = self.record("Q1"), self.record("Q2"), self.record("Q3")
        reason = {"reason": "说明"}
        forged = {
            "不认得的组合": (edit, {"status": "维持"}),
            "已落却没有新版": (edit, {"after_version_id": None}),
            "维持却冒领新版": (kept, {"after_version_id": self.states["U0001"].versions[1]}),
            "新版指着旧译": (edit, {"after_version_id": old}),
            "新版指着别的段": (edit, {"after_version_id": self.states["U0002"].versions[0]}),
            "明明已落说没落上": (edit, {"status": "没落上", "after_version_id": None, **reason}),
            "没有重译却记随重译作废": (edit, {"status": "随重译作废", "after_version_id": None, **reason}),
            "第一次复看记仍要求重译": (asked, {"status": "复看仍要求重译"}),
            "换了段": (kept, {"segment_id": "U0001"}),
            "换了疑问号": (kept, {"doubt_ids": ["Q1"]}),
            "换了所看的译文版": (kept, {"before_version_id": old}),
            "换了结论版本": (kept, {"decision_version_id": edit["decision_version_id"]}),
            "动作和结论不一样": (kept, {"action": "仍拿不准", "status": "仍拿不准", **reason}),
        }
        for name, (record, change) in forged.items():
            with self.subTest(name):
                self.save(record["apply_id"], {**record, **change})
                self.broken()
                self.save(record["apply_id"], record)
                self.assertEqual(segment_states(self.store, self.snapshot), self.states)
        with self.subTest("多一条"):
            self.save("另一条", {**kept, "apply_id": "另一条"})
            self.broken()

    def test_new_text_is_not_what_the_edits_make(self) -> None:
        """新版的段号、先后、来源都像样，只有文字不是照改法改出来的。"""
        record = self.record("Q1")
        made = self.store.get_artifact_by_version_id(record["after_version_id"])
        with self.store.immediate_transaction() as conn:
            forged = self.store.append_artifact_version_in_tx(
                conn, artifact_id="U0001", artifact_kind="translation", content={**made.content, "translation": "子丑"})
            self.store.set_adopted_version_in_tx(conn, artifact_id="U0001", artifact_kind="translation",
                                                 version_id=forged, reason="test")
        self.save(record["apply_id"], {**record, "after_version_id": forged})
        self.broken("不是照这几条改出来的")

    def save(self, apply_id: str, content: dict) -> None:
        self.store.save_program_artifact(artifact_kind="translation_apply", artifact_id=apply_id, content=content)

    def test_one_record_is_gone(self) -> None:
        self.sql("DELETE FROM adopted_versions WHERE artifact_kind = 'translation_apply' AND artifact_id = "
                 f"'{self.record('Q2')['apply_id']}'")
        self.broken("对不上")


class TestLostSalvagedDoubt(b.HandBookCase):
    def test_failed_copyedit_whose_doubt_is_gone(self) -> None:
        """校对没办成、只留下断件里一条疑问，记录又丢了：不当成没有疑问。"""
        self.hand_book("First line.")

        def lose(point: str) -> None:
            if point == "e_before_apply":
                raise RuntimeError("断")

        with self.assertRaisesRegex(RuntimeError, "断"):
            self.translate({"tl_U0001": [b.translated({"U0001": "甲"})],
                            "ce_U0001": [b.broken_doubts(b.doubt("U0001", "甲")), b.BAD],
                            "tv1_U0001": [decisions(b.keep("Q1"))]}, fault_hook=lose)
        with self.store.immediate_transaction() as conn:
            conn.execute("DELETE FROM findings_records WHERE order_id = 'ce_U0001'")
        count = self.fake.count_received_requests()
        with self.assertRaisesRegex(FactsBroken, "回件里有 1 条合格的，现在有 0 条"):
            self.go()
        self.assertEqual(self.fake.count_received_requests(), count)


class TestMissing(b.HandBookCase):
    def test_lists_name_pages_and_reasons(self) -> None:
        self.book({"p1": [b.blk("b1", "First line."), b.blk("b2", "Second line.")], "p3": [b.blk("b1", "Third line.")]},
                  failed=("p2",))
        self.run_book({"pf_p3": ["坏", "坏", "坏"]})
        self.snapshot = self.snap()
        states = self.translate({
            "tl_U0001": [b.translated({"U0001": "甲", "U0002": "乙"})],
            "tl_U0003": [b.BAD, b.BAD],
            "ce_U0001": [b.doubts(b.doubt("U0002", "乙"))],
            "tv1_U0001": [decisions(b.unsure("Q1"))],
        })
        missing = missing_items(self.store, self.snapshot, states)
        self.assertEqual(missing["没抄出来"], [{"page_id": "p2", "pages": [2]}])
        self.assertEqual([(x["kind"], x["pages"]) for x in missing["没对校"]],
                         [("页", [2]), ("页", [3]), ("页界", [1, 2]), ("页界", [2, 3]), ("页界", [3, 4])])
        self.assertEqual(missing["没译成"], [{"segment_id": "U0003", "pages": [3], "reasons": ["翻译没有办成"]}])
        self.assertEqual(missing["没校完"], [{"segment_id": "U0002", "pages": [1], "reasons": ["复看仍拿不准"]}])

    def test_nothing_sent_is_not_settled(self) -> None:
        self.hand_book("First line.")
        with self.assertRaisesRegex(NotSettled, "翻译"):
            segment_states(self.store, self.snapshot)


if __name__ == "__main__":
    unittest.main()
