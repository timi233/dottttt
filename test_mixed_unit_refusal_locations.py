"""A refused comparison/total identifies the source units, not the numbers."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, typed_row, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


class MixedUnitRefusalLocations(TestCase):
    start = fixture.WordTableSourcePreview.start
    call = fixture.WordTableSourcePreview.call

    def exercise(self, field, prompt, values, markers, lead, positions):
        db = Path(self.enterContext(TemporaryDirectory())) / "audit.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        rows = (txt("备忘：私有备注\r\n\r\n" + field + "：" + values[0], name="复核.txt"),
                word("旧" + field + "：代填", field + "：" + values[1], name="复核.docx"),
                book(cols(7,"旧" + field,"别用这一行"), typed_row(39,field,"n",values[2])))
        rows = tuple(rows[i] for i in positions)
        with running_service(db) as port:
            task, _, report = self.start(port, rows, prompt=prompt)
            self.assertEqual(report["mode"], "literal-fields")
            text = report["text"]
            self.assertTrue(text.startswith(lead), text)
            self.assertIn("单位不一致", text)
            locators = ('"复核.txt" · 第 3 行', '"复核.docx" · 正文第 2 段',
                        '"清单.xlsx" · 工作表 "项目"，字段 A39 / 值 B39')
            expected = [f"附件 {slot} · {locators[i]}：{markers[i]}。"
                        for slot,i in enumerate(positions,1)]
            self.assertEqual([line for line in text.splitlines() if line.startswith("附件 ")], expected)
            for hidden in (*(re.search(r"[0-9]+(?:\.[0-9]+)?", val)[0] for val in values),
                           "私有备注", "代填", "别用这一行", ' = "', "A7 / 值 B7"):
                self.assertNotIn(hidden, text)
            status, md = self.call(port,task + "/result.md")
            self.assertEqual(status,200)
            self.assertIn(text.encode(),md)
            self.assertNotIn(' = "'.encode(),md)
        with running_service(db) as port:
            self.assertEqual(self.call(port,task + "/result.md"),(200,md))
        model.assert_not_called()

    def test_compare_preserves_prefix_suffix_and_absent(self):
        self.exercise("报价","哪份附件的报价最低？",("€7150.37","8136.44 EUR","9462"),
                      ("单位前缀 €","单位后缀 EUR","未标注单位"),"未比较数值",(2,0,1))

    def test_count_two_agree_one_omitted_does_not_identify_majority_as_correct(self):
        self.exercise("设备数量","这三份附件的设备数量合计是多少？",("5124台","6387台","7458"),
                      ("单位后缀 台","单位后缀 台","未标注单位"),"未合计",(1,2,0))
