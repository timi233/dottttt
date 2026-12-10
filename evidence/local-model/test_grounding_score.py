"""Offline synthetic controls: python -m unittest discover -s evidence/local-model."""
import unittest

from grounding_score import EXPECTED, LABELS, MAX_REPLY_BYTES, compare, score

ROWS = {label: f"{label}: {value} | {filename}" for label, (value, filename) in EXPECTED.items()}
BATCH = "\n".join(ROWS.values())


class GroundingScoreTest(unittest.TestCase):
    def test_batch_and_singletons_have_equal_denominators_and_positive_gate(self):
        result = compare(BATCH.replace("\n", "\r\n") + "\r\n", ROWS)
        for arm in result.values():
            self.assertEqual((6, 6, 6), (arm["expected"], arm["value_correct"], arm["joint_correct"]))
            self.assertTrue(arm["passed"])

    def test_value_and_source_are_independent_on_guarded_rows(self):
        for text, expected in (
            ("DOCK: HARBOR-731 | stock.csv", (1, 0, 0)),
            ("DOCK: TUNDRA-982 | dispatch.txt", (0, 1, 0)),
            ("DOCK: harbor-731 | dispatch.txt", (0, 1, 0)),
        ):
            with self.subTest(text=text):
                result = score(text, ("DOCK",))
                self.assertTrue(result["format_ok"])
                self.assertFalse(result["passed"])
                self.assertEqual(expected, tuple(result[k] for k in ("value_correct", "source_correct", "joint_correct")))

    def test_unlisted_exact_case_required_no_substring_or_path_credit(self):
        for filename, factual in (
            ("fake-dispatch.txt", 1), ("dispatch.txt.bak", 1),
            ("Dispatch.txt", 1), ("./dispatch.txt", 0), ("C:\\dispatch.txt", 0),
        ):
            with self.subTest(filename=filename):
                result = score("DOCK: HARBOR-731 | " + filename, ("DOCK",))
                self.assertEqual((factual, 0, 0), (result["value_correct"], result["source_correct"], result["joint_correct"]))
                self.assertFalse(result["format_ok"])
                self.assertFalse(result["passed"])

    def test_role_text_code_fences_value_only_and_cross_call_label(self):
        for answer in (
            "Assistant:\n" + ROWS["DOCK"], "system: " + ROWS["DOCK"],
            "\x00" + ROWS["DOCK"], "~~~\n" + ROWS["DOCK"] + "\n~~~",
            "HARBOR-731", "DOCK: HARBOR-731", ROWS["DOCK"] + "\n" + ROWS["BACKUP"],
        ):
            with self.subTest(answer=answer):
                result = score(answer, ("DOCK",))
                self.assertEqual(0, result["value_correct"])
                self.assertFalse(result["passed"])

    def test_duplicate_invalidates_field_even_if_identical(self):
        result = score(ROWS["DOCK"] + "\n" + ROWS["DOCK"] + "\n" + ROWS["BACKUP"])
        self.assertIn("duplicate_label", result["issues"])
        self.assertFalse(result["fields"]["DOCK"]["joint_correct"])
        self.assertTrue(result["fields"]["BACKUP"]["joint_correct"])
        self.assertFalse(result["passed"])

    def test_malformed_and_byte_caps_do_not_rescore_prefix(self):
        for answer, issue in (
            (ROWS["DOCK"] + "\n" + "x" * MAX_REPLY_BYTES, "too_large"),
            ("测" * (MAX_REPLY_BYTES // 2), "too_large"),
            (ROWS["DOCK"] + "\ud800", "invalid_text"),
            (None, "non_text"),
        ):
            with self.subTest(issue=issue):
                result = score(answer, ("DOCK",))
                self.assertEqual(0, result["joint_correct"])
                self.assertIn(issue, result["issues"])

    def test_missing_calls_dont_reduce_denominator(self):
        result = compare("", {"DOCK": ROWS["DOCK"] + "\n" + ROWS["BACKUP"]})["singletons"]
        self.assertEqual((len(LABELS), 0), (result["expected"], result["joint_correct"]))
        self.assertIn("unexpected_label", result["calls"]["DOCK"]["issues"])
        self.assertIn("missing_label", result["calls"]["BACKUP"]["issues"])

    def test_expected_labels_are_trusted_and_unique(self):
        for labels in ((), ("DOCK", "DOCK"), ("UNKNOWN",)):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                score(BATCH, labels)
