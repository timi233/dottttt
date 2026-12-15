"""Synthetic OOXML evidence only; never parse a caller-supplied workbook."""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from desktop import ClientError, LocalAPI
from evidence.desktop.installed_chronology import request
from test_task_alerts import running_service


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
FIXTURE_SHA256 = "482ff85a57ac55a62130fab1f321f8e6c865015b75daee3daf1e3ac18b55f1d7"


def synthetic_workbook():
    """A tiny XLSX with a merged title, three projects and one uncached formula."""
    def text(cell, value):
        # Only fixed plain literals below; this is not a general XML writer.
        return f'<c r="{cell}" t="inlineStr"><is><t>{value}</t></is></c>'

    rows = (text("A1", "演示项目"), text("A2", "编号") + text("B2", "阶段"),
            text("A3", "T01") + text("B3", "通过"), text("A4", "T02") + text("B4", "通过"),
            text("A5", "T03") + text("B5", "待办") + '<c r="C5"><f>COUNTA(A3:A5)</f></c>')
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
        '<mergeCells count="1"><mergeCell ref="A1:B1"/></mergeCells></worksheet>',
    }
    out = BytesIO()
    with ZipFile(out, "w", compression=ZIP_STORED) as archive:
        for name, body in sorted(parts.items()):
            part = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            part.create_system = 0    # byte-identical across CI operating systems
            part.external_attr = 0o600 << 16
            archive.writestr(part, body.encode("utf-8"))
    return out.getvalue()


class XlsxDryRun(unittest.TestCase):
    def test_positive_citation_oracle_only_for_the_synthetic_workbook(self):
        data = synthetic_workbook()
        self.assertEqual(sha256(data).hexdigest(), FIXTURE_SHA256)
        with ZipFile(BytesIO(data)) as archive:
            workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
            rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            declaration = workbook.find(f".//{{{MAIN}}}sheet")
            relationship = rels.find(f"{{{REL}}}Relationship")
            self.assertEqual((declaration.get("name"), declaration.get(f"{{{OFFICE}}}id")),
                             ("项目", "rId1"))
            self.assertEqual((relationship.get("Id"), relationship.get("Target"), relationship.get("TargetMode")),
                             ("rId1", "worksheets/sheet1.xml", None))
            sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        cells = {c.get("r"): c for c in sheet.findall(f".//{{{MAIN}}}c")}
        plain = {address: c.findtext(f"{{{MAIN}}}is/{{{MAIN}}}t") for address, c in cells.items()}
        self.assertEqual([(plain[f"A{i}"], plain[f"B{i}"]) for i in (3, 4, 5)],
                         [("T01", "通过"), ("T02", "通过"), ("T03", "待办")])
        self.assertEqual(sheet.find(f".//{{{MAIN}}}mergeCell").get("ref"), "A1:B1")
        self.assertNotIn("B1", cells)
        self.assertEqual(cells["C5"].findtext(f"{{{MAIN}}}f"), "COUNTA(A3:A5)")
        self.assertIsNone(cells["C5"].find(f"{{{MAIN}}}v"))
        # A cell ref is part of the record; line/byte offset of flattened CSV
        # cannot substitute for sheet+cell identity.
        actual = [("fixture.xlsx", declaration.get("name"), f"A{i}", f"B{i}", plain[f"A{i}"],
                   plain[f"B{i}"], FIXTURE_SHA256) for i in (3, 4, 5) if plain[f"B{i}"] == "通过"]
        self.assertEqual(actual, [
            ("fixture.xlsx", "项目", "A3", "B3", "T01", "通过", FIXTURE_SHA256),
            ("fixture.xlsx", "项目", "A4", "B4", "T02", "通过", FIXTURE_SHA256),
        ])

    def test_current_product_intake_contract_is_still_text_only(self):
        data = synthetic_workbook()
        with TemporaryDirectory(prefix="dot-xlsx-dry-") as raw:
            work = Path(raw)
            fixture = work / "fixture.xlsx"
            fixture.write_bytes(data)
            with patch("server.ask_model", side_effect=AssertionError("no model allowed")), \
                    running_service(work / "offline.sqlite") as port:
                self.assertEqual(request(port, "/api/config")["file_types"],
                                 [".csv", ".json", ".log", ".md", ".tsv", ".txt"])
                task = request(port, "/api/tasks", {"instruction": "Synthetic file", "expected": 2},
                               status=201)["batch_id"]
                path = "/api/tasks/" + task
                before = request(port, path)
                with self.assertRaisesRegex(ClientError, "不是支持的 UTF-8 文本格式"):
                    LocalAPI(port).upload(task, fixture)
                encoded = b64encode(data).decode()
                for name, reason in (("fixture.xlsx", "只支持 UTF-8 文本"),
                                     ("fixture.txt", "UTF-8 文本")):
                    with self.subTest(name=name):
                        rejected = request(port, path + "/files", {
                            "event_id": "synthetic-workbook", "filename": name, "data": encoded,
                        }, status=400)
                        self.assertIn(reason, rejected["error"])
                        self.assertEqual(request(port, path), before)
                        self.assertEqual(request(port, "/api/assistant")["alerts"], [])
                after = request(port, path + "/files", {
                    "event_id": "synthetic-workbook", "filename": "text-control.txt",
                    "data": b64encode(b"synthetic text control\n").decode(),
                })
                self.assertEqual((after["state"], after["ready"]), ("collecting", 1))
            self.assertEqual(fixture.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
