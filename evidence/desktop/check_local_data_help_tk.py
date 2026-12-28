"""Source-only healthy Unix local data help; actual private Linux Tk, no recovery."""
import os
import re
import sys
import time
import unittest
from unittest.mock import patch
from weakref import ref

from test_unix_launcher import NativeLaunchTest
import unix_launcher as launcher

TITLE="本机备份与恢复说明"


def descendants(root):
    for child in root.winfo_children():
        yield child
        yield from descendants(child)


def cascades(menu):
    return {menu.entrycget(i,"label"):menu.nametowidget(str(menu.entrycget(i,"menu")))
            for i in range((menu.index("end") or 0)+1) if menu.type(i)=="cascade"}


class LocalDataHelp(NativeLaunchTest):
    def test_healthy_owned_window_help_discoverable_readable_no_action(self):
        real_window=launcher._window
        faults=[];checks=[]
        def capture(root,port,**options):
            app=real_window(root,port,**options)
            deadline=time.monotonic()+10
            def check():
                try:
                    if not root.winfo_viewable() or not app.snapshot:
                        self.assertLess(time.monotonic(),deadline)
                        current=callback()
                        if current is not None: root.after(25,current)
                        return
                    self.assertEqual(root.tk.call("tk","windowingsystem"),"x11")
                    bar=root.nametowidget(str(root.cget("menu")))
                    menus=cascades(bar)
                    self.assertIn("本机服务",menus)
                    self.assertIn("聊天存档",menus)
                    self.assertIn("帮助",menus,"healthy ordinary Unix has no discoverable backup/recovery help")
                    help_menu=menus["帮助"]
                    self.assertEqual(help_menu.type(0),"command")
                    self.assertEqual(help_menu.entrycget(0,"label"),TITLE+"…")
                    app.compose.insert("1.0","合成未发送草稿 · 保持不变")
                    root.focus_force();app.compose.focus_set();root.update()
                    self.assertIs(root.focus_get(),app.compose)
                    draft=app.compose.get("1.0","end-1c");history=app.history.get("1.0","end-1c")
                    before={path.name:(path.read_bytes(),path.stat().st_mode) for path in self.root.iterdir() if path.is_file()}
                    with patch.object(app.api,"request",wraps=app.api.request) as requests:
                        help_menu.invoke(0)
                        self.assertEqual(requests.call_count,0,"opening help contacted the service")
                        root.update_idletasks()
                        found=[child for child in root.winfo_children() if child.winfo_class()=="Toplevel" and child.title()==TITLE]
                        self.assertEqual(len(found),1);win=found[0]
                        self.assertTrue(win.winfo_viewable())
                        help_menu.invoke(0);root.update_idletasks()
                        self.assertEqual([child for child in root.winfo_children() if child.winfo_class()=="Toplevel" and child.title()==TITLE],[win])
                        reader,=tuple(child for child in descendants(win) if child.winfo_class()=="Text")
                        close,=tuple(child for child in descendants(win) if child.winfo_class()=="TButton")
                        text=reader.get("1.0","end-1c")
                        for phrase in ("完整工作区目录","完全退出","不要删除","不要覆盖","可读写的工作副本","不是只读预览","聊天存档不是工作区备份","--db","不会检查、复制、打开或恢复任何文件"):
                            self.assertIn(phrase,text)
                        self.assertNotIn(str(self.db),text)
                        self.assertEqual(reader.cget("state"),"disabled")
                        self.assertEqual(str(reader.cget("takefocus")),"1")
                        win.geometry("360x260");win.focus_force();reader.focus_set();root.update()
                        self.assertGreater(reader.winfo_height(),reader.winfo_reqheight()//2)
                        self.assertTrue(close.winfo_viewable());self.assertGreaterEqual(close.winfo_width(),close.winfo_reqwidth())
                        self.assertLess(reader.yview()[1],1.0)
                        reader.event_generate("<End>");root.update_idletasks();self.assertEqual(reader.yview()[1],1.0)
                        reader.event_generate("<Home>");root.update_idletasks();self.assertEqual(reader.yview()[0],0.0)
                        reader.event_generate("<Tab>");root.update_idletasks();self.assertIs(win.focus_get(),close)
                        close.event_generate("<Escape>");root.update_idletasks();self.assertFalse(win.winfo_exists())
                        # The private bare X11 server has no window manager.
                        # Assert the exact remembered focus target, not a
                        # synthetic forced global focus claim.
                        self.assertIs(root.focus_lastfor(),app.compose)
                        self.assertEqual(app.compose.get("1.0","end-1c"),draft)
                        self.assertEqual(app.history.get("1.0","end-1c"),history)
                        root.focus_force();app.compose.focus_set();root.update_idletasks()
                        app.compose.event_generate("<F1>");root.update_idletasks()
                        second,=[child for child in root.winfo_children() if child.winfo_class()=="Toplevel" and child.title()==TITLE]
                        self.assertTrue(second.winfo_viewable())
                        second.tk.call(second.protocol("WM_DELETE_WINDOW"));root.update_idletasks()
                        self.assertFalse(second.winfo_exists())
                        self.assertTrue(all(len(call.args)<2 and not call.kwargs.get("body") for call in requests.call_args_list),requests.call_args_list)
                    after={path.name:(path.read_bytes(),path.stat().st_mode) for path in self.root.iterdir() if path.is_file()}
                    self.assertEqual(after,before,"help changed workspace bytes or file set")
                    checks.append(True);root.quit()
                except BaseException as exc:
                    faults.append(exc);root.quit()
            callback=ref(check);root.after(0,check)
            return app
        with patch.object(launcher,"_window",capture):
            self.assertEqual(launcher.main(["--db",str(self.db),"--port","0"]),0)
        if faults: raise faults[0]
        self.assertEqual(checks,[True])

    def test_existing_menu_optional_and_mac_static_guidance_no_platform_claim(self):
        import tkinter as tk
        root=tk.Tk(); root.geometry("360x260")
        try:
            launcher._mount_local_data_help(root)
            menu=root.nametowidget(str(root.cget("menu")))
            help_menu=cascades(menu)["帮助"]
            help_menu.invoke(0);root.update()
            win,=[child for child in root.winfo_children() if child.winfo_class()=="Toplevel"]
            self.assertEqual(win.title(),TITLE)
            reader,=tuple(child for child in descendants(win) if child.winfo_class()=="Text")
            self.assertIn("不是只读预览",reader.get("1.0","end-1c"))
            mac=launcher._local_data_help_text("darwin")
            self.assertIn("~/Library/Application Support/Dottttt",mac)
            self.assertIn("Finder 双击",mac);self.assertIn("--db",mac)
            self.assertNotIn("Aqua",mac)
        finally:root.destroy()

if __name__=="__main__":
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    parent=os.environ.get("DOT_TEST_PARENT_MNTNS","")
    if (sys.platform!="linux" or os.geteuid()==0 or not re.fullmatch(r"mnt:\[\d+\]",parent)
            or os.readlink("/proc/self/ns/mnt")==parent):
        raise RuntimeError("isolated non-root Linux fixture required")
    loopback_only_linux()
    names=("test_healthy_owned_window_help_discoverable_readable_no_action","test_existing_menu_optional_and_mac_static_guidance_no_platform_claim")
    selected=tuple(sys.argv[1:]) or names
    if any(item not in names for item in selected):raise RuntimeError("unknown evidence test")
    raise SystemExit(0 if unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(LocalDataHelp(name) for name in selected)).wasSuccessful() else 1)
