"""Read bounded, flat OOXML workbook originals without Office or dependencies.

This intentionally does not render Excel: it returns logical text and raw typed
tokens, omits blank/formula/error cells and identifies non-anchor merged cells.
No external resources, calculated results, hidden sheets/rows/columns, or
unrecognized package parts are used. Formatting, including number/date
formats and font color, is never interpreted. No path or network is opened.
"""
from binascii import crc32
from datetime import date, datetime
from io import BytesIO
import re
from stat import S_IFMT, S_IFREG
from struct import Struct, error as StructError
import unicodedata
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib


MAX_XLSX_BYTES = 256 * 1024
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_EXPANDED_BYTES = 8 * 1024 * 1024
MAX_PARTS = 64
MAX_SHEETS = 16
MAX_CELLS = 32768
MAX_CELL_BYTES = 2048
MAX_VALUE_BYTES = 4 * 1024 * 1024
MAX_PART_NODES = 130000
MAX_XML_DEPTH = 32

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_P = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_C = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_OFFICE_TYPES = _R[1:-1] + "/"
_PACKAGE_TYPES = _P[1:-1] + "/"
_APP = "application/vnd.openxmlformats-officedocument."
_SHEET_TYPE = _APP + "spreadsheetml."
_ROOT_TYPES = {
    _OFFICE_TYPES + "officeDocument": "workbook",
    _OFFICE_TYPES + "extended-properties": "app",
    _PACKAGE_TYPES + "metadata/core-properties": "core",
}
_BOOK_TYPES = {_OFFICE_TYPES + kind: kind for kind in
               ("worksheet", "styles", "theme", "sharedStrings", "calcChain")}
_AUX = {
    "core": ("application/vnd.openxmlformats-package.core-properties+xml",
             "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties"),
    "app": (_APP + "extended-properties+xml",
            "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Properties"),
    "theme": (_APP + "theme+xml", "{http://schemas.openxmlformats.org/drawingml/2006/main}theme"),
    **{kind: (_SHEET_TYPE + kind + "+xml", _M + root)
       for kind, root in (("styles", "styleSheet"), ("calcChain", "calcChain"),
                          ("sharedStrings", "sst"), ("worksheet", "worksheet"))},
    "workbook": (_SHEET_TYPE + "sheet.main+xml", _M + "workbook"),
}
_RELS_TYPE = "application/vnd.openxmlformats-package.relationships+xml"
_NAME = re.compile(r"[A-Za-z0-9_.\[\]/-]{1,160}")
_REL_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_UINT = re.compile(r"0|[1-9][0-9]{0,9}")
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                   r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?")
_ENC = re.compile(r"""^<\?xml\b[^?]*?\bencoding\s*=\s*(['"])([^'"]+)\1""")
_OOXML_ESCAPE = re.compile(r"_x[0-9a-fA-F]{4}_", re.ASCII)
_EOCD = Struct("<4s4H2IH")
_LOCAL = Struct("<4s5H3I2H")
_DESCRIPTOR = Struct("<3I")


class XlsxError(ValueError):
    """The original is not within the supported read-only workbook subset."""


class Workbook(dict):
    """Visible sheet -> (A1 -> literal cell value); unavailable states are separate."""

    def __init__(self):
        super().__init__()
        # Keep original logical types beside (not in place of) literal strings.
        # Numeric 1, textual '1', and the boolean true encoding 1 must not
        # be represented as the same typed cell.
        self.cell_types: dict[str, dict[str, str]] = {}
        self.formula_cells: dict[str, frozenset[str]] = {}
        self.error_cells: dict[str, frozenset[str]] = {}
        self.merged_cells: dict[str, frozenset[str]] = {}


def _fail(message):
    raise XlsxError(message)


def _part(name):
    if (not _NAME.fullmatch(name) or
            any(segment in {"", ".", ".."} for segment in name.split("/"))):
        _fail("工作簿含不安全的包路径。")
    return name


def _end_record(data):
    # Enforce one conventional, single-volume ZIP with no preamble or trailing
    # data. Comments and ZIP64 are unnecessary given the compressed size limit.
    mark, disk, central_disk, disk_count, count, size, offset, comment = _EOCD.unpack_from(
        data, len(data) - _EOCD.size)
    if (mark != b"PK\x05\x06" or disk or central_disk or comment or disk_count != count
            or not 1 <= count <= MAX_PARTS or offset + size != len(data) - _EOCD.size):
        _fail("工作簿的 ZIP 目录无效或超过限制。")
    return count, offset


def _unpack(data):
    if (type(data) is not bytes or not _LOCAL.size + _EOCD.size <= len(data) <= MAX_XLSX_BYTES
            or not data.startswith(b"PK\x03\x04")):
        _fail("需提供不超过 256 KiB 的有效 XLSX 原件。")
    count, central = _end_record(data)
    with ZipFile(BytesIO(data), "r") as package:
        entries = sorted(package.infolist(), key=lambda item: item.header_offset)
        if count != len(entries) or package.start_dir != central:
            _fail("工作簿的 ZIP 目录不一致。")
        out, names, used, offset = {}, set(), 0, 0
        for i, info in enumerate(entries):
            name = _part(info.orig_filename)
            if (name != info.filename or name.casefold() in names or info.header_offset != offset
                    or info.flag_bits & ~0x80e or S_IFMT(info.external_attr >> 16) not in (0, S_IFREG)
                    or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                _fail("工作簿含重复、不受支持或加密的 ZIP 项。")
            names.add(name.casefold())
            max_read = min(MAX_XML_BYTES, MAX_EXPANDED_BYTES - used)
            if not 0 < info.file_size <= max_read:
                _fail("工作簿解包后超出限制。")
            (sig, _version, flags, method, _time, _day, check, compressed_size, raw_size,
             filename_size, extra_size) = _LOCAL.unpack_from(data, offset)
            begin = offset + _LOCAL.size
            start = begin + filename_size + extra_size
            end = start + info.compress_size
            next_offset = entries[i + 1].header_offset if i + 1 < len(entries) else central
            sizes = (info.CRC, info.compress_size, info.file_size)
            if (sig != b"PK\x03\x04" or flags != info.flag_bits or method != info.compress_type
                    or not begin < start <= end <= next_offset <= central
                    or data[begin:begin + filename_size] != name.encode("ascii")):
                _fail("工作簿的 ZIP 项边界无效。")
            if flags & 8:
                descriptor = data[end:next_offset]
                if len(descriptor) == 16 and descriptor.startswith(b"PK\x07\x08"):
                    descriptor = descriptor[4:]
                if _DESCRIPTOR.unpack(descriptor) != sizes:
                    _fail("工作簿的 ZIP 项长度不一致。")
                if any(a not in (0, b) for a, b in zip((check, compressed_size, raw_size), sizes)):
                    _fail("工作簿的 ZIP 项长度不一致。")
            elif (check, compressed_size, raw_size) != sizes or end != next_offset:
                _fail("工作簿的 ZIP 项长度不一致。")
            encoded = data[start:end]
            if method == ZIP_DEFLATED:
                decoder = zlib.decompressobj(-15)
                # Never let forged file_size truncate a prefix or authorize a
                # larger expansion than the remaining real byte budget.
                raw = decoder.decompress(encoded, max_read + 1)
                if (len(raw) > max_read or not decoder.eof or decoder.unused_data
                        or decoder.unconsumed_tail):
                    _fail("工作簿解包后超出限制或压缩内容无效。")
            else:
                raw = encoded
            if len(raw) != info.file_size or crc32(raw) != info.CRC:
                _fail("工作簿的 ZIP 原文校验未通过。")
            used += len(raw)
            offset = next_offset
            out[name] = raw
        return out


def _xml(data):
    text = data.decode("utf-8-sig")
    enc = _ENC.match(text)
    if (enc and enc[2].lower() not in {"utf-8", "utf8"} or "\x00" in text
            or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I)):
        _fail("工作簿含非 UTF-8 XML 或不受支持的 XML 声明。")
    # Limit node count and nesting before accepting a document. This parser
    # never delegates to a resolver, stylesheet engine, or document runner.
    depth = count = 0
    parser = ET.iterparse(BytesIO(data), ("start", "end"))
    for event, _element in parser:
        if event == "start":
            depth += 1
            count += 1
            if depth > MAX_XML_DEPTH or count > MAX_PART_NODES:
                _fail("工作簿的 XML 层级或节点数超过限制。")
        else:
            depth -= 1
    return parser.root


def _types(root):
    if root.tag != _C + "Types":
        _fail("工作簿缺少有效的内容类型。")
    defaults, overrides = {}, {}
    for child in root:
        if child.tag == _C + "Default" and child.attrib.keys() == {"Extension", "ContentType"}:
            key, mapping = child.attrib["Extension"], defaults
            if key not in {"xml", "rels"}:
                _fail("工作簿含不受支持的内容类型。")
        elif (child.tag == _C + "Override" and child.attrib.keys() == {"PartName", "ContentType"}
              and child.attrib["PartName"].startswith("/")):
            key, mapping = _part(child.attrib["PartName"][1:]), overrides
        else:
            _fail("工作簿的内容类型声明无效。")
        if key in mapping or len(child) or (child.text or "").strip():
            _fail("工作簿的内容类型声明重复或无效。")
        mime = child.attrib["ContentType"]
        if mime not in {x[0] for x in _AUX.values()} | {_RELS_TYPE, "application/xml", "text/xml"}:
            _fail("工作簿含不受支持的内容类型。")
        mapping[key] = mime
    return defaults, overrides


def _relationships(root, allowed, *, base=""):
    if root.tag != _P + "Relationships" or root.attrib:
        _fail("工作簿的关系清单无效。")
    out = {}
    for rel in root:
        if (rel.tag != _P + "Relationship" or len(rel) or (rel.text or "").strip()
                or not {"Id", "Type", "Target"} <= rel.attrib.keys() <= {"Id", "Type", "Target", "TargetMode"}
                or rel.attrib.get("TargetMode", "Internal") != "Internal"):
            _fail("工作簿含外部或无效的部件关系。")
        ident, typ, target = (rel.get(key) for key in ("Id", "Type", "Target"))
        if not _REL_ID.fullmatch(ident) or ident in out or typ not in allowed:
            _fail("工作簿含重复或不受支持的部件关系。")
        name = _part(target[1:] if target.startswith("/") else base + target)
        out[ident] = allowed[typ], name
    return out


def _rels_name(book):
    base, sep, name = book.rpartition("/")
    return base + sep + "_rels/" + name + ".rels"


def _children(root, allowed, *, repeats=()):
    tags = {}
    for child in root:
        if not child.tag.startswith(_M):
            _fail("工作簿含不受支持的 XML 元素。")
        name = child.tag[len(_M):]
        if name not in allowed or name in tags and name not in repeats:
            _fail("工作簿含不受支持或重复的 XML 元素。")
        tags.setdefault(name, []).append(child)
        if (child.tail or "").strip():
            _fail("工作簿含不受支持的 XML 内容。")
    if (root.text or "").strip():
        _fail("工作簿含不受支持的 XML 内容。")
    return tags


def _literal(text):
    if (_OOXML_ESCAPE.search(text) or len(text.encode("utf-8")) > MAX_CELL_BYTES
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text)):
        _fail("工作簿含不受支持、不可见或过长的单元格文本。")
    return text


def _leaf(element):
    if len(element):
        _fail("工作簿含不受支持的单元格、文本或关系。")
    return element.text or ""


def _rich(root):
    tags = _children(root, {"t", "r"}, repeats={"r"})
    if tags.keys() == {"t"}:
        return _literal(_leaf(tags["t"][0]))
    if tags.keys() == {"r"}:
        runs = []
        for run in tags["r"]:
            children = _children(run, {"rPr", "t"})
            if "t" not in children:
                _fail("工作簿含不受支持的富文本。")
            runs.append(_leaf(children["t"][0]))
        return _literal("".join(runs))
    if tags:
        _fail("工作簿含不受支持的富文本。")
    return ""


def _shared(root):
    tags = _children(root, {"si"}, repeats={"si"})
    rows = tags.get("si", [])
    if len(rows) > MAX_CELLS:
        _fail("工作簿的共享字符串过多。")
    return tuple(_rich(child) for child in rows)


def _number(value, limit):
    if value is None or not _UINT.fullmatch(value) or not 1 <= int(value) <= limit:
        _fail("工作簿含无效的数字坐标。")
    return int(value)


def _coord(ref):
    if ref is None or (m := _CELL.fullmatch(ref)) is None:
        _fail("工作簿含无效的单元格坐标。")
    col = 0
    for c in m[1]:
        col = col * 26 + ord(c) - 64
    if col > 16384 or int(m[2]) > 1048576:
        _fail("工作簿的单元格坐标超出限制。")
    return col, int(m[2])


def _ref(col, row):
    letters = ""
    while col:
        col, digit = divmod(col - 1, 26)
        letters = chr(digit + 65) + letters
    return f"{letters}{row}"


def _hidden(node, key="hidden"):
    value = node.get(key, "0")
    if value not in {"true", "false", "1", "0"}:
        _fail("工作簿含无效的隐藏状态。")
    return value in {"true", "1"}


def _zero_size(value):
    if value is None:
        return False
    if len(value) > 32 or not re.fullmatch(r"[0-9]+(?:\.[0-9]*)?", value):
        _fail("工作簿含无效的行列大小。")
    return float(value) == 0


def _merges(node, budget):
    occupied, aliases = set(), set()
    for item in _children(node, {"mergeCell"}, repeats={"mergeCell"}).get("mergeCell", []):
        if item.attrib.keys() != {"ref"} or _leaf(item).strip():
            _fail("工作簿含无效的合并区域。")
        refs = item.attrib["ref"].split(":")
        if len(refs) != 2:
            _fail("工作簿含无效的合并区域。")
        (x1, y1), (x2, y2) = map(_coord, refs)
        if (x1 > x2 or y1 > y2 or x1 == x2 and y1 == y2
                or (x2 - x1 + 1) * (y2 - y1 + 1) > budget[2]):
            _fail("工作簿的合并区域无效或超出限制。")
        budget[2] -= (x2 - x1 + 1) * (y2 - y1 + 1)
        for y in range(y1, y2 + 1):
            for x in range(x1, x2 + 1):
                point = _ref(x, y)
                if point in occupied:
                    _fail("工作簿含重叠的合并区域。")
                occupied.add(point)
                if (x, y) != (x1, y1):
                    aliases.add(point)
    return frozenset(aliases)


def _cell(node, shared):
    kind = node.get("t", "n")
    if node.attrib.keys() - {"r", "s", "t"} or kind not in {"n", "s", "inlineStr", "b", "d", "str", "e"}:
        _fail("工作簿含不受支持的单元格类型。")
    tags = _children(node, {"f", "v", "is"})
    if "f" in tags:
        formula = tags["f"][0]
        if ("is" in tags or formula.attrib not in ({}, {"t": "normal"})
                or not _leaf(formula).strip()):
            _fail("工作簿含不受支持的共享、跨格或其他公式。")
        if "v" in tags:
            _leaf(tags["v"][0])  # XML structure only, never interpret formula caches
        return "formula", ""
    if kind == "inlineStr":
        if "v" in tags:
            _fail("工作簿含不一致的文本单元格。")
        return "value", _rich(tags["is"][0]) if "is" in tags else ""
    if "is" in tags:
        _fail("工作簿含不一致的文本单元格。")
    value = _leaf(tags["v"][0]) if "v" in tags else ""
    if not value:
        if kind in {"s", "e", "str"}:
            _fail("工作簿缺少单元格类型所需的原文值。")
        return "value", ""
    if kind == "s":
        if shared is None or not _UINT.fullmatch(value) or int(value) >= len(shared):
            _fail("工作簿含无效的共享字符串引用。")
        return "value", shared[int(value)]
    if kind == "e":
        return "error", ""
    if (kind == "n" and _NUMBER.fullmatch(value) or kind == "b" and value in {"0", "1"}
            or kind == "d" and _DATE.fullmatch(value)):
        if kind == "d":
            try:
                (datetime if "T" in value else date).fromisoformat(value)
            except ValueError:
                _fail("工作簿含无效的日期单元格。")
        return "value", _literal(value)
    _fail("工作簿含无效或无法核对的原始单元格值。")


def _sheet(root, shared, budget):
    tags = _children(root, {"sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols",
                            "sheetData", "autoFilter", "mergeCells", "printOptions", "pageMargins",
                            "pageSetup", "headerFooter"})
    if "sheetData" not in tags or "autoFilter" in tags and len(tags["autoFilter"][0]):
        _fail("工作簿缺少单元格数据或含已启用的筛选。")
    if "sheetFormatPr" in tags:
        fmt = tags["sheetFormatPr"][0]
        if _hidden(fmt, "zeroHeight") or _zero_size(fmt.get("defaultRowHeight")) or _zero_size(fmt.get("defaultColWidth")):
            _fail("工作簿含隐藏或零大小的默认行列。")
    if "cols" in tags:
        for column in _children(tags["cols"][0], {"col"}, repeats={"col"}).get("col", []):
            left = _number(column.get("min"), 16384)
            right = _number(column.get("max"), 16384)
            if left > right or len(column) or _hidden(column) or _zero_size(column.get("width")):
                _fail("工作簿含隐藏或无效的列。")
    aliases = _merges(tags["mergeCells"][0], budget) if "mergeCells" in tags else frozenset()
    values, types, formulas, errors, rows = {}, {}, set(), set(), set()
    for row in _children(tags["sheetData"][0], {"row"}, repeats={"row"}).get("row", []):
        index = _number(row.get("r"), 1048576)
        if index in rows or _hidden(row) or _zero_size(row.get("ht")):
            _fail("工作簿含隐藏或重复的行。")
        rows.add(index)
        seen = set()
        for cell in _children(row, {"c"}, repeats={"c"}).get("c", []):
            ref = cell.get("r")
            _col, actual_row = _coord(ref)
            if index != actual_row or ref in seen or budget[0] == 0:
                _fail("工作簿的单元格坐标重复、行不符或数量超出限制。")
            seen.add(ref)
            budget[0] -= 1
            kind, value = _cell(cell, shared)
            if ref in aliases and (kind != "value" or value):
                _fail("工作簿合并区域的非起始格藏有值或公式。")
            if kind == "formula":
                formulas.add(ref)
            elif kind == "error":
                errors.add(ref)
            elif value:
                budget[1] -= len(value.encode("utf-8"))
                if budget[1] < 0:
                    _fail("工作簿的原文字段总量超出限制。")
                values[ref] = value
                # _cell has already validated the raw type and literal. Only
                # actual emitted cells have a type witness; no cached formula
                # or error is converted into a value.
                types[ref] = {"s":"text", "inlineStr":"text", "n":"number",
                              "b":"boolean", "d":"date"}[cell.get("t", "n")]
    return values, types, frozenset(formulas), frozenset(errors), aliases


def _check_calc_chain(root, known, sheets):
    current, used = None, set()
    for item in _children(root, {"c"}, repeats={"c"}).get("c", []):
        if len(used) >= MAX_CELLS or _leaf(item).strip():
            _fail("工作簿含不受支持的公式链。")
        if "i" in item.attrib:
            current = _number(item.get("i"), 4294967295)
        location = item.get("r")
        if location not in known.get(sheets.get(current), ()) or (current, location) in used:
            _fail("工作簿的公式链引用未核对的单元格。")
        used.add((current, location))


def _consume(data):
    parts = _unpack(data)
    if "[Content_Types].xml" not in parts:
        _fail("工作簿缺少内容类型清单。")
    defaults, overrides = _types(_xml(parts["[Content_Types].xml"]))
    if overrides.keys() - parts.keys():
        _fail("工作簿的内容类型指向不存在的部件。")
    used = {"[Content_Types].xml"}

    def take(name, mime, tag=None):
        if (name in used or name not in parts
                or overrides.get(name, defaults.get(name.rsplit(".", 1)[-1])) != mime):
            _fail("工作簿含重复、缺失或不受支持的部件。")
        used.add(name)
        node = _xml(parts[name])
        if tag is not None and node.tag != tag:
            _fail("工作簿部件类型与内容不符。")
        return node

    def part(kind, name):
        node = take(name, *_AUX[kind])
        if kind != "workbook" and any(key.startswith(_R) for element in node.iter() for key in element.attrib):
            _fail("工作簿部件含未核对的额外关系。")
        return node

    root = _relationships(take("_rels/.rels", _RELS_TYPE), _ROOT_TYPES)
    book = None
    unique = set()
    for kind, name in root.values():
        if kind in unique:
            _fail("工作簿含重复的根部件。")
        unique.add(kind)
        node = part(kind, name)
        if kind == "workbook":
            book, book_name = node, name
    if book is None:
        _fail("工作簿缺少主文档。")
    tags = _children(book, {"fileVersion", "workbookPr", "workbookProtection", "bookViews",
                            "sheets", "definedNames", "calcPr"})
    if "workbookProtection" in tags and (tags["workbookProtection"][0].attrib
                                          or len(tags["workbookProtection"][0])):
        _fail("工作簿包含不受支持的保护设置。")
    if "bookViews" in tags:
        views = _children(tags["bookViews"][0], {"workbookView"}, repeats={"workbookView"})
        if any(view.get("visibility", "visible") != "visible" for view in views.get("workbookView", [])):
            _fail("工作簿含隐藏的工作簿视图。")
    if "sheets" not in tags or "definedNames" in tags and len(tags["definedNames"][0]):
        _fail("工作簿缺少工作表或含不受支持的定义名称。")
    relations = _relationships(take(_rels_name(book_name), _RELS_TYPE), _BOOK_TYPES,
                               base=book_name.rpartition("/")[0] + "/" if "/" in book_name else "")
    pending = {}
    shared = chain = None
    seen_types = set()
    for ident, (kind, name) in relations.items():
        if kind == "worksheet":
            pending[ident] = name
        else:
            if kind in seen_types:
                _fail("工作簿含重复的可选部件。")
            seen_types.add(kind)
            node = part(kind, name)
            if kind == "sharedStrings":
                shared = _shared(node)
            elif kind == "calcChain":
                chain = node
    worksheets = _children(tags["sheets"][0], {"sheet"}, repeats={"sheet"}).get("sheet", [])
    if not 1 <= len(worksheets) <= MAX_SHEETS:
        _fail("工作簿的工作表数量超出限制。")
    result, sheet_names, sheet_ids = Workbook(), set(), {}
    budget = [MAX_CELLS, MAX_VALUE_BYTES, MAX_CELLS]
    for sheet in worksheets:
        name = sheet.get("name", "")
        ident = _number(sheet.get("sheetId"), 4294967295)
        rel = sheet.get(_R + "id")
        if (not name.strip() or len(name) > 31 or any(c in "[]:*?/\\" for c in name)
                or name.startswith("'") or name.endswith("'") or name.casefold() in sheet_names
                or ident in sheet_ids or rel not in pending or sheet.get("state", "visible") != "visible"
                or sheet.attrib.keys() - {"name", "sheetId", "state", _R + "id"} or _leaf(sheet).strip()):
            _fail("工作簿含隐藏、重复或无效的工作表。")
        _literal(name)
        sheet_names.add(name.casefold())
        sheet_ids[ident] = name
        original, types, formulas, errors, aliases = _sheet(part("worksheet", pending.pop(rel)), shared, budget)
        result[name] = original
        result.cell_types[name] = types
        result.formula_cells[name] = formulas
        result.error_cells[name] = errors
        result.merged_cells[name] = aliases
    if chain is not None:
        _check_calc_chain(chain, result.formula_cells, sheet_ids)
    if pending or used != parts.keys():
        _fail("工作簿含未列出的工作表、宏、额外附件或未核对的包部件。")
    return result


def read_workbook(data: bytes) -> Workbook:
    """Read one original. A malformed or unsupported input never yields partial data."""
    try:
        return _consume(data)
    except (BadZipFile, ET.ParseError, StructError, UnicodeError, zlib.error, OverflowError):
        raise XlsxError("工作簿压缩包或 XML 无效，无法核对原文。") from None
