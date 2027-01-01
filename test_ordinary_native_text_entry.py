"""Actual Tk controls/private review with an inert owner double and a real offline chat."""
from dataclasses import dataclass
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from time import monotonic, sleep
import unittest
from uuid import uuid4

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from ordinary_native_text_entry import NativeTextEntry, _TITLE
from test_task_alerts import running_service

ASK = "请比较海棠和紫藤的花期。"


@dataclass(frozen=True)
class Offer:
    thread_id: str
    selection_epoch: int
    text: str
    model: str
    port: int
    operation: str


class Owner:
    def __init__(self):
        self.prepared = []
        self.approved = []
        self.writes = []
        self.live = None
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()

    def prepare(self, *args):
        self.live = Offer(*args, str(uuid4()))
        self.prepared.append(self.live)
        return self.live

    def approve(self, offer):
        if self.live is not offer:
            return False
        self.approved.append(offer)
        return True

    def run(self, offer):
        from types import SimpleNamespace
        self.entered.set()
        self.release.wait(3)
        if self.live is not offer:
            return SimpleNamespace(operation=offer.operation, state="not_authorized")
        self.writes.append(offer)
        return SimpleNamespace(operation=offer.operation, state="unknown")

    def invalidate(self):
        self.live = None

    def close(self):
        self.invalidate()


@unittest.skipUnless(os.environ.get("DISPLAY"), "isolated native Linux display required")
class NativeTextUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        enabled = gc.isenabled()
        gc.disable()
        if enabled:
            cls.addClassCleanup(gc.enable)
        cls.addClassCleanup(gc.collect)

    def wait(self, predicate):
        end = monotonic() + 4
        while monotonic() < end:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("private UI did not settle")

    def setUp(self):
        import tkinter as tk
        tmp = self.enterContext(TemporaryDirectory(prefix="private-text-ui-"))
        self.db = Path(tmp) / "synthetic.sqlite"
        port = self.enterContext(running_service(self.db))
        api = AssistantAPI(port)
        self.thread, self.other = [api.request(BASE + "/threads", {"title": n})["id"] for n in ("A", "B")]
        self.root = tk.Tk()
        self.app = AssistantWindow(self.root, api)
        self.addCleanup(self.tear_ui)
        self.wait(lambda: self.app.snapshot.get("turn_resume_enabled") is True and not self.app.active)
        self.app.activate(self.thread)
        self.wait(lambda: not self.app.active)
        self.owner = Owner()
        self.entry = NativeTextEntry(self.app, self.owner)
        self.app.compose.insert("1.0", ASK)
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        self.failures = []
        self.root.report_callback_exception = lambda _t, exc, _tb: self.failures.append(exc)

    def tear_ui(self):
        self.owner.release.set()
        if not self.entry.closed:
            self.entry.close()
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        self.root.destroy()
        self.assertEqual(self.failures, [])

    def intact(self):
        self.assertEqual(self.owner.writes, [])
        self.assertEqual(self.app.api.request(thread_path(self.thread))["messages"], [])

    def click(self, name):
        def find(w):
            if w.winfo_class() == "TButton" and w.cget("text") == name:
                return w
            return next((b for c in w.winfo_children() if (b := find(c)) is not None), None)
        button = find(self.entry.dialog)
        self.assertIsNotNone(button, name)
        button.invoke()

    def open_review(self):
        e = self.entry
        e.button.invoke()
        self.assertIsNotNone(e.dialog)
        e.model_var.set("unit-synthetic")
        e.port_var.set("23451")
        self.click("核对本条发送…")
        self.assertEqual(e.offer.text, ASK)
        self.assertEqual(self.owner.writes, [])
        return e.offer

    def test_pasted_body_can_correct_only_invalid_part_before_preview(self):
        prefs = self.profile_window()
        port = 23998 if self.app.api.port != 23998 else 23999
        prefs.save("remembered", port, checked=prefs.load(), confirmed=True)
        self.root.focus_force()  # Isolated X11 has no window manager.
        body = self.app.compose
        for before, bad, after, cue in (
                ("请核对𠮷城。\n标点𠮷", "\u200b", "保留。", "隐藏"),
                ("𠮷" * 7995 + "\n末尾正常", "𠮷余", "", "超出 2")):
            with self.subTest(cue=cue):
                body.delete("1.0", "end")
                body.insert("1.0", before + bad + after)
                self.root.update()
                self.assertTrue(self.entry.button.instate(["!disabled"]),
                                "invalid paste leaves a disabled model button with no way to locate the error")
                self.entry.button.focus_force()
                self.root.update()
                self.entry.button.event_generate("<space>")
                self.root.update()
                self.assertIsNone(self.entry.dialog)
                self.assertIn(cue, self.app.status.get())
                self.assertIs(self.root.focus_get(), body)
                self.assertEqual(body.get("sel.first", "sel.last"), bad)
                self.assertEqual(body.get("1.0", "end-1c"), before + bad + after)
                self.assertEqual(self.owner.writes, [])
                self.assertEqual(self.owner.approved, [])
                # Correct only the selected range using a real key event.
                body.event_generate("<BackSpace>")
                self.root.update()
                self.assertEqual(body.get("1.0", "end-1c"), before + after)
                self.assertEqual(self.entry.button.cget("text"), _TITLE)
                self.entry.button.invoke()
                self.root.update()
                self.assertEqual(self.entry.model_var.get(), "remembered")
                self.click("核对本条发送…")
                self.assertEqual(self.entry.offer.text, before + after)
                self.click("取消")
                self.intact()
                self.assertEqual(prefs.load().selection.name, "remembered")

    def test_keyboard_corrects_temporary_target_without_saving_or_sending(self):
        prefs = self.profile_window()
        body = "临时核对\n原稿保持不变  "
        self.app.compose.delete("1.0", "end")
        self.app.compose.insert("1.0", body)
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        e = self.entry
        e.button.invoke()
        e.model_var.set("not/a/model")
        e.port_var.set(str(self.app.api.port))
        review, = (w for row in e._frame.winfo_children() for w in row.winfo_children()
                   if w.winfo_class() == "TButton" and w.cget("text") == "核对本条发送…")

        def press_review():
            review.focus_force()  # Xorg has no window manager.
            self.root.update()
            review.event_generate("<space>")
            self.root.update()

        for field, other, unchanged, cue, replacement in (
                (e._model_edit, e._port_edit, str(self.app.api.port), "更正模型名", "local"),
                (e._port_edit, e._model_edit, "local", "端口", "23451" if self.app.api.port != 23451 else "23452")):
            press_review()
            self.assertIs(self.root.focus_get(), field)
            self.assertIn(cue, e.hint.cget("text"))
            self.assertEqual((field.index("sel.first"), field.index("sel.last")),
                             (0, field.index("end")))
            self.assertEqual(other.get(), unchanged)
            self.assertEqual(self.owner.prepared, [])
            for key in replacement:
                field.event_generate("<KeyPress-" + key + ">")
                field.event_generate("<KeyRelease-" + key + ">")
            self.root.update()
            self.assertEqual(field.get(), replacement)

        press_review()
        self.assertEqual(len(self.owner.prepared), 1)
        self.assertEqual(e.offer.text, body)
        self.click("取消")
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), body)
        self.assertEqual(prefs.load().status, "missing")
        self.assertEqual(self.owner.approved, [])
        self.intact()

    def test_long_preflight_reads_from_visible_first_character_without_sending(self):
        from tkinter.scrolledtext import ScrolledText
        body = "甲：请核对这份草稿。\n" + "\n".join(f"第 {n} 段：单次文字预览。" for n in range(1, 65)) + "\n末尾保留  "
        self.app.compose.delete("1.0", "end")
        self.app.compose.insert("1.0", body)
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        self.entry.button.invoke()
        self.entry.model_var.set("review-only")
        self.entry.port_var.set("23451")
        self.click("核对本条发送…")
        self.assertEqual(self.entry.offer.text, body)
        reader, = (w for w in self.entry._frame.winfo_children()
                   for w in w.winfo_children() if isinstance(w, ScrolledText))
        reader.focus_force()  # Isolated X11 has no desktop window manager.
        self.root.update()
        self.assertTrue(reader.index("@0,0").startswith("1."))
        self.assertIsNone(reader.dlineinfo("end-1c"))
        self.assertEqual(reader.get("1.0", "end-1c"), body)
        reader.event_generate("<Shift-Right>")
        self.root.update()
        self.assertEqual(tuple(map(str, reader.tag_ranges("sel"))), ("1.0", "1.1"))
        self.assertIsNotNone(reader.dlineinfo("1.0"))
        reader.event_generate("<<Copy>>")
        self.root.update()
        self.assertEqual(self.root.clipboard_get(), "甲")
        reader.event_generate("<Escape>")
        self.root.update()
        self.assertIsNone(self.entry.dialog)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), body)
        self.assertEqual(self.owner.approved, [])
        self.intact()

    def test_cancel_both_pages_empty_no_saved_message_no_send(self):
        for stage in ("before", "after"):
            if stage == "after":
                self.open_review()
            else:
                self.entry.button.invoke()
                self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("", ""))
            self.click("取消")
            self.assertIsNone(self.entry.dialog)
            self.assertEqual(self.app.compose.get("1.0", "end-1c"), ASK)
            self.assertEqual(self.owner.approved, [])
            self.intact()

    def test_edit_then_undo_change_target_thread_return_closes_stale_review(self):
        for action in ("edit-undo", "target", "switch-back", "destroy-dialog"):
            self.wait(lambda: self.entry.button.instate(["!disabled"]))
            self.open_review()
            if action == "edit-undo":
                self.app.compose.insert("end-1c", "Z")
                self.app.compose.delete("end-2c", "end-1c")
            elif action == "target":
                self.entry.port_var.set("23452")
            elif action == "destroy-dialog":
                self.entry.dialog.destroy()
            else:
                self.app.activate(self.other)
                self.app.activate(self.thread)
            self.wait(lambda: self.entry.dialog is None and not self.app.active)
            self.entry._confirm()  # retired callback is inert
            self.assertEqual(self.owner.approved, [])
            self.intact()

    def test_unknown_reads_exact_id_no_second_write_or_other_thread_status(self):
        offer = self.open_review()
        self.click("仅发送这一条")
        self.wait(lambda: self.entry.button.cget("text") == "核对本条状态" and not self.app.active)
        self.assertEqual(self.owner.writes, [offer])
        self.assertEqual(self.owner.approved, [offer])
        paths = []
        original = self.app.api.request
        def record(path, data=None, **kw):
            paths.append((path, data))
            return original(path, data, **kw)
        self.app.api.request = record
        self.entry.button.invoke()
        self.wait(lambda: not self.app.active)
        self.assertEqual(paths, [(thread_path(self.thread) + "/turns/" + offer.operation, None)])
        self.assertEqual(self.owner.writes, [offer])
        self.app.activate(self.other)
        self.wait(lambda: not self.app.active)
        self.assertEqual(self.entry.button.cget("text"), _TITLE)
        self.assertNotIn(ASK, self.app.history.get("1.0", "end-1c"))
        self.app.compose.insert("1.0", "another draft")
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        self.entry.button.invoke()
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("unit-synthetic", "23451"))
        self.click("取消")
        self.assertEqual(self.owner.writes, [offer])

    def test_edit_after_approval_before_worker_sends_revokes_without_wire(self):
        self.owner.release.clear()
        offer = self.open_review()
        self.click("仅发送这一条")
        self.wait(self.owner.entered.is_set)
        self.app.compose.insert("end-1c", "修改")
        self.owner.release.set()
        self.wait(lambda: not self.app.active)
        self.assertEqual(self.owner.approved, [offer])
        self.intact()
        self.assertIn("修改", self.app.compose.get("1.0", "end-1c"))

    def test_window_retirement_prevents_pending_authorized_write(self):
        self.owner.release.clear()
        self.open_review()
        self.click("仅发送这一条")
        self.wait(self.owner.entered.is_set)
        self.entry.close()
        self.owner.release.set()
        self.wait(lambda: not self.app.active)
        self.intact()

    def test_tab_change_while_reviewing_revokes_the_offer(self):
        self.open_review()
        self.app.tabs.select(1)
        self.wait(lambda: self.entry.dialog is None)
        self.assertIsNone(self.owner.live)
        self.intact()

    def test_model_and_normal_send_actions_visible_at_minimum_desktop_size(self):
        from tkinter import font as tkfont
        self.root.geometry("700x500")
        default = tkfont.nametofont("TkDefaultFont", root=self.root)
        original = default.cget("size")
        original_scale = float(self.root.tk.call("tk", "scaling"))
        try:
            for scale in (original_scale, 120 / 72, 2.0):
                self.root.tk.call("tk", "scaling", scale)
                for size in (original, 15):
                    with self.subTest(scale=scale, size=size):
                        default.configure(size=size)
                        self.root.update()
                        for button in (self.entry.button, self.app.send_button, self.app.chat_only_button):
                            label = button.cget("text")
                            self.assertTrue(button.winfo_viewable(), label)
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth() - 1, label)
                            self.assertGreaterEqual(button.winfo_width(), default.measure(label) + 4, label)
        finally:
            self.root.tk.call("tk", "scaling", original_scale)
            default.configure(size=original)

    def profile_window(self, *, port=None):
        from desktop_local_model_settings import NativeTextEndpointProfile
        prefs = NativeTextEndpointProfile(self.db.parent, assistant_port=port or self.app.api.port,
                                          alive=lambda: True, workspace_db=self.db)
        self.entry.close()
        self.owner = Owner()
        self.entry = NativeTextEntry(self.app, self.owner, preferences=prefs)
        return prefs

    def test_explicit_remember_survives_entry_restart_but_does_not_approve_a_message(self):
        prefs = self.profile_window()
        self.assertEqual(prefs.load().status, "missing")
        self.open_review()
        self.click("取消")
        self.assertEqual(prefs.load().status, "missing")
        self.entry.button.invoke()
        self.entry.model_var.set("demo-local")
        self.entry.port_var.set("45327")
        self.click("记住此目标")
        self.assertEqual((prefs.load().selection.name, prefs.load().selection.port), ("demo-local", 45327))
        self.assertEqual(self.owner.approved, [])
        self.intact()
        self.click("取消")
        prefs = self.profile_window()
        self.entry.button.invoke()
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("demo-local", "45327"))
        self.assertEqual(self.owner.prepared, [])
        self.click("核对本条发送…")
        self.assertEqual(self.entry.offer.text, ASK)
        self.assertEqual(self.owner.approved, [])
        self.click("取消")
        self.intact()

    def test_empty_composer_can_manage_and_forget_without_even_preparing_a_message(self):
        prefs = self.profile_window()
        self.app.compose.delete("1.0", "end")
        self.wait(lambda: self.entry.button.cget("text") == "本机模型目标…")
        self.entry.button.invoke()
        self.assertIsNone(self.entry.review)
        self.entry.model_var.set("demo-setting")
        self.entry.port_var.set("45328")
        self.click("记住此目标")
        self.assertEqual(prefs.load().selection.name, "demo-setting")
        self.click("关闭")
        prefs = self.profile_window()
        self.entry.button.invoke()
        self.assertEqual(self.entry.model_var.get(), "demo-setting")
        self.entry.model_var.set("not-yet-saved")
        self.click("清除已记目标")
        self.assertEqual(self.entry.model_var.get(), "not-yet-saved")
        self.assertEqual(prefs.load().status, "cleared")
        self.assertEqual(self.owner.prepared, [])
        self.assertEqual(self.owner.approved, [])
        self.intact()
        self.click("关闭")
        self.profile_window()
        self.entry.button.invoke()
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("", ""))

    def test_changed_saved_target_retires_view_and_never_overwrites_or_sends(self):
        prefs = self.profile_window()
        snap = prefs.save("saved-one", 45329, checked=prefs.load(), confirmed=True)
        self.entry.button.invoke()
        self.click("核对本条发送…")
        prefs.save("outside-two", 45330, checked=snap, confirmed=True)
        self.click("仅发送这一条")
        self.assertIsNone(self.entry.dialog)
        self.assertIn("重新打开", self.app.status.get())
        self.assertEqual(self.owner.approved, [])
        self.entry.button.invoke()
        self.assertEqual(self.entry.model_var.get(), "outside-two")
        prefs.save("outside-three", 45331, checked=prefs.load(), confirmed=True)
        self.entry.model_var.set("not-to-overwrite")
        self.click("记住此目标")
        self.assertEqual(prefs.load().selection.name, "outside-three")
        self.assertTrue(self.entry._save_button.instate(["disabled"]))
        self.assertTrue(self.entry._clear_button.instate(["disabled"]))
        self.click("核对本条发送…")
        self.assertIsNone(self.entry.dialog)
        self.assertEqual(self.owner.approved, [])
        self.intact()

    def test_invalid_saved_data_never_prefills_repairs_or_echoes_raw_bytes(self):
        prefs = self.profile_window()
        prefs.save("original-fixture", 45332, checked=prefs.load(), confirmed=True)
        leaf, = self.db.parent.rglob("selection-v1-*.json")
        leaf.write_bytes(b'{"raw":"fixture-do-not-display"}')
        self.assertEqual(prefs.load().status, "invalid")
        self.entry.button.invoke()
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("", ""))
        self.assertTrue(self.entry._save_button.instate(["disabled"]))
        self.assertTrue(self.entry._clear_button.instate(["disabled"]))
        self.assertNotIn("fixture-do-not-display", self.entry.pref_note.cget("text"))
        self.entry.model_var.set("temporary-only")
        self.entry.port_var.set("45332")
        self.click("核对本条发送…")
        self.assertEqual(self.entry.offer.model, "temporary-only")
        self.click("取消")
        self.assertEqual(leaf.read_bytes(), b'{"raw":"fixture-do-not-display"}')
        self.intact()

    def test_previously_saved_port_now_owned_by_workspace_is_clearable_not_sendable(self):
        service = self.app.api.port
        prefs = self.profile_window(port=1 if service != 1 else 2)
        prefs.save("old-local", service, checked=prefs.load(), confirmed=True)
        prefs = self.profile_window()
        self.entry.button.invoke()
        self.assertIn("此端口现在属于助手", self.entry.pref_note.cget("text"))
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("", ""))
        self.click("清除已记目标")
        self.assertEqual(prefs.load().status, "cleared")
        self.assertEqual(self.owner.prepared, [])
        self.intact()

    def test_profile_form_keeps_focus_and_high_dpi_buttons_visible(self):
        from tkinter import font as tkfont
        prefs = self.profile_window()
        self.root.geometry("700x500")
        default = tkfont.nametofont("TkDefaultFont", root=self.root)
        size = default.cget("size")
        scale = self.root.tk.call("tk", "scaling")
        try:
            self.root.tk.call("tk", "scaling", 120 / 72)
            default.configure(size=15)
            self.root.update()
            self.root.focus_force()
            self.entry.button.invoke()
            self.root.update()
            self.assertIs(self.root.focus_get(), self.entry._model_edit)
            for b in (self.entry._save_button, self.entry._clear_button):
                self.assertTrue(b.winfo_viewable())
                self.assertGreaterEqual(b.winfo_width(), b.winfo_reqwidth() - 1)
            self.assertLessEqual(self.entry.dialog.winfo_height(), self.root.winfo_screenheight() - 25)
            self.assertLessEqual(self.entry.dialog.winfo_width(), self.root.winfo_screenwidth() - 25)
            self.click("取消")
            self.assertEqual(prefs.load().status, "missing")
        finally:
            self.root.tk.call("tk", "scaling", scale)
            default.configure(size=size)

    def test_key_like_input_not_saved_echoed_or_offered(self):
        prefs = self.profile_window()
        self.entry.button.invoke()
        synthetic = "fixture/hf_notARealToken"
        self.entry.model_var.set(synthetic)
        self.entry.port_var.set("45332")
        for name in ("记住此目标", "核对本条发送…"):
            self.click(name)
            self.assertNotIn(synthetic, self.entry.hint.cget("text"))
            self.assertEqual(prefs.load().status, "missing")
            self.assertEqual(self.owner.prepared, [])
        self.click("取消")
        self.intact()

    def test_plain_only_no_inherited_attachment_or_proposal(self):
        self.app.attachment_pending[self.thread] = object()
        self.entry.open()
        self.assertIsNone(self.entry.dialog)
        del self.app.attachment_pending[self.thread]
        self.app.compose.delete("1.0", "end")
        self.app.compose.insert("1.0", "明天上午九点提醒我喝水")
        self.entry.open()
        self.assertIsNone(self.entry.dialog)
        self.assertIn("提醒或跟进", self.app.status.get())
        self.intact()
