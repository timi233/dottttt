"""Synthetic OOXML evidence only; never parse a caller-supplied workbook."""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from desktop import ClientError, LocalAPI
from evidence.desktop.installed_chronology import request
from evidence.office import installed_xlsx
from evidence.office.xlsx_fixture import (
    CONTENT, FIXTURE_SHA256, FLAT_SHA256, MAIN, OFFICE, REL, synthetic_workbook,
)
from test_task_alerts import running_service


class XlsxReadiness(unittest.TestCase):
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

    def test_opt_in_accepts_workbook_not_renamed_as_text(self):
        data = synthetic_workbook(flat=True)
        self.assertEqual(sha256(data).hexdigest(), FLAT_SHA256)
        with TemporaryDirectory(prefix="dot-xlsx-dry-") as raw:
            work = Path(raw)
            fixture = work / "fixture.xlsx"
            fixture.write_bytes(data)
            with patch("server.ask_model", side_effect=AssertionError("no model allowed")), \
                    running_service(work / "offline.sqlite") as port:
                self.assertIn(".xlsx", request(port, "/api/config")["file_types"])
                task = request(port, "/api/tasks", {"instruction": installed_xlsx.QUESTION, "expected": 2},
                               status=201)["batch_id"]
                path = "/api/tasks/" + task
                before = request(port, path)
                encoded = b64encode(data).decode()
                request(port, path + "/files", {"event_id": "synthetic-workbook", "filename": "fixture.txt",
                                               "data": encoded}, status=400)
                self.assertEqual(request(port, path), before)
                self.assertEqual(request(port, "/api/assistant")["alerts"], [])
                after = LocalAPI(port).upload(task, fixture)
                self.assertEqual((after["state"], after["ready"]), ("collecting", 1))
            self.assertEqual(fixture.read_bytes(), data)

    def test_explicit_query_returns_cell_sources_and_retains_original_bytes(self):
        with TemporaryDirectory(prefix="dot-xlsx-restart-") as raw:
            db = Path(raw) / "offline.sqlite"
            with patch("server.ask_model", side_effect=AssertionError("no model allowed")):
                with running_service(db) as port:
                    receipt = installed_xlsx.collect(port)
                    task = receipt[0].rsplit("/", 1)[1]
                    client = LocalAPI(port)
                    self.assertEqual(client.download_workbook(task, 0, FLAT_SHA256),
                                     synthetic_workbook(flat=True))
                    with self.assertRaisesRegex(ClientError, "校验失败"):
                        client.download_workbook(task, 0, FIXTURE_SHA256)
                with running_service(db) as port:
                    installed_xlsx.verify_restart(port, receipt)


if __name__ == "__main__":
    unittest.main()
