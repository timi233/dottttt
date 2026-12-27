"""Exact selected Word table preview from a successful mixed numeric result."""
from contextlib import closing
import sqlite3
from unittest import TestCase, skipUnless

from desktop import _word_table_citations, _word_table_source_text, ClientError
from test_attachment_typed_field import src,txt,book,cols
from test_fresh_offline_task_acceptance import local
from test_task_alerts import running_service
from test_word_table_offline_field import DOCX_AVAILABLE,stock_table
import test_word_table_source_preview as fixture

COUNT="这三份附件的设备数量合计是多少？"
QUOTE="哪份附件的报价最高？"
HEADER=("字段","值")
NAME="交接同名.docx"


def material(field, *, failed=False):
    if field=="报价":
        a,b,c="1,152.01 CNY","1,152 CNY","1,153.2 CNY"
    else:
        a,b,c="812 台","17 台","3 台"
    table=stock_table((HEADER,("旁项","NEVER-SHOW"),("曾用"+field,b)),
                      (HEADER,("无关原件","NEVER-SHOW-2"),(field,b)))
    return (txt(field+"："+a),src(NAME,table),
            book(cols(6,"旧"+field,b),cols(12,"原件编号" if failed else field,c))),b


@skipUnless(DOCX_AVAILABLE,"stock actual Word table writer unavailable")
class NumericWordSource(TestCase):
    setUp=fixture.WordTableSourcePreview.setUp
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def test_mixed_sum_and_rank_exact_selected_pair_after_cold_restart(self):
        records=[]
        for q,field in ((COUNT,"设备数量"),(QUOTE,"报价")):
            rows,value=material(field)
            with running_service(self.path) as port:
                task, *_ = self.start(port,rows,prompt=q)
                result=self.call(port,task)[1]["result"]
                md=self.call(port,task+"/result.md")[1]
                self.assertIn("正文第 2 张表，第 3 行", result["text"])
            with running_service(self.path) as port:
                status, preview=self.call(port,task+"/sources/1",{})
                self.assertEqual(status,200)
                projection={"kind":"word_table","field":field,"value":value,
                            "text":f"正文第 2 张表，第 3 行（字段第 1 列 / 值第 2 列）\n字段：{field}\n值：{value}",
                            "word_table_locator":{"task_id":task.rsplit("/",1)[-1],"attachment":2,
                               "filename":NAME,"sha256":rows[1][2],"table":2,"row":3,"field_column":1,"value_column":2}}
                self.assertEqual(preview,projection)
                self.assertEqual(self.call(port,task)[1]["result"],result)
                self.assertEqual(self.call(port,task+"/result.md"),(200,md))
                self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],415)
                citation,=_word_table_citations(result["text"],result["files"],q)
                self.assertIn(value,_word_table_source_text(task.rsplit("/",1)[-1],citation,preview))
                for key,bad in (("table",1),("row",2),("attachment",1)):
                    fake={**preview,"word_table_locator":{**preview["word_table_locator"],key:bad}}
                    with self.assertRaises(ClientError):
                        _word_table_source_text(task.rsplit("/",1)[-1],citation,fake)
            records.append((task,rows))
        for task,rows in records:
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("UPDATE files SET content=CAST(content||x'21' AS BLOB) WHERE batch_id=? AND filename=?",
                           (task.rsplit("/",1)[-1],rows[2][0]))
                db.commit()
            with running_service(self.path) as port:
                self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
        self.model.assert_not_called()

    def test_missing_or_unranked_result_never_opens_word_pair(self):
        with running_service(self.path) as port:
            for q,field in ((COUNT,"设备数量"),(QUOTE,"报价")):
                rows,value=material(field,failed=True)
                task,*_=self.start(port,rows,prompt=q)
                result=self.call(port,task)[1]["result"]
                self.assertNotIn(value,result["text"])
                self.assertEqual(_word_table_citations(result["text"],result["files"],q),())
                self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
        self.model.assert_not_called()


    def test_same_basename_different_slot_and_physical_row(self):
        rows,value=material("设备数量")
        second=src(NAME,stock_table((HEADER,("设备数量","29 台"))))
        with running_service(self.path) as port:
            task,*_=self.start(port,(rows[0],rows[1],second),prompt=COUNT)
            _,result=self.call(port,task)
            before=result["result"]
            citations=_word_table_citations(before["text"],before["files"],COUNT)
            self.assertEqual([(c.slot,c.table,c.row,c.value) for c in citations],[(2,2,3,value),(3,1,2,"29 台")])
            for c in citations:
                code,preview=self.call(port,task+f"/sources/{c.slot-1}",{})
                self.assertEqual(code,200)
                self.assertIn(c.value,_word_table_source_text(task.rsplit("/",1)[-1],c,preview))
                other=citations[1 if c.slot==2 else 0]
                with self.assertRaises(ClientError):
                    _word_table_source_text(task.rsplit("/",1)[-1],other,preview)
            self.assertEqual(self.call(port,task)[1]["result"],before)
