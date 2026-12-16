"""Native composer receipt recovery against an isolated offline loopback service."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from uuid import uuid4

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from desktop import ClientError
from test_task_alerts import running_service

PROMPT = "本地合成消息：这一次才是当前操作"
WAIT = "请先核对已存消息或待继续回复，不要重复发送。"
SAVED = "已核对：这条消息已经保存，无需重发。"


class ReceiptFaultAPI(AssistantAPI):
    """Faults only the client response; the genuine success uses stock HTTP."""

    def __init__(self, port, conversation, mode):
        super().__init__(port)
        self.turns = thread_path(conversation) + "/turns"
        self.conversation, self.mode = conversation, mode
        self.writes, self.lookups = [], []
        self.hold, self.release = Event(), Event()

    def stranger(self, payload):
        user = {"id": "f" * 32, "thread_id": self.conversation,
                "role": "user", "text": payload["text"]}
        return {"turn": {"id": str(uuid4()), "thread_id": self.conversation,
                         "state": "complete", "user_message": user}, "messages": [user]}

    def chat_post(self, path, payload):
        if path != self.turns:
            raise AssertionError("test observed a chat write outside the selected thread")
        self.writes.append(dict(payload))
        if self.mode == "wrong-post":
            return self.stranger(payload)
        if self.mode in ("committed", "changed-draft"):
            super().chat_post(path, payload)
        raise ClientError("合成测试丢失回复。")

    def request(self, path, data=None, **options):
        if path.startswith(self.turns + "/") and data is None:
            self.lookups.append(path)
            if self.mode == "wrong-status":
                return self.stranger(self.writes[0])
            if self.mode == "changed-draft":
                self.hold.set()
                if not self.release.wait(5):
                    raise AssertionError("test never released the held receipt")
        return super().request(path, data, **options)


@unittest.skipUnless(sys.platform in ("win32", "darwin") or os.environ.get("DISPLAY"),
                     "native Tk display required")
class NativeTurnReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Never collect a destroyed Tcl interpreter on a service worker.
        was_enabled = gc.isenabled()
        gc.disable()
        if was_enabled:
            cls.addClassCleanup(gc.enable)
        cls.addClassCleanup(gc.collect)

    @staticmethod
    def close_tk(root):
        for token in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(token)
        root.destroy()

    def exercise(self, mode, *, saved=False, edited=False):
        import tkinter as tk
        tmp = self.enterContext(TemporaryDirectory(prefix="native-turn-"))
        port = self.enterContext(running_service(Path(tmp) / "assistant.sqlite"))
        true_api = AssistantAPI(port)
        conversation = true_api.request(BASE + "/threads", {"title": "合成会话"})["id"]
        api = ReceiptFaultAPI(port, conversation, mode)
        root = tk.Tk()
        self.addCleanup(self.close_tk, root)
        self.addCleanup(api.release.set)
        app = AssistantWindow(root, api)
        self.wait_tk(root, lambda: (app.chat_id == conversation and
                                   app.snapshot.get("turn_resume_enabled") is True and not app.active))
        app.compose.insert("1.0", PROMPT)
        app.send_button.invoke()
        if edited:
            self.wait_tk(root, api.hold.is_set)
            self.assertTrue(app.send_button.instate(["!disabled"]))
            app.compose.insert("end-1c", "  ")
            api.release.set()

        def finished():
            return len(api.lookups) == 1 and not app.active
        self.wait_tk(root, finished)
        self.assertEqual(len(api.writes), 1)
        self.assertEqual(api.lookups, [api.turns + "/" + api.writes[0]["id"]])
        self.assertTrue(app.send_button.instate(["!disabled"]))
        messages = true_api.request(thread_path(conversation))["messages"]
        self.assertEqual([m["text"] for m in messages if m["role"] == "user"], [PROMPT] if saved else [])
        history = app.history.get("1.0", "end-1c")
        self.assertEqual(history.count(PROMPT), 1 if saved else 0)
        self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT + "  " if edited else "" if saved else PROMPT)
        self.assertIn(SAVED if saved else WAIT, app.status.get())

    def wait_tk(self, root, ready, seconds=10):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            root.update()
            if ready():
                return
            sleep(.015)
        self.fail("native composer receipt did not settle")

    def test_mismatched_read_cannot_consume_unsaved_text(self):
        self.exercise("wrong-status")

    def test_mismatched_direct_receipt_never_claims_a_save(self):
        self.exercise("wrong-post")

    def test_lost_write_response_recovers_exact_saved_turn_once(self):
        self.exercise("committed", saved=True)

    def test_late_exact_receipt_preserves_the_changed_editor(self):
        self.exercise("changed-draft", saved=True, edited=True)


if __name__ == "__main__":
    unittest.main()
