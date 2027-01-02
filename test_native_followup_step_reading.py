"""A chosen follow-up's long next step can be read without navigating by title."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class FollowupStepReading(unittest.TestCase):
    def test_open_selected_next_step_and_return_to_exact_list_row(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "steps.sqlite"
        # The title and body themselves can contain the UI label: do not search by caption.
        title = "相同标题\n\n下一步：不是步骤\n" + "逐条核对原计划\n" * 12
        with closing(AssistantStore(db)) as store:
            rows = [store.new_followup(title, prefix + "\n\n下一步：这是正文\n" +
                        ("逐条确认这一项的记录。\n" * 32)) for prefix in ("东区复核", "西区交接", "北区汇总")]
        real = AssistantAPI.request
        requests = []

        def record(api, path, data=None, **kwargs):
            requests.append((path, data is not None))
            return real(api, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            app.root.geometry("700x500")
            app.compose.insert("1.0", "暂不发送")
            frame, _, box, detail = app.panels["followups"]
            app.tabs.select(frame)
            app.root.update()
            baseline = list(requests)
            for n, row in enumerate(rows):
                i = box._row_ids.index(row["id"])
                box.selection_clear(0, "end")
                box.selection_set(i)
                box.activate(i)
                box.event_generate("<<ListboxSelect>>")
                box.focus_force()
                app.root.update()
                self.assertIs(app.root.focus_get(), box)
                detail.yview_moveto(0)
                app.root.update_idletasks()
                target = detail.search(row["next_step"][:4], "1.0", exact=True)
                self.assertTrue(target)
                self.assertIsNone(detail.bbox(target), "next step must start below the compact viewport")
                if n == 0:
                    box.event_generate("<KeyPress-Return>")
                elif n == 1:
                    box.event_generate("<KeyPress-KP_Enter>")
                else:
                    # Two real Tcl listbox button sequences dispatch the double-click binding.
                    x, y, w, h = box.bbox(i)
                    for t in (1000, 1080):
                        for seq in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                            box.event_generate(seq, x=x + 2, y=y + h // 2, time=t)
                            app.root.update()
                app.root.update()
                self.assertIs(app.root.focus_get(), detail, "open the chosen row at its next step")
                self.assertEqual(detail.index("insert"), target)
                self.assertIsNotNone(detail.bbox(target))
                detail.event_generate("<Shift-Right>")
                app.root.update()
                self.assertEqual(detail.get("sel.first", "sel.last"), row["next_step"][0])
                app.fill_panel("followups")
                app.root.update()
                self.assertEqual(detail.get("sel.first", "sel.last"), row["next_step"][0])
                self.assertIsNotNone(detail.bbox(target))
                detail.event_generate("<KeyPress-Escape>")
                app.root.update()
                self.assertIs(app.root.focus_get(), box)
                self.assertEqual(app.selected_record("followups")["id"], row["id"])
            self.assertEqual(requests, baseline)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "暂不发送")
            return True

        with patch.object(AssistantAPI, "request", record):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        self.assertFalse(any(write for _, write in requests))
