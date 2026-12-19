"""Offline fixture scoring for three ordered TXT originals, including duplicate names.

The fixture curator pins the upload manifest and separately freezes the rubric
against the prepared request before recording any reply. Use prepare_case()
without gold. Pass the same question and sealed sources to score_case(), with
rubric={"request_sha256": prepared_pin, "expected": {status, claims}} and
response={"request_sha256": recorded_pin, "reply": raw_text_or_none}. The
claim grammar is shown in CONTRACT; line indices refer to the original LF text.

No transport, model, product routing or inference of absence. V1 and its historical scores are untouched.
"""
from hashlib import sha256
import openqa_runner as v1
from openqa_source_pack import build_evidence_pack, MAX_ORIGINAL_BYTES, MAX_OUTPUT_BYTES


CONTRACT = ('Use only the three originals. Return JSON: {"status":"answer","claims":'
            '[{"value":"exact span","citations":[{"slot":1,"line":1}]}]}. '
            'Slots and lines start at 1. Cite all and only the required evidence. '
            'Use conflict and both/all alternatives when unresolved; use missing '
            'with empty claims when the complete documents cannot answer. Do not guess.')


def _case(question, manifest, originals, pin):
    v1.string(question, 4096)
    sources = build_evidence_pack(manifest, originals, expected_manifest_sha256=pin,
                                  per_source=MAX_ORIGINAL_BYTES, total=MAX_OUTPUT_BYTES,
                                  enabled=True).complete_sources()
    v1.require(len(sources) == 3, "three complete originals required")
    lines, docs = {}, []
    for receipt, raw in sources:
        rows = raw.decode("utf-8").removesuffix("\n").split("\n")
        # The internal string key lets the frozen v1 rubric grammar validate all
        # values/citation sets. Never derive identity from a display name.
        lines.update(((str(receipt.slot), i), line) for i, line in enumerate(rows, 1))
        docs.append({"slot": receipt.slot, "name": receipt.name, "lines": rows})
    request = {"version": "slot-line-v2", "contract": CONTRACT, "question": question,
               "manifest_sha256": pin, "originals": docs}
    return request, lines


def prepare_case(question, manifest, originals, *, expected_manifest_sha256):
    request, _ = _case(question, manifest, originals, expected_manifest_sha256)
    return {"request": request, "request_sha256": v1.digest(request)}


def _parse(obj):
    v1.fields(obj, "status", "claims")
    claims = obj["claims"]
    v1.require(type(claims) is list and len(claims) <= 8, "invalid claims")
    converted = []
    for c in claims:
        v1.fields(c, "value", "citations")
        refs = c["citations"]
        v1.require(type(refs) is list and 1 <= len(refs) <= 8, "invalid citations")
        keys = []
        for ref in refs:
            v1.fields(ref, "slot", "line")
            slot = ref["slot"]
            v1.require(type(slot) is int and 1 <= slot <= 3, "invalid original slot")
            keys.append({"file": str(slot), "line": ref["line"]})
        converted.append({"value": c["value"], "citations": keys})
    return v1.parse_claims({"status": obj["status"], "claims": converted})


def score_case(question, manifest, originals, *, expected_manifest_sha256, rubric, response):
    """Return a fixture verdict. Invalid gold/source raises; invalid replies never pass."""
    request, lines = _case(question, manifest, originals, expected_manifest_sha256)
    pin = v1.digest(request)
    v1.fields(rubric, "request_sha256", "expected")
    v1.require(rubric["request_sha256"] == pin, "rubric not bound to this request")
    wanted, gold = _parse(rubric["expected"])
    v1.require(all(v1.supported(v, refs, lines) for v, refs in gold.items()), "invalid gold evidence")
    result = {"request_sha256": pin, "expected": wanted, "passed": False}
    if response is None:
        return dict(result, error="not_recorded")
    try:
        v1.fields(response, "request_sha256", "reply")
        if response["request_sha256"] != pin:
            return dict(result, error="request_mismatch")
        raw = response["reply"]
        if raw is None:
            return dict(result, error="unavailable")
        v1.string(raw, v1.MAX_REPLY)
        result["reply_sha256"] = sha256(raw.encode()).hexdigest()
        status, actual = _parse(v1.decode(raw))
    except (ValueError, RecursionError):
        return dict(result, error="invalid_reply")
    return dict(result, predicted=status, passed=status == wanted and actual == gold)
