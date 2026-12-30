"""Read the actual withdrawal record, not the identical original plan time."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, reminder_plan_clock
from assistant_store import AssistantStore, utc
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class WithdrawnPlanHistory(unittest.TestCase):
    def test_same_time_plans_keep_individual_withdrawal_times_after_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "plan_history.sqlite"
        with closing(AssistantStore(db)) as store:
            with patch("assistant_store.utc", side_effect=lambda value=None:
                       utc(value or "2020-01-01T05:00:00Z")):
                a, b, active = [store.schedule("复查送件", "2098-03-14T07:00:00Z")["id"] for _ in range(3)]
            for ident, stamp in ((a, "2020-01-02T05:00:00.000000+00:00"),
                                 (b, "2020-01-03T05:00:00.000000+00:00")):
                with patch("assistant_store.utc", return_value=stamp):
                    store.cancel_reminder(ident)
            original = store.reminders()
        clocks = {r["id"]: reminder_plan_clock(r["cancelled_at"])[0] for r in original if r["cancelled_at"]}
        self.assertNotEqual(clocks[a], clocks[b])
        requests, stage = [], ["valid"]
        real = AssistantAPI.request
        def observe(api, path, data=None, **kwargs):
            requests.append((path, data is not None))
            result = real(api, path, data, **kwargs)
            if path == BASE and data is None and stage:
                if stage[0] == "offline":
                    raise ClientError("synthetic refresh unavailable")
                if stage[0] == "missing":
                    result = {**result, "reminders": [{**r, "cancelled_at": None} if r["id"] == b else r
                                                      for r in result["reminders"]]}
            return result

        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels["reminders"]
            app.tabs.select(frame)
            app.root.update_idletasks()
            field = "撤回时间（本机）："
            baseline = list(requests)
            if stage[0] == "offline":
                self.assertNotIn(field, detail.get("1.0", "end-1c"),
                                 "failed refresh must retire stale evidence even without changing selection")
            for ident in (a, b, active, b):
                idx = box._row_ids.index(ident)
                box.selection_clear(0, "end")
                box.selection_set(idx)
                box.activate(idx)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                self.assertEqual(app.selected_record("reminders")["id"], ident)
                body = detail.get("1.0", "end-1c")
                if ident == active:
                    self.assertNotIn(field, body)
                    self.assertNotIn("已撤回", body)
                elif stage[0] == "offline" or (stage[0] == "missing" and ident == b):
                    self.assertNotIn(field, body)
                    self.assertIn("撤回记录待核对", body)
                else:
                    self.assertIn("已撤回", body)
                    self.assertIn(field + clocks[ident], body)
                    self.assertNotIn(clocks[a if ident == b else b], body)
                    self.assertTrue(app._cancel_plan_button.instate(["disabled"]))
            self.assertEqual(requests, baseline)
            stage.pop(0)
            if stage:
                app.refresh(True)
                return False
            return True
        with patch.object(AssistantAPI, "request", observe):
            driver = native.OrdinaryMemoryNative()
            driver.run_app(db, drive)
            stage[:] = ["reopened", "missing", "valid-again", "offline", "restored"]
            driver.run_app(db, drive)
        self.assertFalse(any(post for _, post in requests))
        with closing(AssistantStore(db)) as store:
            self.assertEqual(store.reminders(), original)
