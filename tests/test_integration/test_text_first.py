"""先读：正文定了稿就能读、能带走，附项办成什么样都不碍着；欠什么写明，账不动，程序丢了件两种都不出。

书是海港小书、五页样书，走产品自己的办附项、出版、核对；预期手写。页图是 1×1 的小图。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from dataclasses import replace
from unittest import mock

from tests import f_book_runs as f
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, rmtree_safe
from tests.n_books import FIVE, NoteBook
from xinyiju import app_annex, book_app, e_check, e_publish, e_state, e_store, edition, n_state, r_edit, r_make, r_state, takeaway
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju.connector import ConnectorQueryResult, ConnectorResponse
from xinyiju.e_check import WebCheckError

BOTH = "这一份先给你读正文。选了的AI 注、导读还没有办齐，不在这一份里；办齐以后另出完整的一版，这一份照旧留着。"
NOT_IN = "还没有办齐，不在这一份里"


def about(html: str) -> dict[str, str]:
    return {k: re.sub("<[^>]+>", "", v) for k, v in re.findall(r'(?s)<dd data-item="([^"]+)">(.*?)</dd>', html)}


class TextCase(NoteBook):
    def setUp(self) -> None:
        super().setUp()
        for where in (e_state, e_check):
            self.patch(where, "check_draft", lambda store, config, pages=None: None)

    def web(self, **given) -> e_publish.WebResult:
        """和读者一样：先不带码要；问了挂账，照码再要。问过没有记在 asked。"""
        self.asked = False
        try:
            return e_publish.make_web(self.store, **{"new": True, **given})
        except e_publish.NeedsConfirmation as exc:
            self.asked = True
            return e_publish.make_web(self.store, **{"new": True, **given}, confirm=exc.token)

    def states(self) -> dict[str, str]:
        return {x["what"]: x["state"] for x in n_state.standing(self.store)}

    def owed(self) -> list[tuple[str, str, bool]]:
        return [(x["what"], x["state"], x["can_redo"]) for x in n_state.lacking(self.store)]

    def ledger(self) -> tuple:
        """派工单、收发、已计占额、书外实收：读和做网页，这几样一个数也不许变。"""
        rows = [self.store.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("work_orders", "send_attempts", "decisions")]
        return (*rows, cm.committed_micros(self.store), len(self.requests()))

    def unanswered(self, process: str, status: str, **more) -> None:
        """这道工序的每一次发送都是这个下场。"""
        real = self.fake.send_guarded

        def send(request, gate):
            if request.process_name != process:
                return real(request, gate)
            return ConnectorResponse(request.attempt_id, status, **more)

        self.fake.send_guarded = send
        self.patch(type(self.fake), "query", lambda this, attempt_id, *a, **k: ConnectorQueryResult(attempt_id, "unknown"))


class TestWhateverHappensToTheExtras(TextCase):
    def cut_at(self, point: str) -> None:
        def cut(name: str) -> None:
            if name == point:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.annotate(fault_hook=cut)

    def refuse_plan(self) -> None:
        self.unanswered("note_plan", "connector_unavailable", error_code="这一件装不下：预留输出超过型号上限")
        self.assertFalse(self.annotate())

    def lose_plan(self) -> None:
        self.unanswered("note_plan", "no_response")
        self.assertFalse(self.annotate())

    def lose_guide(self) -> None:
        self.unanswered("guide", "connector_unavailable", error_code="这一件装不下：预留输出超过型号上限")
        self.assertFalse(self.annotate())

    def halt_midway(self) -> None:
        self.cut_at("n_audit")
        self.disp.stop_book()

    def test_the_text_opens_and_says_what_is_missing(self) -> None:
        """怎样断 → 两项各算哪一种、说给读者听的那一句。每一种都做得出正文，账一个数不动，原注都在。"""
        table = {
            "还没开始": (lambda: None, "未到", "未到", "正文可读。AI 注还没开始，导读还没写。此份不含这两项。"),
            "定了要注哪里": (lambda: self.cut_at("n_guide"), "未到", "未到", "正文可读。AI 注要注的地方定了，还没动笔，导读还没写。此份不含这两项。"),
            "写到一半": (self.lose_guide, "未到", "在办", "正文可读。AI 注写好了，还没审，导读正在写。此份不含这两项。"),
            "容量拒发": (self.refuse_plan, "在办", "未到", "正文可读。AI 注正在统筹哪些地方要注，导读还没写。此份不含这两项。"),
            "没有回音": (self.lose_plan, "未知", "未到", "正文可读。AI 注正在统筹哪些地方要注，导读还没写。此份不含这两项。"),
            "停在复审前": (self.halt_midway, "未到", "未到", "正文可读。AI 注写好了，还没审，导读还没审。此份不含这两项。"),
        }
        for name, (happen, notes, guide, words) in table.items():
            with self.subTest(name):
                self.setUp()
                self.open_noted()
                e_publish.settle_text(self.store)
                happen()
                self.reopen()
                before = self.ledger()
                now = edition.current(self.store)
                self.assertEqual((now.scope, now.notes, now.guide), ("正文", (), None))
                got = self.states()
                self.assertEqual([x["what"] for x in now.lacking], ["AI 注", "导读"])
                self.assertFalse(any(x["can_redo"] for x in now.lacking), "还没有交代的不叫没办成")
                self.assertEqual((got, edition.reading_words(self.store)), ({"AI 注": notes, "导读": guide}, words))
                made = self.web(copy_pages=False)
                self.assertFalse(self.asked, "第 7 页没抄出来，报价时说过照做，不再问")
                html = made.index_path.read_text(encoding="utf-8")
                self.assertEqual(re.findall(r'<p class="scope">(.*?)</p>', html), [BOTH])
                self.assertEqual((about(html)["AI 注"], about(html)["导读"]), (NOT_IN, NOT_IN))
                self.assertIn("<h2>原注</h2>", html)
                self.assertNotRegex(html, 'class="(ai-note|guide)"|AI注')
                self.assertIn("本书由 AI 翻译，建议联网查证", html)
                self.assertEqual(about(html)["没抄出来"], "原书第 7 页")  # 附项不混进四类挂账
                self.assertEqual(self.ledger(), before)
                status = book_app.book_status(self.store, None, book_app.DEFAULT_CONFIG)
                self.assertEqual({k: status["readable"][k] for k in ("ready", "version", "scope", "entry_exists")},
                                 {"ready": True, "version": "v0001", "scope": "正文", "entry_exists": True})
                self.assertEqual(status["stage"], "作注和导读")

    def test_settled_answers_are_not_nagged_about(self) -> None:
        """没选、明说不写、审完全删、留下：都算有了交代，出的是完整的，不列欠项，也不给补办。"""
        self.open_noted(notes=False, guide=False)
        self.assertEqual((self.states(), self.owed(), edition.current(self.store).scope), ({"AI 注": "没选", "导读": "没选"}, [], "完整"))

        self.setUp()
        self.open_noted(FIVE)
        self.assertTrue(self.annotate())
        self.assertEqual((self.states(), self.owed()), ({"AI 注": "已留", "导读": "明决不写"}, []))

        self.setUp()
        self.open_noted()
        self.answer("note_audit", lambda request, made: {"find_words": [], "read_segments": [], "decisions": [
            {"id": u.unit_id, "verdict": "删", "why": "没有损失"} for u in request.units]})
        self.assertTrue(self.annotate())
        self.assertEqual((self.states(), self.owed()), ({"AI 注": "审删", "导读": "审删"}, []))
        for annex in ("AI 注", "导读"):
            self.assertIsNone(app_annex.offer(self.store, annex)["token"], "审删的不重试")
        self.assertNotIn('class="scope"', self.web().index_path.read_text(encoding="utf-8"))

    def test_the_text_first_then_the_whole_book_as_another_version(self) -> None:
        """先读的先出，附项照样办完，完整的另出一版；先读的那一份一个字节不动，挂账不问第二遍，正文不重买。"""
        self.open_noted()
        e_publish.settle_text(self.store)
        first = self.web(copy_pages=False)
        folder = first.index_path.parent
        self.assertFalse((folder / "pages").exists(), "没说要带走，整页原图不另抄")
        self.assertEqual(e_store.read_web_file(self.store, d.adopted(self.store, "web_version")["v0001"], "pages/page-0004.png"),
                         self.store.read_original_bytes("page_img_p4"))
        page = first.index_path.read_bytes()
        sheet = takeaway.look(self.store)
        self.assertEqual((sheet["scope"], sheet["lacking"], sheet["problem"]),
                         ("正文", ["AI 注还没有办齐，不在这一份里", "导读还没有办齐，不在这一份里"], ""))
        for content in takeaway.CONTENTS:  # 六种都带得走；扫描图取书内原件，不往那一版里添文件
            for fmt in takeaway.FORMATS:
                got = takeaway.take(self.store, self.tmp, content=content, fmt=fmt)
                self.assertIn("还没有办齐", got["said"])
        self.assertFalse((folder / "pages").exists())
        again = self.web(copy_pages=True)
        self.assertEqual((again.web_version, again.made_now, self.asked), ("v0001", False, False))
        self.assertEqual(len(list((folder / "pages").iterdir())), 8)
        self.assertEqual(first.index_path.read_bytes(), page)

        self.assertTrue(self.annotate())
        self.assertEqual(self.states(), {"AI 注": "已留", "导读": "已留"})
        now = edition.current(self.store)
        self.assertTrue(e_publish.behind(self.store, now))
        self.assertEqual(e_publish.look(self.store)["state"], "有改动")
        whole = self.web()
        self.assertEqual((whole.web_version, whole.made_now, self.asked), ("v0002", True, False))
        html = whole.index_path.read_text(encoding="utf-8")
        self.assertEqual((html.count('class="ai-note"'), 'class="scope"' in html), (3, False))
        self.assertEqual(first.index_path.read_bytes(), page)
        self.assertFalse(e_publish.behind(self.store, now))
        self.assertEqual({r["process_name"] for r in self.requests()}, {"note_plan", "note_write", "guide", "note_audit"})

    def test_the_extras_arrive_while_the_text_is_being_made(self) -> None:
        """先读的正文做到一半，附项办齐了：接着办直接出完整的，不停下来问；落过文件的那一份照样认回，不冒充办完。"""
        for point, whole in (("web_staged", "v0001"), ("web_prepared", "v0002"), ("web_renamed", "v0002")):
            with self.subTest(point):
                self.setUp()
                self.open_noted()
                e_publish.settle_text(self.store)

                def cut(name: str) -> None:
                    if name == point:
                        raise KeyboardInterrupt

                with self.assertRaises(KeyboardInterrupt):
                    self.web(copy_pages=False, fault_hook=cut)
                self.reopen()
                self.assertTrue(self.annotate())
                before = self.ledger()
                made = self.web(new=False)
                self.assertEqual((made.web_version, made.made_now), (whole, True))
                html = made.index_path.read_text(encoding="utf-8")
                self.assertEqual((html.count('class="ai-note"'), 'class="scope"' in html), (3, False))
                self.assertEqual((e_publish.look(self.store)["state"], self.ledger()), ("最新", before))
                if whole == "v0002":  # 先读的那一份也收齐了，仍写明只有正文
                    self.assertIn('class="scope"', (made.index_path.parents[1] / "v0001" / "index.html").read_text(encoding="utf-8"))

    def test_the_words_moved_on_while_the_text_was_being_made(self) -> None:
        """不只是附项办齐，书上别的也动过：照旧停下来说明，不悄悄换掉。"""
        self.open_noted()
        e_publish.settle_text(self.store)

        def cut(name: str) -> None:
            if name == "web_staged":
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.web(copy_pages=False, fault_hook=cut)
        self.reopen()
        self.assertTrue(self.annotate())
        real = e_publish._basis_now
        with mock.patch.object(e_publish, "_basis_now", lambda *a, **k: {**real(*a, **k), "书名": "换过的书名"}), \
                self.assertRaises(e_publish.BasisChanged):
            self.web(new=False)

    def test_not_called_readable_while_still_being_settled(self) -> None:
        """另一头正在定稿、凭据还没记下：不说能读；记下了、或者没有人在办，就说能读。"""
        self.open_noted()
        ready = lambda: book_app.book_status(self.store, None, book_app.DEFAULT_CONFIG)["readable"]["ready"]  # noqa: E731
        self.assertTrue(ready())
        with mock.patch.object(book_app.ProcessSessionLock, "is_token_alive", staticmethod(lambda *a, **k: True)):
            self.assertFalse(ready())
            e_publish.settle_text(self.store)
            self.assertTrue(ready())

    def test_the_four_kinds_are_asked_once_for_the_same_place_and_basis(self) -> None:
        """选了交书前问的，有一段没校完：先读的正文照旧要问，零请求；附项办齐再出完整的，同处同据不问第二遍。"""
        real, rowe = e_state.missing_items, None

        def unfinished(store, snapshot, states):
            return {**real(store, snapshot, states), "没校完": [{"segment_id": rowe, "pages": [4], "reasons": ["补查没有办成"]}]}

        self.open_noted()
        with d.writing(self.store) as w:
            c = cm.current(self.store)
            cm.grant(w, {**c, "choices": {**c["choices"], "缺口照做": False}})
        rowe = self.sid("Captain Rowe")
        with mock.patch.object(e_state, "missing_items", unfinished):
            with self.assertRaisesRegex(e_publish.NeedsConfirmation, "没校完：原书第 4 页"):
                e_publish.make_web(self.store, new=True, copy_pages=False)
            self.assertEqual(d.adopted(self.store, "web_version"), {})
            before = self.ledger()
            self.assertEqual((self.web(copy_pages=False).web_version, self.asked), ("v0001", True))
            self.assertEqual(self.ledger(), before)
            self.assertTrue(self.annotate())
            self.assertEqual((self.web().web_version, self.asked), ("v0002", False))

    def test_a_lost_part_stops_both_kinds(self) -> None:
        """正文少一段、完整的少一条留下的注：各拦各的，不许拿先读顶上；上一次好的那一版还在。"""
        self.open_noted()
        e_publish.settle_text(self.store)

        rowe = self.sid("Captain Rowe")

        def lose_text(point: str) -> None:
            if point == "web_staged":
                page = next(e_store.web_dir(self.store).glob(".staging-*")) / "index.html"
                html = page.read_text(encoding="utf-8")
                lost = re.search(rf'(?s)<section class="seg" id="[^"]*" data-seg="{rowe}".*?</section>\n', html).group(0)
                page.write_text(html.replace(lost, ""), encoding="utf-8", newline="\n")

        with self.assertRaisesRegex(WebCheckError, "K7"):
            self.web(fault_hook=lose_text)
        self.assertEqual(d.adopted(self.store, "web_version"), {})
        good = self.web()
        self.assertTrue(self.annotate())
        real = edition.current

        def lose_a_note(store, *args, **kwargs):
            now = real(store, *args, **kwargs)
            return replace(now, annotations=replace(now.annotations, notes=now.notes[1:]))

        with mock.patch.object(edition, "current", lose_a_note), self.assertRaisesRegex(WebCheckError, "K19 书末少了 AI 注 A0001"):
            self.web()
        self.assertEqual(sorted(d.adopted(self.store, "web_version")), [good.web_version])
        self.assertIsNone(e_store.fault_of(self.store, d.adopted(self.store, "web_version")[good.web_version]))

    def test_words_changed_while_reading_the_text_first(self) -> None:
        """先读着就改了一段：旧版不动，正文另出一版；附项办完以后，挂在那一段的注失了依据、写明不用，别的照留；译名改了也接得下去。"""
        self.open_noted()
        e_publish.settle_text(self.store)
        first = self.web()
        page, rowe = first.index_path.read_bytes(), self.sid("Captain Rowe")
        now = edition.current(self.store)
        words = self.store.get_artifact_by_version_id(now.states[rowe].translation_version_id).content["translation"]
        r_edit.edit(self.store, [{"do": "改译文", "id": rowe, "seen": r_state.stamps(now)[rowe], "text": words + "完。"}])
        second = r_make.make(self.store)
        self.assertEqual((second.web_version, edition.current(self.store).scope, first.index_path.read_bytes()), ("v0002", "正文", page))
        self.assertTrue(self.annotate())
        notes = d.adopted(self.store, "ai_note")
        self.assertEqual({k: v["state"] for k, v in notes.items()}, {"A0001": "不用", "A0002": "在用", "A0005": "在用"})
        self.assertIn("译文改过", notes["A0001"]["why"])
        whole = self.web()
        html = whole.index_path.read_text(encoding="utf-8")
        self.assertEqual((whole.web_version, html.count('class="ai-note"')), ("v0003", 2))
        self.assertIn(words + "完。", re.sub("<[^>]+>", "", html))

    def test_a_name_changed_while_reading_does_not_strand_the_extras(self) -> None:
        """先读着改了译名：是改书的一个动作，附项照旧接着办完，新译名留着；绕开记录换表的，照旧一件不发。"""
        self.open_noted()
        e_publish.settle_text(self.store)
        self.web()
        r_edit.edit(self.store, [{"do": "改译名", "source": "Rowe", "scope": "守灯人", "text": "罗守灯",
                                   "seen": r_state.stamp_of(self.store, r_state.read(self.store), "name_table")}])
        self.assertTrue(self.annotate())
        self.assertEqual(edition.current(self.store).scope, "完整")
        self.assertIn("罗守灯", [n["translation"] for n in d.adopted(self.store, "name_table")["book"]["names"]])

        self.setUp()
        self.open_noted()
        table = d.adopted(self.store, "name_table")["book"]
        self.store.save_program_artifact(artifact_kind="name_table", artifact_id="book", content={**table, "style": table["style"] + "。"})
        self.assertIn("要照新的报价单再确认一次", cm.refusal(self.store, "guide", ["book"], {}))

    def test_the_checker_does_not_take_text_only_for_an_answer(self) -> None:
        """附项其实办齐了，制作的一方却只声明先读：核对的一方自己数派工单和成果，不认。"""
        self.open_noted(done=True)
        now = edition.current(self.store, "正文")
        with mock.patch.object(edition, "current", lambda store, *a, **k: now), self.assertRaisesRegex(WebCheckError, "K22 选了的附项都已经有了交代"):
            self.web()

    def test_what_was_settled_is_on_record(self) -> None:
        self.open_noted()
        self.assertIsNone(edition.pinned(self.store))
        e_publish.settle_text(self.store)
        had = edition.pinned(self.store)
        self.assertEqual((had["asked"], [x["pages"] for x in had["missing"]["没抄出来"]]), ({"AI 注": True, "导读": True}, [[7]]))
        self.assertEqual(set(had["states"]), {s["segment_id"] for s in self.snapshot["segments"]})
        e_publish.settle_text(self.store)
        self.assertEqual(len(self.store.list_artifact_versions("book", artifact_kind="readable")), 1)
        self.assertEqual(d.adopted(self.store, "web_version"), {})  # 核过就删，不替读者另做一份
        self.assertEqual([p.name for p in e_store.web_dir(self.store).iterdir()], [])


class TestDoingTheFailedOnesAgain(TextCase):
    def test_a_failed_plan_is_only_redone_after_a_nod(self) -> None:
        """统筹没办成，导读照旧先出。刷新不重办；点了头只重办它，导读不重写，跟补回来的注一起再审一回，另出一版。"""
        self.open_noted()
        bad = [True]
        self.answer("note_plan", lambda request, made: "我想不出来。" if bad else made())
        self.assertTrue(self.annotate())
        self.assertEqual(self.owed(), [("AI 注", "失败", True)])
        self.assertEqual(edition.current(self.store).scope, "完整")  # 有了交代，照实写没办成
        first = self.web()
        self.assertIn("决定哪些地方要注的那一步没有办成", about(first.index_path.read_text(encoding="utf-8"))["AI 注"])
        page, sent = first.index_path.read_bytes(), len(self.requests())
        for _ in range(3):
            self.reopen()
            self.assertTrue(self.annotate())
        self.assertEqual(len(self.requests()), sent)

        self.assertIsNone(app_annex.offer(self.store, "导读")["token"])
        asked = app_annex.offer(self.store, "AI 注")
        self.assertEqual([(x["step"], x["units"]) for x in asked["items"]], [("统筹", ["book"])])
        self.assertTrue(0 < asked["estimate"] <= asked["most"] <= asked["cap"])
        for words in ("决定哪些地方要注没办成 1 件", "导读跟着一起审、不重写", "现有的一版不变"):
            self.assertIn(words, asked["words"])
        with self.assertRaises(cm.StaleConfirmation):
            app_annex.accept(self.store, "AI 注", "0" * 12)
        with self.assertRaises(cm.StaleConfirmation):
            app_annex.accept(self.store, "导读", asked["token"])
        self.assertTrue(app_annex.accept(self.store, "AI 注", asked["token"]))
        self.assertFalse(app_annex.accept(self.store, "AI 注", asked["token"]))

        bad.clear()
        still = edition.current(self.store)  # 补办着的时候，手上完整的那一版还是完整的，不退回先读
        self.assertEqual((still.scope, [x["state"] for x in still.lacking]), ("完整", ["未到"]))
        self.assertTrue(self.annotate())
        new = [(r["order_id"], sorted(u["unit_id"] for u in r["units"])) for r in self.requests()[sent:]]
        self.assertEqual([x[0] for x in new], ["np_book_2", "np_book_2", "nw_A0001", "nw_A0003", "na_2"])
        self.assertEqual(new[-1][1][-1], "guide")
        self.assertEqual((self.states(), self.owed()), ({"AI 注": "已留", "导读": "已留"}, []))
        self.assertTrue(e_publish.behind(self.store, edition.current(self.store)))
        whole = self.web()
        self.assertEqual((whole.web_version, whole.index_path.read_text(encoding="utf-8").count('class="ai-note"')), ("v0002", 3))
        self.assertEqual(first.index_path.read_bytes(), page)


    def test_a_nod_before_anything_was_published_does_not_contradict_itself(self) -> None:
        """导读没办成、一版也还没出过时点头补办：正文照样核得过、记得下，不会说附项早有了交代而停在那里。"""
        self.open_noted(notes=False)
        self.answer("guide", lambda request, made: "写不出来。")
        self.assertTrue(self.annotate())
        self.assertEqual(edition.current(self.store).scope, "完整")
        self.assertTrue(app_annex.accept(self.store, "导读", app_annex.offer(self.store, "导读")["token"]))
        self.assertEqual(e_publish.settle_text(self.store).scope, "正文")
        self.assertTrue(self.annotate())  # 又没办成：这回真有交代了，出的是完整的
        self.assertEqual((edition.current(self.store).scope, self.web().web_version), ("完整", "v0001"))

    def test_failing_again_needs_another_nod(self) -> None:
        """补办又没办成：不自己再来一回，旧码不认，手上完整的那一版照样是它；要再试得看新单子、另点一次头。"""
        self.open_noted(notes=False)
        self.answer("guide", lambda request, made: "写不出来。")
        self.assertTrue(self.annotate())
        first, sent = self.web(), len(self.requests())
        tokens = []
        for n in (1, 2):
            self.assertEqual(self.owed(), [("导读", "失败", True)])
            tokens.append(app_annex.offer(self.store, "导读")["token"])
            self.assertTrue(app_annex.accept(self.store, "导读", tokens[-1]))
            self.assertTrue(self.annotate())
            self.assertEqual({r["order_id"] for r in self.requests()[sent:]}, {f"gd_book_{k}" for k in range(2, n + 2)})
            left = len(self.requests())
            self.reopen()
            self.assertTrue(self.annotate())
            self.assertEqual(len(self.requests()), left)
        self.assertEqual(len(set(tokens)), 2)
        self.assertFalse(app_annex.accept(self.store, "导读", tokens[0]))  # 用过的码再来，不另添准许
        again = self.web()
        self.assertEqual((again.web_version, again.made_now), (first.web_version, False))

    def test_only_the_part_that_was_not_judged_is_asked_again(self) -> None:
        """复审里导读没审成、注审成了：各归各的单子，补办导读只重审导读，写好的稿子不重写，留下的注一条不动。"""
        self.open_noted()
        bad = [True]

        def audit(request, made):
            reply = made()
            return {**reply, "decisions": [x for x in reply["decisions"] if x["id"] != "guide"]} if bad and "decisions" in reply else reply

        self.answer("note_audit", audit)
        self.assertTrue(self.annotate())
        self.assertEqual(self.owed(), [("导读", "失败", True)])
        kept, sent = self.in_use(), len(self.requests())
        self.assertIsNone(app_annex.offer(self.store, "AI 注")["token"])
        asked = app_annex.offer(self.store, "导读")
        self.assertEqual([(x["step"], x["units"]) for x in asked["items"]], [("复审", ["guide"])])
        self.assertTrue(app_annex.accept(self.store, "导读", asked["token"]))
        bad.clear()
        self.assertTrue(self.annotate())
        self.assertEqual({(r["process_name"], tuple(u["unit_id"] for u in r["units"])) for r in self.requests()[sent:]}, {("note_audit", ("guide",))})
        self.assertEqual((self.owed(), self.in_use(), edition.current(self.store).guide is not None), ([], kept, True))


class TestFromTheCommandLine(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("textfirst_")
        self.addCleanup(rmtree_safe, self.root)
        cache_page_rendering(self)
        self.book, self.ledger = self.root / "书", self.root / "收件记录"

    def tell(self, *argv, code: int = 0, **seams) -> str:
        got, said = f.command(*argv, seams=book_app.Seams(**seams) if seams else None)
        self.assertEqual(got, code, said)
        return said

    def test_cut_before_the_plan_the_text_is_read_without_going_on(self) -> None:
        """真原页、真命令：断在统筹那一刻，不用先敲继续就读得到；附项在另一个窗口办着、书停着，也都读得到、带得走。"""
        more = ("--收件记录", self.ledger)
        self.tell("委托", "海港小书", self.book, "--试读", 1, *more, code=7)
        code = lambda said: re.findall(r"--码 \"?([0-9a-f]+)", said)[-1]  # noqa: E731
        self.tell("确认开工", self.book, "--码", code(self.tell("开工单", self.book)), *more, code=7)
        quote = code(self.tell("报价", self.book, "--缺页", "照做"))

        def cut(point: str) -> None:
            if point == "n_plan":
                raise KeyboardInterrupt

        self.assertIn("网页", self.tell("进度", self.book, *more))
        self.assertIn("还没有办完", self.tell("网页", self.book, "--只要正文", code=3))
        said = self.tell("确认报价", self.book, "--码", quote, "--缺页", "照做", *more, code=3, fault_hook=cut)
        self.assertIn("正文已完成，不用等注和导读就能读", said)
        sent = len(f.received(self.ledger, "fake_front"))
        self.assertIn("正文可读。AI 注还没开始，导读还没写。此份不含这两项。", self.tell("进度", self.book, *more))

        busy = book_app._try_lock(self.book)  # 附项正在另一个窗口办：书锁在它手里
        try:
            windows = [subprocess.Popen([sys.executable, str(REPO_ROOT / "scripts" / "book.py"), "网页", str(self.book), "--只要正文"],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8"}) for _ in range(3)]  # 三个真的窗口同时要
            told = [w.communicate(timeout=60)[0] for w in windows]
            self.assertEqual([w.returncode for w in windows], [0, 0, 0], told)
            self.assertEqual((sum("已生成新的一版 v0001" in x for x in told), sum("没有另出" in x for x in told)), (1, 2), told)
            self.assertEqual([p.name for p in (self.book / "web").iterdir()], ["v0001"])
            said = self.tell("网页", self.book, "--只要正文")
            self.assertIn("v0001", said)
            self.assertIn("正文可读。", said)
        finally:
            busy.release()
        folder = self.book / "web" / "v0001"
        self.assertEqual([p.name for p in folder.iterdir() if p.name == "pages"], [])
        self.assertIn(f'<p class="scope">{BOTH}</p>', (folder / "index.html").read_text(encoding="utf-8"))
        self.tell("停止", self.book)
        said = self.tell("网页", self.book)  # 要整夹带走：还是那一版，补齐原页图
        self.assertIn("v0001 和现在的书稿相同", said)
        self.assertEqual(len(list((folder / "pages").glob("*.png"))), 8)
        self.assertEqual(len(f.received(self.ledger, "fake_front")), sent, "读和带走一件也不发")
        self.assertEqual(len(f.rows(self.book, "SELECT 1 FROM artifact_versions WHERE artifact_kind = 'web_request'")), 1)

        page = (folder / "index.html").read_bytes()
        self.assertIn("v0002", self.tell("继续", self.book, *more))
        self.assertIn("办到哪一步：办完了", self.tell("进度", self.book, *more))
        self.assertEqual((folder / "index.html").read_bytes(), page)
        self.assertEqual((self.book / "web" / "v0002" / "index.html").read_text(encoding="utf-8").count('class="ai-note"'), 3)
        self.assertIn("早已办完", self.tell("继续", self.book, *more))


if __name__ == "__main__":
    unittest.main()
