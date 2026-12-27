"""Immutable source packing for an owner-authorized local attachment request.

The caller must supply the full batch *after* consent. This module has no I/O
or authorization mechanism. Pins must come from a separate, trusted, ordered
registration, never from a proposed model reply or from a re-read subset.
A locator is a physical source position, not an inference about its contents.
"""
from dataclasses import dataclass
from hashlib import sha256
import re
from typing import ClassVar
from unicodedata import category

from attachment_office_sources import (
    BodyParagraph, MAX_SOURCES, MAX_TEXT_BYTES, MAX_UNIT_BYTES, MAX_UNITS,
    OfficeSourceError, SheetCell, read_office_units,
)

MAX_TXT_RAW_BYTES = 8192
MAX_OFFICE_RAW_BYTES = 256 * 1024
MAX_TOTAL_RAW_BYTES = 1024 * 1024
_NAME = re.compile(r"[^/\\:]+\.(txt|docx|xlsx)", re.ASCII | re.IGNORECASE)
_SHA = re.compile("[0-9a-f]{64}")


class TypedSourceError(ValueError):
    """The complete batch was withheld. Errors carry no filenames or prose."""

    def __init__(self, reason, slot=None):
        self.reason = reason
        self.slot = slot
        super().__init__(reason if slot is None else f"{reason}: slot {slot}")


@dataclass(frozen=True, slots=True)
class TextLine:
    line: int
    kind: ClassVar[str] = "text_line"


@dataclass(frozen=True, slots=True)
class WordParagraph:
    paragraph: int
    kind: ClassVar[str] = "word_paragraph"


@dataclass(frozen=True, slots=True, repr=False)
class XlsxCell:
    sheet: str
    address: str
    kind: ClassVar[str] = "xlsx_cell"


@dataclass(frozen=True, slots=True, repr=False)
class TypedUnit:
    locator: TextLine | WordParagraph | XlsxCell
    literal: str
    cell_type: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class TypedSource:
    slot: int
    name: str
    sha256: str
    format: str
    units: tuple[TypedUnit, ...]


def _require(ok, reason, slot=None):
    if not ok:
        raise TypedSourceError(reason, slot)


def _literal_char(c):
    return not (category(c).startswith("C") or c in "\u2028\u2029")


def _formats(originals, pins):
    """Validate ALL slots and sizes before opening any compressed original."""
    _require(type(originals) is tuple and type(pins) is tuple and
             1 <= len(originals) == len(pins) <= MAX_SOURCES, "incomplete_batch")
    formats = []
    total = 0
    for slot, (row, pin) in enumerate(zip(originals, pins), 1):
        _require(type(row) is tuple and len(row) == 3 and type(pin) is tuple and
                 len(pin) == 2 and all(type(x) is str for x in pin), "invalid_original", slot)
        name, data, digest = row
        _require(type(name) is str and type(digest) is str and len(digest) == 64 and
                 _SHA.fullmatch(digest) and (name, digest) == pin, "changed_original", slot)
        _require(0 < len(name) <= 160 and name == name.strip() and name.isprintable() and
                 len(name.encode("utf-8")) <= 160, "unsupported_name", slot)
        match = _NAME.fullmatch(name)
        _require(match is not None, "unsupported_name", slot)
        fmt = match[1].lower()
        size_limit = MAX_TXT_RAW_BYTES if fmt == "txt" else MAX_OFFICE_RAW_BYTES
        _require(type(data) is bytes and 0 < len(data) <= size_limit, "invalid_original", slot)
        total += len(data)
        _require(total <= MAX_TOTAL_RAW_BYTES, "over_budget", slot)
        _require(sha256(data).hexdigest() == digest, "changed_original", slot)
        formats.append(fmt)
    return formats


def _txt_units(data, slot):
    # This is the original TXT dialect: LF-delimited UTF-8, no lossy decoding,
    # retention of interior blank lines, no extra line created by a final LF.
    try:
        doc = data.decode("utf-8", "strict")
    except UnicodeDecodeError:
        raise TypedSourceError("unsupported_literal", slot) from None
    _require(doc.strip(), "no_literal", slot)
    for line, literal in enumerate(doc.removesuffix("\n").split("\n"), 1):
        _require(all(c == "\t" or _literal_char(c) for c in literal), "unsupported_literal", slot)
        yield TypedUnit(TextLine(line), literal)


def _office_units(row, pin, slot):
    # Scope was already checked batch-wide; the narrower reader only accepts
    # Office originals. Map its single-file slot back to the original slot.
    try:
        units = read_office_units((row,), sealed_manifest=(pin,))
    except OfficeSourceError as err:
        raise TypedSourceError(err.reason, slot) from None
    for unit in units:
        pos = unit.locator
        if type(pos) is BodyParagraph:
            locator = WordParagraph(pos.number)
        elif type(pos) is SheetCell:
            locator = XlsxCell(pos.sheet, pos.address)
        else:
            raise TypedSourceError("unsupported_locator", slot)
        yield TypedUnit(locator, unit.literal, unit.cell_type)


def pack_sources(originals, *, sealed_manifest) -> tuple[TypedSource, ...]:
    """Pack all independent pins in order or reject; never truncate or drop a file.

    Accepts exact tuples (basename, immutable raw bytes, lowercase SHA-256).
    Duplicate basenames are independent original slots. Office literals are
    nonblank body paragraphs or unformatted cells from supported layouts, not
    rendered lines. An empty paragraph can affect the number of later ones.
    """
    return _pack(originals, sealed_manifest, _office_units)


def _pack(originals, sealed_manifest, office_reader, *, txt_reader=_txt_units):
    """Shared immutable batch and aggregate limits; only pack_sources builds model input."""
    formats = _formats(originals, sealed_manifest)
    result = []
    count = size = 0
    for slot, (row, fmt, pin) in enumerate(zip(originals, formats, sealed_manifest), 1):
        name, data, digest = row
        reader = txt_reader(data, slot) if fmt == "txt" else office_reader(row, pin, slot)
        units = []
        for unit in reader:
            length = len(unit.literal.encode("utf-8"))
            count += 1
            size += length
            _require(length <= MAX_UNIT_BYTES and count <= MAX_UNITS and size <= MAX_TEXT_BYTES,
                     "over_budget", slot)
            units.append(unit)
        _require(units, "no_literal", slot)
        result.append(TypedSource(slot, name, digest, fmt, tuple(units)))
    return tuple(result)


def _wire_locator(pos):
    if type(pos) is TextLine:
        return {"kind": pos.kind, "line": pos.line}
    if type(pos) is WordParagraph:
        return {"kind": pos.kind, "paragraph": pos.paragraph}
    if type(pos) is XlsxCell:
        return {"kind": pos.kind, "sheet": pos.sheet, "address": pos.address}
    raise TypedSourceError("unsupported_locator")


def wire_sources(sources):
    """Fresh JSON containers from pack_sources; not an untrusted-input validator."""
    return [{"slot": src.slot, "name": src.name, "sha256": src.sha256, "format": src.format,
             "units": [{"locator": _wire_locator(unit.locator), "text": unit.literal,
                        **({"cell_type": unit.cell_type} if type(unit.locator) is XlsxCell else {})}
                       for unit in src.units]} for src in sources]
