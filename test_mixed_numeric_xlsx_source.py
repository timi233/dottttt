"""Explicit owner-local exact cited Excel constant, not arbitrary workbook read."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import HEAD,book_xml,cols,txt,word,typed_row
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

COUNT="这三份附件的设备数量合计是多少？"
QUOTE="哪份附件的报价最高？"


def material(field, *, failed=False, typed=False):
    a,b,c=("812","17","3") if field=="设备数量" else ("1152.01 CNY","1152 CNY","1153.2 CNY")
    source=book_xml(HEAD+cols(13,"原"+field,c),
                   secondary=HEAD+cols(8,"曾用"+field,c)+
                   (typed_row(13,field,"n",c) if typed else cols(13,"旧字段" if failed else field,c)))
    return (txt(field+"："+a),word("原"+field+"："+c,field+"："+b),source),c


class NumericXlsxSource(TestCase):
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"local.sqlite"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))

    def test_explicit_cited_cell_cold_restart_and_wrong_equal_cells(self):
        records=[]
        for question,field,typed in ((COUNT,"设备数量",True),(QUOTE,"报价",False)):
            rows,value=material(field,typed=typed)
            with running_service(self.path) as port:
                task,_,result=self.start(port,rows,prompt=question)
                self.assertIn('工作表 "记录"，字段 A13 / 值 B13',result["text"])
                md=self.call(port,task+"/result.md")[1]
            path=task+"/sources/2/cell"
            with running_service(self.path) as port:
                status,proof=self.call(port,path,{"sheet":"记录","cell":"B13"})
                self.assertEqual(status,200)
                name,_,digest=rows[2]
                self.assertEqual(proof,{"kind":"xlsx-cell","task_id":task.rsplit("/",1)[-1],
                                 "attachment":3,"filename":name,"sha256":digest,"sheet":"记录",
                                 "cell":"B13","value":value})
                for sheet,cell in (("项目","B13"),("记录","A13"),("记录","B8"),("记录","B14"),("其他","B13")):
                    code,body=self.call(port,path,{"sheet":sheet,"cell":cell})
                    self.assertIn(code,(404,409))
                    self.assertEqual(set(body),{"error"})
                    self.assertNotIn(value,body["error"])
                self.assertNotEqual(self.call(port,task+"/sources/1/cell",{"sheet":"记录","cell":"B13"})[0],200)
                self.assertEqual(self.call(port,path,{"cell":"B13"})[0],404)
                self.assertEqual(self.call(port,task+"/sources/2/cells",{})[0],404)
                self.assertEqual(self.call(port,task)[1]["result"],result)
                self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            records.append((task,rows,path))
        for task,rows,path in records:
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                           (b"damaged nonselected txt",task.rsplit("/",1)[-1],rows[0][0]))
                db.commit()
            with running_service(self.path) as port:
                self.assertEqual(self.call(port,path,{"sheet":"记录","cell":"B13"})[0],409)
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
        self.model.assert_not_called()

    def test_missing_field_has_no_selected_cell_even_when_value_exists_elsewhere(self):
        with running_service(self.path) as port:
            rows,_=material("报价",failed=True)
            task,_,result=self.start(port,rows,prompt=QUOTE)
            self.assertIn("未比较数值",result["text"])
            self.assertNotIn("1153.2 CNY",result["text"])
            self.assertEqual(self.call(port,task+"/sources/2/cell",{"sheet":"记录","cell":"B13"})[0],409)
        self.model.assert_not_called()
