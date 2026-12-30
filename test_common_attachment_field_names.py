"""Intersection of exact field names over one owner-selected mixed batch."""
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from test_attachment_typed_field import src, book, cols
from test_fresh_offline_task_acceptance import office_word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

ZH = "请只列出这三份附件的共同字段名及出现位置。"
EN = "List only the field names shared by all three attachments and their locations."
ALL = "这三份附件中都有哪些原文字段名？"


def rows(shared=True):
    return (src("入库.txt", "出厂编号：ALPHA-901\nA区备注：NOT-FOR-LISTING\n出厂编号：OMEGA-917\n港口：东".encode()),
            src("出货.docx", office_word((("港口","西"),("出厂编号","BRAVO-803"),("批次","UNLISTED")),stock=False)),
            book(cols(3,"出厂编号" if shared else "柜号","CHARLIE-707"),
                 cols(9,"仅托单有","FREIGHT"),cols(44,"交接点","西")))


class CommonAttachmentFieldNames(TestCase):
    call = fixture.WordTableSourcePreview.call
    start = fixture.WordTableSourcePreview.start

    def test_only_intersection_with_all_occurrences_and_durable_export(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "agent.sqlite"
        model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        with running_service(db) as port:
            docs = rows()
            local,_,r = self.start(port,docs,prompt=ZH)
            self.assertEqual(r["mode"],"literal-fields",r)
            body = r["text"]
            self.assertIn("共同字段 1 个 · 共 4 处",body)
            self.assertIn("「出厂编号」 · 3/3 份附件 · 4 处",body)
            for location in ("第 1 行", "第 3 行", "正文第 2 段", '字段 A3'):
                self.assertIn(location,body)
            for other in ("A区备注","港口","批次","仅托单有","交接点","ALPHA","OMEGA","BRAVO","CHARLIE","NOT-FOR","FREIGHT"):
                self.assertNotIn(other,body)
            _,_,all_fields = self.start(port,docs,prompt=ALL)
            self.assertIn("部分原件字段",all_fields["text"])
            self.assertIn("港口",all_fields["text"])
            _,_,english = self.start(port,docs,prompt=EN)
            self.assertEqual(english,r)
            status,md = self.call(port,local+"/result.md")
            self.assertEqual(status,200)
            self.assertIn(body.encode(),md)
        with running_service(db) as port:
            self.assertEqual(self.call(port,local)[1]["result"],r)
            self.assertEqual(self.call(port,local+"/result.md"),(200,md))
        model.assert_not_called()

    def test_empty_is_not_partial_and_no_other_request_is_assumed(self):
        from attachment_typed_field import MixedFieldInventory
        from server import desktop_lookup
        db = Path(self.enterContext(TemporaryDirectory())) / "agent.sqlite"
        with running_service(db) as port:
            _,_,empty = self.start(port,rows(False),prompt=ZH)
            self.assertEqual(empty["mode"],"literal-fields")
            self.assertIn("共同字段 0 个 · 共 0 处",empty["text"])
            self.assertNotIn("港口",empty["text"])
            x = rows()
            extra = '<row r="31"><c r="C31" t="inlineStr"><is><t>非字段行</t></is></c></row>'
            odd = book(cols(3,"出厂编号","CHARLIE-707"),extra)
            _,_,invalid = self.start(port,(x[0],x[1],odd),prompt=ZH)
            self.assertEqual(invalid["mode"],"attachment-withheld")
            self.assertNotIn("出厂编号",invalid["text"])
        for q in (ZH+"也列出各自的值",EN+" Pick the best.",ZH.replace("三份","几份"),ZH.replace("共同字段名","共同字段值")):
            self.assertIsNone(MixedFieldInventory.parse(q))
        with self.assertRaises(ValueError):
            desktop_lookup(ZH,expected=2)

    def test_preexisting_withheld_answer_is_not_recomputed(self):
        import server
        db = Path(self.enterContext(TemporaryDirectory())) / "agent.sqlite"
        other = server._desktop_answer
        with patch.object(server, "_desktop_answer", side_effect=lambda s: None if s == ZH else other(s)):
            with running_service(db) as port:
                task,_,before = self.start(port,rows(),prompt=ZH)
                self.assertEqual(before["mode"],"attachment-withheld")
                old_md = self.call(port,task+"/result.md")
        with running_service(db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],before)
            self.assertEqual(self.call(port,task+"/result.md"),old_md)
