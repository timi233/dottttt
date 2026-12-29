"""Ordinary new Unix workspace: the phone setup entry remains usable on a compact HiDPI desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.desktop import test_ordinary_memory_native as native
import unix_launcher


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private X11 fixture required")
class FirstRunHeader(unittest.TestCase):
    def test_compact_high_dpi_first_run_readiness_entry(self):
        # Tk's X11 scaling and named-font metrics can outlive this root in
        # a suite that shares a process. Set the synthetic DPI only in a child.
        r = subprocess.run([sys.executable, "-B", "-m", "test_native_first_run_header", "--fixture"],
                           capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def check_compact_high_dpi_first_run_readiness_entry(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "new.sqlite"
        initialize = unix_launcher._initialize_tk
        def large_text(*args):
            tk, root = initialize(*args)
            root.tk.call("tk", "scaling", 2.0)  # 144 DPI, not truncated test-only labels
            return tk, root

        posts = []
        request = AssistantAPI.request
        def observe(api, path, data=None, **kw):
            if data is not None:
                posts.append(path)
            return request(api, path, data, **kw)

        def exercise(app):
            if not app.snapshot or app.active or not app.root.winfo_viewable():
                return False
            self.assertEqual(app.thread_rows, [])
            self.assertIsNone(app.chat_id)
            root, phone = app.root, app.mobile_button
            self.assertEqual(phone["text"], "手机续聊设置检查")
            draft = "尚未发送的首条草稿"
            app.compose.insert("1.0", draft)
            root.focus_force(); root.update(); app.compose.focus_set(); root.update()
            actions = [w for w in phone.master.winfo_children() if w.winfo_class() == "TButton"]
            self.assertTrue({"多文件工作台 ↗", "刷新", phone["text"]} <= {w["text"] for w in actions})
            for width in (1024, 700, 1024, 700):
                root.geometry(f"{width}x500"); root.update_idletasks()
                self.assertEqual(root.winfo_width(), width)
                # Making room for the actions must not clip or hide the
                # offline model status on either resize direction.
                heading, = (w for w in phone.master.winfo_children() if w.winfo_class() == "TLabel")
                self.assertIn("模型未启用", str(heading.cget("text")))
                self.assertTrue(heading.winfo_viewable())
                self.assertGreaterEqual(heading.winfo_width(), heading.winfo_reqwidth())
                self.assertGreaterEqual(heading.winfo_height(), heading.winfo_reqheight())
                for w in actions:
                    self.assertTrue(w.winfo_viewable(), w["text"])
                    self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(),
                                            (width, w["text"], w.winfo_width(), w.winfo_reqwidth()))
                    for x in (3, w.winfo_width()-4):
                        self.assertIs(root.winfo_containing(w.winfo_rootx()+x, w.winfo_rooty()+w.winfo_height()//2), w)
                self.assertIs(root.focus_get(), app.compose)
                self.assertEqual(app.compose.get("1.0","end-1c"), draft)
            # Actual click, not .invoke(): the stock hit target opens only the
            # no-conversation prerequisite sheet. There was no pairing or send.
            x, y = phone.winfo_width()//2, phone.winfo_height()//2
            phone.event_generate("<ButtonPress-1>", x=x, y=y)
            phone.event_generate("<ButtonRelease-1>", x=x, y=y)
            root.update_idletasks()
            sheet = root.children["phone_prerequisites"]
            self.assertTrue(sheet.winfo_viewable())
            self.assertEqual(sheet.title(), "手机续聊接入条件")
            self.assertIn("手机不能连接", sheet.children["summary"]["text"])
            sheet.children["done"].invoke()
            self.assertFalse(sheet.winfo_exists())
            self.assertEqual(app.compose.get("1.0","end-1c"), draft)
            self.assertEqual(app.thread_rows, [])
            self.assertEqual(posts, [])
            return True

        with (patch.object(unix_launcher, "_initialize_tk", large_text),
              patch.object(AssistantAPI, "request", observe)):
            native.OrdinaryMemoryNative().run_app(db, exercise, discard_verified_text=True)


if __name__ == "__main__" and sys.argv[1:] == ["--fixture"]:
    case = FirstRunHeader("check_compact_high_dpi_first_run_readiness_entry")
    outcome = unittest.TextTestRunner(verbosity=2).run(case)
    raise SystemExit(0 if outcome.wasSuccessful() and not outcome.skipped else 1)
