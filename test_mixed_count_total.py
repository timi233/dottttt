"""Owner-local conversation: sum a stated count from every sealed original, or none."""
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

Q = "这三份附件的设备数量合计是多少？"
F = "设备数量"


def material(*, stock=False, txt="1,023", word="8", key=F, sheet=17, twice=False):
    doc = [("旧设备数量", "17"), (F, word)]
    if twice:
        doc.append((F, word))
    return (
        ("一号库.txt", ("\ufeff原设备数量：17\r\n\r\n设备数量："+txt+"\r\n").encode()),
        ("二号库.docx", office_word(doc, stock=stock)),
        ("三号库.xlsx", office_sheet(((6, "旧设备数量", 17), (11, key, sheet)), stock=stock)),
    )


class MixedCount(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "records.sqlite"
        self.model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))

    def tearDown(self):
        self.model.assert_not_called()

    def register(self, port, rows):
        manifest = [{"filename":name,"sha256":sha256(raw).hexdigest()} for name,raw in rows]
        _, thread = local(port, "/api/assistant/threads", {"title":"不同库房设备点数"})
        rid = uuid4().hex
        code, receipt = local(port, "/api/assistant/threads/"+thread["id"]+"/attachment-batches",
                              {"request_id":rid, "instruction":Q, "expected":3, "files":manifest})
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
            task, result, md = self.register(port,material(stock=stock))
            self.assertEqual(result["mode"],"literal-fields")
            text=result["text"]
            self.assertIn("「设备数量」合计：1,048（原文均未标单位）",text)
            for locator, literal in (
                    ('附件 1 · "一号库.txt" · 第 3 行', '1,023'),
                    ('附件 2 · "二号库.docx" · '+("正文第 1 张表，第 3 行（字段第 1 列 / 值第 2 列）" if stock else "正文第 2 段"), '8'),
                    ('附件 3 · "三号库.xlsx" · 工作表 "核对记录"，字段 A11 / 值 B11', '17')):
                self.assertIn(locator+'：「设备数量」 = "'+literal+'"',text)
            self.assertNotIn("字段 A6 / 值 B6",text)
            self.assertNotIn("正文第 1 段",text)
            self.assertIn(text.encode(),md)
        with running_service(self.db) as port:
            self.assertEqual(local(port,task)[1]["result"],result)
            self.assertEqual(local(port,task+"/result.md"),(200,md))
            # The pre-existing desktop paragraph viewer is independent of this
            # sum. Only stock tables require a separate, exact-field proof.
            self.assertEqual(local(port,task+"/sources/1",{})[0],409 if stock else 200)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"changed workbook",task.rsplit("/",1)[-1],"三号库.xlsx"))
            db.commit()
        with running_service(self.db) as port:
            state=local(port,task)[1]
            self.assertEqual((state["state"],state["result"]),("failed",None))
            self.assertEqual(local(port,task+"/result.md")[0],409)

    def test_real_registered_mixed_count(self):
        self.accepted(False)

    @skipUnless(Document is not None and Workbook is not None,"stock Office writers unavailable")
    def test_real_stock_office_count(self):
        self.accepted(True)

    def test_invalid_counts_do_not_leak_partial_values(self):
        rows=material()
        copied=(rows[0],("改名.txt",rows[0][1]),rows[2])
        cases=((material(sheet=True),"非负整数"), (material(sheet="017"),"非负整数"),
               (material(sheet="17.0"),"非负整数"), (material(sheet="2026-11-02"),"非负整数"),
               (material(txt="1,023 台"),"单位不一致"), (material(key="备用设备数量"),"未找到"),
               (material(twice=True),"出现 2 次"), (copied,"重复"))
        with running_service(self.db) as port:
            for batch, why in cases:
                with self.subTest(why=why, file=batch[1][0]):
                    _,result,_=self.register(port,batch)
                    self.assertEqual(result["mode"],"literal-fields")
                    text=result["text"]
                    self.assertTrue(text.startswith("未合计"),text)
                    self.assertIn(why,text)
                    for leaked in ('1,023',' = "8"',' = "17"','1,048','1,031'):
                        self.assertNotIn(leaked,text)
            _,result,_=self.register(port,material(txt="0 台",word="8 台",sheet="17 台"))
            self.assertIn("合计：25 台",result["text"])

    def test_actual_typed_date_and_display_only_workbooks_do_not_count(self):
        from attachment_numeric_comparison import CountTotal
        from attachment_typed_field import check_mixed_count
        from test_attachment_typed_field import book, cols, typed_row
        txt,doc,_ = material()
        def sealed(pair):
            name,raw=pair
            return name,raw,sha256(raw).hexdigest()
        first=(sealed(txt),sealed(doc))
        formula=cols(11,F).replace("</row>", '<c r="B11"><f>8+9</f><v>17</v></c></row>')
        styled=typed_row(11,F,"n","17").replace('<c r="B11"', '<c s="4" r="B11"')
        for row, verdict in ((typed_row(11,F,"d","2026-12-01"),"count-total"),
                             (typed_row(11,F,"n","1.7E1"),"count-total"),
                             (formula,"unsupported"),(styled,"unsupported")):
            with self.subTest(row=row):
                originals=first+(book(row),)
                pins=tuple((n,h) for n,_,h in originals)
                card=check_mixed_count(CountTotal.parse(Q),originals,sealed_manifest=pins)
                self.assertEqual(card.kind,verdict)
                self.assertNotIn("1,023",card.owner_text)
                if verdict=="count-total":
                    self.assertIn("未合计",card.owner_text)
                else:
                    self.assertEqual(card.owner_text,"")

    def test_preexisting_withheld_history_is_not_reprocessed(self):
        # Exercise the legacy product dispatch on real uploads, then read that exact
        # committed result with the new handler. An upgrade must not rerun old work.
        import server
        old=server._mixed_field_operation
        with patch.object(server,"_mixed_field_operation",side_effect=lambda op: False if type(op).__name__=="CountTotal" else old(op)):
            with running_service(self.db) as port:
                task, original, markdown=self.register(port,material())
                self.assertEqual(original["mode"],"attachment-withheld")
        with running_service(self.db) as port:
            self.assertEqual(local(port,task)[1]["result"],original)
            self.assertEqual(local(port,task+"/result.md"),(200,markdown))
