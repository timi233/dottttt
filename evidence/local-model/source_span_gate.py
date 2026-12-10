"""Offline proof of literal attachment provenance, not factual inference.

Only explicitly admitted UTF-8 bytes are inspected. A claim names exactly one
case-sensitive basename, one-based line, and complete verbatim line. Line
terminators are not part of the quote. The source digest covers original bytes.

This checks what was quoted and whether it literally contains the proposed
value. It cannot decide if a quote supports that value as an answer to the
question, reconcile source contradictions, or prove that a refusal was needed.
"""
import hashlib
import re
import unicodedata

MAX_LABELS = 16
MAX_PROPOSALS = 32
MAX_FILES = 16
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_QUOTE_BYTES = 2048
MAX_VALUE_BYTES = 256
LABEL = re.compile(r"[A-Z][A-Z0-9_]{0,31}")
PROPOSE_KEYS = {"label", "status", "value", "citation"}
CITE_KEYS = {"filename", "line", "quote"}
REFUSE_KEYS = {"label", "status"}


def _utf8(s, limit):
    if type(s) is not str or not s or len(s) > limit:
        return None
    try:
        data = s.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return data if len(data) <= limit else None


def _safely_visible(text, controls=""):
    return all(
        ch in controls or unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        for ch in text
    )


def _basename(name):
    return (
        _utf8(name, 128) is not None
        and name == name.strip()
        and name not in {".", ".."}
        and not any(ch in name for ch in "/\\:")
        and name == unicodedata.normalize("NFC", name)
        and _safely_visible(name)
    )


def _sources(admitted):
    if type(admitted) not in {list, tuple} or len(admitted) > MAX_FILES:
        raise ValueError("invalid admitted attachment list")
    entries = {}
    folded = set()
    total = 0
    for pair in admitted:
        if type(pair) not in {tuple, list} or len(pair) != 2:
            raise ValueError("invalid admitted attachment entry")
        name, raw = pair
        if not _basename(name) or type(raw) is not bytes:
            raise ValueError("invalid admitted attachment")
        key = unicodedata.normalize("NFC", name.casefold())
        if key in folded:
            raise ValueError("ambiguous admitted attachment names")
        folded.add(key)
        total += len(raw)
        if len(raw) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("admitted attachment byte limit")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("admitted attachment must be UTF-8") from None
        text = text.replace("\r\n", "\n")
        if not _safely_visible(text, controls="\n\t"):
            raise ValueError("unsupported admitted attachment controls")
        entries[name] = (text.split("\n"), hashlib.sha256(raw).hexdigest())
    return entries


def _word_char(ch):
    return ch == "_" or (bool(ch) and unicodedata.category(ch)[0] in "LNM")


def _joined(text, start, end):
    left = text[start - 1] if start else ""
    right = text[end] if end < len(text) else ""
    before_left = text[start - 2] if start > 1 else ""
    after_right = text[end + 1] if end + 1 < len(text) else ""
    if _word_char(left) and _word_char(text[start]):
        return True
    if _word_char(right) and _word_char(text[end - 1]):
        return True
    # Do not split compound identifiers, version numbers, or dotted names.
    joiners = {"-", ".", "/", "−", "‐", "‑"}
    if left in joiners and _word_char(before_left) and _word_char(text[start]):
        return True
    if right in joiners and _word_char(after_right) and _word_char(text[end - 1]):
        return True
    if text[start].isdigit():
        if left in {"+", "-", "−", ".", "$", "¥", "€", "£"}:
            return True
        if left in {",", ":"} and before_left.isdigit():
            return True
    if (
        text[start] in {"+", "-", "−", "."}
        and start + 1 < end
        and text[start + 1].isdigit()
        and _word_char(left)
    ):
        return True
    if text[end - 1].isdigit() and (
        right in {"%", "％", "‰"}
        or right in {",", ":"} and after_right.isdigit()
    ):
        return True
    return False


def _contains_literal(line, value):
    # The model may not omit a sign, extract a piece of an identifier/decimal,
    # or treat a substring embedded in a longer word as a reported fact.
    start = line.find(value)
    while start != -1:
        if not _joined(line, start, start + len(value)):
            return True
        start = line.find(value, start + 1)
    return False


def _reject(reason):
    return {"status": "rejected", "reason": reason}


def _check(proposal, sources):
    status = proposal.get("status")
    if status == "refused":
        if len(proposal) != len(REFUSE_KEYS) or proposal.keys() != REFUSE_KEYS:
            return _reject("refusal_must_not_supply_value_or_source")
        return {"status": "refused"}
    if status != "claim" or len(proposal) != len(PROPOSE_KEYS) or proposal.keys() != PROPOSE_KEYS:
        return _reject("invalid_proposal")
    value, citation = proposal["value"], proposal["citation"]
    if _utf8(value, MAX_VALUE_BYTES) is None or value != value.strip() or not _safely_visible(value):
        return _reject("invalid_literal_value")
    if type(citation) is not dict or len(citation) != len(CITE_KEYS) or citation.keys() != CITE_KEYS:
        return _reject("citation_must_name_one_exact_line")
    name, line, quote = citation["filename"], citation["line"], citation["quote"]
    if not _basename(name) or name not in sources:
        return _reject("source_not_admitted")
    lines, digest = sources[name]
    if type(line) is not int or not 1 <= line <= len(lines):
        return _reject("invalid_source_line")
    if _utf8(quote, MAX_QUOTE_BYTES) is None or not _safely_visible(quote, controls="\t"):
        return _reject("invalid_quote")
    if quote != lines[line - 1]:
        return _reject("quote_does_not_match_source_line")
    if not _contains_literal(quote, value):
        return _reject("value_not_literal_in_quote")
    return {
        "status": "provenance_matched",
        "value": value,
        "citation": {"filename": name, "line": line, "quote": quote, "source_sha256": digest},
    }


def verify(requested_labels, admitted_sources, proposals):
    """Return per-label provenance and safe abstentions; never assert correctness.

    Caller inputs: unique requested label names (no expected answers) and a
    sequence of (exact basename, original bytes) pairs. Malformed caller inputs
    raise ValueError.

    Untrusted proposals: a list of exact typed dictionaries. A claim has
    label/status="claim"/value/citation={filename,line,quote}; an abstention has
    only label/status="refused". An unusable or unrequested proposal label makes
    the whole batch ambiguous; repeated proposals invalidate the repeated label.
    Refusal is safe to show as an abstention, not verified absence.
    """
    if (
        type(requested_labels) not in {list, tuple}
        or not 1 <= len(requested_labels) <= MAX_LABELS
        or any(_utf8(label, 32) is None or not LABEL.fullmatch(label) for label in requested_labels)
        or len(set(requested_labels)) != len(requested_labels)
    ):
        raise ValueError("invalid requested labels")
    sources = _sources(admitted_sources)
    by_label = {label: [] for label in requested_labels}
    issues = set()
    if type(proposals) is not list or len(proposals) > MAX_PROPOSALS:
        issues.add("invalid_proposal_batch")
    else:
        for item in proposals:
            label = item.get("label") if type(item) is dict else None
            if _utf8(label, 32) is None or not LABEL.fullmatch(label):
                issues.add("invalid_proposal_label")
            elif label not in by_label:
                issues.add("unrequested_proposal_label")
            else:
                by_label[label].append(item)
    outputs = {}
    for label, items in by_label.items():
        if issues:
            outputs[label] = _reject("ambiguous_proposal_batch")
        elif not items:
            outputs[label] = _reject("missing_proposal")
        elif len(items) != 1:
            outputs[label] = _reject("duplicate_or_conflicting_proposal")
        else:
            outputs[label] = _check(items[0], sources)
    return {
        "fields": outputs,
        "batch_issues": sorted(issues),
        "no_rejected_fields": not issues and all(f["status"] != "rejected" for f in outputs.values()),
    }
