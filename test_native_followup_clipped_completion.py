"""The final native confirmation identifies the actual obligation, not just an opaque ID."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, reminder_plan_clock
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real Tk/X11 required")
class ClippedCompletion(unittest.TestCase):
    def test_clipped_step(self):
        self.review("next_step")

    def test_clipped_title(self):
        self.review("text")

    def review(self, varying):
        ui = native.OrdinaryMemoryNative()
        due = "2099-05-01T08:00:00+08:00"
        title = "交还外借设备"
        prefix = "核对借出清单、记录设备编号并与经办人复核；" * 6
        self.assertGreater(len(prefix), 100)
        destinations = ("南馆接收台", "东馆收件处")
        with TemporaryDirectory() as folder:
            db = Path(folder) / "followups.sqlite"
            with closing(AssistantStore(db)) as store:
                rows = [store.new_followup(title, prefix + dest + "收取签字回执", due)
                        if varying == "next_step" else
                        store.new_followup(prefix + dest + "设备交接", title, due)
                        for dest in destinations]
            real = AssistantAPI.request
            writes, reviews = [], []

            def wire(api, path, data=None, **kwargs):
                if data is not None:
                    writes.append((path, data.copy()))
                return real(api, path, data, **kwargs)

            def settled(app):
                if not app.snapshot or app.active:
                    return False
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["followups"]},
                                 {rows[0]["id"]:"open", rows[1]["id"]:"done"})
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["reminders"]},
                                 {rows[0]["reminder_id"]:"scheduled", rows[1]["reminder_id"]:"cancelled"})
                return True

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                n = len(reviews)
                if n >= 2:
                    return settled(app)
                self.assertEqual(writes, [])
                frame, _, box, _ = app.panels["followups"]
                app.tabs.select(frame)
                target = rows[n]
                idx = [r["id"] for r in app.snapshot["followups"]].index(target["id"])
                box.selection_clear(0, "end")
                box.selection_set(idx)
                app.panel_detail("followups")
                tk, modal = app.root.tk, ".__tk__messagebox"
                def respond():
                    if not int(tk.call("winfo", "exists", modal)):
                        app.root.after(5, respond)
                        return
                    reviews.append((str(tk.call(modal + ".msg", "cget", "-text")),
                                    str(tk.call(modal + ".no", "cget", "-default"))))
                    tk.call(modal + (".no" if n == 0 else ".yes"), "invoke")
                alarm = app.root.after(3000, lambda: tk.call("destroy", modal))
                try:
                    app.root.after(5, respond)
                    ui.click(frame, "完成所选")
                finally:
                    app.root.after_cancel(alarm)
                text, default = reviews[n]
                self.assertIn(destinations[n], text)
                self.assertNotIn(destinations[1-n], text)
                self.assertEqual(default, "active")
                self.assertIn(target["id"], text)
                self.assertIn(title, text)
                for stamp in reminder_plan_clock(target["due_at"]):
                    self.assertIn(stamp, text)
                return False

            with patch.object(AssistantAPI, "request", wire):
                ui.run_app(db, drive)
                ui.run_app(db, settled)
            self.assertEqual(len(writes), 1)
            path, payload = writes[0]
            self.assertEqual((path, payload["id"], payload["complete"]), (BASE + "/followups", rows[1]["id"], True))
