"""Private actual XTest click and original picker witness; synthetic data only.

Run: bash evidence/mobile/run_webkit_relay_draft.sh private-pick
An opt-in witness for the actual mapped user entry; no GUI dependencies installed.
"""
from contextlib import closing
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
import sqlite3
from time import monotonic
import tkinter as tk
from unittest.mock import patch

from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_linux_recover_chat import PersonalRecovery, flow, _SECOND
from test_windows_ordinary_backup_chat_projection import _DECOY


def click(widget, y):
    x11, xtest = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
    disp = bind(x11, "XOpenDisplay", c_void_p, c_char_p)(None)
    assert disp
    try:
        # Private launcher explicitly validates namespace, display and cookie.
        x, y = widget.winfo_rootx()+8, widget.winfo_rooty()+y
        assert bind(xtest, "XTestFakeMotionEvent", c_int, c_void_p,c_int,c_int,c_int,c_ulong)(disp,0,x,y,0)
        btn = bind(xtest, "XTestFakeButtonEvent", c_int, c_void_p,c_uint,c_int,c_ulong)
        assert btn(disp,1,1,0) and btn(disp,1,0,0)
        bind(x11, "XSync", c_int,c_void_p,c_int)(disp,0)
    finally:
        bind(x11, "XCloseDisplay", c_int,c_void_p)(disp)


class ActualPicker(PersonalRecovery):
    def test_actual_mapped_x11_clicks_and_stale_control(self):
        title = "很长的会话标题"*13+"最终需要核对的末尾\n下一行"
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE assistant_threads SET title=? WHERE id IN (?,?)", (title,_SECOND,_DECOY))
            db.commit()
        before = self.state(self.source)
        plan = flow.inspect(self.source, self.target)
        i,j = [next(n for n,row in enumerate(plan.rows) if row.id==item) for item in (_SECOND,_DECOY)]
        errors, observations = [], []
        root = tk.Tk()
        through = monotonic()+5
        def start():
            try:
                children = {w.winfo_name(): w for w in self.walk(root)}
                box, field, ok = (children[k] for k in ("chats","selected_chat","confirm"))
                if not box.winfo_viewable():
                    if monotonic()>through: raise AssertionError("unmapped fixture picker")
                    root.after(10,start)
                    return
                self.assertEqual(box.curselection(), ())
                self.assertTrue(ok.instate(["disabled"]))
                self.assertNotEqual(box.get(i), box.get(j))
                self.assertNotIn(_SECOND,box.get(i))
                self.assertNotIn(_DECOY,box.get(j))
                def pick(index, continue_):
                    try:
                        box.see(index)
                        root.update_idletasks()
                        yy, hh = box.bbox(index)[1:4:2]
                        click(box,yy+hh//2)
                        root.after(10, lambda: detail(index,continue_))
                    except BaseException as e:
                        errors.append(e);root.quit()
                def detail(index, continue_):
                    try:
                        row=plan.rows[index]
                        data=field.get("1.0","end-1c")
                        if (box.curselection() != (index,) or row.id not in data):
                            if monotonic()>through: raise AssertionError("mapped actual click did not render")
                            root.after(10,lambda: detail(index,continue_))
                            return
                        self.assertIn(flow._label(title),data)
                        self.assertIn(row.created_at,data)
                        self.assertNotIn("只在第二条里",data)
                        self.assertEqual(field.cget("state"),"disabled")
                        self.assertFalse(ok.instate(["disabled"]))
                        observations.append(index)
                        continue_()
                    except BaseException as e:
                        errors.append(e);root.quit()
                def stale():
                    # Pending remap/selection event: current id and reviewed id must
                    # still match at the exact write authorization boundary.
                    box.selection_clear(0,"end")
                    box.selection_set(i)
                    ok.invoke()
                    self.assertTrue(ok.instate(["disabled"]))
                    self.assertIn("请选择",field.get("1.0","end-1c"))
                    observations.append("stale-refused")
                    children["cancel"].invoke()
                pick(i,lambda:pick(j,stale))
            except BaseException as e:
                errors.append(e);root.quit()
        root.after_idle(start)
        watchdog = root.after(6000,root.quit)
        try:
            with patch.object(flow,"_image",side_effect=AssertionError("re-read backup")):
                self.assertIsNone(flow.select(root,plan))
            if errors: raise errors[0]
            self.assertEqual(observations,[i,j,"stale-refused"])
        finally:
            root.after_cancel(watchdog)
            root.destroy()
        self.assertFalse(self.target.exists())
        self.assertEqual(before,self.state(self.source))


if __name__=="__main__":
    private_display()
    import unittest
    tests = unittest.TestSuite()
    for _ in range(8):
        tests.addTest(ActualPicker("test_actual_mapped_x11_clicks_and_stale_control"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful())
