"""Exact chat upload manifest on the real desktop HTTP boundary, not a model test."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import test_chat_task_links as links
from test_task_alerts import running_service


class InlineAttachmentManifest(TestCase):
    def test_exact_order_no_replace_and_restart(self):
        f = links.ChatTaskLinkTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        rid = uuid4().hex
        files = [("同名.txt", f"负责人：{value}\n".encode()) for value in ("花", "草", "树")]
        manifest = [{"filename": name, "sha256": sha256(data).hexdigest()} for name, data in files]
        intent = {"request_id": rid, "instruction": "每份附件的负责人是谁？", "expected": 3, "files": manifest}

        def register(port, thread):
            return f.request(port, f"/api/assistant/threads/{thread}/attachment-batches", intent, f.same_origin(port))

        def send(port, i, *, change=None):
            body = {"event_id": f"{rid}:{i}", "filename": files[i][0], "data": b64encode(files[i][1]).decode()}
            body.update(change or {})
            return f.request(port, route + "/files", body, f.same_origin(port))

        with patch("server.ask_model", side_effect=AssertionError("no model allowed")) as model:
            with running_service(f.db) as port:
                owner, other = f.thread(port, "两条同名会话"), f.thread(port, "两条同名会话")
                code, receipt = register(port, owner)
                self.assertEqual(code, 201, receipt)
                batch = receipt["batch_id"]
                route = f"/api/tasks/{batch}"
                before = f.request(port, route)
                self.assertIs(before[1]["inline_collecting"], True)
                self.assertNotIn("manifest", before[1])
                self.assertEqual(send(port, 0, change={"event_id": "different"})[0], 400)
                self.assertEqual(send(port, 0, change={"data": b64encode(b"another source").decode()})[0], 409)
                self.assertEqual(send(port, 0, change={"filename": "another.txt"})[0], 409)
                self.assertEqual(send(port, 2)[0], 409)
                self.assertEqual(f.request(port, route), before)
                self.assertEqual(send(port, 0)[1]["ready"], 1)
                self.assertEqual(send(port, 0)[1]["ready"], 1)
                self.assertEqual(f.links(port, other), (200, {"tasks": []}))

            with running_service(f.db) as port:
                code, retry = register(port, owner)
                self.assertEqual((code, retry), (200, receipt))
                self.assertEqual(send(port, 0)[1]["ready"], 1)
                self.assertEqual(send(port, 1)[1]["ready"], 2)
                self.assertEqual(send(port, 2)[1]["ready"], 3)
                result = f.fixture.outcome(port, batch, "complete")
                current = f.request(port, route)[1]
                self.assertEqual(current["result"]["files"], manifest)
                self.assertNotIn("inline_collecting", current)
                self.assertEqual(send(port, 2)[1]["ready"], 3)
                self.assertEqual(f.request(port, route)[1], current)
                self.assertEqual(f.links(port, owner)[1]["tasks"],
                                 [{"task_id": batch, "state": "complete", "inline": True}])
                self.assertEqual(f.links(port, other), (200, {"tasks": []}))
                self.assertEqual(len(f.fixture.alerts(port)), 1)
                for word in ("花", "草", "树"):
                    self.assertIn(word, current["result"]["text"])
                self.assertIsNotNone(result)
        model.assert_not_called()
