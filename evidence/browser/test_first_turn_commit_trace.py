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
