"""Unwired first-send candidate: compare real ordinary HTTP and durable SQLite.

The test-only route exists inside a disposable server patch; production HTTP
does not expose it. No model, user data, provider, schema/durability changes.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timezone
from http.client import RemoteDisconnected
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, local
from unittest import TestCase, main
from unittest.mock import patch
from uuid import UUID, uuid4

from assistant_api import ROOT
from assistant_store import AssistantStore, OFFLINE
from server import Handler
from test_proposal_http import request
from test_task_alerts import running_httpd


ROUTE = ROOT + "/first-offline-turn-test-only"
TITLE = "Synthetic first chat"
TEXT = "Synthetic ordinary first turn"


def thread_id(operation):
    raw = bytearray(UUID(operation).bytes)
    raw[6] = (raw[6] & 0x0f) | 0x80
    return raw.hex()


def submit(store, operation, *, title=TITLE, text=TEXT):
    return store._begin_first_offline_turn(operation, title, text, tz=timezone.utc)


@contextmanager
def experimental_wire(service):
    """Adapter only; real production Handler, store connection and sqlite commits."""
    api = service.assistant
    handle = api.handle
    wire = local()
    traces = {"create": [], "preview": [], "turn": [], "candidate": []}
    posts = []

    def traced(stmt):
        kind = getattr(wire, "kind", None)
        if kind is not None and stmt in ("BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"):
            traces[kind].append(stmt)

    def dispatch(method, path, payload=None):
        kind = None
        if method == "POST":
            kind = ("candidate" if path == ROUTE else "create" if path == ROOT + "/threads" else
                    "preview" if path.endswith("/proposals") else "turn" if path.endswith("/turns") else None)
        wire.kind = kind
        try:
            if kind == "candidate":
                if api.model is not None or type(payload) is not dict or set(payload) != {"id", "title", "text"}:
                    raise ValueError("invalid synthetic candidate")
                posts.append(payload["id"])
                return submit(api.store, payload["id"], title=payload["title"], text=payload["text"])
            return handle(method, path, payload)
        finally:
            wire.kind = None

    store = api.store
    with store._lock:
        store._db.set_trace_callback(traced)
    try:
        with patch.object(api, "handle", dispatch):
            yield traces, posts
    finally:
        with store._lock:
            store._db.set_trace_callback(None)


class FirstOfflineTurnAtomicCandidate(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "private.sqlite"

    def test_actual_existing_http_requires_two_write_commits_candidate_one(self):
        with running_httpd(self.db) as service:
            port = service.server_port
            store = service.assistant.store
            # The product API must not expose the experimental path.
            body = {"id": str(uuid4()), "title": TITLE, "text": TEXT}
            self.assertNotEqual(request(port, ROUTE, body)[0], 200)
            op = str(uuid4())
            with experimental_wire(service) as (trace, posts):
                # Production route sequence used by the current first Send.
                status, created = request(port, ROOT + "/threads", {"title": TITLE})
                self.assertEqual(status, 200)
                old = ROOT + "/threads/" + created["id"]
                status, preview = request(port, old + "/proposals", {"text": TEXT, "timezone": "UTC"})
                self.assertEqual((status, preview["status"]), (200, "abstain"))
                status, original = request(port, old + "/turns", {"id": op, "text": TEXT})
                self.assertEqual(status, 200)
                self.assertEqual([trace[k].count("BEGIN IMMEDIATE") for k in ("create", "preview", "turn")], [1, 0, 1])
                # Begin/commit are both observed only on the selected actual
                # request thread, independent of reminder and queue polling.
                self.assertEqual(trace["create"], ["BEGIN IMMEDIATE", "COMMIT"])
                self.assertEqual(trace["preview"], [])
                self.assertEqual(trace["turn"], ["BEGIN IMMEDIATE", "COMMIT", "COMMIT"])
                # The additional turn COMMIT closes the existing read history.
                with patch.object(store, "memory", side_effect=AssertionError("context read")), \
                     patch.object(service.assistant, "_answer", side_effect=AssertionError("model used")):
                    status, candidate = request(port, ROUTE, body)
                self.assertEqual(status, 200)
                self.assertEqual(trace["candidate"], ["BEGIN IMMEDIATE", "COMMIT"])
                self.assertEqual(posts, [body["id"]])
                self.assertEqual(candidate["thread"]["id"], thread_id(body["id"]))
                self.assertEqual(candidate["thread"]["title"], TITLE)
                for result in (original, candidate):
                    self.assertEqual([r["text"] for r in result["messages"]], [TEXT, OFFLINE])
                    self.assertEqual((result["turn"]["state"], result["turn"]["attempts"],
                                      result["turn"]["retryable"]), ("complete", 1, False))
            # A fresh exact GET sees the already durable pair, no hidden write.
            path = ROOT + "/threads/" + candidate["thread"]["id"] + "/turns/" + body["id"]
            self.assertEqual(request(port, path), (200, {"turn": candidate["turn"]}))
        with closing(AssistantStore(self.db)) as reopened:
            self.assertEqual(reopened.history(candidate["thread"]["id"]), candidate["messages"])

    def test_lost_http_receipt_readback_and_duplicate_return_original_pair(self):
        with running_httpd(self.db) as service:
            port = service.server_port
            op = str(uuid4())
            body = {"id": op, "title": TITLE, "text": TEXT}
            reply = Handler.reply
            captured = []
            def lose(handler, status, result, *args, **kwargs):
                if handler.server is service and handler.path == ROUTE and status == 200:
                    captured.append(result)
                    handler.close_connection = True
                    return
                return reply(handler, status, result, *args, **kwargs)
            with experimental_wire(service) as (_, posts):
                with patch.object(Handler, "reply", lose):
                    with self.assertRaises(RemoteDisconnected):
                        request(port, ROUTE, body)
                self.assertEqual(len(captured), 1)
                path = ROOT + "/threads/" + thread_id(op)
                # Recovery is an exact GET, not a retransmitted create.
                self.assertEqual(request(port, path + "/turns/" + op), (200, {"turn": captured[0]["turn"]}))
                self.assertEqual(posts, [op])
                # A later ordinary turn remains outside the original receipt.
                self.assertEqual(request(port, path + "/turns", {"id": str(uuid4()), "text": "Synthetic later turn"})[0], 200)
                self.assertEqual(request(port, ROUTE, body), (200, captured[0]))
                for changed in (dict(body, text="Other"), dict(body, title="Other")):
                    self.assertNotEqual(request(port, ROUTE, changed)[0], 200)
                self.assertEqual([row["text"] for row in request(port, path)[1]["messages"]],
                                 [TEXT, OFFLINE, "Synthetic later turn", OFFLINE])
                self.assertEqual(len(request(port, ROOT)[1]["threads"]), 1)

    def test_existing_thread_collision_other_operation_and_private_origins_are_refused(self):
        with closing(AssistantStore(self.db)) as store:
            # Simulate an existing unrelated thread with the proposed known
            # address. Never attach a turn to it or infer a destination.
            op = str(uuid4())
            with store._tx(True):
                store._insert("threads", id=thread_id(op), title=TITLE, created_at="2026-12-27T00:00:00.000000+00:00")
            with self.assertRaises(ValueError):
                submit(store, op)
            self.assertEqual(store.history(thread_id(op)), [])
            existing = store.new_thread("different")["id"]
            # Even a canonical op chosen to equal an old thread's UUID bits
            # cannot become that thread's derived destination.
            old_identity = str(UUID(existing))
            self.assertNotEqual(thread_id(old_identity), existing)
            store.begin_turn(existing, old_identity, TEXT, _fixed_offline=True)
            before = store.history(existing)
            with self.assertRaises(ValueError):
                submit(store, old_identity, title="different")
            self.assertEqual(store.history(existing), before)
            self.assertNotIn(thread_id(old_identity), {row["id"] for row in store.threads()})
            for origin in ("ordinary", "mobile", "native"):
                op = str(uuid4())
                if origin == "ordinary":
                    store.begin_turn(existing, op, TEXT, _fixed_offline=True)
                else:
                    getattr(store, "begin_" + origin + "_model_turn")(existing, op, TEXT, origin_binding=b"a" * 32)
                before = store.history(existing)
                with self.assertRaises(ValueError):
                    submit(store, op)
                self.assertEqual(store.history(existing), before)
                self.assertNotIn(thread_id(op), {row["id"] for row in store.threads()})
            for op in ("", "x" * 36, str(uuid4()).upper()):
                with self.assertRaises(ValueError):
                    submit(store, op)
            # A reminder/proposal or clarification is not silently sent as
            # ordinary offline text by this candidate.
            for text in ("提醒我明天上午九点买牛奶", "提醒我买牛奶"):
                with self.assertRaises(ValueError):
                    submit(store, str(uuid4()), text=text)
            self.assertEqual(len(store.threads()), 2)

    def test_concurrent_exact_duplicate_writes_one_pair_no_other_rows(self):
        op = str(uuid4())
        with closing(AssistantStore(self.db)) as first, closing(AssistantStore(self.db)) as second:
            barrier = Barrier(2)
            def go(store):
                barrier.wait(3)
                return submit(store, op)
            with ThreadPoolExecutor(2) as workers:
                one, two = workers.map(go, (first, second))
            self.assertEqual(one, two)
            self.assertEqual(first.threads(), [one["thread"]])
            self.assertEqual(first.history(thread_id(op)), one["messages"])

    def test_failed_assistant_insert_rolls_back_thread_operation_and_user(self):
        op = str(uuid4())
        with closing(AssistantStore(self.db)) as store:
            store._db.execute("""CREATE TEMP TRIGGER fixture_fail_receipt BEFORE INSERT ON assistant_messages
                WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'synthetic rollback'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                submit(store, op)
        with closing(AssistantStore(self.db)) as reopened:
            self.assertEqual(reopened.threads(), [])
            with self.assertRaises(ValueError):
                reopened.turn_status(thread_id(op), op)
            self.assertEqual(submit(reopened, op)["turn"]["state"], "complete")

    def test_hard_process_exit_after_all_inserts_before_commit_reopens_without_orphan(self):
        with closing(AssistantStore(self.db)):
            pass
        op = str(uuid4())
        child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--crash", str(self.db), op],
                               capture_output=True, timeout=20)
        self.assertEqual(child.returncode, 91, child.stderr)
        # Independent process exited during the real write transaction. A
        # cold connection must find no thread, message or operation.
        with closing(AssistantStore(self.db)) as reopened:
            for suffix in ("threads", "messages", "turn_operations", "local_proposals"):
                self.assertEqual(reopened._db.execute("SELECT COUNT(*) FROM assistant_" + suffix).fetchone()[0], 0)
            result = submit(reopened, op)
            self.assertEqual(reopened.threads(), [result["thread"]])
            self.assertEqual(reopened.history(thread_id(op)), result["messages"])


def crash_before_commit(db, operation):
    with closing(AssistantStore(db)) as store:
        original = store._commit_turn_attempt
        def stop_after_rows(*args, **kwargs):
            original(*args, **kwargs)
            # Real writes, real transaction, no graceful Python cleanup.
            os._exit(91)
        with patch.object(store, "_commit_turn_attempt", stop_after_rows):
            submit(store, operation)
    raise AssertionError("crash control unexpectedly returned")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--crash":
        crash_before_commit(sys.argv[2], sys.argv[3])
    else:
        main(verbosity=2)
