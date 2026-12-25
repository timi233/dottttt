"""Read-only citation units from a separately pinned, ordered Office batch.

For a future local owner flow, NOT an authorization, model payload, text-line
projection or document renderer. Caller supplies a manifest from trusted
registration and the entire batch of original bytes again at citation time.
No model, network, disk, Office process, filename lookup or public entry point.
"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import re
from unicodedata import category
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from docx_evidence import DocxError, DocxLimitError, read_docx
from xlsx_intake import MAX_XLSX_BYTES, XlsxError, read_workbook


MAX_SOURCES = 8
MAX_UNITS = 256
MAX_UNIT_BYTES = 2048
MAX_TEXT_BYTES = 16384
_SHA = re.compile("[0-9a-f]{64}")
_NAME = re.compile(r"[^/\\:]+\.(docx|xlsx)", re.IGNORECASE | re.ASCII)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


class OfficeSourceError(ValueError):
    """Whole batch withheld. The exception never includes source text or names."""

    def __init__(self, reason, slot=None):
        self.reason, self.slot = reason, slot
        super().__init__(reason if slot is None else f"{reason}: slot {slot}")


@dataclass(frozen=True, slots=True)
class BodyParagraph:
    # One-based position among direct w:body/w:p siblings in word/document.xml.
    # Empty paragraphs still count. This is NOT a page, rendered line or byte span.
    number: int


@dataclass(frozen=True, slots=True)
class SheetCell:
    # Exact, case-sensitive workbook sheet name and original A1 coordinate.
    # Literal cell values are NOT formatted display strings.
    sheet: str
    address: str


@dataclass(frozen=True, slots=True, repr=False)
class OfficeUnit:
    slot: int
    name: str
    original_sha256: str
    locator: BodyParagraph | SheetCell
    literal: str
    cell_type: str | None = None


def _require(ok, reason, slot=None):
    if not ok:
        raise OfficeSourceError(reason, slot)


def _visible(text):
    return not any(category(char).startswith("C") or char in "\u2028\u2029" for char in text)


def _checked_rows(originals, manifest):
    _require(type(originals) is tuple and type(manifest) is tuple
             and 1 <= len(manifest) == len(originals) <= MAX_SOURCES, "incomplete_batch")
    for slot, (row, pin) in enumerate(zip(originals, manifest), 1):
        _require(type(row) is tuple and len(row) == 3 and type(pin) is tuple and len(pin) == 2
                 and all(type(value) is str for value in pin), "invalid_original", slot)
        name, blob, digest = row
        _require(type(name) is str and type(digest) is str and (name, digest) == pin
                 and bool(_SHA.fullmatch(digest)), "changed_original", slot)
        _require(0 < len(name) <= 160 and _visible(name) and len(name.encode()) <= 160
                 and name == name.strip() and _NAME.fullmatch(name), "unsupported_name", slot)
        _require(type(blob) is bytes and 0 < len(blob) <= MAX_XLSX_BYTES, "invalid_original", slot)
        _require(sha256(blob).hexdigest() == digest, "changed_original", slot)


# Stock python-docx 1.2.0 default.docx (hashes of extracted parts, NOT
# of the user's document). Its document defaults use 11pt text; Normal
# and DefaultParagraphFont have no run-formatting/hidden parent. Other
# named, linked, table and numbering styles must never be selected.
_WORD_DEFAULTS = {
    "word/_rels/document.xml.rels": "1e7f0eb144a98e199249314f61ff32a8de2a27e56d8e9ee6b524e1c6b235d377",
    "word/styles.xml": "02d71a68ddb92c055e84526d6a9e45700be3872781ababf759241694bc30e384",
    "word/stylesWithEffects.xml": "463ae0928cf0d84775dbf8cf18d6c3029f6707c81bf590f6d6dd8757a5e93f15",
    "word/settings.xml": "51a0d348fe85965c66e4748a03c3c0d055d78455514f03cb121c334af7d73689",
    "word/webSettings.xml": "349d36de7434d09f86987ff671d8814964a0588c1e630c06e562cda7e75e9f95",
    "word/fontTable.xml": "79385fb7f60247507ecaffc292e9ebd52ea0657b8634f629ba6fccc54011d6bb",
    "word/theme/theme1.xml": "e3a8ab7db9ca7afca56f5f2820a56e8b660016c647773555b060b0a02ac76941",
    "word/numbering.xml": "70976f19cbcd896e51890859fe6ecb3467a5a7ad0c040160fedc5a1993cb09ce",
}
_SECTION = {
    "pgSz": {"w": "12240", "h": "15840"},
    "pgMar": {"top": "1440", "right": "1800", "bottom": "1440", "left": "1800",
              "header": "720", "footer": "720", "gutter": "0"},
    "cols": {"space": "720"}, "docGrid": {"linePitch": "360"},
}


def _exact_profile(archive, paths, profile, slot):
    _require(paths == profile.keys() and
             all(sha256(archive.read(path)).hexdigest() == pin for path, pin in profile.items()),
             "unsupported_layout", slot)


def _plain_paragraphs(blob, slot):
    # The public reader validates bounded ZIP/XML, concrete parts, relations,
    # styles and the complete main-body structure before this narrower check.
    paragraphs = read_docx(blob)
    with ZipFile(BytesIO(blob)) as archive:
        extra = {name for name in archive.namelist()
                 if name.startswith("word/") and name != "word/document.xml"}
        if extra:
            _exact_profile(archive, extra, _WORD_DEFAULTS, slot)
        main = fromstring(archive.read("word/document.xml"))
        plain = {"document", "body", "p", "r", "t", "rPr", "pPr", "b", "i", "sectPr"}
        for el in main.iter():
            tag = el.tag.removeprefix(_W)
            if tag in {"pStyle", "rStyle"}:
                ident = "Normal" if tag == "pStyle" else "DefaultParagraphFont"
                _require(extra and el.attrib == {_W + "val": ident}, "unsupported_layout", slot)
            elif tag in _SECTION:
                _require(el.attrib == {_W + k: v for k, v in _SECTION[tag].items()},
                         "unsupported_layout", slot)
            else:
                _require(tag in plain, "unsupported_layout", slot)
                if tag in {"b", "i"}:
                    _require(el.attrib.keys() <= {_W + "val"} and el.get(_W + "val", "1")
                             in {"0", "1", "true", "false", "on", "off"}, "unsupported_layout", slot)
        section = main.find(f"{_W}body/{_W}sectPr")
        _require(section is None or len({el.tag for el in section}) == len(section),
                 "unsupported_layout", slot)
    for number, text in enumerate(paragraphs, 1):
        yield BodyParagraph(number), text, None


_SHEET_TAGS = {
    "worksheet": set(), "sheetData": set(), "row": {"r", "spans"},
    "c": {"r", "t"}, "v": set(), "r": set(), "is": set(), "t": {_SPACE},
    "dimension": {"ref"},
}
_SHARED_TAGS = {"sst": {"count", "uniqueCount"}, "si": set(), "r": set(), "t": {_SPACE}}


# Verified openpyxl 3.1.5 default parts: General (numFmtId=0), one cell
# XF and font, transparent default fill, black text in the stock theme.
# Refuse even an apparently equivalent noncanonical style/theme pair.
_EXCEL_DEFAULTS = {
    "xl/styles.xml": "ceabc26839ae8c5285c667366bffa538562f76e219eb4f2f5188626232d96900",
    "xl/theme/theme1.xml": "d15e8ebf78ef7b9720839d7ae8fdc81a7df5bc24706d8e137df61a5683c358d9",
}
# Optional known display metadata. Parent placement and actual attribute
# VALUES matter: whitelisting just names would accept e.g. tiny row heights.
_BOOK_DISPLAY = {
    "workbookPr": ("workbook", {}), "workbookProtection": ("workbook", {}),
    "bookViews": ("workbook", {}), "definedNames": ("workbook", {}),
    "workbookView": ("bookViews", {"visibility": "visible", "minimized": "0",
        "showHorizontalScroll": "1", "showVerticalScroll": "1", "showSheetTabs": "1",
        "tabRatio": "600", "firstSheet": "0", "activeTab": "0", "autoFilterDateGrouping": "1"}),
    "calcPr": ("workbook", {"calcId": "124519", "fullCalcOnLoad": "1"}),
}
_GRID_DISPLAY = {
    "sheetPr": ("worksheet", {}), "outlinePr": ("sheetPr", {"summaryBelow": "1", "summaryRight": "1"}),
    "pageSetUpPr": ("sheetPr", {}), "sheetViews": ("worksheet", {}),
    "sheetView": ("sheetViews", {"workbookViewId": "0"}),
    "selection": ("sheetView", {"activeCell": "A1", "sqref": "A1"}),
    "sheetFormatPr": ("worksheet", {"baseColWidth": "8", "defaultRowHeight": "15"}),
    "pageMargins": ("worksheet", {"left": "0.75", "right": "0.75", "top": "1", "bottom": "1",
                                  "header": "0.5", "footer": "0.5"}),
}
_GRID_PARENTS = {"row": {"sheetData"}, "c": {"row"}, "v": {"c"}, "is": {"c"}, "r": {"si", "is"},
                 "t": {"si", "is", "r"}, "sheetData": {"worksheet"}, "dimension": {"worksheet"},
                 "sheet": {"sheets"}, "sheets": {"workbook"}, "si": {"sst"}}
_META_ROOTS = {
    "[Content_Types].xml": "{http://schemas.openxmlformats.org/package/2006/content-types}Types",
    "_rels/.rels": "{http://schemas.openxmlformats.org/package/2006/relationships}Relationships",
    "xl/_rels/workbook.xml.rels": "{http://schemas.openxmlformats.org/package/2006/relationships}Relationships",
    "docProps/core.xml": "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties",
    "docProps/app.xml": "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Properties",
}


def _plain_cells(blob, slot):
    book = read_workbook(blob)
    _require(not any(any(mapping.values()) for mapping in
                     (book.formula_cells, book.error_cells, book.merged_cells)),
             "unsupported_cells", slot)
    # The public reader intentionally ignores visual formatting. A hidden
    # number format such as ;;; cannot therefore be vouched for by its output.
    # Accept only ordinary literal grids and unformatted shared strings.
    # This second pass is over the same immutable bytes AFTER bounded intake;
    # it never extracts content as evidence or resolves external references.
    with ZipFile(BytesIO(blob)) as archive:
        defaults = set(archive.namelist()) & _EXCEL_DEFAULTS.keys()
        if defaults:
            _exact_profile(archive, defaults, _EXCEL_DEFAULTS, slot)
        for path in archive.namelist():
            if path in defaults:
                continue
            data = archive.read(path)
            # A processing instruction can name a display stylesheet.
            markup = re.sub(br"^(?:\xef\xbb\xbf)?<\?xml\s+[^?]*\?>", b"", data, count=1)
            _require(b"<?" not in markup, "unsupported_layout", slot)
            root = fromstring(data)
            if path in _META_ROOTS:
                # The public reader can resolve noncanonical part targets. A
                # known metadata basename alone does not establish its role.
                _require(root.tag == _META_ROOTS[path], "unsupported_layout", slot)
                continue
            if path == "xl/workbook.xml":
                expected, tags = "workbook", {"workbook": set(), "sheets": set(),
                        "sheet": {"name", "sheetId", "state",
                                  "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"}}
            elif path == "xl/sharedStrings.xml":
                expected, tags = "sst", _SHARED_TAGS
            elif re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]*\.xml", path):
                expected, tags = "worksheet", _SHEET_TAGS
            else:
                raise OfficeSourceError("unsupported_layout", slot)
            _require(root.tag == _S + expected, "unsupported_layout", slot)
            display = (_BOOK_DISPLAY if expected == "workbook" else
                       _GRID_DISPLAY if expected == "worksheet" else {})
            _require(not root.attrib if expected != "sst" else root.attrib.keys() <= tags["sst"],
                     "unsupported_layout", slot)
            for parent in root.iter():
                for el in parent:
                    tag, parent_tag = el.tag.removeprefix(_S), parent.tag.removeprefix(_S)
                    _require(el.tag.startswith(_S), "unsupported_layout", slot)
                    if tag in display:
                        _require((parent_tag, el.attrib) == display[tag], "unsupported_layout", slot)
                    else:
                        permitted = tags.get(tag, set())
                        if tag == "c" and defaults and el.get("s") == "0":
                            permitted = permitted | {"s"}
                        _require(parent_tag in _GRID_PARENTS.get(tag, ()) and tag in tags
                                 and el.attrib.keys() <= permitted, "unsupported_layout", slot)
                        if tag == "t":
                            _require(el.get(_SPACE, "default") in {"default", "preserve"},
                                     "unsupported_layout", slot)
    for sheet, cells in book.items():
        _require(_visible(sheet), "unsupported_literal", slot)
        for address, literal in cells.items():
            yield SheetCell(sheet, address), literal, book.cell_types[sheet][address]


def read_office_units(originals, *, sealed_manifest):
    """Return immutable units or raise OfficeSourceError; nothing partial.

    originals: tuple[(exact basename, immutable original bytes, SHA-256 hex)].
    sealed_manifest: separately registered, ordered tuple[(basename, SHA-256)].
    Basenames are display-only; duplicate names do not alias slots. Blank
    units are not evidence: omission does not establish absence of a value.
    """
    _checked_rows(originals, sealed_manifest)
    units = []
    used = 0
    for slot, (name, blob, digest) in enumerate(originals, 1):
        start = len(units)
        reader = _plain_paragraphs if name.lower().endswith(".docx") else _plain_cells
        try:
            for locator, literal, cell_type in reader(blob, slot):
                if not literal.strip():
                    continue
                _require(_visible(literal), "unsupported_literal", slot)
                size = len(literal.encode("utf-8"))
                used += size
                _require(size <= MAX_UNIT_BYTES and len(units) < MAX_UNITS
                         and used <= MAX_TEXT_BYTES, "over_budget", slot)
                units.append(OfficeUnit(slot, name, digest, locator, literal, cell_type))
        except DocxLimitError:
            raise OfficeSourceError("over_budget", slot) from None
        except (DocxError, XlsxError):
            raise OfficeSourceError("unsupported_original", slot) from None
        _require(len(units) > start, "no_literal", slot)
    return tuple(units)



def resolve_office_unit(originals, *, sealed_manifest, slot, locator):
    """Re-read the entire pinned batch before resolving a physical citation.

    An untrusted locator can only select a unit in that slot. The caller must
    not publish external text in place of the returned literal, or infer a
    semantic answer from a matching citation.
    """
    _require(type(slot) is int and 1 <= slot <= MAX_SOURCES, "unverified_reference")
    _require((type(locator) is BodyParagraph and type(locator.number) is int and locator.number > 0)
             or (type(locator) is SheetCell and type(locator.sheet) is str
                 and type(locator.address) is str), "unverified_reference")
    for unit in read_office_units(originals, sealed_manifest=sealed_manifest):
        if unit.slot == slot and unit.locator == locator:
            return unit
    raise OfficeSourceError("unverified_reference", slot)
