"""Independent R75 exact-original navigation acceptance, not model evaluation.

Synthetic stock Word table originals only. The ordinary HTTP/SQLite service
and worker run unmocked; no document app, download from the Internet, model
request or user device. Keep R74 questions, fixtures and answer scorer intact.
"""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main, skipUnless
from unittest.mock import patch
from uuid import uuid4

from test_fresh_offline_task_acceptance import local, mixed_cases, verdict
from test_task_alerts import running_service

try:
    import docx
    import openpyxl
except ImportError:
    docx = openpyxl = None

# The product's existing narrow table reader accepts the exact stock
# python-docx 1.2.0 package layout. Do not silently substitute a paragraph
# and label the result Word-table source-opening acceptance.
STOCK_WORD = docx is not None and docx.__version__ == "1.2.0"
STOCK_MIXED = STOCK_WORD and openpyxl is not None


def make_tables(value, unrelated):
    # New independent source layout, not a modification of the R74 gold
    # cases: repeated near-match in the first table, real field in the
    # second table's fourth physical row, and unrelated cells after it.
    rows = (
        (("字段", "值"), ("旧核封号", value), ("检查站", unrelated)),
        (("Field", "Value"), ("封箱站", unrelated), ("备选核封号", value),
         ("核封号", value), ("旁注", unrelated)),
    )
    document = docx.Document()
    for group in rows:
        table = document.add_table(rows=len(group), cols=2)
        for row, (label, literal) in zip(table.rows, group, strict=True):
            row.cells[0].text = label
            row.cells[1].text = literal
    buf = BytesIO()
    document.save(buf)
    return buf.getvalue()


class WordTableSourceAcceptance(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory(prefix="word-source-accept-"))) / "fixture.sqlite"
        self.provider = self.enterContext(patch("server.ask_model",
                                               side_effect=AssertionError("offline source read must not call model")))
        self.native_model = self.enterContext(patch("attachment_model_owner.originals",
                                                  side_effect=AssertionError("source read must not seek model consent")))
        self.addCleanup(self.provider.assert_not_called)
        self.addCleanup(self.native_model.assert_not_called)

    def item(self, port, path, payload=None, status=200):
        code, body = local(port, path, payload)
        self.assertEqual(code, status, (path, body))
        return body

    def new_thread(self, port):
        return self.item(port, "/api/assistant/threads", {"title": "同名原文核对"})["id"]

    @staticmethod
    def batch_route(thread):
        return f"/api/assistant/threads/{thread}/attachment-batches"

    def submit(self, port, thread, question, originals):
        request = uuid4().hex
        files = [{"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw in originals]
        body = {"request_id": request, "instruction": question, "expected": len(files), "files": files}
        receipt = self.item(port, self.batch_route(thread), body, status=201)
        task = "/api/tasks/" + receipt["batch_id"]
        for i, (name, raw) in enumerate(originals):
            self.item(port, task + "/files", {"event_id": f"{request}:{i}", "filename": name,
                                              "data": b64encode(raw).decode("ascii")})
        until = monotonic() + 5
        while monotonic() < until:
            state = self.item(port, task)
            if state["state"] in ("complete", "failed"):
                break
            sleep(.02)
        self.assertEqual((state["state"], state["ready"], state["result"]["files"]),
                         ("complete", len(files), files))
        self.assertEqual(state["result"]["mode"], "literal-fields")
        return {"thread": thread, "key": receipt["batch_id"], "task": task, "files": files,
                "originals": originals, "result": state["result"], "markdown": self.item(port, task + "/result.md")}

    def snapshot(self):
        # Compare entire logical rows, including the BLOBs and exact outbox
        # payloads, rather than only the count of newly created tasks.
        names = ("batches", "files", "outbox", "workbench_tasks", "workbench_chat_task_links",
                 "workbench_chat_batch_requests", "assistant_threads", "assistant_messages",
                 "assistant_task_alerts", "assistant_turn_operations", "assistant_local_proposals",
                 "assistant_followups", "assistant_reminders", "assistant_memory",
                 "native_attachment_reservations", "workbench_word_checks", "workbench_word_pairs")
        with closing(sqlite3.connect(self.db)) as sql:
            return {name: sorted(sql.execute(f"SELECT * FROM {name}").fetchall(), key=repr) for name in names}

    def verify_no_new_work(self, before, case_count, file_count, thread_count):
        self.assertEqual(self.snapshot(), before)
        for name, n in (("batches", case_count), ("workbench_tasks", case_count),
                        ("files", file_count), ("workbench_chat_task_links", case_count),
                        ("workbench_chat_batch_requests", case_count), ("outbox", case_count),
                        ("assistant_task_alerts", case_count), ("assistant_threads", thread_count)):
            self.assertEqual(len(before[name]), n, name)
        for name in ("assistant_messages", "assistant_turn_operations", "assistant_local_proposals",
                     "assistant_followups", "assistant_reminders", "assistant_memory",
                     "native_attachment_reservations", "workbench_word_checks", "workbench_word_pairs"):
            self.assertEqual(before[name], [], name)

    def review_saved(self, port, rec):
        self.assertEqual(self.item(port, rec["task"])["result"], rec["result"])
        self.assertEqual(self.item(port, rec["task"] + "/result.md"), rec["markdown"])

    def expect_word(self, port, rec, slot, *, table, row, field, value):
        # Score the selected table cell pair exactly, not textual substring
        # success alone: returned source/slot/digest and physical coordinates
        # must all agree with the immutable original and the answer citation.
        manifest = rec["files"][slot - 1]
        where = f"正文第 {table} 张表，第 {row} 行（字段第 1 列 / 值第 2 列）"
        line = f'附件 {slot} · "{manifest["filename"]}" · {where}'
        cited = [ln for ln in rec["result"]["text"].splitlines() if line in ln]
        self.assertEqual(len(cited), 1, rec["result"]["text"])
        self.assertIn(f'"{value}"', cited[0])
        projection = self.item(port, rec["task"] + f"/sources/{slot - 1}", {})
        self.assertEqual(projection, {
            "kind": "word_table",
            "text": f"{where}\n字段：{field}\n值：{value}",
            "field": field, "value": value,
            "word_table_locator": {"task_id": rec["key"], "attachment": slot,
                                   "filename": manifest["filename"], "sha256": manifest["sha256"],
                                   "table": table, "row": row, "field_column": 1, "value_column": 2},
        })
        # Only one selected pair, never the rest of that table, other slot,
        # other chat or a generated paragraph/cell receipt.
        return projection

    def denied(self, port, path, *secret_literals):
        body = self.item(port, path, {}, status=409)
        self.assertEqual(set(body), {"error"})
        self.assertIsInstance(body["error"], str)
        self.assertTrue(body["error"])
        self.assertTrue(all(v not in body["error"] for v in secret_literals), body)
        return body

    @skipUnless(STOCK_MIXED, "stock python-docx 1.2.0 and openpyxl not both preinstalled; no table proof")
    def test_frozen_r74_cited_word_source_open_after_restart_and_missing_denial(self):
        cases = mixed_cases(stock=True)  # Exact R74 questions/layout/gold, no scorer modification.
        with running_service(self.db) as port:
            owner = self.new_thread(port)
            other = self.new_thread(port)
            records = [self.submit(port, owner, case.question, case.originals) for case in cases]
            self.assertEqual(self.item(port, self.batch_route(other)), {"batches": []})
        before = self.snapshot()
        opened = denied = 0
        with running_service(self.db) as port:
            for case, rec in zip(cases, records, strict=True):
                self.review_saved(port, rec)
                self.assertEqual(verdict(case, rec["result"]), "strict_usable", case.label)
                if case.expected.kind == "missing":
                    # The answer names the missing Word slot; it does not
                    # cite a valid field/value pair. No fabricated locator
                    # or unauthorized disclosure via a source-opening POST.
                    self.denied(port, rec["task"] + "/sources/1", *case.expected.values)
                    denied += 1
                else:
                    self.expect_word(port, rec, 2, table=1, row=3, field=case.expected.field,
                                     value=case.expected.slot_values[1])
                    opened += 1
                # Preserve the preexisting TXT and XLSX read-only route
                # behavior while opening the exact Word pair.
                self.assertEqual(self.item(port, rec["task"] + "/sources/0", {}),
                                 {"text": case.originals[0][1].decode("utf-8-sig")})
                name, raw = case.originals[2]
                self.assertEqual(self.item(port, rec["task"] + "/sources/2", {}),
                                 {"kind": "xlsx", "filename": name, "sha256": sha256(raw).hexdigest(),
                                  "size": len(raw)})
                self.assertEqual(self.item(port, rec["task"] + "/sources/2/download", {}), raw)
            self.assertEqual(self.item(port, f"/api/assistant/threads/{other}/task-links"), {"tasks": []})
            self.verify_no_new_work(before, 3, 9, 2)
        self.assertEqual((opened, denied), (2, 1))
        print("Frozen R74 answer utility 3/3; cited Word table source openings 2/2; missing/no citation protected 1/1",
              flush=True)

    @skipUnless(STOCK_WORD, "stock python-docx 1.2.0 not preinstalled; no table proof")
    def test_new_two_table_layout_same_name_original_identity_and_tampered_manifest(self):
        names = ("现场.txt", "同名.docx", "同名.docx")
        question = "这三份附件的「核封号」一致吗？"

        def originals(a, b, hidden):
            return tuple(zip(names, (f"核封号：{a}".encode(), make_tables(a, hidden + "-A"),
                                     make_tables(b, hidden + "-B")), strict=True))

        with running_service(self.db) as port:
            owner, other = self.new_thread(port), self.new_thread(port)
            first = self.submit(port, owner, question, originals("NIMBUS-42", "DELTA-58", "ONLY-FIRST"))
            second = self.submit(port, other, question, originals("FERN-73", "SPRUCE-89", "ONLY-OTHER"))
        before = self.snapshot()
        with running_service(self.db) as port:
            for rec, vals in ((first, ("NIMBUS-42", "DELTA-58")), (second, ("FERN-73", "SPRUCE-89"))):
                self.review_saved(port, rec)
                self.assertIn("未选择其中任何一份", rec["result"]["text"])
                linked = self.item(port, f'/api/assistant/threads/{rec["thread"]}/task-links')["tasks"]
                self.assertEqual([row["task_id"] for row in linked], [rec["key"]])
                for slot, value in enumerate(vals, 2):
                    self.expect_word(port, rec, slot, table=2, row=4, field="核封号", value=value)
            self.verify_no_new_work(before, 2, 6, 2)
            # Fault injection only on this disposable SQLite fixture. A
            # same-name swap in either durable ordered manifest must not
            # be accepted as the chosen original.
            with closing(sqlite3.connect(self.db)) as sql:
                key = first["key"]
                saved, = sql.execute("SELECT result FROM workbench_tasks WHERE id=?", (key,)).fetchone()
                registration, = sql.execute(
                    "SELECT manifest FROM workbench_chat_batch_requests WHERE batch_id=?", (key,)).fetchone()
                bad_result = json.loads(saved)
                bad_result["files"][1], bad_result["files"][2] = bad_result["files"][2], bad_result["files"][1]
                bad_registration = json.loads(registration)
                bad_registration[1], bad_registration[2] = bad_registration[2], bad_registration[1]
                path = first["task"] + "/sources/1"
                for statement, bad, original in (
                    ("UPDATE workbench_tasks SET result=? WHERE id=?", json.dumps(bad_result), saved),
                    ("UPDATE workbench_chat_batch_requests SET manifest=? WHERE batch_id=?",
                     json.dumps(bad_registration), registration),
                ):
                    with self.subTest(corruption=statement):
                        try:
                            with sql:
                                sql.execute(statement, (bad, key))
                            self.denied(port, path, "NIMBUS-42", "DELTA-58", "FERN-73", "SPRUCE-89", "ONLY-OTHER")
                            # The other owning conversation's own selected
                            # exact source is still readable, not a fallback.
                            self.expect_word(port, second, 2, table=2, row=4, field="核封号", value="FERN-73")
                        finally:
                            with sql:
                                sql.execute(statement, (original, key))
                        self.expect_word(port, first, 2, table=2, row=4, field="核封号", value="NIMBUS-42")
            self.verify_no_new_work(before, 2, 6, 2)
        print("Fresh same-name cases: 4/4 cited Word pairs opened; 2/2 altered manifests denied; restored source exact",
              flush=True)


if __name__ == "__main__":
    main()
