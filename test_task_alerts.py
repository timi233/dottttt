"""Change-triggered local task notices: exercise the actual loopback HTTP entry points."""
import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from threading import Thread
import time
from traceback import extract_stack, format_exception
import unittest
from unittest.mock import patch

from server import serve


class _CancelledFixtureStart(Exception):
    pass


@contextmanager
def running_httpd(db, *, _startup_timeout=30, _shutdown_timeout=30, _prepare=None,
                  _startup_barrier=None, **options):
    completed, gate = threading.Event(), threading.Lock()
    server, failure, cancelled = None, None, False

    def ready(app):
        nonlocal server
        with gate:
            if cancelled:
                # serve() has opened its resources, but hasn't entered its
                # request loop yet. Let it unwind and close them on this thread.
                raise _CancelledFixtureStart
        if _prepare is not None:
            _prepare(app)  # Test-only instrumentation; never hold the lifecycle gate here.
        with gate:
            if cancelled:
                raise _CancelledFixtureStart
            server = app
            completed.set()

    def boot():
        nonlocal failure
        try:
            serve(db, 0, on_ready=ready, **options)
        except _CancelledFixtureStart:
            pass
        except Exception as exc:
            # Preserve the startup diagnostic without retaining live SQLite
            # objects through the worker's exception traceback.
            failure = "".join(format_exception(exc))
        finally:
            completed.set()

    worker = Thread(target=boot, daemon=True)
    worker.start()
    try:
        if _startup_barrier is not None:
            entered, _ = _startup_barrier
            if not entered.wait(_shutdown_timeout):
                raise AssertionError("Test service did not reach its startup barrier")
        if not completed.wait(_startup_timeout):
            with gate:
                cancelled = True
            frame = sys._current_frames().get(worker.ident)
            # Test fixture only. No local variables, absolute paths or SQLite
            # connection objects escape into the diagnostic.
            stack = " → ".join(f"{Path(item.filename).name}:{item.lineno} {item.name}"
                               for item in extract_stack(frame)[-8:]) if frame is not None else "worker exited"
            del frame
            raise TimeoutError(f"Local service startup timed out; worker stack: {stack}")
        if failure is not None:
            raise RuntimeError(f"Local service failed:\n{failure}")
        if server is None:
            raise RuntimeError("Local service exited before readiness")
        yield server
    finally:
        # Either ready() won and published a server we must shut down, or
        # cancellation won and ready() cannot start the HTTP loop later.
        with gate:
            cancelled = True
        if _startup_barrier is not None:
            _, release = _startup_barrier
            release.set()
        if server is not None and worker.is_alive():
            server.shutdown()
        worker.join(timeout=_shutdown_timeout)
        if worker.is_alive():
            raise AssertionError("Local service did not shut down")
        if server is not None and failure is not None:
            raise RuntimeError(f"Local service failed after readiness:\n{failure}")


@contextmanager
def running_service(db, **options):
    with running_httpd(db, **options) as app:
        yield app.server_port


@contextmanager
def failing_model():
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        finally:
            server.shutdown()
            worker.join(timeout=5)


class ServiceFixtureLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "fixture.sqlite"

    def assert_usable_again(self):
        with running_service(self.db) as port:
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
                connection.request("GET", "/api/assistant")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
        # Windows refuses removal with any remaining SQLite handle.
        self.db.unlink()

    def test_reports_startup_error_instead_of_unexplained_ready_timeout(self):
        with patch("server.AssistantAPI", side_effect=OSError("synthetic initialization failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic initialization failure"):
                with running_service(self.db):
                    self.fail("failed startup is not a running service")
        self.assert_usable_again()

    def test_timed_out_start_joins_late_worker_before_reopening_workspace(self):
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()
        servers = []

        real_serve = serve

        def delayed_service(db, port, *, on_ready, **options):
            def delayed_ready(server):
                servers.append(server)
                entered.set()
                if not release.wait(10):
                    raise AssertionError("test did not release late startup")
                on_ready(server)
            try:
                real_serve(db, port, on_ready=delayed_ready, **options)
            finally:
                exited.set()

        # The zero deadline is checked only after the real server owns
        # its socket and stores; teardown releases the held readiness call.
        with patch(f"{__name__}.serve", new=delayed_service):
            with self.assertRaisesRegex(TimeoutError, "Local service startup timed out"):
                with running_service(self.db, _startup_timeout=0,
                                     _startup_barrier=(entered, release)):
                    self.fail("late startup is not a running service")
        self.assertTrue(exited.is_set())
        [server] = servers
        self.assertEqual(server.socket.fileno(), -1)
        self.assert_usable_again()


    def test_failed_barrier_releases_and_joins_worker(self):
        release, exited = threading.Event(), threading.Event()

        class MissingBarrier:
            def wait(self, _):
                return False

        def delayed_service(_db, _port, *, on_ready, **options):
            if release.wait(5):
                exited.set()

        with patch(f"{__name__}.serve", new=delayed_service):
            with self.assertRaisesRegex(AssertionError, "did not reach its startup barrier"):
                with running_service(self.db, _startup_timeout=0,
                                     _startup_barrier=(MissingBarrier(), release)):
                    self.fail("missing barrier did not prevent publication")
        self.assertTrue(exited.is_set())


class TaskAlertsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "assistant.db"

    def request(self, port, path, payload=None, expected=200):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST" if payload is not None else "GET", path,
                               None if payload is None else json.dumps(payload).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            data = json.loads(response.read())
            self.assertEqual(expected, response.status, data)
            return data
        finally:
            connection.close()

    def new_task(self, port, label="核对合成资料", expected=1):
        return self.request(port, "/api/tasks", {"instruction": label, "expected": expected}, 201)["batch_id"]

    def upload(self, port, key, n=1):
        return self.request(port, f"/api/tasks/{key}/files", {
            "event_id": f"event-{n}", "filename": f"fixture-{n}.txt",
            "data": base64.b64encode(f"synthetic {n}\n".encode()).decode(),
        })

    def outcome(self, port, key, code, *, worker_at_timeout=None):
        end = time.monotonic() + 5
        reads, last = 0, "not observed"
        while time.monotonic() < end:
            row = self.request(port, "/api/tasks/" + key)
            reads += 1
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], code)
                return row
            last = row["state"] if row["state"] in ("collecting", "queued", "running") else "unrecognized"
            time.sleep(.02)
        # Report only this task's existing reads, never an extra read/write.
        # The service worker's sampled stack is not proof it owns this task.
        detail = f"; service worker at deadline: {worker_at_timeout()}" if worker_at_timeout else ""
        self.fail(f"Task did not finish in five seconds; completed GETs={reads}; "
                  f"last observed state={last}{detail}")

    def alerts(self, port):
        return self.request(port, "/api/assistant")["alerts"]

    def test_result_once_only_after_last_attachment_and_dismissal_persists(self):
        with running_service(self.db) as port:
            key = self.new_task(port, expected=2)
            self.upload(port, key)
            self.assertEqual(self.alerts(port), [])
            self.upload(port, key, n=2)
            self.assertEqual(len(self.outcome(port, key, "complete")["result"]["files"]), 2)
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], key)
            self.assertEqual(alert["outcome"], "complete")
            self.assertIn("核对合成资料", alert["text"])
            self.upload(port, key, n=2)
            self.assertEqual(self.alerts(port), [alert])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])
            self.request(port, "/api/assistant/alerts", {"id": alert["id"], "dismiss": True})
            self.assertEqual(self.alerts(port), [])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [])
            self.outcome(port, key, "complete")

    def test_failed_model_notifies_once_without_claiming_success_or_exposing_details(self):
        with failing_model() as model_url, running_service(self.db, model="fixture", model_url=model_url) as port:
            key = self.new_task(port, expected=0)
            self.assertIsNone(self.outcome(port, key, "failed")["result"])
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], key)
            self.assertEqual(alert["outcome"], "failed")
            self.assertIn("任务未完成", alert["text"])
            self.assertNotIn("model fixture", alert["text"])
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])

    def test_legacy_terminal_rows_are_not_backfilled_but_interruption_is_not_lost(self):
        with running_service(self.db) as port:
            legacy = self.new_task(port, "历史任务")
            current = self.new_task(port, "曾被中断")
        # Migration fixture: the old database had not installed the trigger.
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("DROP TRIGGER workbench_terminal_alert")
            connection.execute("UPDATE workbench_tasks SET outcome='complete' WHERE id=?", (legacy,))
            connection.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (current,))
        with running_service(self.db) as port:
            self.outcome(port, current, "failed")
            [alert] = self.alerts(port)
            self.assertEqual(alert["task_id"], current)
            self.assertEqual(alert["outcome"], "failed")
        with running_service(self.db) as port:
            self.assertEqual(self.alerts(port), [alert])

    def test_rolling_back_terminal_transition_rolls_back_the_alert(self):
        with running_service(self.db) as port:
            key = self.new_task(port, "事务回滚夹具")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (key,))
            connection.commit()
            connection.execute("UPDATE workbench_tasks SET outcome='complete' WHERE id=?", (key,))
            self.assertEqual(connection.execute(
                "SELECT outcome FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchone(), ("complete",))
            connection.rollback()
            self.assertIsNone(connection.execute(
                "SELECT id FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchone())
            self.assertEqual(connection.execute(
                "SELECT outcome FROM workbench_tasks WHERE id=?", (key,)).fetchone(), ("running",))
