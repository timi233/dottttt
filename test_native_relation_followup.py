"""Actual native read-only follow-up of the exact currently proved comparison batch."""
from contextlib import closing
from http.client import HTTPConnection
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, book_xml, cols, typed_row

FIELD,TARGET="资产标识","余量"
FIRST,SECOND,THIRD="Aster-71","Quartz-38","Not-present"
def question(entity):
    return f"逐份比较这2份附件中「{FIELD}」为「{entity}」的「{TARGET}」原文字面及原始类型"
FIRST_Q,SECOND_Q=question(FIRST),question(SECOND)


def exercise(folder,mode):
    # Previously typed exact questions may legitimately contain internal
    # slash/dot identifiers even when the natural-sentence helper is narrower.
    FIELD,TARGET = ("资产/标识","余量.1") if mode=="wide-key" else ("资产标识","余量")
    FIRST,SECOND,THIRD = ("Aster-71","Quartz.38","Not-present") if mode=="wide-key" else ("Aster-71","Quartz-38","Not-present")
    def question(entity):
        return f"逐份比较这2份附件中「{FIELD}」为「{entity}」的「{TARGET}」原文字面及原始类型"
    FIRST_Q,SECOND_Q=question(FIRST),question(SECOND)
    case=native.OrdinaryMemoryNative()
    real=AssistantAPI.request
    stage,task=0,None
    owners,writes,received=[],[],[]
    entered,release=Event(),Event()
    old_card,old_md,old_db,window,entry,do_read,view=None,None,None,None,None,None,None
    rows=(txt(f"{FIELD}\t{TARGET}\n{FIRST}\tOld-31\n{SECOND}\t0005","清点.txt"),
          book_xml(cols(1,FIELD,TARGET)+cols(6,FIRST,"Old-32")+typed_row(9,SECOND,"n","5")))
    paths=[]
    for name,raw,_ in rows:
        p=folder/name;p.write_bytes(raw);paths.append(str(p))
    db=folder/"ordinary.sqlite"

    def request(api,path,data=None,**kw):
        if data is not None:writes.append((path,data,kw.get("source_preview",False)))
        result=real(api,path,data,**kw)
        if path.endswith("/relation-followup"):
            received.append(result)
            if mode=="foreign":
                return {**result,"sources":[{**result["sources"][0],"value_anchor":{
                    **result["sources"][0]["value_anchor"],"column":True}},*result["sources"][1:]]}
            if mode in ("late","edit","close"):
                entered.set();case.assertTrue(release.wait(5))
        return result

    def pick(app,thread):
        ix=next(i for i,r in enumerate(app.thread_rows) if r["id"]==thread)
        app.threads.selection_clear(0,"end");app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")
    def walk(w):
        yield w
        for c in w.winfo_children():yield from walk(c)
    def value(widget):return widget.get("1.0","end-1c")
    def replace(widget,text):
        widget.delete(0,"end");widget.insert(0,text)
    def fit(win,widgets):
        win.update_idletasks()
        for w in widgets:
            case.assertTrue(w.winfo_viewable(),str(w))
            case.assertGreaterEqual(w.winfo_width(),w.winfo_reqwidth(),str(w))
            case.assertGreaterEqual(w.winfo_height(),w.winfo_reqheight(),str(w))
            case.assertLessEqual(w.winfo_rootx()+w.winfo_width(),win.winfo_rootx()+win.winfo_width())
            case.assertLessEqual(w.winfo_rooty()+w.winfo_height(),win.winfo_rooty()+win.winfo_height())
    def export(app):
        with closing(HTTPConnection("127.0.0.1",app.api.port,timeout=5)) as conn:
            conn.request("GET",f"/api/tasks/{task}/result.md")
            resp=conn.getresponse();case.assertEqual(resp.status,200);return resp.read()
    def snapshot():
        with closing(sqlite3.connect(db)) as c:
            return tuple(tuple(c.execute(q)) for q in (
                "SELECT * FROM assistant_threads ORDER BY rowid","SELECT * FROM assistant_messages ORDER BY rowid",
                "SELECT * FROM batches ORDER BY rowid","SELECT * FROM files ORDER BY rowid",
                "SELECT * FROM workbench_tasks ORDER BY rowid","SELECT * FROM workbench_chat_task_links ORDER BY rowid"))
    def followups():return [(p,d,f) for p,d,f in writes if p.endswith("/relation-followup")]

    def drive(app):
        nonlocal stage,task,old_card,old_md,old_db,window,entry,do_read,view
        if not app.snapshot or (stage not in (6,7,8) and app.active):return False
        if stage==0:
            owners[:]=[real(app.api,BASE+"/threads",{"title":"同名资产"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage==1:
            if app.chat_id!=owners[0]:
                if any(r["id"]==owners[0] for r in app.thread_rows):pick(app,owners[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *a,**kw:tuple(paths)):
                app.attach_button.invoke()
        elif stage==2:
            case.assertEqual(app.attachment_list.size(),2)
            app.compose.insert("1.0",FIRST_Q);app.send_button.invoke()
        elif stage==3:
            links=real(app.api,thread_path(owners[0])+"/task-links")["tasks"]
            if not links or links[0]["state"] not in ("complete","failed"):
                app.refresh(explicit=True);return False
            case.assertEqual(links[0]["state"],"complete");task=links[0]["task_id"]
            if app.attachment_history_rows!=((task,"complete"),):
                app.refresh(explicit=True);return False
            app.attachment_history_button.invoke()
            button = getattr(app,"attachment_relation_followup",None)
            if button is not None:
                case.assertFalse(button.winfo_manager())
            app.attachment_read.invoke()
        elif stage==4:
            old_card=value(app.attachment_card)
            case.assertIn("Old-31",old_card);case.assertIn("Old-32",old_card)
            old_md=export(app);old_db=snapshot()
            app.compose.insert("1.0","当前另一个未发送的草稿")
            button=getattr(app,"attachment_relation_followup",None)
            case.assertIsNotNone(button,"成功比较结果缺少不重传的明确同批续问入口")
            fit(app.root,[button,app.attachment_table_read])
            case.assertEqual(followups(),[])
            button.invoke();window=app._relation_followup_window
            case.assertIsNotNone(window);window.update_idletasks()
            controls=list(walk(window))
            entry=next(w for w in controls if w.winfo_class()=="TEntry")
            do_read=next(w for w in controls if w.winfo_class()=="TButton" and w.cget("text")=="仅核对此问题")
            labels=[w for w in controls if w.winfo_class()=="TLabel"]
            texts=lambda:[w.cget("text") for w in labels]
            txts=[w for w in controls if w.winfo_class()=="Text"]
            case.assertEqual(len(txts),2)
            origin,view=txts
            case.assertIn(task,value(origin));case.assertIn(FIRST_Q,value(origin))
            for name,_,digest in rows:
                case.assertIn(name,value(origin));case.assertIn(digest,value(origin))
            case.assertEqual(value(view),"")
            case.assertTrue(do_read.instate(["disabled"]))
            replace(entry,FIRST);case.assertTrue(do_read.instate(["disabled"]))
            replace(entry,THIRD if mode=="missing" else SECOND)
            case.assertIn(question(THIRD if mode=="missing" else SECOND),texts())
            for width in (360,420,700):
                window.geometry(f"{width}x500");fit(window,[*labels,do_read])
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            case.assertEqual(value(app.attachment_card),old_card)
            case.assertEqual(followups(),[])
            do_read.invoke()
            case.assertTrue(do_read.instate(["disabled"]))
            if mode in ("late","edit","close"):
                stage=6;return False
        elif stage==5:
            expected_entity=THIRD if mode=="missing" else SECOND
            case.assertEqual(len(followups()),1)
            route,body,origin=followups()[0]
            case.assertEqual(route,thread_path(owners[0])+f"/tasks/{task}/relation-followup")
            case.assertTrue(origin)
            case.assertEqual(body["instruction"],question(expected_entity))
            case.assertEqual(body["files"],[{"filename":n,"sha256":h} for n,_,h in rows])
            case.assertEqual(len(body["source_scope_sha256"]),64)
            case.assertEqual(body["epoch"],app.snapshot["memory_create_epoch"])
            if mode in ("foreign","missing"):
                case.assertIn("未显示部分值",value(view))
                for forbidden in ("0005","Old-31","B9"):
                    case.assertNotIn(forbidden,value(view))
            else:
                text=value(view)
                for part in ("同一批原件 · 本次只读续问",SECOND,"0005","数值（未格式化）","实体 A9 / 值 B9","未调用模型"):
                    case.assertIn(part,text)
                case.assertNotIn("Old-31",text);case.assertNotIn("Old-32",text)
                case.assertEqual(received[0]["source_scope_sha256"],body["source_scope_sha256"])
                case.assertNotEqual(received[0]["scope_sha256"],body["source_scope_sha256"])
            case.assertEqual(value(app.attachment_card),old_card)
            case.assertEqual(export(app),old_md)
            case.assertEqual(snapshot(),old_db)
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            app._dismiss_relation_followup()
            app.compose.delete("1.0","end")
            return True
        elif stage==6:
            if not entered.is_set():return False
            if mode=="close":
                close_button=next(w for w in walk(window) if w.winfo_class()=="TButton" and w.cget("text")=="关闭")
                close_button.invoke()
                case.assertFalse(window.winfo_exists());release.set();stage=8;return False
            if mode=="edit":
                replace(entry,"Other-99");replace(entry,SECOND)
                case.assertEqual(value(view),"")
                release.set();stage=8;return False
            pick(app,owners[1])
            case.assertFalse(window.winfo_exists())
        elif stage==7:
            if app.chat_id!=owners[1]:return False
            pick(app,owners[0])
        else:
            if app.chat_id!=owners[0]:return False
            release.set()
            if app.active:return False
            case.assertEqual(len(followups()),1)
            case.assertEqual(snapshot(),old_db);case.assertEqual(export(app),old_md)
            if mode=="edit":
                case.assertEqual(value(view),"")
                app._dismiss_relation_followup()
            else:
                case.assertIsNone(app._relation_followup_window)
                case.assertNotIn("本次只读续问",value(app.attachment_card))
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            app.compose.delete("1.0","end")
            return True
        stage+=1;return False

    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("no model")):
        try:case.run_app(db,drive)
        finally:release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native X display and isolated loopback required")
class NativeRelationFollowup(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-4000:])
    def test_explicit_same_batch_readonly_followup_keeps_original_report_and_draft(self):self.check("success")
    def test_missing_entity_displays_no_partial_value(self):self.check("missing")
    def test_wrong_context_proof_never_displays_followup(self):self.check("foreign")
    def test_late_response_cannot_reappear_after_same_name_thread_aba(self):self.check("late")
    def test_entity_edit_aba_retires_pending_result(self):self.check("edit")
    def test_explicit_close_during_read_never_reopens_or_overwrites_original(self):self.check("close")
    def test_exact_existing_slash_dot_labels_are_not_lost_by_narrow_natural_builder(self):self.check("wide-key")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()
