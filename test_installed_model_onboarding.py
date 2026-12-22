"""First-run ordinary desktop model setup remains discoverable at large text sizes."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import tkinter as tk
from tkinter import font
from unittest import TestCase
from unittest.mock import patch

import assistant_api
from desktop_local_model_settings import DEFAULT_MODEL_URL, LocalModelPreferences, ModelLaunch
from test_task_alerts import running_service
import windows_launcher as launcher


class InstalledModelOnboarding(TestCase):
    def exercise(self, *, ordinary):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("requires a native Tk display")
        original = launcher.InstalledWindow
        views, failures = [], []
        end = monotonic() + 8

        def create(*args, **kwargs):
            view = original(*args, **kwargs)
            views.append(view)
            root.geometry("700x500")
            return view

        def inspect():
            try:
                view, = views
                if not view.snapshot or view.active:
                    self.assertLess(monotonic(), end, "first desktop snapshot did not arrive")
                    root.after(20, inspect)
                    return
                self.assertIs(view.snapshot.get("model_enabled"), False)
                menubar = root.nametowidget(str(root.cget("menu")))
                service = root.nametowidget(str(menubar.entrycget("本机服务", "menu")))
                commands = [service.entrycget(i, "label") for i in range(service.index("end") + 1)
                            if service.type(i) == "command"]
                model_commands = [cmd for cmd in commands if "本机模型设置" in cmd]
                if not ordinary:
                    self.assertEqual(model_commands, [])
                    self.assertNotIn("本机模型设置", view.status.get())
                else:
                    self.assertIn("本机服务 → 本机模型设置", view.status.get())
                    label, = model_commands
                    self.assertEqual(label[int(service.entrycget(label, "underline"))], "M")
                    self.assertIsNone(view._model_setup_dialog)
                    view.compose.insert("1.0", "这是一条尚未发送的草稿")
                    service.invoke(label)
                    dialog = view._model_setup_dialog
                    self.assertEqual(dialog.window.title(), "本机模型设置")
                    self.assertFalse(dialog.enabled.get())
                    service.invoke(label)
                    self.assertIs(dialog, view._model_setup_dialog)
                    dialog.enabled.set(True)
                    dialog.name.set("example-local")
                    dialog.port.set("11434" if port != 11434 else "11435")
                    dialog.check_button.invoke()
                    self.assertIn("格式正确", dialog.detail.get())
                    self.assertTrue(dialog.test_button.instate(["!disabled"]))
                    view.close_model_setup()
                    self.assertEqual(view.compose.get("1.0", "end-1c"), "这是一条尚未发送的草稿")
                    self.assertEqual(prefs.load().status, "missing")
            except BaseException as exc:
                failures.append(str(exc) or type(exc).__name__)
            root.quit()

        try:
            with TemporaryDirectory() as tmp, running_service(Path(tmp) / "fixture.sqlite") as port:
                prefs = LocalModelPreferences(Path(tmp))
                setup = (prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing")) if ordinary else None
                font.nametofont("TkDefaultFont", root=root).configure(size=18)
                with patch.object(launcher, "InstalledWindow", side_effect=create), \
                        patch("desktop_local_model_dialog.read_model_availability") as provider_probe, \
                        patch.object(assistant_api.AssistantAPI, "_model_response") as inference:
                    root.after(20, inspect)
                    launcher.run_gui(port, root=root, model_setup=setup,
                                     phone_setup_context=(lambda *_: None) if ordinary else None)
                    provider_probe.assert_not_called()
                    inference.assert_not_called()
                self.assertEqual(failures, [])
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
            views.clear()
            gc.collect()

    def test_offline_new_user_reaches_real_settings_without_probe_or_write(self):
        self.exercise(ordinary=True)

    def test_separate_mode_without_setup_has_no_dead_end_instruction(self):
        self.exercise(ordinary=False)
