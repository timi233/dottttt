"""Explicit native selection of one complete Word field from a mixed report."""
from contextlib import closing
from pathlib import Path
import sqlite3
import os
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from windows_launcher import InstalledWindow
from test_attachment_typed_field import src, txt, book, cols
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
import test_native_chat_attachments as native_fixture
from test_native_chat_attachments import RecordingAPI
from test_task_alerts import running_service
import test_word_table_source_preview as http_fixture

Q="逐份列出这三份附件中「阀组」、「检测批次」、「备件数」和「审核人」的原文值"
FIELD1={"field":"阀组","table":1,"row":3}
FIELD2={"field":"检测批次","table":2,"row":2}

# The private display can use a different installed Python from the pinned
# writer; only the explicitly generated synthetic stock original is substituted.
STOCK_FIXTURE=os.getenv("DOT_TEST_R91_STOCK_FIXTURE")

def material():
    raw=(Path(STOCK_FIXTURE).read_bytes() if STOCK_FIXTURE else stock_table(
            (("字段","值"),("历史阀组","ZA-62"),("阀组","ZA-62"),("备件数","00073")),
            (("字段","值"),("检测批次","QC-883"),("审核人","S-B"),("审核人","S-C"))))
    return (
        txt("阀组：ZA-61\n检测批次：QC-882\n备件数：00072\n审核人：S-A",name="清单.txt"),
        src("清单.docx",raw),
        book(cols(3,"阀组","ZA-63"),cols(7,"检测批次","QC-884"),
             cols(10,"旧备件数","00074"),cols(12,"审核人","S-D"))
    )

@skipUnless(DOCX_AVAILABLE or STOCK_FIXTURE,"pinned stock Word writer unavailable")
class NativeCompleteFieldWord(TestCase):
    root=native_fixture.TestNativeChatAttachments.root
    pump=native_fixture.TestNativeChatAttachments.pump
    close=native_fixture.TestNativeChatAttachments.close
    call=http_fixture.WordTableSourcePreview.call
    start=http_fixture.WordTableSourcePreview.start

    def open_report(self,root,app,owner,task,*,single=False):
        self.pump(root,lambda:app.chat_id==owner and not app.active
                  and app.attachment_history_rows==((task,"complete"),))
        app.attachment_history_button.invoke();app.attachment_read.invoke()
        self.pump(root,lambda:not app.active and ("完整字段 1/4" if single else "完整字段 2/4") in self.card(app))

    def card(self,app):
        return app.attachment_card.get("1.0","end-1c")

    def exercise(self,mode):
        root,app=self.root(),None
        try:
            with TemporaryDirectory() as folder, patch("server.ask_model",side_effect=AssertionError("offline only")) as model:
                db=Path(folder)/"report.sqlite"
                rows=material()
                if mode=="single":
                    rows=(*rows[:2],txt("阀组：ZA-63",name="第三份.txt"))
                with running_service(db) as port:
                    api,control=RecordingAPI(port),AssistantAPI(port)
                    path,owner,original=self.start(port,rows,prompt=Q)
                    task=path.rsplit("/",1)[-1]
                    app=InstalledWindow(root,api)
                    self.open_report(root,app,owner,task,single=mode=="single")
                    for secret in ("00072","00073","00074","S-A","S-B","S-C","S-D"):
                        self.assertNotIn(secret,self.card(app))
                    sources=lambda:[r for r in api.writes if "/sources/" in r[0]]
                    self.assertEqual(sources(),[])
                    values=app.attachment_table_choice.cget("values")
                    word=[(i,v) for i,v in enumerate(values) if "附件 2" in v]
                    self.assertEqual(len(word),1 if mode=="single" else 2,
                                     "ordinary native report lacks its exact complete Word row choices")
                    self.assertIn("「阀组」",word[0][1]);self.assertIn("第 1 表 / 第 3 行",word[0][1])
                    if mode=="single":
                        self.assertTrue(app.attachment_table_choice.winfo_viewable())
                    else:
                        self.assertIn("「检测批次」",word[1][1]);self.assertIn("第 2 表 / 第 2 行",word[1][1])
                    self.assertFalse(any("备件数" in v or "审核人" in v for v in values))
                    app.attachment_table_choice.current(word[0][0]);app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
                    self.assertTrue(app.attachment_table_read.winfo_viewable())
                    app.compose.insert("1.0","继续保留的草稿")
                    request=api.request
                    def bad(path,data=None,*,source_preview=False):
                        response=request(path,data,source_preview=source_preview)
                        if path.endswith("/row"):
                            response={**response,"word_table_locator":{**response["word_table_locator"],"row":2}}
                        return response
                    if mode=="damaged":
                        with closing(sqlite3.connect(db)) as c,c:
                            c.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                      (b"other origin changed",task,rows[2][0]))
                    with patch.object(api,"request",new=bad if mode=="foreign" else request):
                        app.attachment_table_read.invoke()
                        self.pump(root,lambda:not app.active and
                                  ("不是排版预览" in self.card(app) or "未显示原文" in self.card(app)))
                    call=(f"/api/tasks/{task}/sources/1/row",FIELD1,True)
                    if mode in ("foreign","damaged"):
                        self.assertIn("未显示原文",self.card(app))
                        self.assertNotIn("值：ZA-62",self.card(app))
                        self.assertEqual(sources(),[call] if mode=="foreign" else [])
                        self.assertFalse(app.attachment_table_actions.winfo_viewable())
                    else:
                        for v in ("正文第 1 张表，第 3 行","字段：阀组","值：ZA-62",rows[1][2]):
                            self.assertIn(v,self.card(app))
                        for v in ("历史阀组","检测批次","QC-883","旧备件数","00073","S-B"):
                            self.assertNotIn(v,self.card(app))
                        self.assertEqual(sources(),[call])
                        if mode!="single":
                            app.attachment_table_choice.current(word[1][0]);app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
                            app.attachment_table_read.invoke()
                            self.pump(root,lambda:not app.active and "值：QC-883" in self.card(app))
                            self.assertIn("正文第 2 张表，第 2 行",self.card(app))
                            self.assertNotIn("ZA-62",self.card(app))
                            self.assertEqual(sources(),[call,(f"/api/tasks/{task}/sources/1/row",FIELD2,True)])
                        self.assertEqual(control.task(task)["result"],original)
                    self.assertEqual(app.compose.get("1.0","end-1c"),"继续保留的草稿")
                    self.assertEqual(len(control.tasks()),1)
                model.assert_not_called()
        finally:
            self.close(root,app)

    def test_two_actual_complete_word_rows_are_independently_selected(self):
        self.exercise("normal")

    def test_single_word_choice_in_txt_word_batch_shows_its_field_and_location(self):
        self.exercise("single")

    def test_wrong_row_same_value_never_displays(self):
        self.exercise("foreign")

    def test_damaged_nonselected_original_prevents_read(self):
        self.exercise("damaged")

    def test_old_routes_withhold_and_exact_explicit_rows_survive_restart(self):
        with TemporaryDirectory() as folder, patch("server.ask_model",side_effect=AssertionError) as model:
            path=Path(folder)/"receipt.sqlite"
            rows=material()
            with running_service(path) as port:
                task,thread,result=self.start(port,rows,prompt=Q)
                md=self.call(port,task+"/result.md")
                from assistant_desktop import _mixed_complete_field_word_citations
                text,manifest=result["text"],result["files"]
                valid=_mixed_complete_field_word_citations(text,manifest,Q)
                self.assertEqual([(c.field,c.slot,c.table,c.row,c.value) for c in valid],
                                 [("阀组",2,1,3,"ZA-62"),("检测批次",2,2,2,"QC-883")])
                for forged in (text.replace("完整字段 2/4","完整字段 3/4"),
                               text.replace("字段 1 · 「阀组」","字段 1 · 「其他」"),
                               text.replace("字段第 1 列 / 值第 2 列","字段第 2 列 / 值第 1 列"),
                               text.replace('"ZA-62"〔原文类型：文本〕','"ZA-62"〔原文类型：数值（未格式化）〕')):
                    self.assertEqual(_mixed_complete_field_word_citations(forged,manifest,Q),())
                self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
                endpoint=task+"/sources/1/row"
                expected=[]
                for selected,value in ((FIELD1,"ZA-62"),(FIELD2,"QC-883")):
                    code,proof=self.call(port,endpoint,selected)
                    self.assertEqual(code,200,proof)
                    self.assertEqual(proof["field"],selected["field"])
                    self.assertEqual(proof["value"],value)
                    self.assertEqual(proof["word_table_locator"],{"task_id":task.rsplit("/",1)[-1],"attachment":2,
                        "filename":rows[1][0],"sha256":rows[1][2],"table":selected["table"],"row":selected["row"],
                        "field_column":1,"value_column":2})
                    expected.append((200,proof))
                for payload in ({**FIELD1,"row":2},{**FIELD1,"table":2},{**FIELD1,"field":"历史阀组"},
                                {"field":"备件数","table":1,"row":4},{"field":"审核人","table":2,"row":3},
                                {**FIELD1,"row":True},{**FIELD1,"extra":"x"}):
                    code,error=self.call(port,endpoint,payload)
                    self.assertIn(code,(400,409))
                    self.assertNotIn("word_table_locator",error)
                self.assertEqual(self.call(port,endpoint,FIELD1,origin=False)[0],403)
                self.assertIn(self.call(port,task+"/sources/2/row",FIELD1)[0],(404,409))
            with running_service(path) as port:
                self.assertEqual(self.call(port,endpoint,FIELD1),expected[0])
                self.assertEqual(self.call(port,endpoint,FIELD2),expected[1])
                self.assertEqual(self.call(port,task+"/result.md"),md)
                self.assertEqual(self.call(port,task)[1]["result"],result)
            with closing(sqlite3.connect(path)) as c,c:
                c.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                          (b"changed",task.rsplit("/",1)[-1],rows[0][0]))
            with running_service(path) as port:
                self.assertEqual(self.call(port,endpoint,FIELD1)[0],409)
            model.assert_not_called()
