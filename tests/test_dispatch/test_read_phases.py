"""读页分几趟：试读的成果怎样接回正式读页。

先考最能推翻这套做法的一种：试读页的长注接到只准旁观的后一页。以整本一趟办出的底本作对照，书外实收作账。
"""

from __future__ import annotations

import itertools
import json
from unittest import mock

from tests import d_book_scripts as scripts
from tests.d_seeded_book import blk, keep_all, seam
from tests.h_books import PAGES, QuickBook, StagedBook, orders, plain, unittest
from xinyiju import d_draft as d, front_desk
from xinyiju import d_phase
from xinyiju.d_deliver import read_snapshot
from xinyiju.d_flow import ReadDriver
from xinyiju.resume import BookRunner


class TrialCase(QuickBook):
    def one_go(self) -> dict:
        self.quick_book("whole")
        return self.read()

    def check_choices(self, choices: list[tuple[list[str], list[str]]]) -> None:
        """试读页 → 其中正式时要补对校的（手推：页上接了新字，或者后一页这才抄出来）。抄过的页绝不再抄。"""
        whole = plain(self.one_go())
        for n, (pages, again) in enumerate(choices):
            with self.subTest(pages=pages):
                self.quick_book(f"b{n}")
                self.open_phase(d_phase.TRIAL, pages)
                self.read()
                self.open_phase(d_phase.FORMAL, PAGES)
                self.assertEqual(plain(self.read()), whole)
                sent = orders(self.fake)
                once = [o for o in sent if o.startswith(("seam_", "tr_", "ov"))]
                self.assertEqual((len(once), len(set(once))), (10, 10))
                self.assertEqual({o[4:] for o in sent if o.startswith("pf2_")}, {p for p in PAGES if p not in pages} | set(again))
                # 头一回办的两步都发；补对校的那几页，看图的那一步原料一字不差，沿用试读的观察，只发对着新底本查的那一步
                steps = {o: len(list(g)) for o, g in itertools.groupby(sorted(o for o in sent if o.startswith("pf")))}
                self.assertEqual(steps, {o: 1 if o in {f"pf2_{p}" for p in again} else 2 for o in steps})


class TestTrialRecovery(StagedBook):
    def test_formal_retries_a_failed_trial_page_once_after_reopen(self) -> None:
        self.staged(pages=["p5"])
        with mock.patch.dict(self.fake.book.data, {"交不好的": ["tr_p5"]}):
            offer = self.to_start_offer()
        trial = d_phase.current(self.store).result_version_id
        self.assertEqual(read_snapshot(self.store, trial)["pending_pages"], ["p5"])

        self.reopen()
        front_desk.accept_start(self.store, offer["token"])
        self.assertEqual(self.read()["pending_pages"], [])
        self.assertEqual(orders(self.fake).count("tr2_p5"), 1)
        self.assertEqual(self.disp.get_work_order("tr_p5")["status"], "failed")
        self.assertEqual(read_snapshot(self.store, trial)["pending_pages"], ["p5"])

    def test_a_blank_found_only_during_transcription_reports_the_shortfall(self) -> None:
        self.staged(pages=["p5"])
        blank = {**self.fake.book.data["照录"]["p5"], "blank": True, "blocks": []}
        with mock.patch.dict(self.fake.book.data["照录"], {"p5": blank}):
            offer = self.to_start_offer()
        self.assertIn("试读少了 1 页", " ".join(offer["trial_notes"]))


class TestTrialThenFormal(TrialCase):
    def test_a_new_overview_link_requires_proofreading_an_unchanged_trial_page(self) -> None:
        self.quick_book("new-link")
        self.open_phase(d_phase.TRIAL, ["p5"])
        trial = self.read()
        self.open_phase(d_phase.FORMAL, PAGES)
        real = type(self.fake.book)._overview

        def linked(book, request, context):
            result = real(book, request, context)
            segments = context["draft_segments"]
            left = next(s["segment_id"] for s in segments if s["pages"] == ["p1"])
            right = next(s["segment_id"] for s in segments if s["pages"] == ["p5"])
            result["links"].append({"segment_id": left, "other_segment_id": right, "note": "异页关系"})
            return result

        with mock.patch.object(type(self.fake.book), "_overview", linked):
            full = self.read()
        def versions(snap):
            return {s["segment_id"]: s["version_id"] for s in snap["segments"] if s["pages"] == ["p5"]}
        self.assertEqual(versions(trial), versions(full))
        self.assertIn("pf2_p5", orders(self.fake))

    def test_a_note_running_on_to_a_page_only_looked_at(self) -> None:
        whole = self.one_go()
        self.quick_book("staged")
        self.open_phase(d_phase.TRIAL, ["p3"])
        trial = self.read()

        # 只看了第 2、4 页，没有抄，也没有记成办过
        self.assertEqual(orders(self.fake), ["seam_p2_p3", "seam_p3_p4", "pf_p3", "tr_p3", "rv1a_p3", "pf_p3"])  # 先看原页和看接缝同一轮
        self.assertEqual(list(trial["page_progress"]), ["p3"])
        self.assertEqual([p["page_id"] for p in trial["pages"]], ["p3"])
        self.assertEqual({p for s in trial["segments"] for p in s["pages"]}, {"p3"})
        # 接到第 4 页的正文和注如实停在半截，缝记着，不当成毛病起疑
        cut = {s["seam_id"]: (s["applied"], s["unapplied_reason"]) for s in trial["seams"].values()}
        self.assertEqual(cut, {"S001": (False, "那一页还没有抄"), "S002": (False, "那一页还没有抄")})
        self.assertEqual([x["source_kind"] for x in d.adopted(self.store, "program_doubt").values()], ["gap"] * 4)
        note = next(s for s in trial["segments"] if s["note_no"] == "24")
        self.assertTrue(note["text"].endswith("with the Commentaries of Jerom,"))
        kept = {s["segment_id"]: s["version_id"] for s in trial["segments"]}

        # 关掉重开，转成正式：第 3 页不再抄；老段号都还在；长注接上了
        self.reopen()
        before = orders(self.fake)
        self.open_phase(d_phase.FORMAL, PAGES)
        full = self.read()
        after = orders(self.fake)[len(before):]
        self.assertEqual([o for o in after if o.startswith(("seam_", "tr_"))],
                         ["seam_p1_p2", "seam_p4_p5", "tr_p1", "tr_p2", "tr_p4", "tr_p5"])
        self.assertEqual(len(set(o for o in orders(self.fake) if o.startswith(("seam_", "tr_")))), 9)
        ids = {s["segment_id"]: s for s in full["segments"]}
        self.assertLessEqual(set(kept), set(ids))
        self.assertIn("Le Clerc, and Calmet.)", ids[note["segment_id"]]["text"])
        self.assertEqual(ids[note["segment_id"]]["pages"], ["p3", "p4"])
        # 第 3 页的后缝当时没人看得全，补对校一次；它的旧对校单还在，账也还在
        self.assertIn("pf2_p3", after)
        self.assertIn("pf_p3", before)
        # 内容和一趟办完的一字不差
        self.assertEqual(plain(full), plain(whole))
        self.assertEqual(full["unchecked_boundaries"], [])
        # 试读那份底本还照原样取得出
        self.assertEqual(plain(read_snapshot(self.store, trial["snapshot_version_id"])), plain(trial))

    def test_only_pages_really_affected_are_checked_again(self) -> None:
        """两种最刁的：字一个没变、只是后一页才抄出来的要补；末页没变也没有后一页的不补。其余选法在整线里扫。"""
        self.check_choices([(["p3", "p4"], ["p4"]), (["p5"], [])])


class TestBrokenOffHalfway(QuickBook):
    def test_one_received_one_out_one_waiting(self) -> None:
        """试读断在一件已收、一件在外、一件待派的当口，正式读页也断一次：重开以后书外实收每件只有一次。"""
        self.quick_book("whole")
        whole = plain(self.read())
        self.quick_book("staged")
        self.open_phase(d_phase.TRIAL, ["p2", "p3", "p4"])
        self.break_off("tr_p2", "tr_p3", "tr_p4")
        self.read()
        self.open_phase(d_phase.FORMAL, PAGES)
        self.break_off("tr_p1", "tr_p5", None)
        self.assertEqual(plain(self.read()), whole)
        sent = [o for o in orders(self.fake) if o.startswith(("seam_", "tr_"))]
        self.assertEqual((len(sent), len(set(sent))), (9, 9))
        # 账和实收一次对一次，没有结果不明留着
        rows = self.store.conn.execute("SELECT attempt_id, outcome, accounting_state FROM send_attempts").fetchall()
        self.assertEqual({r[0] for r in rows}, {r["attempt_id"] for r in self.fake.get_received_requests()})
        self.assertEqual({tuple(r[1:]) for r in rows}, {("processed", "settled")})

    def break_off(self, received: str, out: str, waiting: str | None) -> None:
        """办到 received 收下；out 对方已经受理、回件没存下；waiting 还没派出去。然后关掉重开。"""
        driver, runner = ReadDriver(self.store, self.disp), BookRunner(self.disp)
        while driver._order_status(received) is None:
            runner.run_until_idle()
            driver.process_results()
            driver.dispatch(driver.plan())
        while driver._order_status(received) != "completed":
            runner.step()
        claimed = self.disp.claim_next_attempt()
        self.assertEqual(claimed.order_id, out)
        with mock.patch.object(self.disp, "persist_raw_response", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.disp.execute_claimed_attempt(claimed)
        self.assertEqual(driver._order_status(out), "in_progress")
        if waiting:
            self.assertEqual(driver._order_status(waiting), "pending")
        self.reopen()


class TestJoiningOldSegments(QuickBook):
    """直接摆好照录和骑缝，专考接到老底本上的几种接法。"""

    LONG = {"p1": [blk("b1", "Opening.")],
            "p2": [blk("b1", "The voyage began", tail="S001_前"), blk("b2", "See [[注:7]].", belongs=()),
                   blk("b3", "A note that runs", "原注", note_no="7", tail="S003_前")],
            "p3": [blk("b1", "in fair weather and went", head="S001_后", tail="S002_前"),
                   blk("b2", "over the page", "原注", head="S003_后", tail="S004_前")],
            "p4": [blk("b1", "on for a month.", head="S002_后"), blk("b2", "The end came."),
                   blk("b3", "and stops here.", "原注", head="S004_后")],
            "p5": [blk("b1", "After.")]}
    SEAMS = (seam("S001", "p2"), seam("S002", "p3"), seam("S003", "p2", prev_role="原注"), seam("S004", "p3", prev_role="原注"))

    def lay(self, name: str, first: list[str], rest: list[str]) -> dict:
        """first 先当试读办到头，rest 再当正式接上。"""
        self.tmp = self.tmp / name
        self.tmp.mkdir()
        self.book({p: self.LONG[p] for p in first}, self.SEAMS, failed=[p for p in PAGES if p not in first])
        self.open_phase(d_phase.TRIAL, first)
        self.run_phase()
        trial = self.snapshot = read_snapshot(self.store, d_phase.current(self.store).result_version_id)
        for pid in rest:
            self.store.save_and_adopt_artifact(artifact_id=pid, artifact_kind="transcribe", content={
                "blocks": self.LONG[pid], "blank": False, "zoom_request": None, "seam_doubts": []})
        self.open_phase(d_phase.FORMAL, PAGES)
        self.run_phase()
        return trial

    def run_phase(self) -> None:
        """默认好件：对校没疑问，复看一律维持，通书整本算一部分。"""
        driver, runner = ReadDriver(self.store, self.disp), BookRunner(self.disp)
        for _ in range(30):
            actions = driver.plan_draft()
            if not actions:
                return
            driver.dispatch(actions)
            for order_id in [r[0] for r in self.store.conn.execute("SELECT order_id FROM work_orders WHERE status='pending'")]:
                order = self.disp.get_work_order(order_id)
                if order["process_name"] == "overview":
                    ids = [s["segment_id"] for s in order["step_materials"]["step1"]["draft_segments"]]
                    self.fake.enqueue(scripts.step(order_id, json.dumps({"links": [], "notes": [], "doubts": [], "parts": [
                        {"first": ids[0], "last": ids[-1], "use": "阅读内容", "name": "正文"}]}, ensure_ascii=False)))
                elif order["process_name"] == "proofread":
                    self.fake.enqueue(*scripts.proofread(order_id))
                else:
                    self.fake.enqueue(scripts.step(order_id, keep_all(order["target_units"])))
            runner.run_until_idle()
        self.fail("调度没有收敛")

    def test_a_middle_page_joins_two_old_segments_into_one(self) -> None:
        trial = self.lay("mid", ["p2", "p4"], ["p1", "p3", "p5"])
        texts = {s["text"]: s["segment_id"] for s in trial["segments"]}
        heads, tails = (texts["The voyage began"], texts["A note that runs"]), (texts["on for a month."], texts["and stops here."])
        full = {s["segment_id"]: s for s in self.snap()["segments"]}
        self.assertEqual([s["text"].split("[[")[0] for s in full.values()], [
            "Opening.", "The voyage began in fair weather and went on for a month.", "See ",
            "A note that runs over the page and stops here.", "The end came.", "After."])
        voyage, see, note = list(full.values())[1:4]
        self.assertEqual((voyage["derived_from"], note["derived_from"]), ([heads[0], tails[0]], [heads[1], tails[1]]))
        self.assertEqual((voyage["pages"], note["pages"], note["note_no"]), (["p2", "p3", "p4"], ["p2", "p3", "p4"], "7"))
        # 注号跟着换成并出来的新号，四个旧号都退役，但还查得到
        self.assertEqual(see["text"], f"See [[注:{note['segment_id']}]].")
        for old in heads + tails:
            self.assertNotIn(old, full)
            self.assertTrue(self.segment(old)["retired"])
        self.assertIn(texts["The end came."], full)  # 没动到的段，号不变

    def test_an_earlier_page_goes_in_front_and_the_old_number_stays(self) -> None:
        trial = self.lay("front", ["p4"], ["p1", "p2", "p3", "p5"])
        old = {s["text"]: s["segment_id"] for s in trial["segments"]}
        # 单看第 4 页，“and stops here.” 是上一页来的续块，不当成没有注号的注起疑
        self.assertEqual(d.adopted(self.store, "program_doubt"), {})
        full = {s["segment_id"]: s for s in self.snap()["segments"]}
        self.assertEqual(full[old["on for a month."]]["text"], "The voyage began in fair weather and went on for a month.")
        note = full[old["and stops here."]]
        self.assertEqual((note["text"], note["note_no"], note["derived_from"]),
                         ("A note that runs over the page and stops here.", "7", []))
        self.assertEqual([s["text"].split("[[")[0][:12] for s in full.values()],
                         ["Opening.", "The voyage b", "See ", "A note that ", "The end came", "After."])


if __name__ == "__main__":
    unittest.main()
