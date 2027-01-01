"""Copy only the read-only reminder or follow-up detail actually under review."""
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
                     "private X11 display, clipboard and loopback required")
class ReviewDetailCopy(unittest.TestCase):
    def test_select_whole_reviewed_record_after_switch_without_copying_neighbor(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        db = Path(self.enterContext(TemporaryDirectory())) / "review.sqlite"
        with closing(AssistantStore(db)) as store:
            rows = {
                "reminders": [store.schedule("行前清单\n" + text, due) for text, due in
                              (("东区会场", "2099-12-01T10:00:00+08:00"),
                               ("西区会场", "2099-12-02T10:00:00+08:00"))],
                "followups": [store.new_followup("行前清单", "核对资料\n" + text)
                              for text in ("东区会场", "西区会场")],
            }
        request, calls = AssistantAPI.request, []

        def observe(api, path, data=None, **kw):
            calls.append((path, data is not None))
            return request(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            before = list(calls)
            for key, records in rows.items():
                with self.subTest(key=key):
                    frame, _, box, reader = app.panels[key]
                    app.tabs.select(frame)
                    app.root.update()
                    app.root.clipboard_clear()
                    app.root.clipboard_append("旧剪贴板")
                    for idx, row in enumerate(records):
                        i = box._row_ids.index(row["id"])
                        box.selection_clear(0, "end")
                        box.selection_set(i)
                        box.activate(i)
                        box.event_generate("<<ListboxSelect>>")
                        box.focus_force()
                        app.root.update()
                        box.event_generate("<Tab>")
                        app.root.update()
                        self.assertIs(app.root.focus_get(), reader)
                        body = reader.get("1.0", "end-1c")
                        place, other = ("西区会场", "东区会场") if idx else ("东区会场", "西区会场")
                        self.assertIn(place, body)
                        self.assertNotIn(other, body)
                        reader.mark_set("insert", "2.1")
                        for event in ("<Control-a>", "<Control-c>"):
                            reader.event_generate(event)
                            app.root.update()
                        self.assertEqual(app.root.clipboard_get(), body)
                        reader.event_generate("<KeyPress-x>")
                        app.root.update()
                        self.assertEqual(reader.get("1.0", "end-1c"), body)
                        self.assertEqual(app.selected_record(key)["id"], row["id"])
            self.assertEqual(calls, before)
            return True

        with patch.object(AssistantAPI, "request", observe):
            native.OrdinaryMemoryNative().run_app(db, drive)
        self.assertFalse(any(write for _, write in calls))
