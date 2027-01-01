"""A quality proportion is not a weight, target attainment or rate of growth."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class SampleRatio(TestCase):
    call, start = fixture.WordTableSourcePreview.call, fixture.WordTableSourcePreview.start

    def test_flat_quantity_geometry_applies_only_to_exact_population_fraction_fields(self):
        for field, mark, whole in (("良品率", "％", 100), ("通过率", "‰", 1000),
                                   ("不合格率", "‱", 10000)):
            prompt = f"哪份附件的{field}最低？"
            def answer(values):
                return query(*(f"原件：{i}\n{field}：{v}" for i,v in enumerate(values)),
                             question=prompt).report(expected=3)
            with self.subTest(field=field):
                self.assertIn(f"「{field}」最低数值：附件 2", answer((f"{whole}{mark}", "0"+mark, "9.8"+mark)))
                for bad in ("−0.01"+mark, f"{whole}.1{mark}", "9 kg", "$9", "0.9"):
                    body = answer(("0"+mark, bad, "8"+mark))
                    self.assertTrue(body.startswith("未比较数值"), body)
                    self.assertNotIn("最低数值", body)
                    self.assertNotIn("原文：", body)
        for label in ("合格率增长率", "目标完成率"):
            expanded = query(*(f"{label}：{v}%" for v in ("101","99","−2")),
                             question=f"哪份附件的「{label}」最高？").report(expected=3)
            self.assertIn(f"「{label}」最高数值：附件 1", expanded)

    def test_registered_mixed_http_batch_withholds_invalid_and_reopens_exact_tie(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "ratio.sqlite"
        ask = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        saved = []
        with running_service(db) as port:
            for values, accepted in ((("97 kg","90 kg","94 kg"), False), (("−1%","101%","94%"), False),
                                     (("99%","90%","921‰"), False), (("0.99","0.9","0.98"), False),
                                     (("99.50%","0%","99.500 %"), True)):
                with self.subTest(values=values):
                    rows = (txt("上月合格率：100%\r\n合格率："+values[0],name="一.txt"),
                            word("旧值：100%", "合格率："+values[1], name="二.docx"),
                            book(cols(9, "上月合格率", "100%"), cols(12, "合格率", values[2])))
                    task, _, receipt = self.start(port, rows, prompt="这三份附件中，哪份附件的合格率最高？")
                    self.assertEqual(receipt["mode"], "literal-fields")
                    self.assertEqual(receipt["files"], [{"filename":n, "sha256":h} for n,_,h in rows])
                    body = receipt["text"]
                    if accepted:
                        self.assertIn("最高原文数值（并列 2 份）：附件 1", body.splitlines()[0])
                        self.assertIn("附件 3", body.splitlines()[0])
                        for loc, value in zip(("第 2 行", "正文第 2 段", "字段 A12 / 值 B12"), values):
                            self.assertIn(f'{loc}：「合格率」 = "{value}"', body)
                        self.assertNotIn("100%", body)
                    else:
                        self.assertTrue(body.startswith("未比较数值"), body)
                        self.assertNotIn("最高原文数值", body)
                        self.assertNotIn(' = "', body)
                    saved.append((task,receipt,accepted))
        with running_service(db) as port:
            for task, receipt, accepted in saved:
                self.assertEqual(self.call(port, task)[1]["result"], receipt)
                self.assertIn(receipt["text"].encode(), self.call(port, task+"/result.md")[1])
                code, cell = self.call(port, task+"/sources/2/cell", {"sheet":"项目","cell":"B12"})
                self.assertEqual(code, 200 if accepted else 409)
                if accepted:
                    self.assertEqual(cell["value"], "99.500 %")
                    self.assertEqual(cell["sha256"], receipt["files"][2]["sha256"])
        ask.assert_not_called()
        send.assert_not_called()
