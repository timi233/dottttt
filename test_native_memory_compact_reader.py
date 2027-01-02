"""A saved note and its search matches share the compact large-type screen."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY")
                     and os.getenv("DOT_TEST_PARENT_NETNS"), "isolated native X11 required")
class CompactMemoryReader(unittest.TestCase):
    def test_filtered_note_is_readable_at_144_dpi_with_list_identity_intact(self):
        import tkinter as tk
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        screen = tk.Tk()
        screen.withdraw()
        scale = screen.tk.call("tk", "scaling")
        try:
            screen.tk.call("tk", "scaling", 2.0)
            self.read_note()
        finally:
            try:
                screen.tk.call("tk", "scaling", scale)
            finally:
                screen.destroy()

    def read_note(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "notes.sqlite"
        body = "交接 清单\n北门领票\n西门集合\n带上雨伞\n周五归还"
        with closing(AssistantStore(db)) as store:
            chosen = store.save_memory(body)
            for n in range(10):
                store.save_memory(f"交接 备忘 {n}")
        requests = []
        real = AssistantAPI.request

        def traced(api, path, data=None, **kw):
            requests.append((path, data is not None))
            return real(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            self.assertGreater(float(app.root.tk.call("tk", "scaling")), 1.9)
            ui = native.OrdinaryMemoryNative()
            _, box, detail = ui.open_panel(app)
            app.root.update()
            draft = "保留未发送草稿"
            app.compose.insert("1.0", draft)
            before = requests.copy()
            query = app._memory_search_entry
            query.insert(0, "交接")
            i = box._row_ids.index(chosen["id"])
            box.selection_clear(0, "end")
            box.selection_set(i)
            box.activate(i)
            box.see(i)
            box.event_generate("<<ListboxSelect>>")
            for size in ("700x500", "1100x760", "700x500"):
                app.root.geometry(size)
                app.root.update()
                self.assertEqual(query.get(), "交接")
                self.assertEqual(detail.get("1.0", "end-1c"), body)
                self.assertEqual(app.selected_record("memory"), chosen)
                self.assertIsNotNone(box.bbox(i), "the reviewed match should stay visible")
                if size == "1100x760":
                    self.assertEqual(int(box.cget("height")), 7)
                for line in range(1, 6):
                    loc = detail.bbox(f"{line}.end - 1c")
                    self.assertIsNotNone(loc, (size, line, detail.winfo_height()))
                    _, y, _, glyph_height = loc
                    self.assertLessEqual(y + glyph_height, detail.winfo_height())
            self.assertEqual(requests, before)
            self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
            return True

        with patch.object(AssistantAPI, "request", traced), patch("server.ask_model", side_effect=AssertionError):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
