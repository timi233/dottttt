"""Keep a reader's selected text and independent browsing position during read-only polls."""
from contextlib import closing
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual X11/Tk required")
class PlanBrowsingPosition(unittest.TestCase):
    def check_poll(self, key, browse_list=False):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "ordinary.sqlite"
        steps = "\n".join(f"合成说明第 {n:02d} 行：等待读取。" for n in range(40))
        with closing(AssistantStore(db)) as store:
            for n in range(24):
                store.new_followup(f"安排 {n:02d}", steps, "2097-08-11T09:00:00Z")
        posts, state = [], {}
        request = AssistantAPI.request

        def wire(api, path, data=None, **kw):
            if data is not None:
                posts.append(path)
            return request(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels[key]
            if not state:
                app.root.geometry("700x500")
                app.compose.insert("1.0", "留在对话里的未发草稿")
                app.tabs.select(frame)
                detail.configure(font=("Noto Sans CJK SC", 16))
                app.root.update_idletasks()
                self.assertEqual(len(app.snapshot[key]), 24)
                self.assertEqual(box.curselection(), (0,))
                state["row"] = app.selected_record(key)
                if browse_list:
                    # Scroll through later rows without selecting them.
                    box.yview_scroll(2, "pages")
                    app.root.update_idletasks()
                    state["top"] = box.get(box.nearest(0))
                    self.assertIsNone(box.bbox(0))
                else:
                    self.assertIn("合成说明第 25 行", detail.get("1.0", "end-1c"))
                    at = str(detail.search("合成说明第 25 行", "1.0", exact=True))
                    detail.see(at)
                    detail.mark_set("insert", at)
                    detail.tag_add("sel", at, at + " +10c")
                    app.root.update_idletasks()
                    state["top"] = detail.index("@0,0")
                    state["selection"] = tuple(map(str, detail.tag_ranges("sel")))
                    self.assertTrue(state["selection"])
                    self.assertNotEqual(state["top"], "1.0")
                app.refresh(False)
                return False
            self.assertEqual(app.selected_record(key), state["row"])
            if browse_list:
                self.assertEqual(box.get(box.nearest(0)), state["top"],
                                 "a refresh moved a list being browsed back to its offscreen selection")
                self.assertIsNone(box.bbox(0))
            else:
                self.assertEqual(tuple(map(str, detail.tag_ranges("sel"))), state["selection"],
                                 "refresh discarded the owner's selected passage")
                self.assertEqual(detail.index("@0,0"), state["top"])
                self.assertEqual(detail.index("insert"), state["selection"][0])
            # An explicit change of target still renders the new record and
            # cannot transfer a selection from the previous detail.
            box.selection_clear(0, "end")
            box.selection_set(1)
            box.event_generate("<<ListboxSelect>>")
            app.root.update_idletasks()
            other = app.selected_record(key)
            self.assertNotEqual(other["id"], state["row"]["id"])
            self.assertIn(other["text"], detail.get("1.0", "end-1c"))
            self.assertFalse(detail.tag_ranges("sel"))
            self.assertEqual(posts, [])
            self.assertEqual(app.compose.get("1.0", "end-1c"), "留在对话里的未发草稿")
            return True

        with patch.object(AssistantAPI, "request", wire):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)

    def test_followup_list_does_not_scroll_back_to_offscreen_selection(self):
        self.check_poll("followups", browse_list=True)

    def test_followup_detail_keeps_selected_passage(self):
        self.check_poll("followups")

    def test_oneoff_reminder_detail_keeps_selected_passage(self):
        self.check_poll("reminders")
