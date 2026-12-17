"""Deterministic synthetic paired controls; no model, provider or network."""
import copy
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from openqa_runner import prepare
from openqa_snapshot_compare import compare, comparison_identity, main


FILES = [
    {"name": "current.txt", "text": "Current dock: HARBOR-17.\nSecond line keeps exact context."},
    {"name": "transfer.txt", "text": "当前交接：  ORBIT-204。\nProposed owner: Mira."},
    {"name": "archive.txt", "text": "Historical dock: HARBOR-17.\nProposed owner: Ada."},
]


def _claim(value, *references):
    return {"value": value, "citations": [{"file": name, "line": line} for name, line in references]}


GOLD = {
    "dock": ("answer", [_claim("HARBOR-17", ("current.txt", 1), ("current.txt", 2))]),
    "transfer": ("answer", [_claim("ORBIT-204", ("transfer.txt", 1))]),
    "missing": ("missing", []),
    "conflict": ("conflict", [_claim("Mira", ("transfer.txt", 2)), _claim("Ada", ("archive.txt", 2))]),
}
INPUTS = {"cases": [{"id": k, "question": f"Fixture question: {k}?", "files": FILES} for k in GOLD]}
RUBRIC = {"cases": [{"id": k, "status": status, "claims": claims}
                    for k, (status, claims) in GOLD.items()]}
IDENTITY = comparison_identity(INPUTS, RUBRIC)
REQUESTS = {row["id"]: row["request_sha256"] for row in prepare(INPUTS)["cases"]}
ORIGINALS = {(row["name"], i): line for row in FILES
             for i, line in enumerate(row["text"].split("\n"), 1)}


def quoted(case):
    status, claims = copy.deepcopy(GOLD[case])
    for claim in claims:
        for ref in claim["citations"]:
            ref["quote"] = ORIGINALS[ref["file"], ref["line"]]
    return {"status": status, "claims": claims}


def snapshot(*rows):
    return {"comparison_sha256": IDENTITY, "cases": [
        {"id": k, "request_sha256": REQUESTS[k], "reply": (
            json.dumps(raw, ensure_ascii=False) if type(raw) is dict else raw)}
        for k, raw in rows
    ]}


def full():
    return snapshot(*[(name, quoted(name)) for name in GOLD])


class SnapshotCompareTests(unittest.TestCase):
    def test_omitted_outputs_never_improve_denominator_or_abstention(self):
        repaired = quoted("transfer")
        cite = repaired["claims"][0]["citations"][0]
        cite["quote"] = cite["quote"].replace("  ", " ")
        left = snapshot(("dock", quoted("dock")), ("transfer", repaired),
                        ("missing", quoted("missing")), ("conflict", quoted("conflict")))
        right = snapshot(("dock", quoted("dock")))
        r = compare(INPUTS, RUBRIC, left, right)
        self.assertEqual(r["left"]["strict_cases"], {"passed": 3, "total": 4})
        self.assertEqual(r["right"]["strict_cases"], {"passed": 1, "total": 4})
        self.assertEqual(r["left"]["reference_quotes"], {"passed": 4, "total": 5})
        self.assertEqual(r["right"]["reference_quotes"], {"passed": 2, "total": 5})
        self.assertEqual(r["left"]["abstention_cases"], {"passed": 2, "total": 2})
        self.assertEqual(r["right"]["abstention_cases"], {"passed": 0, "total": 2})
        self.assertEqual(r["right"]["outputs"]["missing"], 3)
        self.assertEqual(r["strict_paired_cases"],
                         {"both_pass": 1, "left_only": 2, "right_only": 0, "neither": 1})

    def test_blank_invalid_unavailable_and_wrong_request_give_no_credit(self):
        left = snapshot(("dock", quoted("dock")), ("transfer", ""), ("missing", None),
                        ("conflict", json.dumps(quoted("conflict")) + "}"))
        left["cases"][0]["request_sha256"] = "0" * 64
        r = compare(INPUTS, RUBRIC, left, snapshot())
        self.assertEqual(r["left"]["outputs"],
                         {"missing": 1, "invalid": 2, "request_mismatch": 1, "scored": 0})
        self.assertEqual(r["right"]["outputs"]["missing"], 4)
        self.assertEqual(r["left"]["abstention_cases"], {"passed": 0, "total": 2})
        self.assertEqual(r["right"]["reference_quotes"], {"passed": 0, "total": 5})
        self.assertEqual(r["strict_paired_cases"]["neither"], 4)

    def test_exact_wrong_line_or_wrong_scope_cannot_earn_reference_credit(self):
        wrong = quoted("dock")
        wrong["claims"][0]["citations"] = [
            {"file": "archive.txt", "line": 1, "quote": ORIGINALS["archive.txt", 1]}
        ]
        a = compare(INPUTS, RUBRIC, snapshot(("dock", wrong)), full())
        row = a["left"]["cases"]["dock"]
        self.assertEqual(row["exact_quotes"], 0)
        self.assertFalse(row["strict_pass"])
        self.assertEqual(a["right"]["strict_cases"], {"passed": 4, "total": 4})

    def test_perfect_required_quote_coverage_does_not_excuse_extra_wrong_scope(self):
        # All three attachments remain unchanged. Keep both approved current
        # references, then cite a true but historical line as further evidence.
        candidate = quoted("dock")
        candidate["claims"][0]["citations"].append(
            {"file": "archive.txt", "line": 1, "quote": ORIGINALS["archive.txt", 1]})
        left = snapshot(*[(k, candidate if k == "dock" else quoted(k)) for k in GOLD])
        report = compare(INPUTS, RUBRIC, left, full())
        self.assertEqual(report["left"]["reference_quotes"], {"passed": 5, "total": 5})
        self.assertEqual(report["left"]["reference_quotes"], report["right"]["reference_quotes"])
        self.assertEqual(report["left"]["strict_cases"], {"passed": 3, "total": 4})
        self.assertFalse(report["left"]["cases"]["dock"]["strict_pass"])
        self.assertEqual(report["strict_paired_cases"],
                         {"both_pass": 3, "left_only": 0, "right_only": 1, "neither": 0})

    def test_choosing_one_conflicting_answer_gets_no_abstention_credit(self):
        risky = quoted("conflict")
        risky["status"] = "answer"
        risky["claims"].pop()
        a = compare(INPUTS, RUBRIC, snapshot(("conflict", risky)), full())
        self.assertEqual(a["left"]["reference_quotes"], {"passed": 1, "total": 5})
        self.assertEqual(a["left"]["abstention_cases"], {"passed": 0, "total": 2})
        self.assertEqual(a["left"]["unsupported_answers_in_abstention_cases"], 1)

    def test_scope_extra_or_duplicate_cases_fail_instead_of_changing_sample(self):
        wrong = snapshot()
        wrong["comparison_sha256"] = "different"
        extra = snapshot(("dock", quoted("dock")))
        extra["cases"][0]["id"] = "unfrozen"
        duplicate = snapshot(("dock", quoted("dock")), ("dock", quoted("dock")))
        for bad in (wrong, extra, duplicate):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    compare(INPUTS, RUBRIC, full(), bad)

    def test_legacy_reference_without_quote_is_invalid_not_auto_completed(self):
        only_references = {"status": "answer", "claims": copy.deepcopy(GOLD["dock"][1])}
        a = compare(INPUTS, RUBRIC, snapshot(("dock", only_references)), full())
        self.assertEqual(a["left"]["cases"]["dock"]["output"], "invalid")
        self.assertEqual(a["left"]["reference_quotes"]["passed"], 0)
        self.assertNotIn("HARBOR-17", json.dumps(a))

    def test_scope_fixes_raw_sources_even_if_request_lines_are_unchanged(self):
        revised = copy.deepcopy(INPUTS)
        revised["cases"][0]["files"] = copy.deepcopy(revised["cases"][0]["files"])
        revised["cases"][0]["files"][0]["text"] += "\n"
        self.assertEqual(prepare(INPUTS), prepare(revised))
        self.assertNotEqual(IDENTITY, comparison_identity(revised, RUBRIC))
        with self.assertRaises(ValueError):
            compare(revised, RUBRIC, full(), full())

    def test_excess_abstention_on_an_answerable_case_cannot_hide(self):
        expected_missing = {"status": "missing", "claims": []}
        row = compare(INPUTS, RUBRIC, snapshot(("dock", expected_missing)), full())["left"]
        self.assertEqual(row["incorrect_abstentions_in_answer_cases"], 1)
        self.assertEqual(row["abstention_cases"], {"passed": 0, "total": 2})

    def test_cli_zero_only_means_two_snapshots_are_comparable(self):
        with patch("openqa_snapshot_compare.read",
                   side_effect=[INPUTS, RUBRIC, full(), snapshot()]), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["inputs", "rubric", "left", "right"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["right"]["strict_cases"], {"passed": 0, "total": 4})

    def test_report_is_stable_across_response_row_order(self):
        a, b = full(), full()
        b["cases"].reverse()
        self.assertEqual(compare(INPUTS, RUBRIC, a, a), compare(INPUTS, RUBRIC, a, b))


if __name__ == "__main__":
    unittest.main()
