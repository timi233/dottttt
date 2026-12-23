"""Synthetic transcripts and exact generated Swift source; no Apple runtime."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from . import ios_foreground_launch_steps as s


CASE = "Test Case '-[RunnerUITests.RunnerUITests testForegroundFixture]'"
START, PASS, FAIL = CASE + " started.", CASE + " passed (1.2 seconds).", CASE + " failed (1.2 seconds)."
K = {"entry", "foreground", "visible"}


def mark(name):
    return (s.archive._MARK if name in K else s._DETAIL) + name


def log(*lines):
    return "\n".join(lines).encode("utf-8")


class LaunchSteps(unittest.TestCase):
    def test_actual_staged_swift_unchanged_except_for_allowlisted_flushed_points(self):
        with TemporaryDirectory() as temp:
            self.assertEqual(s.stage(temp).name, "RunnerProbe.xcodeproj")
            swift = (Path(temp) / "RunnerUITests.swift").read_bytes()
            marks = [row.strip() for row in swift.splitlines() if b"PA_XCTEST_STEP:" in row]
            self.assertEqual(marks, [f'print("{s._DETAIL}{name}"); fflush(stdout)'.encode()
                                     for anchor, name in s._POINTS])
            self.assertEqual(s.sha256(b"".join(row for row in swift.splitlines(True)
                                               if b"PA_XCTEST_STEP:" not in row)).hexdigest(), s._RUNNER)
            # A second call must never silently overwrite a prior project.
            with self.assertRaises(ValueError):
                s.stage(temp)

    def test_creation_launch_and_foreground_wait_distinguished_under_same_deadline(self):
        for n, outstanding in ((1, "begin_app_creation"), (2, "app_creation_return"),
                               (3, "synchronous_launch_return"), (4, "foreground_wait_result"),
                               (6, "marker_lookup_return"), (7, "marker_wait_and_checks")):
            with self.subTest(n=n):
                result = s.classify(log(START, *map(mark, s._PASS_ORDER[:n])), "deadline")
                self.assertEqual((result["last_observed"], result["next_unconfirmed"]),
                                 (s._PASS_ORDER[n - 1], outstanding))
                self.assertFalse(result["fixture_case_pass_observed"])

    def test_returned_false_distinct_from_no_return(self):
        for n, failure in ((4, "foreground_wait_failed"), (7, "marker_unavailable")):
            result = s.classify(log(START, *map(mark, s._PASS_ORDER[:n]), mark(failure), FAIL), "child_exit")
            self.assertEqual((result["last_observed"], result["next_unconfirmed"]),
                             (failure, "native_check_reported_false"))
            self.assertFalse(result["fixture_case_pass_observed"])

    def test_exact_native_marker_and_test_pass_do_not_override_child_exit_or_deadline(self):
        record = log(START, *map(mark, s._PASS_ORDER), PASS)
        for status in ("ok", "deadline", "child_exit"):
            self.assertEqual(s.classify(record, status)["fixture_case_pass_observed"], status == "ok")
        misses_pass = s.classify(log(START, *map(mark, s._PASS_ORDER)), "ok")
        self.assertFalse(misses_pass["fixture_case_pass_observed"])
        self.assertEqual(misses_pass["next_unconfirmed"], "xctest_case_pass_record")

    def test_unknown_duplicate_truncated_or_cross_case_cannot_be_promoted_or_echoed(self):
        marks = list(map(mark, s._PASS_ORDER))
        private = "reserved-local-path"
        for lines in ([START, *marks[:3], s._DETAIL + private], [START, marks[1]],
                      [START, *marks[:2], marks[1]], [START, *marks, "Test Suite 'x' started", PASS],
                      [START, marks[0], "Test Case '-[Other different]' started.", *marks[1:], PASS],
                      [START, *marks[:4], mark("foreground_wait_failed"), *marks[4:], PASS],
                      [START, s._DETAIL + "entry"], [START, *marks[:4], PASS],
                      [START, *marks, PASS, mark("visible")]):
            with self.subTest(lines=lines):
                self.assertEqual(s.classify(log(*lines), "ok"), {"scope": "unusable"})
        result = s.classify(log(private, START, marks[0]), "deadline")
        self.assertNotIn(private, repr(result))
        self.assertEqual(s.classify(b"x" * (s.archive._BOUND + 1), "ok"), {"scope": "unusable"})

    def test_old_archive_can_only_be_classified_as_entry_no_retroactive_launch_claim(self):
        result = s.classify(log(START, mark("entry")), "deadline")
        self.assertEqual(result["last_observed"], "entry")
        self.assertFalse(result["fixture_case_pass_observed"])
        # The actual previous archive is JSON only; no per-operation transcript exists.
        before = s.classify(b"no case start or operation record", "deadline")
        self.assertEqual(before["next_unconfirmed"], "xctest_case_start")
