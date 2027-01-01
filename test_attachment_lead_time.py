"""A shorter delivery period is a duration, not a delivery date or a chosen supplier."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_numeric_comparison import NumericComparison
from server import desktop_lookup
from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


Q = "这三份附件里，哪份附件的交货周期最短？"


class LeadTimeComparison(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def test_registered_mixed_tie_citations_and_no_partial_ranking(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "delivery.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        sender = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                         side_effect=AssertionError("no model transport")))
        saved = []
        with running_service(db) as port:
            for third, valid in (("7 工作日", True), ("7 自然日", False),
                                 ("约 7 工作日", False), ("7–10 工作日", False),
                                 ("7", False), ("7 kg", False)):
                rows = (txt("旧交货周期：2工作日\r\n交货周期：12工作日", "甲.txt"),
                        word("负责人：测试", "交货周期：7个工作日", name="乙.docx"),
                        book(cols(9, "交货周期", third)))
                task, _, receipt = self.start(port, rows, prompt=Q)
                self.assertEqual(receipt["mode"], "literal-fields")
                self.assertEqual(receipt["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                body = receipt["text"]
                if valid:
                    self.assertIn('「交货周期」最短原文时长（并列 2 份）：附件 2', body)
                    self.assertIn('；附件 3', body.splitlines()[0])
                    for detail in ('第 2 行：「交货周期」 = "12工作日"', '正文第 2 段：「交货周期」 = "7个工作日"',
                                   '字段 A9 / 值 B9：「交货周期」 = "7 工作日"'):
                        self.assertIn(detail, body)
                    self.assertNotIn("旧交货周期", body)
                else:
                    self.assertIn("未比较", body)
                    self.assertNotIn("最短原文时长", body)
                    self.assertNotIn("12工作日", body)
                    self.assertNotIn("7个工作日", body)
                status, md = self.call(port, task + "/result.md")
                self.assertEqual(status, 200)
                self.assertIn(body.encode(), md)
                saved.append((task, receipt, md, valid))
        with running_service(db) as port:
            for task, receipt, md, valid in saved:
                self.assertEqual(self.call(port, task)[1]["result"], receipt)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
                status, cell = self.call(port, task + "/sources/2/cell", {"sheet":"项目","cell":"B9"})
                self.assertEqual(status, 200 if valid else 409)
                if valid:
                    self.assertEqual(cell["value"], "7 工作日")
        model.assert_not_called()
        sender.assert_not_called()

    def test_flat_longest_rejects_other_units_dates_negative_and_scope(self):
        prompt = Q.replace("交货周期最短", "交付周期最长")
        docs = ("交付周期：7小时", "旧交付周期：80小时\n交付周期：13小时", "交付周期：9小时")
        report = query(*docs, question=prompt).report(expected=3)
        self.assertIn("「交付周期」最长时长：附件 2 · 13小时", report)
        self.assertIn("第 2 行", report)
        for invalid in ("-1小时", "2027-04-02", "13 天", "13", "13-16小时", "13%"):
            report = query(docs[0], "交付周期：" + invalid, docs[2], question=prompt).report(expected=3)
            self.assertIn("未比较", report)
            self.assertNotIn("7小时", report)
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(Q, expected=2)
        for phrase in (Q+"按价格筛选。", Q.replace("交货周期", "交货日期"), Q.replace("交货周期", "设备数量")):
            self.assertIsNone(NumericComparison.parse(phrase))
