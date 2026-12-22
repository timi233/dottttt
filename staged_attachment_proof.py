"""Non-default, local checks on external-shaped attachment candidates.

No provider, persistence, file access, publication, consent or routing. The
caller owns those boundaries. In particular: establish the ordered manifest
from a trusted task *before* dispatch, then separately re-read the complete
authorized originals from that same task *after* dispatch. Passing a manifest
from the candidate, or reusing a cached pre-dispatch read, proves nothing.

verify_staged checks a separately trusted literal field (not the meaning of a
question). verify_staged_excerpts returns source excerpts ONLY: real words in
a real document need not support the answer or even be relevant. Neither
result is a Workbench publication record. Render excerpts as untrusted plain
text only; never dispatch them as instructions or auto-publish them as advice.
"""
import json
from hashlib import sha256
from pathlib import PurePath

from attachment_answer_verifier import _FILE_LIMIT, verify_answer
from inbox import MAX_FILES, _filename
from literal_fields import _LIMIT, _unsafe


_MAX_REPLY = 128 * 1024
_MAX_EXCERPTS = 24
_SUFFIXES = {".txt", ".log", ".md"}


def _unique(pairs):
    row = dict(pairs)
    if len(pairs) != len(row):
        raise ValueError("duplicate reply key")
    return row


def _reject(_):
    raise ValueError("unexpected number")


def _parse(raw):
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_REPLY:
        raise ValueError("invalid reply length or encoding")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_reject, parse_float=_reject)


def _shape(row, *keys):
    return type(row) is dict and row.keys() == set(keys)


def _sources(admitted, sealed):
    # Accept only immutable primitive snapshots. Duplicate basenames and even
    # duplicate (name, bytes) in separate physical slots are legitimate.
    if (type(admitted) is not tuple or type(sealed) is not tuple
            or not 1 <= len(admitted) == len(sealed) <= MAX_FILES):
        raise ValueError("incomplete batch")
    for src, pin in zip(admitted, sealed):
        if type(src) is not tuple or len(src) != 3 or type(pin) is not tuple or len(pin) != 2:
            raise ValueError("invalid source row")
        name, raw, digest = src
        if (type(name) is not str or type(digest) is not str
                or type(pin[0]) is not str or type(pin[1]) is not str
                or type(raw) is not bytes or len(raw) > _FILE_LIMIT
                or (name, digest) != pin or len(digest) != 64
                or PurePath(_filename(name)).suffix.lower() not in _SUFFIXES
                or _unsafe(name) or sha256(raw).hexdigest() != digest):
            raise ValueError("source no longer matches original")


def verify_staged(field, admitted_tuple, raw_reply, *, sealed_manifest):
    """Return a whole-batch literal proof rebuilt locally, or None (never draft).

    Candidate bytes: {"value": str, "citations": [
      {"attachment": 1, "line": 2, "quote": "Owner: Han"}, ...]}.
    Require every physical slot once in order, the exact complete line, and
    agreement of ALL occurrences in EVERY complete, supported original.
    """
    try:
        _sources(admitted_tuple, sealed_manifest)
        doc = _parse(raw_reply)
        if (not _shape(doc, "value", "citations") or type(doc["value"]) is not str
                or not 1 <= len(doc["value"]) <= _LIMIT or type(doc["citations"]) is not list
                or len(doc["citations"]) != len(admitted_tuple)):
            return None
        refs = []
        for slot, ref in enumerate(doc["citations"], 1):
            if (not _shape(ref, "attachment", "line", "quote") or type(ref["attachment"]) is not int
                    or ref["attachment"] != slot or type(ref["line"]) is not int
                    or type(ref["quote"]) is not str or not 1 <= len(ref["quote"]) <= _LIMIT):
                return None
            refs.append({"attachment": slot, "line": ref["line"]})
        # Only the trusted parser decides literal agreement, complete coverage,
        # conflicts, unsupported formats and line/byte offsets. A successful
        # quote match alone is never sufficient evidence of a common value.
        result = verify_answer(field, admitted_tuple, {"value": doc["value"], "citations": refs},
                               expected=len(admitted_tuple))
        if result["status"] != "verified":
            return None
        for src, supplied, trusted in zip(admitted_tuple, doc["citations"], result["citations"], strict=True):
            exact = src[1][trusted["byte_start"]:trusted["byte_end"]]
            if exact != trusted["quote"].encode("utf-8") or supplied["quote"] != trusted["quote"]:
                return None
        return {"value": result["value"], "citations": result["citations"]}
    except (ValueError, RecursionError):
        return None


def _excerpts(src, slot, picks):
    """Walk UTF-8 physical LF/CRLF lines; offsets refer to the original bytes."""
    name, content, digest = src
    if type(picks) is not list or len(picks) > _MAX_EXCERPTS:
        raise ValueError("invalid selections")
    wanted = {}
    previous = 0
    for p in picks:
        if not _shape(p, "line", "quote"):
            raise ValueError("invalid selection")
        lineno, quote = p["line"], p["quote"]
        if (type(lineno) is not int or not previous < lineno <= _FILE_LIMIT + 1
                or type(quote) is not str or not 1 <= len(quote) <= _LIMIT):
            raise ValueError("invalid locator")
        wanted[lineno] = quote
        previous = lineno
    rows = []
    start = 3 if content.startswith(b"\xef\xbb\xbf") else 0
    for n, chunk in enumerate(content[start:].split(b"\n"), 1):
        end = start + len(chunk)
        data = chunk[:-1] if end < len(content) and chunk.endswith(b"\r") else chunk
        original = data.decode("utf-8")
        if _unsafe(original):
            raise ValueError("unsupported text")
        if n in wanted:
            if not original.strip() or len(data) > _LIMIT or original != wanted[n]:
                raise ValueError("inexact quote")
            rows.append(dict(attachment=slot, filename=name, sha256=digest, line=n,
                             byte_start=start, byte_end=start + len(data), quote=original))
        start = end + 1
    if len(rows) != len(wanted):
        raise ValueError("nonexistent line")
    return rows


def verify_staged_excerpts(admitted_tuple, raw_reply, *, sealed_manifest):
    """Check only a candidate's line selections, WITHOUT answering the question.

    Schema {"slots":[{"attachment":1,"excerpts":[{"line":2,"quote":"..."}]}, ...]}.
    An empty per-slot list means "no excerpt selected", NOT absence of evidence.
    Distinct statements or equal words do not establish conflict or agreement.
    Neither free prose, confidence labels, nor inferred statuses are admitted.
    Return None for a bad candidate, changed batch, or no selected lines.
    """
    try:
        _sources(admitted_tuple, sealed_manifest)
        doc = _parse(raw_reply)
        if (not _shape(doc, "slots") or type(doc["slots"]) is not list
                or len(doc["slots"]) != len(admitted_tuple)):
            return None
        slots, count = [], 0
        for slot, (src, row) in enumerate(zip(admitted_tuple, doc["slots"]), 1):
            if (not _shape(row, "attachment", "excerpts") or type(row["attachment"]) is not int
                    or row["attachment"] != slot or type(row["excerpts"]) is not list
                    or count + len(row["excerpts"]) > _MAX_EXCERPTS):
                return None
            excerpts = _excerpts(src, slot, row["excerpts"])
            count += len(excerpts)
            slots.append({"attachment": slot, "excerpts": excerpts})
        return {"kind": "source_excerpts_only", "slots": slots} if count else None
    except (ValueError, RecursionError):
        return None
