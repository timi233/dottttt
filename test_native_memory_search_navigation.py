"""Keyboard path from local memory filtering to the reviewed saved note and back."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native X11 and loopback required")
class MemorySearchNavigation(unittest.TestCase):
    def test_down_enters_filtered_rows_escape_preserves_review_and_miss_stays_put(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        texts = ["接站 带水", "接站 带伞", "次日午餐"]
        real, records, requests = AssistantAPI.request, [], []

        def observe(api, path, data=None, **kw):
            requests.append((path, data is not None))
            return real(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not records:
                records.extend(real(app.api, BASE + "/memory", {"text": t}) for t in texts)
                app.refresh()
                return False
            _, box, detail = ui.open_panel(app)
            query = app._memory_search_entry
            app.root.update()
            query.focus_force()
            app.root.update()
            before = list(requests)

            def press(widget, event):
                widget.event_generate(event)
                app.root.update()

            query.insert(0, "接站")
            self.assertFalse(box.curselection())  # Filtered-out identity isn't a choice.
            press(query, "<Down>")
            self.assertIs(app.root.focus_get(), box, "Down must enter the matching saved notes")
            self.assertEqual(app.selected_record("memory"), records[1])
            self.assertEqual(box.index("active"), 0)
            press(box, "<Down>")
            self.assertEqual(app.selected_record("memory"), records[0])
            self.assertEqual(detail.get("1.0", "end-1c"), texts[0])
            press(box, "<Escape>")
            self.assertIs(app.root.focus_get(), query)
            self.assertEqual(query.get(), "接站")
            press(query, "<Down>")
            self.assertIs(app.root.focus_get(), box)
            self.assertEqual(box.index("active"), 1)
            self.assertEqual(app.selected_record("memory"), records[0])
            press(box, "<Escape>")
            query.insert("end", "不存在")
            self.assertEqual(box.size(), 0)
            press(query, "<Down>")
            self.assertIs(app.root.focus_get(), query)
            self.assertIsNone(app.selected_record("memory"))
            self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
            self.assertEqual(requests, before, "filter navigation must be read-only and local")
            self.assertEqual(real(app.api, BASE)["memory"], list(reversed(records)))
            return True

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", drive)
