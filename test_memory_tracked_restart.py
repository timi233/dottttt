"""Post-restart tracked turns must read only the current explicit local memory.

Use the production Desktop API client and exact loopback routes of the Web UI.
The dummy model is an ephemeral local probe, never a live/remote provider.
"""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import unittest
from uuid import uuid4

from assistant_desktop import AssistantAPI as DesktopClient
from test_task_alerts import running_service


ROOT = "/api/assistant"
OLD = "PA-FIXTURE-OLD-SAVED-MEMORY-01"
EDIT = "PA-FIXTURE-EDITED-SAVED-MEMORY-72"
KEEP = "PA-FIXTURE-SEPARATE-RETAINED-NOTE"
ALPHA = "ALPHA-PRIVATE-ONLY-FOR-ALPHA"
ALPHA_RETRY = "ALPHA-PENDING-ACROSS-DELETION"
BETA = "BETA-PENDING-ACROSS-EDIT"
BETA_NEXT = "BETA-AFTER-MEMORY-DELETION"
HISTORICAL_ECHO = "Earlier alpha reply: " + OLD
NEUTRAL = "Synthetic reply without saved notes."


def _read_notes(messages):
    text, notes = [], []
    for message in messages:
        if message["role"] != "user":
            continue
        content = message["content"]
        try:
            envelope = json.loads(content)
        except ValueError:
            envelope = None
        if isinstance(envelope, dict) and set(envelope) == {"user_message", "user_saved_reference_notes"}:
            text.append(envelope["user_message"])
            notes.extend(envelope["user_saved_reference_notes"])
        else:
            text.append(content)
    return text, notes


@contextmanager
def _recording_model():
    calls = []
    attempts = {}
    gate = Lock()

    def captured():
        with gate:
            return tuple(calls)

    class _Model(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            request = json.loads(raw)
            text, _ = _read_notes(request["messages"])
            current = text[-1]
            with gate:
                calls.append(request)
                attempts[current] = attempts.get(current, 0) + 1
                count = attempts[current]
            problem = current in {ALPHA_RETRY, BETA} and count == 1
            reply = HISTORICAL_ECHO if current == ALPHA else NEUTRAL
            body = (b"{}" if problem else json.dumps({"choices": [{
                "finish_reason": "stop", "message": {"role": "assistant", "content": reply},
            }]}).encode())
            self.send_response(503 if problem else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), _Model) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", captured
        finally:
            server.shutdown()
            worker.join(5)
            if worker.is_alive():
                raise AssertionError("synthetic model did not shut down")


class MemoryTrackedRestartTests(unittest.TestCase):
    def web(self, port, route, payload=None):
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            headers.update({"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"})
        with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as conn:
            conn.request("GET" if payload is None else "POST", route,
                         None if payload is None else json.dumps(payload).encode(), headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, 200)
            return data

    def snapshot(self, port, desktop):
        view = self.web(port, ROOT)["memory"]
        self.assertEqual(desktop.request(ROOT)["memory"], view)
        return view

    def assert_wire(self, doc, user_messages, notes, *, exclude=(), assistant_history=None):
        self.assertEqual(doc["model"], "benchmark-memory-fixture")
        self.assertIs(doc["stream"], False)
        self.assertEqual(_read_notes(doc["messages"]), (user_messages, notes))
        self.assertEqual(doc["messages"][0]["role"], "system")
        wire = json.dumps(doc, ensure_ascii=False)
        for marker in exclude:
            self.assertNotIn(marker, wire)
        if assistant_history is not None:
            self.assertEqual([m["content"] for m in doc["messages"] if m["role"] == "assistant"],
                             assistant_history)

    @staticmethod
    def turn(route, payload):
        return route + "/turns", payload

    def test_edit_then_delete_reloads_latest_notes_for_early_unknown_and_new_turns(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-memory-restart-")))
        db = root / "assistant.sqlite"
        with _recording_model() as (model_url, capture):
            def app():
                return running_service(db, model="benchmark-memory-fixture", model_url=model_url)

            with app() as port:
                native = DesktopClient(port)
                a = ROOT + "/threads/" + native.request(ROOT + "/threads", {"title": "Alpha fixture"})["id"]
                b = ROOT + "/threads/" + self.web(port, ROOT + "/threads", {"title": "Beta fixture"})["id"]
                kept = self.web(port, ROOT + "/memory", {"text": KEEP})
                old = native.request(ROOT + "/memory", {"text": OLD})
                self.assertEqual(self.snapshot(port, native), [old, kept])

                initial_a = native.chat_post(*self.turn(a, {"id": str(uuid4()), "text": ALPHA}))
                self.assertEqual(initial_a["turn"]["state"], "complete")
                self.assertEqual(initial_a["messages"][-1]["text"], HISTORICAL_ECHO)
                operation_b = str(uuid4())
                pending_b = self.web(port, *self.turn(b, {"id": operation_b, "text": BETA}))
                self.assertEqual((pending_b["turn"]["state"], pending_b["turn"]["attempts"],
                                  pending_b["turn"]["retryable"]), ("unknown", 1, True))
                first_a, first_b = capture()
                self.assert_wire(first_a, [ALPHA], [OLD, KEEP], exclude=(BETA, EDIT))
                self.assert_wire(first_b, [BETA], [OLD, KEEP], exclude=(ALPHA, EDIT))

                edited = self.web(port, ROOT + "/memory", {"id": old["id"], "text": EDIT})
                self.assertEqual(edited, {**old, "text": EDIT})

            with app() as port:
                native = DesktopClient(port)
                self.assertEqual(self.snapshot(port, native), [edited, kept])
                self.assertEqual(len(capture()), 2, "startup must not run an old attempt")
                self.assertEqual(native.request(b + "/turns/" + operation_b)["turn"], pending_b["turn"])
                beta_retry = self.turn(b, {"id": operation_b, "retry": True, "expected_attempts": 1})
                retried_b = native.chat_post(*beta_retry)
                self.assertEqual((retried_b["turn"]["state"], retried_b["turn"]["attempts"]),
                                 ("complete", 2))
                self.assertEqual(self.web(port, *beta_retry), retried_b)
                self.assertEqual(len(capture()), 3, "retry replay must not call the model again")
                self.assert_wire(capture()[-1], [BETA], [EDIT, KEEP], exclude=(OLD, ALPHA, ALPHA_RETRY),
                                 assistant_history=[])

                operation_a = str(uuid4())
                pending_a = self.web(port, *self.turn(a, {"id": operation_a, "text": ALPHA_RETRY}))
                self.assertEqual((pending_a["turn"]["state"], pending_a["turn"]["attempts"],
                                  pending_a["turn"]["retryable"]), ("unknown", 1, True))
                self.assert_wire(capture()[-1], [ALPHA, ALPHA_RETRY], [EDIT, KEEP], exclude=(BETA,),
                                 assistant_history=[HISTORICAL_ECHO])
                self.assertEqual(native.request(ROOT + "/memory", {"id": old["id"], "delete": True}),
                                 {"ok": True})

            with app() as port:
                native = DesktopClient(port)
                self.assertEqual(self.snapshot(port, native), [kept])
                self.assertEqual(len(capture()), 4, "startup must not retry a suspended turn")
                self.assertEqual(self.web(port, a + "/turns/" + operation_a)["turn"], pending_a["turn"])
                beta_next = self.web(port, *self.turn(b, {"id": str(uuid4()), "text": BETA_NEXT}))
                self.assertEqual(beta_next["turn"]["state"], "complete")
                self.assert_wire(capture()[-1], [BETA, BETA_NEXT], [KEEP],
                                 exclude=(OLD, EDIT, ALPHA, ALPHA_RETRY), assistant_history=[NEUTRAL])

                alpha_retry = native.chat_post(*self.turn(a, {
                    "id": operation_a, "retry": True, "expected_attempts": 1,
                }))
                self.assertEqual((alpha_retry["turn"]["state"], alpha_retry["turn"]["attempts"]),
                                 ("complete", 2))
                self.assert_wire(capture()[-1], [ALPHA, ALPHA_RETRY], [KEEP],
                                 exclude=(EDIT, BETA, BETA_NEXT), assistant_history=[HISTORICAL_ECHO])
                self.assertEqual([m for m in capture()[-1]["messages"] if OLD in m["content"]],
                                 [{"role": "assistant", "content": HISTORICAL_ECHO}])
                alpha_rows = self.web(port, a)["messages"]
                beta_rows = native.request(b)["messages"]
                for rows, original, continued in ((alpha_rows, ALPHA, ALPHA_RETRY),
                                                  (beta_rows, BETA, BETA_NEXT)):
                    self.assertEqual([row["text"] for row in rows if row["role"] == "user"],
                                     [original, continued])
                    self.assertEqual([row["role"] for row in rows],
                                     ["user", "assistant", "user", "assistant"])
                self.assertEqual(len(capture()), 6)


if __name__ == "__main__":
    unittest.main()
