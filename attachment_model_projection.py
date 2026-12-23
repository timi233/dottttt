"""Project a slot-line-v2 reply into a private, plain-text, opt-in owner view.

No I/O, model, globals with request data, or persistence. The caller authorizes a
specific invocation and current view, supplies independent question/source pins,
and re-reads all originals on completion. An anchor proves a literal position,
not relevance, semantic correctness, contradiction or completeness. A receipt
alone does not grant access and is not a replay token.
"""
from dataclasses import dataclass, field
import json
import unicodedata

from openqa_physical_evidence import inspect_reply


@dataclass(frozen=True)
class _Anchor:
    slot: int
    line: int
    sha256: str
    byte_start: int
    byte_end: int


@dataclass(frozen=True, repr=False)
class Projection:
    kind: str
    owner_text: str = field(repr=False)
    _groups: tuple = field(default=(), repr=False)

    def receipt(self):
        """Fresh JSON-safe coordinates only; no prose, excerpts, names or question."""
        return {"schema": 1, "kind": self.kind, "groups": [
            [{"slot": a.slot, "line": a.line, "sha256": a.sha256,
              "byte_start": a.byte_start, "byte_end": a.byte_end} for a in group]
            for group in self._groups]}


_UNAVAILABLE = Projection("unavailable", "这次无法核对模型给出的出处，没有可展示的候选答案。")
_INSUFFICIENT = Projection("candidate_insufficient",
                           "模型没有找到有出处的候选答案。这不代表所选原件中没有答案。")


def _word(c):
    return bool(c) and (c.isalnum() or unicodedata.category(c) in {"Pc", "Mn", "Mc", "Me"})


# Conservative token joins. Prefer withholding a potentially legitimate span to
# showing a changed identifier, signed/qualified amount, date or measurement.
_JOIN = frozenset("-‐‑'’/\\·／")
_NUM_JOIN = frozenset(".,:．，：")
_SIGNS = frozenset("+-−±＋－≈≃~<>≤≥")
_QUALIFIERS = frozenset("%‰‱％°")


# Additional delimiters beyond whitespace for a candidate embedded in prose.
# Unknown punctuation is NOT a safe boundary: e.g. stripping the leading dot
# in ".25", the currency in "$-25", or an en-dash in "5–10" changes a value.
# A terminating period may follow a value; a leading period may not.
_LEFT_DELIMS = frozenset("""(（[{【「『“‘"'，,、；;：:。！？!?=＝""")
_RIGHT_DELIMS = frozenset(""")）]}】」』”’"'，,、；;：:。！？!?=＝.""")


def _whole(text, start, end):
    def at(i):
        return text[i] if 0 <= i < len(text) else ""
    def joined(i):
        left, right = at(i - 1), at(i)
        if not left or not right:
            return False
        if (_word(left) and _word(right)) or unicodedata.category(right).startswith("M"):
            return True
        # A cut on either side of an internal separator splits the same token.
        for k in (i - 1, i):
            sep, before, after = at(k), at(k - 1), at(k + 1)
            if ((sep in _JOIN and _word(before) and _word(after)) or
                    (sep in _NUM_JOIN and before.isdecimal() and after.isdecimal()) or
                    (sep == "." and _word(before) and _word(after))):
                return True
        return ((right.isdecimal() and (left in _SIGNS or unicodedata.category(left) == "Sc")) or
                (left.isdecimal() and right in _QUALIFIERS))
    left, right = at(start - 1), at(end)
    return (not joined(start) and not joined(end) and not unicodedata.category(at(start)).startswith("M")
            and (not left or left.isspace() or left in _LEFT_DELIMS)
            and (not right or right.isspace() or right in _RIGHT_DELIMS))


def _anchor(row, value, document):
    # Neither Unicode normalization nor case folding is permitted.
    result = None
    pos = row.text.find(value)
    while pos >= 0:
        end = pos + len(value)
        if _whole(row.text, pos, end):
            if result is not None:  # slot+line does not identify which occurrence
                return None
            start = row.byte_start + len(row.text[:pos].encode("utf-8"))
            stop = start + len(value.encode("utf-8"))
            if not row.byte_start <= start < stop <= row.byte_end:
                return None
            literal = document[start:stop].decode("utf-8")
            if literal != value:
                return None
            result = (_Anchor(row.slot, row.line, row.sha256, start, stop), literal)
        pos = row.text.find(value, pos + 1)
    return result


def project_reply(question_utf8, originals, raw_reply, *, sealed_manifest, question_sha256):
    """Project a complete, unmodified reply; never emit a partial claim set.

    Each displayed claim must be present as a complete, unambiguous span in
    *each* of its own cited lines. Additional context-only references cause
    withholding, not fabricated source support. Plain text only, not HTML.
    """
    # The owner registration (never the model reply or the reread subset)
    # determines how many originals must be rechecked before showing anything.
    if type(sealed_manifest) is not tuple:
        return _UNAVAILABLE
    verified = inspect_reply(question_utf8, originals, raw_reply,
                             sealed_manifest=sealed_manifest, question_sha256=question_sha256,
                             distinguish_missing=True, expected_count=len(sealed_manifest))
    if verified.kind == "no_citations_proposed":
        return _INSUFFICIENT
    if verified.kind != "source_lines_only":
        return _UNAVAILABLE

    # inspect_reply already strictly validated this same immutable str, all
    # locators, complete schema, source sizes, order and independently pinned hashes.
    doc = json.loads(raw_reply)
    by_ref = {(row.slot, row.line): row for row in verified.lines}
    groups, items = [], []
    for claim in doc["claims"]:
        value = claim["value"]
        if value != value.strip() or not value.isprintable() or len(value.encode("utf-8")) > 256:
            return _UNAVAILABLE
        group = []
        for ref in claim["citations"]:
            row = by_ref[ref["slot"], ref["line"]]
            match = _anchor(row, value, originals[row.slot - 1][1])
            if match is None:
                return _UNAVAILABLE
            anchor, literal = match
            group.append(anchor)
        groups.append(tuple(group))
        where = "、".join(f"附件 {a.slot} 第 {a.line} 行" for a in group)
        items.append(f"「{literal}」 · {where}")

    conflict = doc["status"] == "conflict"
    header = ("模型列出了不同的候选值，还不能确认材料矛盾，未替你选取。"
              if conflict else "模型建议（待核对）")
    quotes = [f"附件 {r.slot} 第 {r.line} 行：{r.text}" for r in verified.lines]
    card = "\n".join([header, *items, "以下仅核对了引文位置，未确认候选值是否答对或引全：", *quotes])
    return Projection("candidate_conflict" if conflict else "candidate_answer", card, tuple(groups))
