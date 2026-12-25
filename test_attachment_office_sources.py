"""Cloud-safe synthetic originals only; no model, desktop or network."""
from dataclasses import FrozenInstanceError
from hashlib import sha256
from unittest import TestCase

from attachment_office_sources import (
    BodyParagraph, MAX_TEXT_BYTES, MAX_UNIT_BYTES, MAX_UNITS, OfficeSourceError,
    SheetCell, read_office_units, resolve_office_unit,
)
from evidence.office.docx_fixture import document, para
from test_xlsx_intake import BOOK, LINKS, SHEET, TYPES, packed, parts, sheet


def row(name, data):
    return name, data, sha256(data).hexdigest()


def manifest(rows):
    return tuple((name, digest) for name, data, digest in rows)


def read(*rows):
    return read_office_units(rows, sealed_manifest=manifest(rows))


def cell(ref="G19", value="资料", number=19):
    return f'<row r="{number}"><c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c></row>'


class OfficeSourceTest(TestCase):
    def test_same_names_exact_bytes_unchanged_logical_not_rendered_coordinates(self):
        word1 = document(body=para("相同开头") + "<w:p/>" +
                         '<w:p><w:r><w:t xml:space="preserve">  价</w:t></w:r>'
                         '<w:r><w:t xml:space="preserve">格 &amp; 数量  </w:t></w:r></w:p>')
        word2 = document("相同开头", "", "另一份报价")
        book1 = packed(parts(sheet(cell()), secondary=sheet(cell(value="另页"))))
        book2 = packed(parts(sheet(cell(value="同名文件另一张表"))))
        rows = (row("报价.docx", word1), row("报价.docx", word2),
                row("报价.xlsx", book1), row("报价.xlsx", book2))
        result = read(*rows)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 7)
        def lookup(slot, locator):
            return resolve_office_unit(rows, sealed_manifest=manifest(rows), slot=slot, locator=locator)
        for number, position, expected in (
                (1, BodyParagraph(3), "  价格 & 数量  "), (2, BodyParagraph(3), "另一份报价"),
                (3, SheetCell("项目", "G19"), "资料"), (3, SheetCell("记录", "G19"), "另页"),
                (4, SheetCell("项目", "G19"), "同名文件另一张表")):
            with self.subTest(number=number, locator=position):
                unit = lookup(number, position)
                self.assertIn(unit, result)
                self.assertEqual((unit.literal, unit.name, unit.original_sha256),
                                 (expected, rows[number - 1][0], sha256(rows[number - 1][1]).hexdigest()))
                self.assertNotIn(expected, repr(unit))
                with self.assertRaises(FrozenInstanceError):
                    unit.literal = "覆写"
        for slot, loc in ((1, BodyParagraph(2)), (3, BodyParagraph(3)), (4, SheetCell("记录", "G19")),
                          (4, SheetCell("项目", "g19")), (True, BodyParagraph(1)), (1, BodyParagraph(True))):
            with self.subTest(slot=slot, loc=loc), self.assertRaisesRegex(OfficeSourceError, "unverified_reference"):
                lookup(slot, loc)

    def test_validation_covers_entire_batch_even_if_requested_unit_is_intact(self):
        good = row("一.docx", document("不得部分返回"))
        other = row("二.xlsx", packed())
        rows = (good, other)
        changed = row("二.xlsx", packed(parts(sheet(cell(value="更改")))))
        for inputs, pins in ((rows[:1], manifest(rows)), ((good, changed), manifest(rows)),
                             ((good, (other[0], changed[1], other[2])), manifest(rows)),
                             ((other, good), manifest(rows)), (rows, manifest(rows)[::-1]),
                             ((good, ("二.xlsx", bytearray(other[1]), other[2])), manifest(rows))):
            with self.subTest(), self.assertRaises(OfficeSourceError):
                resolve_office_unit(inputs, sealed_manifest=pins, slot=1, locator=BodyParagraph(1))

    def test_invalid_or_unsupported_original_never_returns_sibling(self):
        good = row("一.docx", document("不得部分返回"))
        for name, data in (("二.xlsm", packed()), ("二.pdf", b"PDF"), ("../二.xlsx", packed()),
                           ("二\u2067.docx", document("x")), ("二.docx", b"bad"), ("二.xlsx", b""),
                           ("二.xlsx", document("x")), ("二.docx", packed()), ("二.docx", document(" ")),
                           ("二.xlsx", packed(parts(sheet())))):
            with self.subTest(name=name), self.assertRaises(OfficeSourceError) as err:
                read(good, row(name, data))
            self.assertEqual(err.exception.slot, 2)
            self.assertNotIn("不得部分返回", str(err.exception))

    def test_preserve_raw_tokens_not_pretty_printed_values(self):
        book = packed(parts(sheet('<row r="7"><c r="K7"><v>1.5000</v></c>'
                                  '<c r="Z7" t="b"><v>0</v></c></row>')))
        units = read(row("示例.xlsx", book))
        self.assertEqual([(v.locator, v.literal) for v in units],
                         [(SheetCell("项目", "K7"), "1.5000"), (SheetCell("项目", "Z7"), "0")])
        self.assertEqual([u.cell_type for u in units], ["number", "boolean"])

    def test_no_formula_cache_hidden_errors_styling_macro_or_external_content(self):
        good = row("安全.docx", document("正常正文"))
        cases = []
        for xml in ('<row r="22"><c r="A22"><f>1+1</f><v>99</v></c></row>',
                    '<row r="22"><c r="A22" t="e"><v>#N/A</v></c></row>',
                    '<row r="22" hidden="1"><c r="A22"><v>99</v></c></row>',
                    '<row r="22"><c r="A22" s="1"><v>99</v></c></row>'):
            cases.append(packed(parts(sheet(cell() + xml))))
        for data in (parts(sheet(cell(), before='<cols><col min="1" max="3" hidden="1"/></cols>')),
                     parts(sheet(cell(), after='<mergeCells><mergeCell ref="A1:B1"/></mergeCells>'))):
            cases.append(packed(data))
        base = parts()
        for path, replacement in (
                (BOOK, base[BOOK].replace('sheetId="1"', 'sheetId="1" state="hidden"')),
                (LINKS, base[LINKS].replace('Target="', 'TargetMode="External" Target="')),
                (SHEET, '<?xml-stylesheet type="text/xsl" href="local.xsl"?>' + base[SHEET]),
                ("xl/vbaProject.bin", b"unsupported")):
            cases.append(packed({**base, path: replacement}))
        # A valid worksheet stored at a conventional metadata path must not
        # bypass the narrower unformatted-grid policy.
        other = parts(sheet(cell()))
        other["docProps/app.xml"] = other.pop(SHEET)
        other[LINKS] = other[LINKS].replace('worksheets/sheet1.xml', '/docProps/app.xml')
        other[TYPES] = other[TYPES].replace(SHEET, "docProps/app.xml")
        cases.append(packed(other))
        for i, data in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(OfficeSourceError) as caught:
                read(good, row("二.xlsx", data))
            self.assertEqual(caught.exception.slot, 2)
        for xml in ('<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>隐藏</w:t></w:r></w:p>',
                    '<w:p><w:r><w:rPr><w:color w:val="FFFFFF"/></w:rPr><w:t>白字</w:t></w:r></w:p>',
                    '<w:p><w:hyperlink r:id="x"><w:r><w:t>链接</w:t></w:r></w:hyperlink></w:p>',
                    '<w:tbl/>'):
            with self.subTest(xml=xml), self.assertRaises(OfficeSourceError):
                read(good, row("二.docx", document(body=para("已有正文") + xml)))

    def test_limits_atomic_never_truncate_or_drop_files(self):
        good = row("样本.docx", document("a"))
        self.assertEqual(len(read(*([good]*8))), 8)
        self.assertEqual(len(read(row("满.docx", document(*(["a"]*MAX_UNITS))))), MAX_UNITS)
        exact = "x"*MAX_UNIT_BYTES
        self.assertEqual(len(read(row("满.docx", document(*([exact]*(MAX_TEXT_BYTES//MAX_UNIT_BYTES)))))),
                         MAX_TEXT_BYTES//MAX_UNIT_BYTES)
        for rows in ((), (good,)*9, (row("超.docx", document("汉"*(MAX_UNIT_BYTES//3+1))),),
                     (row("超.docx", document(*(["a"]*MAX_UNITS))), good),
                     (row("超.docx", document(*([exact]*(MAX_TEXT_BYTES//MAX_UNIT_BYTES)))), good)):
            with self.subTest(count=len(rows)), self.assertRaises(OfficeSourceError):
                read(*rows)

    def test_verified_stock_word_writer_and_refused_custom_style(self):
        # Optional only for CI images without the real producer. Production
        # and all other tests use the standard library only.
        try:
            import docx
        except ImportError:
            self.skipTest("optional fixture producer python-docx 1.2.0 not installed")
        if docx.__version__ != "1.2.0":
            self.skipTest("writer's exact default profile is version-specific")
        from io import BytesIO
        from docx.shared import RGBColor
        from docx.enum.style import WD_STYLE_TYPE

        def saved(doc):
            out = BytesIO()
            doc.save(out)
            return row("真实模板.docx", out.getvalue())

        doc = docx.Document()
        doc.add_paragraph("第一段")
        doc.add_paragraph("")
        body = doc.add_paragraph()
        body.style = doc.styles["Normal"]
        run = body.add_run("第三段")
        run.style = doc.styles["Default Paragraph Font"]
        run.bold = True
        rows = (saved(doc),)
        verified = resolve_office_unit(rows, sealed_manifest=manifest(rows), slot=1, locator=BodyParagraph(3))
        self.assertEqual((verified.literal, verified.original_sha256), ("第三段", rows[0][2]))

        # Changing just the inherited default font color to white changes the
        # style parts, even though body XML still contains the same strings.
        doc.styles["Normal"].font.color.rgb = RGBColor(255, 255, 255)
        with self.assertRaisesRegex(OfficeSourceError, "unsupported_layout"):
            read(saved(doc))
        doc = docx.Document()
        base = doc.styles.add_style("InvisibleBase", WD_STYLE_TYPE.PARAGRAPH)
        base.font.hidden = True
        doc.styles["Normal"].base_style = base
        doc.add_paragraph("不能展示")
        with self.assertRaises(OfficeSourceError):
            read(saved(doc))

    def test_verified_stock_xlsx_writer_and_refused_hidden_display(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("optional fixture producer openpyxl 3.1.5 not installed")
        if openpyxl.__version__ != "3.1.5":
            self.skipTest("writer's exact default profile is version-specific")
        from io import BytesIO
        from openpyxl.formatting.rule import CellIsRule
        from openpyxl.styles import Font

        def build():
            workbook = openpyxl.Workbook()
            workbook.active.title = "项目"
            workbook.active["G19"] = "合成表格"
            second = workbook.create_sheet("记录")
            second["G19"] = 735
            return workbook

        def saved(workbook):
            out = BytesIO()
            workbook.save(out)
            return row("真实模板.xlsx", out.getvalue())

        entry = saved(build())
        found = read(entry)
        self.assertEqual([(u.original_sha256, u.locator, u.literal) for u in found],
                         [(entry[2], SheetCell("项目", "G19"), "合成表格"),
                          (entry[2], SheetCell("记录", "G19"), "735")])
        for behavior in ("number_format", "font", "tiny_height", "formula", "conditional", "hidden_sheet"):
            with self.subTest(behavior=behavior):
                book = build()
                sheet = book["记录"]
                if behavior == "number_format":
                    sheet["G19"].number_format = ";;;"
                elif behavior == "font":
                    sheet["G19"].font = Font(color="FFFFFF")
                elif behavior == "tiny_height":
                    sheet.sheet_format.defaultRowHeight = 0.1
                elif behavior == "formula":
                    sheet["G19"] = "=1+1"
                elif behavior == "conditional":
                    sheet.conditional_formatting.add("G19", CellIsRule(operator="greaterThan", formula=["0"],
                                                       font=Font(color="FFFFFF")))
                else:
                    sheet.sheet_state = "veryHidden"
                with self.assertRaises(OfficeSourceError):
                    read(entry, saved(book))
