"""Keyboard activation acts on the focused native memory-dialog action."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as driver_module


def activate(app, driver, title, launch, new, button, *, key="Return"):
    finished = []
    errors = []
    def run():
        dialogs = [w for w in app.root.winfo_children()
                   if w.winfo_class() == "Toplevel" and w.title() == title]
        if not dialogs or not dialogs[0].winfo_viewable() or dialogs[0].grab_current() is not dialogs[0]:
            app.root.after(20, run)
            return
        dialog, = dialogs
        try:
            dialog.entry.delete(0, "end")
            dialog.entry.insert(0, new)
            def descend(w):
                for child in w.winfo_children():
                    yield child
                    yield from descend(child)
            if button is None:
                target = dialog.entry
            else:
                target, = [w for w in descend(dialog)
                           if w.winfo_class() == "TButton" and w.cget("text") == button]
            target.focus_force()
            app.root.update()
            driver.assertIs(dialog.focus_get(), target)
            target.event_generate(f"<KeyPress-{key}>")
            finished.append(True)
        except Exception as exc:
            errors.append(exc)
            if dialog.winfo_exists():
                dialog.cancel()

    def close():
        errors.append(AssertionError("focused key did not close its dialog"))
        for w in app.root.winfo_children():
            if w.winfo_class() == "Toplevel" and w.title() == title:
                w.cancel()
    alarm = app.root.after(3000, close)
    try:
        app.root.after(20, run)
        driver.click(app.panels["memory"][0], launch)
    finally:
        app.root.after_cancel(alarm)
    if errors:
        raise errors[0]
    driver.assertEqual(finished, [True])


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "requires isolated native X11 and loopback")
class MemoryKeyboardAction(unittest.TestCase):
    def test_cancel_and_save_follow_button_across_restart(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        driver = driver_module.OrdinaryMemoryNative()
        original = "本机保留的旧偏好"
        unwanted = "点了取消，绝不能存入的编辑"
        wanted = "明确选择保存的新偏好"
        note = BASE + "/memory"
        writes = []
        real = AssistantAPI.request

        def observe(api, path, data=None, **kwargs):
            if path.startswith(note) and data is not None:
                writes.append((path, data.copy()))
            return real(api, path, data, **kwargs)

        with TemporaryDirectory() as root, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            db = Path(root) / "memory.sqlite"
            phase = 0
            old = None

            def edit(app):
                nonlocal phase, old
                if not app.snapshot or app.active:
                    return False
                driver.open_panel(app)
                if phase == 0:
                    old = real(app.api, note, {"text": original})
                    app.refresh(explicit=True)
                elif phase == 1:
                    self.assertEqual(app.selected_record("memory"), old)
                    activate(app, driver, "编辑记忆", "编辑所选", unwanted, "取消")
                elif phase == 2:
                    self.assertEqual(writes, [], "pressing Enter on Cancel must not send a save")
                    self.assertEqual(real(app.api, BASE)["memory"], [old])
                    activate(app, driver, "新增记忆", "新增记忆", unwanted, "取消", key="KP_Enter")
                elif phase == 3:
                    self.assertEqual(writes, [])
                    self.assertEqual(real(app.api, BASE)["memory"], [old])
                    activate(app, driver, "编辑记忆", "编辑所选", wanted, "保存")
                else:
                    self.assertEqual(len(writes), 1)
                    self.assertEqual(writes[0][0], note)
                    self.assertEqual(writes[0][1]["id"], old["id"])
                    self.assertEqual(writes[0][1]["text"], wanted)
                    return True
                phase += 1
                return False

            driver.run_app(db, edit)
            def reopen(app):
                if not app.snapshot or app.active:
                    return False
                driver.open_panel(app)
                self.assertEqual(app.selected_record("memory"), {**old, "text": wanted})
                self.assertEqual(len(writes), 1)
                # Enter from the text field is still the default Save. With
                # identical text it closes without a new update request.
                activate(app, driver, "编辑记忆", "编辑所选", wanted, None)
                self.assertEqual(len(writes), 1)
                return True
            driver.run_app(db, reopen)
