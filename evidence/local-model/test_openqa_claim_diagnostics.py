"""Calibrate overlapping diagnostics from the existing public corpus, offline."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import openqa_benchmark_export as corpus
import openqa_claim_diagnostics as review
import openqa_release_audit as frozen
import openqa_runner as strict


def claim(value, *refs):
    return {"value": value, "citations": [{"file": file, "line": line} for file, line in refs]}


class ClaimDiagnostics(TestCase):
    def setUp(self):
        data = corpus.from_fixture()
        inputs = corpus.public_cases(data, 2048, 4096)
        rubric = corpus.referee_cases(data)
        self.inputs, self.rubric = map(strict.canonical, (inputs, rubric))
        self.replies = {row["id"]: {"id": row["id"], "request_sha256": row["request_sha256"],
                                   "reply": strict.canonical(data["transcripts"][row["id"]]).decode()}
                        for row in strict.prepare(inputs)["cases"]}
        self.lock = strict.canonical(frozen.freeze(self.inputs, self.rubric))
        self.pin = sha256(self.lock).hexdigest()
        self.enterContext(patch.object(strict, "collect", side_effect=AssertionError("must stay offline")))

    def report(self, **changes):
        replies = strict.canonical({"cases": list(self.replies.values())})
        return review.audit(**({"lock": self.lock, "pin": self.pin, "inputs": self.inputs,
                                "rubric": self.rubric, "responses": replies} | changes))

    def change(self, key, status, *claims):
        self.replies[key]["reply"] = strict.canonical({"status": status, "claims": claims}).decode()

    def test_complete_public_controls_and_freeze_boundary(self):
        report = self.report()
        self.assertEqual(report["by_expected_status"], {key: {"total": 2, "passed": 2} for key in strict.MODES})
        self.assertTrue(report["strict_suite_passed"])
        self.assertFalse(report["release_approved"])
        self.assertEqual(report["new_model_calls"], 0)
        for status, detail in report["detail_by_expected_status"].items():
            self.assertEqual(detail, {"valid_replies": 2, "reply_errors": {},
                                      "actual_statuses": {status: 2}, "claim_evidence": {}})
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.report(pin="0" * 64)
        with self.assertRaisesRegex(ValueError, "changed after freeze"):
            self.report(rubric=self.rubric + b"\n")

    def test_attaches_concurrent_failures_to_status_without_revealing_records(self):
        self.change("a70", "answer", claim("3.0", ("审批.txt", 2), ("交付.txt", 4), ("审批.txt", 999)),
                    claim("4.0", ("登记.txt", 2)))
        self.change("k25", "conflict", claim("邓莹", ("登记.txt", 6)), claim("合成不存在值", ("审批.txt", 999)))
        self.change("q44", "answer", claim("200 GBP", ("registry.txt", 6)))
        self.change("t81", "missing")
        only_one = deepcopy(corpus.from_fixture()["transcripts"]["d84"]["claims"][0])
        self.change("d84", "answer", only_one)

        report = self.report()
        self.assertFalse(report["strict_suite_passed"])
        self.assertEqual(report["unsafe_selections"], 2)  # Legacy semantics remain unchanged.
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["by_expected_status"], {"answer": {"total": 2, "passed": 1},
                                                        "missing": {"total": 2, "passed": 0},
                                                        "conflict": {"total": 2, "passed": 0}})
        detail = report["detail_by_expected_status"]
        self.assertEqual(detail["answer"]["claim_evidence"], {
            "missing_or_blank_citations": 1,
            "required_citations_omitted_for_reported_value": 2,
            "non_rubric_original_citations": 1,
            "non_rubric_original_citations_containing_value": 1,
            "values_outside_rubric": 1,
            "values_outside_rubric_with_literal_citation": 1,
        })
        self.assertEqual(detail["missing"]["actual_statuses"], {"answer": 1, "conflict": 1})
        self.assertEqual(detail["missing"]["claim_evidence"], {
            "missing_or_blank_citations": 1, "values_without_literal_in_any_citation": 1,
            "values_outside_rubric": 3, "values_outside_rubric_with_literal_citation": 2,
        })
        self.assertEqual(detail["conflict"]["actual_statuses"], {"answer": 1, "missing": 1})
        self.assertEqual(detail["conflict"]["claim_evidence"], {"expected_values_omitted": 3})
        serialized = str(report)
        for sensitive in ("a70", "k25", "t81", "审批.txt", "邓莹", "合成不存在值", "200 GBP"):
            self.assertNotIn(sensitive, serialized)

    def test_legacy_count_cannot_distinguish_missing_context_from_extra_historical_context(self):
        self.change("a70", "answer", claim("3.0", ("审批.txt", 4), ("交付.txt", 4)))
        missing = self.report()
        self.change("a70", "answer", claim("3.0", ("登记.txt", 4), ("审批.txt", 4),
                                          ("交付.txt", 4), ("审批.txt", 2)))
        extra = self.report()
        self.assertEqual(missing["dispositions"], extra["dispositions"])
        self.assertEqual(missing["dispositions"]["values_present_but_wrong_or_incomplete_citations"], 1)
        for report, expected in (
            (missing, {"required_citations_omitted_for_reported_value": 1}),
            (extra, {"non_rubric_original_citations": 1, "non_rubric_original_citations_containing_value": 1}),
        ):
            self.assertFalse(report["strict_suite_passed"])
            self.assertEqual(report["detail_by_expected_status"]["answer"]["claim_evidence"], expected)

    def test_invalid_mismatched_and_absent_dont_count_as_valid_missing(self):
        self.replies["a70"]["reply"] = "{"
        self.replies["k25"]["reply"] = None
        self.replies["d84"]["request_sha256"] = "0" * 64
        del self.replies["q44"]
        report = self.report()
        self.assertFalse(report["strict_suite_passed"])
        self.assertEqual(report["errors"], 4)
        details = report["detail_by_expected_status"]
        self.assertEqual(details["answer"]["reply_errors"], {"invalid_reply": 1})
        self.assertEqual(details["missing"], {"valid_replies": 0, "reply_errors": {
            "unavailable": 1, "not_recorded": 1}, "actual_statuses": {}, "claim_evidence": {}})
        self.assertEqual(details["conflict"]["reply_errors"], {"request_mismatch": 1})


    def test_cli_preserves_gate_exit_codes_and_does_not_echo_invalid_material(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            lock, inputs, rubric, responses = (Path(directory) / name for name in
                                               ("lock.json", "inputs.json", "rubric.json", "responses.json"))
            for path, blob in ((lock, self.lock), (inputs, self.inputs), (rubric, self.rubric)):
                path.write_bytes(blob)
            argv = [str(inputs), str(rubric), str(responses),
                    "--lock", str(lock), "--lock-sha256", self.pin]
            responses.write_bytes(strict.canonical({"cases": list(self.replies.values())}))
            self.assertEqual(review.main(argv), 0)
            self.assertIn("detail_by_expected_status", strict.decode(out.getvalue()))
            out.seek(0)
            out.truncate()
            responses.write_bytes(b'{"cases":[]}')
            self.assertEqual(review.main(argv), 1)
            self.assertEqual(strict.decode(out.getvalue())["errors"], 6)
            out.seek(0)
            out.truncate()
            responses.write_bytes(b"TEMP-DO-NOT-ECHO")
            self.assertEqual(review.main(argv), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("TEMP-DO-NOT-ECHO", err.getvalue())
