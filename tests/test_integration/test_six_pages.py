"""六页旧俄文小册子先试读两页、再读全书，四种报文写法各走一遍。

逐页核三样：实发了哪几张图、看图的观察从哪里来、第二步拿到的是不是当时最新的底本；最后逐段回查原页印着什么。
预期全部手写。审者看见什么、说什么照 six_pages 里的册子，程序不替他判断对错，这里只考材料给得对不对、说了以后收没收好场。
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from unittest import mock

from tests import api_wires as w
from tests import six_pages as six
from tests.d_seeded_book import SeededCase
from xinyiju import d_draft as d
from xinyiju import d_phase, e_state
from xinyiju.config import FoundationConfig
from xinyiju.connector import ConnectorRegistry
from xinyiju.d_deliver import open_questions, read_snapshot
from xinyiju.d_flow import ReadDriver
from xinyiju.dispatch import BookDispatcher
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore

# 对校、补查的每一件：单号 →（实发哪几步，本页和后一页，隔页看的，观察从哪张单来）
CHECKS = {
    "pf_p1": ([1, 2], ["p1", "p2"], [], "自己"), "pf_p2": ([1, 2], ["p2", "p3"], [], "自己"),
    "rc_p1": ([1, 2], ["p1", "p2"], [], "自己"), "rc_p2": ([1, 2], ["p2", "p3"], [], "自己"),
    "pf2_p1": ([2], ["p1", "p2"], [], "pf_p1"),  # 通书说这一页和第 5 页有关系，要带着那一头再查
    "pf2_p2": ([2], ["p2", "p3"], [], "pf_p2"),  # 第 3 页这才抄出来
    "pf2_p3": ([1, 2], ["p3", "p4"], ["p5"], "自己"), "pf2_p4": ([1, 2], ["p4", "p5"], [], "自己"),
    "pf2_p5": ([1, 2], ["p5", "p6"], [], "自己"),
    "rc2_p3": ([1, 2], ["p3", "p4"], ["p5"], "自己"), "rc2_p5": ([1, 2], ["p5", "p6"], [], "自己"),
}
# 先看原页是和看接缝同一轮办的，那时还不知道哪页空白、哪页抄不出来：
EARLY = {"pf2_p3": ["p3", "p4"]}  # 先只看了两页；后来知道第 4 页空白，要连着第 5 页看，从头一步重办，先看的那一遍不拿来充数
WASTED = {"pf2_p6": ["p6"]}       # 看过了，可是没抄出来，没有底本可对：单子作废，照旧写着没对校
# 最后的底本：（身份，文字，印在哪几页，管着或归着第几段）。注号写成指到第几段，缺口写成【缺】
FINAL = [
    ("标题", "ОТЧЕТЪ О ПОРТОВЫХЪ СБОРАХЪ", ["p1"], []),
    ("正文", "Въ портѣ служили два смотрителя.〔4〕 Старшій велъ книгу приходовъ, младшій — книгу расходовъ.", ["p1", "p2"], []),
    ("正文", "Ивановъ 1-й", ["p1"], [2]),
    ("原注", "Списокъ составленъ въ 1841 году по приказу начальника порта.", ["p1", "p2"], []),
    ("图", "Печать порта, рисунокъ съ подлинника.", ["p2"], []),
    ("正文", "Оба подписались подъ описью.", ["p2"], []),
    ("正文", "Ивановъ 2-й", ["p2"], [6]),
    ("标题", "ТАБЛИЦА I.", ["p3"], []),
    ("表", "Годъ\tСборъ\tНедоимка\n1839\t412\t7\n1840\t388\t15", ["p3"], []),
    ("正文", "Сборъ упалъ: рейдъ стоялъ подо льдомъ до апрѣля, а суда ждали въ открытомъ морѣ.", ["p3", "p5"], []),
    ("正文", "Ивановъ 1-й просилъ отставки въ 18【缺】 году.〔12〕", ["p5"], []),
    ("原注", "См. выше, стр. 1.", ["p5"], []),
]


class SixPages(SeededCase):
    def open_six(self, which: str) -> six.Auditor:
        store = BookStore.create_book(self.tmp / which, book_id=which, title="t", selected_connector_name="api",
                                      selected_model=w.ref(w.fact(which)), budget_limit_micros=90_000_000)
        self.addCleanup(store.close)
        store.add_original("orig_pdf", "book.pdf", six.PDF)
        entries = []
        for n, page in enumerate(six.PAGES, start=1):
            store.add_original(f"page_img_{page}", f"{page}.png", six.PICTURES[page])
            entries.append({"page_id": page, "source_page_no": n, "page_image_original_id": f"page_img_{page}", "width_px": 1, "height_px": 1,
                            "sha256": hashlib.sha256(six.PICTURES[page]).hexdigest(), "rotation_deg": 0})
        store.save_program_artifact(artifact_kind="page_manifest", artifact_id="book", content={
            "original_id": "orig_pdf", "original_sha256": hashlib.sha256(six.PDF).hexdigest(), "page_count": 6, "images_complete": True, "pages": entries})
        self.store, self.auditor = store, six.Auditor(which)
        auditor = self.auditor
        link = w.connector(auditor.wire, {w.ref(w.fact(which)): w.fact(which)})
        link.bind_book(store)
        self.disp = BookDispatcher(store, ConnectorRegistry({"api": link}), config=FoundationConfig(consecutive_failure_limit=10))
        self.addCleanup(self.disp.close)
        return auditor

    def read(self, kind: str, pages: list[str]) -> dict:
        with d.writing(self.store) as writing:
            d_phase.open_phase(writing, kind, pages)
        driver, runner = ReadDriver(self.store, self.disp), BookRunner(self.disp)
        for _ in range(80):
            runner.run_until_idle()
            if self.auditor.broken:
                raise self.auditor.broken
            driver.process_results()
            actions = driver.plan()
            if actions:
                driver.dispatch(actions)
            elif (version := d_phase.current(self.store).result_version_id) is not None:
                return read_snapshot(self.store, version)
            else:
                self.assertEqual(self.store.get_book_meta()["run_state"], "running", self.store.get_book_meta()["stop_reason"])
        self.fail("调度没有收敛")


class TestSixPages(SixPages):
    def test_anthropic(self) -> None:
        self.whole("anthropic")

    def test_openai(self) -> None:
        self.whole("openai")

    def test_gemini(self) -> None:
        self.whole("gemini")

    def test_deepseek(self) -> None:
        self.whole("deepseek")

    def whole(self, which: str) -> None:
        auditor = self.open_six(which)
        self.read(d_phase.TRIAL, ["p1", "p2"])
        full = self.read(d_phase.FORMAL, six.PAGES)
        self.check_what_was_sent(auditor)
        self.check_the_draft(full)
        # 末页抄不出来、第 5 页的后缝没人对着看过、一处数字认不出：都写着，没有当成没事
        self.assertEqual((full["pending_pages"], full["unchecked_boundaries"]), (["p6"], ["p5_p6"]))
        self.assertEqual([(g["page_id"]) for g in full["gaps"]], ["p5"])
        self.assertEqual([[x["issue"][:10] for x in r["doubts"]] for r in full["unsure"]], [["照录时这里识别不清晰"[:10]]])
        self.assertEqual((full["failed_conclusions"], full["unreviewed_doubts"], full["unpaired_notes"], full["unclear_belongs"]), ([], [], [], []))
        self.assertEqual(open_questions(full), [])  # 缺口另有自己的单子，不在这里重列
        self.assertEqual({p: s["proofread_state"] for p, s in full["page_progress"].items()}["p6"], "挂账、没对校")
        self.assertEqual([(n["source_text"], n["level"], n["kind"]) for n in e_state.outline(self.store, full)],
                         [("ОТЧЕТЪ О ПОРТОВЫХЪ СБОРАХЪ", 0, "起章"), ("ТАБЛИЦА I.", 1, "题名")])

    def check_what_was_sent(self, auditor: six.Auditor) -> None:
        orders = {r[0]: r[1] for r in self.store.conn.execute(
            "SELECT order_id, reused_json FROM work_orders WHERE process_name = 'proofread' AND status != 'voided'")}
        self.assertEqual(set(orders), set(CHECKS))
        self.assertEqual({r[0] for r in self.store.conn.execute("SELECT order_id FROM work_orders WHERE status = 'voided'")}, set(WASTED))
        attempts = [r[0] for r in self.store.conn.execute(
            "SELECT a.order_id FROM send_attempts a JOIN work_orders o USING (order_id) WHERE o.process_name = 'proofread' ORDER BY a.sent_at, a.rowid")]
        heard = auditor.of("proofread")
        self.assertEqual(len(heard), len(attempts))
        seen: dict[str, list] = {}
        for order_id, got in zip(attempts, heard):
            seen.setdefault(order_id, []).append(got)
        for order_id, shown in {**EARLY, **WASTED}.items():
            look = seen[order_id].pop(0)
            self.assertEqual((look.step_no, list(look.pictures.items()), look.step_context.get("later_pages")),
                             (1, [(f"page_img_{p}", six.PICTURES[p]) for p in shown], None), order_id)
            self.no_draft_in(look, order_id)
        self.assertEqual([seen[order_id] for order_id in WASTED], [[]])  # 只看过一眼，再没有发过
        for order_id, (steps, pair, later, origin) in CHECKS.items():
            page = order_id.split("_")[1]
            got = seen[order_id]
            self.assertEqual([g.step_no for g in got], steps, order_id)
            self.assertEqual("自己" if orders[order_id] is None else json.loads(orders[order_id])["source_order_id"], origin, order_id)
            for g in got:
                # 图：本页、后一页、隔着空白接过去的那一页，次序和字节都照报文里拆出来的核
                self.assertEqual(list(g.pictures.items()), [(f"page_img_{p}", six.PICTURES[p]) for p in [*pair, *later]], order_id)
                self.assertEqual((g.step_context["is_last_page"], [x["page_id"] for x in g.step_context.get("later_pages", [])]), (False, later))
            if 1 in steps:
                self.no_draft_in(got[0], order_id)
            second = got[-1].step_context
            self.assertEqual([s["payload"]["notes"] for s in second["previous_steps"]], [six.NOTES[page]])
            self.check_second_step(order_id, {s["segment_id"]: s for s in second["draft_segments"]}, second)

    def no_draft_in(self, got, order_id: str) -> None:
        """头一步写出去的字节里：没有段号，没有底本、略过项、远处关系，抄出来的字一处也没有。"""
        text = json.dumps(json.loads(got.body), ensure_ascii=False)
        self.assertEqual(set(got.step_context) - {"later_pages"}, {"page_images", "is_last_page"}, order_id)
        self.assertNotRegex(text, r"\bU\d{4}\b")
        for word in ("draft_segments", "skipped_blocks", "far_links", "previous_steps",
                     *(re.split(r"[\t\n\[]", b["text"])[0] for blocks in six.COPIED.values() for b in blocks)):
            self.assertNotIn(word, text, order_id)

    def check_second_step(self, order_id: str, shown: dict, context: dict) -> None:
        """第二步拿到的底本是哪一版：试读时长注已经接好，边注归属改过以后的补查才看得到新的，扩书以后带着第 3 页。"""
        texts = {s["text"] for s in shown.values()}
        joined = "Списокъ составленъ въ 1841 году по приказу начальника порта."
        if order_id.endswith(("_p1", "_p2")):
            self.assertIn(joined, texts)
            owner = [shown[x]["text"] for s in shown.values() if s["text"] == six.SECOND for x in s["belongs_to"]]
            before = "Въ портѣ служили"
            self.assertTrue(owner[0].startswith(before) if order_id in ("pf_p1", "pf_p2") else owner == ["Оба подписались подъ описью."], order_id)
        if order_id == "pf_p2":
            self.assertIn("还没有抄", context["skipped_blocks"][-1]["note"])
        if order_id == "pf2_p2":
            self.assertIn("ТАБЛИЦА I.", texts)
        if order_id == "pf2_p1":
            link, = context["far_links"]
            self.assertTrue(link["other_text"].startswith("Ивановъ 1-й просилъ"))
        if order_id == "pf2_p3":
            self.assertEqual((six.CUT in texts, six.REST in texts), (True, True))
        if order_id == "rc2_p3":
            self.assertIn(FINAL[9][1], texts)
            self.assertIn(FINAL[8][1], texts)
        if order_id == "pf2_p5":
            self.assertIn("没有抄出来", context["skipped_blocks"][-1]["note"])

    def check_the_draft(self, full: dict) -> None:
        at = {s["segment_id"]: n for n, s in enumerate(full["segments"], start=1)}

        def plain(text: str) -> str:
            text = re.sub(r"\[\[注:(U\d+)\]\]", lambda m: f"〔{at[m.group(1)]}〕", text)
            return re.sub(r"\[\[缺:[^\]]+\]\]", "【缺】", text)

        self.assertEqual([(s["role"], plain(s["text"]), s["pages"], [at[x] for x in s["belongs_to"]]) for s in full["segments"]], FINAL)
        self.assertEqual([(b["source_ref"]["page_id"], b["text"]) for b in full["skipped_blocks"]], [("p3", "ПОРТЪ. КАНЦЕЛЯРІЯ")])


class TestBadPicturesAndSilence(SixPages):
    def test_a_damaged_picture_stops_before_anything_is_sent(self) -> None:
        auditor = self.open_six("anthropic")
        self.read(d_phase.TRIAL, ["p1", "p2"])
        path = next(p for p in (self.store.book_dir / "originals").iterdir() if p.name.startswith("page_img_p5"))
        path.chmod(0o600)
        path.write_bytes(path.read_bytes()[:-3])
        before = len(auditor.heard)
        with self.assertRaisesRegex(Exception, "第 5|p5"):
            self.read(d_phase.FORMAL, six.PAGES)
        self.assertEqual(len(auditor.heard), before)

    def test_a_blank_last_page_is_checked_too(self) -> None:
        auditor = self.open_six("openai")
        with mock.patch.dict(six.COPIED, {"p6": []}), mock.patch.dict(six.NOTES, {"p6": "本页没有字"}):
            full = self.read(d_phase.FORMAL, six.PAGES)
        self.assertEqual([(g.step_no, list(g.pictures), g.step_context["is_last_page"]) for g in auditor.of("proofread", "p6")],
                         [(1, ["page_img_p6"], True), (2, ["page_img_p6"], True)])
        self.assertEqual((full["page_progress"]["p6"]["page_content_kind"], full["page_progress"]["p6"]["proofread_state"]), ("空白", "没发现疑问"))
        self.assertEqual((full["pending_pages"], full["unchecked_boundaries"]), ([], []))

    def test_no_look_is_not_no_doubt(self) -> None:
        """看图那一步总也交不齐：第二步不发，这一页记没能办完，后缝记没人看过，绝不写成没发现疑问。"""
        auditor = self.open_six("anthropic")
        real = auditor._proofread
        auditor._proofread = lambda got, units, ctx: "嗯。" if units[0].unit_id == "p2" and got.step_no == 1 else real(got, units, ctx)
        self.read(d_phase.TRIAL, ["p1", "p2"])
        self.assertEqual([g.step_no for g in auditor.of("proofread", "p2")], [1, 1])
        self.assertEqual(d.adopted(self.store, "page_progress")["p2"]["proofread_state"], "没能办完")
        full = self.read(d_phase.FORMAL, six.PAGES)
        steps = [g.step_no for g in auditor.of("proofread", "p2")]
        self.assertEqual(steps, [1, 1, 1, 1])  # 扩书后照常重看，仍旧不行；没有拿那次没办成的顶替
        self.assertEqual(full["page_progress"]["p2"]["proofread_state"], "没能办完")
        self.assertEqual(full["unchecked_boundaries"], ["p2_p3", "p5_p6"])


if __name__ == "__main__":
    unittest.main()
