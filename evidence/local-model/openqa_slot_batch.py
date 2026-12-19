"""Prepare duplicate-name fixture requests or audit saved v2 replies. Never calls a model."""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

import openqa_runner as v1
import openqa_slot_identity_v2 as v2
from openqa_source_pack import SourceBytes, SourceReceipt, manifest_identity


def plans(inputs):
    seen = set()
    for key, row in v1.index(inputs, "question", "files").items():
        files = row["files"]
        v1.require(type(files) is list and len(files) == 3, "require three ordered originals")
        receipts, blobs = [], []
        for slot, doc in enumerate(files, 1):
            v1.fields(doc, "name", "text")
            v1.string(doc["text"], 8192)
            raw = doc["text"].encode()
            receipts.append(SourceReceipt(slot, doc["name"], len(raw), sha256(raw).hexdigest()))
            blobs.append(SourceBytes(slot, raw))
        args = row["question"], tuple(receipts), tuple(blobs)
        manifest_pin = manifest_identity(args[1])
        item = v2.prepare_case(*args, expected_manifest_sha256=manifest_pin)
        v1.require(item["request_sha256"] not in seen, "duplicate request")
        seen.add(item["request_sha256"])
        yield key, args, manifest_pin, item


def _read(path):
    with path.open("rb") as handle:
        raw = handle.read(4_194_305)
    v1.require(0 < len(raw) <= 4_194_304, "invalid file size")
    return raw


def audit(inputs, rubric, replies, input_pin, rubric_pin):
    # Pins must come from a separate pre-run record, not the answers file.
    for data, pin in ((inputs, input_pin), (rubric, rubric_pin)):
        v1.require(sha256(data).hexdigest() == pin, "pre-run files changed")
    cases = list(plans(v1.decode(inputs.decode())))
    gold = v1.index(v1.decode(rubric.decode()), "request_sha256", "expected")
    records = v1.index(v1.decode(replies.decode()), "request_sha256", "reply", allow_empty=True)
    ids = {k for k, *_ in cases}
    v1.require(ids == gold.keys() and records.keys() <= ids, "unexpected case set")
    counts = {m: {"passed": 0, "total": 0} for m in v1.MODES}
    errors = {}
    for key, args, manifest_pin, _ in cases:
        row = v2.score_case(*args, expected_manifest_sha256=manifest_pin,
                            rubric=gold[key], response=records.get(key))
        group = counts[row["expected"]]
        group["total"] += 1
        group["passed"] += row["passed"]
        if "error" in row:
            err = row["error"]
            errors[err] = errors.get(err, 0) + 1
    v1.require(all(x["total"] for x in counts.values()), "all three statuses required")
    return {"scope": "offline_slot_v2_saved_replies_only", "by_expected_status": counts,
            "errors": errors, "inputs_sha256": input_pin, "rubric_sha256": rubric_pin,
            "replies_sha256": sha256(replies).hexdigest(), "model_identity_verified": False,
            "new_model_calls": 0, "release_approved": False}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    check = sub.add_parser("audit")
    for parser in (prep, check):
        parser.add_argument("inputs", type=Path)
    for field in ("rubric", "replies"):
        check.add_argument(field, type=Path)
    for field in ("inputs", "rubric"):
        check.add_argument("--" + field + "-sha256", required=True)
    args = cli.parse_args(argv)
    try:
        data = _read(args.inputs)
        if args.action == "prepare":
            result = {"cases": [dict(id=k, **item) for k, _, _, item in plans(v1.decode(data.decode()))]}
            code = 0
        else:
            result = audit(data, _read(args.rubric), _read(args.replies),
                           args.inputs_sha256, args.rubric_sha256)
            code = int(any(g["passed"] != g["total"] for g in result["by_expected_status"].values()))
        print(v1.canonical(result).decode())
        return code
    except (OSError, ValueError, RecursionError):
        print("材料或预先记录的摘要无效，未出具结果。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
