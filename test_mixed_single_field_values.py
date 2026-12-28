"""One explicit exact field through the ordinary mixed-original path."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, _read_attachment_detail
from desktop import LocalAPI, details
from test_attachment_typed_field import book, cols, src, txt, typed_row, word
from test_task_alerts import running_service
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
from test_word_table_source_preview import WordTableSourcePreview as Http

FIELD = "装箱数量"
Q = f"逐份列出这三份附件中「{FIELD}」的原文值"
TEXT_VALUE, WORD_VALUE, CELL_VALUE = "000042", "43箱", "44.50"
PICK = {"field": FIELD, "sheet": "项目", "cell": "B14", "cell_type": "number"}
WORD_PICK = {"field": FIELD, "table": 2, "row": 3}


def material(*, stock=False):
    first = txt(f"旧装箱数量：999\n\n{FIELD}：{TEXT_VALUE}", name="装箱记录.txt")
    second = (src("装箱记录.docx", stock_table(
        (("字段", "值"), ("备注", "不在查询内")),
        (("字段", "值"), ("旧装箱数量", WORD_VALUE), (FIELD, WORD_VALUE))))
        if stock else word("旧装箱数量：999", "", f"{FIELD}：{WORD_VALUE}", name="装箱记录.docx"))
    third = book(typed_row(10, "旧装箱数量", "n", CELL_VALUE),
                 typed_row(14, FIELD, "n", CELL_VALUE))
    return first, second, third


class MixedSingleFieldValues(TestCase):
    call = Http.call
    start = Http.start

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory()))/"ordinary.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))

    def test_exact_question_and_lexical_typed_evidence_after_cold_restart(self):
        rows = material()
        with running_service(self.db) as port:
            task, owner, result = self.start(port, rows, prompt=Q)
            self.assertEqual(result["mode"], "literal-fields")
            self.assertIn("完整字段 1/1", result["text"])
            self.assertIn("仅逐份列出原文字面及原始类型", result["text"])
            self.assertNotIn("999", result["text"])
            for evidence in (
                '附件 1 · "装箱记录.txt" · 第 3 行："000042"〔原文类型：文本〕',
                '附件 2 · "装箱记录.docx" · 正文第 3 段："43箱"〔原文类型：文本〕',
                '附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A14 / 值 B14："44.50"〔原文类型：数值（未格式化）〕',
            ):
                self.assertIn(evidence, result["text"])
            md = self.call(port, task+"/result.md")
            self.assertEqual(md[0], 200)
            self.assertIn(result["text"].encode(), md[1])
        with running_service(self.db) as port:
            path = task+"/sources/2/cell"
            detail = _read_attachment_detail(AssistantAPI(port), owner, task.rsplit("/", 1)[-1])
            self.assertEqual([(c.field, c.address, c.cell_type, c.value) for c in detail.cells],
                             [(FIELD, "B14", "number", CELL_VALUE)])
            code, proof = self.call(port, path, PICK)
            self.assertEqual(code, 200)
            self.assertEqual((proof["field"], proof["cell"], proof["cell_type"], proof["value"]),
                             (FIELD, "B14", "number", CELL_VALUE))
            for pick in ({**PICK, "cell": "B10"}, {**PICK, "field": "旧装箱数量"},
                         {**PICK, "cell_type": "text"}):
                status, error = self.call(port, path, pick)
                self.assertIn(status, (400, 404, 409))
                self.assertEqual(set(error), {"error"})
                self.assertNotIn(CELL_VALUE, error["error"])
            self.assertEqual(self.call(port, task)[1]["result"], result)
            self.assertEqual(self.call(port, task+"/result.md"), md)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                         (b"damaged other original", task.rsplit("/", 1)[-1], rows[0][0]))
        with running_service(self.db) as port:
            self.assertEqual(self.call(port, task+"/sources/2/cell", PICK)[0], 409)
            state = self.call(port, task)[1]
            self.assertEqual((state["state"], state["result"]), ("failed", None))
            self.assertEqual(self.call(port, task+"/result.md")[0], 409)
        self.model.assert_not_called()

    def test_single_field_missing_duplicate_and_blank_never_publish_partial_values(self):
        a, b, c = material()
        with running_service(self.db) as port:
            for other, reason in (
                (book(typed_row(14, "旧装箱数量", "n", CELL_VALUE)), "未找到"),
                (book(typed_row(14, FIELD, "n", CELL_VALUE), cols(17, FIELD, "另一个值")), "出现 2 次"),
                (book(typed_row(14, FIELD, "n", CELL_VALUE), cols(17, FIELD, CELL_VALUE)), "出现 2 次"),
                (book(cols(14, FIELD, "待定")), "占位"),
            ):
                with self.subTest(reason=reason):
                    task, owner, result = self.start(port, (a, b, other), prompt=Q)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("未完成任何字段 · 完整字段 0/1", result["text"])
                    self.assertIn(reason, result["text"])
                    self.assertTrue(details(LocalAPI(port).task(task.rsplit("/", 1)[-1])).startswith("状态：未完成字段核对"))
                    detail = _read_attachment_detail(AssistantAPI(port), owner, task.rsplit("/", 1)[-1])
                    self.assertTrue(detail.text.startswith("未完成字段核对 · 3 份附件"))
                    self.assertEqual((detail.tables, detail.cells), ((), ()))
                    for value in (TEXT_VALUE, WORD_VALUE, CELL_VALUE, "另一个值"):
                        self.assertNotIn(value, result["text"])
                    self.assertEqual(self.call(port, task+"/sources/2/cell", PICK)[0], 409)
        self.model.assert_not_called()

    @skipUnless(DOCX_AVAILABLE, "pinned stock Word writer unavailable")
    def test_stock_word_row_and_xlsx_choices_on_one_field(self):
        rows = material(stock=True)
        with running_service(self.db) as port:
            task, owner, result = self.start(port, rows, prompt=Q)
            self.assertIn("完整字段 1/1", result["text"])
            self.assertIn('正文第 2 张表，第 3 行（字段第 1 列 / 值第 2 列）："43箱"', result["text"])
            detail = _read_attachment_detail(AssistantAPI(port), owner, task.rsplit("/", 1)[-1])
            self.assertEqual([(x.field,x.table,x.row,x.value) for x in detail.tables],
                             [(FIELD,2,3,WORD_VALUE)])
            self.assertEqual([(x.field,x.address,x.cell_type,x.value) for x in detail.cells],
                             [(FIELD,"B14","number",CELL_VALUE)])
            code, proof = self.call(port, task+"/sources/1/row", WORD_PICK)
            self.assertEqual(code, 200)
            self.assertEqual((proof["field"], proof["value"]), (FIELD, WORD_VALUE))
            self.assertEqual(proof["word_table_locator"]["row"], 3)
            self.assertNotEqual(self.call(port, task+"/sources/1/row", {**WORD_PICK, "row": 2})[0], 200)
            self.assertNotEqual(self.call(port, task+"/sources/1/row", {**WORD_PICK,"field":"旧装箱数量","row":2})[0], 200)
        self.model.assert_not_called()

    def test_explicit_single_field_does_not_weaken_scope_checks(self):
        from attachment_typed_field import MixedFieldValues
        from literal_fields import requested
        from server import desktop_lookup
        self.assertEqual(desktop_lookup(Q, expected=3), MixedFieldValues((FIELD,), 3))
        self.assertIsNone(requested(Q))
        for invalid in (Q+"，只看最后一份", Q+"顺便计算合计", Q.replace("三份","九份"),
                        Q.replace("三份","一份"), Q.replace("的原文值", "和「装箱数量」的原文值")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                MixedFieldValues.parse(invalid)
        with self.assertRaises(ValueError):
            desktop_lookup(Q, expected=2)
        self.model.assert_not_called()
