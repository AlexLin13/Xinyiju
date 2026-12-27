"""改书的一长串：十次改定一版不丢；攒批、草稿、撤销在工作台上走；查错、改名、拆并、同字异段、删注号、迟到的建议一步接一步，
每一步都对账、对版本、对牵连。预期手写。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from tests import f_book_runs as f
from tests.r_books import FiveCase, ReviseBook
from tests.test_integration.test_e_publish import files_of, shown_text, version
from tests.test_integration.test_text_first import TextCase
from tests.test_web.test_reader import own_home
from xinyiju import e_publish, edition, r_edit, r_make, r_review, r_ripple, r_state, workbench
from xinyiju.d_draft import adopted

WRECK, BELL, THIRTY = "On the night of the fourth of March", "The bell was heard at two", "He kept it for thirty years"


class TestTenTimes(FiveCase):
    def test_not_one_old_version_is_lost(self) -> None:
        store = self.book()
        sid, first = "U0002", self.words(store, "U0002")
        kept = {"v0001": files_of(version(store, "v0001"))}
        for n in range(1, 11):
            r_edit.edit(store, [self.look(store, sid, f"第 {n} 稿。")])
            made = r_make.make(store).web_version
            kept[made] = files_of(version(store, made))
        self.assertEqual(list(kept), [f"v{n:04d}" for n in range(1, 12)])
        store = self.reopen(store)
        for name, files in kept.items():
            self.assertEqual(files_of(version(store, name)), files, name)
        self.assertEqual([shown_text(self.html(store, name), sid) for name in list(kept)[1:]], [f"第 {n} 稿。" for n in range(1, 11)])
        self.assertEqual([r.content["translation"] for r in store.list_artifact_versions(sid, artifact_kind="translation")],
                         [first, *(f"第 {n} 稿。" for n in range(1, 11))])
        # 撤销三回，再照第四稿的字另定一次：都是新动作，旧的一样还在
        for n in (10, 9, 8):
            r_make.undo(store, n)
        self.assertEqual(self.words(store, sid), "第 7 稿。")
        r_edit.edit(store, [self.look(store, sid, do="用旧稿", no=5)])
        self.assertEqual((self.words(store, sid), len(adopted(store, "revision"))), ("第 4 稿。", 14))
        self.assertEqual(r_make.make(store).web_version, "v0012")
        self.assertEqual((files_of(version(store, "v0011")), len(store.list_artifact_versions(sid, artifact_kind="translation"))), (kept["v0011"], 12))

    def test_whole_book_back_then_undone(self) -> None:
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0002", "改过。"), self.look(store, "U0005", "But one government.", "改原文")])
        r_edit.edit(store, [self.look(store, "U0004", do="拆", source_from="I am but too ready")])
        now = r_state.stamps(edition.current(store))
        r_make.go_back(store, "v0001", r_make.back_offer(store, "v0001")["token"])
        self.assertNotIn("U0023", edition.current(store).states)
        r_make.undo(store, 3)
        after = edition.current(store)
        # 动作号变了，用的原文版、译文版和退回以前一模一样
        self.assertEqual({k: v.split(".")[1:] for k, v in r_state.stamps(after).items()}, {k: v.split(".")[1:] for k, v in now.items()})
        self.assertEqual((after.edits.standing, [x["key"] for x in r_state.behind(store)]), (2, ["U0002", "U0005", "U0004"]))


class TestAtTheDesk(ReviseBook):
    def test_batching_drafts_and_undo(self) -> None:
        self.opened()
        own_home(self.addCleanup)
        wreck, bell, folder = self.sid(WRECK), self.sid(BELL), self.tmp / "revise"
        words = {s: self.words(s) for s in (wreck, bell)}
        self.disp.close()
        self.fake.close()
        self.store.close()
        desk, started = workbench.Desk(workbench.Shelf(self.tmp)), []
        desk._start = lambda name, action, argv, **more: started.append(action) or {"book": name}  # 起没起命令只记下来，网页在本进程里做

        def look(what: str = "revise_pending", **more):
            return desk.ask({"what": what, "book": "revise", **more})

        def do(action: str, **more):
            return desk.do({"action": action, "book": "revise", **more})

        def change(sid: str, text: str, **more):
            return do("revise", items=[{"do": "改译文", "id": sid, "seen": look("revise_segment", id=sid)["seen"], "text": text}], **more)

        seen = look()
        self.assertEqual({k: seen[k] for k in ("batch", "saved", "reading", "undo", "redo", "drafts", "words")},
                         {"batch": False, "saved": 0, "reading": "v0001", "undo": None, "redo": None, "drafts": [], "words": "阅读版是最新的"})
        self.assertTrue(seen["gate"]["can"])
        # 默认：改一次就起一次重制
        self.assertEqual((change(wreck, "一改。")["making"], started), (True, ["重制"]))
        self.assertEqual(f.command("重制", folder)[0], 0)
        # 攒批：改几处都不起，数清楚
        self.assertEqual(do("revise_batch", on=True)["batch"], True)
        for sid, text in ((wreck, "二改。"), (bell, "钟改。"), (wreck, "三改。")):
            self.assertFalse(change(sid, text)["making"])
        seen = look()
        self.assertEqual((seen["saved"], seen["words"], started), (2, "已存 2 处，阅读版还未更新", ["重制"]))
        self.assertIn("已存 2 处", f.command("改译文", folder, bell, "--版", look("revise_segment", id=bell)["seen"], "--字", "命令里改。")[1])
        self.assertEqual([p.name for p in (folder / "web").iterdir()], ["v0001", "v0002"])
        # 撤销照看着的那一个；看走眼的不撤
        number = seen["undo"]["number"]
        self.assertEqual(do("revise_undo", number=number)["done"], None)  # 命令里又改过一次了
        undo = look()["undo"]
        self.assertEqual((undo["number"], undo["places"][0]["id"]), (number + 1, bell))
        self.assertEqual(do("revise_undo", number=undo["number"])["done"]["said"], [f"撤销了第 {number + 1} 个动作：改译文 {bell}"])
        self.assertEqual((look("revise_segment", id=bell)["words"], look()["redo"]["number"]), ("钟改。", number + 1))
        # 更新一次，两处一起出
        self.assertEqual((do("revise_batch", make=True)["making"], started), (True, ["重制", "重制"]))
        self.assertIn("v0003", f.command("攒批", folder, "--更新")[1])
        self.assertEqual((look()["saved"], look()["reading"], do("revise_batch", make=True)["making"]), (0, "v0003", False))
        html = (folder / "web" / "v0003" / "index.html").read_text(encoding="utf-8")
        self.assertEqual([shown_text(html, s) for s in (wreck, bell)], ["三改。", "钟改。"])
        # 草稿：存着、旧了认得出、采用以后自己收掉
        stamp = look("revise_segment", id=wreck)["seen"]
        kept = do("revise_draft", do="改译文", id=wreck, text="草稿的话。", seen=stamp)["drafts"]
        self.assertEqual([(x["text"], x["fresh"]) for x in kept], [("草稿的话。", True)])
        self.assertEqual(look("revise_segment", id=wreck)["words"], "三改。")
        change(wreck, "别处先改了。")
        (draft,) = look()["drafts"]
        self.assertFalse(draft["fresh"])
        self.assertEqual(do("revise", items=[{k: draft[k] for k in ("do", "id", "seen", "text")}])["outdated"], [wreck])
        change(wreck, draft["text"], draft=draft["draft"], make=True)
        self.assertEqual((look()["drafts"], look("revise_segment", id=wreck)["words"], started[-1], len(started)), ([], "草稿的话。", "重制", 3))
        # 一路改过的字、模型的稿都在这一段的历次译文里
        self.assertEqual([v["words"] for v in look("revise_segment", id=wreck)["versions"]],
                         [words[wreck], "一改。", "二改。", "三改。", "别处先改了。", "草稿的话。"])


class TestReadThenEditThenFinish(TextCase):
    """先读、改稿、再补齐：改过的字不被冲掉，手上的旧件不被换掉，正文一件不重买。"""

    def words(self, sid: str) -> str:
        return self.store.get_artifact_by_version_id(edition.current(self.store).states[sid].translation_version_id).content["translation"]

    def change(self, sid: str, text: str) -> None:
        r_edit.edit(self.store, [{"do": "改译文", "id": sid, "seen": r_state.stamps(edition.current(self.store))[sid], "text": text}])

    def page(self, name: str) -> str:
        return (Path(self.store.book_dir) / "web" / name / "index.html").read_text(encoding="utf-8")

    def test_the_readers_words_survive_and_nothing_is_bought_twice(self) -> None:
        self.open_noted()
        e_publish.settle_text(self.store)
        self.web(copy_pages=False)
        first = files_of(self.web(copy_pages=False).index_path.parent)

        # 附项办到写注和导读，停下；等在外的都有了交代，才准改
        def cut(point: str) -> None:
            if point == "n_audit":
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.annotate(fault_hook=cut)
        self.disp.stop_book()
        topics = {row["payload"]["segment_id"]: row["unit_id"] for r in self.requests("note_write") for row in r["units"]}
        noted = next(iter(topics))
        plain = next(s["segment_id"] for s in self.snapshot["segments"] if s["role"] == "正文" and s["segment_id"] not in topics)
        self.assertTrue(r_edit.gate(self.store)["can"], r_edit.gate(self.store))
        money, before = self.ledger(), {s: self.words(s) for s in (noted, plain)}
        self.change(noted, "读者改了有注的这一段。")
        self.change(plain, "读者改了没有注的这一段。")
        self.assertEqual((edition.current(self.store).scope, [x["id"] for x in r_state.behind(self.store)]), ("正文", [noted, plain]))
        second = self.web(copy_pages=False)
        self.assertEqual((second.web_version, self.ledger()), ("v0002", money))
        second = files_of(second.index_path.parent)

        # 补齐：只办剩下的附项
        self.disp.resume_book()
        self.reopen()
        sent = len(self.requests())
        self.assertTrue(self.annotate())
        self.assertLessEqual({r["process_name"] for r in self.requests()[sent:]}, {"note_write", "guide", "note_audit"})
        now = edition.current(self.store)
        self.assertEqual((now.scope, self.words(noted), self.words(plain)), ("完整", "读者改了有注的这一段。", "读者改了没有注的这一段。"))
        # 不改稿时这本样书留下 A0001、A0002、A0005；A0001 是照旧稿写的，不硬挂到改过的字上，记明为什么不用
        self.assertEqual((topics[noted], [n.note_id for n in now.notes]), ("A0001", ["A0002", "A0005"]))
        self.assertIn("译文改过", adopted(self.store, "ai_note")["A0001"]["why"])
        self.assertIsNotNone(now.guide)
        self.assertEqual(r_state.behind(self.store), [])  # 改书的几处早已出过；差的是附项，由 e_publish 说
        self.assertTrue(e_publish.behind(self.store, now))
        whole = self.web()
        self.assertEqual(whole.web_version, "v0003")
        self.assertEqual([shown_text(self.page("v0003"), s) for s in (noted, plain)], ["读者改了有注的这一段。", "读者改了没有注的这一段。"])
        self.assertEqual([files_of(Path(self.store.book_dir) / "web" / v) for v in ("v0001", "v0002")], [first, second])
        kept = {s: [r.content["translation"] for r in self.store.list_artifact_versions(s, artifact_kind="translation")] for s in before}
        self.assertEqual({s: v[-2:] for s, v in kept.items()}, {noted: [before[noted], self.words(noted)], plain: [before[plain], self.words(plain)]})

        # 补齐以后撤回来：字回到模型稿，补好的附项还在；再做回去，认回原来那一版，不另做
        r_make.undo(self.store, 2)
        self.assertEqual((self.words(plain), len(edition.current(self.store).notes)), (before[plain], len(now.notes)))
        r_make.undo(self.store, 2, redo=True)
        self.assertEqual(r_state.behind(self.store), [])
        again = self.web()
        self.assertEqual((again.web_version, again.made_now), ("v0003", False))

    def test_not_while_something_is_still_out(self) -> None:
        self.open_noted()
        e_publish.settle_text(self.store)
        self.web(copy_pages=False)
        self.unanswered("note_plan", "no_response")
        self.assertFalse(self.annotate())
        sid = self.sid("Captain Rowe")
        before = self.words(sid)
        self.assertIn(r_edit.gate(self.store)["state"], ("先停派", "等在途"))
        self.disp.stop_book()
        self.assertEqual(r_edit.gate(self.store)["state"], "等在途")
        with self.assertRaisesRegex(ValueError, "还没有结果"):
            self.change(sid, "抢着改。")
        self.assertEqual(self.words(sid), before)


class TestBackToTheFirst(FiveCase):
    def test_undone_edits_find_the_version_they_came_from(self) -> None:
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0002", "改了又不要。")])
        self.assertEqual(r_make.make(store).web_version, "v0002")
        r_make.undo(store, 1)
        self.assertEqual([x["id"] for x in r_state.behind(store)], ["U0002"])
        made = r_make.make(store)  # 和头一版依据一样：指回去，不另做
        self.assertEqual((made.web_version, made.made_now, r_state.behind(store)), ("v0001", False, []))
        r_make.undo(store, 1, redo=True)
        self.assertEqual([x["id"] for x in r_state.behind(store)], ["U0002"])
        self.assertEqual((r_make.make(store).web_version, r_state.behind(store)), ("v0002", []))
        self.assertEqual(len(adopted(store, "web_version")), 2)


class TestStepByStep(ReviseBook):
    """一步一对：这一步发了几次、花了多少、动了哪几段、阅读版差几处。"""

    def setUp(self) -> None:
        super().setUp()
        self.opened()
        self.money, self.sent = self.store.recompute_summary()["committed_micros"], 0
        self.using = self.pointers()

    def pointers(self) -> dict[tuple[str, str], int]:
        return {(k, i): v for k, items in r_state.pointers(self.store).items() for i, v in items.items()}

    def step(self, name: str, *, sent: int = 0, cost: int = 0, moved: set[str], saved: int) -> None:
        with self.subTest(name):
            self.sent += sent
            self.money += cost * 1000
            now = self.pointers()
            self.assertEqual({i for (_, i), v in now.items() if self.using.get((_, i)) != v}, moved)
            self.assertEqual((len(self.sent_since()), self.store.recompute_summary()["committed_micros"]), (self.sent, self.money))
            self.assertEqual(len(r_state.behind(self.store)), saved)
        self.using = now

    def test_the_long_way(self) -> None:
        store, wreck, bell, thirty = self.store, self.sid(WRECK), self.sid(BELL), self.sid(THIRTY)
        self.change(bell, "钟我来改。")
        self.step("直接改，只动本处，不发", moved={bell}, saved=1)

        ask = self.question(WRECK, "“沙洲”是哪里的沙洲？")
        offer = r_review.offer(store, ask)
        self.assertEqual((offer["single"]["most"] * 3, offer["most"] - offer["spent"]), (300_000, 300_000))  # 一次最多占 100，整件最多发三次
        self.assertTrue(any("整页图" in x for x in offer["sends"]) and offer["impact"] and offer["may_miss"])
        self.step("看单子，什么都没有动", moved=set(), saved=1)
        self.ask(ask)
        r_review.decide(store, [{"id": "C0001.1", "choice": "不采纳"}])
        self.step("复看拒绝：钱照花，字不动", sent=1, cost=10, moved=set(), saved=1)

        self.ask(ask)
        done = self.change(wreck, "我又改了。")
        with self.assertRaises(r_edit.Outdated):
            r_review.decide(store, [{"id": "C0002.1", "choice": "采纳"}])
        self.step("旧建议迟到：不落，钱照结", sent=1, cost=10, moved={wreck}, saved=2)
        r_make.undo(store, done.number)
        self.assertEqual([a["state"] for a in self.advice(case="C0002")], ["过期"])  # 字回到了原样，旧建议也不复活
        self.step("撤销：以旧内容作一次新改定", moved={wreck}, saved=1)

        self.ask(self.question(WRECK, "“沙洲”是哪里的沙洲？"))
        r_review.decide(store, [{"id": "C0003.1", "choice": "采纳"}])
        self.assertIn("港口的沙洲", self.words(wreck))
        self.step("复看采纳：落成读者的改定", sent=1, cost=10, moved={wreck}, saved=2)
        case = r_review.accept(store, ask := self.question(WRECK, "沙洲"), r_review.offer(store, ask)["token"])
        self.change(wreck, "发出以前又改了。")
        self.assertTrue(r_review.send(store, self.disp, case))
        self.assertEqual(r_review.cases(store)[-1]["state"], "没有发")
        self.step("点头以后、发出以前改了：不发，不花", moved={wreck}, saved=2)

        table = {"seen": r_state.stamp_of(store, self.now.edits, "name_table")}
        seen = r_edit.preview(store, [{"do": "改译名", **table, "source": "Aldenbrook", "text": "老溪镇"}])["impact"]
        r_edit.edit(store, [{"do": "改译名", **table, "source": "Aldenbrook", "text": "老溪镇"}])
        old = {i.segment_id for i in r_ripple.find(store).items if ("奥尔登布鲁克", "老溪镇") in i.names}
        self.assertTrue(old)
        self.assertEqual({x["id"] for x in seen}, old | ({"书名"} & {x["id"] for x in seen}))  # 事前说的和事后找的是同几处
        self.step("改锁住的译名：只动译名表，别处列成牵连", moved={"book"}, saved=3)

        r_edit.edit(store, [{"do": "插", "after": bell, "seen": self.seen(bell), "page": 6,
                             "text": self.now.snapshot["segments"][self.at(bell)]["text"], "words": "一模一样的另一段。"}])
        twin = self.now.snapshot["segments"][self.at(bell) + 1]["segment_id"]
        self.step("同字异段：插一段一字不差的", moved={twin}, saved=4)
        done = self.change(bell, "只改这一处。")
        self.assertTrue(any(twin in x and "没有跟着动" in x for x in done.hints), done.hints)
        self.assertEqual(self.words(twin), "一模一样的另一段。")
        self.step("同字异段：改一处，另一处不动", moved={bell}, saved=4)

        words, notes = self.words(thirty), len([s for s in self.now.snapshot["segments"] if s["role"] == "原注"])
        mark = next(m for m in r_edit.marks_in(words) if m.startswith("[[注:"))
        cut = {"do": "改译文", "id": thirty, "seen": self.seen(thirty), "text": words.replace(mark, "")}
        with self.assertRaises(r_edit.NeedsYes) as asked:
            r_edit.edit(store, [cut])
        self.step("删注号先问，不点头不动", moved=set(), saved=4)
        done = r_edit.edit(store, [cut], confirm=asked.exception.token)
        self.assertEqual(len([s for s in self.now.snapshot["segments"] if s["role"] == "原注"]), notes)
        self.step("删注号：原注正文还在", moved={thirty}, saved=5)
        r_make.undo(store, done.number)
        self.assertEqual((self.words(thirty), self.now.snapshot["reader_marks"].get(thirty)), (words, None))
        self.step("删号撤销：注号回来，不算落后", moved={thirty}, saved=4)

        before = [s["segment_id"] for s in self.now.snapshot["segments"]]
        r_edit.edit(store, [{"do": "并", "id": bell, "seen": self.seen(bell), "next": twin, "seen_next": self.seen(twin),
                             "text": "并成的一段。"}])
        joined = next(s["segment_id"] for s in self.now.snapshot["segments"] if s["segment_id"] not in before)
        self.step("两段并成一段", moved={joined}, saved=4)
        r_make.undo(store, self.now.edits.number)
        self.assertEqual([s["segment_id"] for s in self.now.snapshot["segments"]], before)
        self.assertEqual((self.words(bell), self.words(twin)), ("只改这一处。", "一模一样的另一段。"))
        self.step("并段撤销：两段各回原样", moved=set(), saved=4)

        first = files_of(self.web("v0001"))
        self.assertEqual(self.make().web_version, "v0002")
        self.step("批量更新：四处一起出一版", moved=set(), saved=0)
        self.assertEqual((files_of(self.web("v0001")), self.make()), (first, None))
        html = (self.web("v0002") / "index.html").read_text(encoding="utf-8")
        self.assertEqual([shown_text(html, s) for s in (wreck, bell, twin)], ["发出以前又改了。", "只改这一处。", "一模一样的另一段。"])

    def web(self, name: str) -> Path:
        return Path(self.store.book_dir) / "web" / name

    def at(self, sid: str) -> int:
        return next(i for i, s in enumerate(self.now.snapshot["segments"]) if s["segment_id"] == sid)


if __name__ == "__main__":
    unittest.main()
