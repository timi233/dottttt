"""Evidence-only all-or-nothing adapter for frozen synthetic attachment slots.

External-shaped input can choose explicit spans; it cannot supply values,
quotes, prose, filenames outside the fixture or an acceptance result.
"""
import json

from openqa_negative_verifier import FILES, verify


FIXTURE = "openqa-two-slots-v1"
SLOTS = ("rollout", "transfer")
_NEUTRAL = "The complete answer could not be verified."
_MAX_BYTES = 8192
_IDENTIFIER = "HARBOR-17"


def _span_for_known_identifier(file, line):
    text = FILES[file][line - 1]
    start = text.index(_IDENTIFIER)
    return file, line, start, start + len(_IDENTIFIER)


# All four references are real identifier spans. Three reasonable-looking
# alternatives still cannot stand in for the source a slot actually needs.
_VALUE_SPANS = frozenset(_span_for_known_identifier(file, line) for file, line in (
    ("dispatch.txt", 1), ("dispatch.txt", 2), ("handoff.txt", 1), ("archive.txt", 1),
))


def _require(ok):
    if not ok:
        raise ValueError("invalid fixture reply")


def _keys(row, *fields):
    _require(type(row) is dict and row.keys() == set(fields))


def _unique(pairs):
    row = dict(pairs)
    _require(len(row) == len(pairs))
    return row


def _reject_constant(_):
    raise ValueError("non-JSON constant")


def _span(row, *, identifier):
    _keys(row, "file", "line", "start", "end")
    file, line, start, end = row["file"], row["line"], row["start"], row["end"]
    _require(type(file) is str and file in FILES and type(line) is int
             and type(start) is int and type(end) is int and 1 <= line <= len(FILES[file]))
    original = FILES[file][line - 1]
    _require(0 <= start < end <= len(original))
    if identifier:
        _require((file, line, start, end) in _VALUE_SPANS)
    else:
        _require(start == 0 and end == len(original))
    return original[start:end], {"file": file, "line": line, "quote": original}


def accept(raw_reply):
    """Release only all complete verified fixture subanswers, in stable order."""
    withheld = {"status": "withheld", "reason": _NEUTRAL}
    try:
        _require(type(raw_reply) is str and 1 <= len(raw_reply.encode("utf-8")) <= _MAX_BYTES)
        reply = json.loads(raw_reply, object_pairs_hook=_unique, parse_constant=_reject_constant)
        _keys(reply, "fixture", "answers")
        _require(type(reply["fixture"]) is str and reply["fixture"] == FIXTURE)
        rows = reply["answers"]
        _require(type(rows) is list and len(rows) == len(SLOTS))
        claims = {}
        for row in rows:
            _keys(row, "slot", "value_span", "context_spans")
            slot, context = row["slot"], row["context_spans"]
            _require(type(slot) is str and slot in SLOTS and slot not in claims
                     and type(context) is list and len(context) <= 2)
            value, source = _span(row["value_span"], identifier=True)
            sources = [source] + [_span(hit, identifier=False)[1] for hit in context]
            claims[slot] = {"question": slot, "value": value,
                            "sources": sorted(sources, key=lambda x: (x["file"], x["line"]))}
        checked = verify(json.dumps({"claims": [claims[slot] for slot in SLOTS]},
                                    ensure_ascii=False))
        if not checked["fixture_passed"]:
            return withheld
    except (ValueError, RecursionError):
        return withheld

    return {"status": "verified_fixture", "answers": [
        {"slot": slot, "value": claims[slot]["value"], "sources": claims[slot]["sources"]}
        for slot in SLOTS
    ]}
