"""Returning to already-open backup instructions must not edit a hidden chat draft."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.check_local_data_help_tk import descendants, TITLE


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated Linux Tk required")
class ReopenHelpFocus(unittest.TestCase):
    def test_return_to_open_help_reads_instead_of_typing_into_main_window(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "new.sqlite"

        def exercise(app):
            if not app.snapshot or app.active or not app.root.winfo_viewable():
                return False
            root = app.root
            root.focus_force()
            app.new_button.focus_set()
            root.update()
            draft = "回到说明前留下的草稿"
            with patch.object(app.api, "request", wraps=app.api.request) as calls:
                app.new_button.event_generate("<F1>")
                root.update()
                win, = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == TITLE]
                reader, = [w for w in descendants(win) if w.winfo_class() == "Text"]
                win.geometry("360x260")
                win.focus_force()
                reader.focus_set()
                root.update()
                reader.event_generate("<Next>")
                root.update()
                def reading_position():
                    # Tk lazily computes off-screen wrapped line heights. Finish
                    # that measurement before sampling the scrollbar denominator.
                    # Count does not move the view. Keep exact fractions *and*
                    # the character/pixel position of both visible boundaries.
                    reader.tk.call(reader, "count", "-update", "-ypixels", "1.0", "end")
                    top = reader.index("@0,0")
                    bottom = reader.index(f"@0,{reader.winfo_height()-1}")
                    return (reader.yview(), top, reader.dlineinfo(top),
                            bottom, reader.dlineinfo(bottom))

                position = reading_position()
                self.assertGreater(position[0][0], 0)

                # With the non-modal sheet left open, work in the main editor
                # then press F1 again to continue reading the same section.
                root.focus_force()
                app.compose.focus_set()
                app.compose.insert("1.0", draft)
                root.update()
                app.compose.event_generate("<F1>")
                root.update()
                sheets = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == TITLE]
                self.assertEqual(sheets, [win])
                root.focus_get().event_generate("<KeyPress-x>")
                root.update()
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                self.assertIs(root.focus_get(), reader)
                self.assertEqual(reading_position(), position)
                root.focus_get().event_generate("<Escape>")
                root.update()
                self.assertFalse(win.winfo_exists())
                self.assertIs(root.focus_lastfor(), app.compose)
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                self.assertEqual(calls.call_count, 0)
            return True

        native.OrdinaryMemoryNative().run_app(db, exercise, discard_verified_text=True)
