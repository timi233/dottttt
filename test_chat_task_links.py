"""Real loopback checks for explicit, immutable and thread-scoped attachment links."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
import unittest

from feishu_intake import FeishuIntake
from test_feishu_bridge import ROUTE, fetch_fixture, message, service
import test_task_alerts
from test_task_alerts import running_service


UNKNOWN = "00000000000000000000000000000000"


class ChatTaskLinkTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "workbench.sqlite"
        self.fixture = test_task_alerts.TaskAlertsTests()

    def request(self, port, path, payload=None, headers=None):
        method = "GET" if payload is None else "POST"
        body = None if payload is None else json.dumps(payload)
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request(method, path, body, {"Content-Type": "application/json", **(headers or {})})
            res = conn.getresponse()
            response = json.loads(res.read())
            self.assertEqual("no-store", res.getheader("Cache-Control"))
            return res.status, response

    def thread(self, port, name):
        status, row = self.request(port, "/api/assistant/threads", {"title": name})
        self.assertEqual(200, status)
        return row["id"]

    def links(self, port, thread):
        return self.request(port, f"/api/assistant/threads/{thread}/task-links")

    def link(self, port, thread, task, headers=None):
        return self.request(port, f"/api/assistant/threads/{thread}/task-links", {"task_id": task},
                            self.same_origin(port) if headers is None else headers)

    @staticmethod
    def same_origin(port):
        return {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}

    def test_explicit_link_is_scoped_idempotent_and_survives_restart(self):
        with running_service(self.db) as port:
            a, b = self.thread(port, "同名合成会话"), self.thread(port, "同名合成会话")
            key = self.fixture.new_task(port)
            old = self.fixture.new_task(port, label="历史但未明确关联")
            self.fixture.upload(port, old)
            self.fixture.outcome(port, old, "complete")
            self.assertEqual((200, {"tasks": []}), self.links(port, a))
            self.assertEqual((200, {"tasks": []}), self.links(port, b))
            self.assertEqual(404, self.links(port, UNKNOWN)[0])
            self.assertEqual(404, self.link(port, UNKNOWN, key)[0])
            self.assertEqual(404, self.link(port, a, UNKNOWN)[0])
            self.assertEqual(400, self.link(port, a, "wrong-id")[0])
            self.assertEqual((200, {"task_id": key}), self.link(port, a, key))
            self.assertEqual((200, {"task_id": key}), self.link(port, a, key))
            collecting = {"tasks": [{"task_id": key, "state": "collecting"}]}
            self.assertEqual((200, collecting), self.links(port, a))
            self.assertEqual(409, self.link(port, b, key)[0])
            self.assertEqual((200, {"tasks": []}), self.links(port, b))
            self.fixture.upload(port, key)
            self.fixture.outcome(port, key, "complete")
            finished = {"tasks": [{"task_id": key, "state": "complete"}]}
            self.assertEqual((200, finished), self.links(port, a))
            self.assertEqual(2, len(self.fixture.alerts(port)))
        with running_service(self.db) as port:
            self.assertEqual((200, finished), self.links(port, a))
            self.assertEqual((200, {"tasks": []}), self.links(port, b))
            self.assertEqual(409, self.link(port, b, key)[0])
            self.assertEqual((200, {"task_id": key}), self.link(port, a, key))
            self.assertEqual(2, len(self.fixture.alerts(port)))

    def test_explicit_link_reads_task_identity_not_saved_result_or_remote_scope(self):
        with test_task_alerts.running_httpd(self.db) as app:
            port, wb = app.server_port, app.workbench
            thread = self.thread(port, "Synthetic owner")
            key = self.fixture.new_task(port)
            link, reads = wb.link_chat_task, set()

            def observe(action, table, column, database, trigger):
                if action == sqlite3.SQLITE_READ and table in ("workbench_tasks", "workbench_feishu_jobs"):
                    reads.add((table, column))
                return sqlite3.SQLITE_OK

            def observed(*args):
                # Only the exact real link POST, never the queue worker's reads.
                with wb.lock:
                    wb.db.set_authorizer(observe)
                    try:
                        return link(*args)
                    finally:
                        wb.db.set_authorizer(None)

            with patch.object(wb, "link_chat_task", observed):
                self.assertEqual((200, {"task_id": key}), self.link(port, thread, key))
            self.assertEqual({("workbench_tasks", "id"), ("workbench_feishu_jobs", "id")}, reads)
            self.assertEqual((200, {"tasks": [{"task_id": key, "state": "collecting"}]}),
                             self.links(port, thread))

    def test_explicit_same_origin_and_exact_payload_required_before_link(self):
        with running_service(self.db) as port:
            a = self.thread(port, "合成会话")
            key = self.fixture.new_task(port)
            for headers in (
                {},
                {"Sec-Fetch-Site": "same-origin"},
                {"Origin": "https://fixture.invalid", "Sec-Fetch-Site": "same-origin"},
                {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-site"},
                {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "cross-site"},
            ):
                with self.subTest(headers=headers):
                    self.assertEqual(403, self.link(port, a, key, headers)[0])
            self.assertEqual(400, self.request(port, f"/api/assistant/threads/{a}/task-links",
                                               {"task_id": key, "extra": True}, self.same_origin(port))[0])
            self.assertEqual((200, {"tasks": []}), self.links(port, a))
            self.assertEqual(200, self.link(port, a, key)[0])

    def test_concurrent_conflicting_links_do_not_move_task(self):
        with running_service(self.db) as port:
            a, b = self.thread(port, "甲"), self.thread(port, "乙")
            key = self.fixture.new_task(port)
            barrier = Barrier(2)
            def bind(thread):
                barrier.wait(5)
                return thread, self.link(port, thread, key)[0]
            with ThreadPoolExecutor(max_workers=2) as pool:
                result = dict(pool.map(bind, (a, b)))
            self.assertCountEqual([200, 409], list(result.values()))
            for thread, status in result.items():
                tasks = [{"task_id": key, "state": "collecting"}] if status == 200 else []
                self.assertEqual((200, {"tasks": tasks}), self.links(port, thread))

    def test_registered_feishu_task_remains_unbound(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            port = httpd.server_port
            owner = self.thread(port, "本机合成会话")
            key = intake.submit_authenticated(message(0, count=1))["batch_id"]
            intake.submit_authenticated(message(1, anchor=0))
            self.assertEqual([key], wb.register_feishu_jobs(intake))
            self.assertEqual("feishu", self.fixture.outcome(port, key, "complete")["source"])
            self.assertEqual(403, self.link(port, owner, key)[0])
            self.assertEqual((200, {"tasks": []}), self.links(port, owner))
