"""Count labelled items, never people, weights or fractional pieces."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_numeric_comparison import NumericComparison
from server import desktop_lookup
from test_attachment_count_total import scan
from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
from test_word_table_source_preview import WordTableSourcePreview as _Fixture
start, call = _Fixture.start, _Fixture.call
del _Fixture


MOST = "这三份附件中，哪份附件的件数最多？"
TOTAL = "这三份附件的「件数」合计是多少？"


class ItemCountQuestions(TestCase):
    start, call = start, call

    def test_cardinality_is_not_a_generic_decimal_and_never_guesses_scope(self):
        docs = [(f"{i}.txt", f"批次：{i}\n件数：{v} 人") for i, v in enumerate((7, 9, 6))]
        self.assertTrue(scan(docs, TOTAL).startswith("未合计："))
        for v in ("7 人", "3.5 件", "-7 件", "7 kg", "7%"):
            with self.subTest(value=v):
                answer = query(*(f"件数：{v}\n批次：{i}" for i in range(3)),
                               question="哪份附件的「件数」最高？").report(expected=3)
                self.assertTrue(answer.startswith("未比较数值"), answer)
                self.assertNotIn("最高数值", answer)
        for label, unit in (("人数", "人"), ("设备数量", "台"), ("件数", "件")):
            q = MOST.replace("件数", f"「{label}」").replace("最多", "最少")
            answer = query(*(f"{label}：{v} {unit}" for v in (9, 3, 5)), question=q).report(expected=3)
            self.assertIn(f"「{label}」最低数值：附件 2", answer)
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(MOST, expected=2)
        for q in (MOST+"只算最新文件", MOST.replace("件数", "数量增长率"),
                  MOST.replace("件数", "库存"), MOST.replace("最多", "最多的两项")):
            self.assertIsNone(NumericComparison.parse(q), q)

    def test_mixed_registered_batch_refuses_wrong_units_and_keeps_tied_evidence_on_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "items.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        saved = []
        with running_service(db) as port:
            for q, unit, expected in ((MOST, "件", "最高原文数值（并列 2 份）"),
                                      (TOTAL, "件", "「件数」合计：20 件"),
                                      (MOST, "人", None), (TOTAL, "人", None)):
                rows = (txt(f"历史件数：900 件\r\n件数：8 {unit}", "一.txt"),
                        word("批次：乙", f"件数：4 {unit}", name="二.docx"),
                        book(cols(13, "件数", f"8 {unit}")))
                task, _, receipt = self.start(port, rows, prompt=q)
                body = receipt["text"]
                self.assertEqual(receipt["mode"], "literal-fields")
                self.assertEqual(receipt["files"], [{"filename":n, "sha256":h} for n,_,h in rows])
                if expected:
                    self.assertIn(expected, body.splitlines()[0])
                    if q == MOST:
                        self.assertIn("附件 1", body.splitlines()[0])
                        self.assertIn("附件 3", body.splitlines()[0])
                    for loc in ("第 2 行", "正文第 2 段", "字段 A13 / 值 B13"):
                        self.assertIn(loc+"：「件数」", body)
                    self.assertNotIn("900 件", body)
                else:
                    self.assertTrue(body.startswith("未比较数值" if q == MOST else "未合计"), body)
                    self.assertNotIn(' = "', body)
                    self.assertNotIn("20 人", body)
                saved.append((task, receipt, expected))
        with running_service(db) as port:
            for task, receipt, expected in saved:
                self.assertEqual(self.call(port, task)[1]["result"], receipt)
                self.assertIn(receipt["text"].encode(), self.call(port, task+"/result.md")[1])
                status, cell = self.call(port, task+"/sources/2/cell", {"sheet":"项目","cell":"B13"})
                self.assertEqual(status, 200 if expected else 409)
                if expected:
                    self.assertEqual(cell["value"], "8 件")
        model.assert_not_called()
        send.assert_not_called()
