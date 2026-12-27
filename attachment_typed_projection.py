"""Opt-in, local owner-only projection of unit-citing replies; no I/O or persistence.

Always use the caller's independently re-read originals and independently
registered pins. A complete literal at the right position is not a semantic
answer, a proof of absence, or a confirmed conflict. Never render raw model
output. Render the resulting owner card as plain text, not HTML or Markdown.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json

from attachment_model_projection import _owner_field_scope, _excerpt_card, _field_value_start, _reserve_span, _whole
from attachment_typed_field import verify_typed_field_selection
from attachment_typed_sources import TextLine, WordParagraph, XlsxCell, pack_sources

_MAX_REPLY = 16384
_MAX_VALUE = 256
_MAX_QUOTED = 8192


def _check(ok):
    if not ok:
        raise ValueError("unverified")


def _unique(pairs):
    result = dict(pairs)
    _check(len(pairs) == len(result))
    return result


def _invalid(_):
    raise ValueError("not an integer")


def _keys(obj, *expected):
    _check(type(obj) is dict and obj.keys() == set(expected))


def _number(n):
    _check(type(n) is int and n > 0)
    return n


def _key(citation):
    _keys(citation, "slot", "locator")
    slot = _number(citation["slot"])
    loc = citation["locator"]
    _check(type(loc) is dict)
    kind = loc.get("kind")
    if kind == "text_line":
        _keys(loc, "kind", "line")
        return slot, TextLine(_number(loc["line"]))
    if kind == "word_paragraph":
        _keys(loc, "kind", "paragraph")
        return slot, WordParagraph(_number(loc["paragraph"]))
    _check(kind == "xlsx_cell")
    _keys(loc, "kind", "sheet", "address")
    _check(type(loc["sheet"]) is str and type(loc["address"]) is str)
    # Exact source-pack membership verifies the worksheet and canonical A1;
    # do not strip, parse numbers, case-fold, or translate coordinates.
    return slot, XlsxCell(loc["sheet"], loc["address"])


def _position(pos):
    if type(pos) is TextLine:
        return {"kind": pos.kind, "line": pos.line}
    if type(pos) is WordParagraph:
        return {"kind": pos.kind, "paragraph": pos.paragraph}
    return {"kind": pos.kind, "sheet": pos.sheet, "address": pos.address}


def _where(slot, pos):
    if type(pos) is TextLine:
        return f"附件 {slot} 第 {pos.line} 行"
    if type(pos) is WordParagraph:
        return f"附件 {slot} 正文第 {pos.paragraph} 段"
    return f"附件 {slot} 工作表「{pos.sheet}」单元格 {pos.address}"


def _cell_type_label(unit):
    if unit.cell_type == "boolean":
        _check(unit.literal in ("0", "1"))
        return "布尔值（1 = TRUE）" if unit.literal == "1" else "布尔值（0 = FALSE）"
    labels = {"text": "文本", "number": "数值（未格式化）", "date": "日期（未格式化）"}
    _check(unit.cell_type in labels)
    return labels[unit.cell_type]


def _source_quote(key, unit):
    quote = f"{_where(*key)}：{unit.literal}"
    if type(unit.locator) is XlsxCell:
        quote += " 〔原始单元格类型：" + _cell_type_label(unit) + "〕"
    return quote


def _locate(literal, candidate, *, scoped_pos=None):
    """One exact whole span; offsets are UTF-8 bytes IN THIS UNIT, not OOXML."""
    found = None
    i = literal.find(candidate)
    while i != -1:
        j = i + len(candidate)
        # The scoped offset is supplied only for an exact parsed text/Word
        # field RHS. A cell or unscoped excerpt still needs prose boundaries.
        whole = _whole(literal, i, j) if scoped_pos is None else i == scoped_pos
        if whole:
            _check(found is None)
            start = len(literal[:i].encode())
            quoted = literal[i:j]
            found = start, start + len(quoted.encode()), quoted
        i = literal.find(candidate, i + 1)
    _check(found is not None)
    return found


@dataclass(frozen=True, slots=True, repr=False)
class _Anchor:
    slot: int
    locator: TextLine | WordParagraph | XlsxCell
    start: int
    end: int

    def coordinates(self):
        return {"slot": self.slot, "locator": _position(self.locator),
                "unit_utf8_start": self.start, "unit_utf8_end": self.end}


@dataclass(frozen=True, slots=True, repr=False)
class TypedProjection:
    kind: str
    owner_text: str = field(repr=False)
    _scope: str | None = field(default=None, repr=False)
    _groups: tuple = field(default=(), repr=False)

    def receipt(self):
        """Fresh, content-minimized metadata; no access or storage permission."""
        return {"schema": "typed-unit-v1", "kind": self.kind, "scope_sha256": self._scope,
                "groups": [[anchor.coordinates() for anchor in refs] for refs in self._groups]}


_UNAVAILABLE = TypedProjection("unavailable", "这次无法核对模型给出的出处，没有可展示的候选答案。")


def project_typed_reply(question_utf8, originals, raw_reply, *, sealed_manifest, question_sha256):
    """Rebuild all units before showing ANY result, including a 'missing' result."""
    try:
        _check(type(question_utf8) is bytes and 0 < len(question_utf8) <= 4096 and
               type(question_sha256) is str and sha256(question_utf8).hexdigest() == question_sha256)
        q = question_utf8.decode("utf-8")
        # Match the admitted question whitespace only; do not normalize its
        # hash or relax candidate values, locators or source-unit validation.
        _check(q.strip() and all(c in "\n\t" or c.isprintable() for c in q))
        _check(type(raw_reply) is str and 0 < len(raw_reply) <= _MAX_REPLY and
               len(raw_reply.encode()) <= _MAX_REPLY)
        doc = json.loads(raw_reply, object_pairs_hook=_unique, parse_constant=_invalid, parse_float=_invalid)
        _keys(doc, "status", "claims")
        status, claims = doc["status"], doc["claims"]
        _check(status in ("answer", "missing", "conflict") and type(claims) is list)

        sources = pack_sources(originals, sealed_manifest=sealed_manifest)
        scope = sha256(json.dumps(["typed-unit-v1", question_sha256, sealed_manifest],
                                  ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
        owner_scope = _owner_field_scope(q)
        _check(owner_scope is None or owner_scope.source_count in (None, len(sources)))
        if status == "missing":
            _check(not claims)
            return TypedProjection("candidate_insufficient",
                                   "模型没有找到有出处的候选答案。这不代表所选原件中没有答案。", scope)
        _check((2 if status == "conflict" else 1) <= len(claims) <= 8)
        units = {(src.slot, u.locator): u for src in sources for u in src.units}
        cited, values, groups, selections, occupied = set(), set(), [], [], {}
        for claim in claims:
            _keys(claim, "value", "citations")
            candidate, refs = claim["value"], claim["citations"]
            _check(type(candidate) is str and 0 < len(candidate) <= _MAX_VALUE and
                   candidate.isprintable() and candidate == candidate.strip() and
                   len(candidate.encode()) <= _MAX_VALUE and candidate not in values)
            _check(type(refs) is list and 1 <= len(refs) <= 8)
            values.add(candidate)
            seen, group, locations, selected_literal = set(), [], [], None
            cell_types = set()
            for citation in refs:
                key = _key(citation)
                _check(key in units and key not in seen)
                unit = units[key]
                scoped_pos = None
                if owner_scope is not None and type(unit.locator) in (TextLine, WordParagraph):
                    scoped_pos = _field_value_start(unit.literal, owner_scope.field, candidate)
                    _check(scoped_pos is not None)
                start, end, quoted = _locate(unit.literal, candidate, scoped_pos=scoped_pos)
                if type(unit.locator) is XlsxCell:
                    # The same raw token can denote different typed values.
                    # In particular boolean 1 does not corroborate numeric 1.
                    _check(unit.cell_type in {"text", "number", "boolean", "date"})
                    cell_types.add(unit.cell_type)
                    _check(len(cell_types) == 1)
                _check(_reserve_span(occupied, key, start, end))
                _check(selected_literal is None or selected_literal == quoted)
                selected_literal = quoted
                group.append(_Anchor(*key, start, end))
                location = _where(*key)
                if type(unit.locator) is XlsxCell and unit.cell_type == "boolean":
                    # The selected-span list precedes the full excerpts. Do
                    # not show an unqualified '1' there as numeric evidence.
                    location += "〔原始单元格类型：" + _cell_type_label(unit) + "〕"
                locations.append(location)
                seen.add(key)
                cited.add(key)
            groups.append(tuple(group))
            selections.append((selected_literal, tuple(locations)))

        # Show only cited originals, in original order and at most once per unit.
        rows = [(key, unit) for key, unit in units.items() if key in cited]
        _check(sum(len(unit.literal.encode()) for _, unit in rows) <= _MAX_QUOTED)
        quotes = [_source_quote(key, unit) for key, unit in rows]
        if owner_scope is not None:
            # Ordinary open-ended replies remain excerpts. Only an exact
            # owner-specified field, one answer claim and a complete proof
            # using the offline field reader can cross the agreement gate.
            _check(status == "answer" and len(selections) == 1)
            agreed = verify_typed_field_selection(owner_scope.field, sources, selections[0][0], cited)
            _check(agreed is not None)
            return TypedProjection("literal_field_agreement", "\n".join([agreed, *quotes]), scope, tuple(groups))
        # A matching value in a cell/paragraph cannot establish which entity,
        # version or field its surrounding document assigns it to. A model's
        # answer/conflict flag must not change what this owner view asserts.
        return TypedProjection("source_excerpts", _excerpt_card(quotes, selections), scope, tuple(groups))
    except (ValueError, RecursionError):
        return _UNAVAILABLE
