"""Explicit weight or currency is not a growth/attainment rate, even if every file agrees."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class GrowthDimension(TestCase):
    start, call = fixture.WordTableSourcePreview.start, fixture.WordTableSourcePreview.call

    def test_originals_do_not_rank_amount_or_weight_as_rate(self):
        for field, values, accepted in (
            ("同比增长率", ("20 kg", "8 kg", "11 kg"), False),
            ("目标完成率", ("USD 20", "USD 8", "USD 11"), False),
            ("环比增长率", ("121‰", "−8‰", "11‰"), True),
            ("增长率", ("120%", "−8%", "11%"), True),
            ("目标完成率", ("1.2", "0.8", "1.0"), True),
            ("增长率校验样品重量", ("20 kg", "8 kg", "11 kg"), True),
        ):
            with self.subTest(field=field, values=values):
                q = f"哪份附件的「{field}」最高？"
                report = query(*(f"{field}：{v}" for v in values), question=q).report(expected=3)
                if accepted:
                    self.assertIn(f"「{field}」最高数值：附件 1", report)
                else:
                    self.assertTrue(report.startswith("未比较数值"), report)
                    self.assertNotIn("最高数值", report)
                    self.assertNotIn("原文：", report)
                    for v in values:
                        self.assertNotIn(v, report)

    def test_registered_mixed_batch_stays_withheld_after_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "rates.sqlite"
        ask = self.enterContext(patch("server.ask_model", side_effect=AssertionError))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        field = "同比增长率"
        receipts = []
        with running_service(db) as port:
            for values, accepted in (
                (("12 kg", "7 kg", "9 kg"), False),
                (("12%", "7%", "9 kg"), False),
                (("12%", "7%", "9％"), False),
                (("−12%", "107.0 %", "107.00%"), True),
            ):
                rows = (txt("旧批次：甲\r\n"+field+"："+values[0]),
                        word("旧批次：乙", field+"："+values[1]), book(cols(9,field,values[2])))
                task, _, result = self.start(port, rows, prompt=f"请把这三份附件按「{field}」降序排序。")
                self.assertEqual(result["mode"], "literal-fields")
                self.assertEqual(result["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                body = result["text"]
                if accepted:
                    self.assertIn("最高原文数值（并列 2 份）：附件 2", body.splitlines()[0])
                    self.assertIn("附件 3", body.splitlines()[0])
                    for loc, val in zip(("第 2 行", "正文第 2 段", "字段 A9 / 值 B9"), values):
                        self.assertIn(f'{loc}：「{field}」 = "{val}"', body)
                else:
                    self.assertTrue(body.startswith("未比较数值"), body)
                    self.assertNotIn("最高原文数值", body)
                    self.assertNotIn(' = "', body)
                    self.assertIn("字段 A9 / 值 B9", body)
                status, md = self.call(port, task+"/result.md")
                self.assertEqual(status, 200)
                self.assertIn(body.encode(), md)
                receipts.append((task,result,md,accepted))
        with running_service(db) as port:
            for task, result, md, accepted in receipts:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), (200, md))
                self.assertEqual(self.call(port, task+"/sources/2/cell", {"sheet":"项目","cell":"B9"})[0],
                                 200 if accepted else 409)
        ask.assert_not_called()
        send.assert_not_called()
