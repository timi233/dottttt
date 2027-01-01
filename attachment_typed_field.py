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
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipError

from attachment_typed_sources import (TextLine, WordParagraph, XlsxCell, TypedSourceError,
                                      TypedUnit, _office_units, _pack, _txt_units)
from attachment_office_sources import _SECTION, _WORD_DEFAULTS, _W, _SPACE
from docx_evidence import _MAIN, _MC, _known_parts
from literal_fields import (_KEY, _NAT_QUOTED, _SHEET_ERROR_TOKENS, _literal_value,
                            _natural_label, _record_parts, _source_count, _unresolved)


@dataclass(frozen=True, slots=True, repr=False)
class FieldCheck:
    kind: str
    owner_text: str = private(repr=False)
    # Ephemeral proof only, never part of the stored/public result.
    word_rows: tuple = private(default=(), repr=False, compare=False)
    xlsx_cells: tuple = private(default=(), repr=False, compare=False)
    field_cells: tuple = private(default=(), repr=False, compare=False)
    field_word_rows: tuple = private(default=(), repr=False, compare=False)


_FIELD_OCCURRENCE_QUESTIONS = (
    re.compile(rf"这(?P<count>[两二三四五六七八2-8])份附件[里中]字段(?P<label>{_NAT_QUOTED.pattern})"
               r"(?:各|分别)出现了几次[？?](?:请标出位置[，,]不要显示字段值[。.]?)?"),
    re.compile(rf"how many times does the field (?P<label>{_NAT_QUOTED.pattern}) appear in each of these "
               r"(?P<count>two|three|four|five|six|seven|eight|[2-8]) attachments\?"
               r"(?: show the locations, not the values\.?)?", re.ASCII | re.I),
)


@dataclass(frozen=True, slots=True)
class MixedFieldLocations:
    """An explicit local audit of label positions, not values or equality."""
    field: str
    source_count: int

    @classmethod
    def parse(cls, instruction):
        # Count the exact label in every original, not its spelling anywhere
        # in the content. Do not consume an added filter or a request for values.
        for pattern in _FIELD_OCCURRENCE_QUESTIONS:
            if match := pattern.fullmatch(instruction.strip()):
                return cls(_natural_label(match["label"], frozenset()), _source_count(match["count"]))
        count_pattern = r"([两二三四五六七八2-8])"
        text = instruction.strip()
        match = re.fullmatch(
            rf"(?:请)?逐份列出这{count_pattern}份附件中字段「([^」]+)」的出现位置[。？?]?", text)
        if match is None:
            match = re.fullmatch(
                rf"这{count_pattern}份附件中(?:字段)?「([^」]+)」分别出现在哪里[？?]", text)
        if match is None:
            return None
        count, field = match.groups()
        if not _KEY.fullmatch(field) or field != field.strip():
            raise ValueError("请指定一个完整的原文字段名。")
        number = int(count) if count.isascii() else "二三四五六七八".index(count.replace("两", "二")) + 2
        return cls(field, number)


# A question about separate original values is not a question about one
# common value. Keep the count, quoted key, per-file scope and complete
# question explicit; qualifiers and second requests must not disappear.
_PER_FILE_VALUE_QUESTIONS = (
    re.compile(rf"(?:请问[，, ]*)?这(?P<count>[两二三四五六七八2-8])份附件(?:[中里]的?|的) *"
               rf"(?:字段 *)?(?P<label>{_NAT_QUOTED.pattern})的原文值分别是什么[？?]"),
    re.compile(rf"what is the original value of (?P<label>{_NAT_QUOTED.pattern}) in each of these "
               r"(?P<count>two|three|four|five|six|seven|eight|[2-8]) attachments\?",
               re.ASCII | re.IGNORECASE),
)


# Asking for the provenance already printed next to every original value
# does not expand this operation. Consume the suffix in full, so a filter or
# second operation after it still fails instead of being silently dropped.
_ZH_CITED_VALUE_LIST = r"的(?:原文值|原始值)(?:[，,] *(?:并)?(?:标明|注明)(?:出处|来源))?"

# Scope-first instructions list raw values per original, never a common
# value or comparison. Parse every remaining character as a quoted list.
_SCOPE_FIRST_VALUE_LISTS = (
    (re.compile(r"(?:请问[，, ]*)?这([两二三四五六七八2-8])份附件各自的 *"
                r"""(?=[「“"'].{0,1024}(?:原文值|原始值)(?:分别)?是什么[？?]\Z)"""),
     re.compile(r"的?(?:原文值|原始值)(?:分别)?是什么[？?]")),
    (re.compile(r"for each of these (two|three|four|five|six|seven|eight|[2-8]) attachments, "
                r"what are the original values of ", re.ASCII | re.IGNORECASE),
     re.compile(r"\?")),
    (re.compile(r"这([两二三四五六七八2-8])份附件[，,] *(?:请)?逐份列出 *"),
     re.compile(_ZH_CITED_VALUE_LIST + r"[。.]?")),
    (re.compile(r"for each of these (two|three|four|five|six|seven|eight|[2-8]) attachments, "
                r"(?:please )?list the original values of ", re.ASCII | re.IGNORECASE),
     re.compile(r"[.]?")),
)


@dataclass(frozen=True, slots=True)
class MixedFieldValues:
    """Explicit original-value listing, distinct from comparison and model questions."""
    keys: tuple[str, ...]
    source_count: int

    @classmethod
    def parse(cls, instruction):
        from literal_fields import _quoted_fields, _source_count, _unsafe
        text = instruction.strip()
        if len(text) <= 1024:
            for question in _PER_FILE_VALUE_QUESTIONS:
                match = question.fullmatch(text)
                if match:
                    field = _natural_label(match["label"], frozenset())
                    return cls((field,), _source_count(match["count"]))
        for start, end in _SCOPE_FIRST_VALUE_LISTS:
            match = start.match(text)
            if match:
                if len(text) > 1024 or _unsafe(text):
                    raise ValueError("请逐份列出明确的原文字段。")
                keys = tuple(_quoted_fields(text[match.end():], end))
                return cls(keys, _source_count(match[1]))
        prefix = re.match(r"(?:请)?逐份列出这([一两二三四五六七八九十0-9]{1,4})份附件(?:[中里]的?|的) *(?:字段 *)?", text)
        # This narrow operation never takes over generic summarization or
        # the existing single-field location/comparison questions.
        if not prefix or not re.search(r"的(?:原文值|原始值)", text):
            return None
        try:
            if len(text) > 1024 or _unsafe(text):
                raise ValueError()
            count = _source_count(prefix[1])
            fields = tuple(_quoted_fields(text[prefix.end():], re.compile(_ZH_CITED_VALUE_LIST + r"[。？?]?")))
            if not 2 <= count <= 8 or not 1 <= len(fields) <= 8:
                raise ValueError()
            return cls(fields, count)
        except ValueError:
            raise ValueError("请明确列出 2–8 份附件、1–8 个不同原文字段，例如：逐份列出这三份附件中「设备型号」和「数量」的原文值。") from None


@dataclass(frozen=True, slots=True)
class MixedFieldInventory:
    """Explicit label-only discovery in newly selected local originals."""
    source_count: int
    common_only: bool = False
    exclusive_only: bool = False
    required_labels: tuple[str, ...] = ()
    within_file_duplicates: bool = False
    partial_only: bool = False

    @classmethod
    def parse(cls, instruction):
        from literal_fields import _source_count
        count = r"([一两二三四五六七八九十0-9]{1,4})"
        text = instruction.strip()
        # A checklist comes from the owner, not the union of observed labels:
        # required names may be missing in *every* original. Match all text.
        check = re.match(rf"这{count}份附件各缺哪些字段[？?] *(?:请)?按 *", text)
        ending = re.compile(r"核对[。.]?")
        if check is None:
            check = re.match(r"which required fields are missing from each of these "
                             r"(two|three|four|five|six|seven|eight|[2-8]) attachments\? check ",
                             text, re.I | re.ASCII)
            ending = re.compile(r"[.]?")
        if check:
            from literal_fields import _quoted_fields
            number = _source_count(check[1])
            if number > 8 or len(text) > 1024:
                raise ValueError("字段缺项核对限 2–8 份附件、1–8 个不同原文字段名。")
            return cls(number, required_labels=tuple(_quoted_fields(text[check.end():], ending)))
        # An intersection is not the existing union. Require an explicit
        # all-originals scope and consume the whole label-only request.
        common = re.fullmatch(rf"(?:请)?只列出这{count}份附件的共同字段名及出现位置[。.]?", text)
        if common is None:
            common = re.fullmatch(r"(?:please )?list only the field names shared by all "
                                  r"(two|three|four|five|six|seven|eight|[2-8]) attachments"
                                  r" and their locations[.]?", text, re.I | re.ASCII)
        exclusive = re.fullmatch(rf"(?:请)?只列出这{count}份附件中仅一份有的字段名及出现位置[。.]?", text)
        if exclusive is None:
            exclusive = re.fullmatch(
                r"(?:please )?list only the field names found in exactly one of these "
                r"(two|three|four|five|six|seven|eight|[2-8]) attachments and their locations[.]?",
                text, re.I | re.ASCII)
        # Schema differences are the complement of the all-slot intersection,
        # not just fields unique to one slot. Confirm the whole question: this
        # operation neither compares values nor infers required or blank fields.
        partial = re.fullmatch(
            rf"这{count}份附件[里中][，, ]*哪些字段(?:名)?不是每份都有[？?](?:分别缺在哪份[？?])?", text)
        if partial is None:
            partial = re.fullmatch(
                r"which fields are missing from some but not all of these "
                r"(two|three|four|five|six|seven|eight|[2-8]) attachments"
                r"\?(?: show which files lack each field\.)?", text, re.I | re.ASCII)
        repeated = re.fullmatch(rf"(?:请问[，,]?)?这{count}份附件中[，,]?每份有哪些重复出现的字段名[？?](?:请)?标出位置[。.]?", text)
        if repeated is None:
            repeated = re.fullmatch(
                r"which field names repeat within each of these "
                r"(two|three|four|five|six|seven|eight|[2-8]) attachments\? cite their locations[.]?",
                text, re.I | re.ASCII)
        match = common or exclusive or partial or repeated or re.fullmatch(rf"(?:请)?这{count}份附件(?:中|里)(?:都)?有哪些原文字段名[。？?]?", text)
        if match is None:
            match = re.fullmatch(rf"(?:请)?逐份列出这{count}份附件中(?:的)?(?:全部)?原文字段名(?:及出现位置)?[。？?]?", text)
        if match is None:
            return None
        number = _source_count(match[1])
        if not 2 <= number <= 8:
            raise ValueError("字段名清单须明确指定 2–8 份本机附件。")
        return cls(number, common_only=common is not None, exclusive_only=exclusive is not None,
                   within_file_duplicates=repeated is not None, partial_only=partial is not None)


class _Layout(ValueError):
    pass


class _NonText(_Layout):
    pass


_CELL_TYPES = frozenset(("text", "number", "boolean", "date"))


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


def _sheet_records(src):
    # Each emitted value and its original OOXML type were already checked
    # together by the bounded source reader. No second ZIP walk or guessed
    # type from the string representation. Every populated sheet must
    # identify the same A/B schema and all field names must be text.
    sheets = {}
    for unit in src.units:
        pos = unit.locator
        if type(pos) is not XlsxCell or unit.cell_type not in _CELL_TYPES:
            raise _Layout
        match = re.fullmatch(r"([AB])([1-9][0-9]{0,6})", pos.address)
        if not match:
            raise _Layout
        rows = sheets.setdefault(pos.sheet, {})
        row = rows.setdefault(int(match[2]), {})
        if match[1] in row:
            raise _Layout
        row[match[1]] = unit
    for sheet, rows in sheets.items():
        head = rows.get(1, {})
        a, b = head.get("A"), head.get("B")
        if (a is None or b is None or a.cell_type != "text" or b.cell_type != "text"
                or (a.literal, b.literal) not in (("字段", "值"), ("Field", "Value"))):
            raise _Layout
        for n, row in sorted(rows.items()):
            if n == 1:
                continue
            key = row.get("A")
            if (key is None or key.cell_type != "text" or not _KEY.fullmatch(key.literal)
                    or key.literal != key.literal.strip()):
                raise _Layout
            # The reader omits blank cells; a key with blank value is an
            # incomplete record, not evidence of a missing field.
            value = row.get("B")
            yield (key.literal, value.literal if value is not None else "",
                   XlsxCell(sheet, f"B{n}"), f"工作表 {_quote(sheet)}，字段 A{n} / 值 B{n}",
                   value.cell_type if value is not None else "text")


def _typed_label(kind, value):
    if kind == "boolean":
        # The reader admits exactly 0 or 1. It cannot mean a numeric amount.
        return "布尔值（1 = TRUE）" if value == "1" else "布尔值（0 = FALSE）"
    return {"text": "文本", "number": "数值（未格式化）", "date": "日期（未格式化）"}[kind]


def _scan_field(field, sources, *, allow_typed=False, locate_ambiguity=False, location_limit=None):
    issues, confirmed = [], []
    for src in sources:
        word_table = type(src.units[0].locator) is _WordTableCell
        tabular = word_table or src.format == "xlsx"
        records = (_sheet_records(src) if src.format == "xlsx" else
                   ((*record, "text") for record in (_word_rows(src) if word_table else _text_records(src))))
        hits = []
        try:
            for label, literal, locator, where, kind in records:
                if label != field and tabular and not literal:
                    raise _Layout  # unpaired table record; no partial lookup
                if label == field:
                    if kind != "text" and not allow_typed:
                        raise _NonText
                    value = _literal_value(literal, len(literal.encode()) <= 256, comparison=False)
                    # A sheet value has no field separator/padding. Never strip
                    # a meaningful leading/trailing space to manufacture agreement.
                    if value and (not value.isprintable() or tabular and value != literal):
                        value = None
                    hits.append((value, where, locator, kind))
        except _NonText:
            issues.append(("unsupported", _label(src) + "：目标字段值不是文本；跨格式核对不将数值、日期或布尔值当作文本。"))
            continue
        except _Layout:
            issues.append(("unsupported", _label(src) + "：格式不支持。"
                           + ("每张非空工作表须用 A/B 两列，字段名为文本，首行为「字段 / 值」或「Field / Value」。"
                              if src.format == "xlsx" else "每张 Word 表须为「字段 / 值」或「Field / Value」两列表。"
                              if word_table else "每个非空行或正文段落都须为「字段：值」。")))
            continue
        if not hits:
            issues.append(("missing", _label(src) + "：在受支持的字段记录中未找到这个完整字段名。"))
        elif len(hits) != 1:
            message = _label(src) + f"：字段出现 {len(hits)} 次，未选择其中一条。"
            if locate_ambiguity:
                # The ephemeral owner card is bounded even for many duplicates
                # in long sheet names. The full scan/count is never truncated.
                shown = hits if location_limit is None else hits[:location_limit]
                message += "位置：" + "；".join(where for _,where,_,_ in shown) + "。"
                if len(shown) < len(hits):
                    message += f"另有 {len(hits)-len(shown)} 处未列出。"
            issues.append(("ambiguous", message))
        elif hits[0][0] is None or _unresolved(hits[0][0]):
            value, where, _, _ = hits[0]
            reason = "原文是电子表格错误标记。" if value in _SHEET_ERROR_TOKENS else "值为空、占位或不符合文字限制。"
            issues.append(("incomplete", _label(src) + f" · {where}：{reason}"))
        else:
            value, where, locator, kind = hits[0]
            confirmed.append((value, _label(src) + " · " + where, (src.slot, locator), kind))
    return issues, confirmed


def check_mixed_field_inventory(request, originals, *, sealed_manifest):
    """Complete field-label coverage, not a value read, recommendation or grant."""
    if (type(request) is not MixedFieldInventory or type(request.source_count) is not int
            or type(request.common_only) is not bool or type(request.exclusive_only) is not bool
            or type(request.within_file_duplicates) is not bool or type(request.partial_only) is not bool
            or type(request.required_labels) is not tuple or len(request.required_labels) > 8
            or any(type(k) is not str or not _KEY.fullmatch(k) or k != k.strip() for k in request.required_labels)
            or len(set(request.required_labels)) != len(request.required_labels)
            or sum((request.common_only, request.exclusive_only, request.within_file_duplicates, request.partial_only,
                    bool(request.required_labels))) > 1
            or not 2 <= request.source_count <= 8):
        return FieldCheck("unavailable", "")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    if len(sources) != request.source_count:
        return FieldCheck("unavailable", "")
    if len({src.format for src in sources}) < 2:
        return FieldCheck("unsupported", "")
    groups, total = {}, 0
    for src in sources:
        word_table = type(src.units[0].locator) is _WordTableCell
        records = (_sheet_records(src) if src.format == "xlsx" else
                   ((*record, "text") for record in (_word_rows(src) if word_table else _text_records(src))))
        try:
            for label, _, location, where, _ in records:
                if type(location) is _WordTableCell:
                    # The reader's value locator is column two; the label
                    # itself is the already-checked first column of that pair.
                    where = f"正文第 {location.table} 张表，第 {location.row} 行，第 1 列"
                elif type(location) is XlsxCell:
                    where = f"工作表 {_quote(location.sheet)}，字段 A{location.address[1:]}"
                # No value, value type, or value visibility is projected.
                # Blank values may still have an exact physical field label.
                groups.setdefault(label, []).append((src.slot, where))
                total += 1
                if total > 96 or len(groups) > 32:
                    return FieldCheck("unsupported", "")  # never truncate a list presented as complete
        except _Layout:
            return FieldCheck("unsupported", "")  # no partial labels from another source
    if request.within_file_duplicates:
        # Each physical source has its own namespace: a key present just once
        # in every form is not a duplicate in any of those forms. Preserve every
        # label coordinate but do not project values or infer conflicting data.
        blocks = [f"逐份重复字段名核对 · {len(sources)} 份附件。",
                  "只列出同一份附件内出现至少两次的字段名和位置，不比较字段值。未调用模型。"]
        for src in sources:
            records = []
            for label, hits in groups.items():
                coords = [where for slot, where in hits if slot == src.slot]
                if len(coords) > 1:
                    records.append(f"「{label}」 · {len(coords)} 处：" + "；".join(coords))
            blocks.append("\n".join([_label(src), *(records or ["未发现重复字段名。"])]))
        text = "\n\n".join(blocks)
        return FieldCheck("field-inventory", text) if len(text.encode("utf-8")) <= 24000 else FieldCheck("unsupported", "")
    if request.required_labels:
        blocks = [f"必需字段缺项核对 · {len(sources)} 份附件 · {len(request.required_labels)} 个指定字段。",
                  "只核对字段名是否出现，不判断字段值是否填写或正确。未调用模型。"]
        for src in sources:
            found = {k: [where for slot, where in groups.get(k, ()) if slot == src.slot]
                     for k in request.required_labels}
            missing = [k for k, coords in found.items() if not coords]
            blocks.append("\n".join([_label(src), "缺少：" + ("、".join(f"「{k}」" for k in missing) or "无"),
                                     *(f"「{k}」：" + "；".join(coords) for k, coords in found.items() if coords)]))
        text = "\n\n".join(blocks)
        return FieldCheck("field-inventory", text) if len(text.encode("utf-8")) <= 24000 else FieldCheck("unsupported", "")
    common = sum(len({slot for slot, _ in hits}) == len(sources) for hits in groups.values())
    if request.common_only:
        # Verify the entire bounded batch before filtering display. A repeated
        # label within one file counts once toward cross-file coverage.
        groups = {k: hits for k, hits in groups.items()
                  if len({slot for slot, _ in hits}) == len(sources)}
        heading = (f"共同原文字段名清单 · {len(sources)} 份附件 · 共同字段 {common} 个 · "
                   f"共 {sum(len(hits) for hits in groups.values())} 处。")
    elif request.partial_only:
        groups = {k: hits for k, hits in groups.items() if len({slot for slot, _ in hits}) < len(sources)}
        heading = (f"原表字段差异 · {len(sources)} 份附件 · 部分附件有的字段 {len(groups)} 个 · "
                   f"共 {sum(len(hits) for hits in groups.values())} 处。")
    elif request.exclusive_only:
        # One ORIGINAL, not one occurrence and not merely fewer than all originals.
        groups = {k: hits for k, hits in groups.items() if len({slot for slot, _ in hits}) == 1}
        heading = (f"仅一份登记附件有的原文字段名 · {len(sources)} 份附件 · 独有字段 {len(groups)} 个 · "
                   f"共 {sum(len(hits) for hits in groups.values())} 处。")
    else:
        heading = f"原文字段名清单 · {len(sources)} 份附件 · 共同字段 {common} 个，部分原件字段 {len(groups)-common} 个 · 共 {total} 处。"
    report = [
        heading,
        "仅列字段名及出现位置；不显示字段值，不判断字段有值、内容一致或含义。平铺文本字段名忽略分隔边界空格，按登记槽位核对。未调用模型。",
    ]
    if len({src.sha256 for src in sources}) != len(sources):
        report.append("有附件内容完全相同；出现次数按所登记的附件槽位，不代表不同原件。")
    for label, hits in sorted(groups.items(), key=lambda pair: (-len({slot for slot, _ in pair[1]}), pair[0])):
        present = {slot for slot, _ in hits}
        report.append("\n".join([
            f"「{label}」 · {len(present)}/{len(sources)} 份附件 · {len(hits)} 处",
            *(_label(sources[slot - 1]) + " · " + where for slot, where in hits),
            *(["未出现：" + "；".join(_label(src) for src in sources if src.slot not in present)]
              if len(present) != len(sources) else []),
        ]))
    text = "\n\n".join(report)
    if len(text.encode("utf-8")) > 24000:
        return FieldCheck("unsupported", "")
    return FieldCheck("field-inventory", text)


def check_field_locations(field, originals, *, sealed_manifest):
    """List exact occurrences throughout a fully validated mixed batch.

    Unlike a comparison, multiple identical labels are the requested result.
    Never expose target or unrelated values, and never claim any is correct.
    """
    if type(field) is not str or not _KEY.fullmatch(field) or field != field.strip():
        return FieldCheck("unavailable", "请指定一个完整的原文字段名。")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    report = []
    for src in sources:
        word_table = type(src.units[0].locator) is _WordTableCell
        tabular = word_table or src.format == "xlsx"
        records = (_sheet_records(src) if src.format == "xlsx" else
                   ((*record, "text") for record in (_word_rows(src) if word_table else _text_records(src))))
        matches = []
        try:
            for label, literal, _, where, kind in records:
                if label != field and tabular and not literal:
                    raise _Layout
                if label == field:
                    # Keep the existing cross-format text-only boundary.
                    # An empty target can still occupy an exact field slot.
                    if kind != "text":
                        raise _NonText
                    matches.append(where)
        except _Layout:
            return FieldCheck("unsupported", "")
        report.append(f"{_label(src)}：{len(matches)} 处")
        report.extend(f"  · {where}" for where in matches)
    return FieldCheck("locations", "\n".join([
        f"字段「{field}」的完整字段名出现位置（逐份核对 {len(sources)} 份原件）。",
        *report,
        "仅列出完全匹配的字段名位置，不显示字段值、不判断一致性或实际情况。未调用模型。",
    ]))


def verify_typed_field_selection(field, sources, value, positions):
    """Use only the caller's full, independently repacked batch after consent.

    A matching value in a different cell/paragraph is not evidence, even
    where the selected field happens to contain that same value elsewhere.
    Never substitute the offline result for an incomplete model selection.
    """
    # Model claims carry no typed value contract. Only the original text
    # target can cross this gate; typed comparisons are offline-only.
    issues, confirmed = _scan_field(field, sources)
    if (issues or not confirmed or any(v != value for v, _, _, _ in confirmed)
            or positions != {key for _, _, key, _ in confirmed}):
        return None
    return (f"逐份核对了 {len(confirmed)} 份原件的字段「{field}」。"
            f"原文记录的值为「{confirmed[0][0]}」。仅核对该完整字段，不判断记录是否属实。\n"
            + "\n".join(where for _, where, _, _ in confirmed))


def check_typed_field(field, originals, *, sealed_manifest, diagnostic_locations=False):
    """Return a bounded plain-text owner card. Caller must not share it onwards.

    Only a fresh, explicitly requested local inspection opts into richer
    locations. Leave the persistent task result/receipt byte-compatible.
    """
    if type(field) is not str or not _KEY.fullmatch(field) or field != field.strip():
        return FieldCheck("unavailable", "请指定一个完整的原文字段名，不使用模糊匹配。")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        if e.reason in ("changed_original", "invalid_original", "incomplete_batch"):
            return FieldCheck("unavailable", "附件与原登记清单不匹配，未生成字段核对结果。")
        prefix = f"附件 {e.slot}" if type(e.slot) is int else "这批附件"
        return FieldCheck("unsupported", prefix + " 无法完整读取为受支持的可见原文，未给出部分结果。")

    workbooks_only = all(src.format == "xlsx" for src in sources)
    issues, confirmed = _scan_field(field, sources, allow_typed=workbooks_only)
    diagnostics = None
    if diagnostic_locations and issues and all(kind != "unsupported" for kind, _ in issues):
        # Every source was parsed completely. Locate the exact field in all
        # slots, but never reveal even one value when the overall proof fails.
        # This second scan is over the same immutable, bounded parsed units.
        diagnostics = []
        for source in sources:
            problems, entries = _scan_field(field, (source,), allow_typed=workbooks_only,
                                           locate_ambiguity=True, location_limit=4)
            if problems:
                diagnostics.extend(message for _, message in problems)
            else:
                entry, = entries
                diagnostics.append(entry[1] + "：已定位唯一记录，整批证据不全，不显示值。")
    return _field_card(field, sources, issues, confirmed, diagnostics=diagnostics)


def _verified_numeric_word_rows(confirmed):
    # Used only after all-source numeric validation has succeeded. The
    # selected slot's exact row/columns come from the immutable parsed
    # original, not from the displayed answer or filename.
    return tuple((slot, loc.table, loc.row, value)
                 for value, _, (slot, loc), kind in confirmed
                 if type(loc) is _WordTableCell and kind == "text" and loc.column == 2 and loc.row >= 2)


def _verified_numeric_xlsx_cells(confirmed):
    # The worksheet name, physical value address and exact original constant
    # are available only after all numeric values passed the same batch check.
    return tuple((slot, loc.sheet, loc.address, value)
                 for value, _, (slot, loc), kind in confirmed
                 if type(loc) is XlsxCell and kind in ("number", "text"))


def _unit_location(where, prefix, suffix):
    # Use only markers already accepted by the operation's grammar; do not
    # quote an original number, infer a currency, or choose a "correct" unit.
    label = f"单位前缀 {prefix}" if prefix else f"单位后缀 {suffix}" if suffix else "未标注单位"
    return f"{where}：{label}。"


def _duplicate_original_groups(sources):
    # Only call after packing against the sealed manifest. Slots identify
    # the owner's uploads even when filenames and field literals coincide.
    # Preserve manifest order, including third and later copies.
    by_digest = {}
    for source in sources:
        by_digest.setdefault(source.sha256, []).append(source.slot)
    return ["重复原件：" + "、".join(f"附件 {slot}" for slot in slots)
            + f"（SHA-256：{digest}）。"
            for digest, slots in by_digest.items() if len(slots) > 1]


def check_mixed_count(request, originals, *, sealed_manifest):
    """Sum only explicitly requested counts; never coerce an Office cell or partial batch."""
    from attachment_numeric_comparison import CountTotal, _COUNT, _COUNT_FIELDS, _count_unit_conflict

    if type(request) is not CountTotal or request.field.casefold() not in _COUNT_FIELDS:
        return FieldCheck("unavailable", "")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    if len({s.format for s in sources}) < 2 or request.source_count not in (None, len(sources)):
        return FieldCheck("unavailable", "")

    issues, confirmed = _scan_field(request.field, sources, allow_typed=True, locate_ambiguity=True, location_limit=4)
    if any(kind == "unsupported" for kind, _ in issues):
        return FieldCheck("unsupported", "")
    problems = [message for _, message in issues]
    if duplicate_groups := _duplicate_original_groups(sources):
        problems.extend(["有原件内容完全相同，请核对是否重复提交。", *duplicate_groups])
    counts = []
    for value, where, _, kind in confirmed:
        # A stored number is inspected as its exact XML literal, not as its
        # display formatting, a float, an integer conversion, or a boolean.
        matched = _COUNT.fullmatch(value) if kind == "text" or (kind == "number" and value.isascii() and value.isdigit()) else None
        if matched is None:
            problems.append(where + "：不是支持的非负整数计数。")
        else:
            if conflict := _count_unit_conflict(request.field, matched["unit"]):
                problems.append(where + "：" + conflict)
            counts.append((int(matched["count"].replace(",", "")), matched["unit"], where, value))
    if len({unit for _, unit, _, _ in counts}) > 1:
        problems.append("单位不一致；不换算，也不补全未标注的单位。")
        problems.extend(_unit_location(where, None, unit) for _, unit, where, _ in counts)
    if problems:
        return FieldCheck("count-total", "\n".join(["未合计：整批原件不满足条件，不显示部分值或小计。",
                                                   *problems, "未调用模型。"]))
    unit = counts[0][1]
    amount = f"{sum(n for n, _, _, _ in counts):,}" + (f" {unit}" if unit else "（原文均未标单位）")
    return FieldCheck("count-total", "\n".join([
        f"「{request.field}」合计：{amount}。已核对 {len(sources)} 份原件，每份计一次。",
        *(f"{where}：「{request.field}」 = {_quote(value)}" for _, _, where, value in counts),
        "只合计原文数字，不判断不同原件是否涵盖同一批对象。未调用模型。",
    ]), _verified_numeric_word_rows(confirmed), _verified_numeric_xlsx_cells(confirmed))


def check_mixed_numeric(request, originals, *, sealed_manifest):
    """Rank raw decimal field values, not guessed currencies or economic suitability."""
    from attachment_numeric_comparison import NumericComparison, _unit_key, _DURATION_RULE

    if type(request) is not NumericComparison or type(request.highest) is not bool:
        return FieldCheck("unavailable", "")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    if len({s.format for s in sources}) < 2 or request.source_count not in (None, len(sources)):
        return FieldCheck("unavailable", "")
    issues, confirmed = _scan_field(request.field, sources, allow_typed=True,
                                    locate_ambiguity=True, location_limit=4)
    if any(kind == "unsupported" for kind, _ in issues):
        return FieldCheck("unsupported", "")
    problems = [message for _, message in issues]
    if duplicate_groups := _duplicate_original_groups(sources):
        problems.extend(["有原件内容完全相同，请核对是否重复提交。", *duplicate_groups])
    records = []
    for value, where, (slot, _), kind in confirmed:
        # The numeric cell must itself have a plain signed decimal literal.
        # Never infer its units from a style, a neighbouring field or a date.
        parsed = (request.quantity(value) if kind == "text" or
                  kind == "number" and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value) else None)
        if parsed is None:
            problems.append(where + "：" + request.invalid_quantity())
            continue
        number, units = parsed
        # Identical dollar/yen symbols may represent different currencies.
        if units[0] in ("$", "¥", "￥"):
            problems.append(where + "：币种标记有歧义，请先明确原文币种。")
            continue
        if reason := request.dimension_problem(number, units):
            problems.append(where + "：" + reason)
        records.append((number, units, where, value, slot))
    if len({_unit_key(units) for _, units, _, _, _ in records}) > 1:
        problems.append("单位不一致；不换算，也不补全未标注的单位或币种。")
        problems.extend(_unit_location(where, *units) for _, units, where, _, _ in records)
    if problems:
        return FieldCheck("numeric-compare", "\n".join(["未比较数值：整批原件不满足条件，不显示部分值或排名。",
                                                        *problems, "未调用模型。"]))
    records.sort(key=lambda record: record[0], reverse=request.highest)
    winners = [r for r in records if r[0] == records[0][0]]
    edge = request.edge_label()
    noun = "时长" if request.duration else "数值"
    tie = f"（并列 {len(winners)} 份）" if len(winners) > 1 else ""
    best = "；".join(_label(sources[slot - 1]) for _, _, _, _, slot in winners)
    order = request.order_label()
    scope = "全部原文均未标注单位。" if records[0][1] == (None, None) else ""
    return FieldCheck("numeric-compare", "\n".join([
        f"「{request.field}」{edge}原文{noun}{tie}：{best}。",
        f"已核对 {len(sources)} 份原件，按{order}列出原文。{scope}",
        *(f"{where}：「{request.field}」 = {_quote(value)}" for _, _, where, value, _ in records),
        _DURATION_RULE if request.duration else
        "仅比较原文数字及相同单位记号，不确认实际币种、报价口径或税费，不判断哪份有效或更值得选。未调用模型。",
    ]), _verified_numeric_word_rows(confirmed), _verified_numeric_xlsx_cells(confirmed))


def check_mixed_field_values(request, originals, *, sealed_manifest):
    """One explicit raw-value list, with independent all-slot proof per requested field."""
    if (type(request) is not MixedFieldValues or type(request.source_count) is not int or not 2 <= request.source_count <= 8
            or type(request.keys) is not tuple or not 1 <= len(request.keys) <= 8
            or any(type(k) is not str or not _KEY.fullmatch(k) or k != k.strip() for k in request.keys)
            or len(set(request.keys)) != len(request.keys)):
        return FieldCheck("unavailable", "")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    if request.source_count != len(sources):
        return FieldCheck("unavailable", "")
    if len({src.format for src in sources}) < 2:
        return FieldCheck("unsupported", "")
    if duplicate_groups := _duplicate_original_groups(sources):
        return FieldCheck("field-values", "\n".join([
            f"未完成字段请求 · 完整字段 0/{len(request.keys)}。有原件内容完全相同，请核对是否重复提交；未显示任何原值。未调用模型。",
            *duplicate_groups]))
    sections, complete, field_cells, field_word_rows = [], 0, [], []
    for index, field in enumerate(request.keys, 1):
        issues, confirmed = _scan_field(field, sources, allow_typed=True,
                                        locate_ambiguity=True, location_limit=4)
        if any(kind == "unsupported" for kind, _ in issues):
            # Structural ambiguity anywhere invalidates the entire report,
            # even a previously found field from the same originals.
            return FieldCheck("unsupported", "")
        if issues:
            # Values from other slots are never leaked for an incomplete
            # field. Only verified positions and missing/duplicate diagnostics.
            body = ["未完成：该字段证据不全，不显示任何部分值。", *(msg for _, msg in issues)]
            body.extend(where + "：已定位唯一记录，本字段证据不全，不显示值。"
                        for _, where, _, _ in confirmed)
        else:
            complete += 1
            # Only values from a complete, independently checked field can
            # witness a later explicit cell choice; never a partial field.
            field_cells.extend((field, slot, loc.sheet, loc.address, kind, value)
                               for value, _, (slot, loc), kind in confirmed
                               if type(loc) is XlsxCell)
            field_word_rows.extend((field, slot, loc.table, loc.row, value)
                                   for value, _, (slot, loc), kind in confirmed
                                   if type(loc) is _WordTableCell and kind == "text"
                                   and loc.column == 2 and loc.row >= 2)
            body = [f"已核对 {len(confirmed)} / {len(sources)} 份原件的原文值。",
                    *(f"{where}：{_quote(value)}〔原文类型：{_typed_label(kind, value)}〕"
                      for value, where, _, kind in confirmed)]
        sections.append(f"字段 {index} · 「{field}」\n" + "\n".join(body))
    status = ("全部字段已核对" if complete == len(request.keys) else "部分核对（未完成全部字段请求）"
              if complete else "未完成任何字段")
    head = (f"{len(sources)} 份附件 · {status} · 完整字段 {complete}/{len(request.keys)}。\n"
            "仅逐份列出原文字面及原始类型（平铺文本字段两端空格视为分隔填充）；不判断同值、单位、口径或实际情况；未调用模型。")
    return FieldCheck("field-values", "\n\n".join([head, *sections]), field_cells=tuple(field_cells),
                      field_word_rows=tuple(field_word_rows))


def check_typed_fields(fields, originals, *, sealed_manifest):
    """One ordered report for 2–8 exact fields across the same mixed batch.

    Pack and validate the entire original set once. An incomplete field never
    exposes any partial values; independent fully verified fields can still
    be compared. No unsupported file layout or typed value is reinterpreted.
    """
    if (type(fields) is not tuple or not 2 <= len(fields) <= 8
            or any(type(field) is not str or not _KEY.fullmatch(field)
                   or field != field.strip() for field in fields)
            or len(set(fields)) != len(fields)):
        return FieldCheck("unavailable", "")
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError as e:
        return FieldCheck("unavailable" if e.reason in
                          ("changed_original", "invalid_original", "incomplete_batch") else "unsupported", "")
    if len({src.format for src in sources}) < 2:
        return FieldCheck("unsupported", "")
    sections = [f"{len(sources)} 份原件 · {len(fields)} 个原文字段逐份对照 · 未调用模型"]
    for index, field in enumerate(fields, 1):
        by_slot = []
        confirmed = []
        complete = True
        for src in sources:
            issues, entries = _scan_field(field, (src,), locate_ambiguity=True)
            if issues:
                if any(kind == "unsupported" for kind,_ in issues):
                    return FieldCheck("unsupported", "")
                complete = False
                by_slot.extend(message for _,message in issues)
            else:
                # This source has exactly one supported nonempty literal at
                # its verified location, independent of other field results.
                entry, = entries
                confirmed.append(entry)
                by_slot.append(entry[1] + "：唯一符合字段格式的记录已定位；本字段证据不全，不显示部分值。")
        if complete:
            card = _field_card(field, sources, [], confirmed)
            body = card.owner_text
        else:
            body = "证据不全，无法判定一致或冲突，不显示该字段的部分值。\n" + "\n".join(by_slot)
        sections.append(f"字段 {index} · 「{field}」\n" + body)
    return FieldCheck("multi-fields", "\n\n".join(sections))


def _field_card(field, sources, issues, confirmed, *, diagnostics=None):
    """Single renderer for the ordinary result and fresh evidence reopening."""
    if issues:
        # Private values from other originals cannot appear beside an incomplete
        # batch. Keep all missing/ambiguous slots actionable without ranking them.
        kinds = {k for k,_ in issues}
        lines = diagnostics if diagnostics is not None else [s for _,s in issues]
        return FieldCheck(next(iter(kinds)) if len(kinds) == 1 else "incomplete",
                          "未完成整批字段核对，不显示部分值。\n" + "\n".join(lines))
    # Compare raw typed tokens only within the workbook-only owner action.
    # 1, 1.0 and a boolean encoded as 1 are not the same raw typed record.
    if any(kind != "text" for _, _, _, kind in confirmed):
        consistent = len({(kind, value) for value, _, _, kind in confirmed}) == 1
        head = (f"已逐份核对字段「{field}」：{len(sources)} 份原件的原始类型与字面值一致。"
                if consistent else f"字段「{field}」的原始类型或字面值不同，未选择其中任何一份作为答案。")
        rows = [f"{loc}：{_quote(val)}〔原始单元格类型：{_typed_label(kind, val)}〕"
                for val, loc, _, kind in confirmed]
        return FieldCheck("agreement" if consistent else "different", "\n".join([
            head, *rows,
            "仅比较原始单元格类型与字面值，不判断数值等价，不转换单位或格式，不判断实际情况。未调用模型。",
        ]))
    values = {v for v,_,_,_ in confirmed}
    if len(values) == 1:
        status = "agreement"
        head = f"已逐份核对字段「{field}」：{len(sources)} 份原件均记录为 {_quote(confirmed[0][0])}。"
    else:
        status = "different"
        head = f"字段「{field}」记录的值不同，未选择其中任何一份作为答案。"
    rows = [f"{loc}：{_quote(val)}" for val, loc,_,_ in confirmed]
    return FieldCheck(status, "\n".join([head, *rows, "仅比较所选原件中这个完整字段的字面值，不判断实际情况。未调用模型。"]))



def verified_word_table_field(field, originals, *, sealed_manifest, attachment):
    """Fresh exact result + one physical Word-table value (not an authorization).

    No partial result, no header/unrelated row, no selection by matching value.
    Use the entire original mixed batch and the exact one-based attachment
    slot, not caller-provided table/row coordinates or stored answer prose.
    A source may reopen only if this complete decision agrees with its
    separately verified saved deterministic result.
    """
    if (type(field) is not str or not _KEY.fullmatch(field) or field != field.strip()
            or type(attachment) is not int or not 1 <= attachment <= 8):
        return None
    try:
        sources = _pack(originals, sealed_manifest, _field_units, txt_reader=_field_text_units)
    except TypedSourceError:
        return None
    if (attachment > len(sources) or not field_table_batch(tuple(src.name for src in sources))
            or sources[attachment - 1].format != "docx"):
        return None
    issues, confirmed = _scan_field(field, sources)
    if issues or len(confirmed) != len(sources):
        return None
    value, _, (slot, locator), kind = confirmed[attachment - 1]
    if (slot != attachment or type(locator) is not _WordTableCell
            or kind != "text" or locator.column != 2 or locator.row < 2):
        return None
    return _field_card(field, sources, issues, confirmed), locator.table, locator.row, value
