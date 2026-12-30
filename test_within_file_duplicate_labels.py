"""Duplicates INSIDE a form, not the same key appearing once across forms."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from test_attachment_typed_field import book, cols, src, txt, word
from test_fresh_offline_task_acceptance import Document, office_word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

ZH = "这三份附件中，每份有哪些重复出现的字段名？请标出位置。"
EN = "Which field names repeat within each of these three attachments? Cite their locations."


def originals():
    return (txt("归属：PRIVATE-T1\r\n颜色：PRIVATE-T2\r\n排班：PRIVATE-T3\r\n颜色：PRIVATE-T4",
                name="表一.txt"),
            word("颜色：PRIVATE-W1", "归属：PRIVATE-W2", "交接：PRIVATE-W3", name="表二.docx"),
            book(cols(11,"排班","PRIVATE-X1"), cols(17,"归属","PRIVATE-X2"),
                 cols(21,"排班"), cols(30,"排班","PRIVATE-X3")))


class WithinFileDuplicateLabels(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "forms.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))

    def test_local_duplicates_not_shared_or_repeated_values(self):
        docs = originals()
        with running_service(self.db) as port:
            task,_,report = self.start(port,docs,prompt=ZH)
            self.assertEqual(report["mode"],"literal-fields",report)
            text=report["text"]
            self.assertEqual([b for b in text.split("\n\n") if b.startswith("附件 ")],[
                '附件 1 · "表一.txt"\n「颜色」 · 2 处：第 2 行；第 4 行',
                '附件 2 · "表二.docx"\n未发现重复字段名。',
                '附件 3 · "清单.xlsx"\n「排班」 · 3 处：工作表 "项目"，字段 A11；工作表 "项目"，字段 A21；工作表 "项目"，字段 A30',
            ])
            for token in ("归属","PRIVATE-","B21","值一致","值冲突"):
                self.assertNotIn(token,text)
            self.assertEqual(report["files"],[{"filename":n,"sha256":h} for n,_,h in docs])
            self.assertEqual(self.start(port,docs,prompt=EN)[2],report)
            status,md=self.call(port,task+"/result.md")
            self.assertEqual(status,200); self.assertIn(text.encode(),md)
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],report)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
        self.model.assert_not_called()

    @skipUnless(Document is not None, "stock Word writer unavailable")
    def test_word_duplicate_label_reports_only_both_label_cells_not_values(self):
        docs = (txt("区域：门口"), src("巡查.docx", office_word(
            (("区位","PRIVATE"),("区域","PRIVATE"),("区位","PRIVATE")), stock=True)),
            book(cols(9,"区域","PRIVATE")))
        with running_service(self.db) as port:
            _,_,report=self.start(port,docs,prompt=ZH)
            self.assertEqual(report["mode"],"literal-fields",report)
            block,=[b for b in report["text"].split("\n\n") if b.startswith("附件 2 ")]
            self.assertEqual(block,'附件 2 · "巡查.docx"\n「区位」 · 2 处：正文第 1 张表，第 2 行，第 1 列；正文第 1 张表，第 4 行，第 1 列')
            self.assertNotIn("PRIVATE",report["text"])
        self.model.assert_not_called()

    def test_unknown_layout_withholds_and_false_positives_are_rejected(self):
        from attachment_typed_field import MixedFieldInventory
        from server import desktop_lookup
        docs=originals()
        bad=book(cols(11,"排班","A"),'<row r="20"><c r="C20" t="inlineStr"><is><t>unknown</t></is></c></row>')
        with running_service(self.db) as port:
            _,_,held=self.start(port,(*docs[:2],bad),prompt=ZH)
            self.assertEqual(held["mode"],"attachment-withheld",held)
            self.assertNotIn("颜色",held["text"])
            _,_,zero=self.start(port,(txt("归属：PRIVATE-A"),word("归属：PRIVATE-B"),book(cols(8,"归属","PRIVATE-C"))),prompt=ZH)
            self.assertEqual(zero["text"].count("未发现重复字段名。"),3)
        with self.assertRaises(ValueError):
            desktop_lookup(ZH,expected=2)
        for q in (ZH+"也比较字段值。",EN+" Infer duplicates.",ZH.replace("字段名","值"),EN.replace("three","my")):
            self.assertIsNone(MixedFieldInventory.parse(q),q)
        self.model.assert_not_called()
