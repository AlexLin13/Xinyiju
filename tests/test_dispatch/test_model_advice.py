"""逐道工序的选型建议：三本自造的书、能力和价的反例。只看本机，不发请求；建议不改派单。"""

from __future__ import annotations

import copy
import json
import socket
import unittest
from typing import Any
from unittest import mock

from tests import advice_books as books
from tests.helpers import own_settings
from tests import api_wires as w
from tests.money_by_hand import PRICE
from tests.test_dispatch.test_token_gate import GOOD, Ledger
from xinyiju import book_traits, commission as cm, connections, model_advice as advice, scenes
from xinyiju import plan as plans

OPUS, SONNET = "anthropic/claude-opus-5-6", "anthropic/claude-sonnet-5-6"
HALF = {k: str(float(v) / 2) for k, v in PRICE.items()}
LOOKING = {"scout", "seam_observe", "transcribe", "proofread", "reading_review", "fix_review"}


class Advised(unittest.TestCase):
    def setUp(self) -> None:
        own_settings(self)
        connections.set_rates(OPUS, PRICE)
        connections.set_rates(SONNET, HALF)
        wall = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("看建议不许联网"))
        wall.start()
        self.addCleanup(wall.stop)

    def see(self, book: tuple, plan: dict[str, Any] | None = None, trial: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
        plan = plan or plans.make({"default": OPUS})
        before = copy.deepcopy(plan)
        traits = book_traits.look(books.pdf(book))
        if trial is not None:
            traits["trial"] = trial
        made = advice.advise(plan, scenes.before_opening(plan, len(book), 2)["estimates"]["whole"], traits, len(book))
        self.assertEqual(plan, before)
        self.last = made
        return {r["process"]: r for r in made["rows"]}

    def only(self, **facts: Any) -> Any:
        """只留官方这两个型号，另改它们的几样事实。"""
        real = {OPUS: connections.fact(OPUS), SONNET: connections.fact(SONNET)}
        return mock.patch.object(advice, "_candidates", lambda: {ref: {**f, **facts.get(ref.rsplit("/", 1)[1].split("-")[1], {})} for ref, f in real.items()})


class ThreeBooks(Advised):
    def test_the_pages_are_told_apart_one_by_one(self) -> None:
        want = {"清晰": (books.CLEAR, [1, 2, 3, 4, 5, 6], [], []), "扫描": (books.SCANNED, [], [1, 2, 4, 6], [3, 5]), "混合": (books.MIXED, [1, 2, 6], [3, 4, 5], [])}
        for name, (book, clear, hard, unsure) in want.items():
            with self.subTest(name):
                seen = book_traits.look(books.pdf(book))
                self.assertEqual([seen["groups"][g] for g in ("清楚", "难", "说不准")], [clear, hard, unsure])
        seen = {p["page"]: "".join(p["why"]) for p in book_traits.look(books.pdf(books.MIXED))["pages"]}
        self.assertIn("像注的", seen[3])
        self.assertIn("110 点", seen[4])
        self.assertIn("短行多", seen[5])

    def test_every_process_has_a_row_and_untested_ones_never_win(self) -> None:
        for name, book in (("清晰", books.CLEAR), ("扫描", books.SCANNED), ("混合", books.MIXED)):
            with self.subTest(name):
                rows = self.see(book)
                self.assertEqual(set(rows), {p["name"] for p in plans.processes()})
                for r in rows.values():
                    self.assertEqual((r["advice"], r["suggest"], r["current"]), ("keep", None, OPUS))
                    self.assertTrue(r["basis"])
                    other = next(x for x in r["alternatives"] if x["model"] == SONNET)  # 便宜一半，可是没有跑过
                    self.assertTrue(other["risk"])
                    if r["in_sheet"]:
                        self.assertTrue(other["against"]["high"].startswith("-"))
                self.assertEqual({r["process"] for r in rows.values() if r["images"]}, LOOKING)
                self.assertEqual({r["confidence"] for r in rows.values() if r["process"] == "transcribe"}, {"中" if name == "清晰" else "低"})

    def test_hard_pages_in_a_mixed_book_raise_the_bar(self) -> None:
        """两个都在别的真书上跑过、另一个便宜：清晰的书可以建议换，有三页难的不建议。"""
        with self.only(sonnet={"trust": "run"}):
            easy, mixed = self.see(books.CLEAR), self.see(books.MIXED)
        self.assertEqual((easy["transcribe"]["advice"], easy["transcribe"]["suggest"]), ("change", SONNET))
        self.assertEqual(mixed["transcribe"]["advice"], "keep")
        self.assertIn("第 3–5 页难", mixed["transcribe"]["basis"])
        self.assertEqual(mixed["translate"]["suggest"], SONNET)  # 只看文字的几道不受难页影响


class Challenges(Advised):
    def test_blind_models_never_get_the_pages(self) -> None:
        for sees, words in ((False, "不能看图"), (None, "不知道能不能看图")):
            with self.subTest(sees), self.only(sonnet={"trust": "run", "sees_images": sees}):
                rows = self.see(books.CLEAR)
                for name in LOOKING:
                    self.assertEqual(rows[name]["advice"], "keep")
                    self.assertIn({"model": SONNET, "why": words}, rows[name]["ruled_out"])
                self.assertEqual(rows["translate"]["suggest"], SONNET)

    def test_swapping_the_names_swaps_nothing_but_the_names(self) -> None:
        first = self.see(books.CLEAR)["translate"]
        real = {OPUS: connections.fact(OPUS), SONNET: connections.fact(SONNET)}
        told = {ref: {k: v for k, v in f.items() if k not in ("model", "label")} for ref, f in real.items()}
        turned = {OPUS: {**real[OPUS], **told[SONNET]}, SONNET: {**real[SONNET], **told[OPUS]}}
        connections.set_rates(OPUS, HALF)
        connections.set_rates(SONNET, PRICE)
        with mock.patch.object(advice, "_candidates", lambda: turned):
            plan = {**plans.make({"default": SONNET}), "services": {SONNET: turned[SONNET]}}
            second = self.see(books.CLEAR, plan)["translate"]
        self.assertEqual((first["advice"], first["confidence"], first["basis"], first["cost"]), (second["advice"], second["confidence"], second["basis"], second["cost"]))
        self.assertEqual((second["current"], second["suggest"]), (SONNET, None))

    def test_no_price_is_never_called_cheaper(self) -> None:
        connections.set_rates(SONNET, {"input": "0.1"})
        with self.only(sonnet={"trust": "run"}):
            row = self.see(books.CLEAR)["translate"]
        other = next(x for x in row["alternatives"] if x["model"] == SONNET)
        self.assertEqual((row["advice"], other["against"], other["cost"]["high"], other["cost"]["lacking"]), ("keep", None, None, ["输出"]))

    def test_two_currencies_are_not_compared(self) -> None:
        connections.set_rates(SONNET, {**HALF, "currency": "CNY"})
        with self.only(sonnet={"trust": "run"}):
            row = self.see(books.CLEAR)["translate"]
        self.assertEqual((row["advice"], next(x for x in row["alternatives"] if x["model"] == SONNET)["against"]), ("keep", None))

    def test_too_small_for_the_whole_book(self) -> None:
        with self.only(sonnet={"trust": "run", "context_tokens": 9_000, "max_output_tokens": 8_000}):
            rows = self.see(books.CLEAR)
        for name in ("overview", "read_through"):
            self.assertTrue(any(x["model"] == SONNET for x in rows[name]["ruled_out"]), name)

    def test_nobody_can_says_why(self) -> None:
        with self.only(opus={"sees_images": None}, sonnet={"sees_images": False}):
            plan = plans.make({"default": OPUS})
            plan["services"][OPUS]["sees_images"] = None
            rows = self.see(books.CLEAR, plan)
        self.assertEqual((rows["transcribe"]["advice"], rows["transcribe"]["suggest"]), ("blocked", None))
        self.assertIn("现有的模型都不能用", rows["transcribe"]["words"])
        self.assertEqual(rows["translate"]["advice"], "keep")


class AfterTheTrial(Advised):
    def trial(self, model: str, unsure: int = 0, page: int = 4) -> dict[str, Any]:
        page = {"page": page, "model": model, "notes": 0, "tables": 0, "unsure": unsure, "copied": True, "why": []}
        return {"pages": [page], "unsure": unsure, "lost": []}

    def test_only_a_clean_trial_by_the_same_model_counts(self) -> None:
        for name, trial, want in (("抄过难页", self.trial(OPUS), "高"), ("只抄过容易的页", self.trial(OPUS, page=1), "低"), ("留了疑问", self.trial(OPUS, 1), "低"),
                                  ("便宜的只抄过容易的页", self.trial(SONNET, page=1), "低")):
            with self.subTest(name):
                row = self.see(books.MIXED, trial=trial)["transcribe"]
                self.assertEqual((row["advice"], row["confidence"]), ("keep", want))
        row = self.see(books.MIXED, trial=self.trial(SONNET))["transcribe"]  # 便宜的那个在这本书的难页上办成过，才够格
        self.assertEqual((row["advice"], row["suggest"]), ("change", SONNET))

    def test_one_who_only_copied_is_not_said_to_have_checked(self) -> None:
        """照录是便宜的那个、对校是贵的那个：便宜的不能说成在这本书上办成过对校。"""
        trial = {**self.trial(SONNET), "did": {"transcribe": [SONNET], "proofread": [OPUS]}}
        rows = self.see(books.MIXED, trial=trial)
        self.assertEqual((rows["transcribe"]["advice"], rows["proofread"]["advice"], rows["proofread"]["confidence"]), ("change", "keep", "高"))
        both = {**trial, "did": {**trial["did"], "proofread": [OPUS, SONNET]}}  # 两家混着办的，谁也不算
        self.assertEqual(self.see(books.MIXED, trial=both)["proofread"]["confidence"], "低")

    def test_a_dear_top_tier_is_not_called_cheaper(self) -> None:
        connections.set_rates(SONNET, {**HALF, "tiers": [{"above": 200_000, **{k: str(float(v) * 4) for k, v in PRICE.items()}}]})
        trial = {**self.trial(SONNET), "did": {"transcribe": [SONNET]}}
        self.assertEqual(self.see(books.MIXED, trial=trial)["transcribe"]["advice"], "keep")

    def test_what_changed_is_told_and_nothing_is_switched(self) -> None:
        self.see(books.MIXED)
        before = self.last
        self.see(books.MIXED, trial=self.trial(OPUS))
        changed = {x["process"]: x for x in advice.compare(before, self.last)}
        self.assertEqual((changed["transcribe"]["before"]["confidence"], changed["transcribe"]["after"]["confidence"]), ("低", "高"))
        self.assertNotIn("translate", changed)

    def test_picking_one_changes_only_that_one(self) -> None:
        plan = plans.make({"default": OPUS})
        made = plans.make(advice.picked(plan, {"translate": SONNET}))
        self.assertEqual((made["processes"], plans.model_for(made, "translate"), plans.model_for(made, "transcribe")), ({"translate": SONNET}, SONNET, OPUS))
        self.assertEqual(plan["processes"], {})
        with self.assertRaises(ValueError):
            advice.picked(plan, {"没有这道": SONNET})


class TakenUp(Ledger):
    def test_only_the_signed_choice_reaches_the_wire(self) -> None:
        """照建议改了一道：要照码再点一次才算；点了以后真发出去的型号就是它，别的工序、别的书不动。"""
        store, other = self.book("这本", default=OPUS), self.book("那本", default=OPUS, book_id="b2")
        wire = w.ApiWire(answer=lambda body: w.anthropic(GOOD, model=json.loads(body)["model"]))
        disp, disp2 = self.dispatcher(store, wire), self.dispatcher(other, wire)
        disp.pause_book("看一看")
        plan = advice.picked(plans.current(store), {"translate": SONNET})
        offer = plans.change_offer(store, plan=plan)
        with self.assertRaises(cm.StaleConfirmation):
            plans.accept_change(store, "000000000000", plan=plan)
        self.assertEqual(plans.model_for(plans.current(store), "translate"), OPUS)  # 没点成，原选不动
        plans.accept_change(store, offer["token"], plan=plan)
        disp.resume_book()
        for d in (disp, disp2):
            self.order(d)
            self.one(d)
        self.assertEqual([b["model"] for b in wire.bodies], ["claude-sonnet-5-6", "claude-opus-5-6"])
        self.assertEqual(plans.model_for(plans.current(store), "copyedit"), OPUS)


if __name__ == "__main__":
    unittest.main()
