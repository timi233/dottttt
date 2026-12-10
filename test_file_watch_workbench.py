"""Opt-in Linux file follow-ups through the real local application API."""
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import file_watch
import file_watch_workbench
import server
from feishu_intake import FeishuIntake
from test_feishu_bridge import ROUTE, fetch_fixture, message, service
from test_file_watch import private_write


class TestWatchGate(unittest.TestCase):
    def test_non_linux_opt_in_fails_before_binding_or_opening_database(self):
        with TemporaryDirectory() as workdir:
            fake_db = Path(workdir) / "never-created.sqlite3"
            with patch.object(server.sys, "platform", "win32"), patch.object(server, "ThreadingHTTPServer") as httpd:
                with self.assertRaisesRegex(ValueError, "Linux"):
                    server.serve(fake_db, 0, enable_file_watch=True)
            httpd.assert_not_called()
            self.assertFalse(fake_db.exists())


@unittest.skipUnless(file_watch._linux(), "needs Linux private file/mount semantics")
class TestWatchWorkbench(unittest.TestCase):
    watch_path = "/api/assistant/file-watch"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "assistant.sqlite"
        with closing(sqlite3.connect(self.db)):
            pass
        self.db.chmod(0o600)
        self.folder = self.db.parent / "dot-watch"
        self.snapshot = self.folder / "fixture.txt"
        self.secret = b"unshared-snapshot-marker"
        interval = patch.object(file_watch_workbench, "POLL_INTERVAL", .12)
        interval.start()
        self.addCleanup(interval.stop)
        try:
            with file_watch.FileWatch(self.db):
                pass
        except file_watch.WatchUnavailable as exc:
            self.skipTest(str(exc))

    def request(self, httpd, path, data=None, *, expected=200, origin=None):
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = origin
        with closing(HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)) as conn:
            conn.request("POST" if data is not None else "GET", path,
                         None if data is None else json.dumps(data).encode(), headers)
            reply = conn.getresponse()
            result = json.loads(reply.read())
            self.assertEqual(expected, reply.status, result)
            return result

    def app(self, httpd):
        return self.request(httpd, "/api/assistant")

    def post(self, httpd, action, *, expected=200, origin=None, **fields):
        return self.request(httpd, self.watch_path, {"action": action, **fields}, expected=expected, origin=origin)

    def notices(self, httpd):
        return [r for r in self.app(httpd)["alerts"] if r.get("kind") == "file-watch"]

    def wait_for(self, callback, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            answer = callback()
            if answer:
                return answer
            time.sleep(.025)
        self.fail("timed out waiting for local state")

    def test_default_off_does_not_construct_engine_or_accept_preparation(self):
        self.db.unlink()  # A fresh normal Workbench must not even create watch tables.
        with patch.object(file_watch_workbench, "WorkbenchFileWatch", side_effect=AssertionError("must stay off")):
            with service(self.db) as (httpd, _):
                self.assertEqual({"enabled": False}, self.app(httpd)["file_watch"])
                self.post(httpd, "prepare", expected=400)
                self.post(httpd, "arm", filename=self.snapshot.name, confirm=True, expected=400)
                self.assertFalse(self.folder.exists())
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE name='dot_file_watch_rules'").fetchone())

    def test_opt_in_is_idle_and_only_owner_confirmation_arms_an_exact_private_name(self):
        with patch.object(file_watch.FileWatch, "poll") as poll, service(self.db, enable_file_watch=True) as (httpd, _):
            self.assertEqual({"enabled": True, "folder": "dot-watch", "active": None},
                             self.app(httpd)["file_watch"])
            self.assertFalse(self.folder.exists(), "enabling the process flag must not create a folder")
            self.post(httpd, "prepare", expected=403, origin="https://unrelated.invalid")
            self.assertFalse(self.folder.exists())
            self.post(httpd, "prepare")
            self.assertTrue(self.folder.is_dir())
            self.assertEqual(0o700, self.folder.stat().st_mode & 0o777)
            private_write(self.snapshot, self.secret)
            self.post(httpd, "arm", filename="../fixture.txt", confirm=True, expected=400)
            self.post(httpd, "arm", filename=str(self.snapshot), confirm=True, expected=400)
            self.post(httpd, "arm", filename=self.snapshot.name, confirm=False, expected=400)
            self.post(httpd, "arm", filename=self.snapshot.name, expected=400)
            self.post(httpd, "arm", filename=self.snapshot.name, confirm=True, directory=str(self.folder), expected=400)
            self.post(httpd, "arm", filename=self.snapshot.name, confirm=True, expected=403,
                      origin="https://unrelated.invalid")
            self.post(httpd, "arm", filename="missing.txt", confirm=True, expected=400)
            time.sleep(.3)
            poll.assert_not_called()
            self.assertIsNone(self.app(httpd)["file_watch"]["active"])
            self.assertEqual([], self.notices(httpd))

    def test_two_quiet_samples_one_notice_no_path_and_durable_read_stop(self):
        first_candidate = threading.Event()
        allow_confirm = threading.Event()
        original_poll = file_watch.FileWatch.poll

        def observe(watcher):
            if first_candidate.is_set():
                if not allow_confirm.wait(5):
                    return {"status": "pending-test"}
            sighting = original_poll(watcher)
            if sighting["status"] == "confirming":
                first_candidate.set()
            return sighting

        with patch.object(file_watch.FileWatch, "poll", observe), service(
                self.db, enable_file_watch=True) as (httpd, _):
            try:
                self.post(httpd, "prepare")
                private_write(self.snapshot, self.secret)
                armed = self.post(httpd, "arm", filename=self.snapshot.name, confirm=True)["active"]
                self.assertEqual(self.snapshot.name, armed["filename"])
                self.assertEqual([], self.notices(httpd))
                private_write(self.snapshot, self.secret + b"-new")
                self.assertTrue(first_candidate.wait(4))
                self.assertEqual([], self.notices(httpd), "the first candidate is not a quiet confirmed change")
            finally:
                allow_confirm.set()
            [alert] = self.wait_for(lambda: self.notices(httpd))
            self.assertEqual(armed["rule_id"], alert["rule_id"])
            self.assertRegex(alert["id"], r"^watch:[a-f0-9]{32}$")
            serialized_alert = json.dumps(alert)
            for item in (str(self.folder), self.snapshot.name, self.secret.decode()):
                self.assertNotIn(item, serialized_alert)
            self.assertNotIn(str(self.folder), json.dumps(self.app(httpd)["file_watch"]))
            time.sleep(.3)
            self.assertEqual([alert], self.notices(httpd))

        with service(self.db, enable_file_watch=True) as (httpd, _):
            self.assertEqual([alert], self.notices(httpd))
            self.request(httpd, "/api/assistant/alerts", {"id": alert["id"], "dismiss": True})
            self.post(httpd, "stop", rule_id=armed["rule_id"])
            self.assertIsNone(self.app(httpd)["file_watch"]["active"])
            private_write(self.snapshot, self.secret + b"-after-stop")
            time.sleep(.35)
            self.assertEqual([], self.notices(httpd))

        with service(self.db, enable_file_watch=True) as (httpd, _):
            self.assertEqual([], self.notices(httpd))
            self.assertIsNone(self.app(httpd)["file_watch"]["active"])
            renewed = self.post(httpd, "arm", filename=self.snapshot.name, confirm=True)["active"]
            self.assertNotEqual(armed["rule_id"], renewed["rule_id"])
            self.post(httpd, "stop", rule_id=armed["rule_id"], expected=400)
            self.assertEqual(renewed, self.app(httpd)["file_watch"]["active"])
            self.assertEqual([], self.notices(httpd))

    def test_process_flag_off_does_not_resume_a_persisted_rule(self):
        with service(self.db, enable_file_watch=True) as (httpd, _):
            self.post(httpd, "prepare")
            private_write(self.snapshot, self.secret)
            seeded = self.post(httpd, "arm", filename=self.snapshot.name, confirm=True)["active"]
        with patch.object(file_watch.FileWatch, "poll") as poll, service(self.db) as (httpd, _):
            private_write(self.snapshot, self.secret + b"-while-off")
            time.sleep(.3)
            poll.assert_not_called()
            self.assertEqual({"enabled": False}, self.app(httpd)["file_watch"])
            self.assertEqual([], self.notices(httpd))
        with service(self.db, enable_file_watch=True) as (httpd, _):
            self.assertEqual(seeded, self.app(httpd)["file_watch"]["active"])
            [notice] = self.wait_for(lambda: self.notices(httpd))
            self.assertEqual(seeded["rule_id"], notice["rule_id"])

    def test_watch_notifications_share_api_with_timer_web_task_and_feishu(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db, enable_file_watch=True) as (httpd, wb):
            self.post(httpd, "prepare")
            private_write(self.snapshot, b"one")
            self.post(httpd, "arm", filename=self.snapshot.name, confirm=True)
            due = (datetime.now(timezone.utc) + timedelta(seconds=.25)).isoformat()
            timer = self.request(httpd, "/api/assistant/reminders", {"text": "timer fixture", "due_at": due})
            local = self.request(httpd, "/api/tasks", {"instruction": "local fixture", "expected": 1}, expected=201)
            self.request(httpd, f"/api/tasks/{local['batch_id']}/files", {
                "filename": "fixture.txt", "event_id": "local-fixture", "data": base64.b64encode(b"task").decode(),
            })
            remote = intake.submit_authenticated(message(0, count=1))["batch_id"]
            intake.submit_authenticated(message(1, anchor=0))
            self.assertEqual([remote], wb.register_feishu_jobs(intake))
            private_write(self.snapshot, b"two")
            all_alerts = self.wait_for(
                lambda: (alerts if len(alerts := self.app(httpd)["alerts"]) == 4 else None))
            [file_alert] = [r for r in all_alerts if r.get("kind") == "file-watch"]
            self.assertCountEqual([local["batch_id"], remote],
                                  [r["task_id"] for r in all_alerts if r.get("task_id")])
            [timer_alert] = [r for r in all_alerts if r.get("reminder_id")]
            self.assertEqual(timer["id"], timer_alert["reminder_id"])
            self.request(httpd, "/api/assistant/alerts", {"id": file_alert["id"], "dismiss": True})
            self.assertCountEqual([r["id"] for r in all_alerts if r != file_alert],
                                  [r["id"] for r in self.app(httpd)["alerts"]])


if __name__ == "__main__":
    unittest.main()
