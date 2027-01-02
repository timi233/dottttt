"""Keyboard copying from an X11 draft preview must not decide or send the draft."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private X11 clipboard and loopback required")
class DraftDetailCopy(unittest.TestCase):
    def test_select_all_copies_current_preview_only_without_deciding(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        real = AssistantAPI.request
        path = BASE + "/drafts"
        rows = []
        bodies = ("交接\n东门  取件\n周五𠮷", "交接\n西门  取件\n周四")
        composer_draft = "尚未发送的独立消息"

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not rows:
                rows.extend(real(app.api, path, {"text": t}) for t in bodies)
                app.compose.insert("1.0", composer_draft)
                app.refresh()
                return False
            frame, _, box, reader = app.panels["drafts"]
            app.tabs.select(frame)
            app.root.update()
            app.root.clipboard_clear()
            app.root.clipboard_append("先前复制的无关文字")
            with patch.object(app.api, "request", side_effect=AssertionError("copy must be local")):
                for row in rows:
                    i = box._row_ids.index(row["id"])
                    box.selection_clear(0, "end")
                    box.selection_set(i)
                    box.event_generate("<<ListboxSelect>>")
                    app.root.update()
                    visible = reader.get("1.0", "end-1c")
                    self.assertTrue(visible.endswith(row["text"]))
                    reader.focus_force()
                    app.root.update()
                    reader.mark_set("insert", "3.1")
                    reader.event_generate("<Control-a>")
                    app.root.update()
                    reader.event_generate("<Control-c>")
                    app.root.update()
                    self.assertEqual(app.root.clipboard_get(), visible)
                    reader.event_generate("<KeyPress-x>")
                    app.root.update()
                    self.assertEqual(reader.get("1.0", "end-1c"), visible)
                    self.assertEqual(app.selected_record("drafts")["id"], row["id"])
                self.assertEqual(app.compose.get("1.0", "end-1c"), composer_draft)
            self.assertEqual([real(app.api, path + "/" + r["id"])["state"] for r in rows],
                             ["pending", "pending"])
            return True

        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError("no inference")):
            native.OrdinaryMemoryNative().run_app(Path(tmp) / "synthetic.sqlite", drive, discard_verified_text=True)
