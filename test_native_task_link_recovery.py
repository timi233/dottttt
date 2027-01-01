"""No default browser: manually recover the exact task link from a restarted native notice."""
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import sys
import unittest
import webbrowser

from assistant_desktop import AssistantAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_proposal_http import local_app
import test_word_pair_workbench as wp


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private Linux Tk display required")
class TaskLinkRecovery(unittest.TestCase):
    def test_failed_browser_launch_retains_copyable_exact_link_without_reopening_or_writing(self):
        sql = Path(self.enterContext(TemporaryDirectory())) / "handoff.sqlite"
        fixture = wp.WordPairWorkbench()
        tasks = []
        with local_app(sql) as port:
            for letter in "ab":
                chat = fixture.thread(port)
                rid = letter * 32
                task, _ = fixture.batch(port, chat, rid=rid)
                for i, data in enumerate(wp.DOCS):
                    self.assertEqual(fixture.call(port, f"/api/tasks/{task}/files", {
                        "filename": wp.SAME_NAME, "event_id": f"{rid}:{i}", "data": b64encode(data).decode()
                    })[0], 200)
                fixture.result(port, task)
                tasks.append(task)

        native_case = native.OrdinaryMemoryNative()
        reads, writes, observed = [], [], []
        original = AssistantAPI.request
        def record(api, path, data=None, **kwargs):
            (reads if data is None else writes).append(path)
            return original(api, path, data, **kwargs)
        stage = [0]
        def drive(app):
            if not app.snapshot or app.active:
                return False
            root = app.root
            frame, _, box, _ = app.panels["alerts"]
            if not stage[0]:
                app.compose.insert("1.0", "合成未发送草稿")
                root.clipboard_clear(); root.clipboard_append("untouched synthetic clipboard")
                app.tabs.select(frame)
                stage[0] = 1
                return False
            self.assertEqual([r["text"] for r in app.snapshot["alerts"]].count(app.snapshot["alerts"][0]["text"]), 2)
            for idx, task in enumerate(tasks):
                i, = [i for i,r in enumerate(app.snapshot["alerts"]) if r["task_id"] == task]
                box.selection_clear(0, "end");box.selection_set(i);box.event_generate("<<ListboxSelect>>")
                reads.clear()
                expected = f"http://127.0.0.1:{app.api.port}/#task={task}"
                active = True
                def visit():
                    if not active:
                        return
                    dialogs = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]
                    if not dialogs:
                        root.after(15, visit)
                        return
                    dialog, = dialogs
                    try:
                        def walk(w):
                            for child in w.winfo_children():
                                yield child
                                yield from walk(child)
                        entry, = [c for c in walk(dialog) if c.winfo_class()=="TEntry"]
                        observed.append((entry.get(), str(entry.cget("state")), bool(entry.selection_present()),
                                         entry.index("sel.first"), entry.index("sel.last"),
                                         root.clipboard_get(), app.compose.get("1.0","end-1c")))
                        if idx == 0:
                            entry.event_generate("<<Copy>>")
                        else:
                            button, = [c for c in walk(dialog) if c.winfo_class() == "TButton"
                                       and c.cget("text") == "复制链接"]
                            button.invoke()
                    finally:
                        dialog.tk.call(dialog.protocol("WM_DELETE_WINDOW"))
                def stop_unexpected_dialog():
                    for child in root.winfo_children():
                        if child.winfo_class() == "Toplevel":
                            child.destroy()
                alarm = root.after(3000, stop_unexpected_dialog)
                timer = root.after(15, visit)
                try:
                    native_case.click(frame, "打开任务")
                finally:
                    active = False
                    root.after_cancel(timer)
                    root.after_cancel(alarm)
                self.assertEqual(len(observed), idx+1, "failed handoff left no readable URL-only selection")
                self.assertEqual(observed[-1], (expected,"readonly",True,0,len(expected),
                                 "untouched synthetic clipboard" if idx == 0 else
                                 f"http://127.0.0.1:{app.api.port}/#task={tasks[0]}", "合成未发送草稿"))
                self.assertEqual(root.clipboard_get(),expected)
                self.assertEqual(reads,[]); self.assertEqual(writes,[])
                self.assertEqual(app.tabs.select(),str(frame))
                self.assertEqual(box.curselection(),(i,))
            self.assertEqual([c.args[0] for c in attempted.call_args_list], [
                f"http://127.0.0.1:{app.api.port}/#task={t}" for t in tasks])
            self.assertTrue(all(r["state"] == "unread" for r in app.snapshot["alerts"]))
            return True
        with patch.object(AssistantAPI, "request", record), patch("assistant_desktop.webbrowser.open",
                side_effect=[False,webbrowser.Error("synthetic no default browser")]) as attempted, patch(
                "server.ask_model", side_effect=AssertionError("no inference")) as model:
            native_case.run_app(sql, drive, discard_verified_text=True)
            model.assert_not_called()

    def _exercise_handoff_keys(self, key):
        """Drive the actual modal; no server/browser/owner clipboard is involved."""
        import tkinter as tk
        from tkinter import ttk
        from types import SimpleNamespace
        from assistant_desktop import AssistantWindow

        root = tk.Tk()
        self.addCleanup(root.destroy)
        opener = ttk.Button(root, text="打开任务")
        opener.pack()
        root.update()
        opener.focus_force()
        root.update()
        root.clipboard_clear()
        root.clipboard_append("保留原剪贴板")
        app = SimpleNamespace(root=root, tk=tk, ttk=ttk, api=SimpleNamespace(port=8100),
                              status=tk.StringVar(master=root))
        expected = "http://127.0.0.1:8100/#task=synthetic-task"
        errors, outcomes = [], []
        def drive():
            dialog = root.grab_current()
            if not dialog or not dialog.winfo_viewable():
                root.after(10, drive)
                return
            def walk(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from walk(child)
            try:
                entry, = [w for w in walk(dialog) if w.winfo_class() == "TEntry"]
                buttons = {str(w.cget("text")):w for w in walk(dialog) if w.winfo_class() == "TButton"}
                def press(widget):
                    widget.focus_force()
                    root.update()
                    self.assertEqual(root.focus_get(), widget)
                    widget.event_generate(key)
                    root.update()
                press(entry)
                self.assertEqual(root.clipboard_get(), "保留原剪贴板")
                self.assertTrue(dialog.winfo_exists())
                press(buttons["复制链接"])
                self.assertEqual(root.clipboard_get(), expected)
                self.assertTrue(dialog.winfo_exists())
                root.clipboard_clear()
                root.clipboard_append("关闭不复制")
                press(buttons["关闭"])
                self.assertFalse(dialog.winfo_exists())
                self.assertEqual(root.clipboard_get(), "关闭不复制")
                outcomes.append(True)
            except BaseException as exc:
                errors.append(exc)
            finally:
                if dialog.winfo_exists():
                    dialog.cancel()
        timer = root.after(10, drive)
        def abort():
            errors.append(AssertionError("task link dialog failed to become ready"))
            for w in root.winfo_children():
                if w.winfo_class() == "Toplevel":
                    w.cancel()
        deadline = root.after(3000, abort)
        try:
            with patch("assistant_desktop.webbrowser.open", return_value=False) as attempt:
                AssistantWindow._open_workbench_task(app, "synthetic-task")
            if errors:
                raise errors[0]
            self.assertEqual(outcomes, [True])
            root.update()
            self.assertEqual(root.focus_get(), opener)
            attempt.assert_called_once_with(expected, new=2)
        finally:
            root.after_cancel(timer)
            root.after_cancel(deadline)

    def test_handoff_return_activates_only_focused_button(self):
        self._exercise_handoff_keys("<Return>")

    def test_handoff_keypad_enter_activates_only_focused_button(self):
        self._exercise_handoff_keys("<KP_Enter>")
