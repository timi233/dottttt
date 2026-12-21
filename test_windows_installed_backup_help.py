"""Ordinary Windows service menu's offline help. Synthetic UI, no backend or recovery."""
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import messagebox
import unittest
from unittest.mock import Mock, patch

import windows_launcher as launcher


class InstalledBackupHelp(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("requires a mapped Tk display")
        self.addCleanup(gc.collect)
        self.addCleanup(self.destroy_root)

    def destroy_root(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run_menu(self, inspect_menu, *, ordinary):
        # Real launcher/menu injection point, no service, files or model.
        root = self.root
        failure = []
        def inspect():
            try:
                menubar = root.nametowidget(str(root.cget("menu")))
                menu = root.nametowidget(str(menubar.entrycget("本机服务", "menu")))
                inspect_menu(menu)
            except BaseException as exc:
                failure.append(exc)
            finally:
                root.quit()
        with patch.object(launcher, "InstalledWindow", return_value=Mock()):
            root.after(0, inspect)
            launcher.run_gui(8765, root=root, phone_setup_context=(lambda: None) if ordinary else None,
                             model_setup=(None, None) if ordinary else None)
        if failure:
            raise failure[0]

    def test_ordinary_menu_is_parented_offline_help_only(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, {"LOCALAPPDATA": home}):
            data = Path(home) / "Dottttt" / "data"
            data.mkdir(parents=True)
            original = data / "assistant.sqlite"
            original.write_bytes(b"synthetic unchanged fixture")
            with patch.object(messagebox, "showinfo", return_value="ok") as dialog, \
                    patch.object(launcher.webbrowser, "open") as browser:
                self.run_menu(lambda menu: menu.invoke("备份与恢复说明…"), ordinary=True)
            dialog.assert_called_once()
            self.assertEqual(dialog.call_args.args[0], "备份与恢复说明")
            self.assertIs(dialog.call_args.kwargs["parent"], self.root)
            detail = dialog.call_args.kwargs["detail"]
            for fragment in ("退出本机服务", "确认当前用户的 Dottttt.exe 已全部退出", "无法确认时",
                             r"%LOCALAPPDATA%\Dottttt\data", "不要覆盖已有备份",
                             "不要删除锁文件或数据库日志", "不能预览或恢复"):
                self.assertIn(fragment, detail)
            self.assertNotIn(home, detail)
            browser.assert_not_called()
            self.assertEqual(list(data.iterdir()), [original])
            self.assertEqual(original.read_bytes(), b"synthetic unchanged fixture")

    def test_separate_profile_mode_has_no_default_directory_instruction(self):
        def inspect(menu):
            labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                      if menu.type(i) == "command"]
            self.assertNotIn("备份与恢复说明…", labels)
        self.run_menu(inspect, ordinary=False)

    def test_x11_real_dialog_dismiss_leaves_original_window_and_menu(self):
        root = self.root
        if root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("X11 real modal; other platforms run native-menu contract above")
        def inspect(menu):
            observed = []
            def dismiss():
                dialog = ".__tk__messagebox"
                if root.tk.getboolean(root.tk.call("winfo", "exists", dialog + ".ok")):
                    observed.append(root.tk.call("wm", "title", dialog))
                    root.tk.call(dialog + ".ok", "invoke")
                else:
                    root.after(15, dismiss)
            def abort():
                # Test-only escape if a defective modal cannot be dismissed.
                root.destroy()
            timer = root.after(2500, abort)
            root.after(0, dismiss)
            menu.invoke("备份与恢复说明…")
            root.after_cancel(timer)
            self.assertEqual(observed, ["备份与恢复说明"])
            self.assertTrue(root.winfo_exists())
            self.assertFalse(root.tk.getboolean(root.tk.call("winfo", "exists", ".__tk__messagebox")))
            self.assertEqual(menu.type("退出本机服务"), "command")
        self.run_menu(inspect, ordinary=True)


if __name__ == "__main__":
    unittest.main()
