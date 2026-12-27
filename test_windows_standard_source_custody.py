"""Portable controls for the future observer; no Windows proof or filesystem writes."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch

from evidence.desktop import windows_standard_source_custody as gate


class ObserverAdmissionControls(unittest.TestCase):
    def test_native_profile_must_match_twice_and_failed_first_does_not_resample(self):
        sample = Mock(return_value=("ineligible_token", None))
        with self.assertRaisesRegex(gate.Refusal, "^standard_profile$"):
            gate.stable_profile(sample)
        self.assertEqual(sample.call_count, 1)
        sample = Mock(side_effect=[(gate.standard.MATCH, ("one",)), (gate.standard.MATCH, ("two",))])
        with self.assertRaisesRegex(gate.Refusal, "^standard_profile$"):
            gate.stable_profile(sample)
        sample = Mock(side_effect=[(gate.standard.MATCH, ("same",)), (gate.standard.MATCH, ("same",))])
        self.assertEqual(gate.stable_profile(sample), ("same",))

    def test_no_validated_admission_never_opens_native_profile(self):
        with patch.object(gate, "admit", side_effect=gate.Refusal("admission")), \
                patch.object(gate.standard, "_Windows",
                             side_effect=AssertionError("must not look at native profile")) as native, \
                redirect_stdout(StringIO()) as capture:
            result = gate.main(["--commit", "a" * 40, "--preflight-only"])
        self.assertEqual(result, 2)
        native.assert_not_called()
        self.assertEqual(json.loads(capture.getvalue()), {"result": "blocked", "gate": "admission"})


class ObserverLifecycleControls(unittest.TestCase):
    def setUp(self):
        self.path = Path("fixture") / "stage"
        self.record = gate.Phase(self.path)
        self.rows = ((self.path, 1, (11, 21)), (self.path / gate._LEASE, 2, (11, 22)),
                     (self.path / gate._APP, 3, (11, 23)))

    def test_refuses_handle_swap_collision_and_unexpected_leaf(self):
        self.record.record(self.rows[:2])
        for rows in (
                (self.rows[0], (self.rows[1][0], 7, self.rows[1][2]), self.rows[2]),
                (self.rows[0], self.rows[1], (self.rows[2][0], 2, self.rows[2][2])),
                (self.rows[0], self.rows[1], (self.path / "sessions.sqlite", 3, self.rows[2][2]))):
            with self.subTest(rows=rows), self.assertRaisesRegex(gate.Refusal, "^scope_identity$"):
                self.record.record(rows)
        self.record.record(self.rows)
        self.assertEqual(self.record.handles, self.rows)

    def test_refuses_release_with_actual_open_sqlite_and_early_or_reordered_release(self):
        self.record.record(self.rows)
        first, second = [sqlite3.connect(":memory:") for _ in range(2)]
        try:
            self.record.connections = [first, second]
            with self.assertRaisesRegex(gate.Refusal, "^close_order$"):
                self.record.next_release(2)
            first.close()
            with self.assertRaisesRegex(gate.Refusal, "^close_order$"):
                self.record.next_release(2)
            second.close()
            for index in (2, 1, 0):
                with self.assertRaisesRegex(gate.Refusal, "^close_order$"):
                    self.record.next_release((index + 1) % 3)
                self.record.next_release(index)
                self.record.released.append(index)
            self.record.complete(2)
            with self.assertRaisesRegex(gate.Refusal, "^close_order$"):
                self.record.complete(5)
        finally:
            first.close()
            second.close()


if __name__ == "__main__":
    unittest.main()
