"""离线样书办一遍，每道工序发几件、带多少材料、多少字，不许多于记下的数。用假连接，不花钱。

上限在旁边的 sample_limits.json，数是照现行程序量的。确实该改的（改了办法、多了工序），在仓库根重量一遍：
    python -m tests.test_repo_checks.test_sample_limits --量
量出来的和原来的比一比（git diff），说得清为什么多了再提交。只减不增的不用重量。

三个数：件＝发了几次；材料＝随件带的单位、材料条目和图的个数；字＝发出去的文字长度（给 1% 的零头）。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Iterable

from tests import d_book_scripts as d_scripts
from tests import e_book_runs as runs
from tests import e_book_scripts as e_scripts
from tests.helpers import cache_page_rendering, make_temp_dir, own_settings, rmtree_safe
from tests.n_books import FIVE, HARBOUR, NoteBook
from tests.offline_service import take_apart
from tests.test_integration import test_six_pages as six_book
from xinyiju import d_phase
from xinyiju.connector import FakeConnector

LIMITS = Path(__file__).with_name("sample_limits.json")
MEASURING = False


def _size(value: Any) -> int:
    return len(value) if isinstance(value, (list, dict)) else int(bool(value))


def _add(table: dict, process: str, units: list, materials: dict, images: int, text: str) -> None:
    row = table.setdefault(process, {"件": 0, "材料": 0, "字": 0})
    row["件"] += 1
    row["材料"] += len(units) + sum(map(_size, materials.values())) + images
    row["字"] += len(text)


def tally(requests: Iterable[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """假连接实收的请求，按工序合计。"""
    table: dict[str, dict[str, int]] = {}
    for received in requests:
        sent = received["request_payload"]
        units, context = sent.get("units") or [], sent.get("step_context") or {}
        said = [units, context, sent.get("format_instructions"), sent.get("feedback")]
        _add(table, sent["process_name"], units, context, 0, json.dumps(said, ensure_ascii=False, sort_keys=True))
    return table


def tally_wire(wire: Any) -> dict[str, dict[str, int]]:
    """经真报文写法发出去的，从报文里拆出来合计。"""
    table: dict[str, dict[str, int]] = {}
    for sent in wire.sent:
        got = take_apart(sent["path"], json.loads(sent["body"]))
        _add(table, got["called"], got["units"], got["materials"], len(got["images"]), got["system"] + got["text"])
    return table


def over(measured: dict, limit: dict) -> list[str]:
    """超了的逐条说：哪道工序、哪个数、超多少。记下的数里没有的工序，上限是 0。"""
    out = []
    for process, row in sorted(measured.items()):
        for what, got in row.items():
            most = limit.get(process, {}).get(what, 0)
            if got > (most + most // 100 if what == "字" else most):
                out.append(f"{process} 的{what}：现在 {got}，上限 {most}，多了 {got - most}")
    return out


class TestSampleBooks(NoteBook):
    """每本一条。量的时候只记数不比。"""

    def check(self, name: str, measured: dict) -> None:
        self.assertTrue(measured, "一件也没量到")
        kept = json.loads(LIMITS.read_text(encoding="utf-8")) if LIMITS.is_file() else {}
        if MEASURING:
            LIMITS.write_text(json.dumps({**kept, name: measured}, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                              encoding="utf-8", newline="\n")
            return
        self.assertIn(name, kept, f"“{name}”的上限还没量过：在仓库根跑 python -m tests.test_repo_checks.test_sample_limits --量")
        self.assertEqual(over(measured, kept[name]), [], f"“{name}”比记下的上限费")

    def whole(self, sample: str) -> None:
        """委托、试读、读页、定名、翻译、注释导读、出网页。"""
        own_settings(self)
        self.open_noted(sample)
        self.assertTrue(self.annotate())
        self.publish()
        self.check(sample, tally(self.fake.get_received_requests()))

    def test_harbour_from_commission_to_the_web(self) -> None:
        self.whole(HARBOUR)

    def test_five_pages_from_commission_to_the_web(self) -> None:
        self.whole(FIVE)


class TestDefaultChain(unittest.TestCase):
    """真页图的那条默认链路，单独放：上面几本用的是省事的小图和小放大图。"""

    def test_five_pages_default_chain(self) -> None:
        own_settings(self)
        cache_page_rendering(self)
        tmp = make_temp_dir("limit_")
        self.addCleanup(rmtree_safe, tmp)
        book, ledger = tmp / "book", tmp / "ledger.sqlite3"
        e_scripts.create_five_page_book(book, strong=False).close()
        fake = FakeConnector("fake_main", ledger_db_path=ledger)
        fake.enqueue(*d_scripts.happy_steps(False), *e_scripts.happy_steps())
        fake.close()
        runs.run_whole_book(book, ledger, new=True)
        TestSampleBooks.check(self, "薄线五页默认链路", tally(runs.received(ledger)))


class TestSixPagesOnTheWire(six_book.SixPages):
    def test_six_pages_read_through_a_real_wire_format(self) -> None:
        own_settings(self)
        auditor = self.open_six("anthropic")
        self.read(d_phase.TRIAL, ["p1", "p2"])
        self.read(d_phase.FORMAL, six_book.six.PAGES)
        TestSampleBooks.check(self, "六页小册子读页", tally_wire(auditor.wire))


class TestTheLimitItself(unittest.TestCase):
    """多发一件、多带一份材料，都要超。"""

    def test_one_more_request_or_material_is_over(self) -> None:
        def sent(**context: Any) -> dict:
            return {"request_payload": {"process_name": "translate", "units": [{"unit_id": "U1"}], "step_context": context}}

        base = [sent(page_images=["page_img_p1"])]
        limit = tally(base)
        self.assertEqual(over(tally(base), limit), [])
        self.assertIn("translate 的件：现在 2，上限 1，多了 1", over(tally(base * 2), limit))
        for more in (sent(page_images=["page_img_p1", "page_img_p2"]), sent(page_images=["page_img_p1"], style="x")):
            self.assertTrue(any(x.startswith("translate 的材料") for x in over(tally([more]), limit)))
        self.assertTrue(over(tally(base), {}))


if __name__ == "__main__":
    if "--量" in sys.argv:
        sys.argv.remove("--量")
        MEASURING = True
        LIMITS.unlink(missing_ok=True)
    unittest.main()
