"""Regression candidate: transient SQLite contention must not stop task notices.

Service and synthetic model both listen on ephemeral loopback. All outward
checks are the ordinary task and alerts HTTP endpoints. Test fixture changes
only the terminal UPDATE's SQLite busy timeout and observes a native lock
error, so a genuine short collision is reproducible without 20-second sleeps.
"""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Lock, RLock, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from server import AssistantStore, Workbench
from test_task_alerts import running_service


class _ObserveWorkerLock:
    """Observe native errors, with one explicit post-commit fault-test option."""

    def __init__(self, workbench, connection, blocked, lose_commit_receipt):
        self.workbench = workbench
        self.connection = connection
        self.blocked = blocked
        self.lose_commit_receipt = lose_commit_receipt
        self.receipt_lost = Event()
        self.reconciled = Event()
        self.readiness_blocked = Event()
        self.observed_code = None
        self.terminal_elapsed_ms = None

    def execute(self, sql, *args):
        command = " ".join(sql.upper().split())
        terminal = command.startswith("UPDATE WORKBENCH_TASKS SET OUTCOME=?")
        terminal_start = monotonic() if terminal else None
        previous = (self.connection.execute("PRAGMA busy_timeout").fetchone()[0] if terminal else 0)
        if previous:
            self.connection.execute("PRAGMA busy_timeout=0")
        try:
            cursor = self.connection.execute(sql, *args)
        except sqlite3.OperationalError as error:
            code = getattr(error, "sqlite_errorcode", None)
            if (type(code) is int and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                    and command.startswith(("UPDATE ", "INSERT ", "BEGIN "))):
                self.observed_code = code
                self.blocked.set()
                if command == "BEGIN IMMEDIATE":
                    self.readiness_blocked.set()
            raise
        finally:
            if previous:
                self.connection.execute(f"PRAGMA busy_timeout={previous}")
        if self.lose_commit_receipt and terminal and cursor.rowcount == 1:
            self.terminal_elapsed_ms = round((monotonic() - terminal_start) * 1000)
            self.lose_commit_receipt = False
            self.receipt_lost.set()
            # Injection is after the real autocommit UPDATE and trigger, not
            # an injected database failure before either transaction ran.
            error = sqlite3.OperationalError("synthetic loss of terminal commit receipt")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        if self.receipt_lost.is_set() and command.startswith(
                "SELECT OUTCOME,RESULT,ERROR FROM WORKBENCH_TASKS"):
            self.reconciled.set()
        return cursor

    def __getattr__(self, name):
        return getattr(self.connection, name)


@contextmanager
def _service(db, model_port, blocked=None, *, lose_commit_receipt=False, **fixture_options):
    probe = None

    def prepare(httpd):
        nonlocal probe
        if blocked is not None:
            with httpd.workbench.lock:
                real = httpd.workbench.db
                probe = _ObserveWorkerLock(httpd.workbench, real, blocked, lose_commit_receipt)
                httpd.workbench.db = probe

    # Ordinary startup uses the shared fixture watchdog. The lock/wake
    # assertions time their own events after the fixture has published.
    with running_service(db, _prepare=prepare, **fixture_options,
                         model="isolated-fixture",
                         model_url=f"http://127.0.0.1:{model_port}/v1/chat/completions") as port:
        yield port, probe


@contextmanager
def _model(first_entered, release_first):
    calls = []
    guard = Lock()

    def call_count():
        with guard:
            return len(calls)

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            self.rfile.read(int(self.headers["Content-Length"]))
            with guard:
                calls.append(self.path)
                first = len(calls) == 1
            if first:
                first_entered.set()
                if not release_first.wait(10):
                    self.send_error(503)
                    return
            body = json.dumps({"choices": [{"finish_reason": "stop",
                                            "message": {"content": "合成文件核对已完成"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield server.server_port, call_count
        finally:
            release_first.set()
            server.shutdown()
            worker.join(5)
            if worker.is_alive():
                raise AssertionError("synthetic model did not shut down")


class TaskAlertContentionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-task-alert-contention-")))
        self.db = root / "assistant.sqlite"

    def request(self, port, path, payload=None, expected=200):
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
            connection.request("POST" if payload is not None else "GET", path,
                               None if payload is None else json.dumps(payload).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, expected, data)
            return data

    def _queue(self, port, label):
        # Text-only uses the same worker terminal writer and notification
        # trigger, without giving a model access to unverified attachments.
        return self.request(port, "/api/tasks", {"instruction": label, "expected": 0}, 201)["batch_id"]

    def _status(self, port, key):
        return self.request(port, "/api/tasks/" + key)

    def _terminal(self, port, key, timeout=4):
        deadline = monotonic() + timeout
        while True:
            row = self._status(port, key)
            if row["state"] in {"complete", "failed"} or monotonic() >= deadline:
                return row
            sleep(.025)

    def _alerts(self, port):
        return self.request(port, "/api/assistant")["alerts"]

    def test_timed_out_service_closes_owned_sqlite_before_fixture_returns(self):
        entered, release = Event(), Event()

        def delayed_store(*args, **kwargs):
            # The real Workbench owns its DB and service lease already,
            # but serve() has not yet reached its pre-ready stdout marker.
            entered.set()
            if not release.wait(30):
                raise AssertionError("test did not release startup")
            return AssistantStore(*args, **kwargs)

        with (patch("server.AssistantStore", new=delayed_store),
              patch(f"{__name__}._ObserveWorkerLock") as probe):
            with self.assertRaisesRegex(TimeoutError, "startup timed out; worker stack:"):
                with _service(self.db, 1234, Event(), _startup_timeout=0,
                              _startup_barrier=(entered, release)):
                    self.fail("timed-out startup was published")
            self.assertTrue(entered.is_set())
            self.assertTrue(release.is_set())
            probe.assert_not_called()

        # No model POST. Verify a fresh start on the same DB and its actual
        # HTTP status, then delete it; Windows rejects unlink of any open DB.
        with _service(self.db, 1234) as (port, _):
            self.assertEqual(self._alerts(port), [])
        self.db.unlink()

    def test_transient_writer_does_not_lose_once_only_alert_or_stop_worker(self):
        first_entered, release_first, write_blocked = Event(), Event(), Event()
        with _model(first_entered, release_first) as (model_port, call_count):
            with _service(self.db, model_port, write_blocked) as (port, probe):
                first = self._queue(port, "合成短暂写锁任务")
                try:
                    self.assertTrue(first_entered.wait(5), "first synthetic model call did not begin")
                    self.assertEqual(self._status(port, first)["state"], "running")
                    self.assertEqual(self._alerts(port), [])
                    # Another local connection owns the writer lock for one
                    # specific, observed terminal commit attempt.
                    with closing(sqlite3.connect(self.db, isolation_level=None)) as writer:
                        writer.execute("BEGIN IMMEDIATE")
                        try:
                            release_first.set()
                            self.assertTrue(write_blocked.wait(5), "did not reproduce real SQLite contention")
                        finally:
                            writer.rollback()
                finally:
                    release_first.set()

                complete = self._terminal(port, first)
                observed = self._alerts(port)
                self.assertEqual(complete["state"], "complete",
                                 f"after SQLite lock code {probe.observed_code}: "
                                 f"state={complete['state']}, model_calls={call_count()}, alerts={len(observed)}")
                self.assertIsNotNone(complete["result"])
                [first_alert] = observed
                self.assertEqual((first_alert["id"], first_alert["task_id"], first_alert["outcome"]),
                                 ("task:" + first, first, "complete"))
                self.assertEqual(call_count(), 1, "recovering persistence must not replay the model")
                self.request(port, "/api/assistant/alerts", {"id": first_alert["id"], "dismiss": True})

                second = self._queue(port, "合成后续任务")
                self.assertEqual(self._terminal(port, second)["state"], "complete")
                [second_alert] = self._alerts(port)
                self.assertEqual((second_alert["task_id"], second_alert["outcome"]), (second, "complete"))
                self.assertEqual(call_count(), 2)

            with _service(self.db, model_port) as (port, _):
                self.assertEqual(self._alerts(port), [second_alert])
                self.assertEqual(self._status(port, first)["state"], "complete")
                self.assertEqual(self._status(port, second)["state"], "complete")
                self.assertEqual(call_count(), 2, "reopen must not replay either completed task")

    def test_prolonged_lock_preserves_unsettled_row_but_resumes_other_jobs(self):
        entered, release, lock_error = Event(), Event(), Event()
        with _model(entered, release) as (model_port, call_count):
            with _service(self.db, model_port, lock_error) as (port, probe):
                first = self._queue(port, "合成超时任务")
                try:
                    self.assertTrue(entered.wait(5))
                    second = self._queue(port, "写锁前已排队的下一项")
                    self.assertEqual(self._status(port, second)["state"], "queued")
                    with self.assertLogs("server", level="WARNING") as report, closing(
                            sqlite3.connect(self.db, isolation_level=None)) as writer:
                        writer.execute("BEGIN IMMEDIATE")
                        try:
                            release.set()
                            self.assertTrue(lock_error.wait(5))
                            self.assertTrue(probe.readiness_blocked.wait(6),
                                            "settlement did not reach its bounded writer-readiness pause")
                        finally:
                            writer.rollback()
                    self.assertTrue(any("重启服务将标记为中断" in line for line in report.output))
                finally:
                    release.set()

                self.assertEqual(self._terminal(port, second)["state"], "complete")
                uncertain = self._status(port, first)
                self.assertEqual(uncertain["state"], "running")
                self.assertIsNone(uncertain["result"])
                [only] = self._alerts(port)
                self.assertEqual((only["task_id"], only["outcome"]), (second, "complete"))
                self.assertEqual(call_count(), 2)
                self.request(port, "/api/assistant/alerts", {"id": only["id"], "dismiss": True})

            with _service(self.db, model_port) as (port, _):
                restarted = self._status(port, first)
                self.assertEqual(restarted["state"], "failed")
                self.assertIsNone(restarted["result"])
                self.assertIn("上次服务中断", restarted["error"])
                [recovery] = self._alerts(port)
                self.assertEqual((recovery["task_id"], recovery["outcome"]), (first, "failed"))
                self.assertEqual(call_count(), 2)

    def test_retry_reconciles_an_already_committed_exact_result_once(self):
        entered, release = Event(), Event()
        release.set()
        with _model(entered, release) as (model_port, call_count):
            with _service(self.db, model_port, Event(), lose_commit_receipt=True) as (port, probe):
                first = self._queue(port, "合成提交回执丢失")
                self.assertTrue(probe.receipt_lost.wait(5))
                self.assertTrue(probe.reconciled.wait(5),
                                f"post-commit read not observed; terminal execute/return elapsed="
                                f"{probe.terminal_elapsed_ms}ms; worker_alive={probe.workbench.worker.is_alive()}")
                self.assertEqual(self._terminal(port, first)["state"], "complete")
                [first_alert] = self._alerts(port)
                self.assertEqual((first_alert["task_id"], first_alert["outcome"]), (first, "complete"))
                self.assertEqual(call_count(), 1)

                second = self._queue(port, "回执修复后的下一项")
                self.assertEqual(self._terminal(port, second)["state"], "complete")
                self.assertEqual({(a["task_id"], a["outcome"]) for a in self._alerts(port)},
                                 {(first, "complete"), (second, "complete")})
                self.assertEqual(len(self._alerts(port)), 2)
                self.assertEqual(call_count(), 2)

    def test_worker_stop_wakes_terminal_poll_without_waiting_for_held_writer(self):
        entered, release, lock_error = Event(), Event(), Event()
        with _model(entered, release) as (model_port, call_count):
            with _service(self.db, model_port, lock_error) as (port, probe):
                first = self._queue(port, "合成停止时的写锁")
                try:
                    self.assertTrue(entered.wait(5))
                    with closing(sqlite3.connect(self.db, isolation_level=None)) as writer:
                        writer.execute("BEGIN IMMEDIATE")
                        try:
                            release.set()
                            self.assertTrue(lock_error.wait(5))
                            # Exercise the same stop event as Workbench.close;
                            # the unrelated HTTP reminder thread is not part of
                            # the settlement wake latency assertion.
                            probe.workbench.stop.set()
                            probe.workbench.worker.join(timeout=2)
                            self.assertFalse(probe.workbench.worker.is_alive())
                        finally:
                            writer.rollback()
                finally:
                    release.set()
                self.assertEqual(self._status(port, first)["state"], "running")
                self.assertEqual(self._alerts(port), [])
                self.assertEqual(call_count(), 1)

    def test_non_contention_error_propagates_and_original_timeout_is_restored(self):
        # A direct harness uses native SQLite for connection configuration;
        # real lock/retry/reopen behavior is covered through HTTP above.
        owner = Workbench.__new__(Workbench)
        owner.lock, owner.stop = RLock(), Event()
        seen = []
        with closing(sqlite3.connect(":memory:")) as owner.db:
            owner.db.execute("PRAGMA busy_timeout=123")

            def storage_failure(db):
                seen.append(db.execute("PRAGMA busy_timeout").fetchone()[0])
                error = sqlite3.OperationalError("synthetic non-contention failure")
                error.sqlite_errorcode = sqlite3.SQLITE_IOERR
                raise error

            with self.assertRaisesRegex(sqlite3.OperationalError, "non-contention failure"):
                owner._short_worker_db_access(storage_failure)
            self.assertEqual(seen, [0])
            self.assertEqual(owner.db.execute("PRAGMA busy_timeout").fetchone()[0], 123)


if __name__ == "__main__":
    unittest.main()
