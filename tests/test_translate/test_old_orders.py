"""程序换了新的以后，先前办完、办到一半的书照样打得开、办得完。

旧单以存下的为准：问话的措辞、挑哪几处来问、哪些算旧译法、怎样归堆、通读分几份，都是当时的规矩，现在改了不许拿去要求它。
这里先照“从前的规矩”办，再换回现在的程序接着办。以后改措辞、改规矩，这几条不该红；红了就是又拿新话去比旧单了。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from unittest import mock

from tests import f_book_runs
from tests.h_books import ANSWERS, CONFIG, unittest
from tests.helpers import REPO_ROOT
from tests.test_translate.test_names import Broken, NamesCase
from xinyiju import d_draft as d
from xinyiju import e_flow, e_names, e_state, front_desk, n_flow, n_state, quote, workbench
from xinyiju.d_deliver import read_snapshot
from xinyiju.registry import PROCESS_REGISTRY

ASKED_THEN = json.loads((REPO_ROOT / "tests/fixtures/sample_books/real/rename_review_order_as_first_asked.json").read_text(encoding="utf-8"))


def words_then(old: str, row: dict[str, Any]) -> str:
    """2026-12-24 真办过的那本书里，改名复看是这样问的。"""
    return (f"译名改了：原名 {row['source']}（{row['scope']}）现在译作“{row['translation']}”。这里“{old}”说的如果就是它，只照新译法改这一处；"
            "碰巧同字的别的词、别的人，维持不动。不整段重译。")


class OldRules(NamesCase):
    def the_old_program(self):
        """从前的规矩：问法不同，引文给整段，每段各开一张单，短称也算旧译法，名字的原文片段取得长，通读的说明另一种写法。"""
        places, merged, read_sheet = e_names.places, e_names.merged, e_flow._read_sheet

        def old_places(sid, version, text, olds):
            return [replace(p, quote=text, issue=words_then(text[p.start:p.end], olds[text[p.start:p.end]][0]))
                    for p in places(sid, version, text, olds) if text.count(text[p.start:p.end]) == 1 or p.start == text.find(text[p.start:p.end])]

        def old_merged(table, shown, units, verdicts):
            new, said = merged(table, shown, units, verdicts)
            for u in units:
                v = verdicts.get(u["unit_id"])
                if v and u["payload"]["translation"] != v["translation"]:
                    said[v["source"], v["scope"]] = list(dict.fromkeys([*said.get((v["source"], v["scope"]), []), u["payload"]["translation"]]))
            return new, said

        def old_read_sheet(*args):
            sheet = read_sheet(*args)
            sheet.materials["part_note"] = "从前的说明。"
            return sheet

        return mock.patch.multiple(e_names, places=old_places, merged=old_merged, _CONTEXT=300), \
            mock.patch.object(e_state.Facts, "desk", lambda facts, sid: sid), mock.patch.object(e_flow, "_read_sheet", old_read_sheet)

    def under_the_old_program(self, work) -> None:
        patches = self.the_old_program()
        for p in patches:
            p.start()
        try:
            work()
        finally:
            for p in patches:
                p.stop()
        self.reopen()


class TestFinishedLongAgo(OldRules):
    def test_the_old_wording_is_the_one_really_used(self) -> None:
        row = {"source": "Tobias Vane", "translation": "托拜厄斯·韦恩", "scope": "人名，赫丝特的兄弟，渡船船夫；与 Hester Vane 同姓但为另一人。"}
        self.assertEqual(words_then("托拜厄斯", row), ASKED_THEN["issue"])

    def test_a_finished_book_opens_and_nothing_is_redone(self) -> None:
        """名字也照从前的样子：译者报的“海燕”是定下的“海燕号”的一部分，当时算旧译法，现在不算。"""
        self.opened()
        data = self.answers()
        entry = next(e for e in data["译文"] if e["开头"].startswith("That winter"))
        entry["没定就译"]["Petrel"] = entry["新名字"][0]["translation"] = data["归并"][0]["报"][1] = "海燕"
        self.under_the_old_program(self.translate)
        self.assertEqual(self.changes()[0][1][0], ("Petrel", ["海燕"], "海燕号"))
        count = len(self.sent_now())
        states = self.go()
        self.assertEqual(({s.state for s in states.values()}, len(self.sent_now())), ({"译成", "不译"}, count))
        self.assertIn("把海燕号领进港来", self.text("That winter"))
        self.assertEqual(len(e_state.note_candidates(self.store, read_snapshot(self.store))), 7)


class TestHalfWay(OldRules):
    def test_sheets_already_made_out_are_sent_as_they_are(self) -> None:
        """停在每一种单刚开出、还没发的时候换程序：照原样发出去，后面的照新规矩办，一件不重。"""
        for prefix in ("mg_", "nr_", "rd_", "tv3_"):
            with self.subTest(prefix):
                self.setUp()
                self.opened()
                self.under_the_old_program(lambda: self.stop_after(prefix))
                waiting = {r[0]: (r[1], r[2]) for r in self.store.conn.execute(
                    "SELECT order_id, target_units_json, step_materials_json FROM work_orders WHERE status = 'pending'")}
                self.assertTrue(any(o.startswith(prefix) for o in waiting))
                states = self.translate()
                self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
                sent = self.sent_now()
                self.assertEqual(len(sent), len(set(sent)))
                self.assertLessEqual(set(waiting), set(sent))
                for oid, kept in waiting.items():
                    row = self.store.conn.execute("SELECT target_units_json, step_materials_json FROM work_orders WHERE order_id = ?", (oid,)).fetchone()
                    self.assertEqual((row[0], row[1]), kept)

    def test_a_round_cut_in_two_is_finished_with_the_new_rules(self) -> None:
        """一轮只开出头一张就断，再开时归堆、分份、分批的规矩都变了：开过的照算，没问到的另拟，号不重、段不漏。"""
        for prefix, config in (("nr_", CONFIG), ("rd_", replace(CONFIG, read_through_chars=170)), ("tl_", CONFIG)):
            with self.subTest(prefix):
                self.setUp()
                self.opened()
                data = self.answers()
                data["归并"][1]["归到"] = data["归并"][0]["归到"] = {"source": "Petrel", "translation": "彼得号", "scope": "船"}  # 两段都要改
                self.disp.config = config
                real, opened = self.disp.create_work_order, []

                def create(**kwargs):
                    if kwargs["order_id"].startswith(prefix) and opened:
                        raise Broken
                    real(**kwargs)
                    opened.extend([1] if kwargs["order_id"].startswith(prefix) else [])

                def cut() -> None:
                    with mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Broken):
                        self.go()

                self.under_the_old_program(cut)
                self.answers().update(data)
                self.disp.config = replace(CONFIG, batch_size=5, context_segments=3, read_through_chars=100)
                states = self.translate()
                self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
                self.assertEqual(self.text("That winter"), "那年冬天，他的堂弟罗引水把彼得号领进港来，桅杆四周海鸥叫个不停。")
                self.assertIn("彼得号\t一八四〇年", self.text("Ship\tLost"))
                sent = [o for o in self.sent_now() if not o.startswith("rd_")]
                self.assertEqual(len(sent), len(set(sent)))
                parts = {r["units"][0]["unit_id"]: r["step_context"]["reading_segments"] for r in self.requests("read_through")}  # 先查过一次的发两回
                read = [s["segment_id"] for shown in parts.values() for s in shown]
                self.assertEqual(len(read), len(set(read)))
                self.assertEqual(set(read), {sid for sid, s in states.items() if s.state == "译成"} - {self.seg("BOOKS PRINTED")})


class TestRetiredSample(NamesCase):
    """海港小书换过一版。先前照旧那一版开了、没办完的，凭原件的校验值认得出旧回件册，接着办得完；开新书的单子里没有它。"""

    OLD = "海港小书（虎贲版）"

    def test_a_book_begun_on_the_old_sample_is_finished(self) -> None:
        self.staged(sample=self.OLD)
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.reopen()  # 停在正式读页当中
        self.assertEqual(self.fake.book.name, self.OLD)
        self.read()
        self.assertTrue(quote.name_book(self.store, self.disp))
        quote.accept_quote(self.store, quote.make_quote(self.store, gaps="照做")["token"], gaps="照做")
        self.before = 0
        self.stop_after("tl_")
        self.reopen()
        self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})
        self.assertFalse([s for s in read_snapshot(self.store)["segments"] if s["text"].startswith("That winter")])
        self.assertTrue(n_flow.annotate_book(self.store, self.disp))
        self.assertTrue(n_state.annotations(self.store).notes)

    def test_it_cannot_be_opened_again(self) -> None:
        self.assertNotIn(self.OLD, [s["name"] for s in workbench.samples().values()])
        self.assertEqual(len(workbench.samples()), 2)
        folder, pdf = self.tmp / "新书", self.tmp / "旧样书.pdf"
        pdf.write_bytes(next(b.pdf for b in ANSWERS.values() if b.name == self.OLD))
        for source in (self.OLD, pdf):
            code, said = f_book_runs.command("委托", source, folder, "--收件记录", self.tmp / "账")
            self.assertEqual((code, folder.exists()), (2, False), said)


class TestStillNotFooled(OldRules):
    def test_facts_in_an_old_sheet_are_still_checked(self) -> None:
        """措辞不比了，事实照核：指着别处的字、写的不是那条记录的新译法、拿的不是当时那一稿，一件也不发。"""
        self.opened()
        self.under_the_old_program(lambda: self.stop_after("nr_"))
        order_id = next(r[0] for r in self.store.conn.execute("SELECT order_id FROM work_orders WHERE order_id LIKE 'nr_%'"))

        def write(units: list) -> None:
            with self.store.immediate_transaction() as conn:
                conn.execute("UPDATE work_orders SET target_units_json = ?, remaining_units_json = ? WHERE order_id = ?",
                             (*[json.dumps(units, ensure_ascii=False)] * 2, order_id))

        good, count = self.disp.get_work_order(order_id)["target_units"], len(self.sent_now())
        other = self.store.get_adopted_artifact(self.seg("On the night"), artifact_kind="translation").version_id
        for name, change in {"别处的字": lambda u: u["check_data"].update(place=[0, 2]),
                             "别的新译法": lambda u: u["payload"].update(issue="译名改了：现在译作“随便”。"),
                             "别的译文版": lambda u: u["check_data"].update(translation_version_id=other),
                             "别的换版": lambda u: u["check_data"].update(change_id="N0009"),
                             "引文不在译文里": lambda u: u["payload"].update(quote="没有这句")}.items():
            with self.subTest(name):
                bad = json.loads(json.dumps(good))
                change(bad[0])
                write(bad)
                with self.assertRaises(e_state.FactsBroken):
                    self.go()
                self.assertEqual(len(self.sent_now()), count)
        write(good)
        self.assertEqual({s.state for s in self.translate().values()}, {"译成", "不译"})


if __name__ == "__main__":
    unittest.main()
