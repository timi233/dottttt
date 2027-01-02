"""Project a slot-line-v2 reply into a private, plain-text, opt-in owner view.

No I/O, model, globals with request data, or persistence. The caller authorizes a
specific invocation and current view, supplies independent question/source pins,
and re-reads all originals on completion. An anchor proves a literal position,
not relevance, semantic correctness, contradiction or completeness. A receipt
alone does not grant access and is not a replay token.
"""
from dataclasses import dataclass, field
import json
import re
import unicodedata

from attachment_answer_verifier import verify_answer
from literal_fields import _record_parts, model_common_field_scope as _owner_field_scope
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
# French-style digit grouping uses nonbreaking spaces. Between digits these
# are internal separators, not permissible cuts at a whole-token boundary.
_NUM_JOIN = frozenset(".,:．，：\u00a0\u202f")
_SIGNS = frozenset("+-−±＋－≈≃~<>≤≥")
_QUALIFIERS = frozenset("%‰‱％°")
_NUMERIC_START = re.compile(r"[+＋\-−－]?(?:\d|[.．]\d)")
_COMPARE = frozenset("<>≤≥≠≈≃~＜＞")


def _omits_comparison(text, start, end):
    # In e.g. "差值：≤ -3.2", whitespace after ≤ is typography, not a
    # license to turn a bound into an unqualified measurement. Bare "="
    # can introduce an actual reading; only pair it with a comparison sign.
    if not _NUMERIC_START.match(text, start, end):
        return False
    i = start
    while i and text[i - 1].isspace():
        i -= 1
    return bool(i and (text[i - 1] in _COMPARE or (
        i >= 2 and text[i - 1] in "=＝" and text[i - 2] in "<>!＜＞！")))


# Additional delimiters beyond whitespace for a candidate embedded in prose.
# Unknown punctuation is NOT a safe boundary: e.g. stripping the leading dot
# in ".25", the currency in "$-25", or an en-dash in "5–10" changes a value.
# A terminating period may follow a value; a leading period may not.
_LEFT_DELIMS = frozenset("""(（[{【「『“‘"'，,、；;：:。！？!?=＝""")
_RIGHT_DELIMS = frozenset(""")）]}】」』”’"'，,、；;：:。！？!?=＝.""")


# These marks are *pairs*, not additional token delimiters. Admit a new
# multilingual quote form only when the complete source unit consists of
# one closed alphabetic label. Never use these marks as one-sided prose,
# title fragments, number/unit boundaries, or inferred field separators.
_STANDALONE_QUOTE_PAIRS = {"«": "»", "‹": "›", "《": "》", "〈": "〉"}


def _standalone_quoted_label(text, start, end):
    if (start != 1 or end != len(text) - 1 or end - start < 2
            or _STANDALONE_QUOTE_PAIRS.get(text[0]) != text[-1]):
        return False
    value = text[start:end]
    # No digits, units attached to numbers, identifier joins, signs,
    # punctuation, nested quotes, or normalization. Exact spelling only.
    return (value[0].isalpha() and value[-1].isalpha()
            and all(c.isalpha() or c == " " for c in value))


def _cuts_uncertainty(text, index):
    # In "12.5 ± 0.3" both numbers belong to the same measurement. Spaces
    # around the sign do not license rendering either side as an exact value.
    left, right = index - 1, index
    while left >= 0 and text[left].isspace():
        left -= 1
    while right < len(text) and text[right].isspace():
        right += 1
    if left < 0 or right == len(text):
        return False
    if text[left] == "±":
        return bool(_NUMERIC_START.match(text, right))
    if text[left].isdecimal() and text[right] == "±":
        right += 1
        while right < len(text) and text[right].isspace():
            right += 1
        return bool(_NUMERIC_START.match(text, right))
    return False


def _whole(text, start, end):
    def at(i):
        return text[i] if 0 <= i < len(text) else ""
    def joined(i):
        left, right = at(i - 1), at(i)
        if not left or not right:
            return False
        if (_word(left) and _word(right)) or unicodedata.category(right).startswith("M"):
            return True
        # Space before a scale sign is typographic: "7.25 ‰" is neither
        # the bare number 7.25 nor a standalone ‰. Inspect only boundaries,
        # without normalizing the source or moving the returned coordinates.
        if left.isdecimal() and right.isspace():
            k = i + 1
            while at(k).isspace():
                k += 1
            if at(k) in _QUALIFIERS:
                return True
        elif left.isspace() and right in _QUALIFIERS:
            k = i - 2
            while at(k).isspace():
                k -= 1
            if at(k).isdecimal():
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
    if (joined(start) or joined(end) or unicodedata.category(at(start)).startswith("M")
            or _omits_comparison(text, start, end)
            or _cuts_uncertainty(text, start) or _cuts_uncertainty(text, end)):
        return False
    if ((not left or left.isspace() or left in _LEFT_DELIMS)
            and (not right or right.isspace() or right in _RIGHT_DELIMS)):
        return True
    return _standalone_quoted_label(text, start, end)


# This small grammar is for a *literal excerpt*, never an inferred count.
# Delimit names explicitly: treating an arbitrary run of Han characters as a
# delimiter would admit negations, partial names, qualifiers and other items.
_COUNT_ENTITY = r"(?P<entity>「[\u4e00-\u9fff]{1,32}」)"
_COUNT_ITEM = r"(?P<item>「[\u4e00-\u9fff]{1,32}」)"
_COUNT_UNIT = r"(?P<unit>[只件张本枚册把台辆套份])"
_COUNT_OWN = re.compile(_COUNT_ENTITY + "的" + _COUNT_ITEM + "(?:共)?有多少" + _COUNT_UNIT + "[？?]")
_COUNT_IN = re.compile(_COUNT_ENTITY + "里(?:共)?有多少" + _COUNT_UNIT + _COUNT_ITEM + "[？?]")
_COUNT_DIGITS = re.compile(r"(?:0|[1-9][0-9]{0,8})")


def _count_positions(scope, doc, by_ref, originals):
    """Exact complete affirmative record per file; missing/mixed records fail.

    Positions are character offsets inside the pinned physical line. Only the
    literal integer with the exact owner-specified classifier may be selected.
    Quoted or historic assertions, bare numbers, extra prose and all other
    layouts are out of scope; no inferred count or semantic aggregation.
    """
    if doc["status"] != "answer" or len(doc["claims"]) != 1:
        return None
    claim, positions = doc["claims"][0], {}
    value = claim["value"]
    entity, item, unit = scope.group("entity", "item", "unit")
    if value[-1] != unit or not _COUNT_DIGITS.fullmatch(value[:-1]):
        return None
    # The complete line, not an isolated substring, must express the same
    # affirmative relation between the two literal names. Drop nothing but
    # the optional full stop in these exact source sentence forms.
    # Possession and physical presence are different relations.
    prefix, suffix = ((entity + "的" + item, "") if scope.re is _COUNT_OWN
                      else (entity + "里", item))
    for row in by_ref.values():
        raw = originals[row.slot - 1][1]
        if row.slot in positions or raw.strip(b"\n") != row.text.encode("utf-8"):
            return None
        for verb in ("有", "共有"):
            left = prefix + verb
            body = left + value + suffix
            if row.text == body or row.text == body + "。":
                positions[row.slot] = len(left)
                break
        else:
            return None
    return positions if len(positions) == len(originals) else None


def _field_value_start(text, field, candidate):
    """Character offset in a strict key:value unit, never a free-text guess.

    Only horizontal record padding may differ. The owner selected the field;
    the exact parser and whole-batch verifier (not this offset) prove agreement.
    """
    try:
        label, rhs = _record_parts(text, question=True)
    except ValueError:
        return None
    if label != field or rhs is None or rhs.strip(" \t") != candidate:
        return None
    start = len(text) - len(rhs.lstrip(" \t"))
    # The parsed separator is a field boundary, even in "Folio 7:042".
    # Applying prose-token rules across that colon treats it as a time or
    # ratio and wrongly drops an independently verified complete RHS. Apply
    # the remaining span checks inside the RHS; do not alter generic spans.
    return start if _whole(text[start:], 0, len(candidate)) else None


def _anchor(row, value, document, *, scoped_pos=None):
    # Neither Unicode normalization nor case folding is permitted.
    result = None
    pos = row.text.find(value)
    while pos >= 0:
        end = pos + len(value)
        whole = _whole(row.text, pos, end) if scoped_pos is None else pos == scoped_pos
        if whole:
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
    question = question_utf8.decode("utf-8")
    scope = _owner_field_scope(question)
    if scope is not None and scope.source_count not in (None, len(sealed_manifest)):
        return _UNAVAILABLE
    if verified.kind == "no_citations_proposed":
        return _INSUFFICIENT

    # inspect_reply already strictly validated this same immutable str, all
    # locators, complete schema, source sizes, order and independently pinned hashes.
    doc = json.loads(raw_reply)
    by_ref = {(row.slot, row.line): row for row in verified.lines}
    count_scope = _COUNT_OWN.fullmatch(question) or _COUNT_IN.fullmatch(question)
    count_positions = {}
    if count_scope is not None:
        count_positions = _count_positions(count_scope, doc, by_ref, originals)
        if count_positions is None:
            return _UNAVAILABLE  # never salvage a subset as a generic excerpt
    groups, selections, occupied = [], [], {}
    for claim in doc["claims"]:
        value = claim["value"]
        if value != value.strip() or not value.isprintable() or len(value.encode("utf-8")) > 256:
            return _UNAVAILABLE
        group, locations, selected_literal = [], [], None
        for ref in claim["citations"]:
            row = by_ref[ref["slot"], ref["line"]]
            scoped_pos = count_positions.get(row.slot)
            if scope is not None:
                scoped_pos = _field_value_start(row.text, scope.field, value)
                if scoped_pos is None:
                    return _UNAVAILABLE
            match = _anchor(row, value, originals[row.slot - 1][1], scoped_pos=scoped_pos)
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
