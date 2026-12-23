"""Synthetic loopback + actual private SQLite; no inference or user workspace."""
from contextlib import closing, contextmanager
from dataclasses import replace
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import socket
import sys
import tempfile
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_store import AssistantStore
from ordinary_native_text_owner import NativeTextOwner, NativeWorkspacePin, SYSTEM_TEXT


ASK = "  combine these two ideas\n再说一句。  "
MODEL = "local-fixture:one"
ANSWER = "Synthetic answer / 本条回复"


@contextmanager
def peer(doc=None, hold=False):
    payloads, seen, release = [], Event(), Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            payloads.append((self.path, json.loads(data)))
            seen.set()
            if hold:
                release.wait(4)
            body = json.dumps(doc if doc is not None else {
                "model": MODEL, "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": ANSWER}}]}).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as endpoint:
        worker = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        try:
            yield endpoint.server_port, payloads, seen, release
        finally:
            release.set()
            endpoint.shutdown()
            worker.join(4)


@skipUnless(sys.platform in ("linux", "darwin"), "private Unix owner")
class OrdinaryNativeTextOwnerTest(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.tmp / "synthetic.sqlite"
        self.db.touch(mode=0o600)
        self.pin = NativeWorkspacePin(self.db)
        self.addCleanup(self.pin.close)  # Runs after closing SQLite.
        self.store = self.enterContext(closing(AssistantStore(self.db)))
        self.store._ordinary_native_text_pin = self.pin
        self.a = self.store.new_thread("same title")["id"]
        self.b = self.store.new_thread("same title")["id"]
        self.store.append(self.a, "user", "PRIVATE-OLD-PROMPT-LOCAL")
        self.store.save_memory("PRIVATE-NOTE-LOCAL")
        self.closed = Event()
        self.owner = NativeTextOwner(self.db, self.store, service_port=8765, alive=lambda: not self.closed.is_set())
        self.addCleanup(self.owner.close)

    def new(self, port, rev=1):
        return self.owner.prepare(self.a, rev, ASK, MODEL, port)

    def worker(self, offer):
        output = Queue()
        work = Thread(target=lambda: output.put(self.owner.run(offer)), daemon=True)
        work.start()
        return work, output

    def done(self, work):
        worker, result = work
        worker.join(5)
        self.assertFalse(worker.is_alive())
        return result.get(timeout=.5).state

    def oper_count(self):
        return self.store._db.execute("SELECT count(*) FROM assistant_turn_operations").fetchone()[0]

    def test_only_exact_current_offer_approved_once_on_owner_thread(self):
        with peer() as (port, received, _, _):
            old, new = self.new(port), self.new(port)
            self.assertFalse(self.owner.approve(old))
            self.assertEqual(self.owner.run(new).state, "not_authorized")
            self.assertFalse(self.owner.approve(replace(new)))
            approvals = []
            t = Thread(target=lambda: approvals.append(self.owner.approve(new))); t.start(); t.join()
            self.assertEqual(approvals, [False])
            self.assertTrue(self.owner.approve(new))
            self.assertFalse(self.owner.approve(new))
            self.owner.invalidate()
            self.assertEqual(self.owner.run(new).state, "not_authorized")
            self.assertEqual(received, [])
            self.assertEqual(self.oper_count(), 0)

    def test_real_wire_is_current_only_and_finish_original_after_view_switch(self):
        with peer(hold=True) as (port, received, seen, release):
            offer = self.new(port)
            self.assertTrue(self.owner.approve(offer))
            work = self.worker(offer)
            self.assertTrue(seen.wait(3))
            self.owner.invalidate()
            later = self.owner.prepare(self.b, 2, "B separate draft", MODEL, port)
            self.assertNotEqual(later.operation, offer.operation)
            release.set()
            self.assertEqual(self.done(work), "complete")
            self.assertEqual(self.owner.run(offer).state, "already_used")
            self.assertEqual(received, [("/v1/chat/completions", {"model": MODEL, "max_tokens": 1536,
                "stream": False, "messages": [{"role": "system", "content": SYSTEM_TEXT},
                                               {"role": "user", "content": ASK}]})])
            self.assertEqual(self.store.history(self.a)[-1]["text"], ANSWER)
            self.assertEqual(self.store.history(self.b), [])

    def test_connected_socket_never_writes_if_input_retired_before_admission(self):
        for mode in ("invalidate", "endpoint", "service"):
            with self.subTest(mode=mode), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0)); listener.listen(1); listener.settimeout(3)
                port = listener.getsockname()[1]
                entered, release = Event(), Event()
                connect = HTTPConnection.connect
                def held(conn):
                    connect(conn)
                    entered.set()
                    if not release.wait(3):
                        raise TimeoutError()
                offer = self.new(port)
                self.assertTrue(self.owner.approve(offer))
                with patch.object(HTTPConnection, "connect", held):
                    work = self.worker(offer)
                    self.assertTrue(entered.wait(3))
                    if mode == "service":
                        self.closed.set()
                    elif mode == "endpoint":
                        # A->B->A does not reinstate the first allowance.
                        self.new(18762); self.new(port)
                    else:
                        self.owner.invalidate()
                    release.set()
                    self.assertEqual(self.done(work), "not_authorized")
                with listener.accept()[0] as accepted:
                    accepted.settimeout(3)
                    self.assertEqual(accepted.recv(1), b"")
                self.assertEqual(self.oper_count(), 0)

    def test_profile_replaced_even_if_bytes_match_no_send_and_no_revival(self):
        with peer() as (port, received, _, _):
            offer = self.new(port)
            self.assertTrue(self.owner.approve(offer))
            saved = self.tmp / "original.sqlite"; self.db.rename(saved)
            self.db.write_bytes(saved.read_bytes()); self.db.chmod(0o600)
            self.assertEqual(self.owner.run(offer).state, "not_authorized")
            self.db.unlink(); saved.rename(self.db)
            self.assertFalse(self.pin.current())
            self.assertEqual(self.owner.run(offer).state, "not_authorized")
            self.assertEqual(received, [])
            self.assertEqual(self.oper_count(), 0)

    def test_unpinned_other_database_or_public_profile_denied(self):
        with self.assertRaises(ValueError):
            NativeTextOwner(self.tmp / "other", self.store, service_port=8765, alive=lambda: True)
        self.db.chmod(0o644)
        self.assertFalse(self.pin.current())
        with self.assertRaises(ValueError):
            NativeWorkspacePin(self.db)
        self.db.chmod(0o600)
        with self.assertRaises(ValueError):
            self.new(16753)

    def test_single_durable_unknown_on_malformed_reply_contains_no_provider_record(self):
        with peer({"model": MODEL, "choices": [{"finish_reason": "stop", "message": {"role": "assistant",
                  "content": "DO-NOT-PERSIST-CONTENT", "tool_calls": ["DO-NOT-PERSIST-TOOL"]}}]}) as (port, rows, _, _):
            offer = self.new(port)
            self.assertTrue(self.owner.approve(offer))
            self.assertEqual(self.owner.run(offer).state, "unknown")
            self.assertEqual(self.owner.run(offer).state, "already_used")
            self.assertEqual(len(rows), 1)
            self.assertEqual(self.oper_count(), 1)
            status = self.store.turn_status(self.a, offer.operation)
            self.assertEqual((status["state"], status["retryable"], status["assistant_message"]),
                             ("unknown", False, None))
            self.assertNotIn("DO-NOT-PERSIST", repr(self.store.history(self.a)))

    def test_shutdown_and_newer_original_message_never_publish_late_answer(self):
        for mode in ("supersede", "close"):
            with self.subTest(mode=mode), peer(hold=True) as (port, _, seen, release):
                offer = self.new(port)
                self.assertTrue(self.owner.approve(offer))
                work = self.worker(offer)
                self.assertTrue(seen.wait(3))
                if mode == "close":
                    self.owner.close()
                else:
                    self.store.append(self.a, "user", "A chose something new")
                release.set()
                self.assertEqual(self.done(work), "unknown")
                self.assertNotIn(ANSWER, repr(self.store.history(self.a)))
                self.assertFalse(self.store.turn_status(self.a, offer.operation)["retryable"])

    def test_unavailable_before_admission_has_no_saved_prompt_and_no_retry(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as silent:
            silent.bind(("127.0.0.1", 0))
            offer = self.new(silent.getsockname()[1])
            self.assertTrue(self.owner.approve(offer))
            self.assertEqual(self.owner.run(offer).state, "unavailable")
            self.assertEqual(self.owner.run(offer).state, "already_used")
            self.assertEqual(self.oper_count(), 0)

    def test_invalid_inputs_and_self_port_do_not_create_turn_or_memory(self):
        for model, port in (("http://example.invalid", 12345), ("sample", 8765),
                            (MODEL, "https://example.invalid"), (MODEL, True), ("sk-fixture", 12345)):
            with self.assertRaises(ValueError):
                self.owner.prepare(self.a, 2, ASK, model, port)
        with self.assertRaises(ValueError):
            self.owner.prepare(self.b, 2, " \0 ", MODEL, "12345")
        self.assertEqual(self.oper_count(), 0)
