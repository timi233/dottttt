"""Oversized approval-draft text stays editable and is never silently submitted."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private Linux Tk and loopback required")
class NativeDraftBodyCorrection(unittest.TestCase):
    def test_fix_or_cancel_without_losing_the_body_or_approving_a_draft(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        suffix = "\n例外：𠮷馆的凭证请保留。"
        body = "甲" * (8000 - len(suffix)) + suffix
        pasted = body + "误"
        writes = []
        request = AssistantAPI.request
        def record(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, dict(data)))
            return request(api, path, data, **kwargs)

        def edit(app, *, save):
            seen, failures = [], []
            timer = None
            def visit():
                nonlocal timer
                timer = None
                modal = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                              and w.title() == "新建待确认草稿" and w.grab_current() is w), None)
                if modal is None or not modal.winfo_viewable():
                    timer = app.root.after(10, visit)
                    return
                try:
                    entry = modal.entry
                    entry.focus_force()
                    app.root.clipboard_clear()
                    app.root.clipboard_append(pasted)
                    modal.update()
                    entry.event_generate("<<Paste>>")
                    modal.update()
                    entry = modal.entry
                    def value():
                        return (entry.get("1.0", "end-1c") if entry.winfo_class() == "Text" else entry.get())
                    self.assertEqual(value(), pasted)
                    modal.ok()
                    self.assertTrue(modal.winfo_exists(), "the 8001-character draft vanished after Save")
                    self.assertIn("8001", str(modal.feedback.cget("text")))
                    self.assertEqual(value(), pasted, "the final exception sentence was clipped")
                    self.assertEqual(writes, [])
                    if save:
                        self.assertEqual(entry.winfo_class(), "Text")
                        entry.delete("end-2c", "end-1c")
                        self.assertEqual(value(), body)
                        modal.ok()
                    else:
                        modal.cancel()
                    seen.append(True)
                except Exception as exc:
                    failures.append(exc)
                    if modal.winfo_exists():
                        modal.cancel()
            def timeout():
                failures.append(AssertionError("draft editor never completed"))
                for w in app.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.cancel()
            timer = app.root.after(5, visit)
            alarm = app.root.after(4000, timeout)
            try:
                app._draft_new_button.invoke()
            finally:
                app.root.after_cancel(alarm)
                if timer is not None:
                    app.root.after_cancel(timer)
            if failures:
                raise failures[0]
            self.assertEqual(seen, [True])

        case = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as directory:
            db = Path(directory) / "fixture.sqlite"
            phase = 0
            def drive(app):
                nonlocal phase
                if not app.snapshot or app.active:
                    return False
                if phase == 0:
                    app.tabs.select(app.panels["drafts"][0])
                    edit(app, save=False)
                elif phase == 1:
                    self.assertEqual(app.snapshot["drafts"], [])
                    self.assertEqual(writes, [])
                    edit(app, save=True)
                else:
                    self.assertEqual(len(writes), 1)
                    path, data = writes[0]
                    self.assertEqual((path, data["text"]), (BASE + "/drafts", body))
                    self.assertNotIn("approve", data)
                    self.assertEqual(app.snapshot["drafts"][0]["id"], data["request_id"])
                    return True
                phase += 1
                return False
            with patch.object(AssistantAPI, "request", record):
                case.run_app(db, drive)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT id,text,state FROM assistant_drafts").fetchall(),
                                 [(writes[0][1]["request_id"], body, "pending")])
