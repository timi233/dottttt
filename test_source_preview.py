"""Explicit source preview through the real loopback Workbench."""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from test_task_alerts import running_service


class SourcePreviewTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.db = Path(work.name) / "synthetic.sqlite"

    def request(self, port, path, body=None, *, headers=None, status=200):
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
            client.request("GET" if body is None else "POST", path,
                           None if body is None else json.dumps(body).encode(),
                           {"Content-Type": "application/json", **(headers or {})})
            response = client.getresponse()
            data = json.loads(response.read())
            self.assertEqual(status, response.status, data)
            return data, response.headers

    def create(self, port, expected=1):
        return self.request(port, "/api/tasks", {"instruction": "synthetic local review",
                                                "expected": expected}, status=201)[0]["batch_id"]

    def upload(self, port, key, raw, index=0, name="同名.txt"):
        self.request(port, f"/api/tasks/{key}/files", {
            "filename": name, "event_id": f"private-event-{index}",
            "data": base64.b64encode(raw).decode(),
        })

    def terminal(self, port, key, state="complete"):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            row = self.request(port, f"/api/tasks/{key}")[0]
            if row["state"] in ("complete", "failed"):
                self.assertEqual(state, row["state"], row)
                return
            time.sleep(.02)
        self.fail("synthetic task did not reach terminal state")

    def preview(self, port, key, index=0, *, status=200):
        return self.request(port, f"/api/tasks/{key}/sources/{index}", {},
                            headers={"Origin": f"http://127.0.0.1:{port}",
                                     "Sec-Fetch-Site": "same-origin"}, status=status)

    def test_completed_task_index_order_empty_text_and_no_extra_metadata(self):
        first = "合成原文\r\n<img src='https://fixture.invalid/x'>\n"
        with running_service(self.db) as port:
            key = self.create(port, 2)
            other = self.create(port)
            self.upload(port, key, first.encode(), 0)
            self.preview(port, key, status=409)
            self.upload(port, key, b"", 1)  # same basename, different source index
            self.upload(port, other, b"other selected task")
            self.terminal(port, key)
            self.terminal(port, other)
            data, headers = self.preview(port, key)
            self.assertEqual({"text": first}, data)
            self.assertEqual("no-store", headers["Cache-Control"])
            self.assertEqual("application/json; charset=utf-8", headers["Content-Type"])
            self.assertEqual("nosniff", headers["X-Content-Type-Options"])
            self.assertEqual("no-referrer", headers["Referrer-Policy"])
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            self.assertEqual({"text": ""}, self.preview(port, key, 1)[0])
            self.assertEqual({"text": "other selected task"}, self.preview(port, other)[0])
            for index in (2, 32, "00", "-1", "x", "0%2f"):
                self.preview(port, key, index, status=404)
            self.preview(port, "0" * 32, status=404)
        with running_service(self.db) as port:
            self.assertEqual({"text": first}, self.preview(port, key)[0])

    def test_mandatory_origin_strict_fetch_metadata_and_post_only(self):
        with running_service(self.db) as port:
            key = self.create(port)
            self.upload(port, key, b"private synthetic original")
            self.terminal(port, key)
            origin = f"http://127.0.0.1:{port}"
            path = f"/api/tasks/{key}/sources/0"
            for headers in ({}, {"Origin": "null"}, {"Origin": "https://fixture.invalid"},
                            {"Origin": f"http://localhost:{port}"},
                            {"Origin": origin, "Sec-Fetch-Site": "none"},
                            {"Origin": origin, "Sec-Fetch-Site": "same-site"},
                            {"Origin": origin, "Sec-Fetch-Site": "cross-site"},
                            {"Origin": origin, "Host": "fixture.invalid"}):
                self.assertEqual({"error"}, set(self.request(port, path, {}, headers=headers, status=403)[0]))
            self.request(port, path, headers={"Origin": origin}, status=404)
            self.request(port, path, {"path": "not used"}, headers={"Origin": origin}, status=400)

    def test_failed_task_refuses_preview(self):
        # The saved upload is intact; inject changed bytes only at the real
        # worker's read so the deterministic integrity check fails the task.
        # The source-preview route could read the original, but must refuse
        # to do so because there is no completed, checked task result.
        with patch("inbox.Inbox.read_bytes", return_value=b"changed synthetic read"), \
                running_service(self.db, model="synthetic") as port:
            key = self.create(port)
            self.upload(port, key, b"synthetic, not returned")
            self.terminal(port, key, "failed")
            row = self.request(port, f"/api/tasks/{key}")[0]
            self.assertIn("附件完整性检查未通过", row["error"])
            self.assertIsNone(row["result"])
            self.preview(port, key, status=409)

    def test_mismatch_invalid_utf8_scope_and_oversize_fail_closed(self):
        raw = b"original fixture"
        with running_service(self.db) as port:
            key = self.create(port)
            self.upload(port, key, raw)
            self.terminal(port, key)
            with closing(sqlite3.connect(self.db)) as db:
                filename, scope, outcome = db.execute("""
                    SELECT f.filename,f.scope,w.result FROM files f
                    JOIN workbench_tasks w ON w.id=f.batch_id WHERE w.id=?
                """, (key,)).fetchone()
                # Original digest preserved; different bytes never display.
                for changed in (b"changed fixture", b"x" * (256 * 1024 + 1)):
                    with db:
                        db.execute("UPDATE files SET content=? WHERE batch_id=?", (changed, key))
                    self.preview(port, key, status=409)
                # Even matching digests are insufficient if no valid UTF-8.
                result = json.loads(outcome)
                invalid = b"\xff"
                invalid_sha = sha256(invalid).hexdigest()
                result["files"][0]["sha256"] = invalid_sha
                with db:
                    db.execute("UPDATE files SET content=?,digest=? WHERE batch_id=?", (invalid, invalid_sha, key))
                    db.execute("UPDATE workbench_tasks SET result=? WHERE id=?", (json.dumps(result), key))
                self.preview(port, key, status=409)
                with db:
                    db.execute("UPDATE files SET content=?,digest=?,filename=? WHERE batch_id=?",
                               (raw, sha256(raw).hexdigest(), "not in manifest.txt", key))
                    db.execute("UPDATE workbench_tasks SET result=? WHERE id=?", (outcome, key))
                self.preview(port, key, status=409)
                with db:
                    db.execute("UPDATE files SET filename=?,scope=? WHERE batch_id=?",
                               (filename, scope + "-other", key))
                self.preview(port, key, status=409)
                with db:
                    db.execute("UPDATE files SET scope=? WHERE batch_id=?", (scope, key))
                self.assertEqual({"text": raw.decode()}, self.preview(port, key)[0])


if __name__ == "__main__":
    unittest.main()
