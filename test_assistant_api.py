"""Exercise the API with a real temporary store and a synthetic loopback model."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from assistant_api import AssistantAPI, ROOT, MODEL_ERROR, OFFLINE
from assistant_store import AssistantStore


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, req))
        body = self.server.reply
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AssistantAPITest(unittest.TestCase):
    def setUp(self):
        store = AssistantStore(":memory:")
        self.addCleanup(store.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        self.server.requests = []
        self.server.reply = json.dumps({"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": "synthetic-reply"}}]}).encode()
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.api = AssistantAPI(store, "synthetic-model", self.server.server_port)

    def post(self, path, **obj):
        return self.api.handle("POST", ROOT + path, obj)

    def new(self, title):
        return "/threads/" + self.post("/threads", title=title)["id"]

    def state(self):
        return self.api.handle("GET", ROOT)

    def test_context_uses_only_this_thread_and_saved_reference_notes(self):
        a, b = self.new("first"), self.new("second")
        self.post(b, text="private-to-second")
        note = self.post("/memory", text="remember-blueberries")
        self.post(a, text="first-turn-synthetic")
        self.post(a, text="second-turn-synthetic")
        path, request = self.server.requests[-1]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(request["model"], "synthetic-model")
        self.assertNotIn("tools", request)
        turns = request["messages"]
        self.assertEqual([m["role"] for m in turns], ["system", "user", "assistant", "user"])
        self.assertNotIn("remember-blueberries", turns[0]["content"])
        self.assertIn("remember-blueberries", turns[1]["content"])
        self.assertIn("first-turn-synthetic", turns[1]["content"])
        self.assertEqual(turns[2]["content"], "synthetic-reply")
        self.assertEqual(turns[-1]["content"], "second-turn-synthetic")
        self.assertNotIn("private-to-second", json.dumps(turns))
        self.post("/memory", id=note["id"], delete=True)
        self.post(a, text="again")
        self.assertNotIn("remember-blueberries", json.dumps(self.server.requests[-1][1]))

    def test_alert_and_draft_routes_never_contact_model(self):
        self.post("/reminders", text="synthetic reminder", due_at="2020-01-02T12:00:00Z")
        state = self.state()
        self.assertTrue(state["model_enabled"])
        self.assertEqual(len(state["alerts"]), 1)
        self.assertEqual(len(self.state()["alerts"]), 1)
        self.post("/alerts", id=state["alerts"][0]["id"], dismiss=True)
        self.assertEqual(self.state()["alerts"], [])
        d = self.post("/drafts", text="not a sent message")
        with self.assertRaises(ValueError):
            self.post("/drafts", id=d["id"], approve="yes")
        self.assertEqual(self.post("/drafts", id=d["id"], approve=True)["state"], "approved")
        self.assertEqual(self.server.requests, [])

    def test_followup_create_and_complete_is_not_a_model_or_external_action(self):
        one = self.post("/followups", text="synthetic", next_step="compare files")
        self.assertEqual(self.state()["followups"], [one])
        with self.assertRaises(ValueError):
            self.post("/followups", id=one["id"], complete="yes")
        with self.assertRaises(ValueError):
            self.post("/followups", text="synthetic", next_step="check", due_at="2020-01-01")
        self.assertEqual(self.post("/followups", id=one["id"], complete=True)["state"], "done")
        self.assertEqual(self.server.requests, [])

    def test_offline_and_bad_or_tool_only_model_responses_are_truthful(self):
        thread = self.new("errors")
        enabled_name = self.api.model
        self.api.model = None
        self.assertEqual(self.post(thread, text="hello")["messages"][-1]["text"], OFFLINE)
        self.assertFalse(self.state()["model_enabled"])
        self.assertEqual(self.server.requests, [])
        self.api.model = enabled_name
        for raw in (b"invalid", b"x" * 270000, json.dumps({"choices": [{"finish_reason": "tool_calls",
                    "message": {"tool_calls": [{"name": "schedule"}], "content": "done"}}]}).encode()):
            self.server.reply = raw
            self.assertEqual(self.post(thread, text="synthetic")["messages"][-1]["text"], MODEL_ERROR)
        self.assertEqual(self.state()["reminders"], [])
        self.assertEqual(self.state()["memory"], [])
        self.assertEqual(self.state()["drafts"], [])

    def test_same_thread_concurrent_turns_never_interleave(self):
        path = self.new("serial")
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = [pool.submit(self.post, path, text="message-" + str(i)) for i in range(3)]
            for f in pending:
                f.result(timeout=10)
        history = self.api.handle("GET", ROOT + path)["messages"]
        self.assertEqual([m["role"] for m in history], ["user","assistant"] * 3)
        self.assertEqual(len(self.server.requests), 3)
        self.assertEqual([len(req["messages"]) for _, req in self.server.requests], [2,4,6])


if __name__ == "__main__":
    unittest.main()
