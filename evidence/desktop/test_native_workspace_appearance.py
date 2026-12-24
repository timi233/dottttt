"""Appearance checks on the real ordinary Tk shell; no renderer mock or inference."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import unix_launcher
from evidence.desktop import test_ordinary_memory_native as native


def luminance(root, color):
    def linear(value):
        value /= 65535
        return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
    return sum(a*linear(b) for a,b in zip((.2126, .7152, .0722), root.winfo_rgb(color)))


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated Linux desktop")
class NativeWorkspaceAppearance(unittest.TestCase):
    def launch(self, drive, *, gtk_theme="", palette=None, discard_verified_text=False):
        from tkinter import ttk
        factory = unix_launcher._tk
        def make():
            tk, root = factory()
            ttk.Style(root).theme_use("default")
            if palette:
                root.tk_setPalette(background=palette, foreground="white")
            return tk, root
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"GTK_THEME": gtk_theme}), \
                patch.object(unix_launcher, "_tk", make):
            native.OrdinaryMemoryNative().run_app(Path(directory)/"test.sqlite", drive, discard_verified_text=discard_verified_text)

    def test_real_contrast_focus_and_runtime_system_theme(self):
        from tkinter import ttk
        step = 0
        def check(app):
            nonlocal step
            if app.active or not app.snapshot: return False
            style = ttk.Style(app.root)
            if step == 0:
                self.assertTrue(app._workspace_style)
                for name in ("WorkPrimary.TButton", "WorkHead.TButton", "WorkQuiet.TButton", "WorkSideAction.TButton"):
                    for state in ((), ("disabled",), ("pressed",), ("active",)):
                        fg = luminance(app.root, style.lookup(name,"foreground",state))
                        bg = luminance(app.root, style.lookup(name,"background",state))
                        self.assertGreaterEqual((max(fg,bg)+.05)/(min(fg,bg)+.05),4.5,(name,state))
                for fg,bg in ((app.compose["highlightcolor"], app.compose["background"]),
                        (style.lookup("WorkPrimary.TButton","focuscolor"), style.lookup("WorkPrimary.TButton","background"))):
                    a, b = luminance(app.root, fg), luminance(app.root, bg)
                    self.assertGreaterEqual((max(a,b)+.05)/(min(a,b)+.05),3)
                self.assertEqual(str(app.send_button["style"]), "WorkPrimary.TButton")
                self.assertFalse(app.send_button.instate(["disabled"]))
                self.assertIn("离线模式", app.connection.get())
                self.assertEqual(app.api.tasks(), [])
                app.compose.insert("1.0","切换主题时保留这段草稿")
                self.assertTrue(app._intro_button.winfo_exists())
                style.theme_use("clam")  # owner switches to a non-stock toolkit theme
                step = 1
            else:
                self.assertFalse(app._workspace_style)
                self.assertNotEqual(str(app.send_button["style"]),"WorkPrimary.TButton")
                self.assertNotEqual(str(app.compose["background"]), "#f7faf6")
                self.assertEqual(app.compose.get("1.0","end-1c"),"切换主题时保留这段草稿")
                self.assertIsNone(app.chat_id)
                return True
            return False
        self.launch(check, discard_verified_text=True)

    def test_high_contrast_request_and_dark_system_palette_are_not_overridden(self):
        def check(app):
            if app.active or not app.snapshot: return False
            self.assertFalse(app._workspace_style)
            self.assertNotEqual(str(app.send_button["style"]), "WorkPrimary.TButton")
            self.assertNotEqual(str(app.compose["background"]), "#f7faf6")
            return True
        self.launch(check, gtk_theme="HighContrastInverse")
        self.launch(check, palette="#171717")
