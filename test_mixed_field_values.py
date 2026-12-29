"""One explicit owner-local listing of raw data, not a semantic comparison."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from contextlib import closing
from unittest import TestCase,skipUnless
from unittest.mock import patch

from test_attachment_typed_field import src,book,cols,typed_row
from test_fresh_offline_task_acceptance import Document,office_word
from test_task_alerts import running_service
import test_word_table_source_preview as fixture

FIELDS=("设备型号","设备数量","报价")
Q="逐份列出这三份附件中「设备型号」、「设备数量」和「报价」的原文值"
OLD="这三份附件的「设备型号」、「设备数量」和「报价」一致吗？"


def material(*,stock=False,missing=False,duplicate=False):
    doc=[("旧设备型号","MDL-711"),(FIELDS[0],"MDL-714"),
         (FIELDS[1],"000916"),(FIELDS[2],"3721.25 CNY")]
    if duplicate:
        doc.append((FIELDS[0],"MDL-729"))
    return (
        src("三号盘点.txt",("\ufeff旧设备型号：MDL-711\r\n\r\n设备型号：MDL-712\r\n设备数量：000915\r\n报价：3700.00 CNY").encode()),
        src("四号盘点.docx",office_word(tuple(doc),stock=stock)),
        book(cols(3,"旧设备型号","MDL-711"),cols(8,FIELDS[0],"MDL-716"),
             typed_row(12,"旧设备数量" if missing else FIELDS[1],"n","917"),
             typed_row(19,FIELDS[2],"n","3742.5")),
    )


class MixedFieldValues(TestCase):
    call=fixture.WordTableSourcePreview.call
    start=fixture.WordTableSourcePreview.start

    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"evidence.sqlite"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def accepted(self,stock=False):
        rows=material(stock=stock)
        with running_service(self.path) as port:
            task,_,result=self.start(port,rows,prompt=Q)
            self.assertEqual(result["mode"],"literal-fields")
            text=result["text"]
            sections=text.split("\n\n")
            self.assertEqual(len(sections),4)
            self.assertIn("完整字段 3/3",sections[0])
            for i,values in enumerate((("MDL-712","MDL-714","MDL-716"),
                                       ("000915","000916","917"),("3700.00 CNY","3721.25 CNY","3742.5"))):
                section=sections[i+1]
                self.assertIn("「"+FIELDS[i]+"」",section)
                where=(f"正文第 1 张表，第 {i+3} 行（字段第 1 列 / 值第 2 列）" if stock else f"正文第 {i+2} 段")
                cell=(8,12,19)[i]
                for label,v,kind in ((f'附件 1 · "三号盘点.txt" · 第 {i+3} 行',values[0],"文本"),
                        (f'附件 2 · "四号盘点.docx" · {where}',values[1],"文本"),
                        (f'附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A{cell} / 值 B{cell}',values[2],
                         "文本" if i==0 else "数值（未格式化）")):
                    self.assertIn(label+'："'+v+'"〔原文类型：'+kind+'〕',section)
            self.assertNotIn("MDL-711",text)
            code,md=self.call(port,task+"/result.md")
            self.assertEqual(code,200);self.assertIn(text.encode(),md)
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            self.assertNotEqual(self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B12"})[0],200)
            if stock:
                self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"changed original",task.rsplit("/",1)[-1],rows[2][0]))
            db.commit()
        with running_service(self.path) as port:
            state=self.call(port,task)[1]
            self.assertEqual((state["state"],state["result"]),("failed",None))
            self.assertEqual(self.call(port,task+"/result.md")[0],409)
        self.model.assert_not_called()

    def test_complete_raw_lexical_and_typed_report(self):
        self.accepted()

    @skipUnless(Document is not None,"stock original writer unavailable")
    def test_stock_word_table_complete(self):
        self.accepted(stock=True)

    def test_missing_or_duplicate_fields_no_partial_values_and_overall_truth(self):
        with running_service(self.path) as port:
            task,_,result=self.start(port,material(missing=True,duplicate=True),prompt=Q)
            self.assertEqual(result["mode"],"literal-fields")
            text=result["text"]
            self.assertIn("完整字段 1/3",text)
            self.assertIn("部分核对",text)
            self.assertIn("出现 2 次",text)
            self.assertIn("未找到",text)
            for hidden in ("MDL-712","MDL-714","MDL-716","MDL-729","000915","000916","917"):
                self.assertNotIn(hidden,text)
            for shown in ("3700.00 CNY","3721.25 CNY","3742.5"):
                self.assertIn(shown,text)
            md=self.call(port,task+"/result.md")[1]
            self.assertIn(text.encode(),md)
        self.model.assert_not_called()

    def test_old_typed_comparison_stays_withheld_and_old_listing_not_replayed(self):
        import server
        old=server._desktop_answer
        with patch.object(server,"_desktop_answer",side_effect=lambda prompt: None if prompt==Q else old(prompt)):
            with running_service(self.path) as port:
                task,_,old_result=self.start(port,material(),prompt=Q)
                self.assertEqual(old_result["mode"],"attachment-withheld")
                md=self.call(port,task+"/result.md")[1]
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,task)[1]["result"],old_result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            _,_,legacy=self.start(port,material(),prompt=OLD)
            self.assertEqual(legacy["mode"],"attachment-withheld")
        self.model.assert_not_called()


    def test_unsupported_workbook_structure_never_discloses_any_field(self):
        # Original workbook is a valid literal grid but not the bounded A/B
        # field structure: unrelated column C invalidates the whole report.
        rows=material()
        bad=book(cols(8,FIELDS[0],"MDL-716"),typed_row(12,FIELDS[1],"n","917"),
                 typed_row(19,FIELDS[2],"n","3742.5"),
                 '<row r="21"><c r="C21" t="inlineStr"><is><t>unexpected</t></is></c></row>')
        with running_service(self.path) as port:
            _,_,result=self.start(port,(*rows[:2],bad),prompt=Q)
            self.assertEqual(result["mode"],"attachment-withheld")
            for hidden in ("MDL-712","000915","3700.00 CNY","3742.5"):
                self.assertNotIn(hidden,result["text"])
        self.model.assert_not_called()

    def test_natural_locative_three_originals_export_and_cold_reopen(self):
        reports = []
        rows = material()
        with running_service(self.path) as port:
            for locative in ("中的", "里的"):
                prompt = Q.replace("附件中", "附件"+locative)
                with self.subTest(locative=locative):
                    task, _, result = self.start(port, rows, prompt=prompt)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertEqual(result["files"], [
                        {"filename": name, "sha256": digest} for name, _, digest in rows])
                    report = result["text"]
                    self.assertIn("完整字段 3/3", report)
                    for exact in ('附件 1 · "三号盘点.txt" · 第 3 行："MDL-712"',
                                  '附件 2 · "四号盘点.docx" · 正文第 2 段："MDL-714"',
                                  '附件 3 · "清单.xlsx" · 工作表 "项目"，字段 A8 / 值 B8："MDL-716"',
                                  '"000915"〔原文类型：文本〕', '"917"〔原文类型：数值（未格式化）〕'):
                        self.assertIn(exact, report)
                    self.assertNotIn("MDL-711", report)
                    code, md = self.call(port, task+"/result.md")
                    self.assertEqual(code, 200)
                    self.assertIn(report.encode(), md)
                    reports.append((task, result, md))
        with running_service(self.path) as port:
            for task, result, md in reports:
                self.assertEqual(self.call(port, task)[1]["result"], result)
                self.assertEqual(self.call(port, task+"/result.md"), (200, md))
        self.model.assert_not_called()

    def test_old_unanswered_locative_result_is_not_reinterpreted_on_restart(self):
        from attachment_typed_field import MixedFieldValues
        question = Q.replace("附件中", "附件里的")
        original = MixedFieldValues.parse
        with patch.object(MixedFieldValues, "parse", side_effect=lambda q:
                          None if q == question else original(q)):
            with running_service(self.path) as port:
                task, _, old = self.start(port, material(), prompt=question)
                self.assertEqual(old["mode"], "attachment-withheld")
                self.assertNotIn("MDL-712", old["text"])
                code, md = self.call(port, task+"/result.md")
                self.assertEqual(code, 200)
        with running_service(self.path) as port:
            self.assertEqual(self.call(port, task)[1]["result"], old)
            self.assertEqual(self.call(port, task+"/result.md"), (200, md))
        self.model.assert_not_called()

    def test_locative_aliases_preserve_scope_and_exact_field_boundaries(self):
        from attachment_typed_field import MixedFieldValues
        from server import desktop_lookup
        canonical = MixedFieldValues.parse(Q)
        for word in ("中", "中的", "里", "里的", "的"):
            question = Q.replace("附件中", "附件"+word)
            self.assertEqual(desktop_lookup(question, expected=3), canonical)
            for altered in (question+"但只列最新一份", question.replace("「设备型号」", "前两份「设备型号」"),
                            question.replace("「报价」", "「设备型号」")):
                with self.subTest(altered=altered), self.assertRaises(ValueError):
                    desktop_lookup(altered, expected=3)
            with self.assertRaises(ValueError):
                desktop_lookup(question, expected=2)

    def test_parser_never_ignores_added_condition_or_wrong_source_count(self):
        from attachment_typed_field import MixedFieldValues
        from server import desktop_lookup
        for bad in (Q+"并计算合计",Q.replace("和「报价」","和「设备型号」"),Q.replace("三份","九份")):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                MixedFieldValues.parse(bad)
        with self.assertRaises(ValueError):
            desktop_lookup(Q,expected=2)
