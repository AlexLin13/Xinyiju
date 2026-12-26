"""制作请求跨重启认回同一个制作号。

每一次明确的新制作先存请求再写暂存；重开后照保存的请求和发布记录认回，不凭文件内容猜；
依据变了停下；作废的号不再用。强关都是真的结束子进程。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_resume.e_request_worker import DIGESTS, FILES, RECORD, SNAPSHOT, carry_on, make_once
from xinyiju.d_draft import adopted
from xinyiju.e_store import (
    REQUEST_PREPARED,
    REQUEST_PUBLISHED,
    REQUEST_UNFINISHED,
    REQUEST_VOID,
    WebRequestError,
    WebStoreError,
    begin_web_request,
    current_web_request,
    discard_unfinished_web,
    production_digest,
    publish_requested_web,
    publish_web,
    recover_requested_web,
    resume_web_request,
    stage_requested_web,
    stage_web,
    web_request_state,
    web_requests,
)
from xinyiju.storage import BookStore

WORKER = Path(__file__).with_name("e_request_worker.py")
A = {"snapshot_version_id": SNAPSHOT, "input_digest": DIGESTS["a"]}
B = {"snapshot_version_id": SNAPSHOT, "input_digest": DIGESTS["b"]}
FIRST = {"production_id": "M0001", **A}


def files_under(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class RequestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("e_request_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.book = self.tmp / "book"
        BookStore.create_book(
            self.book, book_id="b", title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=1_000,
        ).close()

    def open(self, book: Path | None = None) -> BookStore:
        store = BookStore.open_book(book or self.book)
        self.addCleanup(store.close)
        return store

    def worker(self, job: str, kill_at: str = "", *, digest: str = "a", files: str = "a",
               book: Path | None = None) -> str:
        cmd = [sys.executable, str(WORKER), "--book-dir", str(book or self.book), "--job", job,
               "--kill-at", kill_at, "--digest", digest, "--files", files]
        done = subprocess.run(cmd, capture_output=True, timeout=60.0)
        self.assertEqual(done.returncode, 99 if kill_at else 0, done.stderr.decode("utf-8", "replace"))
        return done.stdout.decode("utf-8", "replace").strip()

    def web(self, book: Path | None = None) -> Path:
        return (book or self.book) / "web"

    def entries(self, book: Path | None = None) -> list[str]:
        root = self.web(book)
        return sorted(p.name for p in root.iterdir()) if root.is_dir() else []

    def stagings(self) -> list[str]:
        return [name for name in self.entries() if name.startswith(".staging-")]

    def states(self, store: BookStore) -> dict[str, tuple[str, str]]:
        return {k: (r["production_id"], r["state"]) for k, r in adopted(store, "web_version").items()}

    def assert_one_finished_production(self, store: BookStore, book: Path | None = None) -> None:
        self.assertEqual(web_requests(store), [FIRST])
        self.assertEqual(self.states(store), {"v0001": ("M0001", "已发布")})
        self.assertEqual(self.entries(book), ["v0001"])
        self.assertEqual(files_under(self.web(book) / "v0001"), FILES["a"])


class TestRequestComesFirst(RequestCase):
    def test_a_new_production_saves_its_request_before_anything_is_staged(self) -> None:
        store = self.open()
        self.assertIsNone(current_web_request(store))
        request = begin_web_request(store, **A)
        self.assertEqual(request, FIRST)
        self.assertEqual(current_web_request(store), FIRST)
        self.assertEqual(web_request_state(store, request), (REQUEST_UNFINISHED, None))
        self.assertEqual(self.entries(), [])
        version = store.get_adopted_artifact("book", artifact_kind="web_request")
        self.assertEqual((version.version_no, version.artifact_id), (1, "book"))

    def test_nothing_is_staged_or_published_without_a_saved_request(self) -> None:
        store = self.open()
        made_up = dict(FIRST)
        with self.assertRaisesRegex(WebRequestError, "还没有保存制作请求"):
            stage_requested_web(store, made_up, FILES["a"], **A)
        self.assertEqual(self.entries(), [])
        staged = stage_web(store, FILES["a"])  # 绕开请求自己暂存的，也发布不出去
        with self.assertRaisesRegex(WebRequestError, "还没有保存制作请求"):
            publish_requested_web(store, staged, made_up, **A, **RECORD)
        self.assertEqual(self.states(store), {})
        with self.assertRaisesRegex(WebRequestError, "没有可以继续的制作"):
            resume_web_request(store, **A)

    def test_killed_before_the_request_is_saved_leaves_no_trace(self) -> None:
        self.worker("make", "before_request")
        store = self.open()
        self.assertEqual(web_requests(store), [])
        self.assertEqual(self.entries(), [])
        self.assertEqual(make_once(store), "v0001")
        self.assert_one_finished_production(store)

    def test_killed_while_the_request_is_being_saved_leaves_no_trace(self) -> None:
        self.worker("make", "tx_before_commit")
        store = self.open()
        self.assertEqual(web_requests(store), [])
        self.assertEqual(self.entries(), [])
        self.assertEqual(begin_web_request(store, **A), FIRST)

    def test_killed_right_after_the_request_is_saved_keeps_the_same_id(self) -> None:
        for point in ("tx_after_commit", "after_request"):
            with self.subTest(point):
                self.setUp()
                self.worker("make", point)
                store = self.open()
                self.assertEqual(web_requests(store), [FIRST])
                self.assertEqual(web_request_state(store, FIRST), (REQUEST_UNFINISHED, None))
                self.assertEqual(self.entries(), [])
                for _ in range(3):  # 反复进来，不多发请求
                    self.assertEqual(resume_web_request(store, **A), (FIRST, REQUEST_UNFINISHED))
                self.assertEqual(web_requests(store), [FIRST])
                self.assertEqual(carry_on(store), "v0001")
                self.assert_one_finished_production(store)

    def test_a_failed_write_rolls_the_whole_request_back(self) -> None:
        store = self.open()
        # 新版已经添进去、换采用指针时写不进去：整笔退回，不留半份
        with mock.patch.object(store, "set_adopted_version_in_tx", side_effect=OSError("磁盘写不进去")):
            with self.assertRaises(OSError):
                begin_web_request(store, **A)
        self.assertEqual(store.list_artifact_versions("book", artifact_kind="web_request"), [])
        with self.assertRaises(ValueError):  # 登记处不收的内容同样整笔不存
            begin_web_request(store, snapshot_version_id=SNAPSHOT, input_digest="不是校验值")
        self.assertEqual(web_requests(store), [])
        self.assertIsNone(current_web_request(store))
        store.close()
        again = self.open()
        self.assertEqual(web_requests(again), [])
        self.assertEqual(begin_web_request(again, **A), FIRST)  # 号没有被那次失败占掉


class TestNewProductionOrTheSameOne(RequestCase):
    def test_a_new_production_is_refused_while_the_last_one_is_unfinished(self) -> None:
        self.worker("make", "after_request")
        store = self.open()
        with self.assertRaisesRegex(WebRequestError, "M0001.*未制完.*先继续"):
            begin_web_request(store, **A)
        with self.assertRaisesRegex(WebRequestError, "M0001"):
            begin_web_request(store, **B)  # 换了内容也不悄悄替换
        self.assertEqual(web_requests(store), [FIRST])
        store.close()

        self.worker("continue", "web_prepared")
        store = self.open()
        self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        with self.assertRaisesRegex(WebRequestError, "M0001.*准备发布.*先继续"):
            begin_web_request(store, **A)
        self.assertEqual(web_requests(store), [FIRST])
        self.assertEqual(carry_on(store), "v0001")
        self.assert_one_finished_production(store)

    def test_the_same_content_made_again_gets_a_new_id_and_a_new_version(self) -> None:
        store = self.open()
        self.assertEqual(make_once(store), "v0001")
        before = files_under(self.web() / "v0001")
        stamp = (self.web() / "v0001" / "index.html").stat().st_mtime_ns
        self.assertEqual(make_once(store), "v0002")
        self.assertEqual(web_requests(store), [FIRST, {"production_id": "M0002", **A}])
        self.assertEqual(self.states(store), {"v0001": ("M0001", "已发布"), "v0002": ("M0002", "已发布")})
        self.assertEqual(files_under(self.web() / "v0001"), before)
        self.assertEqual((self.web() / "v0001" / "index.html").stat().st_mtime_ns, stamp)
        self.assertEqual(files_under(self.web() / "v0002"), before)
        self.assertEqual(self.entries(), ["v0001", "v0002"])

    def test_a_finished_production_hands_back_its_own_version_without_a_new_request(self) -> None:
        store = self.open()
        make_once(store)
        store.close()
        store = self.open()
        for _ in range(2):
            self.assertEqual(resume_web_request(store, **A), (FIRST, REQUEST_PUBLISHED))
            self.assertEqual(recover_requested_web(store, FIRST, **A), "v0001")
            self.assertEqual(carry_on(store), "v0001")
        # 出完以后依据变了：这一次仍交回原版，不替换、不另开；要再写、再发布就拦
        self.assertEqual(resume_web_request(store, **B), (FIRST, REQUEST_PUBLISHED))
        self.assertEqual(carry_on(store, digest="b", files="b"), "v0001")
        with self.assertRaisesRegex(WebRequestError, "制作依据和开始时保存的不一样"):
            stage_requested_web(store, FIRST, FILES["b"], **B)
        staged = stage_web(store, FILES["b"])
        with self.assertRaisesRegex(WebRequestError, "制作依据和开始时保存的不一样"):
            publish_requested_web(store, staged, FIRST, **B, **RECORD)
        shutil.rmtree(staged)
        self.assert_one_finished_production(store)

    def test_an_old_request_is_not_taken_for_the_latest_one(self) -> None:
        store = self.open()
        make_once(store)
        make_once(store, files="b")
        latest = {"production_id": "M0002", **A}
        with self.assertRaisesRegex(WebRequestError, "M0001.*不是当前这一次.*M0002"):
            stage_requested_web(store, FIRST, FILES["a"], **A)
        with self.assertRaisesRegex(WebRequestError, "不是当前这一次"):
            recover_requested_web(store, FIRST, **A)
        staged = stage_web(store, FILES["a"])
        with self.assertRaisesRegex(WebRequestError, "不是当前这一次"):
            publish_requested_web(store, staged, FIRST, **A, **RECORD)
        shutil.rmtree(staged)
        self.assertEqual(current_web_request(store), latest)
        self.assertEqual(resume_web_request(store, **A), (latest, REQUEST_PUBLISHED))
        self.assertEqual(recover_requested_web(store, latest, **A), "v0002")
        self.assertEqual(self.entries(), ["v0001", "v0002"])
        self.assertEqual(files_under(self.web() / "v0001"), FILES["a"])
        self.assertEqual(files_under(self.web() / "v0002"), FILES["b"])

    def test_a_request_with_changed_fields_is_not_the_saved_one(self) -> None:
        store = self.open()
        begin_web_request(store, **A)
        for forged in ({**FIRST, "input_digest": DIGESTS["b"]}, {**FIRST, "snapshot_version_id": 2},
                       {**FIRST, "production_id": "M0009"}, {**FIRST, "extra": 1}):
            with self.assertRaisesRegex(WebRequestError, "不是当前这一次"):
                stage_requested_web(store, forged, FILES["a"], **A)
        self.assertEqual(self.entries(), [])

    def test_a_record_made_for_another_draft_version_is_not_recognised(self) -> None:
        store = self.open()
        begin_web_request(store, **A)
        # 绕开请求、用旧接口拿同一个号出了一版，底本版本却不是请求里的
        publish_web(store, stage_web(store, FILES["a"]), production_id="M0001",
                    snapshot_version_id=SNAPSHOT + 1, **RECORD)
        staged = stage_web(store, FILES["a"])
        for call in (
            lambda: resume_web_request(store, **A),
            lambda: recover_requested_web(store, FIRST, **A),
            lambda: stage_requested_web(store, FIRST, FILES["a"], **A),
            lambda: publish_requested_web(store, staged, FIRST, **A, **RECORD),
        ):
            with self.assertRaisesRegex(WebRequestError, "v0001 记的底本版本和制作 M0001 的请求不一样"):
                call()
        self.assertEqual(self.entries(), sorted(["v0001", staged.name]))

    def test_the_current_request_is_the_adopted_one_everywhere(self) -> None:
        store = self.open()
        make_once(store)
        make_once(store)
        first = store.list_artifact_versions("book", artifact_kind="web_request")[0]
        store.rollback_adopted_version("book", first.version_id, artifact_kind="web_request")
        self.assertEqual(current_web_request(store), FIRST)
        self.assertEqual(resume_web_request(store, **A), (FIRST, REQUEST_PUBLISHED))
        self.assertEqual(begin_web_request(store, **A)["production_id"], "M0003")  # 不撞用过的 M0002
        # 第三次还没制完时，明确把采用指针退回已经出完的第一次：能不能另开看的是采用的那一次，不是最后添的那一版
        store.rollback_adopted_version("book", first.version_id, artifact_kind="web_request")
        self.assertEqual(resume_web_request(store, **A), (FIRST, REQUEST_PUBLISHED))
        self.assertEqual(begin_web_request(store, **A)["production_id"], "M0004")
        self.assertEqual([r["production_id"] for r in web_requests(store)], ["M0001", "M0002", "M0003", "M0004"])

    def test_new_ids_avoid_every_id_already_used_in_the_book(self) -> None:
        store = self.open()
        # 直接用 publish_web 出过一版、碰巧占了 M0001 的，新请求让开
        publish_web(store, stage_web(store, FILES["a"]), production_id="M0001", snapshot_version_id=SNAPSHOT,
                    **RECORD)
        self.assertEqual(begin_web_request(store, **A)["production_id"], "M0002")
        ids = [r["production_id"] for r in web_requests(store)]
        self.assertEqual(len(ids), len(set(ids)))


class TestInterruptedAndResumed(RequestCase):
    def test_recovery_keeps_both_directories_when_the_target_matches(self) -> None:
        self.worker("make", "web_prepared")
        staged, = self.web().iterdir()
        shutil.copytree(staged, self.web() / "v0001")
        (staged / "pages/p1.png").unlink()
        before = files_under(self.web())
        store = self.open()
        for _ in range(2):
            with self.assertRaisesRegex(WebStoreError, "同时存在"):
                recover_requested_web(store, FIRST, **A)
            self.assertEqual(files_under(self.web()), before)
            self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        self.assertEqual(len(discard_unfinished_web(store, "v0001")), 2)
        self.assertEqual(make_once(store), "v0002")

    def test_killed_at_each_point_the_same_request_comes_back_as_the_same_version(self) -> None:
        for point in ("web_staged", "tx_before_commit", "web_prepared", "web_renamed", "web_published"):
            with self.subTest(point):
                self.setUp()
                self.worker("make", "after_request")
                self.worker("continue", point)
                store = self.open()
                self.assertEqual(web_requests(store), [FIRST])
                store.close()
                self.assertEqual(self.worker("continue"), "v0001")
                self.assertEqual(self.worker("continue"), "v0001")
                store = self.open()
                self.assert_one_finished_production(store)

    def test_killed_again_in_the_middle_of_recovery(self) -> None:
        self.worker("make", "web_prepared")
        store = self.open()
        self.assertEqual(web_request_state(store, FIRST)[0], REQUEST_PREPARED)
        store.close()
        # 重开后认回：目录已经改名，记“已发布”的那一笔提交前又被关
        self.worker("continue", "tx_before_commit")
        store = self.open()
        self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        self.assertEqual(self.entries(), ["v0001"])
        self.assertEqual(web_requests(store), [FIRST])
        store.close()
        self.assertEqual(self.worker("continue"), "v0001")
        self.assert_one_finished_production(self.open())

    def test_publishing_again_while_prepared_finishes_the_recorded_version(self) -> None:
        self.worker("make", "web_prepared")
        store = self.open()
        again = stage_web(store, FILES["a"])
        self.assertEqual(publish_requested_web(store, again, FIRST, **A, **RECORD), "v0001")
        self.assert_one_finished_production(store)

    def test_handing_in_the_recorded_staging_again_gives_the_version_it_became(self) -> None:
        """停在“准备发布”或刚改完名，原样拿记录里那份暂存重交：发布成了就交回版号，不把成功报成失败。"""
        for point in ("web_prepared", "web_renamed", "tx_before_commit"):
            with self.subTest(point):
                self.setUp()
                self.worker("make", "after_request")
                self.worker("continue", point)
                store = self.open()
                recorded = self.web() / adopted(store, "web_version").get("v0001", {}).get("staging", "没有记录")
                if point == "tx_before_commit":  # 连“准备发布”都没记上：手上那份暂存还在，照常发布
                    (recorded,) = (self.web() / name for name in self.stagings())
                for _ in range(2):
                    self.assertEqual(publish_requested_web(store, recorded, FIRST, **A, **RECORD), "v0001")
                self.assert_one_finished_production(store)

    def test_recorded_staging_rejects_changed_segments_or_figures(self) -> None:
        for field, changed in (
            ("segments", {"U0001": {"state": "译成", "translation_version_id": 2}}),
            ("figures", {"F0001": "原位"}),
        ):
            with self.subTest(field):
                self.setUp()
                self.worker("make", "after_request")
                self.worker("continue", "web_prepared")
                store = self.open()
                staged = self.web() / adopted(store, "web_version")["v0001"]["staging"]
                self.assertTrue(staged.is_dir())
                with self.assertRaisesRegex(WebStoreError, "内容不一样"):
                    publish_requested_web(store, staged, FIRST, **A, **{**RECORD, field: changed})
                self.assertEqual(adopted(store, "web_version")["v0001"][field], RECORD[field])

    def test_a_blocked_rename_then_the_same_staging_again(self) -> None:
        store = self.open()
        request = begin_web_request(store, **A)
        staged = stage_requested_web(store, request, FILES["a"], **A)
        with (staged / "index.html").open("rb"):  # 文件被占着，改名改不动
            with self.assertRaises(OSError):
                publish_requested_web(store, staged, request, **A, **RECORD)
        self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        self.assertEqual(publish_requested_web(store, staged, request, **A, **RECORD), "v0001")
        self.assertEqual(publish_requested_web(store, staged, request, **A, **RECORD), "v0001")
        self.assert_one_finished_production(store)

    def test_the_recorded_staging_does_not_vouch_for_a_damaged_version(self) -> None:
        self.worker("make", "web_published")
        store = self.open()
        recorded = self.web() / adopted(store, "web_version")["v0001"]["staging"]
        (self.web() / "v0001" / "index.html").write_bytes(b"changed")
        before = files_under(self.web())
        with self.assertRaisesRegex(WebStoreError, "v0001 的内容和发布时记下的不一样"):
            publish_requested_web(store, recorded, FIRST, **A, **RECORD)
        self.assertEqual(files_under(self.web()), before)

    def test_a_changed_basis_stops_the_resume_and_touches_nothing(self) -> None:
        self.worker("make", "after_request")
        store = self.open()
        with self.assertRaisesRegex(WebRequestError, "M0001 的制作依据和开始时保存的不一样"):
            resume_web_request(store, **B)  # 确认的缺项范围变了
        with self.assertRaisesRegex(WebRequestError, "M0001 的底本版本和开始时保存的不一样"):
            resume_web_request(store, snapshot_version_id=2, input_digest=DIGESTS["a"])
        with self.assertRaisesRegex(WebRequestError, "底本版本、制作依据"):
            stage_requested_web(store, FIRST, FILES["a"], snapshot_version_id=2, input_digest=DIGESTS["b"])
        for lookalike in (True, 1.0, "1"):  # 看着像 1 的也不算同一个底本版本
            with self.assertRaisesRegex(WebRequestError, "底本版本和开始时保存的不一样"):
                resume_web_request(store, snapshot_version_id=lookalike, input_digest=DIGESTS["a"])
        with self.assertRaises(WebRequestError):
            carry_on(store, digest="b")
        self.assertEqual(self.entries(), [])
        self.assertEqual(web_requests(store), [FIRST])
        # 同一范围重新明确给出，照原号办
        self.assertEqual(carry_on(store), "v0001")
        self.assert_one_finished_production(store)

    def test_a_changed_basis_does_not_recover_a_prepared_version(self) -> None:
        self.worker("make", "web_prepared")
        store = self.open()
        before = files_under(self.web())
        with self.assertRaisesRegex(WebRequestError, "制作依据和开始时保存的不一样"):
            recover_requested_web(store, FIRST, **B)
        with self.assertRaisesRegex(WebRequestError, "制作依据和开始时保存的不一样"):
            publish_requested_web(store, self.web() / self.stagings()[0], FIRST, **B, **RECORD)
        self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        self.assertEqual(files_under(self.web()), before)
        self.assertEqual(recover_requested_web(store, FIRST, **A), "v0001")
        self.assert_one_finished_production(store)

    def test_a_copied_book_carries_on_with_the_same_request(self) -> None:
        for point in ("after_request", "web_prepared", "web_renamed"):
            with self.subTest(point):
                self.setUp()
                self.worker("make", point)
                original = files_under(self.book)
                moved = self.tmp / "搬 走的书"
                shutil.copytree(self.book, moved)
                self.assertEqual(self.worker("continue", book=moved), "v0001")
                store = self.open(moved)
                self.assert_one_finished_production(store, moved)
                self.assertEqual(files_under(self.book), original)  # 原处没有被动过


class TestVoidedIdIsNotUsedAgain(RequestCase):
    def assert_dead(self, store: BookStore) -> None:
        """废号：不续办、不暂存、不发布，哪一样都不留下新东西。"""
        before = (self.entries(), self.states(store), web_requests(store))
        self.assertEqual(web_request_state(store, FIRST)[0], REQUEST_VOID)
        for content in (A, B):
            with self.assertRaisesRegex(WebRequestError, "M0001 已经作废.*另开一次新制作"):
                resume_web_request(store, **content)
        for name in ("a", "b"):  # 原内容、换内容都一样
            with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
                stage_requested_web(store, FIRST, FILES[name], **A)
            staged = stage_web(store, FILES[name])
            with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
                publish_requested_web(store, staged, FIRST, **A, **RECORD)
            shutil.rmtree(staged)
        with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
            recover_requested_web(store, FIRST, **A)
        with self.assertRaises(WebRequestError):
            carry_on(store)
        self.assertEqual((self.entries(), self.states(store), web_requests(store)), before)

    def assert_remade_under_a_new_id(self) -> None:
        store = self.open()
        self.assert_dead(store)
        self.assertEqual(make_once(store, files="b"), "v0002")
        store.close()
        store = self.open()
        self.assertEqual(web_requests(store), [FIRST, {"production_id": "M0002", **A}])
        states = self.states(store)
        self.assertEqual((states["v0001"], states["v0002"]), (("M0001", "作废"), ("M0002", "已发布")))
        self.assertEqual(files_under(self.web() / "v0002"), FILES["b"])
        self.assertEqual(recover_requested_web(store, {"production_id": "M0002", **A}, **A), "v0002")

    def test_after_the_half_made_version_is_lost(self) -> None:
        self.worker("make", "web_prepared")
        (staged,) = self.stagings()
        rmtree_safe(self.web() / staged)
        store = self.open()
        with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
            recover_requested_web(store, FIRST, **A)  # 认回途中发现两处都没了
        self.assertEqual(self.states(store), {"v0001": ("M0001", "作废")})
        self.assertEqual(self.entries(), [])
        store.close()
        self.assert_remade_under_a_new_id()

    def test_publishing_is_the_first_to_find_the_half_made_version_lost(self) -> None:
        """没先认回就再交：发布入口自己发现半份丢了，就此作废并拒绝，不给同一个号另开一版。"""
        for files in ("a", "b"):
            with self.subTest(files):
                self.setUp()
                self.worker("make", "web_prepared")
                (lost,) = self.stagings()
                rmtree_safe(self.web() / lost)
                store = self.open()
                staged = stage_web(store, FILES[files])
                with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
                    publish_requested_web(store, staged, FIRST, **A, **RECORD)
                self.assertEqual(self.states(store), {"v0001": ("M0001", "作废")})
                self.assertEqual(self.entries(), [staged.name])  # 没有出新版，手上的暂存也没被拿去用
                self.assertEqual(files_under(staged), FILES[files])
                self.assertEqual(web_requests(store), [FIRST])
                shutil.rmtree(staged)
                store.close()
                self.assert_remade_under_a_new_id()

    def test_two_stagings_of_one_request_do_not_become_two_versions(self) -> None:
        store = self.open()
        request = begin_web_request(store, **A)
        first = stage_requested_web(store, request, FILES["a"], **A)
        second = stage_requested_web(store, request, FILES["a"], **A)

        class Interrupted(Exception):
            pass

        def stop_once_prepared(point: str) -> None:
            if point == "web_prepared":
                raise Interrupted

        with self.assertRaises(Interrupted):
            publish_requested_web(store, first, request, fault_hook=stop_once_prepared, **A, **RECORD)
        shutil.rmtree(first)  # 记了“准备发布”的那一份丢了
        with self.assertRaisesRegex(WebRequestError, "M0001 已经作废"):
            publish_requested_web(store, second, request, **A, **RECORD)
        self.assertEqual(self.states(store), {"v0001": ("M0001", "作废")})
        self.assertEqual(self.entries(), [second.name])
        self.assertEqual(web_requests(store), [FIRST])

    def test_after_the_half_made_version_is_set_aside(self) -> None:
        self.worker("make", "web_renamed")
        (self.web() / "v0001" / "pages" / "p1.png").write_bytes(b"broken!!")
        store = self.open()
        with self.assertRaisesRegex(WebStoreError, "v0001 的内容和发布时记下的不一样"):
            recover_requested_web(store, FIRST, **A)  # 改坏的半份：停住，不认，不作废
        again = stage_web(store, FILES["a"])
        with self.assertRaisesRegex(WebStoreError, "v0001 的内容和发布时记下的不一样"):
            publish_requested_web(store, again, FIRST, **A, **RECORD)  # 再交也一样，不另开一版
        shutil.rmtree(again)
        self.assertEqual(self.states(store), {"v0001": ("M0001", "准备发布")})
        self.assertEqual(web_request_state(store, FIRST)[0], REQUEST_PREPARED)
        with self.assertRaisesRegex(WebRequestError, "先继续"):
            begin_web_request(store, **A)
        (aside,) = discard_unfinished_web(store, "v0001")
        kept = files_under(aside)
        self.assertEqual(kept["pages/p1.png"], b"broken!!")
        store.close()
        self.assert_remade_under_a_new_id()
        self.assertEqual(files_under(aside), kept)  # 隔离出去的原件还在


class TestPublishedVersionOfARequest(RequestCase):
    def test_a_damaged_published_version_is_reported_and_left_alone(self) -> None:
        store = self.open()
        make_once(store)
        (self.web() / "v0001" / "index.html").write_bytes(b"changed")
        before = files_under(self.web())
        with self.assertRaisesRegex(WebStoreError, "v0001 的内容和发布时记下的不一样"):
            recover_requested_web(store, FIRST, **A)
        with self.assertRaisesRegex(WebRequestError, "不再另写暂存"):
            stage_requested_web(store, FIRST, FILES["a"], **A)
        self.assertEqual(files_under(self.web()), before)
        self.assertEqual(web_requests(store), [FIRST])

    def test_a_lost_published_folder_is_put_back_by_the_same_request(self) -> None:
        store = self.open()
        make_once(store)
        shutil.rmtree(self.web() / "v0001")
        with self.assertRaisesRegex(WebStoreError, "v0001"):
            recover_requested_web(store, FIRST, **A)
        with self.assertRaisesRegex(WebStoreError, "已经出过 v0001"):  # 放回去的必须是原样
            publish_requested_web(store, stage_requested_web(store, FIRST, FILES["b"], **A), FIRST, **A, **RECORD)
        for leftover in self.stagings():
            shutil.rmtree(self.web() / leftover)
        staged = stage_requested_web(store, FIRST, FILES["a"], **A)
        self.assertEqual(publish_requested_web(store, staged, FIRST, **A, **RECORD), "v0001")
        self.assert_one_finished_production(store)

    def test_the_request_supplies_the_id_and_the_draft_version_of_the_record(self) -> None:
        store = self.open()
        make_once(store)
        record = adopted(store, "web_version")["v0001"]
        self.assertEqual((record["production_id"], record["snapshot_version_id"]), ("M0001", SNAPSHOT))
        self.assertEqual(set(record), {"web_version", "state", "production_id", "staging", "snapshot_version_id",
                                       "segments", "figures", "files"})
        self.assertEqual(set(current_web_request(store)), {"production_id", "snapshot_version_id", "input_digest"})


class TestProductionDigest(unittest.TestCase):
    def test_the_same_basis_gives_the_same_digest_however_it_is_built(self) -> None:
        one = {"书名": "甲", "段": [{"号": "U0001", "版": 3}], "图": {"U0021": "裁图"}, "比例": 0.03, "确认": None}
        other = {"确认": None, "比例": 0.03, "图": {"U0021": "裁图"}, "段": [{"版": 3, "号": "U0001"}], "书名": "甲"}
        self.assertEqual(production_digest(one), production_digest(other))
        self.assertRegex(production_digest(one), r"\A[0-9a-f]{64}\Z")

    def test_any_change_gives_another_digest(self) -> None:
        base = {"书名": "甲", "段": ["U0001", "U0002"], "没校完": [], "确认": []}
        changed = [
            {**base, "书名": "乙"},
            {**base, "段": ["U0002", "U0001"]},  # 次序也算
            {**base, "没校完": ["U0021"]},
            {**base, "确认": ["U0021"]},
            {**base, "多一样": 0},
        ]
        digests = {production_digest(base), *(production_digest(c) for c in changed)}
        self.assertEqual(len(digests), len(changed) + 1)

    def test_values_that_cannot_be_recomputed_are_refused(self) -> None:
        loop: list = []
        loop.append(loop)
        for bad in ({"时刻": float("nan")}, {"比例": float("inf")}, {1: "键不是字符串"}, {"集合": {1, 2}},
                    {"字节": b"x"}, {"路径": Path("book")}, {"嵌套": [{"深处": object()}]},
                    {"套住自己": loop}, {"半个字": "\ud800"}, {"大数": 10 ** 5000}):
            with self.assertRaises(WebRequestError, msg=str(next(iter(bad)))):
                production_digest(bad)


if __name__ == "__main__":
    unittest.main()
