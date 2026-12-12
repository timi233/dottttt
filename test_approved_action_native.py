"""Native Tk file approval at the real loopback HTTP and filesystem boundary."""
from contextlib import ExitStack
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import assistant_desktop as desktop
from test_task_alerts import running_service


ACTIONS = desktop.BASE + "/actions"
DRAFTS = desktop.BASE + "/drafts"
TITLE = "隔离测试中的同名预览"
OLD = "# 合成旧预览\n旧正文不应在新确认中写入。"
NEW = "# 合成新预览\n只批准这一份完整正文。  \n\t内部空格和制表符保留。"
OTHER = "# 合成其他预览\n它的出现不能改变正在确认的目标。"


class DelayedPreviewAPI(desktop.AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.saved_new = Event()
        self.deliver_new = Event()
        self.decisions = []

    def request(self, path, data=None):
        if path == ACTIONS and data is not None and "approve" in data:
            self.decisions.append(data.copy())
        result = super().request(path, data)
        if path == ACTIONS and data == {"title": TITLE, "text": NEW}:
            self.saved_new.set()
            if not self.deliver_new.wait(6):
                raise AssertionError("synthetic preview reply did not get released")
        return result


class NativeApprovalSelection(TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("a native Tk display is required")
        resources = self.enterContext(ExitStack())
        self._workers = []
        self.app = self.api = None
        self.addCleanup(self._clean_desktop)
        resources.enter_context(patch.object(desktop, "threading", SimpleNamespace(Thread=self._thread)))
        directory = Path(resources.enter_context(TemporaryDirectory(prefix="dot-native-approval-"))).resolve()
        self.db = directory / "fixture.sqlite"
        self.port = resources.enter_context(running_service(self.db))
        self.api = DelayedPreviewAPI(self.port)
        self.local = desktop.AssistantAPI(self.port)
        self.old = self.local.request(ACTIONS, {"title": TITLE, "text": OLD})
        self.local.request(DRAFTS, {"text": NEW})
        self.root.geometry("960x660")
        self.app = desktop.AssistantWindow(self.root, self.api)
        self.pump(lambda: not self.app.active and self.app.selected_record("actions") is not None)

    def _thread(self, *args, **kwargs):
        worker = Thread(*args, **kwargs)
        self._workers.append(worker)
        return worker

    def _clean_desktop(self):
        root, app = self.root, self.app
        if self.api is not None:
            self.api.deliver_new.set()
        try:
            for task in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(task)
            for worker in self._workers:
                worker.join(5)
            self.assertFalse(any(worker.is_alive() for worker in self._workers), "native fixture worker still active")
        finally:
            root.destroy()
            self.root = self.app = root = app = None
            gc.collect()

    def pump(self, check):
        until = monotonic() + 5
        while monotonic() < until:
            self.root.update()
            if check():
                return
            sleep(.005)
        self.fail("expected native preview or receipt was not rendered")

    def panel(self, key):
        frame = self.app.panels[key][0]
        self.app.tabs.select(frame)
        self.root.update()
        return frame

    def button(self, key, name):
        frame = self.app.panels[key][0]
        pairs = [widget for child in frame.winfo_children() for widget in child.winfo_children()
                 if widget.winfo_class() == "TButton" and widget.cget("text") == name]
        widget, = pairs
        return widget

    def records(self):
        return {row["text"]: row for row in self.local.request(desktop.BASE)["actions"]}

    def displayed(self):
        return self.app.panels["actions"][3].get("1.0", "end-1c")

    def start_new_preview(self):
        self.panel("drafts")
        with patch.object(self.app, "prompt_text", return_value=TITLE):
            self.button("drafts", "生成写入预览").invoke()
        self.assertTrue(self.api.saved_new.wait(4), "did not reach the real API before holding the preview response")
        new = self.records()[NEW]
        self.assertNotEqual(new["destination"], self.old["destination"])
        return new

    def test_late_preview_changes_visible_selection_during_confirmation(self):
        new = self.start_new_preview()
        self.panel("actions")
        self.assertIn(OLD, self.displayed())
        self.assertNotIn(NEW, self.displayed())

        def release_in_modal(_title, prompt, *, parent):
            self.assertIs(parent, self.root)
            self.assertIn(self.old["destination"], prompt)
            self.assertNotIn(new["destination"], prompt)
            # An earlier preview finishes while the native confirmation's
            # nested event loop is active. Only emulate the Yes response; all
            # list/detail changes are the real desktop/HTTP callbacks.
            self.api.deliver_new.set()
            self.pump(lambda: new["destination"] in self.displayed() and NEW in self.displayed())
            self.assertNotIn(OLD, self.displayed())
            return True

        with patch("tkinter.messagebox.askyesno", side_effect=release_in_modal) as confirmation:
            self.button("actions", "批准并写入 / 重试").invoke()
        confirmation.assert_called_once()
        self.pump(lambda: not self.app.active)
        result = self.records()
        exports = self.db.parent / (self.db.name + ".artifacts")
        self.assertEqual((len(self.api.decisions), result[OLD]["state"], result[NEW]["state"],
                          Path(self.old["destination"]).exists(), exports.exists()),
                         (0, "pending", "pending", False, False),
                         "a modal approved a no-longer-visible preview")
        self.assertIn("文件预览已变更，未提交决定", self.app.status.get())

        def reorder_without_selection_change(_title, prompt, **_options):
            self.assertIn(new["destination"], prompt)
            self.local.request(ACTIONS, {"title": TITLE, "text": OTHER})
            self.app.refresh()
            self.pump(lambda: len(self.app.snapshot.get("actions", [])) == 3 and not self.app.active)
            self.assertIn(new["destination"], self.displayed())
            self.assertIn(NEW, self.displayed())
            return True

        with patch("tkinter.messagebox.askyesno", side_effect=reorder_without_selection_change):
            self.button("actions", "批准并写入 / 重试").invoke()
        self.pump(lambda: self.records()[NEW]["state"] == "written" and not self.app.active)
        self.assertEqual(self.api.decisions, [{"id": new["id"], "binding": new["binding"], "approve": True}])
        self.assertEqual({name: item["state"] for name, item in self.records().items()},
                         {OLD: "pending", NEW: "written", OTHER: "pending"})
        artifact = Path(new["destination"])
        self.assertEqual(set(exports.iterdir()), {artifact})
        self.assertEqual(artifact.read_bytes(), NEW.encode("utf-8"))
