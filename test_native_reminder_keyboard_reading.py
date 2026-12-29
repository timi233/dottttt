"""Follow the keyboard from a same-title plan to its read-only native detail."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native Linux Tk required")
class ReminderKeyboardReading(unittest.TestCase):
    def test_tab_reads_selected_plan_from_top_then_keeps_position_on_refresh(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite"
            body = "行前清单\n" + "\n".join(f"清单第 {i} 项：核对下一站所需资料" for i in range(60))
            due = ("2099-11-03T09:45:00+08:00", "2099-11-04T08:45:00+08:00")
            with closing(AssistantStore(db)) as store:
                rows = [store.schedule(body, when) for when in due]
            state, calls = {}, []
            request = AssistantAPI.request

            def observe(client, path, data=None, **kwargs):
                calls.append((path, data is not None))
                return request(client, path, data, **kwargs)

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                frame, _, box, reader = app.panels["reminders"]
                def position():
                    return (reader.index("insert"), tuple(map(str, reader.tag_ranges("sel"))),
                            reader.index("@0,0"))

                if state:
                    self.assertIs(app.root.focus_get(), reader)
                    self.assertEqual(app.selected_record("reminders")["id"], rows[1]["id"])
                    self.assertEqual(position(), state["position"])
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的合成草稿")
                    self.assertEqual(reader.cget("state"), "disabled")
                    reader.event_generate("<ISO_Left_Tab>")
                    app.root.update()
                    self.assertIs(app.root.focus_get(), box)
                    box.event_generate("<Tab>")
                    app.root.update()
                    self.assertIs(app.root.focus_get(), reader)
                    reader.event_generate("<Tab>")
                    app.root.update()
                    self.assertIsNot(app.root.focus_get(), reader, "Tab trapped the keyboard in a read-only field")
                    self.assertIsNotNone(app.root.focus_get())
                    return True
                app.root.geometry("700x500")
                app.tabs.select(frame)
                app.root.update_idletasks()
                app.compose.insert("1.0", "尚未发送的合成草稿")
                before = list(calls)
                self.assertEqual(app.selected_record("reminders")["id"], rows[0]["id"])
                box.focus_force()
                box.event_generate("<Down>")
                app.root.update()
                self.assertEqual(app.selected_record("reminders")["id"], rows[1]["id"])
                self.assertIn("2099-11-04 00:45:00+00:00", reader.get("1.0", "end-1c"))
                box.event_generate("<Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), reader, "Tab skipped the selected plan's full details")
                self.assertLess(reader.yview()[0], .01)
                reader.event_generate("<Shift-Right>")
                app.root.update_idletasks()
                self.assertEqual(tuple(map(str, reader.tag_ranges("sel"))), ("1.0", "1.1"),
                                 "selection must start at the first visible character")
                reader.event_generate("<Next>")
                reader.event_generate("<Shift-Right>")
                app.root.update_idletasks()
                self.assertGreater(reader.yview()[0], .01)
                self.assertEqual(calls, before, "keyboard reading must not access the service")
                state["position"] = position()
                app.refresh(False)
                return False

            with patch.object(AssistantAPI, "request", observe):
                native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
            self.assertFalse(any(write for _, write in calls))
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(con.execute("SELECT id,state FROM assistant_reminders ORDER BY due_at").fetchall(),
                                 [(row["id"], "scheduled") for row in rows])
                self.assertEqual(con.execute("SELECT count(*) FROM assistant_reminder_cancellations").fetchone()[0], 0)
                self.assertEqual(con.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0], 0)
