"""A fresh notification must be keyboard-readable from its first character."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native X11 required")
class InboxSourceKeyboard(unittest.TestCase):
    def test_return_from_plan_then_read_sibling_from_beginning(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "notice.sqlite"
        due = "2020-02-02T10:00:00Z"
        long_body = "\n".join(f"第 {i:02d} 项：本周合成进度" for i in range(34))
        with closing(AssistantStore(db)) as store:
            a, b = [store.schedule(d + "的待办\n" + long_body, due) for d in ("西区", "东区")]
            self.assertEqual(len(store.tick("2020-02-02T10:01:00Z")), 2)
            original = store.alerts()
        fixture = native.OrdinaryMemoryNative()
        original_request, writes = AssistantAPI.request, []
        def wire(api, path, data=None, **kw):
            if data is not None:
                writes.append(path)
            return original_request(api, path, data, **kw)

        stage = 0
        def drive(app):
            nonlocal stage
            if not app.snapshot or app.active:
                return False
            root = app.root
            frame, _, box, detail = app.panels["alerts"]
            def pick(plan):
                idx, = [i for i, r in enumerate(app.snapshot["alerts"]) if r["reminder_id"] == plan["id"]]
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.activate(idx)
                box.event_generate("<<ListboxSelect>>")
                root.update_idletasks()
            if stage == 0:
                root.geometry("700x500")
                app.compose.insert("1.0", "保留草稿")
                app.tabs.select(frame)
                root.update_idletasks()
                pick(a)
                fixture.click(frame, "查看提醒计划")
                stage = 1
                return False
            self.assertEqual(app.tabs.select(), str(app.panels["reminders"][0]))
            self.assertEqual(app.selected_record("reminders")["id"], a["id"])
            app.tabs.select(frame)
            root.update_idletasks()
            pick(b)
            self.assertEqual(app.selected_record("alerts")["reminder_id"], b["id"])
            header = detail.get("1.0", "1.0 +2c")
            self.assertIn("东区", detail.get("1.0", "2.0"))
            box.focus_force()
            box.event_generate("<Tab>")
            root.update()
            self.assertIs(root.focus_get(), detail)
            detail.event_generate("<Shift-Right>")
            detail.event_generate("<Shift-Right>")
            root.update_idletasks()
            selection = tuple(map(str, detail.tag_ranges("sel")))
            self.assertEqual(selection, ("1.0", "1.2"),
                             "keyboard reader started at the end of a fresh long inbox notice")
            self.assertEqual(detail.get(*selection), header)
            self.assertIsNotNone(detail.dlineinfo("1.0"))
            self.assertEqual(app.compose.get("1.0", "end-1c"), "保留草稿")
            return True
        with patch.object(AssistantAPI, "request", wire):
            fixture.run_app(db, drive, discard_verified_text=True)
        self.assertEqual(writes, [])
        with closing(AssistantStore(db)) as store:
            self.assertEqual(store.alerts(), original)
