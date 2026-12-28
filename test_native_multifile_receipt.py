"""Actual ordinary native single-batch intake and metadata-only receipt clarity."""
from contextlib import closing
from hashlib import sha256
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

from assistant_desktop import AssistantAPI,BASE,thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import book_xml,cols
from test_docx_evidence import document


def snapshot(db):
    with closing(sqlite3.connect(db)) as conn:
        tables=("batches","files","outbox","workbench_tasks","workbench_chat_batch_requests",
                "workbench_chat_task_links","assistant_messages","assistant_turn_operations","assistant_task_alerts")
        return tuple(tuple(conn.execute("SELECT * FROM "+t)) for t in tables)


def export(api,task):
    with closing(HTTPConnection("127.0.0.1",api.port,timeout=5)) as conn:
        conn.request("GET",f"/api/tasks/{task}/result.md")
        response=conn.getresponse()
        return response.status,response.read()


def field_status_case(mode):
    # The last original has no seal field. Receipt metadata must not imply
    # that the other files' private values are a completed cross-file result.
    names=("交接摘要.txt","交接表.docx","复核簿.xlsx")
    items=tuple(zip(names,("批号：R-72\n封签：Do-not-show-T72".encode(),
                           document("批号：R-73","封签：Do-not-show-W73"),
                           book_xml(cols(1,"Field","Value")+cols(7,"批号","R-74"))[1])))
    keys="「封签」" if mode=="no-field" else "「批号」和「封签」"
    return items,"逐份列出这三份附件中"+keys+"的原文值"


def exercise(folder,mode):
    case=native.OrdinaryMemoryNative()
    if mode in ("failed","late","bad","tab-late","wrong-epoch"):
        header=("柜号","封存量")
        items=(("甲合成.txt","柜号\t封存量\nHarbor-24\tSynthetic-Value-A7".encode()),
               ("乙合成.xlsx",book_xml(cols(1,*header)+cols(8,"Harbor-24","Synthetic-Value-B5"))[1]),
               ("丙合成.txt","柜号\t封存量\nOther-19\tUnmatched-Content-C9".encode()))
        instruction="逐份比较这3份附件中「柜号」为「Harbor-24」的「封存量」原文字面及原始类型"
        terminal="failed"
    elif mode in ("no-field","some-fields"):
        items,instruction=field_status_case(mode)
        terminal="complete"
    elif mode=="withheld":
        items=(("合成盘点.txt",b"Hidden-in-receipt-121\nWarehouse note"),
               ("合成纪要.docx",document("Hidden-in-receipt-231","Other meeting")),
               ("合成清单.xlsx",book_xml(cols(1,"Item","Count")+cols(7,"Hidden-in-receipt-341","7"))[1]))
        instruction="阅读这三份附件并总结各自主要内容及共同事项"
        terminal="complete"
    else:
        items=(("同名合成.txt",("Hidden-in-receipt-121\n"+"First original ")*40),
               ("同名合成.txt","Hidden-in-receipt-231\nAnother independent text"),
               ("第三份合成.txt","Hidden-in-receipt-341\nLast original"))
        items=tuple((n,b.encode()) for n,b in items)
        instruction="阅读三份附件并解释它们各自的内容"
        terminal="complete"
    paths=[]
    for i,(name,body) in enumerate(items):
        part=folder/f"slot-{i}";part.mkdir()
        path=part/name;path.write_bytes(body);paths.append(str(path))
    digests=tuple(sha256(body).hexdigest() for _,body in items)
    db=folder/"ordinary.sqlite";real=AssistantAPI.request
    stage=0
    ids=[];task=None;before=None;prior=None;md=None
    requests=[];receipt_reads=0;armed=False;hold_result=False
    entered,release=Event(),Event()
    draft="另一个未发送的本机草稿"
    def request(api,path,data=None,**kwargs):
        nonlocal receipt_reads
        result=real(api,path,data,**kwargs)
        requests.append((path,data))
        if hold_result and path==f"/api/tasks/{task}" and data is None:
            entered.set();case.assertTrue(release.wait(5))
        if armed and path==f"/api/tasks/{task}" and data is None:
            receipt_reads+=1
            if mode=="bad":
                return {**result,"files":[result["files"][1],result["files"][0],result["files"][2]]}
            if mode in ("late","tab-late"):
                entered.set();case.assertTrue(release.wait(5))
        if armed and mode=="wrong-epoch" and path.endswith("/history-head"):
            return {**result,"epoch":"0"*32}
        return result
    def pick(app,identifier):
        index=next(i for i,row in enumerate(app.thread_rows) if row["id"]==identifier)
        app.threads.selection_clear(0,"end");app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")
    def value(widget):return widget.get("1.0","end-1c")
    def verify_unchanged(app):
        case.assertEqual(snapshot(db),before)
        case.assertEqual(real(app.api,f"/api/tasks/{task}"),prior)
        case.assertEqual(export(app.api,task),md)
        case.assertEqual(real(app.api,thread_path(ids[0])),{"messages":[]})
        case.assertEqual(value(app.compose),draft)
    def drive(app):
        nonlocal stage,task,before,prior,md,armed,hold_result
        if not app.snapshot or (stage not in (6,7,8,10,11) and app.active):return False
        if stage==0:
            ids[:]=[real(app.api,BASE+"/threads",{"title":"同名批次会话"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage==1:
            if app.chat_id!=ids[0]:
                if any(r["id"]==ids[0] for r in app.thread_rows):pick(app,ids[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *a,**kw:tuple(paths)):
                app.attach_button.invoke()
        elif stage==2:
            case.assertEqual(app.attachment_list.size(),3)
            app.compose.insert("1.0",instruction);app.send_button.invoke()
        elif stage==3:
            links=real(app.api,thread_path(ids[0])+"/task-links")["tasks"]
            if not links or links[0]["state"] not in ("complete","failed"):
                app.refresh(explicit=True);return False
            case.assertEqual(links[0]["state"],terminal,links)
            case.assertEqual(len(links),1);task=links[0]["task_id"]
            if app.attachment_history_rows!=((task,terminal),):app.refresh(explicit=True);return False
            prior=real(app.api,f"/api/tasks/{task}")
            case.assertEqual((prior["state"],prior["expected"],prior["ready"]),(terminal,3,3))
            case.assertEqual([(r["filename"],r["sha256"],r["status"]) for r in prior["files"]],
                             [(n,h,"ready") for (n,_),h in zip(items,digests)])
            if terminal=="failed":case.assertIsNone(prior["result"])
            elif mode in ("no-field","some-fields"):
                case.assertEqual(prior["result"]["mode"],"literal-fields")
                case.assertIn("完整字段 "+("0/1" if mode=="no-field" else "1/2"),prior["result"]["text"])
            else:case.assertEqual(prior["result"]["mode"],"attachment-withheld" if mode=="withheld" else "offline")
            md=export(app.api,task);before=snapshot(db)
            app.compose.insert("1.0",draft)
            app.attachment_history_button.invoke()
        elif stage==4:
            app.root.update_idletasks()
            if terminal=="failed":case.assertTrue(app.attachment_read.instate(["disabled"]))
            receipt=getattr(app,"attachment_receipt",None)
            case.assertIsNotNone(receipt,"收齐3份但任务未完成或只有节选时，原生缺少明确逐份收件清单")
            case.assertTrue(receipt.winfo_viewable())
            if mode=="layout":
                entry=getattr(app,"_product_attachment_entry",None)
                case.assertIsNotNone(entry,"普通本机入口应保留原有附件设置动作")
                scope=entry.selected()
                if scope is None or entry.checked_scope!=scope:
                    return False  # wait for the existing metadata-only tick
                setup=entry.button
                case.assertEqual(setup.cget("text"),"设置本机附件模型…")
                case.assertTrue(entry.needs_setup())
                app.root.update_idletasks()
                def rect(widget):
                    return (widget.winfo_rootx(),widget.winfo_rooty(),widget.winfo_width(),widget.winfo_height())
                for widget in (receipt,setup):
                    case.assertTrue(widget.winfo_viewable())
                    case.assertGreaterEqual(widget.winfo_width(),widget.winfo_reqwidth())
                    case.assertGreaterEqual(widget.winfo_height(),widget.winfo_reqheight())
                    x,y,w,h=rect(widget)
                    case.assertIs(app.root.winfo_containing(x+w//2,y+h//2),widget,
                                  "each ordinary action must be individually clickable")
                    parent=widget.master
                    while parent is not app.root:
                        u,v,p,q=rect(parent)
                        case.assertTrue(u<=x and v<=y and x+w<=u+p and y+h<=v+q,
                                        "an existing or receipt action is clipped by its parent")
                        parent=parent.master
                a,b,w,h=rect(receipt);x,y,u,v=rect(setup)
                case.assertTrue(a+w<=x or x+u<=a or b+h<=y or y+v<=b,
                                "receipt and existing model-settings controls overlap")
            for width in (360,420,700):
                app.root.geometry(f"{width}x500");app.root.update_idletasks()
                case.assertTrue(receipt.winfo_viewable())
                case.assertGreaterEqual(receipt.winfo_width(),receipt.winfo_reqwidth())
                case.assertLessEqual(receipt.winfo_rootx()+receipt.winfo_width(),app.root.winfo_rootx()+app.root.winfo_width())
                case.assertLessEqual(receipt.winfo_rooty()+receipt.winfo_height(),app.root.winfo_rooty()+app.root.winfo_height())
            if terminal=="complete":
                app.root.focus_force()
                app.attachment_read.focus_set()
                app.root.update_idletasks()
                app.attachment_read.event_generate("<Tab>")
                case.assertIs(app.root.focus_get(),receipt)
            if mode=="overlap":
                hold_result=True
                app.attachment_read.invoke()
                stage=10;return False
            armed=True
            receipt.invoke()
            if mode in ("late","tab-late"):stage=6;return False
        elif stage==5:
            armed=False
            text=value(app.attachment_card)
            case.assertEqual(receipt_reads,1)
            if mode in ("bad","wrong-epoch"):
                case.assertIn("未显示原件收件清单",text)
                for d in digests:case.assertNotIn(d,text)
            else:
                case.assertIn("登记收件 3/3",text)
                for i,((name,_),digest) in enumerate(zip(items,digests),1):
                    case.assertIn(f"附件 {i} · {name}",text)
                    case.assertIn(digest,text)
                order=[text.index(d) for d in digests]
                case.assertEqual(order,sorted(order))
                case.assertIn("收件不等于已分析",text)
                if terminal=="failed":
                    case.assertIn("未发布可核对结果",text)
                    case.assertEqual(text.count("报告：无已发布结论"),3)
                    case.assertTrue(app.attachment_read.instate(["disabled"]))
                elif mode in ("no-field","some-fields"):
                    expected=("没有字段完成全批核对" if mode=="no-field" else "仅部分字段完成全批核对")
                    case.assertIn(expected,text)
                    for val in ("R-72","R-73","R-74","Do-not-show-T72","Do-not-show-W73"):
                        case.assertNotIn(val,text)
                elif mode=="withheld":
                    case.assertIn("未发布可核对结论",text)
                    case.assertEqual(text.count("报告：无已发布结论"),3)
                else:
                    case.assertIn("逐份原文节选",text)
                    case.assertIn("不是任务推理回答",text)
                    case.assertEqual(text.count("报告：原报告有逐份节选"),3)
                for val in ("Synthetic-Value-A7","Synthetic-Value-B5","Unmatched-Content-C9",
                            "Hidden-in-receipt-121","Hidden-in-receipt-231","Hidden-in-receipt-341"):
                    case.assertNotIn(val,text)
            case.assertFalse(any("/sources/" in path for path,_ in requests))
            verify_unchanged(app)
            if terminal=="complete" and mode!="bad":
                app.attachment_read.invoke();stage=9;return False
            app.compose.delete("1.0","end");return True
        elif stage==6:
            if not entered.is_set():return False
            if mode=="tab-late":
                app.tabs.select(app.panels["memory"][0])
                app.tabs.select(app.chat_tab)
                app.root.update()
                stage=8;return False
            pick(app,ids[1]);stage=7;return False
        elif stage==7:
            if app.chat_id!=ids[1]:return False
            pick(app,ids[0]);stage=8;return False
        elif stage==8:
            release.set()
            if app.active or app.chat_id!=ids[0]:return False
            armed=False
            case.assertNotIn("登记收件 3/3",value(app.attachment_card))
            for d in digests:case.assertNotIn(d,value(app.attachment_card))
            verify_unchanged(app);app.compose.delete("1.0","end");return True
        elif stage==10:
            if not entered.is_set():return False
            receipt=app.attachment_receipt
            case.assertTrue(receipt.instate(["disabled"]))
            before_count=len([p for p,d in requests if p==f"/api/tasks/{task}" and d is None])
            receipt.invoke()
            case.assertEqual(len([p for p,d in requests if p==f"/api/tasks/{task}" and d is None]),before_count)
            release.set();stage=11;return False
        elif stage==11:
            if app.active:return False
            hold_result=False
            case.assertIn(prior["result"]["text"],value(app.attachment_card))
            case.assertTrue(app.attachment_read.instate(["!disabled"]))
            case.assertTrue(app.attachment_receipt.instate(["!disabled"]))
            armed=True
            app.attachment_receipt.invoke();stage=5;return False
        elif stage==9:
            case.assertIn(prior["result"]["text"],value(app.attachment_card))
            verify_unchanged(app)
            app.compose.delete("1.0","end");return True
        stage+=1;return False
    with patch.object(AssistantAPI,"request",request),patch("server.ask_model",side_effect=AssertionError("no model")):
        try:case.run_app(db,drive)
        finally:release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeMultifileReceipt(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as temp:
            p=subprocess.run([sys.executable,"-B",__file__,"--fixture",temp,mode],
                             capture_output=True,text=True,timeout=45)
            self.assertEqual(p.returncode,0,p.stdout+p.stderr[-5000:])
    def test_no_request_field_verified_is_distinct_from_partial(self):self.check("no-field")
    def test_only_some_fields_verified_does_not_claim_all(self):self.check("some-fields")
    def test_failed_three_received_files_has_separate_receipt_not_result(self):self.check("failed")
    def test_withheld_three_mixed_originals_not_claimed_analyzed(self):self.check("withheld")
    def test_offline_three_text_excerpt_receipt_same_filename_order(self):self.check("offline")
    def test_late_receipt_after_same_name_thread_aba_not_painted(self):self.check("late")
    def test_swapped_slot_event_ids_never_present_receipt(self):self.check("bad")
    def test_late_receipt_after_tab_aba_not_painted(self):self.check("tab-late")
    def test_replacement_service_epoch_no_receipt(self):self.check("wrong-epoch")
    def test_pending_result_read_remains_enabled_after_receipt_control(self):self.check("overlap")
    def test_offline_receipt_and_existing_attachment_settings_are_separately_clickable(self):self.check("layout")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:unittest.main()
