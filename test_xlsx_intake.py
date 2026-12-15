"""Local OOXML intake assertions with stdlib-only synthetic workbooks."""
from hashlib import sha256
from io import BytesIO
import struct
from unittest import TestCase
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from xlsx_intake import Workbook, XlsxError, read_workbook


M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"
C = "http://schemas.openxmlformats.org/package/2006/content-types"
T = "application/vnd.openxmlformats-officedocument.spreadsheetml."
SHEET = "xl/worksheets/sheet1.xml"
BOOK = "xl/workbook.xml"
LINKS = "xl/_rels/workbook.xml.rels"
TYPES = "[Content_Types].xml"
SHARED = "xl/sharedStrings.xml"
CHAIN = "xl/calcChain.xml"


def sheet(rows="", *, before="", after=""):
    return f'<worksheet xmlns="{M}">{before}<sheetData>{rows}</sheetData>{after}</worksheet>'


def parts(worksheet=None, *, shared=None, calc=None, secondary=None):
    y = '<row r="1"><c r="A1" t="inlineStr"><is><t>样例</t></is></c></row>'
    out = {
        TYPES: (f'<Types xmlns="{C}"><Default Extension="rels" '
                'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                f'<Override PartName="/{BOOK}" ContentType="{T}sheet.main+xml"/>'
                f'<Override PartName="/{SHEET}" ContentType="{T}worksheet+xml"/></Types>'),
        "_rels/.rels": (f'<Relationships xmlns="{P}"><Relationship Id="rId1" '
                        f'Type="{R}/officeDocument" Target="{BOOK}"/></Relationships>'),
        BOOK: (f'<workbook xmlns="{M}" xmlns:r="{R}"><sheets><sheet name="项目" sheetId="1" '
               'r:id="rId1"/></sheets></workbook>'),
        LINKS: (f'<Relationships xmlns="{P}"><Relationship Id="rId1" '
                f'Type="{R}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'),
        SHEET: worksheet if worksheet is not None else sheet(y),
    }
    for ident, (path, kind, markup) in enumerate(
            ((SHARED, "sharedStrings", shared), (CHAIN, "calcChain", calc),
             ("xl/worksheets/sheet2.xml", "worksheet", secondary)), 2):
        if markup is not None:
            out[path] = markup
            out[TYPES] = out[TYPES].replace(
                "</Types>", f'<Override PartName="/{path}" ContentType="{T}{kind}+xml"/></Types>')
            out[LINKS] = out[LINKS].replace(
                "</Relationships>", f'<Relationship Id="rId{ident}" Type="{R}/{kind}" '
                f'Target="{path.removeprefix("xl/")}"/></Relationships>')
            if kind == "worksheet":
                out[BOOK] = out[BOOK].replace(
                    "</sheets>", f'<sheet name="记录" sheetId="2" r:id="rId{ident}"/></sheets>')
    return out


def packed(entries=None, *, compression=ZIP_DEFLATED, descriptor=False):
    if entries is None:
        entries = parts()
    if isinstance(entries, dict):
        entries = entries.items()

    class Unseekable(BytesIO):
        def seek(self, _offset, _whence=0):
            raise OSError("not seekable")

    out = Unseekable() if descriptor else BytesIO()
    with ZipFile(out, "w", compression=compression) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return out.getvalue()


class TestXlsxIntake(TestCase):
    def test_intake_keeps_source_unchanged_and_distinguishes_formula_blank_errors_merge(self):
        rows = ('''<row r="1"><c r="A1" t="inlineStr"><is><t>项目清单</t></is></c><c r="B1" s="2"/></row>
<row r="2"><c r="A2" t="inlineStr"><is><t xml:space="preserve"> A &amp; 乙 </t></is></c>
<c r="B2" t="s"><v>0</v></c><c r="C2"><f>1+1</f><v>2</v></c><c r="D2" t="e"><v>#REF!</v></c>
<c r="E2" t="str"><f>TEXT(2,"0")</f><v>fake cache</v></c>
<c r="F2" t="n"><v>00123.00</v></c><c r="G2" t="b"><v>1</v></c><c r="H2" s="1"/>
<c r="I2" t="d"><v>2024-02-29T12:00:00+08:00</v></c></row>''')
        merge = '<mergeCells count="1"><mergeCell ref="A1:B1"/></mergeCells>'
        source = packed(parts(sheet(rows, after=merge), shared=f'<sst xmlns="{M}"><si><t>通过</t></si></sst>',
                              secondary=sheet('<row r="4"><c r="XFD4"><v>-1E-2</v></c></row>')))
        digest = sha256(source).digest()
        book = read_workbook(source)
        self.assertIsInstance(book, Workbook)
        self.assertEqual(sha256(source).digest(), digest)
        self.assertEqual(book, {"项目": {"A1": "项目清单", "A2": " A & 乙 ", "B2": "通过",
                                       "F2": "00123.00", "G2": "1", "I2": "2024-02-29T12:00:00+08:00"},
                                "记录": {"XFD4": "-1E-2"}})
        self.assertEqual(book.formula_cells, {"项目": frozenset({"C2", "E2"}), "记录": frozenset()})
        self.assertEqual(book.error_cells, {"项目": frozenset({"D2"}), "记录": frozenset()})
        self.assertEqual(book.merged_cells, {"项目": frozenset({"B1"}), "记录": frozenset()})

    def test_rich_shared_and_inline_strings_preserve_run_order_and_whitespace(self):
        text = '<r><rPr><b/></rPr><t xml:space="preserve"> 甲</t></r><r><t>乙 </t></r>'
        sh = sheet(f'<row r="1"><c r="A1" t="inlineStr"><is>{text}</is></c>'
                   '<c r="B1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t/></is></c>'
                   '<c r="D1" t="inlineStr"><is><t> </t></is></c></row>')
        book = read_workbook(packed(parts(sh, shared=f'<sst xmlns="{M}"><si>{text}</si></sst>')))
        self.assertEqual(book["项目"], {"A1": " 甲乙 ", "B1": " 甲乙 ", "D1": " "})

    def test_valid_stored_deflate_and_nonseekable_data_descriptors(self):
        for compression in (ZIP_STORED, ZIP_DEFLATED):
            for descriptor in (False, True):
                with self.subTest(compression=compression, descriptor=descriptor):
                    self.assertEqual(read_workbook(packed(compression=compression, descriptor=descriptor)),
                                     {"项目": {"A1": "样例"}})

    def test_empty_workbook_has_an_empty_visible_sheet(self):
        book = read_workbook(packed(parts(sheet())))
        self.assertEqual(book, {"项目": {}})
        self.assertFalse(book.formula_cells["项目"])

    def test_relative_and_root_absolute_ooxml_references(self):
        original = parts()
        original[LINKS] = original[LINKS].replace('Target="worksheets/', 'Target="/xl/worksheets/')
        self.assertEqual(read_workbook(packed(original))["项目"]["A1"], "样例")

    def test_zip_bad_paths_or_duplicates_or_unsupported_parts_fail(self):
        for name in ("../other.xml", "/absolute.xml", "xl\\relative.xml", "xl/../relative.xml",
                     "XL/WORKBOOK.XML", "xl/vbaProject.bin", "xl/externalLinks/externalLink1.xml",
                     "xl/worksheets/_rels/sheet1.xml.rels", "extras/data.xml"):
            with self.subTest(name=name), self.assertRaises(XlsxError):
                read_workbook(packed([*parts().items(), (name, "untrusted extra")]))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            source = packed([*parts().items(), (BOOK, parts()[BOOK])])
        with self.assertRaises(XlsxError):
            read_workbook(source)

    def test_relationships_are_exact_local_canonical_and_complete(self):
        for key, old, new in (
            (LINKS, '<Relationship Id=', '<Relationship TargetMode="External" Id='),
            (LINKS, 'worksheets/sheet1.xml', 'https://example.invalid/no-access'),
            (LINKS, 'worksheets/sheet1.xml', "worksheets/%73heet1.xml"),
            (LINKS, 'worksheets/sheet1.xml', "worksheets/sheet1.xml?decorative"),
            (LINKS, 'worksheets/sheet1.xml', "worksheets/./sheet1.xml"),
            (LINKS, 'worksheets/sheet1.xml', "worksheets/sheet2.xml"),
            (LINKS, '/worksheet"', '/externalLink"'),
            (BOOK, 'r:id="rId1"', 'r:id="rId2"'),
            (TYPES, 'spreadsheetml.sheet.main+xml', 'ms-excel.sheet.macroEnabled.main+xml'),
        ):
            with self.subTest(key=key, new=new), self.assertRaises(XlsxError):
                copy = parts()
                copy[key] = copy[key].replace(old, new)
                read_workbook(packed(copy))

    def test_hidden_invalid_and_filtered_structure_does_not_return_partial_data(self):
        for original in (
            parts(sheet('<row r="1" hidden="1"><c r="A1"><v>1</v></c></row>')),
            parts(sheet('<row r="1" ht="0"><c r="A1"><v>1</v></c></row>')),
            parts(sheet(before='<cols><col min="1" max="1" hidden="true" width="12"/></cols>')),
            parts(sheet(before='<cols><col min="1" max="2" width="0.0"/></cols>')),
            parts(sheet(before='<sheetFormatPr defaultRowHeight="15" zeroHeight="1"/>')),
            parts(sheet(after='<autoFilter ref="A1:B5"><filterColumn colId="0"/></autoFilter>')),
            {**parts(), BOOK: parts()[BOOK].replace('<sheet name=', '<sheet state="veryHidden" name=')},
            {**parts(), BOOK: parts()[BOOK].replace('<sheets>', '<bookViews><workbookView visibility="hidden"/>'
                                                   '</bookViews><sheets>')},
            parts(sheet(after='<drawing xmlns:r="' + R + '" r:id="rId6"/>')),
            parts(sheet(after='<hyperlinks><hyperlink ref="A1" location="项目!A4"/></hyperlinks>')),
        ):
            with self.subTest(original=original[SHEET]), self.assertRaises(XlsxError):
                read_workbook(packed(original))

    def test_invalid_cell_refs_duplicate_and_high_coordinates(self):
        for bad in (
            '<row r="1"><c r="XFE1"><v>1</v></c></row>',
            '<row r="1048577"><c r="A1048577"><v>1</v></c></row>',
            '<row r="1"><c r="a1"><v>1</v></c></row>',
            '<row r="1"><c r="A01"><v>1</v></c></row>',
            '<row r="1"><c r="A2"><v>1</v></c></row>',
            '<row r="1"><c r="A1"/><c r="A1"><v>1</v></c></row>',
            '<row r="1"/><row r="1"/>',
            '<row r="1"><c><v>1</v></c></row>',
        ):
            with self.subTest(bad=bad), self.assertRaises(XlsxError):
                read_workbook(packed(parts(sheet(bad))))

    def test_merged_anchor_only_and_invalid_overlap_nonanchor_and_size(self):
        for ranges, contents in (
            (("A1:B1",), '<c r="B1"><v>3</v></c>'),
            (("A1:B1",), '<c r="B1"><f>1</f><v>1</v></c>'),
            (("A1:B1", "B1:C2"), ""),
            (("B1:A1",), ""),
            (("A1:A1",), ""),
            (("A1:XFD1048576",), ""),
        ):
            with self.subTest(ranges=ranges, contents=contents), self.assertRaises(XlsxError):
                merge = "<mergeCells>" + "".join(f'<mergeCell ref="{ref}"/>' for ref in ranges) + "</mergeCells>"
                read_workbook(packed(parts(sheet(f'<row r="1">{contents}</row>', after=merge))))

    def test_formula_cache_scope_does_not_treat_spill_or_orphan_as_literal(self):
        pattern = '<row r="1"><c r="A1" t="n">{}</c><c r="B1"><v>2</v></c></row>'
        for raw in (
            '<f t="array" ref="A1:B1">A5:B5</f><v>1</v>',
            '<f t="shared" si="0"/><v>1</v>',
            '<f t="dataTable" ref="A1:B1"/><v>1</v>',
            '<f/><v>1</v>',
        ):
            with self.subTest(raw=raw), self.assertRaises(XlsxError):
                read_workbook(packed(parts(sheet(pattern.format(raw)))))
        sh = sheet(pattern.format("<f>1</f><v>1</v>"))
        valid = f'<calcChain xmlns="{M}"><c r="A1" i="1"/></calcChain>'
        self.assertEqual(read_workbook(packed(parts(sh, calc=valid)))["项目"], {"B1": "2"})
        for invalid in (valid.replace('r="A1"', 'r="B1"'), valid.replace(' i="1"', "")):
            with self.assertRaises(XlsxError):
                read_workbook(packed(parts(sh, calc=invalid)))

    def test_invalid_type_or_shared_selection_never_infers_default(self):
        for field in (
            '<c r="A1" t="s"><v>1</v></c>',
            '<c r="A1" t="s"><v>-1</v></c>',
            '<c r="A1" t="s"><v>0.0</v></c>',
            '<c r="A1" t="n"><v>NaN</v></c>',
            '<c r="A1" t="b"><v>True</v></c>',
            '<c r="A1" t="str"><v>standalone cache</v></c>',
            '<c r="A1" t="d"><v>2026-02-29</v></c>',
            '<c r="A1" t="inlineStr"><is><t>x</t><r><t>y</t></r></is></c>',
            '<c r="A1" t="inlineStr"><is><t>_x0041_</t></is></c>',
            '<c r="A1" t="inlineStr"><is><t>甲&#x202E;乙</t></is></c>',
            '<c r="A1" t="inlineStr"><is><t>&#x0A;</t></is></c>',
            '<c r="A1" t="n" cm="1"><v>123</v></c>',
            '<c r="A1"><v>1</v><v>2</v></c>',
        ):
            with self.subTest(field=field), self.assertRaises(XlsxError):
                read_workbook(packed(parts(sheet(f'<row r="1">{field}</row>'),
                                           shared=f'<sst xmlns="{M}"><si><t>one</t></si></sst>')))

    def test_xml_cap_and_unaccepted_prologs_even_in_metadata_parts(self):
        for source in (
            b'<!DOCTYPE workbook [<!ENTITY local "text">]>' + parts()[BOOK].encode(),
            b'<!DOCTYPE workbook SYSTEM "urn:unneeded">' + parts()[BOOK].encode(),
            b'<?xml version="1.0" encoding="latin-1"?>' + parts()[BOOK].encode(),
            parts()[BOOK].encode("utf-16"),
            b"\xff" + parts()[BOOK].encode(),
            ('<book>' * 64 + '</book>' * 64).encode(),
            parts()[BOOK].encode() + b" " * (2 * 1024 * 1024),
        ):
            with self.subTest(prefix=source[:40]), self.assertRaises(XlsxError):
                read_workbook(packed({**parts(), BOOK: source}))

    def test_invalid_bad_header_crc_encryption_sizes_and_trailing_data(self):
        source = packed()
        for mode in ("truncate", "append", "prepend", "crc", "encrypted", "wrong-size"):
            with self.subTest(mode=mode), self.assertRaises(XlsxError):
                value = bytearray(source)
                if mode == "truncate":
                    del value[-1:]
                elif mode == "append":
                    value.extend(b"trailer")
                elif mode == "prepend":
                    value[:0] = b"prefix"
                elif mode == "crc":
                    value[14] ^= 1
                elif mode == "encrypted":
                    value[6] |= 1
                elif mode == "wrong-size":
                    struct.pack_into("<I", value, 22, 1)
                    central = source.index(b"PK\x01\x02")
                    struct.pack_into("<I", value, central + 24, 1)
                read_workbook(bytes(value))
        for data in (b"", b"fake xlsx", b"x" * (256 * 1024 + 1), bytearray(source), memoryview(source), None):
            with self.assertRaises(XlsxError):
                read_workbook(data)

    def test_independent_expansion_cells_and_literal_byte_caps(self):
        # Force small independent budgets to prove each check without huge fixtures.
        source = packed()
        with patch("xlsx_intake.MAX_EXPANDED_BYTES", 512), self.assertRaisesRegex(XlsxError, "解包后"):
            read_workbook(source)
        rows = '<row r="1"><c r="A1"><v>1234</v></c><c r="B1"><v>5678</v></c></row>'
        source = packed(parts(sheet(rows)))
        with patch("xlsx_intake.MAX_VALUE_BYTES", 7), self.assertRaisesRegex(XlsxError, "总量"):
            read_workbook(source)
        with patch("xlsx_intake.MAX_CELLS", 1), self.assertRaisesRegex(XlsxError, "单元格坐标"):
            read_workbook(source)
        cells = '<row r="1"><c r="A1" t="inlineStr"><is><t>' + "甲" * 683 + '</t></is></c></row>'
        with self.assertRaisesRegex(XlsxError, "过长"):
            read_workbook(packed(parts(sheet(cells))))
        with patch("xlsx_intake.MAX_SHEETS", 1), self.assertRaisesRegex(XlsxError, "工作表数量"):
            read_workbook(packed(parts(secondary=sheet())))
        with patch("xlsx_intake.MAX_PARTS", 4), self.assertRaisesRegex(XlsxError, "目录无效"):
            read_workbook(source)
