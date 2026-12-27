"""开译以后的译名：新名字归并进表、改了译名找旧译法复看、读者在两轮之间改名。

用海港小书从业务入口走：两章各报一种 Petrel 的译法，另有一个同名的 Rowe，还有一处“海鸥”说的真是鸟。派出去什么以书外实收为准。
"""

from __future__ import annotations

import copy
import json
from unittest import mock

from tests.h_books import orders, unittest
from tests.test_translate.test_quote import QuoteCase
from xinyiju import commission as cm
from xinyiju import d_draft as d
from xinyiju import e_names, e_state, e_store, quote
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_apply import EDIT, Limits, Ruling, settle_segment
from xinyiju.e_flow import translate_book
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit


class Broken(Exception):
    """模拟断在这里。"""


class NamesCase(QuoteCase):
    def opened(self, **asked) -> dict:
        """海港小书确认了报价，还没开译。"""
        asked = {"gaps": "照做", **asked}
        offer = self.at_quote(**asked)
        quote.accept_quote(self.store, offer["token"], **asked)
        self.before = len(orders(self.fake))
        return offer

    def answers(self) -> dict:
        """这条测试自己改一份回件册，不碰别的测试共用的。"""
        self.fake.book = copy.deepcopy(self.fake.book)
        return self.fake.book.data

    def sent_now(self) -> list[str]:
        return orders(self.fake)[self.before:]

    def text(self, starts: str) -> str:
        return self.store.get_adopted_artifact(self.seg(starts), artifact_kind="translation").content["translation"]

    def go(self, **kwargs):
        return translate_book(self.store, self.disp, snapshot=read_snapshot(self.store), **kwargs)

    def stop_after(self, prefix: str) -> None:
        """头一张这种单刚开出、还没发就停下书。"""
        real = self.disp.create_work_order

        def create(**kwargs):
            real(**kwargs)
            if kwargs["order_id"].startswith(prefix):
                self.disp.stop_book()

        with mock.patch.object(self.disp, "create_work_order", create):
            self.assertIsNone(self.go())
        self.disp.resume_book()

    def names(self) -> list[tuple]:
        return [(n["source"], n["translation"], n["scope"], n["by"]) for n in quote.table(self.store)["names"]]

    def changes(self) -> list[tuple]:
        return [(c["by"], [(n["source"], n["before"], n["after"]) for n in c["names"]], len(c["titles"]))
                for c in cm.name_changes(self.store)]

    def renamed_units(self) -> list[dict]:
        return [u["payload"] for r in self.requests("translation_review") for u in r["units"] if "译名改了" in u["payload"]["issue"]]


class TestMerging(NamesCase):
    def test_two_wordings_become_one_and_the_bird_stays_a_bird(self) -> None:
        offer = self.opened()
        states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        sent = self.sent_now()
        asked = [o for o in sent if o.startswith(("mg_", "nr_"))]
        self.assertEqual((asked[0], len(asked)), ("mg_11", 2))
        self.assertLess(max(i for i, o in enumerate(sent) if o.startswith("tl_")), sent.index("mg_11"))
        self.assertLess(sent.index(asked[1]), min(i for i, o in enumerate(sent) if o.startswith("ce_")))

        # 逐条报来的都问到了；同名两人分开写，各有各的译法
        merge, = self.requests("name_merge")
        self.assertEqual([(u["payload"]["source"], u["payload"]["translation"]) for u in merge["units"]],
                         [("Petrel", "海鸥"), ("Rowe", "罗引水"), ("Petrel", "海燕号")])
        self.assertTrue(all(u["payload"]["source"] in u["payload"]["context"] for u in merge["units"]))
        self.assertEqual([n for n in self.names() if n[0] in ("Rowe", "Petrel")], [
            ("Rowe", "罗船长", "守灯人", "定名"), ("Petrel", "海燕号", "船", "定名"), ("Rowe", "罗引水", "引水员，守灯人的堂弟", "定名")])
        self.assertEqual(self.changes(), [("归并", [("Petrel", ["海鸥"], "海燕号"), ("Rowe", [], "罗引水")], 0)])

        # 旧译法两处都问，只改说船的那一处；写着“海燕号”的表不再问
        ship = self.seg("That winter")
        self.assertEqual([u["segment_id"] for u in self.renamed_units()], [ship, ship])
        self.assertEqual(self.text("That winter"), "那年冬天，他的堂弟罗引水把海燕号领进港来，桅杆四周海鸥叫个不停。")
        self.assertIn("海燕号\t一八四〇年", self.text("Ship\tLost"))

        # 校对拿到的是改好的稿子和新表；确认过的码再点一次不会另开，旧单子上别的码也不认
        check = next(r for r in self.requests("copyedit") if any(u["unit_id"] == ship for u in r["units"]))
        self.assertIn("海燕号领进", next(u["payload"]["translation"] for u in check["units"] if u["unit_id"] == ship))
        self.assertIn("Petrel", [n["source"] for n in check["step_context"]["glossary"]])
        before = self.tables()
        self.assertFalse(quote.accept_quote(self.store, offer["token"], gaps="照做"))
        with self.assertRaises(cm.StaleConfirmation):
            quote.accept_quote(self.store, "0123456789ab", gaps="照做")
        self.assertEqual(self.tables(), before)

    def test_a_merge_that_fails_leaves_the_words_as_they_are(self) -> None:
        self.opened()
        with mock.patch.object(type(self.fake.book), "_name_merge", lambda *_: "定不了"):
            states = self.translate()
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertEqual(self.sent_now().count("mg_11"), 2)  # 带毛病再派一次，再不行就算了
        self.assertEqual(self.changes(), [("归并", [], 0)])
        self.assertIn("把海鸥领进港来", self.text("That winter"))


class TestReaderRenames(NamesCase):
    def test_a_late_merge_never_overrides_what_the_reader_fixed(self) -> None:
        self.opened()
        self.stop_after("mg_")
        self.assertTrue(quote.set_names(self.store, names=[("Petrel", "彼得号", None)]))
        states = self.translate()
        self.assertEqual([n for n in self.names() if n[0] == "Petrel"], [("Petrel", "彼得号", "", "读者")])
        self.assertEqual({s.state for s in states.values()}, {"译成", "不译"})
        self.assertEqual(self.text("That winter"), "那年冬天，他的堂弟罗引水把彼得号领进港来，桅杆四周海鸥叫个不停。")
        self.assertIn("彼得号\t一八四〇年", self.text("Ship\tLost"))  # 两种译法都算旧的
        self.assertEqual([c[0] for c in self.changes()], ["读者", "归并"])

    def test_renaming_on_the_quote_only_looks_at_titles_already_translated(self) -> None:
        self.at_quote()
        plain = quote.make_quote(self.store, gaps="照做")["estimate"]["件数"]["改名复看"]
        quote.set_names(self.store, names=[("T. Vale", "韦尔行", None), ("Swallow", "飞燕号", None)])
        offer = quote.make_quote(self.store, gaps="照做")
        self.assertEqual(offer["estimate"]["件数"]["改名复看"], plain + 1)
        quote.accept_quote(self.store, offer["token"], gaps="照做")
        self.before = len(orders(self.fake))
        self.translate()
        self.assertEqual(self.text("BOOKS PRINTED"), "韦尔行印行书目")
        self.assertEqual(sorted(u["segment_id"] for u in self.renamed_units()),
                         sorted([self.seg("BOOKS PRINTED"), self.seg("That winter"), self.seg("That winter")]))

    def test_what_the_reviewer_may_not_do(self) -> None:
        """要求整段重译的不照办，改到别处的不落，拿不准的留着；都记没校完，旧稿照用。一次改名四段，各犯一样。"""
        self.opened()
        self.translate()
        quote.set_names(self.store, names=[("Aldenbrook", "老溪镇", None), ("Swallow", "飞燕号", None)])
        cases = {"By Ellen": ({"action": "整段重译"}, "不整段重译"), "Captain Rowe": ({"action": "仍拿不准"}, "拿不准"),
                 "On the night": ({"action": "改字", "quote": "三月四日", "replacement": "四月四日"}, "不是问的那一处"),
                 "The Swallow,": ({"action": "改字", "quote": "速写", "replacement": "写生"}, "不是问的那一处")}
        made = {self.seg(k): v[0] for k, v in cases.items()}
        was = {k: self.text(k) for k in cases}
        real = type(self.fake.book)._renamed

        def answer(book, unit):
            sid = unit.payload["segment_id"]
            if sid not in made:
                return real(book, unit)
            return {"doubt_ids": [unit.unit_id], **made[sid], **({} if made[sid]["action"] == "仍拿不准" else {"segment_id": sid})}

        with mock.patch.object(type(self.fake.book), "_renamed", answer):
            states = self.translate()
        for starts, (_, why) in cases.items():
            with self.subTest(starts):
                state = states[self.seg(starts)]
                self.assertEqual((state.state, self.text(starts)), ("没校完", was[starts]))
                self.assertIn(why, state.reasons[0])
        self.assertIn("老溪镇", self.text("The log is now"))  # 照办的那一处照落
        self.assertFalse([o for o in self.sent_now() if o.startswith(("rt_", "rt2_"))])

    def test_after_the_web_has_been_asked_for_it_is_revision(self) -> None:
        self.opened()
        e_state.seal_draft(self.store, read_snapshot(self.store)["snapshot_version_id"])
        e_store.begin_web_request(self.store, snapshot_version_id=e_state.sealed_version(self.store), input_digest="0" * 64)
        with self.assertRaisesRegex(ValueError, "用“改这一段”"):
            quote.set_names(self.store, title="别的名")


class TestTheChain(NamesCase):
    def test_a_forged_change_is_not_believed(self) -> None:
        """换表的记录要和前后两版表对得上：说是归并，却动了读者定的，不认，一件也不再发。"""
        self.opened()
        quote.set_names(self.store, names=[("Rowe", "老罗", None)])
        table = quote.table(self.store)
        rows = [{**n, "translation": "罗某"} if n["source"] == "Rowe" else n for n in table["names"]]
        with d.writing(self.store) as w:
            e_names.save_table(w, {**table, "names": rows}, by="归并")
        with self.assertRaisesRegex(e_state.FactsBroken, "读者定的"):
            self.go()
        self.assertEqual(self.sent_now(), [])

    def test_a_table_swapped_without_a_record_stops_the_book(self) -> None:
        self.opened()
        self.store.save_program_artifact(artifact_kind="name_table", artifact_id="book",
                                         content={**quote.table(self.store), "style": "换了"})
        with self.assertRaisesRegex(e_state.FactsBroken, "没有记录是谁改的"):
            self.go()


class TestFindingOldWords(unittest.TestCase):
    ROW = {"source": "Petrel", "translation": "海燕号", "scope": "船", "by": "定名"}

    def places(self, text: str, old: str = "海燕", new: str = "海燕号") -> list[e_names.Place]:
        return e_names.places("U1", 1, text, {old: [{**self.ROW, "translation": new}]})

    def quotes(self, *args: str) -> list[str]:
        return [p.quote for p in self.places(*args)]

    def test_each_place_gets_its_own_sentence(self) -> None:
        self.assertEqual(self.quotes("海燕来了。没有别的。海燕走了。"), ["海燕来了。", "海燕走了。"])
        self.assertEqual(self.quotes("把海燕领来，海燕叫着。"), ["把海燕", "领来，海燕叫着。"])
        self.assertEqual(self.quotes("海燕号来了，海燕号走了。"), [])  # 已经是新译法的不算
        self.assertEqual(self.quotes("海燕！海燕！"), ["海燕！海燕！"] * 2)  # 两句一模一样，切不开，就给整段，说清是第几处
        self.assertEqual(len(self.quotes("罗来了，罗马亡了。", "罗", "罗船长")), 2)  # 碰巧同字的也找出来，由复看维持

    def test_written_another_way_and_renames_that_only_move_a_dot(self) -> None:
        """换了标点、夹着注号的旧译法也找得出；只改一个间隔号的改名，旧写法要找出来，新写法不算旧。"""
        self.assertEqual(self.quotes("“海燕”来了。"), ["“海燕”来了。"])
        self.assertEqual(self.quotes("海[[注:U0009]]燕走了。"), ["海[[注:U0009]]燕走了。"])
        self.assertEqual(self.quotes("亨利·詹姆斯来了。亨利詹姆斯走了。", "亨利·詹姆斯", "亨利詹姆斯"), ["亨利·詹姆斯来了。"])
        self.assertEqual(self.quotes("亨利·詹姆斯来了。亨利詹姆斯走了。", "亨利詹姆斯", "亨利·詹姆斯"), ["亨利詹姆斯走了。"])

    def test_nearby_changes_do_not_collide(self) -> None:
        text = "海燕！海燕！"
        found = self.places(text)
        self.assertIn("第 2 处", found[1].issue)
        rulings = [Ruling("a", EDIT, "U1", text, "海燕号！海燕！"), Ruling("b", EDIT, "U1", text, "海燕！海燕号！")]
        limits = {r.key: Limits(places=((p.quote, p.start, p.end),)) for r, p in zip(rulings, found)}
        settled = settle_segment("U1", "x", text, rulings, final=False, limits=limits)
        self.assertEqual((settled.text, {k: v[0] for k, v in settled.outcomes.items()}), ("海燕号！海燕号！", {"a": "已落", "b": "已落"}))
        astray = settle_segment("U1", "x", text, [Ruling("a", EDIT, "U1", text, "海燕！海燕号！")], final=False, limits=limits)
        self.assertEqual(astray.outcomes["a"][0], "没落上")

    def test_rename_review_blocks_unauthorized_text_changes_and_keeps_overlapping_candidates(self) -> None:
        # 1. 重叠长短译名同时保留候选，交由复看消歧
        both = {
            "小明": [{"source": "Ming", "scope": "侦探", "translation": "明仔", "by": "定名"}],
            "明": [{"source": "Akira", "scope": "学生", "translation": "明君", "by": "定名"}],
        }
        found = e_names.places("U1", 1, "从小明就喜欢读书。", both)
        self.assertEqual([(p.start, p.end) for p in found], [(1, 3), (2, 3)])
        self.assertIn("明仔", found[0].issue)
        self.assertIn("明君", found[1].issue)
        # 复看判 Ming 维持、Akira 改“明君”，准确落成“从小明君就喜欢读书。”
        rulings = [
            Ruling("r1", "维持", "U1"),
            Ruling("r2", EDIT, "U1", found[1].quote, "从小明君就喜欢读书。"),
        ]
        limits = {
            "r1": Limits(no_retranslation="只改名", places=((found[0].quote, found[0].start, found[0].end, ("明仔",)),)),
            "r2": Limits(no_retranslation="只改名", places=((found[1].quote, found[1].start, found[1].end, ("明君",)),)),
        }
        res = settle_segment("U1", "Akira loved reading.", "从小明就喜欢读书。", rulings, final=False, limits=limits)
        self.assertEqual(res.text, "从小明君就喜欢读书。")
        self.assertEqual(res.outcomes["r2"][0], "已落")

        # 2. 只授权改人名时，顺带篡改原句含义、整句替换、紧邻插字均必须拦下
        text = "小明爱学习。"
        for bad_rep in ("明仔恨学习。", "明仔爱学习！", "小明不爱学习。", "完全重写的一句。"):
            with self.subTest(bad_rep=bad_rep):
                lim = {"r": Limits(no_retranslation="只改名", places=((text, 0, 2, ("明仔",)),))}
                settled = settle_segment("U1", "Ming likes studying.", text, [Ruling("r", EDIT, "U1", text, bad_rep)], final=False, limits=lim)
                self.assertIsNone(settled.text)
                self.assertEqual(settled.outcomes["r"][0], "没落上")
        # 即使外部直接传 3 元组不带目标新译法，“明仔恨学习。”也必须被拦下
        self.assertFalse(e_names.on_place(text, text, "明仔恨学习。", [(text, 0, 2)]))
        self.assertTrue(e_names.on_place(text, text, "明仔爱学习。", [(text, 0, 2)]))

        # 3. 合答同一段多处改名：中间未授权文字不变则放行，篡改中间未授权文字则拦下
        multi = "小明和阿明都爱小红。"
        allowed_multi = [(multi, 0, 2, ("明仔",)), (multi, 7, 9, ("红姐",))]
        self.assertTrue(e_names.on_place(multi, multi, "明仔和阿明都爱红姐。", allowed_multi))
        self.assertFalse(e_names.on_place(multi, multi, "明仔和阿明都恨红姐。", allowed_multi))

        # 4. 跨注号改名与短长名互改正常落笔
        noted_text = "小[[注:U0009]]明爱学习。"
        noted_places = e_names.places("U1", 1, noted_text, {"小明": [{"source": "Ming", "scope": "", "translation": "明仔", "by": "定名"}]})
        self.assertEqual([(p.start, p.end) for p in noted_places], [(0, len("小[[注:U0009]]明"))])
        lim_note = {"r": Limits(no_retranslation="只改名", places=((noted_places[0].quote, 0, len("小[[注:U0009]]明"), ("明仔",)),))}
        settled_note = settle_segment(
            "U1", "Ming[[注:U0009]] likes studying.", noted_text,
            [Ruling("r", EDIT, "U1", noted_text, "明仔[[注:U0009]]爱学习。")], final=False, limits=lim_note)
        self.assertEqual(settled_note.text, "明仔[[注:U0009]]爱学习。")
        self.assertEqual(settled_note.outcomes["r"][0], "已落")


class TestTheMergeAnswer(unittest.TestCase):
    """收件只核形式：号对不对、归到表里的照没照抄、同一条是不是只定了一种。"""

    TABLE = [{"source": "Rowe", "translation": "罗船长", "scope": "守灯人", "by": "读者"}]

    def check(self, *rows: tuple[str, str, str, str]) -> tuple[bool, set[str]]:
        units = [WorkUnit(x, {"source": "s", "translation": "t", "segment_id": "U1", "context": "c"}) for x in ("M1", "M2")]
        got = PROCESS_REGISTRY.validate_response("name_merge", json.dumps(
            {"names": [dict(zip(("item_id", "source", "translation", "scope"), r)) for r in rows]}), units, step_context={"glossary": self.TABLE})
        return got.is_complete_format, set(got.valid_items)

    def test_answers(self) -> None:
        good = ("M2", "Petrel", "海燕号", "")
        self.assertEqual(self.check(("M1", "Rowe", "罗船长", "守灯人"), good), (True, {"M1", "M2"}))
        for name, row in {"改表里的译法": ("M1", "Rowe", "老罗", "守灯人"), "同名没说是谁": ("M1", "Rowe", "小罗", ""),
                          "空译法": ("M1", "Rowe", " ", "x"), "不是报来的": ("M9", "X", "某", "")}.items():
            with self.subTest(name):
                self.assertEqual(self.check(row, good), (False, {"M2"}))
        self.assertEqual(self.check(("M1", "Petrel", "海燕", ""), good), (False, set()))  # 同一条两种译法
        self.assertEqual(self.check(good), (False, {"M2"}))  # 漏交一条，收下的不作废


if __name__ == "__main__":
    unittest.main()
