"""Keyboard readers can enter, copy from, and leave the selected long note."""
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
class NativeMemoryKeyboardRead(unittest.TestCase):
    def test_tab_to_selected_body_copy_and_leave_without_editing(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        texts = ["东库交接\n" + "仅读东区清单。\n" * 74 + "东区结尾",
                 "西库交接\n" + "仅读西区清单。\n" * 74 + "西区结尾"]
        real = AssistantAPI.request
        rows, requests = [], []

        def observe(api, path, data=None, **kwargs):
            requests.append((path, data is not None))
            return real(api, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not rows:
                rows.extend(real(app.api, BASE + "/memory", {"text": t}) for t in texts)
                app.refresh()
                return False
            frame, box, detail = ui.open_panel(app)
            app.root.geometry("700x500")
            app.root.update()
            baseline = list(requests)
            app.compose.insert("1.0", "还没发送")
            box.focus_force()
            app.root.update()
            self.assertEqual(app.selected_record("memory"), rows[1])
            for i in (1, 0):
                if i == 0:
                    box.event_generate("<Down>")
                    app.root.update()
                    self.assertEqual(app.selected_record("memory"), rows[0])
                box.event_generate("<KeyPress-Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), detail, "Tab from the memory list must reach its readable body")
                self.assertEqual(detail.index("insert"), "1.0")
                self.assertIsNotNone(detail.bbox("1.0"))
                detail.event_generate("<Shift-End>")
                detail.event_generate("<<Copy>>")
                app.root.update()
                self.assertEqual(detail.clipboard_get(), texts[i].splitlines()[0])
                self.assertEqual(detail.get("sel.first", "sel.last"), texts[i].splitlines()[0])
                detail.yview_moveto(1)
                app.fill_panel("memory")
                app.root.update()
                self.assertIsNone(detail.bbox("1.0"), "unchanged overview must not reset the reading position")
                self.assertEqual(detail.get("sel.first", "sel.last"), texts[i].splitlines()[0])
                detail.event_generate("<KeyPress-ISO_Left_Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), box, "Shift+Tab must return to the chosen note")
            box.event_generate("<KeyPress-Tab>")
            app.root.update()
            detail.event_generate("<KeyPress-Tab>")
            app.root.update()
            self.assertIsNot(app.root.focus_get(), detail, "Tab must leave the read-only note")
            self.assertEqual(app.compose.get("1.0", "end-1c"), "还没发送")
            self.assertEqual(requests, baseline, "reading and copying should make no request")
            self.assertEqual(real(app.api, BASE)["memory"], list(reversed(rows)))
            return True

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", drive, discard_verified_text=True)
