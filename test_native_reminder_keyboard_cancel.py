"""Enter on the focused Cancel in the one-off time dialog must not schedule."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires isolated Tk and loopback")
class ReminderKeyboardDecision(unittest.TestCase):
    def test_return_on_cancel_does_not_schedule_even_with_valid_time(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        driver = native.OrdinaryMemoryNative()
        posts = []
        real = AssistantAPI.request
        when = "2098-04-12 09:30"
        cases = [("不要创建甲", "取消", "Return"), ("不要创建乙", "取消", "KP_Enter"),
                 ("保留这一条", "保存提醒", "KP_Enter")]

        def observe(api, path, data=None, **kw):
            if data is not None:
                posts.append((path, dict(data)))
            return real(api, path, data, **kw)

        with TemporaryDirectory() as folder:
            db = Path(folder) / "ordinary.sqlite"
            phase = 0

            def drive(app):
                nonlocal phase
                if not app.snapshot or app.active:
                    return False
                if phase in (1, 2):
                    self.assertEqual(posts, [], "Enter on the focused Cancel sent a reminder write")
                    self.assertEqual(app.snapshot.get("reminders"), [])
                if phase == len(cases):
                    self.assertEqual([p for p, _ in posts], [BASE + "/reminders"])
                    self.assertEqual(posts[0][1]["text"], cases[-1][0])
                    return True
                body, label, key = cases[phase]
                frame = app.panels["reminders"][0]
                app.tabs.select(frame)
                errors, modals = [], []

                def step():
                    dialog = next((w for w in app.root.winfo_children()
                                   if w.winfo_class() == "Toplevel" and hasattr(w, "entry")
                                   and w.winfo_viewable() and w.grab_current() is w), None)
                    if dialog is None:
                        app.root.after(10, step)
                        return
                    try:
                        modals.append(dialog.title())
                        if len(modals) == 1:
                            self.assertEqual(dialog.title(), "新建提醒")
                            dialog.entry.insert(0, body)
                            app.root.after(10, step)
                            dialog.ok()
                            return
                        self.assertEqual(dialog.title(), "提醒时间")
                        dialog.entry.delete(0, "end")
                        dialog.entry.insert(0, when)
                        button, = [w for bar in dialog.winfo_children() for w in bar.winfo_children()
                                   if w.winfo_class() == "TButton" and w.cget("text") == label]
                        button.focus_force()
                        dialog.update()
                        self.assertIs(dialog.focus_get(), button)
                        button.event_generate("<KeyPress-" + key + ">")
                    except Exception as exc:
                        errors.append(exc)
                        if dialog.winfo_exists():
                            dialog.cancel()

                def timeout():
                    errors.append(AssertionError(f"{key} on {label} left time dialog open"))
                    for w in app.root.winfo_children():
                        if w.winfo_class() == "Toplevel":
                            w.cancel()

                alarm = app.root.after(3500, timeout)
                app.root.after(10, step)
                try:
                    driver.click(frame, "新建提醒")
                finally:
                    app.root.after_cancel(alarm)
                if errors:
                    raise errors[0]
                self.assertEqual(modals, ["新建提醒", "提醒时间"])
                phase += 1
                return False

            with patch.object(AssistantAPI, "request", observe):
                driver.run_app(db, drive)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT text, due_at, state FROM assistant_reminders").fetchall(),
                                 [(cases[-1][0], posts[0][1]["due_at"], "scheduled")])
                self.assertEqual(posts[0][1]["due_at"][:19], local_to_utc(when)[:19])
                for name in ("assistant_alerts", "assistant_followups", "assistant_messages"):
                    self.assertEqual(conn.execute("SELECT count(*) FROM " + name).fetchone()[0], 0)
