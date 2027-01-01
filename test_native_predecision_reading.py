"""Reading a draft or a file preview with keys does not approve anything."""
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated real Tk/HTTP required")
class NativePredecisionReading(unittest.TestCase):
    def test_draft_and_file_preview_can_be_read_before_decision(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        real = AssistantAPI.request
        calls, rows = [], {}
        body = "仓库交接\n" + "纸面复核，不批准写入。\n" * 55 + "最终校对行"

        def observe(api, path, data=None, **kwargs):
            calls.append((path, data is not None))
            return real(api, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not rows:
                for key in ("drafts", "actions"):
                    payload = {"text": body}
                    if key == "actions":
                        payload["title"] = "只读文件预览"
                    rows[key] = real(app.api, BASE + "/" + key, payload)
                app.refresh()
                return False
            app.root.geometry("700x500")
            app.compose.insert("1.0", "留在会话的草稿")
            before = list(calls)
            for key in ("drafts", "actions"):
                frame, _, box, detail = app.panels[key]
                app.tabs.select(frame)
                app.root.update()
                self.assertEqual(app.selected_record(key)["id"], rows[key]["id"])
                box.focus_force()
                app.root.update()
                box.event_generate("<Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), detail, key + " list must lead to text, not to an action or scrollbar")
                self.assertEqual(detail.index("insert"), "1.0")
                detail.event_generate("<Control-End>")
                detail.event_generate("<Shift-Home>")
                detail.event_generate("<<Copy>>")
                app.root.update()
                self.assertEqual(detail.clipboard_get(), "最终校对行")
                app.fill_panel(key)
                app.root.update()
                self.assertEqual(detail.get("sel.first", "sel.last"), "最终校对行")
                self.assertIsNotNone(detail.bbox("end-1c"))
                detail.event_generate("<ISO_Left_Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), box)
                box.event_generate("<Tab>")
                app.root.update()
                detail.event_generate("<Tab>")
                app.root.update()
                self.assertIsNot(app.root.focus_get(), detail)
                self.assertEqual(real(app.api, BASE + "/" + key + "/" + rows[key]["id"])["state"], "pending")
            self.assertEqual(before, calls, "reading should not call the service")
            self.assertEqual(app.compose.get("1.0", "end-1c"), "留在会话的草稿")
            return True

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            native.OrdinaryMemoryNative().run_app(Path(tmp) / "synthetic.sqlite", drive, discard_verified_text=True)
