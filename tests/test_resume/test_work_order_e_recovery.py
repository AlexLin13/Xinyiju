"""译文新版、落笔记录、网页目录的存取和强关恢复。"""

from __future__ import annotations

import os
import hashlib
import shutil
import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path

from tests.helpers import make_temp_dir, rmtree_safe
from tests.test_resume.e_store_worker import WEB_FILES, WEB_RECORD, apply_once
from xinyiju.d_draft import adopted, writing
from xinyiju.e_store import (
    StaleTranslationError,
    WebStoreError,
    discard_unfinished_web,
    publish_web,
    recover_web,
    save_revised_translation,
    stage_web,
    web_dir,
)
from xinyiju.storage import BookStore

WORKER = Path(__file__).with_name("e_store_worker.py")
FIRST = {"segment_id": "U0001", "translation": "第一稿假译。",
         "new_names": [{"source": "Aldenbrook", "translation": "奥尔登布鲁克"}]}


def files_under(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("e_store_")
        self.addCleanup(rmtree_safe, self.tmp)
        self.book = self.tmp / "book"
        store = BookStore.create_book(
            self.book, book_id="b", title="b", selected_connector_name="fake_main",
            selected_model="fake-m1", budget_limit_micros=1_000,
        )
        store.save_and_adopt_artifact(artifact_id="U0001", artifact_kind="translation", content=FIRST)
        store.close()

    def open(self) -> BookStore:
        store = BookStore.open_book(self.book)
        self.addCleanup(store.close)
        return store

    def kill(self, job: str, kill_at: str) -> None:
        cmd = [sys.executable, str(WORKER), "--book-dir", str(self.book), "--job", job, "--kill-at", kill_at]
        done = subprocess.run(cmd, capture_output=True, timeout=60.0)
        self.assertEqual(done.returncode, 99, done.stderr.decode("utf-8", "replace"))

    def publish(self, store: BookStore, files=None, production: str = "job-1", **record) -> str:
        return publish_web(store, stage_web(store, files or WEB_FILES), production_id=production,
                           **{**WEB_RECORD, **record})

    def states(self, store: BookStore) -> dict[str, str]:
        return {k: r["state"] for k, r in adopted(store, "web_version").items()}

    def prepared_then_staging_lost(self) -> BookStore:
        """记了“准备发布”就被关，暂存目录随后也没了。"""
        self.kill("web", "web_prepared")
        (staged,) = (self.book / "web").iterdir()
        rmtree_safe(staged)
        return self.open()


class TestRevisedTranslation(StoreCase):
    def test_revision_is_a_new_version_of_the_same_kind_and_keeps_new_names(self) -> None:
        store = self.open()
        base = store.get_adopted_artifact("U0001", artifact_kind="translation")
        apply_once(store, base.version_id)
        versions = store.list_artifact_versions("U0001", artifact_kind="translation")
        self.assertEqual([v.content for v in versions], [FIRST, {**FIRST, "translation": "改过的假译。"}])
        self.assertEqual(versions[-1].basis_versions, base.basis_versions)
        current = store.get_adopted_artifact("U0001", artifact_kind="translation")
        self.assertEqual(current.version_id, versions[-1].version_id)
        record = adopted(store, "translation_apply")["a1"]
        self.assertEqual((record["before_version_id"], record["after_version_id"]),
                         (base.version_id, current.version_id))

    def test_stale_base_or_empty_text_is_refused_and_nothing_is_written(self) -> None:
        store = self.open()
        base = store.get_adopted_artifact("U0001", artifact_kind="translation").version_id
        apply_once(store, base)
        for error, kwargs in (
            (StaleTranslationError, {"base_version_id": base, "translation": "旧稿上改的。"}),
            (ValueError, {"base_version_id": base + 999, "translation": " "}),
        ):
            with self.assertRaises(error):
                with writing(store) as w:
                    save_revised_translation(w, segment_id="U0001", **kwargs)
        self.assertEqual(len(store.list_artifact_versions("U0001", artifact_kind="translation")), 2)

    def test_killed_before_commit_leaves_neither_half(self) -> None:
        self.kill("apply", "before_commit")
        store = self.open()
        self.assertEqual(store.get_adopted_artifact("U0001", artifact_kind="translation").content, FIRST)
        self.assertEqual(adopted(store, "translation_apply"), {})

    def test_killed_after_commit_keeps_both_halves(self) -> None:
        self.kill("apply", "after_commit")
        store = self.open()
        current = store.get_adopted_artifact("U0001", artifact_kind="translation")
        self.assertEqual(current.content["translation"], "改过的假译。")
        self.assertEqual(adopted(store, "translation_apply")["a1"]["after_version_id"], current.version_id)


class TestWebVersions(StoreCase):
    def test_versions_are_kept_side_by_side_and_copied_with_the_book(self) -> None:
        store = self.open()
        self.assertEqual(self.publish(store), "v0001")
        second = {**WEB_FILES, "index.html": b"<!doctype html><p>2</p>"}
        self.assertEqual(self.publish(store, second, "job-2"), "v0002")
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
        self.assertEqual(files_under(web_dir(store) / "v0002"), second)
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001", "v0002"])
        records = adopted(store, "web_version")
        self.assertEqual({k: r["state"] for k, r in records.items()}, {"v0001": "已发布", "v0002": "已发布"})
        self.assertEqual(records["v0001"]["segments"], WEB_RECORD["segments"])

        store.prepare_for_backup()
        moved = self.tmp / "moved"
        self.book.rename(moved)
        copied = BookStore.open_book(moved)
        self.addCleanup(copied.close)
        self.assertEqual(files_under(web_dir(copied) / "v0001"), WEB_FILES)

    def test_losing_the_web_folder_does_not_lose_the_book_and_it_can_be_remade(self) -> None:
        store = self.open()
        self.publish(store)
        rmtree_safe(web_dir(store))
        self.assertEqual(recover_web(store), [])
        self.assertEqual(store.get_adopted_artifact("U0001", artifact_kind="translation").content, FIRST)
        self.assertEqual(self.publish(store, production="job-2"), "v0002")
        self.assertEqual(files_under(web_dir(store) / "v0002"), WEB_FILES)

    def test_only_folders_staged_inside_the_book_can_be_published(self) -> None:
        store = self.open()
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "index.html").write_bytes(b"x")
        with self.assertRaises(WebStoreError):
            publish_web(store, outside, production_id="job-1", **WEB_RECORD)
        with self.assertRaises(WebStoreError):
            stage_web(store, {"../escape.html": b"x", "index.html": b"x"})
        with self.assertRaises(WebStoreError):
            stage_web(store, {"page.html": b"x"})
        self.assertEqual(adopted(store, "web_version"), {})

    def test_a_published_folder_that_was_altered_is_not_taken_for_the_unfinished_one(self) -> None:
        self.kill("web", "web_renamed")
        (self.book / "web" / "v0001" / "index.html").write_bytes(b"tampered")
        store = self.open()
        with self.assertRaises(WebStoreError):
            recover_web(store)
        self.assertEqual(adopted(store, "web_version")["v0001"]["state"], "准备发布")

    def killed_then_finished(self, kill_at: str) -> None:
        """关在 kill_at，重开后认回同一版：版号、文件、记录都和没关过一样。"""
        self.kill("web", kill_at)
        store = self.open()
        self.assertEqual(recover_web(store), ["v0001"])
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001"])
        self.assertEqual(
            {k: r["state"] for k, r in adopted(store, "web_version").items()}, {"v0001": "已发布"}
        )
        self.assertEqual(recover_web(store), [])

    def test_killed_after_the_record_and_before_the_rename(self) -> None:
        self.killed_then_finished("web_prepared")

    def test_killed_after_the_rename_and_before_the_record(self) -> None:
        self.killed_then_finished("web_renamed")

    def killed_then_published_again(self, kill_at: str) -> None:
        """重开后不先调恢复、直接重做重发：还是 v0001，不多出一版。"""
        self.kill("web", kill_at)
        store = self.open()
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir() if p.name.startswith("v")), ["v0001"])
        self.assertEqual(
            {k: r["state"] for k, r in adopted(store, "web_version").items()}, {"v0001": "已发布"}
        )

    def test_publishing_again_after_the_record_was_prepared(self) -> None:
        self.killed_then_published_again("web_prepared")

    def test_publishing_again_after_the_rename(self) -> None:
        self.killed_then_published_again("web_renamed")

    def test_resubmitting_one_production_gives_its_own_version_back(self) -> None:
        """同一次制作重复提交只得原版，一个目录也不多；中间隔了新制作也不串。"""
        store = self.open()
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001"])
        self.assertEqual(self.publish(store, production="job-2"), "v0002")
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(self.publish(store, production="job-2"), "v0002")
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001", "v0002"])

    def test_each_new_production_is_a_new_version_even_when_nothing_changed(self) -> None:
        store = self.open()
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(self.publish(store, production="job-2"), "v0002")
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES, "旧版不动")
        self.assertEqual(files_under(web_dir(store) / "v0002"), WEB_FILES, "两版逐字节相同")
        # 文件一样、记的东西变了（换了一版译文）：新制作照样另出一版
        changed = {"U0001": {"state": "没校完", "translation_version_id": 1}}
        self.assertEqual(self.publish(store, production="job-3", segments=changed), "v0003")
        self.assertEqual(self.publish(store, production="job-4"), "v0004")

    def test_one_production_cannot_come_back_with_different_content(self) -> None:
        store = self.open()
        self.publish(store)
        for kwargs in ({"files": {**WEB_FILES, "index.html": b"other"}},
                       {"segments": {"U0001": {"state": "没校完", "translation_version_id": 1}}}):
            with self.assertRaisesRegex(WebStoreError, "制作号"):
                self.publish(store, **kwargs)
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
        self.assertEqual(self.states(store), {"v0001": "已发布"})

    def test_a_blank_production_id_is_refused(self) -> None:
        store = self.open()
        with self.assertRaisesRegex(WebStoreError, "制作号"):
            self.publish(store, production=" ")
        self.assertEqual(adopted(store, "web_version"), {})

    def test_resubmitting_after_the_published_folder_was_lost_puts_the_same_version_back(self) -> None:
        store = self.open()
        self.publish(store)
        rmtree_safe(web_dir(store) / "v0001")
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)

    def test_resubmitting_over_an_altered_published_folder_is_reported_and_left_alone(self) -> None:
        store = self.open()
        self.publish(store)
        (web_dir(store) / "v0001" / "index.html").write_bytes(b"tampered")
        with self.assertRaisesRegex(WebStoreError, "v0001"):
            self.publish(store)
        self.assertEqual((web_dir(store) / "v0001" / "index.html").read_bytes(), b"tampered")
        self.assertEqual(self.publish(store, production="job-2"), "v0002")

    def test_names_that_would_land_on_one_file_are_refused_before_writing(self) -> None:
        store = self.open()
        for extra in ("INDEX.HTML", "Pages/p2.png", "pages/P1.PNG", "index.html/x", "PAGES", "index.html.",
                      "a /x", "nul", "pages/CON.txt", "a?.png"):
            with self.assertRaises(WebStoreError, msg=extra):
                stage_web(store, {**WEB_FILES, extra: b"x"})
        self.assertFalse(web_dir(store).exists() and list(web_dir(store).iterdir()), "一个字节也不该写下去")

    def test_killed_with_only_a_staged_folder_leaves_no_version(self) -> None:
        self.kill("web", "web_staged")
        store = self.open()
        self.assertEqual(recover_web(store), [])
        self.assertEqual(list(web_dir(store).iterdir()), [], "已退出进程留下的临时目录要清掉")
        self.assertEqual(adopted(store, "web_version"), {})
        self.assertEqual(self.publish(store), "v0001")
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)

    def test_a_prepared_version_whose_staging_is_lost_is_voided(self) -> None:
        store = self.prepared_then_staging_lost()
        self.assertEqual(recover_web(store), [])
        self.assertEqual(self.states(store), {"v0001": "作废"})
        self.assertEqual(self.publish(store), "v0002")
        self.assertEqual(files_under(web_dir(store) / "v0002"), WEB_FILES)
        self.assertEqual(self.states(store), {"v0001": "作废", "v0002": "已发布"})

    def test_publishing_does_not_give_its_own_staging_to_an_unfinished_version(self) -> None:
        """文件一样、记的东西不同：手上这份暂存不能被恢复拿去补上一版。"""
        store = self.prepared_then_staging_lost()
        changed = {"U0001": {"state": "没校完", "translation_version_id": 1}}
        # 同号不能换段依据。另一制作仍须保住自己的暂存，并成功得到下一版。
        with self.assertRaisesRegex(WebStoreError, "制作号"):
            self.publish(store, segments=changed)
        self.assertEqual(self.states(store), {"v0001": "作废"})
        self.assertEqual(self.publish(store, production="job-2", segments=changed), "v0002")
        self.assertEqual(self.states(store), {"v0001": "作废", "v0002": "已发布"})
        self.assertEqual(adopted(store, "web_version")["v0002"]["segments"], changed)

    def test_recovery_leaves_the_staging_of_a_running_process_alone(self) -> None:
        store = self.open()
        staged = stage_web(store, WEB_FILES)
        self.assertEqual(recover_web(store), [])
        self.assertEqual(files_under(staged), WEB_FILES)
        self.assertEqual(publish_web(store, staged, production_id="job-1", **WEB_RECORD), "v0001")

    def test_a_new_version_number_skips_folders_already_on_disk(self) -> None:
        store = self.open()
        stray = web_dir(store) / "v0003"
        stray.mkdir(parents=True)
        (stray / "index.html").write_bytes(b"stray")
        self.assertEqual(self.publish(store), "v0004")
        self.assertEqual(files_under(stray), {"index.html": b"stray"})


class TestOneProductionAcrossInterruptions(StoreCase):
    """同一次制作在三处断掉：重开后反复恢复、反复提交都只有原版；中间插一次新制作也不串。"""

    POINTS = ("web_prepared", "web_renamed", "web_published")

    def reset(self) -> None:
        self.doCleanups()
        self.setUp()

    def test_repeated_recovery_and_resubmission(self) -> None:
        for point in self.POINTS:
            with self.subTest(point):
                self.reset()
                self.kill("web", point)
                store = self.open()
                recover_web(store)
                self.assertEqual(recover_web(store), [])
                self.assertEqual([self.publish(store), self.publish(store)], ["v0001", "v0001"])
                self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001"])
                self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
                self.assertEqual(self.states(store), {"v0001": "已发布"})

    def test_a_new_production_in_between_does_not_get_mixed_up(self) -> None:
        other = {**WEB_FILES, "index.html": b"<!doctype html><p>other</p>"}
        for point in self.POINTS:
            for files in (WEB_FILES, other):
                with self.subTest(point, same_bytes=files is WEB_FILES):
                    self.reset()
                    self.kill("web", point)
                    store = self.open()
                    self.assertEqual(self.publish(store, files, "job-2"), "v0002")
                    self.assertEqual(self.publish(store), "v0001")
                    self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
                    self.assertEqual(files_under(web_dir(store) / "v0002"), files)
                    self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001", "v0002"])


class TestOwnStaging(StoreCase):
    """恢复只认领本次记下的那份暂存；别人手上内容相同的目录不许拿。"""

    def test_unrecognised_dead_staging_is_not_removed_or_moved(self) -> None:
        store = self.open()
        for suffix in ("deadbeef", "a" * 32):
            foreign = web_dir(store) / f".staging-1-{suffix}"
            foreign.mkdir(parents=True)
            (foreign / "unknown.txt").write_bytes(b"kept")
            with mock.patch("xinyiju.e_store._is_pid_alive", return_value=False):
                self.assertEqual(recover_web(store), [])
            self.assertEqual(files_under(foreign), {"unknown.txt": b"kept"})

    def test_owned_orphan_is_kept_outside_web_including_extra_files(self) -> None:
        self.kill("web", "web_staged")
        store = self.open()
        staged, = web_dir(store).iterdir()
        (staged / "unknown.txt").write_bytes(b"kept")
        self.assertEqual(recover_web(store), [])
        self.assertEqual(list(web_dir(store).iterdir()), [])
        self.assertEqual(files_under(self.book / (".quarantine-web" + staged.name)),
                         {**WEB_FILES, "unknown.txt": b"kept"})

    def test_missing_picture_after_check_is_not_recorded_as_the_intended_content(self) -> None:
        store = self.open()
        expected = {k: hashlib.sha256(v).hexdigest() for k, v in WEB_FILES.items()}
        staged = stage_web(store, WEB_FILES)
        (staged / "pages/p1.png").unlink()
        with self.assertRaisesRegex(WebStoreError, "pages/p1.png"):
            publish_web(store, staged, production_id="job-1", expected_digests=expected, **WEB_RECORD)
        self.assertEqual(self.states(store), {})
        self.assertFalse((web_dir(store) / "v0001").exists())

    def test_a_live_folder_with_the_same_bytes_is_not_claimed(self) -> None:
        store = self.prepared_then_staging_lost()
        live = stage_web(store, WEB_FILES)
        self.assertEqual(recover_web(store), [])
        self.assertEqual(files_under(live), WEB_FILES)
        self.assertEqual(self.states(store), {"v0001": "作废"})
        self.assertEqual(publish_web(store, live, production_id="job-2", **WEB_RECORD), "v0002")
        # 丢了暂存的那一次再交上来：作废的版号不复用
        self.assertEqual(self.publish(store), "v0003")

    def test_its_own_folder_is_claimed_and_the_other_stays(self) -> None:
        self.kill("web", "web_prepared")
        store = self.open()
        live = stage_web(store, WEB_FILES)
        self.assertEqual(recover_web(store), ["v0001"])
        self.assertEqual(files_under(live), WEB_FILES)

    def test_another_productions_folder_cannot_be_published_as_a_new_one(self) -> None:
        self.kill("web", "web_prepared")
        (staged,) = (self.book / "web").iterdir()
        store = self.open()
        with self.assertRaisesRegex(WebStoreError, "另一次制作"):
            publish_web(store, staged, production_id="job-2", **WEB_RECORD)
        self.assertEqual(self.states(store), {"v0001": "已发布"})
        self.assertEqual(self.publish(store), "v0001")

    def test_a_rename_blocked_once_is_retried_into_the_same_version(self) -> None:
        store = self.open()
        self.publish(store, production="job-0")
        with mock.patch("xinyiju.e_store.os.rename", side_effect=PermissionError("占用")):
            with self.assertRaises(PermissionError):
                self.publish(store)
        self.assertEqual(self.states(store), {"v0001": "已发布", "v0002": "准备发布"})
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)
        self.assertEqual(self.publish(store), "v0002")
        self.assertEqual(files_under(web_dir(store) / "v0002"), WEB_FILES)
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir() if p.name.startswith("v")),
                         ["v0001", "v0002"])

    @unittest.skipUnless(os.name == "nt", "目录里有打开的文件就改不了名，是 Windows 的行为")
    def test_a_file_held_open_blocks_the_rename_and_the_retry_keeps_the_number(self) -> None:
        store = self.open()
        staged = stage_web(store, WEB_FILES)
        with (staged / "index.html").open("rb"):
            with self.assertRaises(OSError):
                publish_web(store, staged, production_id="job-1", **WEB_RECORD)
        self.assertEqual(publish_web(store, staged, production_id="job-1", **WEB_RECORD), "v0001")
        self.assertEqual(sorted(p.name for p in web_dir(store).iterdir()), ["v0001"])


class TestBrokenHalfPublished(StoreCase):
    """半发布缺图或改坏：明说、不认、不删；隔离作废以后另出一版。"""

    def test_target_and_original_staging_together_are_kept_until_discard(self) -> None:
        self.kill("web", "web_prepared")
        store = self.open()
        staged, = web_dir(store).iterdir()
        target = web_dir(store) / "v0001"
        shutil.copytree(staged, target)
        (staged / "unknown.txt").write_bytes(b"only here")
        before = self.everything()
        for _ in range(2):
            with self.assertRaisesRegex(WebStoreError, "同时存在"):
                recover_web(store)
            self.assertEqual(self.everything(), before)
            self.assertEqual(self.states(store), {"v0001": "准备发布"})
        moved = discard_unfinished_web(store, "v0001")
        self.assertEqual(len(moved), 2)
        self.assertEqual(sorted(b for folder in moved for b in files_under(folder).values()), sorted(before.values()))
        self.assertEqual(self.publish(store, production="job-2"), "v0002")

    def test_lost_staging_cannot_change_files_after_an_interrupted_new_production(self) -> None:
        store = self.prepared_then_staging_lost()
        self.assertEqual(recover_web(store), [])
        store.close()
        worker = [sys.executable, str(WORKER), "--book-dir", str(self.book), "--job", "web",
                  "--production", "job-2", "--kill-at", "web_renamed"]
        self.assertEqual(subprocess.run(worker, capture_output=True, timeout=60).returncode, 99)
        store = self.open()
        with self.assertRaisesRegex(WebStoreError, "制作号"):
            self.publish(store, files={**WEB_FILES, "index.html": b"changed"})
        self.assertEqual(self.states(store), {"v0001": "作废", "v0002": "已发布"})
        self.assertEqual(files_under(web_dir(store) / "v0002"), WEB_FILES)
        self.assertEqual(self.publish(store), "v0003")

    def everything(self) -> dict[str, bytes]:
        return files_under(self.book / "web")

    def assert_blocked_then_discarded(self, store: BookStore) -> None:
        before = self.everything()
        for _ in range(2):
            with self.assertRaisesRegex(WebStoreError, "v0001.*discard_unfinished_web"):
                recover_web(store)
        for production in ("job-1", "job-2"):
            with self.assertRaisesRegex(WebStoreError, "v0001"):
                self.publish(store, production=production)
        self.assertEqual(self.states(store), {"v0001": "准备发布"})
        kept = self.everything()
        self.assertEqual({k: kept[k] for k in before}, before, "原有文件一个不动")

        moved = discard_unfinished_web(store, "v0001")
        self.assertTrue(moved)
        self.assertTrue(all(p.name.startswith(".quarantine-v0001-") for p in moved))
        self.assertFalse((web_dir(store) / "v0001").exists())
        self.assertEqual(
            sorted(data for p in moved for data in files_under(p).values()), sorted(before.values()),
            "挪走的正是原来那些字节",
        )
        self.assertEqual(self.states(store), {"v0001": "作废"})
        self.assertEqual([recover_web(store), recover_web(store)], [[], []])
        for change in ({"files": {**WEB_FILES, "index.html": b"new"}},
                       {"snapshot_version_id": 2}, {"figures": {"U0002": "整页"}}):
            with self.assertRaisesRegex(WebStoreError, "制作号"):
                self.publish(store, **change)
            self.assertEqual(self.states(store), {"v0001": "作废"})
        self.assertEqual(self.publish(store), "v0002")
        self.assertEqual(self.publish(store, production="job-9"), "v0003")
        for folder in moved:
            self.assertTrue(folder.is_dir(), "隔离起来的东西后面的发布和清理都不删")

    def test_a_picture_missing_after_the_rename(self) -> None:
        self.kill("web", "web_renamed")
        (self.book / "web" / "v0001" / "pages" / "p1.png").unlink()
        (self.book / "web" / "v0001" / "unknown.txt").write_bytes(b"who put this here")
        store = self.open()
        self.assert_blocked_then_discarded(store)
        (moved,) = [p for p in web_dir(store).iterdir() if p.name.startswith(".quarantine-")]
        self.assertEqual(files_under(moved), {"index.html": WEB_FILES["index.html"],
                                              "unknown.txt": b"who put this here"})

    def test_a_staged_folder_altered_before_the_rename_is_never_renamed(self) -> None:
        self.kill("web", "web_prepared")
        (staged,) = (self.book / "web").iterdir()
        (staged / "index.html").write_bytes(b"tampered")
        store = self.open()
        with self.assertRaises(WebStoreError):
            recover_web(store)
        self.assertTrue(staged.is_dir(), "进程已退出，但记录还指着它，不许当临时目录清掉")
        self.assertFalse((web_dir(store) / "v0001").exists())
        self.assert_blocked_then_discarded(store)

    def test_a_discard_stopped_halfway_can_be_run_again(self) -> None:
        self.kill("web", "web_renamed")
        (self.book / "web" / "v0001" / "pages" / "p1.png").unlink()
        store = self.open()
        with mock.patch("xinyiju.e_store.os.rename", side_effect=PermissionError("占用")):
            with self.assertRaises(PermissionError):
                discard_unfinished_web(store, "v0001")
        self.assertEqual(self.states(store), {"v0001": "准备发布"})
        self.assertEqual(len(discard_unfinished_web(store, "v0001")), 1)
        self.assertEqual(self.states(store), {"v0001": "作废"})

    def test_only_an_unfinished_version_can_be_discarded(self) -> None:
        store = self.open()
        self.publish(store)
        for name in ("v0001", "v0009"):
            with self.assertRaises(WebStoreError):
                discard_unfinished_web(store, name)
        self.assertEqual(files_under(web_dir(store) / "v0001"), WEB_FILES)


if __name__ == "__main__":
    unittest.main()
