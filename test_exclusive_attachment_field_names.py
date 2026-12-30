"""A label native to one registered original, not just any non-common label."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

ZH = "请只列出这三份附件中仅一份有的字段名及出现位置。"
EN = "List only the field names found in exactly one of these three attachments and their locations."
COMMON = "请只列出这三份附件的共同字段名及出现位置。"
ALL = "这三份附件中都有哪些原文字段名？"


def originals():
    return (txt("库口：PRIVATE-D1\r\n封装色带：PRIVATE-D2\r\n交接窗：PRIVATE-D3\r\n封装色带：PRIVATE-D4",
                name="手工单.txt"),
            word("库口：PRIVATE-O1", "交接窗：PRIVATE-O2", "轮值标：PRIVATE-O3", name="归档单.docx"),
            book(cols(3,"库口","PRIVATE-X1"), cols(17,"调度批号","PRIVATE-X2")))


class ExclusiveFieldNames(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_one_original_not_one_occurrence_or_any_partial_label(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "audit.sqlite"
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with running_service(db) as port:
            docs = originals()
            task, _, report = self.start(port, docs, prompt=ZH)
            self.assertEqual(report["mode"], "literal-fields", report)
            text = report["text"]
            self.assertIn("独有字段 3 个 · 共 4 处", text)
            self.assertEqual(report["files"], [{"filename":n,"sha256":h} for n,_,h in docs])
            for field, count, coords in (
                ("封装色带", 2, ('附件 1 · "手工单.txt" · 第 2 行', '附件 1 · "手工单.txt" · 第 4 行')),
                ("轮值标", 1, ('附件 2 · "归档单.docx" · 正文第 3 段',)),
                ("调度批号", 1, ('附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A17',)),
            ):
                card, = [block for block in text.split("\n\n") if block.startswith(f"「{field}」")]
                self.assertIn(f"1/3 份附件 · {count} 处", card)
                for loc in coords:
                    self.assertIn(loc, card)
            for hidden in ("PRIVATE-", "库口", "交接窗", "B17"):
                self.assertNotIn(hidden, text)
            _, _, english = self.start(port, docs, prompt=EN)
            self.assertEqual(english, report)
            _, _, common = self.start(port, docs, prompt=COMMON)
            self.assertIn("共同字段 1 个", common["text"])
            self.assertNotIn("封装色带", common["text"])
            _, _, all_names = self.start(port, docs, prompt=ALL)
            self.assertIn("交接窗", all_names["text"])
            status, md = self.call(port, task + "/result.md")
            self.assertEqual(status, 200)
            self.assertIn(text.encode(), md)
        with running_service(db) as port:
            self.assertEqual(self.call(port,task)[1]["result"], report)
            self.assertEqual(self.call(port,task+"/result.md"), (200, md))
        model.assert_not_called()

    def test_zero_unsupported_and_historical_disposition(self):
        import server
        from attachment_typed_field import MixedFieldInventory
        db = Path(self.enterContext(TemporaryDirectory())) / "audit.sqlite"
        docs = (txt("场次：A"), word("场次：B"), book(cols(13,"场次","C")))
        old_parser = server._desktop_answer
        with patch.object(server,"_desktop_answer",side_effect=lambda text: None if text == ZH else old_parser(text)):
            with running_service(db) as port:
                old,_,held = self.start(port,docs,prompt=ZH)
                self.assertEqual(held["mode"],"attachment-withheld")
                previous_md = self.call(port,old+"/result.md")
        with running_service(db) as port:
            self.assertEqual(self.call(port,old)[1]["result"],held)
            self.assertEqual(self.call(port,old+"/result.md"),previous_md)
            _,_,empty = self.start(port,docs,prompt=ZH)
            self.assertIn("独有字段 0 个 · 共 0 处",empty["text"])
            self.assertNotIn("场次",empty["text"])
            invalid = book(cols(3,"调度批号","SECRET"),'<row r="19"><c r="C19" t="inlineStr"><is><t>side</t></is></c></row>')
            _,_,unknown = self.start(port,(*originals()[:2],invalid),prompt=ZH)
            self.assertEqual(unknown["mode"],"attachment-withheld")
            self.assertNotIn("封装色带",unknown["text"])
        with self.assertRaises(ValueError):
            server.desktop_lookup(ZH,expected=2)
        for q in (ZH+"也给出值。",EN+" Include their values.",ZH.replace("一份","两份"),
                  ZH.replace("字段名","字段值"),EN.replace("three attachments","selected attachments")):
            self.assertIsNone(MixedFieldInventory.parse(q),q)
