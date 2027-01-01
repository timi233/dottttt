"""Positive control for a stuck offline POST on a rollback-journal workspace.

A real, independent, read-only SQLite process holds an old snapshot. A second
reader proves when SQLite stops admitting readers. This is a control, **not**
evidence that a reader was the cause on a Windows runner. No DB settings on
the application connection, deadlines on product paths, or model calls change.
Run: python -m unittest evidence.browser.test_offline_receipt_commit_contention
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import RemoteDisconnected
from inspect import getsourcelines
from multiprocessing import get_context
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.pending_sqlite_commit import PendingCommit
from evidence.browser.test_keyboard_entry_browser import LostReplyProbe, lose_tracked_turn_reply
from test_proposal_http import request
from test_task_alerts import running_httpd


def _count(db, thread):
    return db.execute("SELECT COUNT(*) FROM assistant_messages WHERE thread_id=?", (thread,)).fetchone()[0]


def _hold_snapshot(uri, thread, pipe):
    with pipe, closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        db.execute("BEGIN")
        pipe.send((_count(db, thread), db.execute("PRAGMA journal_mode").fetchone()[0]))
        if pipe.poll(15) and pipe.recv() == "release":
            # Read once more before release, i.e. in *the same* transaction.
            count = _count(db, thread)
            db.rollback()
            pipe.send(count)


@contextmanager
def _reader(uri, thread):
    ctx = get_context("spawn")  # Never inherit live service sockets or its DB connection.
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_hold_snapshot, args=(uri, thread, child))
    try:
        process.start()
        child.close()
        with parent:
            if not parent.poll(10):
                raise AssertionError("independent reader did not establish its snapshot")
            yield parent, parent.recv()
    finally:
        child.close()
        parent.close()
        if process.pid is not None:
            process.join(2)
            if process.is_alive():
                process.terminate()
                process.join(2)
            process.close()


def _pending(uri, thread):
    # Test-only observer, disposable DB, no wait/no write. Never query the
    # service's SQLite handle from another thread or ask the product to retry.
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as observer:
        try:
            _count(observer, thread)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 0xff == sqlite3.SQLITE_BUSY:
                return True
            raise
    return False


class OfflineReceiptReadLockControl(TestCase):
    def test_pending_commit_is_not_a_lost_response_then_exact_get_recovers(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "offline.sqlite"
            uri = db.resolve().as_uri() + "?mode=ro"
            with running_httpd(db) as service, ThreadPoolExecutor(1) as pool:
                port = service.server_port
                status, record = request(port, BASE + "/threads", {"title": "Synthetic offline chat"})
                self.assertEqual(status, 200)
                thread = record["id"]
                path = BASE + "/threads/" + thread + "/turns"
                payload = {"id": str(uuid4()), "text": "A single offline receipt."}
                trace = PendingCommit("lost turn")
                probe = LostReplyProbe(commit_trace=trace)
                # Use the actual COMMIT line, not any point inside _tx.
                lines, first = getsourcelines(AssistantStore._tx.__wrapped__)
                [commit_line] = [first+i for i, line in enumerate(lines) if line.strip() == "self._db.commit()"]
                with (lose_tracked_turn_reply(service, thread, commit=True, probe=probe) as wire,
                      patch("evidence.browser.first_turn_commit_trace.print", create=True) as outcome,
                      patch("evidence.browser.pending_sqlite_commit.print", create=True) as late):
                    with _reader(uri, thread) as (pipe, (prior, mode)):
                        self.assertEqual((prior, mode), (0, "delete"))
                        self.assertFalse(_pending(uri, thread))  # SHARED permits another reader.
                        future = pool.submit(request, port, path, payload)
                        try:
                            deadline = monotonic() + 3
                            while monotonic() < deadline:
                                if (_pending(uri, thread) and
                                        f"assistant_store.py:{commit_line} _tx" in probe.snapshot()):
                                    break
                                sleep(.005)
                            else:
                                self.fail("exact POST never observed in COMMIT with new readers blocked")
                            self.assertFalse(future.done())
                            self.assertRegex(trace.after_failure(), r"^inside commit; cause unknown, commit_ms=[0-9]+$")
                            self.assertEqual(trace.cpu_snapshot(), "commit worker CPU sample unavailable; cause unknown")
                            late.assert_not_called()
                            self.assertEqual(probe.admission.after_failure(), "pending; not waiting")
                            self.assertIn("dispatch returned=0, raised=0, server reply statuses=[]", probe.snapshot())
                            self.assertEqual(wire, [("dispatched", payload)])
                        finally:
                            pipe.send("release")
                        self.assertTrue(pipe.poll(3))
                        self.assertEqual(pipe.recv(), 0)  # Even now the original reader saw zero.
                    with self.assertRaises(RemoteDisconnected):
                        future.result(timeout=3)
                    outcome.assert_called_once_with("Lost receipt admission after failed assertion: begin_turn returned",
                                                    flush=True)
                    self.assertRegex(trace.snapshot(), r"^commit returned, commit_ms=[0-9]+$")
                    self.assertEqual(len(late.call_args_list), 2)
                    self.assertRegex(late.call_args_list[0].args[0],
                                     r"^lost turn after failed gate: commit returned, commit_ms=[0-9]+$")
                    self.assertEqual(late.call_args_list[1].args,
                                     ("lost turn after failed gate timing: " + trace.cpu_snapshot(),))
                    status, result = request(port, path + "/" + payload["id"])
                    self.assertEqual(status, 200)
                    turn = result["turn"]
                    self.assertEqual((turn["id"], turn["thread_id"], turn["state"]),
                                     (payload["id"], thread, "complete"))
                    self.assertEqual(turn["user_message"]["text"], payload["text"])
                    self.assertEqual(wire, [("dispatched", payload),
                                            ("receipt-ready", {"id": payload["id"],
                                                               "message_id": turn["user_message"]["id"]}),
                                            ("socket-close-without-response", None)])
                status, history = request(port, BASE + "/threads/" + thread)
                self.assertEqual(status, 200)
                self.assertEqual([m["id"] for m in history["messages"]],
                                 [turn["user_message"]["id"], turn["assistant_message"]["id"]])
