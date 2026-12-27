"""An explicit duplicate-field audit using real synthetic mixed originals."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from test_fresh_offline_task_acceptance import Document, Workbook, local, office_sheet, office_word
from test_task_alerts import running_service


KEY = "收件批号"
QUESTION = f"逐份列出这三份附件中字段「{KEY}」的出现位置"
VALUE = "Synthetic-9741"
PRIVATE = "Synthetic-other-583"


class MixedFieldLocations(TestCase):
    def workflow(self, *, stock):
        db = Path(self.enterContext(TemporaryDirectory())) / "local.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        rows = (
            ("交接.txt", f"{KEY}：{VALUE}\n原{KEY}：{VALUE}\n\n{KEY}：{PRIVATE}".encode()),
            ("交接.docx", office_word(((KEY, VALUE), ("原"+KEY, VALUE), (KEY, PRIVATE)), stock=stock)),
            ("交接.xlsx", office_sheet(((2, "原"+KEY, VALUE), (6, KEY, VALUE), (9, KEY, PRIVATE)), stock=stock)),
        )
        missing = rows[:2] + (("交接.xlsx", office_sheet(((2, "曾用批号", VALUE),), stock=stock)),)
        snapshots = []
        with running_service(db) as port:
            _, owner = local(port, "/api/assistant/threads", {"title":"重复字段核对"})
            collection = "/api/assistant/threads/" + owner["id"] + "/attachment-batches"
            wrong_count = {"request_id":uuid4().hex, "instruction":QUESTION,
                           "expected":2, "files":[{"filename":n,"sha256":sha256(raw).hexdigest()} for n,raw in rows[:2]]}
            self.assertEqual(local(port, collection, wrong_count)[0], 400)
            for chosen, final_count in ((rows, 2), (missing, 0)):
                manifest = [{"filename":n, "sha256":sha256(b).hexdigest()} for n,b in chosen]
                rid = uuid4().hex
                question = QUESTION if final_count else f"这三份附件中「{KEY}」分别出现在哪里？"
                body = {"request_id":rid, "instruction":question, "expected":3, "files":manifest}
                status, receipt = local(port, collection, body)
                self.assertEqual(status, 201)
                task = "/api/tasks/" + receipt["batch_id"]
                for i, (name, original) in enumerate(chosen):
                    status, _ = local(port, task + "/files", {"event_id":f"{rid}:{i}", "filename":name,
                                                            "data":b64encode(original).decode()})
                    self.assertEqual(status, 200)
                deadline = monotonic() + 5
                while monotonic()<deadline:
                    _, terminal = local(port, task)
                    if terminal["state"] in ("complete", "failed"):
                        break
                    sleep(.02)
                self.assertEqual(terminal["state"], "complete")
                result = terminal["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], manifest)
                text = result["text"]
                for line in (
                    '附件 1 · "交接.txt"：2 处',
                    '附件 2 · "交接.docx"：2 处',
                    f'附件 3 · "交接.xlsx"：{final_count} 处',
                    "第 1 行", "第 4 行", "未调用模型",
                    ("正文第 1 张表，第 2 行（字段第 1 列 / 值第 2 列）" if stock else "正文第 1 段"),
                    ("正文第 1 张表，第 4 行（字段第 1 列 / 值第 2 列）" if stock else "正文第 3 段"),
                ):
                    self.assertIn(line, text)
                for absent in (VALUE, PRIVATE, "第 2 行" if not stock else '原收件批号', "字段 A2 / 值 B2"):
                    self.assertNotIn(absent, text)
                for where in ("字段 A6 / 值 B6", "字段 A9 / 值 B9"):
                    self.assertEqual(where in text, bool(final_count))
                status, markdown = local(port, task + "/result.md")
                self.assertEqual(status, 200)
                self.assertIn(text.encode(), markdown)
                self.assertNotIn(VALUE.encode(), markdown)
                snapshots.append((task,result,markdown))
        with running_service(db) as port:
            for task, result, markdown in snapshots:
                self.assertEqual(local(port, task)[1]["result"], result)
                self.assertEqual(local(port, task + "/result.md"), (200, markdown))
                if stock:
                    # A location list is not a verified value claim and
                    # cannot unlock the separate exact Word table preview.
                    self.assertEqual(local(port, task + "/sources/1", {})[0], 409)
            # A damaged source never leaves a stale complete location report.
            with closing(sqlite3.connect(db)) as conn:
                task = snapshots[0][0].split("/")[-1]
                conn.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                             (b"corrupt fixture", task, "交接.txt"))
                conn.commit()
            path = snapshots[0][0]
            self.assertIsNone(local(port, path)[1]["result"])
            self.assertEqual(local(port, path + "/result.md")[0],409)
        model.assert_not_called()

    def test_stdlib_mixed_field_locations(self):
        self.workflow(stock=False)

    @skipUnless(Document is not None and Workbook is not None, "stock Office writers unavailable")
    def test_stock_mixed_field_locations(self):
        self.workflow(stock=True)

    def test_unsupported_and_phone_grammar_stay_outside_value_publication(self):
        from attachment_typed_field import MixedFieldLocations, check_field_locations
        from literal_fields import requested
        from test_attachment_typed_field import book, cols, typed_row, txt, word

        self.assertIsNone(requested(QUESTION))
        other = f"请逐份列出这两份附件中字段「{KEY}」的出现位置。"
        self.assertEqual(MixedFieldLocations.parse(other).source_count, 2)
        self.assertIsNone(MixedFieldLocations.parse(QUESTION + "，告诉我字段值"))
        self.assertIsNone(MixedFieldLocations.parse(f"逐份列出这三份附件中字段「{KEY}」和「状态」的出现位置"))
        text = txt(f"{KEY}：{VALUE}")
        doc = word(f"{KEY}：{PRIVATE}")
        for sheet in (book(typed_row(6,KEY,"b","1")), book(cols(6,"别名",VALUE),cols(9,"残缺",""))):
            originals = text, doc, sheet
            pins = tuple((n,h) for n,_,h in originals)
            checked = check_field_locations(KEY, originals, sealed_manifest=pins)
            self.assertEqual(checked.kind, "unsupported")
            self.assertEqual(checked.owner_text, "")
