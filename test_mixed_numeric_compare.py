"""Owner-local comparison of literal quotation values in three real files."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from test_fresh_offline_task_acceptance import Document, Workbook, local, office_sheet, office_word
from test_task_alerts import running_service

Q = "哪份附件的报价最低？"
HIGH = "三份附件中，哪份附件的报价最高？"
F = "报价"


def material(*, stock=False, txt="12,040.01 CNY", word="12040.00 CNY", key=F, sheet="12,040 CNY", twice=False):
    doc = [("原报价", "100 CNY"), (F, word)]
    if twice:
        doc.append((F, word))
    return (
        ("北仓报价.txt", ("\ufeff原报价：100 CNY\r\n\r\n报价："+txt+"\r\n").encode()),
        ("南仓报价.docx", office_word(doc, stock=stock)),
        ("西仓报价.xlsx", office_sheet(((4, "原报价", "100 CNY"), (13, key, sheet)), stock=stock)),
    )


class MixedNumeric(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "records.sqlite"
        self.model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def tearDown(self):
        self.model.assert_not_called()

    def register(self, port, rows, question=Q):
        manifest = [{"filename":name,"sha256":sha256(raw).hexdigest()} for name,raw in rows]
        _, thread = local(port, "/api/assistant/threads", {"title":"不同库房设备点数"})
        rid = uuid4().hex
        code, receipt = local(port, "/api/assistant/threads/"+thread["id"]+"/attachment-batches",
                              {"request_id":rid, "instruction":question, "expected":3, "files":manifest})
        self.assertEqual(code,201)
        task = "/api/tasks/"+receipt["batch_id"]
        for i,(name,raw) in enumerate(rows):
            self.assertEqual(local(port,task+"/files",{"event_id":f"{rid}:{i}", "filename":name,
                             "data":b64encode(raw).decode()})[0],200)
        deadline = monotonic()+5
        while monotonic()<deadline:
            _, state = local(port,task)
            if state["state"] in ("complete","failed"):
                break
            sleep(.02)
        self.assertEqual(state["state"],"complete")
        result = state["result"]
        self.assertEqual(result["files"],manifest)
        code, md = local(port,task+"/result.md")
        self.assertEqual(code,200)
        return task,result,md

    def accepted(self, stock):
        with running_service(self.db) as port:
            task, result, md = self.register(port, material(stock=stock))
            self.assertEqual(result["mode"],"literal-fields")
            text = result["text"]
            self.assertTrue(text.startswith('「报价」最低原文数值（并列 2 份）：附件 2 · "南仓报价.docx"；附件 3 · "西仓报价.xlsx"'))
            wordpos = ("正文第 1 张表，第 3 行（字段第 1 列 / 值第 2 列）" if stock else "正文第 2 段")
            references = [
                '附件 2 · "南仓报价.docx" · '+wordpos+'：「报价」 = "12040.00 CNY"',
                '附件 3 · "西仓报价.xlsx" · 工作表 "核对记录"，字段 A13 / 值 B13：「报价」 = "12,040 CNY"',
                '附件 1 · "北仓报价.txt" · 第 3 行：「报价」 = "12,040.01 CNY"']
            self.assertEqual([text.index(ref) for ref in references], sorted(text.index(ref) for ref in references))
            self.assertNotIn("100 CNY",text)
            self.assertNotIn("字段 A4 / 值 B4",text)
            self.assertIn(text.encode(),md)
        with running_service(self.db) as port:
            self.assertEqual(local(port,task)[1]["result"],result)
            self.assertEqual(local(port,task+"/result.md"),(200,md))
            if stock:
                status, preview = local(port,task+"/sources/1",{})
                self.assertEqual(status,200)
                self.assertEqual((preview["kind"],preview["field"],preview["value"]),("word_table","报价","12040.00 CNY"))
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"changed workbook",task.rsplit("/",1)[-1],"西仓报价.xlsx"))
            db.commit()
        with running_service(self.db) as port:
            state=local(port,task)[1]
            self.assertEqual((state["state"],state["result"]),("failed",None))
            self.assertEqual(local(port,task+"/result.md")[0],409)

    def test_real_registered_mixed_numeric(self):
        self.accepted(False)

    @skipUnless(Document is not None and Workbook is not None,"stock Office writers unavailable")
    def test_real_stock_office_numeric(self):
        self.accepted(True)

    def test_unmatched_units_ambiguous_missing_and_duplicates_no_partial_ranking(self):
        rows = material()
        copied = (rows[0],("改名.txt",rows[0][1]),rows[2])
        cases=((material(sheet=True),"数值或单位"),
               (material(sheet="12,040 USD"),"单位不一致"),
               (material(sheet=12040),"单位不一致"),
               (material(sheet="012040 CNY"),"数值或单位"),
               (material(sheet="1.204e4 CNY"),"数值或单位"),
               (material(sheet="2026-12-01"),"数值或单位"),
               (material(sheet="12000-13000 CNY"),"数值或单位"),
               (material(txt="$12041",word="$12040",sheet="$12040"),"币种"),
               (material(key="旧报价"),"未找到"),
               (material(twice=True),"出现 2 次"), (copied,"重复"))
        with running_service(self.db) as port:
            for batch, why in cases:
                with self.subTest(reason=why):
                    _,result,_=self.register(port,batch)
                    self.assertEqual(result["mode"],"literal-fields")
                    text=result["text"]
                    self.assertTrue(text.startswith("未比较数值"),text)
                    self.assertIn(why,text)
                    for leaked in (' = "',"12,040.01 CNY","12040.00 CNY","12,040 CNY","原文数值（并列"):
                        self.assertNotIn(leaked,text)

    def test_highest_unformatted_number_and_bare_text_have_exact_decimal_semantics(self):
        from test_attachment_typed_field import book, typed_row
        txt,doc,_=material(txt="10.02",word="10.010")
        n,raw,_=book(typed_row(13,F,"n","10.011"))
        with running_service(self.db) as port:
            _,result,_=self.register(port,(txt,doc,(n,raw)),HIGH)
            self.assertIn('「报价」最高原文数值：附件 1 · "北仓报价.txt"',result["text"])
            self.assertIn('全部原文均未标注单位',result["text"])
            self.assertLess(result["text"].index(' = "10.02"'), result["text"].index(' = "10.011"'))
            self.assertLess(result["text"].index(' = "10.011"'), result["text"].index(' = "10.010"'))

    def test_actual_typed_date_formula_styling_and_scientific_cells_do_not_compare(self):
        from attachment_numeric_comparison import NumericComparison
        from attachment_typed_field import check_mixed_numeric
        from test_attachment_typed_field import book, cols, typed_row
        first=tuple((n,r,sha256(r).hexdigest()) for n,r in material()[:2])
        formula=cols(13,F).replace("</row>", '<c r="B13"><f>10000+2040</f><v>12040</v></c></row>')
        styled=typed_row(13,F,"n","12040").replace('<c r="B13"', '<c s="4" r="B13"')
        for row, verdict in ((typed_row(13,F,"d","2026-12-01"),"numeric-compare"),
                             (typed_row(13,F,"n","1.204E4"),"numeric-compare"),
                             (formula,"unsupported"),(styled,"unsupported")):
            with self.subTest(row=row):
                originals=first+(book(row),)
                pins=tuple((n,h) for n,_,h in originals)
                card=check_mixed_numeric(NumericComparison.parse(Q),originals,sealed_manifest=pins)
                self.assertEqual(card.kind,verdict)
                self.assertNotIn("12,040.01 CNY",card.owner_text)

    def test_preexisting_withheld_history_unchanged(self):
        import server
        old=server._mixed_field_operation
        with patch.object(server,"_mixed_field_operation",side_effect=lambda op: False if type(op).__name__=="NumericComparison" else old(op)):
            with running_service(self.db) as port:
                task,original,md=self.register(port,material())
                self.assertEqual(original["mode"],"attachment-withheld")
        with running_service(self.db) as port:
            self.assertEqual(local(port,task)[1]["result"],original)
            self.assertEqual(local(port,task+"/result.md"),(200,md))
