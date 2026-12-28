"""Experimental, explicitly requested relation proof, not a model/egress API.

Only a two-column, named-schema table in every sealed original is in scope.
The caller independently registers the exact question and full ordered batch,
then supplies freshly reread bytes. No I/O, authority, inference, persistence,
model answer, or change to ordinary task/report or mobile entry points.
"""
from dataclasses import dataclass, fields
from hashlib import sha256
import json
import re
import unicodedata

from attachment_typed_field import _field_text_units, _field_units, _WordTableCell
from attachment_typed_sources import TextLine, XlsxCell, _pack
from literal_fields import _KEY

_SCHEMA = "row-witness-v2"
_EXPLICIT = re.compile(
    r"(?:请)?逐份核对这([2-8二两三四五六七八])份附件中"
    r"「([^」]+)」为「([^」]+)」的「([^」]+)」原文值[。？?]?"
)
_CELL = re.compile(r"([AB])([1-9][0-9]{0,6})")
_TYPES = frozenset(("text", "number", "boolean", "date"))


def _need(ok):
    if not ok:
        raise ValueError("row witness unavailable")


def _plain(s, limit=256):
    return (type(s) is str and bool(s) and s == s.strip() and s.isprintable()
            and len(s.encode("utf-8")) <= limit
            and not any(unicodedata.category(c).startswith("C") for c in s))


@dataclass(frozen=True, slots=True, repr=False)
class RowWitnessPlan:
    expected_count: int
    entity_field: str
    entity: str
    target_field: str

    @classmethod
    def parse(cls, instruction):
        try:
            _need(_plain(instruction, 1024))
            match = _EXPLICIT.fullmatch(instruction)
            _need(match is not None)
            count, entity_field, entity, target_field = match.groups()
            _need(entity_field != target_field and all(
                _plain(label, 256) and _KEY.fullmatch(label)
                for label in (entity_field, target_field, entity)))
            n = int(count) if count.isascii() else "二三四五六七八".index(count.replace("两", "二")) + 2
            return cls(n, entity_field, entity, target_field)
        except (ValueError, RecursionError):
            return None


@dataclass(frozen=True, slots=True, repr=False)
class CellRef:
    format: str
    region: str | int | None  # exact sheet name, table ordinal, or None for TSV
    row: int                  # physical row/line, never a projected row index
    column: int               # entity/header 1, target/value 2


@dataclass(frozen=True, slots=True, repr=False)
class RowRecord:
    slot: int
    filename: str
    sha256: str
    context_refs: tuple[CellRef, CellRef, CellRef]  # entity header, field header, entity
    value_anchor: CellRef


@dataclass(frozen=True, slots=True, repr=False)
class RowWitness:
    schema: str
    scope_sha256: str
    plan: RowWitnessPlan
    value: str
    cell_type: str
    rows: tuple[RowRecord, ...]


def _coordinates(src):
    """All admitted units, not only those at a model-proposed location."""
    records = {}

    def add(region, row, column, literal, kind):
        _need(type(row) is int and 1 <= row <= 1048576 and column in (1, 2)
              and kind in _TYPES and _plain(literal)
              and (kind != "boolean" or literal in ("0", "1")))
        cells = records.setdefault(region, {}).setdefault(row, {})
        _need(column not in cells)
        cells[column] = literal, kind

    for unit in src.units:
        pos = unit.locator
        if src.format == "txt":
            # Strict two-column TSV only, no quoting/multiline fields,
            # implied blank/header rows or inferred delimiters.
            _need(type(pos) is TextLine and unit.cell_type is None)
            parts = unit.literal.split("\t")
            _need(len(parts) == 2)
            for col, literal in enumerate(parts, 1):
                add(None, pos.line, col, literal, "text")
        elif src.format == "docx":
            # Only existing complete stock table proof; arbitrary paragraph
            # pairs, nested tables, merged/hidden cells are not this schema.
            _need(type(pos) is _WordTableCell and unit.cell_type is None
                  and type(pos.table) is int and 1 <= pos.table <= 128
                  and 1 <= pos.row <= 128)
            add(pos.table, pos.row, pos.column, unit.literal, "text")
        elif src.format == "xlsx":
            _need(type(pos) is XlsxCell and _plain(pos.sheet, 256))
            match = _CELL.fullmatch(pos.address)
            _need(match is not None)
            add(pos.sheet, int(match[2]), 1 if match[1] == "A" else 2, unit.literal, unit.cell_type)
        else:
            _need(False)
    _need(records)
    return records


def _source_witness(src, plan):
    found = None
    labels = set()
    for region, rows in _coordinates(src).items():
        header = rows.get(1)
        _need(header == {1: (plan.entity_field, "text"), 2: (plan.target_field, "text")} and len(rows) >= 2)
        for row, columns in rows.items():
            if row == 1:
                continue
            _need(columns.keys() == {1, 2})
            label, label_type = columns[1]
            value, cell_type = columns[2]
            # Even a duplicate different entity renders this source ambiguous.
            # No row matching by substring, case-fold, leading zeros, numeric
            # conversion, guessed spelling or equal values alone.
            _need(label_type == "text" and _KEY.fullmatch(label) and label not in labels)
            labels.add(label)
            if label != plan.entity:
                continue
            _need(found is None)
            refs = tuple(CellRef(src.format, region, r, c) for r, c in ((1, 1), (1, 2), (row, 1)))
            found = (value, cell_type, RowRecord(src.slot, src.name, src.sha256,
                     refs, CellRef(src.format, region, row, 2)))
    _need(found is not None)
    return found


def derive_row_witness(question_utf8, originals, *, sealed_manifest, question_sha256):
    """Explicit relation proof from entire, independently sealed, bounded batch.

    Every source must contain the exact named headers and exactly one original
    text identifier for the requested entity. Require agreement of both raw
    value and original type across all sources. Unique keys everywhere and no
    byte-identical originals. An unsupported schema, missing/duplicate entity,
    unknown literal, wrong original, or conflicting recorded value/type yields
    no partial proof. This asserts the recorded table mapping only, never the
    actual state of the entity, which version is authoritative or open QA.
    """
    try:
        _need(type(question_utf8) is bytes and 0 < len(question_utf8) <= 1024
              and type(question_sha256) is str and sha256(question_utf8).hexdigest() == question_sha256)
        plan = RowWitnessPlan.parse(question_utf8.decode("utf-8", "strict"))
        _need(plan is not None and type(sealed_manifest) is tuple
              and len(sealed_manifest) == plan.expected_count)
        # _pack hashes every slot before opening any Office original. Reuse
        # the existing strict stock table reader without broadening its public
        # format allowlist. The independent pins must not come from candidate.
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
        _need(len({s.sha256 for s in sources}) == len(sources))
        witnesses = tuple(_source_witness(s, plan) for s in sources)
        value, cell_type, _ = witnesses[0]
        _need(all(v == value and kind == cell_type for v, kind, _ in witnesses))
        scope = sha256(json.dumps([_SCHEMA, question_sha256, sealed_manifest],
                                  ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
        return RowWitness(_SCHEMA, scope, plan, value, cell_type, tuple(r for _, _, r in witnesses))
    except (ValueError, RecursionError):
        return None


def _same(exact, proposed):
    # The trusted left operand has a tiny fixed-depth shape. Never invoke
    # equality on a candidate-defined object, or let bool==int/dataclass
    # polymorphism satisfy a physical row/slot/column proof.
    if type(exact) is not type(proposed):
        return False
    if type(exact) in (RowWitness, RowWitnessPlan, RowRecord, CellRef):
        return all(_same(getattr(exact, f.name), getattr(proposed, f.name)) for f in fields(exact))
    if type(exact) is tuple:
        return len(exact) == len(proposed) and all(_same(a, b) for a, b in zip(exact, proposed))
    return type(exact) in (str, int, type(None)) and exact == proposed


def verify_row_witness(question_utf8, originals, candidate, *, sealed_manifest, question_sha256):
    """Return the *fresh independently derived* witness or None, never a candidate.

    Silent refusal is intentional; no authority or storage implied. Consume
    only in an explicit future owner-reviewed local entry (not auto-activated
    by model prose or user conversation). Old model protocols are not changed.
    """
    exact = derive_row_witness(question_utf8, originals, sealed_manifest=sealed_manifest,
                               question_sha256=question_sha256)
    try:
        return exact if exact is not None and _same(exact, candidate) else None
    except (AttributeError, TypeError, ValueError, RecursionError):
        return None
