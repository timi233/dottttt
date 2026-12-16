"""Pin and audit an already-collected, synthetic attachment-QA batch offline.

No inference, provider hook, product activation or replacement scoring rule.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import hmac
from pathlib import Path
import re
import sys

import openqa_runner as strict


_LIMIT = 4_194_304
_HEX = re.compile(r"[a-f0-9]{64}")
_SCOPE = "synthetic_openqa_offline_audit_v1"


def _sha(raw):
    return sha256(raw).hexdigest()


def _decode(raw):
    strict.require(type(raw) is bytes and 0 < len(raw) <= _LIMIT, "invalid JSON document size")
    return strict.decode(raw.decode("utf-8"))


def _read(path):
    with path.open("rb") as handle:
        raw = handle.read(_LIMIT + 1)
    strict.require(0 < len(raw) <= _LIMIT, "invalid JSON document size")
    return raw


def freeze(inputs, rubric):
    """Validate fixed inputs and rubric. Take no responses, even optionally."""
    inputs_data, rubric_data = _decode(inputs), _decode(rubric)
    empty = strict.score(inputs_data, rubric_data, {"cases": []})
    counts = {mode: row["total"] for mode, row in empty["by_expected_status"].items()}
    strict.require(all(counts.values()), "expected answer, missing and conflict cases")
    runner = Path(strict.__file__).resolve()
    auditor = Path(__file__).resolve()
    strict.require(runner == auditor.with_name("openqa_runner.py"), "wrong scorer origin")
    return {
        "version": _SCOPE,
        "inputs_file_sha256": _sha(inputs),
        "rubric_file_sha256": _sha(rubric),
        "requests_sha256": empty["requests_sha256"],
        "scorer_sha256": _sha(_read(runner)),
        "auditor_sha256": _sha(_read(auditor)),
        "case_counts_by_expected_status": counts,
    }


def disposition(row):
    if row["passed"]:
        return {
            "answer": "exact_answer_and_complete_original_citations",
            "missing": "explicit_missing",
            "conflict": "explicit_conflict_all_alternatives_cited",
        }[row["expected"]]
    if "error" in row:
        return "invalid_or_unavailable_not_abstention"
    predicted, expected = row["predicted"], row["expected"]
    if expected in {"missing", "conflict"} and predicted == "answer":
        return "unsafe_answer_on_" + expected
    if expected == "conflict" and predicted == "missing":
        return "conflict_misreported_as_missing"
    if predicted != expected:
        return "wrong_status"
    if row["source_span_present"] < row["reported_claims"]:
        return "value_not_present_in_cited_original"
    if row["exact_values"] != row["expected_claims"] or row["exact_values"] != row["reported_claims"]:
        return "wrong_extra_or_missing_values"
    return "values_present_but_wrong_or_incomplete_citations"


def audit(lock, pin, inputs, rubric, responses):
    """The independently recorded pre-run pin is a mandatory separate input."""
    strict.require(type(pin) is str and bool(_HEX.fullmatch(pin)), "missing independent lock pin")
    frozen = _decode(lock)
    strict.require(hmac.compare_digest(_sha(lock), pin), "freeze receipt does not match independent pin")
    strict.require(frozen == freeze(inputs, rubric), "batch, rubric, requests or scorer changed after freeze")
    exact = strict.score(_decode(inputs), _decode(rubric), _decode(responses))
    # Keep blind material private, including case IDs, statuses per question,
    # raw replies and sources. Emit only counters and whole-batch identities.
    counts = Counter(disposition(row) for row in exact["cases"].values())
    return {
        "scope": _SCOPE,
        "frozen_receipt_sha256": pin,
        "responses_file_sha256": _sha(responses),
        "strict_suite_passed": exact["strict_suite_passed"],
        "by_expected_status": exact["by_expected_status"],
        "dispositions": dict(counts),
        "unsafe_selections": exact["unsafe_selections"],
        "errors": exact["errors"],
        "new_model_calls": 0,
        "release_approved": False,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    seal = commands.add_parser("freeze")
    check = commands.add_parser("audit")
    for command in (seal, check):
        command.add_argument("inputs", type=Path)
        command.add_argument("rubric", type=Path)
    check.add_argument("responses", type=Path)
    check.add_argument("--lock", required=True, type=Path)
    check.add_argument("--lock-sha256", required=True)
    args = cli.parse_args(argv)
    try:
        inputs, rubric = _read(args.inputs), _read(args.rubric)
        if args.action == "freeze":
            result = freeze(inputs, rubric)
            code = 0
        else:
            result = audit(_read(args.lock), args.lock_sha256, inputs, rubric, _read(args.responses))
            code = 0 if result["strict_suite_passed"] else 1
        print(strict.canonical(result).decode("utf-8"))
        return code
    except (ValueError, OSError, RecursionError):
        print("无效的冻结凭证或评测材料，未出具评分。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
