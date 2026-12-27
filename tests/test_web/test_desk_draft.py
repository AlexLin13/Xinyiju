"""没签字的草稿：原样存、按版本写、各书各阶段不串；坏文件不当空的；签字只认现在这一版。不起命令、不发请求。"""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import connections, desk_draft, storage, workbench
from xinyiju.storage import BookStore

A_BOOK = {"pages": "9-104", "trial_pages": "30-31", "notes": False, "guide": True, "title": "柏林样书", "cap": "1.5M"}


class DraftCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("draft_")
        self.addCleanup(rmtree_safe, self.root)
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        home.start()
        self.addCleanup(home.stop)
        self.desk = self.bench("甲架")
        self.started: list = []

    def bench(self, shelf: str, seal: str = hashlib.sha256(b"%PDF-mine").hexdigest(), picked: str = "p1") -> workbench.Desk:
        (self.root / shelf).mkdir(exist_ok=True)
        desk = workbench.Desk(workbench.Shelf(self.root / shelf))
        desk.picked = {"id": picked, "paths": [Path("x.pdf")], "name": "同名.pdf", "pages": 112, "seal": [seal]}
        return desk

    def look(self, desk=None, **more) -> dict:
        desk = desk or self.desk
        return desk.ask({"what": "draft", "stage": "opening", "pdf": desk.picked["id"], **more})

    def save(self, rev: int, fields: dict, desk=None, **more) -> dict:
        desk = desk or self.desk
        return desk.do({"action": "save_draft", "stage": "opening", "pdf": desk.picked["id"], "rev": rev, "fields": fields, **more})

    def no(self, words: str, work, *args, **more) -> workbench.Refused:
        with self.assertRaisesRegex(workbench.Refused, words) as caught:
            work(*args, **more)
        return caught.exception

    def file(self) -> Path:
        (found,) = (p for p in (self.root / "设置" / desk_draft.FOLDER).glob("*.json") if "读不出" not in p.name)
        return found


class TestKept(DraftCase):
    def test_every_way_of_being_empty_is_told_apart(self) -> None:
        self.assertEqual({k: self.look()[k] for k in ("rev", "saved_at", "fields", "stale", "carried")}, {"rev": 0, "saved_at": None, "fields": None, "stale": [], "carried": None})
        got = self.save(0, {**A_BOOK, "folder": "", "money_on": False, "money_cap": "0", "at_once": "99", "cap": "八十万"})
        self.assertEqual(got["rev"], 1)
        self.assertEqual(set(got["bad"]), {"money_cap", "at_once", "cap"})
        seen = self.look()
        self.assertEqual(seen["saved_at"], got["saved_at"])
        fields = seen["fields"]
        self.assertEqual((fields["pages"]["value"], fields["pages"]["raw"]), (list(range(9, 105)), "9-104"))
        self.assertEqual(fields["notes"], {"raw": False, "value": False, "bad": ""})
        self.assertEqual(fields["folder"], {"raw": "", "value": None, "bad": ""})
        self.assertEqual((fields["cap"]["raw"], fields["cap"]["value"]), ("八十万", None))
        self.assertIn("大于零", fields["money_cap"]["bad"])
        self.assertNotIn("gaps", fields)
        self.save(1, {"pages": "9-", "cap": "80万", "money_cap": "1,000"})
        fields = self.look()["fields"]
        self.assertEqual((fields["pages"]["raw"], fields["pages"]["value"]), ("9-", None))
        self.assertEqual((fields["cap"]["value"], fields["money_cap"]["value"]), (800_000, None))
        self.assertIn("不带逗号", fields["money_cap"]["bad"])  # 单子也不认，两处一个判法
        self.assertEqual(self.save(2, {"money_cap": "30.50"})["bad"], {})

    def test_only_the_listed_fields_and_never_a_key(self) -> None:
        for name in ("token", "key", "confirm", "agreed", "reissue", "hold", "api_key"):
            self.no("不收", self.save, 0, {**A_BOOK, name: "x"})
        self.no("像是一个 API 密钥", self.save, 0, {"title": "sk" + "-NOTREALabcdefghij0123456789"})
        for bad in ({"notes": "false"}, {"pages": 9}, {"plan": {"default": "a/b", "key": "x"}}, {"choices": {"U0001": "是"}}, {"caps": {"定名": 3}}, {}):
            self.no("样子不对", self.save, 0, bad)
        self.assertFalse((self.root / "设置" / desk_draft.FOLDER).exists())

    def test_an_older_window_does_not_cover_a_newer_one(self) -> None:
        self.save(0, A_BOOK)
        self.save(1, {**A_BOOK, "pages": "9-100"})
        why = self.no("另一个窗口", self.save, 1, {**A_BOOK, "pages": "1-3"})
        self.assertEqual((why.status, why.more["theirs"]["rev"], why.more["theirs"]["fields"]["pages"]["raw"]), (409, 2, "9-100"))
        self.no("另一个窗口", self.desk.do, {"action": "drop_draft", "stage": "opening", "pdf": "p1", "rev": 1})
        self.assertEqual(self.desk.do({"action": "drop_draft", "stage": "opening", "pdf": "p1", "rev": 2})["rev"], 3)
        self.assertIsNone(self.look()["fields"])
        self.no("另一个窗口", self.save, 0, A_BOOK)  # 恢复默认以后号照样往上走，旧窗口不会碰巧对上

    def test_kept_by_shelf_content_and_stage_not_by_name(self) -> None:
        self.save(0, A_BOOK)
        for other in (self.bench("乙架"), self.bench("甲架", seal="bb" * 32)):
            self.assertIsNone(self.look(other)["fields"])
        self.assertIsNone(self.look(stage="deal")["fields"])
        again = self.bench("甲架", picked="p9")  # 换过书架再回来、重开程序：点选号变了，内容没变
        self.assertEqual(self.look(again)["fields"]["pages"]["raw"], "9-104")

    def test_two_ways_of_reading_one_file_keep_two_drafts(self) -> None:
        """同一份 TXT 换一种编码读，是另一份草稿：互不带过去，换回来还在。只有一种读法的，先前存的照样认得。"""
        def read_as(encoding: str, other: bool = True) -> workbench.Desk:
            desk = self.bench("甲架")
            desk.picked |= {"encoding": encoding, "other_reading": other}
            return desk

        self.save(0, {**A_BOOK, "pages": "1-9"}, read_as("utf-8"))
        self.assertIsNone(self.look(read_as("gb18030"))["fields"])
        self.save(0, {**A_BOOK, "pages": "2-3"}, read_as("gb18030"))
        self.assertEqual([self.look(read_as(e))["fields"]["pages"]["raw"] for e in ("utf-8", "gb18030")], ["1-9", "2-3"])
        self.save(0, {**A_BOOK, "pages": "4-5"})
        self.assertEqual(self.look(read_as("utf-8", other=False))["fields"]["pages"]["raw"], "4-5")

    def test_a_broken_file_is_said_and_left_alone(self) -> None:
        self.save(0, A_BOOK)
        for text in ('{"format": 1, "stages": {"opening"', '{"format": 9, "stages": {}}', '{"format": 1, "stages": {"opening": {"rev": 1, "fields": {"token": {"raw": "x", "seen": {}}}}}}'):
            self.file().write_text(text, encoding="utf-8")
            why = self.no("读不出来", self.look)
            self.assertTrue(why.more["broken"])
            self.no("读不出来", self.save, 1, A_BOOK)
            self.assertEqual(self.file().read_text(encoding="utf-8"), text)
        folder = self.file().parent
        kept = self.desk.do({"action": "drop_draft", "stage": "opening", "pdf": "p1", "broken": True})["kept"]
        self.assertEqual((folder / kept).read_text(encoding="utf-8"), text)  # 挪开，不删
        self.assertEqual(self.look()["rev"], 0)

    def test_a_failed_write_keeps_the_last_good_one(self) -> None:
        self.save(0, A_BOOK)
        with mock.patch.object(storage.os, "replace", side_effect=OSError(28, "盘满了")):
            self.no("没有存下来", self.save, 1, {**A_BOOK, "pages": "1-3"})
        self.assertEqual((self.look()["rev"], self.look()["fields"]["pages"]["raw"]), (1, "9-104"))
        self.assertEqual(self.save(1, {**A_BOOK, "pages": "1-3"})["rev"], 2)

    def test_a_broken_one_left_from_before_the_shelf_can_be_set_aside(self) -> None:
        """先收进书房带过来的那一份坏了：说读不出，点了挪得开，挪开以后照样能存。"""
        folder = self.desk.shelf.root / "收着的"
        spot = desk_draft._Spot(self.root / "设置" / desk_draft.FOLDER / "own.json", "s", shelf=self.desk.shelf.root, folder=folder)
        left = desk_draft._waiting(spot.shelf, folder.name)
        left.parent.mkdir(parents=True)
        left.write_text("{", encoding="utf-8")
        with mock.patch.object(desk_draft, "_spot", lambda *_: spot):
            self.assertTrue(self.no("读不出来", self.look).more["broken"])
            kept = self.desk.do({"action": "drop_draft", "stage": "opening", "broken": True})["kept"]
            self.assertEqual((left.parent / kept).read_text(encoding="utf-8"), "{")
            self.assertEqual((self.look()["rev"], self.save(0, A_BOOK)["rev"]), (0, 1))

    def test_a_changed_service_waits_for_the_reader(self) -> None:
        cid = connections.save("甲", "openai", "https://one.test/v1", [{"name": "m", "sees_images": True}])
        plan = {"default": f"{cid}/m", "processes": {}, "second": ""}
        self.save(0, {**A_BOOK, "plan": plan})
        connections.set_rates(f"{cid}/m", {"input": "4"})
        self.assertEqual(self.look()["stale"], [])  # 价变了不算草稿失效，单子的码自己会变
        connections.save("甲", "openai", "https://one.test/v1", [{"name": "m", "sees_images": True, "context_tokens": 9000}], cid)
        self.assertEqual([x["field"] for x in self.look()["stale"]], ["plan"])
        self.save(1, {**A_BOOK, "plan": plan, "pages": "9-90"})  # 改别的，不算确认过这一格
        self.assertEqual([x["field"] for x in self.look()["stale"]], ["plan"])
        self.assertEqual(self.save(2, {**A_BOOK, "plan": plan, "pages": "9-90"}, confirm=["plan"])["stale"], [])
        self.save(3, {**A_BOOK, "plan": plan}, unsure=["plan"])  # 两个窗口里选了这一边，可它本来就等着重新确认：提醒不许跟着没了
        self.save(4, {**A_BOOK, "plan": plan, "pages": "9-80"})
        self.assertIn("还没有重新确认", self.look()["stale"][0]["words"])
        self.assertEqual(self.save(5, {**A_BOOK, "plan": plan}, confirm=["plan"])["stale"], [])
        connections.remove(cid)
        self.assertIn("不在本机的连接里", self.look()["stale"][0]["words"])
        self.assertEqual(self.look()["fields"]["plan"]["raw"], plan)  # 原来选的照样摆着，不悄悄换成默认


class TestTheNextSheet(DraftCase):
    def view(self, stage: str, token: str) -> dict:
        """书里记着的委托是 token 这一张时，stage 那张单子的草稿看起来怎样。"""
        seen = {"source": "s", "step": "1/None"}
        deal = {"rev": 3, "saved_at": 1.0, "signed": {"rev": 3, "token": "aaaaaaaaaaaa"}, "fields": {
            k: {"raw": v, "seen": seen} for k, v in {"pages": "9-104", "notes": False, "guide": True, "title": "柏林样书", "caps": {"成书": "", "定名": "2M"}}.items()}}
        spot = desk_draft._Spot(self.root / "x.json", "s", "1/None", pages=112, signed=frozenset({token}))
        return desk_draft._view(spot, stage, {"stages": {"deal": deal}})

    def test_signed_choices_go_on_and_the_rest_does_not(self) -> None:
        """签成了：这一版用掉，注和导读接着摆到报价上；没签成：草稿还在，报价照自己的默认。"""
        self.assertIsNone(self.view("deal", "aaaaaaaaaaaa")["fields"])
        self.assertEqual({k: x["raw"] for k, x in self.view("quote", "aaaaaaaaaaaa")["carried"]["fields"].items()}, {"notes": False, "guide": True})
        self.assertEqual(self.view("deal", "bbbbbbbbbbbb")["fields"]["pages"]["raw"], "9-104")
        self.assertIsNone(self.view("quote", "bbbbbbbbbbbb")["carried"])


class TestSigning(DraftCase):
    def sign(self, **more) -> None:
        ask = {"sheet": "opening", "pdf": "p1", "token": "0123456789ab", "folder": "新书", "pages": "9-104", "trial_pages": "30-31", "title": "柏林样书", "notes": False, "guide": True, "cap": "1500000", **more}
        desk_draft.signing(self.desk, None, ask, lambda: self.started.append(ask))

    def test_only_this_very_draft(self) -> None:
        self.sign()  # 命令、没改过一格的：没有草稿可核
        self.sign(draft_rev=0)
        self.save(0, {**A_BOOK, "folder": "新书"})
        self.no("在别处改过", self.sign)
        self.no("在别处改过", self.sign, draft_rev=0)
        for more, name in (({"pages": "1-112"}, "办哪些页"), ({"notes": True}, "AI 注"), ({"title": ""}, "中文书名"), ({"cap": "1500001"}, "累计上限"), ({"money": {"on": True, "cap": "30"}}, "金额上限、金额保护")):
            self.no(f"和保存的草稿不同：{name}。", self.sign, draft_rev=1, **more)
        self.assertEqual(len(self.started), 2)
        self.sign(draft_rev=1)
        self.assertEqual(len(self.started), 3)
        self.assertEqual(self.look()["fields"]["pages"]["raw"], "9-104")  # 命令没有办成，填的都还在
        self.put_book("新书")
        self.assertIsNone(self.look()["fields"])  # 书开成了，这一版才算用掉
        self.save(1, {**A_BOOK, "pages": "1-5"})
        self.assertEqual(self.look()["fields"]["pages"]["raw"], "1-5")

    def test_the_cache_choice_is_part_of_what_is_signed(self) -> None:
        """用不用缓存跟着草稿存、取；草稿写着用、签的是不用或者没提，都要拦下。"""
        plan = {"default": "a/b", "processes": {}, "second": "", "cache": "on"}
        self.save(0, {**A_BOOK, "folder": "新书", "plan": plan})
        field = self.look()["fields"]["plan"]
        self.assertEqual((field["raw"], field["value"]["cache"], field["bad"]), (plan, "on", ""))
        for other in ({**plan, "cache": "off"}, {k: v for k, v in plan.items() if k != "cache"}):
            self.no("和保存的草稿不同：服务和模型。", self.sign, draft_rev=1, plan=other)
        self.assertEqual(self.started, [])
        self.sign(draft_rev=1, plan=plan)
        self.assertEqual(len(self.started), 1)
        self.no("用不用缓存写得不对", self.save, 1, {"plan": {**plan, "cache": "yes"}})

    def put_book(self, name: str, data: bytes = b"%PDF-mine") -> None:
        store = BookStore.create_book(self.desk.shelf.root / name, book_id="b1", title=name, selected_connector_name="fake_front", selected_model="fake-m1", budget_limit_micros=1)
        store.add_original("orig_pdf", "book.pdf", data)
        store.close()

    def test_a_refused_signature_leaves_the_draft_as_it_was(self) -> None:
        """放处撞上书架上本来就有的书：办的那一头拒了，草稿一格不少，同一版还照样逐项核；那本书哪怕是同一份原件，也不算签成的。"""
        self.put_book("旧书")
        self.save(0, {**A_BOOK, "folder": "旧书"})
        with self.assertRaisesRegex(ValueError, "已经有"), mock.patch.object(self, "started", mock.Mock(append=mock.Mock(side_effect=ValueError("书架上已经有“旧书”")))):
            self.sign(draft_rev=1, folder="旧书")
        self.assertEqual((self.look()["rev"], self.look()["fields"]["pages"]["raw"]), (1, "9-104"))
        self.no("和保存的草稿不同：办哪些页", self.sign, draft_rev=1, folder="旧书", pages="1-3")
        self.sign(draft_rev=1, folder="旧书")  # 命令起了、没有办成：记号在，那本旧书照样不算
        self.assertEqual(self.look()["fields"]["pages"]["raw"], "9-104")

    def test_nothing_unreadable_is_signed(self) -> None:
        self.save(0, {**A_BOOK, "folder": "新书", "pages": "9-"})
        self.no("和保存的草稿不同", self.sign, draft_rev=1, pages="9-")
        self.save(1, {**A_BOOK, "folder": "新书", "money_on": False, "money_cap": "乱写"})
        self.sign(draft_rev=2, money={"on": False, "cap": ""})  # 没开金额保护，格子里剩的不算
        with mock.patch.object(storage.os, "replace", side_effect=OSError(28, "盘满了")):
            self.no("没有存下来", self.sign, draft_rev=2, money={"on": False, "cap": ""})
        self.file().write_text(json.dumps({"format": 1, "stages": []}), encoding="utf-8")
        self.no("读不出来", self.sign, draft_rev=2)
        self.assertEqual(len(self.started), 1)


if __name__ == "__main__":
    unittest.main()
