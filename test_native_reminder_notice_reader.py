"""Reading a fired plan must not require guessing among same-title notices."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, reminder_plan_clock
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native
from test_native_late_notice_clock import seed, durable


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class NativeReminderNoticeReader(unittest.TestCase):
    def test_plan_uses_only_its_own_visible_notification_record(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "reader.sqlite"
        a, b, cancelled, ontime = seed(db)
        with closing(AssistantStore(db)) as store:
            late, = store.tick("2002-04-25T09:10:12Z")
        original = durable(db)
        requests = []
        modes = ["valid", "duplicate", "missing", "valid-again", "offline", "restored"]
        real = AssistantAPI.request
        clock = lambda notice: reminder_plan_clock(notice["created_at"])[0]
        prefix = "通知记录时间（本机）："

        def wire(api, path, data=None, **kwargs):
            requests.append((path, data is not None))
            result = real(api, path, data, **kwargs)
            if path == BASE and data is None and modes:
                if modes[0] == "offline":
                    raise ClientError("synthetic overview unavailable")
                if modes[0] == "duplicate":
                    result = {**result, "alerts": [*result["alerts"], dict(late)]}
                if modes[0] == "missing":
                    result = {**result, "alerts": [r for r in result["alerts"] if r["id"] != late["id"]]}
            return result

        def drive(app):
            if not app.snapshot or app.active:
                return False
            first = modes[0] == "valid"
            if first:
                app.root.geometry("700x500")
                app.compose.insert("1.0", "我的未发草稿")
            frame, _, box, detail = app.panels["reminders"]
            app.tabs.select(frame)
            app.root.update_idletasks()
            baseline = list(requests)
            if modes[0] == "offline":
                self.assertNotIn(prefix, detail.get("1.0", "end-1c"),
                                 "failed refresh must retire the previously verified time")
            for row in (b, a, cancelled, b):
                i = box._row_ids.index(row["id"])
                box.selection_clear(0, "end")
                box.selection_set(i)
                box.activate(i)
                box.see(i)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertEqual(app.selected_record("reminders")["id"], row["id"])
                body = detail.get("1.0", "end-1c")
                if (row == a and modes[0] != "offline") or (
                        row == b and modes[0] in ("valid", "valid-again", "restored")):
                    own, other = (ontime, late) if row == a else (late, ontime)
                    self.assertIn(prefix + clock(own), body)
                    self.assertNotIn(prefix + clock(other), body)
                    self.assertIn("不代表送达、已读或事项完成", body)
                    self.assertIn("与原计划同一时刻" if row == a else "晚于原计划", body)
                else:
                    self.assertNotIn(prefix, body)
                    if row == b:
                        self.assertIn("通知记录时间待核对", body)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "我的未发草稿")
            self.assertEqual(requests, baseline)
            self.assertEqual(durable(db), original)
            modes.pop(0)
            if modes:
                app.refresh(True)
                return False
            return True

        with patch.object(AssistantAPI, "request", wire):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        self.assertFalse(any(wrote for _, wrote in requests))
        self.assertEqual(durable(db), original)
