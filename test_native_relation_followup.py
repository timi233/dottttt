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
    count=3 if mode=="compare-original" else 2
    def question(entity):
        return f"逐份比较这{count}份附件中「{FIELD}」为「{entity}」的「{TARGET}」原文字面及原始类型"
    FIRST_Q,SECOND_Q=question(FIRST),question(SECOND)
    case=native.OrdinaryMemoryNative()
    real=AssistantAPI.request
    stage,task=0,None
    owners,writes,received=[],[],[]
    requests=[]
    copy_modes=("copy","copy-missing","copy-edit","copy-error","copy-selection")
    copy_button=None
    clipboard_initial="原有剪贴板 · synthetic"
    entered,release=Event(),Event()
    old_card,old_md,old_db,window,entry,do_read,view=None,None,None,None,None,None,None
    rows=(txt(f"{FIELD}\t{TARGET}\n{FIRST}\tOld-31\n{SECOND}\t0005","清点.txt"),
          book_xml(cols(1,FIELD,TARGET)+cols(6,FIRST,"Old-32")+typed_row(9,SECOND,"n","5")))
    if mode=="compare-original":
        rows+= (txt(f"{FIELD}\t{TARGET}\n{FIRST}\tOld-33\n{SECOND}\tNew-33","复核.txt"),)
    paths=[]
    for name,raw,_ in rows:
        p=folder/name;p.write_bytes(raw);paths.append(str(p))
    db=folder/"ordinary.sqlite"

    def request(api,path,data=None,**kw):
        requests.append((path,data))
        if data is not None:writes.append((path,data,kw.get("source_preview",False)))
        result=real(api,path,data,**kw)
        if path.endswith("/relation-followup"):
            received.append(result)
            if mode=="foreign":
                return {**result,"sources":[{**result["sources"][0],"value_anchor":{
                    **result["sources"][0]["value_anchor"],"column":True}},*result["sources"][1:]]}
            if mode in ("late","edit","close","copy-edit"):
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
        nonlocal stage,task,old_card,old_md,old_db,window,entry,do_read,view,copy_button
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
            case.assertEqual(app.attachment_list.size(),len(rows))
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
            if mode=="combined-layout":
                local_entry=getattr(app,"_product_attachment_entry",None)
                case.assertIsNotNone(local_entry)
                scope=local_entry.selected()
                if scope is None or local_entry.checked_scope!=scope:
                    return False  # real stock metadata presentation, not bypassed
            old_card=value(app.attachment_card)
            case.assertIn("Old-31",old_card);case.assertIn("Old-32",old_card)
            old_md=export(app);old_db=snapshot()
            app.compose.insert("1.0","当前另一个未发送的草稿")
            button=getattr(app,"attachment_relation_followup",None)
            case.assertIsNotNone(button,"成功比较结果缺少不重传的明确同批续问入口")
            fit(app.root,[button,app.attachment_table_read])
            case.assertEqual(followups(),[])
            if mode=="combined-layout":
                root=app.root
                case.assertGreater(float(root.tk.call("tk","scaling")),1.9)
                case.assertEqual((root.winfo_width(),root.winfo_height()),(700,500))
                receipt=app.attachment_receipt
                widgets=(app.attachment_history_button,app.attachment_read,receipt,button,
                         app.attachment_table_read,app.send_button,app.chat_only_button)
                def contained(widget):
                    case.assertTrue(widget.winfo_viewable())
                    x,y,w,h=widget.winfo_rootx(),widget.winfo_rooty(),widget.winfo_width(),widget.winfo_height()
                    parent=widget.master
                    while parent is not None:
                        u,v,p,q=parent.winfo_rootx(),parent.winfo_rooty(),parent.winfo_width(),parent.winfo_height()
                        case.assertTrue(u<=x and v<=y and x+w<=u+p and y+h<=v+q,
                                        f"{widget} extends beyond {parent}")
                        parent=parent.master
                fit(root,widgets)
                for widget in (*widgets,app._current_thread_reader,app.compose,app.attachment_card):
                    contained(widget)
                for widget in widgets:
                    x=widget.winfo_rootx()+widget.winfo_width()//2
                    y=widget.winfo_rooty()+widget.winfo_height()//2
                    case.assertIs(root.winfo_containing(x,y),widget,f"{widget} is covered")
                case.assertEqual(receipt.winfo_y(),button.winfo_y(),
                                 "both read actions fit in their measured compact row")
                case.assertLessEqual(receipt.winfo_x()+receipt.winfo_width(),button.winfo_x())
                case.assertTrue(app._current_thread_reader.get().startswith(owners[0][:8]))
                case.assertIsNotNone(app.threads.bbox(0))
                case.assertIsNotNone(app.threads.bbox(1))
                case.assertGreaterEqual(app.threads.winfo_height(),app.threads.bbox(1)[1]+app.threads.bbox(1)[3])
                line=int(root.tk.call("font","metrics",app.compose.cget("font"),"-linespace"))
                case.assertGreaterEqual(app.compose.winfo_height(),line*2)
                root.focus_force();app.attachment_read.focus_set();root.update_idletasks()
                app.attachment_read.event_generate("<Tab>")
                case.assertIs(root.focus_get(),receipt)
                receipt.event_generate("<Tab>")
                case.assertIs(root.focus_get(),button)
                case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
                # The established compact result view has an explicit action
                # returning to the full conversation/attachment entry. It
                # must restore the transcript without altering this draft.
                case.assertEqual(app.attachment_history_button.cget("text"),"返回对话")
                before=list(requests)
                app.attachment_history_button.focus_set();root.update_idletasks()
                case.assertIs(root.focus_get(),app.attachment_history_button)
                app.attachment_history_button.event_generate("<space>")
                root.update()
                case.assertFalse(app.attachment_history_open)
                case.assertTrue(app.history.winfo_viewable())
                case.assertGreaterEqual(app.history.winfo_height(),line*2)
                case.assertTrue(app.attach_button.winfo_viewable())
                case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
                case.assertEqual(requests,before)
                case.assertEqual(snapshot(),old_db)
                app.compose.delete("1.0","end")
                return True
            button.invoke();window=app._relation_followup_window
            case.assertIsNotNone(window);window.update_idletasks()
            controls=list(walk(window))
            entry=next(w for w in controls if w.winfo_class()=="TEntry")
            do_read=next(w for w in controls if w.winfo_class()=="TButton" and w.cget("text")=="仅核对此问题")
            labels=[w for w in controls if w.winfo_class()=="TLabel"]
            if mode in copy_modes:
                copy_button=next((w for w in controls if w.winfo_class()=="TButton"
                                  and w.cget("text")=="复制本次临时核对"),None)
                case.assertIsNotNone(copy_button,"已验证续问缺少显式复制完整核对及来源的操作")
                app.root.clipboard_clear();app.root.clipboard_append(clipboard_initial)
                case.assertTrue(copy_button.instate(["disabled"]))
                copy_button.invoke()
                case.assertEqual(app.root.clipboard_get(),clipboard_initial)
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
            replace(entry,THIRD if mode in ("missing","copy-missing") else SECOND)
            case.assertIn(question(THIRD if mode in ("missing","copy-missing") else SECOND),texts())
            for width in (360,420,700):
                window.geometry(f"{width}x500");fit(window,[*labels,do_read,*([copy_button] if copy_button else [])])
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            case.assertEqual(value(app.attachment_card),old_card)
            case.assertEqual(followups(),[])
            do_read.invoke()
            case.assertTrue(do_read.instate(["disabled"]))
            if copy_button:
                case.assertTrue(copy_button.instate(["disabled"]))
                copy_button.invoke()
                case.assertEqual(app.root.clipboard_get(),clipboard_initial)
            if mode in ("late","edit","close","copy-edit"):
                stage=6;return False
        elif stage==5:
            expected_entity=THIRD if mode in ("missing","copy-missing") else SECOND
            case.assertEqual(len(followups()),1)
            route,body,origin=followups()[0]
            case.assertEqual(route,thread_path(owners[0])+f"/tasks/{task}/relation-followup")
            case.assertTrue(origin)
            case.assertEqual(body["instruction"],question(expected_entity))
            case.assertEqual(body["files"],[{"filename":n,"sha256":h} for n,_,h in rows])
            case.assertEqual(len(body["source_scope_sha256"]),64)
            case.assertEqual(body["epoch"],app.snapshot["memory_create_epoch"])
            if mode in ("foreign","missing","copy-missing"):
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
            if copy_button:
                case.assertEqual(app.root.clipboard_get(),clipboard_initial,"没有明确点击不得改变剪贴板")
                before=list(requests)
                if mode=="copy-missing":
                    case.assertTrue(copy_button.instate(["disabled"]))
                    copy_button.invoke()
                    case.assertEqual(app.root.clipboard_get(),clipboard_initial)
                else:
                    case.assertTrue(copy_button.instate(["!disabled"]))
                    if mode=="copy-selection":
                        # The actual selected row can change before Tk queues
                        # <<ListboxSelect>>. The old modal must not copy even
                        # while its old confirmed report is still painted.
                        ix=next(i for i,r in enumerate(app.thread_rows) if r["id"]==owners[1])
                        app.threads.selection_clear(0,"end");app.threads.selection_set(ix)
                        copy_button.invoke()
                        case.assertEqual(app.root.clipboard_get(),clipboard_initial)
                        case.assertEqual(requests,before)
                        case.assertEqual(snapshot(),old_db);case.assertEqual(export(app),old_md)
                        app.threads.event_generate("<<ListboxSelect>>")
                        case.assertFalse(window.winfo_exists())
                        stage=9;return False
                    elif mode=="copy-error":
                        import tkinter as tk
                        with patch.object(window,"clipboard_append",side_effect=tk.TclError("synthetic clipboard error")):
                            copy_button.invoke()
                        case.assertTrue(any("未能复制" in w.cget("text") for w in walk(window) if w.winfo_class()=="TLabel"))
                        case.assertFalse(any("已复制" in w.cget("text") for w in walk(window) if w.winfo_class()=="TLabel"))
                    else:
                        copy_button.invoke()
                        case.assertEqual(app.root.clipboard_get(),value(view))
                        case.assertTrue(any("已复制" in w.cget("text") and "未保存到会话" in w.cget("text")
                                            for w in walk(window) if w.winfo_class()=="TLabel"))
                        copied=value(view)
                        for width in (360,420,700):
                            window.geometry(f"{width}x500")
                            fit(window,[w for w in walk(window) if w.winfo_class() in ("TLabel","TButton")])
                            case.assertTrue(view.winfo_viewable())
                            line=int(window.tk.call("font","metrics",view.cget("font"),"-linespace"))
                            case.assertGreaterEqual(view.winfo_height(),line*2,"复制提示不能挤掉结果阅读区")
                        for part in ("本次只读续问",SECOND,"0005","实体 A9 / 值 B9",rows[0][2],rows[1][2]):
                            case.assertIn(part,copied)
                        for part in (FIRST,"Old-31","Old-32","当前另一个未发送的草稿"):
                            case.assertNotIn(part,copied)
                        replace(entry,"Other-99");replace(entry,SECOND)
                        case.assertEqual(value(view),"")
                        case.assertTrue(copy_button.instate(["disabled"]))
                        app.root.clipboard_clear();app.root.clipboard_append(clipboard_initial)
                        copy_button.invoke()
                        case.assertEqual(app.root.clipboard_get(),clipboard_initial)
                case.assertEqual(requests,before,"本地复制不读取或写入服务")
            case.assertEqual(value(app.attachment_card),old_card)
            case.assertEqual(export(app),old_md)
            case.assertEqual(snapshot(),old_db)
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            if mode=="compare-original":
                origin_view=next(w for w in walk(window) if w.winfo_class()=="Text")
                manifest=value(origin_view)
                followup=value(view)
                case.assertIn("Old-33",old_card);case.assertIn("New-33",followup)
                case.assertIs(window.grab_current(),window)
                before=list(requests)
                def button(label):
                    return next((w for w in walk(window) if w.winfo_class()=="TButton" and w.cget("text")==label),None)
                compare=button("查看原核对结果")
                case.assertIsNotNone(compare,"续问对话框阻挡原结果，关闭后又将失去本次临时结果")
                compare.invoke()
                case.assertIn(old_card,value(origin_view))
                case.assertNotIn("New-33",value(origin_view))
                case.assertEqual(value(view),followup)
                button("返回原问题与文件").invoke()
                case.assertEqual(value(origin_view),manifest)
                case.assertEqual(value(view),followup)
                button("关闭").invoke()
                case.assertFalse(window.winfo_exists())
                case.assertEqual(value(app.attachment_card),old_card)
                app.attachment_history_button.invoke()
                case.assertFalse(app.attachment_history_open)
                case.assertTrue(app.compose.winfo_viewable())
                case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
                case.assertEqual(requests,before);case.assertEqual(snapshot(),old_db)
            else:
                app._dismiss_relation_followup()
            app.compose.delete("1.0","end")
            return True
        elif stage==6:
            if not entered.is_set():return False
            if mode=="close":
                close_button=next(w for w in walk(window) if w.winfo_class()=="TButton" and w.cget("text")=="关闭")
                close_button.invoke()
                case.assertFalse(window.winfo_exists());release.set();stage=8;return False
            if mode in ("edit","copy-edit"):
                replace(entry,"Other-99");replace(entry,SECOND)
                case.assertEqual(value(view),"")
                release.set();stage=8;return False
            pick(app,owners[1])
            case.assertFalse(window.winfo_exists())
        elif stage==7:
            if app.chat_id!=owners[1]:return False
            pick(app,owners[0])
        elif stage==9:
            if app.chat_id!=owners[1]:return False
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            pick(app,owners[0])
        elif stage==10:
            if app.chat_id!=owners[0]:return False
            case.assertIsNone(app._relation_followup_window)
            case.assertEqual(app.root.clipboard_get(),clipboard_initial)
            case.assertEqual(snapshot(),old_db);case.assertEqual(export(app),old_md)
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            app.compose.delete("1.0","end")
            return True
        else:
            if app.chat_id!=owners[0]:return False
            release.set()
            if app.active:return False
            case.assertEqual(len(followups()),1)
            case.assertEqual(snapshot(),old_db);case.assertEqual(export(app),old_md)
            if mode in ("edit","copy-edit"):
                case.assertEqual(value(view),"")
                if copy_button:
                    case.assertTrue(copy_button.instate(["disabled"]))
                    before=list(requests)
                    copy_button.invoke()
                    case.assertEqual(requests,before)
                    case.assertEqual(app.root.clipboard_get(),clipboard_initial)
                app._dismiss_relation_followup()
            else:
                case.assertIsNone(app._relation_followup_window)
                case.assertNotIn("本次只读续问",value(app.attachment_card))
            case.assertEqual(value(app.compose),"当前另一个未发送的草稿")
            app.compose.delete("1.0","end")
            return True
        stage+=1;return False

    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("no model")):
        try:
            if mode=="combined-layout":
                from tkinter import font
                import unix_launcher
                real_window=unix_launcher._window
                def scaled(root,port,**kwargs):
                    root.tk.call("tk","scaling",2.0)
                    for name in ("TkDefaultFont","TkTextFont","TkFixedFont","TkHeadingFont"):
                        face=font.nametofont(name,root=root)
                        size=int(face.cget("size"))
                        face.configure(size=size+(1 if size>=0 else -1));face.configure(size=size)
                    return real_window(root,port,**kwargs)
                with patch.object(unix_launcher,"_window",scaled):
                    case.run_app(db,drive)
            else:
                case.run_app(db,drive)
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
    def test_compare_three_original_values_and_temporary_followup_without_losing_draft(self):self.check("compare-original")
    def test_high_dpi_combined_actions_are_clickable_and_chat_history_reachable(self):self.check("combined-layout")
    def test_missing_entity_displays_no_partial_value(self):self.check("missing")
    def test_wrong_context_proof_never_displays_followup(self):self.check("foreign")
    def test_late_response_cannot_reappear_after_same_name_thread_aba(self):self.check("late")
    def test_entity_edit_aba_retires_pending_result(self):self.check("edit")
    def test_explicit_close_during_read_never_reopens_or_overwrites_original(self):self.check("close")
    def test_exact_existing_slash_dot_labels_are_not_lost_by_narrow_natural_builder(self):self.check("wide-key")
    def test_explicit_copy_exact_verified_transient_report_is_local_and_revoked_on_edit(self):self.check("copy")
    def test_missing_relation_never_offers_partial_report_copy(self):self.check("copy-missing")
    def test_late_verified_response_after_entity_aba_cannot_enable_copy(self):self.check("copy-edit")
    def test_clipboard_write_failure_does_not_claim_success_or_save(self):self.check("copy-error")
    def test_selected_thread_changes_before_virtual_event_prevent_copy_and_reopen(self):self.check("copy-selection")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()
