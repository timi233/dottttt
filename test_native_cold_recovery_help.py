"""Ordinary offline source relaunch. Native Linux/X11, no installer or restore claim."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.check_local_data_help_tk import descendants, TITLE


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated Linux Tk required")
class ColdRecoveryHelp(unittest.TestCase):
    def test_keyboard_reader_uses_visible_recovery_instructions_after_relaunch(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "custom-name.sqlite"
        marker = "用于识别原工作区的合成偏好"
        first = native.OrdinaryMemoryNative()

        def establish(app):
            if not app.snapshot or app.active:
                return False
            self.assertEqual(app.snapshot["memory"], [])
            saved = app.api.request(BASE + "/memory", {"text": marker})
            self.assertEqual(saved["text"], marker)
            return True

        first.run_app(db, establish)

        def reopened(app):
            if not app.snapshot or app.active or not app.root.winfo_viewable():
                return False
            self.assertEqual([row["text"] for row in app.snapshot["memory"]], [marker])
            root = app.root
            root.focus_force()
            draft = "只读说明，不发送这条草稿"
            app.compose.insert("1.0", draft)
            app.compose.focus_set()
            root.update()
            with patch.object(app.api, "request", wraps=app.api.request) as seen:
                app.compose.event_generate("<F1>")
                root.update()
                win, = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == TITLE]
                reader, = [w for w in descendants(win) if w.winfo_class() == "Text"]
                win.geometry("360x260")
                win.focus_force()
                reader.focus_set()
                root.update()
                # Stock Shift+Arrow must select what is on screen, not jump to
                # the trailing newline and select nothing (or unrelated text).
                def select_first():
                    for _ in range(2):
                        reader.event_generate("<Shift-Right>")
                        root.update()
                    ranges = reader.tag_ranges("sel")
                    selected = reader.get(*ranges) if ranges else ""
                    self.assertEqual(selected, "这里", (selected, reader.index("insert"), reader.yview()))
                    self.assertEqual(reader.yview()[0], 0)
                    reader.tag_remove("sel", "1.0", "end")

                self.assertEqual(reader.yview()[0], 0)
                select_first()
                reader.event_generate("<End>")
                root.update()
                reader.event_generate("<Shift-Left>")
                root.update()
                self.assertEqual(reader.get(*reader.tag_ranges("sel")), "。")
                reader.tag_remove("sel", "1.0", "end")
                reader.event_generate("<Home>")
                root.update()
                select_first()
                reader.event_generate("<Next>")
                root.update()
                self.assertGreater(reader.yview()[0], 0)
                self.assertIsNotNone(reader.bbox("insert"))
                reader.event_generate("<Escape>")
                root.update()
                self.assertFalse(win.winfo_exists())
                self.assertEqual(app.compose.get("1.0","end-1c"), draft)
                self.assertIs(root.focus_lastfor(), app.compose)
                self.assertEqual(seen.call_count, 0)
            return True

        first.run_app(db, reopened, discard_verified_text=True)
