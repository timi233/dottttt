"""What an ordinary offline owner can actually do from the empty desktop.

Opening the existing preference form is not a write or a chat turn.
The current thread's attachment listing is metadata, not an answer.
"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.test_owned_attachment_independent_receipt import make_originals


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "isolated Linux desktop")
class ConversationIntro(unittest.TestCase):
    def test_actual_first_run_form_cancel_then_save_no_thread_or_lost_draft(self):
        note = "讨论方案时，请先列出分歧。"
        step = 0
        def open_form(app, *, cancel):
            seen = []
            def edit():
                for dialog in app.root.winfo_children():
                    if dialog.winfo_class() == "Toplevel" and dialog.title() == "新增记忆":
                        seen.append(dialog.entry.get())
                        if cancel:
                            dialog.cancel()
                        else:
                            dialog.entry.insert(0,note)
                            dialog.ok()
                        return
                app.root.after(15, edit)
            app.root.after(15, edit)
            def stop_if_missing():
                for child in app.root.winfo_children():
                    if child.winfo_class() == "Toplevel":
                        child.destroy()
            timeout = app.root.after(2500, stop_if_missing)
            try:
                app._intro_button.invoke()
            finally:
                app.root.after_cancel(timeout)
            self.assertEqual(seen, [""])
        def visit(app):
            nonlocal step
            if app.active or not app.snapshot:
                return False
            history = app.history.get("1.0", "end-1c")
            self.assertIn("暂不生成模型回答", history)
            self.assertIsNone(app.chat_id)
            self.assertEqual(app.api.request(BASE)["threads"], [])
            if step == 0:
                button = app._intro_button
                self.assertIsNotNone(button)
                app.root.update_idletasks()
                if not button.winfo_ismapped():
                    return False
                x = button.winfo_rootx() + button.winfo_width() // 2
                y = button.winfo_rooty() + button.winfo_height() // 2
                self.assertIs(app.root.winfo_containing(x,y), button)
                app.compose.insert("1.0", "我自己的草稿")
                open_form(app, cancel=True)
                self.assertEqual(app.api.request(BASE)["memory"], [])
                self.assertEqual(app.compose.get("1.0","end-1c"), "我自己的草稿")
                open_form(app, cancel=False)
                step = 1
            elif step == 1:
                if not app.snapshot["memory"]: return False
                self.assertEqual([m["text"] for m in app.api.request(BASE)["memory"]], [note])
                self.assertEqual(app.compose.get("1.0","end-1c"), "我自己的草稿")
                self.assertEqual(app.api.tasks(), [])
                return True
            return False
        with TemporaryDirectory() as d:
            native.OrdinaryMemoryNative().run_app(Path(d)/"owned.sqlite", visit, discard_verified_text=True)

    def test_compact_first_run_keyboard_can_reveal_preference_action(self):
        import unix_launcher
        from tkinter import ttk
        factory = unix_launcher._tk

        def make():
            tk, root = factory()
            root.tk.call("tk", "scaling", 2.0)
            ttk.Style(root).theme_use("clam")
            return tk, root

        step = 0
        def visit(app):
            nonlocal step
            if app.active or not app.snapshot:
                return False
            root, history = app.root, app.history
            button = app._intro_button
            self.assertIsNotNone(button)
            if step == 0:
                root.geometry("700x500")
                app.compose.insert("1.0", "只保留这段草稿")
                step = 1
                return False
            root.update_idletasks()
            self.assertLess(history.yview()[1], 1)
            self.assertFalse(button.winfo_ismapped(),
                             "compact intro test must really start below the viewport")
            history.focus_force()
            root.update()
            self.assertIs(root.focus_get(), history)
            # The real Tab event must reveal the intro's explicit action,
            # not skip the unmapped button to the attachment toolbar.
            history.event_generate("<Tab>")
            root.update()
            self.assertIs(root.focus_get(), button)
            self.assertTrue(button.winfo_ismapped())
            self.assertIs(root.winfo_containing(button.winfo_rootx() + button.winfo_width() // 2,
                                                button.winfo_rooty() + button.winfo_height() // 2), button)
            # Keyboard activation still only opens the ordinary form.
            opened = []
            pending = None
            def cancel():
                nonlocal pending
                for dialog in root.winfo_children():
                    if dialog.winfo_class() == "Toplevel" and dialog.title() == "新增记忆":
                        opened.append(dialog.entry.get())
                        dialog.cancel()
                        return
                pending = root.after(15, cancel)
            def stop_if_missing():
                for child in root.winfo_children():
                    if child.winfo_class() == "Toplevel":
                        child.destroy()
            pending = root.after(15, cancel)
            timeout = root.after(2500, stop_if_missing)
            try:
                button.event_generate("<KeyPress-space>")
                button.event_generate("<KeyRelease-space>")
                root.update()
            finally:
                root.after_cancel(pending)
                root.after_cancel(timeout)
            self.assertEqual(opened, [""])
            snapshot = app.api.request(BASE)
            self.assertEqual(snapshot["threads"], [])
            self.assertEqual(snapshot["memory"], [])
            self.assertEqual(app.api.tasks(), [])
            self.assertEqual(app.compose.get("1.0", "end-1c"), "只保留这段草稿")
            return True
        with TemporaryDirectory() as d, patch.object(unix_launcher, "_tk", make):
            native.OrdinaryMemoryNative().run_app(Path(d)/"owned.sqlite", visit, discard_verified_text=True)

    def test_keyboard_reads_fresh_welcome_from_visible_title(self):
        """A newly painted welcome starts keyboard reading where its viewport starts."""
        import unix_launcher
        from tkinter import ttk
        factory = unix_launcher._tk
        for geometry, scaling in (("700x500", 2.0), ("1100x760", 1.333)):
            with self.subTest(geometry=geometry):
                def make():
                    tk, root = factory()
                    root.tk.call("tk", "scaling", scaling)
                    ttk.Style(root).theme_use("clam")
                    return tk, root

                resized = False
                def visit(app):
                    nonlocal resized
                    if app.active or not app.snapshot:
                        return False
                    root, history = app.root, app.history
                    if not resized:
                        root.geometry(geometry)
                        resized = True
                        return False
                    root.update_idletasks()
                    self.assertIsNotNone(app._intro_button)
                    self.assertIsNotNone(history.bbox("1.0"))
                    title = history.get("1.0", "1.end")
                    self.assertGreater(len(title), 1)
                    self.assertIs(root.winfo_containing(
                        app.compose.winfo_rootx() + app.compose.winfo_width() // 2,
                        app.compose.winfo_rooty() + app.compose.winfo_height() - 3), app.compose)
                    app.compose.insert("1.0", "未发送的草稿")
                    previous = history.tk_focusPrev()
                    previous.focus_force()
                    root.update()
                    def key(sequence):
                        root.focus_get().event_generate(sequence)
                        root.update()
                    with patch.object(app.api, "request", wraps=app.api.request) as requests:
                        key("<Tab>")
                        self.assertIs(root.focus_get(), history)
                        # No preliminary Ctrl+Home: the first selection should
                        # be the visible title, not the trailing embedded action.
                        key("<Shift-Right>")
                        self.assertEqual(tuple(map(str, history.tag_ranges("sel"))), ("1.0", "1.1"))
                        self.assertEqual(history.get(*history.tag_ranges("sel")), title[:1])
                        self.assertEqual(history.yview()[0], 0)
                        # A same-state redraw should preserve that reading position.
                        app._refresh_empty_intro()
                        key("<Shift-Right>")
                        self.assertEqual(history.get(*history.tag_ranges("sel")), title[:2])
                        # Ordinary forward traversal still exposes the explicit
                        # preference action and then reaches the original draft.
                        key("<Tab>")
                        self.assertIs(root.focus_get(), app._intro_button)
                        for _ in range(20):
                            if root.focus_get() is app.compose:
                                break
                            key("<Tab>")
                        self.assertIs(root.focus_get(), app.compose)
                        self.assertEqual(app.compose.get("1.0", "end-1c"), "未发送的草稿")
                        writes = [c for c in requests.call_args_list if
                                  (len(c.args) > 1 and c.args[1] is not None) or c.kwargs.get("data") is not None]
                        self.assertEqual(writes, [])
                    self.assertEqual(app.api.request(BASE)["threads"], [])
                    return True

                with TemporaryDirectory() as d, patch.object(unix_launcher, "_tk", make):
                    native.OrdinaryMemoryNative().run_app(Path(d) / "blank.sqlite", visit,
                                                          discard_verified_text=True)

    def test_attachment_only_then_plain_thread_never_paints_the_other_thread(self):
        step, first = 0, None
        with TemporaryDirectory() as d:
            root = Path(d)
            paths = make_originals(root)
            def visit(app):
                nonlocal step, first
                if app.active or not app.snapshot:
                    return False
                history = app.history.get("1.0", "end-1c")
                if step == 0:
                    with patch("tkinter.simpledialog.askstring", lambda *a,**kw: "附件专用"):
                        app.new_button.invoke()
                    step = 1
                elif step == 1:
                    if not app.chat_id: return False
                    first = app.chat_id
                    with patch("tkinter.filedialog.askopenfilenames", lambda **kw: paths):
                        app.attach_button.invoke()
                    step = 2
                elif step == 2:
                    if app.attachment_list.size() != 3: return False
                    app.compose.insert("1.0","汇总这三份演练材料");app.send_button.invoke()
                    step = 3
                elif step == 3:
                    if not app.attachment_history_rows: return False
                    self.assertIn("1 批附件", history)
                    self.assertIn("本会话的附件记录", history)
                    self.assertNotIn("当前没有消息", history)
                    self.assertEqual(app.api.request(thread_path(first))["messages"], [])
                    self.assertEqual(len(app.api.tasks()), 1)
                    with patch("tkinter.simpledialog.askstring", lambda *a,**kw: "只有文字"):
                        app.new_button.invoke()
                    step = 4
                elif step == 4:
                    if app.chat_id == first: return False
                    self.assertNotIn("批附件", history)
                    app.compose.insert("1.0","消息仍归新会话");app.send_button.invoke()
                    step = 5
                elif step == 5:
                    self.assertIn("消息仍归新会话", history)
                    self.assertNotIn("批附件", history)
                    self.assertNotIn("会话里的文字会显示在这里", history)
                    self.assertIsNone(app._intro_button)
                    return True
                return False
            native.OrdinaryMemoryNative().run_app(root/"owned.sqlite", visit)
