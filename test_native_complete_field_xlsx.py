"""Native ordinary chat selects only already-complete typed fields in a partial report."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt,word,book,cols,typed_row

Q="逐份列出这三份附件中「箱柜编号」、「点件数」、「启封」和「点检日期」的原文值"
FIRST={"sheet":"项目","cell":"B17","field":"启封","cell_type":"boolean"}
SECOND={"sheet":"项目","cell":"B25","field":"点检日期","cell_type":"date"}


def material():
    return (txt("箱柜编号：LOCK-A71\n点件数：00016\n启封：现场未开启\n点检日期：2026-11-23","现场清点.txt"),
            word("箱柜编号：LOCK-A72","点件数：00017","启封：检查时开启","点检日期：2026-11-24","箱柜编号：LOCK-A73",name="交接记录.docx"),
            book(cols(6,"箱柜编号","LOCK-A74"),typed_row(10,"旧点件数","n","18"),
                 typed_row(17,"启封","b","0"),typed_row(25,"点检日期","d","2026-11-26"),
                 typed_row(29,"旧启封","b","0")))


def exercise(folder,mode):
    case=native.OrdinaryMemoryNative()
    original=AssistantAPI.request
    writes,owners=[],[]
    pending,release=Event(),Event()
    phase=0;task=None
    rows=material();paths=[]
    for name,raw,_ in rows:
        p=folder/name;p.write_bytes(raw);paths.append(str(p))

    def request(api,path,data=None,**kwargs):
        if data is not None:
            writes.append((path,data,kwargs.get("source_preview",False)))
        record=original(api,path,data,**kwargs)
        if path.endswith("/cell"):
            case.assertEqual(record["kind"],"xlsx-field-cell")
            case.assertEqual(record["field"],data["field"])
            case.assertEqual(record["cell_type"],data["cell_type"])
            if mode=="foreign":
                return {**record,"cell_type":"number"}
            if mode=="switch":
                pending.set()
                case.assertTrue(release.wait(5),"other thread not opened")
        return record

    def card(app):
        return app.attachment_card.get("1.0","end-1c")

    def picker(app,owner):
        ix=next(i for i,r in enumerate(app.thread_rows) if r["id"]==owner)
        app.threads.selection_clear(0,"end");app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def source_calls():
        return [(p,d,k) for p,d,k in writes if "/sources/" in p]

    def drive(app):
        nonlocal phase,task
        if not app.snapshot or (phase not in (6,7) and app.active):
            return False
        if phase==0:
            owners[:]=[original(app.api,BASE+"/threads",{"title":"同名箱柜"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif phase==1:
            if app.chat_id!=owners[0]:
                if any(r["id"]==owners[0] for r in app.thread_rows):
                    picker(app,owners[0])
                return False
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *a,**kw:tuple(paths)):
                app.attach_button.invoke()
        elif phase==2:
            case.assertEqual(app.attachment_list.size(),3)
            app.compose.insert("1.0",Q);app.send_button.invoke()
        elif phase==3:
            links=original(app.api,thread_path(owners[0])+"/task-links")["tasks"]
            if not links or links[0]["state"]!="complete":
                if links:case.assertNotEqual(links[0]["state"],"failed")
                app.refresh(explicit=True);return False
            task=links[0]["task_id"]
            if app.attachment_history_rows!=((task,"complete"),):
                app.refresh(explicit=True);return False
            app.attachment_history_button.invoke();app.attachment_read.invoke()
        elif phase==4:
            case.assertIn("部分核对 · 3 份附件",card(app))
            case.assertIn("完整字段 2/4",card(app))
            for hidden in ("LOCK-A71","LOCK-A72","LOCK-A73","LOCK-A74","00016","00017"):
                case.assertNotIn(hidden,card(app))
            case.assertTrue(app.attachment_table_actions.winfo_manager(),
                            "ordinary native partial result has no explicit complete-field Excel source")
            if not app.attachment_table_read.winfo_viewable():return False
            values=app.attachment_table_choice.cget("values")
            case.assertEqual(len(values),2)
            case.assertIn("「启封」",values[0]);case.assertIn("项目!B17",values[0])
            case.assertIn("「点检日期」",values[1]);case.assertIn("项目!B25",values[1])
            case.assertEqual(source_calls(),[])
            if mode=="damaged":
                with closing(sqlite3.connect(folder/"ordinary.sqlite")) as db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"changed nonselected txt",task,rows[0][0]));db.commit()
            app.attachment_table_read.invoke()
            phase=6 if mode=="switch" else 8
            return False
        elif phase==6:
            if not pending.is_set():return False
            picker(app,owners[1])
        elif phase==7:
            if app.chat_id!=owners[1]:return False
            release.set()
        elif phase==8:
            expected=[] if mode=="damaged" else [(f"/api/tasks/{task}/sources/2/cell",FIRST,True)]
            case.assertEqual(source_calls(),expected)
            case.assertEqual(len(writes),4+len(expected))
            if mode=="switch":
                case.assertEqual(app.chat_id,owners[1])
                case.assertNotIn("项目!B17",card(app));case.assertFalse(app.attachment_table_actions.winfo_viewable())
                return True
            if mode in ("foreign","damaged"):
                case.assertIn("未显示原文",card(app))
                case.assertNotIn("项目!B17：0",card(app))
                case.assertFalse(app.attachment_table_actions.winfo_viewable())
                return True
            case.assertIn("「启封」",card(app));case.assertIn("项目!B17：0",card(app))
            case.assertIn("布尔值（0 = FALSE）",card(app))
            case.assertNotIn("项目!B29",card(app));case.assertNotIn("2026-11-26",card(app))
            if mode=="visible_damage":
                with closing(sqlite3.connect(folder/"ordinary.sqlite")) as db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"changed after source displayed",task,rows[0][0]));db.commit()
                phase=10
                app.refresh(explicit=True)
                return False
            app.attachment_table_choice.current(1);app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
        elif phase==9:
            # Make the next explicit click a separate native event, only
            # after the selected source button is mapped and enabled again.
            # No repeat click: a single invoke must launch the new source.
            if (not app.attachment_table_read.winfo_viewable()
                    or app.attachment_table_read.instate(("disabled",))):
                return False
            case.assertEqual(app.attachment_table_choice.current(),1)
            case.assertEqual(source_calls(),[(f"/api/tasks/{task}/sources/2/cell",FIRST,True)])
            case.assertEqual(len(writes),5)
            app.attachment_table_read.invoke()
            case.assertIn(("attachment-table",owners[0],task),app.active)
            phase=11
            return False
        elif phase==10:
            if app.attachment_table_actions.winfo_viewable():
                return False
            case.assertNotIn("项目!B17：0",card(app))
            case.assertEqual(source_calls(),[(f"/api/tasks/{task}/sources/2/cell",FIRST,True)])
            case.assertEqual(len(writes),5)
            return True
        else:
            case.assertEqual(source_calls(),[(f"/api/tasks/{task}/sources/2/cell",p,True) for p in (FIRST,SECOND)])
            case.assertIn("「点检日期」",card(app));case.assertIn("日期（未格式化）",card(app))
            case.assertIn("项目!B25：2026-11-26",card(app))
            case.assertNotIn("项目!B17：0",card(app))
            case.assertEqual(len(writes),6)
            case.assertEqual(original(app.api,thread_path(owners[1])+"/task-links")["tasks"],[])
            case.assertEqual(len(app.api.tasks()),1)
            return True
        phase+=1
        return False

    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("offline only")):
        try:case.run_app(folder/"ordinary.sqlite",drive)
        finally:release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated service required")
class NativeCompleteFieldXlsx(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3000:])

    def test_partial_report_two_complete_typed_fields_can_be_independently_selected(self):
        self.check("normal")
    def test_same_raw_value_wrong_type_does_not_display(self):
        self.check("foreign")
    def test_other_original_damage_prevents_even_explicit_cell_read(self):
        self.check("damaged")
    def test_late_selected_field_cannot_enter_another_thread(self):
        self.check("switch")
    def test_open_value_retires_on_refresh_after_other_original_is_damaged(self):
        self.check("visible_damage")


class CompleteFieldMetadata(unittest.TestCase):
    def test_actual_sealed_result_only_supplies_exact_complete_field_metadata(self):
        from assistant_desktop import _read_attachment_detail,_mixed_complete_field_xlsx_citations
        from test_task_alerts import running_service
        from test_word_table_source_preview import WordTableSourcePreview
        self.call=WordTableSourcePreview.call.__get__(self)
        self.start=WordTableSourcePreview.start.__get__(self)
        with TemporaryDirectory() as folder, patch("server.ask_model",side_effect=AssertionError("offline only")) as model:
            with running_service(Path(folder)/"receipt.sqlite") as port:
                path,thread,result=self.start(port,material(),prompt=Q)
                task=path.rsplit("/",1)[-1]
                api=AssistantAPI(port)
                detail=_read_attachment_detail(api,thread,task)
                self.assertEqual([(c.field,c.address,c.cell_type,c.value) for c in detail.cells],
                                 [("启封","B17","boolean","0"),("点检日期","B25","date","2026-11-26")])
                answer,manifest=result["text"],result["files"]
                for bad in (answer.replace("完整字段 2/4","完整字段 3/4"),
                            answer.replace("字段 3 · 「启封」","字段 3 · 「另字段」"),
                            answer.replace("字段 A17 / 值 B17","字段 A17 / 值 B18"),
                            answer.replace("布尔值（0 = FALSE）","布尔值（1 = TRUE）"),
                            answer.replace("已核对 3 / 3 份原件的原文值。","已核对 2 / 3 份原件的原文值。")):
                    self.assertEqual(_mixed_complete_field_xlsx_citations(bad,manifest,Q),())
                self.assertEqual(_mixed_complete_field_xlsx_citations(answer,manifest,Q.replace("三份","两份")),())
                self.assertEqual(api.task(task)["result"],result)
            model.assert_not_called()


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux();exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()
