"""Ordinary Tk: identify a particular saved copy without entering an edit dialog."""
import os
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native X11 fixture")
class NativeDuplicateMemory(unittest.TestCase):
    run_app = native.OrdinaryMemoryNative.run_app
    open_panel = native.OrdinaryMemoryNative.open_panel
    click = native.OrdinaryMemoryNative.click

    def test_coincident_copies_keep_local_ordinal_and_selection(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        note, single = "合成周报：用表格排列。", "另一条合成记忆。"
        stamp = "2026-09-15T07:00:04.123456+00:00"
        local = datetime.fromisoformat(stamp).astimezone()
        ids = ["77aa3311" + "0" * 23 + n for n in "12"]
        expected = []
        stage = ["seed"]

        def drive(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            frame, box, detail = self.open_panel(app)
            api = native.AssistantAPI(app.api.port)
            if stage[0] == "seed":
                with patch("assistant_store.new_id", side_effect=ids), patch("assistant_store.utc", return_value=stamp):
                    expected.extend(api.request(native.NOTES, {"text": note}) for _ in ids)
                self.assertEqual([row["id"] for row in expected], ids)
                expected.append(api.request(native.NOTES, {"text": single}))
                stage[0] = "inspect"
                app.refresh()
                return False
            if stage[0] == "inspect":
                self.assertEqual(app.snapshot["memory"], expected[::-1])
                self.assertNotEqual(box.get(1), box.get(2), "two distinct memories have identical visible labels")
                with patch.object(app.api, "request", wraps=app.api.request) as traffic:
                    self.assertEqual(box.get(0), single)
                    box.selection_clear(0, "end")
                    box.selection_set(2)
                    box.activate(2)
                    box.event_generate("<<ListboxSelect>>")
                    box.focus_force()
                    app.root.update_idletasks()
                    self.assertEqual(app.selected_record("memory")["id"], ids[0])
                    self.assertIn("同文记忆 1 / 2", detail.get("1.0", "end-1c"))
                    self.assertIn(local.strftime("%Y-%m-%d %H:%M:%S"), detail.get("1.0", "end-1c"))
                    self.assertIn(local.isoformat()[-6:], detail.get("1.0", "end-1c"))
                    app._memory_search_entry.insert(0, "用表格")
                    self.assertEqual(box.size(), 2)
                    self.assertTrue(box.get(0).startswith("同文记忆 2 / 2"))
                    self.assertTrue(box.get(1).startswith("同文记忆 1 / 2"))
                    self.assertEqual(app.selected_record("memory")["id"], ids[0])
                    self.click(frame, "清除查找")
                    self.assertEqual(box.curselection(), (2,))
                    self.assertIs(app.root.focus_get(), box)
                    self.assertNotIn(ids[0][:8], str(box.get(0, "end")) + detail.get("1.0", "end-1c"))
                    traffic.assert_not_called()
                self.assertEqual(api.request(native.BASE)["memory"], expected[::-1])
                expected.append(api.request(native.NOTES, {"text": note}))
                stage[0] = "after"
                app.refresh()
                return False
            self.assertEqual(app.snapshot["memory"], expected[::-1])
            self.assertEqual(box.curselection(), (3,))
            self.assertEqual(app.selected_record("memory")["id"], ids[0])
            self.assertIs(app.root.focus_get(), box)
            self.assertTrue(box.get(3).startswith("同文记忆 1 / 3"))
            self.assertTrue(box.get(2).startswith("同文记忆 2 / 3"))
            self.assertEqual(box.get(1), single)
            self.assertTrue(box.get(0).startswith("同文记忆 3 / 3"))
            self.assertIn("同文记忆 1 / 3", detail.get("1.0", "end-1c"))
            self.assertEqual(api.request(native.BASE)["memory"], expected[::-1])
            return True

        self.run_app(db, drive)
