"""Local export/coverage calibration for published synthetic TXT only.

Reuses the repository's source pack and strict fixture scorer. No model,
request transport, package dependencies, private records or service.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

import openqa_runner as spec
from openqa_source_pack import (
    SourceBytes, SourceReceipt, SourceScopeIncomplete, build_evidence_pack, manifest_identity,
)


FIXTURE = Path(__file__).with_name("openqa_dated_decision_fixture.json")


def from_fixture():
    return spec.read(FIXTURE)


def receipt_set(bundle):
    original = [f["text"].encode("utf-8") for f in bundle["files"]]
    receipts = tuple(SourceReceipt(i, f["name"], len(raw), sha256(raw).hexdigest())
                     for i, (f, raw) in enumerate(zip(bundle["files"], original, strict=True), 1))
    return receipts, tuple(SourceBytes(r.slot, raw) for r, raw in zip(receipts, original, strict=True))


def make_pack(bundle, per, total):
    receipts, originals = receipt_set(bundle)
    return build_evidence_pack(receipts, originals, expected_manifest_sha256=manifest_identity(receipts),
                               per_source=per, total=total, enabled=True)


def public_cases(data, per, total):
    cases = []
    for bundle in data["bundles"]:
        sources = make_pack(bundle, per, total).complete_sources()
        files = [{"name": receipt.name, "text": raw.decode("utf-8")} for receipt, raw in sources]
        cases.extend({"id": q["id"], "question": q["text"], "files": files} for q in bundle["questions"])
    result = {"cases": cases}
    spec.prepare(result)  # same strict prompt/file rules as the existing scorer
    return result


def referee_cases(data):
    return {"cases": [
        {"id": q["id"], "status": q["mode"], "claims": [
            {"value": v, "citations": [{"file": file, "line": line} for file, line in refs]}
            for v, refs in q["claims"]]}
        for p in data["bundles"] for q in p["questions"]]}


def original_lines(bundle):
    manifest, blobs = receipt_set(bundle)
    lines = {}
    for r, blob in zip(manifest, blobs, strict=True):
        for line, quote in enumerate(blob.payload.split(b"\n"), 1):
            start = (0 if line == 1 else lines[r.name, line - 1]["end"] + 1)
            lines[r.name, line] = {
                "slot": r.slot, "sha256": r.sha256, "file": r.name, "line": line,
                "start": start, "end": start + len(quote), "quote": quote.decode("utf-8"),
            }
    return lines


def review_evidence(data):
    """Private-in-a-future-trial review ledger, never in public prompt export."""
    rows = []
    for bundle in data["bundles"]:
        lines = original_lines(bundle)
        for q in bundle["questions"]:
            rows.append({"id": q["id"], "expected_status": q["mode"],
                         "requires_complete_originals": True, "group": bundle["id"],
                         "required": [{"value": v, "evidence": [lines[file, n] for file, n in refs]}
                                      for v, refs in q["claims"]]})
    return rows


def observed_quote(source, quote):
    start, end = quote["start"], quote["end"]
    if source.original.sha256 != quote["sha256"] or end <= start:
        return False
    return any(w.start <= start and end <= w.end and
               w.payload[start - w.start:end - w.start] == quote["quote"].encode("utf-8")
               for w in source.windows)


def coverage(data, per, total):
    review_by_id = {r["id"]: r for r in review_evidence(data)}
    rows = []
    for bundle in data["bundles"]:
        pack = make_pack(bundle, per, total)
        for q in bundle["questions"]:
            expected = [e for claim in review_by_id[q["id"]]["required"] for e in claim["evidence"]]
            visible = sum(observed_quote(pack.sources[e["slot"] - 1], e) for e in expected)
            rows.append({"id": q["id"], "status": q["mode"], "gold_refs": len(expected),
                         "raw_refs": visible, "complete_originals": pack.state == "complete",
                         "qa_input_ready": pack.state == "complete" and visible == len(expected)})
    return {"scope": "public_synthetic_input_coverage_only",
            "profiles": {"per_source_bytes": per, "total_source_bytes": total},
            "cases": rows, "gold_refs": sum(r["gold_refs"] for r in rows),
            "raw_refs": sum(r["raw_refs"] for r in rows),
            "complete_cases": sum(r["qa_input_ready"] for r in rows),
            "total_cases": len(rows), "actual_model_responses": 0}


def control_run(data, per, total):
    report = coverage(data, per, total)
    try:
        inputs = public_cases(data, per, total)
    except SourceScopeIncomplete:
        return report | {"fixed_reply_score": None, "blocked": "incomplete_originals"}
    originals = referee_cases(data)
    plan = spec.prepare(inputs)
    replies = {"cases": [{"id": r["id"], "request_sha256": r["request_sha256"],
                          "reply": spec.canonical(data["transcripts"][r["id"]]).decode()}
                         for r in plan["cases"]]}
    scores = spec.score(inputs, originals, replies)
    return report | {"fixed_reply_score": scores["by_expected_status"],
                     "fixed_reply_strict_pass": scores["strict_suite_passed"],
                     "agent_product_readiness": "not_measured"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("public", "prepared", "rubric", "review", "coverage", "control"))
    parser.add_argument("--per-source", type=int, default=2048)
    parser.add_argument("--total", type=int, default=4096)
    args = parser.parse_args(argv)
    try:
        data = from_fixture()
        per, total = args.per_source, args.total
        if args.mode in {"public", "prepared"}:
            public = public_cases(data, per, total)
            rows = (spec.prepare(public) if args.mode == "prepared" else public)["cases"]
        elif args.mode == "rubric":
            rows = referee_cases(data)["cases"]
        elif args.mode == "review":
            rows = review_evidence(data)
        else:
            runner = coverage if args.mode == "coverage" else control_run
            rows = [runner(data, per, total)]
        for row in rows:
            print(spec.canonical(row).decode("utf-8"))
        if args.mode == "control" and not rows[0].get("fixed_reply_strict_pass"):
            return 1
        return 0
    except (OSError, ValueError):
        print("Synthetic benchmark input unavailable or incomplete.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
