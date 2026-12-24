"""Actual offline HTTP lifecycle and a genuine SQLite rollback-read control."""
import base64
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from evidence.browser.workbench_lifecycle_trace import WorkbenchLifecycleTrace
from server import Workbench
import test_task_alerts as fixtures


class LifecycleTraceControls(TestCase):
    def exercise(self, held_read=False):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "fixture.db"
            db.touch(exist_ok=False)
            title = "Exact synthetic write task"
            # Same preboot collecting prerequisites as the source/installed
            # keyboard fixture. Actual upload, Start and outcome remain HTTP.
            with closing(Workbench(db, _defer_worker=True)) as preboot:
                key = preboot.new({"instruction": title, "expected": None})["batch_id"]
                other = preboot.new({"instruction": "Unrelated synthetic task", "expected": None})["batch_id"]
            with fixtures.running_httpd(db) as server:
                port = server.server_port
                fixture = fixtures.TaskAlertsTests()
                path = "/api/tasks/" + key
                body = b"synthetic receipt"
                fixture.request(port, path + "/files", {"event_id": "one", "filename": "receipt.txt",
                                                        "data": base64.b64encode(body).decode()})
                trace = WorkbenchLifecycleTrace(server.workbench, key)
                ready, release = Event(), Event()
                original = Workbench._process

                def process(work, task, scope):
                    answer = original(work, task, scope)
                    if work is server.workbench and task == key:
                        ready.set()
                        if not release.wait(5):
                            raise AssertionError("control didn't release computation")
                    return answer

                with (patch.object(Workbench, "_process", process) if held_read else nullcontext(),
                      trace.observe(),
                      patch("evidence.browser.workbench_lifecycle_trace.print", create=True) as late_log):
                    fixture.request(port, path + "/start", {})
                    if held_read:
                        try:
                            self.assertTrue(ready.wait(3))
                            with closing(sqlite3.connect(server.workbench.db_path.as_uri() + "?mode=ro",
                                                         uri=True, isolation_level=None)) as reader:
                                self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("delete",))
                                reader.execute("BEGIN")
                                self.assertEqual(reader.execute("SELECT outcome FROM workbench_tasks WHERE id=?",
                                                               (key,)).fetchone(), ("running",))
                                release.set()
                                # The observer must show an actual unconfirmed
                                # access while the independent snapshot is held.
                                end = monotonic() + 1
                                while monotonic() < end:
                                    with trace._guard:
                                        if trace._attempts["none"]:
                                            break
                                    sleep(.005)
                                else:
                                    self.fail("real shared reader didn't exercise unconfirmed access")
                                # Deliberately mark the diagnostic as sampled,
                                # not a claim that the five-second test failed.
                                trace.snapshot(failed=True)
                                reader.rollback()
                        finally:
                            release.set()
                    task = fixture.outcome(port, key, "complete")
                    self.assertEqual([entry["filename"] for entry in task["files"]], ["receipt.txt"])
                    before = fixture.request(port, "/api/tasks/" + other)
                    self.assertEqual((before["batch_id"], before["state"], before["files"]), (other, "collecting", []))
                    # A concurrent final GET can beat the wrapper's last note.
                    # Wait only for the already-completing observer, not another
                    # request, worker retry or relaxed task completion deadline.
                    end = monotonic() + .5
                    while "settle-confirmed=" not in trace.snapshot() and monotonic() < end:
                        sleep(.005)
                    snapshot = trace.snapshot()
                    self.assertIn("claim-return=", snapshot)
                    self.assertIn("process-return=", snapshot)
                    self.assertIn("settle-confirmed=", snapshot)
                    self.assertIn("'true': 1", snapshot)
                    self.assertNotIn(key, snapshot)
                    self.assertNotIn(other, snapshot)
                    self.assertNotIn(title, snapshot)
                    self.assertNotIn(body.decode(), snapshot)
                    self.assertNotIn(temp, snapshot)
                    if held_read:
                        self.assertGreater(trace._attempts["none"], 0)
                        late_log.assert_called_once()
                        message = late_log.call_args.args[0]
                        self.assertIn("settle-confirmed=", message)
                        self.assertNotIn(key, message)
                        self.assertNotIn(title, message)
                    else:
                        self.assertEqual(trace._attempts["none"], 0)
                        late_log.assert_not_called()
                    print(("control held genuine reader: " if held_read else "ordinary 17-byte task: ") + snapshot,
                          flush=True)

    def test_actual_single_attachment_worker_phases(self):
        self.exercise()

    def test_real_shared_reader_distinguishes_unconfirmed_access_from_terminal_success(self):
        self.exercise(held_read=True)
