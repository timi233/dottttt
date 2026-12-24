"""Physical evidence projection for slot-line-v2 (three originals by default).

A faithful quotation proves neither relevance nor the truth of an answer.
Return no model-authored values, verdict, confidence, or interpretation. Even
a fully valid response can at most select source lines for plain-text review.
The caller must bind the unmodified completion to its exact invocation, obtain
the question/ordered source pins independently of the reply, and re-read the
authorized original bytes after completion. No I/O, inference or scoring.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import unicodedata


@dataclass(frozen=True)
class SourceLine:
    slot: int
    name: str
    sha256: str
    line: int
    byte_start: int
    byte_end: int
    text: str


@dataclass(frozen=True)
class SourceEvidence:
    kind: str
    lines: tuple

    @property
    def label(self):
        if self.kind == "source_lines_only":
            slots = sorted({row.slot for row in self.lines})
            shown = "、".join(str(i) for i in slots)
            return (f"仅核对了候选引用的原文位置（附件 {shown}）。未判断是否答对、证据是否完整或材料是否矛盾。"
                    "未列出的原件不代表没有相关证据。")
        return "这次不展示候选引文，也未给出结论。"


_WITHHELD = SourceEvidence("withheld", ())
_HEX = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[^/\\:]+\.txt", re.IGNORECASE | re.ASCII)


def _require(test):
    if not test:
        raise ValueError("not verifiable")


def _shape(v, *keys):
    _require(type(v) is dict and v.keys() == set(keys))


def _text(s, limit):
    _require(type(s) is str and 0 < len(s) <= limit and s.strip()
             and len(s.encode("utf-8")) <= limit)


def _printable(s):
    return not any(unicodedata.category(c) in ("Cc","Cf","Cs","Co","Cn","Zl","Zp") for c in s)


def _pairs(items):
    d = dict(items)
    _require(len(items) == len(d))
    return d


def _reject(_):
    raise ValueError("invalid number")


def _sources(originals, sealed, expected_count):
    _require(type(expected_count) is int and 1 <= expected_count <= 8)
    _require(type(originals) is tuple and type(sealed) is tuple
             and len(originals) == len(sealed) == expected_count)
    size, by_ref = 0, {}
    for slot, (row, pin) in enumerate(zip(originals, sealed, strict=True), 1):
        _require(type(row) is tuple and len(row) == 3 and type(pin) is tuple and len(pin) == 2)
        name, data, digest = row
        _text(name, 160)
        _require(_NAME.fullmatch(name) and _printable(name) and name == name.strip())
        # Basenames are display only. Identical names remain distinct slots.
        _require(type(digest) is str and _HEX.fullmatch(digest)
                 and all(type(a) is str for a in pin) and pin == (name, digest)
                 and type(data) is bytes and 0 < len(data) <= 8192
                 and sha256(data).hexdigest() == digest and b"\r" not in data
                 and data.decode("utf-8").strip())
        size += len(data)
        _require(size <= 16384)
        offset = 0
        # The slot-line-v2 prompt numbers original UTF-8 LF lines (not wrapped,
        # splitlines-normalized, CRLF, or an inferred rendering). A terminal
        # LF is not a new physical line in that contract.
        for i, raw in enumerate(data.removesuffix(b"\n").split(b"\n"), 1):
            text = raw.decode("utf-8")
            _require(_printable(text.replace("\t", "")))
            end = offset + len(raw)
            by_ref[slot, i] = SourceLine(slot, name, digest, i, offset, end, text)
            offset = end + 1
    return by_ref


def inspect_reply(question_utf8, originals, raw_reply, *, sealed_manifest, question_sha256,
                  distinguish_missing=False, expected_count=3):
    """Project a strict, complete set of references or withhold as a whole.

    originals: immutable tuples (basename, bytes, lower-case SHA-256);
    sealed_manifest: independently obtained, ordered (basename, SHA-256).
    question_sha256: independently registered original instruction hash.
    raw_reply: the unmodified string content, not a wrapper or repaired JSON.

    expected_count: the authorized invocation's count, not the number of
    citations or successfully re-read originals. The existing three-source
    evaluator contract remains the default. All slots are mandatory even if
    only one slot is cited. Never require irrelevant citations. All referred lines must
    exist, and every proposed value must occur in a
    line that *its own claim* cites. Completeness and semantic conflict are
    still unknowable. No step proves the origin of a supplied provider reply.
    """
    try:
        _require(type(question_utf8) is bytes and 0 < len(question_utf8) <= 4096
                 and type(question_sha256) is str and _HEX.fullmatch(question_sha256)
                 and sha256(question_utf8).hexdigest() == question_sha256)
        question = question_utf8.decode("utf-8")
        # The native one-shot request already admits LF and TAB in questions.
        # Validate the exact digest above; ignore only those two for this
        # character predicate, not for text, evidence or offsets below.
        _require(question.strip() and _printable(question.replace("\n", "").replace("\t", "")))
        by_ref = _sources(originals, sealed_manifest, expected_count)
        _text(raw_reply, 16384)
        doc = json.loads(raw_reply, object_pairs_hook=_pairs, parse_constant=_reject, parse_float=_reject)
        _shape(doc, "status", "claims")
        status, claims = doc["status"], doc["claims"]
        _require(type(status) is str and status in ("answer", "missing", "conflict") and type(claims) is list)
        if status == "missing":
            # Even an ordinary, syntactically valid 'missing' is not proof of absence.
            if distinguish_missing is True and not claims:
                return SourceEvidence("no_citations_proposed", ())
            return _WITHHELD
        _require((2 if status == "conflict" else 1) <= len(claims) <= 8)
        values, rows = set(), {}
        for c in claims:
            _shape(c, "value", "citations")
            value, refs = c["value"], c["citations"]
            _text(value, 1024)
            _require(_printable(value) and value not in values and type(refs) is list and 1 <= len(refs) <= 8)
            values.add(value)
            seen, found = set(), False
            for ref in refs:
                _shape(ref, "slot", "line")
                slot, number = ref["slot"], ref["line"]
                _require(type(slot) is int and 1 <= slot <= expected_count and type(number) is int and 1 <= number <= 8193)
                row = by_ref.get((slot, number))
                _require(row is not None and row.text.strip() and (row.slot, row.line) not in seen)
                seen.add((row.slot, row.line))
                found = found or value in row.text
                rows[row.slot, row.line] = row
            _require(found)
        ordered = tuple(rows[key] for key in sorted(rows))
        _require(sum(r.byte_end - r.byte_start for r in ordered) <= 8192)
        return SourceEvidence("source_lines_only", ordered)
    except (ValueError, RecursionError):
        return _WITHHELD
