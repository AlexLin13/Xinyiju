"""改书以后的各版网页：断了只补缺的、丢了的旧版照原依据重做、搬家以后也行、整版退回、没有依据的明说。

真出网页，看磁盘上的文件；书和小件都从 r_books 来。预计 20 秒以内。
"""

from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path

from tests.e_publish_books import FIVE, UNTRANSLATED, open_translated
from tests.helpers import make_temp_dir, rmtree_safe
from tests.r_books import FiveCase
from tests.test_integration.test_e_publish import Broken, break_at, files_of, version, web_names
from xinyiju import book_app, commission, e_store, edition, r_edit, r_make, r_state
from xinyiju.d_draft import adopted
from xinyiju.e_publish import NeedsConfirmation, WebPending
from xinyiju.storage import BookStore


class TestVersions(FiveCase):
    def test_broken_off_anywhere_only_the_missing_one_is_made(self) -> None:
        for point in ("改完没制", "web_staged", "web_prepared", "web_renamed"):
            with self.subTest(point):
                store = self.book()
                r_edit.edit(store, [self.look(store, "U0002", "读者改的。")])
                if point != "改完没制":
                    with self.assertRaises(Broken):
                        r_make.make(store, fault_hook=break_at(point))
                store = self.reopen(store)
                if point != "改完没制":
                    with self.assertRaises(WebPending):  # 没制完以前不许再改，免得依据半路变了
                        r_edit.edit(store, [self.look(store, "U0001", "抢着改。")])
                made = r_make.make(store)
                self.assertEqual((made.web_version, made.production_id), ("v0002", "M0002"))
                self.assertIsNone(r_make.make(store))
                self.assertEqual([n for n in web_names(store) if n.startswith("v")], ["v0001", "v0002"])
                self.assertEqual(len(e_store.web_requests(store)), 2)

    def test_moved_folder_restores_lost_versions_and_goes_back(self) -> None:
        store = self.book()
        first = files_of(version(store, "v0001"))
        r_edit.edit(store, [self.look(store, "U0002", "第一回改。"), self.look(store, "U0005", "But one government.", "改原文")])
        r_make.make(store)
        second = files_of(version(store, "v0002"))
        r_edit.edit(store, [self.look(store, "U0004", do="拆", source_from="I am but too ready")])
        with self.assertRaises(NeedsConfirmation) as asked:
            r_make.make(store)
        r_make.make(store, confirm=asked.exception.token)
        # 整夹拷到别处，原处删掉
        root = make_temp_dir("moved_")
        self.addCleanup(rmtree_safe, root)
        old = Path(store.book_dir)
        store.close()
        shutil.copytree(old, root / "书")
        rmtree_safe(old)
        store = BookStore.open_book(root / "书")
        self.addCleanup(store.close)
        current = r_state.stamps(edition.current(store))
        for name, was, expected_new in (("v0001", first, "v0004"), ("v0002", second, "v0005")):
            shutil.rmtree(version(store, name))
            restored = r_make.restore(store, name)
            self.assertIsNotNone(restored)
            self.assertEqual(restored.web_version, expected_new)
            self.assertEqual(files_of(version(store, expected_new)), was)
            self.assertFalse(version(store, name).exists())  # 不覆写或冒充旧目录号
            self.assertIsNone(r_make.restore(store, expected_new))  # 完好的已恢复目录核验无误不动
        self.assertFalse(r_state.waiting(store))  # 另号恢复旧版不回退现稿进度
        # 现稿一段一版都没有换回去；读书默认打开的仍是照现稿出的那一版，不是刚找回来的旧版
        self.assertEqual(r_state.stamps(edition.current(store)), current)
        self.assertEqual(book_app._web_facts(store)["entry"].parent.name, "v0003")
        from xinyiju import bookshelf
        self.assertEqual(bookshelf.brief(store)["current"], "v0003")
        hist = {h["version"]: h for h in r_make.history(store)}
        self.assertEqual((hist["v0004"]["restored_from"], hist["v0001"]["restored_as"]), ("v0001", ["v0004"]))
        self.assertEqual((hist["v0005"]["restored_from"], hist["v0002"]["restored_as"]), ("v0002", ["v0005"]))
        money = store.recompute_summary()["committed_micros"]
        offer = r_make.back_offer(store, "v0002")
        self.assertEqual({c["id"] for c in offer["changes"]}, {"U0004", "U0023", "U0024"})
        with self.assertRaises(commission.StaleConfirmation):
            r_make.go_back(store, "v0002", "0" * 12)
        r_make.go_back(store, "v0002", offer["token"])
        self.assertEqual(r_make.make(store).web_version, "v0006")
        self.assertEqual(files_of(version(store, "v0006")), second)
        self.assertEqual((len(adopted(store, "web_version")), store.recompute_summary()["committed_micros"]), (6, money))
        self.assertIn("译文:U0002", edition.current(store).protected)
        self.assertEqual([h["version"] for h in r_make.history(store)], ["v0001", "v0002", "v0003", "v0004", "v0005", "v0006"])

    def test_going_back_does_not_revive_an_old_look(self) -> None:
        """改过又整版退回，采用的正是原来那一版译文；照原来那一版写的改动仍旧不认。"""
        store = self.book()
        first = self.look(store, "U0002", "照头一版写的。")
        r_edit.edit(store, [self.look(store, "U0002", "改过。")])
        r_make.make(store)
        offer = r_make.back_offer(store, "v0001")
        self.assertEqual(offer["protected"], [{"id": "U0002", "what": ["译文"]}])
        r_make.go_back(store, "v0001", offer["token"])
        now = edition.current(store)
        self.assertEqual(now.states["U0002"].translation_version_id, now.states["U0002"].versions[0])
        with self.assertRaises(r_edit.Outdated):
            r_edit.edit(store, [first])

    def test_who_wrote_the_version_in_use(self) -> None:
        """“读者改定”跟着版本走：直接写的、拆并继承的算；别处换号带着改的不算；退回模型那一版不算，再退到读者那一版又算。"""
        store = self.book()

        def his() -> tuple[set[str], set[str]]:
            now, wrote = edition.current(store), r_state.by_reader(store)
            return ({s["segment_id"] for s in now.snapshot["segments"] if s["version_id"] in wrote},
                    {sid for sid, x in now.states.items() if x.translation_version_id in wrote})

        self.assertEqual(his(), (set(), set()))
        r_edit.edit(store, [self.look(store, "U0002", "前半句。后半句。")])
        self.assertEqual(his(), (set(), {"U0002"}))
        r_make.make(store)
        source = next(s["text"] for s in edition.current(store).snapshot["segments"] if s["segment_id"] == "U0002")
        r_edit.edit(store, [{"do": "拆", "id": "U0002", "seen": self.seen(store)["U0002"], "source_from": source[len(source) // 2:][:20],
                             "words_from": "后半句"}])
        halves = {s["segment_id"] for s in edition.current(store).snapshot["segments"] if "U0002" in s["derived_from"]}
        self.assertEqual((len(halves), his()), (2, (set(), halves)))
        for version, words in (("v0001", set()), ("v0002", {"U0002"})):
            r_make.go_back(store, version, r_make.back_offer(store, version)["token"])
            self.assertEqual(his(), (set(), words))

    def test_no_reconstruction_without_publication_evidence(self) -> None:
        store = self.book()
        with store.immediate_transaction() as conn:
            conn.execute("DELETE FROM adopted_versions WHERE artifact_kind = 'web_basis'")
        first = files_of(version(store, "v0001"))
        with self.assertRaisesRegex(r_make.NoBasis, "没有存下完整的依据"):
            r_make.back_offer(store, "v0001")
        self.assertEqual(files_of(version(store, "v0001")), first)
        shutil.rmtree(version(store, "v0001"))
        with self.assertRaisesRegex(r_make.NoBasis, "没有存下完整的依据"):
            r_make.restore(store, "v0001")
        self.assertFalse(version(store, "v0002").exists())

    def test_restore_rejects_tampered_and_missing_original_basis(self) -> None:
        """完好目录核查不动；被改坏的一字不动，照原依据另号做一份；缺少原件依据明报缺少项，绝不拿现稿冒充。"""
        store = self.book()
        r_edit.edit(store, [self.look(store, "U0002", "现稿新字。")])
        self.assertEqual(r_make.make(store).web_version, "v0002")
        # 完好核查返回 None
        self.assertIsNone(r_make.restore(store, "v0001"))
        # 改坏的那一份不动，另号做出来的和当初逐字节相同
        idx = version(store, "v0001") / "index.html"
        first = idx.read_bytes()
        idx.write_bytes(first + b"<!-- tampered -->")
        made = r_make.restore(store, "v0001")
        self.assertEqual((made.web_version, made.index_path.read_bytes()), ("v0003", first))
        self.assertEqual(idx.read_bytes(), first + b"<!-- tampered -->")
        # 删除目录并移除原页图，恢复必须明确拒绝并指出缺少原页图
        shutil.rmtree(version(store, "v0001"))
        page_orig = next(o for o in store.list_originals() if o.original_id.startswith("page_img"))
        orig_file = Path(store.book_dir) / page_orig.rel_path
        os.chmod(orig_file, 0o666)
        orig_file.unlink()
        from xinyiju import bookshelf
        self.assertEqual(bookshelf.brief(store)["current"], "v0002")
        hist = {h["version"]: h for h in r_make.history(store)}
        self.assertFalse(hist["v0001"]["can_restore"])
        self.assertIn("原页图", hist["v0001"]["basis_error"])
        with self.assertRaisesRegex(r_make.NoBasis, "原页图"):
            r_make.restore(store, "v0001")
        self.assertEqual([n for n in web_names(store) if n.startswith("v")], ["v0002", "v0003"])

    def test_what_was_agreed_before_is_not_asked_again(self) -> None:
        store = self.book(UNTRANSLATED)
        r_edit.edit(store, [self.look(store, "U0002", "改过。")])
        self.assertEqual(r_make.make(store).web_version, "v0002")

    def test_not_before_the_first_version(self) -> None:
        store = open_translated(self, FIVE)
        with self.assertRaisesRegex(ValueError, "还没有出过网页"):
            r_edit.edit(store, [self.look(store, "U0002", "太早。")])


if __name__ == "__main__":
    unittest.main()
