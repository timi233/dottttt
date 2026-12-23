"""Open the real ordinary Unix settings menu; never invoke a model."""
from pathlib import Path
import gc
import os
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from desktop_local_model_settings import LocalModelPreferences
from evidence.desktop import test_ordinary_memory_native as native


@skipUnless(sys.platform in ("linux", "darwin") and (sys.platform == "darwin" or os.getenv("DISPLAY")),
            "native Unix display required")
class OrdinaryAttachmentSettingsGuidance(TestCase):
    def test_save_and_reopen_show_actual_scope_and_restart_path(self):
        def open_menu(app):
            bar = app.root.nametowidget(str(app.root.cget("menu")))
            local = app.root.nametowidget(str(bar.entrycget("本机服务", "menu")))
            local.invoke("本机模型设置…")
            return app._product_attachment_controls._dialog

        def current_labels(dialog):
            return "\n".join(str(w.cget("text")) for w in dialog.layout.labels)

        with TemporaryDirectory(prefix="ordinary-settings-") as temp:
            db = Path(temp).resolve() / "app.sqlite"
            prefs = LocalModelPreferences(db.parent)
            def first(app):
                if not app.snapshot or app.active:
                    return False
                d = open_menu(app)
                self.assertFalse(d.enabled.get())
                self.assertEqual(d.review_mode.get(), "off")
                self.assertIn("普通聊天保持离线", current_labels(d))
                self.assertIn("附件", d.toggle.cget("text"))
                d.enabled.set(True)
                d.name.set("synthetic-optional")
                d.port.set("19599" if app.api.port != 19599 else "19598")
                d.review_mode.set("json")
                d.check_button.invoke()
                with patch.object(d._messagebox, "askyesno", return_value=True):
                    d.save_button.invoke()
                self.assertEqual(prefs.load().selection.attachment_review_mode, "json")
                self.assertIn("关闭整个助理窗口", d.detail.get())
                self.assertNotIn("从「本机服务」退出", d.detail.get())
                d.close()
                again = open_menu(app)
                self.assertEqual(again.review_mode.get(), "json")
                self.assertIn("关闭整个助理窗口", current_labels(again))
                return True

            def second(app):
                if not app.snapshot or app.active:
                    return False
                controls = app._product_attachment_controls
                self.assertTrue(controls._backend.available())
                d = open_menu(app)
                self.assertFalse(controls._backend.available())
                self.assertIn("即使不保存", current_labels(d))
                self.assertIn("关闭整个助理窗口", current_labels(d))
                self.assertEqual(d.review_mode.get(), "json")
                d.close()
                self.assertEqual(prefs.load().selection.attachment_review_mode, "json")
                self.assertFalse(controls._backend.available())
                return True

            with patch("desktop_local_model_dialog.read_model_availability") as probe, \
                    patch("attachment_model_transport.PreparedRequest.send") as provider:
                native.OrdinaryMemoryNative().run_app(db, first)
                gc.collect()
                native.OrdinaryMemoryNative().run_app(db, second)
                probe.assert_not_called()
                provider.assert_not_called()
                gc.collect()
