"""段首兼着题名的一段走完定名、报价、翻译：题名进目录、只多要一个名字，那一段一个字也不少译；改了题名，那一段回头看。

用八页海港小书，把第 5 页第二段改成开头印着小标题“THE LOG.—”，通书说它归在第一章下面。
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.h_books import StagedBook, orders
from xinyiju import commission as cm
from xinyiju import e_state, front_desk, n_flow, quote
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_flow import translate_book
from xinyiju.fake_answers import shape_key

HEAD = "THE LOG.—"
BODY = "He kept it for thirty years, and wrote down every ship that passed."


class HeadedBook(StagedBook):
    """不含用例。role 是那一段照录时的身份：底本里也会有标成标题、其实连着正文的。"""

    role = "正文"

    def setUp(self) -> None:
        super().setUp()
        self.staged(sample="海港小书")
        data = json.loads(json.dumps(self.fake.book.data))
        block = data["照录"]["p5"]["blocks"][3]
        self.assertTrue(block["text"].startswith("He kept it for thirteen years"))
        block.update(text=HEAD + block["text"], role=self.role)
        data["通书"]["outline"] = [{"段": HEAD, "归": "CHAPTER I.", "题名": HEAD, "依据": "目录在第一章下面列着这一节"}]
        data["定名"]["titles"][HEAD] = {"译文": "航海日志"}
        plain = next(e for e in data["译文"] if e["原文"] == shape_key(BODY + "[[注:2]]"))
        data["译文"].append({**plain, "原文": shape_key(HEAD + BODY + "[[注:2]]"), "译文": "{{" + HEAD + "}}。——" + plain["译文"], "译名": [*plain.get("译名", []), HEAD]})
        patcher = mock.patch.dict(self.fake.book.data, data)
        patcher.start()
        self.addCleanup(patcher.stop)

    def asked(self, process: str) -> list[dict]:
        return [r["request_payload"] for r in self.fake.get_received_requests() if r["process_name"] == process]

    def translate(self) -> None:
        for _ in range(5):
            if translate_book(self.store, self.disp, snapshot=read_snapshot(self.store)) is not None:
                return
        self.fail(self.store.get_book_meta()["stop_reason"])


class TestHeadingAtTheStartOfAParagraph(HeadedBook):
    def test_the_whole_paragraph_is_still_translated_and_a_renamed_heading_is_followed(self) -> None:
        offer = self.to_quote(gaps="照做")
        snapshot = read_snapshot(self.store)
        sid = next(s["segment_id"] for s in snapshot["segments"] if s["text"].startswith(HEAD))
        chapter = next(s["segment_id"] for s in snapshot["segments"] if s["text"].startswith("CHAPTER I."))
        # 定名：四个整段的题名，加这一个，一次要齐；层级一并给
        asked, = self.asked("naming")
        self.assertEqual([t["text"].split("[[")[0] for t in asked["step_context"]["titles"]], [
            "THE HARBOUR BOOK", "CHAPTER I. THE KEEPER OF THE LIGHT", HEAD, "CHAPTER II. THE WRECK", "BOOKS PRINTED FOR T. VALE"])
        self.assertEqual(asked["step_context"]["title_levels"], [{"segment_id": sid, "parent": chapter}])
        # 报价里的目录；不译的单子、已经译好的题名里都没有这一段
        self.assertEqual([(t["text"].split("〔")[0], t["level"], t["whole"], t["aside"]) for t in offer["toc"]], [
            ("海港书", 0, True, False), ("第一章　守灯人", 0, True, False), ("航海日志", 1, False, False), ("第二章　沉船", 0, True, False),
            ("T. 韦尔印行书目", 0, True, True)])
        self.assertNotIn(sid, offer["basis"]["不译的段"])
        # 读者把它改叫“灯塔日志”，开译以前改的照表译
        quote.set_names(self.store, titles={sid: "航行日志"})
        quote.accept_quote(self.store, quote.make_quote(self.store, gaps="照做")["token"], gaps="照做")
        self.assertNotIn(sid, cm.settled_titles(self.store))
        self.translate()
        whole = [u["payload"]["source_text"] for r in self.asked("translate") for u in r["units"] if u["unit_id"] == sid]
        note = next(s["segment_id"] for s in snapshot["segments"] if s["role"] == "原注" and s["text"].startswith("The log"))
        self.assertEqual(whole, [f"{HEAD}{BODY}[[注:{note}]]"])
        self.assertIn({"source": HEAD, "translation": "航行日志", "scope": "段首题名", "by": "读者"}, self.asked("translate")[0]["step_context"]["glossary"])
        # 目录、导读要的目录都是同一份；这一段的译文是整段，不是题名
        node = next(n for n in e_state.outline(self.store, snapshot) if n["segment_id"] == sid)
        self.assertEqual((node["text"], node["parent"], node["level"], node["whole"]), ("航行日志", chapter, 1, False))
        self.assertIn("三十年", self.store.get_adopted_artifact(sid, artifact_kind="translation").content["translation"])
        self.assertEqual(n_flow._Text(self.store).toc, ["海港书", "第一章　守灯人", "　　航行日志", "第二章　沉船"])

        # 开译以后再改：真写着旧译法的这一段交一次复看，改过来
        quote.set_names(self.store, titles={sid: "守灯日志"})
        before = len(orders(self.fake))
        self.translate()
        looked = [u["payload"]["segment_id"] for r in self.asked("translation_review") for u in r["units"] if "守灯日志" in u["payload"]["issue"]]
        self.assertEqual((looked, len(orders(self.fake)) > before), ([sid], True))
        self.assertTrue(self.store.get_adopted_artifact(sid, artifact_kind="translation").content["translation"].startswith("守灯日志。——"))

    def test_naming_without_that_heading_is_not_finished(self) -> None:
        front_desk.accept_start(self.store, self.to_start_offer()["token"])
        self.read()
        book = type(self.fake.book)
        real = book._naming

        def forgets(self_, request, context):
            made = real(self_, request, context)
            return {**made, "titles": [t for t in made["titles"] if t["translation"] != "航海日志"]}

        with mock.patch.object(book, "_naming", forgets), self.assertRaises(quote.NamingFailed):
            quote.name_book(self.store, self.disp)
        self.assertIsNone(quote.table(self.store))
        self.assertTrue(quote.name_book(self.store, self.disp))
        self.assertEqual([n["text"] for n in e_state.outline(self.store, read_snapshot(self.store))],
                         ["海港书", "第一章　守灯人", "航海日志", "第二章　沉船", "T. 韦尔印行书目"])


if __name__ == "__main__":
    unittest.main()
