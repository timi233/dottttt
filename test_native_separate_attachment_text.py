"""Actual Tk and offline loopback checks for a separate text turn during attachment recovery."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from desktop import ClientError
from test_native_chat_attachments import RecordingAPI
from test_task_alerts import running_service
from windows_launcher import InstalledWindow, _clear_owned_timers


class Wire(RecordingAPI):
    def __init__(self, port):
        super().__init__(port)
        self.text_writes = []
        self.lose_text = None
        self.miss_text_receipt = False
        self.lookups = []
        self.hold_text = False
        self.text_committed, self.release_text = Event(), Event()

    def chat_post(self, path, payload):
        self.text_writes.append((path, dict(payload)))
        loss, self.lose_text = self.lose_text, None
        if loss == "before":
            raise ClientError("合成文字请求未到达。")
        doc = super().chat_post(path, payload)
        if self.hold_text:
            self.text_committed.set()
            if not self.release_text.wait(5):
                raise AssertionError("fixture held text response too long")
        if loss == "after":
            raise ClientError("合成文字回执丢失。")
        return doc

    def request(self, path, data=None, **options):
        if "/turns/" in path and data is None:
            self.lookups.append(path)
            if self.miss_text_receipt:
                raise ClientError("合成核对中断。")
        return super().request(path, data, **options)


class SeparateAttachmentTextTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Never collect destroyed Tcl objects on an HTTP worker.
        was_enabled = gc.isenabled()
        gc.disable()
        if was_enabled:
            cls.addClassCleanup(gc.enable)
        cls.addClassCleanup(gc.collect)

    def setUp(self):
        import tkinter as tk
        directory = Path(self.enterContext(TemporaryDirectory(prefix="native-separate-text-")))
        self.port = self.enterContext(running_service(directory / "isolated.sqlite"))
        self.control, self.api = AssistantAPI(self.port), Wire(self.port)
        self.other, self.owner = (self.control.request(BASE + "/threads", {"title": "同名会话"})["id"]
                                  for _ in range(2))
        originals = []
        for number in range(3):
            folder = directory / str(number)
            folder.mkdir()
            path = folder / "same.txt"
            path.write_text(f"负责人：合成 {number} 号\n", encoding="utf-8")
            originals.append(str(path))
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native display required")
        self.app = InstalledWindow(self.root, self.api)
        self.root.geometry("700x500")
        self.addCleanup(self.close)
        self.pump(lambda: self.app.chat_id == self.owner and not self.app.active)
        self.original_text = "每份附件的负责人是谁？  "
        self.app.compose.insert("1.0", self.original_text)
        with patch("tkinter.filedialog.askopenfilenames", return_value=originals):
            self.app.attach_button.invoke()
        self.pump(lambda: "attach-read" not in self.app.active)
        self.assertTrue(self.app.chat_only_button.instate(["disabled"]))
        self.api.lose_file = "1"
        self.app.send_button.invoke()
        self.assertTrue(self.app.chat_only_button.instate(["disabled"]))
        self.pump(lambda: "send" not in self.app.active and self.owner in self.app.attachment_pending)
        self.batch = self.app.attachment_pending[self.owner]
        self.task, = self.batch[1]
        self.draft = self.app.attachment_drafts[self.owner]
        self.original_task = self.control.task(self.task)
        self.original_writes = self.api.writes[:]
        self.assertEqual(self.original_task["ready"], 2)

    def close(self):
        self.api.release_text.set()
        _clear_owned_timers(self.root)
        self.app._release_native_view()
        self.root.destroy()
        self.app = self.root = None
        gc.collect()

    def pump(self, predicate):
        from time import monotonic, sleep
        deadline = monotonic() + 7
        while monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("native isolated window did not reach the required stage")

    def dialog(self, *, text=None, button="发送文字", check=None, enter=False, button_key=None):
        import tkinter as tk
        from tkinter import ttk
        from time import monotonic
        result = []
        deadline = monotonic() + 7

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        def press_focused_button(window, target):
            # Tk on Win32 translates native Return from VK_RETURN and the
            # extended-key bit. event_generate with the keypad keysym may
            # not generate the intended native keycode there. Deliver one
            # targeted, synthetic native message pair to this test widget;
            # never use global input, fall back, or invoke the button.
            observed = []
            witness = f"SeparateTextKeyWitness:{target}"
            target.bindtags((witness,) + target.bindtags())
            target.bind_class(witness, "<KeyPress>", lambda event: observed.append(
                (event.keysym, event.keycode, event.widget is target)))
            try:
                if window.tk.call("tk", "windowingsystem") == "win32":
                    import ctypes
                    from ctypes import wintypes
                    import os
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
                    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
                    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                    user32.PostMessageW.restype = wintypes.BOOL
                    hwnd = target.winfo_id()
                    pid = wintypes.DWORD()
                    self.assertTrue(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
                    self.assertEqual(pid.value, os.getpid())
                    self.assertIs(window.focus_get(), target)
                    # VK_RETURN, scan code 0x1c, and bit 24 for keypad Enter.
                    key_bits = 1 | (0x1c << 16) | ((button_key == "KP_Enter") << 24)
                    self.assertTrue(user32.PostMessageW(hwnd, 0x0100, 0x0d, key_bits))
                    self.assertTrue(user32.PostMessageW(hwnd, 0x0101, 0x0d, key_bits | (3 << 30)))
                    # Unlike event_generate's synchronous delivery, queued
                    # native messages must be processed by the Tk event loop.
                    while window.winfo_exists() and monotonic() < deadline:
                        self.root.update()
                        if window.winfo_exists():
                            from time import sleep
                            sleep(.01)
                    self.assertLessEqual(monotonic(), deadline, "native key delivery exceeded original dialog deadline")
                    self.assertEqual(len(observed), 1, f"native {button_key} delivery: {observed!r}")
                    # Some Win32 Tk releases canonicalize keypad Enter to
                    # Return. Both are deliberately handled by the product.
                    self.assertIn(observed[0][0], {"Return", "KP_Enter"} if button_key == "KP_Enter" else {"Return"})
                else:
                    target.event_generate("<KeyPress-" + button_key + ">")
                    self.assertEqual(len(observed), 1, f"synthetic {button_key} delivery: {observed!r}")
                    self.assertEqual(observed[0][0], button_key)
                self.assertTrue(observed[0][2], f"wrong key dispatch widget: {observed!r}")
                self.assertFalse(window.winfo_exists(), f"{button_key} on {button} left the dialog open; {observed!r}")
            finally:
                self.root.unbind_class(witness, "<KeyPress>")

        def operate():
            windows = [child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel)]
            # The timer can run inside Dialog's wait_visibility, before the
            # editor is mapped. Synthetic X11 key events then silently vanish
            # even after focus_force; a user could not yet type in that window.
            if len(windows) == 1:
                window, = windows
                widgets = list(descendants(window))
                editors = [widget for widget in widgets if isinstance(widget, tk.Text)]
                if (len(editors) == 1 and window.winfo_viewable()
                        and editors[0].winfo_viewable() and window.grab_current() is window):
                    editor, = editors
                else:
                    editor = None
            else:
                editor = None
            remaining = deadline - monotonic()
            if editor is None or remaining <= 0:
                if remaining > 0:
                    self.root.after(min(10, max(1, int(remaining * 1000))), operate)
                    return
                result.append(AssertionError("separate text dialog did not become viewable and modal"))
                for pending in windows:
                    pending.destroy()
                return
            try:
                if text is not None:
                    editor.insert("1.0", text)
                if enter or check:
                    editor.focus_force()
                    window.update()
                    self.assertIs(window.focus_get(), editor)
                if enter:
                    editor.event_generate("<Return>")
                    self.assertIn("\n", editor.get("1.0", "end-1c"))
                    self.assertEqual(self.api.text_writes, [])
                if check:
                    check(editor)
                target, = [widget for widget in widgets if isinstance(widget, ttk.Button) and widget["text"] == button]
                if button_key:
                    target.focus_force()
                    window.update()
                    self.assertIs(window.focus_get(), target)
                    press_focused_button(window, target)
                else:
                    target.invoke()
                result.append(True)
            except Exception as exc:
                result.append(exc)
                if window.winfo_exists():
                    window.destroy()

        self.root.after(80, operate)
        self.app.chat_only_button.invoke()
        self.assertEqual(result, [True])

    def batch_untouched(self):
        self.assertIs(self.app.attachment_pending[self.owner], self.batch)
        self.assertIs(self.app.attachment_drafts[self.owner], self.draft)
        self.assertEqual(self.control.task(self.task), self.original_task)
        self.assertEqual(self.control.request(thread_path(self.other) + "/task-links")["tasks"], [])
        self.assertEqual(self.api.writes, self.original_writes)

    def texts(self, thread):
        return [row["text"] for row in self.control.request(thread_path(thread))["messages"] if row["role"] == "user"]

    def test_native_multiline_cancel_same_text_preserves_draft_and_resumes_only_missing(self):
        self.assertEqual(self.app.chat_only_button["text"], "另发文字…")
        self.dialog(text="取消草稿", button="取消")
        self.assertFalse(self.api.text_writes)
        self.dialog(text=self.original_text, enter=True)
        self.pump(lambda: "send" not in self.app.active)
        self.assertEqual(self.texts(self.owner), [self.original_text.strip()])
        self.assertEqual(self.texts(self.other), [])
        self.assertEqual(len(self.api.text_writes), 1)
        self.assertEqual(self.api.text_writes[0][0], thread_path(self.owner) + "/turns")
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), self.original_text)
        self.assertEqual(str(self.app.compose["state"]), "disabled")
        self.assertEqual(self.app.send_button["text"], "重试同一任务")
        self.batch_untouched()
        self.app.send_button.invoke()
        self.pump(lambda: "send" not in self.app.active)
        uploads = self.api.writes[len(self.original_writes):]
        self.assertEqual([(path, data["event_id"]) for path, data, _ in uploads],
                         [(f"/api/tasks/{self.task}/files", self.batch[0].request_id + ":2")])
        self.assertEqual(len(self.control.tasks()), 1)
        self.assertEqual(self.control.task(self.task)["ready"], 3)
        self.assertEqual(self.texts(self.owner), [self.original_text.strip()])

    def test_keyboard_actions_respect_focused_button_during_attachment_recovery(self):
        for key in ("Return", "KP_Enter"):
            self.dialog(text="取消独立文字", button="取消", button_key=key)
            self.assertEqual(self.api.text_writes, [])
            self.assertEqual(self.texts(self.owner), [])
            self.batch_untouched()
        expected = "只发送这个新安排。"
        self.dialog(text=expected, button_key="KP_Enter")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.texts(self.owner), [expected])
        self.assertEqual(self.texts(self.other), [])
        self.assertEqual(len(self.api.text_writes), 1)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), self.original_text)
        self.batch_untouched()

    def test_x11_replacing_selection_sends_only_corrected_independent_text(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("X11 native Text selection semantics")
        old = "先到旧会议室"
        revised = "新地点：二楼。\n改到 14:30"
        initial = "计划：" + old + "。"
        expected = "计划：" + revised + "。"

        def replace(editor):
            editor.focus_force()
            editor.tag_add("sel", "1.3", "1.3+%dc" % len(old))
            editor.mark_set("insert", "sel.last")
            editor.clipboard_clear()
            editor.clipboard_append(revised)
            editor.event_generate("<Control-v>")
            self.assertEqual(editor.get("1.0", "end-1c"), expected)
            self.assertEqual(self.api.text_writes, [])

        self.dialog(text=initial, check=replace)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.texts(self.owner), [expected])
        self.assertEqual(self.texts(self.other), [])
        self.assertEqual(len(self.api.text_writes), 1)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), self.original_text)
        self.batch_untouched()

    def test_x11_select_all_paste_undo_then_cancel_never_sends(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("X11 native Text selection semantics")
        initial = "不是这条。\n也不是这一行。"
        revised = "改为新计划。\n第二行。"

        def revise(editor):
            editor.focus_force()
            editor.event_generate("<Control-a>")
            self.assertEqual(editor.get("sel.first", "sel.last"), initial)
            editor.clipboard_clear()
            editor.clipboard_append(revised)
            editor.event_generate("<Control-v>")
            self.assertEqual(editor.get("1.0", "end-1c"), revised)
            editor.edit_undo()
            self.assertEqual(editor.get("1.0", "end-1c"), initial)
            editor.edit_redo()
            self.assertEqual(editor.get("1.0", "end-1c"), revised)

        self.dialog(text=initial, check=revise, button="取消")
        self.assertFalse(self.api.text_writes)
        self.assertEqual(self.texts(self.owner), [])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), self.original_text)
        self.batch_untouched()

    def test_lost_receipt_does_not_clear_same_attachment_text_or_post_again(self):
        self.api.lose_text = "after"
        self.api.miss_text_receipt = True
        self.dialog(text=self.original_text)
        self.pump(lambda: len(self.api.lookups) == 1 and not self.app.active)
        self.assertEqual(self.app.chat_only_button["text"], "重试独立文字…")
        self.assertEqual(len(self.api.text_writes), 1)
        self.api.miss_text_receipt = False
        self.app.turn_receipt_button.invoke()
        self.pump(lambda: len(self.api.lookups) == 2 and not self.app.active)
        self.assertEqual(self.api.lookups, [thread_path(self.owner) + "/turns/" + self.api.text_writes[0][1]["id"]] * 2)
        self.assertEqual(self.app.chat_only_button["text"], "另发文字…")
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), self.original_text)
        self.assertEqual(self.texts(self.owner), [self.original_text.strip()])
        self.assertEqual(len(self.api.text_writes), 1)
        self.batch_untouched()

    def test_same_operation_explicit_retry_and_held_reply_never_touch_another_draft(self):
        self.api.lose_text = "before"
        self.dialog(text="另发一句")
        self.pump(lambda: len(self.api.lookups) == 1 and not self.app.active)
        self.assertEqual(self.texts(self.owner), [])
        self.api.hold_text = True
        self.dialog(button="重试同一条文字", check=lambda editor: self.assertEqual(str(editor["state"]), "disabled"))
        self.pump(self.api.text_committed.is_set)
        self.app.activate(self.other)
        self.app.compose.insert("1.0", "同名的另外一个会话草稿")
        self.api.release_text.set()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.api.text_writes, [self.api.text_writes[0]] * 2)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "同名的另外一个会话草稿")
        self.assertNotIn("另发一句", self.app.history.get("1.0", "end-1c"))
        self.assertNotIn(self.owner, self.app.unacknowledged_turns)
        self.assertEqual(self.texts(self.other), [])
        self.assertEqual(self.texts(self.owner), ["另发一句"])
        self.batch_untouched()

    def test_a_b_a_after_open_never_sends_to_a_stale_dialog(self):
        def move(_):
            self.app.activate(self.other)
            self.app.activate(self.owner)

        self.dialog(text="已过期的独立提示", check=move)
        self.assertFalse(self.api.text_writes)
        self.assertEqual(self.texts(self.owner), [])
        self.batch_untouched()

    def test_reopened_client_uses_recovery_context_without_consuming_main_draft(self):
        import tkinter as tk
        self.close()
        self.root = tk.Tk()
        self.app = InstalledWindow(self.root, self.api)
        self.pump(lambda: self.app.chat_id == self.owner and
                  bool(self.app.attachment_resume_rows.get(self.owner)) and not self.app.active)
        self.assertNotIn(self.owner, self.app.attachment_pending)
        self.assertNotIn(self.owner, self.app.attachment_drafts)
        self.assertEqual(self.app.chat_only_button["text"], "另发文字…")
        updated = "独立文字恰好与主草稿相同"
        self.app.compose.insert("1.0", updated)
        self.api.lose_text = "after"
        self.dialog(text=updated)
        self.pump(lambda: len(self.api.lookups) == 1 and not self.app.active)
        self.assertEqual(self.texts(self.owner), [updated])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), updated)
        self.assertEqual(len(self.api.text_writes), 1)
        self.assertEqual(self.control.task(self.task), self.original_task)
        self.assertEqual(self.api.writes, self.original_writes)

    def test_old_service_cannot_use_untracked_send_for_attachment_escape(self):
        self.app.snapshot["turn_resume_enabled"] = False
        self.app.update_controls()
        self.assertTrue(self.app.chat_only_button.instate(["disabled"]))
        self.app.send_separate_attachment_message()
        self.assertFalse(self.api.text_writes)
        self.batch_untouched()
