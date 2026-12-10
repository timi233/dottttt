"""Change-triggered local task notices: exercise the actual loopback HTTP entry points."""
import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import sqlite3
import tempfile
import threading
import time
import unittest

from server import serve


@contextmanager
def running_service(db, **options):
    ready = Queue()
    worker = threading.Thread(target=serve, args=(db, 0), kwargs={
        **options, "on_ready": ready.put,
    }, daemon=True)
    worker.start()
    server = ready.get(timeout=10)
    try:
        yield server.server_port
    finally:
        server.shutdown()
        worker.join(timeout=10)
        if worker.is_alive():
            raise AssertionError("Local service did not shut down")


@contextmanager
def failing_model():
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        finally:
            server.shutdown()
            worker.join(timeout=5)


class TaskAlertsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "assistant.db"

    def request(self, port, path, payload=None, expected=200):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST" if payload is not None else "GET", path,
                               None if payload is None else json.dumps(payload).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            data = json.loads(response.read())
            self.assertEqual(expected, response.status, data)
            return data
        finally:
            connection.close()

    def new_task(self, port, label="核对合成资料", expected=1):
        return self.request(port, "/api/tasks", {"instruction": label, "expected": expected}, 201)["batch_id"]

    def upload(self, port, key, n=1):
        return self.request(port, f"/api/tasks/{key}/files", {
            "event_id": f"event-{n}", "filename": f"fixture-{n}.txt",
            "data": base64.b64encode(f"synthetic {n}\n".encode()).decode(),
        })

    def outcome(self, port, key, code):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            row = self.request(port, "/api/tasks/" + key)
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], code)
                return row
            time.sleep(.02)
        self.fail("Task did not finish in five seconds")

    def alerts(self, port):
        return self.request(port, "/api/assistant")["alerts"]

    def test_result_once_only_after_last_attachment_and_dismissal_persists(self):
        with running_service(self.db) as port:
            key = self.new_task(port, expected=2)
            self.upload(port, key)
            self.assertEqual(self.alerts(port), [])
            self.upload(port, key, n=2)
            self.assertEqual(len(self.outcome(port, key, "complete")["result"]["files"]), 2)
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], key)
            self.assertEqual(alert["outcome"], "complete")
            self.assertIn("核对合成资料", alert["text"])
            self.upload(port, key, n=2)
            self.assertEqual(self.alerts(port), [alert])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])
            self.request(port, "/api/assistant/alerts", {"id": alert["id"], "dismiss": True})
            self.assertEqual(self.alerts(port), [])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [])
            self.outcome(port, key, "complete")

    def test_failed_model_notifies_once_without_claiming_success_or_exposing_details(self):
        with failing_model() as model_url, running_service(self.db, model="fixture", model_url=model_url) as port:
            key = self.new_task(port)
            self.upload(port, key)
            self.assertIsNone(self.outcome(port, key, "failed")["result"])
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], key)
            self.assertEqual(alert["outcome"], "failed")
            self.assertIn("任务未完成", alert["text"])
            self.assertNotIn("fixture-1.txt", alert["text"])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])

    def test_legacy_terminal_rows_are_not_backfilled_but_interruption_is_not_lost(self):
        with running_service(self.db) as port:
            legacy = self.new_task(port, "历史任务")
            current = self.new_task(port, "曾被中断")
        # Migration fixture: the old database had not installed the trigger.
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("DROP TRIGGER workbench_terminal_alert")
            connection.execute("UPDATE workbench_tasks SET outcome='complete' WHERE id=?", (legacy,))
            connection.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (current,))
        with running_service(self.db) as port:
            self.outcome(port, current, "failed")
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], current)
            self.assertEqual(alert["outcome"], "failed")
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])

    def test_rolling_back_terminal_transition_rolls_back_the_alert(self):
        with running_service(self.db) as port:
            key = self.new_task(port, "事务回滚夹具")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (key,))
            connection.commit()
            connection.execute("UPDATE workbench_tasks SET outcome='complete' WHERE id=?", (key,))
            self.assertEqual(connection.execute(
                "SELECT outcome FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchone(), ("complete",))
            connection.rollback()
            self.assertIsNone(connection.execute(
                "SELECT id FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchone())
            self.assertEqual(connection.execute(
                "SELECT outcome FROM workbench_tasks WHERE id=?", (key,)).fetchone(), ("running",))
