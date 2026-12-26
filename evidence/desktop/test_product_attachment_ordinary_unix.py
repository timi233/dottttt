"""Ordinary stock Unix entry: actual native click, real private HTTP, SQLite.

Only fresh synthetic text files and a fixed artificial local response. No
private evaluation mount, model weights, external endpoints, or real inference.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
from select import select
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from weakref import ref
import unix_launcher

from desktop_local_model_settings import LocalModelPreferences, preview_model_setting
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop import test_pinned_local_attachment_wire as synthetic
from attachment_model_transport import LocalModelConfig, prepare_grouped_request

Q = "Which shelf marker belongs to the confirmed shipment?"
MODEL = "dot-isolated-qwen-fixture"
DOCS = (b"Archive: Gray 32\n", b"Confirmed shelf: Copper 51\n", b"Draft only: Birch 20\n")


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY")
                     and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "private Linux X11 and isolated network required")
class ProductAttachmentOrdinaryUnix(unittest.TestCase):
    def test_single_original_visible_suggestion_restart_no_resend(self):
        self.check_count(1)

    def test_confirmed_saved_local_setting_one_visible_suggestion_restart_no_resend(self):
        self.check_count(3)

    def test_eight_same_named_originals_grammar_and_same_conversation_restart(self):
        self.check_count(8, grammar=True)

    def test_oversize_completed_txt_keeps_ordinary_result_without_model_action(self):
        child, port = synthetic.LocalWire.child(self)
        fixture = native.OrdinaryMemoryNative()
        with TemporaryDirectory(prefix="ordinary-attachment-unsupported-") as tmp:
            folder = Path(tmp).resolve()
            db, source = folder / "assistant.sqlite", folder / "over.txt"
            source.write_bytes(b"X" * 8193)
            prefs = LocalModelPreferences(folder)
            config = preview_model_setting(enabled=True, name=MODEL, port=str(port),
                                           assistant_port=0, attachment_review_mode="json")
            prefs.save(config, checked=prefs.load(), confirmed=True)
            step = 0
            def drive(app):
                nonlocal step
                if not app.snapshot or app.active:
                    return False
                entry = app._product_attachment_entry
                if step == 0:
                    with patch("tkinter.simpledialog.askstring", new=lambda *a, **kw: "合成超限附件"):
                        app.new_button.invoke()
                elif step == 1:
                    if not app.chat_id:
                        return False
                    with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw: (str(source),)):
                        app.attach_button.invoke()
                elif step == 2:
                    self.assertEqual(app.attachment_list.size(), 1)
                    app.compose.insert("1.0", Q)
                    app.send_button.invoke()
                elif step == 3:
                    if not app.attachment_history_rows or app.attachment_history_rows[0][1] != "complete":
                        return False
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                else:
                    if not entry.hint.winfo_viewable():
                        return False
                    self.assertIn("这批附件不符合核对条件", entry.hint.cget("text"))
                    self.assertIn("单份最多 8 KiB", entry.hint.cget("text"))
                    self.assertEqual(entry.button.winfo_manager(), "")
                    self.assertIsNone(entry.dialog)
                    self.assertEqual(select([child.stdout], [], [], 0)[0], [])
                    self.assertFalse(app.attachment_read.instate(["disabled"]))
                    return True
                step += 1
                return False
            fixture.run_app(db, drive)
            self.assertEqual(select([child.stdout], [], [], 0)[0], [])
            with closing(sqlite3.connect(db)) as stored:
                self.assertIsNone(stored.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='native_attachment_model_attempt_v1'").fetchone())

    def check_count(self, count, *, grammar=False):
        if count == 3:
            bodies, target = DOCS, 2
        else:
            bodies = tuple(f"Earlier draft {i}: Marker {i}X\n".encode()
                           for i in range(1, count)) + (b"Confirmed shelf: Copper 51\n",)
            target = count
        raw = json.dumps({"status":"answer","claims":[{"value":"Copper 51",
                         "citations":[{"slot":target,"line":1}]}]}, separators=(",",":"))
        envelope = synthetic.envelope()
        envelope["choices"][0]["message"]["content"] = raw
        child, port = synthetic.LocalWire.child(self, synthetic.canonical(envelope))
        files = tuple(("same.txt", body, sha256(body).hexdigest()) for body in bodies)
        expected = prepare_grouped_request(LocalModelConfig(MODEL, port, grammar), Q, files).intent.request_sha256

        def no_post():
            self.assertEqual(select([child.stdout], [], [], 0)[0], [])

        fixture = native.OrdinaryMemoryNative()
        with TemporaryDirectory(prefix="ordinary-product-attachment-") as tmp:
            folder = Path(tmp).resolve()
            db = folder / "assistant.sqlite"
            paths = []
            for i, (_, body, _) in enumerate(files):
                place = folder / f"original-{i}"
                place.mkdir()
                path = place / "same.txt"
                path.write_bytes(body)
                paths.append(str(path))
            prefs = LocalModelPreferences(folder)
            config = preview_model_setting(enabled=True, name=MODEL, port=str(port),
                                           assistant_port=0, attachment_review_mode="gbnf" if grammar else "json")
            prefs.save(config, checked=prefs.load(), confirmed=True)
            step, thread, task = 0, None, None

            def drive(app):
                nonlocal step, thread, task
                if not app.snapshot or app.active:
                    return False
                self.assertFalse(app.snapshot["model_enabled"])  # ordinary chat still offline
                entry = app._product_attachment_entry
                if step == 0:
                    no_post()
                    with patch("tkinter.simpledialog.askstring", new=lambda *a, **kw: "普通合成附件会话"):
                        app.new_button.invoke()
                elif step == 1:
                    thread = app.chat_id
                    if not thread:
                        return False
                    with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw: tuple(paths)):
                        app.attach_button.invoke()
                elif step == 2:
                    self.assertEqual(app.attachment_list.size(), count)
                    no_post()
                    app.compose.insert("1.0", Q)
                    app.send_button.invoke()
                elif step == 3:
                    history = app.attachment_history_rows
                    if not history or history[0][1] != "complete":
                        return False
                    self.assertEqual(len(history), 1)
                    task = history[0][0]
                    self.assertEqual(app.api.task(task)["result"]["mode"], "offline")
                    no_post()
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                elif step == 4:
                    if not entry.button.winfo_viewable():
                        return False
                    no_post()
                    entry.button.invoke()
                elif step == 5:
                    if entry.dialog is None or not entry.allow_button.winfo_ismapped():
                        return False
                    no_post()
                    self.assertEqual(entry.dialog.title(), "让本机模型核对附件")
                    preview = entry.reader.get("1.0", "end-1c")
                    self.assertIn("不能验证服务内部是否转发", preview)
                    for slot, (name, _, digest) in enumerate(files, 1):
                        self.assertIn(f"{slot}. {name}", preview)
                        self.assertIn(digest, preview)
                    self.assertEqual(preview.count("SHA-256"), count)
                    # An actual cancellation before approval cannot submit
                    # or consume this batch. A later explicit click is new.
                    fixture.click(entry.dialog, "关闭")
                    self.assertIsNone(entry.dialog)
                    no_post()
                elif step == 6:
                    if not entry.button.winfo_viewable():
                        return False
                    entry.button.invoke()
                elif step == 7:
                    if entry.dialog is None or not entry.allow_button.winfo_ismapped():
                        return False
                    no_post()
                    entry.allow_button.invoke()
                elif step == 8:
                    if entry.reader is None:
                        return False
                    text = entry.reader.get("1.0", "end-1c")
                    if "原文片段 · 未形成结论" not in text:
                        return False
                    self.assertIn("Copper 51", text)
                    self.assertIn(f"附件 {target} 第 1 行", text)
                    self.assertNotIn(raw, text)
                    self.assertTrue(select([child.stdout], [], [], 1)[0])
                    self.assertEqual(child.stdout.readline().strip(), "/v1/chat/completions " + expected)
                    no_post()
                    saved = app.api.task(task)["result"]
                    self.assertEqual(saved["mode"], "offline")
                    self.assertNotIn("原文片段 · 未形成结论", json.dumps(saved, ensure_ascii=False))
                    return True
                step += 1
                return False

            def reopened(app):
                nonlocal step
                if not app.snapshot or app.active:
                    return False
                entry = app._product_attachment_entry
                if step == 9:
                    if app.chat_id != thread:
                        app.activate(thread)
                        return False
                    if app.attachment_history_rows != ((task, "complete"),):
                        app.refresh()
                        return False
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                    step += 1
                elif step == 10:
                    if not entry.button.winfo_viewable():
                        return False
                    entry.button.invoke()
                    step += 1
                else:
                    if entry.reader is None:
                        return False
                    # The previous attempt is retained as state, not as a
                    # second consent or restorable model text.
                    self.assertFalse(entry.allow_button.winfo_ismapped())
                    self.assertIn("已收到过这批附件的结果", entry.reader.get("1.0", "end-1c"))
                    self.assertNotIn("原文片段 · 未形成结论", entry.reader.get("1.0", "end-1c"))
                    no_post()
                    return True
                return False

            roots = []
            real_window = unix_launcher._window
            def witness(root, service_port, **kwargs):
                roots.append(ref(root))
                return real_window(root, service_port, **kwargs)
            with patch("unix_launcher._window", new=witness), \
                 patch("server.ask_model", side_effect=AssertionError("no ordinary chat inference")) as old, \
                 patch("assistant_api.AssistantAPI._model_response", side_effect=AssertionError("no chat inference")) as chat:
                fixture.run_app(db, drive)
                self.assertIsNone(roots[0](), "the first Tk interpreter must be released on its owner thread")
                step = 9
                fixture.run_app(db, reopened)
                self.assertIsNone(roots[1](), "the reopened Tk interpreter must be released")
                old.assert_not_called()
                chat.assert_not_called()
            with closing(sqlite3.connect(db)) as stored:
                self.assertEqual(stored.execute("SELECT id,outcome FROM workbench_tasks").fetchall(),
                                 [(task, "complete")])
                self.assertEqual(stored.execute("SELECT task_id,assistant_thread_id FROM workbench_chat_task_links").fetchall(),
                                 [(task, thread)])
                self.assertEqual(stored.execute("SELECT filename,digest FROM files ORDER BY seq").fetchall(),
                                 [(n,h) for n,_,h in files])
                self.assertEqual(stored.execute(
                    "SELECT task,status FROM native_attachment_model_attempt_v1").fetchall(),
                    [(task, "received")])

            no_post()
