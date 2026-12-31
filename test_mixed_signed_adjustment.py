"""Literal U+2212 minus signs in ordinary mixed-format adjustment reports."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as http


FIELD = "报价调整额"
ASK = "请把这三份附件按「报价调整额」从低到高排序。"


def records(middle):
    return (txt("原调整额：268 CNY\r\n报价调整额：7.30 CNY", name="甲方通知.txt"),
            word("单号：DX-509", FIELD + "：" + middle, name="复核记录.docx"),
            book(cols(18, "原调整额", "39 CNY"), cols(27, FIELD, "-73.40000001 CNY")))


class MixedSignedAdjustment(TestCase):
    start = http.WordTableSourcePreview.start
    call = http.WordTableSourcePreview.call

    def test_mathematical_minus_preserves_ranking_citations_and_restart(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "adjustments.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        transport = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                            side_effect=AssertionError("no transport")))
        saved = []
        with running_service(db) as port:
            for middle, tied in (("−73.40000002 CNY", False), ("−73.40000001 CNY", True)):
                with self.subTest(middle=middle):
                    sources = records(middle)
                    task, _, result = self.start(port, sources, prompt=ASK)
                    text = result["text"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("最低原文数值", text.splitlines()[0], text)
                    self.assertIn('附件 2 · "复核记录.docx"', text.splitlines()[0])
                    self.assertEqual("并列 2 份" in text.splitlines()[0], tied)
                    self.assertEqual("清单.xlsx" in text.splitlines()[0], tied)
                    refs = (f'正文第 2 段：「{FIELD}」 = "{middle}"',
                            f'字段 A27 / 值 B27：「{FIELD}」 = "-73.40000001 CNY"',
                            f'第 2 行：「{FIELD}」 = "7.30 CNY"')
                    indexes = [text.index(ref) for ref in refs]
                    self.assertEqual(indexes, sorted(indexes))
                    self.assertEqual(result["files"], [dict(filename=n, sha256=h) for n, _, h in sources])
                    code, md = self.call(port, task + "/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(text.encode(), md)
                    saved.append((task, result, md))
            for other in ("73−74 CNY", "–73 CNY", "−-73 CNY", "−73.40000002 USD"):
                with self.subTest(invalid=other):
                    _, _, result = self.start(port, records(other), prompt=ASK)
                    self.assertTrue(result["text"].startswith("未比较数值"))
                    self.assertNotIn("7.30 CNY", result["text"])
                    self.assertNotIn("最低原文数值", result["text"])
        with running_service(db) as port:
            for task, result, md in saved:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task + "/result.md"), (200, md))
        model.assert_not_called()
        transport.assert_not_called()
