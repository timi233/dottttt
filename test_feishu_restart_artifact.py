"""Synthetic receive-only pilot: a partial batch survives restart into one local artifact."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import unittest

import test_feishu_pilot as existing
from result_export import OFFLINE_ATTACHMENT_LABEL
from test_feishu_live import ENV, TOKEN, envelope, typed


@unittest.skipUnless(existing.httpx, "optional HTTPX not installed")
class FeishuRestartArtifactTests(existing.PilotFixture):
    # Reuse the isolated app entry point with its fake SDK and MockTransport.
    # Do not inherit the old TestCase or rerun its scenarios on discovery.
    wait_until = existing.PilotFlowTests.wait_until
    launch = existing.PilotFlowTests.launch
    alert = existing.PilotFlowTests.alert

    def wire(self, port, path, data=None, expected=200):
        with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as connection:
            headers = {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            connection.request("GET" if data is None else "POST", path,
                               None if data is None else json.dumps(data).encode(), headers)
            reply = connection.getresponse()
            received = reply.read()
            self.assertEqual(expected, reply.status)
            if reply.getheader("Content-Type") == "text/markdown; charset=utf-8":
                self.assertEqual("attachment; filename=workbench-result.md",
                                 reply.getheader("Content-Disposition"))
                self.assertEqual("no-store", reply.getheader("Cache-Control"))
                return received
            return json.loads(received)

    request = wire

    @staticmethod
    def file_event(name, **options):
        incoming = envelope(name, kind="file", **options)
        incoming["event"]["message"]["parent_id"] = "om_start"
        return typed(incoming)

    def test_partial_cli_restart_opens_one_exact_private_local_result(self):
        seen = []
        expected_names = ["one", "two", "three"]
        expected_bytes = [f"synthetic resource {n}\n".encode() for n in expected_names]
        manifest = [{"filename": f"{name}.txt", "sha256": sha256(raw).hexdigest()}
                    for name, raw in zip(expected_names, expected_bytes)]
        captured = {}

        def partial(port, stage, _external):
            stage(typed(envelope("start")))
            stage(self.file_event("foreign", chat="oc_unapproved_fixture"))
            for part in ("one", "two"):
                stage(self.file_event(part))
            self.wait_until(lambda: len(seen) == 2)
            self.assertEqual(["one", "two"], seen)
            self.assertEqual({"tasks": []}, self.request(port, "/api/tasks"))
            self.assertEqual([], self.alert(port))
            raise KeyboardInterrupt  # closes the real local worker and listener

        wire, stderr = self.launch(partial, expect=130, downloaded=seen)
        self.assertEqual(["POST", "GET", "GET"], [method for method, _ in wire])
        self.assertEqual("", stderr)

        def resumed(port, stage, _external):
            self.assertEqual({"tasks": []}, self.request(port, "/api/tasks"))
            self.assertEqual([], self.alert(port))
            stage(self.file_event("two"))  # same event/message replay after process restart
            stage(self.file_event("other", owner="ou_unapproved_fixture"))
            stage(self.file_event("three"))
            notice, = self.wait_until(lambda: self.alert(port))
            key = notice["task_id"]
            self.assertEqual((f"task:{key}", "complete", "unread"),
                             (notice["id"], notice["outcome"], notice["state"]))
            result = self.request(port, f"/api/tasks/{key}")
            self.assertEqual([result], self.request(port, "/api/tasks")["tasks"])
            self.assertEqual(("feishu", "complete", "offline"),
                             (result["source"], result["state"], result["result"]["mode"]))
            self.assertEqual(manifest, result["result"]["files"])
            for index, raw in enumerate(expected_bytes):
                source = self.request(port, f"/api/tasks/{key}/sources/{index}", {})
                self.assertEqual({"text": raw.decode()}, source)
            artifact = self.request(port, f"/api/tasks/{key}/result.md")
            self.assertIsInstance(artifact, bytes)
            markdown = artifact.decode("utf-8")
            self.assertIn(OFFLINE_ATTACHMENT_LABEL, markdown)
            for raw, expected in zip(expected_bytes, manifest):
                self.assertIn(raw.decode().strip(), markdown)
                self.assertEqual(1, markdown.count(
                    f"{expected['filename']}\t{len(raw)}\t{expected['sha256']}"))
            public = json.dumps([notice, result], ensure_ascii=False) + markdown
            for private in (*ENV.values(), TOKEN, "must-not-persist", "oc_unapproved_fixture",
                            "ou_unapproved_fixture", "om_start", "event_start",
                            *(f"{prefix}{name}" for prefix in ("om_", "event_", "file_v2_")
                              for name in (*expected_names, "foreign", "other"))):
                self.assertNotIn(private, public)
            self.assertNotIn("synthetic resource", notice["text"])

            unrelated_thread = self.request(port, "/api/assistant/threads",
                                            {"title": "合成的无关本机会话"})["id"]
            link_path = f"/api/assistant/threads/{unrelated_thread}/task-links"
            denied = self.request(port, link_path, {"task_id": key}, expected=403)
            self.assertIn("保留在原会话", denied["error"])
            self.assertEqual({"tasks": []}, self.request(port, link_path))

            stage(self.file_event("three"))
            self.assertEqual([notice], self.alert(port))
            self.request(port, "/api/assistant/alerts", {"id": notice["id"], "dismiss": True})
            self.assertEqual([], self.alert(port))
            captured.update(task=result, artifact=artifact, link_path=link_path, key=key)

        wire, stderr = self.launch(resumed, downloaded=seen)
        self.assertEqual(["POST", "GET"], [method for method, _ in wire])
        self.assertEqual("", stderr)
        self.assertEqual(expected_names, seen)

        def recheck(port, stage, _external):
            stage(self.file_event("three"))
            self.assertEqual([], self.alert(port))
            self.assertEqual([captured["task"]], self.request(port, "/api/tasks")["tasks"])
            self.assertEqual(captured["artifact"],
                             self.request(port, f"/api/tasks/{captured['key']}/result.md"))
            self.assertEqual({"tasks": []}, self.request(port, captured["link_path"]))

        wire, stderr = self.launch(recheck, downloaded=seen)
        self.assertEqual([], wire)
        self.assertEqual("", stderr)
        self.assertEqual(expected_names, seen)
