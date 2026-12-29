"""Large-font alert and follow-up details remain readable without activating an action."""
import os
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native
from test_native_late_notice_clock import seed


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual X11 required")
class CompactRecordReaders(unittest.TestCase):
    def test_high_dpi_readers_and_full_actions(self):
        import tkinter as tk
        display = tk.Tk()
        original = display.tk.call("tk", "scaling")
        try:
            display.withdraw()
            display.tk.call("tk", "scaling", 2.0)
            self.assertGreater(float(display.tk.call("tk", "scaling")), 1.9)
            self.exercise_readers()
        finally:
            try:
                display.tk.call("tk", "scaling", original)
                self.assertEqual(display.tk.call("tk", "scaling"), original)
            finally:
                display.destroy()

    def exercise_readers(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "readers.sqlite"
        _, late, _, _ = seed(db)
        with closing(AssistantStore(db)) as store:
            for n in range(10):
                item = store.new_followup("同名跟进", f"第 {n} 项\n" + "保持草稿、核对下一步。\n" * 32,
                                          "2097-04-20T08:30:00+00:00")
        req = []
        real = AssistantAPI.request

        def wire(api, path, data=None, **kw):
            req.append((path, data is not None))
            return real(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            self.assertGreater(float(app.root.tk.call("tk", "scaling")), 1.9)
            app.compose.insert("1.0", "留在这里，不发送。")
            before = list(req)
            notice, = [r for r in app.snapshot["alerts"] if r["reminder_id"] == late["id"]]
            for key, row in (("followups", item), ("alerts", notice)):
                frame, _, box, detail = app.panels[key]
                app.tabs.select(frame)
                # Resize in both directions: recover the normal list in a tall
                # window and preserve a useful detail view in a short one.
                for size in ("700x500", "1100x760", "700x500"):
                    app.root.geometry(size)
                    app.root.update()
                    index = box._row_ids.index(row["id"])
                    box.selection_clear(0, "end")
                    box.selection_set(index)
                    box.activate(index)
                    box.see(index)
                    box.event_generate("<<ListboxSelect>>")
                    app.root.update()
                    self.assertEqual(app.selected_record(key)["id"], row["id"])
                    self.assertIsNotNone(box.bbox(index))
                    if size == "1100x760":
                        self.assertEqual(int(box.cget("height")), 7)
                    # Verify both ends of all five lines, not just text content
                    # or a partly painted dlineinfo rectangle at the lower edge.
                    for i in (1, 3, 4, 5):
                        for position in (f"{i}.0", f"{i}.end -1c"):
                            bbox = detail.bbox(position)
                            self.assertIsNotNone(bbox, (key, size, position))
                            x, y, width, height = bbox
                            self.assertLessEqual(x + width, detail.winfo_width())
                            self.assertLessEqual(y + height, detail.winfo_height())
                    button = app._followup_plan_button if key == "followups" else app._open_alert_button
                    for control in button.master.winfo_children():
                        self.assertTrue(control.winfo_viewable())
                        self.assertEqual(control.winfo_width(), control.winfo_reqwidth(), control.cget("text"))
                # Tab goes to the existing read-only text, never an action.
                box.focus_force()
                box.event_generate("<Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), detail)
                detail.event_generate("<Control-End>")
                app.root.update()
                self.assertIsNotNone(detail.bbox("end-1c"))
                self.assertEqual(app.selected_record(key)["id"], row["id"])
            self.assertEqual(req, before)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "留在这里，不发送。")
            return True

        with patch.object(AssistantAPI, "request", wire):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
