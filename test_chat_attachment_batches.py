"""Atomic chat attachment registration and upload over real private loopback."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from test_task_alerts import running_service


DOCS = tuple((name, value.encode()) for name, value in (
    ("同名.txt", "负责人：松云\r\n"), ("同名.txt", "状态：通过\n负责人：松云"),
    ("第三份.log", "负责人：松云\n编号：340"),
))
INSTRUCTION = " 这三份附件的负责人都是谁？ "
MISSING = "0" * 32


class ChatAttachmentBatchTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "workbench.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))

    def call(self, port, path, body=None, *, origin=True, extra_headers=None):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{port}"
            headers["Sec-Fetch-Site"] = "same-origin"
        if extra_headers:
            headers.update(extra_headers)
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET" if body is None else "POST", path,
                         json.dumps(body).encode() if isinstance(body, dict) else body, headers)
            res = conn.getresponse()
            raw = res.read()
            value = json.loads(raw) if res.headers["Content-Type"].startswith("application/json") else raw
            self.assertEqual(res.headers["Cache-Control"], "no-store")
            return res.status, value

    def thread(self, port):
        code, row = self.call(port, "/api/assistant/threads", {"title": "同名会话"})
        self.assertEqual(code, 200, row)
        return row["id"]

    def links(self, port, thread):
        code, row = self.call(port, f"/api/assistant/threads/{thread}/task-links")
        self.assertEqual(code, 200, row)
        return row["tasks"]

    @staticmethod
    def request(request_id="f" * 32):
        return {"request_id": request_id, "instruction": INSTRUCTION, "expected": len(DOCS),
                "files": [{"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw in DOCS]}

    def create(self, port, thread, body=None, **kwargs):
        return self.call(port, f"/api/assistant/threads/{thread}/attachment-batches",
                         self.request() if body is None else body, **kwargs)

    @staticmethod
    def upload(i, request_id="f" * 32):
        name, raw = DOCS[i]
        return {"event_id": f"{request_id}:{i}", "filename": name, "data": b64encode(raw).decode()}

    def counts(self):
        tables = ("batches", "workbench_tasks", "workbench_chat_task_links", "workbench_chat_batch_requests",
                  "files", "outbox", "assistant_task_alerts", "native_attachment_reservations")
        with closing(sqlite3.connect(self.db)) as db:
            return [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables]

    def finish(self, port, task):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            status, row = self.call(port, task)
            self.assertEqual(status, 200, row)
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], "complete", row)
                return row
            sleep(.02)
        self.fail("task did not settle")

    def test_distinct_workspace_scope_replay_restart_and_ordered_manifest(self):
        with running_service(self.db, model="synthetic") as port:
            a, b = self.thread(port), self.thread(port)
            self.assertTrue(self.call(port, "/api/assistant")[1]["inline_attachments_enabled"])
            status, created = self.create(port, a)
            self.assertEqual(status, 201, created)
            task = created["batch_id"]
            self.assertEqual(created, {"batch_id": task, "thread_id": a, "request_id": "f" * 32})
            with closing(sqlite3.connect(self.db)) as db:
                owner, scope = db.execute("""SELECT w.thread,b.scope FROM workbench_tasks w
                                 JOIN batches b ON b.id=w.id WHERE w.id=?""", (task,)).fetchone()
            self.assertNotIn(owner, (a, b))
            self.assertEqual(json.loads(scope), ["web", "local", "workspace", owner, "owner"])
            path = "/api/tasks/" + task
            self.assertEqual(self.links(port, a), [{"task_id": task, "state": "collecting", "inline": True}])
            self.assertEqual(self.links(port, b), [])
            self.assertEqual(self.create(port, a), (200, created))
            self.assertEqual(self.create(port, b)[0], 409)
            self.assertEqual(self.call(port, path)[1]["instruction"], INSTRUCTION)
            self.assertEqual(self.counts(), [1, 1, 1, 1, 0, 0, 0, 0])
            self.assertEqual(self.call(port, path + "/files", self.upload(0))[1]["ready"], 1)
        with running_service(self.db, model="synthetic") as port:
            self.assertEqual(self.create(port, a), (200, created))
            self.assertEqual(self.call(port, path + "/files", self.upload(0))[1]["ready"], 1)
            for i in (1, 2):
                self.assertEqual(self.call(port, path + "/files", self.upload(i))[0], 200)
            result = self.finish(port, path)["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(result["files"], self.request()["files"])
            self.assertIn("负责人：松云", result["text"])
            self.assertEqual(self.call(port, path + "/files", self.upload(2))[1]["result"], result)
            self.assertEqual(self.counts(), [1, 1, 1, 1, 3, 1, 1, 0])
            document = self.call(port, path + "/result.md")[1]
        with running_service(self.db) as port:
            self.assertEqual(self.create(port, a), (200, created))
            self.assertEqual(self.links(port, a), [{"task_id": task, "state": "complete", "inline": True}])
            self.assertEqual(self.links(port, b), [])
            self.assertEqual(self.call(port, path + "/result.md"), (200, document))
        self.model.assert_not_called()

    def test_bad_origins_shape_thread_and_duplicate_keys_do_not_allocate(self):
        with running_service(self.db) as port:
            a = self.thread(port)
            endpoint = f"/api/assistant/threads/{a}/attachment-batches"
            self.assertEqual(self.call(port, endpoint)[0], 404)
            self.assertEqual(self.create(port, a, origin=False)[0], 403)
            self.assertEqual(self.create(port, a, extra_headers={"Origin": "null"})[0], 403)
            self.assertEqual(self.create(port, a, extra_headers={"Sec-Fetch-Site": "same-site"})[0], 403)
            self.assertEqual(self.create(port, MISSING)[0], 404)
            good = self.request()
            for payload in (
                good | {"request_id": "F" * 32}, good | {"instruction": " "}, good | {"instruction": "x" * 8193},
                good | {"expected": True}, good | {"expected": 9}, good | {"expected": 2},
                good | {"files": []}, good | {"files": {}}, good | {"unexpected": 1},
                good | {"files": [dict(good["files"][0], filename="not-supported.bin"), *good["files"][1:]]},
                good | {"files": [dict(good["files"][0], sha256="x" * 64), *good["files"][1:]]},
                good | {"files": [dict(good["files"][0], size=2), *good["files"][1:]]},
                {key: value for key, value in good.items() if key != "files"},
                ('{"request_id":"' + "e" * 32 + '",' + json.dumps(good)[1:]).encode(),
                json.dumps(good).replace('"sha256":', '"sha256":"ignored", "sha256":', 1).encode(),
            ):
                with self.subTest(kind=type(payload).__name__, schema=list(payload) if isinstance(payload, dict) else None):
                    self.assertEqual(self.create(port, a, payload)[0], 400)
            self.assertEqual(self.links(port, a), [])
            self.assertEqual(self.counts(), [0] * 8)

    def test_immutable_binding_and_order_are_checked_before_an_upload_is_written(self):
        with running_service(self.db) as port:
            a = self.thread(port)
            _, created = self.create(port, a)
            path = "/api/tasks/" + created["batch_id"]
            good = self.request()
            for changed in (good | {"instruction": INSTRUCTION.rstrip()},
                            good | {"files": list(reversed(good["files"]))},
                            good | {"expected": 2, "files": good["files"][:2]}):
                self.assertEqual(self.create(port, a, changed)[0], 409)
            self.assertEqual(self.call(port, path + "/start", {})[0], 400)
            self.assertEqual(self.call(port, path + "/files", self.upload(0, "e" * 32))[0], 400)
            for payload in (self.upload(1),
                            self.upload(0) | {"data": b64encode(b"different").decode()},
                            self.upload(0) | {"filename": "other.txt"}):
                self.assertEqual(self.call(port, path + "/files", payload)[0], 409)
            self.assertEqual(self.counts(), [1, 1, 1, 1, 0, 0, 0, 0])
            self.assertEqual(self.call(port, path + "/files", self.upload(0))[1]["ready"], 1)
            self.assertEqual(self.call(port, path + "/files", self.upload(0))[1]["ready"], 1)
            self.assertEqual(self.call(port, path + "/files", self.upload(2))[0], 409)
            self.assertEqual(self.counts(), [1, 1, 1, 1, 1, 0, 0, 0])

    def test_insert_failure_at_last_write_rolls_back_every_record(self):
        with running_service(self.db) as port:
            thread = self.thread(port)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("""CREATE TRIGGER fixture_batch_abort BEFORE INSERT ON workbench_chat_batch_requests
                          BEGIN SELECT RAISE(ABORT, 'synthetic receipt failure'); END""")
            self.assertEqual(self.create(port, thread)[0], 500)
            self.assertEqual(self.counts(), [0] * 8)
            self.assertEqual(self.links(port, thread), [])
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("DROP TRIGGER fixture_batch_abort")
            self.assertEqual(self.create(port, thread)[0], 201)
            self.assertEqual(self.counts(), [1, 1, 1, 1, 0, 0, 0, 0])

    def test_concurrent_retries_allocate_once_and_legacy_link_wire_is_unchanged(self):
        with running_service(self.db) as port:
            a, b = self.thread(port), self.thread(port)
            barrier = Barrier(4)

            def create(_):
                barrier.wait(5)
                return self.create(port, a)

            with ThreadPoolExecutor(max_workers=4) as pool:
                replies = list(pool.map(create, range(4)))
            self.assertCountEqual([code for code, _ in replies], [201, 200, 200, 200])
            self.assertTrue(all(row == replies[0][1] for _, row in replies))
            self.assertEqual(self.counts(), [1, 1, 1, 1, 0, 0, 0, 0])
            barrier = Barrier(2)

            def race(thread):
                barrier.wait(5)
                return self.create(port, thread, self.request("9" * 32))

            with ThreadPoolExecutor(max_workers=2) as pool:
                views = list(pool.map(race, (a, b)))
            self.assertCountEqual([code for code, _ in views], [201, 409])
            self.assertEqual(self.counts(), [2, 2, 2, 2, 0, 0, 0, 0])

            code, old = self.call(port, "/api/tasks", {"instruction": "旧任务", "expected": 2})
            self.assertEqual(code, 201, old)
            self.assertEqual(self.call(port, f"/api/assistant/threads/{a}/task-links",
                                       {"task_id": old["batch_id"]})[0], 200)
            self.assertEqual(self.links(port, a)[0], {"task_id": old["batch_id"], "state": "collecting"})
