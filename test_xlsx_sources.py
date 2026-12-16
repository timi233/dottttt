"""Desktop spreadsheet original/intake boundaries; literal synthetic data only."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote

from assistant_store import AssistantStore
from evidence.office.xlsx_fixture import synthetic_workbook
from mobile_backend_local import bind_local_status_backend
from mobile_grants import MobileGrantStore
from mobile_sessions import MobileSessionStore
from mobile_source_preview import LocalMobileSourcePreview
from server import FILE_LIMIT, Problem, Workbench, text_file
from test_server import live
from xlsx_query import EXAMPLE


class XlsxDesktopSources(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.dir / "local.sqlite"
        self.raw = synthetic_workbook()
        self.digest = sha256(self.raw).hexdigest()
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("model is forbidden")))

    def call(self, port, path, payload=None, *, status=200, origin=None, site=None):
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = f"http://127.0.0.1:{port}" if origin is True else origin
        if site is not None:
            headers["Sec-Fetch-Site"] = site
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET" if payload is None else "POST", path,
                         None if payload is None else json.dumps(payload).encode(), headers)
            res = conn.getresponse()
            raw = res.read()
            body = json.loads(raw) if res.headers["Content-Type"].startswith("application/json") else raw
            self.assertEqual(status, res.status, body)
            return body, res.headers

    def task(self, port, count):
        row, _ = self.call(port, "/api/tasks", {"instruction": "核对这批合成材料", "expected": count}, status=201)
        return "/api/tasks/" + row["batch_id"]

    @staticmethod
    def upload(i, name, data):
        return {"event_id": str(i), "filename": name, "data": b64encode(data).decode()}

    def finish(self, read):
        until = monotonic() + 5
        while monotonic() < until:
            row = read()
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], "complete", row)
                return row
            sleep(.02)
        self.fail("no result")

    def test_rejected_workbook_does_not_consume_the_event_or_attachment_slot(self):
        with live(self.db, model="synthetic") as port:
            config, _ = self.call(port, "/api/config")
            self.assertIn(".xlsx", config["file_types"])
            task = self.task(port, 2)
            for name, body, status in (
                ("not-ooxml.xlsx", b"plain text mislabeled", 400),
                ("renamed.txt", self.raw, 400),
                ("restricted.xls", self.raw, 400),
                ("restricted.xlsm", self.raw, 400),
                ("oversized.xlsx", b"x" * (FILE_LIMIT + 1), 413),
            ):
                with self.subTest(name=name):
                    self.call(port, task + "/files", self.upload(1, name, body), status=status)
                    row, _ = self.call(port, task)
                    self.assertEqual((row["state"], row["ready"], row["files"]), ("collecting", 0, []))
            after, _ = self.call(port, task + "/files", self.upload(1, "项目.xlsx", self.raw))
            self.assertEqual((after["state"], after["ready"]), ("collecting", 1))
            self.assertEqual(after["files"][0]["sha256"], self.digest)
        self.model.assert_not_called()

    def test_original_is_explicit_same_origin_attachment_not_text_or_inline_content(self):
        name = "项目%20号.XLSX"
        with live(self.db, model="synthetic") as port:
            task = self.task(port, 2)
            info = task + "/sources/0"
            binary = info + "/download"
            second = task + "/sources/1"
            self.call(port, task + "/files", self.upload(1, name, self.raw))
            self.call(port, info, {}, origin=True, status=409)
            self.call(port, binary, {}, origin=True, status=409)
            self.call(port, task + "/files", self.upload(2, "text.txt", b"plain control"))
            result = self.finish(lambda: self.call(port, task)[0])["result"]
            self.assertEqual(result["files"], [{"filename": name, "sha256": self.digest},
                                                {"filename": "text.txt", "sha256": sha256(b"plain control").hexdigest()}])
            self.assertNotIn("T01", result["text"])   # no unrequested derived content
            self.assertNotIn("待办", result["text"])
            self.assertEqual(self.call(port, second, {}, origin=True)[0], {"text": "plain control"})
            self.call(port, second + "/download", {}, origin=True, status=415)
            for endpoint in (info, binary):
                self.call(port, endpoint, status=404)   # no address bar or implicit download
                self.call(port, endpoint, {}, status=403)
                self.call(port, endpoint, {}, origin="null", status=403)
                self.call(port, endpoint, {}, origin=True, site="same-site", status=403)
                self.call(port, endpoint, {"name": "caller-has-no-choice.xlsx"}, origin=True, status=400)
            meta, _ = self.call(port, info, {}, origin=True, site="same-origin")
            self.assertEqual(meta, {"kind": "xlsx", "filename": name, "size": len(self.raw), "sha256": self.digest})
            saved, headers = self.call(port, binary, {}, origin=True, site="same-origin")
            self.assertEqual(saved, self.raw)
            self.assertEqual(headers["Content-Type"], "application/octet-stream")
            self.assertEqual(headers["Content-Length"], str(len(self.raw)))
            disposition = headers["Content-Disposition"]
            self.assertTrue(disposition.startswith("attachment; filename=original.xlsx; filename*=UTF-8''"), disposition)
            self.assertEqual(unquote(disposition.split("UTF-8''", 1)[1]), name)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        with live(self.db) as port:
            self.assertEqual(self.call(port, info, {}, origin=True)[0], meta)
            self.assertEqual(self.call(port, binary, {}, origin=True)[0], saved)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id='1'",
                           (self.raw + b"changed", task.rsplit("/", 1)[1]))
            for endpoint in (info, binary):
                self.call(port, endpoint, {}, origin=True, status=409)
        self.model.assert_not_called()

    def test_cell_scope_is_the_completed_literal_receipt_and_original_workbook(self):
        expected = {"A3": "T01", "B3": "通过", "A4": "T02", "B4": "通过"}
        name = "合成.xlsx"

        def start(port, instruction, count=1):
            row, _ = self.call(port, "/api/tasks", {"instruction": instruction, "expected": count}, status=201)
            task = "/api/tasks/" + row["batch_id"]
            endpoint = task + "/sources/0/cell"
            self.call(port, endpoint, {"cell": "A3"}, origin=True, status=409)
            self.call(port, endpoint + "s", {}, origin=True, status=409)
            self.call(port, task + "/files", self.upload(1, name, self.raw))
            if count > 1:
                self.call(port, task + "/files", self.upload(2, "other.txt", b"text"))
            return task, self.finish(lambda: self.call(port, task)[0])["result"]

        with live(self.db, model="synthetic") as port:
            task, result = start(port, EXAMPLE)
            key = task.rsplit("/", 1)[1]
            proof = {"task_id": key, "attachment": 1, "sheet": "项目", "sha256": self.digest,
                     "cells": list(expected)}
            self.assertEqual(result["xlsx_citations"], proof)
            endpoint = task + "/sources/0/cell"
            for address, value in expected.items():
                data, headers = self.call(port, endpoint, {"cell": address}, origin=True, site="same-origin")
                self.assertEqual(data, {"kind": "xlsx-cell", "task_id": key, "attachment": 1,
                                        "filename": name, "sha256": self.digest, "sheet": "项目",
                                        "cell": address, "value": value})
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertNotIn("Content-Disposition", headers)
            batch_endpoint = endpoint + "s"
            batch_expected = {"kind": "xlsx-cells", "task_id": key, "attachment": 1, "filename": name,
                              "sha256": self.digest, "sheet": "项目",
                              "cells": [{"cell": address, "value": value} for address, value in expected.items()]}
            # Multiple cells must use one verified parse, not one parse per cell.
            from xlsx_query import read_workbook
            with patch("xlsx_query.read_workbook", wraps=read_workbook) as parse:
                data, headers = self.call(port, batch_endpoint, {}, origin=True, site="same-origin")
                parse.assert_called_once_with(self.raw)
            self.assertEqual(data, batch_expected)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn("Content-Disposition", headers)
            self.call(port, endpoint, status=404)
            self.call(port, batch_endpoint, status=404)
            self.call(port, batch_endpoint, {"cells": ["A5"]}, origin=True, status=400)
            self.call(port, task + "/sources/1/cells", {}, origin=True, status=404)
            for origin, site in ((None, None), ("null", None), (True, "same-site")):
                self.call(port, batch_endpoint, {}, origin=origin, site=site, status=403)
                self.call(port, endpoint, {"cell": "A3"}, origin=origin, site=site, status=403)
            for payload in ({}, {"cell": "A3", "sheet": "其他"}, {"cell": 3}, {"cell": "XFE1"},
                            {"cell": "A1048577"}, {"cell": "a3"}, {"cell": "项目!A3"}, {"cell": "A3\n"}):
                self.call(port, endpoint, payload, origin=True, status=400)
            for address in ("A5", "B1", "C5"):  # unmatched, merged alias, formula
                self.call(port, endpoint, {"cell": address}, origin=True, status=404)
            self.call(port, task + "/sources/1/cell", {"cell": "A3"}, origin=True, status=404)
            for question, count in ((EXAMPLE.replace("通过", "不存在"), 1),
                                    (EXAMPLE.replace("B 列", "C 列"), 1),
                                    ("概括附件", 1), (EXAMPLE, 2)):
                other, plain = start(port, question, count)
                self.assertNotIn("xlsx_citations", plain)
                self.call(port, other + "/sources/0/cell", {"cell": "A3"}, origin=True, status=404)
                self.call(port, other + "/sources/0/cells", {}, origin=True, status=404)

        def rewrite(saved):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",
                           (json.dumps(saved, ensure_ascii=False), key))

        with live(self.db, model="synthetic") as port:
            self.assertEqual(self.call(port, endpoint, {"cell": "A4"}, origin=True)[0]["value"], "T02")
            self.assertEqual(self.call(port, batch_endpoint, {}, origin=True)[0], batch_expected)
            # Injected display text does not supply either the receipt address or its raw value.
            rewrite({**result, "text": "项目!A3 原值：不是原文。项目!A5 原值：不应提供。"})
            self.assertEqual(self.call(port, endpoint, {"cell": "A3"}, origin=True)[0]["value"], "T01")
            self.call(port, endpoint, {"cell": "A5"}, origin=True, status=404)
            self.assertEqual(self.call(port, batch_endpoint, {}, origin=True)[0], batch_expected)
            for bad_proof, address in (({**proof, "task_id": "f" * 32}, "A3"),
                                       ({**proof, "attachment": 2}, "A3"),
                                       ({**proof, "sheet": "其他"}, "A3"),
                                       ({**proof, "cells": list(reversed(proof["cells"]))}, "A3"),
                                       ({**proof, "cells": [*proof["cells"], "A5"]}, "A5"),
                                       ({**proof, "cells": [*proof["cells"], "C5"]}, "C5")):
                rewrite({**result, "xlsx_citations": bad_proof})
                self.call(port, endpoint, {"cell": address}, origin=True, status=409)
                self.call(port, batch_endpoint, {}, origin=True, status=409)
            rewrite({k: v for k, v in result.items() if k != "xlsx_citations"})
            self.call(port, endpoint, {"cell": "A3"}, origin=True, status=404)
            self.call(port, batch_endpoint, {}, origin=True, status=404)
            unchanged, _ = self.call(port, task + "/sources/0/download", {}, origin=True)
            self.assertEqual(unchanged, self.raw)
            rewrite(result)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE files SET content=? WHERE batch_id=?", (self.raw + b"changed", key))
            self.call(port, endpoint, {"cell": "A3"}, origin=True, status=409)
            self.call(port, batch_endpoint, {}, origin=True, status=409)
        self.model.assert_not_called()

    def test_mobile_preview_and_task_scope_do_not_project_spreadsheet_data(self):
        assistant = self.enterContext(closing(AssistantStore(self.db)))
        wb = self.enterContext(closing(Workbench(self.db)))
        scope = "synthetic_scope"
        sessions = MobileSessionStore(self.dir / "mobile.sqlite", scope)
        grants = MobileGrantStore(sessions)
        lane = LocalMobileSourcePreview(grants, assistant=assistant, workbench=wb)
        pending = sessions.claim_invite(sessions.new_invite())
        confirmation = sessions.pending_pair()
        self.assertTrue(sessions.approve_pair(confirmation.pair_id, confirmation.comparison_code))
        phone = sessions.redeem_claim(pending.claim_secret)
        desktop_xlsx = wb.new({"instruction": "synthetic workbook", "expected": 1})["batch_id"]
        desktop_text = wb.new({"instruction": "synthetic text", "expected": 1})["batch_id"]
        wb.upload(desktop_xlsx, self.upload(1, "upper-case.XLSX", self.raw))
        wb.upload(desktop_text, self.upload(1, "text.txt", b"plain control"))
        for key in (desktop_xlsx, desktop_text):
            self.finish(lambda: wb.status(key))
        allowed = frozenset({desktop_xlsx, desktop_text})
        self.assertTrue(grants.replace(phone.device_id, task_ids=allowed))
        backend = bind_local_status_backend(workspace_scope=scope, assistant=assistant, workbench=wb)
        self.assertIsNone(backend.task(scope, desktop_xlsx))
        self.assertEqual([row["batch_id"] for row in backend.tasks(scope, allowed)["tasks"]], [desktop_text])
        alerts = backend.dashboard(scope, frozenset(), allowed)["alerts"]
        self.assertEqual([row["task_id"] for row in alerts], [desktop_text])
        with patch.object(wb, "preview_source", side_effect=AssertionError("desktop XLSX read bypass")) as preview:
            self.assertFalse(lane.approve(phone.device_id, desktop_xlsx, 0, self.digest, confirmed=True))
            self.assertIsNone(lane.preview(phone.session_secret, desktop_xlsx, 0, trusted_origin=True))
            preview.assert_not_called()
        with self.assertRaises(Problem) as denied:
            wb.preview_source(desktop_xlsx, 0)
        self.assertEqual(denied.exception.status, 415)
        with self.assertRaises(Problem):
            text_file("upper-case.XLSX", self.raw)   # unchanged mobile text intake codec
        text_digest = sha256(b"plain control").hexdigest()
        self.assertTrue(lane.approve(phone.device_id, desktop_text, 0, text_digest, confirmed=True))
        self.assertEqual(lane.preview(phone.session_secret, desktop_text, 0, trusted_origin=True),
                         {"text": "plain control"})
        self.model.assert_not_called()

    def test_actual_native_intake_refuses_valid_workbook_even_under_text_allowlist_names(self):
        from test_mobile_first_party_attachments import NativeAttachmentAdmissionTest

        # Use the existing first-party native admission fixture and real grant;
        # no phone, browser, external port or fake parser is involved.
        fixture = NativeAttachmentAdmissionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture._open()
        phone, task = fixture.pair(), fixture.task()
        grant = fixture.grant(phone, task)
        self.assertIsNotNone(grant)
        with patch.object(fixture.workbench, "_apply_native_attachment",
                          side_effect=AssertionError("a workbook reached native write")) as write:
            for name in ("项目.xlsx", "项目.XLSX", "项目.log", "项目.txt"):
                with self.subTest(name=name):
                    self.assertIsNone(fixture.send(phone, task, grant, doc=(name, self.raw)))
            write.assert_not_called()
        self.assertEqual(fixture.count(task), (0, 0, 1, 0))
        self.assertIsNotNone(fixture.send(phone, task, grant))
        self.assertEqual(fixture.count(task), (1, 0, 1, 0))
