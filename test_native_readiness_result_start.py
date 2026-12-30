"""The ordinary local readiness verdict starts at its heading, including at large type."""
import os
import sys
import unittest
from unittest.mock import patch

import test_unix_phone_readiness as fixture
from assistant_desktop import AssistantAPI


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private X11/Tk required")
class ReadinessResultStart(unittest.TestCase):
    def test_oversized_local_verdict_opens_at_start_and_can_be_read_to_end(self):
        from tkinter import font
        def check(app, ids, db, wait):
            app.activate(ids[0])
            wait(lambda: not app.active and app.chat_id == ids[0])
            draft = "在电脑上继续完善的草稿"
            app.compose.insert("1.0", draft)
            root = app.root
            default = font.nametofont("TkDefaultFont", root=root)
            saved_size = default.cget("size")
            writes = []
            original = AssistantAPI.request
            def observe(api, path, data=None, **kw):
                if data is not None:
                    writes.append(path)
                return original(api, path, data, **kw)
            try:
                default.configure(size=36)
                with patch.object(AssistantAPI, "request", observe):
                    app.mobile_button.invoke()
                    panel = app._readiness_dialog
                    panel.window.geometry("460x470")
                    root.update()
                    panel._readiness.invoke()
                    wait(lambda: panel.preview.checklist is not None and panel._result_scroll is None)
                    root.update()
                    self.assertIn("已核对选中的会话", panel._detail.get())
                    scroll, heading, detail = panel._scroll, panel._heading_label, panel._detail_label
                    self.assertGreater(detail.winfo_height(), scroll.winfo_height())
                    top, bottom = scroll.winfo_rooty(), scroll.winfo_rooty() + scroll.winfo_height()
                    self.assertGreaterEqual(heading.winfo_rooty(), top-1,
                                            "large verdict should open at its heading, not its last paragraph")
                    self.assertLess(heading.winfo_rooty() + heading.winfo_height(), bottom)
                    self.assertLess(detail.winfo_rooty(), bottom)
                    scroll.focus_force()
                    root.update()
                    scroll.event_generate("<End>")
                    root.update()
                    self.assertGreater(detail.winfo_rooty() + detail.winfo_height(), top)
                    self.assertLessEqual(detail.winfo_rooty() + detail.winfo_height(), bottom+1)
                    self.assertIn("本次检查不会生成邀请码", detail.cget("text"))
                    panel.close()
                    self.assertEqual(app.compose.get("1.0","end-1c"), draft)
                    self.assertEqual(writes, [])
            finally:
                default.configure(size=saved_size)
        fixture.OrdinaryUnixReadiness.launch(self, True, check)
