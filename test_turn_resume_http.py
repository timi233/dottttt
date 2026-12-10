"""Sends tracked turns through the actual loopback service; no actual model used."""
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, MODEL_ERROR
from server import serve
from test_proposal_http import request

BASE = "/api/assistant"


@contextmanager
def service(db):
    ready = Queue()
    thread = Thread(target=serve, args=(db, 0, "synthetic-model"), kwargs={"on_ready": ready.put}, daemon=True)
    thread.start()
    app = ready.get(timeout=8)
    try:
        yield app.server_port
    finally:
        app.shutdown()
        thread.join(8)


class TurnRetryHTTP(unittest.TestCase):
    def send(self, port, path, body=None, code=200):
        actual, json = request(port, path, body)
        self.assertEqual(actual, code, json)
        return json

    def test_explicit_continue_after_restart_keeps_single_original_and_reply(self):
        with TemporaryDirectory() as root, patch.object(AssistantAPI, "_answer") as model:
            db = Path(root) / "turns.sqlite"
            model.side_effect = [MODEL_ERROR, MODEL_ERROR, "合成真实回复"]
            op = str(uuid4())
            text = "合成需求只保存一次"
            with service(db) as port:
                self.assertTrue(self.send(port, BASE)["turn_resume_enabled"])
                thread = self.send(port, BASE+"/threads", {"title":"甲"})["id"]
                wrong = self.send(port, BASE+"/threads", {"title":"乙"})["id"]
                path = BASE + "/threads/" + thread + "/turns"
                first = self.send(port, path, {"id":op, "text":text})
                self.assertEqual(first["turn"]["state"], "unknown")
                self.assertEqual([m["text"] for m in first["messages"]], [text])
                self.assertEqual(self.send(port, path, {"id":op, "text":text}), first)
                self.send(port, path, {"id":op, "text":"不能替换"}, code=400)
                self.send(port, BASE + "/threads/" + wrong + "/turns/" + op, code=400)
                self.send(port, BASE + "/threads/" + wrong + "/turns", {"id":op, "text":text}, code=400)
                self.assertEqual(model.call_count, 1)
            with service(db) as port:
                state = self.send(port, path + "/" + op)["turn"]
                self.assertEqual(state["attempts"], 1)
                self.assertTrue(state["retryable"])
                self.assertEqual(self.send(port, path)["turns"][0]["id"], op)
                self.assertEqual(model.call_count, 1, "reopening model state invoked the provider")
                first_retry = {"id":op, "retry":True, "expected_attempts":1}
                retry_failed = self.send(port, path, first_retry)
                self.assertEqual(retry_failed["turn"]["attempts"], 2)
                self.assertEqual(self.send(port, path, first_retry), retry_failed)
                self.assertEqual(model.call_count, 2, "an identical retry invoked the model again")
                success = self.send(port, path, {"id":op, "retry":True, "expected_attempts":2})
                self.assertEqual(success["turn"]["state"], "complete")
                self.assertEqual([m["text"] for m in success["messages"]], [text, "合成真实回复"])
                self.assertEqual(model.call_count, 3)
                self.assertEqual(self.send(port, path)["turns"], [])
