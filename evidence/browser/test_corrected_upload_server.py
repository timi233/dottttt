"""Original corrected-batch requests, controlled host boundaries, no retry or model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, local
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

from evidence.browser.corrected_upload_server import CorrectedUploads
from evidence.browser.corrected_upload_trace import check_corrected_upload
from evidence.browser.test_corrected_upload_trace import Events
from server import Handler
import test_task_alerts as fixtures


class LateOutput(StringIO):
    def __init__(self):
        super().__init__()
        self.seen = Event()

    def write(self, text):
        count = super().write(text)
        if text.startswith("Corrected server-"):
            self.seen.set()
        return count


class CorrectedUploadHostTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.tmp / "private-upload-fixture.sqlite"
        self.service = self.enterContext(fixtures.running_httpd(self.db))
        self.port = self.service.server_port
        self.client = fixtures.TaskAlertsTests()
        self.key = self.client.new_task(self.port, "private synthetic instruction", expected=3)

    def test_absent_route_does_not_claim_upload_commit_or_privacy_leak(self):
        with CorrectedUploads().observe(self.service, self.key) as host:
            other = self.client.new_task(self.port, "distinct disposable task", expected=3)
            self.assertEqual(self.client.upload(self.port, other)["ready"], 1)
            note = host.snapshot(failed=True)
            self.assertEqual(note.count("handler not observed; receive transaction: operation not entered"), 3)
            self.assertNotIn(other, note)
            self.assertNotIn(self.key, note)

    def test_before_receive_stays_unknown_and_same_request_finishes_after_hooks_exit(self):
        entered, release = Event(), Event()
        core = self.service.workbench
        upload = core.upload
        def held(*args, **kw):
            entered.set()
            if not release.wait(5):
                raise AssertionError("controlled upload not released")
            return upload(*args, **kw)

        with ThreadPoolExecutor(1) as pool, patch.object(core, "upload", held), redirect_stdout(LateOutput()) as log:
            with CorrectedUploads().observe(self.service, self.key) as host:
                failed = AssertionError("original UI gate")
                uploads = []
                def click():
                    uploads.append(pool.submit(self.client.upload, self.port, self.key))
                def gate():
                    self.assertTrue(entered.wait(3))
                    raise failed
                try:
                    with self.assertRaises(AssertionError) as caught:
                        check_corrected_upload(Events(), "/redacted", click, gate, host_trace=host)
                    self.assertIs(caught.exception, failed)
                    note = failed.__notes__[-1]
                    for wanted in ("handler-enter=", "parsed-admit-enter=", "upload-enter=",
                                   "receive transaction: operation not entered"):
                        self.assertIn(wanted, note)
                    self.assertNotIn("receive-enter=", note)
                except BaseException:
                    release.set()
                    raise
            # No diagnostic hold/join: the observer scope has already exited.
            release.set()
            self.assertEqual([f.result(5)["ready"] for f in uploads], [1])
            self.assertTrue(log.seen.wait(3))
        self.assertIn("after failed gate:", log.getvalue())
        self.assertIn("receive transaction: commit returned", log.getvalue())
        self.assertIn("reply-200-return=", log.getvalue())
        for private in (self.key, str(self.tmp), "fixture-1.txt", "event-1", "private synthetic instruction"):
            self.assertNotIn(private, log.getvalue() + note)

    def test_record_distinguishes_real_pending_write_commit_from_later_status_read(self):
        # Only this control deliberately pins a real synthetic DB read snapshot.
        # Neither the observer nor the ordinary browser gate opens a reader.
        with ThreadPoolExecutor(1) as pool, closing(sqlite3.connect(self.db)) as blocker:
            blocker.execute("BEGIN")
            blocker.execute("SELECT 1 FROM batches LIMIT 1").fetchone()
            with CorrectedUploads().observe(self.service, self.key) as host, redirect_stdout(LateOutput()) as log:
                reply = pool.submit(self.client.upload, self.port, self.key)
                try:
                    deadline, tick = monotonic() + 3, Event()
                    while "inside commit" not in host.snapshot() and monotonic() < deadline:
                        tick.wait(.005)
                    pending = host.snapshot(failed=True)
                    self.assertIn("inside commit; cause unknown", pending)
                    self.assertNotIn("status-enter=", pending)
                finally:
                    blocker.rollback()
                self.assertEqual(reply.result(5)["ready"], 1)
                self.assertTrue(log.seen.wait(3))
                settled = host.snapshot()
                self.assertIn("commit returned", settled)
                self.assertIn("status-enter=", settled)
                self.assertIn("reply-200-return=", settled)
                # A subsequent original cannot overwrite the first ordinal.
                self.assertEqual(self.client.upload(self.port, self.key, n=2)["ready"], 2)
                self.assertEqual(host.snapshot().split("; server-2[", 1)[0],
                                 settled.split("; server-2[", 1)[0])
                self.assertNotIn(self.key, pending + log.getvalue())

    def test_second_stays_at_upload_while_third_finishes_out_of_order(self):
        entered, release = Event(), Event()
        wb = self.service.workbench
        upload = wb.upload
        def held(key, payload):
            if key == self.key and payload["event_id"] == "event-2":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("controlled second upload not released")
            return upload(key, payload)

        with (ThreadPoolExecutor(1) as pool, patch.object(wb, "upload", held),
              redirect_stdout(LateOutput()) as log):
            try:
                with CorrectedUploads().observe(self.service, self.key) as host:
                    self.assertEqual(self.client.upload(self.port, self.key)["ready"], 1)
                    second = pool.submit(self.client.upload, self.port, self.key, 2)
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(self.client.upload(self.port, self.key, 3)["ready"], 2)
                    # This deliberate fourth POST is a duplicate solely in the
                    # negative control, never in the browser gate or the observer.
                    self.assertEqual(self.client.upload(self.port, self.key, 1)["ready"], 2)
                    note = host.snapshot(failed=True)
                    first, rest = note.split("; server-2[", 1)
                    middle, third = rest.split("; server-3[", 1)
                    for text in (first, third):
                        self.assertIn("receive transaction: commit returned", text)
                        self.assertIn("status-enter=", text)
                    self.assertIn("upload-enter=", middle)
                    self.assertIn("operation not entered", middle)
                    self.assertNotIn("receive-enter=", middle)
                    self.assertNotIn("server-4", note)
            finally:
                release.set()
            self.assertEqual(second.result(5)["ready"], 3)
            # Other handlers may also finish writing after the assertion;
            # await this request's own exit, strictly in the isolation control.
            deadline, tick = monotonic() + 3, Event()
            while "Corrected server-2 after failed gate:" not in log.getvalue() and monotonic() < deadline:
                tick.wait(.005)
            late = next(line for line in log.getvalue().splitlines()
                        if line.startswith("Corrected server-2 after failed gate:"))
            self.assertIn("receive transaction: commit returned", late)
            self.assertIn("reply-200-return=", late)
            self.assertIs(wb.upload, held)
            self.assertNotIn("_receive_to_batch", vars(wb.core))
            for private in (self.key, "fixture-2.txt", "event-3", str(self.db)):
                self.assertNotIn(private, note + late)

    def test_ordinary_and_observed_submit_have_same_three_dispatches_and_sql_operations(self):
        # Control-only counters: retain only the operation verb, on each
        # disposable HTTP worker. No trace callback is used by the observer.
        wb = self.service.workbench
        # Trace callback registration must not race SQLite work on either
        # shared connection. This counting control tests HTTP handlers, not
        # background job execution. The ordinary gate never stops its worker.
        wb.stop.set()
        wb.wake.set()
        wb.worker.join(timeout=3)
        self.assertFalse(wb.worker.is_alive())
        def run(key, traced):
            verbs, requests = [], []
            worker = local()
            def counted(original, method):
                def dispatch(handler):
                    if handler.server is not self.service:
                        return original(handler)
                    requests.append(method)
                    worker.row = []
                    verbs.append(worker.row)
                    try:
                        return original(handler)
                    finally:
                        del worker.row
                return dispatch

            with ExitStack() as stack:
                for conn in (wb.db, wb.core._db):
                    def verb(sql):
                        row = getattr(worker, "row", None)
                        if row is not None:
                            row.append(sql.split(None, 1)[0].upper())
                    conn.set_trace_callback(verb)
                    stack.callback(conn.set_trace_callback, None)
                for method in ("POST", "GET"):
                    name = "do_" + method
                    stack.enter_context(patch.object(Handler, name, counted(getattr(Handler, name), method)))
                with (CorrectedUploads().observe(self.service, key) if traced else nullcontext()) as host:
                    def click():
                        for i in (1, 2, 3):
                            self.assertEqual(self.client.upload(self.port, key, i)["ready"], i)
                    calls = []
                    check_corrected_upload(Events(), "/synthetic", click, lambda: calls.append("gate"),
                                           host_trace=host)
                    self.assertEqual(calls, ["gate"])
            self.assertEqual(requests, ["POST"] * 3)
            self.assertTrue(all("INSERT" in row and "COMMIT" in row for row in verbs))
            return verbs
        # Same shape and data, independent disposable batches.
        baseline = run(self.key, False)
        other = self.client.new_task(self.port, "private synthetic instruction", expected=3)
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(run(other, True), baseline)
        self.assertEqual(out.getvalue(), "")
