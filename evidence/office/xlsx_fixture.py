"""Deterministic synthetic workbooks for tests; no Office dependency."""
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile, ZipInfo

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
FIXTURE_SHA256 = "482ff85a57ac55a62130fab1f321f8e6c865015b75daee3daf1e3ac18b55f1d7"
FLAT_SHA256 = "01a78921de78b29da89acefb00e7c6bb3bb0d3cf8caab7e9a43cb3aabcdb7a17"


def synthetic_workbook(*, flat=False):
    """A tiny XLSX with three projects, optionally a merged title and uncached formula."""
    def text(cell, value):
        # Only fixed plain literals below; this is not a general XML writer.
        return f'<c r="{cell}" t="inlineStr"><is><t>{value}</t></is></c>'

    formula = '' if flat else '<c r="C5"><f>COUNTA(A3:A5)</f></c>'
    merge = '' if flat else '<mergeCells count="1"><mergeCell ref="A1:B1"/></mergeCells>'
    rows = (text("A1", "演示项目"), text("A2", "编号") + text("B2", "阶段"),
            text("A3", "T01") + text("B3", "通过"), text("A4", "T02") + text("B4", "通过"),
            text("A5", "T03") + text("B5", "待办") + formula)
    sheet = "".join(f'<row r="{i}">{row}</row>' for i, row in enumerate(rows, 1))
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{CONTENT}">'
        f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>',
        "_rels/.rels": f'<Relationships xmlns="{REL}"><Relationship Id="rId1"'
        f' Type="{OFFICE}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{OFFICE}"><sheets>'
        '<sheet name="项目" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{REL}"><Relationship Id="rId1"'
        f' Type="{OFFICE}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{MAIN}"><sheetData>{sheet}</sheetData>'
        f'{merge}</worksheet>',
    }
    out = BytesIO()
    with ZipFile(out, "w", compression=ZIP_STORED) as archive:
        for name, body in sorted(parts.items()):
            part = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            part.create_system = 0    # byte-identical across CI operating systems
            part.external_attr = 0o600 << 16
            archive.writestr(part, body.encode("utf-8"))
    return out.getvalue()
