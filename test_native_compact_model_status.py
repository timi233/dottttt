"""A small native window must not hide the offline/model boundary on resumed work."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual X11 Tk required")
class CompactMode(unittest.TestCase):
    def test_resumed_thread_shows_mode_without_sending_or_losing_draft(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "chat.sqlite"
        with closing(AssistantStore(db)) as store:
            ident = store.new_thread("春季工作")["id"]
            store.append(ident, "user", "先整理手上的材料")
        real = AssistantAPI.request
        # First mode is the ordinary offline launch; change only the overview
        # flag for configured/unconfirmed UI projections. No model is launched.
        modes = (False, True, None)
        cues = (("本机已连", "模型未启用"), ("已配置", "未检查连通性"), ("模型状态未确认",))
        step, resized, writes = 0, False, []

        def read(api, path, data=None, **kwargs):
            if data is not None:
                writes.append(path)
            result = real(api, path, data, **kwargs)
            if path == BASE and data is None:
                self.assertIs(result["model_enabled"], False)
                if modes[step] is True:
                    return {**result, "model_enabled": True}
                if modes[step] is None:
                    return {key: value for key, value in result.items() if key != "model_enabled"}
            return result

        def visit(app):
            nonlocal resized, step
            if app.active or app.chat_id != ident or "先整理手上的材料" not in app.history.get("1.0", "end-1c"):
                return False
            root = app.root
            if not resized:
                root.geometry("700x500")
                root.update_idletasks()
                app.compose.insert("1.0", "还没发送")
                resized = True
                return False
            self.assertEqual(root.winfo_width(), 700)
            self.assertEqual(root.winfo_height(), 500)
            self.assertIs(app.snapshot.get("model_enabled"), modes[step])
            root.update_idletasks()
            toolbar = app.mobile_button.master
            heading, = (w for w in toolbar.winfo_children() if w.winfo_class() == "TLabel")
            for cue in cues[step]:
                self.assertIn(cue, str(heading.cget("text")))
            for w in toolbar.winfo_children():
                self.assertTrue(w.winfo_ismapped())
                self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(), (modes[step], w.winfo_class()))
                self.assertLessEqual(w.winfo_rootx() + w.winfo_width(), root.winfo_rootx() + root.winfo_width())
            self.assertEqual(app.compose.get("1.0", "end-1c"), "还没发送")
            self.assertFalse(writes)
            if step + 1 == len(modes):
                return True
            step += 1
            app.refresh(explicit=True)
            return False

        with patch.object(AssistantAPI, "request", read):
            native.OrdinaryMemoryNative().run_app(db, visit, discard_verified_text=True)
        self.assertFalse(writes)
