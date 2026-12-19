"""Offline Tk: an overdue notification opens its exact follow-up, without a write."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, _alert_source, local_stamp
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


class AlertSourceTest(unittest.TestCase):
    def test_reminder_plan_needs_a_unique_fired_record_and_no_followup_or_thread(self):
        rid = "b" * 32
        notice = {"id": "a" * 32, "reminder_id": rid, "state": "unread", "due_at": "2020-01-01T00:00:00+00:00", "text": "复盘"}
        plan = {"id": rid, "state": "fired", "due_at": notice["due_at"], "text": notice["text"]}
        self.assertEqual(_alert_source(notice, [], [plan]), ("reminder", 0))
        for records in ([], [plan, plan], [dict(plan, state="scheduled")], [dict(plan, id="c"*32)],
                        [dict(plan, due_at="another time")], [dict(plan, text="别的事项")]):
            self.assertIsNone(_alert_source(notice, [], records))
        for changed in (dict(notice, state="dismissed"), dict(notice, thread_id="c"*32),
                        dict(notice, message_id="d"*32), dict(notice, id="not-an-alert")):
            self.assertIsNone(_alert_source(changed, [], [plan]))
        linked = {"reminder_id": rid, "state": "done", "due_at": plan["due_at"]}
        self.assertIsNone(_alert_source(notice, [linked], [plan]))

    def test_no_ambiguous_closed_or_mixed_destination(self):
        link = {"reminder_id": "c" * 32, "due_at": "2020-01-01T09:10:00+08:00"}
        row = dict(link, state="unread")
        item = dict(link, state="open")
        task = {"task_id": "d" * 32, "state": "unread"}
        self.assertEqual(_alert_source(task, [item]), ("task", task["task_id"]))
        self.assertEqual(_alert_source(row, [item]), ("followup", 0))
        for other in ([], [item, item], [dict(item, state="done")], [dict(item, due_at=None)]):
            self.assertIsNone(_alert_source(row, other))
        for other in (None, dict(row, state="dismissed"), {**row, **task}, dict(task, task_id="invalid")):
            self.assertIsNone(_alert_source(other, [item]))


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native X11 required")
class FollowupNotification(unittest.TestCase):
    def test_reopen_identical_overdue_items_selects_original_without_read_receipt(self):
        fixture = native.OrdinaryMemoryNative()
        folder = self.enterContext(TemporaryDirectory())
        db = Path(folder) / "owned.sqlite"
        due = "2020-01-01T09:10:00+08:00"
        with closing(AssistantStore(db)) as store:
            # The target is below the fold. Neither text, time nor list order
            # identifies it; a standalone reminder has the same content too.
            target = store.new_followup("验收", "核对报告", due)
            for _ in range(12):
                store.new_followup("验收", "核对报告", due)
            manual = store.schedule("跟进：验收 · 核对报告", due)
            twin = store.schedule(manual["text"], due)
            self.assertEqual(store.alerts(), [])

        original = AssistantAPI.request
        writes = []

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                writes.append(path)
            return original(api, path, data, **kwargs)

        stage = 0

        def driver(app):
            nonlocal stage
            if not app.snapshot or app.active:
                return False
            self.assertFalse(app.snapshot["model_enabled"])
            rows = app.snapshot["alerts"]
            self.assertEqual(len(rows), 15)
            self.assertEqual({r["text"] for r in rows}, {manual["text"]})
            frame, _, box, _ = app.panels["alerts"]
            followups, _, items, detail = app.panels["followups"]

            def select(reminder_id):
                index, = [i for i, row in enumerate(rows) if row["reminder_id"] == reminder_id]
                box.selection_clear(0, "end")
                box.selection_set(index)
                box.see(index)
                box.event_generate("<<ListboxSelect>>")

            if stage == 0:
                app.tabs.select(frame)
            elif stage == 1:
                select(manual["id"])
                fixture.click(frame, "查看提醒计划")
            elif stage in (2, 3):
                plan_tab, _, plans, plan_detail = app.panels["reminders"]
                self.assertEqual(app.tabs.select(), str(plan_tab))
                plan = app.selected_record("reminders")
                self.assertEqual((plan["id"], plan["state"]), (manual["id"], "fired"))
                self.assertNotEqual(plan["id"], twin["id"])
                index, = plans.curselection()
                self.assertGreater(index, 7)
                self.assertEqual(plans.index("anchor"), index)
                self.assertEqual(plans.index("active"), index)
                self.assertIsNotNone(plans.bbox(index))
                self.assertIn(local_stamp(plan["due_at"]), plan_detail.get("1.0", "end-1c"))
                if stage == 2:
                    app.refresh()
                    stage += 1
                    return False
                # Scrolling away to compare another plan is not a selection
                # change. A routine poll must not drag the reader back.
                plans.yview(0)
                app.refresh()
            elif stage == 4:
                _, _, plans, _ = app.panels["reminders"]
                self.assertEqual(plans.nearest(0), 0)
                self.assertEqual(app.selected_record("reminders")["id"], manual["id"])
                app.tabs.select(frame)
                select(target["reminder_id"])
                self.assertNotEqual(app.selected_record("followups")["id"], target["id"])
                fixture.click(frame, "查看跟进")
            else:
                self.assertEqual(app.tabs.select(), str(followups))
                self.assertEqual(app.selected_record("followups"), target)
                self.assertIn("下一步：核对报告", detail.get("1.0", "end-1c"))
                index, = items.curselection()
                self.assertIsNotNone(items.bbox(index))
                self.assertEqual(items.index("active"), index)
                if stage == 6:
                    return True
                app.refresh()
            stage += 1
            return False

        with patch.object(AssistantAPI, "request", observe):
            fixture.run_app(db, driver)
        self.assertEqual(writes, [])
        with closing(AssistantStore(db)) as store:
            self.assertEqual(store.tick(), [])
            self.assertEqual(len(store.alerts()), 15)
            self.assertTrue(all(r["state"] == "open" for r in store.followups()))
