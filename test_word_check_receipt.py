"""Exact, scoped read of saved local Word-check commits; never new jobs."""
import json
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from desktop import LocalAPI
from server import Problem, Workbench
from test_docx_evidence import finish, item
from test_task_alerts import running_service
from test_word_check_reuse import BLUR, MANIFEST, ORIGINALS, REQUEST, request, wait_complete


INSTRUCTION = "逐份查 Word 原文字段：「负责人」"
UNCONFIRMED = {"error": "尚未能确认这次核对已保存。"}


def tag(source, instruction=INSTRUCTION, manifest=MANIFEST):
    witness = ["word-check/1", source, instruction, [[f["filename"], f["sha256"]] for f in manifest]]
    return sha256(json.dumps(witness, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def receipt(port, source, hint=None, *, site="same-origin", origin=None):
    headers = {} if hint is None else {"X-Word-Check-Receipt": hint}
    headers["Sec-Fetch-Site"] = site
    if origin is not None:
        headers["Origin"] = origin
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request("GET", "/api/tasks/" + source + "/word-check", headers=headers)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read()), reply.getheader("Cache-Control"), reply.getheader("Access-Control-Allow-Origin")


def create(wb):
    source = wb.new({"expected": 3, "instruction": BLUR})["batch_id"]
    for i, raw in enumerate(ORIGINALS, 1):
        wb.upload(source, item("同名.docx", raw, i))
    assert finish(wb, source)["word_check_available"]
    return source


class WordCheckReceipt(TestCase):
    def test_exact_same_origin_lookup_after_restart_and_no_unrelated_view(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as model:
            db = Path(tmp) / "qa.sqlite"
            with closing(Workbench(db)) as wb:
                source, unrelated = create(wb), create(wb)
                before = wb.status(source)
            with running_service(db, model="unused") as port:
                self.assertEqual(receipt(port, source, tag(source))[:2], (404, UNCONFIRMED))
                code, created = request(port, "/api/tasks/" + source + "/word-check", REQUEST)
                self.assertEqual(code, 200)
                child = created["batch_id"]
                saved = wait_complete(LocalAPI(port), child)
            with running_service(db) as port:
                self.assertEqual(receipt(port, source, tag(source)), (200, saved, "no-store", None))
                self.assertEqual(receipt(port, unrelated, tag(source))[:2], (404, UNCONFIRMED))
                self.assertEqual(receipt(port, source, tag(source, manifest=MANIFEST[::-1]))[:2], (404, UNCONFIRMED))
                self.assertEqual(receipt(port, source, tag(source, instruction=INSTRUCTION + "？"))[:2], (404, UNCONFIRMED))
                self.assertEqual(receipt(port, source, tag(source), site="same-site")[0], 403)
                self.assertEqual(receipt(port, source)[0], 403)
                self.assertEqual(receipt(port, source, tag(source), origin="https://not-local.invalid")[0], 403)
                self.assertEqual(LocalAPI(port).task(source), before)
                self.assertEqual(len(LocalAPI(port).tasks()), 3)
            model.assert_not_called()

    def test_metadata_read_cannot_create_job_and_rejects_mismatched_child(self):
        with TemporaryDirectory() as tmp, closing(Workbench(Path(tmp) / "qa.sqlite")) as wb:
            source = create(wb)
            child = wb.word_check(source, REQUEST)["batch_id"]
            expected = finish(wb, child)
            trace = []
            with wb.lock:
                wb.db.set_trace_callback(trace.append)
                try:
                    view = wb.word_check_receipt(source, tag(source))
                finally:
                    wb.db.set_trace_callback(None)
            self.assertEqual(view, expected)
            self.assertFalse(any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "BEGIN IMMEDIATE"))
                                 for sql in trace), trace)
            checks = [sql for sql in trace if " AS raw " in sql]
            self.assertEqual(len(checks), 2)
            self.assertIn(f"batch_id='{source}'", checks[0])
            self.assertIn(f"batch_id='{child}'", checks[1])
            self.assertEqual(wb.db.execute("SELECT count(*) FROM outbox").fetchone()[0], 2)
            self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 2)
            altered = bytes([ORIGINALS[1][0] ^ 1]) + ORIGINALS[1][1:]
            self.assertEqual(len(altered), len(ORIGINALS[1]))
            for scope, event in ((source, "2"), (child, "word-check:2")):
                with self.subTest(scope=scope):
                    wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id=?", (altered, scope, event))
                    with self.assertRaises(Problem) as corrupted:
                        wb.word_check_receipt(source, tag(source))
                    self.assertEqual((corrupted.exception.status, corrupted.exception.text), (404, UNCONFIRMED["error"]))
                    wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id=?",
                                  (ORIGINALS[1], scope, event))
                    self.assertEqual(wb.word_check_receipt(source, tag(source)), expected)
            wb.db.execute("UPDATE files SET digest=? WHERE batch_id=? AND event_id='word-check:2'", ("f" * 64, child))
            with self.assertRaises(Problem) as denied:
                wb.word_check_receipt(source, tag(source))
            self.assertEqual((denied.exception.status, denied.exception.text), (404, UNCONFIRMED["error"]))
