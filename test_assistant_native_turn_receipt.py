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
        if self.mode in ("committed", "changed-draft", "manual"):
            super().chat_post(path, payload)
        raise ClientError("合成测试丢失回复。")

    def request(self, path, data=None, **options):
        if path.startswith(self.turns + "/") and data is None:
            self.lookups.append(path)
            if self.mode == "wrong-status":
                return self.stranger(self.writes[0])
            if self.mode == "manual" and len(self.lookups) == 1:
                raise ClientError("合成测试自动核对中断。")
            if self.mode == "changed-draft" or (self.mode == "manual" and len(self.lookups) == 2):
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

    def manual_check(self, *, switch=False, edit=False):
        import tkinter as tk
        tmp = self.enterContext(TemporaryDirectory(prefix="native-turn-manual-"))
        port = self.enterContext(running_service(Path(tmp) / "assistant.sqlite"))
        client = AssistantAPI(port)
        other, thread = [client.request(BASE + "/threads", {"title": title})["id"]
                         for title in ("另一合成会话", "原本的合成会话")]
        api = ReceiptFaultAPI(port, thread, "manual")
        root = tk.Tk()
        self.addCleanup(self.close_tk, root)
        self.addCleanup(api.release.set)
        app = AssistantWindow(root, api)
        self.wait_tk(root, lambda: app.snapshot.get("turn_resume_enabled") is True and not app.active)
        app.activate(thread)
        self.wait_tk(root, lambda: not app.active)
        button = app.turn_receipt_button
        self.assertFalse(button.winfo_ismapped())
        app.compose.insert("1.0", PROMPT)
        app.send_button.invoke()
        self.wait_tk(root, lambda: len(api.lookups) == 1 and not app.active)
        self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT)
        self.assertIn(WAIT, app.status.get())
        self.assertTrue(button.winfo_ismapped())
        self.assertEqual(button.cget("text"), "核对上一条消息是否已保存")
        button.invoke()
        self.wait_tk(root, api.hold.is_set)
        self.assertIn("不会重新发送", app.status.get())
        self.assertTrue(button.instate(["disabled"]))
        app.check_turn_receipt()
        self.assertTrue(app.send_button.instate(["!disabled"]))
        if edit:
            app.compose.insert("end-1c", "  ")
        if switch:
            app.activate(other)
            self.wait_tk(root, lambda: not button.winfo_ismapped())
            self.assertEqual(app.compose.get("1.0", "end-1c"), "")
            app.compose.insert("1.0", "另一会话草稿")
            app.activate(thread)
            self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT)
        api.release.set()
        self.wait_tk(root, lambda: not app.active)
        if switch:
            self.assertTrue(button.winfo_ismapped())
            self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT)
            self.assertNotIn(SAVED, app.status.get())
            self.assertEqual(app.typed[other], "另一会话草稿")
            button.invoke()
            self.wait_tk(root, lambda: len(api.lookups) == 3 and not app.active)
        self.assertFalse(button.winfo_ismapped())
        self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT + "  " if edit else "")
        self.assertIn(SAVED, app.status.get())
        self.assertEqual(app.history.get("1.0", "end-1c").count(PROMPT), 1)
        self.assertEqual(len(api.writes), 1)
        self.assertEqual(api.lookups, [api.turns + "/" + api.writes[0]["id"]] * (3 if switch else 2))
        messages = client.request(thread_path(thread))["messages"]
        self.assertEqual([row["text"] for row in messages if row["role"] == "user"], [PROMPT])
        self.assertEqual(client.request(thread_path(other))["messages"], [])

    def test_manual_receipt_read_can_clear_unchanged_unsent_draft(self):
        self.manual_check()

    def test_manual_receipt_read_does_not_erase_edited_draft(self):
        self.manual_check(edit=True)

    def test_manual_receipt_read_does_not_apply_across_thread_switch_and_return(self):
        self.manual_check(switch=True)

    def test_explicit_retry_is_still_scoped_after_sending_in_another_conversation(self):
        import tkinter as tk

        tmp = self.enterContext(TemporaryDirectory(prefix="native-turn-switch-"))
        port = self.enterContext(running_service(Path(tmp) / "assistant.sqlite"))
        client = AssistantAPI(port)
        original, second = [client.request(BASE + "/threads", {"title": title})["id"]
                            for title in ("原本的合成会话", "另一个合成会话")]
        other_text = "另一会话的合成消息"
        attempts, checks = [], []
        path = thread_path(original) + "/turns"

        class LoseFirstReceipt(AssistantAPI):
            def chat_post(self, target, packet):
                if target != path:
                    return super().chat_post(target, packet)
                attempts.append(dict(packet))
                received = super().chat_post(target, packet)
                if len(attempts) == 1:
                    raise ClientError("合成测试丢失回复。")
                return received

            def request(self, target, data=None, **options):
                if target.startswith(path + "/") and data is None:
                    checks.append(target)
                    raise ClientError("合成测试暂时无法核对。")
                return super().request(target, data, **options)

        root = tk.Tk()
        self.addCleanup(self.close_tk, root)
        app = AssistantWindow(root, LoseFirstReceipt(port))
        self.wait_tk(root, lambda: app.snapshot.get("turn_resume_enabled") is True and not app.active)

        app.activate(original)
        self.wait_tk(root, lambda: not app.active)
        app.compose.insert("1.0", PROMPT)
        app.send_button.invoke()
        self.wait_tk(root, lambda: len(checks) == 1 and not app.active)
        self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT)

        app.activate(second)
        self.wait_tk(root, lambda: not app.active)
        self.assertEqual(app.compose.get("1.0", "end-1c"), "")
        app.compose.insert("1.0", other_text)
        app.send_button.invoke()
        self.wait_tk(root, lambda: not app.active and not app.compose.get("1.0", "end-1c"))

        app.activate(original)
        self.wait_tk(root, lambda: not app.active)
        self.assertEqual(app.compose.get("1.0", "end-1c"), PROMPT)
        app.send_button.invoke()
        self.wait_tk(root, lambda: len(attempts) == 2 and not app.active)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(checks, [path + "/" + attempts[0]["id"]])
        for identifier, want in ((original, PROMPT), (second, other_text)):
            self.assertEqual([row["text"] for row in client.request(thread_path(identifier))["messages"]
                              if row["role"] == "user"], [want])


if __name__ == "__main__":
    unittest.main()
