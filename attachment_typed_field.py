"""Offline literal-field comparison over one complete, independently pinned batch.

Not a natural language parser or an authorization. The native owner supplies
one exact field and the entire registered batch of original bytes. No file I/O,
model, fallback, or partial answers. Only present-day literal agreement or
difference across these records is reported, never that one source is right.
"""
from dataclasses import dataclass, field as private
from io import BytesIO
import json
import re
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from attachment_typed_sources import (TextLine, WordParagraph, XlsxCell, TypedSourceError,
                                      pack_sources)
from literal_fields import _KEY, _literal_value, _record_parts


@dataclass(frozen=True, slots=True, repr=False)
class FieldCheck:
    kind: str
    owner_text: str = private(repr=False)


class _Layout(ValueError):
    pass


def _quote(value):
    # Quote arbitrary user-provided text as data on one line (including names).
    return json.dumps(value, ensure_ascii=False)


def _label(src):
    return f"附件 {src.slot} · {_quote(src.name)}"


def _text_records(src):
    for unit in src.units:
        value = unit.literal
        if not value.strip(" \t"):
            continue
        try:
            label, text = _record_parts(value, question=True)
        except ValueError:
            raise _Layout from None
        if text is None or not _KEY.fullmatch(label):
            raise _Layout
        pos = unit.locator
        if type(pos) is TextLine:
            where = f"第 {pos.line} 行"
        elif type(pos) is WordParagraph:
            where = f"正文第 {pos.paragraph} 段"
        else:
            raise _Layout
        yield label, text, where


def _text_cells_only(raw):
    # The already-validated, bounded workbook reader produces a literal string
    # for numeric and boolean cells too ("1" could mean TRUE or the number 1).
    # It is not a type-preserving field-table dialect. Reject populated cells
    # of those types, using the SAME immutable bytes, not guessed data formats.
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(BytesIO(raw)) as z:
        for name in z.namelist():
            if re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]*\.xml", name):
                for cell in fromstring(z.read(name)).iter(ns + "c"):
                    if len(cell) and cell.get("t") not in ("s", "inlineStr"):
                        raise _Layout


def _sheet_records(src, raw):
    _text_cells_only(raw)
    # Every sheet with a visible nonblank unit must identify the A/B schema.
    # An empty sheet/row holds no record. Never pair an arbitrary neighbor.
    sheets = {}
    for unit in src.units:
        pos = unit.locator
        if type(pos) is not XlsxCell:
            raise _Layout
        match = re.fullmatch(r"([AB])([1-9][0-9]{0,6})", pos.address)
        if not match:
            raise _Layout
        rows = sheets.setdefault(pos.sheet, {})
        row = rows.setdefault(int(match[2]), {})
        if match[1] in row:
            raise _Layout
        row[match[1]] = unit.literal
    for sheet, rows in sheets.items():
        head = rows.get(1, {})
        if (head.get("A"), head.get("B")) not in (("字段", "值"), ("Field", "Value")):
            raise _Layout
        for n, row in sorted(rows.items()):
            if n == 1:
                continue
            key = row.get("A")
            if key is None or not _KEY.fullmatch(key) or key != key.strip():
                raise _Layout
            # The pinned reader omits blank cells. A key with a blank value
            # is an incomplete record; it may NOT be called absent.
            yield key, row.get("B", ""), f"工作表 {_quote(sheet)}，字段 A{n} / 值 B{n}"


def check_typed_field(field, originals, *, sealed_manifest):
    """Return a bounded plain-text owner card. Caller must not share it onwards."""
    if type(field) is not str or not _KEY.fullmatch(field) or field != field.strip():
        return FieldCheck("unavailable", "请指定一个完整的原文字段名，不使用模糊匹配。")
    try:
        sources = pack_sources(originals, sealed_manifest=sealed_manifest)
    except TypedSourceError as e:
        if e.reason in ("changed_original", "invalid_original", "incomplete_batch"):
            return FieldCheck("unavailable", "附件与原登记清单不匹配，未生成字段核对结果。")
        prefix = f"附件 {e.slot}" if type(e.slot) is int else "这批附件"
        return FieldCheck("unsupported", prefix + " 无法完整读取为受支持的可见原文，未给出部分结果。")

    issues, confirmed = [], []
    for src in sources:
        records = _sheet_records(src, originals[src.slot - 1][1]) if src.format == "xlsx" else _text_records(src)
        hits = []
        try:
            for label, literal, where in records:
                if label != field and src.format == "xlsx" and not literal:
                    raise _Layout  # unpaired table record; no partial lookup
                if label == field:
                    value = _literal_value(literal, len(literal.encode()) <= 256, comparison=True)
                    # A sheet value has no field separator/padding. Never strip
                    # a meaningful leading/trailing space to manufacture agreement.
                    if value and (not value.isprintable() or src.format == "xlsx" and value != literal):
                        value = None
                    hits.append((value, where))
        except _Layout:
            issues.append(("unsupported", _label(src) + "：格式不支持。"
                           + ("每张非空工作表须用 A/B 两列文本单元格，首行为「字段 / 值」或「Field / Value」。"
                              if src.format == "xlsx" else "每个非空行或正文段落都须为「字段：值」。")))
            continue
        if not hits:
            issues.append(("missing", _label(src) + "：在受支持的字段记录中未找到这个完整字段名。"))
        elif len(hits) != 1:
            issues.append(("ambiguous", _label(src) + f"：字段出现 {len(hits)} 次，未选择其中一条。"))
        elif hits[0][0] is None:
            issues.append(("incomplete", _label(src) + f" · {hits[0][1]}：值为空、占位或不符合文字限制。"))
        else:
            confirmed.append((hits[0][0], _label(src) + " · " + hits[0][1]))
    if issues:
        # Private values from other originals cannot appear beside an incomplete
        # batch. Keep all missing/ambiguous slots actionable without ranking them.
        kinds = {k for k,_ in issues}
        return FieldCheck(next(iter(kinds)) if len(kinds) == 1 else "incomplete",
                          "未完成整批字段核对，不显示部分值。\n" + "\n".join(s for _,s in issues))
    values = {v for v,_ in confirmed}
    if len(values) == 1:
        status = "agreement"
        head = f"已逐份核对字段「{field}」：{len(sources)} 份原件均记录为 {_quote(confirmed[0][0])}。"
    else:
        status = "different"
        head = f"字段「{field}」记录的值不同，未选择其中任何一份作为答案。"
    rows = [f"{loc}：{_quote(val)}" for val, loc in confirmed]
    return FieldCheck(status, "\n".join([head, *rows, "仅比较所选原件中这个完整字段的字面值，不判断实际情况。未调用模型。"]))
