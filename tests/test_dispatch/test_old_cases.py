"""旧案：选入、更正、撤回都留得住旧话；没准许的一个字也到不了模型那里。

泄露与否只看假连接在书外实收的请求全文。先禁、再准、再撤都在单子开出以后、发出以前动手，专考发出前那一核。
"""

from __future__ import annotations

import io
import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from tests.h_books import StagedBook
from tests.helpers import book_template
from tests.s_shelf_books import TITLE, PutShelf
from xinyiju import app_library, book_app, bookshelf, casebook, d_draft as d, d_flow, front_desk
from xinyiju.resume import BookRunner
from xinyiju.storage import BookStore
from xinyiju.workbench import Refused

SEGMENT = {"kind": "translation", "id": "U0006", "part": ""}
FIRST = {"problem": "珊瑚题：题名前后不一", "practice": "先定名再开译", "lesson": "不定名就会返工", "conditions": "章名多的书"}
SECOND = {"problem": "琥珀题：注号错位", "practice": "逐页核注号", "lesson": "注号最容易串", "conditions": "页底注分栏的书"}


class CaseShelf(unittest.TestCase):
    def setUp(self) -> None:
        self.shelf = PutShelf(self)
        self.desk, self.library = self.shelf.desk, self.shelf.library

    def add(self, told=FIRST, book="甲", **more) -> str:
        return self.shelf.do("case_add", book, **{"object": SEGMENT, "quote": "客栈", "version": "v0001", **told, **more})["case_id"]

    def cases(self, words=None) -> dict[str, dict]:
        return {c["case_id"]: c for c in self.desk.ask({"what": "cases", "words": words})["cases"]}


class TestTheLibrary(CaseShelf):
    def test_a_person_can_read_it_and_the_program_reads_the_same(self) -> None:
        tricky = {**FIRST, "practice": "# 先定名\n## 教训\n\\# 再开译\n- 书号：假的\n> 状态：已撤回"}
        case_id = self.add(tricky)
        text = (self.library / f"{case_id}.md").read_text(encoding="utf-8")
        for words in ("> 状态：可用", "珊瑚题", TITLE, "网页版：v0001", "原书第 3 页", "客栈", "没有改过"):
            self.assertIn(words, text)
        case = self.cases()[case_id]
        self.assertEqual({k: case[k] for k in tricky}, tricky)
        self.assertEqual((case["status"], case["usable"], case["source"]["book_id"]), ("可用", True, "book-jia"))
        self.assertEqual(list(self.cases("珊瑚")), [case_id])
        self.assertEqual(self.cases("没有这个词"), {})

    def test_the_source_must_really_say_so(self) -> None:
        for bad in ({"quote": "玳瑁"}, {"quote": ""}, {"quote": "客" * 200}, {"object": {**SEGMENT, "id": "U0099"}}, {"object": None},
                    {"version": "v0002"}, {"problem": " "}, {"lesson": None}, {"conditions": "长" * 2000}):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.add(**bad)
        self.assertEqual(self.cases(), {})

    def test_corrections_keep_the_old_words_and_withdrawn_stays_on_file(self) -> None:
        case_id = self.add()
        change = {"action": "case_correct", "case_id": case_id}
        with self.assertRaises(Refused):
            self.desk.do({**change, "lesson": "新话"})  # 不写缘由不改
        got = self.desk.do({**change, "lesson": "新话", "reason": "说重了"})
        self.assertEqual((got["status"], got["revision"]), ("已更正", 2))
        case = self.cases()[case_id]
        self.assertEqual((case["lesson"], case["usable"]), ("新话", True))
        self.assertIn("> 不定名就会返工", case["changes"])
        self.assertIn("缘由：说重了", case["changes"])
        self.desk.do({"action": "case_withdraw", "case_id": case_id, "reason": "不成立"})
        case = self.cases()[case_id]
        self.assertEqual((case["status"], case["usable"], case["revision"]), ("已撤回", False, 3))
        self.assertIn("> 不定名就会返工", case["changes"])  # 旧错一路留着
        with self.assertRaisesRegex(Refused, "已经撤回"):
            self.desk.do({**change, "lesson": "又改", "reason": "x"})
        for bad in ("C9999", "../C0001", "目录", None):
            with self.assertRaises(Refused):
                self.desk.do({"action": "case_withdraw", "case_id": bad, "reason": "x"})

    def test_not_recommended_when_the_source_is_gone_or_changed(self) -> None:
        mine, other = self.add(), self.add(SECOND, "乙")
        store = BookStore.open_book(self.shelf.root / "乙")
        store.save_and_adopt_artifact(artifact_id="U0006", artifact_kind="translation", content={
            "segment_id": "U0006", "translation": "〔假译〕客栈改过了。", "new_names": []})
        store.close()
        (self.shelf.root / "甲").rename(self.shelf.tmp / "搬走的")
        cases = self.cases()
        self.assertIn("现在找不到", cases[mine]["why_not"])
        self.assertIn("后来改过", cases[other]["why_not"])
        self.assertEqual({c["usable"] for c in cases.values()}, {False})
        self.shelf.register.add(self.shelf.tmp / "搬走的")  # 找回来就又核得上
        self.assertTrue(self.cases()[mine]["usable"])
        # 照现在的原话重新核过，才又算数
        with self.assertRaisesRegex(Refused, "不是这一案来源"):
            self.desk.do({"action": "case_correct", "case_id": other, "reason": "核过", "book": "别处/搬走的", "book_id": "book-jia"})
        self.desk.do({"action": "case_correct", "case_id": other, "reason": "核过，仍成立", "book": "乙", "book_id": "book-yi"})
        self.assertTrue(self.cases()[other]["usable"])

    def test_repeats_add_no_weight_and_the_index_is_disposable(self) -> None:
        first, again = self.add(), self.add({**FIRST, "problem": "珊瑚题：换个说法"})
        shutil.copytree(self.shelf.root / "甲", self.shelf.root / "甲的拷贝")
        self.add(SECOND, "甲的拷贝")
        before = self.cases()
        self.assertEqual(before[first]["same_source"], [again, "C0003"])  # 同一处、同一本的拷贝，都只算一个来源
        self.assertEqual(list(before), sorted(before))
        self.assertFalse({"count", "score", "used"} & set(before[first]))
        index = self.library / casebook.INDEX_FILE
        told = index.read_text(encoding="utf-8")
        index.unlink()
        self.shelf.reopen()
        self.assertEqual(self.desk.ask({"what": "cases"})["cases"], list(before.values()))
        casebook.write_index(self.library)
        self.assertEqual(index.read_text(encoding="utf-8"), told)
        (self.library / f"{first}.md").write_text("手改坏了", encoding="utf-8")
        self.assertIn("读不懂", self.cases()[first]["why_not"])
        self.assertEqual(list(self.cases("珊瑚")), [again])

    def test_reader_finds_across_books_and_cases(self) -> None:
        self.add()
        got = self.desk.ask({"what": "find_everywhere", "words": "客栈"})
        self.assertEqual([(b["name"], b["total"]) for b in got["books"]], [("乙", 1), ("甲", 1)])
        self.assertEqual([c["case_id"] for c in got["cases"]], ["C0001"])
        self.assertEqual(got["not_searched"], [])


# --- 给模型 ---


def _staged_to_offer(root: Path) -> None:
    maker = StagedBook()
    try:
        maker.setUp()
        maker.tmp = root
        maker.staged("staged")
        maker.to_start_offer()
        maker.disp.close()
        maker.fake.close()
        maker.store.prepare_for_backup()
    finally:
        maker.doCleanups()


class TestWhatReachesTheModel(StagedBook):
    SECRETS = ("珊瑚", "琥珀", TITLE, "book-jia", "book-yi", "琉璃", "玳瑁", "zephyr", "quagga", "C000", "命中")

    def setUp(self) -> None:
        super().setUp()
        self.shelf = PutShelf(self)
        self.root, self.library, self.register = self.shelf.root, self.shelf.library, self.shelf.register
        for told, book in ((FIRST, "甲"), (SECOND, "乙")):
            self.shelf.do("case_add", book, object=SEGMENT, quote="客栈", version="v0001", **told)
        shutil.copytree(book_template("五页书到开工单", _staged_to_offer), self.tmp, dirs_exist_ok=True)
        self.folder = self.tmp / "staged"
        store = BookStore.open_book(self.folder)
        self.addCleanup(store.close)
        self.connect(store)

    def grant(self, *ids: str) -> dict:
        return app_library._grant(self.register, self.library, self.folder, list(ids))

    def survey(self, before_sending=lambda: None) -> dict:
        """办到通书那张单开好、还没发；做完 before_sending 再发。交回假连接实收的那一份。"""
        front_desk.accept_start(self.store, front_desk.start_offer(self.store)["token"])
        driver, runner = d_flow.ReadDriver(self.store, self.disp), BookRunner(self.disp)
        for _ in range(30):
            runner.run_until_idle()
            driver.process_results()
            actions = driver.plan()
            driver.dispatch(actions)
            if ("overview", "book") in actions:
                before_sending()
                runner.run_until_idle()
                (got,) = [r for r in self.fake.get_received_requests() if r["process_name"] == "overview"]
                return got
        self.fail("没有办到通书")

    def leaked(self) -> set[str]:
        """书外实收的全部请求里出现过的不该出现的词。"""
        said = json.dumps([r["request_payload"] for r in self.fake.get_received_requests()], ensure_ascii=False)
        return {w for w in self.SECRETS if w in said}

    def use(self) -> dict:
        (record,) = d.adopted(self.store, "case_use").values()
        return record

    def test_closed_by_default(self) -> None:
        got = self.survey()
        self.assertNotIn("old_cases", got["step_context"])
        self.assertEqual(self.leaked(), set())
        self.assertEqual(d.adopted(self.store, "case_use"), {})

    def test_granted_then_partly_taken_back_before_sending(self) -> None:
        """准两案，单子开出以后撤回一案：只剩另一案的四句话到了模型那里，别的一个字没有。"""
        self.assertEqual(self.grant("C0001", "C0002")["granted"], ["C0001", "C0002"])
        got = self.survey(lambda: casebook.withdraw(self.library, "C0002", reason="不成立"))
        self.assertEqual(got["step_context"]["old_cases"], [FIRST])
        self.assertEqual(self.leaked(), {"珊瑚"})
        record = self.use()
        self.assertEqual([(r["case_id"], r["revision"]) for r in record["used"]], [("C0001", 1)])
        self.assertEqual(record["withheld"], [{"case_id": "C0002", "why": "已经撤回"}])
        self.assertEqual({r["process_name"] for r in self.fake.get_received_requests() if "珊瑚" in json.dumps(r["request_payload"], ensure_ascii=False)},
                         {"overview"})
        self.assertIn("已经办过", app_library._case_state(self.store)["notes"][0])

    def test_grant_taken_back_after_the_order_was_made(self) -> None:
        self.grant("C0001", "C0002")
        got = self.survey(lambda: self.grant())
        self.assertNotIn("old_cases", got["step_context"])
        self.assertEqual((self.leaked(), self.use()["used"]), (set(), []))

    def test_corrected_after_the_grant_needs_a_new_grant(self) -> None:
        self.grant("C0001")
        self.survey(lambda: casebook.correct(self.library, "C0001", reason="改", lesson="珊瑚新话"))
        self.assertEqual(self.leaked(), set())
        self.assertIn("重新准", self.use()["withheld"][0]["why"])

    def test_real_connections_copies_and_missing_scouting_get_nothing(self) -> None:
        self.grant("C0001")
        def told():
            return casebook.for_overview(self.store), [h["why"] for h in casebook._allowed(self.store)[1]]
        self.assertEqual(told(), ({"old_cases": [FIRST]}, []))
        for problem, patch in (("外送禁用", mock.patch.object(self.store, "get_book_meta", return_value={
                                   **self.store.get_book_meta(), "selected_connector_name": "deepseek"})),
                               ("识书没有办成", mock.patch.object(casebook, "scouted", return_value=None))):
            with patch:
                got, why = told()
                self.assertEqual(got, {})
                self.assertIn(problem, why[0])
        self.store.conn.execute("UPDATE book_meta SET selected_connector_name = 'deepseek'")
        with self.assertRaisesRegex(casebook.CaseError, "外送禁用"):
            casebook.grant(self.store, self.library, ["C0001"], [])
        self.store.conn.execute("UPDATE book_meta SET selected_connector_name = 'fake_front'")
        self.store.close()
        shutil.copytree(self.folder, self.tmp / "拷贝", ignore=shutil.ignore_patterns(".locks"))
        with book_app.reading(self.tmp / "拷贝") as copied:
            self.assertEqual(casebook.for_overview(copied), {})
            self.assertIn("重新准", casebook._allowed(copied)[1][0]["why"])

    def test_a_case_that_names_or_copies_its_book_cannot_be_granted(self) -> None:
        for field, words, why in (("lesson", f"《{TITLE}》里就是这样", "书名"), ("practice", "看到“琉璃客栈：100%”就停", "原话"),
                                  ("conditions", "见 E:" + "\\书\\甲", "位置")):
            with self.subTest(why=why):
                case = casebook.add(self.library, self._source(), obj=SEGMENT, quote="琉璃客栈：100%_x", version="v0001", **{**FIRST, field: words})
                with self.assertRaisesRegex(casebook.CaseError, why):
                    self.grant(case.case_id)
        with self.assertRaisesRegex(casebook.CaseError, "没有这一案"):
            self.grant("C0099")
        casebook.withdraw(self.library, "C0002", reason="x")
        with self.assertRaisesRegex(casebook.CaseError, "撤回"):
            self.grant("C0001", "C0002")
        self.assertIsNone(casebook.granted(self.store))  # 有一案不行，整次都不算

    def _source(self) -> BookStore:
        store = BookStore.open_book(self.root / "甲")
        self.addCleanup(store.close)
        return store


class TestCommands(CaseShelf):
    def test_the_same_things_from_the_command_line(self) -> None:
        said: list[str] = []

        class Out:
            def write(self, x): said.append(x)
            def flush(self): pass

        def run(*argv: str) -> tuple[int, str]:
            said.clear()
            return book_app.main(list(argv), out=Out()), "".join(said)

        folder, root = str(self.shelf.root / "甲"), ("--书架", str(self.shelf.root))
        code, text = run("找", folder, "琉璃", "--版", "v0001")
        self.assertEqual(code, 0)
        self.assertIn("译文（原书第 3 页；网页 v0001 的 #s-6）：〔假译〕【琉璃】客栈", text)
        self.assertIn("依据 translation:U0006", text)
        self.assertEqual(run("找", folder, "，" * 300)[0], book_app.REFUSED)
        for argv in (("找", folder, " "), ("到处找", " ", *root), ("旧案", *root, "--找", " ")):  # 命令行三处也分开说
            code, text = run(*argv)
            self.assertEqual(code, book_app.REFUSED)
            self.assertIn("请输入关键词", text)
        told = [x for k, flag in app_library._FLAGS.items() for x in (f"--{flag}", FIRST[k])]
        self.assertEqual(run("摘记", folder, "--依据", "translation:U0006", "--原话", "琉璃", *told, *root)[0], 0)
        self.assertIn("C0001（可用", run("旧案", *root, "--找", "珊瑚")[1])
        self.assertIn("一路办到底", run("准用旧案", str(self.shelf.root / "乙"), "C0001", *root)[1])
        self.assertEqual(run("准用旧案", str(self.shelf.root / "乙"), *root)[0], book_app.REFUSED)
        self.assertIn("一条旧案也看不到", run("准用旧案", str(self.shelf.root / "乙"), "--都不准", *root)[1])
        self.assertIn("已更正", run("更正旧案", "C0001", "--缘由", "x", "--教训", "新", *root)[1])
        self.assertIn("已撤回", run("撤案", "C0001", "--缘由", "x", *root)[1])
        self.assertEqual(run("撤案", "C0001", "--缘由", "x", *root)[0], book_app.REFUSED)
        text = run("书架", *root)[1]
        self.assertIn("同名，但是不同的书", text)
        self.assertIn("2 本书里有", run("到处找", "客栈", *root)[1])
        self.assertIn("v0001", run("书情", folder)[1])
        self.assertEqual(run("书架", *root, "--移除", "乙")[0], 0)
        self.assertEqual(self.desk.shelf.names(), ["甲"])
        self.assertEqual(run("书架", *root, "--添加", str(self.shelf.root / "乙"))[0], 0)
        self.assertEqual(bookshelf.inside(self.shelf.root), self.desk.shelf.names())

    def test_a_shelf_written_wrong_is_said_and_never_made(self) -> None:
        """点了名的书架不在：每条命令都说打不开、不建；写了 --新建 才建。"""
        def run(*argv: str) -> tuple[int, str]:
            out = io.StringIO()
            return book_app.main(list(argv), out=out), out.getvalue()

        wrong, book = self.shelf.tmp / "写错的 地方", str(self.shelf.root / "甲")
        named = ("--书架", str(wrong))
        for argv in (("书架", *named), ("书架", *named, "--添加", book), ("到处找", "客栈", *named), ("旧案", *named), ("准用旧案", book, "--都不准", *named)):
            with self.subTest(argv[0]):
                code, said = run(*argv)
                self.assertEqual(code, book_app.REFUSED)
                self.assertIn("书架打不开：文件夹不见了", said)
                self.assertIn("--新建", said)
                self.assertNotIn("还没有书", said)
                self.assertFalse(wrong.exists())
        self.assertEqual(run("书架", "--新建")[0], book_app.REFUSED)
        code, said = run("书架", *named, "--新建", "--添加", book)
        self.assertEqual((code, wrong.is_dir()), (0, True), said)
        self.assertIn("列上了：别处/甲", said)
        self.assertIn("书架打不开：这里现在是一本书自己的文件夹", run("书架", "--书架", book)[1])


if __name__ == "__main__":
    unittest.main()
