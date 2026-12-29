"""No payload or retries in the existing-request failure diagnostic."""
from contextlib import redirect_stdout
from io import StringIO
import sqlite3
from unittest import TestCase

from evidence.browser.first_turn_commit_trace import AdmissionOutcome


class AdmissionOutcomeTests(TestCase):
    def test_original_success_returns_unchanged_with_no_early_output(self):
        probe = AdmissionOutcome()
        marker = object()
        with redirect_stdout(StringIO()) as log:
            self.assertIs(probe.observe(lambda: marker), marker)
            self.assertEqual(probe.after_failure(), "begin_turn returned")
        self.assertEqual(log.getvalue(), "")

    def test_late_original_error_is_same_exception_and_logs_only_its_fixed_category(self):
        for code, label in [(sqlite3.SQLITE_BUSY, "SQLITE_BUSY"), (sqlite3.SQLITE_LOCKED, "SQLITE_LOCKED"),
                            (sqlite3.SQLITE_READONLY, "other SQLite error")]:
            with self.subTest(result=label):
                probe, calls = AdmissionOutcome(), []
                error = sqlite3.OperationalError("private fixture details")
                error.sqlite_errorcode = code
                def original():
                    calls.append(True)
                    self.assertEqual(probe.after_failure(), "pending; not waiting")
                    raise error
                with redirect_stdout(StringIO()) as log, self.assertRaises(sqlite3.OperationalError) as result:
                    probe.observe(original)
                self.assertIs(result.exception, error)
                self.assertEqual(calls, [True])
                self.assertEqual(log.getvalue(), "First keyboard admission after failed assertion: " + label + "\n")
                self.assertEqual(probe.after_failure(), label)

    def test_reporting_missing_entry_cannot_start_or_retry_anything(self):
        self.assertEqual(AdmissionOutcome().after_failure(), "not entered")


class LostReplyLatencyTests(TestCase):
    @staticmethod
    def timed(*ticks):
        # Deliberately nonzero epoch. Nothing about the clock's origin or
        # callback arguments may appear in a failure report.
        ticks = iter(987_654_321_000_000 + t * 1_000_000 for t in ticks)
        return AdmissionOutcome(lost_reply=True, clock_ns=lambda: next(ticks))

    def test_pending_at_assertion_then_late_return(self):
        probe = self.timed(0, 37, 5010, 5417)
        marker, calls = object(), []
        probe.on_dispatch()
        def original(payload):
            calls.append(payload)
            self.assertEqual(probe.after_failure(), "pending; not waiting; dispatch-to-assertion=5010ms"
                             "; dispatch-to-entry=37ms; entry-to-assertion=4973ms")
            self.assertEqual(log.getvalue(), "")
            return marker
        with redirect_stdout(StringIO()) as log:
            self.assertIs(probe.observe(original, "must-not-appear"), marker)
        self.assertEqual(calls, ["must-not-appear"])
        self.assertEqual(log.getvalue(), "Lost receipt admission after failed assertion: begin_turn returned"
                         "; dispatch-to-assertion=5010ms; dispatch-to-entry=37ms; entry-to-assertion=4973ms"
                         "; entry-to-exit=5380ms; assertion-to-exit=407ms\n")

    def test_completed_call_silent_even_when_assertion_fails_later(self):
        probe = self.timed(11, 12, 15, 53)
        with redirect_stdout(StringIO()) as log:
            probe.on_dispatch()
            probe.on_dispatch()  # does not reset the origin or take another sample
            self.assertEqual(probe.observe(lambda: 23), 23)
            for _ in range(2):  # first failure timestamp is stable
                self.assertEqual(probe.after_failure(), "begin_turn returned; dispatch-to-assertion=42ms"
                                 "; dispatch-to-entry=1ms; entry-to-assertion=41ms; entry-to-exit=3ms")
        self.assertEqual(log.getvalue(), "")

    def test_no_admission_does_not_imply_zero_duration(self):
        probe = self.timed(8, 72)
        with redirect_stdout(StringIO()) as log:
            probe.on_dispatch()
            self.assertEqual(probe.after_failure(), "not entered; dispatch-to-assertion=64ms")
        self.assertEqual(log.getvalue(), "")

    def test_late_error_preserves_exception_and_does_not_log_its_message(self):
        probe = self.timed(0, 1, 2, 7)
        error = RuntimeError("private synthetic text")
        probe.on_dispatch()
        self.assertEqual(probe.after_failure(), "not entered; dispatch-to-assertion=1ms")
        def original():
            raise error
        with redirect_stdout(StringIO()) as log, self.assertRaises(RuntimeError) as raised:
            probe.observe(original)
        self.assertIs(raised.exception, error)
        self.assertEqual(log.getvalue(), "Lost receipt admission after failed assertion: non-SQLite error"
                         "; dispatch-to-assertion=1ms; dispatch-to-entry=2ms; entry-to-exit=5ms; assertion-to-exit=6ms\n")
