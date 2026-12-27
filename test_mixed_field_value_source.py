"""Only the already proved complete field's typed Excel value may be reopened."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book,cols,typed_row,txt,word
from test_mixed_field_values import Q,material as old_material
from test_task_alerts import running_service
import test_word_table_source_preview as fixture


def material(*,partial=True):
    rows=old_material(missing=partial,duplicate=partial)
    # Same raw number in an unrelated exact cell is not the selected field.
    workbook=book(cols(3,"旧设备型号","MDL-711"),cols(8,"设备型号","MDL-716"),
                  typed_row(12,"旧设备数量" if partial else "设备数量","n","917"),
                  typed_row(19,"报价","n","3742.5"),typed_row(21,"旧报价","n","3742.5"))
    return (*rows[:2],workbook)


def pick(field="报价",sheet="项目",cell="B19",kind="number"):
    return {"field":field,"sheet":sheet,"cell":cell,"cell_type":kind}


TYPED_Q="逐份列出这三份附件中「名称」、「数量」、「就绪」和「日期」的原文值"

def typed_material():
    return (txt("名称：海岑\n数量：001\n就绪：是\n日期：2026-10-01"),
            word("名称：海岑","数量：1","就绪：否","日期：2026-10-03"),
            book(cols(4,"名称","桥松"),typed_row(6,"数量","n","1"),
                 typed_row(9,"就绪","b","0"),typed_row(13,"日期","d","2026-10-02")))


class MixedFieldValueSource(TestCase):
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"evidence.sqlite"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def test_partial_report_only_already_displayed_complete_field_reopens_after_restart(self):
        rows=material()
        with running_service(self.path) as port:
            task,_,result=self.start(port,rows,prompt=Q)
            self.assertIn("完整字段 1/3",result["text"])
            self.assertIn("3742.5",result["text"])
            md=self.call(port,task+"/result.md")
        path=task+"/sources/2/cell"
        with running_service(self.path) as port:
            code,proof=self.call(port,path,pick())
            self.assertEqual(code,200)
            name,_,digest=rows[2]
            self.assertEqual(proof,{"kind":"xlsx-field-cell","task_id":task.rsplit("/",1)[-1],
                 "attachment":3,"filename":name,"sha256":digest,"sheet":"项目","cell":"B19",
                 "field":"报价","cell_type":"number","value":"3742.5"})
            for body in (pick(field="设备型号",cell="B8",kind="text"),
                         pick(field="设备数量",cell="B12"),pick(field="设备型号"),
                         pick(cell="B21"),pick(cell="A19"),pick(sheet="旧表"),pick(kind="text"),
                         {"sheet":"项目","cell":"B19"}, {"sheet":"项目","cell":"B19","field":"报价"}):
                status,err=self.call(port,path,body)
                self.assertIn(status,(400,404,409))
                self.assertEqual(set(err),{"error"})
                self.assertNotIn("3742.5",err["error"])
                self.assertNotIn("MDL-716",err["error"])
            self.assertNotEqual(self.call(port,task+"/sources/2/cells",{})[0],200)
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),md)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"damaged other original",task.rsplit("/",1)[-1],rows[0][0]))
            db.commit()
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,path,pick())[0],409)
            state=self.call(port,task)[1]
            self.assertEqual((state["state"],state["result"]),("failed",None))
            self.assertEqual(self.call(port,task+"/result.md")[0],409)
        self.model.assert_not_called()

    def test_full_report_exact_text_number_date_boolean_type_and_location(self):
        question,rows=TYPED_Q,typed_material()
        with running_service(self.path) as port:
            task,_,result=self.start(port,rows,prompt=question)
            self.assertIn("完整字段 4/4",result["text"])
            for f,c,k,v in (("名称","B4","text","桥松"),("数量","B6","number","1"),
                            ("就绪","B9","boolean","0"),("日期","B13","date","2026-10-02")):
                code,proof=self.call(port,task+"/sources/2/cell",pick(f,cell=c,kind=k))
                self.assertEqual(code,200)
                self.assertEqual((proof["field"],proof["cell"],proof["cell_type"],proof["value"]),(f,c,k,v))
                self.assertNotEqual(self.call(port,task+"/sources/2/cell",pick(f,cell=c,kind="date" if k!="date" else "text"))[0],200)
        self.model.assert_not_called()
