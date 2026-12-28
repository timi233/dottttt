"""Actual ordinary reminders: reject a mistyped local time in the still-editable dialog."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from evidence.desktop import test_ordinary_memory_native as native

TEXT = "归还借来的合成相册"
BAD, GOOD = "2099-02-30 10:45", "2099-03-01 10:45"


def exercise(folder, cancel):
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    loopback_only_linux()
    ui = native.OrdinaryMemoryNative()
    db = Path(folder) / "test.sqlite"
    writes, errors, states = [], [], []
    real = AssistantAPI.request

    def request(api, path, data=None, **kw):
        if data is not None:
            writes.append((path, dict(data)))
        return real(api, path, data, **kw)

    entered = False
    def drive(app):
        nonlocal entered
        if not app.snapshot or app.active:
            return False
        if entered:
            return True
        entered = True
        frame = app.panels["reminders"][0]
        app.tabs.select(frame)
        def step():
            dlg = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                        and hasattr(w, "entry") and w.winfo_viewable() and w.grab_current() is w), None)
            if dlg is None:
                app.root.after(10, step)
                return
            try:
                if not states:
                    ui.assertEqual(dlg.title(), "新建提醒")
                    dlg.entry.insert(0, TEXT)
                    states.append("text")
                    app.root.after(10, step)
                    dlg.ok()
                    return
                ui.assertEqual(dlg.title(), "提醒时间")
                dlg.entry.delete(0, "end")
                dlg.entry.insert(0, BAD)
                # The isolated Xorg fixture has no window manager. Explicitly
                # place focus on Save as a keyboard user would before pressing
                # Return. Never force or patch focus after the failed save.
                save, = [button for bar in dlg.winfo_children() for button in bar.winfo_children()
                         if button.winfo_class() == "TButton" and button.cget("text") == "保存提醒"]
                save.focus_force()
                dlg.update()
                ui.assertEqual(dlg.focus_get(), save, "keyboard Save must actually receive focus")
                save.event_generate("<Return>")
                dlg.update()
                ui.assertTrue(dlg.winfo_exists(), "invalid time discarded the ordinary reminder editor and its text")
                ui.assertEqual(dlg.entry.get(), BAD)
                dlg.update_idletasks()
                ui.assertEqual(dlg.focus_lastfor(), dlg.entry)
                ui.assertEqual(dlg.focus_get(), dlg.entry, "invalid Save must restore keyboard focus to time")
                ui.assertIn("时间", dlg.feedback.cget("text"))
                ui.assertIn("未保存", dlg.feedback.cget("text"))
                ui.assertTrue(dlg.feedback.winfo_viewable())
                ui.assertEqual(writes, [])
                states.append("correctable")
                if cancel:
                    dlg.cancel()
                else:
                    dlg.entry.delete(0, "end")
                    dlg.entry.insert(0, GOOD)
                    ui.assertEqual(writes, [])
                    dlg.entry.event_generate("<Return>")
            except Exception as exc:
                errors.append(exc)
                if dlg.winfo_exists():
                    dlg.cancel()
        def timeout():
            errors.append(AssertionError("reminder editor did not settle"))
            for w in app.root.winfo_children():
                if w.winfo_class() == "Toplevel":
                    w.destroy()
        token = app.root.after(3500, timeout)
        app.root.after(10, step)
        try:
            ui.click(frame, "新建提醒")
        finally:
            app.root.after_cancel(token)
        if errors:
            raise errors[0]
        ui.assertEqual(states, ["text", "correctable"])
        return False

    with patch.object(AssistantAPI, "request", request):
        ui.run_app(db, drive)
    ui.assertEqual([p for p, _ in writes], [] if cancel else [BASE + "/reminders"])
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        rows = con.execute("SELECT text, due_at, state FROM assistant_reminders").fetchall()
        ui.assertEqual(rows, [] if cancel else [(TEXT, writes[0][1]["due_at"], "scheduled")])
        if rows:
            ui.assertEqual(rows[0][1][:19], local_to_utc(GOOD)[:19])
        for table in ("messages", "alerts"):
            ui.assertEqual(con.execute("SELECT count(*) FROM assistant_" + table).fetchone()[0], 0)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "requires private Linux loopback and real Tk")
class ReminderTimeEditor(unittest.TestCase):
    def test_invalid_date_can_be_corrected_without_reentering_text(self):
        self.run_case("correct")

    def test_invalid_date_can_be_discarded_without_creating_anything(self):
        self.run_case("cancel")

    def run_case(self, mode):
        with TemporaryDirectory() as tmp:
            p = subprocess.run([sys.executable, "-B", __file__, tmp, mode], capture_output=True, text=True, timeout=25)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr[-2200:])


if __name__ == "__main__":
    exercise(sys.argv[1], sys.argv[2] == "cancel") if len(sys.argv) == 3 else unittest.main()
