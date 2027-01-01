"""First-run ordinary desktop model setup remains discoverable at large text sizes."""
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import tkinter as tk
from tkinter import font
from unittest import TestCase
from unittest.mock import patch

import assistant_api
from desktop_local_model_settings import LocalModelPreferences, choose_model_launch
from test_task_alerts import running_service
import windows_launcher as launcher


class InstalledModelOnboarding(TestCase):
    def exercise(self, *, ordinary, rejected_profile=False, connection_result=None):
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
                    self.assertEqual(dialog.preview.saved, before)
                    self.assertFalse(dialog.enabled.get())
                    service.invoke(label)
                    self.assertIs(dialog, view._model_setup_dialog)
                    dialog.enabled.set(True)
                    dialog.name.set("example-local")
                    dialog.port.set("11434" if port != 11434 else "11435")
                    dialog.check_button.invoke()
                    self.assertIn("格式正确", dialog.detail.get())
                    self.assertTrue(dialog.test_button.instate(["!disabled"]))
                    if rejected_profile:
                        self.assertIn("仅预览", dialog.detail.get())
                        self.assertTrue(dialog.save_button.instate(["disabled"]))
                    else:
                        self.assertTrue(dialog.save_button.instate(["!disabled"]))
                    if connection_result:
                        # A first-time user can test from the fixed footer even
                        # while reading the instructions at the top of the form.
                        from desktop_local_model_probe import ModelAvailability
                        release = Event()
                        def finish(*args, **kw):
                            if not release.wait(4):
                                raise AssertionError("fixture did not release the model-list reply")
                            return ModelAvailability.UNREACHABLE
                        provider_probe.side_effect = finish
                        w = dialog.window
                        w.geometry("460x340")
                        w.update()
                        dialog.test_button.focus_force()
                        dialog.layout.canvas.yview_moveto(0)
                        w.update()
                        dialog.test_button.event_generate("<Key-space>")
                        try:
                            w.update()
                            if connection_result == "moved":
                                # The user goes back to their model name while
                                # a list check is pending. Its async completion
                                # must never move focus back to the result.
                                dialog.name_field.focus_set()
                                w.update()
                        finally:
                            release.set()
                        while dialog.service_check.state is not ModelAvailability.UNREACHABLE:
                            self.assertLess(monotonic(), end, "list check did not finish")
                            w.update()
                        w.update()
                        self.assertIn("检查端口", dialog.service_detail.get())
                        result, = (label for label in dialog.layout.labels
                                   if str(label.cget("textvariable")) == str(dialog.service_detail))
                        if connection_result == "moved":
                            target = dialog.name_field
                            self.assertIs(w.focus_get(), target)
                        else:
                            target = result
                        x = target.winfo_rootx() + target.winfo_width() // 2
                        for y in (target.winfo_rooty()+1, target.winfo_rooty()+target.winfo_height()-2):
                            self.assertIs(w.winfo_containing(x, y), target,
                                          "the recovery hint or the user's chosen field is offscreen")
                    view.close_model_setup()
                    self.assertEqual(view.compose.get("1.0", "end-1c"), "这是一条尚未发送的草稿")
                    self.assertEqual(prefs.load(), before)
            except BaseException as exc:
                failures.append(str(exc) or type(exc).__name__)
            root.quit()

        try:
            with TemporaryDirectory() as tmp, running_service(Path(tmp).resolve() / "fixture.sqlite") as port:
                # macOS may expose the test runner's temporary directory via an
                # alias. Canonicalize ONLY our synthetic parent, never user input.
                base = Path(tmp).resolve(strict=True)
                owned = base / "profile"
                owned.mkdir(mode=0o700)
                selected = owned
                if rejected_profile:
                    selected = base / "not-an-approved-profile"
                    if os.name == "nt":
                        # No symlink privilege is needed for the Windows fixture.
                        selected.write_bytes(b"ordinary file, not a profile directory")
                    else:
                        selected.symlink_to(owned, target_is_directory=True)
                prefs = LocalModelPreferences(selected)
                before = prefs.load()
                expected = "unavailable" if rejected_profile else "missing"
                self.assertEqual(before.status, expected)
                launch = choose_model_launch(prefs, assistant_port=port, cli_model=None, cli_url=None)
                self.assertEqual((launch.name, launch.source), (None, expected))
                setup = (prefs, launch) if ordinary else None
                font.nametofont("TkDefaultFont", root=root).configure(size=18)
                with patch.object(launcher, "InstalledWindow", side_effect=create), \
                        patch("desktop_local_model_dialog.read_model_availability") as provider_probe, \
                        patch.object(assistant_api.AssistantAPI, "_model_response") as inference, \
                        patch.object(prefs, "save", side_effect=AssertionError("unexpected save")) as save:
                    root.after(20, inspect)
                    launcher.run_gui(port, root=root, model_setup=setup,
                                     phone_setup_context=(lambda *_: None) if ordinary else None)
                    self.assertEqual(failures, [])
                    if connection_result:
                        provider_probe.assert_called_once()
                    else:
                        provider_probe.assert_not_called()
                    inference.assert_not_called()
                    save.assert_not_called()
                self.assertEqual(failures, [])
                self.assertEqual(list(owned.iterdir()), [])
                if rejected_profile:
                    if os.name == "nt":
                        self.assertEqual(selected.read_bytes(), b"ordinary file, not a profile directory")
                    else:
                        self.assertTrue(selected.is_symlink())
                        self.assertEqual(selected.readlink(), owned)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
            views.clear()
            gc.collect()

    def test_offline_new_user_reaches_real_settings_without_probe_or_write(self):
        self.exercise(ordinary=True)

    def test_unavailable_profile_stays_read_only_not_missing(self):
        self.exercise(ordinary=True, rejected_profile=True)

    def test_separate_mode_without_setup_has_no_dead_end_instruction(self):
        self.exercise(ordinary=False)

    def test_first_run_connection_failure_is_readable_from_fixed_footer(self):
        self.exercise(ordinary=True, connection_result="reading")

    def test_connection_result_does_not_steal_focus_after_user_moves(self):
        self.exercise(ordinary=True, connection_result="moved")
