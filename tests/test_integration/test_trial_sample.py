"""试读停下来手里有什么、中文样稿挑哪几段、页图到底发了哪几页。真命令、真报文，一律数离线服务实收了什么。材料自造。

每条要走一遍开书到试读，合起来约三十秒。
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from tests.offline_answers import answering, block, open_book
from tests.test_integration.test_two_signatures import THIN, TwoSignatures
from tests.trial_books import LAMP
from xinyiju import commission as cm
from xinyiju import plan as plans, tryout

WHOLE = LAMP * 3
LIST = [block(f"b{n}", f"{name} . . . . {9 + 14 * n}") for n, name in enumerate(("I. The Stairs", "II. The Oil", "III. The Winter Boats", "IV. The Inspector"), start=1)]


def seam(before: str, after: str, role: str = "正文") -> dict:
    return {"prev_role": role, "next_role": role, "join_mode": "加一个空格接", "prev_tail": before, "next_head": after, "prev_pos": "页底末行", "next_pos": "页顶首行"}


def tail(label: str, text: str) -> dict:
    return block(label, text, tail_stamp="前")


def head(label: str, text: str) -> dict:
    return block(label, text, head_stamp="后")


class Sample(TwoSignatures):
    def book_of(self, *pages: list[dict], **seams: list[dict]) -> None:
        """五页，不够的补空白页。"""
        self.book = replace(open_book("试读用例", [*pages, *[[]] * (5 - len(pages))], seams), pdf=THIN.pdf, pdf_sha256=THIN.pdf_sha256)
        self.service.answer = answering(self.book, self.hear)

    def anew(self, name: str) -> None:
        if (self.shelf / "书").exists():
            (self.shelf / "书").rename(self.shelf / f"旧{name}")
        self.heard.clear()

    def spoil(self, page: str) -> None:
        """这一页怎么抄都交不出能用的。"""
        real = self.book.reply
        broken = mock.patch.object(type(self.book), "reply", lambda _, r: "{}" if r.process_name == "transcribe" and r.units[0].unit_id == page else real(r))
        broken.start()
        self.addCleanup(broken.stop)

    def tried(self) -> dict:
        return self.desk.look("书")["tried"]

    def pictures(self, *skip: str) -> set[int]:
        """离线服务实收过哪几页的图，照页图、放大图的名字认。"""
        return {int(name.split("_p")[-1].split("_")[0]) for r in self.heard if r.process_name not in skip for name in r.pictures}


class TestWhatIsInHand(Sample):
    def test_two_pages_with_one_whole_paragraph(self) -> None:
        """头一段接自前页，末一段接到后页，中间只有一段完整。给一段，说明为什么只有一段。"""
        self.book_of([tail("b1", WHOLE)], [head("b1", LAMP), block("b2", WHOLE)], [tail("b1", WHOLE)], [head("b1", LAMP)],
                     p1_p2=[seam("light went.", "The keeper")], p3_p4=[seam("light went.", "The keeper")])
        self.opened(trial_pages="2-3", try_translate=True)
        told = [r for r in self.heard if r.process_name == "translate"]
        self.assertEqual([[u.payload["source_text"] for u in r.units] for r in told], [[WHOLE]])
        self.assertEqual(self.tried()["headline"], "原文照录了 2 页；中文试译译回 1 段")
        left = self.look("trial")["translation"]["left_out"]
        self.assertEqual([x["why"] for x in left], ["这一段没有完，接自第 1 页，那一页这次只看不抄", "这一段没有完，接到第 4 页，那一页这次只看不抄"])

    def test_three_pages_and_no_chinese_asked_for(self) -> None:
        """没选中文，三页只有照录。大标题不许让人以为有了中文；第 2、3 页那一段只算一段；照录后单独试一次，连点两下只发一件。"""
        self.book_of([], [block("b1", WHOLE), tail("b2", "He did not sleep until")], [head("b1", "the morning boat had passed."), block("b2", WHOLE)], [], [block("b1", WHOLE)],
                     p2_p3=[seam("sleep until", "the morning")])
        self.opened(trial_pages="2,3,5")
        self.assertEqual(self.sent("translate"), 0)
        self.assertEqual(self.tried()["headline"], "原文照录了 3 页；没有选中文试译，现在还没有中文")
        view = self.look("trial")
        second, third, _ = view["pages"]
        self.assertEqual([(x["to"], x["text"].strip()) for x in second["across"]["joined"]], [(3, "He did not sleep until")])
        self.assertEqual([(x["from"], x["text"]) for x in third["across"]["joined"]], [(2, "the morning boat had passed.")])
        self.assertEqual((view["sample"]["count"], view["sample"]["words"]), (3, "送 3 段正文，另有 1 段也能送，可以自己换"))
        before = self.sent()
        for _ in range(2):
            self.do("try_translate", token=view["offer"]["token"])
        self.assertEqual((self.sent() - before, self.sent("translate"), self.tried()["headline"]), (1, 1, "原文照录了 3 页；中文试译译回 3 段"))

    def test_nothing_fit_to_send_sends_nothing_and_says_which_kind(self) -> None:
        """勾了也不硬发：空白、纯题名、纯目录、整页是一段跨页的、只有原注，各说各的。"""
        long = dict(p1_p2=[seam("light went.", "The keeper")], p2_p3=[seam("light went.", "The keeper")])
        for name, pages, seams, words in (
                ("空白", ([], [], []), {}, "这几页没有抄出字来，是空白页，或者只有页眉页码"),
                ("封面", ([], [block("b1", "THE HARBOUR LAMP", "标题")]), {}, "这几页没有正文，只有标题"),
                ("目录", ([], LIST), {}, "这几页像目录或者名单，没有连续的正文。要试也可以自己勾"),
                ("跨页长段", ([tail("b1", WHOLE)], [block("b1", WHOLE, head_stamp="后", tail_stamp="前")], [head("b1", WHOLE)]), long,
                 "这几页没有一段正文是完整的：1 段接到没有抄的页上去了，或者接不接还拿不准。不会截断了送，也不会自己多要几页"),
                ("孤注", ([], [block("b1", "See the parish book, page 9.", "原注", note_no="3")]), {}, "这几页没有正文，只有原注；原注没有找到它是哪一段的，不单独送")):
            with self.subTest(name):
                self.anew(name)
                self.book_of(*pages, **seams)
                self.opened(trial_pages="2", try_translate=True)
                self.go_on(7)
                self.assertEqual(self.sent("translate"), 0)
                view = self.look("trial")
                self.assertEqual((view["sample"]["words"], view["offer"]["can"], view["state"]["chinese"]), (words, False, "没有整段"))
                self.assertIn("没有适合试译的完整段落，中文试译没有发", self.tried()["headline"])

    def test_a_page_that_did_not_come_back_is_named(self) -> None:
        self.book_of([], [block("b1", WHOLE)], [block("b1", WHOLE)])
        self.spoil("p3")
        self.opened(trial_pages="2-3")
        self.assertEqual(self.tried()["headline"], "原文照录了 1 页，第 3 页没有抄出来；没有选中文试译，现在还没有中文")
        self.assertIn({"kind": "没办成", "what": "第 3 页", "words": "没有抄出来。接着办整本的时候会再抄一次", "annex": False}, self.desk.look("书")["left"])

    def test_ticked_but_the_cap_is_too_small(self) -> None:
        """开书时勾了，读完页额度不够占下这一件：不发，说差在额度；加够了再点，只发一次。"""
        self.book_of([], [block("b1", WHOLE), block("b2", WHOLE)])
        with mock.patch.object(tryout, "run", lambda store, dispatcher: True):
            self.opened(trial_pages="2", try_translate=True)
        enough = self.look("trial")["offer"]["cap"]["needed"]
        self.edit(lambda s: s.conn.execute("UPDATE book_meta SET budget_limit_micros = ? WHERE id = 1", (enough - 1,)))
        self.go_on(7)
        view = self.look("trial")
        self.assertEqual((self.sent("translate"), view["state"]["chinese"], view["short"], self.tried()["words"]), (0, "没有发", 1, "中文试译没有发，额度不够"))
        view = self.look("trial", cap=str(enough))
        self.assertTrue(view["offer"]["can"])
        self.do("try_translate", token=view["offer"]["token"], cap=str(enough))
        self.assertEqual((self.sent("translate"), self.tried()["chinese"]), (1, "译回"))


class TestTheSameOrderOnly(Sample):
    def test_any_one_thing_different_is_bought_again(self) -> None:
        """要送的和试译的逐项全等才沿用；段、版次、前后文、译名、文风、型号、服务地址，差哪一样都不认。"""
        self.book_of([block("b1", WHOLE), block("b2", WHOLE)])
        self.opened(trial_pages="1", try_translate=True)

        def check(store) -> None:
            asked = tryout.agreed(store).detail
            units, given = [tryout.WorkUnit.from_dict(u) for u in asked["units"]], asked["materials"]
            self.assertIsNotNone(tryout.same_as(store, units, given, asked["model"], asked["service"]))
            first = asked["units"][0]
            changed = tryout.WorkUnit.from_dict({**first, "check_data": {"segment_version_id": first["check_data"]["segment_version_id"] + 1}})
            for name, other in (("少一段", (units[:1], given, asked["model"], asked["service"])), ("换了次序", (units[::-1], given, asked["model"], asked["service"])),
                                ("段改过版", ([changed, *units[1:]], given, asked["model"], asked["service"])),
                                ("后文", (units, {**given, "next_context": [{"segment_id": "U0009", "source_text": "x"}]}, asked["model"], asked["service"])),
                                ("译名", (units, {**given, "glossary": [{"source": "a"}]}, asked["model"], asked["service"])), ("文风", (units, {**given, "style": "平实"}, asked["model"], asked["service"])),
                                ("型号", (units, given, "别的/型号", asked["service"])), ("服务地址", (units, given, asked["model"], {**asked["service"], "host": "other.test"}))):
                with self.subTest(name):
                    self.assertIsNone(tryout.same_as(store, *other))

        self.facts(check)


class TestPicturesThatGoOut(Sample):
    def test_the_sheet_names_exactly_the_pages_that_were_sent(self) -> None:
        """单子上列的页＝离线服务实收页图的页：试读一回，第二次点头一回；范围以外的邻页也在里面，末页后面是空白页也不多带。"""
        pages = ([block("b1", WHOLE)], [block("b1", WHOLE)], [block("b1", WHOLE)], [], [block("b1", WHOLE)])
        for name, trial, allowed, outside in (("末页的后一页空白", "3", "2-3", [4]), ("中间隔着空白页", "3-5", "3-5", [2]), ("隔开两处", "2,5", "2-5", [1])):
            with self.subTest(name):
                self.anew(name)
                self.book_of(*pages)
                self.opened(trial_pages=trial, pages=allowed)
                said = self.opening["goes_out"]
                self.assertEqual(self.pictures("scout"), {*said["transcribe"], *said["seam"]})
                self.assertLessEqual(self.pictures(), {*said["transcribe"], *said["seam"], *said["scout_may"]})
                self.assertEqual(said["outside"], outside)
                said = self.deal("定名")["goes_out"]
                self.assertEqual(self.code, 7, self.said)
                self.assertEqual(self.pictures("scout"), {*said["transcribe"], *said["seam"]})
                self.assertTrue(said["words"].endswith("也会发"), said["words"])


class TestWhatIsLeft(Sample):
    def rows(self) -> list[tuple[str, str]]:
        return [(x["kind"], x["what"]) for x in self.desk.look("书")["left"]]

    def test_waiting_stopped_failed_and_declined_are_told_apart(self) -> None:
        """只是还没办到的不叫缺；停着、没抄出来、没放进要办的、签单时不要的，各说各的。"""
        self.book_of([block("b1", WHOLE)], [block("b1", WHOLE)], [block("b1", WHOLE)])
        self.opened(trial_pages="1")
        self.assertEqual(self.rows(), [("在等", "正文")])  # 原来这里写“缺项（1 条）”
        self.start("书", "停止", [str(self.shelf / "书")])
        self.assertEqual(self.rows(), [("停着", "正文")])
        self.go_on(7)
        self.spoil("p3")
        self.deal("定名", pages="1-3")
        self.assertEqual(self.code, 7, self.said)
        self.assertEqual(self.rows()[:2], [("在等", "正文"), ("没办成", "第 3 页")])
        quoted = self.look("deal", gaps="照做", notes=False, guide=False)
        self.do("sign", sheet="quote", token=quoted["token"], gaps="照做", notes=False, guide=False)
        self.assertEqual(self.code, 0, self.said)
        rows = self.rows()
        self.assertNotIn("正文", [what for _, what in rows])
        self.assertIn(("成品里会缺", "第 3 页"), rows)
        for declined in ("AI 注", "导读", "2 页原书"):
            self.assertIn(("你选了不办", declined), rows)
        self.assertTrue(self.desk.look("书")["can"]["read"])


del TwoSignatures  # 借来当底子的，不在这里重跑

if __name__ == "__main__":
    unittest.main()
