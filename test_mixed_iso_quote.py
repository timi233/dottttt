"""Explicit ISO currency before/after a quote; no currency conversion or guessed code."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_numeric_comparison import query
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as http

ASK = "请把这三份附件按「未税报价」从低到高排序。"


def quotes(middle):
    return (txt("旧报价：2.44\r\n未税报价：GBP 1,021.60", name="甲方案.txt"),
            word("说明：不含税", "未税报价：" + middle, name="乙复核.docx"),
            book(cols(9, "备用价", "500.00"), cols(17, "未税报价", "1000.050 GBP")))


class ExplicitIsoQuote(TestCase):
    start = http.WordTableSourcePreview.start
    call = http.WordTableSourcePreview.call

    def test_flat_documents_require_one_exact_explicit_code(self):
        for code in ("CNY", "EUR", "GBP", "USD"):
            with self.subTest(code=code):
                text = query("报价：" + code + " 101.00", "报价：98.75 " + code,
                             "报价：" + code + " 98.750").report(expected=3)
                self.assertIn("最低数值（并列）：附件 2、附件 3", text.splitlines()[0])
        for unsupported in ("eur 9.00", "EUR 9 USD", "EUR 9 EUR", "EUR €9",
                            "EUR/USD 9", "USD 9", "9 €", "€9", "9"):
            with self.subTest(unsupported=unsupported):
                text = query("报价：EUR 7", "报价：8 EUR", "报价：" + unsupported).report(expected=3)
                self.assertTrue(text.startswith("未比较数值"), text)
                self.assertNotIn("最低数值", text)

    def test_position_does_not_change_currency_or_source_witness(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "quotes.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        sender = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                         side_effect=AssertionError("offline only")))
        saved = []
        with running_service(db) as port:
            for middle, tied in (("GBP 999.50", False), ("GBP 1,000.05", True)):
                with self.subTest(middle=middle):
                    rows = quotes(middle)
                    task, _, report = self.start(port, rows, prompt=ASK)
                    self.assertEqual(report["mode"], "literal-fields")
                    text = report["text"]
                    head = text.splitlines()[0]
                    self.assertIn("最低原文数值", head, text)
                    self.assertIn("乙复核.docx", head)
                    self.assertEqual("并列 2 份" in head, tied)
                    self.assertEqual("清单.xlsx" in head, tied)
                    exact = (f'正文第 2 段：「未税报价」 = "{middle}"',
                             '字段 A17 / 值 B17：「未税报价」 = "1000.050 GBP"',
                             '第 2 行：「未税报价」 = "GBP 1,021.60"')
                    pos = [text.index(ref) for ref in exact]
                    self.assertEqual(pos, sorted(pos))
                    self.assertNotIn("2.44", text)
                    self.assertEqual(report["files"], [{"filename": n, "sha256": h} for n, _, h in rows])
                    status, md = self.call(port, task + "/result.md")
                    self.assertEqual(status, 200)
                    self.assertIn(text.encode(), md)
                    saved.append((task, rows, report, md))
            for middle, msg in (("USD 999.50", "单位前缀 USD"), ("999.50", "未标注单位"),
                                ("$999.50", "歧义"), ("GBP 999.50 EUR", "格式不支持"),
                                ("GBP999.50", "格式不支持"), ("GBP 9,99.50", "格式不支持")):
                with self.subTest(invalid=middle):
                    _, _, report = self.start(port, quotes(middle), prompt=ASK)
                    text = report["text"]
                    self.assertTrue(text.startswith("未比较数值"), text)
                    self.assertIn("正文第 2 段", text)
                    self.assertIn(msg, text)
                    self.assertNotIn("最低原文数值", text)
                    self.assertNotIn(' = "', text)
                    self.assertNotIn("1,021.60", text)
        with running_service(db) as port:
            for task, rows, report, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], report)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
                with closing(sqlite3.connect(db)) as conn:
                    stored = dict(conn.execute("SELECT filename,content FROM files WHERE batch_id=?",
                                               (task.rsplit("/", 1)[-1],)))
                self.assertEqual(stored, {n: raw for n, raw, _ in rows})
        model.assert_not_called()
        sender.assert_not_called()
