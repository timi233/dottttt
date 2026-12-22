"""The ordinary installed-style chat remains usable without a mouse."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase

from assistant_desktop import AssistantAPI, BASE
from test_task_alerts import running_service
from windows_launcher import InstalledWindow, _clear_owned_timers


class NativeKeyboardEntry(TestCase):
    def test_empty_chat_focus_tab_traversal_send_and_no_refresh_focus_steal(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        app = focus = None
        def pump(check):
            until = monotonic() + 8
            while monotonic() < until:
                root.update()
                if check():
                    return
                sleep(.005)
            self.fail("native UI did not reach the expected focus or local receipt")
        def key(sequence):
            root.focus_get().event_generate(sequence)
            root.update()
        try:
            with TemporaryDirectory(prefix="dot-native-keys-") as directory, running_service(Path(directory).resolve() / "fixture.sqlite") as port:
                # Establish OS focus on the window, not the composer. This also
                # works on the headless display, which has no window manager.
                root.update(); root.focus_force(); root.update()
                local = AssistantAPI(port)
                app = InstalledWindow(root, local)
                pump(lambda: bool(app.snapshot))
                self.assertEqual(local.request(BASE)["threads"], [])
                self.assertIs(root.focus_get(), app.compose)
                self.assertIn("暂不生成模型回答", app.history.get("1.0", "end"))
                key("<KeyPress-a>"); key("<Return>"); key("<KeyPress-b>")
                self.assertEqual(app.compose.get("1.0", "end-1c"), "a\nb")
                key("<Tab>")
                if app.snapshot.get("chat_proposals_enabled"):
                    self.assertIs(root.focus_get().master, app.tz_row)
                    key("<Tab>")
                self.assertIs(root.focus_get(), app.send_button)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "a\nb")
                key("<Shift-Tab>")
                if app.snapshot.get("chat_proposals_enabled"):
                    self.assertIs(root.focus_get().master, app.tz_row)
                    key("<Shift-Tab>")
                self.assertIs(root.focus_get(), app.compose)
                key("<Shift-Tab>")
                self.assertIsNot(root.focus_get(), app.compose)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "a\nb")
                focus = root.focus_get()
                app.refresh(True)
                pump(lambda: not app.active)
                self.assertIs(root.focus_get(), focus)
                key("<Tab>")
                self.assertIs(root.focus_get(), app.compose)
                key("<Control-Return>")
                pump(lambda: app.chat_id is not None and not app.active and "你" in app.history.get("1.0", "end"))
                thread, = local.request(BASE)["threads"]
                messages = local.request(BASE + "/threads/" + thread["id"])["messages"]
                self.assertEqual([row["text"] for row in messages if row["role"] == "user"], ["a\nb"])
        finally:
            _clear_owned_timers(root)
            if app is not None:
                app._release_native_view()
            root.destroy()
            app = focus = root = None
            gc.collect()
