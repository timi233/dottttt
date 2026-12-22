"""Actual Unix/Tk memory search and reading position. Only synthetic offline notes."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from evidence.desktop import test_ordinary_memory_native as qa

@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"), "native X11 confirmation driver")
class MemorySearchNative(unittest.TestCase):
    run_app=qa.OrdinaryMemoryNative.run_app
    open_panel=qa.OrdinaryMemoryNative.open_panel
    click=qa.OrdinaryMemoryNative.click
    edit_dialog=qa.OrdinaryMemoryNative.edit_dialog
    delete_dialog=qa.OrdinaryMemoryNative.delete_dialog

    def test_native_refresh_leaves_reader_on_same_line_and_list_position(self):
        db=Path(self.enterContext(TemporaryDirectory()))/"local.sqlite"
        state=["seed"]; seen={}
        long_note="现场排班合成记事\n"+"\n".join(f"第 {i} 段：办公室轮值记录。" for i in range(55))
        def run(a):
            if not a.snapshot or "snapshot" in a.active: return False
            _,box,detail=self.open_panel(a)
            if state[0]=="seed":
                for i in range(18):
                    a.api.request(qa.NOTES,{"text":long_note if i==4 else f"普通排班 {i}"})
                a.refresh();state[0]="read"
            elif state[0]=="read":
                self.assertEqual(18,box.size())
                a.root.update_idletasks()
                target=13; box.selection_clear(0,"end");box.selection_set(target);box.activate(target)
                box.see(target);box.event_generate("<<ListboxSelect>>")
                self.assertEqual(detail.get("1.0","end-1c"),long_note)
                detail.yview_moveto(.65);a.root.update_idletasks()
                seen.update(top=box.nearest(0),text=detail.index("@0,0"))
                self.assertGreater(seen["top"],0);self.assertNotEqual(seen["text"],"1.0")
                a.refresh();state[0]="check"
            else:
                self.assertEqual((box.nearest(0),detail.index("@0,0"),box.index("active")),(seen["top"],seen["text"],13))
                return True
            return False
        self.run_app(db,run)

    def test_ordinary_create_find_edit_delete_cancel_and_reopen_stays_scoped(self):
        db=Path(self.enterContext(TemporaryDirectory()))/"local.sqlite"
        old="轮班偏好 / TeaRoom / 南廊"
        edited="轮班偏好 / 展厅 / 北廊"
        keep="轮班偏好 / 另一个人的南廊备忘"
        state=["create1"]
        def search(a,q):
            with patch.object(a.api,"request",side_effect=AssertionError("local search must not contact service")):
                a._memory_search_entry.delete(0,"end");a._memory_search_entry.insert(0,q)
        click_clock=[10000]
        def choose(box,i):
            box.see(i);box.update_idletasks()
            self.assertTrue(box.winfo_ismapped())
            x,y,w,h=box.bbox(i)
            click_clock[0]+=1500  # separate owner actions, not Tk double-click bindings
            box.event_generate("<ButtonPress-1>",x=x+2,y=y+h//2,time=click_clock[0])
            box.event_generate("<ButtonRelease-1>",x=x+2,y=y+h//2,time=click_clock[0]+5)
        def mutate(a):
            if not a.snapshot or {"snapshot","change-memory"} & a.active: return False
            _,box,detail=self.open_panel(a); notes=[r["text"] for r in a.snapshot["memory"]]
            if state[0]=="create1":
                self.edit_dialog(a,"新增记忆",title="新增记忆",default="",value=old);state[0]="create2"
            elif state[0]=="create2" and notes==[old]:
                self.edit_dialog(a,"新增记忆",title="新增记忆",default="",value=keep);state[0]="edit"
            elif state[0]=="edit" and notes==[keep,old]:
                choose(box,0); search(a,"tearoom")
                self.assertEqual(tuple(box.get(0,"end")),(old,));self.assertIsNone(a.selected_record("memory"))
                self.assertTrue(a._memory_buttons[0].instate(["disabled"]));self.assertTrue(a._memory_buttons[1].instate(["disabled"]))
                choose(box,0);self.assertEqual(a.selected_record("memory")["text"],old)
                self.edit_dialog(a,"编辑所选",title="编辑记忆",default=old,value=edited);state[0]="check"
            elif state[0]=="check" and notes==[keep,edited]:
                self.assertEqual(box.size(),0);self.assertIn("没有匹配",detail.get("1.0","end-1c"))
                self.click(a.root,"清除查找");self.assertEqual(tuple(box.get(0,"end")),(keep,edited))
                return True
            return False
        self.run_app(db,mutate)
        state[0]="find"
        def forget(a):
            if not a.snapshot or {"snapshot","change-memory"} & a.active: return False
            _,box,detail=self.open_panel(a);notes=[r["text"] for r in a.snapshot["memory"]]
            if state[0]=="find":
                self.assertEqual(notes,[keep,edited]);self.assertEqual(a._memory_search_entry.get(),"")
                search(a,"北廊");self.assertEqual(tuple(box.get(0,"end")),(edited,));choose(box,0)
                self.delete_dialog(a,"no");self.assertEqual(a.selected_record("memory")["text"],edited)
                search(a,"轮班偏好");self.assertEqual(tuple(box.get(0,"end")),(keep,edited));choose(box,1)
                self.delete_dialog(a,"yes");state[0]="done"
            elif state[0]=="done" and notes==[keep]:
                self.assertEqual(tuple(box.get(0,"end")),(keep,));self.assertIsNone(a.selected_record("memory"))
                self.assertTrue(a._memory_buttons[1].instate(["disabled"]))
                search(a,"北廊");self.assertEqual(box.size(),0);self.assertIn("没有匹配",detail.get("1.0","end-1c"));return True
            return False
        self.run_app(db,forget)
        def reopen(a):
            if not a.snapshot:return False
            _,box,detail=self.open_panel(a);self.assertEqual(tuple(box.get(0,"end")),(keep,))
            search(a,"北廊");self.assertEqual(box.size(),0);self.assertIn("没有匹配",detail.get("1.0","end-1c"));return True
        self.run_app(db,reopen)

    def test_owner_releases_search_trace_on_tk_in_both_close_orders(self):
        import gc
        import threading
        import tkinter as tk
        from time import monotonic, sleep
        from windows_launcher import InstalledWindow, _clear_owned_timers
        from test_task_alerts import running_service
        db = Path(self.enterContext(TemporaryDirectory())) / "owner.sqlite"
        for release_first in (True, False):
            with self.subTest(release_first=release_first), running_service(db) as port:
                root = tk.Tk()
                errors, monitors, removed = [], [], []
                root.report_callback_exception = lambda kind, exc, tb: errors.append((kind.__name__, str(exc)))
                view = InstalledWindow(root, qa.AssistantAPI(port))
                deadline = monotonic() + 5
                while (not view.snapshot or view.active) and monotonic() < deadline:
                    root.update()
                    sleep(.005)
                self.assertTrue(view.snapshot)
                var = view._memory_query
                original, = [name for modes, name in var.trace_info() if "write" in modes]
                other = var.trace_add("write", lambda *_: monitors.append(threading.get_ident()))
                real_remove = tk.StringVar.trace_remove
                def observe(variable, mode, name):
                    if variable is var:
                        removed.append((mode, name, threading.get_ident()))
                    return real_remove(variable, mode, name)
                _clear_owned_timers(root)
                with patch.object(tk.StringVar, "trace_remove", observe):
                    if release_first:
                        view._release_native_view()
                        var.set("after-view-release")
                        root.destroy()
                    else:
                        root.destroy()
                        view._release_native_view()
                self.assertEqual(errors, [], "Tk callback exceptions must not disappear into stderr")
                self.assertEqual(removed, [("write", original, threading.main_thread().ident)])
                self.assertEqual([name for modes, name in var.trace_info() if "write" in modes], [other])
                var.set("independent tracer still works")
                self.assertEqual(monitors, [threading.main_thread().ident] * (2 if release_first else 1))
                var.trace_remove("write", other)
                view = root = var = None
                gc.collect()
