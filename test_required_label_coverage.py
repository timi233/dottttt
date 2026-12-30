"""Which of the explicit required label names are absent from each original?"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

ZH = "这三份附件各缺哪些字段？请按「巡更路线」、「交班时段」和「点检轮次」核对。"
EN = 'Which required fields are missing from each of these three attachments? Check "巡更路线", "交班时段" and "点检轮次".'


def forms(extra=()):
    return (txt("交班时段：PRIVATE-2\r\n巡更路线：PRIVATE-1\r\n巡更路线：PRIVATE-3", name="北线.txt"),
            word("巡更路线：PRIVATE-4", "工单类型：点检轮次", name="南线.docx"),
            book(cols(21, "交班时段"), cols(25, "工单类型", "巡更路线"), *extra))


class RequiredLabelCoverage(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "forms.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))

    def test_each_original_missing_even_if_nowhere_or_value_empty(self):
        docs = forms()
        with running_service(self.db) as port:
            task,_,result = self.start(port, docs, prompt=ZH)
            self.assertEqual(result["mode"], "literal-fields", result)
            text = result["text"]
            by_slot = [block for block in text.split("\n\n") if block.startswith("附件 ")]
            self.assertEqual(by_slot, [
                '附件 1 · "北线.txt"\n缺少：「点检轮次」\n「巡更路线」：第 2 行；第 3 行\n「交班时段」：第 1 行',
                '附件 2 · "南线.docx"\n缺少：「交班时段」、「点检轮次」\n「巡更路线」：正文第 1 段',
                '附件 3 · "清单.xlsx"\n缺少：「巡更路线」、「点检轮次」\n「交班时段」：工作表 "项目"，字段 A21',
            ])
            for term in ("PRIVATE-", "工单类型", "B21"):
                self.assertNotIn(term, text)
            self.assertEqual(result["files"], [{"filename":n, "sha256":h} for n,_,h in docs])
            self.assertEqual(self.start(port,docs,prompt=EN)[2], result)
            code, md = self.call(port, task+"/result.md")
            self.assertEqual(code, 200)
            self.assertIn(text.encode(), md)
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
        self.model.assert_not_called()

    def test_incomplete_layout_no_claim_and_complete_labels_not_complete_values(self):
        with running_service(self.db) as port:
            _,_,bad = self.start(port, forms(('<row r="31"><c r="C31" t="inlineStr"><is><t>unknown</t></is></c></row>',)),prompt=ZH)
            self.assertEqual(bad["mode"],"attachment-withheld",bad)
            self.assertNotIn("缺少：",bad["text"])
            q = "这三份附件各缺哪些字段？请按「巡更路线」核对。"
            _,_,r = self.start(port,forms(),prompt=q)
            self.assertEqual(r["mode"],"literal-fields")
            self.assertEqual(r["text"].count("缺少：无"),2)
        from server import desktop_lookup
        with self.assertRaises(ValueError):
            desktop_lookup(ZH,expected=2)
        from attachment_typed_field import MixedFieldInventory
        for invalid in (ZH.replace("「交班时段」","「点检轮次」"), ZH+"按最新的算。", EN+" Include the values."):
            with self.subTest(invalid=invalid):
                try:
                    parsed = MixedFieldInventory.parse(invalid)
                except ValueError:
                    continue
                self.assertIsNone(parsed)
        self.model.assert_not_called()
