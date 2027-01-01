"""Copy an entire saved multiline memory from its read-only X11 detail."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private X11 display, clipboard and loopback required")
class MemoryDetailCopy(unittest.TestCase):
    def test_select_all_and_copy_only_the_reviewed_multiline_memory(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        fixture = native.OrdinaryMemoryNative()
        body = "行程甲\n上午  看展\n午後𠮷　留白"
        real, rows, calls = AssistantAPI.request, [], []

        def observe(api, path, data=None, **kw):
            calls.append((path, data is not None))
            return real(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not rows:
                for value in (body, "行程乙  不应复制"):
                    rows.append(real(app.api, BASE + "/memory", {"text": value}))
                app.refresh()
                return False
            _, box, detail = fixture.open_panel(app)
            app.root.update()
            q = app._memory_search_entry
            q.focus_force()
            app.root.update()
            before = list(calls)

            def press(widget, event):
                widget.event_generate(event)
                app.root.update()

            q.insert(0, "甲")
            press(q, "<Down>")
            self.assertIs(app.root.focus_get(), box)
            press(box, "<Tab>")
            self.assertIs(app.root.focus_get(), detail)
            self.assertEqual(detail.get("1.0", "end-1c"), body)
            detail.mark_set("insert", "2.2")
            app.root.clipboard_clear()
            app.root.clipboard_append("旧剪贴板")
            press(detail, "<Control-a>")
            press(detail, "<Control-c>")
            self.assertEqual(app.root.clipboard_get(), body,
                             "Ctrl+A then Ctrl+C must capture the visible saved note, not the old clipboard")
            press(detail, "<KeyPress-x>")
            self.assertEqual(detail.get("1.0", "end-1c"), body)
            self.assertEqual(app.selected_record("memory"), rows[0])
            self.assertEqual(calls, before)
            return True

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            fixture.run_app(Path(tmp) / "memory.sqlite", drive)
