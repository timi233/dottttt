"""A disconnected local HTTP client cannot get a second status or redo a write."""
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from unittest import TestCase
from unittest.mock import patch

from server import Handler, Workbench
from test_task_alerts import running_httpd


class ClosedPeerReceiptTests(TestCase):
    def test_committed_task_survives_lost_body_without_a_second_status(self):
        for closed in (ConnectionAbortedError, BrokenPipeError):
            with self.subTest(closed=closed.__name__), TemporaryDirectory() as scratch:
                statuses = []
                original = Handler.send_response
                real_headers = Handler.end_headers

                def record(handler, code, message=None):
                    if handler.command == "POST" and handler.path == "/api/tasks":
                        statuses.append(code)
                    original(handler, code, message)

                def close_after_headers(handler):
                    real_headers(handler)
                    if handler.command == "POST" and handler.path == "/api/tasks":
                        def closed_write(_body):
                            raise closed("synthetic peer ended before the receipt body")
                        handler.wfile.write = closed_write

                with running_httpd(Path(scratch) / "synthetic.sqlite") as service:
                    with patch.object(Handler, "send_response", record), patch.object(
                            Handler, "end_headers", close_after_headers):
                        client = HTTPConnection("127.0.0.1", service.server_port, timeout=4)
                        try:
                            body = json.dumps({"instruction": "exact synthetic task", "expected": None})
                            client.request("POST", "/api/tasks", body, {"Content-Type": "application/json"})
                            receipt = client.getresponse()
                            self.assertEqual(receipt.status, 201)
                            with self.assertRaises(HTTPException):
                                receipt.read()
                        finally:
                            client.close()
                    self.assertEqual(statuses, [201])
                    tasks = service.workbench.tasks()["tasks"]
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(service.workbench.status(tasks[0]["batch_id"])["state"], "collecting")

    def test_sql_failure_before_payload_still_reports_local_error(self):
        import sqlite3

        with TemporaryDirectory() as scratch:
            with running_httpd(Path(scratch) / "synthetic.sqlite") as service, patch.object(
                    Workbench, "new", side_effect=sqlite3.OperationalError("synthetic db failure")):
                client = HTTPConnection("127.0.0.1", service.server_port, timeout=4)
                try:
                    body = json.dumps({"instruction": "exact synthetic task", "expected": None})
                    client.request("POST", "/api/tasks", body, {"Content-Type": "application/json"})
                    receipt = client.getresponse()
                    self.assertEqual(receipt.status, 500)
                    self.assertIn("本地服务暂不可用", json.loads(receipt.read())["error"])
                finally:
                    client.close()
