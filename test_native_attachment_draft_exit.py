"""Ordinary Unix WM close with another chat's unsubmitted multi-original draft.

All originals, questions and actual database are disposable. No real model or
external service. The fixture uses the registered native close callback and a
real modal default-cancel / explicit-exit path when present.
"""
import os
import gc
from weakref import ref
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import thread_path
from evidence.desktop import test_ordinary_memory_native as native


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private Linux Tk display required")
class NativeAttachmentDraftExit(TestCase):
    def setUp(self):
        self._native_witnesses = []
        self.addCleanup(self._assert_owner_release)
        self.addCleanup(gc.collect)

    def _watch_native(self, app):
        from tkinter import Variable
        if any(name == "root" and witness() is app.root for name, witness in self._native_witnesses):
            return
        self._native_witnesses.append(("root", ref(app.root)))
        self._native_witnesses.extend((name, ref(value)) for name, value in vars(app).items()
                                      if isinstance(value, Variable))

    def _assert_owner_release(self):
        self.assertEqual([name for name, witness in self._native_witnesses if witness() is not None], [],
                         "draft-exit fixture retained native objects after owner teardown")

    def test_hidden_other_chat_draft_requires_explicit_exit_before_discard(self):
        with TemporaryDirectory(prefix="native-attachment-draft-exit-") as directory:
            base = Path(directory)
            db = base / "fixture.sqlite"
            paths = []
            original = (b"synthetic original A", b"synthetic original B")
            for i, body in enumerate(original):
                path = base / f"slot{i}" / "same.txt"
                path.parent.mkdir()
                path.write_bytes(body)
                paths.append(str(path))
            question = "这两份合成原件逐份核对编号"
            fixture = native.OrdinaryMemoryNative()
            owner, other = None, None
            stage = 0
            observed = {"cancelled": False, "confirmed": False, "reopened": False}
            def modal_choice(app, confirm):
                # Real Tk messagebox, not a substituted boolean reply. Its
                # nested event loop runs this callback while root's WM close
                # is waiting for the user. No real window manager is needed.
                tk = app.root.tk
                name = ".__tk__messagebox"
                if not int(tk.call("winfo", "exists", name)):
                    app.root.after(15, modal_choice, app, confirm)
                    return
                try:
                    message = str(tk.call(name + ".msg", "cget", "-text"))
                    self.assertIn("未提交", message)
                    self.assertIn("1 个会话", message)
                    self.assertIn("2 份附件", message)
                    self.assertNotIn(question, message)
                    self.assertNotIn("same.txt", message)
                    button = name + (".yes" if confirm else ".no")
                    if not int(tk.call("winfo", "ismapped", button)):
                        app.root.after(15, modal_choice, app, confirm)
                        return
                    self.assertEqual(str(tk.call(name + ".no", "cget", "-default")), "active")
                    observed["confirmed" if confirm else "cancelled"] = True
                    # Use genuine keyboard Return on the default No when the
                    # private X11 fixture is fully attested. Other native
                    # fixture layouts still exercise the actual button.
                    from evidence.browser.measure_offline_first_turn_webkit import private_display
                    from evidence.desktop.check_native_long_proposal_layout import press
                    keyboard = False
                    try:
                        private_display()
                        keyboard = not confirm
                    except (RuntimeError, ValueError, OSError):
                        pass
                    if keyboard:
                        # The fixture has no WM, so activate its visible modal
                        # default button as a user would. Product never forces.
                        tk.call("focus", "-force", button)
                        press(app.root, 0xff0d)
                    else:
                        tk.call(button, "invoke")
                except Exception:
                    # Avoid hanging a development test inside a native modal.
                    tk.call(name + ".no", "invoke")
                    raise
            def close(app, *, confirm):
                app.root.after(15, modal_choice, app, confirm)
                app.root.tk.call(app.root.protocol("WM_DELETE_WINDOW"))
            def drive(app):
                nonlocal owner, other, stage
                self._watch_native(app)
                if not app.snapshot or app.active:
                    return False
                if stage == 0:
                    with patch("tkinter.simpledialog.askstring", return_value="原合成会话"):
                        app.new_button.invoke()
                elif stage == 1:
                    if not app.chat_id:
                        return False
                    owner = app.chat_id
                    with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(paths)):
                        app.attach_button.invoke()
                elif stage == 2:
                    self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), original)
                    app.compose.insert("1.0", question)
                    with patch("tkinter.simpledialog.askstring", return_value="另一合成会话"):
                        app.new_button.invoke()
                elif stage == 3:
                    if app.chat_id == owner or not app.chat_id:
                        return False
                    other = app.chat_id
                    self.assertEqual(app.typed[owner], question)
                    self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), original)
                    self.assertFalse(app.attachment_list.winfo_viewable())
                    self.assertFalse(app.api.tasks())
                    # Actual close while the other conversation is visible.
                    # On old builds this returns only because root is ending.
                    close(app, confirm=False)
                elif stage == 4:
                    self.assertTrue(observed["cancelled"])
                    self.assertEqual(app.chat_id, other)
                    self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), original)
                    app.activate(owner)
                elif stage == 5:
                    if app.chat_id != owner:
                        return False
                    self.assertEqual(app.compose.get("1.0", "end-1c"), question)
                    self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), original)
                    self.assertEqual(app.attachment_list.size(), 2)
                    self.assertFalse(app.api.tasks())
                    close(app, confirm=True)
                else:
                    self.fail("explicit native close did not terminate")
                stage += 1
                return False
            fixture.run_app(db, drive)
            # Even on the old red, verify the concrete loss after actual
            # restart, rather than assuming the in-memory draft disappeared.
            def reopened(app):
                self._watch_native(app)
                if not app.snapshot or app.active or len(app.thread_rows) != 2:
                    return False
                if app.chat_id != owner:
                    app.activate(owner)
                    return False
                self.assertFalse(app.attachment_list.size())
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                self.assertEqual(app.api.request(thread_path(owner))["messages"], [])
                self.assertEqual(app.api.request(thread_path(other))["messages"], [])
                self.assertFalse(app.api.tasks())
                observed["reopened"] = True
                return True
            fixture.run_app(db, reopened)
            self.assertEqual(observed, {"cancelled": True, "confirmed": True, "reopened": True},
                             "close discarded another chat's unsubmitted originals/question without an explicit choice")

    def test_lost_registration_receipt_exit_warns_and_reopens_exact_collecting_task(self):
        from assistant_desktop import AssistantAPI, ClientError
        from hashlib import sha256
        with TemporaryDirectory(prefix="native-attachment-uncertain-exit-") as directory:
            base = Path(directory)
            db = base / "fixture.sqlite"
            paths = []
            original = (b"receipt original A", b"receipt original B")
            for i, body in enumerate(original):
                path = base / f"slot{i}" / "same.txt"
                path.parent.mkdir()
                path.write_bytes(body)
                paths.append(str(path))
            question = "这两份合成原件原任务"
            fixture = native.OrdinaryMemoryNative()
            seen = {"loss": None, "confirm": 0}
            writes = []
            owner = None
            stage = 0
            real = AssistantAPI.request
            def observe(api, path, data=None, **kw):
                result = real(api, path, data, **kw)
                if data is not None:
                    writes.append(path)
                if path.endswith("/attachment-batches") and data is not None and seen["loss"] is None:
                    seen["loss"] = result["batch_id"]
                    raise ClientError("合成故障：已登记但回执丢失")
                return result
            def yes(app):
                tk = app.root.tk
                name = ".__tk__messagebox"
                if not int(tk.call("winfo", "exists", name)) or not int(tk.call("winfo", "ismapped", name + ".yes")):
                    app.root.after(15, yes, app)
                    return
                try:
                    message = str(tk.call(name + ".msg", "cget", "-text"))
                    self.assertIn("1 批附件的提交结果尚未确认", message)
                    self.assertIn("避免重复提交", message)
                    self.assertIn("若原任务已经登记", message)
                    self.assertNotIn("保留未提交的草稿", message)
                    self.assertNotIn(question, message)
                    self.assertEqual(str(tk.call(name + ".no", "cget", "-default")), "active")
                    seen["confirm"] += 1
                    tk.call(name + ".yes", "invoke")
                except Exception:
                    tk.call(name + ".no", "invoke")
                    raise
            def drive(app):
                nonlocal owner, stage
                self._watch_native(app)
                if not app.snapshot or app.active:
                    return False
                if stage == 0:
                    with patch("tkinter.simpledialog.askstring", return_value="原任务合成会话"):
                        app.new_button.invoke()
                elif stage == 1:
                    if not app.chat_id:
                        return False
                    owner = app.chat_id
                    with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(paths)):
                        app.attach_button.invoke()
                elif stage == 2:
                    self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), original)
                    app.compose.insert("1.0", question)
                    app.send_button.invoke()
                elif stage == 3:
                    if owner not in app.attachment_pending or seen["loss"] is None:
                        return False
                    self.assertEqual(app.api.task(seen["loss"])["state"], "collecting")
                    self.assertEqual(app.api.task(seen["loss"])["ready"], 0)
                    self.assertEqual(len(app.api.tasks()), 1)
                    app.root.after(15, yes, app)
                    app.root.tk.call(app.root.protocol("WM_DELETE_WINDOW"))
                else:
                    self.fail("explicit close did not terminate")
                stage += 1
                return False
            with patch.object(AssistantAPI, "request", observe):
                fixture.run_app(db, drive)
                count = len(writes)
                def reopened(app):
                    self._watch_native(app)
                    if not app.snapshot or app.active or not app.attachment_resume_rows.get(owner):
                        return False
                    self.assertEqual(app.chat_id, owner)
                    self.assertFalse(app.attachment_pending)
                    self.assertFalse(app.attachment_drafts)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                    rows = app.attachment_resume_rows[owner]
                    self.assertEqual(len(rows), 1)
                    row = rows[0]
                    self.assertEqual(row.task_id, seen["loss"])
                    self.assertEqual(row.received, 0)
                    self.assertEqual(row.instruction, question)
                    self.assertEqual(row.missing, tuple(("same.txt", sha256(raw).hexdigest()) for raw in original))
                    self.assertEqual(len(app.api.tasks()), 1)
                    self.assertEqual(len(writes), count)
                    return True
                fixture.run_app(db, reopened)
            self.assertEqual(seen["confirm"], 1)
            self.assertEqual(len([p for p in writes if p.endswith("/attachment-batches")]), 1)
            self.assertFalse(any(p.endswith("/files") for p in writes))

    def test_windows_shell_hide_keeps_draft_and_only_stop_requires_confirmation(self):
        # Real windows_launcher GUI and ordinary loopback service on the
        # Linux fixture. This is NOT evidence of a Windows installed runtime.
        import tkinter as tk
        from time import monotonic
        import traceback
        import windows_launcher as launcher
        from assistant_desktop import AssistantAPI, BASE
        from test_task_alerts import running_service
        with TemporaryDirectory(prefix="native-service-window-draft-exit-") as directory:
            base = Path(directory)
            db = base / "fixture.sqlite"
            paths = []
            raw = (b"service window A", b"service window B")
            for i, body in enumerate(raw):
                path = base / str(i) / "same.txt"
                path.parent.mkdir()
                path.write_bytes(body)
                paths.append(str(path))
            question = "合成服务窗口的草稿问题"
            with running_service(db) as port:
                api = AssistantAPI(port)
                owner = api.request(BASE + "/threads", {"title": "服务窗口合成会话"})["id"]
                stage = 0
                observed = {"hidden": 0, "cancel": 0, "yes": 0, "restored": 0}
                errors = []
                limit = monotonic() + 12
                root = tk.Tk()
                real = launcher.InstalledWindow
                def modal(control, conf):
                    name = control._w + ".__tk__messagebox"
                    script = control.tk
                    if not int(script.call("winfo", "exists", name)) or not int(script.call("winfo", "ismapped", name + ".yes")):
                        if monotonic() >= limit:
                            errors.append("explicit stop did not show the draft modal")
                            root.quit()
                        else:
                            control.after(15, modal, control, conf)
                        return
                    try:
                        message = str(script.call(name + ".msg", "cget", "-text"))
                        self.assertIn("1 个会话", message)
                        self.assertIn("2 份附件", message)
                        self.assertNotIn(question, message)
                        self.assertEqual(str(script.call(name + ".no", "cget", "-default")), "active")
                        observed["yes" if conf else "cancel"] += 1
                        script.call(name + (".yes" if conf else ".no"), "invoke")
                    except Exception:
                        errors.append(traceback.format_exc())
                        script.call(name + ".no", "invoke")
                        root.quit()
                def build(window, *args, **kwargs):
                    app = real(window, *args, **kwargs)
                    self._watch_native(app)
                    def button(control, label):
                        box, = control.winfo_children()
                        item, = [w for w in box.winfo_children() if w.winfo_class()=="TButton" and w.cget("text")==label]
                        self.assertTrue(item.winfo_viewable())
                        return item
                    def schedule():
                        if callback := drive_ref():
                            window.after(25, callback)
                    def drive():
                        nonlocal stage
                        try:
                            self.assertLess(monotonic(), limit)
                            if not app.snapshot or app.active or app.chat_id != owner:
                                schedule()
                                return
                            control, = [w for w in window.winfo_children() if isinstance(w, tk.Toplevel)
                                        and w.title() == launcher.CONTROL_TITLE]
                            if stage == 0:
                                with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(paths)):
                                    app.attach_button.invoke()
                            elif stage == 1:
                                self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), raw)
                                app.compose.insert("1.0", question)
                                window.tk.call(window.protocol("WM_DELETE_WINDOW"))
                                self.assertEqual(window.state(), "withdrawn")
                                observed["hidden"] += 1
                            elif stage == 2:
                                if not control.winfo_viewable():
                                    schedule()
                                    return
                                self.assertEqual(observed["cancel"], 0)
                                control.after(15, modal, control, False)
                                button(control, "退出本机服务").invoke()
                                self.assertEqual(observed["cancel"], 1)
                                self.assertEqual(window.state(), "withdrawn")
                                self.assertFalse(api.tasks())
                            elif stage == 3:
                                button(control, "返回助手").invoke()
                            elif stage == 4:
                                if not window.winfo_viewable():
                                    schedule()
                                    return
                                self.assertEqual(app.compose.get("1.0", "end-1c"), question)
                                self.assertEqual(tuple(f.data for f in app.attachment_drafts[owner]), raw)
                                self.assertEqual(app.attachment_list.size(), 2)
                                observed["restored"] += 1
                                window.tk.call(window.protocol("WM_DELETE_WINDOW"))
                                self.assertEqual(window.state(), "withdrawn")
                                observed["hidden"] += 1
                            elif stage == 5:
                                if not control.winfo_viewable():
                                    schedule()
                                    return
                                control.after(15, modal, control, True)
                                button(control, "退出本机服务").invoke()
                                self.assertEqual(observed["yes"], 1)
                                return
                            stage += 1
                            schedule()
                        except Exception:
                            errors.append(traceback.format_exc())
                            window.quit()
                    drive_ref = ref(drive)
                    window.after(50, drive)
                    return app
                with patch.object(launcher, "InstalledWindow", build):
                    launcher.run_gui(port, root=root)
                del root
                self.assertEqual(errors, [])
                self.assertEqual(observed, {"hidden": 2, "cancel": 1, "yes": 1, "restored": 1})
                self.assertFalse(api.tasks())
                self.assertEqual(api.request(thread_path(owner))["messages"], [])
