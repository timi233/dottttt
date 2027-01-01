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

    def test_registered_sort_and_extreme_share_duration_dimension(self):
        # A field's unit does not change when the owner asks for a sorted list
        # rather than "the shortest". Similar-looking derived fields stay generic.
        db = Path(self.enterContext(TemporaryDirectory())) / "duration-sort.sqlite"
        ask = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        send = self.enterContext(patch("attachment_model_transport.PreparedRequest.send", side_effect=AssertionError))
        label = "交付周期"
        sort = '请把这三份附件按「交付周期」从低到高排序'
        extreme = "这三份附件中，哪份附件的「交付周期」最高？"
        cases = ((sort, label, ("3 kg", "1 kg", "1.0 kg"), None),
                 (sort, label, ("3工作日", "1个工作日", "1.0 工作日"), "最短原文时长（并列 2 份）：附件 2"),
                 (extreme.replace("「交付周期」", "交付周期"), label, ("3天", "1天", "2天"), "最长原文时长：附件 1"),
                 (extreme, label, ("3", "1", "2"), None),
                 (extreme, label, ("4小时", "1小时", "2小时"), "最长原文时长：附件 1"),
                 (sort, label, ("3天", "1工作日", "2天"), None),
                 (sort, label, ("3天", "-1天", "2天"), None),
                 (sort.replace(label, "交付周期变化率"), "交付周期变化率", ("20%", "−1%", "2%"), "最低原文数值：附件 2"))
        saved = []
        with running_service(db) as port:
            for prompt, field, values, expected in cases:
                with self.subTest(prompt=prompt, values=values):
                    rows = (txt(f"旧{field}：0\r\n{field}：{values[0]}", name="一.txt"),
                            word("备注：原件", f"{field}：{values[1]}", name="二.docx"),
                            book(cols(9, "备注", "原件"), cols(12, field, values[2])))
                    task, _, receipt = self.start(port, rows, prompt=prompt)
                    self.assertEqual(receipt["mode"], "literal-fields")
                    self.assertEqual(receipt["files"], [{"filename":n, "sha256":h} for n,_, h in rows])
                    body = receipt["text"]
                    if expected:
                        self.assertIn(expected, body.splitlines()[0])
                        if "并列" in expected:
                            self.assertIn("；附件 3", body.splitlines()[0])
                            self.assertIn("从短到长", body)
                        for loc, value in zip(("第 2 行", "正文第 2 段", "字段 A12 / 值 B12"), values):
                            self.assertIn(f'{loc}：「{field}」 = "{value}"', body)
                    else:
                        self.assertTrue(body.startswith("未比较数值"), body)
                        self.assertNotIn(' = "', body)
                    saved.append((task, receipt, values, expected))
        with running_service(db) as port:
            for task, receipt, values, expected in saved:
                self.assertEqual(self.call(port, task)[1]["result"], receipt)
                self.assertIn(receipt["text"].encode(), self.call(port, task+"/result.md")[1])
                code, cell = self.call(port, task+"/sources/2/cell", {"sheet":"项目", "cell":"B12"})
                self.assertEqual(code, 200 if expected else 409)
                if expected:
                    self.assertEqual(cell["value"], values[2])
                    self.assertEqual(cell["sha256"], receipt["files"][2]["sha256"])
        ask.assert_not_called()
        send.assert_not_called()
