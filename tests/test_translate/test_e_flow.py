"""从交出的底本办到译文落定：派得对、次数、落笔、办不成、同版、责任线、疑问号、断了再开。次数一律看假连接实收。"""

from __future__ import annotations

import copy
import json
import time
import unittest
from dataclasses import replace
from unittest import mock

from tests import e_book_scripts as b
from tests.d_book_scripts import decisions, open_dispatcher
from tests.d_expected import expected_texts
from tests.e_seeded_book import open_small_book
from tests.helpers import REPO_ROOT, cache_page_rendering, make_temp_dir, plain_segment, rmtree_safe
from xinyiju import e_apply, e_flow, e_state
from xinyiju.config import DEFAULT_PAGE_IMAGE_CONFIG as CONFIG
from xinyiju.d_deliver import read_snapshot
from xinyiju.e_apply import records_of
from xinyiju.e_flow import MaterialError, translate_book
from xinyiju.e_state import DraftChanged, FactsBroken, NotSettled, check_same_draft, missing_items, segment_states
from xinyiju.registry import WorkUnit
from xinyiju.storage import BookStore

SMALL = REPO_ROOT / "tests" / "fixtures" / "work_order_e" / "small_book"
FINAL = b.EXPECTED["final_text"]
# 外发请求里各层只许出现这些键
PAYLOAD_KEYS = {
    "translate": {"source_text", "role", "note_no", "belongs_to"},
    "copyedit": {"source_text", "translation", "role", "note_no"},
    "translation_review": {"segment_id", "issue", "quote"},
}
RETRANSLATE_KEYS = PAYLOAD_KEYS["translate"] | {"previous_translation", "retranslate_doubts", "retranslation_note"}


class Broken(Exception):
    """钩子抛出，模拟断在这里。"""


def break_at(point: str):
    def hook(name: str) -> None:
        if name == point:
            raise Broken(name)
    return hook


def adopted_texts(store) -> dict[str, str]:
    return {k: r.content["translation"] for k, r in store.list_adopted_artifacts(artifact_kind="translation").items()}


def outcome(store, fake) -> dict:
    """断没断过都应当一样的那些事实。"""
    versions = {sid: [(r.version_no, r.content) for r in store.list_artifact_versions(sid, artifact_kind="translation")]
                for sid in adopted_texts(store)}
    records = sorted((json.dumps({k: v for k, v in r.items() if not k.endswith("version_id")}, ensure_ascii=False, sort_keys=True),
                      r["after_version_id"] is None)
                     for order in ("tv1_U0001", "tv1_U0019", "tv2_U0019", "tv2_U0001") for r in records_of(store, order))
    requests = [(r["order_id"], [u["unit_id"] for u in r["sent_units"]], r["step_context"]) for r in b.e_requests(fake)]
    return {"versions": versions, "adopted": adopted_texts(store), "records": records, "requests": requests}


def order_exists(store, order_id: str) -> bool:
    return store.conn.execute("SELECT 1 FROM work_orders WHERE order_id = ?", (order_id,)).fetchone() is not None


class FivePageCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.fake, self.disp = b.open_five_pages(self)
        self.snapshot = read_snapshot(self.store)

    def go(self, **kwargs):
        return translate_book(self.store, self.disp, snapshot=self.snapshot, **kwargs)

    def count(self) -> int:
        return len(b.e_requests(self.fake))

    def reopen(self) -> None:
        self.disp.close()
        self.store.close()
        self.store = BookStore.open_book(self.store.book_dir)
        self.addCleanup(self.store.close)
        self.disp = b.reopened_dispatcher(self.store, self.fake)
        self.addCleanup(self.disp.close)


class TestHappy(FivePageCase):
    def test_thirteen_requests_versions_and_materials(self) -> None:
        states = b.translate_five_pages(self, self.store, self.fake, self.disp, self.snapshot)
        self.assertEqual({s: (x.state, x.reasons) for s, x in states.items()}, {s: ("译成", ()) for s in FINAL})
        self.assertEqual({s: len(x.versions) for s, x in states.items()}, b.EXPECTED["versions"])
        self.assertEqual(sum(len(x.versions) for x in states.values()), 25)
        self.assertEqual(adopted_texts(self.store), FINAL)
        self.assertEqual({s: self.store.get_artifact_by_version_id(x.translation_version_id).content["translation"]
                          for s, x in states.items()}, FINAL)
        requests = {r["order_id"]: r for r in b.e_requests(self.fake)}
        self.assert_first_translation(requests)
        self.assert_nothing_internal(requests)
        self.assert_doubts(requests)
        self.assert_traceable(states)
        # 再进来一次，什么都不再派，交回同一份
        self.assertEqual(self.go(), states)
        self.reopen()
        self.assertEqual(self.go(), states)
        self.assertEqual(self.count(), 13)

    def test_a_look_reads_the_doubts_once_and_an_order_lists_only_its_own(self) -> None:
        """大书办得动靠这两样：重算一次，校对汇总全书只读一遍；每张单的依据只记真给它看了的，不抄全书清单。"""
        b.translate_five_pages(self, self.store, self.fake, self.disp, self.snapshot)
        e_state._settled.clear()  # 同一进程里算过的会直接用，这里要看真算一次读几遍
        real, reads = BookStore.list_adopted_artifacts, []

        def counted(store, **kwargs):
            reads.append(kwargs["artifact_kind"])
            return real(store, **kwargs)

        with mock.patch.object(BookStore, "list_adopted_artifacts", counted):
            segment_states(self.store, self.snapshot)
        self.assertEqual(reads.count("copyedit_doubts"), 1)
        order = self.disp.get_work_order("ce_U0001")
        shown = set(b.BATCHES["U0001"]) | {m["segment_id"] for k in ("prev_context", "next_context") for m in order["step_materials"]["step1"][k]}
        listed = order["basis_versions"]["adopted_artifacts"]
        self.assertEqual({x["artifact_id"] for x in listed if x["artifact_kind"] == "segment"}, shown)
        self.assertEqual({x["artifact_id"] for x in listed if x["artifact_kind"] == "translation"}, shown)
        self.assertEqual({x["artifact_kind"] for x in listed}, {"segment", "translation", "translation_basis"})

    def assert_first_translation(self, requests) -> None:
        texts = dict(zip(FINAL, expected_texts()))  # 标准答案里的文字，用来认前后文是哪一段
        source = {s["segment_id"]: s["text"] for s in self.snapshot["segments"]}
        self.assertEqual(source["U0002"], texts["U0002"])
        first = [r for r in requests.values() if r["order_id"].startswith("tl_")]
        self.assertEqual(len(first), 4)
        for batch in b.EXPECTED["batches"]:
            r = requests[f"tl_{batch['lead']}"]
            self.assertEqual([u["unit_id"] for u in r["sent_units"]], batch["segments"])
            self.assertEqual(r["step_context"], {
                "prev_context": [{"segment_id": s, "source_text": source[s]} for s in batch["prev_context"]],
                "next_context": [{"segment_id": s, "source_text": source[s]} for s in batch["next_context"]]})
            for unit in r["request_payload"]["units"]:
                self.assertEqual(set(unit["payload"]), PAYLOAD_KEYS["translate"])
                self.assertEqual(unit["payload"]["source_text"], source[unit["unit_id"]])
            self.assertNotIn("〔假译", json.dumps(r["request_payload"], ensure_ascii=False))
        self.assertEqual([m["segment_id"] for m in requests["rt_U0020"]["step_context"]["prev_context"]], ["U0019"])
        self.assertEqual([m["segment_id"] for m in requests["rt_U0020"]["step_context"]["next_context"]], ["U0022"])
        self.assertEqual(requests["ce2_U0019"]["step_context"], requests["tl_U0019"]["step_context"])

    def assert_nothing_internal(self, requests) -> None:
        for order_id, r in requests.items():
            with self.subTest(order_id):
                allowed = RETRANSLATE_KEYS if order_id == "rt_U0020" else PAYLOAD_KEYS[r["process_name"]]
                for unit in r["request_payload"]["units"]:
                    self.assertEqual(set(unit), {"unit_id", "payload"})
                    self.assertLessEqual(set(unit["payload"]), allowed)
                sent = json.dumps([r["request_payload"], r["step_context"]], ensure_ascii=False)
                for word in ("check_data", "version_id", "finding_id", "decision_id"):
                    self.assertNotIn(word, sent)

    def assert_doubts(self, requests) -> None:
        got = {u["unit_id"]: (u["payload"]["segment_id"], order_id)
               for order_id, r in requests.items() if order_id.startswith("tv") for u in r["request_payload"]["units"]}
        self.assertEqual(got, {q: (d["segment"], d["order"]) for q, d in b.EXPECTED["doubts"].items()})
        self.assertEqual(requests["rt_U0020"]["request_payload"]["units"][0]["payload"]["retranslate_doubts"],
                         [{"doubt_id": "Q10", **b.WORDS["u0020"]["doubt"]}])
        self.assertEqual(requests["rt_U0020"]["request_payload"]["units"][0]["payload"]["previous_translation"],
                         b.INITIAL["U0020"])
        shown = requests["tv2_U0019"]["step_context"]["segments"]
        self.assertEqual([(m["segment_id"], m["translation"]) for m in shown],
                         [("U0020", b.WORDS["u0020"]["retranslation"])])

    def assert_traceable(self, states) -> None:
        """从复看结论查到旧译、新译、落笔记录。"""
        want = {"Q8": ("tv1_U0001", "U0001", "已落", 0, 1), "Q9": ("tv1_U0001", "U0003", "维持", 0, None),
                "Q10": ("tv1_U0019", "U0020", "要求重译", 0, None), "Q11": ("tv2_U0019", "U0020", "已落", 1, 2)}
        for decision in self.store.list_adopted_artifacts(artifact_kind="translation_review").values():
            (q,) = decision.content["doubt_ids"]
            order_id, sid, status, before, after = want.pop(q)
            (record,) = [r for r in records_of(self.store, order_id) if r["decision_version_id"] == decision.version_id]
            versions = states[sid].versions
            self.assertEqual(
                (decision.source_order_id, record["decision_id"], record["segment_id"], record["status"],
                 record["before_version_id"], record["after_version_id"]),
                (order_id, decision.artifact_id, sid, status, versions[before], None if after is None else versions[after]))
        self.assertEqual(want, {})


class TestWithReading(unittest.TestCase):
    def test_35_requests_and_37_with_the_stronger_model(self) -> None:
        cache_page_rendering(self)
        for strong, total in ((False, 35), (True, 37)):
            with self.subTest(strong=strong):
                root = make_temp_dir("efull_")
                self.addCleanup(rmtree_safe, root)
                store = b.create_five_page_book(root / "book", strong=strong)
                fake, disp = open_dispatcher(store)
                for resource in (store, fake, disp):
                    self.addCleanup(resource.close)
                snapshot = b.read_five_pages(store, fake, disp, strong=strong)
                b.translate_five_pages(self, store, fake, disp, snapshot)
                self.assertEqual(fake.count_received_requests(), total)
                self.assertEqual(adopted_texts(store), FINAL)


class TestSmallBook(unittest.TestCase):
    def test_sheets_follow_the_draft(self) -> None:
        cache_page_rendering(self)
        store, fake, disp = open_small_book(self)
        snapshot = read_snapshot(store)
        words = json.loads((SMALL / "translations.json").read_text(encoding="utf-8"))["initial"]
        want = json.loads((SMALL / "expected.json").read_text(encoding="utf-8"))
        sheets = want["batches_2"]["sheets"]
        fake.enqueue(*b.steps({f"tl_{x['lead']}": [b.translated({s: words[s] for s in x["segments"]})] for x in sheets}))
        fake.enqueue(*b.steps({f"ce_{x['lead']}": [b.doubts()] for x in sheets}))
        states = translate_book(store, disp, snapshot=snapshot)
        requests = b.e_requests(fake)
        got = {r["order_id"]: ([u["unit_id"] for u in r["sent_units"]],
                               [m["segment_id"] for m in r["step_context"]["prev_context"]],
                               [m["segment_id"] for m in r["step_context"]["next_context"]])
               for r in requests if r["process_name"] == "translate"}
        self.assertEqual(got, {f"tl_{x['lead']}": (x["segments"], x["prev_context"], x["next_context"]) for x in sheets})
        self.assertEqual(len(requests), 12)
        self.assertEqual({s: x.state for s, x in states.items()}, {**{s: "译成" for s in words}, "U0012": "无文字"})
        self.assertEqual(adopted_texts(store), words)
        missing = missing_items(store, snapshot, states)
        self.assertEqual([x["pages"] for x in missing["没抄出来"]], [[n] for n in want["pending_pages"]])
        self.assertEqual([x["pages"] for x in missing["没对校"]],
                         [[n] for n in want["pending_pages"]] + want["unchecked_boundaries"])
        self.assertEqual((missing["没译成"], missing["没校完"]), ([], []))


class TestFailures(FivePageCase):
    """五页主例上七种办不成。没提到的段都应当照样译成。"""

    def check(self, name: str, count: int, changed: dict[str, tuple[str, str]]):
        self.fake.enqueue(*b.happy_steps(**b.failing_answers()[name]))
        states = self.go()
        self.assertEqual(self.count(), count)
        got = {s: x for s, x in states.items() if x.state != "译成"}
        self.assertEqual({s: x.state for s, x in got.items()}, {s: state for s, (state, _) in changed.items()})
        for sid, (_, reason) in changed.items():
            self.assertIn(reason, "；".join(got[sid].reasons))
        # 办完就是办完：再进来不再发
        self.assertEqual(self.go(), states)
        self.assertEqual(self.count(), count)
        items = missing_items(self.store, self.snapshot, states)
        self.assertEqual({x["segment_id"] for k in ("没译成", "没校完") for x in items[k]}, set(changed))
        return states

    def test_one_segment_never_passes(self) -> None:
        states = self.check("一段始终不合格", 14, {"U0006": ("没译成", "翻译没有办成")})
        self.assertEqual((states["U0006"].translation_version_id, states["U0006"].versions), (None, ()))
        sent = {r["order_id"]: r for r in b.e_requests(self.fake)}
        self.assertEqual([u["unit_id"] for u in sent["ce_U0001"]["sent_units"]], b.BATCHES["U0001"][:-1])

    def test_copyedit_fails_but_its_good_doubt_is_reviewed(self) -> None:
        # 校对四次（头一次、再派、拆成两份）都没办成，U0001 的那条疑问照样送复看、照样落笔
        states = self.check("校对没办成", 16, {s: ("没校完", "校对没有办成") for s in b.BATCHES["U0001"]})
        self.assertEqual(adopted_texts(self.store), FINAL)
        self.assertEqual(len(states["U0001"].versions), 2)

    def test_review_leaves_out_a_doubt(self) -> None:
        self.check("复看漏了一个疑问号", 14, {"U0003": ("没校完", "没有交回")})
        self.assertEqual(adopted_texts(self.store), FINAL)

    def test_retranslation_fails(self) -> None:
        states = self.check("重译没办成", 12, {"U0020": ("没译成", "整段重译没有办成")})
        # 库里当前采用的还指着旧译，这一段却不能用它
        self.assertEqual(adopted_texts(self.store)["U0020"], b.INITIAL["U0020"])
        self.assertIsNone(states["U0020"].translation_version_id)

    def test_recheck_fails(self) -> None:
        self.check("补查没办成", 13, {"U0020": ("没校完", "补查没有办成")})
        self.assertEqual(adopted_texts(self.store)["U0020"], b.WORDS["u0020"]["retranslation"])

    def test_second_review_asks_again(self) -> None:
        states = self.check("第二次复看又要重译", 13, {"U0020": ("没译成", "复看仍要求重译")})
        self.assertEqual(len(states["U0020"].versions), 2)
        self.assertIsNone(states["U0020"].translation_version_id)
        self.assertEqual([r["status"] for r in records_of(self.store, "tv2_U0019")], ["复看仍要求重译"])

    def test_review_is_still_unsure(self) -> None:
        self.check("复看仍拿不准", 13, {"U0003": ("没校完", "拿不准")})
        self.assertEqual(adopted_texts(self.store), FINAL)


class TestNotSettled(FivePageCase):
    def assert_not_settled(self) -> None:
        with self.assertRaises(NotSettled):
            segment_states(self.store, self.snapshot)

    def finish(self) -> None:
        states = self.go()
        self.assertEqual({x.state for x in states.values()}, {"译成"})
        self.assertEqual(adopted_texts(self.store), FINAL)

    def test_stopped_book_sends_nothing_and_is_not_a_failure(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        self.assert_not_settled()
        self.disp.stop_book()
        self.assertIsNone(self.go())
        self.assertEqual(self.count(), 0)
        self.assert_not_settled()
        self.disp.resume_book()
        self.finish()
        b.assert_thirteen_requests(self, self.fake)

    def test_unknown_result_waits_then_goes_on(self) -> None:
        self.fake.enqueue(b.FakeScriptStep(match_order_id="tl_U0007", status="no_response"))
        self.fake.enqueue(*b.happy_steps())
        self.assertIsNone(self.go())
        self.assertEqual(self.count(), 4)  # 四张翻译都发了，一张不明；校对一张不派
        self.assertFalse(order_exists(self.store, "ce_U0001"))
        self.assert_not_settled()
        self.assertIsNone(self.go())
        self.assertEqual(self.count(), 4)
        self.disp.clock = lambda: time.time() + 60
        self.finish()
        self.assertEqual(self.count(), 14)

    def test_budget_stops_without_failure(self) -> None:
        with self.store.immediate_transaction() as conn:
            conn.execute("UPDATE book_meta SET budget_limit_micros = ?",
                         (self.store.recompute_summary()["committed_micros"] + 102_000,))
        self.fake.enqueue(*b.happy_steps())
        self.assertIsNone(self.go())
        self.assertEqual(self.count(), 3)
        self.assert_not_settled()
        self.disp.resume_book(increase_budget_to_micros=10_000_000)
        self.finish()
        self.assertEqual(self.count(), 13)

    def test_voided_order_counts_as_answered(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        with self.assertRaises(Broken):
            self.go(fault_hook=break_at("e_translated"))
        self.disp.stop_book()
        self.assertIsNone(self.go())
        self.disp.void_work_order("ce_U0021")
        self.disp.resume_book()
        states = self.go()
        self.assertEqual({s for s, x in states.items() if x.state != "译成"}, {"U0021"})
        self.assertEqual((states["U0021"].state, states["U0021"].reasons), ("没校完", ("校对没有办成",)))
        self.assertEqual(self.count(), 12)


class TestSameDraft(FivePageCase):
    def insert_in_front(self) -> None:
        """读页又在最前面插一段，别的段都不换版。"""
        order = self.store.get_adopted_artifact("book", artifact_kind="segment_order").content["segment_ids"]
        self.store.save_program_artifact(artifact_kind="segment", artifact_id="U0023",
                                         content=plain_segment("U0023", "A new line."))
        self.store.save_program_artifact(artifact_kind="segment_order", artifact_id="book",
                                         content={"segment_ids": ["U0023", *order]})

    def test_insertion_after_sealing_stops_everything(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        with self.assertRaises(Broken):
            self.go(fault_hook=break_at("e_translated"))
        self.assertEqual(self.count(), 4)
        self.insert_in_front()
        for _ in range(2):
            with self.assertRaisesRegex(DraftChanged, "全书次序.*第 1 个位置多了 U0023"):
                self.go()
            self.reopen()
        self.assertEqual(self.count(), 4)
        self.assertFalse(order_exists(self.store, "ce_U0001"))

    def test_insertion_with_orders_waiting_sends_none_of_them(self) -> None:
        self.disp.stop_book()
        self.assertIsNone(self.go())  # 四张单都开了，一张没发
        self.assertTrue(order_exists(self.store, "tl_U0021"))
        self.insert_in_front()
        self.disp.resume_book()
        with self.assertRaises(DraftChanged):
            self.go()
        self.assertEqual(self.count(), 0)

    def test_insertion_while_a_round_is_out_stops_the_next(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        real = e_flow.BookRunner.run_until_idle

        def run(runner, **kwargs):
            report = real(runner, **kwargs)
            if self.count() == 4 and not inserted:
                inserted.append(1)
                self.insert_in_front()
            return report

        inserted: list[int] = []
        with mock.patch.object(e_flow.BookRunner, "run_until_idle", run), self.assertRaises(DraftChanged):
            self.go()
        self.assertEqual(self.count(), 4)
        self.assertFalse(order_exists(self.store, "ce_U0001"))

    def test_obtained_draft_lacks_segments(self) -> None:
        for lost, page in (({"U0019", "U0020", "U0021", "U0022"}, 5), ({"U0021"}, 5), ({"U0017"}, 4)):
            with self.subTest(lost=lost):
                short = copy.deepcopy(self.snapshot)
                short["segments"] = [s for s in short["segments"] if s["segment_id"] not in lost]
                with self.assertRaisesRegex(DraftChanged, f"第 {page} 页"):
                    translate_book(self.store, self.disp, snapshot=short)
        self.assertEqual(self.count(), 0)
        self.assertIsNone(self.store.get_adopted_artifact("book", artifact_kind="translation_basis"))

    def test_obtained_draft_was_tampered(self) -> None:
        def swap(x):
            x["segments"][0], x["segments"][1] = x["segments"][1], x["segments"][0]

        changes = {
            "次序": swap,
            "第 1 页的段 U0002": lambda x: x["segments"][1].update(text="别的字"),
            "第 1 页的段 U0001": lambda x: x["segments"][0].update(version_no=9),
            "段重了": lambda x: x["segments"].append(x["segments"][0]),
            "第 5 页的页面记录": lambda x: x["page_progress"]["p5"].update(page_content_kind="空白"),
            "应办页单": lambda x: x["pages"].pop(),
            "应当用版本": lambda x: x.update(snapshot_version_id=1),
            "残缺": lambda x: x.pop("segments"),
            "gaps": lambda x: x["gaps"].pop(),
        }
        for said, change in changes.items():
            with self.subTest(said):
                bad = copy.deepcopy(self.snapshot)
                change(bad)
                with self.assertRaisesRegex(DraftChanged, said):
                    translate_book(self.store, self.disp, snapshot=bad)
        self.assertEqual(self.count(), 0)

    def test_no_snapshot_no_work(self) -> None:
        for nothing in (None, {}):
            self.assertIsNone(translate_book(self.store, self.disp, snapshot=nothing))
        self.assertEqual(self.count(), 0)
        self.assertFalse(order_exists(self.store, "tl_U0001"))
        with self.assertRaises(NotSettled):
            check_same_draft(self.store, CONFIG, recheck_pages=False)

    def test_bad_page_image_blocks_the_first_order(self) -> None:
        path = next(self.store.originals_dir.glob("page_img_p3*"))
        path.chmod(0o600)
        path.write_bytes(self.store.read_original_bytes("page_img_p2"))
        with self.assertRaisesRegex(Exception, "p3"):
            self.go()
        self.assertEqual(self.count(), 0)
        self.assertIsNone(self.store.get_adopted_artifact("book", artifact_kind="translation_basis"))


class TestMaterialsAreCheckedFirst(FivePageCase):
    """拟好的单被弄坏：开单前就拒绝，库里没有这张单，假连接没有多收；重开以后再派也一样，全部重考。

    翻译的几道工序都是一步办完，没有后补材料，“补料时重号”这条路不存在，所以不考。
    """

    ORDERS = {"翻译": "tl_U0001", "校对": "ce_U0001", "复看": "tv1_U0001", "重译": "rt_U0020",
              "补查": "ce2_U0019", "再复看": "tv2_U0019"}

    @staticmethod
    def tamperings(kind: str) -> dict:
        def first(change):
            return lambda sheet: change(sheet.units[0])

        def payload(**fields):
            return first(lambda u: u.payload.update(fields))

        def twice(sheet):
            sheet.units.append(sheet.units[0])

        def twice_with_other_text(sheet):
            first_unit = sheet.units[0]
            field = "issue" if kind in ("复看", "再复看") else "source_text"
            sheet.units.append(WorkUnit(first_unit.unit_id, {**first_unit.payload, field: "Another text."},
                                        check_data=dict(first_unit.check_data)))

        def renumber(sheet):
            u = sheet.units[0]
            sheet.units[0] = WorkUnit("Q1", u.payload, check_data=u.check_data)

        def context(name, **fields):
            def change(sheet):
                sheet.materials[name][0].update(fields)
            return change

        out = {"单位重号，同文": twice, "单位重号，不同文": twice_with_other_text, "夹带版本号": payload(segment_version_id=1),
               "夹带核对记号": first(lambda u: u.required_markers.update({"x": 1}))}
        if kind in ("翻译", "校对", "重译", "补查"):
            out |= {"role 不是字": payload(role=1), "note_no 不是字": payload(note_no=None),
                    "note_no 不是底本的": payload(note_no="9"), "原文不是底本的": payload(source_text="Forged."),
                    "原文版本不对": first(lambda u: u.check_data.update(segment_version_id=1))}
        if kind in ("翻译", "重译"):
            out |= {"归属夹对象": payload(belongs_to=[{"segment_id": "U0002", "version_id": 7}]),
                    "归属夹版本号": payload(belongs_to=[7]), "归属不在底本里": payload(belongs_to=["U9999"]),
                    "归属不是底本的": payload(belongs_to=["U0002"]),
                    "前后文夹带": context("next_context", version_id=3),
                    "前后文不是底本的": context("next_context", source_text="Forged."),
                    "少了前文": lambda sheet: sheet.materials.pop("prev_context")}
        if kind in ("校对", "补查"):
            out |= {"译文不是当前的": payload(translation="伪造")}
        if kind in ("复看", "再复看"):
            out |= {"quote 不是字": payload(quote=["x"]), "issue 不是字": payload(issue={"a": 1}),
                    "段不在底本里": payload(segment_id="U9999"),
                    "原文不是底本的": context("segments", source_text="Forged."),
                    "译文不是当前的": context("segments", translation="伪造"),
                    "段里夹带": context("segments", version_id=3),
                    "issue 不是校对交来的": payload(issue="不是校对提的"), "quote 不是校对交来的": payload(quote="别处"),
                    "少送一条": lambda sheet: sheet.units.pop(), "用了读页的号": renumber,
                    "疑问指着别的一条": first(lambda u: u.check_data.update(finding_id=999)),
                    "所看的译文版不对": first(lambda u: u.check_data.update(translation_version_id=1))}
        if kind == "重译":
            out |= {"疑问的 quote 不是字": first(lambda u: u.payload["retranslate_doubts"][0].update(quote=1)),
                    "疑问夹带": first(lambda u: u.payload["retranslate_doubts"][0].update(finding_id=1)),
                    "原译不是当前的": payload(previous_translation="伪造"),
                    "疑问原话改了": first(lambda u: u.payload["retranslate_doubts"][0].update(issue="别的话")),
                    "疑问号改了": first(lambda u: u.payload["retranslate_doubts"][0].update(doubt_id="Q9")),
                    "引了别的结论": first(lambda u: u.check_data.update(retranslate_decision_version_ids=[1]))}
        return out

    def test_every_kind_of_order(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        real = e_flow._Rounds.sheets
        # 走到这一轮以前，实收应当有几次
        before = {"翻译": 0, "校对": 4, "复看": 8, "重译": 10, "补查": 11, "再复看": 12}
        for kind, order_id in self.ORDERS.items():
            sent = before[kind]
            for when in ("首派", "重开后再派"):
                for name, change in self.tamperings(kind).items():
                    with self.subTest(kind=kind, when=when, name=name):
                        def tampered(rounds, step):
                            sheets = real(rounds, step)
                            if step.kind == kind:
                                change(sheets[0])
                            return sheets

                        with mock.patch.object(e_flow._Rounds, "sheets", tampered):
                            with self.assertRaisesRegex(MaterialError, "单位号重了" if "重号" in name else ""):
                                self.go()
                        self.assertFalse(order_exists(self.store, order_id))
                        self.assertEqual(self.count(), sent)
                self.reopen()
        # 上面一次次被拒没有留下别的影响
        self.assertEqual({x.state for x in self.go().values()}, {"译成"})
        b.assert_thirteen_requests(self, self.fake)
        self.assertEqual(adopted_texts(self.store), FINAL)


class TestWaitingOrdersAreCheckedFirst(FivePageCase):
    """已经开出、还没发的单在库里被弄坏：重开以后先核再发，一次都不发；还原以后接着办完。"""

    def open_but_not_sent(self, order_id: str) -> None:
        real = self.disp.create_work_order

        def create(**kwargs):
            real(**kwargs)
            if kwargs["order_id"] == order_id:
                self.disp.stop_book()

        with mock.patch.object(self.disp, "create_work_order", create):
            self.assertIsNone(self.go())
        self.assertTrue(order_exists(self.store, order_id))
        self.disp.resume_book()

    def edit(self, order_id: str, column: str, change) -> str:
        """改这张单的一列，交回原来的字。"""
        old = self.store.conn.execute(f"SELECT {column} FROM work_orders WHERE order_id = ?", (order_id,)).fetchone()[0]
        data = json.loads(old)
        change(data)
        self.write(order_id, column, json.dumps(data, ensure_ascii=False))
        return old

    def write(self, order_id: str, column: str, text: str) -> None:
        with self.store.immediate_transaction() as conn:
            conn.execute(f"UPDATE work_orders SET {column} = ? WHERE order_id = ?", (text, order_id))

    def test_rewritten_finding_is_not_sent_even_if_counts_still_match(self) -> None:
        self.fake.enqueue(*b.happy_steps())
        create = self.disp.create_work_order

        def stop(**kwargs):
            if kwargs["order_id"] == "tv1_U0001":
                raise Broken
            return create(**kwargs)

        with mock.patch.object(self.disp, "create_work_order", stop), self.assertRaises(Broken):
            self.go()
        self.assertEqual(self.count(), 8)
        row = self.store.conn.execute(
            "SELECT * FROM findings_records WHERE order_id='ce_U0001' ORDER BY finding_id").fetchone()
        old = json.loads(row["payload_json"])
        for change in ({"issue": "伪原话"}, {"quote": "伪引文"}, {"segment_id": "U0002"}):
            with self.subTest(change=change):
                forged = {**old, **change}
                with self.store.immediate_transaction() as db:
                    db.execute("UPDATE findings_records SET payload_json=?, issue_text=?, target_id=? WHERE finding_id=?",
                               (json.dumps(forged), forged["issue"], forged["segment_id"], row["finding_id"]))
                self.reopen()
                with self.assertRaisesRegex(FactsBroken, "ce_U0001.*原回件"):
                    self.go()
                self.assertFalse(order_exists(self.store, "tv1_U0001"))
                self.assertEqual(self.count(), 8)

    def test_nothing_is_sent(self) -> None:
        def payload(**fields):
            return lambda units: units[0]["payload"].update(fields)

        def dup(units):
            units.append({**units[0], "payload": {**units[0]["payload"], "source_text": "Another."}})

        both = ("target_units_json", "remaining_units_json")
        translate = {
            "只改待发的原文": (both[1:], payload(source_text="Forged.")), "原文": (both, payload(source_text="Forged.")),
            "只在待发的里重号": (both[1:], dup), "重号": (both, dup), "类型": (both, payload(role=1)),
            "夹带": (both, payload(belongs_to=[{"version_id": 7}])),
            "前后文": (("step_materials_json",), lambda m: m["step1"]["next_context"][0].update(source_text="Forged.")),
        }
        review = {
            "issue": (both, payload(issue="不是校对提的")), "quote": (both, payload(quote="别处")),
            "少一条": (both, lambda units: units.pop()), "用了读页的号": (both, lambda units: units[0].update(unit_id="Q1")),
            "译文": (("step_materials_json",), lambda m: m["step1"]["segments"][0].update(translation="伪造")),
        }
        retranslate = {"疑问": (both, lambda units: units[0]["payload"]["retranslate_doubts"][0].update(issue="别的话")),
                       "只改待发的": (both[1:], payload(previous_translation="伪造"))}
        self.fake.enqueue(*b.happy_steps())
        for order_id, sent, cases in (("tl_U0001", 0, translate), ("tv1_U0001", 8, review), ("rt_U0020", 10, retranslate),
                                      ("tv2_U0019", 12, review)):
            self.open_but_not_sent(order_id)
            self.assertEqual(self.count(), sent)
            for name, (columns, change) in cases.items():
                with self.subTest(order=order_id, name=name):
                    old = {c: self.edit(order_id, c, change) for c in columns}
                    self.reopen()
                    with self.assertRaises(FactsBroken):
                        self.go()
                    self.assertEqual(self.count(), sent)
                    for column, text in old.items():
                        self.write(order_id, column, text)
        self.assertEqual({x.state for x in self.go().values()}, {"译成"})
        b.assert_thirteen_requests(self, self.fake)

    def test_split_part_waiting_to_be_sent(self) -> None:
        """拆成两份以后发的是份里的单位，也得核。"""
        self.fake.enqueue(*b.steps({"tl_U0001": [b.BAD, b.BAD]}))
        real = self.disp.execute_claimed_attempt

        def execute(claimed):
            out = real(claimed)
            if self.disp.get_work_order("tl_U0001")["split_parts"]:
                self.disp.stop_book()
            return out

        with mock.patch.object(self.disp, "execute_claimed_attempt", execute):
            self.assertIsNone(self.go())
        self.disp.resume_book()
        count = self.count()
        self.edit("tl_U0001", "split_parts_json",
                  lambda parts: parts[0]["units"][0]["payload"].update(source_text="Forged."))
        with self.assertRaisesRegex(FactsBroken, "tl_U0001"):
            self.go()
        self.assertEqual(self.count(), count)


class TestNoEndlessLoop(FivePageCase):
    def test_a_round_that_makes_no_progress_is_reported(self) -> None:
        """该派的拟不出单：报错说停在哪里。转过 20 圈就由测试自己掐断，不会挂住。"""
        real, turns = e_flow.BookRunner.run_until_idle, []

        def run(runner, **kwargs):
            turns.append(1)
            if len(turns) > 20:
                raise AssertionError("主循环空转")
            return real(runner, **kwargs)

        with mock.patch.object(e_flow.BookRunner, "run_until_idle", run), \
                mock.patch.object(e_flow._Rounds, "sheets", lambda rounds, step: []):
            with self.assertRaisesRegex(FactsBroken, "停在翻译这一轮"):
                self.go()
        self.assertEqual(self.count(), 0)

    def test_wrong_new_text_stops_the_book(self) -> None:
        """落笔写新版那一步写错了字：不往下派。"""
        real = e_apply.save_revised_translation

        def wrong(writer, *, translation, **kwargs):
            return real(writer, translation=translation + "多", **kwargs)

        self.fake.enqueue(*b.happy_steps())
        with mock.patch.object(e_apply, "save_revised_translation", wrong), \
                self.assertRaisesRegex(FactsBroken, "不是照这几条改出来的"):
            self.go()
        self.assertEqual(self.count(), 10)


class TestInterrupted(FivePageCase):
    def test_every_point_ends_the_same(self) -> None:
        def run(point: str | None) -> dict:
            self.store, self.fake, self.disp = b.open_five_pages(self)
            self.snapshot = read_snapshot(self.store)
            self.fake.enqueue(*b.happy_steps())
            if point is not None:
                with self.assertRaises(Broken):
                    self.go(fault_hook=break_at(point))
                self.reopen()
            states = self.go()
            b.assert_thirteen_requests(self, self.fake)
            return {**outcome(self.store, self.fake), "states": {s: (x.state, len(x.versions)) for s, x in states.items()}}

        whole = run(None)
        self.assertEqual(whole["adopted"], FINAL)
        self.assertEqual(len(whole["records"]), 4)
        for point in ("e_translated", "e_before_apply", "e_apply_mid", "e_retranslated"):
            with self.subTest(point):
                self.assertEqual(run(point), whole)

    def test_second_round_of_applying_can_break_too(self) -> None:
        self.fake.enqueue(*b.happy_steps())

        def second(point: str) -> None:
            if point == "e_apply_mid" and order_exists(self.store, "tv2_U0019"):
                raise Broken

        with self.assertRaises(Broken):
            self.go(fault_hook=second)
        self.assertEqual(adopted_texts(self.store)["U0020"], b.WORDS["u0020"]["retranslation"])
        self.reopen()
        self.go()
        self.assertEqual(adopted_texts(self.store), FINAL)
        b.assert_thirteen_requests(self, self.fake)

    def test_broken_between_two_orders_of_one_round(self) -> None:
        """一轮只开出一部分单就断：补齐其余的，单号、疑问号都不重发。"""
        self.fake.enqueue(*b.happy_steps())

        def broken_before(order_id: str, real):
            def create(**kwargs):
                if kwargs["order_id"] == order_id:
                    raise Broken
                return real(**kwargs)
            return create

        for order_id in ("tl_U0019", "ce_U0007", "tv1_U0019"):
            with mock.patch.object(self.disp, "create_work_order", broken_before(order_id, self.disp.create_work_order)):
                with self.assertRaises(Broken):
                    self.go()
            self.assertFalse(order_exists(self.store, order_id))
            self.reopen()
        self.go()
        b.assert_thirteen_requests(self, self.fake)
        self.assertEqual(adopted_texts(self.store), FINAL)

    def test_batch_size_changed_half_way(self) -> None:
        """一批几页的设置中途变了（读者升级了程序）：办到一半的书照原来的几页接着分，不混着用，也不卡住。"""
        self.fake.enqueue(*b.happy_steps())
        real = self.disp.create_work_order

        def create(**kwargs):
            if kwargs["order_id"] == "tl_U0007":
                raise Broken
            return real(**kwargs)

        with mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Broken):
            self.go()
        self.disp.config = replace(self.disp.config, batch_size=5)
        self.go()
        b.assert_thirteen_requests(self, self.fake)


    def test_context_amount_changed_half_way(self) -> None:
        """前后文段数中途变了：剩下的单照已经派出的那个数取，和没变过的一模一样。"""
        for point in ("e_translated", "e_before_apply", "e_retranslated"):
            with self.subTest(point):
                self.store, self.fake, self.disp = b.open_five_pages(self)
                self.fake.enqueue(*b.happy_steps())
                with self.assertRaises(Broken):
                    self.go(fault_hook=break_at(point))
                self.disp.config = replace(self.disp.config, context_segments=2)
                self.go()
                b.assert_thirteen_requests(self, self.fake)
                around = next(r for r in b.e_requests(self.fake) if r["order_id"] == "rt_U0020")["step_context"]
                self.assertEqual([len(around[k]) for k in ("prev_context", "next_context")], [1, 1])
                self.assertIsNotNone(self.go())  # 办完的不受影响


class TestDoubts(b.HandBookCase):
    TEXTS = {"U0001": "甲乙丙", "U0002": "丁戊己"}

    def units(self, order_id: str) -> list[tuple[str, str, str | None]]:
        (r, *_) = [r for r in b.e_requests(self.fake) if r["order_id"] == order_id]
        return [(u["unit_id"], u["payload"]["issue"], u["payload"].get("quote")) for u in r["request_payload"]["units"]]

    def test_numbers_go_on_after_reading_and_all_deliveries_count(self) -> None:
        """断件、再派、拆成两份交来的疑问都送复看，各有各的号。"""
        self.hand_book("First 【此处识别不清晰】 line.", "Second line.")
        self.assertGreater(self.first_doubt, 1)  # 读页用掉过号
        gap = {"U0001": "甲乙丙[[缺:G0001]]", "U0002": "丁戊己"}
        q = self.q
        states = self.translate({
            "tl_U0001": [b.translated(gap)],
            "ce_U0001": [b.broken_doubts(b.doubt("U0001", "甲", "断件里的")), b.broken_doubts(b.doubt("U0002", "丁", "再派的")),
                         b.doubts(b.doubt("U0001", "乙", "前一份的"), b.doubt("U0001", "", "没有引文的")),
                         b.doubts(b.doubt("U0002", "戊", "后一份的"))],
            "tv1_U0001": [decisions(b.keep(q(1), q(2), q(3), q(4), q(5)))],
        })
        self.assertEqual(self.units("tv1_U0001"), [
            (q(1), "断件里的", "甲"), (q(2), "再派的", "丁"), (q(3), "前一份的", "乙"), (q(4), "没有引文的", None),
            (q(5), "后一份的", "戊")])
        self.assertEqual({x.state for x in states.values()}, {"译成"})  # 两份都办成了，不算没校完
        records = records_of(self.store, "tv1_U0001")
        self.assertEqual({r["segment_id"]: r["doubt_ids"] for r in records}, {"U0001": [q(1), q(3), q(4)], "U0002": [q(2), q(5)]})

    def test_only_identical_unambiguous_ranges_are_grouped_before_review(self) -> None:
        from xinyiju.e_state import Facts
        self.hand_book("First line.", "Second line.")
        quotes = ["乙", "丙", "乙", "丙", "甲乙", "", "", "乙"]
        items = [b.doubt("U0002" if n == 8 else "U0001", text, str(n))
                 for n, text in enumerate(quotes, 1)]
        self.translate({
            "tl_U0001": [b.translated({"U0001": "甲乙丙丁丙", "U0002": "甲乙"})],
            "ce_U0001": [b.doubts(*items)],
            "tv1_U0001": [decisions(b.keep(*(self.q(n) for n in range(1, 9))))],
        })
        self.assertEqual(self.units("tv1_U0001"),
                         [(self.q(n), str(n), quotes[n - 1] or None) for n in (1, 3, 2, 4, 5, 6, 7, 8)])
        self.reopen()
        facts = Facts(self.store, self.snapshot)
        grouped = facts.finding_groups(facts.orders["ce_U0001"])
        self.assertEqual([[x["issue"] for x in group] for group in grouped],
                         [["1", "3"], ["2"], ["4"], ["5"], ["6"], ["7"], ["8"]])
        self.assertEqual(len(self.go()["U0001"].versions), 1)
        self.assertEqual(self.sent_orders(), ["tl_U0001", "ce_U0001", "tv1_U0001"])

    def test_same_place_keeps_both_numbers_and_lands_once(self) -> None:
        self.hand_book("First line.", "Second line.")
        states = self.translate({
            "tl_U0001": [b.translated(self.TEXTS)],
            "ce_U0001": [b.doubts(b.doubt("U0001", "乙", "一"), b.doubt("U0001", "乙", "二"))],
            "tv1_U0001": [decisions(b.edit("U0001", "乙", "乙乙", "Q1"), b.edit("U0001", "乙", "乙乙", "Q2"))],
        })
        self.assertEqual([u[0] for u in self.units("tv1_U0001")], ["Q1", "Q2"])
        records = records_of(self.store, "tv1_U0001")
        self.assertEqual(sorted((r["doubt_ids"], r["status"]) for r in records), [(["Q1"], "已落"), (["Q2"], "已落")])
        self.assertEqual({r["after_version_id"] for r in records}, {states["U0001"].versions[-1]})
        self.assertEqual((self.text_of("U0001"), len(states["U0001"].versions)), ("甲乙乙丙", 2))

    def test_several_decisions_for_one_retranslation_send_one_order(self) -> None:
        """两段都要重译，一段还有两条结论；重译派到一半断掉再开，仍是一段一次。"""
        self.hand_book("First line.", "Second line.")
        self.fake.enqueue(*b.steps({
            "tl_U0001": [b.translated(self.TEXTS)],
            "ce_U0001": [b.doubts(b.doubt("U0001", "甲", "一"), b.doubt("U0001", "乙", "二"), b.doubt("U0002", "丁", "三"))],
            "tv1_U0001": [decisions(b.retranslate("U0001", "Q1"), b.retranslate("U0001", "Q2"), b.retranslate("U0002", "Q3"))],
            "rt_U0001": [b.translated({"U0001": "新甲"})], "rt_U0002": [b.translated({"U0002": "新丁"})],
            "ce2_U0001": [b.doubts(b.doubt("U0002", "新", "四"))], "tv2_U0001": [decisions(b.keep("Q4"))],
        }))
        real = self.disp.create_work_order

        def create(**kwargs):
            if kwargs["order_id"] == "rt_U0002":
                raise Broken
            return real(**kwargs)

        with mock.patch.object(self.disp, "create_work_order", create), self.assertRaises(Broken):
            self.go()
        self.reopen()
        states = self.go()
        self.assertEqual(self.sent_orders(),
                         ["tl_U0001", "ce_U0001", "tv1_U0001", "rt_U0001", "rt_U0002", "ce2_U0001", "tv2_U0001"])
        first = next(r for r in b.e_requests(self.fake) if r["order_id"] == "rt_U0001")
        self.assertEqual([x["doubt_id"] for x in first["request_payload"]["units"][0]["payload"]["retranslate_doubts"]],
                         ["Q1", "Q2"])
        self.assertEqual([u[0] for u in self.units("tv2_U0001")], ["Q4"])
        self.assertEqual({s: (x.state, len(x.versions)) for s, x in states.items()}, {"U0001": ("译成", 2), "U0002": ("译成", 2)})

    def test_unfinished_old_text_does_not_count_against_the_new_one(self) -> None:
        self.hand_book("First line.", "Second line.")
        states = self.translate({
            "tl_U0001": [b.translated(self.TEXTS)],
            "ce_U0001": [b.doubts(b.doubt("U0001", "甲", "一"), b.doubt("U0001", "乙", "二"))],
            "tv1_U0001": [decisions(b.unsure("Q1"), b.retranslate("U0001", "Q2"))],
            "rt_U0001": [b.translated({"U0001": "新甲"})], "ce2_U0001": [b.doubts()],
        })
        self.assertEqual((states["U0001"].state, states["U0001"].reasons), ("译成", ()))

    def test_batch_with_nothing_translated_gets_no_copyedit(self) -> None:
        self.hand_book("First line.", "Second line.")
        states = self.translate({"tl_U0001": [b.BAD] * 4})
        self.assertEqual({x.state for x in states.values()}, {"没译成"})
        self.assertEqual(self.sent_orders(), ["tl_U0001"] * 4)


class TestContentIsNotJudged(FivePageCase):
    """程序不看译文意思：对调的、说反的都照收照办。"""

    def run_with(self, **changed: str) -> dict[str, str]:
        texts = {s: b.INITIAL[s] for s in b.BATCHES["U0001"]} | changed
        self.fake.enqueue(*b.happy_steps(tl_U0001=[b.translated(texts)], ce_U0001=[b.doubts()], tv1_U0001=[],
                                         tv1_U0019=[decisions(b.retranslate("U0020", "Q8"))],
                                         tv2_U0019=[decisions(b.keep("Q9"))]))
        states = self.go()
        self.assertEqual({x.state for x in states.values()}, {"译成"})
        self.assertEqual(self.count(), 12)
        return adopted_texts(self.store)

    def test_two_translations_swapped_are_accepted(self) -> None:
        got = self.run_with(U0001=b.INITIAL["U0002"], U0002=b.INITIAL["U0001"])
        self.assertEqual((got["U0001"], got["U0002"]), (b.INITIAL["U0002"], b.INITIAL["U0001"]))

    def test_negation_reversed_is_accepted(self) -> None:
        reversed_ = b.INITIAL["U0004"].replace("我无意同任何人", "我有意同任何人")
        self.assertNotEqual(reversed_, b.INITIAL["U0004"])
        self.assertEqual(self.run_with(U0004=reversed_)["U0004"], reversed_)


if __name__ == "__main__":
    unittest.main()
