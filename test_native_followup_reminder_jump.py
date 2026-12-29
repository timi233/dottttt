"""Navigate to an already displayed reminder without completing/cancelling it."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class FollowupReminderJump(unittest.TestCase):
    def test_exact_visible_row_only_and_draft_unchanged(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        with closing(AssistantStore(path)) as store:
            twins = [store.new_followup("同一件事", "问一下进展", "2099-05-20T03:00:00+00:00") for _ in range(2)]
            untimed = store.new_followup("同一件事", "问一下进展", None)
        requests = []
        real = AssistantAPI.request

        def record(client, route, data=None, **kwargs):
            requests.append((route, data is not None))
            return real(client, route, data, **kwargs)

        def select(app, key, ident):
            pane, _, box, _ = app.panels[key]
            app.tabs.select(pane)
            app.root.update_idletasks()
            i = box._row_ids.index(ident)
            box.selection_clear(0, "end")
            box.selection_set(i)
            box.event_generate("<<ListboxSelect>>")
            return pane, box

        def children(widget):
            for child in widget.winfo_children():
                yield child
                yield from children(child)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            app.compose.insert("1.0", "桌面未发送的草稿")
            dest, _, rbox, detail = app.panels["reminders"]
            target = next(item for item in twins if item["reminder_id"] != rbox._row_ids[0])
            rid = target["reminder_id"]
            pane, fbox = select(app, "followups", target["id"])
            app.root.geometry("700x500")
            app.root.update_idletasks()
            buttons = [w for w in children(pane) if w.winfo_class() == "TButton"
                       and w.cget("text") == "查看关联提醒"]
            self.assertEqual(len(buttons), 1, "No native follow-up → linked reminder navigation")
            jump, = buttons
            self.assertTrue(jump.winfo_viewable())
            self.assertTrue(jump.instate(["!disabled"]))
            jump.focus_force()  # The isolated display has no window manager.
            app.root.update()
            self.assertIs(app.root.focus_get(), jump)
            baseline = list(requests)
            jump.invoke()
            app.root.update()
            self.assertEqual(app.tabs.select(), str(dest))
            self.assertEqual(app.selected_record("reminders")["id"], rid)
            self.assertEqual(rbox.index("active"), rbox._row_ids.index(rid))
            self.assertIs(app.root.focus_get(), rbox)
            self.assertIn("问一下进展", detail.get("1.0", "end-1c"))
            # If the list projection is stale, never land on an identical twin.
            select(app, "followups", target["id"])
            saved_ids = rbox._row_ids
            rbox._row_ids = saved_ids[::-1]
            jump.invoke()
            self.assertEqual(app.tabs.select(), str(pane))
            rbox._row_ids = saved_ids
            select(app, "followups", untimed["id"])
            self.assertTrue(jump.instate(["disabled"]))
            jump.invoke()
            self.assertEqual(app.tabs.select(), str(pane))
            select(app, "followups", target["id"])
            plans = app.snapshot["reminders"]
            for invalid in ([p for p in plans if p["id"] != rid],
                            [*plans, next(p for p in plans if p["id"] == rid)]):
                app.snapshot["reminders"] = invalid
                jump.invoke()
                app.panel_detail("followups")
                self.assertTrue(jump.instate(["disabled"]))
                self.assertEqual(app.tabs.select(), str(pane))
                app.snapshot["reminders"] = plans
                app.panel_detail("followups")
            self.assertEqual(app.compose.get("1.0", "end-1c"), "桌面未发送的草稿")
            self.assertEqual(requests, baseline)
            return True

        with patch.object(AssistantAPI, "request", record):
            native.OrdinaryMemoryNative().run_app(path, drive, discard_verified_text=True)
        self.assertFalse(any(write for _, write in requests))
        with closing(sqlite3.connect(path)) as sql:
            self.assertEqual([r[0] for r in sql.execute("SELECT DISTINCT state FROM assistant_followups")], ["open"])
            self.assertEqual(sql.execute("SELECT count(*) FROM assistant_reminder_cancellations").fetchone()[0], 0)
