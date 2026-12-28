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
                # Actual Workbench completion retains its own task notice,
                # never the new ordinary reminder planned/recorded clocks.
                detail=app.panels["alerts"][3].get("1.0","end-1c")
                self.assertNotIn("通知记录：",detail)
                self.assertNotIn("原计划时间",detail)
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
                self.assertEqual(client.writes, [{"id": target, "dismiss": True,
                                                "epoch": app.snapshot["memory_create_epoch"]}])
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

    def test_new_result_after_reopen_keeps_keyboard_on_selected_unread(self):
        import os
        import sys
        from evidence.desktop import test_ordinary_memory_native as native
        if sys.platform != "linux" or not os.getenv("DISPLAY"):
            self.skipTest("private native X11 required")
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        service = fixtures.TaskAlertsTests()
        # Indistinguishable captions; only the alert ID identifies what to mark.
        def complete(port):
            key = service.new_task(port, "同名合成进度", expected=1)
            service.upload(port, key)
            service.outcome(port, key, "complete")
            return key
        with fixtures.running_service(db) as port:
            target = complete(port)
            for _ in range(11):
                complete(port)
            self.assertEqual(len(service.alerts(port)), 12)

        ui = native.OrdinaryMemoryNative()
        stage = 0
        incoming = chosen_by_keyboard = browsing_top = None
        chosen_visible = browsed_without_jump = None

        def driver(app):
            nonlocal stage, incoming, chosen_by_keyboard, chosen_visible, browsing_top, browsed_without_jump
            if not app.snapshot or app.active:
                return False
            frame, _, box, _ = app.panels["alerts"]
            row = lambda: app.selected_record("alerts")["task_id"]
            if stage == 0:
                app.tabs.select(frame)
            elif stage == 1:
                idx, = [i for i, r in enumerate(app.snapshot["alerts"]) if r["task_id"] == target]
                self.assertGreater(idx, 7)
                box.see(idx)
                app.root.update_idletasks()
                _, y, _, h = box.bbox(idx)
                box.focus_force()
                box.event_generate("<ButtonPress-1>", x=6, y=y+h//2)
                box.event_generate("<ButtonRelease-1>", x=6, y=y+h//2)
                self.assertEqual(row(), target)
                self.assertEqual(box.index("active"), idx)
                incoming = complete(app.api.port)
                app.refresh()
            elif stage == 2:
                self.assertEqual(len(app.snapshot["alerts"]), 13)
                self.assertEqual(row(), target)
                box.event_generate("<KeyPress-space>")
                chosen_by_keyboard = row()
                chosen_visible = bool(box.bbox(box.curselection()[0]))
                # Browsing elsewhere without changing the selection should not
                # snap the viewport back to the selected item on the next poll.
                box.yview(2)
                browsing_top = app.snapshot["alerts"][box.nearest(0)]["id"]
                app.refresh()
            elif stage == 3:
                browsed_without_jump = app.snapshot["alerts"][box.nearest(0)]["id"] == browsing_top
                ui.click(frame, "标为已读")
            else:
                return True
            stage += 1
            return False
        ui.run_app(db, driver)
        with fixtures.running_service(db) as port:
            unread = [r["task_id"] for r in service.alerts(port)]
            self.assertEqual(len(set(unread)), 12)
            self.assertNotIn(target, unread, "a keyboard read action dismissed a different task after refresh")
            self.assertIn(incoming, unread)
        self.assertEqual(chosen_by_keyboard, target)
        self.assertTrue(chosen_visible)
        self.assertTrue(browsed_without_jump)
