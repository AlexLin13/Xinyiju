"""批处理在页面上摆成什么样：办理方式两样都不预先选中、不选签不了；每一批看得到、能查、能取消；整批去留一张单子定一次。

后台是替身，看它实收了什么。真后台从页面走到底的一条在 test_workbench_browser。预计十秒，开窗口。没有办理方式这一格的旧页面，头一条就红。
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_integration.test_reader_browser import EDGE
from tests.test_integration.test_workbench_browser import PageCase

NAMES = ("接续", "照录", "对校", "翻译", "校对", "译文复看", "写注", "导读")
CANNOT = "甲家中转的 see-2 没有填排队额度，请到“模型服务”里填"
SIGN = "document.querySelector('[data-k=sign]:not(:disabled)')"
UNCHOSEN = "还没有选办理方式：即时办理，还是批处理办理"


def way(chosen: list[str] | None) -> dict[str, Any]:
    """办理方式那一格，照 batches.on_sheet 的样子；校对这一道不能走批。"""
    told = {"need": 621_954, "suggest": 630_000, "rounds": [{"round": "照录", "items": 86, "waits": 2}], "waits": 2, "keep": [], "money": None,
            "words": ["累计上限至少要 621,954 才放得下最大的一轮，建议 630,000", "按所填的排队额度，这一段预计等待 2 次，可能多一次或少一次：照录 2 次"]}
    return {"chosen": chosen, "outlook": told if chosen else None,
            "steps": [{"name": n, "model": "jia/see-2" if n == "校对" else "jia/see-1", "can": n != "校对", "why": CANNOT if n == "校对" else ""} for n in NAMES]}


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestChoosingTheWay(PageCase):
    def setUp(self) -> None:
        super().setUp()
        real = self.desk.ask

        def ask(want: dict[str, Any]) -> dict[str, Any]:
            got = real(want)
            if want["what"] == "deal":
                chosen = (want.get("plan") or {}).get("批处理")
                why = [] if chosen is not None else [UNCHOSEN]
                got |= {"batch": way(chosen), "can_sign": not why, "why_not": why}
                for stop in got["stops"].values():
                    stop |= {"batch": way(chosen), "can_sign": not why, "why_not": why}
            return got

        self.desk.ask = ask
        self.book("等着看", "document.querySelector('[data-k=deal-way-panel]')")

    def ticked(self) -> list[bool]:
        return self.page.run("['deal-way-now', 'deal-way-batch'].map((k) => document.querySelector(`[data-k=${k}]`).checked)")

    def test_neither_is_ticked_and_nothing_can_be_signed(self) -> None:
        page = self.page
        self.assertEqual(self.ticked(), [False, False])
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled && document.querySelector('[data-k=sign-names]').disabled"))
        self.assertIn(UNCHOSEN, self.shown())
        panel = page.run("document.querySelector('[data-k=deal-way-panel]').innerText")
        for words in ("还没有选", "约半价", "以所填的批处理价为准", "每一轮提交以后要等待", "在服务商处留存", "校对不能走批处理", "没有填排队额度"):
            self.assertIn(words, panel)
        self.click("deal-way-batch")
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))  # 重算回来以前不能签
        page.wait(SIGN)
        self.assertEqual(self.ticked(), [False, True])
        self.assertIn("累计上限至少要 621,954", self.shown())
        self.assertIn("预计等待 2 次，可能多一次或少一次", self.shown())
        self.press("同意按这张报价办到成书")
        self.agree("办理方式", "走批处理，其余即时")
        (asked,) = self.sent("sign")
        self.assertEqual(asked["plan"]["批处理"], [n for n in NAMES if n != "校对"])
        self.assertEqual(page.troubles, [])

    def test_all_at_once_says_nothing_of_batches(self) -> None:
        self.click("deal-way-now")
        self.page.wait(SIGN)
        self.assertEqual(self.ticked(), [True, False])
        self.assertNotIn("累计上限至少要", self.shown())
        self.press("同意按这张报价办到成书")
        self.agree("全部即时办理")
        self.assertEqual(self.sent("sign")[0]["plan"]["批处理"], [])

    def test_step_by_step(self) -> None:
        """逐道选：没选全的不算选过；不能走批的那一道没有批处理可选。"""
        page = self.page
        page.run("document.querySelector('[data-k=deal-way-each]').open = true")

        def pick(name: str, value: str) -> None:
            page.run(f"(() => {{ const e = document.querySelector('[data-k=\"deal-way-{name}\"]'); e.value = '{value}'; e.dispatchEvent(new Event('change', {{ bubbles: true }})); }})()")

        self.assertNotIn("batch", page.run("[...document.querySelector('[data-k=\"deal-way-校对\"]').options].map((o) => o.value)"))
        pick("照录", "batch")
        self.assertIn("还有 7 道工序没有选", page.run("document.querySelector('[data-k=deal-way-panel]').innerText"))
        self.assertTrue(page.run("document.querySelector('[data-k=sign]').disabled"))
        self.click("deal-way-now")
        pick("照录", "batch")
        pick("翻译", "batch")
        page.wait(SIGN)
        self.assertEqual(self.ticked(), [False, False])
        self.assertIn("照录、翻译走批处理，其余即时", page.run("document.querySelector('[data-k=deal-way-panel]').innerText"))
        self.press("同意按这张报价办到成书")
        self.agree("照录、翻译走批处理，其余即时")
        self.assertEqual(self.sent("sign")[0]["plan"]["批处理"], ["照录", "翻译"])
        self.assertEqual(page.troubles, [])


def one(state: str, number: int, **more: Any) -> dict[str, Any]:
    """一批，照 app_batch.view 的样子。"""
    said = {"submitted": "已提交，等待办完", "fetched": "已经取回", "lost": "未收到有效响应，也没有查到"}[state]
    return {"batch": f"xyb{number}", "round": 2, "name": "照录", "model": "jia/see-1", "label": "甲家中转", "state": state, "said": said, "items": 40 + number, "outcomes": {}, "submitted_at": 1_766_600_000,
            "checked_at": None, "ended_at": 1_766_603_600 if state == "fetched" else None, "cancel_asked_at": None, "cancel_sent_at": None, "remote_state": "RUNNING" if state == "submitted" else "",
            "counts": {}, "keep_until": 1_769_105_600, "words": "", **more}


@unittest.skipUnless(EDGE, "这台电脑没有 Edge")
class TestWhatIsAway(PageCase):
    def put(self, **seen: Any) -> None:
        self.desk.books["岛屿志"] |= {"batches": {"batches": [], "undone": [], "lost": [], **seen}}

    def test_each_batch_is_seen_asked_and_cancelled(self) -> None:
        page = self.page
        self.put(batches=[one("fetched", 1), one("submitted", 2), one("submitted", 3, cancel_asked_at=1_766_600_100)])
        self.desk.books["岛屿志"]["waiting"] = {"awaiting_batch": 85}
        self.book("岛屿志", "document.querySelector('[data-key=batches]')")
        shown = self.block("batches")
        for words in ("85 项已交给批处理", "照录", "甲家中转：see-1", "42", "已提交，等待办完", "服务商状态 RUNNING", "取回期限", "取消请求尚未确认", "已取回 1 批"):
            self.assertIn(words, shown)
        self.assertIn("批处理等取回 85", " ".join(self.block("now").split()))
        self.click("batch-ask")
        self.assertEqual([(x["book"], "batch" in x) for x in self.sent("batch_ask")], [("岛屿志", False)])
        self.assertFalse(page.run("Boolean(document.querySelector('[data-k=batch-cancel-xyb3]'))"))  # 已经点过取消的不再给
        self.click("batch-cancel-xyb2")
        self.asks("取消这一批", "已经办完的照样收费，也照样取回")
        self.assertEqual(self.sent("batch_cancel"), [])
        self.agree()
        self.assertEqual([x["batch"] for x in self.sent("batch_cancel")], ["xyb2"])
        self.assertEqual(page.troubles, [])

    def test_a_whole_batch_is_settled_once(self) -> None:
        """整批没有结果的三样，整批没有回音的三样；没有回音的那几件不再逐件列。"""
        from tests.w_desk import lost

        b = self.desk.books["岛屿志"]
        b |= {"working": False, "halted": True, "state": "暂停着", "can": {**b["can"], "go_on": True, "stop": False}, "unknown": [lost("at-1"), lost("at-9")]}
        self.put(batches=[one("fetched", 1), one("lost", 2)],
                 undone=[{"batch": "xyb1", "token": "0123456789ab", "items": 41, "words": "这一批有 41 项没有办：这一批已过期。", "choices": ["再交一批", "即时办理", "暂不办"]}],
                 lost=[{"batch": "xyb2", "token": "ba9876543210", "items": 1, "reserved": 50_000, "again": 52_000, "choice": "none", "can_reissue": True, "why_not": "", "choices": ["先留着", "不再补发", "批准补发"],
                        "attempts": ["at-1"], "words": "这一批 1 项：未收到有效响应。"}])
        self.book("岛屿志", "document.querySelector('[data-key=batches]')")
        self.assertIn("这一批已过期", self.block("batches"))
        self.assertEqual(self.page.run("[...document.querySelectorAll('[data-key=unknown] .item')].map((x) => x.dataset.k)"), ["item-at-9"])
        self.click("batch-now-xyb1")
        (asked,) = self.sent("batch_settle")
        self.assertEqual((asked["batch"], asked["token"], asked["choice"]), ("xyb1", "0123456789ab", "即时办理"))
        self.desk.asked.clear()
        self.click("batch-again-now-xyb2")
        self.asks("可能重复收费", "新增预留", "不会发送")
        self.assertEqual(self.sent("batch_settle"), [])
        self.agree()
        (asked,) = self.sent("batch_settle")
        self.assertEqual((asked["batch"], asked["choice"], asked["now"]), ("xyb2", "批准补发", True))
        self.assertEqual(self.page.troubles, [])


if __name__ == "__main__":
    unittest.main()
