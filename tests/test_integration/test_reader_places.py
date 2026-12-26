"""换版次以后找同一处，照产品的路改书、出版、退回再改：段号不复用，读者不会被带到碰巧同号的别的段。"""

from __future__ import annotations

import unittest

from tests.r_books import ReviseBook
from xinyiju import edition, r_edit, r_make, reader


class TestPlacesAcrossRealVersions(ReviseBook):
    def halves(self) -> list[str]:
        source = next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == "U0002")
        r_edit.edit(self.store, [{"do": "拆", "id": "U0002", "seen": self.seen("U0002"),
                                  "source_from": source[len(source) // 2:][:20]}])
        self.make()
        return [s["segment_id"] for s in self.now.snapshot["segments"] if "U0002" in s["derived_from"]]

    def test_split_go_back_split_again(self) -> None:
        self.store = self.opened()
        order = [s["segment_id"] for s in self.now.snapshot["segments"]]
        first = self.halves()  # v0002
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        self.make()  # v0003
        self.assertEqual([s["segment_id"] for s in edition.current(self.store).snapshot["segments"]], order)
        second = self.halves()  # v0004
        self.assertEqual((len(first), len(second)), (2, 2))
        self.assertFalse(set(first) & set(second), "退役的段号被重新用了")
        self.assertFalse((set(first) | set(second)) & set(order))

        def found(version: str, segment: str, source: str) -> tuple[str, str | None]:
            got = reader.find_place(self.store, version, segment, source)
            return got["kind"], got["segment"]

        self.assertEqual(found("v0002", "U0002", "v0001"), ("split", None))
        self.assertEqual(found("v0003", first[1], "v0002"), ("earlier", "U0002"))
        self.assertEqual(found("v0004", first[1], "v0002"), ("split", None))
        # 一段成了两段：照读到的那几个字认是哪一半，认不出的把两半都列给他
        near = next(s["text"] for s in self.now.snapshot["segments"] if s["segment_id"] == second[1])[:12]
        got = reader.find_place(self.store, "v0004", "U0002", "v0001", near)
        self.assertEqual((got["kind"], got["segment"]), ("split", second[1]))
        self.assertEqual([x["segment"] for x in reader.find_place(self.store, "v0004", "U0002", "v0001", "书里没有的几个字")["choices"]], second)
        self.assertEqual(found("v0004", first[1], "v0003"), ("missing", None))  # v0003 里没有它，不照它找
        other = next(s for s in order if s != "U0002")
        self.assertIn(found("v0004", other, "v0001")[0], ("same", "changed"))
        self.assertEqual(found("v0004", other, "v0001")[1], other)


if __name__ == "__main__":
    unittest.main()
