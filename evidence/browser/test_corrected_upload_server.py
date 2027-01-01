"""One original request, controlled host boundaries, no browser retry or model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

from evidence.browser.corrected_upload_server import FirstUpload
from evidence.browser.corrected_upload_trace import check_corrected_upload
from evidence.browser.test_corrected_upload_trace import Events
import test_task_alerts as fixtures


class LateOutput(StringIO):
    def __init__(self):
        super().__init__()
        self.seen = Event()

    def write(self, text):
        count = super().write(text)
        if text.startswith("Corrected first upload after failed gate:"):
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
        with FirstUpload().observe(self.service, self.key) as host:
            other = self.client.new_task(self.port, "distinct disposable task", expected=3)
            self.assertEqual(self.client.upload(self.port, other)["ready"], 1)
            note = host.snapshot(failed=True)
            self.assertIn("handler not observed; receive transaction: operation not entered", note)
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
            with FirstUpload().observe(self.service, self.key) as host:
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
            with FirstUpload().observe(self.service, self.key) as host, redirect_stdout(LateOutput()) as log:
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
                # Ignore the other two corrected slots; no receive can replace
                # the timestamp or outcome for the ORIGINAL upload.
                self.assertEqual(self.client.upload(self.port, self.key, n=2)["ready"], 2)
                self.assertEqual(host.snapshot(), settled)
                self.assertNotIn(self.key, pending + log.getvalue())
