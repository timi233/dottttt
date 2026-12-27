"""Offline literal-field comparison over one complete, independently pinned batch.

Not a natural language parser or an authorization. The native owner supplies
one exact field and the entire registered batch of original bytes. No file I/O,
model, fallback, or partial answers. Only present-day literal agreement or
difference across these records is reported, never that one source is right.
"""
from dataclasses import dataclass, field as private
from hashlib import sha256
from io import BytesIO
import json
import re
from struct import error as StructError
from xml.etree.ElementTree import ParseError, fromstring
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipError

from attachment_typed_sources import (TextLine, WordParagraph, XlsxCell, TypedSourceError,
                                      TypedUnit, _office_units, _pack, _txt_units)
from attachment_office_sources import _SECTION, _WORD_DEFAULTS, _W, _SPACE
from docx_evidence import _MAIN, _MC, _known_parts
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


@dataclass(frozen=True, slots=True)
class _WordTableCell:
    table: int
    row: int
    column: int


def _stock_table_cells(raw, slot):
    """Field-only: complete default python-docx package, table-only main body.

    No dependency on a Word engine. Compare exact two-column geometry and the
    plain text element hierarchy, not a recursive search for some matching rows.
    TableNormal and document defaults are fixed by the known part digests.
    """
    def need(ok):
        if not ok:
            raise TypedSourceError("unsupported_layout", slot)

    def node(el, tag, attrs=None):
        need(el.tag == _W + tag and el.attrib == {_W + k:v for k,v in (attrs or {}).items()}
             and not (el.text or "").strip() and all(not (c.tail or "").strip() for c in el))
        return list(el)

    def leaf(el, tag, attrs):
        need(not node(el, tag, attrs))

    # Caller only enters after the ordinary, bounded parser rejected the DOCX.
    # Re-run the same validated bounded ZIP/part/relations/XML checks. Never
    # unpack files or use arbitrary relationship targets or alternate renderers.
    doc = _known_parts(raw)[_MAIN]
    with ZipFile(BytesIO(raw)) as z:
        extra = {n for n in z.namelist() if n.startswith("word/") and n != _MAIN}
        need(extra == _WORD_DEFAULTS.keys()
             and all(sha256(z.read(n)).hexdigest() == h for n,h in _WORD_DEFAULTS.items()))
    need(doc.attrib == {_MC+"Ignorable":"w14 wp14"} and len(doc) == 1
         and not (doc.text or "").strip() and not (doc[0].tail or "").strip())
    body = node(doc[0], "body")
    need(len(body) >= 2)
    sect = body[-1]
    need(sect.tag == _W+"sectPr" and len(sect) == len(_SECTION)
         and not (sect.text or "").strip() and all(not (c.tail or "").strip() for c in sect)
         and all(k in {_W+"rsidR",_W+"rsidRPr",_W+"rsidSect"} and re.fullmatch("[0-9A-Fa-f]{8}",v)
                 for k,v in sect.attrib.items()))
    for el,(tag,attrs) in zip(sect,_SECTION.items()):
        leaf(el,tag,attrs)
    for tn, tbl in enumerate(body[:-1],1):
        parts = node(tbl,"tbl")
        need(len(parts) >= 4)  # properties, grid, header, at least one record
        props = node(parts[0],"tblPr")
        need(len(props) == 2)
        leaf(props[0],"tblW",{"type":"auto","w":"0"})
        leaf(props[1],"tblLook",{"firstColumn":"1","firstRow":"1","lastColumn":"0",
              "lastRow":"0","noHBand":"0","noVBand":"1","val":"04A0"})
        grid = node(parts[1],"tblGrid")
        need(len(grid) == 2)
        for col in grid:
            leaf(col,"gridCol",{"w":"4320"})
        for rn,tr in enumerate(parts[2:],1):
            cells = node(tr,"tr")
            need(len(cells) == 2)
            for cn,tc in enumerate(cells,1):
                content = node(tc,"tc")
                need(len(content)==2)
                prop = node(content[0],"tcPr")
                need(len(prop)==1)
                leaf(prop[0],"tcW",{"type":"dxa","w":"4320"})
                chunks = []
                for run in node(content[1],"p"):
                    for el in node(run,"r"):
                        txt = el.text or ""
                        need(el.tag==_W+"t" and not len(el)
                             and el.attrib in ({},{_SPACE:"preserve"})
                             and (not txt or txt.isprintable())
                             and (txt == txt.strip(" ") or el.attrib == {_SPACE:"preserve"}))
                        chunks.append(txt)
                yield TypedUnit(_WordTableCell(tn,rn,cn),"".join(chunks))


def _field_text_units(raw, slot):
    # Offline *physical line* lookup only. The batch preflight hashes the
    # unchanged bytes first. Recognize a single file-initial UTF-8 signature
    # and CRLF pairs; never fold lone CR, Unicode breaks or interior BOMs.
    # The provider's narrower TXT wire/locator contract remains untouched.
    yield from _txt_units(raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n"), slot)


def _field_units(row, pin, slot):
    try:
        yield from _office_units(row,pin,slot)
        return
    except TypedSourceError as error:
        if error.reason != "unsupported_original" or not row[0].lower().endswith(".docx"):
            raise
    try:
        yield from _stock_table_cells(row[1],slot)
    except TypedSourceError:
        raise
    except (ValueError, OSError, KeyError, OverflowError, BadZipFile, ParseError, StructError, ZipError):
        raise TypedSourceError("unsupported_original",slot) from None


def _word_rows(src):
    # Reader emitted exactly two coordinates per row, including empty cells.
    for i in range(0,len(src.units),2):
        a,b = src.units[i:i+2]
        pos = a.locator
        if pos.row == 1:
            if (a.literal,b.literal) not in (("字段","值"),("Field","Value")):
                raise _Layout
        else:
            if not _KEY.fullmatch(a.literal) or a.literal != a.literal.strip():
                raise _Layout
            yield a.literal,b.literal,b.locator,f"正文第 {pos.table} 张表，第 {pos.row} 行（字段第 1 列 / 值第 2 列）"


def field_table_batch(names):
    """Format capability only; never a read grant or substitute for the sealed manifest."""
    suffixes = {name.lower().rsplit(".",1)[-1] for name in names}
    return 2 <= len(names) <= 8 and "docx" in suffixes and len(suffixes)>1 and suffixes <= {"txt","docx","xlsx"}


def is_field_table(name, raw):
    """Intake shape check only. No content escapes; full batch rechecked on owner action."""
    if type(raw) is not bytes or not raw or len(raw)>256*1024:
        return False
    digest = sha256(raw).hexdigest()
    try:
        src, = _pack(((name,raw,digest),),((name,digest),),lambda row,pin,slot:_stock_table_cells(row[1],slot))
        return src.format == "docx" and all(_KEY.fullmatch(key) for key,_value,_loc,_where in _word_rows(src))
    except (ValueError,OSError,KeyError,OverflowError,BadZipFile,ParseError,StructError,ZipError):
        return False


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
        yield label, text, pos, where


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
            yield key, row.get("B", ""), XlsxCell(sheet, f"B{n}"), f"工作表 {_quote(sheet)}，字段 A{n} / 值 B{n}"


def _scan_field(field, sources, originals):
    issues, confirmed = [], []
    for src in sources:
        word_table = type(src.units[0].locator) is _WordTableCell
        tabular = word_table or src.format == "xlsx"
        records = (_word_rows(src) if word_table else _sheet_records(src, originals[src.slot - 1][1])
                   if src.format == "xlsx" else _text_records(src))
        hits = []
        try:
            for label, literal, locator, where in records:
                if label != field and tabular and not literal:
                    raise _Layout  # unpaired table record; no partial lookup
                if label == field:
                    value = _literal_value(literal, len(literal.encode()) <= 256, comparison=True)
                    # A sheet value has no field separator/padding. Never strip
                    # a meaningful leading/trailing space to manufacture agreement.
                    if value and (not value.isprintable() or tabular and value != literal):
                        value = None
                    hits.append((value, where, locator))
        except _Layout:
            issues.append(("unsupported", _label(src) + "：格式不支持。"
                           + ("每张非空工作表须用 A/B 两列文本单元格，首行为「字段 / 值」或「Field / Value」。"
                              if src.format == "xlsx" else "每张 Word 表须为「字段 / 值」或「Field / Value」两列表。"
                              if word_table else "每个非空行或正文段落都须为「字段：值」。")))
            continue
        if not hits:
            issues.append(("missing", _label(src) + "：在受支持的字段记录中未找到这个完整字段名。"))
        elif len(hits) != 1:
            issues.append(("ambiguous", _label(src) + f"：字段出现 {len(hits)} 次，未选择其中一条。"))
        elif hits[0][0] is None:
            issues.append(("incomplete", _label(src) + f" · {hits[0][1]}：值为空、占位或不符合文字限制。"))
        else:
            confirmed.append((hits[0][0], _label(src) + " · " + hits[0][1], (src.slot, hits[0][2])))
    return issues, confirmed


def verify_typed_field_selection(field, sources, originals, value, positions):
    """Use only the caller's full, independently repacked batch after consent.

    A matching value in a different cell/paragraph is not evidence, even
    where the selected field happens to contain that same value elsewhere.
    Never substitute the offline result for an incomplete model selection.
    """
    issues, confirmed = _scan_field(field, sources, originals)
    if (issues or not confirmed or any(v != value for v, _, _ in confirmed)
            or positions != {key for _, _, key in confirmed}):
        return None
    return (f"逐份核对了 {len(confirmed)} 份原件的字段「{field}」。"
            f"原文记录的值为「{confirmed[0][0]}」。仅核对该完整字段，不判断记录是否属实。\n"
            + "\n".join(where for _, where, _ in confirmed))


def check_typed_field(field, originals, *, sealed_manifest):
    """Return a bounded plain-text owner card. Caller must not share it onwards."""
    if type(field) is not str or not _KEY.fullmatch(field) or field != field.strip():
        return FieldCheck("unavailable", "请指定一个完整的原文字段名，不使用模糊匹配。")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        if e.reason in ("changed_original", "invalid_original", "incomplete_batch"):
            return FieldCheck("unavailable", "附件与原登记清单不匹配，未生成字段核对结果。")
        prefix = f"附件 {e.slot}" if type(e.slot) is int else "这批附件"
        return FieldCheck("unsupported", prefix + " 无法完整读取为受支持的可见原文，未给出部分结果。")

    issues, confirmed = _scan_field(field, sources, originals)
    if issues:
        # Private values from other originals cannot appear beside an incomplete
        # batch. Keep all missing/ambiguous slots actionable without ranking them.
        kinds = {k for k,_ in issues}
        return FieldCheck(next(iter(kinds)) if len(kinds) == 1 else "incomplete",
                          "未完成整批字段核对，不显示部分值。\n" + "\n".join(s for _,s in issues))
    values = {v for v,_,_ in confirmed}
    if len(values) == 1:
        status = "agreement"
        head = f"已逐份核对字段「{field}」：{len(sources)} 份原件均记录为 {_quote(confirmed[0][0])}。"
    else:
        status = "different"
        head = f"字段「{field}」记录的值不同，未选择其中任何一份作为答案。"
    rows = [f"{loc}：{_quote(val)}" for val, loc,_ in confirmed]
    return FieldCheck(status, "\n".join([head, *rows, "仅比较所选原件中这个完整字段的字面值，不判断实际情况。未调用模型。"]))
