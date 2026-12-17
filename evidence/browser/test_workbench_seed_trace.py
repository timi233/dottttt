"""Offline checks for the source-backed keyboard suite's failure diagnostic."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from evidence.browser.workbench_seed_trace import WorkbenchSeedTrace
from server import Handler
import test_task_alerts as fixtures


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
                probe.create(self.port, self.exact, expected=None, _client_timeout=.5)
            note, = failed.exception.__notes__
            self.assertIn("handler_dispatch=", note)
            self.assertIn("workbench_new_enter=", note)
            self.assertRegex(note, r"server\.py:\d+ new")
            self.assertNotIn("workbench_new_returned=", note)
            self.assertNotIn("response_201_enter=", note)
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
                    probe.create(self.port, self.exact, expected=None, _client_timeout=.5)
                self.assertTrue(entered.is_set())
                note, = failed.exception.__notes__
                self.assertIn("workbench_new_returned=", note)
                self.assertIn("response_201_enter=", note)
                self.assertNotIn("response_201_returned=", note)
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
                self.assertNotIn("workbench_new_enter=", note)
                self.assertNotIn(self.exact, note)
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
