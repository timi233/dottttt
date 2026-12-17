"""Local consented field follow-up: immutable originals without re-upload."""
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import LocalAPI
from openqa_publication import ATTACHMENT_WITHHELD_MODE
from server import FILE_LIMIT, Problem, Workbench
from test_docx_evidence import document, finish, item
from test_task_alerts import running_service


BLUR = "请总结这批 Word 文档，并推断交接风险"
VALUES = ("负责人：合成甲", "负责人　：合成乙", "负责人：合成丙")
ORIGINALS = tuple(document("说明", "", value) for value in VALUES)
MANIFEST = [{"filename": "同名.docx", "sha256": sha256(raw).hexdigest()} for raw in ORIGINALS]
REQUEST = {"field": "负责人", "files": MANIFEST}


def request(port, path, payload, *, origin=True, fetch_site=None, method="POST"):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{port}"
        if fetch_site:
            headers["Sec-Fetch-Site"] = fetch_site
        body = json.dumps(payload) if type(payload) is dict else payload
        conn.request(method, path, body.encode("utf-8"), headers)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())


def wait_complete(api, key):
    until = monotonic() + 5
    while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < until:
        sleep(.025)
    return row


class WordCheckReuse(TestCase):
    def test_same_origin_creates_one_exact_child_using_stored_sources_across_restart(self):
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as provider:
            db = Path(tmp) / "qa.sqlite"
            with running_service(db, model="configured-but-unused") as port:
                api = LocalAPI(port)
                source = api.create(BLUR, 3)["batch_id"]
                for i, raw in enumerate(ORIGINALS, 1):
                    api.request(api.path(source) + "/files", item("同名.docx", raw, i))
                before = wait_complete(api, source)
                self.assertEqual(before["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
                self.assertTrue(before["word_check_available"])
                path = api.path(source) + "/word-check"
                for expected, payload, origin, site in (
                        (403, REQUEST, False, None),
                        (403, REQUEST, True, "same-site"),
                        (400, '{"field":"负责人","field":"另一字段","files":[]}', True, None),
                        (400, REQUEST | {"field": "负责人」然后总结"}, True, None),
                        (400, REQUEST | {"path": "/not/read"}, True, None),
                        (409, REQUEST | {"files": MANIFEST[::-1]}, True, None)):
                    code, _ = request(port, path, payload, origin=origin, fetch_site=site)
                    self.assertEqual(code, expected)
                self.assertEqual(len(api.tasks()), 1)

            with running_service(db, model="configured-but-unused") as port:
                api = LocalAPI(port)
                self.assertEqual(api.task(source), before)
                code, receipt = request(port, path, REQUEST, fetch_site="same-origin")
                self.assertEqual(code, 200)
                child = receipt["batch_id"]
                self.assertNotEqual(child, source)
                self.assertEqual(receipt["word_check_source"], source)
                self.assertEqual(receipt["instruction"], "逐份查 Word 原文字段：「负责人」")
                self.assertEqual(receipt["ready"], 3)
                after = wait_complete(api, child)
                self.assertEqual(after["state"], "complete")
                self.assertEqual(after["result"]["files"], MANIFEST)
                self.assertEqual(after["result"]["word_citations"], {
                    "task_id": child, "sources": [
                        {"attachment": i, "paragraph": 3, "quote": value, "sha256": manifest["sha256"]}
                        for i, (value, manifest) in enumerate(zip(VALUES, MANIFEST, strict=True), 1)]})
                self.assertEqual(api.task(source), before)
                self.assertEqual(len(api.tasks()), 2)

            with running_service(db) as port:
                api = LocalAPI(port)
                code, replay = request(port, path, REQUEST, fetch_site="same-origin")
                self.assertEqual(code, 200)
                self.assertEqual(replay, after)
                self.assertEqual(api.task(source), before)
                self.assertEqual(len(api.tasks()), 2)
                self.assertIn(f"正文第 3 段：{VALUES[1]}", api.preview_source(child, 1))
                self.assertIn(f"正文第 3 段：{VALUES[1]}", api.preview_source(source, 1))
                self.assertEqual(request(port, api.path(child) + "/word-check", REQUEST)[0], 409)
            with closing(Workbench(db)) as wb:
                self.assertEqual(wb.db.execute("SELECT count(*) FROM assistant_task_alerts").fetchone()[0], 2)
                self.assertIn(VALUES[1].encode(), wb.export_result(child))
                self.assertNotIn(VALUES[1].encode(), wb.export_result(source))
            provider.assert_not_called()

    def test_dirty_source_or_late_insert_failure_does_not_create_any_partial_task(self):
        with TemporaryDirectory() as tmp, closing(Workbench(Path(tmp) / "data.sqlite")) as wb:
            source = wb.new({"instruction": BLUR, "expected": 3})["batch_id"]
            for i, raw in enumerate(ORIGINALS, 1):
                wb.upload(source, item("同名.docx", raw, i))
            original = finish(wb, source)
            self.assertTrue(original["word_check_available"])

            def counts():
                return tuple(wb.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                             for table in ("files", "batches", "outbox", "workbench_tasks", "workbench_word_checks"))

            before = counts()
            for damaged in (b"changed", b"x" * (FILE_LIMIT + 1)):
                wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id='2'", (damaged, source))
                with self.assertRaises(Problem) as mismatch:
                    wb.word_check(source, REQUEST)
                self.assertEqual(mismatch.exception.status, 409)
                self.assertEqual(counts(), before)

            wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id='2'", (ORIGINALS[1], source))
            wb.db.execute("""CREATE TRIGGER synthetic_copy_failure BEFORE INSERT ON files
                WHEN NEW.event_id='word-check:2' BEGIN SELECT raise(ABORT,'synthetic failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                wb.word_check(source, REQUEST)
            self.assertEqual(counts(), before)
            self.assertEqual(wb.status(source), original)
            wb.db.execute("DROP TRIGGER synthetic_copy_failure")
            child = wb.word_check(source, REQUEST)["batch_id"]
            self.assertEqual(finish(wb, child)["state"], "complete")

    def test_mixed_or_reserved_sources_cannot_be_reused(self):
        with TemporaryDirectory() as tmp, closing(Workbench(Path(tmp) / "data.sqlite")) as wb:
            mixed = wb.new({"instruction": BLUR, "expected": 2})["batch_id"]
            wb.upload(mixed, item("同名.docx", ORIGINALS[0], 1))
            wb.upload(mixed, item("其他.txt", b"other", 2))
            self.assertNotIn("word_check_available", finish(wb, mixed))
            with self.assertRaises(Problem) as denied:
                wb.word_check(mixed, {"field": "负责人", "files": MANIFEST[:2]})
            self.assertEqual(denied.exception.status, 409)
            local = wb.new({"instruction": BLUR, "expected": 1})["batch_id"]
            wb.upload(local, item("同名.docx", ORIGINALS[0], 1))
            self.assertTrue(finish(wb, local)["word_check_available"])
            # Ordinary intake would never accept this reservation. Pin the
            # guard on the saved row without enabling phone or transport.
            wb.db.execute("""INSERT INTO native_attachment_reservations
                SELECT id,scope,'other-thread',1,zeroblob(32),zeroblob(32) FROM batches WHERE id=?""", (local,))
            self.assertNotIn("word_check_available", wb.status(local))
            with self.assertRaises(Problem) as denied:
                wb.word_check(local, {"field": "负责人", "files": MANIFEST[:1]})
            self.assertEqual(denied.exception.status, 409)
            self.assertEqual(len(wb.tasks()["tasks"]), 2)
