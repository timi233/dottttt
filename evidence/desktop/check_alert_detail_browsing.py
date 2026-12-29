"""A read-only overview must not interrupt reading a long exact notification."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real X11/Tk required")
class AlertReaderPosition(unittest.TestCase):
    def test_poll_preserves_passage_and_focus_only_for_same_exact_notice(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "notices.sqlite"
        body = "\n".join(f"第 {n:02d} 条合成说明：准备会议资料。" for n in range(42))
        # Both target rows have byte-identical details, distinct notice IDs and
        # the exact same scheduler receipt time. Never carry a passage to a twin.
        with closing(AssistantStore(db)) as store:
            for _ in range(2):
                store.schedule(body, "2001-01-01T00:00:00Z")
            self.assertEqual(len(store.tick("2002-01-01T00:00:00Z")), 2)
        request, posts, reads, saved = AssistantAPI.request, [], [], {}
        draft = "仍未发送的讨论草稿"
        def wire(api, path, data=None, **kw):
            if data is not None:
                posts.append(path)
            elif path == BASE:
                reads.append(path)
            return request(api, path, data, **kw)
        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels["alerts"]
            if not saved:
                app.root.geometry("700x500")
                app.compose.insert("1.0", draft)
                app.tabs.select(frame)
                app.root.update_idletasks()
                self.assertEqual(box.size(), 2)
                self.assertTrue(detail.winfo_viewable())
                self.assertIn(body, detail.get("1.0", "end-1c"))
                at = detail.search("第 28 条合成说明", "1.0", exact=True)
                self.assertTrue(at)
                detail.focus_force()
                detail.see(at)
                detail.mark_set("insert", at)
                detail.tag_add("sel", at, at + " +7c")
                app.root.update_idletasks()
                saved.update(row=app.selected_record("alerts")["id"], at=str(at),
                             selection=tuple(map(str, detail.tag_ranges("sel"))),
                             top=detail.index("@0,0"), body=detail.get("1.0", "end-1c"),
                             reads=len(reads))
                self.assertTrue(saved["selection"])
                self.assertNotEqual(saved["top"], "1.0")
                app.refresh(False)
                return False
            self.assertGreater(len(reads), saved["reads"])
            self.assertIs(app.root.focus_get(), detail)
            self.assertEqual(app.selected_record("alerts")["id"], saved["row"])
            self.assertEqual(detail.get("1.0", "end-1c"), saved["body"])
            self.assertEqual(tuple(map(str, detail.tag_ranges("sel"))), saved["selection"],
                             "unchanged notification poll erased the passage being read")
            self.assertEqual(detail.index("insert"), saved["at"])
            self.assertEqual(detail.index("@0,0"), saved["top"])
            box.selection_clear(0, "end"); box.selection_set(1)
            box.event_generate("<<ListboxSelect>>")
            app.root.update_idletasks()
            self.assertNotEqual(app.selected_record("alerts")["id"], saved["row"])
            self.assertEqual(detail.get("1.0", "end-1c"), saved["body"])
            self.assertEqual(detail.tag_ranges("sel"), ())
            self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
            self.assertEqual(posts, [])
            return True
        with patch.object(AssistantAPI, "request", wire):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT state FROM assistant_alerts").fetchall(),
                             [("unread",), ("unread",)])
        self.assertEqual(posts, [])
