"""Fresh ordinary conversation: one report over several exact fields and all three originals."""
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


FIELDS = ("归档代号", "交接状态", "复核人", "凭证标记")
QUESTION = "这三份附件的「归档代号」、「交接状态」、「复核人」和「凭证标记」一致吗？"
AGREE, FIRST, SECOND = "Batch-A908", "state-ready-035", "state-pending-024"
MISSING, DUPLICATE = "reviewer-hidden-801", "record-hidden-643"


def originals(*, stock):
    known = ((FIELDS[0],AGREE), (FIELDS[1],FIRST), (FIELDS[2],MISSING), (FIELDS[3],DUPLICATE))
    # Different physical lines, paragraphs and cells, with a distractor
    # whose value is identical to the common field's value.
    return (
        ("复核.txt", ("原归档代号："+AGREE+"\n\n"+"\n".join(k+"："+v for k,v in known)).encode()),
        ("复核.docx", office_word((("备用代号",AGREE), *known, (FIELDS[3],DUPLICATE)), stock=stock)),
        ("复核.xlsx", office_sheet(((2,"曾用归档代号",AGREE),(6,FIELDS[0],AGREE),(8,FIELDS[1],SECOND),
                                     (10,"原复核人",MISSING),(12,FIELDS[3],DUPLICATE)),stock=stock)),
    )


class MixedMultiFieldReport(TestCase):
    def workflow(self, *, stock):
        db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        rows = originals(stock=stock)
        manifest = [{"filename":n,"sha256":sha256(raw).hexdigest()} for n,raw in rows]
        with running_service(db) as port:
            _, owner = local(port,"/api/assistant/threads", {"title":"三件原件对照"})
            collection = "/api/assistant/threads/"+owner["id"]+"/attachment-batches"
            rid = uuid4().hex
            code, receipt = local(port,collection,{"request_id":rid, "instruction":QUESTION, "expected":3,"files":manifest})
            self.assertEqual(code,201)
            task = "/api/tasks/"+receipt["batch_id"]
            for i,(name,raw) in enumerate(rows):
                code,_ = local(port,task+"/files",{"event_id":f"{rid}:{i}","filename":name,"data":b64encode(raw).decode()})
                self.assertEqual(code,200)
            deadline = monotonic()+5
            while monotonic()<deadline:
                _,state = local(port,task)
                if state["state"] in ("complete","failed"):
                    break
                sleep(.02)
            self.assertEqual(state["state"],"complete")
            result = state["result"]
            self.assertEqual(result["mode"],"literal-fields")
            self.assertEqual(result["files"],manifest)
            text = result["text"]
            sections = text.split("\n\n")
            self.assertEqual(len(sections),5)
            self.assertIn("4 个原文字段",sections[0])
            a,b,c,d = sections[1:]
            # Independent, ordered expected physical positions: TXT has
            # header-like distractor and blank line; Word has distractor;
            # XLSX has sparse physical rows rather than logical row indexes.
            wordpos = lambda n: (f"正文第 1 张表，第 {n+1} 行（字段第 1 列 / 值第 2 列）"
                                 if stock else f"正文第 {n} 段")
            for section,field,where,paragraph,cell in zip(sections[1:], FIELDS,(3,4,5,6),(2,3,4,5),(6,8,None,12),strict=True):
                self.assertIn(f"「{field}」",section)
                self.assertIn(f'附件 1 · "复核.txt" · 第 {where} 行',section)
                self.assertIn('附件 2 · "复核.docx"',section)
                self.assertIn(wordpos(paragraph),section)
                self.assertIn('附件 3 · "复核.xlsx"',section)
                if cell is not None:self.assertIn(f"字段 A{cell} / 值 B{cell}",section)
            self.assertIn(f'3 份原件均记录为 "{AGREE}"',a)
            self.assertNotIn("第 1 行",a)
            self.assertNotIn("字段 A2 / 值 B2",a)
            self.assertIn("未选择其中任何一份",b)
            self.assertIn(FIRST,b)
            self.assertIn(SECOND,b)
            self.assertIn("未找到",c)
            self.assertIn("出现 2 次",d)
            self.assertIn(wordpos(6),d)
            self.assertNotIn(MISSING,text)
            self.assertNotIn(DUPLICATE,text)
            self.assertNotIn("字段 A10 / 值 B10",c)
            code,markdown=local(port,task+"/result.md")
            self.assertEqual(code,200)
            self.assertIn(text.encode(),markdown)
            self.assertNotIn(MISSING.encode(),markdown)
            self.assertNotIn(DUPLICATE.encode(),markdown)
        with running_service(db) as port:
            self.assertEqual(local(port,task)[1]["result"],result)
            self.assertEqual(local(port,task+"/result.md"),(200,markdown))
            if stock:
                # No multi-field report can implicitly grant the existing
                # single selected Word-table value action.
                self.assertEqual(local(port,task+"/sources/1",{})[0],409)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                         (b"damaged synthetic workbook",receipt["batch_id"],"复核.xlsx"))
            conn.commit()
        with running_service(db) as port:
            status=local(port,task)[1]
            self.assertEqual((status["state"],status["result"]),("failed",None))
            self.assertEqual(local(port,task+"/result.md")[0],409)
        model.assert_not_called()

    def test_dependency_free_fresh_report(self):
        self.workflow(stock=False)

    @skipUnless(Document is not None and Workbook is not None,"stock Office writers unavailable")
    def test_stock_fresh_report(self):
        self.workflow(stock=True)

    def test_no_partial_report_for_unsupported_layout_or_typed_target(self):
        from attachment_typed_field import check_typed_fields
        from literal_fields import requested
        from test_attachment_typed_field import book, cols, typed_row, txt, word

        self.assertIsNone(requested(QUESTION))
        keys = FIELDS[:2]
        a = txt(f"{keys[0]}：{AGREE}\n{keys[1]}：{FIRST}")
        b = word(f"{keys[0]}：{AGREE}",f"{keys[1]}：{FIRST}")
        for c in (book(cols(6,keys[0],AGREE),typed_row(8,keys[1],"n","1")),
                  book(cols(6,keys[0],AGREE),cols(8,keys[1],FIRST),cols(9,"残缺",""))):
            rows = (a,b,c)
            pins = tuple((n,h) for n,_,h in rows)
            verdict = check_typed_fields(keys, rows, sealed_manifest=pins)
            self.assertEqual((verdict.kind,verdict.owner_text),("unsupported",""))
            self.assertEqual(check_typed_fields((keys[0],keys[0]),rows,sealed_manifest=pins).kind,"unavailable")
