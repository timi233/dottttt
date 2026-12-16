"""Canonical offline regression transcript for one bilingual acceptance fixture.

Run: python3 -B evidence/local-model/openqa_bilingual_transcript.py
No external inputs, provider, model, network or product route.
"""
from hashlib import sha256
import json

from openqa_installed_seam import InstalledFixture
from openqa_negative_verifier import BILINGUAL_FILES
from openqa_slot_acceptance import BILINGUAL_FIXTURE
from openqa_source_pack import SourceBytes, SourceReceipt


_LIMIT = {"per_source": 2048, "total": 4096}
_WITHHELD = {"status": "withheld", "reason": "The complete answer could not be verified."}
_VALUE = "HARBOR-17"


def _originals(newline):
    return tuple((name, (newline.join(lines) + newline).encode("utf-8"))
                 for name, lines in BILINGUAL_FILES.items())


def _seal(originals):
    return (tuple(SourceReceipt(i, name, len(raw), sha256(raw).hexdigest())
                  for i, (name, raw) in enumerate(originals, 1)),
            tuple(SourceBytes(i, raw) for i, (_, raw) in enumerate(originals, 1)))


def _span(file, line, *, value=True, byte_offsets=False):
    text = BILINGUAL_FILES[file][line - 1]
    start = text.index(_VALUE) if value else 0
    end = start + len(_VALUE) if value else len(text)
    if byte_offsets:
        start, end = len(text[:start].encode("utf-8")), len(text[:end].encode("utf-8"))
    return {"file": file, "line": line, "start": start, "end": end}


def _mock_reply(request, *, byte_offsets):
    if request.fixture != BILINGUAL_FIXTURE:
        raise ValueError("wrong synthetic request")
    # Only the rollout reference is corrupted by choosing byte offsets.
    # The transfer slot still has exact character offsets and both sources.
    return json.dumps({"fixture": BILINGUAL_FIXTURE, "answers": [
        {"slot": "rollout", "value_span": _span("dispatch.txt", 2, byte_offsets=byte_offsets),
         "context_spans": []},
        {"slot": "transfer", "value_span": _span("handoff.txt", 1),
         "context_spans": [_span("handoff.txt", 2, value=False)]},
    ]}, ensure_ascii=False)


def _case(lf, crlf, kind):
    owner = InstalledFixture(bilingual=True)
    ticket = owner.install(*lf, enabled=True, **_LIMIT)
    request = owner.dispatch(ticket, *(crlf if kind == "crlf_before_dispatch" else lf), **_LIMIT)
    revoked = owner.revoke(ticket) if kind == "revoked_before_reply" else False
    reply = (None if request is None
             else _mock_reply(request, byte_offsets=kind == "byte_offset_as_character"))
    observed = crlf if kind == "crlf_after_dispatch" else lf
    return {"mock_calls": int(request is not None), "revoked": revoked,
            "result": owner.accept_response(request, *observed, reply, **_LIMIT)}


def transcript():
    lf, crlf = _seal(_originals("\n")), _seal(_originals("\r\n"))
    char = _span("dispatch.txt", 2)
    byte = _span("dispatch.txt", 2, byte_offsets=True)
    return {
        "fixture": BILINGUAL_FIXTURE,
        "scope": "synthetic_offline_acceptance_only",
        "ordered_originals": [{"file": r.name, "lf_sha256": r.sha256, "crlf_sha256": c.sha256}
                              for r, c in zip(lf[0], crlf[0], strict=True)],
        "first_value_offsets": {"characters": [char["start"], char["end"]],
                                "utf8_bytes": [byte["start"], byte["end"]]},
        "cases": {name: _case(lf, crlf, name) for name in (
            "exact_lf", "byte_offset_as_character", "crlf_before_dispatch",
            "crlf_after_dispatch", "revoked_before_reply",
        )},
    }


def main():
    report = transcript()
    cases = report["cases"]
    if (cases["exact_lf"]["mock_calls"] != 1
            or cases["exact_lf"]["result"]["status"] != "verified_fixture"
            or not cases["revoked_before_reply"]["revoked"]):
        raise AssertionError("synthetic positive or revocation control did not run")
    for name, row in cases.items():
        if name != "exact_lf" and (
                row["result"] != _WITHHELD or row["mock_calls"] != int(name != "crlf_before_dispatch")):
            raise AssertionError("synthetic negative control did not hold")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
