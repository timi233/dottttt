"""Cold ordinary HTTP result reads must agree with the current offline reader.

Use real registered files and SQLite receipts. Simulate a *reader upgrade*
only, without changing the database, manufacturing a receipt or using a model.
"""
from base64 import b64encode
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from attachment_typed_field import FieldCheck, check_typed_field
from test_fresh_offline_task_acceptance import Document, Workbook, local, mixed_cases, verdict
from test_task_alerts import running_service


class SavedMixedReport(TestCase):
    def check_reopening(self, *, stock):
        trials = mixed_cases(stock=stock)
        db = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        snapshots = []
        with running_service(db) as port:
            code, owner = local(port, "/api/assistant/threads", {"title":"验收"})
            self.assertEqual(code, 200)
            collection = "/api/assistant/threads/" + owner["id"] + "/attachment-batches"
            for trial in trials:
                rid = uuid4().hex
                code, receipt = local(port, collection, {"request_id":rid, "instruction":trial.question,
                    "expected":len(trial.originals), "files":trial.manifest})
                self.assertEqual(code, 201)
                task = "/api/tasks/" + receipt["batch_id"]
                for i, (name, raw) in enumerate(trial.originals):
                    code, _ = local(port, task + "/files", {"event_id":f"{rid}:{i}",
                        "filename":name, "data":b64encode(raw).decode()})
                    self.assertEqual(code, 200)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    code, status = local(port, task)
                    self.assertEqual(code, 200)
                    if status["state"] in ("complete", "failed"):
                        break
                    sleep(.02)
                self.assertEqual(status["state"], "complete")
                self.assertEqual(verdict(trial, status["result"]), "strict_usable")
                code, markdown = local(port, task + "/result.md")
                self.assertEqual(code, 200)
                self.assertIn(status["result"]["text"].encode(), markdown)
                snapshots.append((trial, task, status["result"], markdown))

        def persisted():
            with closing(sqlite3.connect(db)) as conn:
                return conn.execute("SELECT id, outcome, result FROM workbench_tasks ORDER BY id").fetchall()

        before = persisted()
        with running_service(db) as port:
            for trial, task, result, markdown in snapshots:
                # A current reader might no longer certify the older text,
                # or might now refuse to certify these bytes altogether.
                for decision in (FieldCheck("different", "新版核对文字。"), FieldCheck("unsupported", "")):
                    with self.subTest(trial=trial.label, decision=decision.kind):
                        with patch("attachment_typed_field.check_typed_field", return_value=decision) as reader:
                            code, status = local(port, task)
                            self.assertEqual((code, status["state"], status["result"]), (200, "failed", None))
                            self.assertEqual(local(port, task + "/result.md")[0], 409)
                            self.assertEqual(reader.call_count, 2)
                            for call in reader.call_args_list:
                                field, registered = call.args
                                self.assertEqual(field, trial.expected.field)
                                self.assertEqual(tuple((name,raw) for name,raw,_ in registered), trial.originals)
                                self.assertEqual(call.kwargs["sealed_manifest"],
                                                 tuple((m["filename"], m["sha256"]) for m in trial.manifest))
                with patch("attachment_typed_field.check_typed_field", wraps=check_typed_field) as reader:
                    self.assertEqual(local(port, task)[1]["result"], result)
                    self.assertEqual(local(port, task + "/result.md"), (200, markdown))
                    self.assertEqual(reader.call_count, 2)
        self.assertEqual(before, persisted())
        model.assert_not_called()

    def test_stdlib_exact_report_required_on_each_read(self):
        self.check_reopening(stock=False)

    @skipUnless(Document is not None and Workbook is not None, "stock Office writers not installed")
    def test_stock_exact_report_required_on_each_read(self):
        self.check_reopening(stock=True)
