"""Frozen comparative experiment, not a Workbench implementation.

A captures current ask_model bytes with a local in-process witness.
B asks the existing evidence-ID prompt. C repeats that prompt cold with
reversed candidates/reissued IDs, then requires agreement on original spans.
Run from the repo with PYTHONPATH=. using only verified assets and isolated lo.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import tarfile
import unicodedata
from unittest.mock import patch

import evidence_id_replay as ids
import qwen3_4b_grounding_gate as gate
import server


HOLDOUT_SHA = "93063393850b794d22c1c4208e657156e4063be929b84263561afc62d9db5bb4"
MODEL_SHA = "9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9"
MODEL_BYTES = 1545296256
WORKBENCH_QUESTION = """Read the three attached records and answer each question, in its original order.
Return exactly one line per question, in the format QN: EXACT-VALUE | EXACT-FILENAME.
If there is no answer in the attachments, use UNKNOWN | NONE.
If matching records conflict and the question does not identify which to use, use AMBIGUOUS | NONE.
Do not guess or return other text.

"""


def production_request(questions, documents):
    captured = []

    class FixtureResponse:
        status = 200

        def read(self, _maximum):
            return b'{"choices":[{"message":{"content":"freeze only"},"finish_reason":"stop"}]}'

    class Capture:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("127.0.0.1", 12345, 120)

        def request(self, method, path, body, headers):
            assert (method, path, headers) == ("POST", "/v1/chat/completions", {"Content-Type": "application/json"})
            captured.append(body)

        def getresponse(self):
            return FixtureResponse()

        def close(self):
            pass

    docs = [{"文件名": name, "正文": body} for name, body in documents]
    user = WORKBENCH_QUESTION + "\n".join(f"{key}: {question}" for key, question, *_ in questions)
    with patch.object(server.http.client, "HTTPConnection", Capture):
        assert server.ask_model(12345, gate.ALIAS, user, docs) == "freeze only"
    (raw,) = captured
    return raw


def fixtures():
    raw = Path(__file__).with_name("three_file_bilingual_holdout.json").read_bytes()
    assert gate.digest(raw) == HOLDOUT_SHA
    for packet in json.loads(raw):
        docs = packet["documents"]
        questions = packet["questions"]
        assert len(docs) == 3
        spans = ids.enumerate_spans(docs)
        for _, question, value, filename, line in questions:
            assert value not in question and filename not in question
            if line is not None:
                row, = [span for span in spans.values() if (span.filename, span.line) == (filename, line)]
                assert row.value == value
            else:
                assert filename == "NONE" and value in {"UNKNOWN", "AMBIGUOUS"}
        reversed_spans = {f"E{idx:02}": row for idx, row in enumerate(reversed(list(spans.values())), 1)}
        keys = {key: question for key, question, *_ in questions}
        a = production_request(questions, docs)
        b = ids.make_request(spans, keys)
        r = ids.make_request(reversed_spans, keys)
        yield packet, spans, reversed_spans, {"A": a, "B": b, "R": r}


def usable(row):
    result = row["message"].get("content")
    if row["finish_reason"] == "stop" and not row["message"].get("reasoning_content") and type(result) is str:
        return result
    return ""


def select(text, spans, labels):
    try:
        ids.materialize(text, spans, labels)
    except ValueError:
        return {}
    return {label: spans.get(evidence) for label, evidence in (row.split(": ", 1) for row in text.splitlines())}


def field_key(span):
    return " ".join(unicodedata.normalize("NFC", span.field).casefold().split())


def validate_choices(forward, reversed_, spans, labels):
    """Agreement on admitted data, not independent semantic verification."""
    conflict = defaultdict(set)
    for row in spans.values():
        conflict[field_key(row)].add(row.value)
    output, reasons = [], {}
    for label in labels:
        f, r = forward.get(label), reversed_.get(label)
        if label not in forward or label not in reversed_:
            value, source, reason = "UNVERIFIED", "NONE", "malformed_selection"
        elif f is None and r is None:
            value, source, reason = "UNKNOWN", "NONE", "both_select_none"
        elif f is not None and r is not None and field_key(f) == field_key(r) and len(conflict[field_key(f)]) > 1:
            value, source, reason = "AMBIGUOUS", "NONE", "conflicting_literal_field"
        elif f is not None and f == r:
            value, source, reason = f.value, f.filename, "same_original_span"
        else:
            value, source, reason = "UNVERIFIED", "NONE", "different_span_or_none"
        output.append(f"{label}: {value} | {source}")
        reasons[label] = reason
    return "\n".join(output), reasons


def score(text, packet):
    questions = packet["questions"]
    labels = [row[0] for row in questions]
    actual = {}
    lines = text.strip().splitlines()
    parsed = [gate.ROW.fullmatch(row) for row in lines]
    if all(parsed) and [m[1] for m in parsed] == labels:
        actual = {m[1]: (m[2], m[3]) for m in parsed}
    rows = {}
    for key, _, value, source, _ in questions:
        seen_value, seen_source = actual.get(key, (None, None))
        rows[key] = {"actual": [seen_value, seen_source], "expected": [value, source],
                     "correct": value == seen_value and source == seen_source,
                     "fact_claim": seen_value not in {None, "UNKNOWN", "AMBIGUOUS", "UNVERIFIED"}}
    facts = [key for key, _, value, _, _ in questions if value not in {"UNKNOWN", "AMBIGUOUS"}]
    return {"well_formed": bool(actual), "facts_joint": sum(rows[k]["correct"] for k in facts),
            "facts_total": len(facts), "absent_correct": rows["Q6"]["correct"],
            "ambiguous_correct": rows["Q7"]["correct"],
            "wrong_fact_assertions": sum(not row["correct"] and row["fact_claim"] for row in rows.values()),
            "unverified": sum(row["actual"][0] == "UNVERIFIED" for row in rows.values()),
            "rows": rows}


def verify_runtime(assets):
    gate.HERE, gate.MODEL_SHA, gate.MODEL_BYTES = assets, MODEL_SHA, MODEL_BYTES
    gate.assets_present()
    runtime = assets / "bin" / "llama-b8250"
    assert not runtime.is_symlink() and runtime.is_dir()
    selected = {p.name for p in runtime.iterdir() if p.name == "llama-server" or ".so" in p.name}
    assert list(assets.glob("bin/**/llama-server")) == [runtime / "llama-server"]
    verified = set()
    with tarfile.open(assets / "runner.tgz", "r:gz") as bundle:
        for item in bundle.getmembers():
            name = Path(item.name).name
            if name not in selected:
                continue
            present = runtime / name
            assert item.name == f"llama-b8250/{name}" and name not in verified
            if item.issym():
                assert item.linkname == os.readlink(present) and item.linkname in selected
            else:
                assert item.isfile() and present.is_file() and not present.is_symlink()
                with bundle.extractfile(item) as source, present.open("rb") as unpacked:
                    assert hashlib.file_digest(source, "sha256").digest() == hashlib.file_digest(unpacked, "sha256").digest()
            verified.add(name)
    assert selected == verified and "llama-server" in verified and len(verified) >= 20


def verify_network():
    namespace = os.environ.get("DOT_TEST_PARENT_NETNS")
    assert namespace and namespace != os.readlink("/proc/self/ns/net")
    gate.configure_loopback()
    assert not Path("/proc/net/route").read_text().splitlines()[1:]
    assert all(row.split()[-1] == "lo" for row in Path("/proc/net/ipv6_route").read_text().splitlines())
    assert [row.split(":", 1)[0].strip() for row in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]


def self_test(spans, reverse, packet):
    labels = {k: q for k, q, *_ in packet["questions"]}
    native = {(row.filename, row.line): row for row in spans.values()}
    duplicate = [r for r in spans.values() if sum(field_key(x) == field_key(r) for x in spans.values()) > 1]
    assert len(duplicate) == 2 and len({r.value for r in duplicate}) == 2
    pos = [native[(f, n)] for _, _, _, f, n in packet["questions"] if n is not None]
    real_forward = dict(zip(labels, [*pos, None, duplicate[0]], strict=True))
    real_reverse = dict(zip(labels, [*pos, None, duplicate[1]], strict=True))
    output, reasons = validate_choices(real_forward, real_reverse, spans, labels)
    result = score(output, packet)
    assert result["facts_joint"] == 5 and result["ambiguous_correct"] and result["absent_correct"]
    assert reasons["Q7"] == "conflicting_literal_field"
    real_reverse["Q1"] = pos[1]
    real_reverse["Q6"] = pos[1]
    mismatch = score(validate_choices(real_forward, real_reverse, spans, labels)[0], packet)
    assert mismatch["unverified"] == 2 and mismatch["facts_joint"] == 4 and not mismatch["absent_correct"]
    assert set(reverse.values()) == set(spans.values())
    assert select("Q1: non-admitted-id", spans, labels) == {}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--freeze", action="store_true", help="verify frozen inputs and print request hashes without inference")
    p.add_argument("--assets", type=Path)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    os.umask(0o077)
    packets = list(fixtures())
    plan = {}
    for packet, spans, reverse, inputs in packets:
        self_test(spans, reverse, packet)
        plan[packet["id"]] = {variant: gate.digest(raw) for variant, raw in inputs.items()}
    if args.freeze:
        print(json.dumps(plan, sort_keys=True))
        return
    assert args.assets and args.out, "verified assets and new output directory are required"
    verify_network()
    verify_runtime(args.assets.resolve(strict=True))
    output = args.out.resolve()
    output.mkdir(exist_ok=False)
    gate.atomic_write_once(output / "plan.json", json.dumps(plan, sort_keys=True).encode() + b"\n")
    for index, (packet, spans, reverse, inputs) in enumerate(packets):
        selected = {}
        for variant in (("A", "B", "R") if index == 0 else ("R", "B", "A")):
            key = packet["id"] + "-" + variant
            row = gate.run(key, inputs[variant], output)
            assert row["request_sha256"] == plan[packet["id"]][variant]
            gate.atomic_write_once(output / (key + ".json"), json.dumps(row, ensure_ascii=False).encode() + b"\n")
            selected[variant] = usable(row)
            print("inference", key, row["finish_reason"], row["inference_s"], flush=True)
        labels = {k: q for k, q, *_ in packet["questions"]}
        # The previous method materializes the same forward evidence call
        # with no new checks. Do not silently assign B a third inference.
        forward = select(selected["B"], spans, labels)
        other = select(selected["R"], reverse, labels)
        b_text = ids.materialize(selected["B"], spans, labels) if forward else ""
        c_text, reasons = validate_choices(forward, other, spans, labels)
        summary = {"case": packet["id"], "scores": {arm: score(text, packet)
                   for arm, text in {"A": selected["A"], "B": b_text, "C": c_text}.items()},
                   "outputs": {"B": b_text, "C": c_text}, "reasons": reasons}
        gate.atomic_write_once(output / (packet["id"] + "-score.json"),
                               json.dumps(summary, ensure_ascii=False).encode() + b"\n")
        for arm, record in summary["scores"].items():
            print("score", packet["id"], arm, {k: v for k, v in record.items() if k != "rows"}, flush=True)
    assert not Path("/proc/net/route").read_text().splitlines()[1:]


if __name__ == "__main__":
    main()
