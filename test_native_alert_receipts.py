"""Prove Tk read receipts against a real loopback service and a delayed GET."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase

from assistant_desktop import AssistantAPI, BASE, ClientError
import test_task_alerts as fixtures
from windows_launcher import InstalledWindow, _clear_owned_timers


class DelayedSnapshot(AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.saved, self.release = Event(), Event()
        self.hold = False
        self.writes = []

    def request(self, path, data=None):
        if path == BASE + "/alerts":
            self.writes.append(data.copy())
        if self.hold and path == BASE and self.saved.is_set():
            raise ClientError("合成列表读取中断")
        receipt = super().request(path, data)
        if path == BASE and self.hold:
            self.saved.set()
            if not self.release.wait(8):
                raise ClientError("合成测试未释放旧列表")
        return receipt


class NativeAlertReceipt(TestCase):
    def test_read_during_stale_get_does_not_resurrect_or_target_its_neighbor(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        app = client = button = frame = box = None

        def pump(check):
            until = monotonic() + 5
            while monotonic() < until:
                root.update()
                if check():
                    return
                sleep(.005)
            self.fail("notification panel did not render its receipt")

        try:
            with TemporaryDirectory() as folder, fixtures.running_service(Path(folder).resolve() / "fixture.sqlite") as port:
                api = fixtures.TaskAlertsTests()
                for _ in range(2):
                    key = api.new_task(port, label="合成同名任务")
                    api.upload(port, key)
                    api.outcome(port, key, "complete")
                client = DelayedSnapshot(port)
                app = InstalledWindow(root, client)
                pump(lambda: not app.active and app.selected_record("alerts") is not None)
                frame, box = app.panels["alerts"][0], app.panels["alerts"][2]
                app.tabs.select(frame)
                root.update()
                button, = [b for child in frame.winfo_children() for b in child.winfo_children()
                           if b.winfo_class() == "TButton" and b.cget("text") == "标为已读"]
                target = app.selected_record("alerts")["id"]
                client.hold = True
                app.refresh()
                self.assertTrue(client.saved.wait(4))
                button.invoke()
                pump(lambda: "change-alerts" not in app.active)
                client.release.set()
                pump(lambda: not app.active)
                live = api.alerts(port)
                self.assertEqual(len(live), 1)
                self.assertNotEqual(live[0]["id"], target)
                self.assertEqual(app.snapshot["alerts"], live)
                self.assertEqual(box.size(), 1)
                self.assertIsNone(app.selected_record("alerts"))
                button.invoke()  # A rapid repeat must not mark another unread row.
                pump(lambda: not app.active)
                self.assertEqual(client.writes, [{"id": target, "dismiss": True}])
                self.assertEqual(api.alerts(port), live)
                client.hold = False
                app.refresh()
                pump(lambda: not app.active)
                self.assertIsNone(app.selected_record("alerts"))
        finally:
            if client:
                client.release.set()
            _clear_owned_timers(root)
            if app:
                app._release_native_view()
            root.destroy()
            app = root = frame = box = button = None
            gc.collect()
