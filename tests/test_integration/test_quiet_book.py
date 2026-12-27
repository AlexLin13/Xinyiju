"""签了“办到成书”以后，内容上的小尾巴不让书停下来等人，逐项照实写进成书；钱的条件、授权还算不算数的条件，一条不松。

真命令、真报文，发给本机回环上的离线服务。成书里写的，拿书库里的事实逐件去对。预计 40 秒左右。
"""

from __future__ import annotations

import html
import json
import re
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from tests import f_book_runs as f
from tests.h_books import ANSWERS
from tests.test_integration.test_two_signatures import TwoSignatures
from xinyiju import book_app, connections, decisions, edition, export_book, money_guard, quote
from xinyiju import commission as cm
from xinyiju.config import FoundationConfig
from xinyiju.d_deliver import open_questions
from xinyiju.storage import BookStore

HARBOUR = next(b for b in ANSWERS.values() if b.name == "海港小书")


def spoiled(request: Any) -> str | None:
    """第 4 页对校、一条读页复看、一条译文复看，各被对方拒了；第 7 页是回件册里本来就抄不出来的。"""
    told = json.dumps([u.payload for u in request.units], ensure_ascii=False)
    return "refuse" if (request.process_name == "proofread" and request.step_no == 2 and request.units[0].unit_id == "p4") \
        or (request.process_name == "reading_review" and "漏了一段" in told) or (request.process_name == "translation_review" and "守得住" in told) else None


def about(page: str) -> dict[str, str]:
    return dict(re.findall(r'(?s)<dd data-item="([^"]+)">(.*?)</dd>', page))


def rows(cell: str) -> list[str]:
    return [html.unescape(re.sub("<[^>]+>", "", x)) for x in re.findall(r"(?s)<li[^>]*>(.*?)</li>", cell)]


class QuietBook(TwoSignatures):
    def start(self, name: str, action: str, argv: list[str], *, plan: Any = None) -> dict:
        """连着几件被拒会停书，那是另一条规矩，这里不考。"""
        self.code, self.said = f.command(action, *argv, seams=book_app.Seams(
            foundation_config=FoundationConfig(uncertain_wait_seconds=0.2, consecutive_failure_limit=20), fault_hook=self.hook))
        return {"book": name}

    def to_quote_and_cut(self, **asked: Any) -> None:
        """签办到成书，读完页、定了名，正要出报价的时候断掉：不是停止，也不是暂停。"""
        self.opened()
        self.broken_at("quote")
        self.deal(cap="9M", **asked)
        self.assertEqual((self.code, self.sent("translate")), (3, 0), self.said)
        self.hook = None

    def page(self) -> str:
        return (self.shelf / "书" / "web" / "v0001" / "index.html").read_text(encoding="utf-8")

    def rename(self, *names: tuple[str, str, str | None]) -> None:
        for one in names:
            self.edit(lambda store, one=one: self.assertTrue(quote.set_names(store, names=[one])))


class TestEveryGapAtOnce(QuietBook):
    book = HARBOUR

    def test_one_signature_all_the_way_and_every_gap_is_written_down(self) -> None:
        self.trouble = spoiled
        self.to_quote_and_cut()
        self.rename(("Rowe", "罗老船长", "守灯人"), ("Morgan", "摩根号", "船"), ("Morgan", "摩根", ""))  # 末两条打架，后定的不分范围
        self.go_on(0)
        self.assertIn("按试读以后的确认继续开译", self.said)
        self.assertIn("带着这几处往下办，成书里照实写明", self.said)

        store = BookStore.open_book(self.shelf / "书")
        self.addCleanup(store.close)
        # 中间没有等人：一次签字，没有停过、暂停过，没有问过缺项
        self.assertEqual([(x.kind, x.subject) for x in decisions.listed(store)], [("签单", "开工单"), ("签单", "正式报价")])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM order_events WHERE event_type IN ('book_stopped', 'book_paused', 'book_resumed')").fetchone()[0], 0)
        self.assertEqual(quote.records(store)[-1]["through"]["为什么停下"], [])

        now, told = edition.current(store), about(self.page())
        numbers = {p["page_id"]: p["source_page_no"] for p in now.snapshot["pages"]}
        self.assertTrue(all(now.missing[k] for k in ("没抄出来", "没对校", "没校完")), now.missing)
        self.assertEqual(rows(told["没抄出来"]), [f"原书第 {n} 页" for x in now.missing["没抄出来"] for n in x["pages"]])
        self.assertEqual(rows(told["没抄出来"]), ["原书第 7 页"])
        unread = [f"原书第 {x['pages'][0]} 页" for x in now.missing["没对校"] if x["kind"] == "页"]
        between = ["原书第 {} 页和第 {} 页之间的接缝".format(*x["pages"]) for x in now.missing["没对校"] if x["kind"] == "页界"]
        self.assertEqual(rows(told["没对校"]), unread + between)
        self.assertLessEqual({"原书第 4 页", "原书第 4 页和第 5 页之间的接缝", "原书第 6 页和第 7 页之间的接缝"}, set(unread + between))
        # 没有一页没对校过的漏在外面
        progress = now.snapshot["page_progress"]
        self.assertEqual({f"原书第 {numbers[p]} 页" for p, x in progress.items() if x["proofread_state"] not in ("没发现疑问", "有疑问", "复看后仍拿不准")}, set(unread))
        self.assertEqual(re.findall('data-seg="([^"]+)"', told["没校完"]), [x["segment_id"] for x in now.missing["没校完"]])
        self.assertEqual(told["没译成"], "没有")
        left, open_ = rows(told["没有着落"]), open_questions(now.snapshot)
        self.assertEqual(len(left), len(open_))
        self.assertTrue(any("漏了一段" in x and "复看没有办成" in x for x in left), left)
        for words, q in zip(left, open_):
            self.assertTrue(all(f"原书第 {numbers[p]} 页" in words for p in q["pages"]) and q["why"] in words, words)

        # 后来改的名字、打架的名字：照最后定的用，也写在书里
        table = quote.table(store)["names"]
        self.assertEqual({(n["scope"], n["translation"]) for n in table if n["source"] == "Morgan"}, {("船", "摩根"), ("", "摩根")})
        self.assertIn("罗老船长", self.page().split('id="about"')[0])
        self.assertEqual(html.unescape(told["定名"]), "签了办到成书以后，读者又定过：Rowe（守灯人） → 罗老船长；Morgan → 摩根。译名表照这些写。"
                         "开译时，“Morgan”（船）读者先定的是“摩根号”，后来又定了“摩根”，以后定的为准，都照“摩根”")
        # 带走的那一份，书末说的一样
        carried = about(next(x.html for x in export_book.compose(store, "v0001", export_book.ZH).parts if x.name == "about"))
        plain = lambda x: re.sub("<[^>]+>", "", x)  # noqa: E731
        self.assertEqual({k: plain(carried[k]) for k in ("没抄出来", "没对校", "没校完", "定名")}, {k: plain(told[k]) for k in ("没抄出来", "没对校", "没校完", "定名")})

    def test_who_chose_to_be_asked_is_asked_before_the_book_is_handed_over(self) -> None:
        """选了交书前问我的：中间照样不停，办到头列出缺项先问，看过照码才出。"""
        self.opened()
        self.assertTrue(self.look("deal")["chosen"]["keep_missing"])  # 不选就是照实标出
        self.deal(cap="9M", keep_missing=False, notes=False, guide=False)
        self.assertEqual(self.code, 5, self.said)
        self.assertGreater(self.sent("read_through"), 0)
        self.assertIn("没抄出来：原书第 7 页", self.said)
        self.assertFalse((self.shelf / "书" / "web" / "v0001").exists())
        self.assertTrue(self.desk.look("书")["confirm"])
        self.tell(*f.spoken_args([x for x in self.said.splitlines() if "--确认缺项" in x][-1]), code=0)
        self.assertEqual(rows(about(self.page())["没抄出来"]), ["原书第 7 页"])


class TestMoneyAndAuthorityStillStop(QuietBook):
    def guarded(self, **view: Any) -> Callable[..., Any]:
        real = money_guard.propose

        def propose(*args: Any, **more: Any) -> dict[str, Any]:
            got = real(*args, **more)
            return {**got, "view": {**got["view"], **view}}

        return propose

    def test_each_one_alone_stops_before_translating(self) -> None:
        """每一条单独坏一次，都停在报价，一件译文也没发；都好了，同一次签字接着办到成书。"""
        self.to_quote_and_cut()
        seen, real, signed = self.facts(quote.through), quote._making, quote.signed_through
        self.assertEqual((seen["why"], seen["ok"]), ([], True))
        more = seen["bound"] - seen["now"] + 1

        def dear(*args: Any, **asked: Any) -> dict[str, Any]:
            est = real(*args, **asked)
            return {**est, "高": est["高"] + more}

        def moved(**change: Any) -> Callable[[Any], Any]:
            return lambda store: (got := signed(store)) and {**got, **change}

        def price(values: dict[str, str] | None) -> None:
            connections.set_rates(self.ref["甲家"], values)

        cases: dict[str, tuple[Any, str]] = {
            "超预计": (mock.patch.object(quote, "_making", dear), "超过确认时的"),
            "上限不够": (mock.patch.object(quote.pricing, "default_cap", lambda *_: seen["now"] - 1), "不够，预计累计"),
            "金额保护要重签": (mock.patch.object(money_guard, "propose", self.guarded(resign=True)), "金额保护要重新确认"),
            "金额保护不够": (mock.patch.object(money_guard, "propose", self.guarded(resign=False, on=True, will_be="5", currency="USD", expected_total=["1", "9"])), "金额保护 5 USD 不够"),
            "换了服务或派单": (mock.patch.object(connections, "same_service", lambda a, b: False), "服务或模型和确认时不同"),
            "范围变了": (mock.patch.object(quote, "signed_through", moved(范围=["p1"])), "办理范围和确认时不同"),
            "书换了地方": (mock.patch.object(quote, "signed_through", moved(地方=-1)), "书换过位置"),
            "另一份副本": (mock.patch.object(quote, "signed_through", moved(身份={"书号": "别的"})), "另一份副本"),
            "停过": (mock.patch.object(quote, "signed_through", moved(停过=-1)), "确认以后停止或暂停过"),
        }
        for name, (broken, words) in cases.items():
            with self.subTest(name), broken:
                self.go_on(7)
                self.assertIn(words, self.said)
                self.assertEqual(self.sent("translate"), 0)
        for name, attr, value, words in (("正文装不下", "blocked", [{"words": "翻译写回来的装不下", "stops": True, "only": ""}], "有一件装不下"),
                                         ("额度不够最大的一件", "short", ["授权只剩 8M"], "授权只剩 8M")):
            with self.subTest(name):
                setattr(self, attr, value)
                self.go_on(7)
                self.assertIn(words, self.said)
                self.assertEqual(self.sent("translate"), 0)
                setattr(self, attr, [])
        with self.subTest("换了价"):
            price({"input": "1"})
            self.go_on(7)
            self.assertIn("费率改过", self.said)
            self.assertEqual(self.sent("translate"), 0)
            price(None)
        self.go_on(0)
        self.assertEqual([(x.kind, x.subject) for x in self.facts(decisions.listed)], [("签单", "开工单"), ("签单", "正式报价")])

    def test_a_stop_by_the_reader_still_takes_the_signature_away(self) -> None:
        self.to_quote_and_cut()
        self.start("书", "停止", [str(self.shelf / "书")])
        self.go_on(7)
        self.assertIn("确认以后停止或暂停过", self.said)
        self.assertEqual(self.sent("translate"), 0)


class TestTwoNamesForOne(QuietBook):
    def test_the_one_fixed_later_wins_and_a_later_narrower_one_stands_beside(self) -> None:
        """不分范围的后定，先前分着范围的跟着换；分着范围的后定，只管那一处。都不停。"""
        self.to_quote_and_cut()
        self.rename(("Saana", "萨纳", None), ("Saana", "撒拿号", "船"))
        self.assertEqual(self.facts(quote.through)["why"], [])
        clash = "“Saana”有两种译法：“船”照你定的“撒拿号”，别处照“萨纳”"
        self.assertIn(clash, self.look("deal")["lock_conflicts"])
        self.go_on(0)
        self.assertEqual(self.facts(lambda s: [(n["scope"], n["translation"]) for n in quote.table(s)["names"] if n["source"] == "Saana"]), [("", "萨纳"), ("船", "撒拿号")])
        self.assertEqual(self.facts(lambda s: cm.current(s)["choices"][cm.CLASHES][0]["general_wins"]), False)
        self.assertIn("读者又定过：Saana → 萨纳；Saana（船） → 撒拿号", html.unescape(about(self.page())["定名"]))


if __name__ == "__main__":
    unittest.main()
