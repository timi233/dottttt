"""A small high-DPI window should show the draft's status AND its visible body."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private X11 and loopback required")
class CompactDraftReader(unittest.TestCase):
    def test_resize_keeps_reviewed_row_and_multiline_draft_visible(self):
        import tkinter as tk
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        screen = tk.Tk()
        screen.withdraw()
        scale = screen.tk.call("tk", "scaling")
        try:
            screen.tk.call("tk", "scaling", 2.0)
            self.review()
        finally:
            screen.tk.call("tk", "scaling", scale)
            screen.destroy()

    def review(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "drafts.sqlite"
        body = "周末出行\n东门取票\n西门集合\n自带雨伞"
        with closing(AssistantStore(db)) as store:
            chosen = store.draft(body)
            for i in range(12):
                store.draft(f"合成待确认草稿 {i}")

        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, reader = app.panels["drafts"]
            app.tabs.select(frame)
            app.root.geometry("1100x760")
            app.root.update()
            at = box._row_ids.index(chosen["id"])
            box.selection_clear(0, "end")
            box.selection_set(at)
            box.activate(at)
            box.see(at)
            box.event_generate("<<ListboxSelect>>")
            app.compose.insert("1.0", "独立未发送的文字")
            app.root.update()
            with patch.object(app.api, "request", side_effect=AssertionError("layout must not issue any request")):
                for size in ("700x500", "1100x760", "700x500"):
                    app.root.geometry(size)
                    app.root.update()
                    self.assertEqual(reader.get("1.0", "end-1c"), "状态：待确认\n\n" + body)
                    self.assertEqual(app.selected_record("drafts"), chosen)
                    self.assertIsNotNone(box.bbox(at), "the selected draft must remain visible")
                    for line in (1, 3, 4, 5):
                        rect = reader.bbox(f"{line}.end - 1c")
                        self.assertIsNotNone(rect, (size, line, reader.winfo_height()))
                        self.assertLessEqual(rect[1] + rect[3], reader.winfo_height())
                    if size == "1100x760":
                        self.assertEqual(int(box.cget("height")), 7)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "独立未发送的文字")
            return True

        with patch("server.ask_model", side_effect=AssertionError("no inference")):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        with closing(AssistantStore(db)) as store:
            self.assertEqual(store.draft_receipt(chosen["id"])["state"], "pending")
