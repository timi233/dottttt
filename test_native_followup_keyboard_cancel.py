"""Keyboard cancellation at the last step must not create a follow-up/reminder."""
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
                     "requires isolated Linux Tk and loopback")
class FollowupFinalDecision(unittest.TestCase):
    def test_focused_cancel_never_commits_with_or_without_time(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        due = "2099-03-01 10:30"
        phases = [("取消甲", due, False, "Return"), ("取消乙", "", False, "KP_Enter"),
                  ("仅保存丙", "", True, "Return")]
        step_text = "复核两份资料：\nA-15 入库单\nB-27 退还单，保留𠮷字。"
        writes = []
        real = AssistantAPI.request

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append((path, dict(data)))
            return real(api, path, data, **kwargs)

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.sqlite"
            phase = 0

            def drive(app):
                nonlocal phase
                if not app.snapshot or app.active:
                    return False
                if phase in (1, 2):
                    self.assertEqual([p for p, _ in writes], [],
                                     "Return on focused Cancel created the follow-up")
                    self.assertEqual(app.snapshot["followups"], [])
                    self.assertEqual(app.snapshot["reminders"], [])
                if phase == len(phases):
                    self.assertEqual([p for p, _ in writes], [BASE + "/followups"])
                    return True
                title, when, save, key = phases[phase]
                frame = app.panels["followups"][0]
                app.tabs.select(frame)
                errors, visits = [], []
                timer = None

                def fill():
                    nonlocal timer
                    timer = None
                    dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                                and hasattr(w, "entry") and w.winfo_viewable() and w.grab_current() is w), None)
                    if dlg is None:
                        timer = app.root.after(10, fill)
                        return
                    try:
                        visits.append(dlg.title())
                        if len(visits) < 3:
                            dlg.entry.insert(0, title if len(visits) == 1 else step_text)
                            timer = app.root.after(10, fill)
                            dlg.ok()
                            return
                        self.assertEqual(visits, ["新建跟进", "下一步", "提醒时间"])
                        dlg.entry.insert(0, when)
                        labels = ("OK", "保存跟进") if save else ("Cancel", "取消")
                        button, = [w for bar in dlg.winfo_children() for w in bar.winfo_children()
                                   if w.winfo_class() in ("Button", "TButton") and w.cget("text") in labels]
                        button.focus_force()
                        dlg.update()
                        self.assertIs(dlg.focus_get(), button)
                        button.event_generate("<KeyPress-" + key + ">")
                    except Exception as exc:
                        errors.append(exc)
                        if dlg.winfo_exists():
                            dlg.cancel()

                def timeout():
                    errors.append(AssertionError("focused final action did not settle"))
                    for w in app.root.winfo_children():
                        if w.winfo_class() == "Toplevel":
                            w.cancel()

                alarm = app.root.after(3500, timeout)
                timer = app.root.after(10, fill)
                try:
                    ui.click(frame, "新建跟进")
                finally:
                    app.root.after_cancel(alarm)
                    if timer is not None:
                        app.root.after_cancel(timer)
                if errors:
                    raise errors[0]
                self.assertEqual(visits, ["新建跟进", "下一步", "提醒时间"])
                phase += 1
                return False

            with patch.object(AssistantAPI, "request", observe):
                ui.run_app(db, drive)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT text,next_step,due_at FROM assistant_followups").fetchall(),
                                 [(phases[-1][0], step_text, None)])
                for table in ("assistant_reminders", "assistant_alerts", "assistant_messages"):
                    self.assertEqual(conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
