"""Strict joint scorer for the six synthetic attachment questions.

Use only on new replies explicitly asked to contain one
LABEL: VALUE | FILENAME row per question, no other text. Both arms use the
same three attachments; the singleton arm gets one question per call.
This does not rescore historical provider replies.
"""
import re

EXPECTED = {
    "DOCK": ("HARBOR-731", "dispatch.txt"),
    "INSPECTION": ("12", "dispatch.txt"),
    "BACKUP": ("37", "stock.csv"),
    "STORAGE": ("ORBIT-204", "stock.csv"),
    "RELEASE": ("HOLD", "approval.md"),
    "EXCEPTION": ("LIME-406", "approval.md"),
}
LABELS = tuple(EXPECTED)
SOURCES = frozenset(filename for _, filename in EXPECTED.values())
MAX_REPLY_BYTES = 4096
ROW = re.compile(
    r"([A-Z][A-Z0-9_]{0,31}): ([A-Za-z0-9][A-Za-z0-9_-]{0,63})"
    r" \| ([A-Za-z0-9_-][A-Za-z0-9_.-]{0,95})"
)


def score(answer, labels=LABELS):
    """Compare exact rows, keeping independent value and citation scores."""
    if (type(labels) is not tuple or not 0 < len(labels) <= len(LABELS)
            or any(type(label) is not str or label not in EXPECTED for label in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError("expected a nonempty tuple of unique fixture labels")
    rows = {label: [] for label in labels}
    issues = set()
    if type(answer) is not str:
        issues.add("non_text")
    elif len(answer) > MAX_REPLY_BYTES:
        issues.add("too_large")
    else:
        try:
            if len(answer.encode("utf-8")) > MAX_REPLY_BYTES:
                issues.add("too_large")
        except UnicodeEncodeError:
            issues.add("invalid_text")
    if not issues:
        text = answer.replace("\r\n", "\n").removesuffix("\n")
        for line in text.split("\n") if text else ():
            row = ROW.fullmatch(line)
            if not row:
                issues.add("malformed_row")
            elif row[1] not in rows:
                issues.add("unexpected_label")
            else:
                rows[row[1]].append(row.groups()[1:])

    # A malformed reply or label from another call invalidates that reply.
    # Duplicates invalidate their field; an invented basename invalidates
    # the citation, not an otherwise correctly extracted exact value.
    usable = not issues
    fields = {}
    for label in labels:
        value, source = EXPECTED[label]
        entries = rows[label]
        unique = len(entries) == 1
        known = unique and entries[0][1] in SOURCES
        if not entries:
            issues.add("missing_label")
        elif not unique:
            issues.add("duplicate_label")
        elif not known:
            issues.add("unlisted_source")
        value_ok = bool(usable and unique and entries[0][0] == value)
        source_ok = bool(usable and known and entries[0][1] == source)
        fields[label] = {
            "value_correct": value_ok, "source_correct": source_ok,
            "joint_correct": value_ok and source_ok,
        }
    return _summary(fields, issues)


def _summary(fields, issues):
    result = {
        key: sum(row[key] for row in fields.values())
        for key in ("value_correct", "source_correct", "joint_correct")
    }
    result.update(expected=len(fields), format_ok=not issues, issues=sorted(issues), fields=fields)
    result["passed"] = result["format_ok"] and result["joint_correct"] == result["expected"]
    return result


def compare(batch, singletons):
    """Score the same six labels for both arms; omitted calls count as missing."""
    if (type(singletons) is not dict or len(singletons) > len(LABELS)
            or any(type(label) is not str or label not in EXPECTED for label in singletons)):
        raise ValueError("expected fixture labels as singleton keys")
    calls = {label: score(singletons.get(label, ""), (label,)) for label in LABELS}
    fields = {label: result["fields"][label] for label, result in calls.items()}
    issues = {issue for result in calls.values() for issue in result["issues"]}
    return {"batch": score(batch), "singletons": {**_summary(fields, issues), "calls": calls}}
