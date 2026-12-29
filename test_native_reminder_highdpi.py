"""Cold 144 DPI: a compact reminder overview and navigation in the loaded list."""
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, reminder_plan_clock
from evidence.desktop import test_ordinary_memory_native as native
from test_native_next_reminder import seed_next, durable_next


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native X11 required")
class HighDpiReminderOverview(unittest.TestCase):
    def test_overview_and_earliest_row_reachable_with_full_clocks(self):
        import tkinter as tk
        from tkinter import font
        seed = tk.Tk()
        seed.withdraw()
        saved = seed.tk.call("tk", "scaling")
        try:
            seed.tk.call("tk", "scaling", 2.0)
            self.assertGreater(float(seed.tk.call("tk", "scaling")), 1.9)
            seed.destroy()
            seed = None
            db = Path(self.enterContext(TemporaryDirectory())).resolve() / "local.sqlite"
            instant = "2097-04-20T08:30:00.123456+00:00"
            with patch("test_native_next_reminder.NEXT", instant):
                history, upcoming = seed_next(db)
            before = durable_next(db)
            calls = []
            request = AssistantAPI.request

            def observed(api, path, data=None, **kwargs):
                calls.append((path, data is not None))
                return request(api, path, data, **kwargs)

            def drive(app):
                if not app.snapshot or "snapshot" in app.active:
                    return False
                self.assertGreater(float(app.root.tk.call("tk", "scaling")), 1.9)
                draft = "暂存这句话，不提交。"
                app.compose.insert("1.0", draft)
                app.compose.tag_add("sel", "1.0", "1.2")
                app.root.geometry("700x500")
                frame, _, box, detail = app.panels["reminders"]
                app.tabs.select(frame)
                app.root.update_idletasks()
                summary = app._reminder_summary
                label_font = (summary.cget("font") or app.ttk.Style(summary).lookup("TLabel", "font")
                              or "TkDefaultFont")
                metrics = font.Font(root=app.root, font=label_font)
                local, utc = reminder_plan_clock(instant)
                for width in (700, 1060, 700):
                    app.root.geometry(f"{width}x500")
                    app.root.update_idletasks()
                    self.assertTrue(summary.winfo_viewable())
                    text = str(summary.cget("text"))
                    for required in ("待触发 3 条", "共 19 条", "最早计划", "同刻 2 条",
                                     "本机服务须保持运行", local, utc):
                        self.assertIn(required, text)
                    lines = text.splitlines()
                    print("READING", width, summary.winfo_width(), [metrics.measure(line) for line in lines], metrics.metrics("linespace"), flush=True)
                    self.assertLessEqual(max(metrics.measure(line) for line in lines),
                                         summary.winfo_width(), "summary line clipped")
                    self.assertGreaterEqual(summary.winfo_height(), metrics.metrics("linespace") * len(lines))
                    self.assertLessEqual(summary.winfo_rootx() + summary.winfo_width(),
                                         frame.winfo_rootx() + frame.winfo_width())
                jump, = [w for w in app._reminder_new_button.master.winfo_children()
                         if w.winfo_class() == "TButton" and "最早" in w.cget("text")]
                for btn in (app._reminder_new_button, app._cancel_plan_button, app._recurring_button, jump):
                    self.assertTrue(btn.winfo_viewable())
                    self.assertGreaterEqual(btn.winfo_width(), btn.winfo_reqwidth())
                displayed = list(box._row_ids)
                self.assertNotIn(upcoming[0]["id"], [box._row_ids[i] for i in range(box.size()) if box.bbox(i)])
                prior = tuple(calls)
                jump.focus_force()
                app.root.update()
                jump.event_generate("<KeyPress-space>")
                jump.event_generate("<KeyRelease-space>")
                app.root.update()
                # First in the already drawn order, not title matching or a newly queried plan.
                chosen = displayed.index(upcoming[0]["id"])
                self.assertEqual(tuple(box.curselection()), (chosen,))
                self.assertIsNotNone(box.bbox(chosen))
                self.assertEqual(int(box.index("active")), chosen)
                self.assertIn(upcoming[0]["id"], detail.get("1.0", "end"))
                self.assertEqual(prior, tuple(calls))
                self.assertEqual(before, durable_next(db))
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                self.assertEqual(str(app.compose.tag_ranges("sel")[0]), "1.0")
                self.assertEqual(str(app.compose.tag_ranges("sel")[1]), "1.2")
                app.compose.delete("1.0", "end")
                return True

            with patch.object(AssistantAPI, "request", observed):
                native.OrdinaryMemoryNative().run_app(db, drive)
        finally:
            if seed is None:
                seed = tk.Tk()
                seed.withdraw()
            try:
                seed.tk.call("tk", "scaling", saved)
                self.assertEqual(seed.tk.call("tk", "scaling"), saved)
            finally:
                seed.destroy()
