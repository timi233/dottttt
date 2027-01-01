"""Report schema differences across the whole registered batch, without field values."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_typed_field import MixedFieldInventory
from server import desktop_lookup
from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

Q = "这三份附件里，哪些字段不是每份都有？分别缺在哪份？"
EN = "Which fields are missing from some but not all of these three attachments? Show which files lack each field."


class PartialFields(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "batch.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        self.docs = (txt("批号：HIDDEN-A\r\n签收单：HIDDEN-1\r\n签收单：HIDDEN-2", "清单.txt"),
                     word("批号：HIDDEN-B", "签收单：HIDDEN-3", name="清单.docx"),
                     book(cols(3, "批号", "HIDDEN-C"), cols(11, "卸货口", "HIDDEN-X")))

    def test_partial_not_just_exclusive_right_absent_files_and_reopened_result(self):
        with running_service(self.db) as port:
            task, _, result = self.start(port, self.docs, prompt=Q)
            self.assertEqual(result["mode"], "literal-fields", result)
            self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in self.docs])
            body = result["text"]
            self.assertIn("部分附件有的字段 2 个 · 共 4 处", body)
            for hidden in ("批号", "HIDDEN", "B11"):
                self.assertNotIn(hidden, body)
            shared, unique = body.split("\n\n")[-2:]
            self.assertIn("「签收单」 · 2/3 份附件 · 3 处", shared)
            self.assertIn('附件 1 · "清单.txt" · 第 2 行', shared)
            self.assertIn('附件 1 · "清单.txt" · 第 3 行', shared)
            self.assertIn('附件 2 · "清单.docx" · 正文第 2 段', shared)
            self.assertTrue(shared.endswith('未出现：附件 3 · "清单.xlsx"'), shared)
            self.assertIn('「卸货口」 · 1/3 份附件 · 1 处', unique)
            self.assertIn('工作表 "项目"，字段 A11', unique)
            self.assertTrue(unique.endswith('未出现：附件 1 · "清单.txt"；附件 2 · "清单.docx"'), unique)
            self.assertEqual(self.start(port,self.docs,prompt=EN)[2], result)
            status, md = self.call(port,task+"/result.md")
            self.assertEqual(status,200)
            self.assertIn(body.encode(), md)
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            self.assertEqual(self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B11"})[0],409)
        self.model.assert_not_called()

    def test_empty_vs_incomplete_and_exact_scope(self):
        with running_service(self.db) as port:
            same = (txt("批号：A"), word("批号：B"), book(cols(3,"批号","C")))
            _, _, no_diff = self.start(port,same,prompt=Q)
            self.assertIn("部分附件有的字段 0 个 · 共 0 处", no_diff["text"])
            self.assertNotIn("「批号」", no_diff["text"])
            malformed = book(cols(2,"卸货口","HIDDEN-X"),
                             '<row r="19"><c r="C19" t="inlineStr"><is><t>side</t></is></c></row>')
            _, _, held = self.start(port,(*self.docs[:2],malformed),prompt=Q)
            self.assertEqual(held["mode"],"attachment-withheld")
            self.assertNotIn("签收单", held["text"])
        for other in (Q+"补填字段。", Q.replace("字段","字段值"), Q.replace("三份","几份"), EN+" Include values."):
            self.assertIsNone(MixedFieldInventory.parse(other),other)
        with self.assertRaises(ValueError):
            desktop_lookup(Q, expected=2)
        self.model.assert_not_called()
