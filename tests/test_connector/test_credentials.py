"""本机钥匙：看不见、只认自己那一条、从 Word 里只取唯一的一把。全是虚构的钥匙。"""

from __future__ import annotations

import io
import json
import os
import pickle
import time
import traceback
import unittest
import uuid
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from tests import api_wires as w
from tests.api_wires import FAKE_KEY
from xinyiju import app_connect, book_app, credentials, deepseek, native_windows, workbench
from xinyiju.credentials import KeyProblem, Secret
from xinyiju.storage import BookStore

OTHER_KEY = "sk" + "-NOTREAL" + "b" * 30


def docx(path: Path, *paragraphs: list[str], extra: dict[str, str] | None = None, head: str = "") -> Path:
    """现造一份最小的 .docx；每段给几截，照 Word 的样子拆开写。"""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join("<w:p>" + "".join(f"<w:r><w:t>{run}</w:t></w:r>" for run in p) + "</w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as pack:
        pack.writestr("word/document.xml", f"{head}<w:document {w}><w:body>{body}</w:body></w:document>")
        for name, text in (extra or {}).items():
            pack.writestr(name, text)
    return path


class KeysCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_temp_dir("keys_")
        self.addCleanup(rmtree_safe, self.root)
        home = mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.root / "设置")})
        home.start()
        self.addCleanup(home.stop)
        # 绝不碰本机 Windows 凭据管理器：测试进程全程使用可记录访问次数的内存虚构凭据库替身
        self.vault: dict[str, Secret] = {}
        self.vault_calls: list[tuple[str, str]] = []

        def fake_save(name: str, secret: Secret) -> None:
            self.vault_calls.append(("save", name))
            self.vault[name] = secret
            credentials._known_in_manager[name] = True

        def fake_load(name: str) -> Secret | None:
            self.vault_calls.append(("load", name))
            return self.vault.get(name)

        def fake_delete(name: str) -> bool:
            self.vault_calls.append(("delete", name))
            had_mem = credentials._held.pop(name, None) is not None
            had_vault = self.vault.pop(name, None) is not None
            credentials._known_in_manager[name] = False
            return had_mem or had_vault

        for attr, fn in (("save", fake_save), ("load", fake_load), ("delete", fake_delete)):
            p = mock.patch.object(credentials, attr, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(credentials.hold, "deepseek", None)
        self.addCleanup(credentials.clear_known, "deepseek")


class Keys(KeysCase):
    def test_a_key_never_shows_itself(self) -> None:
        secret = credentials.check(f"  {FAKE_KEY}\n")
        self.assertEqual(secret.reveal(), FAKE_KEY)
        try:
            raise ValueError(f"带着 {secret}", secret, [secret], {"k": secret})
        except ValueError:
            shown = traceback.format_exc()
        for text in (shown, f"{secret!r}{secret:>5}", str([secret])):
            self.assertNotIn(FAKE_KEY[3:10], text)
        for dump in (pickle.dumps, json.dumps):
            with self.assertRaises(TypeError):
                dump(secret)
        for bad in ("", None, "短", FAKE_KEY + " x", FAKE_KEY + "\r\nX: 1", "Bearer " + FAKE_KEY, FAKE_KEY[3:]):
            with self.assertRaises(KeyProblem) as caught:
                credentials.check(bad)
            self.assertNotIn(FAKE_KEY[3:10], str(caught.exception))

    @unittest.skipUnless(os.name == "nt", "只有 Windows 有凭据管理器")
    def test_store_replace_remove_in_the_manager(self) -> None:
        self.addCleanup(credentials.delete, "deepseek")
        self.assertIsNone(credentials.find("deepseek"))
        credentials.save("deepseek", Secret(FAKE_KEY))
        self.assertEqual((credentials.find("deepseek").reveal(), credentials.where("deepseek")), (FAKE_KEY, credentials.IN_MANAGER))
        credentials.save("deepseek", Secret(OTHER_KEY))
        self.assertEqual(credentials.find("deepseek").reveal(), OTHER_KEY)
        credentials.hold("deepseek", Secret(FAKE_KEY))  # 内存里的先用
        self.assertEqual(credentials.find("deepseek").reveal(), FAKE_KEY)
        self.assertTrue(credentials.delete("deepseek"))
        self.assertIsNone(credentials.find("deepseek"))
        self.assertFalse(credentials.delete("deepseek"))

    def test_environment_is_never_looked_at(self) -> None:
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": FAKE_KEY, "OPENAI_API_KEY": FAKE_KEY}):
            self.assertIsNone(credentials.find("deepseek"))

    def test_word_gives_up_exactly_one_key(self) -> None:
        good = docx(self.root / "甲.docx", ["我的钥匙："], [FAKE_KEY[:7], FAKE_KEY[7:20], FAKE_KEY[20:]], [f"再写一遍 {FAKE_KEY}。"],
                    extra={"word/vbaProject.bin": "x", "word/embeddings/a.txt": "sk" + "-NOTREAL" + "c" * 30})
        self.assertEqual(credentials.from_docx(good).reveal(), FAKE_KEY)
        second = "sk" + "-NOTREAL" + "d" * 30
        bomb = '<!DOCTYPE x [<!ENTITY a "aa">]>'
        (self.root / "假.docx").write_bytes(b"not a zip")
        (self.root / "乙.doc").write_bytes(b"")
        for path, words in ((docx(self.root / "没有.docx", ["没写"]), "没有找到"), (docx(self.root / "两把.docx", [FAKE_KEY], [second]), "不止一把"),
                            (docx(self.root / "弹.docx", [FAKE_KEY], head=bomb), "格式不能识别"), (self.root / "假.docx", "读不出来"),
                            (self.root / "乙.doc", "只支持"), (self.root / "无.docx", "读不出来")):
            with self.subTest(path.name), self.assertRaisesRegex(KeyProblem, words) as caught:
                credentials.from_docx(path)
            self.assertNotIn(FAKE_KEY[3:10], str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_the_window_masks_clears_and_reports(self) -> None:
        import tkinter as tk

        def form(may_keep: bool = True):
            try:
                root = tk.Tk()
            except tk.TclError:
                self.skipTest("这里没有桌面，开不了窗")
            root.withdraw()
            return native_windows.KeyForm(root, may_keep_in_memory=may_keep)

        made = form()
        self.assertEqual(made.entry["show"], "●")
        made.entry.insert(0, "不对的")
        made.confirm()
        self.assertIn("不像一把", made.said["text"])
        made.take(docx(self.root / "甲.docx", [FAKE_KEY]))
        self.assertNotIn(FAKE_KEY, made.said["text"])
        made.confirm()  # 默认只在内存里用，不存
        self.assertEqual((made.secret.reveal(), made.kept), (FAKE_KEY, "memory"))
        self.assertIsNone(credentials.load("deepseek"))
        self.assertNotIn(FAKE_KEY, str(vars(made)))
        gone = form()
        gone.entry.insert(0, FAKE_KEY)
        gone.cancel()
        self.assertEqual((gone.secret, gone.kept), (None, ""))
        if os.name == "nt":
            self.addCleanup(credentials.delete, "deepseek")
            kept = form(False)
            kept.entry.insert(0, FAKE_KEY)
            kept.confirm()
            self.assertEqual((kept.kept, credentials.load("deepseek").reveal()), ("manager", FAKE_KEY))


class AtTheDesk(KeysCase):
    def setUp(self) -> None:
        super().setUp()
        self.desk = workbench.Desk(workbench.Shelf(self.root / "书架"))
        self.told: dict = {}
        patcher = mock.patch.object(native_windows, "ask_child", lambda kind, *who: self.told)
        patcher.start()
        self.addCleanup(patcher.stop)

    def look(self) -> dict:
        return self.desk.ask({"what": "connections"})

    def key(self, seen: dict | None = None) -> str:
        """DeepSeek 官方那一条的钥匙在哪里；没有、没查过都不算有。"""
        return next(c["key_state"] for c in (seen or self.look())["connections"] if c["id"] == "deepseek")

    def test_fill_and_remove_without_the_page_ever_seeing_it(self) -> None:
        self.assertEqual(self.key(), "unchecked")
        self.told = {"kept": "memory", "key": FAKE_KEY}
        answers = [self.desk.do({"action": "fill_key", "connection": "deepseek"})]
        self.desk.window.join(5)
        answers.append(self.look())
        self.assertEqual(self.key(answers[-1]), "memory")
        self.assertIn("没有保存", answers[-1]["window"]["said"])
        self.assertEqual(credentials.find("deepseek").reveal(), FAKE_KEY)
        answers += [self.desk.do({"action": "remove_key", "connection": "deepseek"}), self.look()]
        self.assertEqual(self.key(answers[-1]), "none")
        self.assertNotIn(FAKE_KEY[3:12], json.dumps(answers, ensure_ascii=False))

    def test_cancel_bad_reply_and_one_window_at_a_time(self) -> None:
        import threading

        release = threading.Event()
        with mock.patch.object(native_windows, "ask_child", lambda kind, *who: release.wait(5) and {"kept": ""}):
            self.desk.do({"action": "fill_key", "connection": "deepseek"})
            with self.assertRaisesRegex(workbench.Refused, "已经打开了一个窗口"):
                self.desk.do({"action": "pick_source"})
            self.assertTrue(self.look()["window"]["open"])  # 窗开着，别的请求照办
            release.set()
            self.desk.window.join(5)
        self.assertIn("没有填", self.look()["window"]["said"])
        self.told = {"kept": "memory", "key": "乱的"}
        self.desk.do({"action": "fill_key", "connection": "deepseek"})
        self.desk.window.join(5)
        self.assertIn("不像一把", self.look()["window"]["said"])
        self.assertIsNone(credentials.held("deepseek"))

    def test_every_state_of_a_connection_is_told_apart(self) -> None:
        """未查、没填、仅内存、已存、本机读不到、对方不认、过期，各说各的；除了点中的那一条，一把钥匙都不去读。"""
        fact = {"connection": "deepseek", "base": "https://" + deepseek.HOST, "model": "deepseek-flash"}
        self.addCleanup(credentials.hold, "deepseek", None)

        def now() -> dict:
            return next(c for c in self.look()["connections"] if c["id"] == "deepseek")

        def is_(state: str, ready: bool, says: str, *steps: str) -> dict:
            row = now()
            self.assertEqual((row["key_state"], row["ready"], [x["words"] for x in row["next"]]), (state, ready, list(steps)))
            self.assertRegex(row["key_status"], says)
            return row

        def check() -> None:
            got = self.desk.do({"action": "check_key", "connection": "deepseek"})
            self.assertNotIn(FAKE_KEY[3:12], json.dumps(got, ensure_ascii=False))

        is_("unchecked", False, "^尚未检查这条连接$", "仅在本机检查", "在桌面窗口填写")
        self.assertEqual(self.vault_calls, [])
        check()
        is_("none", False, "^没有填写 API 密钥$", "在桌面窗口填写")
        self.vault["deepseek"] = Secret(FAKE_KEY)
        check()
        self.assertEqual(self.vault_calls, [("load", "deepseek")] * 2)  # 只读点中的这一条
        self.assertIsNone(is_("manager", True, "^本机已有 API 密钥，尚未向服务商验证$")["last_ok"])

        credentials.heard(fact, "ok")  # 真发过一件、对方认了
        row = is_("manager", True, "^本机已有 API 密钥；上次成功是 .*用的 deepseek-flash$")
        self.assertEqual(row["last_ok_model"], "deepseek-flash")
        self.assertEqual([bool(m["last_ok"]) for m in row["models"]], [m["name"] == "deepseek-flash" for m in row["models"]])
        time.sleep(0.001)
        credentials.heard({**fact, "model": "deepseek-v4-pro"}, "no_access")  # 只是这个型号用不了，别的不受牵连
        self.assertEqual([m["name"] for m in is_("no_model", True, "没有权限使用 deepseek-v4-pro", "改选连接", "重新填写")["models"] if m["refused"]], ["deepseek-v4-pro"])
        for verdict, says in (("refused", "对方拒绝，不是这台电脑读不到"), ("expired", "API 密钥已过期")):
            credentials.heard(fact, verdict)
            row = is_("refused", False, says, "重新填写", "改选连接")
            self.assertEqual((row["last_ok"], row["expired"]), (None, verdict == "expired"))

        self.told = {"kept": "memory", "key": FAKE_KEY}  # 换了钥匙：先前不认、能用都不是说这一把的
        self.desk.do({"action": "fill_key", "connection": "deepseek"})
        self.desk.window.join(5)
        is_("memory", True, "仅本次使用.*尚未向服务商验证")
        credentials.heard(fact, "ok")
        self.assertIsNotNone(is_("memory", True, "上次成功")["last_ok"])
        credentials.hold("deepseek", None)
        self.assertIsNone(is_("manager", True, "尚未向服务商验证")["last_ok"], "用另一把钥匙成功过，不算这一把")
        with mock.patch.object(credentials, "load", side_effect=KeyProblem("Windows 凭据管理器读不出来（代码 5）")):
            check()
        is_("unreadable", False, "读不到.*代码 5.*不是对方拒绝", "重新填写", "改选连接")
        written = "".join(p.read_text(encoding="utf-8") for p in (self.root / "设置").iterdir() if p.is_file())
        self.assertNotIn(FAKE_KEY[3:12], written)

    def test_the_command_shows_state_and_guards_the_inner_way_in(self) -> None:
        loads: list[str] = []
        with mock.patch.object(credentials, "load", side_effect=lambda name: loads.append(name) or None):
            out = io.StringIO()
            self.assertEqual(book_app.main(["连接"], out=out), 0)
            for words in ("尚未检查", "deepseek-flash", "能看图", "2026-12-24"):
                self.assertIn(words, out.getvalue())
            self.assertEqual(loads, [])
        out = io.StringIO()
        with mock.patch.object(app_connect.sys, "stdout", mock.Mock(isatty=lambda: True)):
            self.assertEqual(book_app.main(["连接", native_windows.CHILD_FLAG, "key"], out=out), 2)
        inner = io.StringIO()
        with mock.patch.object(native_windows, "child", lambda kind: {"path": kind}), redirect_stdout(inner):
            self.assertEqual(book_app.main(["连接", native_windows.CHILD_FLAG, "pdf"], out=out), 0)
        self.assertEqual(json.loads(inner.getvalue()), {"path": "pdf"})

    def test_status_queries_never_read_saved_key_and_authorized_send_reads_on_demand(self) -> None:
        from xinyiju.connector import ConnectorRequest
        from xinyiju.registry import PROCESS_REGISTRY, WorkUnit

        calls: list[str] = []
        fake_vault = {"deepseek": Secret(FAKE_KEY)}

        def spy_load(name: str) -> Secret | None:
            calls.append(name)
            return fake_vault.get(name)

        with mock.patch.object(credentials, "load", side_effect=spy_load):
            # 1. 工作台查询、命令行查看、credentials.where/status 均不得读取凭据内容
            seen = next(c for c in self.look()["connections"] if c["id"] == "deepseek")
            self.assertEqual(seen["key_state"], "unchecked")
            self.assertIn("尚未检查", seen["key_status"])
            self.assertIsNone(credentials.where("deepseek"))
            out = io.StringIO()
            self.assertEqual(book_app.main(["连接"], out=out), 0)
            self.assertIn("尚未检查", out.getvalue())
            self.assertEqual(calls, [])

            # 2. 取消填钥匙不读取、不残留
            self.told = {"kept": ""}
            self.desk.do({"action": "fill_key", "connection": "deepseek"})
            self.desk.window.join(5)
            self.assertIsNone(credentials.held("deepseek"))
            self.assertEqual(calls, [])

            # 3. 填进内存后退出/清空不残留，全程不碰凭据管理器
            self.told = {"kept": "memory", "key": FAKE_KEY}
            self.desk.do({"action": "fill_key", "connection": "deepseek"})
            self.desk.window.join(5)
            self.assertEqual(self.key(), "memory")
            self.assertEqual(calls, [])
            credentials.hold("deepseek", None)
            self.assertIsNone(credentials.held("deepseek"))
            self.assertEqual(self.key(), "unchecked")
            self.assertEqual(calls, [])

            # 4. 仅在授权真连接发件确有需要时按规定读取一次
            wire = w.ApiWire(w.deepseek('{"segments": []}'))
            fact = w.fact("deepseek")
            conn = w.connector(wire, {w.ref(fact): fact})
            conn._key = lambda f: credentials.find(credentials.slot(f["connection"], f["base"]))  # 照产品那样向本机取
            store = BookStore.create_book(self.root / "书", book_id="b", title="t", selected_connector_name="api",
                                          selected_model=w.ref(fact), budget_limit_micros=10_000_000)
            self.addCleanup(store.close)
            conn.bind_book(store)
            req = ConnectorRequest(
                attempt_id="att_1", round_no=11, order_id="tl_1", connector_name="api", model_name=w.ref(fact),
                process_name="translate", attempt_reason="initial", units=[WorkUnit("U1", {"source_text": "Hi."})],
                format_instructions=PROCESS_REGISTRY.build_format_instructions("translate"), step_no=1, step_context={},
                include_required_markers=False)
            resp = conn.send(req)
            self.assertEqual(resp.status, "ok")
            self.assertGreaterEqual(len(calls), 1)
            self.assertEqual(wire.sent[0]["headers"]["Authorization"], "Bearer " + FAKE_KEY)


if __name__ == "__main__":
    unittest.main()
