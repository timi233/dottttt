"""A delayed creation receipt cannot reopen an observed terminal follow-up or plan."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import os
import subprocess
import sys
import unittest

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ROUTE = BASE + "/followups"
WHEN = "2099-07-09 10:00"


def lifetime(folder, mode):
    fix = native.OrdinaryMemoryNative()
    db = Path(folder).resolve() / "followup.sqlite"
    original = AssistantAPI.request
    captured, release = Event(), Event()
    blocked_refresh = False
    posts, reads, records = [], [], {}
    step = 0
    linked = mode != "undated"
    late_get = mode == "get"
    def wire(client, path, data=None):
        if path == BASE and data is None and blocked_refresh:
            # No correct later overview is available to hide a wrong rendering.
            raise ClientError("合成断读")
        reply = original(client, path, data)
        if path == ROUTE and data is not None:
            posts.append(dict(data))
            if late_get:
                raise ClientError("保存完成；合成丢失回执")
        if data is None and path.startswith(ROUTE + "/"):
            reads.append(path)
        if not captured.is_set() and ((path == ROUTE and data and not late_get)
                or (late_get and path.startswith(ROUTE + "/") and data is None)):
            records["before"] = reply
            captured.set()
            if not release.wait(5):
                raise AssertionError("fixture did not release the genuine HTTP receipt")
        return reply

    def read_exact(app):
        with patch.object(app, "_review_pending_followup", return_value="check"):
            fix.click(app.panels["followups"][0], "查看并核对跟进…")

    def drive(app):
        nonlocal step, blocked_refresh
        if not app.snapshot:
            return False
        if step == 0:
            if app.active:
                return False
            fix.assertFalse(app.snapshot["model_enabled"])
            records["epoch"] = app.snapshot["memory_create_epoch"]
            # Same label, same next step, same due time: only the target id may be affected.
            with patch.object(app, "prompt_text", side_effect=["同名跟进", "核对合成资料"]), patch.object(
                    app,"prompt_reminder_time", return_value=WHEN if linked else ""):
                app.tabs.select(app.panels["followups"][0])
                fix.click(app.panels["followups"][0], "新建跟进")
        elif step == 1:
            if late_get:
                if app.active:
                    return False
                read_exact(app)
        elif step == 2:
            if not captured.is_set() or "snapshot" in app.active:
                return False
            before = records["before"]
            row = before["followup"]
            if mode == "fired":
                with closing(AssistantStore(db)) as store:
                    store.tick("2100-01-01T00:00:00Z")
            elif mode == "cancelled":
                original(app.api, BASE + "/reminders", {"id": row["reminder_id"], "cancel": True})
            else:
                original(app.api, ROUTE, {"id": row["id"], "complete": True})
            payload = {"text": row["text"], "next_step": row["next_step"]}
            if linked:
                payload["due_at"] = row["due_at"]
            records["decoy"] = original(app.api, ROUTE, payload)["id"]
            records["current"] = original(app.api, ROUTE + "/" + row["id"])
            app.refresh()
        elif step == 3:
            if "snapshot" in app.active or not any(r["id"] == records["decoy"] for r in app.snapshot["followups"]):
                return False
            fix.assertEqual([r["id"] for r in app.snapshot["followups"]], [records["decoy"]])
            if mode == "fired":
                fix.assertEqual([r["reminder_id"] for r in app.snapshot["alerts"]],
                                [records["before"]["reminder"]["id"]])
            blocked_refresh = True
            release.set()
        elif step == 4:
            if app.active:
                return False
            before = records["before"]
            # Stale exact POST/GET is historical evidence only: never show it
            # as an open actionable plan; require a separate read, never POST.
            fix.assertEqual([r["id"] for r in app.snapshot["followups"]], [records["decoy"]])
            if linked:
                fix.assertNotIn(before["reminder"]["id"], [r["id"] for r in app.snapshot["reminders"]])
            fix.assertIsNotNone(app._pending_followup_create)
            fix.assertEqual(len(posts), 1)
            fix.assertEqual(len(reads), int(late_get))
            fix.assertIn("核对", app.status.get())
            read_exact(app)
        elif step == 5:
            if app.active:
                return False
            saved = records["current"]
            fix.assertIsNone(app._pending_followup_create)
            fix.assertIn(saved["followup"], app.snapshot["followups"])
            if linked:
                fix.assertIn(saved["reminder"], app.snapshot["reminders"])
            if mode == "fired":
                fix.assertEqual([r["reminder_id"] for r in app.snapshot["alerts"]], [saved["reminder"]["id"]])
            fix.assertEqual(reads, [ROUTE + "/" + saved["followup"]["id"] + "/epoch/" +
                                    records["epoch"]] * (1 + int(late_get)))
            fix.assertEqual(posts[0]["epoch"], records["epoch"])
            fix.assertEqual(len(posts), 1)
            overview = original(app.api, BASE)
            fix.assertEqual(next(r for r in overview["followups"] if r["id"] == records["decoy"])["state"], "open")
            return True
        step += 1
        return False

    try:
        with patch.object(AssistantAPI, "request", wire):
            fix.run_app(db, drive)
    finally:
        release.set()


@unittest.skipUnless(sys.platform in ("linux", "darwin") and (sys.platform == "darwin" or os.getenv("DISPLAY")),
                     "requires a native desktop")
class FollowupTerminalCreate(unittest.TestCase):
    def test_observed_terminal_followup_or_plan_not_reopened_by_late_exact_receipt(self):
        for mode in ("completed", "undated", "fired", "cancelled", "get"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                p = subprocess.run([sys.executable, "-B", __file__, folder, mode],
                                   timeout=25, text=True, capture_output=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr[-2000:])


if __name__ == "__main__":
    if len(sys.argv) == 3:
        lifetime(*sys.argv[1:])
    else:
        unittest.main()
