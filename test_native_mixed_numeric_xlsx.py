"""Ordinary direct-chat numeric Excel citation: exact physical cell, explicit source read."""
from pathlib import Path
from contextlib import closing
import sqlite3
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_mixed_numeric_xlsx_source import COUNT,QUOTE,material


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    original = AssistantAPI.request
    writes, owners = [], []
    pending, release = Event(), Event()
    phase = 0
    task = None
    quote_mode = mode in ("quote","refused")
    question = QUOTE if quote_mode else COUNT
    field = "报价" if quote_mode else "设备数量"
    records, value = material(field,failed=mode=="refused",typed=not quote_mode)
    paths=[]
    for name, raw, _ in records:
        p=folder/name
        p.write_bytes(raw)
        paths.append(str(p))

    def request(api,path,data=None,**kwargs):
        if data is not None:
            writes.append((path,data,kwargs.get("source_preview",False)))
        result=original(api,path,data,**kwargs)
        if path.endswith("/cell"):
            case.assertEqual(result["sheet"],"记录")
            case.assertEqual(result["cell"],"B13")
            if mode=="foreign":
                # A genuine positive response but with the same numeric
                # value attributed to a different same-named physical sheet.
                return {**result,"sheet":"项目"}
            if mode=="switch":
                pending.set()
                case.assertTrue(release.wait(5),"new conversation was not opened")
        return result

    def picker(app,owner):
        ix=next(i for i,r in enumerate(app.thread_rows) if r["id"]==owner)
        app.threads.selection_clear(0,"end")
        app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def card(app):
        return app.attachment_card.get("1.0","end-1c")

    def drive(app):
        nonlocal phase,task
        if not app.snapshot or (phase not in (6,7) and app.active):
            return False
        if phase==0:
            owners[:]=[original(app.api,BASE+"/threads",{"title":"同名设备清单"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif phase==1:
            if app.chat_id!=owners[0]:
                if any(r["id"]==owners[0] for r in app.thread_rows):
                    picker(app,owners[0])
                return False
            with patch("tkinter.filedialog.askopenfilenames",new=lambda *args,**kwargs:tuple(paths)):
                app.attach_button.invoke()
        elif phase==2:
            case.assertEqual(app.attachment_list.size(),3)
            app.compose.insert("1.0",question)
            app.send_button.invoke()
        elif phase==3:
            rows=original(app.api,thread_path(owners[0])+"/task-links")["tasks"]
            if not rows or rows[0]["state"]!="complete":
                case.assertNotEqual(rows[0]["state"] if rows else "none","none","send no task")
                case.assertNotEqual(rows[0]["state"],"failed","actual task failed")
                app.refresh(explicit=True)
                return False
            task=rows[0]["task_id"]
            if app.attachment_history_rows!=((task,"complete"),):
                app.refresh(explicit=True)
                return False
            app.attachment_history_button.invoke()
            app.attachment_read.invoke()
        elif phase==4:
            if mode=="refused":
                case.assertIn("未比较数值",card(app))
                case.assertFalse(app.attachment_table_actions.winfo_manager())
                case.assertFalse(app.attachment_table_actions.winfo_viewable())
                case.assertFalse(any(path.endswith("/cell") for path,_,_ in writes))
                return True
            case.assertIn("「报价」最高原文数值" if quote_mode else "合计：832",card(app))
            case.assertIn('工作表 "记录"，字段 A13 / 值 B13',card(app))
            case.assertIn(f'B13：「{field}」 = "{value}"',card(app))
            case.assertTrue(app.attachment_table_actions.winfo_manager(),
                            "ordinary numeric result has no explicit Excel cited-cell control")
            if not app.attachment_table_read.winfo_viewable():
                return False
            case.assertIn("Excel",app.attachment_table_read.cget("text"))
            case.assertIn("记录!B13",app.attachment_table_choice.get())
            case.assertEqual([p for p,d,k in writes if "/sources/" in p],[])
            if mode=="damaged":
                with closing(sqlite3.connect(folder/"ordinary.sqlite")) as db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"damaged nonselected original",task,records[0][0]))
                    db.commit()
            app.attachment_table_read.invoke()
            phase=6 if mode=="switch" else 8
            return False
        elif phase==6:
            if not pending.is_set():
                return False
            picker(app,owners[1])
        elif phase==7:
            if app.chat_id!=owners[1]:
                return False
            case.assertTrue(pending.is_set())
            case.assertNotIn("记录!B13",card(app))
            case.assertFalse(app.attachment_table_actions.winfo_viewable())
            release.set()
        else:
            expected_reads=[] if mode=="damaged" else [
                (f"/api/tasks/{task}/sources/2/cell",{"sheet":"记录","cell":"B13"},True)]
            case.assertEqual([(p,d,k) for p,d,k in writes if "/sources/" in p],expected_reads)
            case.assertEqual(len(writes),4+len(expected_reads))
            case.assertEqual(original(app.api,thread_path(owners[1])+"/task-links")["tasks"],[])
            case.assertEqual(len(app.api.tasks()),1)
            if mode=="switch":
                case.assertEqual(app.chat_id,owners[1])
                case.assertNotIn("原值",card(app))
                case.assertNotIn(value+"\n",card(app))
                case.assertFalse(app.attachment_table_actions.winfo_viewable())
            elif mode in ("foreign","damaged"):
                case.assertIn("未显示原文",card(app))
                case.assertNotIn("记录!B13 的常量原值",card(app))
                case.assertFalse(app.attachment_table_actions.winfo_viewable())
            else:
                case.assertIn("记录!B13 的常量原值",card(app))
                case.assertIn("记录!B13："+value,card(app))
                case.assertNotIn("项目!B13",card(app))
                case.assertNotIn("记录!B8",card(app))
                case.assertIn("不计算公式",card(app))
            return True
        phase+=1
        return False

    with patch.object(AssistantAPI,"request",request), patch("server.ask_model",side_effect=AssertionError):
        try:
            case.run_app(folder/"ordinary.sqlite",drive)
        finally:
            release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated service required")
class NativeMixedNumericXlsx(unittest.TestCase):
    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3000:])

    def test_real_numeric_result_opens_only_its_cited_excel_coordinate(self):
        self.check("normal")
    def test_positive_price_comparison_cites_exact_text_constant(self):
        self.check("quote")
    def test_damage_to_other_original_prevents_even_explicit_cell_request(self):
        self.check("damaged")
    def test_same_number_from_wrong_sheet_response_does_not_display(self):
        self.check("foreign")
    def test_late_source_response_cannot_cross_same_title_thread(self):
        self.check("switch")
    def test_refused_numeric_result_does_not_offer_source_cell(self):
        self.check("refused")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()
