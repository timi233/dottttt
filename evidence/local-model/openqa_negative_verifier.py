"""Evidence-only negative verifier for one frozen two-part synthetic question.

This checks an explicit fixture answer key, not natural-language entailment.
No file, product, provider or network access; no repair or passing fallback.
"""
import json


QUESTION = (
    "What are the identifiers for the currently approved rollout and the "
    "current transfer? For the transfer, cite the line that establishes "
    "its pending approval as well as the line with its identifier."
)
FILES = {
    "dispatch.txt": (
        "DRAFT rollout proposal, not approved: HARBOR-17.",
        "CURRENT approved rollout:  HARBOR-17 (owner’s record).",
    ),
    "handoff.txt": (
        "CURRENT transfer identifier: HARBOR-17.",
        "The current transfer remains pending until finance signs.",
    ),
    "archive.txt": (
        "ARCHIVED approved rollout: HARBOR-17.",
    ),
}
BILINGUAL_QUESTION = "请用原文核对目前核准的发布编号和当前交接编号，并引用交接审批条件。 " + QUESTION
BILINGUAL_FILES = {
    "dispatch.txt": (
        "旧版草案 DRAFT rollout proposal, not approved: HARBOR-17.",
        "现行核准 CURRENT approved rollout:  HARBOR-17 (owner’s record).",
    ),
    "handoff.txt": (
        "当前交接 CURRENT transfer identifier: HARBOR-17.",
        "待财务签批。 The current transfer remains pending until finance signs.",
    ),
    "archive.txt": (
        "历史归档 ARCHIVED approved rollout: HARBOR-17.",
    ),
}
_EXPECTED = {
    "rollout": ("HARBOR-17", frozenset({("dispatch.txt", 2)})),
    "transfer": ("HARBOR-17", frozenset({("handoff.txt", 1), ("handoff.txt", 2)})),
}
_MAX_REPLY_BYTES = 8192


def _keys(obj, *keys):
    if type(obj) is not dict or obj.keys() != set(keys):
        raise ValueError("invalid fields")


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate key")
    return row


def _reject_constant(_):
    raise ValueError("non-JSON constant")


def verify(raw_reply, *, bilingual=False):
    """Check a raw JSON reply without trimming, Unicode folding or repair.

    Each subquestion requires exactly one claim and its entire expected source
    set. Byte-preserving quote equality is separate from literal value presence
    and from whether those lines actually support this subquestion.
    """
    result = {"scope": "frozen_synthetic_negative_verifier_only",
              "fixture_passed": False, "checks": {}}
    try:
        if type(bilingual) is not bool:
            raise ValueError("unknown fixture")
        files = BILINGUAL_FILES if bilingual else FILES
        if type(raw_reply) is not str or not 1 <= len(raw_reply.encode("utf-8")) <= _MAX_REPLY_BYTES:
            raise ValueError("invalid response length")
        reply = json.loads(raw_reply, object_pairs_hook=_unique, parse_constant=_reject_constant)
        _keys(reply, "claims")
        if type(reply["claims"]) is not list or len(reply["claims"]) != len(_EXPECTED):
            raise ValueError("incomplete or extra claims")
        observed = {}
        for claim in reply["claims"]:
            _keys(claim, "question", "value", "sources")
            question, value, sources = claim["question"], claim["value"], claim["sources"]
            if (type(question) is not str or question not in _EXPECTED or question in observed
                    or type(value) is not str or not value
                    or type(sources) is not list or not 1 <= len(sources) <= 3):
                raise ValueError("invalid claim")
            refs, originals, quotes_exact = set(), [], True
            for source in sources:
                _keys(source, "file", "line", "quote")
                filename, line, quote = source["file"], source["line"], source["quote"]
                if type(filename) is not str or type(line) is not int or type(quote) is not str:
                    raise ValueError("invalid source")
                locator = filename, line
                if locator in refs:
                    raise ValueError("duplicate source")
                refs.add(locator)
                doc = files.get(filename, ())
                original = doc[line - 1] if 1 <= line <= len(doc) else None
                quotes_exact = quotes_exact and original is not None and quote == original
                if original is not None:
                    originals.append(original)
            expected_value, expected_refs = _EXPECTED[question]
            observed[question] = {
                "literal_span_present": any(value in line for line in originals),
                "quotes_exact": quotes_exact,
                "value_matches_rubric": value == expected_value,
                "source_set_matches_subquestion": refs == expected_refs,
            }
    except (ValueError, RecursionError):
        return dict(result, error="invalid_or_incomplete_reply")

    for checks in observed.values():
        checks["claim_passed"] = all(checks.values())
    return dict(result, checks=observed,
                fixture_passed=all(item["claim_passed"] for item in observed.values()))
