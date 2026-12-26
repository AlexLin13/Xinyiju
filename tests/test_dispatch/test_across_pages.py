"""跨页的事实：接成一段的标“跨页接续”，没着落的标“待核”；两页上真写了两遍的同一句话，不许当成一段。"""

from __future__ import annotations

import unittest

from tests.d_seeded_book import SeededCase, blk, seam
from xinyiju import d_across, d_sew

SAID = "There would come boots and shoes."


class TestAcrossPages(SeededCase):
    def seen(self, pages, seams=(), **more) -> dict:
        self.book(pages, seams, **more)
        self.run_book()
        return d_across.across_pages(self.store, self.snap(), ["p1", "p2", "p3"])

    def test_one_paragraph_on_two_pages_is_told_as_one_and_cut_by_page(self) -> None:
        got = self.seen({"p1": [blk("b1", "There would come", tail="S001_前")], "p2": [blk("b1", "boots and shoes.", head="S001_后")]}, [seam("S001", "p1")])
        first, second = got["p1"]["joined"][0], got["p2"]["joined"][0]
        self.assertEqual((first["segment_id"], first["kind"], first["nos"], first["from"], first["to"], first["text"].strip()),
                         ("U0001", "同一段跨页接续", [1, 2], None, 2, "There would come"))
        self.assertEqual((second["segment_id"], second["from"], second["to"], second["text"]), ("U0001", 1, None, "boots and shoes."))
        self.assertEqual(second["words"], "这一段跨第 1、2 页，是同一段，接自第 1 页")
        self.assertEqual([got[p]["open"] for p in got], [[], [], []])

    def test_the_same_words_printed_twice_are_two_paragraphs(self) -> None:
        got = self.seen({"p1": [blk("b1", SAID)], "p2": [blk("b1", SAID)]})
        self.assertEqual(got, {p: {"joined": [], "open": []} for p in ("p1", "p2", "p3")})
        self.assertEqual(self.texts()[:2], [SAID, SAID])

    def test_a_seam_nobody_could_join_waits_and_one_nobody_looked_at_waits_too(self) -> None:
        """一头没落在块上的缝：复看答“维持”，就是定了不接，不再挂着；没有复看过的、接缝没看成的，待核。"""
        self.book({"p1": [blk("b1", "It ran on", tail="S001_前")], "p2": [blk("b1", "over the page.")]}, [seam("S001", "p1")], unobserved=("p2_p3",))
        d_sew.sew(self.store)
        snap = {"segments": [], "seams": {"S001": self.store.get_adopted_artifact("S001", artifact_kind="seam").content}, "seam_outcomes": {},
                "boundaries": {}, "unreviewed_doubts": [r.content for r in self.store.list_adopted_artifacts(artifact_kind="program_doubt").values()]}
        got = d_across.across_pages(self.store, snap, ["p1", "p2"])
        self.assertEqual([(x["kind"], x["side"], x["other"]) for p in got.values() for x in p["open"]],
                         [("还没合缝，待核", "页末", 2), ("还没合缝，待核", "页首", 1)])
        self.run_book()
        after = d_across.across_pages(self.store, self.snap(), ["p1", "p2", "p3"])
        self.assertEqual({p: [(x["seam_id"], x["side"], x["other"]) for x in got["open"]] for p, got in after.items()},
                         {"p1": [], "p2": [(None, "页末", 3)], "p3": [(None, "页首", 2)]})


if __name__ == "__main__":
    unittest.main()
