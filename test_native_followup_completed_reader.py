"""The daily reader distinguishes terminal history from active same-title items."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, reminder_plan_clock
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class FollowupCompletedReader(unittest.TestCase):
    def test_completed_twin_discloses_its_time_without_offering_a_noop(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "history.sqlite"
        title, step = "周五回访", "到店核对约定的时间。\n" * 30
        with closing(AssistantStore(db)) as store:
            done = store.new_followup(title, step, "2099-04-01T03:00:00Z")
            done = store.complete_followup(done["id"])
            active = store.new_followup(title, step)
            for n in range(14):
                item = store.new_followup(f"其他已结束事项{n}", "保留")
                store.complete_followup(item["id"])
            before = (store.followups(), store.reminders())

        requests = []
        real = AssistantAPI.request
        def observe(api, path, data=None, **kwargs):
            requests.append((path, data is not None))
            return real(api, path, data, **kwargs)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            app.root.geometry("700x500")
            frame, _, box, detail = app.panels["followups"]
            app.tabs.select(frame)
            app.compose.insert("1.0", "未发的聊天草稿")
            app.root.update()
            button, = [w for bar in frame.winfo_children() for w in bar.winfo_children()
                       if w.winfo_class() == "TButton" and w.cget("text") == "完成所选"]
            baseline = list(requests)
            self.assertIsNone(box.bbox(box._row_ids.index(done["id"])))
            for row in (done, active, done):
                i = box._row_ids.index(row["id"])
                box.selection_clear(0, "end")
                box.selection_set(i)
                box.activate(i)
                box.see(i)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertEqual(app.selected_record("followups"), row)
                rendered = detail.get("1.0", "end-1c")
                if row == done:
                    self.assertTrue(button.instate(["disabled"]),
                                    "completed row still offers a no-op as its primary action")
                    self.assertIn("跟进状态：已完成", rendered)
                    clock = reminder_plan_clock(row["completed_at"])[0]
                    self.assertIn("完成时间（本机）：" + clock, rendered)
                    button.invoke()
                else:
                    self.assertFalse(button.instate(["disabled"]))
                    self.assertIn("跟进状态：待跟进", rendered)
                    self.assertNotIn("完成时间（本机）", rendered)
                self.assertIn(row["id"], rendered)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "未发的聊天草稿")
            self.assertEqual(requests, baseline)
            return True

        with patch.object(AssistantAPI, "request", observe):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        with closing(AssistantStore(db)) as store:
            self.assertEqual((store.followups(), store.reminders()), before)
        self.assertFalse(any(post for _, post in requests))
