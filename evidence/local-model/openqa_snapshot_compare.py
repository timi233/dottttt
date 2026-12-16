"""Paired offline quote and abstention evidence, not a model quality verdict."""
import argparse
import json
from pathlib import Path
import sys

from openqa_runner import (
    MAX_REPLY, decode, digest, fields, index, parse_claims, prepare, read,
    require, sources, string, supported,
)


_CONTRACT = "synthetic_openqa_exact_quote_pair_v1"


def _frozen(inputs, rubric):
    plan = prepare(inputs)
    case_inputs = index(inputs, "question", "files")
    rubric_rows = index(rubric, "status", "claims")
    require(case_inputs.keys() == rubric_rows.keys(), "rubric does not cover fixed cases")
    result = {}
    for request in plan["cases"]:
        k = request["id"]
        lines = sources(case_inputs[k])
        wanted, refs = parse_claims(rubric_rows[k])
        require(all(supported(v, r, lines) for v, r in refs.items()),
                "rubric claims must match original evidence")
        result[k] = (request["request_sha256"], lines, wanted, refs)
    identity = digest({"contract": _CONTRACT, "inputs": inputs, "plan": plan, "rubric": rubric})
    return identity, result


def comparison_identity(inputs, rubric):
    """Scope for two offline snapshots; not evidence of how replies were made."""
    return _frozen(inputs, rubric)[0]


def _snapshot(snapshot, identity, fixed):
    fields(snapshot, "comparison_sha256", "cases")
    require(type(snapshot["comparison_sha256"]) is str and snapshot["comparison_sha256"] == identity,
            "snapshot scope mismatch")
    replies = index({"cases": snapshot["cases"]}, "request_sha256", "reply", allow_empty=True)
    require(replies.keys() <= fixed.keys(), "snapshot has cases outside frozen scope")
    return replies


def _quoted_claims(raw):
    string(raw, MAX_REPLY)
    obj = decode(raw)
    fields(obj, "status", "claims")
    require(type(obj["claims"]) is list and len(obj["claims"]) <= 8, "invalid claims")
    cleaned, quoted = [], []
    for claim in obj["claims"]:
        fields(claim, "value", "citations")
        require(type(claim["citations"]) is list and len(claim["citations"]) <= 8,
                "invalid citations")
        refs = []
        for citation in claim["citations"]:
            fields(citation, "file", "line", "quote")
            string(citation["quote"], 8192)
            refs.append({"file": citation["file"], "line": citation["line"]})
            quoted.append((claim["value"], citation["file"], citation["line"], citation["quote"]))
        cleaned.append({"value": claim["value"], "citations": refs})
    status, claims = parse_claims({"status": obj["status"], "claims": cleaned})
    return status, claims, quoted


def _score(case, row):
    request_sha, lines, expected, gold = case
    out = {"expected": expected, "output": "missing", "strict_pass": False,
           "required_quotes": sum(map(len, gold.values())), "exact_quotes": 0,
           "expected_abstention": expected != "answer", "correct_abstention": False,
           "unsupported_answer": False, "incorrect_abstention": False}
    if row is None:
        return out
    if row["request_sha256"] != request_sha:
        return dict(out, output="request_mismatch")
    if row["reply"] is None:
        return out
    try:
        predicted, claimed, quotes = _quoted_claims(row["reply"])
    except (ValueError, RecursionError):
        return dict(out, output="invalid")
    required = {(value, file, line) for value, refs in gold.items() for file, line in refs}
    hits = sum((value, file, line) in required and quote == lines[(file, line)]
               for value, file, line, quote in quotes)
    passed = predicted == expected and claimed == gold and hits == len(required)
    return dict(out, output="scored", predicted=predicted, exact_quotes=hits, strict_pass=passed,
                correct_abstention=passed and expected != "answer",
                unsupported_answer=predicted == "answer" and expected != "answer",
                incorrect_abstention=predicted != "answer" and expected == "answer")


def _summarize(fixed, replies):
    rows = {k: _score(case, replies.get(k)) for k, case in fixed.items()}
    v = rows.values()
    return {
        "cases": rows,
        "strict_cases": {"passed": sum(r["strict_pass"] for r in v), "total": len(rows)},
        "reference_quotes": {"passed": sum(r["exact_quotes"] for r in v),
                             "total": sum(r["required_quotes"] for r in v)},
        "abstention_cases": {"passed": sum(r["correct_abstention"] for r in v),
                             "total": sum(r["expected_abstention"] for r in v)},
        "outputs": {state: sum(r["output"] == state for r in v)
                    for state in ("missing", "request_mismatch", "invalid", "scored")},
        "unsupported_answers_in_abstention_cases": sum(r["unsupported_answer"] for r in v),
        "incorrect_abstentions_in_answer_cases": sum(r["incorrect_abstention"] for r in v),
    }


def compare(inputs, rubric, left, right):
    """Use the same frozen case, expected-quote and abstention denominators."""
    identity, fixed = _frozen(inputs, rubric)
    left_score = _summarize(fixed, _snapshot(left, identity, fixed))
    right_score = _summarize(fixed, _snapshot(right, identity, fixed))
    paired = {"both_pass": 0, "left_only": 0, "right_only": 0, "neither": 0}
    for key in fixed:
        a = left_score["cases"][key]["strict_pass"]
        b = right_score["cases"][key]["strict_pass"]
        paired[("neither", "right_only", "left_only", "both_pass")[2 * a + b]] += 1
    return {"scope": _CONTRACT, "comparison_sha256": identity,
            "left": left_score, "right": right_score, "strict_paired_cases": paired}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inputs", "rubric", "left", "right"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        report = compare(*(read(path) for path in (args.inputs, args.rubric, args.left, args.right)))
    except (ValueError, OSError, RecursionError):
        print("Invalid or non-comparable offline evidence snapshots.", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0  # comparable, never a pass signal for model or product


if __name__ == "__main__":
    sys.exit(main())
