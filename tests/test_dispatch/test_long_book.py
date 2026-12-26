"""大书：每一趟办理的花销跟着页数走，不许跟着页数的平方走。

量的是读了几遍、记了多少，不量秒数；合成书不出真图。
"""

from __future__ import annotations

from unittest import mock

from tests.h_books import orders, unittest
from tests.h_long_book import LongBook
from xinyiju import d_draft as d
from xinyiju import front_desk, page_images


class TestLongBook(LongBook):
    def test_a_round_reads_the_book_once_and_each_order_lists_only_what_it_was_given(self) -> None:
        """30 页一共只读十几遍底本；每张单的依据只记给它的那几样，不抄全书清单。改以前每张对校单都读一遍、抄一份。"""
        self.long_book(30)
        offer = self.to_start_offer()
        front_desk.accept_start(self.store, offer["token"])
        reads, real = [], d.Draft.__init__
        with mock.patch.object(d.Draft, "__init__", lambda draft, store: (reads.append(1), real(draft, store))[1]):
            snap = self.read()
        self.assertLess(len(reads), 25)
        self.assertEqual(len([o for o in set(orders(self.fake)) if o.startswith("tr_")]), 30)
        self.assertFalse([s for s in snap["segments"] if "thirteen" in s["text"]])  # 埋的错都改了
        self.assertEqual(snap["page_progress"]["p25"]["handling_count"], 2)  # 对校一次、复看一次

        most = {name: size for name, size in self.store.conn.execute(
            "SELECT process_name, MAX(LENGTH(basis_versions_json)) FROM work_orders GROUP BY 1")}
        for name in ("seam_observe", "transcribe", "proofread"):
            self.assertLess(most[name], 3000, name)
        # 记下的确实是给了它的：两张页图、这两页上的段
        order = self.disp.get_work_order("pf2_p8")
        given = order["basis_versions"]
        self.assertEqual(set(given["originals"]), {"page_img_p8", "page_img_p9"})
        self.assertEqual({x["artifact_id"] for x in given["adopted_artifacts"] if x["artifact_kind"] == "segment"},
                         {s["segment_id"] for s in order["step_materials"]["step2"]["draft_segments"]})


if __name__ == "__main__":
    unittest.main()
