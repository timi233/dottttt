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


_COMPARISON_SCHEMA = "row-witness-compare-v1"
_COMPARE = re.compile(
    r"(?:请)?逐份比较这([2-8二两三四五六七八])份附件中"
    r"「([^」]+)」为「([^」]+)」的「([^」]+)」原文字面及原始类型[。？?]?"
)


@dataclass(frozen=True, slots=True, repr=False)
class RowComparisonPlan:
    expected_count: int
    entity_field: str
    entity: str
    target_field: str

    @classmethod
    def parse(cls, instruction):
        try:
            _need(_plain(instruction, 1024))
            match = _COMPARE.fullmatch(instruction)
            _need(match is not None)
            count, entity_field, entity, target_field = match.groups()
            _need(entity_field != target_field and all(
                _plain(label, 256) and _KEY.fullmatch(label)
                for label in (entity_field, target_field, entity)))
            n = int(count) if count.isascii() else "二三四五六七八".index(count.replace("两", "二")) + 2
            return cls(n, entity_field, entity, target_field)
        except (ValueError, RecursionError):
            return None


# Local composer suggestion only. These narrower label rules are intentionally
# an identical small Python/JavaScript alphabet, not a change to _EXPLICIT or
# the existing exact relation parser's wider literal keys.
_PROPOSAL_SCHEMA = "relation-plan-proposal/1"
_PROPOSAL_SLOT = r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff \-]{0,63}"
_PROPOSAL_LITERAL = re.compile(_PROPOSAL_SLOT)
_PROPOSAL_KEYS = frozenset(("schema", "entity_field", "entity", "target_field"))
_NATURAL_PREFIX = r"(?:请帮我|帮我|请)?(?:查一下|核对一下|看看)?(?:(?:这些|这批)附件(?:中|里)[，, ]?)?"
_NATURAL_END = r"(?:的)?(?:原文是什么|原文值是什么|原文是多少|原文值是多少|原文写的是什么)[。？?]?"
_NATURAL_PROPOSALS = tuple(re.compile(
    _NATURAL_PREFIX +
    re.escape(left) + "(" + _PROPOSAL_SLOT + ")" + re.escape(right) + r"(?:是|为|等于)" +
    re.escape(left) + "(" + _PROPOSAL_SLOT + ")" + re.escape(right) + r"(?:的|时[，,]?)" +
    re.escape(left) + "(" + _PROPOSAL_SLOT + ")" + re.escape(right) + _NATURAL_END
) for left, right in (("「", "」"), ("“", "”"), ('"', '"')))


def _proposal_slot(value):
    return (_plain(value, 256) and _PROPOSAL_LITERAL.fullmatch(value) is not None)


def build_row_relation_query(candidate, count):
    """Validate three explicitly reviewed local labels; return a draft, not a task.

    The caller supplies count from the current staged file selection, never
    from candidate fields. Even an independently generated candidate would be
    untrusted: no answer, authority, filename, locator, path, model/URL,
    source count, scope or other field is accepted from it. The UI must
    still show the exact converted query and obtain a separate owner action
    to adopt it, then use the unchanged explicit attachment submission.
    """
    if (type(count) is not int or not 2 <= count <= 8 or type(candidate) is not dict
            or not all(type(k) is str for k in candidate)
            or candidate.keys() != _PROPOSAL_KEYS
            or type(candidate["schema"]) is not str or candidate["schema"] != _PROPOSAL_SCHEMA
            or not all(_proposal_slot(candidate[k]) for k in ("entity_field", "entity", "target_field"))
            or candidate["entity_field"] == candidate["target_field"]):
        return None
    entity_field, entity, target = (candidate[k] for k in ("entity_field", "entity", "target_field"))
    question = f"逐份核对这{count}份附件中「{entity_field}」为「{entity}」的「{target}」原文值"
    # Round trip through the authoritative, already shipped exact grammar.
    # Never broaden that grammar to accept a proposal as executable intent.
    return question if RowWitnessPlan.parse(question) == RowWitnessPlan(count, entity_field, entity, target) else None


def build_row_relation_comparison_query(candidate, count):
    """Explicit new comparison draft only; never a fallback from equality.

    Reuse the narrow composer candidate validator, not its operation. The
    caller must display the separately chosen comparison sentence and ask
    the owner to submit it. The natural equality proposal remains unchanged.
    """
    exact = build_row_relation_query(candidate, count)
    if exact is None:
        return None
    plan = RowWitnessPlan.parse(exact)
    question = (f"逐份比较这{count}份附件中「{plan.entity_field}」为「{plan.entity}」的"
                f"「{plan.target_field}」原文字面及原始类型")
    expected = RowComparisonPlan(count, plan.entity_field, plan.entity, plan.target_field)
    return question if RowComparisonPlan.parse(question) == expected else None


def propose_row_relation(draft, count):
    """Offer only an explicit natural, single-relation phrasing from draft text.

    No file reads, inference, normalization, missing labels, version selection,
    comparisons or extra requests. All three strings must be literally and
    consistently quoted in the supplied natural-language draft. Exact
    production questions remain unchanged and do not need a proposal.
    """
    if type(count) is not int or not 2 <= count <= 8 or not _plain(draft, 1024):
        return None
    for pattern in _NATURAL_PROPOSALS:
        match = pattern.fullmatch(draft)
        if match is None:
            continue
        entity_field, entity, target_field = match.groups()
        candidate = {"schema": _PROPOSAL_SCHEMA, "entity_field": entity_field,
                     "entity": entity, "target_field": target_field}
        return candidate if build_row_relation_query(candidate, count) is not None else None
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


@dataclass(frozen=True, slots=True, repr=False)
class RowComparisonEntry:
    record: RowRecord
    value: str
    cell_type: str


@dataclass(frozen=True, slots=True, repr=False)
class RowComparisonWitness:
    schema: str
    scope_sha256: str
    plan: RowComparisonPlan
    rows: tuple[RowComparisonEntry, ...]

    @property
    def same_literal(self):
        return len({entry.value for entry in self.rows}) == 1

    @property
    def same_type(self):
        return len({entry.cell_type for entry in self.rows}) == 1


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


def row_comparison_batch(names):
    """Format-only capability; explicitly selecting originals is separate."""
    if (type(names) is not tuple or not 2 <= len(names) <= 8
            or any(type(n) is not str or "." not in n for n in names)):
        return False
    formats = {n.rsplit(".", 1)[-1].lower() for n in names}
    return 2 <= len(formats) <= 3 and formats <= {"txt", "xlsx", "docx"}


def is_relation_word_table(name, raw, *, plan=None):
    """Strict named Word-table shape, not a source grant or a candidate answer.

    An explicitly selected local file may be staged after the shape check.
    Ordinary receipt intake must additionally supply its independently
    registered comparison plan. These named tables are never promoted to
    the legacy Field/Value reader, arbitrary paragraph/model input, or phone.
    """
    if (type(name) is not str or not name.lower().endswith(".docx")
            or type(raw) is not bytes or not 0 < len(raw) <= 256 * 1024
            or (plan is not None and type(plan) is not RowComparisonPlan)):
        return False
    try:
        digest = sha256(raw).hexdigest()
        source, = _pack(((name,raw,digest),), ((name,digest),), _field_units)
        _need(source.format == "docx")
        if plan is not None:
            # Exact ordered first-row headers and entire unique entity set;
            # the current target must actually exist in this Word original.
            _source_witness(source, plan)
        else:
            # Shape-only local picker: no inferred entity, field, plan,
            # read receipt or value escapes. The existing table reader
            # validates *all* physical cells and strict default OOXML parts.
            headers, labels = None, set()
            for rows in _coordinates(source).values():
                head = rows.get(1)
                _need(head is not None and head.keys() == {1,2} and len(rows) >= 2)
                a,b = head[1],head[2]
                _need(a[1] == b[1] == "text" and a[0] != b[0]
                      and _KEY.fullmatch(a[0]) and _KEY.fullmatch(b[0]))
                if headers is None:
                    headers = (a,b)
                _need(headers == (a,b))
                for row, cells in rows.items():
                    if row == 1:
                        continue
                    _need(cells.keys() == {1,2})
                    label,kind = cells[1]
                    _need(kind == cells[2][1] == "text" and _KEY.fullmatch(label) and label not in labels)
                    labels.add(label)
            _need(headers is not None and labels)
        return True
    except (ValueError, RecursionError):
        return False


def derive_row_comparison(question_utf8, originals, *, sealed_manifest, question_sha256):
    """Full comparison proof; never select a winner or reinterpret original types.

    This explicit operation requires mixed TXT TSV, XLSX, or strict stock
    Word tables (at least two formats). Each named-schema original supplies
    one exact entity/value row and its original
    type; if any source, row, field, literal or registration is missing,
    ambiguous, unsupported, duplicated or changed, no partial witness exists.
    A different literal or type is not a refusal here, nor evidence that
    either physical record is true, current, numerically equal or authoritative.
    """
    try:
        _need(type(question_utf8) is bytes and 0 < len(question_utf8) <= 1024
              and type(question_sha256) is str and sha256(question_utf8).hexdigest() == question_sha256)
        plan = RowComparisonPlan.parse(question_utf8.decode("utf-8", "strict"))
        _need(plan is not None and type(sealed_manifest) is tuple
              and len(sealed_manifest) == plan.expected_count
              and all(type(pin) is tuple and len(pin) == 2 and type(pin[0]) is str for pin in sealed_manifest)
              and row_comparison_batch(tuple(pin[0] for pin in sealed_manifest)))
        # Same bounded full-batch pin/physical-row validation as equality;
        # do not use the prior result as proof or drop other originals.
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
        _need(len({s.sha256 for s in sources}) == len(sources))
        entries = tuple(RowComparisonEntry(record, value, cell_type)
                        for value, cell_type, record in (_source_witness(s, plan) for s in sources))
        scope = sha256(json.dumps([_COMPARISON_SCHEMA, question_sha256, sealed_manifest],
                                  ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
        return RowComparisonWitness(_COMPARISON_SCHEMA, scope, plan, entries)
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
