"""Expired native proposal cards must describe the original request, never an older success."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import assistant_api
import assistant_store
from assistant_desktop import AssistantAPI, BASE, thread_path
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

MODULE = "evidence.desktop.test_native_expired_proposal_receipt"
START = datetime(2027, 1, 9, 8, 0, tzinfo=timezone.utc)
EARLIER = "复核前一份合成摘要"
LATEST = "取回另一批合成样品"


def lifetime(folder, mode, restart):
    from tkinter import simpledialog
    c = native.OrdinaryMemoryNative()
    clock = [START + timedelta(minutes=15) if restart else START]
    utc, request = assistant_store.utc, AssistantAPI.request
    decisions, checks = [], []
    step = 0

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    def observed(api, path, data=None):
        if data and "decision" in data:
            decisions.append(data["id"])
            if len(decisions) == 2:
                if mode == "lost_before":
                    raise ClientError("合成：未发送")
                if mode == "lost_after":
                    result = request(api, path, data)
                    c.assertEqual(result["proposal"]["state"], "expired")
                    raise ClientError("合成：回执未送达")
        if data is None and "/proposals/" in path:
            checks.append(path)
        return request(api, path, data)

    def send(app, prompt):
        app.compose.insert("1.0", prompt)
        app.send_button.invoke()

    def verify(app):
        current, older = request(app.api, thread_path(app.chat_id) + "/proposals")["proposals"]
        c.assertEqual((current["state"], older["state"]), ("expired", "approved"))
        c.assertEqual(current["payload"]["text"], LATEST)
        c.assertEqual(older["payload"]["text"], EARLIER)
        c.assertEqual(current["receipt"] is None, mode != "lost_after")
        c.assertEqual(app.snapshot["reminders"], [])
        c.assertEqual([row["text"] for row in app.snapshot["followups"]], [EARLIER])
        c.assertTrue(app.proposal_frame.winfo_viewable())
        c.assertIn("已过期", app.proposal_frame.cget("text"))
        c.assertIn(LATEST, app.proposal_text.get())
        c.assertIn("没有创建提醒", app.proposal_text.get())
        c.assertNotIn(EARLIER, app.proposal_text.get())
        c.assertTrue(app.proposal_approve.instate(["disabled"]))
        c.assertTrue(app.proposal_reject.instate(["disabled"]))
        app.proposal_approve.invoke()
        app.proposal_reject.invoke()
        if restart:
            c.assertEqual((decisions, checks), ([], []))
        else:
            c.assertEqual(decisions, [older["id"], current["id"]])
            c.assertEqual(checks, [thread_path(app.chat_id) + "/proposals/" + current["id"]])
            c.assertNotIn("不匹配", app.status.get())

    def driver(app):
        nonlocal step
        if not app.snapshot or app.active:
            return False
        c.assertFalse(app.snapshot["model_enabled"])
        if restart:
            if not app.chat_id or not app.chat_proposals:
                return False
            app.root.update_idletasks()
            verify(app)
            return True
        if step == 0:
            with patch.object(simpledialog, "askstring", return_value="合成过期待办"):
                app.new_button.invoke()
        elif step == 1:
            app.proposal_timezone.set("+08:00")
            send(app, "记个跟进：" + EARLIER + "；下一步整理原件")
        elif step == 2:
            c.assertIn(EARLIER, app.proposal_text.get())
            app.proposal_approve.invoke()
        elif step == 3:
            c.assertIn("已记录跟进", app.proposal_text.get())
            send(app, "十分钟后提醒我" + LATEST)
        elif step == 4:
            c.assertIn("待确认", app.proposal_frame.cget("text"))
            c.assertIn(LATEST, app.proposal_text.get())
            clock[0] = START + timedelta(minutes=15)
            if mode == "untouched":
                return True
            app.proposal_approve.invoke()
        elif step == 5:
            c.assertIn("待核对", app.proposal_frame.cget("text"))
            c.assertTrue(app.proposal_check.winfo_viewable())
            app.proposal_check.invoke()  # Real, read-only retrieval by exact ID.
        elif step == 6:
            verify(app)
            return True
        step += 1
        return False

    with patch.object(AssistantAPI, "request", observed), patch.object(assistant_api, "datetime", Clock), \
         patch.object(assistant_store, "utc", side_effect=lambda value=None: utc(clock[0] if value is None else value)):
        c.run_app(folder / "expiry.sqlite", driver)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native Linux Tk required")
class ExpiredNativeProposal(unittest.TestCase):
    def check_flow(self, mode):
        with TemporaryDirectory() as tmp:
            for phase in ("arrange", "reopen"):
                subprocess.run([sys.executable, "-B", "-m", MODULE, "--phase", tmp, mode, phase],
                               env={**os.environ, "HOME": tmp}, check=True, timeout=25)

    def test_read_expired_exact_request_after_decision_never_left(self):
        self.check_flow("lost_before")

    def test_read_expired_exact_request_after_receipt_was_lost(self):
        self.check_flow("lost_after")

    def test_reopen_latest_expired_instead_of_older_approval(self):
        self.check_flow("untouched")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--phase":
        lifetime(Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "reopen")
    else:
        unittest.main()
