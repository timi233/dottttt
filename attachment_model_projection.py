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

from attachment_answer_verifier import verify_answer
from literal_fields import NaturalFieldIntent, desktop_question, natural_field_intent, requested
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


def _reserve_span(occupied, source_unit, start, end):
    # Two distinct claim groups cannot use overlapping bytes at the same
    # physical position as independent evidence. Separate slots/units (even
    # byte-identical ones) and disjoint spans in one unit remain distinguishable.
    spans = occupied.setdefault(source_unit, [])
    if any(start < previous_end and previous_start < end
           for previous_start, previous_end in spans):
        return False
    spans.append((start, end))
    return True


def _excerpt_card(quotes, selections):
    """Literal positions, NOT model propositions, entity matches or verdicts.

    Keep each model-selected span associated with its checked physical
    positions. The displayed strings come exclusively from the originals;
    nearby incidental values in the full units are not selected spans. Full
    units are still shown once, in original order, for human context.
    """
    lines = ["以下是模型选出的原文，已核对位置。",
             "未确认这些片段是否涉及问题所指的对象或条件，不能据此作答或判定矛盾。",
             "", "模型所选原文字面片段（仅核对各处出现相同文字，不代表同一对象或条件）："]
    for index, (literal, locations) in enumerate(selections, 1):
        lines += [f"{index}. 所选文字：{literal}", "   模型所列位置：" + "；".join(locations)]
    lines += ["", "所列位置的完整原文（按附件顺序，仅供人工核对）：", *quotes]
    return "\n".join(lines)


def _owner_field_scope(question):
    # Reuse the desktop's complete-question grammars, never a label proposed
    # by a model or inferred from an original. Preserve any stated batch size.
    # No new mobile grants, filtered questions, or TAB-based promotion.
    if "\t" in question:
        return None
    try:
        natural = natural_field_intent(question)
    except ValueError:
        natural = None
    if natural is not None:
        return natural
    try:
        fields = requested(question) or desktop_question(question)
    except ValueError:
        return None
    return NaturalFieldIntent(fields[0], None) if fields and len(fields) == 1 else None


def _field_agreement(field, docs, originals):
    if docs["status"] != "answer" or len(docs["claims"]) != 1:
        return None
    claim = docs["claims"][0]
    proposal = {"value": claim["value"], "citations": [
        {"attachment": ref["slot"], "line": ref["line"]} for ref in claim["citations"]]}
    proof = verify_answer(field, originals, proposal, expected=len(originals))
    if proof["status"] != "verified":
        return None
    return (f"逐份核对了 {len(originals)} 份原件的字段「{field}」。"
            f"原文记录的值为「{proof['value']}」。仅核对该完整字段，不判断记录是否属实。")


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
    if verified.kind not in ("source_lines_only", "no_citations_proposed"):
        return _UNAVAILABLE
    scope = _owner_field_scope(question_utf8.decode("utf-8"))
    if scope is not None and scope.source_count not in (None, len(sealed_manifest)):
        return _UNAVAILABLE
    if verified.kind == "no_citations_proposed":
        return _INSUFFICIENT

    # inspect_reply already strictly validated this same immutable str, all
    # locators, complete schema, source sizes, order and independently pinned hashes.
    doc = json.loads(raw_reply)
    by_ref = {(row.slot, row.line): row for row in verified.lines}
    groups, selections, occupied = [], [], {}
    for claim in doc["claims"]:
        value = claim["value"]
        if value != value.strip() or not value.isprintable() or len(value.encode("utf-8")) > 256:
            return _UNAVAILABLE
        group, locations, selected_literal = [], [], None
        for ref in claim["citations"]:
            row = by_ref[ref["slot"], ref["line"]]
            match = _anchor(row, value, originals[row.slot - 1][1])
            if match is None:
                return _UNAVAILABLE
            anchor, literal = match
            if not _reserve_span(occupied, (anchor.slot, anchor.line), anchor.byte_start, anchor.byte_end):
                return _UNAVAILABLE
            if selected_literal is not None and literal != selected_literal:
                return _UNAVAILABLE
            selected_literal = literal
            group.append(anchor)
            locations.append(f"附件 {anchor.slot} 第 {anchor.line} 行")
        groups.append(tuple(group))
        selections.append((selected_literal, tuple(locations)))
    quotes = [f"附件 {r.slot} 第 {r.line} 行：{r.text}" for r in verified.lines]
    if scope is not None:
        # When the trusted owner grammar identifies one exact field, the
        # independent whole-batch verifier can reject wrong entities, partial
        # values or contrary records. Do not then surface those same candidate
        # values as a generic excerpt card. The ordinary offline field report
        # remains available; no model verdict or inferred replacement value.
        agreed = _field_agreement(scope.field, doc, originals)
        if agreed is None:
            return _UNAVAILABLE
        return Projection("literal_field_agreement", "\n".join([agreed, *quotes]), tuple(groups))
    return Projection("source_excerpts", _excerpt_card(quotes, selections), tuple(groups))
