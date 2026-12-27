"""Explicit label-only discovery in a newly selected, sealed mixed batch."""
from base64 import b64encode
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest import TestCase,skipUnless
from unittest.mock import patch

from test_attachment_typed_field import src,book,cols,typed_row
from test_fresh_offline_task_acceptance import Document,office_word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

Q="这三份附件中都有哪些原文字段名？"
HIDDEN=("SECRET-X1","SECRET-X2","SECRET-X3","SECRET-X4","SECRET-X5",
        "SECRET-X6","SECRET-X7","SECRET-X8","SECRET-X9","81234")


def material(*,stock=False,bad=False):
    doc=(("负责区域","SECRET-X5"),("设备型号","SECRET-X6"),("供应单号","SECRET-X7"))
    extra=('<row r="23"><c r="C23" t="inlineStr"><is><t>UNSUPPORTED-X</t></is></c></row>',) if bad else ()
    return (
        src("验收清单.txt",("\ufeff供应单号：SECRET-X1\r\n设备型号：SECRET-X2\r\n纸质备注：SECRET-X3\r\n设备型号：SECRET-X4").encode()),
        src("验收清单.docx",office_word(doc,stock=stock)),
        book(cols(4,"设备型号","SECRET-X8"),cols(9,"供应单号","SECRET-X9"),
             typed_row(13,"库存数量","n","81234"),typed_row(20,"是否关闭","b","1"),*extra)
    )


class MixedFieldInventory(TestCase):
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"local.sqlite"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def accepted(self,stock):
        rows=material(stock=stock)
        with running_service(self.path) as port:
            task,_,result=self.start(port,rows,prompt=Q)
            self.assertEqual(result["mode"],"literal-fields")
            text=result["text"]
            self.assertIn("共同字段 2 个，部分原件字段 4 个",text)
            self.assertIn("共 11 处",text)
            self.assertIn("「设备型号」 · 3/3 份附件 · 4 处",text)
            self.assertIn('附件 1 · "验收清单.txt" · 第 2 行',text)
            self.assertIn('附件 1 · "验收清单.txt" · 第 4 行',text)
            self.assertIn('附件 2 · "验收清单.docx" · '+(
                "正文第 1 张表，第 3 行，第 1 列" if stock else "正文第 2 段"),text)
            self.assertIn('附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A4',text)
            self.assertIn("「库存数量」 · 1/3 份附件 · 1 处",text)
            self.assertIn("字段 A13",text)
            self.assertNotIn("值 B",text)
            for secret in HIDDEN:
                self.assertNotIn(secret,text)
            code,md=self.call(port,task+"/result.md")
            self.assertEqual(code,200);self.assertIn(text.encode(),md)
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            self.assertNotEqual(self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B13"})[0],200)
            if stock:self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"changed original",task.rsplit("/",1)[-1],rows[0][0]))
            db.commit()
        with running_service(self.path) as port:
            state=self.call(port,task)[1]
            self.assertEqual((state["state"],state["result"]),("failed",None))
            self.assertEqual(self.call(port,task+"/result.md")[0],409)
        self.model.assert_not_called()

    def test_complete_mixed_label_inventory(self):
        self.accepted(False)

    @skipUnless(Document is not None,"stock Word writer unavailable")
    def test_stock_word_table_label_coordinates(self):
        self.accepted(True)

    def test_unsupported_layout_never_leaks_partial_label_or_value(self):
        with running_service(self.path) as port:
            _,_,result=self.start(port,material(bad=True),prompt=Q)
            self.assertEqual(result["mode"],"attachment-withheld")
            for secret in (*HIDDEN,"设备型号","供应单号","库存数量","UNSUPPORTED-X"):
                self.assertNotIn(secret,result["text"])
        self.model.assert_not_called()

    def test_old_withheld_report_is_not_reprocessed(self):
        import server
        old=server._desktop_answer
        with patch.object(server,"_desktop_answer",side_effect=lambda prompt: None if prompt==Q else old(prompt)):
            with running_service(self.path) as port:
                task,_,old_result=self.start(port,material(),prompt=Q)
                self.assertEqual(old_result["mode"],"attachment-withheld")
                md=self.call(port,task+"/result.md")
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,task)[1]["result"],old_result)
            self.assertEqual(self.call(port,task+"/result.md"),md)
        self.model.assert_not_called()


    def test_manual_unregistered_operation_does_not_grant_label_inventory(self):
        rows=material()
        with running_service(self.path) as port:
            code,record=self.call(port,"/api/tasks",{"instruction":Q,"expected":3})
            self.assertEqual(code,201)
            task="/api/tasks/"+record["batch_id"]
            for i,(name,raw,_) in enumerate(rows):
                self.assertEqual(self.call(port,task+"/files",{"event_id":str(i),"filename":name,
                                 "data":b64encode(raw).decode()})[0],200)
            deadline=monotonic()+5
            while monotonic()<deadline:
                _,state=self.call(port,task)
                if state["state"] in ("complete","failed"):break
                sleep(.02)
            self.assertEqual(state["state"],"complete")
            self.assertEqual(state["result"]["mode"],"attachment-withheld")
            self.assertNotIn("设备型号",state["result"]["text"])
        self.model.assert_not_called()

    def test_blank_value_label_is_location_only_and_list_caps_never_truncate(self):
        rows=material()
        blank=book(cols(4,"设备型号","SECRET-X8"),cols(9,"供应单号","SECRET-X9"),cols(13,"待填写字段"))
        excessive=src("额外标签.txt",("\n".join("字段标签：SECRET-X1" for _ in range(97))).encode())
        with running_service(self.path) as port:
            _,_,result=self.start(port,(*rows[:2],blank),prompt=Q)
            text=result["text"]
            self.assertIn("「待填写字段」 · 1/3 份附件 · 1 处",text)
            self.assertIn("字段 A13",text)
            self.assertIn("不判断字段有值",text)
            self.assertNotIn("SECRET-X8",text)
            _,_,over=self.start(port,(excessive,*rows[1:]),prompt=Q)
            self.assertEqual(over["mode"],"attachment-withheld")
            self.assertNotIn("字段标签",over["text"])
            self.assertNotIn("SECRET-X1",over["text"])
        self.model.assert_not_called()

    def test_exact_parser_does_not_drop_added_value_request_or_infer_scope(self):
        from attachment_typed_field import MixedFieldInventory
        from server import desktop_lookup
        self.assertEqual(MixedFieldInventory.parse(Q).source_count,3)
        for not_exact in (Q+"同时列出原始值","总结三份附件的主要内容","这些附件有哪些字段名？"):
            self.assertIsNone(MixedFieldInventory.parse(not_exact))
        with self.assertRaises(ValueError):
            desktop_lookup(Q,expected=2)
