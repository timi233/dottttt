"""Three Word originals via the actual Unix launcher's stock, offline Tk app.

Run with a private X11 display. The picker supplies only synthetic file paths.
The app's installed-client adapter, loopback HTTP, and SQLite are unmodified.
"""
from contextlib import closing
import gc
from hashlib import sha256
import os
from socket import socket
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import BASE, thread_path
from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_docx_evidence import QUERY, document


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"), "private native X11 required")
class UnixNativeAttachmentEntry(unittest.TestCase):
    def test_stock_unix_default_sends_three_word_files_as_one_task(self):
        self.check_entry()

    def test_stock_unix_declined_model_still_sends_three_word_files_as_one_task(self):
        with socket() as reserved:
            reserved.bind(("127.0.0.1", 0))  # Reserve an unused port; never listen or start a model.
            self.check_entry(["--chat-model", "synthetic-local-model",
                              "--chat-model-port", str(reserved.getsockname()[1])])

    def check_entry(self, argv=()):
        # Collect any retired Tk interpreter on its owner thread after this
        # fixture returns, before the next entry starts service workers.
        self.addCleanup(gc.collect)
        offer_dismissed = False
        with TemporaryDirectory(prefix="dot-native-attachment-") as tmp:
            folder = Path(tmp)
            db = folder / "local.sqlite"
            files = []
            for i in range(3):
                path = folder / f"合成原件{i+1}.docx"
                quote = f"负责人：合成人员{i+1}"
                raw = document(f"合成交接 {i+1}", quote)
                path.write_bytes(raw)
                files.append((path, quote, sha256(raw).hexdigest()))
            step, identifier, task = 0, None, None
            fixture = native.OrdinaryMemoryNative()

            def drive(app):
                nonlocal step, identifier, task, offer_dismissed
                if argv and not offer_dismissed:
                    self.assertEqual(type(app.api).__name__, "NativeAssistantAPI")
                    offers = [child for child in app.root.winfo_children()
                              if child.winfo_class() == "Toplevel" and child.title() == "仅本次启用本机聊天模型？"]
                    if not offers:
                        return False
                    offer, = offers
                    fixture.click(offer, "保持离线")
                    self.assertFalse(offer.winfo_exists())
                    self.assertEqual(app.status.get(), "本次保持离线。")
                    offer_dismissed = True
                    return False
                if not app.snapshot or app.active:
                    return False
                self.assertFalse(app.snapshot["model_enabled"])
                if step == 0:
                    with patch("tkinter.simpledialog.askstring", return_value="合成原生会话"):
                        app.new_button.invoke()
                elif step == 1:
                    identifier = app.chat_id
                    self.assertIsNotNone(identifier)
                    self.assertTrue(app.attach_button.winfo_viewable())
                    with patch("tkinter.filedialog.askopenfilenames",
                               return_value=tuple(str(path) for path, *_ in files)) as picker:
                        app.attach_button.invoke()
                        picker.assert_called_once()
                elif step == 2:
                    self.assertEqual(app.attachment_list.size(), 3)
                    self.assertEqual(app.api.tasks(), [])
                    app.compose.insert("1.0", QUERY)
                    app.send_button.invoke()
                elif step == 3:
                    task, state = app.attachment_links.get(identifier, (None, None))
                    if state != "complete":
                        if "操作失败" in app.status.get():
                            self.fail("stock Unix native attachment send failed before receiving a task receipt")
                        return False
                    self.assertEqual(app.attachment_list.size(), 0)
                    # A completed HTTP callback can pack the button just
                    # before this timer runs. Settle Tk's pending geometry,
                    # not the service or a new event-loop/read retry.
                    target = (identifier, app._attachment_selection_revision, False, task, "complete")
                    self.assertEqual(app._attachment_task_link_target, target)
                    self.assertEqual(app.attachment_link.winfo_manager(), "pack")
                    app.root.update_idletasks()
                    self.assertEqual(app._attachment_task_link_target, target)
                    self.assertEqual(app._attachment_task_target(), target)
                    self.assertEqual(app.tabs.select(), str(app.chat_tab))
                    self.assertTrue(app.attachment_link.winfo_viewable())
                    # Real widget command, with only the final browser launch
                    # captured to keep this isolated test on loopback.
                    with patch("assistant_desktop.webbrowser.open", return_value=True) as opened:
                        app.attachment_link.invoke()
                    opened.assert_called_once_with(f"http://127.0.0.1:{app.api.port}/#task={task}", new=2)
                    self.assertEqual(app.api.request(thread_path(identifier) + "/task-links"), {
                        "tasks": [{"task_id": task, "state": "complete", "inline": True}],
                    })
                    self.assertEqual([row["batch_id"] for row in app.api.tasks()], [task])
                    control = LocalAPI(app.api.port)
                    result = control.task(task)["result"]
                    self.assertEqual(result["files"], [
                        {"filename": path.name, "sha256": digest} for path, _, digest in files
                    ])
                    self.assertEqual(result["word_citations"], {"task_id": task, "sources": [
                        {"attachment": i, "paragraph": 2, "quote": quote, "sha256": digest}
                        for i, (_, quote, digest) in enumerate(files, 1)
                    ]})
                    for i, (_, quote, _) in enumerate(files):
                        self.assertIn("正文第 2 段：" + quote, control.preview_source(task, i))
                    self.assertEqual(app.api.request(BASE + "/threads/" + identifier)["messages"], [])
                    return True
                step += 1
                return False

            with patch("server.ask_model", side_effect=AssertionError("no attachment model")) as provider, \
                 patch("assistant_api.AssistantAPI._model_response",
                       side_effect=AssertionError("no chat model")) as chat:
                fixture.run_app(db, drive, argv=argv)
                provider.assert_not_called()
                chat.assert_not_called()
            with closing(sqlite3.connect(db)) as stored:
                self.assertEqual(stored.execute("SELECT id,outcome FROM workbench_tasks").fetchall(),
                                 [(task, "complete")])
                self.assertEqual(stored.execute("SELECT task_id,assistant_thread_id FROM workbench_chat_task_links").fetchall(),
                                 [(task, identifier)])
                self.assertEqual(stored.execute("SELECT filename,digest FROM files ORDER BY seq").fetchall(),
                                 [(path.name, digest) for path, _, digest in files])
