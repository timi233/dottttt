"""Control checks for the keyboard test's scoped synthetic wire fault."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from evidence.browser.mismatched_upload_wire import mismatched_upload_wire
from test_proposal_http import request
import test_task_alerts as fixtures


class MismatchedUploadWire(TestCase):
    def test_original_post_writes_real_digest_only_its_reply_changes(self):
        with TemporaryDirectory() as folder, fixtures.running_httpd(Path(folder) / "fixture.db") as svc:
            port = svc.server_port
            def start():
                code, task = request(port, "/api/tasks", {"instruction": "same label", "expected": None})
                self.assertEqual(code, 201)
                return task["batch_id"]
            a, b = start(), start()
            data = b"real synthetic original"
            digest = sha256(data).hexdigest()
            upload = {"filename": "trial.txt", "event_id": "synthetic-upload", "data": b64encode(data).decode()}
            url = lambda key: "/api/tasks/" + key
            with mismatched_upload_wire(svc, a, digest) as (_, phases):
                # Wrong leaf, invalid body, valid original POST, ordinary detail GET.
                self.assertEqual(request(port, url(b) + "/files", upload)[1]["files"][0]["sha256"], digest)
                self.assertEqual(request(port, url(a) + "/files", {})[0], 400)
                self.assertNotIn("exact-receipt-altered", phases)
                code, changed = request(port, url(a) + "/files", upload)
                self.assertEqual(code, 200)
                self.assertEqual(changed["files"][0]["sha256"], "0" * 64)
                row = request(port, url(a))[1]
                self.assertEqual(row["files"][0]["sha256"], digest)
                self.assertEqual(row["ready"], 1)
                self.assertEqual(changed, {**row, "files": [{**row["files"][0], "sha256": "0" * 64}]})
                self.assertEqual(phases.count("server-post"), 2)
                self.assertEqual(phases.count("exact-receipt-altered"), 1)
