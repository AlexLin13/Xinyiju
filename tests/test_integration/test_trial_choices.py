"""五页样书分阶段办的整本：试读挑哪几页都不影响最后那本书；整本和半本都办到译文落定。

用小页图，不独占什么；单种约半秒。快检里只留两种最刁的（test_read_phases），其余放在这里。
"""

from __future__ import annotations

import json
import re

from tests.h_books import unittest
from tests.helpers import REPO_ROOT
from tests.test_dispatch import test_read_phases
from tests.test_translate import test_quote
from xinyiju import e_state, front_desk, quote
from xinyiju.d_deliver import read_snapshot


class TestEveryChoice(test_read_phases.TrialCase):
    def test_every_other_choice_ends_in_the_same_book(self) -> None:
        self.check_choices([(["p1"], ["p1"]), (["p2"], ["p2"]), (["p4"], ["p4"]), (["p1", "p5"], ["p1"]),
                            (["p2", "p4"], ["p2", "p4"]), (["p1", "p2", "p3"], ["p3"])])


class TestTheFivePages(test_quote.QuoteCase):
    """五页样书分阶段办，译文和一路办的那本落在同样的字上；只委托半截的，被页界切断的段也办得完。"""

    def test_whole_book_ends_on_the_same_words(self) -> None:
        self.staged(trial=2)
        quote.accept_quote(self.store, self.to_quote()["token"])
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成"})
        prepared = json.loads((REPO_ROOT / "tests/fixtures/work_order_e/five_pages/translations.json").read_text(encoding="utf-8"))
        want = {**prepared["initial"], "U0001": prepared["u0001"]["after"], "U0020": prepared["u0020"]["after"]}
        got = [self.store.get_artifact_by_version_id(s.translation_version_id).content["translation"] for s in states.values()]
        bare = lambda t: re.sub(r"\[\[(注|缺):[^\]]*\]\]", r"[[\1]]", t)  # noqa: E731 - 号跟着试读页变，字不变
        self.assertEqual([bare(t) for t in got], [bare(t) for t in want.values()])

    def test_half_a_book_is_finished_and_says_so(self) -> None:
        self.staged()
        self.to_start_offer()
        offer = front_desk.start_offer(self.store, pages=["p2", "p3"])
        front_desk.accept_start(self.store, offer["token"], pages=["p2", "p3"])
        self.read()
        quote.name_book(self.store, self.disp)
        sheet = quote.make_quote(self.store)
        self.assertEqual((sheet["not_asked"], sheet["pending"]), ([1, 4, 5], []))
        quote.accept_quote(self.store, sheet["token"])
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成"})
        missing = e_state.missing_items(self.store, read_snapshot(self.store), states)
        self.assertEqual({k: v for k, v in missing.items() if v}, {})


if __name__ == "__main__":
    unittest.main()
