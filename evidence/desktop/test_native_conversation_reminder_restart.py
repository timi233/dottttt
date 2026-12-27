"""One approved local reminder across three real native app processes.

Run on Linux with a private X11 display and an isolated loopback:
python -B -m unittest -v evidence.desktop.test_native_conversation_reminder_restart

Only the fixture clock is frozen. The native controls, owned service background
scheduler, HTTP API and SQLite state are real; no user profile or model is used.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import assistant_api
from assistant_desktop import AssistantAPI, BASE, thread_path
import assistant_store
from evidence.desktop import test_ordinary_memory_native as native


START = datetime(2027, 1, 9, 8, 0, tzinfo=timezone.utc)
DUE = datetime(2027, 1, 10, 7, 0, tzinfo=timezone.utc)
TITLE = "合成验收 · 同名会话"
REMINDER = "核对本机验收结果"
REQUEST = "明天下午三点提醒我" + REMINDER
MODULE = "evidence.desktop.test_native_conversation_reminder_restart"


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private native X11 required")
class NativeConversationReminderRestart(unittest.TestCase):
    def test_approval_owner_alert_and_dismissal_survive_process_restarts(self):
        with TemporaryDirectory(prefix="dot-native-reminder-") as folder:
            for lifetime in ("arrange", "dismiss", "verify"):
                subprocess.run([sys.executable, "-B", "-m", MODULE, "--lifetime", lifetime, folder],
                               env={**os.environ, "HOME": folder}, timeout=35, check=True)


def lifetime(phase, folder):
    fixture = native.OrdinaryMemoryNative()
    profile_path = folder / "owned.sqlite"
    proof = folder / "synthetic-evidence.json"
    evidence = {} if phase == "arrange" else json.loads(proof.read_text(encoding="utf-8"))
    now = START if phase == "arrange" else DUE + timedelta(minutes=1 if phase == "dismiss" else 2)
    utc = assistant_store.utc
    orig = AssistantAPI.request
    posts = []
    scheduler_proof = []

    class ProposalClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def request(api, path, data=None):
        if data is not None:
            posts.append((path, data))
        if phase == "dismiss" and path == BASE and data is None and not scheduler_proof:
            # The first workbench GET also ticks reminders. Read the owner
            # endpoint *before* that GET to prove the background tick fired.
            end = monotonic() + 4
            while monotonic() < end:
                rows = orig(api, thread_path(evidence["owner"]) + "/alerts")["alerts"]
                if rows:
                    scheduler_proof.extend(rows)
                    break
                sleep(.025)
            if not scheduler_proof:
                raise AssertionError("background tick failed before the first workbench GET")
        return orig(api, path, data)

    def scoped(app, thread):
        return orig(app.api, thread_path(thread) + "/alerts")["alerts"]

    def proposal(app, thread):
        item, = orig(app.api, thread_path(thread) + "/proposals")["proposals"]
        message, = orig(app.api, thread_path(thread))["messages"]
        fixture.assertEqual((item["thread_id"], item["message_id"]), (thread, message["id"]))
        fixture.assertEqual((message["role"], message["text"]), ("user", REQUEST))
        fixture.assertEqual(item["kind"], "reminder")
        fixture.assertEqual(item["payload"], {"text": REMINDER, "due_at": utc(DUE)})
        return item

    def new_conversation(app):
        from tkinter import simpledialog
        # The test supplies a title only; the full Tk button and HTTP route
        # still create/select the conversation.
        with patch.object(simpledialog, "askstring", return_value=TITLE):
            app.new_button.invoke()

    def composed_request(app):
        app.proposal_timezone.set("+08:00")
        app.compose.insert("1.0", REQUEST)
        app.send_button.invoke()

    step = 0
    def arrange(app):
        nonlocal step
        if step == 0:
            new_conversation(app)
        elif step == 1:
            evidence["decoy"] = app.chat_id
            fixture.assertIsNotNone(app.chat_id)
            composed_request(app)
        elif step == 2:
            fixture.assertEqual(proposal(app, evidence["decoy"])["state"], "pending")
            fixture.assertEqual(app.snapshot["reminders"], [])
            new_conversation(app)
        elif step == 3:
            evidence["owner"] = app.chat_id
            fixture.assertNotEqual(app.chat_id, evidence["decoy"])
            fixture.assertEqual([row["title"] for row in app.snapshot["threads"]], [TITLE, TITLE])
            composed_request(app)
        elif step == 4:
            item = proposal(app, evidence["owner"])
            fixture.assertEqual(item["state"], "pending")
            fixture.assertIsNone(item["receipt"])
            fixture.assertTrue(app.proposal_frame.winfo_manager())
            fixture.assertIn(REMINDER, app.proposal_text.get())
            fixture.assertIn("2027-01-10 15:00:00+08:00", app.proposal_text.get())
            fixture.assertEqual(app.snapshot["reminders"], [])
            fixture.assertEqual(app.snapshot["alerts"], [])
            fixture.assertEqual(scoped(app, evidence["owner"]), [])
            evidence["proposal_id"] = item["id"]
            evidence["message_id"] = item["message_id"]
            app.proposal_approve.invoke()  # Owner's explicit native confirmation.
        elif step == 5:
            item = proposal(app, evidence["owner"])
            fixture.assertEqual(item["state"], "approved")
            fixture.assertEqual(item["id"], evidence["proposal_id"])
            fixture.assertEqual(item["message_id"], evidence["message_id"])
            fixture.assertEqual(proposal(app, evidence["decoy"])["state"], "pending")
            reminder, = app.snapshot["reminders"]
            fixture.assertEqual(item["receipt"]["target_id"], reminder["id"])
            fixture.assertTrue(item["receipt"]["id"])
            fixture.assertEqual(reminder["state"], "scheduled")
            fixture.assertEqual(app.snapshot["alerts"], [])
            fixture.assertEqual(scoped(app, evidence["owner"]), [])
            fixture.assertEqual(scoped(app, evidence["decoy"]), [])
            fixture.assertEqual([(p, d) for p, d in posts if "decision" in d],
                                [(thread_path(evidence["owner"]) + "/proposals",
                                  {"id": item["id"], "decision": "approve"})])
            evidence.update(reminder_id=reminder["id"], receipt=item["receipt"])
            proof.write_text(json.dumps(evidence), encoding="utf-8")
            print("arrange: native exact preview required one explicit confirmation; no alert before due")
            return True
        step += 1
        return False

    def reopen(app):
        nonlocal step
        owner, decoy = evidence["owner"], evidence["decoy"]
        item = proposal(app, owner)
        fixture.assertEqual((item["id"], item["receipt"]), (evidence["proposal_id"], evidence["receipt"]))
        fixture.assertEqual(proposal(app, decoy)["state"], "expired")
        reminder, = app.snapshot["reminders"]
        fixture.assertEqual((reminder["id"], reminder["state"]), (evidence["reminder_id"], "fired"))
        fixture.assertEqual(scoped(app, decoy), [])
        frame, _, listbox, detail = app.panels["alerts"]
        app.tabs.select(frame)
        if phase == "dismiss" and step == 0:
            alert, = app.snapshot["alerts"]
            fixture.assertEqual(scheduler_proof, [alert])
            fixture.assertEqual(scoped(app, owner), [alert])
            fixture.assertEqual((alert["thread_id"], alert["message_id"], alert["reminder_id"], alert["due_at"]),
                                (owner, evidence["message_id"], reminder["id"], utc(DUE)))
            fixture.assertEqual(listbox.size(), 1)
            fixture.assertEqual(detail.get("1.0", "end-1c"), REMINDER)
            evidence["alert_id"] = alert["id"]
            step += 1
            app.refresh()  # Refreshing before dismissal adds no second item.
            return False
        if phase == "dismiss" and step == 1:
            fixture.assertEqual([a["id"] for a in app.snapshot["alerts"]], [evidence["alert_id"]])
            fixture.assertEqual(listbox.size(), 1)
            fixture.click(frame, "标为已读")
            step += 1
            return False
        fixture.assertEqual(listbox.size(), 0)
        fixture.assertEqual(app.snapshot["alerts"], [])
        fixture.assertEqual(scoped(app, owner), [])
        if phase == "dismiss":
            fixture.assertEqual(posts, [(BASE + "/alerts", {"id": evidence["alert_id"], "dismiss": True,
                                                              "epoch": app.snapshot["memory_create_epoch"]})])
            proof.write_text(json.dumps(evidence), encoding="utf-8")
            print("dismiss: background fired exactly one item, native notification shown and marked read; same-message decoy excluded")
        else:
            fixture.assertEqual(posts, [])
            print("verify: third native process has no unread item and issues no writes")
        return True

    def driver(app):
        if not app.snapshot or app.active:
            return False
        fixture.assertEqual(app.root.tk.call("tk", "windowingsystem"), "x11")
        fixture.assertFalse(app.snapshot["model_enabled"])
        return arrange(app) if phase == "arrange" else reopen(app)

    with patch.object(assistant_store, "utc", side_effect=lambda value=None: utc(now if value is None else value)), \
            patch.object(assistant_api, "datetime", ProposalClock), patch.object(AssistantAPI, "request", request):
        fixture.run_app(profile_path, driver)
    if phase == "verify":
        with closing(sqlite3.connect(profile_path)) as db:
            fixture.assertEqual(db.execute("SELECT id,reminder_id,state FROM assistant_alerts").fetchall(),
                                [(evidence["alert_id"], evidence["reminder_id"], "dismissed")])
            fixture.assertEqual(db.execute("SELECT id,state FROM assistant_reminders").fetchall(),
                                [(evidence["reminder_id"], "fired")])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--lifetime" and sys.argv[2] in ("arrange", "dismiss", "verify"):
        lifetime(sys.argv[2], Path(sys.argv[3]))
    else:
        unittest.main()
