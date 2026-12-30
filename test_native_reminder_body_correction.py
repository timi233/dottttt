"""The ordinary native one-off reminder keeps the original long paste for correction."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "requires private Linux loopback and real Tk")
class ReminderBodyCorrection(unittest.TestCase):
    def test_fix_or_cancel_overlong_body_before_picking_time(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        ending = "𠮷：仅在拿到样品后归还。"
        body = "展" * (2048 - len(ending)) + ending
        pasted = "删" + body
        writes, phases = [], []
        real = AssistantAPI.request

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, dict(data)))
            return real(api, path, data, **kwargs)

        def labels(widget):
            for w in widget.winfo_children():
                if w.winfo_class() in ("Label", "TLabel"):
                    yield str(w.cget("text"))
                yield from labels(w)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if len(phases) == 2:
                self.assertEqual([p for p, _ in writes], [BASE + "/reminders"])
                self.assertEqual(writes[0][1]["text"], body)
                return True
            self.assertEqual(writes, [])
            correct = bool(phases)
            expected = ["paste", "correct", "time"] if correct else ["paste", "cancel"]
            visits, errors = [], []
            frame = app.panels["reminders"][0]
            app.tabs.select(frame)
            pending = None

            def step():
                nonlocal pending
                dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                            and hasattr(w, "entry") and w.winfo_viewable() and w.grab_current() is w), None)
                if dlg is None:
                    pending = app.root.after(10, step)
                    return
                try:
                    self.assertEqual(writes, [])
                    if not visits:
                        self.assertEqual(dlg.title(), "新建提醒")
                        app.root.clipboard_clear()
                        app.root.clipboard_append(pasted)
                        dlg.entry.focus_force()
                        dlg.update()
                        dlg.entry.event_generate("<<Paste>>")
                        dlg.update()
                        self.assertEqual(dlg.entry.get(), pasted)
                        visits.append("paste")
                        pending = app.root.after(10, step)
                        dlg.ok()
                    elif len(visits) == 1:
                        self.assertEqual(dlg.title(), "新建提醒")
                        self.assertEqual(dlg.entry.get(), pasted, "keep the full editable paste including its suffix")
                        feedback = " ".join(labels(dlg))
                        for token in ("2048", "2049", "1 字", "未保存"):
                            self.assertIn(token, feedback)
                        if correct:
                            visits.append("correct")
                            dlg.entry.delete(0, 1)
                            self.assertEqual(dlg.entry.get(), body)
                            pending = app.root.after(10, step)
                            dlg.ok()
                        else:
                            visits.append("cancel")
                            dlg.cancel()
                    else:
                        self.assertEqual(dlg.title(), "提醒时间")
                        visits.append("time")
                        dlg.entry.delete(0, "end")
                        dlg.entry.insert(0, "2099-03-01 10:45")
                        dlg.ok()
                except Exception as exc:
                    errors.append(exc)
                    if dlg.winfo_exists():
                        dlg.cancel()

            def timeout():
                errors.append(AssertionError("reminder form did not settle"))
                for w in app.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.cancel()

            alarm = app.root.after(3500, timeout)
            pending = app.root.after(10, step)
            try:
                ui.click(frame, "新建提醒")
            finally:
                app.root.after_cancel(alarm)
                app.root.after_cancel(pending)
            if errors:
                raise errors[0]
            self.assertEqual(visits, expected, "overlong reminder closed without a correction field")
            phases.append(visits)
            return False

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.sqlite"
            with patch.object(AssistantAPI, "request", observe):
                ui.run_app(db, drive)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT text,state FROM assistant_reminders").fetchall(),
                                 [(body, "scheduled")])
