"""Compact native onboarding: read the full pre-file decision, then cancel without a write."""
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from tkinter import font
import unittest
from unittest.mock import patch

import unix_launcher
from assistant_desktop import AssistantAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated native X11")
class FirstAttachmentHint(unittest.TestCase):
    def test_full_order_visible_before_cancel_with_large_text(self):
        initialize = unix_launcher._initialize_tk
        def large_text(*args):
            tk, root = initialize(*args)
            font.nametofont("TkDefaultFont", root=root).configure(family="Noto Sans CJK SC", size=16)
            return tk, root

        posts = []
        request = AssistantAPI.request
        def observe(api, path, data=None, **kw):
            if data is not None:
                posts.append(path)
            return request(api, path, data, **kw)

        def exercise(app):
            if app.active or not app.snapshot:
                return False
            root = app.root
            self.assertIsNone(app.chat_id)
            self.assertEqual(app.thread_rows, [])
            self.assertIs(app.snapshot["model_enabled"], False)
            self.assertIn("暂不生成模型回答", app.history.get("1.0", "end-1c"))
            app.compose.insert("1.0", "尚未发送的首条草稿")
            root.focus_force(); app.compose.focus_set(); root.update()
            hint = next(w for w in app.attachment_bar.winfo_children()
                        if w.winfo_class() == "TLabel" and str(w["textvariable"]) == str(app.attachment_summary))
            self.assertEqual(hint["text"], "先确认新会话，再选择文件")
            for width in (700, 990, 700):
                root.geometry(f"{width}x500")
                root.update_idletasks()
                self.assertEqual(root.winfo_width(), width)
                self.assertTrue(hint.winfo_viewable())
                self.assertGreaterEqual(hint.winfo_width(), hint.winfo_reqwidth(),
                                        f"clipped first-run attachment hint at {width}px")
                self.assertGreaterEqual(hint.winfo_height(), hint.winfo_reqheight())
                self.assertIs(root.focus_get(), app.compose)
            button = app.attach_button
            self.assertEqual(button["text"], "新建会话并加附件…")
            self.assertFalse(button.instate(["disabled"]))
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
            seen = []
            def cancel():
                for dialog in root.winfo_children():
                    if dialog.winfo_class() == "Toplevel" and dialog.title() == "新建会话":
                        seen.append(dialog.title())
                        dialog.cancel()
                        return
                root.after(20, cancel)
            def stop_modal():
                for w in root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.destroy()
            root.after(15, cancel)
            timeout = root.after(2200, stop_modal)
            try:
                x, y = button.winfo_width()//2, button.winfo_height()//2
                self.assertIs(root.winfo_containing(button.winfo_rootx()+x, button.winfo_rooty()+y), button)
                button.event_generate("<ButtonPress-1>", x=x, y=y)
                button.event_generate("<ButtonRelease-1>", x=x, y=y)
            finally:
                root.after_cancel(timeout)
            self.assertEqual(seen, ["新建会话"])
            self.assertEqual(app.thread_rows, [])
            self.assertIsNone(app.chat_id)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "尚未发送的首条草稿")
            self.assertEqual(posts, [])
            return True

        with (TemporaryDirectory() as tmp, patch.object(unix_launcher, "_initialize_tk", large_text),
              patch.object(AssistantAPI, "request", observe),
              patch("tkinter.filedialog.askopenfilenames", side_effect=AssertionError("file chooser after cancel"))):
            native.OrdinaryMemoryNative().run_app(Path(tmp)/"ordinary.sqlite", exercise, discard_verified_text=True)
