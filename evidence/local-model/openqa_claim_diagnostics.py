"""Explain an independently frozen synthetic OpenQA result without inference.

Several errors may coexist. These counters are observations against the same
strict answer key, not new scoring rules, semantic judgments or release gates.
"""
import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import sys

import openqa_release_audit as frozen
import openqa_runner as strict


def _count(lines, gold, actual, counts):
    counts["expected_values_omitted"] += len(gold.keys() - actual.keys())
    for value, refs in actual.items():
        usable = {ref for ref in refs if lines.get(ref, "").strip()}
        literal = {ref for ref in usable if value in lines[ref]}
        counts["missing_or_blank_citations"] += len(refs - usable)
        counts["values_without_literal_in_any_citation"] += not literal
        if value not in gold:
            counts["values_outside_rubric"] += 1
            counts["values_outside_rubric_with_literal_citation"] += bool(literal)
            continue
        counts["required_citations_omitted_for_reported_value"] += len(gold[value] - refs)
        # Nonexistent/blank lines have their own counter, not 'context'.
        unexpected = usable - gold[value]
        counts["non_rubric_original_citations"] += len(unexpected)
        counts["non_rubric_original_citations_containing_value"] += len(unexpected & literal)


def audit(lock, pin, inputs, rubric, responses):
    result = frozen.audit(lock, pin, inputs, rubric, responses)
    inputs, rubric, responses = map(frozen._decode, (inputs, rubric, responses))
    scores = strict.score(inputs, rubric, responses)
    originals = strict.index(inputs, "question", "files")
    expected = strict.index(rubric, "status", "claims")
    recorded = strict.index(responses, "request_sha256", "reply", allow_empty=True)
    details = {status: {"valid_replies": 0, "reply_errors": Counter(),
                        "actual_statuses": Counter(), "claim_evidence": Counter()}
               for status in strict.MODES}
    for key, score in scores["cases"].items():
        group = details[score["expected"]]
        if "error" in score:
            group["reply_errors"][score["error"]] += 1
            continue
        group["valid_replies"] += 1
        status, actual = strict.parse_claims(strict.decode(recorded[key]["reply"]))
        group["actual_statuses"][status] += 1
        _, gold = strict.parse_claims(expected[key])
        _count(strict.sources(originals[key]), gold, actual, group["claim_evidence"])
    for group in details.values():
        # No identifiers, verbatim claims, file names or excerpts in reports.
        group["claim_evidence"] = {key: count for key, count in group["claim_evidence"].items() if count}
    return result | {"detail_by_expected_status": details,
                     "diagnostics_sha256": sha256(frozen._read(Path(__file__))).hexdigest()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inputs", "rubric", "responses"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--lock-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        report = audit(frozen._read(args.lock), args.lock_sha256, frozen._read(args.inputs),
                       frozen._read(args.rubric), frozen._read(args.responses))
        print(strict.canonical(report).decode("utf-8"))
        return 0 if report["strict_suite_passed"] else 1
    except (ValueError, OSError, RecursionError):
        print("无效的冻结凭证或评测材料，未出具诊断。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
