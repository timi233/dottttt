"""Native scheduled-plan cancellation: real HTTP/SQLite, no model or devices."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, main_thread, current_thread
from unittest.mock import patch
import os
import sys
import unittest

from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                     os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"), "private X11 / loopback required")
class ReminderCancellation(unittest.TestCase):
    run_app = native.OrdinaryMemoryNative.run_app
    click = native.OrdinaryMemoryNative.click

    def check_cancel(self, outcome):
        db = Path(self.enterContext(TemporaryDirectory())) / "workspace.sqlite"
        events = [Event() for _ in range(5)]
        armed, captured, release_old, allow_fresh, failed_read = events
        api = AssistantAPI.request
        calls, plans = [], []
        mode = ["seed"]

        def intercepted(client, path, data=None):
            if path == BASE and data is None and current_thread() is not main_thread() and armed.is_set():
                if not captured.is_set():
                    old = api(client, path)
                    self.assertEqual([r["state"] for r in old["reminders"]], ["scheduled", "scheduled"])
                    captured.set()
                    if not release_old.wait(5):
                        raise AssertionError("old snapshot did not release")
                    return old
                if not allow_fresh.is_set():
                    failed_read.set()
                    raise ClientError("合成断读")
            if path == BASE + "/reminders" and data is not None and data.get("cancel"):
                calls.append(data.copy())
                if outcome == "not-delivered":
                    raise ClientError("合成未交付请求")
                receipt = api(client, path, data)
                if outcome == "lost":
                    raise ClientError("合成丢弃已提交回执")
                if outcome == "sibling":
                    return {**plans[1], "state": "cancelled"}
                return receipt
            return api(client, path, data)

        def driver(app):
            if not app.snapshot:
                return False
            frame, _, box, detail = app.panels["reminders"]
            app.tabs.select(frame)
            if mode[0] == "seed":
                for day in (8, 9):
                    plans.append(api(app.api, BASE + "/reminders", {
                        "text": "检查同一批实验台记录", "due_at": f"2099-07-0{day}T10:00:00Z"}))
                app.refresh()
                mode[0] = "arm"
            elif mode[0] == "arm" and "snapshot" not in app.active:
                self.assertEqual(box.size(), 2)
                self.assertEqual(app.selected_record("reminders")["id"], plans[0]["id"])
                armed.set()
                app.refresh()
                mode[0] = "click"
            elif mode[0] == "click" and captured.is_set():
                # Do not retain Tk roots in a mock's recorded call arguments.
                titles = []
                def confirm(title, *_args, **_kwargs):
                    titles.append(title)
                    return True
                with patch("tkinter.messagebox.askyesno", new=confirm):
                    self.click(frame, "撤回所选")
                self.assertEqual(titles, ["撤回提醒"])
                mode[0] = "receipt"
            elif mode[0] == "receipt" and calls and "change-reminders" not in app.active:
                self.assertEqual(calls, [{"id": plans[0]["id"], "cancel": True,
                                          "epoch": app.snapshot["memory_create_epoch"]}])
                self.assertEqual([r["state"] for r in api(app.api, BASE)["reminders"]],
                                 ["scheduled" if outcome == "not-delivered" else "cancelled", "scheduled"])
                if outcome == "ok":
                    self.assertIn("已取消", box.get(0))
                    self.assertEqual(app.status.get(), "提醒已撤回。")
                else:
                    self.assertNotIn("已取消", box.get(0))
                    self.assertIn("未确认", app.status.get())
                self.assertIn("待提醒", box.get(1))
                release_old.set()
                mode[0] = "failed"
            elif mode[0] == "failed" and failed_read.is_set() and "snapshot" not in app.active:
                self.assertIn("待提醒", box.get(1))
                if outcome == "ok":
                    self.assertIn("已取消", box.get(0))
                else:
                    self.assertNotIn("已取消", box.get(0))
                # With a known cancellation this does nothing. With a lost
                # receipt this performs a read, never another POST or consent.
                allow_fresh.set()
                with patch("tkinter.messagebox.askyesno", side_effect=AssertionError("duplicate cancel")):
                    self.click(frame, "撤回所选" if outcome == "ok" else "核对撤回状态")
                app.refresh()
                mode[0] = "fresh"
            elif mode[0] == "fresh" and "snapshot" not in app.active:
                self.assertIn("待提醒" if outcome == "not-delivered" else "已取消", box.get(0))
                self.assertIn("待提醒", box.get(1))
                if outcome == "not-delivered":
                    self.assertEqual(app._cancel_plan_button.cget("text"), "撤回所选")
                    self.assertTrue(app._cancel_plan_button.instate(["!disabled"]))
                    self.assertIn("仍待触发", app.status.get())
                self.assertEqual(len(calls), 1)
                return True
            return False

        try:
            with patch.object(AssistantAPI, "request", intercepted):
                self.run_app(db, driver)
        finally:
            release_old.set()
            allow_fresh.set()

        def reopened(app):
            if not app.snapshot:
                return False
            rows = app.snapshot["reminders"]
            self.assertEqual([(x["id"],x["state"]) for x in rows],
                             [(plans[0]["id"], "scheduled" if outcome == "not-delivered" else "cancelled"),
                              (plans[1]["id"], "scheduled")])
            return True
        self.run_app(db, reopened)

    def test_committed_cancel_survives_late_snapshot_and_failed_read(self):
        self.check_cancel("ok")

    def test_wrong_same_name_sibling_receipt_never_claims_cancel(self):
        self.check_cancel("sibling")

    def test_lost_receipt_reconciles_readonly_without_second_cancel(self):
        self.check_cancel("lost")

    def test_fresh_scheduled_record_unlocks_only_a_new_owner_decision(self):
        self.check_cancel("not-delivered")
