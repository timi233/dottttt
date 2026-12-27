"""Ordinary stock Unix: a pre-send scoped read must not hide a new exact receipt.

Three synthetic Word originals, actual native entry, HTTP and SQLite. Only
delay the return of a real read and release the real offline worker; neither
task state nor attachment data is fabricated. Never runs a model.
"""
from contextlib import ExitStack, closing
import gc
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, AssistantWindow, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from server import Workbench
from test_docx_evidence import QUERY, document


@skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"), "private native X11 required")
class CoalescedAttachmentHistory(TestCase):
    def test_old_pre_send_read_reissues_current_scope_without_false_empty_history(self):
        self.check_history(leave=False)

    def test_old_pre_send_read_does_not_reissue_an_abandoned_scope(self):
        self.check_history(leave=True)

    def check_history(self, *, leave):
        self.addCleanup(gc.collect)
        with TemporaryDirectory(prefix="dot-coalesced-history-") as d, ExitStack() as hooks:
            db = Path(d) / "app.sqlite"
            originals = []
            for i in range(1, 4):
                p = Path(d) / f"合成记录{i}.docx"
                raw = document(f"交接记录 {i}", f"负责人：见证人{i}")
                p.write_bytes(raw)
                originals.append((p, sha256(raw).hexdigest()))
            model = hooks.enter_context(patch("server.ask_model", side_effect=AssertionError("no model")))
            chat = hooks.enter_context(patch("assistant_api.AssistantAPI._model_response",
                                             side_effect=AssertionError("no chat model")))
            opened = hooks.enter_context(patch("assistant_desktop.webbrowser.open", return_value=True))
            first_read, release_first = Event(), Event()
            fresh_read, release_fresh = Event(), Event()
            worker_entered, release_worker = Event(), Event()
            actual_process = Workbench._process

            def process(wb, key, scope):
                worker_entered.set()
                if not release_worker.wait(8):
                    raise AssertionError("offline test worker not released")
                return actual_process(wb, key, scope)

            hooks.enter_context(patch.object(Workbench, "_process", process))
            for event in (release_first, release_fresh, release_worker):
                hooks.callback(event.set)

            # Observe only the owner-thread scheduling call, not private
            # request/response contents or Tk geometry. A next passive tick
            # cannot accidentally satisfy the immediate replacement test.
            launched = []
            actual_load = AssistantWindow.load_chat_attachment_links
            def watch_load(app, identifier):
                key = ("attachment-links", identifier)
                was_active = key in app.active
                caller = sys._getframe(1).f_code.co_name
                result = actual_load(app, identifier)
                if not was_active and key in app.active:
                    launched.append((identifier, caller))
                return result
            hooks.enter_context(patch.object(AssistantWindow, "load_chat_attachment_links", watch_load))

            step = 0
            owner = task = other = None
            receipts, reads = [], []
            fixture = native.OrdinaryMemoryNative()
            witnesses = []

            def witness(app):
                if witnesses:
                    return
                import tkinter as tk
                witnesses.append(("root", ref(app.root)))
                witnesses.extend((name, ref(value)) for name, value in vars(app).items()
                                 if isinstance(value, tk.Variable))

            def retired():
                # Tcl objects must be reclaimed here on the Tk-owning test
                # thread, before the cold launch can start its service worker.
                gc.collect()
                self.assertEqual([name for name, owner in witnesses if owner() is not None], [],
                                 "coalesced-history fixture retained its destroyed Tk window")
                witnesses.clear()

            def drive(app):
                nonlocal step, owner, task, other
                if not app.snapshot:
                    return False
                self.assertFalse(app.snapshot["model_enabled"])
                old_key = ("attachment-links", owner)
                if step == 0:
                    witness(app)
                    if app.active:
                        return False
                    with patch("tkinter.simpledialog.askstring", new=lambda *_, **__: "合成交接"):
                        app.new_button.invoke()
                elif step == 1:
                    if not app.chat_id or app.active:
                        return False
                    owner = app.chat_id
                    with patch("tkinter.filedialog.askopenfilenames",
                               new=lambda *_, **__: tuple(str(p) for p, _ in originals)):
                        app.attach_button.invoke()
                elif step == 2:
                    if app.active:
                        return False
                    self.assertEqual(app.attachment_list.size(), 3)
                    self.assertEqual(app.attachment_history_rows, ())
                    self.assertEqual(app.attachment_history_phase, "ready")
                    api = app.api
                    request = api.request
                    desired = thread_path(owner) + "/task-links"

                    def hold(path, data=None, **kw):
                        result = request(path, data, **kw)
                        if data is not None and path.endswith(("/attachment-batches", "/files")):
                            receipts.append(path)
                        if path == desired and data is None:
                            reads.append(result["tasks"])
                            if not first_read.is_set():
                                self.assertEqual(result, {"tasks": []})
                                first_read.set()
                                if not release_first.wait(8):
                                    raise AssertionError("old scoped read not released")
                            elif not fresh_read.is_set():
                                fresh_read.set()
                                if not release_fresh.wait(8):
                                    raise AssertionError("current scoped read not released")
                        return result

                    hooks.enter_context(patch.object(api, "request", side_effect=hold))
                    launched.clear()
                    app.load_chat_attachment_links(owner)
                elif step == 3:
                    if not first_read.is_set():
                        return False
                    self.assertIn(old_key, app.active)
                    self.assertEqual(reads, [[]])
                    app.compose.insert("1.0", QUERY)
                    app.send_button.invoke()
                elif step == 4:
                    if "send" in app.active or not worker_entered.is_set():
                        return False
                    task, state = app.attachment_links.get(owner, (None, None))
                    if task is None:
                        return False
                    self.assertIn(state, {"queued", "running"})
                    self.assertEqual(app.attachment_list.size(), 0)
                    self.assertIn(old_key, app.active)
                    self.assertEqual(reads, [[]], "the new read was coalesced with the actual old one")
                    self.assertEqual(app.attachment_history_rows, ())
                    # A known non-collecting receipt makes the older empty
                    # list stale, not evidence that this conversation has none.
                    self.assertEqual(app.attachment_history_phase, "loading")
                    if leave:
                        with patch("tkinter.simpledialog.askstring", new=lambda *_, **__: "无关合成会话"):
                            app.new_button.invoke()
                    else:
                        app.attachment_history_button.invoke()
                        self.assertTrue(app.attachment_history_open)
                        self.assertIn("正在读取本会话的附件记录", app.attachment_card.get("1.0", "end-1c"))
                        self.assertFalse(app.attachment_link.winfo_manager())
                    release_worker.set()
                elif step == 5:
                    if leave:
                        if app.chat_id == owner or app.active - {old_key}:
                            return False
                        other = app.chat_id
                        self.assertIsNotNone(other)
                    else:
                        self.assertEqual(app.chat_id, owner)
                    # Independently verify the real DB task is complete
                    # BEFORE allowing the older response to return.
                    direct = AssistantAPI(app.api.port)
                    if direct.request(thread_path(owner) + "/task-links") != {
                            "tasks": [{"task_id": task, "state": "complete", "inline": True}]}:
                        return False
                    self.assertEqual([r["batch_id"] for r in direct.tasks()], [task])
                    release_first.set()
                elif step == 6:
                    if leave:
                        if old_key in app.active:
                            return False
                        self.assertEqual(app.chat_id, other)
                        self.assertEqual(reads, [[]], "abandoned scope must not start a replacement read")
                        self.assertEqual([kind for thread, kind in launched if thread == owner], ["drive"])
                        self.assertEqual(app.attachment_history_rows, ())
                        self.assertFalse(app.attachment_link.winfo_manager())
                        opened.assert_not_called()
                        # Explicitly return to the original conversation.
                        app.activate(owner)
                    else:
                        if not fresh_read.is_set():
                            return False
                        self.assertEqual(reads, [[], [{"task_id": task, "state": "complete", "inline": True}]])
                        self.assertEqual([kind for thread, kind in launched if thread == owner],
                                         ["drive", "received"])
                        self.assertEqual(app.attachment_history_phase, "loading")
                        self.assertEqual(app.attachment_history_rows, ())
                        self.assertIn("正在读取本会话的附件记录", app.attachment_card.get("1.0", "end-1c"))
                        self.assertFalse(app.attachment_link.winfo_manager())
                        opened.assert_not_called()
                        release_fresh.set()
                elif step == 7:
                    if leave:
                        if not fresh_read.is_set():
                            return False
                        self.assertEqual(reads, [[], [{"task_id": task, "state": "complete", "inline": True}]])
                        self.assertEqual([kind for thread, kind in launched if thread == owner],
                                         ["drive", "activate"])
                        release_fresh.set()
                    else:
                        if app.active or app.attachment_history_rows != ((task, "complete"),):
                            return False
                        self.assertTrue(app.attachment_history_open)
                elif step == 8:
                    if app.active or app.attachment_history_rows != ((task, "complete"),):
                        return False
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                        return False
                    # Actual selected control must have been mapped; do not
                    # invoke a hidden widget or infer the URL from its caption.
                    if not app.attachment_link.winfo_viewable():
                        return False
                    self.assertEqual(app.attachment_choice.current(), 0)
                    self.assertEqual(app.attachment_link.cget("text"), "查看所选任务 ↗")
                    self.assertIn("所选批次", app.attachment_summary.get())
                    app.attachment_link.invoke()
                elif step == 9:
                    if app.active or not opened.call_count:
                        return False
                    opened.assert_called_once_with(f"http://127.0.0.1:{app.api.port}/#task={task}", new=2)
                    exact = {"task_id": task, "state": "complete", "inline": True}
                    self.assertEqual(reads, [[], [exact], [exact]])  # current read, then explicit handoff
                    self.assertEqual(receipts, [thread_path(owner) + "/attachment-batches"] +
                                     [f"/api/tasks/{task}/files"] * 3)
                    self.assertEqual(app.api.task(task)["state"], "complete")
                    self.assertEqual(app.api.request(thread_path(owner))["messages"], [])
                    self.assertEqual(len(app.api.tasks()), 1)
                    return True
                step += 1
                return False

            def guarded(app):
                try:
                    return drive(app)
                except Exception:
                    release_first.set()
                    release_fresh.set()
                    release_worker.set()
                    raise

            fixture.run_app(db, guarded)
            retired()
            model.assert_not_called()
            chat.assert_not_called()
            with closing(sqlite3.connect(db)) as stored:
                self.assertEqual(stored.execute("SELECT id,outcome FROM workbench_tasks").fetchall(),
                                 [(task, "complete")])
                self.assertEqual(stored.execute("SELECT task_id,assistant_thread_id FROM workbench_chat_task_links").fetchall(),
                                 [(task, owner)])
                self.assertEqual(stored.execute("SELECT filename,digest FROM files ORDER BY seq").fetchall(),
                                 [(p.name, h) for p, h in originals])
                self.assertEqual(stored.execute("SELECT COUNT(*) FROM assistant_task_alerts WHERE task_id=?",
                                                (task,)).fetchone(), (1,))

            opened.reset_mock()
            reopened = False

            def cold(app):
                nonlocal reopened
                witness(app)
                if not app.snapshot or app.active:
                    return False
                if app.chat_id != owner:
                    app.activate(owner)
                    return False
                if not reopened:
                    if app.attachment_history_rows != ((task, "complete"),) or not app.attachment_link.winfo_viewable():
                        return False
                    self.assertEqual(app.attachment_links[owner], (task, "complete"))
                    app.attachment_link.invoke()
                    reopened = True
                    return False
                opened.assert_called_once_with(f"http://127.0.0.1:{app.api.port}/#task={task}", new=2)
                self.assertEqual(len(app.api.tasks()), 1)
                return True
            fixture.run_app(db, cold)
            retired()
