"""Offline checks for the source-backed keyboard suite's failure diagnostic."""
from contextlib import closing, contextmanager
from multiprocessing import get_context
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from evidence.browser.workbench_seed_trace import WorkbenchSeedTrace
from server import Handler
import test_task_alerts as fixtures


def _external_reader(path, ready, release):
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM batches").fetchone()
        ready.set()
        if not release.wait(30):
            raise AssertionError("reader not released")
        reader.rollback()


class SeedWireDiagnostic(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.service = self.enterContext(fixtures.running_httpd(self.folder / "synthetic.sqlite"))
        self.port = self.service.server_port
        self.exact = "private synthetic label"
        self.request = fixtures.TaskAlertsTests().request

        # A deterministic lost connection can yield a secondary socket error
        # after the committed task. Suppress only that expected synthetic log.
        handler = self.service.handle_error

        def report(request, address):
            if not isinstance(sys.exception(), ConnectionError):
                handler(request, address)

        self.service.handle_error = report

    def test_store_lock_timeout_reports_pending_create_without_retry(self):
        with WorkbenchSeedTrace().observe() as probe:
            # Run a real HTTP handler; this owner already holds the exact
            # runtime lock, so it cannot get through Workbench.new.
            with self.service.workbench.lock, self.assertRaises(TimeoutError) as failed:
                probe.create(self.port, self.exact, expected=None, _client_timeout=.5, _trace_commit=True)
            note, = failed.exception.__notes__
            self.assertIn("handler_dispatch=", note)
            self.assertIn("workbench_new_enter=", note)
            self.assertRegex(note, r"server\.py:\d+ new")
            self.assertNotIn("workbench_new_returned=", note)
            self.assertNotIn("response_201_enter=", note)
            self.assertIn("seed SQLite interval: before commit;", note)
            self.assertNotIn(self.exact, note)
            self.assertNotIn(str(self.folder), note)
            self.assert_one_committed_task()

    def test_reply_timeout_reports_commit_already_returned_without_retry(self):
        release, entered, reply = Event(), Event(), Handler.reply

        def hold_response(handler, status, *args, **kwargs):
            if handler.path == "/api/tasks" and status == 201:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test failed to release the delayed response")
            return reply(handler, status, *args, **kwargs)

        with patch.object(Handler, "reply", hold_response), WorkbenchSeedTrace().observe() as probe:
            try:
                with self.assertRaises(TimeoutError) as failed:
                    probe.create(self.port, self.exact, expected=None, _client_timeout=.5, _trace_commit=True)
                self.assertTrue(entered.is_set())
                note, = failed.exception.__notes__
                self.assertIn("workbench_new_returned=", note)
                self.assertIn("response_201_enter=", note)
                self.assertNotIn("response_201_returned=", note)
                self.assertRegex(note, r"seed SQLite interval: commit returned, commit_ms=\d+;")
                self.assertNotIn(self.exact, note)
                self.assertNotIn(str(self.folder), note)
                self.assert_one_committed_task()
            finally:
                release.set()

    def test_unadmitted_post_does_not_claim_store_or_socket_cause(self):
        release, entered, parse = Event(), Event(), Handler.parse_request

        def hold_parse(handler):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test failed to release the request parser")
            return parse(handler)

        with patch.object(Handler, "parse_request", hold_parse), WorkbenchSeedTrace().observe() as probe:
            try:
                with self.assertRaises(TimeoutError) as failed:
                    probe.create(self.port, self.exact, expected=None, _client_timeout=.5)
                self.assertTrue(entered.is_set())
                note, = failed.exception.__notes__
                self.assertIn("client_wait_status=", note)
                self.assertIn("handler not observed", note)
                self.assertNotIn("seed SQLite interval:", note)  # other seeds stay uninstrumented
                self.assertNotIn("workbench_new_enter=", note)
                self.assertNotIn(self.exact, note)
            finally:
                release.set()
            self.assert_one_committed_task()

    def test_external_process_reader_and_late_sqlite_busy_are_not_an_internal_lock_verdict(self):
        # A separate SQLite process owns a real read snapshot in rollback journal mode.
        ctx = get_context("spawn")
        ready, release = ctx.Event(), ctx.Event()
        child = ctx.Process(target=_external_reader, args=(self.folder / "synthetic.sqlite", ready, release))
        child.start()
        try:
            self.assertTrue(ready.wait(10))
            wb = self.service.workbench
            with wb.lock:
                previous = wb.db.execute("PRAGMA busy_timeout").fetchone()[0]
                wb.db.execute("PRAGMA busy_timeout=2000")  # test only, shorter than production
            try:
                with WorkbenchSeedTrace().observe() as probe:
                    done, seen = Event(), []
                    finish = probe._finish
                    def capture(trace, label):
                        finish(trace, label)
                        seen.append(label)
                        done.set()
                    with patch.object(probe, "_finish", capture), self.assertRaises(TimeoutError) as failed:
                        # Keep instrumentation until the handler reports the original attempt.
                        with patch("evidence.browser.workbench_seed_trace.print", create=True) as output:
                            try:
                                probe.create(self.port, self.exact, _client_timeout=.6, _trace_commit=True)
                            finally:
                                self.assertTrue(done.wait(5))
                                output.assert_any_call("Source Workbench seed 1 late outcome: SQLITE_BUSY", flush=True)
                                logged = [call.args[0] for call in output.call_args_list]
                                self.assertTrue(any(line.startswith("Source Workbench seed 1 late SQLite interval: "
                                                                    "commit raised SQLITE_BUSY, commit_ms=")
                                                    for line in logged), logged)
                                self.assertNotIn(self.exact, str(logged))
                                self.assertNotIn(str(self.folder), str(logged))
                    note, = failed.exception.__notes__
                    self.assertIn("create outcome: not returned; not waiting", note)
                    self.assertIn("same-service background: queue=", note)
                    self.assertRegex(note, r"seed SQLite interval: inside commit; cause unknown, commit_ms=\d+;")
                    self.assertIn("commit worker CPU sample unavailable; cause unknown", note)
                    self.assertIn("stack samples, not lock ownership", note)
                    self.assertEqual(seen, ["SQLITE_BUSY"])
                    self.assertNotIn(self.exact, note)
                    self.assertNotIn(str(self.folder), note)
            finally:
                with wb.lock:
                    wb.db.execute(f"PRAGMA busy_timeout={previous}")
        finally:
            release.set()
            child.join(10)
            if child.is_alive():
                child.terminate()
                child.join(5)
        self.assertEqual(child.exitcode, 0)
        self.assertEqual(self.request(self.port, "/api/tasks")["tasks"], [])

    def test_exact_reminder_reader_observed_then_same_post_commits_once(self):
        entered, release = Event(), Event()
        store = self.service.assistant.store
        tx = store._tx

        @contextmanager
        def held_read(write=False):
            with tx(write) as value:
                yield value
                # tick has already stepped the real SELECT and still holds a read transaction.
                if not write:
                    entered.set()
                    if not release.wait(6):
                        raise AssertionError("reader not released")

        with patch.object(store, "_tx", held_read), WorkbenchSeedTrace().observe() as probe:
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(TimeoutError) as failed:
                    probe.create(self.port, self.exact, _client_timeout=.5)
                note, = failed.exception.__notes__
                self.assertIn("reminder=", note)
                self.assertIn(" tick", note.split("reminder=", 1)[1])
                self.assertIn("create outcome: not returned; not waiting", note)
            finally:
                release.set()
            self.assert_one_committed_task()

    def assert_one_committed_task(self):
        # A read may win the lock just before the released POST; never send
        # a second mutation. Wait only for the already-issued fixture write.
        deadline = monotonic() + 3
        while True:
            tasks = self.request(self.port, "/api/tasks")["tasks"]
            if tasks or monotonic() >= deadline:
                break
            sleep(.025)
        self.assertEqual([row["instruction"] for row in tasks], [self.exact])


if __name__ == "__main__":
    unittest.main()
