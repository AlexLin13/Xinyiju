"""带注释和导读的书从委托办到网页：真命令、真出图，中途真把进程关掉，成品对着手写的预期核。

从委托、翻译、归并译名、通读、注释导读一路走到网页，什么也不替产品做。独占的只有自己的临时书架。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests import f_book_runs as f
from tests.helpers import REPO_ROOT, make_temp_dir, rmtree_safe
from tests.n_books import FIVE, NoteBook
from tests.test_translate.test_notes import LAMP, LOG, PETREL
from tests.test_web.test_notes_web import PLAIN, WITH_NOTES, WebCase, about
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import n_state, r_make

WORKER = REPO_ROOT / "tests" / "test_integration" / "n_book_worker.py"
ORDERS = ["np_book", "np_book", "nw_A0001", "nw_A0003", "gd_book", "gd_book", "na_1"]


class TestCommandsAndKills(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("notes_")
        self.addCleanup(rmtree_safe, self.root)
        self.book, self.ledger = self.root / "书", self.root / "收件记录"

    def tell(self, *argv, code: int, kill_at: str = "") -> str:
        """另起一个进程敲一条命令；kill_at 点名在哪里真关掉。"""
        done = subprocess.run([sys.executable, str(WORKER), kill_at or "-", *map(str, argv)], capture_output=True, encoding="utf-8")
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout

    def code(self, said: str) -> str:
        return re.findall(r"--码 \"?([0-9a-f]+)", said)[-1]

    def received(self) -> list[str]:
        return [r["order_id"] for r in f.received(self.ledger, "fake_front")]

    def test_killed_at_every_stage_and_finished_by_going_on(self) -> None:
        more = ("--收件记录", self.ledger)
        self.tell("委托", "海港小书", self.book, "--试读", 1, *more, code=7)
        self.tell("确认开工", self.book, "--码", self.code(self.tell("开工单", self.book, code=0)), *more, code=7)
        quote = self.code(self.tell("报价", self.book, "--缺页", "照做", code=0))
        first = ("确认报价", self.book, "--码", quote, "--缺页", "照做", *more)
        self.tell(*first, code=f.EXIT_KILLED, kill_at="n_plan")
        # 依次：问完要查什么；统筹交来还没入账；派写注前、连着派导读前；一组注入账到一半、到最后一步；复审前、落笔前；网页写到一半
        for point in ("after_one_send_completed", "after_response_persist_before_apply", "n_write", "n_guide", "during_apply_after_partial_artifacts",
                      "during_apply_after_settle_before_commit", "n_audit", "n_land", "web_staged"):
            self.tell("继续", self.book, *more, code=f.EXIT_KILLED, kill_at=point)
        self.assertNotIn("办到哪一步：办完了", self.tell("进度", self.book, *more, code=0))
        self.tell("继续", self.book, *more, code=0)
        sent = [o for o in self.received() if o.startswith(("np_", "nw_", "gd_", "na_"))]
        self.assertEqual(sent, ORDERS)  # 关了十回，一件没有重派，也没有多花钱
        f.assert_all_settled(self, self.book, self.ledger, len(self.received()), "fake_front")
        said = self.tell("进度", self.book, *more, code=0)
        for words in ("办到哪一步：办完了", "注释统筹：办了 1 件，共 1 件", "写注：办了 2 件，共 2 件", "写导读：办了 1 件，共 1 件",
                      "注释导读复审：办了 1 件，共 1 件"):
            self.assertIn(words, said)
        html = (self.book / "web" / "v0001" / "index.html").read_text(encoding="utf-8")
        self.assertIn("本书由 AI 翻译并加注，建议联网查证。这是样书，译文是模拟的，不是真译稿<", html)
        self.assertEqual(len(re.findall('class="ai-note"', html)), 3)
        self.assertEqual(len(re.findall('class="guide-text"', html)), 2)
        self.assertNotIn("后来都没有找到", html)
        self.assertIn("早已办完", self.tell("继续", self.book, *more, code=0))
        self.assertEqual(self.received()[-len(ORDERS):], ORDERS)


class TestFivePages(NoteBook):
    def test_one_note_left_and_no_guide_with_the_reason(self) -> None:
        self.open_noted(FIVE)
        self.assertTrue(self.annotate())
        self.assertEqual(list(self.in_use()), ["一个虔诚的穆斯林和宿命论者那样"])
        self.assertNotIn("guide", [u["unit_id"] for r in self.requests("note_audit") for u in r["units"]])
        html = self.publish().index_path.read_text(encoding="utf-8")
        self.assertIn('<dd data-item="导读">没有。写导读的 AI 说明不写：这五页选自三本不同的书，合起来写一篇会误导读者</dd>', html)
        self.assertNotIn('class="guide"', html)
        self.assertIn("自己&lt;不&gt;能这样", html)


class TestReopenAndGoBack(NoteBook):
    def test_reopening_after_every_send_never_sends_or_pays_twice(self) -> None:
        """每收一件就断掉重开，和一口气办完的收件、花费、结果一样。"""
        self.open_noted()
        self.assertTrue(self.annotate())
        want = ([r["order_id"] for r in self.requests()], cm.committed_micros(self.store), self.in_use())

        class Cut(Exception):
            pass

        self.setUp()
        self.open_noted()
        cuts = 0
        for _ in range(60):
            real, seen = self.disp.execute_claimed_attempt, []

            def once(claimed):
                got = real(claimed)
                seen.append(1)
                if len(seen) == 1:
                    raise Cut
                return got

            self.disp.execute_claimed_attempt = once
            try:
                if self.annotate():
                    break
            except Cut:
                cuts += 1
                self.reopen()
        self.assertEqual(cuts, len(want[0]))
        self.assertEqual(([r["order_id"] for r in self.requests()], cm.committed_micros(self.store), self.in_use()), want)

    def test_cut_just_before_each_stage_and_before_landing(self) -> None:
        self.open_noted()
        for point in ("n_plan", "n_write", "n_guide", "n_audit", "n_land"):
            def cut(name, point=point):
                if name == point:
                    raise KeyboardInterrupt(name)

            with self.assertRaises(KeyboardInterrupt):
                self.annotate(fault_hook=cut)
            self.reopen()
        with self.assertRaises(n_state.NotAnnotated):
            n_state.annotations(self.store)
        self.assertEqual(d.adopted(self.store, "ai_note"), {})
        self.assertTrue(self.annotate())
        self.assertEqual(len(self.requests()), 7)
        self.assertEqual(len(d.adopted(self.store, "ai_note")), 3)

    def test_an_old_version_is_remade_with_its_own_notes_and_gone_back_to(self) -> None:
        """第一版的文件夹丢了，照它自己的依据重做，用的是当时的注；整版退回去，注也一起回去。"""
        self.open_noted()
        self.annotate()
        made = self.publish()
        page = lambda result: result.index_path.read_text(encoding="utf-8")
        first, lamp = page(made), self.in_use()["谁也不信那盏灯能一直点着"]
        self.change_note("A0001", text="读者改过的话")
        self.assertIn("读者改过的话", page(self.publish()))
        shutil.rmtree(made.index_path.parent)
        restored = r_make.restore(self.store, "v0001")
        self.assertIsNotNone(restored)
        self.assertEqual(restored.web_version, "v0003")
        self.assertEqual(restored.index_path.read_text(encoding="utf-8"), first)
        self.assertFalse(made.index_path.exists())
        r_make.go_back(self.store, "v0001", r_make.back_offer(self.store, "v0001")["token"])
        self.assertEqual(self.in_use()["谁也不信那盏灯能一直点着"], lamp)
        self.assertNotIn("读者改过的话", page(self.publish()))


class TestAuditLooksUp(NoteBook):
    def test_the_audit_may_look_words_up_once(self) -> None:
        self.open_noted()
        self.answer("note_audit", lambda request, made: {"find_words": ["钟声", "没有的词"], "read_segments": [], "decisions": []}
                    if request.step_no == 1 else {"decisions": made()["decisions"]})
        self.assertTrue(self.annotate())
        first, second = self.requests("note_audit")
        self.assertEqual([x["segment_id"] for x in second["step_context"]["looked_up"]], [self.sid("The bell was heard")])
        self.assertIn("没有的词", second["step_context"]["not_given"][0])
        self.assertEqual(set(self.in_use()), {LAMP, LOG, PETREL})


class TestRefusedAndSplit(NoteBook):
    def test_a_refused_batch_is_split_and_the_rest_goes_on(self) -> None:
        """写注拒答能拆就拆：一半照写，拒到底的那一半没写成，不拖住别的。"""
        self.open_noted(guide=False)
        from dataclasses import replace

        real = self.fake.send

        def send(request):
            got = real(request)
            if request.process_name == "note_write" and "A0002" in [u.unit_id for u in request.units]:
                return replace(got, refused=True, raw_text="我不能写。")
            return got

        self.fake.send = send
        self.fake.send_guarded = lambda request, gate: send(request)
        self.assertTrue(self.annotate())
        self.assertEqual([[u["unit_id"] for u in r["units"]] for r in self.requests("note_write")][:3],
                         [["A0001", "A0002"], ["A0001"], ["A0002"]])
        self.assertEqual(set(self.in_use()), {LAMP, PETREL})


class TestSwitches(WebCase):
    def test_four_switches(self) -> None:
        """成品、派工、顶部提示、制作依据四样一起看。要注、要导读 → 顶部提示、有没有注、有没有导读、书末两项的开头。"""
        sent = {(True, True): ["note_plan", "note_write", "guide", "note_audit"], (True, False): ["note_plan", "note_write", "note_audit"],
                (False, True): ["guide", "note_audit"], (False, False): []}
        table = {(True, True): (WITH_NOTES, True, True, "3 条", "有"), (True, False): (WITH_NOTES, True, False, "3 条", "没有。报价时选了不要"),
                 (False, True): (PLAIN, False, True, "没有。报价时选了不要", "有"),
                 (False, False): (PLAIN, False, False, "没有。报价时选了不要", "没有。报价时选了不要")}
        digests = set()
        for (notes, guide), (notice, has_notes, has_guide, a, b) in table.items():
            with self.subTest(notes=notes, guide=guide):
                self.setUp()
                html = self.noted_page(notes=notes, guide=guide)
                self.assertEqual(list(dict.fromkeys(r["process_name"] for r in self.requests())), sent[notes, guide])
                for r in self.requests("note_audit"):  # 没有稿子的那一样不审
                    self.assertEqual("guide" in [u["unit_id"] for u in r["units"]], guide)
                    self.assertEqual("all_notes" in r["step_context"], notes)
                self.assertIn(f'<p class="notice">{notice}</p>', html)
                self.assertEqual(('class="ai-notes"' in html, 'class="guide"' in html), (has_notes, has_guide))
                self.assertEqual('class="ref ai"' in html, has_notes)
                said = about(html)
                self.assertTrue(said["AI 注"].startswith(a) and said["导读"].startswith(b), said)
                digests.add(self.store.get_adopted_artifact("book", artifact_kind="web_request").content["input_digest"])
        self.assertEqual(len(digests), 4)


if __name__ == "__main__":
    unittest.main()
